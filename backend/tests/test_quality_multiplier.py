"""Quality multiplier + real 4K tests (user orders 2026-11-23).
Stdlib only; starts its own uvicorn on port 8170 with
ADMIN_TOKEN=(test token, see ADMIN below)  python tests/test_quality_multiplier.py
Exits 0 only when every check passes. Prints a line per check.

Proves:
- multiplier table (720p/1080p 1x, 2K 1.5x, 4K 2x, unknown 1x),
  from the plan quality string and from the ACTUAL output dims;
- real 4K rule: output = min(source, plan cap), never upscaled;
- "True 4K" label only for a real 4K source on a 4K plan;
- render/trim/combine estimates show the MULTIPLIED minutes and the
  ledger records the multiplier; reserve and settle agree (no
  undercharge); a failed render releases the full multiplied hold;
- an admin changing a plan's quality changes the multiplier;
- the quality notice (source + output + effective minutes) is present
  in upload / project / analysis / render responses.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

PORT = 8170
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
USER = "test@shortsage.dev"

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


def req(method, path, body=None, headers=None, email=USER):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if email is not None and not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", email)
    try:
        with urllib.request.urlopen(r, timeout=180) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def req_json(method, path, body=None, headers=None, email=USER):
    code, raw = req(method, path, body, headers, email)
    try:
        return code, json.loads(raw or b"{}")
    except Exception:
        return code, {}


def upload_file(path, plan="starter"):
    import http.client
    import mimetypes
    import uuid

    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        content = f.read()
    ctype = mimetypes.guess_type(path)[0] or "video/mp4"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{os.path.basename(path)}\"\r\nContent-Type: {ctype}\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\n{plan}\r\n--{boundary}--\r\n".encode()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=180)
    conn.request("POST", "/api/upload", body=body,
                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                          "X-User-Email": USER})
    resp = conn.getresponse()
    data = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, data


def wait_job(job_id, want_status=None, timeout=300):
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


def start_render(project_id, body=None):
    """POST /render, retrying while the app honestly 429s CONCURRENT —
    another heavy job for this user (analysis or an earlier render)
    is still draining on a loaded VM. The guard is per-user
    (usage_limits.py), so a retry a few seconds later is the correct
    client behaviour; any other status is returned as-is so the
    caller's check still sees the real answer."""
    last = (0, {})
    # Gentle on purpose: 18 tries x 10 s. A tight loop burns the
    # render rate limit (60/hour/user) and turns a transient
    # CONCURRENT into a 55-minute rate-limit block — that is what
    # the first version of this helper did to test_clip_duration.
    for _ in range(18):
        code, rn = req_json("POST", f"/api/projects/{project_id}/render",
                            body=body or {})
        last = (code, rn)
        if code == 202:
            return code, rn
        detail = rn.get("detail") if isinstance(rn, dict) else None
        if code == 429 and isinstance(detail, dict) and detail.get("code") == "CONCURRENT":
            time.sleep(10)
            continue
        return code, rn
    return last

def wait_project_ready(project_id, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, proj = req_json("GET", f"/api/projects/{project_id}")
        if code == 200 and proj.get("status") == "ready":
            return proj
        time.sleep(2)
    return {}


def analyze_and_select(project_id, clips):
    # Standard quality + forced English on purpose (same as
    # test_phase3_publish_scheduler): this suite flips the test user
    # to paid plans to test RENDER resolution caps, and a paid user
    # defaults to Pro transcription — on this keyless test server a
    # Pro job pauses as waiting_for_pro (non-terminal), so the wait
    # below would never see "done". The 1080p source also trips the
    # language-confidence guard (detected en at 0.80); a forced
    # language bypasses detection entirely (analysis.py:329).
    # Transcription quality/language are irrelevant to what this
    # suite tests.
    code, an = req_json("POST", f"/api/projects/{project_id}/analyze",
                        body={"transcription_quality": "standard", "language": "en"})
    assert code == 202, f"analyze {code} {an}"
    st = wait_job(an["job"]["id"], want_status="done", timeout=420)
    if st.get("status") == "failed" and "Transcription timed out" in (st.get("error") or ""):
        # Contended-VM flake, not an app bug: faster-whisper decode
        # exceeded the server's 120 s transcription budget while other
        # suites were running (the decode timeout itself fired
        # honestly — see the job error). The app says "please retry",
        # and the failed job's weekly reserve was released, so retry
        # once on exactly this error.
        code, an = req_json("POST", f"/api/projects/{project_id}/analyze",
                            body={"transcription_quality": "standard", "language": "en"})
        assert code == 202, f"analyze retry {code} {an}"
        st = wait_job(an["job"]["id"], want_status="done", timeout=420)
    assert st.get("status") == "done", f"analysis job {st}"
    code, body = req_json("PATCH", f"/api/projects/{project_id}/highlights",
                          body={"selected": clips})
    assert code == 200, f"highlights {code} {body}"
    return body


def ffprobe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout or "{}")


def balance():
    code, b = req_json("GET", "/api/billing/credits")
    assert code == 200, f"balance {code} {b}"
    return b


def usage_report_minutes(expected=None):
    # WEEKLY-ONLY (2026-11-23): the monthly credits ledger no longer
    # moves on render/trim/combine — minutes are charged ONCE, at
    # analyze, against the weekly limit (see usage_limits.settle_job;
    # main.py: "A re-render charges nothing"). The weekly ledger is
    # the admin usage report: one row per (user, week) with the
    # minutes actually charged. Poll briefly when an expected total
    # is given: the analyze job flips to "done" a few ms before its
    # settle writes the charge row.
    total = 0.0
    for _ in range(15):
        code, r = req_json("GET", f"/api/admin/usage/report?user_id={USER}",
                           headers=ADMIN)
        assert code == 200, f"usage report {code} {r}"
        rows = r.get("rows") or []
        total = round(sum(float(x.get("minutes_used") or 0) for x in rows), 2)
        if expected is None or abs(total - expected) < 0.01:
            return total
        time.sleep(2)
    return total


def weekly_used():
    code, u = req_json("GET", "/api/usage")
    assert code == 200, f"usage {code} {u}"
    return float((u.get("weekly") or {}).get("used") or 0)


def set_plan(slug):
    code, b = req_json("POST", f"/api/admin/users/{USER}/plan",
                       body={"plan_slug": slug, "billing": "monthly"},
                       headers=ADMIN)
    assert code == 200, f"set plan {slug}: {code} {b}"
    return b


def main():
    from app import credits as credits_mod
    from app import render as render_mod
    from app import ratios as ratios_mod

    print("== unit: quality_multiplier table ==")
    qm = credits_mod.quality_multiplier
    check("qm-720p", qm("720x1280") == 1.0)
    check("qm-1080p", qm("1080x1920") == 1.0)
    check("qm-2k", qm("2560x1440") == 1.5)
    check("qm-2k-portrait", qm("1440x2560") == 1.5)
    check("qm-4k", qm("3840x2160") == 2.0)
    check("qm-4k-portrait", qm("2160x3840") == 2.0)
    check("qm-int-3840", qm(3840) == 2.0)
    check("qm-int-2560", qm(2560) == 1.5)
    check("qm-int-1920", qm(1920) == 1.0)
    check("qm-none", qm(None) == 1.0)
    check("qm-empty", qm("") == 1.0)
    check("qm-junk", qm("junk") == 1.0)
    check("qm-small", qm("640x360") == 1.0)

    print("== unit: final_dims — real quality, never upscale ==")
    r916 = ratios_mod.get_ratio("9:16")
    check("dims-640-creator", render_mod.final_dims(640, 360, r916, "creator") == (360, 640))
    check("dims-1080-enterprise", render_mod.final_dims(1920, 1080, r916, "enterprise") == (1080, 1920))
    check("dims-4k-enterprise", render_mod.final_dims(3840, 2160, r916, "enterprise") == (2160, 3840))
    check("dims-4k-starter", render_mod.final_dims(3840, 2160, r916, "starter") == (720, 1280))
    check("dims-480-creator", render_mod.final_dims(854, 480, r916, "creator") == (480, 854))

    print("== unit: output_quality — label + multiplier follow actual output ==")
    q = render_mod.output_quality(3840, 2160, "enterprise", r916)
    check("oq-4k-out", (q["output_width"], q["output_height"]) == (2160, 3840), str(q))
    check("oq-4k-label", q["output_label"] == "True 4K" and q["is_true_4k"] is True, str(q))
    check("oq-4k-mult", q["quality_multiplier"] == 2.0, str(q))
    q = render_mod.output_quality(1920, 1080, "enterprise", r916)
    check("oq-1080-out", (q["output_width"], q["output_height"]) == (1080, 1920), str(q))
    check("oq-1080-label", q["output_label"] == "up to 1080p" and q["is_true_4k"] is False, str(q))
    check("oq-1080-mult", q["quality_multiplier"] == 1.0, str(q))
    q = render_mod.output_quality(2560, 1440, "enterprise", r916)
    check("oq-2k-mult", q["quality_multiplier"] == 1.5
          and (q["output_width"], q["output_height"]) == (1440, 2560), str(q))
    q = render_mod.output_quality(640, 360, "creator", r916)
    check("oq-small", (q["output_width"], q["output_height"]) == (360, 640)
          and q["output_label"] == "up to 360p" and q["quality_multiplier"] == 1.0, str(q))
    q = render_mod.output_quality(0, 0, "creator", r916)
    check("oq-unknown-source", q["source_label"] is None and q["is_true_4k"] is False
          and q["output_label"] == "up to 1080p", str(q))

    print("== unit: reserve/commit/release with multiplier ==")
    u = "qm-unit@shortsage.test"
    credits_mod.grant(u, 100, 100, reason="test top-up", admin_email="test")
    b0 = credits_mod.get_balance(u)
    # Reserve 2x: 1 raw minute held as 2.0 minutes + 1 clip.
    r1 = credits_mod.reserve(u, 2.0, 1, reason="render", ref="qm1", multiplier=2.0)
    check("unit-reserve-2x", abs(float(r1.get("minutes") or 0) - 2.0) < 0.01
          and r1.get("multiplier") == 2.0, str(r1))
    bal = credits_mod.get_balance(u)
    check("unit-held", abs(float(bal.get("minutes_held") or 0) - 2.0) < 0.01, str(bal))
    # Settle with the STORED multiplier: 1 raw minute commits 2.0.
    render_mod._settle_reservation(r1["id"], 1, 1.0)
    bal = credits_mod.get_balance(u)
    check("unit-settle-uses-stored-mult",
          abs(float(bal.get("minutes_used") or 0) - float(b0.get("minutes_used") or 0) - 2.0) < 0.01
          and abs(float(bal.get("minutes_held") or 0)) < 0.01, str(bal))
    e = None
    for ent in credits_mod.get_ledger(u):
        if ent.get("ref") == "qm1":
            e = ent
            break
    check("unit-ledger-mult", e is not None and e.get("multiplier") == 2.0
          and abs(float(e.get("minutes") or 0) - 2.0) < 0.01, str(e))
    # Release restores the full multiplied hold.
    r2 = credits_mod.reserve(u, 3.0, 1, reason="render", ref="qm2", multiplier=1.5)
    credits_mod.release(r2["id"])
    bal = credits_mod.get_balance(u)
    check("unit-release-full-mult-hold", abs(float(bal.get("minutes_held") or 0)) < 0.01, str(bal))
    # Settle with nothing rendered releases everything.
    r3 = credits_mod.reserve(u, 4.0, 2, reason="render", ref="qm3", multiplier=2.0)
    render_mod._settle_reservation(r3["id"], 0, 0.0)
    bal = credits_mod.get_balance(u)
    check("unit-settle-zero-releases", abs(float(bal.get("minutes_held") or 0)) < 0.01
          and abs(float(bal.get("minutes_used") or 0) - float(b0.get("minutes_used") or 0) - 2.0) < 0.01,
          str(bal))

    print("== api: fresh server on :8170 ==")
    # Isolate the usage-limits stores (render_log.json, usage_ledger.json):
    # without this the server reads the LIVE backend/data/render_log.json,
    # and the render safety check keys off the caller's identity email —
    # the shared test@shortsage.dev (Starter, 600 render-sec/day) had
    # already used 685.6s today from other suites. The isolated dir
    # also gives this user a fresh weekly ledger, so the analyze
    # charges below (0.25 / 0.10 min per video) are exact. Same pattern
    # as test_tiktok_publish.py.
    usage_tmpdir = tempfile.mkdtemp(prefix="qm_usage_")
    admin_tmpdir = tempfile.mkdtemp(prefix="qm_admin_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_USAGE_LIMITS_DATA_DIR"] = usage_tmpdir
    env["SHORTSAGE_TOPUPS_DATA_DIR"] = usage_tmpdir
    env["SHORTSAGE_CREDITS_DATA_DIR"] = usage_tmpdir
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    _server_log = open("/tmp/qm_suite_server.log", "wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=os.path.join(os.path.dirname(__file__), ".."), env=env,
        stdout=_server_log, stderr=subprocess.STDOUT)
    try:
        # Uvicorn import can be slow (and a tripped disk quota kills it
        # at import time in versions.record_build) — wait up to 60 s
        # and fail fast with a clear message instead of cascading 500s.
        _up = False
        for _ in range(120):
            try:
                code, _ = req_json("GET", "/api/health")
                if code == 200:
                    _up = True
                    break
            except Exception:
                pass
            time.sleep(0.5)
        check("api-server-up", _up, "uvicorn on :8170 never became healthy — see server log")
        if not _up:
            raise RuntimeError("test server on :8170 did not start")
        check("admin-login-cookie", admin_login())
        code, body = req_json("GET", "/api/version")
        check("api-version", code == 200 and body.get("version") == "0.6.0-phase6",
              f"{code} {body}")
        code, _ = req_json("POST", "/api/admin/rate-limits/reset",
                           body={}, headers=ADMIN)
        check("api-rate-reset", code == 200, str(code))
        # WEEKLY-ONLY (2026-11-23): the monthly credits grant is
        # disabled by design — POST /api/admin/credits/grant is a 422
        # telling the admin to grant Extra minutes via
        # POST /api/admin/users/{id}/grant-minutes instead. No top-up
        # is needed here anyway: the isolated usage dir above starts
        # the shared user with a fresh weekly allowance, so the
        # renders below stay clean.
        code, body = req_json("POST", "/api/admin/credits/grant",
                              body={"email": USER, "minutes": 100, "clips": 100,
                                    "reason": "test suite top-up"},
                              headers=ADMIN)
        check("api-credits-topup-weekly-disabled", code == 422
              and "weekly-only" in str(body.get("detail", "")), f"{code} {body}")
        set_plan("creator")

        # --- (a) 640x360 source on Creator: 1x, output stays 360x640. ---
        code, up = upload_file("tests/media/test_en.mp4", plan="creator")
        check("api-upload-202", code == 202, f"{code} {up}")
        pid_a = up["project"]["id"]
        q_a = up.get("quality") or {}
        check("api-upload-quality", q_a.get("source_label") == "640×360"
              and (q_a.get("output_width"), q_a.get("output_height")) == (360, 640)
              and q_a.get("output_label") == "up to 360p"
              and q_a.get("quality_multiplier") == 1.0, json.dumps(up)[:400])
        bal_a = balance()
        check("api-upload-effective-1x",
              abs(float(q_a.get("effective_minutes") or -1) - float(bal_a.get("minutes_remaining") or 0)) < 0.01
              and "up to 360p" in (q_a.get("effective_minutes_text") or ""), json.dumps(q_a))
        wait_project_ready(pid_a)
        code, proj_a = req_json("GET", f"/api/projects/{pid_a}")
        check("api-project-quality", code == 200 and (proj_a.get("quality") or {}).get("source_label") == "640×360"
              and (proj_a.get("quality") or {}).get("quality_multiplier") == 1.0, json.dumps(proj_a)[:300])
        analyze_and_select(pid_a, [{"start": 2, "end": 10, "title": "Welcome highlight"}])
        code, an_a = req_json("GET", f"/api/projects/{pid_a}/analysis")
        check("api-analysis-quality", code == 200 and (an_a.get("quality") or {}).get("output_label") == "up to 360p",
              json.dumps(an_a)[:300])
        w_before = weekly_used()
        code, rn = start_render(pid_a, {"caption_code": "en"})
        check("api-render-202-1x", code == 202 and rn.get("quality_multiplier") == 1.0
              and abs(float(rn.get("estimated_minutes") or -1) - 0.13) < 0.01
              and (rn.get("quality") or {}).get("output_label") == "up to 360p", f"{code} {rn}")
        st = wait_job(rn["job"]["id"], want_status="done") if code == 202 else {}
        check("api-render-done", st.get("status") == "done", json.dumps(st)[:300])
        code, clips_a = req_json("GET", f"/api/projects/{pid_a}/clips")
        c_a = (clips_a.get("clips") or [{}])[0]
        check("api-clip-360x640", c_a.get("width") == 360 and c_a.get("height") == 640,
              json.dumps(c_a))
        # WEEKLY-ONLY: minutes are charged ONCE, at analyze (0.25 for
        # this 15.04 s video) — a render charges nothing, so weekly
        # used must not move. The 1x multiplier's live proof is the
        # 0.13 estimated_minutes asserted in api-render-202-1x above.
        w_after = weekly_used()
        check("api-render-charges-nothing-weekly-1x",
              abs(w_after - w_before) < 0.01, f"before={w_before} after={w_after}")
        check("api-ledger-render-1x", abs(usage_report_minutes(0.25) - 0.25) < 0.01
              and abs(usage_report_minutes() - w_after) < 0.01,
              f"report={usage_report_minutes()} weekly={w_after}")
        # Trim at 1x: 4 s -> 0.07 min, 0 clips.
        w_before = weekly_used()
        code, tr = req_json("POST", f"/api/clips/{c_a['id']}/trim", body={"start": 1, "end": 5})
        check("api-trim-202-1x", code == 202 and tr.get("quality_multiplier") == 1.0
              and abs(float(tr.get("estimated_minutes") or -1) - 0.07) < 0.01, f"{code} {tr}")
        st = wait_job(tr["job"]["id"], want_status="done")
        check("api-trim-done", st.get("status") == "done", json.dumps(st)[:300])
        # WEEKLY-ONLY: a trim charges nothing (minutes were charged
        # once at analyze); the 1x multiplier's live proof is the 0.07
        # estimated_minutes in api-trim-202-1x above.
        w_after = weekly_used()
        check("api-trim-charges-nothing-weekly-1x",
              abs(w_after - w_before) < 0.01, f"before={w_before} after={w_after}")
        check("api-ledger-trim-1x", abs(usage_report_minutes(0.25) - 0.25) < 0.01
              and abs(usage_report_minutes() - w_after) < 0.01,
              f"report={usage_report_minutes()} weekly={w_after}")

        # --- (b) 1080p source on Enterprise: still 1x ("up to 1080p"). ---
        src1080 = "/tmp/qm_1080_src.mp4"
        gen = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", "tests/media/test_en.mp4",
                              "-t", "6", "-vf", "scale=1920:1080",
                              "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                              "-c:a", "aac", src1080],
                             capture_output=True, text=True, timeout=300)
        check("api-1080-source-generated", gen.returncode == 0 and os.path.exists(src1080),
              (gen.stderr or "")[:200])
        set_plan("studio-pro")
        code, up = upload_file(src1080, plan="studio-pro")
        check("api-upload-1080-202", code == 202, f"{code} {up}")
        pid_b = up["project"]["id"]
        q_b = up.get("quality") or {}
        check("api-upload-1080-quality", q_b.get("source_label") == "1920×1080"
              and (q_b.get("output_width"), q_b.get("output_height")) == (1080, 1920)
              and q_b.get("output_label") == "up to 1080p"
              and q_b.get("quality_multiplier") == 1.0, json.dumps(up)[:400])
        wait_project_ready(pid_b)
        analyze_and_select(pid_b, [{"start": 0, "end": 4, "title": "1080p clip"}])
        code, rn = start_render(pid_b, {"caption_code": "en"})
        check("api-render-1080-202-1x", code == 202 and rn.get("quality_multiplier") == 1.0
              and abs(float(rn.get("estimated_minutes") or -1) - 0.07) < 0.01, f"{code} {rn}")
        st = wait_job(rn["job"]["id"], want_status="done") if code == 202 else {}
        check("api-render-1080-done", st.get("status") == "done", json.dumps(st)[:300])
        code, clips_b = req_json("GET", f"/api/projects/{pid_b}/clips")
        c_b = (clips_b.get("clips") or [{}])[0]
        check("api-clip-1080x1920", c_b.get("width") == 1080 and c_b.get("height") == 1920,
              json.dumps(c_b))
        # WEEKLY-ONLY: the render charges nothing weekly (minutes were
        # charged once at analyze: 0.25 for project A + 0.10 for this
        # 6 s 1080p video = 0.35). The 1x multiplier's live proof is
        # the 0.07 estimated_minutes in api-render-1080-202-1x above.
        check("api-ledger-render-1080-1x", abs(usage_report_minutes(0.35) - 0.35) < 0.01
              and abs(usage_report_minutes() - weekly_used()) < 0.01,
              f"report={usage_report_minutes()} weekly={weekly_used()}")

        # --- (c) 4K source: plan quality decides the multiplier. ---
        src4k = "/tmp/qm_4k_src.mp4"
        gen = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", "tests/media/test_en.mp4",
                              "-t", "6", "-vf", "scale=3840:2160",
                              "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                              "-c:a", "aac", src4k],
                             capture_output=True, text=True, timeout=600)
        check("api-4k-source-generated", gen.returncode == 0 and os.path.exists(src4k),
              (gen.stderr or "")[:200])
        set_plan("creator")
        code, up = upload_file(src4k, plan="creator")
        check("api-upload-4k-202", code == 202, f"{code} {up}")
        pid_c = up["project"]["id"]
        q_c = up.get("quality") or {}
        check("api-4k-on-creator-1x", (q_c.get("output_width"), q_c.get("output_height")) == (1080, 1920)
              and q_c.get("output_label") == "up to 1080p"
              and q_c.get("quality_multiplier") == 1.0, json.dumps(up)[:400])
        wait_project_ready(pid_c)
        # Admin raises Creator's quality to 4K -> the same source is
        # now True 4K at 2x; restoring the quality restores 1x. This
        # proves the multiplier follows the plan's quality string.
        try:
            code, patched = req_json("PATCH", "/api/admin/plans/creator",
                                     body={"quality": "2160x3840"},
                                     headers=ADMIN)
            check("api-admin-quality-to-4k", code == 200 and patched.get("quality") == "2160x3840",
                  f"{code} {patched}")
            code, proj_c = req_json("GET", f"/api/projects/{pid_c}")
            q_c2 = (proj_c.get("quality") or {})
            check("api-4k-after-admin-change", (q_c2.get("output_width"), q_c2.get("output_height")) == (2160, 3840)
                  and q_c2.get("output_label") == "True 4K"
                  and q_c2.get("is_true_4k") is True
                  and q_c2.get("quality_multiplier") == 2.0, json.dumps(proj_c)[:400])
            bal_c = balance()
            check("api-4k-effective-minutes",
                  abs(float(q_c2.get("effective_minutes") or -1)
                      - float(bal_c.get("minutes_remaining") or 0) / 2.0) < 0.02
                  and "True 4K" in (q_c2.get("effective_minutes_text") or ""), json.dumps(q_c2))
        finally:
            code, restored = req_json("PATCH", "/api/admin/plans/creator",
                                      body={"quality": "1080x1920"},
                                      headers=ADMIN)
            check("api-admin-quality-restored", code == 200 and restored.get("quality") == "1080x1920",
                  f"{code} {restored}")
        code, proj_c = req_json("GET", f"/api/projects/{pid_c}")
        check("api-4k-after-restore-1x", (proj_c.get("quality") or {}).get("quality_multiplier") == 1.0,
              json.dumps(proj_c)[:300])
        # Now render it for real on Studio Pro: 2x minutes, True 4K.
        set_plan("studio-pro")
        # Two clips, so the combine step below has two inputs (a trim
        # edits its clip in place — it never creates a second clip).
        analyze_and_select(pid_c, [{"start": 0, "end": 4, "title": "True 4K clip"},
                                  {"start": 2, "end": 6, "title": "True 4K clip 2"}])
        w_before = weekly_used()
        code, rn = start_render(pid_c, {"caption_code": "en"})
        check("api-render-4k-202-2x", code == 202 and rn.get("quality_multiplier") == 2.0
              and abs(float(rn.get("estimated_minutes") or -1) - 0.27) < 0.01
              and (rn.get("quality") or {}).get("output_label") == "True 4K", f"{code} {rn}")
        st = wait_job(rn["job"]["id"], want_status="done", timeout=600) if code == 202 else {}
        check("api-render-4k-done", st.get("status") == "done", json.dumps(st)[:300])
        code, clips_c = req_json("GET", f"/api/projects/{pid_c}/clips")
        _cl = {c.get("title"): c for c in (clips_c.get("clips") or [])}
        c_c = _cl.get("True 4K clip") or {}
        c_c2 = _cl.get("True 4K clip 2") or {}
        check("api-clip-2160x3840", c_c.get("width") == 2160 and c_c.get("height") == 3840
              and c_c2.get("width") == 2160 and c_c2.get("height") == 3840,
              json.dumps(clips_c)[:400])
        # WEEKLY-ONLY: the render charges nothing weekly (minutes were
        # charged once at analyze: 0.25 + 0.10 + 0.10 for this 6 s 4K
        # video = 0.45). The 2x multiplier's live proof is the 0.27
        # estimated_minutes in api-render-4k-202-2x above.
        w_after = weekly_used()
        check("api-render-charges-nothing-weekly-2x",
              abs(w_after - w_before) < 0.01, f"before={w_before} after={w_after}")
        check("api-ledger-render-2x", abs(usage_report_minutes(0.45) - 0.45) < 0.01
              and abs(usage_report_minutes() - w_after) < 0.01,
              f"report={usage_report_minutes()} weekly={w_after}")
        # Trim at 4K: 3 s -> 0.10 min, 0 clips.
        w_before = weekly_used()
        code, tr = req_json("POST", f"/api/clips/{c_c['id']}/trim", body={"start": 0, "end": 3})
        check("api-trim-4k-202-2x", code == 202 and tr.get("quality_multiplier") == 2.0
              and abs(float(tr.get("estimated_minutes") or -1) - 0.10) < 0.01, f"{code} {tr}")
        st = wait_job(tr["job"]["id"], want_status="done", timeout=600)
        check("api-trim-4k-done", st.get("status") == "done", json.dumps(st)[:300])
        code, clips_c2 = req_json("GET", f"/api/projects/{pid_c}/clips")
        # A trim edits its clip IN PLACE (same id, new range + dims).
        c_t = [c for c in (clips_c2.get("clips") or []) if c.get("id") == c_c.get("id")]
        c_t = c_t[0] if c_t else {}
        check("api-trim-clip-4k", c_t.get("width") == 2160 and c_t.get("height") == 3840
              and abs(float(c_t.get("duration_sec") or 0) - 3.0) < 0.6
              and c_t.get("trimmed") is True, json.dumps(c_t))
        # WEEKLY-ONLY: a trim charges nothing; the 2x multiplier's
        # live proof is the 0.10 estimated_minutes in api-trim-4k-202-2x.
        w_after = weekly_used()
        check("api-trim-charges-nothing-weekly-2x",
              abs(w_after - w_before) < 0.01, f"before={w_before} after={w_after}")
        check("api-ledger-trim-2x", abs(usage_report_minutes(0.45) - 0.45) < 0.01
              and abs(usage_report_minutes() - w_after) < 0.01,
              f"report={usage_report_minutes()} weekly={w_after}")
        # Combine at 4K: 3 s (trimmed clip 1) + 4 s (clip 2) -> 0.23 min, 0 clips.
        w_before = weekly_used()
        code, cb = req_json("POST", f"/api/projects/{pid_c}/combine",
                            body={"clip_ids": [c_c["id"], c_c2["id"]], "title": "4K combo"})
        check("api-combine-4k-202-2x", code == 202 and cb.get("quality_multiplier") == 2.0
              and abs(float(cb.get("estimated_minutes") or -1) - 0.23) < 0.01, f"{code} {cb}")
        st = wait_job(cb["job"]["id"], want_status="done", timeout=600)
        check("api-combine-4k-done", st.get("status") == "done", json.dumps(st)[:300])
        # WEEKLY-ONLY: a combine charges nothing; the 2x multiplier's
        # live proof is the 0.23 estimated_minutes in api-combine-4k-202-2x.
        w_after = weekly_used()
        check("api-combine-charges-nothing-weekly-2x",
              abs(w_after - w_before) < 0.01, f"before={w_before} after={w_after}")
        check("api-ledger-combine-2x", abs(usage_report_minutes(0.45) - 0.45) < 0.01
              and abs(usage_report_minutes() - w_after) < 0.01,
              f"report={usage_report_minutes()} weekly={w_after}")

        # --- (d) Failed render releases the FULL multiplied hold. ---
        set_plan("creator")
        code, up = upload_file("tests/media/test_en.mp4", plan="creator")
        check("api-fail-upload-202", code == 202, f"{code} {up}")
        pid_d = up["project"]["id"]
        wait_project_ready(pid_d)
        analyze_and_select(pid_d, [{"start": 2, "end": 10, "title": "Doomed clip"}])
        b_before = balance()
        # Break the source on disk: every clip fails, the job fails,
        # the whole hold must come back.
        src_path = os.path.join(os.path.dirname(__file__), "..", "data", "uploads",
                                "projects", pid_d, "source.mp4")
        os.unlink(src_path)
        code, rn = start_render(pid_d, {"caption_code": "en"})
        check("api-fail-render-202", code == 202 and rn.get("quality_multiplier") == 1.0
              and abs(float(rn.get("estimated_minutes") or -1) - 0.13) < 0.01, f"{code} {rn}")
        st = wait_job(rn["job"]["id"], want_status="failed", timeout=300) if code == 202 else {}
        check("api-fail-render-failed", st.get("status") == "failed", json.dumps(st)[:300])
        released = False
        for _ in range(30):
            b_after = balance()
            if (abs(float(b_after.get("minutes_held") or 0) - float(b_before.get("minutes_held") or 0)) < 0.01
                    and abs(float(b_after.get("minutes_used") or 0) - float(b_before.get("minutes_used") or 0)) < 0.01
                    and int(b_after.get("clips_used") or 0) == int(b_before.get("clips_used") or 0)):
                released = True
                break
            time.sleep(2)
        check("api-fail-render-hold-released", released, json.dumps(b_after))

        # --- Plan feature text: no 4K text on user-facing displays. ---
        # (4K settled 2026-11-23: keep 4K render quality, hide the
        # text — the seed features carry minutes/clips copy only.)
        with open(os.path.join(os.path.dirname(__file__), "..", "data", "plans.json"),
                  encoding="utf-8") as f:
            plans_doc = json.load(f)
        feats = []
        for p in plans_doc["plans"]:
            feats.extend(p.get("features") or [])
        check("plans-text-no-4k", not any("4K" in f or "2160p" in f for f in feats), str(feats))
        check("plans-text-no-upscale-promise",
              not any("upscaled to plan max" in f for f in feats), str(feats))
        check("plans-text-no-2x-note", not any("2x minutes" in f for f in feats), str(feats))
        check("plans-text-minutes-copy",
              any("processing minutes / week" in f for f in feats), str(feats))

        # Leave the shared user clean.
        code, _ = req_json("POST", f"/api/admin/users/{USER}/cancel",
                           headers=ADMIN)
        check("api-cancel-to-starter", code == 200, str(code))
        for _p in (src1080, src4k):
            try:
                os.unlink(_p)
            except OSError:
                pass
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
