"""Video probing for ShortSage (Phase 2).

Runs the real ``ffprobe`` binary on a stored file and returns honest
metadata — duration, resolution, codec. Nothing is guessed from the
filename or the upload headers: a file that is not a real video fails
here, and the job that owns it fails with the ffprobe error, not with
a made-up duration.
"""
import json
import subprocess

FFPROBE_TIMEOUT_SECONDS = 60


def probe_video(path: str) -> dict:
    """Probe a video file with ffprobe. Returns duration_sec (float),
    width, height, codec_name, format_name and size_bytes. Raises
    ValueError with a plain-words message when the file is not a
    readable video (no video stream, corrupt file, ffprobe missing)."""
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration,size,format_name",
                "-show_entries", "stream=codec_type,codec_name,width,height",
                "-of", "json",
                path,
            ],
            capture_output=True,
            text=True,
            timeout=FFPROBE_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as e:
        raise ValueError("Video checking is unavailable — ffprobe is not installed on this server.") from e
    except subprocess.TimeoutExpired as e:
        raise ValueError("Video checking timed out — the file may be too large or damaged.") from e
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        hint = f": {detail[0]}" if detail else ""
        raise ValueError(f"This file is not a readable video{hint}.")
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError as e:
        raise ValueError("Could not read this video's details — the file may be damaged.") from e
    video_streams = [
        s for s in data.get("streams", [])
        if s.get("codec_type") == "video"
    ]
    if not video_streams:
        raise ValueError("This file has no video stream — upload a real video file.")
    stream = video_streams[0]
    fmt = data.get("format", {})
    try:
        duration = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise ValueError("Could not read this video's length — the file may be damaged.")
    return {
        "duration_sec": round(duration, 3),
        "width": int(stream.get("width") or 0),
        "height": int(stream.get("height") or 0),
        "codec_name": str(stream.get("codec_name") or "unknown"),
        "format_name": str(fmt.get("format_name") or "unknown"),
        "size_bytes": int(float(fmt.get("size") or 0)),
    }


def check_duration(duration_sec: float, max_duration_min: int, plan_name: str) -> None:
    """Raise ValueError when a video is longer than the plan allows.
    The plan limit comes from backend/data/plans.json, never from the
    client — the worker calls this after ffprobe, so a too-long video
    fails its job honestly instead of being silently accepted."""
    limit_sec = max_duration_min * 60
    if duration_sec > limit_sec:
        minutes = duration_sec / 60
        raise ValueError(
            f"Video is {minutes:.1f} minutes long — the {plan_name} plan allows "
            f"max {max_duration_min} minutes per video. Use a shorter video or upgrade."
        )
