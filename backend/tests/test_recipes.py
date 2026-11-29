"""Recipes tests (spec: docs/recipes-spec.md).

Stdlib only; unit checks run in-process, then live HTTP checks run
their own uvicorn on port 8173 with ADMIN_TOKEN = "test123"
Supabase blanked, all data dirs isolated to a temp dir:
  python tests/test_recipes.py
Exits 0 only when every check passes. Prints a line per check.

Coverage:
- Unit: recipe table (4 recipes, fixed order, all settings valid
  through the real validators, every recipe distinct), slug lookup
  (case/space-insensitive, unknown/ non-string -> None), plain-words
  descriptions, apply stores the slug + settings on the project,
  unknown slug / unknown project raise ValueError.
- Live: GET /api/recipes (shape, fixed order, no provider names,
  no emoji); applying each recipe (response + stored project
  fields, plan unchanged); unknown/empty slug -> 422; unknown
  project -> 404; another account -> 403; hand-picking a different
  clip length clears the stored recipe; free-plan project applies
  a recipe exactly like a paid one (no plan gate).
- Live end to end: a ~63 s video, apply "Quick tips" (30 s),
  analyse -> analysis max_clip_sec is 30, an over-long clip saved
  via PATCH /highlights is clamped to 30 s, a real render finishes
  and every rendered clip is at most 30 s.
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
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app.recipes as recipes_mod  # noqa: E402
import app.projects as projects_mod  # noqa: E402
from app.clip_duration import ALLOWED_CLIP_DURATIONS  # noqa: E402
from app.clip_clean import STRENGTHS  # noqa: E402

PORT = 8173
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "ae-admin-pass-1"
USER_A = "rc-a@test.com"
USER_B = "rc-b@test.com"
USER_FREE = "rc-free@test.com"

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


def _admin_credential_json():
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login():
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            cookie = resp.headers.get("Set-Cookie", "") or ""
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


# --- Unit checks (in-process) ----------------------------------------------

def unit_checks():
    print("== unit: recipe table + apply ==")
    listed = recipes_mod.list_recipes()
    check("unit-list-four",
          [r["slug"] for r in listed] == ["podcast", "quick-tips", "story", "viral"],
          json.dumps([r["slug"] for r in listed]))
    check("unit-settings-valid", all(
        r["settings"]["max_clip_sec"] in ALLOWED_CLIP_DURATIONS
        and r["settings"]["strength"] in STRENGTHS
        and isinstance(r["settings"]["remove_silence"], bool)
        and isinstance(r["settings"]["remove_fillers"], bool)
        and r["name"] and r["description"]
        for r in listed), json.dumps(listed)[:400])
    settings_tuples = [tuple(sorted(r["settings"].items())) for r in listed]
    check("unit-recipes-distinct", len(set(settings_tuples)) == 4,
          json.dumps(settings_tuples))
    check("unit-get-case-insensitive",
          recipes_mod.get_recipe("  VIRAL ") is not None
          and recipes_mod.get_recipe("  VIRAL ")["slug"] == "viral")
    check("unit-get-unknown-none",
          recipes_mod.get_recipe("nope") is None
          and recipes_mod.get_recipe("") is None
          and recipes_mod.get_recipe(123) is None)
    desc = recipes_mod.describe_settings(recipes_mod.get_recipe("podcast"))
    check("unit-describe-podcast",
          "90" in desc[0] and "gentle" in desc[-1].lower()
          and "Filler words removed" in desc, json.dumps(desc))
    desc_v = recipes_mod.describe_settings(recipes_mod.get_recipe("viral"))
    check("unit-describe-viral",
          "15" in desc_v[0] and "strong" in desc_v[-1].lower(), json.dumps(desc_v))
    desc_s = recipes_mod.describe_settings(recipes_mod.get_recipe("story"))
    check("unit-describe-story-keeps-fillers",
          "Filler words kept" in desc_s, json.dumps(desc_s))
    projects_mod.create_project("u1", "Unit", "creator")
    out = recipes_mod.apply_recipe("u1", "podcast")
    stored = projects_mod.get_project("u1")
    check("unit-apply-stores",
          stored.get("recipe") == "podcast"
          and stored.get("max_clip_sec") == 90
          and stored.get("clean_remove_silence") is True
          and stored.get("clean_remove_fillers") is True
          and stored.get("clean_strength") == "gentle"
          and "Podcast highlights" in out["message"]
          and "90" in out["message"], json.dumps(out)[:300])
    for slug in ("podcast", "quick-tips", "story", "viral"):
        recipes_mod.apply_recipe("u1", slug)
        check(f"unit-apply-{slug}-clean",
              projects_mod.get_project("u1").get("recipe") == slug)
    try:
        recipes_mod.apply_recipe("u1", "nope")
        check("unit-apply-unknown-slug", False, "no error raised")
    except ValueError as e:
        check("unit-apply-unknown-slug", "Unknown recipe" in str(e), str(e))
    try:
        recipes_mod.apply_recipe("missing-project", "viral")
        check("unit-apply-unknown-project", False, "no error raised")
    except ValueError as e:
        check("unit-apply-unknown-project", "Project not found" in str(e), str(e))


# --- Synthetic fixture (ffmpeg) --------------------------------------------

def _run(cmd, timeout=300):
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:4])} failed: {(proc.stderr or '')[-400:]}")
    return proc


def build_long_video(path, src):
    """src x3 concatenated (~63 s) so a 60 s clip is longer than the
    recipe's 30 s max but shorter than the video — the clamp test
    then proves the recipe's length binds, not the video length."""
    lst = os.path.join(os.path.dirname(path), "concat.txt")
    with open(lst, "w", encoding="utf-8") as f:
        for _ in range(3):
            f.write(f"file '{os.path.abspath(src)}'\n")
    _run(["ffmpeg", "-hide_banner", "-y", "-f", "concat", "-safe", "0",
          "-i", lst, "-c", "copy", str(path)])


def main():
    unit_checks()
    print("== api: fresh server on :8173 ==")
    tmp = tempfile.mkdtemp(prefix="rc_")
    admin_tmpdir = tempfile.mkdtemp(prefix="rc_admin_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_DATA_DIR"] = tmp
    env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(tmp, "uploads")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    for var in ("CREDITS", "SUBSCRIPTIONS", "FLAGS", "VERSIONS", "PAYMENTS",
                "CONNECTIONS", "YOUTUBE", "TIKTOK", "ADMIN_AUDIT", "ADMIN",
                "WATERMARK", "RATIOS", "CAPTIONS", "EMAIL", "RATE_LIMITS",
                "MAINTENANCE", "REFERRALS", "DEVICES",
                "AUTH_METHODS", "RECOVERY_PIN", "COUNTRY", "TURNSTILE",
                "AI_PROVIDERS", "CUSTOM_AI", "BETA", "PAGES", "SOCIAL",
                "NOTIFICATIONS", "ANTICHEAT", "TOPUPS"):
        env[f"SHORTSAGE_{var}_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_PLANS_FILE"] = str(os.path.join(tmp, "plans.json"))
    server_log_path = os.path.join(tmp, "server.log")
    print(f"server log: {server_log_path}")
    server_log = open(server_log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=os.path.join(os.path.dirname(__file__), ".."), env=env,
        stdout=server_log, stderr=subprocess.STDOUT)
    try:
        def req(method, path, body=None, headers=None, email=None):
            data = json.dumps(body).encode() if body is not None else None
            r = urllib.request.Request(BASE + path, data=data, method=method)
            if data:
                r.add_header("Content-Type", "application/json")
            for k, v in (headers or {}).items():
                r.add_header(k, v)
            if email:
                r.add_header("X-User-Email", email)
            try:
                with urllib.request.urlopen(r, timeout=180) as resp:
                    return resp.status, json.loads(resp.read() or b"{}")
            except urllib.error.HTTPError as e:
                try:
                    return e.code, json.loads(e.read() or b"{}")
                except Exception:
                    return e.code, {}

        def upload_file(path, plan="creator", email=USER_A):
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
                                  "X-User-Email": email})
            resp = conn.getresponse()
            data = json.loads(resp.read() or b"{}")
            conn.close()
            return resp.status, data

        def wait_job(job_id, want_status=None, timeout=300, email=None):
            deadline = time.time() + timeout
            last = {}
            while time.time() < deadline:
                code, last = req("GET", f"/api/jobs/{job_id}/progress", email=email)
                if code == 200 and (want_status is None or last.get("status") == want_status):
                    return last
                if code == 200 and last.get("status") == "failed":
                    return last
                time.sleep(2)
            return last

        def wait_project_ready(project_id, timeout=120, email=None):
            deadline = time.time() + timeout
            while time.time() < deadline:
                code, proj = req("GET", f"/api/projects/{project_id}", email=email)
                if code == 200 and isinstance(proj, dict) and proj.get("status") == "ready":
                    return proj
                time.sleep(2)
            return {}

        def get_project(pid, email):
            code, proj = req("GET", f"/api/projects/{pid}", email=email)
            return proj if code == 200 else {}

        def apply(pid, slug, email):
            return req("POST", f"/api/projects/{pid}/recipe",
                       body={"recipe": slug}, email=email)

        for _ in range(60):
            try:
                code, _ = req("GET", "/api/health")
                if code == 200:
                    break
            except Exception:
                pass
            time.sleep(1)
        check("api-admin-login-cookie", admin_login())
        code, _ = req("POST", "/api/admin/rate-limits/reset",
                      body={}, headers=ADMIN)
        check("api-rate-reset", code == 200, str(code))

        # --- Public recipe list -------------------------------------------
        code, listed = req("GET", "/api/recipes")
        recipes = listed.get("recipes", [])
        check("api-list-recipes-200",
              code == 200 and [r["slug"] for r in recipes] == ["podcast", "quick-tips", "story", "viral"],
              f"{code} {json.dumps(listed)[:200]}")
        check("api-list-shape", all(
            set(r.keys()) == {"slug", "name", "description", "settings"}
            and set(r["settings"].keys()) == {"max_clip_sec", "remove_silence", "remove_fillers", "strength"}
            for r in recipes), json.dumps(listed)[:300])
        blob = json.dumps(listed).lower()
        check("api-list-no-provider-names",
              not any(w in blob for w in ("gemini", "whisper", "scribe", "elevenlabs", "openai")),
              blob[:200])
        check("api-list-plain-ascii", blob.isascii(), "non-ascii in payload")

        # --- Apply each recipe to one project ------------------------------
        code, up = upload_file("tests/media/test_en.mp4", plan="creator", email=USER_A)
        check("api-upload-202", code == 202, f"{code} {up}")
        pid_a = (up.get("project") or {}).get("id", "")
        check("api-project-ready", bool(wait_project_ready(pid_a, email=USER_A)), pid_a)
        # The server never trusts a client-sent plan: a fresh test
        # user has no subscription, so the project carries the
        # effective plan (Free, slug "starter") whatever the upload
        # sent. A recipe must leave that plan untouched.
        plan_before = get_project(pid_a, USER_A).get("plan_slug")
        expected = {
            "podcast": {"max_clip_sec": 90, "remove_silence": True, "remove_fillers": True, "strength": "gentle"},
            "quick-tips": {"max_clip_sec": 30, "remove_silence": True, "remove_fillers": True, "strength": "normal"},
            "story": {"max_clip_sec": 60, "remove_silence": True, "remove_fillers": False, "strength": "normal"},
            "viral": {"max_clip_sec": 15, "remove_silence": True, "remove_fillers": True, "strength": "strong"},
        }
        for slug, settings in expected.items():
            code, res = apply(pid_a, slug, USER_A)
            proj = get_project(pid_a, USER_A)
            check(f"api-apply-{slug}-200",
                  code == 200 and res.get("recipe") == slug
                  and res.get("settings") == settings
                  and res.get("applied") == recipes_mod.describe_settings(
                      recipes_mod.get_recipe(slug))
                  and "job" not in res, f"{code} {json.dumps(res)[:300]}")
            check(f"api-apply-{slug}-stored",
                  proj.get("recipe") == slug
                  and proj.get("max_clip_sec") == settings["max_clip_sec"]
                  and proj.get("clean_remove_silence") is settings["remove_silence"]
                  and proj.get("clean_remove_fillers") is settings["remove_fillers"]
                  and proj.get("clean_strength") == settings["strength"]
                  and proj.get("plan_slug") == plan_before,
                  json.dumps({k: proj.get(k) for k in ("recipe", "max_clip_sec", "clean_remove_silence", "clean_remove_fillers", "clean_strength", "plan_slug")}))
        # --- Errors ---------------------------------------------------------
        code, res = apply(pid_a, "nope", USER_A)
        check("api-apply-unknown-slug-422",
              code == 422 and "Unknown recipe" in res.get("detail", ""), f"{code} {res}")
        code, res = apply(pid_a, "", USER_A)
        check("api-apply-empty-slug-422", code == 422, f"{code} {res}")
        code, res = apply("nope", "viral", USER_A)
        check("api-apply-unknown-project-404", code == 404, f"{code} {res}")
        code, res = apply(pid_a, "viral", USER_B)
        check("api-apply-other-user-403", code == 403, f"{code} {res}")

        # --- Hand-picking a different length clears the recipe ------------
        code, res = apply(pid_a, "podcast", USER_A)
        check("api-apply-podcast-again", code == 200, f"{code} {res}")
        code, res = req("PATCH", f"/api/projects/{pid_a}/clip-duration",
                        body={"max_clip_sec": 30}, email=USER_A)
        proj = get_project(pid_a, USER_A)
        check("api-manual-length-clears-recipe",
              code == 200 and proj.get("recipe") is None
              and proj.get("max_clip_sec") == 30, json.dumps(proj)[:300])
        code, res = req("PATCH", f"/api/projects/{pid_a}/clip-duration",
                        body={"max_clip_sec": 90}, email=USER_A)
        proj = get_project(pid_a, USER_A)
        check("api-manual-length-no-resurrect",
              code == 200 and proj.get("recipe") is None
              and proj.get("max_clip_sec") == 90, json.dumps(proj)[:200])
        code, res = req("PATCH", f"/api/projects/{pid_a}/clip-duration",
                        body={"max_clip_sec": 30}, email=USER_A)
        code, res = apply(pid_a, "podcast", USER_A)
        proj = get_project(pid_a, USER_A)
        check("api-reapply-restores-recipe",
              code == 200 and proj.get("recipe") == "podcast"
              and proj.get("max_clip_sec") == 90, json.dumps(proj)[:200])

        # --- Free plan: no plan gate on recipes ----------------------------
        # The Free plan's slug is "starter" (there is no "free" slug).
        code, up = upload_file("tests/media/test_en.mp4", plan="starter", email=USER_FREE)
        check("api-free-upload-202", code == 202, f"{code} {up}")
        pid_f = (up.get("project") or {}).get("id", "")
        check("api-free-project-ready", bool(wait_project_ready(pid_f, email=USER_FREE)), pid_f)
        code, res = apply(pid_f, "viral", USER_FREE)
        proj = get_project(pid_f, USER_FREE)
        check("api-free-apply-viral",
              code == 200 and proj.get("recipe") == "viral"
              and proj.get("max_clip_sec") == 15
              and proj.get("plan_slug") == "starter", f"{code} {json.dumps(res)[:200]}")

        # --- End to end: long video + Quick tips (30 s) --------------------
        long_path = os.path.join(tmp, "long.mp4")
        build_long_video(long_path, "tests/media/test_p2_en.mp4")
        code, up = upload_file(long_path, plan="creator", email=USER_A)
        check("api-long-upload-202", code == 202, f"{code} {up}")
        pid_b = (up.get("project") or {}).get("id", "")
        check("api-long-project-ready", bool(wait_project_ready(pid_b, email=USER_A)), pid_b)
        code, res = apply(pid_b, "quick-tips", USER_A)
        check("api-long-apply-quick-tips",
              code == 200 and res.get("settings", {}).get("max_clip_sec") == 30,
              f"{code} {json.dumps(res)[:200]}")
        code, an = req("POST", f"/api/projects/{pid_b}/analyze", body={}, email=USER_A)
        check("api-long-analyze-202", code == 202, f"{code} {an}")
        st = wait_job((an.get("job") or {}).get("id", ""), want_status="done", email=USER_A)
        check("api-long-analyze-done", st.get("status") == "done", json.dumps(st)[:300])
        code, analysis = req("GET", f"/api/projects/{pid_b}/analysis", email=USER_A)
        check("api-analysis-max-30",
              code == 200 and analysis.get("max_clip_sec") == 30
              and all((c.get("end", 0) - c.get("start", 0)) <= 30.01
                      for c in analysis.get("highlights", [])),
              f"{code} {json.dumps(analysis)[:300]}")
        # An over-long clip is clamped to the recipe's 30 s, not the
        # video's ~63 s length.
        code, saved = req("PATCH", f"/api/projects/{pid_b}/highlights",
                          body={"selected": [{"start": 0, "end": 60,
                                              "title": "Long moment", "reason": "test"}]},
                          email=USER_A)
        saved_clips = saved.get("selected", [])
        check("api-overlong-clip-clamped-30",
              code == 200 and len(saved_clips) == 1
              and abs((saved_clips[0]["end"] - saved_clips[0]["start"]) - 30.0) < 0.01,
              f"{code} {json.dumps(saved)[:300]}")
        code, rn = req("POST", f"/api/projects/{pid_b}/render",
                       body={"caption_code": "en"}, email=USER_A)
        check("api-render-202", code == 202, f"{code} {rn}")
        if code == 202:
            st = wait_job((rn.get("job") or {}).get("id", ""), want_status="done", email=USER_A)
            check("api-render-done", st.get("status") == "done", json.dumps(st)[:300])
            code, clips_body = req("GET", f"/api/projects/{pid_b}/clips", email=USER_A)
            clips = clips_body.get("clips", [])
            check("api-rendered-clips-max-30",
                  code == 200 and len(clips) >= 1 and all(
                      float(c.get("duration_sec") or 0) <= 30.01 for c in clips),
                  f"{code} {json.dumps(clips)[:300]}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        server_log.close()


if __name__ == "__main__":
    main()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)
