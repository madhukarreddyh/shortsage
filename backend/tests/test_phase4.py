"""Phase 4 tests: FFmpeg vertical render + subtitles + watermark.
Stdlib only; starts its own uvicorn on port 8136 with
ADMIN_TOKEN=<redacted> and Supabase keys blanked. Usage:
  python tests/test_phase4.py
Exits 0 only when every check passes. Prints a line per check.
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

PORT = 8136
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
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def req_json(method, path, body=None, headers=None):
    code, raw = req(method, path, body, headers)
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
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    conn.request("POST", "/api/upload", body=body,
                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                          "X-User-Email": "phase4@test.com"})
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
                              headers={"X-User-Email": "phase4@test.com"})
        if code == 200 and proj.get("status") == "ready":
            return proj
        time.sleep(2)
    return {}


def analyze_and_select(project_id, clips):
    code, an = req_json("POST", f"/api/projects/{project_id}/analyze",
                        body={}, headers={"X-User-Email": "phase4@test.com"})
    assert code == 202, f"analyze {code} {an}"
    st = wait_job(an["job"]["id"], want_status="done")
    if st.get("status") == "failed" and "Transcription timed out" in (st.get("error") or ""):
        # Contended-VM flake, not an app bug: faster-whisper decode
        # exceeded the server's 120 s transcription budget while other
        # suites were running. The app itself says "please retry", and
        # the failed job's weekly reserve was released, so retry once.
        code, an2 = req_json("POST", f"/api/projects/{project_id}/analyze",
                             body={}, headers={"X-User-Email": "phase4@test.com"})
        assert code == 202, f"analyze retry {code} {an2}"
        st = wait_job(an2["job"]["id"], want_status="done")
    assert st.get("status") == "done", f"analysis job {st}"
    code, body = req_json("PATCH", f"/api/projects/{project_id}/highlights",
                          body={"selected": clips},
                          headers={"X-User-Email": "phase4@test.com"})
    assert code == 200, f"highlights {code} {body}"
    return body


def ffprobe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout or "{}")


def main():
    from app import captions as cap_mod
    from app import ratios as ratios_mod
    from app import render as render_mod
    from app import watermark as wm_mod

    print("== unit: subtitle builders ==")
    segs = [
        {"start": 0.0, "end": 3.0, "text": "Hello and welcome."},
        {"start": 3.0, "end": 8.0, "text": "This is the middle."},
        {"start": 12.0, "end": 15.0, "text": "Outside the clip."},
    ]
    clipped = render_mod.clip_segments(segs, 2.0, 10.0)
    check("subs-clip-shift", len(clipped) == 2 and clipped[0]["start"] == 0.0
          and clipped[0]["end"] == 1.0 and clipped[1]["start"] == 1.0
          and clipped[1]["end"] == 6.0, json.dumps(clipped))
    check("subs-clip-drops-outside", all(s["text"] != "Outside the clip." for s in clipped))
    ass = render_mod.build_ass(segs, 2.0, 10.0, "Noto Sans Telugu", 40)
    check("ass-font-family", "Noto Sans Telugu" in ass, ass[:200])
    check("ass-relative-times", "0:00:00.00" in ass and "0:00:06.00" in ass, ass[-300:])
    check("ass-no-outside", "Outside the clip." not in ass)
    # PlayRes must follow the output frame (see build_ass docstring):
    # a fixed 1080x1920 PlayRes makes libass scale the text again.
    ass4k = render_mod.build_ass(segs, 2.0, 10.0, "Noto Sans Telugu", 40,
                                 play_res_x=2160, play_res_y=3840)
    check("ass-playres-output-dims", "PlayResX: 2160" in ass4k and "PlayResY: 3840" in ass4k)
    check("ass-playres-default", "PlayResX: 1080" in ass and "PlayResY: 1920" in ass)
    srt = render_mod.build_srt(segs, 2.0, 10.0)
    check("srt-format", "00:00:00,000 --> 00:00:01,000" in srt
          and "00:00:01,000 --> 00:00:06,000" in srt, srt)
    check("srt-count", srt.count("-->") == 2)

    print("== unit: fonts ==")
    p = render_mod.resolve_font("NotoSansTelugu-Regular.ttf")
    check("font-telugu-found", os.path.isfile(p) and p.endswith("NotoSansTelugu-Regular.ttf"), p)
    p2 = render_mod.resolve_font("NotoSans-Regular.ttf")
    check("font-regular-found", os.path.isfile(p2), p2)
    check("font-fallback", render_mod.resolve_font("NoSuchFont.ttf").endswith("NotoSans-Regular.ttf"))
    fam, ffile = cap_mod.font_for_language("te")
    check("font-for-te", fam == "Noto Sans Telugu ExtraBold" and "Telugu" in ffile, f"{fam} {ffile}")

    print("== unit: dims + plan caps ==")
    r916 = ratios_mod.get_ratio("9:16")
    # The ratio filter itself still never upscales (crop + scale down
    # to at most the ratio's canonical size) — and neither does the
    # final scale anymore.
    check("dims-small-source", render_mod.ratio_output_dims(640, 360, r916) == (202, 360))
    # REAL 4K (user order 2026-11-23, supersedes the 2026-11-22
    # "upscale EVERY video to plan max" order): final dims are
    # min(source, plan cap) for the ratio — small sources stay small
    # (never upscaled, no pixels invented), large sources downscale,
    # never beyond the cap. The old expectations (1080x1920 / 720x1280
    # / 2160x3840 for a 640x360 source) encoded the upscale rule and
    # are replaced below.
    check("dims-final-small", render_mod.final_dims(640, 360, r916, "creator") == (360, 640))
    check("dims-final-small-starter", render_mod.final_dims(640, 360, r916, "starter") == (360, 640))
    check("dims-final-small-pro", render_mod.final_dims(640, 360, r916, "studio-pro") == (360, 640))
    check("dims-final-small-enterprise", render_mod.final_dims(640, 360, r916, "enterprise") == (360, 640))
    check("dims-4k-starter-cap", render_mod.final_dims(3840, 2160, r916, "starter") == (720, 1280),
          str(render_mod.final_dims(3840, 2160, r916, "starter")))
    check("dims-4k-creator-cap", render_mod.final_dims(3840, 2160, r916, "creator") == (1080, 1920))
    check("dims-4k-pro-max", render_mod.final_dims(3840, 2160, r916, "studio-pro") == (2160, 3840))
    check("dims-4k-enterprise-max", render_mod.final_dims(3840, 2160, r916, "enterprise") == (2160, 3840))
    r169 = ratios_mod.get_ratio("16:9")
    check("dims-169-creator", render_mod.final_dims(3840, 2160, r169, "creator") == (1920, 1080),
          str(render_mod.final_dims(3840, 2160, r169, "creator")))
    check("dims-169-small-creator", render_mod.final_dims(640, 360, r169, "creator") == (640, 360))
    r11 = ratios_mod.get_ratio("1:1")
    check("dims-11-creator", render_mod.final_dims(640, 360, r11, "creator") == (640, 640))
    r45 = ratios_mod.get_ratio("4:5")
    check("dims-45-pro", render_mod.final_dims(640, 360, r45, "studio-pro") == (512, 640))
    # Never beyond min(source, cap): with a 4K source the longest side
    # is exactly the plan cap; with a 640x360 source it is 640.
    for _slug, _cap in (("starter", 1280), ("creator", 1920), ("studio-pro", 3840), ("enterprise", 3840)):
        for _r in (r916, r169, r11, r45):
            _w, _h = render_mod.final_dims(3840, 2160, _r, _slug)
            check(f"dims-cap-4k-{_slug}-{_r.id}", max(_w, _h) == _cap and _w % 2 == 0 and _h % 2 == 0,
                  f"{_w}x{_h} cap {_cap}")
            _w2, _h2 = render_mod.final_dims(640, 360, _r, _slug)
            check(f"dims-cap-small-{_slug}-{_r.id}", max(_w2, _h2) == 640 and _w2 % 2 == 0 and _h2 % 2 == 0,
                  f"{_w2}x{_h2} cap {_cap}")
    check("plan-long-side", render_mod.plan_long_side("starter") == 1280
          and render_mod.plan_long_side("creator") == 1920
          and render_mod.plan_long_side("studio-pro") == 3840)

    print("== unit: caption + watermark gates ==")
    # User decision 2026-11-25: ALL plans include ALL languages — no
    # plan-tier caption refusal. Only unknown codes are refused.
    check("caption-starter-en", render_mod.caption_allowed_for_plan("en", "starter")[0] is True)
    check("caption-starter-te", render_mod.caption_allowed_for_plan("te", "starter")[0] is True)
    check("caption-creator-te", render_mod.caption_allowed_for_plan("te", "creator")[0] is True)
    check("caption-creator-fr", render_mod.caption_allowed_for_plan("fr", "creator")[0] is True)
    check("caption-starter-sv", render_mod.caption_allowed_for_plan("sv", "starter")[0] is True)
    check("caption-pro-fr", render_mod.caption_allowed_for_plan("fr", "studio-pro")[0] is True)
    check("caption-unknown", render_mod.caption_allowed_for_plan("xx", "enterprise")[0] is False)
    wm = wm_mod.build_ffmpeg_watermark_filters("starter", None, 202, 360,
                                               font_file=render_mod.resolve_font("NotoSans-Regular.ttf"),
                                               bold_font_file=render_mod.resolve_font("NotoSans-Bold.ttf"),
                                               input_label="[vs]")
    # New defaults (user decision 2026-11-22): ONE moving logo only —
    # text OFF, tiles OFF. The starter chain is the logo overlay.
    check("wm-starter-chain", "[vs]" in wm and "[vout]" in wm and "overlay" in wm and "[1:v]" in wm
          and "drawtext" not in wm, wm[:200])
    wm_text = wm_mod.build_ffmpeg_watermark_filters(
        "starter", wm_mod.load_settings().model_copy(update={"text_enabled": True}), 202, 360,
        font_file=render_mod.resolve_font("NotoSans-Regular.ttf"),
        bold_font_file=render_mod.resolve_font("NotoSans-Bold.ttf"),
        input_label="[vs]")
    check("wm-starter-text-when-enabled", "[vs]drawtext" in wm_text and "ShortSage" in wm_text, wm_text[:200])
    check("wm-pro-empty", wm_mod.build_ffmpeg_watermark_filters("studio-pro") == "")
    check("wm-no-text-no-logo", wm_mod.build_ffmpeg_watermark_filters(
        "starter", wm_mod.WatermarkSettings(text_enabled=False, logo_enabled=False)) == "")

    print("== api: fresh server on :8136 ==")
    # Isolate the usage-limits stores (render_log.json, usage_ledger.json):
    # without this the server reads the LIVE backend/data/render_log.json,
    # and the render safety check keys off the caller's identity email —
    # the shared test@shortsage.dev (Starter, 600 render-sec/day) had
    # already used 685.6s today from other suites, so POST /render
    # failed 422 RENDER_TIME_BUDGET (both the Creator render and the
    # Starter re-render below cascaded from it). Same pattern as
    # test_tiktok_publish.py.
    usage_tmpdir = tempfile.mkdtemp(prefix="test_phase4_usage_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_USAGE_LIMITS_DATA_DIR"] = usage_tmpdir
    env["SHORTSAGE_TOPUPS_DATA_DIR"] = usage_tmpdir
    env["SHORTSAGE_CREDITS_DATA_DIR"] = usage_tmpdir
    admin_tmpdir = tempfile.mkdtemp(prefix="test_phase4_admin_")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=os.path.join(os.path.dirname(__file__), ".."), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(30):
            try:
                code, _ = req_json("GET", "/api/health")
                if code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        check("admin-login-cookie", admin_login())
        code, body = req_json("GET", "/api/version")
        check("api-version-phase4", code == 200 and body.get("version") == "0.6.0-phase6"
              and body.get("phase") == 6, f"{code} {body}")
        # Reset the upload rate limit so repeated runs stay clean.
        code, _ = req_json("POST", "/api/admin/rate-limits/reset",
                           body={}, headers=ADMIN)
        check("api-rate-reset", code == 200, str(code))
        # WEEKLY-ONLY (2026-11-23): the monthly credits grant is
        # disabled by design — POST /api/admin/credits/grant is a 422
        # telling the admin to grant Extra minutes via
        # POST /api/admin/users/{id}/grant-minutes instead. No top-up
        # is needed here anyway: the isolated usage dir above starts
        # the shared render user with a fresh weekly allowance and an
        # empty render log, so the renders below stay clean.
        code, body = req_json("POST", "/api/admin/credits/grant",
                              body={"email": "test@shortsage.dev", "minutes": 0,
                                    "clips": 100, "reason": "test suite top-up"},
                              headers=ADMIN)
        check("api-credits-topup-weekly-disabled", code == 422
              and "weekly-only" in str(body.get("detail", "")), f"{code} {body}")

        # --- Creator project: full flow, one real render. ---
        code, up = upload_file("tests/media/test_en.mp4", plan="creator")
        check("api-upload-202", code == 202, f"{code} {up}")
        pid = up["project"]["id"]
        # Render before analysis: honest 422.
        code, body = req_json("POST", f"/api/projects/{pid}/render", body={},
                              headers={"X-User-Email": "phase4@test.com"})
        check("api-render-before-analysis-422", code == 422, f"{code} {body}")
        wait_project_ready(pid)
        analyze_and_select(pid, [{"start": 2, "end": 10, "title": "Welcome highlight"}])
        # Phase 6: the render plan comes from the RENDER user's
        # subscription, never from the upload form's plan_slug — give
        # the uploader (phase4@test.com, who also renders — the render
        # endpoint only allows the project owner) a real Creator plan
        # via the admin endpoint. (The dims below no longer depend on
        # it — a 640x360 source renders 360x640 on any plan,
        # real-quality rule 2026-11-23 — but the plan still governs
        # the gates and the quality block, and the cancel step below
        # returns the user to Starter.)
        code, body = req_json("POST", "/api/admin/users/phase4@test.com/plan",
                              body={"plan_slug": "creator", "billing": "monthly"},
                              headers=ADMIN)
        check("api-set-creator-plan", code == 200, f"{code} {body}")
        # Render with a locked ratio (4:5 needs Studio Pro): 422.
        code, body = req_json("POST", f"/api/projects/{pid}/render", body={"ratio_id": "4:5"},
                              headers={"X-User-Email": "phase4@test.com"})
        check("api-render-locked-ratio-422", code == 422, f"{code} {body}")
        code, rn = req_json("POST", f"/api/projects/{pid}/render", body={"caption_code": "en"},
                            headers={"X-User-Email": "phase4@test.com"})
        check("api-render-202", code == 202 and rn.get("job", {}).get("kind") == "render",
              f"{code} {rn}")
        rjob = rn["job"]["id"]
        st = wait_job(rjob, want_status="done")
        check("api-render-job-done", st.get("status") == "done", json.dumps(st)[:300])
        code, clips_body = req_json("GET", f"/api/projects/{pid}/clips",
                                    headers={"X-User-Email": "phase4@test.com"})
        clips = clips_body.get("clips", [])
        check("api-clips-listed", code == 200 and len(clips) == 1, f"{code} {clips_body}")
        clip = clips[0] if clips else {}
        check("api-clip-facts", clip.get("width") == 360 and clip.get("height") == 640
              and clip.get("duration_sec") == 8.0 and clip.get("has_audio") is True,
              json.dumps(clip))
        # Creator plan has NO watermark by spec, and the render plan
        # comes from the user's subscription (set to creator above) —
        # so a creator render must report watermark_on False.
        check("api-clip-watermark-off-creator", clip.get("watermark_on") is False)
        check("api-clip-forensic-recorded", (clip.get("forensic_code") or "").startswith("SS-")
              and clip.get("forensic_embedded") is False, json.dumps(clip))
        check("api-clip-urls", clip.get("video_url", "").startswith("/api/clips/")
              and clip.get("srt_url", "").endswith("/srt"))
        # Download the real MP4 + SRT and ffprobe the bytes.
        code, raw = req("GET", f"/api/clips/{clip['id']}/download",
                        headers={"X-User-Email": "phase4@test.com"})
        check("api-clip-download-200", code == 200 and len(raw) == clip.get("size_bytes"),
              f"{code} len={len(raw)} size={clip.get('size_bytes')}")
        tmp = f"/tmp/p4_{clip['id']}.mp4"
        with open(tmp, "wb") as f:
            f.write(raw)
        probe = ffprobe(tmp)
        streams = {s.get("codec_type"): s for s in probe.get("streams", [])}
        check("api-clip-ffprobe-dims", streams.get("video", {}).get("width") == 360
              and streams.get("video", {}).get("height") == 640, json.dumps(probe)[:300])
        check("api-clip-ffprobe-duration", abs(float(probe.get("format", {}).get("duration", 0)) - 8.0) < 0.6,
              probe.get("format", {}).get("duration"))
        check("api-clip-ffprobe-audio", "audio" in streams)
        os.unlink(tmp)
        code, srt_raw = req("GET", f"/api/clips/{clip['id']}/srt",
                            headers={"X-User-Email": "phase4@test.com"})
        srt_text = srt_raw.decode("utf-8", "replace")
        check("api-srt-download", code == 200 and "Hello and welcome" in srt_text, srt_text[:200])
        # Unknown clip: 404 on both.
        code, _ = req("GET", "/api/clips/nope/download")
        check("api-clip-unknown-404", code == 404, str(code))
        code, _ = req("GET", "/api/clips/nope/srt")
        check("api-srt-unknown-404", code == 404, str(code))
        # Render again (re-render) works from the rendered state.
        code, rn2 = req_json("POST", f"/api/projects/{pid}/render", body={},
                             headers={"X-User-Email": "phase4@test.com"})
        check("api-render-again-202", code == 202, f"{code} {rn2}")
        st2 = wait_job(rn2["job"]["id"], want_status="done")
        check("api-render-again-done", st2.get("status") == "done", json.dumps(st2)[:200])
        code, clips_body2 = req_json("GET", f"/api/projects/{pid}/clips",
                                     headers={"X-User-Email": "phase4@test.com"})
        clips2 = clips_body2.get("clips", [])
        # Glitch-hunt fix (2026-11-26): a re-render REPLACES the old clip
        # with the same (start, end, title) instead of appending a
        # duplicate — so after re-rendering the same 1-clip selection
        # there is still exactly 1 clip, with a NEW id, and the old
        # clip's file is gone. (The old assertion `== 2` encoded the
        # duplicate-clips bug.)
        check("api-clips-one-after-rerender", len(clips2) == 1,
              json.dumps(clips_body2)[:300])
        check("api-rerender-new-clip-id", bool(clips2) and clips2[0]["id"] != clip["id"],
              json.dumps(clips_body2)[:300])
        code, _ = req("GET", f"/api/clips/{clip['id']}/download",
                      headers={"X-User-Email": "phase4@test.com"})
        check("api-old-clip-file-gone", code == 404, str(code))
        # Back to free Starter for the Starter block below (the
        # Creator plan was only needed for the renders above).
        code, _ = req("POST", "/api/admin/users/phase4@test.com/cancel",
                      headers=ADMIN)
        check("api-cancel-to-starter", code == 200, str(code))

        # --- Starter project: all languages on every plan + watermark
        # on, plan cap. (User decision 2026-11-25: no plan-tier
        # caption refusal — a Starter render in Telugu is allowed.)
        code, up2 = upload_file("tests/media/test_en.mp4", plan="starter")
        check("api-starter-upload-202", code == 202, f"{code} {up2}")
        pid2 = up2["project"]["id"]
        wait_project_ready(pid2)
        analyze_and_select(pid2, [{"start": 0, "end": 6, "title": "Intro"}])
        code, body = req_json("POST", f"/api/projects/{pid2}/render", body={"caption_code": "te"},
                              headers={"X-User-Email": "phase4@test.com"})
        check("api-starter-te-caption-202", code == 202, f"{code} {body}")
        code, rn3 = req_json("POST", f"/api/projects/{pid2}/render", body={"caption_code": "en"},
                             headers={"X-User-Email": "phase4@test.com"})
        check("api-starter-render-202", code == 202, f"{code} {rn3}")
        if rn3.get("job"):
            st3 = wait_job(rn3["job"]["id"], want_status="done")
            check("api-starter-render-done", st3.get("status") == "done", json.dumps(st3)[:300])
            code, clips3 = req_json("GET", f"/api/projects/{pid2}/clips",
                                    headers={"X-User-Email": "phase4@test.com"})
            c3 = (clips3.get("clips") or [{}])[0]
            check("api-starter-clip-true-size", c3.get("width") == 360 and c3.get("height") == 640
                  and c3.get("watermark_on") is True, json.dumps(c3))
        else:
            # A failed render must not crash the suite on a missing
            # job key — the 202 check above already recorded it.
            check("api-starter-render-done", False, "no job returned")
            check("api-starter-clip-true-size", False, "no job returned")

        # --- Direct render_clip: REAL 4K, never fake (2026-11-23). ---
        # The 640x360 test media is a SMALL source: Studio Pro must
        # now render it at its true size 360x640, NOT upscaled to 4K.
        # True 2160x3840 needs a real 4K source — generate a tiny one
        # (3 s testsrc, deleted afterwards) and prove that renders
        # 2160x3840.
        clip_small = {"start": 2.0, "end": 10.0, "title": "Small source stays small"}
        out_small, ass_small_path = "/tmp/p4_small.mp4", "/tmp/p4_small.ass"
        facts_small = render_mod.render_clip(
            "tests/media/test_en.mp4", clip_small, r916, "studio-pro", "en",
            [{"start": 0.0, "end": 15.0, "text": "Hello and welcome."}],
            out_small, ass_small_path)
        check("api-small-source-not-upscaled", facts_small.get("width") == 360 and facts_small.get("height") == 640
              and abs(facts_small.get("duration_sec", 0) - 8.0) < 0.6, json.dumps(facts_small))
        probe_small = ffprobe(out_small)
        vs_small = {s.get("codec_type"): s for s in probe_small.get("streams", [])}.get("video", {})
        check("api-small-ffprobe-dims", vs_small.get("width") == 360 and vs_small.get("height") == 640,
              json.dumps(probe_small)[:300])
        src4k = "/tmp/p4_4k_src.mp4"
        gen4k = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
             "-i", "testsrc=size=3840x2160:rate=30:duration=3",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
             "-pix_fmt", "yuv420p", src4k],
            capture_output=True, text=True, timeout=300)
        check("api-4k-source-generated", gen4k.returncode == 0 and os.path.exists(src4k),
              (gen4k.stderr or "")[:200])
        clip4k = {"start": 0.0, "end": 2.0, "title": "True 4K"}
        out4k, ass4k_path = "/tmp/p4_4k.mp4", "/tmp/p4_4k.ass"
        facts4k = render_mod.render_clip(
            src4k, clip4k, r916, "studio-pro", "en",
            [{"start": 0.0, "end": 3.0, "text": "Hello and welcome."}],
            out4k, ass4k_path)
        check("api-4k-render-facts", facts4k.get("width") == 2160 and facts4k.get("height") == 3840
              and abs(facts4k.get("duration_sec", 0) - 2.0) < 0.6, json.dumps(facts4k))
        probe4k = ffprobe(out4k)
        vs4k = {s.get("codec_type"): s for s in probe4k.get("streams", [])}.get("video", {})
        check("api-4k-ffprobe-dims", vs4k.get("width") == 2160 and vs4k.get("height") == 3840,
              json.dumps(probe4k)[:300])
        # The burned-in ASS must carry the OUTPUT dims as PlayRes, or
        # libass scales the text again (2x too big at 4K, half at 720p).
        with open(ass4k_path, encoding="utf-8") as _f:
            ass4k_text = _f.read()
        check("api-4k-ass-playres", "PlayResX: 2160" in ass4k_text and "PlayResY: 3840" in ass4k_text,
              ass4k_text[:200])
        for _p in (out_small, ass_small_path, out_small.replace(".mp4", ".srt"),
                   out4k, ass4k_path, out4k.replace(".mp4", ".srt"), src4k):
            try:
                os.unlink(_p)
            except OSError:
                pass

        # --- No selection: honest 422. ---
        # The analysis auto-selects the AI highlights (Gemini is
        # configured), so a fresh analysis has a selection — clear it
        # first with an empty PATCH, then the render must 422.
        code, up3 = upload_file("tests/media/test_en.mp4", plan="creator")
        pid3 = up3["project"]["id"]
        wait_project_ready(pid3)
        code, an3 = req_json("POST", f"/api/projects/{pid3}/analyze",
                             body={}, headers={"X-User-Email": "phase4@test.com"})
        st3 = wait_job(an3["job"]["id"], want_status="done")
        if st3.get("status") == "failed" and "Transcription timed out" in (st3.get("error") or ""):
            # Same contended-VM flake as analyze_and_select above:
            # retry once (the app says "please retry").
            code, an3b = req_json("POST", f"/api/projects/{pid3}/analyze",
                                  body={}, headers={"X-User-Email": "phase4@test.com"})
            assert code == 202, f"analyze retry {code} {an3b}"
            st3 = wait_job(an3b["job"]["id"], want_status="done")
        assert st3.get("status") == "done", f"analysis job {st3}"
        code, body = req_json("PATCH", f"/api/projects/{pid3}/highlights", body={"selected": []},
                              headers={"X-User-Email": "phase4@test.com"})
        check("api-clear-selection-200", code == 200, f"{code} {body}")
        code, body = req_json("POST", f"/api/projects/{pid3}/render", body={},
                              headers={"X-User-Email": "phase4@test.com"})
        check("api-render-no-selection-422", code == 422, f"{code} {body}")
        code, body = req_json("POST", "/api/projects/nope/render", body={})
        check("api-render-unknown-404", code == 404, f"{code} {body}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(f"\nPhase 4 tests: {passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
