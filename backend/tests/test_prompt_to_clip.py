"""Prompt-to-clip / topic search tests (spec: docs/prompt-to-clip-spec.md).

Stdlib only; unit checks run in-process, then a live smoke check
runs its own uvicorn on port 8171 with ADMIN_TOKEN=<redacted>
Supabase blanked, all data dirs isolated to a temp dir:
  python tests/test_prompt_to_clip.py
Exits 0 only when every check passes. Prints a line per check.

Coverage: matcher unit checks (English / Telugu / Pashto fixtures,
no-match, stopwords-only, overlap dedup, window bounds, reasons
built from real words only) + live HTTP checks: English on a real
analysed video (including "make a clip" through PATCH /highlights
and one real render of a search-made clip); Telugu/Hindi exercise
the real low-confidence guard + forced-language re-analysis, then
search over seeded analyses — the repo's test_te/test_hi videos
do not transcribe into usable transcripts (repo-known; verified
by direct faster-whisper runs), so a real Telugu/Hindi transcript
cannot be produced from the fixtures; Pashto the same way (seeded
analysis), which also proves the unsupported-caption path.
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
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.moment_search import search_moments, tokenize_query  # noqa: E402
from app.moment_search import _STOPWORDS, _clean_token  # noqa: E402

PORT = 8171
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "ptc-admin-pass-1"
USER_EN = "ptc-en@test.com"
USER_TE = "ptc-te@test.com"
USER_HI = "ptc-hi@test.com"
USER_PS = "ptc-ps@test.com"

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
            cookie = resp.headers.get("Set-Cookie") or ""
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


# --- Fixtures ---------------------------------------------------------------
EN_SEGS = [
    {"start": 0, "end": 5, "text": "Welcome back to the show."},
    {"start": 5, "end": 12, "text": "Today we talk about saving money for your family."},
    {"start": 12, "end": 20, "text": "Money is not everything, but saving money early changes your life."},
    {"start": 20, "end": 28, "text": "Now let us cook dinner together."},
    {"start": 28, "end": 40, "text": "Investing is simple when you start small and stay patient."},
    {"start": 40, "end": 55, "text": "Investing every month builds real wealth over time."},
]
TE_SEGS = [
    {"start": 0, "end": 6, "text": "నమస్కారం, ఈ రోజు మనం డబ్బు గురించి మాట్లాడుకుందాం."},
    {"start": 6, "end": 14, "text": "డబ్బు ఆదా చేయడం చాలా ముఖ్యం."},
    {"start": 14, "end": 22, "text": "ఇప్పుడు వంట చేద్దాం."},
]
PS_SEGS = [
    {"start": 0, "end": 6, "text": "سلام، نن به د پیسو په اړه خبرې وکړو."},
    {"start": 6, "end": 14, "text": "پیسې سپمول ډیر مهم دي."},
    {"start": 14, "end": 22, "text": "اوس به ډوډۍ پخ کړو."},
]
# Seeded live fixtures (fit inside the test videos: te 13.28 s,
# hi 11.6 s). The repo's test_te/test_hi videos do not transcribe
# into usable transcripts (repo-known, test_virality_captions.py;
# verified here by direct faster-whisper runs: te detects as "la"
# at 0.23 with garbage segments, hi at 0.17 with none — the tiny
# model cannot read these fixtures). So the live Telugu/Hindi
# checks seed a realistic analysis after exercising the real
# guard + forced-language path, exactly like the Pashto check.
TE_SEED = [
    {"start": 0, "end": 6, "text": "నమస్కారం, ఈ రోజు మనం డబ్బు గురించి మాట్లాడుకుందాం."},
    {"start": 6, "end": 12, "text": "డబ్బు ఆదా చేయడం చాలా ముఖ్యం."},
]
HI_SEED = [
    {"start": 0, "end": 5, "text": "नमस्ते, आज हम पैसे के बारे में बात करेंगे."},
    {"start": 5, "end": 11, "text": "पैसे बचाना बहुत ज़रूरी है."},
]


def unit_checks():
    print("== unit: matcher ==")
    check("unit-en-stopwords-stripped",
          tokenize_query("the part where he talks about money") == ["money"])
    r = search_moments(EN_SEGS, 55, "the part where he talks about money")
    check("unit-en-money-finds-moment",
          len(r["matches"]) == 1 and r["matches"][0]["start"] == 5.0
          and "money" in r["matches"][0]["matched_terms"],
          json.dumps(r["matches"])[:300])
    check("unit-en-reason-from-real-words",
          r["matches"] and "money" in r["matches"][0]["reason"]
          and "3 times" in r["matches"][0]["reason"],
          r["matches"][0]["reason"] if r["matches"] else "")
    check("unit-en-invest-prefix-match",
          len(search_moments(EN_SEGS, 55, "invest")["matches"]) == 1
          and search_moments(EN_SEGS, 55, "invest")["matches"][0]["start"] == 28.0)
    check("unit-en-no-match-honest",
          search_moments(EN_SEGS, 55, "quantum physics")["matches"] == []
          and "No moment matched" in search_moments(EN_SEGS, 55, "quantum physics")["message"])
    check("unit-stopwords-only-honest",
          search_moments(EN_SEGS, 55, "the part where")["matches"] == []
          and "Try words" in search_moments(EN_SEGS, 55, "the part where")["message"])
    check("unit-empty-segments-honest",
          search_moments([], 55, "money")["matches"] == []
          and "No speech" in search_moments([], 55, "money")["message"])
    r = search_moments(TE_SEGS, 22, "డబ్బు ఆదా")
    check("unit-te-telugu-whole-words",
          len(r["matches"]) == 1 and "డబ్బు" in r["matches"][0]["matched_terms"]
          and "ఆదా" in r["matches"][0]["matched_terms"],
          json.dumps(r["matches"])[:300])
    check("unit-te-no-match",
          search_moments(TE_SEGS, 22, "క్రికెట్")["matches"] == [])
    r = search_moments(PS_SEGS, 22, "پیسې")
    check("unit-ps-pashto-match",
          len(r["matches"]) == 1 and r["matches"][0]["start"] == 6.0,
          json.dumps(r["matches"])[:200])
    # Windows: on segment boundaries, within the max clip length,
    # never shorter than 3 s; close matches merge into one moment.
    starts = {round(float(s["start"]), 2) for s in EN_SEGS}
    ends = {round(float(s["end"]), 2) for s in EN_SEGS}
    r = search_moments(EN_SEGS, 55, "money investing wealth")
    check("unit-windows-on-boundaries",
          all(round(m["start"], 2) in starts and round(m["end"], 2) in ends
              for m in r["matches"]),
          json.dumps(r["matches"])[:300])
    check("unit-windows-within-max",
          all(3.0 <= m["end"] - m["start"] <= 60.0 for m in r["matches"]),
          json.dumps(r["matches"])[:300])
    check("unit-close-matches-merge",
          len(search_moments(EN_SEGS, 55, "money")["matches"]) == 1)
    r = search_moments(EN_SEGS, 55, "money", max_clip_sec=15)
    check("unit-max-clip-sec-respected",
          all(m["end"] - m["start"] <= 15.0 for m in r["matches"]),
          json.dumps(r["matches"])[:200])


def main():
    unit_checks()
    print("== api: fresh server on :8171 ==")
    tmp = tempfile.mkdtemp(prefix="ptc_")
    admin_tmpdir = tempfile.mkdtemp(prefix="ptc_admin_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    # One tmp dir for every store (per-module vars win, else the
    # SHORTSAGE_DATA_DIR fallback) + isolated uploads, so nothing
    # here touches the live backend/data directory.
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

        def upload_file(path, plan="creator", email=USER_EN):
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
                if code == 200 and proj.get("status") == "ready":
                    return proj
                time.sleep(2)
            return {}

        def seed_analysis(pid, language, segments):
            """Write a realistic analysis file for a project (used
            where the repo's fixtures cannot be transcribed — see
            TE_SEED/HI_SEED). The search endpoint reads only this
            file + the project record."""
            path = os.path.join(tmp, "analysis", f"{pid}.json")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"language": language, "language_probability": 1.0,
                           "language_forced": True,
                           "segments": segments,
                           "text": " ".join(s["text"] for s in segments),
                           "highlights": [], "selected": [], "ai_status": "fallback",
                           "max_clips": 3}, f, ensure_ascii=False)

        def analyse_project(pid, email, forced_language=None):
            code, an = req("POST", f"/api/projects/{pid}/analyze",
                           body=({"language": forced_language} if forced_language else {}),
                           email=email)
            if code != 202:
                return None, f"analyze {code} {an}"
            st = wait_job((an.get("job") or {}).get("id", ""), want_status="done", email=email)
            if st.get("status") != "done":
                # Low-confidence detection is the designed guard: the
                # tiny model mis-detects these very short clips as
                # Latin at ~0.2 confidence. The designed recovery is
                # to pick the language and re-analyse (detection
                # bypassed) — exercise exactly that path here.
                if st.get("needs_language_choice") and forced_language is None:
                    retry_lang = {USER_TE: "te", USER_HI: "hi"}.get(email)
                    if retry_lang:
                        print(f"  (detection uncertain — re-analysing in {retry_lang})")
                        return analyse_project(pid, email, forced_language=retry_lang)
                return None, f"job {json.dumps(st)[:300]}"
            code, analysis = req("GET", f"/api/projects/{pid}/analysis", email=email)
            if code != 200:
                return None, f"analysis {code}"
            return analysis, ""

        def pick_word(segments):
            """A real word from the transcript (most frequent content
            word) — the prompt is then guaranteed to be answerable
            from what was actually said."""
            counts = Counter()
            for s in segments:
                for tok in str(s.get("text") or "").split():
                    clean = _clean_token(tok).casefold()
                    if len(clean) >= 4 and clean not in _STOPWORDS:
                        counts[clean] += 1
            return counts.most_common(1)[0][0] if counts else ""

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

        # --- English: real video, real transcription -------------------
        code, up = upload_file("tests/media/test_en.mp4", plan="creator", email=USER_EN)
        check("api-en-upload-202", code == 202, f"{code} {up}")
        pid_en = (up.get("project") or {}).get("id", "")
        check("api-en-project-ready", bool(wait_project_ready(pid_en, email=USER_EN)), pid_en)
        analysis_en, err = analyse_project(pid_en, USER_EN)
        check("api-en-analyzed", analysis_en is not None, err)
        if analysis_en is not None:
            segs = analysis_en.get("segments", [])
            dur = float((up.get("project") or {}).get("duration_sec") or 0)
            word = pick_word(segs)
            check("api-en-transcript-nonempty", len(segs) > 0 and bool(word),
                  f"segments={len(segs)} word={word!r}")
            code, res = req("POST", f"/api/projects/{pid_en}/search-moments",
                            body={"prompt": f"the part where they talk about {word}"},
                            email=USER_EN)
            check("api-en-search-200", code == 200, f"{code} {res}")
            m0 = (res.get("matches") or [None])[0]
            check("api-en-search-finds-real-word",
                  code == 200 and len(res.get("matches", [])) >= 1
                  and word in (m0 or {}).get("matched_terms", [])
                  and word in (m0 or {}).get("reason", ""),
                  json.dumps(res)[:300])
            check("api-en-match-within-video",
                  code == 200 and all(
                      0 <= m["start"] < m["end"] <= dur + 0.01
                      and m["end"] - m["start"] >= 3.0
                      for m in res.get("matches", [])),
                  json.dumps(res.get("matches"))[:300])
            check("api-en-caption-status-present",
                  res.get("caption_font_status") in ("native", "script", "unsupported"),
                  json.dumps(res)[:200])
            code, res2 = req("POST", f"/api/projects/{pid_en}/search-moments",
                             body={"prompt": "quantum physics zebra"},
                             email=USER_EN)
            check("api-en-no-match-honest",
                  code == 200 and res2.get("matches") == []
                  and "No moment matched" in res2.get("message", ""),
                  json.dumps(res2)[:200])
            code, res3 = req("POST", f"/api/projects/{pid_en}/search-moments",
                             body={"prompt": "the part where"},
                             email=USER_EN)
            check("api-en-stopwords-only-honest",
                  code == 200 and res3.get("matches") == []
                  and "Try words" in res3.get("message", ""),
                  json.dumps(res3)[:200])
            # Make a clip from the first match, then render it for real.
            if m0 is not None:
                selected = list(analysis_en.get("selected") or [])
                selected.append({"start": m0["start"], "end": m0["end"],
                                 "title": m0["title"], "reason": m0["reason"]})
                code, saved = req("PATCH", f"/api/projects/{pid_en}/highlights",
                                  body={"selected": selected}, email=USER_EN)
                check("api-en-make-clip-saved",
                      code == 200 and any(
                          abs(float(c.get("start") or 0) - m0["start"]) < 0.01
                          and abs(float(c.get("end") or 0) - m0["end"]) < 0.01
                          for c in saved.get("selected", [])),
                      f"{code} {json.dumps(saved)[:300]}")
                code, rn = req("POST", f"/api/projects/{pid_en}/render",
                               body={"caption_code": "en"}, email=USER_EN)
                check("api-en-render-search-clip-202", code == 202, f"{code} {rn}")
                if code == 202:
                    st = wait_job((rn.get("job") or {}).get("id", ""), want_status="done", email=USER_EN)
                    check("api-en-render-search-clip-done",
                          st.get("status") == "done", json.dumps(st)[:300])
                    code, clips_body = req("GET", f"/api/projects/{pid_en}/clips", email=USER_EN)
                    clips = clips_body.get("clips", [])
                    check("api-en-rendered-clip-is-search-moment",
                          code == 200 and any(
                              abs(float(c.get("start") or 0) - m0["start"]) < 0.6
                              and abs(float(c.get("end") or 0) - m0["end"]) < 0.6
                              for c in clips),
                          json.dumps(clips)[:300])

        # --- Errors ------------------------------------------------------
        code, res = req("POST", "/api/projects/nope/search-moments",
                        body={"prompt": "money"}, email=USER_EN)
        check("api-search-unknown-project-404", code == 404, str(code))
        code, up2 = upload_file("tests/media/test_en.mp4", plan="creator", email=USER_TE)
        pid_fresh = (up2.get("project") or {}).get("id", "")
        check("api-fresh-upload-202", code == 202, f"{code} {up2}")
        if wait_project_ready(pid_fresh, email=USER_TE):
            code, res = req("POST", f"/api/projects/{pid_fresh}/search-moments",
                            body={"prompt": "money"}, email=USER_TE)
            check("api-search-before-analysis-404", code == 404, f"{code} {res}")
        code, res = req("POST", f"/api/projects/{pid_en}/search-moments",
                        body={"prompt": "   "}, email=USER_EN)
        check("api-search-empty-prompt-422", code == 422, f"{code} {res}")

        # --- Telugu: guard + forced-language path, then seeded
        # Telugu transcript (the fixture does not transcribe — see
        # TE_SEED note above), Telugu prompt over HTTP --------------
        code, up = upload_file("tests/media/test_te.mp4", plan="creator", email=USER_TE)
        check("api-te-upload-202", code == 202, f"{code} {up}")
        pid_te = (up.get("project") or {}).get("id", "")
        check("api-te-project-ready", bool(wait_project_ready(pid_te, email=USER_TE)), pid_te)
        analysis_te, err = analyse_project(pid_te, USER_TE)
        check("api-te-analyzed", analysis_te is not None, err)
        if analysis_te is not None:
            check("api-te-language-is-telugu",
                  analysis_te.get("language") == "te",
                  f"lang={analysis_te.get('language')}")
            seed_analysis(pid_te, "te", TE_SEED)
            code, res = req("POST", f"/api/projects/{pid_te}/search-moments",
                            body={"prompt": "డబ్బు"}, email=USER_TE)
            check("api-te-search-finds-telugu-word",
                  code == 200 and len(res.get("matches", [])) >= 1
                  and "డబ్బు" in (res.get("matches", [{}])[0].get("matched_terms", [])),
                  json.dumps(res)[:300])
            check("api-te-search-reason-telugu",
                  code == 200 and res.get("matches")
                  and "డబ్బు" in res["matches"][0].get("reason", ""),
                  json.dumps(res.get("matches", [{}])[0])[:200])
            code, res = req("POST", f"/api/projects/{pid_te}/search-moments",
                            body={"prompt": "quantum physics"}, email=USER_TE)
            check("api-te-no-match-honest",
                  code == 200 and res.get("matches") == []
                  and "No moment matched" in res.get("message", ""))

        # --- Hindi: same shape as Telugu (guard + forced path,
        # then seeded Hindi transcript), Hindi prompt over HTTP ------
        code, up = upload_file("tests/media/test_hi.mp4", plan="creator", email=USER_HI)
        check("api-hi-upload-202", code == 202, f"{code} {up}")
        pid_hi = (up.get("project") or {}).get("id", "")
        check("api-hi-project-ready", bool(wait_project_ready(pid_hi, email=USER_HI)), pid_hi)
        analysis_hi, err = analyse_project(pid_hi, USER_HI)
        check("api-hi-analyzed", analysis_hi is not None, err)
        if analysis_hi is not None:
            check("api-hi-language-is-hindi",
                  analysis_hi.get("language") == "hi",
                  f"lang={analysis_hi.get('language')}")
            seed_analysis(pid_hi, "hi", HI_SEED)
            code, res = req("POST", f"/api/projects/{pid_hi}/search-moments",
                            body={"prompt": "पैसे"}, email=USER_HI)
            check("api-hi-search-finds-hindi-word",
                  code == 200 and len(res.get("matches", [])) >= 1
                  and "पैसे" in (res.get("matches", [{}])[0].get("matched_terms", [])),
                  json.dumps(res)[:300])
            code, res = req("POST", f"/api/projects/{pid_hi}/search-moments",
                            body={"prompt": "quantum physics"}, email=USER_HI)
            check("api-hi-no-match-honest",
                  code == 200 and res.get("matches") == []
                  and "No moment matched" in res.get("message", ""))

        # --- Pashto: seeded analysis (no Pashto test video exists) -----
        # The search reads only the saved analysis + project record,
        # so seeding the analysis file exercises the real endpoint
        # with Pashto transcript text and the unsupported font path.
        code, up = upload_file("tests/media/test_en.mp4", plan="creator", email=USER_PS)
        check("api-ps-upload-202", code == 202, f"{code} {up}")
        pid_ps = (up.get("project") or {}).get("id", "")
        check("api-ps-project-ready", bool(wait_project_ready(pid_ps, email=USER_PS)), pid_ps)
        code, proj = req("GET", f"/api/projects/{pid_ps}", email=USER_PS)
        dur_ps = float(proj.get("duration_sec") or 30)
        ps_segs = [dict(s) for s in PS_SEGS if float(s["end"]) <= dur_ps]
        analysis_path = os.path.join(tmp, "analysis", f"{pid_ps}.json")
        os.makedirs(os.path.dirname(analysis_path), exist_ok=True)
        with open(analysis_path, "w", encoding="utf-8") as f:
            json.dump({"language": "ps", "language_probability": 1.0,
                       "segments": ps_segs, "text": " ".join(s["text"] for s in ps_segs),
                       "highlights": [], "selected": [], "ai_status": "fallback",
                       "max_clips": 3}, f, ensure_ascii=False)
        code, res = req("POST", f"/api/projects/{pid_ps}/search-moments",
                        body={"prompt": "پیسې"}, email=USER_PS)
        check("api-ps-search-finds-pashto-word",
              code == 200 and len(res.get("matches", [])) >= 1,
              f"{code} {json.dumps(res)[:300]}")
        check("api-ps-caption-unsupported-shown",
              code == 200 and res.get("caption_font_status") == "unsupported"
              and "without burned-in captions" in res.get("caption_font_note", ""),
              json.dumps(res)[:300])
        if res.get("matches"):
            m0 = res["matches"][0]
            code, saved = req("PATCH", f"/api/projects/{pid_ps}/highlights",
                              body={"selected": [{"start": m0["start"], "end": m0["end"],
                                                  "title": m0["title"], "reason": m0["reason"]}]},
                              email=USER_PS)
            check("api-ps-make-clip-saved",
                  code == 200 and len(saved.get("selected", [])) == 1,
                  f"{code} {json.dumps(saved)[:200]}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    main()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)
