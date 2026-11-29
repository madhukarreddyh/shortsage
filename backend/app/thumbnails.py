"""Clip thumbnails for ShortSage.

One small still image per rendered clip (and per combined video), taken
from the video itself — a real frame, never a placeholder. The thumbnail
is a frame of the rendered clip file, so anything burned into the clip
(the Free-plan watermark, captions, motion graphics) appears in the
thumbnail exactly as it appears in the clip; nothing is added or
stripped here, and the watermark rules are untouched.

Generation is server-side only and costs no processing minutes: a
thumbnail is a by-product of an already-rendered clip, like the SRT
download. Thumbnails are cached on disk under ``data/thumbnails/`` and
regenerated only when the source clip file changes (its size or
modification time, recorded in a small sidecar file next to the image).
Access is enforced by the callers — the endpoints use the same
``_clip_or_404`` / ``_check_project_access`` gates as the clip
download, so a thumbnail is only ever served to someone who may see
the clip (workspace member rules included).

Size: 360 px wide, height following the clip's aspect (640 px tall for
a 9:16 vertical clip), JPEG quality ``-q:v 3`` (about 85). 360 px is
crisp at 2x on the surfaces that show thumbnails (clip cards render
~112–176 px wide) and keeps each file around 15–30 KB. The frame is
taken at the clip's midpoint, which avoids black leader frames at 0s
and end cards.
"""

import json
import os
import subprocess
import threading
from pathlib import Path

from . import media as media_mod

DATA_DIR = Path(os.environ["SHORTSAGE_DATA_DIR"]) if os.environ.get("SHORTSAGE_DATA_DIR") else Path(__file__).resolve().parent.parent / "data"
THUMBNAILS_DIR = DATA_DIR / "thumbnails"
# Rendered clips live here (see render.py CLIPS_DIR); combined videos
# are stored in the same per-project directory (see combine.py).
CLIPS_DIR = DATA_DIR / "clips"

THUMB_WIDTH = 360
JPEG_QUALITY = 3  # ffmpeg -q:v for mjpeg: 2-5, lower is better; 3 is ~85.
FFMPEG_TIMEOUT_SECONDS = 60

# One lock for the whole module: thumbnail generation is fast (a
# single frame) and the lock keeps two simultaneous requests for the
# same clip from rendering the same file twice.
_LOCK = threading.Lock()


def thumbnail_path(project_id: str, media_id: str) -> Path:
    """Where the cached thumbnail for one clip / combined video lives."""
    return THUMBNAILS_DIR / project_id / f"{media_id}.jpg"


def _sidecar_path(project_id: str, media_id: str) -> Path:
    return THUMBNAILS_DIR / project_id / f"{media_id}.json"


def _fingerprint(src: Path) -> dict:
    """What identifies the source file version a thumbnail was made from."""
    st = src.stat()
    return {"src_mtime_ns": st.st_mtime_ns, "src_size": st.st_size}


def frame_time_seconds(src: Path) -> float:
    """The moment to grab: the clip's midpoint, never the very start
    (black leader) and never the very end. Short clips clamp to 0.1s."""
    try:
        duration = float(media_mod.probe_video(str(src)).get("duration_sec") or 0)
    except ValueError:
        duration = 0.0
    if duration <= 0:
        return 0.1
    return max(0.1, duration / 2)


def generate_thumbnail(src: Path, dst: Path, at_seconds: float) -> None:
    """Grab one frame from ``src`` at ``at_seconds`` and write it as a
    JPEG to ``dst`` (atomic: temp file + rename, so a concurrent reader
    never sees a half-written image). Raises RuntimeError when ffmpeg
    cannot make the image."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp.jpg")
    proc = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-ss", str(at_seconds), "-i", str(src),
            "-frames:v", "1",
            "-vf", f"scale={THUMB_WIDTH}:-2",
            "-q:v", str(JPEG_QUALITY),
            str(tmp),
        ],
        capture_output=True,
        text=True,
        timeout=FFMPEG_TIMEOUT_SECONDS,
    )
    if proc.returncode != 0 or not tmp.is_file():
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        detail = (proc.stderr or "").strip().splitlines()
        hint = f": {detail[0]}" if detail else ""
        raise RuntimeError(f"Could not make a thumbnail from this video{hint}.")
    os.replace(tmp, dst)


def thumbnail_for_source(project_id: str, media_id: str, src: Path) -> Path:
    """The cached thumbnail for one rendered file, generating it when
    it is missing or the source has changed since it was made.
    Raises FileNotFoundError when the source file is gone."""
    if not src.is_file():
        raise FileNotFoundError(f"Rendered file not found on this server: {src.name}.")
    dst = thumbnail_path(project_id, media_id)
    sidecar = _sidecar_path(project_id, media_id)
    with _LOCK:
        if dst.is_file() and sidecar.is_file():
            try:
                saved = json.loads(sidecar.read_text(encoding="utf-8"))
                fp = _fingerprint(src)
                # The sidecar also records at_seconds — compare only
                # the fingerprint fields, not the whole dict.
                if (saved.get("src_mtime_ns") == fp["src_mtime_ns"]
                        and saved.get("src_size") == fp["src_size"]):
                    return dst
            except (ValueError, OSError):
                pass  # Corrupt sidecar: regenerate below.
        at_seconds = frame_time_seconds(src)
        generate_thumbnail(src, dst, at_seconds)
        tmp_sidecar = sidecar.with_suffix(".tmp.json")
        tmp_sidecar.write_text(
            json.dumps({**_fingerprint(src), "at_seconds": at_seconds}),
            encoding="utf-8",
        )
        os.replace(tmp_sidecar, sidecar)
        return dst


def thumbnail_for_clip(project_id: str, clip_id: str) -> Path:
    """Thumbnail for one rendered clip. Raises FileNotFoundError when
    the clip file is gone."""
    return thumbnail_for_source(project_id, clip_id, CLIPS_DIR / project_id / f"{clip_id}.mp4")


def thumbnail_for_combined(project_id: str, combined_id: str) -> Path:
    """Thumbnail for one combined video. Raises FileNotFoundError when
    the combined file is gone."""
    return thumbnail_for_source(project_id, combined_id, CLIPS_DIR / project_id / f"{combined_id}.mp4")
