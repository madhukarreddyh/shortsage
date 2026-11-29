"""Phase 6 tests: server-only credits, plan enforcement, payments
(Razorpay / Cashfree / Paytm / PayU / Stripe, sandbox), admin flags,
versions + rollback.

Own uvicorn on :8151 (ADMIN_TOKEN=test123, Supabase blanked, all
Phase 6 stores + plans pointed at a temp dir — nothing here touches
the live backend/data/ Phase 6 files). A fake gateway HTTP server on
:8152 stands in for the four HTTP gateways' sandbox APIs (Razorpay,
Cashfree, Paytm, Stripe); PayU needs no HTTP call (server-signed
form). Webhooks are tested with REAL signatures computed the way
each gateway documents them. No real payment is ever made and no
real gateway key exists anywhere in this file.

Run: python3 tests/test_phase6.py   (from backend/)
"""
import concurrent.futures
import hashlib
import hmac
import json
import mimetypes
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

PORT = 8151
FAKE_GW_PORT = 8152
BASE = f"http://127.0.0.1:{PORT}"
FAKE_GW = f"http://127.0.0.1:{FAKE_GW_PORT}"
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


# Admin endpoints allow 30/min per IP. The suite makes ~40 admin
# calls, so it resets the in-memory rate-limit buckets before each
# admin-heavy block via the app's own reset hook. NO X-Forwarded-For
# header is ever sent. Upload limits are per USER, so the
# reset never hides a real limit breach.
def reset_limits():
    code, body = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    return code == 200


def req(method, path, body=None, email=None, headers=None, raw_body=None, ctype="application/json"):
    r = urllib.request.Request(BASE + path, method=method)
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


def req_file(path, fields, filename, filepath, email):
    boundary = "----phase6test1234"
    content = Path(filepath).read_bytes()
    ctype = mimetypes.guess_type(filepath)[0] or "video/mp4"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{filename}\"\r\nContent-Type: {ctype}\r\n\r\n"
    ).encode() + content
    for k, v in fields.items():
        body += f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}".encode()
    body += f"\r\n--{boundary}--\r\n".encode()
    r = urllib.request.Request(BASE + path, data=body, method="POST")
    r.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    r.add_header("X-User-Email", email)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def wait_job(job_id, email, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/jobs/{job_id}/progress", email=email)
        if not isinstance(body, dict):
            return {}
        job = body.get("job") or body
        if job.get("status") in ("done", "failed"):
            return job
        time.sleep(2)
    return {}


def wait_analyze_done(an, pid, email, timeout=420):
    """Wait for an analyze POST's job, retrying ONCE on exactly
    "Transcription timed out" — the app's own retryable honest
    failure (decode exceeded its 120 s budget under a loaded box;
    the failed job's weekly reserve was released, so a retry is
    clean). Any other failure, or a job still running at the
    deadline, is returned as-is and still fails the caller."""
    job = wait_job((an.get("job") or {}).get("id", ""), email, timeout=timeout)
    if job.get("status") == "failed" and "Transcription timed out" in (job.get("error") or ""):
        code, an2 = req("POST", f"/api/projects/{pid}/analyze", email=email)
        job = wait_job((an2.get("job") or {}).get("id", ""), email, timeout=timeout)
    return job


def wait_project_ready(pid, email, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/projects/{pid}", email=email)
        if isinstance(body, dict) and body.get("status") == "ready":
            return True
        time.sleep(2)
    return False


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


# --- Fake gateway sandbox -------------------------------------------------
# One server answers for all four HTTP gateways; the gateway is told
# apart by path + headers, exactly like the real sandbox APIs.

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
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if self.path.startswith("/theia/api/v1/initiateTransaction"):
            # Paytm initiateTransaction
            return self._json(200, {"body": {"txnToken": "tok_PT123",
                                             "resultInfo": {"resultStatus": "S", "resultCode": "0000"}}})
        if self.path.startswith("/theia/api/v1/refund"):
            # Paytm refund (checksum-signed body; the fake trusts it)
            return self._json(200, {"body": {"resultInfo": {"resultStatus": "S", "resultCode": "0000"},
                                             "txnId": "txn_PT123"}})
        if self.path.startswith("/merchant/postservice.php"):
            # PayU refund (cancel_refund_transaction)
            return self._json(200, {"status": 1, "msg": "Refund successful",
                                    "request_id": "payu_rf_123", "bank_ref_num": "BR123"})
        if self.path.startswith("/payments/") and self.path.endswith("/refund"):
            # Razorpay refund. payment id "pay_FAIL" makes the gateway
            # refuse, so the refund-failure path is testable.
            payment_id = self.path.split("/")[2]
            if payment_id == "pay_FAIL":
                return self._json(500, {"error": {"code": "BAD_REQUEST_ERROR", "description": "Refund failed"}})
            return self._json(200, {"id": "rfnd_RZP123", "payment_id": payment_id, "status": "processed"})
        if self.path.rstrip("/") == "/refunds":
            # Stripe refund
            try:
                form = urllib.parse.parse_qs(raw.decode())
            except Exception:
                form = {}
            pid = (form.get("payment_intent") or [""])[0]
            if pid == "pay_FAIL":
                return self._json(500, {"error": {"message": "Refund failed"}})
            return self._json(200, {"id": "re_ST123", "payment_intent": pid, "status": "succeeded"})
        if self.path.startswith("/orders/") and self.path.endswith("/refunds"):
            # Cashfree refund
            return self._json(200, {"cf_refund_id": "cf_rf_123", "refund_id": "rfnd_cf",
                                    "refund_status": "SUCCESS"})
        if self.path.rstrip("/") == "/payment_intents":
            # Stripe PaymentIntent (form-encoded)
            return self._json(200, {"id": "pi_ST123", "client_secret": "pi_ST123_secret_abc",
                                    "amount": 79900, "currency": "inr", "status": "requires_payment_method"})
        if self.path.rstrip("/") == "/orders":
            if self.headers.get("x-client-id"):
                # Cashfree order
                return self._json(200, {"payment_session_id": "sess_CF123",
                                        "order_id": "ord_cf", "order_status": "ACTIVE"})
            # Razorpay order (Basic auth). The gateway order id is
            # unique per our order (the receipt) so two orders never
            # collide on the same gateway id.
            try:
                body = json.loads(raw.decode())
            except Exception:
                body = {}
            receipt = str(body.get("receipt") or "x")
            return self._json(200, {"id": f"rzp_{receipt}", "amount": body.get("amount", 79900),
                                    "currency": body.get("currency", "INR"), "status": "created"})
        return self._json(404, {"error": "unknown fake endpoint"})


def main():
    global passed, failed
    tmp = Path(tempfile.mkdtemp(prefix="phase6-"))
    print(f"== phase6 temp dir: {tmp}")

    # ---- in-process unit tests: credits ledger math -----------------------
    print("== unit: credits ledger ==")
    # WEEKLY-ONLY (2026-11-23): the monthly credits system is disabled
    # by default — check_available() always passes, so reserve() never
    # blocks a double-spend and every hold piles up (ledger2's balance
    # showed minutes_held 25.0, clips_held 12). The ledger was already
    # isolated (credits_mod.DATA_DIR = tmp below); the failures were
    # the flag, not dirty data. These unit tests cover the LEGACY
    # monthly ledger math, still a supported configuration
    # (SHORTSAGE_WEEKLY_ONLY_LIMITS=0 restores it — see credits.py),
    # so run them with the flag off, and restore it before the API
    # server starts so the API section still tests weekly-only.
    os.environ["SHORTSAGE_WEEKLY_ONLY_LIMITS"] = "0"
    from app import credits as credits_mod
    from app import plans as plans_mod
    from app import subscriptions as subs_mod

    credits_mod.DATA_DIR = tmp
    credits_mod.STORE_PATH = tmp / "credits.json"
    credits_mod.AUDIT_PATH = tmp / "credits_audit.log"
    subs_mod.DATA_DIR = tmp
    subs_mod.STORE_PATH = tmp / "subscriptions.json"
    subs_mod.AUDIT_PATH = tmp / "credits_audit.log"
    plans_mod.PLANS_PATH = tmp / "plans.json"
    shutil.copy(BACKEND / "data" / "plans.json", plans_mod.PLANS_PATH)

    u2 = "ledger2@shortsage.test"
    bal = credits_mod.get_balance(u2)
    check("unit-starter-balance", bal["minutes_remaining"] == 30.0 and bal["clips_remaining"] == 10
          and bal["plan_slug"] == "starter", str(bal))
    # Double-spend: two holds that together exceed the balance.
    r1 = credits_mod.reserve(u2, 20.0, 5, reason="render", ref="p1")
    check("unit-reserve-1-ok", r1["minutes"] == 20.0 and r1["clips"] == 5, str(r1))
    try:
        credits_mod.reserve(u2, 20.0, 6, reason="render", ref="p1")
        check("unit-double-spend-blocked", False, "second reserve should have raised")
    except ValueError as e:
        check("unit-double-spend-blocked", "minutes" in str(e) or "clips" in str(e), str(e))
    try:
        credits_mod.reserve(u2, 5.0, 6, reason="render", ref="p1")
        check("unit-double-spend-clips-blocked", False, "second reserve should have raised")
    except ValueError:
        check("unit-double-spend-clips-blocked", True)
    # Commit only the actual cost; the rest is released.
    out = credits_mod.commit(r1["id"], 10.0, 3)
    check("unit-commit-actuals", out["minutes_used"] == 10.0 and out["clips_used"] == 3
          and out["minutes_remaining"] == 20.0 and out["clips_remaining"] == 7, str(out))
    # Commit clamps to the reservation — a worker can never deduct
    # more than was held (a render that ran slightly long is charged
    # the held amount, never more).
    r2 = credits_mod.reserve(u2, 5.0, 2, reason="render", ref="p2")
    out = credits_mod.commit(r2["id"], 10.0, 5)
    check("unit-commit-clamps-to-reservation", out["minutes_used"] == 15.0 and out["clips_used"] == 5
          and out["minutes_remaining"] == 15.0 and out["clips_remaining"] == 5, str(out))
    # Release frees a hold without deducting.
    r3 = credits_mod.reserve(u2, 5.0, 1, reason="render", ref="p3")
    check("unit-release-true", credits_mod.release(r3["id"]) is True)
    bal = credits_mod.get_balance(u2)
    check("unit-release-restores", bal["minutes_remaining"] == 15.0 and bal["clips_remaining"] == 5, str(bal))
    # Commit of an unknown (already released) reservation raises.
    try:
        credits_mod.commit(r3["id"], 1.0, 1)
        check("unit-commit-unknown-raises", False, "should have raised")
    except ValueError:
        check("unit-commit-unknown-raises", True)
    # Monthly reset: usage from a past month does not carry over.
    store = credits_mod._load()
    store["users"][u2]["period"] = "2000-01"
    store["users"][u2]["minutes_used"] = 25.0
    store["users"][u2]["clips_used"] = 9
    credits_mod._save(store)
    bal = credits_mod.get_balance(u2)
    check("unit-monthly-reset", bal["minutes_used"] == 0.0 and bal["clips_used"] == 0
          and bal["minutes_remaining"] == 30.0, str(bal))
    # Expired reservations are swept on access (reservations live in
    # memory with an expires_at; the ledger file holds users only).
    r4 = credits_mod.reserve(u2, 5.0, 1, reason="render", ref="p4")
    credits_mod.RESERVATIONS[r4["id"]]["expires_at"] = time.time() - 1
    bal = credits_mod.get_balance(u2)
    check("unit-expired-reservation-swept", bal["minutes_remaining"] == 30.0, str(bal))
    # deduct_direct fallback (restart lost the hold).
    out = credits_mod.deduct_direct(u2, 2.0, 1, reason="test")
    check("unit-deduct-direct", out["minutes_used"] == 2.0 and out["clips_used"] == 1, str(out))
    # deduct_direct clamps so the balance never goes below zero
    # (a separate user, so the main sequence below is untouched).
    u2b = "ledger2b@shortsage.test"
    out = credits_mod.deduct_direct(u2b, 100.0, 100, reason="test")
    check("unit-no-negative-balance", out["minutes_remaining"] == 0.0 and out["clips_remaining"] == 0
          and out["minutes_used"] == 30.0 and out["clips_used"] == 10, str(out))
    # Grant / adjust clamps.
    out = credits_mod.grant(u2, 10.0, 2, reason="test top-up", admin_email="admin")
    check("unit-grant", out["minutes_remaining"] == 38.0 and out["clips_remaining"] == 11, str(out))
    out = credits_mod.adjust_grant(u2, -50.0, -50, reason="test", admin_email="admin")
    check("unit-adjust-clamps-at-zero", out["minutes_remaining"] == 28.0 and out["clips_remaining"] == 9, str(out))
    try:
        credits_mod.grant(u2, -1.0, 0, reason="test", admin_email="admin")
        check("unit-grant-negative-refused", False, "negative grant should have raised")
    except ValueError:
        check("unit-grant-negative-refused", True)

    # ---- fake gateway server ----------------------------------------------
    # Weekly-only back on for everything below: the API server must
    # see the production default (flag on), not the legacy flag the
    # unit tests above ran under.
    os.environ.pop("SHORTSAGE_WEEKLY_ONLY_LIMITS", None)
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_GW_PORT), FakeGateway)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    # ---- fresh API server on :8151 ----------------------------------------
    print("== api: fresh server on :8151 ==")
    kill_stale_server(PORT)
    env = dict(os.environ)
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
    env["ADMIN_TOKEN"] = "test123"
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    env["SHORTSAGE_CREDITS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_USAGE_LIMITS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_TOPUPS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_WEEKLY_ONLY_LIMITS"] = "1"
    env["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_FLAGS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_VERSIONS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_PAYMENTS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_OFFERS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_CONNECTIONS_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_YOUTUBE_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_TIKTOK_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["PAYMENTS_RAZORPAY_BASE_URL"] = FAKE_GW
    env["PAYMENTS_CASHFREE_BASE_URL"] = FAKE_GW
    env["PAYMENTS_PAYTM_BASE_URL"] = FAKE_GW
    env["PAYMENTS_STRIPE_BASE_URL"] = FAKE_GW
    # PayU order creation is a server-signed form (no HTTP), but its
    # REFUND calls the gateway API — it must hit the fake too, or the
    # refund tries the real test.payu.in and times out on read.
    env["PAYMENTS_PAYU_BASE_URL"] = FAKE_GW
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            code, _ = req("GET", "/api/health")
            if code == 200:
                break
            time.sleep(1)
        check("api-health-200", code == 200, f"code={code}")
        check("admin-login-cookie", admin_login())

        code, body = req("GET", "/api/version")
        check("api-version-phase6", code == 200 and body.get("version") == "0.6.0-phase6"
              and body.get("phase") == 6, f"{code} {body}")
        code, body = req("GET", "/api/auth/turnstile/site-key")
        check("api-turnstile-inactive-in-tests", code == 200 and body.get("site_key") is None,
              f"{code} {body} (real Turnstile keys would break the signup-flag check below)")

        # ---- auth + identity ----------------------------------------------
        u1 = "phase6a@shortsage.test"
        code, body = req("GET", "/api/billing/credits")
        check("api-credits-no-id-401", code == 401, f"{code} {body}")
        code, body = req("GET", "/api/billing/credits", email=u1)
        check("api-credits-starter", code == 200 and body.get("minutes_remaining") == 30.0
              and body.get("clips_remaining") == 10 and body.get("plan_slug") == "starter",
              f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email=u1)
        check("api-subscription-starter", code == 200 and body.get("plan_slug") == "starter"
              and body.get("billing") == "monthly", f"{code} {body}")
        code, body = req("GET", "/api/admin/credits")
        check("api-admin-credits-no-token-401", code == 401, f"{code} {body}")
        code, body = req("GET", "/api/admin/credits", headers=ADMIN)
        check("api-admin-credits-list", code == 200 and isinstance(body.get("balances"), list),
              f"{code} {body}")

        # ---- server-owned plan: the client's plan_slug is ignored ---------
        code, body = req("POST", "/api/clips/validate",
                         {"plan_slug": "enterprise", "requested_clips": 10}, email=u1)
        check("api-validate-tampered-plan-ignored", code == 422
              and "3" in str(body.get("detail")), f"{code} {body}")
        code, body = req("POST", "/api/clips/validate",
                         {"plan_slug": "starter", "requested_clips": 3}, email=u1)
        check("api-validate-starter-3-ok", code == 200, f"{code} {body}")
        code, body = req("POST", "/api/clips/validate",
                         {"plan_slug": "bogus-plan", "requested_clips": 1}, email=u1)
        check("api-validate-unknown-plan-422", code == 422, f"{code} {body}")

        # ---- admin credits grant / adjust ----------------------------------
        # WEEKLY-ONLY (2026-11-23): the monthly grant/adjust endpoints
        # are disabled by design — both are 422s pointing at the
        # replacement (grant Extra minutes via grant-minutes / the
        # Top-ups admin page). The legacy monthly ledger math is
        # covered by the in-process unit tests above (flag off); the
        # API now locks in the disabled behaviour instead.
        code, body = req("POST", "/api/admin/credits/grant",
                         {"email": u1, "minutes": 10, "clips": 2, "reason": "test"}, headers=ADMIN)
        check("api-grant-weekly-disabled", code == 422
              and "weekly-only" in str(body.get("detail", "")), f"{code} {body}")
        code, body = req("POST", "/api/admin/credits/grant",
                         {"email": u1, "minutes": -1, "clips": 0}, headers=ADMIN)
        check("api-grant-negative-422", code == 422, f"{code} {body}")
        code, body = req("POST", "/api/admin/credits/adjust",
                         {"email": u1, "minutes_delta": -5, "clips_delta": -1}, headers=ADMIN)
        check("api-adjust-weekly-disabled", code == 422
              and "weekly-only" in str(body.get("detail", "")), f"{code} {body}")
        code, body = req("GET", f"/api/admin/credits/{u1}", headers=ADMIN)
        check("api-admin-credits-one", code == 200
              and body.get("balance", {}).get("email") == u1
              and isinstance(body.get("ledger"), list), f"{code} {body}")

        # ---- weekly enforcement: an exhausted weekly limit blocks work ----
        # WEEKLY-ONLY (2026-11-23): the monthly ledger no longer gates
        # anything, so draining it by writing usage into credits.json
        # cannot block an upload. The gate is the WEEKLY limit: a fresh
        # user with a 0.25-minute weekly override spends it exactly on
        # one 15 s analyze, and the next analyze is blocked. (The
        # override must be set BEFORE the user's first job this week:
        # a mid-week downgrade never cuts the week's allowance — the
        # snapshot keeps the highest limit seen.) Upload itself never
        # spends minutes, so it stays 202; a render of the analysed
        # project still succeeds: renders charge nothing (minutes were
        # charged once, at analyze).
        u_drain = "phase6drain@shortsage.test"
        code, body = req("PUT", f"/api/admin/users/{u_drain}/overrides",
                         {"weekly_minutes": 0.25, "reason": "phase6 drain test"}, headers=ADMIN)
        check("api-drain-weekly-025", code == 200, f"{code} {body}")
        code, up = req_file("/api/upload", {"plan_slug": "starter"},
                            "test_en.mp4", BACKEND / "tests" / "media" / "test_en.mp4", u_drain)
        check("api-drain-upload-202", code == 202, f"{code} {up}")
        pid_drain = (up.get("project") or {}).get("id", "")
        check("api-drain-project-ready", wait_project_ready(pid_drain, u_drain), pid_drain)
        code, an = req("POST", f"/api/projects/{pid_drain}/analyze", email=u_drain)
        job = wait_analyze_done(an, pid_drain, u_drain)
        check("api-drain-analyze-done", job.get("status") == "done", json.dumps(job)[:300])
        code, analysis = req("GET", f"/api/projects/{pid_drain}/analysis", email=u_drain)
        highlights = (analysis.get("highlights") or [])[:1]
        code, body = req("PATCH", f"/api/projects/{pid_drain}/highlights",
                         {"selected": highlights}, email=u_drain)
        check("api-drain-save-selection", code == 200, f"{code} {body}")
        code, body = req("POST", f"/api/projects/{pid_drain}/render", {}, email=u_drain)
        check("api-render-not-weekly-gated-202", code == 202, f"{code} {body}")
        code, body = req_file("/api/upload", {"plan_slug": "starter"},
                              "test_en.mp4", BACKEND / "tests" / "media" / "test_en.mp4", u_drain)
        check("api-upload-no-weekly-202", code == 202, f"{code} {body}")
        pid_drain2 = (body.get("project") or {}).get("id", "")
        check("api-drain2-project-ready", wait_project_ready(pid_drain2, u_drain), pid_drain2)
        code, body = req("POST", f"/api/projects/{pid_drain2}/analyze", email=u_drain)
        check("api-analyze-no-weekly-422", code == 422
              and (body.get("detail") or {}).get("code") == "WEEKLY_LIMIT", f"{code} {body}")
        # Restore the weekly allowance for the tests below.
        code, body = req("PUT", f"/api/admin/users/{u_drain}/overrides",
                         {"weekly_minutes": None, "reason": "phase6 drain restore"}, headers=ADMIN)
        check("api-drain-weekly-restored", code == 200, f"{code} {body}")
        code, body = req("GET", "/api/usage", email=u_drain)
        check("api-credits-restored-after-release", code == 200
              and (body.get("weekly") or {}).get("limit") == 20, f"{code} {body}")

        # ---- admin plan change moves the server-owned cap ------------------
        code, body = req("POST", f"/api/admin/users/{u1}/plan",
                         {"plan_slug": "creator", "billing": "monthly"}, headers=ADMIN)
        check("api-admin-set-plan-creator", code == 200 and body.get("plan_slug") == "creator",
              f"{code} {body}")
        code, body = req("GET", "/api/billing/credits", email=u1)
        check("api-credits-creator-quota", code == 200 and body.get("minutes_remaining") == 150.0
              and body.get("clips_remaining") == 50, f"{code} {body}")
        code, body = req("POST", "/api/clips/validate",
                         {"plan_slug": "starter", "requested_clips": 5}, email=u1)
        check("api-validate-creator-5-ok", code == 200, f"{code} {body}")
        code, body = req("POST", "/api/clips/validate",
                         {"plan_slug": "starter", "requested_clips": 6}, email=u1)
        check("api-validate-creator-6-422", code == 422, f"{code} {body}")
        code, body = req("POST", f"/api/admin/users/{u1}/plan",
                         {"plan_slug": "bogus", "billing": "monthly"}, headers=ADMIN)
        check("api-admin-set-plan-bogus-422", code == 422, f"{code} {body}")
        code, body = req("POST", f"/api/admin/users/{u1}/cancel", headers=ADMIN)
        check("api-admin-cancel-to-free", code == 200 and body.get("plan_slug") == "starter",
              f"{code} {body}")
        code, body = req("GET", "/api/admin/subscriptions", headers=ADMIN)
        check("api-admin-subscriptions-list", code == 200
              and any(s.get("email") == u1 for s in body.get("subscriptions", [])), f"{code} {body}")

        # ---- payments: no keys -> honest 501, never a fake success --------
        code, body = req("GET", "/api/payments/gateways", email=u1)
        check("api-gateways-eight-unconfigured", code == 200 and len(body) == 8
              and all(g.get("configured") is False for g in body), f"{code} {body}")
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"}, email=u1)
        check("api-order-no-keys-501", code == 501, f"{code} {body}")
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "starter", "billing": "monthly"}, email=u1)
        check("api-order-free-plan-422", code == 422, f"{code} {body}")
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "bogus", "plan_slug": "creator", "billing": "monthly"}, email=u1)
        check("api-order-unknown-gateway-422", code == 422, f"{code} {body}")
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"})
        check("api-order-no-id-401", code == 401, f"{code} {body}")

        # ---- admin saves gateway keys (write-only) -------------------------
        check("api-reset-limits-keys", reset_limits())
        keys = {
            "razorpay": {"key_id": "rzp_test_id", "key_secret": "rzp_test_secret",
                         "webhook_secret": "whsec_test_razorpay"},
            "cashfree": {"app_id": "cf_test_app", "secret_key": "cf_test_secret"},
            "paytm": {"mid": "PAYTMTESTMID", "merchant_key": "merchantkey123456"},
            "payu": {"key": "payu_test_key", "salt": "payu_test_salt"},
            "stripe": {"publishable_key": "pk_test_123", "secret_key": "sk_test_123",
                       "webhook_secret": "whsec_test_stripe"},
        }
        for gw, kv in keys.items():
            code, body = req("PATCH", f"/api/admin/payments/gateways/{gw}", kv, headers=ADMIN)
            check(f"api-set-keys-{gw}", code == 200 and body.get("configured") is True,
                  f"{code} {body}")
        code, body = req("GET", "/api/admin/payments/gateways", headers=ADMIN)
        blob = json.dumps(body)
        check("api-gateways-never-return-secrets",
              "rzp_test_secret" not in blob and "whsec_test_razorpay" not in blob
              and "cf_test_secret" not in blob and "merchantkey123456" not in blob
              and "payu_test_salt" not in blob and "sk_test_123" not in blob
              and "whsec_test_stripe" not in blob, blob[:300])
        check("api-gateways-all-configured", code == 200 and len(body) == 8
              and all(g.get("configured") is True
                      for g in body if g["gateway"] in keys), f"{code} {body}")
        code, body = req("PATCH", "/api/admin/payments/gateways/bogus", {"key_id": "x"}, headers=ADMIN)
        check("api-set-keys-unknown-gateway-404", code == 404, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/payments/gateways/razorpay", {}, headers=ADMIN)
        check("api-set-keys-empty-422", code == 422, f"{code} {body}")

        # ---- order creation per gateway (fake sandbox, real HTTP) ----------
        from app import payments as pay_mod
        pay_mod.DATA_DIR = tmp  # in-process signing helpers use the same dir

        def make_order(gw, email):
            code, body = req("POST", "/api/payments/order",
                             {"gateway": gw, "plan_slug": "creator", "billing": "monthly"}, email=email)
            return code, body

        u_rzp = "pay-rzp@shortsage.test"
        code, body = make_order("razorpay", u_rzp)
        check("api-order-razorpay-201", code == 201 and body.get("order", {}).get("amount_minor") == 79900
              and body.get("order", {}).get("currency") == "INR"
              and body.get("order", {}).get("gateway_order_id") == "rzp_" + body["order"]["order_id"]
              and body.get("checkout", {}).get("key_id") == "rzp_test_id", f"{code} {body}")
        rzp_order = body["order"]

        u_cf = "pay-cf@shortsage.test"
        code, body = make_order("cashfree", u_cf)
        check("api-order-cashfree-201", code == 201 and body.get("order", {}).get("amount_minor") == 79900
              and body.get("checkout", {}).get("payment_session_id") == "sess_CF123", f"{code} {body}")
        cf_order = body["order"]

        u_pt = "pay-pt@shortsage.test"
        code, body = make_order("paytm", u_pt)
        check("api-order-paytm-201", code == 201 and body.get("order", {}).get("amount_minor") == 79900
              and body.get("checkout", {}).get("txn_token") == "tok_PT123", f"{code} {body}")
        pt_order = body["order"]

        u_pu = "pay-pu@shortsage.test"
        code, body = make_order("payu", u_pu)
        check("api-order-payu-201", code == 201 and body.get("order", {}).get("amount_minor") == 79900
              and body.get("checkout", {}).get("txnid") == body["order"]["order_id"]
              and len(body.get("checkout", {}).get("hash", "")) == 128, f"{code} {body}")
        pu_order = body["order"]

        u_st = "pay-st@shortsage.test"
        code, body = make_order("stripe", u_st)
        check("api-order-stripe-201", code == 201 and body.get("order", {}).get("amount_minor") == 79900
              and body.get("order", {}).get("gateway_order_id") == "pi_ST123"
              and body.get("checkout", {}).get("client_secret") == "pi_ST123_secret_abc",
              f"{code} {body}")
        st_order = body["order"]

        code, body = req("GET", f"/api/payments/order/{rzp_order['order_id']}", email=u_rzp)
        check("api-get-own-order-200", code == 200 and body.get("status") == "created", f"{code} {body}")
        code, body = req("GET", f"/api/payments/order/{rzp_order['order_id']}", email=u_cf)
        check("api-get-others-order-404", code == 404, f"{code} {body}")
        code, body = req("GET", "/api/admin/payments/orders", headers=ADMIN)
        check("api-admin-orders-list", code == 200 and len(body.get("orders", [])) == 5,
              f"{code} {body}")

        # ---- webhooks: real signatures, activation, replay, tamper --------
        def webhook(gw, raw, headers):
            return req("POST", f"/api/payments/webhook/{gw}", raw_body=raw,
                       headers=headers, ctype="application/json")

        # Razorpay: good signature -> activate; replay -> no double activation.
        rzp_payload = {"event": "payment.captured",
                       "payload": {"payment": {"entity": {"id": "pay_RZP123",
                                                          "order_id": rzp_order["gateway_order_id"],
                                                          "amount": 79900, "currency": "INR"}}}}
        rzp_raw = json.dumps(rzp_payload).encode()
        rzp_sig = hmac.new(b"whsec_test_razorpay", rzp_raw, hashlib.sha256).hexdigest()
        code, body = webhook("razorpay", rzp_raw, {"X-Razorpay-Signature": rzp_sig})
        check("api-webhook-razorpay-200-activated", code == 200 and body.get("activated") is True
              and body.get("status") == "paid", f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email=u_rzp)
        check("api-subscription-after-razorpay", code == 200 and body.get("plan_slug") == "creator",
              f"{code} {body}")
        code, body = webhook("razorpay", rzp_raw, {"X-Razorpay-Signature": rzp_sig})
        check("api-webhook-razorpay-replay-idempotent", code == 200 and body.get("activated") is False,
              f"{code} {body}")
        code, body = webhook("razorpay", rzp_raw, {"X-Razorpay-Signature": "bad" + rzp_sig})
        check("api-webhook-razorpay-bad-sig-401", code == 401, f"{code} {body}")
        # Tampered amount: a second order, webhook claims 100 paise.
        code, body = make_order("razorpay", "pay-rzp2@shortsage.test")
        check("api-order-razorpay-2-201", code == 201, f"{code} {body}")
        rzp_order2 = body["order"]
        tampered = {"event": "payment.captured",
                    "payload": {"payment": {"entity": {"id": "pay_RZP999",
                                                       "order_id": rzp_order2["gateway_order_id"],
                                                       "amount": 100, "currency": "INR"}}}}
        tampered_raw = json.dumps(tampered).encode()
        tampered_sig = hmac.new(b"whsec_test_razorpay", tampered_raw, hashlib.sha256).hexdigest()
        code, body = webhook("razorpay", tampered_raw, {"X-Razorpay-Signature": tampered_sig})
        check("api-webhook-razorpay-tampered-amount-422", code == 422, f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email="pay-rzp2@shortsage.test")
        check("api-subscription-not-activated-on-tamper", code == 200
              and body.get("plan_slug") == "starter", f"{code} {body}")

        # Cashfree: timestamp + body HMAC.
        cf_payload = {"type": "PAYMENT_SUCCESS_WEBHOOK",
                      "data": {"order": {"order_id": cf_order["order_id"]},
                               "payment": {"payment_status": "SUCCESS", "payment_amount": 799.0,
                                           "payment_currency": "INR", "cf_payment_id": "cf_123"}}}
        cf_raw = json.dumps(cf_payload).encode()
        cf_ts = str(int(time.time()))
        cf_sig = hmac.new(b"cf_test_secret", f"{cf_ts}{cf_raw.decode()}".encode(), hashlib.sha256).hexdigest()
        code, body = webhook("cashfree", cf_raw,
                             {"X-Webhook-Signature": cf_sig, "X-Webhook-Timestamp": cf_ts})
        check("api-webhook-cashfree-200-activated", code == 200 and body.get("activated") is True,
              f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email=u_cf)
        check("api-subscription-after-cashfree", code == 200 and body.get("plan_slug") == "creator",
              f"{code} {body}")
        code, body = webhook("cashfree", cf_raw,
                             {"X-Webhook-Signature": "bad" + cf_sig, "X-Webhook-Timestamp": cf_ts})
        check("api-webhook-cashfree-bad-sig-401", code == 401, f"{code} {body}")

        # Paytm: form-encoded callback + checksum.
        pt_params = {"MID": "PAYTMTESTMID", "ORDERID": pt_order["order_id"], "TXNAMOUNT": "799.00",
                     "CURRENCY": "INR", "STATUS": "TXN_SUCCESS", "TXNID": "txn_PT123"}
        pt_checksum = pay_mod._paytm_checksum(dict(pt_params), "merchantkey123456")
        pt_form = urllib.parse.urlencode({**pt_params, "CHECKSUMHASH": pt_checksum})
        code, body = req("POST", "/api/payments/webhook/paytm", raw_body=pt_form,
                         headers={}, ctype="application/x-www-form-urlencoded")
        check("api-webhook-paytm-200-activated", code == 200 and body.get("activated") is True,
              f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email=u_pt)
        check("api-subscription-after-paytm", code == 200 and body.get("plan_slug") == "creator",
              f"{code} {body}")
        bad_pt = urllib.parse.urlencode({**pt_params, "TXNAMOUNT": "1.00",
                                         "CHECKSUMHASH": pt_checksum})
        code, body = req("POST", "/api/payments/webhook/paytm", raw_body=bad_pt,
                         headers={}, ctype="application/x-www-form-urlencoded")
        check("api-webhook-paytm-tampered-401", code == 401, f"{code} {body}")

        # PayU: form-encoded response + reverse hash.
        pu_params = {"status": "success", "txnid": pu_order["order_id"], "amount": "799.00",
                     "productinfo": "ShortSage Creator plan", "firstname": "pay-pu",
                     "email": u_pu, "mihpayid": "payu_123"}
        pu_hash = pay_mod._payu_response_hash("payu_test_salt", "success", u_pu, "pay-pu",
                                              "ShortSage Creator plan", "799.00",
                                              pu_order["order_id"], "payu_test_key")
        pu_form = urllib.parse.urlencode({**pu_params, "hash": pu_hash})
        code, body = req("POST", "/api/payments/webhook/payu", raw_body=pu_form,
                         headers={}, ctype="application/x-www-form-urlencoded")
        check("api-webhook-payu-200-activated", code == 200 and body.get("activated") is True,
              f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email=u_pu)
        check("api-subscription-after-payu", code == 200 and body.get("plan_slug") == "creator",
              f"{code} {body}")
        bad_pu = urllib.parse.urlencode({**pu_params, "amount": "1.00", "hash": pu_hash})
        code, body = req("POST", "/api/payments/webhook/payu", raw_body=bad_pu,
                         headers={}, ctype="application/x-www-form-urlencoded")
        check("api-webhook-payu-tampered-401", code == 401, f"{code} {body}")

        # Stripe: v1 signature + 5-minute replay window.
        st_payload = {"type": "payment_intent.succeeded",
                      "data": {"object": {"id": "pi_ST123", "amount": 79900, "currency": "inr",
                                          "metadata": {"order_id": st_order["order_id"]}}}}
        st_raw = json.dumps(st_payload).encode()
        st_ts = str(int(time.time()))
        st_sig = hmac.new(b"whsec_test_stripe", f"{st_ts}.".encode() + st_raw, hashlib.sha256).hexdigest()
        code, body = webhook("stripe", st_raw, {"Stripe-Signature": f"t={st_ts},v1={st_sig}"})
        check("api-webhook-stripe-200-activated", code == 200 and body.get("activated") is True,
              f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email=u_st)
        check("api-subscription-after-stripe", code == 200 and body.get("plan_slug") == "creator",
              f"{code} {body}")
        code, body = webhook("stripe", st_raw, {"Stripe-Signature": f"t={st_ts},v1={st_sig}"})
        check("api-webhook-stripe-replay-idempotent", code == 200 and body.get("activated") is False,
              f"{code} {body}")
        old_ts = str(int(time.time()) - 3600)
        old_sig = hmac.new(b"whsec_test_stripe", f"{old_ts}.".encode() + st_raw, hashlib.sha256).hexdigest()
        code, body = webhook("stripe", st_raw, {"Stripe-Signature": f"t={old_ts},v1={old_sig}"})
        check("api-webhook-stripe-old-timestamp-401", code == 401, f"{code} {body}")
        code, body = webhook("bogus", b"{}", {})
        check("api-webhook-unknown-gateway-404", code == 404, f"{code} {body}")

        # ---- payment hardening: the attack suite ---------------------------
        # Every attack must fail safely: no activation, no credits.
        # The amount in an order ALWAYS comes from plans.json + the
        # user's country — nothing the client sends can change it.
        check("api-reset-limits-attacks", reset_limits())
        u_atk = "pay-attack@shortsage.test"

        def rzp_sig(raw):
            return hmac.new(b"whsec_test_razorpay", raw, hashlib.sha256).hexdigest()

        def cf_signed(raw):
            ts = str(int(time.time()))
            sig = hmac.new(b"cf_test_secret", f"{ts}{raw.decode()}".encode(), hashlib.sha256).hexdigest()
            return {"X-Webhook-Signature": sig, "X-Webhook-Timestamp": ts}

        def stripe_signed(raw):
            ts = str(int(time.time()))
            sig = hmac.new(b"whsec_test_stripe", f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
            return {"Stripe-Signature": f"t={ts},v1={sig}"}

        # 1. Tampered amount / price / currency / discount in the checkout
        #    request is ignored: the order is priced by the server.
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly",
                          "amount": 100, "amount_minor": 100, "price": 1, "currency": "USD",
                          "discount_pct": 50, "yearly_discount_pct": 50, "plan": "studio-pro"},
                         email=u_atk)
        check("attack-tampered-checkout-fields-ignored",
              code == 201 and body.get("order", {}).get("amount_minor") == 79900
              and body.get("order", {}).get("currency") == "INR"
              and body.get("order", {}).get("plan_slug") == "creator", f"{code} {body}")
        # 2. Discount manipulation: claiming a 50% yearly discount when
        #    the admin set 16.6667% must not change the price. Creator
        #    yearly is 766800 minor; this is u_atk's FIRST
        #    yearly purchase, so the launch offer also applies (first
        #    month free -> yearly total minus one monthly = 766800 -
        #    79900 = 686900). A client-claimed 50% would be
        #    383400 — the server price stands either way.
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "yearly",
                          "discount_pct": 50}, email=u_atk)
        check("attack-yearly-discount-manipulation",
              code == 201 and body.get("order", {}).get("amount_minor") == 686900
              and body.get("order", {}).get("offer", {}).get("months_free") == 1,
              f"{code} {body}")
        # 3. Fake webhook with NO signature -> 401, no activation.
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                         email=u_atk)
        atk_order = body["order"]
        nosig_raw = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
            "id": "pay_NOSIG", "order_id": atk_order["gateway_order_id"],
            "amount": 79900, "currency": "INR"}}}}, separators=(",", ":")).encode()
        code, body = webhook("razorpay", nosig_raw, {})
        check("attack-webhook-no-signature-401", code == 401, f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email=u_atk)
        check("attack-no-signature-no-activation",
              code == 200 and body.get("plan_slug") == "starter", f"{code} {body}")
        # 4. Fake webhook with a BAD signature on every gateway -> 401.
        st_bad = json.dumps({"type": "payment_intent.succeeded", "data": {"object": {
            "id": "pi_X", "amount": 79900, "currency": "inr",
            "metadata": {"order_id": "ord_nope"}}}}, separators=(",", ":")).encode()
        code, body = webhook("stripe", st_bad,
                             {"Stripe-Signature": "t=1700000000,v1=" + "00" * 32})
        check("attack-stripe-bad-sig-401", code == 401, f"{code} {body}")
        pu_bad = urllib.parse.urlencode({"mihpayid": "payu_123", "status": "success",
                                         "amount": "799.00", "txnid": "ord_nope",
                                         "productinfo": "Creator", "firstname": "X",
                                         "email": "a@b.c", "hash": "badhash"})
        code, body = req("POST", "/api/payments/webhook/payu", raw_body=pu_bad,
                         headers={}, ctype="application/x-www-form-urlencoded")
        check("attack-payu-bad-sig-401", code == 401, f"{code} {body}")
        pt_bad = urllib.parse.urlencode({"MID": "PAYTMTESTMID", "ORDERID": "ord_nope",
                                         "TXNAMOUNT": "799.00", "CURRENCY": "INR",
                                         "STATUS": "TXN_SUCCESS", "TXNID": "txn_X",
                                         "CHECKSUMHASH": "badchecksum"})
        code, body = req("POST", "/api/payments/webhook/paytm", raw_body=pt_bad,
                         headers={}, ctype="application/x-www-form-urlencoded")
        check("attack-paytm-bad-sig-401", code == 401, f"{code} {body}")
        # 5. Replayed webhooks (same event twice) activate exactly once.
        for gw in ("cashfree", "paytm", "payu"):
            code, body = req("POST", "/api/payments/order",
                             {"gateway": gw, "plan_slug": "creator", "billing": "monthly"},
                             email=u_atk)
            check(f"replay-{gw}-order-201", code == 201, f"{code} {body}")
            o = body["order"]
            if gw == "cashfree":
                raw = json.dumps({"type": "PAYMENT_SUCCESS_WEBHOOK", "data": {
                    "order": {"order_id": o["order_id"]},
                    "payment": {"payment_status": "SUCCESS", "payment_amount": 799.0,
                                "payment_currency": "INR", "cf_payment_id": "cf_replay"}}},
                    separators=(",", ":")).encode()
                code1, b1 = webhook("cashfree", raw, cf_signed(raw))
                code2, b2 = webhook("cashfree", raw, cf_signed(raw))
            elif gw == "paytm":
                params = {"MID": "PAYTMTESTMID", "ORDERID": o["order_id"], "TXNAMOUNT": "799.00",
                          "CURRENCY": "INR", "STATUS": "TXN_SUCCESS", "TXNID": "txn_REPLAY"}
                params["CHECKSUMHASH"] = pay_mod._paytm_checksum(dict(params), "merchantkey123456")
                raw = urllib.parse.urlencode(params)
                code1, b1 = req("POST", "/api/payments/webhook/paytm", raw_body=raw,
                                headers={}, ctype="application/x-www-form-urlencoded")
                code2, b2 = req("POST", "/api/payments/webhook/paytm", raw_body=raw,
                                headers={}, ctype="application/x-www-form-urlencoded")
            else:
                ph = pay_mod._payu_response_hash("payu_test_salt", "success", u_atk, "pay-attack",
                                                 "ShortSage Creator plan", "799.00",
                                                 o["order_id"], "payu_test_key")
                raw = urllib.parse.urlencode({"status": "success", "txnid": o["order_id"],
                                              "amount": "799.00", "productinfo": "ShortSage Creator plan",
                                              "firstname": "pay-attack", "email": u_atk,
                                              "mihpayid": "payu_REPLAY", "hash": ph})
                code1, b1 = req("POST", "/api/payments/webhook/payu", raw_body=raw,
                                headers={}, ctype="application/x-www-form-urlencoded")
                code2, b2 = req("POST", "/api/payments/webhook/payu", raw_body=raw,
                                headers={}, ctype="application/x-www-form-urlencoded")
            check(f"replay-{gw}-first-activates", code1 == 200 and b1.get("activated") is True,
                  f"{code1} {b1}")
            check(f"replay-{gw}-second-ignored", code2 == 200 and b2.get("activated") is False,
                  f"{code2} {b2}")
            code, body = req("GET", "/api/billing/subscription", email=u_atk)
            check(f"replay-{gw}-subscription-once",
                  code == 200 and body.get("plan_slug") == "creator", f"{code} {body}")
            req("POST", f"/api/admin/users/{u_atk}/cancel", headers=ADMIN)
        # 6. Double-submit of the same order (same Idempotency-Key)
        #    creates ONE order; without a key, two submits create two.
        code1, b1 = req("POST", "/api/payments/order",
                        {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                        email=u_atk, headers={"Idempotency-Key": "idem-test-001"})
        code2, b2 = req("POST", "/api/payments/order",
                        {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                        email=u_atk, headers={"Idempotency-Key": "idem-test-001"})
        check("attack-double-submit-same-order",
              code1 == 201 and code2 == 201
              and b1.get("order", {}).get("order_id") == b2.get("order", {}).get("order_id"),
              f"{code1} {b1} | {code2} {b2}")
        code3, b3 = req("POST", "/api/payments/order",
                        {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                        email=u_atk)
        check("attack-double-submit-no-key-separate",
              code3 == 201 and b3.get("order", {}).get("order_id") != b1.get("order", {}).get("order_id"),
              f"{code3} {b3}")
        # 7. Plan swap mid-checkout: a Stripe webhook whose metadata
        #    claims studio-pro must still activate the plan in the
        #    STORED order (creator) — the payload's plan_slug is never
        #    trusted.
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "stripe", "plan_slug": "creator", "billing": "monthly"},
                         email=u_atk)
        o = body["order"]
        swap_raw = json.dumps({"type": "payment_intent.succeeded", "data": {"object": {
            "id": "pi_SWAP", "amount": 79900, "currency": "inr",
            "metadata": {"order_id": o["order_id"], "plan_slug": "studio-pro",
                         "billing": "monthly"}}}}, separators=(",", ":")).encode()
        code, body = webhook("stripe", swap_raw, stripe_signed(swap_raw))
        check("attack-plan-swap-webhook-accepted",
              code == 200 and body.get("activated") is True, f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email=u_atk)
        check("attack-plan-swap-ignored",
              code == 200 and body.get("plan_slug") == "creator", f"{code} {body}")
        req("POST", f"/api/admin/users/{u_atk}/cancel", headers=ADMIN)
        # 8. Currency swap: a webhook claiming USD on an INR order -> 422.
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                         email=u_atk)
        o = body["order"]
        ccur_raw = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
            "id": "pay_CCUR", "order_id": o["gateway_order_id"],
            "amount": 79900, "currency": "USD"}}}}, separators=(",", ":")).encode()
        code, body = webhook("razorpay", ccur_raw, {"X-Razorpay-Signature": rzp_sig(ccur_raw)})
        check("attack-currency-swap-422", code == 422, f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email=u_atk)
        check("attack-currency-swap-no-activation",
              code == 200 and body.get("plan_slug") == "starter", f"{code} {body}")
        # 9. Expired order paid late -> 422, no activation.
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                         email=u_atk)
        o = body["order"]
        store = json.loads((tmp / "payments.json").read_text())
        store["orders"][o["order_id"]]["created_at"] = "2026-11-21T00:00:00Z"
        store["orders"][o["order_id"]]["expires_at"] = "2026-11-22T00:00:00Z"
        (tmp / "payments.json").write_text(json.dumps(store))
        late_raw = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
            "id": "pay_LATE", "order_id": o["gateway_order_id"],
            "amount": 79900, "currency": "INR"}}}}, separators=(",", ":")).encode()
        code, body = webhook("razorpay", late_raw, {"X-Razorpay-Signature": rzp_sig(late_raw)})
        check("attack-expired-order-422", code == 422, f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email=u_atk)
        check("attack-expired-order-no-activation",
              code == 200 and body.get("plan_slug") == "starter", f"{code} {body}")
        # 10. Webhook for an order that does not exist -> 422.
        ghost_raw = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
            "id": "pay_GHOST", "order_id": "rzp_ord_nonexistent",
            "amount": 79900, "currency": "INR"}}}}, separators=(",", ":")).encode()
        code, body = webhook("razorpay", ghost_raw, {"X-Razorpay-Signature": rzp_sig(ghost_raw)})
        check("attack-webhook-unknown-order-422", code == 422, f"{code} {body}")
        # 11. Concurrent duplicate webhooks (same event, two threads at
        #     once) activate exactly once.
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                         email=u_atk)
        o = body["order"]
        conc_raw = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
            "id": "pay_CONC", "order_id": o["gateway_order_id"],
            "amount": 79900, "currency": "INR"}}}}, separators=(",", ":")).encode()
        conc_headers = {"X-Razorpay-Signature": rzp_sig(conc_raw)}

        def _post_conc():
            return webhook("razorpay", conc_raw, conc_headers)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: _post_conc(), range(2)))
        flags = sorted(x[1].get("activated") for x in results if x[0] == 200)
        check("attack-concurrent-duplicates-once", flags == [False, True], f"{flags} {results}")
        code, body = req("GET", "/api/billing/subscription", email=u_atk)
        check("attack-concurrent-duplicates-subscription",
              code == 200 and body.get("plan_slug") == "creator", f"{code} {body}")
        req("POST", f"/api/admin/users/{u_atk}/cancel", headers=ADMIN)

        # ---- refunds: admin-only, server-side, through the gateway API ----
        check("api-reset-limits-refunds", reset_limits())

        def webhook_body(gateway, order, payment_id):
            if gateway == "razorpay":
                return json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
                    "id": payment_id, "order_id": order["gateway_order_id"],
                    "amount": 79900, "currency": "INR"}}}}, separators=(",", ":")).encode()
            if gateway == "cashfree":
                return json.dumps({"type": "PAYMENT_SUCCESS_WEBHOOK", "data": {
                    "order": {"order_id": order["order_id"]},
                    "payment": {"payment_status": "SUCCESS", "payment_amount": 799.0,
                                "payment_currency": "INR", "cf_payment_id": payment_id}}},
                    separators=(",", ":")).encode()
            if gateway == "paytm":
                params = {"MID": "PAYTMTESTMID", "ORDERID": order["order_id"],
                          "TXNAMOUNT": "799.00", "CURRENCY": "INR", "STATUS": "TXN_SUCCESS",
                          "TXNID": payment_id}
                params["CHECKSUMHASH"] = pay_mod._paytm_checksum(dict(params), "merchantkey123456")
                return urllib.parse.urlencode(params).encode()
            if gateway == "payu":
                ph = pay_mod._payu_response_hash("payu_test_salt", "success", u_atk, "pay-attack",
                                                 "ShortSage Creator plan", "799.00",
                                                 order["order_id"], "payu_test_key")
                return urllib.parse.urlencode({"status": "success", "txnid": order["order_id"],
                                               "amount": "799.00", "productinfo": "ShortSage Creator plan",
                                               "firstname": "pay-attack", "email": u_atk,
                                               "mihpayid": payment_id, "hash": ph}).encode()
            return json.dumps({"type": "payment_intent.succeeded", "data": {"object": {
                "id": payment_id, "amount": 79900, "currency": "inr",
                "metadata": {"order_id": order["order_id"], "plan_slug": "creator",
                             "billing": "monthly"}}}}, separators=(",", ":")).encode()

        def webhook_call(gateway, raw):
            if gateway == "razorpay":
                return webhook("razorpay", raw, {"X-Razorpay-Signature": rzp_sig(raw)})
            if gateway == "cashfree":
                return webhook("cashfree", raw, cf_signed(raw))
            if gateway == "stripe":
                return webhook("stripe", raw, stripe_signed(raw))
            return req("POST", f"/api/payments/webhook/{gateway}", raw_body=raw,
                       headers={}, ctype="application/x-www-form-urlencoded")

        def pay_and_refund_order(gateway, payment_id):
            """Pay a fresh order via a valid webhook. Returns its id."""
            code, body = req("POST", "/api/payments/order",
                             {"gateway": gateway, "plan_slug": "creator", "billing": "monthly"},
                             email=u_atk)
            o = body["order"]
            code, body = webhook_call(gateway, webhook_body(gateway, o, payment_id))
            check(f"refund-{gateway}-payment-activates",
                  code == 200 and body.get("activated") is True, f"{code} {body}")
            code, body = req("GET", "/api/billing/subscription", email=u_atk)
            check(f"refund-{gateway}-plan-active-before-refund",
                  code == 200 and body.get("plan_slug") == "creator", f"{code} {body}")
            return o["order_id"]

        # Refund of an UNPAID order -> 422.
        code, body = req("POST", "/api/payments/order",
                         {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                         email=u_atk)
        unpaid_id = body["order"]["order_id"]
        code, body = req("POST", f"/api/admin/payments/orders/{unpaid_id}/refund",
                         {"reason": "test"}, headers=ADMIN)
        check("refund-unpaid-order-422", code == 422, f"{code} {body}")
        # Refunds across all five gateways: full refund, plan reversed.
        for gw, pid in (("razorpay", "pay_RF1"), ("stripe", "pi_RF1"), ("cashfree", "cf_RF1"),
                        ("paytm", "txn_RF1"), ("payu", "payu_RF1")):
            oid = pay_and_refund_order(gw, pid)
            code, body = req("POST", f"/api/admin/payments/orders/{oid}/refund",
                             {"reason": f"refund test {gw}"}, headers=ADMIN)
            check(f"refund-{gw}-succeeds",
                  code == 200 and body.get("refunded") is True
                  and body.get("order", {}).get("status") == "refunded", f"{code} {body}")
            code, body = req("GET", "/api/billing/subscription", email=u_atk)
            check(f"refund-{gw}-plan-reversed-to-starter",
                  code == 200 and body.get("plan_slug") == "starter", f"{code} {body}")
            code, body = req("POST", f"/api/admin/payments/orders/{oid}/refund",
                             {"reason": "again"}, headers=ADMIN)
            check(f"refund-{gw}-idempotent",
                  code == 200 and body.get("refunded") is False
                  and body.get("order", {}).get("status") == "refunded", f"{code} {body}")
        # Refund of a plan the user has since moved on from leaves it alone.
        oid = pay_and_refund_order("razorpay", "pay_RF2")
        code, body = req("POST", f"/api/admin/users/{u_atk}/plan",
                         {"plan_slug": "studio-pro", "billing": "monthly"}, headers=ADMIN)
        check("refund-setup-upgraded-to-studio-pro",
              code == 200 and body.get("plan_slug") == "studio-pro", f"{code} {body}")
        code, body = req("POST", f"/api/admin/payments/orders/{oid}/refund",
                         {"reason": "moved on"}, headers=ADMIN)
        check("refund-superseded-order-succeeds",
              code == 200 and body.get("refunded") is True, f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email=u_atk)
        check("refund-leaves-later-plan-untouched",
              code == 200 and body.get("plan_slug") == "studio-pro", f"{code} {body}")
        req("POST", f"/api/admin/users/{u_atk}/cancel", headers=ADMIN)
        # Gateway failure -> 502, the order stays paid and the plan stays.
        oid = pay_and_refund_order("razorpay", "pay_FAIL")
        code, body = req("POST", f"/api/admin/payments/orders/{oid}/refund",
                         {"reason": "gateway down"}, headers=ADMIN)
        check("refund-gateway-failure-502", code == 502, f"{code} {body}")
        code, body = req("GET", f"/api/admin/payments/orders/{oid}", headers=ADMIN)
        check("refund-failed-order-stays-paid",
              code == 200 and body.get("status") == "paid", f"{code} {body}")
        code, body = req("GET", "/api/billing/subscription", email=u_atk)
        check("refund-failed-plan-stays",
              code == 200 and body.get("plan_slug") == "creator", f"{code} {body}")
        req("POST", f"/api/admin/users/{u_atk}/cancel", headers=ADMIN)
        # Refund of an unknown order -> 422; a non-admin cannot refund.
        code, body = req("POST", "/api/admin/payments/orders/ord_nope/refund",
                         {}, headers=ADMIN)
        check("refund-unknown-order-422", code == 422, f"{code} {body}")
        code, body = req("POST", f"/api/admin/payments/orders/{oid}/refund", {})
        check("refund-no-admin-401", code == 401, f"{code} {body}")

        # ---- audit log -----------------------------------------------------
        code, body = req("GET", "/api/admin/payments/audit")
        check("audit-no-admin-401", code == 401, f"{code} {body}")
        code, body = req("GET", "/api/admin/payments/audit?limit=500", headers=ADMIN)
        events = [e.get("event") for e in body.get("events", [])]
        for expected in ("order_created", "webhook_received", "webhook_verified", "activated",
                         "webhook_signature_failed", "amount_mismatch", "event_duplicate",
                         "order_expired", "refund_requested", "refund_succeeded", "refund_failed"):
            check(f"audit-contains-{expected}", expected in events, f"{events[:40]}")
        check("audit-has-real-trail", len(events) >= 40, f"{len(events)} events")

        # ---- flags: kill switches -------------------------------------------
        check("api-reset-limits-flags", reset_limits())
        # The "all on" check needs all flags ON first: phone_verification
        # and public_api_enabled default OFF by design (opt-in), so a
        # fresh flags store fails it. Earlier runs only passed because
        # another suite had left them on in the shared flags file —
        # order-dependent. Establish the precondition explicitly.
        _all_on = {"uploads": True, "analysis": True, "rendering": True,
                   "publishing": True, "signups": True, "virality": True,
                   "word_captions": True, "clip_cleaning": True,
                   "youtube_autopost": True, "instagram_autopost": True,
                   "facebook_autopost": True, "tiktok_autopost": True,
                   "scheduler": True, "translation": True, "broll": True,
                   "phone_verification": True, "public_api_enabled": True}
        code, body = req("PATCH", "/api/admin/flags", {"flags": _all_on}, headers=ADMIN)
        check("api-flags-set-all-on", code == 200 and all(body.get("flags", {}).values()),
              f"{code} {body}")
        code, body = req("GET", "/api/flags", email=u1)
        check("api-flags-all-on", code == 200 and all(body.get("flags", {}).values()),
              f"{code} {body}")
        code, body = req("PATCH", "/api/admin/flags", {"flags": {"uploads": False}}, headers=ADMIN)
        check("api-flags-off-uploads", code == 200 and body.get("flags", {}).get("uploads") is False,
              f"{code} {body}")
        code, body = req_file("/api/upload", {"plan_slug": "starter"},
                              "test_en.mp4", BACKEND / "tests" / "media" / "test_en.mp4", u1)
        check("api-upload-flag-off-503", code == 503, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/flags", {"flags": {"uploads": True}}, headers=ADMIN)
        check("api-flags-on-uploads", code == 200 and body.get("flags", {}).get("uploads") is True,
              f"{code} {body}")
        code, body = req("PATCH", "/api/admin/flags", {"flags": {"signups": False}}, headers=ADMIN)
        check("api-flags-off-signups", code == 200, f"{code} {body}")
        code, body = req("POST", "/api/auth/register",
                         {"email": "newuser@example.com", "password": "Str0ng!Pass1",
                          "name": "New", "pin": "1234", "agreed_to_terms": True})
        check("api-register-flag-off-503", code == 503, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/flags", {"flags": {"signups": True}}, headers=ADMIN)
        check("api-flags-on-signups", code == 200, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/flags", {"flags": {"publishing": False}}, headers=ADMIN)
        check("api-flags-off-publishing", code == 200, f"{code} {body}")
        code, body = req("POST", "/api/clips/nope/publish/youtube", {"title": "x"}, email=u1)
        check("api-publish-flag-off-503", code == 503, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/flags", {"flags": {"publishing": True}}, headers=ADMIN)
        check("api-flags-on-publishing", code == 200, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/flags", {"flags": {"nope": True}}, headers=ADMIN)
        check("api-flags-unknown-422", code == 422, f"{code} {body}")
        # Restore the two opt-in flags to their designed OFF defaults
        # so this suite leaves the system as it found it.
        code, body = req("PATCH", "/api/admin/flags",
                         {"flags": {"phone_verification": False, "public_api_enabled": False}},
                         headers=ADMIN)
        check("api-flags-restore-opt-in-off",
              code == 200 and body.get("flags", {}).get("phone_verification") is False
              and body.get("flags", {}).get("public_api_enabled") is False,
              f"{code} {body}")

        # ---- versions + rollback --------------------------------------------
        check("api-reset-limits-versions", reset_limits())
        code, body = req("GET", "/api/admin/versions", headers=ADMIN)
        entries = body.get("entries", [])
        check("api-versions-has-build", code == 200
              and any(e.get("kind") == "build" and e.get("version") == "0.6.0-phase6" for e in entries),
              f"{code} {body}")
        code, body = req("GET", "/api/plans")
        # WEEKLY-ONLY (2026-11-23): GET /api/plans no longer exposes
        # the retired processing_minutes_per_month column — the live
        # limit is weekly_minutes (Creator 90 / week).
        creator_before = next(p for p in body if p["slug"] == "creator")["weekly_minutes"]
        check("api-plans-creator-90", creator_before == 90, f"{body}")
        code, body = req("PATCH", "/api/admin/plans/creator", {"weekly_minutes": 200}, headers=ADMIN)
        check("api-plan-change-200", code == 200 and body.get("weekly_minutes") == 200,
              f"{code} {body}")
        code, body = req("GET", "/api/admin/versions", headers=ADMIN)
        snaps = [e for e in body.get("entries", []) if e.get("kind") == "snapshot"]
        check("api-versions-snapshot-after-plan-change", len(snaps) >= 1, f"{code} {body}")
        snap_id = snaps[0]["id"]
        # Rollback guard, weekly-only form: grant 5 Extra minutes via
        # grant-minutes (the monthly grant endpoint is disabled) and
        # prove the rollback leaves the bucket untouched.
        code, body = req("POST", f"/api/admin/users/{u1}/grant-minutes",
                         {"minutes": 5, "source": "promo", "expiry_days": 30,
                          "reason": "rollback guard"}, headers=ADMIN)
        check("api-grant-before-rollback", code == 200
              and float(body.get("minutes_remaining") or 0) == 5.0, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/plans/creator", {"weekly_minutes": 250}, headers=ADMIN)
        check("api-plan-change-250", code == 200 and body.get("weekly_minutes") == 250,
              f"{code} {body}")
        code, body = req("POST", f"/api/admin/versions/{snap_id}/rollback", headers=ADMIN)
        check("api-rollback-ok", code == 200 and "plans" in body.get("restored", [])
              and "credits" in body.get("not_touched", []), f"{code} {body}")
        code, body = req("GET", "/api/plans")
        creator_after = next(p for p in body if p["slug"] == "creator")["weekly_minutes"]
        check("api-rollback-restored-plan", creator_after == creator_before, f"{creator_after}")
        code, body = req("GET", "/api/usage", email=u1)
        check("api-rollback-did-not-touch-credits", code == 200
              and float(body.get("extra_minutes") or 0) == 5.0, f"{code} {body}")
        code, body = req("POST", "/api/admin/versions/nope/rollback", headers=ADMIN)
        check("api-rollback-unknown-422", code == 422, f"{code} {body}")
        build_entry = next(e for e in entries if e.get("kind") == "build")
        code, body = req("POST", f"/api/admin/versions/{build_entry['id']}/rollback", headers=ADMIN)
        check("api-rollback-build-entry-422", code == 422, f"{code} {body}")

        # ---- end-to-end: minutes are charged once, at analyze ---------------
        u_e2e = "phase6e2e@shortsage.test"
        code, body = req("GET", "/api/billing/credits", email=u_e2e)
        check("api-e2e-start-balance", code == 200 and body.get("minutes_remaining") == 30.0
              and body.get("clips_remaining") == 10, f"{code} {body}")
        code, up = req_file("/api/upload", {"plan_slug": "starter"},
                            "test_en.mp4", BACKEND / "tests" / "media" / "test_en.mp4", u_e2e)
        check("api-e2e-upload-202", code == 202, f"{code} {up}")
        pid = (up.get("project") or {}).get("id", "")
        check("api-e2e-project-ready", wait_project_ready(pid, u_e2e), pid)
        code, an = req("POST", f"/api/projects/{pid}/analyze", email=u_e2e)
        check("api-e2e-analyze-202", code == 202, f"{code} {an}")
        job = wait_analyze_done(an, pid, u_e2e)
        check("api-e2e-analyze-done", job.get("status") == "done", json.dumps(job)[:300])
        code, analysis = req("GET", f"/api/projects/{pid}/analysis", email=u_e2e)
        highlights = (analysis.get("highlights") or [])[:2]
        check("api-e2e-has-highlights", code == 200 and len(highlights) >= 1, f"{code} {analysis}")
        code, body = req("PATCH", f"/api/projects/{pid}/highlights",
                         {"selected": highlights}, email=u_e2e)
        check("api-e2e-save-selection", code == 200, f"{code} {body}")
        code, ren = req("POST", f"/api/projects/{pid}/render", {}, email=u_e2e)
        check("api-e2e-render-202", code == 202, f"{code} {ren}")
        job = wait_job((ren.get("job") or {}).get("id", ""), u_e2e, timeout=300)
        check("api-e2e-render-done", job.get("status") == "done", json.dumps(job)[:300])
        code, clips = req("GET", f"/api/projects/{pid}/clips", email=u_e2e)
        rendered = [c for c in clips.get("clips", []) if c.get("status") == "done"]
        check("api-e2e-clips-rendered", code == 200 and len(rendered) == len(highlights),
              f"{code} {clips}")
        total_sec = sum(float(c.get("duration_sec") or 0) for c in rendered)
        # WEEKLY-ONLY (2026-11-23): minutes are charged ONCE, at
        # analyze (0.25 for this 15.04 s video) — the render adds
        # nothing, and the monthly minutes_used stays 0. The clip
        # seconds below are the render's output, not a charge.
        code, body = req("GET", "/api/usage", email=u_e2e)
        check("api-e2e-weekly-charged-analyze-only",
              code == 200 and abs(float((body.get("weekly") or {}).get("used") or -1) - 0.25) < 0.01,
              f"weekly={body.get('weekly')} total_sec={total_sec} {body}")
        code, rep = req("GET", f"/api/admin/usage/report?user_id={u_e2e}", headers=ADMIN)
        rep_total = round(sum(float(r.get("minutes_used") or 0)
                              for r in (rep.get("rows") or [])), 2)
        check("api-e2e-weekly-report-agrees",
              code == 200 and abs(rep_total - 0.25) < 0.01, f"{code} {rep}")

        # ---- end-to-end: failed render adds NOTHING (analyze charge stands) --
        u_fail = "phase6fail@shortsage.test"
        code, up = req_file("/api/upload", {"plan_slug": "starter"},
                            "test_en.mp4", BACKEND / "tests" / "media" / "test_en.mp4", u_fail)
        check("api-fail-upload-202", code == 202, f"{code} {up}")
        pid2 = (up.get("project") or {}).get("id", "")
        check("api-fail-project-ready", wait_project_ready(pid2, u_fail), pid2)
        code, an = req("POST", f"/api/projects/{pid2}/analyze", email=u_fail)
        job = wait_analyze_done(an, pid2, u_fail)
        check("api-fail-analyze-done", job.get("status") == "done", json.dumps(job)[:300])
        code, analysis = req("GET", f"/api/projects/{pid2}/analysis", email=u_fail)
        highlights = (analysis.get("highlights") or [])[:1]
        code, body = req("PATCH", f"/api/projects/{pid2}/highlights",
                         {"selected": highlights}, email=u_fail)
        check("api-fail-save-selection", code == 200, f"{code} {body}")
        # Delete the source video so the render worker cannot run.
        uploads_dir = BACKEND / "data" / "uploads"
        deleted = 0
        for mp4 in uploads_dir.rglob("*.mp4"):
            # Only the file for THIS project: match by project id in path.
            if pid2 in str(mp4):
                mp4.unlink()
                deleted += 1
        check("api-fail-source-deleted", deleted == 1, f"deleted={deleted} pid2={pid2}")
        code, ren = req("POST", f"/api/projects/{pid2}/render", {}, email=u_fail)
        check("api-fail-render-202", code == 202, f"{code} {ren}")
        job = wait_job((ren.get("job") or {}).get("id", ""), u_fail, timeout=300)
        check("api-fail-render-failed", job.get("status") == "failed" or job.get("error"),
              json.dumps(job)[:300])
        code, body = req("GET", "/api/usage", email=u_fail)
        check("api-fail-render-weekly-analyze-only",
              code == 200 and abs(float((body.get("weekly") or {}).get("used") or -1) - 0.25) < 0.01,
              f"weekly={body.get('weekly')} {code} {body}")

        # ---- rendering flag off blocks render -------------------------------
        check("api-reset-limits-render-flag", reset_limits())
        code, body = req("PATCH", "/api/admin/flags", {"flags": {"rendering": False}}, headers=ADMIN)
        check("api-flags-off-rendering", code == 200, f"{code} {body}")
        code, body = req("POST", f"/api/projects/{pid}/render", {}, email=u_e2e)
        check("api-render-flag-off-503", code == 503, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/flags", {"flags": {"rendering": True}}, headers=ADMIN)
        check("api-flags-on-rendering", code == 200, f"{code} {body}")

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        fake.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n== phase6: {passed} passed, {failed} failed ==")
    if failures:
        print("FAILED:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
