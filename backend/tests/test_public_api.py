"""Public API (v1) tests for ShortSage (2026-11-25) — STEP 4.

Starts a fresh uvicorn on port 8104 with EVERY data dir pointed at
a temp dir (SHORTSAGE_DATA_DIR + all SHORTSAGE_*_DATA_DIR overrides,
SHORTSAGE_UPLOADS_DIR, SHORTSAGE_PUBLIC_API_DATA_DIR), Supabase
blanked (X-User-Email is the local-dev identity), fakeredis for the
rate limiter, and the tiny Whisper model (already cached locally).
The router is mounted onto the REAL main app exactly the way the
coordinator's registration snippet does it:
``app.include_router(api_v1.router)``.

Covers, end to end against the real server:
 1. disabled by default (v1 404, coming-soon status)
 2. admin enable (audited) + configurable pricing (nothing shown
    until set)
 3. non-Business user: 404 on key creation, wallet, analytics
 4. self-serve key creation (Business only): key shown ONCE, prefix
    only afterwards, no hash anywhere
 5. full flow: upload -> validate -> analyze (minutes charged once,
    idempotent replay) -> render -> download
 6. wallet moves on a real API call; analytics shows the call
 7. watermark present on a real API-rendered clip (record says
    shortsage AND pixels differ from a no-watermark control render)
 8. webhooks: register (secret once, Fernet at rest), signed test
    delivery verified with HMAC, delivery in analytics
 9. admin key control: disable (403) / enable / rotate (old key 401)
10. rate limit: 120/min/key -> 429
11. leak checks: no full key, no secret, no hash, no other
    customer's email in any non-creation response
12. doc examples: curl.sh (full flow), python.py + node.mjs (reuse
    mode) — every sample run against this same server
13. disable again: v1 404, coming-soon status

Run:  backend/.venv/bin/python backend/tests/test_public_api.py
Exits 0 only when every check passes. Runtime is dominated by one
real transcription + two real renders of a 15 s clip.
"""
import hashlib
import hmac
import json
import os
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
BASE = "http://127.0.0.1:8104"
BIZ = "biz-api@test.com"
FREE = "free-api@test.com"
VIDEO = str(REPO / "backend" / "tests" / "media" / "test_en.mp4")
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "TestAdmin!123"

ADMIN: dict[str, str] = {}
ALL_RESPONSES: list[str] = []  # every non-creation response body, for leak checks


def _admin_credential_json() -> str:
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


CHECKS = 0
FAILURES: list[str] = []
TIMINGS: dict[str, float] = {}


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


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


def poll_job(video_id: str, job_id: str, key: str, what: str, timeout: int = 600) -> dict | None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        status, _, job, _ = jreq("GET", f"/v1/videos/{video_id}/jobs/{job_id}",
                                 headers=key_headers(key))
        if status != 200:
            return None
        st = (job.get("job") or {}).get("status")
        if st == "done":
            TIMINGS[what] = round(time.time() - t0, 1)
            return job["job"]
        if st in ("failed", "cancelled"):
            return job["job"]
        time.sleep(2)
    return None


def poll_video_ready(video_id: str, key: str, timeout: int = 180) -> str | None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        status, _, v, _ = jreq("GET", f"/v1/videos/{video_id}", headers=key_headers(key))
        if status == 200:
            if v.get("status") == "ready":
                TIMINGS["upload_validation"] = round(time.time() - t0, 1)
                return "ready"
            if v.get("status") == "failed":
                return "failed"
        time.sleep(2)
    return None


def extract_frame(mp4_path: str, at_sec: float, out_png: str) -> bool:
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(at_sec), "-i", mp4_path,
                        "-frames:v", "1", out_png], capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and os.path.exists(out_png)


def frame_diff(png_a: str, png_b: str) -> dict:
    """Mean absolute pixel difference, full frame + each corner
    quadrant (watermark moves corners every 2 s)."""
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(png_a).convert("RGB"), dtype=float)
    b = np.asarray(Image.open(png_b).convert("RGB"), dtype=float)
    if a.shape != b.shape:
        h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
        a, b = a[:h, :w], b[:h, :w]
    d = np.abs(a - b)
    h, w = d.shape[0], d.shape[1]
    return {
        "full": round(float(d.mean()), 3),
        "top_left": round(float(d[:h // 2, :w // 2].mean()), 3),
        "top_right": round(float(d[:h // 2, w // 2:].mean()), 3),
        "bottom_left": round(float(d[h // 2:, :w // 2].mean()), 3),
        "bottom_right": round(float(d[h // 2:, w // 2:].mean()), 3),
    }


# --- webhook receiver (proves signed delivery) --------------------------------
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


def run_doc_example(cmd: list[str], env_extra: dict, name: str) -> tuple[bool, str]:
    env = dict(os.environ, **env_extra)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=900,
                           cwd=str(REPO), env=env)
        ok = r.returncode == 0
        tail = (r.stdout + r.stderr)[-800:]
        check(f"doc example {name} exits 0", ok, tail if not ok else "")
        return ok, tail
    except subprocess.TimeoutExpired:
        check(f"doc example {name} exits 0", False, "timed out after 900s")
        return False, ""


def main() -> int:
    tmpdir = tempfile.mkdtemp(prefix="public_api_")
    env = dict(os.environ, ADMIN_TOKEN="test-admin-token-public-api",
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
        "uvicorn.run(app, host='127.0.0.1', port=8104, log_level='warning')\n"
    )
    proc = subprocess.Popen(
        [str(ROOT / ".venv" / "bin" / "python"), "-c", launcher],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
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

        # Business plan for the API customer (self-serve purchase in
        # production goes through the payment flow; the test assigns
        # the plan through the existing admin endpoint).
        status, _, _, _ = jreq("POST", f"/api/admin/users/{urllib.parse.quote(BIZ)}/plan",
                               {"plan_slug": "enterprise", "billing": "monthly"}, ADMIN)
        check("admin sets Business plan for API customer", status == 200, f"got {status}")

        print("1. Disabled by default")
        status, _, body, text = jreq("GET", "/api/public-api/status")
        record(text)
        check("GET /api/public-api/status -> 200", status == 200, f"got {status}")
        check("public API disabled by default", body.get("enabled") is False, str(body))
        check("status carries coming-soon message", body.get("coming_soon_message") == "Developer tools coming soon", str(body))
        status, _, _, text = jreq("GET", "/v1/health", headers=key_headers("sk_live_deadbeef"))
        record(text)
        check("GET /v1/health while disabled -> 404", status == 404, f"got {status}")
        status, _, _, text = jreq("GET", "/v1/videos", headers=key_headers("sk_live_deadbeef"))
        record(text)
        check("GET /v1/videos while disabled -> 404", status == 404, f"got {status}")
        status, _, _, text = jreq("POST", "/api/me/api-keys", {"name": "x"}, {"X-User-Email": BIZ})
        record(text)
        check("POST /api/me/api-keys while disabled -> 404", status == 404, f"got {status}")
        status, _, pricing, text = jreq("GET", "/api/public-api/pricing")
        record(text)
        check("pricing unconfigured before admin sets it", pricing.get("configured") is False, str(pricing))

        print("2. Admin enables + sets pricing (audited)")
        status, _, settings, text = jreq("PATCH", "/api/admin/public-api/settings",
                                         {"enabled": True,
                                          "pricing": {"price_per_minute_inr_paise": 50,
                                                      "price_per_minute_usd_cents": 1,
                                                      "currency_note": "test price, not a real price"}},
                                         ADMIN)
        record(text)
        check("PATCH admin settings enable -> 200", status == 200, f"got {status}: {text[:200]}")
        check("settings report enabled=true", settings.get("enabled") is True, str(settings))
        check("pricing now configured", (settings.get("pricing") or {}).get("configured") is True, str(settings))
        check("pricing value is the admin-set one (never hardcoded)",
              (settings.get("pricing") or {}).get("price_per_minute_inr_paise") == 50, str(settings))
        status, _, _, text = jreq("GET", "/api/public-api/status")
        check("status enabled after admin flip", status == 200 and json.loads(text).get("enabled") is True, text[:120])

        print("3. Non-Business user sees nothing (404, logged)")
        for path, method in (("/api/me/api-keys", "POST"), ("/api/me/api-wallet", "GET"),
                             ("/api/me/api-analytics", "GET")):
            status, _, _, text = jreq(method, path, {"name": "x"} if method == "POST" else None,
                                      {"X-User-Email": FREE})
            record(text)
            check(f"non-Business {method} {path} -> 404", status == 404, f"got {status}")
        status, _, audit, text = jreq("GET", "/api/admin/public-api/audit", headers=ADMIN)
        check("denied attempts are audit-logged",
              any(a.get("event") == "api_access_denied" for a in (audit.get("audit") or [])), text[:200])

        print("4. Self-serve key creation (Business only)")
        status, _, created, text = jreq("POST", "/api/me/api-keys", {"name": "test key"}, {"X-User-Email": BIZ})
        check("POST /api/me/api-keys -> 201", status == 201, f"got {status}: {text[:200]}")
        api_key = created.get("api_key") or ""
        key_id = created.get("id") or ""
        key_hash = hashlib.sha256(api_key.encode()).hexdigest() if api_key else ""
        check("full key returned at creation", api_key.startswith("sk_live_") and len(api_key) > 20, created.get("prefix", ""))
        check("creation response carries prefix", bool(created.get("prefix")), str(created))
        status, _, listed, text = jreq("GET", "/api/me/api-keys", headers={"X-User-Email": BIZ})
        record(text)
        check("GET /api/me/api-keys -> 200", status == 200, f"got {status}")
        check("list shows prefix only, never the full key",
              bool(listed.get("keys")) and api_key not in text and key_hash not in text, text[:200])
        status, _, _, text = jreq("GET", "/v1/health", headers=key_headers("sk_live_000000000000000000000000"))
        record(text)
        check("unknown key -> 401", status == 401, f"got {status}")
        status, _, _, text = jreq("GET", "/v1/health")
        record(text)
        check("missing key -> 401", status == 401, f"got {status}")
        status, _, health, text = jreq("GET", "/v1/health", headers=key_headers(api_key))
        record(text)
        check("GET /v1/health with key -> 200", status == 200, f"got {status}: {text[:200]}")
        check("health reports key prefix, not the key",
              health.get("key_prefix") == created.get("prefix") and api_key not in text, text[:200])

        print("5. Full flow: upload -> analyze -> render -> download")
        status, _, wallet_before, text = jreq("GET", "/v1/wallet", headers=key_headers(api_key))
        record(text)
        check("GET /v1/wallet -> 200", status == 200, f"got {status}: {text[:200]}")
        check("wallet starts with 0 API minutes used",
              (wallet_before.get("api_minutes_used_this_week") or 0) == 0, str(wallet_before))
        # multipart upload (stdlib)
        boundary = "----test-" + os.urandom(8).hex()
        with open(VIDEO, "rb") as f:
            video_bytes = f.read()
        body_bytes = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"name\"\r\n\r\napi e2e\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"test_en.mp4\"\r\n"
            f"Content-Type: video/mp4\r\n\r\n".encode() + video_bytes +
            f"\r\n--{boundary}--\r\n".encode())
        t0 = time.time()
        status, _, up, text = jreq("POST", "/v1/videos", headers={
            **key_headers(api_key), "Content-Type": f"multipart/form-data; boundary={boundary}"},
            raw_body=body_bytes, content_type=f"multipart/form-data; boundary={boundary}")
        record(text)
        check("POST /v1/videos -> 202", status == 202, f"got {status}: {text[:300]}")
        video_id = up.get("video_id") or ""
        check("upload returns a video id", bool(video_id), str(up))
        TIMINGS["upload_request"] = round(time.time() - t0, 1)
        ready = poll_video_ready(video_id, api_key)
        check("upload validation reaches ready", ready == "ready", f"got {ready}")
        status, _, before, text = jreq("GET", f"/v1/videos/{video_id}/clips", headers=key_headers(api_key))
        record(text)
        check("clips empty before render", status == 200 and (before.get("clips") or []) == [], text[:200])

        # Standard quality on purpose (same as test_phase3_publish_scheduler):
        # a Business API key defaults to Pro, and on this keyless test
        # server a Pro job pauses as waiting_for_pro (non-terminal), so
        # poll_job would poll the full 600s and return None. This suite
        # tests the /v1 surface, not transcription quality.
        status, _, an, text = jreq("POST", f"/v1/videos/{video_id}/analyze", {"language": "en", "transcription_quality": "standard"},
                                   {**key_headers(api_key), "Idempotency-Key": "test-analyze-1"})
        record(text)
        check("POST analyze -> 202", status == 202, f"got {status}: {text[:300]}")
        check("analyze charges the video minutes once (15.04s = 0.25 min)",
              abs(float(an.get("minutes_charged") or -1) - 0.25) < 0.01, str(an))
        job_id = (an.get("job") or {}).get("id") or ""
        # Idempotency replay: same key, same (identical) body, same job.
        status2, hdrs2, an2, text2 = jreq("POST", f"/v1/videos/{video_id}/analyze", {"language": "en", "transcription_quality": "standard"},
                                          {**key_headers(api_key), "Idempotency-Key": "test-analyze-1"})
        check("idempotent analyze replay -> 202 + replay header",
              status2 == 202 and hdrs2.get("x-idempotency-replayed") == "true"
              and (an2.get("job") or {}).get("id") == job_id, f"got {status2} {hdrs2.get('x-idempotency-replayed')}")
        job = poll_job(video_id, job_id, api_key, "analyze")
        check("analyze job reaches done", job is not None and job.get("status") == "done",
              str(job)[:300] if job else "timed out")
        status, _, vinfo, text = jreq("GET", f"/v1/videos/{video_id}", headers=key_headers(api_key))
        record(text)
        check("video analysis_state done", (vinfo.get("analysis_state")) == "done", str(vinfo.get("analysis_state")))
        selected = ((vinfo.get("analysis") or {}).get("clips_selected") or 0)
        if selected == 0:
            # No AI provider key in this test env: pick the first
            # transcript segment as the clip, through the app's own
            # (server-validated) highlights endpoint.
            _, _, analysis, _ = jreq("GET", f"/api/projects/{video_id}/analysis", headers={"X-User-Email": BIZ})
            segs = (analysis or {}).get("segments") or []
            first = segs[0] if segs else {"start": 0.0, "end": 10.0}
            status, _, saved, text = jreq("PATCH", f"/api/projects/{video_id}/highlights",
                                          {"selected": [{"title": "API test clip",
                                                        "start": float(first.get("start") or 0),
                                                        "end": min(float(first.get("end") or 10),
                                                                   float(first.get("start") or 0) + 10)}]},
                                          {"X-User-Email": BIZ})
            check("fallback clip selection saved via app endpoint", status == 200, f"got {status}: {text[:200]}")
        status, _, wallet_after, text = jreq("GET", "/v1/wallet", headers=key_headers(api_key))
        record(text)
        check("real API call moved the wallet balance (0.25 API minutes)",
              abs(float(wallet_after.get("api_minutes_used_this_week") or -1) - 0.25) < 0.01,
              str(wallet_after))
        status, _, analytics, text = jreq("GET", "/v1/analytics", headers=key_headers(api_key))
        record(text)
        check("analytics counts the API calls",
              (analytics.get("total_requests") or 0) >= 8, str(analytics.get("total_requests")))
        check("analytics has per-endpoint breakdown incl. analyze",
              any("analyze" in k for k in (analytics.get("requests_by_endpoint") or {})), str(analytics.get("requests_by_endpoint")))
        check("analytics reports minutes per request",
              float(analytics.get("minutes_per_request") or 0) > 0, str(analytics))
        check("analytics reports latency", float(analytics.get("avg_latency_ms") or 0) > 0, str(analytics))

        status, _, rn, text = jreq("POST", f"/v1/videos/{video_id}/render", {},
                                   {**key_headers(api_key), "Idempotency-Key": "test-render-1"})
        record(text)
        check("POST render -> 202", status == 202, f"got {status}: {text[:300]}")
        check("render charges no additional minutes",
              rn.get("minutes_charged") is not None and float(rn.get("minutes_charged")) == 0.0, str(rn))
        check("render reports watermark mode shortsage (ON by default)",
              rn.get("watermark_mode") == "shortsage", str(rn))
        render_job = (rn.get("job") or {}).get("id") or ""
        job = poll_job(video_id, render_job, api_key, "render", timeout=300)
        check("render job reaches done", job is not None and job.get("status") == "done",
              str(job)[:300] if job else "timed out")
        status, _, clips, text = jreq("GET", f"/v1/videos/{video_id}/clips", headers=key_headers(api_key))
        record(text)
        check("clips listed after render", status == 200 and len(clips.get("clips") or []) >= 1, text[:300])
        clip = (clips.get("clips") or [{}])[0]
        clip_id = clip.get("clip_id") or clip.get("id") or ""
        check("API clip record says watermark_on=true",
              clip.get("watermark_on") is True, str(clip))
        check("API clip record says watermark_kind=shortsage",
              clip.get("watermark_kind") == "shortsage", str(clip))
        status, hdrs, raw = req("GET", f"/v1/clips/{clip_id}/download", headers=key_headers(api_key))
        api_clip_path = os.path.join(tmpdir, "api_clip.mp4")
        with open(api_clip_path, "wb") as f:
            f.write(raw)
        check("download clip -> 200 + real MP4 bytes",
              status == 200 and len(raw) > 10000 and hdrs.get("content-type", "").startswith("video/"),
              f"got {status}, {len(raw)} bytes")

        print("6. Watermark pixels: API clip vs no-watermark control render")
        # Control: the same project rendered through the APP endpoint
        # on the Business plan — the app rule gives Business no
        # watermark. The two clips must differ in the watermark
        # corners; the API clip must carry the mark.
        status, _, rn2, text = jreq("POST", f"/api/projects/{video_id}/render", {},
                                    {"X-User-Email": BIZ})
        check("control render via app endpoint -> 202", status == 202, f"got {status}: {text[:200]}")
        ctrl_job = (rn2.get("job") or {}).get("id") or ""
        # poll via the app job endpoint (the job belongs to the app flow)
        t0 = time.time()
        ctrl_done = False
        while time.time() - t0 < 300:
            _, _, pj, _ = jreq("GET", f"/api/jobs/{ctrl_job}/progress", headers={"X-User-Email": BIZ})
            if (pj or {}).get("status") == "done":
                ctrl_done = True
                TIMINGS["control_render"] = round(time.time() - t0, 1)
                break
            if (pj or {}).get("status") in ("failed", "cancelled"):
                break
            time.sleep(2)
        check("control render reaches done", ctrl_done, f"job={ctrl_job}")
        status, _, clips2, text = jreq("GET", f"/v1/videos/{video_id}/clips", headers=key_headers(api_key))
        record(text)
        control = next((c for c in (clips2.get("clips") or []) if c.get("clip_id") != clip_id), None)
        check("control clip exists and has no watermark",
              control is not None and control.get("watermark_on") is False
              and control.get("watermark_kind") == "none", str(control))
        ctrl_clip_path = os.path.join(tmpdir, "control_clip.mp4")
        status, _, raw = req("GET", f"/v1/clips/{control['clip_id']}/download", headers=key_headers(api_key))
        with open(ctrl_clip_path, "wb") as f:
            f.write(raw)
        frame_a = os.path.join(tmpdir, "api_frame.png")
        frame_b = os.path.join(tmpdir, "ctrl_frame.png")
        ok_a = extract_frame(api_clip_path, 1.0, frame_a)
        ok_b = extract_frame(ctrl_clip_path, 1.0, frame_b)
        check("frames extracted from both clips", ok_a and ok_b, "")
        if ok_a and ok_b:
            diff = frame_diff(frame_a, frame_b)
            print(f"    frame diff at t=1.0s: {diff}")
            check("API clip pixels differ from no-watermark control (watermark burned in)",
                  diff["full"] > 0.1 and max(diff["bottom_right"], diff["bottom_left"],
                                            diff["top_right"], diff["top_left"]) > 0.5,
                  str(diff))

        print("7. Webhooks: register, signed delivery, analytics")
        receiver = ThreadingHTTPServer(("127.0.0.1", 0), _Receiver)
        threading.Thread(target=receiver.serve_forever, daemon=True).start()
        hook_url = f"http://127.0.0.1:{receiver.server_address[1]}/hook"
        status, _, hook, text = jreq("POST", "/v1/webhooks",
                                     {"url": hook_url, "events": ["webhook.test", "clip.rendered"]},
                                     headers=key_headers(api_key))
        webhook_secret = hook.get("secret") or ""
        webhook_id = hook.get("id") or ""
        check("POST /v1/webhooks -> 201 with secret shown once",
              status == 201 and webhook_secret.startswith("whsec_"), f"got {status}: {text[:200]}")
        status, _, hooks, text = jreq("GET", "/v1/webhooks", headers=key_headers(api_key))
        record(text)
        check("webhook list never returns the secret",
              status == 200 and webhook_secret not in text, text[:300])
        status, _, _, text = jreq("POST", f"/v1/webhooks/{webhook_id}/test", headers=key_headers(api_key))
        record(text)
        check("POST webhook test -> 200", status == 200, f"got {status}: {text[:200]}")
        delivered = None
        for _ in range(50):
            if RECEIVED:
                delivered = RECEIVED[-1]
                break
            time.sleep(0.2)
        check("webhook receiver got the test delivery", delivered is not None, "")
        if delivered is not None:
            # urllib capitalises header names on the wire
            # ("X-shortsage-signature"), so match case-insensitively.
            lower_headers = {k.lower(): v for k, v in delivered["headers"].items()}
            sig = lower_headers.get("x-shortsage-signature") or ""
            expected = "sha256=" + hmac.new(webhook_secret.encode(), delivered["body"],
                                            hashlib.sha256).hexdigest()
            check("delivery signature is a valid HMAC-SHA256 of the body",
                  hmac.compare_digest(sig, expected), sig[:40])
            check("delivery event is webhook.test",
                  lower_headers.get("x-shortsage-event") == "webhook.test",
                  str(lower_headers.get("x-shortsage-event")))
        status, _, analytics, text = jreq("GET", "/v1/analytics", headers=key_headers(api_key))
        record(text)
        wd = (analytics.get("webhook_deliveries") or {})
        check("analytics shows the webhook delivery",
              (wd.get("total") or 0) >= 1 and (wd.get("delivered") or 0) >= 1, str(wd))

        print("8. Admin key control + customer rotate")
        status, _, all_keys, text = jreq("GET", "/api/admin/public-api/keys", headers=ADMIN)
        check("admin lists keys (prefix only)",
              status == 200 and api_key not in text and key_hash not in text, text[:200])
        status, _, _, text = jreq("PATCH", f"/api/admin/public-api/keys/{key_id}",
                                  {"status": "disabled", "reason": "test"}, ADMIN)
        check("admin disables key -> 200", status == 200, f"got {status}: {text[:200]}")
        status, _, _, text = jreq("GET", "/v1/health", headers=key_headers(api_key))
        record(text)
        check("disabled key -> 403", status == 403, f"got {status}")
        status, _, _, text = jreq("PATCH", f"/api/admin/public-api/keys/{key_id}",
                                  {"status": "active", "reason": "test"}, ADMIN)
        check("admin re-enables key -> 200", status == 200, f"got {status}")
        status, _, _, text = jreq("GET", "/v1/health", headers=key_headers(api_key))
        check("re-enabled key works again", status == 200, f"got {status}")
        status, _, rotated, text = jreq("POST", f"/api/me/api-keys/{key_id}/rotate",
                                        headers={"X-User-Email": BIZ})
        new_key = rotated.get("api_key") or ""
        check("customer rotate -> 201 with new key shown once",
              status == 201 and new_key.startswith("sk_live_") and new_key != api_key,
              f"got {status}: {text[:200]}")
        status, _, _, text = jreq("GET", "/v1/health", headers=key_headers(api_key))
        record(text)
        check("old key after rotate -> 401", status == 401, f"got {status}")
        status, _, _, text = jreq("GET", "/v1/health", headers=key_headers(new_key))
        check("new key after rotate -> 200", status == 200, f"got {status}")
        api_key = new_key  # the live key from here on

        print("9. Rate limit (120/min/key)")
        status, _, rate_key, text = jreq("POST", "/api/me/api-keys", {"name": "rate test"},
                                         {"X-User-Email": BIZ})
        rate_api_key = rate_key.get("api_key") or ""
        got_429 = 0
        for _ in range(130):
            s, _, _, _ = jreq("GET", "/v1/health", headers=key_headers(rate_api_key))
            if s == 429:
                got_429 += 1
        check("130 rapid calls trip the 120/min limit (at least one 429)",
              got_429 >= 1, f"429s seen: {got_429}")
        status, _, _, text = jreq("DELETE", f"/api/me/api-keys/{rate_key.get('id')}",
                                  headers={"X-User-Email": BIZ})
        check("rate-test key revoked", status == 200, f"got {status}")

        print("10. Leak checks over every non-creation response")
        joined = "\n".join(ALL_RESPONSES)
        check("full API key appears in no non-creation response", api_key not in joined, "")
        check("webhook secret appears in no non-creation response", webhook_secret not in joined, "")
        check("key hash appears in no response at all",
              key_hash not in joined and key_hash not in json.dumps(created), "")
        check("other customer's email appears in no Business response",
              FREE not in joined, "")

        print("11. Doc examples run against this server")
        env_extra = {"SHORTSAGE_API_KEY": api_key,
                     "SHORTSAGE_API_BASE_URL": BASE,
                     "SHORTSAGE_API_VIDEO_ID": video_id}
        # The doc example analyzes with the API default (Pro). On this
        # keyless test server a Pro job pauses as waiting_for_pro, so
        # run a temp copy with Standard requested explicitly — the docs
        # file itself is untouched; the flow is what is under test.
        curl_src = REPO / "docs/public-api/examples/curl.sh"
        curl_tmp = Path(tmpdir) / "curl.sh"
        curl_tmp.write_text(curl_src.read_text().replace(
            '\'{"language":"en"}\'',
            '\'{"language":"en","transcription_quality":"standard"}\''))
        run_doc_example(["bash", str(curl_tmp), VIDEO],
                        {"SHORTSAGE_API_KEY": api_key, "SHORTSAGE_API_BASE_URL": BASE}, "curl.sh (full flow)")
        run_doc_example([sys.executable, "docs/public-api/examples/python.py", "--video-id", video_id],
                        env_extra, "python.py (reuse mode)")
        run_doc_example(["node", "docs/public-api/examples/node.mjs"],
                        env_extra, "node.mjs (reuse mode)")

        print("12. Disable again: v1 404, coming-soon status")
        status, _, settings, text = jreq("PATCH", "/api/admin/public-api/settings",
                                         {"enabled": False}, ADMIN)
        check("admin disables API -> 200", status == 200, f"got {status}")
        status, _, _, text = jreq("GET", "/v1/health", headers=key_headers(api_key))
        record(text)
        check("GET /v1/health after disable -> 404", status == 404, f"got {status}")
        status, _, body, text = jreq("GET", "/api/public-api/status")
        check("status reports disabled + coming soon again",
              body.get("enabled") is False and body.get("coming_soon_message") == "Developer tools coming soon",
              str(body))

        receiver.shutdown()
        print(f"\nCHECKS: {CHECKS}  FAILURES: {len(FAILURES)}")
        print(f"TIMINGS (seconds): {TIMINGS}")
        if FAILURES:
            print("FAILURES:")
            for f in FAILURES:
                print(f"  - {f}")
            return 1
        print("ALL PUBLIC API CHECKS PASSED")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
