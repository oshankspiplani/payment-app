

import logging
import re
import uuid
from enum import Enum
from typing import Optional

from dotenv import load_dotenv

from api_client import APIError, lookup_account, process_payment
from extractors import (
    extract_account_id,
    extract_aadhaar_last4,
    extract_amount,
    extract_card_details,
    extract_dob,
    extract_full_name,
    extract_pincode,
)
from models import (
    SessionStore,
    validate_account_id,
    validate_aadhaar_last4,
    validate_amount,
    validate_card,
    validate_dob,
    validate_pincode,
)

load_dotenv()


logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
for _lib in ("httpx", "httpcore", "anthropic", "google_genai"):
    logging.getLogger(_lib).setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

MAX_VERIFY_RETRIES  = 3
MAX_PAYMENT_RETRIES = 2

_BACK_RE = re.compile(
    r"(?i)^\s*(back|go\s+back|change|wrong|restart|redo|start\s+over|"
    r"different\s+account|wrong\s+account|change\s+account)\s*$"
)

_BACK_LOOSE = re.compile(
    r"(?i)\b(go\s+back|start\s+over|restart|wrong\s+account|change\s+account)\b"
)


def _wants_back(text: str, strict: bool = False) -> bool:
    """Return True if the user wants to go back a step."""
    if _BACK_RE.match(text):
        return True
    if not strict:
        return bool(_BACK_LOOSE.search(text))
    return False


class State(Enum):
    GREET              = "GREET"
    GET_ACCOUNT        = "GET_ACCOUNT"
    VERIFY_NAME        = "VERIFY_NAME"
    VERIFY_SECONDARY   = "VERIFY_SECONDARY"
    SHOW_BALANCE       = "SHOW_BALANCE"
    GET_AMOUNT         = "GET_AMOUNT"

    GET_CARD_NUMBER    = "GET_CARD_NUMBER"
    GET_CARD_CVV       = "GET_CARD_CVV"
    GET_CARD_EXPIRY    = "GET_CARD_EXPIRY"
    GET_CARD_NAME      = "GET_CARD_NAME"
    AWAITING_RESTART   = "AWAITING_RESTART"  
    DONE               = "DONE"              
    FAILED             = "FAILED"



_CARD_STATES = [
    State.GET_CARD_NUMBER,
    State.GET_CARD_CVV,
    State.GET_CARD_EXPIRY,
    State.GET_CARD_NAME,
]


_BACK_MAP: dict[State, tuple[State, list[str]]] = {
    State.VERIFY_NAME:      (State.GET_ACCOUNT,      ["account_id"]),
    State.VERIFY_SECONDARY: (State.VERIFY_NAME,       ["full_name"]),
    State.GET_AMOUNT:       (State.GET_AMOUNT,         []),  # re-prompt only
    State.GET_CARD_NUMBER:  (State.GET_AMOUNT,         ["amount"]),
    State.GET_CARD_CVV:     (State.GET_CARD_NUMBER,    ["card_number"]),
    State.GET_CARD_EXPIRY:  (State.GET_CARD_CVV,       ["cvv"]),
    State.GET_CARD_NAME:    (State.GET_CARD_EXPIRY,    ["expiry_month", "expiry_year"]),
}


class Agent:
    def __init__(
        self,
        session_id: Optional[str] = None,
        db_url: str = "sqlite:///payments.db",
    ):
        self._store = SessionStore(db_url=db_url)
        saved = self._store.load(session_id) if session_id else None
        if saved:
            self._load_from_dict(saved)
            logger.info("Resumed session %s at state %s", self.session_id, self.state.value)
        else:
            self.session_id = session_id or str(uuid.uuid4())
            self._init_fresh()
            logger.info("Started new session %s", self.session_id)



    def next(self, user_input: str) -> dict:
        """
        Process one turn. Returns {"message": str, "session_id": str}.
        The "message" key matches the spec exactly; session_id is extra metadata.
        """
        user_input = user_input.strip()
        self.history.append({"role": "user", "content": user_input})
        response = self._route(user_input)
        self.history.append({"role": "assistant", "content": response})
        self._save()
        return {"message": response, "session_id": self.session_id}



    @property
    def _card(self) -> dict:
        return self.collected["card"]

    def _card_field(self, field: str):
        return self._card.get(field)



    def _init_fresh(self):
        self.state             = State.GREET
        self.account_data: Optional[dict] = None
        self.verified: bool    = False
        self.collected         = {
            "account_id":    None,
            "full_name":     None,
            "dob":           None,
            "aadhaar_last4": None,
            "pincode":       None,
            "amount":        None,
            "card": {
                "card_number":    None,
                "cvv":            None,
                "expiry_month":   None,
                "expiry_year":    None,
                "cardholder_name": None,
            },
        }
        self.name_retries:      int = 0
        self.secondary_retries: int = 0
        self.payment_retries:   int = 0
        self.history: list[dict]    = []

    def _save(self):
        self._store.save(self.session_id, {
            "session_id":        self.session_id,
            "state":             self.state.value,
            "account_data":      self.account_data,
            "verified":          self.verified,
            "collected":         self.collected,
            "name_retries":      self.name_retries,
            "secondary_retries": self.secondary_retries,
            "payment_retries":   self.payment_retries,
            "history":           self.history,
        })

    def _clear_card_from_db(self):
        """Remove raw card data from DB after payment completes or fails."""
        self.collected["card"] = {
            "card_number": None, "cvv": None,
            "expiry_month": None, "expiry_year": None,
            "cardholder_name": None,
        }
        self._save()

    def _load_from_dict(self, d: dict):
        self.session_id        = d["session_id"]
        self.state             = State(d["state"])
        self.account_data      = d.get("account_data")
        self.verified          = d.get("verified", False)
        self.collected         = d.get("collected", {
            "account_id": None, "full_name": None, "dob": None,
            "aadhaar_last4": None, "pincode": None, "amount": None,
            "card": {"card_number": None, "cvv": None,
                     "expiry_month": None, "expiry_year": None, "cardholder_name": None},
        })
        self.name_retries      = d.get("name_retries", d.get("verify_retries", 0))
        self.secondary_retries = d.get("secondary_retries", 0)
        self.payment_retries   = d.get("payment_retries", 0)
        self.history           = d.get("history", [])



    def _route(self, user_input: str) -> str:
        if self.state == State.AWAITING_RESTART:
            return self._handle_restart(user_input)
        if self.state == State.DONE:
            return "Thank you for using our payment service. Goodbye! 👋"
        if self.state == State.FAILED:
            return "This session has ended. Please contact support if you need further assistance."



        in_card = self.state in _CARD_STATES
        if self.state not in (State.GET_ACCOUNT, State.GREET):
            if _wants_back(user_input, strict=in_card):
                return self._handle_back()

        if self.state == State.GREET:            return self._greet()
        if self.state == State.GET_ACCOUNT:      return self._get_account(user_input)
        if self.state == State.VERIFY_NAME:      return self._verify_name(user_input)
        if self.state == State.VERIFY_SECONDARY: return self._verify_secondary(user_input)
        if self.state == State.SHOW_BALANCE:     return self._show_balance()
        if self.state == State.GET_AMOUNT:       return self._get_amount(user_input)
        if self.state in _CARD_STATES:           return self._get_card_field(user_input)
        return "Something went wrong. Please try again."



    def _handle_back(self) -> str:
        entry = _BACK_MAP.get(self.state)
        if not entry:
            return "I can't go back from here. Please continue."

        prev_state, fields_to_clear = entry

        for field in fields_to_clear:
            if field in ("card_number", "cvv", "expiry_month", "expiry_year", "cardholder_name"):
                self.collected["card"][field] = None
            else:
                self.collected[field] = None


        if prev_state in (State.GET_ACCOUNT, State.VERIFY_NAME):
            self.name_retries      = 0
            self.secondary_retries = 0
            self.verified          = False
            if prev_state == State.GET_ACCOUNT:
                self.account_data = None

        self.state = prev_state

        if prev_state == State.GET_ACCOUNT:
            return "No problem. Please share your Account ID."
        if prev_state == State.VERIFY_NAME:
            acc = self.collected.get("account_id", "")
            return f"Going back. Please re-enter your full name for account {acc}."
        if prev_state == State.VERIFY_SECONDARY:
            name = self.collected.get("full_name", "")
            return (f"Going back. Name confirmed: {name}.\n"
                    "Please provide your date of birth, Aadhaar last 4, or pincode.")
        if prev_state == State.GET_AMOUNT:
            balance = self.account_data["balance"] if self.account_data else 0
            return (f"Going back to amount selection. Balance: ₹{balance:,.2f}. "
                    "How much would you like to pay?")
        if prev_state == State.GET_CARD_NUMBER:
            return "Going back. Please enter your card number."
        if prev_state == State.GET_CARD_CVV:
            return "Going back. Please enter your CVV."
        if prev_state == State.GET_CARD_EXPIRY:
            return "Going back. Please enter your card expiry (month and year)."
        return "Going back. Please continue."


    _YES_RE = re.compile(r"(?i)^\s*(yes|yeah|sure|ok|okay|another|new|start|again|yep|y)\s*$")
    _NO_RE  = re.compile(r"(?i)^\s*(no|nope|exit|quit|leave|done|bye|goodbye|stop|n)\s*$")

    def _handle_restart(self, user_input: str) -> str:
        if self._YES_RE.match(user_input):
            self._init_fresh()
            self.state = State.GET_ACCOUNT
            return "Great! Let's start a new transaction.\n\nPlease share your Account ID."
        if self._NO_RE.match(user_input):
            self.state = State.DONE
            return "GOODBYE"   
        return (
            "Would you like to make another payment? "
            "Please type 'yes' to continue or 'no' to exit."
        )


    #  Step 1 — Greet


    def _greet(self) -> str:
        self.state = State.GET_ACCOUNT
        return (
            "Hello! Welcome to the payment collection service.\n"
            "Please share your Account ID to get started.\n"
            "💡 At any point, type 'back' to return to the previous step."
        )


    #  Step 2 — Account ID


    def _get_account(self, user_input: str) -> str:
        raw_id = extract_account_id(user_input)  
        if not raw_id:
            return (
                "I couldn't find a valid Account ID in your message. "
                "Account IDs look like ACC1001. Could you please share yours?"
            )

        account_id, err = validate_account_id(raw_id)
        if err:
            return f"That doesn't look like a valid Account ID ({err}). Please try again."

        try:
            data = lookup_account(account_id)
        except APIError as e:
            if e.error_code == "account_not_found":
                return (
                    f"No account found with ID {account_id}. "
                    "Please double-check and try again."
                )
            logger.error("lookup_account error: %s", e)
            return (
                "We're experiencing a temporary issue connecting to our systems. "
                "Please try again in a moment."
            )

        self.collected["account_id"] = account_id
        self.account_data = data
        self.state = State.VERIFY_NAME
        return (
            f"Account {account_id} found. Let's verify your identity.\n\n"
            "Could you please confirm your full name?"
        )

    #  Step 3a — Name verification


    def _verify_name(self, user_input: str) -> str:
        name = extract_full_name(user_input)
        if not name:
            stripped = user_input.strip()
            if stripped:
                name = stripped
            else:
                return (
                    "I need your full name to proceed. "
                    "Please enter it exactly as it appears on your account."
                )


        if name != self.account_data["full_name"]:
            self.name_retries += 1
            if self.name_retries >= MAX_VERIFY_RETRIES:
                self.state = State.FAILED
                return (
                    "We were unable to verify your identity after multiple attempts. "
                    "This session has been closed for security. Please contact support."
                )
            remaining = MAX_VERIFY_RETRIES - self.name_retries

            account_name = self.account_data["full_name"]
            hint = " ".join(w[0].upper() + w[1:] if w else "" for w in account_name.split())
            hint_display = " ".join(
                word[0].upper() + ("*" * (len(word) - 1)) for word in account_name.split()
            )
            return (
                f"The name doesn't match our records for account {self.collected['account_id']}. "
                f"Name format: {hint_display} "
                "(capitalised, exactly as registered). "
                f"({remaining} attempt{'s' if remaining != 1 else ''} remaining — "
                "type 'back' to change Account ID)"
            )

        self.collected["full_name"] = name
        self.state = State.VERIFY_SECONDARY
        return (
            f"Thank you! To complete verification, could you please provide "
            f"one of the following:\n"
            "• Your date of birth (e.g., 14 May 1990)\n"
            "• Last 4 digits of your Aadhaar number\n"
            "• Your registered pincode"
        )



    def _verify_secondary(self, user_input: str) -> str:
        raw_dob     = extract_dob(user_input)
        raw_aadhaar = extract_aadhaar_last4(user_input)
        raw_pin     = extract_pincode(user_input)

        dob, aadhaar, pincode = None, None, None
        if raw_dob:
            dob, _ = validate_dob(raw_dob)
        if raw_aadhaar:
            aadhaar, _ = validate_aadhaar_last4(raw_aadhaar)
        if raw_pin:
            pincode, _ = validate_pincode(raw_pin)

        if not any([dob, aadhaar, pincode]):
            return (
                "I couldn't find a valid date of birth, Aadhaar last 4, or pincode. "
                "Please try one of:\n"
                "• Date of birth (e.g., 14 May 1990)\n"
                "• Last 4 digits of your Aadhaar\n"
                "• Your 6-digit pincode"
            )

        if dob:     self.collected["dob"]           = dob
        if aadhaar: self.collected["aadhaar_last4"] = aadhaar
        if pincode: self.collected["pincode"]       = pincode


        ad = self.account_data
        c  = self.collected
        matched = (
            (c["dob"]           and c["dob"]           == ad["dob"])           or
            (c["aadhaar_last4"] and c["aadhaar_last4"] == ad["aadhaar_last4"]) or
            (c["pincode"]       and c["pincode"]        == ad["pincode"])
        )

        if matched:
            self.verified = True
            self.state    = State.SHOW_BALANCE
            return self._show_balance()


        self.secondary_retries += 1
        self.collected.update(dob=None, aadhaar_last4=None, pincode=None)

        if self.secondary_retries >= MAX_VERIFY_RETRIES:
            self.state = State.FAILED
            return (
                "We were unable to verify your identity after multiple attempts. "
                "This session has been closed for security. Please contact support."
            )

        remaining = MAX_VERIFY_RETRIES - self.secondary_retries
        return (
            "That doesn't match our records. Please try a different detail:\n"
            "• Date of birth\n"
            "• Last 4 digits of your Aadhaar\n"
            "• Your registered pincode\n"
            f"({remaining} attempt{'s' if remaining != 1 else ''} remaining. "
            "Type 'back' to re-enter your name.)"
        )


    #  Step 4 — Show balance


    def _show_balance(self) -> str:
        if not self.verified:
            logger.error("BUG: _show_balance without verified=True")
            self.state = State.FAILED
            return "A security error occurred. Please contact support."

        balance = self.account_data["balance"]
        if balance == 0:
            self.state = State.DONE
            return (
                "✅ Identity verified! Your account has no outstanding balance — "
                "there's nothing to pay at this time. Have a great day!"
            )

        self.state = State.GET_AMOUNT
        return (
            "✅ Identity verified successfully!\n\n"
            f"Your outstanding balance is ₹{balance:,.2f}.\n\n"
            "How much would you like to pay? "
            "You can pay the full amount or a partial amount."
        )


    #  Step 5 — Payment amount


    def _get_amount(self, user_input: str) -> str:
        if not self.verified:
            logger.error("BUG: _get_amount without verified=True")
            self.state = State.FAILED
            return "A security error occurred. Please contact support."

        balance     = self.account_data["balance"]
        raw_amount  = extract_amount(user_input, balance)

        if raw_amount is None:
            return (
                "I couldn't understand that amount. "
                f"Please enter a number up to ₹{balance:,.2f} "
                "(e.g., '500', 'full amount', or '₹1,000')."
            )

        amount, err = validate_amount(raw_amount, balance)
        if err:
            return f"⚠️ {err}. Please enter a valid amount."

        self.collected["amount"] = amount


        self._absorb_card_fields(user_input)

        next_state = self._next_card_state()
        if next_state in _CARD_STATES:
            self.state = next_state
        return self._card_field_prompt()


    #  Steps 6a–6d — Card fields (one per turn, skip already-provided)


    def _get_card_field(self, user_input: str) -> str:
        if not self.verified:
            logger.error("BUG: card field reached without verified=True")
            self.state = State.FAILED
            return "A security error occurred. Please contact support."


        self._absorb_card_fields(user_input, state_hint=self.state)


        next_state = self._next_card_state()


        if next_state in _CARD_STATES:
            self.state = next_state
            return self._card_field_prompt()


        card_model, err = validate_card(self.collected["card"])
        if err:
            self._clear_invalid_card_fields(err)
            self.state = self._next_card_state()
            return (
                f"⚠️ {err}\n\n"
                + self._card_field_prompt()
            )

        return self._process_payment()

    def _absorb_card_fields(self, text: str, state_hint: "State | None" = None):
        """
        Extract any card fields from text and merge into collected["card"].
        Already-provided (non-None) fields are never overwritten.

        state_hint: when we know exactly what field the user is answering
        (because of the current state), use the input directly rather than
        relying on the generic extractor — avoids LLM calls and extraction
        failures for bare inputs like "Nithin Jain" or "123".
        """
        card = self.collected["card"]


        if state_hint == State.GET_CARD_NAME and card.get("cardholder_name") is None:
            name = text.strip()
            if name:
                card["cardholder_name"] = name
            return   

        if state_hint == State.GET_CARD_CVV and card.get("cvv") is None:
            from extractors import _words_to_digits
            import re as _re
            converted = _re.sub(r"\s+", "", _words_to_digits(text.strip()))
            if _re.match(r"^\d{3,4}$", converted):
                card["cvv"] = converted
                return   


        if state_hint == State.GET_CARD_NUMBER and card.get("card_number") is None:
            import re as _re
            digits = _re.sub(r"[\s\-]", "", text.strip())
            if _re.match(r"^\d{13,19}$", digits):
                card["card_number"] = digits
                return


        extracted = extract_card_details(text)
        for field, value in extracted.items():
            if value is not None and card.get(field) is None:
                card[field] = value

    def _next_card_state(self) -> State:
        """Return the first card sub-state whose field is still missing."""
        card = self.collected["card"]
        field_map = {
            State.GET_CARD_NUMBER: "card_number",
            State.GET_CARD_CVV:    "cvv",
            State.GET_CARD_EXPIRY: "expiry_month",   
            State.GET_CARD_NAME:   "cardholder_name",
        }
        for state, field in field_map.items():
            val = card.get(field)
            if state == State.GET_CARD_EXPIRY:
                if not val or not card.get("expiry_year"):
                    return state
            elif not val:
                return state
        return State.DONE

    def _card_field_prompt(self) -> str:
        """Return the prompt for whichever card field we're currently collecting."""
        amount = self.collected["amount"]
        if self.state == State.GET_CARD_NUMBER:
            return (
                f"Great! To process ₹{amount:,.2f}, I'll need your card details.\n"
                "Please enter your card number."
            )
        if self.state == State.GET_CARD_CVV:
            return "Got it. What's the CVV? (3-digit security code on the back of your card)"
        if self.state == State.GET_CARD_EXPIRY:
            return "What's the expiry date on your card? (e.g., 12/2027 or December 2027)"
        if self.state == State.GET_CARD_NAME:
            return "And finally, what's the cardholder name as it appears on the card?"
        return "Please provide your card details."

    def _clear_invalid_card_fields(self, err: str):
        card = self.collected["card"]
        err_lower = err.lower()
        if "card number" in err_lower:
            card["card_number"] = None
        if "cvv" in err_lower:
            card["cvv"] = None
        if "expiry" in err_lower or "expired" in err_lower:
            card["expiry_month"] = None
            card["expiry_year"]  = None
        if "cardholder" in err_lower:
            card["cardholder_name"] = None


    #  Step 7 — Process payment


    def _process_payment(self) -> str:
        if not self.verified:
            logger.error("BUG: _process_payment without verified=True")
            self.state = State.FAILED
            return "A security error occurred. Please contact support."

        card = self.collected["card"]
        payload = {
            "account_id": self.collected["account_id"],
            "amount":     self.collected["amount"],
            "payment_method": {
                "type": "card",
                "card": {
                    "cardholder_name": card["cardholder_name"],
                    "card_number":     card["card_number"],
                    "cvv":             card["cvv"],
                    "expiry_month":    int(card["expiry_month"]),
                    "expiry_year":     int(card["expiry_year"]),
                },
            },
        }

        try:
            result = process_payment(payload)
        except APIError as e:
            return self._handle_payment_error(e)


        self.state = State.AWAITING_RESTART
        txn_id     = result.get("transaction_id", "N/A")
        recap = (
            "🎉 Payment successful!\n\n"
            "── Transaction Summary ──────────────────\n"
            f"Account        : {self.collected['account_id']}\n"
            f"Amount paid    : ₹{self.collected['amount']:,.2f}\n"
            f"Transaction ID : {txn_id}\n"
            "─────────────────────────────────────────\n\n"
            "Thank you! Your payment has been recorded.\n\n"
            "Would you like to make another payment? (yes / no)"
        )
        self._clear_card_from_db()
        return recap



    _PAYMENT_ERROR_MAP = {
        "invalid_card": (
            "The card number appears to be invalid. Please re-enter your card number.",
            ["card_number"],
        ),
        "invalid_cvv": (
            "The CVV is invalid. Please check the 3-digit code on the back of your card.",
            ["cvv"],
        ),
        "invalid_expiry": (
            "The card expiry is invalid or the card has expired. Please check and re-enter.",
            ["expiry_month", "expiry_year"],
        ),
        "invalid_amount": (
            "The payment amount is invalid (must be positive with at most 2 decimal places).",
            None,
        ),
        "insufficient_balance": (
            "The amount exceeds your outstanding balance.",
            None,
        ),
        # Real API returns this 400 for bad CVV length, expired card, negative amount
        "invalid_args": (
            "One or more card details are invalid. Let's re-enter your card information.",
            ["card_number", "cvv", "expiry_month", "expiry_year", "cardholder_name"],
        ),
    }

    def _handle_payment_error(self, e: APIError) -> str:
        logger.error("Payment API error [%s]: %s", e.error_code, e.message)
        error_info = self._PAYMENT_ERROR_MAP.get(e.error_code)

        if error_info:
            message, fields_to_clear = error_info
            self.payment_retries += 1

            if self.payment_retries >= MAX_PAYMENT_RETRIES:
                self.state = State.FAILED
                self._clear_card_from_db()
                return (
                    f"⚠️ Payment failed: {message}\n\n"
                    "Maximum payment attempts reached. "
                    "Please contact support for assistance."
                )

            remaining = MAX_PAYMENT_RETRIES - self.payment_retries


            if fields_to_clear is None:
                self.collected["amount"] = None
                self.state = State.GET_AMOUNT
                return (
                    f"⚠️ {message}\n\n"
                    f"Your outstanding balance is ₹{self.account_data['balance']:,.2f}. "
                    "How much would you like to pay?"
                )


            card = self.collected["card"]
            for f in fields_to_clear:
                card[f] = None
            self.state = self._next_card_state()
            return (
                f"⚠️ {message} "
                f"({remaining} attempt{'s' if remaining != 1 else ''} remaining)\n\n"
                + self._card_field_prompt()
            )

        self.payment_retries += 1
        if self.payment_retries >= MAX_PAYMENT_RETRIES:
            self.state = State.FAILED
            self._clear_card_from_db()
            return "We couldn't process your payment after multiple attempts. Please contact support."
        return "We encountered a temporary issue processing your payment. Please try again."
