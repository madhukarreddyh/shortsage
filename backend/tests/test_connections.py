"""ShortSage per-user connections tests — each user connects their OWN
accounts; uploads go to their account only. YouTube works via per-user
OAuth; Instagram/Facebook/TikTok list honestly as needs_setup until
their platform apps exist. No real upload happens here: the publish
branch is proven by the 501/422 it returns, never by a fake success."""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PORT = 8146
BASE = f"http://127.0.0.1:{PORT}"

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
    r.add_header("X-User-Email", "conn@test.com")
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


def req_no_id(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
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
    r.add_header("X-User-Email", "conn@test.com")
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


def wait_project_ready(pid, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/projects/{pid}")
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


def main():
    global passed, failed
    print("== unit: connections store ==")
    from app import connections as conn_mod
    with tempfile.TemporaryDirectory() as td:
        conn_mod.DATA_DIR = Path(td)
        check("list-four-providers", len(conn_mod.list_connections("a@test.com")) == 4)
        view = {c["provider"]: c for c in conn_mod.list_connections("a@test.com")}
        check("youtube-not-connected", view["youtube"]["status"] == "not_connected", str(view["youtube"]))
        check("instagram-needs-setup", view["instagram"]["status"] == "needs_setup" and "Meta" in view["instagram"]["setup_note"], str(view["instagram"]))
        check("tiktok-needs-setup", view["tiktok"]["status"] == "needs_setup" and "TikTok" in view["tiktok"]["setup_note"], str(view["tiktok"]))
        check("no-tokens-in-view", all("refresh_token" not in json.dumps(c) for c in conn_mod.list_connections("a@test.com")))
        conn_mod.save_youtube("a@test.com", {"refresh_token": "rt-secret", "access_token": "at", "expires_at": 9999999999}, account_name="My Channel")
        check("youtube-connected-after-save", conn_mod.get_connection("a@test.com", "youtube") is not None)
        view2 = {c["provider"]: c for c in conn_mod.list_connections("a@test.com")}
        check("youtube-view-connected", view2["youtube"]["status"] == "connected" and view2["youtube"]["account_name"] == "My Channel", str(view2["youtube"]))
        check("youtube-view-no-token", "rt-secret" not in json.dumps(view2["youtube"]))
        check("disconnect-true", conn_mod.disconnect("a@test.com", "youtube") is True)
        check("disconnect-again-false", conn_mod.disconnect("a@test.com", "youtube") is False)
        try:
            conn_mod.disconnect("a@test.com", "nope")
            check("disconnect-unknown-422", False, "no error raised")
        except ValueError:
            check("disconnect-unknown-422", True)

    print("== api: fresh server on :8146 ==")
    kill_stale_server(PORT)
    with tempfile.TemporaryDirectory() as td:
        env = dict(os.environ)
        env["ADMIN_TOKEN"] = "test123"
        env["SUPABASE_URL"] = ""
        env["SUPABASE_ANON_KEY"] = ""
        env["SUPABASE_SERVICE_KEY"] = ""
        env["SHORTSAGE_CONNECTIONS_DATA_DIR"] = td
        # Isolate the YouTube OAuth client too: without this the server
        # reads the live owner client (backend/data/youtube_client.json)
        # and the "no client" checks fail. Same pattern as
        # test_opus_features.py.
        env["SHORTSAGE_YOUTUBE_DATA_DIR"] = tempfile.mkdtemp(prefix="shortsage_yt_")
        # Isolate the subscriptions store and put conn@test.com on
        # Creator: the publish endpoint plan-gates the user branch
        # (Free -> 403 "not included in the Free plan"), so the
        # user-branch check below only reaches the missing-OAuth-client
        # 422 with a paid plan. Without this the server reads the LIVE
        # subscriptions store, where conn@test.com is Starter.
        subs_td = tempfile.mkdtemp(prefix="conn_subs_")
        env["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = subs_td
        from app import subscriptions as subs_mod
        subs_mod.DATA_DIR = Path(subs_td)
        subs_mod.STORE_PATH = subs_mod.DATA_DIR / "subscriptions.json"
        subs_mod.AUDIT_PATH = subs_mod.DATA_DIR / "credits_audit.log"
        subs_mod.set_plan("conn@test.com", "creator")
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(PORT)],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.time() + 60
            while time.time() < deadline:
                code, _ = req("GET", "/api/health")
                if code == 200:
                    break
                time.sleep(1)
            code, body = req_no_id("GET", "/api/connections")
            check("api-connections-no-id-401", code == 401, f"{code} {body}")
            code, body = req("GET", "/api/connections")
            conns = {c["provider"]: c for c in body.get("connections", [])}
            check("api-connections-200-four", code == 200 and len(conns) == 4, f"{code} {body}")
            check("api-youtube-not-connected", conns.get("youtube", {}).get("status") == "not_connected", str(conns.get("youtube")))
            check("api-ig-needs-setup", conns.get("instagram", {}).get("status") == "needs_setup", str(conns.get("instagram")))
            code, body = req("GET", "/api/connections/youtube/auth-url")
            check("api-yt-auth-url-501-no-client", code == 501, f"{code} {body}")
            code, body = req("POST", "/api/connections/youtube/exchange", {"code": "bad-code"})
            check("api-yt-exchange-422", code == 422, f"{code} {body}")
            code, body = req("DELETE", "/api/connections/youtube")
            check("api-disconnect-nothing-404", code == 404, f"{code} {body}")
            code, body = req("DELETE", "/api/connections/nope")
            check("api-disconnect-unknown-422", code == 422, f"{code} {body}")
            # Publish with neither a user connection nor an admin token:
            # a signed-in user gets a clear 501 (not a 401).
            code, body = req("POST", "/api/clips/nope/publish/youtube", {"title": "x"})
            check("api-publish-unknown-clip-404", code == 404, f"{code} {body}")
            code, up = req_file("/api/upload",
                                {"plan_slug": "creator"}, "test_en.mp4", "tests/media/test_en.mp4")
            check("api-upload-202", code == 202, f"{code} {up}")
            pid = (up.get("project") or {}).get("id", "")
            check("api-project-ready", wait_project_ready(pid), pid)
            code, an = req("POST", f"/api/projects/{pid}/analyze",
                          # Standard quality on purpose (same as
                          # test_phase3_publish_scheduler.py): a Creator user
                          # defaults to Pro, and on this keyless test server
                          # a Pro job pauses as waiting_for_pro (non-terminal),
                          # so wait_job would poll the full 300s and return {},
                          # the render would 422, and the clip lookup below
                          # would crash on clip['id']. This suite tests
                          # connections/publishing, not transcription quality.
                          body={"transcription_quality": "standard"})
            check("api-analyze-202", code == 202, f"{code} {an}")
            job = wait_job((an.get("job") or {}).get("id", ""))
            check("api-analyze-done", job.get("status") == "done",
                  f"status={job.get('status')} stage={job.get('stage')} "
                  f"error={job.get('error')} message={job.get('message')}")
            code, ren = req("POST", f"/api/projects/{pid}/render", {})
            check("api-render-202", code == 202, f"{code} {ren}")
            job = wait_job((ren.get("job") or {}).get("id", ""))
            check("api-render-done", job.get("status") == "done", json.dumps(job)[:200])
            code, clips = req("GET", f"/api/projects/{pid}/clips")
            clip = (clips.get("clips") or [{}])[0]
            check("api-clip-done", clip.get("status") == "done", json.dumps(clip)[:200])
            if not clip.get("id"):
                check("api-publish-no-connection-501", False,
                      "no clip rendered — cannot exercise the publish gate")
            else:
                code, body = req("POST", f"/api/clips/{clip['id']}/publish/youtube", {"title": clip.get("title", "clip")})
                check("api-publish-no-connection-501",
                      code == 501 and "Settings" in str(body.get("detail", "")), f"{code} {body}")
            # A fake stored token proves the USER branch is reached: the
            # upload then fails honestly at the missing OAuth client
            # (422 "not set up yet"), not with "not connected" (501).
            # conn@test.com is on Creator here (seeded above), so the
            # Free-plan 403 gate does not fire first.
            conn_mod.DATA_DIR = Path(td)
            conn_mod.save_youtube("conn@test.com", {"refresh_token": "fake-refresh", "access_token": "", "expires_at": 0}, account_name="Fake Channel")
            code, body = req("GET", "/api/connections")
            conns = {c["provider"]: c for c in body.get("connections", [])}
            check("api-youtube-connected-after-save",
                  conns.get("youtube", {}).get("status") == "connected", str(conns.get("youtube")))
            code, body = req("POST", f"/api/clips/{clip['id']}/publish/youtube", {"title": clip.get("title", "clip")})
            check("api-publish-user-branch-422-not-501",
                  code == 422 and "not set up" in str(body.get("detail", "")), f"{code} {body}")
            code, body = req("DELETE", "/api/connections/youtube")
            check("api-disconnect-200", code == 200, f"{code} {body}")
            code, body = req("GET", "/api/connections")
            conns = {c["provider"]: c for c in body.get("connections", [])}
            check("api-youtube-disconnected", conns.get("youtube", {}).get("status") == "not_connected", str(conns.get("youtube")))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()

    print(f"\nConnections tests: {passed} passed, {failed} failed")
    if failures:
        print("Failed:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
