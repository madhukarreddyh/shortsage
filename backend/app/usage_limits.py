"""Weekly-only usage limits + fair-use safety limits (2026-11-23).

WEEKLY-ONLY (2026-11-23): the usage limit is ONE number --
weekly_minutes on the plan. There is no daily minute limit and no
monthly minute limit. The week is NOT a calendar week: it is 7 days
counted from the user's billing/renewal date (their subscription
period_start), in the user's timezone -- e.g. a user whose month
starts on the 5th has usage weeks 5th-12th, 12th-19th, 19th-26th,
26th to the next billing date. No cron job anywhere -- every read
computes the current window from `now`. The monthly credits system
(credits.py) is disabled behind the
SHORTSAGE_WEEKLY_ONLY_LIMITS flag and no longer enforces anything;
see credits.weekly_only_limits() and run_weekly_only_migration().

- Windows are computed in the USER's timezone (zoneinfo, DST-safe:
  window bounds are built in local time, never by adding 24h to a
  UTC instant). The week anchor is the local date of the
  subscription period_start; week k is anchor + 7k days, truncated
  at the next billing date (period_end) when it falls inside the
  week.
- Plan changes: an upgrade raises the week's limit right away; a
  downgrade applies at the next reset -- the limit in effect for a
  week is the highest limit the user has had that week (a per-user,
  per-week snapshot, see _week_limit_snapshot()).
- Accounting is a durable append-only ledger (usage_ledger.json):
  reserve (held while a job runs), charge (on success), release
  (on failure/cancel), topup_use (informational: how much of a
  reserve came out of the top-up pool). Used minutes inside a
  window = sum(charge) + sum(reserve) - sum(release); a reserve
  that was later charged nets to exactly the charge, because the
  charge path writes a release of the full reserve first. Charge
  rows taken from a bucket carry `bucket_id` (Task 3).
- Top-up minutes live in minute_buckets (topups.py -- the single
  source of truth since Task 3), spent earliest-expiry-first.
  They are spent ONLY for the part of a job above the weekly
  limit. A reserve records its `bucket_allocations` so a release
  returns the minutes to the SAME buckets, and a charge refunds the
  unspent bucket part (last allocation first). The old
  user_topup_balance.json store is migrated into buckets on first
  access and never written again.
- The retired columns (daily_minutes, processing_minutes_per_month,
  max_clips_per_video, max_clips_per_month, rollover fields) are
  NOT consulted here at all. They stay in the stored plan records
  but are unused, and are stripped from every public response
  (DEPRECATED_PUBLIC_FIELDS).

FAIR-USE SAFETY LIMITS (unchanged by the weekly-only change):
- Caps live on the plan (safety_*) with per-user overrides in the
  same user_limit_overrides.json store. Every block is logged to
  safety_events.json. Abuse flags (abuse_flags.json) are created by
  detectors but NEVER auto-ban -- an admin reviews each flag; no
  code path here bans, suspends or limits a user on its own.
- Render seconds / clips rendered today come from render_log.json,
  written when a render/trim actually finishes (render.py /
  clips_editor.py record the real wall-clock render time per clip).
  Nothing here guesses a render duration.
- The hidden clip cap (hidden_max_clips_per_project) and every
  safety value are NEVER returned by any public endpoint -- this
  module has no public serializer, and main.py strips those fields
  from GET /api/plans.

Stores: all under one data dir -- env override
SHORTSAGE_USAGE_LIMITS_DATA_DIR (None-aware form), else
backend/data. Temp-dir safe for tests.
"""
import json
import math
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import topups as topups_mod

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_USAGE_LIMITS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"

LEDGER_PATH = DATA_DIR / "usage_ledger.json"
TOPUP_PATH = DATA_DIR / "user_topup_balance.json"
OVERRIDES_PATH = DATA_DIR / "user_limit_overrides.json"
SETTINGS_PATH = DATA_DIR / "user_settings.json"
SAFETY_EVENTS_PATH = DATA_DIR / "safety_events.json"
ABUSE_FLAGS_PATH = DATA_DIR / "abuse_flags.json"
RENDER_LOG_PATH = DATA_DIR / "render_log.json"
WEEK_LIMIT_SNAPSHOTS_PATH = DATA_DIR / "weekly_limit_snapshots.json"
MIGRATION_PATH = DATA_DIR / "weekly_only_migration.json"

DEFAULT_TIMEZONE = "Asia/Kolkata"
MAX_QUEUED_JOBS = 5  # a user's jobs beyond this waiting count are rejected, not queued

_LOCK = threading.RLock()

# Fields an admin may set per user (weekly limit + safety). None
# clears the override (falls back to the plan value). reason +
# set_by are required at the API layer and stored with the
# override. daily_minutes is DELIBERATELY absent: the daily limit
# was removed (weekly-only), so a daily override is ignored.
OVERRIDE_FIELDS = (
    "weekly_minutes", "hidden_max_clips_per_project",
    "safety_max_clips_per_project", "safety_max_clips_per_day",
    "safety_max_concurrent_jobs", "safety_max_rerenders_per_clip_per_day",
    "safety_max_render_seconds_per_day",
)
SAFETY_FIELDS = OVERRIDE_FIELDS[2:]

# Never exposed in any public API response: ONLY the hidden clip
# cap and the five safety fields. weekly_minutes MUST stay public
# — the plan cards read it from GET /api/plans.
HIDDEN_FIELDS = {"hidden_max_clips_per_project"} | set(SAFETY_FIELDS)

# Retired limit columns (weekly-only): kept in the stored plan
# records but unused and NEVER shown in any public response —
# main.py strips them from GET /api/plans alongside HIDDEN_FIELDS.
DEPRECATED_PUBLIC_FIELDS = {
    "daily_minutes", "processing_minutes_per_month",
    "max_clips_per_video", "max_clips_per_month",
}


class LimitError(Exception):
    """A usage/safety block. Carries the API error shape directly:
    detail dict {code, message, resets_at, action} + HTTP status."""

    def __init__(self, code: str, message: str, resets_at: str | None = None,
                 action: str | None = None, status: int = 422,
                 queue_position: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.resets_at = resets_at
        self.action = action
        self.status = status
        self.queue_position = queue_position

    @property
    def detail(self) -> dict:
        d: dict = {"code": self.code, "message": self.message,
                   "resets_at": self.resets_at, "action": self.action}
        if self.queue_position is not None:
            d["queue_position"] = self.queue_position
        return d


# --- generic JSON store helpers -------------------------------------------

def _load_json(path: Path, empty: dict) -> dict:
    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return json.loads(json.dumps(empty))


def _save_json(path: Path, data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


# --- timezones / windows ----------------------------------------------------

def get_timezone(email: str) -> str:
    """The user's timezone, default Asia/Kolkata. An invalid stored
    value falls back to the default instead of raising."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load_json(SETTINGS_PATH, {"users": {}})
        tz = ((store.get("users") or {}).get(email) or {}).get("timezone")
    if not tz:
        return DEFAULT_TIMEZONE
    try:
        ZoneInfo(str(tz))
    except Exception:
        return DEFAULT_TIMEZONE
    return str(tz)


def set_timezone(email: str, tz: str) -> dict:
    """Validate + store a timezone. Raises ValueError for an unknown zone."""
    email = (email or "").strip().lower()
    tz = (tz or "").strip()
    try:
        ZoneInfo(tz)
    except Exception as exc:
        raise ValueError(f"Unknown timezone: {tz}.") from exc
    with _LOCK:
        store = _load_json(SETTINGS_PATH, {"users": {}})
        # Merge into the user's record — never replace it whole, or
        # saving a timezone would wipe the user's other settings
        # (delete_source_after_render and any later ones).
        user = dict((store.setdefault("users", {}).get(email) or {}))
        user["timezone"] = tz
        user["updated_at"] = _now_iso()
        store["users"][email] = user
        _save_json(SETTINGS_PATH, store)
    return {"timezone": tz}


def get_delete_source_after_render(email: str) -> bool:
    """Whether this user deletes the source video after a render
    (plans-spec §3). Default OFF — a render never deletes anything
    unless the user asked for it."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load_json(SETTINGS_PATH, {"users": {}})
        value = ((store.get("users") or {}).get(email) or {}).get(
            "delete_source_after_render")
    return value is True


def set_delete_source_after_render(email: str, enabled: bool) -> dict:
    """Store the delete-source-after-render choice. Merges into the
    user's record (same rule as set_timezone)."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load_json(SETTINGS_PATH, {"users": {}})
        user = dict((store.setdefault("users", {}).get(email) or {}))
        user["delete_source_after_render"] = bool(enabled)
        user["updated_at"] = _now_iso()
        store["users"][email] = user
        _save_json(SETTINGS_PATH, store)
    return {"delete_source_after_render": bool(enabled)}


def day_window(tz_name: str, now: datetime | None = None) -> tuple[datetime, datetime]:
    """(start, end) of the current local day, as aware UTC datetimes.
    Bounds are built in LOCAL time (midnight -> midnight), so a DST
    transition day is 23 or 25 hours long and still ends exactly at
    local midnight — never by adding 24h to a UTC instant."""
    tz = ZoneInfo(tz_name)
    local = (now or datetime.now(timezone.utc)).astimezone(tz)
    start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def billing_anchor(email: str, tz_name: str, now: datetime | None = None) -> datetime:
    """The user's billing anchor as a LOCAL midnight: the local
    date of their subscription period_start, at 00:00 in their
    timezone. The subscription record auto-provisions on first
    access (Starter), so every user has an anchor; a plan change
    or renewal moves period_start and the anchor moves with it.
    A timezone change moves the anchor's local date, which is
    exactly what "in the user's timezone" means."""
    email = (email or "").strip().lower()
    tz = ZoneInfo(tz_name)
    start: datetime | None = None
    try:
        from . import subscriptions as subscriptions_mod

        sub = subscriptions_mod.get_subscription(email)
        start = _parse_iso(sub.get("period_start"))
    except Exception:
        start = None
    if start is None:
        start = now or datetime.now(timezone.utc)
    return start.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)


def billing_week_window(email: str, tz_name: str,
                        now: datetime | None = None) -> tuple[datetime, datetime]:
    """(start, end) of the current billing-anchored usage week, as
    aware UTC datetimes. The week is 7 days counted from the
    billing anchor (see billing_anchor): week k is anchor + 7k
    days. The last week inside a billing period is truncated at
    the next billing date (period_end) when it falls inside the
    week — e.g. a user whose month starts on the 5th has weeks
    5th-12th, 12th-19th, 19th-26th, 26th to the next billing date.
    Bounds are built in LOCAL time, so a DST transition never
    shifts the reset. When the stored period has already ended
    (stale record, renewal not yet processed) the weeks simply
    keep rolling 7 days from the anchor. Never Monday."""
    email = (email or "").strip().lower()
    now = now or datetime.now(timezone.utc)
    tz = ZoneInfo(tz_name)
    anchor_local = billing_anchor(email, tz_name, now)
    anchor_date = anchor_local.date()
    now_local = now.astimezone(tz)
    days = (now_local.date() - anchor_date).days
    # A timezone change can put "now" before the anchor date — use
    # the anchor week itself rather than a negative index.
    k = 0 if days < 0 else days // 7
    start_local = anchor_local + timedelta(days=7 * k)
    end_local = start_local + timedelta(days=7)
    # Truncate at the next billing date when it falls inside this week.
    try:
        from . import subscriptions as subscriptions_mod

        sub = subscriptions_mod.get_subscription(email)
        pend = _parse_iso(sub.get("period_end"))
        if pend is not None:
            pend_local = pend.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
            if start_local < pend_local < end_local:
                end_local = pend_local
    except Exception:
        pass
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def week_window(tz_name: str, now: datetime | None = None,
                email: str | None = None) -> tuple[datetime, datetime]:
    """(start, end) of the current usage week. With an email this
    is the billing-anchored week (billing_week_window). Without
    one (legacy in-process callers only) it falls back to the old
    Monday 00:00 week — kept so a caller that does not know the
    user still gets a week, but no product path uses it."""
    if email:
        return billing_week_window(email, tz_name, now)
    tz = ZoneInfo(tz_name)
    local = (now or datetime.now(timezone.utc)).astimezone(tz)
    monday = local - timedelta(days=local.weekday())
    start_local = monday.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=7)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def _human_delta(reset_at: datetime, now: datetime) -> str:
    """'5h 20m' / '25m' / '2d 3h' until a reset instant."""
    secs = max(0, int((reset_at - now).total_seconds()))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _fmt_reset_local(reset_at: datetime, tz_name: str) -> str:
    """'Monday 12:00 am' style reset label in the user's timezone."""
    local = reset_at.astimezone(ZoneInfo(tz_name))
    hour = local.hour % 12 or 12
    ampm = "am" if local.hour < 12 else "pm"
    return f"{local.strftime('%A')} {hour}:{local.minute:02d} {ampm}"


def _fmt_reset_date(reset_at: datetime, tz_name: str) -> str:
    """'12 Nov, 12:00 am' — the actual reset date, never a weekday
    name alone. Used in the WEEKLY_LIMIT message and the UI so the
    user always sees WHEN their minutes come back."""
    local = reset_at.astimezone(ZoneInfo(tz_name))
    hour = local.hour % 12 or 12
    ampm = "am" if local.hour < 12 else "pm"
    return f"{local.day} {local.strftime('%b')}, {hour}:{local.minute:02d} {ampm}"


# --- weekly limit snapshot (downgrade at the next reset) ---------------

def _load_snapshots() -> dict:
    return _load_json(WEEK_LIMIT_SNAPSHOTS_PATH, {"users": {}})


def _save_snapshots(store: dict) -> None:
    _save_json(WEEK_LIMIT_SNAPSHOTS_PATH, store)


def effective_weekly_limit(email: str, plan=None, week_start: datetime | None = None,
                           tz_name: str | None = None,
                           now: datetime | None = None) -> float | None:
    """The weekly limit in effect for this user THIS week: the
    plan/override value, except a downgrade mid-week does not cut
    the week's allowance — the limit is the highest the user has
    had this week (upgrade adds the difference right away). The
    snapshot is stored per user per week-start and a new week
    starts fresh from the current limit. None = unlimited/custom
    (Business). Caller must hold no lock; this takes _LOCK."""
    email = (email or "").strip().lower()
    now = now or datetime.now(timezone.utc)
    if plan is None:
        from . import subscriptions as subscriptions_mod

        plan = subscriptions_mod.effective_plan(email)
    overrides = get_overrides(email)
    current = overrides.get("weekly_minutes")
    if current is None:
        current = getattr(plan, "weekly_minutes", None)
    if current is None:
        return None
    current = float(current)
    tz_name = tz_name or get_timezone(email)
    if week_start is None:
        week_start, _week_end = billing_week_window(email, tz_name, now)
    week_key = week_start.isoformat()
    with _LOCK:
        store = _load_snapshots()
        users = store.setdefault("users", {})
        rec = users.get(email) or {}
        snap_limit = rec.get("limit")
        snap_week = rec.get("week_start")
        if snap_week == week_key and snap_limit is not None:
            effective = max(float(snap_limit), current)
        else:
            effective = current
        # Prune snapshots older than 60 days on write (the file
        # stays small); keep only this user's current week.
        cutoff = now - timedelta(days=60)
        for who in list(users):
            w = (users[who] or {}).get("week_start")
            parsed = _parse_iso(w) if w else None
            if parsed is not None and parsed < cutoff:
                users.pop(who, None)
        users[email] = {"week_start": week_key, "limit": round(effective, 2),
                        "updated_at": _now_iso()}
        _save_snapshots(store)
    return round(effective, 2)


# --- migration (weekly-only) ---------------------------------------------

def run_weekly_only_migration() -> dict:
    """One-time migration to weekly-only limits (idempotent).
    - Plan-grant buckets: minute_buckets has no 'plan' source, so
      there is nothing to remove — verified here, not assumed.
    - Top-up and bonus buckets are kept exactly as they are.
    - The weekly meter starts from the current week using the
      ledger rows (no reset, no re-grant): used minutes inside the
      current billing-anchored week are whatever the ledger says.
    - The monthly credits system is disabled behind the
      SHORTSAGE_WEEKLY_ONLY_LIMITS flag (credits.weekly_only_limits)
      — its stored data is never deleted, so setting that flag to 0
      and restarting restores the old enforcement (the rollback).
    Writes weekly_only_migration.json (the log + rollback note)
    and returns the summary. Safe to call repeatedly."""
    with _LOCK:
        existing = _load_json(MIGRATION_PATH, {})
        if existing.get("migrated") is True:
            return dict(existing)
        try:
            # Read minute_buckets.json directly: topups has no
            # list-all function, and create_bucket only accepts
            # sources in topups.SOURCES (no "plan" source), so a
            # plan-grant bucket can only exist if it was written by
            # hand — scan for it anyway, never assume.
            buckets_path = topups_mod.BUCKETS_PATH
            store = json.loads(buckets_path.read_text()) if buckets_path.exists() else {"buckets": []}
            buckets = list(store.get("buckets") or [])
        except Exception:
            buckets = []
        plan_grant = [b for b in buckets if (b.get("source") or "") == "plan"]
        kept = [b for b in buckets if (b.get("source") or "") != "plan"]
        # Ledger rows inside any user's current billing-anchored
        # week right now (these are the minutes the weekly meter
        # starts from — no rows are rewritten).
        ledger_rows = _load_ledger().get("rows") or []
        now = datetime.now(timezone.utc)
        in_current_week = 0
        users_seen: set[str] = set()
        for row in ledger_rows:
            email = (row.get("user_id") or "").strip().lower()
            if not email:
                continue
            users_seen.add(email)
            if row.get("kind") not in ("charge", "reserve", "release"):
                continue
            created = _parse_iso(row.get("created_at"))
            if created is None:
                continue
            try:
                tz_name = get_timezone(email)
                w_start, w_end = billing_week_window(email, tz_name, now)
            except Exception:
                continue
            if w_start <= created < w_end:
                in_current_week += 1
        summary = {
            "migrated": True,
            "migrated_at": _now_iso(),
            "plan_grant_buckets_removed": len(plan_grant),
            "buckets_kept": len(kept),
            "users_seen": len(users_seen),
            "ledger_rows_in_current_week": in_current_week,
            "rollback": False,
            "rollback_note": ("Rollback: set SHORTSAGE_WEEKLY_ONLY_LIMITS=0 and "
                              "restart the backend. The monthly credits data was "
                              "never deleted, so the old enforcement resumes."),
        }
        _save_json(MIGRATION_PATH, summary)
        return dict(summary)


def ensure_weekly_only_migration() -> dict:
    """Run the migration if it has not run yet (cheap after the
    first run — a single file-exists check). Called from get_usage
    and check_and_reserve so the migration happens on first use
    after the deploy, with no cron job and no startup hook."""
    if MIGRATION_PATH.exists():
        try:
            existing = _load_json(MIGRATION_PATH, {})
            if existing.get("migrated") is True:
                return dict(existing)
        except Exception:
            pass
    return run_weekly_only_migration()


# --- effective limits -------------------------------------------------------

def get_overrides(email: str) -> dict:
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load_json(OVERRIDES_PATH, {"users": {}})
        rec = (store.get("users") or {}).get(email) or {}
    return {k: rec.get(k) for k in OVERRIDE_FIELDS if k in rec}


def set_overrides(email: str, fields: dict, reason: str, set_by: str) -> dict:
    """Store a per-user override. reason + set_by are required
    (enforced here too, not only at the API). Unknown fields are
    ignored; None clears that field back to the plan value."""
    email = (email or "").strip().lower()
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("An override needs a reason.")
    if not (set_by or "").strip():
        raise ValueError("An override needs the admin who set it.")
    clean: dict = {}
    for key in OVERRIDE_FIELDS:
        if key not in fields:
            continue
        value = fields[key]
        if value is None:
            clean[key] = None
        elif key == "weekly_minutes":
            # Minute overrides accept fractions (a 30s video is 0.5 min).
            try:
                value = round(float(value), 2)
            except (TypeError, ValueError):
                raise ValueError(f"Override {key} must be a number of minutes.") from None
            if value < 0:
                raise ValueError(f"Override {key} cannot be negative.")
            clean[key] = value
        else:
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"Override {key} must be a whole number of clips/jobs/seconds.") from None
            if value < 0:
                raise ValueError(f"Override {key} cannot be negative.")
            clean[key] = value
    with _LOCK:
        store = _load_json(OVERRIDES_PATH, {"users": {}})
        rec = dict((store.get("users") or {}).get(email) or {})
        rec.update(clean)
        rec["reason"] = reason
        rec["set_by"] = (set_by or "").strip()
        rec["updated_at"] = _now_iso()
        store.setdefault("users", {})[email] = rec
        _save_json(OVERRIDES_PATH, store)
    return {k: rec.get(k) for k in OVERRIDE_FIELDS if k in rec}


def effective_limits(email: str, plan=None) -> dict:
    """Every limit that governs this user: plan value, replaced by
    the per-user override when one is set (None override = plan
    value; None plan value = unlimited/custom, e.g. Business)."""
    if plan is None:
        from . import subscriptions as subscriptions_mod

        plan = subscriptions_mod.effective_plan(email)
    overrides = get_overrides(email)
    out: dict = {}
    for key in OVERRIDE_FIELDS:
        value = overrides.get(key)
        if value is None:
            value = getattr(plan, key, None)
        out[key] = value
    out["plan_slug"] = getattr(plan, "slug", None)
    out["plan_name"] = getattr(plan, "name", None)
    return out


# --- usage ledger (Task 1) --------------------------------------------------

def _load_ledger() -> dict:
    return _load_json(LEDGER_PATH, {"rows": []})


def _used_in_window(email: str, start: datetime, end: datetime,
                    now: datetime | None = None, workspace_id: str | None = None) -> float:
    """Minutes used inside [start, end): charge + reserve - release.
    topup_use rows are informational only and never counted here.
    With a workspace id, only rows tagged with that workspace count
    (and only for this user — see _used_in_window_for_member);
    without one, only untagged (personal / legacy) rows count, so a
    team workspace's minutes never leak into anyone's personal
    usage. Legacy rows (no workspace_id) count as personal."""
    total = 0.0
    with _LOCK:
        rows = list(_load_ledger().get("rows") or [])
    for row in rows:
        if (row.get("user_id") or "").lower() != email:
            continue
        if workspace_id is not None:
            if row.get("workspace_id") != workspace_id:
                continue
        elif row.get("workspace_id"):
            continue
        kind = row.get("kind")
        if kind not in ("charge", "reserve", "release"):
            continue
        created = _parse_iso(row.get("created_at"))
        if created is None or not (start <= created < end):
            continue
        minutes = float(row.get("minutes") or 0)
        total += minutes if kind in ("charge", "reserve") else -minutes
    return round(max(0.0, total), 2)


def _used_in_window_for_member(workspace_id: str, member_email: str,
                               start: datetime, end: datetime) -> float:
    """One member's minutes inside one workspace and window: charge
    + reserve - release, filtered to rows tagged with this workspace
    AND this member. Used for per-member caps (§4.3)."""
    return _used_in_window(member_email, start, end, workspace_id=workspace_id)


def _used_in_window_workspace(workspace_id: str, start: datetime,
                              end: datetime) -> float:
    """The whole workspace's minutes inside a window: charge +
    reserve - release over ALL members' rows tagged with this
    workspace. Used for the shared pool (§4.1)."""
    total = 0.0
    with _LOCK:
        rows = list(_load_ledger().get("rows") or [])
    for row in rows:
        if row.get("workspace_id") != workspace_id:
            continue
        kind = row.get("kind")
        if kind not in ("charge", "reserve", "release"):
            continue
        created = _parse_iso(row.get("created_at"))
        if created is None or not (start <= created < end):
            continue
        minutes = float(row.get("minutes") or 0)
        total += minutes if kind in ("charge", "reserve") else -minutes
    return round(max(0.0, total), 2)


def _personal_used(email: str, start: datetime, end: datetime) -> float:
    """A user's PERSONAL minutes inside a window: untagged (legacy)
    rows plus rows tagged with their own personal workspace. Team
    workspace rows never count here — the personal shape is the
    caller's personal workspace (§4.5)."""
    total = _used_in_window(email, start, end)
    try:
        from . import workspaces as workspaces_mod

        personal_id = workspaces_mod.personal_workspace_id_for(email)
    except Exception:
        personal_id = None
    if personal_id:
        total = round(total + _used_in_window(email, start, end,
                                              workspace_id=personal_id), 2)
    return total


def _reserve_settled(reserve_id: str) -> bool:
    with _LOCK:
        rows = list(_load_ledger().get("rows") or [])
    return any(r.get("kind") in ("charge", "release") and r.get("ref") == reserve_id for r in rows)


def _migrate_legacy_topup(email: str) -> None:
    """One-time migration (Task 3): pools in the old
    user_topup_balance.json move into minute_buckets (source
    topup, same expiry) and are cleared, so the same minutes can
    never be counted twice. Live data had no such pools when Task
    3 was built. Caller must hold _LOCK."""
    store = _load_json(TOPUP_PATH, {"users": {}})
    users = store.get("users") or {}
    rec = users.get(email) or {}
    pools = [p for p in (rec.get("pools") or [])
             if float(p.get("minutes") or 0) > 0]
    if not pools:
        return
    for pool in pools:
        try:
            topups_mod.create_bucket(
                email, "topup", float(pool.get("minutes") or 0),
                int(pool.get("expires_at") or 0),
                reason=str(pool.get("reason") or "Top-up (migrated)"))
        except ValueError:
            continue
    rec["pools"] = []
    users[email] = rec
    store["users"] = users
    _save_json(TOPUP_PATH, store)


def topup_available(email: str, now_ts: float | None = None) -> float:
    """Unexpired extra minutes for a user — the sum of their live
    minute_buckets (Task 3 single source of truth)."""
    email = (email or "").strip().lower()
    with _LOCK:
        _migrate_legacy_topup(email)
    return topups_mod.total_extra_minutes(email)


def grant_topup(email: str, minutes: float, expires_at: int, reason: str = "",
                workspace_id: str | None = None, source: str = "topup") -> dict:
    """Admin/test helper: grant top-up minutes as a minute_bucket
    (Task 3). With workspace_id the minutes land in the workspace
    bucket (owner key "ws:{workspace_id}") instead of the user's.
    `source` is "topup" for purchases/grants and "admin_grant" for
    platform-admin workspace grants. Returns the new balance."""
    email = (email or "").strip().lower()
    minutes = round(float(minutes), 2)
    if minutes <= 0:
        raise ValueError("A top-up must grant more than 0 minutes.")
    if int(expires_at) <= int(time.time()):
        raise ValueError("A top-up needs a future expiry.")
    bucket_owner = f"ws:{workspace_id}" if workspace_id else email
    topups_mod.create_bucket(bucket_owner, source, minutes, int(expires_at), reason=reason)
    with _LOCK:
        ledger = _load_ledger()
        ledger.setdefault("rows", []).append({
            "id": f"top_{uuid.uuid4().hex[:12]}", "user_id": email, "project_id": None,
            "job_id": None, "minutes": minutes, "kind": "topup_grant",
            "created_at": _now_iso(), "ref": None,
            "workspace_id": workspace_id, "member_email": email})
        _save_json(LEDGER_PATH, ledger)
    if workspace_id:
        return {"user_id": email, "workspace_id": workspace_id,
                "topup_minutes": topups_mod.total_extra_minutes(bucket_owner)}
    return {"user_id": email, "topup_minutes": topup_available(email)}


def _fmt_minutes(value: float) -> str:
    """'20' for whole minutes, '12.5' otherwise — the numbers users see."""
    value = round(float(value), 2)
    return str(int(value)) if float(value).is_integer() else str(value)


def _deduct_topup_locked(email: str, minutes: float) -> tuple[list[dict], float]:
    """Take `minutes` from the user's buckets, earliest expiry
    first (topups.deduct, under its own lock). Caller must hold
    _LOCK. Returns ([{bucket_id, minutes}], taken) — the
    allocations are recorded on the reserve row so a release
    returns the minutes to the SAME buckets."""
    allocations, taken = topups_mod.deduct(email, minutes)
    return allocations, taken


def _refund_topup_locked(allocations: list[dict]) -> float:
    """Give bucket minutes back (a released reserve, or the
    unspent part of a charge). Caller holds _LOCK. Returns how
    much was actually restored (an expired/revoked bucket's
    minutes are gone)."""
    return topups_mod.refund_to_buckets(allocations or [])


def _exceeds_fix(email: str) -> tuple[str, str]:
    """The fix sentence + primary action for a video longer than the
    WHOLE weekly limit. Top-up minutes bypass the weekly limit, so
    a top-up-eligible user can still run the video by buying
    minutes; everyone else must upgrade or use a shorter video.
    Returns (message_suffix, action)."""
    try:
        eligible, _code, _msg = topups_mod.check_eligible(email)
    except Exception:
        eligible = False
    if eligible:
        return ("Buy top-up minutes to cover it, upgrade your plan for a "
                "higher weekly limit, or use a shorter video.", "topup")
    return ("Upgrade your plan for a higher weekly limit, or use a shorter "
            "video.", "upgrade")


def check_and_reserve(email: str, project_id: str | None, minutes: float,
                      now: datetime | None = None,
                      workspace_id: str | None = None) -> dict:
    """Check-then-reserve under one lock, so two jobs starting at
    once cannot overspend the same limit. Weekly-only: the ONLY
    minute limit is the weekly limit (plan or override, with the
    week's snapshot — a downgrade mid-week does not cut the week's
    allowance). Raises LimitError (WEEKLY_LIMIT, with the actual
    reset date/time + action) when the weekly limit plus top-up
    cannot cover `minutes`. Returns
    {reserve_id, minutes, topup_used}.

    With workspace_id the check runs against the WORKSPACE pool
    (§4.1): the OWNER's weekly limit on the OWNER's billing-anchored
    week/timezone, and the shortfall draws from the workspace
    buckets (owner key "ws:{workspace_id}") — personal buckets are
    never spendable inside a workspace. The per-member cap is
    checked BEFORE the pool check (§4.3) and raises MEMBER_CAP_LIMIT.
    The reserve row carries workspace_id + member_email so charge /
    release rows can copy them."""
    email = (email or "").strip().lower()
    minutes = round(float(minutes), 2)
    now = now or datetime.now(timezone.utc)
    with _LOCK:
        from . import subscriptions as subscriptions_mod

        if workspace_id:
            from . import workspaces as workspaces_mod

            ws = workspaces_mod.get_workspace(workspace_id)
            if ws is None:
                raise ValueError(f"Unknown workspace: {workspace_id}.")
            owner_email = ws["owner_email"]
            plan = subscriptions_mod.effective_plan(owner_email)
            tz_name = get_timezone(owner_email)
            week_start, week_end = billing_week_window(owner_email, tz_name, now)
            # Cap check BEFORE pool check (§4.3).
            member = workspaces_mod.get_member(workspace_id, email)
            cap = (member or {}).get("cap_minutes")
            if cap is not None:
                cap_used = _used_in_window_for_member(
                    workspace_id, email, week_start, week_end)
                if cap_used + minutes > float(cap) + 1e-9:
                    raise LimitError(
                        "MEMBER_CAP_LIMIT",
                        f"You have used {_fmt_minutes(cap_used)} of your "
                        f"{_fmt_minutes(float(cap))} minutes for this week in "
                        f"this workspace. Your weekly allowance renews on "
                        f"{_fmt_reset_date(week_end, tz_name)}. Ask a workspace "
                        f"admin to raise your allowance.",
                        resets_at=week_end.isoformat(), action=None)
            used_week = _used_in_window_workspace(workspace_id, week_start, week_end)
            weekly_limit = effective_weekly_limit(owner_email, plan, week_start, tz_name, now)
            bucket_owner = f"ws:{workspace_id}"
            topup_owner = owner_email
        else:
            plan = subscriptions_mod.effective_plan(email)
            tz_name = get_timezone(email)
            week_start, week_end = billing_week_window(email, tz_name, now)
            used_week = _personal_used(email, week_start, week_end)
            weekly_limit = effective_weekly_limit(email, plan, week_start, tz_name, now)
            bucket_owner = email
            topup_owner = email
        remaining = None if weekly_limit is None else round(float(weekly_limit) - used_week, 2)
        # The weekly limit covers `remaining` minutes of this job;
        # any excess comes out of the top-up pool first — only when
        # the pool cannot cover the excess is the job blocked.
        topup_used = 0.0
        bucket_allocations: list[dict] = []
        if remaining is not None and minutes > remaining + 1e-9:
            # The plan covers max(remaining, 0) minutes of this job:
            # when the user is ALREADY over the limit (remaining
            # negative — e.g. the limit was lowered after use), the
            # shortfall is the whole job, not the job plus the
            # overage (minutes - remaining would double-count the
            # minutes already used).
            shortfall = round(minutes - max(remaining, 0.0), 2)
            if topup_available(bucket_owner) + 1e-9 < shortfall:
                # A video longer than the WHOLE weekly allowance
                # can never fit in that window, however fresh it
                # is — this happens with old data or an override
                # that lowered a limit below the video length.
                # Waiting for the reset will NOT fix it, so the
                # error names the real fixes instead (resets_at
                # is deliberately None here).
                if weekly_limit is not None and minutes > float(weekly_limit) + 1e-9:
                    fix, action = _exceeds_fix(topup_owner)
                    raise LimitError(
                        "VIDEO_EXCEEDS_WEEKLY_LIMIT",
                        f"This video is {math.ceil(minutes)} minutes — longer than "
                        f"your {plan.name} plan's whole weekly limit of "
                        f"{int(weekly_limit)} minutes. {fix}",
                        resets_at=None, action=action)
                raise LimitError(
                    "WEEKLY_LIMIT",
                    f"Weekly limit reached. Resets {_fmt_reset_date(week_end, tz_name)}, "
                    f"in {_human_delta(week_end, now)}.",
                    resets_at=week_end.isoformat(), action="upgrade")
            bucket_allocations, topup_used = _deduct_topup_locked(bucket_owner, shortfall)
        reserve_id = f"ulr_{uuid.uuid4().hex[:12]}"
        ledger = _load_ledger()
        ledger.setdefault("rows", []).append({
            "id": reserve_id, "user_id": email, "project_id": project_id,
            "job_id": None, "minutes": minutes, "kind": "reserve",
            "created_at": _now_iso(), "ref": None,
            "bucket_allocations": bucket_allocations,
            "workspace_id": workspace_id, "member_email": email})
        if topup_used > 0:
            ledger["rows"].append({
                "id": f"ult_{uuid.uuid4().hex[:12]}", "user_id": email,
                "project_id": project_id, "job_id": None, "minutes": topup_used,
                "kind": "topup_use", "created_at": _now_iso(), "ref": reserve_id,
                "bucket_allocations": bucket_allocations,
                "workspace_id": workspace_id, "member_email": email})
        _save_json(LEDGER_PATH, ledger)
        return {"reserve_id": reserve_id, "minutes": minutes, "topup_used": round(topup_used, 2)}


def attach_job_to_reserve(reserve_id: str, job_id: str) -> None:
    with _LOCK:
        ledger = _load_ledger()
        for row in ledger.get("rows") or []:
            if row.get("id") == reserve_id:
                row["job_id"] = job_id
        _save_json(LEDGER_PATH, ledger)


def charge_reserve(reserve_id: str, actual_minutes: float) -> bool:
    """Convert a reserve to a charge of the ACTUAL minutes (release
    the full reserve first, then charge the actual — net = actual).
    The charge is split by source, plan allowance first, then
    buckets: each bucket's part is its own charge row carrying
    `bucket_id` (Task 3). The unspent bucket part goes back to the
    SAME buckets (last allocation first, so the earliest-expiring
    bucket stays spent first). Returns False when the reserve was
    already settled or unknown."""
    actual_minutes = round(max(0.0, float(actual_minutes)), 2)
    with _LOCK:
        if _reserve_settled(reserve_id):
            return False
        ledger = _load_ledger()
        reserve = next((r for r in ledger.get("rows") or []
                        if r.get("id") == reserve_id and r.get("kind") == "reserve"), None)
        if reserve is None:
            return False
        held = round(float(reserve.get("minutes") or 0), 2)
        allocations = list(reserve.get("bucket_allocations") or [])
        topup_held = round(sum(float(a.get("minutes") or 0) for a in allocations), 2)
        plan_held = round(held - topup_held, 2)
        now_iso = _now_iso()
        # Workspace tagging propagates from the reserve row: the
        # charge/release rows carry the same workspace_id +
        # member_email, so pool and cap accounting see the settled
        # minutes exactly where the reserve saw them.
        ws_id = reserve.get("workspace_id")
        member_email = reserve.get("member_email") or reserve.get("user_id")
        ledger.setdefault("rows", []).append({
            "id": f"ulx_{uuid.uuid4().hex[:12]}", "user_id": reserve.get("user_id"),
            "project_id": reserve.get("project_id"), "job_id": reserve.get("job_id"),
            "minutes": held, "kind": "release", "created_at": now_iso, "ref": reserve_id,
            "workspace_id": ws_id, "member_email": member_email})
        if actual_minutes > 0:
            # Plan allowance first, then buckets, in allocation order.
            plan_charge = round(min(actual_minutes, plan_held), 2)
            bucket_charge = round(actual_minutes - plan_charge, 2)
            if plan_charge > 0:
                ledger["rows"].append({
                    "id": f"ulc_{uuid.uuid4().hex[:12]}", "user_id": reserve.get("user_id"),
                    "project_id": reserve.get("project_id"), "job_id": reserve.get("job_id"),
                    "minutes": plan_charge, "kind": "charge", "created_at": now_iso,
                    "ref": reserve_id, "bucket_id": None,
                    "workspace_id": ws_id, "member_email": member_email})
            remaining_bucket = bucket_charge
            for alloc in allocations:
                if remaining_bucket <= 0:
                    break
                take = round(min(float(alloc.get("minutes") or 0), remaining_bucket), 2)
                if take <= 0:
                    continue
                ledger["rows"].append({
                    "id": f"ulc_{uuid.uuid4().hex[:12]}", "user_id": reserve.get("user_id"),
                    "project_id": reserve.get("project_id"), "job_id": reserve.get("job_id"),
                    "minutes": take, "kind": "charge", "created_at": now_iso,
                    "ref": reserve_id, "bucket_id": alloc.get("bucket_id"),
                    "workspace_id": ws_id, "member_email": member_email})
                remaining_bucket = round(remaining_bucket - take, 2)
            # Unspent bucket minutes go back, last allocation first.
            unspent = round(topup_held - bucket_charge, 2)
            if unspent > 0:
                refund_allocs: list[dict] = []
                left = unspent
                for alloc in reversed(allocations):
                    if left <= 0:
                        break
                    give = round(min(float(alloc.get("minutes") or 0), left), 2)
                    if give > 0:
                        refund_allocs.append({"bucket_id": alloc.get("bucket_id"),
                                              "minutes": give})
                        left = round(left - give, 2)
                _refund_topup_locked(refund_allocs)
        _save_json(LEDGER_PATH, ledger)
        return True


def release_reserve(reserve_id: str) -> bool:
    """Free a reserve without charging (failed/cancelled job) and
    refund any top-up minutes it consumed. Idempotent."""
    with _LOCK:
        if _reserve_settled(reserve_id):
            return False
        ledger = _load_ledger()
        reserve = next((r for r in ledger.get("rows") or []
                        if r.get("id") == reserve_id and r.get("kind") == "reserve"), None)
        if reserve is None:
            return False
        held = round(float(reserve.get("minutes") or 0), 2)
        allocations = list(reserve.get("bucket_allocations") or [])
        ledger.setdefault("rows", []).append({
            "id": f"ulx_{uuid.uuid4().hex[:12]}", "user_id": reserve.get("user_id"),
            "project_id": reserve.get("project_id"), "job_id": reserve.get("job_id"),
            "minutes": held, "kind": "release", "created_at": _now_iso(), "ref": reserve_id,
            "workspace_id": reserve.get("workspace_id"),
            "member_email": reserve.get("member_email") or reserve.get("user_id")})
        _save_json(LEDGER_PATH, ledger)
        if allocations:
            # Back to the SAME buckets the reserve drew from.
            _refund_topup_locked(allocations)
        return True


def settle_job(job_id: str, success: bool, actual_minutes: float | None = None) -> bool:
    """Settle the usage reservation attached to a job (called from
    the progress hooks on done/failed/cancel). Looks the reserve up
    by job_id on the ledger rows. Returns False when no reserve was
    attached to this job."""
    with _LOCK:
        ledger = _load_ledger()
        reserve = next((r for r in ledger.get("rows") or []
                        if r.get("job_id") == job_id and r.get("kind") == "reserve"), None)
    if reserve is None:
        return False
    if success:
        minutes = actual_minutes
        if minutes is None:
            minutes = float(reserve.get("minutes") or 0)
        return charge_reserve(reserve["id"], minutes)
    return release_reserve(reserve["id"])


def get_usage(email: str, now: datetime | None = None,
              workspace_id: str | None = None) -> dict:
    """The GET /api/usage shape — weekly-only. Storage is computed
    live from disk (storage_usage) — never a cached counter. The
    weekly limit shown is the snapshot-aware limit for the current
    week (a mid-week downgrade does not cut it until the reset).
    With workspace_id the §4.5 workspace shape is returned instead:
    the OWNER's pool/week/timezone, workspace buckets only, live
    workspace storage, and one row per member (the rows sum to
    weekly.used). Without it the current personal shape is returned
    byte-for-byte."""
    email = (email or "").strip().lower()
    now = now or datetime.now(timezone.utc)
    ensure_weekly_only_migration()
    from . import subscriptions as subscriptions_mod

    if workspace_id is not None:
        from . import workspaces as workspaces_mod

        ws = workspaces_mod.get_workspace(workspace_id)
        if ws is None:
            raise ValueError(f"Unknown workspace: {workspace_id}.")
        owner = ws["owner_email"]
        plan = subscriptions_mod.effective_plan(owner)
        tz_name = get_timezone(owner)
        week_start, week_end = billing_week_window(owner, tz_name, now)
        used_week = _used_in_window_workspace(workspace_id, week_start, week_end)
        weekly_limit = effective_weekly_limit(owner, plan, week_start, tz_name, now)
        try:
            from . import storage_usage as storage_usage_mod

            storage = storage_usage_mod.compute_workspace_usage(workspace_id, plan)
            storage_block = {"used_bytes": int(storage["usage_bytes"]),
                             "limit_bytes": int(storage["limit_bytes"])}
        except Exception:
            storage_block = {"used_bytes": 0,
                             "limit_bytes": int(getattr(plan, "storage_gb", 0) or 0) * 1024 ** 3}
        buckets = topups_mod.list_buckets(f"ws:{workspace_id}")
        extra_minutes = round(sum(float(b.get("minutes_remaining") or 0) for b in buckets), 2)
        members = []
        for member in workspaces_mod.list_members(workspace_id):
            m_email = member.get("email") or ""
            m_used = _used_in_window_for_member(workspace_id, m_email, week_start, week_end)
            cap = member.get("cap_minutes")
            members.append({
                "email": m_email,
                "role": member.get("role"),
                "used": m_used,
                "cap_minutes": cap,
                "cap_remaining": (None if cap is None
                                  else round(max(0.0, float(cap) - m_used), 2)),
            })
        return {
            "workspace_id": workspace_id,
            "workspace_name": ws.get("name"),
            "timezone": tz_name,
            "weekly": {"used": used_week, "limit": weekly_limit,
                       "resets_at": week_end.isoformat()},
            "topup_minutes": extra_minutes,
            "extra_minutes": extra_minutes,
            "buckets": buckets,
            "storage": storage_block,
            "members": members,
        }
    plan = subscriptions_mod.effective_plan(email)
    tz_name = get_timezone(email)
    week_start, week_end = billing_week_window(email, tz_name, now)
    used_week = _personal_used(email, week_start, week_end)
    weekly_limit = effective_weekly_limit(email, plan, week_start, tz_name, now)
    try:
        from . import storage_usage as storage_usage_mod

        storage = storage_usage_mod.compute_usage(email, plan)
        storage_block = {"used_bytes": int(storage["usage_bytes"]),
                         "limit_bytes": int(storage["limit_bytes"])}
    except Exception:
        storage_block = {"used_bytes": 0,
                         "limit_bytes": int(getattr(plan, "storage_gb", 0) or 0) * 1024 ** 3}
    # Task 3: one unified "Extra minutes" list — every bucket
    # together (top-up, referral bonus, promo, grants), each row
    # labelled by source with its remaining minutes and expiry.
    # "topup_minutes" is kept for backward compatibility and equals
    # extra_minutes.
    buckets = topups_mod.list_buckets(email)
    extra_minutes = round(sum(float(b.get("minutes_remaining") or 0) for b in buckets), 2)
    return {
        "timezone": tz_name,
        "weekly": {"used": used_week, "limit": weekly_limit,
                   "resets_at": week_end.isoformat()},
        "topup_minutes": extra_minutes,
        "extra_minutes": extra_minutes,
        "buckets": buckets,
        "storage": storage_block,
    }


def usage_report(user_id: str | None = None, week: str | None = None,
                 date: str | None = None) -> dict:
    """Admin usage report: one row per (user, billing-anchored
    week). minutes_used sums charge rows; jobs counts distinct job
    ids; topup_used sums topup_use rows. `week` is YYYY-MM-DD, the
    week-start date in the user's timezone; `date` is YYYY-MM-DD
    and selects the week containing that date (kept for the old
    callers)."""
    rows: dict[tuple[str, str], dict] = {}
    with _LOCK:
        ledger_rows = list(_load_ledger().get("rows") or [])
    for row in ledger_rows:
        email = (row.get("user_id") or "").lower()
        if user_id and email != user_id.strip().lower():
            continue
        created = _parse_iso(row.get("created_at"))
        if created is None:
            continue
        tz_name = get_timezone(email)
        w_start, _w_end = billing_week_window(email, tz_name, created)
        week_key = w_start.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m-%d")
        if week and week_key != week:
            continue
        if date:
            # The week containing `date` (in this user's timezone).
            try:
                d = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=ZoneInfo(tz_name))
                dw_start, dw_end = billing_week_window(email, tz_name, d)
                if not (dw_start <= created < dw_end):
                    continue
            except ValueError:
                continue
        key = (email, week_key)
        agg = rows.setdefault(key, {"user_id": email, "week_start": week_key,
                                    "minutes_used": 0.0, "jobs": set(), "topup_used": 0.0})
        kind = row.get("kind")
        if kind == "charge":
            agg["minutes_used"] = round(agg["minutes_used"] + float(row.get("minutes") or 0), 2)
            if row.get("job_id"):
                agg["jobs"].add(row["job_id"])
        elif kind == "topup_use":
            agg["topup_used"] = round(agg["topup_used"] + float(row.get("minutes") or 0), 2)
    out = []
    for (email, week_key), agg in sorted(rows.items()):
        out.append({"user_id": email, "week_start": week_key,
                    "minutes_used": agg["minutes_used"],
                    "jobs": len(agg["jobs"]), "topup_used": agg["topup_used"]})
    return {"rows": out}


# --- safety events / render log (Task 2) ------------------------------------

def log_safety_event(user_id: str, project_id: str | None, limit_key: str,
                     attempted_value, limit_value) -> dict:
    """Log EVERY safety block. Also runs the cap-hit abuse detector."""
    event = {
        "id": f"sev_{uuid.uuid4().hex[:12]}",
        "user_id": (user_id or "").strip().lower(),
        "project_id": project_id,
        "limit_key": limit_key,
        "attempted_value": attempted_value,
        "limit_value": limit_value,
        "created_at": _now_iso(),
    }
    with _LOCK:
        store = _load_json(SAFETY_EVENTS_PATH, {"events": []})
        store.setdefault("events", []).append(event)
        _save_json(SAFETY_EVENTS_PATH, store)
    _maybe_flag_repeated_caps(event["user_id"])
    return event


def list_safety_events(limit_key: str | None = None, user_id: str | None = None,
                       limit: int = 100) -> list[dict]:
    with _LOCK:
        events = list(_load_json(SAFETY_EVENTS_PATH, {"events": []}).get("events") or [])
    events = [e for e in events
              if (not limit_key or e.get("limit_key") == limit_key)
              and (not user_id or (e.get("user_id") or "").lower() == user_id.strip().lower())]
    return list(reversed(events))[: max(1, min(limit, 500))]


def record_render(user_id: str, project_id: str | None, clip_id: str | None,
                  clip_title: str | None, seconds: float, kind: str = "render") -> dict:
    """Record one finished clip render with its REAL wall-clock
    render time. This is the source for the daily clip cap, the
    per-clip re-render cap and the render-seconds budget."""
    row = {
        "id": f"rl_{uuid.uuid4().hex[:12]}",
        "user_id": (user_id or "").strip().lower(),
        "project_id": project_id,
        "clip_id": clip_id,
        "clip_title": (clip_title or "").strip(),
        "seconds": round(max(0.0, float(seconds)), 2),
        "kind": kind,
        "created_at": _now_iso(),
    }
    with _LOCK:
        store = _load_json(RENDER_LOG_PATH, {"rows": []})
        store.setdefault("rows", []).append(row)
        _save_json(RENDER_LOG_PATH, store)
        # The render is now durable in the log, so its pending
        # claim must go — otherwise the claim and the row would
        # count the same clip twice. Drop the oldest claim for
        # this user+project whose titles include this clip.
        title = row["clip_title"]
        for claim in list(_PENDING_CLAIMS):
            if ((claim.get("user_id") or "").lower() == row["user_id"]
                    and (claim.get("project_id") or "") == (project_id or "")
                    and title in (claim.get("titles") or [])):
                _PENDING_CLAIMS.remove(claim)
                break
    return row


def _render_rows_today(email: str, tz_name: str, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    start, end = day_window(tz_name, now)
    with _LOCK:
        rows = list(_load_json(RENDER_LOG_PATH, {"rows": []}).get("rows") or [])
    out = []
    for row in rows:
        if (row.get("user_id") or "").lower() != email:
            continue
        created = _parse_iso(row.get("created_at"))
        if created is not None and start <= created < end:
            out.append(row)
    return out


# Pending-render claims (in-memory only, never persisted): a
# render that passed the cap check but whose job record does not
# exist yet. check_render_safety creates one under the same lock
# as the check, so a second parallel accept — landing in the
# milliseconds between the first check and its job creation — still
# sees the first render's clips. A claim is dropped as soon as its
# render is recorded (record_render) or its accept fails
# (drop_claim, called by the endpoint), and stale claims (no job
# appeared within CLAIM_TTL_SEC) are pruned on the next read.
# Without claims the job scan alone leaves a tiny race; with them
# the check+claim is atomic under _LOCK, exactly like the usage
# ledger reserve is for minutes.
_PENDING_CLAIMS: list[dict] = []
CLAIM_TTL_SEC = 120


def _prune_claims(now_ts: float) -> None:
    _PENDING_CLAIMS[:] = [c for c in _PENDING_CLAIMS
                          if now_ts - float(c.get("created_at") or 0) < CLAIM_TTL_SEC]


def drop_claim(claim_id: str | None) -> bool:
    """Drop a pending claim (accept failed after the check)."""
    if not claim_id:
        return False
    with _LOCK:
        before = len(_PENDING_CLAIMS)
        _PENDING_CLAIMS[:] = [c for c in _PENDING_CLAIMS if c.get("id") != claim_id]
        return len(_PENDING_CLAIMS) < before


def _inflight_renders(email: str, tz_name: str, now: datetime | None = None) -> tuple[int, dict, dict]:
    """In-flight renders for a user TODAY: clips that are accepted
    but not finished yet, so a cap check must count them — two
    parallel render accepts must not both see "zero rendered today"
    and slip past a cap together (the render-side equivalent of the
    usage-ledger reserve). Returns (total_clips, {title: count},
    {project_id: [titles]}). Only jobs started inside today's local
    window count; a stale non-terminal job from another day (e.g.
    interrupted by a restart) never counts. Render jobs carry
    their clip list on the job's "render" spec; trim jobs render
    one clip whose title is the job's video_name. Pending claims
    (see above) cover the gap between a check and its job record;
    a claim title already covered by a job for the same project is
    not counted twice."""
    now = now or datetime.now(timezone.utc)
    day_start, day_end = day_window(tz_name, now)
    start_ts, end_ts = day_start.timestamp(), day_end.timestamp()
    from . import progress as progress_mod

    total = 0
    by_title: dict[str, int] = {}
    by_project: dict[str, list[str]] = {}
    covered: set[tuple[str, str]] = set()
    for job in list(progress_mod.JOBS.values()):
        if (job.get("user_email") or "").lower() != email:
            continue
        if (job.get("status") or "") in ("done", "failed", "cancelled"):
            continue
        kind = job.get("kind") or ""
        if kind not in ("render", "trim"):
            continue
        started = float(job.get("started_at") or 0)
        if not (start_ts <= started < end_ts):
            continue
        project_id = job.get("project_id") or ""
        if kind == "render":
            spec_clips = (job.get("render") or {}).get("clips") or []
            titles = [(c.get("title") or "").strip() for c in spec_clips]
            if not titles:
                titles = [""] * int(job.get("total_clips") or 0)
        else:
            titles = [(job.get("video_name") or "").strip()]
        total += len(titles)
        for title in titles:
            by_title[title] = by_title.get(title, 0) + 1
            covered.add((project_id, title))
        if project_id:
            by_project.setdefault(project_id, []).extend(titles)
    # Pending claims not yet covered by a job record for the same
    # project+title count too (the parallel-accept gap).
    _prune_claims(now.timestamp())
    for claim in list(_PENDING_CLAIMS):
        if (claim.get("user_id") or "").lower() != email:
            continue
        claim_project = claim.get("project_id") or ""
        for title in claim.get("titles") or []:
            if (claim_project, title) in covered:
                continue
            total += 1
            by_title[title] = by_title.get(title, 0) + 1
            if claim_project:
                by_project.setdefault(claim_project, []).append(title)
    return total, by_title, by_project


def _running_jobs_for(email: str) -> list[dict]:
    """Non-terminal analyze/render/trim/combine jobs for a user
    (progress store). A job counts as occupying a slot while it is
    not done/failed/cancelled — queued jobs wait in the same queue.

    RESTART RULE (same as progress.active_job_for): a job only
    counts when it is in the LIVE in-memory queue (pending or
    running in a worker). Jobs are reloaded from jobs.json on
    restart but the queue itself is in-memory and starts empty, so
    a job interrupted by a restart is never picked up again — yet
    it sits non-terminal in the store forever. Counting those
    stale jobs here permanently consumed the user's concurrency
    slots: with safety_max_concurrent_jobs 1 and MAX_QUEUED_JOBS 5,
    six stale jobs made EVERY later render 429 CONCURRENT forever
    (found by the glitch-hunt neighbour re-runs: the shared test
    user had 8 stale non-terminal jobs in backend/data/jobs.json
    and could not render at all). A paused waiting_for_pro job is
    likewise not running anything, so it does not occupy a slot
    while it waits — the sweeper re-enqueues it when Pro returns.
    This is deliberately read-only: nothing here rewrites the
    stored job. When the live queue cannot be read, fall back to
    the status-only check (a live job must never slip past the
    cap because of a lookup failure)."""
    from . import progress as progress_mod

    try:
        from . import queue as queue_mod

        live = queue_mod.queue_status()
        live_ids = set(live.get("pending_job_ids") or []) | set(live.get("active_job_ids") or [])
    except Exception:  # noqa: BLE001 — queue state must never weaken the cap
        live_ids = None
    jobs = []
    for job in list(progress_mod.JOBS.values()):
        if (job.get("user_email") or "").lower() != email:
            continue
        if (job.get("status") or "") in ("done", "failed", "cancelled"):
            continue
        if live_ids is not None and job.get("id") not in live_ids:
            continue  # stale: interrupted by a restart, never re-enqueued
        if (job.get("kind") or "") in ("analyze", "render", "trim", "combine"):
            jobs.append(job)
    return jobs


def check_render_safety(email: str, project_id: str | None, new_clips: list[dict],
                        caption_only: bool = False, crop_only: bool = False,
                        now: datetime | None = None, plan=None,
                        limits_email: str | None = None) -> dict:
    """All fair-use checks before a render/re-render is accepted.
    Raises LimitError on a hard block (each block is logged to
    safety_events.json). When the user's concurrent slots are full
    the job is QUEUED, not rejected — returns {queued: True,
    queue_position} — unless more than MAX_QUEUED_JOBS are already
    waiting, in which case it raises CONCURRENT (429).
    caption_only / crop_only never re-run transcription (render
    never transcribes; analyze skips the reserve when a transcript
    already exists) — they are accepted here for the record and do
    not change the caps applied.

    Plan values come from `plan` / `limits_email` when given (a
    workspace render resolves both from the workspace OWNER); the
    per-day clip/render counts are always the ACTING member's
    (email), so one member cannot spend another member's daily
    caps."""
    email = (email or "").strip().lower()
    now = now or datetime.now(timezone.utc)
    with _LOCK:
        from . import subscriptions as subscriptions_mod

        if plan is not None or limits_email is not None:
            limits = effective_limits(limits_email or email, plan)
        else:
            plan = subscriptions_mod.effective_plan(email)
            limits = effective_limits(email, plan)
        tz_name = get_timezone(email)
        _day_start, day_end = day_window(tz_name, now)
        new_titles = [(c.get("title") or "").strip() for c in (new_clips or [])]
        # Existing rendered clips in this project (titles + count).
        try:
            from . import render as render_mod

            existing = render_mod.list_clips(project_id) if project_id else []
        except Exception:
            existing = []
        existing_titles = {(c.get("title") or "").strip() for c in existing}
        genuinely_new = [t for t in new_titles if t not in existing_titles]
        # In-flight renders count toward every clip cap (see
        # _inflight_renders): an accepted-but-unfinished render is
        # already spending the cap, or two parallel accepts would
        # both see zero and slip past together.
        inflight_total, inflight_by_title, inflight_by_project = _inflight_renders(
            email, tz_name, now)
        inflight_here = inflight_by_project.get(project_id or "", [])
        inflight_here_new = [t for t in inflight_here if t not in existing_titles]
        # 1) Project clip cap.
        cap_project = limits.get("safety_max_clips_per_project")
        hidden_cap = limits.get("hidden_max_clips_per_project")
        effective_cap = min([c for c in (cap_project, hidden_cap) if c is not None],
                            default=None)
        project_total = (len(existing) + len(inflight_here_new)
                         + len([t for t in genuinely_new
                                if t not in set(inflight_here)]))
        if effective_cap is not None and project_total > int(effective_cap):
            log_safety_event(email, project_id, "PROJECT_CLIP_CAP",
                             project_total, int(effective_cap))
            raise LimitError(
                "PROJECT_CLIP_CAP",
                "This project has reached the maximum number of clips. "
                "Delete some clips or start a new project.",
                resets_at=None, action="upgrade")
        # 2) Daily clip cap.
        today_rows = _render_rows_today(email, tz_name, now)
        cap_day = limits.get("safety_max_clips_per_day")
        day_total = len(today_rows) + inflight_total + len(new_clips)
        if cap_day is not None and day_total > int(cap_day):
            log_safety_event(email, project_id, "DAILY_CLIP_CAP",
                             day_total, int(cap_day))
            raise LimitError(
                "DAILY_CLIP_CAP",
                f"You've reached today's rendering limit. It resets at midnight "
                f"(your time), in {_human_delta(day_end, now)}.",
                resets_at=day_end.isoformat(), action="upgrade")
        # 3) Per-clip re-render cap (only for clips already rendered).
        cap_rerender = limits.get("safety_max_rerenders_per_clip_per_day")
        if cap_rerender is not None:
            for title in new_titles:
                if title not in existing_titles:
                    continue
                count = sum(1 for r in today_rows
                            if (r.get("clip_title") or "").strip() == title
                            and (r.get("project_id") or "") == (project_id or ""))
                count += inflight_by_title.get(title, 0)
                if count >= int(cap_rerender):
                    log_safety_event(email, project_id, "RERENDER_CAP", count + 1, int(cap_rerender))
                    raise LimitError(
                        "RERENDER_CAP",
                        "You've re-rendered this clip many times today. Try again tomorrow.",
                        resets_at=day_end.isoformat(), action=None)
        # 4) Render-seconds budget.
        cap_seconds = limits.get("safety_max_render_seconds_per_day")
        if cap_seconds is not None:
            used_seconds = round(sum(float(r.get("seconds") or 0) for r in today_rows), 2)
            if used_seconds >= float(cap_seconds):
                log_safety_event(email, project_id, "RENDER_TIME_BUDGET",
                                 used_seconds, float(cap_seconds))
                raise LimitError(
                    "RENDER_TIME_BUDGET",
                    f"Today's rendering capacity is used up. "
                    f"It resets in {_human_delta(day_end, now)}.",
                    resets_at=day_end.isoformat(), action="upgrade")
        # 5) Concurrent jobs: extra jobs WAIT in the queue.
        queued = False
        queue_position = None
        cap_concurrent = limits.get("safety_max_concurrent_jobs")
        if cap_concurrent is not None:
            running = _running_jobs_for(email)
            if len(running) >= int(cap_concurrent):
                waiting = len(running) - int(cap_concurrent)
                if waiting >= MAX_QUEUED_JOBS:
                    log_safety_event(email, project_id, "CONCURRENT",
                                     len(running) + 1, int(cap_concurrent))
                    raise LimitError(
                        "CONCURRENT",
                        "Another job is running. Yours will start when it finishes.",
                        resets_at=None, action=None, status=429)
                queued = True
                queue_position = waiting + 1
        # Accepted: record a pending-render claim (see
        # _PENDING_CLAIMS) so a parallel accept cannot slip past a
        # cap in the gap before this job's record exists. The
        # endpoint drops it if the accept then fails
        # (drop_claim); record_render drops it when the render
        # lands. The claim id is internal — never surfaced to the
        # user; main.py only passes it back to drop_claim.
        claim_id = f"clm_{uuid.uuid4().hex[:12]}"
        _PENDING_CLAIMS.append({
            "id": claim_id, "user_id": email, "project_id": project_id or "",
            "titles": list(new_titles), "created_at": datetime.now(timezone.utc).timestamp(),
        })
        result = {"queued": queued, "queue_position": queue_position,
                  "claim_id": claim_id}
        if queued:
            result["message"] = "Another job is running. Yours will start when it finishes."
        return result


# --- abuse flags (flag, NEVER auto-ban) -------------------------------------

def create_abuse_flag(user_id: str, reason: str, details: str = "") -> dict:
    """Create a flag (status 'new'). Dedupes: the same user+reason
    within 7 days does not create a second open flag."""
    user_id = (user_id or "").strip().lower()
    now = datetime.now(timezone.utc)
    with _LOCK:
        store = _load_json(ABUSE_FLAGS_PATH, {"flags": []})
        flags = store.setdefault("flags", [])
        for flag in flags:
            if (flag.get("user_id") == user_id and flag.get("reason") == reason
                    and flag.get("status") in ("new", "reviewed")):
                created = _parse_iso(flag.get("created_at"))
                if created is not None and (now - created) < timedelta(days=7):
                    return flag
        flag = {
            "id": f"abf_{uuid.uuid4().hex[:12]}",
            "user_id": user_id, "reason": reason, "details": details,
            "status": "new", "created_at": _now_iso(),
        }
        flags.append(flag)
        _save_json(ABUSE_FLAGS_PATH, store)
    return flag


def list_abuse_flags(status: str | None = None) -> list[dict]:
    with _LOCK:
        flags = list(_load_json(ABUSE_FLAGS_PATH, {"flags": []}).get("flags") or [])
    if status:
        flags = [f for f in flags if f.get("status") == status]
    return list(reversed(flags))


def act_on_abuse_flag(flag_id: str, action: str, note: str = "") -> dict | None:
    """Admin action on a flag. review -> reviewed, dismiss ->
    dismissed, warn/limit/suspend -> actioned (the action is
    recorded; NO automatic ban/suspend is applied by this code —
    a suspension is a separate admin decision outside this module)."""
    mapping = {"review": "reviewed", "dismiss": "dismissed",
               "warn": "actioned", "limit": "actioned", "suspend": "actioned"}
    if action not in mapping:
        raise ValueError(f"Unknown abuse-flag action: {action}.")
    with _LOCK:
        store = _load_json(ABUSE_FLAGS_PATH, {"flags": []})
        for flag in store.get("flags") or []:
            if flag.get("id") == flag_id:
                flag["status"] = mapping[action]
                flag["admin_action"] = action
                flag["admin_note"] = (note or "")[:500]
                flag["actioned_at"] = _now_iso()
                _save_json(ABUSE_FLAGS_PATH, store)
                return flag
    return None


def _maybe_flag_repeated_caps(email: str) -> None:
    """Flag when an account hits a safety cap on 5+ distinct days in
    the last 7 days. Runs after every safety block (cheap: the
    events file is small)."""
    try:
        now = datetime.now(timezone.utc)
        week_ago = now - timedelta(days=7)
        with _LOCK:
            events = list(_load_json(SAFETY_EVENTS_PATH, {"events": []}).get("events") or [])
        days = set()
        for event in events:
            if (event.get("user_id") or "").lower() != email:
                continue
            created = _parse_iso(event.get("created_at"))
            if created is None or created < week_ago:
                continue
            tz_name = get_timezone(email)
            days.add(created.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m-%d"))
        if len(days) >= 5:
            create_abuse_flag(email, "repeated_safety_caps",
                              f"Hit a safety cap on {len(days)} distinct days in the last 7 days.")
    except Exception:
        pass


def run_abuse_checks(email: str) -> list[dict]:
    """Detectors that have real data available. Returns the flags
    created (possibly empty). Detectors WITHOUT usable data are NOT
    faked — see the report: tiny/duplicate-upload and traffic-spike
    detection have no per-user durable signal in this codebase yet.
    - same device, many accounts: devices.json audit entries group
      distinct emails per device id (>=3 -> flag).
    - repeated failed/cancelled jobs: >=5 in the last 24h -> flag."""
    email = (email or "").strip().lower()
    created: list[dict] = []
    try:
        from . import devices as devices_mod

        store = devices_mod._load()
        by_device: dict[str, set[str]] = {}
        for entry in store.get("audit") or []:
            device = (entry.get("device_id") or "").strip()
            who = (entry.get("email") or "").strip().lower()
            if device and who:
                by_device.setdefault(device, set()).add(who)
        for device, emails in by_device.items():
            if email in emails and len(emails) >= 3:
                created.append(create_abuse_flag(
                    email, "many_accounts_one_device",
                    f"Device {device[:16]} has been used by {len(emails)} accounts."))
    except Exception:
        pass
    try:
        from . import progress as progress_mod

        now = time.time()
        failed = 0
        for job in list(progress_mod.JOBS.values()):
            if (job.get("user_email") or "").lower() != email:
                continue
            if (job.get("status") or "") in ("failed", "cancelled"):
                updated = float(job.get("updated_at") or 0)
                if now - updated < 86400:
                    failed += 1
        if failed >= 5:
            created.append(create_abuse_flag(
                email, "repeated_failed_jobs",
                f"{failed} failed/cancelled jobs in the last 24 hours."))
    except Exception:
        pass
    return created


# --- analyze accept helper (Task 1.3) ---------------------------------------

def check_and_reserve_for_analyze(email: str, project: dict, now: datetime | None = None,
                                  workspace_id: str | None = None) -> dict | None:
    """The analyze accept-path gate. Returns the reserve dict, or
    None when no transcription minutes are charged:
    - a job is already running for this project (trigger_analysis
      will reuse it — never double-reserve), or
    - a transcript already exists (re-analysis / caption-only change
      does not re-run transcription, so it charges nothing).
    Raises LimitError for VIDEO_TOO_LONG / STORAGE_FULL / weekly
    blocks. Storage + video-length checks run even when no reserve
    is needed (a too-long video is still refused). With a workspace
    (read from the project when not passed), the video-length and
    storage gates resolve their plan from the OWNER, and the reserve
    is workspace-scoped."""
    email = (email or "").strip().lower()
    now = now or datetime.now(timezone.utc)
    from . import progress as progress_mod
    from . import subscriptions as subscriptions_mod

    if workspace_id is None:
        workspace_id = project.get("workspace_id")
    if workspace_id:
        from . import workspaces as workspaces_mod

        ws = workspaces_mod.get_workspace(workspace_id)
        if ws is None:
            raise ValueError(f"Unknown workspace: {workspace_id}.")
        owner_email = ws["owner_email"]
        plan = subscriptions_mod.effective_plan(owner_email)
    else:
        owner_email = email
        plan = subscriptions_mod.effective_plan(email)
    duration_sec = float(project.get("duration_sec") or 0)
    minutes = round(duration_sec / 60, 2) if duration_sec > 0 else 0.0
    # Video too long for the plan (checked first — it is a property
    # of the video, not of today's usage).
    max_video = getattr(plan, "max_video_minutes", None)
    if max_video is not None and minutes > float(max_video) + 1e-9:
        raise LimitError(
            "VIDEO_TOO_LONG",
            f"This video is {math.ceil(minutes)} minutes — your {plan.name} plan "
            f"allows videos up to {int(max_video)} minutes. Upgrade your plan "
            f"for longer videos, or use a shorter video.",
            resets_at=None, action="upgrade")
    # Storage: already over quota blocks new work.
    try:
        from . import storage_usage as storage_usage_mod

        if workspace_id:
            usage = storage_usage_mod.compute_workspace_usage(workspace_id, plan)
        else:
            usage = storage_usage_mod.compute_usage(email, plan)
        if usage["over_quota"]:
            raise LimitError(
                "STORAGE_FULL",
                f"Storage full: you are using {storage_usage_mod.human_bytes(usage['usage_bytes'])} "
                f"of {storage_usage_mod.human_bytes(usage['limit_bytes'])} on the {plan.name} plan. "
                "Delete old projects to free space, then try again — or upgrade your plan.",
                resets_at=None, action="upgrade")
    except LimitError:
        raise
    except Exception:
        pass
    # Reuse / already-transcribed: no new transcription, no charge.
    if progress_mod.active_job_for(project.get("id"), kind="analyze") is not None:
        return None
    try:
        from . import analysis as analysis_mod

        existing = analysis_mod.load_analysis(project.get("id") or "")
        if existing and (existing.get("segments") or existing.get("text")):
            return None
    except Exception:
        pass
    if minutes <= 0:
        return None
    return check_and_reserve(email, project.get("id"), minutes, now=now,
                             workspace_id=workspace_id)
