"""
extractors.py — Hybrid field extractors.

Strategy per field:
  • account_id    → pure regex (ACC digits). No LLM needed.
  • dob           → dateutil first (handles all common formats without LLM),
                    falls back to Claude only for ambiguous natural language.
  • aadhaar_last4 → pure regex. No LLM needed.
  • pincode       → pure regex (handles spaced digits too). No LLM needed.
  • amount        → regex first for plain numbers/keywords,
                    Claude only for word-numbers ("a thousand rupees").
  • card_details  → regex for number/CVV/expiry (pure digits),
                    Claude only for cardholder name and word CVVs.
  • full_name     → Claude only (genuinely hard NLP task).

This minimises API calls: in the happy path, Claude is called only once
(for the name during verification). Card details may call Claude once more
if the cardholder name needs extraction.
"""

import json
import logging
import os
import re
from datetime import date, datetime
from typing import Optional

import anthropic
from dateutil import parser as dateutil_parser
from dateutil.parser import ParserError
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)

_client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
_MODEL  = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5")


# Claude helper 

def _ask(prompt: str, max_tokens: int = 64) -> str:
    try:
        msg = _client.messages.create(
            model=_MODEL,
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        return msg.content[0].text.strip()
    except anthropic.RateLimitError as exc:
        logger.error("Claude rate limit: %s", exc)
        return ""
    except anthropic.APIError as exc:
        logger.error("Claude API error: %s", exc)
        return ""
    except Exception as exc:
        logger.error("Unexpected error calling Claude: %s", exc)
        return ""


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
    return text.strip()


# Month name lookup (used by DOB and expiry parsing) 

_MONTH_NAMES = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4,  "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}


def _validate_date(y: int, m: int, d: int) -> Optional[str]:
    """Return YYYY-MM-DD if the date is real, else None."""
    try:
        date(y, m, d)
        return f"{y:04d}-{m:02d}-{d:02d}"
    except ValueError:
        return None



#  1. Account ID — pure regex, zero API calls


def extract_account_id(text: str) -> Optional[str]:
    """
    Handles: 'ACC1001', 'acc 1001', 'ACC 1001', 'account is ACC1001 I think'.
    Pure regex — no API call ever needed.
    """
    
    normalised = re.sub(r"(?i)(acc)\s+(\d+)", r"\1\2", text)
    m = re.search(r"(?i)\bACC\d+\b", normalised)
    if m:
        return m.group(0).upper().replace(" ", "")
    return None



#  2. Full name — Claude only (genuinely hard NLP)


def extract_full_name(text: str) -> Optional[str]:
    """
    Extracts a person's full name. Handles nicknames, mixed context.
    This is the one field that genuinely requires LLM reasoning.
    """
    prompt = f"""Extract the person's full name from the user message below.
Context: payment verification — user provides their name, possibly with DOB/Aadhaar/pincode.

Examples:
- "my name is Nithin Jain" → Nithin Jain
- "it's Nithin, Nithin Jain" → Nithin Jain
- "you can call me Raja but my full name is Rajarajeswari Balasubramaniam" → Rajarajeswari Balasubramaniam
- "Nithin Jain" → Nithin Jain
- "Wrong Name" → Wrong Name
- "DOB is 14th May 1990" → NONE
- "400001" → NONE

User message: "{text}"

Rules:
- Return ONLY the full name, preserving the user's capitalisation exactly.
- If nickname and full name both given, return the FULL name.
- If no name present, return exactly: NONE

Reply:"""
    raw = _ask(prompt, max_tokens=64).strip()
    if raw.upper() == "NONE" or not raw:
        return None
    return raw



#  3. Date of birth — dateutil first, Claude fallback only if needed


def extract_dob(text: str) -> Optional[str]:
    """
    Tries pure Python parsing before calling Claude.

    Regex handles (no API):
      1990-05-14  /  14-05-1990  /  14/05/1990  /  14.05.1990
      14th May 1990  /  May 14 1990  /  May 14, 1990
      14 May 90  (2-digit year → 19xx)

    Claude is only called if none of the above match.
    Calendar validity (leap years) always checked by Python's date().
    """
    # Strategy 1: already in YYYY-MM-DD — return immediately, no parsing 
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if m:
        result = _validate_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if result:
            return result

    # Strategy 2: DD-MM-YYYY / DD/MM/YYYY / DD.MM.YYYY
    m = re.search(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})\b", text)
    if m:
        result = _validate_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if result:
            return result

    # Strategy 3: "14th May 1990" / "May 14, 1990" / "14 May 90" 
    # Build pattern from month names
    month_pat = "|".join(sorted(_MONTH_NAMES.keys(), key=len, reverse=True))
    # DD(th/st/nd/rd) MonthName YYYY
    m = re.search(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({month_pat})\s+(\d{{2,4}})\b",
        text, re.IGNORECASE
    )
    if m:
        d_val = int(m.group(1))
        mo    = _MONTH_NAMES.get(m.group(2).lower())
        yr    = int(m.group(3))
        if yr < 100:
            yr += 1900
        if mo:
            result = _validate_date(yr, mo, d_val)
            if result:
                return result

    # MonthName DD(th/st/nd/rd), YYYY
    m = re.search(
        rf"\b({month_pat})\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{2,4}})\b",
        text, re.IGNORECASE
    )
    if m:
        mo    = _MONTH_NAMES.get(m.group(1).lower())
        d_val = int(m.group(2))
        yr    = int(m.group(3))
        if yr < 100:
            yr += 1900
        if mo:
            result = _validate_date(yr, mo, d_val)
            if result:
                return result

    # Strategy 4: dateutil as final regex fallback
    # Strip non-date words first to reduce false positives
    cleaned = re.sub(r"(?i)\b(dob|born|birth|date of birth|my|is|was|on)\b", " ", text).strip()
    if cleaned:
        try:
            parsed = dateutil_parser.parse(cleaned, dayfirst=True, yearfirst=False)
            # Only trust it if a year was actually found in the text
            if re.search(r"\b\d{4}\b", cleaned) or re.search(r"\b\d{2}\b", cleaned):
                yr, mo, d_val = parsed.year, parsed.month, parsed.day
                if yr < 100:
                    yr += 1900
                result = _validate_date(yr, mo, d_val)
                if result:
                    return result
        except (ParserError, ValueError, OverflowError):
            pass

    # Strategy 5: Claude fallback for truly ambiguous natural language
    logger.debug("extract_dob: falling back to Claude for: %r", text)
    prompt = f"""Extract the date of birth from this message and convert to YYYY-MM-DD.
For 2-digit years, assume 19xx (e.g. 90 → 1990).
If no date of birth is present, return: NONE

Message: "{text}"
Reply with ONLY the date in YYYY-MM-DD format or NONE:"""
    raw = _ask(prompt, max_tokens=20).strip()
    if raw.upper() == "NONE" or not raw:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", raw)
    if m:
        return _validate_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None



#  4. Aadhaar last-4 — pure regex, zero API calls


def extract_aadhaar_last4(text: str) -> Optional[str]:
    """
    Handles: 'last four of aadhaar is 4321', 'aadhaar ends with 9876',
             'aadhaar last 4: 2468', '4321' (standalone 4-digit context).
    Pure regex — no API call.
    """
    # Explicit aadhaar keyword + 4 digits
    m = re.search(
        r"(?i)(?:aadhaar|aadhar|adhar)\s*(?:last\s*4|last\s*four|ends?\s*(?:with|in)|:)?\s*[:\-]?\s*(\d{4})\b",
        text
    )
    if m:
        return m.group(1)

    # "last 4 is 4321" / "last four: 4321"
    m = re.search(r"(?i)last\s*(?:4|four)\s*(?:digits?)?\s*(?:is|are|:)?\s*(\d{4})\b", text)
    if m:
        return m.group(1)

    # Standalone 4-digit number ONLY when no 6-digit pincode is present
    # (avoids false positives with pincodes)
    if not re.search(r"\b\d{6}\b", text):
        m = re.search(r"\b(\d{4})\b", text)
        if m:
            return m.group(1)

    return None



#  5. Pincode — pure regex, zero API calls


def extract_pincode(text: str) -> Optional[str]:
    """
    Handles: 'pincode 400001', '4 0 0 0 0 1' (spaced digits), '400001'.
    Pure regex — no API call.
    """
    
    m = re.search(r"(?i)(?:pincode|pin\s*code|pin)\s*[:\-]?\s*([\d\s]{6,11})\b", text)
    if m:
        digits = re.sub(r"\s+", "", m.group(1))
        if re.match(r"^\d{6}$", digits):
            return digits

    # Spaced 6 single digits: "4 0 0 0 0 1"
    m = re.search(r"\b(\d)\s(\d)\s(\d)\s(\d)\s(\d)\s(\d)\b", text)
    if m:
        return "".join(m.groups())

    # Standalone 6-digit number
    m = re.search(r"\b(\d{6})\b", text)
    if m:
        return m.group(1)

    return None



#  6. Amount — regex first, Claude only for word-numbers


_FULL_KEYWORDS = re.compile(
    r"(?i)\b(full|everything|all|entire|clear|complete|whole)\b"
)
_WORD_NUMBERS = re.compile(
    r"(?i)\b(thousand|hundred|lakh|crore|million|zero|one|two|three|four|"
    r"five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|forty|fifty|"
    r"sixty|seventy|eighty|ninety)\b"
)

def extract_amount(text: str, outstanding_balance: float) -> Optional[float]:
    """
    Regex handles: '500', '₹1,000', '500.50', 'full amount', 'everything'.
    Claude handles: 'a thousand rupees', 'five hundred'.
    """
    # Full-payment keywords
    if _FULL_KEYWORDS.search(text):
        return outstanding_balance

    # Numeric amount with optional currency symbol and commas
    m = re.search(r"[₹Rs.]?\s*([\d,]+(?:\.\d{1,2})?)", text)
    if m:
        try:
            return float(m.group(1).replace(",", ""))
        except ValueError:
            pass

    # Word-numbers → Claude
    if _WORD_NUMBERS.search(text):
        prompt = f"""Convert the payment amount in this message to a number.
Outstanding balance: {outstanding_balance}
Message: "{text}"
Return ONLY the number (e.g. 1000.0) or NONE:"""
        raw = _ask(prompt, max_tokens=20).strip()
        if raw.upper() != "NONE" and raw:
            try:
                return float(raw.replace(",", ""))
            except ValueError:
                pass

    return None



#  7. Card details — regex for structured fields, Claude for name + word CVV

_DIGIT_WORDS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}

def _words_to_digits(text: str) -> str:
    """'one two three' → '123'"""
    result = text
    for word, digit in _DIGIT_WORDS.items():
        result = re.sub(rf"\b{word}\b", digit, result, flags=re.IGNORECASE)
    return result


def extract_card_details(text: str) -> dict:
    """
    Regex extracts: card_number, cvv (including word-digits), expiry.
    Claude extracts: cardholder_name (and any remaining unparsed fields).
    This typically avoids a Claude call for all-numeric card inputs.
    """
    result: dict = {
        "card_number": None, "cvv": None,
        "expiry_month": None, "expiry_year": None, "cardholder_name": None,
    }

    # Card number: 13–19 contiguous digits (with optional spaces/dashes)
    m = re.search(r"\b(\d[\d\s\-]{11,21}\d)\b", text)
    if m:
        digits = re.sub(r"[\s\-]", "", m.group(1))
        if 13 <= len(digits) <= 19:
            result["card_number"] = digits

    # CVV: explicit keyword + 3–4 digits or word-digits 
    m = re.search(r"(?i)\bcvv\s*(?:is|:)?\s*(\d{3,4})\b", text)
    if m:
        result["cvv"] = m.group(1)
    else:
        # Keyword + word-digits ("CVV is one two three")
        m = re.search(
            r"(?i)\bcvv\s*(?:is|:)?\s*((?:(?:zero|one|two|three|four|five|"
            r"six|seven|eight|nine)\s*){3,4})",
            text
        )
        if m:
            digits = re.sub(r"\s+", "", _words_to_digits(m.group(1)))
            if re.match(r"^\d{3,4}$", digits):
                result["cvv"] = digits

    # Expiry: MM/YY, MM/YYYY, "December 2027", "Dec 2027" 

    m = re.search(r"\b(0?[1-9]|1[0-2])[/\-](\d{2,4})\b", text)
    if m:
        mo = int(m.group(1))
        yr = int(m.group(2))
        if yr < 100:
            yr += 2000
        result["expiry_month"] = mo
        result["expiry_year"]  = yr

    # "December 2027" / "Dec 27"
    if not result["expiry_month"]:
        month_pat = "|".join(sorted(_MONTH_NAMES.keys(), key=len, reverse=True))
        m = re.search(rf"(?i)\b({month_pat})\s+(\d{{2,4}})\b", text)
        if m:
            mo = _MONTH_NAMES.get(m.group(1).lower())
            yr = int(m.group(2))
            if yr < 100:
                yr += 2000
            if mo:
                result["expiry_month"] = mo
                result["expiry_year"]  = yr

    # Cardholder name: regex can't do this — always use Claude
    # But only call if we couldn't parse it from context clues
    name_m = re.search(r"(?i)(?:name\s+(?:on\s+(?:card\s+)?(?:is)?|is)|cardholder\s*(?:name\s*)?(?:is)?)\s*[:\-]?\s*([A-Z][a-zA-Z\s]+)", text)
    if name_m:
        result["cardholder_name"] = name_m.group(1).strip()
    else:
        # Check if the text contains ONLY a name (no card digits) — skip Claude
        # Otherwise call Claude for cardholder name extraction
        has_card_digits = bool(result["card_number"])
        if has_card_digits or re.search(r"(?i)\bname\b", text):
            prompt = f"""From this payment card message, extract only the cardholder name (the person's name as it appears on the card).
Message: "{text}"
Return ONLY the cardholder name, or NONE if not present:"""
            raw = _ask(prompt, max_tokens=32).strip()
            if raw.upper() != "NONE" and raw:
                result["cardholder_name"] = raw

    return result
