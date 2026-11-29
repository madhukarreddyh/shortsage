"""ShortSage TikTok publishing tests — Direct Post (Content Posting API v2).

Covers: chunk math, UTF-16 title counting, privacy/title validation,
client save, auth URL, the mocked init/chunk-upload/status flow,
token refresh, per-user exchange, and the publish endpoints' honest
errors.

SAFETY: this suite NEVER posts a real video or makes a real upload.
All TikTok HTTP calls are monkeypatched in the unit section. The live
publish checks use a real rendered clip but stop at the honest 501
"not connected" (client saved, no tokens) — no upload ever starts.
A real post happens only when the user presses Publish in the app
with a connected TikTok account.

Isolation: the module reads SHORTSAGE_TIKTOK_DATA_DIR (temp dir) so
no test write ever touches the live backend/data. The unit part and
the API server use SEPARATE temp dirs — the unit part stores fake
tokens, the server part stays unconnected on purpose.
"""

import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PORT = 8149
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


def wait_project_ready(pid, timeout=180, headers=None):
    # The poll must run as the PROJECT OWNER: since Phase 7 the
    # project read is owner/member-only, so the suite's default
    # test@shortsage.dev identity gets 403 for a project uploaded
    # as tiktok@test.com and the poll never sees "ready" (this
    # failed as api-project-ready after Phase 7 landed; the app
    # gate is correct — the poller was wrong).
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/projects/{pid}", headers=headers)
        if body.get("status") == "ready":
            return True
        time.sleep(2)
    return False


def kill_stale_server(port):
    """Kill any leftover listener on the test port (a previous run's
    uvicorn that did not die would make this run's server fail to bind
    and the checks would silently hit the OLD server)."""
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return
    for line in out.splitlines():
        if f":{port}" not in line or "pid=" not in line:
            continue
        try:
            pid = int(line.split("pid=")[1].split(",")[0])
            os.kill(pid, 15)
        except Exception:
            pass
    time.sleep(1)


def start_server(tiktok_dir, conn_dir, usage_dir):
    admin_tmpdir = tempfile.mkdtemp(prefix="tiktok_admin_")
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    env["SHORTSAGE_TIKTOK_DATA_DIR"] = tiktok_dir
    env["SHORTSAGE_CONNECTIONS_DATA_DIR"] = conn_dir
    # Isolate the usage-limits stores (render_log.json, usage_ledger.json):
    # without this the server reads the LIVE backend/data/render_log.json,
    # and the render safety check keys off the caller's identity email —
    # the shared test@shortsage.dev (Starter, 600 render-sec/day) had
    # already used 639.7s today from other suites, so POST /render
    # failed 422 RENDER_TIME_BUDGET and every downstream check
    # (render-done, has-clip, the three publish checks on an empty
    # clip_id -> 404) cascaded from it. Same pattern as
    # test_safety_limits / test_daily_weekly_limits.
    env["SHORTSAGE_USAGE_LIMITS_DATA_DIR"] = usage_dir
    env["SHORTSAGE_TOPUPS_DATA_DIR"] = usage_dir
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
    print("== unit: TikTok publish module ==")
    with tempfile.TemporaryDirectory() as td_unit, tempfile.TemporaryDirectory() as td_conn:
        os.environ["SHORTSAGE_TIKTOK_DATA_DIR"] = td_unit
        os.environ["SHORTSAGE_CONNECTIONS_DATA_DIR"] = td_conn
        from app import tiktok_publish as tt_mod
        from app import connections as conn_mod

        check("tt-utf16-ascii", tt_mod._utf16_len("hello") == 5)
        check("tt-utf16-emoji", tt_mod._utf16_len("\U0001F600") == 2)
        check("tt-utf16-mixed", tt_mod._utf16_len("a\U0001F600b") == 4)

        check("tt-chunk-small", tt_mod._chunk_plan(150516) == (150516, 1))
        check("tt-chunk-5mb", tt_mod._chunk_plan(5 * 1024 * 1024) == (5 * 1024 * 1024, 1))
        check("tt-chunk-25mb", tt_mod._chunk_plan(25 * 1024 * 1024) == (10_000_000, 3))
        check("tt-chunk-65mb", tt_mod._chunk_plan(65 * 1024 * 1024) == (10_000_000, 7))
        check("tt-ranges-25mb", tt_mod._chunk_ranges(25 * 1024 * 1024, 10_000_000) == [
            (0, 9_999_999), (10_000_000, 19_999_999), (20_000_000, 26_214_399)])
        check("tt-ranges-1byte", tt_mod._chunk_ranges(1, 1) == [(0, 0)])

        check("tt-status-unconfigured", tt_mod.status() == {
            "connected": False, "client_configured": False, "account_name": ""})
        try:
            tt_mod.build_auth_url()
            check("tt-auth-url-unconfigured", False, "no ValueError")
        except ValueError as e:
            check("tt-auth-url-unconfigured", "not set up" in str(e), str(e))
        try:
            tt_mod.set_client("", "")
            check("tt-set-client-empty", False, "no ValueError")
        except ValueError as e:
            check("tt-set-client-empty", "required" in str(e), str(e))

        saved = tt_mod.set_client("awa6c5dfuk57uuqa", "test-secret-not-real")
        check("tt-set-client-ok", saved == {"client_key": "awa6c5dfuk57uuqa"}, str(saved))
        check("tt-client-file-0600", (tt_mod.CLIENT_PATH.stat().st_mode & 0o777) == 0o600,
              oct(tt_mod.CLIENT_PATH.stat().st_mode))
        check("tt-get-client", tt_mod.get_client()["client_key"] == "awa6c5dfuk57uuqa")
        url = tt_mod.build_auth_url()
        check("tt-auth-url-shape", "tiktok.com/v2/auth/authorize" in url
              and "awa6c5dfuk57uuqa" in url and "video.publish" in url, url)
        check("tt-status-configured", tt_mod.status()["client_configured"] is True
              and tt_mod.status()["connected"] is False)

        # --- validation ---
        try:
            tt_mod._validate_publish_input("tests/media/nope.mp4", "hi", "SELF_ONLY")
            check("tt-validate-missing-file", False, "no ValueError")
        except ValueError as e:
            check("tt-validate-missing-file", "missing" in str(e), str(e))
        txt = os.path.join(td_unit, "clip.txt")
        open(txt, "w").write("not a video")
        try:
            tt_mod._validate_publish_input(txt, "hi", "SELF_ONLY")
            check("tt-validate-not-mp4", False, "no ValueError")
        except ValueError as e:
            check("tt-validate-not-mp4", "MP4" in str(e), str(e))
        try:
            tt_mod._validate_publish_input("tests/media/test_en.mp4", "x" * 2201, "SELF_ONLY")
            check("tt-validate-title-too-long", False, "no ValueError")
        except ValueError as e:
            check("tt-validate-title-too-long", "2200" in str(e), str(e))
        try:
            tt_mod._validate_publish_input("tests/media/test_en.mp4", "hi", "EVERYONE")
            check("tt-validate-bad-privacy", False, "no ValueError")
        except ValueError as e:
            check("tt-validate-bad-privacy", "SELF_ONLY" in str(e), str(e))
        try:
            tt_mod._validate_publish_input("tests/media/test_en.mp4", "\U0001F600" * 1101, "SELF_ONLY")
            check("tt-validate-title-utf16", False, "no ValueError")
        except ValueError as e:
            check("tt-validate-title-utf16", "2200" in str(e), str(e))
        title, privacy, size = tt_mod._validate_publish_input(
            "tests/media/test_en.mp4", "\U0001F600" * 1100, "SELF_ONLY")
        check("tt-validate-emoji-2200-ok", privacy == "SELF_ONLY" and size == 150516, str((title, privacy, size)))

        # --- error mapping ---
        check("tt-err-scope", "publishing permission" in tt_mod._error_message(
            {"error": {"code": "scope_not_authorized", "message": ""}}, 401))
        check("tt-err-unaudited", "private" in tt_mod._error_message(
            {"error": {"code": "unaudited_client_can_only_post_to_private_accounts", "message": ""}}, 403))
        check("tt-err-ratelimit", "rate-limiting" in tt_mod._error_message(
            {"error": {"code": "rate_limit_exceeded", "message": ""}}, 429))
        check("tt-err-invalid-param", "bad title" in tt_mod._error_message(
            {"error": {"code": "invalid_param", "message": "bad title"}}, 400))

        # --- mocked full flow: init -> 1 chunk PUT -> status PUBLISH_COMPLETE ---
        tt_mod._save_json_0600(tt_mod.OAUTH_PATH, {
            "refresh_token": "ref-1", "access_token": "tok-live",
            "expires_at": int(time.time()) + 3600, "scope": tt_mod.SCOPE,
            "open_id": "oid-1", "account_name": "", "stored_at": int(time.time()),
        })
        check("tt-connected-after-tokens", tt_mod.is_connected() is True)
        check("tt-access-token-live", tt_mod._access_token() == "tok-live")

        calls = {"init": [], "puts": [], "status": []}

        def fake_post_json(url, payload, token):
            if "video/init" in url:
                calls["init"].append((url, payload, token))
                return {"data": {"publish_id": "v_pub_file~v2-1.test123",
                                 "upload_url": "https://open-upload.tiktokapis.com/video/?upload_id=1&upload_token=x"},
                        "error": {"code": "ok"}}
            if "status/fetch" in url:
                calls["status"].append((url, payload, token))
                return {"data": {"status": "PUBLISH_COMPLETE",
                                 "publicaly_available_post_id": [123456789]},
                        "error": {"code": "ok"}}
            raise AssertionError(f"unexpected url {url}")

        def fake_put(url, data, ctype, crange):
            calls["puts"].append((url, ctype, crange, len(data)))

        orig_post_json = tt_mod._post_json
        orig_put = tt_mod._put_bytes
        tt_mod._post_json = fake_post_json
        tt_mod._put_bytes = fake_put
        try:
            res = tt_mod.publish_video("tests/media/test_en.mp4", "hello tiktok", "SELF_ONLY")
            check("tt-mock-publish-ok", res["status"] == "published"
                  and res["publish_id"] == "v_pub_file~v2-1.test123"
                  and res["post_id"] == "123456789"
                  and "123456789" in res["url"]
                  and res["privacy"] == "SELF_ONLY", json.dumps(res))
            check("tt-mock-init-shape", len(calls["init"]) == 1
                  and calls["init"][0][1]["post_info"]["privacy_level"] == "SELF_ONLY"
                  and calls["init"][0][1]["post_info"]["title"] == "hello tiktok"
                  and calls["init"][0][1]["source_info"]["source"] == "FILE_UPLOAD"
                  and calls["init"][0][1]["source_info"]["video_size"] == 150516
                  and calls["init"][0][1]["source_info"]["chunk_size"] == 150516
                  and calls["init"][0][1]["source_info"]["total_chunk_count"] == 1
                  and calls["init"][0][2] == "tok-live", json.dumps(calls["init"])[:300])
            check("tt-mock-one-chunk", len(calls["puts"]) == 1
                  and calls["puts"][0][1] == "video/mp4"
                  and calls["puts"][0][2] == "bytes 0-150515/150516"
                  and calls["puts"][0][3] == 150516, json.dumps(calls["puts"])[:200])
            check("tt-mock-status-polled", len(calls["status"]) == 1
                  and calls["status"][0][1] == {"publish_id": "v_pub_file~v2-1.test123"})

            # --- processing path: still PROCESSING_UPLOAD after the budget ---
            calls["status"].clear()
            orig_polls = tt_mod.STATUS_POLLS
            orig_poll_sec = tt_mod.STATUS_POLL_SEC
            tt_mod.STATUS_POLLS = 3
            tt_mod.STATUS_POLL_SEC = 0

            def fake_post_json_processing(url, payload, token):
                if "video/init" in url:
                    return {"data": {"publish_id": "v_pub_file~v2-1.proc",
                                     "upload_url": "https://open-upload.tiktokapis.com/video/?upload_id=2&upload_token=y"},
                            "error": {"code": "ok"}}
                calls["status"].append((url, payload, token))
                return {"data": {"status": "PROCESSING_UPLOAD"}, "error": {"code": "ok"}}

            tt_mod._post_json = fake_post_json_processing
            res = tt_mod.publish_video("tests/media/test_en.mp4", "processing", "SELF_ONLY")
            check("tt-mock-processing-honest", res["status"] == "processing"
                  and res["publish_id"] == "v_pub_file~v2-1.proc"
                  and res["post_id"] == "" and res["url"] == "", json.dumps(res))
            check("tt-mock-processing-polls", len(calls["status"]) == 3, str(len(calls["status"])))
            tt_mod.STATUS_POLLS = orig_polls
            tt_mod.STATUS_POLL_SEC = orig_poll_sec

            # --- FAILED path ---
            def fake_post_json_failed(url, payload, token):
                if "video/init" in url:
                    return {"data": {"publish_id": "v_pub_file~v2-1.fail",
                                     "upload_url": "https://open-upload.tiktokapis.com/video/?upload_id=3&upload_token=z"},
                            "error": {"code": "ok"}}
                return {"data": {"status": "FAILED", "fail_reason": "video_too_short"},
                        "error": {"code": "ok"}}

            tt_mod._post_json = fake_post_json_failed
            try:
                tt_mod.publish_video("tests/media/test_en.mp4", "fail", "SELF_ONLY")
                check("tt-mock-failed-raises", False, "no ValueError")
            except ValueError as e:
                check("tt-mock-failed-raises", "video_too_short" in str(e), str(e))

            # --- init error path ---
            def fake_post_json_init_err(url, payload, token):
                raise ValueError(tt_mod._error_message(
                    {"error": {"code": "invalid_param", "message": "bad title"}}, 400))

            tt_mod._post_json = fake_post_json_init_err
            try:
                tt_mod.publish_video("tests/media/test_en.mp4", "bad", "SELF_ONLY")
                check("tt-mock-init-error-raises", False, "no ValueError")
            except ValueError as e:
                check("tt-mock-init-error-raises", "bad title" in str(e), str(e))
        finally:
            tt_mod._post_json = orig_post_json
            tt_mod._put_bytes = orig_put

        # --- token refresh ---
        tt_mod._save_json_0600(tt_mod.OAUTH_PATH, {
            "refresh_token": "ref-1", "access_token": "tok-old",
            "expires_at": int(time.time()) - 10, "scope": tt_mod.SCOPE,
            "open_id": "oid-1", "account_name": "", "stored_at": int(time.time()),
        })
        orig_post_form = tt_mod._post_form

        def fake_post_form(url, payload):
            assert payload.get("grant_type") == "refresh_token", payload
            assert payload.get("refresh_token") == "ref-1", payload
            return {"access_token": "tok-new", "expires_in": 86400,
                    "refresh_token": "ref-2", "refresh_expires_in": 31536000,
                    "open_id": "oid-1", "scope": tt_mod.SCOPE}

        tt_mod._post_form = fake_post_form
        try:
            check("tt-refresh-token", tt_mod._access_token() == "tok-new")
            saved_tokens = tt_mod._load_json(tt_mod.OAUTH_PATH)
            check("tt-refresh-rotates", saved_tokens.get("refresh_token") == "ref-2"
                  and saved_tokens.get("access_token") == "tok-new", json.dumps(saved_tokens)[:200])
        finally:
            tt_mod._post_form = orig_post_form

        # --- owner + per-user code exchange (mocked token endpoint) ---
        def fake_post_form_exchange(url, payload):
            assert payload.get("grant_type") == "authorization_code", payload
            assert payload.get("client_key") == "awa6c5dfuk57uuqa", payload
            return {"access_token": "tok-ex", "expires_in": 86400,
                    "refresh_token": "ref-ex", "refresh_expires_in": 31536000,
                    "open_id": "oid-ex", "scope": tt_mod.SCOPE}

        tt_mod._post_form = fake_post_form_exchange
        orig_fetch_name = tt_mod._fetch_account_name
        tt_mod._fetch_account_name = lambda token: "Test Creator"
        try:
            res = tt_mod.exchange_code("code123")
            check("tt-exchange-owner", res == {"account_name": "Test Creator"}
                  and tt_mod.is_connected() is True, json.dumps(res))
            res = tt_mod.exchange_code_for_user("ttuser@test.com", "code456")
            check("tt-exchange-per-user", res == {"account_name": "Test Creator"}, json.dumps(res))
            stored = conn_mod.get_tiktok_tokens("ttuser@test.com")
            check("tt-per-user-tokens-stored", bool(stored)
                  and stored.get("refresh_token") == "ref-ex"
                  and stored.get("account_name") == "Test Creator", json.dumps(stored or {})[:200])
            check("tt-per-user-list-hides-tokens", all(
                "refresh_token" not in json.dumps(c)
                for c in conn_mod.list_connections("ttuser@test.com")))
            check("tt-disconnect-per-user", conn_mod.disconnect("ttuser@test.com", "tiktok") is True
                  and conn_mod.get_tiktok_tokens("ttuser@test.com") is None)
            try:
                tt_mod.exchange_code("")
                check("tt-exchange-empty-code", False, "no ValueError")
            except ValueError as e:
                check("tt-exchange-empty-code", "required" in str(e), str(e))
        finally:
            tt_mod._post_form = orig_post_form
            tt_mod._fetch_account_name = orig_fetch_name

    print("== api: fresh server on :8149 ==")
    kill_stale_server(PORT)
    with tempfile.TemporaryDirectory() as td_api, tempfile.TemporaryDirectory() as td_conn_api, tempfile.TemporaryDirectory() as td_usage_api:
        proc = start_server(td_api, td_conn_api, td_usage_api)
        try:
            code, h = req("GET", "/api/health")
            check("api-health", code == 200, f"{code} {h}")
            check("admin-login-cookie", admin_login())

            code, st = req("GET", "/api/publish/tiktok/status")
            check("api-status-unconfigured", code == 200 and st.get("connected") is False
                  and st.get("client_configured") is False, json.dumps(st))

            hdrs = ADMIN
            code, body = req("POST", "/api/admin/publish/tiktok/client",
                             {"client_key": "awa6c5dfuk57uuqa", "client_secret": "test-secret-not-real"})
            check("api-client-401-no-token", code in (401, 403), f"{code}")
            code, body = req("POST", "/api/admin/publish/tiktok/client",
                             {"client_key": "", "client_secret": "x"}, hdrs)
            check("api-client-422-empty", code == 422, f"{code} {body}")
            code, body = req("POST", "/api/admin/publish/tiktok/client",
                             {"client_key": "awa6c5dfuk57uuqa", "client_secret": "test-secret-not-real"}, hdrs)
            check("api-client-save", code == 200 and body.get("client_key") == "awa6c5dfuk57uuqa"
                  and "client_secret" not in body, f"{code} {body}")

            code, st = req("GET", "/api/publish/tiktok/status")
            check("api-status-configured", code == 200 and st.get("client_configured") is True
                  and st.get("connected") is False, json.dumps(st))

            code, body = req("GET", "/api/publish/tiktok/auth-url")
            check("api-auth-url-401-no-token", code in (401, 403), f"{code}")
            code, body = req("GET", "/api/publish/tiktok/auth-url", headers=hdrs)
            check("api-auth-url", code == 200 and "tiktok.com/v2/auth/authorize" in body.get("auth_url", "")
                  and "awa6c5dfuk57uuqa" in body.get("auth_url", "")
                  and "video.publish" in body.get("auth_url", ""), f"{code} {body}")

            code, body = req("GET", "/api/connections/tiktok/auth-url")
            check("api-per-user-auth-url", code == 200 and "tiktok.com/v2/auth/authorize" in body.get("auth_url", ""),
                  f"{code} {body}")

            code, body = req("POST", "/api/clips/nope123/publish/tiktok",
                             {"title": "hi", "privacy": "SELF_ONLY"}, hdrs)
            check("api-publish-unknown-404", code == 404, f"{code} {body}")
            code, body = req("POST", "/api/clips/nope123/publish/tiktok",
                             {"title": "hi", "privacy": "SELF_ONLY"})
            check("api-publish-401-no-token", code in (401, 403), f"{code}")

            # --- Live: the publish endpoint resolves a real done clip,
            # then refuses honestly WITHOUT uploading anything. ---
            code, up = req_file("/api/upload",
                                {"plan_slug": "creator"}, "test_en.mp4", "tests/media/test_en.mp4",
                                headers={"X-User-Email": "tiktok@test.com"})
            check("api-upload-202", code == 202, f"{code} {up}")
            pid = (up.get("project") or {}).get("id", "")
            check("api-upload-has-project", bool(pid), json.dumps(up)[:200])
            check("api-project-ready", wait_project_ready(pid, headers={"X-User-Email": "tiktok@test.com"}), pid)
            code, an = req("POST", f"/api/projects/{pid}/analyze", headers={"X-User-Email": "tiktok@test.com"})
            check("api-analyze-202", code == 202, f"{code} {an}")
            job = wait_job((an.get("job") or {}).get("id", ""))
            check("api-analyze-done", job.get("status") == "done", json.dumps(job)[:200])
            code, ren = req("POST", f"/api/projects/{pid}/render", {},
                            headers={"X-User-Email": "tiktok@test.com"})
            check("api-render-202", code == 202, f"{code} {ren}")
            # Render as the project owner (tiktok@test.com, like the
            # upload/analyze calls above): the render safety check,
            # plan and credits all key off the identity email, so the
            # shared default test@shortsage.dev must not be used here.
            # If the accept failed there is no job id — fail fast
            # instead of polling an empty id for the full 300 s.
            render_job_id = (ren.get("job") or {}).get("id", "")
            job = wait_job(render_job_id) if render_job_id else {}
            check("api-render-done", job.get("status") == "done", json.dumps(job)[:200])
            code, clips = req("GET", f"/api/projects/{pid}/clips",
                              headers={"X-User-Email": "tiktok@test.com"})
            clip_list = clips.get("clips", []) if isinstance(clips, dict) else []
            check("api-has-clip", len(clip_list) > 0, json.dumps(clips)[:200])
            clip_id = clip_list[0].get("id", "") if clip_list else ""

            code, body = req("POST", f"/api/clips/{clip_id}/publish/tiktok",
                             {"title": "test clip", "privacy": "SELF_ONLY"}, hdrs)
            check("api-publish-not-connected-501", code == 501 and "not connected" in str(body.get("detail", "")),
                  f"{code} {body}")
            code, body = req("POST", f"/api/clips/{clip_id}/publish/tiktok",
                             {"title": "test clip", "privacy": "EVERYONE"}, hdrs)
            check("api-publish-bad-privacy-422", code == 422 and "SELF_ONLY" in str(body.get("detail", "")),
                  f"{code} {body}")
            code, body = req("POST", f"/api/clips/{clip_id}/publish/tiktok",
                             {"title": "x" * 2201, "privacy": "SELF_ONLY"}, hdrs)
            check("api-publish-title-too-long-422", code == 422, f"{code} {body}")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()

    print(f"\nTikTok publish tests: {passed} passed, {failed} failed")
    if failures:
        print("Failed:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
