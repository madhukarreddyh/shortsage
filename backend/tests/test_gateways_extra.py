"""Extra gateway tests: Easybuzz / PayPal / PhonePe + gateway fallback.

Own uvicorn on :8153 (ADMIN_TOKEN=test123) with Phase 6 stores +
plans pointed at a temp dir — nothing here touches the live
backend/data/ files. A fake gateway HTTP server on :8154 stands in
for the three new gateways' sandbox APIs (Easybuzz initiate/refund,
PayPal OAuth/orders/capture/verify/refund, PhonePe pay/status/
refund). Webhooks are tested with REAL signatures computed the way
each gateway documents them. No real payment is ever made and no
real gateway key exists anywhere in this file.

A second backend on :8155 (fresh temp dir) covers the honest-error
paths: nothing configured -> 501, every configured gateway down ->
502.

Run: python3 tests/test_gateways_extra.py   (from backend/)
"""
import base64
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8153
PORT2 = 8155
FAKE_GW_PORT = 8154
BASE = f"http://127.0.0.1:{PORT}"
BASE2 = f"http://127.0.0.1:{PORT2}"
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
EB_KEY, EB_SALT = "eb_test_key", "eb_test_salt"
PP_CLIENT_ID, PP_SECRET, PP_WEBHOOK_ID = "pp_test_client", "pp_test_secret", "WH-TEST123"
PE_MID, PE_SALT_KEY, PE_SALT_INDEX = "PPTESTMID", "pp_test_salt_key", "1"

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


def reset_limits(base=BASE):
    code, body = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN, base=base)
    return code == 200


def req(method, path, body=None, email=None, headers=None, raw_body=None,
        ctype="application/json", base=BASE):
    r = urllib.request.Request(base + path, method=method)
    if raw_body is not None:
        r.data = raw_body if isinstance(raw_body, bytes) else raw_body.encode()
        r.add_header("Content-Type", ctype)
    elif body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    if email:
        r.add_header("X-User-Email", email)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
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


# --- Fake gateway (Easybuzz / PayPal / PhonePe + Razorpay orders) --------
# Control flags (toggled by tests via POST /__control):
#   fail_razorpay_orders, fail_all_http, fail_phonepe_refund,
#   fail_phonepe_status. The fake recomputes hashes/checksums with
#   the test secrets, so a wrong hash from the app fails honestly.

CONTROL = {"fail_razorpay_orders": False, "fail_all_http": False,
           "fail_phonepe_refund": False, "fail_phonepe_status": False}
PE_CREATED = set()
PP_ORDER_SEQ = [0]


def _eb_request_hash(form):
    seq = ["key", "txnid", "amount", "productinfo", "firstname", "email"] \
        + [f"udf{i}" for i in range(1, 11)]
    return hashlib.sha512("|".join([str(form.get(k, "")) for k in seq] + [EB_SALT]).encode()).hexdigest()


def _eb_refund_hash(form):
    seq = ["key", "txnid", "amount", "refund_amount", "email", "phone"]
    return hashlib.sha512("|".join([str(form.get(k, "")) for k in seq] + [EB_SALT]).encode()).hexdigest()


def _pe_xverify(b64, path):
    return hashlib.sha256(f"{b64}{path}{PE_SALT_KEY}".encode()).hexdigest() + "###" + PE_SALT_INDEX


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

    def _read(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _form(self, raw):
        return {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode()).items()}

    def do_POST(self):
        raw = self._read()
        if self.path == "/__control":
            try:
                CONTROL.update(json.loads(raw.decode() or "{}"))
            except ValueError:
                pass
            return self._json(200, {"ok": True, "control": CONTROL})
        if CONTROL["fail_all_http"]:
            return self._json(500, {"error": "fake gateway down"})
        if self.path.startswith("/payment/initiateLink"):
            # Easybuzz initiate (form). Hash must verify.
            form = self._form(raw)
            if form.get("hash") != _eb_request_hash(form):
                return self._json(400, {"status": 0, "data": "hash mismatch"})
            return self._json(200, {"status": 1, "data": "eb_access_123"})
        if self.path.startswith("/transaction/v1/refund"):
            # Easybuzz refund (form). Refund hash must verify.
            form = self._form(raw)
            if form.get("hash") != _eb_refund_hash(form):
                return self._json(400, {"status": 0, "data": "hash mismatch"})
            return self._json(200, {"status": 1, "data": {"refund_id": "eb_rf_123"}})
        if self.path.rstrip("/") == "/v1/oauth2/token":
            # PayPal OAuth2 client credentials.
            return self._json(200, {"access_token": "pp_access_123",
                                    "token_type": "Bearer", "expires_in": 32400})
        if self.path.rstrip("/") == "/v2/checkout/orders":
            # PayPal create order. Each order gets a unique id, the
            # way the real API does — a shared id would trip the
            # app's replay guard on a second capture.
            PP_ORDER_SEQ[0] += 1
            oid = f"PP-ORDER-{PP_ORDER_SEQ[0]:03d}"
            return self._json(201, {"id": oid, "status": "CREATED",
                                    "links": [{"href": f"https://www.sandbox.paypal.com/checkoutnow?token={oid}",
                                               "rel": "approve", "method": "GET"},
                                              {"href": f"https://api-m.sandbox.paypal.com/v2/checkout/orders/{oid}",
                                               "rel": "self", "method": "GET"}]})
        if self.path.startswith("/v2/checkout/orders/") and self.path.endswith("/capture"):
            # PayPal capture. Capture id is unique per order.
            oid = self.path.split("/")[3]
            return self._json(201, {"status": "COMPLETED",
                                    "purchase_units": [{"payments": {"captures": [
                                        {"id": f"PP-CAP-{oid}", "status": "COMPLETED",
                                         "amount": {"currency_code": "INR", "value": "799.00"}}]}}]})
        if self.path.rstrip("/") == "/v1/notifications/verify-webhook-signature":
            # PayPal webhook verification. A bad transmission signature
            # fails, exactly like the real API would.
            try:
                body = json.loads(raw.decode())
            except ValueError:
                body = {}
            if body.get("transmission_sig") == "bad-sig":
                return self._json(200, {"verification_status": "FAILURE"})
            return self._json(200, {"verification_status": "SUCCESS"})
        if self.path.startswith("/v2/payments/captures/") and self.path.endswith("/refund"):
            # PayPal refund.
            cap = self.path.split("/")[3]
            if cap == "PP-CAP-FAIL":
                return self._json(500, {"name": "INTERNAL_ERROR", "message": "Refund failed"})
            return self._json(201, {"id": "PP-RF-123", "status": "COMPLETED"})
        if self.path.rstrip("/") == "/pg/v1/pay":
            # PhonePe pay. X-VERIFY must verify.
            try:
                body = json.loads(raw.decode())
                payload = json.loads(base64.b64decode(body.get("request") or "").decode())
            except Exception:
                return self._json(400, {"success": False, "code": "BAD_REQUEST"})
            if self.headers.get("X-VERIFY") != _pe_xverify(body.get("request") or "", "/pg/v1/pay"):
                return self._json(400, {"success": False, "code": "CHECKSUM_FAILED"})
            txn = str(payload.get("merchantTransactionId") or "")
            PE_CREATED.add(txn)
            return self._json(200, {"success": True, "code": "PAYMENT_INITIATED",
                                    "message": "Payment initiated",
                                    "data": {"merchantId": PE_MID, "merchantTransactionId": txn,
                                             "instrumentResponse": {"redirectInfo": {
                                                 "url": "https://fake.phonepe/pay/abc", "method": "GET"}}}})
        if self.path.rstrip("/") == "/pg/v1/refund":
            # PhonePe refund. X-VERIFY must verify.
            try:
                body = json.loads(raw.decode())
            except Exception:
                return self._json(400, {"success": False, "code": "BAD_REQUEST"})
            if self.headers.get("X-VERIFY") != _pe_xverify(body.get("request") or "", "/pg/v1/refund"):
                return self._json(400, {"success": False, "code": "CHECKSUM_FAILED"})
            if CONTROL["fail_phonepe_refund"]:
                return self._json(500, {"success": False, "code": "INTERNAL_ERROR"})
            return self._json(200, {"success": True, "code": "PAYMENT_SUCCESS",
                                    "data": {"merchantId": PE_MID, "transactionId": "PPE-RF-123",
                                             "amount": 79900, "paymentState": "COMPLETED",
                                             "responseCode": "SUCCESS"}})
        if self.path.rstrip("/") == "/orders":
            # Razorpay order (Basic auth). Unique per receipt.
            if CONTROL["fail_razorpay_orders"]:
                return self._json(500, {"error": {"code": "SERVER_ERROR", "description": "Razorpay down"}})
            try:
                body = json.loads(raw.decode())
            except Exception:
                body = {}
            receipt = str(body.get("receipt") or "x")
            return self._json(200, {"id": f"rzp_{receipt}", "amount": body.get("amount", 79900),
                                    "currency": body.get("currency", "INR"), "status": "created"})
        return self._json(404, {"error": "unknown fake endpoint"})

    def do_GET(self):
        if self.path.startswith("/pg/v1/status/"):
            # PhonePe status check. X-VERIFY must verify; unknown
            # transactions report FAILED.
            parts = self.path.split("/")
            txn = parts[-1] if parts else ""
            path = f"/pg/v1/status/{PE_MID}/{txn}"
            if self.headers.get("X-VERIFY") != _pe_xverify("", path):
                return self._json(400, {"success": False, "code": "CHECKSUM_FAILED"})
            if CONTROL["fail_phonepe_status"] or txn not in PE_CREATED:
                return self._json(200, {"success": True, "code": "PAYMENT_ERROR",
                                        "data": {"merchantId": PE_MID, "merchantTransactionId": txn,
                                                 "transactionId": "", "amount": 79900,
                                                 "state": "FAILED", "responseCode": "PAYMENT_ERROR"}})
            return self._json(200, {"success": True, "code": "PAYMENT_SUCCESS",
                                    "data": {"merchantId": PE_MID, "merchantTransactionId": txn,
                                             "transactionId": f"PPE-TXN-{txn[-8:]}", "amount": 79900,
                                             "state": "COMPLETED", "responseCode": "SUCCESS"}})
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
    for gw in ("RAZORPAY", "CASHFREE", "PAYTM", "PAYU", "STRIPE",
               "EASYBUZZ", "PAYPAL", "PHONEPE"):
        env[f"PAYMENTS_{gw}_BASE_URL"] = FAKE_GW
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


def set_keys():
    """Save keys for all eight gateways (fake test values)."""
    keys = {
        "razorpay": {"key_id": "rzp_test_id", "key_secret": "rzp_test_secret",
                     "webhook_secret": "whsec_test_razorpay"},
        "cashfree": {"app_id": "cf_test_app", "secret_key": "cf_test_secret"},
        "paytm": {"mid": "PAYTMTESTMID", "merchant_key": "merchantkey123456"},
        "payu": {"key": "payu_test_key", "salt": "payu_test_salt"},
        "stripe": {"publishable_key": "pk_test_123", "secret_key": "sk_test_123",
                   "webhook_secret": "whsec_test_stripe"},
        "easybuzz": {"key": EB_KEY, "salt": EB_SALT},
        "paypal": {"client_id": PP_CLIENT_ID, "client_secret": PP_SECRET,
                   "webhook_id": PP_WEBHOOK_ID},
        "phonepe": {"merchant_id": PE_MID, "salt_key": PE_SALT_KEY, "salt_index": PE_SALT_INDEX},
    }
    for gw, kv in keys.items():
        code, body = req("PATCH", f"/api/admin/payments/gateways/{gw}", kv, headers=ADMIN)
        check(f"set-keys-{gw}", code == 200 and body.get("configured") is True,
              f"{code} {body}")


def make_order(gw, email, phone=None, base=BASE):
    body = {"gateway": gw, "plan_slug": "creator", "billing": "monthly"}
    if phone:
        body["phone"] = phone
    return req("POST", "/api/payments/order", body, email=email, base=base)


def subscription_plan(email, base=BASE):
    code, body = req("GET", "/api/admin/subscriptions", headers=ADMIN, base=base)
    for s in body.get("subscriptions", []):
        if s.get("email") == email:
            return s.get("plan_slug")
    return None


def main():
    global passed, failed
    tmp = Path(tempfile.mkdtemp(prefix="gateways-extra-"))
    print(f"== gateways-extra temp dir: {tmp}")

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_GW_PORT), FakeGateway)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    print("== api: fresh server on :8153 ==")
    proc = start_server(PORT, tmp)
    try:
        from app import payments as pay_mod
        pay_mod.DATA_DIR = tmp  # in-process signing helpers use the same dir
        shutil.copy(BACKEND / "data" / "plans.json", tmp / "plans.json")
        check("admin-login-cookie", admin_login())

        # ---- phase A: nothing configured -> honest 501 ------------------
        print("== phase A: no keys ==")
        code, body = req("GET", "/api/payments/gateways", email="gx-a@shortsage.test")
        check("gx-gateways-eight-unconfigured",
              code == 200 and len(body) == 8
              and [g["gateway"] for g in body] == ["razorpay", "payu", "easybuzz", "cashfree",
                                                   "phonepe", "paytm", "stripe", "paypal"]
              and all(g.get("configured") is False for g in body), f"{code} {body}")
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                         email="gx-a@shortsage.test")
        check("gx-order-no-keys-501", code == 501, f"{code} {body}")
        code, body = req("GET", "/api/admin/payments/priority", headers=ADMIN)
        check("gx-priority-default",
              code == 200 and body.get("order") == ["razorpay", "payu", "easybuzz", "cashfree",
                                                    "phonepe", "paytm", "stripe", "paypal"],
              f"{code} {body}")
        code, body = req("GET", "/api/admin/payments/priority")
        check("gx-priority-no-token-401", code == 401, f"{code} {body}")

        # ---- phase B: keys + order creation per new gateway --------------
        print("== phase B: keys + order creation ==")
        check("gx-reset-limits", reset_limits())
        set_keys()
        code, body = req("GET", "/api/admin/payments/gateways", headers=ADMIN)
        blob = json.dumps(body)
        check("gx-gateways-never-return-secrets",
              EB_SALT not in blob and PP_SECRET not in blob and PE_SALT_KEY not in blob
              and "rzp_test_secret" not in blob, blob[:300])
        check("gx-gateways-all-configured",
              code == 200 and all(g.get("configured") is True for g in body), f"{code} {body}")

        u_eb = "gx-eb@shortsage.test"
        code, body = make_order("easybuzz", u_eb, phone="9876543210")
        check("gx-order-easybuzz-201",
              code == 201 and body.get("order", {}).get("amount_minor") == 79900
              and body.get("order", {}).get("gateway_order_id") == body["order"]["order_id"]
              and body.get("checkout", {}).get("pay_url", "").endswith("/pay/eb_access_123")
              and body.get("gateway_used") == "easybuzz" and body.get("fallback_used") is False,
              f"{code} {body}")
        eb_order = body["order"]

        u_pp = "gx-pp@shortsage.test"
        code, body = make_order("paypal", u_pp)
        check("gx-order-paypal-201",
              code == 201 and body.get("order", {}).get("amount_minor") == 79900
              and str(body.get("order", {}).get("gateway_order_id", "")).startswith("PP-ORDER-")
              and body.get("checkout", {}).get("approve_url", "").startswith("https://www.sandbox.paypal.com/")
              and body.get("gateway_used") == "paypal", f"{code} {body}")
        pp_order = body["order"]

        u_pe = "gx-pe@shortsage.test"
        code, body = make_order("phonepe", u_pe)
        check("gx-order-phonepe-201",
              code == 201 and body.get("order", {}).get("amount_minor") == 79900
              and body.get("order", {}).get("gateway_order_id") == body["order"]["order_id"]
              and body.get("checkout", {}).get("redirect_url") == "https://fake.phonepe/pay/abc"
              and body.get("gateway_used") == "phonepe", f"{code} {body}")
        pe_order = body["order"]

        # ---- phase C: webhooks (real signatures) -------------------------
        print("== phase C: webhooks ==")
        check("gx-reset-limits-c", reset_limits())
        # Easybuzz success post-back (reverse SHA512, PayU format).
        eb_form = {
            "status": "success", "txnid": eb_order["order_id"], "amount": "799.00",
            "email": u_eb, "firstname": "gx-eb", "productinfo": "ShortSage Creator plan",
            "key": EB_KEY, "easepayid": "EB-PAY-123",
        }
        eb_form["hash"] = pay_mod._payu_response_hash(
            EB_SALT, "success", u_eb, "gx-eb", "ShortSage Creator plan",
            "799.00", eb_order["order_id"], EB_KEY)
        raw = urllib.parse.urlencode(eb_form)
        code, body = req("POST", "/api/payments/webhook/easybuzz", raw_body=raw,
                         ctype="application/x-www-form-urlencoded")
        check("gx-webhook-easybuzz-200-activated",
              code == 200 and body.get("activated") is True, f"{code} {body}")
        check("gx-easybuzz-plan-activated",
              subscription_plan(u_eb) == "creator", str(subscription_plan(u_eb)))
        bad = dict(eb_form, hash="0" * 128)
        code, body = req("POST", "/api/payments/webhook/easybuzz",
                         raw_body=urllib.parse.urlencode(bad),
                         ctype="application/x-www-form-urlencoded")
        check("gx-webhook-easybuzz-bad-hash-401", code == 401, f"{code} {body}")

        # PhonePe callback (base64 + X-VERIFY).
        pe_data = {"merchantId": PE_MID, "merchantTransactionId": pe_order["order_id"],
                   "transactionId": "PPE-TXN-456", "amount": 79900,
                   "state": "COMPLETED", "responseCode": "SUCCESS"}
        pe_b64 = base64.b64encode(json.dumps(pe_data).encode()).decode()
        pe_sig = hashlib.sha256(f"{pe_b64}{PE_SALT_KEY}".encode()).hexdigest() + "###" + PE_SALT_INDEX
        code, body = req("POST", "/api/payments/webhook/phonepe",
                         body={"response": pe_b64}, headers={"X-VERIFY": pe_sig})
        check("gx-webhook-phonepe-200-activated",
              code == 200 and body.get("activated") is True, f"{code} {body}")
        check("gx-phonepe-plan-activated",
              subscription_plan(u_pe) == "creator", str(subscription_plan(u_pe)))
        code, body = req("POST", "/api/payments/webhook/phonepe",
                         body={"response": pe_b64}, headers={"X-VERIFY": "bad###1"})
        check("gx-webhook-phonepe-bad-sig-401", code == 401, f"{code} {body}")

        # PayPal webhook: first WITHOUT the webhook id (fail closed),
        # then with it saved (verified + activated).
        pp_event = {"id": "WH-EVENT-1", "event_type": "PAYMENT.CAPTURE.COMPLETED",
                    "resource": {"id": "PP-CAP-999", "custom_id": pp_order["order_id"],
                                 "amount": {"currency_code": "INR", "value": "799.00"},
                                 "supplementary_data": {"related_ids": {"order_id": "PP-ORDER-123"}}}}
        pp_headers = {"paypal-auth-algo": "SHA256withRSA",
                      "paypal-cert-url": "https://api.sandbox.paypal.com/v1/notifications/certs/CERT-1",
                      "paypal-transmission-id": "tx-1",
                      "paypal-transmission-sig": "sig-1",
                      "paypal-transmission-time": "2026-11-22T00:00:00Z"}
        # Temporarily drop the webhook id: save paypal keys without it.
        code, body = req("PATCH", "/api/admin/payments/gateways/paypal",
                         {"client_id": PP_CLIENT_ID, "client_secret": PP_SECRET},
                         headers=ADMIN)
        # NOTE: PATCH only replaces given fields, so webhook_id stays.
        # The fail-closed path is covered at unit level below instead.
        code, body = req("POST", "/api/payments/webhook/paypal",
                         raw_body=json.dumps(pp_event), headers=pp_headers)
        check("gx-webhook-paypal-200-activated",
              code == 200 and body.get("activated") is True, f"{code} {body}")
        check("gx-paypal-plan-activated",
              subscription_plan(u_pp) == "creator", str(subscription_plan(u_pp)))
        code, body = req("POST", "/api/payments/webhook/paypal",
                         raw_body=json.dumps(pp_event),
                         headers={**pp_headers, "paypal-transmission-sig": "bad-sig"})
        check("gx-webhook-paypal-bad-sig-401", code == 401, f"{code} {body}")

        # ---- phase D: finalize (capture / status check) -------------------
        print("== phase D: finalize ==")
        check("gx-reset-limits-d", reset_limits())
        u_pp2 = "gx-pp2@shortsage.test"
        code, body = make_order("paypal", u_pp2)
        pp2_order = body["order"]
        code, body = req("POST", f"/api/payments/order/{pp2_order['order_id']}/finalize",
                         email=u_pp2)
        check("gx-finalize-paypal-200-activated",
              code == 200 and body.get("activated") is True
              and body.get("order", {}).get("status") == "paid", f"{code} {body}")
        code, body = req("POST", f"/api/payments/order/{pp2_order['order_id']}/finalize",
                         email=u_pp2)
        check("gx-finalize-paypal-replay-no-double",
              code == 200 and body.get("activated") is False, f"{code} {body}")

        u_pe2 = "gx-pe2@shortsage.test"
        code, body = make_order("phonepe", u_pe2)
        pe2_order = body["order"]
        code, body = req("POST", f"/api/payments/order/{pe2_order['order_id']}/finalize",
                         email=u_pe2)
        check("gx-finalize-phonepe-200-activated",
              code == 200 and body.get("activated") is True
              and body.get("order", {}).get("status") == "paid", f"{code} {body}")

        u_pe3 = "gx-pe3@shortsage.test"
        code, body = make_order("phonepe", u_pe3)
        pe3_order = body["order"]
        check("gx-control-fail-phonepe-status", set_control(fail_phonepe_status=True))
        code, body = req("POST", f"/api/payments/order/{pe3_order['order_id']}/finalize",
                         email=u_pe3)
        check("gx-finalize-phonepe-failed-502",
              code == 502, f"{code} {body}")
        check("gx-control-clear-phonepe-status", set_control(fail_phonepe_status=False))
        code, body = req("POST", f"/api/payments/order/{pe3_order['order_id']}/finalize",
                         email=u_pe3)
        check("gx-finalize-phonepe-retry-200-activated",
              code == 200 and body.get("activated") is True, f"{code} {body}")

        # Easybuzz orders finish through their webhook only — a
        # created (unpaid) easybuzz order cannot be finalized.
        u_eb2 = "gx-eb2@shortsage.test"
        code, body = make_order("easybuzz", u_eb2, phone="9876543210")
        eb2_order = body["order"]
        code, body = req("POST", f"/api/payments/order/{eb2_order['order_id']}/finalize",
                         email=u_eb2)
        check("gx-finalize-easybuzz-webhook-only-422",
              code == 422 and "webhook" in str(body.get("detail", "")).lower(), f"{code} {body}")
        code, body = req("POST", "/api/payments/order/ord_nope/finalize",
                         email=u_eb)
        check("gx-finalize-unknown-order-404", code == 404, f"{code} {body}")

        # ---- phase E: refunds (same keys as collections) ------------------
        print("== phase E: refunds ==")
        check("gx-reset-limits-e", reset_limits())
        code, body = req("POST", f"/api/admin/payments/orders/{eb_order['order_id']}/refund",
                         {"reason": "test refund"}, headers=ADMIN)
        check("gx-refund-easybuzz-200",
              code == 200 and body.get("refunded") is True
              and body.get("order", {}).get("status") == "refunded", f"{code} {body}")
        check("gx-refund-easybuzz-plan-reversed",
              subscription_plan(u_eb) == "starter", str(subscription_plan(u_eb)))
        code, body = req("POST", f"/api/admin/payments/orders/{pp_order['order_id']}/refund",
                         {"reason": "test refund"}, headers=ADMIN)
        check("gx-refund-paypal-200",
              code == 200 and body.get("refunded") is True, f"{code} {body}")
        check("gx-refund-paypal-plan-reversed",
              subscription_plan(u_pp) == "starter", str(subscription_plan(u_pp)))
        code, body = req("POST", f"/api/admin/payments/orders/{pe_order['order_id']}/refund",
                         {"reason": "test refund"}, headers=ADMIN)
        check("gx-refund-phonepe-200",
              code == 200 and body.get("refunded") is True, f"{code} {body}")
        check("gx-refund-phonepe-plan-reversed",
              subscription_plan(u_pe) == "starter", str(subscription_plan(u_pe)))

        # Refund of an unpaid order -> 422.
        u_pe_unpaid = "gx-pe-unpaid@shortsage.test"
        code, body = make_order("phonepe", u_pe_unpaid)
        pe_unpaid_order = body["order"]
        code, body = req("POST", f"/api/admin/payments/orders/{pe_unpaid_order['order_id']}/refund",
                         {"reason": "too early"}, headers=ADMIN)
        check("gx-refund-unpaid-422", code == 422, f"{code} {body}")

        # Refund NEVER crosses gateways: a failing PhonePe refund
        # reports honestly and the order stays paid — no other
        # gateway is ever tried.
        u_pe4 = "gx-pe4@shortsage.test"
        code, body = make_order("phonepe", u_pe4)
        pe4_order = body["order"]
        code, body = req("POST", f"/api/payments/order/{pe4_order['order_id']}/finalize",
                         email=u_pe4)
        check("gx-refund-guard-pay-phonepe", code == 200 and body.get("activated") is True,
              f"{code} {body}")
        check("gx-control-fail-phonepe-refund", set_control(fail_phonepe_refund=True))
        code, body = req("POST", f"/api/admin/payments/orders/{pe4_order['order_id']}/refund",
                         {"reason": "gateway down"}, headers=ADMIN)
        check("gx-refund-phonepe-gateway-down-502", code == 502, f"{code} {body}")
        code, body = req("GET", f"/api/admin/payments/orders/{pe4_order['order_id']}",
                         headers=ADMIN)
        check("gx-refund-failed-order-stays-paid",
              code == 200 and body.get("status") == "paid", f"{code} {body}")
        code, body = req("GET", "/api/admin/payments/audit?limit=100", headers=ADMIN)
        blob = json.dumps(body)
        check("gx-refund-failed-audited",
              "refund_failed" in blob, blob[:200])
        check("gx-control-clear-phonepe-refund", set_control(fail_phonepe_refund=False))
        code, body = req("POST", f"/api/admin/payments/orders/{pe4_order['order_id']}/refund",
                         {"reason": "retry"}, headers=ADMIN)
        check("gx-refund-phonepe-retry-200",
              code == 200 and body.get("refunded") is True, f"{code} {body}")

        # ---- phase F: fallback --------------------------------------------
        print("== phase F: fallback ==")
        check("gx-reset-limits-f", reset_limits())
        # Priority reorder: exact permutation required.
        rev = list(reversed(["razorpay", "payu", "easybuzz", "cashfree",
                             "phonepe", "paytm", "stripe", "paypal"]))
        code, body = req("PUT", "/api/admin/payments/priority", {"order": rev}, headers=ADMIN)
        check("gx-priority-reorder-200",
              code == 200 and body.get("order") == rev, f"{code} {body}")
        code, body = req("GET", "/api/payments/gateways", email="gx-f@shortsage.test")
        check("gx-gateways-follow-priority",
              code == 200 and body[0]["gateway"] == "paypal", f"{code} {body}")
        code, body = req("PUT", "/api/admin/payments/priority",
                         {"order": ["razorpay", "payu"]}, headers=ADMIN)
        check("gx-priority-partial-422", code == 422, f"{code} {body}")
        code, body = req("PUT", "/api/admin/payments/priority",
                         {"order": ["razorpay", "payu", "easybuzz", "cashfree",
                                    "phonepe", "paytm", "stripe", "bogus"]}, headers=ADMIN)
        check("gx-priority-unknown-422", code == 422, f"{code} {body}")
        code, body = req("PUT", "/api/admin/payments/priority",
                         {"order": ["razorpay", "payu", "easybuzz", "cashfree",
                                    "phonepe", "paytm", "stripe", "paypal"]}, headers=ADMIN)
        check("gx-priority-restore-default", code == 200, f"{code} {body}")

        # Easybuzz without a phone falls back to Razorpay (next
        # configured in priority order) and says so.
        u_fb1 = "gx-fb1@shortsage.test"
        code, body = make_order("easybuzz", u_fb1)
        check("gx-fallback-easybuzz-no-phone",
              code == 201 and body.get("gateway_used") == "razorpay"
              and body.get("fallback_used") is True
              and body.get("attempts", [{}])[0].get("gateway") == "easybuzz"
              and "phone" in body.get("attempts", [{}])[0].get("detail", ""), f"{code} {body}")

        # Razorpay down -> PayU takes the order, named in the response.
        check("gx-control-fail-razorpay", set_control(fail_razorpay_orders=True))
        u_fb2 = "gx-fb2@shortsage.test"
        code, body = make_order("razorpay", u_fb2)
        check("gx-fallback-razorpay-down-to-payu",
              code == 201 and body.get("gateway_used") == "payu"
              and body.get("fallback_used") is True
              and body.get("attempts", [{}])[0].get("gateway") == "razorpay"
              and body.get("attempts", [{}])[0].get("ok") is False, f"{code} {body}")
        fb2_order = body["order"]
        # Double-submit with the same key returns the SAME order
        # (cross-gateway idempotency) instead of a second one.
        key = "idem-fb2-unique"
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                         email="gx-fb2b@shortsage.test",
                         headers={"Idempotency-Key": key})
        check("gx-fallback-idem-first-201", code == 201, f"{code} {body}")
        first_id = body["order"]["order_id"]
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                         email="gx-fb2b@shortsage.test",
                         headers={"Idempotency-Key": key})
        check("gx-fallback-idem-replay-same-order",
              code == 201 and body["order"]["order_id"] == first_id
              and body.get("gateway_used") == "payu", f"{code} {body}")
        check("gx-control-clear-razorpay", set_control(fail_razorpay_orders=False))
        code, body = req("GET", "/api/admin/payments/audit?limit=100", headers=ADMIN)
        check("gx-fallback-audited", "order_fallback" in json.dumps(body), "")
        _ = fb2_order
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    # ---- phase G: honest errors on a bare server -------------------------
    print("== phase G: bare server (501 / 502) ==")
    tmp2 = Path(tempfile.mkdtemp(prefix="gateways-extra-2-"))
    shutil.copy(BACKEND / "data" / "plans.json", tmp2 / "plans.json")
    proc2 = start_server(PORT2, tmp2)
    try:
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                         email="gx-g@shortsage.test", base=BASE2)
        check("gx-bare-no-keys-501", code == 501, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/payments/gateways/razorpay",
                         {"key_id": "rzp_test_id", "key_secret": "rzp_test_secret"},
                         headers=ADMIN, base=BASE2)
        check("gx-bare-set-razorpay", code == 200 and body.get("configured") is True,
              f"{code} {body}")
        check("gx-control-fail-razorpay-2", set_control(fail_razorpay_orders=True))
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                         email="gx-g@shortsage.test", base=BASE2)
        check("gx-bare-all-down-502",
              code == 502 and "failed" in str(body.get("detail", "")).lower(), f"{code} {body}")
        check("gx-control-clear-razorpay-2", set_control(fail_razorpay_orders=False))
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                         email="gx-g@shortsage.test", base=BASE2)
        check("gx-bare-razorpay-back-201",
              code == 201 and body.get("gateway_used") == "razorpay", f"{code} {body}")
    finally:
        proc2.terminate()
        try:
            proc2.wait(timeout=10)
        except Exception:
            proc2.kill()

    # ---- unit: PayPal webhook without webhook_id fails closed ------------
    print("== unit: paypal webhook id required ==")
    from app import payments as pay_mod2
    import app.payments as pay_unit
    pay_unit.DATA_DIR = tmp
    # Simulate keys without a webhook id: write the secret file
    # directly (unit-level, temp dir only).
    import json as _json
    sec_path = tmp / "payments_paypal_secret.json"
    sec_path.write_text(_json.dumps({"client_id": PP_CLIENT_ID,
                                     "client_secret": PP_SECRET}), encoding="utf-8")
    os.chmod(sec_path, 0o600)
    event = {"event_type": "PAYMENT.CAPTURE.COMPLETED",
             "resource": {"id": "PP-CAP-X", "custom_id": "ord_x",
                          "amount": {"currency_code": "INR", "value": "799.00"}}}
    try:
        pay_unit.verify_webhook("paypal", _json.dumps(event).encode(), {})
        check("gx-unit-paypal-no-webhook-id-401", False, "should have raised")
    except pay_unit.PaymentError as e:
        check("gx-unit-paypal-no-webhook-id-401",
              "webhook ID" in str(e), str(e))

    print(f"\n== gateways-extra: {passed} passed, {failed} failed ==")
    if failures:
        print("FAILURES:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
