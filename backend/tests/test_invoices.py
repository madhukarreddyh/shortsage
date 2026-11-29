"""Invoices tests (W4, durable system) — simulated VERIFIED webhooks
against a FAKE Razorpay server on loopback (never real Razorpay).

Covers: purchase webhook -> invoice row with ALL fields; the same
webhook replayed (same event id, new event id for the same period,
and the admin replay endpoint) -> exactly 1 invoice; top-up ->
invoice; renewal (subscription.charged, new period) -> a second
invoice; verify-only (checkout confirm, no webhook) -> NO invoice;
user cannot delete (DELETE -> 404/405); cross-user access denied;
download returns 200 with the invoice content; admin lists all.

STORE NOTE: the invoices table does not exist in the TEST Supabase
project yet (W1 DDL not run — REST returns PGRST205). These tests
therefore run against the local JSON stub store (SUPABASE_URL is
empty here, exactly like test_razorpay_billing.py), which exercises
the same create/list/get code paths the REST store uses. A separate
REST probe at the end checks the TEST project table and reports
BLOCKED-ON-DDL when it is missing — it is never marked PASS.

Run alone (it owns its temp data dirs and ports 8014/8015):
    cd backend && .venv/bin/python tests/test_invoices.py
"""
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

APP_PORT = 8014
FAKE_PORT = 8015
APP_URL = f"http://127.0.0.1:{APP_PORT}"
FAKE_URL = f"http://127.0.0.1:{FAKE_PORT}"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "test-admin-password-1"

ALICE = "alice@test.com"
BOB = "bob@test.com"
DAVE = "dave@test.com"


def _admin_credential_json() -> str:
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
    try:
        r = requests.post(f"{APP_URL}/api/admin/login",
                          json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=10)
        cookie = r.headers.get("set-cookie", "")
        if r.status_code == 200 and cookie.startswith("shortsage-admin="):
            ADMIN["Cookie"] = cookie.split(";", 1)[0]
            return True
        return False
    except Exception:
        return False


# Capture any Supabase env the RUNNER sourced, before this file
# overwrites it with the stub-store env below — the REST probe at
# the end uses these captured values (keys are never printed).
_OUTER_SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
_OUTER_SERVICE_KEY = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
                      or os.environ.get("SUPABASE_SERVICE_KEY") or "")

# --- Temp data dirs (own them; never touch the live backend/data) ---------
_TMP = tempfile.mkdtemp(prefix="shortsage-invoices-test-")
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
    "SHORTSAGE_INVOICES_DATA_DIR",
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
    ("SHORTSAGE_INVOICES_FILE", "invoices.json"),
):
    os.environ[_var] = os.path.join(_TMP, _name)
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_ANON_KEY"] = ""
os.environ["SUPABASE_SERVICE_ROLE_KEY"] = ""
os.environ["SUPABASE_SERVICE_KEY"] = ""
os.environ["ADMIN_TOKEN"] = "test123"
os.environ["SHORTSAGE_ADMIN_DATA_DIR"] = _TMP
os.environ["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
os.environ["RAZORPAY_API_BASE"] = FAKE_URL
os.environ["RAZORPAY_KEY_ID"] = "rzp_test_invoices"
os.environ["RAZORPAY_KEY_SECRET"] = "rzp_secret_invoices"
os.environ["RAZORPAY_WEBHOOK_SECRET"] = "whsec_test_invoices"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import plans as plans_mod  # noqa: E402
from app import subscriptions as subscriptions_mod  # noqa: E402
from app import topup_packs as topup_packs_mod  # noqa: E402
from app import invoices as invoices_mod  # noqa: E402

plans_mod.seed_plans()
topup_packs_mod.seed_topup_packs()

# --- Fake Razorpay state ----------------------------------------------------
FAKE = {"plans": {}, "subs": {}, "orders": {}, "calls": [],
        "n_plan": [0], "n_sub": [0], "n_order": [0]}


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
            FAKE["plans"][pid] = {"id": pid, "period": payload.get("period"),
                                  "item": payload.get("item") or {}, "status": "active"}
            return self._json(200, FAKE["plans"][pid])
        if method == "POST" and parts == ["subscriptions"]:
            FAKE["n_sub"][0] += 1
            sid = f"sub_test{FAKE['n_sub'][0]}"
            FAKE["subs"][sid] = {"id": sid, "plan_id": payload.get("plan_id"),
                                 "status": "created", "notes": payload.get("notes") or {}}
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
        if method == "POST" and parts == ["orders"]:
            FAKE["n_order"][0] += 1
            oid = f"order_test{FAKE['n_order'][0]}"
            FAKE["orders"][oid] = {"id": oid, "amount": payload.get("amount"),
                                   "currency": payload.get("currency"),
                                   "receipt": payload.get("receipt"), "status": "created"}
            return self._json(200, FAKE["orders"][oid])
        return self._json(404, {"error": {"code": "BAD_REQUEST_ERROR", "description": f"unhandled {method} {path}"}})


# --- Boot -------------------------------------------------------------------
_IP_N = [0]


def _next_ip():
    _IP_N[0] += 1
    return f"10.9.8.{_IP_N[0] % 250 + 1}"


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
    return hmac.new(b"whsec_test_invoices", body, hashlib.sha256).hexdigest()


def _webhook(event: str, sub_entity: dict | None = None, pay_entity: dict | None = None,
             event_id: str | None = None, bad_sig: bool = False) -> requests.Response:
    _EVT_N[0] += 1
    eid = event_id or f"evt_inv{_EVT_N[0]}"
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


def _subscribe(email: str, plan: str = "creator", period: str = "monthly") -> str:
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      json={"plan_id": plan, "period": period},
                      headers=_user_headers(email), timeout=10)
    assert r.status_code == 200, r.text
    return r.json()["razorpay_subscription_id"]


def _activate(email: str, sub_id: str, start: int, end: int, amount: int = 79900) -> dict:
    r = _webhook("subscription.activated", _sub_entity(sub_id, start, end),
                 {"id": f"pay_{sub_id}", "amount": amount, "currency": "INR",
                  "method": "card", "subscription_id": sub_id})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "processed", r.text
    return r.json()


def _my_invoices(email: str) -> list:
    r = requests.get(f"{APP_URL}/api/me/invoices", headers=_user_headers(email), timeout=10)
    assert r.status_code == 200, r.text
    return r.json()["invoices"]


def _invoice_count(email: str) -> int:
    return len(_my_invoices(email))


# --- Tests ------------------------------------------------------------------

def test_module_numbering_and_idempotency():
    """Unit-level: sequential SS-YYYY-NNNN numbers + same
    transaction_id returns the existing invoice (created=False).
    Runs against a scratch file, never the server's store."""
    import pathlib
    scratch = pathlib.Path(_TMP) / "invoices_unit.json"
    old_path = invoices_mod.INVOICES_PATH
    invoices_mod.INVOICES_PATH = scratch
    try:
        assert invoices_mod.store_kind() == "json", "unit test expects the JSON stub store"
        year = datetime.now(timezone.utc).year
        first = invoices_mod.create_invoice(
            user_email="unit@test.com", user_name="Unit Test",
            transaction_id="txn_unit_1", plan_slug="creator", plan_name="Creator",
            billing_period="monthly", amount_major=799.00, currency="INR",
            start_date="2026-11-01", expiry_date="2026-12-01", kind="purchase")
        assert first["created"] is True, first
        assert first["invoice"]["invoice_number"] == f"SS-{year}-0001", first
        assert first["invoice"]["amount"] == 799.00, first
        assert first["invoice"]["status"] == "paid", first
        again = invoices_mod.create_invoice(
            user_email="unit@test.com", transaction_id="txn_unit_1",
            plan_slug="creator", plan_name="Creator", billing_period="monthly",
            amount_major=799.00, currency="INR", kind="purchase")
        assert again["created"] is False, again
        assert again["invoice"]["invoice_number"] == f"SS-{year}-0001", again
        second = invoices_mod.create_invoice(
            user_email="unit@test.com", transaction_id="txn_unit_2",
            plan_slug="creator", plan_name="Creator", billing_period="monthly",
            amount_major=799.00, currency="INR", kind="renewal")
        assert second["invoice"]["invoice_number"] == f"SS-{year}-0002", second
        assert invoices_mod.get_for_user("unit@test.com", f"SS-{year}-0001") is not None
        assert invoices_mod.get_for_user("other@test.com", f"SS-{year}-0001") is None
        print("ok: module numbering SS-YYYY-NNNN + transaction_id idempotency (unit)")
    finally:
        invoices_mod.INVOICES_PATH = old_path


def test_verify_creates_no_invoice(alice_sub: str):
    """Checkout verify alone (no webhook) creates NO invoice — the
    invoice only ever follows a verified webhook grant."""
    pay_id = "pay_alice_checkout_inv"
    r = requests.post(f"{APP_URL}/api/billing/verify",
                      json={"razorpay_payment_id": pay_id,
                            "razorpay_subscription_id": alice_sub,
                            "razorpay_signature": hmac.new(
                                b"rzp_secret_invoices",
                                f"{pay_id}|{alice_sub}".encode(), hashlib.sha256).hexdigest()},
                      headers=_user_headers(ALICE), timeout=10)
    assert r.status_code == 200, r.text
    assert _invoice_count(ALICE) == 0, "verify must not create an invoice"
    print("ok: checkout verify creates no invoice")


def test_purchase_invoice(alice_sub: str):
    """subscription.activated (verified) -> invoice with ALL fields."""
    now = int(time.time())
    start, end = now, now + 30 * 24 * 3600
    _activate(ALICE, alice_sub, start, end)
    assert subscriptions_mod.get_subscription(ALICE).get("plan_slug") == "creator"
    invs = _my_invoices(ALICE)
    assert len(invs) == 1, invs
    inv = invs[0]
    year = datetime.now(timezone.utc).year
    assert re.fullmatch(rf"SS-{year}-\d{{4}}", inv["invoice_number"]), inv
    assert inv["invoice_number"] == f"SS-{year}-0001", inv
    assert inv["user_email"] == ALICE, inv
    assert inv["transaction_id"] == f"pay_{alice_sub}", inv
    assert inv["plan_slug"] == "creator" and inv["plan_name"] == "Creator", inv
    assert inv["billing_period"] == "monthly", inv
    assert inv["amount"] == 799.00 and inv["currency"] == "INR", inv
    assert inv["start_date"] == datetime.fromtimestamp(start, tz=timezone.utc).date().isoformat(), inv
    assert inv["expiry_date"] == datetime.fromtimestamp(end, tz=timezone.utc).date().isoformat(), inv
    assert inv["status"] == "paid", inv
    assert inv["created_at"], inv
    print(f"ok: purchase invoice {inv['invoice_number']} with all fields (₹799.00, Creator/monthly)")
    return start, end


def test_replay_creates_no_second_invoice(alice_sub: str, start: int, end: int):
    """Same delivery again (same event id) -> duplicate, still 1
    invoice. A NEW event for the SAME period (different payment id)
    -> no second grant, still 1 invoice. Admin replay endpoint ->
    still 1 invoice."""
    r = _webhook("subscription.activated", _sub_entity(alice_sub, start, end),
                 {"id": f"pay_{alice_sub}", "amount": 79900, "currency": "INR",
                  "method": "card", "subscription_id": alice_sub},
                 event_id="evt_inv1")
    assert r.status_code == 200, r.text
    assert _invoice_count(ALICE) == 1
    r = _webhook("subscription.activated", _sub_entity(alice_sub, start, end),
                 {"id": f"pay_{alice_sub}", "amount": 79900, "currency": "INR",
                  "method": "card", "subscription_id": alice_sub},
                 event_id="evt_inv1")
    assert r.json()["status"] == "duplicate", r.text
    assert _invoice_count(ALICE) == 1
    r = _webhook("subscription.charged", _sub_entity(alice_sub, start, end),
                 {"id": "pay_alice_renewal_dup", "amount": 79900, "currency": "INR",
                  "method": "card", "subscription_id": alice_sub})
    assert r.status_code == 200, r.text
    assert r.json().get("minutes_granted") is False, r.text
    assert _invoice_count(ALICE) == 1, "same-period charged event must not invoice twice"
    events = requests.get(f"{APP_URL}/api/admin/razorpay/webhooks",
                          headers=_admin_headers(), timeout=10)
    assert events.status_code == 200, events.text
    activated = next(
        e for e in events.json()
        if e.get("event_type") == "subscription.activated"
        and (e.get("payload") or {}).get("payload", {}).get("subscription", {}).get("entity", {}).get("id") == alice_sub)
    r = requests.post(
        f"{APP_URL}/api/admin/razorpay/webhooks/{activated['razorpay_event_id']}/replay",
        headers=_admin_headers(), timeout=10)
    assert r.status_code == 200, r.text
    assert _invoice_count(ALICE) == 1, "admin webhook replay must not invoice twice"
    print("ok: replay (same event / same period / admin replay) -> still exactly 1 invoice")


def test_renewal_invoice(alice_sub: str, start: int, end: int):
    """subscription.charged for a NEW period -> a second invoice."""
    start2, end2 = end, end + 30 * 24 * 3600
    r = _webhook("subscription.charged", _sub_entity(alice_sub, start2, end2),
                 {"id": f"pay_{alice_sub}_r2", "amount": 79900, "currency": "INR",
                  "method": "card", "subscription_id": alice_sub})
    assert r.status_code == 200, r.text
    assert r.json().get("minutes_granted") is True, r.text
    invs = _my_invoices(ALICE)
    assert len(invs) == 2, invs
    numbers = sorted(i["invoice_number"] for i in invs)
    year = datetime.now(timezone.utc).year
    assert numbers == [f"SS-{year}-0001", f"SS-{year}-0002"], numbers
    renewal = next(i for i in invs if i["transaction_id"] == f"pay_{alice_sub}_r2")
    assert renewal["amount"] == 799.00 and renewal["plan_name"] == "Creator", renewal
    assert renewal["start_date"] == datetime.fromtimestamp(start2, tz=timezone.utc).date().isoformat(), renewal
    print(f"ok: renewal invoice {renewal['invoice_number']} (second invoice, new period)")
    return numbers[1]


def test_topup_invoice():
    """Top-up: verify creates nothing; payment.captured (verified)
    grants minutes AND creates the top-up invoice (₹299, 180 days);
    a redelivery creates no second invoice."""
    sub_id = _subscribe(DAVE)
    now = int(time.time())
    _activate(DAVE, sub_id, now, now + 30 * 24 * 3600)
    assert _invoice_count(DAVE) == 1, "dave's purchase must have invoiced once"
    r = requests.post(f"{APP_URL}/api/billing/topup", json={"pack_id": "topup-60"},
                      headers=_user_headers(DAVE), timeout=10)
    assert r.status_code == 200, r.text
    order = r.json()
    assert order["amount_minor"] == 29900 and order["currency"] == "INR", order
    order_id = order["razorpay_order_id"]
    pay_id = "pay_dave_topup_inv"
    r = requests.post(f"{APP_URL}/api/billing/topup/verify",
                      json={"razorpay_payment_id": pay_id, "razorpay_order_id": order_id,
                            "razorpay_signature": hmac.new(
                                b"rzp_secret_invoices",
                                f"{pay_id}|{order_id}".encode(), hashlib.sha256).hexdigest()},
                      headers=_user_headers(DAVE), timeout=10)
    assert r.status_code == 200, r.text
    assert _invoice_count(DAVE) == 1, "top-up verify must not create an invoice"
    r = _webhook("payment.captured", None,
                 {"id": pay_id, "order_id": order_id, "amount": 29900,
                  "currency": "INR", "method": "upi"})
    assert r.status_code == 200, r.text
    assert r.json().get("minutes_granted") is True, r.text
    invs = _my_invoices(DAVE)
    assert len(invs) == 2, invs
    topup = next(i for i in invs if i["transaction_id"] == pay_id)
    assert topup["plan_name"] == "Top-up 60 minutes", topup
    assert topup["plan_slug"] == "topup-60", topup
    assert topup["billing_period"] == "one-time", topup
    assert topup["amount"] == 299.00 and topup["currency"] == "INR", topup
    today = datetime.now(timezone.utc).date()
    assert topup["start_date"] == today.isoformat(), topup
    assert topup["expiry_date"] == (today + timedelta(days=180)).isoformat(), topup
    assert topup["status"] == "paid", topup
    r = _webhook("payment.captured", None,
                 {"id": pay_id, "order_id": order_id, "amount": 29900,
                  "currency": "INR", "method": "upi"})
    assert r.status_code == 200, r.text
    assert _invoice_count(DAVE) == 2, "top-up redelivery must not invoice twice"
    print(f"ok: top-up invoice {topup['invoice_number']} (₹299.00, 180-day expiry, once only)")
    return topup["invoice_number"]


def test_ownership_and_download(alice_number: str):
    """Bob cannot read Alice's invoice (404) and sees an empty list;
    Alice can view + download hers (200, content present)."""
    r = requests.get(f"{APP_URL}/api/me/invoices/{alice_number}",
                     headers=_user_headers(BOB), timeout=10)
    assert r.status_code == 404, r.text
    r = requests.get(f"{APP_URL}/api/me/invoices", headers=_user_headers(BOB), timeout=10)
    assert r.status_code == 200 and r.json()["invoices"] == [], r.text
    r = requests.get(f"{APP_URL}/api/me/invoices/{alice_number}",
                     headers=_user_headers(ALICE), timeout=10)
    assert r.status_code == 200, r.text
    assert r.json()["invoice"]["invoice_number"] == alice_number, r.text
    r = requests.get(f"{APP_URL}/api/me/invoices/{alice_number}/download",
                     headers=_user_headers(ALICE), timeout=10)
    assert r.status_code == 200, r.text
    assert alice_number in r.text and "ShortSage" in r.text, r.text[:300]
    assert "799.00" in r.text and ALICE in r.text, r.text[:500]
    r = requests.get(f"{APP_URL}/api/me/invoices/{alice_number}/download",
                     headers=_user_headers(BOB), timeout=10)
    assert r.status_code == 404, r.text
    print("ok: cross-user access denied (404), owner view + download 200 with content")


def test_no_delete_and_admin_list(alice_number: str):
    """No DELETE route exists for invoices (404/405), and the admin
    lists every invoice."""
    for url in (f"{APP_URL}/api/me/invoices/{alice_number}",
                f"{APP_URL}/api/admin/invoices/{alice_number}"):
        r = requests.delete(url, headers=_user_headers(ALICE), timeout=10)
        assert r.status_code in (404, 405), (url, r.status_code, r.text)
    r = requests.delete(f"{APP_URL}/api/me/invoices/{alice_number}",
                        headers=_admin_headers(), timeout=10)
    assert r.status_code in (404, 405), r.text
    r = requests.get(f"{APP_URL}/api/admin/invoices", headers=_admin_headers(), timeout=10)
    assert r.status_code == 200, r.text
    numbers = [i["invoice_number"] for i in r.json()["invoices"]]
    assert alice_number in numbers, numbers
    assert len(numbers) >= 4, numbers  # alice x2 + dave x2
    r = requests.get(f"{APP_URL}/api/admin/invoices", headers=_user_headers(ALICE), timeout=10)
    assert r.status_code in (401, 403), r.text
    r = requests.get(f"{APP_URL}/api/me/invoices", timeout=10)
    assert r.status_code == 401, r.text
    print(f"ok: DELETE -> 404/405 (no delete route), admin lists all ({len(numbers)} invoices), user admin-list denied")


def probe_rest_table() -> str:
    """Honest probe of the TEST Supabase project (only runs when the
    test env is present in the environment — keys are never printed).
    Returns 'blocked' (PGRST205, DDL not run), 'present' (table
    exists), or 'skipped' (no Supabase env). NEVER counted as PASS."""
    url = _OUTER_SUPABASE_URL.rstrip("/")
    key = _OUTER_SERVICE_KEY
    if not url or not key:
        return "skipped"
    try:
        r = requests.get(f"{url}/rest/v1/invoices?select=id&limit=1",
                         headers={"apikey": key, "Authorization": f"Bearer {key}"},
                         timeout=15)
        try:
            code = r.json().get("code")
        except Exception:
            code = None
        if r.status_code == 404 and code == "PGRST205":
            return "blocked"
        if r.status_code == 200:
            return "present"
        return f"unexpected-{r.status_code}"
    except Exception as e:  # noqa: BLE001 - probe failure is a finding, not a crash
        return f"error:{type(e).__name__}"


def main() -> int:
    failures: list[tuple[str, Exception]] = []
    test_module_numbering_and_idempotency()
    fake, proc = _boot()
    try:
        assert admin_login(), "admin login failed"
        r = requests.post(f"{APP_URL}/api/admin/razorpay/sync-plans",
                          headers=_admin_headers(), timeout=15)
        assert r.status_code == 200, r.text
        assert len(r.json()["synced"]) == 8, r.text
        print("ok: razorpay plans synced (8, fake gateway)")
        alice_sub = _subscribe(ALICE)
        for name, fn in (
            ("verify-no-invoice", lambda: test_verify_creates_no_invoice(alice_sub)),
        ):
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - report and continue
                failures.append((name, e))
                print(f"FAIL {name}: {e!r}")
        start = end = 0
        try:
            start, end = test_purchase_invoice(alice_sub) or (0, 0)
        except Exception as e:  # noqa: BLE001
            failures.append(("purchase-invoice", e))
            print(f"FAIL purchase-invoice: {e!r}")
        alice_number = None
        if not failures or True:
            try:
                invs = _my_invoices(ALICE)
                alice_number = invs[0]["invoice_number"] if invs else None
            except Exception:  # noqa: BLE001
                pass
        for name, fn in (
            ("replay-once", lambda: test_replay_creates_no_second_invoice(alice_sub, start, end)),
            ("renewal-invoice", lambda: test_renewal_invoice(alice_sub, start, end)),
            ("topup-invoice", test_topup_invoice),
        ):
            try:
                out = fn()
                if name == "renewal-invoice":
                    alice_number = out
            except Exception as e:  # noqa: BLE001 - report and continue
                failures.append((name, e))
                print(f"FAIL {name}: {e!r}")
        if alice_number is None:
            try:
                alice_number = _my_invoices(ALICE)[0]["invoice_number"]
            except Exception:  # noqa: BLE001
                alice_number = "SS-0000-0000"
        for name, fn in (
            ("ownership-download", lambda: test_ownership_and_download(alice_number)),
            ("no-delete-admin-list", lambda: test_no_delete_and_admin_list(alice_number)),
        ):
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - report and continue
                failures.append((name, e))
                print(f"FAIL {name}: {e!r}")
    finally:
        _shutdown(fake, proc)
    probe = probe_rest_table()
    if probe == "blocked":
        print("REST PROBE: BLOCKED-ON-DDL — TEST Supabase has no public.invoices table (PGRST205); "
              "DB-backed invoice tests are blocked until W1's DDL runs. NOT marked PASS.")
    elif probe == "present":
        print("REST PROBE: table public.invoices EXISTS in the TEST project — REST path not exercised "
              "by this run (server booted with Supabase off); re-run with Supabase env to exercise it.")
    elif probe == "skipped":
        print("REST PROBE: skipped (no Supabase env in this run).")
    else:
        print(f"REST PROBE: {probe} (unexpected — needs a look).")
    print(f"\n{'ALL GREEN' if not failures else f'{len(failures)} FAILURES'} "
          f"({len(failures)} failed of 8 groups; REST probe: {probe})")
    for name, e in failures:
        print(f"  - {name}: {e!r}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
