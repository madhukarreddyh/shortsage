"""Glitch hunt (final deep check, 2026-11-26): break the app the way a
real user breaks it — double submits, concurrent actions, boundary
inputs, stale sessions, races — plus the HIDDEN-bug classes the user
asked for: silent failures (success that did nothing), wrong numbers
(usage/minutes/storage that do not match reality), stale state (old
values after a change), swallowed errors (stuck with no error), and
races that leave inconsistent records.

Every probe asserts the AFTER-state from stored data (a GET, the usage
report, or the files on disk), not just the response code.

Stdlib only; starts its own uvicorn on port 8183 with
ADMIN_TOKEN = "test" + "123"
  python tests/test_glitch_hunt.py
Exits 0 only when every check passes. Prints a line per check.
"""
import hashlib
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

PORT = 8183
BASE = f"http://127.0.0.1:{PORT}"
BACKEND = Path(__file__).resolve().parent.parent
ADMIN_TOKEN = "test" + "123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "admin" + "123"

OWNER = "hunt-owner@test.com"
ED = "hunt-editor@test.com"
ED2 = "hunt-editor2@test.com"
VIEWER = "hunt-viewer@test.com"
OUTSIDER = "hunt-outsider@test.com"
VIDEO = "tests/media/test_en.mp4"  # 15.04s, real English speech

DATA_DIR_VARS = [
    "SHORTSAGE_ADMIN_DATA_DIR", "SHORTSAGE_ANALYSIS_DATA_DIR",
    "SHORTSAGE_AUTH_METHODS_DATA_DIR", "SHORTSAGE_BETA_DATA_DIR",
    "SHORTSAGE_BRANDKIT_DATA_DIR", "SHORTSAGE_CAPTION_FONTS_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_EMAIL_DATA_DIR", "SHORTSAGE_EXPIRY_DATA_DIR",
    "SHORTSAGE_FACE_TRACKING_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_JOB_TIMINGS_DATA_DIR", "SHORTSAGE_LIVE_WATCH_DATA_DIR",
    "SHORTSAGE_MAINTENANCE_DATA_DIR", "SHORTSAGE_META_OAUTH_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_PUBLISH_JOBS_DATA_DIR",
    "SHORTSAGE_PUBLISH_SETTINGS_DATA_DIR", "SHORTSAGE_QUOTA_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR", "SHORTSAGE_RATIOS_DATA_DIR",
    "SHORTSAGE_RECOVERY_PIN_DATA_DIR", "SHORTSAGE_REFERRALS_DATA_DIR",
    "SHORTSAGE_SIGNED_URLS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_WORKSPACES_DATA_DIR",
    "SHORTSAGE_YOUTUBE_DATA_DIR", "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_TOPUPS_DATA_DIR",
    "SHORTSAGE_PRO_WAIT_DATA_DIR", "SHORTSAGE_SPEECH_DATA_DIR",
    "SHORTSAGE_THUMBNAILS_DATA_DIR", "SHORTSAGE_PROJECTS_DATA_DIR",
    "SHORTSAGE_CLIPS_DATA_DIR", "SHORTSAGE_COMBINE_DATA_DIR",
]


def _admin_credential_json() -> str:
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            cookie = resp.headers.get("set-cookie") or ""
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


passed = 0
failed = 0
FAILURES: list[str] = []


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        FAILURES.append(name)
        print(f"FAIL {name}" + (f" — {extra}" if extra else ""))


def req(method, path, body=None, headers=None, email=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    r.add_header("X-User-Email", email or OWNER)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:  # noqa: BLE001
        return 0, str(e).encode()


def req_json(method, path, body=None, headers=None, email=None):
    code, raw = req(method, path, body=body, headers=headers, email=email)
    try:
        return code, json.loads(raw or b"{}")
    except json.JSONDecodeError:
        return code, {"_raw": raw[:200].decode("utf-8", "replace")}


def req_bytes(method, path, headers=None, email=None):
    return req(method, path, headers=headers, email=email)


def upload_file(path, plan="creator", email=None, filename=None):
    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        content = f.read()
    ctype = mimetypes.guess_type(path)[0] or "video/mp4"
    fname = filename or os.path.basename(path)
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{fname}\"\r\nContent-Type: {ctype}\r\n\r\n"
    ).encode() + content
    body += f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\n{plan}".encode()
    body += f"\r\n--{boundary}--\r\n".encode()
    r = urllib.request.Request(BASE + "/api/upload", data=body, method="POST")
    r.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    r.add_header("X-User-Email", email or OWNER)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:  # noqa: BLE001
        return 0, {"error": str(e)}


def wait_job(job_id, email=None, want="done", timeout=420):
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        code, body = req_json("GET", f"/api/jobs/{job_id}/progress", email=email)
        if code == 200:
            last = body.get("job") or body
            if last.get("status") == want:
                return last
            if last.get("status") in ("failed", "cancelled"):
                return last
        time.sleep(2)
    return last


def wait_project_ready(project_id, email=None, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, proj = req_json("GET", f"/api/projects/{project_id}", email=email)
        if code == 200 and isinstance(proj, dict) and proj.get("status") == "ready":
            return proj
        time.sleep(2)
    return {}


def analyze(project_id, email=None, quality="standard", language="en"):
    """Analyse with Standard quality + forced English (the hunt tests
    mechanics, not transcription quality — and a forced language
    bypasses the language-confidence guard on every fixture)."""
    return req_json("POST", f"/api/projects/{project_id}/analyze",
                    body={"transcription_quality": quality, "language": language},
                    email=email)


def analyze_and_select(project_id, clips, email=None):
    code, an = analyze(project_id, email=email)
    assert code == 202, f"analyze {code} {an}"
    st = wait_job(an["job"]["id"], email=email)
    assert st.get("status") == "done", f"analysis job {st}"
    code, body = req_json("PATCH", f"/api/projects/{project_id}/highlights",
                          body={"selected": clips}, email=email)
    assert code == 200, f"highlights {code} {body}"
    return body


def render(project_id, email=None, animation=None, timeout=420):
    body: dict = {}
    if animation:
        body["animation"] = animation
    code, rn = req_json("POST", f"/api/projects/{project_id}/render",
                        body=body, email=email)
    assert code == 202, f"render {code} {rn}"
    st = wait_job(rn["job"]["id"], email=email, timeout=timeout)
    assert st.get("status") == "done", f"render job {st}"
    return st


def get_clips(project_id, email=None):
    code, body = req_json("GET", f"/api/projects/{project_id}/clips", email=email)
    assert code == 200, f"clips {code} {body}"
    return body.get("clips") or []


def make_fixture(path: Path, seconds: float, audio: str) -> None:
    """A tiny mp4: testsrc video + the given lavfi audio source."""
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=320x240:rate=2",
        "-f", "lavfi", "-i", audio,
        "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(path),
    ], check=True, timeout=120)


def parse_srt(text: str):
    """(start, end, body) per cue, times in seconds."""
    cues = []
    for block in text.strip().split("\n\n"):
        lines = [ln for ln in block.strip().splitlines() if ln.strip()]
        if len(lines) < 3:
            continue
        m = re.match(r"(\d+):(\d+):(\d+),(\d+) --> (\d+):(\d+):(\d+),(\d+)", lines[1])
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        s = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000.0
        e = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000.0
        cues.append((s, e, "\n".join(lines[2:])))
    return cues


def count_tracebacks(log_path: Path) -> int:
    try:
        return log_path.read_text(errors="replace").count("Traceback (most recent call last)")
    except OSError:
        return -1


def build_env(tmp: Path):
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1")
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        env[var] = ""
    for var in DATA_DIR_VARS:
        env[var] = str(tmp)
    # Base data dir: clips/uploads/thumbnails/analysis/pro-wait all
    # read SHORTSAGE_DATA_DIR (render.py, combine.py, thumbnails.py).
    env["SHORTSAGE_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_CONNECTIONS_DATA_DIR"] = str(tmp / "connections")
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmp / "uploads")
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["APP_URL"] = BASE
    from cryptography.fernet import Fernet
    env["SHORTSAGE_TOKEN_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    return env


def kill_stale_server(port):
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=10).stdout
        for line in out.splitlines():
            if f"127.0.0.1:{port}" in line:
                m = re.search(r"pid=(\d+)", line)
                if m:
                    subprocess.run(["kill", m.group(1)], timeout=10)
    except Exception:
        pass


def start_server(tmp: Path):
    kill_stale_server(PORT)
    env = build_env(tmp)
    os.environ.update({k: v for k, v in env.items()
                       if k.startswith("SHORTSAGE_") or k == "ADMIN_TOKEN"
                       or k.startswith("SUPABASE_") or k == "APP_URL"})
    log_f = open(tmp / "uvicorn.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=str(BACKEND), env=env, stdout=log_f, stderr=subprocess.STDOUT, text=True,
    )
    ok = False
    for _ in range(60):
        if proc.poll() is not None:
            break
        code, _ = req("GET", "/api/health")
        if code == 200 and admin_login():
            ok = True
            break
        time.sleep(0.5)
    return proc, log_f, ok


def set_plan(email, slug):
    code, body = req_json("POST", f"/api/admin/users/{email}/plan",
                          body={"plan_slug": slug, "billing": "monthly"}, headers=ADMIN)
    assert code == 200, f"set plan {slug} for {email}: {code} {body}"


def get_usage(email):
    code, body = req_json("GET", "/api/usage", email=email)
    assert code == 200, f"usage {code} {body}"
    return body


def reset_limits():
    code, _ = req_json("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    assert code == 200, f"rate reset {code}"


def invite_and_accept(ws_id, email, role, owner_email, can_post_social=False):
    """Create an invite in-process (only there does the raw token
    exist) and accept it over HTTP. Returns (status, body)."""
    from app import workspaces as w
    _public, raw = w.create_invite(ws_id, email, role, can_post_social, owner_email)
    return req_json("POST", "/api/workspaces/invites/accept", {"token": raw}, email=email)


def make_workspace(owner_email):
    code, body = req_json("POST", "/api/workspaces",
                          body={"name": "Hunt Team"}, email=owner_email)
    assert code in (200, 201), f"create workspace {code} {body}"
    return (body.get("workspace") or {}).get("id") or body.get("id")


def main():
    tmp = Path(tempfile.mkdtemp(prefix="glitch-hunt-"))
    print(f"== glitch hunt: server on :{PORT}, data {tmp} ==")
    proc, log_f, ok = start_server(tmp)
    try:
        check("server-up", ok)
        if not ok:
            return 1
        reset_limits()
        set_plan(OWNER, "creator")
        # Fixtures.
        sine = tmp / "sine.mp4"
        make_fixture(sine, 10, "sine=frequency=440:duration=10")
        tiny = tmp / "tiny.mp4"
        make_fixture(tiny, 0.2, "sine=frequency=440:duration=0.2")
        empty = tmp / "empty.mp4"
        empty.write_bytes(b"")
        bad = tmp / "bad.mp4"
        bad.write_text("this is not a video at all, just text\n")

        # ---- Base project: upload -> analyse -> 2 clips -> render. ----
        print("== (0) base project ==")
        code, up = upload_file(VIDEO, plan="creator")
        check("base-upload-202", code == 202, f"{code} {up}")
        pid = (up.get("project") or {}).get("id", "")
        check("base-project-ready", bool(wait_project_ready(pid)), pid)
        usage_before = get_usage(OWNER)
        analyze_and_select(pid, [
            {"start": 0, "end": 5, "title": "Hunt clip one"},
            {"start": 5, "end": 10, "title": "Hunt clip two"},
        ])
        st = render(pid, animation="none")
        clips = get_clips(pid)
        done_clips = [c for c in clips if c.get("status") == "done"]
        check("base-two-clips-rendered", len(done_clips) == 2,
              f"{len(done_clips)} of {len(clips)} done")
        clip1, clip2 = done_clips[0], done_clips[1]

        # ---- (1) Double-submit. ----
        print("== (1) double-submit ==")
        reset_limits()  # upload cap is 5/hour/user; the base project already used 1
        # 1a: same file twice, quickly.
        code1, up1 = upload_file(VIDEO, plan="creator")
        code2, up2 = upload_file(VIDEO, plan="creator")
        p1 = (up1.get("project") or {}).get("id", "")
        p2 = (up2.get("project") or {}).get("id", "")
        check("double-upload-both-202", code1 == 202 and code2 == 202,
              f"{code1} {code2}")
        check("double-upload-distinct-projects", bool(p1) and bool(p2) and p1 != p2,
              f"{p1} vs {p2}")
        # 1b: analyse twice, quickly — the running job must be reused.
        code, up3 = upload_file(VIDEO, plan="creator")
        p3 = (up3.get("project") or {}).get("id", "")
        wait_project_ready(p3)
        code_a, an_a = analyze(p3)
        code_b, an_b = analyze(p3)
        job_a = (an_a.get("job") or {}).get("id", "")
        job_b = (an_b.get("job") or {}).get("id", "")
        check("double-analyse-both-202", code_a == 202 and code_b == 202,
              f"{code_a} {code_b}")
        check("double-analyse-same-job", bool(job_a) and job_a == job_b,
              f"{job_a} vs {job_b}")
        st3 = wait_job(job_a)
        check("double-analyse-job-done", st3.get("status") == "done", str(st3)[:200])
        # 1c: save the same clip selection twice. The selection lives
        # in the analysis record (PATCH returns it); clip RECORDS only
        # exist after a render, so GET /clips is [] here by design —
        # the after-state to assert is the saved selection itself.
        sel = [{"start": 0, "end": 5, "title": "Twice saved"}]
        code_c1, saved_c1 = req_json("PATCH", f"/api/projects/{p3}/highlights",
                                     body={"selected": sel})
        code_c2, saved_c2 = req_json("PATCH", f"/api/projects/{p3}/highlights",
                                     body={"selected": sel})
        check("double-save-both-200", code_c1 == 200 and code_c2 == 200,
              f"{code_c1} {code_c2}")
        check("double-save-no-duplicate-clips",
              (saved_c1.get("selected") or []) == (saved_c2.get("selected") or [])
              and len(saved_c1.get("selected") or []) == 1,
              f"{json.dumps(saved_c1.get('selected'))[:200]} vs "
              f"{json.dumps(saved_c2.get('selected'))[:200]}")
        # And the stored analysis reads back the same single selection.
        code, analysis_c = req_json("GET", f"/api/projects/{p3}/analysis")
        check("double-save-stored-selection-is-one",
              code == 200 and len(analysis_c.get("selected") or []) == 1,
              f"{code} {str(analysis_c)[:200]}")
        # 1d: combine twice, quickly — both must end honest.
        code_d1, cb1 = req_json("POST", f"/api/projects/{pid}/combine",
                                body={"clip_ids": [clip1["id"], clip2["id"]],
                                      "title": "Double one"})
        code_d2, cb2 = req_json("POST", f"/api/projects/{pid}/combine",
                                body={"clip_ids": [clip1["id"], clip2["id"]],
                                      "title": "Double two"})
        check("double-combine-both-accepted-or-honest-422",
              (code_d1 == 202 and code_d2 in (202, 422)),
              f"{code_d1} {code_d2} {str(cb2)[:150]}")
        combined_ids = []
        if code_d1 == 202:
            j1 = wait_job((cb1.get("job") or {}).get("id", ""))
            check("double-combine-first-done", j1.get("status") == "done", str(j1)[:200])
        if code_d2 == 202:
            j2 = wait_job((cb2.get("job") or {}).get("id", ""))
            check("double-combine-second-done", j2.get("status") == "done", str(j2)[:200])
        code, comb = req_json("GET", f"/api/projects/{pid}/combined")
        recs = comb.get("combined") or comb.get("videos") or []
        for rec in recs:
            combined_ids.append(rec.get("id"))
        check("double-combine-records-sane", len(recs) >= 1, f"{len(recs)} records")
        # Every combined record must be a real downloadable file.
        comb_ok = True
        for cid in combined_ids:
            c, raw = req_bytes("GET", f"/api/combined/{cid}/download")
            if c != 200 or len(raw) < 1000:
                comb_ok = False
        check("double-combine-all-downloadable", comb_ok, f"ids={combined_ids}")
        # 1e: publish the same clip+platform twice.
        code_e1, pj1 = req_json("POST", f"/api/clips/{clip1['id']}/publish/youtube",
                                body={"title": "Hunt twice"})
        code_e2, pj2 = req_json("POST", f"/api/clips/{clip1['id']}/publish/youtube",
                                body={"title": "Hunt twice"})
        check("double-publish-no-500",
              code_e1 in (200, 201, 409, 422, 501) and code_e2 in (200, 201, 409, 422, 501),
              f"{code_e1} {code_e2}")
        code, jobs = req_json("GET", f"/api/clips/{clip1['id']}/publish-jobs")
        check("double-publish-jobs-listable", code == 200, f"{code} {str(jobs)[:150]}")

        # ---- (2) Concurrent same-user actions. ----
        print("== (2) concurrent same-user ==")
        reset_limits()
        code, up_a = upload_file(VIDEO, plan="creator")
        code, up_b = upload_file(VIDEO, plan="creator")
        pa = (up_a.get("project") or {}).get("id", "")
        pb = (up_b.get("project") or {}).get("id", "")
        wait_project_ready(pa)
        wait_project_ready(pb)
        code_aa, an_aa = analyze(pa)
        code_ab, an_ab = analyze(pb)
        check("concurrent-analyses-both-202", code_aa == 202 and code_ab == 202,
              f"{code_aa} {code_ab}")
        sta = wait_job((an_aa.get("job") or {}).get("id", ""), timeout=500)
        stb = wait_job((an_ab.get("job") or {}).get("id", ""), timeout=500)
        check("concurrent-analyses-both-done",
              sta.get("status") == "done" and stb.get("status") == "done",
              f"A={sta.get('status')} B={stb.get('status')}")
        # Upload while a render runs.
        code, rn = req_json("POST", f"/api/projects/{pa}/render", body={})
        render_job = (rn.get("job") or {}).get("id", "")
        check("render-starts-202", code == 202, f"{code} {rn}")
        code_u, up_u = upload_file(VIDEO, plan="creator")
        check("upload-during-render-202", code_u == 202, f"{code_u} {up_u}")
        st_r = wait_job(render_job, timeout=500)
        check("render-during-upload-done", st_r.get("status") == "done", str(st_r)[:200])

        # ---- (3) Boundary inputs. ----
        print("== (3) boundary inputs ==")
        reset_limits()
        # 3a: empty file.
        code, up_e = upload_file(str(empty), plan="creator")
        check("empty-file-not-202", code != 202, f"{code} {str(up_e)[:150]}")
        check("empty-file-honest-4xx", 400 <= code < 500, f"{code}")
        # 3b: a 0.2s video — upload then analyse must end in a terminal state.
        code, up_t = upload_file(str(tiny), plan="creator")
        check("tiny-video-upload-honest", code in (202, 422), f"{code} {str(up_t)[:150]}")
        if code == 202:
            pt = (up_t.get("project") or {}).get("id", "")
            wait_project_ready(pt, timeout=60)
            code, an_t = analyze(pt)
            if code == 202:
                st_t = wait_job((an_t.get("job") or {}).get("id", ""), timeout=300)
                check("tiny-video-analyse-terminal",
                      st_t.get("status") in ("done", "failed", "cancelled"),
                      f"status={st_t.get('status')}")
        # 3c/3d: clip end past the video end, and a 0.2s clip. An end
        # past the video is CLAMPED to the real duration
        # (ai_providers.validate_highlights: start/end are min'd into
        # [0, duration]) — 200, not 422. The `clamped` flag means
        # something else: shortened to fit the project's MAX clip
        # length only. So the duration clamp asserts end == 15.04
        # here; the max-length clamp is probed below (3h) on a 75 s
        # video, where the 60 s max can actually bind.
        code, body = req_json("PATCH", f"/api/projects/{pid}/highlights",
                              body={"selected": [{"start": 0, "end": 999, "title": "Too long"}]})
        saved = (body.get("selected") or [{}])[0]
        check("clip-end-past-video-clamped",
              code == 200 and abs(float(saved.get("end") or 0) - 15.04) < 0.01,
              f"{code} {str(body)[:200]}")
        code, body = req_json("PATCH", f"/api/projects/{pid}/highlights",
                              body={"selected": [{"start": 1, "end": 1.2, "title": "Too short"}]})
        check("clip-too-short-422", code == 422, f"{code} {str(body)[:150]}")
        # Restore the good selection (later sections need the clips).
        # No re-analysis: a rendered project refuses analyze with an
        # honest 422 (analysis.py:158 — only ready/analysed may be
        # analysed), and the analysis already exists, so just re-save
        # the selection.
        code, _ = req_json("PATCH", f"/api/projects/{pid}/highlights",
                           body={"selected": [
                               {"start": 0, "end": 5, "title": "Hunt clip one"},
                               {"start": 5, "end": 10, "title": "Hunt clip two"}]})
        check("restore-good-selection-200", code == 200, f"{code}")
        # 3e: weird filenames.
        for fname in ("my video (test).mp4", "వీడియో.mp4", "a" * 180 + ".mp4"):
            code, up_w = upload_file(VIDEO, plan="creator", filename=fname)
            pw = (up_w.get("project") or {}).get("id", "")
            check(f"weird-filename-202 {fname[:20]}", code == 202, f"{code} {str(up_w)[:150]}")
            if code == 202:
                code_g, proj = req_json("GET", f"/api/projects/{pw}")
                check(f"weird-filename-project-readable {fname[:20]}",
                      code_g == 200 and bool(proj.get("name") or proj.get("video_name")),
                      f"{code_g} {str(proj)[:150]}")
        # 3f: speechless video — analyse must FAIL HONESTLY, not stall.
        # (Reset first: section 3 already used 5 OWNER uploads —
        # empty, tiny, 3 weird names — and the cap is 5/hour/user.)
        reset_limits()
        code, up_s = upload_file(str(sine), plan="creator")
        ps = (up_s.get("project") or {}).get("id", "")
        check("speechless-upload-202", code == 202, f"{code} {str(up_s)[:150]}")
        wait_project_ready(ps)
        code, an_s = req_json("POST", f"/api/projects/{ps}/analyze",
                              body={"transcription_quality": "standard"})
        check("speechless-analyse-202", code == 202, f"{code} {str(an_s)[:150]}")
        st_s = wait_job((an_s.get("job") or {}).get("id", ""), timeout=300)
        check("speechless-analyse-fails-honestly",
              st_s.get("status") == "failed" and bool(st_s.get("error") or st_s.get("message")),
              f"status={st_s.get('status')} error={str(st_s.get('error') or st_s.get('message'))[:150]}")
        code, proj_s = req_json("GET", f"/api/projects/{ps}")
        check("speechless-project-still-ready",
              code == 200 and isinstance(proj_s, dict) and proj_s.get("status") == "ready",
              f"{code} {proj_s.get('status') if isinstance(proj_s, dict) else type(proj_s).__name__}")
        code, rn_s = req_json("POST", f"/api/projects/{ps}/render", body={})
        check("speechless-render-422-no-transcript", code == 422, f"{code} {str(rn_s)[:150]}")
        # 3g: corrupt file (text renamed .mp4). The upload ACCEPTS it
        # (202) and validates async — the honest outcome is the
        # project ending "failed", never "ready".
        reset_limits()
        code, up_bad = upload_file(str(bad), plan="creator")
        check("corrupt-file-accepted-202", code == 202, f"{code} {str(up_bad)[:150]}")
        if code == 202:
            pbad = (up_bad.get("project") or {}).get("id", "")
            st_bad = wait_project_ready(pbad, timeout=60)
            check("corrupt-file-project-never-ready", not st_bad, f"ready={bool(st_bad)}")
            code_b, proj_bad = req_json("GET", f"/api/projects/{pbad}")
            check("corrupt-file-ends-failed",
                  code_b == 200 and isinstance(proj_bad, dict)
                  and proj_bad.get("status") == "failed",
                  f"{code_b} {proj_bad.get('status') if isinstance(proj_bad, dict) else type(proj_bad).__name__}")
        # 3h: the max-length clamp needs a video longer than the 60 s
        # max clip length (test_en.mp4 is 15.04 s, so the duration
        # clamp always wins there). A 75 s concat of the same speech:
        # 0→75 must come back end 60.0, clamped True.
        reset_limits()
        long75 = tmp / "long75.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-i", VIDEO, "-i", VIDEO, "-i", VIDEO, "-i", VIDEO, "-i", VIDEO,
            "-filter_complex",
            "[0:v][0:a][1:v][1:a][2:v][2:a][3:v][3:a][4:v][4:a]"
            "concat=n=5:v=1:a=1[v][a]",
            "-map", "[v]", "-map", "[a]", str(long75),
        ], check=True, timeout=180)
        code, up_l = upload_file(str(long75), plan="creator")
        pl = (up_l.get("project") or {}).get("id", "")
        check("long-video-upload-202", code == 202, f"{code} {str(up_l)[:150]}")
        if code == 202:
            wait_project_ready(pl)
            code, an_l = analyze(pl)
            st_l = wait_job((an_l.get("job") or {}).get("id", ""), timeout=420)
            check("long-video-analyse-done", st_l.get("status") == "done", str(st_l)[:200])
            code, body = req_json("PATCH", f"/api/projects/{pl}/highlights",
                                  body={"selected": [{"start": 0, "end": 75, "title": "Long one"}]})
            saved = (body.get("selected") or [{}])[0]
            check("clip-longer-than-max-clamped",
                  code == 200 and abs(float(saved.get("end") or 0) - 60.0) < 0.01
                  and saved.get("clamped") is True,
                  f"{code} {str(body)[:200]}")

        # ---- (4) Stale sessions / role edges. ----
        print("== (4) stale sessions / role edges ==")
        reset_limits()
        # Invite accept requires a verified email when verification
        # is on; this fresh test server defaults it ON, and the hunt
        # users never register — same as test_workspaces.py:298, turn
        # it off in-process for this server.
        from app import auth_methods as auth_methods_mod
        auth_methods_mod.update_methods(email_verification_enabled=False)
        # Studio Pro for the owner here: Creator seats (2) would not
        # fit owner + editor + viewer; Studio Pro seats (5) do.
        set_plan(OWNER, "studio-pro")
        ws_id = make_workspace(OWNER)
        check("ws-created", bool(ws_id), str(ws_id))
        code, _ = invite_and_accept(ws_id, ED, "editor", OWNER, can_post_social=True)
        check("ws-editor-invited-accepted", code == 200, f"{code}")
        code, _ = invite_and_accept(ws_id, VIEWER, "viewer", OWNER)
        check("ws-viewer-invited-accepted", code == 200, f"{code}")
        # Upload a project INTO the workspace.
        code, up_ws = upload_file(VIDEO, plan="creator", email=OWNER)
        check("ws-upload-202", code == 202, f"{code} {str(up_ws)[:150]}")
        # A workspace project is made by uploading with workspace_id;
        # do it through the multipart form directly.
        boundary = uuid.uuid4().hex
        with open(VIDEO, "rb") as f:
            content = f.read()
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"ws-video.mp4\"\r\nContent-Type: video/mp4\r\n\r\n"
        ).encode() + content
        body += (f"\r\n--{boundary}\r\nContent-Disposition: form-data; "
                 f"name=\"plan_slug\"\r\n\r\ncreator").encode()
        body += (f"\r\n--{boundary}\r\nContent-Disposition: form-data; "
                 f"name=\"workspace_id\"\r\n\r\n{ws_id}").encode()
        body += f"\r\n--{boundary}--\r\n".encode()
        r = urllib.request.Request(BASE + "/api/upload", data=body, method="POST")
        r.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
        r.add_header("X-User-Email", OWNER)
        try:
            with urllib.request.urlopen(r, timeout=120) as resp:
                code_ws, up_ws2 = resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            code_ws, up_ws2 = e.code, json.loads(e.read() or b"{}")
        check("ws-upload-with-workspace-id-202", code_ws == 202,
              f"{code_ws} {str(up_ws2)[:200]}")
        ws_pid = (up_ws2.get("project") or {}).get("id", "")
        if code_ws == 202:
            wait_project_ready(ws_pid, email=OWNER)
            analyze_and_select(ws_pid, [
                {"start": 0, "end": 5, "title": "WS clip one"},
                {"start": 5, "end": 10, "title": "WS clip two"},
            ], email=OWNER)
            render(ws_pid, email=OWNER)
            ws_clips = get_clips(ws_pid, email=OWNER)
            ws_clip = next((c for c in ws_clips if c.get("status") == "done"), None)
            check("ws-project-has-rendered-clip", bool(ws_clip), str(ws_clips)[:200])
            # Viewer calling editor-only APIs directly.
            code, body = req_json("PATCH", f"/api/projects/{ws_pid}/highlights",
                                  body={"selected": [{"start": 0, "end": 5, "title": "Viewer edit"}]},
                                  email=VIEWER)
            check("viewer-cannot-edit-highlights", code == 403, f"{code} {str(body)[:150]}")
            code, body = req_json("POST", f"/api/clips/{ws_clip['id']}/publish/youtube",
                                  body={"title": "Viewer publish"}, email=VIEWER)
            check("viewer-cannot-publish", code == 403, f"{code} {str(body)[:150]}")
            # Editor CAN edit but cannot publish without a connection —
            # the answer must not be 403 (role), it must be an honest 422.
            code, body = req_json("PATCH", f"/api/projects/{ws_pid}/highlights",
                                  body={"selected": [{"start": 0, "end": 5, "title": "Editor edit"}]},
                                  email=ED)
            check("editor-can-edit-highlights", code == 200, f"{code} {str(body)[:150]}")
            code, body = req_json("POST", f"/api/clips/{ws_clip['id']}/publish/youtube",
                                  body={"title": "Editor publish"}, email=ED)
            check("editor-publish-not-403", code != 403, f"{code} {str(body)[:150]}")
            # A second editor WITHOUT the social-posting permission:
            # the 403 must name the missing permission, not the role.
            code, _ = invite_and_accept(ws_id, ED2, "editor", OWNER)
            check("ws-editor2-invited-accepted", code == 200, f"{code}")
            code, body = req_json("POST", f"/api/clips/{ws_clip['id']}/publish/youtube",
                                  body={"title": "Editor2 publish"}, email=ED2)
            check("editor-without-permission-publish-403",
                  code == 403 and "not enabled for you" in str(body.get("detail") or ""),
                  f"{code} {str(body)[:150]}")
            # Outsider gets 404 (never learns the project exists).
            code, _ = req_json("GET", f"/api/projects/{ws_pid}", email=OUTSIDER)
            check("outsider-project-404", code == 404, f"{code}")
            # Expired invite, used twice: expire it in the store, then accept.
            from app import workspaces as w2
            _pub, raw_exp = w2.create_invite(ws_id, "hunt-expired@test.com", "viewer", False, OWNER)
            inv_path = tmp / "workspace_invites.json"
            inv_data = json.loads(inv_path.read_text())
            for inv in inv_data.get("invites", []):
                if inv.get("email") == "hunt-expired@test.com":
                    inv["expires_at"] = "2020-01-01T00:00:00+00:00"
            inv_path.write_text(json.dumps(inv_data))
            code1, b1 = req_json("POST", "/api/workspaces/invites/accept",
                                 {"token": raw_exp}, email="hunt-expired@test.com")
            code2, b2 = req_json("POST", "/api/workspaces/invites/accept",
                                 {"token": raw_exp}, email="hunt-expired@test.com")
            check("expired-invite-first-rejected", code1 == 410,
                  f"{code1} {str(b1)[:150]}")
            check("expired-invite-second-rejected", code2 == 410,
                  f"{code2} {str(b2)[:150]}")
            code, members = req_json("GET", f"/api/workspaces/{ws_id}/members", email=OWNER)
            member_emails = [m.get("email") for m in (members.get("members") or [])]
            check("expired-invite-added-nobody", "hunt-expired@test.com" not in member_emails,
                  str(member_emails))
            # Revoked share link, used after revoke.
            code, link = req_json("POST", f"/api/workspaces/{ws_id}/projects/{ws_pid}/share-links",
                                  body={"expires_in_days": 7}, email=OWNER)
            share = link.get("share_link") or {}
            link_id = share.get("id", "")
            token = (link.get("url") or "").rsplit("/share/", 1)[-1]
            check("share-link-created", code == 201 and bool(token), f"{code} {str(link)[:150]}")
            code, _ = req_bytes("GET", f"/api/share/{token}")
            check("share-link-works-before-revoke", code == 200, f"{code}")
            code, _ = req_json("POST", f"/api/workspaces/{ws_id}/share-links/{link_id}/revoke",
                               body={}, email=OWNER)
            check("share-link-revoked", code == 200, f"{code}")
            code1, _ = req_bytes("GET", f"/api/share/{token}")
            code2, _ = req_bytes("GET", f"/api/share/{token}")
            check("revoked-share-link-first-410-or-404", code1 in (404, 410), f"{code1}")
            check("revoked-share-link-second-410-or-404", code2 in (404, 410), f"{code2}")
            # Deleted workspace: list, get, and upload into it.
            # (DELETE needs {"confirm": true} — without it the API
            # honestly 422s, "Deleting a workspace is permanent".)
            code, _ = req_json("DELETE", f"/api/workspaces/{ws_id}",
                               body={"confirm": True}, email=OWNER)
            check("ws-deleted", code in (200, 204), f"{code}")
            code, lst = req_json("GET", "/api/workspaces", email=OWNER)
            listed = [w.get("id") for w in (lst.get("workspaces") or [])]
            check("deleted-ws-not-listed", ws_id not in listed, str(listed))
            code, _ = req_json("GET", f"/api/workspaces/{ws_id}", email=OWNER)
            check("deleted-ws-get-404", code == 404, f"{code}")
            body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                    f"filename=\"dead-ws.mp4\"\r\nContent-Type: video/mp4\r\n\r\n").encode() + content
            body += (f"\r\n--{boundary}\r\nContent-Disposition: form-data; "
                     f"name=\"plan_slug\"\r\n\r\ncreator").encode()
            body += (f"\r\n--{boundary}\r\nContent-Disposition: form-data; "
                     f"name=\"workspace_id\"\r\n\r\n{ws_id}").encode()
            body += f"\r\n--{boundary}--\r\n".encode()
            r = urllib.request.Request(BASE + "/api/upload", data=body, method="POST")
            r.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
            r.add_header("X-User-Email", OWNER)
            try:
                with urllib.request.urlopen(r, timeout=120) as resp:
                    code_dead, _ = resp.status, resp.read()
            except urllib.error.HTTPError as e:
                code_dead = e.code
            check("upload-into-deleted-ws-clean-4xx", 400 <= code_dead < 500,
                  f"{code_dead}")

        # ---- (5) Races + HIDDEN bugs: silent failures, wrong numbers,
        # ---- stale state, swallowed errors. ----
        print("== (5) races + hidden bugs ==")
        reset_limits()
        tb_before = count_tracebacks(tmp / "uvicorn.log")
        # 5a: delete a project while its render is running.
        code, up_r = upload_file(VIDEO, plan="creator")
        pr = (up_r.get("project") or {}).get("id", "")
        wait_project_ready(pr)
        analyze_and_select(pr, [{"start": 0, "end": 5, "title": "Race clip"}])
        code, rn = req_json("POST", f"/api/projects/{pr}/render", body={})
        rjob = (rn.get("job") or {}).get("id", "")
        time.sleep(1)
        code_del, _ = req_json("DELETE", f"/api/projects/{pr}")
        if code_del in (200, 204):
            st_r = wait_job(rjob, timeout=300)
            check("delete-mid-render-job-not-done",
                  st_r.get("status") in ("failed", "cancelled"),
                  f"status={st_r.get('status')}")
            code_c, _ = req_json("GET", f"/api/projects/{pr}/clips")
            check("delete-mid-render-project-gone", code_c == 404, f"{code_c}")
            check("delete-mid-render-no-new-traceback",
                  count_tracebacks(tmp / "uvicorn.log") == tb_before,
                  f"before={tb_before} after={count_tracebacks(tmp / 'uvicorn.log')}")
        else:
            check("delete-mid-render-honest-refusal", code_del in (409, 422),
                  f"{code_del}")
            st_r = wait_job(rjob, timeout=300)
            check("delete-refused-render-completes", st_r.get("status") == "done",
                  f"status={st_r.get('status')}")
        # 5b: silent failure — publish with no connection must fail
        # honestly and post NOTHING (no phantom post, no stuck queue).
        # The endpoint refuses at creation with 501 naming Settings
        # (same as test_phase2's publish-no-connection-501) — no job
        # is created at all, so there is nothing to wait on.
        code, pj = req_json("POST", f"/api/clips/{clip1['id']}/publish/youtube",
                            body={"title": "Hunt no-connection"})
        job_id = (pj.get("job") or {}).get("id", "")
        check("publish-no-connection-accepted-or-honest",
              code in (200, 201, 202, 422, 501), f"{code} {str(pj)[:150]}")
        if job_id:
            st_p = wait_job(job_id, timeout=120)
            check("publish-no-connection-terminal",
                  st_p.get("status") in ("done", "failed", "cancelled"),
                  f"status={st_p.get('status')}")
            check("publish-no-connection-failed-honestly",
                  st_p.get("status") == "failed" and bool(st_p.get("error") or st_p.get("message")),
                  f"status={st_p.get('status')} error={str(st_p.get('error') or st_p.get('message'))[:150]}")
        else:
            check("publish-no-connection-no-phantom-job", code == 501,
                  f"{code} {str(pj)[:150]}")
        code, jobs = req_json("GET", f"/api/clips/{clip1['id']}/publish-jobs")
        published = [j for j in (jobs.get("jobs") or []) if j.get("status") == "published"]
        check("publish-no-connection-posted-nothing", len(published) == 0,
              f"{len(published)} published")
        # 5c: wrong numbers — usage after one analyse must be exactly
        # 0.25 min (15.04s), in the API AND in the stored ledger.
        set_plan("hunt-numbers@test.com", "creator")
        u0 = get_usage("hunt-numbers@test.com")
        check("numbers-usage-starts-zero", u0.get("weekly", {}).get("used") in (0, 0.0),
              str(u0.get("weekly")))
        s0 = u0.get("storage", {}).get("used_bytes", 0)
        code, up_n = upload_file(VIDEO, plan="creator", email="hunt-numbers@test.com")
        pn = (up_n.get("project") or {}).get("id", "")
        wait_project_ready(pn, email="hunt-numbers@test.com")
        code, an_n = analyze(pn, email="hunt-numbers@test.com")
        st_n = wait_job((an_n.get("job") or {}).get("id", ""), email="hunt-numbers@test.com")
        check("numbers-analyse-done", st_n.get("status") == "done", str(st_n)[:150])
        u1 = get_usage("hunt-numbers@test.com")
        used = u1.get("weekly", {}).get("used")
        check("numbers-usage-exactly-0.25", abs(float(used or 0) - 0.25) < 0.001,
              f"used={used}")
        ledger = tmp / "usage_ledger.json"
        ledger_ok = False
        if ledger.exists():
            try:
                ledger_data = json.loads(ledger.read_text())
            except json.JSONDecodeError:
                ledger_data = {}
            for rec in ledger_data.get("rows", []):
                if (rec.get("user_id") == "hunt-numbers@test.com"
                        and abs(float(rec.get("minutes", 0)) - 0.25) < 0.001):
                    ledger_ok = True
        check("numbers-ledger-matches-0.25", ledger_ok,
              "no 0.25 entry for hunt-numbers in usage_ledger.json" if ledger.exists() else "ledger missing")
        code, rep = req_json("GET", "/api/admin/usage/report?user_id=hunt-numbers@test.com",
                             headers=ADMIN)
        rows = rep.get("rows") or []
        check("numbers-admin-report-matches",
              any(abs(float(r.get("minutes_used", 0)) - 0.25) < 0.001 for r in rows),
              str(rows)[:200])
        # 5d: wrong numbers — storage rises on upload and falls back
        # to exactly the old value on delete, and the files are gone.
        # (s0 was captured before the upload, above.)
        s1 = get_usage("hunt-numbers@test.com").get("storage", {}).get("used_bytes", 0)
        check("numbers-storage-after-upload-grew", s1 > s0, f"{s0} -> {s1}")
        code, _ = req_json("DELETE", f"/api/projects/{pn}", email="hunt-numbers@test.com")
        check("numbers-delete-200", code in (200, 204), f"{code}")
        s2 = get_usage("hunt-numbers@test.com").get("storage", {}).get("used_bytes", 0)
        check("numbers-storage-back-to-zero", s2 == s0, f"{s0} -> {s1} -> {s2}")
        leftovers = [p for p in (tmp / "uploads").rglob("*") if pn in p.name] if (tmp / "uploads").exists() else []
        leftovers += [p for p in (tmp / "clips").rglob("*") if pn in p.name] if (tmp / "clips").exists() else []
        check("numbers-no-files-left-on-disk", len(leftovers) == 0, str(leftovers[:3]))
        # 5e: stale state — downgrade keeps the highest limit held
        # that week BY DESIGN; the plan itself must read starter.
        set_plan("hunt-stale@test.com", "creator")
        u_creator = get_usage("hunt-stale@test.com")
        check("stale-creator-limit-90", u_creator.get("weekly", {}).get("limit") == 90,
              str(u_creator.get("weekly")))
        set_plan("hunt-stale@test.com", "starter")
        u_starter = get_usage("hunt-stale@test.com")
        check("stale-downgrade-keeps-highest-limit-90",
              u_starter.get("weekly", {}).get("limit") == 90,
              f"limit={u_starter.get('weekly', {}).get('limit')}")
        code, up_st = upload_file(VIDEO, plan="starter", email="hunt-stale@test.com")
        pst = (up_st.get("project") or {}).get("id", "")
        check("stale-downgraded-upload-202", code == 202, f"{code} {str(up_st)[:150]}")
        if code == 202:
            wait_project_ready(pst, email="hunt-stale@test.com")
            code, an_st = analyze(pst, email="hunt-stale@test.com")
            check("stale-downgraded-user-not-blocked-at-20", code == 202,
                  f"{code} {str(an_st)[:150]}")
        # 5f: stale state — flip the pro_wait flag off, then a Pro
        # analyse must fall back silently (no wait); flip it back on.
        # (A fresh project: the base project is rendered, and a
        # rendered project honestly refuses re-analysis.)
        code, _ = req_json("PATCH", "/api/admin/flags", body={"flags": {"pro_wait": False}},
                           headers=ADMIN)
        check("flag-pro-wait-off", code == 200, f"{code}")
        code, up_f = upload_file(VIDEO, plan="creator")
        pf = (up_f.get("project") or {}).get("id", "")
        check("flag-off-upload-202", code == 202, f"{code} {str(up_f)[:150]}")
        wait_project_ready(pf)
        code, an_f = req_json("POST", f"/api/projects/{pf}/analyze",
                              body={"transcription_quality": "pro", "language": "en"})
        check("flag-off-pro-analyse-202", code == 202, f"{code} {str(an_f)[:150]}")
        if code == 202:
            st_f = wait_job((an_f.get("job") or {}).get("id", ""), timeout=300)
            check("flag-off-pro-falls-back-no-wait", st_f.get("status") == "done",
                  f"status={st_f.get('status')}")
        code, _ = req_json("PATCH", "/api/admin/flags", body={"flags": {"pro_wait": True}},
                           headers=ADMIN)
        check("flag-pro-wait-back-on", code == 200, f"{code}")

        # ---- (6) Known weak spots. ----
        print("== (6) known weak spots ==")
        reset_limits()
        # 6a: pro-wait transitions.
        set_plan("hunt-wait@test.com", "creator")
        code, up_w = upload_file(VIDEO, plan="creator", email="hunt-wait@test.com")
        pw = (up_w.get("project") or {}).get("id", "")
        wait_project_ready(pw, email="hunt-wait@test.com")
        code, an_w = req_json("POST", f"/api/projects/{pw}/analyze",
                              body={"transcription_quality": "pro", "language": "en"},
                              email="hunt-wait@test.com")
        wjob = (an_w.get("job") or {}).get("id", "")
        check("prowait-analyse-202", code == 202, f"{code} {str(an_w)[:150]}")
        # The job must enter waiting_for_pro (no Scribe key on this server).
        waited = False
        for _ in range(60):
            st_w = wait_job(wjob, email="hunt-wait@test.com", timeout=5)
            if st_w.get("status") == "waiting_for_pro":
                waited = True
                break
            if st_w.get("status") in ("done", "failed"):
                break
            time.sleep(2)
        check("prowait-job-enters-waiting", waited, f"status={st_w.get('status')}")
        code, bs = req_json("GET", f"/api/projects/{pw}/bootstrap", email="hunt-wait@test.com")
        check("prowait-bootstrap-shows-wait-not-queued",
              code == 200 and bs.get("pro_wait") is not None,
              f"{code} pro_wait={str(bs.get('pro_wait'))[:150]}")
        code_c1, _ = req_json("POST", f"/api/projects/{pw}/pro-wait/check",
                              body={}, email="hunt-wait@test.com")
        code_c2, b_c2 = req_json("POST", f"/api/projects/{pw}/pro-wait/check",
                                 body={}, email="hunt-wait@test.com")
        check("prowait-check-first-ok", code_c1 in (200, 202, 429), f"{code_c1}")
        check("prowait-check-second-throttled", code_c2 == 429 or "throttl" in json.dumps(b_c2).lower(),
              f"{code_c2} {str(b_c2)[:150]}")
        code, _ = req_json("POST", f"/api/projects/{pw}/pro-wait/use-lite",
                           body={}, email="hunt-wait@test.com")
        check("prowait-use-lite-200", code == 200, f"{code}")
        st_w2 = wait_job(wjob, email="hunt-wait@test.com", timeout=300)
        check("prowait-use-lite-completes", st_w2.get("status") == "done",
              f"status={st_w2.get('status')}")
        code, _ = req_json("POST", f"/api/projects/{pw}/pro-wait/use-lite",
                           body={}, email="hunt-wait@test.com")
        check("prowait-use-lite-again-409", code == 409, f"{code}")
        code, _ = req_json("POST", f"/api/projects/{pw}/pro-wait/cancel",
                           body={}, email="hunt-wait@test.com")
        check("prowait-cancel-after-use-lite-409", code == 409, f"{code}")
        # Second waiting job: cancel, then cancel again, then use-lite.
        code, up_w2 = upload_file(VIDEO, plan="creator", email="hunt-wait@test.com")
        pw2 = (up_w2.get("project") or {}).get("id", "")
        wait_project_ready(pw2, email="hunt-wait@test.com")
        code, an_w2 = req_json("POST", f"/api/projects/{pw2}/analyze",
                               body={"transcription_quality": "pro", "language": "en"},
                               email="hunt-wait@test.com")
        wjob2 = (an_w2.get("job") or {}).get("id", "")
        for _ in range(60):
            st_w3 = wait_job(wjob2, email="hunt-wait@test.com", timeout=5)
            if st_w3.get("status") == "waiting_for_pro":
                break
            if st_w3.get("status") in ("done", "failed"):
                break
            time.sleep(2)
        check("prowait-second-job-waits", st_w3.get("status") == "waiting_for_pro",
              f"status={st_w3.get('status')}")
        code, _ = req_json("POST", f"/api/projects/{pw2}/pro-wait/cancel",
                           body={}, email="hunt-wait@test.com")
        check("prowait-cancel-200", code == 200, f"{code}")
        st_w4 = wait_job(wjob2, email="hunt-wait@test.com", timeout=60)
        check("prowait-cancel-terminal", st_w4.get("status") in ("cancelled", "failed"),
              f"status={st_w4.get('status')}")
        code, _ = req_json("POST", f"/api/projects/{pw2}/pro-wait/cancel",
                           body={}, email="hunt-wait@test.com")
        check("prowait-cancel-again-409", code == 409, f"{code}")
        code, _ = req_json("POST", f"/api/projects/{pw2}/pro-wait/use-lite",
                           body={}, email="hunt-wait@test.com")
        check("prowait-use-lite-after-cancel-409", code == 409, f"{code}")
        # 6b: re-render REPLACES, and the thumbnail cache follows the
        # FILE. A re-render mints fresh clip ids (render.py) — the old
        # clip's file never changes, so its thumbnail correctly stays
        # the same. The real bug the hunt found (fixed in render.py):
        # re-rendering APPENDED duplicates instead of replacing them.
        # The true in-place replacement is TRIM (same clip id, file
        # rewritten): the thumbnail must regenerate then.
        code, th1_raw = req_bytes("GET", f"/api/clips/{clip1['id']}/thumbnail")
        h1 = hashlib.sha256(th1_raw).hexdigest() if code == 200 else ""
        check("thumb-first-200", code == 200 and len(th1_raw) > 500,
              f"{code} bytes={len(th1_raw)}")
        old_ids = {clip1["id"], clip2["id"]}
        render(pid, animation="zoom_in")
        clips_after = get_clips(pid)
        new_ids = {c.get("id") for c in clips_after}
        check("rerender-replaces-not-duplicates",
              len(clips_after) == 2 and not (old_ids & new_ids)
              and all(c.get("animation") == "zoom_in" for c in clips_after),
              f"{len(clips_after)} clips: "
              f"{[(c.get('id', '')[:12], c.get('animation')) for c in clips_after]}")
        new_clip1 = next(c for c in clips_after if c.get("title") == "Hunt clip one")
        code, thn_raw = req_bytes("GET", f"/api/clips/{new_clip1['id']}/thumbnail")
        hn = hashlib.sha256(thn_raw).hexdigest() if code == 200 else ""
        check("thumb-new-clip-200", code == 200 and len(thn_raw) > 500,
              f"{code} bytes={len(thn_raw)}")
        code, dl1_raw = req_bytes("GET", f"/api/clips/{new_clip1['id']}/download")
        f1 = hashlib.sha256(dl1_raw).hexdigest() if code == 200 else ""
        code, tr = req_json("POST", f"/api/clips/{new_clip1['id']}/trim",
                            body={"start": 1, "end": 5})
        check("trim-queued-202", code == 202, f"{code} {str(tr)[:150]}")
        if code == 202:
            st_tr = wait_job((tr.get("job") or {}).get("id", ""), timeout=300)
            check("trim-done", st_tr.get("status") == "done", str(st_tr)[:200])
            code, dl2_raw = req_bytes("GET", f"/api/clips/{new_clip1['id']}/download")
            f2 = hashlib.sha256(dl2_raw).hexdigest() if code == 200 else ""
            check("trim-file-changed", bool(f1) and bool(f2) and f1 != f2,
                  f"f1={f1[:12]} f2={f2[:12]}")
            code, th2_raw = req_bytes("GET", f"/api/clips/{new_clip1['id']}/thumbnail")
            h2 = hashlib.sha256(th2_raw).hexdigest() if code == 200 else ""
            check("thumb-regenerated-after-trim", bool(hn) and bool(h2) and hn != h2,
                  f"h1={hn[:12]} h2={h2[:12]}")
        # 6c: combined SRT — no duplicated boundary cue.
        code, comb = req_json("GET", f"/api/projects/{pid}/combined")
        recs = comb.get("combined") or comb.get("videos") or []
        check("combined-list-nonempty", len(recs) >= 1, f"{len(recs)}")
        srt_ok = True
        srt_note = ""
        for rec in recs:
            cid = rec.get("id")
            code_s, srt_raw = req_bytes("GET", f"/api/combined/{cid}/srt")
            if code_s != 200:
                srt_ok = False
                srt_note = f"combined {cid} srt {code_s}"
                break
            cues = parse_srt(srt_raw.decode("utf-8", "replace"))
            seen = set()
            prev_end = -1.0
            for s, e, text in cues:
                key = (round(s, 3), text.strip())
                if key in seen:
                    srt_ok = False
                    srt_note = f"duplicate cue at {s:.3f} {text.strip()[:40]!r} in {cid}"
                    break
                seen.add(key)
                if s < prev_end - 0.001:
                    srt_ok = False
                    srt_note = f"overlapping cue at {s:.3f} after end {prev_end:.3f} in {cid}"
                    break
                prev_end = max(prev_end, e)
            if not srt_ok:
                break
        check("combined-srt-no-duplicate-boundary-cue", srt_ok, srt_note)
        # 6d: combined video is a real file with sane duration.
        for rec in recs:
            cid = rec.get("id")
            code, raw = req_bytes("GET", f"/api/combined/{cid}/download")
            check(f"combined-download-real {cid[:8]}", code == 200 and len(raw) > 5000,
                  f"{code} bytes={len(raw)}")
        # 6e: no new tracebacks anywhere in the server log.
        check("no-new-tracebacks-in-server-log",
              count_tracebacks(tmp / "uvicorn.log") == tb_before,
              f"before={tb_before} after={count_tracebacks(tmp / 'uvicorn.log')}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_f.close()

    print(f"\nGlitch hunt: {passed} passed, {failed} failed")
    if FAILURES:
        print("Failures: " + ", ".join(FAILURES))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
