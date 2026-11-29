"""Paste-link import tests for ShortSage (stdlib only — run with the
backend venv).

Covers the new feature end to end:
  * unit: YouTube / Drive / direct URL parsing, invalid + unsupported
    URL rejection, SSRF-blocked host rejection, Drive private-file
    HTML detection, video magic-byte sniffing;
  * API on two fresh servers (SUPABASE_URL="" so X-User-Email is the
    identity, like test_phase2): bad links 422, SSRF 422, YouTube
    duration cap 422 (stub yt-dlp), a private Drive link failing
    honestly, the 5/hour upload limit counting link imports (6th is
    429), import status visibility (other users get 404), a real
    direct-URL import (local test server) and a real stub-YouTube
    import — both producing a project that reaches "ready" with a
    done validation job, exactly like a file upload;
  * the analyse step is attempted once after a real import and its
    outcome is printed honestly (it needs a live Gemini key for
    highlights, which this box may not have — it never fails the
    suite on that).

The stub yt-dlp (LINK_IMPORT_YTDLP_BIN) answers -j metadata from a
canned JSON and "downloads" by copying a generated test video, so
the YouTube path is exercised without trusting the live network.
A real-network attempt (a small public direct URL) is NOT asserted
here — the egress proxy may block it; it is tried separately and
reported honestly.

Run:  backend/.venv/bin/python backend/tests/test_paste_link_import.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

ADMIN_TOKEN = "test-admin-token-123"
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "admin-test-password"
ADMIN = {}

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
print("== unit: link parsing ==")
from app import link_import as li  # noqa: E402
from app.link_import import LinkImportError  # noqa: E402

for url, want_kind, want_id in [
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube", "dQw4w9WgXcQ"),
    ("https://youtube.com/watch?v=dQw4w9WgXcQ&t=42s", "youtube", "dQw4w9WgXcQ"),
    ("https://youtu.be/dQw4w9WgXcQ", "youtube", "dQw4w9WgXcQ"),
    ("https://www.youtube.com/shorts/dQw4w9WgXcQ", "youtube", "dQw4w9WgXcQ"),
    ("https://www.youtube.com/embed/dQw4w9WgXcQ", "youtube", "dQw4w9WgXcQ"),
    ("https://www.youtube.com/live/dQw4w9WgXcQ", "youtube", "dQw4w9WgXcQ"),
    ("https://music.youtube.com/watch?v=dQw4w9WgXcQ", "youtube", "dQw4w9WgXcQ"),
    ("https://drive.google.com/file/d/1AbC2dEf3GhIjKlMnOpQrStUvWxYz/view?usp=sharing",
     "drive", "1AbC2dEf3GhIjKlMnOpQrStUvWxYz"),
    ("https://drive.google.com/uc?id=1AbC2dEf3GhIjKlMnOpQrStUvWxYz&export=download",
     "drive", "1AbC2dEf3GhIjKlMnOpQrStUvWxYz"),
    ("https://drive.google.com/open?id=1AbC2dEf3GhIjKlMnOpQrStUvWxYz",
     "drive", "1AbC2dEf3GhIjKlMnOpQrStUvWxYz"),
    ("https://example.com/videos/clip.mp4", "direct", None),
    ("https://example.com/videos/CLIP.MOV?token=abc", "direct", None),
    ("https://cdn.example.org/a/b/c.webm", "direct", None),
]:
    try:
        got = li.parse_link(url)
        key = "video_id" if want_kind == "youtube" else "file_id" if want_kind == "drive" else None
        ok = got["kind"] == want_kind and (key is None or got[key] == want_id)
        check(f"parse-{want_kind}-{url[:45]}", ok, str(got))
    except LinkImportError as e:
        check(f"parse-{want_kind}-{url[:45]}", False, f"raised: {e}")

for url in [
    "https://www.youtube.com/watch",                    # no video id
    "https://youtu.be/short",                           # id too short
    "https://vimeo.com/123456",                         # unsupported host
    "https://example.com/videos/clip.avi",              # unsupported ext
    "https://example.com/page.html",                    # a web page
    "ftp://example.com/clip.mp4",                       # wrong scheme
    "not a link at all",                                # not a URL
    "https://drive.google.com/file/d/ABC/view",         # drive id too short
    "https://user:pass@example.com/clip.mp4",           # credentials in URL
    "",
]:
    try:
        li.parse_link(url)
        check(f"reject-{url[:40]!r}", False, "no error raised")
    except LinkImportError:
        check(f"reject-{url[:40]!r}", True)

print("== unit: SSRF guard ==")
os.environ.pop("LINK_IMPORT_ALLOW_PRIVATE_HOSTS", None)
for url in [
    "http://127.0.0.1/x.mp4",
    "http://127.0.0.1:8000/x.mp4",
    "http://10.0.0.5/x.mp4",
    "http://192.168.1.1/x.mp4",
    "http://172.16.0.9/x.mp4",
    "http://169.254.169.254/latest/meta-data/",
    "http://localhost/x.mp4",
    "http://[::1]/x.mp4",
]:
    try:
        li.assert_public_url(url)
        check(f"ssrf-block-{url}", False, "no error raised")
    except LinkImportError:
        check(f"ssrf-block-{url}", True)
# A public name resolves (this VM's proxy DNS answers 198.18.x.x,
# which the guard allows only while a proxy is configured — the
# expectation follows the environment, so the check is honest
# whether the suite runs behind the proxy or not).
try:
    li.assert_public_url("https://example.com/clip.mp4")
    check("ssrf-public-ok", li._proxy_configured())
except LinkImportError:
    check("ssrf-public-ok", not li._proxy_configured())
os.environ["LINK_IMPORT_ALLOW_PRIVATE_HOSTS"] = "1"
try:
    li.assert_public_url("http://127.0.0.1/x.mp4")
    check("ssrf-allow-private-hook", True)
except LinkImportError as e:
    check("ssrf-allow-private-hook", False, str(e))
finally:
    os.environ.pop("LINK_IMPORT_ALLOW_PRIVATE_HOSTS", None)

print("== unit: Drive error pages + sniffing ==")
check("drive-private-does-not-exist",
      li.drive_error_from_html("<html>Sorry, the file you have requested does not exist.</html>") is not None)
check("drive-private-need-access",
      "private" in (li.drive_error_from_html("<html>You need access to this file. Request access.</html>") or ""))
check("drive-quota",
      "too many" in (li.drive_error_from_html("<html>Too many users have viewed or downloaded this file.</html>") or "").lower())
check("drive-warning-page-ok",
      li.drive_error_from_html("<html>Google Drive can't scan this file for viruses. Download anyway "
                               '<a href="/uc?export=download&confirm=abc123&id=x">Download</a></html>') is None)
check("drive-confirm-token",
      re.search(r"confirm=([0-9A-Za-z_\-]+)", "href=\"/uc?export=download&confirm=tAbC_12&id=x\"") is not None)

VIDEO = Path("/tmp/pastelink-test-video.mp4")
make_video(VIDEO, 5)
check("sniff-mp4", li._sniff_video_ext(str(VIDEO)) == "mp4")
TXT = Path("/tmp/pastelink-not-video.txt")
TXT.write_text("hello, not a video")
check("sniff-text-none", li._sniff_video_ext(str(TXT)) is None)
WEBM = Path("/tmp/pastelink-test-video.webm")
WEBM.write_bytes(bytes([0x1A, 0x45, 0xDF, 0xA3]) + b"\x00" * 12)
check("sniff-webm", li._sniff_video_ext(str(WEBM)) == "webm")


# ---------------------------------------------------------------- stub yt-dlp
STUB_DIR = Path(tempfile.mkdtemp(prefix="pastelink_stub_"))
STUB = STUB_DIR / "yt-dlp-stub"
STUB.write_text(
    "#!/usr/bin/env python3\n"
    "\"\"\"Stub yt-dlp for the paste-link tests: -j prints canned\n"
    "metadata, a download copies the test video to the -o path.\"\"\"\n"
    "import json, os, shutil, sys\n"
    "args = sys.argv[1:]\n"
    "video = os.environ.get('STUB_VIDEO_PATH', '')\n"
    "if '-j' in args:\n"
    "    url = args[-1]\n"
    "    duration = 99999 if 'longvideo' in url else 5\n"
    "    size = os.path.getsize(video) if video and os.path.exists(video) else 12345\n"
    "    print(json.dumps({'title': 'Stub video', 'duration': duration,\n"
    "                      'filesize_approx': size, 'is_live': False}))\n"
    "    sys.exit(0)\n"
    "out = None\n"
    "for i, a in enumerate(args):\n"
    "    if a == '-o' and i + 1 < len(args):\n"
    "        out = args[i + 1]\n"
    "if out:\n"
    "    dest = out.replace('%(ext)s', 'mp4')\n"
    "    shutil.copyfile(video, dest)\n"
    "    sys.exit(0)\n"
    "sys.exit(1)\n"
)
STUB.chmod(0o755)


def _admin_credential_json():
    import hashlib

    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def start_server(port, extra_env):
    import hashlib

    data_tmp = tempfile.mkdtemp(prefix=f"pastelink_data_{port}_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = tempfile.mkdtemp(prefix=f"pastelink_admin_{port}_")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SHORTSAGE_UPLOADS_DIR"] = str(Path(data_tmp) / "uploads")
    env["LINK_IMPORT_YTDLP_BIN"] = str(STUB)
    env["STUB_VIDEO_PATH"] = str(VIDEO)
    env.update(extra_env)
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return server, data_tmp


def make_req(base):
    def req(method, path, body=None, headers=None, raw_body=None, content_type=None):
        h = dict(headers or {})
        h.setdefault("X-User-Email", "test@shortsage.dev")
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


def admin_login(base, req):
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


def wait_import(req, import_id, timeout=120):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        s, raw = req("GET", f"/api/imports/{import_id}")
        last = jget(raw)
        if last.get("status") in ("done", "failed"):
            return last
        time.sleep(1)
    return last


def wait_job(req, job_id, timeout=30):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        s, raw = req("GET", f"/api/jobs/{job_id}/progress")
        last = jget(raw)
        if last.get("status") == "done":
            return last
        time.sleep(0.5)
    return last


def wait_job_slow(req, job_id, timeout=300, interval=3):
    """Poll a job slowly (transcription takes minutes): every
    `interval` seconds, so the general API limit (60/min on Free)
    never 429s the polls themselves."""
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        s, raw = req("GET", f"/api/jobs/{job_id}/progress")
        last = jget(raw)
        if last.get("status") in ("done", "failed", "cancelled"):
            return last
        time.sleep(interval)
    return last


# ---------------------------------------------------------------- server A: validation
print("== api: fresh server A on :8137 (SSRF guard ON) ==")
server_a, _data_a = start_server(8137, {})
BASE_A = "http://127.0.0.1:8137"
req_a = make_req(BASE_A)
try:
    for _ in range(30):
        s, _ = req_a("GET", "/api/health")
        if s == 200:
            break
        time.sleep(0.5)
    check("server-a-up", s == 200, f"health {s}")
    check("server-a-admin-login", admin_login(BASE_A, req_a))

    # Bad links fail fast with 422.
    for name, url in [
        ("import-vimeo-422", "https://vimeo.com/123456"),
        ("import-page-422", "https://example.com/page.html"),
        ("import-ftp-422", "ftp://example.com/clip.mp4"),
        ("import-empty-422", ""),
        ("import-yt-noid-422", "https://www.youtube.com/watch"),
        ("import-drive-shortid-422", "https://drive.google.com/file/d/ABC/view"),
    ]:
        s, raw = req_a("POST", "/api/upload/link", body={"url": url},
                       headers={"X-Forwarded-For": "10.2.0.1"})
        check(name, s == 422, f"{s} {raw[:200]}")
        reset_limits(req_a)

    # SSRF: private addresses are refused, never fetched.
    for name, url in [
        ("import-ssrf-loopback-422", "http://127.0.0.1:9/x.mp4"),
        ("import-ssrf-private-422", "http://10.0.0.5/x.mp4"),
        ("import-ssrf-localhost-422", "http://localhost/x.mp4"),
        ("import-ssrf-metadata-422", "http://169.254.169.254/latest/meta-data/x.mp4"),
    ]:
        s, raw = req_a("POST", "/api/upload/link", body={"url": url},
                       headers={"X-Forwarded-For": "10.2.0.2"})
        body_txt = raw.decode().lower()
        check(name, s == 422 and ("private" in body_txt or "this server itself" in body_txt),
              f"{s} {raw[:200]}")
        reset_limits(req_a)

    # YouTube duration cap: the stub reports a 99999 s video for
    # "longvideo" URLs — refused before any download starts.
    s, raw = req_a("POST", "/api/upload/link",
                   body={"url": "https://www.youtube.com/watch?v=longvideo12"},
                   headers={"X-Forwarded-For": "10.2.0.3"})
    check("import-yt-toolong-422", s == 422 and "minutes" in raw.decode().lower(), f"{s} {raw[:300]}")
    reset_limits(req_a)

    # A private Drive link: accepted (202), then fails honestly in
    # the worker — never a crash, never a project.
    s, raw = req_a("POST", "/api/upload/link",
                   body={"url": "https://drive.google.com/file/d/1AbC2dEf3GhIjKlMnOpQrStUvWxYz/view"},
                   headers={"X-Forwarded-For": "10.2.0.4"})
    check("import-drive-private-202", s == 202, f"{s} {raw[:200]}")
    if s == 202:
        imp = wait_import(req_a, jget(raw).get("import_id", ""), timeout=90)
        check("import-drive-private-failed", imp.get("status") == "failed",
              f"status={imp.get('status')} error={imp.get('error')}")
        check("import-drive-private-message",
              bool(imp.get("error")) and len(imp.get("error") or "") > 10, str(imp.get("error")))
        check("import-drive-private-no-project", not imp.get("project_id"), str(imp))
    reset_limits(req_a)

    # Status visibility: another user gets a 404, not the record.
    s, raw = req_a("POST", "/api/upload/link",
                   body={"url": "https://drive.google.com/file/d/1AbC2dEf3GhIjKlMnOpQrStUvWxYz/view"},
                   headers={"X-Forwarded-For": "10.2.0.5"})
    check("import-drive-202-again", s == 202, f"{s} {raw[:200]}")
    if s == 202:
        iid = jget(raw).get("import_id", "")
        s2, _ = req_a("GET", f"/api/imports/{iid}", headers={"X-User-Email": "other@shortsage.dev"})
        check("import-status-other-user-404", s2 == 404, f"{s2}")
        s2, _ = req_a("GET", "/api/imports/does-not-exist")
        check("import-status-unknown-404", s2 == 404, f"{s2}")
    reset_limits(req_a)

    # The upload limit counts link imports: 5 go through, the 6th 429s.
    ok = 0
    for i in range(5):
        s, raw = req_a("POST", "/api/upload/link",
                       body={"url": f"https://www.youtube.com/watch?v=dQw4w9WgXc{i}"},
                       headers={"X-Forwarded-For": "10.2.0.6"})
        if s == 202:
            ok += 1
    check("import-limit-5-ok", ok == 5, f"{ok}/5 accepted")
    s, raw = req_a("POST", "/api/upload/link",
                   body={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
                   headers={"X-Forwarded-For": "10.2.0.6"})
    check("import-limit-6th-429", s == 429, f"{s} {raw[:200]}")
    reset_limits(req_a)
finally:
    server_a.terminate()
    try:
        server_a.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server_a.kill()

# ---------------------------------------------------------------- server B: end to end
print("== api: fresh server B on :8138 (local hosts allowed) ==")


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D102 - keep test output clean
        pass


httpd = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
http_port = httpd.server_address[1]
os.chdir("/tmp")
file_server = threading.Thread(target=httpd.serve_forever, daemon=True)
file_server.start()
# Serve the test video + a non-video file from /tmp.
Path("/tmp/video.mp4").write_bytes(VIDEO.read_bytes())
Path("/tmp/notvideo.txt").write_text("hello, not a video")

server_b, _data_b = start_server(8138, {"LINK_IMPORT_ALLOW_PRIVATE_HOSTS": "1"})
BASE_B = "http://127.0.0.1:8138"
req_b = make_req(BASE_B)
try:
    for _ in range(30):
        s, _ = req_b("GET", "/api/health")
        if s == 200:
            break
        time.sleep(0.5)
    check("server-b-up", s == 200, f"health {s}")
    check("server-b-admin-login", admin_login(BASE_B, req_b))

    # Direct URL end to end: local server -> project ready, job done.
    s, raw = req_b("POST", "/api/upload/link",
                   body={"url": f"http://127.0.0.1:{http_port}/video.mp4",
                         "name": "Direct link test video", "plan_slug": "creator"},
                   headers={"X-Forwarded-For": "10.3.0.1"})
    check("import-direct-202", s == 202, f"{s} {raw[:300]}")
    direct_pid = direct_jid = None
    if s == 202:
        imp = wait_import(req_b, jget(raw).get("import_id", ""), timeout=120)
        check("import-direct-done", imp.get("status") == "done", f"status={imp.get('status')} error={imp.get('error')}")
        check("import-direct-source", imp.get("source") == "direct", str(imp))
        direct_pid, direct_jid = imp.get("project_id"), imp.get("job_id")
        check("import-direct-ids", bool(direct_pid and direct_jid), str(imp))
        if direct_jid:
            snap = wait_job(req_b, direct_jid, timeout=30)
            check("import-direct-job-done", snap.get("status") == "done", str(snap))
        if direct_pid:
            s2, raw2 = req_b("GET", f"/api/projects/{direct_pid}")
            proj = jget(raw2)
            check("import-direct-project-ready", proj.get("status") == "ready", str(proj))
            check("import-direct-duration-5", proj.get("duration_sec") == 5.0, str(proj))
            check("import-direct-resolution", proj.get("width") == 640 and proj.get("height") == 360, str(proj))
            s2, raw2 = req_b("GET", f"/api/projects/{direct_pid}/download")
            check("import-direct-download-bytes", s2 == 200 and raw2 == VIDEO.read_bytes(),
                  f"{s2} {len(raw2)} bytes")
    reset_limits(req_b)

    # A direct link that claims to be a video but is not one fails
    # honestly (magic-byte sniff, after the download).
    Path("/tmp/fake.mp4").write_text("hello, not a video at all")
    s, raw = req_b("POST", "/api/upload/link",
                   body={"url": f"http://127.0.0.1:{http_port}/fake.mp4"},
                   headers={"X-Forwarded-For": "10.3.0.2"})
    check("import-direct-notvideo-202", s == 202, f"{s} {raw[:200]}")
    if s == 202:
        imp = wait_import(req_b, jget(raw).get("import_id", ""), timeout=60)
        check("import-direct-notvideo-failed", imp.get("status") == "failed",
              f"status={imp.get('status')} error={imp.get('error')}")
        check("import-direct-notvideo-message", "not a video" in (imp.get("error") or "").lower(),
              str(imp.get("error")))
    reset_limits(req_b)

    # Stub-YouTube end to end: metadata + download + same pipeline.
    s, raw = req_b("POST", "/api/upload/link",
                   body={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                         "name": "Stub YouTube test", "plan_slug": "creator"},
                   headers={"X-Forwarded-For": "10.3.0.3"})
    check("import-yt-202", s == 202, f"{s} {raw[:300]}")
    yt_pid = yt_jid = None
    if s == 202:
        imp = wait_import(req_b, jget(raw).get("import_id", ""), timeout=120)
        check("import-yt-done", imp.get("status") == "done", f"status={imp.get('status')} error={imp.get('error')}")
        check("import-yt-source", imp.get("source") == "youtube", str(imp))
        check("import-yt-title", imp.get("title") == "Stub video", str(imp))
        yt_pid, yt_jid = imp.get("project_id"), imp.get("job_id")
        if yt_jid:
            snap = wait_job(req_b, yt_jid, timeout=30)
            check("import-yt-job-done", snap.get("status") == "done", str(snap))
        if yt_pid:
            s2, raw2 = req_b("GET", f"/api/projects/{yt_pid}")
            check("import-yt-project-ready", jget(raw2).get("status") == "ready", str(raw2[:300]))
    reset_limits(req_b)

    # Analyse attempt on the real import (informational only): the
    # box may have no live Gemini key, so highlights can fail — the
    # import itself is already proven above; this only records what
    # the analyse step did here. Polls slowly (3 s) so the general
    # API limit never 429s the polls themselves.
    if direct_pid:
        s, raw = req_b("POST", f"/api/projects/{direct_pid}/analyze", body={},
                       headers={"X-Forwarded-For": "10.3.0.4"})
        note(f"analyse call: HTTP {s} {raw[:200]!r}")
        if s == 202:
            job = jget(raw).get("job") or {}
            snap = wait_job_slow(req_b, job.get("id", ""), timeout=300, interval=3)
            note(f"analyse job: status={snap.get('status')} stage={snap.get('stage')} "
                 f"percent={snap.get('percent')} message={str(snap.get('message'))[:200]}")
            s2, raw2 = req_b("GET", f"/api/projects/{direct_pid}/analysis")
            if s2 == 200:
                analysis = jget(raw2)
                note(f"analysis stored: transcript_segments={len(analysis.get('segments', []) or [])} "
                     f"highlights={len(analysis.get('highlights', []) or [])} "
                     f"language={analysis.get('language')}")
            else:
                note(f"analysis read: HTTP {s2} {raw2[:150]!r}")
            if snap.get("status") == "done":
                note("analyse reached done on this box")
            else:
                note("analyse did NOT reach done here (see message above — likely no live Gemini key)")
finally:
    server_b.terminate()
    try:
        server_b.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server_b.kill()
    httpd.shutdown()

print(f"\nPaste-link import tests: {PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
