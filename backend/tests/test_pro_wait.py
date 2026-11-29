"""Pro wait tests (spec: docs/pro-wait-spec.md).

Fake Scribe server (no real calls, no real credits), own uvicorn on
port 8181, all data dirs isolated to a temp dir. Unit checks run
in-process first, then live HTTP checks.

Run:  backend/.venv/bin/python backend/tests/test_pro_wait.py
Exits 0 only when every check passes. Prints a line per check.

Coverage:
- Unit: pro_available matrix (disabled / no key / cap / low
  characters still ok / ok), pro_wait_message copy (no provider names, no "Whisper"),
  pause/resume/use-lite/cancel on a real progress job, check_now
  throttle, sweep_once with the flag off converts to Lite.
- Live: cap hit -> waiting_for_pro (paid); Scribe down -> waiting
  (pro_error); low characters -> still Pro, no wait (the character
  allowance is the text-to-speech meter, not a Scribe balance);
  disabled / no key -> waiting (pro_unavailable); wait -> raise cap
  -> sweeper resumes -> Pro transcript; check-now resumes; cancel
  -> job cancelled + held minutes released; Lite-now -> Lite
  transcript + lite_accuracy_notice + taste NOT consumed; free Pro
  taste gets the same choice; Standard user unaffected (no wait);
  flag off -> old silent fallback; no "Whisper"/"Scribe"/
  "ElevenLabs" in any user-facing response; cross-account 403;
  409/404 when not waiting.
"""
import hashlib
import http.client
import json
import mimetypes
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PORT = 8181
FAKE_PORT = 8183
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test-admin-token-prowait"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "admin-pass-prowait-1"
TEST_KEY = "sk_test_scribe_key_prowait1234"

PAID = "prowait-paid@test.com"
PAID2 = "prowait-paid2@test.com"
PAID3 = "prowait-paid3@test.com"
PAID4 = "prowait-paid4@test.com"
PAID5 = "prowait-paid5@test.com"
PAID6 = "prowait-paid6@test.com"
PAID7 = "prowait-paid7@test.com"
FREE = "prowait-free@test.com"
OTHER = "prowait-other@test.com"

FORBIDDEN = ("whisper", "scribe", "elevenlabs")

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


def has_forbidden(obj) -> str | None:
    """First forbidden word found in a user-facing payload, or None."""
    text = json.dumps(obj, ensure_ascii=False).lower()
    for word in FORBIDDEN:
        if word in text:
            return word
    return None


# --- Fake Scribe ---------------------------------------------------------------

FAKE = {"stt_mode": "ok", "balance_remaining": 9000, "calls": [], "balance_calls": 0}


class FakeScribeHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/user/subscription":
            FAKE["balance_calls"] += 1
            remaining = FAKE["balance_remaining"]
            # Mirrors the real shape the allowance reader parses: the
            # character allowance (text-to-speech meter — NOT a Scribe
            # balance; Scribe is billed per audio hour, so a low
            # allowance never gates Pro). remaining = limit - used.
            self._send_json(200, {"subscription": {
                "character_count": 10000 - remaining, "character_limit": 10000}})
            return
        self._send_json(404, {"detail": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        FAKE["calls"].append({"path": self.path,
                              "api_key": self.headers.get("xi-api-key"),
                              "has_audio": len(body) > 0})
        if self.path != "/v1/speech-to-text":
            self._send_json(404, {"detail": "not found"})
            return
        mode = FAKE["stt_mode"]
        if mode == "error500":
            self._send_json(500, {"detail": "fake outage"})
            return
        if mode == "error429":
            self._send_json(429, {"detail": "fake rate limit"})
            return
        words = []
        text = "hello world this is a test"
        for i, w in enumerate(text.split()):
            words.append({"text": w, "start": round(i * 0.8, 2),
                          "end": round((i + 1) * 0.8, 2)})
        self._send_json(200, {"words": words, "text": text,
                              "language_code": "en", "language_probability": 0.95})


def start_fake_server():
    server = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeScribeHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def reset_fake(mode="ok", balance=9000):
    FAKE["stt_mode"] = mode
    FAKE["balance_remaining"] = balance
    FAKE["calls"] = []
    FAKE["balance_calls"] = 0


# --- Fixtures -------------------------------------------------------------------

def _run(cmd, timeout=180):
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:4])} failed: {(proc.stderr or '')[-400:]}")
    return proc


def build_video(d: Path) -> Path:
    """6 s tone video (440 Hz) — real speech is not needed: the fake
    Scribe answers for Pro, real Whisper transcribes the tone for Lite."""
    sr = 48000
    t = np.arange(int(sr * 6.0)) / sr
    tone = 0.4 * np.sin(2 * np.pi * 440.0 * t)
    wav_path = d / "tone.wav"
    with wave.open(str(wav_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(tone, -0.99, 0.99) * 32767).astype(np.int16).tobytes())
    out = d / "clip.mp4"
    _run(["ffmpeg", "-hide_banner", "-y",
          "-f", "lavfi", "-i", "color=c=black:s=360x640:r=25:d=6.0",
          "-i", str(wav_path), "-t", "6.0",
          "-c:v", "libx264", "-pix_fmt", "yuv420p",
          "-c:a", "aac", "-b:a", "128k", "-shortest", str(out)])
    return out


def _admin_credential_json():
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


# --- Unit checks (in-process) ----------------------------------------------------

def unit_checks(tmpdir: str):
    print("== unit: pro_available + messages + store ==")
    from app import flags as flags_mod  # noqa: E402
    from app import hybrid_stt as hybrid_mod  # noqa: E402
    from app import pro_wait as pro_wait_mod  # noqa: E402
    from app import progress as progress_mod  # noqa: E402

    # Baseline: key set, caps open, balance high.
    hybrid_mod.set_settings({"api_key": TEST_KEY, "enabled": True,
                             "max_scribe_minutes_per_user_per_day": 120,
                             "max_scribe_minutes_global_per_day": 3000})
    reset_fake(mode="ok", balance=9000)
    ok, reason = hybrid_mod.pro_available("u@test.com", 0.1)
    check("unit-pro-available-ok", ok and reason == "", f"{ok} {reason}")
    ok, reason = hybrid_mod.pro_available("u@test.com", 99999.0)
    check("unit-pro-available-cap", not ok and reason == "pro_limit", f"{ok} {reason}")
    reset_fake(mode="ok", balance=500)
    ok, reason = hybrid_mod.pro_available("u@test.com", 0.1)
    check("unit-pro-available-low-characters-ok", ok and reason == "",
          f"{ok} {reason}")
    reset_fake(mode="ok", balance=9000)
    hybrid_mod.set_settings({"enabled": False})
    ok, reason = hybrid_mod.pro_available("u@test.com", 0.1)
    check("unit-pro-available-disabled", not ok and reason == "pro_unavailable",
          f"{ok} {reason}")
    hybrid_mod.set_settings({"enabled": True, "clear_api_key": True})
    ok, reason = hybrid_mod.pro_available("u@test.com", 0.1)
    check("unit-pro-available-no-key", not ok and reason == "pro_unavailable",
          f"{ok} {reason}")
    hybrid_mod.set_settings({"api_key": TEST_KEY})
    ok, reason = hybrid_mod.pro_available("u@test.com", 0.1)
    check("unit-pro-available-back-ok", ok and reason == "", f"{ok} {reason}")

    # Copy: plain words, no provider names, no "Whisper".
    for code in ("pro_limit", "pro_unavailable", "pro_error", None):
        msg = hybrid_mod.pro_wait_message(code)
        check(f"unit-message-{code}-clean",
              has_forbidden(msg) is None and "ShortSage Pro" in msg, msg)
    check("unit-lite-notice-clean",
          has_forbidden(hybrid_mod.LITE_ACCURACY_NOTICE) is None
          and "ShortSage Lite" in hybrid_mod.LITE_ACCURACY_NOTICE
          and "may not be fully accurate" in hybrid_mod.LITE_ACCURACY_NOTICE,
          hybrid_mod.LITE_ACCURACY_NOTICE)
    check("unit-lite-choice-note-clean",
          has_forbidden(hybrid_mod.LITE_CHOICE_NOTE) is None
          and "ShortSage Lite" in hybrid_mod.LITE_CHOICE_NOTE,
          hybrid_mod.LITE_CHOICE_NOTE)

    # Store: pause / resume / use-lite / cancel on a real job.
    job = progress_mod.create_job("Unit video", user_email="u@test.com",
                                  project_id="unit-proj", duration_sec=6.0,
                                  kind="analyze")
    rec = pro_wait_mod.pause_job(job["id"], "unit-proj", "u@test.com", "pro_limit")
    check("unit-pause-record", rec["status"] == "waiting" and rec["reason"] == "pro_limit",
          json.dumps(rec)[:200])
    snap = progress_mod.get_job(job["id"])
    check("unit-pause-job-status",
          snap["status"] == "waiting_for_pro" and (snap.get("pro_wait") or {}).get("reason") == "pro_limit",
          json.dumps(snap)[:300])
    check("unit-pause-idempotent",
          pro_wait_mod.pause_job(job["id"], "unit-proj", "u@test.com", "pro_error")["job_id"] == job["id"]
          and len(pro_wait_mod.list_waiting()) == 1)
    resumed, reason, rec = pro_wait_mod.resume_wait("unit-proj", actor="unit")
    check("unit-resume", resumed and reason == ""
          and progress_mod.get_job(job["id"])["status"] == "queued",
          f"{resumed} {reason}")
    check("unit-resume-record", (rec or {}).get("status") == "resumed", json.dumps(rec)[:200])
    # Pause again, then Lite-now: quality flips, notice set, queued.
    pro_wait_mod.pause_job(job["id"], "unit-proj", "u@test.com", "pro_unavailable")
    ok, reason, rec = pro_wait_mod.use_lite("unit-proj")
    snap = progress_mod.get_job(job["id"])
    check("unit-use-lite", ok and snap["status"] == "queued"
          and progress_mod.JOBS[job["id"]].get("transcription_quality") == "standard"
          and progress_mod.JOBS[job["id"]].get("lite_accuracy_notice") is True,
          f"{ok} {reason} {json.dumps(snap)[:200]}")
    check("unit-use-lite-record", (rec or {}).get("status") == "used_lite"
          and (rec or {}).get("lite_notice") is True, json.dumps(rec)[:200])
    # Pause again, then cancel: job cancelled, record cancelled.
    pro_wait_mod.pause_job(job["id"], "unit-proj", "u@test.com", "pro_limit")
    ok, reason, rec = pro_wait_mod.cancel_wait("unit-proj")
    check("unit-cancel", ok and progress_mod.get_job(job["id"])["status"] == "cancelled"
          and (rec or {}).get("status") == "cancelled", f"{ok} {reason}")
    check("unit-not-waiting-ops",
          pro_wait_mod.resume_wait("unit-proj")[0] is False
          and pro_wait_mod.use_lite("unit-proj")[0] is False
          and pro_wait_mod.cancel_wait("unit-proj")[0] is False
          and pro_wait_mod.check_now("unit-proj")["reason"] == "not_waiting")
    # check_now throttle: make Pro unavailable (disabled), pause,
    # check once (not available, not throttled), check again at once
    # (throttled). Then re-enable and confirm a check resumes.
    hybrid_mod.set_settings({"enabled": False})
    pro_wait_mod.pause_job(job["id"], "unit-proj", "u@test.com", "pro_unavailable")
    first = pro_wait_mod.check_now("unit-proj")
    check("unit-check-now-unavailable", first["available"] is False
          and first["reason"] == "pro_unavailable" and first["throttled"] is False,
          json.dumps(first)[:200])
    second = pro_wait_mod.check_now("unit-proj")
    check("unit-check-now-throttled", second["throttled"] is True
          and second["available"] is False, json.dumps(second)[:200])
    hybrid_mod.set_settings({"enabled": True})
    # check_now is still throttled (30s window) — resume directly to
    # prove the wait clears once Pro is back.
    resumed, reason, rec = pro_wait_mod.resume_wait("unit-proj", actor="unit")
    check("unit-resume-after-reenable", resumed is True and reason == ""
          and (rec or {}).get("status") == "resumed", f"{resumed} {reason}")
    # Race (found by the deep-test loop, run 4): two threads resume
    # the same wait at once, and resume vs use-lite at once. Exactly
    # one wins; the loser sees "resumed", never job_gone, and the
    # record ends resumed/used_lite — never cancelled.
    import threading as _threading
    pro_wait_mod.pause_job(job["id"], "unit-proj", "u@test.com", "pro_limit")
    _race_results: list = []
    def _race_resume():
        _race_results.append(pro_wait_mod.resume_wait("unit-proj", actor="race"))
    _t1 = _threading.Thread(target=_race_resume)
    _t2 = _threading.Thread(target=_race_resume)
    _t1.start(); _t2.start(); _t1.join(); _t2.join()
    _wins = [r for r in _race_results if r[0] is True]
    _losses = [r for r in _race_results if r[0] is False]
    check("unit-race-resume-one-wins", len(_wins) == 1 and len(_losses) == 1,
          json.dumps([(w[0], w[1]) for w in _race_results]))
    check("unit-race-resume-loser-not-gone",
          _losses and _losses[0][1] == "not_waiting"
          and (_losses[0][2] or {}).get("status") == "resumed",
          json.dumps(_losses[0][1:] if _losses else None))
    check("unit-race-resume-record",
          (pro_wait_mod.get_wait("unit-proj") or {}).get("status") == "resumed")
    pro_wait_mod.pause_job(job["id"], "unit-proj", "u@test.com", "pro_limit")
    _race2: list = []
    def _race_lite():
        _race2.append(pro_wait_mod.use_lite("unit-proj"))
    def _race_resume2():
        _race2.append(pro_wait_mod.resume_wait("unit-proj", actor="race2"))
    _t1 = _threading.Thread(target=_race_lite)
    _t2 = _threading.Thread(target=_race_resume2)
    _t1.start(); _t2.start(); _t1.join(); _t2.join()
    _final = (pro_wait_mod.get_wait("unit-proj") or {}).get("status")
    check("unit-race-lite-vs-resume", _final in ("resumed", "used_lite"),
          f"final={_final} results={[(r[0], r[1]) for r in _race2]}")
    # Sweep with the flag off converts a waiting job to Lite.
    import json as _json
    with open(os.path.join(tmpdir, "feature_flags.json"), "w", encoding="utf-8") as f:
        _json.dump({"flags": {"pro_wait": False}}, f)
    check("unit-flag-off-reads", flags_mod.is_enabled("pro_wait") is False)
    pro_wait_mod.pause_job(job["id"], "unit-proj", "u@test.com", "pro_limit")
    out = pro_wait_mod.sweep_once()
    check("unit-sweep-flag-off-lite", out["used_lite"] == 1 and out["resumed"] == 0,
          json.dumps(out))
    with open(os.path.join(tmpdir, "feature_flags.json"), "w", encoding="utf-8") as f:
        _json.dump({"flags": {"pro_wait": True}}, f)
    check("unit-flag-on-reads", flags_mod.is_enabled("pro_wait") is True)
    # Sweeper start/stop (test hook — the live server runs its own).
    check("unit-sweeper-starts", pro_wait_mod.ensure_started(interval_seconds=30) is True)
    check("unit-sweeper-once", pro_wait_mod.ensure_started(interval_seconds=30) is False)
    pro_wait_mod.stop()


# --- Live checks (own uvicorn) -------------------------------------------------

def main():
    tmp = tempfile.mkdtemp(prefix="prowait_")
    admin_tmpdir = tempfile.mkdtemp(prefix="prowait_admin_")
    fx_dir = Path(tempfile.mkdtemp(prefix="prowait_fx_"))
    video = build_video(fx_dir)

    # Env for THIS process (unit checks import app modules below) and
    # for the server subprocess — identical tmp dirs, so in-process
    # set_plan / set_settings writes land where the server reads.
    os.environ["SHORTSAGE_DATA_DIR"] = tmp
    os.environ["SHORTSAGE_UPLOADS_DIR"] = os.path.join(tmp, "uploads")
    os.environ["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    os.environ["SHORTSAGE_SCRIBE_DATA_DIR"] = tmp
    os.environ["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = tmp
    os.environ["SHORTSAGE_CONNECTIONS_DATA_DIR"] = tmp
    os.environ["SHORTSAGE_FLAGS_DATA_DIR"] = tmp
    os.environ["SHORTSAGE_USAGE_LIMITS_DATA_DIR"] = tmp
    os.environ["SHORTSAGE_TOPUPS_DATA_DIR"] = tmp
    os.environ["SHORTSAGE_PRO_WAIT_DATA_DIR"] = tmp
    os.environ["SHORTSAGE_SCRIBE_API_URL"] = f"http://127.0.0.1:{FAKE_PORT}/v1"
    os.environ["SHORTSAGE_PRO_WAIT_SWEEP_ENABLED"] = "1"
    os.environ["SHORTSAGE_PRO_WAIT_SWEEP_INTERVAL_SEC"] = "5"
    os.environ.pop("ELEVENLABS_API_KEY", None)
    os.environ.pop("SHORTSAGE_SCRIBE_API_KEY", None)

    start_fake_server()
    unit_checks(tmp)

    # Extra unit check: a waiting job whose record is gone (server
    # restart wiped the in-memory jobs) ends the wait honestly.
    from app import pro_wait as pro_wait_mod  # noqa: E402
    from app import progress as progress_mod  # noqa: E402
    job2 = progress_mod.create_job("Gone video", user_email="u@test.com",
                                   project_id="gone-proj", duration_sec=6.0,
                                   kind="analyze")
    pro_wait_mod.pause_job(job2["id"], "gone-proj", "u@test.com", "pro_unavailable")
    del progress_mod.JOBS[job2["id"]]
    ok, reason, rec = pro_wait_mod.resume_wait("gone-proj", actor="unit")
    check("unit-job-gone", ok is False and reason == "job_gone"
          and (rec or {}).get("status") == "cancelled", f"{ok} {reason}")

    # Plans + Scribe baseline (in-process writes, server reads them).
    from app import hybrid_stt as hybrid_mod  # noqa: E402
    from app import subscriptions as subscriptions_mod  # noqa: E402
    for email in (PAID, PAID2, PAID3, PAID4, PAID5, PAID6, PAID7):
        subscriptions_mod.set_plan(email, "creator", actor="test")
    check("live-plan-paid-is-creator",
          subscriptions_mod.effective_plan(PAID).slug == "creator")
    check("live-plan-free-is-starter",
          subscriptions_mod.effective_plan(FREE).slug == "starter")
    hybrid_mod.set_settings({"api_key": TEST_KEY, "enabled": True,
                             "max_scribe_minutes_per_user_per_day": 120,
                             "max_scribe_minutes_global_per_day": 3000})
    reset_fake(mode="ok", balance=9000)

    print("== live: fresh server on :8181 ==")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    for var in ("CREDITS", "SUBSCRIPTIONS", "FLAGS", "VERSIONS", "PAYMENTS",
                "CONNECTIONS", "YOUTUBE", "TIKTOK", "ADMIN_AUDIT", "ADMIN",
                "WATERMARK", "RATIOS", "CAPTIONS", "EMAIL", "RATE_LIMITS",
                "MAINTENANCE", "REFERRALS", "DEVICES",
                "AUTH_METHODS", "RECOVERY_PIN", "COUNTRY", "TURNSTILE",
                "AI_PROVIDERS", "CUSTOM_AI", "BETA", "PAGES", "SOCIAL",
                "NOTIFICATIONS", "ANTICHEAT", "TOPUPS", "SCRIBE"):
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
        _live(video, tmp)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        server_log.close()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


def _live(video: Path, tmp: str):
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

    def reset_limits():
        code, _ = req("POST", "/api/admin/rate-limits/reset", body={}, headers=ADMIN)
        return code == 200

    def upload_file(path, plan="creator", email=PAID):
        boundary = uuid.uuid4().hex
        with open(path, "rb") as f:
            content = f.read()
        ctype = mimetypes.guess_type(str(path))[0] or "video/mp4"
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"{os.path.basename(path)}\"\r\nContent-Type: {ctype}\r\n\r\n"
        ).encode() + content + (
            f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\n{plan}\r\n--{boundary}--\r\n"
        ).encode()
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=180)
        conn.request("POST", "/api/upload", body=body,
                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                              "X-User-Email": email})
        resp = conn.getresponse()
        data = json.loads(resp.read() or b"{}")
        conn.close()
        return resp.status, data

    def wait_job(job_id, want, timeout=300, email=None):
        """Poll until the job reaches one of `want` (a set), fails,
        or times out. Returns the last snapshot."""
        deadline = time.time() + timeout
        last = {}
        while time.time() < deadline:
            code, last = req("GET", f"/api/jobs/{job_id}/progress", email=email)
            if code == 200 and last.get("status") in want:
                return last
            if code == 200 and last.get("status") == "failed":
                return last
            time.sleep(2)
        return last

    def wait_project_ready(project_id, timeout=180, email=None):
        deadline = time.time() + timeout
        while time.time() < deadline:
            code, proj = req("GET", f"/api/projects/{project_id}", email=email)
            if code == 200 and isinstance(proj, dict) and proj.get("status") == "ready":
                return proj
            time.sleep(2)
        return {}

    def make_project(email, plan="creator"):
        code, up = upload_file(video, plan=plan, email=email)
        pid = (up.get("project") or {}).get("id", "")
        if code not in (200, 201, 202) or not pid:
            return "", f"upload {code} {json.dumps(up)[:200]}"
        proj = wait_project_ready(pid, email=email)
        if proj.get("status") != "ready":
            return "", f"project never ready: {json.dumps(proj)[:200]}"
        return pid, ""

    def start_analysis(pid, email, quality=None, language=None):
        body = {}
        if quality:
            body["transcription_quality"] = quality
        if language:
            body["language"] = language
        code, res = req("POST", f"/api/projects/{pid}/analyze",
                        body=body or None, email=email)
        if code != 202:
            return None, f"analyze {code} {json.dumps(res)[:200]}"
        return (res.get("job") or {}).get("id", ""), ""

    def usage_used(email):
        code, u = req("GET", "/api/usage", email=email)
        try:
            return float((u.get("weekly") or {}).get("used") or 0)
        except (TypeError, ValueError):
            return -1.0

    def set_caps(global_cap=None, per_user_cap=None, enabled=None, clear_key=False,
                 set_key=False):
        from app import hybrid_stt as hybrid_mod
        patch = {}
        if global_cap is not None:
            patch["max_scribe_minutes_global_per_day"] = global_cap
        if per_user_cap is not None:
            patch["max_scribe_minutes_per_user_per_day"] = per_user_cap
        if enabled is not None:
            patch["enabled"] = enabled
        if clear_key:
            patch["clear_api_key"] = True
        if set_key:
            patch["api_key"] = TEST_KEY
        hybrid_mod.set_settings(patch)

    def set_flag_off():
        with open(os.path.join(tmp, "feature_flags.json"), "w", encoding="utf-8") as f:
            json.dump({"flags": {"pro_wait": False}}, f)

    def set_flag_on():
        with open(os.path.join(tmp, "feature_flags.json"), "w", encoding="utf-8") as f:
            json.dump({"flags": {"pro_wait": True}}, f)

    for _ in range(60):
        try:
            code, _ = req("GET", "/api/health")
            if code == 200:
                break
        except Exception:
            pass
        time.sleep(1)
    check("live-admin-login-cookie", admin_login())
    check("live-rate-reset", reset_limits())

    # --- S1: cap hit -> waiting, sweeper resumes when the cap lifts ---
    reset_fake(mode="ok", balance=9000)
    set_caps(global_cap=0.05)
    pid, err = make_project(PAID)
    check("s1-project-ready", bool(pid), err)
    job_id, err = start_analysis(pid, PAID, quality="pro")
    check("s1-analyze-queued", bool(job_id), err)
    snap = wait_job(job_id, {"waiting_for_pro"}, timeout=180, email=PAID)
    check("s1-job-waiting", snap.get("status") == "waiting_for_pro",
          json.dumps(snap)[:300])
    check("s1-job-pro-wait-field",
          (snap.get("pro_wait") or {}).get("reason") == "pro_limit", json.dumps(snap)[:300])
    code, wait = req("GET", f"/api/projects/{pid}/pro-wait", email=PAID)
    check("s1-get-wait", code == 200 and wait.get("status") == "waiting"
          and wait.get("reason") == "pro_limit"
          and "5:30 AM" in (wait.get("message") or ""), f"{code} {json.dumps(wait)[:300]}")
    check("s1-wait-copy-clean", has_forbidden(wait) is None, json.dumps(wait)[:300])
    check("s1-no-scribe-call", len(FAKE["calls"]) == 0, f"calls={len(FAKE['calls'])}")
    code, an = req("GET", f"/api/projects/{pid}/analysis", email=PAID)
    check("s1-no-analysis-yet", code == 404, f"{code}")
    # Lift the cap — the sweeper (5s tick) resumes the same job.
    set_caps(global_cap=3000)
    snap = wait_job(job_id, {"done"}, timeout=300, email=PAID)
    check("s1-sweeper-resumed-done", snap.get("status") == "done", json.dumps(snap)[:300])
    code, an = req("GET", f"/api/projects/{pid}/analysis", email=PAID)
    check("s1-analysis-pro", code == 200 and an.get("model") == "pro"
          and "hello world" in (an.get("text") or ""),
          f"{code} {json.dumps(an)[:300]}")
    check("s1-analysis-copy-clean", has_forbidden(an) is None, json.dumps(an)[:200])
    check("s1-scribe-called", len(FAKE["calls"]) >= 1, f"calls={len(FAKE['calls'])}")
    code, wait = req("GET", f"/api/projects/{pid}/pro-wait", email=PAID)
    check("s1-wait-resumed", code == 200 and wait.get("status") == "resumed",
          f"{code} {json.dumps(wait)[:200]}")
    reset_limits()

    # --- S2: Scribe down -> waiting (pro_error), check-now resumes ---
    reset_fake(mode="error500", balance=9000)
    set_caps(global_cap=3000)
    pid2, err = make_project(PAID2)
    check("s2-project-ready", bool(pid2), err)
    job2, err = start_analysis(pid2, PAID2, quality="pro")
    check("s2-analyze-queued", bool(job2), err)
    snap = wait_job(job2, {"waiting_for_pro"}, timeout=180, email=PAID2)
    check("s2-job-waiting-error", snap.get("status") == "waiting_for_pro"
          and (snap.get("pro_wait") or {}).get("reason") == "pro_error",
          json.dumps(snap)[:300])
    reset_fake(mode="ok", balance=9000)
    code, res = req("POST", f"/api/projects/{pid2}/pro-wait/check", body={}, email=PAID2)
    check("s2-check-now-resumes", code == 200 and res.get("available") is True,
          f"{code} {json.dumps(res)[:300]}")
    snap = wait_job(job2, {"done"}, timeout=300, email=PAID2)
    check("s2-done-pro", snap.get("status") == "done", json.dumps(snap)[:300])
    code, an = req("GET", f"/api/projects/{pid2}/analysis", email=PAID2)
    check("s2-analysis-pro", code == 200 and an.get("model") == "pro",
          f"{code} {json.dumps(an)[:200]}")
    reset_limits()

    # --- S3: low characters -> still Pro, no wait ---------------------
    # The character allowance is the text-to-speech meter, not a
    # Scribe balance: 500 characters remaining must NOT gate Pro.
    # (Was: low balance -> waiting (pro_unavailable) — that gate was
    # the Scribe balance misread, removed 2026-11-27.)
    reset_fake(mode="ok", balance=500)
    pid3, err = make_project(PAID3)
    check("s3-project-ready", bool(pid3), err)
    job3, err = start_analysis(pid3, PAID3, quality="pro")
    snap = wait_job(job3, {"done"}, timeout=300, email=PAID3)
    check("s3-low-characters-still-pro", snap.get("status") == "done",
          json.dumps(snap)[:300])
    code, an = req("GET", f"/api/projects/{pid3}/analysis", email=PAID3)
    check("s3-analysis-pro", code == 200 and an.get("model") == "pro",
          f"{code} {json.dumps(an)[:200]}")
    reset_limits()

    # --- S4: Pro disabled -> waiting; S5: no key -> waiting ---
    set_caps(enabled=False)
    pid4, err = make_project(PAID4)
    check("s4-project-ready", bool(pid4), err)
    job4, err = start_analysis(pid4, PAID4, quality="pro")
    snap = wait_job(job4, {"waiting_for_pro"}, timeout=180, email=PAID4)
    check("s4-disabled-waiting", snap.get("status") == "waiting_for_pro"
          and (snap.get("pro_wait") or {}).get("reason") == "pro_unavailable",
          json.dumps(snap)[:300])
    set_caps(enabled=True)
    code, res = req("POST", f"/api/projects/{pid4}/pro-wait/check", body={}, email=PAID4)
    check("s4-check-resumes", code == 200 and res.get("available") is True,
          f"{code} {json.dumps(res)[:200]}")
    snap = wait_job(job4, {"done"}, timeout=300, email=PAID4)
    check("s4-done-pro", snap.get("status") == "done", json.dumps(snap)[:300])
    reset_limits()
    set_caps(clear_key=True)
    pid5, err = make_project(PAID5)
    check("s5-project-ready", bool(pid5), err)
    job5, err = start_analysis(pid5, PAID5, quality="pro")
    snap = wait_job(job5, {"waiting_for_pro"}, timeout=180, email=PAID5)
    check("s5-no-key-waiting", snap.get("status") == "waiting_for_pro"
          and (snap.get("pro_wait") or {}).get("reason") == "pro_unavailable",
          json.dumps(snap)[:300])
    set_caps(set_key=True)
    code, res = req("POST", f"/api/projects/{pid5}/pro-wait/check", body={}, email=PAID5)
    check("s5-check-resumes", code == 200 and res.get("available") is True,
          f"{code} {json.dumps(res)[:200]}")
    snap = wait_job(job5, {"done"}, timeout=300, email=PAID5)
    check("s5-done-pro", snap.get("status") == "done", json.dumps(snap)[:300])
    reset_limits()

    # --- S6: cancel releases the held minutes ---
    set_caps(global_cap=0.05)
    used_before = usage_used(PAID6)
    pid6, err = make_project(PAID6)
    check("s6-project-ready", bool(pid6), err)
    job6, err = start_analysis(pid6, PAID6, quality="pro")
    snap = wait_job(job6, {"waiting_for_pro"}, timeout=180, email=PAID6)
    check("s6-waiting", snap.get("status") == "waiting_for_pro", json.dumps(snap)[:200])
    used_waiting = usage_used(PAID6)
    check("s6-reserve-held", used_waiting > used_before,
          f"before={used_before} waiting={used_waiting}")
    code, res = req("POST", f"/api/projects/{pid6}/pro-wait/cancel", body={}, email=PAID6)
    check("s6-cancel-ok", code == 200 and (res.get("wait") or {}).get("status") == "cancelled",
          f"{code} {json.dumps(res)[:200]}")
    snap = wait_job(job6, {"cancelled"}, timeout=60, email=PAID6)
    check("s6-job-cancelled", snap.get("status") == "cancelled", json.dumps(snap)[:200])
    used_after = usage_used(PAID6)
    check("s6-reserve-released", abs(used_after - used_before) < 0.01,
          f"before={used_before} after={used_after}")
    code, res = req("POST", f"/api/projects/{pid6}/analyze",
                    body={"transcription_quality": "pro"}, email=PAID6)
    check("s6-reanalyze-after-cancel", code == 202, f"{code} {json.dumps(res)[:200]}")
    set_caps(global_cap=3000)
    snap = wait_job((res.get("job") or {}).get("id", ""), {"done"}, timeout=300, email=PAID6)
    check("s6-reanalyze-done-pro", snap.get("status") == "done", json.dumps(snap)[:200])
    reset_limits()

    # --- S7: Lite-now -> Lite transcript + accuracy notice ---
    reset_fake(mode="ok", balance=9000)
    set_caps(global_cap=0.05)
    pid7, err = make_project(PAID7)
    check("s7-project-ready", bool(pid7), err)
    job7, err = start_analysis(pid7, PAID7, quality="pro", language="en")
    snap = wait_job(job7, {"waiting_for_pro"}, timeout=180, email=PAID7)
    check("s7-waiting", snap.get("status") == "waiting_for_pro", json.dumps(snap)[:200])
    calls_before = len(FAKE["calls"])
    code, res = req("POST", f"/api/projects/{pid7}/pro-wait/use-lite", body={}, email=PAID7)
    check("s7-use-lite-ok", code == 200 and (res.get("wait") or {}).get("status") == "used_lite",
          f"{code} {json.dumps(res)[:200]}")
    check("s7-use-lite-copy-clean", has_forbidden(res) is None, json.dumps(res)[:300])
    snap = wait_job(job7, {"done"}, timeout=300, email=PAID7)
    check("s7-done-lite", snap.get("status") == "done", json.dumps(snap)[:300])
    code, an = req("GET", f"/api/projects/{pid7}/analysis", email=PAID7)
    check("s7-analysis-lite", code == 200 and an.get("model") == "standard"
          and an.get("lite_accuracy_notice") is True and an.get("text") is not None,
          f"{code} {json.dumps(an)[:300]}")
    check("s7-analysis-copy-clean", has_forbidden(an) is None, json.dumps(an)[:200])
    check("s7-no-scribe-call", len(FAKE["calls"]) == calls_before,
          f"before={calls_before} after={len(FAKE['calls'])}")
    set_caps(global_cap=3000)
    reset_limits()

    # --- S8: free Pro taste gets the same choice; taste NOT consumed ---
    set_caps(global_cap=0.05)
    pid8, err = make_project(FREE, plan="starter")
    check("s8-project-ready", bool(pid8), err)
    job8, err = start_analysis(pid8, FREE, quality="pro", language="en")
    check("s8-analyze-queued-not-402", bool(job8), err)
    snap = wait_job(job8, {"waiting_for_pro"}, timeout=180, email=FREE)
    check("s8-free-taste-waiting", snap.get("status") == "waiting_for_pro",
          json.dumps(snap)[:300])
    code, qs = req("GET", "/api/transcription-quality", email=FREE)
    check("s8-taste-unused-while-waiting", code == 200 and qs.get("taste_used") is False,
          f"{code} {json.dumps(qs)[:200]}")
    code, res = req("POST", f"/api/projects/{pid8}/pro-wait/use-lite", body={}, email=FREE)
    check("s8-use-lite-ok", code == 200, f"{code} {json.dumps(res)[:200]}")
    snap = wait_job(job8, {"done"}, timeout=300, email=FREE)
    check("s8-done-lite", snap.get("status") == "done", json.dumps(snap)[:300])
    code, an = req("GET", f"/api/projects/{pid8}/analysis", email=FREE)
    check("s8-analysis-lite-notice", code == 200
          and an.get("lite_accuracy_notice") is True, f"{code} {json.dumps(an)[:200]}")
    code, qs = req("GET", "/api/transcription-quality", email=FREE)
    check("s8-taste-still-unused", code == 200 and qs.get("taste_used") is False,
          f"{code} {json.dumps(qs)[:200]}")
    set_caps(global_cap=3000)
    reset_limits()

    # --- S9: Standard user unaffected (no wait, straight to Lite) ---
    set_caps(global_cap=0.05)
    pid9, err = make_project(PAID)
    check("s9-project-ready", bool(pid9), err)
    job9, err = start_analysis(pid9, PAID, quality="standard", language="en")
    snap = wait_job(job9, {"done"}, timeout=300, email=PAID)
    check("s9-standard-done-no-wait", snap.get("status") == "done"
          and snap.get("pro_wait") is None, json.dumps(snap)[:300])
    code, wait = req("GET", f"/api/projects/{pid9}/pro-wait", email=PAID)
    check("s9-no-wait-record", code == 404, f"{code}")
    code, an = req("GET", f"/api/projects/{pid9}/analysis", email=PAID)
    check("s9-analysis-lite", code == 200 and an.get("model") == "standard"
          and an.get("lite_accuracy_notice") is not True, f"{code} {json.dumps(an)[:200]}")
    set_caps(global_cap=3000)
    reset_limits()

    # --- S10: flag off -> old silent fallback ---
    set_flag_off()
    set_caps(global_cap=0.05)
    pid10, err = make_project(PAID2)
    check("s10-project-ready", bool(pid10), err)
    job10, err = start_analysis(pid10, PAID2, quality="pro", language="en")
    snap = wait_job(job10, {"done"}, timeout=300, email=PAID2)
    check("s10-flag-off-silent-lite", snap.get("status") == "done"
          and snap.get("pro_wait") is None, json.dumps(snap)[:300])
    code, wait = req("GET", f"/api/projects/{pid10}/pro-wait", email=PAID2)
    check("s10-no-wait-record", code == 404, f"{code}")
    set_flag_on()
    set_caps(global_cap=3000)
    reset_limits()

    # --- S11: cross-account 403 + 409/404 when not waiting ---
    set_caps(global_cap=0.05)
    pid11, err = make_project(PAID3)
    check("s11-project-ready", bool(pid11), err)
    job11, err = start_analysis(pid11, PAID3, quality="pro")
    snap = wait_job(job11, {"waiting_for_pro"}, timeout=180, email=PAID3)
    check("s11-waiting", snap.get("status") == "waiting_for_pro", json.dumps(snap)[:200])
    code, _ = req("GET", f"/api/projects/{pid11}/pro-wait", email=OTHER)
    check("s11-cross-account-get-403", code == 403, f"{code}")
    code, _ = req("POST", f"/api/projects/{pid11}/pro-wait/use-lite", body={}, email=OTHER)
    check("s11-cross-account-lite-403", code == 403, f"{code}")
    code, _ = req("POST", f"/api/projects/{pid11}/pro-wait/check", body={}, email=OTHER)
    check("s11-cross-account-check-403", code == 403, f"{code}")
    code, _ = req("POST", f"/api/projects/{pid11}/pro-wait/cancel", body={}, email=OTHER)
    check("s11-cross-account-cancel-403", code == 403, f"{code}")
    # 409s on a project that never waited.
    code, _ = req("POST", f"/api/projects/{pid9}/pro-wait/check", body={}, email=PAID)
    check("s11-check-not-waiting-409", code == 409, f"{code}")
    code, _ = req("POST", f"/api/projects/{pid9}/pro-wait/use-lite", body={}, email=PAID)
    check("s11-lite-not-waiting-409", code == 409, f"{code}")
    code, _ = req("POST", f"/api/projects/{pid9}/pro-wait/cancel", body={}, email=PAID)
    check("s11-cancel-not-waiting-409", code == 409, f"{code}")
    code, _ = req("GET", "/api/projects/does-not-exist/pro-wait", email=PAID)
    check("s11-unknown-project-404", code == 404, f"{code}")
    # Clean up: cancel pid11's wait so no job is left waiting.
    set_caps(global_cap=3000)
    code, res = req("POST", f"/api/projects/{pid11}/pro-wait/cancel", body={}, email=PAID3)
    check("s11-cleanup-cancel", code == 200, f"{code} {json.dumps(res)[:200]}")


if __name__ == "__main__":
    main()
