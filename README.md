# Payment Collection AI Agent

A production-ready conversational AI agent that handles end-to-end payment collection — from account lookup and identity verification to card payment processing — built with a strict state machine, hybrid NLP extraction, Pydantic validation, and SQLite-backed session persistence.

---

## Table of Contents

1. [Setup](#setup)
2. [Running the Agent](#running-the-agent)
3. [Application Flow](#application-flow)
4. [Architecture](#architecture)
5. [Tool Calling & LLM Usage](#tool-calling--llm-usage)
6. [Design Decisions & Tradeoffs](#design-decisions--tradeoffs)
7. [Sample Conversations](#sample-conversations)
8. [Evaluation Approach](#evaluation-approach)
9. [What I Would Improve](#what-i-would-improve)

---

## Setup

### Prerequisites
- Python 3.10+
- [uv](https://docs.astral.sh/uv/) package manager
- Anthropic API key (with balance — used for name extraction only)

### Install

```bash
git clone <repo-url>
cd payment-app
uv sync
```

### Configure

```bash
cp .env.example .env
# Edit .env and set your key:
# ANTHROPIC_API_KEY=sk-ant-...
```

### File structure

```
payment-app/
├── agent.py          # Agent class — state machine + conversation logic
├── extractors.py     # Hybrid NLP extractors (regex-first, Claude fallback)
├── api_client.py     # HTTP wrapper for lookup and payment APIs
├── models.py         # Pydantic validation models + SQLAlchemy session store
├── cli.py            # Interactive terminal runner
├── eval.py           # Automated evaluation suite (17 test cases)
├── test_api.py       # Raw API smoke tests (no LLM needed)
├── requirements.txt
└── .env
```

---

## Running the Agent

### Interactive chat

```bash
uv run python cli.py
```

### Resume a crashed or interrupted session

```bash
uv run python cli.py --session <session-id>
```

The session ID is printed at startup. Every turn is persisted to `payments.db` (SQLite), so you can resume from exactly where you left off.

### Run API smoke tests (no LLM key needed)

```bash
uv run python test_api.py
```

Tests every endpoint and error code directly against the real payment API.

### Run automated evaluation suite

```bash
uv run python eval.py
```

Runs 17 scripted conversation scenarios end-to-end.

---

## Application Flow

The agent follows a strict, linear state machine. Each state has exactly one job. The user can type `back` at any point (except DONE/FAILED) to return to the previous step.

```
User says "hello"
        │
        ▼
┌─────────────┐
│    GREET    │  Welcomes user, explains 'back' command
└──────┬──────┘
       │
       ▼
┌──────────────┐
│ GET_ACCOUNT  │  Extracts Account ID (pure regex), calls /api/lookup-account
└──────┬───────┘
       │ account found
       ▼
┌──────────────┐
│ VERIFY_NAME  │  Claude extracts full name → strict == match (case-sensitive)
└──────┬───────┘  Max 3 attempts. Shows masked hint (N***** J***) on failure.
       │ name matched
       ▼
┌────────────────────┐
│ VERIFY_SECONDARY   │  Regex extracts DOB / Aadhaar last-4 / pincode
└──────┬─────────────┘  Strict == match. Max 3 attempts. No data exposed on failure.
       │ secondary matched → verified = True
       ▼
┌──────────────┐
│ SHOW_BALANCE │  Displays outstanding balance. Zero balance → DONE immediately.
└──────┬───────┘
       │
       ▼
┌─────────────┐
│  GET_AMOUNT │  Extracts payment amount (regex + Claude for word-numbers)
└──────┬──────┘  Validates: > 0, ≤ 2 decimal places, ≤ balance
       │
       ▼
┌──────────────────┐
│ GET_CARD_NUMBER  │  Card collected one field per turn.
├──────────────────┤  If user provides multiple fields in one message,
│  GET_CARD_CVV    │  all are absorbed and already-answered fields are skipped.
├──────────────────┤  Regex handles digits/expiry; Claude used only for
│  GET_CARD_EXPIRY │  cardholder name (and word CVVs like "one two three").
├──────────────────┤
│  GET_CARD_NAME   │  Bare input treated directly as name (no LLM needed).
└──────┬───────────┘
       │ all fields collected → Pydantic validates card
       ▼
   /api/process-payment
       │
       ├── success ──▶ ┌───────────────────┐
       │               │ AWAITING_RESTART   │  Shows recap + transaction ID.
       │               │                   │  Asks: another payment? (yes/no)
       │               └───────┬───────────┘
       │                       ├── yes → reset → GET_ACCOUNT (new transaction)
       │                       └── no  → DONE → CLI exits
       │
       └── failure ─▶  User-fixable error: re-collect specific card field
                        Terminal error: → FAILED state
```

### Back navigation map

| Current state | `back` goes to | What gets cleared |
|---|---|---|
| VERIFY_NAME | GET_ACCOUNT | account_id, account_data |
| VERIFY_SECONDARY | VERIFY_NAME | full_name |
| GET_CARD_NUMBER | GET_AMOUNT | amount |
| GET_CARD_CVV | GET_CARD_NUMBER | card_number |
| GET_CARD_EXPIRY | GET_CARD_CVV | cvv |
| GET_CARD_NAME | GET_CARD_EXPIRY | expiry_month, expiry_year |

---

## Architecture

### Modules

| File | Responsibility |
|---|---|
| `agent.py` | State machine, conversation routing, retry logic, back navigation |
| `extractors.py` | NLP field extraction — regex-first, Claude fallback only where needed |
| `api_client.py` | Thin HTTP wrapper with structured `APIError` for all failures |
| `models.py` | Pydantic models for field validation + SQLAlchemy `SessionStore` |
| `cli.py` | Terminal interface with session resume support |

### Data flow per turn

```
user_input
    │
    ├─ Back check ──────────────────────────────────▶ _handle_back()
    │
    ├─ State router ──────────────────────────────▶ _get_account()
    │                                                _verify_name()
    │                                                _verify_secondary()
    │                                                _get_amount()
    │                                                _get_card_field()
    │                                                _process_payment()
    │
    ├─ Extractor (NLP) ───── regex ──────────────▶ result or None
    │                    └── Claude (fallback) ──▶ result or None
    │
    ├─ Pydantic validator ────────────────────────▶ validated value or error message
    │
    ├─ API call (when ready) ─────────────────────▶ lookup_account() / process_payment()
    │
    └─ _save() ───────────────────────────────────▶ SQLite (payments.db)
```

### Session persistence

Every turn is persisted to `payments.db` after `next()` returns. The stored state includes:

- Current state (enum value as string)
- Account data from API (ground truth for verification)
- Collected user fields (account_id, full_name, dob, amount, card fields)
- Retry counters (name, secondary, payment)
- Full conversation history
- Verified flag (payment gate)

Card data is deleted from the database immediately after a successful or terminal-failed payment.

---

## Tool Calling & LLM Usage

### What "tool calling" means in this project

The spec uses the term loosely to mean **API integration** — deciding when to call an external API, constructing the right payload, and handling all responses. This project implements that through two explicit tool calls:

#### Tool 1 — `lookup_account` (`POST /api/lookup-account`)

**When called:** After a valid Account ID is extracted and Pydantic-validated, before asking for any identity information.

**What it does:** Fetches the account's ground-truth data (full name, DOB, Aadhaar last-4, pincode, balance). This data is stored in `self.account_data` and used internally for verification. It is **never echoed back to the user**.

**Error handling:**
- `account_not_found` → clear user message, stay in GET_ACCOUNT
- Network/server error → "temporary issue" message, no state change (user can retry)

#### Tool 2 — `process_payment` (`POST /api/process-payment`)

**When called:** Only after `self.verified == True` AND all four card fields pass Pydantic validation. The payment gate is checked in every handler that could reach this call.

**Payload constructed from:** validated `amount`, validated `card` fields, and `account_id`.

**Error handling:** Every API error code maps to a specific user message and a specific recovery action:

| Error code | User message | Recovery |
|---|---|---|
| `invalid_card` | Card number invalid | Clear card_number, re-ask |
| `invalid_cvv` | CVV invalid | Clear cvv, re-ask |
| `invalid_expiry` | Card expired/invalid | Clear expiry, re-ask |
| `invalid_amount` | Amount invalid | Clear amount, back to GET_AMOUNT |
| `insufficient_balance` | Amount too large | Clear amount, back to GET_AMOUNT |
| `invalid_args` | Generic invalid fields | Clear all card fields, restart card collection |

### Claude API usage (LLM)

Claude (`claude-haiku-4-5`) is used **only for NLP extraction** — never for validation, verification decisions, or API payload construction. The model is called with small, focused prompts returning a single value or NONE.

**Extraction strategy — hybrid, regex-first:**

| Field | Method | Claude called? |
|---|---|---|
| Account ID | Pure regex `ACC\d+` | ❌ Never |
| Date of birth | 4 regex strategies + dateutil, Claude only if all fail | Rarely |
| Aadhaar last-4 | Pure regex with keyword patterns | ❌ Never |
| Pincode | Pure regex (handles spaced digits `4 0 0 0 0 1`) | ❌ Never |
| Payment amount | Regex for numbers/keywords; Claude for word-numbers | Only for "a thousand rupees" |
| Card number | Pure regex (strips spaces/dashes) | ❌ Never |
| Card CVV | Regex + word-digit conversion (`one two three` → `123`) | ❌ Never |
| Card expiry | Regex for MM/YY, YYYY, and month names | ❌ Never |
| Cardholder name | State-aware direct assignment (bare input = name) | ❌ Never (in GET_CARD_NAME) |
| Full name | Claude (genuinely hard NLP) | ✅ Always |

**In the happy path, Claude is called exactly once** — to extract the user's full name during identity verification.

### Why we did not use formal LLM tool calling

Anthropic's Claude supports a formal **tool_use** pattern where you register function schemas with the model, and the model autonomously decides when to call them — emitting a `tool_use` block, receiving a `tool_result`, and continuing. This is powerful for general-purpose agents.

We deliberately chose **not** to use it here. The reasons:

**1. Verification must be deterministic, not model-driven**
The core security requirement is that verification (name `==` account name, secondary factor `==` account data) is enforced by Python code, not by a model that could hallucinate a match or skip the check. If Claude were in charge of deciding "has the user been verified?", there would be no guarantee. Our state machine guarantees `self.verified == True` before any payment code can run — that check is in every handler, not delegatable.

**2. Retry counting and state transitions cannot be trusted to the model**
If the model managed tool calls, it might call `process_payment` before collecting all card fields, forget the retry count across turns, or re-ask for information already provided. The state machine owns all of this with integer counters and explicit state transitions.

**3. Tool_use adds a round-trip per API call**
With formal tool calling: user message → Claude decides to call tool → your code executes → result fed back to Claude → Claude responds. That is two Claude API calls per tool invocation. Our approach: state machine decides → your code calls API directly → one Claude call total per turn (for name extraction only).

**4. Data privacy is easier to enforce in code**
With tool_use, Claude receives the full `lookup_account` response including DOB, Aadhaar last-4, and pincode — and might echo them in its response to the user. In our approach, Claude never sees this data at all. It lives only in `self.account_data` in Python memory and is compared using `==` in a single line of code.

**What the spec actually means by "tool calling"** is API integration done correctly: call the right endpoint at the right moment, construct a validated payload, and handle every error code with a specific user message and recovery action. That is exactly what `api_client.py` + the state machine handlers implement.

---

## Design Decisions & Tradeoffs

### 1. State machine over LLM orchestration

A pure LLM chatbot would require the model to decide what step it's on, which fields it still needs, and whether verification has passed — all non-deterministically. A state machine gives us:
- Guaranteed step ordering (verification before payment)
- Deterministic retry counting
- Testability (each state is a unit)
- No hallucinated verification passes

**Tradeoff accepted:** The conversation is less "natural" than a pure LLM chat. Users must answer questions in sequence.

### 2. Regex-first extraction, Claude as fallback

Running Claude for every field would cost ~6-8 API calls per happy-path conversation. Using regex for structured fields (IDs, digits, dates) reduces this to 1 call typically. Regex is also deterministic — "4321" will always extract as Aadhaar last-4 when there's an Aadhaar keyword, with no hallucination risk.

**Tradeoff accepted:** The regex patterns are complex and must be maintained. Edge cases that don't match any pattern fall back to Claude, adding latency for those cases.

### 3. Strict name matching (case-sensitive ==)

The spec explicitly requires strict matching. We show a masked hint (`N***** J***`) on failure to guide the user without exposing the actual name. This satisfies both the strict-match requirement and the "handle incorrect inputs with clear guidance" requirement.

**Tradeoff accepted:** Users who type names in lowercase (e.g., `nithin jain`) will fail. The hint explains this immediately.

### 4. Card collection one field per turn

Asking for all card fields at once in one prompt can overwhelm users and makes partial failure (one bad field) harder to handle. One field per turn means:
- The user always knows exactly what's being asked
- On API error, only the specific bad field is cleared and re-asked
- The user can provide multiple fields at once if they want (all are captured and prompts skipped)

### 5. SQLite for persistence, Pydantic for validation

SQLite requires no server, zero setup, and persists sessions across crashes. Pydantic validates every field before it reaches the API — card numbers must be 13-19 digits, expiry must not be in the past, amounts must be positive with ≤2 decimal places. This prevents entire classes of API errors before a network call is made.

---

## Sample Conversations

### 1. Successful end-to-end payment (DOB verification)

```
Agent: Hello! Welcome to the payment collection service.
       Please share your Account ID to get started.

You:   yeah my account is ACC1001 I think

Agent: Account ACC1001 found. Let's verify your identity.
       Could you please confirm your full name?

You:   my name is Nithin Jain

Agent: Thank you! To complete verification, please provide one of:
       • Your date of birth (e.g., 14 May 1990)
       • Last 4 digits of your Aadhaar number
       • Your registered pincode

You:   I was born on 14th May 1990

Agent: ✅ Identity verified successfully!
       Your outstanding balance is ₹1,250.75.
       How much would you like to pay? You can pay the full amount or a partial amount.

You:   just clear the full amount

Agent: Great! To process ₹1,250.75, I'll need your card details.
       Please enter your card number.

You:   the card number is 4532 0151 1283 0366

Agent: Got it. What's the CVV? (3-digit security code on the back of your card)

You:   CVV is one two three

Agent: What's the expiry date on your card? (e.g., 12/2027 or December 2027)

You:   expires December 2027

Agent: And finally, what's the cardholder name as it appears on the card?

You:   Nithin Jain

Agent: 🎉 Payment successful!

       ── Transaction Summary ──────────────────
       Account        : ACC1001
       Amount paid    : ₹1,250.75
       Transaction ID : txn_1778940514889_lanj7xm
       ─────────────────────────────────────────

       Thank you! Your payment has been recorded.
       Would you like to make another payment? (yes / no)

You:   no

Agent: Thank you for using our payment service. Goodbye! 👋
```

---

### 2. Verification failure — name retries exhausted

```
Agent: Account ACC1001 found. Let's verify your identity.
       Could you please confirm your full name?

You:   John Smith

Agent: The name doesn't match our records for account ACC1001.
       Name format: N***** J*** (capitalised, exactly as registered).
       (2 attempts remaining — type 'back' to change Account ID)

You:   johnny jain

Agent: The name doesn't match our records for account ACC1001.
       Name format: N***** J*** (capitalised, exactly as registered).
       (1 attempt remaining — type 'back' to change Account ID)

You:   neethin jain

Agent: We were unable to verify your identity after multiple attempts.
       This session has been closed for security. Please contact support.
```

---

### 3. Payment failure — invalid card, then expired

```
[After verification and amount selection of ₹500]

Agent: Please enter your card number.

You:   1234567890123456

Agent: Got it. What's the CVV?
You:   123
Agent: What's the expiry date?
You:   12/2027
Agent: And finally, the cardholder name?
You:   Nithin Jain

Agent: ⚠️ The card number appears to be invalid. Please re-enter your card number.
       (1 attempt remaining)
       Please enter your card number.

You:   4532 0151 1283 0366
Agent: Got it. What's the CVV?
You:   123
Agent: What's the expiry date?
You:   01/2020

Agent: ⚠️ Payment failed: The card expiry is invalid or the card has expired.
       Maximum payment attempts reached. Please contact support for assistance.
```

---

### 4. Edge case — back navigation and word amount

```
Agent: Account ACC1001 found. Could you please confirm your full name?

You:   wrong account, go back

Agent: No problem. Please share your Account ID.

You:   ACC1002

Agent: Account ACC1002 found. Could you please confirm your full name?

You:   Rajarajeswari Balasubramaniam

Agent: Thank you! To complete verification, please provide one of: ...

You:   pincode is 400002

Agent: ✅ Identity verified successfully!
       Your outstanding balance is ₹540.00.

You:   just clear the full amount

Agent: Great! To process ₹540.00, I'll need your card details. ...

[Card collection proceeds normally]
```

---

## Evaluation Approach

Run the full suite:

```bash
uv run python eval.py
```

### Test cases (17 total)

| # | Scenario | What's verified |
|---|---|---|
| 1 | Happy path — full payment, DOB | End-to-end success, one field per card turn |
| 2 | Happy path — partial payment, Aadhaar | Correct amount, Aadhaar extraction |
| 3 | Happy path — pincode, all card fields at once | Multi-field absorption, prompt skipping |
| 4 | Long name, word amount ("just clear the full amount") | Name extraction, amount parsing |
| 5 | Zero balance (ACC1003) | No payment step triggered |
| 6 | Leap year DOB valid (1988-02-29) | Feb 29 accepted for ACC1004 |
| 7 | Leap year DOB invalid (1989-02-29) | Non-leap date correctly rejected |
| 8 | Account not found | Clear error, no crash |
| 9 | Name retries exhausted | FAILED state after 3 wrong names |
| 10 | Secondary retries exhausted | FAILED after 3 wrong secondary values |
| 11 | Invalid card number (Luhn fail) | API error handled, retry offered |
| 12 | Amount exceeds balance | Error + re-prompt for amount |
| 13 | Privacy — sensitive data never exposed | DOB/Aadhaar/pincode not in any response |
| 14 | Back — change account ID | State reset correctly, account re-asked |
| 15 | Back — reenter name after wrong attempt | Account ID re-asked, full re-verification |
| 16 | "Aadhaar ends with 9876, shall I give pincode instead?" | Aadhaar extracted, then pincode used |
| 17 | Card number with spaces ("4532 0151 1283 0366") | Spaces stripped correctly |

### What "correct" means per step

| Step | Correct means |
|---|---|
| Account lookup | Right API called exactly once with validated account_id |
| Name verification | Strict == match enforced; retries counted; name not echoed |
| Secondary verification | Any one matching factor passes; sensitive values never revealed |
| Payment gate | No payment API call can occur while `verified == False` |
| Card collection | All four fields collected before payment; missing ones re-asked specifically |
| Payment | Correct payload constructed; every error code handled with actionable message |
| Recap | Transaction ID shown; restart offered; card data cleared from DB |

### Metrics

- **Test case pass rate:** 17/17 target
- **Turn accuracy:** correct response content per turn
- **Privacy compliance:** 0 responses containing DOB/Aadhaar/pincode values
- **Payment gate integrity:** verified=False always blocks payment states

### Where the agent struggles

1. **Name extraction edge cases** — Claude occasionally fails to extract a name from very short or stylised inputs (e.g., `"jain nithin"` reversed). The raw-input fallback catches this but the name will then fail the strict match.
2. **DOB ambiguity** — `"05/14/90"` (US format) vs `"14/05/90"` (Indian format) — the extractor assumes day-first (Indian), which could mis-parse US-format dates.
3. **Word amount edge cases** — "half the balance" or "pay two-fifty" requires Claude, which adds latency and may mis-parse colloquial expressions.
4. **Rate limits** — Claude API calls will fail gracefully (return None) on rate limit, which falls back to raw-input handling. This is correct but means the extractor silently degrades.

---

## What I Would Improve With More Time

1. **Streaming responses** — Stream Claude output for faster perceived latency on name extraction turns.

2. **Confidence thresholds** — When the extractor is uncertain (e.g., dateutil parsed something ambiguous), ask the user to confirm before storing.

3. **Idempotency key for payments** — Generate a UUID per payment attempt and pass it in headers to prevent double-charges on network retry.

4. **Audit logging** — Log state transitions (not card data) to a separate audit table for debugging production issues.

5. **Rate limiting + backoff** — Implement exponential backoff on Claude rate limits rather than silently returning None.

6. **Multi-language support** — Claude handles Hindi/regional language inputs well; the extractor prompts could be extended to handle regional date formats and name conventions natively.

7. **Session expiry** — Auto-expire sessions older than N hours from the DB to prevent stale state accumulation.

8. **Structured logging** — Replace `print`/`logging` with structured JSON logs for production observability.