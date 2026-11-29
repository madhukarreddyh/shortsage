"""XML export — a project's rendered clips as a Final Cut Pro XML
timeline (spec: docs/xml-export-spec.md).

Format: FCPXML 1.11, the one timeline format Final Cut Pro,
DaVinci Resolve, and Premiere Pro all import. One <asset> per
rendered clip, one <asset-clip> per clip in the <spine>, back to
back from 0s, each using the full rendered clip file. Transcript
segments travel as native FCPXML <caption> elements anchored to
their clip.

Everything in the file comes from the project's real records:
clip order, titles, durations, and caption text. Nothing is
invented — a clip whose file is gone is skipped, and a project
with no rendered clips raises ValueError instead of an empty
timeline. Media is referenced by file name (the same names the
"Download all clips (ZIP)" uses), never by a path on this server,
so the editor finds the files next to the .fcpxml.
"""
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from fractions import Fraction

from . import analysis as analysis_mod
from . import projects as projects_mod
from . import render as render_mod

FCPXML_VERSION = "1.11"
FFPROBE_TIMEOUT_SECONDS = 60


def _safe_name(title: str, fallback: str) -> str:
    """File-safe name for download and ZIP entry names."""
    name = re.sub(r'[\\/:*?"<>|]+', " ", (title or "").strip()) or fallback
    name = re.sub(r"\s+", " ", name).strip()
    return name[:80] or fallback


def clip_entry_name(index: int, clip: dict) -> str:
    """The file name a clip gets in the download ZIP and in the
    XML's media references — one rule, used by both, so they can
    never drift apart."""
    return f"{index:02d} - {_safe_name(clip.get('title') or clip.get('id'), f'clip-{index}')}.mp4"


def _clean_text(text: str) -> str:
    """Strip control characters XML cannot hold (keeps tab/newline)."""
    return "".join(ch for ch in (text or "") if ch in ("\t", "\n", "\r") or ord(ch) >= 0x20)


def _parse_fps(raw: object) -> Fraction:
    """ffprobe avg_frame_rate ("30000/1001") as a Fraction; 25 fps
    when the probe gives nothing usable."""
    try:
        if isinstance(raw, str) and "/" in raw:
            num, den = raw.split("/", 1)
            fps = Fraction(int(num), int(den))
        else:
            fps = Fraction(str(raw))
        if fps <= 0 or fps > 240:
            return Fraction(25, 1)
        return fps
    except (ValueError, ZeroDivisionError):
        return Fraction(25, 1)


def _fmt_rational(value: Fraction) -> str:
    """A Fraction of seconds as FCPXML writes it: "23s", "720/25s"."""
    if value.denominator == 1:
        return f"{value.numerator}s"
    return f"{value.numerator}/{value.denominator}s"


def _fmt_time(seconds: float, fps: Fraction) -> str:
    """Seconds snapped to the nearest frame, as a rational time."""
    frames = max(0, round(float(seconds) * fps))
    return _fmt_rational(Fraction(frames, 1) / fps)


def _frame_duration(fps: Fraction) -> str:
    """One frame at this rate, e.g. "1/25s", "1001/30000s"."""
    return _fmt_rational(Fraction(1, 1) / fps)


def _probe_clip(path) -> dict:
    """ffprobe one rendered clip: duration, dimensions, frame rate,
    audio presence/rate/channels. Raises ValueError with a
    plain-words message when the file is not a readable video."""
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=FFPROBE_TIMEOUT_SECONDS)
    except FileNotFoundError as e:
        raise ValueError("Video checking is unavailable — ffprobe is not installed on this server.") from e
    except subprocess.TimeoutExpired as e:
        raise ValueError("Video checking timed out — the file may be too large or damaged.") from e
    if proc.returncode != 0:
        raise ValueError("This clip file is not a readable video.")
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError as e:
        raise ValueError("Could not read this clip's details — the file may be damaged.") from e
    video = next((s for s in data.get("streams", [])
                  if s.get("codec_type") == "video"), None)
    if video is None:
        raise ValueError("This clip file has no video stream.")
    audio = next((s for s in data.get("streams", [])
                  if s.get("codec_type") == "audio"), None)
    try:
        duration = float((data.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    return {
        "duration_sec": round(duration, 3),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "fps": _parse_fps(video.get("avg_frame_rate")),
        "has_audio": audio is not None,
        "audio_rate": int(audio.get("sample_rate") or 0) if audio else 0,
        "audio_channels": int(audio.get("channels") or 0) if audio else 0,
    }


_AUDIO_RATES = {32000: "32k", 44100: "44.1k", 48000: "48k",
                88200: "88.2k", 96000: "96k", 176400: "176.4k",
                192000: "192k"}


def _caption_role(language: str) -> str:
    """FCPXML caption role for a language code, e.g.
    "iTT?captionFormat=ITT.te". Unknown language: plain iTT."""
    code = re.sub(r"[^a-z0-9-]", "", (language or "").strip().lower().replace("_", "-"))
    if not code:
        return "iTT?captionFormat=ITT"
    return f"iTT?captionFormat=ITT.{code}"


def build_timeline_xml(project_name: str, entries: list[dict],
                       caption_language: str = "") -> str:
    """Build the FCPXML document for prepared entries. Each entry:
    {title, filename, duration_sec, width, height, fps (Fraction),
    has_audio, audio_rate, audio_channels, captions: [{start, end,
    text}] (clip-relative)}. Pure function — no disk, no network.
    Raises ValueError when there is nothing to put on the timeline.
    """
    entries = [e for e in entries if float(e.get("duration_sec") or 0) > 0]
    if not entries:
        raise ValueError("Nothing to export yet — no clips have rendered for this project.")
    fps = entries[0]["fps"]
    width = int(entries[0].get("width") or 0)
    height = int(entries[0].get("height") or 0)
    if width <= 0 or height <= 0:
        raise ValueError("Could not read this clip's size — the file may be damaged.")
    audio_rate = _AUDIO_RATES.get(int(entries[0].get("audio_rate") or 0))
    audio_layout = "stereo" if int(entries[0].get("audio_channels") or 0) >= 2 else "mono"
    role = _caption_role(caption_language)
    name = _clean_text(project_name).strip() or "ShortSage project"

    root = ET.Element("fcpxml", {"version": FCPXML_VERSION})
    resources = ET.SubElement(root, "resources")
    ET.SubElement(resources, "format", {
        "id": "r1", "name": f"FFVideoFormat{width}x{height}",
        "frameDuration": _frame_duration(fps),
        "width": str(width), "height": str(height),
        "colorSpace": "1-1-1 (Rec. 709)",
    })
    for i, entry in enumerate(entries, start=2):
        asset = ET.SubElement(resources, "asset", {
            "id": f"r{i}",
            "name": _clean_text(entry.get("title") or f"Clip {i - 1}"),
            "uid": f"shortsage-{entry.get('clip_id') or i}",
            "start": "0s",
            "duration": _fmt_time(entry["duration_sec"], fps),
            "hasVideo": "1",
            "hasAudio": "1" if entry.get("has_audio") else "0",
        })
        if entry.get("has_audio"):
            asset.set("audioSources", "1")
            asset.set("audioChannels", str(int(entry.get("audio_channels") or 2)))
            if audio_rate:
                asset.set("audioRate", audio_rate)
        ET.SubElement(asset, "media-rep", {
            "kind": "original-media", "src": entry["filename"],
        })

    library = ET.SubElement(root, "library")
    event = ET.SubElement(library, "event", {"name": name})
    project = ET.SubElement(event, "project", {"name": name})
    total = sum(Fraction(max(0, round(float(e["duration_sec"]) * fps)), 1) / fps
                for e in entries)
    sequence = ET.SubElement(project, "sequence", {
        "format": "r1", "duration": _fmt_rational(total),
        "tcStart": "0s", "tcFormat": "NDF",
        "audioLayout": audio_layout,
    })
    if audio_rate:
        sequence.set("audioRate", audio_rate)
    note = ET.SubElement(sequence, "note")
    note.text = ("Exported from ShortSage. Put this file in the same folder "
                 "as the downloaded clip files so the editor can find them.")
    spine = ET.SubElement(sequence, "spine")

    style_no = 0
    offset_frames = 0
    for i, entry in enumerate(entries, start=2):
        dur_frames = max(1, round(float(entry["duration_sec"]) * fps))
        clip_el = ET.SubElement(spine, "asset-clip", {
            "ref": f"r{i}",
            "offset": _fmt_rational(Fraction(offset_frames, 1) / fps),
            "name": _clean_text(entry.get("title") or f"Clip {i - 1}"),
            "start": "0s",
            "duration": _fmt_time(entry["duration_sec"], fps),
            "tcFormat": "NDF",
        })
        if entry.get("has_audio"):
            clip_el.set("audioRole", "dialogue")
        for cue in entry.get("captions") or []:
            cs = max(0.0, float(cue.get("start") or 0))
            ce = min(float(entry["duration_sec"]), float(cue.get("end") or 0))
            start_frame = round(cs * fps)
            end_frame = round(ce * fps)
            if end_frame - start_frame < 1:
                continue
            text = _clean_text(cue.get("text") or "").strip()
            if not text:
                continue
            style_no += 1
            cap = ET.SubElement(clip_el, "caption", {
                "lane": "1",
                "offset": _fmt_rational(Fraction(start_frame, 1) / fps),
                "duration": _fmt_rational(Fraction(end_frame - start_frame, 1) / fps),
                "name": text[:60],
                "role": role,
            })
            text_el = ET.SubElement(cap, "text", {"placement": "bottom"})
            ET.SubElement(text_el, "text-style", {"ref": f"ts{style_no}"}).text = text
            style_def = ET.SubElement(cap, "text-style-def", {"id": f"ts{style_no}"})
            ET.SubElement(style_def, "text-style", {
                "font": "Helvetica", "fontSize": "36",
                "fontColor": "1 1 1 1",
            })
        offset_frames += dur_frames

    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            "<!DOCTYPE fcpxml>\n" + body)


def export_project_xml(project_id: str) -> dict:
    """Build the timeline XML for a project's rendered clips.
    Returns {xml, filename, clips, duration_sec, entry_names}.
    Raises ValueError (422) when the project is missing or nothing
    has rendered yet."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError(f"Project not found: {project_id}.")
    clips = [c for c in render_mod.list_clips(project_id)
             if (c.get("status") or "") == "done"]
    analysis = analysis_mod.load_analysis(project_id) or {}
    segments = analysis.get("segments") or []
    entries = []
    for i, clip in enumerate(clips, start=1):
        path = render_mod.CLIPS_DIR / project_id / f"{clip.get('id')}.mp4"
        if not path.is_file():
            continue
        try:
            probe = _probe_clip(path)
        except ValueError:
            continue
        if probe["duration_sec"] <= 0 or probe["width"] <= 0 or probe["height"] <= 0:
            continue
        cues = render_mod.clip_segments(
            segments, float(clip.get("start") or 0), float(clip.get("end") or 0))
        entries.append({
            "clip_id": clip.get("id"),
            "title": clip.get("title") or clip.get("id"),
            "filename": clip_entry_name(i, clip),
            "duration_sec": probe["duration_sec"],
            "width": probe["width"],
            "height": probe["height"],
            "fps": probe["fps"],
            "has_audio": probe["has_audio"],
            "audio_rate": probe["audio_rate"],
            "audio_channels": probe["audio_channels"],
            "captions": cues,
        })
    xml = build_timeline_xml(
        project.get("name") or project_id, entries,
        caption_language=str(analysis.get("language") or ""))
    filename = f"{_safe_name(project.get('name') or project_id, 'shortsage-project')}.fcpxml"
    return {
        "xml": xml,
        "filename": filename,
        "clips": len(entries),
        "duration_sec": round(sum(e["duration_sec"] for e in entries), 3),
        "entry_names": [e["filename"] for e in entries],
    }
