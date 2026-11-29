"""Refer-and-Earn for ShortSage (local-dev store).

Rules (admin-configurable, see GET/PATCH /api/admin/referrals):
- Every user gets a unique referral code + link.
- Default limit: 10 referrals per user (admin-configurable).
- Default rewards: referrer +30 minutes / +30 credits, referee +15 / +15.
- Reward is paid ONLY after the referee verifies their email
  (reward_on = "signup_verified"). No reward for self-referral, no
  reward for the same device as the referrer, no reward beyond the limit.
  "Verified" means the referee's email is confirmed: either they
  completed the app's email verification, or email verification is
  turned OFF (then the account is confirmed at signup and there is no
  verification step to wait for). A code applied for an already
  confirmed referee pays immediately instead of sitting pending
  forever — the dashboard "apply code" form and sign-ups with
  verification off both hit this path.
- Optional upgrade bonus: admin-set credits paid to the referrer when a
  referred user upgrades to a paid plan (Phase 6 payments call
  apply_upgrade_bonus(); an admin endpoint also exists for testing).

Local-dev storage: ``backend/data/referrals.json``. In production this
moves to Postgres tables: referrals, referral_settings, credit_balances.
Identity: local dev uses the ``X-User-Email`` header (auth is still a
stub — see main.py). In production the identity is the Supabase JWT
subject; the header is never trusted there.
"""
import json
import logging
import os
import random
import string
import threading
import time
import uuid
from pathlib import Path

logger = logging.getLogger("shortsage.referrals")

# None-aware env form (never `Path(os.environ.get("X", "")) or fallback`
# — Path("") is truthy, so that form silently resolves DATA_DIR to CWD
# and the server reads/writes ./referrals.json instead of data/).
_DATA_DIR_ENV = os.environ.get("SHORTSAGE_REFERRALS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
REFERRALS_PATH = DATA_DIR / "referrals.json"
APP_URL = os.getenv("APP_URL") or os.getenv("NEXT_PUBLIC_APP_URL") or "http://localhost:3000"

DEFAULT_SETTINGS: dict = {
    "max_referrals_per_user": 10,
    "referrer_reward_minutes": 30,
    "referrer_reward_credits": 30,
    "referee_reward_minutes": 15,
    "referee_reward_credits": 15,
    "reward_on": "signup_verified",
    "upgrade_bonus_credits": 0,
}

# Check-then-act on the JSON store (cap count, pay-once) must not race
# between two concurrent applies. RLock so reward_on_verification can
# be called from inside apply_referral while held.
_LOCK = threading.RLock()


def mask_email(email: str) -> str:
    """a***@example.com — never show a full referred email to another user."""
    email = (email or "").strip().lower()
    if "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain}" if local else f"***@{domain}"


def _empty_store() -> dict:
    return {
        "settings": dict(DEFAULT_SETTINGS),
        "codes": {},       # CODE -> owner email
        "users": {},       # email -> {"code": str, "disabled": bool, "created_at": int}
        "records": [],     # referral records (see apply_referral)
        "balances": {},    # email -> {"credits": int, "minutes": int, "earned_credits": int, "earned_minutes": int}
    }


def _load() -> dict:
    if REFERRALS_PATH.exists():
        try:
            with open(REFERRALS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            # Backfill any missing keys so old local files keep working.
            store = _empty_store()
            store.update(data)
            store["settings"] = {**DEFAULT_SETTINGS, **data.get("settings", {})}
            return store
        except (json.JSONDecodeError, OSError):
            return _empty_store()
    return _empty_store()


def _save(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = REFERRALS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, REFERRALS_PATH)


def get_settings() -> dict:
    return dict(_load()["settings"])


def update_settings(patch: dict) -> dict:
    store = _load()
    for key, value in patch.items():
        if key in DEFAULT_SETTINGS and value is not None:
            store["settings"][key] = value
    _save(store)
    return dict(store["settings"])


def _new_code(store: dict) -> str:
    alphabet = string.ascii_uppercase + string.digits
    for _ in range(50):
        code = "".join(random.choice(alphabet) for _ in range(8))
        if code not in store["codes"]:
            return code
    raise RuntimeError("Could not generate a unique referral code.")


def get_or_create_code(email: str) -> str:
    """Return the user's referral code, creating one on first use."""
    email = email.strip().lower()
    store = _load()
    user = store["users"].get(email)
    if user:
        return user["code"]
    code = _new_code(store)
    store["codes"][code] = email
    store["users"][email] = {"code": code, "disabled": False, "created_at": int(time.time())}
    _save(store)
    return code


def referral_link(code: str) -> str:
    return f"{APP_URL.rstrip('/')}/register?ref={code}"


def _balance(store: dict, email: str) -> dict:
    return store["balances"].setdefault(email, {"credits": 0, "minutes": 0, "earned_credits": 0, "earned_minutes": 0})


def get_balance(email: str) -> dict:
    return dict(_balance(_load(), email.strip().lower()))


def is_email_verified(email: str) -> bool:
    """True when the email completed the app's email verification (or
    was marked verified at signup/login — see main.py). Lazy import:
    devices imports this module lazily too."""
    from .devices import _load as _load_devices

    return (email or "").strip().lower() in (_load_devices().get("verified_emails") or [])


def verification_required() -> bool:
    """True when the admin has email verification turned on. When it
    is OFF there is no verification step at all, so every registered
    email counts as confirmed."""
    from . import auth_methods as auth_methods_mod

    try:
        return bool(auth_methods_mod.email_enabled())
    except Exception:
        return True


def referee_is_confirmed(email: str) -> bool:
    """The reward gate: the referee's email is confirmed, either by
    verification or because verification is turned off."""
    return is_email_verified(email) or not verification_required()


def _count_rewarded_or_pending(store: dict, referrer_email: str) -> int:
    return sum(1 for r in store["records"] if r["referrer_email"] == referrer_email)


def apply_referral(code: str, referee_email: str, referee_device_id: str | None = None,
                   previous_device_owner: str | None = None) -> dict:
    """Record a referral (pending until the referee verifies their email).

    Returns the created record. Raises ValueError with a user-facing
    message on any rule violation (caller maps to 422, except
    self-referral/device abuse which are also 422).

    previous_device_owner: the email the referee's device belonged to
    BEFORE this registration bound it to the referee (the register
    handler passes it). The same-device rule has to be checked against
    that owner: by the time apply runs, the device is already bound to
    the referee, so checking only the current owner would never fire.
    A referee whose email is already confirmed is paid immediately
    instead of waiting for a verification that will never come.

    FAILURE MODE — the register handler calls this AFTER the account
    is created and catches only ValueError, so ANY other exception
    (a disk error writing referrals.json, a device-store failure)
    would 500 the registration after the account already exists.
    Unexpected errors are therefore converted here to a ValueError
    with a plain message: registration succeeds, the user is told
    the code could not be applied right now, and the failure is
    logged. The referral itself is lost in that case — the honest
    trade-off against a 500 on a created account.
    """
    try:
        return _apply_referral(code, referee_email, referee_device_id, previous_device_owner)
    except ValueError:
        raise
    except Exception:  # noqa: BLE001 — must never 500 a registration
        logger.exception("apply_referral failed unexpectedly for referee %s", referee_email)
        raise ValueError(
            "Referral could not be applied right now — your registration "
            "is unaffected. Please try the code again later."
        ) from None


def _apply_referral(code: str, referee_email: str, referee_device_id: str | None = None,
                    previous_device_owner: str | None = None) -> dict:
    """The apply_referral implementation — see apply_referral() for
    the contract and the failure mode. Raises ValueError on rule
    violations; any other exception is converted by the wrapper."""
    with _LOCK:
        code = (code or "").strip().upper()
        referee_email = (referee_email or "").strip().lower()
        store = _load()
        settings = store["settings"]
        if not code or code not in store["codes"]:
            raise ValueError("That referral code does not exist.")
        referrer_email = store["codes"][code]
        referrer = store["users"].get(referrer_email, {})
        if referrer.get("disabled"):
            raise ValueError("That referral code has been disabled.")
        if not referee_email or "@" not in referee_email:
            raise ValueError("A valid email address is required to use a referral code.")
        if referee_email == referrer_email:
            raise ValueError("You cannot refer yourself.")
        if any(r["referee_email"] == referee_email for r in store["records"]):
            raise ValueError("This account has already used a referral code.")
        if _count_rewarded_or_pending(store, referrer_email) >= int(settings["max_referrals_per_user"]):
            raise ValueError(
                f"Referral limit reached ({settings['max_referrals_per_user']}). "
                "This referrer cannot earn from more referrals."
            )
        if referee_device_id or previous_device_owner:
            # Same-device abuse: the referee must not be on a device
            # already bound to the referrer. Device bindings live in
            # devices.py. Check the current owner AND the owner before
            # this registration (the device is re-bound to the referee
            # during registration, so the current owner alone proves
            # nothing on the signup path).
            from .devices import device_owner

            owners = {previous_device_owner.strip().lower()} if previous_device_owner else set()
            if referee_device_id:
                owner = device_owner(referee_device_id)
                if owner:
                    owners.add(owner)
            if referrer_email in owners:
                raise ValueError("Referral not allowed from the same device as the referrer.")
        record = {
            "id": uuid.uuid4().hex[:12],
            "referrer_email": referrer_email,
            "referee_email": referee_email,
            "code": code,
            "status": "pending_verification",
            "created_at": int(time.time()),
            "rewarded_at": None,
            "upgrade_bonus_paid": False,
        }
        store["records"].append(record)
        _save(store)
        if referee_is_confirmed(referee_email):
            # Already confirmed (verified earlier, or verification is
            # off): pay now. reward_on_verification only touches
            # pending records, so this can never double-pay.
            reward_on_verification(referee_email)
            fresh = _load()
            paid = next((r for r in fresh["records"] if r["id"] == record["id"]), None)
            if paid is not None:
                return dict(paid)
        return dict(record)


def reward_on_verification(email: str) -> dict | None:
    """Pay referral rewards when an email is verified. Returns the reward
    record, or None when this email has no pending referral.

    FAILURE MODE — same as apply_referral: the verification handler
    calls this after the account is verified, so an unexpected error
    (disk failure writing the payout) must not 500 the verification.
    It is logged and None is returned instead: a failure before the
    save leaves the record pending on disk, so a later verification
    retry can still pay it — the reward is never double-paid."""
    try:
        return _reward_on_verification(email)
    except Exception:  # noqa: BLE001 — must never 500 a verification
        logger.exception("reward_on_verification failed unexpectedly for %s", email)
        return None


def _reward_on_verification(email: str) -> dict | None:
    """The reward_on_verification implementation — see the wrapper
    for the contract and the failure mode."""
    with _LOCK:
        email = email.strip().lower()
        store = _load()
        settings = store["settings"]
        for record in store["records"]:
            if record["referee_email"] == email and record["status"] == "pending_verification":
                record["status"] = "rewarded"
                record["rewarded_at"] = int(time.time())
                referrer_bal = _balance(store, record["referrer_email"])
                referrer_bal["credits"] += int(settings["referrer_reward_credits"])
                referrer_bal["minutes"] += int(settings["referrer_reward_minutes"])
                referrer_bal["earned_credits"] += int(settings["referrer_reward_credits"])
                referrer_bal["earned_minutes"] += int(settings["referrer_reward_minutes"])
                referee_bal = _balance(store, email)
                referee_bal["credits"] += int(settings["referee_reward_credits"])
                referee_bal["minutes"] += int(settings["referee_reward_minutes"])
                referee_bal["earned_credits"] += int(settings["referee_reward_credits"])
                referee_bal["earned_minutes"] += int(settings["referee_reward_minutes"])
                # Task 3: the reward minutes ALSO land as minute
                # buckets (source referral, 90-day expiry, minutes
                # from the admin config above) — the unified "Extra
                # minutes" list the user sees. The bucket is the
                # SPENDABLE record; the balance above stays as the
                # earned record (credits.py offsets it by the
                # bucketed amount so one reward is never spendable
                # twice). Dedupe: create_bucket keys on the
                # referral id, so a retry can never grant twice for
                # the same referral — and this whole function only
                # runs for records still pending_verification.
                from datetime import datetime as _dt, timedelta as _td, timezone as _tz
                from . import topups as topups_mod
                _expires = _dt.now(_tz.utc) + _td(days=topups_mod.REFERRAL_VALIDITY_DAYS)
                _ref = f"referral:{record.get('id') or record.get('referee_email') or 'unknown'}"
                # Zero-minute rewards (admin turned the minutes off)
                # simply create no bucket — a 0-minute bucket is
                # refused by create_bucket and must not fail the
                # whole reward.
                if int(settings["referrer_reward_minutes"]) > 0:
                    topups_mod.create_bucket(
                        record["referrer_email"], "referral",
                        int(settings["referrer_reward_minutes"]), _expires,
                        reason=f"Referral reward for {email}", ref=_ref + ":referrer")
                if int(settings["referee_reward_minutes"]) > 0:
                    topups_mod.create_bucket(
                        email, "referral",
                        int(settings["referee_reward_minutes"]), _expires,
                        reason=f"Referral reward (referred by {record['referrer_email']})",
                        ref=_ref + ":referee")
                _save(store)
                # Credit payout — audit-logged. Referral balances live in
                # this module's own store (not credits.py), so without this
                # line the payout left no audit trail anywhere.
                from . import admin_audit as admin_audit_mod
                admin_audit_mod.log_admin_event(
                    "referral_reward_paid",
                    f"Referral reward paid: referrer {record['referrer_email']} "
                    f"+{int(settings['referrer_reward_credits'])} credits, "
                    f"+{int(settings['referrer_reward_minutes'])} min; referee {email} "
                    f"+{int(settings['referee_reward_credits'])} credits, "
                    f"+{int(settings['referee_reward_minutes'])} min.",
                    "system")
                return {
                    "referrer_email": record["referrer_email"],
                    "referee_email": email,
                    "referrer_reward_credits": int(settings["referrer_reward_credits"]),
                    "referrer_reward_minutes": int(settings["referrer_reward_minutes"]),
                    "referee_reward_credits": int(settings["referee_reward_credits"]),
                    "referee_reward_minutes": int(settings["referee_reward_minutes"]),
                }
        return None


def apply_upgrade_bonus(referee_email: str, actor: str = "system") -> dict | None:
    """Pay the admin-configured upgrade bonus to the referrer when a
    referred user upgrades to a paid plan. Called by Phase 6 payments
    (actor "system") and by the admin endpoint (actor "admin"); also
    exposed via an admin endpoint for testing. Audit-logged — this is
    a credit payout from this module's own store, so without this line
    it left no audit trail anywhere. Returns None when there is no
    rewarded referral for this user or no bonus is set.

    FAILURE MODE — same as reward_on_verification: an unexpected
    error (disk failure) is logged and None is returned instead of
    500ing the upgrade/payment flow that called it. The bonus stays
    unpaid on disk, so a later upgrade-bonus call can still pay it."""
    try:
        return _apply_upgrade_bonus(referee_email, actor)
    except Exception:  # noqa: BLE001 — must never 500 an upgrade/payment
        logger.exception("apply_upgrade_bonus failed unexpectedly for %s", referee_email)
        return None


def _apply_upgrade_bonus(referee_email: str, actor: str = "system") -> dict | None:
    """The apply_upgrade_bonus implementation — see the wrapper for
    the contract and the failure mode."""
    with _LOCK:
        referee_email = referee_email.strip().lower()
        store = _load()
        bonus = int(store["settings"].get("upgrade_bonus_credits") or 0)
        if bonus <= 0:
            return None
        for record in store["records"]:
            if record["referee_email"] == referee_email and record["status"] == "rewarded" and not record["upgrade_bonus_paid"]:
                record["upgrade_bonus_paid"] = True
                bal = _balance(store, record["referrer_email"])
                bal["credits"] += bonus
                bal["earned_credits"] += bonus
                _save(store)
                from . import admin_audit as admin_audit_mod
                admin_audit_mod.log_admin_event(
                    "referral_upgrade_bonus_paid",
                    f"Upgrade bonus of {bonus} credits paid to {record['referrer_email']} "
                    f"(referred user {referee_email} upgraded).",
                    actor)
                return {"referrer_email": record["referrer_email"], "bonus_credits": bonus}
        return None


def get_code_owner(code: str) -> str | None:
    """The email that owns a referral code, or None for an unknown
    code. Used by the anti-cheat referral-abuse flag so the flag
    lands on the REFERRER, never the referee."""
    store = _load()
    return store["codes"].get((code or "").strip().upper())


def set_code_disabled(code: str, disabled: bool) -> bool:
    store = _load()
    code = (code or "").strip().upper()
    owner = store["codes"].get(code)
    if not owner:
        return False
    store["users"][owner]["disabled"] = bool(disabled)
    _save(store)
    return True


def my_referrals(email: str) -> dict:
    """Dashboard view for one user. Referee emails are masked."""
    email = email.strip().lower()
    store = _load()
    settings = store["settings"]
    code = get_or_create_code(email)
    store = _load()  # re-read after possible creation
    mine = [r for r in store["records"] if r["referrer_email"] == email]
    balance = _balance(store, email)
    return {
        "email": email,
        "code": code,
        "link": referral_link(code),
        "code_disabled": bool(store["users"].get(email, {}).get("disabled")),
        "count": len(mine),
        "max_referrals": int(settings["max_referrals_per_user"]),
        "remaining": max(0, int(settings["max_referrals_per_user"]) - len(mine)),
        "earned_credits": balance["earned_credits"],
        "earned_minutes": balance["earned_minutes"],
        "balance_credits": balance["credits"],
        "balance_minutes": balance["minutes"],
        "settings": {
            "referrer_reward_credits": int(settings["referrer_reward_credits"]),
            "referrer_reward_minutes": int(settings["referrer_reward_minutes"]),
            "referee_reward_credits": int(settings["referee_reward_credits"]),
            "referee_reward_minutes": int(settings["referee_reward_minutes"]),
            "upgrade_bonus_credits": int(settings["upgrade_bonus_credits"]),
            "reward_on": settings["reward_on"],
        },
        "referrals": [
            {
                "id": r["id"],
                "referee_email_masked": mask_email(r["referee_email"]),
                "status": r["status"],
                "created_at": r["created_at"],
                "rewarded_at": r["rewarded_at"],
            }
            for r in sorted(mine, key=lambda x: x["created_at"], reverse=True)
        ],
    }


def admin_overview() -> dict:
    """Admin view: settings + every user + every record (full emails —
    admin only, never exposed to other users)."""
    store = _load()
    users = []
    for email, info in store["users"].items():
        mine = [r for r in store["records"] if r["referrer_email"] == email]
        bal = store["balances"].get(email, {"credits": 0, "minutes": 0, "earned_credits": 0, "earned_minutes": 0})
        users.append({
            "email": email,
            "code": info["code"],
            "disabled": bool(info.get("disabled")),
            "count": len(mine),
            "earned_credits": bal["earned_credits"],
            "earned_minutes": bal["earned_minutes"],
        })
    return {
        "settings": dict(store["settings"]),
        "users": sorted(users, key=lambda u: u["count"], reverse=True),
        "records": sorted(store["records"], key=lambda r: r["created_at"], reverse=True),
    }
