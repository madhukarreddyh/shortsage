"""Shared ffmpeg stderr summary (used by render, brandkit, reframe,
speech_enhance and media_library).

The old code kept only the last 3 lines of ffmpeg stderr, which are
ALWAYS the libx264/aac encoder summaries + "Conversion failed!" —
identical for an out-of-memory malloc failure, a full disk, or any
other late failure, so the real cause was invisible (2026-11-25: a
transient centre-render failure in test_phase4_reframe.py could not
be diagnosed from the recorded error; the cause had to be reproduced
and the full stderr captured by hand). Keep the diagnostic lines
instead: every line mentioning an error, plus the last few lines for
context, deduplicated and capped.

Small module with no app imports, so brandkit/reframe can use it
without an import cycle (reframe explicitly must not import render).
"""


_ERROR_KEYWORDS = ("error", "failed", "cannot", "no space", "invalid",
                   "malloc", "denied", "killed", "out of memory", "not found",
                   "no such", "permission", "broken pipe")


def ffmpeg_error_summary(stderr: str) -> str:
    """Summarise ffmpeg stderr for a failed job: diagnostic lines
    (any line mentioning an error) plus the last 3 lines for
    context, deduplicated and capped at 1500 chars."""
    lines = (stderr or "").strip().splitlines()
    if not lines:
        return "(no ffmpeg output)"
    picked: list[str] = []
    for line in lines:
        if any(k in line.lower() for k in _ERROR_KEYWORDS):
            picked.append(line.strip())
    out: list[str] = []
    for line in picked + [line.strip() for line in lines[-3:]]:
        if line and line not in out:
            out.append(line)
    return " | ".join(out)[:1500]
