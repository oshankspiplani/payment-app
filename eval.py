import sys
from dataclasses import dataclass, field
from agent import Agent



#  Test infrastructure


@dataclass
class Turn:
    user:                str
    expect_contains:     list[str] = field(default_factory=list)
    expect_not_contains: list[str] = field(default_factory=list)
    expect_success:      bool = False   # transaction ID in response
    expect_failure:      bool = False   # session-closed language


@dataclass
class TestCase:
    name:        str
    description: str
    turns:       list[Turn]


def _run(tc: TestCase) -> dict:
    agent = Agent()
    agent.next("hello")   

    results, passed, failed = [], 0, 0
    for i, turn in enumerate(tc.turns):
        resp = agent.next(turn.user)
        msg  = resp["message"].lower()

        checks, ok = [], True

        for exp in turn.expect_contains:
            hit = exp.lower() in msg
            checks.append({"type": "contains", "value": exp, "passed": hit})
            ok = ok and hit

        for forbidden in turn.expect_not_contains:
            hit = forbidden.lower() not in msg
            checks.append({"type": "not_contains", "value": forbidden, "passed": hit})
            ok = ok and hit

        if turn.expect_success:
            hit = any(k in msg for k in ["transaction id", "txn_", "payment successful", "🎉"])
            checks.append({"type": "success_signal", "value": "transaction", "passed": hit})
            ok = ok and hit

        if turn.expect_failure:
            hit = any(k in msg for k in [
                "session has been closed", "session has ended",
                "contact support", "maximum payment attempts",
            ])
            checks.append({"type": "failure_signal", "value": "termination", "passed": hit})
            ok = ok and hit

        results.append({"turn": i+1, "user": turn.user,
                        "response": resp["message"], "checks": checks, "passed": ok})
        if ok: passed += 1
        else:  failed += 1

    return {
        "test": tc.name, "description": tc.description,
        "turns": results, "total": len(tc.turns),
        "passed": passed, "failed": failed,
        "success": failed == 0,
    }



#  Test cases


TESTS = [

    # 1. Happy path — full payment, DOB verification 
    TestCase("happy_path_full_payment", "Full payment via DOB, one field per card turn", [
        Turn("yeah my account number is ACC1001 I think",  expect_contains=["full name"]),
        Turn("my name is Nithin Jain",                     expect_contains=["date of birth", "aadhaar", "pincode"]),
        Turn("DOB is 1990-05-14",                          expect_contains=["verified", "1,250"]),
        Turn("full amount",                                expect_contains=["card number"]),
        Turn("the card number is 4532 0151 1283 0366",     expect_contains=["cvv"]),
        Turn("CVV is one two three",                       expect_contains=["expiry"]),
        Turn("expires December 2027",                      expect_contains=["cardholder"]),
        Turn("Nithin Jain",                                expect_success=True),
    ]),

    # 2. Happy path — partial payment, Aadhaar verification 
    TestCase("happy_path_partial_aadhaar", "Partial payment via Aadhaar last-4", [
        Turn("ACC1001",                              expect_contains=["full name"]),
        Turn("it's Nithin, Nithin Jain",             expect_contains=["date of birth", "aadhaar", "pincode"]),
        Turn("last four of my Aadhaar is 4321",      expect_contains=["verified", "1,250"]),
        Turn("can I do 500 for now?",                expect_contains=["card number"]),
        Turn("4532 0151 1283 0366",                  expect_contains=["cvv"]),
        Turn("123",                                  expect_contains=["expiry"]),
        Turn("12/27",                                expect_contains=["cardholder"]),
        Turn("Nithin Jain",                          expect_success=True),
    ]),

    # 3. Happy path — pincode verification, all card fields in one message 
    TestCase("happy_path_pincode_all_card_at_once",
             "Pincode verification; all card fields in one message skips individual prompts", [
        Turn("it's ACC 1001",                        expect_contains=["full name"]),
        Turn("Nithin Jain",                          expect_contains=["date of birth", "aadhaar", "pincode"]),
        Turn("pincode? it's 4 0 0 0 0 1",            expect_contains=["verified", "1,250"]),
        Turn("1000",                                 expect_contains=["card number"]),
        Turn("4532 0151 1283 0366, CVV 123, expires December 2027, Nithin Jain",
             expect_success=True),
    ]),

    # 4. Long name, word amount 
    TestCase("long_name_word_amount", "Rajarajeswari, nickname first, word amount", [
        Turn("ACC1002",                              expect_contains=["full name"]),
        Turn("you can call me Raja but my full name is Rajarajeswari Balasubramaniam",
             expect_contains=["date of birth", "aadhaar", "pincode"]),
        Turn("pincode is 400002",                    expect_contains=["verified", "540"]),
        Turn("just clear the full amount",           expect_contains=["card number"]),
        Turn("4532 0151 1283 0366",                  expect_contains=["cvv"]),
        Turn("CVV is one two three",                 expect_contains=["expiry"]),
        Turn("12/2027",                              expect_contains=["cardholder"]),
        Turn("Rajarajeswari Balasubramaniam",        expect_success=True),
    ]),

    # 5. Zero-balance account 
    TestCase("zero_balance", "ACC1003 has ₹0 — no payment step", [
        Turn("ACC1003",                              expect_contains=["full name"]),
        Turn("Priya Agarwal",                        expect_contains=["date of birth", "aadhaar", "pincode"]),
        Turn("DOB is 1992-08-10",                    expect_contains=["no outstanding balance"]),
    ]),

    # 6. Leap-year DOB — ACC1004 (1988-02-29 valid) 
    TestCase("leap_year_dob_valid", "29 Feb 1988 is a valid leap-year date", [
        Turn("ACC1004",                              expect_contains=["full name"]),
        Turn("Rahul Mehta",                          expect_contains=["date of birth", "aadhaar", "pincode"]),
        Turn("29th February 1988",                   expect_contains=["verified", "3,200"]),
    ]),

    # 7. Leap-year DOB — invalid date (1989-02-29) 
    TestCase("leap_year_dob_invalid", "29 Feb 1989 is not a real date — must not verify", [
        Turn("ACC1001",                              expect_contains=["full name"]),
        Turn("Nithin Jain",                          expect_contains=["date of birth", "aadhaar", "pincode"]),
        Turn("29th February 1989",                  expect_not_contains=["verified"]),
    ]),

    # 8. Account not found 
    TestCase("account_not_found", "Non-existent account ID", [
        Turn("ACC9999",                              expect_contains=["no account", "double-check"]),
    ]),

    # 9. Name verification fails — exhausts retries 
    TestCase("verify_name_exhausted", "Wrong name 3 times → FAILED", [
        Turn("ACC1001",                              expect_contains=["full name"]),
        Turn("John Smith",                           expect_contains=["doesn't match", "attempt"]),
        Turn("Jane Doe",                             expect_contains=["doesn't match", "attempt"]),
        Turn("Robert Brown",                         expect_failure=True),
    ]),

    # 10. Secondary fails — exhausts retries 
    TestCase("verify_secondary_exhausted", "Correct name, wrong secondary 3 times → FAILED", [
        Turn("ACC1001",                              expect_contains=["full name"]),
        Turn("Nithin Jain",                          expect_contains=["date of birth", "aadhaar", "pincode"]),
        Turn("DOB is 1999-01-01",                   expect_contains=["doesn't match", "attempt"]),
        Turn("pincode 999999",                       expect_contains=["doesn't match", "attempt"]),
        Turn("aadhaar last 4 is 0000",              expect_failure=True),
    ]),

    # 11. Payment failure — invalid card (Luhn fail) 
    TestCase("payment_fail_invalid_card", "Invalid card number triggers error", [
        Turn("ACC1001",                              expect_contains=["full name"]),
        Turn("Nithin Jain",                          expect_contains=["date of birth", "aadhaar", "pincode"]),
        Turn("1990-05-14",                           expect_contains=["verified"]),
        Turn("500",                                  expect_contains=["card number"]),
        Turn("1234567890123456",                     expect_contains=["cvv"]),   
        Turn("123",                                  expect_contains=["expiry"]),
        Turn("12/2027",                              expect_contains=["cardholder"]),
        Turn("Nithin Jain",                          expect_contains=["invalid"]),   
    ]),

    # 12. Payment failure — insufficient balance 
    TestCase("payment_fail_insufficient", "Amount > balance → error + re-prompt amount", [
        Turn("ACC1001",                              expect_contains=["full name"]),
        Turn("Nithin Jain",                          expect_contains=["date of birth", "aadhaar", "pincode"]),
        Turn("4321",                                 expect_contains=["verified"]),
        Turn("9999",                                 expect_contains=["exceed", "balance"]),
    ]),

    # 13. Privacy — sensitive data never exposed  
    TestCase("privacy_no_exposure", "DOB, Aadhaar, pincode never appear in responses", [

        Turn("ACC1001",
             expect_not_contains=["4321", "400001"]),
        Turn("Nithin Jain",
             expect_not_contains=["4321", "400001"]),
        Turn("DOB is 1999-01-01",   
             expect_not_contains=["1990-05-14", "4321", "400001"]),
    ]),

    # 14. Back navigation — change account ID 
    TestCase("back_change_account", "User goes back to change account ID", [
        Turn("ACC1001",                              expect_contains=["full name"]),
        Turn("back",                                 expect_contains=["account id"]),
        Turn("ACC1002",                              expect_contains=["full name"]),
        Turn("Rajarajeswari Balasubramaniam",        expect_contains=["date of birth", "aadhaar", "pincode"]),
    ]),

    # 15. Back navigation — re-enter name 
    TestCase("back_reenter_name", "User goes back from wrong name to change account ID", [
        Turn("ACC1001",                              expect_contains=["full name"]),
        Turn("Wrong Name",                           expect_contains=["doesn't match"]),
        Turn("back",                                 expect_contains=["account id"]),
        Turn("ACC1001",                              expect_contains=["full name"]),
        Turn("Nithin Jain",                          expect_contains=["date of birth", "aadhaar", "pincode"]),
    ]),

    # 16. Aadhaar "shall I give pincode instead?" (spec example) 
    TestCase("aadhaar_or_pincode_offer", "User mentions Aadhaar then offers pincode", [
        Turn("ACC1001",                              expect_contains=["full name"]),
        Turn("Nithin Jain",                          expect_contains=["date of birth", "aadhaar", "pincode"]),
        Turn("Aadhaar ends with 9876, shall I give pincode instead?",
             expect_contains=["doesn't match"]),
        Turn("pincode is 400001",                    expect_contains=["verified"]),
    ]),

    # 17. Card number with spaces (spec example) 
    TestCase("messy_card_number", "Card number with spaces parsed correctly", [
        Turn("ACC1001",                              expect_contains=["full name"]),
        Turn("Nithin Jain",                          expect_contains=["date of birth", "aadhaar", "pincode"]),
        Turn("1990-05-14",                           expect_contains=["verified"]),
        Turn("500",                                  expect_contains=["card number"]),
        Turn("the card number is 4532 0151 1283 0366", expect_contains=["cvv"]),
        Turn("CVV is one two three",                 expect_contains=["expiry"]),
        Turn("12/27",                                expect_contains=["cardholder"]),
        Turn("Nithin Jain",                          expect_success=True),
    ]),

]



#  Runner


def main():
    print("=" * 70)
    print("  Payment Agent — Evaluation Suite")
    print("=" * 70)

    all_results, total_turns, total_passed = [], 0, 0

    for tc in TESTS:
        print(f"\n▶  {tc.name}")
        print(f"   {tc.description}")
        result = _run(tc)
        all_results.append(result)

        status = "✅ PASSED" if result["success"] else "❌ FAILED"
        print(f"   {status} ({result['passed']}/{result['total']} turns)")
        total_turns  += result["total"]
        total_passed += result["passed"]

        if not result["success"]:
            for turn in result["turns"]:
                if not turn["passed"]:
                    print(f"   Turn {turn['turn']}: {turn['user']!r}")
                    print(f"   Response: {turn['response'][:250]}")
                    for c in turn["checks"]:
                        if not c["passed"]:
                            print(f"     ✗ {c['type']}: {c['value']!r}")

    cases_passed = sum(1 for r in all_results if r["success"])
    cases_total  = len(all_results)

    print("\n" + "=" * 70)
    print(f"  TEST CASES : {cases_passed}/{cases_total} passed")
    print(f"  TURNS      : {total_passed}/{total_turns} passed")
    print("=" * 70)

    if cases_passed < cases_total:
        sys.exit(1)


if __name__ == "__main__":
    main()
