"""Credits ledger for ShortSage (Phase 6 — server-only).

One ledger per user, durable in ``backend/data/credits.json`` (env
override ``SHORTSAGE_CREDITS_DATA_DIR`` — the None-aware form).
Nothing about a balance is ever taken from the client: the
frontend only displays what GET /api/billing/credits returns.

What a user has each month:
  plan minutes/clips — from their server-owned subscription plan
    (subscriptions.py; Starter 30 min / 10 clips, Creator 180/60,
    Studio Pro 600/200, Enterprise 2000/unlimited),
  + granted minutes/clips — admin top-ups (never reset),
  + referral bonus minutes/clips — read live from referrals.py
    (earned by refer-and-earn; never reset),
  + top-up pool minutes — bought top-ups (₹99 = 60 minutes, valid
    6 months). A pool is a CONSUMABLE pool, not a monthly allowance:
    spending draws the monthly allowance first and the pool only
    for the excess, and the pool shrinks as it is spent. Expired
    pool minutes simply drop out of the balance.
  - minutes_used / clips_used this calendar month.

Deduction happens ONLY on a successful render (failed renders never
deduct — promised in the Terms page). The flow is reserve -> commit
(or release):
  * at trigger time (render/trim/combine) the endpoint reserves the
    exact estimated cost — the check and the hold are atomic under
    one lock, so two concurrent renders can never double-spend the
    same minutes (the second gets a plain 422).
  * the worker commits only the ACTUAL cost (clips that really
    rendered, their real durations) and releases the rest; on any
    failure it releases the whole hold.
  * a reservation expires after 2 hours (a crashed worker's hold
    self-cleans; the sweep runs on every access).

Balances can never go negative: every mutation clamps at zero, and
an admin adjust can only remove granted top-ups, never plan quota.
Every mutation is appended to the per-user ledger and admin
grants/adjusts are also written to the audit log.
"""
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import referrals as referrals_mod
from . import subscriptions as subscriptions_mod
from . import topups as topups_mod

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_CREDITS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "credits.json"
AUDIT_PATH = DATA_DIR / "credits_audit.log"

RESERVATION_TTL_SEC = 2 * 60 * 60  # 2 hours

# WEEKLY-ONLY (2026-11-23): the monthly minutes/clips system in
# this module no longer enforces anything. The ONLY minute limit is
# the weekly limit in usage_limits.py. When this flag is on (the
# default), check_available() always passes, record_period_grant()
# is a no-op, and the render/trim/combine paths in main.py skip
# their credits reserve entirely (the minutes were already charged
# once, at analyze, against the weekly limit). The stored ledger
# (credits.json) is NEVER deleted, so setting
# SHORTSAGE_WEEKLY_ONLY_LIMITS=0 and restarting restores the old
# monthly enforcement — that is the rollback (see
# usage_limits.run_weekly_only_migration()). Live Watch still uses
# reserve/commit/release as bookkeeping; with the flag on those
# calls succeed without a monthly cap.
def weekly_only_limits() -> bool:
    return os.environ.get("SHORTSAGE_WEEKLY_ONLY_LIMITS", "1") != "0"


_LOCK = threading.RLock()
# In-memory holds: reservation_id -> {email, minutes, clips, reason,
# ref, created_at, expires_at}. Workers run in-process, so a hold
# only needs to live until the worker settles it (or it expires).
RESERVATIONS: dict[str, dict] = {}

INSUFFICIENT_MINUTES = "You have run out of processing minutes for this month. Upgrade your plan or wait for the monthly reset."
INSUFFICIENT_CLIPS = "You have run out of clips for this month. Upgrade your plan or wait for the monthly reset."


# Quality multiplier on MINUTES only (user order 2026-11-23: "4K costs 2x
# minutes"). Rendering at higher resolution costs the server more — more
# pixels, slower encode, bigger files — so the minutes cost scales with
# the output's long side: 720p/1080p = 1x, 2K (2560) = 1.5x, 4K (3840)
# = 2x. Clips are NEVER multiplied: 1 clip = 1 clip at any quality.
# One source of truth: every place that charges minutes (reserve AND
# settle) derives the multiplier from this helper, so the two ends can
# never disagree. Unknown / unparseable input returns 1.0 — never crash,
# never overcharge.
QUALITY_MULTIPLIER_2K_LONG_SIDE = 2560
QUALITY_MULTIPLIER_4K_LONG_SIDE = 3840


def quality_multiplier(quality: str | int | float | None) -> float:
    """Minutes multiplier for a render quality.

    Accepts a "WxH" quality string ("2160x3840"), an int long side in
    pixels, or None. Long side >= 3840 -> 2.0 (4K); >= 2560 -> 1.5
    (2K); anything else, including unknown input -> 1.0.
    """
    long_side: int | None = None
    if isinstance(quality, bool):
        long_side = None
    elif isinstance(quality, (int, float)):
        long_side = int(quality)
    elif isinstance(quality, str):
        try:
            parts = quality.strip().lower().replace(" ", "").split("x")
            if len(parts) == 2:
                long_side = max(int(parts[0]), int(parts[1]))
        except (ValueError, AttributeError):
            long_side = None
    if long_side is None:
        return 1.0
    if long_side >= QUALITY_MULTIPLIER_4K_LONG_SIDE:
        return 2.0
    if long_side >= QUALITY_MULTIPLIER_2K_LONG_SIDE:
        return 1.5
    return 1.0


def reservation_multiplier(reservation_id: str | None) -> float:
    """The quality multiplier stored on a reservation (1.0 when the
    reservation is unknown — e.g. created before multipliers existed).
    Settle sites read this so the settle uses exactly the multiplier
    the reserve used, by construction."""
    if not reservation_id:
        return 1.0
    with _LOCK:
        held = RESERVATIONS.get(reservation_id)
    if held is None:
        return 1.0
    try:
        return max(1.0, float(held.get("multiplier") or 1.0))
    except (TypeError, ValueError):
        return 1.0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _current_period() -> str:
    """Calendar month key, UTC: 'YYYY-MM'."""
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _empty_store() -> dict:
    return {"users": {}}


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("users"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return _empty_store()


def _save(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, STORE_PATH)


def _audit(event: str, email: str, detail: str) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"ts": int(time.time()), "event": event, "email": email, "detail": detail})
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _user_record(store: dict, email: str) -> dict:
    rec = store["users"].setdefault(email, {
        "period": _current_period(),
        "minutes_used": 0.0,
        "clips_used": 0,
        "granted_minutes": 0.0,
        "granted_clips": 0,
        "topup_pools": [],
        "ledger": [],
    })
    rec.setdefault("topup_pools", [])
    # Task 3 migration (one-time, per user): top-up pools granted
    # before minute_buckets existed move into buckets — the single
    # source of truth going forward — and the legacy pools are
    # cleared, so the same minutes can never be counted twice.
    # Live data had no pools when Task 3 was built; this is
    # belt-and-braces for any pool granted between Phase 6 and the
    # Task 3 deploy. Runs under the caller's _LOCK; the store is
    # saved here so a crash cannot re-migrate the same pool.
    live_pools = [p for p in (rec.get("topup_pools") or [])
                  if float(p.get("remaining") or 0) > 0]
    if live_pools:
        for pool in live_pools:
            try:
                topups_mod.create_bucket(
                    email, "topup", float(pool.get("remaining") or 0),
                    int(pool.get("expires_at") or 0),
                    reason=str(pool.get("reason") or "Top-up (migrated)"),
                    ref=str(pool.get("ref") or "") or None)
            except ValueError:
                continue
        rec["topup_pools"] = []
        _save(store)
    # Monthly reset: a new calendar month zeroes usage (granted
    # top-ups and referral bonus survive — they are not monthly).
    if rec.get("period") != _current_period():
        rec["period"] = _current_period()
        rec["minutes_used"] = 0.0
        rec["clips_used"] = 0
        rec["ledger"].append({
            "ts": int(time.time()), "kind": "period_reset",
            "minutes": 0.0, "clips": 0, "reason": "New monthly period",
        })
    return rec


def _sweep_expired() -> None:
    now = time.time()
    for rid in [r for r, v in RESERVATIONS.items() if v.get("expires_at", 0) <= now]:
        RESERVATIONS.pop(rid, None)


def _held(email: str) -> tuple[float, int]:
    """Minutes/clips currently held by live reservations for a user."""
    _sweep_expired()
    minutes = sum(float(v["minutes"]) for v in RESERVATIONS.values() if v["email"] == email)
    clips = sum(int(v["clips"]) for v in RESERVATIONS.values() if v["email"] == email)
    return minutes, clips


def _referral_bonus_minutes(email: str) -> float:
    """Spendable referral bonus minutes. The referrals balance
    stays as the EARNED record (pinned by test_referrals.py), but
    a reward granted after Task 3 also exists as a referral
    bucket — the spendable one. Subtract the bucketed referral
    minutes so one reward is never spendable twice. Rewards
    granted before Task 3 have no bucket, so their full balance
    still counts (and never expires)."""
    bonus = referrals_mod.get_balance(email)
    balance_minutes = float(bonus.get("minutes") or 0)
    bucketed = topups_mod.referral_minutes_issued(email)
    return round(max(0.0, balance_minutes - bucketed), 2)


def _topup_available(rec: dict, email: str | None = None,
                     now: float | None = None) -> tuple[float, int | None]:
    """(available pool minutes, earliest expiry ts) — only buckets
    (Task 3: minute_buckets is the single source of truth) that
    have not expired and still have minutes left. Legacy
    rec["topup_pools"] are summed too as a safety net for any pool
    the _user_record migration has not converted yet; they are
    converted on the next _user_record call."""
    now = time.time() if now is None else now
    available = 0.0
    earliest: int | None = None
    if email:
        for bucket in topups_mod.list_buckets(email):
            remaining = float(bucket.get("minutes_remaining") or 0)
            expires = bucket.get("expires_at") or ""
            try:
                expires_ts = int(datetime.fromisoformat(
                    str(expires).replace("Z", "+00:00")).timestamp())
            except ValueError:
                continue
            if remaining > 0 and expires_ts > now:
                available = round(available + remaining, 2)
                if earliest is None or expires_ts < earliest:
                    earliest = expires_ts
    for pool in rec.get("topup_pools") or []:
        remaining = float(pool.get("remaining") or 0)
        expires_at = int(pool.get("expires_at") or 0)
        if remaining > 0 and expires_at > now:
            available = round(available + remaining, 2)
            if earliest is None or expires_at < earliest:
                earliest = expires_at
    return available, earliest


def _deduct_from_pools(rec: dict, minutes: float, email: str | None = None,
                       now: float | None = None) -> float:
    """Take `minutes` out of the user's top-up buckets, earliest
    expiry first (via topups.deduct, under its own lock). Any
    remainder comes out of legacy rec pools (safety net — they are
    converted to buckets on the next _user_record call). Returns
    how many minutes were actually taken (never more than the
    pools hold)."""
    left = round(float(minutes), 2)
    taken = 0.0
    if email and left > 0:
        _allocations, bucket_taken = topups_mod.deduct(email, left)
        taken = round(taken + bucket_taken, 2)
        left = round(left - bucket_taken, 2)
    now = time.time() if now is None else now
    for pool in sorted(rec.get("topup_pools") or [],
                       key=lambda p: int(p.get("expires_at") or 0)):
        if left <= 0:
            break
        remaining = float(pool.get("remaining") or 0)
        expires_at = int(pool.get("expires_at") or 0)
        if remaining <= 0 or expires_at <= now:
            continue
        take = min(remaining, left)
        pool["remaining"] = round(remaining - take, 2)
        left = round(left - take, 2)
        taken = round(taken + take, 2)
    return round(taken, 2)


def get_balance(email: str) -> dict:
    """The user's balance, computed server-side only. Never trusts
    anything the client sends. Rounds minutes to 2 decimals."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load()
        rec = _user_record(store, email)
        _save(store)
        plan = subscriptions_mod.effective_plan(email)
        bonus = referrals_mod.get_balance(email)
        bonus_minutes = _referral_bonus_minutes(email)
        bonus_clips = int(bonus.get("credits") or 0)
        topup_minutes, topup_expires_at = _topup_available(rec, email)
        minutes_total = float(plan.processing_minutes_per_month) + float(rec["granted_minutes"]) + bonus_minutes + topup_minutes
        clips_total = int(plan.max_clips_per_month) + int(rec["granted_clips"]) + bonus_clips
        minutes_used = float(rec["minutes_used"])
        clips_used = int(rec["clips_used"])
        held_minutes, held_clips = _held(email)
        return {
            "email": email,
            "plan_slug": plan.slug,
            "plan_name": plan.name,
            "period": rec["period"],
            "minutes_total": round(minutes_total, 2),
            "minutes_used": round(minutes_used, 2),
            "minutes_remaining": round(max(0.0, minutes_total - minutes_used - held_minutes), 2),
            "minutes_held": round(held_minutes, 2),
            "clips_total": clips_total,
            "clips_used": clips_used,
            "clips_remaining": max(0, clips_total - clips_used - held_clips),
            "clips_held": held_clips,
            "bonus_minutes": round(bonus_minutes, 2),
            "bonus_clips": bonus_clips,
            "granted_minutes": round(float(rec["granted_minutes"]), 2),
            "granted_clips": int(rec["granted_clips"]),
            # Top-up pool (consumable, expiring): minutes bought with
            # a top-up that are still unspent and unexpired.
            "topup_minutes": round(topup_minutes, 2),
            "topup_expires_at": topup_expires_at,
        }


def check_available(email: str, minutes_needed: float, clips_needed: int) -> tuple[bool, str]:
    """True when the user can afford this work right now (after
    live holds). Returns (ok, plain message). WEEKLY-ONLY: the
    monthly limit is disabled, so this always passes — the weekly
    limit in usage_limits.py is the only gate."""
    if weekly_only_limits():
        return True, "OK"
    bal = get_balance(email)
    if float(minutes_needed) > 0 and bal["minutes_remaining"] < round(float(minutes_needed), 2) - 1e-9:
        return False, INSUFFICIENT_MINUTES
    if int(clips_needed) > 0 and bal["clips_remaining"] < int(clips_needed):
        return False, INSUFFICIENT_CLIPS
    return True, "OK"


def reserve(email: str, minutes: float, clips: int, reason: str, ref: str | None = None,
            multiplier: float = 1.0) -> dict:
    """Atomically check + hold the estimated cost. Raises ValueError
    (API maps to 422) when the user cannot afford it. The hold is
    what stops double-spend: two concurrent triggers both reserve
    under the same lock, and the second sees the first's hold.
    ``multiplier`` is the quality multiplier on minutes (see
    quality_multiplier()); it is stored on the reservation so the
    settle charges exactly what was held. Clips are never multiplied."""
    email = (email or "").strip().lower()
    minutes = max(0.0, round(float(minutes), 2))
    clips = max(0, int(clips))
    try:
        multiplier = max(1.0, float(multiplier or 1.0))
    except (TypeError, ValueError):
        multiplier = 1.0
    with _LOCK:
        ok, msg = check_available(email, minutes, clips)
        if not ok:
            raise ValueError(msg)
        rid = f"res_{uuid.uuid4().hex[:12]}"
        now = time.time()
        RESERVATIONS[rid] = {
            "id": rid, "email": email, "minutes": minutes, "clips": clips,
            "reason": reason, "ref": ref, "multiplier": multiplier,
            "created_at": now, "expires_at": now + RESERVATION_TTL_SEC,
        }
        return dict(RESERVATIONS[rid])


def release(reservation_id: str) -> bool:
    """Free a hold without deducting (failed work). Returns False
    when the reservation is unknown/expired (already swept)."""
    with _LOCK:
        return RESERVATIONS.pop(reservation_id, None) is not None


def _spend_split(rec: dict, plan, email: str, minutes: float) -> tuple[float, float]:
    """Split a spend of `minutes` between the monthly allowance and
    the top-up pools. The monthly allowance (plan minutes + admin
    grants + referral bonus) is spent FIRST; the pools only cover
    the excess. Returns (monthly_take, pool_take). The caller still
    adds the full spend to minutes_used — the split only decides
    how much comes out of the pools."""
    monthly_allowance = (float(plan.processing_minutes_per_month)
                         + float(rec.get("granted_minutes") or 0)
                         + _referral_bonus_minutes(email))
    monthly_used = min(float(rec.get("minutes_used") or 0), monthly_allowance)
    monthly_take = max(0.0, min(float(minutes), monthly_allowance - monthly_used))
    return round(monthly_take, 2), round(float(minutes) - monthly_take, 2)


def grant_topup(email: str, minutes: float, reason: str, ref: str | None = None,
                expires_at: int | None = None, pack_id: str | None = None) -> dict:
    """Add top-up minutes: `minutes` of consumable processing time
    that expires at `expires_at` (epoch seconds; required — a top-up
    without an expiry is refused). Task 3: the minutes land as a
    minute_bucket (the single source of truth), not a credits-record
    pool. The bucket is NOT a monthly allowance: spending draws the
    monthly allowance first and the bucket only for the excess (see
    _spend_split), and expired bucket minutes drop out of the
    balance. A duplicate `ref` (same order delivered twice) grants
    nothing the second time. Audit-logged. Returns the balance."""
    email = (email or "").strip().lower()
    minutes = round(float(minutes), 2)
    if minutes <= 0:
        raise ValueError("A top-up must grant more than 0 minutes.")
    if expires_at is None or int(expires_at) <= int(time.time()):
        raise ValueError("A top-up needs a future expiry.")
    topups_mod.create_bucket(email, "topup", minutes, int(expires_at),
                             reason=reason, ref=ref, pack_id=pack_id)
    with _LOCK:
        store = _load()
        rec = _user_record(store, email)
        rec["ledger"].append({
            "ts": int(time.time()), "kind": "topup_grant",
            "minutes": minutes, "clips": 0, "reason": reason, "ref": ref,
            "expires_at": int(expires_at),
        })
        _save(store)
    _audit("topup_grant", email, f"+{minutes} min, expires {int(expires_at)} ({reason})")
    return get_balance(email)


def record_period_grant(email: str, plan_slug: str, minutes: float, clips: int,
                        period: str | None = None) -> dict:
    """Ledger-only renewal entry: a plan period was granted
    (subscription renewal / plan change). NO balance change — the
    monthly allowance refreshes via the calendar-month period reset
    in _user_record, so adding plan minutes to granted_minutes here
    would double-count them. Returns the balance. WEEKLY-ONLY: the
    monthly system is disabled, so this is a no-op (the entry is
    not written); the weekly meter needs no grant."""
    if weekly_only_limits():
        return get_balance(email)
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load()
        rec = _user_record(store, email)
        rec["ledger"].append({
            "ts": int(time.time()), "kind": "period_grant",
            "minutes": round(float(minutes), 2), "clips": int(clips),
            "reason": f"Plan period granted ({plan_slug})",
            "ref": period or rec.get("period"),
        })
        _save(store)
    return get_balance(email)


def commit(reservation_id: str, actual_minutes: float, actual_clips: int) -> dict:
    """Deduct the ACTUAL cost of finished work and release the hold.
    Actuals above the reservation are clamped to the reservation
    (a worker can never deduct more than was held); actuals below
    it release the remainder. When the reservation is gone (server
    restarted mid-render), the actuals are deducted directly and
    the ledger says so — the user did get the clips. Returns the
    new balance."""
    actual_minutes = max(0.0, round(float(actual_minutes), 2))
    actual_clips = max(0, int(actual_clips))
    with _LOCK:
        held = RESERVATIONS.pop(reservation_id, None)
        if held is not None:
            actual_minutes = min(actual_minutes, float(held["minutes"]))
            actual_clips = min(actual_clips, int(held["clips"]))
            email = held["email"]
            reason = held.get("reason") or "render"
            ref = held.get("ref")
        else:
            # Reservation lost (restart mid-render). The caller must
            # pass the email via the reservation id — it cannot, so
            # this path is only reached by the explicit fallback in
            # deduct_direct(). Raise instead of guessing an owner.
            raise ValueError("Unknown or expired reservation — the work was not deducted.")
        store = _load()
        rec = _user_record(store, email)
        plan = subscriptions_mod.effective_plan(email)
        monthly_take, pool_take = _spend_split(rec, plan, email, actual_minutes)
        if pool_take > 0:
            _deduct_from_pools(rec, pool_take, email)
        rec["minutes_used"] = round(float(rec["minutes_used"]) + actual_minutes, 2)
        rec["clips_used"] = int(rec["clips_used"]) + actual_clips
        rec["ledger"].append({
            "ts": int(time.time()), "kind": "deduct",
            "minutes": actual_minutes, "clips": actual_clips,
            "monthly_minutes": monthly_take, "topup_minutes": pool_take,
            "reason": reason, "ref": ref,
            "multiplier": float(held.get("multiplier") or 1.0),
        })
        _save(store)
    return get_balance(email)


def deduct_direct(email: str, minutes: float, clips: int, reason: str, ref: str | None = None) -> dict:
    """Deduct without a reservation (fallback when a worker's hold
    was lost to a restart — the user got the clips, so the cost is
    real). Clamped so the balance never goes below zero."""
    email = (email or "").strip().lower()
    minutes = max(0.0, round(float(minutes), 2))
    clips = max(0, int(clips))
    with _LOCK:
        store = _load()
        rec = _user_record(store, email)
        bal = get_balance(email)
        minutes = min(minutes, bal["minutes_remaining"] + bal["minutes_held"])
        clips = min(clips, bal["clips_remaining"] + bal["clips_held"])
        plan = subscriptions_mod.effective_plan(email)
        monthly_take, pool_take = _spend_split(rec, plan, email, minutes)
        if pool_take > 0:
            _deduct_from_pools(rec, pool_take, email)
        rec["minutes_used"] = round(float(rec["minutes_used"]) + minutes, 2)
        rec["clips_used"] = int(rec["clips_used"]) + clips
        rec["ledger"].append({
            "ts": int(time.time()), "kind": "deduct",
            "minutes": minutes, "clips": clips,
            "monthly_minutes": monthly_take, "topup_minutes": pool_take,
            "reason": reason + " (direct — reservation lost)", "ref": ref,
        })
        _save(store)
    return get_balance(email)


def grant(email: str, minutes: float, clips: int, reason: str, admin_email: str) -> dict:
    """Admin top-up: adds granted minutes/clips that never reset.
    Amounts must be positive. Audit-logged. Returns the balance."""
    email = (email or "").strip().lower()
    minutes = round(float(minutes), 2)
    clips = int(clips)
    if minutes <= 0 and clips <= 0:
        raise ValueError("Grant at least some minutes or clips.")
    if minutes < 0 or clips < 0:
        raise ValueError("Grant amounts must be positive — use adjust to remove a top-up.")
    with _LOCK:
        store = _load()
        rec = _user_record(store, email)
        rec["granted_minutes"] = round(float(rec["granted_minutes"]) + minutes, 2)
        rec["granted_clips"] = int(rec["granted_clips"]) + clips
        rec["ledger"].append({
            "ts": int(time.time()), "kind": "grant",
            "minutes": minutes, "clips": clips,
            "reason": reason, "ref": f"admin:{admin_email}",
        })
        _save(store)
    _audit("grant", email, f"+{minutes} min, +{clips} clips ({reason}) by {admin_email}")
    return get_balance(email)


def adjust_grant(email: str, minutes_delta: float, clips_delta: int, reason: str, admin_email: str) -> dict:
    """Admin adjust: change the granted top-up bucket. Only granted
    amounts can be removed — plan quota is never touched, and the
    result is clamped so the balance never goes negative. Audit-logged."""
    email = (email or "").strip().lower()
    minutes_delta = round(float(minutes_delta), 2)
    clips_delta = int(clips_delta)
    with _LOCK:
        store = _load()
        rec = _user_record(store, email)
        new_granted_minutes = max(0.0, round(float(rec["granted_minutes"]) + minutes_delta, 2))
        new_granted_clips = max(0, int(rec["granted_clips"]) + clips_delta)
        # Never let an adjust push the available balance below zero.
        plan = subscriptions_mod.effective_plan(email)
        bonus = referrals_mod.get_balance(email)
        minutes_floor = max(0.0, float(rec["minutes_used"]) - float(plan.processing_minutes_per_month) - float(bonus.get("minutes") or 0))
        clips_floor = max(0, int(rec["clips_used"]) - int(plan.max_clips_per_month) - int(bonus.get("credits") or 0))
        new_granted_minutes = max(new_granted_minutes, minutes_floor)
        new_granted_clips = max(new_granted_clips, clips_floor)
        rec["granted_minutes"] = new_granted_minutes
        rec["granted_clips"] = new_granted_clips
        rec["ledger"].append({
            "ts": int(time.time()), "kind": "adjust",
            "minutes": minutes_delta, "clips": clips_delta,
            "reason": reason, "ref": f"admin:{admin_email}",
        })
        _save(store)
    _audit("adjust", email, f"{minutes_delta:+} min, {clips_delta:+} clips ({reason}) by {admin_email}")
    return get_balance(email)


def get_ledger(email: str, limit: int = 50) -> list[dict]:
    """Newest ledger entries for a user (most recent first)."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load()
        rec = _user_record(store, email)
        entries = list(rec.get("ledger") or [])
        return list(reversed(entries))[: max(1, min(limit, 200))]


def list_balances(limit: int = 100) -> list[dict]:
    """Admin view: balances for every user with a ledger record."""
    with _LOCK:
        store = _load()
        emails = sorted(store["users"].keys())
    out = []
    for email in emails[: max(1, min(limit, 500))]:
        out.append(get_balance(email))
    return out


def audit_tail(limit: int = 50) -> list[dict]:
    """Newest credit audit lines (admin only), newest first."""
    try:
        with open(AUDIT_PATH, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines[-max(1, min(limit, 200)):]):
        try:
            out.append(json.loads(line))
        except (json.JSONDecodeError, ValueError):
            continue
    return out
