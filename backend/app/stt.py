"""Speech-to-text for ShortSage (Phase 3) — faster-whisper, free, local.

Transcribes the extracted 16 kHz mono WAV with the real
faster-whisper model (default ``tiny`` — fast on CPU, good enough
for highlight detection; admin can pick a bigger model). Language
is detected from the audio itself, never assumed from the user's
account — Telugu, Hindi and English speech all transcribe in
their own language.

The model downloads once from Hugging Face on first use (~75 MB
for tiny) and is then cached in the user's home directory, which
survives restarts. Weights resolve from the persistent home cache
(``SHORTSAGE_HF_HOME`` / ``HF_HOME`` override, else
``~/.cache/huggingface``) — never from /var, which a restart wipes
(2026-11-25: /var/bench-hf held the only turbo + large-v3 copies and
was wiped). ``check_model_weights()`` reports what is actually on disk.

Language safeguards (benchmark3): the caller may FORCE a language
(``transcribe(..., language="en")`` — passed straight to
faster-whisper, detection bypassed), and a low-confidence detection is
flagged by ``language_confidence_check()`` — the analysis job then
stops instead of silently proceeding with the wrong language (small
mis-detected clean English as Welsh at 0.595; medium got en at 0.828).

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
for hours (only max_heavy_jobs, default 1, run at once). What it means in practice: a video
longer than ~7.5 minutes does NOT get the full 4x allowance — it
gets a flat 30-minute wall budget. At the tiny model's usual
faster-than-realtime CPU speed that covers the plan maxima (60 /
120 minutes of video), but on a slow or loaded host a very long
video can still time out; the job then fails honestly with "please
retry" instead of pretending to work. Do not raise the ceiling
without also raising worker capacity.
"""
import logging
import os
import queue as queue_mod
import shutil
import threading
import time
from pathlib import Path

logger = logging.getLogger("shortsage.stt")

# Model weights live in the PERSISTENT home Hugging Face cache
# (~/.cache/huggingface/hub) — never in /var: /var is ephemeral and a VM
# restart wipes it (2026-11-25 10:49 IST restart wiped /var/bench-hf, which
# held the only copies of turbo + large-v3; their home-cache dirs were left
# empty). resolve_hf_home() pins HF_HOME to the persistent location unless
# the operator overrode it explicitly (SHORTSAGE_HF_HOME / HF_HOME).
# check_model_weights() reports which models are actually on disk so a
# missing download is logged clearly instead of failing silently.
# faster-whisper re-downloads a missing model on first use (existing
# behaviour) — the check only makes the absence visible.
DEFAULT_HF_HOME = Path.home() / ".cache" / "huggingface"

# faster-whisper model name -> Hugging Face repo. "turbo" is the distilled
# large-v3 (mobiuslabsgmbh), the rest are Systran.
MODEL_REPOS = {
    "tiny": "Systran/faster-whisper-tiny",
    "base": "Systran/faster-whisper-base",
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
    "large-v1": "Systran/faster-whisper-large-v1",
    "large-v2": "Systran/faster-whisper-large-v2",
    "large-v3": "Systran/faster-whisper-large-v3",
    "large": "Systran/faster-whisper-large-v3",
    "turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}


def resolve_hf_home() -> Path:
    """The persistent weights directory. Explicit override first
    (SHORTSAGE_HF_HOME, then HF_HOME), else the home cache. When
    nothing is set, HF_HOME is pinned to the home cache in the
    process environment so every HF library downloads there.
    Never returns /var or any other ephemeral location unless the
    operator explicitly asked for it."""
    override = os.environ.get("SHORTSAGE_HF_HOME") or os.environ.get("HF_HOME")
    if override:
        return Path(override).expanduser()
    os.environ.setdefault("HF_HOME", str(DEFAULT_HF_HOME))
    return DEFAULT_HF_HOME


# The models the app and benchmarks actually use. large-v1/v2 exist in
# MODEL_REPOS for reference but are never loaded — checking them would
# only log noise about weights nobody needs.
CHECKED_MODELS = ["tiny", "base", "small", "medium", "large-v3", "turbo"]


def check_model_weights(models: list[str] | None = None) -> dict:
    """Which transcription model weights are actually on disk in the
    persistent cache. Returns {hf_home, disk_free_bytes, models: {name:
    {present, path, size_bytes, repo}}}. A missing model is logged as a
    clear warning (it will be re-downloaded on first use when the network
    is up — that is the existing faster-whisper behaviour, not a silent
    failure). Never raises: a weights check must never break a request."""
    hf_home = resolve_hf_home()
    hub = hf_home / "hub"
    try:
        free_bytes = shutil.disk_usage(str(hf_home)).free
    except OSError:
        free_bytes = None
    out: dict = {"hf_home": str(hf_home), "disk_free_bytes": free_bytes, "models": {}}
    for name in (models or CHECKED_MODELS):
        repo = MODEL_REPOS.get(name)
        if repo is None:
            continue
        repo_dir = hub / ("models--" + repo.replace("/", "--"))
        model_bin = None
        size = 0
        if repo_dir.exists():
            for candidate in repo_dir.glob("snapshots/*/model.bin"):
                model_bin = candidate
                try:
                    size = candidate.stat().st_size
                except OSError:
                    size = 0
                break
        present = model_bin is not None
        out["models"][name] = {
            "present": present,
            "repo": repo,
            "path": str(model_bin) if model_bin is not None else str(repo_dir),
            "size_bytes": size if present else 0,
        }
        if not present:
            logger.warning(
                "Transcription model weights missing: %s (%s) not found under %s — "
                "it will be downloaded on first use (needs network).",
                name, repo, repo_dir)
    return out


def language_confidence_check(result: dict, threshold: float) -> dict:
    """The language-confidence guard (benchmark3): a detection below the
    threshold must NOT silently proceed. Returns the flag record the
    analysis stores: needs_language_choice True when the detected
    language is below threshold. A FORCED language never needs a choice
    — detection was bypassed entirely."""
    language = (result or {}).get("language") or "unknown"
    probability = float((result or {}).get("language_probability") or 0)
    needs_choice = bool(not (result or {}).get("language_forced")
                        and probability < float(threshold))
    return {
        "needs_language_choice": needs_choice,
        "language": language,
        "language_probability": probability,
        "language_confidence_threshold": float(threshold),
    }


_MODEL = None
_MODEL_LOCK = threading.Lock()
# Config knob (benchmark/admin): SHORTSAGE_STT_MODEL selects the
# transcription model. Default is "tiny" and NOTHING sets this
# variable in production, so the production default is unchanged.
# The benchmark scratch backend sets it per run to measure other
# models through the real pipeline.
DEFAULT_MODEL = os.environ.get("SHORTSAGE_STT_MODEL", "tiny")
# Fallback bound when the caller does not pass one: no transcription
# may run longer than this without failing honestly.
DEFAULT_TIMEOUT_SEC = 300.0
# Bound on the model load (first run downloads ~75 MB for tiny).
# A load that cannot finish in 10 minutes fails honestly instead of
# hanging the job with no progress and no timeout at all.
MODEL_LOAD_TIMEOUT_SEC = 600.0

# --- Forced languages the local engine cannot take (2026-11-26,
# point 3) ---------------------------------------------------------------
# Scribe takes all 100 transcription languages, but the local engine
# only takes 81 of them (its own language list, read from
# faster-whisper when available). The 19 it cannot force are: ast,
# ceb, ff, fil, ga, ig, jv, kea, ku, ky, lg, luo, nso, ny, or, umb,
# wo, xh, zu. Forcing one of those must NEVER fail the job: the
# language is detected from the audio instead, and the result
# carries ``language_note`` saying so plainly. Two of the 19 have a
# near-identical twin in the engine's list (Filipino ~ Tagalog
# "tl", Javanese "jv" ~ "jw"), but they are NOT mapped: mapping
# would report a different code than the user picked while detection
# finds the same language anyway — the honest fallback is detection
# + a note.
_WHISPER_CODES: frozenset[str] | None = None
_WHISPER_CODES_LOADED = False


def _whisper_language_codes() -> frozenset[str] | None:
    """The language codes the local engine can be forced to, read
    from faster-whisper when it is installed. None when the list
    cannot be read (engine not installed) — then no filtering
    happens and the model call decides, as before."""
    global _WHISPER_CODES, _WHISPER_CODES_LOADED
    if not _WHISPER_CODES_LOADED:
        _WHISPER_CODES_LOADED = True
        try:
            from faster_whisper.tokenizer import _LANGUAGE_CODES
            _WHISPER_CODES = frozenset(str(c).lower() for c in _LANGUAGE_CODES)
        except Exception:  # noqa: BLE001 — engine missing: no filtering
            _WHISPER_CODES = None
    return _WHISPER_CODES


def whisper_supports_language(code: str | None) -> bool:
    """True when the local engine can be forced to ``code`` (or when
    the engine's list cannot be read — then the model call decides,
    as before). None (auto-detect) is always supported."""
    if not code:
        return True
    codes = _whisper_language_codes()
    if codes is None:
        return True
    return str(code).strip().lower() in codes


def resolve_forced_language(code: str | None) -> tuple[str | None, str | None]:
    """The (effective language, note) for a forced language on the
    local engine. A supported code passes through with no note; an
    unsupported one returns (None, note) — the caller auto-detects
    instead and records the note on the result, so the user sees why
    detection ran instead of their pick. Never raises."""
    if not code:
        return None, None
    normalised = str(code).strip().lower()
    if whisper_supports_language(normalised):
        return normalised, None
    try:
        from . import captions as captions_mod
        name = captions_mod.SCRIBE_LANGUAGES.get(normalised) or normalised
    except Exception:  # noqa: BLE001 — the name is cosmetic; the code suffices
        name = normalised
    note = (f"Transcription in {name} was requested, but that language "
            f"can't be forced for this transcription, so the language "
            f"was detected from the audio instead.")
    return None, note


def _load_model(model_name: str = DEFAULT_MODEL):
    """Load (and cache) the Whisper model. Raises ValueError with a
    plain-words message when the model cannot be downloaded or
    loaded — e.g. no network on first run."""
    global _MODEL
    with _MODEL_LOCK:
        if _MODEL is not None and getattr(_MODEL, "_shortsage_name", None) == model_name:
            return _MODEL
        # Pin weights to the persistent home cache (never /var) BEFORE
        # importing faster-whisper, so a first-run download lands where
        # it survives a restart. Logs clearly when this model's weights
        # are missing — the load below then downloads them (existing
        # behaviour), it never fails silently.
        hf_home = resolve_hf_home()
        weights = check_model_weights([model_name])
        if not weights["models"].get(model_name, {}).get("present"):
            logger.warning(
                "Loading transcription model %s with no cached weights under %s — "
                "downloading from Hugging Face (needs network).", model_name, hf_home)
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


def _transcribe_with_model(model, wav_path: str, language: str | None = None) -> dict:
    """The real decode. faster-whisper's ``transcribe()`` is a lazy
    generator — language detection happens up front, the actual
    decoding only as the segments are iterated, so the whole call
    (including the iteration) runs on the worker thread that the
    caller bounds with a timeout. ``language`` forces the language
    (bypasses detection entirely — used to correct a low-confidence
    detection); None means auto-detect."""
    try:
        kwargs: dict = {
            "beam_size": 5,
            "word_timestamps": True,
            "vad_filter": True,  # skip silence — cleaner segments, faster
            "vad_parameters": {"min_silence_duration_ms": 500},
        }
        if language:
            kwargs["language"] = language
        segments_iter, info = model.transcribe(wav_path, **kwargs)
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
        # When the language was forced, faster-whisper reports the forced
        # language — the confidence guard must not second-guess it.
        "language_forced": bool(language),
        "language_detection": "forced" if language else "detected",
        "segments": segments,
        "text": " ".join(s["text"] for s in segments),
    }


def transcribe(wav_path: str, model_name: str = DEFAULT_MODEL, timeout_sec: float | None = None,
               language: str | None = None) -> dict:
    """Transcribe a WAV file. Returns:
    - ``language``: detected ISO code (e.g. "en", "te", "hi") — or the
      forced code when ``language`` is given
    - ``language_probability``: 0..1 confidence of the detection
    - ``language_forced`` / ``language_detection``: whether the language
      was forced (detection bypassed) or auto-detected
    - ``language_note``: only when a forced language the local engine
      cannot take was detected instead (see resolve_forced_language)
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
    # A forced language the local engine cannot take (19 of the 100
    # Scribe codes) falls back to auto-detect with a note — never a
    # failed job (see resolve_forced_language).
    language, language_note = resolve_forced_language(language)
    # ONE deadline for load + decode (see docstring): the load must
    # not be able to consume its own 600 s and then hand the decode
    # a fresh full budget.
    deadline = time.monotonic() + timeout
    model = _load_model_bounded(model_name, timeout_sec=timeout)
    remaining = deadline - time.monotonic()
    result_q: queue_mod.Queue = queue_mod.Queue(maxsize=1)

    def _run() -> None:
        try:
            result_q.put(("ok", _transcribe_with_model(model, wav_path, language=language)))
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
    if language_note:
        payload["language_note"] = language_note
    return payload
