"""Self-429 tests: the app must not rate-limit its own page loads.

The bug (2026-11-26): one project-page load fired ~39 backend calls
in 30 seconds (11 separate mount reads + per-clip editor fan-out +
2-second job polling), so a Free user (60/min general limit) tripped
429 on the tail calls — flags, recipes, transcription-quality,
caption-style, media-library — and the page half-loaded. A second
load in the same minute 429'd outright.

The fix under test:
  - GET /api/projects/{id}/bootstrap bundles the 11 mount reads
    into ONE request;
  - the per-clip editors still fetch on mount (they are per-clip
    state, not stable lookups);
  - the page's job pollers tick every 4 s instead of 2 s (LiveProgress
    fallback too), and the stable lookups are cached client-side
    (api.ts) so repeat loads don't re-fire them.

This suite pins the CALL BUDGET, server-side: it fires the exact
request sequences the old and the new client produce (same paths,
same order, same Free plan) against a fresh test server and asserts
the old sequence 429s while the new sequence — two full page loads
plus polling inside one minute — stays clean. It also proves the
limits still bite for real abuse (general flood, login burst) and
that a normal admin-page load never 429s on /api/admin/me.

Own uvicorn on :8187 (ADMIN_TOKEN=<redacted>
pointed at a temp dir — nothing here touches the live backend/data/
files or the live dev servers). Supabase is blanked (local-dev
X-User-Email auth), so no network is needed.

Run: python3 tests/test_rate_limit_self429.py   (from backend/)
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8187
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin!234567890"

FREE_USER = "self429-free@test.com"
OTHER_USER = "self429-other@test.com"
FAKE_CLIP = "clip_nope"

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


def req(method, path, body=None, email=None, headers=None, plan="starter"):
    r = urllib.request.Request(BASE + path, method=method)
    if body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    if email:
        r.add_header("X-User-Email", email)
    if plan:
        r.add_header("X-Plan-Slug", plan)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            raw = resp.read().decode()
            try:
                return resp.status, json.loads(raw)
            except Exception:
                return resp.status, {"raw": raw[:300]}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {"raw": ""}
    except Exception as e:
        return 0, {"error": str(e)}


def kill_stale_server(port):
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return
    for line in out.splitlines():
        if f":{port} " in line or f":{port}\t" in line:
            parts = line.split()
            pid = None
            for p in parts:
                if p.startswith("pid="):
                    pid = p.split("=", 1)[1].strip(",")
            if pid:
                subprocess.run(["kill", pid], capture_output=True, timeout=10)


def reset_limits(ip="203.0.113.254"):
    code, _ = req("POST", "/api/admin/rate-limits/reset",
                 headers={**ADMIN, "X-Forwarded-For": ip})
    return code == 200


def _admin_credential_json():
    """Test admin credential record for the SHORTSAGE_ADMIN_CREDENTIALS_JSON
    bootstrap: hash + salt only, never a plaintext password."""
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login():
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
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


DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_BRANDKIT_DATA_DIR",
    "SHORTSAGE_CAPTIONS_DATA_DIR", "SHORTSAGE_CONNECTIONS_DATA_DIR",
    "SHORTSAGE_COUNTRY_DATA_DIR", "SHORTSAGE_CREDITS_DATA_DIR",
    "SHORTSAGE_CUSTOM_AI_DATA_DIR", "SHORTSAGE_DEVICES_DATA_DIR",
    "SHORTSAGE_EMAIL_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_PUBLISH_JOBS_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR", "SHORTSAGE_RATIOS_DATA_DIR",
    "SHORTSAGE_RECOVERY_PIN_DATA_DIR", "SHORTSAGE_REFERRALS_DATA_DIR",
    "SHORTSAGE_SIGNED_URLS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_WORKSPACES_DATA_DIR",
    "SHORTSAGE_YOUTUBE_DATA_DIR", "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_TOPUPS_DATA_DIR",
]


def build_env(tmp):
    env = dict(os.environ, ADMIN_TOKEN="<redacted>", PYTHONUNBUFFERED="1",
               SHORTSAGE_ADMIN_CREDENTIALS_JSON=_admin_credential_json())
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        env[var] = ""
    for var in DATA_DIR_VARS:
        env[var] = str(tmp)
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmp / "uploads")
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    env["APP_URL"] = BASE
    return env


def start_server(tmp):
    kill_stale_server(PORT)
    env = build_env(tmp)
    log_f = open(tmp / "uvicorn.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(BACKEND / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=BACKEND, env=env, stdout=log_f, stderr=subprocess.STDOUT, text=True)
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
    if not ok:
        try:
            proc.terminate()
        except Exception:
            pass
        raise RuntimeError("could not start test server")
    return proc


def stop_server(proc):
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=10)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


# --- Call sequences the client produces (same paths, same order) -----
# The per-clip editor calls use a clip id that was never rendered:
# they 404, but the rate limiter counts the request before the
# handler runs, so they still spend budget — exactly like the real
# page's editor calls do when the clip exists (200). The assertions
# below only count 429s for these; 200 vs 404 is not asserted.

def old_mount_calls(pid):
    """The 11 separate reads the project page fired on mount."""
    return [
        ("GET", f"/api/projects/{pid}"),
        ("GET", "/api/plans"),
        ("GET", f"/api/clips/{pid}/ratio"),
        ("GET", f"/api/projects/{pid}/analysis"),
        ("GET", f"/api/projects/{pid}/pro-wait"),
        ("GET", f"/api/projects/{pid}/clips"),
        ("GET", f"/api/projects/{pid}/combined"),
        ("GET", "/api/flags"),
        ("GET", "/api/recipes"),
        ("GET", "/api/transcription-quality"),
        ("GET", "/api/caption-style"),
    ]


def editor_calls():
    """What the per-clip editors fire on mount (one rendered clip)."""
    return [
        ("GET", f"/api/clips/{FAKE_CLIP}/reframe"),
        ("GET", f"/api/clips/{FAKE_CLIP}/reframe/preview-frame?t=0"),
        ("GET", f"/api/clips/{FAKE_CLIP}/translations"),
        ("GET", "/api/transcription/languages"),
        ("GET", f"/api/clips/{FAKE_CLIP}/broll"),
        ("GET", f"/api/clips/{FAKE_CLIP}/library"),
        ("GET", "/api/media-library"),
        ("GET", "/api/media-library/provider-status"),
    ]


def nav_calls():
    """Layout calls that ride along with every page load."""
    return [
        ("GET", "/api/me/api-access"),
        ("GET", "/api/notifications/unread-count"),
        ("GET", "/api/workspaces"),
    ]


def fire(calls, email, ip, label=""):
    """Fire a sequence as one user from one IP; return statuses."""
    headers = {"X-Forwarded-For": ip}
    statuses = []
    for method, path in calls:
        status, _ = req(method, path, email=email, headers=headers)
        statuses.append(status)
    return statuses


def main():
    tmp = Path(tempfile.mkdtemp(prefix="self429_"))
    proc = start_server(tmp)
    try:
        return run(tmp)
    finally:
        stop_server(proc)


def run(tmp):
    # --- Setup: one real project on the Free plan -------------------
    print("setup: create a Free project")
    reset_limits()
    status, body = req("POST", "/api/projects",
                       {"name": "self429 project", "plan_slug": "starter"},
                       email=FREE_USER, headers={"X-Forwarded-For": "203.0.113.1"})
    check("create project -> 201", status == 201, f"got {status}: {body}")
    if status != 201:
        return 1
    pid = body["id"]

    # --- 1. Bootstrap shape + access --------------------------------
    print("1. bootstrap endpoint")
    reset_limits()
    h = {"X-Forwarded-For": "203.0.113.2"}
    status, b = req("GET", f"/api/projects/{pid}/bootstrap", email=FREE_USER, headers=h)
    check("bootstrap as owner -> 200", status == 200, f"got {status}")
    if status == 200:
        for key in ("project", "plan", "ratio", "analysis", "pro_wait",
                    "clips", "combined", "flags", "recipes",
                    "transcription_quality", "caption_style"):
            check(f"bootstrap has {key}", key in b, str(list(b.keys())))
        check("bootstrap project id matches", b.get("project", {}).get("id") == pid)
        check("bootstrap plan is the project's plan (starter)",
              (b.get("plan") or {}).get("slug") == "starter", str(b.get("plan")))
        check("bootstrap ratio defaults to 9:16",
              (b.get("ratio") or {}).get("ratio") == "9:16", str(b.get("ratio")))
        check("bootstrap analysis is null before analyse", b.get("analysis") is None)
        check("bootstrap pro_wait is null (never waited)", b.get("pro_wait") is None)
        check("bootstrap clips/combined are empty lists",
              b.get("clips") == [] and b.get("combined") == [])
        check("bootstrap flags is a dict", isinstance(b.get("flags"), dict))
        check("bootstrap recipes is a list", isinstance(b.get("recipes"), list))
        check("bootstrap transcription_quality has default_quality",
              "default_quality" in (b.get("transcription_quality") or {}))
        check("bootstrap caption_style has word_captions_enabled",
              "word_captions_enabled" in (b.get("caption_style") or {}))
        # The bootstrap returns the SAME data the separate calls did.
        _, proj = req("GET", f"/api/projects/{pid}", email=FREE_USER, headers=h)
        check("bootstrap project == GET project",
              b.get("project", {}).get("name") == proj.get("name")
              and b.get("project", {}).get("plan_slug") == proj.get("plan_slug"))
        _, flags = req("GET", "/api/flags", email=FREE_USER, headers=h)
        check("bootstrap flags == GET flags", b.get("flags") == flags.get("flags"))
        _, recipes = req("GET", "/api/recipes", email=FREE_USER, headers=h)
        check("bootstrap recipes == GET recipes", b.get("recipes") == recipes.get("recipes"))
    status, _ = req("GET", f"/api/projects/{pid}/bootstrap", email=OTHER_USER, headers=h)
    # Same gate as GET /api/projects/{id}: a project with no workspace
    # keeps the old owner rule — 403 for another account (workspace
    # projects 404 for non-members instead).
    check("bootstrap as another user -> 403 (same as GET project)", status == 403, f"got {status}")
    status, _ = req("GET", "/api/projects/does-not-exist/bootstrap", email=FREE_USER, headers=h)
    check("bootstrap unknown project -> 404", status == 404, f"got {status}")

    # --- 2. The OLD load pattern trips 429 --------------------------
    # One load + 30 s of 2 s polling during an active job = 39 calls
    # (the exact count observed live on 2026-11-26); a second load in
    # the same minute pushes the Free 60/min budget over the edge.
    print("2. old load pattern (11 mount calls + editors + 2s polling)")
    reset_limits()
    ip_old = "203.0.113.10"
    # The loads must run as the project OWNER (FREE_USER): a different
    # account 403s on the project reads, which is not the page's load.
    # The sections stay isolated by the reset above + a distinct IP
    # (the global burst bucket is per-IP; the general bucket is
    # per-user and the reset clears it).
    user_old = FREE_USER
    load_old = (old_mount_calls(pid) + editor_calls()
                + [("GET", f"/api/clips/{FAKE_CLIP}/thumbnail")]
                + nav_calls()
                + [("GET", "/api/jobs/job_nope/progress")])
    polls_2s = [("GET", "/api/jobs/job_nope/progress")] * 15
    s1 = fire(load_old, user_old, ip_old)
    s1 += fire(polls_2s, user_old, ip_old)
    check("old pattern: first load + 30s polling fires 39 calls",
          len(s1) == 39, f"fired {len(s1)}")
    check("old pattern: first load has no 500s",
          all(s < 500 for s in s1), str([s for s in s1 if s >= 500][:5]))
    s2 = fire(load_old, user_old, ip_old)
    s2 += fire(polls_2s[:3], user_old, ip_old)
    check("old pattern: second load in the same minute 429s",
          any(s == 429 for s in s2),
          f"second-load statuses: {sorted(set(s2))} (no 429 — budget model wrong?)")

    # --- 3. The NEW load pattern stays clean ------------------------
    # Bootstrap (1) + editors (8) + thumbnail (1) + nav (3) +
    # LiveProgress first snapshot (1) = 14 per load; polling at 4 s
    # is 8 calls per 30 s. Two loads + polling in one minute = 36.
    print("3. new load pattern (bootstrap + 4s polling)")
    reset_limits()
    ip_new = "203.0.113.11"
    user_new = FREE_USER  # owner, as in section 2 (reset + new IP isolate it)
    load_new = ([("GET", f"/api/projects/{pid}/bootstrap")]
                + editor_calls()
                + [("GET", f"/api/clips/{FAKE_CLIP}/thumbnail")]
                + nav_calls()
                + [("GET", "/api/jobs/job_nope/progress")])
    polls_4s = [("GET", "/api/jobs/job_nope/progress")] * 8
    n1 = fire(load_new, user_new, ip_new)
    n1 += fire(polls_4s, user_new, ip_new)
    check("new pattern: first load + 30s polling fires 22 calls",
          len(n1) == 22, f"fired {len(n1)}")
    n2 = fire(load_new, user_new, ip_new)
    n2 += fire(polls_4s[:3], user_new, ip_new)
    all_new = n1 + n2
    check("new pattern: two loads + polling in one minute: zero 429s",
          all(s != 429 for s in all_new),
          f"429s at positions {[i for i, s in enumerate(all_new) if s == 429]}")
    check("new pattern: no 500s anywhere",
          all(s < 500 for s in all_new), str([s for s in all_new if s >= 500][:5]))
    check("new pattern: bootstrap itself is 200 on both loads",
          n1[0] == 200 and n2[0] == 200, f"got {n1[0]} / {n2[0]}")

    # --- 3b. Dashboard load stays under budget ----------------------
    print("3b. dashboard load (deduped: usage/plans once each)")
    reset_limits()
    ip_dash = "203.0.113.12"
    user_dash = "self429-dash@test.com"
    dash_load = [
        ("GET", "/api/usage"),
        ("GET", "/api/billing/subscription"),
        ("GET", "/api/me/storage"),
        ("GET", "/api/projects"),
        ("GET", "/api/plans"),
        ("GET", "/api/flags"),
        ("GET", "/api/me/api-access"),
        ("GET", "/api/notifications/unread-count"),
        ("GET", "/api/workspaces"),
    ]
    d1 = fire(dash_load, user_dash, ip_dash)
    d2 = fire(dash_load, user_dash, ip_dash)
    check("dashboard: two loads in one minute: zero 429s",
          all(s != 429 for s in d1 + d2),
          f"429s at {[i for i, s in enumerate(d1 + d2) if s == 429]}")
    check("dashboard: all reads succeed", all(s == 200 for s in d1 + d2),
          f"statuses: {sorted(set(d1 + d2))}")

    # --- 4. Abuse still bites ---------------------------------------
    print("4. limits still bite for real abuse")
    reset_limits()
    ip_flood = "203.0.113.20"
    user_flood = "self429-flood@test.com"
    flood = fire([("GET", "/api/projects")] * 61, user_flood, ip_flood)
    check("general flood: 60 allowed, 61st is 429",
          flood[:60] == [200] * 60 and flood[60] == 429,
          f"first-60 ok={flood[:60] == [200] * 60}, 61st={flood[60]}")
    reset_limits()
    ip_login = "203.0.113.21"
    login_email = "self429-login@test.com"
    login_statuses = []
    for _ in range(6):
        s, _ = req("POST", "/api/auth/login",
                   {"email": login_email, "password": "Wrong!234567890"},
                   headers={"X-Forwarded-For": ip_login})
        login_statuses.append(s)
    check("login burst: first 5 are not 429, 6th is 429",
          all(s != 429 for s in login_statuses[:5]) and login_statuses[5] == 429,
          f"statuses: {login_statuses}")

    # --- 5. Admin /api/admin/me under a normal admin load -----------
    print("5. admin identity check under a normal admin load")
    reset_limits()
    admin_calls = ([("GET", "/api/admin/me")] * 5
                   + [("GET", "/api/admin/rate-limits")] * 2
                   + [("GET", "/api/admin/flags")] * 2)
    a_statuses = []
    for method, path in admin_calls:
        s, _ = req(method, path, headers=ADMIN)
        a_statuses.append(s)
    check("admin: 5x admin/me + admin reads, zero 429s",
          all(s != 429 for s in a_statuses),
          f"statuses: {sorted(set(a_statuses))}")
    check("admin: admin/me is 200", a_statuses[0] == 200, f"got {a_statuses[0]}")

    print(f"\nSelf-429 tests: {passed} passed, {failed} failed")
    if failures:
        print("FAILURES:")
        for f in failures:
            print(f"  - {f}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
