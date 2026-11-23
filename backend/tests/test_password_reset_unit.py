"""White-box unit test for the forgot-password code flow (ShortSage).

The 6-digit code is random and never returned by any API, so the HTTP
suite can only test the no-code paths (400/501). This test exercises
the real module functions with records built the same way request_code
builds them (hashed with _hash_code), using send=False so no SMTP is
needed. Run by backend/tests/deep_test_new.sh once per run (10x).
Exits 0 only when every check passes; cleans up its own records.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import password_reset as pr  # noqa: E402

EMAIL = "reset-unit@test.com"
CODE = "123456"  # the code whose hash we store; verify/reset must accept it
WRONG = "654321"
fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f" — {extra}" if extra and not cond else ""))
    if not cond:
        fails.append(name)


def fresh_record(expires_in=600, attempts=0):
    data = pr._load()
    data["codes"][EMAIL] = {
        "code_hash": pr._hash_code(EMAIL, CODE),
        "expires": int(time.time()) + expires_in,
        "attempts": attempts,
        "used": False,
        "verified": False,
        "created_at": int(time.time()),
    }
    data["requests"][EMAIL] = []
    pr._save(data)


def cleanup():
    data = pr._load()
    data["codes"].pop(EMAIL, None)
    data["requests"].pop(EMAIL, None)
    pr._save(data)


# 1. correct code verifies
fresh_record()
ok, msg = pr.verify_code(EMAIL, CODE)
check("unit-verify-correct", ok, msg)

# 2. wrong code counts down from 5
fresh_record()
for i in range(1, 5):
    ok, msg = pr.verify_code(EMAIL, WRONG)
    check(f"unit-verify-wrong-{i}", (not ok) and f"{5 - i} attempt" in msg, msg)
ok, msg = pr.verify_code(EMAIL, WRONG)
check("unit-verify-5th-invalidates", (not ok) and "Too many wrong attempts" in msg, msg)
data = pr._load()
check("unit-verify-record-deleted", EMAIL not in data["codes"])

# 3. expired code is rejected
fresh_record(expires_in=-10)
ok, msg = pr.verify_code(EMAIL, CODE)
check("unit-verify-expired", (not ok) and "expired" in msg, msg)

# 4. reset with a weak password is refused and does NOT burn the code
fresh_record()
pr.verify_code(EMAIL, CODE)  # mark verified first (reset needs a matching code)
ok, msg = pr.reset_password(EMAIL, CODE, "weak")
check("unit-reset-weak-422", (not ok) and msg.startswith("Weak password"), msg)
data = pr._load()
check("unit-reset-weak-not-burned", EMAIL in data["codes"] and not data["codes"][EMAIL]["used"])

# 5. reset with a strong password burns the code (single-use)
ok, msg = pr.reset_password(EMAIL, CODE, "Str0ng!Pass9")
check("unit-reset-strong", ok, msg)
ok, msg = pr.reset_password(EMAIL, CODE, "Str0ng!Pass9")
check("unit-reset-single-use", (not ok) and "Invalid or expired" in msg, msg)

# 6. sequential passwords fail, random-looking ones pass (user rule)
fresh_record()
ok, msg = pr.reset_password(EMAIL, CODE, "Reddy@123456")
check("unit-reset-sequential-123456", (not ok) and "sequential" in msg.lower(), msg)
ok, msg = pr.reset_password(EMAIL, CODE, "Reddy@31165743689")
check("unit-reset-random-passes", ok, msg)

cleanup()
print(f"UNIT: {'PASS' if not fails else 'FAIL: ' + ', '.join(fails)}")
sys.exit(1 if fails else 0)
