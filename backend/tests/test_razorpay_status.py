"""Razorpay admin status + webhook verification tests.

The admin Razorpay status must report the TRUE configured state:
the same check checkout uses (env first, then the admin-panel key
file) — NOT the env-only subscription gate. Proves:
  - status says not-configured when neither source has keys;
  - status says configured when keys exist ONLY in the admin-panel
    secret file (no env vars);
  - status says configured when keys are in env vars;
  - status says not-configured when the file holds only one field;
  - the webhook secret presence is env-only and reported separately;
  - is_configured() stays env-only (the subscription API gate is
    unchanged by the status fix);
  - status() never returns a key value (boolean-only response);
  - webhook: wrong/missing signature -> PaymentError (the 401 the
    endpoint returns); correct HMAC-SHA256 -> processed; the same
    event id twice -> duplicate with exactly one stored event row.

Test values only — no real keys, no real charges, no network.
Run: cd backend && .venv/bin/python tests/test_razorpay_status.py
"""
import hashlib
import hmac
import json
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

# --- Temp data dirs (own them; never touch the real backend/data) --------
_TMP = tempfile.mkdtemp(prefix="shortsage-razorpay-status-test-")
for _var in (
    "SHORTSAGE_RAZORPAY_DATA_DIR",
    "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR",
    "SHORTSAGE_OFFERS_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR",
    "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR",
    "SHORTSAGE_TOPUPS_DATA_DIR",
    "SHORTSAGE_MAINTENANCE_DATA_DIR",
):
    os.environ[_var] = _TMP
for _var, _name in (
    ("SHORTSAGE_PLANS_FILE", "plans.json"),
    ("SHORTSAGE_TOPUP_PACKS_FILE", "topup_packs.json"),
    ("SHORTSAGE_RAZORPAY_SUBS_FILE", "razorpay_subscriptions.json"),
    ("SHORTSAGE_RAZORPAY_PAYMENTS_FILE", "razorpay_payments.json"),
    ("SHORTSAGE_RAZORPAY_EVENTS_FILE", "razorpay_webhook_events.json"),
    ("SHORTSAGE_RAZORPAY_CREDIT_TX_FILE", "razorpay_credit_transactions.json"),
    ("SHORTSAGE_RAZORPAY_PLANS_FILE", "razorpay_plans.json"),
):
    os.environ[_var] = os.path.join(_TMP, _name)
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_ANON_KEY"] = ""
os.environ["SUPABASE_SERVICE_ROLE_KEY"] = ""

# Start with NO Razorpay env vars at all.
for _var in ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET"):
    os.environ.pop(_var, None)

from app import razorpay_billing as rb  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {extra}")


def _secret_file() -> Path:
    return Path(_TMP) / "payments_razorpay_secret.json"


def _write_secret_file(content: dict) -> None:
    _secret_file().write_text(json.dumps(content), encoding="utf-8")


def _clear_secret_file() -> None:
    try:
        _secret_file().unlink()
    except OSError:
        pass


def _set_env(keys: dict) -> None:
    for _var in ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET"):
        os.environ.pop(_var, None)
    os.environ.update(keys)


print("== status(): no keys anywhere ==")
_clear_secret_file()
_set_env({})
s = rb.status()
check("not-configured with no keys", s["configured"] is False, str(s))
check("key_id_present False", s["key_id_present"] is False)
check("key_secret_present False", s["key_secret_present"] is False)
check("webhook_secret_present False", s["webhook_secret_present"] is False)
from app import payments as pay_mod  # noqa: E402
check("checkout sees no keys either (get_gateway_keys None)",
      pay_mod.get_gateway_keys("razorpay") is None)

print("== status(): keys ONLY in the admin-panel file ==")
_write_secret_file({"key_id": "rzp_test_fileonly_key", "key_secret": "test_fileonly_secret"})
_set_env({})
s = rb.status()
check("configured with file-only keys", s["configured"] is True, str(s))
check("key_id_present True (file)", s["key_id_present"] is True)
check("key_secret_present True (file)", s["key_secret_present"] is True)
check("webhook_secret_present False (env-only)", s["webhook_secret_present"] is False)
check("is_configured() still False (env-only gate)", rb.is_configured() is False)
_keys = pay_mod.get_gateway_keys("razorpay")
check("checkout sees the same file-only keys (get_gateway_keys)",
      _keys is not None and _keys.get("key_id") == "rzp_test_fileonly_key",
      str(_keys.get("key_id") if _keys else None))
check("status never leaks a key value",
      "rzp_test_fileonly_key" not in json.dumps(s)
      and "test_fileonly_secret" not in json.dumps(s))

print("== status(): file holds only key_id ==")
_write_secret_file({"key_id": "rzp_test_fileonly_key"})
_set_env({})
s = rb.status()
check("not-configured with half a key file", s["configured"] is False, str(s))
check("key_id_present True, key_secret_present False",
      s["key_id_present"] is True and s["key_secret_present"] is False)

print("== status(): keys in env vars ==")
_clear_secret_file()
_set_env({"RAZORPAY_KEY_ID": "rzp_test_env_key", "RAZORPAY_KEY_SECRET": "test_env_secret"})
s = rb.status()
check("configured with env keys", s["configured"] is True, str(s))
check("is_configured() False without webhook secret", rb.is_configured() is False)

print("== status(): all three env vars ==")
_set_env({"RAZORPAY_KEY_ID": "rzp_test_env_key", "RAZORPAY_KEY_SECRET": "test_env_secret",
          "RAZORPAY_WEBHOOK_SECRET": "whsec_test_status"})
s = rb.status()
check("configured with all env vars", s["configured"] is True)
check("webhook_secret_present True", s["webhook_secret_present"] is True)
check("is_configured() True with all env vars", rb.is_configured() is True)
check("status never leaks an env key value",
      "rzp_test_env_key" not in json.dumps(s)
      and "test_env_secret" not in json.dumps(s)
      and "whsec_test_status" not in json.dumps(s))

print("== webhook verification ==")
secret = "whsec_test_status"
payload = {"event": "test.ping", "id": "evt_status_1", "payload": {}}
raw = json.dumps(payload).encode()
good_sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
headers = {"X-Razorpay-Signature": good_sig, "X-Razorpay-Event-Id": "evt_status_1"}

try:
    rb.handle_webhook(raw, {"X-Razorpay-Signature": "deadbeef", "X-Razorpay-Event-Id": "evt_status_1"})
    check("wrong signature rejected", False, "no error raised")
except rb.PaymentError:
    check("wrong signature rejected (PaymentError -> 401)", True)
except Exception as e:  # noqa: BLE001
    check("wrong signature rejected (PaymentError -> 401)", False, f"raised {type(e).__name__}")

try:
    rb.handle_webhook(raw, {"X-Razorpay-Event-Id": "evt_status_1"})
    check("missing signature rejected", False, "no error raised")
except rb.PaymentError:
    check("missing signature rejected (PaymentError -> 401)", True)
except Exception as e:  # noqa: BLE001
    check("missing signature rejected (PaymentError -> 401)", False, f"raised {type(e).__name__}")

result = rb.handle_webhook(raw, headers)
check("correct signature accepted", result.get("status") == "processed", str(result))
check("unknown event ignored, not granted", "ignored" in result, str(result))

dup = rb.handle_webhook(raw, headers)
check("duplicate event id -> duplicate", dup.get("status") == "duplicate", str(dup))
rows = rb._load_events()["events"]
check("exactly one stored event row (one effect)",
      len([r for r in rows if r.get("razorpay_event_id") == "evt_status_1"]) == 1,
      f"rows={len(rows)}")

_set_env({"RAZORPAY_KEY_ID": "rzp_test_env_key", "RAZORPAY_KEY_SECRET": "test_env_secret"})
try:
    rb.handle_webhook(raw, headers)
    check("no webhook secret -> rejected", False, "no error raised")
except rb.PaymentError:
    check("no webhook secret -> rejected (PaymentError -> 401)", True)
except Exception as e:  # noqa: BLE001
    check("no webhook secret -> rejected (PaymentError -> 401)", False, f"raised {type(e).__name__}")

print(f"PASS={PASS} FAIL={FAIL}")
sys.exit(0 if FAIL == 0 else 1)
