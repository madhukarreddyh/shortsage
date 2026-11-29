"""Gateway real balances (Part 5 of the admin-panel bundle).

Own uvicorn on :8175 (ADMIN_TOKEN=test123) with Phase 6 stores +
plans pointed at a temp dir — nothing here touches the live
backend/data/ files. A fake gateway HTTP server on :8176 stands in
for the two gateways that actually expose a merchant balance API:
Stripe GET /v1/balance and PayPal GET /v1/reporting/balances
(OAuth2 token first). The other six gateways have NO balance API
on the payment-gateway product (verified against each gateway's own
docs, 2026-11-23), so they must answer "not_supported" and never
show a number. No real gateway key exists anywhere in this file and
no real gateway is ever called.

Live-data guard: the sha256 of every live payments_*_secret.json
file (and of live notifications.json) is taken before the suite and
checked again after it — the suite must not modify any live file.

Run: python3 tests/test_gateway_balances.py   (from backend/)
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8175
FAKE_GW_PORT = 8176
BASE = f"http://127.0.0.1:{PORT}"
FAKE_GW = f"http://127.0.0.1:{FAKE_GW_PORT}"
ADMIN_TOKEN = "test123"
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
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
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

# Test secrets (fake only — never real keys).
STRIPE_SECRET = "sk_test_fake_balance"
PP_CLIENT_ID, PP_SECRET = "pp_test_client", "pp_test_secret"

NOT_SUPPORTED_NOTE = "this gateway does not provide a balance API — check its dashboard"

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"  FAIL {name} :: {detail[:400]}")


def req(method, path, body=None, headers=None, base=BASE):
    r = urllib.request.Request(base + path, method=method)
    if body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"raw": e.read().decode(errors="replace")[:300]}
    except Exception as e:
        return 0, {"error": str(e)}


def kill_stale_server(port):
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return
    for line in out.splitlines():
        if f":{port}" not in line or "pid=" not in line:
            continue
        try:
            pid = int(line.split("pid=")[1].split(",")[0])
            os.kill(pid, 15)
        except Exception:
            pass
    time.sleep(1)


# --- Fake gateway (Stripe balance + PayPal reporting balances) ----------
CONTROL = {"fail_stripe_balance": False, "fail_paypal_balances": False}


class FakeGateway(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, code, payload):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path.rstrip("/") == "/__control":
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                CONTROL.update(json.loads(raw.decode() or "{}"))
            except ValueError:
                pass
            return self._json(200, {"ok": True, "control": CONTROL})
        if self.path.rstrip("/") == "/v1/oauth2/token":
            # PayPal OAuth2 client credentials.
            return self._json(200, {"access_token": "pp_access_123",
                                    "token_type": "Bearer", "expires_in": 32400})
        return self._json(404, {"error": "unknown fake endpoint"})

    def do_GET(self):
        if self.path.rstrip("/") in ("/v1/balance", "/balance"):
            # Stripe balance. The base-URL override points the app at
            # this fake's root, so the request arrives as /balance;
            # the real Stripe host is api.stripe.com/v1, so /v1/balance
            # is accepted too. The fake checks the Basic auth the way
            # the real API would: a wrong secret is refused.
            auth = self.headers.get("Authorization") or ""
            if CONTROL["fail_stripe_balance"]:
                return self._json(401, {"error": {"message": "Invalid API Key provided: sk_test_***",
                                                  "type": "invalid_request_error"}})
            if not auth.startswith("Basic "):
                return self._json(401, {"error": {"message": "No API key provided.",
                                                  "type": "invalid_request_error"}})
            return self._json(200, {
                "object": "balance",
                "available": [{"amount": 666670, "currency": "usd",
                               "source_types": {"card": 666670}}],
                "pending": [{"amount": 61414, "currency": "usd",
                             "source_types": {"card": 61414}}],
                "livemode": False})
        if self.path.rstrip("/") == "/v1/reporting/balances":
            # PayPal reporting balances. A token without the
            # reporting/balances/read scope is refused, like the real
            # API.
            if CONTROL["fail_paypal_balances"]:
                return self._json(403, {"name": "NOT_AUTHORIZED",
                                        "message": "Authorization failed due to insufficient permissions."})
            if self.headers.get("Authorization") != "Bearer pp_access_123":
                return self._json(401, {"name": "NOT_AUTHORIZED",
                                        "message": "Authorization failed due to invalid credentials."})
            return self._json(200, {
                "balances": [{"currency": "USD",
                              "total_balance": {"currency_code": "USD", "value": "200.00"},
                              "available_balance": {"currency_code": "USD", "value": "123.45"},
                              "withheld_balance": {"currency_code": "USD", "value": "76.55"}}],
                "last_refresh_time": "2026-11-23T00:00:00Z"})
        return self._json(404, {"error": "unknown fake endpoint"})


def set_control(**flags):
    code, body = req("POST", "/__control", body=flags, base=FAKE_GW)
    return code == 200


def start_server(port, tmp):
    kill_stale_server(port)
    env = dict(os.environ)
    # Scrub live Razorpay keys: the dev .env now holds LIVE keys and
    # get_gateway_keys() is env-first, so this test server would see
    # Razorpay as configured instead of unconfigured. Tests must see
    # "no keys in env".
    for _v in ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET"):
        # Set (do NOT pop): main.py load_dotenv() refills popped vars from
        # backend/.env (LIVE keys). Empty env blocks load_dotenv (it never
        # overrides existing vars), so get_gateway_keys() falls back to the
        # test secret file in the tmp data dir (or None when unconfigured).
        env[_v] = ""
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SHORTSAGE_ADMIN_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    env["SHORTSAGE_CREDITS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_FLAGS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_VERSIONS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_PAYMENTS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_CONNECTIONS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_YOUTUBE_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_TIKTOK_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    # Only the two gateways with a real balance API are pointed at
    # the fake; the other six are never called for a balance.
    env["PAYMENTS_STRIPE_BASE_URL"] = FAKE_GW
    env["PAYMENTS_PAYPAL_BASE_URL"] = FAKE_GW
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        try:
            code, _ = req("GET", "/api/health", base=f"http://127.0.0.1:{port}")
            if code == 200:
                return proc
        except Exception:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"server on :{port} did not come up")


def live_hashes():
    """sha256 of every live gateway-key file + notifications.json."""
    out = {}
    for p in sorted((BACKEND / "data").glob("payments_*_secret.json")):
        out[p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
    notif = BACKEND / "data" / "notifications.json"
    if notif.exists():
        out["notifications.json"] = hashlib.sha256(notif.read_bytes()).hexdigest()
    return out


def get_balances(headers=ADMIN):
    code, body = req("GET", "/api/admin/payments/balances", headers=headers)
    return code, body


def row(body, gateway):
    for r in body.get("balances", []):
        if r.get("gateway") == gateway:
            return r
    return {}


def main():
    global passed, failed
    before = live_hashes()
    print(f"== gateway-balances live guard: {len(before)} live file(s) hashed before ==")

    tmp = Path(tempfile.mkdtemp(prefix="gateway-balances-"))
    print(f"== gateway-balances temp dir: {tmp}")

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_GW_PORT), FakeGateway)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    proc = start_server(PORT, tmp)
    try:
        shutil.copy(BACKEND / "data" / "plans.json", tmp / "plans.json")
        check("admin-login-cookie", admin_login())

        # ---- (f) unauthenticated -> 401 ---------------------------------
        print("== (f) unauthenticated ==")
        code, body = get_balances(headers={})
        check("gb-unauth-401", code == 401, f"{code} {body}")
        code, body = get_balances(headers={"X-Admin-Token": "wrong-token"})
        check("gb-wrong-token-401", code == 401, f"{code} {body}")

        # ---- (c) nothing configured -> all not_configured ---------------
        print("== (c) nothing configured ==")
        code, body = get_balances()
        check("gb-bare-200", code == 200, f"{code} {body}")
        check("gb-bare-eight-rows",
              isinstance(body.get("balances"), list) and len(body["balances"]) == 8,
              f"{code} {body}")
        check("gb-bare-all-not-configured",
              all(r.get("status") == "not_configured" for r in body.get("balances", [])),
              json.dumps(body)[:400])
        check("gb-bare-no-balances",
              all(r.get("balance") is None and r.get("currency") is None
                  for r in body.get("balances", [])),
              json.dumps(body)[:400])

        # ---- set keys: stripe + paypal (real balance APIs), razorpay +
        # ---- cashfree (no balance API); the rest stay unconfigured.
        print("== set keys ==")
        keys = {
            "stripe": {"publishable_key": "pk_test_123", "secret_key": STRIPE_SECRET,
                       "webhook_secret": "whsec_test_stripe"},
            "paypal": {"client_id": PP_CLIENT_ID, "client_secret": PP_SECRET},
            "razorpay": {"key_id": "rzp_test_id", "key_secret": "rzp_test_secret"},
            "cashfree": {"app_id": "cf_test_app", "secret_key": "cf_test_secret"},
        }
        for gw, kv in keys.items():
            code, body = req("PATCH", f"/api/admin/payments/gateways/{gw}", kv, headers=ADMIN)
            check(f"gb-set-keys-{gw}", code == 200 and body.get("configured") is True,
                  f"{code} {body}")

        # ---- (a) mocked Stripe + PayPal balances parse exactly ----------
        print("== (a) real balance APIs ==")
        code, body = get_balances()
        check("gb-ok-200", code == 200, f"{code} {body}")
        st = row(body, "stripe")
        check("gb-stripe-ok",
              st.get("status") == "ok" and st.get("balance") == 6666.70
              and st.get("currency") == "USD", json.dumps(st))
        pp = row(body, "paypal")
        check("gb-paypal-ok",
              pp.get("status") == "ok" and pp.get("balance") == 123.45
              and pp.get("currency") == "USD", json.dumps(pp))

        # ---- (b) no balance API -> not_supported, exact note, no number --
        print("== (b) no balance API ==")
        for gw in ("razorpay", "cashfree"):
            r = row(body, gw)
            check(f"gb-{gw}-not-supported",
                  r.get("status") == "not_supported"
                  and r.get("note") == NOT_SUPPORTED_NOTE
                  and r.get("balance") is None and r.get("currency") is None,
                  json.dumps(r))

        # ---- (c) still unconfigured gateways -----------------------------
        print("== (c) unconfigured gateways ==")
        for gw in ("paytm", "payu", "easybuzz", "phonepe"):
            r = row(body, gw)
            check(f"gb-{gw}-not-configured",
                  r.get("status") == "not_configured"
                  and r.get("balance") is None and r.get("currency") is None,
                  json.dumps(r))

        # ---- (e) no fabricated balance anywhere for non-ok states -------
        print("== (e) no fabricated balances ==")
        check("gb-no-fabricated",
              all((r.get("status") == "ok") or
                  (r.get("balance") is None and r.get("currency") is None)
                  for r in body.get("balances", [])),
              json.dumps(body)[:400])
        check("gb-no-zero-balances",
              all(r.get("balance") != 0 for r in body.get("balances", [])),
              json.dumps(body)[:400])

        # ---- (d) mocked gateway failure -> error + gateway message ------
        print("== (d) gateway failures ==")
        check("gb-control-fail-stripe", set_control(fail_stripe_balance=True))
        code, body = get_balances()
        st = row(body, "stripe")
        check("gb-stripe-error",
              st.get("status") == "error" and st.get("balance") is None
              and st.get("currency") is None
              and "Invalid API Key" in str(st.get("note") or ""), json.dumps(st))
        pp = row(body, "paypal")
        check("gb-paypal-still-ok-while-stripe-down",
              pp.get("status") == "ok" and pp.get("balance") == 123.45, json.dumps(pp))
        check("gb-control-clear-stripe", set_control(fail_stripe_balance=False))
        check("gb-control-fail-paypal", set_control(fail_paypal_balances=True))
        code, body = get_balances()
        pp = row(body, "paypal")
        check("gb-paypal-error",
              pp.get("status") == "error" and pp.get("balance") is None
              and pp.get("currency") is None
              and "insufficient permissions" in str(pp.get("note") or ""), json.dumps(pp))
        st = row(body, "stripe")
        check("gb-stripe-back-ok",
              st.get("status") == "ok" and st.get("balance") == 6666.70, json.dumps(st))
        check("gb-control-clear-paypal", set_control(fail_paypal_balances=False))
        code, body = get_balances()
        check("gb-both-ok-after-clear",
              row(body, "stripe").get("status") == "ok"
              and row(body, "paypal").get("status") == "ok", json.dumps(body)[:400])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        fake.shutdown()

    # ---- live-data guard --------------------------------------------------
    print("== live-data guard ==")
    after = live_hashes()
    check("gb-live-files-unchanged", before == after,
          f"before={before} after={after}")

    print(f"\n== gateway-balances: {passed} passed, {failed} failed ==")
    if failures:
        print("FAILURES:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
