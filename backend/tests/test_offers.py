"""Launch-offer tests for ShortSage (stdlib only — run with the
backend venv).

Starts a fresh uvicorn on port 8178 with ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR overrides pointed at a throwaway temp dir, plus
SHORTSAGE_PLANS_FILE pointed at a temp copy of the live plans.json —
so the live backend/data/ is never touched (hash guard: the live
plans.json is byte-identical before and after, and no live
offers.json is created by this suite). A fake Razorpay sandbox on
:8153 stands in for the gateway's order API.

Covers the launch offer ("Buy one year, get the first month free",
kind first_yearly_month_free, seeded active):
  - public GET /api/offers lists it while active, hides it when
    disabled or expired; admin GET/PATCH/POST work (duplicate id
    422, unknown id 404);
  - active offer applies: a FIRST yearly purchase costs the yearly
    total minus one monthly amount (Creator INR 686900 / USD 10800),
    with the offer recorded on the order (base = yearly total, one
    month free);
  - monthly billing gets no offer; an inactive or expired offer
    does not apply; a SECOND yearly purchase (after the first year
    was paid and activated) pays the standard yearly price.

Run:  source scripts/dev_env.sh
      backend/.venv/bin/python backend/tests/test_offers.py
"""
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # backend/

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=True)

PORTS = (8178, 18178, 28178, 38178)
BASE = ["http://127.0.0.1:8178"]
ADMIN_TOKEN = "test123"
# Admin auth is cookie-only (D1): populated by admin_login() once the
# server is up — the session cookie is sent as a Cookie header, never
# as X-Admin-Token (that header path is gone).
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
    """Log in as the test admin; carry the session cookie in ADMIN.
    The token is never in the login body — it arrives only as
    Set-Cookie. Returns True on 200."""
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE[0] + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            cookie = next((v for k, v in resp.headers.items() if k.lower() == "set-cookie"), "")
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False
FAKE_GW_PORT = 8153
FAKE_GW = f"http://127.0.0.1:{FAKE_GW_PORT}"
WHSEC = "whsec_test_razorpay"

_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_CONTACT_DATA_DIR",
    "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_OFFERS_DATA_DIR",
    "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_RATE_LIMITS_DATA_DIR",
    "SHORTSAGE_RATIOS_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
    "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_UPLOADS_DIR",
]

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def req(method: str, path: str, body=None, headers: dict | None = None, raw_body=None):
    data = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None)
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    r = urllib.request.Request(BASE[0] + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "<missing>"


def user_hdr(email: str) -> dict:
    return {"X-User-Email": email}


def make_order(email: str, plan_slug: str, billing: str, gateway: str = "razorpay"):
    status, text = req("POST", "/api/payments/order",
                       {"gateway": gateway, "plan_slug": plan_slug, "billing": billing},
                       headers=user_hdr(email))
    return status, body_json(text)


class FakeGateway(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        # Razorpay order creation (/orders) and Stripe PaymentIntents
        # (/payment_intents): each returns the ids the server needs.
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if self.path.rstrip("/") == "/payment_intents":
            payload = json.dumps({"id": "pi_test123", "client_secret": "pi_test123_secret",
                                  "amount": 10800, "currency": "usd",
                                  "status": "requires_payment_method"}).encode()
        else:
            payload = json.dumps({"id": "order_fake_rzp"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main() -> int:
    live_plans = ROOT / "data" / "plans.json"
    live_offers = ROOT / "data" / "offers.json"
    live_plans_before = sha256(live_plans)
    live_offers_before = sha256(live_offers)

    tmpdir = Path(tempfile.mkdtemp(prefix="offers_"))
    shutil.copyfile(live_plans, tmpdir / "plans.json")

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_GW_PORT), FakeGateway)
    import threading
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1")
    # Scrub live Razorpay keys: the dev .env now holds LIVE keys and
    # get_gateway_keys() is env-first, so this test server would verify
    # webhooks against the live secret instead of the test secret stored
    # via the admin panel. Tests must see "no keys in env".
    for _v in ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET"):
        # Set (do NOT pop): main.py load_dotenv() refills popped vars from
        # backend/.env (LIVE keys). Empty env blocks load_dotenv (it never
        # overrides existing vars), so get_gateway_keys() falls back to the
        # test secret file in the tmp data dir (or None when unconfigured).
        env[_v] = ""

    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    for var in _DATA_DIR_VARS:
        env[var] = str(tmpdir)
    env["SHORTSAGE_PLANS_FILE"] = str(tmpdir / "plans.json")
    env["PAYMENTS_RAZORPAY_BASE_URL"] = FAKE_GW
    env["PAYMENTS_STRIPE_BASE_URL"] = FAKE_GW

    proc = None
    server_log = tmpdir / "uvicorn.log"
    log_f = open(server_log, "w", encoding="utf-8")
    try:
        for port in PORTS:
            BASE[0] = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                 "--port", str(port)],
                cwd=str(ROOT), env=env, stdout=log_f, stderr=subprocess.STDOUT,
            )
            deadline = time.time() + 60
            up = False
            while time.time() < deadline:
                try:
                    status, _ = req("GET", "/api/health")
                    if status == 200:
                        up = True
                        break
                except Exception:
                    pass
                time.sleep(0.5)
            if up:
                break
            proc.kill()
            proc = None
        if proc is None:
            print("FAIL: server did not come up")
            return 1
        if not admin_login():
            print("FAIL: admin cookie login failed")
            return 1
        print(f"== api up on {BASE[0]} (log: {server_log}) ==")

        # ---- gateway keys (fake Razorpay + Stripe) + rate-limit reset -----
        status, text = req("PATCH", "/api/admin/payments/gateways/razorpay",
                           {"key_id": "rzp_test_id", "key_secret": "rzp_test_secret",
                            "webhook_secret": WHSEC}, headers=ADMIN)
        check("setup-razorpay-keys", status == 200 and body_json(text).get("configured") is True,
              f"{status} {text}")
        status, text = req("PATCH", "/api/admin/payments/gateways/stripe",
                           {"publishable_key": "pk_test_123", "secret_key": "sk_test_123",
                            "webhook_secret": "whsec_test_stripe"}, headers=ADMIN)
        check("setup-stripe-keys", status == 200 and body_json(text).get("configured") is True,
              f"{status} {text}")
        req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)

        # ---- 1. public + admin offer lists --------------------------------
        status, text = req("GET", "/api/offers")
        offers = body_json(text) if status == 200 else []
        launch = next((o for o in offers if o.get("id") == "launch-first-month-free"), None)
        check("api-offers-public-lists-launch",
              status == 200 and launch is not None
              and launch.get("kind") == "first_yearly_month_free",
              f"{status} {text}")
        status, text = req("GET", "/api/admin/offers", headers=ADMIN)
        admin_offers = body_json(text) if status == 200 else []
        admin_launch = next((o for o in admin_offers if o.get("id") == "launch-first-month-free"), None)
        check("api-offers-admin-list",
              status == 200 and admin_launch is not None and admin_launch.get("enabled") is True,
              f"{status} {text}")
        status, text = req("GET", "/api/admin/offers")
        check("api-offers-admin-401-without-admin", status == 401, f"{status} {text}")

        # ---- 2. active offer: first yearly purchase is yearly total
        #        minus one monthly amount -------------------------------
        u_a = "offer-first-a@shortsage.test"
        status, body = make_order(u_a, "creator", "yearly")
        order_a = body.get("order", {})
        offer_a = order_a.get("offer") or {}
        check("offer-first-yearly-inr",
              status == 201 and order_a.get("amount_minor") == 686900
              and order_a.get("amount_major") == 6869.0
              and order_a.get("currency") == "INR"
              and offer_a.get("months_free") == 1
              and offer_a.get("base_amount_minor") == 766800
              and offer_a.get("discount_minor") == 79900,
              f"{status} {body}")
        # USD: a US user pays the $120 yearly total minus one $12
        # month = $108.00 (base $120.00) — via
        # Stripe, the USD gateway (Razorpay is INR-only).
        u_b = "offer-first-b@shortsage.test"
        status, text = req("POST", f"/api/admin/users/{u_b}/country",
                           {"country": "US"}, headers=ADMIN)
        check("setup-us-country", status == 200, f"{status} {text}")
        status, body = make_order(u_b, "creator", "yearly", gateway="stripe")
        order_b = body.get("order", {})
        offer_b = order_b.get("offer") or {}
        check("offer-first-yearly-usd",
              status == 201 and order_b.get("amount_minor") == 10800
              and order_b.get("amount_major") == 108.0
              and order_b.get("currency") == "USD"
              and offer_b.get("months_free") == 1
              and offer_b.get("base_amount_minor") == 12000
              and offer_b.get("discount_minor") == 1200,
              f"{status} {body}")

        # ---- 3. monthly billing gets no offer ------------------------------
        u_c = "offer-monthly@shortsage.test"
        status, body = make_order(u_c, "creator", "monthly")
        order_c = body.get("order", {})
        check("offer-monthly-no-discount",
              status == 201 and order_c.get("amount_minor") == 79900
              and order_c.get("offer") is None,
              f"{status} {body}")

        # ---- 4. inactive offer does not apply ------------------------------
        status, text = req("PATCH", "/api/admin/offers/launch-first-month-free",
                           {"enabled": False}, headers=ADMIN)
        check("setup-offer-disable", status == 200 and body_json(text).get("enabled") is False,
              f"{status} {text}")
        status, text = req("GET", "/api/offers")
        check("api-offers-hidden-when-disabled",
              status == 200 and body_json(text) == [], f"{status} {text}")
        u_d = "offer-disabled@shortsage.test"
        status, body = make_order(u_d, "creator", "yearly")
        order_d = body.get("order", {})
        check("offer-inactive-no-discount",
              status == 201 and order_d.get("amount_minor") == 766800
              and order_d.get("offer") is None,
              f"{status} {body}")
        status, text = req("PATCH", "/api/admin/offers/launch-first-month-free",
                           {"enabled": True}, headers=ADMIN)
        check("setup-offer-reenable", status == 200 and body_json(text).get("enabled") is True,
              f"{status} {text}")

        # ---- 5. expired offer does not apply -------------------------------
        status, text = req("PATCH", "/api/admin/offers/launch-first-month-free",
                           {"ends_at": "2020-01-01T00:00:00Z"}, headers=ADMIN)
        check("setup-offer-expire", status == 200, f"{status} {text}")
        status, text = req("GET", "/api/offers")
        check("api-offers-hidden-when-expired",
              status == 200 and body_json(text) == [], f"{status} {text}")
        u_e = "offer-expired@shortsage.test"
        status, body = make_order(u_e, "creator", "yearly")
        order_e = body.get("order", {})
        check("offer-expired-no-discount",
              status == 201 and order_e.get("amount_minor") == 766800
              and order_e.get("offer") is None,
              f"{status} {body}")
        status, text = req("PATCH", "/api/admin/offers/launch-first-month-free",
                           {"ends_at": None}, headers=ADMIN)
        check("setup-offer-clear-end",
              status == 200 and body_json(text).get("ends_at") is None,
              f"{status} {text}")

        # ---- 6. second yearly purchase pays the standard yearly price ----
        # Pay user A's first yearly order through the real Razorpay
        # webhook (HMAC signature, discounted amount 686900) — that
        # activates the yearly subscription, so the next yearly order
        # is a renewal, not a first purchase.
        gw_order_id = order_a.get("gateway_order_id")
        payload = {"event": "payment.captured",
                   "payload": {"payment": {"entity": {"id": "pay_OFFER1",
                                                      "order_id": gw_order_id,
                                                      "amount": 686900, "currency": "INR"}}}}
        raw = json.dumps(payload).encode()
        sig = hmac.new(WHSEC.encode(), raw, hashlib.sha256).hexdigest()
        status, text = req("POST", "/api/payments/webhook/razorpay", raw_body=raw,
                           headers={"X-Razorpay-Signature": sig})
        wbody = body_json(text)
        check("offer-webhook-activates-discounted-order",
              status == 200 and wbody.get("activated") is True and wbody.get("status") == "paid",
              f"{status} {text}")
        status, text = req("GET", "/api/billing/subscription", headers=user_hdr(u_a))
        sub = body_json(text)
        check("offer-subscription-yearly-after-payment",
              status == 200 and sub.get("plan_slug") == "creator" and sub.get("billing") == "yearly",
              f"{status} {text}")
        status, body = make_order(u_a, "creator", "yearly")
        order_a2 = body.get("order", {})
        check("offer-second-yearly-no-discount",
              status == 201 and order_a2.get("amount_minor") == 766800
              and order_a2.get("offer") is None,
              f"{status} {body}")

        # ---- 7. admin create / unknown id -----------------------------------
        status, text = req("POST", "/api/admin/offers",
                           {"id": "launch-first-month-free", "name": "dup",
                            "kind": "first_yearly_month_free"}, headers=ADMIN)
        check("offer-admin-create-duplicate-422", status == 422, f"{status} {text}")
        status, text = req("PATCH", "/api/admin/offers/no-such-offer",
                           {"enabled": False}, headers=ADMIN)
        check("offer-admin-unknown-404", status == 404, f"{status} {text}")
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        try:
            fake.shutdown()
        except Exception:
            pass
        log_f.close()

    # ---- live-data hash guard ----------------------------------------------
    check("live-plans-untouched", sha256(live_plans) == live_plans_before,
          "live plans.json changed during the suite")
    check("live-offers-untouched", sha256(live_offers) == live_offers_before,
          "live offers.json changed during the suite")

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed.")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("ALL GREEN")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
