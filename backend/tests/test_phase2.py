"""Phase 2 tests for ShortSage (stdlib only — run with the backend venv).

Starts a fresh uvicorn on port 8131 with ADMIN_TOKEN=test123 and
exercises the real upload pipeline:
  * unit: ffprobe on a real video + a corrupt file, duration caps,
    upload validation (extension/MIME/double extension), local
    storage round-trip, R2 reporting "not configured";
  * API: POST /api/upload (202, real non-demo job, ffprobe-validated
    to done / 100% with "Video checked — ready for transcription.",
    project "ready" with real duration + resolution), download returns
    the exact bytes, bad files 422, corrupt video fails its job
    honestly (project "failed", stored file deleted), too-long video
    fails its job, upload rate limit (5/hour -> 6th is 429), projects
    list/rename/delete, jobs list + status filter, real jobs can never
    /advance (403), admin storage + queue status.

Distinct X-Forwarded-For IPs isolate each section (the limiter reads
CF-Connecting-IP, then X-Forwarded-For, then the socket address).
Only ONE project is deleted (kept minimal on purpose). The test video files live in /tmp and
are regenerated per run; the uploaded test projects stay in the
local-dev store (they are test data, like the demo project).

Run:  backend/.venv/bin/python backend/tests/test_phase2.py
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

BASE = "http://127.0.0.1:8131"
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

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PASS = 0
FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"  FAIL {name}: {extra}")


def req(method, path, body=None, headers=None, raw_body=None, content_type=None):
    h = dict(headers or {})
    h.setdefault("X-User-Email", "test@shortsage.dev")
    data = raw_body
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    elif content_type:
        h["Content-Type"] = content_type
    r = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:  # noqa: BLE001 — surface as a failed check, not a crash
        return 0, str(e).encode()


def reset_limits() -> bool:
    """Clear the server's rate-limit buckets (admin endpoint) so each
    upload group below starts from a clean per-user bucket. The upload
    rule limits per user AND per IP (5/hour): the happy-path upload
    plus the four 422 bad uploads already fill the shared
    test@shortsage.dev user bucket, so the corrupt / long / rate-limit
    blocks would 429 without a reset between groups."""
    s, _raw = req("POST", "/api/admin/rate-limits/reset", body={}, headers=ADMIN)
    return s == 200


def jget(raw):
    try:
        return json.loads(raw.decode())
    except Exception:  # noqa: BLE001
        return {}


def wait_job(job_id, want_stage=None, want_status=None, timeout=20):
    """Poll a job until it reaches the wanted stage/status (or timeout)."""
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        _s, raw = req("GET", f"/api/jobs/{job_id}/progress")
        last = jget(raw)
        if want_stage and last.get("stage") == want_stage:
            return last
        if want_status and last.get("status") == want_status:
            return last
        time.sleep(0.5)
    return last


def multipart_file(path, filename, mime, extra_fields):
    """Build a multipart/form-data body by hand (stdlib only)."""
    boundary = "----shortsage-test-boundary-1234"
    parts = []
    for key, value in extra_fields.items():
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode()
        )
    data = Path(path).read_bytes()
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
        f"Content-Type: {mime}\r\n\r\n".encode() + data + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def make_video(path, duration, size="640x360", rate=30):
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         f"-i", f"testsrc=duration={duration}:size={size}:rate={rate}",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(path)],
        check=True, timeout=180,
    )


# ---------------------------------------------------------------- unit tests
print("== unit: media / storage / validation ==")
from app import media as media_mod  # noqa: E402
from app import queue as queue_mod  # noqa: E402
from app import security as security_mod  # noqa: E402
from app import storage as storage_mod  # noqa: E402

VIDEO = Path("/tmp/phase2-test-video.mp4")
make_video(VIDEO, 5)
probe = media_mod.probe_video(str(VIDEO))
check("probe-duration-5s", abs(probe["duration_sec"] - 5.0) < 0.1, str(probe))
check("probe-resolution-640x360", probe["width"] == 640 and probe["height"] == 360, str(probe))

CORRUPT = Path("/tmp/phase2-corrupt.mp4")
CORRUPT.write_bytes(b"this is not a video at all, just text bytes")
try:
    media_mod.probe_video(str(CORRUPT))
    check("probe-corrupt-raises", False, "no error raised")
except ValueError as e:
    check("probe-corrupt-raises", "not a readable video" in str(e) or "no video stream" in str(e), str(e))

try:
    media_mod.check_duration(901, 15, "Starter")
    check("duration-over-cap-raises", False, "no error raised")
except ValueError as e:
    check("duration-over-cap-raises", "15 minutes" in str(e), str(e))
try:
    media_mod.check_duration(900, 15, "Starter")
    check("duration-at-cap-ok", True)
except ValueError as e:
    check("duration-at-cap-ok", False, str(e))

ok = security_mod.validate_upload_file("clip.mp4", "video/mp4", 1000, 500)
check("validate-mp4-ok", ok["extension"] == "mp4", str(ok))
for name, fn, mime, size, cap in [
    ("validate-mime-mismatch", "clip.mp4", "image/png", 1000, 500),
    ("validate-double-ext", "clip.mp4.exe", "video/mp4", 1000, 500),
    ("validate-bad-ext", "clip.exe", "video/mp4", 1000, 500),
    ("validate-empty", "clip.mp4", "video/mp4", 0, 500),
    ("validate-too-big", "clip.mp4", "video/mp4", 600 * 1024 * 1024, 500),
    ("validate-traversal", "../clip.mp4", "video/mp4", 1000, 500),
]:
    try:
        security_mod.validate_upload_file(fn, mime, size, cap)
        check(name, False, "no error raised")
    except ValueError:
        check(name, True)

store = storage_mod.LocalStorage()
key = "phase2-test/roundtrip.bin"
store.save_bytes(key, b"hello-storage")
check("local-exists", store.exists(key))
check("local-read", store.read_bytes(key) == b"hello-storage")
check("local-size", store.size(key) == len(b"hello-storage"))
check("local-delete", store.delete(key) and not store.exists(key))
check("local-download-url-none", store.download_url(key) is None)
status = storage_mod.storage_status()
check("storage-backend-local", status["backend"] == "local", str(status))
check("storage-r2-not-configured", status["r2_configured"] is False, str(status))
check("storage-r2-note", "NOT configured" in status["note"], status["note"])
try:
    storage_mod.R2Storage()
    check("r2-raises-when-unconfigured", False, "no error raised")
except ValueError as e:
    check("r2-raises-when-unconfigured", "not configured" in str(e).lower(), str(e))

# Queue: 3 jobs through a counting handler; every job runs. The
# execution order is NOT asserted: 8 worker threads race for the
# single heavy-job slot (max_heavy_jobs default 1), so the slot is
# won in thread-scheduling order, not enqueue order — the queue
# guarantees every job runs, not FIFO execution.
seen = []
queue_mod.register_handler(lambda jid: seen.append(jid))
for i in range(3):
    queue_mod.enqueue(f"phase2-q-{i}")
deadline = time.time() + 10
while len(seen) < 3 and time.time() < deadline:
    time.sleep(0.2)
check("queue-processes-all", sorted(seen) == ["phase2-q-0", "phase2-q-1", "phase2-q-2"], str(seen))
qs = queue_mod.queue_status()
# Default 1: heavy jobs run one at a time on this host (the old
# hardcoded MAX_CONCURRENT_JOBS = 2 became the admin setting
# max_heavy_jobs with default 1 — see queue.py; the admin can raise
# it). The test used to assert 2 and is updated to the default.
check("queue-max-1-default", qs["max_concurrent_jobs"] == 1, str(qs))
check("queue-backend-note", "in-memory" in qs["backend"], qs["backend"])

# ---------------------------------------------------------------- API tests
print("== api: fresh server on :8131 ==")
env = dict(os.environ, ADMIN_TOKEN="test123", SUPABASE_URL="",
           SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
admin_tmpdir = tempfile.mkdtemp(prefix="phase2_admin_")
env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
server = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8131"],
    cwd=str(BACKEND), env=env,
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
try:
    for _ in range(30):
        s, _ = req("GET", "/api/health")
        if s == 200:
            break
        time.sleep(0.5)
    check("server-up", s == 200, f"health status {s}")
    check("admin-login-cookie", admin_login())

    s, raw = req("GET", "/api/version")
    check("version-phase2", jget(raw).get("phase") == 6, raw.decode()[:200])

    # --- happy-path upload (creator plan, 5 s video) ---
    body, ctype = multipart_file(VIDEO, "test-video.mp4", "video/mp4",
                                 {"name": "Phase 2 test video", "plan_slug": "creator"})
    s, raw = req("POST", "/api/upload", raw_body=body, content_type=ctype,
                 headers={"X-Forwarded-For": "10.1.0.1"})
    check("upload-202", s == 202, f"{s} {raw[:300]}")
    up = jget(raw)
    pid = up.get("project", {}).get("id", "")
    jid = up.get("job", {}).get("id", "")
    check("upload-project-id", bool(pid), str(up)[:300])
    check("upload-job-real-not-demo", up.get("job", {}).get("demo") is False, str(up.get("job"))[:300])
    check("upload-storage-local", up.get("storage_backend") == "local", str(up)[:200])
    check("upload-queue-position", up.get("queue_position") in (0, 1), str(up)[:200])

    snap = wait_job(jid, want_status="done", timeout=20)
    check("job-done-100pct", snap.get("status") == "done" and snap.get("stage") == "done" and snap.get("percent") == 100.0, str(snap))
    check("job-message-honest", "ready for transcription" in (snap.get("message") or ""), str(snap))

    s, raw = req("GET", f"/api/projects/{pid}")
    proj = jget(raw)
    check("project-ready", proj.get("status") == "ready", str(proj))
    check("project-duration-5", proj.get("duration_sec") == 5.0, str(proj))
    check("project-resolution", proj.get("width") == 640 and proj.get("height") == 360, str(proj))
    check("project-storage-key", (proj.get("storage_key") or "").startswith("projects/"), str(proj))

    s, raw = req("GET", f"/api/projects/{pid}/download")
    check("download-200-same-bytes", s == 200 and raw == VIDEO.read_bytes(), f"{s} {len(raw)} bytes")

    # Real jobs can never /advance (403) — only demo jobs can.
    s, _raw = req("POST", f"/api/jobs/{jid}/advance")
    check("real-job-advance-403", s == 403, f"{s}")

    # --- projects list / rename ---
    s, raw = req("GET", "/api/projects")
    ids = [p.get("id") for p in jget(raw)] if isinstance(jget(raw), list) else []
    check("projects-list-has-upload", pid in ids and "demo" in ids, str(ids))
    s, raw = req("PATCH", f"/api/projects/{pid}", body={"name": "Renamed video"})
    check("project-rename-200", s == 200 and jget(raw).get("name") == "Renamed video", f"{s} {raw[:200]}")
    s, _raw = req("PATCH", "/api/projects/does-not-exist", body={"name": "x"})
    check("project-rename-404", s == 404, f"{s}")
    s, _raw = req("PATCH", f"/api/projects/{pid}", body={"name": "   "})
    check("project-rename-empty-422", s == 422, f"{s}")

    # --- bad uploads ---
    txt = Path("/tmp/phase2-note.txt")
    txt.write_text("hello, not a video")
    body, ctype = multipart_file(txt, "note.txt", "text/plain", {"plan_slug": "starter"})
    s, _raw = req("POST", "/api/upload", raw_body=body, content_type=ctype,
                  headers={"X-Forwarded-For": "10.1.0.2"})
    check("upload-txt-422", s == 422, f"{s}")
    body, ctype = multipart_file(VIDEO, "video.mp4", "image/png", {"plan_slug": "starter"})
    s, _raw = req("POST", "/api/upload", raw_body=body, content_type=ctype,
                  headers={"X-Forwarded-For": "10.1.0.3"})
    check("upload-mime-mismatch-422", s == 422, f"{s}")
    body, ctype = multipart_file(VIDEO, "video.mp4", "video/mp4", {"plan_slug": "no-such-plan"})
    s, _raw = req("POST", "/api/upload", raw_body=body, content_type=ctype,
                  headers={"X-Forwarded-For": "10.1.0.4"})
    check("upload-unknown-plan-422", s == 422, f"{s}")
    body, ctype = multipart_file(VIDEO, "video.mp4.exe", "video/mp4", {"plan_slug": "starter"})
    s, _raw = req("POST", "/api/upload", raw_body=body, content_type=ctype,
                  headers={"X-Forwarded-For": "10.1.0.5"})
    check("upload-double-ext-422", s == 422, f"{s}")

    # --- corrupt video: accepted (202) then the job FAILS honestly ---
    check("rate-reset-before-corrupt", reset_limits())
    body, ctype = multipart_file(CORRUPT, "corrupt.mp4", "video/mp4", {"plan_slug": "starter"})
    s, raw = req("POST", "/api/upload", raw_body=body, content_type=ctype,
                 headers={"X-Forwarded-For": "10.1.0.6"})
    check("upload-corrupt-202", s == 202, f"{s} {raw[:200]}")
    cup = jget(raw)
    cpid, cjid = cup.get("project", {}).get("id", ""), cup.get("job", {}).get("id", "")
    snap = wait_job(cjid, want_status="failed", timeout=20)
    check("corrupt-job-failed", snap.get("status") == "failed" and bool(snap.get("error")), str(snap))
    # The job flips to failed ~260ms before the project does (the failure
    # notification runs in between), so poll instead of one immediate GET.
    proj_status = None
    deadline = time.time() + 20
    while time.time() < deadline:
        s, raw = req("GET", f"/api/projects/{cpid}")
        proj_status = jget(raw).get("status")
        if proj_status == "failed":
            break
        time.sleep(0.2)
    check("corrupt-project-failed", proj_status == "failed", f"{proj_status} {raw.decode()[:200]}")
    s, _raw = req("GET", f"/api/projects/{cpid}/download")
    check("corrupt-download-404", s == 404, f"{s}")

    # --- too-long video (starter = 15 min cap): 901 s tiny video ---
    LONG = Path("/tmp/phase2-long-video.mp4")
    make_video(LONG, 901, size="64x64", rate=10)
    body, ctype = multipart_file(LONG, "long.mp4", "video/mp4", {"plan_slug": "starter"})
    s, raw = req("POST", "/api/upload", raw_body=body, content_type=ctype,
                 headers={"X-Forwarded-For": "10.1.0.7"})
    check("upload-long-202", s == 202, f"{s} {raw[:200]}")
    lup = jget(raw)
    snap = wait_job(lup.get("job", {}).get("id", ""), want_status="failed", timeout=25)
    check("long-job-failed-duration", snap.get("status") == "failed"
          and "15.0 minutes" in (snap.get("error") or ""), str(snap))

    # --- upload rate limit: 5/hour per identity, 6th is 429 ---
    check("rate-reset-before-rateblock", reset_limits())
    for i in range(6):
        body, ctype = multipart_file(VIDEO, "rate.mp4", "video/mp4", {"plan_slug": "starter"})
        s, _raw = req("POST", "/api/upload", raw_body=body, content_type=ctype,
                      headers={"X-Forwarded-For": "10.9.9.9"})
        if i < 5:
            check(f"rate-upload-{i+1}-ok", s == 202, f"{s}")
        else:
            check("rate-upload-6th-429", s == 429, f"{s}")

    # --- jobs list + status filter ---
    s, raw = req("GET", "/api/jobs")
    jobs = jget(raw)
    check("jobs-list", isinstance(jobs, list) and len(jobs) >= 3, f"{len(jobs) if isinstance(jobs, list) else jobs}")
    s, raw = req("GET", "/api/jobs?status=failed")
    failed = jget(raw)
    check("jobs-filter-failed", isinstance(failed, list) and all(j.get("status") == "failed" for j in failed)
          and len(failed) >= 2, f"{len(failed) if isinstance(failed, list) else failed}")
    s, _raw = req("GET", "/api/jobs?status=bogus")
    check("jobs-filter-bogus-422", s == 422, f"{s}")

    # --- admin storage + queue ---
    s, _raw = req("GET", "/api/admin/storage")
    check("admin-storage-401-no-token", s == 401, f"{s}")
    s, raw = req("GET", "/api/admin/storage", headers=ADMIN)
    st = jget(raw)
    check("admin-storage-local", s == 200 and st.get("backend") == "local"
          and st.get("r2_configured") is False, f"{s} {raw[:300]}")
    s, raw = req("GET", "/api/admin/queue", headers=ADMIN)
    q = jget(raw)
    check("admin-queue", s == 200 and q.get("max_concurrent_jobs") == 1, f"{s} {raw[:300]}")

    # --- delete removes the record AND the stored file (only 1 DELETE) ---
    s, raw = req("DELETE", f"/api/projects/{pid}")
    check("project-delete-200", s == 200, f"{s} {raw[:200]}")
    s, _raw = req("GET", f"/api/projects/{pid}")
    check("project-deleted-404", s == 404, f"{s}")
    stored = BACKEND / "data" / "uploads" / "projects" / pid / "source.mp4"
    check("project-file-deleted", not stored.exists(), str(stored))
    s, _raw = req("GET", "/api/projects/demo/download")
    check("demo-download-404-no-video", s == 404, f"{s}")

    # --- demo job still works (regression) ---
    s, raw = req("POST", "/api/jobs", body={"video_name": "demo regression"})
    check("demo-job-201", s == 201 and jget(raw).get("demo") is True, f"{s} {raw[:200]}")
    s, raw = req("POST", f"/api/jobs/{jget(raw).get('id')}/advance")
    check("demo-job-advance-200", s == 200, f"{s}")
finally:
    server.terminate()
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()

print(f"\nPhase 2 tests: {PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
