"""Combine tests: join rendered clips into ONE video (MP4 + SRT).

Stdlib only; starts its own uvicorn on port 8139 with
ADMIN_TOKEN=<redacted>
  python tests/test_combine.py
Exits 0 only when every check passes. Prints a line per check.

Full flow on the real 15s English test video: upload -> analyse ->
select 2 clips -> render -> combine both (order kept, SRT shifted,
original clips untouched) -> combine again in reverse order.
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

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

PORT = 8139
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
                          "X-User-Email": "combine@test.com"})
    resp = conn.getresponse()
    data = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, data


def wait_job(job_id, want_status=None, timeout=240):
    deadline = time.time() + timeout
    last = {}
    resolved_wait = False
    while time.time() < deadline:
        code, last = req_json("GET", f"/api/jobs/{job_id}/progress")
        if code == 200 and (want_status is None or last.get("status") == want_status):
            return last
        if code == 200 and last.get("status") == "failed":
            return last
        # Paid-fallback (2026-11-26): on a keyless test server a Pro
        # analysis pauses as waiting_for_pro instead of silently
        # falling back to Lite. Resolve it the way the product
        # intends — the user picks "Use ShortSage Lite now" — and
        # keep waiting for the job to finish. (Before the
        # paid-fallback build this test passed because the job fell
        # back to Lite on its own.)
        if code == 200 and last.get("status") == "waiting_for_pro" and not resolved_wait:
            resolved_wait = True
            pid = last.get("project_id")
            if pid:
                req_json("POST", f"/api/projects/{pid}/pro-wait/use-lite",
                         body={}, headers={"X-User-Email": "combine@test.com"})
        time.sleep(2)
    return last


def wait_project_ready(project_id, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        # Poll as the uploader: project reads are owner-checked.
        code, proj = req_json("GET", f"/api/projects/{project_id}",
                              headers={"X-User-Email": "combine@test.com"})
        if code == 200 and proj.get("status") == "ready":
            return proj
        time.sleep(2)
    return {}


def analyze_and_select(project_id, clips):
    code, an = req_json("POST", f"/api/projects/{project_id}/analyze",
                        body={}, headers={"X-User-Email": "combine@test.com"})
    assert code == 202, f"analyze {code} {an}"
    st = wait_job(an["job"]["id"], want_status="done")
    assert st.get("status") == "done", f"analysis job {st}"
    code, body = req_json("PATCH", f"/api/projects/{project_id}/highlights",
                          body={"selected": clips},
                          headers={"X-User-Email": "combine@test.com"})
    assert code == 200, f"highlights {code} {body}"
    return body


def ffprobe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout or "{}")


def main():
    from app import combine as cb_mod

    print("== unit: combine validation + SRT shift ==")
    def bad_combine(ids):
        try:
            cb_mod.validate_combine(ids)
            return False
        except ValueError:
            return True

    check("combine-empty", bad_combine([]))
    check("combine-one-clip", bad_combine(["a"]))
    check("combine-duplicate", bad_combine(["a", "a"]))
    check("combine-too-many", bad_combine([f"c{i}" for i in range(21)]))
    check("combine-valid", not bad_combine(["a", "b"]))
    check("combine-exactly-20", not bad_combine([f"c{i}" for i in range(20)]))
    check("srt-parse", abs(cb_mod._parse_srt_time("01:02:03,250") - 3723.25) < 0.001)
    srt = "1\n00:00:01,000 --> 00:00:04,000\nHello world\n\n2\n00:00:05,500 --> 00:00:07,000\nSecond line\n"
    out, nxt = cb_mod._shift_srt(srt, 8.0, 1)
    check("srt-shift-times", "00:00:09,000 --> 00:00:12,000" in out
          and "00:00:13,500 --> 00:00:15,000" in out, out)
    check("srt-shift-renumber", nxt == 3 and out.startswith("1\n") and "\n2\n" in out)

    print("== api: fresh server on :8139 ==")
    admin_tmpdir = tempfile.mkdtemp(prefix="combine_admin_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="", SUPABASE_ANON_KEY="",
               SUPABASE_SERVICE_KEY="")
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
        for _ in range(30):
            code, _ = req("GET", "/api/health")
            if code == 200:
                ok = True
                break
            time.sleep(1)
        check("server-up", ok)
        check("admin-login-cookie", admin_login())

        # Phase 6: renders reserve real monthly credits against the
        # RENDER user's subscription, and the shared test user is
        # nearly out of its Starter clips (9/10 used) — give the
        # uploader (combine@test.com, who also renders — the render
        # endpoint only allows the project owner) a real Creator plan
        # for this run (60 clips/month), or the render below 422s on
        # credits. Cancelled back to Starter at the end of this block.
        code, body = req_json("POST", "/api/admin/users/combine@test.com/plan",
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
                            headers={"X-User-Email": "combine@test.com"})
        check("api-render-202", code == 202, f"{code} {rn}")
        st = wait_job(rn["job"]["id"], want_status="done")
        check("api-render-done", st.get("status") == "done", json.dumps(st)[:300])
        code, clips_body = req_json("GET", f"/api/projects/{pid}/clips",
                                    headers={"X-User-Email": "combine@test.com"})
        clips = clips_body.get("clips", [])
        check("api-two-clips", code == 200 and len(clips) == 2, f"{code} {clips_body}")
        clip1, clip2 = clips[0], clips[1]

        # --- Combine validation: 404 / 422s. ---
        code, body = req_json("POST", "/api/projects/nope/combine",
                              body={"clip_ids": [clip1["id"], clip2["id"]]})
        check("api-combine-unknown-404", code == 404, f"{code} {body}")
        code, body = req_json("POST", f"/api/projects/{pid}/combine",
                              body={"clip_ids": [clip1["id"]]},
                              headers={"X-User-Email": "combine@test.com"})
        check("api-combine-one-422", code == 422, f"{code} {body}")
        code, body = req_json("POST", f"/api/projects/{pid}/combine",
                              body={"clip_ids": [clip1["id"], clip1["id"]]},
                              headers={"X-User-Email": "combine@test.com"})
        check("api-combine-duplicate-422", code == 422, f"{code} {body}")
        code, body = req_json("POST", f"/api/projects/{pid}/combine",
                              body={"clip_ids": [clip1["id"], "nope"]},
                              headers={"X-User-Email": "combine@test.com"})
        check("api-combine-foreign-422", code == 422, f"{code} {body}")
        code, body = req_json("POST", f"/api/projects/{pid}/combine",
                              body={"clip_ids": []},
                              headers={"X-User-Email": "combine@test.com"})
        check("api-combine-empty-422", code == 422, f"{code} {body}")

        # --- Combine both clips, in order, with a title. ---
        code, cb = req_json("POST", f"/api/projects/{pid}/combine",
                            body={"clip_ids": [clip1["id"], clip2["id"]],
                                  "title": "Best moments"},
                            headers={"X-User-Email": "combine@test.com"})
        check("api-combine-202", code == 202 and cb.get("job", {}).get("kind") == "combine",
              f"{code} {cb}")
        st = wait_job(cb["job"]["id"], want_status="done")
        check("api-combine-job-done", st.get("status") == "done", json.dumps(st)[:300])
        code, listed = req_json("GET", f"/api/projects/{pid}/combined",
                                headers={"X-User-Email": "combine@test.com"})
        items = listed.get("combined", [])
        check("api-combined-listed", code == 200 and len(items) == 1, f"{code} {listed}")
        v = items[0]
        check("api-combined-record",
              v.get("title") == "Best moments"
              and v.get("clip_ids") == [clip1["id"], clip2["id"]]
              and v.get("clip_titles") == ["Welcome highlight", "Closing"]
              and abs(v.get("duration_sec", 0) - 13.0) < 1.0
              and v.get("width") == clip1.get("width")
              and v.get("height") == clip1.get("height")
              and v.get("status") == "done", json.dumps(v))
        code, raw = req("GET", f"/api/combined/{v['id']}/download",
                        headers={"X-User-Email": "combine@test.com"})
        check("api-combined-download-200", code == 200 and len(raw) == v.get("size_bytes"),
              f"{code} len={len(raw)} size={v.get('size_bytes')}")
        tmp = f"/tmp/cmb_{v['id']}.mp4"
        with open(tmp, "wb") as f:
            f.write(raw)
        probe = ffprobe(tmp)
        fmt = probe.get("format", {})
        check("api-combined-ffprobe",
              abs(float(fmt.get("duration", 0)) - 13.0) < 1.0
              and len(probe.get("streams", [])) >= 1, json.dumps(fmt))
        os.unlink(tmp)
        code, srt_raw = req("GET", f"/api/combined/{v['id']}/srt",
                            headers={"X-User-Email": "combine@test.com"})
        srt_text = srt_raw.decode("utf-8", "replace")
        check("api-combined-srt-both-clips",
              code == 200
              and "This video shows how to turn a long video" in srt_text
              # faster-whisper transcribes this line as "Lend it up" on
              # most runs and "Land it up" on others (same audio —
              # verified across stored analyses) — accept either.
              and ("Lend it up, find the best moments for you" in srt_text
                   or "Land it up, find the best moments for you" in srt_text),
              srt_text[:400])
        check("api-combined-srt-shifted",
              "00:00:08," in srt_text, srt_text[:400])
        code, body = req_json("GET", "/api/combined/nope/download")
        check("api-combined-unknown-404", code == 404, f"{code} {body}")

        # --- Original clips are untouched by the combine. ---
        code, after = req_json("GET", f"/api/projects/{pid}/clips",
                               headers={"X-User-Email": "combine@test.com"})
        check("api-clips-unchanged-after-combine",
              len(after["clips"]) == 2
              and after["clips"][0].get("start") == 2
              and after["clips"][1].get("start") == 10, json.dumps(after))

        # --- Combine again, reversed, no title (defaults). ---
        code, cb2 = req_json("POST", f"/api/projects/{pid}/combine",
                             body={"clip_ids": [clip2["id"], clip1["id"]]},
                             headers={"X-User-Email": "combine@test.com"})
        check("api-combine2-202", code == 202, f"{code} {cb2}")
        st = wait_job(cb2["job"]["id"], want_status="done")
        check("api-combine2-done", st.get("status") == "done", json.dumps(st)[:300])
        code, listed2 = req_json("GET", f"/api/projects/{pid}/combined",
                                 headers={"X-User-Email": "combine@test.com"})
        items2 = listed2.get("combined", [])
        check("api-combined-two-listed", len(items2) == 2, json.dumps(listed2))
        newest = items2[0]
        check("api-combined-reversed",
              newest.get("title") == "Combined video"
              and newest.get("clip_ids") == [clip2["id"], clip1["id"]]
              and abs(newest.get("duration_sec", 0) - 13.0) < 1.0, json.dumps(newest))
        # Back to free Starter (the Creator plan was only for this run).
        code, _ = req("POST", "/api/admin/users/combine@test.com/cancel",
                      headers=ADMIN)
        check("api-cancel-to-starter", code == 200, str(code))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(f"\nCombine tests: {passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
