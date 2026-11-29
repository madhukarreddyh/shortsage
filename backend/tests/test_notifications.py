"""Notifications + beta / early access tests (user order 2026-11-22).

Own uvicorn on :8155 (ADMIN_TOKEN=test123, Supabase blanked,
notifications + beta + credits + subscriptions + payments stores
and plans pointed at temp dirs — nothing here touches the live
backend/data/ files. A fake gateway HTTP
server on :8156 stands in for Razorpay's sandbox API (order +
refund) so the payment/refund notification hooks fire through the
real webhook path with a REAL signature. (Ports 8153/8154 were
taken by other agents' servers when this suite was written.)

The referral hook test writes ONE referral record for test-only emails
into the temp referrals.json + one verification token into the temp
verification_tokens.json, and cleans both up at the end
(best-effort). Uploads land in the live upload dir, as in
test_phase6.

Covers: notify/list/unread/mark-read/read-all isolation; broadcast
to all / paid / free / one email; admin inbox separation; refund +
payment (+failure) + referral + job-done hooks via the real
endpoints; email_status recorded honestly — the test server gets a
broken-but-configured SMTP (dead host, dummy password) so a real send
is attempted and fails fast ("failed", never "sent"); the
"skipped-no-smtp" path is proven by a monkeypatched unit check;
beta percentage rollout (determinism, bands, paid 100%/0%, free 0%,
release-to-all gives everyone access and clears the beta state);
and the upgrade page contains NO "subscribe to access early access"
wording.

Run: python3 tests/test_notifications.py   (from backend/)
"""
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

PORT = 8155
FAKE_GW_PORT = 8156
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
    boundary = "----notifytest1234"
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


# --- Fake Razorpay sandbox (order + refund only) --------------------------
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
        if self.path.startswith("/payments/") and self.path.endswith("/refund"):
            payment_id = self.path.split("/")[2]
            return self._json(200, {"id": "rfnd_RZP123", "payment_id": payment_id, "status": "processed"})
        if self.path.rstrip("/") == "/orders":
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
    tmp_unit = Path(tempfile.mkdtemp(prefix="notify-unit-"))
    tmp_api = Path(tempfile.mkdtemp(prefix="notify-api-"))
    print(f"== notify temp dirs: unit={tmp_unit} api={tmp_api}")

    # ---- unit: notifications store ----------------------------------------
    print("== unit: notifications ==")
    from app import notifications as notif_mod
    from app import beta as beta_mod
    from app import plans as plans_mod
    from app import subscriptions as subs_mod

    notif_mod.DATA_DIR = tmp_unit
    notif_mod.STORE_PATH = tmp_unit / "notifications.json"
    beta_mod.DATA_DIR = tmp_unit
    beta_mod.STORE_PATH = tmp_unit / "beta_features.json"
    subs_mod.DATA_DIR = tmp_unit
    subs_mod.STORE_PATH = tmp_unit / "subscriptions.json"
    subs_mod.AUDIT_PATH = tmp_unit / "credits_audit.log"
    plans_mod.PLANS_PATH = tmp_unit / "plans.json"
    shutil.copy(BACKEND / "data" / "plans.json", plans_mod.PLANS_PATH)

    ua = "notify-a@shortsage.test"
    ub = "notify-b@shortsage.test"
    n1 = notif_mod.notify_user(ua, "task", "Task one", "First task done.", "/dashboard")
    n2 = notif_mod.notify_user(ua, "payment", "Paid", "Payment done.", "/dashboard/upgrade")
    notif_mod.notify_user(ub, "task", "Other user task", "Not yours.", "/dashboard")
    check("unit-notify-returns-row", n1 is not None and n1.get("id") and n1.get("read") is False
          and n1.get("email_status") in ("sent", "skipped-no-smtp", "failed", "not-applicable"),
          str(n1)[:200])
    check("unit-list-own-only", [x["title"] for x in notif_mod.list_for(ua)] == ["Paid", "Task one"]
          and [x["title"] for x in notif_mod.list_for(ub)] == ["Other user task"],
          str(notif_mod.list_for(ua))[:200])
    check("unit-unread-count", notif_mod.unread_count(ua) == 2 and notif_mod.unread_count(ub) == 1)
    check("unit-mark-read-other-user-404-like",
          notif_mod.mark_read(n1["id"], ub) is False
          and notif_mod.mark_read("no-such-id", ua) is False)
    check("unit-mark-read-own",
          notif_mod.mark_read(n1["id"], ua) is True and notif_mod.unread_count(ua) == 1)
    check("unit-mark-all-read", notif_mod.mark_all_read(ua) == 1 and notif_mod.unread_count(ua) == 0
          and notif_mod.unread_count(ub) == 1)
    # A notification must never break its caller: a broken store
    # (DATA_DIR is a file, not a directory) is swallowed, not raised.
    notif_mod.DATA_DIR = tmp_unit / "notifications.json"  # a file, not a dir
    notif_mod.STORE_PATH = tmp_unit / "notifications.json" / "x.json"
    try:
        out = notif_mod.notify_user(ua, "task", "Broken store", "Must not raise.", None)
        check("unit-notify-never-raises", out is None)
    except Exception as e:  # noqa: BLE001
        check("unit-notify-never-raises", False, str(e))
    notif_mod.DATA_DIR = tmp_unit
    notif_mod.STORE_PATH = tmp_unit / "notifications.json"
    # Email hook: the "failed" and "skipped-no-smtp" paths are both
    # proven hermetically by monkeypatch — neither may depend on the
    # ambient SMTP config (live admin_settings has a broken host+user
    # and fails honestly; the B7 env has no SMTP at all).
    from app import email as email_mod
    orig_configured = email_mod.smtp_configured
    orig_send = email_mod.send_email

    def _fail_send(*_a, **_k):
        raise ConnectionError("test SMTP down")

    email_mod.smtp_configured = lambda: True  # type: ignore[method-assign]
    email_mod.send_email = _fail_send  # type: ignore[method-assign]
    try:
        check("unit-email-failed-honest",
              notif_mod._send_email(ua, "Hello", "Body")[0] == "failed")
    finally:
        email_mod.smtp_configured = orig_configured
        email_mod.send_email = orig_send
    email_mod.smtp_configured = lambda: False  # type: ignore[method-assign]
    try:
        check("unit-email-skipped-no-smtp",
              notif_mod._send_email(ua, "Hello", "Body")[0] == "skipped-no-smtp")
    finally:
        email_mod.smtp_configured = orig_configured

    # ---- unit: beta percentage rollout ------------------------------------
    print("== unit: beta rollout ==")
    f = beta_mod.create_feature("Smart captions v2", description="Test feature",
                                enabled=True, free_rollout_percent=10, paid_rollout_percent=100)
    check("unit-beta-create-defaults", f["status"] == "beta" and f["free_rollout_percent"] == 10
          and f["paid_rollout_percent"] == 100 and f["enabled"] is True, str(f))
    # Determinism: same user + feature -> same bucket, every time.
    b1 = beta_mod.bucket_for(ua, f["id"])
    b2 = beta_mod.bucket_for(ua, f["id"])
    check("unit-beta-bucket-deterministic", b1 == b2 and 0 <= b1 <= 99, f"{b1} vs {b2}")
    # Independent oracle: sha256(email|feature_id), first 8 hex digits.
    oracle = int(hashlib.sha256(f"{ua}|{f['id']}".encode()).hexdigest()[:8], 16) % 100
    check("unit-beta-bucket-oracle", b1 == oracle, f"{b1} vs {oracle}")
    # (The 100-user band check runs LAST, on a fresh feature: calling
    # user_has_beta_access creates a subscription record for each
    # user, and the release test below must not fan out to 100 users.)
    free_users = [f"band{i:03d}@shortsage.test" for i in range(100)]
    # Paid 100% -> every paid user; paid 0% -> none; free 0% -> none.
    paid_users = [f"paid{i:02d}@shortsage.test" for i in range(5)]
    for e in paid_users:
        subs_mod.set_plan(e, "creator", billing="monthly", actor="test")
    check("unit-beta-paid-100pct",
          all(beta_mod.user_has_beta_access(e, f["id"]) for e in paid_users))
    beta_mod.update_feature(f["id"], {"paid_rollout_percent": 0})
    check("unit-beta-paid-0pct",
          not any(beta_mod.user_has_beta_access(e, f["id"]) for e in paid_users))
    beta_mod.update_feature(f["id"], {"free_rollout_percent": 0, "paid_rollout_percent": 100})
    check("unit-beta-free-0pct",
          not any(beta_mod.user_has_beta_access(e, f["id"]) for e in free_users[:20]))
    # visible_for lists only what the user gets (no locked entries).
    in_user = next(e for e in free_users if beta_mod.bucket_for(e, f["id"]) < 10)
    beta_mod.update_feature(f["id"], {"free_rollout_percent": 10})
    vis = beta_mod.visible_for(in_user)
    check("unit-beta-visible-in", len(vis) == 1 and vis[0]["id"] == f["id"]
          and vis[0].get("can_access") is True and vis[0].get("status") == "beta", str(vis))
    out_user = next(e for e in free_users if beta_mod.bucket_for(e, f["id"]) >= 10)
    check("unit-beta-visible-out", beta_mod.visible_for(out_user) == [])
    # Release to all: everyone gets it, status flips, badge state clears.
    # The fan-out email must fail honestly ("failed") — same hermetic
    # patch as the unit email check above, never the ambient SMTP config.
    email_mod.smtp_configured = lambda: True  # type: ignore[method-assign]
    email_mod.send_email = _fail_send  # type: ignore[method-assign]
    try:
        released = beta_mod.release_to_all(f["id"])
    finally:
        email_mod.smtp_configured = orig_configured
        email_mod.send_email = orig_send
    check("unit-beta-release",
          released is not None and released["status"] == "released"
          and released["free_rollout_percent"] == 100 and released["paid_rollout_percent"] == 100,
          str(released))
    check("unit-beta-release-all-access",
          beta_mod.user_has_beta_access(out_user, f["id"])
          and beta_mod.user_has_beta_access(paid_users[0], f["id"]))
    vis2 = beta_mod.visible_for(out_user)
    check("unit-beta-release-visible-no-badge",
          len(vis2) == 1 and vis2[0]["status"] == "released", str(vis2))
    # Release notifies ALL users (in-app; email attempted and failed
    # honestly — the fan-out ran under the hermetic failing-SMTP patch
    # above, so email_status is "failed" in every environment).
    # (Known users here are the 5 paid test users + any live
    # referral emails — the release fans out to all of them.)
    all_notified = [x for x in notif_mod.list_for(paid_users[0])
                    if x["type"] == "update" and "Smart captions" in x["title"]]
    check("unit-beta-release-notifies-all", len(all_notified) >= 1
          and all_notified[0].get("email_status") == "failed", str(all_notified)[:200])
    # Validation: bad percents refused, unknown ids are None/False.
    try:
        beta_mod.create_feature("Bad", free_rollout_percent=101)
        check("unit-beta-bad-percent-refused", False, "101% should have raised")
    except ValueError:
        check("unit-beta-bad-percent-refused", True)
    check("unit-beta-unknown", beta_mod.get_feature("nope") is None
          and beta_mod.update_feature("nope", {"enabled": True}) is None
          and beta_mod.release_to_all("nope") is None
          and beta_mod.delete_feature("nope") is False)
    check("unit-beta-delete", beta_mod.delete_feature(f["id"]) is True
          and beta_mod.get_feature(f["id"]) is None)
    # Percentages roughly hold: 100 free users at 10% -> about 10
    # (fresh feature; no release fan-out follows, so the 100 new
    # known users cost nothing here).
    f2 = beta_mod.create_feature("Band check feature", enabled=True,
                                 free_rollout_percent=10, paid_rollout_percent=100)
    got = sum(1 for e in free_users if beta_mod.user_has_beta_access(e, f2["id"]))
    check("unit-beta-band-10pct", 2 <= got <= 22, f"got {got}/100 at 10%")
    check("unit-beta-delete-2", beta_mod.delete_feature(f2["id"]) is True)

    # ---- fake gateway + fresh API server on :8153 -------------------------
    print("== api: fresh server on :8155 ==")
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_GW_PORT), FakeGateway)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    kill_stale_server(PORT)
    shutil.copy(BACKEND / "data" / "plans.json", tmp_api / "plans.json")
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
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    # Broken-but-configured SMTP for the test server (hermetic): the
    # API checks need a real send attempt that FAILS honestly ("failed"
    # email_status, 502 on send-verification). Loopback port 9 is
    # closed, so the attempt fails instantly on connection-refused —
    # never a real server, never a real credential, never a hang.
    # (smtp.invalid was tried first: it hangs ~10s per send on DNS
    # here, which stalls the server and times out later requests.
    # Empty values would make the server answer "skipped-no-smtp"/501
    # whenever the ambient admin_settings has no SMTP, as under B7.)
    env["SMTP_HOST"] = "127.0.0.1"
    env["SMTP_PORT"] = "9"
    env["SMTP_USER"] = "notify-test@shortsage.dev"
    env["SMTP_PASSWORD"] = "wrong-test-password"
    env["SHORTSAGE_NOTIFICATIONS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_ADMIN_DATA_DIR"] = str(tmp_api)
    # Test-only isolation (2026-11-26): the email-verification flag lives
    # in auth_methods (SHORTSAGE_AUTH_METHODS_DATA_DIR), NOT in the admin
    # store above. Without this the test server reads the LIVE
    # admin_settings.json, whose flag the referral fix flipped OFF — so
    # send-verification returns 200 "turned off", no token is minted, and
    # the three referral checks below fail. With the isolated dir the flag
    # defaults to ON (auth_methods.DEFAULTS), the live SMTP config (wrong
    # password) still drives the 502 path, and the token still lands in the
    # live verification_tokens.json that the checks below read.
    env["SHORTSAGE_AUTH_METHODS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SHORTSAGE_BETA_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_CREDITS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_PAYMENTS_DATA_DIR"] = str(tmp_api)
    # These three have no other override in this suite, so without
    # them the server follows the ambient env — under B7, env8001.sh
    # points them at data8001, while the checks + cleanup below read
    # the live files: the referral record leaks across runs (422 on
    # re-run) and the verification token is read from the wrong file.
    env["SHORTSAGE_EMAIL_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_REFERRALS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_DEVICES_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_PLANS_FILE"] = str(tmp_api / "plans.json")
    env["PAYMENTS_RAZORPAY_BASE_URL"] = FAKE_GW
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    # Cleanup for the referral test: the server's referrals.json +
    # verification_tokens.json + devices.json live in tmp_api (see the
    # SHORTSAGE_*_DATA_DIR overrides above), never in live backend/data/.
    # (.dev, not .test: the send-verification body is EmailStr and
    # pydantic rejects .test as a reserved special-use domain.)
    u_ref = "notify-referrer@shortsage.dev"
    u_referee = "notify-referee@shortsage.dev"
    used_token = {"token": None}

    def cleanup_live_referral():
        try:
            ref_path = tmp_api / "referrals.json"
            if ref_path.exists():
                store = json.loads(ref_path.read_text())
                store["records"] = [r for r in store.get("records", [])
                                    if r.get("referee_email") != u_referee]
                store.get("users", {}).pop(u_ref, None)
                codes = store.get("codes", {})
                for code in [c for c, e in codes.items() if e == u_ref]:
                    codes.pop(code, None)
                tmp_p = ref_path.with_suffix(".tmp")
                tmp_p.write_text(json.dumps(store, indent=2))
                os.replace(tmp_p, ref_path)
        except Exception as e:  # noqa: BLE001
            print(f"  (referral cleanup skipped: {e})")
        try:
            tok_path = tmp_api / "verification_tokens.json"
            if tok_path.exists() and used_token["token"]:
                tokens = json.loads(tok_path.read_text())
                tokens.pop(used_token["token"], None)
                tmp_p = tok_path.with_suffix(".tmp")
                tmp_p.write_text(json.dumps(tokens, indent=2))
                os.replace(tmp_p, tok_path)
        except Exception as e:  # noqa: BLE001
            print(f"  (token cleanup skipped: {e})")
        try:
            # The referee must also leave the verified list: since the
            # referral fix, an already-verified referee is paid at
            # apply time, so a leftover verified entry would make the
            # verify-email step find nothing left to pay.
            dev_path = tmp_api / "devices.json"
            if dev_path.exists():
                store = json.loads(dev_path.read_text())
                verified = store.get("verified_emails", [])
                if u_referee in verified:
                    store["verified_emails"] = [e for e in verified if e != u_referee]
                    tmp_p = dev_path.with_suffix(".tmp")
                    tmp_p.write_text(json.dumps(store, indent=2))
                    os.replace(tmp_p, dev_path)
        except Exception as e:  # noqa: BLE001
            print(f"  (devices cleanup skipped: {e})")

    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            code, _ = req("GET", "/api/health")
            if code == 200:
                break
            time.sleep(1)
        check("api-health-200", code == 200, f"code={code}")
        check("admin-login-cookie", admin_login())

        # ---- auth gates ----------------------------------------------------
        code, body = req("GET", "/api/notifications")
        check("api-notifications-no-id-401", code == 401, f"{code} {body}")
        code, body = req("GET", "/api/notifications/unread-count")
        check("api-unread-no-id-401", code == 401, f"{code} {body}")
        code, body = req("GET", "/api/admin/notifications")
        check("api-admin-notifications-no-token-401", code == 401, f"{code} {body}")
        code, body = req("GET", "/api/beta-features")
        check("api-beta-no-id-401", code == 401, f"{code} {body}")
        code, body = req("GET", "/api/admin/beta-features")
        check("api-admin-beta-no-token-401", code == 401, f"{code} {body}")
        code, body = req("POST", "/api/admin/notifications/broadcast",
                         {"audience": "all", "type": "update", "title": "x", "body": "y"})
        check("api-broadcast-no-token-401", code == 401, f"{code} {body}")

        # ---- known users: 2 free + 3 paid ---------------------------------
        u_a = "notify-a@shortsage.test"
        u_b = "notify-b@shortsage.test"
        u_p1 = "notify-paid1@shortsage.test"
        u_p2 = "notify-paid2@shortsage.test"
        u_p3 = "notify-paid3@shortsage.test"
        for u in (u_a, u_b):
            code, body = req("GET", "/api/billing/credits", email=u)
            check(f"api-setup-free-{u[:10]}", code == 200 and body.get("plan_slug") == "starter",
                  f"{code} {body}")
        check("api-reset-limits-plans", reset_limits())
        for u in (u_p1, u_p2, u_p3):
            code, body = req("POST", f"/api/admin/users/{u}/plan",
                             {"plan_slug": "creator", "billing": "monthly"}, headers=ADMIN)
            check(f"api-setup-paid-{u[:12]}", code == 200 and body.get("plan_slug") == "creator",
                  f"{code} {body}")
        # The plan-change hook fired for each of those admin plan sets.
        code, body = req("GET", "/api/notifications", email=u_p1)
        check("api-hook-plan-change", code == 200
              and any(n["type"] == "plan" and "Creator" in n["title"]
                      for n in body.get("notifications", [])), json.dumps(body)[:300])

        def inbox(email):
            code, body = req("GET", "/api/notifications", email=email)
            return body.get("notifications", []) if code == 200 else []

        def has_title(email, fragment, ntype=None):
            return any(fragment in n["title"] and (ntype is None or n["type"] == ntype)
                       for n in inbox(email))

        # ---- broadcast segments --------------------------------------------
        check("api-reset-limits-broadcast", reset_limits())
        code, body = req("POST", "/api/admin/notifications/broadcast",
                         {"audience": "all", "type": "update",
                          "title": "Release 0.7.0 is live", "body": "New things shipped.",
                          "link": "/dashboard"}, headers=ADMIN)
        check("api-broadcast-all-200", code == 200 and body.get("recipients", 0) >= 5,
              f"{code} {body}")
        check("api-broadcast-all-reaches-free", has_title(u_a, "Release 0.7.0 is live"))
        check("api-broadcast-all-reaches-paid", has_title(u_p1, "Release 0.7.0 is live"))
        row_a = next((n for n in inbox(u_a) if n["title"] == "Release 0.7.0 is live"), {})
        # The live SMTP config is broken (host+user set, wrong
        # password), so the honest status is "failed" — the in-app
        # notification still delivered, and it is never "sent".
        check("api-broadcast-email-failed-honest",
              row_a.get("email_status") == "failed", str(row_a))
        code, body = req("POST", "/api/admin/notifications/broadcast",
                         {"audience": "paid", "type": "update",
                          "title": "Paid-only update", "body": "For paid users."}, headers=ADMIN)
        check("api-broadcast-paid-200", code == 200, f"{code} {body}")
        check("api-broadcast-paid-reaches-paid",
              has_title(u_p1, "Paid-only update") and has_title(u_p3, "Paid-only update"))
        check("api-broadcast-paid-skips-free",
              not has_title(u_a, "Paid-only update") and not has_title(u_b, "Paid-only update"))
        code, body = req("POST", "/api/admin/notifications/broadcast",
                         {"audience": "free", "type": "terms",
                          "title": "Terms updated", "body": "Please read the new Terms.",
                          "link": "/terms"}, headers=ADMIN)
        check("api-broadcast-free-200", code == 200, f"{code} {body}")
        check("api-broadcast-free-reaches-free",
              has_title(u_a, "Terms updated") and has_title(u_b, "Terms updated"))
        check("api-broadcast-free-skips-paid", not has_title(u_p1, "Terms updated"))
        code, body = req("POST", "/api/admin/notifications/broadcast",
                         {"audience": u_b, "type": "update",
                          "title": "Just for you", "body": "One user only."}, headers=ADMIN)
        check("api-broadcast-one-email-200", code == 200 and body.get("recipients") == 1,
              f"{code} {body}")
        check("api-broadcast-one-email-only",
              has_title(u_b, "Just for you") and not has_title(u_a, "Just for you")
              and not has_title(u_p1, "Just for you"))
        code, body = req("POST", "/api/admin/notifications/broadcast",
                         {"audience": "bogus-segment", "type": "update",
                          "title": "x", "body": "y"}, headers=ADMIN)
        check("api-broadcast-bad-audience-422", code == 422, f"{code} {body}")
        code, body = req("POST", "/api/admin/notifications/broadcast",
                         {"audience": "all", "type": "update", "title": "", "body": "y"},
                         headers=ADMIN)
        check("api-broadcast-empty-title-422", code == 422, f"{code} {body}")

        # ---- read / unread isolation ---------------------------------------
        b_rows = inbox(u_b)
        b_id = next((n["id"] for n in b_rows if n["title"] == "Just for you"), "")
        code, body = req("POST", f"/api/notifications/{b_id}/read", email=u_a)
        check("api-read-other-user-404", code == 404, f"{code} {body}")
        code, body = req("GET", "/api/notifications/unread-count", email=u_a)
        unread_before = body.get("unread_count", -1)
        code, body = req("GET", "/api/notifications", email=u_a)
        first_unread = next((n for n in body.get("notifications", []) if not n["read"]), None)
        check("api-unread-count-positive", code == 200 and unread_before >= 1,
              f"{code} {body}")
        if first_unread:
            code, body = req("POST", f"/api/notifications/{first_unread['id']}/read", email=u_a)
            check("api-mark-read-200", code == 200, f"{code} {body}")
            code, body = req("GET", "/api/notifications/unread-count", email=u_a)
            check("api-unread-count-drops",
                  body.get("unread_count") == unread_before - 1, f"{body} before={unread_before}")
        code, body = req("POST", "/api/notifications/read-all", email=u_a)
        check("api-read-all-200", code == 200 and body.get("marked_read", -1) >= 0, f"{code} {body}")
        code, body = req("GET", "/api/notifications/unread-count", email=u_a)
        check("api-unread-count-zero", body.get("unread_count") == 0, f"{code} {body}")
        # u_b still has its own unread rows (read-all is per user).
        code, body = req("GET", "/api/notifications/unread-count", email=u_b)
        check("api-read-all-isolation", body.get("unread_count", 0) >= 1, f"{code} {body}")

        # ---- plan-change hook (dedicated user) ------------------------------
        u_plan = "notify-plan@shortsage.test"
        code, body = req("POST", f"/api/admin/users/{u_plan}/plan",
                         {"plan_slug": "studio-pro", "billing": "monthly"}, headers=ADMIN)
        check("api-hook-plan-set-200", code == 200, f"{code} {body}")
        check("api-hook-plan-notify",
              has_title(u_plan, "Studio Pro", "plan"), json.dumps(inbox(u_plan))[:300])
        code, body = req("POST", f"/api/admin/users/{u_plan}/cancel", headers=ADMIN)
        check("api-hook-plan-cancel-notify",
              code == 200 and has_title(u_plan, "Free", "plan"), f"{code} {body}")

        # ---- job-done hook: upload + analysis -------------------------------
        u_job = "notify-job@shortsage.test"
        code, up = req_file("/api/upload", {"plan_slug": "starter"},
                            "test_en.mp4", BACKEND / "tests" / "media" / "test_en.mp4", u_job)
        check("api-hook-job-upload-202", code == 202, f"{code} {up}")
        pid = (up.get("project") or {}).get("id", "")
        check("api-hook-job-project-ready", wait_project_ready(pid, u_job), pid)
        check("api-hook-job-upload-done-notify",
              any(n["type"] == "task" and "Video checked" in n["title"]
                  for n in inbox(u_job)), json.dumps(inbox(u_job))[:300])
        code, an = req("POST", f"/api/projects/{pid}/analyze", email=u_job)
        job = wait_job((an.get("job") or {}).get("id", ""), u_job, timeout=300)
        if job.get("status") == "failed" and "Transcription timed out" in (job.get("error") or ""):
            # Contended-VM flake, not an app bug: faster-whisper decode
            # exceeded the server's 120 s transcription budget while
            # other suites were running (the decode timeout itself
            # fired honestly — see the job error). The app says
            # "please retry", and the failed job's weekly reserve was
            # released, so retry once on exactly this error. (The
            # failed attempt also leaves an "Analysis complete failed"
            # notification; the check below still looks for the exact
            # "Analysis complete" title from the retry.)
            code, an = req("POST", f"/api/projects/{pid}/analyze", email=u_job)
            job = wait_job((an.get("job") or {}).get("id", ""), u_job, timeout=300)
        check("api-hook-job-analyze-done", job.get("status") == "done", json.dumps(job)[:300])
        task_notes = [n for n in inbox(u_job) if n["type"] == "task"]
        task_titles = [n["title"] for n in task_notes]
        check("api-hook-job-analyze-notify",
              len(task_notes) >= 2 and "Video checked" in task_titles
              and "Analysis complete" in task_titles,
              json.dumps(task_notes)[:400])

        # ---- payment + failure hooks (Razorpay, fake sandbox) --------------
        check("api-reset-limits-keys", reset_limits())
        code, body = req("PATCH", "/api/admin/payments/gateways/razorpay",
                         {"key_id": "rzp_test_id", "key_secret": "rzp_test_secret",
                          "webhook_secret": "whsec_test_razorpay"}, headers=ADMIN)
        check("api-hook-pay-set-keys", code == 200 and body.get("configured") is True,
              f"{code} {body}")

        def make_order(email):
            return req("POST", "/api/payments/order",
                       {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                       email=email)

        def rzp_webhook(order, payment_id, amount=79900):
            payload = {"event": "payment.captured",
                       "payload": {"payment": {"entity": {
                           "id": payment_id, "order_id": order["gateway_order_id"],
                           "amount": amount, "currency": "INR"}}}}
            raw = json.dumps(payload).encode()
            sig = hmac.new(b"whsec_test_razorpay", raw, hashlib.sha256).hexdigest()
            return req("POST", "/api/payments/webhook/razorpay", raw_body=raw,
                       headers={"X-Razorpay-Signature": sig}, ctype="application/json")

        u_pay = "notify-pay@shortsage.test"
        code, body = make_order(u_pay)
        check("api-hook-pay-order-201", code == 201, f"{code} {body}")
        pay_order = body["order"]
        code, body = rzp_webhook(pay_order, "pay_NT123")
        check("api-hook-pay-webhook-activated",
              code == 200 and body.get("activated") is True, f"{code} {body}")
        check("api-hook-pay-notify",
              has_title(u_pay, "Creator", "payment")
              and any("active" in n["title"].lower() for n in inbox(u_pay)
                      if n["type"] == "payment"), json.dumps(inbox(u_pay))[:300])
        # Tampered amount -> 422 AND a "payment failed" bell for the buyer.
        u_pay2 = "notify-pay2@shortsage.test"
        code, body = make_order(u_pay2)
        check("api-hook-pay-order2-201", code == 201, f"{code} {body}")
        code, body = rzp_webhook(body["order"], "pay_NT999", amount=100)
        check("api-hook-pay-tampered-422", code == 422, f"{code} {body}")
        check("api-hook-pay-failed-notify",
              has_title(u_pay2, "Payment failed", "payment"), json.dumps(inbox(u_pay2))[:300])
        code, body = req("GET", "/api/billing/subscription", email=u_pay2)
        check("api-hook-pay-tampered-no-activation",
              code == 200 and body.get("plan_slug") == "starter", f"{code} {body}")

        # ---- refund hook ----------------------------------------------------
        u_pay3 = "notify-pay3@shortsage.test"
        code, body = make_order(u_pay3)
        check("api-hook-refund-order-201", code == 201, f"{code} {body}")
        rf_order = body["order"]
        code, body = rzp_webhook(rf_order, "pay_NT321")
        check("api-hook-refund-activated", code == 200 and body.get("activated") is True,
              f"{code} {body}")
        code, body = req("POST", f"/api/admin/payments/orders/{rf_order['order_id']}/refund",
                         {"reason": "test refund"}, headers=ADMIN)
        check("api-hook-refund-200", code == 200 and body.get("refunded") is True,
              f"{code} {body}")
        check("api-hook-refund-notify-buyer",
              has_title(u_pay3, "refunded", "refund"), json.dumps(inbox(u_pay3))[:300])
        code, body = req("GET", "/api/admin/notifications", headers=ADMIN)
        admin_rows = body.get("notifications", []) if code == 200 else []
        check("api-hook-refund-notify-admin",
              any(n["type"] == "refund" and "Refund issued" in n["title"] for n in admin_rows),
              json.dumps(admin_rows)[:300])
        check("api-admin-inbox-separation",
              all(n["audience"] == "admin" for n in admin_rows)
              and not any("Release 0.7.0" in n["title"] for n in admin_rows),
              f"admin rows: {len(admin_rows)}")
        rf_row = next((n for n in inbox(u_pay3) if n["type"] == "refund"), {})
        check("api-hook-refund-email-failed-honest",
              rf_row.get("email_status") == "failed", str(rf_row))

        # ---- referral hook (real verify-email endpoint) ---------------------
        code, body = req("GET", "/api/referrals/me", email=u_ref)
        ref_code = body.get("code", "")
        check("api-hook-referral-code", code == 200 and len(ref_code) == 8, f"{code} {body}")
        code, body = req("POST", "/api/referrals/apply",
                         {"code": ref_code, "referee_email": u_referee}, email=u_referee)
        check("api-hook-referral-apply-200", code == 200, f"{code} {body}")
        # SMTP is "configured" (host+user set, wrong password) so the
        # endpoint attempts the send and 502s — but the token is still
        # minted server-side first (never returned), exactly as the
        # code documents. (Were SMTP unconfigured, this would be 501.)
        code, body = req("POST", "/api/auth/send-verification", {"email": u_referee})
        check("api-hook-referral-send-verification-502", code == 502, f"{code} {body}")
        tok_path = tmp_api / "verification_tokens.json"
        tokens = json.loads(tok_path.read_text()) if tok_path.exists() else {}
        token = next((t for t, v in tokens.items()
                      if v.get("email") == u_referee and not v.get("used")), "")
        used_token["token"] = token
        check("api-hook-referral-token-minted", bool(token))
        code, body = req("GET", f"/api/auth/verify-email?token={urllib.parse.quote(token)}")
        check("api-hook-referral-verify-200",
              code == 200 and "Referral reward" in str(body), f"{code} {body}")
        check("api-hook-referral-notify-referee",
              has_title(u_referee, "Referral reward", "referral"),
              json.dumps(inbox(u_referee))[:300])
        check("api-hook-referral-notify-referrer",
              has_title(u_ref, "Referral reward", "referral"), json.dumps(inbox(u_ref))[:300])

        # ---- beta API: rollout, release, validation -------------------------
        check("api-reset-limits-beta", reset_limits())
        code, body = req("POST", "/api/admin/beta-features",
                         {"name": "Live Watch preview", "description": "Test beta feature",
                          "enabled": True, "free_rollout_percent": 0,
                          "paid_rollout_percent": 100}, headers=ADMIN)
        check("api-beta-create-201", code == 201
              and body.get("feature", {}).get("status") == "beta", f"{code} {body}")
        feat = body.get("feature", {})
        fid = feat.get("id", "")
        code, body = req("GET", "/api/beta-features", email=u_p1)
        check("api-beta-paid-sees",
              code == 200 and any(f["id"] == fid for f in body.get("features", [])),
              f"{code} {body}")
        code, body = req("GET", "/api/beta-features", email=u_a)
        check("api-beta-free-0pct-hidden",
              code == 200 and not any(f["id"] == fid for f in body.get("features", [])),
              f"{code} {body}")
        # Creating enabled notifies ONLY the users who actually get it.
        check("api-beta-create-notifies-paid",
              has_title(u_p1, "Live Watch preview", "beta"), json.dumps(inbox(u_p1))[:300])
        check("api-beta-create-skips-free",
              not has_title(u_a, "Live Watch preview", "beta"))
        # Determinism through the API: same user, same answer, twice.
        code, b1 = req("GET", "/api/beta-features", email=u_a)
        code, b2 = req("GET", "/api/beta-features", email=u_a)
        check("api-beta-deterministic",
              b1.get("features") == b2.get("features"), f"{b1} vs {b2}")
        # Percentage oracle: 20 fresh free users at free 10% — the API
        # must match sha256(email|feature_id) mod 100 < 10 exactly.
        code, body = req("PATCH", f"/api/admin/beta-features/{fid}",
                         {"free_rollout_percent": 10}, headers=ADMIN)
        check("api-beta-patch-free-10", code == 200
              and body.get("feature", {}).get("free_rollout_percent") == 10, f"{code} {body}")
        oracle_ok = True
        oracle_detail = ""
        for i in range(20):
            e = f"beta-band{i:02d}@shortsage.test"
            req("GET", "/api/billing/credits", email=e)  # make known (free tier)
            bucket = int(hashlib.sha256(f"{e}|{fid}".encode()).hexdigest()[:8], 16) % 100
            code, body = req("GET", "/api/beta-features", email=e)
            seen = any(f["id"] == fid for f in body.get("features", []))
            if seen != (bucket < 10):
                oracle_ok = False
                oracle_detail = f"{e} bucket={bucket} seen={seen}"
                break
        check("api-beta-band-oracle", oracle_ok, oracle_detail)
        # Paid 0% -> paid users lose it (free 10% still applies to free).
        code, body = req("PATCH", f"/api/admin/beta-features/{fid}",
                         {"paid_rollout_percent": 0}, headers=ADMIN)
        check("api-beta-paid-0pct-api", code == 200, f"{code} {body}")
        code, body = req("GET", "/api/beta-features", email=u_p1)
        check("api-beta-paid-0pct-hidden",
              not any(f["id"] == fid for f in body.get("features", [])), f"{code} {body}")
        code, body = req("PATCH", f"/api/admin/beta-features/{fid}",
                         {"paid_rollout_percent": 100}, headers=ADMIN)
        check("api-beta-paid-restore", code == 200, f"{code} {body}")
        # Release to all: everyone gets it, status flips, badge off,
        # and every user is notified about the release.
        code, body = req("POST", f"/api/admin/beta-features/{fid}/release", headers=ADMIN)
        check("api-beta-release-200", code == 200
              and body.get("feature", {}).get("status") == "released"
              and body.get("feature", {}).get("free_rollout_percent") == 100
              and body.get("feature", {}).get("paid_rollout_percent") == 100, f"{code} {body}")
        code, body = req("GET", "/api/beta-features", email=u_a)
        rel_row = next((f for f in body.get("features", []) if f["id"] == fid), {})
        check("api-beta-release-free-sees",
              rel_row.get("status") == "released", f"{code} {body}")
        code, body = req("GET", "/api/beta-features", email=u_p1)
        check("api-beta-release-paid-sees",
              any(f["id"] == fid and f["status"] == "released"
                  for f in body.get("features", [])), f"{code} {body}")
        check("api-beta-release-notifies-all",
              has_title(u_a, "Live Watch preview", "update")
              and has_title(u_p1, "Live Watch preview", "update"))
        # Validation + 404s.
        code, body = req("POST", "/api/admin/beta-features",
                         {"name": "Bad", "free_rollout_percent": 101}, headers=ADMIN)
        check("api-beta-bad-percent-422", code == 422, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/beta-features/nope", {"enabled": True},
                         headers=ADMIN)
        check("api-beta-patch-unknown-404", code == 404, f"{code} {body}")
        code, body = req("POST", "/api/admin/beta-features/nope/release", headers=ADMIN)
        check("api-beta-release-unknown-404", code == 404, f"{code} {body}")
        code, body = req("DELETE", "/api/admin/beta-features/nope", headers=ADMIN)
        check("api-beta-delete-unknown-404", code == 404, f"{code} {body}")
        code, body = req("DELETE", f"/api/admin/beta-features/{fid}", headers=ADMIN)
        check("api-beta-delete-200", code == 200, f"{code} {body}")
        code, body = req("GET", "/api/admin/beta-features", headers=ADMIN)
        check("api-beta-registry-empty-after-delete",
              code == 200 and body.get("features") == [], f"{code} {body}")

        # ---- no upsell / no "subscribe to access early access" wording -----
        frontend = BACKEND.parent / "frontend" / "src"
        forbidden = ["subscribe to access early access",
                     "subscribe to shortsage to access",
                     "to access early access",
                     "upgrade to get early access"]
        checked_files = [
            frontend / "app" / "dashboard" / "upgrade" / "page.tsx",
            frontend / "app" / "handrika" / "beta-features" / "page.tsx",
            frontend / "components" / "Nav.tsx",
            frontend / "components" / "NotificationBell.tsx",
            frontend / "components" / "AdminShell.tsx",
        ]
        bad = []
        for path in checked_files:
            text = path.read_text().lower()
            for phrase in forbidden:
                if phrase in text:
                    bad.append(f"{path.name}: {phrase!r}")
        check("api-no-upsell-wording", not bad, "; ".join(bad))
    finally:
        proc.terminate()
        try:
            fake.shutdown()
        except Exception:
            pass
        cleanup_live_referral()
        shutil.rmtree(tmp_unit, ignore_errors=True)
        shutil.rmtree(tmp_api, ignore_errors=True)

    print(f"\n== test_notifications: {passed} passed, {failed} failed ==")
    if failures:
        print("FAILURES:")
        for name in failures:
            print(f"  - {name}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
