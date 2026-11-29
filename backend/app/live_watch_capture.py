"""ShortSage Phase 8B — Live Watch live rolling-buffer cutter.

The real feature on top of 8A's watch-only stage: resolve a pasted live
URL to a live manifest (yt-dlp ``--get-url`` — outputs ONLY manifest
URLs, downloads nothing), read the live stream with ffmpeg into a
3-minute rolling buffer of 10 s segments, transcribe each new segment
incrementally (tiny STT), and cut Shorts from the buffer through a
``live_cut`` queue job that renders a normal clip record.

Hard rules (spec §2.2, live-only design):
- NOTHING is ever downloaded: no yt-dlp download flag, no VOD, no
  stored full video. The rolling buffer (max 18 x 10 s segments,
  ~3 min) is the only video on disk, and it is wiped the moment the
  session ends, stops, or is killed.
- A cut snapshots ONLY its window out of the buffer into a staging
  file at enqueue time (so a queued cut survives the buffer wipe);
  the staging file is deleted when the job finishes. Only the Short
  itself is kept, under normal clip retention.
- ffmpeg is a READER, not a downloader: it consumes the live feed as
  it airs and stops when the stream ends.

Manifest resolution (proved 2026-11-23 on this machine against a real
live stream — see the 8B report):
- Plain ``yt-dlp --get-url`` FAILS in this VM with
  ``SSL: CERTIFICATE_VERIFY_FAILED`` — NOT a PoToken failure. The VM's
  egress proxy MITMs TLS and yt-dlp loads certifi's bundle explicitly,
  ignoring ``SSL_CERT_FILE``. With ``--no-check-certificates`` the same
  command resolves a live HLS manifest instantly (720p video itag 232
  + audio itag 234). So: verification stays ON by default; only when
  the deploy explicitly sets ``LIVE_WATCH_YTDLP_INSECURE_TLS=1`` does
  a certificate failure retry once with ``--no-check-certificates``
  (logged as a warning). On a normal host that flag is never set.
- Format selection prefers 720p video + best audio
  (``232+234/230+234/229+234/270+234/bv+ba/b``): a 720p buffer is
  ~2 MB per 10 s segment (~36 MB max) and render outputs at most the
  buffer's resolution (never upscaled beyond the source).
- Live streams expose video-only + audio-only HLS formats, so
  resolution returns TWO manifest URLs; the ffmpeg reader takes
  both as inputs.

Test mode: when ``LIVE_WATCH_YOUTUBE_BASE_URL`` is set (the fake
YouTube server) and no explicit ``LIVE_WATCH_YTDLP_BIN`` is given,
``resolve_manifest`` returns None — there is no real video to capture
from a fake API, so the session runs watch-only (8A behaviour).
Tests that need capture set ``LIVE_WATCH_YTDLP_BIN`` to a stub that
prints a local synthetic HLS feed.
"""
import json
import logging
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

logger = logging.getLogger("shortsage.live_watch_capture")

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_LIVE_WATCH_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data" / "live_watch"

SEGMENT_SEC = 10
BUFFER_SEC = 180
MAX_SEGMENTS = BUFFER_SEC // SEGMENT_SEC  # 18
YTDLP_FORMAT = "232+234/230+234/229+234/270+234/bv+ba/b"
YTDLP_TIMEOUT_SEC = 120
READER_STOP_TIMEOUT_SEC = 5
# Reader dead for this many consecutive 10 s ticks (120 s, spec §4.5)
# before the watch is marked interrupted.
READER_DEAD_TICKS = 12


class LiveWatchCaptureError(Exception):
    """Manifest resolution / reader / buffer failure, in plain words."""


class FootageGoneError(LiveWatchCaptureError):
    """The moment's footage is no longer in the rolling buffer."""


class CutReservationError(LiveWatchCaptureError):
    """The cut could not be reserved (out of clips/minutes)."""


def _ytdlp_bin() -> str:
    explicit = os.environ.get("LIVE_WATCH_YTDLP_BIN")
    if explicit:
        return explicit
    venv_bin = Path(__file__).resolve().parent.parent / ".venv" / "bin" / "yt-dlp"
    if venv_bin.exists():
        return str(venv_bin)
    return shutil.which("yt-dlp") or "yt-dlp"


def _test_base_url_set() -> bool:
    return bool(os.environ.get("LIVE_WATCH_YOUTUBE_BASE_URL"))


def resolve_manifest(live_url: str, timeout: int = YTDLP_TIMEOUT_SEC,
                     format_spec: str | None = None) -> dict | None:
    """Resolve a live URL to live manifest URL(s) with yt-dlp
    ``--get-url``. Downloads NOTHING — the command only prints manifest
    URLs. Returns ``{"video_url": ..., "audio_url": ... | None}`` or
    None when capture is unavailable in test mode (fake YouTube base
    URL set, no explicit yt-dlp binary). Raises LiveWatchCaptureError
    on any real resolution failure (caller answers 422, spends no
    quota and no credits). ``format_spec`` overrides the default
    720p-first selection (the live-proof script uses 1080p so its
    1080x1920 bar is source-true under either render rule)."""
    live_url = (live_url or "").strip()
    if not live_url:
        raise LiveWatchCaptureError("Give a live video link to watch.")
    if _test_base_url_set() and not os.environ.get("LIVE_WATCH_YTDLP_BIN"):
        logger.info("resolve_manifest: test base URL set and no LIVE_WATCH_YTDLP_BIN — capture off (watch-only)")
        return None
    cmd = [_ytdlp_bin(), "--get-url", "-f", format_spec or YTDLP_FORMAT,
           "--no-playlist", live_url]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as e:
        raise LiveWatchCaptureError("The live-stream resolver is not installed on this server.") from e
    except subprocess.TimeoutExpired as e:
        raise LiveWatchCaptureError("The live stream took too long to open — try again.") from e
    if proc.returncode != 0 and "CERTIFICATE_VERIFY_FAILED" in (proc.stderr or ""):
        if os.environ.get("LIVE_WATCH_YTDLP_INSECURE_TLS") == "1":
            logger.warning("resolve_manifest: TLS verification failed (MITM egress proxy); "
                           "retrying once with --no-check-certificates per LIVE_WATCH_YTDLP_INSECURE_TLS=1")
            try:
                proc = subprocess.run(
                    cmd + ["--no-check-certificates"],
                    capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired as e:
                raise LiveWatchCaptureError("The live stream took too long to open — try again.") from e
        else:
            raise LiveWatchCaptureError(
                "Could not open this live stream right now (TLS verification failed).")
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        last = detail[-1][:200] if detail else "yt-dlp failed"
        if "Requested format is not available" in (proc.stderr or ""):
            last = "That live stream has no playable format right now."
        elif "Video unavailable" in (proc.stderr or "") or "Private video" in (proc.stderr or ""):
            last = "That video is unavailable."
        raise LiveWatchCaptureError(f"Could not open this live stream right now — {last}")
    urls = [line.strip() for line in (proc.stdout or "").splitlines()
            if line.strip().startswith(("http://", "https://"))]
    if not urls:
        raise LiveWatchCaptureError("Could not open this live stream right now — no live manifest was returned.")
    return {"video_url": urls[0], "audio_url": urls[1] if len(urls) > 1 else None}


# ---------------------------------------------------------------- buffer
def buffer_dir(session_id: str, data_dir: Path | None = None) -> Path:
    return (data_dir or DATA_DIR) / "buffer" / session_id


def cuts_dir(job_id: str, data_dir: Path | None = None) -> Path:
    return (data_dir or DATA_DIR) / "cuts" / job_id


def _parse_segment_index(name: str) -> int | None:
    # seg_0007.ts -> 7
    if not name.startswith("seg_") or not name.endswith(".ts"):
        return None
    try:
        return int(name[4:-3])
    except ValueError:
        return None


class RollingBuffer:
    """The ~3-minute rolling buffer for one session: at most 18 x 10 s
    segments on disk, pruned every 10 s, wiped at session end.

    Stream time is measured from the session start (the same clock
    the transcript and the detector use). Segment N covers stream
    [base + N*10, base + (N+1)*10], where base is the gap between
    the reader connecting and the session starting (normally a few
    seconds). An ``index.jsonl`` in the buffer dir is the record of
    what is on disk — the watcher appends to it as segments appear,
    so any thread can read coverage from disk without shared memory.
    """

    def __init__(self, session_id: str, segment_sec: int = SEGMENT_SEC,
                 buffer_sec: int = BUFFER_SEC, data_dir: Path | None = None,
                 base_offset_sec: float = 0.0):
        self.session_id = session_id
        self.segment_sec = int(segment_sec)
        self.buffer_sec = int(buffer_sec)
        self.data_dir = data_dir or DATA_DIR
        self.base_offset_sec = float(base_offset_sec)
        self.dir = buffer_dir(session_id, self.data_dir)
        self.index_path = self.dir / "index.jsonl"
        # No mkdir here on purpose: merely LOOKING at a buffer (e.g.
        # teardown of a watch-only session) must never create
        # directories in the data tree. The reader creates the dir
        # when it starts; _write_index creates it when it writes.
        # _next_start is the stream time where the next registered
        # segment begins (cumulative measured durations — see
        # register_new_segments).
        self._next_start = float(base_offset_sec)
        self._lock = threading.Lock()

    # -- index ------------------------------------------------------------
    def _read_index(self) -> list[dict]:
        try:
            rows = [json.loads(line) for line in
                    self.index_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return []
        rows = [r for r in rows if isinstance(r, dict)
                and (self.dir / str(r.get("file") or "")).exists()]
        return sorted(rows, key=lambda r: int(r.get("index") or 0))

    def _write_index(self, rows: list[dict]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.index_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row) + "\n")
        os.replace(tmp, self.index_path)

    def register_new_segments(self) -> list[dict]:
        """Scan the dir for segment files the index does not know yet
        and append them, with their MEASURED durations. Returns the
        new entries.

        Segment files are NOT all segment_sec long: ffmpeg ``-c copy``
        can only cut at keyframes (GOP 250 = 8.33 s at 30 fps), so a
        live reader's segments measure 8.33 s / 16.67 s / ... while
        the index used to claim exactly 10 s each. The concat then
        came up short and the render failed ('expected 30.0s, got
        25.0s', run 5, 2026-11-23). Each segment's stream_start is
        therefore the previous segment's measured end (cumulative),
        and its stream_end is start + its ffprobe duration (falling
        back to segment_sec when ffprobe cannot read it, e.g. the
        fake 1-byte segments in test #17).

        Only COMPLETED segments register: when a live reader is
        running for this session, the newest file is still being
        written, so it is skipped until a successor exists. With no
        live reader (unit tests, static buffers) every file is
        complete and registers. A segment whose index does not follow
        its predecessor contiguously (sparse buffer, e.g. a test
        holding only seg_0005) falls back to its nominal position
        base + idx * segment_sec — the missing segments' drift is
        unknowable, and assuming 10 s each is the honest estimate.
        """
        with self._lock:
            # NOTE: index 0 is falsy — never use `or` defaults here
            # (`int(r.get("index") or -1)` maps 0 to -1, so seg_0000
            # was re-registered on every tick and the buffer grew
            # past 18: caught by test #17, 2026-11-23).
            known = {int(r["index"]) for r in self._read_index()
                     if r.get("index") is not None}
            rows = self._read_index()
            parsed = []
            for path in sorted(self.dir.glob("seg_*.ts")):
                idx = _parse_segment_index(path.name)
                if idx is not None:
                    parsed.append((idx, path))
            if not parsed:
                return []
            reader_alive = _live_reader_alive(self.session_id)
            max_idx = max(idx for idx, _ in parsed)
            # Chaining cursor: the end of the last row on disk (covers
            # a rebuilt buffer object), else the in-memory cursor.
            cursor = (float(rows[-1].get("stream_end") or 0) if rows
                      else float(self._next_start))
            last_idx = int(rows[-1].get("index")) if rows and rows[-1].get("index") is not None else -1
            new = []
            for idx, path in parsed:
                if idx in known:
                    continue
                if reader_alive and idx == max_idx:
                    continue  # still being written; registers later
                dur = _segment_duration(path)
                if dur is None or dur <= 0:
                    dur = float(self.segment_sec)
                if idx == last_idx + 1:
                    start = cursor
                else:
                    start = round(float(self.base_offset_sec)
                                  + idx * float(self.segment_sec), 2)
                entry = {"index": idx, "file": path.name,
                         "stream_start": round(start, 2),
                         "stream_end": round(start + dur, 2),
                         "duration_sec": round(dur, 2)}
                rows.append(entry)
                new.append(entry)
                cursor = round(start + dur, 2)
                last_idx = idx
            self._next_start = cursor
            if new:
                rows.sort(key=lambda r: int(r.get("index") or 0))
                self._write_index(rows)
            return new

    def segments(self) -> list[dict]:
        return self._read_index()

    def segment_count(self) -> int:
        return len(self.segments())

    def stats(self) -> dict:
        rows = self.segments()
        sizes = []
        for row in rows:
            try:
                sizes.append((self.dir / str(row.get("file"))).stat().st_size)
            except OSError:
                pass
        return {"segment_count": len(rows),
                "bytes_total": sum(sizes),
                "largest_bytes": max(sizes) if sizes else 0,
                "segment_sec": self.segment_sec,
                "buffer_sec": self.buffer_sec}

    # -- pruning ----------------------------------------------------------
    def prune(self, current_stream_time: float) -> dict:
        """Delete every segment that ended more than buffer_sec ago.
        Returns {kept, deleted}."""
        cutoff = float(current_stream_time) - float(self.buffer_sec)
        with self._lock:
            rows = self._read_index()
            kept, deleted = [], 0
            for row in rows:
                if float(row.get("stream_end") or 0) <= cutoff:
                    try:
                        (self.dir / str(row.get("file"))).unlink(missing_ok=True)
                    except OSError:
                        pass
                    deleted += 1
                else:
                    kept.append(row)
            if deleted:
                self._write_index(kept)
            return {"kept": len(kept), "deleted": deleted}

    # -- cutting ----------------------------------------------------------
    def segments_for_window(self, start: float, end: float) -> list[dict] | None:
        """Segments covering [start, end] with no gaps, or None when
        any part of the window is missing (pruned, or not captured
        yet). Never returns a partial window."""
        rows = self.segments()
        if not rows:
            return None
        start, end = float(start), float(end)
        if end <= start:
            return None
        # Never include the segment the live reader is still writing
        # (see _in_progress_index) — the clamped window already
        # excludes it; this is the belt under the braces.
        in_prog = _in_progress_index(self.session_id, self)
        if in_prog is not None:
            rows = [r for r in rows if int(r.get("index") or 0) < in_prog]
            if not rows:
                return None
        covering = [r for r in rows
                    if float(r.get("stream_end") or 0) > start
                    and float(r.get("stream_start") or 0) < end]
        if not covering:
            return None
        if float(covering[0].get("stream_start") or 0) > start:
            return None
        if float(covering[-1].get("stream_end") or 0) < end:
            return None
        idxs = [int(r.get("index") or 0) for r in covering]
        if idxs != list(range(idxs[0], idxs[0] + len(idxs))):
            return None
        return covering

    def concat_source(self, start: float, end: float, dest_path: str) -> dict:
        """Concatenate the segments covering [start, end] into one
        file (stream copy, no re-encode) for the render job. Returns
        {source_path, covered_start, covered_end, clip_start,
        clip_end} — clip times are relative to the concatenated
        file's start. Raises FootageGoneError when the window is not
        fully buffered."""
        covering = self.segments_for_window(start, end)
        if covering is None:
            raise FootageGoneError(
                "Footage gone — missed live. The rolling buffer only "
                "holds the last ~3 minutes; this moment aired too long ago.")
        covered_start = float(covering[0].get("stream_start") or 0)
        covered_end = float(covering[-1].get("stream_end") or 0)
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        list_path = dest.parent / "concat.txt"
        with open(list_path, "w", encoding="utf-8") as f:
            for row in covering:
                f.write(f"file '{self.dir / str(row.get('file'))}'\n")
        proc = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
             "-i", str(list_path), "-c", "copy",
             "-avoid_negative_ts", "make_zero", str(dest)],
            capture_output=True, text=True, timeout=300)
        try:
            list_path.unlink(missing_ok=True)
        except OSError:
            pass
        if proc.returncode != 0 or not dest.exists() or dest.stat().st_size == 0:
            tail = (proc.stderr or "").strip().splitlines()
            raise LiveWatchCaptureError(
                "Could not assemble the cut from the live buffer"
                + (f": {tail[-1][:160]}" if tail else "."))
        return {"source_path": str(dest),
                "covered_start": covered_start, "covered_end": covered_end,
                "clip_start": round(float(start) - covered_start, 2),
                "clip_end": round(float(end) - covered_start, 2)}

    def wipe(self) -> None:
        """Delete the whole buffer dir immediately (session end/stop/
        kill/interrupt)."""
        shutil.rmtree(self.dir, ignore_errors=True)


# ---------------------------------------------------------------- reader
class LiveReader:
    """The ffmpeg live reader: reads the live HLS manifest(s) and
    writes 10 s segments into the session's buffer dir. A READER, not
    a downloader — it consumes the feed as it airs."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.session_id: str | None = None
        self.started_wall: float | None = None

    def start(self, session_id: str, video_url: str, audio_url: str | None = None,
              segment_sec: int = SEGMENT_SEC, data_dir: Path | None = None) -> "LiveReader":
        bufdir = buffer_dir(session_id, data_dir)
        bufdir.mkdir(parents=True, exist_ok=True)
        cmd = ["ffmpeg", "-v", "error", "-nostdin",
               "-reconnect", "1", "-reconnect_streamed", "1",
               "-reconnect_delay_max", "5",
               "-i", video_url]
        if audio_url:
            cmd += ["-reconnect", "1", "-reconnect_streamed", "1",
                    "-reconnect_delay_max", "5",
                    "-i", audio_url]
        cmd += ["-map", "0:v"]
        if audio_url:
            cmd += ["-map", "1:a"]
        cmd += ["-c", "copy", "-f", "segment",
                "-segment_time", str(int(segment_sec)),
                "-segment_format", "mpegts",
                str(bufdir / "seg_%04d.ts")]
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.PIPE)
        except FileNotFoundError as e:
            raise LiveWatchCaptureError("ffmpeg is not installed on this server.") from e
        self.session_id = session_id
        self.started_wall = time.time()
        # A bad manifest fails fast (bad URL, expired token): surface
        # it now instead of letting the watch run with no footage.
        time.sleep(2)
        if self.proc.poll() is not None:
            err = ""
            try:
                err = (self.proc.stderr.read() or b"").decode(errors="replace").strip().splitlines()
                err = err[-1][:200] if err else ""
            except Exception:
                err = ""
            self.proc = None
            raise LiveWatchCaptureError(
                "The live reader could not open this stream"
                + (f": {err}" if err else "."))
        logger.info("live reader started for %s (pid %s)", session_id, self.proc.pid)
        return self

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=READER_STOP_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
        except Exception:
            pass
        logger.info("live reader stopped for %s", self.session_id)


# Registry of live readers, so stop/finalise/boot-sweep can kill them.
_readers: dict[str, LiveReader] = {}
_readers_lock = threading.Lock()


def register_reader(session_id: str, reader: LiveReader) -> None:
    with _readers_lock:
        _readers[session_id] = reader


def teardown_capture(session_id: str, data_dir: Path | None = None) -> None:
    """Stop the reader (if any) and wipe the buffer immediately.
    Idempotent — safe to call from stop, finalise, and the boot
    sweep, even twice."""
    with _readers_lock:
        reader = _readers.pop(session_id, None)
    if reader is not None:
        reader.stop()
    RollingBuffer(session_id, data_dir=data_dir).wipe()


# ---------------------------------------------------------------- STT
def _transcript_path(session_id: str, data_dir: Path | None = None) -> Path:
    return (data_dir or DATA_DIR) / "sessions" / f"{session_id}.transcript.jsonl"


def load_transcript_segments(session_id: str, data_dir: Path | None = None) -> list[dict]:
    try:
        rows = [json.loads(line) for line in
                _transcript_path(session_id, data_dir).read_text(encoding="utf-8").splitlines()
                if line.strip()]
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return []
    return [r for r in rows if isinstance(r, dict)]


def _append_transcript(session_id: str, segments: list[dict],
                       data_dir: Path | None = None) -> None:
    path = _transcript_path(session_id, data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for seg in segments:
            f.write(json.dumps(seg) + "\n")


def transcribe_segment(seg_path: str, stream_start: float, stream_end: float,
                       model_name: str = "tiny") -> tuple[list[dict], float, str]:
    """Transcribe ONE 10 s buffer segment: extract audio, run tiny
    STT, rebase segment times to absolute stream time. Returns
    (segments, seconds_spent, language). Raises ValueError on failure
    — the caller logs and moves on, never killing the watch."""
    from . import audio as audio_mod
    from . import stt as stt_mod

    t0 = time.perf_counter()
    wav_path = None
    try:
        wav_path = audio_mod.extract_audio(seg_path)
        result = stt_mod.transcribe(wav_path, model_name=model_name)
    finally:
        if wav_path:
            try:
                os.remove(wav_path)
            except OSError:
                pass
    spent = round(time.perf_counter() - t0, 2)
    out = []
    for seg in result.get("segments") or []:
        row = dict(seg)
        row["start"] = round(float(seg.get("start") or 0) + float(stream_start), 2)
        row["end"] = round(float(seg.get("end") or 0) + float(stream_start), 2)
        for w in row.get("words") or []:
            w["start"] = round(float(w.get("start") or 0) + float(stream_start), 3)
            w["end"] = round(float(w.get("end") or 0) + float(stream_start), 3)
        out.append(row)
    return out, spent, str(result.get("language") or "unknown")


def capture_tick(ctx, now: float | None = None) -> bool:
    """One 10 s capture step for the watcher: register new segments,
    transcribe the newest COMPLETED segment (a segment counts as
    complete once the next one exists), prune the buffer past 180 s.
    Mutates ctx + ctx.session in place. Returns True while the reader
    is alive. STT failures are logged and skipped — a bad chunk never
    stops the watch."""
    session = ctx.session
    buf = ctx.buffer
    now = time.time() if now is None else now
    try:
        import datetime as _dt
        started_ts = _dt.datetime.fromisoformat(
            str(session["started_at"]).replace("Z", "+00:00")).timestamp()
        current_stream = now - started_ts
    except Exception:
        current_stream = 0.0
    buf.register_new_segments()
    rows = buf.segments()
    # Transcribe every completed segment not yet done, in order
    # (normally exactly one per tick; catch-up after a slow tick).
    # Registration only ever includes COMPLETED segments (a segment
    # registers once its successor exists), so there is no newest-
    # segment skip here any more — the newest row IS complete.
    if rows:
        for row in rows:
            idx = int(row.get("index") or 0)
            if idx <= ctx.last_transcribed_index:
                continue
            seg_path = str(buf.dir / str(row.get("file")))
            try:
                segments, spent, language = transcribe_segment(
                    seg_path, float(row.get("stream_start") or 0),
                    float(row.get("stream_end") or 0))
            except Exception as e:  # noqa: BLE001 - a bad chunk never stops the watch
                logger.warning("live-watch %s: STT failed on seg %s: %s",
                               session["id"], row.get("file"), e)
                ctx.last_transcribed_index = idx
                continue
            if segments:
                _append_transcript(session["id"], segments)
            if language and language != "unknown":
                session["transcript_language"] = language
            timings = list(session.get("stt_timings") or [])
            timings.append(float(spent))
            session["stt_timings"] = timings[-20:]
            session["stt_last_sec"] = float(spent)
            session["stt_avg_sec"] = round(sum(timings) / len(timings), 2)
            session["stt_chunks"] = int(session.get("stt_chunks") or 0) + 1
            ctx.last_transcribed_index = idx
    pruned = buf.prune(current_stream)
    if pruned.get("deleted"):
        logger.debug("live-watch %s: pruned %d buffer segment(s), %d kept",
                     session["id"], pruned["deleted"], pruned["kept"])
    session["buffer_segments"] = buf.segment_count()
    reader = ctx.capture
    return bool(reader is not None and reader.alive())


# ---------------------------------------------------------------- cutting
def _live_reader_alive(session_id: str) -> bool:
    """True when a live ffmpeg reader is registered and still running
    for this session (its newest segment file is still being written)."""
    with _readers_lock:
        reader = _readers.get(session_id)
    return reader is not None and reader.alive()


def _segment_duration(path: Path) -> float | None:
    """Measured duration of one .ts file via ffprobe, or None when it
    cannot be read (fake/corrupt file). ~50 ms per file; called once
    per segment at registration time."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=15)
        dur = float((out.stdout or "").strip().splitlines()[0])
        return dur if dur > 0 else None
    except Exception:  # noqa: BLE001 - any probe failure falls back
        return None


def _in_progress_index(session_id: str, buf: "RollingBuffer") -> int | None:
    """Index of the segment ffmpeg is currently appending to, if a
    live reader is registered and alive for this session. The newest
    segment is only complete once the next one exists — the reader is
    still writing it, so a cut that snapshots it copies a truncated
    file and the render then fails ('expected 39.2s, got 31.8s',
    run 4, 2026-11-23). No reader registered (unit tests, static
    buffers) or reader dead -> None: every segment is complete."""
    with _readers_lock:
        reader = _readers.get(session_id)
    if reader is None or not reader.alive():
        return None
    rows = buf.segments()
    if not rows:
        return None
    return max(int(r.get("index") or 0) for r in rows)


def _clamp_window_to_buffer(session: dict, moment: dict, buf: RollingBuffer,
                            clip_sec: int, latency_offset_sec: int) -> tuple[float, float]:
    """Cut window [T-5, T+55] shifted by the latency offset, snapped
    to transcript boundaries, clamped to the rolling buffer (never
    past the latest COMPLETED captured segment, never a future
    timestamp). Raises FootageGoneError when the footage is gone or
    too short."""
    from . import live_watch as lw

    start, end = lw.cut_window(float(moment.get("stream_time") or 0),
                               int(clip_sec), int(latency_offset_sec))
    segments = load_transcript_segments(session["id"])
    if segments:
        try:
            from . import ai_providers as ai_mod

            snapped = ai_mod._snap_to_boundaries(
                [{"start": start, "end": end, "title": moment.get("title") or ""}],
                segments)
            if snapped:
                s0 = float(snapped[0].get("start") or start)
                e0 = float(snapped[0].get("end") or end)
                # _snap_to_boundaries picks the NEAREST boundary with
                # no distance limit — with a partial transcript (STT
                # still catching up) it would collapse a 60 s window
                # onto a 10 s transcript. Accept the snap only when
                # both edges land near the raw window; otherwise keep
                # the raw window (a mid-sentence edge is fixed by the
                # trim editor, a collapsed cut is not a cut at all).
                if abs(s0 - start) <= 10 and abs(e0 - end) <= 10 and e0 > s0:
                    start, end = s0, e0
        except Exception:  # noqa: BLE001 - snapping never blocks a cut
            logger.debug("live-watch %s: snap failed, using raw window", session["id"])
    rows = buf.segments()
    if not rows:
        raise FootageGoneError(
            "Footage gone — missed live. The rolling buffer is empty.")
    # Only COMPLETED segments count: the newest one is still being
    # written by the live reader (see _in_progress_index). Clamping
    # to it would snapshot a truncated file.
    in_prog = _in_progress_index(session.get("id", ""), buf)
    if in_prog is not None:
        rows = [r for r in rows if int(r.get("index") or 0) < in_prog]
    if not rows:
        raise FootageGoneError(
            "Footage gone — missed live. The buffer holds only the "
            "segment still being written.")
    first_start = float(rows[0].get("stream_start") or 0)
    last_end = float(rows[-1].get("stream_end") or 0)
    if start < first_start:
        # The moment's ideal start aired before capture began (e.g.
        # a moment in the first seconds of the watch, or the reader
        # joining the live edge a few seconds late). A small gap
        # (<= 10 s, normal startup lag) is clamped forward — the cut
        # is slightly shorter but still the moment. A bigger gap
        # means the moment genuinely predates the buffer: gone.
        if first_start - start <= 10:
            start = first_start
        else:
            raise FootageGoneError(
                "Footage gone — missed live. The rolling buffer only "
                "holds the last ~3 minutes; this moment aired too long ago.")
    if end > last_end:
        end = last_end
    if end - start < 5:
        raise FootageGoneError(
            "Footage gone — missed live. Less than 5 seconds of this "
            "moment is still in the buffer.")
    return round(start, 2), round(end, 2)


def enqueue_live_cut(session: dict, moment: dict, buf: RollingBuffer,
                     auto: bool = False) -> dict:
    """Enqueue a live_cut job for one moment. Snapshots the cut window
    out of the buffer into a staging file NOW (so the queued cut
    survives the buffer wipe), reserves 1 clip + the cut minutes, and
    puts a live_cut job on the normal queue. Returns
    {job_id, status: "cutting", window_start, window_end}. Raises
    FootageGoneError / CutReservationError / LiveWatchCaptureError."""
    from . import credits as credits_mod
    from . import live_watch as lw
    from . import progress as progress_mod
    from . import queue as queue_mod
    from . import subscriptions as subs_mod

    if buf is None:
        raise FootageGoneError(
            "Footage gone — missed live. This watch captured no video.")
    clip_sec = int(session.get("clip_sec") or 60)
    start, end = _clamp_window_to_buffer(
        session, moment, buf, clip_sec, int(session.get("latency_offset_sec") or 20))
    duration = round(end - start, 2)
    email = session["user_email"]
    # Credits first: 1 clip from clips_per_month + the cut minutes.
    # A failed reservation means the cut never enqueues and settles 0.
    try:
        res = credits_mod.reserve(email, round(duration / 60, 2), 1,
                                  "live_watch cut", session["id"])
    except ValueError as e:
        raise CutReservationError(str(e)) from e
    reservation_id = res["id"]
    job = progress_mod.create_job(
        video_name=f"Live cut: {(moment.get('title') or 'Moment').strip()[:80]}",
        user_email=email,
        project_id=session.get("project_id") or session["id"],
        total_clips=1,
        kind="live_cut",
    )
    job_id = job["id"]
    staging = cuts_dir(job_id)
    try:
        snap = buf.concat_source(start, end, str(staging / "source.mp4"))
    except Exception:
        credits_mod.release(reservation_id)
        raise
    # Transcript segments rebased to the concatenated source's clock.
    covered_start = snap["covered_start"]
    segments = [{
        "start": round(float(s.get("start") or 0) - covered_start, 2),
        "end": round(float(s.get("end") or 0) - covered_start, 2),
        "text": str(s.get("text") or ""),
        "words": s.get("words") or [],
    } for s in load_transcript_segments(session["id"])
        if float(s.get("end") or 0) > start and float(s.get("start") or 0) < end]
    try:
        plan_slug = subs_mod.effective_plan(email).slug
    except Exception:
        plan_slug = "studio-pro"
    lang = str(session.get("transcript_language") or "en").strip().lower() or "en"
    try:
        from . import captions as captions_mod

        caption_code = lang if captions_mod.get_language(lang) else "en"
    except Exception:
        caption_code = "en"
    progress_mod.JOBS[job_id]["live_cut"] = {
        "session_id": session["id"],
        "moment_id": moment["id"],
        "project_id": session.get("project_id") or session["id"],
        "user_email": email,
        "plan_slug": plan_slug,
        "caption_code": caption_code,
        "title": str(moment.get("title") or "Live moment").strip() or "Live moment",
        "score": int(moment.get("score") or 0),
        "source_path": snap["source_path"],
        "staging_dir": str(staging),
        "clip_start": snap["clip_start"],
        "clip_end": snap["clip_end"],
        "window_start": start,
        "window_end": end,
        "segments": segments,
        "reservation_id": reservation_id,
        "auto_cut": bool(auto),
    }
    progress_mod._save()
    moment["status"] = "cutting"
    moment["job_id"] = job_id
    moment["window_start"] = start
    moment["window_end"] = end
    if auto:
        session["auto_cut_count"] = int(session.get("auto_cut_count") or 0) + 1
    lw.save_session(session)
    queue_mod.enqueue(job_id)
    logger.info("live-watch %s: live_cut %s enqueued for moment %s [%s, %s]",
                session["id"], job_id, moment["id"], start, end)
    return {"job_id": job_id, "status": "cutting",
            "window_start": start, "window_end": end}


def process_live_cut_job(job_id: str) -> None:
    """Queue-worker step for a live_cut job: render the staged
    snapshot with the normal render path, record a normal clip, settle
    1 clip when the cut succeeds (0 when it fails), notify the user,
    then delete the staging file. Only the Short is kept."""
    from . import live_watch as lw
    from . import notifications as notifications_mod
    from . import progress as progress_mod
    from . import ratios as ratios_mod
    from . import render as render_mod
    from . import watermark as watermark_mod

    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = (job.get("live_cut") or {})
    reservation_id = spec.get("reservation_id")
    session_id = spec.get("session_id")
    moment_id = spec.get("moment_id")
    project_id = spec.get("project_id") or session_id
    user_email = job.get("user_email") or spec.get("user_email")
    plan_slug = spec.get("plan_slug") or "studio-pro"
    source_path = spec.get("source_path") or ""
    staging_dir = spec.get("staging_dir") or ""

    def _settle_and_fail(message: str) -> None:
        render_mod._settle_reservation(reservation_id, 0, 0.0)
        session = lw.load_session(session_id) if session_id else None
        if session is not None and moment_id:
            for m in session.get("moments") or []:
                if m.get("id") == moment_id and m.get("status") == "cutting":
                    m["status"] = "candidate"
                    m["cut_error"] = message[:200]
                    m.pop("job_id", None)
            lw.save_session(session)
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Live cut failed: {message}", error=message)

    if not source_path or not os.path.exists(source_path):
        _settle_and_fail("Cut footage is gone — the buffered video was deleted before the render started.")
        _cleanup_staging(staging_dir)
        return
    clip = {"title": spec.get("title") or "Live moment",
            "start": float(spec.get("clip_start") or 0),
            "end": float(spec.get("clip_end") or 0)}
    duration = round(clip["end"] - clip["start"], 2)
    if duration <= 0:
        _settle_and_fail("Cut window has no duration.")
        _cleanup_staging(staging_dir)
        return
    # Storage quota (8C, same clean helper the render/combine paths
    # use): a user already at/over their plan storage limit gets no
    # new live cuts — honest failure, 0 clips settled, no partial
    # clip, staging deleted. Demo/anonymous cuts (no email) are never
    # gated — there is no account to charge it to.
    if user_email:
        from . import storage_usage as storage_usage_mod

        _ok, _msg = storage_usage_mod.check_render_allowed(user_email, plan_slug)
        if not _ok:
            _settle_and_fail(f"Storage full — {_msg}")
            _cleanup_staging(staging_dir)
            return
    ratio = ratios_mod.get_ratio("9:16") or ratios_mod.get_default_ratio()
    caption_code = spec.get("caption_code") or "en"
    segments = spec.get("segments") or []
    clip_id = f"clip_{uuid.uuid4().hex[:12]}"
    out_dir = render_mod.CLIPS_DIR / project_id
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = str(out_dir / f"{clip_id}.mp4")
    ass_path = str(out_dir / f"{clip_id}.ass")
    try:
        # Phase 7 (§5.6): a cut into an attached workspace project
        # applies the WORKSPACE brand kit, never the acting member's
        # personal kit. A missing project (or a session-id project)
        # means the personal kit, exactly as before.
        _lw_project = None
        try:
            from . import projects as _projects_mod

            _lw_project = _projects_mod.get_project(project_id)
        except Exception:  # noqa: BLE001 — a missing project means personal kit
            _lw_project = None
        facts = render_mod.render_clip(source_path, clip, ratio, plan_slug,
                                       caption_code, segments, out_path, ass_path,
                                       user_email=user_email,
                                       workspace_id=(_lw_project or {}).get("workspace_id"))
    except Exception as e:  # noqa: BLE001 - a failed cut settles 0 clips
        for p in (out_path, ass_path):
            try:
                os.remove(p)
            except OSError:
                pass
        _settle_and_fail(str(e)[:300])
        _cleanup_staging(staging_dir)
        return
    finally:
        try:
            os.remove(ass_path)
        except OSError:
            pass
    try:
        forensic = watermark_mod.record_forensic_code(clip_id, user_email or "")
    except Exception:  # noqa: BLE001 - forensic record never breaks a cut
        forensic = {"code": ""}
    existing = render_mod._load_clips(project_id)
    record = {
        "id": clip_id,
        "project_id": project_id,
        "title": clip["title"],
        "start": clip["start"],
        "end": clip["end"],
        "duration_sec": facts["duration_sec"],
        "ratio": ratio.id,
        "ratio_label": ratio.label,
        "caption_code": caption_code,
        "width": facts["width"],
        "height": facts["height"],
        "size_bytes": facts["size_bytes"],
        "has_audio": facts["has_audio"],
        "watermark_on": watermark_mod.watermark_applies(plan_slug),
        "forensic_code": forensic.get("code") or "",
        "forensic_embedded": False,
        "status": "done",
        "score": int(spec.get("score") or 0),
        "score_reason": "Live Watch moment",
        "face_center_x": facts.get("face_center_x"),
        "face_found": bool(facts.get("face_found")),
        "order": len(existing),
        "video_url": f"/api/clips/{clip_id}/download",
        "srt_url": f"/api/clips/{clip_id}/srt",
        "created_at": int(time.time()),
        "live_watch_session_id": session_id,
        "live_watch_moment_id": moment_id,
    }
    existing.append(record)
    render_mod._save_clips(project_id, existing)
    session = lw.load_session(session_id) if session_id else None
    if session is not None and moment_id:
        for m in session.get("moments") or []:
            if m.get("id") == moment_id:
                m["status"] = "cut"
                m["clip_id"] = clip_id
                m.pop("job_id", None)
                m.pop("cut_error", None)
        lw.save_session(session)
    render_mod._settle_reservation(reservation_id, 1, round(duration / 60, 2))
    # 8C: auto-publish (own-channel auto-cut sessions only, cap 3,
    # 90/day stop). Runs after the cut is safely recorded + settled,
    # so a failed upload never un-cuts the Short.
    if session is not None and moment_id:
        moment_rec = next((m for m in session.get("moments") or []
                           if m.get("id") == moment_id), None)
        if moment_rec is not None:
            try:
                lw.try_auto_publish_cut(session, moment_rec, out_path,
                                        bool(spec.get("auto_cut")))
            except Exception:  # noqa: BLE001 - auto-publish never breaks a cut
                logger.exception("live-cut auto-publish failed for %s", job_id)
    try:
        notifications_mod.notify_user(
            user_email, "task", "Live Short ready",
            f"Your live cut “{clip['title']}” is ready — {facts['duration_sec']}s, "
            f"{facts['width']}x{facts['height']}.",
            "/dashboard/live-watch")
    except Exception:  # noqa: BLE001 - notify never breaks a cut
        logger.exception("live-cut notification failed")
    progress_mod.mark_done(job_id, f"Live cut ready: {clip['title']} ({facts['duration_sec']}s)")
    _cleanup_staging(staging_dir)


def _cleanup_staging(staging_dir: str) -> None:
    if staging_dir:
        shutil.rmtree(staging_dir, ignore_errors=True)
