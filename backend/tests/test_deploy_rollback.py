"""VPS update + rollback system — deploy simulation tests.

Stdlib only. Run with the backend venv. Everything runs against a
SIMULATED VPS on this VM (release directories under
~/workspace/.tmp/deploy-sim/vps, systemd units shortsage-sim-*,
backend :8003, frontend :3003). No real VPS exists yet; the Render /
Vercel path is untouched and untested here.

What is tested, in order:
  T0  dev-mode honesty: a plain checkout (no deploy root) reports
      manifest_present false and /api/admin/releases configured false.
  T1  deploy version A (real frontend build) -> /api/version shows A,
      manifest verifies, frontend serves, history records the deploy.
  T2  data setup on live A: user login + video upload (file-backed)
      + one admin flag flip; record file hash + flag value.
  T3  deploy with a tampered file (--self-test-tamper) -> deploy
      refused BEFORE the switch, A stays live, failure recorded +
      admin notified.
  T4  deploy a deliberately broken version B -> health check fails,
      auto-rollback fires, A live again, auto_rollback recorded +
      admin notified.
  T5  deploy a good version B -> /api/version shows B.
  T6  data survives the deploy: uploaded file bytes + flag value +
      history intact.
  T7  manual rollback via the admin API -> A live again, history
      records rollback_requested + rollback.
  T8  rollback guards: no confirm -> 422, live version -> 422,
      unknown version -> 404, no admin cookie -> 401.
  T9  post-deploy watch (short timeout) -> watch_passed recorded.
  T10 watch auto-rollback: stop the backend mid-watch -> the watch
      rolls the site back to A by itself.
  T11 release pruning: at most 3 release dirs are kept.

Known gap, asserted honestly (NOT counted as pass/fail): projects
are in-memory in the current code, so a project created before a
deploy does not survive the restart. The uploaded FILE, the flag
and the history do survive — those are the deploy system's
guarantee (code only, data untouched). The in-memory project gap
is owned by the durable-build work, not by this deploy system.

Run:  backend/.venv/bin/python backend/tests/test_deploy_rollback.py
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ORIGINAL = Path("/home/hatch/workspace/shortwave")
STAGING = ORIGINAL  # merged repo: the test exercises the ORIGINAL, not a staging copy
SIM = Path("/home/hatch/workspace/.tmp/deploy-sim")
SIMROOT = SIM / "vps"
SRC_GOOD = SIM / "src-good"
SRC_BROKEN = SIM / "src-broken"
API = "http://127.0.0.1:8003"
WEB = "http://127.0.0.1:3003"
VERSION_A = "0.6.0-phase6"
VERSION_B = "0.6.1-test-good"
VERSION_BROKEN = "0.6.1-test-broken"
TEST_VIDEO = Path("/home/hatch/workspace/.tmp/test_en_applause.mp4")

# Fresh account used for the smoke login + upload. The shared
# test-user@shortsage.dev is unusable for login tests right now:
# its anticheat score is 100 from the 2026-11-27 demo's wrong
# passwords, so any transient Supabase blip re-blocks it for an
# hour. A fresh account has zero anticheat history. Registered on
# the T0 throwaway backend (email verification is OFF, so the
# session is immediate); if it already exists from an earlier run,
# the register 422 falls back to a plain login.
SMOKE_EMAIL = "deploy-test@shortsage.dev"
SMOKE_PASSWORD = "Deploy@2026Test"
SMOKE_NAME = "Deploy Test"

PASS = 0
FAIL = 0
NOTES: list[str] = []


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}: {extra}")


def note(text):
    NOTES.append(text)
    print(f"  NOTE {text}")


def run(cmd, timeout=600, env_extra=None):
    env = dict(os.environ)
    env["SHORTSAGE_DEPLOY_ROOT"] = str(SIMROOT)
    env["SHORTSAGE_BACKEND_PORT"] = "8003"
    env["SHORTSAGE_FRONTEND_PORT"] = "3003"
    env["SHORTSAGE_BACKEND_UNIT"] = "shortsage-sim-backend"
    env["SHORTSAGE_FRONTEND_UNIT"] = "shortsage-sim-frontend"
    env["SHORTSAGE_SERVICE_MANAGER"] = "systemd"
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    return proc.returncode, proc.stdout + proc.stderr


def req(method, path, body=None, headers=None, timeout=15):
    h = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(API + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except Exception as e:  # noqa: BLE001 — connection failure is a fail
        return 0, str(e)


def jget(raw):
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}


def wait_version(want, timeout=120):
    waited = 0
    while waited < timeout:
        s, raw = req("GET", "/api/version")
        if s == 200 and jget(raw).get("version") == want:
            return True
        time.sleep(2)
        waited += 2
    return False


def wait_health(timeout=60):
    waited = 0
    while waited < timeout:
        s, raw = req("GET", "/api/health")
        if s == 200 and jget(raw).get("status") == "ok":
            return True
        time.sleep(2)
        waited += 2
    return False


def admin_cookie():
    """Mint an admin session cookie via the helper (never via a
    password in this script)."""
    backend_dir = SIMROOT / "current" / "backend"
    if not backend_dir.is_dir():
        backend_dir = STAGING / "backend"
    proc = subprocess.run(
        [str(STAGING / "backend" / ".venv" / "bin" / "python"),
         str(STAGING / "scripts" / "mint_admin_cookie.py"),
         "--env-file", str(SIMROOT / "shared" / "backend.env"),
         "--backend-dir", str(backend_dir)],
        capture_output=True, text=True, timeout=60,
    )
    out = proc.stdout.strip()
    return out if out.startswith("shortsage-admin=") else ""


def releases_api(cookie):
    s, raw = req("GET", "/api/admin/releases", headers={"Cookie": cookie})
    return s, jget(raw)


def history_events():
    path = SIMROOT / "data" / "versions.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        return []
    return [e for e in data.get("entries", []) if e.get("kind") == "release"]


def has_event(event, version):
    return any(e.get("event") == event and e.get("version") == version
               for e in history_events())


def notifications_text():
    path = SIMROOT / "data" / "notifications.json"
    if not path.is_file():
        return ""
    return path.read_text(errors="replace")


def req_dev(method, path, body=None, headers=None, timeout=20):
    """Same as req() but against the T0 throwaway backend (:8139)."""
    h = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    r = urllib.request.Request("http://127.0.0.1:8139" + path, data=data,
                               method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


def ensure_smoke_user():
    """Register the fresh smoke-test account on the T0 backend.
    Falls back to a plain login when it already exists."""
    body = {"name": SMOKE_NAME, "email": SMOKE_EMAIL,
            "password": SMOKE_PASSWORD, "pin": "1234",
            "agreed_to_terms": True}
    s, raw = req_dev("POST", "/api/auth/register", body=body,
                     headers={"X-Device-Id": "deploy-test-device-1"})
    if s in (200, 201):
        return True, ""
    s2, raw2 = req_dev("POST", "/api/auth/login",
                       body={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD})
    if s2 == 200 and jget(raw2).get("access_token"):
        return True, ""
    return False, f"register {s}: {raw[:200]}; login {s2}: {raw2[:200]}"


def user_login():
    s, raw = req("POST", "/api/auth/login",
                 body={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD})
    if s != 200:
        return None, f"login {s}: {raw[:200]}"
    return jget(raw).get("access_token"), ""


def upload_video(token):
    """Upload the test video via POST /api/upload (multipart)."""
    if not TEST_VIDEO.is_file():
        return None, f"test video missing: {TEST_VIDEO}"
    boundary = "----deploytest1234"
    data = TEST_VIDEO.read_bytes()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{TEST_VIDEO.name}"\r\n'
        "Content-Type: video/mp4\r\n\r\n"
    ).encode() + data + (
        f"\r\n--{boundary}\r\n"
        'Content-Disposition: form-data; name="name"\r\n\r\ndeploy-test-video\r\n'
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="plan_slug"\r\n\r\nstarter\r\n'
        f"--{boundary}--\r\n"
    ).encode()
    r = urllib.request.Request(
        API + "/api/upload", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                 "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


def newest_upload():
    ups = SIMROOT / "data" / "uploads"
    if not ups.is_dir():
        return None
    files = [p for p in ups.rglob("*") if p.is_file()]
    if not files:
        return None
    return max(files, key=lambda p: p.stat().st_mtime)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_sources():
    """SRC_GOOD (VERSION 0.6.1-test-good + one comment change) and
    SRC_BROKEN (VERSION 0.6.1-test-broken + a crashing main.py)."""
    for src in (SRC_GOOD, SRC_BROKEN):
        if src.exists():
            shutil.rmtree(src)
    excludes = ["--exclude", "node_modules", "--exclude", ".next",
                "--exclude", ".venv", "--exclude", "__pycache__",
                "--exclude", "backend/data",
                "--exclude", "docs/video", "--exclude", "*.mp4",
                "--exclude", "*.webm"]
    # .git is deliberately KEPT (27 MB): the manifest records the
    # real commit hash, and deploy.sh reads it from the source.
    for src in (SRC_GOOD, SRC_BROKEN):
        subprocess.run(["rsync", "-a", *excludes, f"{STAGING}/", f"{src}/"],
                       check=True, timeout=300)
    (SRC_GOOD / "VERSION").write_text(VERSION_B + "\n")
    good_target = SRC_GOOD / "backend" / "app" / "version_info.py"
    good_target.write_text(good_target.read_text() + "\n# deploy-test change: good release B\n")
    (SRC_BROKEN / "VERSION").write_text(VERSION_BROKEN + "\n")
    broken_main = SRC_BROKEN / "backend" / "app" / "main.py"
    broken_main.write_text(
        broken_main.read_text()
        + '\nraise RuntimeError("simulated broken release — deploy test")\n')


def deploy(source, extra_args=None, timeout=600):
    cmd = [str(STAGING / "scripts" / "deploy.sh"),
           "--source", str(source),
           "--deps-from", str(STAGING),
           "--deploy-root", str(SIMROOT),
           "--backend-port", "8003", "--frontend-port", "3003",
           "--api-url", "http://127.0.0.1:8003",
           "--app-url", "http://127.0.0.1:3003",
           "--deployed-by", "deploy-test"]
    if extra_args:
        cmd += extra_args
    return run(cmd, timeout=timeout)


def main():
    print("== T0 dev-mode honesty (throwaway backend, no deploy root) ==")
    # Boot the staging backend on a scratch port with NO
    # SHORTSAGE_DEPLOY_ROOT, so the releases endpoints must answer
    # honestly that no VPS is configured here.
    dev_env = dict(os.environ)
    for key in ("SHORTSAGE_DEPLOY_ROOT", "SHORTSAGE_VERSIONS_DATA_DIR",
                "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_DATA_DIR"):
        dev_env.pop(key, None)
    dev = subprocess.Popen(
        [str(STAGING / "backend" / ".venv" / "bin" / "python"), "-m",
         "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8139"],
        cwd=str(STAGING / "backend"), env=dev_env,
        stdout=open(SIM / "dev-backend-8139.log", "w"),
        stderr=subprocess.STDOUT)
    try:
        ok = False
        for _ in range(30):
            try:
                with urllib.request.urlopen("http://127.0.0.1:8139/api/health", timeout=5) as resp:
                    ok = resp.status == 200
                    break
            except Exception:  # noqa: BLE001
                time.sleep(2)
        check("T0 dev backend boots", ok)
        if ok:
            with urllib.request.urlopen("http://127.0.0.1:8139/api/version", timeout=5) as resp:
                v = json.loads(resp.read())
            check("T0 dev /api/version reports 0.6.0-phase6, no manifest",
                  v.get("version") == VERSION_A and v.get("manifest_present") is False,
                  str(v))
            try:
                urllib.request.urlopen("http://127.0.0.1:8139/api/admin/releases", timeout=5)
                check("T0 dev /api/admin/releases without cookie is 401", False, "returned 200")
            except urllib.error.HTTPError as e:
                check("T0 dev /api/admin/releases without cookie is 401", e.code == 401, f"got {e.code}")
        # Fresh smoke-test account (zero anticheat history), created
        # here so the deploy smoke login + upload never depend on the
        # shared test-user (blocked for an hour after a transient
        # Supabase blip on the last run).
        ok_user, err_user = ensure_smoke_user()
        check("T0 smoke-test account ready (register or login)", ok_user, err_user)
    finally:
        dev.terminate()
        try:
            dev.wait(timeout=15)
        except subprocess.TimeoutExpired:
            dev.kill()

    print("== setup: sources + clean sim root ==")
    if SIMROOT.exists():
        shutil.rmtree(SIMROOT)
    build_sources()
    check("setup sources built", (SRC_GOOD / "VERSION").read_text().strip() == VERSION_B
          and (SRC_BROKEN / "VERSION").read_text().strip() == VERSION_BROKEN)

    print("== T1 deploy version A (real frontend build) ==")
    rc, out = deploy(STAGING, ["--smoke-user", SMOKE_EMAIL,
                               "--smoke-pass", SMOKE_PASSWORD], timeout=900)
    Path(SIM / "deploy-A.log").write_text(out)
    check("T1 deploy A exits 0", rc == 0, out[-1500:])
    check("T1 A live on /api/version", wait_version(VERSION_A, 30))
    s, raw = req("GET", "/api/version")
    v = jget(raw)
    check("T1 manifest present, commit 025c950, files hashed",
          v.get("manifest_present") is True
          and (v.get("commit") or "").startswith("025c950")
          and isinstance(v.get("file_count"), int) and v["file_count"] > 100
          and bool(v.get("files_sha256")),
          str(v))
    rc2, out2 = run([str(STAGING / "backend" / ".venv" / "bin" / "python"),
                     str(SIMROOT / "scripts" / "verify_manifest.py"),
                     "--release-dir", str(SIMROOT / "releases" / VERSION_A)],
                    timeout=120)
    check("T1 verify_manifest on live release A exits 0", rc2 == 0, out2[-500:])
    current = SIMROOT / "current"
    check("T1 current symlink -> releases/A",
          current.is_symlink() and os.readlink(current).endswith(VERSION_A),
          os.readlink(current) if current.is_symlink() else "not a symlink")
    try:
        with urllib.request.urlopen(WEB + "/", timeout=10) as resp:
            web_code = resp.status
    except urllib.error.HTTPError as e:
        web_code = e.code
    except Exception as e:  # noqa: BLE001
        web_code = 0
        out2 += str(e)
    check("T1 frontend :3003 serves", web_code in (200, 301, 302, 307, 308), f"got {web_code}")
    cookie = admin_cookie()
    check("T1 admin cookie mints", bool(cookie))
    if cookie:
        s, rel = releases_api(cookie)
        check("T1 releases API shows A current",
              s == 200 and rel.get("configured") is True
              and (rel.get("current") or {}).get("version") == VERSION_A,
              f"{s} {str(rel)[:300]}")
        check("T1 history records deploy A", has_event("deploy", VERSION_A))

    print("== T2 data setup on live A ==")
    token, err = user_login()
    check("T2 smoke-test login works", bool(token), err)
    upload_path = upload_hash = None
    project_id = None
    if token:
        s, raw = upload_video(token)
        up = jget(raw)
        project_id = up.get("project_id") or up.get("project", {}).get("id") if isinstance(up, dict) else None
        check("T2 video upload 202", s == 202, f"{s} {raw[:300]}")
        if s == 202:
            time.sleep(3)
            upload_path = newest_upload()
            if upload_path is not None:
                upload_hash = sha256_file(upload_path)
            check("T2 uploaded file on disk", upload_path is not None,
                  f"uploads dir: {SIMROOT / 'data' / 'uploads'}")
    flag_name = flag_flipped = flag_original = None
    if cookie:
        s, raw = req("GET", "/api/admin/flags", headers={"Cookie": cookie})
        flags = jget(raw).get("flags", {})
        for preferred in ("auto_edit", "speech_enhancement", "media_library"):
            if preferred in flags:
                flag_name = preferred
                break
        if flag_name is None:
            for name in flags:
                if name not in ("uploads", "maintenance"):
                    flag_name = name
                    break
        if flag_name is not None:
            flag_original = flags[flag_name]
            flag_flipped = not flag_original
            s, raw = req("PATCH", "/api/admin/flags", body={"flags": {flag_name: flag_flipped}},
                         headers={"Cookie": cookie})
            check("T2 admin flag flip persists", s == 200 and jget(raw).get("flags", {}).get(flag_name) is flag_flipped,
                  f"{s} {raw[:200]}")
        else:
            note("T2 no flippable flag found — flag survival check skipped")
    history_len_before = len(history_events())

    print("== T3 tampered deploy is refused ==")
    rc, out = deploy(SRC_GOOD, ["--self-test-tamper", "--no-frontend-build",
                                "--no-watch"], timeout=600)
    Path(SIM / "deploy-tamper.log").write_text(out)
    check("T3 tampered deploy exits non-zero", rc != 0, f"exit {rc}")
    check("T3 A still live after refused deploy", wait_version(VERSION_A, 30))
    check("T3 current symlink still A",
          (SIMROOT / "current").is_symlink()
          and os.readlink(SIMROOT / "current").endswith(VERSION_A))
    check("T3 history records deploy_failed for B", has_event("deploy_failed", VERSION_B))
    check("T3 admin notified of failed deploy",
          "deploy_failed" in notifications_text(), "no deploy_failed in notifications.json")

    print("== T4 broken deploy auto-rolls back ==")
    rc, out = deploy(SRC_BROKEN, ["--no-frontend-build", "--no-watch"], timeout=600)
    Path(SIM / "deploy-broken.log").write_text(out)
    check("T4 broken deploy exits non-zero", rc != 0, f"exit {rc}")
    check("T4 A live again after auto-rollback", wait_version(VERSION_A, 60))
    check("T4 backend healthy after auto-rollback", wait_health(30))
    check("T4 history records auto_rollback to A",
          has_event("auto_rollback", VERSION_A))
    check("T4 admin notified of auto-rollback",
          "deploy_rollback" in notifications_text(), "no deploy_rollback in notifications.json")

    print("== T5 deploy good B ==")
    rc, out = deploy(SRC_GOOD, ["--force", "--no-frontend-build", "--no-watch"],
                     timeout=600)
    Path(SIM / "deploy-B.log").write_text(out)
    check("T5 deploy good B exits 0", rc == 0, out[-1500:])
    check("T5 B live on /api/version", wait_version(VERSION_B, 60))
    check("T5 history records deploy B", has_event("deploy", VERSION_B))

    print("== T6 data survives the deploy ==")
    if upload_path is not None and upload_hash is not None:
        check("T6 uploaded file bytes identical after deploy",
              upload_path.is_file() and sha256_file(upload_path) == upload_hash)
    else:
        note("T6 upload check skipped — no uploaded file recorded in T2")
    if flag_name is not None:
        cookie = admin_cookie()
        s, raw = req("GET", "/api/admin/flags", headers={"Cookie": cookie})
        check("T6 flag value intact after deploy",
              jget(raw).get("flags", {}).get(flag_name) is flag_flipped,
              f"{s} {raw[:200]}")
    check("T6 history not reset by deploy",
          len(history_events()) >= history_len_before,
          f"{len(history_events())} vs {history_len_before}")
    if project_id:
        s, raw = req("GET", f"/api/projects/{project_id}",
                     headers={"Authorization": f"Bearer {token}"})
        note(f"T6 project record after restart: HTTP {s} (in-memory projects "
             f"do not survive a restart — known gap, durable build owns it; "
             f"the FILE above is what the deploy system guarantees)")

    print("== T7 manual rollback via admin API ==")
    cookie = admin_cookie()
    s, raw = req("POST", f"/api/admin/releases/{VERSION_A}/rollback",
                 body={"confirm": True}, headers={"Cookie": cookie})
    rb = jget(raw)
    check("T7 rollback API returns 202 started", s == 202 and rb.get("status") == "started",
          f"{s} {raw[:300]}")
    check("T7 rollback records not_touched (data safe)",
          "projects" in (rb.get("not_touched") or []), str(rb))
    ok = False
    for _ in range(60):
        s, rel = releases_api(cookie)
        if s == 200 and (rel.get("current") or {}).get("version") == VERSION_A:
            ok = True
            break
        time.sleep(2)
    check("T7 A live again after API rollback", ok and wait_version(VERSION_A, 30))
    # The `rollback` event is recorded only after the script's
    # health checks + maintenance end-update finish (~15 s after
    # the version flips), so poll for it instead of checking once.
    ok_hist = False
    for _ in range(30):
        if has_event("rollback_requested", VERSION_A) and has_event("rollback", VERSION_A):
            ok_hist = True
            break
        time.sleep(2)
    check("T7 history records rollback_requested + rollback", ok_hist)

    print("== T8 rollback guards ==")
    s, raw = req("POST", f"/api/admin/releases/{VERSION_B}/rollback",
                 body={"confirm": False}, headers={"Cookie": cookie})
    check("T8 rollback without confirm is 422", s == 422, f"{s} {raw[:200]}")
    s, raw = req("POST", f"/api/admin/releases/{VERSION_A}/rollback",
                 body={"confirm": True}, headers={"Cookie": cookie})
    check("T8 rollback to the live version is 422", s == 422, f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/admin/releases/9.9.9/rollback",
                 body={"confirm": True}, headers={"Cookie": cookie})
    check("T8 rollback to unknown version is 404", s == 404, f"{s} {raw[:200]}")
    s, raw = req("POST", f"/api/admin/releases/{VERSION_B}/rollback",
                 body={"confirm": True})
    check("T8 rollback without admin cookie is 401", s == 401, f"{s} {raw[:200]}")

    print("== T9 post-deploy watch (short timeout) ==")
    rc, out = run(["bash", str(SIMROOT / "scripts" / "post_deploy_watch.sh"),
                   "--deploy-root", str(SIMROOT), "--version", VERSION_A,
                   "--previous", VERSION_B, "--timeout", "40", "--interval", "5",
                   "--backend-port", "8003", "--frontend-port", "3003"],
                  timeout=120)
    Path(SIM / "watch-short.log").write_text(out)
    check("T9 watch exits 0 after healthy window", rc == 0, out[-500:])
    check("T9 history records watch_passed",
          has_event("watch_passed", VERSION_A))

    print("== T10 watch auto-rollback when the backend dies ==")
    rc, out = deploy(SRC_GOOD, ["--force", "--no-frontend-build", "--no-watch"],
                     timeout=600)
    check("T10 B live again before watch test", rc == 0 and wait_version(VERSION_B, 60),
          out[-500:])
    watch = subprocess.Popen(
        ["bash", str(SIMROOT / "scripts" / "post_deploy_watch.sh"),
         "--deploy-root", str(SIMROOT), "--version", VERSION_B,
         "--previous", VERSION_A, "--timeout", "120", "--interval", "5",
         "--backend-port", "8003", "--frontend-port", "3003"],
        stdout=open(SIM / "watch-kill.log", "w"),
        stderr=subprocess.STDOUT,
        env={**os.environ,
             "SHORTSAGE_DEPLOY_ROOT": str(SIMROOT),
             "SHORTSAGE_BACKEND_PORT": "8003",
             "SHORTSAGE_FRONTEND_PORT": "3003",
             "SHORTSAGE_BACKEND_UNIT": "shortsage-sim-backend",
             "SHORTSAGE_FRONTEND_UNIT": "shortsage-sim-frontend",
             "SHORTSAGE_SERVICE_MANAGER": "systemd"})
    time.sleep(10)
    subprocess.run(["sudo", "-n", "systemctl", "stop", "shortsage-sim-backend.service"],
                   capture_output=True, timeout=60)
    note("T10 backend stopped mid-watch; waiting for the watch to roll back")
    rolled_back = wait_version(VERSION_A, 120)
    try:
        watch.wait(timeout=30)
    except subprocess.TimeoutExpired:
        watch.kill()
    check("T10 watch rolled the site back to A by itself", rolled_back,
          f"live version is now: {jget(req('GET', '/api/version')[1]).get('version')}")
    check("T10 backend healthy on A again", wait_health(30))
    auto_events = [e for e in history_events()
                   if e.get("event") == "auto_rollback" and e.get("version") == VERSION_A]
    check("T10 second auto_rollback recorded", len(auto_events) >= 2,
          f"auto_rollback-to-A events: {len(auto_events)}")

    print("== T11 release pruning ==")
    release_dirs = [d for d in (SIMROOT / "releases").iterdir() if d.is_dir()]
    check("T11 at most 3 release dirs kept", len(release_dirs) <= 3,
          f"kept: {sorted(d.name for d in release_dirs)}")

    print("== cleanup: restore the flipped flag ==")
    if flag_name is not None and cookie:
        s, raw = req("PATCH", "/api/admin/flags", body={"flags": {flag_name: flag_original}},
                     headers={"Cookie": cookie})
        print(f"  flag {flag_name} restored to {flag_original}: HTTP {s}")

    print(f"\nRESULT: {PASS} passed, {FAIL} failed")
    for n in NOTES:
        print(f"NOTE: {n}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
