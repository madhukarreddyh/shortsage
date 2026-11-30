"""Razorpay Subscriptions tests — REAL Razorpay API calls against a
FAKE Razorpay server on loopback (no real keys, no real charges, ever).

Covers the spec: plan sync (create once, never recreate, new plan on
price change), subscribe (Free/contact rejected, resume same checkout,
second live subscription refused), checkout signature valid/invalid,
verify never grants, webhook signature valid/invalid, duplicate
webhook grants minutes only once, payment.failed grants nothing and
drives pending/halted, cancel keeps the plan until period end then
the downgrade job drops to Free, top-up adds exactly 60 minutes
once, change-plan upgrade now / downgrade at cycle end, billing/me,
webhook replay, and the legacy /api/payments/webhook/razorpay route.

Run alone (it owns its temp data dirs and ports 8185/8186):
    cd backend && .venv/bin/python tests/test_razorpay_billing.py
"""
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

APP_PORT = 8185
FAKE_PORT = 8186
APP_URL = f"http://127.0.0.1:{APP_PORT}"
FAKE_URL = f"http://127.0.0.1:{FAKE_PORT}"
# Admin auth is cookie-only (D1): ADMIN gains the session cookie
# from admin_login() once the server is up — never an X-Admin-Token
# header (that path is gone).
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"


def _admin_credential_json() -> str:
    """Test admin credential record for the SHORTSAGE_ADMIN_CREDENTIALS_JSON
    bootstrap: hash + salt only, never a plaintext password. The server
    writes it to SHORTSAGE_ADMIN_DATA_DIR on first start."""
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
    """Log in as the test admin; carry the session cookie in ADMIN."""
    try:
        r = requests.post(f"{APP_URL}/api/admin/login",
                          json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=10)
        cookie = r.headers.get("Set-Cookie", "")
        if r.status_code == 200 and cookie.startswith("shortsage-admin="):
            ADMIN["Cookie"] = cookie.split(";", 1)[0]
            return True
        return False
    except Exception:
        return False

# --- Temp data dirs (own them; never touch the live backend/data) ---------
_TMP = tempfile.mkdtemp(prefix="shortsage-razorpay-test-")
_DIR_VARS = (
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
    "SHORTSAGE_ADMIN_CREDENTIALS_PATH",
    "SHORTSAGE_TOPUPS_DATA_DIR",
    "SHORTSAGE_MAINTENANCE_DATA_DIR",
)
for _var in _DIR_VARS:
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
os.environ["ADMIN_TOKEN"] = "test123"
os.environ["SHORTSAGE_ADMIN_DATA_DIR"] = _TMP
os.environ["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
# Point the Razorpay client at the fake server (env override of the
# module constant — the production default stays api.razorpay.com).
os.environ["RAZORPAY_API_BASE"] = FAKE_URL
# Test Razorpay keys (env form — the same place real TEST keys live
# once the user pastes them in; never hardcoded in the app itself).
os.environ["RAZORPAY_KEY_ID"] = "rzp_test_razorpaybilling"
os.environ["RAZORPAY_KEY_SECRET"] = "rzp_secret_razorpaybilling"
os.environ["RAZORPAY_WEBHOOK_SECRET"] = "whsec_test_razorpaybilling"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import credits as credits_mod  # noqa: E402
from app import plans as plans_mod  # noqa: E402
from app import subscriptions as subscriptions_mod  # noqa: E402
from app import topup_packs as topup_packs_mod  # noqa: E402

# Seed the plans + top-up packs from the store defaults (spec values),
# before the app subprocess boots and reads the same files.
plans_mod.seed_plans()
topup_packs_mod.seed_topup_packs()

# --- Fake Razorpay state ----------------------------------------------------
FAKE = {
    "plans": {},      # plan_id -> dict
    "subs": {},       # sub_id -> dict
    "orders": {},     # order_id -> dict
    "calls": [],      # (method, path, payload) for assertions
    "n_plan": [0],
    "n_sub": [0],
    "n_order": [0],
    "fail_subscriptions": [False],  # when True, POST /subscriptions -> fake 502
}


class _FakeHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D102 - keep test output quiet
        pass

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def do_POST(self):  # noqa: N802
        self._handle("POST")

    def do_GET(self):  # noqa: N802
        self._handle("GET")

    def do_PATCH(self):  # noqa: N802
        self._handle("PATCH")

    def _handle(self, method):
        path = urllib.parse.urlparse(self.path).path
        payload = self._read() if method in ("POST", "PATCH") else {}
        FAKE["calls"].append((method, path, payload))
        parts = [p for p in path.split("/") if p]
        if method == "POST" and parts == ["plans"]:
            FAKE["n_plan"][0] += 1
            pid = f"plan_test{FAKE['n_plan'][0]}"
            item = payload.get("item") or {}
            FAKE["plans"][pid] = {
                "id": pid, "period": payload.get("period"),
                "interval": payload.get("interval"),
                "item": item, "status": "active",
            }
            return self._json(200, FAKE["plans"][pid])
        if method == "POST" and parts == ["subscriptions"]:
            if FAKE["fail_subscriptions"][0]:
                return self._json(502, {"error": {"code": "GATEWAY_ERROR",
                                                  "description": "Bad gateway (fake 502)"}})
            FAKE["n_sub"][0] += 1
            sid = f"sub_test{FAKE['n_sub'][0]}"
            FAKE["subs"][sid] = {
                "id": sid, "plan_id": payload.get("plan_id"),
                "status": "created", "total_count": payload.get("total_count"),
                "customer_notify": payload.get("customer_notify"),
                "notes": payload.get("notes") or {},
                "current_start": None, "current_end": None,
                "paid_count": 0, "cancel_at_cycle_end": False,
            }
            return self._json(200, FAKE["subs"][sid])
        if method == "GET" and len(parts) == 2 and parts[0] == "subscriptions":
            sub = FAKE["subs"].get(parts[1])
            if sub is None:
                return self._json(404, {"error": {"code": "BAD_REQUEST_ERROR", "description": "No such subscription"}})
            return self._json(200, sub)
        if method == "PATCH" and len(parts) == 2 and parts[0] == "subscriptions":
            sub = FAKE["subs"].get(parts[1])
            if sub is None:
                return self._json(404, {"error": {"code": "BAD_REQUEST_ERROR", "description": "No such subscription"}})
            if payload.get("plan_id"):
                sub["plan_id"] = payload["plan_id"]
            sub["schedule_change_at"] = payload.get("schedule_change_at")
            return self._json(200, sub)
        if (method == "POST" and len(parts) == 3 and parts[0] == "subscriptions"
                and parts[2] == "cancel"):
            sub = FAKE["subs"].get(parts[1])
            if sub is None:
                return self._json(404, {"error": {"code": "BAD_REQUEST_ERROR", "description": "No such subscription"}})
            sub["status"] = "cancelled"
            # Honor the payload: an immediate cancel (unpaid checkout
            # being replaced) sets cancel_at_cycle_end False; the
            # app's own /billing/cancel sets it True.
            sub["cancel_at_cycle_end"] = bool(payload.get("cancel_at_cycle_end", True))
            return self._json(200, sub)
        if method == "POST" and parts == ["orders"]:
            FAKE["n_order"][0] += 1
            oid = f"order_test{FAKE['n_order'][0]}"
            FAKE["orders"][oid] = {
                "id": oid, "amount": payload.get("amount"),
                "currency": payload.get("currency"), "receipt": payload.get("receipt"),
                "status": "created",
            }
            return self._json(200, FAKE["orders"][oid])
        return self._json(404, {"error": {"code": "BAD_REQUEST_ERROR", "description": f"unhandled {method} {path}"}})


# --- Boot -------------------------------------------------------------------
_IP_N = [0]


def _next_ip():
    _IP_N[0] += 1
    return f"10.9.9.{_IP_N[0] % 250 + 1}"


def _user_headers(email):
    return {"X-User-Email": email, "X-Forwarded-For": _next_ip()}


def _admin_headers():
    return {**ADMIN, "X-Forwarded-For": _next_ip()}


def _wait_up(url, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = requests.get(url, timeout=2)
            if r.status_code in (200, 404):
                return True
        except requests.RequestException:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"server did not come up: {url}")


def _boot():
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), _FakeHandler)
    t = threading.Thread(target=fake.serve_forever, daemon=True)
    t.start()
    env = dict(os.environ)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(APP_PORT)],
        cwd=root, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    _wait_up(f"{APP_URL}/api/health")
    return fake, proc


def _shutdown(fake, proc):
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    fake.shutdown()


# --- Helpers ----------------------------------------------------------------
_EVT_N = [0]


def _rzp_sig(body: bytes) -> str:
    return hmac.new(b"whsec_test_razorpaybilling", body, hashlib.sha256).hexdigest()


def _checkout_sig(payment_id: str, subscription_id: str) -> str:
    payload = f"{payment_id}|{subscription_id}".encode()
    return hmac.new(b"rzp_secret_razorpaybilling", payload, hashlib.sha256).hexdigest()


def _order_sig(order_id: str, payment_id: str) -> str:
    """How Razorpay itself signs an ORDER checkout: HMAC-SHA256 of
    "order_id|payment_id" with the key secret (order first — the
    subscription form is payment-first, do not mix them up)."""
    payload = f"{order_id}|{payment_id}".encode()
    return hmac.new(b"rzp_secret_razorpaybilling", payload, hashlib.sha256).hexdigest()


def _webhook(event: str, sub_entity: dict | None = None, pay_entity: dict | None = None,
             event_id: str | None = None, bad_sig: bool = False) -> requests.Response:
    _EVT_N[0] += 1
    eid = event_id or f"evt_test{_EVT_N[0]}"
    payload: dict = {"id": eid, "event": event, "payload": {}}
    if sub_entity is not None:
        payload["payload"]["subscription"] = {"entity": sub_entity}
    if pay_entity is not None:
        payload["payload"]["payment"] = {"entity": pay_entity}
    raw = json.dumps(payload).encode()
    sig = "bad-signature" if bad_sig else _rzp_sig(raw)
    return requests.post(
        f"{APP_URL}/api/webhooks/razorpay", data=raw,
        headers={"Content-Type": "application/json",
                 "X-Razorpay-Signature": sig,
                 "X-Razorpay-Event-Id": eid,
                 "X-Forwarded-For": _next_ip()},
        timeout=10,
    )


def _sub_entity(sub_id: str, start: int, end: int) -> dict:
    return {"id": sub_id, "status": "active", "current_start": start, "current_end": end}


def _activate(email: str, sub_id: str, start: int, end: int, amount: int = 79900) -> dict:
    r = _webhook("subscription.activated", _sub_entity(sub_id, start, end),
                 {"id": f"pay_{sub_id}", "amount": amount, "currency": "INR",
                  "method": "card", "subscription_id": sub_id})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "processed", r.text
    return r.json()


def _plan_slug(email: str) -> str:
    return subscriptions_mod.get_subscription(email).get("plan_slug")


def _plan_renewal_grants(email: str) -> int:
    path = os.path.join(_TMP, "razorpay_credit_transactions.json")
    try:
        txs = json.load(open(path))["transactions"]
    except (FileNotFoundError, KeyError, json.JSONDecodeError):
        return 0
    return len([t for t in txs if t.get("user_id") == email and t.get("kind") == "plan_renewal"])


def _admin_notifications(ntype: str) -> list:
    """Admin-inbox rows of one type, read straight from the isolated
    notifications store (the server subprocess writes it)."""
    path = os.path.join(_TMP, "notifications.json")
    try:
        rows = json.load(open(path))["notifications"]
    except (FileNotFoundError, KeyError, json.JSONDecodeError):
        return []
    return [r for r in rows if r.get("audience") == "admin" and r.get("type") == ntype]


def test_gateway_502_alerts_admin():
    # A gateway 502 at subscribe time: the user gets a 422, and the
    # admin inbox must gain a gateway_error alert — before this fix
    # the failure was user-visible only and the admin heard nothing.
    FAKE["fail_subscriptions"][0] = True
    try:
        r = requests.post(f"{APP_URL}/api/billing/subscribe",
                          json={"plan_id": "creator", "period": "monthly"},
                          headers=_user_headers("bob@test.com"), timeout=10)
        assert r.status_code == 422, r.text
        assert "502" in r.text, r.text
    finally:
        FAKE["fail_subscriptions"][0] = False
    notes = _admin_notifications("gateway_error")
    assert notes, "no gateway_error admin notification recorded"
    assert "bob@test.com" in notes[-1]["body"] and "502" in notes[-1]["body"], notes[-1]
    assert _plan_slug("bob@test.com") == "starter", "failed order must grant nothing"
    print("ok: gateway 502 at subscribe -> 422 to user + gateway_error admin alert")


def test_webhook_dispatch_failure_alerts_admin(alice_sub):
    # A dispatch failure inside handle_webhook (here a malformed
    # current_start that raises before any grant — the same except
    # block that catches a real finalize failure): the endpoint
    # answers 500 (an unexpected server-side failure, so Razorpay
    # retries), the event row is marked error, AND the admin inbox
    # gains a webhook_error alert.
    bad = _sub_entity(alice_sub, "not-a-number", 2)
    r = _webhook("subscription.activated", bad,
                 {"id": "pay_bad_trigger", "amount": 79900, "currency": "INR",
                  "method": "card", "subscription_id": alice_sub},
                 event_id="evt_test_webhook_fail")
    assert r.status_code == 500, r.text
    notes = _admin_notifications("webhook_error")
    assert notes, "no webhook_error admin notification recorded"
    assert "subscription.activated" in notes[-1]["body"], notes[-1]
    events = json.load(open(os.path.join(_TMP, "razorpay_webhook_events.json")))["events"]
    row = next((e for e in events if e.get("razorpay_event_id") == "evt_test_webhook_fail"), None)
    assert row is not None and row.get("status") == "error", row
    assert _plan_slug("alice@test.com") == "creator", "failed webhook must not change the plan"
    print("ok: webhook dispatch failure -> 500 + error row + webhook_error admin alert")


def _set_rzp_current_end(email: str, end_ts: int) -> None:
    path = os.path.join(_TMP, "razorpay_subscriptions.json")
    store = json.load(open(path))
    for s in store["subscriptions"]:
        if s.get("user_id") == email:
            s["current_end"] = end_ts
    json.dump(store, open(path, "w"))


# --- Tests ------------------------------------------------------------------
def test_status_and_sync():
    r = requests.get(f"{APP_URL}/api/admin/razorpay/status", headers=_admin_headers(), timeout=10)
    assert r.status_code == 200, r.text
    assert r.json()["configured"] is True, r.text
    r = requests.post(f"{APP_URL}/api/admin/razorpay/sync-plans", headers=_admin_headers(), timeout=15)
    assert r.status_code == 200, r.text
    synced = r.json()["synced"]
    # Creator monthly/yearly + Studio Pro monthly/yearly (Free has no
    # yearly and no price, Business is contact) = 4 Razorpay plans
    # per currency, 8 total (INR + USD).
    assert len(synced) == 8, r.text
    assert all(s["created"] for s in synced), r.text
    assert {s["currency"] for s in synced} == {"INR", "USD"}, r.text
    assert len(FAKE["plans"]) == 8, FAKE["plans"]
    # Second sync creates nothing — ids already exist for the amounts
    # (they come back as created=False).
    r = requests.post(f"{APP_URL}/api/admin/razorpay/sync-plans", headers=_admin_headers(), timeout=15)
    assert r.status_code == 200, r.text
    assert len(r.json()["synced"]) == 8, r.text
    assert all(not s["created"] for s in r.json()["synced"]), r.text
    assert len(FAKE["plans"]) == 8
    # A price change creates a NEW Razorpay plan (amounts are immutable).
    plans = plans_mod.load_plans()
    creator = next(p for p in plans if p.slug == "creator")
    creator.price_monthly_inr_paise = 89900
    plans_mod.save_plans(plans)
    r = requests.post(f"{APP_URL}/api/admin/razorpay/sync-plans", headers=_admin_headers(), timeout=15)
    assert r.status_code == 200, r.text
    created = [s for s in r.json()["synced"] if s["created"]]
    assert len(created) == 1, r.text
    assert created[0]["slug"] == "creator"
    assert created[0]["billing"] == "monthly"
    assert created[0]["currency"] == "INR"
    assert len(FAKE["plans"]) == 9
    creator.price_monthly_inr_paise = 79900
    plans_mod.save_plans(plans)
    r = requests.post(f"{APP_URL}/api/admin/razorpay/sync-plans", headers=_admin_headers(), timeout=15)
    created = [s for s in r.json()["synced"] if s["created"]]
    assert len(created) == 1, r.text  # back to the original amount
    assert len(FAKE["plans"]) == 10
    print("ok: status + sync (8 plans, idempotent, new plan on price change)")


def test_subscribe_rejections():
    for plan_id, why in (("starter", "Free"), ("enterprise", "Business/contact"),
                         ("no-such-plan", "unknown")):
        r = requests.post(f"{APP_URL}/api/billing/subscribe",
                          json={"plan_id": plan_id, "period": "monthly"},
                          headers=_user_headers("alice@test.com"), timeout=10)
        assert r.status_code == 422, (plan_id, r.text)
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": "creator", "period": "weekly"},
                      headers=_user_headers("alice@test.com"), timeout=10)
    assert r.status_code == 422, r.text
    print("ok: subscribe rejects Free / contact / unknown / bad period")


def test_subscribe_and_verify():
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": "creator", "period": "monthly"},
                      headers=_user_headers("alice@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["key_id"] == "rzp_test_razorpaybilling", body
    assert body["status"] == "created" and body["resumed"] is False, body
    sub_id = body["razorpay_subscription_id"]
    assert sub_id.startswith("sub_test"), body
    # Resuming the same half-finished checkout returns the same id
    # and does NOT create a second Razorpay subscription.
    n_before = len(FAKE["subs"])
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": "creator", "period": "monthly"},
                      headers=_user_headers("alice@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    assert r.json()["resumed"] is True, r.text
    assert r.json()["razorpay_subscription_id"] == sub_id, r.text
    assert len(FAKE["subs"]) == n_before
    # A different plan while the checkout is UNPAID is no longer
    # refused — the unpaid subscription is cancelled and replaced
    # (see test_unpaid_created_replaced, fresh user grace@test.com).
    # A PAID subscription still blocks (see
    # test_active_paid_still_blocks, after activation).
    # Verify: bad signature 401, other user 403, good signature 200 —
    # and verify alone NEVER grants the plan.
    pay_id = "pay_alice_checkout"
    r = requests.post(f"{APP_URL}/api/billing/verify",
                      json={"razorpay_payment_id": pay_id,
                            "razorpay_subscription_id": sub_id,
                            "razorpay_signature": "bad"},
                      headers=_user_headers("alice@test.com"), timeout=10)
    assert r.status_code == 401, r.text
    r = requests.post(f"{APP_URL}/api/billing/verify",
                      json={"razorpay_payment_id": pay_id,
                            "razorpay_subscription_id": sub_id,
                            "razorpay_signature": _checkout_sig(pay_id, sub_id)},
                      headers=_user_headers("mallory@test.com"), timeout=10)
    assert r.status_code == 403, r.text
    r = requests.post(f"{APP_URL}/api/billing/verify",
                      json={"razorpay_payment_id": pay_id,
                            "razorpay_subscription_id": sub_id,
                            "razorpay_signature": _checkout_sig(pay_id, sub_id)},
                      headers=_user_headers("alice@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    assert r.json()["detail"] == "Payment received, activating", r.text
    assert _plan_slug("alice@test.com") == "starter", "verify must not grant the plan"
    print("ok: subscribe + resume + verify (401/403/200, no grant on verify)")
    return sub_id


def test_unpaid_created_replaced():
    # An unpaid ("created") checkout for one plan must NOT block
    # subscribing to a different plan — it is cancelled immediately
    # at Razorpay and replaced. Only a PAID subscription blocks.
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": "creator", "period": "monthly"},
                      headers=_user_headers("grace@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    sub1 = r.json()["razorpay_subscription_id"]
    assert r.json()["status"] == "created" and r.json()["resumed"] is False, r.text
    # Same plan+period again still resumes the same checkout.
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": "creator", "period": "monthly"},
                      headers=_user_headers("grace@test.com"), timeout=10)
    assert r.status_code == 200 and r.json()["resumed"] is True, r.text
    assert r.json()["razorpay_subscription_id"] == sub1, r.text
    # A different plan replaces the unpaid checkout.
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": "studio-pro", "period": "monthly"},
                      headers=_user_headers("grace@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    sub2 = r.json()["razorpay_subscription_id"]
    assert sub2 != sub1 and r.json()["resumed"] is False, r.text
    # The old subscription was cancelled IMMEDIATELY at Razorpay
    # (cancel_at_cycle_end False — it never started a paid cycle).
    assert FAKE["subs"][sub1]["status"] == "cancelled", FAKE["subs"][sub1]
    assert FAKE["subs"][sub1]["cancel_at_cycle_end"] is False, FAKE["subs"][sub1]
    assert FAKE["subs"][sub2]["status"] == "created", FAKE["subs"][sub2]
    # The billing view shows the new subscription, not the old one.
    r = requests.get(f"{APP_URL}/api/billing/me", headers=_user_headers("grace@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["subscription"]["razorpay_subscription_id"] == sub2, me
    assert me["subscription"]["status"] == "created", me
    print("ok: unpaid created subscription replaced by a new subscribe (immediate cancel)")


def test_webhook_signatures(sub_id: str):
    r = _webhook("subscription.activated", _sub_entity(sub_id, 1, 2), bad_sig=True)
    assert r.status_code == 401, r.text
    r = requests.post(f"{APP_URL}/api/webhooks/razorpay",
                      data=b'{"event": "subscription.activated"}',
                      headers={"Content-Type": "application/json", "X-Forwarded-For": _next_ip()},
                      timeout=10)
    assert r.status_code == 401, r.text
    assert _plan_slug("alice@test.com") == "starter", "bad-signature webhook must not grant"
    print("ok: webhook signature rejected (bad + missing)")


def test_activated_grants_once(sub_id: str):
    now = int(time.time())
    start, end = now, now + 30 * 24 * 3600
    assert _plan_renewal_grants("alice@test.com") == 0
    # First delivery grants.
    _activate("alice@test.com", sub_id, start, end)
    assert _plan_slug("alice@test.com") == "creator", "activated webhook must grant the plan"
    assert _plan_renewal_grants("alice@test.com") == 1
    # The exact same delivery again (same event id) is a duplicate.
    r = _webhook("subscription.activated", _sub_entity(sub_id, start, end),
                 {"id": f"pay_{sub_id}", "amount": 79900, "currency": "INR",
                  "method": "card", "subscription_id": sub_id},
                 event_id="evt_test1")
    # evt_test1 was the bad-signature delivery, which was never
    # recorded — so this is the first recorded delivery of that id.
    assert r.status_code == 200, r.text
    assert _plan_renewal_grants("alice@test.com") == 1
    # Same delivery id again -> duplicate, no second grant.
    r = _webhook("subscription.activated", _sub_entity(sub_id, start, end),
                 {"id": f"pay_{sub_id}", "amount": 79900, "currency": "INR",
                  "method": "card", "subscription_id": sub_id},
                 event_id="evt_test1")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "duplicate", r.text
    assert _plan_renewal_grants("alice@test.com") == 1
    # A NEW event for the SAME period (subscription.charged) also
    # grants nothing twice — the period key is the guard.
    r = _webhook("subscription.charged", _sub_entity(sub_id, start, end),
                 {"id": "pay_alice_renewal", "amount": 79900, "currency": "INR",
                  "method": "card", "subscription_id": sub_id})
    assert r.status_code == 200, r.text
    assert r.json().get("minutes_granted") is False, r.text
    assert _plan_renewal_grants("alice@test.com") == 1
    # Billing view now shows the plan + next billing date.
    r = requests.get(f"{APP_URL}/api/billing/me", headers=_user_headers("alice@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["plan_slug"] == "creator" and me["next_billing_date"] == end, me
    assert me["subscription"]["status"] == "active", me
    print("ok: activated grants once (duplicate event + same-period charged grant nothing twice)")


def test_active_paid_still_blocks(sub_id: str):
    # Alice's subscription is now PAID/active. Subscribing to a
    # different plan must still be refused — replacing a paid
    # subscription would double-charge her. (An UNPAID checkout is
    # replaced instead — see test_unpaid_created_replaced.)
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": "studio-pro", "period": "monthly"},
                      headers=_user_headers("alice@test.com"), timeout=10)
    assert r.status_code == 422, r.text
    assert "already have an active subscription" in r.text, r.text
    # The paid subscription is untouched locally — same id, still active.
    r = requests.get(f"{APP_URL}/api/billing/me", headers=_user_headers("alice@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["subscription"]["razorpay_subscription_id"] == sub_id, me
    assert me["subscription"]["status"] == "active", me
    print("ok: active paid subscription still blocks a new subscribe")


def test_failed_payment_flow():
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": "creator", "period": "monthly"},
                      headers=_user_headers("bob@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    bob_sub = r.json()["razorpay_subscription_id"]
    # payment.failed: recorded, failures=1, NO minutes, plan stays Free.
    r = _webhook("payment.failed", None,
                 {"id": "pay_bob_failed", "amount": 79900, "currency": "INR",
                  "subscription_id": bob_sub,
                  "error": {"description": "Card declined"}})
    assert r.status_code == 200, r.text
    assert _plan_slug("bob@test.com") == "starter"
    assert _plan_renewal_grants("bob@test.com") == 0
    r = requests.get(f"{APP_URL}/api/billing/me", headers=_user_headers("bob@test.com"), timeout=10)
    assert r.json()["subscription"]["failures"] == 1, r.text
    assert any(p["status"] == "failed" for p in r.json()["payments"]), r.text
    # subscription.pending: warning banner in billing/me.
    r = _webhook("subscription.pending", _sub_entity(bob_sub, 0, 0))
    assert r.status_code == 200, r.text
    r = requests.get(f"{APP_URL}/api/billing/me", headers=_user_headers("bob@test.com"), timeout=10)
    assert any("pending" in w.lower() for w in r.json()["warnings"]), r.text
    # subscription.halted: downgrade at period end, still no minutes.
    r = _webhook("subscription.halted", _sub_entity(bob_sub, 0, 0))
    assert r.status_code == 200, r.text
    assert _plan_slug("bob@test.com") == "starter"
    assert _plan_renewal_grants("bob@test.com") == 0
    r = requests.get(f"{APP_URL}/api/billing/me", headers=_user_headers("bob@test.com"), timeout=10)
    assert r.json()["subscription"]["status"] == "halted", r.text
    assert r.json()["subscription"]["cancel_at_cycle_end"] is True, r.text
    assert any("halted" in w.lower() for w in r.json()["warnings"]), r.text
    print("ok: failed payment grants nothing; pending/halted flow with warnings")


def test_cancel_then_lapse():
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": "creator", "period": "monthly"},
                      headers=_user_headers("carol@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    sub_id = r.json()["razorpay_subscription_id"]
    now = int(time.time())
    _activate("carol@test.com", sub_id, now, now + 30 * 24 * 3600)
    assert _plan_slug("carol@test.com") == "creator"
    r = requests.post(f"{APP_URL}/api/billing/cancel",
                      headers=_user_headers("carol@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    assert r.json()["cancel_at_cycle_end"] is True, r.text
    # Plan stays active until the period ends.
    assert _plan_slug("carol@test.com") == "creator"
    r = requests.get(f"{APP_URL}/api/billing/me", headers=_user_headers("carol@test.com"), timeout=10)
    assert any("Auto-renew is off" in w for w in r.json()["warnings"]), r.text
    # Period ends -> the downgrade job moves her to Free.
    _set_rzp_current_end("carol@test.com", now - 3600)
    r = requests.post(f"{APP_URL}/api/admin/razorpay/run-downgrades",
                      headers=_admin_headers(), timeout=15)
    assert r.status_code == 200, r.text
    assert _plan_slug("carol@test.com") == "starter", "cancelled plan must lapse to Free at period end"
    print("ok: cancel keeps plan until period end, downgrade job lapses to Free")


def test_topup_exactly_60_once():
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": "creator", "period": "monthly"},
                      headers=_user_headers("dave@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    sub_id = r.json()["razorpay_subscription_id"]
    now = int(time.time())
    _activate("dave@test.com", sub_id, now, now + 30 * 24 * 3600)
    # Free users cannot top up — check with a fresh Free user first.
    r = requests.post(f"{APP_URL}/api/billing/topup", json={"pack_id": "topup-60"},
                      headers=_user_headers("mallory@test.com"), timeout=10)
    assert r.status_code == 422, r.text
    r = requests.post(f"{APP_URL}/api/billing/topup", json={"pack_id": "topup-60"},
                      headers=_user_headers("dave@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    order = r.json()
    assert order["amount_minor"] == 29900 and order["currency"] == "INR", order
    assert order["minutes"] == 60 and order["valid_days"] == 180, order
    order_id = order["razorpay_order_id"]
    pay_id = "pay_dave_topup"
    # Bad top-up signature 401; another user's order 422.
    r = requests.post(f"{APP_URL}/api/billing/topup/verify",
                      json={"razorpay_payment_id": pay_id, "razorpay_order_id": order_id,
                            "razorpay_signature": "bad"},
                      headers=_user_headers("dave@test.com"), timeout=10)
    assert r.status_code == 401, r.text
    # Reversed operands (payment_id|order_id) must also fail — that is
    # NOT how Razorpay signs an order checkout.
    r = requests.post(f"{APP_URL}/api/billing/topup/verify",
                      json={"razorpay_payment_id": pay_id, "razorpay_order_id": order_id,
                            "razorpay_signature": _checkout_sig(pay_id, order_id)},
                      headers=_user_headers("dave@test.com"), timeout=10)
    assert r.status_code == 401, r.text
    r = requests.post(f"{APP_URL}/api/billing/topup/verify",
                      json={"razorpay_payment_id": pay_id, "razorpay_order_id": order_id,
                            "razorpay_signature": _order_sig(order_id, pay_id)},
                      headers=_user_headers("mallory@test.com"), timeout=10)
    assert r.status_code == 422, r.text
    r = requests.post(f"{APP_URL}/api/billing/topup/verify",
                      json={"razorpay_payment_id": pay_id, "razorpay_order_id": order_id,
                            "razorpay_signature": _order_sig(order_id, pay_id)},
                      headers=_user_headers("dave@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    assert credits_mod.get_balance("dave@test.com")["topup_minutes"] == 0, "verify must not grant minutes"
    # payment.captured grants exactly 60 minutes.
    r = _webhook("payment.captured", None,
                 {"id": pay_id, "order_id": order_id, "amount": 29900,
                  "currency": "INR", "method": "upi"})
    assert r.status_code == 200, r.text
    assert r.json().get("minutes_granted") is True, r.text
    assert credits_mod.get_balance("dave@test.com")["topup_minutes"] == 60
    # Same delivery again -> duplicate. A NEW delivery for the same
    # order is ignored (order already granted) — still exactly 60.
    eid = f"evt_test{_EVT_N[0]}"
    r = _webhook("payment.captured", None,
                 {"id": pay_id, "order_id": order_id, "amount": 29900,
                  "currency": "INR", "method": "upi"}, event_id=eid)
    assert r.json()["status"] == "duplicate", r.text
    r = _webhook("payment.captured", None,
                 {"id": pay_id, "order_id": order_id, "amount": 29900,
                  "currency": "INR", "method": "upi"})
    assert r.status_code == 200, r.text
    assert r.json().get("minutes_granted") in (False, None) or r.json().get("ignored"), r.text
    assert credits_mod.get_balance("dave@test.com")["topup_minutes"] == 60
    print("ok: top-up adds exactly 60 minutes once (verify grants nothing)")


def test_change_plan():
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": "creator", "period": "monthly"},
                      headers=_user_headers("erin@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    sub_id = r.json()["razorpay_subscription_id"]
    now = int(time.time())
    _activate("erin@test.com", sub_id, now, now + 30 * 24 * 3600)
    # Business is never a change-plan target.
    r = requests.post(f"{APP_URL}/api/billing/change-plan",
                      json={"plan_id": "enterprise", "period": "monthly"},
                      headers=_user_headers("erin@test.com"), timeout=10)
    assert r.status_code == 422, r.text
    # Upgrade applies NOW.
    r = requests.post(f"{APP_URL}/api/billing/change-plan",
                      json={"plan_id": "studio-pro", "period": "monthly"},
                      headers=_user_headers("erin@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    assert r.json()["applies"] == "now", r.text
    assert _plan_slug("erin@test.com") == "studio-pro"
    # Downgrade applies at the cycle end.
    r = requests.post(f"{APP_URL}/api/billing/change-plan",
                      json={"plan_id": "creator", "period": "monthly"},
                      headers=_user_headers("erin@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    assert r.json()["applies"] == "cycle_end", r.text
    assert r.json()["pending_plan_id"] == "creator", r.text
    assert _plan_slug("erin@test.com") == "studio-pro", "downgrade must wait for cycle end"
    print("ok: change-plan upgrade now / downgrade at cycle end / Business refused")


def test_webhook_replay_and_legacy_route():
    # Replay Alice's activated event: processed again, still 1 grant.
    events = requests.get(f"{APP_URL}/api/admin/razorpay/webhooks",
                          headers=_admin_headers(), timeout=10)
    assert events.status_code == 200, events.text
    alice_sub = requests.get(f"{APP_URL}/api/billing/me",
                             headers=_user_headers("alice@test.com"),
                             timeout=10).json()["subscription"]["razorpay_subscription_id"]
    activated = next(
        e for e in events.json()
        if e.get("event_type") == "subscription.activated"
        and (e.get("payload") or {}).get("payload", {}).get("subscription", {}).get("entity", {}).get("id") == alice_sub)
    r = requests.post(
        f"{APP_URL}/api/admin/razorpay/webhooks/{activated['razorpay_event_id']}/replay",
        headers=_admin_headers(), timeout=10)
    assert r.status_code == 200, r.text
    assert _plan_renewal_grants("alice@test.com") == 1
    # Legacy route: /api/payments/webhook/razorpay routes subscription
    # events to the same handler.
    payload = {"id": "evt_legacy1", "event": "subscription.paused",
               "payload": {"subscription": {"entity": {"id": alice_sub}}}}
    raw = json.dumps(payload).encode()
    r = requests.post(f"{APP_URL}/api/payments/webhook/razorpay", data=raw,
                      headers={"Content-Type": "application/json",
                               "X-Razorpay-Signature": _rzp_sig(raw),
                               "X-Razorpay-Event-Id": "evt_legacy1",
                               "X-Forwarded-For": _next_ip()}, timeout=10)
    assert r.status_code == 200, r.text
    print("ok: webhook replay grants nothing twice; legacy webhook route works")


def test_downgrade_job_past_due():
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": "creator", "period": "monthly"},
                      headers=_user_headers("frank@test.com"), timeout=10)
    assert r.status_code == 200, r.text
    sub_id = r.json()["razorpay_subscription_id"]
    now = int(time.time())
    _activate("frank@test.com", sub_id, now, now + 30 * 24 * 3600)
    # Period ends with no renewal. The gateway still says active ->
    # past_due, plan kept (not silently dropped).
    _set_rzp_current_end("frank@test.com", now - 3600)
    FAKE["subs"][sub_id]["status"] = "active"
    r = requests.post(f"{APP_URL}/api/admin/razorpay/run-downgrades",
                      headers=_admin_headers(), timeout=15)
    assert r.status_code == 200, r.text
    assert _plan_slug("frank@test.com") == "creator"
    me = requests.get(f"{APP_URL}/api/billing/me", headers=_user_headers("frank@test.com"), timeout=10).json()
    assert me["subscription"]["status"] == "past_due", me
    # Gateway now says cancelled -> the job drops him to Free.
    FAKE["subs"][sub_id]["status"] = "cancelled"
    r = requests.post(f"{APP_URL}/api/admin/razorpay/run-downgrades",
                      headers=_admin_headers(), timeout=15)
    assert r.status_code == 200, r.text
    assert _plan_slug("frank@test.com") == "starter"
    print("ok: downgrade job past_due then Free on gateway-cancelled")


def test_admin_payments_overview():
    r = requests.get(f"{APP_URL}/api/admin/payments", headers=_admin_headers(), timeout=10)
    assert r.status_code == 200, r.text
    body = r.json()
    assert "payments" in body and "subscriptions" in body and "plan_breakdown" in body, body
    assert any(p.get("user_id") == "alice@test.com" for p in body["payments"]), body
    print("ok: admin payments overview")


def main():
    fake, proc = _boot()
    assert admin_login(), "admin cookie login failed"
    failures = []
    try:
        tests = [
            ("status+sync", test_status_and_sync),
            ("subscribe-rejections", test_subscribe_rejections),
            ("subscribe+verify", test_subscribe_and_verify),
            ("unpaid-created-replaced", test_unpaid_created_replaced),
        ]
        alice_sub = None
        for name, fn in tests:
            try:
                out = fn()
                if name == "subscribe+verify":
                    alice_sub = out
            except Exception as e:  # noqa: BLE001 - report and continue
                failures.append((name, e))
                print(f"FAIL {name}: {e!r}")
        for name, fn in (
            ("webhook-signatures", lambda: test_webhook_signatures(alice_sub)),
            ("activated-grants-once", lambda: test_activated_grants_once(alice_sub)),
            ("active-paid-blocks", lambda: test_active_paid_still_blocks(alice_sub)),
            ("failed-payment-flow", test_failed_payment_flow),
            ("cancel-then-lapse", test_cancel_then_lapse),
            ("topup-60-once", test_topup_exactly_60_once),
            ("change-plan", test_change_plan),
            ("replay+legacy-route", test_webhook_replay_and_legacy_route),
            ("downgrade-job-past-due", test_downgrade_job_past_due),
            ("admin-payments", test_admin_payments_overview),
            ("gateway-502-alert", test_gateway_502_alerts_admin),
            ("webhook-failure-alert", lambda: test_webhook_dispatch_failure_alerts_admin(alice_sub)),
        ):
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - report and continue
                failures.append((name, e))
                print(f"FAIL {name}: {e!r}")
    finally:
        _shutdown(fake, proc)
    print(f"\n{'ALL GREEN' if not failures else f'{len(failures)} FAILURES'} "
          f"({len(failures)} failed of 16 groups)")
    for name, e in failures:
        print(f"  - {name}: {e!r}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
