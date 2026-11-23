"""Highlight-accuracy tuning tests (user order 2026-11-22: correct
moments only, never useless clips).

Stdlib only; unit checks run in-process, then a live smoke check
runs its own uvicorn on port 8157 with ADMIN_TOKEN=<redacted> and
Supabase blanked:
  python tests/test_highlight_accuracy.py
Exits 0 only when every check passes. Prints a line per check.

No accuracy percentage is claimed anywhere here — there is no
ground truth to measure against. The checks assert the RULES
(one complete moment, hook up front, no filler/repeat/intro picks,
no overlap, segment boundaries, never empty), and the before/after
judgement on the two real transcripts lives in the evaluation
notes, not in this suite.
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
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PORT = 8157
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
USER = "accuracy@test.com"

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


def load_transcript(project_id):
    with open(f"data/analysis/{project_id}.json", encoding="utf-8") as f:
        data = json.load(f)
    return data["segments"], max(s["end"] for s in data["segments"])


def main():
    from app import ai_providers as ai_mod

    print("== unit: the AI prompt carries the accuracy rules ==")
    prompt = ai_mod._HIGHLIGHT_PROMPT.format(
        duration=300, max_clips=5, max_clip=60, transcript="x")
    check("prompt-one-complete-moment", "ONE complete moment" in prompt)
    check("prompt-stands-alone", "NO context from the rest of the video" in prompt)
    check("prompt-hook-first-3s", "hook in the first 3 seconds" in prompt.lower())
    check("prompt-reason-names-hook", "names the hook in the first 3 seconds" in prompt)
    for banned in ("like and subscribe", "sponsor", "dead air",
                   "filler-only", "repeated", "mid-sentence"):
        check(f"prompt-rejects-{banned}", banned in prompt.lower())
    check("prompt-max-still-60", "15 to 60 seconds" in prompt, prompt[:400])
    prompt180 = ai_mod._HIGHLIGHT_PROMPT.format(
        duration=300, max_clips=5, max_clip=180, transcript="x")
    check("prompt-max-180", "15 to 180 seconds" in prompt180)

    print("== unit: segment scoring rewards signal, penalises filler ==")
    strong = {"start": 0.0, "end": 12.0,
              "text": "The secret is simple, never start boring, always open with the most shocking moment first!"}
    filler = {"start": 0.0, "end": 12.0,
              "text": "Um, uh, you know, so yeah, um, uh, I mean, kind of, sort of, you know, basically um uh."}
    intro = {"start": 0.0, "end": 12.0,
             "text": "Welcome back everyone, hey guys, like and subscribe and hit the bell for more videos."}
    looped = {"start": 0.0, "end": 12.0,
              "text": "No no no no no no no, this is the word word word word word word word word."}
    tiny = {"start": 0.0, "end": 2.0, "text": "Yeah, Joey."}
    topics = frozenset({"secret", "pizza", "joey", "record"})
    check("score-strong-high", ai_mod._segment_score(strong, topics) >= 65,
          str(ai_mod._segment_score(strong, topics)))
    check("score-filler-low", ai_mod._segment_score(filler, topics) < 45,
          str(ai_mod._segment_score(filler, topics)))
    check("score-intro-low", ai_mod._segment_score(intro, topics) < 45,
          str(ai_mod._segment_score(intro, topics)))
    check("score-looped-low", ai_mod._segment_score(looped, topics) < 45,
          str(ai_mod._segment_score(looped, topics)))
    check("score-tiny-low", ai_mod._segment_score(tiny, topics) < 45,
          str(ai_mod._segment_score(tiny, topics)))
    check("score-capped-75", ai_mod._segment_score(strong, topics) <= 75)
    numbered = {"start": 0.0, "end": 12.0,
                "text": "He holds 50 world records and ate nine pounds of pizza in one sitting."}
    plain = {"start": 0.0, "end": 12.0,
             "text": "He walked over to the table and sat down next to the other people there."}
    check("score-numbers-beat-plain",
          ai_mod._segment_score(numbered, topics) > ai_mod._segment_score(plain, topics),
          f"{ai_mod._segment_score(numbered, topics)} vs {ai_mod._segment_score(plain, topics)}")

    print("== unit: local picker rejects filler when better picks exist ==")
    mixed = [
        {"start": 0.0, "end": 15.0,
         "text": "The secret is simple, never start boring, always open with the most shocking moment first!"},
        {"start": 30.0, "end": 45.0,
         "text": "Um, uh, you know, so yeah, um, uh, I mean, kind of, sort of, you know, basically um uh."},
        {"start": 60.0, "end": 75.0,
         "text": "Why does this work? Because the first three seconds decide everything, and most creators waste them!"},
        {"start": 90.0, "end": 105.0,
         "text": "Um uh you know, so yeah, I mean, basically, kind of, sort of, um uh, you know what I mean."},
        {"start": 120.0, "end": 135.0,
         "text": "Here is the best trick I learned, cut everything that does not earn its place, keep only the strongest lines!"},
    ]
    picks = ai_mod.local_highlights(mixed, 150.0, 5, 60.0)
    check("picker-filler-skipped",
          len(picks) > 0 and all(p["start"] not in (30.0, 90.0) for p in picks),
          json.dumps(picks)[:300])
    check("picker-filler-keeps-strong",
          any(p["start"] == 0.0 for p in picks) and any(p["start"] == 60.0 for p in picks),
          json.dumps(picks)[:300])
    check("picker-scores-capped",
          all(0 <= (p.get("score") or 0) <= 75 for p in picks), json.dumps(picks)[:200])
    check("picker-honest-reason",
          all("on-device rule" in (p.get("score_reason") or "") for p in picks),
          json.dumps(picks)[:200])

    print("== unit: low-density and looped speech are dropped ==")
    looped_segs = [
        {"start": float(i * 20), "end": float(i * 20 + 18),
         "text": " ".join(["word"] * 40)} for i in range(3)
    ] + [
        {"start": 60.0, "end": 78.0,
         "text": "The secret is simple, never start boring, always open with the most shocking moment first!"},
    ]
    picks = ai_mod.local_highlights(looped_segs, 100.0, 3, 60.0)
    check("picker-looped-skipped",
          len(picks) > 0 and all("word word" not in p["title"] for p in picks),
          json.dumps(picks)[:300])

    print("== unit: picks never overlap or sit next to each other ==")
    strong_segs = [
        {"start": float(i * 12), "end": float(i * 12 + 11),
         "text": "The secret is simple, never start boring, always open with the most shocking moment first!"}
        for i in range(12)
    ]
    picks = ai_mod.local_highlights(strong_segs, 150.0, 5, 60.0)
    check("picker-spread-nonempty", len(picks) > 0, json.dumps(picks)[:200])
    ok = True
    for a in picks:
        for b in picks:
            if a is b:
                continue
            if not (a["end"] + 10.0 <= b["start"] or b["end"] + 10.0 <= a["start"]):
                ok = False
    check("picker-no-overlap-10s-gap", ok, json.dumps(picks)[:300])
    check("picker-within-max",
          all(p["end"] - p["start"] <= 60.0 for p in picks), json.dumps(picks)[:200])

    print("== unit: near-duplicates are dropped ==")
    dupes = [
        {"start": 0.0, "end": 20.0, "title": "Why this pizza record matters",
         "reason": "r", "score": 80, "score_reason": "r"},
        {"start": 40.0, "end": 60.0, "title": "Why this pizza record matters here",
         "reason": "r", "score": 70, "score_reason": "r"},
        {"start": 80.0, "end": 100.0, "title": "A different moment entirely",
         "reason": "r", "score": 60, "score_reason": "r"},
    ]
    dup_segs = [
        {"start": 0.0, "end": 20.0,
         "text": "This is the largest slice of pizza in the entire world and it is six feet long."},
        {"start": 40.0, "end": 60.0,
         "text": "This is the largest slice of pizza in the entire world and it is six feet long, truly massive."},
        {"start": 80.0, "end": 100.0,
         "text": "Joey Chestnut is a freak of nature, the best eater in the entire world, no contest at all."},
    ]
    kept = ai_mod.filter_low_quality(dupes, dup_segs)
    check("filter-drops-duplicate-title", len(kept) == 2
          and kept[0]["start"] == 0.0 and kept[1]["start"] == 80.0,
          json.dumps(kept)[:300])

    print("== unit: the filter never empties the list ==")
    thin = [
        {"start": 0.0, "end": 20.0, "title": "Um uh", "reason": "r",
         "score": 30, "score_reason": "r"},
        {"start": 40.0, "end": 60.0, "title": "Yeah yeah", "reason": "r",
         "score": 20, "score_reason": "r"},
    ]
    thin_segs = [
        {"start": 0.0, "end": 20.0,
         "text": "Um uh you know so yeah um uh I mean kind of sort of you know basically um uh."},
        {"start": 40.0, "end": 60.0,
         "text": "Yeah yeah yeah yeah yeah yeah yeah yeah yeah yeah yeah yeah yeah yeah yeah."},
    ]
    kept = ai_mod.filter_low_quality(thin, thin_segs)
    check("filter-keeps-best-when-all-thin",
          len(kept) == 1 and kept[0]["start"] == 0.0, json.dumps(kept)[:300])
    check("filter-keeps-best-says-so",
          "Kept as the best available moment" in (kept[0].get("reason") or ""),
          kept[0].get("reason", ""))
    check("filter-empty-in-empty-out", ai_mod.filter_low_quality([], thin_segs) == [])

    print("== unit: AI picks are filtered too (mocked provider) ==")
    fake_segments = [
        {"start": 0.0, "end": 20.0,
         "text": "The secret is simple, never start boring, always open with the most shocking moment first!"},
        {"start": 30.0, "end": 50.0,
         "text": "Um uh you know so yeah um uh I mean kind of sort of you know basically um uh."},
        {"start": 60.0, "end": 80.0,
         "text": "Why does this work? Because the first three seconds decide everything, and most creators waste them!"},
    ]
    fake_ai = [
        {"start": 0.0, "end": 20.0, "title": "The secret", "reason": "r",
         "score": 88, "score_reason": "r"},
        {"start": 30.0, "end": 50.0, "title": "Um uh moment", "reason": "r",
         "score": 60, "score_reason": "r"},
        {"start": 0.0, "end": 20.0, "title": "The secret again", "reason": "r",
         "score": 85, "score_reason": "r"},
        {"start": 60.0, "end": 80.0, "title": "Why it works", "reason": "r",
         "score": 82, "score_reason": "r"},
    ]
    with patch.object(ai_mod.GeminiProvider, "suggest_highlights", return_value=fake_ai), \
         patch.object(ai_mod.GeminiProvider, "configured", return_value=True):
        h, src, err = ai_mod.suggest_highlights_with_fallback(fake_segments, 85.0, 5)
        check("chain-ai-filtered", src == "ai" and len(h) == 2
              and h[0]["start"] == 0.0 and h[1]["start"] == 60.0,
              f"{src} {json.dumps(h)[:300]}")
        check("chain-ai-filter-keeps-scores",
              all(x.get("score") and x["score"] > 75 for x in h), json.dumps(h)[:200])

    print("== unit: AI picks snap to segment boundaries ==")
    off_grid = [
        {"start": 3.0, "end": 7.7, "title": "Rounded", "reason": "r",
         "score": 75, "score_reason": "r"},
    ]
    grid_segs = [
        {"start": 0.0, "end": 2.7, "text": "Hello and welcome to short-sage."},
        {"start": 3.1, "end": 7.7,
         "text": "This video shows how to turn a long video into short viral clips."},
        {"start": 8.7, "end": 10.3, "text": "First, upload your video."},
    ]
    snapped = ai_mod._snap_to_boundaries(off_grid, grid_segs)
    check("snap-start-3.0-to-3.1", len(snapped) == 1 and snapped[0]["start"] == 3.1
          and snapped[0]["end"] == 7.7, json.dumps(snapped)[:200])
    with patch.object(ai_mod.GeminiProvider, "suggest_highlights", return_value=off_grid), \
         patch.object(ai_mod.GeminiProvider, "configured", return_value=True):
        h, src, err = ai_mod.suggest_highlights_with_fallback(grid_segs, 15.0, 5)
        check("chain-ai-snapped", src == "ai" and len(h) == 1
              and h[0]["start"] == 3.1 and h[0]["end"] == 7.7,
              f"{src} {json.dumps(h)[:200]}")

    print("== unit: AI over-long highlights are still clamped ==")
    v = ai_mod.validate_highlights(
        [{"start": 0, "end": 150, "title": "long one"}], 300.0, 5, 60.0)
    check("validate-clamps-60", len(v) == 1 and v[0]["end"] == 60.0
          and v[0].get("clamped") is True, json.dumps(v))

    print("== unit: picks land on segment boundaries (real transcripts) ==")
    for pid, label in (("5b4234f1-a7e0-4c50-84d3-eb65aac11da0", "mrbeast"),
                       ("3cd1d37e-4e96-4bca-873f-0cf34ae9709c", "ep11")):
        segs, dur = load_transcript(pid)
        starts = {round(s["start"], 2) for s in segs}
        ends = {round(s["end"], 2) for s in segs}
        picks = ai_mod.local_highlights(segs, dur, 5, 60.0)
        check(f"boundaries-{label}-nonempty", len(picks) > 0, json.dumps(picks)[:200])
        check(f"boundaries-{label}",
              all(round(p["start"], 2) in starts and round(p["end"], 2) in ends
                  for p in picks),
              json.dumps([(p["start"], p["end"]) for p in picks]))
        check(f"boundaries-{label}-scores-capped",
              all(0 <= (p.get("score") or 0) <= 75 for p in picks),
              json.dumps(picks)[:200])

    print("== api: fresh server on :8157 ==")
    admin_tmpdir = tempfile.mkdtemp(prefix="hlacc_admin_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=os.path.join(os.path.dirname(__file__), ".."), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        def req(method, path, body=None, headers=None):
            data = json.dumps(body).encode() if body is not None else None
            r = urllib.request.Request(BASE + path, data=data, method=method)
            if data:
                r.add_header("Content-Type", "application/json")
            for k, v in (headers or {}).items():
                r.add_header(k, v)
            if not any(k.lower() == "x-user-email" for k in (headers or {})):
                r.add_header("X-User-Email", USER)
            try:
                with urllib.request.urlopen(r, timeout=180) as resp:
                    return resp.status, json.loads(resp.read() or b"{}")
            except urllib.error.HTTPError as e:
                try:
                    return e.code, json.loads(e.read() or b"{}")
                except Exception:
                    return e.code, {}

        def upload_file(path, plan="creator", email=USER):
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

        def wait_job(job_id, want_status=None, timeout=300):
            deadline = time.time() + timeout
            last = {}
            while time.time() < deadline:
                code, last = req("GET", f"/api/jobs/{job_id}/progress")
                if code == 200 and (want_status is None or last.get("status") == want_status):
                    return last
                if code == 200 and last.get("status") == "failed":
                    return last
                time.sleep(2)
            return last

        def wait_project_ready(project_id, timeout=120):
            deadline = time.time() + timeout
            while time.time() < deadline:
                code, proj = req("GET", f"/api/projects/{project_id}")
                if code == 200 and proj.get("status") == "ready":
                    return proj
                time.sleep(2)
            return {}

        for _ in range(60):
            try:
                code, _ = req("GET", "/api/health")
                if code == 200:
                    break
            except Exception:
                pass
            time.sleep(1)
        check("admin-login-cookie", admin_login())
        code, _ = req("POST", "/api/admin/rate-limits/reset",
                      body={}, headers=ADMIN)
        check("api-rate-reset", code == 200, str(code))
        code, up = upload_file("tests/media/test_en.mp4", plan="creator")
        check("api-upload-202", code == 202, f"{code} {up}")
        pid = (up.get("project") or {}).get("id", "")
        check("api-project-ready", bool(wait_project_ready(pid)), pid)
        code, an = req("POST", f"/api/projects/{pid}/analyze", body={})
        check("api-analyze-202", code == 202, f"{code} {an}")
        st = wait_job((an.get("job") or {}).get("id", ""), want_status="done")
        check("api-analyze-done", st.get("status") == "done", json.dumps(st)[:300])
        code, analysis = req("GET", f"/api/projects/{pid}/analysis")
        highlights = analysis.get("highlights", [])
        segments = analysis.get("segments", [])
        status = analysis.get("ai_status")
        check("api-highlights-nonempty",
              len(highlights) > 0 and status in ("configured", "fallback"),
              f"status={status} n={len(highlights)}")
        check("api-recommendation-present",
              analysis.get("recommended_max_clip_sec") in (15, 30, 60, 90, 120, 180)
              and isinstance(analysis.get("recommended_reason"), str),
              json.dumps({k: analysis.get(k) for k in
                          ("recommended_max_clip_sec", "recommended_reason")}))
        starts = {round(float(s["start"]), 2) for s in segments}
        ends = {round(float(s["end"]), 2) for s in segments}
        check("api-highlights-on-boundaries",
              all(round(float(h["start"]), 2) in starts
                  and round(float(h["end"]), 2) in ends for h in highlights),
              json.dumps(highlights)[:300])
        check("api-highlights-within-max",
              all(float(h["end"]) - float(h["start"]) <= 60.0 for h in highlights),
              json.dumps(highlights)[:300])
        check("api-highlights-scores-sane",
              all(h.get("score") is None or 0 <= h["score"] <= 100 for h in highlights),
              json.dumps(highlights)[:200])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    print(f"\n== highlight-accuracy: {passed} passed, {failed} failed ==")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
