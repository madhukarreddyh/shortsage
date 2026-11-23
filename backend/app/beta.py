"""Beta / early access for ShortSage — PERCENTAGE rollout.

A beta feature is rolled out to a PERCENTAGE of each tier, set by
the admin per feature:
    free_rollout_percent: 0-100 (default 0 — no free user gets it
        unless the admin raises it; NEVER all free users)
    paid_rollout_percent: 0-100 (default 100 — ALL paid users get it;
        the admin can lower it)

Tier is derived from the user's plan: Starter is free; any plan
with a price above zero (Creator / Studio Pro / Enterprise) is
paid.

Assignment is DETERMINISTIC per (user, feature): sha256 of
``email|feature_id`` -> a bucket 0-99, and the user gets the
feature when bucket < the rollout percent for their tier. The same
user gets the same answer every time — no randomness per request.
Percent 100 always grants, percent 0 never grants.

GRADUATION: when a feature is ready for everyone, the admin
presses "Release to all users" (POST /api/admin/beta-features/{id}/
release, admin only, confirm step in the UI). That sets BOTH
rollout percents to 100 AND marks the feature status "released" —
it is no longer beta, so the Beta badge comes off for everyone —
and notifies ALL users about the release. The percentage controls
stay for the staged phase; release is the one-click finish. A
release is one-way: there is no "unrelease" (disable the feature
instead if it must be pulled).

NO upsell, NO teasing: a user who does not get a feature simply
does not see it — there is no "subscribe to access early access"
wording anywhere in the app. A user who gets it sees a "Beta"
badge (while it is still beta — released features show no badge).

NO upsell, NO teasing: a user who does not get a feature simply
does not see it — there is no "subscribe to access early access"
wording anywhere in the app. A user who gets it sees a "Beta"
badge. The registry starts EMPTY; the admin adds features as they
ship. Nothing here invents a production beta feature.

Storage: ``backend/data/beta_features.json`` (env override
``SHORTSAGE_BETA_DATA_DIR`` — the None-aware form). Admin-managed
only: GET/POST/PATCH/DELETE /api/admin/beta-features. Creating a
feature, or flipping one from disabled to enabled, notifies ONLY
the users who actually receive access (see notify_recipients).
"""
import hashlib
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("shortsage.beta")

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_BETA_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "beta_features.json"

_LOCK = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _empty_store() -> dict:
    return {"features": []}


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("features"), list):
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


def _public(feature: dict) -> dict:
    return {
        "id": feature["id"],
        "name": feature["name"],
        "description": feature.get("description", ""),
        "enabled": bool(feature.get("enabled")),
        "status": feature.get("status", "beta"),
        "free_rollout_percent": int(feature.get("free_rollout_percent", 0)),
        "paid_rollout_percent": int(feature.get("paid_rollout_percent", 100)),
        "created_at": feature.get("created_at"),
        "updated_at": feature.get("updated_at"),
    }


def _validate_percent(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be a whole number from 0 to 100.")
    if value < 0 or value > 100:
        raise ValueError(f"{field} must be from 0 to 100.")
    return value


def _validate_name(name: object) -> str:
    name = str(name or "").strip()
    if not name or len(name) > 80:
        raise ValueError("Beta feature name is required (max 80 characters).")
    return name


def bucket_for(email: str, feature_id: str) -> int:
    """Deterministic bucket 0-99 for one (user, feature). sha256 of
    the lowercased email + feature id; the first 8 hex digits decide.
    The same user + feature always lands in the same bucket."""
    digest = hashlib.sha256(f"{(email or '').strip().lower()}|{feature_id}".encode()).hexdigest()
    return int(digest[:8], 16) % 100


def tier_for(email: str) -> str:
    """'free' for Starter, 'paid' for any plan with a price above
    zero. Never raises — unknown users read as free."""
    try:
        from . import subscriptions as subscriptions_mod

        plan = subscriptions_mod.effective_plan(email)
        if (plan.price_monthly_inr_paise or 0) > 0 or (plan.price_monthly_usd_cents or 0) > 0:
            return "paid"
    except Exception:  # noqa: BLE001 — fall back to free rather than fail
        logger.exception("tier_for failed for %s", email)
    return "free"


def rollout_percent(feature: dict, tier: str) -> int:
    if tier == "paid":
        return int(feature.get("paid_rollout_percent", 100))
    return int(feature.get("free_rollout_percent", 0))


def user_has_beta_access(email: str, feature_id: str) -> bool:
    """True when the feature is enabled AND (it is released — then
    everyone gets it — or this user's deterministic bucket is below
    the rollout percent for their tier)."""
    feature = get_feature(feature_id)
    if feature is None or not feature.get("enabled"):
        return False
    if feature.get("status") == "released":
        return True
    return bucket_for(email, feature_id) < rollout_percent(feature, tier_for(email))


def get_feature(feature_id: str) -> dict | None:
    with _LOCK:
        for feature in _load().get("features", []):
            if feature.get("id") == feature_id:
                return json.loads(json.dumps(feature))
    return None


def list_features() -> list[dict]:
    """All features, admin view (enabled + disabled), oldest first."""
    with _LOCK:
        return [_public(f) for f in sorted(_load().get("features", []),
                                            key=lambda f: f.get("created_at") or "")]


def visible_for(email: str) -> list[dict]:
    """The beta features THIS user actually gets — enabled ones whose
    rollout includes them (released features include everyone).
    Features they do not get are simply not listed (no locked
    entries, no teasing, no upsell). Each row carries "status"
    ("beta" -> show the Beta badge; "released" -> no badge)."""
    email = (email or "").strip().lower()
    out = []
    for feature in list_features():
        if feature["enabled"] and user_has_beta_access(email, feature["id"]):
            row = _public(feature)
            row["can_access"] = True
            out.append(row)
    return out


def recipients_for(feature: dict) -> list[str]:
    """Every known user who actually receives access to this feature
    (enabled + in the rollout bucket for their tier). Used for the
    release notification — only recipients are notified."""
    if not feature.get("enabled"):
        return []
    try:
        from . import subscriptions as subscriptions_mod

        emails = [str(r.get("email") or "").strip().lower()
                  for r in subscriptions_mod.list_subscriptions() if r.get("email")]
    except Exception:  # noqa: BLE001
        logger.exception("recipients_for could not list users")
        return []
    return [e for e in emails if bucket_for(e, str(feature["id"])) < rollout_percent(feature, tier_for(e))]


def notify_recipients(feature: dict) -> int:
    """Notify every user who receives access to this (newly enabled)
    beta feature. Returns how many were notified. Never raises."""
    try:
        from . import notifications as notifications_mod

        count = 0
        for email in recipients_for(feature):
            if notifications_mod.notify_user(
                    email, "beta", f"New beta feature: {feature['name']}",
                    f"{feature.get('description') or feature['name']} is now available to you as an early-access beta feature.",
                    "/dashboard/upgrade") is not None:
                count += 1
        return count
    except Exception:  # noqa: BLE001
        logger.exception("notify_recipients failed")
        return 0


def create_feature(name: str, description: str = "", enabled: bool = False,
                   free_rollout_percent: int = 0,
                   paid_rollout_percent: int = 100) -> dict:
    """Create a beta feature. Returns the public row. Notify
    recipients only when created enabled."""
    feature = {
        "id": f"beta_{uuid.uuid4().hex[:12]}",
        "name": _validate_name(name),
        "description": str(description or "").strip()[:500],
        "enabled": bool(enabled),
        "status": "beta",
        "free_rollout_percent": _validate_percent(free_rollout_percent, "free_rollout_percent"),
        "paid_rollout_percent": _validate_percent(paid_rollout_percent, "paid_rollout_percent"),
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    with _LOCK:
        store = _load()
        store["features"].append(feature)
        _save(store)
    if feature["enabled"]:
        notify_recipients(feature)
    return _public(feature)


def update_feature(feature_id: str, patch: dict) -> dict | None:
    """Patch a feature. Returns the public row, or None when unknown.
    Flipping disabled -> enabled notifies recipients. Raises
    ValueError on bad input."""
    with _LOCK:
        store = _load()
        for feature in store.get("features", []):
            if feature.get("id") != feature_id:
                continue
            was_enabled = bool(feature.get("enabled"))
            if "name" in patch and patch["name"] is not None:
                feature["name"] = _validate_name(patch["name"])
            if "description" in patch and patch["description"] is not None:
                feature["description"] = str(patch["description"]).strip()[:500]
            if "enabled" in patch and patch["enabled"] is not None:
                feature["enabled"] = bool(patch["enabled"])
            if "free_rollout_percent" in patch and patch["free_rollout_percent"] is not None:
                feature["free_rollout_percent"] = _validate_percent(
                    patch["free_rollout_percent"], "free_rollout_percent")
            if "paid_rollout_percent" in patch and patch["paid_rollout_percent"] is not None:
                feature["paid_rollout_percent"] = _validate_percent(
                    patch["paid_rollout_percent"], "paid_rollout_percent")
            feature["updated_at"] = _now_iso()
            _save(store)
            updated = json.loads(json.dumps(feature))
            break
        else:
            return None
    if updated["enabled"] and not was_enabled:
        notify_recipients(updated)
    return _public(updated)


def delete_feature(feature_id: str) -> bool:
    with _LOCK:
        store = _load()
        before = len(store.get("features", []))
        store["features"] = [f for f in store.get("features", []) if f.get("id") != feature_id]
        if len(store["features"]) == before:
            return False
        _save(store)
    return True


def release_to_all(feature_id: str) -> dict | None:
    """Graduation: roll a feature out to ALL users. Sets both rollout
    percents to 100, enables the feature, and marks status
    "released" — it is no longer beta, so the Beta badge comes off
    for everyone. Notifies ALL users about the release (type
    "update", so the email hook fires for it as usual). One-way:
    there is no unrelease — disable the feature instead if it must
    be pulled. Returns the public row, or None when unknown."""
    with _LOCK:
        store = _load()
        for feature in store.get("features", []):
            if feature.get("id") != feature_id:
                continue
            feature["free_rollout_percent"] = 100
            feature["paid_rollout_percent"] = 100
            feature["enabled"] = True
            feature["status"] = "released"
            feature["updated_at"] = _now_iso()
            _save(store)
            released = json.loads(json.dumps(feature))
            break
        else:
            return None
    try:
        from . import notifications as notifications_mod

        notifications_mod.notify_all(
            "update", f"New feature: {released['name']}",
            f"{released.get('description') or released['name']} is now available to everyone.",
            "/dashboard/upgrade")
    except Exception:  # noqa: BLE001 — a failed announcement must not undo the release
        logger.exception("release_to_all announcement failed")
    return _public(released)


def recipient_counts(feature: dict) -> dict:
    """How many known users in each tier would receive this feature
    (admin insight for the rollout percentages)."""
    try:
        from . import subscriptions as subscriptions_mod

        emails = [str(r.get("email") or "").strip().lower()
                  for r in subscriptions_mod.list_subscriptions() if r.get("email")]
    except Exception:  # noqa: BLE001
        return {"free_total": 0, "free_gets": 0, "paid_total": 0, "paid_gets": 0}
    free_total = paid_total = free_gets = paid_gets = 0
    for email in emails:
        tier = tier_for(email)
        gets = bucket_for(email, str(feature["id"])) < rollout_percent(feature, tier)
        if tier == "paid":
            paid_total += 1
            paid_gets += 1 if gets else 0
        else:
            free_total += 1
            free_gets += 1 if gets else 0
    return {"free_total": free_total, "free_gets": free_gets,
            "paid_total": paid_total, "paid_gets": paid_gets}
