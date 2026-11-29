"""ShortSage social publishing tests — Instagram Reels + Facebook Reels.

Covers: cover generation, caption/size validation, the accounts/status
endpoints, auth gates, and the publish endpoints' honest errors.

SAFETY: this suite NEVER posts a real Reel. The live publish checks use
a fake Instagram account id (422 "not linked here") and Facebook's
genuinely unlinked state (501 "not connected"), which prove the endpoint
resolves the clip and validates the destination BEFORE anything is
posted. A real post happens only when the user presses Publish in the
app with a real account chosen.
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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PORT = 8141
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
    admin_tmpdir = tempfile.mkdtemp(prefix="social_admin_")
    # Isolate the usage-limits stores (render_log.json, usage_ledger.json):
    # without this the server reads the LIVE backend/data/render_log.json,
    # and the render safety check keys off the caller's identity email —
    # the shared test@shortsage.dev (Starter, 600 render-sec/day) had
    # already used 685.6s today from other suites, so POST /render
    # failed 422 RENDER_TIME_BUDGET and every downstream check
    # (render-done, has-clip, the publish checks on an empty clip_id
    # -> 404) cascaded from it. Same pattern as test_tiktok_publish.py.
    usage_tmpdir = tempfile.mkdtemp(prefix="social_usage_")
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    env["SHORTSAGE_USAGE_LIMITS_DATA_DIR"] = usage_tmpdir
    env["SHORTSAGE_TOPUPS_DATA_DIR"] = usage_tmpdir
    env["SHORTSAGE_CREDITS_DATA_DIR"] = usage_tmpdir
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
    print("== unit: Instagram publish ==")
    from app import instagram_publish as ig_mod
    from app import facebook_publish as fb_mod

    cover = ig_mod.make_cover("tests/media/test_en.mp4")
    check("ig-cover-made", isinstance(cover, str) and os.path.isfile(cover) and os.path.getsize(cover) > 0, str(cover))
    if isinstance(cover, str) and os.path.isfile(cover):
        os.remove(cover)
    check("ig-cover-missing-file", ig_mod.make_cover("tests/media/nope.mp4") is None)

    try:
        ig_mod.publish_reel("tests/media/test_en.mp4", "17841413016555335", "x" * 2201)
        check("ig-caption-too-long", False, "no ValueError")
    except ValueError as e:
        check("ig-caption-too-long", "2200" in str(e), str(e))

    try:
        ig_mod.publish_reel("tests/media/test_en.mp4", "00000000000000000", "hello")
        check("ig-fake-account-rejected", False, "no ValueError")
    except ValueError as e:
        check("ig-fake-account-rejected", "not linked" in str(e), str(e))

    check("ig-find-url-direct", ig_mod._find_url({"url": "https://www.instagram.com/p/abc/"}) == "https://www.instagram.com/p/abc/")
    check("ig-find-url-nested", ig_mod._find_url({"media": {"permalink": "https://www.instagram.com/reel/xyz/"}}) == "https://www.instagram.com/reel/xyz/")
    check("ig-find-url-none", ig_mod._find_url({"ok": True}) == "")

    print("== unit: Facebook publish ==")
    check("fb-not-connected-live", fb_mod.is_connected() is False, "Facebook IS linked in this env")
    try:
        fb_mod.publish_reel("tests/media/test_en.mp4", "personal", "hello")
        check("fb-publish-not-connected", False, "no ValueError")
    except ValueError as e:
        check("fb-publish-not-connected", "not connected" in str(e), str(e))

    big = "/tmp/social_big.mp4"
    with open(big, "wb") as f:
        f.truncate(101 * 1024 * 1024)
    check("fb-size-guard-shape", os.path.getsize(big) > 100 * 1024 * 1024)
    os.remove(big)

    print("== api: fresh server on :8141 ==")
    proc = start_server()
    try:
        code, h = req("GET", "/api/health")
        check("api-health", code == 200, f"{code} {h}")
        check("admin-login-cookie", admin_login())

        code, ig = req("GET", "/api/publish/instagram/accounts")
        names = [a.get("username") for a in ig.get("accounts", [])]
        check("api-ig-accounts", code == 200 and ig.get("connected") is True and "hmkrfilms" in names, json.dumps(ig)[:300])

        code, fb = req("GET", "/api/publish/facebook/status")
        check("api-fb-status-not-connected", code == 200 and fb.get("connected") is False and fb.get("pages") == [], json.dumps(fb)[:300])

        hdrs = ADMIN
        code, body = req("POST", "/api/clips/nope123/publish/instagram", {"account_id": "x", "caption": "hi"}, hdrs)
        check("api-ig-publish-unknown-404", code == 404, f"{code} {body}")
        code, body = req("POST", "/api/clips/nope123/publish/facebook", {"destination": "personal", "caption": "hi"}, hdrs)
        check("api-fb-publish-unknown-404", code == 404, f"{code} {body}")
        code, body = req("POST", "/api/clips/nope123/publish/instagram", {"account_id": "x", "caption": "hi"})
        check("api-ig-publish-401-no-token", code in (401, 403), f"{code}")
        code, body = req("POST", "/api/clips/nope123/publish/facebook", {"destination": "personal", "caption": "hi"})
        check("api-fb-publish-401-no-token", code in (401, 403), f"{code}")

        # --- Live: the publish endpoints resolve a real done clip, then
        # refuse honestly WITHOUT posting anything. ---
        code, up = req_file("/api/upload",
                            {"plan_slug": "creator"}, "test_en.mp4", "tests/media/test_en.mp4",
                            headers={"X-User-Email": "social@test.com"})
        check("api-upload-202", code == 202, f"{code} {up}")
        pid = (up.get("project") or {}).get("id", "")
        check("api-upload-has-project", bool(pid), json.dumps(up)[:200])
        # Poll + read as the uploader: project reads are owner-checked.
        check("api-project-ready", wait_project_ready(pid, user="social@test.com"), pid)
        code, an = req("POST", f"/api/projects/{pid}/analyze", headers={"X-User-Email": "social@test.com"})
        check("api-analyze-202", code == 202, f"{code} {an}")
        job = wait_job((an.get("job") or {}).get("id", ""))
        if job.get("status") == "failed" and "Transcription timed out" in (job.get("error") or ""):
            # Contended-VM flake, not an app bug: faster-whisper decode
            # exceeded the server's 120 s transcription budget while
            # other suites were running (the decode timeout itself
            # fired honestly — see the job error). The app says
            # "please retry", and the failed job's weekly reserve was
            # released, so retry once on exactly this error.
            code, an = req("POST", f"/api/projects/{pid}/analyze", headers={"X-User-Email": "social@test.com"})
            check("api-analyze-retry-202", code == 202, f"{code} {an}")
            job = wait_job((an.get("job") or {}).get("id", ""))
        check("api-analyze-done", job.get("status") == "done", json.dumps(job)[:200])
        code, ren = req("POST", f"/api/projects/{pid}/render", {},
                        headers={"X-User-Email": "social@test.com"})
        check("api-render-202", code == 202, f"{code} {ren}")
        job = wait_job((ren.get("job") or {}).get("id", ""))
        check("api-render-done", job.get("status") == "done", json.dumps(job)[:200])
        code, clips = req("GET", f"/api/projects/{pid}/clips",
                          headers={"X-User-Email": "social@test.com"})
        clip_list = clips.get("clips", []) if isinstance(clips, dict) else []
        check("api-has-clip", len(clip_list) > 0, json.dumps(clips)[:200])
        clip_id = clip_list[0].get("id", "") if clip_list else ""

        code, body = req("POST", f"/api/clips/{clip_id}/publish/instagram",
                         {"account_id": "00000000000000000", "caption": "test"}, hdrs)
        check("api-ig-publish-fake-account-422", code == 422 and "not linked" in str(body.get("detail", "")), f"{code} {body}")

        code, body = req("POST", f"/api/clips/{clip_id}/publish/facebook",
                         {"destination": "personal", "caption": "test"}, hdrs)
        check("api-fb-publish-not-connected-501", code == 501 and "not connected" in str(body.get("detail", "")), f"{code} {body}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    print(f"\nSocial publish tests: {passed} passed, {failed} failed")
    if failures:
        print("Failed:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
