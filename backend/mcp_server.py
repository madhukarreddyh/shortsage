"""ShortSage MCP server — stdio JSON-RPC 2.0 (MCP protocol 2024-11-05).

Lets an AI assistant drive ShortSage through the Public API (/v1).
Runs on the USER'S machine (Claude Desktop / any MCP client) and
calls the backend's /v1 HTTP API — every validation, minute charge,
rate limit and watermark rule is the server's, exactly as for any
API client. No logic is duplicated here.

Config (environment):
  SHORTSAGE_API_KEY      required — the user's own API key (Business
                         plan, created from their API access page).
                         Never printed or logged.
  SHORTSAGE_API_BASE_URL optional — default http://127.0.0.1:8000.
                         Point it at the production backend for
                         real use (https://shortsage-backend.onrender.com).

Run:  SHORTSAGE_API_KEY=sk_live_... python -m app.mcp_server
      (from backend/, or: backend/.venv/bin/python backend/mcp_server.py)
Protocol: one JSON-RPC message per line on stdin, replies on stdout.
Logging goes to stderr only — stdout is the protocol channel.

Tools (20): health, list videos, upload a video (local file path),
get a video, analyse a video, get a job, wait for a job, list clips,
render clips, download a clip (to a local path), wallet, analytics,
key info, list/create/delete/test webhooks, and the Pro-wait tools:
check whether a video is paused waiting for ShortSage Pro, use
ShortSage Lite now, or cancel the wait.
"""
from __future__ import annotations

import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "shortsage-mcp"
SERVER_VERSION = "1.0.0"

API_KEY = (os.environ.get("SHORTSAGE_API_KEY") or "").strip()
BASE_URL = (os.environ.get("SHORTSAGE_API_BASE_URL") or "http://127.0.0.1:8000").rstrip("/")

VIDEO_CONTENT_TYPES = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
}


def _log(msg: str) -> None:
    print(f"[shortsage-mcp] {msg}", file=sys.stderr, flush=True)


class ApiError(Exception):
    """A /v1 call that answered with an error status. Carries the
    plain server message — never the API key."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _require_key() -> None:
    if not API_KEY:
        raise ApiError(0, "No API key set. Set SHORTSAGE_API_KEY to your own ShortSage API key "
                          "(create one from your API access page).")


def _request(method: str, path: str, body: bytes | None = None,
             content_type: str | None = None, timeout: int = 120) -> tuple[int, bytes, dict]:
    """One /v1 call. Returns (status, raw bytes, headers)."""
    _require_key()
    url = BASE_URL + path
    headers = {"X-API-Key": API_KEY, "User-Agent": "ShortSage-MCP/1.0"}
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            detail = json.loads(raw.decode(errors="replace")).get("detail") or e.reason
        except (ValueError, AttributeError):
            detail = e.reason or f"HTTP {e.code}"
        raise ApiError(e.code, str(detail)) from e
    except urllib.error.URLError as e:
        raise ApiError(0, f"Could not reach the ShortSage backend at {BASE_URL}: {e.reason}") from e


def _json(method: str, path: str, payload: dict | None = None) -> dict:
    body = json.dumps(payload).encode() if payload is not None else None
    status, raw, _ = _request(method, path, body,
                              "application/json" if body is not None else None)
    if not raw:
        return {}
    try:
        out = json.loads(raw.decode(errors="replace"))
    except ValueError as e:
        raise ApiError(status, "The server returned a response that was not JSON.") from e
    return out if isinstance(out, dict) else {"result": out}


def _multipart_upload(path: str, file_path: str, name: str | None) -> dict:
    """POST a local file as multipart/form-data. The file part
    carries its Content-Type (the API rejects a part without one)."""
    _require_key()
    with open(file_path, "rb") as f:
        data = f.read()
    ext = os.path.splitext(file_path)[1].lower()
    ctype = VIDEO_CONTENT_TYPES.get(ext) or mimetypes.guess_type(file_path)[0] or "video/mp4"
    boundary = "----shortsage-mcp-" + uuid.uuid4().hex
    parts: list[bytes] = []
    if name:
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"name\"\r\n\r\n{name}\r\n".encode())
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{os.path.basename(file_path)}\"\r\nContent-Type: {ctype}\r\n\r\n".encode()
        + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)
    status, raw, _ = _request("POST", path, body,
                              f"multipart/form-data; boundary={boundary}", timeout=300)
    try:
        out = json.loads(raw.decode(errors="replace"))
    except ValueError as e:
        raise ApiError(status, "The server returned a response that was not JSON.") from e
    return out if isinstance(out, dict) else {"result": out}


# --- tools ---------------------------------------------------------------------

def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties,
                            "required": required}}


TOOLS: list[dict] = [
    _tool("shortsage_health",
          "Check that your API key works and the ShortSage API is enabled.",
          {}, []),
    _tool("shortsage_list_videos",
          "List your own videos, newest first.",
          {}, []),
    _tool("shortsage_upload_video",
          "Upload a video file from this machine (mp4, mov or webm). Returns a video id and a validation job. 202 means stored and queued for validation, not processed — poll the job.",
          {"file_path": {"type": "string", "description": "Local path of the video file."},
           "name": {"type": "string", "description": "Optional display name for the video."}},
          ["file_path"]),
    _tool("shortsage_get_video",
          "One video: its record, analysis state (not_started / running / done / failed) and active job.",
          {"video_id": {"type": "string"}}, ["video_id"]),
    _tool("shortsage_analyze_video",
          "Start transcription and highlight analysis for a video. Minutes are charged once here, against your weekly minutes. 202 means queued, not analysed — poll the job.",
          {"video_id": {"type": "string"},
           "language": {"type": "string", "description": "Optional language code to force (for example en). Leave out for auto-detect."},
           "transcription_quality": {"type": "string", "description": "Optional: standard or pro. Leave out for the default."}},
          ["video_id"]),
    _tool("shortsage_get_job",
          "Poll a job: status (queued / done / failed / cancelled), percent, stage and message.",
          {"video_id": {"type": "string"}, "job_id": {"type": "string"}},
          ["video_id", "job_id"]),
    _tool("shortsage_wait_for_job",
          "Wait for a job to finish, polling every 2 seconds. Returns the final job. Use this after upload, analyse or render instead of guessing. If the job is waiting for ShortSage Pro, it returns right away with the waiting state (reason, message, what to do) instead of hanging — resolve it with shortsage_pro_wait_use_lite or shortsage_pro_wait_cancel.",
          {"video_id": {"type": "string"}, "job_id": {"type": "string"},
           "timeout_sec": {"type": "number", "description": "How long to wait, seconds. Default 300, max 900."}},
          ["video_id", "job_id"]),
    _tool("shortsage_pro_wait_status",
          "Check whether a video's analysis is paused waiting for ShortSage Pro, and why. Returns the wait record (reason, plain-words message, how long it has waited). 404 when the video is not waiting.",
          {"video_id": {"type": "string"}}, ["video_id"]),
    _tool("shortsage_pro_wait_use_lite",
          "Use ShortSage Lite now for a video whose analysis is waiting for ShortSage Pro. The job runs right away; the saved analysis says the script may not be fully accurate. The free Pro taste is untouched.",
          {"video_id": {"type": "string"}}, ["video_id"]),
    _tool("shortsage_pro_wait_cancel",
          "Cancel a video whose analysis is waiting for ShortSage Pro. The held minutes are released — a cancellation never charges.",
          {"video_id": {"type": "string"}}, ["video_id"]),
    _tool("shortsage_list_clips",
          "The video's rendered clips (empty until a render finishes), with download URLs and the watermark each clip carries.",
          {"video_id": {"type": "string"}}, ["video_id"]),
    _tool("shortsage_render_video",
          "Render the video's saved clip selection into vertical MP4s. 202 means queued, not rendered — poll the job. Renders charge no additional minutes.",
          {"video_id": {"type": "string"},
           "ratio_id": {"type": "string", "description": "Optional ratio, for example 9:16."},
           "caption_code": {"type": "string", "description": "Optional caption language code, for example en."},
           "clip_titles": {"type": "array", "items": {"type": "string"},
                           "description": "Optional list of clip titles to render. Leave out to render all selected clips."}},
          ["video_id"]),
    _tool("shortsage_download_clip",
          "Download one rendered clip and save it to a local path.",
          {"clip_id": {"type": "string"},
           "save_to": {"type": "string", "description": "Local path to save the MP4 to."}},
          ["clip_id", "save_to"]),
    _tool("shortsage_wallet",
          "Your Business wallet: weekly minutes balance, used, left, and what the API used.",
          {}, []),
    _tool("shortsage_analytics",
          "Usage analytics for your account only: requests, per endpoint, success vs failure, latency, error rate, minutes per request, webhook delivery status.",
          {}, []),
    _tool("shortsage_key_info",
          "Info about the API key used for this call: prefix, scopes, usage. The full key is never returned.",
          {}, []),
    _tool("shortsage_list_webhooks",
          "List your webhooks: URL, subscribed events, delivery count.",
          {}, []),
    _tool("shortsage_create_webhook",
          "Register a webhook URL. The signing secret is returned ONCE — save it; it is never shown again. Events: video.analyzed, clip.rendered, clip.failed.",
          {"url": {"type": "string", "description": "The https URL ShortSage posts events to."},
           "events": {"type": "array", "items": {"type": "string"},
                      "description": "Optional events to subscribe to. Leave out for all three."}},
          ["url"]),
    _tool("shortsage_delete_webhook",
          "Delete one of your webhooks.",
          {"webhook_id": {"type": "string"}}, ["webhook_id"]),
    _tool("shortsage_test_webhook",
          "Send a signed test event to one of your webhooks and record the delivery.",
          {"webhook_id": {"type": "string"}}, ["webhook_id"]),
]


def _call_tool(name: str, args: dict) -> dict:
    """Run one tool. Returns the JSON result for the MCP content."""
    if name == "shortsage_health":
        return _json("GET", "/v1/health")
    if name == "shortsage_list_videos":
        return _json("GET", "/v1/videos")
    if name == "shortsage_upload_video":
        file_path = str(args.get("file_path") or "")
        if not file_path or not os.path.isfile(file_path):
            raise ApiError(0, f"No such file: {file_path}")
        return _multipart_upload("/v1/videos", file_path,
                                 str(args.get("name") or "") or None)
    if name == "shortsage_get_video":
        return _json("GET", f"/v1/videos/{args['video_id']}")
    if name == "shortsage_analyze_video":
        payload = {}
        if args.get("language"):
            payload["language"] = args["language"]
        if args.get("transcription_quality"):
            payload["transcription_quality"] = args["transcription_quality"]
        return _json("POST", f"/v1/videos/{args['video_id']}/analyze", payload)
    if name == "shortsage_get_job":
        return _json("GET", f"/v1/videos/{args['video_id']}/jobs/{args['job_id']}")
    if name == "shortsage_wait_for_job":
        timeout = float(args.get("timeout_sec") or 300)
        timeout = max(1.0, min(timeout, 900.0))
        deadline = time.time() + timeout
        last: dict = {}
        while True:
            last = _json("GET", f"/v1/videos/{args['video_id']}/jobs/{args['job_id']}")
            job = last.get("job") or {}
            if (job.get("status") or "") == "waiting_for_pro":
                # A waiting job is not a terminal job — return right
                # away with the waiting state instead of burning the
                # whole timeout. The caller resolves it with the
                # pro-wait tools (use Lite now / cancel), or waits
                # for the server to resume it when Pro is back.
                wait = None
                try:
                    wait = _json("GET", f"/v1/videos/{args['video_id']}/pro-wait")
                except ApiError:
                    wait = None
                last["waiting_for_pro"] = True
                last["pro_wait"] = wait or (job.get("pro_wait") or {})
                return last
            if (job.get("status") or "") in ("done", "failed", "cancelled"):
                return last
            if time.time() >= deadline:
                last["timed_out"] = True
                return last
            time.sleep(2)
    if name == "shortsage_pro_wait_status":
        return _json("GET", f"/v1/videos/{args['video_id']}/pro-wait")
    if name == "shortsage_pro_wait_use_lite":
        return _json("POST", f"/v1/videos/{args['video_id']}/pro-wait/use-lite", {})
    if name == "shortsage_pro_wait_cancel":
        return _json("POST", f"/v1/videos/{args['video_id']}/pro-wait/cancel", {})
    if name == "shortsage_list_clips":
        return _json("GET", f"/v1/videos/{args['video_id']}/clips")
    if name == "shortsage_render_video":
        payload = {}
        if args.get("ratio_id"):
            payload["ratio_id"] = args["ratio_id"]
        if args.get("caption_code"):
            payload["caption_code"] = args["caption_code"]
        if args.get("clip_titles"):
            payload["clip_titles"] = args["clip_titles"]
        return _json("POST", f"/v1/videos/{args['video_id']}/render", payload)
    if name == "shortsage_download_clip":
        clip_id = str(args["clip_id"])
        save_to = str(args["save_to"])
        status, raw, _ = _request("GET", f"/v1/clips/{clip_id}/download", timeout=300)
        if len(raw) < 100:
            raise ApiError(status, "The download came back empty.")
        with open(save_to, "wb") as f:
            f.write(raw)
        return {"clip_id": clip_id, "saved_to": save_to, "bytes": len(raw)}
    if name == "shortsage_wallet":
        return _json("GET", "/v1/wallet")
    if name == "shortsage_analytics":
        return _json("GET", "/v1/analytics")
    if name == "shortsage_key_info":
        return _json("GET", "/v1/keys/me")
    if name == "shortsage_list_webhooks":
        return _json("GET", "/v1/webhooks")
    if name == "shortsage_create_webhook":
        payload: dict = {"url": args["url"]}
        if args.get("events"):
            payload["events"] = args["events"]
        return _json("POST", "/v1/webhooks", payload)
    if name == "shortsage_delete_webhook":
        return _json("DELETE", f"/v1/webhooks/{args['webhook_id']}")
    if name == "shortsage_test_webhook":
        return _json("POST", f"/v1/webhooks/{args['webhook_id']}/test")
    raise ValueError(f"Unknown tool: {name}")


# --- JSON-RPC plumbing ---------------------------------------------------------

def _send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def _result(msg_id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _handle(msg: dict) -> dict | None:
    """One JSON-RPC message. Returns the reply, or None for a
    notification (no reply)."""
    method = msg.get("method") or ""
    msg_id = msg.get("id")
    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        return _result(msg_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        params = msg.get("params") or {}
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _error(msg_id, -32602, "Tool arguments must be an object.")
        if name not in {t["name"] for t in TOOLS}:
            return _error(msg_id, -32602, f"Unknown tool: {name}")
        try:
            out = _call_tool(name, args)
        except ApiError as e:
            text = f"ShortSage API error ({e.status}): {e.message}" if e.status else e.message
            return _result(msg_id, {"content": [{"type": "text", "text": text}], "isError": True})
        except (KeyError, TypeError, ValueError) as e:
            return _result(msg_id, {"content": [{"type": "text", "text": f"Bad arguments: {e}"}], "isError": True})
        except OSError as e:
            return _result(msg_id, {"content": [{"type": "text", "text": f"File error: {e}"}], "isError": True})
        return _result(msg_id, {"content": [{"type": "text",
                                             "text": json.dumps(out, indent=2)}]})
    return _error(msg_id, -32601, f"Method not supported: {method}")


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] in ("--help", "-h"):
        print(__doc__.strip())
        print("\nTools: " + ", ".join(t["name"] for t in TOOLS))
        return 0
    if not API_KEY:
        _log("SHORTSAGE_API_KEY is not set — tools will answer with an error until it is set.")
    _log(f"ShortSage MCP server {SERVER_VERSION} starting (backend {BASE_URL}).")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            _send(_error(None, -32700, "Could not read that message as JSON."))
            continue
        if not isinstance(msg, dict) or "method" not in msg:
            _send(_error(msg.get("id") if isinstance(msg, dict) else None, -32600,
                         "That message is not a valid request."))
            continue
        try:
            reply = _handle(msg)
        except Exception as e:  # noqa: BLE001 - a bad handler must never kill the server
            _log(f"handler failed: {e!r}")
            reply = _error(msg.get("id"), -32603, "The server hit an unexpected error.")
        if reply is not None:
            _send(reply)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
