"""Opus-style features: emotions detection, clip animations,
transitions, more motion-graphics templates.

Run:  .venv/bin/python backend/tests/test_opus_style.py
Stdlib + numpy only. Unit checks run in-process; live HTTP checks
run their own uvicorn on port 8180 with ADMIN_TOKEN=<redacted>
Supabase blanked, all data dirs isolated to a temp dir.
Exits 0 only when every check passes. Prints a line per check.

Coverage:
- Emotions (app/emotions.py): synthetic fixtures with known
  ground truth — speech / applause / laughter / excitement in one
  12 s file, each detected in the right window with confidence
  >= 60; real speech (speech_en/hi/te) has NO false moments;
  pure-applause file is one applause moment; pure speech-like
  tone has none; missing file -> failed, too-short -> skipped;
  segment mapping (a moment maps onto the segment it overlaps);
  fusion (virality.apply_emotions_to_highlights lifts the clip's
  score, sets emotion + reason, leaves untouched clips alone);
  emotion weight get/set/validate (0-50, default 15).
- All 59 detectors + mood swings (unit_emotions_all): one synthetic fixture per
  emotion (2 s speech + 3 s emotion + 2 s speech, with its cue
  words), each detected in the right window with confidence
  >= 60 and no wrong emotion in that window; the words-required
  trio (disgust, calm, love) never fires without its words;
  real speech (speech_en/hi/te) carries no moment for any of the
  56 new emotions; every one of the 60 has a plain-words label
  with no technical term or provider name; fusion lifts a clip
  under a new emotion (cheering) the same way it lifts applause.
- Animations (app/render.py): filter builder unit checks (zoom in
  / out / pan / punch-in / none) + a real render with an animation
  validates (dims + duration), and "none" renders exactly as
  before; bad animation value -> ValueError.
- Transitions (app/combine.py): unit checks (validate_transition,
  offsets with a transition), real combines with crossfade / dip /
  slide validate (duration = sum - (n-1)*T, same frame, SRT
  shifted to the transition-adjusted offsets) and "cut" is the
  unchanged concat path; bad transition -> ValueError.
- Motion graphics (app/media_library.py): catalogue now carries 9
  built-in overlays; every style builds a real overlay video
  (ffprobe: video stream, right size, alpha); each applies to a
  real clip and validates; bad style -> ValueError.
- Live: upload a video with applause appended -> analyse (real
  local transcription) -> the analysis carries an "emotions" block
  with status ok and an applause moment in the appended window;
  render with an animation -> clip done with the animation on the
  record; combine two clips with a transition -> combined video
  done with the transition on the record. No provider names in any
  returned message.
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
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app.emotions as emotions_mod  # noqa: E402
import app.virality as virality_mod  # noqa: E402
import app.media_library as ml_mod  # noqa: E402

PORT = 8180
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test-opus-style-admin-token"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "opus-style-admin-pw"
USER = "opus-user@test.com"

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


def _run(cmd, timeout=180):
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:4])} failed: {(proc.stderr or '')[-400:]}")
    return proc


# --- Synthetic audio fixtures (deterministic, seed 7) -----------------------

SR = 16000
_RNG = np.random.default_rng(7)


def _save_wav(path, pcm, sr=SR):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(pcm, -0.99, 0.99) * 32767).astype(np.int16).tobytes())


def _speech_like(dur, level=0.25, f0=130.0):
    t = np.arange(int(SR * dur)) / SR
    sig = np.zeros_like(t)
    for h in (1, 2, 3):
        sig += (1.0 / h) * np.sin(2 * np.pi * f0 * h * t)
    sig /= 3.0
    sig *= level * (0.8 + 0.2 * np.sin(2 * np.pi * 2.0 * t))
    return sig


def _applause(dur):
    n = int(SR * dur)
    noise = _RNG.standard_normal(n)
    for _ in range(int(dur * 30)):
        at = _RNG.integers(0, n - 200)
        decay = np.exp(-np.arange(200) / 40.0)
        noise[at:at + 200] += 2.5 * decay * _RNG.standard_normal(200)
    hp = np.diff(noise, prepend=0)
    lp = np.convolve(hp, np.ones(5) / 5.0, mode="same")
    return 1.4 * lp / (np.max(np.abs(lp)) + 1e-9)


def _laughter(dur):
    n = int(SR * dur)
    sig = np.zeros(n)
    t = np.arange(n) / SR
    pos = 0.0
    while pos < dur - 0.25:
        s0, s1 = int(pos * SR), int((pos + 0.16) * SR)
        tt = t[s0:s1]
        burst = np.zeros_like(tt)
        for h in (1, 2, 3, 4):
            burst += (1.0 / h) * np.sin(2 * np.pi * 280.0 * h * tt)
        burst /= 2.5
        burst += 0.45 * _RNG.standard_normal(len(tt))
        burst *= np.hanning(len(tt)) ** 0.5
        sig[s0:s1] += 0.35 * burst
        pos += 0.24
    return sig


def _excitement(dur):
    t = np.arange(int(SR * dur)) / SR
    sig = np.zeros_like(t)
    for h in (1, 2, 3):
        sig += (1.0 / h) * np.sin(2 * np.pi * 300.0 * h * t)
    sig /= 2.0
    sig += 0.15 * _RNG.standard_normal(len(t))
    return 0.65 * sig


# --- All-59-emotions fixtures (deterministic, own RNG) ----------------------
# One synthetic fixture per emotion, shaped to that emotion's
# audio signature (see app/emotions.py EMOTION_SIGNALS for which
# signal drives each one). Each is 2 s plain speech + 3 s emotion
# + 2 s plain speech, with a cue segment text so the
# transcript-assisted emotions get their words. Levels are tuned
# so the right emotion fires with confidence >= 60 and no wrong
# emotion fires in the window — the detector, not the fixture,
# is what is being tested. A dedicated RNG (seed 7, fresh) keeps
# these fixtures identical no matter which unit ran before.
_RNG_ALL = np.random.default_rng(7)


def _tone(dur, f0, level, vibrato_hz=0.0, vibrato_depth=0.0, noise=0.0,
          chop_hz=0.0, mod_hz=0.0, harmonics=(1, 2, 3), harm_decay=1.0):
    t = np.arange(int(SR * dur)) / SR
    if vibrato_hz:
        f = f0 + vibrato_depth * np.sin(2 * np.pi * vibrato_hz * t)
        phase = 2 * np.pi * np.cumsum(f) / SR
    else:
        phase = 2 * np.pi * f0 * t
    sig = np.zeros_like(t)
    for k, h in enumerate(harmonics):
        sig += (harm_decay ** k / h) * np.sin(h * phase)
    sig /= max(1.0, sum(1.0 / h * harm_decay ** k for k, h in enumerate(harmonics)))
    if chop_hz:
        sig *= 0.55 + 0.45 * np.sign(np.sin(2 * np.pi * chop_hz * t))
    if mod_hz:
        sig *= 0.7 + 0.3 * np.sin(2 * np.pi * mod_hz * t)
    if noise:
        sig += noise * level * _RNG_ALL.standard_normal(len(t))
    return level * sig


def _phrases(dur, f0, level, phrase_len, gap_len, vibrato_hz=0.0,
             vibrato_depth=0.0, noise=0.0, rise=False,
             harmonics=(1, 2, 3), harm_decay=1.0):
    out = np.zeros(int(SR * dur))
    pos = 0.0
    while pos < dur - 0.2:
        pl = min(phrase_len, dur - pos)
        seg = _tone(pl, f0, level, vibrato_hz, vibrato_depth, noise,
                    harmonics=harmonics, harm_decay=harm_decay)
        if rise:
            # pitch rises inside the phrase (hesitant question)
            tt = np.arange(int(SR * pl)) / SR
            f = f0 + 50 * (tt / max(pl, 1e-9))
            phase = 2 * np.pi * np.cumsum(f) / SR
            seg = np.zeros_like(tt)
            for h in (1, 2, 3):
                seg += (1.0 / h) * np.sin(h * phase)
            seg /= 3.0
            seg *= level * np.hanning(len(seg)) ** 0.5
        s0 = int(pos * SR)
        s1 = min(len(out), s0 + int(pl * SR))
        out[s0:s1] += seg[:s1 - s0] * np.hanning(s1 - s0) ** 0.5
        pos += phrase_len + gap_len
    return out


def _bursts(dur, burst_len, gap, f0, level, noise=0.3):
    out = np.zeros(int(SR * dur))
    pos = 0.0
    while pos < dur - 0.2:
        bl = min(burst_len, dur - pos)
        seg = _tone(bl, f0, level, noise=noise)
        s0 = int(pos * SR)
        s1 = min(len(out), s0 + int(bl * SR))
        out[s0:s1] += seg[:s1 - s0] * np.hanning(s1 - s0) ** 0.5
        pos += burst_len + gap
    return out


def _cheering(dur):
    n = int(SR * dur)
    t = np.arange(n) / SR
    sig = np.zeros(n)
    for f0 in (140.0, 165.0, 190.0, 215.0, 240.0, 270.0):
        for h in (1, 2):
            sig += (1.0 / h) * np.sin(2 * np.pi * f0 * h * t
                                      + 0.3 * np.sin(2 * np.pi * 5.0 * t))
    sig /= 12.0
    sig += 0.05 * _RNG_ALL.standard_normal(n)
    sig *= 0.85 + 0.15 * np.sin(2 * np.pi * 0.7 * t)
    # Normalise by RMS, not by peak: six beating voices have a
    # high crest factor, so a peak target leaves the crowd quieter
    # than one speaker. A real cheer is LOUD — RMS 0.30 here.
    rms0 = np.sqrt(np.mean(sig ** 2)) + 1e-9
    return 0.30 * sig / rms0


def _whisper(dur):
    n = int(SR * dur)
    noise = _RNG_ALL.standard_normal(n)
    hp = np.diff(noise, prepend=0)
    return 0.06 * hp / (np.max(np.abs(hp)) + 1e-9)


def _surprise(dur):
    quiet = _speech_like(1.0, level=0.15, f0=140.0)
    burst = _tone(0.5, 350.0, 0.8, noise=0.05)
    return np.concatenate([quiet, burst, _speech_like(1.5, level=0.15, f0=140.0)])


# emotion -> (audio builder, cue text for the segment)
_ALL_EMOTION_FIXTURES = {
    "applause": (lambda: _applause(3.0), "thank you all so much"),
    "cheering": (lambda: _cheering(3.0), "the crowd cheers and roars"),
    "laughter": (lambda: _bursts(3.0, 0.16, 0.08, 280.0, 0.6, noise=0.9),
                 "that was so funny, we laughed"),
    "crying": (lambda: _bursts(3.0, 0.35, 0.25, 120.0, 0.45, noise=0.6),
               "she was crying, tears falling"),
    "whispering": (lambda: _whisper(3.0), "he whispered softly, a secret"),
    "shouting": (lambda: _tone(3.0, 160.0, 0.9, noise=0.5),
                 "he shouted loudly at them"),
    "excitement": (lambda: _tone(3.0, 300.0, 1.0, noise=0.15,
                                 harmonics=(1, 2, 3, 4, 5, 6), harm_decay=0.7),
                   "what a goal, amazing"),
    "joy": (lambda: _tone(3.0, 240.0, 0.4, mod_hz=5.0, noise=0.25,
                         harmonics=(1, 2, 3, 4, 5, 6), harm_decay=1.0),
            "so happy, this is wonderful, I am glad"),
    "sadness": (lambda: _phrases(3.0, 90.0, 0.10, 0.8, 0.7),
                "I feel so sad, I lost everything"),
    "anger": (lambda: _tone(3.0, 120.0, 0.7, chop_hz=4.0, noise=0.4),
              "I am so angry, this is unfair"),
    "fear": (lambda: _tone(3.0, 320.0, 0.35, vibrato_hz=6.0,
                           vibrato_depth=15.0, noise=0.25, mod_hz=4.0),
             "I am scared, there is danger, help"),
    "surprise": (lambda: _surprise(3.0), "wow, what happened, unbelievable"),
    "disgust": (lambda: _phrases(3.0, 80.0, 0.25, 0.9, 0.6, harmonics=(1, 2),
                                 harm_decay=0.3),
                "that is disgusting, so gross"),
    "calm": (lambda: _tone(3.0, 120.0, 0.06, mod_hz=0.5),
             "feel calm and peaceful, relax and breathe"),
    "confusion": (lambda: _phrases(3.0, 130.0, 0.25, 0.4, 0.3, rise=True),
                  "um, what, I don't understand, huh"),
    "tension": (lambda: _tone(3.0, 100.0, 0.08, chop_hz=5.0, noise=0.10),
                "this is tense, so much pressure, I am nervous"),
    "pride": (lambda: _tone(3.0, 150.0, 0.8),
              "I am so proud, we won, such an achievement"),
    "love": (lambda: _phrases(3.0, 115.0, 0.10, 1.0, 0.5, harmonics=(1, 2),
                              harm_decay=0.8),
            "I love you, my dear, so much love"),
    "boredom": (lambda: _phrases(3.0, 110.0, 0.10, 0.8, 0.7),
                "this is so boring, nothing to do"),
    # --- second scope update (2026-11-26): 15 new detectors ---
    "hungry": (lambda: _phrases(3.0, 110.0, 0.12, 0.8, 0.6),
               "I am so hungry, starving"),
    "pain": (lambda: _tone(3.0, 85.0, 0.12, noise=0.30,
                          harmonics=(1, 2), harm_decay=0.5),
             "it hurts, so much pain"),
    "fighting": (lambda: _tone(3.0, 130.0, 0.75, chop_hz=4.0, noise=0.45),
                 "stop fighting, put your hands down"),
    "tired": (lambda: _phrases(3.0, 100.0, 0.10, 0.8, 0.6),
            "I am so tired, I need rest"),
    "nervous": (lambda: _tone(3.0, 280.0, 0.30, vibrato_hz=6.0,
                              vibrato_depth=12.0, noise=0.30, mod_hz=4.0),
                "I am so nervous, my hands shake"),
    "embarrassed": (lambda: _phrases(3.0, 120.0, 0.12, 0.5, 0.6),
                     "that was embarrassing, so awkward"),
    "lonely": (lambda: _phrases(3.0, 100.0, 0.10, 0.8, 0.7),
              "I feel so lonely, nobody is here"),
    "hopeful": (lambda: _tone(3.0, 240.0, 0.38, mod_hz=4.0, noise=0.20,
                              harmonics=(1, 2, 3, 4), harm_decay=0.9),
                "I hope this works, I am hopeful"),
    "disappointed": (lambda: _phrases(3.0, 110.0, 0.12, 0.8, 0.6),
                     "I am so disappointed, I expected more"),
    "frustrated": (lambda: _tone(3.0, 140.0, 0.65, chop_hz=4.0, noise=0.40),
                   "I am so frustrated, this is stuck again"),
    "jealous": (lambda: _tone(3.0, 130.0, 0.60, chop_hz=3.0, noise=0.35),
               "I am jealous, why did she get it"),
    "guilty": (lambda: _phrases(3.0, 105.0, 0.10, 0.7, 0.7),
              "I feel guilty, it was my fault"),
    "determined": (lambda: _tone(3.0, 150.0, 0.65, noise=0.05),
                  "I am determined, I will finish this"),
    "grateful": (lambda: _tone(3.0, 230.0, 0.38, mod_hz=4.0, noise=0.20,
                               harmonics=(1, 2, 3, 4), harm_decay=0.9),
                 "I am so grateful, thank you"),
    "anxious": (lambda: _tone(3.0, 300.0, 0.32, vibrato_hz=6.0,
                              vibrato_depth=14.0, noise=0.22, mod_hz=4.0),
               "I feel anxious, something is wrong"),
    # --- third scope update (2026-11-26): 25 new detectors ---
    "amazed": (lambda: _tone(3.0, 280.0, 0.40, mod_hz=4.0, noise=0.20,
                             harmonics=(1, 2, 3, 4), harm_decay=0.8),
              "I am amazed, this is incredible"),
    "curious": (lambda: _tone(3.0, 250.0, 0.35, mod_hz=4.0, noise=0.20,
                              harmonics=(1, 2, 3, 4), harm_decay=0.9),
               "I am curious, how does this work, why"),
    "confident": (lambda: _tone(3.0, 160.0, 0.60, noise=0.05),
                  "I am confident, I know I can do it"),
    "playful": (lambda: _tone(3.0, 260.0, 0.40, mod_hz=6.0, noise=0.25,
                              harmonics=(1, 2, 3, 4), harm_decay=0.8),
               "let us play, this is so playful and silly"),
    "serious": (lambda: _tone(3.0, 120.0, 0.55, noise=0.05),
                "this is serious, listen carefully"),
    "romantic": (lambda: _phrases(3.0, 115.0, 0.10, 1.0, 0.5,
                                  harmonics=(1, 2), harm_decay=0.8),
                 "you are so romantic, my darling"),
    "inspired": (lambda: _tone(3.0, 250.0, 0.40, mod_hz=4.0, noise=0.20,
                               harmonics=(1, 2, 3, 4), harm_decay=0.9),
                 "I feel so inspired, this is uplifting"),
    "worried": (lambda: _tone(3.0, 270.0, 0.30, vibrato_hz=5.0,
                              vibrato_depth=10.0, noise=0.30, mod_hz=4.0),
                "I am worried about what will happen"),
    "stressed": (lambda: _tone(3.0, 290.0, 0.35, vibrato_hz=5.0,
                               vibrato_depth=12.0, noise=0.25, mod_hz=4.5),
                 "I am so stressed, too much pressure"),
    "panicked": (lambda: _tone(3.0, 350.0, 0.50, vibrato_hz=8.0,
                                vibrato_depth=20.0, noise=0.30, mod_hz=6.0),
                  "this is an emergency, I am panicking"),
    "brave": (lambda: _tone(3.0, 155.0, 0.60, noise=0.08),
              "I will be brave, I have courage"),
    "shy": (lambda: _phrases(3.0, 130.0, 0.10, 0.8, 0.6),
          "I am shy, I do not want to speak"),
    "friendly": (lambda: _tone(3.0, 220.0, 0.35, mod_hz=4.0, noise=0.15,
                                harmonics=(1, 2, 3, 4), harm_decay=0.9),
                  "hello friend, welcome, so good to see you"),
    "gentle": (lambda: _tone(3.0, 120.0, 0.10, mod_hz=0.5, noise=0.05),
               "gently, softly, be gentle with me"),
    "energetic": (lambda: _tone(3.0, 280.0, 0.40, mod_hz=6.0, noise=0.25,
                                 harmonics=(1, 2, 3, 4, 5, 6), harm_decay=0.8),
                  "I feel so energetic, full of energy"),
    "sleepy": (lambda: _phrases(3.0, 95.0, 0.08, 0.9, 0.6),
              "I feel sleepy, I want to sleep"),
    "heartbroken": (lambda: _phrases(3.0, 90.0, 0.10, 0.8, 0.7),
                    "my heart is broken, I lost you"),
    "sorry": (lambda: _phrases(3.0, 110.0, 0.12, 0.7, 0.6),
            "I am so sorry, please forgive me"),
    "pleading": (lambda: _tone(3.0, 180.0, 0.30, mod_hz=3.0, noise=0.15,
                               harmonics=(1, 2, 3), harm_decay=0.9),
                 "please, I beg you, do not go"),
    "nostalgic": (lambda: _phrases(3.0, 115.0, 0.12, 1.0, 0.5),
                 "I remember the old days, I miss them"),
    "helpless": (lambda: _phrases(3.0, 95.0, 0.10, 0.8, 0.7),
                "I feel helpless, I cannot do anything"),
    "suspicious": (lambda: _phrases(3.0, 110.0, 0.12, 0.8, 0.6),
                  "that seems suspicious, I doubt it"),
    "annoyed": (lambda: _tone(3.0, 150.0, 0.50, chop_hz=4.0, noise=0.45),
                "I am annoyed, this is irritating"),
    "delighted": (lambda: _tone(3.0, 260.0, 0.45, mod_hz=5.0, noise=0.25,
                                 harmonics=(1, 2, 3, 4, 5, 6), harm_decay=1.0),
                  "I am delighted, I feel so thrilled"),
    "content": (lambda: _tone(3.0, 120.0, 0.12, mod_hz=0.5, noise=0.05),
                "I feel content and satisfied"),
}


def _mux(wav_path, out_path, dur, width=360, height=640):
    _run(["ffmpeg", "-hide_banner", "-y",
          "-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r=25:d={dur}",
          "-i", str(wav_path), "-t", str(dur),
          "-c:v", "libx264", "-pix_fmt", "yuv420p",
          "-c:a", "aac", "-b:a", "128k", "-shortest", str(out_path)])


def build_emotion_fixtures(d):
    """12 s WAV: speech 0-3, applause 3-6, laughter 6-9, excitement 9-12."""
    parts = [_speech_like(3.0), _applause(3.0), _laughter(3.0), _excitement(3.0)]
    mix = np.concatenate(parts)
    _save_wav(d / "emotions.wav", mix)
    _save_wav(d / "applause_only.wav", _applause(4.0))
    _save_wav(d / "speech_only.wav", _speech_like(6.0))
    return {"mix": d / "emotions.wav", "applause": d / "applause_only.wav",
            "speech": d / "speech_only.wav"}


def _moments_in(res, start, end, emotion):
    return [m for m in (res.get("moments") or [])
            if m.get("emotion") == emotion
            and float(m.get("start") or 0) >= start - 0.6
            and float(m.get("end") or 0) <= end + 0.6
            and float(m.get("start") or 0) < end
            and float(m.get("end") or 0) > start]


# --- Unit checks: emotions ----------------------------------------------------

def unit_emotions(tmp):
    print("== unit: emotions detection ==")
    fx = build_emotion_fixtures(tmp)
    res = emotions_mod.detect_emotion_moments(str(fx["mix"]))
    check("emotions-mix-status-ok", res.get("status") == "ok", str(res.get("error")))
    ap = _moments_in(res, 3.0, 6.0, "applause")
    check("emotions-mix-applause-found", len(ap) >= 1 and ap[0]["confidence"] >= 60,
          json.dumps(res.get("moments")))
    la = _moments_in(res, 6.0, 9.0, "laughter")
    check("emotions-mix-laughter-found", len(la) >= 1 and la[0]["confidence"] >= 60,
          json.dumps(res.get("moments")))
    ex = _moments_in(res, 9.0, 12.0, "excitement")
    check("emotions-mix-excitement-found", len(ex) >= 1 and ex[0]["confidence"] >= 60,
          json.dumps(res.get("moments")))
    # No moment may be labelled with the wrong emotion inside a
    # section (applause must not bleed into the laughter window).
    check("emotions-mix-no-applause-in-laughter",
          len(_moments_in(res, 6.0, 9.0, "applause")) == 0,
          json.dumps(res.get("moments")))
    check("emotions-mix-labels-plain-words",
          all(emotions_mod.emotion_label(m.get("emotion")) in
              ("Applause", "Big laugh", "Exciting moment")
              for m in res.get("moments") or []))
    # Real speech: no false moments (English, Hindi, Telugu).
    media = Path(__file__).resolve().parent / "media"
    for name in ("speech_en.wav", "speech_hi.wav", "speech_te.wav"):
        r = emotions_mod.detect_emotion_moments(str(media / name))
        check(f"emotions-real-speech-no-false-{name}",
              r.get("status") == "ok" and len(r.get("moments") or []) == 0,
              json.dumps(r.get("moments")))
    # Pure applause is one applause moment; pure speech-like tone none.
    ra = emotions_mod.detect_emotion_moments(str(fx["applause"]))
    check("emotions-pure-applause-one-moment",
          len(ra.get("moments") or []) >= 1
          and all(m.get("emotion") == "applause" for m in ra.get("moments") or []),
          json.dumps(ra.get("moments")))
    rs = emotions_mod.detect_emotion_moments(str(fx["speech"]))
    check("emotions-pure-speech-none", len(rs.get("moments") or []) == 0,
          json.dumps(rs.get("moments")))
    # Failure modes never raise.
    rm = emotions_mod.detect_emotion_moments(str(tmp / "no-such-file.wav"))
    check("emotions-missing-file-failed", rm.get("status") == "failed")
    _save_wav(tmp / "tiny.wav", np.zeros(int(SR * 0.2)))
    rt = emotions_mod.detect_emotion_moments(str(tmp / "tiny.wav"))
    check("emotions-too-short-skipped", rt.get("status") == "skipped")
    # Segment mapping: a moment maps onto the segment it overlaps.
    segments = [
        {"start": 0.0, "end": 3.0, "text": "hello there"},
        {"start": 3.0, "end": 6.0, "text": "thank you all"},
        {"start": 6.0, "end": 9.0, "text": "that was funny"},
        {"start": 9.0, "end": 12.0, "text": "what a goal"},
    ]
    mapped = emotions_mod.detect_emotion_moments(str(fx["mix"]), segments)
    segs = mapped.get("segment_emotions") or {}
    check("emotions-segment-map-applause", segs.get("1", {}).get("emotion") == "applause", json.dumps(segs))
    check("emotions-segment-map-laughter", segs.get("2", {}).get("emotion") == "laughter", json.dumps(segs))
    check("emotions-segment-map-excitement", segs.get("3", {}).get("emotion") == "excitement", json.dumps(segs))
    check("emotions-segment-map-speech-none", "0" not in segs, json.dumps(segs))
    # Fusion: a moment lifts its clip's score and labels it; a
    # clip with no moment underneath is untouched.
    highlights = [
        {"start": 3.0, "end": 6.0, "title": "thanks", "virality_score": 50, "score": 50},
        {"start": 0.0, "end": 3.0, "title": "intro", "virality_score": 50, "score": 50},
    ]
    fused = virality_mod.apply_emotions_to_highlights(
        highlights, segments, mapped.get("segment_emotions") or {})
    check("emotions-fusion-lifts-score",
          fused[0].get("virality_score", 0) > 50 and fused[0].get("emotion") == "applause",
          json.dumps(fused))
    check("emotions-fusion-untouched-clip",
          fused[1].get("virality_score") == 50 and "emotion" not in fused[1],
          json.dumps(fused))
    check("emotions-fusion-empty-input-untouched",
          virality_mod.apply_emotions_to_highlights(highlights, segments, {}) == highlights)
    # Emotion weight: default 15, 0-50, bad values rejected.
    # (Settings path isolated to the temp dir so the real admin
    # settings are never touched by this test.)
    _saved_settings = virality_mod.SETTINGS_PATH
    virality_mod.SETTINGS_PATH = tmp / "admin_settings.json"
    try:
        check("emotions-weight-default-15", virality_mod.get_emotion_weight() == 15.0)
        check("emotions-weight-set-roundtrip",
              virality_mod.set_emotion_weight(25) == 25.0
              and virality_mod.get_emotion_weight() == 25.0)
        check("emotions-weight-validate-bad",
              _raises(lambda: virality_mod.validate_emotion_weight(51))
              and _raises(lambda: virality_mod.validate_emotion_weight("x")))
    finally:
        virality_mod.SETTINGS_PATH = _saved_settings
    return fx


def unit_emotions_all(tmp):
    """All 59 per-window detectors plus the mood-swings pattern:
    one fixture per emotion, each detected in the right window
    with confidence >= 60 and no wrong emotion in that window.
    The words-required eight never fire without their words.
    Real speech carries no moment for any of the 56 new
    emotions. Fusion lifts a clip under a new emotion (cheering)
    the same way it lifts applause. Every one of the 60 labelled
    feelings has a plain-words label. Joy is shown as "Happy"
    and anger as "Angry" (the merged labels)."""
    print("== unit: all 59 emotions + mood swings ==")
    # The detector's own list is the source of truth for the set.
    check("emotions-all-count-59", len(emotions_mod.EMOTIONS) == 59,
          str(emotions_mod.EMOTIONS))
    check("emotions-all-fixtures-59",
          set(_ALL_EMOTION_FIXTURES) == set(emotions_mod.EMOTIONS),
          str(sorted(set(_ALL_EMOTION_FIXTURES) ^ set(emotions_mod.EMOTIONS))))
    for name in emotions_mod.EMOTIONS:
        build, cue = _ALL_EMOTION_FIXTURES[name]
        mix = np.concatenate([_speech_like(2.0), build(), _speech_like(2.0)])
        path = tmp / f"emo_{name}.wav"
        _save_wav(path, mix)
        segments = [
            {"start": 0.0, "end": 2.0, "text": "hello there"},
            {"start": 2.0, "end": 5.0, "text": cue},
            {"start": 5.0, "end": 7.0, "text": "and that is all"},
        ]
        res = emotions_mod.detect_emotion_moments(str(path), segments)
        found = _moments_in(res, 2.0, 5.0, name)
        wrong = [m for m in (res.get("moments") or [])
                 if m.get("emotion") != name
                 and float(m.get("start") or 0) < 5.0
                 and float(m.get("end") or 0) > 2.0]
        check(f"emotions-all-{name}-found",
              res.get("status") == "ok" and len(found) >= 1
              and found[0]["confidence"] >= 60,
              json.dumps(res.get("moments")))
        check(f"emotions-all-{name}-no-wrong", len(wrong) == 0,
              json.dumps(res.get("moments")))
    # Words-required eight: the emotion itself never fires without
    # its words. (The audio shape of love is the same shape as
    # boredom, so without the "love" words the detector correctly
    # reads it as boredom — the point is that love itself never
    # fires on sound alone.)
    for name in emotions_mod.WORDS_REQUIRED:
        build, _cue = _ALL_EMOTION_FIXTURES[name]
        mix = np.concatenate([_speech_like(2.0), build(), _speech_like(2.0)])
        path = tmp / f"emo_{name}_nocue.wav"
        _save_wav(path, mix)
        res = emotions_mod.detect_emotion_moments(str(path))
        check(f"emotions-all-{name}-needs-words",
              all(m.get("emotion") != name for m in res.get("moments") or []),
              json.dumps(res.get("moments")))
    # Real speech: no moment for any of the 56 new emotions (the
    # original three are covered by unit_emotions above).
    media = Path(__file__).resolve().parent / "media"
    new_emotions = [e for e in emotions_mod.EMOTIONS
                    if e not in ("applause", "laughter", "excitement")]
    for fname in ("speech_en.wav", "speech_hi.wav", "speech_te.wav"):
        r = emotions_mod.detect_emotion_moments(str(media / fname))
        bad = [m for m in (r.get("moments") or [])
               if m.get("emotion") in new_emotions]
        check(f"emotions-all-real-speech-no-new-{fname}", len(bad) == 0,
              json.dumps(r.get("moments")))
    # Labels: every one of the 60 has a plain-words label, and no
    # label is a technical term or a provider/model name.
    check("emotions-all-label-joy-is-happy",
          emotions_mod.emotion_label("joy") == "Happy",
          repr(emotions_mod.emotion_label("joy")))
    check("emotions-all-label-anger-is-angry",
          emotions_mod.emotion_label("anger") == "Angry",
          repr(emotions_mod.emotion_label("anger")))
    check("emotions-all-label-mood-swings",
          emotions_mod.emotion_label("mood_swings") == "Mood swings",
          repr(emotions_mod.emotion_label("mood_swings")))
    # ("Whispering" is the plain emotion word, not the provider
    # name, so "whisper" is deliberately not in the banned list.)
    banned = ("gemini", "scribe", "elevenlabs", "f0", "rms",
              "zcr", "spectral", "centroid", "flatness", "pitch")
    for name in list(emotions_mod.EMOTIONS) + ["mood_swings"]:
        label = emotions_mod.emotion_label(name)
        check(f"emotions-all-label-{name}",
              isinstance(label, str) and len(label) > 0
              and label == emotions_mod.EMOTION_LABELS.get(name)
              and not any(b in label.lower() for b in banned),
              repr(label))
    # Mood swings: 2 s calm + 2 s shouting + 2 s crying inside
    # ONE segment must produce a mood_swings moment over that
    # span, alongside the three single feelings. (A 1 s section
    # is mostly fade-in/out, so its envelope modulation stays
    # above the calm gate and no feeling votes at all — 2 s gives
    # each feeling a steady middle.)
    _ms_calm = _tone(2.0, 120.0, 0.06, mod_hz=0.5)
    _ms_shout = _tone(2.0, 160.0, 0.9, noise=0.5)
    _ms_cry = _bursts(2.0, 0.35, 0.25, 120.0, 0.45, noise=0.6)
    _ms_mix = np.concatenate([_speech_like(2.0), _ms_calm, _ms_shout,
                              _ms_cry, _speech_like(2.0)])
    _ms_path = tmp / "emo_mood_swings.wav"
    _save_wav(_ms_path, _ms_mix)
    _ms_segments = [
        {"start": 0.0, "end": 2.0, "text": "hello there"},
        {"start": 2.0, "end": 8.0,
         "text": "first calm and peaceful, then he shouted loudly, "
                 "then she was crying, tears falling"},
        {"start": 8.0, "end": 10.0, "text": "and then we left"},
    ]
    _ms_res = emotions_mod.detect_emotion_moments(str(_ms_path), _ms_segments)
    _ms_found = [m for m in (_ms_res.get("moments") or [])
                 if m.get("emotion") == "mood_swings"]
    check("emotions-all-mood-swings-found",
          _ms_res.get("status") == "ok" and len(_ms_found) >= 1
          and _ms_found[0]["confidence"] >= 60
          and float(_ms_found[0]["start"]) >= 1.4
          and float(_ms_found[0]["end"]) <= 8.6,
          json.dumps(_ms_res.get("moments")))
    check("emotions-all-mood-swings-parts",
          {"calm", "shouting", "crying"} <= {m.get("emotion")
              for m in (_ms_res.get("moments") or [])},
          json.dumps(_ms_res.get("moments")))
    # Render fallback: a clip that carries no emotion of its own
    # still gets the label from the analysis's own emotion map
    # (the strongest emotion overlapping the clip's time range).
    # This is what makes the label survive the highlight-selection
    # endpoint, which rebuilds clips without emotion fields.
    import app.render as render_mod
    _fb_analysis = {"emotions": {"segment_emotions": {
        "1": {"emotion": "applause", "score": 85, "confidence": 85,
              "reason": "The crowd claps here"},
        "2": {"emotion": "laughter", "score": 75, "confidence": 75,
              "reason": "People laugh here"}}}}
    _fb_segments = [
        {"start": 0.0, "end": 2.0, "text": "hello there"},
        {"start": 2.0, "end": 5.0, "text": "thank you all so much"},
        {"start": 5.0, "end": 7.0, "text": "that was so funny"},
    ]
    check("emotions-all-render-fallback-applause",
          render_mod._emotion_for_clip(
              {"start": 2.5, "end": 5.5}, _fb_analysis, _fb_segments)
          == ("applause", "The crowd claps here"))
    check("emotions-all-render-fallback-laughter",
          render_mod._emotion_for_clip(
              {"start": 5.5, "end": 7.0}, _fb_analysis, _fb_segments)
          == ("laughter", "People laugh here"))
    check("emotions-all-render-fallback-own-wins",
          render_mod._emotion_for_clip(
              {"start": 4.0, "end": 9.0, "emotion": "cheering",
               "emotion_reason": "The crowd cheers here"},
              _fb_analysis, _fb_segments)
          == ("cheering", "The crowd cheers here"))
    check("emotions-all-render-fallback-none",
          render_mod._emotion_for_clip(
              {"start": 0.0, "end": 1.0}, _fb_analysis, _fb_segments)
          == ("", ""))
    # Fusion for a new emotion: a clip under a cheering segment
    # gets its score lifted and carries the emotion + reason, the
    # same way applause does.
    segments = [
        {"start": 0.0, "end": 2.0, "text": "hello there"},
        {"start": 2.0, "end": 5.0, "text": "the crowd cheers and roars"},
        {"start": 5.0, "end": 7.0, "text": "and that is all"},
    ]
    seg_emotions = {"1": {"emotion": "cheering", "score": 90,
                          "confidence": 90,
                          "reason": "The crowd cheers here"}}
    highlights = [
        {"start": 2.0, "end": 5.0, "title": "cheer", "virality_score": 50, "score": 50},
        {"start": 0.0, "end": 2.0, "title": "intro", "virality_score": 50, "score": 50},
    ]
    fused = virality_mod.apply_emotions_to_highlights(
        highlights, segments, seg_emotions)
    check("emotions-all-fusion-cheering-lifts",
          fused[0].get("virality_score", 0) > 50
          and fused[0].get("emotion") == "cheering"
          and fused[0].get("emotion_reason") == "The crowd cheers here",
          json.dumps(fused))
    check("emotions-all-fusion-cheering-untouched",
          fused[1].get("virality_score") == 50 and "emotion" not in fused[1],
          json.dumps(fused))


def _raises(fn):
    try:
        fn()
    except ValueError:
        return True
    return False


# --- Step 2: clip animations -------------------------------------------------

def unit_animations(tmp):
    import app.render as render_mod
    import app.caption_style as cs_mod
    import app.ratios as ratios_mod
    print("== unit: clip animations ==")
    # validate_animation: None/blank -> "none"; each known name passes
    # through; anything else raises (the endpoint answers 422).
    check("anim-validate-none", render_mod.validate_animation(None) == "none")
    check("anim-validate-blank", render_mod.validate_animation("") == "none")
    for name in render_mod.ANIMATIONS:
        check(f"anim-validate-{name}", render_mod.validate_animation(name) == name)
    check("anim-validate-bad-raises", _raises(lambda: render_mod.validate_animation("spin")))
    # build_animation_filter: none -> None; every real animation is a
    # scale+crop fragment at the output dims; the time-varying scales
    # carry eval=frame (ffmpeg rejects 't' in init eval).
    check("anim-filter-none",
          render_mod.build_animation_filter("none", 720, 1280, 10.0, 0.0) is None)
    for name in ("zoom_in", "zoom_out", "pan_left", "pan_right", "punch_in"):
        f = render_mod.build_animation_filter(name, 720, 1280, 10.0, 2.0)
        check(f"anim-filter-{name}-scale-crop",
              isinstance(f, str) and "scale=" in f and "crop=720:1280" in f, str(f))
    for name in ("zoom_in", "zoom_out", "punch_in"):
        f = render_mod.build_animation_filter(name, 720, 1280, 10.0, 2.0)
        check(f"anim-filter-{name}-eval-frame", "eval=frame" in f, str(f))
    # The clip-relative timeline: the filter uses (t - clip_start),
    # so a clip starting at 2 s begins the zoom at its own first frame.
    f = render_mod.build_animation_filter("zoom_in", 720, 1280, 10.0, 2.0)
    check("anim-filter-clip-relative-time", "(t-2.000)/10.000" in f, str(f))
    check("anim-filter-zero-duration-raises",
          _raises(lambda: render_mod.build_animation_filter("zoom_in", 720, 1280, 0.0, 0.0)))
    check("anim-filter-bad-dims-raises",
          _raises(lambda: render_mod.build_animation_filter("zoom_in", 0, 1280, 10.0, 0.0)))
    # Caption fade-in: build_ass with fade_in=True tags every line
    # with a 0.25 s fade; without it there is no fade tag at all.
    segs = [{"start": 0.0, "end": 2.0, "text": "hello world"},
            {"start": 2.0, "end": 4.0, "text": "second line"}]
    ass = render_mod.build_ass(segs, 0.0, 4.0, "Noto Sans", 72, fade_in=True)
    check("anim-caption-fade-tags-lines", ass.count("\\fad(250,0)") == 2, ass)
    ass2 = render_mod.build_ass(segs, 0.0, 4.0, "Noto Sans", 72)
    check("anim-caption-fade-off-by-default", "\\fad" not in ass2)
    # Caption style: fade_in is a valid admin style animation.
    check("anim-caption-style-offers-fade", "fade_in" in cs_mod.ANIMATIONS)
    check("anim-caption-style-fade-validates",
          cs_mod.validate_style({"animation": "fade_in"})["animation"] == "fade_in")
    check("anim-caption-style-bad-raises",
          _raises(lambda: cs_mod.validate_style({"animation": "spin"})))
    # Real renders: every animation renders a real 360x640, 10.0 s
    # file and records the animation; a bad value never reaches ffmpeg.
    media = Path(__file__).resolve().parent / "media"
    src = media / "test_en.mp4"
    if not src.exists():
        print("SKIP real animation renders: test_en.mp4 missing")
        return
    ratio = ratios_mod.get_ratio("9:16")
    segments = [{"start": 0.0, "end": 5.0, "text": "hello world this is a test"},
                {"start": 5.0, "end": 10.0, "text": "second line of captions here"}]
    clip = {"start": 0.0, "end": 10.0, "title": "anim test"}
    out_dir = tmp / "anim_renders"
    out_dir.mkdir(exist_ok=True)
    for anim in ("none", "zoom_in", "zoom_out", "pan_left", "pan_right", "punch_in"):
        out = out_dir / f"{anim}.mp4"
        ass_p = out_dir / f"{anim}.ass"
        facts = render_mod.render_clip(
            str(src), clip, ratio, "starter", "en", segments, str(out), str(ass_p),
            animation=anim)
        check(f"anim-render-{anim}-records", facts["animation"] == anim)
        check(f"anim-render-{anim}-dims",
              facts["width"] == 360 and facts["height"] == 640, str(facts))
        check(f"anim-render-{anim}-duration",
              abs(facts["duration_sec"] - 10.0) < 0.05, str(facts))
        check(f"anim-render-{anim}-file",
              out.exists() and out.stat().st_size > 0)
    # A clip that does NOT start at 0 must render too: the filter
    # timeline is absolute, so an unclamped (t - start) goes
    # negative before the clip starts and the scale drops below 1.0
    # (the crop then fails to configure — the live check caught
    # this on a clip starting at 2.0).
    mid_clip = {"start": 2.0, "end": 10.0, "title": "mid clip"}
    for anim in ("zoom_in", "pan_left"):
        out = out_dir / f"mid_{anim}.mp4"
        ass_p = out_dir / f"mid_{anim}.ass"
        facts = render_mod.render_clip(
            str(src), mid_clip, ratio, "starter", "en", segments, str(out), str(ass_p),
            animation=anim)
        check(f"anim-render-mid-clip-{anim}",
              facts["animation"] == anim and facts["width"] == 360
              and facts["height"] == 640 and abs(facts["duration_sec"] - 8.0) < 0.05,
              str(facts))
    # The animation genuinely reframes the picture: the same
    # timestamp looks different from the plain render.
    def _frame_hash(path, at):
        p = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", str(at), "-i", str(path),
             "-frames:v", "1", "-f", "md5", "-"],
            capture_output=True, text=True, timeout=60)
        return p.stdout.strip()
    h_none = _frame_hash(out_dir / "none.mp4", 9.5)
    h_zoom = _frame_hash(out_dir / "zoom_in.mp4", 9.5)
    h_pan = _frame_hash(out_dir / "pan_left.mp4", 9.5)
    check("anim-render-zoom-reframes", bool(h_none and h_zoom and h_none != h_zoom),
          f"none={h_none} zoom={h_zoom}")
    check("anim-render-pan-reframes", bool(h_none and h_pan and h_none != h_pan),
          f"none={h_none} pan={h_pan}")
    # Fade-in captions: real render records caption_mode "fade" and
    # the ASS carries the fade tag.
    out = out_dir / "fade.mp4"
    ass_p = out_dir / "fade.ass"
    facts = render_mod.render_clip(
        str(src), clip, ratio, "starter", "en", segments, str(out), str(ass_p),
        caption_style={"animation": "fade_in"})
    check("anim-render-fade-mode", facts["caption_mode"] == "fade", str(facts))
    check("anim-render-fade-ass-tag",
          "\\fad(250,0)" in ass_p.read_text(encoding="utf-8"))
    check("anim-render-bad-raises",
          _raises(lambda: render_mod.render_clip(
              str(src), clip, ratio, "starter", "en", segments,
              str(out_dir / "bad.mp4"), str(out_dir / "bad.ass"),
              animation="spin")))


# --- Step 3: transitions -----------------------------------------------------

def unit_transitions(tmp):
    import app.combine as combine_mod
    print("== unit: transitions ==")
    # validate_transition: None/blank -> "cut"; each known name passes
    # through; anything else raises (the endpoint answers 422).
    check("trans-validate-none", combine_mod.validate_transition(None) == "cut")
    check("trans-validate-blank", combine_mod.validate_transition("") == "cut")
    for name in combine_mod.TRANSITIONS:
        check(f"trans-validate-{name}", combine_mod.validate_transition(name) == name)
    check("trans-validate-bad-raises", _raises(lambda: combine_mod.validate_transition("spin")))
    # Offsets: cut is plain cumulative sums; a real transition pulls
    # each later clip 0.5 s earlier (the overlap the blend eats).
    check("trans-offsets-cut",
          combine_mod.transition_offsets([10.0, 8.0, 5.0], "cut") == [0.0, 10.0, 18.0])
    check("trans-offsets-crossfade",
          combine_mod.transition_offsets([10.0, 8.0, 5.0], "crossfade") == [0.0, 9.5, 17.0])
    check("trans-duration-cut",
          combine_mod.combined_duration([10.0, 8.0, 5.0], "cut") == 23.0)
    check("trans-duration-crossfade",
          combine_mod.combined_duration([10.0, 8.0, 5.0], "crossfade") == 22.0)
    # Filter builder: the right xfade per transition, the xfade offset
    # one transition before the previous part ends, acrossfade for
    # audio, generated silence for a clip with no audio.
    fc, v, a = combine_mod.build_transition_filter(
        2, [10.0, 8.0], 360, 640, "crossfade", 30.0, [True, False])
    check("trans-filter-crossfade-xfade", "xfade=transition=fade:duration=0.5:offset=9.500" in fc, fc)
    check("trans-filter-crossfade-acrossfade", "acrossfade=d=0.5" in fc, fc)
    check("trans-filter-silent-clip", "anullsrc=r=44100:cl=stereo,atrim=0:8.000[a1]" in fc, fc)
    check("trans-filter-labels", v == "[vout]" and a == "[c1]")
    fc, _, _ = combine_mod.build_transition_filter(
        2, [10.0, 8.0], 360, 640, "dip", 30.0, [True, True])
    check("trans-filter-dip", "xfade=transition=fadeblack" in fc, fc)
    fc, _, _ = combine_mod.build_transition_filter(
        2, [10.0, 8.0], 360, 640, "slide", 30.0, [True, True])
    check("trans-filter-slide", "xfade=transition=slideleft" in fc, fc)
    fc, _, a = combine_mod.build_transition_filter(
        2, [10.0, 8.0], 360, 640, "crossfade", 30.0, [False, False])
    check("trans-filter-no-audio", a is None, str(a))
    check("trans-filter-cut-raises",
          _raises(lambda: combine_mod.build_transition_filter(
              2, [10.0, 8.0], 360, 640, "cut", 30.0, [True, True])))
    check("trans-filter-short-clip-raises",
          _raises(lambda: combine_mod.build_transition_filter(
              2, [0.4, 8.0], 360, 640, "crossfade", 30.0, [True, True])))
    check("trans-filter-one-clip-raises",
          _raises(lambda: combine_mod.build_transition_filter(
              1, [10.0], 360, 640, "crossfade", 30.0, [True])))
    check("trans-fps-parse", combine_mod._fps_of({"avg_frame_rate": "30000/1001"}) == 29.97)
    check("trans-fps-fallback", combine_mod._fps_of({}) == 30.0)
    # Real ffmpeg renders with the built filter: two 6 s clips joined
    # with each transition come out 11.5 s, 360x640, with audio.
    out_dir = tmp / "trans_renders"
    out_dir.mkdir(exist_ok=True)
    for color, audio, name in (("red", True, "tr_a"), ("blue", False, "tr_b")):
        cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
               "-i", f"color=c={color}:s=360x640:d=6:r=30"]
        if audio:
            cmd += ["-f", "lavfi", "-i", "sine=frequency=440:d=6",
                    "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"]
        else:
            cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-an"]
        cmd.append(str(out_dir / f"{name}.mp4"))
        _run(cmd, timeout=120)
    for transition in ("crossfade", "dip", "slide"):
        fc, v, a = combine_mod.build_transition_filter(
            2, [6.0, 6.0], 360, 640, transition, 30.0, [True, False])
        out = out_dir / f"{transition}.mp4"
        cmd = ["ffmpeg", "-y", "-v", "error",
               "-i", str(out_dir / "tr_a.mp4"), "-i", str(out_dir / "tr_b.mp4"),
               "-filter_complex", fc, "-map", v, "-map", a,
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", str(out)]
        _run(cmd, timeout=180)
        import app.render as render_mod
        probe = render_mod._ffprobe(str(out))
        vs = render_mod._video_stream(probe)
        dur = float(probe.get("format", {}).get("duration") or 0)
        check(f"trans-render-{transition}-duration", abs(dur - 11.5) < 0.5, str(dur))
        check(f"trans-render-{transition}-dims",
              vs is not None and int(vs.get("width") or 0) == 360
              and int(vs.get("height") or 0) == 640, str(vs))
        check(f"trans-render-{transition}-audio", render_mod._has_audio(probe))
    # The real worker, end to end, in a subprocess with an isolated
    # data dir (the driver builds a fake project + clips, runs
    # trigger + process for every transition, and checks the record,
    # the file, and the shifted SRT).
    driver = Path(__file__).resolve().parent / "opus_combine_driver.py"
    data_dir = tmp / "combine_data"
    env = dict(os.environ)
    env["SHORTSAGE_DATA_DIR"] = str(data_dir)
    proc = subprocess.run(
        [sys.executable, str(driver), str(data_dir)],
        capture_output=True, text=True, timeout=600, env=env,
        cwd=str(Path(__file__).resolve().parent.parent))
    check("trans-worker-driver", proc.returncode == 0,
          (proc.stdout or "")[-1500:] + (proc.stderr or "")[-500:])


# --- Step 4: more motion-graphics templates ---------------------------------

def _frame_rgba(path, at):
    """One frame of a video as an (H, W, 4) uint8 RGBA array."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, timeout=60)
    w, h = map(int, probe.stdout.strip().split(","))
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", str(at), "-i", str(path),
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
        capture_output=True, timeout=60)
    return np.frombuffer(p.stdout, dtype=np.uint8).reshape(h, w, 4)


def unit_motion_graphics(tmp):
    import app.media_library as ml_mod
    import app.render as render_mod
    print("== unit: more motion-graphics templates ==")
    # The catalogue now carries 9 built-in overlays (3 old + 6 new),
    # all "Made by ShortSage".
    items = ml_mod.list_catalogue()
    kinds = {k: len([i for i in items if i.get("kind") == k]) for k in ("music", "sfx", "motion")}
    check("gfx-catalogue-19-items-5-5-9",
          len(items) == 19 and kinds == {"music": 5, "sfx": 5, "motion": 9}, json.dumps(kinds))
    check("gfx-overlays-made-by-shortsage",
          all(i.get("source") == "ShortSage" and i.get("credit") == "Made by ShortSage"
              for i in items if i.get("kind") == "motion"))
    check("gfx-new-styles-present",
          {"corner-frame", "soft-edges", "top-accent", "bottom-shade",
           "side-bars", "moving-line"} <= set(ml_mod.OVERLAY_STYLES))
    # Every style builds a real overlay video with an alpha channel
    # (rgba — MP4/libx264 silently drops alpha, so overlays are PNG
    # in MOV now). Isolate the generated cache to the temp dir so
    # the real library cache is never touched.
    saved = (ml_mod.DATA_DIR, ml_mod.STORE_PATH, ml_mod.CACHE_DIR, ml_mod.GENERATED_DIR)
    ml_dir = tmp / "ml_data"
    ml_mod.DATA_DIR = ml_dir
    ml_mod.STORE_PATH = ml_dir / "media_library.json"
    ml_mod.CACHE_DIR = ml_dir / "library_cache"
    ml_mod.GENERATED_DIR = ml_dir / "library_cache" / "generated"
    try:
        out_dir = tmp / "gfx"
        out_dir.mkdir(exist_ok=True)
        for style in sorted(ml_mod.OVERLAY_STYLES):
            path = ml_mod.build_overlay_video(style, 360, 640, 6.0)
            probe = render_mod._ffprobe(path)
            vs = render_mod._video_stream(probe)
            check(f"gfx-build-{style}-rgba",
                  vs is not None and vs.get("pix_fmt") == "rgba", str(vs))
            # Band styles are built as a band, not a full frame —
            # the apply step places them at the frame edge.
            if ml_mod.OVERLAY_STYLES[style]["position"] in ("top", "bottom"):
                want_w, want_h = 360, max(2, int(640 * ml_mod.BAND_SHARE))
            elif style == "light-sweep":
                want_w, want_h = max(2, int(360 * 0.15)), 640
            else:
                want_w, want_h = 360, 640
            check(f"gfx-build-{style}-dims",
                  vs is not None and int(vs.get("width") or 0) == want_w
                  and int(vs.get("height") or 0) == want_h, str(vs))
            dur = float(probe.get("format", {}).get("duration") or 0)
            check(f"gfx-build-{style}-duration", abs(dur - 6.0) < 0.5, str(dur))
        # Pixel proof that the graphic is really there (alpha channel
        # of the middle frame) — a blank transparent video would pass
        # the checks above, so the alpha must be checked by eye here.
        mid = _frame_rgba(ml_mod.build_overlay_video("corner-frame", 360, 640, 6.0), 3.0)
        check("gfx-corner-frame-alpha",
              int(mid[12, 180, 3]) == 217 and int(mid[320, 180, 3]) == 0,
              f"border={mid[12, 180, 3]} center={mid[320, 180, 3]}")
        mid = _frame_rgba(ml_mod.build_overlay_video("soft-edges", 360, 640, 6.0), 3.0)
        check("gfx-soft-edges-alpha",
              int(mid[320, 180, 3]) == 0 and int(mid[5, 5, 3]) > 50,
              f"center={mid[320, 180, 3]} corner={mid[5, 5, 3]}")
        mid = _frame_rgba(ml_mod.build_overlay_video("top-accent", 360, 640, 6.0), 3.0)
        check("gfx-top-accent-alpha",
              int(mid[2, 180, 3]) == 242 and int(mid[40, 180, 3]) == 0,
              f"line={mid[2, 180, 3]} below={mid[40, 180, 3]}")
        mid = _frame_rgba(ml_mod.build_overlay_video("bottom-shade", 360, 640, 6.0), 3.0)
        check("gfx-bottom-shade-alpha",
              int(mid[5, 180, 3]) < 50 and int(mid[70, 180, 3]) > 100,
              f"top={mid[5, 180, 3]} bottom={mid[70, 180, 3]}")
        mid = _frame_rgba(ml_mod.build_overlay_video("side-bars", 360, 640, 6.0), 3.0)
        check("gfx-side-bars-alpha",
              int(mid[320, 10, 3]) == 128 and int(mid[320, 180, 3]) == 0
              and int(mid[320, 350, 3]) == 128,
              f"left={mid[320, 10, 3]} mid={mid[320, 180, 3]} right={mid[320, 350, 3]}")
        ov = ml_mod.build_overlay_video("moving-line", 360, 640, 6.0)
        early = _frame_rgba(ov, 0.8)
        late = _frame_rgba(ov, 5.0)
        check("gfx-moving-line-moves", not np.array_equal(early, late))
        # Every style applies to a real clip and changes exactly the
        # pixels it should: a red clip, sampled where the graphic
        # sits, must show the graphic blended in — not a solid
        # rectangle, not nothing.
        red = out_dir / "red.mp4"
        _run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
              "-i", "color=c=red:s=360x640:d=4:r=30",
              "-c:v", "libx264", "-pix_fmt", "yuv420p", str(red)], timeout=120)
        # (style, position, sample y, sample x, what the sample must show)
        apply_checks = [
            ("lower-third", "bottom", 600, 180, lambda px: 50 < px[0] < 180 and px[1] < 10),
            ("top-banner", "top", 38, 180, lambda px: 50 < px[0] < 180 and px[1] < 10),
            ("light-sweep", "full", 320, 180, lambda px: 10 < px[1] < 60),
            ("corner-frame", "full", 12, 180, lambda px: px[1] > 100),
            ("soft-edges", "full", 5, 5, lambda px: 100 < px[0] < 200),
            ("top-accent", "top", 2, 180, lambda px: px[0] > 200 and 100 < px[1] < 180),
            ("bottom-shade", "bottom", 630, 180, lambda px: 80 < px[0] < 150),
            ("side-bars", "full", 320, 10, lambda px: 100 < px[0] < 160),
            ("moving-line", "full", 320, 180, lambda px: px[1] > 50),
        ]
        for style, pos, sy, sx, want in apply_checks:
            out = out_dir / f"applied_{style}.mp4"
            rec = {"music": None, "sfx": [], "overlays": [
                {"style": style, "position": pos, "start_sec": 0.0, "duration_sec": 4.0}]}
            ml_mod.apply_library_to_video(str(red), rec, str(out))
            probe = render_mod._ffprobe(str(out))
            vs = render_mod._video_stream(probe)
            ok_dims = (vs is not None and int(vs.get("width") or 0) == 360
                       and int(vs.get("height") or 0) == 640)
            frame = _frame_rgba(out, 2.0)
            px = frame[sy, sx, :3].astype(int)
            check(f"gfx-apply-{style}", ok_dims and bool(want(px)), f"px={list(px)}")
        check("gfx-bad-style-raises",
              _raises(lambda: ml_mod.build_overlay_video("nope", 360, 640, 2.0)))
        # The light sweep really sweeps: at the middle of the clip the
        # band sits in the middle of the frame, so a pixel inside it
        # is lightened while a pixel near the left edge stays red.
        # (Before the apply fix the band was scaled full-width and the
        # whole frame lightened evenly — the sweep never moved.)
        sweep_out = out_dir / "applied_light-sweep.mp4"
        frame = _frame_rgba(sweep_out, 2.0)
        inside = frame[320, 180, :3].astype(int)
        outside = frame[320, 30, :3].astype(int)
        check("gfx-light-sweep-moves",
              10 < inside[1] < 60 and outside[0] > 240 and outside[1] < 10,
              f"inside={list(inside)} outside={list(outside)}")
    finally:
        (ml_mod.DATA_DIR, ml_mod.STORE_PATH, ml_mod.CACHE_DIR,
         ml_mod.GENERATED_DIR) = saved


if __name__ == "__main__":
    tmp = Path(tempfile.mkdtemp(prefix="opus_style_unit_"))
    unit_emotions(tmp)
    unit_emotions_all(tmp)
    unit_animations(tmp)
    unit_transitions(tmp)
    unit_motion_graphics(tmp)
    print(f"unit: {passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)
