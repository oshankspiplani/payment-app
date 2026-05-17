import json
import sys
import requests

BASE_URL = "https://se-payment-verification-api.service.external.usea2.aws.prodigaltech.com"
TIMEOUT  = 15

GREEN  = "\033[92m"
RED    = "\033[91m"
YELLOW = "\033[93m"
BOLD   = "\033[1m"
RESET  = "\033[0m"

passed = 0
failed = 0


def post(endpoint: str, payload: dict) -> tuple[int, dict]:
    url = f"{BASE_URL}{endpoint}"
    resp = requests.post(url, json=payload, timeout=TIMEOUT)
    try:
        body = resp.json()
    except Exception:
        body = {"raw": resp.text}
    return resp.status_code, body


def check(label: str, condition: bool, detail: str = ""):
    global passed, failed
    if condition:
        print(f"  {GREEN}✓ PASS{RESET}  {label}")
        passed += 1
    else:
        print(f"  {RED}✗ FAIL{RESET}  {label}")
        if detail:
            print(f"         {YELLOW}→ {detail}{RESET}")
        failed += 1


def section(title: str):
    print(f"\n{BOLD}{'─'*60}{RESET}")
    print(f"{BOLD}  {title}{RESET}")
    print(f"{BOLD}{'─'*60}{RESET}")


#  1. ACCOUNT LOOKUP


section("POST /api/lookup-account")

# 1a. Valid account
print("\n[1a] Valid account — ACC1001")
status, body = post("/api/lookup-account", {"account_id": "ACC1001"})
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("status 200",                 status == 200,                  f"got {status}")
check("account_id returned",        body.get("account_id") == "ACC1001")
check("full_name present",          "full_name"    in body)
check("dob present",                "dob"          in body)
check("aadhaar_last4 present",      "aadhaar_last4" in body)
check("pincode present",            "pincode"      in body)
check("balance present",            "balance"      in body)
check("balance is Nithin's ₹1250.75", body.get("balance") == 1250.75)

# 1b. Valid account — long name
print("\n[1b] Valid account — ACC1002 (long name)")
status, body = post("/api/lookup-account", {"account_id": "ACC1002"})
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("status 200",                 status == 200,                  f"got {status}")
check("full_name is Rajarajeswari", "Rajarajeswari" in body.get("full_name", ""))

# 1c. Zero-balance account
print("\n[1c] Zero-balance account — ACC1003")
status, body = post("/api/lookup-account", {"account_id": "ACC1003"})
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("status 200",                 status == 200,                  f"got {status}")
check("balance is 0",               body.get("balance") == 0.0,     f"got {body.get('balance')}")

# 1d. Leap-year DOB account
print("\n[1d] Leap-year DOB — ACC1004 (Rahul Mehta, 1988-02-29)")
status, body = post("/api/lookup-account", {"account_id": "ACC1004"})
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("status 200",                 status == 200,                  f"got {status}")
check("dob is leap-year date",      body.get("dob") == "1988-02-29", f"got {body.get('dob')}")

# 1e. Non-existent account
print("\n[1e] Non-existent account — ACC9999")
status, body = post("/api/lookup-account", {"account_id": "ACC9999"})
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("status 404",                 status == 404,                  f"got {status}")
check("error_code account_not_found", body.get("error_code") == "account_not_found")

# 1f. Missing account_id field
print("\n[1f] Missing account_id field")
status, body = post("/api/lookup-account", {})
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("non-200 status",             status != 200,                  f"got {status}")



#  2. PROCESS PAYMENT — SUCCESS CASES


section("POST /api/process-payment — success cases")

GOOD_CARD = {
    "cardholder_name": "Nithin Jain",
    "card_number":     "4532015112830366",
    "cvv":             "123",
    "expiry_month":    12,
    "expiry_year":     2027,
}

# 2a. Full payment
print("\n[2a] Full payment — ACC1001, ₹1250.75")
status, body = post("/api/process-payment", {
    "account_id": "ACC1001",
    "amount": 1250.75,
    "payment_method": {"type": "card", "card": GOOD_CARD},
})
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("status 200",                 status == 200,                  f"got {status}")
check("success true",               body.get("success") == True)
check("transaction_id present",     "transaction_id" in body)
check("transaction_id non-empty",   bool(body.get("transaction_id")))

# 2b. Partial payment
print("\n[2b] Partial payment — ACC1001, ₹500.00")
status, body = post("/api/process-payment", {
    "account_id": "ACC1001",
    "amount": 500.00,
    "payment_method": {"type": "card", "card": GOOD_CARD},
})
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("status 200",                 status == 200,                  f"got {status}")
check("success true",               body.get("success") == True)
check("transaction_id present",     "transaction_id" in body)

# 2c. ACC1002 payment
print("\n[2c] Full payment — ACC1002, ₹540.00")
status, body = post("/api/process-payment", {
    "account_id": "ACC1002",
    "amount": 540.00,
    "payment_method": {"type": "card", "card": {
        "cardholder_name": "Rajarajeswari Balasubramaniam",
        "card_number": "4532015112830366",
        "cvv": "123",
        "expiry_month": 12,
        "expiry_year": 2027,
    }},
})
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("status 200",                 status == 200,                  f"got {status}")
check("success true",               body.get("success") == True)



#  3. PROCESS PAYMENT — FAILURE CASES (API error codes)


section("POST /api/process-payment — error codes")

def pay(account_id, amount, card_override=None):
    card = {**GOOD_CARD, **(card_override or {})}
    return post("/api/process-payment", {
        "account_id": account_id,
        "amount": amount,
        "payment_method": {"type": "card", "card": card},
    })

# 3a. Insufficient balance
print("\n[3a] insufficient_balance — amount > balance")
status, body = pay("ACC1001", 99999.00)
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("non-200 status",             status != 200,                  f"got {status}")
check("error_code insufficient_balance", body.get("error_code") == "insufficient_balance",
      f"got {body.get('error_code')}")

# 3b. Invalid card — wrong Luhn
print("\n[3b] invalid_card — bad Luhn number")
status, body = pay("ACC1001", 100.00, {"card_number": "1234567890123456"})
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("non-200 status",             status != 200,                  f"got {status}")
check("error_code invalid_card",    body.get("error_code") == "invalid_card",
      f"got {body.get('error_code')}")

# 3c. Invalid CVV — wrong length
print("\n[3c] invalid_cvv — 2-digit CVV")
status, body = pay("ACC1001", 100.00, {"cvv": "12"})
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("non-200 status",             status != 200,                  f"got {status}")
check("error_code is card error",   body.get("error_code") in ("invalid_cvv", "invalid_args"),
      f"got {body.get('error_code')} — API uses invalid_args for bad CVV")

# 3d. Invalid expiry — expired card
print("\n[3d] invalid_expiry — expired card (2020)")
status, body = pay("ACC1001", 100.00, {"expiry_month": 1, "expiry_year": 2020})
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("non-200 status",             status != 200,                  f"got {status}")
check("error_code is expiry error", body.get("error_code") in ("invalid_expiry", "invalid_args"),
      f"got {body.get('error_code')} — API uses invalid_args for expired card")

# 3e. Invalid amount — zero
print("\n[3e] invalid_amount — zero")
status, body = pay("ACC1001", 0)
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("non-200 status",             status != 200,                  f"got {status}")
check("error_code invalid_amount",  body.get("error_code") == "invalid_amount",
      f"got {body.get('error_code')}")

# 3f. Invalid amount — negative
print("\n[3f] invalid_amount — negative")
status, body = pay("ACC1001", -50)
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("non-200 status",             status != 200,                  f"got {status}")
check("error_code is amount error", body.get("error_code") in ("invalid_amount", "invalid_args"),
      f"got {body.get('error_code')} — API uses invalid_args for negative amounts")

# 3g. Invalid amount — more than 2 decimal places
print("\n[3g] invalid_amount — 3 decimal places")
status, body = pay("ACC1001", 100.123)
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("non-200 status",             status != 200,                  f"got {status}")
check("error_code invalid_amount",  body.get("error_code") == "invalid_amount",
      f"got {body.get('error_code')}")

# 3h. Zero balance account — any amount fails
print("\n[3h] insufficient_balance — ACC1003 has ₹0 balance")
status, body = pay("ACC1003", 1.00)
print(f"     Status: {status}  |  Body: {json.dumps(body)}")
check("non-200 status",             status != 200,                  f"got {status}")
check("error_code insufficient_balance", body.get("error_code") == "insufficient_balance",
      f"got {body.get('error_code')}")



#  SUMMARY


total = passed + failed
print(f"\n{'━'*60}")
print(f"{BOLD}  API TEST RESULTS: {passed}/{total} passed{RESET}")
print(f"{'━'*60}")

if failed > 0:
    print(f"\n{RED}  {failed} test(s) failed. Check API connectivity and endpoint behaviour.{RESET}\n")
    sys.exit(1)
else:
    print(f"\n{GREEN}  All API tests passed. The endpoints are working correctly.{RESET}\n")
