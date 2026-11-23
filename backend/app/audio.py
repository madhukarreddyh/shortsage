"""Audio extraction for ShortSage (Phase 3).

Pulls the audio out of a stored video with real ffmpeg, in the exact
shape the speech recogniser wants: 16 kHz, mono, 16-bit PCM WAV.
Nothing is guessed — a video with no audio track fails honestly
instead of producing a silent file that transcribes to nothing.
"""
import os
import subprocess
import tempfile

FFMPEG_TIMEOUT_SECONDS = 600  # 10 min cap: a 2-hour video extracts in far less


def extract_audio(video_path: str, dest_path: str | None = None) -> str:
    """Extract audio from ``video_path`` to a 16 kHz mono WAV.

    Returns the WAV path (``dest_path`` when given, else a temp file
    the caller owns and must delete). Raises ValueError with a
    plain-words message when the video has no audio, ffmpeg is
    missing, or the extraction fails.
    """
    if dest_path is None:
        fd, dest_path = tempfile.mkstemp(prefix="shortsage-audio-", suffix=".wav")
        os.close(fd)
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-v", "error", "-y",
                "-i", video_path,
                "-vn",                 # no video
                "-ac", "1",            # mono
                "-ar", "16000",        # 16 kHz
                "-sample_fmt", "s16",  # 16-bit PCM
                dest_path,
            ],
            capture_output=True,
            text=True,
            timeout=FFMPEG_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as e:
        raise ValueError("Audio extraction is unavailable — ffmpeg is not installed on this server.") from e
    except subprocess.TimeoutExpired as e:
        raise ValueError("Audio extraction timed out — the video may be too long or damaged.") from e
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        hint = f": {detail[0]}" if detail else ""
        # ffmpeg prints "matches no streams" style errors when the
        # video has no audio track at all.
        if "audio" in (proc.stderr or "").lower() or "stream" in (proc.stderr or "").lower():
            raise ValueError(f"This video has no audio track to transcribe{hint}.")
        raise ValueError(f"Could not pull the audio out of this video{hint}.")
    if not os.path.exists(dest_path) or os.path.getsize(dest_path) == 0:
        raise ValueError("This video has no audio track to transcribe.")
    return dest_path


def audio_duration(wav_path: str) -> float:
    """Duration in seconds of a WAV file, via ffprobe. Raises
    ValueError when it cannot be read."""
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "csv=p=0",
                wav_path,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except FileNotFoundError as e:
        raise ValueError("Audio checking is unavailable — ffprobe is not installed on this server.") from e
    if proc.returncode != 0:
        raise ValueError("Could not read the extracted audio — it may be damaged.")
    try:
        return float((proc.stdout or "0").strip())
    except ValueError as e:
        raise ValueError("Could not read the extracted audio — it may be damaged.") from e
