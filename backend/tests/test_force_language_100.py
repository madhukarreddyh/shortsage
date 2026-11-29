"""Force language to all 100 Scribe languages (point 3, 2026-11-26).

Proves the force-language option expanded from the old 26-code
caption-registry list to all 100 Scribe languages:
- validation accepts every Scribe code (including the 3 with no
  caption font: ps/sd/ku) and still rejects unknown codes (422 path),
  with region tags accepted as their base code (pt-BR -> pt);
- the Scribe engine receives the forced code for every case
  (fake Scribe HTTP server on loopback — no real call, no credits);
- the local engine takes 81 of the 100 and falls back to
  auto-detect with a plain note for the other 19 — never a failed
  job (stubbed model: no weights are loaded);
- a forced language flows into caption font resolution for all
  three font cases (native / script fallback / unsupported — the
  last still transcribes + keeps the SRT, with the reason on the
  clip, never a wrong font and never a crash);
- auto-detect (no forced language) is unchanged;
- GET /api/transcription/languages lists all 100 with their font
  status (own scratch uvicorn — nothing touches live data).

Run:  backend/.venv/bin/python backend/tests/test_force_language_100.py
Exits 0 only when every check passes.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Every data dir is isolated BEFORE any app module is imported, so
# no test write ever touches the live backend/data directory.
TMPDIR = tempfile.mkdtemp(prefix="force_lang_100_")
for var in ("SCRIBE", "SUBSCRIPTIONS", "USAGE_LIMITS", "TOPUPS",
            "CONNECTIONS", "FLAGS", "CAPTIONS", "ADMIN", "RATE_LIMITS"):
    os.environ[f"SHORTSAGE_{var}_DATA_DIR"] = TMPDIR
os.environ.pop("ELEVENLABS_API_KEY", None)
os.environ.pop("SHORTSAGE_SCRIBE_API_KEY", None)

ROOT = Path(__file__).resolve().parent.parent  # backend/
sys.path.insert(0, str(ROOT))

SCRIBE_PORT = 8156
API_PORT = 8171
os.environ["SHORTSAGE_SCRIBE_API_URL"] = f"http://127.0.0.1:{SCRIBE_PORT}/v1"

TEST_KEY = "sk_test_scribe_key_abcdefgh1234"
FREE_EMAIL = "free@test.com"
PAID_EMAIL = "paid@test.com"

CHECKS = 0
FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


# --- Fake Scribe server (loopback only, no real calls) ----------------------
# Echoes the requested language_code back as the detected language,
# so the test proves the forced code reached the engine.
FAKE = {"calls": [], "balance_calls": 0}


class FakeScribeHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output clean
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
            self._send_json(200, {"subscription": {
                "character_count": 1000, "character_limit": 10000}})
            return
        self._send_json(404, {"detail": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        m = re.search(rb'name="language_code"\r\n\r\n([a-z0-9-]+)', body)
        requested = m.group(1).decode() if m else None
        FAKE["calls"].append({"language_code": requested})
        if self.path != "/v1/speech-to-text":
            self._send_json(404, {"detail": "not found"})
            return
        lang = requested or "te"
        self._send_json(200, {
            "language_code": lang, "language_probability": 1.0,
            "text": "test words here",
            "words": [{"text": "test ", "start": 0.0, "end": 0.5, "type": "word"},
                      {"text": "words ", "start": 0.5, "end": 1.0, "type": "word"}],
        })


def make_wav() -> str:
    path = os.path.join(TMPDIR, "test.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)
    return path


# --- Scratch uvicorn for the public endpoint ---------------------------------
def req(method, path, body=None, headers=None):
    r = urllib.request.Request(f"http://127.0.0.1:{API_PORT}{path}", method=method)
    if body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"raw": e.read().decode(errors="replace")[:300]}
    except Exception as e:
        return 0, {"error": str(e)}


def kill_stale_server(port):
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return
    for line in out.splitlines():
        if f":{port} " in line or f":{port}\t" in line:
            for p in line.split():
                if p.startswith("pid="):
                    subprocess.run(["kill", p.split("=", 1)[1].strip(",")],
                                   capture_output=True, timeout=10)


def main() -> int:
    from app import captions as captions_mod  # noqa: E402
    from app import hybrid_stt as hybrid_mod  # noqa: E402
    from app import render as render_mod  # noqa: E402
    from app import stt as stt_mod  # noqa: E402
    from app import subscriptions as subscriptions_mod  # noqa: E402
    from app.transcription_settings import (  # noqa: E402
        supported_transcription_languages, validate_language)

    print("== force language: validation list (100 Scribe codes) ==")
    langs = supported_transcription_languages()
    check("list-is-100", len(langs) == 100, f"got {len(langs)}")
    check("list-matches-scribe-keys", langs == list(captions_mod.SCRIBE_LANGUAGES.keys()))
    check("list-has-unsupported-three",
          all(c in langs for c in ("ps", "sd", "ku")))
    check("list-has-former-26", all(
        c in langs for c in ("en", "hi", "te", "ta", "kn", "mr", "gu", "bn",
                             "pa", "ur", "es", "fr", "de", "pt", "ar", "ja",
                             "ko", "zh", "ru", "id", "tr", "vi", "th", "ml",
                             "or", "as")))
    bad_accepted = [c for c in langs if validate_language(c) != c]
    check("validate-accepts-all-100", not bad_accepted, str(bad_accepted[:5]))
    check("validate-normalises-case", validate_language("EN") == "en")
    check("validate-region-tag", validate_language("pt-BR") == "pt")
    check("validate-trims-space", validate_language(" te ") == "te")
    check("validate-none-is-auto", validate_language(None) is None)
    for bad in ("xx", "", "tl", "jw", "la", "english", "deu", "123"):
        try:
            validate_language(bad)
            check(f"validate-rejects-{bad!r}", False, "accepted")
        except ValueError as e:
            check(f"validate-rejects-{bad!r}",
                  "100 supported transcription languages" in str(e), str(e)[:120])

    print("== local engine: 81 forced, 19 fall back to auto-detect ==")
    unsupported = sorted(c for c in langs if not stt_mod.whisper_supports_language(c))
    check("whisper-unsupported-is-19", unsupported == [
        "ast", "ceb", "ff", "fil", "ga", "ig", "jv", "kea", "ku", "ky",
        "lg", "luo", "nso", "ny", "or", "umb", "wo", "xh", "zu"],
        str(unsupported))
    check("whisper-supported-is-81",
          sum(1 for c in langs if stt_mod.whisper_supports_language(c)) == 81)
    check("whisper-supports-none", stt_mod.whisper_supports_language(None) is True)
    eff, note = stt_mod.resolve_forced_language("zu")
    check("resolve-zu-falls-back", eff is None and note is not None
          and "Zulu" in note and "detected from the audio" in note, str(note))
    eff, note = stt_mod.resolve_forced_language("fil")
    check("resolve-fil-falls-back", eff is None and note is not None
          and "Filipino" in note, str(note))
    eff, note = stt_mod.resolve_forced_language("te")
    check("resolve-te-passes-through", eff == "te" and note is None)
    check("resolve-none-passes-through",
          stt_mod.resolve_forced_language(None) == (None, None))

    print("== local engine: stubbed decode honours the fallback ==")
    wav = make_wav()
    seen: dict = {}

    def fake_decode(model, wav_path, language=None):
        seen["language"] = language
        return {"language": language or "tl", "language_probability": 0.95,
                "language_forced": bool(language),
                "language_detection": "forced" if language else "detected",
                "segments": [{"start": 0.0, "end": 1.0, "text": "test", "words": []}],
                "text": "test"}

    orig_load = stt_mod._load_model_bounded
    orig_decode = stt_mod._transcribe_with_model
    stt_mod._load_model_bounded = lambda *a, **k: object()
    stt_mod._transcribe_with_model = fake_decode
    try:
        r = stt_mod.transcribe(wav, language="zu")
        check("stub-zu-detects-not-forces", seen["language"] is None
              and r["language_forced"] is False
              and r["language_detection"] == "detected"
              and "Zulu" in (r.get("language_note") or ""), str(r)[:200])
        check("stub-zu-note-plain-words",
              "Whisper" not in (r.get("language_note") or "")
              and "Scribe" not in (r.get("language_note") or ""))
        r = stt_mod.transcribe(wav, language="te")
        check("stub-te-forces", seen["language"] == "te"
              and r["language_forced"] is True
              and "language_note" not in r, str(r)[:200])
        r = stt_mod.transcribe(wav, language=None)
        check("stub-auto-detect-unchanged", seen["language"] is None
              and r["language_forced"] is False
              and "language_note" not in r, str(r)[:200])
    finally:
        stt_mod._load_model_bounded = orig_load
        stt_mod._transcribe_with_model = orig_decode

    print("== confidence guard still applies after the fallback ==")
    check("guard-flags-fallback-low-confidence",
          stt_mod.language_confidence_check(
              {"language": "tl", "language_probability": 0.5,
               "language_forced": False}, 0.80)["needs_language_choice"] is True)
    check("guard-passes-forced-low-confidence",
          stt_mod.language_confidence_check(
              {"language": "te", "language_probability": 0.5,
               "language_forced": True}, 0.80)["needs_language_choice"] is False)

    print("== Scribe engine: forced code reaches the engine (fake server) ==")
    server = ThreadingHTTPServer(("127.0.0.1", SCRIBE_PORT), FakeScribeHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        subscriptions_mod.set_plan(PAID_EMAIL, "creator", actor="test")
        hybrid_mod.set_settings({"api_key": TEST_KEY})
        check("scribe-key-configured", hybrid_mod.is_configured() is True)
        FAKE["calls"] = []
        r = hybrid_mod.transcribe_for_user(
            wav, PAID_EMAIL, language="ps", duration_sec=60,
            transcription_quality="pro")
        check("scribe-ps-receives-code",
              FAKE["calls"] and FAKE["calls"][0]["language_code"] == "ps",
              str(FAKE["calls"][:1]))
        check("scribe-ps-result", r["provider"] == "scribe"
              and r["language"] == "ps" and r["language_forced"] is True
              and r["fallback_reason"] is None, str(r)[:200])
        FAKE["calls"] = []
        r = hybrid_mod.transcribe_for_user(
            wav, PAID_EMAIL, language="zu", duration_sec=60,
            transcription_quality="pro")
        check("scribe-zu-receives-code",
              FAKE["calls"] and FAKE["calls"][0]["language_code"] == "zu",
              str(FAKE["calls"][:1]))
        check("scribe-zu-result", r["provider"] == "scribe"
              and r["language"] == "zu" and r["language_forced"] is True,
              str(r)[:200])
        FAKE["calls"] = []
        r = hybrid_mod.transcribe_for_user(
            wav, PAID_EMAIL, language=None, duration_sec=60,
            transcription_quality="pro")
        check("scribe-auto-detect-no-code",
              FAKE["calls"] and FAKE["calls"][0]["language_code"] is None,
              str(FAKE["calls"][:1]))
        check("scribe-auto-detect-result", r["provider"] == "scribe"
              and r["language_forced"] is False, str(r)[:200])
    finally:
        server.shutdown()

    print("== router: forced language + note pass through ==")
    calls: list = []

    def fake_whisper(wav_path, timeout_sec=None, language=None, model_name=None):
        calls.append({"language": language})
        return {"language": language or "en", "language_probability": 0.95,
                "language_forced": bool(language),
                "language_detection": "forced" if language else "detected",
                "language_note": "Transcription in Zulu was requested, but that language "
                                 "can't be forced for this transcription, so the language "
                                 "was detected from the audio instead.",
                "segments": [{"start": 0.0, "end": 1.0, "text": "hi", "words": []}],
                "text": "hi", "model": "tiny"}

    calls.clear()
    r = hybrid_mod.transcribe_for_user(wav, FREE_EMAIL, language="ps",
                                       transcription_quality="standard",
                                       whisper_fn=fake_whisper)
    check("router-passes-forced-ps", calls and calls[0]["language"] == "ps",
          str(calls[:1]))
    check("router-note-survives", "Zulu" in (r.get("language_note") or ""),
          str(r.get("language_note")))
    calls.clear()
    r = hybrid_mod.transcribe_for_user(wav, FREE_EMAIL, language=None,
                                       transcription_quality="standard",
                                       whisper_fn=fake_whisper)
    check("router-auto-detect-none", calls and calls[0]["language"] is None,
          str(calls[:1]))

    print("== forced language into caption font resolution ==")
    resolved = captions_mod.resolve_caption_font("te")
    check("font-native-te", resolved["status"] == "native"
          and resolved["font_family"], str(resolved)[:150])
    resolved = captions_mod.resolve_caption_font("zu")
    check("font-script-zu", resolved["status"] == "script"
          and resolved["script"] == "Latin"
          and resolved["font_file"] == "NotoSans-Bold.ttf", str(resolved)[:150])
    resolved = captions_mod.resolve_caption_font("ps")
    check("font-unsupported-ps", resolved["status"] == "unsupported"
          and resolved["font_family"] == "" and "burned-in captions" in resolved["message"],
          str(resolved)[:200])
    resolved = captions_mod.resolve_caption_font("ku")
    check("font-unsupported-ku-no-text", resolved["status"] == "unsupported",
          str(resolved)[:150])
    resolved = captions_mod.resolve_caption_font("ku", "salaam duniya")
    check("font-script-ku-latin-text", resolved["status"] == "script"
          and resolved["script"] == "latin", str(resolved)[:150])
    resolved = captions_mod.resolve_caption_font("fa")
    check("font-script-fa", resolved["status"] == "script"
          and resolved["script"] == "Arabic", str(resolved)[:150])
    ok, msg = render_mod.caption_allowed_for_plan("ps", "starter")
    check("render-allows-ps", ok is True, msg)
    ok, msg = render_mod.caption_allowed_for_plan("xx", "starter")
    check("render-refuses-unknown", ok is False, msg)

    print("== public endpoint: GET /api/transcription/languages ==")
    kill_stale_server(API_PORT)
    env = dict(os.environ)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(API_PORT)],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            code, _ = req("GET", "/api/health")
            if code == 200:
                break
            time.sleep(1)
        else:
            check("endpoint-server-up", False, "uvicorn did not become healthy")
            return 1
        code, data = req("GET", "/api/transcription/languages")
        check("endpoint-200", code == 200, f"got {code}: {str(data)[:200]}")
        items = data if isinstance(data, list) else []
        check("endpoint-100-items", len(items) == 100, f"got {len(items)}")
        check("endpoint-order-matches-scribe",
              [i.get("code") for i in items] == list(captions_mod.SCRIBE_LANGUAGES.keys()))
        by_code = {i.get("code"): i for i in items}
        check("endpoint-te-native", by_code.get("te", {}).get("font_status") == "native"
              and by_code.get("te", {}).get("native_name") == "తెలుగు",
              str(by_code.get("te"))[:200])
        check("endpoint-zu-script", by_code.get("zu", {}).get("font_status") == "script",
              str(by_code.get("zu"))[:200])
        check("endpoint-ps-unsupported",
              by_code.get("ps", {}).get("font_status") == "unsupported"
              and "burned-in captions" in (by_code.get("ps", {}).get("message") or ""),
              str(by_code.get("ps"))[:200])
        check("endpoint-shape", all(
            set(i.keys()) == {"code", "name", "native_name", "font_status",
                              "font_family", "message"} for i in items),
              str(items[0])[:200] if items else "no items")
        counts = {"native": 0, "script": 0, "unsupported": 0}
        for i in items:
            if i.get("font_status") in counts:
                counts[i["font_status"]] += 1
        check("endpoint-status-counts", counts == {"native": 34, "script": 63,
                                                   "unsupported": 3}, str(counts))
        check("endpoint-no-provider-names",
              not any(w in json.dumps(items) for w in
                      ("ElevenLabs", "Scribe", "Whisper", "Gemini")))
        code, st = req("GET", "/api/captions/font-status?code=zu")
        check("font-status-agrees-zu", code == 200 and st.get("status") == "script",
              str(st)[:150])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} passed")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
