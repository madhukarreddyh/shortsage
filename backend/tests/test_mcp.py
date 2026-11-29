"""MCP tests for ShortSage (2026-11-26).

Starts a fresh uvicorn on port 8105 with EVERY data dir pointed at
a temp dir (same harness shape as tests/test_public_api.py),
Supabase blanked (X-User-Email is the local-dev identity),
fakeredis for the rate limiter, tiny Whisper model.

Covers, end to end against the real server:
 1. MCP protocol: initialize / tools/list (20 tools) / unknown
    method -> -32601 / malformed JSON -> -32700 / notification
    -> no reply / unknown tool -> -32602.
 2. MCP tools end to end: health, list videos, upload, get video,
    analyze (pauses waiting_for_pro on this keyless server — the
    wait is resolved through the new pro-wait tools: wait_for_job
    returns the waiting state promptly, pro-wait status shows the
    plain message, use-lite runs it with Lite and the analysis
    carries lite_accuracy_notice), wait for job, list clips
    (empty), render, wait, list clips, download (real MP4),
    wallet, analytics, key info, webhooks (list/create/test/delete)
    with HMAC-verified delivery. Plus the cancel flow: a second
    video waits, then cancel releases the held minutes (reserve
    held while waiting, released on cancel); cross-account
    pro-wait -> 404; use-lite after cancel -> 409; pro-wait
    status before any analyze -> 404.
 3. Exactly-once webhook events: the completion hook AND the poll
    path both observe a terminal job, but each event is delivered
    exactly once.
 4. Webhook events fire on job completion WITHOUT any polling
    (the webhook-delivery fix): analyze + render complete, the
    local catch server receives video.analyzed + clip.rendered
    with valid HMAC signatures, while nothing polls the job.
 5. Cross-owner isolation: a second Business customer's webhook
    receives nothing from the first customer's jobs, and neither
    customer can list the other's videos.
 6. Unsubscribe stops delivery: after the webhook is deleted, a
    new analyze delivers nothing.
 7. Rate limit: 120/min/key -> 429 with Retry-After (fresh key).
 8. Disabled API: v1 -> 404 via MCP and direct calls; re-enable.
 9. Leak checks: no full key, key hash, webhook secret, or the
    other customer's email in any non-creation response.

Run:  backend/.venv/bin/python backend/tests/test_mcp.py
Exits 0 only when every check passes.
"""
import hashlib
import hmac
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # backend/
REPO = ROOT.parent
BASE = "http://127.0.0.1:8105"
CATCH_PORT = 8899
BIZ = "biz-mcp@test.com"
BIZ2 = "biz2-mcp@test.com"
FREE = "free-mcp@test.com"
VIDEO = str(REPO / "backend" / "tests" / "media" / "test_en.mp4")
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "admin-test-pw-123"

ADMIN: dict[str, str] = {}
ALL_RESPONSES: list[str] = []  # every non-creation response body, for leak checks
KEYS: dict[str, str] = {}      # label -> full key (NEVER printed)
SECRETS: list[str] = []        # webhook secrets (creation responses only)

CHECKS = 0
FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def _admin_credential_json() -> str:
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def req(method, path, body=None, headers=None, raw_body=None, content_type=None):
    data = raw_body
    h = {}
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = content_type or "application/json"
    if headers:
        h.update(headers)
    if "X-User-Email" not in h and "x-api-key" not in {k.lower() for k in h}:
        h["X-User-Email"] = BIZ
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def jreq(method, path, body=None, headers=None, raw_body=None, content_type=None):
    status, hdrs, raw = req(method, path, body, headers, raw_body, content_type)
    text = raw.decode(errors="replace")
    try:
        parsed = json.loads(text) if text else {}
    except json.JSONDecodeError:
        parsed = {}
    return status, hdrs, parsed, text


def record(text: str) -> None:
    ALL_RESPONSES.append(text)


def key_headers(key: str) -> dict:
    return {"X-API-Key": key}


def admin_login() -> bool:
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            cookie = resp.headers.get("Set-Cookie") or ""
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
    except Exception:
        pass
    return False


# --- local webhook catch server ----------------------------------------------
RECEIVED: list[dict] = []


class _Receiver(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        RECEIVED.append({"path": self.path, "headers": dict(self.headers), "body": body})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, *args):  # noqa: D102
        pass


def received_on(path: str, event: str | None = None, project_id: str | None = None) -> list[dict]:
    out = []
    for r in RECEIVED:
        if r["path"] != path:
            continue
        try:
            payload = json.loads(r["body"].decode())
        except ValueError:
            continue
        if event is not None and payload.get("event") != event:
            continue
        if project_id is not None and (payload.get("data") or {}).get("project_id") != project_id:
            continue
        out.append({**r, "payload": payload})
    return out


def verify_hmac(rec: dict, secret: str) -> bool:
    # Header lookup is case-insensitive: urllib capitalizes header
    # names on the wire ("X-shortsage-signature"), so an exact-case
    # lookup would silently find nothing.
    sig = ""
    for k, v in (rec.get("headers") or {}).items():
        if k.lower() == "x-shortsage-signature":
            sig = v or ""
            break
    if not sig.startswith("sha256="):
        return False
    want = hmac.new(secret.encode(), rec["body"], hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig[len("sha256="):], want)


def wait_for_delivery(path: str, event: str, project_id: str, timeout: int = 150) -> dict | None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        hits = received_on(path, event, project_id)
        if hits:
            return hits[0]
        time.sleep(1)
    return None


def poll_job_direct(video_id: str, job_id: str, key: str, timeout: int = 600) -> dict | None:
    """Poll via /v1 (the poll path — fires terminal events too)."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        status, _, job, _ = jreq("GET", f"/v1/videos/{video_id}/jobs/{job_id}", headers=key_headers(key))
        if status != 200:
            return None
        st = (job.get("job") or {}).get("status")
        if st == "done":
            return job["job"]
        if st in ("failed", "cancelled"):
            return job["job"]
        time.sleep(2)
    return None


def wait_for_pro_wait(video_id: str, key: str, timeout: int = 180) -> dict | None:
    """Poll GET /v1/videos/{id}/pro-wait until the wait record
    exists. This reads the wait record only — it never polls the
    job, so it cannot fire webhook events (the no-poll section
    stays honest)."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        status, _, w, _ = jreq("GET", f"/v1/videos/{video_id}/pro-wait", headers=key_headers(key))
        if status == 200:
            return w
        time.sleep(2)
    return None


def resolve_pro_wait_lite(video_id: str, key: str) -> bool:
    """Resolve a waiting job with ShortSage Lite now — one POST
    action, no job polling."""
    status, _, body, _ = jreq("POST", f"/v1/videos/{video_id}/pro-wait/use-lite", {},
                              headers=key_headers(key))
    return status == 200 and (body.get("wait") or {}).get("status") == "used_lite"


def usage_used(email: str) -> float:
    """Weekly minutes used, from the web usage endpoint."""
    _, _, u, _ = jreq("GET", "/api/usage", headers={"X-User-Email": email})
    try:
        return float((u.get("weekly") or {}).get("used") or 0)
    except (TypeError, ValueError):
        return -1.0


def poll_upload_ready(video_id: str, key: str, timeout: int = 180) -> str | None:
    """Poll the UPLOAD job only (kind=upload: firing is a no-op for
    it, so this cannot mask the no-poll webhook test)."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        status, _, v, _ = jreq("GET", f"/v1/videos/{video_id}", headers=key_headers(key))
        if status == 200:
            if v.get("status") == "ready":
                return "ready"
            if v.get("status") == "failed":
                return "failed"
        time.sleep(2)
    return None


def ensure_selected(video_id: str, email: str) -> bool:
    status, _, v, _ = jreq("GET", f"/v1/videos/{video_id}", headers=key_headers(KEYS["biz"]))
    if ((v.get("analysis") or {}).get("clips_selected") or 0) > 0:
        return True
    _, _, analysis, _ = jreq("GET", f"/api/projects/{video_id}/analysis", headers={"X-User-Email": email})
    segs = (analysis or {}).get("segments") or []
    first = segs[0] if segs else {"start": 0.0, "end": 10.0}
    status, _, _, _ = jreq("PATCH", f"/api/projects/{video_id}/highlights",
                          {"selected": [{"title": "MCP test clip", "start": first["start"], "end": first["end"]}]},
                          {"X-User-Email": email})
    return status == 200


def upload_video(key: str, name: str) -> str:
    boundary = "----test-" + os.urandom(8).hex()
    with open(VIDEO, "rb") as f:
        video_bytes = f.read()
    body_bytes = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"name\"\r\n\r\n{name}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"test_en.mp4\"\r\n"
        f"Content-Type: video/mp4\r\n\r\n".encode() + video_bytes +
        f"\r\n--{boundary}--\r\n".encode())
    status, _, up, text = jreq("POST", "/v1/videos", headers={
        **key_headers(key), "Content-Type": f"multipart/form-data; boundary={boundary}"},
        raw_body=body_bytes, content_type=f"multipart/form-data; boundary={boundary}")
    record(text)
    if status != 202:
        return ""
    return up.get("video_id") or ""


# --- MCP client (subprocess over stdio) ---------------------------------------
class MCPClient:
    def __init__(self, api_key: str):
        env = dict(os.environ, SHORTSAGE_API_KEY=api_key,
                   SHORTSAGE_API_BASE_URL=BASE)
        self.proc = subprocess.Popen(
            [str(ROOT / ".venv" / "bin" / "python"), str(ROOT / "mcp_server.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, env=env)
        self._queue: queue.Queue = queue.Queue()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._next_id = 1

    def _read_loop(self) -> None:
        try:
            for line in self.proc.stdout:
                self._queue.put(line)
        except Exception:
            pass

    def send_raw(self, line: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def send(self, method: str, params: dict | None = None, with_id: bool = True) -> int | None:
        msg: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        mid = None
        if with_id:
            mid = self._next_id
            self._next_id += 1
            msg["id"] = mid
        self.send_raw(json.dumps(msg))
        return mid

    def recv(self, timeout: float = 30) -> dict | None:
        try:
            line = self._queue.get(timeout=timeout)
        except queue.Empty:
            return None
        try:
            return json.loads(line)
        except ValueError:
            return {"_unparsable": line}

    def request(self, method: str, params: dict | None = None, timeout: float = 30) -> dict | None:
        mid = self.send(method, params)
        for _ in range(20):
            msg = self.recv(timeout)
            if msg is None:
                return None
            if msg.get("id") == mid:
                return msg
        return None

    def call_tool(self, name: str, args: dict | None = None, timeout: float = 600) -> dict | None:
        return self.request("tools/call", {"name": name, "arguments": args or {}}, timeout=timeout)

    def tool_text(self, name: str, args: dict | None = None, timeout: float = 600,
                  record_response: bool = True) -> tuple[dict | None, bool, str]:
        """Returns (parsed_json_or_None, is_error, raw_text). Creation
        responses (create webhook) are NOT recorded — they carry the
        secret shown once, and the leak check scans recorded text."""
        msg = self.call_tool(name, args, timeout=timeout)
        if msg is None or "result" not in msg:
            return None, True, json.dumps(msg)[:300]
        result = msg["result"]
        text = ""
        for part in result.get("content") or []:
            if part.get("type") == "text":
                text += part.get("text") or ""
        if record_response:
            record(text)
        try:
            return json.loads(text), bool(result.get("isError")), text
        except ValueError:
            return None, bool(result.get("isError")), text

    def stop(self) -> None:
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


def main() -> int:
    tmpdir = tempfile.mkdtemp(prefix="mcp_")
    env = dict(os.environ, ADMIN_TOKEN="test-admin-token-123",
               PYTHONUNBUFFERED="1", REDIS_URL="fakeredis://",
               SUPABASE_URL="", SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="",
               SHORTSAGE_STORAGE_SWEEP_ENABLED="0",
               SHORTSAGE_DATA_DIR=tmpdir,
               SHORTSAGE_UPLOADS_DIR=os.path.join(tmpdir, "uploads"),
               SHORTSAGE_PUBLIC_API_DATA_DIR=tmpdir,
               SHORTSAGE_ADMIN_DATA_DIR=tmpdir,
               SHORTSAGE_ADMIN_CREDENTIALS_JSON=_admin_credential_json(),
               SHORTSAGE_ADMIN_AUDIT_DATA_DIR=tmpdir,
               SHORTSAGE_ADMIN_SETTINGS_FILE=os.path.join(tmpdir, "admin_settings.json"),
               SHORTSAGE_ANTICHEAT_DATA_DIR=tmpdir,
               SHORTSAGE_RATE_LIMITS_DATA_DIR=tmpdir,
               SHORTSAGE_FLAGS_DATA_DIR=tmpdir,
               SHORTSAGE_DEVICES_DATA_DIR=tmpdir,
               SHORTSAGE_AUTH_METHODS_DATA_DIR=tmpdir,
               SHORTSAGE_RECOVERY_PIN_DATA_DIR=tmpdir,
               SHORTSAGE_TERMS_DATA_DIR=tmpdir,
               SHORTSAGE_CONNECTIONS_DATA_DIR=os.path.join(tmpdir, "connections"),
               SHORTSAGE_VERSIONS_DATA_DIR=tmpdir,
               SHORTSAGE_REFERRALS_DATA_DIR=tmpdir,
               SHORTSAGE_SUBSCRIPTIONS_DATA_DIR=tmpdir,
               SHORTSAGE_USAGE_LIMITS_DATA_DIR=tmpdir,
               SHORTSAGE_CREDITS_DATA_DIR=tmpdir,
               SHORTSAGE_PLANS_FILE=os.path.join(tmpdir, "plans.json"),
               SHORTSAGE_NOTIFICATIONS_DATA_DIR=tmpdir,
               SHORTSAGE_AI_PROVIDERS_DATA_DIR=tmpdir)
    launcher = (
        "from app.main import app\n"
        "from app import api_v1\n"
        "app.include_router(api_v1.router)\n"
        "import uvicorn\n"
        "uvicorn.run(app, host='127.0.0.1', port=8105, log_level='warning')\n"
    )
    proc = subprocess.Popen(
        [str(ROOT / ".venv" / "bin" / "python"), "-c", launcher],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    catch = ThreadingHTTPServer(("127.0.0.1", CATCH_PORT), _Receiver)
    threading.Thread(target=catch.serve_forever, daemon=True).start()
    mcp: MCPClient | None = None
    try:
        for _ in range(60):
            try:
                status, _, _ = req("GET", "/api/health")
                if status == 200:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        else:
            print("FAIL: server did not come up")
            return 1
        if not admin_login():
            print("FAIL: admin cookie login failed")
            return 1

        # Business plans for both API customers.
        for email in (BIZ, BIZ2):
            status, _, _, _ = jreq("POST", f"/api/admin/users/{urllib.parse.quote(email)}/plan",
                                   {"plan_slug": "enterprise", "billing": "monthly"}, ADMIN)
            check(f"admin sets Business plan for {email}", status == 200, f"got {status}")

        # Admin enables the Public API.
        status, _, settings, text = jreq("PATCH", "/api/admin/public-api/settings",
                                         {"enabled": True}, ADMIN)
        record(text)
        check("admin enables Public API", status == 200 and settings.get("enabled") is True,
              f"got {status}: {text[:200]}")

        # Self-serve keys for both customers.
        for label, email in (("biz", BIZ), ("biz2", BIZ2)):
            status, _, created, _ = jreq("POST", "/api/me/api-keys", {"name": f"{label} key"},
                                         {"X-User-Email": email})
            check(f"{label} creates own API key -> 201", status == 201, f"got {status}")
            KEYS[label] = created.get("api_key") or ""
            check(f"{label} key has sk_live_ prefix", KEYS[label].startswith("sk_live_"))

        print("1. MCP protocol")
        mcp = MCPClient(KEYS["biz"])
        init = mcp.request("initialize", {"protocolVersion": "2024-11-05",
                                          "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}})
        check("initialize answers protocolVersion 2024-11-05",
              (init or {}).get("result", {}).get("protocolVersion") == "2024-11-05", str(init)[:200])
        check("initialize names the server shortsage-mcp",
              (init or {}).get("result", {}).get("serverInfo", {}).get("name") == "shortsage-mcp",
              str(init)[:200])
        check("initialize offers tools capability",
              "tools" in ((init or {}).get("result", {}).get("capabilities") or {}), str(init)[:200])
        mcp.send("notifications/initialized", with_id=False)
        lst = mcp.request("tools/list")
        tools = ((lst or {}).get("result") or {}).get("tools") or []
        names = {t.get("name") for t in tools}
        expected = {"shortsage_health", "shortsage_list_videos", "shortsage_upload_video",
                    "shortsage_get_video", "shortsage_analyze_video", "shortsage_get_job",
                    "shortsage_wait_for_job", "shortsage_pro_wait_status",
                    "shortsage_pro_wait_use_lite", "shortsage_pro_wait_cancel",
                    "shortsage_list_clips", "shortsage_render_video",
                    "shortsage_download_clip", "shortsage_wallet", "shortsage_analytics",
                    "shortsage_key_info", "shortsage_list_webhooks", "shortsage_create_webhook",
                    "shortsage_delete_webhook", "shortsage_test_webhook"}
        check("tools/list returns all 20 tools", names == expected, f"missing={expected - names} extra={names - expected}")
        check("every tool has a description and inputSchema",
              all(t.get("description") and isinstance(t.get("inputSchema"), dict) for t in tools))
        unknown = mcp.request("resources/list")
        check("unknown method -> -32601", (unknown or {}).get("error", {}).get("code") == -32601,
              str(unknown)[:200])
        mcp.send_raw("{not json")
        bad = mcp.recv(timeout=10)
        check("malformed JSON -> -32700", (bad or {}).get("error", {}).get("code") == -32700,
              str(bad)[:200])
        # A notification produces no reply: send one, then ping, and
        # the only line that arrives must be the ping reply.
        mcp.send("notifications/initialized", with_id=False)
        ping = mcp.request("ping", timeout=10)
        check("ping answers {}", (ping or {}).get("result") == {}, str(ping)[:200])
        extra = mcp.recv(timeout=2)
        check("notification produced no reply", extra is None, str(extra)[:200])
        unk_tool = mcp.request("tools/call", {"name": "shortsage_nope", "arguments": {}})
        check("unknown tool -> -32602", (unk_tool or {}).get("error", {}).get("code") == -32602,
              str(unk_tool)[:200])

        print("2. MCP tools end to end (upload -> analyze -> render -> download)")
        out, err, _ = mcp.tool_text("shortsage_health")
        check("MCP health -> ok", not err and (out or {}).get("status") == "ok", str(out)[:200])
        out, err, _ = mcp.tool_text("shortsage_list_videos")
        check("MCP list videos starts empty", not err and (out or {}).get("videos") == [], str(out)[:200])
        # Webhook first, so the exactly-once check below can observe
        # both the completion hook and the poll path firing.
        out, err, _ = mcp.tool_text("shortsage_create_webhook",
                                    {"url": f"http://127.0.0.1:{CATCH_PORT}/hook",
                                     "events": ["video.analyzed", "clip.rendered"]},
                                    record_response=False)
        check("MCP create webhook -> id + secret once",
              not err and bool((out or {}).get("id")) and bool((out or {}).get("secret")), str(out)[:200])
        hook_a = (out or {}).get("id") or ""
        SECRETS.append((out or {}).get("secret") or "")
        out, err, _ = mcp.tool_text("shortsage_upload_video", {"file_path": VIDEO, "name": "mcp e2e"})
        check("MCP upload -> 202 + video id", not err and bool((out or {}).get("video_id")), str(out)[:300])
        video_a = (out or {}).get("video_id") or ""
        upload_job = ((out or {}).get("job") or {}).get("id") or ""
        out, err, _ = mcp.tool_text("shortsage_wait_for_job", {"video_id": video_a, "job_id": upload_job},
                                    timeout=240)
        check("MCP wait for upload validation -> done",
              not err and ((out or {}).get("job") or {}).get("status") == "done", str(out)[:300])
        out, err, _ = mcp.tool_text("shortsage_analyze_video", {"video_id": video_a, "language": "en"})
        check("MCP analyze -> 202 + job", not err and bool(((out or {}).get("job") or {}).get("id")),
              str(out)[:300])
        check("MCP analyze charges 0.25 minutes",
              abs(float((out or {}).get("minutes_charged") or -1) - 0.25) < 0.01, str(out)[:200])
        analyze_job_a = ((out or {}).get("job") or {}).get("id") or ""
        # The isolated server has no Pro key, so a Business (Pro
        # default) analyze pauses as waiting_for_pro instead of
        # silently falling back to Lite. wait_for_job must return
        # the waiting state PROMPTLY, not burn its timeout.
        t0 = time.monotonic()
        out, err, _ = mcp.tool_text("shortsage_wait_for_job",
                                    {"video_id": video_a, "job_id": analyze_job_a, "timeout_sec": 60},
                                    timeout=120)
        waited = time.monotonic() - t0
        check("MCP wait for analyze -> waiting_for_pro promptly",
              not err and ((out or {}).get("job") or {}).get("status") == "waiting_for_pro"
              and waited < 30, f"waited={waited:.1f}s {str(out)[:300]}")
        check("MCP waiting job carries the Pro-wait reason",
              ((out or {}).get("pro_wait") or {}).get("reason") == "pro_unavailable", str(out)[:300])
        out, err, _ = mcp.tool_text("shortsage_pro_wait_status", {"video_id": video_a})
        check("MCP pro-wait status -> waiting + plain message",
              not err and (out or {}).get("status") == "waiting"
              and (out or {}).get("reason") == "pro_unavailable"
              and (out or {}).get("message") == "ShortSage Pro is not available right now. Your video is waiting — it will start automatically when Pro is back."
              and "may not be fully accurate" in (out or {}).get("lite_note") or "",
              str(out)[:300])
        out, err, _ = mcp.tool_text("shortsage_pro_wait_use_lite", {"video_id": video_a})
        check("MCP pro-wait use-lite -> used_lite + job",
              not err and (out or {}).get("wait", {}).get("status") == "used_lite"
              and bool(((out or {}).get("job") or {}).get("id")), str(out)[:300])
        out, err, _ = mcp.tool_text("shortsage_wait_for_job", {"video_id": video_a, "job_id": analyze_job_a},
                                    timeout=600)
        check("MCP wait for analyze -> done",
              not err and ((out or {}).get("job") or {}).get("status") == "done", str(out)[:300])
        out, err, _ = mcp.tool_text("shortsage_get_video", {"video_id": video_a})
        check("MCP get video -> analysis done",
              not err and (out or {}).get("analysis_state") == "done", str(out)[:200])
        _, _, analysis_a, _ = jreq("GET", f"/api/projects/{video_a}/analysis", headers={"X-User-Email": BIZ})
        check("Lite-now analysis carries lite_accuracy_notice",
              (analysis_a or {}).get("lite_accuracy_notice") is True, str(analysis_a)[:200])
        out, err, _ = mcp.tool_text("shortsage_list_clips", {"video_id": video_a})
        check("MCP clips empty before render", not err and (out or {}).get("clips") == [], str(out)[:200])
        check("MCP ensure selected clips", ensure_selected(video_a, BIZ))
        out, err, _ = mcp.tool_text("shortsage_render_video", {"video_id": video_a})
        check("MCP render -> 202 + job", not err and bool(((out or {}).get("job") or {}).get("id")),
              str(out)[:300])
        render_job_a = ((out or {}).get("job") or {}).get("id") or ""
        out, err, _ = mcp.tool_text("shortsage_wait_for_job", {"video_id": video_a, "job_id": render_job_a},
                                    timeout=600)
        check("MCP wait for render -> done",
              not err and ((out or {}).get("job") or {}).get("status") == "done", str(out)[:300])
        out, err, _ = mcp.tool_text("shortsage_list_clips", {"video_id": video_a})
        clips_a = (out or {}).get("clips") or []
        check("MCP list clips -> at least one rendered clip", not err and len(clips_a) >= 1,
              f"got {len(clips_a)}")
        check("MCP clips carry download URLs",
              all((c.get("download_url") or "").startswith("/v1/clips/") for c in clips_a))
        clip_a = (clips_a[0] or {}).get("clip_id") or ""
        dl_path = os.path.join(tmpdir, "clip_a.mp4")
        out, err, _ = mcp.tool_text("shortsage_download_clip", {"clip_id": clip_a, "save_to": dl_path})
        check("MCP download clip -> saved bytes", not err and (out or {}).get("bytes", 0) > 1000,
              str(out)[:200])
        with open(dl_path, "rb") as f:
            magic = f.read(12)
        check("downloaded clip is a real MP4 (ftyp)", magic[4:8] == b"ftyp", magic[:12])
        out, err, _ = mcp.tool_text("shortsage_wallet")
        check("MCP wallet shows API minutes used",
              not err and (out or {}).get("api_minutes_used_this_week", 0) > 0, str(out)[:300])
        out, err, _ = mcp.tool_text("shortsage_analytics")
        check("MCP analytics counts requests",
              not err and (out or {}).get("total_requests", 0) > 0, str(out)[:300])
        out, err, _ = mcp.tool_text("shortsage_key_info")
        check("MCP key info shows prefix, never the key",
              not err and (out or {}).get("prefix") and KEYS["biz"] not in json.dumps(out), str(out)[:200])
        out, err, _ = mcp.tool_text("shortsage_list_webhooks")
        check("MCP list webhooks shows the created hook",
              not err and any(w.get("id") == hook_a for w in (out or {}).get("webhooks") or []),
              str(out)[:300])

        print("2b. Pro-wait cancel + error semantics (API gets the same choice)")
        used_before = usage_used(BIZ)
        out, err, _ = mcp.tool_text("shortsage_upload_video", {"file_path": VIDEO, "name": "pro-wait cancel"})
        check("cancel-flow upload -> 202 + video id",
              not err and bool((out or {}).get("video_id")), str(out)[:300])
        video_d = (out or {}).get("video_id") or ""
        upload_job_d = ((out or {}).get("job") or {}).get("id") or ""
        out, err, _ = mcp.tool_text("shortsage_wait_for_job", {"video_id": video_d, "job_id": upload_job_d},
                                    timeout=240)
        check("cancel-flow upload validation -> done",
              not err and ((out or {}).get("job") or {}).get("status") == "done", str(out)[:300])
        status, _, _, text = jreq("GET", f"/v1/videos/{video_d}/pro-wait", headers=key_headers(KEYS["biz"]))
        record(text)
        check("pro-wait status before analyze -> 404", status == 404, f"got {status}")
        out, err, _ = mcp.tool_text("shortsage_analyze_video", {"video_id": video_d, "language": "en"})
        check("cancel-flow analyze -> 202 + job",
              not err and bool(((out or {}).get("job") or {}).get("id")), str(out)[:300])
        analyze_job_d = ((out or {}).get("job") or {}).get("id") or ""
        wait_d = wait_for_pro_wait(video_d, KEYS["biz"])
        check("cancel-flow job pauses as waiting_for_pro",
              wait_d is not None and (wait_d or {}).get("reason") == "pro_unavailable",
              str(wait_d)[:200])
        used_waiting = usage_used(BIZ)
        check("cancel-flow reserve held while waiting",
              used_waiting > used_before, f"before={used_before} waiting={used_waiting}")
        status, _, _, text = jreq("GET", f"/v1/videos/{video_d}/pro-wait", headers=key_headers(KEYS["biz2"]))
        record(text)
        check("cross-account pro-wait -> 404", status == 404, f"got {status}")
        out, err, _ = mcp.tool_text("shortsage_pro_wait_cancel", {"video_id": video_d})
        check("MCP pro-wait cancel -> cancelled + job",
              not err and (out or {}).get("wait", {}).get("status") == "cancelled"
              and ((out or {}).get("job") or {}).get("status") == "cancelled", str(out)[:300])
        used_after = usage_used(BIZ)
        check("cancel releases the held minutes",
              abs(used_after - used_before) < 0.01, f"before={used_before} after={used_after}")
        out, err, raw = mcp.tool_text("shortsage_pro_wait_use_lite", {"video_id": video_d})
        check("use-lite after cancel -> 409 error", err and "409" in raw, raw[:200])
        out, err, raw = mcp.tool_text("shortsage_pro_wait_status", {"video_id": video_d})
        check("pro-wait status after cancel shows the cancelled record",
              not err and (out or {}).get("status") == "cancelled", raw[:200])

        print("3. Exactly-once webhook events (hook + poll both observe the job)")
        time.sleep(3)  # let any in-flight delivery land
        an_deliveries = [r for r in received_on(f"/hook", "video.analyzed", video_a)
                         if (r["payload"].get("data") or {}).get("job_id") == analyze_job_a]
        check("video.analyzed delivered exactly once", len(an_deliveries) == 1,
              f"got {len(an_deliveries)}")
        if an_deliveries:
            check("video.analyzed delivery has a valid HMAC",
                  verify_hmac(an_deliveries[0], SECRETS[0]))
        ren_deliveries = [r for r in received_on(f"/hook", "clip.rendered", video_a)
                          if (r["payload"].get("data") or {}).get("job_id") == render_job_a]
        check("clip.rendered delivered exactly once", len(ren_deliveries) == 1,
              f"got {len(ren_deliveries)}")
        if ren_deliveries:
            check("clip.rendered delivery has a valid HMAC",
                  verify_hmac(ren_deliveries[0], SECRETS[0]))
            check("clip.rendered payload lists clips",
                  len(((ren_deliveries[0]["payload"].get("data") or {}).get("clips") or [])) >= 1)
        out, err, _ = mcp.tool_text("shortsage_test_webhook", {"webhook_id": hook_a})
        check("MCP test webhook -> 200", not err, str(out)[:200])
        time.sleep(3)
        # webhook.test carries no project_id, so match by event only
        # (received_on with project_id=None matches any project).
        test_deliveries = received_on("/hook", "webhook.test")
        check("webhook.test event delivered", len(test_deliveries) >= 1, f"got {len(test_deliveries)}")
        if test_deliveries:
            check("webhook.test delivery has a valid HMAC",
                  verify_hmac(test_deliveries[0], SECRETS[0]))
        out, err, _ = mcp.tool_text("shortsage_delete_webhook", {"webhook_id": hook_a})
        check("MCP delete webhook -> ok", not err, str(out)[:200])
        out, err, _ = mcp.tool_text("shortsage_list_webhooks")
        check("webhook gone after delete",
              not err and not any(w.get("id") == hook_a for w in (out or {}).get("webhooks") or []))

        print("4. Webhook events fire on completion, with NO polling")
        status, _, created, _ = jreq("POST", "/v1/webhooks",
                                     {"url": f"http://127.0.0.1:{CATCH_PORT}/hook",
                                      "events": ["video.analyzed", "clip.rendered"]},
                                     headers=key_headers(KEYS["biz"]))
        check("direct webhook create -> 201", status == 201, f"got {status}")
        hook_b = created.get("id") or ""
        secret_b = created.get("secret") or ""
        SECRETS.append(secret_b)
        # Second customer's webhook on its own path — must stay silent.
        status, _, created2, _ = jreq("POST", "/v1/webhooks",
                                      {"url": f"http://127.0.0.1:{CATCH_PORT}/hook-biz2",
                                       "events": ["video.analyzed", "clip.rendered", "clip.failed"]},
                                      headers=key_headers(KEYS["biz2"]))
        check("second customer creates own webhook -> 201", status == 201, f"got {status}")
        video_b = upload_video(KEYS["biz"], "no-poll e2e")
        check("second video uploaded", bool(video_b))
        # Only the upload job is polled (firing is a no-op for it).
        check("upload validation reaches ready", poll_upload_ready(video_b, KEYS["biz"]) == "ready")
        # Analyze WITHOUT polling the job or the video afterwards.
        status, _, an, text = jreq("POST", f"/v1/videos/{video_b}/analyze", {"language": "en"},
                                   headers=key_headers(KEYS["biz"]))
        record(text)
        check("analyze #2 -> 202", status == 202, f"got {status}: {text[:200]}")
        job_b = (an.get("job") or {}).get("id") or ""
        # Pro is unavailable on this keyless server, so the job
        # pauses. Resolve it with one Lite-now action (no job
        # polling — the no-poll claim below stays honest), then the
        # completion hook is the only path that can fire the event.
        check("analyze #2 pauses waiting for Pro",
              wait_for_pro_wait(video_b, KEYS["biz"]) is not None)
        check("analyze #2 resolved with Lite now", resolve_pro_wait_lite(video_b, KEYS["biz"]))
        got = wait_for_delivery("/hook", "video.analyzed", video_b, timeout=180)
        check("video.analyzed arrives with NO polling", got is not None)
        if got is not None:
            check("no-poll video.analyzed has the right job id",
                  (got["payload"].get("data") or {}).get("job_id") == job_b)
            check("no-poll video.analyzed has a valid HMAC", verify_hmac(got, secret_b))
        check("second customer got nothing for the first customer's job",
              len(received_on("/hook-biz2", "video.analyzed", video_b)) == 0)
        check("selected clips ready for render #2", ensure_selected(video_b, BIZ))
        status, _, ren, text = jreq("POST", f"/v1/videos/{video_b}/render", {},
                                    headers=key_headers(KEYS["biz"]))
        record(text)
        check("render #2 -> 202", status == 202, f"got {status}: {text[:200]}")
        job_rb = (ren.get("job") or {}).get("id") or ""
        got2 = wait_for_delivery("/hook", "clip.rendered", video_b, timeout=180)
        check("clip.rendered arrives with NO polling", got2 is not None)
        if got2 is not None:
            check("no-poll clip.rendered has the right job id",
                  (got2["payload"].get("data") or {}).get("job_id") == job_rb)
            check("no-poll clip.rendered has a valid HMAC", verify_hmac(got2, secret_b))
            check("no-poll clip.rendered lists clips",
                  len(((got2["payload"].get("data") or {}).get("clips") or [])) >= 1)
        check("second customer got nothing for the render either",
              len(received_on("/hook-biz2", "clip.rendered", video_b)) == 0)
        status, _, mine, text = jreq("GET", "/v1/videos", headers=key_headers(KEYS["biz2"]))
        record(text)
        check("second customer cannot list the first customer's videos",
              status == 200 and not any(v.get("id") == video_b for v in (mine.get("videos") or [])),
              text[:200])

        print("5. Unsubscribe stops delivery")
        status, _, _, text = jreq("DELETE", f"/v1/webhooks/{hook_b}", headers=key_headers(KEYS["biz"]))
        record(text)
        check("delete webhook #2 -> 200", status == 200, f"got {status}")
        video_c = upload_video(KEYS["biz"], "after-unsubscribe")
        check("third video uploaded", bool(video_c))
        check("upload #3 reaches ready", poll_upload_ready(video_c, KEYS["biz"]) == "ready")
        status, _, an3, text = jreq("POST", f"/v1/videos/{video_c}/analyze", {"language": "en"},
                                    headers=key_headers(KEYS["biz"]))
        record(text)
        check("analyze #3 -> 202", status == 202, f"got {status}: {text[:200]}")
        job_c = (an3.get("job") or {}).get("id") or ""
        check("analyze #3 pauses waiting for Pro",
              wait_for_pro_wait(video_c, KEYS["biz"]) is not None)
        check("analyze #3 resolved with Lite now", resolve_pro_wait_lite(video_c, KEYS["biz"]))
        job = poll_job_direct(video_c, job_c, KEYS["biz"])
        check("analyze #3 reaches done", job is not None and job.get("status") == "done")
        time.sleep(10)
        after = [r for r in received_on("/hook", "video.analyzed", video_c)]
        check("no delivery after unsubscribe", len(after) == 0, f"got {len(after)}")
        check("second customer's webhook also stayed silent",
              len(received_on("/hook-biz2", "video.analyzed", video_c)) == 0)

        print("6. Rate limit (fresh key, 125 rapid calls)")
        status, _, created3, _ = jreq("POST", "/api/me/api-keys", {"name": "rate key"},
                                      {"X-User-Email": BIZ})
        check("fresh key for rate test -> 201", status == 201, f"got {status}")
        rate_key = created3.get("api_key") or ""
        KEYS["rate"] = rate_key
        seen_429 = False
        retry_after = False
        for _ in range(125):
            status, hdrs, _, _ = jreq("GET", "/v1/health", headers=key_headers(rate_key))
            if status == 429:
                seen_429 = True
                retry_after = "retry-after" in hdrs
                break
        check("125 rapid calls -> 429", seen_429)
        check("429 carries Retry-After", retry_after)

        print("7. Disabled API -> 404, then re-enable")
        status, _, _, text = jreq("PATCH", "/api/admin/public-api/settings", {"enabled": False}, ADMIN)
        record(text)
        check("admin disables Public API", status == 200, f"got {status}")
        out, err, raw = mcp.tool_text("shortsage_health")
        check("MCP health while disabled -> error mentioning 404", err and "404" in raw, raw[:200])
        status, _, _, text = jreq("GET", "/v1/health", headers=key_headers(KEYS["biz"]))
        record(text)
        check("direct /v1/health while disabled -> 404", status == 404, f"got {status}")
        status, _, st, text = jreq("GET", "/api/public-api/status")
        record(text)
        check("status shows coming-soon while disabled",
              st.get("enabled") is False and st.get("coming_soon_message") == "Developer tools coming soon",
              text[:200])
        status, _, _, text = jreq("PATCH", "/api/admin/public-api/settings", {"enabled": True}, ADMIN)
        record(text)
        check("admin re-enables Public API", status == 200, f"got {status}")
        out, err, _ = mcp.tool_text("shortsage_health")
        check("MCP health works again after re-enable", not err and (out or {}).get("status") == "ok",
              str(out)[:200])

        print("8. Leak checks")
        key_hash = hashlib.sha256(KEYS["biz"].encode()).hexdigest()
        blob = "\n".join(ALL_RESPONSES)
        check("no full API key in any non-creation response", KEYS["biz"] not in blob)
        check("no key hash in any non-creation response", key_hash not in blob)
        check("no webhook secret in any non-creation response",
              all(s not in blob for s in SECRETS if s))
        check("other customer's email never leaks into responses", BIZ2 not in blob)

        print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
        if FAILURES:
            print("FAILURES:")
            for f in FAILURES:
                print(" - " + f)
            return 1
        return 0
    finally:
        if mcp is not None:
            mcp.stop()
        catch.shutdown()
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
