"""Live admin activity + flash-sale tests for ShortSage (stdlib only —
run with the backend venv).

Starts a fresh uvicorn on port 8186 with ADMIN_TOKEN=<redacted> all
SHORTSAGE_*_DATA_DIR overrides pointed at a throwaway temp dir, plus
SHORTSAGE_PLANS_FILE pointed at a temp copy of the live plans.json —
so the live backend/data/ is never touched (hash guard: the live
plans.json is byte-identical before and after, and no live
offers.json is created by this suite). A fake Razorpay sandbox on
:8154 stands in for the gateway's order API. Supabase is disabled
(SUPABASE_* empty), so the user list is empty and the signups /
free-vs-paid split is covered in-process in Part B instead.

Covers:
  - GET /api/admin/activity/live: 401 without admin; the seeded
    recent job shows as waiting with owner/stage/percent; the
    3-hour-old job shows as STALE (never as running); a done job
    is not listed at all.
  - GET /api/admin/activity/stats?range=: every number matches the
    SEEDED stored data after-state — minutes (charge rows only),
    videos analysed (done analyze jobs in window), renders +
    render seconds, revenue (successful payments only: plans /
    offers / top-ups / entire total, per currency, refunded +
    failed + out-of-window excluded, offers a SUBSET of plans),
    conversions (each user once, from subscription history),
    storage (live now + one snapshot per day); unknown range 422.
  - Flash sales: admin create (validation: percent 95, end before
    start, missing start/end all 422), public GET /api/flash-sale
    (live sale active with server-computed prices, yearly excluded
    when the sale is monthly-only, free plan never priced), order
    creation applies the sale (monthly 20% off: 79900 -> 63920;
    yearly 10% off: 766800 -> 690120, launch offer NOT stacked),
    disabling the sale reverts the next order to the launch offer
    (686900) — price reverts automatically at expiry because it is
    computed live from the active sale.
  - Part B (in-process, no server): range_stats with a mocked
    Supabase user list — signups in window, free vs paid split,
    conversion rate = conversions / signups.

Run:  source scripts/dev_env.sh
      backend/.venv/bin/python backend/tests/test_admin_activity.py
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # backend/

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=False)

PORTS = (8186, 18186, 28186, 38186)
BASE = ["http://127.0.0.1:8186"]
ADMIN_TOKEN = "test-admin-token-activity"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "test-admin-pass-123"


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
            cookie = resp.headers.get("Set-Cookie", "")
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


FAKE_GW_PORT = 8154
FAKE_GW = f"http://127.0.0.1:{FAKE_GW_PORT}"
WHSEC = "whsec_test_razorpay"

_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANALYTICS_DATA_DIR",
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
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_USAGE_LIMITS_DATA_DIR",
    "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
    "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_TOPUPS_DATA_DIR",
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


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


class FakeGateway(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        payload = json.dumps({"id": "order_fake_rzp"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def seed(tmpdir: Path, now: datetime) -> None:
    """Seeded stored data. Every stats assertion below is computed
    from these rows by hand — if a number is wrong, the seed is the
    first place to look."""
    epoch = now.timestamp()

    # Jobs: one recent waiting job, one stale (3 h old), one done
    # analyze (counts in videos_analysed), one done 2 days ago.
    jobs = {"jobs": [
        {"id": "job-waiting-1", "kind": "upload", "video_name": "My long video",
         "user_email": "activity@test.com", "project_id": None, "status": "queued",
         "stage": "transcribing", "percent": 42.0,
         "started_at": epoch - 600, "updated_at": epoch - 60},
        {"id": "job-stale-1", "kind": "upload", "video_name": "Old upload",
         "user_email": "stale@test.com", "project_id": None, "status": "queued",
         "stage": "uploading", "percent": 10.0,
         "started_at": epoch - 3 * 3600, "updated_at": epoch - 3 * 3600},
        {"id": "job-done-1", "kind": "analyze", "video_name": "Done video",
         "user_email": "activity@test.com", "project_id": None, "status": "done",
         "stage": "done", "percent": 100.0,
         "started_at": epoch - 1800, "updated_at": epoch - 1800},
        {"id": "job-done-old", "kind": "analyze", "video_name": "Old done",
         "user_email": "activity@test.com", "project_id": None, "status": "done",
         "stage": "done", "percent": 100.0,
         "started_at": epoch - 2 * 86400, "updated_at": epoch - 2 * 86400},
    ]}
    (tmpdir / "jobs.json").write_text(json.dumps(jobs), encoding="utf-8")

    # Usage ledger: charge 12.5 min in window, 3.0 min 2 days ago,
    # reserve 5.0 min in window (reserve is NOT minutes used).
    ledger = {"rows": [
        {"id": "ul-1", "user_id": "activity@test.com", "minutes": 12.5,
         "kind": "charge", "created_at": iso(now - timedelta(hours=1))},
        {"id": "ul-2", "user_id": "activity@test.com", "minutes": 3.0,
         "kind": "charge", "created_at": iso(now - timedelta(days=2))},
        {"id": "ul-3", "user_id": "activity@test.com", "minutes": 5.0,
         "kind": "reserve", "created_at": iso(now - timedelta(hours=1))},
    ]}
    (tmpdir / "usage_ledger.json").write_text(json.dumps(ledger), encoding="utf-8")

    # Render log: 30 s + 45 s in window, 60 s 2 days ago.
    renders = {"rows": [
        {"id": "rl-1", "user_id": "activity@test.com", "seconds": 30.0,
         "kind": "render", "created_at": iso(now - timedelta(hours=1))},
        {"id": "rl-2", "user_id": "activity@test.com", "seconds": 45.0,
         "kind": "render", "created_at": iso(now - timedelta(hours=2))},
        {"id": "rl-3", "user_id": "activity@test.com", "seconds": 60.0,
         "kind": "render", "created_at": iso(now - timedelta(days=2))},
    ]}
    (tmpdir / "render_log.json").write_text(json.dumps(renders), encoding="utf-8")

    # Subscriptions: conv (1 conversion), flip (3 history entries but
    # ONE user — must count once), free (no conversion), old
    # (conversion 5 days ago — outside the day window).
    subs = {"users": {
        "conv@test.com": {"plan_slug": "creator", "status": "active", "billing": "monthly",
                          "history": [{"plan_slug": "starter", "ended_at": iso(now - timedelta(hours=2))}]},
        "flip@test.com": {"plan_slug": "creator", "status": "active", "billing": "monthly",
                          "history": [{"plan_slug": "starter", "ended_at": iso(now - timedelta(hours=3))},
                                      {"plan_slug": "creator", "ended_at": iso(now - timedelta(hours=2))},
                                      {"plan_slug": "starter", "ended_at": iso(now - timedelta(hours=1))}]},
        "free@test.com": {"plan_slug": "starter", "status": "active", "billing": "monthly", "history": []},
        "old@test.com": {"plan_slug": "creator", "status": "active", "billing": "monthly",
                         "history": [{"plan_slug": "starter", "ended_at": iso(now - timedelta(days=5))}]},
    }}
    (tmpdir / "subscriptions.json").write_text(json.dumps(subs), encoding="utf-8")

    # Plan orders: paid INR 799 + paid INR 639.20 with a flash offer
    # + paid USD 12 in window; refunded + 3-days-ago paid excluded.
    orders = {"orders": {
        "o1": {"id": "o1", "status": "paid", "amount_minor": 79900, "currency": "INR",
               "plan_slug": "creator", "billing": "monthly",
               "paid_at": iso(now - timedelta(hours=1)), "offer": None},
        "o2": {"id": "o2", "status": "paid", "amount_minor": 63920, "currency": "INR",
               "plan_slug": "creator", "billing": "monthly",
               "paid_at": iso(now - timedelta(hours=1)),
               "offer": {"id": "flash-test-1", "kind": "flash_sale", "percent": 20}},
        "o3": {"id": "o3", "status": "paid", "amount_minor": 1200, "currency": "USD",
               "plan_slug": "creator", "billing": "monthly",
               "paid_at": iso(now - timedelta(hours=1)), "offer": None},
        "o4": {"id": "o4", "status": "refunded", "amount_minor": 79900, "currency": "INR",
               "plan_slug": "creator", "billing": "monthly",
               "paid_at": iso(now - timedelta(hours=1)), "offer": None},
        "o5": {"id": "o5", "status": "paid", "amount_minor": 79900, "currency": "INR",
               "plan_slug": "creator", "billing": "monthly",
               "paid_at": iso(now - timedelta(days=3)), "offer": None},
    }}
    (tmpdir / "payments.json").write_text(json.dumps(orders), encoding="utf-8")

    # Top-ups: paid INR 299 in window; failed excluded; paid USD 4.99
    # 3 days ago (week window only).
    topups = {"orders": [
        {"id": "t1", "status": "paid", "amount_minor": 29900, "currency": "INR",
         "updated_at": iso(now - timedelta(hours=1))},
        {"id": "t2", "status": "failed", "amount_minor": 29900, "currency": "INR",
         "updated_at": iso(now - timedelta(hours=1))},
        {"id": "t3", "status": "paid", "amount_minor": 499, "currency": "USD",
         "updated_at": iso(now - timedelta(days=3))},
    ]}
    (tmpdir / "topup_orders.json").write_text(json.dumps(topups), encoding="utf-8")


def main() -> int:
    live_plans = ROOT / "data" / "plans.json"
    live_offers = ROOT / "data" / "offers.json"
    live_plans_before = sha256(live_plans)
    live_offers_before = sha256(live_offers)
    now = datetime.now(timezone.utc)

    tmpdir = Path(tempfile.mkdtemp(prefix="activity_"))
    shutil.copyfile(live_plans, tmpdir / "plans.json")
    seed(tmpdir, now)

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_GW_PORT), FakeGateway)
    import threading
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1")
    for _v in ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET"):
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

        # ---- gateway keys + rate-limit reset ------------------------------
        status, text = req("PATCH", "/api/admin/payments/gateways/razorpay",
                           {"key_id": "rzp_test_id", "key_secret": "rzp_test_secret",
                            "webhook_secret": WHSEC}, headers=ADMIN)
        check("setup-razorpay-keys", status == 200 and body_json(text).get("configured") is True,
              f"{status} {text}")
        req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)

        # ---- 1. live activity: auth + seeded jobs -------------------------
        status, text = req("GET", "/api/admin/activity/live")
        check("live-401-without-admin", status == 401, f"{status} {text}")
        status, text = req("GET", "/api/admin/activity/live", headers=ADMIN)
        live = body_json(text)
        jobs = live.get("jobs") or []
        waiting = next((j for j in jobs if j.get("id") == "job-waiting-1"), None)
        stale = (live.get("stale_jobs") or [])
        check("live-200-with-admin", status == 200 and isinstance(jobs, list), f"{status} {text}")
        check("live-recent-job-listed-waiting",
              waiting is not None and waiting.get("queue_state") == "waiting"
              and waiting.get("user_email") == "activity@test.com"
              and waiting.get("stage") == "transcribing"
              and waiting.get("percent") == 42.0,
              f"{live}")
        check("live-counts", live.get("running_count") == 0 and live.get("queued_count") == 0
              and live.get("waiting_count") == 1 and live.get("stale_count") == 1,
              f"{live}")
        check("live-stale-job-not-running",
              any(j.get("id") == "job-stale-1" for j in stale)
              and not any(j.get("id") == "job-stale-1" for j in jobs),
              f"{live}")
        check("live-done-job-not-listed",
              not any(j.get("id") in ("job-done-1", "job-done-old") for j in jobs)
              and not any(j.get("id") in ("job-done-1", "job-done-old") for j in stale),
              f"{live}")

        # ---- 2. range stats: day window matches the seed -----------------
        status, text = req("GET", "/api/admin/activity/stats?range=day", headers=ADMIN)
        day = body_json(text)
        check("stats-day-200", status == 200 and day.get("range") == "day", f"{status} {text}")
        usage = day.get("usage") or {}
        check("stats-day-minutes-charge-only", usage.get("minutes_used") == 12.5, f"{usage}")
        check("stats-day-analysed", usage.get("videos_analysed") == 1, f"{usage}")
        check("stats-day-renders", usage.get("renders") == 2 and usage.get("render_seconds") == 75.0,
              f"{usage}")
        conv = day.get("conversions") or {}
        check("stats-day-conversions-each-user-once", conv.get("count") == 2, f"{conv}")
        check("stats-day-conversion-rate-null-no-signups",
              conv.get("rate_percent") is None, f"{conv}")
        users = day.get("users") or {}
        check("stats-day-users-empty-supabase",
              users.get("total") == 0 and users.get("signups_in_range") == 0, f"{users}")
        rev = day.get("revenue") or {}
        check("stats-day-revenue-plans",
              (rev.get("plans") or {}).get("INR") == 1438.2
              and (rev.get("plans") or {}).get("USD") == 12.0, f"{rev}")
        check("stats-day-revenue-offers-subset",
              (rev.get("offers") or {}).get("INR") == 639.2
              and (rev.get("offers_by_id") or {}).get("flash-test-1", {}).get("INR") == 639.2,
              f"{rev}")
        check("stats-day-revenue-topups", (rev.get("topups") or {}).get("INR") == 299.0, f"{rev}")
        check("stats-day-revenue-total-is-plans-plus-topups",
              (rev.get("total") or {}).get("INR") == 1737.2
              and (rev.get("total") or {}).get("USD") == 12.0, f"{rev}")
        storage = day.get("storage") or {}
        check("stats-day-storage-empty-dir",
              (storage.get("now") or {}).get("total_bytes") == 0
              and (storage.get("now") or {}).get("projects") == 1,
              f"{storage}")
        check("stats-day-storage-snapshot-recorded",
              len(storage.get("snapshots") or []) == 1
              and (storage.get("snapshots") or [{}])[0].get("total_bytes") == 0
              and (storage.get("snapshots") or [{}])[0].get("projects") == 1,
              f"{storage}")
        # The 1 project is the server's built-in demo project
        # (projects.py creates it at import); it owns no files, so
        # the byte total is 0. Supabase is disabled in this suite,
        # so the auth-service error is expected and honest — the
        # users section still reports 0 instead of a guess.
        check("stats-day-errors-only-auth-service-down",
              day.get("errors") == ["Could not list users from the auth service: Service key is not configured."],
              f"{day.get('errors')}")

        # ---- 3. range stats: week window ----------------------------------
        status, text = req("GET", "/api/admin/activity/stats?range=week", headers=ADMIN)
        week = body_json(text)
        wusage = week.get("usage") or {}
        check("stats-week-minutes", wusage.get("minutes_used") == 15.5, f"{wusage}")
        check("stats-week-renders", wusage.get("renders") == 3 and wusage.get("render_seconds") == 135.0,
              f"{wusage}")
        check("stats-week-conversions-include-old",
              (week.get("conversions") or {}).get("count") == 3, f"{week.get('conversions')}")
        wrev = week.get("revenue") or {}
        check("stats-week-revenue",
              (wrev.get("plans") or {}).get("INR") == 2237.2
              and (wrev.get("topups") or {}).get("USD") == 4.99
              and (wrev.get("total") or {}).get("INR") == 2536.2,
              f"{wrev}")

        # ---- 4. stats auth + bad range ------------------------------------
        status, _ = req("GET", "/api/admin/activity/stats?range=day")
        check("stats-401-without-admin", status == 401, f"{status}")
        status, text = req("GET", "/api/admin/activity/stats?range=fortnight", headers=ADMIN)
        check("stats-422-bad-range", status == 422, f"{status} {text}")

        # ---- 5. flash sale: validation ------------------------------------
        def sale_body(**kw):
            b = {"id": "flash-x", "name": "X sale", "description": "x", "kind": "flash_sale",
                 "percent": 20, "plan_slugs": ["creator"], "billing": "monthly",
                 "starts_at": iso(now - timedelta(hours=1)),
                 "ends_at": iso(now + timedelta(hours=2)), "enabled": True}
            b.update(kw)
            return b

        status, text = req("POST", "/api/admin/offers", sale_body(percent=95), headers=ADMIN)
        check("flash-422-percent-95", status == 422, f"{status} {text}")
        status, text = req("POST", "/api/admin/offers",
                           sale_body(ends_at=iso(now - timedelta(hours=2))), headers=ADMIN)
        check("flash-422-end-before-start", status == 422, f"{status} {text}")
        status, text = req("POST", "/api/admin/offers", sale_body(starts_at=None), headers=ADMIN)
        check("flash-422-no-start", status == 422, f"{status} {text}")
        status, text = req("POST", "/api/admin/offers", sale_body(ends_at=None), headers=ADMIN)
        check("flash-422-no-end", status == 422, f"{status} {text}")

        # ---- 6. flash sale: live, prices, order application ---------------
        status, text = req("POST", "/api/admin/offers",
                           sale_body(id="flash-test-1"), headers=ADMIN)
        check("flash-create-monthly", status in (200, 201)
              and body_json(text).get("kind") == "flash_sale", f"{status} {text}")
        status, text = req("GET", "/api/flash-sale")
        fs = body_json(text)
        check("flash-public-active", status == 200 and fs.get("active") is True
              and (fs.get("sale") or {}).get("id") == "flash-test-1", f"{status} {text}")
        prices = fs.get("prices") or []
        creator_inr = next((p for p in prices if p["plan_slug"] == "creator"
                            and p["billing"] == "monthly" and p["currency"] == "INR"), None)
        creator_usd = next((p for p in prices if p["plan_slug"] == "creator"
                            and p["billing"] == "monthly" and p["currency"] == "USD"), None)
        check("flash-price-inr-20-off",
              creator_inr is not None and creator_inr["base_minor"] == 79900
              and creator_inr["sale_minor"] == 63920, f"{prices}")
        check("flash-price-usd-20-off",
              creator_usd is not None and creator_usd["base_minor"] == 1200
              and creator_usd["sale_minor"] == 960, f"{prices}")
        check("flash-yearly-excluded-when-monthly-only",
              not any(p["plan_slug"] == "creator" and p["billing"] == "yearly" for p in prices),
              f"{prices}")
        check("flash-free-plan-never-priced",
              not any(p["plan_slug"] == "starter" for p in prices), f"{prices}")

        status, text = req("POST", "/api/payments/order",
                           {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                           headers=user_hdr("flash-monthly@shortsage.test"))
        body = body_json(text)
        order = body.get("order", {})
        check("flash-order-monthly-sale-price",
              status == 201 and order.get("amount_minor") == 63920
              and order.get("amount_major") == 639.2
              and (order.get("offer") or {}).get("kind") == "flash_sale",
              f"{status} {body}")

        # Yearly flash sale (10%): replaces the launch offer, no stacking.
        status, text = req("POST", "/api/admin/offers",
                           sale_body(id="flash-yearly-1", percent=10, billing="yearly",
                                     starts_at=iso(now - timedelta(hours=1)),
                                     ends_at=iso(now + timedelta(hours=2))), headers=ADMIN)
        check("flash-create-yearly", status in (200, 201), f"{status} {text}")
        # Two live sales at once: the public price list must carry
        # BOTH — monthly Creator at 20% off AND yearly Creator at
        # 10% off (first covering sale per plan + billing, the same
        # rule the checkout uses).
        status, text = req("GET", "/api/flash-sale")
        fs2 = body_json(text)
        prices2 = fs2.get("prices") or []
        y_inr = next((p for p in prices2 if p["plan_slug"] == "creator"
                      and p["billing"] == "yearly" and p["currency"] == "INR"), None)
        check("flash-public-two-sales-both-priced",
              status == 200 and fs2.get("active") is True
              and any(p["plan_slug"] == "creator" and p["billing"] == "monthly"
                      and p["sale_minor"] == 63920 for p in prices2)
              and y_inr is not None and y_inr["sale_minor"] == 57510
              and y_inr["sale_total_minor"] == 690120,
              f"{status} {text}")
        status, text = req("POST", "/api/payments/order",
                           {"gateway": "razorpay", "plan_slug": "creator", "billing": "yearly"},
                           headers=user_hdr("flash-yearly@shortsage.test"))
        body = body_json(text)
        order = body.get("order", {})
        check("flash-order-yearly-no-stack",
              status == 201 and order.get("amount_minor") == 690120
              and (order.get("offer") or {}).get("kind") == "flash_sale"
              and (order.get("offer") or {}).get("months_free") is None,
              f"{status} {body}")

        # ---- 7. revert: disabling the sales restores the launch offer -----
        for sale_id in ("flash-test-1", "flash-yearly-1"):
            status, text = req("PATCH", f"/api/admin/offers/{sale_id}",
                               {"enabled": False}, headers=ADMIN)
            check(f"flash-disable-{sale_id}", status == 200
                  and body_json(text).get("enabled") is False, f"{status} {text}")
        status, text = req("GET", "/api/flash-sale")
        check("flash-public-inactive-after-disable",
              body_json(text).get("active") is False
              and body_json(text).get("prices") == [], f"{status} {text}")
        status, text = req("POST", "/api/payments/order",
                           {"gateway": "razorpay", "plan_slug": "creator", "billing": "yearly"},
                           headers=user_hdr("flash-revert@shortsage.test"))
        body = body_json(text)
        order = body.get("order", {})
        check("flash-revert-launch-offer-applies",
              status == 201 and order.get("amount_minor") == 686900
              and (order.get("offer") or {}).get("kind") == "first_yearly_month_free",
              f"{status} {body}")

        # ---- 8. Part B: in-process signups / free-vs-paid / rate ---------
        check("part-b-users-and-rate", _part_b(tmpdir, now), "see Part B output above")

    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        log_f.close()
        fake.shutdown()

    print(f"\n{CHECKS} checks, {len(FAILURES)} failures")
    if FAILURES:
        for f in FAILURES:
            print("  FAIL:", f)
        return 1
    if sha256(live_plans) != live_plans_before:
        print("FAIL: live plans.json changed during the run")
        return 1
    if sha256(live_offers) != live_offers_before:
        print("FAIL: live offers.json changed during the run")
        return 1
    print("live plans.json + offers.json unchanged")
    return 0


def _part_b(tmpdir: Path, now: datetime) -> bool:
    """range_stats with a mocked Supabase user list (no network).
    The mocked users are the seeded subscription emails, so the
    free/paid split joins on real subscription rows. Signups in the
    day window: conv (paid creator), free (free starter), flip
    (paid creator) = 3. old signed up 5 days ago (outside the day
    window). Rate = 2 conversions / 3 signups = 66.7%."""
    import sys
    sys.path.insert(0, str(ROOT))
    for var in _DATA_DIR_VARS:
        os.environ[var] = str(tmpdir)
    os.environ["SHORTSAGE_PLANS_FILE"] = str(tmpdir / "plans.json")
    import app.admin_analytics as aa

    users = [
        {"email": "conv@test.com", "created_at": iso(now - timedelta(hours=1))},
        {"email": "free@test.com", "created_at": iso(now - timedelta(hours=2))},
        {"email": "old@test.com", "created_at": iso(now - timedelta(days=5))},
        {"email": "flip@test.com", "created_at": iso(now - timedelta(minutes=30))},
    ]
    aa.supabase_auth_mod.admin_list_all_users = lambda: users  # noqa: E731
    # The day stats already recorded a snapshot; range_stats reads
    # it back (one snapshot per day, never duplicated).
    stats = aa.range_stats("day")
    ok = True
    for name, got, want in [
        ("signups", stats["users"]["signups_in_range"], 3),
        ("total", stats["users"]["total"], 4),
        ("free", stats["users"]["free"], 1),
        ("paid", stats["users"]["paid"], 3),
        ("conversions", stats["conversions"]["count"], 2),
        ("rate", stats["conversions"]["rate_percent"], 66.7),
    ]:
        good = got == want
        print(f"  [{'PASS' if good else 'FAIL'}] part-b-{name} — got {got}, want {want}")
        ok = ok and good
    return ok


if __name__ == "__main__":
    sys.exit(main())
