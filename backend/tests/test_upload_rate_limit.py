"""Upload rate-limit tests for ShortSage (stdlib only — run with the
backend venv).

The bug (proven by fix batch 1, 29 Nov 2026): the 5/hour upload
limit burned on EVERY POST /api/upload/chunks/{id}/complete attempt.
The middleware recorded the hit when the request was allowed, BEFORE
the handler ran — so a failed /complete (422) and a retried /complete
(returning the stored result) each burned one of the 5 hourly
uploads. Five failed/retried attempts locked the user out for an
hour even though no video was ever created.

The fix (this staging copy): the middleware peeks first and records
the hit only after /complete actually creates a new project
(request.state.chunked_upload_created, set after accept_stored_file
succeeds, on a 2xx response). This file proves:

  * unit: peek() never records, record() does, the limit still
    bites after 5 records, and check() is unchanged;
  * api A: 5 failed /complete (422, missing chunks) then a valid
    6th complete SUCCEEDS (was 429 before the fix);
  * api B: 1 success + 4 stored-result retries (same project id)
    then a valid 6th complete SUCCEEDS (was 429 before the fix);
  * api C: 5 real successful uploads then a valid 6th returns 429
    — the limit still works.

Run:  backend/.venv/bin/python backend/tests/test_upload_rate_limit.py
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

ADMIN_TOKEN = "test-admin-token-123"
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "AdminPass123!"
ADMIN = {}
USER = "test@shortsage.dev"

PASS = 0
FAIL = 0
NOTES = []


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"  FAIL {name}: {extra}")


def note(text):
    NOTES.append(text)
    print(f"  note: {text}")


def make_video(path, duration, size="640x360", rate=30, bitrate=None):
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
           f"-i", f"testsrc=duration={duration}:size={size}:rate={rate}",
           "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if bitrate:
        cmd += ["-b:v", bitrate]
    cmd += ["-c:a", "aac", "-shortest", str(path)]
    subprocess.run(cmd, check=True, timeout=180)


# ---------------------------------------------------------------- unit: peek/record split
print("== unit: peek/record split ==")
from app import rate_limits as rl  # noqa: E402

rl.reset_buckets()
rule = rl.RateLimitRule(limit=5, window_seconds=3600)
r = rl.peek("upload", "user:unit@x.dev", rule)
check("unit-peek-allowed", r.allowed and r.remaining == 5, f"{r}")
r = rl.peek("upload", "user:unit@x.dev", rule)
check("unit-peek-no-record", r.allowed and r.remaining == 5, f"{r}")
r = rl.peek("upload", "user:unit@x.dev", rule)
check("unit-peek-third-no-record", r.allowed and r.remaining == 5, f"{r}")
r = rl.record("upload", "user:unit@x.dev", rule)
check("unit-record-1", r.allowed and r.remaining == 4, f"{r}")
r = rl.peek("upload", "user:unit@x.dev", rule)
check("unit-peek-after-1-record", r.allowed and r.remaining == 4, f"{r}")
for _ in range(4):
    rl.record("upload", "user:unit@x.dev", rule)
r = rl.peek("upload", "user:unit@x.dev", rule)
check("unit-peek-denied-after-5", (not r.allowed) and r.remaining == 0, f"{r}")
r = rl.check("upload", "user:unit@x.dev", rule)
check("unit-check-denied-after-5", not r.allowed, f"{r}")
# check() itself is unchanged: a fresh bucket records on check.
rl.reset_buckets()
r = rl.check("upload", "user:unit2@x.dev", rule)
check("unit-check-records", r.allowed and r.remaining == 4, f"{r}")
r = rl.peek("upload", "user:unit2@x.dev", rule)
check("unit-peek-sees-check-hit", r.allowed and r.remaining == 4, f"{r}")
rl.reset_buckets()


# ---------------------------------------------------------------- test videos
print("== test videos ==")
VIDEO = Path(tempfile.mkdtemp(prefix="rl_videos_")) / "big.mp4"
make_video(VIDEO, 30, size="1280x720", bitrate="1M")
VIDEO_BYTES = VIDEO.read_bytes()
TINY = Path(VIDEO.parent) / "tiny.mp4"
make_video(TINY, 5)
TINY_BYTES = TINY.read_bytes()
CHUNK = max(256 * 1024, min(5 * 1024 * 1024, (len(VIDEO_BYTES) + 4) // 5))
NCHUNKS = (len(VIDEO_BYTES) + CHUNK - 1) // CHUNK
check("video-multi-chunk", NCHUNKS >= 3, f"chunks={NCHUNKS} size={len(VIDEO_BYTES)}")
check("video-nonempty", len(VIDEO_BYTES) > 0 and len(TINY_BYTES) > 0)


# ---------------------------------------------------------------- server harness
def _admin_credential_json():
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def start_server(port, chunk_dir, uploads_dir, admin_dir):
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_dir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SHORTSAGE_UPLOADS_DIR"] = uploads_dir
    env["SHORTSAGE_CHUNKED_UPLOADS_DIR"] = chunk_dir
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return server, env


def make_req(base):
    def req(method, path, body=None, headers=None, raw_body=None, content_type=None):
        h = dict(headers or {})
        h.setdefault("X-User-Email", USER)
        data = raw_body
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        elif content_type:
            h["Content-Type"] = content_type
        r = urllib.request.Request(base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
        except Exception as e:  # noqa: BLE001
            return 0, str(e).encode()
    return req


def jget(raw):
    try:
        return json.loads(raw.decode())
    except Exception:  # noqa: BLE001
        return {}


def admin_login(base):
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(base + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            for h in resp.headers.get_all("Set-Cookie") or []:
                cookie = h.split(";", 1)[0]
                if cookie.startswith("shortsage-admin="):
                    ADMIN["Cookie"] = cookie
                    return True
            return False
    except Exception:  # noqa: BLE001
        return False


def reset_limits(req):
    s, _ = req("POST", "/api/admin/rate-limits/reset", body={}, headers=ADMIN)
    return s == 200


def init_session(req, total, filename="big.mp4", ctype="video/mp4", chunk_size=None, ip=None):
    h = {}
    if ip:
        h["X-Forwarded-For"] = ip
    body = {"filename": filename, "content_type": ctype, "total_size": total,
            "name": "Rate-limit test"}
    if chunk_size:
        body["chunk_size"] = chunk_size
    return req("POST", "/api/upload/chunks/init", body=body, headers=h)


def put(req, uid, index, data, ip=None, user=None):
    h = {"Content-Type": "application/octet-stream"}
    if ip:
        h["X-Forwarded-For"] = ip
    if user:
        h["X-User-Email"] = user
    return req("POST", f"/api/upload/chunks/{uid}/{index}", raw_body=data, headers=h)


def chunk_bytes(data, size):
    return [data[i:i + size] for i in range(0, len(data), size)]


def complete(req, uid, ip):
    return req("POST", f"/api/upload/chunks/{uid}/complete", body={},
               headers={"X-Forwarded-For": ip})


def full_upload(req, data, filename, chunk_size, ip):
    """Init + all chunks + complete for one video.
    Returns (status, parsed, upload_id)."""
    s, raw = init_session(req, len(data), filename=filename, chunk_size=chunk_size, ip=ip)
    if s != 201:
        return s, jget(raw), None
    uid = jget(raw).get("upload_id")
    for i, part in enumerate(chunk_bytes(data, chunk_size)):
        s, _ = put(req, uid, i, part, ip=ip)
        if s != 200:
            return s, {"error": f"chunk {i} -> {s}"}, uid
    s, raw = complete(req, uid, ip)
    return s, jget(raw), uid


PORT = 8142
CHUNK_DIR = tempfile.mkdtemp(prefix="rl_api_")
UPLOADS_DIR = tempfile.mkdtemp(prefix="rl_uploads_")
ADMIN_DIR = tempfile.mkdtemp(prefix="rl_admin_")

print(f"== api: fresh server on :{PORT} ==")
server, _env = start_server(PORT, CHUNK_DIR, UPLOADS_DIR, ADMIN_DIR)
BASE = f"http://127.0.0.1:{PORT}"
req = make_req(BASE)
try:
    for _ in range(30):
        s, _ = req("GET", "/api/health")
        if s == 200:
            break
        time.sleep(0.5)
    check("server-up", s == 200, f"health {s}")
    check("server-admin-login", admin_login(BASE))
    check("reset-limits", reset_limits(req))

    # ---- scenario A: 5 failed completes must not burn the bucket
    print("== api A: failed completes do not burn ==")
    check("reset-A", reset_limits(req))
    ipA = "10.9.0.1"
    chunks = chunk_bytes(VIDEO_BYTES, CHUNK)
    s, raw = init_session(req, len(VIDEO_BYTES), chunk_size=CHUNK, ip=ipA)
    uidA = jget(raw).get("upload_id")
    check("A-init", s == 201 and uidA, f"{s} {raw[:120]}")
    s, _ = put(req, uidA, 0, chunks[0], ip=ipA)
    check("A-chunk-0", s == 200, f"{s}")
    # Complete 5x with chunks missing: every one must 422 (not 429).
    for n in range(5):
        s, raw = complete(req, uidA, ipA)
        check(f"A-failed-complete-{n}", s == 422 and "missing" in raw.decode().lower(),
              f"{s} {raw[:160]}")
    # A valid upload afterwards must still succeed (was 429 before the fix).
    s, d, _uidA2 = full_upload(req, TINY_BYTES, "tiny.mp4", len(TINY_BYTES), ipA)
    check("A-valid-6th-202", s == 202 and d.get("project", {}).get("id"),
          f"{s} {str(d)[:200]}")

    # ---- scenario B: retried completes (stored result) must not burn
    print("== api B: retried completes do not burn ==")
    check("reset-B", reset_limits(req))
    ipB = "10.9.0.2"
    s, d, uidB = full_upload(req, TINY_BYTES, "tiny.mp4", len(TINY_BYTES), ipB)
    check("B-first-202", s == 202 and d.get("project", {}).get("id"), f"{s} {str(d)[:200]}")
    projB = d.get("project", {}).get("id")
    check("B-first-uid", bool(uidB), f"uid={uidB}")
    for n in range(4):
        s, raw = complete(req, uidB, ipB)
        d2 = jget(raw)
        check(f"B-retry-{n}-same-project",
              s in (200, 202) and d2.get("project", {}).get("id") == projB,
              f"{s} {raw[:160]}")
    # A valid upload afterwards must still succeed (was 429 before the fix).
    s, d, _uidB2 = full_upload(req, TINY_BYTES, "tiny.mp4", len(TINY_BYTES), ipB)
    check("B-valid-6th-202", s == 202 and d.get("project", {}).get("id"),
          f"{s} {str(d)[:200]}")

    # ---- scenario C: the limit still works (5 real uploads, 6th 429)
    print("== api C: limit still enforced ==")
    check("reset-C", reset_limits(req))
    ipC = "10.9.0.3"
    for n in range(5):
        s, d, _uidC = full_upload(req, TINY_BYTES, "tiny.mp4", len(TINY_BYTES), ipC)
        check(f"C-success-{n}", s == 202 and d.get("project", {}).get("id"),
              f"{s} {str(d)[:200]}")
    s, raw = init_session(req, len(TINY_BYTES), filename="tiny.mp4", ip=ipC)
    tuid = jget(raw).get("upload_id")
    s, _ = put(req, tuid, 0, TINY_BYTES, ip=ipC)
    s, raw = complete(req, tuid, ipC)
    check("C-6th-429", s == 429, f"{s} {raw[:160]}")

finally:
    try:
        server.terminate()
        server.wait(timeout=15)
    except Exception:  # noqa: BLE001
        pass

print(f"\nPASS={PASS} FAIL={FAIL}")
if NOTES:
    print("notes:")
    for n in NOTES:
        print(f"  - {n}")
sys.exit(1 if FAIL else 0)
