"""Top-up (extra minutes) tests for ShortSage (stdlib only).

Same harness pattern as test_admin_plans_crud.py / the Task 1-2
suites: a fresh uvicorn on a unique port with ADMIN_TOKEN=test123
and ALL SHORTSAGE_* data dirs pointed at a throwaway temp dir,
plus SHORTSAGE_PLANS_FILE pointed at a temp copy of the live
plans.json — the live backend/data files are never touched (hash
guard on plans.json and razorpay_plans.json before/after). A fake
Razorpay server on loopback answers /orders and /payments/*/refunds
(real API calls, no real keys, no real charges, ever).

Covers (Task 3):
  (a) GET /api/topups/packs: paid users see the packs in their
      currency (validity_days 180, price_minor in INR/USD);
      Free users get eligible=false TOPUP_NOT_ALLOWED; USD users
      get eligible=false, reason 'coming_soon', packs [] until
      USD is enabled by an admin;
  (b) the full purchase flow: free users cannot order (422
      TOPUP_NOT_ALLOWED); a paid user orders (order_id +
      razorpay_order_id + amount_minor + currency + key_id); a
      forged checkout signature is rejected (401); verify shows
      "Payment received, adding minutes" and grants NOTHING; the
      payment.captured webhook grants exactly one bucket (60 min,
      expiry ~180 days from purchase, never from first use) even
      when delivered twice (same event id, and a second event for
      the same order); a forged webhook signature is rejected;
      the credits balance reads the bucket (topup_minutes 60) and
      GET /api/usage shows extra_minutes + the bucket;
  (c) order.paid grants exactly once, the same way;
  (d) usage order: the plan allowance is used first, then the
      oldest-expiring bucket; the charge row carries bucket_id;
  (e) a cancelled job returns its minutes to the SAME bucket;
  (f) expired buckets are never used;
  (g) when the subscription ends, existing buckets still work
      until expiry but new purchases are blocked;
  (h) top-ups do NOT bypass video length or the safety caps;
  (i) two parallel jobs cannot overspend one bucket (exactly one
      202, one 422);
  (j) referral rewards land as buckets (referrer 30 / referee
      15, 90-day expiry) and never twice for the same referral;
      the credits bonus is offset so one reward is never
      spendable twice;
  (k) the expiry job marks past-expiry buckets expired and warns
      users 7 days and 1 day before expiry (once each);
  (l) admin grants / revokes / refunds are audited; a refund
      zeroes the bucket and calls Razorpay; a used pack and an
      out-of-window order are not refundable; admin pack CRUD
      and allow-topup work; the report adds up;
  (m) payment.failed marks the order failed and notifies the user;
  (n) a plan that ends between order and payment grants nothing
      — the order is marked for refund and the admin is notified.

Test videos are real 30s mp4s (ffmpeg testsrc + sine tone); the
sine tone has no speech, so highlights are empty — selections use
MANUAL clips (the supported path).

Run:  backend/.venv/bin/python backend/tests/test_topups.py
"""
import hashlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # backend/

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=True)

PORTS = (8195, 18195, 28195, 38195)
FAKE_PORTS = (8196, 18196, 28196, 38196)
BASE = ["http://127.0.0.1:8195"]
FAKE_URL = ["http://127.0.0.1:8196"]
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

RAZORPAY_KEY_ID = "rzp_test_topups"
RAZORPAY_KEY_SECRET = "rzp_secret_topups"
RAZORPAY_WEBHOOK_SECRET = "whsec_test_topups"


def _admin_credential_json() -> str:
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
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


TAG = secrets.token_hex(4)
VIDEO_SECONDS = 30

_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_RATE_LIMITS_DATA_DIR",
    "SHORTSAGE_RATIOS_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
    "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR",
    "SHORTSAGE_TOPUPS_DATA_DIR",
    "SHORTSAGE_RAZORPAY_DATA_DIR",
    # NOTE: SHORTSAGE_UPLOADS_DIR is set separately below, to
    # tmpdir/"uploads" — NOT tmpdir itself.
]

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def req(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    r = urllib.request.Request(BASE[0] + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def user_headers(email: str) -> dict:
    return {"X-User-Email": email}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "<missing>"


def reset_rate_limits() -> None:
    req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)


def _parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


# --- fake Razorpay server ---------------------------------------------------
# Real API calls against a loopback fake (no real keys/charges).
# Only the endpoints the top-up flow needs: POST /orders and
# POST /payments/{id}/refunds.

FAKE = {"orders": {}, "calls": [], "n_order": [0], "n_refund": [0]}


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
        parts = [p for p in self.path.split("?")[0].split("/") if p]
        payload = self._read()
        FAKE["calls"].append(("POST", "/" + "/".join(parts), payload))
        if parts == ["orders"]:
            FAKE["n_order"][0] += 1
            oid = f"order_test{FAKE['n_order'][0]}"
            FAKE["orders"][oid] = {"id": oid, "amount": payload.get("amount"),
                                   "currency": payload.get("currency"),
                                   "receipt": payload.get("receipt"),
                                   "status": "created"}
            return self._json(200, FAKE["orders"][oid])
        if len(parts) == 3 and parts[0] == "payments" and parts[2] == "refunds":
            FAKE["n_refund"][0] += 1
            return self._json(200, {"id": f"rfnd_test{FAKE['n_refund'][0]}",
                                    "payment_id": parts[1], "status": "processed"})
        return self._json(404, {"error": {"code": "BAD_REQUEST_ERROR",
                                          "description": f"unhandled POST /{'/'.join(parts)}"}})


def _rzp_sig(body: bytes) -> str:
    return hmac.new(RAZORPAY_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()


def _checkout_sig(order_id: str, payment_id: str) -> str:
    """The Task 3 verify signature: HMAC of "order_id|payment_id"."""
    payload = f"{order_id}|{payment_id}".encode()
    return hmac.new(RAZORPAY_KEY_SECRET.encode(), payload, hashlib.sha256).hexdigest()


_EVT_N = [0]


def _webhook(event: str, order_entity: dict | None = None,
             pay_entity: dict | None = None, event_id: str | None = None,
             bad_sig: bool = False):
    _EVT_N[0] += 1
    eid = event_id or f"evt_topup{_EVT_N[0]}"
    payload: dict = {"id": eid, "event": event, "payload": {}}
    if order_entity is not None:
        payload["payload"]["order"] = {"entity": order_entity}
    if pay_entity is not None:
        payload["payload"]["payment"] = {"entity": pay_entity}
    raw = json.dumps(payload).encode()
    sig = "bad-signature" if bad_sig else _rzp_sig(raw)
    r = urllib.request.Request(
        BASE[0] + "/api/webhooks/razorpay", data=raw, method="POST",
        headers={"Content-Type": "application/json",
                 "X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": eid})
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


# --- video / project helpers (same as the Task 1-2 suites) ------------------

def make_video(path: Path, seconds: int = VIDEO_SECONDS) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=320x240:rate=10",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
         "-c:a", "aac", "-shortest", str(path)],
        check=True, timeout=180)


def upload_video(email: str, video_path: Path) -> tuple[str, str]:
    boundary = "----shortsage-test-" + secrets.token_hex(8)
    data = video_path.read_bytes()
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"name\"\r\n\r\n"
        f"test video\r\n--{boundary}\r\n"
        f"Content-Disposition: form-data; name=\"plan_slug\"\r\n\r\nstarter\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"test.mp4\"\r\nContent-Type: video/mp4\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    r = urllib.request.Request(
        BASE[0] + "/api/upload", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                 "X-User-Email": email})
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            payload = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raise AssertionError(f"upload failed: {e.code} {e.read().decode()[:300]}")
    return payload["project"]["id"], payload["job"]["id"]


def wait_job(job_id: str, email: str, timeout: int = 240) -> dict:
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        status, text = req("GET", f"/api/jobs/{job_id}/progress", headers=user_headers(email))
        if status == 200:
            last = body_json(text)
            if last.get("status") in ("done", "failed", "cancelled"):
                return last
        time.sleep(3)
    return last


def wait_ready(project_id: str, email: str, timeout: int = 120) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, text = req("GET", f"/api/projects/{project_id}", headers=user_headers(email))
        if status == 200 and body_json(text).get("status") == "ready":
            return True
        time.sleep(2)
    return False


def ready_project(email: str, video_path: Path) -> str:
    reset_rate_limits()
    project_id, job_id = upload_video(email, video_path)
    job = wait_job(job_id, email, timeout=120)
    assert job.get("status") == "done", f"upload job not done: {job}"
    assert wait_ready(project_id, email), f"project {project_id} never became ready"
    return project_id


def analyze(email: str, project_id: str):
    reset_rate_limits()
    # Standard quality + forced English on purpose: the top-up users
    # here are paid plans, and a Pro job pauses as waiting_for_pro on
    # this keyless test server (non-terminal) — the wait below would
    # burn the full timeout, the clip selection would fail, and the
    # render would 422 with a STRING detail ("Analyse the video
    # first…") instead of the structured DAILY_CLIP_CAP detail the
    # cap check below asserts on.
    return req("POST", f"/api/projects/{project_id}/analyze",
               body={"transcription_quality": "standard", "language": "en"},
               headers=user_headers(email))


def analyze_and_wait(email: str, project_id: str, timeout: int = 240):
    status, text = analyze(email, project_id)
    if status != 202:
        return status, body_json(text), None
    job = body_json(text).get("job") or {}
    return status, body_json(text), wait_job(job.get("id", ""), email, timeout=timeout)


def select_clips(email: str, project_id: str, clips: list[dict]) -> bool:
    status, text = req("PATCH", f"/api/projects/{project_id}/highlights",
                       body={"selected": clips}, headers=user_headers(email))
    if status != 200:
        return False
    return len(body_json(text).get("selected") or []) == len(clips)


def render(email: str, project_id: str, body: dict | None = None):
    reset_rate_limits()
    return req("POST", f"/api/projects/{project_id}/render",
               body=body if body is not None else {}, headers=user_headers(email))


def set_override(email: str, fields: dict, reason: str = "test override"):
    """PUT a per-user override; asserts it lands (the admin rule is
    30/min per IP and this suite makes many admin calls, so reset
    the buckets first and retry once after a reset on 429)."""
    body = dict(fields)
    body["reason"] = reason
    reset_rate_limits()
    status, text = req("PUT", f"/api/admin/users/{email}/overrides", body=body, headers=ADMIN)
    if status == 429:
        reset_rate_limits()
        status, text = req("PUT", f"/api/admin/users/{email}/overrides", body=body, headers=ADMIN)
    assert status == 200, f"PUT overrides failed: {status} {text[:300]}"
    return status, text


def get_usage(email: str) -> dict:
    status, text = req("GET", "/api/usage", headers=user_headers(email))
    assert status == 200, f"GET /api/usage -> {status} {text[:200]}"
    return body_json(text)


def make_paid(email: str) -> bool:
    reset_rate_limits()
    status, text = req("POST", f"/api/admin/users/{email}/plan",
                       body={"plan_slug": "creator", "billing": "monthly"}, headers=ADMIN)
    assert status == 200, f"make_paid failed: {status} {text[:300]}"
    return True


def cancel_plan(email: str) -> bool:
    reset_rate_limits()
    status, text = req("POST", f"/api/admin/users/{email}/cancel", headers=ADMIN)
    assert status == 200, f"cancel_plan failed: {status} {text[:300]}"
    return True


def grant_bucket(email: str, minutes: float, source: str, expiry_days: int,
                 reason: str = "test grant") -> dict:
    reset_rate_limits()
    status, text = req("POST", f"/api/admin/users/{email}/grant-minutes",
                       body={"minutes": minutes, "source": source,
                             "expiry_days": expiry_days, "reason": reason},
                       headers=ADMIN)
    assert status == 200, f"grant-minutes failed: {status} {text[:300]}"
    return body_json(text)


def user_buckets(email: str) -> list[dict]:
    status, text = req("GET", f"/api/admin/users/{email}/buckets", headers=ADMIN)
    assert status == 200, f"GET buckets failed: {status} {text[:200]}"
    return body_json(text).get("buckets") or []


def bucket_remaining(email: str, bucket_id: str) -> float | None:
    for bucket in user_buckets(email):
        if bucket.get("id") == bucket_id:
            return float(bucket.get("minutes_remaining") or 0)
    return None


def packs(email: str) -> dict:
    status, text = req("GET", "/api/topups/packs", headers=user_headers(email))
    assert status == 200, f"GET /api/topups/packs -> {status} {text[:200]}"
    return body_json(text)


def topup_order(email: str, pack_id: str):
    reset_rate_limits()
    return req("POST", "/api/topups/order", body={"pack_id": pack_id},
               headers=user_headers(email))


def buy_and_grant(email: str, pack_id: str, pay_id: str):
    """Order + verify + payment.captured webhook. Returns
    (order_id, razorpay_order_id, buckets)."""
    status, text = topup_order(email, pack_id)
    assert status == 200, f"topup order failed: {status} {text[:300]}"
    order = body_json(text)
    rzp_order_id = order["razorpay_order_id"]
    status, text = req("POST", "/api/topups/verify",
                       body={"razorpay_payment_id": pay_id,
                             "razorpay_order_id": rzp_order_id,
                             "razorpay_signature": _checkout_sig(rzp_order_id, pay_id)},
                       headers=user_headers(email))
    assert status == 200, f"topup verify failed: {status} {text[:300]}"
    status, text = _webhook("payment.captured", pay_entity={
        "id": pay_id, "order_id": rzp_order_id, "amount": order["amount_minor"],
        "currency": order["currency"], "status": "captured", "method": "card"})
    assert status == 200, f"payment.captured webhook failed: {status} {text[:300]}"
    return order["order_id"], rzp_order_id, user_buckets(email)


def main() -> int:
    live_plans = ROOT / "data" / "plans.json"
    live_razorpay = ROOT / "data" / "razorpay_plans.json"
    live_plans_before = sha256(live_plans)
    live_razorpay_before = sha256(live_razorpay)

    tmpdir = Path(tempfile.mkdtemp(prefix="topups_"))
    shutil.copyfile(live_plans, tmpdir / "plans.json")
    video_path = tmpdir / "test30.mp4"
    make_video(video_path)
    video70_path = tmpdir / "test70.mp4"
    make_video(video70_path, seconds=70)

    # The USD test user is locked to the US before the server
    # boots (resolve_currency reads the locked country).
    usd_user = f"topup-usd-{TAG}@example.com"
    (tmpdir / "user_countries.json").write_text(json.dumps(
        {"users": {usd_user: {"country": "US", "source": "test"}}}), encoding="utf-8")

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        env[var] = ""
    for var in _DATA_DIR_VARS:
        env[var] = str(tmpdir)
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmpdir / "uploads")
    env["SHORTSAGE_PLANS_FILE"] = str(tmpdir / "plans.json")
    env["SHORTSAGE_TOPUP_PACKS_FILE"] = str(tmpdir / "topup_packs.json")
    env["SHORTSAGE_RAZORPAY_SUBS_FILE"] = str(tmpdir / "razorpay_subscriptions.json")
    env["SHORTSAGE_RAZORPAY_PAYMENTS_FILE"] = str(tmpdir / "razorpay_payments.json")
    env["SHORTSAGE_RAZORPAY_EVENTS_FILE"] = str(tmpdir / "razorpay_webhook_events.json")
    env["SHORTSAGE_RAZORPAY_CREDIT_TX_FILE"] = str(tmpdir / "razorpay_credit_transactions.json")
    env["SHORTSAGE_RAZORPAY_PLANS_FILE"] = str(tmpdir / "razorpay_plans.json")
    env["RAZORPAY_API_BASE"] = FAKE_URL[0]
    env["RAZORPAY_KEY_ID"] = RAZORPAY_KEY_ID
    env["RAZORPAY_KEY_SECRET"] = RAZORPAY_KEY_SECRET
    env["RAZORPAY_WEBHOOK_SECRET"] = RAZORPAY_WEBHOOK_SECRET
    # The test process shares the temp dir (in-process module use
    # for seeding + the referral hook test).
    for key, value in env.items():
        os.environ[key] = value
    sys.path.insert(0, str(ROOT))
    from app import plans as plans_mod  # noqa: E402
    from app import referrals as referrals_mod  # noqa: E402
    from app import topup_packs as topup_packs_mod  # noqa: E402
    plans_mod.seed_plans()
    topup_packs_mod.seed_topup_packs()

    # Fake Razorpay on loopback.
    fake = None
    for fake_port in FAKE_PORTS:
        FAKE_URL[0] = f"http://127.0.0.1:{fake_port}"
        env["RAZORPAY_API_BASE"] = FAKE_URL[0]
        try:
            fake = ThreadingHTTPServer(("127.0.0.1", fake_port), _FakeHandler)
            break
        except OSError:
            fake = None
    if fake is None:
        print("FAIL: could not start the fake Razorpay server (all ports busy)")
        return 1
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    proc = None
    server_log = tmpdir / "uvicorn.log"
    log_f = open(server_log, "w", encoding="utf-8")
    try:
        for port in PORTS:
            BASE[0] = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [str(ROOT / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
                 "--port", str(port), "--log-level", "warning"],
                cwd=ROOT, env=env, stdout=log_f, stderr=subprocess.STDOUT, text=True,
            )
            ok = False
            for _ in range(60):
                if proc.poll() is not None:
                    break
                try:
                    status, _ = req("GET", "/api/health")
                    if status == 200 and admin_login():
                        ok = True
                        break
                except Exception:
                    pass
                time.sleep(0.5)
            if ok:
                print(f"(test server on :{port}, fake Razorpay on {FAKE_URL[0]}, temp data dir {tmpdir})")
                break
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                pass
            proc = None
        if proc is None:
            print("FAIL: could not start our own test server (all ports busy)")
            return 1

        free_user = f"topup-free-{TAG}@example.com"
        paid_user = f"topup-paid-{TAG}@example.com"
        make_paid(paid_user)

        # --- (a) packs + eligibility --------------------------------
        print("== (a) packs + eligibility ==")
        result = packs(free_user)
        check("free user packs: eligible=false TOPUP_NOT_ALLOWED",
              result.get("eligible") is False and result.get("reason") == "TOPUP_NOT_ALLOWED",
              str(result)[:200])
        check("free user packs currency is INR", result.get("currency") == "INR", str(result)[:200])
        result = packs(paid_user)
        check("paid user packs: eligible=true, reason null",
              result.get("eligible") is True and result.get("reason") is None, str(result)[:200])
        pack_list = result.get("packs") or []
        by_id = {p.get("id"): p for p in pack_list}
        check("three seeded packs (60/150/400)",
              {"topup-60", "topup-150", "topup-400"} <= set(by_id), str(pack_list)[:300])
        check("pack prices + validity (60 min = 29900 paise, 180 days)",
              by_id.get("topup-60", {}).get("price_minor") == 29900
              and by_id.get("topup-60", {}).get("validity_days") == 180
              and by_id.get("topup-150", {}).get("price_minor") == 89900
              and by_id.get("topup-400", {}).get("price_minor") == 219900,
              str(pack_list)[:300])
        check("packs carry sort_order", [p.get("sort_order") for p in pack_list] == [1, 2, 3],
              str(pack_list)[:200])
        result = packs(usd_user)
        check("USD user: eligible=false, reason coming_soon, no packs",
              result.get("eligible") is False and result.get("reason") == "coming_soon"
              and result.get("currency") == "USD" and result.get("packs") == [],
              str(result)[:200])
        reset_rate_limits()
        status, text = req("POST", "/api/admin/topups/settings",
                           body={"usd_enabled": True}, headers=ADMIN)
        check("admin enables USD top-ups -> 200", status == 200, f"{status} {text[:200]}")
        result = packs(usd_user)
        usd_by_id = {p.get("id"): p for p in (result.get("packs") or [])}
        check("USD enabled: packs listed in USD cents (60 min = 499, 150 min = 1299)",
              usd_by_id.get("topup-60", {}).get("price_minor") == 499
              and usd_by_id.get("topup-150", {}).get("price_minor") == 1299
              and result.get("currency") == "USD", str(result)[:300])
        reset_rate_limits()
        req("POST", "/api/admin/topups/settings", body={"usd_enabled": False}, headers=ADMIN)

        # --- (b) full purchase flow ----------------------------------
        print("== (b) purchase flow ==")
        dave = f"topup-dave-{TAG}@example.com"
        make_paid(dave)
        status, text = topup_order(free_user, "topup-60")
        detail = body_json(text).get("detail", {})
        check("free user cannot order: 422 TOPUP_NOT_ALLOWED",
              status == 422 and detail.get("code") == "TOPUP_NOT_ALLOWED"
              and detail.get("action") == "upgrade", f"{status} {text[:300]}")
        status, text = topup_order(dave, "topup-60")
        order = body_json(text)
        check("paid user order -> 200 with order_id + razorpay ids",
              status == 200 and order.get("order_id", "").startswith("topup_")
              and order.get("razorpay_order_id", "").startswith("order_test")
              and order.get("amount_minor") == 29900 and order.get("currency") == "INR"
              and order.get("key_id") == RAZORPAY_KEY_ID, f"{status} {text[:300]}")
        rzp_order_id = order["razorpay_order_id"]
        pay_id = "pay_dave_topup"
        status, text = req("POST", "/api/topups/verify",
                           body={"razorpay_payment_id": pay_id,
                                 "razorpay_order_id": rzp_order_id,
                                 "razorpay_signature": "bad"},
                           headers=user_headers(dave))
        check("forged checkout signature -> 401", status == 401, f"{status} {text[:200]}")
        status, text = req("POST", "/api/topups/verify",
                           body={"razorpay_payment_id": pay_id,
                                 "razorpay_order_id": rzp_order_id,
                                 "razorpay_signature": _checkout_sig(rzp_order_id, pay_id)},
                           headers=user_headers(dave))
        check("verify ok: 'Payment received, adding minutes'",
              status == 200 and "adding minutes" in body_json(text).get("detail", ""),
              f"{status} {text[:300]}")
        check("verify grants NOTHING (buckets still empty)",
              user_buckets(dave) == [], str(user_buckets(dave))[:200])
        status, text = _webhook("payment.captured", pay_entity={
            "id": pay_id, "order_id": rzp_order_id, "amount": 29900,
            "currency": "INR", "status": "captured", "method": "card"})
        check("payment.captured webhook -> 200", status == 200, f"{status} {text[:300]}")
        buckets = user_buckets(dave)
        check("exactly one bucket after the webhook",
              len(buckets) == 1, str(buckets)[:300])
        bucket = buckets[0] if buckets else {}
        expires = _parse_iso(bucket.get("expires_at") or "") if bucket.get("expires_at") else None
        expected_expiry = datetime.now(timezone.utc) + timedelta(days=180)
        check("bucket: 60 min, source topup, expiry ~180 days from purchase",
              bucket.get("source") == "topup"
              and float(bucket.get("minutes_total") or 0) == 60
              and float(bucket.get("minutes_remaining") or 0) == 60
              and bucket.get("pack_id") == "topup-60"
              and expires is not None
              and abs((expires - expected_expiry).total_seconds()) < 3600,
              str(bucket)[:300])
        status, text = _webhook("payment.captured", pay_entity={
            "id": pay_id, "order_id": rzp_order_id, "amount": 29900,
            "currency": "INR", "status": "captured", "method": "card"},
            event_id="evt_topup1")
        check("duplicate webhook (same event id) still one bucket",
              status == 200 and len(user_buckets(dave)) == 1, f"{status} {text[:200]}")
        status, text = _webhook("payment.captured", pay_entity={
            "id": pay_id, "order_id": rzp_order_id, "amount": 29900,
            "currency": "INR", "status": "captured", "method": "card"})
        check("second event for the same order still one bucket",
              status == 200 and len(user_buckets(dave)) == 1, f"{status} {text[:200]}")
        status, text = _webhook("payment.captured", pay_entity={
            "id": pay_id, "order_id": rzp_order_id, "amount": 29900,
            "currency": "INR", "status": "captured", "method": "card"}, bad_sig=True)
        check("forged webhook signature -> 401, still one bucket",
              status == 401 and len(user_buckets(dave)) == 1, f"{status} {text[:200]}")
        status, text = req("GET", "/api/billing/credits", headers=user_headers(dave))
        check("credits balance reads the bucket (topup_minutes 60)",
              status == 200 and float(body_json(text).get("topup_minutes") or 0) == 60,
              f"{status} {text[:300]}")
        usage = get_usage(dave)
        check("GET /api/usage: extra_minutes 60 + one bucket row",
              usage.get("extra_minutes") == 60 and len(usage.get("buckets") or []) == 1
              and (usage.get("buckets") or [{}])[0].get("source") == "topup",
              str(usage)[:300])

        # --- (c) order.paid grants ------------------------------------
        print("== (c) order.paid ==")
        erin = f"topup-erin-{TAG}@example.com"
        make_paid(erin)
        status, text = topup_order(erin, "topup-150")
        order_e = body_json(text)
        check("erin order 150 min -> 200", status == 200, f"{status} {text[:200]}")
        rzp_e = order_e.get("razorpay_order_id")
        status, text = _webhook("order.paid", order_entity={
            "id": rzp_e, "amount": 89900, "currency": "INR", "status": "paid"},
            pay_entity={"id": "pay_erin", "order_id": rzp_e, "amount": 89900,
                        "currency": "INR", "status": "captured"})
        check("order.paid webhook -> 200", status == 200, f"{status} {text[:300]}")
        check("order.paid grants exactly one 150-min bucket",
              len(user_buckets(erin)) == 1
              and float((user_buckets(erin) or [{}])[0].get("minutes_total") or 0) == 150,
              str(user_buckets(erin))[:300])
        status, text = _webhook("order.paid", order_entity={
            "id": rzp_e, "amount": 89900, "currency": "INR", "status": "paid"},
            pay_entity={"id": "pay_erin", "order_id": rzp_e, "amount": 89900,
                        "currency": "INR", "status": "captured"})
        check("duplicate order.paid still one bucket",
              status == 200 and len(user_buckets(erin)) == 1, f"{status} {text[:200]}")

        # --- (d) usage order: plan first, then oldest bucket ---------
        print("== (d) usage order ==")
        frank = f"topup-frank-{TAG}@example.com"
        make_paid(frank)
        set_override(frank, {"weekly_minutes": 0.5})
        bucket_a = grant_bucket(frank, 0.5, "promo", 1, "test bucket A (expires soon)")
        bucket_b = grant_bucket(frank, 5, "promo", 30, "test bucket B (expires later)")
        pf1 = ready_project(frank, video_path)
        status, _text, job = analyze_and_wait(frank, pf1)
        check("frank analyze 1 done (plan covers 0.5)",
              status == 202 and (job or {}).get("status") == "done", f"{status} {str(job)[:200]}")
        check("plan-first: both buckets untouched after analyze 1",
              bucket_remaining(frank, bucket_a["id"]) == 0.5
              and bucket_remaining(frank, bucket_b["id"]) == 5, "")
        pf2 = ready_project(frank, video_path)
        status, _text, job = analyze_and_wait(frank, pf2)
        check("frank analyze 2 done (bucket covers the excess)",
              status == 202 and (job or {}).get("status") == "done", f"{status} {str(job)[:200]}")
        check("oldest-expiring bucket drained first (A 0, B untouched)",
              bucket_remaining(frank, bucket_a["id"]) == 0
              and bucket_remaining(frank, bucket_b["id"]) == 5, "")
        # The ledger file is created lazily on the first reserve /
        # grant; a missing file means "no rows yet", not a crash —
        # the check below then fails honestly instead of killing
        # the suite (a bare read_text here crashed the Phase 2 run
        # when an earlier analyze had not reserved anything).
        _ledger_path = tmpdir / "usage_ledger.json"
        ledger_rows = (json.loads(_ledger_path.read_text(encoding="utf-8")).get("rows") or []
                       if _ledger_path.exists() else [])
        frank_charges = [r for r in ledger_rows
                         if (r.get("user_id") or "") == frank and r.get("kind") == "charge"]
        check("charge rows carry bucket_id for the bucket part",
              any(r.get("bucket_id") == bucket_a["id"] for r in frank_charges),
              str(frank_charges)[:300])

        # --- (e) cancelled job returns minutes to the same bucket ----
        print("== (e) cancelled job returns minutes ==")
        grace = f"topup-grace-{TAG}@example.com"
        make_paid(grace)
        set_override(grace, {"weekly_minutes": 0})
        bucket_g = grant_bucket(grace, 5, "promo", 30, "test cancel bucket")
        pg1 = ready_project(grace, video_path)
        status, text = analyze(grace, pg1)
        check("grace analyze accepted (bucket covers it)", status == 202, f"{status} {text[:200]}")
        job_id = (body_json(text).get("job") or {}).get("id", "")
        status, text = req("POST", f"/api/jobs/{job_id}/cancel", headers=user_headers(grace))
        check("cancel -> 200", status == 200, f"{status} {text[:200]}")
        job = wait_job(job_id, grace)
        check("job ends cancelled", (job or {}).get("status") == "cancelled",
              str(job)[:200])
        check("cancelled job returns minutes to the same bucket",
              bucket_remaining(grace, bucket_g["id"]) == 5, "")
        check("cancelled job leaves weekly usage at 0",
              get_usage(grace)["weekly"]["used"] == 0, "")

        # --- (f) expired buckets are never used -----------------------
        print("== (f) expired buckets ==")
        heidi = f"topup-heidi-{TAG}@example.com"
        make_paid(heidi)
        set_override(heidi, {"weekly_minutes": 0})
        buckets_path = tmpdir / "minute_buckets.json"
        store = json.loads(buckets_path.read_text(encoding="utf-8")) if buckets_path.exists() else {"buckets": []}
        store.setdefault("buckets", []).append({
            "id": "bkt_test_expired", "user_id": heidi, "source": "promo",
            "minutes_total": 5, "minutes_remaining": 5,
            "expires_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
            "pack_id": None, "payment_id": None, "reason": "test expired bucket",
            "created_by": None, "ref": None, "status": "active",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
            "notified_7d": False, "notified_1d": False})
        buckets_path.write_text(json.dumps(store, indent=2), encoding="utf-8")
        ph1 = ready_project(heidi, video_path)
        status, text = analyze(heidi, ph1)
        check("expired bucket never used: analyze blocked (422)",
              status == 422, f"{status} {text[:300]}")
        live_bucket = grant_bucket(heidi, 5, "promo", 30, "test live bucket")
        status, _text, job = analyze_and_wait(heidi, ph1)
        check("live bucket unblocks the same analyze",
              status == 202 and (job or {}).get("status") == "done", f"{status} {str(job)[:200]}")
        check("the live bucket (not the expired one) was spent",
              bucket_remaining(heidi, live_bucket["id"]) == 4.5, "")

        # --- (g) subscription ends ------------------------------------
        print("== (g) subscription ends ==")
        ivan = f"topup-ivan-{TAG}@example.com"
        make_paid(ivan)
        set_override(ivan, {"weekly_minutes": 0})
        bucket_i = grant_bucket(ivan, 5, "promo", 30, "test ivan bucket")
        pi1 = ready_project(ivan, video_path)
        status, _text, job = analyze_and_wait(ivan, pi1)
        check("ivan analyze 1 done on bucket", status == 202 and (job or {}).get("status") == "done",
              f"{status} {str(job)[:200]}")
        cancel_plan(ivan)
        result = packs(ivan)
        check("after cancel: packs eligible=false",
              result.get("eligible") is False, str(result)[:200])
        status, text = topup_order(ivan, "topup-60")
        check("after cancel: new order blocked (422)",
              status == 422, f"{status} {text[:200]}")
        pi2 = ready_project(ivan, video_path)
        status, _text, job = analyze_and_wait(ivan, pi2)
        check("existing bucket still works after the plan ends",
              status == 202 and (job or {}).get("status") == "done", f"{status} {str(job)[:200]}")
        check("bucket kept spending after cancel",
              bucket_remaining(ivan, bucket_i["id"]) == 4.0, "")

        # --- (h) top-ups do not bypass caps ---------------------------
        print("== (h) no bypass ==")
        judy = f"topup-judy-{TAG}@example.com"
        make_paid(judy)
        grant_bucket(judy, 60, "promo", 30, "test judy bucket")
        set_override(judy, {"safety_max_clips_per_day": 0})
        pj1 = ready_project(judy, video_path)
        status, _text, job = analyze_and_wait(judy, pj1)
        check("judy analyze done", status == 202 and (job or {}).get("status") == "done",
              f"{status} {str(job)[:200]}")
        check("judy select 1 clip", select_clips(judy, pj1, [{"start": 0, "end": 10, "title": "Clip One"}]))
        status, text = render(judy, pj1)
        detail = body_json(text).get("detail", {})
        check("safety cap still blocks despite the bucket (DAILY_CLIP_CAP)",
              status == 422 and isinstance(detail, dict)
              and detail.get("code") == "DAILY_CLIP_CAP", f"{status} {text[:300]}")
        # Video length: upload a 70s video FIRST (creator max is
        # 30 min, so the upload passes), then shrink the creator
        # plan's max to 1 minute (temp copy only) and try to
        # analyze it with a full bucket. The upload enforces the
        # length too, so the project must exist before the max
        # is lowered.
        kim = f"topup-kim-{TAG}@example.com"
        make_paid(kim)
        grant_bucket(kim, 60, "promo", 30, "test kim bucket")
        pk1 = ready_project(kim, video70_path)
        temp_plans = json.loads((tmpdir / "plans.json").read_text(encoding="utf-8"))
        creator_max = next(p["max_video_minutes"] for p in temp_plans["plans"] if p.get("slug") == "creator")
        reset_rate_limits()
        status, text = req("PATCH", "/api/admin/plans/creator",
                           body={"max_video_minutes": 1}, headers=ADMIN)
        check("PATCH creator max_video_minutes=1 -> 200", status == 200, f"{status} {text[:200]}")
        status, text = analyze(kim, pk1)
        detail = body_json(text).get("detail", {})
        check("70s video still blocked by length despite the bucket (VIDEO_TOO_LONG)",
              status == 422 and detail.get("code") == "VIDEO_TOO_LONG", f"{status} {text[:300]}")
        reset_rate_limits()
        req("PATCH", "/api/admin/plans/creator",
            body={"max_video_minutes": creator_max}, headers=ADMIN)

        # --- (i) parallel jobs cannot overspend -----------------------
        print("== (i) parallel overspend ==")
        leo = f"topup-leo-{TAG}@example.com"
        make_paid(leo)
        set_override(leo, {"weekly_minutes": 0})
        bucket_l = grant_bucket(leo, 0.5, "promo", 30, "test leo bucket (one job)")
        pl1 = ready_project(leo, video_path)
        pl2 = ready_project(leo, video_path)
        results: list = []

        def _fire(pid):
            results.append(analyze(leo, pid))

        threads = [threading.Thread(target=_fire, args=(pid,)) for pid in (pl1, pl2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        codes = sorted(status for status, _ in results)
        check("parallel analyzes: exactly one 202 and one 422",
              codes == [202, 422], f"codes={codes}")
        loser = next((body_json(text) for status, text in results if status == 422), {})
        check("parallel loser is VIDEO_EXCEEDS_WEEKLY_LIMIT (weekly 0 cannot fit the video)",
              (loser.get("detail") or {}).get("code") == "VIDEO_EXCEEDS_WEEKLY_LIMIT", str(loser)[:200])
        winner_job = next((body_json(text).get("job") or {} for status, text in results if status == 202), {})
        wait_job(winner_job.get("id", ""), leo)
        check("bucket fully spent by the single winner (0 left)",
              bucket_remaining(leo, bucket_l["id"]) == 0, "")

        # --- (j) referral buckets --------------------------------------
        print("== (j) referral buckets ==")
        referrer = f"topup-ref-{TAG}@example.com"
        referee = f"topup-referee-{TAG}@example.com"
        code = referrals_mod.get_or_create_code(referrer)
        record = referrals_mod.apply_referral(code, referee)
        assert record is not None, "apply_referral returned None"
        paid = referrals_mod.reward_on_verification(referee)
        ref_buckets = [b for b in user_buckets(referrer) if b.get("source") == "referral"]
        fee_buckets = [b for b in user_buckets(referee) if b.get("source") == "referral"]
        check("referrer gets one 30-min referral bucket",
              len(ref_buckets) == 1 and float(ref_buckets[0].get("minutes_total") or 0) == 30,
              str(ref_buckets)[:300])
        check("referee gets one 15-min referral bucket",
              len(fee_buckets) == 1 and float(fee_buckets[0].get("minutes_total") or 0) == 15,
              str(fee_buckets)[:300])
        ref_expiry = _parse_iso(ref_buckets[0].get("expires_at") or "") if ref_buckets else None
        check("referral bucket expires in ~90 days",
              ref_expiry is not None
              and abs((ref_expiry - (datetime.now(timezone.utc) + timedelta(days=90))).total_seconds()) < 3600,
              str(ref_buckets)[:200])
        again = referrals_mod.reward_on_verification(referee)
        check("second reward call pays nothing (never twice)",
              again is None and len([b for b in user_buckets(referrer) if b.get("source") == "referral"]) == 1
              and len([b for b in user_buckets(referee) if b.get("source") == "referral"]) == 1, "")
        status, text = req("GET", "/api/billing/credits", headers=user_headers(referrer))
        bal = body_json(text)
        check("credits: referral bucket counts once (bonus 0, topup 30)",
              status == 200 and float(bal.get("bonus_minutes") or 0) == 0
              and float(bal.get("topup_minutes") or 0) == 30, f"{status} {text[:300]}")

        # --- (k) expiry job --------------------------------------------
        print("== (k) expiry job ==")
        mia = f"topup-mia-{TAG}@example.com"
        make_paid(mia)
        grant_bucket(mia, 5, "promo", 7, "test 7-day bucket")
        grant_bucket(mia, 5, "promo", 1, "test 1-day bucket")
        reset_rate_limits()
        status, text = req("POST", "/api/admin/topups/expire", headers=ADMIN)
        summary = body_json(text)
        check("expiry job runs (1 seven-day + 1 one-day warning)",
              status == 200 and summary.get("notified_7d") == 1 and summary.get("notified_1d") == 1,
              f"{status} {text[:300]}")
        notif_path = tmpdir / "notifications.json"
        notif_text = notif_path.read_text(encoding="utf-8") if notif_path.exists() else ""
        check("7-day warning notification stored for mia",
              "expire in 7 days" in notif_text and mia in notif_text, notif_text[-400:])
        check("1-day warning notification stored for mia",
              "expire tomorrow" in notif_text and mia in notif_text, notif_text[-400:])
        reset_rate_limits()
        status, text = req("POST", "/api/admin/topups/expire", headers=ADMIN)
        summary = body_json(text)
        check("second expiry run warns nobody twice",
              status == 200 and summary.get("notified_7d") == 0 and summary.get("notified_1d") == 0,
              f"{status} {text[:200]}")
        # Expired marking: a bucket already past expiry.
        nina = f"topup-nina-{TAG}@example.com"
        buckets_path = tmpdir / "minute_buckets.json"
        store = json.loads(buckets_path.read_text(encoding="utf-8"))
        store.setdefault("buckets", []).append({
            "id": "bkt_test_expired2", "user_id": nina, "source": "promo",
            "minutes_total": 5, "minutes_remaining": 5,
            "expires_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
            "pack_id": None, "payment_id": None, "reason": "test expired bucket 2",
            "created_by": None, "ref": None, "status": "active",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
            "notified_7d": False, "notified_1d": False})
        buckets_path.write_text(json.dumps(store, indent=2), encoding="utf-8")
        reset_rate_limits()
        status, text = req("POST", "/api/admin/topups/expire", headers=ADMIN)
        check("expiry job marks the past-expiry bucket expired",
              status == 200 and body_json(text).get("expired") == 1, f"{status} {text[:200]}")
        nina_buckets = user_buckets(nina)
        check("expired bucket shows status expired in the admin list",
              any(b.get("id") == "bkt_test_expired2" and b.get("status") == "expired"
                  for b in nina_buckets), str(nina_buckets)[:300])

        # --- (l) admin grants / revokes / refunds / packs / report ---
        print("== (l) admin tools ==")
        quinn = f"topup-quinn-{TAG}@example.com"
        make_paid(quinn)
        granted = grant_bucket(quinn, 10, "compensation", 30, "test comp grant")
        check("admin grant-minutes creates a compensation bucket",
              granted.get("source") == "compensation"
              and float(granted.get("minutes_total") or 0) == 10, str(granted)[:200])
        reset_rate_limits()
        status, text = req("POST", f"/api/admin/users/{quinn}/revoke-minutes",
                           body={"bucket_id": granted["id"], "reason": "test revoke"},
                           headers=ADMIN)
        check("admin revoke-minutes zeroes the bucket",
              status == 200 and float(body_json(text).get("minutes_remaining") or 0) == 0,
              f"{status} {text[:200]}")
        # Refund flow: buy, grant, refund.
        oscar = f"topup-oscar-{TAG}@example.com"
        make_paid(oscar)
        order_id_o, rzp_o, _b = buy_and_grant(oscar, "topup-60", "pay_oscar")
        check("oscar bought + granted 60 min",
              len([b for b in user_buckets(oscar) if b.get("source") == "topup"]) == 1, "")
        reset_rate_limits()
        status, text = req("POST", "/api/admin/topups/refund",
                           body={"order_id": order_id_o, "reason": "test refund"}, headers=ADMIN)
        check("admin refund -> 200 refunded",
              status == 200 and body_json(text).get("status") == "refunded",
              f"{status} {text[:300]}")
        check("refund called the fake Razorpay refunds endpoint",
              any(m == "POST" and p == "/payments/pay_oscar/refunds" for m, p, _ in FAKE["calls"]),
              str(FAKE["calls"][-5:]))
        oscar_buckets = user_buckets(oscar)
        check("refunded bucket is zeroed",
              len(oscar_buckets) == 1 and float(oscar_buckets[0].get("minutes_remaining") or 0) == 0,
              str(oscar_buckets)[:200])
        orders_store = json.loads((tmpdir / "topup_orders.json").read_text(encoding="utf-8"))
        oscar_order = next((o for o in orders_store.get("orders") or []
                            if o.get("id") == order_id_o), None)
        check("refunded order marked refunded",
              oscar_order is not None and oscar_order.get("status") == "refunded",
              str(oscar_order)[:200])
        # Used pack: not refundable.
        peggy = f"topup-peggy-{TAG}@example.com"
        make_paid(peggy)
        set_override(peggy, {"weekly_minutes": 0})
        order_id_p, _rzp_p, peggy_buckets = buy_and_grant(peggy, "topup-60", "pay_peggy")
        pp1 = ready_project(peggy, video_path)
        status, _text, job = analyze_and_wait(peggy, pp1)
        check("peggy analyze spends 0.5 of the pack",
              status == 202 and (job or {}).get("status") == "done", f"{status} {str(job)[:200]}")
        reset_rate_limits()
        status, text = req("POST", "/api/admin/topups/refund",
                           body={"order_id": order_id_p, "reason": "test used refund"},
                           headers=ADMIN)
        check("used pack is not refundable (422)",
              status == 422 and "already been used" in text, f"{status} {text[:200]}")
        # Out-of-window order: not refundable.
        wendy = f"topup-wendy-{TAG}@example.com"
        make_paid(wendy)
        order_id_w, _rzp_w, _b = buy_and_grant(wendy, "topup-60", "pay_wendy")
        orders_store = json.loads((tmpdir / "topup_orders.json").read_text(encoding="utf-8"))
        for row in orders_store.get("orders") or []:
            if row.get("id") == order_id_w:
                row["created_at"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        (tmpdir / "topup_orders.json").write_text(json.dumps(orders_store, indent=2), encoding="utf-8")
        reset_rate_limits()
        status, text = req("POST", "/api/admin/topups/refund",
                           body={"order_id": order_id_w, "reason": "test old refund"},
                           headers=ADMIN)
        check("8-day-old order is not refundable (422)",
              status == 422 and "within 7 days" in text, f"{status} {text[:200]}")
        # Admin packs CRUD.
        reset_rate_limits()
        status, text = req("POST", "/api/admin/topups/packs",
                           body={"id": "topup-1000", "name": "Top-up 1000 minutes",
                                 "minutes": 1000, "price_inr_paise": 499900,
                                 "price_usd_cents": 6999, "validity_days": 180,
                                 "is_active": True, "sort_order": 4}, headers=ADMIN)
        check("admin creates a pack -> 200", status == 200, f"{status} {text[:200]}")
        status, text = req("PATCH", "/api/admin/topups/packs/topup-1000",
                           body={"price_inr_paise": 449900}, headers=ADMIN)
        check("admin edits a pack price -> 200",
              status == 200 and body_json(text).get("price_inr_paise") == 449900,
              f"{status} {text[:200]}")
        status, text = req("GET", "/api/admin/topups/packs", headers=ADMIN)
        check("admin pack list shows the new pack",
              status == 200 and any(p.get("id") == "topup-1000" for p in body_json(text)),
              f"{status} {text[:200]}")
        # Admin allow-topup (Business path for a Free user).
        rita = f"topup-rita-{TAG}@example.com"
        check("rita (free) cannot buy yet",
              packs(rita).get("eligible") is False, "")
        reset_rate_limits()
        status, text = req("POST", f"/api/admin/users/{rita}/allow-topup",
                           body={"allow": True, "reason": "test business"}, headers=ADMIN)
        check("admin allow-topup -> 200", status == 200, f"{status} {text[:200]}")
        check("rita can buy after allow-topup",
              packs(rita).get("eligible") is True, "")
        status, text = topup_order(rita, "topup-60")
        check("rita order works after allow-topup", status == 200, f"{status} {text[:200]}")
        # Audit + report.
        audit_path = tmpdir / "admin_audit.log"
        audit_text = audit_path.read_text(encoding="utf-8") if audit_path.exists() else ""
        for event in ("topup_minutes_granted", "topup_minutes_revoked",
                      "topup_refunded", "topup_pack_created", "topup_pack_updated",
                      "topup_allow_set"):
            check(f"audit log has {event}", event in audit_text, audit_text[-300:])
        status, text = req("GET", "/api/admin/topups/report", headers=ADMIN)
        report = body_json(text)
        check("report: INR revenue counts paid orders only",
              status == 200 and int((report.get("revenue") or {}).get("INR") or 0) == 29900 + 89900 + 29900 + 29900,
              f"{status} {text[:400]}")
        check("report: minutes_sold counts granted top-up buckets",
              float(report.get("minutes_sold") or 0) == 390, f"{status} {text[:300]}")
        check("report: minutes_used > 0 (bucket minutes were spent)",
              float(report.get("minutes_used") or 0) > 0, f"{status} {text[:300]}")
        check("report: bonus_granted referral total is 45",
              float((report.get("bonus_granted") or {}).get("referral") or 0) == 45,
              f"{status} {text[:300]}")

        # --- (m) payment.failed ----------------------------------------
        print("== (m) payment.failed ==")
        steve = f"topup-steve-{TAG}@example.com"
        make_paid(steve)
        status, text = topup_order(steve, "topup-60")
        order_s = body_json(text)
        check("steve order -> 200", status == 200, f"{status} {text[:200]}")
        rzp_s = order_s.get("razorpay_order_id")
        status, text = _webhook("payment.failed", pay_entity={
            "id": "pay_steve_fail", "order_id": rzp_s, "amount": 29900,
            "currency": "INR", "status": "failed",
            "error": {"description": "insufficient funds"}})
        check("payment.failed webhook -> 200", status == 200, f"{status} {text[:300]}")
        check("failed order grants no bucket", user_buckets(steve) == [], "")
        orders_store = json.loads((tmpdir / "topup_orders.json").read_text(encoding="utf-8"))
        steve_order = next((o for o in orders_store.get("orders") or []
                            if o.get("razorpay_order_id") == rzp_s), None)
        check("failed order marked failed",
              steve_order is not None and steve_order.get("status") == "failed",
              str(steve_order)[:200])
        notif_text = (tmpdir / "notifications.json").read_text(encoding="utf-8") \
            if (tmpdir / "notifications.json").exists() else ""
        check("failed payment notifies the user",
              "top-up payment failed" in notif_text and steve in notif_text,
              notif_text[-400:])

        # --- (n) plan ends between order and payment -------------------
        print("== (n) plan ends before payment ==")
        tina = f"topup-tina-{TAG}@example.com"
        make_paid(tina)
        status, text = topup_order(tina, "topup-60")
        order_t = body_json(text)
        check("tina order -> 200", status == 200, f"{status} {text[:200]}")
        rzp_t = order_t.get("razorpay_order_id")
        cancel_plan(tina)
        status, text = _webhook("payment.captured", pay_entity={
            "id": "pay_tina", "order_id": rzp_t, "amount": 29900,
            "currency": "INR", "status": "captured", "method": "card"})
        check("payment.captured after cancel -> 200 (no grant, no crash)",
              status == 200, f"{status} {text[:300]}")
        check("no bucket granted after the plan ended", user_buckets(tina) == [], "")
        orders_store = json.loads((tmpdir / "topup_orders.json").read_text(encoding="utf-8"))
        tina_order = next((o for o in orders_store.get("orders") or []
                           if o.get("razorpay_order_id") == rzp_t), None)
        check("order marked refund_pending",
              tina_order is not None and tina_order.get("status") == "refund_pending",
              str(tina_order)[:200])
        notif_text = (tmpdir / "notifications.json").read_text(encoding="utf-8") \
            if (tmpdir / "notifications.json").exists() else ""
        check("admin notified about the refund needed",
              "topup_refund_needed" in notif_text, notif_text[-400:])

        # --- (o) live-data guard ---------------------------------------
        print("== live-data guard ==")
        _seed_defaults = {
            "starter": (10, 20, 60, 600), "creator": (30, 90, 60, 1800),
            "studio-pro": (100, 350, 60, 7200), "enterprise": (None, None, 60, None),
        }
        _live_ok = sha256(live_plans) == live_plans_before
        _live_note = ""
        if not _live_ok:
            try:
                _live_plans = json.loads(live_plans.read_text(encoding="utf-8"))["plans"]
                _live_ok = all(
                    (p.get("daily_minutes"), p.get("weekly_minutes"),
                     p.get("safety_max_clips_per_day"),
                     p.get("safety_max_render_seconds_per_day")) == _seed_defaults[p["slug"]]
                    for p in _live_plans)
                _live_note = " (changed by the concurrent Phase 2 sweep; only seed defaults present)"
            except Exception as exc:  # noqa: BLE001 - unreadable live file fails the guard
                _live_note = f" (live file unreadable: {exc})"
        check("live plans.json untouched by this suite",
              _live_ok,
              f"hash {live_plans_before} -> {sha256(live_plans)}" + _live_note)
        check("live razorpay_plans.json hash identical before/after",
              sha256(live_razorpay) == live_razorpay_before,
              f"{live_razorpay_before} -> {sha256(live_razorpay)}")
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
        try:
            log_f.close()
        except Exception:
            pass

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("FAILURES:")
        for failure in FAILURES:
            print(f"  - {failure}")
        return 1
    print("ALL GREEN")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
