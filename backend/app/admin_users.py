"""Admin users dashboard (read-only).

GET /api/admin/users lists every real user from the Supabase Admin
API (service key) joined with the server-side local records:

  plan     — subscriptions.py (Starter when the user has no record;
             read via list_subscriptions(), never get_subscription(),
             so listing never auto-provisions a record)
  status   — "banned" when the email has an active ban in Supabase
             (the anti-cheat store, redesign 2026-11-27), else
             "blocked" while an active suspension or an active
             progressive login lock is in force for that email, else
             "active"
  storage  — real on-disk bytes from storage_usage.project_usage,
             summed over the user's projects in a single pass
  credits  — minutes/clips remaining, computed read-only from the
             credits store + plan + referral bonus (never
             credits.get_balance(), which auto-provisions and saves)
  joined   — created_at from the Supabase user record

Never invents a user: every row comes from the Supabase Admin API
list. Search filters by email server-side; pagination
(limit/offset) is server-side. Stats buckets are disjoint so the
dashboard identity always holds: total = vip + free + banned +
blocked, where vip/free count paid/Starter users who are neither
banned nor blocked.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from . import anticheat as anticheat_mod
from . import plans as plans_mod
from . import projects as projects_mod
from . import referrals as referrals_mod
from . import storage_usage as storage_usage_mod
from . import subscriptions as subscriptions_mod
from . import supabase_auth as supabase_auth_mod

# Credits store path, read-only here (credits.py owns writes).
_CREDITS_DIR_ENV = os.environ.get("SHORTSAGE_CREDITS_DATA_DIR")
_CREDITS_DIR = Path(_CREDITS_DIR_ENV) if _CREDITS_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
CREDITS_PATH = _CREDITS_DIR / "credits.json"

PAID_PLANS = {"creator", "studio-pro", "enterprise"}
MAX_LIMIT = 100
DEFAULT_LIMIT = 50


def _current_period() -> str:
    """Calendar month key, UTC: 'YYYY-MM' (mirrors credits.py)."""
    return datetime.now(timezone.utc).strftime("%Y-%m")


def credits_balance(email: str, plan) -> dict:
    """Minutes/clips remaining, read-only. Same formula as
    credits.get_balance() minus live in-memory holds (transient
    reservations are not part of a settled list view) and without
    the auto-provision + save that get_balance() does. A user with
    no credits record has used nothing; usage from a past month
    does not count against the current month."""
    email = (email or "").strip().lower()
    minutes_used = 0.0
    clips_used = 0
    granted_minutes = 0.0
    granted_clips = 0
    try:
        store = json.loads(CREDITS_PATH.read_text(encoding="utf-8"))
        rec = (store.get("users") or {}).get(email) if isinstance(store, dict) else None
        if isinstance(rec, dict):
            # Monthly reset: usage from a previous period is spent.
            if rec.get("period") in (None, _current_period()):
                minutes_used = float(rec.get("minutes_used") or 0)
                clips_used = int(rec.get("clips_used") or 0)
            granted_minutes = float(rec.get("granted_minutes") or 0)
            granted_clips = int(rec.get("granted_clips") or 0)
    except (FileNotFoundError, json.JSONDecodeError, OSError, TypeError, ValueError):
        pass
    try:
        bonus = referrals_mod.get_balance(email)
        # Task 3: same offset as credits.get_balance — referral
        # minutes issued as buckets are spendable there, not here,
        # so one reward is never counted twice.
        from . import topups as topups_mod
        bonus_minutes = max(0.0, float(bonus.get("minutes") or 0)
                            - topups_mod.referral_minutes_issued(email))
        bonus_clips = int(bonus.get("credits") or 0)
    except Exception:
        bonus_minutes, bonus_clips = 0.0, 0
    minutes_total = round(float(plan.processing_minutes_per_month) + granted_minutes + bonus_minutes, 2)
    clips_total = int(plan.max_clips_per_month) + granted_clips + bonus_clips
    return {
        "minutes_remaining": round(max(0.0, minutes_total - minutes_used), 2),
        "clips_remaining": max(0, clips_total - clips_used),
        "minutes_total": minutes_total,
        "clips_total": clips_total,
    }


def list_users(search: str | None = None, limit: int = DEFAULT_LIMIT,
               offset: int = 0) -> dict:
    """All real users + joins, paginated server-side.

    Returns {"users": [page], "total": <filtered count>, "limit",
    "offset", "stats": {"total", "vip", "free", "banned", "blocked",
    "active"}}. Stats are computed over ALL users (before the search
    filter); total is the filtered count for pagination."""
    limit = max(1, min(int(limit), MAX_LIMIT))
    offset = max(0, int(offset))
    q = (search or "").strip().lower()

    raw_users = supabase_auth_mod.admin_list_all_users()

    # Bulk security state, fetched ONCE for the whole list: the
    # per-user calls cost one Supabase round trip each (~1-2 s via
    # the egress proxy), so a 19-user list did 57 trips and timed
    # out. Same rules as the single-user calls, joined in memory.
    bans_by_email = anticheat_mod.get_active_bans_by_email()
    locks_by_email = anticheat_mod.get_lock_rows_by_email()
    suspensions_by_email = anticheat_mod.get_active_suspensions_by_email()

    # Local joins, read-only, loaded once for the whole list.
    plan_by_email = {}
    for rec in subscriptions_mod.list_subscriptions():
        email = (rec.get("email") or "").strip().lower()
        if email:
            plan_by_email[email] = rec.get("plan_slug") or "starter"
    usage_by_email: dict[str, int] = {}
    for project in projects_mod.list_projects():
        email = (project.get("user_email") or "").strip().lower()
        if not email:
            continue
        try:
            total = int(storage_usage_mod.project_usage(project).get("total_bytes") or 0)
        except Exception:
            total = 0
        usage_by_email[email] = usage_by_email.get(email, 0) + total

    rows = []
    for user in raw_users:
        if not isinstance(user, dict):
            continue
        email = (user.get("email") or "").strip().lower()
        if not email:
            continue
        plan_slug = plan_by_email.get(email) or "starter"
        plan = plans_mod.get_plan(plan_slug) or plans_mod.get_plan("starter")
        banned = email in bans_by_email
        # "Blocked" in this dashboard means the account cannot log in
        # right now for a security reason that is not a ban: an active
        # suspension, or an active progressive login lock. Temporary
        # actor blocks (IP/device) are not account states, so they do
        # not show here.
        locked = anticheat_mod.lock_status_from_row(locks_by_email.get(email))["locked"]
        blocked = (not banned) and (
            email in suspensions_by_email or locked)
        status = "banned" if banned else ("blocked" if blocked else "active")
        joined_at = user.get("created_at")
        rows.append({
            "email": email,
            "plan": plan.slug,
            "plan_name": plan.name,
            "status": status,
            "storage_used_bytes": usage_by_email.get(email, 0),
            "storage_used": storage_usage_mod.human_bytes(usage_by_email.get(email, 0)),
            "credits_balance": credits_balance(email, plan),
            "joined_at": joined_at if isinstance(joined_at, str) else None,
        })
    rows.sort(key=lambda r: r["joined_at"] or "", reverse=True)

    stats = {
        "total": len(rows),
        "vip": sum(1 for r in rows if r["plan"] in PAID_PLANS and r["status"] == "active"),
        "free": sum(1 for r in rows if r["plan"] not in PAID_PLANS and r["status"] == "active"),
        "banned": sum(1 for r in rows if r["status"] == "banned"),
        "blocked": sum(1 for r in rows if r["status"] == "blocked"),
        "active": sum(1 for r in rows if r["status"] == "active"),
    }

    if q:
        rows = [r for r in rows if q in r["email"]]
    total = len(rows)
    return {
        "users": rows[offset:offset + limit],
        "total": total,
        "limit": limit,
        "offset": offset,
        "stats": stats,
    }
