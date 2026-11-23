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

The decode runs in a daemon thread bounded by a timeout: a hung
decode (live incident 2026-11-23 — a 62 s Telugu clip stalled
after language detection and the job sat at 37% forever) fails
with "Transcription timed out — please retry" instead of freezing
the job at its last percent forever. The model load shares the
SAME deadline as the decode (one budget for load + decode, set
before the load starts): the load used to have its own separate
600 s bound, so a slow first-run download could leave the job
showing "transcribing" for up to 600 s + the decode budget with
no progress and no error.

HONEST LIMIT — the decode budget is 4x realtime (see
``analysis.transcribe_timeout_sec``), at least 2 minutes, at most
30 minutes of wall clock (``TRANSCRIBE_TIMEOUT_MAX_SEC`` in
analysis.py). That ceiling is deliberate, not an oversight: a
longer bound would let one hung decode hold a queue worker slot
for hours (only 2 run at once). What it means in practice: a video
longer than ~7.5 minutes does NOT get the full 4x allowance — it
gets a flat 30-minute wall budget. At the tiny model's usual
faster-than-realtime CPU speed that covers the plan maxima (60 /
120 minutes of video), but on a slow or loaded host a very long
video can still time out; the job then fails honestly with "please
retry" instead of pretending to work. Do not raise the ceiling
without also raising worker capacity.
"""
import queue as queue_mod
import threading
import time

_MODEL = None
_MODEL_LOCK = threading.Lock()
DEFAULT_MODEL = "tiny"
# Fallback bound when the caller does not pass one: no transcription
# may run longer than this without failing honestly.
DEFAULT_TIMEOUT_SEC = 300.0
# Bound on the model load (first run downloads ~75 MB for tiny).
# A load that cannot finish in 10 minutes fails honestly instead of
# hanging the job with no progress and no timeout at all.
MODEL_LOAD_TIMEOUT_SEC = 600.0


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


def _load_model_bounded(model_name: str = DEFAULT_MODEL, timeout_sec: float = MODEL_LOAD_TIMEOUT_SEC):
    """Load (and cache) the model in a daemon thread bounded by
    ``timeout_sec`` (default MODEL_LOAD_TIMEOUT_SEC). The bare
    _load_model() is unbounded — the first run downloads the model,
    and on a slow network that would hang the job with no progress
    and no timeout at all. Raises ValueError on timeout or load
    failure. If a timed-out load thread later finishes, it only
    warms the module cache for the next call — it can never unblock
    or corrupt this one."""
    result_q: queue_mod.Queue = queue_mod.Queue(maxsize=1)

    def _run() -> None:
        try:
            result_q.put(("ok", _load_model(model_name)))
        except Exception as e:  # noqa: BLE001 — re-raised to the caller below
            result_q.put(("error", e))

    thread = threading.Thread(target=_run, daemon=True, name="shortsage-stt-load")
    thread.start()
    try:
        kind, payload = result_q.get(timeout=timeout_sec)
    except queue_mod.Empty:
        raise ValueError(
            "The transcription model could not be loaded within "
            f"{timeout_sec:.0f} seconds — the first run downloads "
            "the model, so a slow network can stall it. Please retry."
        ) from None
    if kind == "error":
        raise payload
    return payload


def _transcribe_with_model(model, wav_path: str) -> dict:
    """The real decode. faster-whisper's ``transcribe()`` is a lazy
    generator — language detection happens up front, the actual
    decoding only as the segments are iterated, so the whole call
    (including the iteration) runs on the worker thread that the
    caller bounds with a timeout."""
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
    }


def transcribe(wav_path: str, model_name: str = DEFAULT_MODEL, timeout_sec: float | None = None) -> dict:
    """Transcribe a WAV file. Returns:
    - ``language``: detected ISO code (e.g. "en", "te", "hi")
    - ``language_probability``: 0..1 confidence of the detection
    - ``segments``: [{start, end, text, words?}] with real timestamps
    - ``text``: the full transcript as one string
    - ``model``: the model that did the work
    Raises ValueError on failure (bad audio, model unavailable) or
    when load + decode together take longer than ``timeout_sec``
    (default 300 s). The load and the decode share ONE deadline that
    starts before the model load: a slow first-run download can no
    longer sit outside the budget and leave the job showing
    "transcribing" for up to 600 s + the decode budget with no
    progress and no error. The decode budget is 4x realtime with a
    30-minute wall-clock ceiling (see the module docstring): a video
    longer than ~7.5 minutes gets a flat 30-minute budget, not the
    full 4x allowance. On timeout the job fails honestly with
    "Transcription timed out — please retry" instead of freezing at
    its last percent. The orphaned decode thread is daemonised, so
    it can never block the server shutting down; it dies with the
    process.
    """
    timeout = DEFAULT_TIMEOUT_SEC if timeout_sec is None else float(timeout_sec)
    # ONE deadline for load + decode (see docstring): the load must
    # not be able to consume its own 600 s and then hand the decode
    # a fresh full budget.
    deadline = time.monotonic() + timeout
    model = _load_model_bounded(model_name, timeout_sec=timeout)
    remaining = deadline - time.monotonic()
    result_q: queue_mod.Queue = queue_mod.Queue(maxsize=1)

    def _run() -> None:
        try:
            result_q.put(("ok", _transcribe_with_model(model, wav_path)))
        except Exception as e:  # noqa: BLE001 — re-raised to the caller below
            result_q.put(("error", e))

    thread = threading.Thread(target=_run, daemon=True, name="shortsage-stt")
    thread.start()
    try:
        kind, payload = result_q.get(timeout=max(remaining, 1.0))
    except queue_mod.Empty:
        raise ValueError(
            f"Transcription timed out after {timeout:.0f} seconds — "
            "the audio is taking too long on this server. Please retry."
        ) from None
    if kind == "error":
        raise payload
    payload["model"] = model_name
    return payload
