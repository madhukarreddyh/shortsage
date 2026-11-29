"""Top-up (extra processing minutes) system — Task 3 (2026-11-23).

minute_buckets is the SINGLE source of truth for extra minutes
going forward: every top-up purchase, referral reward, promo and
admin grant lands as one bucket row, and every spend path draws
from buckets earliest-expiry-first:

- the analyze path (usage_limits.check_and_reserve) draws the
  plan allowance first, then buckets;
- the render path (credits._deduct_from_pools) draws the monthly
  allowance first, then buckets.

Two legacy stores existed before this module and are migrated
into buckets on first access (never written again afterwards):
credits.py topup_pools (see credits._user_record) and
usage_limits.py user_topup_balance.json (see
usage_limits._migrate_legacy_topup). Live data had no rows in
either store when Task 3 was built, so the migration is
belt-and-braces.

Expiry (owner-confirmed): a bucket expires exactly
validity_days after PURCHASE/grant — ``expires_at = grant time +
validity_days``. The clock never restarts on first use; there is
no per-day cap on top-up minutes and no rolling window. Unused
minutes expire and are gone. Top-up minutes bypass the daily and
weekly plan limits ONLY — never video length, storage, safety
caps or rate limits.

Money: Razorpay TEST mode only. No LIVE keys or LIVE mode are
ever used here; the keys come from the environment and the live
TEST-mode flow still needs the owner's TEST keys. The purchase
flow itself lives in razorpay_billing.py (create_topup /
_verify / webhook grant) — this module owns the stores, the
eligibility rule, the bucket accounting and the admin tools.
"""
import hashlib
import hmac
import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import admin_audit as admin_audit_mod
from . import notifications as notifications_mod
from . import subscriptions as subscriptions_mod
from . import topup_packs as topup_packs_mod

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_TOPUPS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
BUCKETS_PATH = DATA_DIR / "minute_buckets.json"
ORDERS_PATH = DATA_DIR / "topup_orders.json"
SETTINGS_PATH = DATA_DIR / "topup_settings.json"

_LOCK = threading.RLock()

TOPUP_NOT_ALLOWED_MSG = "Top-ups are available on paid plans. Upgrade to add extra minutes."
COMING_SOON_MSG = "Top-ups are coming soon in your region."
REFERRAL_VALIDITY_DAYS = 90
DEFAULT_REFUND_WINDOW_DAYS = 7
SOURCES = ("topup", "referral", "promo", "admin_grant", "compensation")
BONUS_SOURCES = ("referral", "promo", "admin_grant", "compensation")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (ValueError, OverflowError, OSError):
            return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _coerce_expires_at(value) -> str:
    """Accept a datetime, an ISO string or epoch seconds; return ISO."""
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    parsed = _parse_iso(value)
    if parsed is not None:
        return parsed.isoformat()
    raise ValueError("expires_at must be a datetime, ISO string or epoch seconds.")


def _load_json(path: Path, default: dict) -> dict:
    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return json.loads(json.dumps(default))


def _save_json(path: Path, payload: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, path)


def _audit(event: str, email: str | None, detail: str) -> None:
    admin_audit_mod.log_admin_event(event, detail, email or "system")


# --- settings ---------------------------------------------------------------

def _default_settings() -> dict:
    return {"allow_topup": {}, "refund_window_days": DEFAULT_REFUND_WINDOW_DAYS,
            "usd_enabled": False}


def get_settings() -> dict:
    """Admin top-up settings (never contains a secret)."""
    with _LOCK:
        store = _load_json(SETTINGS_PATH, _default_settings())
    out = _default_settings()
    out.update({k: v for k, v in store.items() if k in out})
    out["allow_topup_count"] = len(store.get("allow_topup") or {})
    return out


def update_settings(patch: dict, admin_email: str) -> dict:
    """Admin-editable top-up settings: refund_window_days (days a
    pack stays refundable), usd_enabled (USD top-ups live)."""
    with _LOCK:
        store = _load_json(SETTINGS_PATH, _default_settings())
        if "refund_window_days" in patch and patch["refund_window_days"] is not None:
            days = int(patch["refund_window_days"])
            if days < 0:
                raise ValueError("refund_window_days must be 0 or more.")
            store["refund_window_days"] = days
        if "usd_enabled" in patch and patch["usd_enabled"] is not None:
            store["usd_enabled"] = bool(patch["usd_enabled"])
        _save_json(SETTINGS_PATH, store)
    _audit("topup_settings_updated",
           admin_email, f"top-up settings updated: {patch}")
    return get_settings()


def set_allow_topup(email: str, allow: bool, admin_email: str, reason: str = "") -> dict:
    """Admin flag: this user may buy top-ups even without a paid
    plan (the Business path). Audit-logged."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load_json(SETTINGS_PATH, _default_settings())
        flags = store.setdefault("allow_topup", {})
        if allow:
            flags[email] = {"allow": True, "set_by": admin_email,
                            "reason": reason or "", "updated_at": _now_iso()}
        else:
            flags.pop(email, None)
        _save_json(SETTINGS_PATH, store)
    _audit("topup_allow_set", admin_email,
           f"allow_topup={allow} for {email} ({reason or 'no reason'})")
    return {"user_id": email, "allow_topup": bool(allow)}


def allow_topup_flag(email: str) -> bool:
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load_json(SETTINGS_PATH, _default_settings())
    return bool((store.get("allow_topup") or {}).get(email, {}).get("allow"))


# --- eligibility + currency ---------------------------------------------------

def check_eligible(email: str) -> tuple[bool, str | None, str | None]:
    """(eligible, code, message). A user may buy a top-up only with
    an ACTIVE paid subscription (status active, period not ended,
    plan pricing_mode fixed, price above 0) or the admin
    allow_topup flag (Business). Free / expired / halted /
    suspended users are rejected with TOPUP_NOT_ALLOWED."""
    email = (email or "").strip().lower()
    if allow_topup_flag(email):
        return True, None, None
    sub = subscriptions_mod.get_subscription(email)
    plan = subscriptions_mod.effective_plan(email)
    if (sub.get("status") or "") != "active":
        return False, "TOPUP_NOT_ALLOWED", TOPUP_NOT_ALLOWED_MSG
    period_end = _parse_iso(sub.get("period_end"))
    if period_end is not None and period_end <= datetime.now(timezone.utc):
        return False, "TOPUP_NOT_ALLOWED", TOPUP_NOT_ALLOWED_MSG
    if getattr(plan, "pricing_mode", "fixed") != "fixed":
        return False, "TOPUP_NOT_ALLOWED", TOPUP_NOT_ALLOWED_MSG
    price = max(int(getattr(plan, "price_monthly_inr_paise", 0) or 0),
                int(getattr(plan, "price_monthly_usd_cents", 0) or 0))
    if price <= 0 or (getattr(plan, "slug", "") or "") == "starter":
        return False, "TOPUP_NOT_ALLOWED", TOPUP_NOT_ALLOWED_MSG
    return True, None, None


def user_currency(email: str) -> str:
    """The user's currency from their locked country (INR default)."""
    from . import country as country_mod

    try:
        currency = str(country_mod.resolve_currency(email=email).get("currency") or "INR").upper()
    except Exception:
        currency = "INR"
    return currency if currency in ("INR", "USD") else "INR"


def usd_live() -> bool:
    """USD top-ups are live only when Razorpay keys are configured
    AND the admin has confirmed USD works (usd_enabled). Until
    then foreign users see 'Coming soon' — never a buy button
    that cannot work."""
    configured = bool(os.environ.get("RAZORPAY_KEY_ID")
                      and os.environ.get("RAZORPAY_KEY_SECRET"))
    return bool(configured and get_settings().get("usd_enabled"))


def verify_order_signature(order_id: str, payment_id: str, signature: str) -> bool:
    """HMAC-SHA256 of "order_id|payment_id" with the key secret,
    constant-time. This is Razorpay's real Checkout signature
    order (order first) — the older /api/billing/topup/verify
    endpoint signs payment|order instead and is left untouched."""
    secret = os.environ.get("RAZORPAY_KEY_SECRET") or ""
    if not secret:
        return False
    payload = f"{order_id}|{payment_id}".encode()
    expected = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, (signature or "").strip())


# --- minute buckets -----------------------------------------------------------

def _public_bucket(bucket: dict) -> dict:
    return {
        "id": bucket.get("id"),
        "source": bucket.get("source"),
        "minutes_total": float(bucket.get("minutes_total") or 0),
        "minutes_remaining": float(bucket.get("minutes_remaining") or 0),
        "expires_at": bucket.get("expires_at"),
        "pack_id": bucket.get("pack_id"),
        "status": bucket.get("status") or "active",
    }


def list_buckets(email: str, include_expired: bool = False) -> list[dict]:
    """The user's buckets, earliest expiry first. Expired buckets
    are excluded by default (they are ignored at check time)."""
    email = (email or "").strip().lower()
    now = datetime.now(timezone.utc)
    with _LOCK:
        buckets = list(_load_json(BUCKETS_PATH, {"buckets": []}).get("buckets") or [])
    out = []
    for bucket in buckets:
        if (bucket.get("user_id") or "").lower() != email:
            continue
        expires = _parse_iso(bucket.get("expires_at"))
        expired = expires is not None and expires <= now
        if expired and not include_expired:
            continue
        if (bucket.get("status") or "active") != "active" and not include_expired:
            continue
        out.append(_public_bucket(bucket))
    out.sort(key=lambda b: b.get("expires_at") or "")
    return out


def total_extra_minutes(email: str) -> float:
    """Total remaining across all live buckets (the 'Extra minutes'
    meter). Expired buckets never count."""
    return round(sum(float(b.get("minutes_remaining") or 0)
                     for b in list_buckets(email)), 2)


def referral_minutes_issued(email: str) -> float:
    """Referral minutes ever issued as buckets for this user (used
    by credits.py to offset the referrals balance, so a reward is
    never spendable twice: the referrals balance stays as the
    earned record, the bucket is the spendable one)."""
    email = (email or "").strip().lower()
    with _LOCK:
        buckets = list(_load_json(BUCKETS_PATH, {"buckets": []}).get("buckets") or [])
    return round(sum(float(b.get("minutes_total") or 0)
                     for b in buckets
                     if (b.get("user_id") or "").lower() == email
                     and b.get("source") == "referral"), 2)


def create_bucket(email: str, source: str, minutes: float, expires_at,
                  pack_id: str | None = None, payment_id: str | None = None,
                  reason: str = "", created_by: str | None = None,
                  ref: str | None = None) -> dict:
    """Create one bucket. `expires_at` is purchase/grant time +
    validity — it is NEVER extended by first use. Dedupe: when
    `ref` is given (order id / referral id) and a bucket with that
    ref already exists, it is returned unchanged — a grant can
    never land twice for the same order or referral."""
    email = (email or "").strip().lower()
    if source not in SOURCES:
        raise ValueError(f"Unknown bucket source: {source}.")
    # Workspace buckets (owner key "ws:{workspace_id}") hold only
    # bought ("topup") or admin-granted ("admin_grant") minutes.
    # Referral / promo buckets are personal rewards and are NEVER
    # spendable inside a workspace — refusing them here keeps the
    # referral audit reconciling and stops one member donating
    # personal value to the team.
    if email.startswith("ws:") and source in ("referral", "promo"):
        raise ValueError(
            "Referral and promo minutes are personal — they cannot be added to a workspace.")
    minutes = round(float(minutes), 2)
    if minutes <= 0:
        raise ValueError("A bucket must grant more than 0 minutes.")
    expires_iso = _coerce_expires_at(expires_at)
    if (_parse_iso(expires_iso) or datetime.now(timezone.utc)) <= datetime.now(timezone.utc):
        raise ValueError("A bucket needs a future expiry.")
    with _LOCK:
        store = _load_json(BUCKETS_PATH, {"buckets": []})
        buckets = store.setdefault("buckets", [])
        if ref:
            existing = next((b for b in buckets if b.get("ref") == ref), None)
            if existing is not None:
                return json.loads(json.dumps(existing))
        bucket = {
            "id": f"bkt_{uuid.uuid4().hex[:12]}",
            "user_id": email, "source": source,
            "minutes_total": minutes, "minutes_remaining": minutes,
            "expires_at": expires_iso, "pack_id": pack_id,
            "payment_id": payment_id, "reason": reason or "",
            "created_by": created_by, "ref": ref,
            "status": "active", "created_at": _now_iso(),
            "notified_7d": False, "notified_1d": False,
        }
        buckets.append(bucket)
        _save_json(BUCKETS_PATH, store)
    return json.loads(json.dumps(bucket))


def deduct(email: str, minutes: float) -> tuple[list[dict], float]:
    """Take `minutes` from the user's live buckets, earliest expiry
    first (bonus buckets expire sooner, so they are spent before
    paid top-ups when their expiry is earlier). Returns
    ([{bucket_id, minutes}], taken). Under one lock, so two
    parallel jobs cannot overspend the same bucket."""
    email = (email or "").strip().lower()
    minutes = round(float(minutes), 2)
    if minutes <= 0:
        return [], 0.0
    now = datetime.now(timezone.utc)
    with _LOCK:
        store = _load_json(BUCKETS_PATH, {"buckets": []})
        buckets = store.setdefault("buckets", [])
        live = [b for b in buckets
                if (b.get("user_id") or "").lower() == email
                and (b.get("status") or "active") == "active"
                and float(b.get("minutes_remaining") or 0) > 0
                and (_parse_iso(b.get("expires_at")) or now) > now]
        live.sort(key=lambda b: b.get("expires_at") or "")
        left = minutes
        allocations: list[dict] = []
        for bucket in live:
            if left <= 0:
                break
            remaining = float(bucket.get("minutes_remaining") or 0)
            take = min(remaining, left)
            bucket["minutes_remaining"] = round(remaining - take, 2)
            left = round(left - take, 2)
            allocations.append({"bucket_id": bucket["id"], "minutes": round(take, 2)})
        _save_json(BUCKETS_PATH, store)
    return allocations, round(minutes - left, 2)


def refund_to_buckets(allocations: list[dict]) -> float:
    """Give minutes back to the buckets they came from (a failed /
    cancelled job, or the unspent part of a charge). Only live
    buckets take minutes back — an expired / revoked / refunded
    bucket's minutes are gone. Returns how much was restored."""
    if not allocations:
        return 0.0
    now = datetime.now(timezone.utc)
    restored = 0.0
    with _LOCK:
        store = _load_json(BUCKETS_PATH, {"buckets": []})
        buckets = store.setdefault("buckets", [])
        by_id = {b.get("id"): b for b in buckets}
        for alloc in allocations:
            bucket = by_id.get(alloc.get("bucket_id"))
            if bucket is None:
                continue
            if (bucket.get("status") or "active") != "active":
                continue
            if (_parse_iso(bucket.get("expires_at")) or now) <= now:
                continue
            amount = round(float(alloc.get("minutes") or 0), 2)
            if amount <= 0:
                continue
            bucket["minutes_remaining"] = round(
                min(float(bucket.get("minutes_total") or 0),
                    float(bucket.get("minutes_remaining") or 0) + amount), 2)
            restored = round(restored + amount, 2)
        _save_json(BUCKETS_PATH, store)
    return restored


def revoke_bucket(bucket_id: str, reason: str, admin_email: str) -> dict:
    """Admin revoke: the bucket's remaining minutes go to 0
    immediately. Audit-logged. Bonus minutes are never refundable
    — revoke is the admin's tool for abuse, not a refund."""
    with _LOCK:
        store = _load_json(BUCKETS_PATH, {"buckets": []})
        bucket = next((b for b in store.get("buckets") or []
                       if b.get("id") == bucket_id), None)
        if bucket is None:
            raise ValueError(f"Unknown bucket: {bucket_id}.")
        bucket["minutes_remaining"] = 0.0
        bucket["status"] = "revoked"
        bucket["reason"] = ((bucket.get("reason") or "") + f" [revoked: {reason}]").strip()
        _save_json(BUCKETS_PATH, store)
    _audit("topup_minutes_revoked", admin_email,
           f"revoked bucket {bucket_id} for {bucket.get('user_id')} ({reason})")
    return json.loads(json.dumps(bucket))


def set_bucket_payment(ref: str, payment_id: str) -> bool:
    """Record the Razorpay payment id on the bucket granted for an
    order (ref = the order id)."""
    with _LOCK:
        store = _load_json(BUCKETS_PATH, {"buckets": []})
        changed = False
        for bucket in store.get("buckets") or []:
            if bucket.get("ref") == ref and not bucket.get("payment_id"):
                bucket["payment_id"] = payment_id
                changed = True
        if changed:
            _save_json(BUCKETS_PATH, store)
    return changed


# --- packs (public + admin) ---------------------------------------------------

def public_packs(email: str) -> dict:
    """GET /api/topups/packs: the packs in the user's currency,
    with the eligibility flag the frontend builds the buy button
    from. USD users see 'coming_soon' with no packs until USD is
    live — never a buy button that cannot work."""
    currency = user_currency(email)
    if currency == "USD" and not usd_live():
        return {"eligible": False, "reason": "coming_soon", "currency": "USD",
                "packs": []}
    eligible, code, message = check_eligible(email)
    topup_packs_mod.seed_topup_packs()
    packs = []
    for pack in sorted(topup_packs_mod.load_packs(), key=lambda p: p.sort_order):
        if not pack.is_active:
            continue
        packs.append({
            "id": pack.id, "name": pack.name, "minutes": int(pack.minutes),
            "price_minor": int(pack.price_minor(currency)),
            "validity_days": int(pack.valid_days),
            "is_active": bool(pack.is_active),
            "sort_order": int(pack.sort_order),
        })
    return {"eligible": eligible, "reason": code, "currency": currency, "packs": packs}


def list_packs_admin() -> list[dict]:
    """All packs (including inactive) for the admin panel."""
    topup_packs_mod.seed_topup_packs()
    return [{
        "id": p.id, "name": p.name, "minutes": int(p.minutes),
        "price_inr_paise": int(p.price_inr_paise),
        "price_usd_cents": int(p.price_usd_cents),
        "validity_days": int(p.valid_days), "is_active": bool(p.is_active),
        "sort_order": int(p.sort_order),
    } for p in sorted(topup_packs_mod.load_packs(), key=lambda p: p.sort_order)]


def create_pack(data: dict, admin_email: str) -> dict:
    """Admin creates a pack. Prices are minor units and must be
    above zero; minutes above zero; validity at least 1 day."""
    pack_id = str(data.get("id") or f"topup-{uuid.uuid4().hex[:8]}").strip()
    if topup_packs_mod.get_pack(pack_id) is not None:
        raise ValueError(f"A pack with id {pack_id} already exists.")
    pack = topup_packs_mod.TopupPack(
        id=pack_id, name=str(data.get("name") or pack_id),
        price_inr_paise=int(data.get("price_inr_paise") or 0),
        price_usd_cents=int(data.get("price_usd_cents") or 0),
        minutes=int(data.get("minutes") or 0),
        valid_days=int(data.get("validity_days") or data.get("valid_days") or 180),
        is_active=bool(data.get("is_active", True)),
        sort_order=int(data.get("sort_order") or 0),
    )
    if pack.minutes <= 0:
        raise ValueError("A pack must grant more than 0 minutes.")
    if pack.price_inr_paise <= 0 or pack.price_usd_cents <= 0:
        raise ValueError("A pack needs a price above zero in both currencies.")
    packs = topup_packs_mod.load_packs()
    packs.append(pack)
    topup_packs_mod.save_packs(packs)
    _audit("topup_pack_created", admin_email,
           f"created pack {pack.id} ({pack.minutes} min, {pack.price_inr_paise} paise)")
    return {"id": pack.id, "name": pack.name, "minutes": int(pack.minutes),
            "price_inr_paise": int(pack.price_inr_paise),
            "price_usd_cents": int(pack.price_usd_cents),
            "validity_days": int(pack.valid_days), "is_active": bool(pack.is_active),
            "sort_order": int(pack.sort_order)}


def update_pack(pack_id: str, patch: dict, admin_email: str) -> dict:
    """Admin edits a pack (name, minutes, prices, validity,
    active, sort order). Audit-logged."""
    packs = topup_packs_mod.load_packs()
    pack = next((p for p in packs if p.id == pack_id), None)
    if pack is None:
        raise ValueError(f"Unknown pack: {pack_id}.")
    values = pack.model_dump()
    for key in ("name", "minutes", "price_inr_paise", "price_usd_cents",
                "is_active", "sort_order"):
        if patch.get(key) is not None:
            values[key] = patch[key]
    if patch.get("validity_days") is not None:
        values["valid_days"] = patch["validity_days"]
    if patch.get("valid_days") is not None:
        values["valid_days"] = patch["valid_days"]
    updated = topup_packs_mod.TopupPack(**values)
    if updated.minutes <= 0:
        raise ValueError("A pack must grant more than 0 minutes.")
    for i, p in enumerate(packs):
        if p.id == pack_id:
            packs[i] = updated
    topup_packs_mod.save_packs(packs)
    _audit("topup_pack_updated", admin_email, f"updated pack {pack_id}: {patch}")
    return {"id": updated.id, "name": updated.name, "minutes": int(updated.minutes),
            "price_inr_paise": int(updated.price_inr_paise),
            "price_usd_cents": int(updated.price_usd_cents),
            "validity_days": int(updated.valid_days),
            "is_active": bool(updated.is_active),
            "sort_order": int(updated.sort_order)}


# --- top-up orders --------------------------------------------------------------

def create_order(order_id: str, email: str, pack_id: str,
                 razorpay_order_id: str, amount_minor: int, currency: str,
                 workspace_id: str | None = None) -> dict:
    """One topup_orders row. `order_id` is our receipt (the id the
    Razorpay Order was created with); razorpay_order_id is unique.
    workspace_id (Phase 7) marks a workspace top-up purchase: the
    minutes are granted to the ws: bucket, never to the buyer."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load_json(ORDERS_PATH, {"orders": []})
        orders = store.setdefault("orders", [])
        if any(o.get("razorpay_order_id") == razorpay_order_id for o in orders):
            raise ValueError(f"Duplicate Razorpay order id: {razorpay_order_id}.")
        row = {
            "id": order_id, "user_id": email, "pack_id": pack_id,
            "razorpay_order_id": razorpay_order_id,
            "status": "created", "amount_minor": int(amount_minor),
            "currency": (currency or "INR").upper(), "created_at": _now_iso(),
            "workspace_id": workspace_id,
        }
        orders.append(row)
        _save_json(ORDERS_PATH, store)
    return json.loads(json.dumps(row))


def get_order(order_id: str) -> dict | None:
    with _LOCK:
        orders = _load_json(ORDERS_PATH, {"orders": []}).get("orders") or []
    row = next((o for o in orders if o.get("id") == order_id), None)
    return json.loads(json.dumps(row)) if row else None


def get_order_by_razorpay_id(razorpay_order_id: str) -> dict | None:
    with _LOCK:
        orders = _load_json(ORDERS_PATH, {"orders": []}).get("orders") or []
    row = next((o for o in orders if o.get("razorpay_order_id") == razorpay_order_id), None)
    return json.loads(json.dumps(row)) if row else None


def _set_order_status(razorpay_order_id: str, status: str,
                      payment_id: str | None = None) -> dict | None:
    with _LOCK:
        store = _load_json(ORDERS_PATH, {"orders": []})
        row = next((o for o in store.get("orders") or []
                    if o.get("razorpay_order_id") == razorpay_order_id), None)
        if row is None:
            return None
        row["status"] = status
        if payment_id:
            row["payment_id"] = payment_id
        row["updated_at"] = _now_iso()
        _save_json(ORDERS_PATH, store)
    return json.loads(json.dumps(row))


def mark_order_paid(razorpay_order_id: str, payment_id: str | None = None) -> dict | None:
    return _set_order_status(razorpay_order_id, "paid", payment_id)


def mark_order_failed(razorpay_order_id: str) -> dict | None:
    return _set_order_status(razorpay_order_id, "failed")


def mark_order_refund_pending(razorpay_order_id: str) -> dict | None:
    return _set_order_status(razorpay_order_id, "refund_pending")


def mark_order_refunded(razorpay_order_id: str) -> dict | None:
    return _set_order_status(razorpay_order_id, "refunded")


# --- refunds --------------------------------------------------------------------

def prepare_refund(order_id: str | None = None, bucket_id: str | None = None) -> tuple[dict, dict, str | None]:
    """Validate an admin refund. Refundable only when NONE of the
    pack's minutes were used and the request is within the refund
    window (admin-configurable, default 7 days). Returns
    (order, bucket, payment_id). Raises ValueError otherwise."""
    if not order_id and not bucket_id:
        raise ValueError("Pass order_id or bucket_id.")
    order = get_order(order_id) if order_id else None
    bucket = None
    with _LOCK:
        buckets = _load_json(BUCKETS_PATH, {"buckets": []}).get("buckets") or []
    if bucket_id:
        bucket = next((b for b in buckets if b.get("id") == bucket_id), None)
        if bucket is None:
            raise ValueError(f"Unknown bucket: {bucket_id}.")
        if order is None and bucket.get("ref"):
            order = get_order(str(bucket.get("ref")))
    elif order is not None:
        bucket = next((b for b in buckets if b.get("ref") == order.get("id")), None)
    if order is None:
        raise ValueError("No top-up order found for this refund.")
    if (order.get("status") or "") != "paid":
        raise ValueError(f"Only a paid order can be refunded (status: {order.get('status')}).")
    if bucket is None:
        raise ValueError("No minutes were granted for this order — nothing to refund.")
    if float(bucket.get("minutes_remaining") or 0) < float(bucket.get("minutes_total") or 0) - 1e-9:
        raise ValueError("This pack's minutes have already been used — it is not refundable.")
    window_days = int(get_settings().get("refund_window_days") or DEFAULT_REFUND_WINDOW_DAYS)
    created = _parse_iso(order.get("created_at"))
    if created is not None and datetime.now(timezone.utc) - created > timedelta(days=window_days):
        raise ValueError(f"Refunds are only available within {window_days} days of purchase.")
    return order, bucket, order.get("payment_id")


def apply_refund(order: dict, bucket: dict, reason: str, admin_email: str) -> dict:
    """After the Razorpay refund succeeds: zero the bucket and mark
    the order refunded. Audit-logged."""
    with _LOCK:
        store = _load_json(BUCKETS_PATH, {"buckets": []})
        target = next((b for b in store.get("buckets") or []
                       if b.get("id") == bucket.get("id")), None)
        if target is not None:
            target["minutes_remaining"] = 0.0
            target["status"] = "refunded"
            _save_json(BUCKETS_PATH, store)
    mark_order_refunded(str(order.get("razorpay_order_id") or ""))
    _audit("topup_refunded", admin_email,
           f"refunded top-up order {order.get('id')} ({order.get('pack_id')}, "
           f"{bucket.get('minutes_total')} min) for {order.get('user_id')} ({reason})")
    notifications_mod.notify_user(
        str(order.get("user_id") or ""), "refund", "Your top-up was refunded",
        f"Your top-up purchase ({bucket.get('minutes_total')} minutes) was refunded. "
        "The minutes have been removed from your account.",
        link="/dashboard/upgrade")
    return {"order_id": order.get("id"), "status": "refunded"}


# --- expiry job -------------------------------------------------------------------

def expire_buckets(now: datetime | None = None) -> dict:
    """The nightly job (also callable via POST /api/admin/topups/
    expire): mark past-expiry buckets expired, and warn users 7
    days and 1 day before a bucket with minutes expires — via the
    existing notification system (in-app always; email when SMTP
    is configured, type 'payment'). Buckets are ALSO ignored at
    check time the moment they pass expiry, so this job is
    bookkeeping + warnings, never the enforcement."""
    now = now or datetime.now(timezone.utc)
    summary = {"expired": 0, "notified_7d": 0, "notified_1d": 0}
    with _LOCK:
        store = _load_json(BUCKETS_PATH, {"buckets": []})
        buckets = store.setdefault("buckets", [])
        changed = False
        for bucket in buckets:
            if (bucket.get("status") or "active") != "active":
                continue
            remaining = float(bucket.get("minutes_remaining") or 0)
            expires = _parse_iso(bucket.get("expires_at"))
            if expires is None:
                continue
            if expires <= now:
                if remaining > 0:
                    bucket["status"] = "expired"
                    changed = True
                    summary["expired"] += 1
                continue
            if remaining <= 0:
                continue
            days_left = (expires - now).total_seconds() / 86400.0
            email = str(bucket.get("user_id") or "")
            minutes = int(remaining) if float(remaining).is_integer() else remaining
            if days_left <= 1 and not bucket.get("notified_1d"):
                bucket["notified_1d"] = True
                changed = True
                summary["notified_1d"] += 1
                notifications_mod.notify_user(
                    email, "payment", "Your extra minutes expire tomorrow",
                    f"You have {minutes} extra minutes expiring tomorrow. "
                    "Use them before they expire — unused top-up minutes are gone after expiry.",
                    link="/dashboard/upgrade")
            # The 7-day warning only fires while the bucket is still
            # MORE than a day out: a bucket first seen inside its
            # last day gets the 1-day warning only, never a 7-day
            # warning afterwards (it is closer to expiry, not
            # further — without the >1 guard it would warn again
            # on the next run).
            elif days_left <= 7 and days_left > 1 and not bucket.get("notified_7d"):
                bucket["notified_7d"] = True
                changed = True
                summary["notified_7d"] += 1
                notifications_mod.notify_user(
                    email, "payment", "Your extra minutes expire in 7 days",
                    f"You have {minutes} extra minutes expiring in 7 days. "
                    "Use them before they expire — unused top-up minutes are gone after expiry.",
                    link="/dashboard/upgrade")
        if changed:
            _save_json(BUCKETS_PATH, store)
    return summary


# --- admin: grants, buckets, report -------------------------------------------------

def grant_admin_minutes(email: str, minutes: float, source: str,
                        expiry_days: int, reason: str, admin_email: str) -> dict:
    """Admin grant (promo or compensation). Each grant is audited
    and shown to the user as 'Bonus minutes'. Bonus minutes are
    never refundable and never withdrawable."""
    if source not in ("promo", "compensation"):
        raise ValueError("source must be 'promo' or 'compensation'.")
    expires_at = datetime.now(timezone.utc) + timedelta(days=int(expiry_days))
    bucket = create_bucket(email, source, minutes, expires_at,
                           reason=reason, created_by=admin_email)
    _audit("topup_minutes_granted", admin_email,
           f"granted {minutes} {source} minutes to {email} "
           f"(expires in {expiry_days} days, {reason})")
    notifications_mod.notify_user(
        email, "payment", "You received bonus minutes",
        f"You received {minutes} bonus minutes ({reason}). "
        "They appear under Extra minutes and expire on "
        f"{expires_at.strftime('%Y-%m-%d')}.",
        link="/dashboard/upgrade")
    return _public_bucket(bucket)


def _ledger_dir() -> Path:
    env = os.environ.get("SHORTSAGE_USAGE_LIMITS_DATA_DIR")
    return Path(env) if env else DATA_DIR


def _credits_dir() -> Path:
    env = os.environ.get("SHORTSAGE_CREDITS_DATA_DIR")
    return Path(env) if env else DATA_DIR


def topup_report() -> dict:
    """Admin report: revenue, minutes sold/used/expired, per-pack
    breakdown, bonus granted. Revenue is grouped by currency
    (minor units) — INR paise and USD cents are never summed
    together."""
    with _LOCK:
        orders = list(_load_json(ORDERS_PATH, {"orders": []}).get("orders") or [])
        buckets = list(_load_json(BUCKETS_PATH, {"buckets": []}).get("buckets") or [])
    now = datetime.now(timezone.utc)
    revenue: dict[str, int] = {}
    per_pack: dict[tuple[str, str], dict] = {}
    minutes_sold = 0.0
    for order in orders:
        if (order.get("status") or "") != "paid":
            continue
        currency = (order.get("currency") or "INR").upper()
        revenue[currency] = revenue.get(currency, 0) + int(order.get("amount_minor") or 0)
        key = (str(order.get("pack_id") or ""), currency)
        row = per_pack.setdefault(key, {"pack_id": key[0], "currency": currency,
                                        "orders": 0, "minutes_sold": 0, "revenue_minor": 0})
        row["orders"] += 1
        row["revenue_minor"] += int(order.get("amount_minor") or 0)
    for bucket in buckets:
        if bucket.get("source") == "topup":
            minutes_sold = round(minutes_sold + float(bucket.get("minutes_total") or 0), 2)
    for key, row in per_pack.items():
        pack_minutes = next((float(b.get("minutes_total") or 0)
                             for b in buckets
                             if b.get("source") == "topup"
                             and b.get("pack_id") == key[0]), 0.0)
        row["minutes_sold"] = round(pack_minutes * row["orders"], 2)
    # Minutes used: analyze charges that drew from a bucket
    # (usage ledger charge rows with bucket_id) + render spends
    # that drew from a bucket (credits ledger deduct rows).
    minutes_used = 0.0
    try:
        ledger = _load_json(_ledger_dir() / "usage_ledger.json", {"rows": []})
        for row in ledger.get("rows") or []:
            if row.get("kind") == "charge" and row.get("bucket_id"):
                minutes_used = round(minutes_used + float(row.get("minutes") or 0), 2)
    except (OSError, ValueError):
        pass
    try:
        credits_store = _load_json(_credits_dir() / "credits.json", {"users": {}})
        for rec in (credits_store.get("users") or {}).values():
            for entry in rec.get("ledger") or []:
                if entry.get("kind") == "deduct":
                    minutes_used = round(minutes_used + float(entry.get("topup_minutes") or 0), 2)
    except (OSError, ValueError):
        pass
    minutes_expired = round(sum(
        float(b.get("minutes_remaining") or 0) for b in buckets
        if (_parse_iso(b.get("expires_at")) or now) <= now
        and float(b.get("minutes_remaining") or 0) > 0), 2)
    bonus: dict[str, float] = {"total": 0.0}
    for source in BONUS_SOURCES:
        total = round(sum(float(b.get("minutes_total") or 0) for b in buckets
                          if b.get("source") == source), 2)
        bonus[source] = total
        bonus["total"] = round(bonus["total"] + total, 2)
    return {
        "revenue": revenue,
        "minutes_sold": minutes_sold,
        "minutes_used": minutes_used,
        "minutes_expired": minutes_expired,
        "per_pack": sorted(per_pack.values(), key=lambda r: (r["pack_id"], r["currency"])),
        "bonus_granted": bonus,
    }
