"""Phase 5 tests: clip editor (trim / reorder) + download centre (ZIP).

Stdlib only; starts its own uvicorn on port 8138 with
ADMIN_TOKEN=<redacted>
  python tests/test_phase5.py
Exits 0 only when every check passes. Prints a line per check.

Full flow on the real 15s English test video: upload -> analyse ->
select 2 clips -> render -> trim one clip (record + MP4 + SRT all
change, original untouched on a failed trim) -> reorder (order
persists in the list) -> download-all ZIP (MP4 + SRT per clip, in
display order, ffprobe-verified).
"""
import io
import hashlib
import json
import mimetypes
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

PORT = 8138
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


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        print(f"FAIL {name}" + (f" — {extra}" if extra else ""))


def req(method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", "test@shortsage.dev")
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:  # noqa: BLE001
        return 0, str(e).encode()


def req_json(method, path, body=None, headers=None):
    code, raw = req(method, path, body=body, headers=headers)
    try:
        return code, json.loads(raw or b"{}")
    except json.JSONDecodeError:
        return code, {"_raw": raw[:200].decode("utf-8", "replace")}


def upload_file(path, plan="creator"):
    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        content = f.read()
    ctype = mimetypes.guess_type(path)[0] or "video/mp4"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{os.path.basename(path)}\"\r\nContent-Type: {ctype}\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\n{plan}\r\n--{boundary}--\r\n".encode()
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    conn.request("POST", "/api/upload", body=body,
                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                          "X-User-Email": "phase5@test.com"})
    resp = conn.getresponse()
    data = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, data


def wait_job(job_id, want_status=None, timeout=240):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        code, last = req_json("GET", f"/api/jobs/{job_id}/progress")
        if code == 200 and (want_status is None or last.get("status") == want_status):
            return last
        if code == 200 and last.get("status") == "failed":
            return last
        time.sleep(2)
    return last


def wait_project_ready(project_id, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        # Poll as the uploader: project reads are owner-checked.
        code, proj = req_json("GET", f"/api/projects/{project_id}",
                              headers={"X-User-Email": "phase5@test.com"})
        if code == 200 and proj.get("status") == "ready":
            return proj
        time.sleep(2)
    return {}


def analyze_and_select(project_id, clips):
    # Standard quality on purpose (same as test_phase3_publish_scheduler):
    # phase5@test.com is on a paid plan, which defaults to Pro, and on
    # this keyless test server a Pro job pauses as waiting_for_pro
    # (non-terminal), so the wait below would never see "done". This
    # suite tests translation, not transcription quality.
    code, an = req_json("POST", f"/api/projects/{project_id}/analyze",
                        body={"transcription_quality": "standard"}, headers={"X-User-Email": "phase5@test.com"})
    assert code == 202, f"analyze {code} {an}"
    st = wait_job(an["job"]["id"], want_status="done", timeout=360)
    if st.get("status") == "failed" and "Transcription timed out" in (st.get("error") or ""):
        # Contended-VM flake, not an app bug: faster-whisper decode
        # exceeded the server's 120 s transcription budget while other
        # suites were running (the decode timeout itself fired
        # honestly — see the job error). The app says "please retry",
        # and the failed job's weekly reserve was released, so retry
        # once on exactly this error.
        code, an = req_json("POST", f"/api/projects/{project_id}/analyze",
                            body={"transcription_quality": "standard"}, headers={"X-User-Email": "phase5@test.com"})
        assert code == 202, f"analyze retry {code} {an}"
        st = wait_job(an["job"]["id"], want_status="done", timeout=360)
    assert st.get("status") == "done", f"analysis job {st}"
    code, body = req_json("PATCH", f"/api/projects/{project_id}/highlights",
                          body={"selected": clips},
                          headers={"X-User-Email": "phase5@test.com"})
    assert code == 200, f"highlights {code} {body}"
    return body


def ffprobe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout or "{}")


def main():
    from app import clips_editor as ce_mod
    # _safe_name moved to xml_export when the XML export step took over
    # file-safe naming (clips_editor no longer defines it); the unit
    # checks below test the same behaviour in its new home.
    from app import xml_export as xe_mod

    print("== unit: trim validation + safe names ==")
    def bad_trim(start, end, dur=300.0):
        try:
            ce_mod.validate_trim(start, end, dur)
            return False
        except ValueError:
            return True

    try:
        ce_mod.validate_trim(2.0, 10.0, 15.04)
        check("trim-valid", True)
    except ValueError as e:
        check("trim-valid", False, str(e))
    check("trim-negative-start", bad_trim(-1, 10, 15.04))
    check("trim-end-past-video", bad_trim(2, 20, 15.04))
    check("trim-end-before-start", bad_trim(10, 5, 15.04))
    check("trim-zero-length", bad_trim(5, 5, 15.04))
    check("trim-too-short", bad_trim(5, 6.5, 15.04))
    check("trim-too-long", bad_trim(0, 190, 300.0))
    check("trim-non-numeric", bad_trim("a", 10, 15.04))
    check("trim-exactly-3s", not bad_trim(5, 8, 15.04))
    check("trim-exactly-120s", not bad_trim(0, 120, 300.0))
    check("safe-name-strips-slashes", xe_mod._safe_name("My/clip: test?", "x") == "My clip test")
    check("safe-name-empty-fallback", xe_mod._safe_name("   ", "fallback") == "fallback")
    check("safe-name-long-truncated", len(xe_mod._safe_name("a" * 200, "x")) <= 80)

    print("== api: fresh server on :8138 ==")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="", SUPABASE_ANON_KEY="",
               SUPABASE_SERVICE_KEY="")
    admin_tmpdir = tempfile.mkdtemp(prefix="test_phase5_admin_")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=os.path.join(os.path.dirname(__file__), ".."), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        ok = False
        # Under the loaded Phase 2 sweep (other suites running in
        # parallel) a cold uvicorn + app import can take well over
        # 30 s to answer its first health check — 90 s still asserts
        # the server comes up, it only waits longer.
        for _ in range(90):
            code, _ = req("GET", "/api/health")
            if code == 200:
                ok = True
                break
            time.sleep(1)
        check("server-up", ok)
        check("admin-login-cookie", admin_login())
        code, ver = req_json("GET", "/api/version")
        check("version-phase6", ver.get("phase") == 6, json.dumps(ver))

        # Phase 6: renders/trims reserve real monthly credits against
        # the RENDER user's subscription, and the shared test user is
        # already over its Starter clips for this month — give the
        # uploader (phase5@test.com, who also renders — the render
        # endpoint only allows the project owner) a real Creator plan
        # for this run (60 clips/month), or the render below 422s on
        # credits. Cancelled back to Starter at the end of this block.
        code, body = req_json("POST", "/api/admin/users/phase5@test.com/plan",
                              body={"plan_slug": "creator", "billing": "monthly"},
                              headers=ADMIN)
        check("api-set-creator-plan", code == 200, f"{code} {body}")

        # --- Render two clips on the creator plan. ---
        code, up = upload_file("tests/media/test_en.mp4", plan="creator")
        check("api-upload-202", code == 202, f"{code} {up}")
        pid = up["project"]["id"]
        wait_project_ready(pid)
        analyze_and_select(pid, [
            {"start": 2, "end": 10, "title": "Welcome highlight"},
            {"start": 10, "end": 15, "title": "Closing"},
        ])
        code, rn = req_json("POST", f"/api/projects/{pid}/render", body={"caption_code": "en"},
                            headers={"X-User-Email": "phase5@test.com"})
        check("api-render-202", code == 202, f"{code} {rn}")
        st = wait_job(rn["job"]["id"], want_status="done")
        check("api-render-done", st.get("status") == "done", json.dumps(st)[:300])
        code, clips_body = req_json("GET", f"/api/projects/{pid}/clips",
                                    headers={"X-User-Email": "phase5@test.com"})
        clips = clips_body.get("clips", [])
        check("api-two-clips", code == 200 and len(clips) == 2, f"{code} {clips_body}")
        clip1, clip2 = clips[0], clips[1]
        check("api-clip-order-assigned", clip1.get("order") == 0 and clip2.get("order") == 1,
              json.dumps(clips))

        # --- Trim validation: 404 / 422s, and the clip is unchanged. ---
        code, body = req_json("POST", "/api/clips/nope/trim", body={"start": 2, "end": 8})
        check("api-trim-unknown-404", code == 404, f"{code} {body}")
        code, body = req_json("POST", f"/api/clips/{clip1['id']}/trim", body={"start": 2, "end": 10},
                              headers={"X-User-Email": "phase5@test.com"})
        check("api-trim-same-range-422", code == 422, f"{code} {body}")
        code, body = req_json("POST", f"/api/clips/{clip1['id']}/trim", body={"start": 5, "end": 6.5},
                              headers={"X-User-Email": "phase5@test.com"})
        check("api-trim-too-short-422", code == 422, f"{code} {body}")
        code, body = req_json("POST", f"/api/clips/{clip1['id']}/trim", body={"start": 10, "end": 20},
                              headers={"X-User-Email": "phase5@test.com"})
        check("api-trim-past-end-422", code == 422, f"{code} {body}")
        code, body = req_json("POST", f"/api/clips/{clip1['id']}/trim", body={"start": -1, "end": 8},
                              headers={"X-User-Email": "phase5@test.com"})
        check("api-trim-negative-422", code == 422, f"{code} {body}")
        code, before = req_json("GET", f"/api/projects/{pid}/clips",
                                headers={"X-User-Email": "phase5@test.com"})
        check("api-clip-unchanged-after-bad-trims",
              before["clips"][0].get("start") == 2 and before["clips"][0].get("end") == 10,
              json.dumps(before))

        # --- Trim the first clip 2–10s -> 3–9s; record + MP4 + SRT change. ---
        code, tr = req_json("POST", f"/api/clips/{clip1['id']}/trim", body={"start": 3, "end": 9},
                            headers={"X-User-Email": "phase5@test.com"})
        check("api-trim-202", code == 202 and tr.get("job", {}).get("kind") == "trim",
              f"{code} {tr}")
        st = wait_job(tr["job"]["id"], want_status="done")
        check("api-trim-job-done", st.get("status") == "done", json.dumps(st)[:300])
        code, after = req_json("GET", f"/api/projects/{pid}/clips",
                               headers={"X-User-Email": "phase5@test.com"})
        t1 = after["clips"][0]
        check("api-trim-record", t1.get("id") == clip1["id"] and t1.get("start") == 3
              and t1.get("end") == 9 and abs(t1.get("duration_sec", 0) - 6.0) < 0.6
              and t1.get("trimmed") is True
              and t1.get("trimmed_from") == {"start": 2, "end": 10},
              json.dumps(t1))
        check("api-trim-same-urls", t1.get("video_url") == clip1["video_url"]
              and t1.get("srt_url") == clip1["srt_url"], json.dumps(t1))
        code, raw = req("GET", f"/api/clips/{clip1['id']}/download",
                        headers={"X-User-Email": "phase5@test.com"})
        check("api-trim-download-200", code == 200 and len(raw) == t1.get("size_bytes"),
              f"{code} len={len(raw)} size={t1.get('size_bytes')}")
        tmp = f"/tmp/p5_{clip1['id']}.mp4"
        with open(tmp, "wb") as f:
            f.write(raw)
        probe = ffprobe(tmp)
        check("api-trim-ffprobe-duration",
              abs(float(probe.get("format", {}).get("duration", 0)) - 6.0) < 0.6,
              probe.get("format", {}).get("duration"))
        os.unlink(tmp)
        code, srt_raw = req("GET", f"/api/clips/{clip1['id']}/srt",
                            headers={"X-User-Email": "phase5@test.com"})
        srt_text = srt_raw.decode("utf-8", "replace")
        check("api-trim-srt-starts-at-zero", code == 200 and srt_text.startswith("1\n00:00:00,"),
              srt_text[:120])
        check("api-trim-srt-has-trimmed-words",
              "This video shows how to turn a long video" in srt_text
              and "Hello and welcome" not in srt_text, srt_text[:300])

        # --- Reorder: swap the two clips; order persists in the list. ---
        code, body = req_json("PATCH", f"/api/projects/{pid}/clips/order",
                              body={"clip_ids": [clip2["id"], clip1["id"]]},
                              headers={"X-User-Email": "phase5@test.com"})
        check("api-reorder-200", code == 200, f"{code} {body}")
        code, ordered = req_json("GET", f"/api/projects/{pid}/clips",
                                 headers={"X-User-Email": "phase5@test.com"})
        check("api-reorder-persists",
              [c["id"] for c in ordered["clips"]] == [clip2["id"], clip1["id"]]
              and ordered["clips"][0].get("order") == 0
              and ordered["clips"][1].get("order") == 1,
              json.dumps(ordered))
        code, body = req_json("PATCH", f"/api/projects/{pid}/clips/order",
                              body={"clip_ids": [clip1["id"]]},
                              headers={"X-User-Email": "phase5@test.com"})
        check("api-reorder-missing-422", code == 422, f"{code} {body}")
        code, body = req_json("PATCH", f"/api/projects/{pid}/clips/order",
                              body={"clip_ids": [clip1["id"], clip1["id"]]},
                              headers={"X-User-Email": "phase5@test.com"})
        check("api-reorder-duplicate-422", code == 422, f"{code} {body}")
        code, body = req_json("PATCH", f"/api/projects/{pid}/clips/order",
                              body={"clip_ids": [clip1["id"], "nope"]},
                              headers={"X-User-Email": "phase5@test.com"})
        check("api-reorder-foreign-422", code == 422, f"{code} {body}")
        code, body = req_json("PATCH", "/api/projects/nope/clips/order",
                              body={"clip_ids": [clip1["id"]]})
        check("api-reorder-unknown-404", code == 404, f"{code} {body}")

        # --- Download-all ZIP: both clips, MP4 + SRT, in display order,
        # plus the project timeline XML (XML export, 2026-11-26). ---
        code, zraw = req("GET", f"/api/projects/{pid}/download-all",
                         headers={"X-User-Email": "phase5@test.com"})
        check("api-download-all-200", code == 200 and len(zraw) > 1000, f"{code} len={len(zraw)}")
        zf = zipfile.ZipFile(io.BytesIO(zraw))
        names = zf.namelist()
        check("api-zip-contents", names[:4] == ["01 - Closing.mp4", "01 - Closing.srt",
                                                "02 - Welcome highlight.mp4", "02 - Welcome highlight.srt"]
              and len(names) == 5 and names[4].endswith(".fcpxml"),
              str(names))
        mp4 = zf.read("02 - Welcome highlight.mp4")
        tmp2 = f"/tmp/p5_zip_{clip1['id']}.mp4"
        with open(tmp2, "wb") as f:
            f.write(mp4)
        probe2 = ffprobe(tmp2)
        check("api-zip-mp4-is-trimmed",
              abs(float(probe2.get("format", {}).get("duration", 0)) - 6.0) < 0.6,
              probe2.get("format", {}).get("duration"))
        os.unlink(tmp2)
        srt5 = zf.read("02 - Welcome highlight.srt").decode("utf-8", "replace")
        check("api-zip-srt-content",
              "This video shows how to turn a long video" in srt5
              and "Hello and welcome" not in srt5, srt5[:300])

        # --- Download-all with nothing rendered: honest 422. ---
        code, up2 = upload_file("tests/media/test_en.mp4", plan="creator")
        pid2 = up2["project"]["id"]
        wait_project_ready(pid2)
        code, body = req_json("GET", f"/api/projects/{pid2}/download-all",
                              headers={"X-User-Email": "phase5@test.com"})
        check("api-download-all-empty-422", code == 422, f"{code} {body}")
        code, body = req_json("GET", "/api/projects/nope/download-all")
        check("api-download-all-unknown-404", code == 404, f"{code} {body}")
        # Back to free Starter (the Creator plan was only for this run).
        code, _ = req("POST", "/api/admin/users/phase5@test.com/cancel",
                      headers=ADMIN)
        check("api-cancel-to-starter", code == 200, str(code))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(f"\nPhase 5 tests: {passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
