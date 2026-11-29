"""ShortSage AI fallback tests — Gemini rate limit -> free OpenRouter -> local rule picker.

Proves highlights never hard-fail: when the primary AI is busy, the
chain switches providers (never retries the same one), and the local
on-device rule picker is the last resort, marked honestly as a
fallback. No test here calls a real paid API with a real key.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PORT = 8142
BASE = f"http://127.0.0.1:{PORT}"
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

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"FAIL {name} — {detail}")


def req(method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", "test@shortsage.dev")
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def req_file(path, fields, filename, filepath, headers=None):
    import mimetypes
    import uuid

    boundary = uuid.uuid4().hex
    with open(filepath, "rb") as f:
        content = f.read()
    ctype = mimetypes.guess_type(filepath)[0] or "video/mp4"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{filename}\"\r\nContent-Type: {ctype}\r\n\r\n"
    ).encode() + content
    for k, v in fields.items():
        body += f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}".encode()
    body += f"\r\n--{boundary}--\r\n".encode()
    r = urllib.request.Request(BASE + path, data=body, method="POST")
    r.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", "test@shortsage.dev")
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def wait_job(job_id, want="done", timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/jobs/{job_id}/progress")
        job = body.get("job") or body
        if job.get("status") == want:
            return job
        if job.get("status") == "failed":
            return job
        time.sleep(2)
    return {}


def wait_project_ready(pid, timeout=180, user="test@shortsage.dev"):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/projects/{pid}",
                         headers={"X-User-Email": user})
        if body.get("status") == "ready":
            return True
        time.sleep(2)
    return False


def start_server():
    admin_tmpdir = tempfile.mkdtemp(prefix="aifb_admin_")
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        code, _ = req("GET", "/api/health")
        if code == 200:
            return proc
        time.sleep(1)
    raise RuntimeError("test server did not start")


FAKE_SEGMENTS = [
    {"start": 0.0, "end": 12.0, "text": "Welcome back everyone, today I will show you how to turn a long video into short viral clips easily."},
    {"start": 12.0, "end": 25.0, "text": "The secret is simple, never start with a boring introduction, always open with the most shocking moment first."},
    {"start": 25.0, "end": 40.0, "text": "Why does this work? Because the first three seconds decide everything, and most creators waste them completely."},
    {"start": 40.0, "end": 55.0, "text": "Here is the best trick I learned, cut everything that does not earn its place, and keep only the strongest lines!"},
    {"start": 55.0, "end": 70.0, "text": "Let me show you the final result, and remember to subscribe for more videos like this one."},
    {"start": 70.0, "end": 85.0, "text": "That is all for today, thank you for watching, see you in the next video."},
]


def main():
    global passed, failed
    print("== unit: local rule picker ==")
    from app import ai_providers as ai_mod

    picks = ai_mod.local_highlights(FAKE_SEGMENTS, 85.0, 3)
    check("local-picks-nonempty", len(picks) > 0, json.dumps(picks)[:200])
    check("local-picks-capped", len(picks) <= 3, str(len(picks)))
    check("local-picks-valid-ranges",
          all(0 <= p["start"] < p["end"] <= 85.0 for p in picks), json.dumps(picks)[:200])
    check("local-picks-score-capped",
          all(0 <= (p.get("score") or 0) <= 75 for p in picks), json.dumps(picks)[:200])
    check("local-picks-honest-reason",
          all("on-device rule" in (p.get("score_reason") or "") for p in picks), json.dumps(picks)[:200])
    check("local-picks-empty", ai_mod.local_highlights([], 85.0, 3) == [])
    check("local-picks-short-only",
          ai_mod.local_highlights([{"start": 0.0, "end": 5.0, "text": "hi there"}], 85.0, 3) == [])

    print("== unit: fallback chain (mocked providers) ==")
    fake_ai = [{"start": 1.0, "end": 11.0, "title": "AI pick", "reason": "r", "score": 88, "score_reason": "r"}]
    with patch.object(ai_mod.GeminiProvider, "suggest_highlights", return_value=fake_ai), \
         patch.object(ai_mod.GeminiProvider, "configured", return_value=True):
        h, src, err = ai_mod.suggest_highlights_with_fallback(FAKE_SEGMENTS, 85.0, 3)
        check("chain-ai-first", src == "ai" and len(h) == 1, f"{src} {h}")

    with patch.object(ai_mod.GeminiProvider, "suggest_highlights", side_effect=ValueError("rate-limiting")), \
         patch.object(ai_mod.GeminiProvider, "configured", return_value=True), \
         patch.object(ai_mod.OpenRouterProvider, "configured", return_value=True), \
         patch.object(ai_mod.OpenRouterProvider, "suggest_highlights", return_value=fake_ai):
        h, src, err = ai_mod.suggest_highlights_with_fallback(FAKE_SEGMENTS, 85.0, 3)
        check("chain-openrouter-on-ai-failure", src == "openrouter" and len(h) == 1, f"{src} {h}")

    with patch.object(ai_mod.GeminiProvider, "suggest_highlights", side_effect=ValueError("rate-limiting")), \
         patch.object(ai_mod.GeminiProvider, "configured", return_value=True), \
         patch.object(ai_mod.OpenRouterProvider, "configured", return_value=False):
        h, src, err = ai_mod.suggest_highlights_with_fallback(FAKE_SEGMENTS, 85.0, 3)
        check("chain-local-on-all-ai-failure",
              src == "local" and len(h) > 0 and err is not None and "on-device rule" in err,
              f"{src} {err}")

    h, src, err = ai_mod.suggest_highlights_with_fallback([], 85.0, 3)
    check("chain-no-transcript", (h, src) == ([], "none"), f"{src} {h}")

    print("== unit: OpenRouter provider (mocked HTTP, no live key) ==")
    class _FakeResp:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": json.dumps(fake_ai)}}]}

    class _FakeClient:
        def __init__(self):
            self.calls = []

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, json=None):
            self.calls.append((url, headers, json))
            return _FakeResp()

    fake_client = _FakeClient()
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-or-v1_test_fake_key_123"}), \
         patch.object(ai_mod, "_httpx_client", return_value=fake_client):
        h = ai_mod.OpenRouterProvider().suggest_highlights(FAKE_SEGMENTS, 85.0, 3)
        check("openrouter-returns-highlights", len(h) == 1 and h[0]["title"] == "AI pick", json.dumps(h)[:200])
        url, headers, payload = fake_client.calls[0]
        check("openrouter-endpoint", url == ai_mod.OPENROUTER_API_URL, url)
        check("openrouter-model", payload.get("model") == ai_mod.OPENROUTER_MODEL, str(payload.get("model")))
        check("openrouter-headers",
              headers.get("Authorization") == "Bearer sk-or-v1_test_fake_key_123"
              and headers.get("HTTP-Referer") == "https://shortsage.example.com"
              and headers.get("X-Title") == "ShortSage",
              json.dumps(headers)[:200])
        check("openrouter-configured", ai_mod.OpenRouterProvider().configured() is True)
        check("openrouter-internal-name", ai_mod.OpenRouterProvider().internal_name == "openrouter")

    class _Fake429:
        status_code = 429

        def json(self):
            return {}

    class _Fake429Client(_FakeClient):
        def post(self, url, headers=None, json=None):
            return _Fake429()

    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-or-v1_test_fake_key_123"}), \
         patch.object(ai_mod, "_httpx_client", return_value=_Fake429Client()):
        try:
            ai_mod.OpenRouterProvider().suggest_highlights(FAKE_SEGMENTS, 85.0, 3)
            check("openrouter-429-raises", False, "no error raised")
        except ValueError as e:
            check("openrouter-429-raises", "rate-limiting" in str(e), str(e))

    print("== api: fresh server on :8142 ==")
    proc = start_server()
    openrouter_secret = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "openrouter_secret.json")
    had_openrouter_secret = os.path.exists(openrouter_secret)
    try:
        code, h = req("GET", "/api/health")
        check("api-health", code == 200, f"{code} {h}")
        check("admin-login-cookie", admin_login())
        hdrs = ADMIN
        code, ai = req("GET", "/api/admin/ai", headers=hdrs)
        check("api-ai-status", code == 200 and "openrouter_configured" in ai, json.dumps(ai)[:200])
        code, body = req("PATCH", "/api/admin/ai", {}, hdrs)
        check("api-ai-patch-empty-422", code == 422, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/ai", {"openrouter_api_key": "sk-or-v1_test_fake_key_123"}, hdrs)
        check("api-ai-patch-openrouter-200", code == 200, f"{code} {body}")
        code, ai = req("GET", "/api/admin/ai", headers=hdrs)
        check("api-ai-openrouter-configured", code == 200 and ai.get("openrouter_configured") is True, json.dumps(ai)[:200])

        # --- Live: highlights must come back even while Gemini limits. ---
        code, up = req_file("/api/upload",
                            {"plan_slug": "creator"}, "test_en.mp4", "tests/media/test_en.mp4",
                            headers={"X-User-Email": "fallback@test.com"})
        check("api-upload-202", code == 202, f"{code} {up}")
        pid = (up.get("project") or {}).get("id", "")
        # Poll + read as the uploader: project reads are owner-checked.
        check("api-project-ready", wait_project_ready(pid, user="fallback@test.com"), pid)
        code, an = req("POST", f"/api/projects/{pid}/analyze", headers={"X-User-Email": "fallback@test.com"})
        check("api-analyze-202", code == 202, f"{code} {an}")
        job = wait_job((an.get("job") or {}).get("id", ""))
        check("api-analyze-done", job.get("status") == "done", json.dumps(job)[:200])
        code, analysis = req("GET", f"/api/projects/{pid}/analysis",
                             headers={"X-User-Email": "fallback@test.com"})
        highlights = analysis.get("highlights", [])
        status = analysis.get("ai_status")
        check("api-highlights-never-empty",
              len(highlights) > 0 and status in ("configured", "fallback"),
              f"status={status} n={len(highlights)} err={analysis.get('ai_error')}")
        if status == "fallback":
            check("api-fallback-says-so",
                  "on-device rule" in (analysis.get("ai_error") or ""), str(analysis.get("ai_error")))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        if not had_openrouter_secret and os.path.exists(openrouter_secret):
            os.remove(openrouter_secret)

    print(f"\nAI fallback tests: {passed} passed, {failed} failed")
    if failures:
        print("Failed:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
