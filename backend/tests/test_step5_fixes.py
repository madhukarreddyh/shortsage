"""Step 5 regression tests for the four fixed bugs + the live-stall
safeguards (stdlib only; run with the backend venv).

  * Bug 3 (subtitle shift): a REAL render_clip of a clip starting at
    10s with EDITED (clip-relative) caption lines must burn captions
    at the clip-relative times — before the fix they were shifted
    early by `start` (and dropped entirely once start passed the
    line times). Sentence path AND word-highlight path.
  * Bug 4 (owner gap): POST /api/projects records the owner; GET
    /api/projects lists only the caller's own + ownerless (demo)
    projects; GET/PATCH/DELETE of another user's project is 403.
  * Bug 5 (live stall, already built): scaled transcription timeout
    exists and is sane for a 62s video; trigger_analysis returns the
    running job instead of starting a second transcription.
  * Picker (taste rule, Step 5 addition): GET /api/transcription-
    quality resolves the default + locked state server-side; a free
    Pro pick with Scribe unconfigured falls back without consuming
    the taste; unknown quality -> 422; a spent taste -> Pro locked
    and analyze -> 402 with a provider-free upgrade message.
  * Bug 1 + 2 are frontend routes (no page.tsx existed); they are
    verified by the frontend build + page checks, not here.

Starts its own uvicorn on port 8145 with ADMIN_TOKEN=<redacted>
  python tests/test_step5_fixes.py
Exits 0 only when every check passes.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import render as render_mod  # noqa: E402
from app import ratios as ratios_mod  # noqa: E402
from app import analysis as analysis_mod  # noqa: E402

PORT = 8145
BASE = f"http://127.0.0.1:{PORT}"
BACKEND = os.path.join(os.path.dirname(__file__), "..")
USER_A = "step5-a@test.com"
USER_B = "step5-b@test.com"

passed = 0
failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS {name}")
    else:
        failed += 1
        print(f"  FAIL {name} :: {extra[:400]}")


def req(method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except urllib.error.URLError:
        return 0, ""


def jget(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {}


def multipart_file(path, filename, mime, extra_fields):
    boundary = "----shortsage-test-boundary-1234"
    parts = []
    for key, value in extra_fields.items():
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode()
        )
    data = open(path, "rb").read()
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
        f"Content-Type: {mime}\r\n\r\n".encode() + data + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def req_raw(method, path, raw_body, content_type, headers=None):
    r = urllib.request.Request(BASE + path, data=raw_body, method=method,
                               headers={"Content-Type": content_type, **(headers or {})})
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except urllib.error.URLError:
        return 0, ""


# ---------------------------------------------------------------- Bug 3
print("== bug3: edited captions on a clip starting at 10s ==")
r916 = ratios_mod.get_ratio("9:16")
assert r916 is not None
src = os.path.join(BACKEND, "tests", "media", "test_en.mp4")
clip = {"start": 10.0, "end": 14.0, "title": "Step5 clip"}
# Absolute transcript segments (source time) — the unedited path.
segments = [{"start": 10.5, "end": 12.0, "text": "Hello from the clip."}]
# Edited lines are CLIP-RELATIVE (0 = clip start), as the caption
# editor stores them (clips_editor.validate_caption_lines).
lines = [{"start": 0.5, "end": 2.0, "text": "Hello from the clip.",
          "words": [{"start": 0.5, "end": 1.1, "word": "Hello"},
                    {"start": 1.1, "end": 1.5, "word": "from"},
                    {"start": 1.5, "end": 2.0, "word": "clip."}]}]
tmp = tempfile.mkdtemp(prefix="step5_")
try:
    out1, ass1 = os.path.join(tmp, "c1.mp4"), os.path.join(tmp, "c1.ass")
    facts1 = render_mod.render_clip(src, clip, r916, "creator", "en", segments,
                                    out1, ass1, caption_lines=lines,
                                    caption_style={"animation": "sentence"})
    ass1_text = open(ass1, encoding="utf-8").read()
    srt1_text = open(out1.replace(".mp4", ".srt"), encoding="utf-8").read()
    # Sentence path: the line must appear at its clip-relative time
    # 0.5s, NOT at -9.5s (dropped) or 10.5s (unshifted).
    check("bug3-sentence-ass-at-relative-time",
          "0:00:00.50,0:00:02.00" in ass1_text and "Hello from the clip." in ass1_text,
          ass1_text[-600:])
    check("bug3-sentence-srt-at-relative-time",
          "00:00:00,500 --> 00:00:02,000" in srt1_text, srt1_text)
    check("bug3-sentence-no-absolute-time",
          "0:00:10.50" not in ass1_text, ass1_text[-600:])
    # Word-highlight path: same lines, word animation on.
    out2, ass2 = os.path.join(tmp, "c2.mp4"), os.path.join(tmp, "c2.ass")
    facts2 = render_mod.render_clip(
        src, clip, r916, "creator", "en", segments, out2, ass2,
        caption_lines=lines, caption_style={"animation": "word_highlight"})
    ass2_text = open(ass2, encoding="utf-8").read()
    check("bug3-word-mode-used", facts2.get("caption_mode") == "word",
          json.dumps(facts2))
    check("bug3-word-ass-at-relative-time",
          "0:00:00.50,0:00:01.10" in ass2_text and "Hello" in ass2_text,
          ass2_text[-800:])
    # Unedited path still works: absolute segments shift to relative.
    out3, ass3 = os.path.join(tmp, "c3.mp4"), os.path.join(tmp, "c3.ass")
    render_mod.render_clip(src, clip, r916, "creator", "en", segments, out3, ass3)
    ass3_text = open(ass3, encoding="utf-8").read()
    check("bug3-unedited-still-shifts",
          "0:00:00.50,0:00:02.00" in ass3_text, ass3_text[-600:])
finally:
    for name in os.listdir(tmp):
        try:
            os.unlink(os.path.join(tmp, name))
        except OSError:
            pass
    try:
        os.rmdir(tmp)
    except OSError:
        pass

# ---------------------------------------------------------------- Bug 5
print("== bug5: transcription timeout + duplicate analyze guard ==")
t62 = analysis_mod.transcribe_timeout_sec(62.0)
check("bug5-timeout-62s-sane", 120.0 <= t62 <= 1800.0, f"timeout={t62}")
t600 = analysis_mod.transcribe_timeout_sec(600.0)
check("bug5-timeout-scales-with-length", t600 > t62, f"62s={t62} 600s={t600}")
# The duplicate-job guard itself is proven over HTTP below (a real
# upload + two rapid analyze calls): in-process the queue worker
# fails the first job instantly (no stored video), so a second
# trigger there is a legitimate retry, not a duplicate.

# ---------------------------------------------------------------- Bug 4
print("== bug4: owner filtering over HTTP ==")
env = dict(os.environ, ADMIN_TOKEN="test123", SUPABASE_URL="",
           SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
env["SHORTSAGE_ADMIN_DATA_DIR"] = tempfile.mkdtemp(prefix="step5_admin_")
# Isolated Scribe usage store so the taste checks below never touch
# the live scribe_usage.json (the store is file-backed and re-read
# per call, so the test can pre-seed a spent taste for one user).
env["SHORTSAGE_SCRIBE_DATA_DIR"] = tempfile.mkdtemp(prefix="step5_scribe_")
server = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
     "--port", str(PORT)],
    cwd=str(BACKEND), env=env,
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
try:
    for _ in range(30):
        s, _ = req("GET", "/api/health")
        if s == 200:
            break
        time.sleep(0.5)
    check("bug4-server-up", s == 200, f"health status {s}")

    s, raw = req("POST", "/api/projects", {"name": "A video", "plan_slug": "starter"},
                 {"X-User-Email": USER_A})
    pa = jget(raw)
    check("bug4-create-a-201", s == 201, f"{s} {raw[:300]}")
    pid_a = pa.get("id", "")
    check("bug4-create-records-owner", pa.get("user_email") == USER_A, raw[:300])

    s, raw = req("POST", "/api/projects", {"name": "B video", "plan_slug": "starter"},
                 {"X-User-Email": USER_B})
    pb = jget(raw)
    pid_b = pb.get("id", "")
    check("bug4-create-b-201", s == 201, f"{s} {raw[:300]}")

    s, raw = req("GET", "/api/projects", headers={"X-User-Email": USER_A})
    ids_a = {p.get("id") for p in jget(raw)}
    check("bug4-list-a-only-own-plus-demo",
          pid_a in ids_a and pid_b not in ids_a and "demo" in ids_a, str(ids_a))
    s, raw = req("GET", "/api/projects", headers={"X-User-Email": USER_B})
    ids_b = {p.get("id") for p in jget(raw)}
    check("bug4-list-b-only-own-plus-demo",
          pid_b in ids_b and pid_a not in ids_b and "demo" in ids_b, str(ids_b))

    s, raw = req("GET", f"/api/projects/{pid_a}", headers={"X-User-Email": USER_B})
    check("bug4-detail-other-403", s == 403, f"{s} {raw[:200]}")
    s, raw = req("GET", f"/api/projects/{pid_a}", headers={"X-User-Email": USER_A})
    check("bug4-detail-own-200", s == 200, f"{s} {raw[:200]}")
    s, raw = req("PATCH", f"/api/projects/{pid_a}", {"name": "Renamed by B"},
                 {"X-User-Email": USER_B})
    check("bug4-rename-other-403", s == 403, f"{s} {raw[:200]}")
    s, raw = req("DELETE", f"/api/projects/{pid_a}", headers={"X-User-Email": USER_B})
    check("bug4-delete-other-403", s == 403, f"{s} {raw[:200]}")
    s, raw = req("GET", f"/api/projects/{pid_a}", headers={"X-User-Email": USER_A})
    check("bug4-other-delete-did-not-delete", s == 200, f"{s} {raw[:200]}")

    # The owner check covers every project-scoped endpoint, not just
    # detail/rename/delete: a non-owner gets 403 (before any other
    # gate — e.g. before the "not analysed yet" 404), the owner
    # passes through to the endpoint's own result. pid_a has no
    # analysis/clips, so the owner's reads land on the next gate.
    for method, path, body, want, name in [
        ("POST", f"/api/projects/{pid_a}/analyze", {}, 403, "bug4-analyze-other-403"),
        ("GET", f"/api/projects/{pid_a}/analysis", None, 403, "bug4-analysis-other-403"),
        ("GET", f"/api/projects/{pid_a}/clips", None, 403, "bug4-clips-other-403"),
        ("GET", f"/api/projects/{pid_a}/download", None, 403, "bug4-download-other-403"),
        ("GET", f"/api/projects/{pid_a}/download-all", None, 403, "bug4-downloadall-other-403"),
        ("GET", f"/api/projects/{pid_a}/combined", None, 403, "bug4-combined-other-403"),
        ("PATCH", f"/api/projects/{pid_a}/highlights", {"selected": []}, 403, "bug4-highlights-other-403"),
        ("PATCH", f"/api/projects/{pid_a}/clip-duration", {"max_clip_sec": 30}, 403, "bug4-clipduration-other-403"),
        ("PATCH", f"/api/projects/{pid_a}/clips/order", {"clip_ids": ["x"]}, 403, "bug4-order-other-403"),
        ("POST", f"/api/projects/{pid_a}/combine", {"clip_ids": ["x", "y"]}, 403, "bug4-combine-other-403"),
        ("POST", f"/api/projects/{pid_a}/render", {}, 403, "bug4-render-other-403"),
    ]:
        s, raw = req(method, path, body, {"X-User-Email": USER_B})
        check(name, s == want, f"{s} {raw[:200]}")
    s, raw = req("GET", f"/api/projects/{pid_a}/clips", headers={"X-User-Email": USER_A})
    check("bug4-clips-own-200", s == 200 and jget(raw).get("clips") == [], f"{s} {raw[:200]}")
    s, raw = req("GET", f"/api/projects/{pid_a}/analysis", headers={"X-User-Email": USER_A})
    check("bug4-analysis-own-404-no-analysis", s == 404, f"{s} {raw[:200]}")
    s, raw = req("GET", "/api/projects/demo", headers={"X-User-Email": USER_B})
    check("bug4-demo-ownerless-allowed", s == 200, f"{s} {raw[:200]}")

    s, raw = req("DELETE", f"/api/projects/{pid_a}", headers={"X-User-Email": USER_A})
    check("bug4-delete-own-200", s == 200, f"{s} {raw[:200]}")
    s, raw = req("DELETE", f"/api/projects/{pid_b}", headers={"X-User-Email": USER_B})
    check("bug4-delete-b-cleanup-200", s == 200, f"{s} {raw[:200]}")

    # --- Bug 5 over HTTP: two rapid analyze calls, one transcription.
    print("== bug5: duplicate analyze over HTTP ==")
    body, ctype = multipart_file(
        os.path.join(BACKEND, "tests", "media", "test_en.mp4"),
        "test-video.mp4", "video/mp4",
        {"name": "Step5 dup video", "plan_slug": "creator"})
    s, raw = req_raw("POST", "/api/upload", body, ctype,
                     {"X-User-Email": "step5-dup@test.com",
                      "X-Forwarded-For": "10.5.0.1"})
    up = jget(raw)
    check("bug5-upload-202", s == 202, f"{s} {raw[:300]}")
    pid_dup = up.get("project", {}).get("id", "")
    ready = False
    for _ in range(40):
        s2, raw2 = req("GET", f"/api/projects/{pid_dup}",
                       headers={"X-User-Email": "step5-dup@test.com"})
        if jget(raw2).get("status") == "ready":
            ready = True
            break
        time.sleep(0.5)
    check("bug5-project-ready", ready, raw2[:300])
    if ready:
        s, raw = req("POST", f"/api/projects/{pid_dup}/analyze", {},
                     {"X-User-Email": "step5-dup@test.com"})
        first = jget(raw)
        check("bug5-first-analyze-202", s == 202, f"{s} {raw[:300]}")
        s, raw = req("POST", f"/api/projects/{pid_dup}/analyze", {},
                     {"X-User-Email": "step5-dup@test.com"})
        second = jget(raw)
        check("bug5-second-analyze-202", s == 202, f"{s} {raw[:300]}")
        check("bug5-duplicate-reused",
              second.get("reused") is True
              and second.get("job", {}).get("id") == first.get("job", {}).get("id"),
              f"first={first} second={second}")
        check("bug5-timeout-in-response",
              isinstance(first.get("transcription_timeout_sec"), (int, float))
              and first["transcription_timeout_sec"] >= 120.0, str(first))

    # --- Picker (taste rule) over HTTP: quality endpoint + 402 path.
    print("== picker: transcription-quality endpoint + Pro enforcement ==")
    TASTE_USER = "step5-taste@test.com"
    FRESH_USER = "step5-fresh@test.com"

    def upload_ready(email):
        """Upload the test video as `email` and wait for the project
        to be ready; returns the project id. The picker analyze calls
        must run on projects the caller OWNS (the owner check now
        403s a non-owner before quality enforcement runs)."""
        body, ctype = multipart_file(
            os.path.join(BACKEND, "tests", "media", "test_en.mp4"),
            "test-video.mp4", "video/mp4",
            {"name": f"Step5 picker video {email}", "plan_slug": "creator"})
        s, raw = req_raw("POST", "/api/upload", body, ctype,
                         {"X-User-Email": email, "X-Forwarded-For": "10.5.0.2"})
        up = jget(raw)
        assert s == 202, f"upload for {email} failed: {s} {raw[:200]}"
        pid = up.get("project", {}).get("id", "")
        for _ in range(40):
            s2, raw2 = req("GET", f"/api/projects/{pid}", headers={"X-User-Email": email})
            if jget(raw2).get("status") == "ready":
                return pid
            time.sleep(0.5)
        raise AssertionError(f"project for {email} never ready: {raw2[:200]}")

    pid_fresh = upload_ready(FRESH_USER)
    pid_taste = upload_ready(TASTE_USER)
    check("picker-uploads-ready", bool(pid_fresh) and bool(pid_taste), f"{pid_fresh} {pid_taste}")
    s, raw = req("GET", "/api/transcription-quality", headers={"X-User-Email": FRESH_USER})
    q = jget(raw)
    check("picker-fresh-free-default-standard",
          s == 200 and q.get("default_quality") == "standard"
          and q.get("pro_locked") is False and q.get("taste_used") is False, f"{s} {raw[:300]}")
    # Pro pick with Scribe unconfigured falls back to Whisper and
    # does NOT consume the taste (no benefit was delivered).
    s, raw = req("POST", f"/api/projects/{pid_fresh}/analyze",
                 {"transcription_quality": "pro"},
                 {"X-User-Email": FRESH_USER})
    check("picker-free-pro-unconfigured-202", s == 202, f"{s} {raw[:300]}")
    s, raw = req("GET", "/api/transcription-quality", headers={"X-User-Email": FRESH_USER})
    check("picker-taste-not-consumed-on-fallback",
          jget(raw).get("taste_used") is False, raw[:300])
    # Unknown quality value -> 422.
    s, raw = req("POST", f"/api/projects/{pid_fresh}/analyze",
                 {"transcription_quality": "ultra"},
                 {"X-User-Email": FRESH_USER})
    check("picker-unknown-quality-422", s == 422, f"{s} {raw[:300]}")
    # Pre-seed a spent taste for TASTE_USER (as a successful Scribe
    # run would have recorded it) and prove the 402 + locked state.
    usage_path = os.path.join(env["SHORTSAGE_SCRIBE_DATA_DIR"], "scribe_usage.json")
    with open(usage_path, "w", encoding="utf-8") as f:
        json.dump({"scribe_taste_used": {TASTE_USER: {"used_at": "2026-11-25T00:00:00"}}}, f)
    s, raw = req("GET", "/api/transcription-quality", headers={"X-User-Email": TASTE_USER})
    q = jget(raw)
    check("picker-spent-taste-locked",
          s == 200 and q.get("pro_locked") is True and q.get("taste_used") is True,
          f"{s} {raw[:300]}")
    s, raw = req("POST", f"/api/projects/{pid_taste}/analyze",
                 {"transcription_quality": "pro"},
                 {"X-User-Email": TASTE_USER})
    check("picker-spent-taste-pro-402", s == 402, f"{s} {raw[:300]}")
    check("picker-402-message-provider-free",
          "Scribe" not in raw and "Whisper" not in raw and "Upgrade" in raw, raw[:300])
    # Standard still works after the taste is spent.
    s, raw = req("POST", f"/api/projects/{pid_taste}/analyze",
                 {"transcription_quality": "standard"},
                 {"X-User-Email": TASTE_USER})
    check("picker-spent-taste-standard-202", s == 202, f"{s} {raw[:300]}")

    # --- Picker names: admin rename flow over HTTP.
    print("== picker names: admin rename + validation over HTTP ==")
    # The picker endpoint returns the locked default names first.
    s, raw = req("GET", "/api/transcription-quality", headers={"X-User-Email": FRESH_USER})
    q = jget(raw)
    check("names-endpoint-defaults",
          q.get("names") == {"standard": "ShortSage Lite", "pro": "ShortSage Pro"},
          f"{s} {raw[:300]}")
    # Bootstrap a test admin credential into the server's temp admin
    # dir (hash + salt only, never the live credential), then log in
    # for the HttpOnly session cookie (admin auth is cookie-only).
    os.environ["SHORTSAGE_ADMIN_DATA_DIR"] = env["SHORTSAGE_ADMIN_DATA_DIR"]
    os.environ["ADMIN_TOKEN"] = "test123"
    from app import admin_auth as admin_auth_mod  # noqa: E402
    ADMIN_EMAIL = "step5-admin@test.com"
    ADMIN_PASSWORD = "Step5@Admin91"
    admin_auth_mod.set_admin_credential(ADMIN_EMAIL, ADMIN_PASSWORD)
    login_req = urllib.request.Request(
        BASE + "/api/admin/login",
        data=json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode(),
        method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(login_req, timeout=15) as resp:
            login_status = resp.status
            cookie = next((v for k, v in resp.headers.items()
                           if k.lower() == "set-cookie"), "")
    except urllib.error.HTTPError as e:
        login_status, cookie = e.code, ""
    check("names-admin-login-200", login_status == 200, f"login status {login_status}")
    admin_cookie = (cookie or "").split(";", 1)[0]
    check("names-admin-cookie-set", admin_cookie.startswith("shortsage-admin="),
          (cookie or "")[:80])

    def admin_req(method, path, body=None, use_cookie=True):
        headers = {"Content-Type": "application/json"}
        if use_cookie:
            headers["Cookie"] = admin_cookie
        return req(method, path, body, headers)

    # Non-admin rename attempt -> 401.
    s, raw = admin_req("PATCH", "/api/admin/scribe/settings",
                       {"standard_name": "Nope"}, use_cookie=False)
    check("names-nonadmin-rename-401", s == 401, f"{s} {raw[:200]}")
    # Rename both options as admin -> 200, audited; the picker
    # endpoint returns the new names.
    s, raw = admin_req("PATCH", "/api/admin/scribe/settings",
                       {"standard_name": "ShortSage Basic", "pro_name": "ShortSage Ultra"})
    check("names-admin-rename-200", s == 200, f"{s} {raw[:300]}")
    s, raw = req("GET", "/api/transcription-quality", headers={"X-User-Email": FRESH_USER})
    check("names-endpoint-renamed",
          jget(raw).get("names") == {"standard": "ShortSage Basic", "pro": "ShortSage Ultra"},
          raw[:300])
    # Provider/model names are rejected (any casing, substring) and
    # the old names stay.
    for bad in ("Scribe", "my Whisper", "WHISPER", "ElevenLabs Pro", "Gemini",
                "OpenAI", "tiny", "Turbo", "large-v3"):
        s, raw = admin_req("PATCH", "/api/admin/scribe/settings", {"pro_name": bad})
        check(f"names-reject-{bad}-422", s == 422, f"{s} {raw[:200]}")
    s, raw = req("GET", "/api/transcription-quality", headers={"X-User-Email": FRESH_USER})
    check("names-kept-after-rejections",
          jget(raw).get("names") == {"standard": "ShortSage Basic", "pro": "ShortSage Ultra"},
          raw[:300])
    # Empty and over-long names are rejected, old names stay.
    s, raw = admin_req("PATCH", "/api/admin/scribe/settings", {"standard_name": "   "})
    check("names-reject-empty-422", s == 422, f"{s} {raw[:200]}")
    s, raw = admin_req("PATCH", "/api/admin/scribe/settings", {"standard_name": "x" * 41})
    check("names-reject-long-422", s == 422, f"{s} {raw[:200]}")
    # Restore the locked defaults (the server uses a temp Scribe data
    # dir, so nothing live is touched either way).
    s, raw = admin_req("PATCH", "/api/admin/scribe/settings",
                       {"standard_name": "ShortSage Lite", "pro_name": "ShortSage Pro"})
    check("names-restore-defaults-200", s == 200, f"{s} {raw[:200]}")
    s, raw = req("GET", "/api/transcription-quality", headers={"X-User-Email": FRESH_USER})
    check("names-endpoint-restored",
          jget(raw).get("names") == {"standard": "ShortSage Lite", "pro": "ShortSage Pro"},
          raw[:300])
finally:
    server.terminate()
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()

print(f"\nStep 5 fixes tests: {passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
