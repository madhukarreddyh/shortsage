"""ShortSage Phase 8 — Live Watch (8A watch-only + 8B live cutter).

8A core: session start/stop, live check (videos.list), chat polling
at the 10 s floor, quota ledger + 90% stop, chat-spike detection,
moments feed + SSE, notifications, admin page data + kill switch,
beta flag OFF by default, plan gate Studio Pro + Enterprise.
8B (live_watch_capture.py, wired in here): manifest resolution
(yt-dlp --get-url, downloads nothing) + ffmpeg live reader + 3-minute
rolling buffer of 10 s segments + incremental tiny-STT per segment +
live_cut queue jobs that render normal clip records.
8C: auto-publish for auto-cut moments on the user's OWN channel only
(cap 3 per session, hard stop at 90 videos.insert/day in the same
quota ledger — a SEPARATE 100/day bucket, never counted in the shared
10,000-unit total); non-own streams force auto_publish off at Start
with an honest note, never a 422. Manual cuts never auto-publish:
the opt-in is for auto-cut mode only.

Decisions locked by the user (2026-11-22):
- ANY live YouTube stream: the user pastes any live link; there is NO
  channel-ownership check. A non-live/unknown video_id is an honest
  422, no session, no chat quota spent.
- Live only, NO downloads ever (automatic in 8A: no video is captured).
- Drafts only for other people's streams; auto-publish own-channel
  only, cap 3 — built in 8C (auto-cut moments only; a non-own stream
  forces auto_publish off at Start with a note, never a 422).
- Higher plans only: Studio Pro + Enterprise.
- Safeguards: beta feature flag OFF by default, 1 active watch per
  user, max 2 concurrent platform-wide, max 4 h per session, quota
  ledger with 90% stop, 10 s poll floor, server-only billing via
  credits reserve/commit/release, admin kill-switch, in-app warning +
  per-session acknowledgement (``acknowledged: true`` on the record).

Billing note (8A deviation from spec §1.2, per the 8A test plan):
the spec says Start reserves a 60-minute hold and answers 402 when
the balance cannot cover it. The 8A test plan also requires that a
5-minute balance yields a watch that stops at ~5 minutes. So Start
reserves ``min(60, remaining)`` when the balance is above zero, and
answers 402 with the exact shortfall only when the balance is zero
(shortfall 60). A watch whose hold runs out stops honestly at the
top-up check — never negative, never free.

The watcher is a daemon thread per session (NOT a queue job — a
watch runs for hours and would block renders). All YouTube calls go
through ``live_watch_youtube.py``, never ``youtube_publish.py``.
"""
import asyncio
import fcntl
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import ai_providers as ai_providers_mod
from . import anticheat as anticheat_mod
from . import beta as beta_mod
from . import connections as connections_mod
from . import credits as credits_mod
from . import live_watch_capture as capture_mod
from . import notifications as notifications_mod
from . import subscriptions as subscriptions_mod
from .live_watch_youtube import LiveWatchYouTubeError, get_client as get_youtube_client

logger = logging.getLogger("shortsage.live_watch")

# None-aware env form (never `Path(os.environ.get("X", "")) or fallback`
# — Path("") is truthy, so that form silently resolves DATA_DIR to CWD).
_DATA_DIR_ENV = os.environ.get("SHORTSAGE_LIVE_WATCH_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data" / "live_watch"

FEATURE_NAME = "live_watch"
WARNING_TEXT = ("You are watching someone else's live stream. ShortSage cuts clips live "
                "and never downloads the video. Only post clips you have the right to use "
                "— the original creator can report re-uploads.")

# Quota (spec §2.5): 10,000 units/day shared; stop at 90%.
QUOTA_DAILY_LIMIT = 10000
QUOTA_STOP_AT = 9000
QUOTA_CHAT_PAGE = 5
QUOTA_VIDEOS_LIST = 1
# videos.insert lives in its OWN 100/day bucket (not the 10,000):
# auto-publish hard-stops at 90 uploads/day, per session cap 3.
VIDEOS_INSERT_DAILY_LIMIT = 100
VIDEOS_INSERT_STOP_AT = 90
# Start needs enough quota for at least 30 more minutes of polling.
START_MIN_QUOTA_UNITS = 30 * 6 * QUOTA_CHAT_PAGE + 30 * QUOTA_VIDEOS_LIST  # 930

# Caps (spec §2.3/§2.6, admin-configurable via settings).
DEFAULT_SETTINGS = {
    "poll_floor_sec": 10,
    "detect_every_sec": 60,
    "spike_multiplier": 3.0,
    "spike_min_per_10s": 10,
    "baseline_window_sec": 300,
    "dedup_window_sec": 60,
    "max_concurrent": 2,
    "max_per_user": 1,
    "max_hours_per_session": 4,
    "max_moments_auto_cut": 10,
    "auto_publish_cap": 3,
    "quota_daily_limit": QUOTA_DAILY_LIMIT,
    "quota_stop_pct": 90,
    "hold_minutes": 60,
}
TERMINAL_STATUSES = ("ended", "stopped", "quota_paused", "interrupted")
CLIP_SECONDS = (15, 30, 60, 90, 120, 180)

# Patchable clock/sleep: unit tests drive the watcher with a fake clock.
_now = time.time
_sleep = time.sleep


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _pacific_today() -> str:
    return datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")


# ---------------------------------------------------------------- store
def _sessions_dir() -> Path:
    return DATA_DIR / "sessions"


def _quota_path() -> Path:
    return DATA_DIR / "quota.json"


def _settings_path() -> Path:
    return DATA_DIR / "settings.json"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _session_path(session_id: str) -> Path:
    return _sessions_dir() / f"{session_id}.json"


def _merge_moments(stored: list[dict], incoming: list[dict]) -> list[dict]:
    """Merge two moment lists by id, keeping the most advanced status
    per moment (chat_only < candidate < cutting/dismissed < cut). On a
    tie the INCOMING moment wins — it carries the freshest fields.
    Moments only on one side are kept. This is what makes concurrent
    writers safe: the watcher tick (10 s) and a cut (or a dismiss)
    both save the session, and without the merge the tick's stale
    in-memory copy clobbered a moment's 'cutting' status back to
    'chat_only' (caught by run 4, 2026-11-23)."""
    rank = {"chat_only": 0, "candidate": 1, "cutting": 2, "dismissed": 2, "cut": 3}
    by_id: dict[str, dict] = {}
    order: list[str] = []
    for m in list(stored or []) + list(incoming or []):
        mid = m.get("id")
        if mid is None:
            continue
        if mid not in by_id:
            by_id[mid] = m
            order.append(mid)
        elif rank.get(m.get("status"), 0) >= rank.get(by_id[mid].get("status"), 0):
            by_id[mid] = m
        elif (m.get("status") == "candidate"
              and by_id[mid].get("status") == "cutting"
              and m.get("cut_error")):
            # A FAILED cut deliberately resets cutting -> candidate
            # (with cut_error set by _settle_and_fail). A stale
            # watcher's plain candidate must never do this, so the
            # cut_error is the discriminator (caught by 8C test #14:
            # a storage-full cut stayed "cutting" forever).
            by_id[mid] = m
    return [by_id[mid] for mid in order]


def save_session(session: dict) -> None:
    # Read-merge-write under an exclusive per-session lock: the
    # watcher tick, a manual cut, a dismiss and the cut worker all
    # save this file, and two of them interleaving silently lost a
    # moment's 'cutting' status. The merge runs inside the lock and
    # the atomic write happens inside it too — otherwise a second
    # writer could still win with stale content.
    lock_path = _sessions_dir() / f"{session['id']}.lock"
    _sessions_dir().mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+") as lock_f:
        fcntl.flock(lock_f, fcntl.LOCK_EX)
        try:
            stored = load_session(session["id"])
            if stored is not None:
                session["moments"] = _merge_moments(
                    stored.get("moments") or [], session.get("moments") or [])
                # Monotonic counters only ever increase (the cut worker
                # bumps auto_published, enqueue bumps auto_cut_count)
                # — a stale in-memory copy must never clobber a newer
                # disk value back down (caught by 8C test #14: four
                # sequential cuts with a stale session published 4
                # times instead of 3, because each enqueue reset the
                # counter to 0).
                for key in ("auto_published", "auto_cut_count"):
                    try:
                        session[key] = max(int(session.get(key) or 0),
                                           int(stored.get(key) or 0))
                    except (TypeError, ValueError):
                        pass
            _atomic_write(_session_path(session["id"]), json.dumps(session, indent=2))
        finally:
            fcntl.flock(lock_f, fcntl.LOCK_UN)


def load_session(session_id: str) -> dict | None:
    try:
        data = json.loads(_session_path(session_id).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def list_sessions(email: str | None = None) -> list[dict]:
    out = []
    d = _sessions_dir()
    if not d.exists():
        return out
    for path in sorted(d.glob("lw_*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if isinstance(data, dict) and (email is None or data.get("user_email") == email):
            out.append(data)
    return out


def active_sessions(email: str | None = None) -> list[dict]:
    return [s for s in list_sessions(email) if s.get("status") == "watching"]


def _append_jsonl(session_id: str, kind: str, row: dict) -> None:
    path = _sessions_dir() / f"{session_id}.{kind}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def _public(session: dict, email: str | None = None) -> dict:
    row = json.loads(json.dumps(session))
    # Signed manifest URLs never leave the server in an API response.
    row.pop("manifest_video_url", None)
    row.pop("manifest_audio_url", None)
    if email:
        try:
            row["credits_held"] = credits_mod.get_balance(email).get("minutes_held", 0)
        except Exception:  # noqa: BLE001 - balance is display-only here
            row["credits_held"] = 0
    return row


# ---------------------------------------------------------------- settings
def load_settings() -> dict:
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            merged = dict(DEFAULT_SETTINGS)
            merged.update({k: v for k, v in data.items() if k in DEFAULT_SETTINGS})
            return merged
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return dict(DEFAULT_SETTINGS)


def save_settings(patch: dict) -> dict:
    settings = load_settings()
    for key, value in (patch or {}).items():
        if key not in DEFAULT_SETTINGS:
            raise ValueError(f"Unknown setting: {key}.")
        settings[key] = value
    if int(settings["poll_floor_sec"]) < 10:
        raise ValueError("poll_floor_sec cannot be below 10 — the YouTube quota only allows ~5.5 hours of polling a day at 10 s.")
    if float(settings["spike_multiplier"]) <= 0:
        raise ValueError("spike_multiplier must be above 0.")
    if int(settings["spike_min_per_10s"]) < 1:
        raise ValueError("spike_min_per_10s must be at least 1.")
    if int(settings["max_concurrent"]) < 1 or int(settings["max_per_user"]) < 1:
        raise ValueError("Caps must be at least 1.")
    if int(settings["max_hours_per_session"]) < 1:
        raise ValueError("max_hours_per_session must be at least 1.")
    _atomic_write(_settings_path(), json.dumps(settings, indent=2))
    return settings


# ---------------------------------------------------------------- quota ledger
def _empty_quota(date: str) -> dict:
    # "videos_insert" is the SEPARATE videos.insert bucket (100/day):
    # it is tracked in this same ledger file but NEVER added to
    # total_units, which is the shared 10,000-unit budget.
    return {"date_pacific": date, "total_units": 0, "videos_insert": 0,
            "by_method": {}, "events": []}


def load_quota() -> dict:
    """Today's ledger (Pacific midnight reset). A local estimate —
    Google Cloud Console is the truth."""
    today = _pacific_today()
    try:
        data = json.loads(_quota_path().read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("date_pacific") == today:
            return data
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return _empty_quota(today)


def _save_quota(ledger: dict) -> None:
    _atomic_write(_quota_path(), json.dumps(ledger, indent=2))


def record_quota(method: str, units: int) -> dict:
    """Record units spent. Returns the updated ledger."""
    ledger = load_quota()
    ledger["total_units"] = int(ledger.get("total_units") or 0) + int(units)
    by_method = ledger.setdefault("by_method", {})
    by_method[method] = int(by_method.get(method) or 0) + int(units)
    events = ledger.setdefault("events", [])
    events.append({"ts": int(_now()), "method": method, "units": int(units)})
    ledger["events"] = events[-500:]
    _save_quota(ledger)
    return ledger


def record_videos_insert() -> dict:
    """Record one videos.insert upload in its OWN 100/day bucket.
    The shared total_units is NOT touched — uploads do not consume
    chat-polling quota."""
    ledger = load_quota()
    ledger["videos_insert"] = int(ledger.get("videos_insert") or 0) + 1
    by_method = ledger.setdefault("by_method", {})
    by_method["videos.insert"] = int(by_method.get("videos.insert") or 0) + 1
    events = ledger.setdefault("events", [])
    events.append({"ts": int(_now()), "method": "videos.insert", "units": 1})
    ledger["events"] = events[-500:]
    _save_quota(ledger)
    return ledger


def videos_insert_used() -> int:
    """Today's videos.insert count (own 100/day bucket)."""
    return int(load_quota().get("videos_insert") or 0)


def quota_stop_at(settings: dict | None = None) -> int:
    settings = settings or load_settings()
    limit = int(settings.get("quota_daily_limit") or QUOTA_DAILY_LIMIT)
    pct = int(settings.get("quota_stop_pct") or 90)
    return limit * pct // 100


# ---------------------------------------------------------------- gates
def live_watch_feature_id() -> str | None:
    """The beta feature id for the feature NAMED 'live_watch'.
    beta.create_feature() takes a name and mints a random id, so the
    lookup is by name — never auto-create here."""
    for feature in beta_mod.list_features():
        if str(feature.get("name") or "").strip().lower() == FEATURE_NAME:
            return str(feature.get("id"))
    return None


def has_beta_access(email: str) -> bool:
    feature_id = live_watch_feature_id()
    if not feature_id:
        return False
    return beta_mod.user_has_beta_access(email, feature_id)


def plan_allows(email: str) -> bool:
    """Studio Pro + Enterprise only, and only when the plan's
    live_watch field is on."""
    try:
        plan = subscriptions_mod.effective_plan(email)
    except Exception:  # noqa: BLE001 - unknown user reads as no access
        return False
    return plan.slug in ("studio-pro", "enterprise") and bool(getattr(plan, "live_watch", False))


def _require_beta_and_plan(email: str) -> None:
    if not has_beta_access(email):
        raise HTTPException(status_code=403,
                            detail="Live Watch is not enabled for your account yet.")
    if not plan_allows(email):
        raise HTTPException(status_code=422,
                            detail="Live Watch is not on your plan yet — Studio Pro and Enterprise include it.")


# ---------------------------------------------------------------- auto-publish (8C)
def resolve_auto_publish(requested: bool, stream_channel_id: str,
                         own_channel_id: str) -> tuple[bool, bool, str | None]:
    """Decide the session's effective auto_publish (pure, unit-tested).

    Returns (effective, forced_off, note). Auto-publish is offered
    ONLY for the user's own channel: a request for another channel's
    stream is forced off with an honest note — never a 422, so the
    watch itself still starts and cuts land as drafts. An unknown own
    channel (lookup failed) also fails safe to drafts-only."""
    if not requested:
        return False, False, None
    stream = (stream_channel_id or "").strip()
    own = (own_channel_id or "").strip()
    if own and stream and own == stream:
        return True, False, None
    if not own:
        return False, True, ("Auto-publish is off for this watch — your connected "
                             "YouTube channel could not be verified, so cuts stay as drafts.")
    return False, True, ("Auto-publish is only for your own channel's streams — "
                         "this stream is from another channel, so cuts stay as drafts.")


def upload_short(email: str, file_path: str, title: str) -> dict:
    """Upload one rendered Short to the CALLING user's own YouTube
    account (private by default — the user flips it public on
    YouTube). Test hook: when LIVE_WATCH_AUTO_PUBLISH_STUB_FILE is
    set, the upload is stubbed — one JSONL line per attempt, fake
    video id returned, nothing sent to Google. Production never sets
    that variable (same pattern as the stub yt-dlp binary)."""
    stub = os.environ.get("LIVE_WATCH_AUTO_PUBLISH_STUB_FILE")
    if stub:
        path = Path(stub)
        path.parent.mkdir(parents=True, exist_ok=True)
        fake_id = f"stub_{uuid.uuid4().hex[:11]}"
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": int(_now()), "email": email,
                                "file": file_path, "title": title,
                                "video_id": fake_id}) + "\n")
        return {"video_id": fake_id, "url": f"https://youtu.be/{fake_id}",
                "title": (title or "ShortSage clip")[:100], "privacy": "private"}
    from . import youtube_publish as yt_pub_mod

    return yt_pub_mod.upload_video_as_user(
        email, file_path, title,
        description="Cut live with ShortSage Live Watch.",
        privacy="private")


def try_auto_publish_cut(session: dict, moment: dict, clip_path: str,
                         auto_cut: bool) -> bool:
    """8C: after a live cut renders successfully, publish it to the
    user's own YouTube channel when every gate holds:
    session auto_publish on AND this cut came from auto-cut mode AND
    fewer than 3 auto-published this session AND today's
    videos.insert usage is under 90. Otherwise the cut stays a draft
    and the reason is recorded on the moment. Never raises — a failed
    upload never un-cuts a good Short, and auto-publish costs no
    extra ShortSage credit (the cut's 1 clip was already settled).
    Returns True only when an upload actually happened."""
    if not session.get("auto_publish"):
        return False
    if not auto_cut:
        # Manual cuts never auto-publish (8C decision): the opt-in is
        # for auto-cut mode only; a manual cut is published by hand
        # from the project clips, as before.
        return False
    settings = load_settings()
    cap = int(settings.get("auto_publish_cap") or 3)
    published = int(session.get("auto_published") or 0)
    if published >= cap:
        moment["auto_publish_note"] = (
            f"Auto-publish limit reached for this session ({cap} Shorts) — "
            "this cut stays a draft.")
        save_session(session)
        return False
    if videos_insert_used() >= VIDEOS_INSERT_STOP_AT:
        moment["auto_publish_note"] = "upload quota full today"
        save_session(session)
        return False
    try:
        result = upload_short(session["user_email"], clip_path,
                              str(moment.get("title") or "Live moment"))
    except Exception as e:  # noqa: BLE001 - a failed upload never un-cuts the Short
        logger.warning("live-watch %s: auto-publish failed for %s: %s",
                       session["id"], moment.get("id"), e)
        moment["auto_publish_error"] = str(e)[:200]
        save_session(session)
        return False
    record_videos_insert()
    session["auto_published"] = published + 1
    moment["auto_published"] = True
    moment["youtube_video_id"] = result.get("video_id")
    moment["youtube_url"] = result.get("url")
    moment.pop("auto_publish_note", None)
    moment.pop("auto_publish_error", None)
    save_session(session)
    logger.info("live-watch %s: auto-published moment %s as %s",
                session["id"], moment.get("id"), result.get("video_id"))
    return True


# ---------------------------------------------------------------- chat spike detection (pure)
def _normalise_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def count_chat_messages(messages: list[dict], seen: dict | None = None,
                        flagged_authors: set[str] | None = None) -> tuple[int, int, dict]:
    """Count one 10 s bucket of chat messages for spike detection.
    Duplicate identical messages from one author within 30 s count
    once; messages from anti-cheat-flagged authors count zero.
    Returns (counted, raw, updated_seen). ``seen`` maps
    (author_id, normalised_text) -> last unix ts and is mutated in
    place so the caller keeps it across buckets. Raw counts are kept
    for audit; only ``counted`` feeds the spike test."""
    flagged = flagged_authors or set()
    counted = 0
    raw = 0
    now = _now()
    for msg in messages or []:
        raw += 1
        author = str(msg.get("author_id") or "")
        if author in flagged:
            continue
        key = (author, _normalise_text(str(msg.get("text") or "")))
        if seen is not None:
            last = seen.get(key)
            if last is not None and now - last < 30:
                continue
            seen[key] = now
        counted += 1
    return counted, raw, (seen if seen is not None else {})


def baseline_rate(counts: list[int]) -> float:
    """Rolling 5-minute median of per-10 s counts (0 when no history)."""
    if not counts:
        return 0.0
    return float(median(counts))


def is_spike(rate_10s: int, baseline: float, settings: dict | None = None) -> bool:
    """Spike when rate > multiplier x baseline AND rate >= minimum
    messages per 10 s (spec §2.4)."""
    settings = settings or load_settings()
    mult = float(settings.get("spike_multiplier") or 3.0)
    minimum = int(settings.get("spike_min_per_10s") or 10)
    return rate_10s >= minimum and rate_10s > mult * baseline


def flagged_author_ids() -> set[str]:
    """YouTube author ids the anti-cheat already flagged. The
    anti-cheat tracks email/device/ip identities, not YouTube
    channel ids, so today this only matches identities explicitly
    stored with a ``youtube:`` prefix — normally an empty set. The
    detector accepts the set as an argument either way."""
    out = set()
    try:
        for row in anticheat_mod.admin_summary().get("flagged", []):
            ident = str(row.get("identity") or "")
            if ident.startswith("youtube:"):
                out.add(ident[len("youtube:"):])
    except Exception:  # noqa: BLE001 - a broken anti-cheat store must not stop watching
        logger.exception("flagged_author_ids failed")
    return out


# ---------------------------------------------------------------- moment detection (pure)
def cut_window(stream_time: float, clip_sec: int = 60, latency_offset_sec: int = 20) -> tuple[float, float]:
    """Cut window for a moment at stream time T: [T-5, T+55] shifted
    back by the latency offset → [T-25, T+35] at offset 20 (spec §2.4).
    Cutting itself is 8B; 8A computes and stores the window."""
    start = float(stream_time) - 5 - float(latency_offset_sec)
    end = start + float(clip_sec)
    return (round(max(0.0, start), 2), round(end, 2))


def evaluate_moment(stream_time: float, transcript_segments: list[dict],
                    chat_rate: int, baseline: float, clip_sec: int = 60,
                    latency_offset_sec: int = 20) -> dict:
    """Decide what a chat spike becomes. The 90 s of transcript
    around the spike must pass the existing filter_low_quality() and
    the local picker must score the window >= 45. Thin transcript →
    moment recorded as ``chat_only``, NOT auto-cut. Gemini is never
    in the live loop."""
    start, end = cut_window(stream_time, clip_sec, latency_offset_sec)
    window = [s for s in (transcript_segments or [])
              if float(s.get("start") or 0) < stream_time + 45
              and float(s.get("end") or 0) > stream_time - 45]
    score = 0
    title = "Chat buzz"
    picks = []
    if window:
        # local_highlights/validate_highlights work in clip-relative
        # time: rebase the window to 0 and pass its span as duration,
        # or every pick collapses to zero length and is dropped.
        base = min(float(s.get("start") or 0) for s in window)
        span = max(float(s.get("end") or 0) for s in window) - base
        rebased = [dict(s, start=float(s.get("start") or 0) - base,
                        end=float(s.get("end") or 0) - base) for s in window]
        try:
            picks = ai_providers_mod.local_highlights(rebased, max(span, 1.0), 1)
        except Exception:  # noqa: BLE001 - a picker failure means "thin transcript"
            logger.exception("local_highlights failed during live detection")
            picks = []
        if picks:
            score = int(picks[0].get("score") or 0)
            title = str(picks[0].get("title") or title)
    substantive = bool(picks) and score >= 45
    status = "candidate" if substantive else "chat_only"
    reason = f"chat x{chat_rate / baseline:.1f} + score {score}" if baseline > 0 else f"chat {chat_rate}/10s + score {score}"
    if not substantive:
        reason += " (thin transcript — chat only, not auto-cut)"
    return {
        "id": f"mom_{uuid.uuid4().hex[:10]}",
        "stream_time": round(float(stream_time), 2),
        "title": title,
        "reason": reason,
        "status": status,
        "clip_id": None,
        "window_start": start,
        "window_end": end,
        "chat_rate": int(chat_rate),
        "chat_baseline": round(float(baseline), 2),
        "score": score,
        "created_at": _now_iso(),
    }


# ---------------------------------------------------------------- video id parsing
_YT_PATTERNS = (
    re.compile(r"[?&]v=([A-Za-z0-9_-]+)"),
    re.compile(r"youtu\.be/([A-Za-z0-9_-]+)"),
    re.compile(r"/live/([A-Za-z0-9_-]+)"),
    re.compile(r"/embed/([A-Za-z0-9_-]+)"),
    re.compile(r"/shorts/([A-Za-z0-9_-]+)"),
)


def extract_video_id(video_id: str | None, live_url: str | None) -> str:
    if video_id and str(video_id).strip():
        return str(video_id).strip()
    url = str(live_url or "").strip()
    for pattern in _YT_PATTERNS:
        m = pattern.search(url)
        if m:
            return m.group(1)
    if url and re.fullmatch(r"[A-Za-z0-9_-]+", url):
        return url
    raise ValueError("Give a live video id or a YouTube live URL.")


# ---------------------------------------------------------------- credits settle
def _settle_credits(session: dict, actual_minutes: float, reason: str) -> dict:
    """Commit actual watched minutes across the session's holds and
    release the unused remainder. Never negative. When a hold is gone
    (expired, or the server restarted), deduct_direct covers the
    remainder — the user did watch, so the cost is real."""
    actual = max(0.0, round(float(actual_minutes), 2))
    remaining = actual
    holds = list(session.get("holds") or [])
    settled_minutes = 0.0
    for hold in holds:
        if remaining <= 0:
            credits_mod.release(hold["reservation_id"])
            continue
        held_minutes = float(hold.get("minutes") or 0)
        take = min(remaining, held_minutes)
        try:
            credits_mod.commit(hold["reservation_id"], take, 0)
            settled_minutes += take
        except ValueError:
            # Hold expired/lost — deduct directly, clamped at zero by credits.
            try:
                credits_mod.deduct_direct(session["user_email"], take, 0,
                                          f"live_watch {reason}", session["id"])
                settled_minutes += take
            except Exception:  # noqa: BLE001 - never break finalisation on billing
                logger.exception("deduct_direct failed during live-watch settle")
        remaining = round(remaining - take, 2)
    if remaining > 0:
        # No hold covered this (restart mid-watch): deduct directly.
        try:
            credits_mod.deduct_direct(session["user_email"], remaining, 0,
                                      f"live_watch {reason}", session["id"])
            settled_minutes += remaining
        except Exception:  # noqa: BLE001
            logger.exception("deduct_direct failed during live-watch settle")
    session["holds"] = []
    session["minutes_watched"] = round(settled_minutes, 2)
    return {"committed_minutes": round(settled_minutes, 2)}


def _finalise(session: dict, status: str, notify_title: str, notify_body: str) -> dict:
    """End a session: settle credits, mark terminal, notify. Idempotent
    (a second call is a no-op) so the watcher thread, a stop request
    and the boot sweep can never double-settle."""
    if session.get("settled"):
        return session
    session["settled"] = True
    started = session.get("started_at")
    try:
        started_ts = datetime.fromisoformat(str(started).replace("Z", "+00:00")).timestamp()
        elapsed_min = max(0.0, (_now() - started_ts) / 60.0)
    except Exception:  # noqa: BLE001
        elapsed_min = float(session.get("minutes_watched") or 0)
    actual = max(float(session.get("minutes_watched") or 0), round(elapsed_min, 2))
    _settle_credits(session, actual, status)
    session["status"] = status
    session["ended_at"] = _now_iso()
    save_session(session)
    try:
        notifications_mod.notify_user(session["user_email"], "task", notify_title,
                                      notify_body, "/dashboard/live-watch")
    except Exception:  # noqa: BLE001 - notify never breaks finalisation
        logger.exception("live-watch end notification failed")
    return session


def stop_session(session: dict, status: str, reason: str) -> dict:
    """Stop a watching session right now (user stop, admin kill
    switch, quota/credit stop, max-hours)."""
    if session.get("status") != "watching":
        return session
    _stop_flags.setdefault(session["id"], threading.Event()).set()
    moments = len(session.get("moments") or [])
    if status == "ended":
        # Final text-only moment pass over the chat log (spec §1.4).
        try:
            added = _final_detection_pass(session)
            moments = len(session.get("moments") or [])
            logger.info("live-watch %s: final pass added %d moment(s)", session["id"], added)
        except Exception:  # noqa: BLE001 - a failed final pass never blocks ending
            logger.exception("live-watch %s: final detection pass failed", session["id"])
        # 8B: auto-cut mode cuts any pending candidate moments whose
        # footage is still in the buffer (subject to the cap), BEFORE
        # the buffer is wiped below. The enqueue snapshots the window,
        # so the queued cut survives the wipe.
        if session.get("mode") == "auto_cut":
            try:
                _auto_cut_pending(session)
            except Exception:  # noqa: BLE001 - never blocks ending
                logger.exception("live-watch %s: final auto-cut failed", session["id"])
    # 8B: stop the reader and wipe the rolling buffer immediately —
    # no captured video is kept under retention; only the Shorts
    # already cut (snapshotted at enqueue) survive.
    try:
        capture_mod.teardown_capture(session["id"])
    except Exception:  # noqa: BLE001 - teardown never blocks stopping
        logger.exception("live-watch %s: buffer teardown failed", session["id"])
    cuts = len([m for m in session.get("moments") or []
                if m.get("status") in ("cut", "cutting")])
    if status == "ended":
        title = "Stream ended"
        body = (f"Stream ended — {moments} moment(s) found, {cuts} Short(s) cut. "
                f"The live buffer was deleted; only the Shorts cut are kept.")
    elif status == "quota_paused":
        title = "Live Watch paused — YouTube quota nearly used up"
        body = ("Live Watch stopped polling: the app is at 90% of today's YouTube "
                "quota. Try again tomorrow.")
    elif reason == "out_of_credits":
        title = "Live Watch stopped — out of watch minutes"
        body = "Your watch stopped because your watch minutes ran out. Top up or upgrade to keep watching."
    elif reason == "max_hours":
        title = "Live Watch stopped — session limit reached"
        body = "Your watch stopped at the 4-hour session limit."
    else:
        title = "Live Watch stopped"
        body = f"Your watch stopped after {session.get('minutes_watched', 0)} minutes. Moments found: {moments}."
    return _finalise(session, status, title, body)


def mark_interrupted_on_boot() -> int:
    """Boot sweep: sessions still ``watching`` when the server starts
    were cut off by a restart/crash. Mark them ``interrupted`` and
    settle credits for the minutes actually watched. Called once from
    main.py after the router is wired — never auto-resume."""
    count = 0
    for session in list_sessions():
        if session.get("status") != "watching":
            continue
        # A restart kills the reader with the process: wipe the
        # buffer with the session (8B) — nothing captured is kept.
        try:
            capture_mod.teardown_capture(session["id"])
        except Exception:  # noqa: BLE001 - teardown never blocks the sweep
            logger.exception("live-watch %s: boot teardown failed", session["id"])
        _finalise(session, "interrupted",
                  "Live Watch interrupted — server restarted",
                  "Your watch was interrupted by a server restart. Minutes watched were settled; no Shorts were cut.")
        count += 1
    if count:
        logger.warning("mark_interrupted_on_boot: %d live-watch session(s) interrupted", count)
    return count


# ---------------------------------------------------------------- watcher
_stop_flags: dict[str, threading.Event] = {}
_watch_threads: dict[str, threading.Thread] = {}
_registry_lock = threading.RLock()


class _WatchCtx:
    """Per-session in-memory watcher state (not persisted)."""

    def __init__(self, session: dict, client, settings: dict):
        self.session = session
        self.client = client
        self.settings = settings
        self.buckets: list[tuple[float, int]] = []  # (bucket start ts, counted msgs)
        self.seen_dupes: dict = {}
        self.flagged = flagged_author_ids()
        self.last_detection_at = 0.0
        self.last_liveness_at = 0.0
        self.last_chat_poll_at = 0.0
        self.held_minutes = sum(float(h.get("minutes") or 0) for h in session.get("holds") or [])
        self.page_token: str | None = None
        # 8B capture state (None when the session is watch-only).
        self.capture: capture_mod.LiveReader | None = None
        self.buffer: capture_mod.RollingBuffer | None = None
        self.last_transcribed_index = -1
        self.reader_dead_ticks = 0


def _elapsed_minutes(session: dict) -> float:
    try:
        started_ts = datetime.fromisoformat(str(session["started_at"]).replace("Z", "+00:00")).timestamp()
        return max(0.0, (_now() - started_ts) / 60.0)
    except Exception:  # noqa: BLE001
        return float(session.get("minutes_watched") or 0)


def _run_detection(ctx: _WatchCtx) -> None:
    """One detection pass over the buckets since the last pass:
    rate = the busiest 10 s bucket, baseline = median of the prior
    5 minutes of buckets. A spike becomes a moment (or extends the
    previous moment when inside the de-dup window).
    The window starts at the last detection pass, NOT at
    now - detect_every_sec: the capture/STT step runs between the
    chat poll and this pass and can take longer than one interval,
    which used to drop a one-shot burst forever (its bucket was
    already outside the window when detection ran)."""
    session = ctx.session
    settings = ctx.settings
    now = _now()
    window_start = ctx.last_detection_at or (now - float(settings.get("detect_every_sec") or 60))
    recent = [(ts, n) for ts, n in ctx.buckets if ts >= window_start]
    if not recent:
        return
    rate = max(n for _, n in recent)
    history = [n for ts, n in ctx.buckets
               if ts < window_start
               and ts >= now - float(settings.get("baseline_window_sec") or 300)]
    baseline = baseline_rate(history)
    if not is_spike(rate, baseline, settings):
        return
    stream_time = now - datetime.fromisoformat(
        str(session["started_at"]).replace("Z", "+00:00")).timestamp()
    # Transcript is empty in 8A (no STT yet) — evaluate_moment then
    # records chat_only moments. 8B feeds real segments in.
    segments = []
    try:
        tpath = _sessions_dir() / f"{session['id']}.transcript.jsonl"
        if tpath.exists():
            segments = [json.loads(line) for line in tpath.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (json.JSONDecodeError, OSError):
        segments = []
    moment = evaluate_moment(stream_time, segments, rate, baseline,
                             int(session.get("clip_sec") or 60),
                             int(session.get("latency_offset_sec") or 20))
    moments = session.setdefault("moments", [])
    dedup = float(settings.get("dedup_window_sec") or 60)
    if moments and (stream_time - float(moments[-1].get("stream_time") or 0)) < dedup:
        prev = moments[-1]
        prev["window_end"] = moment["window_end"]
        prev["reason"] = moment["reason"]
        prev["chat_rate"] = max(int(prev.get("chat_rate") or 0), rate)
        prev["extended"] = True
        logger.info("live-watch %s: spike extended moment %s", session["id"], prev["id"])
    else:
        moments.append(moment)
        logger.info("live-watch %s: moment %s (%s)", session["id"], moment["id"], moment["status"])
        # 8B auto-cut: a fresh candidate moment is cut the moment it
        # is detected (spec §1.3). chat_only moments are never
        # auto-cut; a moment whose footage is already gone is marked.
        if session.get("mode") == "auto_cut" and moment["status"] == "candidate":
            _auto_cut_moment(ctx, moment)
    save_session(session)


def _auto_cut_moment(ctx: _WatchCtx, moment: dict) -> None:
    """Enqueue a live_cut for one moment (auto-cut mode only).
    Failures are recorded on the moment, never raised — a missed
    auto-cut must not kill the watch."""
    session = ctx.session
    settings = ctx.settings
    if int(session.get("auto_cut_count") or 0) >= int(settings.get("max_moments_auto_cut") or 10):
        moment["cut_error"] = "Auto-cut cap reached for this session (10 Shorts)."
        return
    if ctx.buffer is None:
        moment["cut_error"] = "Capture is unavailable for this watch — cut it manually if footage exists."
        return
    try:
        capture_mod.enqueue_live_cut(session, moment, ctx.buffer, auto=True)
    except capture_mod.FootageGoneError:
        moment["status"] = "footage_gone"
    except capture_mod.CutReservationError as e:
        moment["cut_error"] = str(e)[:200]
    except capture_mod.LiveWatchCaptureError as e:
        moment["cut_error"] = str(e)[:200]
    except Exception:  # noqa: BLE001 - an auto-cut failure never kills the watch
        logger.exception("live-watch %s: auto-cut failed for %s", session["id"], moment["id"])
        moment["cut_error"] = "Auto-cut failed — try cutting it manually."


def _buffer_from_disk(session: dict) -> capture_mod.RollingBuffer | None:
    """Rebuild the rolling-buffer view from the session's buffer dir
    (index.jsonl on disk). Returns None when there is no buffer."""
    try:
        started_ts = datetime.fromisoformat(
            str(session["started_at"]).replace("Z", "+00:00")).timestamp()
        base = 0.0
        if session.get("capture_started_at"):
            base = max(0.0, float(session["capture_started_at"]) - started_ts)
        buf = capture_mod.RollingBuffer(session["id"], base_offset_sec=base)
        return buf if buf.segment_count() > 0 else None
    except Exception:  # noqa: BLE001 - no buffer is a normal state
        return None


def _auto_cut_pending(session: dict) -> int:
    """Stream-end finalisation (spec §1.4 step 2): cut every still-
    pending candidate moment whose footage is in the buffer, subject
    to the per-session auto-cut cap. Returns how many cuts enqueued."""
    settings = load_settings()
    buf = _buffer_from_disk(session)
    if buf is None:
        return 0
    count = 0
    for moment in list(session.get("moments") or []):
        if moment.get("status") != "candidate":
            continue
        if int(session.get("auto_cut_count") or 0) >= int(settings.get("max_moments_auto_cut") or 10):
            break
        try:
            capture_mod.enqueue_live_cut(session, moment, buf, auto=True)
            count += 1
        except capture_mod.FootageGoneError:
            moment["status"] = "footage_gone"
        except (capture_mod.CutReservationError, capture_mod.LiveWatchCaptureError) as e:
            moment["cut_error"] = str(e)[:200]
    if count:
        save_session(session)
    return count


def _final_detection_pass(session: dict) -> int:
    """Stream-end final moment pass (spec §1.4 step 1): one text-only
    pass over the whole chat log (+ whatever transcript exists),
    so a burst from the last minutes still lands in the feed. A
    spike within the de-dup window of an existing moment is skipped,
    never duplicated. Returns how many moments were added."""
    settings = load_settings()
    try:
        lines = (_sessions_dir() / f"{session['id']}.chat.jsonl").read_text(
            encoding="utf-8").splitlines()
        rows = [json.loads(line) for line in lines if line.strip()]
    except (OSError, json.JSONDecodeError):
        return 0
    if not rows:
        return 0
    try:
        started_ts = datetime.fromisoformat(
            str(session["started_at"]).replace("Z", "+00:00")).timestamp()
    except Exception:  # noqa: BLE001
        return 0
    segments = []
    try:
        tpath = _sessions_dir() / f"{session['id']}.transcript.jsonl"
        if tpath.exists():
            segments = [json.loads(line) for line in
                        tpath.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (json.JSONDecodeError, OSError):
        segments = []
    buckets: dict[int, list[dict]] = {}
    for row in rows:
        buckets.setdefault(int(row.get("ts") or 0) // 10, []).append(row)
    seen: dict = {}
    flagged = flagged_author_ids()
    counts: dict[int, int] = {}
    for key in sorted(buckets):
        counted, _, _ = count_chat_messages(buckets[key], seen, flagged)
        counts[key] = counted
    moments = session.setdefault("moments", [])
    dedup = float(settings.get("dedup_window_sec") or 60)
    baseline_window = float(settings.get("baseline_window_sec") or 300)
    added = 0
    for key in sorted(counts):
        rate = counts[key]
        hist = [counts[x] for x in sorted(counts)
                if x < key and (key - x) * 10 <= baseline_window]
        if not is_spike(rate, baseline_rate(hist), settings):
            continue
        stream_time = key * 10 - started_ts
        if any(abs(stream_time - float(m.get("stream_time") or 0)) < dedup
               for m in moments):
            continue
        moments.append(evaluate_moment(
            stream_time, segments, rate, baseline_rate(hist),
            int(session.get("clip_sec") or 60),
            int(session.get("latency_offset_sec") or 20)))
        added += 1
    if added:
        save_session(session)
    return added


def _watch_tick(ctx: _WatchCtx) -> str:
    """One watcher iteration (~10 s of wall time in production).
    Returns 'watching' while the session continues, else the terminal
    status it reached. Pure enough for unit tests: drive it with a
    stub client and a fake clock."""
    session = ctx.session
    settings = ctx.settings
    now = _now()
    if session.get("status") != "watching":
        return str(session.get("status"))
    if _stop_flags.get(session["id"]) is not None and _stop_flags[session["id"]].is_set():
        stop_session(session, "stopped", "user_stop")
        return "stopped"
    # Max session length.
    if _elapsed_minutes(session) >= float(settings.get("max_hours_per_session") or 4) * 60:
        stop_session(session, "stopped", "max_hours")
        return "stopped"
    # Quota guard first: at 90% stop polling before ANY further call.
    ledger = load_quota()
    if int(ledger.get("total_units") or 0) + QUOTA_CHAT_PAGE > quota_stop_at(settings):
        stop_session(session, "quota_paused", "quota")
        return "quota_paused"
    # Liveness check every 60 s (1 unit).
    if now - ctx.last_liveness_at >= 60:
        ctx.last_liveness_at = now
        try:
            info = ctx.client.videos_list(session["video_id"])
            record_quota("videos.list", QUOTA_VIDEOS_LIST)
            session["quota_used"] = int(session.get("quota_used") or 0) + QUOTA_VIDEOS_LIST
            if info.get("actual_end_time"):
                stop_session(session, "ended", "stream_ended")
                return "ended"
            if not info.get("is_live"):
                stop_session(session, "ended", "stream_ended")
                return "ended"
        except LiveWatchYouTubeError as e:
            if e.status == 404:
                # One re-check, then treat as ended (spec §2.3 step 2).
                try:
                    info = ctx.client.videos_list(session["video_id"])
                    record_quota("videos.list", QUOTA_VIDEOS_LIST)
                    session["quota_used"] = int(session.get("quota_used") or 0) + QUOTA_VIDEOS_LIST
                    if info.get("actual_end_time") or not info.get("is_live"):
                        stop_session(session, "ended", "stream_ended")
                        return "ended"
                except LiveWatchYouTubeError:
                    stop_session(session, "ended", "stream_ended")
                    return "ended"
            else:
                logger.warning("live-watch %s: liveness check failed: %s", session["id"], e)
    # Chat poll (5 units/page). Respect the API's polling interval,
    # never faster than the 10 s floor.
    try:
        page = ctx.client.live_chat_messages(session["live_chat_id"], ctx.page_token)
    except LiveWatchYouTubeError as e:
        if e.status == 404:
            # Chat gone/disabled: one re-check, then treat as ended
            # (spec §2.3 step 2).
            try:
                page = ctx.client.live_chat_messages(session["live_chat_id"], ctx.page_token)
            except LiveWatchYouTubeError:
                stop_session(session, "ended", "stream_ended")
                return "ended"
        else:
            logger.warning("live-watch %s: chat poll failed: %s", session["id"], e)
            return "watching"
    record_quota("liveChatMessages.list", QUOTA_CHAT_PAGE)
    session["quota_used"] = int(session.get("quota_used") or 0) + QUOTA_CHAT_PAGE
    ctx.page_token = page.get("next_page_token")
    messages = page.get("messages") or []
    counted, raw, _ = count_chat_messages(messages, ctx.seen_dupes, ctx.flagged)
    ctx.buckets.append((now, counted))
    ctx.buckets = [(ts, n) for ts, n in ctx.buckets if ts >= now - 360]
    history = [n for ts, n in ctx.buckets[:-1]
               if ts >= now - float(settings.get("baseline_window_sec") or 300)]
    session["chat_rate_last_10s"] = counted
    session["chat_rate_baseline"] = round(baseline_rate(history), 2)
    session["chat_raw_last_10s"] = raw
    for msg in messages:
        _append_jsonl(session["id"], "chat", {
            "ts": int(now), "author_id": msg.get("author_id"),
            "author_name": msg.get("author_name"), "text": msg.get("text")})
    # 8B capture step (no-op when the session is watch-only): new
    # segments -> tiny STT -> transcript, then prune past 180 s.
    if ctx.capture is not None and ctx.buffer is not None:
        try:
            alive = capture_mod.capture_tick(ctx, now=now)
        except Exception:  # noqa: BLE001 - a capture failure never kills the watch
            logger.exception("live-watch %s: capture tick failed", session["id"])
            alive = True
        if not alive:
            ctx.reader_dead_ticks += 1
            if ctx.reader_dead_ticks >= capture_mod.READER_DEAD_TICKS:
                logger.warning("live-watch %s: reader dead for 120 s — interrupting",
                               session["id"])
                stop_session(session, "interrupted", "capture_lost")
                return "interrupted"
        else:
            ctx.reader_dead_ticks = 0
    # Credits top-up: when the hold nearly runs out, reserve 60 more.
    # If the balance cannot cover it, stop honestly — never negative.
    # Weekly-only: credits.reserve() never raises (check_available
    # always True), so the reserve alone cannot stop a session with
    # no minutes left. Consult the balance directly first — the same
    # balance the start gate uses — and stop when nothing remains.
    elapsed = _elapsed_minutes(session)
    session["minutes_watched"] = round(elapsed, 2)
    if elapsed >= ctx.held_minutes - 1 and ctx.held_minutes > 0:
        try:
            _bal = credits_mod.get_balance(session["user_email"])
            if float(_bal.get("minutes_remaining") or 0) <= 0:
                stop_session(session, "stopped", "out_of_credits")
                return "stopped"
        except Exception:  # noqa: BLE001 - a balance read failure never blocks the top-up attempt
            logger.exception("live-watch %s: balance read failed before top-up", session["id"])
        try:
            res = credits_mod.reserve(session["user_email"],
                                      int(settings.get("hold_minutes") or 60),
                                      0, "live_watch top-up", session["id"])
            session.setdefault("holds", []).append(
                {"reservation_id": res["id"], "minutes": float(res["minutes"])})
            ctx.held_minutes += float(res["minutes"])
        except ValueError:
            stop_session(session, "stopped", "out_of_credits")
            return "stopped"
    # Moment detection every detect_every_sec.
    if now - ctx.last_detection_at >= float(settings.get("detect_every_sec") or 60):
        ctx.last_detection_at = now
        _run_detection(ctx)
    save_session(session)
    return "watching"


def _watch_loop(session_id: str) -> None:
    session = load_session(session_id)
    if session is None:
        return
    settings = load_settings()
    try:
        client = get_youtube_client(session["user_email"])
    except LiveWatchYouTubeError as e:
        logger.warning("live-watch %s: no YouTube client: %s", session_id, e)
        stop_session(session, "stopped", "no_client")
        return
    ctx = _WatchCtx(session, client, settings)
    # 8B: start the ffmpeg live reader when the session resolved a
    # manifest at Start. A reader that cannot start leaves the watch
    # running watch-only (chat + moments still work) with an honest
    # capture_status — the user is told, and cuts answer 422.
    if session.get("capture_enabled") and session.get("manifest_video_url"):
        try:
            started_ts = datetime.fromisoformat(
                str(session["started_at"]).replace("Z", "+00:00")).timestamp()
            reader = capture_mod.LiveReader()
            reader.start(session["id"], str(session["manifest_video_url"]),
                         str(session.get("manifest_audio_url") or "") or None)
            capture_mod.register_reader(session["id"], reader)
            base = max(0.0, float(reader.started_wall or _now()) - started_ts)
            buf = capture_mod.RollingBuffer(session["id"], base_offset_sec=base)
            ctx.capture = reader
            ctx.buffer = buf
            session["capture_started_at"] = reader.started_wall
            session["capture_status"] = "active"
            save_session(session)
        except capture_mod.LiveWatchCaptureError as e:
            logger.warning("live-watch %s: reader failed to start: %s", session_id, e)
            session["capture_enabled"] = False
            session["capture_status"] = "unavailable"
            session["capture_note"] = str(e)[:200]
            save_session(session)
    poll = max(10, int(settings.get("poll_floor_sec") or 10))
    while True:
        try:
            status = _watch_tick(ctx)
        except Exception:  # noqa: BLE001 - a tick failure never kills the watch silently
            logger.exception("live-watch %s: tick failed", session_id)
            status = "watching"
        if status != "watching":
            return
        session = load_session(session_id) or session
        ctx.session = session
        if _stop_flags.get(session_id) is not None and _stop_flags[session_id].is_set():
            stop_session(session, "stopped", "user_stop")
            return
        _sleep(poll)


def _start_watcher(session: dict) -> None:
    with _registry_lock:
        flag = _stop_flags.setdefault(session["id"], threading.Event())
        flag.clear()
        existing = _watch_threads.get(session["id"])
        if existing is not None and existing.is_alive():
            return
        thread = threading.Thread(target=_watch_loop, args=(session["id"],), daemon=True)
        _watch_threads[session["id"]] = thread
        thread.start()


# ---------------------------------------------------------------- router
router = APIRouter()


def _current_user(x_user_email: str | None = Header(default=None, alias="X-User-Email"),
                  authorization: str | None = Header(default=None)) -> str:
    # Deferred import: main.py imports this router, so importing main
    # at module load would be circular. At request time main is loaded.
    from .main import _identity_email

    return _identity_email(x_user_email, authorization)


def _admin(request: Request) -> str:
    from .main import require_admin

    return require_admin(request)


class StartRequest(BaseModel):
    video_id: str | None = None
    live_url: str | None = None
    mode: str = "manual"
    auto_publish: bool = False
    clip_sec: int = 60
    latency_offset_sec: int = 20
    acknowledged: bool = False
    project_id: str | None = None


class SettingsPatch(BaseModel):
    poll_floor_sec: int | None = None
    detect_every_sec: int | None = None
    spike_multiplier: float | None = None
    spike_min_per_10s: int | None = None
    baseline_window_sec: int | None = None
    dedup_window_sec: int | None = None
    max_concurrent: int | None = None
    max_per_user: int | None = None
    max_hours_per_session: int | None = None
    max_moments_auto_cut: int | None = None
    auto_publish_cap: int | None = None
    quota_daily_limit: int | None = None
    quota_stop_pct: int | None = None
    hold_minutes: int | None = None


def _get_owned(session_id: str, email: str) -> dict:
    session = load_session(session_id)
    if session is None or session.get("user_email") != email:
        raise HTTPException(status_code=404, detail="Live Watch session not found.")
    return session


@router.post("/api/live-watch/start", status_code=202)
def start_watch(body: StartRequest, email: str = Header(default="", alias="X-User-Email"),
                authorization: str | None = Header(default=None)) -> dict:
    # Auth first (same rule as the rest of the API: Bearer wins, else
    # the local-dev X-User-Email fallback when Supabase is unconfigured).
    email = _current_user(email or None, authorization)
    _require_beta_and_plan(email)
    if not body.acknowledged:
        raise HTTPException(status_code=422, detail="Please acknowledge the warning before starting a watch.")
    if body.mode not in ("manual", "auto_cut"):
        raise HTTPException(status_code=422, detail="mode must be 'manual' or 'auto_cut'.")
    if body.clip_sec not in CLIP_SECONDS:
        raise HTTPException(status_code=422, detail="clip_sec must be one of 15, 30, 60, 90, 120, 180.")
    try:
        video_id = extract_video_id(body.video_id, body.live_url)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if connections_mod.get_youtube_tokens(email) is None:
        raise HTTPException(status_code=422, detail="Connect YouTube first — Live Watch needs your YouTube connection.")
    settings = load_settings()
    if len(active_sessions(email)) >= int(settings.get("max_per_user") or 1):
        raise HTTPException(status_code=429, detail="You already have an active watch — stop it before starting another.")
    if len(active_sessions()) >= int(settings.get("max_concurrent") or 2):
        raise HTTPException(status_code=429, detail="Too many live watches are running right now — try again later.")
    ledger = load_quota()
    if int(ledger.get("total_units") or 0) + START_MIN_QUOTA_UNITS > quota_stop_at(settings):
        raise HTTPException(status_code=429, detail="YouTube quota nearly used up today — try again tomorrow.")
    # Live check (1 unit, recorded only when the video IS live — a
    # rejected non-live video spends no chat quota and no session).
    try:
        client = get_youtube_client(email)
        info = client.videos_list(video_id)
    except LiveWatchYouTubeError as e:
        if e.status == 404:
            raise HTTPException(status_code=422, detail=f"That video was not found: {video_id}.") from e
        raise HTTPException(status_code=422, detail=f"Could not check this live stream right now: {e}") from e
    if not info.get("is_live"):
        raise HTTPException(status_code=422, detail="That video is not live right now — Live Watch only watches live streams.")
    if not info.get("live_chat_id"):
        raise HTTPException(status_code=422, detail="That live stream has no live chat to watch.")
    record_quota("videos.list", QUOTA_VIDEOS_LIST)
    # 8C: auto-publish is own-channel only. When requested, look up
    # the user's own channel id (channels.list, 1 unit) and compare
    # with the stream's channel. A non-own stream forces auto_publish
    # off with an honest note — never a 422, so the watch still starts
    # and cuts land as drafts. A failed lookup fails safe to drafts.
    auto_publish = False
    auto_publish_forced_off = False
    auto_publish_note: str | None = None
    own_channel_id = ""
    if body.auto_publish:
        try:
            own_channel_id = str(client.channels_mine().get("channel_id") or "")
            record_quota("channels.list", QUOTA_VIDEOS_LIST)
        except LiveWatchYouTubeError as e:
            logger.warning("live-watch: own-channel lookup failed for %s: %s", email, e)
            own_channel_id = ""
        auto_publish, auto_publish_forced_off, auto_publish_note = resolve_auto_publish(
            True, str(info.get("channel_id") or ""), own_channel_id)
    # 8B: resolve the live manifest (yt-dlp --get-url — outputs ONLY
    # manifest URLs, downloads nothing). Unresolvable -> honest 422:
    # no credits spent, no session. In test mode (fake YouTube base
    # URL, no explicit yt-dlp binary) resolve_manifest returns None
    # and the session runs watch-only, exactly like 8A.
    manifest = None
    try:
        manifest = capture_mod.resolve_manifest(
            f"https://www.youtube.com/watch?v={video_id}")
    except capture_mod.LiveWatchCaptureError as e:
        raise HTTPException(
            status_code=422,
            detail=f"Could not open this live stream right now — {e}") from e
    # Credits: hold min(60, remaining); 402 only on a zero balance.
    balance = credits_mod.get_balance(email)
    remaining = float(balance.get("minutes_remaining") or 0)
    hold_minutes = int(settings.get("hold_minutes") or 60)
    if remaining <= 0:
        raise HTTPException(status_code=402, detail={
            "message": "Not enough watch minutes to start — top up or upgrade.",
            "shortfall_minutes": float(hold_minutes),
            "minutes_remaining": 0.0,
        })
    hold = min(hold_minutes, int(remaining)) if remaining < hold_minutes else hold_minutes
    try:
        res = credits_mod.reserve(email, float(hold), 0, "live_watch start", None)
    except ValueError:
        raise HTTPException(status_code=402, detail={
            "message": "Not enough watch minutes to start — top up or upgrade.",
            "shortfall_minutes": round(float(hold_minutes) - remaining, 2),
            "minutes_remaining": round(remaining, 2),
        }) from None
    session_id = f"lw_{uuid.uuid4().hex[:12]}"
    # 8B: live cuts are normal clip records, so the session gets a
    # project to hold them (unless the caller attached one). The
    # record is best-effort — a missing project never blocks a watch.
    project_id = body.project_id or session_id
    if body.project_id is None:
        try:
            from . import projects as projects_mod

            projects_mod.create_project(
                project_id,
                f"Live Watch: {info.get('channel_title') or video_id}",
                subscriptions_mod.effective_plan(email).slug,
                user_email=email)
        except Exception:  # noqa: BLE001 - project record is best-effort
            logger.exception("live-watch %s: project record failed", session_id)
    session = {
        "id": session_id,
        "user_email": email,
        "project_id": project_id,
        "video_id": video_id,
        "channel_id": info.get("channel_id") or "",
        "channel_title": info.get("channel_title") or "",
        "live_chat_id": info.get("live_chat_id") or "",
        "capture": "live_buffer",
        "buffer_sec": 180,
        "segment_sec": 10,
        "capture_enabled": bool(manifest),
        "capture_status": "active" if manifest else "unavailable",
        "capture_note": (None if manifest else
                         "Capture is unavailable in test mode — this watch records moments only."),
        "capture_started_at": None,
        "manifest_video_url": (manifest or {}).get("video_url"),
        "manifest_audio_url": (manifest or {}).get("audio_url"),
        "auto_cut_count": 0,
        "stt_chunks": 0,
        "stt_last_sec": None,
        "stt_avg_sec": None,
        "stt_timings": [],
        "transcript_language": None,
        "buffer_segments": 0,
        "status": "watching",
        "mode": body.mode,
        "auto_publish": auto_publish,
        "auto_publish_requested": bool(body.auto_publish),
        "auto_publish_forced_off": auto_publish_forced_off,
        "auto_publish_note": auto_publish_note,
        "own_channel_id": own_channel_id,
        "latency_offset_sec": int(body.latency_offset_sec),
        "clip_sec": int(body.clip_sec),
        "started_at": _now_iso(),
        "ended_at": None,
        "quota_used": QUOTA_VIDEOS_LIST,
        "reservation_id": res["id"],
        "holds": [{"reservation_id": res["id"], "minutes": float(res["minutes"])}],
        "minutes_watched": 0.0,
        "moments": [],
        "auto_published": 0,
        "acknowledged": True,
        "settled": False,
        "chat_rate_last_10s": 0,
        "chat_rate_baseline": 0.0,
        "chat_raw_last_10s": 0,
        "warning_text": WARNING_TEXT,
    }
    save_session(session)
    _start_watcher(session)
    out = _public(session, email)
    if auto_publish_forced_off and auto_publish_note:
        out["note"] = auto_publish_note
    return out


@router.get("/api/live-watch")
def list_my_sessions(email: str = Header(default="", alias="X-User-Email"),
                     authorization: str | None = Header(default=None)) -> dict:
    email = _current_user(email or None, authorization)
    _require_beta_and_plan(email)
    return {"sessions": [_public(s, email) for s in list_sessions(email)],
            "quota": load_quota(), "quota_stop_at": quota_stop_at()}


@router.get("/api/live-watch/{session_id}")
def get_session(session_id: str, email: str = Header(default="", alias="X-User-Email"),
                authorization: str | None = Header(default=None)) -> dict:
    email = _current_user(email or None, authorization)
    _require_beta_and_plan(email)
    session = _get_owned(session_id, email)
    out = _public(session, email)
    out["quota"] = load_quota()
    out["quota_stop_at"] = quota_stop_at()
    return out


@router.get("/api/live-watch/{session_id}/stream")
async def session_stream(session_id: str, email: str = Header(default="", alias="X-User-Email"),
                         authorization: str | None = Header(default=None)):
    email = _current_user(email or None, authorization)
    _require_beta_and_plan(email)
    session = _get_owned(session_id, email)

    async def gen():
        last = None
        idle_since = time.time()
        while True:
            current = load_session(session_id)
            if current is None:
                yield 'event: error\ndata: {"detail": "Session not found"}\n\n'
                return
            snap = _public(current, email)
            payload = json.dumps(snap)
            if payload != last:
                last = payload
                idle_since = time.time()
                yield f"event: session\ndata: {payload}\n\n"
            if current.get("status") in TERMINAL_STATUSES:
                return
            if time.time() - idle_since > 15:
                idle_since = time.time()
                yield ": heartbeat\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/api/live-watch/{session_id}/stop")
def stop_my_session(session_id: str, email: str = Header(default="", alias="X-User-Email"),
                    authorization: str | None = Header(default=None)) -> dict:
    email = _current_user(email or None, authorization)
    _require_beta_and_plan(email)
    session = _get_owned(session_id, email)
    if session.get("status") != "watching":
        return _public(session, email)
    return _public(stop_session(session, "stopped", "user_stop"), email)


@router.post("/api/live-watch/{session_id}/moments/{moment_id}/cut")
def cut_moment(session_id: str, moment_id: str,
               email: str = Header(default="", alias="X-User-Email"),
               authorization: str | None = Header(default=None)) -> dict:
    email = _current_user(email or None, authorization)
    _require_beta_and_plan(email)
    session = _get_owned(session_id, email)
    moment = next((m for m in session.get("moments") or [] if m.get("id") == moment_id), None)
    if moment is None:
        raise HTTPException(status_code=404, detail="Moment not found.")
    if moment.get("status") == "dismissed":
        raise HTTPException(status_code=422, detail="That moment was dismissed.")
    if moment.get("status") == "cut":
        return {**_public(session, email), "detail": "That moment was already cut.",
                "clip_id": moment.get("clip_id")}
    if moment.get("status") == "cutting":
        return {**_public(session, email), "detail": "That moment is already cutting.",
                "job_id": moment.get("job_id")}
    # 8B: real cut — snapshot the window out of the rolling buffer
    # and enqueue a live_cut job. A moment whose footage has already
    # been pruned fails honestly: footage gone, missed live.
    buf = _buffer_from_disk(session)
    if buf is None:
        raise HTTPException(
            status_code=422,
            detail="Footage gone — missed live. The rolling buffer only holds the last ~3 minutes.")
    try:
        result = capture_mod.enqueue_live_cut(session, moment, buf)
    except capture_mod.FootageGoneError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except capture_mod.CutReservationError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except capture_mod.LiveWatchCaptureError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    # A fresh cut is 202 (work accepted); the already-cut /
    # already-cutting branches above return plain dicts, i.e. 200.
    # NOTE: do NOT put status_code=202 on the route decorator — it
    # would force 202 on those branches too (caught by run 7).
    return JSONResponse(
        status_code=202,
        content={**_public(session, email), **result})


@router.post("/api/live-watch/{session_id}/moments/{moment_id}/dismiss")
def dismiss_moment(session_id: str, moment_id: str,
                   email: str = Header(default="", alias="X-User-Email"),
                   authorization: str | None = Header(default=None)) -> dict:
    email = _current_user(email or None, authorization)
    _require_beta_and_plan(email)
    session = _get_owned(session_id, email)
    moments = session.get("moments") or []
    moment = next((m for m in moments if m.get("id") == moment_id), None)
    if moment is None:
        raise HTTPException(status_code=404, detail="Moment not found.")
    if moment.get("status") in ("cut", "cutting"):
        # The Short already exists (or is being made) — dismissing it
        # would silently do nothing (the merge keeps "cut"), so fail
        # honestly instead.
        raise HTTPException(
            status_code=422,
            detail="That moment was already cut — the Short exists.")
    moment["status"] = "dismissed"
    save_session(session)
    return _public(session, email)


@router.get("/api/admin/live-watch")
def admin_list(request: Request) -> dict:
    _admin(request)
    sessions = list_sessions()
    return {"sessions": sessions, "active_count": len([s for s in sessions if s.get("status") == "watching"]),
            "quota": load_quota(), "quota_stop_at": quota_stop_at(),
            "settings": load_settings(), "feature_id": live_watch_feature_id()}


@router.post("/api/admin/live-watch/{session_id}/stop")
def admin_stop(session_id: str, request: Request) -> dict:
    _admin(request)
    session = load_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Live Watch session not found.")
    if session.get("status") != "watching":
        return session
    return stop_session(session, "stopped", "admin_kill")


@router.get("/api/admin/live-watch/settings")
def admin_get_settings(request: Request) -> dict:
    _admin(request)
    return load_settings()


@router.patch("/api/admin/live-watch/settings")
def admin_patch_settings(body: SettingsPatch,
                         request: Request) -> dict:
    _admin(request)
    try:
        return save_settings(body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
