"""Speech enhancement: one-click clearer speech for rendered clips
and whole videos.

The user hears the difference before they commit: every step reports
measured numbers, never a feeling. See docs/speech-enhancement-spec.md.

How it works (all FFmpeg + numpy, no new provider or AI call):
- Measure first: loudness via the FFmpeg loudnorm measure pass
  (EBU R128), noise floor / speech level from the decoded PCM
  (100 ms windows; noise = 10th percentile of window RMS, speech =
  90th percentile).
- Decide from the measurement: reduce background noise only when
  the noise floor is above -50 dBFS (afftdn with `nf` set a few dB
  above the MEASURED noise floor — the default nf=-50 does nothing
  for -26 dBFS noise, measured 2026-11-26); even out loudness only
  when it is more than 1 LU from the -16 LUFS target (dual-pass
  loudnorm, linear gain only, no pumping). A gentle 80 Hz high-pass
  runs in both cases.
- Enhance audio-only: the video stream is copied untouched, so
  duration, resolution, burned-in captions and SRT timings never
  change.

Like a clean / auto-edit, enhancement never re-transcribes and never
charges processing minutes (the minutes were charged once, at
analyze); a render-safety claim is taken first (see main.py).

Two surfaces share this core:
- Per clip: the enhanced clip is a NEW clip record (like a clean);
  the original stays untouched and "Undo" deletes the enhanced copy.
- Per project: one enhanced master per project (like auto-edit);
  the user previews it, then keeps it or discards it. Accepting
  keeps the enhanced version — it does NOT replace the project
  source and does NOT change existing clips or the analysis.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
import wave
from pathlib import Path

import numpy as np

from . import analysis as analysis_mod
from . import audio as audio_mod
from . import captions as captions_mod
from . import projects as projects_mod
from . import render as render_mod
from .queue import enqueue
from . import progress as progress_mod

# --- tuning (calibrated on this VM, 2026-11-26 — see the spec) ---------
TARGET_LUFS = -16.0
TARGET_TP = -1.5
TARGET_LRA = 11.0
# Below this noise floor the audio counts as already quiet: no denoise.
QUIET_NOISE_DBFS = -50.0
# Never push the noise floor below this (avoids over-processing).
MIN_NOISE_DBFS = -60.0
# Loudness within this of the target counts as already even.
LOUDNESS_TOLERANCE_LU = 1.0
# Denoise only when the noise estimate is trustworthy: the quietest
# parts must sit clearly below the speech (otherwise there are no
# quiet stretches to measure the background from).
MIN_SNR_FOR_DENOISE_DB = 6.0
# Nothing audible below this: the file is silent.
SILENCE_MAX_DBFS = -60.0
# How much noise reduction to apply, at most.
MAX_NR_DB = 20.0
# Output validation: same tolerance as the clean / auto-edit paths.
DURATION_TOLERANCE_SEC = 0.75

ALREADY_CLEAR_MSG = (
    "This audio is already clear — background noise is very low and "
    "the loudness is already even, so enhancement would change nothing.")
NO_AUDIO_MSG = "This clip has no audio track to enhance."
NO_SPEECH_MSG = "There is no audible speech in this audio to enhance."


# --- measurement -----------------------------------------------------------

_LOUDNORM_JSON_RE = re.compile(r"\{[^}]*\"input_i\"[^}]*\}")


def _loudnorm_measure(path: str) -> dict:
    """EBU R128 measurement pass. Returns {input_i, input_tp,
    input_lra, input_thresh, target_offset} as floats (may be -inf
    for silent audio). Raises ValueError when FFmpeg cannot read
    the file."""
    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", str(path),
             "-af", f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}:print_format=json",
             "-f", "null", "-"],
            capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired as e:
        raise ValueError("Audio measurement timed out — the file is too long to scan.") from e
    except FileNotFoundError as e:
        raise ValueError("FFmpeg is not available on this server.") from e
    m = _LOUDNORM_JSON_RE.search(proc.stderr or "")
    if not m:
        raise ValueError("Could not measure this audio — it may be damaged.")
    raw = json.loads(m.group(0))
    try:
        return {k: float(raw[k]) for k in
                ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError("Could not measure this audio — it may be damaged.") from e


def _window_levels(wav_path: str, win_sec: float = 0.1) -> tuple[float, float, float]:
    """(noise_dbfs, speech_dbfs, max_dbfs) from a 16 kHz mono WAV:
    100 ms window RMS; noise = 10th percentile, speech = 90th
    percentile, max = loudest window. Exact-zero windows count as
    digital silence (dBFS floor -240)."""
    with wave.open(wav_path, "rb") as w:
        sr = w.getframerate()
        n = w.getnframes()
        pcm = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float64) / 32768.0
    if len(pcm) == 0 or sr <= 0:
        raise ValueError("Could not measure this audio — it may be damaged.")
    win = max(1, int(win_sec * sr))
    count = len(pcm) // win
    if count == 0:
        raise ValueError("Could not measure this audio — it is too short.")
    trimmed = pcm[:count * win].reshape(count, win)
    rms = np.sqrt(np.mean(trimmed ** 2, axis=1))
    db = 20.0 * np.log10(rms + 1e-12)
    noise = round(float(np.percentile(db, 10)), 2)
    speech = round(float(np.percentile(db, 90)), 2)
    peak = round(float(np.max(db)), 2)
    return noise, speech, peak


def measure_audio(path: str) -> dict:
    """Measure one video/audio file. Returns the full measurement
    dict (all dB/LUFS values rounded to 1 decimal for display).
    Raises ValueError on no audio, silence, or an unreadable file."""
    probe = render_mod._ffprobe(str(path))
    if not render_mod._has_audio(probe):
        raise ValueError(NO_AUDIO_MSG)
    duration = float(probe.get("format", {}).get("duration") or 0)
    if duration <= 0:
        raise ValueError("This audio has no duration to enhance.")
    loud = _loudnorm_measure(str(path))
    wav_path = None
    try:
        fd, wav_path = tempfile.mkstemp(prefix="shortsage-enh-measure-", suffix=".wav")
        os.close(fd)
        audio_mod.extract_audio(str(path), wav_path)
        noise, speech, peak = _window_levels(wav_path)
    finally:
        if wav_path:
            try:
                os.remove(wav_path)
            except OSError:
                pass
    if peak < SILENCE_MAX_DBFS:
        raise ValueError(NO_SPEECH_MSG)
    snr = round(speech - noise, 2)
    return {
        "duration_seconds": round(duration, 3),
        "loudness_lufs": round(loud["input_i"], 1),
        "true_peak_db": round(loud["input_tp"], 1),
        "loudness_range": round(loud["input_lra"], 1),
        "noise_dbfs": noise,
        "speech_dbfs": speech,
        "snr_db": snr,
        # Internal (not part of the public shape): the loudnorm
        # measured values the enhance pass needs.
        "_loudnorm": loud,
    }


def public_measurement(measurement: dict) -> dict:
    """The measurement without its internal loudnorm values."""
    return {k: v for k, v in measurement.items() if not k.startswith("_")}


# --- plan ------------------------------------------------------------------

def decide_plan(measurement: dict) -> dict:
    """What the enhancement will do, decided from the measurement.
    Returns {denoise, normalize, afftdn_nr, afftdn_nf, message,
    warnings, nothing_to_do}. Never raises on a valid measurement."""
    noise = float(measurement["noise_dbfs"])
    speech = float(measurement["speech_dbfs"])
    snr = float(measurement["snr_db"])
    loudness = float(measurement["loudness_lufs"])
    denoise = False
    afftdn_nr = 0.0
    afftdn_nf = None
    warnings: list[str] = []
    if noise > QUIET_NOISE_DBFS and snr >= MIN_SNR_FOR_DENOISE_DB:
        denoise = True
        # nf sits ABOVE the measured noise (content below nf counts
        # as noise) but never above speech minus 6 dB, so quiet
        # speech is never eaten. nr is capped so the floor never
        # goes below -60 dBFS.
        afftdn_nf = round(min(noise + 6.0, speech - 6.0), 1)
        afftdn_nr = round(min(MAX_NR_DB, noise - MIN_NOISE_DBFS), 1)
        if afftdn_nr < 5.0:
            afftdn_nr = 5.0
    elif noise > QUIET_NOISE_DBFS:
        warnings.append(
            "No quiet stretches to measure background noise from, so "
            "only the loudness will be evened out — the noise level "
            "sits too close to the speech to remove it safely.")
    normalize = abs(loudness - TARGET_LUFS) > LOUDNESS_TOLERANCE_LU
    nothing_to_do = not denoise and not normalize
    if nothing_to_do:
        message = ALREADY_CLEAR_MSG
    else:
        parts = []
        if denoise:
            parts.append("background noise will be reduced")
        if normalize:
            parts.append(f"loudness will be evened out toward {TARGET_LUFS:.0f} LUFS")
        if not denoise:
            parts.append("there is no background noise to remove")
        if not normalize:
            parts.append("the loudness is already even")
        message = "Enhancement will run: " + "; ".join(parts) + "."
    estimate = None
    if denoise:
        estimate = round(max(MIN_NOISE_DBFS, noise - afftdn_nr), 1)
    return {
        "denoise": denoise,
        "normalize": normalize,
        "afftdn_nr": afftdn_nr,
        "afftdn_nf": afftdn_nf,
        "noise_after_dbfs_estimate": estimate,
        "message": message,
        "warnings": warnings,
        "nothing_to_do": nothing_to_do,
    }


# --- FFmpeg: build the enhanced file ---------------------------------------

def _loudnorm_filter(loud: dict) -> str:
    """Single-pass loudnorm filter with measured values (linear gain)."""
    return (
        f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}"
        f":measured_I={loud['input_i']}:measured_TP={loud['input_tp']}"
        f":measured_LRA={loud['input_lra']}:measured_thresh={loud['input_thresh']}"
        f":offset={loud['target_offset']}:linear=true")


def _run_ffmpeg(cmd: list, timeout: int) -> None:
    """Run ffmpeg; timeout is the user's words, failure is FFmpeg's."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise ValueError("Enhancement timed out — the clip is too long to enhance.") from e
    if proc.returncode != 0:
        detail = render_mod._ffmpeg_error_summary(proc.stderr or "")
        raise RuntimeError(f"Enhancement failed in FFmpeg. Detail: {detail}")


def enhance_video_file(input_path: str, output_path: str, plan: dict,
                       measurement: dict, timeout: int = 600) -> dict:
    """Audio-only enhancement: video stream copied untouched, audio
    re-encoded. Raises ValueError/RuntimeError on any failure.
    Returns ffprobe facts for the output."""
    if plan.get("nothing_to_do"):
        raise ValueError(ALREADY_CLEAR_MSG)
    probe = render_mod._ffprobe(str(input_path))
    if not render_mod._has_audio(probe):
        raise ValueError(NO_AUDIO_MSG)
    if render_mod._video_stream(probe) is None:
        raise ValueError("This file has no video track to enhance.")
    denoise = bool(plan.get("denoise"))
    normalize = bool(plan.get("normalize"))
    if denoise and normalize:
        # Two stages. Denoising removes the noise floor, which changes
        # the loudness — so the loudnorm gain must be measured on the
        # DENOISED audio, not the original. Measuring on the original
        # left the result ~1.5 LU below the -16 LUFS target.
        tmp_wav = f"{output_path}.denoised.wav"
        try:
            _run_ffmpeg(
                ["ffmpeg", "-hide_banner", "-y", "-i", str(input_path),
                 "-vn", "-af", "highpass=f=80"
                 f",afftdn=nr={plan['afftdn_nr']:.0f}:nf={plan['afftdn_nf']:.1f}",
                 "-c:a", "pcm_s16le", tmp_wav],
                timeout)
            loud = _loudnorm_measure(tmp_wav)
            _run_ffmpeg(
                ["ffmpeg", "-hide_banner", "-y", "-i", str(input_path),
                 "-i", tmp_wav, "-map", "0:v", "-map", "1:a",
                 "-af", _loudnorm_filter(loud),
                 "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
                 str(output_path)],
                timeout)
        finally:
            try:
                os.unlink(tmp_wav)
            except OSError:
                pass
    else:
        chain = ["highpass=f=80"]
        if denoise:
            chain.append(f"afftdn=nr={plan['afftdn_nr']:.0f}:nf={plan['afftdn_nf']:.1f}")
        if normalize:
            chain.append(_loudnorm_filter(measurement["_loudnorm"]))
        _run_ffmpeg(
            ["ffmpeg", "-hide_banner", "-y", "-i", str(input_path),
             "-map", "0:v", "-map", "0:a",
             "-c:v", "copy",
             "-af", ",".join(chain),
             "-c:a", "aac", "-b:a", "128k", str(output_path)],
            timeout)
    facts = render_mod._ffprobe(str(output_path))
    vstream = render_mod._video_stream(facts)
    if vstream is None:
        raise RuntimeError("Enhanced clip has no video stream.")
    if not render_mod._has_audio(facts):
        raise RuntimeError("Enhanced clip has no audio stream.")
    duration = float(facts.get("format", {}).get("duration") or 0)
    if duration <= 0:
        raise RuntimeError("Enhanced clip has no duration.")
    if abs(duration - float(measurement["duration_seconds"])) > DURATION_TOLERANCE_SEC:
        raise RuntimeError(
            f"Enhanced clip is {duration:.1f}s but "
            f"{measurement['duration_seconds']:.1f}s was expected — validation failed.")
    return {
        "width": int(vstream.get("width") or 0),
        "height": int(vstream.get("height") or 0),
        "duration_sec": round(duration, 3),
        "has_audio": True,
        "size_bytes": os.path.getsize(output_path),
    }


# --- clip-level --------------------------------------------------------------

def _clip_path(project_id: str, clip_id: str) -> Path:
    return render_mod.CLIPS_DIR / project_id / f"{clip_id}.mp4"


def _load_clip_context(project_id: str, clip_id: str) -> tuple[dict, dict]:
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError(f"Project not found: {project_id}.")
    clips = render_mod._load_clips(project_id)
    clip = next((c for c in clips if c.get("id") == clip_id), None)
    if clip is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a finished clip can be enhanced.")
    if clip.get("enhanced"):
        raise ValueError("This clip is already enhanced — undo it to enhance again from the original.")
    return project, clip


def preview_enhance_clip(project_id: str, clip_id: str) -> dict:
    """Measure the rendered clip and say what enhancement would do.
    No file, no minutes. Raises ValueError on bad input."""
    _project, clip = _load_clip_context(project_id, clip_id)
    path = _clip_path(project_id, clip_id)
    if not path.is_file():
        raise ValueError("This clip's video file is gone — render it again.")
    measurement = measure_audio(str(path))
    plan = decide_plan(measurement)
    return {
        "clip_id": clip_id,
        "project_id": project_id,
        "language": str((analysis_mod.load_analysis(project_id) or {}).get("language")
                        or clip.get("caption_code") or "en").lower(),
        **public_measurement(measurement),
        **{k: v for k, v in plan.items()},
    }


def trigger_enhance_clip(clip_id: str, user_email: str | None) -> dict:
    """Queue an enhance job for one rendered clip. Returns
    {job, queue_position, clip} or raises ValueError (API: 422)."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a rendered clip can be enhanced — this one did not finish rendering.")
    if clip.get("enhanced"):
        raise ValueError("This clip is already enhanced — undo it to enhance again from the original.")
    # Fail fast when there is nothing to do: measure once here so
    # the user gets a plain 422 instead of a queued job that fails
    # in the worker (the worker re-measures anyway, and keeps its
    # own already-clear guard for races).
    path = _clip_path(project_id, clip_id)
    if not path.is_file():
        raise ValueError("This clip's video file is gone — render it again.")
    measurement = measure_audio(str(path))
    plan = decide_plan(measurement)
    if plan["nothing_to_do"]:
        raise ValueError(plan["message"])
    job = progress_mod.create_job(
        video_name=(clip.get("title") or clip_id),
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(clip.get("duration_sec") or 0),
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="enhance_clip",
    )
    progress_mod.JOBS[job["id"]]["enhance_clip"] = {
        "clip_id": clip_id,
        "project_id": project_id,
    }
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clip": clip}


def process_enhance_clip_job(job_id: str) -> None:
    """Queue-worker step: measure, enhance the audio, and save the
    enhanced clip as a NEW clip record. The original is never
    touched; on any failure the job fails honestly and no clip is
    created. No transcription is started anywhere in this path, and
    no minutes are charged."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("enhance_clip") or {}
    clip_id = spec.get("clip_id")
    project_id = spec.get("project_id")
    project = projects_mod.get_project(project_id) if project_id else None
    if project is None or not clip_id:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Enhancement stopped: project or clip not found.",
                                     error="Project or clip not found.")
        return
    try:
        _project, clip = _load_clip_context(project_id, clip_id)
        path = _clip_path(project_id, clip_id)
        if not path.is_file():
            raise ValueError("This clip's video file is gone — render it again.")
        measurement = measure_audio(str(path))
        plan = decide_plan(measurement)
    except ValueError as e:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"Enhancement stopped: {e}", error=str(e))
        return
    if plan["nothing_to_do"]:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=plan["message"], error="Nothing to improve.")
        return
    progress_mod.report_progress(job_id, "rendering", stage_fraction=0.2,
                                 message=f"Enhancing '{clip.get('title') or clip_id}' — "
                                         f"noise {measurement['noise_dbfs']:.1f} dBFS, "
                                         f"loudness {measurement['loudness_lufs']:.1f} LUFS.",
                                 current_clip=1, total_clips=1)
    out_dir = render_mod.CLIPS_DIR / project_id
    out_dir.mkdir(parents=True, exist_ok=True)
    new_id = f"clip_{uuid.uuid4().hex[:12]}"
    tmp_mp4 = str(out_dir / f"{new_id}.tmp.mp4")
    final_mp4 = str(out_dir / f"{new_id}.mp4")
    final_srt = str(out_dir / f"{new_id}.srt")
    src_srt = str(out_dir / f"{clip_id}.srt")
    enhance_started = time.monotonic()
    try:
        facts = enhance_video_file(str(path), tmp_mp4, plan, measurement)
        after = measure_audio(tmp_mp4)
    except Exception as e:  # noqa: BLE001 — a failed enhance must not touch the original
        try:
            os.remove(tmp_mp4)
        except OSError:
            pass
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Enhancement failed: {e}", error=str(e)[:300])
        return
    os.replace(tmp_mp4, final_mp4)
    # Timings never change (audio-only), so the original subtitles
    # still match exactly — copy them to the new clip.
    if os.path.exists(src_srt):
        try:
            import shutil
            shutil.copyfile(src_srt, final_srt)
        except OSError:
            pass
    try:
        from . import usage_limits as _usage_mod

        _usage_mod.record_render(
            job.get("user_email") or "", project_id, new_id,
            clip.get("title") or clip_id, time.monotonic() - enhance_started,
            kind="rerender")
    except Exception:  # noqa: BLE001 — render-time accounting never breaks an enhance
        pass
    new_clip = dict(clip)
    new_clip.update({
        "id": new_id,
        "status": "done",
        "duration_sec": facts["duration_sec"],
        "width": facts["width"],
        "height": facts["height"],
        "enhanced": True,
        # The new clip is its own file: it must NOT inherit the
        # original's download/subtitle URLs (they embed the original
        # clip id) or its size/render facts — the UI would otherwise
        # download the ORIGINAL video and subtitles for an enhanced clip.
        "video_url": f"/api/clips/{new_id}/download",
        "srt_url": f"/api/clips/{new_id}/srt",
        "size_bytes": facts.get("size_bytes", new_clip.get("size_bytes")),
        "has_audio": facts.get("has_audio", new_clip.get("has_audio")),
        "enhancement": {
            "noise_before_dbfs": measurement["noise_dbfs"],
            "noise_after_dbfs": after["noise_dbfs"],
            "loudness_before_lufs": measurement["loudness_lufs"],
            "loudness_after_lufs": after["loudness_lufs"],
            "snr_before_db": measurement["snr_db"],
            "snr_after_db": after["snr_db"],
            "denoise": bool(plan["denoise"]),
            "normalize": bool(plan["normalize"]),
            "original_clip_id": clip_id,
        },
    })
    clips = render_mod._load_clips(project_id)
    clips.append(new_clip)
    render_mod._save_clips(project_id, clips)
    progress_mod.JOBS[job_id]["enhance_clip"]["enhanced_clip_id"] = new_id
    progress_mod._save()
    bits = []
    if plan["denoise"]:
        bits.append(f"background noise {measurement['noise_dbfs']:.1f} → {after['noise_dbfs']:.1f} dBFS")
    if plan["normalize"]:
        bits.append(f"loudness {measurement['loudness_lufs']:.1f} → {after['loudness_lufs']:.1f} LUFS")
    msg = f"Enhanced '{clip.get('title') or clip_id}' — " + ", ".join(bits) + "."
    if plan["warnings"]:
        msg += " " + " ".join(plan["warnings"])
    progress_mod.mark_done(job_id, msg)


def undo_enhance_clip(enhanced_clip_id: str, user_email: str | None) -> dict:
    """Delete an enhanced clip and return its original. The original
    clip is never touched. Raises ValueError (API: 422/404)."""
    project_id, clip = render_mod.find_clip(enhanced_clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {enhanced_clip_id}.")
    enhancement = clip.get("enhancement") or {}
    original_id = enhancement.get("original_clip_id")
    if not clip.get("enhanced") or not original_id:
        raise ValueError("This clip is not an enhanced copy — there is nothing to undo.")
    clips = render_mod._load_clips(project_id)
    original = next((c for c in clips if c.get("id") == original_id), None)
    if original is None:
        raise ValueError("The original clip is gone — nothing to go back to.")
    out_dir = render_mod.CLIPS_DIR / project_id
    for suffix in (".mp4", ".srt", ".ass"):
        try:
            os.remove(out_dir / f"{enhanced_clip_id}{suffix}")
        except OSError:
            pass
    clips = [c for c in clips if c.get("id") != enhanced_clip_id]
    render_mod._save_clips(project_id, clips)
    return {"undone": True, "original_clip": original}


# --- project-level -----------------------------------------------------------

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_SPEECH_ENHANCEMENTS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "speech_enhancements.json"
FILES_DIR = DATA_DIR / "speech_enhancements"
_LOCK = threading.RLock()


def _video_path(project_id: str) -> Path:
    return FILES_DIR / f"{project_id}.mp4"


def _load_all() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save_all(records: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2)
    os.replace(tmp, STORE_PATH)


def get_enhancement(project_id: str) -> dict | None:
    """The project's current enhanced version, or None."""
    with _LOCK:
        return _load_all().get(project_id)


def _save_record(record: dict) -> dict:
    with _LOCK:
        records = _load_all()
        records[record["project_id"]] = record
        _save_all(records)
    return record


def _delete_files(project_id: str) -> None:
    try:
        os.remove(_video_path(project_id))
    except OSError:
        pass


def _delete_record(project_id: str) -> bool:
    with _LOCK:
        records = _load_all()
        if project_id not in records:
            return False
        del records[project_id]
        _save_all(records)
    _delete_files(project_id)
    return True


def record_view(record: dict) -> dict:
    """Public shape: stats + download URL. Never leaks a local file
    path."""
    pid = record["project_id"]
    return {
        "project_id": pid,
        "status": record.get("status") or "preview",
        "video_url": f"/api/projects/{pid}/enhance/video",
        "language": record.get("language") or "en",
        "duration_seconds": record.get("duration_seconds"),
        "noise_dbfs": record.get("noise_dbfs"),
        "noise_after_dbfs": record.get("noise_after_dbfs"),
        "speech_dbfs": record.get("speech_dbfs"),
        "snr_db": record.get("snr_db"),
        "snr_after_db": record.get("snr_after_db"),
        "loudness_lufs": record.get("loudness_lufs"),
        "loudness_after_lufs": record.get("loudness_after_lufs"),
        "true_peak_db": record.get("true_peak_db"),
        "denoise": bool(record.get("denoise")),
        "normalize": bool(record.get("normalize")),
        "message": record.get("message") or "",
        "warnings": record.get("warnings") or [],
        "caption_font_status": record.get("caption_font_status") or "",
        "caption_font_note": record.get("caption_font_note") or "",
        "created_at": record.get("created_at"),
    }


def _plan_project(project_id: str) -> dict:
    """Measure the whole source video and decide the plan. Needs a
    ready project with a local source; needs NO analysis (enhancement
    never reads the transcript). Raises ValueError on bad input."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError(f"Project not found: {project_id}.")
    duration = float(project.get("duration_sec") or 0)
    if duration <= 0:
        raise ValueError("This project has no duration yet — the video is still being prepared.")
    source_path = str(render_mod._source_path(project))
    measurement = measure_audio(source_path)
    plan = decide_plan(measurement)
    analysis = analysis_mod.load_analysis(project_id) or {}
    language = str(analysis.get("language") or "en").lower()
    font_status = ""
    font_note = ""
    if analysis:
        sample_text = " ".join(str(seg.get("text") or "") for seg in (analysis.get("segments") or []))[:500]
        font = captions_mod.resolve_caption_font(language, sample_text)
        font_status = font.get("status") or ""
        font_note = font.get("message") or ""
    return {
        "project_id": project_id,
        "language": language,
        **public_measurement(measurement),
        **{k: v for k, v in plan.items()},
        "caption_font_status": font_status,
        "caption_font_note": font_note,
        # Internal (not part of the public preview): the measurement
        # the worker re-uses for the enhance pass.
        "_measurement": measurement,
    }


def preview_enhance_project(project_id: str) -> dict:
    """Measure the whole video and say what enhancement would do.
    No file, no minutes. Raises ValueError on bad input."""
    plan = _plan_project(project_id)
    return {k: v for k, v in plan.items() if not k.startswith("_")}


def trigger_enhance_project(project_id: str, user_email: str | None) -> dict:
    """Queue an enhance job for a whole video. Returns
    {job, queue_position, enhancement} or raises ValueError
    (API: 422). Starting while a job is already running for this
    project returns the running job instead of a second one.
    Starting when an enhanced version already exists replaces it —
    the old file is deleted, so only one enhanced version exists
    per project."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError(f"Project not found: {project_id}.")
    # Fail fast when there is nothing to do: measure once here so
    # the user gets a plain 422 instead of a queued job that fails
    # in the worker (the worker re-measures anyway, and keeps its
    # own already-clear guard for races).
    plan = _plan_project(project_id)
    if plan["nothing_to_do"]:
        raise ValueError(plan["message"])
    for job in list(progress_mod.JOBS.values()):
        spec = (job or {}).get("enhance_project") or {}
        if (job.get("kind") == "enhance_project" and spec.get("project_id") == project_id
                and (job.get("status") or "") not in ("done", "failed", "cancelled")):
            return {"job": job, "queue_position": 0, "enhancement": None}
    # A fresh run replaces the previous enhanced version, if any.
    _delete_record(project_id)
    duration = float(project.get("duration_sec") or 0)
    job = progress_mod.create_job(
        video_name=f"Enhance speech: {project.get('name') or project_id}",
        user_email=user_email,
        project_id=project_id,
        duration_sec=duration,
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="enhance_project",
    )
    progress_mod.JOBS[job["id"]]["enhance_project"] = {
        "project_id": project_id,
    }
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "enhancement": None}


def process_enhance_project_job(job_id: str) -> None:
    """Queue-worker step: measure, enhance the whole video's audio,
    and save the enhanced master. The original is never touched; on
    any failure the job fails honestly and no record is created. No
    transcription is started anywhere in this path, and no minutes
    are charged."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("enhance_project") or {}
    project_id = spec.get("project_id")
    project = projects_mod.get_project(project_id) if project_id else None
    if project is None or not project_id:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Enhancement stopped: project not found.",
                                     error="Project not found.")
        return
    try:
        plan = _plan_project(project_id)
    except ValueError as e:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"Enhancement stopped: {e}", error=str(e))
        return
    if plan["nothing_to_do"]:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=plan["message"], error="Nothing to improve.")
        return
    measurement = plan["_measurement"]
    progress_mod.report_progress(job_id, "rendering", stage_fraction=0.2,
                                 message=f"Enhancing speech — noise "
                                         f"{measurement['noise_dbfs']:.1f} dBFS, loudness "
                                         f"{measurement['loudness_lufs']:.1f} LUFS.",
                                 current_clip=1, total_clips=1)
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = str(FILES_DIR / f"{project_id}.tmp.mp4")
    try:
        source_path = str(render_mod._source_path(project))
        enhance_video_file(source_path, tmp_mp4, plan, measurement, timeout=1800)
        after = measure_audio(tmp_mp4)
    except Exception as e:  # noqa: BLE001 — a failed enhance must not touch the original
        try:
            os.remove(tmp_mp4)
        except OSError:
            pass
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Enhancement failed: {e}", error=str(e)[:300])
        return
    os.replace(tmp_mp4, _video_path(project_id))
    record = {
        "project_id": project_id,
        "status": "preview",
        "language": plan["language"],
        "duration_seconds": measurement["duration_seconds"],
        "noise_dbfs": measurement["noise_dbfs"],
        "noise_after_dbfs": after["noise_dbfs"],
        "speech_dbfs": measurement["speech_dbfs"],
        "snr_db": measurement["snr_db"],
        "snr_after_db": after["snr_db"],
        "loudness_lufs": measurement["loudness_lufs"],
        "loudness_after_lufs": after["loudness_lufs"],
        "true_peak_db": measurement["true_peak_db"],
        "denoise": bool(plan["denoise"]),
        "normalize": bool(plan["normalize"]),
        "message": plan["message"],
        "warnings": plan["warnings"],
        "caption_font_status": plan["caption_font_status"],
        "caption_font_note": plan["caption_font_note"],
        "job_id": job_id,
        "created_at": int(time.time()),
    }
    _save_record(record)
    bits = []
    if plan["denoise"]:
        bits.append(f"background noise {measurement['noise_dbfs']:.1f} → {after['noise_dbfs']:.1f} dBFS")
    if plan["normalize"]:
        bits.append(f"loudness {measurement['loudness_lufs']:.1f} → {after['loudness_lufs']:.1f} LUFS")
    msg = "Enhanced version ready — " + ", ".join(bits) + ". Preview it, then keep it or discard it."
    if plan["warnings"]:
        msg += " " + " ".join(plan["warnings"])
    progress_mod.mark_done(job_id, msg)


def accept_enhancement(project_id: str, user_email: str | None) -> dict:
    """Keep the enhanced version: status "preview" -> "accepted".
    Raises ValueError (API: 422/404) when there is nothing to keep."""
    record = get_enhancement(project_id)
    if record is None:
        raise ValueError("There is no enhanced version for this project yet — run Enhance speech first.")
    if not _video_path(project_id).is_file():
        raise ValueError("The enhanced video file is gone — run Enhance speech again.")
    if record.get("status") == "accepted":
        return {"enhancement": record_view(record)}
    record["status"] = "accepted"
    _save_record(record)
    return {"enhancement": record_view(record)}


def discard_enhancement(project_id: str, user_email: str | None) -> dict:
    """Discard the enhanced version: delete the file and the record.
    The original video is never touched. Raises ValueError (API: 422)
    when there is nothing to discard."""
    if get_enhancement(project_id) is None:
        raise ValueError("There is no enhanced version for this project to discard.")
    _delete_record(project_id)
    return {"discarded": True}
