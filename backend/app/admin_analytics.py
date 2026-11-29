"""Live admin activity + range stats + revenue (admin-only).

Everything here is computed SERVER-SIDE from stored data — the
admin page displays what these functions return and never invents
a number. The stores read (all read-only; nothing here writes
except the storage snapshot, one row per day):

  live jobs      progress.JOBS + queue.queue_status()
                 (a job is live while its status is not terminal;
                 "running" = claimed by a worker, "queued" = waiting
                 for a slot, "waiting" = live but in neither set,
                 e.g. a Pro job paused for the Pro limit)
  signups        Supabase Admin API user list (created_at)
  free vs paid   subscriptions.list_subscriptions()
  conversions    subscription history: an entry whose plan was free
                 (starter) and whose following state is paid — its
                 ended_at is the conversion time; each user counts
                 once per window (first conversion there)
  minutes        usage_limits usage_ledger.json, kind == "charge"
  videos         analyze jobs with status done (updated_at in range)
  renders        usage_limits render_log.json rows
  plan revenue   payments.json orders, status == "paid" (a refund
                 flips the status to "refunded", so refunded orders
                 are excluded by the status alone)
  top-up revenue topup_orders.json rows, status == "paid"
  storage        live snapshot (no time series exists in stored
                 data) + storage_snapshots.json, one row per UTC
                 date, recorded when the stats endpoint runs

Ranges are trailing UTC windows, labelled honestly: day = last
24 h, week = last 7 d, month = last 30 d, quarter = last 90 d,
year = last 365 d.

Revenue is reported PER CURRENCY (INR total + USD total) — INR and
USD are never summed into one number. Offers revenue is a SUBSET
of plans revenue (an offer applies to a plan order), never added
on top: entire total = plans + top-ups. Top-up rows carry no
paid_at, so their paid time is updated_at (set when the status
flips to paid).
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import payments as payments_mod
from . import plans as plans_mod
from . import progress as progress_mod
from . import projects as projects_mod
from . import queue as queue_mod
from . import storage_usage as storage_usage_mod
from . import subscriptions as subscriptions_mod
from . import supabase_auth as supabase_auth_mod
from . import topups as topups_mod
from . import usage_limits as usage_limits_mod

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_ANALYTICS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
SNAPSHOTS_PATH = DATA_DIR / "storage_snapshots.json"

PAID_PLANS = {"creator", "studio-pro", "enterprise"}
TERMINAL_JOB_STATUSES = {"done", "failed", "cancelled"}

# Trailing windows in days. "month" is 30 days and "year" 365 —
# labelled as such in the response, never as calendar months.
RANGES: dict[str, int] = {"day": 1, "week": 7, "month": 30, "quarter": 90, "year": 365}
RANGE_LABELS: dict[str, str] = {
    "day": "Last 24 hours",
    "week": "Last 7 days",
    "month": "Last 30 days",
    "quarter": "Last 90 days",
    "year": "Last 365 days",
}


def _parse_iso(value) -> datetime | None:
    """An ISO timestamp (or epoch number) -> aware UTC datetime."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _epoch(value) -> float | None:
    """An epoch float or an ISO timestamp -> epoch seconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    dt = _parse_iso(value)
    return dt.timestamp() if dt is not None else None


def range_window(range_key: str, now: datetime | None = None) -> tuple[datetime, datetime, str]:
    """(start, end, label) for a range key. Unknown key -> ValueError."""
    key = (range_key or "day").strip().lower()
    if key not in RANGES:
        raise ValueError(f"Unknown range: {range_key!r} (day, week, month, quarter, year).")
    now = now or datetime.now(timezone.utc)
    return now - timedelta(days=RANGES[key]), now, RANGE_LABELS[key]


def _in_window(ts, start: datetime, end: datetime) -> bool:
    dt = _parse_iso(ts) if not isinstance(ts, (int, float)) else datetime.fromtimestamp(float(ts), tz=timezone.utc)
    return dt is not None and start <= dt < end


# --- Live activity ------------------------------------------------------------


def live_activity(now: float | None = None) -> dict:
    """Jobs running right now, with their owner and project. The
    queue is the source of truth for running/queued; a live job in
    neither set is 'waiting' (e.g. a Pro job paused for the Pro
    limit, or a job whose worker died with the record). A job whose
    record has not been touched for longer than the job timeout is
    NOT live — its worker is gone (a restart never picks it up
    again) — so it is reported separately as stale, never as
    running."""
    now = now or time.time()
    try:
        queue = queue_mod.queue_status()
    except Exception:
        queue = {"pending_count": 0, "active_count": 0, "pending_job_ids": [],
                 "active_job_ids": [], "max_heavy_jobs": 1, "job_timeout_sec": 1800,
                 "backend": "unavailable"}
    active_ids = set(queue.get("active_job_ids") or [])
    pending_ids = list(queue.get("pending_job_ids") or [])
    pending_set = set(pending_ids)
    try:
        timeout_sec = float(queue.get("job_timeout_sec") or 1800)
    except (TypeError, ValueError):
        timeout_sec = 1800.0
    stale_cutoff = now - max(timeout_sec, 1800.0)

    jobs = []
    stale_jobs = []
    for job in sorted(progress_mod.JOBS.values(), key=lambda j: j.get("started_at") or 0, reverse=True):
        if (job.get("status") or "") in TERMINAL_JOB_STATUSES:
            continue
        job_id = job.get("id")
        if job_id in active_ids:
            queue_state = "running"
        elif job_id in pending_set:
            queue_state = "queued"
        else:
            queue_state = "waiting"
        project = None
        project_id = job.get("project_id")
        if project_id:
            try:
                project = projects_mod.get_project(project_id)
            except Exception:
                project = None
        pro_wait = None
        if job.get("pro_wait_reason"):
            pro_wait = {"reason": job.get("pro_wait_reason"), "since": job.get("pro_wait_since")}
        row = {
            "id": job_id,
            "kind": job.get("kind", "upload"),
            "video_name": job.get("video_name"),
            "user_email": job.get("user_email"),
            "project_id": project_id,
            "project_title": (project or {}).get("title") if project else None,
            "status": job.get("status"),
            "stage": job.get("stage"),
            "stage_label": progress_mod.stage_label(job.get("stage") or ""),
            "percent": job.get("percent", 0.0),
            "elapsed_seconds": round(max(0.0, now - float(job.get("started_at") or now)), 1),
            "queue_state": queue_state,
            "queue_position": (pending_ids.index(job_id) + 1) if job_id in pending_set else None,
            "pro_wait": pro_wait,
            "updated_at": job.get("updated_at"),
        }
        updated = _epoch(job.get("updated_at"))
        # Only a "waiting" job can go stale: a job the live queue
        # still holds (running or queued) is live by definition, no
        # matter how long it has waited for a slot.
        if queue_state == "waiting" and updated is not None and updated < stale_cutoff:
            row["queue_state"] = "stale"
            row["queue_position"] = None
            stale_jobs.append(row)
        else:
            jobs.append(row)
    return {
        "queue": {
            "backend": queue.get("backend"),
            "pending_count": int(queue.get("pending_count") or 0),
            "active_count": int(queue.get("active_count") or 0),
            "max_heavy_jobs": queue.get("max_heavy_jobs"),
            "job_timeout_sec": queue.get("job_timeout_sec"),
        },
        "running_count": sum(1 for j in jobs if j["queue_state"] == "running"),
        "queued_count": sum(1 for j in jobs if j["queue_state"] == "queued"),
        "waiting_count": sum(1 for j in jobs if j["queue_state"] == "waiting"),
        "stale_count": len(stale_jobs),
        "jobs": jobs,
        "stale_jobs": stale_jobs[:10],
    }


# --- Storage snapshots --------------------------------------------------------


def _load_snapshots() -> list[dict]:
    try:
        data = json.loads(SNAPSHOTS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("snapshots"), list):
            return [dict(r) for r in data["snapshots"]]
    except (OSError, ValueError):
        pass
    return []


def _save_snapshots(rows: list[dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SNAPSHOTS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps({"snapshots": rows}, indent=2), encoding="utf-8")
    os.replace(tmp, SNAPSHOTS_PATH)


def record_storage_snapshot(now: datetime | None = None) -> dict | None:
    """One snapshot per UTC date (idempotent — a second call the
    same day is a no-op). Best-effort: any failure returns None and
    never breaks the stats endpoint. The snapshot is the live total
    across every project, summed exactly like the admin users page
    does (project_usage per project)."""
    now = now or datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    try:
        rows = _load_snapshots()
        if any(r.get("date") == today for r in rows):
            return next(r for r in rows if r.get("date") == today)
        total_bytes = 0
        owners: set[str] = set()
        projects = projects_mod.list_projects()
        for project in projects:
            email = (project.get("user_email") or "").strip().lower()
            if email:
                owners.add(email)
            try:
                total_bytes += int(storage_usage_mod.project_usage(project).get("total_bytes") or 0)
            except Exception:
                continue
        row = {"date": today, "total_bytes": total_bytes,
               "users": len(owners), "projects": len(projects)}
        rows.append(row)
        rows.sort(key=lambda r: r.get("date") or "")
        _save_snapshots(rows)
        return row
    except Exception:
        return None


def storage_now() -> dict:
    """Live storage total right now (same sum as the snapshot)."""
    total_bytes = 0
    owners: set[str] = set()
    projects = projects_mod.list_projects()
    for project in projects:
        email = (project.get("user_email") or "").strip().lower()
        if email:
            owners.add(email)
        try:
            total_bytes += int(storage_usage_mod.project_usage(project).get("total_bytes") or 0)
        except Exception:
            continue
    return {"total_bytes": total_bytes, "users": len(owners), "projects": len(projects)}


# --- Range stats --------------------------------------------------------------


def _conversion_events(subscriptions: list[dict], start: datetime, end: datetime) -> list[dict]:
    """Free -> paid conversions in the window, from subscription
    history. A conversion is a history entry whose plan was free
    and whose following state (next entry, or the current plan) is
    paid; its ended_at is the conversion time. Each user counts
    ONCE per window (their first conversion there) — repeated
    plan flips in tests must never inflate the number."""
    events = []
    seen: set[str] = set()
    candidates = []
    for rec in subscriptions:
        email = (rec.get("email") or "").strip().lower()
        if not email:
            continue
        history = rec.get("history") or []
        current = (rec.get("plan_slug") or "starter").strip().lower()
        for i, entry in enumerate(history):
            prev_plan = (entry.get("plan_slug") or "starter").strip().lower()
            if prev_plan in PAID_PLANS:
                continue
            following = current
            if i + 1 < len(history):
                following = (history[i + 1].get("plan_slug") or "starter").strip().lower()
            if following not in PAID_PLANS:
                continue
            ended_at = _parse_iso(entry.get("ended_at"))
            if ended_at is not None and start <= ended_at < end:
                candidates.append({"email": email, "converted_at": ended_at.isoformat(),
                                   "from_plan": prev_plan, "to_plan": following})
    candidates.sort(key=lambda e: e["converted_at"])
    for event in candidates:
        if event["email"] in seen:
            continue
        seen.add(event["email"])
        events.append(event)
    return events


def _revenue_in_window(start: datetime, end: datetime) -> dict:
    """Revenue from successful payments only, per currency.
    Plans and top-ups are separate buckets; offers revenue is the
    subset of plan orders that carry an offer (never added on top).
    Entire total = plans + top-ups, per currency."""
    def bucket() -> dict:
        return {"minor": 0, "major": 0.0, "count": 0}

    plans: dict[str, dict] = {}
    offers: dict[str, dict] = {}
    offers_by_id: dict[str, dict] = {}
    topups: dict[str, dict] = {}
    try:
        orders = (payments_mod._load_orders().get("orders") or {}).values()
    except Exception:
        orders = []
    for order in orders:
        if (order.get("status") or "") != "paid":
            continue
        paid_at = _parse_iso(order.get("paid_at")) or _parse_iso(order.get("created_at"))
        if paid_at is None or not (start <= paid_at < end):
            continue
        currency = str(order.get("currency") or "INR").upper()
        minor = int(order.get("amount_minor") or 0)
        if minor <= 0:
            continue
        slot = plans.setdefault(currency, bucket())
        slot["minor"] += minor
        slot["count"] += 1
        offer = order.get("offer") or {}
        if offer and offer.get("id"):
            oslot = offers.setdefault(currency, bucket())
            oslot["minor"] += minor
            oslot["count"] += 1
            by_id = offers_by_id.setdefault(str(offer.get("id")), {})
            b = by_id.setdefault(currency, bucket())
            b["minor"] += minor
            b["count"] += 1
    try:
        topup_rows = (topups_mod._load_json(topups_mod.ORDERS_PATH, {"orders": []}).get("orders") or [])
    except Exception:
        topup_rows = []
    for row in topup_rows:
        if (row.get("status") or "") != "paid":
            continue
        # Top-up rows carry no paid_at; updated_at is set when the
        # status flips to paid.
        paid_at = _parse_iso(row.get("updated_at")) or _parse_iso(row.get("created_at"))
        if paid_at is None or not (start <= paid_at < end):
            continue
        currency = str(row.get("currency") or "INR").upper()
        minor = int(row.get("amount_minor") or 0)
        if minor <= 0:
            continue
        slot = topups.setdefault(currency, bucket())
        slot["minor"] += minor
        slot["count"] += 1

    # The API contract is plain major-unit amounts per currency
    # (what the admin page renders with .toFixed(2)). Counts stay
    # out of the response — the page never needs them.
    def finalize(d: dict[str, dict]) -> dict[str, float]:
        return {cur: round(v["minor"] / 100, 2) for cur, v in sorted(d.items())}

    total: dict[str, float] = {}
    for cur in set(plans) | set(topups):
        minor = plans.get(cur, {}).get("minor", 0) + topups.get(cur, {}).get("minor", 0)
        total[cur] = round(minor / 100, 2)
    return {
        "plans": finalize(plans),
        "offers": finalize(offers),
        "offers_by_id": {oid: finalize(per_cur) for oid, per_cur in sorted(offers_by_id.items())},
        "topups": finalize(topups),
        "total": {cur: v for cur, v in sorted(total.items())},
    }


def range_stats(range_key: str, now: datetime | None = None) -> dict:
    """All range numbers for the admin activity page. Every number
    comes from a stored record; when a source is unreachable the
    section reports 0 with an error note instead of a guess."""
    start, end, label = range_window(range_key, now)
    errors: list[str] = []

    # Users: signups in the window + current free/paid split.
    signups = 0
    total_users = 0
    free_users = 0
    paid_users = 0
    try:
        raw_users = supabase_auth_mod.admin_list_all_users()
        total_users = len(raw_users)
        for user in raw_users:
            if _in_window(user.get("created_at"), start, end):
                signups += 1
    except Exception as exc:
        errors.append(f"Could not list users from the auth service: {exc}")
        raw_users = []
    try:
        subscriptions = subscriptions_mod.list_subscriptions()
    except Exception as exc:
        errors.append(f"Could not read subscriptions: {exc}")
        subscriptions = []
    plan_by_email = {}
    for rec in subscriptions:
        email = (rec.get("email") or "").strip().lower()
        if email:
            plan_by_email[email] = (rec.get("plan_slug") or "starter").strip().lower()
    for user in raw_users:
        email = (user.get("email") or "").strip().lower()
        if not email:
            continue
        if plan_by_email.get(email, "starter") in PAID_PLANS:
            paid_users += 1
        else:
            free_users += 1

    conversions = _conversion_events(subscriptions, start, end)
    conversion_rate = (round(len(conversions) / signups * 100, 1)
                       if signups > 0 else None)

    # Minutes: charge rows in the window.
    minutes_used = 0.0
    try:
        ledger_rows = usage_limits_mod._load_ledger().get("rows") or []
        for row in ledger_rows:
            if (row.get("kind") or "") != "charge":
                continue
            if _in_window(row.get("created_at"), start, end):
                minutes_used = round(minutes_used + float(row.get("minutes") or 0), 2)
    except Exception as exc:
        errors.append(f"Could not read the usage ledger: {exc}")

    # Videos analysed + renders in the window.
    analysed = 0
    try:
        for job in progress_mod.JOBS.values():
            if (job.get("kind") or "") != "analyze":
                continue
            if (job.get("status") or "") != "done":
                continue
            if _in_window(job.get("updated_at"), start, end):
                analysed += 1
    except Exception as exc:
        errors.append(f"Could not read jobs: {exc}")
    renders = 0
    render_seconds = 0.0
    try:
        render_rows = usage_limits_mod._load_json(
            usage_limits_mod.RENDER_LOG_PATH, {"rows": []}).get("rows") or []
        for row in render_rows:
            if _in_window(row.get("created_at"), start, end):
                renders += 1
                render_seconds = round(render_seconds + float(row.get("seconds") or 0), 2)
    except Exception as exc:
        errors.append(f"Could not read the render log: {exc}")

    revenue = _revenue_in_window(start, end)

    # Storage: live now + one snapshot per day (recorded here).
    snapshot = record_storage_snapshot(now)
    try:
        now_storage = storage_now()
    except Exception as exc:
        errors.append(f"Could not measure storage: {exc}")
        now_storage = {"total_bytes": 0, "users": 0, "projects": 0}
    snapshots = [r for r in _load_snapshots()
                 if _parse_iso(r.get("date")) is not None
                 and start.date() <= _parse_iso(r.get("date")).date() <= end.date()]

    return {
        "range": (range_key or "day").strip().lower(),
        "label": label,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "users": {"total": total_users, "free": free_users, "paid": paid_users,
                  "signups_in_range": signups},
        "conversions": {"count": len(conversions), "rate_percent": conversion_rate,
                        "events": conversions[:50]},
        "usage": {"minutes_used": minutes_used, "videos_analysed": analysed,
                  "renders": renders, "render_seconds": render_seconds},
        "revenue": revenue,
        "storage": {"now": now_storage, "snapshots": snapshots,
                    "snapshot_note": ("Storage history starts the day this feature "
                                      "shipped — one snapshot per day; earlier days "
                                      "have no stored history.")},
        "errors": errors,
    }


# --- Flash sale (public) ------------------------------------------------------


def flash_sale_public() -> dict:
    """The live flash sale(s) with server-computed prices, for the
    pricing page and the site-wide banner. Both currencies are
    priced (the frontend shows its own). Prices come from the same
    server price table the checkout uses — the page never prices
    anything itself. When several sales are live, each plan +
    billing is priced by the first sale covering it (the same rule
    the checkout uses); the banner shows the first live sale."""
    from . import offers as offers_mod

    sales = offers_mod.active_flash_sales()
    now = datetime.now(timezone.utc)
    if not sales:
        return {"active": False, "sale": None, "server_now": now.isoformat(), "prices": []}
    sale = sales[0]
    prices = []
    for plan in plans_mod.load_all_plans():
        if plan.pricing_mode != "fixed" or not plan.is_active:
            continue
        for billing in ("monthly", "yearly"):
            if billing == "yearly" and not plan.yearly_enabled:
                continue
            covering = offers_mod.flash_sale_for(plan.slug, billing, now)
            if covering is None:
                continue
            percent = float(covering.get("percent") or 0)
            for currency in ("INR", "USD"):
                try:
                    # amount_for is the chargeable amount: monthly
                    # price, or the full-year total for yearly.
                    total_minor, total_major = payments_mod.amount_for(plan.slug, billing, currency)
                except ValueError:
                    continue
                if billing == "yearly":
                    # The card's big price is the per-month
                    # equivalent (the total is the small line), so
                    # the sale price follows the same split.
                    equiv = (plan.price_yearly_monthly_equiv_inr_paise if currency == "INR"
                             else plan.price_yearly_monthly_equiv_usd_cents)
                    if equiv is None or equiv <= 0:
                        continue
                    base_minor, base_major = equiv, equiv / 100
                    base_total_minor = total_minor
                else:
                    base_minor, base_major = total_minor, total_major
                    base_total_minor = None
                sale_minor = int(round(base_minor * (100 - percent) / 100))
                sale_major = round(base_minor * (100 - percent) / 100, 2) / 100
                prices.append({
                    "plan_slug": plan.slug, "billing": billing, "currency": currency,
                    "percent": percent, "base_minor": base_minor, "base_major": base_major,
                    "base_total_minor": base_total_minor,
                    "sale_minor": sale_minor, "sale_major": sale_major,
                    "sale_total_minor": (int(round(base_total_minor * (100 - percent) / 100))
                                         if base_total_minor else None),
                })
    return {"active": True, "sale": offers_mod.public_offer(sale),
            "server_now": now.isoformat(), "prices": prices}
