"""Hybrid STT tests for ShortSage (Step 2, 2026-11-25).

Proves the Free->Whisper / Paid->Scribe routing, ALL languages on
ALL plans (no language gate — user decision 2026-11-25), the
low-confidence prompt (not a refusal), Scribe failure fallback, key
secrecy, Scribe minutes counted against the SAME weekly pool, and
the cost caps — all against a FAKE Scribe HTTP server on loopback.
No real Scribe call is ever made and no real credits are ever spent.

Run:  backend/.venv/bin/python backend/tests/test_hybrid_stt.py
Exits 0 only when every check passes.
"""
import json
import logging
import os
import re
import sys
import tempfile
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Every data dir is isolated BEFORE any app module is imported, so
# no test write ever touches the live backend/data directory.
TMPDIR = tempfile.mkdtemp(prefix="hybrid_stt_")
os.environ["SHORTSAGE_SCRIBE_DATA_DIR"] = TMPDIR
os.environ["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = TMPDIR
os.environ["SHORTSAGE_USAGE_LIMITS_DATA_DIR"] = TMPDIR
os.environ["SHORTSAGE_TOPUPS_DATA_DIR"] = TMPDIR
os.environ["SHORTSAGE_CONNECTIONS_DATA_DIR"] = TMPDIR
os.environ.pop("ELEVENLABS_API_KEY", None)
os.environ.pop("SHORTSAGE_SCRIBE_API_KEY", None)

ROOT = Path(__file__).resolve().parent.parent  # backend/
sys.path.insert(0, str(ROOT))

PORT = 8155
os.environ["SHORTSAGE_SCRIBE_API_URL"] = f"http://127.0.0.1:{PORT}/v1"

TEST_KEY = "sk_test_scribe_key_abcdefgh1234"
FREE_EMAIL = "free@test.com"
PAID_EMAIL = "paid@test.com"

# Fake-server behaviour, flipped per test.
FAKE = {"stt_mode": "ok", "balance_remaining": 9000, "calls": [], "balance_calls": 0,
        "fail_v3": False}


def _parse_multipart(body: bytes) -> dict:
    """Minimal multipart reader for the fake: returns the uploaded
    file name + content-type and the plain form fields (model_id,
    diarize, tag_audio_events, timestamps_granularity,
    language_code). The real Scribe request is verified from these —
    FLAC file, v3 model id, diarization + audio events off."""
    text = body.decode("utf-8", errors="replace")
    out = {"file_name": "", "file_content_type": "", "fields": {}}
    m = re.search(r'filename="([^"]+)"', text)
    if m:
        out["file_name"] = m.group(1)
    m = re.search(r'filename="[^"]+"\r\nContent-Type: ([^\r\n]+)', text)
    if m:
        out["file_content_type"] = m.group(1).strip()
    for name in ("model_id", "diarize", "tag_audio_events",
                 "timestamps_granularity", "language_code"):
        m = re.search(r'name="%s"\r\n\r\n([^\r\n]+)' % name, text)
        if m:
            out["fields"][name] = m.group(1).strip()
    return out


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
            remaining = FAKE["balance_remaining"]
            self._send_json(200, {"subscription": {
                "character_count": 10000 - remaining, "character_limit": 10000}})
            return
        self._send_json(404, {"detail": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        parts = _parse_multipart(body)
        FAKE["calls"].append({
            "path": self.path,
            "api_key": self.headers.get("xi-api-key"),
            "has_audio": len(body) > 0,
            "file_name": parts["file_name"],
            "file_content_type": parts["file_content_type"],
            "fields": parts["fields"],
        })
        if self.path != "/v1/speech-to-text":
            self._send_json(404, {"detail": "not found"})
            return
        if FAKE.get("fail_v3") and parts["fields"].get("model_id") == "scribe_v3":
            # v3 down, v2 still up — the client must retry with v2.
            self._send_json(500, {"detail": "v3 down"})
            return
        mode = FAKE["stt_mode"]
        if mode == "fail500":
            self._send_json(500, {"detail": "boom"})
            return
        if mode == "fail402":
            self._send_json(402, {"detail": "insufficient credits"})
            return
        if mode == "fr":
            # Same words, detected as French (high confidence) — for
            # the free-taste test: French must now transcribe fine
            # and consume the taste (no language gate).
            self._send_json(200, {
                "language_code": "fr", "language_probability": 0.97,
                "text": "bonjour monde",
                "words": [{"text": "bonjour ", "start": 0.0, "end": 1.5, "type": "word"}],
            })
            return
        if mode == "garbage":
            raw = b"not json at all"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if mode == "spaceless":
            # Live bug (2026-11-25): real Scribe word texts carry NO
            # spaces — Telugu words arrive run together. The segment
            # text must still come out spaced; the payload's own
            # `text` field is already spaced.
            words = []
            t = 0.0
            for w in ["మూడు", "ఉత్తం", "కుడి", "సాహసం", "గత"]:
                words.append({"text": w, "start": round(t, 2),
                              "end": round(t + 0.4, 2), "type": "word"})
                t += 0.5
            self._send_json(200, {
                "language_code": "te", "language_probability": 1.0,
                "text": "మూడు ఉత్తం కుడి సాహసం గత",
                "words": words,
            })
            return
        if mode == "textonly":
            # No word timestamps at all: the fallback segment must use
            # the payload's own `text` field verbatim (never re-spaced).
            self._send_json(200, {
                "language_code": "te", "language_probability": 1.0,
                "text": "మూడు ఉత్తం కుడి సాహసం గత",
                "words": [],
            })
            return
        # ok: 60 seconds of fake Telugu speech, word timestamps.
        words = []
        t = 0.0
        text_words = ["namaste", "idi", "oka", "pariksha", "audio", "clip", "anu"]
        for i in range(30):
            w = text_words[i % len(text_words)]
            words.append({"text": w + " ", "start": round(t, 2), "end": round(t + 1.5, 2), "type": "word"})
            t += 2.0
        self._send_json(200, {
            "language_code": "te", "language_probability": 0.97,
            "text": " ".join(w["text"].strip() for w in words),
            "words": words,
        })


def start_fake_server():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), FakeScribeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


# Imports AFTER the env overrides above.
from app import hybrid_stt as hybrid_mod  # noqa: E402
from app import stt as stt_mod  # noqa: E402 — low-confidence guard check
from app import subscriptions as subscriptions_mod  # noqa: E402
from app import usage_limits as usage_mod  # noqa: E402

CHECKS = 0
FAILURES: list[str] = []
WHISPER_CALLS: list[dict] = []
DETECTED_LANG = {"lang": "en"}
DETECTED_PROB = {"prob": 0.95}


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def fake_whisper(wav_path, timeout_sec=None, language=None, model_name=None):
    """Deterministic stand-in for stt.transcribe — never loads a model."""
    WHISPER_CALLS.append({"language": language})
    lang = language or DETECTED_LANG["lang"]
    return {
        "language": lang, "language_probability": DETECTED_PROB["prob"],
        "language_forced": bool(language),
        "language_detection": "forced" if language else "detected",
        "segments": [{"start": 0.0, "end": 5.0, "text": "hello world", "words": []}],
        "text": "hello world", "model": "tiny",
    }


def make_wav() -> str:
    path = os.path.join(TMPDIR, "test.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)
    return path


def reset_fake(mode="ok", balance=9000, fail_v3=False):
    FAKE["stt_mode"] = mode
    FAKE["balance_remaining"] = balance
    FAKE["fail_v3"] = fail_v3
    FAKE["calls"] = []
    FAKE["balance_calls"] = 0
    WHISPER_CALLS.clear()


def main() -> None:
    print("== hybrid STT tests (fake Scribe server, no real calls) ==")
    server = start_fake_server()
    wav = make_wav()
    try:
        # Plans: free user stays Starter, paid user is Creator.
        subscriptions_mod.set_plan(PAID_EMAIL, "creator", actor="test")
        check("plan-free-is-starter",
              subscriptions_mod.effective_plan(FREE_EMAIL).slug == "starter")
        check("plan-paid-is-creator",
              subscriptions_mod.effective_plan(PAID_EMAIL).slug == "creator")

        print("-- settings + key secrecy --")
        check("not-configured-without-key", hybrid_mod.is_configured() is False)
        pub = hybrid_mod.public_settings()
        check("public-has-no-key-field", "api_key" not in pub and "api_key_enc" not in pub,
              json.dumps(pub)[:200])
        saved = hybrid_mod.set_settings({"api_key": TEST_KEY})
        check("configured-after-set", hybrid_mod.is_configured() is True)
        check("hint-masked", saved["api_key_hint"].endswith(TEST_KEY[-4:])
              and TEST_KEY not in saved["api_key_hint"]
              and set(saved["api_key_hint"][:-4]) == {"*"}, saved["api_key_hint"])
        check("hint-in-public", hybrid_mod.public_settings()["api_key_hint"].endswith(TEST_KEY[-4:]))
        with open(os.path.join(TMPDIR, "scribe_settings.json"), encoding="utf-8") as f:
            raw_settings = f.read()
        check("key-encrypted-at-rest", TEST_KEY not in raw_settings
              and "enc:v1:" in raw_settings, raw_settings[:200])
        check("key-readable-internally", hybrid_mod.get_api_key() == TEST_KEY)

        # Log capture: the key must never appear in any log record.
        records: list[str] = []

        class _Cap(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        cap = _Cap()
        logging.getLogger("shortsage.hybrid_stt").addHandler(cap)
        logging.getLogger("shortsage.hybrid_stt").setLevel(logging.WARNING)

        print("-- routing: free -> Whisper, paid -> Scribe --")
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, FREE_EMAIL, language="te", whisper_fn=fake_whisper)
        check("free-uses-whisper", out.get("provider") == "whisper", str(out.get("provider")))
        check("free-whisper-called", len(WHISPER_CALLS) == 1 and len(FAKE["calls"]) == 0)
        check("free-no-fallback-reason", out.get("fallback_reason") is None)

        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper)
        check("paid-uses-scribe", out.get("provider") == "scribe", str(out.get("provider")))
        check("paid-scribe-called", len(FAKE["calls"]) == 1 and len(WHISPER_CALLS) == 0,
              f"scribe={len(FAKE['calls'])} whisper={len(WHISPER_CALLS)}")
        check("scribe-key-sent", FAKE["calls"][0]["api_key"] == TEST_KEY)
        check("scribe-language-te", out.get("language") == "te", str(out.get("language")))
        check("scribe-segments-built", len(out.get("segments") or []) > 0
              and all(s["text"] for s in out["segments"]), json.dumps(out.get("segments"))[:200])
        check("scribe-words-kept", any(s.get("words") for s in out["segments"]))
        check("scribe-model", out.get("model") == "scribe_v3", str(out.get("model")))
        check("scribe-no-fallback-needed", out.get("model_fallback") is False,
              str(out.get("model_fallback")))
        # The request itself: FLAC file, v3 model id, diarization +
        # audio-event tags explicitly off, word timestamps.
        _call = FAKE["calls"][0] if FAKE["calls"] else {}
        _fields = _call.get("fields") or {}
        check("scribe-sends-flac",
              str(_call.get("file_name") or "").endswith(".flac")
              and _call.get("file_content_type") == "audio/flac",
              f"{_call.get('file_name')} / {_call.get('file_content_type')}")
        check("scribe-model-v3-sent", _fields.get("model_id") == "scribe_v3",
              str(_fields))
        check("scribe-diarize-off", _fields.get("diarize") == "false", str(_fields))
        check("scribe-audio-events-off", _fields.get("tag_audio_events") == "false",
              str(_fields))
        check("scribe-timestamps-word", _fields.get("timestamps_granularity") == "word",
              str(_fields))
        check("scribe-minutes-recorded",
              out.get("scribe_minutes") == 1.0, str(out.get("scribe_minutes")))
        user_min, glob_min = hybrid_mod.scribe_minutes_today(PAID_EMAIL)
        check("scribe-usage-tracked", user_min == 1.0 and glob_min == 1.0,
              f"user={user_min} global={glob_min}")

        print("-- v3 -> v2 fallback + admin model setting --")
        # Default model is v3 and the admin view reports it.
        pub = hybrid_mod.public_settings()
        check("default-model-v3", pub.get("scribe_model") == "scribe_v3",
              str(pub.get("scribe_model")))
        check("models-listed", pub.get("scribe_models") == ["scribe_v3", "scribe_v2"],
              str(pub.get("scribe_models")))
        # Unknown model rejected (admin PATCH maps it to 422).
        try:
            hybrid_mod.set_settings({"scribe_model": "scribe_v9"})
            check("bad-model-rejected", False, "no error raised")
        except ValueError:
            check("bad-model-rejected", True)
        check("bad-model-not-stored",
              hybrid_mod.public_settings().get("scribe_model") == "scribe_v3")
        # Admin can pick v2 explicitly; the request then uses v2.
        hybrid_mod.set_settings({"scribe_model": "scribe_v2"})
        check("admin-model-v2-stored",
              hybrid_mod.public_settings().get("scribe_model") == "scribe_v2")
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0,
                                             whisper_fn=fake_whisper)
        check("admin-v2-used", out.get("provider") == "scribe"
              and out.get("model") == "scribe_v2", str(out.get("model")))
        hybrid_mod.set_settings({"scribe_model": "scribe_v3"})
        check("admin-model-v3-restored",
              hybrid_mod.public_settings().get("scribe_model") == "scribe_v3")
        # v3 down, v2 up: same audio retried once with v2 — still a
        # Scribe transcript, never a silent Whisper fallback.
        reset_fake(fail_v3=True)
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0,
                                             whisper_fn=fake_whisper)
        check("v3-fail-retries-v2", out.get("provider") == "scribe"
              and out.get("model") == "scribe_v2", str(out.get("model")))
        check("v3-fail-flagged", out.get("model_fallback") is True,
              str(out.get("model_fallback")))
        check("v3-fail-two-calls", len(FAKE["calls"]) == 2
              and FAKE["calls"][0]["fields"].get("model_id") == "scribe_v3"
              and FAKE["calls"][1]["fields"].get("model_id") == "scribe_v2",
              f"calls={len(FAKE['calls'])}")
        check("v3-fail-no-whisper", len(WHISPER_CALLS) == 0)
        # Both models down: Whisper fallback with the honest reason,
        # after exactly one retry (v3 then v2, never more).
        reset_fake(mode="fail500")
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0,
                                             whisper_fn=fake_whisper)
        check("both-fail-whisper", out.get("provider") == "whisper",
              str(out.get("provider")))
        check("both-fail-reason", str(out.get("fallback_reason") or "")
              .startswith("scribe_error:"), str(out.get("fallback_reason")))
        check("both-fail-two-calls", len(FAKE["calls"]) == 2,
              f"calls={len(FAKE['calls'])}")

        print("-- all languages, all plans (no language gate) --")
        # User decision 2026-11-25: ALL plans include ALL languages.
        # A free user is NEVER refused for language — forced or
        # detected, Indian or not. Every call below must transcribe,
        # never raise.
        for lang in ("fr", "de", "ja", "ar"):
            reset_fake()
            out = hybrid_mod.transcribe_for_user(
                wav, FREE_EMAIL, language=lang, whisper_fn=fake_whisper)
            check(f"free-forced-{lang}-allowed", out.get("provider") == "whisper",
                  str(out.get("provider")))
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, FREE_EMAIL, language="hi", whisper_fn=fake_whisper)
        check("free-hindi-allowed", out.get("provider") == "whisper")
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, language="fr", whisper_fn=fake_whisper)
        check("paid-french-allowed-scribe", out.get("provider") == "scribe", str(out.get("provider")))
        # Auto-detected non-Indian languages for a free user are
        # transcribed too — no refusal after the decode either.
        for lang in ("fr", "de", "ja", "ar"):
            DETECTED_LANG["lang"] = lang
            reset_fake()
            out = hybrid_mod.transcribe_for_user(wav, FREE_EMAIL, whisper_fn=fake_whisper)
            check(f"free-detected-{lang}-allowed", out.get("provider") == "whisper",
                  str(out.get("provider")))
        DETECTED_LANG["lang"] = "en"
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, FREE_EMAIL, whisper_fn=fake_whisper)
        check("free-detected-english-allowed", out.get("provider") == "whisper")
        # The check helpers themselves never refuse any language on
        # any plan (they return the resolved plan slug).
        for lang in ("fr", "de", "ja", "ar", "zh", "ru", "xx"):
            check(f"check-forced-{lang}-no-refusal",
                  hybrid_mod.check_language_allowed(FREE_EMAIL, lang, "starter") == "starter")
            check(f"check-detected-{lang}-no-refusal",
                  hybrid_mod.check_detected_language(FREE_EMAIL, lang, "starter") == "starter")
        # The admin settings list ALL transcription languages for
        # every plan — the old 15-code free-only subset is gone.
        langs = hybrid_mod.public_settings().get("transcription_languages") or []
        check("settings-lists-all-languages",
              len(langs) >= 26 and all(l in langs for l in ("de", "ja", "ar", "fr", "te", "hi")),
              json.dumps(langs))
        check("settings-free-languages-matches",
              hybrid_mod.public_settings().get("free_languages") == langs,
              json.dumps(hybrid_mod.public_settings().get("free_languages")))
        # Low-confidence detection is a PROMPT, not a refusal: the
        # transcript comes back (Whisper ran) and the confidence
        # guard flags needs_language_choice so the user picks the
        # real language and re-runs.
        DETECTED_LANG["lang"] = "la"
        DETECTED_PROB["prob"] = 0.20
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, FREE_EMAIL, whisper_fn=fake_whisper)
        check("low-confidence-not-refused", out.get("provider") == "whisper"
              and out.get("language") == "la", str(out.get("language")))
        guard = stt_mod.language_confidence_check(out, 0.80)
        check("low-confidence-prompts-choice",
              guard.get("needs_language_choice") is True, json.dumps(guard))
        DETECTED_LANG["lang"] = "en"
        DETECTED_PROB["prob"] = 0.95

        print("-- fallback: Scribe failure -> Whisper --")
        for mode, label in (("fail500", "http-500"), ("garbage", "unreadable-reply")):
            reset_fake(mode=mode)
            out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper)
            check(f"fallback-on-{label}", out.get("provider") == "whisper"
                  and (out.get("fallback_reason") or "").startswith("scribe_error"),
                  str(out.get("fallback_reason")))
            check(f"fallback-{label}-whisper-ran", len(WHISPER_CALLS) == 1)

        print("-- no character-based gate: low allowance does NOT block Pro --")
        # The subscription endpoint exposes only the text-to-speech
        # character allowance, which does not gate Scribe API calls
        # (proven live 2026-11-27: a real Scribe call succeeded with
        # 292 characters left). A nearly-empty allowance must NOT
        # fall back to Whisper — only caps and real Scribe failures do.
        reset_fake(mode="ok", balance=100)
        before_alerts = len(hybrid_mod.get_alerts())
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper)
        check("low-characters-still-scribe", out.get("provider") == "scribe"
              and out.get("fallback_reason") is None, str(out.get("provider")))
        check("low-characters-scribe-called", len(FAKE["calls"]) == 1)
        check("low-characters-no-gate-alert", len(hybrid_mod.get_alerts()) == before_alerts,
              json.dumps(hybrid_mod.get_alerts())[:200])
        # The allowance reader itself reports characters, not credits.
        allowance = hybrid_mod.fetch_character_allowance()
        check("allowance-reports-characters", allowance.get("remaining_characters") == 100
              and allowance.get("character_limit") == 10000
              and allowance.get("source") == "character_allowance", json.dumps(allowance))
        # An unreadable allowance is None, never an exception.
        bad = hybrid_mod.fetch_character_allowance(base_url="http://127.0.0.1:1")
        check("allowance-unreachable-is-none", bad.get("remaining_characters") is None,
              json.dumps(bad))
        # A 402 from Scribe itself still alerts and falls back.
        reset_fake(mode="fail402", balance=9000)
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper)
        check("402-falls-back", out.get("provider") == "whisper", str(out.get("provider")))
        check("402-alert-recorded",
              any(a["kind"] == "low_credit" for a in hybrid_mod.get_alerts()))

        print("-- fallback: no key configured -> Whisper --")
        hybrid_mod.set_settings({"clear_api_key": True})
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper)
        check("no-key-falls-back", out.get("provider") == "whisper"
              and out.get("fallback_reason") == "scribe_not_configured",
              str(out.get("fallback_reason")))
        hybrid_mod.set_settings({"api_key": TEST_KEY})

        print("-- cost caps --")
        hybrid_mod.set_settings({"max_scribe_minutes_per_user_per_day": 0.5})
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper)
        check("per-user-cap-falls-back", out.get("provider") == "whisper"
              and (out.get("fallback_reason") or "").startswith("cap:"),
              str(out.get("fallback_reason")))
        check("cap-blocks-before-call", len(FAKE["calls"]) == 0)
        hybrid_mod.set_settings({"max_scribe_minutes_per_user_per_day": 120})
        hybrid_mod.set_settings({"max_scribe_minutes_global_per_day": 0.5})
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper)
        check("global-cap-falls-back", out.get("provider") == "whisper"
              and (out.get("fallback_reason") or "").startswith("cap:"),
              str(out.get("fallback_reason")))
        hybrid_mod.set_settings({"max_scribe_minutes_global_per_day": 600})

        print("-- free Pro taste + quality picker --")
        # Free users get exactly ONE Pro video, only when they
        # explicitly pick Pro. The taste is consumed ONLY on a
        # successful Scribe transcription — every fallback below
        # leaves it unconsumed so the next Pro pick retries Scribe.
        TASTE_EMAIL = "taste@test.com"
        check("taste-unused-at-start", hybrid_mod.taste_available(TASTE_EMAIL)
              and not hybrid_mod.taste_used(TASTE_EMAIL))
        reset_fake()
        out = hybrid_mod.transcribe_for_user(
            wav, TASTE_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper,
            transcription_quality="pro")
        check("taste-first-pro-uses-scribe", out.get("provider") == "scribe",
              str(out.get("provider")))
        check("taste-consumed-on-success", hybrid_mod.taste_used(TASTE_EMAIL)
              and not hybrid_mod.taste_available(TASTE_EMAIL))
        # Second Pro pick: upgrade-required error, NO transcription.
        reset_fake()
        try:
            hybrid_mod.transcribe_for_user(
                wav, TASTE_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper,
                transcription_quality="pro")
            check("taste-second-pro-refused", False, "no error raised")
        except hybrid_mod.ProUpgradeRequiredError as e:
            check("taste-second-pro-refused", "Upgrade" in str(e)
                  and "Scribe" not in str(e) and "Whisper" not in str(e), str(e))
        check("taste-second-pro-no-transcription",
              len(WHISPER_CALLS) == 0 and len(FAKE["calls"]) == 0,
              f"whisper={len(WHISPER_CALLS)} scribe={len(FAKE['calls'])}")
        # Standard after the taste is spent still works (Whisper).
        reset_fake()
        out = hybrid_mod.transcribe_for_user(
            wav, TASTE_EMAIL, whisper_fn=fake_whisper, transcription_quality="standard")
        check("taste-spent-standard-still-works", out.get("provider") == "whisper")

        # Scribe failure on the FIRST Pro pick: Whisper fallback AND
        # the taste is NOT consumed — the next Pro pick retries Scribe.
        FAIL_EMAIL = "taste-fail@test.com"
        reset_fake(mode="fail500")
        out = hybrid_mod.transcribe_for_user(
            wav, FAIL_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper,
            transcription_quality="pro")
        check("taste-fail500-falls-back", out.get("provider") == "whisper"
              and (out.get("fallback_reason") or "").startswith("scribe_error"),
              str(out.get("fallback_reason")))
        check("taste-not-consumed-on-failure", hybrid_mod.taste_available(FAIL_EMAIL))
        check("taste-fail500-no-minutes-recorded",
              hybrid_mod.scribe_minutes_today(FAIL_EMAIL)[0] == 0,
              str(hybrid_mod.scribe_minutes_today(FAIL_EMAIL)))
        reset_fake(mode="ok")
        out = hybrid_mod.transcribe_for_user(
            wav, FAIL_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper,
            transcription_quality="pro")
        check("taste-retry-after-failure-uses-scribe", out.get("provider") == "scribe",
              str(out.get("provider")))
        check("taste-consumed-after-retry", hybrid_mod.taste_used(FAIL_EMAIL))

        # No key configured on the first Pro pick: fallback, no consume.
        NOKEY_EMAIL = "taste-nokey@test.com"
        hybrid_mod.set_settings({"clear_api_key": True})
        reset_fake()
        out = hybrid_mod.transcribe_for_user(
            wav, NOKEY_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper,
            transcription_quality="pro")
        check("taste-nokey-falls-back", out.get("provider") == "whisper"
              and out.get("fallback_reason") == "scribe_not_configured",
              str(out.get("fallback_reason")))
        check("taste-not-consumed-without-key", hybrid_mod.taste_available(NOKEY_EMAIL))
        hybrid_mod.set_settings({"api_key": TEST_KEY})

        # Caps still apply to the taste: a cap hit falls back and
        # does not consume it.
        CAP_EMAIL = "taste-cap@test.com"
        hybrid_mod.set_settings({"max_scribe_minutes_per_user_per_day": 0.5})
        reset_fake()
        out = hybrid_mod.transcribe_for_user(
            wav, CAP_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper,
            transcription_quality="pro")
        check("taste-cap-falls-back", out.get("provider") == "whisper"
              and (out.get("fallback_reason") or "").startswith("cap:"),
              str(out.get("fallback_reason")))
        check("taste-not-consumed-on-cap", hybrid_mod.taste_available(CAP_EMAIL))
        hybrid_mod.set_settings({"max_scribe_minutes_per_user_per_day": 120})

        # Taste in French: no language gate any more — Scribe
        # transcribes it and the taste IS consumed (the user got the
        # benefit).
        FR_EMAIL = "taste-fr@test.com"
        reset_fake(mode="fr")
        out = hybrid_mod.transcribe_for_user(
            wav, FR_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper,
            transcription_quality="pro")
        check("taste-french-uses-scribe", out.get("provider") == "scribe",
              str(out.get("provider")))
        check("taste-consumed-on-french", hybrid_mod.taste_used(FR_EMAIL)
              and not hybrid_mod.taste_available(FR_EMAIL))

        print("-- picker defaults + explicit choices --")
        # Free, no choice -> Standard (Whisper). Paid, no choice ->
        # Pro (Scribe). Explicit choices are honoured both ways.
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, FREE_EMAIL, whisper_fn=fake_whisper)
        check("free-no-choice-is-standard", out.get("provider") == "whisper",
              str(out.get("provider")))
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0,
                                             whisper_fn=fake_whisper)
        check("paid-no-choice-is-pro", out.get("provider") == "scribe",
              str(out.get("provider")))
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0,
                                             whisper_fn=fake_whisper,
                                             transcription_quality="standard")
        check("paid-standard-uses-whisper", out.get("provider") == "whisper",
              str(out.get("provider")))
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0,
                                             whisper_fn=fake_whisper,
                                             transcription_quality="pro")
        check("paid-pro-uses-scribe", out.get("provider") == "scribe",
              str(out.get("provider")))
        # Paid Pro is never taste-limited: repeated Pro picks work.
        reset_fake()
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0,
                                             whisper_fn=fake_whisper,
                                             transcription_quality="pro")
        check("paid-pro-unlimited", out.get("provider") == "scribe"
              and not hybrid_mod.taste_used(PAID_EMAIL), str(out.get("provider")))
        # Unknown quality value -> 422-style ValueError, nothing ran.
        reset_fake()
        try:
            hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, whisper_fn=fake_whisper,
                                           transcription_quality="ultra")
            check("unknown-quality-refused", False, "no error raised")
        except ValueError as e:
            check("unknown-quality-refused", "standard" in str(e) and "pro" in str(e), str(e))
        check("unknown-quality-no-transcription",
              len(WHISPER_CALLS) == 0 and len(FAKE["calls"]) == 0)
        # Quality resolution helper: defaults by plan.
        check("resolve-free-default-standard",
              hybrid_mod.resolve_quality(None, FREE_EMAIL) == "standard")
        check("resolve-paid-default-pro",
              hybrid_mod.resolve_quality(None, PAID_EMAIL) == "pro")
        check("resolve-explicit-wins",
              hybrid_mod.resolve_quality("standard", PAID_EMAIL) == "standard")
        # Usage summary (admin) lists taste users.
        check("usage-summary-lists-taste",
              TASTE_EMAIL in hybrid_mod.get_usage_summary().get("scribe_taste_used", []),
              json.dumps(hybrid_mod.get_usage_summary().get("scribe_taste_used")))

        print("-- picker display names (admin-editable, locked defaults) --")
        # Defaults are the locked names (user decision 2026-11-25).
        check("names-default-lite",
              hybrid_mod.get_quality_names().get("standard") == "ShortSage Lite",
              json.dumps(hybrid_mod.get_quality_names()))
        check("names-default-pro",
              hybrid_mod.get_quality_names().get("pro") == "ShortSage Pro")
        # Admin rename of both, then the 402 message uses the new Pro name.
        renamed = hybrid_mod.set_quality_names(standard="ShortSage Basic",
                                               pro="ShortSage Ultra")
        check("names-rename-both",
              renamed == {"standard": "ShortSage Basic", "pro": "ShortSage Ultra"},
              json.dumps(renamed))
        check("names-message-uses-renamed-pro",
              "ShortSage Ultra" in hybrid_mod.pro_upgrade_message()
              and "ShortSage Pro" not in hybrid_mod.pro_upgrade_message(),
              hybrid_mod.pro_upgrade_message())
        check("names-message-no-provider",
              all(t not in hybrid_mod.pro_upgrade_message()
                  for t in ("Scribe", "ElevenLabs", "Whisper", "Gemini", "OpenAI")),
              hybrid_mod.pro_upgrade_message())
        # Provider/model names are rejected in any casing, as a
        # substring — and the old name stays.
        for bad in ("Scribe", "my whisper", "WHISPER", "ElevenLabs Pro",
                    "Gemini", "OpenAI", "tiny", "Small one", "Turbo",
                    "large-v3", "faster-whisper", "gpt-4"):
            try:
                hybrid_mod.set_quality_names(pro=bad)
                check(f"names-reject-{bad}", False, "accepted")
            except ValueError as e:
                check(f"names-reject-{bad}", "provider or model" in str(e), str(e))
        check("names-kept-after-rejections",
              hybrid_mod.get_quality_names().get("pro") == "ShortSage Ultra",
              json.dumps(hybrid_mod.get_quality_names()))
        # Empty and over-long names are rejected, old name kept.
        for bad, why in (("", "empty"), ("   ", "blank"), ("x" * 41, "long")):
            try:
                hybrid_mod.set_quality_names(standard=bad)
                check(f"names-reject-{why}", False, "accepted")
            except ValueError:
                check(f"names-reject-{why}", True)
        check("names-40-chars-ok",
              hybrid_mod.validate_quality_name("x" * 40, "standard") == "x" * 40)
        check("names-rename-one-leaves-other",
              hybrid_mod.set_quality_names(standard="ShortSage Basic")["pro"] == "ShortSage Ultra")
        # Restore the locked defaults for the rest of the suite.
        hybrid_mod.set_quality_names(standard="ShortSage Lite", pro="ShortSage Pro")
        check("names-restore-defaults",
              hybrid_mod.get_quality_names() == {"standard": "ShortSage Lite",
                                                 "pro": "ShortSage Pro"})

        print("-- scribe word spacing (live bug, 2026-11-25) --")
        # End-to-end through the fake Scribe server: spaceless Telugu
        # word texts must produce a properly spaced segment.
        reset_fake(mode="spaceless")
        out = hybrid_mod.transcribe_with_scribe(wav, language="te")
        seg_text = (out.get("segments") or [{}])[0].get("text", "")
        check("spacing-te-spaced",
              seg_text == "మూడు ఉత్తం కుడి సాహసం గత", repr(seg_text))
        check("spacing-te-not-runtogether",
              "మూడుఉత్తం" not in seg_text, repr(seg_text))
        # Word-level timestamps keep the original (spaceless) words.
        check("spacing-words-kept-original",
              [w.get("word") for w in (out.get("segments") or [{}])[0].get("words", [])]
              == ["మూడు", "ఉత్తం", "కుడి", "సాహసం", "గత"],
              json.dumps((out.get("segments") or [{}])[0].get("words", [])))
        # No word timestamps: payload `text` used verbatim, untouched.
        reset_fake(mode="textonly")
        out = hybrid_mod.transcribe_with_scribe(wav, language="te")
        check("spacing-text-field-verbatim",
              (out.get("segments") or [{}])[0].get("text")
              == "మూడు ఉత్తం కుడి సాహసం గత",
              repr((out.get("segments") or [{}])[0].get("text")))
        # Direct unit checks on the joiner / segmenter.
        def _mk(words):
            return [{"text": w, "start": i * 0.5, "end": i * 0.5 + 0.4}
                    for i, w in enumerate(words)]

        check("spacing-en-punct",
              hybrid_mod._words_to_segments(
                  _mk(["Hello", ",", "world", "!", "How", "are", "you", "?"]), 4.0
              )[0]["text"] == "Hello, world! How are you?")
        check("spacing-te-punct",
              hybrid_mod._words_to_segments(
                  _mk(["నమస్తే", ",", "ఇది", "పరీక్ష", "."]), 2.5
              )[0]["text"] == "నమస్తే, ఇది పరీక్ష.")
        check("spacing-te-danda",
              hybrid_mod._words_to_segments(
                  _mk(["అతను", "వచ్చాడు", "।"]), 1.5
              )[0]["text"] == "అతను వచ్చాడు।")
        check("spacing-zh-no-spaces",
              hybrid_mod._words_to_segments(_mk(["你", "好", "世", "界"]), 2.0
              )[0]["text"] == "你好世界")
        check("spacing-ja-no-spaces",
              hybrid_mod._words_to_segments(_mk(["こんにちは", "世界"]), 1.0
              )[0]["text"] == "こんにちは世界")
        check("spacing-ko-no-spaces",
              hybrid_mod._words_to_segments(_mk(["안녕", "하세요"]), 1.0
              )[0]["text"] == "안녕하세요")
        check("spacing-cjk-dominant-no-spaces",
              hybrid_mod._join_segment_words(["你", "好", "a"]) == "你好a")
        check("spacing-latin-dominant-spaced",
              hybrid_mod._join_segment_words(["你", "hello", "world"]) == "你 hello world")
        check("spacing-trailing-space-words",
              hybrid_mod._join_segment_words(["namaste ", "idi "]) == "namaste idi")
        check("spacing-empty-words",
              hybrid_mod._words_to_segments([], None) == [])
        check("spacing-closing-punct",
              hybrid_mod._join_segment_words(["చూడు", ")", "]", "”", ":", ";"])
              == "చూడు)]”:;")

        print("-- weekly pool: Scribe minutes use the same pool --")
        reset_fake()
        before = usage_mod.get_usage(PAID_EMAIL)["weekly"]["used"]
        reserve = usage_mod.check_and_reserve(PAID_EMAIL, "proj-test", 1.0)
        out = hybrid_mod.transcribe_for_user(wav, PAID_EMAIL, duration_sec=60.0, whisper_fn=fake_whisper)
        check("weekly-scribe-provider", out.get("provider") == "scribe")
        usage_mod.charge_reserve(reserve["reserve_id"], 1.0)
        after = usage_mod.get_usage(PAID_EMAIL)["weekly"]["used"]
        check("weekly-pool-charged-once", round(after - before, 2) == 1.0,
              f"before={before} after={after}")
        user_min, _ = hybrid_mod.scribe_minutes_today(PAID_EMAIL)
        check("scribe-share-matches-weekly", user_min >= 1.0, f"scribe_today={user_min}")

        print("-- admin test + usage summary --")
        reset_fake(balance=9000)
        result = hybrid_mod.test_connection()
        check("test-connection-ok", result.get("ok") is True
              and result.get("remaining_characters") == 9000, json.dumps(result))
        summary = hybrid_mod.get_usage_summary()
        check("usage-summary-shape",
              summary.get("global_minutes_today", 0) >= 1.0
              and PAID_EMAIL in summary.get("users", {}), json.dumps(summary)[:300])

        print("-- key never in logs --")
        check("key-absent-from-logs", all(TEST_KEY not in r for r in records),
              "; ".join(r for r in records if TEST_KEY in r)[:200])
        check("key-absent-from-usage-file",
              TEST_KEY not in Path(os.path.join(TMPDIR, "scribe_usage.json")).read_text(),
              "")
    finally:
        server.shutdown()
        server.server_close()

    print(f"\nHybrid STT tests: {CHECKS} checks, {len(FAILURES)} failed")
    if FAILURES:
        print("Failed:")
        for f in FAILURES:
            print(f"  - {f}")
    sys.exit(1 if FAILURES else 0)


if __name__ == "__main__":
    main()
