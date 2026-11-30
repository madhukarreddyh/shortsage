"""Chunked / resumable upload tests for ShortSage (stdlib only — run
with the backend venv).

Covers the new chunked path end to end:
  * unit: chunk math, session create/put/status/assemble, duplicate
    chunk idempotency, stale sweep;
  * API on a fresh server (SUPABASE_URL="" so X-User-Email is the
    identity, like test_phase2): init validation (bad extension,
    over-cap total, empty file), unknown-id 404, wrong-owner 404,
    out-of-range + wrong-size chunk 422, out-of-order chunks,
    duplicate chunk, status/resume, complete with a missing chunk
    (422 naming it), resume after a dropped chunk, resume across a
    server restart (sessions live on disk), complete idempotency
    (second complete returns the same project), and the rate limit
    counted ONCE at complete (many inits + chunk PUTs never burn the
    5/hour bucket; 5 completes pass, the 6th is 429);
  * end-to-end: a real ffmpeg video through the chunked path,
    assembled bytes identical to the original, validation job done.

Run:  backend/.venv/bin/python backend/tests/test_chunked_upload.py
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

ADMIN_TOKEN = "test-admin-token-chunked"
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "AdminPass9x7!"
ADMIN = {}
USER = "test@shortsage.dev"
OTHER_USER = "other@shortsage.dev"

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


# ---------------------------------------------------------------- unit tests
print("== unit: chunk math + session store ==")
TMP_CHUNKS = tempfile.mkdtemp(prefix="chunked_unit_")
os.environ["SHORTSAGE_CHUNKED_UPLOADS_DIR"] = TMP_CHUNKS
from app import chunked_upload as cu  # noqa: E402

check("math-1-byte", cu.total_chunks_for(1, 1024 * 1024) == 1)
check("math-exact", cu.total_chunks_for(5 * 1024 * 1024, 5 * 1024 * 1024) == 1)
check("math-plus-one", cu.total_chunks_for(5 * 1024 * 1024 + 1, 5 * 1024 * 1024) == 2)
check("math-last-chunk", cu.expected_chunk_size(2, 2 * 1024 * 1024 + 100, 1024 * 1024, 3) == 100)
check("math-mid-chunk", cu.expected_chunk_size(1, 2 * 1024 * 1024 + 100, 1024 * 1024, 3) == 1024 * 1024)

OWNER = "unit@shortsage.dev"
meta = cu.create_session(OWNER, "clip.mp4", "video/mp4", 2 * 1024 * 1024 + 100,
                         1024 * 1024, "starter", None, "Unit clip")
check("unit-init", meta["total_chunks"] == 3 and meta["received"] == [] and meta["chunk_size"] == 1024 * 1024)
uid = meta["upload_id"]
try:
    cu.create_session(OWNER, "clip.avi", "video/avi", 100, None, "starter", None, None)
    check("unit-bad-ext", False, "no error")
except ValueError:
    check("unit-bad-ext", True)
try:
    cu.create_session(OWNER, "clip.mp4", "video/mp4", 501 * 1024 * 1024, None, "starter", None, None)
    check("unit-over-cap", False, "no error")
except ValueError as e:
    check("unit-over-cap", "500 MB" in str(e), str(e))
try:
    cu.create_session(OWNER, "clip.mp4", "video/mp4", 0, None, "starter", None, None)
    check("unit-empty", False, "no error")
except ValueError:
    check("unit-empty", True)
# Out-of-order + duplicate + wrong size, all in-process.
s = cu.put_chunk(uid, OWNER, 2, b"x" * 100)
check("unit-ooo", s["received"] == [2], str(s["received"]))
try:
    cu.put_chunk(uid, OWNER, 3, b"x")
    check("unit-index-range", False, "no error")
except ValueError:
    check("unit-index-range", True)
try:
    cu.put_chunk(uid, OWNER, 0, b"x" * 10)
    check("unit-wrong-size", False, "no error")
except ValueError:
    check("unit-wrong-size", True)
s = cu.put_chunk(uid, OWNER, 0, b"a" * (1024 * 1024))
s = cu.put_chunk(uid, OWNER, 0, b"a" * (1024 * 1024))
check("unit-duplicate", s["received"] == [0, 2], str(s["received"]))
try:
    cu.assemble(uid, OWNER)
    check("unit-assemble-missing", False, "no error")
except ValueError as e:
    check("unit-assemble-missing", "1" in str(e), str(e))
cu.put_chunk(uid, OWNER, 1, b"b" * (1024 * 1024))
tmp_path, m = cu.assemble(uid, OWNER)
got = Path(tmp_path).read_bytes()
check("unit-assemble-bytes", got == b"a" * (1024 * 1024) + b"b" * (1024 * 1024) + b"x" * 100,
      f"assembled {len(got)} bytes")
Path(tmp_path).unlink()
try:
    cu.get_status(uid, "someone-else@shortsage.dev")
    check("unit-wrong-owner", False, "no error")
except cu.SessionNotFound:
    check("unit-wrong-owner", True)
try:
    cu.get_status("no-such-id", OWNER)
    check("unit-unknown-id", False, "no error")
except cu.SessionNotFound:
    check("unit-unknown-id", True)
# Stale sweep: backdate one session, keep the other.
old = cu.create_session(OWNER, "old.mp4", "video/mp4", 100, None, "starter", None, None)
old_meta = cu._read_meta(old["upload_id"])
old_meta["updated_at"] = int(time.time()) - 25 * 3600
cu._write_meta(old["upload_id"], old_meta)
# _write_meta stamps updated_at=now, so backdate the file directly.
import json as _json
_p = cu._meta_path(old["upload_id"])
_d = _json.loads(_p.read_text())
_d["updated_at"] = int(time.time()) - 25 * 3600
_p.write_text(_json.dumps(_d))
removed = cu.sweep_stale()
check("unit-sweep", removed == 1 and not cu._session_dir(old["upload_id"]).exists()
      and cu._session_dir(uid).exists(), f"removed={removed}")
cu.delete_session(uid, OWNER)
check("unit-delete", not cu._session_dir(uid).exists())


# ---------------------------------------------------------------- test videos
print("== test videos ==")
VIDEO = Path(tempfile.mkdtemp(prefix="chunked_videos_")) / "big.mp4"
make_video(VIDEO, 30, size="1280x720", bitrate="1M")
VIDEO_BYTES = VIDEO.read_bytes()
print(f"  big video: {len(VIDEO_BYTES)} bytes")
TINY = Path(VIDEO.parent) / "tiny.mp4"
make_video(TINY, 5)
TINY_BYTES = TINY.read_bytes()
print(f"  tiny video: {len(TINY_BYTES)} bytes")
# Chunk size for the big video: ~5 chunks, within [256KB, 5MB].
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
            cookie = resp.headers.get("Set-Cookie", "")
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:  # noqa: BLE001
        return False


def reset_limits(req):
    s, _ = req("POST", "/api/admin/rate-limits/reset", body={}, headers=ADMIN)
    return s == 200


def wait_job(req, job_id, timeout=60):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        s, raw = req("GET", f"/api/jobs/{job_id}/progress")
        last = jget(raw)
        if last.get("status") in ("done", "failed", "cancelled"):
            return last
        time.sleep(1)
    return last


def init_session(req, total, filename="big.mp4", ctype="video/mp4", chunk_size=None, ip=None):
    h = {}
    if ip:
        h["X-Forwarded-For"] = ip
    body = {"filename": filename, "content_type": ctype, "total_size": total,
            "name": "Chunked test"}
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


PORT = 8141
CHUNK_DIR = tempfile.mkdtemp(prefix="chunked_api_")
UPLOADS_DIR = tempfile.mkdtemp(prefix="chunked_uploads_")
ADMIN_DIR = tempfile.mkdtemp(prefix="chunked_admin_")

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

    # ---- init validation
    s, raw = init_session(req, len(VIDEO_BYTES), chunk_size=CHUNK, ip="10.3.0.1")
    d = jget(raw)
    check("init-ok", s == 201 and d.get("total_chunks") == NCHUNKS and d.get("chunk_size") == CHUNK,
          f"{s} {d}")
    uid = d.get("upload_id")
    s, raw = init_session(req, 100, filename="clip.avi", ctype="video/avi", ip="10.3.0.1")
    check("init-bad-ext-422", s == 422, f"{s} {raw[:120]}")
    s, raw = init_session(req, 501 * 1024 * 1024, ip="10.3.0.1")
    check("init-over-cap-422", s == 422, f"{s} {raw[:120]}")
    s, raw = init_session(req, 0, ip="10.3.0.1")
    check("init-empty-422", s == 422, f"{s} {raw[:120]}")

    # ---- chunk PUT errors
    chunks = chunk_bytes(VIDEO_BYTES, CHUNK)
    s, _ = put(req, "no-such-session", 0, chunks[0], ip="10.3.0.1")
    check("chunk-unknown-404", s == 404, f"{s}")
    s, _ = put(req, uid, 0, chunks[0], ip="10.3.0.1", user=OTHER_USER)
    check("chunk-wrong-owner-404", s == 404, f"{s}")
    s, _ = put(req, uid, NCHUNKS, chunks[0], ip="10.3.0.1")
    check("chunk-index-range-422", s == 422, f"{s}")
    s, _ = put(req, uid, 0, b"too-short", ip="10.3.0.1")
    check("chunk-wrong-size-422", s == 422, f"{s}")

    # ---- out-of-order + duplicate + status
    order = list(reversed(range(NCHUNKS)))
    for i in order:
        s, raw = put(req, uid, i, chunks[i], ip="10.3.0.1")
        check(f"chunk-ooo-{i}", s == 200, f"{s} {raw[:120]}")
    s, raw = put(req, uid, 0, chunks[0], ip="10.3.0.1")
    d = jget(raw)
    check("chunk-duplicate-200", s == 200 and len(d.get("received", [])) == NCHUNKS,
          f"{s} {d.get('received')}")
    s, raw = req("GET", f"/api/upload/chunks/{uid}", headers={"X-Forwarded-For": "10.3.0.1"})
    d = jget(raw)
    check("status-received", s == 200 and d.get("received") == list(range(NCHUNKS)),
          f"{s} {d.get('received')}")
    s, raw = req("GET", f"/api/upload/chunks/{uid}", headers={"X-Forwarded-For": "10.3.0.1", "X-User-Email": OTHER_USER})
    check("status-wrong-owner-404", s == 404, f"{s}")

    # ---- complete with a missing chunk must error
    s, raw = init_session(req, len(VIDEO_BYTES), chunk_size=CHUNK, ip="10.3.0.2")
    uid2 = jget(raw).get("upload_id")
    s, _ = put(req, uid2, 0, chunks[0], ip="10.3.0.2")
    s, raw = req("POST", f"/api/upload/chunks/{uid2}/complete", body={}, headers={"X-Forwarded-For": "10.3.0.2"})
    check("complete-missing-422", s == 422 and "missing" in raw.decode().lower(), f"{s} {raw[:160]}")

    # ---- resume after a dropped chunk (fresh status check, then rest)
    s, raw = req("GET", f"/api/upload/chunks/{uid2}", headers={"X-Forwarded-For": "10.3.0.2"})
    d = jget(raw)
    check("resume-status", s == 200 and d.get("received") == [0], f"{s} {d.get('received')}")
    for i in range(1, NCHUNKS):
        s, _ = put(req, uid2, i, chunks[i], ip="10.3.0.2")
        check(f"resume-chunk-{i}", s == 200, f"{s}")
    s, raw = req("POST", f"/api/upload/chunks/{uid2}/complete", body={}, headers={"X-Forwarded-For": "10.3.0.2"})
    d = jget(raw)
    check("resume-complete-202", s == 202 and d.get("project", {}).get("id"), f"{s} {raw[:200]}")
    proj = d.get("project", {})
    job = d.get("job", {})
    # Stored bytes must be identical to the original video.
    stored = Path(UPLOADS_DIR) / "projects" / proj["id"] / "source.mp4"
    check("resume-stored-bytes", stored.exists() and stored.read_bytes() == VIDEO_BYTES,
          f"exists={stored.exists()} size={stored.stat().st_size if stored.exists() else -1} want={len(VIDEO_BYTES)}")
    # Complete again: same project, no second upload.
    s, raw = req("POST", f"/api/upload/chunks/{uid2}/complete", body={}, headers={"X-Forwarded-For": "10.3.0.2"})
    d2 = jget(raw)
    check("complete-idempotent", s in (200, 202) and d2.get("project", {}).get("id") == proj["id"],
          f"{s} {raw[:160]}")
    # A resume after the complete already landed (the client's
    # /complete answer was lost on a dropped connection) must see
    # completed=true and get the same stored result — never a
    # second project, never "start over".
    s, raw = req("GET", f"/api/upload/chunks/{uid2}", headers={"X-Forwarded-For": "10.3.0.2"})
    d3 = jget(raw)
    check("resume-after-complete-status", s == 200 and d3.get("completed") is True
          and d3.get("received") == list(range(NCHUNKS)), f"{s} {raw[:160]}")
    s, raw = req("POST", f"/api/upload/chunks/{uid2}/complete", body={}, headers={"X-Forwarded-For": "10.3.0.2"})
    d4 = jget(raw)
    check("resume-after-complete-same-result", s in (200, 202)
          and d4.get("project", {}).get("id") == proj["id"], f"{s} {raw[:160]}")
    # The validation job must finish honestly on the assembled file.
    final = wait_job(req, job["id"], timeout=60)
    check("resume-job-done", final.get("status") == "done", f"job={final.get('status')} {final.get('error') or final.get('detail') or ''}")

    # ---- resume across a server restart (sessions live on disk)
    s, raw = init_session(req, len(VIDEO_BYTES), chunk_size=CHUNK, ip="10.3.0.3")
    uid3 = jget(raw).get("upload_id")
    s, _ = put(req, uid3, 0, chunks[0], ip="10.3.0.3")
    check("restart-chunk-0", s == 200, f"{s}")
    server.terminate()
    server.wait(timeout=15)
    server, _env = start_server(PORT, CHUNK_DIR, UPLOADS_DIR, ADMIN_DIR)
    for _ in range(30):
        s, _ = req("GET", "/api/health")
        if s == 200:
            break
        time.sleep(0.5)
    check("restart-server-up", s == 200, f"health {s}")
    s, raw = req("GET", f"/api/upload/chunks/{uid3}", headers={"X-Forwarded-For": "10.3.0.3"})
    d = jget(raw)
    check("restart-status-persists", s == 200 and d.get("received") == [0], f"{s} {d.get('received')}")
    for i in range(1, NCHUNKS):
        s, _ = put(req, uid3, i, chunks[i], ip="10.3.0.3")
        check(f"restart-chunk-{i}", s == 200, f"{s}")
    s, raw = req("POST", f"/api/upload/chunks/{uid3}/complete", body={}, headers={"X-Forwarded-For": "10.3.0.3"})
    check("restart-complete-202", s == 202, f"{s} {raw[:160]}")

    # ---- rate limit counted ONCE at complete
    check("reset-limits-2", reset_limits(req))
    ip4 = "10.3.0.4"
    # Many inits + chunk PUTs must NOT burn the 5/hour upload bucket.
    for n in range(6):
        s, raw = init_session(req, len(TINY_BYTES), filename="tiny.mp4", ip=ip4)
        check(f"rate-init-{n}", s == 201, f"{s} {raw[:120]}")
        tuid = jget(raw).get("upload_id")
        s, _ = put(req, tuid, 0, TINY_BYTES, ip=ip4)
        check(f"rate-chunk-{n}", s == 200, f"{s}")
    # 5 completes pass... (no reset between the warm-up inits/PUTs
    # above and these completes: if init/PUT counted toward the
    # 5/hour bucket, the completes below would already 429.)
    done_uids = []
    for n in range(5):
        s, raw = init_session(req, len(TINY_BYTES), filename="tiny.mp4", ip=ip4)
        tuid = jget(raw).get("upload_id")
        s, _ = put(req, tuid, 0, TINY_BYTES, ip=ip4)
        s, raw = req("POST", f"/api/upload/chunks/{tuid}/complete", body={}, headers={"X-Forwarded-For": ip4})
        check(f"rate-complete-{n}", s == 202, f"{s} {raw[:120]}")
        done_uids.append(tuid)
    s, raw = init_session(req, len(TINY_BYTES), filename="tiny.mp4", ip=ip4)
    tuid = jget(raw).get("upload_id")
    s, _ = put(req, tuid, 0, TINY_BYTES, ip=ip4)
    s, raw = req("POST", f"/api/upload/chunks/{tuid}/complete", body={}, headers={"X-Forwarded-For": ip4})
    check("rate-6th-complete-429", s == 429, f"{s} {raw[:120]}")
    # ...and after the bucket is exhausted, init + chunk PUT still work.
    s, raw = init_session(req, len(TINY_BYTES), filename="tiny.mp4", ip=ip4)
    check("rate-init-after-exhausted", s == 201, f"{s} {raw[:120]}")
    tuid = jget(raw).get("upload_id")
    s, _ = put(req, tuid, 0, TINY_BYTES, ip=ip4)
    check("rate-chunk-after-exhausted", s == 200, f"{s}")
    # Abort works and the session is gone afterwards.
    s, raw = req("DELETE", f"/api/upload/chunks/{tuid}", headers={"X-Forwarded-For": ip4})
    check("abort-200", s == 200, f"{s}")
    s, raw = req("GET", f"/api/upload/chunks/{tuid}", headers={"X-Forwarded-For": ip4})
    check("abort-gone-404", s == 404, f"{s}")

    # ---- a FAILED /complete and a RETRIED /complete must NOT burn the 5/hour bucket
    # (fixed by the peek-then-record rate-limit change: the middleware
    # peeks for /complete and records only when a NEW upload is actually
    # created, so a 422 or a stored-result retry costs nothing. Five
    # failed/retried attempts no longer lock the user out for an hour.
    # The canonical coverage of this behaviour lives in
    # test_upload_rate_limit.py; these two checks keep the regression
    # guard inside the chunked-upload suite.)
    check("reset-limits-3", reset_limits(req))
    ip5 = "10.3.0.5"
    # 5 FAILED completes (incomplete session -> 422 missing chunks).
    for n in range(5):
        s, raw = init_session(req, len(VIDEO_BYTES), chunk_size=CHUNK, ip=ip5)
        uid_f = jget(raw).get("upload_id")
        s, _ = put(req, uid_f, 0, chunks[0], ip=ip5)
        s, raw = req("POST", f"/api/upload/chunks/{uid_f}/complete", body={}, headers={"X-Forwarded-For": ip5})
        check(f"rate-failed-complete-{n}-422", s == 422, f"{s} {raw[:120]}")
    # A VALID complete now succeeds — the 5 failed attempts burned
    # nothing because they created no video at all.
    s, raw = init_session(req, len(VIDEO_BYTES), chunk_size=CHUNK, ip=ip5)
    uid_v = jget(raw).get("upload_id")
    for i in range(NCHUNKS):
        s, _ = put(req, uid_v, i, chunks[i], ip=ip5)
    s, raw = req("POST", f"/api/upload/chunks/{uid_v}/complete", body={}, headers={"X-Forwarded-For": ip5})
    check("rate-failed-no-burn-valid-202", s == 202, f"{s} {raw[:120]}")

    check("reset-limits-4", reset_limits(req))
    ip6 = "10.3.0.6"
    # 1 successful complete, then 4 RETRIES returning the stored result.
    s, raw = init_session(req, len(VIDEO_BYTES), chunk_size=CHUNK, ip=ip6)
    uid_r = jget(raw).get("upload_id")
    for i in range(NCHUNKS):
        s, _ = put(req, uid_r, i, chunks[i], ip=ip6)
    s, raw = req("POST", f"/api/upload/chunks/{uid_r}/complete", body={}, headers={"X-Forwarded-For": ip6})
    check("rate-retry-first-202", s == 202, f"{s} {raw[:120]}")
    for n in range(4):
        s, raw = req("POST", f"/api/upload/chunks/{uid_r}/complete", body={}, headers={"X-Forwarded-For": ip6})
        check(f"rate-retry-stored-{n}-202", s == 202, f"{s} {raw[:120]}")
    # A VALID new upload now succeeds — the 4 retries burned nothing
    # because they created no new video.
    s, raw = init_session(req, len(VIDEO_BYTES), chunk_size=CHUNK, ip=ip6)
    uid_v2 = jget(raw).get("upload_id")
    for i in range(NCHUNKS):
        s, _ = put(req, uid_v2, i, chunks[i], ip=ip6)
    s, raw = req("POST", f"/api/upload/chunks/{uid_v2}/complete", body={}, headers={"X-Forwarded-For": ip6})
    check("rate-retried-no-burn-valid-202", s == 202, f"{s} {raw[:120]}")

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
