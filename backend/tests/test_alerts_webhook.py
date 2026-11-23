"""Out-of-band webhook alert tests (Phase 7A workstream 3).

Own uvicorn on :8162 (ADMIN_TOKEN=test123) with every data dir
pointed at a temp dir — nothing here touches the live
backend/data/ files. A tiny fake webhook receiver on :8163 records
every POST it gets (the app's alert target). A minimal fake
Razorpay on :8164 stands in for the gateway's /orders endpoint so
a real order can be created; the payment-failure path is then
triggered with a correctly-signed Razorpay webhook whose amount
deliberately mismatches the order (verified signature, wrong
amount -> activate_order refuses -> 422 + in-app notice + webhook
alert). No real payment is ever made and no real webhook URL or
secret exists anywhere in this file.

Run: python3 tests/test_alerts_webhook.py   (from backend/)
"""
import hashlib
import hmac
import json
import os
import shutil
import stat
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

PORT = 8162
WEBHOOK_PORT = 8163
FAKE_RZP_PORT = 8164
BASE = f"http://127.0.0.1:{PORT}"
WEBHOOK_URL = f"http://127.0.0.1:{WEBHOOK_PORT}/hook"
ADMIN = {"X-Admin-Token": "test123"}

# Test secrets (fake only — never real keys).
RZP_WEBHOOK_SECRET = "whsec_test_razorpay"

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


# --- Fake webhook receiver (the alert target) ------------------------------
RECEIVED: list[dict] = []
RECEIVED_LOCK = threading.Lock()


class WebhookHandler(BaseHTTPRequestHandler):
    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode())
        except Exception:
            body = {"_unparsed": raw.decode(errors="replace")}
        with RECEIVED_LOCK:
            RECEIVED.append({"path": self.path, "headers": dict(self.headers), "body": body})
        self._json(200, {"ok": True})

    def log_message(self, *args):
        pass


def wait_for_event(event, timeout=5.0):
    """Poll the recorded webhook POSTs for one with this event name.
    Returns the payload dict, or None on timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with RECEIVED_LOCK:
            for rec in RECEIVED:
                if isinstance(rec.get("body"), dict) and rec["body"].get("event") == event:
                    return rec["body"]
        time.sleep(0.1)
    return None


def count_events(event):
    with RECEIVED_LOCK:
        return sum(1 for rec in RECEIVED
                   if isinstance(rec.get("body"), dict) and rec["body"].get("event") == event)


# --- Minimal fake Razorpay (only /orders, for order creation) -------------
class FakeRazorpayHandler(BaseHTTPRequestHandler):
    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path.rstrip("/") == "/orders":
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                body = json.loads(raw.decode())
            except Exception:
                body = {}
            receipt = str(body.get("receipt") or "x")
            return self._json(200, {"id": f"rzp_{receipt}",
                                    "amount": body.get("amount", 29900),
                                    "currency": body.get("currency", "INR"),
                                    "status": "created"})
        return self._json(404, {"error": "unknown fake endpoint"})

    def log_message(self, *args):
        pass


def start_server(port, tmp):
    kill_stale_server(port)
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = "test123"
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    for name in ("CREDITS", "SUBSCRIPTIONS", "FLAGS", "VERSIONS", "PAYMENTS",
                 "CONNECTIONS", "YOUTUBE", "TIKTOK", "EMERGENCY", "ALERTS"):
        env[f"SHORTSAGE_{name}_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    env["PAYMENTS_RAZORPAY_BASE_URL"] = f"http://127.0.0.1:{FAKE_RZP_PORT}"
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


def reset_limits():
    code, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    return code == 200


def main():
    tmp = Path(tempfile.mkdtemp(prefix="alerts-webhook-"))
    shutil.copy(BACKEND / "data" / "plans.json", tmp / "plans.json")
    receiver = ThreadingHTTPServer(("127.0.0.1", WEBHOOK_PORT), WebhookHandler)
    threading.Thread(target=receiver.serve_forever, daemon=True).start()
    fake_rzp = ThreadingHTTPServer(("127.0.0.1", FAKE_RZP_PORT), FakeRazorpayHandler)
    threading.Thread(target=fake_rzp.serve_forever, daemon=True).start()
    proc = None
    try:
        proc = start_server(PORT, tmp)

        # ---- phase A: unconfigured state is honest -----------------------
        print("== phase A: unconfigured ==")
        code, body = req("GET", "/api/admin/alerts", headers=ADMIN)
        check("aw-get-unconfigured",
              code == 200 and body.get("configured") is False
              and body.get("enabled") is True and body.get("url_hint") is None,
              f"{code} {body}")
        code, body = req("GET", "/api/admin/alerts")
        check("aw-get-no-token-401", code == 401, f"{code} {body}")
        code, body = req("POST", "/api/admin/alerts/test", headers=ADMIN)
        check("aw-test-unconfigured-409", code == 409, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/alerts", {"webhook_url": "not-a-url"}, headers=ADMIN)
        check("aw-patch-bad-url-422", code == 422, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/alerts", {}, headers=ADMIN)
        check("aw-patch-empty-422", code == 422, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/alerts", {"webhook_url": WEBHOOK_URL}, headers=ADMIN)
        check("aw-patch-save-200",
              code == 200 and body.get("configured") is True and body.get("enabled") is True,
              f"{code} {body}")

        # ---- phase B: the URL is stored 0600 and never returned ---------
        print("== phase B: secret storage ==")
        secret_file = tmp / "alerts_webhook_secret.json"
        mode_ok = secret_file.exists() and (stat.S_IMODE(secret_file.stat().st_mode) == 0o600)
        check("aw-secret-file-0600", mode_ok, f"exists={secret_file.exists()}")
        try:
            stored = json.loads(secret_file.read_text())
            check("aw-secret-file-holds-url", stored.get("webhook_url") == WEBHOOK_URL, f"{stored}")
        except Exception as e:
            check("aw-secret-file-holds-url", False, str(e))
        code, body = req("GET", "/api/admin/alerts", headers=ADMIN)
        dumped = json.dumps(body)
        check("aw-get-never-returns-url",
              WEBHOOK_URL not in dumped and "webhook_url" not in dumped
              and body.get("url_hint") == "127.0.0.1",
              f"{code} {body}")

        # ---- phase C: test ping delivered with the expected payload ------
        print("== phase C: test ping ==")
        code, body = req("POST", "/api/admin/alerts/test", headers=ADMIN)
        check("aw-test-delivered",
              code == 200 and body.get("delivered") is True and body.get("status") == 200,
              f"{code} {body}")
        test_payload = wait_for_event("test")
        check("aw-test-payload-shape",
              test_payload is not None and test_payload.get("app") == "ShortSage"
              and isinstance(test_payload.get("timestamp"), str)
              and isinstance(test_payload.get("summary"), str)
              and "test" in test_payload.get("summary", "").lower(),
              f"{test_payload}")
        if test_payload is not None:
            blob = json.dumps(test_payload)
            check("aw-test-payload-no-secrets",
                  "test123" not in blob and "whsec" not in blob and WEBHOOK_URL not in blob,
                  blob[:300])

        # ---- phase D: payment failure fires an alert ---------------------
        print("== phase D: payment failure ==")
        code, body = req("PATCH", "/api/admin/payments/gateways/razorpay",
                         {"key_id": "rzp_test_id", "key_secret": "rzp_test_secret",
                          "webhook_secret": RZP_WEBHOOK_SECRET}, headers=ADMIN)
        check("aw-set-razorpay-keys", code == 200 and body.get("configured") is True, f"{code} {body}")
        check("aw-reset-limits", reset_limits())
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                         email="aw-pay@shortsage.test")
        order = (body.get("order") or {}) if isinstance(body, dict) else {}
        check("aw-create-order-201",
              code == 201 and order.get("order_id") and order.get("gateway_order_id"),
              f"{code} {body}")
        order_id = order.get("order_id")
        gateway_order_id = order.get("gateway_order_id")
        # Correctly signed Razorpay webhook, but the amount (1) does
        # not match the order -> activate_order refuses -> 422.
        raw = json.dumps({
            "event": "payment.captured",
            "payload": {"payment": {"entity": {
                "id": "pay_aw_test123", "order_id": gateway_order_id,
                "amount": 1, "currency": "INR"}}},
        }).encode()
        sig = hmac.new(RZP_WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
        code, body = req("POST", "/api/payments/webhook/razorpay", raw_body=raw,
                         headers={"X-Razorpay-Signature": sig}, ctype="application/json")
        check("aw-webhook-amount-mismatch-422",
              code == 422 and "does not match" in str(body.get("detail", "")), f"{code} {body}")
        pay_payload = wait_for_event("payment_failed")
        check("aw-payment-failure-fired",
              pay_payload is not None and pay_payload.get("app") == "ShortSage"
              and pay_payload.get("order_id") == order_id
              and pay_payload.get("plan_slug") == "creator"
              and pay_payload.get("gateway") == "razorpay"
              and order_id in str(pay_payload.get("summary", "")),
              f"{pay_payload}")
        if pay_payload is not None:
            blob = json.dumps(pay_payload)
            check("aw-payment-payload-no-secrets",
                  "whsec" not in blob and "rzp_test_secret" not in blob
                  and "card" not in blob.lower() and "aw-pay@shortsage.test" not in blob,
                  blob[:300])

        # ---- phase E: lockdown fires an alert -----------------------------
        print("== phase E: lockdown ==")
        code, body = req("POST", "/api/admin/emergency/lockdown",
                         {"reason": "alert test lockdown"}, headers=ADMIN)
        check("aw-lockdown-200", code == 200 and body.get("lockdown") is True, f"{code} {body}")
        lock_payload = wait_for_event("lockdown_engaged")
        check("aw-lockdown-fired",
              lock_payload is not None and lock_payload.get("app") == "ShortSage"
              and "alert test lockdown" in str(lock_payload.get("summary", ""))
              and lock_payload.get("triggered_by") == "admin",
              f"{lock_payload}")
        code, body = req("POST", "/api/admin/emergency/unlock", headers=ADMIN)
        check("aw-unlock-200", code == 200 and body.get("lockdown") is False, f"{code} {body}")

        # ---- phase F: disabled switch + unconfigured => no fire ----------
        print("== phase F: disabled / unconfigured ==")
        code, body = req("PATCH", "/api/admin/alerts", {"enabled": False}, headers=ADMIN)
        check("aw-disable-200", code == 200 and body.get("enabled") is False, f"{code} {body}")
        code, body = req("POST", "/api/admin/alerts/test", headers=ADMIN)
        check("aw-test-disabled-409", code == 409, f"{code} {body}")
        before = count_events("lockdown_engaged")
        code, body = req("POST", "/api/admin/emergency/lockdown",
                         {"reason": "alert test while disabled"}, headers=ADMIN)
        check("aw-lockdown-while-disabled-200", code == 200 and body.get("lockdown") is True,
              f"{code} {body}")
        time.sleep(1.5)
        check("aw-disabled-no-fire", count_events("lockdown_engaged") == before,
              f"before={before} after={count_events('lockdown_engaged')}")
        code, body = req("POST", "/api/admin/emergency/unlock", headers=ADMIN)
        check("aw-unlock-2-200", code == 200 and body.get("lockdown") is False, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/alerts", {"webhook_url": "", "enabled": True}, headers=ADMIN)
        check("aw-clear-url-200", code == 200 and body.get("configured") is False, f"{code} {body}")
        check("aw-secret-file-gone", not secret_file.exists())
        code, body = req("POST", "/api/admin/alerts/test", headers=ADMIN)
        check("aw-test-cleared-409", code == 409, f"{code} {body}")
        before = count_events("lockdown_engaged")
        code, body = req("POST", "/api/admin/emergency/lockdown",
                         {"reason": "alert test while unconfigured"}, headers=ADMIN)
        check("aw-lockdown-while-unconfigured-200", code == 200 and body.get("lockdown") is True,
              f"{code} {body}")
        time.sleep(1.5)
        check("aw-unconfigured-no-fire", count_events("lockdown_engaged") == before,
              f"before={before} after={count_events('lockdown_engaged')}")
        code, body = req("POST", "/api/admin/emergency/unlock", headers=ADMIN)
        check("aw-unlock-3-200", code == 200 and body.get("lockdown") is False, f"{code} {body}")

        # ---- phase G: unreachable URL never breaks the flow ---------------
        print("== phase G: unreachable receiver ==")
        code, body = req("PATCH", "/api/admin/alerts",
                         {"webhook_url": "http://127.0.0.1:9/hook"}, headers=ADMIN)
        check("aw-unreachable-save-200", code == 200 and body.get("configured") is True, f"{code} {body}")
        code, body = req("POST", "/api/admin/alerts/test", headers=ADMIN)
        check("aw-test-unreachable-honest-fail",
              code == 200 and body.get("delivered") is False and body.get("status") is None
              and isinstance(body.get("detail"), str) and body["detail"],
              f"{code} {body}")
        code, body = req("POST", "/api/admin/emergency/lockdown",
                         {"reason": "alert test unreachable"}, headers=ADMIN)
        check("aw-lockdown-unreachable-still-200",
              code == 200 and body.get("lockdown") is True, f"{code} {body}")
        code, body = req("POST", "/api/admin/emergency/unlock", headers=ADMIN)
        check("aw-unlock-4-200", code == 200 and body.get("lockdown") is False, f"{code} {body}")
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
        receiver.shutdown()
        fake_rzp.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{passed} passed, {failed} failed")
    if failures:
        print("FAILURES:", ", ".join(failures))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
