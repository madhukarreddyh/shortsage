"""Emotion moments for ShortSage (Opus-style features, Step 1,
expanded to all emotions 2026-11-26).

The detector finds audible emotion moments from the audio itself,
with plain signal processing (numpy + ffmpeg, no model, no
network). Sixty labelled feelings are marked, in plain words
— 59 per-window detectors plus the mood-swings pattern, which
is found by looking across the moments in one segment:

- Audience reactions (audio-strong): applause, cheering,
  laughter.
- Speaker feelings: joy (shown as Happy), excitement, sadness,
  crying, anger (shown as Angry), shouting, fear, surprise
  (covers shocked), disgust, calm (covers relaxed), confusion,
  tension, pride, love, whispering, boredom, hungry, pain,
  fighting, tired, nervous, embarrassed, lonely, hopeful,
  disappointed, frustrated, jealous, guilty, determined,
  grateful, anxious, amazed, curious, confident, playful,
  serious, romantic, inspired, worried, stressed, panicked,
  brave, shy, friendly, gentle, energetic, sleepy, heartbroken,
  sorry, pleading, nostalgic, helpless, suspicious, annoyed,
  delighted, content, and the mood-swings pattern. Neutral is
  the baseline reference — it is never marked as a moment.

This is a HEURISTIC detector, not a trained classifier — the
module says so in its results. A moment carries a confidence
0-100 (how far the signal cleared the gates), never a claim of
certainty. Like ``visual.py`` it is best-effort: any failure
returns status "failed" with the reason and never fails an
analysis; a file with no detected moments returns status "ok"
with an empty list. Only moments with confidence >= 60 are ever
marked — a low-confidence guess is not a moment.

Detection runs on 100 ms windows of mono 16 kHz PCM (decoded
with ffmpeg, the same path ``audio.extract_audio`` +
``speech_enhance`` use). Per window: RMS, zero-crossing rate,
spectral centroid, spectral flatness, the 2-8 kHz energy share,
the 4-8 kHz (harshness) share, the under-500 Hz share, the 85%
spectral rolloff, pitch (f0) and pitch confidence from
autocorrelation, plus rolling measures: envelope pulse rate
(syllables / sobs per second), pause fraction, onset rise (how
fast the loudness jumps), and pitch spread / jitter. The loudness
baseline is the rolling median RMS over a 10 s window, so a quiet
room and a loud room are judged against themselves, not an
absolute level. Windows that clear an emotion's gates are merged
into moments (gaps up to 0.3 s); moments shorter than 0.4 s are
dropped (a single clap is not applause).

Reliability tiers (see EMOTION_SIGNALS for each emotion):
- audio-strong: the sound alone is distinctive enough to mark
  (applause, cheering, laughter, crying, whispering, shouting,
  excitement, surprise).
- audio + words: the sound narrows it down and the transcript
  words for the same segment settle it (joy, sadness, anger,
  fear, boredom, confusion, tension, pride, and the 33 other
  audio+words feelings). Without matching
  words these need a much stronger sound to fire at all.
- words-required: the sound alone cannot tell these apart from
  ordinary calm or sad speech, so they are only ever marked when
  the transcript words agree AND the sound is consistent
  (disgust, calm, love, hungry, pain, content, romantic, gentle).
  Without words they never fire — that is
  honest, not a gap to paper over: a soft slow voice with no
  words to go on is just a soft slow voice.

The transcript words are matched per segment (the analysis
already has them); the word lists cover English plus Hindi and
Telugu cue words for the clearest feelings. Words never mark a
moment on their own — the sound must agree too.

The moments are mapped onto transcript segments
(``segment_emotions``: segment index -> {emotion, score,
confidence, reason}) and fused into highlight scores by
``virality.apply_emotions_to_highlights`` — the same blend
pattern as the visual fusion, with its own admin weight
(default 15, 0-50). Fusion changes scores, never which clips
are picked: an emotion moment lifts its clip's score so it
surfaces first in the "Best first" sort.

User-facing labels are plain words, never technical terms:
applause -> "Applause", laughter -> "Big laugh", excitement ->
"Exciting moment", and the rest likewise (see EMOTION_LABELS).
No provider or model name ever appears here.
"""
import logging
import math
import os
import re
import subprocess
import tempfile
import wave

import numpy as np

logger = logging.getLogger("shortsage.emotions")

_WORD_RE = re.compile(r"[\w']+", re.UNICODE)

SR = 16000
WIN_SEC = 0.1
WIN = int(SR * WIN_SEC)
BASELINE_SEC = 30.0
BASELINE_PERCENTILE = 30.0
MERGE_GAP_SEC = 0.3
MIN_MOMENT_SEC = 0.4
MAX_MOMENT_SEC = 10.0
FFT_CHUNK = 2048

# Gate thresholds (tuned on synthetic fixtures + real speech files;
# see backend/tests/test_opus_style.py). All are relative to the
# file's own baseline unless noted. The three original emotions keep
# their exact gates — new emotions were tuned not to steal their
# windows (see the per-emotion notes in the vote loop).
APPLAUSE_FLATNESS = 0.15
APPLAUSE_HF_RATIO = 0.40
APPLAUSE_ZCR_MULT = 2.5
APPLAUSE_MAX_MOD_CV = 0.30
APPLAUSE_RMS_MULT = 1.05
# Applause is crowd noise — it has no pitch at all. A loud
# voiced shout is just as noisy and bright, but it HAS a pitch
# (the voice), so a pitch-confidence gate keeps a shout from
# reading as applause. A real clap has almost no pitch to track.
APPLAUSE_MAX_F0_CONF = 0.25
LAUGHTER_MOD_CV = 0.50
LAUGHTER_MIN_PEAK_RATE = 3.0
LAUGHTER_FLATNESS = 0.05
LAUGHTER_HF_RATIO = 0.08
LAUGHTER_ZCR_MULT = 1.25
LAUGHTER_CENTROID_MULT = 1.15
LAUGHTER_RMS_MULT = 1.30
LAUGHTER_MIN_SEC = 0.6
EXCITEMENT_RMS_MULT = 2.8
EXCITEMENT_CENTROID_MULT = 1.15
EXCITEMENT_MAX_MOD_CV = 0.30
EXCITEMENT_MIN_SEC = 0.8
# New audience reaction: cheering (a crowd shouting with joy).
# Like applause it is loud and steady, but it is VOICED crowd
# noise — a clear crowd roar, not clapping — so it is flatter in
# spectrum (low flatness), lower in zero-crossings, and has no
# clear single pitch (low pitch confidence). Applause is checked
# first, so a clapping crowd never reads as cheering.
CHEERING_RMS_MULT = 1.8
# A crowd roar is voiced (many voices) so it is not as flat or
# as high in zero-crossings as applause, but it is still noisier
# and brighter than one voice — the bounds sit between a single
# voice and applause, not at the single-voice end. The
# zero-crossing cap is generous (15x): a crowd's many voices
# cross zero often, and only applause — pure broadband noise,
# ~30x — sits above it.
CHEERING_MAX_FLATNESS = 0.25
CHEERING_MAX_ZCR_MULT = 15.0
CHEERING_MAX_F0_CONF = 0.45
CHEERING_MAX_MOD_CV = 0.30
CHEERING_MIN_SEC = 0.8
# Crying: sobs pulse SLOWER than laughter (~1-2/s, not ~4/s),
# breathy, low-pitched, with pauses between sobs. The slow pulse
# rate is what keeps a laugh from reading as crying.
CRYING_MIN_PEAK_RATE = 0.8
CRYING_MAX_PEAK_RATE = 2.5
CRYING_FLATNESS = 0.05
CRYING_MAX_F0_MULT = 1.3
CRYING_MIN_PAUSE = 0.15
CRYING_MIN_SEC = 0.8
# Whispering: very quiet AND breathy (high flatness, strong
# highs) AND no clear pitch. Near-silence is excluded by the
# absolute floor — a pause between words is not whispering.
WHISPER_MIN_RMS = 0.005
WHISPER_FLATNESS = 0.12
WHISPER_HF_RATIO = 0.30
WHISPER_MAX_F0_CONF = 0.40
WHISPER_MIN_SEC = 0.8
# Shouting: excitement turned up past 4x baseline with harsh
# highs. Louder than the excitement gate on purpose, so a loud
# cheer is excitement and a louder, harsher yell is shouting.
SHOUT_RMS_MULT = 4.0
SHOUT_HF48_SHARE = 0.10
SHOUT_CENTROID_MULT = 1.15
# A shout is a STEADY loud yell — the envelope holds. An angry
# voice is chopped and pulsing (its modulation sits near 0.27),
# so the steadiness cap sits below that, at 0.20, and anger is
# never claimed as a shout.
SHOUT_MAX_MOD_CV = 0.20
SHOUT_MIN_SEC = 0.6
# Speaker feelings, strong-audio gates (fire on sound alone):
# anger — loud, harsh, fast, sharp onsets; fear — high pitch
# that wobbles, fast, breathy; surprise — a fast loudness jump
# with a pitch jump, brief; joy — bright, raised pitch, fast,
# moderately loud (below the excitement band).
ANGER_RMS_MULT = 2.0
ANGER_HF48_SHARE = 0.12
ANGER_MIN_PEAK_RATE = 4.0
ANGER_MIN_SEC = 0.6
FEAR_F0_MULT = 1.4
FEAR_MIN_JITTER = 5.0
FEAR_MIN_PEAK_RATE = 3.5
FEAR_FLATNESS = 0.03
FEAR_MIN_SEC = 0.8
SURPRISE_RISE_MULT = 2.2
SURPRISE_F0_MULT = 1.6
SURPRISE_RMS_MULT = 1.2
SURPRISE_MIN_SEC = 0.4
JOY_F0_MULT = 1.25
JOY_MIN_PEAK_RATE = 4.0
JOY_CENTROID_MULT = 1.10
JOY_MIN_RMS_MULT = 1.3
JOY_MAX_RMS_MULT = 2.6
JOY_MIN_SEC = 0.6
# Speaker feelings, weak-audio gates (fire only with matching
# transcript words, or on a much stronger sound — see the vote
# loop): sadness, boredom, confusion, tension, pride. Each is a
# quiet/slow/pause-heavy shape; the words are what tell them
# apart, so without words the bar is far higher.
SAD_MAX_F0_MULT = 0.85
SAD_MIN_PAUSE = 0.20
SAD_MAX_PEAK_RATE = 2.5
SAD_MIN_SEC = 0.8
SAD_EXTREME_PAUSE = 0.35
BORED_MAX_SPREAD = 12.0
BORED_MIN_PAUSE = 0.20
BORED_MAX_PEAK_RATE = 2.5
BORED_MIN_SEC = 0.8
BORED_EXTREME_SPREAD = 6.0
CONF_MIN_PAUSE = 0.30
CONF_MAX_PEAK_RATE = 2.5
CONF_MIN_SEC = 0.8
CONF_EXTREME_PAUSE = 0.45
TENSION_MIN_PEAK_RATE = 4.0
TENSION_MAX_F0_MULT = 0.90
TENSION_MIN_SEC = 0.6
PRIDE_MAX_PEAK_RATE = 3.0
PRIDE_MAX_MOD_CV = 0.30
PRIDE_MIN_SEC = 0.8
# Words-required emotions (never fire on sound alone): disgust,
# calm, love. The sound must only be CONSISTENT (soft, slow,
# low-pitched) — the words do the telling.
DISGUST_MAX_F0_MULT = 0.85
DISGUST_MAX_PEAK_RATE = 2.5
DISGUST_MIN_LOW_SHARE = 0.45
DISGUST_MIN_SEC = 0.8
CALM_MAX_SPREAD = 15.0
CALM_MAX_MOD_CV = 0.40
CALM_MIN_SEC = 0.8
LOVE_MAX_F0_MULT = 0.95
LOVE_MIN_LOW_SHARE = 0.35
LOVE_MIN_SEC = 0.8
# New cued emotions (second + third scope updates, 2026-11-26).
# Most reuse the family gates above (anger / fear / joy / pride
# / sadness); only the ones with a distinct bar get their own.
# Panicked is fear turned up: a higher pitch and a much faster
# rate than ordinary fear. Energetic is excitement turned fast:
# louder and quicker than joy, but below the shouting band.
# Annoyed is anger turned down: a milder loudness and a lower
# harshness bar than full anger.
PANICKED_F0_MULT = 1.8
PANICKED_MIN_PEAK_RATE = 5.0
PANICKED_MIN_SEC = 0.6
ENERGETIC_MIN_PEAK_RATE = 5.0
ENERGETIC_MIN_RMS_MULT = 1.8
ENERGETIC_MIN_SEC = 0.6
ANNOYED_RMS_MULT = 1.5
ANNOYED_HF48_SHARE = 0.08
ANNOYED_MIN_PEAK_RATE = 3.0
ANNOYED_MIN_SEC = 0.6
# Words-required newcomers (never fire on sound alone): hungry,
# pain, content, romantic, gentle. The sound must only be
# CONSISTENT (soft, slow) — the words do the telling.
HUNGRY_MAX_PEAK_RATE = 3.0
HUNGRY_MIN_SEC = 0.8
PAIN_MAX_F0_MULT = 0.90
PAIN_MIN_SEC = 0.8
CONTENT_MAX_SPREAD = 15.0
CONTENT_MAX_MOD_CV = 0.40
CONTENT_MIN_SEC = 0.8
ROMANTIC_MAX_F0_MULT = 0.95
ROMANTIC_MIN_LOW_SHARE = 0.35
ROMANTIC_MIN_SEC = 0.8
GENTLE_MAX_SPREAD = 15.0
GENTLE_MAX_MOD_CV = 0.40
GENTLE_MIN_SEC = 0.8

# A moment is only ever marked when its confidence is real.
MIN_CONFIDENCE = 60

EMOTIONS = ("applause", "cheering", "laughter", "crying", "whispering",
            "shouting", "excitement", "joy", "sadness", "anger", "fear",
            "surprise", "disgust", "calm", "confusion", "tension",
            "pride", "love", "boredom",
            # Second scope update (2026-11-26): 15 new detectors.
            # Happy/Angry/Shocked/Relaxed are merges, not new keys
            # (joy -> "Happy", anger -> "Angry", surprise covers
            # shocked, calm covers relaxed). Mood swings is a
            # pattern across moments, not a per-window detector,
            # so it lives in EMOTION_LABELS/EMOTION_REASONS only.
            "hungry", "pain", "fighting", "tired", "nervous",
            "embarrassed", "lonely", "hopeful", "disappointed",
            "frustrated", "jealous", "guilty", "determined",
            "grateful", "anxious",
            # Third scope update (2026-11-26): 25 new detectors.
            "amazed", "curious", "confident", "playful", "serious",
            "romantic", "inspired", "worried", "stressed", "panicked",
            "brave", "shy", "friendly", "gentle", "energetic", "sleepy",
            "heartbroken", "sorry", "pleading", "nostalgic", "helpless",
            "suspicious", "annoyed", "delighted", "content")

EMOTION_LABELS = {
    "applause": "Applause",
    "cheering": "Cheering",
    "laughter": "Big laugh",
    "crying": "Crying",
    "whispering": "Whispering",
    "shouting": "Shouting",
    "excitement": "Exciting moment",
    "joy": "Happy",  # merged label: Joy is shown as "Happy"
    "sadness": "Sad moment",
    "anger": "Angry",  # merged label: Anger is shown as "Angry"
    "fear": "Scared moment",
    "surprise": "Surprising moment",
    "disgust": "Disgust",
    "calm": "Calm moment",
    "confusion": "Confusing moment",
    "tension": "Tense moment",
    "pride": "Proud moment",
    "love": "Loving moment",
    "boredom": "Boring moment",
    # Second scope update (2026-11-26).
    "hungry": "Hungry",
    "pain": "Pain",
    "fighting": "Fighting",
    "tired": "Tired",
    "nervous": "Nervous",
    "embarrassed": "Embarrassed",
    "lonely": "Lonely",
    "hopeful": "Hopeful",
    "disappointed": "Disappointed",
    "frustrated": "Frustrated",
    "jealous": "Jealous",
    "guilty": "Guilty",
    "determined": "Determined",
    "grateful": "Grateful",
    "anxious": "Anxious",
    # Third scope update (2026-11-26).
    "amazed": "Amazed",
    "curious": "Curious",
    "confident": "Confident",
    "playful": "Playful",
    "serious": "Serious",
    "romantic": "Romantic",
    "inspired": "Inspired",
    "worried": "Worried",
    "stressed": "Stressed",
    "panicked": "Panicked",
    "brave": "Brave",
    "shy": "Shy",
    "friendly": "Friendly",
    "gentle": "Gentle",
    "energetic": "Energetic",
    "sleepy": "Sleepy",
    "heartbroken": "Heartbroken",
    "sorry": "Sorry",
    "pleading": "Pleading",
    "nostalgic": "Nostalgic",
    "helpless": "Helpless",
    "suspicious": "Suspicious",
    "annoyed": "Annoyed",
    "delighted": "Delighted",
    "content": "Content",
    # Pattern (not a per-window detector): the feeling changing
    # fast inside one segment.
    "mood_swings": "Mood swings",
}

EMOTION_REASONS = {
    "applause": "The crowd claps here — a moment people reacted to.",
    "cheering": "The crowd cheers here — a moment people loved.",
    "laughter": "People laugh here — a moment that landed.",
    "crying": "Someone is crying here — a heavy moment.",
    "whispering": "Someone whispers here — a quiet, close moment.",
    "shouting": "Someone shouts here — a loud moment.",
    "excitement": "Voices lift here — an exciting moment.",
    "joy": "A happy moment — the voice lifts and brightens.",
    "sadness": "A sad moment — the voice drops and slows.",
    "anger": "An angry moment — the voice turns loud and harsh.",
    "fear": "A frightening moment — the voice shakes and rises.",
    "surprise": "A surprising moment — the voice jumps suddenly.",
    "disgust": "A moment of disgust — the words and the voice agree.",
    "calm": "A calm moment — the voice stays soft and even.",
    "confusion": "A confusing moment — the speaker hesitates.",
    "tension": "A tense moment — the voice is tight and quick.",
    "pride": "A proud moment — the voice is sure and steady.",
    "love": "A loving moment — the voice turns soft and warm.",
    "boredom": "A boring moment — the voice goes flat and slow.",
    "hungry": "Someone sounds hungry here — a moment of hunger.",
    "pain": "Someone sounds in pain here — a hurting moment.",
    "fighting": "People are fighting here — a heated moment.",
    "tired": "Someone sounds tired here — a worn-out moment.",
    "nervous": "Someone sounds nervous here — a jittery moment.",
    "embarrassed": "Someone sounds embarrassed here — an awkward moment.",
    "lonely": "Someone sounds lonely here — a moment of feeling alone.",
    "hopeful": "Someone sounds hopeful here — a moment of hope.",
    "disappointed": "Someone sounds disappointed here — a let-down moment.",
    "frustrated": "Someone sounds frustrated here — a stuck moment.",
    "jealous": "Someone sounds jealous here — a moment of envy.",
    "guilty": "Someone sounds guilty here — a moment of regret.",
    "determined": "Someone sounds determined here — a moment of resolve.",
    "grateful": "Someone sounds grateful here — a thankful moment.",
    "anxious": "Someone sounds anxious here — a worried moment.",
    "amazed": "Someone sounds amazed here — a moment of wonder.",
    "curious": "Someone sounds curious here — a moment of questions.",
    "confident": "Someone sounds confident here — a sure moment.",
    "playful": "Someone sounds playful here — a light, fun moment.",
    "serious": "Someone sounds serious here — a grave moment.",
    "romantic": "Someone sounds romantic here — a loving moment.",
    "inspired": "Someone sounds inspired here — a moved moment.",
    "worried": "Someone sounds worried here — a moment of concern.",
    "stressed": "Someone sounds stressed here — a pressured moment.",
    "panicked": "Someone sounds panicked here — a moment of alarm.",
    "brave": "Someone sounds brave here — a courageous moment.",
    "shy": "Someone sounds shy here — a quiet, held-back moment.",
    "friendly": "Someone sounds friendly here — a warm moment.",
    "gentle": "Someone sounds gentle here — a soft, kind moment.",
    "energetic": "Someone sounds energetic here — a lively moment.",
    "sleepy": "Someone sounds sleepy here — a drowsy moment.",
    "heartbroken": "Someone sounds heartbroken here — a moment of deep loss.",
    "sorry": "Someone sounds sorry here — an apologetic moment.",
    "pleading": "Someone sounds pleading here — a begging moment.",
    "nostalgic": "Someone sounds nostalgic here — a moment of old memories.",
    "helpless": "Someone sounds helpless here — a moment of feeling stuck.",
    "suspicious": "Someone sounds suspicious here — a doubting moment.",
    "annoyed": "Someone sounds annoyed here — an irritated moment.",
    "delighted": "Someone sounds delighted here — a moment of joy.",
    "content": "Someone sounds content here — a satisfied moment.",
    "mood_swings": "The feeling changes fast here — a moment of shifting moods.",
}

# How each emotion is driven, for the code and the docs. "audio"
# means the sound alone can mark it; "audio+words" means the
# sound narrows it down and the transcript words settle it (a
# much stronger sound can mark it without words); "words" means
# the words are required — the sound alone cannot tell it apart
# from ordinary calm or sad speech, so without words it never
# fires. That last group is honest, not a gap to paper over.
EMOTION_SIGNALS = {
    "applause": ("audio", "broadband noise + strong highs + very high zero-crossings + steady envelope"),
    "cheering": ("audio", "loud voiced crowd roar + steady envelope + no clear single pitch"),
    "laughter": ("audio", "pulsing envelope ~4/s + breathy brightness"),
    "crying": ("audio", "slow sobs ~1-2/s + breathy + low pitch + pauses between sobs"),
    "whispering": ("audio", "very quiet + breathy + strong highs + no clear pitch"),
    "shouting": ("audio", "loudness past 4x baseline + harsh highs + steady"),
    "excitement": ("audio", "loudness past 2.8x baseline + bright + steady"),
    "joy": ("audio+words", "bright + raised pitch + fast + moderately loud; words settle it vs excitement"),
    "sadness": ("audio+words", "quiet + slow + low pitch + pauses; words settle it vs calm"),
    "anger": ("audio+words", "loud + harsh highs + fast + sharp onsets; words settle it vs shouting"),
    "fear": ("audio+words", "high pitch + pitch wobble + fast + breathy; words settle it vs surprise"),
    "surprise": ("audio", "fast loudness jump + pitch jump, brief"),
    "disgust": ("words", "low pitch + slow + low-heavy sound; words required — sound alone cannot tell it from a low sad voice"),
    "calm": ("words", "soft + slow + even pitch + low modulation; words required — sound alone cannot tell it from neutral speech"),
    "confusion": ("audio+words", "pause-heavy + slow + hesitant; filler words settle it"),
    "tension": ("audio+words", "quiet + fast + clipped + low pitch; words settle it vs nervous speech"),
    "pride": ("audio+words", "loud + clear + slow + steady; words settle it vs excitement"),
    "love": ("words", "soft + warm low-heavy sound; words required — sound alone cannot tell it from calm"),
    "boredom": ("audio+words", "flat pitch + slow + low energy + pauses; words settle it vs sadness"),
    "hungry": ("words", "no distinct sound — a low, quiet voice; words required, sound alone cannot tell hunger from tiredness"),
    "pain": ("words", "low groan or sharp cry + words; words required — the sound alone cannot tell pain from a low sad voice"),
    "fighting": ("audio+words", "loud + harsh highs + fast + chopped; words settle it vs anger"),
    "tired": ("audio+words", "slow + low + flat pitch + pauses; words settle it vs boredom"),
    "nervous": ("audio+words", "high pitch + wobble + fast + breathy; words settle it vs fear"),
    "embarrassed": ("audio+words", "hesitant + pauses + quiet; words settle it vs shyness"),
    "lonely": ("audio+words", "quiet + slow + low pitch + pauses; words settle it vs sadness"),
    "hopeful": ("audio+words", "bright + raised pitch + fast; words settle it vs joy"),
    "disappointed": ("audio+words", "low + slow + flat; words settle it vs sadness"),
    "frustrated": ("audio+words", "loud + harsh + clipped + fast; words settle it vs anger"),
    "jealous": ("audio+words", "loud + harsh + clipped; words settle it vs anger"),
    "guilty": ("audio+words", "quiet + low + hesitant + pauses; words settle it vs sadness"),
    "determined": ("audio+words", "loud + clear + slow + steady; words settle it vs pride"),
    "grateful": ("audio+words", "bright + warm + raised pitch; words settle it vs joy"),
    "anxious": ("audio+words", "high pitch + wobble + fast + breathy; words settle it vs fear"),
    "amazed": ("audio+words", "bright + raised pitch + fast; words settle it vs surprise"),
    "curious": ("audio+words", "bright + raised pitch + fast + rising; words settle it vs joy"),
    "confident": ("audio+words", "loud + clear + slow + steady; words settle it vs pride"),
    "playful": ("audio+words", "bright + fast + bouncy; words settle it vs joy"),
    "serious": ("audio+words", "low + slow + steady + flat; words settle it vs calm"),
    "romantic": ("words", "soft + warm low-heavy sound; words required — sound alone cannot tell it from love"),
    "inspired": ("audio+words", "bright + raised pitch + fast; words settle it vs joy"),
    "worried": ("audio+words", "high pitch + wobble + fast + breathy; words settle it vs fear"),
    "stressed": ("audio+words", "high pitch + wobble + fast + tense; words settle it vs fear"),
    "panicked": ("audio+words", "very high pitch + very fast + breathy + loud; words settle it vs fear"),
    "brave": ("audio+words", "loud + clear + slow + steady; words settle it vs pride"),
    "shy": ("audio+words", "quiet + hesitant + pauses; words settle it vs confusion"),
    "friendly": ("audio+words", "bright + warm + moderate; words settle it vs joy"),
    "gentle": ("words", "soft + slow + even pitch; words required — sound alone cannot tell it from calm"),
    "energetic": ("audio+words", "loud + bright + very fast; words settle it vs excitement"),
    "sleepy": ("audio+words", "very slow + very quiet + long pauses; words settle it vs boredom"),
    "heartbroken": ("audio+words", "quiet + slow + low pitch + pauses; words settle it vs sadness"),
    "sorry": ("audio+words", "quiet + low + slow; words settle it vs sadness"),
    "pleading": ("audio+words", "rising pitch + urgent + fast; words settle it vs fear"),
    "nostalgic": ("audio+words", "soft + slow + warm; words settle it vs love"),
    "helpless": ("audio+words", "quiet + low + slow; words settle it vs sadness"),
    "suspicious": ("audio+words", "low + slow + careful; words settle it vs confusion"),
    "annoyed": ("audio+words", "moderately loud + clipped + harsh; words settle it vs anger"),
    "delighted": ("audio+words", "bright + raised pitch + fast + strong; words settle it vs joy"),
    "content": ("words", "soft + slow + even pitch; words required — sound alone cannot tell it from calm"),
    "mood_swings": ("pattern", "the feeling changes fast inside one segment (e.g. calm, then shouting, then crying); found by looking across the moments in a segment, not by one window's sound"),
}


def emotion_label(emotion: str) -> str:
    """Plain-words label for an emotion key (safe fallback)."""
    return EMOTION_LABELS.get(str(emotion or ""), "Big moment")


def _decode_mono16k(wav_path: str) -> np.ndarray:
    """Mono 16 kHz float PCM from a WAV file (the analysis job's
    extracted audio). Raises ValueError on an unreadable file."""
    try:
        with wave.open(wav_path, "rb") as w:
            sr = w.getframerate()
            ch = w.getnchannels()
            n = w.getnframes()
            raw = w.readframes(n)
    except (wave.Error, OSError) as e:
        raise ValueError("Could not read the audio for emotion detection.") from e
    if n == 0 or sr <= 0:
        raise ValueError("Could not read the audio for emotion detection.")
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1)
    if sr != SR:
        # Resample by linear interpolation (good enough for energy /
        # spectral gates; this is a heuristic, not a transcription).
        target = np.arange(0, len(pcm), sr / SR)
        pcm = np.interp(target, np.arange(len(pcm)), pcm)
    return pcm


def _window_features(pcm: np.ndarray) -> dict:
    """Per-100ms-window features: rms, zcr, centroid, flatness,
    hf_ratio — plus a 50 ms RMS series for the envelope-modulation
    (laughter) measure, where 100 ms windows are too coarse to see
    0.15 s syllables. Returns dicts of 1-D float arrays, one value
    per window (rms50 has two values per 100 ms window). FFT is
    chunked so a long video never holds a giant spectrum matrix.

    Added for the full-emotion set: pitch (f0 + pitch confidence
    from FFT autocorrelation, 50-500 Hz), the under-500 Hz energy
    share, the 4-8 kHz (harshness) share and the 85% spectral
    rolloff — all from the same chunked FFT, so they cost one
    extra pass, not a second decode."""
    n_win = len(pcm) // WIN
    if n_win == 0:
        return {"rms": np.zeros(0), "zcr": np.zeros(0),
                "centroid": np.zeros(0), "flatness": np.zeros(0),
                "hf_ratio": np.zeros(0), "rms50": np.zeros(0),
                "f0": np.zeros(0), "f0_conf": np.zeros(0),
                "low_share": np.zeros(0), "hf48_share": np.zeros(0),
                "rolloff": np.zeros(0)}
    frames = pcm[:n_win * WIN].reshape(n_win, WIN)
    rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-12)
    half = frames.reshape(n_win, 2, WIN // 2)
    rms50 = np.sqrt(np.mean(half ** 2, axis=2) + 1e-12).reshape(-1)
    signs = frames > 0
    zcr = np.sum(signs[:, 1:] != signs[:, :-1], axis=1).astype(np.float64) / WIN
    freqs = np.fft.rfftfreq(WIN, 1.0 / SR)
    hf_mask = (freqs >= 2000.0) & (freqs <= 8000.0)
    hf48_mask = (freqs >= 4000.0) & (freqs <= 8000.0)
    low_mask = freqs < 500.0
    centroid = np.zeros(n_win)
    flatness = np.zeros(n_win)
    hf_ratio = np.zeros(n_win)
    low_share = np.zeros(n_win)
    hf48_share = np.zeros(n_win)
    rolloff = np.zeros(n_win)
    for start in range(0, n_win, FFT_CHUNK):
        chunk = frames[start:start + FFT_CHUNK]
        spec = np.abs(np.fft.rfft(chunk * np.hanning(WIN), axis=1)) + 1e-12
        power = spec ** 2
        total = np.sum(power, axis=1) + 1e-12
        centroid[start:start + len(chunk)] = (
            np.sum(power * freqs, axis=1) / total)
        geo = np.exp(np.mean(np.log(power), axis=1))
        arith = np.mean(power, axis=1) + 1e-12
        flatness[start:start + len(chunk)] = geo / arith
        hf_ratio[start:start + len(chunk)] = (
            np.sum(power[:, hf_mask], axis=1) / total)
        low_share[start:start + len(chunk)] = (
            np.sum(power[:, low_mask], axis=1) / total)
        hf48_share[start:start + len(chunk)] = (
            np.sum(power[:, hf48_mask], axis=1) / total)
        cumsum = np.cumsum(power, axis=1)
        rolloff[start:start + len(chunk)] = freqs[np.argmax(
            cumsum >= 0.85 * total[:, None], axis=1)]
    # Pitch: FFT autocorrelation per window, chunked the same way.
    # The lag range 32-320 samples is 50-500 Hz. The confidence is
    # the autocorrelation peak over the zero-lag energy: a clear
    # voice is near 1, noise is near 0 (noise decorrelates fast).
    f0 = np.zeros(n_win)
    f0_conf = np.zeros(n_win)
    n_fft = 4096
    lo_lag, hi_lag = int(SR / 500.0), int(SR / 50.0)
    for start in range(0, n_win, FFT_CHUNK):
        chunk = frames[start:start + FFT_CHUNK]
        spec = np.fft.rfft(chunk, n=n_fft, axis=1)
        ac = np.fft.irfft(spec * np.conj(spec), n=n_fft, axis=1)[:, :hi_lag + 1]
        energy = ac[:, 0] + 1e-12
        peak = np.max(ac[:, lo_lag:hi_lag + 1], axis=1)
        lag = np.argmax(ac[:, lo_lag:hi_lag + 1], axis=1) + lo_lag
        f0[start:start + len(chunk)] = SR / np.maximum(lag, 1)
        f0_conf[start:start + len(chunk)] = np.clip(peak / energy, 0.0, 1.0)
    return {"rms": rms, "zcr": zcr, "centroid": centroid,
            "flatness": flatness, "hf_ratio": hf_ratio, "rms50": rms50,
            "f0": f0, "f0_conf": f0_conf, "low_share": low_share,
            "hf48_share": hf48_share, "rolloff": rolloff}


def _rolling_baseline(values: np.ndarray, half_win: int,
                      percentile: float = BASELINE_PERCENTILE) -> np.ndarray:
    """Rolling low percentile with a centred window of
    2*half_win+1 values (edges shrink). The baseline is the file's
    USUAL level, so it uses a low percentile (30th) over a long
    window (30 s): a 3 s loud moment must not lift its own
    baseline, or it would never read as loud. Computed on a 1 s
    grid and interpolated — a per-window percentile loop over a
    60-minute video would take minutes."""
    n = len(values)
    if n == 0:
        return values
    step = max(1, int(1.0 / WIN_SEC))
    grid_idx = np.arange(0, n, step)
    grid = np.empty(len(grid_idx))
    for k, i in enumerate(grid_idx):
        lo = max(0, i - half_win)
        hi = min(n, i + half_win + 1)
        grid[k] = np.percentile(values[lo:hi], percentile)
    if len(grid_idx) == 1:
        return np.full(n, grid[0])
    return np.interp(np.arange(n), grid_idx, grid)


def _modulation_cv(rms: np.ndarray, win: int = 10) -> np.ndarray:
    """Envelope modulation: coefficient of variation (std/mean) of
    the RMS over a sliding 1 s window. Laughter syllables pulse
    several times a second, so its CV is high; steady noise
    (applause) and steady speech sit lower. Callers pass the 50 ms
    RMS series with win=20 so 0.15 s syllables resolve — 100 ms
    windows are too coarse to see them."""
    n = len(rms)
    if n == 0:
        return rms
    out = np.zeros(n)
    half = win // 2
    for i in range(n):
        lo = max(0, i - half)
        hi = min(n, i + half)
        seg = rms[lo:hi]
        mean = float(np.mean(seg))
        out[i] = float(np.std(seg) / mean) if mean > 1e-9 else 0.0
    return out


def _peak_rate(rms50: np.ndarray) -> np.ndarray:
    """Envelope pulse rate (peaks per second) on the 50 ms RMS
    series, on the 100 ms grid. A peak is a local maximum above
    35% of the loudest envelope value in the surrounding second
    AND prominent — at least 1.5x the quietest envelope nearby.
    Syllables and sobs are prominent (the envelope falls to near
    silence between them); noise wobble on a steady tone is not
    (it only ever rises ~10% above its neighbours), so a steady
    loud tone does not read as fast speech. Laughter syllables
    pulse ~4/s, sobs ~1-2/s, ordinary speech ~3-5/s — the rate
    alone never decides anything, it separates laughter from
    crying and fast speech from slow speech when the other gates
    agree."""
    n50 = len(rms50)
    n_win = n50 // 2
    if n50 < 4:
        return np.zeros(n_win)
    # Rolling 1 s max of the envelope (20 values = 1 s).
    roll_max = np.zeros(n50)
    for i in range(n50):
        lo = max(0, i - 10)
        hi = min(n50, i + 11)
        roll_max[i] = np.max(rms50[lo:hi])
    is_peak = np.zeros(n50, dtype=bool)
    for i in range(1, n50 - 1):
        if not (rms50[i] > rms50[i - 1] and rms50[i] >= rms50[i + 1]):
            continue
        if rms50[i] <= 0.35 * roll_max[i]:
            continue
        lo = max(0, i - 3)
        hi = min(n50, i + 4)
        neigh = np.concatenate((rms50[lo:i], rms50[i + 1:hi]))
        if len(neigh) == 0 or rms50[i] < 1.5 * float(np.min(neigh)):
            continue
        is_peak[i] = True
    peaks = is_peak.astype(np.float64)
    csum = np.concatenate(([0.0], np.cumsum(peaks)))
    out = np.zeros(n_win)
    for i in range(n_win):
        lo = max(0, 2 * i - 10)
        hi = min(n50, 2 * i + 11)
        out[i] = csum[hi] - csum[lo]
    return out


def _pause_fraction(rms: np.ndarray, baseline: np.ndarray) -> np.ndarray:
    """Fraction of windows in a rolling 2 s window that are quiet
    (RMS under 20% of the local baseline) — hesitant, slow and sad
    speech leaves gaps; excited and angry speech does not."""
    quiet = (rms < 0.20 * np.maximum(baseline, 1e-9)).astype(np.float64)
    csum = np.concatenate(([0.0], np.cumsum(quiet)))
    n = len(rms)
    half = 10
    out = np.zeros(n)
    for i in range(n):
        lo = max(0, i - half)
        hi = min(n, i + half + 1)
        out[i] = (csum[hi] - csum[lo]) / (hi - lo)
    return out


def _onset_rise(rms: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """How fast the loudness jumps: this window's RMS over the
    median RMS of the previous 2 s, plus that previous median
    itself. A gasp of surprise jumps from quiet to loud in a
    fraction of a second; ordinary speech onsets rise gently.
    The 2 s lookback matters: a loud section that has been going
    for a while no longer reads as a jump (its own level is in
    the median by then), so only the onset itself votes surprise
    — and a chopped loud voice does not keep re-triggering it on
    every chop. The previous median is returned too, so surprise
    can require the jump to come FROM quiet or normal speech —
    a loud section starting after another loud section is a
    change of passage, not a gasp."""
    n = len(rms)
    out = np.ones(n)
    prev = np.zeros(n)
    for i in range(1, n):
        lo = max(0, i - 20)
        med = np.median(rms[lo:i]) if i > lo else rms[i]
        prev[i] = float(med)
        out[i] = float(rms[i] / med) if med > 1e-9 else 1.0
    return out, prev


def _pitch_stats(f0: np.ndarray, f0_conf: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Rolling 1 s pitch spread (std of f0 over voiced windows)
    and pitch jitter (mean absolute f0 step). A bored voice is
    flat (tiny spread); a frightened voice wobbles (high jitter);
    a calm voice is even (low spread AND low jitter). Unvoiced
    windows (confidence < 0.3) are left out of both."""
    n = len(f0)
    spread = np.zeros(n)
    jitter = np.zeros(n)
    voiced = f0_conf >= 0.3
    for i in range(n):
        lo = max(0, i - 5)
        hi = min(n, i + 6)
        vals = f0[lo:hi][voiced[lo:hi]]
        if len(vals) >= 3:
            spread[i] = float(np.std(vals))
            jitter[i] = float(np.mean(np.abs(np.diff(vals))))
    return spread, jitter


# --- Transcript word cues ----------------------------------------------------
# Words in the transcript for the same segment that settle an
# emotion the sound alone cannot tell apart (sad vs calm, anger
# vs shouting, joy vs excitement). Words NEVER mark a moment on
# their own — the sound must agree too. English lists are the
# full set; Hindi and Telugu lists carry only the clearest,
# most distinctive words for the feelings where words matter
# most. Matching is whole-word, case-insensitive for Latin
# script, exact for Devanagari / Telugu script.
_CUE_WORDS: dict[str, set[str]] = {
    "joy": {"happy", "happiness", "joyful", "joy", "glad", "delighted",
            "delight", "wonderful", "amazing", "awesome", "fantastic",
            "cheerful", "smile", "smiling", "fun", "lovely", "celebrate",
            "celebration", "great", "brilliant", "beautiful",
            "खुशी", "खुश", "आनंद", "సంతోషం", "ఆనందం", "సంతోషంగా"},
    "excitement": {"excited", "excitement", "thrilled", "thrilling",
                   "amazing", "incredible", "awesome", "fantastic", "wow",
                   "unbelievable"},
    "sadness": {"sad", "sadness", "sorrow", "sorrowful", "grief", "grieve",
                "grieving", "cry", "crying", "tears", "tearful", "lost",
                "loss", "alone", "lonely", "heartbroken", "broken", "pain",
                "hurt", "hurting", "goodbye", "died", "death", "depressed",
                "depression", "unhappy", "दुख", "दुखी", "रोना", "आँसू",
                "బాధ", "దుఃఖం", "ఏడుపు", "కన్నీళ్లు"},
    "crying": {"cry", "crying", "sob", "sobbing", "sobs", "tears",
               "tearful", "weep", "weeping", "wept", "रोना", "आँसू",
               "ఏడుపు", "కన్నీళ్లు"},
    "anger": {"angry", "anger", "furious", "fury", "rage", "raging", "mad",
              "hate", "hated", "hating", "stupid", "idiot", "damn", "hell",
              "unfair", "betrayed", "betrayal", "annoyed", "irritated",
              "गुस्सा", "गुस्से", "नाराज़", "కోపం", "కోపంగా"},
    "shouting": {"shout", "shouting", "shouted", "scream", "screaming",
                 "screamed", "yell", "yelling", "yelled"},
    "fear": {"scared", "afraid", "fear", "feared", "fearful", "frightened",
             "terrified", "terror", "horror", "nightmare", "danger",
             "dangerous", "panic", "panicked", "anxious", "anxiety",
             "worried", "worry", "trembling", "shaking", "डर", "डरा",
             "घबराहट", "భయం", "భయంగా"},
    "surprise": {"wow", "unbelievable", "incredible", "really", "seriously",
                 "shocking", "shocked", "amazed", "astonished", "sudden",
                 "suddenly", "unexpected", "omg", "अरे", "वाह", "అరే",
                 "ఆశ్చర్యం"},
    "disgust": {"disgusting", "disgusted", "gross", "yuck", "ew", "sick",
                "sickening", "nasty", "rotten", "filthy", "awful"},
    "calm": {"calm", "calmly", "peaceful", "peace", "quiet", "quietly",
             "relax", "relaxed", "relaxing", "serene", "gentle", "gently",
             "slow", "slowly", "breathe", "breathing", "meditation",
             "tranquil", "still", "soft", "softly", "chill", "chilled",
             "unwind", "unwound", "ease", "शांत", "शांति",
             "ప్రశాంతం", "ప్రశాంతంగా"},  # also covers Relaxed (merged)
    "confusion": {"confused", "confusion", "confusing", "what", "huh",
                  "um", "uh", "wait", "understand", "unclear", "lost",
                  "puzzled", "puzzling", "strange", "weird", "dunno"},
    "tension": {"tense", "tension", "nervous", "nervously", "stress",
                "stressed", "stressful", "pressure", "worried", "anxious",
                "edge", "difficult", "hard", "intense"},
    "pride": {"proud", "pride", "achieved", "achievement", "achieve",
              "won", "win", "winner", "winning", "success", "successful",
              "accomplished", "accomplish", "honour", "honor", "honoured",
              "honored", "गर्व", "గర్వం"},
    "love": {"love", "loved", "loving", "lovely", "dear", "darling",
             "sweetheart", "adore", "adored", "heart", "beloved",
             "affection", "care", "caring", "प्यार", "प्रेम", "मोहब्बत",
             "ప్రేమ"},
    "boredom": {"bored", "boredom", "boring", "dull", "tedious", "sleepy",
                "tired", "yawn", "yawning", "nothing", "monotonous",
                "monotone", "बोर", "उबाऊ", "బోర్", "విసుగు"},
    "whispering": {"whisper", "whispered", "whispering", "whispers",
                   "shh", "secret", "secretly", "softly", "quiet"},
    "cheering": {"cheer", "cheering", "cheers", "crowd", "hooray", "woo"},
    "laughter": {"laugh", "laughing", "laughed", "laughs", "funny",
                 "hilarious", "hilariously", "joke", "jokes", "joking",
                 "hahaha", "haha", "hehe"},
    "applause": {"clap", "clapping", "applause", "bravo", "encore"},
    # --- Second scope update (2026-11-26) ---
    # Cue words are kept as distinct as possible from the older
    # emotions so a segment that says one feeling does not cue
    # three others. Where a word is genuinely shared (e.g.
    # "nervous" also cues fear and tension), the more specific
    # new emotion is checked first in pass 2 AND its audio gate
    # is different, so the old fixture still fires correctly.
    "hungry": {"hungry", "hunger", "starving", "starved", "famished",
               "भूख", "ఆకలి"},
    "pain": {"pain", "painful", "hurt", "hurting", "hurts", "ache",
             "aching", "ouch", "ow", "sore", "wound", "दर्द", "నొప్పి"},
    "fighting": {"fight", "fighting", "fought", "hit", "hitting",
                 "attack", "attacking", "punch", "punching", "brawl",
                 "war", "battle", "beat", "beating"},
    "tired": {"tired", "tiredness", "exhausted", "exhaustion",
              "weary", "fatigue", "drained", "worn", "थका", "అలసట"},
    "nervous": {"nervous", "nervously", "jittery", "shaky",
                "butterflies"},
    "embarrassed": {"embarrassed", "embarrassment", "embarrassing",
                    "awkward", "awkwardly", "oops", "cringe",
                    "mortified"},
    "lonely": {"lonely", "loneliness", "alone", "isolated",
               "isolation", "nobody", "solitude"},
    "hopeful": {"hope", "hopeful", "hopefully", "wish", "wishing",
               "pray", "praying", "wishful", "optimistic", "optimism"},
    "disappointed": {"disappointed", "disappointment",
                     "disappointing", "expected", "hoped"},
    "frustrated": {"frustrated", "frustration", "frustrating",
                   "stuck", "ugh", "argh"},
    "jealous": {"jealous", "jealousy", "envy", "envious"},
    "guilty": {"guilty", "guilt", "fault", "blame", "ashamed", "shame"},
    "determined": {"determined", "determination", "decided",
                   "resolve", "resolved"},
    "grateful": {"grateful", "gratitude", "thankful", "thanks",
                 "thank", "blessed", "appreciate", "appreciated",
                 "धन्यवाद", "కృతజ్ఞత"},
    "anxious": {"anxious", "anxiety", "uneasy", "restless"},
    # --- Third scope update (2026-11-26) ---
    "amazed": {"amazed", "astonished", "astonishment", "awe",
               "awestruck", "incredible", "mind-blowing"},
    "curious": {"curious", "curiosity", "wonder", "wondering",
                "how", "why", "interesting"},
    "confident": {"confident", "confidence", "assured"},
    "playful": {"playful", "playfully", "silly", "goofy", "teasing",
                "tease"},
    "serious": {"serious", "seriously", "seriousness", "grave",
                "solemn", "sober", "formal"},
    "romantic": {"romantic", "romance", "darling", "sweetheart",
                 "beloved", "adore", "adored"},
    "inspired": {"inspired", "inspiration", "inspiring", "moved",
                 "touching", "uplifting", "motivated", "motivation"},
    "worried": {"worried", "worry", "worrying", "concerned",
                "concern"},
    "stressed": {"stressed", "stress", "stressful", "overwhelmed",
                 "pressure", "deadline", "burnout"},
    "panicked": {"panicked", "panic", "panicking", "emergency"},
    "brave": {"brave", "bravery", "courage", "courageous",
              "fearless", "bold"},
    "shy": {"shy", "shyness", "timid", "bashful"},
    "friendly": {"friendly", "friend", "friends", "buddy", "pal",
                 "welcome"},
    "gentle": {"gentle", "gently", "softly", "tender", "tenderly",
               "kind", "kindly", "sweet"},
    "energetic": {"energetic", "energy", "pumped", "hyped", "hyper",
                  "active", "lively", "vibrant"},
    "sleepy": {"sleepy", "sleepiness", "drowsy", "drowsiness",
               "yawning", "yawn"},
    "heartbroken": {"heartbroken", "heartbreak", "broken", "heart",
                    "shattered", "devastated"},
    "sorry": {"sorry", "apologize", "apologise", "apology", "forgive",
              "forgiveness", "mistake", "regret", "regretful"},
    "pleading": {"please", "pleading", "plead", "beg", "begging",
                 "begged"},
    "nostalgic": {"nostalgic", "nostalgia", "remember", "remembering",
                  "memories", "memory", "miss", "missing"},
    "helpless": {"helpless", "helplessness", "powerless", "trapped",
                 "hopeless"},
    "suspicious": {"suspicious", "suspicion", "doubt", "doubtful",
                   "skeptical", "fishy"},
    "annoyed": {"annoyed", "annoying", "irritated", "irritating",
                "irritation", "bothered", "bother", "pissed"},
    "delighted": {"delighted", "delight", "delightful", "thrilled",
                  "ecstatic", "overjoyed", "elated"},
    "content": {"content", "contentment", "satisfied",
                "satisfaction", "fulfilled"},
}

# Emotions whose sound alone cannot tell them apart from ordinary
# calm or sad speech — these are only ever marked when the
# transcript words agree AND the sound is consistent. Without
# words they never fire.
WORDS_REQUIRED = ("disgust", "calm", "love", "hungry", "pain",
                  "content", "romantic", "gentle")


def _segment_cues(segments: list[dict] | None) -> list[set[str]]:
    """Per-segment transcript cues: which emotions the segment's
    words point at. One set per segment (empty when the segment
    has no text or no cue words)."""
    out: list[set[str]] = []
    for seg in segments or []:
        text = ""
        if isinstance(seg, dict):
            text = str(seg.get("text") or "")
        words = set(_WORD_RE.findall(text.lower()))
        cued = {emo for emo, vocab in _CUE_WORDS.items() if words & vocab}
        out.append(cued)
    return out


def _confidence(strengths: list[float]) -> int:
    """Map per-gate strengths (each >= 1.0 when the gate passes) to
    a 0-100 confidence. The weakest gate sets the score — a moment
    that only just clears one gate is not a confident moment."""
    if not strengths:
        return 0
    weakest = min(strengths)
    # 1.0 -> 55, 1.5 -> 75, 2.0+ -> 95 (capped).
    return max(0, min(100, int(round(55 + 40 * min(1.0, weakest - 1.0)))))


def detect_emotion_moments(wav_path: str, segments: list[dict] | None = None,
                            duration_sec: float | None = None) -> dict:
    """Detect all sixty labelled feeling moments in a WAV file.
    Returns {"moments": [...], "segment_emotions": {...},
    "status": "ok"|"skipped"|"failed", "error": str|None}.
    Each moment is {"start", "end", "emotion", "confidence",
    "reason"}. ``segment_emotions`` maps str(segment index) ->
    {"emotion", "score", "confidence", "reason"} for the segments
    a moment overlaps. ``segments`` also carry the transcript
    text the word cues are matched against. Never raises for
    audio problems — those are reported in the result. Only
    moments with confidence >= 60 are ever returned."""
    if not wav_path or not os.path.exists(wav_path):
        return {"moments": [], "segment_emotions": {}, "status": "failed",
                "error": "No audio file was given for emotion detection."}
    try:
        pcm = _decode_mono16k(wav_path)
    except ValueError as e:
        return {"moments": [], "segment_emotions": {}, "status": "failed",
                "error": str(e)}
    feats = _window_features(pcm)
    rms = feats["rms"]
    n_win = len(rms)
    if n_win < 5:
        return {"moments": [], "segment_emotions": {}, "status": "skipped",
                "error": "This audio is too short for emotion detection."}
    duration = float(duration_sec or (len(pcm) / SR))
    # Baselines: rolling low-percentile RMS (the file's usual
    # level — a loud moment must not lift its own baseline), and
    # the median ZCR / centroid / loudness over TONAL sounding
    # windows (low flatness, actually sounding) — applause windows
    # would pollute the reference, since noise is bright by nature.
    # There is deliberately NO loudness cap on the reference: a
    # cap of 1.5x baseline excludes ordinary speech whenever a
    # quiet passage drags the baseline down, and then the reference
    # is computed over the quiet passage itself — normal speech
    # reads as loud and bright against it. The median is already
    # robust to a loud minority. The reference uses a low (10th
    # percentile) sounding threshold: the 25th percentile cuts off
    # the quieter half of ordinary speech whenever a loud passage
    # is present, and the reference then becomes the loud passage.
    # The pitch reference is different: it should come from
    # ordinary (not loud) speech, so it is capped at 1.5x the
    # median speech loudness — a median, not the low-percentile
    # baseline, so a quiet passage cannot drag the cap down.
    half_base = max(1, int(BASELINE_SEC / WIN_SEC / 2))
    baseline = _rolling_baseline(rms, half_base)
    sounding = rms > np.percentile(rms, 25)
    if not np.any(sounding):
        return {"moments": [], "segment_emotions": {}, "status": "ok",
                "error": None}
    sounding_ref = rms > np.percentile(rms, 10)
    speech_like = sounding_ref & (feats["flatness"] < 0.10)
    if not np.any(speech_like):
        speech_like = sounding_ref
    ref = speech_like
    # The brightness references (zero-crossing rate, centroid) use
    # a LOW percentile, not the median: the speaker's normal voice
    # is the dullest tonal sound in the file, and laughter,
    # excitement and applause are all brighter. The median is
    # dragged up by a bright passage until the bright passage
    # itself reads as ordinary. The loudness reference stays a
    # median — the usual voice is the middle loudness.
    med_zcr = float(np.percentile(feats["zcr"][ref], 25))
    med_centroid = float(np.percentile(feats["centroid"][ref], 25))
    med_speech_rms = float(np.median(rms[ref])) if np.any(ref) else 0.0
    # When almost no window looks like speech (fewer than 1 in 20
    # sounding windows are tonal), there is no speech reference at
    # all — the file is mostly crowd noise, and the relative gates
    # would compare applause against applause.
    n_sounding = int(np.sum(sounding))
    n_speech_like = int(np.sum(sounding & (feats["flatness"] < 0.10)))
    mostly_noise = n_sounding > 0 and (n_speech_like / n_sounding) < 0.05
    # Envelope modulation on the 50 ms series (20 values = 1 s),
    # downsampled to the 100 ms grid.
    mod_cv50 = _modulation_cv(feats["rms50"], win=20)
    mod_cv = mod_cv50[::2][:n_win] if len(mod_cv50) >= 2 * n_win else np.zeros(n_win)
    # Rolling features for the full-emotion set: pulse rate
    # (syllables / sobs per second), pause fraction, onset rise
    # and pitch spread / jitter.
    peak_rate = _peak_rate(feats["rms50"])
    pause_frac = _pause_fraction(rms, baseline)
    onset_rise, onset_prev = _onset_rise(rms)
    pitch_spread, pitch_jitter = _pitch_stats(feats["f0"], feats["f0_conf"])
    # Pitch reference: the median pitch over voiced speech-like
    # windows — each speaker is judged against their own voice.
    # Only ordinary (not loud) speech counts here: a loud excited
    # passage would drag the speaker's usual pitch up with it.
    # The cap is 1.5x the median speech loudness (a median, so a
    # quiet passage cannot drag it down the way the rolling
    # baseline can).
    f0_ref = ref & (rms <= 1.5 * med_speech_rms)
    voiced_ref = f0_ref & (feats["f0_conf"] >= 0.3) & (feats["f0"] > 0)
    med_f0 = float(np.median(feats["f0"][voiced_ref])) if np.any(voiced_ref) else 0.0
    # Loudness reference for the quiet family: the median RMS over
    # speech-like windows. The rolling baseline is a low percentile
    # over 30 s, so a long quiet section drags it down to the
    # quiet level itself — a quiet voice would then read as loud
    # against its own baseline, and plain speech would read as a
    # shout. "Quiet" and "loud" for a voice are judged against the
    # speaker's usual voice, not against the quietest stretch.
    # (med_speech_rms is computed up with the other references,
    # because the pitch reference needs it.)
    # Transcript cues per segment, and which segment each window
    # sits in (windows between segments get no cues — words never
    # mark a moment on their own, and a window with no words to go
    # on is judged on sound alone).
    seg_cues = _segment_cues(segments)
    win_seg = [-1] * n_win
    for idx, seg in enumerate(segments or []):
        if not isinstance(seg, dict):
            continue
        try:
            s, e = float(seg.get("start") or 0), float(seg.get("end") or 0)
        except (TypeError, ValueError):
            continue
        for i in range(max(0, int(s / WIN_SEC)),
                       min(n_win, int(e / WIN_SEC) + 1)):
            win_seg[i] = idx
    moments: list[dict] = []
    # Per-window votes: (emotion, confidence) or None. Three
    # passes, in priority order. First pass: audience reactions —
    # their signatures are the most specific, so a crowd clapping
    # during happy words is applause, not joy. Second pass: words
    # + sound — when the transcript words name a feeling and the
    # sound is consistent, that feeling wins over the generic loud
    # emotions (a proud voice is pride, not just excitement; a sad
    # voice is sadness, not boredom). Third pass: sound alone —
    # the loud speaker feelings and the extreme sound-only versions
    # of the quiet family. A window voted in an earlier pass is
    # never re-voted.
    # Per-window values, hoisted out of the loops (numpy arrays):
    # rms_mult (vs the rolling baseline), speech_mult (vs the
    # speaker's usual voice), zcr/centroid multiples (vs the
    # speech reference), f0_mult (vs the speaker's usual pitch;
    # 1.0 when the pitch is not clear — an unvoiced window is
    # neutral, not a low or high pitch).
    rms_mult = rms / np.maximum(baseline, 1e-9)
    speech_mult = rms / med_speech_rms if med_speech_rms > 1e-9 else rms_mult
    zcr_mult = feats["zcr"] / med_zcr if med_zcr > 1e-9 else np.ones(n_win)
    cent_mult = feats["centroid"] / med_centroid if med_centroid > 1e-9 else np.ones(n_win)
    f0_mult = np.where((med_f0 > 0) & (feats["f0_conf"] >= 0.3),
                       feats["f0"] / max(med_f0, 1e-9), 1.0)
    # A feeling lives in the voice, not in the silence: the quiet
    # emotions need an audible window (absolute floor), so a pause
    # between sentences never reads as sad or calm.
    sounding_here = rms >= 0.01
    win_cued = [seg_cues[win_seg[i]] if win_seg[i] >= 0 else set()
                for i in range(n_win)]
    # A surprise is brief by nature: the loudness must NOT stay up
    # for the second after the onset. loud_after[i] is True when
    # the 0.5-1.5 s after window i is still loud — the start of a
    # sustained loud passage, not a gasp.
    loud_after = np.zeros(n_win, dtype=bool)
    for i in range(n_win):
        lo = min(n_win, i + 5)
        hi = min(n_win, i + 15)
        if hi > lo:
            loud_after[i] = float(np.median(rms_mult[lo:hi])) >= 2.0
    moments: list[dict] = []
    votes: list[tuple[str, int] | None] = [None] * n_win

    def _w(i: int) -> dict:
        """Per-window values for window i (plain floats)."""
        return {
            "rms_mult": float(rms_mult[i]),
            "speech_mult": float(speech_mult[i]),
            "flat": float(feats["flatness"][i]),
            "hf": float(feats["hf_ratio"][i]),
            "hf48": float(feats["hf48_share"][i]),
            "low_share": float(feats["low_share"][i]),
            "zcr_mult": float(zcr_mult[i]),
            "cent_mult": float(cent_mult[i]),
            "f0": float(feats["f0"][i]),
            "f0_conf": float(feats["f0_conf"][i]),
            "f0_mult": float(f0_mult[i]),
            "mod": float(mod_cv[i]),
            "rate": float(peak_rate[i]),
            "pause": float(pause_frac[i]),
            "rise": float(onset_rise[i]),
            "prev_med": float(onset_prev[i]),
            "spread": float(pitch_spread[i]),
            "jitter": float(pitch_jitter[i]),
            "sounding": bool(sounding_here[i]),
            "loud_after": bool(loud_after[i]),
            "cued": win_cued[i],
        }

    # --- First pass: audience reactions ----------------------------------
    for i in range(n_win):
        w = _w(i)
        # Applause first: the most specific signature (broadband
        # noise + strong highs + a very high zero-crossing rate +
        # a STEADY envelope — applause is continuous noise, not
        # pulsing syllables; that steadiness is what separates it
        # from breathy laughter, which is just as noisy). In a
        # mostly-noise file the ZCR gate is dropped (there is no
        # speech to compare against — the file is crowd noise)
        # and the RMS gate is dropped too.
        applause_mult = 0.9 if mostly_noise else APPLAUSE_RMS_MULT
        zcr_ok = mostly_noise or w["zcr_mult"] >= APPLAUSE_ZCR_MULT
        if (w["flat"] >= APPLAUSE_FLATNESS and w["hf"] >= APPLAUSE_HF_RATIO
                and zcr_ok and w["mod"] < APPLAUSE_MAX_MOD_CV
                and w["f0_conf"] < APPLAUSE_MAX_F0_CONF
                and w["rms_mult"] >= applause_mult):
            # In a mostly-noise file there is no speech reference,
            # so the zero-crossing and loudness ratios are
            # meaningless — the applause is identified by its
            # spectral shape (flatness + highs) alone. A placeholder
            # 1.0 for the dropped zcr term would cap the confidence
            # at 55 (the weakest gate sets the score) and the
            # minimum-confidence filter would drop a real applause
            # moment, so the dropped terms are left out entirely.
            if mostly_noise:
                strengths = [w["flat"] / APPLAUSE_FLATNESS,
                             w["hf"] / APPLAUSE_HF_RATIO]
            else:
                strengths = [w["flat"] / APPLAUSE_FLATNESS,
                             w["hf"] / APPLAUSE_HF_RATIO,
                             w["zcr_mult"] / APPLAUSE_ZCR_MULT,
                             w["rms_mult"] / applause_mult]
            votes[i] = ("applause", _confidence(strengths))
            continue
        # Cheering: a loud VOICED crowd roar — steady like
        # applause, but tonal (low flatness, lower zero-crossings)
        # with no clear single pitch (a crowd has many voices).
        # A single loud excited voice has a clear pitch, so it
        # fails the pitch-confidence gate and stays excitement.
        if (w["rms_mult"] >= CHEERING_RMS_MULT
                and w["flat"] < CHEERING_MAX_FLATNESS
                and w["zcr_mult"] < CHEERING_MAX_ZCR_MULT
                and w["f0_conf"] < CHEERING_MAX_F0_CONF
                and w["mod"] < CHEERING_MAX_MOD_CV):
            votes[i] = ("cheering", _confidence([
                w["rms_mult"] / CHEERING_RMS_MULT,
                CHEERING_MAX_FLATNESS / max(w["flat"], 0.01),
                CHEERING_MAX_ZCR_MULT / max(w["zcr_mult"], 0.1),
                CHEERING_MAX_F0_CONF / max(w["f0_conf"], 0.05),
                CHEERING_MAX_MOD_CV / max(w["mod"], 0.05)]))
            continue
        # Laughter: pulsing envelope AND breathy brightness. The
        # envelope alone is not enough — ordinary speech pulses
        # at the same syllable rate — so the sound must also be
        # noisy-bright (aspiration in every "ha"): flatness and
        # high-frequency energy above vowel levels, plus one of
        # the two brightness gates. Either brightness gate is
        # enough — clean voiced laughter is bright in pitch,
        # breathy laughter is bright in zero-crossings. The pulse
        # rate must be laugh-fast (>= 3/s) — slow sobs pulse at
        # ~1-2/s and belong to crying, not laughter.
        if (w["mod"] >= LAUGHTER_MOD_CV
                and w["rate"] >= LAUGHTER_MIN_PEAK_RATE
                and w["flat"] >= LAUGHTER_FLATNESS
                and w["hf"] >= LAUGHTER_HF_RATIO
                and w["rms_mult"] >= LAUGHTER_RMS_MULT
                and (w["zcr_mult"] >= LAUGHTER_ZCR_MULT
                     or w["cent_mult"] >= LAUGHTER_CENTROID_MULT)):
            votes[i] = ("laughter", _confidence([
                w["mod"] / LAUGHTER_MOD_CV,
                w["rate"] / LAUGHTER_MIN_PEAK_RATE,
                w["flat"] / LAUGHTER_FLATNESS,
                w["hf"] / LAUGHTER_HF_RATIO,
                max(w["zcr_mult"] / LAUGHTER_ZCR_MULT,
                    w["cent_mult"] / LAUGHTER_CENTROID_MULT),
                w["rms_mult"] / LAUGHTER_RMS_MULT]))
            continue
        # Crying: sobs pulse SLOWER than laughter (~1-2/s, not
        # ~4/s), breathy, low-pitched, with pauses between sobs.
        # The slow pulse rate is what keeps a laugh from reading
        # as crying. The pitch gate is loose (1.3x) — a sob can
        # sit a little above the speaker's usual pitch.
        if (CRYING_MIN_PEAK_RATE <= w["rate"] <= CRYING_MAX_PEAK_RATE
                and w["flat"] >= CRYING_FLATNESS
                and w["f0_mult"] <= CRYING_MAX_F0_MULT
                and w["pause"] >= CRYING_MIN_PAUSE
                and w["rms_mult"] >= 0.8 and w["sounding"]):
            votes[i] = ("crying", _confidence([
                min(w["rate"] / CRYING_MIN_PEAK_RATE,
                    CRYING_MAX_PEAK_RATE / max(w["rate"], 0.1)),
                w["flat"] / CRYING_FLATNESS,
                CRYING_MAX_F0_MULT / max(w["f0_mult"], 0.2),
                w["pause"] / CRYING_MIN_PAUSE,
                w["rms_mult"] / 0.8]))
            continue
        # Whispering: very quiet AND breathy (high flatness,
        # strong highs) AND no clear pitch. Quiet is judged
        # against the speaker's usual voice (speech_mult), not
        # the rolling baseline — a long quiet stretch drags the
        # baseline down to itself. The absolute floor keeps a
        # pause between words from reading as a whisper.
        if (w["speech_mult"] <= 0.35
                and float(rms[i]) >= WHISPER_MIN_RMS
                and w["flat"] >= WHISPER_FLATNESS
                and w["hf"] >= WHISPER_HF_RATIO
                and w["f0_conf"] < WHISPER_MAX_F0_CONF):
            votes[i] = ("whispering", _confidence([
                0.35 / max(w["speech_mult"], 0.05),
                w["flat"] / WHISPER_FLATNESS,
                w["hf"] / WHISPER_HF_RATIO,
                WHISPER_MAX_F0_CONF / max(w["f0_conf"], 0.05)]))
            continue
        # Shouting: excitement turned up past 4x baseline with
        # harsh highs. Louder than the excitement gate on
        # purpose, so a loud cheer is excitement and a louder,
        # harsher yell is shouting. It must also be louder than
        # the speaker's usual voice, so plain speech never reads
        # as a shout when the baseline is depressed.
        if (w["rms_mult"] >= SHOUT_RMS_MULT
                and w["speech_mult"] >= 2.0
                and w["hf48"] >= SHOUT_HF48_SHARE
                and w["cent_mult"] >= SHOUT_CENTROID_MULT
                and w["mod"] < SHOUT_MAX_MOD_CV):
            votes[i] = ("shouting", _confidence([
                w["rms_mult"] / SHOUT_RMS_MULT,
                w["hf48"] / SHOUT_HF48_SHARE,
                w["cent_mult"] / SHOUT_CENTROID_MULT]))
            continue
        # Surprise: a fast loudness jump with a pitch jump,
        # brief. The jump must come FROM quiet or normal speech
        # and the loudness must NOT stay up afterwards — a loud
        # section starting after another loud section is a change
        # of passage, not a gasp, and a burst that stays loud is
        # excitement, not surprise.
        if (w["rise"] >= SURPRISE_RISE_MULT
                and w["prev_med"] <= 0.9 * med_speech_rms
                and not w["loud_after"]
                and w["f0_mult"] >= SURPRISE_F0_MULT
                and w["rms_mult"] >= SURPRISE_RMS_MULT):
            votes[i] = ("surprise", _confidence([
                w["rise"] / SURPRISE_RISE_MULT,
                w["f0_mult"] / SURPRISE_F0_MULT,
                w["rms_mult"] / SURPRISE_RMS_MULT]))
            continue

    # --- Second pass: words + sound --------------------------------------
    # The quiet family below is a shared shape — quiet, slow,
    # pause-heavy — and the words are what tell the members apart.
    # Disgust, calm and love are words-required: without matching
    # words they never fire at all (the sound alone cannot tell
    # them apart from a low sad voice or from neutral speech).
    # Shared audio shapes for the new cued emotions (second +
    # third scope updates). The words pick the specific feeling
    # inside a family; the sound only has to match the family's
    # shape. Each helper takes the window dict ``wd``.
    def _harsh_shape(wd):
        return (wd["rms_mult"] >= ANGER_RMS_MULT
                and wd["speech_mult"] >= 1.3
                and wd["hf48"] >= ANGER_HF48_SHARE
                and wd["rate"] >= ANGER_MIN_PEAK_RATE)

    def _anxious_shape(wd):
        return (wd["f0_mult"] >= FEAR_F0_MULT
                and wd["jitter"] >= FEAR_MIN_JITTER
                and wd["rate"] >= FEAR_MIN_PEAK_RATE
                and wd["flat"] >= FEAR_FLATNESS)

    def _bright_shape(wd):
        return (wd["f0_mult"] >= JOY_F0_MULT
                and wd["rate"] >= JOY_MIN_PEAK_RATE
                and wd["cent_mult"] >= JOY_CENTROID_MULT
                and JOY_MIN_RMS_MULT <= wd["rms_mult"] <= JOY_MAX_RMS_MULT)

    def _quiet_shape(wd):
        return (wd["sounding"] and wd["speech_mult"] <= 0.85
                and wd["rate"] <= 2.5)

    def _sure_shape(wd):
        return (wd["sounding"] and wd["speech_mult"] >= 1.5
                and wd["rate"] <= PRIDE_MAX_PEAK_RATE
                and wd["mod"] < PRIDE_MAX_MOD_CV)

    # them apart from a low sad voice or from neutral speech).
    for i in range(n_win):
        if votes[i] is not None:
            continue
        w = _w(i)
        cued = w["cued"]
        if not cued:
            continue
        # Fighting: the harsh shape + fighting words. More
        # specific than anger, so it is checked first.
        if "fighting" in cued and _harsh_shape(w):
            votes[i] = ("fighting", min(95, _confidence([
                w["rms_mult"] / ANGER_RMS_MULT,
                w["hf48"] / ANGER_HF48_SHARE,
                w["rate"] / ANGER_MIN_PEAK_RATE]) + 10))
            continue
        # Frustrated: the harsh shape + frustrated words.
        if "frustrated" in cued and _harsh_shape(w):
            votes[i] = ("frustrated", min(95, _confidence([
                w["rms_mult"] / ANGER_RMS_MULT,
                w["hf48"] / ANGER_HF48_SHARE,
                w["rate"] / ANGER_MIN_PEAK_RATE]) + 10))
            continue
        # Annoyed: anger turned down — a milder loudness and a
        # lower harshness bar than full anger.
        if ("annoyed" in cued and w["rms_mult"] >= ANNOYED_RMS_MULT
                and w["speech_mult"] >= 1.1
                and w["hf48"] >= ANNOYED_HF48_SHARE
                and w["rate"] >= ANNOYED_MIN_PEAK_RATE):
            votes[i] = ("annoyed", min(95, _confidence([
                w["rms_mult"] / ANNOYED_RMS_MULT,
                w["hf48"] / ANNOYED_HF48_SHARE,
                w["rate"] / ANNOYED_MIN_PEAK_RATE]) + 10))
            continue
        # Jealous: the harsh shape + jealous words.
        if "jealous" in cued and _harsh_shape(w):
            votes[i] = ("jealous", min(95, _confidence([
                w["rms_mult"] / ANGER_RMS_MULT,
                w["hf48"] / ANGER_HF48_SHARE,
                w["rate"] / ANGER_MIN_PEAK_RATE]) + 10))
            continue
        # Anger: loud, harsh highs, fast, sharp onsets. With angry
        # words in the same segment the bar is lower — the words
        # settle it against shouting.
        if ("anger" in cued and w["rms_mult"] >= ANGER_RMS_MULT
                and w["speech_mult"] >= 1.3
                and w["hf48"] >= ANGER_HF48_SHARE
                and w["rate"] >= ANGER_MIN_PEAK_RATE):
            votes[i] = ("anger", min(95, _confidence([
                w["rms_mult"] / ANGER_RMS_MULT,
                w["hf48"] / ANGER_HF48_SHARE,
                w["rate"] / ANGER_MIN_PEAK_RATE]) + 10))
            continue
        # Panicked: fear turned up — a higher pitch and a much
        # faster rate than ordinary fear, plus real loudness.
        if ("panicked" in cued
                and w["f0_mult"] >= PANICKED_F0_MULT
                and w["jitter"] >= FEAR_MIN_JITTER
                and w["rate"] >= PANICKED_MIN_PEAK_RATE
                and w["rms_mult"] >= 1.5):
            votes[i] = ("panicked", min(95, _confidence([
                w["f0_mult"] / PANICKED_F0_MULT,
                w["jitter"] / FEAR_MIN_JITTER,
                w["rate"] / PANICKED_MIN_PEAK_RATE,
                w["rms_mult"] / 1.5]) + 10))
            continue
        # Anxious: the fear shape + anxious words.
        if "anxious" in cued and _anxious_shape(w):
            votes[i] = ("anxious", min(95, _confidence([
                w["f0_mult"] / FEAR_F0_MULT,
                w["jitter"] / FEAR_MIN_JITTER,
                w["rate"] / FEAR_MIN_PEAK_RATE,
                w["flat"] / FEAR_FLATNESS]) + 10))
            continue
        # Worried: the fear shape + worried words.
        if "worried" in cued and _anxious_shape(w):
            votes[i] = ("worried", min(95, _confidence([
                w["f0_mult"] / FEAR_F0_MULT,
                w["jitter"] / FEAR_MIN_JITTER,
                w["rate"] / FEAR_MIN_PEAK_RATE,
                w["flat"] / FEAR_FLATNESS]) + 10))
            continue
        # Nervous: the fear shape + nervous words. Checked
        # before tension (which shares the word "nervous"):
        # the high wobbling pitch is what keeps a tight low
        # tense voice from reading as nervous.
        if "nervous" in cued and _anxious_shape(w):
            votes[i] = ("nervous", min(95, _confidence([
                w["f0_mult"] / FEAR_F0_MULT,
                w["jitter"] / FEAR_MIN_JITTER,
                w["rate"] / FEAR_MIN_PEAK_RATE,
                w["flat"] / FEAR_FLATNESS]) + 10))
            continue
        # Stressed: the fear shape, a touch faster, + stressed
        # words. Checked before tension (which shares "pressure").
        if ("stressed" in cued
                and w["f0_mult"] >= FEAR_F0_MULT
                and w["jitter"] >= FEAR_MIN_JITTER
                and w["rate"] >= 4.0
                and w["flat"] >= FEAR_FLATNESS):
            votes[i] = ("stressed", min(95, _confidence([
                w["f0_mult"] / FEAR_F0_MULT,
                w["jitter"] / FEAR_MIN_JITTER,
                w["rate"] / 4.0,
                w["flat"] / FEAR_FLATNESS]) + 10))
            continue
        # Fear: a high pitch that WOBBLES, fast, breathy. The
        # wobble is what keeps a high excited voice from reading
        # as fear; the words settle the rest.
        if ("fear" in cued and w["f0_mult"] >= FEAR_F0_MULT
                and w["jitter"] >= FEAR_MIN_JITTER
                and w["rate"] >= FEAR_MIN_PEAK_RATE
                and w["flat"] >= FEAR_FLATNESS):
            votes[i] = ("fear", min(95, _confidence([
                w["f0_mult"] / FEAR_F0_MULT,
                w["jitter"] / FEAR_MIN_JITTER,
                w["rate"] / FEAR_MIN_PEAK_RATE,
                w["flat"] / FEAR_FLATNESS]) + 10))
            continue
        # Delighted: joy turned up — a stronger pitch lift +
        # delight words. More specific than joy, checked first.
        if ("delighted" in cued
                and w["f0_mult"] >= 1.4
                and w["rate"] >= JOY_MIN_PEAK_RATE
                and w["cent_mult"] >= JOY_CENTROID_MULT
                and JOY_MIN_RMS_MULT <= w["rms_mult"] <= JOY_MAX_RMS_MULT):
            votes[i] = ("delighted", min(95, _confidence([
                w["f0_mult"] / 1.4,
                w["rate"] / JOY_MIN_PEAK_RATE,
                w["cent_mult"] / JOY_CENTROID_MULT,
                w["rms_mult"] / JOY_MIN_RMS_MULT]) + 10))
            continue
        # Amazed: the joy shape + amazement words. A steady
        # bright tone, not a sudden jump, so surprise (pass 1)
        # does not claim it first.
        if ("amazed" in cued
                and w["f0_mult"] >= 1.4
                and w["rate"] >= JOY_MIN_PEAK_RATE
                and w["cent_mult"] >= JOY_CENTROID_MULT
                and JOY_MIN_RMS_MULT <= w["rms_mult"] <= JOY_MAX_RMS_MULT):
            votes[i] = ("amazed", min(95, _confidence([
                w["f0_mult"] / 1.4,
                w["rate"] / JOY_MIN_PEAK_RATE,
                w["cent_mult"] / JOY_CENTROID_MULT,
                w["rms_mult"] / JOY_MIN_RMS_MULT]) + 10))
            continue
        # Inspired: the joy shape + inspired words.
        if "inspired" in cued and _bright_shape(w):
            votes[i] = ("inspired", min(95, _confidence([
                w["f0_mult"] / JOY_F0_MULT,
                w["rate"] / JOY_MIN_PEAK_RATE,
                w["cent_mult"] / JOY_CENTROID_MULT,
                w["rms_mult"] / JOY_MIN_RMS_MULT]) + 10))
            continue
        # Hopeful: the joy shape + hope words.
        if "hopeful" in cued and _bright_shape(w):
            votes[i] = ("hopeful", min(95, _confidence([
                w["f0_mult"] / JOY_F0_MULT,
                w["rate"] / JOY_MIN_PEAK_RATE,
                w["cent_mult"] / JOY_CENTROID_MULT,
                w["rms_mult"] / JOY_MIN_RMS_MULT]) + 10))
            continue
        # Grateful: the joy shape + gratitude words.
        if "grateful" in cued and _bright_shape(w):
            votes[i] = ("grateful", min(95, _confidence([
                w["f0_mult"] / JOY_F0_MULT,
                w["rate"] / JOY_MIN_PEAK_RATE,
                w["cent_mult"] / JOY_CENTROID_MULT,
                w["rms_mult"] / JOY_MIN_RMS_MULT]) + 10))
            continue
        # Playful: the joy shape, bouncier (a faster rate) +
        # playful words.
        if ("playful" in cued
                and w["f0_mult"] >= JOY_F0_MULT
                and w["rate"] >= 5.0
                and w["cent_mult"] >= JOY_CENTROID_MULT
                and JOY_MIN_RMS_MULT <= w["rms_mult"] <= JOY_MAX_RMS_MULT):
            votes[i] = ("playful", min(95, _confidence([
                w["f0_mult"] / JOY_F0_MULT,
                w["rate"] / 5.0,
                w["cent_mult"] / JOY_CENTROID_MULT,
                w["rms_mult"] / JOY_MIN_RMS_MULT]) + 10))
            continue
        # Friendly: the joy shape + friendly words.
        if "friendly" in cued and _bright_shape(w):
            votes[i] = ("friendly", min(95, _confidence([
                w["f0_mult"] / JOY_F0_MULT,
                w["rate"] / JOY_MIN_PEAK_RATE,
                w["cent_mult"] / JOY_CENTROID_MULT,
                w["rms_mult"] / JOY_MIN_RMS_MULT]) + 10))
            continue
        # Curious: the joy shape, a slightly higher pitch lift
        # (a question rises) + curious words.
        if ("curious" in cued
                and w["f0_mult"] >= 1.3
                and w["rate"] >= JOY_MIN_PEAK_RATE
                and w["cent_mult"] >= JOY_CENTROID_MULT
                and JOY_MIN_RMS_MULT <= w["rms_mult"] <= JOY_MAX_RMS_MULT):
            votes[i] = ("curious", min(95, _confidence([
                w["f0_mult"] / 1.3,
                w["rate"] / JOY_MIN_PEAK_RATE,
                w["cent_mult"] / JOY_CENTROID_MULT,
                w["rms_mult"] / JOY_MIN_RMS_MULT]) + 10))
            continue
        # Energetic: joy turned loud and fast — a higher rate
        # and a louder band than joy, below shouting.
        if ("energetic" in cued
                and w["f0_mult"] >= JOY_F0_MULT
                and w["rate"] >= ENERGETIC_MIN_PEAK_RATE
                and w["cent_mult"] >= JOY_CENTROID_MULT
                and ENERGETIC_MIN_RMS_MULT <= w["rms_mult"] <= JOY_MAX_RMS_MULT):
            votes[i] = ("energetic", min(95, _confidence([
                w["f0_mult"] / JOY_F0_MULT,
                w["rate"] / ENERGETIC_MIN_PEAK_RATE,
                w["cent_mult"] / JOY_CENTROID_MULT,
                w["rms_mult"] / ENERGETIC_MIN_RMS_MULT]) + 10))
            continue
        # Joy: bright, raised pitch, fast, moderately loud — in
        # the band BELOW excitement, so a loud cheer stays
        # excitement. With happy words the bar is lower; the
        # words settle it against excitement.
        if ("joy" in cued and w["f0_mult"] >= JOY_F0_MULT
                and w["rate"] >= JOY_MIN_PEAK_RATE
                and w["cent_mult"] >= JOY_CENTROID_MULT
                and JOY_MIN_RMS_MULT <= w["rms_mult"] <= JOY_MAX_RMS_MULT):
            votes[i] = ("joy", min(95, _confidence([
                w["f0_mult"] / JOY_F0_MULT,
                w["rate"] / JOY_MIN_PEAK_RATE,
                w["cent_mult"] / JOY_CENTROID_MULT,
                w["rms_mult"] / JOY_MIN_RMS_MULT]) + 10))
            continue
        # Heartbroken: the quiet shape, low pitch, + heartbreak
        # words. More specific than sadness, checked first.
        if ("heartbroken" in cued and _quiet_shape(w)
                and w["f0_mult"] <= SAD_MAX_F0_MULT):
            votes[i] = ("heartbroken", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                SAD_MAX_F0_MULT / max(w["f0_mult"], 0.2),
                2.5 / max(w["rate"], 0.5)]) + 10))
            continue
        # Lonely: the quiet shape, low pitch, + lonely words.
        if ("lonely" in cued and _quiet_shape(w)
                and w["f0_mult"] <= 0.90):
            votes[i] = ("lonely", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                0.90 / max(w["f0_mult"], 0.2),
                2.5 / max(w["rate"], 0.5)]) + 10))
            continue
        # Disappointed: the quiet shape, low pitch, + let-down words.
        if ("disappointed" in cued and _quiet_shape(w)
                and w["f0_mult"] <= 0.90):
            votes[i] = ("disappointed", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                0.90 / max(w["f0_mult"], 0.2),
                2.5 / max(w["rate"], 0.5)]) + 10))
            continue
        # Helpless: the quiet shape, low pitch, + helpless words.
        if ("helpless" in cued and _quiet_shape(w)
                and w["f0_mult"] <= 0.90):
            votes[i] = ("helpless", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                0.90 / max(w["f0_mult"], 0.2),
                2.5 / max(w["rate"], 0.5)]) + 10))
            continue
        # Sorry: the quiet shape + apology words. Checked before
        # pleading (which shares the word "please").
        if ("sorry" in cued and _quiet_shape(w)
                and w["f0_mult"] <= 0.95):
            votes[i] = ("sorry", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                0.95 / max(w["f0_mult"], 0.2),
                2.5 / max(w["rate"], 0.5)]) + 10))
            continue
        # Guilty: the quiet shape, low pitch, hesitant pauses, +
        # guilt words.
        if ("guilty" in cued and _quiet_shape(w)
                and w["f0_mult"] <= 0.90
                and w["pause"] >= 0.20):
            votes[i] = ("guilty", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                0.90 / max(w["f0_mult"], 0.2),
                w["pause"] / 0.20,
                2.5 / max(w["rate"], 0.5)]) + 10))
            continue
        # Suspicious: the quiet shape, low pitch, careful pauses,
        # + doubt words.
        if ("suspicious" in cued and _quiet_shape(w)
                and w["f0_mult"] <= 0.90
                and w["pause"] >= 0.25):
            votes[i] = ("suspicious", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                0.90 / max(w["f0_mult"], 0.2),
                w["pause"] / 0.25,
                2.5 / max(w["rate"], 0.5)]) + 10))
            continue
        # Shy: the quiet shape, hesitant pauses, + shy words.
        if ("shy" in cued and _quiet_shape(w)
                and w["pause"] >= 0.25):
            votes[i] = ("shy", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                w["pause"] / 0.25,
                2.5 / max(w["rate"], 0.5)]) + 10))
            continue
        # Gentle: soft + slow + even pitch + low modulation.
        # Words required — the sound alone cannot tell it from
        # calm, so without words it never fires.
        if ("gentle" in cued and w["sounding"]
                and w["speech_mult"] <= 0.85
                and w["spread"] <= GENTLE_MAX_SPREAD
                and w["mod"] < GENTLE_MAX_MOD_CV):
            votes[i] = ("gentle", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                GENTLE_MAX_SPREAD / max(w["spread"], 1.0),
                GENTLE_MAX_MOD_CV / max(w["mod"], 0.05)]) + 10))
            continue
        # Nostalgic: the quiet shape, warm low-heavy sound, +
        # memory words.
        if ("nostalgic" in cued and _quiet_shape(w)
                and w["f0_mult"] <= 0.95
                and w["low_share"] >= 0.35):
            votes[i] = ("nostalgic", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                0.95 / max(w["f0_mult"], 0.2),
                w["low_share"] / 0.35,
                2.5 / max(w["rate"], 0.5)]) + 10))
            continue
        # Pleading: a rising, urgent pitch (lifted, not low) +
        # begging words. Checked after sorry so an apology that
        # says "please" still reads as sorry.
        if ("pleading" in cued and w["sounding"]
                and w["speech_mult"] <= 1.5
                and w["f0_mult"] >= 1.15
                and w["rate"] >= 2.5):
            votes[i] = ("pleading", min(95, _confidence([
                0.95 / max(w["speech_mult"], 0.1),
                w["f0_mult"] / 1.15,
                w["rate"] / 2.5]) + 10))
            continue
        # Tired: the quiet shape, flat pitch, pauses, + tired
        # words. Checked before boredom (which shares "tired").
        if ("tired" in cued and _quiet_shape(w)
                and w["spread"] <= BORED_MAX_SPREAD
                and w["pause"] >= 0.20):
            votes[i] = ("tired", min(95, _confidence([
                BORED_MAX_SPREAD / max(w["spread"], 1.0),
                0.85 / max(w["speech_mult"], 0.1),
                w["pause"] / 0.20,
                2.5 / max(w["rate"], 0.5)]) + 10))
            continue
        # Sleepy: the quiet shape, flatter and slower than
        # tired, longer pauses, + sleepy words. Checked before
        # boredom (which shares "sleepy").
        if ("sleepy" in cued and _quiet_shape(w)
                and w["spread"] <= 20.0
                and w["pause"] >= 0.25
                and w["rate"] <= 1.5):
            votes[i] = ("sleepy", min(95, _confidence([
                20.0 / max(w["spread"], 1.0),
                0.85 / max(w["speech_mult"], 0.1),
                w["pause"] / 0.25,
                1.5 / max(w["rate"], 0.5)]) + 10))
            continue
        # Embarrassed: the quiet shape, hesitant pauses, +
        # embarrassment words.
        if ("embarrassed" in cued and _quiet_shape(w)
                and w["f0_mult"] <= 0.95
                and w["pause"] >= 0.25):
            votes[i] = ("embarrassed", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                0.95 / max(w["f0_mult"], 0.2),
                w["pause"] / 0.25,
                2.5 / max(w["rate"], 0.5)]) + 10))
            continue
        # Pain: a low groan or a sharp cry + pain words. Words
        # required — the sound alone cannot tell pain from a
        # low sad voice, so without words it never fires.
        if ("pain" in cued and w["sounding"]
                and w["speech_mult"] <= 1.5
                and w["rate"] <= 3.0
                and (w["f0_mult"] <= PAIN_MAX_F0_MULT
                     or w["hf48"] >= 0.10)):
            votes[i] = ("pain", min(95, _confidence([
                0.95 / max(w["speech_mult"], 0.1),
                3.0 / max(w["rate"], 0.5),
                max(PAIN_MAX_F0_MULT / max(w["f0_mult"], 0.2),
                    w["hf48"] / 0.10)]) + 10))
            continue
        # Sadness: quiet + slow + low pitch + pauses. Quiet is
        # judged against the speaker's usual voice (speech_mult).
        if ("sadness" in cued and w["sounding"]
                and w["speech_mult"] <= 0.75
                and w["f0_mult"] <= SAD_MAX_F0_MULT
                and w["pause"] >= SAD_MIN_PAUSE
                and w["rate"] <= SAD_MAX_PEAK_RATE):
            votes[i] = ("sadness", min(95, _confidence([
                0.75 / max(w["speech_mult"], 0.1),
                SAD_MAX_F0_MULT / max(w["f0_mult"], 0.2),
                w["pause"] / SAD_MIN_PAUSE,
                SAD_MAX_PEAK_RATE / max(w["rate"], 0.5)]) + 10))
            continue
        # Boredom: a FLAT pitch (tiny spread) + slow + low energy
        # + pauses. The flat pitch is what keeps a sad voice
        # (which still moves) from reading as bored.
        if ("boredom" in cued and w["sounding"]
                and w["spread"] <= BORED_MAX_SPREAD
                and w["speech_mult"] <= 0.85
                and w["pause"] >= BORED_MIN_PAUSE
                and w["rate"] <= BORED_MAX_PEAK_RATE):
            votes[i] = ("boredom", min(95, _confidence([
                BORED_MAX_SPREAD / max(w["spread"], 1.0),
                0.85 / max(w["speech_mult"], 0.1),
                w["pause"] / BORED_MIN_PAUSE,
                BORED_MAX_PEAK_RATE / max(w["rate"], 0.5)]) + 10))
            continue
        # Confusion: pause-heavy + slow + hesitant. The filler
        # words ("um", "what", "huh") do most of the telling.
        if ("confusion" in cued and w["sounding"]
                and w["pause"] >= CONF_MIN_PAUSE
                and w["rate"] <= CONF_MAX_PEAK_RATE):
            votes[i] = ("confusion", min(95, _confidence([
                w["pause"] / CONF_MIN_PAUSE,
                CONF_MAX_PEAK_RATE / max(w["rate"], 0.5)]) + 10))
            continue
        # Tension: quiet + fast + clipped + low pitch — the
        # voice is tight and quick, the opposite of the slow
        # sad shape.
        if ("tension" in cued and w["sounding"]
                and w["speech_mult"] <= 0.85
                and w["rate"] >= TENSION_MIN_PEAK_RATE
                and w["f0_mult"] <= TENSION_MAX_F0_MULT):
            votes[i] = ("tension", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                w["rate"] / TENSION_MIN_PEAK_RATE,
                TENSION_MAX_F0_MULT / max(w["f0_mult"], 0.2)]) + 10))
            continue
        # Confident: the sure shape + confident words. More
        # specific than pride, checked first.
        if "confident" in cued and _sure_shape(w):
            votes[i] = ("confident", min(95, _confidence([
                w["speech_mult"] / 1.5,
                PRIDE_MAX_PEAK_RATE / max(w["rate"], 0.5),
                PRIDE_MAX_MOD_CV / max(w["mod"], 0.05)]) + 10))
            continue
        # Determined: the sure shape, a touch more clipped, +
        # determination words.
        if ("determined" in cued and w["sounding"]
                and w["speech_mult"] >= 1.5
                and w["rate"] <= 2.5
                and w["mod"] < PRIDE_MAX_MOD_CV):
            votes[i] = ("determined", min(95, _confidence([
                w["speech_mult"] / 1.5,
                2.5 / max(w["rate"], 0.5),
                PRIDE_MAX_MOD_CV / max(w["mod"], 0.05)]) + 10))
            continue
        # Brave: the sure shape + brave words.
        if "brave" in cued and _sure_shape(w):
            votes[i] = ("brave", min(95, _confidence([
                w["speech_mult"] / 1.5,
                PRIDE_MAX_PEAK_RATE / max(w["rate"], 0.5),
                PRIDE_MAX_MOD_CV / max(w["mod"], 0.05)]) + 10))
            continue
        # Serious: the sure shape, low pitch, + serious words.
        if ("serious" in cued and w["sounding"]
                and w["speech_mult"] >= 1.5
                and w["f0_mult"] <= 0.95
                and w["rate"] <= PRIDE_MAX_PEAK_RATE
                and w["mod"] < PRIDE_MAX_MOD_CV):
            votes[i] = ("serious", min(95, _confidence([
                w["speech_mult"] / 1.5,
                0.95 / max(w["f0_mult"], 0.2),
                PRIDE_MAX_PEAK_RATE / max(w["rate"], 0.5),
                PRIDE_MAX_MOD_CV / max(w["mod"], 0.05)]) + 10))
            continue
        # Pride: loud + clear + slow + steady — a sure voice.
        # Slower than excitement, so the rate gate keeps a fast
        # cheer from reading as pride.
        if ("pride" in cued and w["sounding"]
                and w["speech_mult"] >= 1.5
                and w["rate"] <= PRIDE_MAX_PEAK_RATE
                and w["mod"] < PRIDE_MAX_MOD_CV):
            votes[i] = ("pride", min(95, _confidence([
                w["speech_mult"] / 1.5,
                PRIDE_MAX_PEAK_RATE / max(w["rate"], 0.5),
                PRIDE_MAX_MOD_CV / max(w["mod"], 0.05)]) + 10))
            continue
        # Hungry: no distinct sound of its own — a low, quiet
        # voice. Words required — the sound alone cannot tell
        # hunger from tiredness, so without words it never fires.
        if ("hungry" in cued and w["sounding"]
                and w["speech_mult"] <= 0.95
                and w["rate"] <= HUNGRY_MAX_PEAK_RATE):
            votes[i] = ("hungry", min(95, _confidence([
                0.95 / max(w["speech_mult"], 0.1),
                HUNGRY_MAX_PEAK_RATE / max(w["rate"], 0.5)]) + 10))
            continue
        # Disgust: low pitch + slow + low-heavy sound. Words
        # required — the sound alone cannot tell it from a low
        # sad voice.
        if ("disgust" in cued and w["sounding"]
                and w["f0_mult"] <= DISGUST_MAX_F0_MULT
                and w["rate"] <= DISGUST_MAX_PEAK_RATE
                and w["low_share"] >= DISGUST_MIN_LOW_SHARE):
            votes[i] = ("disgust", min(95, _confidence([
                DISGUST_MAX_F0_MULT / max(w["f0_mult"], 0.2),
                DISGUST_MAX_PEAK_RATE / max(w["rate"], 0.5),
                w["low_share"] / DISGUST_MIN_LOW_SHARE]) + 10))
            continue
        # Content: soft + slow + even pitch + low modulation.
        # Words required — the sound alone cannot tell it from
        # calm, so without words it never fires.
        if ("content" in cued and w["sounding"]
                and w["speech_mult"] <= 0.85
                and w["spread"] <= CONTENT_MAX_SPREAD
                and w["mod"] < CONTENT_MAX_MOD_CV):
            votes[i] = ("content", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                CONTENT_MAX_SPREAD / max(w["spread"], 1.0),
                CONTENT_MAX_MOD_CV / max(w["mod"], 0.05)]) + 10))
            continue
        # Calm: soft + slow + even pitch + low modulation. Words
        # required — the sound alone cannot tell it from neutral
        # speech.
        if ("calm" in cued and w["sounding"]
                and w["speech_mult"] <= 0.85
                and w["spread"] <= CALM_MAX_SPREAD
                and w["mod"] < CALM_MAX_MOD_CV):
            votes[i] = ("calm", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                CALM_MAX_SPREAD / max(w["spread"], 1.0),
                CALM_MAX_MOD_CV / max(w["mod"], 0.05)]) + 10))
            continue
        # Romantic: soft + warm low-heavy sound. Words required
        # — the sound alone cannot tell it from love, so without
        # words it never fires. Checked before love (which shares
        # the words "darling" and "sweetheart").
        if ("romantic" in cued and w["sounding"]
                and w["speech_mult"] <= 0.85
                and w["f0_mult"] <= ROMANTIC_MAX_F0_MULT
                and w["low_share"] >= ROMANTIC_MIN_LOW_SHARE):
            votes[i] = ("romantic", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                ROMANTIC_MAX_F0_MULT / max(w["f0_mult"], 0.2),
                w["low_share"] / ROMANTIC_MIN_LOW_SHARE]) + 10))
            continue
        # Love: soft + warm low-heavy sound. Words required —
        # the sound alone cannot tell it from calm.
        if ("love" in cued and w["sounding"]
                and w["speech_mult"] <= 0.85
                and w["f0_mult"] <= LOVE_MAX_F0_MULT
                and w["low_share"] >= LOVE_MIN_LOW_SHARE):
            votes[i] = ("love", min(95, _confidence([
                0.85 / max(w["speech_mult"], 0.1),
                LOVE_MAX_F0_MULT / max(w["f0_mult"], 0.2),
                w["low_share"] / LOVE_MIN_LOW_SHARE]) + 10))
            continue

    # --- Third pass: sound alone -----------------------------------------
    for i in range(n_win):
        if votes[i] is not None:
            continue
        w = _w(i)
        # If this segment's words name a feeling that can only be
        # told by its words (love, calm, disgust), the sound-alone
        # quiet-family gates below must not claim it — a soft
        # loving voice has the same quiet, slow, flat shape as
        # boredom, and only the words tell them apart. The loud
        # gates above (excitement, anger, fear, joy) are not
        # guarded: a loving voice is never loud, fast and bright.
        words_required_here = bool(set(w["cued"]) & set(WORDS_REQUIRED))
        # Excitement: loud and bright, sustained AND steady — a
        # cheer holds its level, it does not pulse like laughter
        # (the steadiness gate is what keeps a loud laugh from
        # reading as excitement).
        if (w["rms_mult"] >= EXCITEMENT_RMS_MULT
                and w["cent_mult"] >= EXCITEMENT_CENTROID_MULT
                and w["mod"] < EXCITEMENT_MAX_MOD_CV):
            votes[i] = ("excitement", _confidence([
                w["rms_mult"] / EXCITEMENT_RMS_MULT,
                w["cent_mult"] / EXCITEMENT_CENTROID_MULT]))
            continue
        # Anger on sound alone: very loud and harsh and fast.
        if (w["rms_mult"] >= 3.0 and w["speech_mult"] >= 1.8
                and w["hf48"] >= ANGER_HF48_SHARE
                and w["rate"] >= ANGER_MIN_PEAK_RATE
                and w["rise"] >= 1.5):
            votes[i] = ("anger", _confidence([
                w["rms_mult"] / 3.0, w["hf48"] / ANGER_HF48_SHARE,
                w["rate"] / ANGER_MIN_PEAK_RATE, w["rise"] / 1.5]))
            continue
        # Fear on sound alone: high wobbling pitch, fast, breathy.
        if (w["f0_mult"] >= 1.6 and w["jitter"] >= FEAR_MIN_JITTER
                and w["rate"] >= FEAR_MIN_PEAK_RATE
                and w["flat"] >= FEAR_FLATNESS):
            votes[i] = ("fear", _confidence([
                w["f0_mult"] / 1.6, w["jitter"] / FEAR_MIN_JITTER,
                w["rate"] / FEAR_MIN_PEAK_RATE,
                w["flat"] / FEAR_FLATNESS]))
            continue
        # Joy on sound alone: bright, raised pitch, fast,
        # moderately loud — all at once, with no words to help.
        if (w["f0_mult"] >= 1.4 and w["rate"] >= 4.5
                and w["cent_mult"] >= 1.2
                and JOY_MIN_RMS_MULT <= w["rms_mult"] <= JOY_MAX_RMS_MULT):
            votes[i] = ("joy", _confidence([
                w["f0_mult"] / 1.4, w["rate"] / 4.5,
                w["cent_mult"] / 1.2,
                w["rms_mult"] / JOY_MIN_RMS_MULT]))
            continue
        # The quiet family on sound alone needs a MUCH stronger
        # sound than with words — that is the honest bar: without
        # words, only an extreme shape is marked.
        if (w["sounding"]
                and not words_required_here
                and w["speech_mult"] <= 0.50
                and w["f0_mult"] <= 0.75
                and w["pause"] >= SAD_EXTREME_PAUSE
                and w["rate"] <= SAD_MAX_PEAK_RATE):
            votes[i] = ("sadness", _confidence([
                0.50 / max(w["speech_mult"], 0.1),
                0.75 / max(w["f0_mult"], 0.2),
                w["pause"] / SAD_EXTREME_PAUSE,
                SAD_MAX_PEAK_RATE / max(w["rate"], 0.5)]))
            continue
        if (w["sounding"]
                and not words_required_here
                and w["spread"] <= BORED_EXTREME_SPREAD
                and w["speech_mult"] <= 0.65
                and w["pause"] >= 0.30
                and w["rate"] <= BORED_MAX_PEAK_RATE):
            votes[i] = ("boredom", _confidence([
                BORED_EXTREME_SPREAD / max(w["spread"], 1.0),
                0.65 / max(w["speech_mult"], 0.1),
                w["pause"] / 0.30,
                BORED_MAX_PEAK_RATE / max(w["rate"], 0.5)]))
            continue
        if (w["sounding"]
                and not words_required_here
                and w["pause"] >= CONF_EXTREME_PAUSE
                and w["rate"] <= 2.0):
            votes[i] = ("confusion", _confidence([
                w["pause"] / CONF_EXTREME_PAUSE,
                2.0 / max(w["rate"], 0.5)]))
            continue
        if (w["sounding"]
                and not words_required_here
                and w["speech_mult"] <= 0.60
                and w["rate"] >= 4.5
                and w["f0_mult"] <= 0.85):
            votes[i] = ("tension", _confidence([
                0.60 / max(w["speech_mult"], 0.1),
                w["rate"] / 4.5,
                0.85 / max(w["f0_mult"], 0.2)]))
            continue
        # Pride on sound alone: loud + slow + steady — and NOT
        # bright, or it would be excitement (checked above).
        if (w["sounding"]
                and not words_required_here
                and w["speech_mult"] >= 1.8
                and w["rms_mult"] >= 2.2
                and w["cent_mult"] < 1.15
                and w["rate"] <= PRIDE_MAX_PEAK_RATE
                and w["mod"] < PRIDE_MAX_MOD_CV):
            votes[i] = ("pride", _confidence([
                w["speech_mult"] / 1.8,
                PRIDE_MAX_PEAK_RATE / max(w["rate"], 0.5),
                PRIDE_MAX_MOD_CV / max(w["mod"], 0.05)]))
            continue
    # Merge votes into moments, per emotion. Each emotion needs a
    # sustained run of votes (a single window is not a moment) and
    # a confidence of at least 60 — a low-confidence guess is not
    # marked. Pause-heavy emotions (sadness, boredom, confusion,
    # calm, love, disgust, crying) get a longer merge gap: their
    # phrases are separated by real pauses of up to ~0.8 s, and
    # those pauses are part of the moment, not a break in it.
    _MIN_LEN = {
        "laughter": LAUGHTER_MIN_SEC,
        "excitement": EXCITEMENT_MIN_SEC,
        "cheering": CHEERING_MIN_SEC,
        "crying": CRYING_MIN_SEC,
        "whispering": WHISPER_MIN_SEC,
        "shouting": SHOUT_MIN_SEC,
        "anger": ANGER_MIN_SEC,
        "fear": FEAR_MIN_SEC,
        "surprise": SURPRISE_MIN_SEC,
        "joy": JOY_MIN_SEC,
        "sadness": SAD_MIN_SEC,
        "boredom": BORED_MIN_SEC,
        "confusion": CONF_MIN_SEC,
        "tension": TENSION_MIN_SEC,
        "pride": PRIDE_MIN_SEC,
        "disgust": DISGUST_MIN_SEC,
        "calm": CALM_MIN_SEC,
        "love": LOVE_MIN_SEC,
        "hungry": HUNGRY_MIN_SEC,
        "pain": PAIN_MIN_SEC,
        "content": CONTENT_MIN_SEC,
        "romantic": ROMANTIC_MIN_SEC,
        "gentle": GENTLE_MIN_SEC,
        "panicked": PANICKED_MIN_SEC,
        "energetic": ENERGETIC_MIN_SEC,
        "annoyed": ANNOYED_MIN_SEC,
        # Quiet/pause-heavy newcomers: 0.8 s like sadness.
        "heartbroken": 0.8, "lonely": 0.8, "disappointed": 0.8,
        "helpless": 0.8, "sorry": 0.8, "guilty": 0.8,
        "suspicious": 0.8, "shy": 0.8, "nostalgic": 0.8,
        "pleading": 0.8, "tired": 0.8, "sleepy": 0.8,
        "embarrassed": 0.8,
        # Anxious newcomers: 0.8 s like fear.
        "nervous": 0.8, "anxious": 0.8, "worried": 0.8,
        "stressed": 0.8,
        # Sure newcomers: 0.8 s like pride.
        "confident": 0.8, "determined": 0.8, "brave": 0.8,
        "serious": 0.8,
    }
    _MERGE_GAP = {
        "sadness": 0.8, "boredom": 0.8, "confusion": 0.8, "calm": 0.8,
        "love": 0.8, "disgust": 0.8, "crying": 0.8,
        "hungry": 0.8, "pain": 0.8, "content": 0.8, "romantic": 0.8,
        "gentle": 0.8, "heartbroken": 0.8, "lonely": 0.8,
        "disappointed": 0.8, "helpless": 0.8, "sorry": 0.8,
        "guilty": 0.8, "suspicious": 0.8, "shy": 0.8,
        "nostalgic": 0.8, "pleading": 0.8, "tired": 0.8,
        # Sleepy gets a 1.0 s gap: a drowsy voice pauses longer
        # between phrases than the other quiet feelings, and the
        # fade at each phrase end makes the silence longer than
        # the written gap.
        "sleepy": 1.0, "embarrassed": 0.8,
    }
    for emotion in EMOTIONS:
        min_len = _MIN_LEN.get(emotion, MIN_MOMENT_SEC)
        merge_gap = _MERGE_GAP.get(emotion, MERGE_GAP_SEC)
        run_start: int | None = None
        run_last: int | None = None
        run_conf: list[int] = []

        def _flush() -> None:
            if run_start is None or run_last is None:
                return
            dur = (run_last - run_start + 1) * WIN_SEC
            if dur < min_len:
                return
            # Split over-long moments into <= 10 s pieces.
            span_start = run_start
            while span_start <= run_last:
                span_end = min(run_last, span_start + int(MAX_MOMENT_SEC / WIN_SEC) - 1)
                confs = run_conf[span_start - run_start:span_end - run_start + 1]
                conf = int(max(confs)) if confs else 50
                if conf < MIN_CONFIDENCE:
                    span_start = span_end + 1
                    continue
                moments.append({
                    "start": round(span_start * WIN_SEC, 3),
                    "end": round((span_end + 1) * WIN_SEC, 3),
                    "emotion": emotion,
                    "confidence": conf,
                    "reason": EMOTION_REASONS[emotion],
                })
                span_start = span_end + 1

        for i in range(n_win):
            vote = votes[i]
            if vote is not None and vote[0] == emotion:
                if run_start is None:
                    run_start = i
                    run_conf = [vote[1]]
                elif i - run_last <= max(1, int(merge_gap / WIN_SEC)):
                    run_conf.extend([vote[1]] * (i - run_last))
                else:
                    _flush()
                    run_start = i
                    run_conf = [vote[1]]
                run_last = i
            # Other emotions' votes do not break this run (a laugh
            # inside applause is still applause time) — only a gap
            # ends it, handled by the loop's end.
        _flush()
    moments.sort(key=lambda m: (m["start"], m["end"]))
    # Mood swings (pattern): the feeling changing fast inside
    # one segment. Three or more different feelings inside a
    # single segment means the mood is swinging, not settled.
    for idx, seg in enumerate(segments or []):
        if not isinstance(seg, dict):
            continue
        try:
            s, e = float(seg.get("start") or 0), float(seg.get("end") or 0)
        except (TypeError, ValueError):
            continue
        if e <= s:
            continue
        inside = [m for m in moments
                  if m["emotion"] != "mood_swings"
                  and max(0.0, min(e, m["end"]) - max(s, m["start"])) > 0]
        distinct = {m["emotion"] for m in inside}
        if len(distinct) >= 3:
            conf = min(90, 60 + 10 * (len(distinct) - 2))
            moments.append({
                "start": round(min(m["start"] for m in inside), 3),
                "end": round(max(m["end"] for m in inside), 3),
                "emotion": "mood_swings",
                "confidence": conf,
                "reason": EMOTION_REASONS["mood_swings"],
            })
    moments.sort(key=lambda m: (m["start"], m["end"]))
    # Map moments onto transcript segments (overlap-weighted: the
    # moment with the most overlapped, most confident time wins).
    segment_emotions: dict[str, dict] = {}
    for idx, seg in enumerate(segments or []):
        if not isinstance(seg, dict):
            continue
        try:
            s, e = float(seg.get("start") or 0), float(seg.get("end") or 0)
        except (TypeError, ValueError):
            continue
        if e <= s:
            continue
        best: dict | None = None
        best_weight = 0.0
        for m in moments:
            overlap = max(0.0, min(e, m["end"]) - max(s, m["start"]))
            if overlap <= 0:
                continue
            weight = overlap * (m["confidence"] / 100.0)
            if weight > best_weight:
                best_weight = weight
                best = m
        if best is not None:
            segment_emotions[str(idx)] = {
                "emotion": best["emotion"],
                "score": int(best["confidence"]),
                "confidence": int(best["confidence"]),
                "reason": best["reason"],
            }
    return {"moments": moments, "segment_emotions": segment_emotions,
            "status": "ok", "error": None}


def detect_from_video(video_path: str, segments: list[dict] | None = None,
                      duration_sec: float | None = None) -> dict:
    """Convenience wrapper: extract the audio from a video file
    (ffmpeg, via ``audio.extract_audio``) and detect moments.
    The temp WAV is always removed. Never raises."""
    if not video_path or not os.path.exists(video_path):
        return {"moments": [], "segment_emotions": {}, "status": "failed",
                "error": "No video file was given for emotion detection."}
    tmp_wav = None
    try:
        from . import audio as audio_mod

        fd, tmp_wav = tempfile.mkstemp(prefix="shortsage-emotions-", suffix=".wav")
        os.close(fd)
        audio_mod.extract_audio(str(video_path), tmp_wav)
        return detect_emotion_moments(tmp_wav, segments, duration_sec)
    except Exception as e:  # noqa: BLE001 — detection failure is a result, not a crash
        logger.warning("emotion detection failed for %s: %s", video_path, e)
        return {"moments": [], "segment_emotions": {}, "status": "failed",
                "error": str(e)[:300]}
    finally:
        if tmp_wav:
            try:
                os.unlink(tmp_wav)
            except OSError:
                pass
