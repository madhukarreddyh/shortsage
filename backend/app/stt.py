"""Speech-to-text for ShortSage (Phase 3) — faster-whisper, free, local.

Transcribes the extracted 16 kHz mono WAV with the real
faster-whisper model (default ``tiny`` — fast on CPU, good enough
for highlight detection; admin can pick a bigger model). Language
is detected from the audio itself, never assumed from the user's
account — Telugu, Hindi and English speech all transcribe in
their own language.

The model downloads once from Hugging Face on first use (~75 MB
for tiny) and is then cached in the user's home directory, which
survives restarts. A download failure is reported honestly — the
job fails with the real reason instead of pretending the video
had no speech.
"""
import threading

_MODEL = None
_MODEL_LOCK = threading.Lock()
DEFAULT_MODEL = "tiny"


def _load_model(model_name: str = DEFAULT_MODEL):
    """Load (and cache) the Whisper model. Raises ValueError with a
    plain-words message when the model cannot be downloaded or
    loaded — e.g. no network on first run."""
    global _MODEL
    with _MODEL_LOCK:
        if _MODEL is not None and getattr(_MODEL, "_shortsage_name", None) == model_name:
            return _MODEL
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise ValueError(
                "Transcription is unavailable — the speech engine is not installed on this server."
            ) from e
        try:
            model = WhisperModel(model_name, device="cpu", compute_type="int8")
        except Exception as e:  # download failure, corrupt cache, no disk
            raise ValueError(
                f"Could not load the transcription model ({model_name}) — "
                "check the server's network connection and try again. "
                f"Detail: {e}"
            ) from e
        model._shortsage_name = model_name  # type: ignore[attr-defined]
        _MODEL = model
        return model


def transcribe(wav_path: str, model_name: str = DEFAULT_MODEL) -> dict:
    """Transcribe a WAV file. Returns:
    - ``language``: detected ISO code (e.g. \"en\", \"te\", \"hi\")
    - ``language_probability``: 0..1 confidence of the detection
    - ``segments``: [{start, end, text, words?}] with real timestamps
    - ``text``: the full transcript as one string
    - ``model``: the model that did the work
    Raises ValueError on failure (bad audio, model unavailable).
    """
    model = _load_model(model_name)
    try:
        segments_iter, info = model.transcribe(
            wav_path,
            beam_size=5,
            word_timestamps=True,
            vad_filter=True,  # skip silence — cleaner segments, faster
            vad_parameters={"min_silence_duration_ms": 500},
        )
    except Exception as e:
        raise ValueError(f"Transcription failed — the audio may be damaged or unreadable. Detail: {e}") from e
    segments = []
    for seg in segments_iter:
        words = []
        for w in (getattr(seg, "words", None) or []):
            words.append({"start": round(float(w.start), 3), "end": round(float(w.end), 3), "word": w.word})
        segments.append({
            "start": round(float(seg.start), 3),
            "end": round(float(seg.end), 3),
            "text": (seg.text or "").strip(),
            "words": words,
        })
    segments = [s for s in segments if s["text"]]
    return {
        "language": getattr(info, "language", None) or "unknown",
        "language_probability": round(float(getattr(info, "language_probability", 0) or 0), 3),
        "segments": segments,
        "text": " ".join(s["text"] for s in segments),
        "model": model_name,
    }
