"""Per-project clip duration for ShortSage: how long each clip may
be, at most (user order 2026-11-22).

Choices are 15 / 30 / 60 / 90 / 120 / 180 seconds; the default is
60. The value is stored on the project (server-side) and enforced
server-side everywhere: the AI prompt asks for clips no longer than
the chosen max, the local rule picker groups within it,
``validate_highlights()`` clamps over-long clips to it, and render
rejects a saved clip longer than it with a plain 422. The frontend
only displays the choice and sends it — the server decides.

``recommend_max_clip_sec()`` is the best-accuracy recommendation:
it is computed from the video's OWN transcript (segment lengths,
speech rate, hook density) — never a fixed number — and returned
with a plain-words reason naming what was measured. It is advice,
not a lock: the user can still pick any allowed duration.
"""
import statistics

ALLOWED_CLIP_DURATIONS = (15, 30, 60, 90, 120, 180)
DEFAULT_MAX_CLIP_SEC = 60
ABSOLUTE_MAX_CLIP_SEC = 180

_STRONG_HOOKS = {
    "secret", "never", "shocking", "stop", "warning", "why", "how",
    "best", "mistake", "truth", "free", "amazing", "unbelievable",
    "incredible", "nobody", "everyone", "exactly", "finally",
}


def validate_max_clip_sec(value: object) -> int:
    """Return the value as an int when it is one of the allowed
    choices; raise ValueError (API maps to 422) otherwise."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            "Clip length must be one of 15, 30, 60, 90, 120, 180 seconds."
        )
    if float(value) != int(value) or int(value) not in ALLOWED_CLIP_DURATIONS:
        raise ValueError(
            "Clip length must be one of 15, 30, 60, 90, 120, 180 seconds."
        )
    return int(value)


def effective_max_clip_sec(project: dict | None = None, analysis: dict | None = None) -> int:
    """The max clip length in force: the project's stored choice
    first, then the analysis record's (the max the last analysis
    used), else the 60s default. Never trusts the client."""
    for source in (project, analysis):
        if not isinstance(source, dict):
            continue
        try:
            return validate_max_clip_sec(source.get("max_clip_sec"))
        except ValueError:
            continue
    return DEFAULT_MAX_CLIP_SEC


def _has_hook(text: str) -> bool:
    lowered = (text or "").lower()
    if "?" in lowered or "!" in lowered:
        return True
    return any(word in lowered for word in _STRONG_HOOKS)


def recommend_max_clip_sec(segments: list[dict], duration_sec: float) -> tuple[int, str]:
    """Best-accuracy clip length for THIS video, from its own
    transcript. Returns (seconds, plain-words reason).

    How it reads the transcript:
    - typical spoken part = the median segment length. A clip
      usually holds about three spoken parts, so short parts mean
      short clips (one complete moment, no padding) and long parts
      mean long clips (a short clip would cut a thought in half).
    - short punchy parts WITH hooks in most of them -> 30s.
    - slow speech (under 90 words a minute) -> one step longer,
      because a slow speaker needs more time per moment.
    - a short video (under 2.5 minutes) -> at most 60s, so one clip
      never swallows most of the video.
    The answer is always one of the allowed choices, and the reason
    always names the numbers it was computed from."""
    usable = [s for s in (segments or []) if str(s.get("text") or "").strip()]
    if not usable or not duration_sec or duration_sec <= 0:
        return (
            DEFAULT_MAX_CLIP_SEC,
            "No clear speech pattern was found, so 60s clips are a safe starting point — change it any time.",
        )
    lengths = [
        max(0.0, float(s.get("end") or 0) - float(s.get("start") or 0))
        for s in usable
    ]
    lengths = [length for length in lengths if length > 0]
    if not lengths:
        return (
            DEFAULT_MAX_CLIP_SEC,
            "No clear speech pattern was found, so 60s clips are a safe starting point — change it any time.",
        )
    median_len = statistics.median(lengths)
    total_words = sum(len(str(s.get("text") or "").split()) for s in usable)
    # Speech rate counts only the time someone is actually speaking
    # — pauses, music and silent action must not make a fast
    # speaker look slow.
    speech_minutes = max(sum(lengths) / 60.0, 0.01)
    wpm = total_words / speech_minutes
    hook_hits = sum(1 for s in usable if _has_hook(str(s.get("text") or "")))
    hook_share = hook_hits / len(usable)

    if median_len <= 8 and hook_share >= 0.5:
        rec = 30
        reason = (
            f"Speech comes in short, punchy bursts (typically {median_len:.0f}s) "
            f"with hooks in about {hook_share:.0%} of them, so 30s clips hold "
            "exactly one complete moment without padding."
        )
    elif median_len <= 15:
        rec = 60
        reason = (
            f"Most spoken parts run about {median_len:.0f}s, so 60s clips hold "
            "one complete moment — long enough for the point, short enough to stay punchy."
        )
    elif median_len <= 25:
        rec = 90
        reason = (
            f"Spoken parts typically run {median_len:.0f}s, so 60s would cut thoughts "
            "in half — 90s keeps each moment complete."
        )
    elif median_len <= 40:
        rec = 120
        reason = (
            f"Long unbroken stretches (typically {median_len:.0f}s) mean a short clip "
            "would cut thoughts in half — 120s keeps each moment complete."
        )
    else:
        rec = 180
        reason = (
            f"Very long unbroken stretches (typically {median_len:.0f}s) — this video "
            "speaks in long monologues, so 180s is needed to keep a thought whole."
        )
    if wpm < 90 and rec < ABSOLUTE_MAX_CLIP_SEC:
        step = ALLOWED_CLIP_DURATIONS[ALLOWED_CLIP_DURATIONS.index(rec) + 1]
        reason += (
            f" Speech is slow (about {wpm:.0f} words a minute), so one step up "
            f"to {step}s gives each moment room to breathe."
        )
        rec = step
    if duration_sec < 150 and rec > 60:
        reason += (
            f" The video is only {duration_sec:.0f}s long, so clips are capped at "
            "60s — any longer and one clip would swallow most of it."
        )
        rec = 60
    return rec, reason
