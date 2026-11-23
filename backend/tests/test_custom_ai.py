"""ShortSage custom AI provider tests — admin-added OpenAI-compatible providers.

Covers the store (add/list/update/delete/reorder, 0600 secrets, no
key ever leaks), the provider HTTP call (mocked by a local fake
/chat/completions server — never a real provider), the chain wiring
(Gemini -> OpenRouter -> custom in priority order -> local rule
picker), and the admin API. No test here calls a real AI provider
with a real key.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PORT = 8152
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


FAKE_SEGMENTS = [
    {"start": 0.0, "end": 12.0, "text": "Welcome back everyone, today I will show you how to turn a long video into short viral clips easily."},
    {"start": 12.0, "end": 25.0, "text": "The secret is simple, never start with a boring introduction, always open with the most shocking moment first."},
    {"start": 25.0, "end": 40.0, "text": "Why does this work? Because the first three seconds decide everything, and most creators waste them completely."},
    {"start": 40.0, "end": 55.0, "text": "Here is the best trick I learned, cut everything that does not earn its place, and keep only the strongest lines!"},
    {"start": 55.0, "end": 70.0, "text": "Let me show you the final result, and remember to subscribe for more videos like this one."},
    {"start": 70.0, "end": 85.0, "text": "That is all for today, thank you for watching, see you in the next video."},
]

FAKE_AI = [{"start": 2.0, "end": 14.0, "title": "Custom pick", "reason": "r", "score": 90, "score_reason": "r"}]


class FakeProviderHandler(BaseHTTPRequestHandler):
    """One fake OpenAI-compatible server. The first path segment
    picks the behaviour: /ok (good highlights), /limited (429),
    /badkey (401), /garbage (200, unreadable reply)."""

    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        mode = (self.path.strip("/").split("/")[0] or "ok")
        if mode == "limited":
            self._send(429, {})
        elif mode == "badkey":
            self._send(401, {"error": {"message": "Incorrect API key"}})
        elif mode == "garbage":
            self._send(200, {"choices": [{"message": {"role": "assistant", "content": "this is not json at all"}}]})
        else:
            self._send(200, {"choices": [{"message": {"role": "assistant", "content": json.dumps(FAKE_AI)}}]})

    def _send(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def start_fake_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeProviderHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def start_server(data_dir):
    admin_tmpdir = tempfile.mkdtemp(prefix="customai_admin_")
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    env["SHORTSAGE_CUSTOM_AI_DATA_DIR"] = data_dir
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


def main():
    global passed, failed
    tmp = tempfile.mkdtemp(prefix="shortsage_custom_ai_")
    unit_dir = os.path.join(tmp, "unit")
    api_dir = os.path.join(tmp, "api")
    os.makedirs(unit_dir, exist_ok=True)
    os.makedirs(api_dir, exist_ok=True)
    fake_srv, fake_port = start_fake_server()
    fake_base = f"http://127.0.0.1:{fake_port}"

    print("== unit: store ==")
    os.environ["SHORTSAGE_CUSTOM_AI_DATA_DIR"] = unit_dir
    from app import custom_ai as ca_mod
    from app import ai_providers as ai_mod

    check("store-empty", ca_mod.load_providers() == [])
    check("store-chat-url-base", ca_mod.chat_url("https://api.example.com/v1") == "https://api.example.com/v1/chat/completions")
    check("store-chat-url-full", ca_mod.chat_url("https://api.example.com/v1/chat/completions") == "https://api.example.com/v1/chat/completions")
    check("store-chat-url-slash", ca_mod.chat_url("https://api.example.com/v1/") == "https://api.example.com/v1/chat/completions")
    p1 = ca_mod.add_provider("Alpha", f"{fake_base}/ok/v1", "model-a", "sk-alpha-secret-123")
    p2 = ca_mod.add_provider("Beta", f"{fake_base}/ok/v1", "model-b", "sk-beta-secret-456")
    check("store-add-priority", p1["priority"] == 0 and p2["priority"] == 1, f"{p1['priority']} {p2['priority']}")
    check("store-find-name-ci", ca_mod.find_by_name("ALPHA") is not None)
    check("store-find-name-miss", ca_mod.find_by_name("Nope") is None)
    view = ca_mod.public_view(p1)
    check("store-public-no-key", "api_key" not in json.dumps(view) and "sk-alpha-secret-123" not in json.dumps(view), json.dumps(view)[:200])
    check("store-public-key-set", view["key_set"] is True and view["endpoint_url"] == f"{fake_base}/ok/v1/chat/completions", json.dumps(view)[:200])
    check("store-secret-file-0600", oct(os.stat(os.path.join(unit_dir, "custom_ai_secrets.json")).st_mode & 0o777) == "0o600")
    check("store-secret-not-in-providers-file",
          "sk-alpha-secret-123" not in open(os.path.join(unit_dir, "custom_ai_providers.json")).read())
    try:
        ca_mod.add_provider("Bad", "ftp://example.com/v1", "m", "k")
        check("store-bad-url-rejected", False, "no error raised")
    except ValueError as e:
        check("store-bad-url-rejected", "https://" in str(e), str(e))
    try:
        ca_mod.add_provider("Bad", "https://example.com/v1", "", "k")
        check("store-empty-model-rejected", False, "no error raised")
    except ValueError:
        check("store-empty-model-rejected", True)
    try:
        ca_mod.add_provider("Bad", "https://example.com/v1", "m", "")
        check("store-empty-key-rejected", False, "no error raised")
    except ValueError:
        check("store-empty-key-rejected", True)
    upd = ca_mod.update_provider(p1["id"], {"model": "model-a2"})
    check("store-update-model", upd is not None and upd["model"] == "model-a2", str(upd))
    check("store-update-keeps-key", ca_mod.get_secret(p1["id"]) == "sk-alpha-secret-123")
    ca_mod.update_provider(p1["id"], {"api_key": "sk-alpha-new"})
    check("store-update-replaces-key", ca_mod.get_secret(p1["id"]) == "sk-alpha-new")
    check("store-update-unknown", ca_mod.update_provider("cap_missing", {"model": "x"}) is None)
    ordered = ca_mod.reorder_providers([p2["id"], p1["id"]])
    check("store-reorder", [p["id"] for p in ordered] == [p2["id"], p1["id"]], str([p["id"] for p in ordered]))
    try:
        ca_mod.reorder_providers([p2["id"]])
        check("store-reorder-partial-rejected", False, "no error raised")
    except ValueError:
        check("store-reorder-partial-rejected", True)
    try:
        ca_mod.reorder_providers([p2["id"], p2["id"]])
        check("store-reorder-dup-rejected", False, "no error raised")
    except ValueError:
        check("store-reorder-dup-rejected", True)
    check("store-delete-unknown", ca_mod.delete_provider("cap_missing") is False)
    check("store-delete", ca_mod.delete_provider(p1["id"]) is True and ca_mod.get_provider(p1["id"]) is None
          and ca_mod.get_secret(p1["id"]) is None)

    print("== unit: CustomAIProvider (fake HTTP, no real provider) ==")
    ok_provider = ai_mod.CustomAIProvider("Ok", f"{fake_base}/ok/v1", "model-a", "sk-fake")
    h = ok_provider.suggest_highlights(FAKE_SEGMENTS, 85.0, 3)
    check("custom-returns-highlights", len(h) == 1 and h[0]["title"] == "Custom pick", json.dumps(h)[:200])
    check("custom-configured", ok_provider.configured() is True)
    check("custom-internal-name", ok_provider.internal_name == "custom")
    check("custom-chat-url", ok_provider.chat_url(f"{fake_base}/ok/v1") == f"{fake_base}/ok/v1/chat/completions")
    limited = ai_mod.CustomAIProvider("Limited", f"{fake_base}/limited/v1", "m", "k")
    try:
        limited.suggest_highlights(FAKE_SEGMENTS, 85.0, 3)
        check("custom-429-raises", False, "no error raised")
    except ValueError as e:
        check("custom-429-raises", "rate-limiting" in str(e), str(e))
    badkey = ai_mod.CustomAIProvider("BadKey", f"{fake_base}/badkey/v1", "m", "k")
    try:
        badkey.suggest_highlights(FAKE_SEGMENTS, 85.0, 3)
        check("custom-401-raises", False, "no error raised")
    except ValueError as e:
        check("custom-401-raises", "rejected the API key" in str(e), str(e))
    garbage = ai_mod.CustomAIProvider("Garbage", f"{fake_base}/garbage/v1", "m", "k")
    try:
        garbage.suggest_highlights(FAKE_SEGMENTS, 85.0, 3)
        check("custom-garbage-raises", False, "no error raised")
    except ValueError as e:
        check("custom-garbage-raises", "unreadable" in str(e), str(e))
    check("custom-unconfigured", ai_mod.CustomAIProvider("X", "", "", "").configured() is False)

    print("== unit: test_connection ==")
    ok, detail, status = ok_provider.test_connection()
    check("custom-test-ok", ok is True and status == 200, f"{ok} {detail} {status}")
    ok, detail, status = badkey.test_connection()
    check("custom-test-401", ok is False and status == 401 and "rejected" in detail, f"{ok} {detail} {status}")
    ok, detail, status = limited.test_connection()
    check("custom-test-429", ok is False and status == 429 and "rate-limiting" in detail, f"{ok} {detail} {status}")
    res = ca_mod.test_provider(p2["id"])
    check("store-test-provider-ok", res["ok"] is True, json.dumps(res))
    check("store-test-recorded", ca_mod.get_provider(p2["id"]).get("last_test_ok") is True)
    res = ca_mod.test_provider("cap_missing")
    check("store-test-unknown", res["ok"] is False and "not found" in res["detail"], json.dumps(res))

    print("== unit: chain wiring ==")
    # Rebuild a clean store: Beta (ok) first, then a rate-limited one.
    for p in list(ca_mod.load_providers()):
        ca_mod.delete_provider(p["id"])
    first = ca_mod.add_provider("First", f"{fake_base}/limited/v1", "m", "k")
    second = ca_mod.add_provider("Second", f"{fake_base}/ok/v1", "m", "k")
    with patch.object(ai_mod.GeminiProvider, "configured", return_value=False), \
         patch.object(ai_mod.OpenRouterProvider, "configured", return_value=False):
        h, src, err = ai_mod.suggest_highlights_with_fallback(FAKE_SEGMENTS, 85.0, 3)
        check("chain-custom-after-builtins", src == "custom:Second" and len(h) == 1, f"{src} {h}")
        ca_mod.reorder_providers([second["id"], first["id"]])
        h, src, err = ai_mod.suggest_highlights_with_fallback(FAKE_SEGMENTS, 85.0, 3)
        check("chain-priority-order", src == "custom:Second", f"{src} {h}")
        ca_mod.update_provider(second["id"], {"enabled": False})
        h, src, err = ai_mod.suggest_highlights_with_fallback(FAKE_SEGMENTS, 85.0, 3)
        check("chain-disabled-skipped-local", src == "local" and len(h) > 0 and err is not None and "on-device rule" in err, f"{src} {err}")
        ca_mod.update_provider(second["id"], {"enabled": True})
        ca_mod.delete_provider(second["id"])
        h, src, err = ai_mod.suggest_highlights_with_fallback(FAKE_SEGMENTS, 85.0, 3)
        check("chain-all-custom-fail-local", src == "local" and len(h) > 0, f"{src} {h}")
    fake_ai = [{"start": 1.0, "end": 11.0, "title": "AI pick", "reason": "r", "score": 88, "score_reason": "r"}]
    with patch.object(ai_mod.GeminiProvider, "suggest_highlights", return_value=fake_ai), \
         patch.object(ai_mod.GeminiProvider, "configured", return_value=True):
        h, src, err = ai_mod.suggest_highlights_with_fallback(FAKE_SEGMENTS, 85.0, 3)
        check("chain-gemini-still-first", src == "ai" and len(h) == 1, f"{src} {h}")

    print("== api: fresh server on :8152 (isolated data dir) ==")
    proc = start_server(api_dir)
    try:
        code, body = req("GET", "/api/health")
        check("api-health", code == 200, f"{code} {body}")
        check("admin-login-cookie", admin_login())
        code, body = req("GET", "/api/admin/ai/custom")
        check("api-list-no-token-401", code in (401, 403), f"{code}")
        hdrs = ADMIN
        code, body = req("GET", "/api/admin/ai/custom", headers=hdrs)
        check("api-list-empty", code == 200 and body.get("providers") == [], json.dumps(body)[:200])
        code, body = req("POST", "/api/admin/ai/custom",
                         {"name": "ApiOne", "base_url": f"{fake_base}/ok/v1", "model": "gpt-4o", "api_key": "sk-api-one-secret"},
                         hdrs)
        check("api-add-201", code == 201 and body.get("provider", {}).get("name") == "ApiOne", f"{code} {body}")
        check("api-add-no-secret-leak", "sk-api-one-secret" not in json.dumps(body), json.dumps(body)[:200])
        pid = (body.get("provider") or {}).get("id", "")
        check("api-add-endpoint-url", (body.get("provider") or {}).get("endpoint_url") == f"{fake_base}/ok/v1/chat/completions", json.dumps(body)[:200])
        code, body = req("POST", "/api/admin/ai/custom",
                         {"name": "apione", "base_url": f"{fake_base}/ok/v1", "model": "m", "api_key": "k"}, hdrs)
        check("api-add-dup-409", code == 409, f"{code} {body}")
        code, body = req("POST", "/api/admin/ai/custom",
                         {"name": "Bad", "base_url": "ftp://example.com/v1", "model": "m", "api_key": "k"}, hdrs)
        check("api-add-bad-url-422", code == 422, f"{code} {body}")
        code, body = req("POST", "/api/admin/ai/custom",
                         {"name": "Bad", "base_url": f"{fake_base}/ok/v1", "model": "", "api_key": "k"}, hdrs)
        check("api-add-empty-model-422", code == 422, f"{code} {body}")
        code, body = req("GET", "/api/admin/ai/custom", headers=hdrs)
        check("api-list-no-leak", code == 200 and "sk-api-one-secret" not in json.dumps(body), json.dumps(body)[:200])
        code, body = req("PATCH", f"/api/admin/ai/custom/{pid}", {"model": "gpt-4o-mini"}, hdrs)
        check("api-patch-model-200", code == 200 and body.get("provider", {}).get("model") == "gpt-4o-mini", f"{code} {body}")
        code, body = req("PATCH", f"/api/admin/ai/custom/{pid}", {}, hdrs)
        check("api-patch-empty-422", code == 422, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/ai/custom/cap_missing", {"model": "x"}, hdrs)
        check("api-patch-unknown-404", code == 404, f"{code} {body}")
        code, body = req("PATCH", f"/api/admin/ai/custom/{pid}", {"enabled": False}, hdrs)
        check("api-patch-disable-200", code == 200 and body.get("provider", {}).get("enabled") is False, f"{code} {body}")
        code, ai = req("GET", "/api/admin/ai", headers=hdrs)
        check("api-ai-status-custom-count-0", code == 200 and ai.get("custom_providers") == 0, json.dumps(ai)[:200])
        code, body = req("PATCH", f"/api/admin/ai/custom/{pid}", {"enabled": True}, hdrs)
        check("api-patch-enable-200", code == 200 and body.get("provider", {}).get("enabled") is True, f"{code} {body}")
        code, body = req("POST", "/api/admin/ai/custom",
                         {"name": "ApiTwo", "base_url": f"{fake_base}/badkey/v1", "model": "m", "api_key": "sk-api-two-secret"},
                         hdrs)
        check("api-add-second-201", code == 201, f"{code} {body}")
        pid2 = (body.get("provider") or {}).get("id", "")
        code, body = req("POST", "/api/admin/ai/custom/reorder", {"ids": [pid]}, hdrs)
        check("api-reorder-partial-422", code == 422, f"{code} {body}")
        code, body = req("POST", "/api/admin/ai/custom/reorder", {"ids": [pid2, pid]}, hdrs)
        check("api-reorder-200", code == 200 and [p["id"] for p in body.get("providers", [])] == [pid2, pid], f"{code} {body}")
        code, body = req("GET", "/api/admin/ai/custom", headers=hdrs)
        check("api-list-order", code == 200 and [p["id"] for p in body.get("providers", [])] == [pid2, pid], json.dumps(body)[:200])
        code, body = req("POST", f"/api/admin/ai/custom/{pid}/test", {}, hdrs)
        check("api-test-ok", code == 200 and body.get("ok") is True, f"{code} {body}")
        code, body = req("POST", f"/api/admin/ai/custom/{pid2}/test", {}, hdrs)
        check("api-test-badkey", code == 200 and body.get("ok") is False and body.get("status_code") == 401, f"{code} {body}")
        code, body = req("POST", "/api/admin/ai/custom/cap_missing/test", {}, hdrs)
        check("api-test-unknown-404", code == 404, f"{code} {body}")
        code, body = req("GET", "/api/admin/ai/custom", headers=hdrs)
        tested = {p["id"]: p for p in body.get("providers", [])}
        check("api-test-recorded", tested.get(pid, {}).get("last_test_ok") is True
              and tested.get(pid2, {}).get("last_test_ok") is False, json.dumps(body)[:300])
        code, body = req("DELETE", f"/api/admin/ai/custom/{pid2}", headers=hdrs)
        check("api-delete-200", code == 200, f"{code} {body}")
        code, body = req("DELETE", f"/api/admin/ai/custom/{pid2}", headers=hdrs)
        check("api-delete-again-404", code == 404, f"{code} {body}")
        code, body = req("GET", "/api/admin/ai/custom", headers=hdrs)
        check("api-list-after-delete", code == 200 and len(body.get("providers", [])) == 1
              and "sk-api-two-secret" not in json.dumps(body), json.dumps(body)[:200])
        secrets_path = os.path.join(api_dir, "custom_ai_secrets.json")
        check("api-secret-deleted-with-provider",
              os.path.exists(secrets_path) and pid2 not in open(secrets_path).read())
        code, body = req("GET", "/api/admin/ai/custom")
        check("api-test-endpoint-no-token-401", code in (401, 403), f"{code}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        fake_srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\nCustom AI tests: {passed} passed, {failed} failed")
    if failures:
        print("Failed:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
