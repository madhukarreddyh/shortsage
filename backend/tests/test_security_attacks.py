"""Build 0 attack probe — re-prove the 7 security protections with FRESH
live-HTTP attacks against a staging app subprocess + a FAKE Razorpay
server on loopback. No real keys, no real charges, ever.

Boots its own backend on 127.0.0.1:8187 with temp data dirs and a fake
Razorpay on 127.0.0.1:8188 (same harness pattern as
tests/test_razorpay_billing.py). Prints one PASS/FAIL line per attack
with the exact request and response. Exit 0 only if all 7 pass.

Run alone: cd backend && .venv/bin/python ~/workspace/.tmp/bugbounty-attack-probe.py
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

APP_PORT = 8187
FAKE_PORT = 8188
APP_URL = f"http://127.0.0.1:{APP_PORT}"
FAKE_URL = f"http://127.0.0.1:{FAKE_PORT}"

ADMIN_EMAIL = "admin@attacktest.com"
ADMIN_PASSWORD = "Attack-Admin-2026-Strong!"
ALICE = "alice@attacktest.com"
BOB = "bob@attacktest.com"
CAROL = "carol@attacktest.com"
VICTIM = "victim@attacktest.com"

RZ_SECRET = "rzp_secret_attack"
RZ_KEY = "rzp_test_attack"
WH_SECRET = "whsec_test_attack"

RESULTS = []


def report(name, passed, detail):
    RESULTS.append((name, passed))
    print(f"[{'PASS' if passed else 'FAIL'}] {name}: {detail}", flush=True)


# --- Temp data dirs (own them; never touch live backend/data) ---------------
_TMP = tempfile.mkdtemp(prefix="shortsage-attack-probe-")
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
    "SHORTSAGE_PUBLIC_API_DATA_DIR",
    "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR",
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
# Build the admin credential record (hash + salt only, never plaintext).
_salt = os.urandom(16)
os.environ["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = json.dumps({
    "email": ADMIN_EMAIL, "salt": _salt.hex(),
    "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), _salt, 200_000).hex(),
})
os.environ["RAZORPAY_API_BASE"] = FAKE_URL
os.environ["RAZORPAY_KEY_ID"] = RZ_KEY
os.environ["RAZORPAY_KEY_SECRET"] = RZ_SECRET
os.environ["RAZORPAY_WEBHOOK_SECRET"] = WH_SECRET

BACKEND_ROOT = "/home/hatch/workspace/shortwave-bugbounty-staging/backend"
sys.path.insert(0, BACKEND_ROOT)
from app import plans as plans_mod  # noqa: E402
from app import topup_packs as topup_packs_mod  # noqa: E402

plans_mod.seed_plans()
topup_packs_mod.seed_topup_packs()

# --- Fake Razorpay -----------------------------------------------------------
FAKE = {"plans": {}, "subs": {}, "orders": {}, "calls": [],
        "n_plan": [0], "n_sub": [0], "n_order": [0]}


class _FakeHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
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

    def do_POST(self):
        self._handle("POST")

    def do_GET(self):
        self._handle("GET")

    def do_PATCH(self):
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
            FAKE["plans"][pid] = {"id": pid, "period": payload.get("period"),
                                  "interval": payload.get("interval"),
                                  "item": item, "status": "active"}
            return self._json(200, FAKE["plans"][pid])
        if method == "POST" and parts == ["subscriptions"]:
            FAKE["n_sub"][0] += 1
            sid = f"sub_test{FAKE['n_sub'][0]}"
            FAKE["subs"][sid] = {"id": sid, "plan_id": payload.get("plan_id"),
                                 "status": "created",
                                 "total_count": payload.get("total_count"),
                                 "customer_notify": payload.get("customer_notify"),
                                 "notes": payload.get("notes") or {},
                                 "current_start": None, "current_end": None,
                                 "paid_count": 0, "cancel_at_cycle_end": False}
            return self._json(200, FAKE["subs"][sid])
        if method == "GET" and len(parts) == 2 and parts[0] == "subscriptions":
            sub = FAKE["subs"].get(parts[1])
            if sub is None:
                return self._json(404, {"error": {"code": "BAD_REQUEST_ERROR",
                                                  "description": "No such subscription"}})
            return self._json(200, sub)
        if method == "POST" and parts == ["orders"]:
            FAKE["n_order"][0] += 1
            oid = f"order_test{FAKE['n_order'][0]}"
            FAKE["orders"][oid] = {"id": oid, "amount": payload.get("amount"),
                                   "currency": payload.get("currency"),
                                   "receipt": payload.get("receipt"),
                                   "status": "created"}
            return self._json(200, FAKE["orders"][oid])
        return self._json(404, {"error": {"code": "BAD_REQUEST_ERROR",
                                          "description": f"unhandled {method} {path}"}})


# --- Boot --------------------------------------------------------------------
_IP_N = [0]


def _next_ip():
    _IP_N[0] += 1
    return f"10.8.8.{_IP_N[0] % 250 + 1}"


def _user_headers(email, ip=None):
    return {"X-User-Email": email, "X-Forwarded-For": ip or _next_ip()}


ADMIN = {}


def admin_login():
    r = requests.post(f"{APP_URL}/api/admin/login",
                      json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=10)
    cookie = r.headers.get("set-cookie", "")
    if r.status_code == 200 and cookie.startswith("shortsage-admin="):
        ADMIN["Cookie"] = cookie.split(";", 1)[0]
        return True
    print("admin login failed:", r.status_code, r.text[:300])
    return False


def _admin_headers(ip=None):
    return {**ADMIN, "X-Forwarded-For": ip or _next_ip()}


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
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    env = dict(os.environ)
    root = BACKEND_ROOT
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(APP_PORT)],
        cwd=root, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _wait_up(f"{APP_URL}/api/health")
    return fake, proc


def _shutdown(fake, proc):
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    fake.shutdown()


# --- Helpers -----------------------------------------------------------------
def _plan_slug(email):
    r = requests.get(f"{APP_URL}/api/me/api-access", headers=_user_headers(email), timeout=10)
    try:
        return r.json().get("plan_slug")
    except Exception:
        return f"<{r.status_code} {r.text[:120]}>"


def _checkout_sig(payment_id, subscription_id):
    return hmac.new(RZ_SECRET.encode(), f"{payment_id}|{subscription_id}".encode(),
                    hashlib.sha256).hexdigest()


def _webhook_sig(raw: bytes):
    return hmac.new(WH_SECRET.encode(), raw, hashlib.sha256).hexdigest()


def _plan_renewal_grants(email):
    try:
        with open(os.path.join(_TMP, "razorpay_credit_transactions.json"), encoding="utf-8") as f:
            txs = json.load(f).get("transactions") or []
        return sum(1 for t in txs
                   if t.get("kind") == "plan_renewal"
                   and (t.get("user_id") or t.get("email")) == email)
    except FileNotFoundError:
        return 0
    except Exception:
        return -1


def _creator_price():
    r = requests.get(f"{APP_URL}/api/plans", timeout=10)
    for p in r.json():
        if p.get("slug") == "creator":
            return p
    return {}


# --- Attacks -----------------------------------------------------------------
def attack1_server_pricing():
    """Tamper: send amount=1 / price=1 / currency=USD with a real plan."""
    before = len(FAKE["calls"])
    r = requests.post(f"{APP_URL}/api/billing/subscribe",
                      headers=_user_headers(ALICE),
                      json={"plan_id": "creator", "period": "monthly",
                            "amount": 1, "price": 1, "price_paise": 100,
                            "amount_paise": 100, "currency": "USD"},
                      timeout=10)
    calls = [c for c in FAKE["calls"][before:] if c[1] == "/subscriptions"]
    ok_status = r.status_code == 200
    body = r.json() if r.status_code == 200 else {}
    currency_ok = body.get("currency") == "INR"
    if calls:
        payload = calls[0][2]
        # The server-resolved Razorpay plan id for creator/monthly/INR.
        rzp_plan = None
        for pid, p in FAKE["plans"].items():
            item = p.get("item") or {}
            if item.get("amount") == 79900 and item.get("currency") == "INR":
                rzp_plan = pid
        plan_ok = payload.get("plan_id") == rzp_plan and rzp_plan is not None
        no_amount = "amount" not in payload and "price" not in payload
    else:
        plan_ok, no_amount = False, False
    plan_still_free = _plan_slug(ALICE) == "starter"
    passed = ok_status and currency_ok and plan_ok and no_amount and plan_still_free
    report("1 server-side pricing",
           passed,
           f"POST /api/billing/subscribe plan=creator amount=1 price=1 currency=USD -> "
           f"{r.status_code} currency={body.get('currency')} fake-gateway plan_id="
           f"{calls[0][2].get('plan_id') if calls else None} (server plan={rzp_plan}, "
           f"amount 79900) payload-has-amount={not no_amount} plan-after={_plan_slug(ALICE)}")
    return body.get("razorpay_subscription_id")


def attack2_plan_id_validation():
    """Fake plan ids on subscribe / change-plan / top-up."""
    r1 = requests.post(f"{APP_URL}/api/billing/subscribe",
                       headers=_user_headers(ALICE),
                       json={"plan_id": "fake-plan-xyz", "period": "monthly"}, timeout=10)
    r2 = requests.post(f"{APP_URL}/api/billing/change-plan",
                       headers=_user_headers(ALICE),
                       json={"plan_id": "no-such-plan", "period": "monthly"}, timeout=10)
    r3 = requests.post(f"{APP_URL}/api/billing/topup",
                       headers=_user_headers(ALICE),
                       json={"pack_id": "topup-9999"}, timeout=10)
    passed = r1.status_code == 422 and r2.status_code == 422 and r3.status_code == 422
    report("2 plan ID validation",
           passed,
           f"subscribe fake-plan-xyz -> {r1.status_code} {str(r1.json().get('detail'))[:60]}; "
           f"change-plan no-such-plan -> {r2.status_code}; topup topup-9999 -> {r3.status_code}; "
           f"plan-after={_plan_slug(ALICE)}")


def attack3_checkout_signature(alice_sub):
    """Bad checkout signature must be refused; good one only confirms, never grants."""
    bad = requests.post(f"{APP_URL}/api/billing/verify",
                        headers=_user_headers(ALICE),
                        json={"razorpay_payment_id": "pay_attack1",
                              "razorpay_subscription_id": alice_sub,
                              "razorpay_signature": "00" * 32},
                        timeout=10)
    good = requests.post(f"{APP_URL}/api/billing/verify",
                         headers=_user_headers(ALICE),
                         json={"razorpay_payment_id": "pay_attack1",
                               "razorpay_subscription_id": alice_sub,
                               "razorpay_signature": _checkout_sig("pay_attack1", alice_sub)},
                         timeout=10)
    plan = _plan_slug(ALICE)
    passed = bad.status_code == 401 and good.status_code == 200 and plan == "starter"
    report("3 checkout signature",
           passed,
           f"verify bad signature -> {bad.status_code} {str(bad.json().get('detail'))[:40]}; "
           f"verify good signature -> {good.status_code}; plan-after={plan} (verify never grants)")


def attack4_webhook(alice_sub):
    """Bad-signature webhook refused; valid one grants once; replay is a
    duplicate; a fake subscription id is ignored."""
    now = int(time.time())
    start, end = now, now + 30 * 24 * 3600
    payload = {"event": "subscription.activated", "id": "evt_attack_1",
               "payload": {"subscription": {"entity": {
                   "id": alice_sub, "current_start": start, "current_end": end,
                   "notes": {"user_id": ALICE}}},
                   "payment": {"entity": {"id": "pay_attack1"}}}}
    raw = json.dumps(payload).encode()
    # (a) bad signature
    bad = requests.post(f"{APP_URL}/api/webhooks/razorpay", data=raw,
                        headers={"X-Razorpay-Signature": "00" * 32,
                                 "X-Razorpay-Event-Id": "evt_attack_1",
                                 "Content-Type": "application/json"}, timeout=10)
    grants_after_bad = _plan_renewal_grants(ALICE)
    # (b) valid signature
    good = requests.post(f"{APP_URL}/api/webhooks/razorpay", data=raw,
                         headers={"X-Razorpay-Signature": _webhook_sig(raw),
                                  "X-Razorpay-Event-Id": "evt_attack_1",
                                  "Content-Type": "application/json"}, timeout=10)
    grants_after_good = _plan_renewal_grants(ALICE)
    plan_after_good = _plan_slug(ALICE)
    # (c) exact replay — same body, same event id
    replay = requests.post(f"{APP_URL}/api/webhooks/razorpay", data=raw,
                           headers={"X-Razorpay-Signature": _webhook_sig(raw),
                                    "X-Razorpay-Event-Id": "evt_attack_1",
                                    "Content-Type": "application/json"}, timeout=10)
    grants_after_replay = _plan_renewal_grants(ALICE)
    dup = "duplicate" in json.dumps(replay.json())
    # (d) valid signature, unknown subscription
    fake_payload = {"event": "subscription.activated", "id": "evt_attack_2",
                    "payload": {"subscription": {"entity": {
                        "id": "sub_unknown_999", "current_start": start,
                        "current_end": end, "notes": {"user_id": ALICE}}},
                        "payment": {"entity": {"id": "pay_attack2"}}}}
    raw2 = json.dumps(fake_payload).encode()
    fake = requests.post(f"{APP_URL}/api/webhooks/razorpay", data=raw2,
                         headers={"X-Razorpay-Signature": _webhook_sig(raw2),
                                  "X-Razorpay-Event-Id": "evt_attack_2",
                                  "Content-Type": "application/json"}, timeout=10)
    grants_after_fake = _plan_renewal_grants(ALICE)
    passed = (bad.status_code == 401 and grants_after_bad == 0
              and good.status_code == 200 and grants_after_good == 1
              and plan_after_good == "creator"
              and replay.status_code == 200 and dup and grants_after_replay == 1
              and fake.status_code == 200 and grants_after_fake == 1)
    report("4 webhook verification",
           passed,
           f"bad-sig webhook -> {bad.status_code} grants={grants_after_bad}; "
           f"valid webhook -> {good.status_code} grants={grants_after_good} plan={plan_after_good}; "
           f"replay -> {replay.status_code} duplicate={dup} grants={grants_after_replay}; "
           f"unknown-sub webhook -> {fake.status_code} grants={grants_after_fake}")


def attack5_admin_auth():
    """Change a price with no admin session, and with a forged cookie."""
    no_cookie = requests.patch(f"{APP_URL}/api/admin/plans/creator",
                               json={"price_monthly_inr_paise": 1}, timeout=10)
    forged = requests.patch(f"{APP_URL}/api/admin/plans/creator",
                            json={"price_monthly_inr_paise": 1},
                            headers={"Cookie": "shortsage-admin=deadbeefdeadbeef"}, timeout=10)
    no_cookie_get = requests.get(f"{APP_URL}/api/admin/plans", timeout=10)
    price = _creator_price().get("price_monthly_inr_paise")
    passed = (no_cookie.status_code in (401, 403)
              and forged.status_code in (401, 403)
              and no_cookie_get.status_code == 401
              and price == 79900)
    report("5 admin authentication",
           passed,
           f"PATCH /api/admin/plans/creator price_monthly_inr_paise=1 no-cookie -> {no_cookie.status_code}; "
           f"forged cookie -> {forged.status_code}; GET /api/admin/plans no-cookie -> "
           f"{no_cookie_get.status_code}; creator price-after={price} paise (must stay 79900)")


def attack6_api_authorization(bob_sub):
    """No key -> 401; read-only key on a write endpoint -> 403 (read still
    works, proving the key is valid); alice verifying bob's sub -> 403."""
    # Setup: alice -> Business plan, public API on, read-only key.
    flip = requests.post(f"{APP_URL}/api/admin/users/{ALICE}/plan",
                         headers=_admin_headers(),
                         json={"plan_slug": "enterprise"}, timeout=10)
    enable = requests.patch(f"{APP_URL}/api/admin/public-api/settings",
                            headers=_admin_headers(),
                            json={"enabled": True}, timeout=10)
    key_r = requests.post(f"{APP_URL}/api/me/api-keys",
                          headers=_user_headers(ALICE),
                          json={"name": "attack-read-key", "scopes": ["videos:read"]},
                          timeout=10)
    key = key_r.json().get("api_key", "") if key_r.status_code == 201 else ""
    no_key = requests.get(f"{APP_URL}/v1/videos", timeout=10)
    # Well-formed multipart upload (real file field) so FastAPI request
    # validation passes and the handler's scope check is what answers.
    # If the scope check were missing, accept_upload would 422 on the
    # fake bytes instead — so 403 vs 422 cleanly distinguishes.
    read_only_write = requests.post(
        f"{APP_URL}/v1/videos", headers={"X-API-Key": key},
        files={"file": ("attack.mp4", b"fake video bytes", "video/mp4")},
        timeout=10)
    read_only_read = requests.get(
        f"{APP_URL}/v1/videos", headers={"X-API-Key": key}, timeout=10)
    cross = requests.post(f"{APP_URL}/api/billing/verify",
                          headers=_user_headers(ALICE),
                          json={"razorpay_payment_id": "pay_attack2",
                                "razorpay_subscription_id": bob_sub,
                                "razorpay_signature": _checkout_sig("pay_attack2", bob_sub)},
                          timeout=10)
    passed = (flip.status_code == 200 and enable.status_code == 200
              and key_r.status_code == 201 and key
              and no_key.status_code == 401
              and read_only_write.status_code == 403
              and read_only_read.status_code == 200
              and cross.status_code == 403)
    report("6 API authorization",
           passed,
           f"setup flip={flip.status_code} api-enable={enable.status_code} key-create={key_r.status_code}; "
           f"GET /v1/videos no-key -> {no_key.status_code}; POST /v1/videos read-only-key -> "
           f"{read_only_write.status_code}; GET /v1/videos read-only-key -> {read_only_read.status_code}; "
           f"alice verifies bob's sub -> {cross.status_code}")


def attack7_rate_limiting():
    """Login burst from one IP; general-API burst as one Free user."""
    ip = _next_ip()
    statuses = []
    for _ in range(12):
        r = requests.post(f"{APP_URL}/api/auth/login",
                          headers={"X-Forwarded-For": ip},
                          json={"email": VICTIM, "password": "wrong-password"},
                          timeout=10)
        statuses.append(r.status_code)
    n429_login = sum(1 for s in statuses if s == 429)
    first_non429 = sum(1 for s in statuses[:5] if s != 429)
    ip2 = _next_ip()
    gen = []
    limit_hdr = None
    for _ in range(70):
        r = requests.get(f"{APP_URL}/api/plans",
                         headers=_user_headers(CAROL, ip2), timeout=10)
        gen.append(r.status_code)
        if limit_hdr is None:
            limit_hdr = r.headers.get("X-RateLimit-Limit")
    n429_gen = sum(1 for s in gen if s == 429)
    passed = n429_login >= 1 and first_non429 == 5 and n429_gen >= 1
    report("7 rate limiting",
           passed,
           f"login burst x12 one IP -> statuses {statuses} (429s={n429_login}, first-5-non-429={first_non429}); "
           f"GET /api/plans x70 one Free user -> 429s={n429_gen} X-RateLimit-Limit={limit_hdr}")


def main():
    fake, proc = _boot()
    try:
        assert admin_login(), "admin cookie login failed"
        sync = requests.post(f"{APP_URL}/api/admin/razorpay/sync-plans",
                             headers=_admin_headers(), timeout=15)
        print(f"setup: sync-plans -> {sync.status_code} "
              f"{str(sync.json())[:200]}", flush=True)
        alice_sub = attack1_server_pricing()
        attack2_plan_id_validation()
        if alice_sub:
            attack3_checkout_signature(alice_sub)
            attack4_webhook(alice_sub)
        else:
            report("3 checkout signature", False, "no alice subscription from attack 1")
            report("4 webhook verification", False, "no alice subscription from attack 1")
        attack5_admin_auth()
        # Bob gets his own subscription for the cross-user check.
        br = requests.post(f"{APP_URL}/api/billing/subscribe",
                           headers=_user_headers(BOB),
                           json={"plan_id": "creator", "period": "monthly"}, timeout=10)
        bob_sub = br.json().get("razorpay_subscription_id") if br.status_code == 200 else None
        attack6_api_authorization(bob_sub)
        attack7_rate_limiting()
    finally:
        _shutdown(fake, proc)
    failed = [n for n, ok in RESULTS if not ok]
    print(f"\nATTACK PROBE: {len(RESULTS) - len(failed)}/{len(RESULTS)} passed; "
          f"failed: {failed or 'none'}", flush=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
