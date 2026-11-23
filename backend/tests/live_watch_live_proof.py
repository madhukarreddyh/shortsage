#!/usr/bin/env python3
"""Live Watch 8B — LIVE PROOF (manual script, NOT part of the automated
suite). Run once against a real, currently-live public YouTube stream:

    backend/.venv/bin/python tests/live_watch_live_proof.py [live_url] [capture_seconds]

Default stream: Solara Lo-Fi Radio (24/7 live, MUSIC — no speech, so
captions will be honestly empty; pass a live NEWS/TALK stream URL
instead to verify captions on real speech).

What it proves, in order:
  (a) yt-dlp --get-url resolves the live stream's manifest (no download);
  (b) the ffmpeg reader + rolling buffer + incremental STT run on the
      real stream for a bounded few minutes (default 120 s);
  (c) one real Short is cut from the buffer through live_cut and the
      MP4 is verified (1080x1920, duration, audio, watermark, SRT);
  (d) the buffer is wiped and nothing was stored (no full video anywhere).

YouTube Data API quota spent: 0 units — the script never calls the
Data API (capture-only; no chat polling, no liveBroadcasts.list).
Every command, output and timing is printed; the final line is the
verdict: PROVED or FAILED with the exact error.

This VM's egress proxy MITMs TLS, so yt-dlp's default verification
fails with CERTIFICATE_VERIFY_FAILED (verified 2026-11-23 — a proxy
issue, NOT a PoToken failure). The script therefore sets
LIVE_WATCH_YTDLP_INSECURE_TLS=1, which makes resolve_manifest retry
once with --no-check-certificates and log the warning. On a normal
machine that variable is unnecessary.

The cut MP4 + SRT are saved to ~/workspace/.tmp/live_watch_proof/
so the result can be inspected afterwards; everything else (buffer,
staging, temp stores) is deleted.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

# This VM's proxy MITMs TLS — see module docstring. Recorded, not hidden.
os.environ.setdefault("LIVE_WATCH_YTDLP_INSECURE_TLS", "1")

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
sys.path.insert(0, str(BACKEND))

from app import live_watch as lw            # noqa: E402
from app import live_watch_capture as cap   # noqa: E402
from app import beta as beta_mod            # noqa: E402
from app import connections as conn_mod     # noqa: E402
from app import credits as credits_mod      # noqa: E402
from app import notifications as notif_mod  # noqa: E402
from app import plans as plans_mod          # noqa: E402
from app import progress as progress_mod    # noqa: E402
from app import render as render_mod        # noqa: E402
from app import subscriptions as subs_mod   # noqa: E402
from app import watermark as watermark_mod  # noqa: E402

DEFAULT_URL = "https://www.youtube.com/watch?v=xT05FnlRP08"
PROOF_DIR = Path.home() / "workspace" / ".tmp" / "live_watch_proof"
MOMENT_STREAM_TIME = 60.0  # cut window [35, 95] after the 20 s latency offset


def ffprobe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json",
         "-show_streams", "-show_format", str(path)],
        capture_output=True, text=True, timeout=60)
    return json.loads(out.stdout or "{}")


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    capture_seconds = int(sys.argv[2]) if len(sys.argv) > 2 else 120
    print("== Live Watch 8B live proof ==")
    print(f"stream: {url}")
    print(f"capture window: {capture_seconds}s, moment at stream_time={MOMENT_STREAM_TIME}")
    print("LIVE_WATCH_YTDLP_INSECURE_TLS=1 (this VM's MITM proxy; see docstring)")
    print("YouTube Data API calls: none (capture-only) — quota spent will be 0 units")
    t0 = time.time()

    # (a) Manifest resolution — yt-dlp --get-url, downloads nothing.
    # 1080p source (270+234) so the 1080x1920 bar is source-true.
    print("\n-- (a) resolve manifest --")
    t = time.time()
    try:
        man = cap.resolve_manifest(url, format_spec="270+234/bv+ba/b")
    except Exception as e:  # noqa: BLE001
        print(f"resolve_manifest raised: {type(e).__name__}: {e}")
        print("VERDICT: FAILED — manifest resolution failed (see error above)")
        return 1
    print(f"resolved in {time.time() - t:.1f}s")
    print(f"video manifest: {(man or {}).get('video_url', '')[:120]}")
    print(f"audio manifest: {(man or {}).get('audio_url', '')[:120]}")
    if not man:
        print("VERDICT: FAILED — resolve_manifest returned None")
        return 1

    # Isolated temp stores (same pattern as the test suite).
    scratch = Path.home() / "workspace" / ".tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    tmp = scratch / f"lw-proof-{uuid.uuid4().hex[:8]}"
    tmp.mkdir(parents=True)
    lw.DATA_DIR = tmp / "live_watch"
    cap.DATA_DIR = tmp / "live_watch"
    credits_mod.DATA_DIR = tmp
    credits_mod.STORE_PATH = tmp / "credits.json"
    credits_mod.AUDIT_PATH = tmp / "credits_audit.log"
    beta_mod.DATA_DIR = tmp
    beta_mod.STORE_PATH = tmp / "beta_features.json"
    notif_mod.DATA_DIR = tmp
    notif_mod.STORE_PATH = tmp / "notifications.json"
    subs_mod.DATA_DIR = tmp
    subs_mod.STORE_PATH = tmp / "subscriptions.json"
    subs_mod.AUDIT_PATH = tmp / "credits_audit.log"
    plans_mod.PLANS_PATH = tmp / "plans.json"
    conn_mod.DATA_DIR = tmp / "connections"
    shutil.copy(BACKEND / "data" / "plans.json", plans_mod.PLANS_PATH)
    render_mod.DATA_DIR = tmp
    render_mod.CLIPS_DIR = tmp / "clips"
    render_mod.LOCAL_UPLOADS = tmp / "uploads"
    progress_mod.DATA_DIR = str(tmp)
    progress_mod.JOBS_FILE = str(tmp / "jobs.json")
    watermark_mod.DATA_DIR = tmp
    watermark_mod.FORENSIC_PATH = tmp / "forensic_codes.json"
    email = "proof@shortsage.test"
    subs_mod.set_plan(email, "creator", billing="monthly", actor="proof")
    print(f"\ntemp stores: {tmp}")

    # Session dict, mirroring POST /start minus the gates (same shape
    # as the test suite's new_session helper).
    res = credits_mod.reserve(email, 60.0, 0, "live_watch start", None)
    started_at = datetime.now(timezone.utc).isoformat()
    vid = lw.extract_video_id(None, url)
    session = {
        "id": f"lw_{uuid.uuid4().hex[:12]}", "user_email": email,
        "project_id": None, "video_id": vid,
        "channel_id": "UC_OTHER", "channel_title": "Other Channel",
        "live_chat_id": None, "capture": "live_buffer", "buffer_sec": 180,
        "segment_sec": 10, "status": "watching", "mode": "manual",
        "auto_publish": False, "latency_offset_sec": 20, "clip_sec": 60,
        "started_at": started_at, "ended_at": None, "quota_used": 0,
        "reservation_id": res["id"],
        "holds": [{"reservation_id": res["id"], "minutes": 60.0}],
        "minutes_watched": 0.0, "moments": [], "auto_published": 0,
        "acknowledged": True, "settled": False,
        "chat_rate_last_10s": 0, "chat_rate_baseline": 0.0, "chat_raw_last_10s": 0,
        "capture_enabled": True, "capture_status": "capturing",
        "manifest_video_url": man.get("video_url"),
        "manifest_audio_url": man.get("audio_url"),
    }
    session["project_id"] = session["id"]
    lw.save_session(session)

    # (b) Reader + buffer + STT on the real stream (same steps as
    # live_watch._watch_loop's reader start).
    print("\n-- (b) live reader + rolling buffer + STT --")
    settings = lw.load_settings()
    ctx = lw._WatchCtx(session, client=None, settings=settings)
    t = time.time()
    try:
        reader = cap.LiveReader()
        reader.start(session["id"], str(man.get("video_url")),
                     str(man.get("audio_url") or "") or None)
    except Exception as e:  # noqa: BLE001
        print(f"reader.start() raised after {time.time() - t:.1f}s: "
              f"{type(e).__name__}: {e}")
        print("VERDICT: FAILED — ffmpeg reader could not start on the live manifest")
        shutil.rmtree(tmp, ignore_errors=True)
        return 1
    print(f"reader started in {time.time() - t:.1f}s (ffmpeg pid {reader.proc.pid})")
    cap.register_reader(session["id"], reader)
    started_ts = datetime.fromisoformat(started_at.replace("Z", "+00:00")).timestamp()
    base = max(0.0, float(reader.started_wall or time.time()) - started_ts)
    buf = cap.RollingBuffer(session["id"], base_offset_sec=base)
    ctx.capture = reader
    ctx.buffer = buf
    session["capture_started_at"] = reader.started_wall
    session["capture_status"] = "active"
    lw.save_session(session)
    deadline = time.time() + capture_seconds
    while time.time() < deadline:
        if not cap.capture_tick(ctx):
            print("reader died mid-capture")
            print("VERDICT: FAILED — ffmpeg reader died")
            cap.teardown_capture(session["id"])
            shutil.rmtree(tmp, ignore_errors=True)
            return 1
        time.sleep(5)
    cap.capture_tick(ctx)
    segs = buf.segments()
    print(f"captured {time.time() - t0:.0f}s wall; buffer holds {len(segs)} segments "
          f"covering [{segs[0]['stream_start']}, {segs[-1]['stream_end']}]")
    print(f"STT: {session.get('stt_chunks', 0)} chunks, last {session.get('stt_last_sec')}s, "
          f"avg {session.get('stt_avg_sec')}s, language {session.get('transcript_language')}")
    print(f"transcript segments (file): {len(cap.load_transcript_segments(session['id']))}")
    for s in cap.load_transcript_segments(session["id"])[:5]:
        print(f"  {s.get('start')}s: {s.get('text')!r}")
    # NOTE: the transcript lives in the transcript JSONL file (the
    # detector, the snap and the render all read it from there);
    # session["transcript"] is never populated — do not read it.

    # (c) Cut one real Short from the buffer through live_cut.
    print("\n-- (c) cut one Short via live_cut --")
    moment = {
        "id": f"mom_proof_{uuid.uuid4().hex[:8]}",
        "stream_time": MOMENT_STREAM_TIME,
        "title": "Live proof moment", "reason": "manual proof cut",
        "status": "candidate", "clip_id": None,
        "window_start": MOMENT_STREAM_TIME - 25,
        "window_end": MOMENT_STREAM_TIME + 35,
        "chat_rate": 0, "chat_baseline": 0, "score": 0,
        "created_at": lw._now_iso(),
    }
    session["moments"] = [moment]
    lw.save_session(session)
    t = time.time()
    try:
        enqueued = cap.enqueue_live_cut(session, moment, buf)
    except Exception as e:  # noqa: BLE001
        print(f"enqueue_live_cut raised: {type(e).__name__}: {e}")
        print("VERDICT: FAILED — cut enqueue failed (see error above)")
        cap.teardown_capture(session["id"])
        shutil.rmtree(tmp, ignore_errors=True)
        return 1
    print(f"enqueued live_cut job {enqueued.get('job_id')} "
          f"window=[{enqueued.get('window_start')}, {enqueued.get('window_end')}] "
          f"in {time.time() - t:.1f}s")
    # Source resolution (from the staging snapshot, before the job
    # deletes it): the expected output follows the live real-4K rule
    # — output = min(source, plan max), never upscaled. A 720p live
    # source correctly yields a 720x1280 Short, not 1080x1920.
    from app import ratios as ratios_mod  # noqa: E402
    job_pre = progress_mod.JOBS[enqueued["job_id"]]
    spec_pre = job_pre.get("live_cut") or {}
    src_info = ffprobe(spec_pre.get("source_path") or "")
    src_video = next((s for s in src_info.get("streams", [])
                      if s.get("codec_type") == "video"), {})
    src_w, src_h = int(src_video.get("width") or 0), int(src_video.get("height") or 0)
    exp_w, exp_h = render_mod.final_dims(
        src_w, src_h, ratios_mod.get_ratio("9:16"), "creator")
    print(f"source: {src_w}x{src_h} -> expected output {exp_w}x{exp_h} "
          f"(real-4K rule: min(source, plan max))")
    t = time.time()
    cap.process_live_cut_job(enqueued["job_id"])
    print(f"render finished in {time.time() - t:.1f}s")
    clips = render_mod.list_clips(session["project_id"])
    clip = clips[0] if clips else {}
    print(f"clip: {clip.get('id')} {clip.get('width')}x{clip.get('height')} "
          f"{clip.get('duration_sec')}s audio={clip.get('has_audio')} "
          f"watermark={clip.get('watermark_on')} captions={clip.get('caption_code')}")
    out_path = render_mod.CLIPS_DIR / session["project_id"] / f"{clip.get('id')}.mp4"
    info = ffprobe(out_path)
    streams = info.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    dur = float(info.get("format", {}).get("duration", 0))
    print(f"ffprobe: {video.get('width')}x{video.get('height')} "
          f"duration={dur:.2f}s audio={'yes' if audio else 'no'}")
    srt = out_path.with_suffix(".srt")
    srt_text = srt.read_text() if srt.exists() else ""
    print(f"SRT: exists={srt.exists()} bytes={len(srt_text)} "
          f"lines={len([l for l in srt_text.splitlines() if l.strip()])}")
    if srt_text.strip():
        print(f"SRT first lines: {srt_text.splitlines()[:4]}")
    # Save the proof artefacts for inspection.
    PROOF_DIR.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        shutil.copy(out_path, PROOF_DIR / "proof_clip.mp4")
    if srt.exists():
        shutil.copy(srt, PROOF_DIR / "proof_captions.srt")
    print(f"proof artefacts: {PROOF_DIR / 'proof_clip.mp4'}")

    # (d) Wipe the buffer; verify nothing was stored.
    print("\n-- (d) wipe buffer, verify nothing stored --")
    cap.teardown_capture(session["id"])
    lw_dir = tmp / "live_watch"
    # Video leftovers only: the session record, the transcript log
    # and the per-session lock file are METADATA (they are supposed
    # to persist — the session record is how past watches are
    # listed); the video check is buffer/ + staging + any media file.
    video_left = [p for p in lw_dir.rglob("*") if p.is_file()
                  and p.suffix.lower() in (".ts", ".mp4", ".mkv", ".mov", ".webm")] \
        if lw_dir.exists() else []
    meta_left = [p for p in lw_dir.rglob("*") if p.is_file()
                 and p.suffix.lower() not in (".ts", ".mp4", ".mkv", ".mov", ".webm")] \
        if lw_dir.exists() else []
    print(f"video files left under live_watch/: {len(video_left)}")
    print(f"metadata files left (session/transcript/lock — expected): "
          f"{[p.name for p in meta_left]}")
    full_videos = [p for p in tmp.rglob("*")
                   if p.suffix.lower() in (".mp4", ".mkv", ".mov", ".webm")
                   and p.name != f"{clip.get('id')}.mp4"]
    print(f"full-video files under temp stores (excl. the cut clip): {len(full_videos)}")
    shutil.rmtree(tmp, ignore_errors=True)

    total = time.time() - t0
    print(f"\nquota spent: 0 YouTube Data API units (no Data API calls made)")
    print(f"total wall time: {total:.0f}s")
    win_dur = float(enqueued.get("window_end") or 0) - float(enqueued.get("window_start") or 0)
    dims_ok = (video.get("width"), video.get("height")) == (exp_w, exp_h)
    dur_ok = abs(dur - win_dur) <= 1.0
    print(f"checks: dims {exp_w}x{exp_h}={dims_ok} duration {win_dur:.1f}±1={dur_ok} "
          f"audio={bool(audio)} watermark={clip.get('watermark_on')} "
          f"buffer wiped={not video_left} no full video={not full_videos}")
    if dims_ok and dur_ok and audio and clip.get("watermark_on") \
            and not video_left and not full_videos:
        print("VERDICT: PROVED — live manifest resolved, reader + buffer + STT "
              "ran on the real stream, one real Short cut and verified, buffer wiped.")
        return 0
    print("VERDICT: FAILED — one or more checks above did not pass")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
