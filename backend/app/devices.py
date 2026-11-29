"""Single device, single account for ShortSage.

Rule: one account per device. A device is identified only by a random
UUID the frontend generates and stores in localStorage
(``shortsage-device-id``) plus a truncated SHA-256 hash of the
user-agent string. No browser fingerprinting beyond that, no IP-only
blocking, and no personal data is collected from the device.

How it works:
- First register/login from a device binds that device to the account.
- The same account logging in again from the same device is allowed.
- A DIFFERENT account trying to register/login from a device already
  bound to another *verified* account gets 403:
  "This device is already linked to another ShortSage account.
  One account per device."
- A binding to an *unverified* account can be re-bound: an unverified
  claim does not permanently lock a device (e.g. someone typed an
  email but never verified it).
- Only an admin can unbind a device
  (POST /api/admin/devices/{user_id}/unbind). A user can request an
  unbind from the dashboard; the request stays pending until an admin
  approves it (approval = the unbind call).
- Every bind / rebind / block / unbind / request is written to the
  audit log (backend/data/device_audit.log, JSON lines).

Device fingerprint (2026-11-24): the frontend may also send a
``device_fingerprint`` — a stable browser/device fingerprint that
survives clearing cookies/localStorage, where the localStorage UUID
does not. The fingerprint is the PRIMARY device identifier: only
its SHA-256 hash is ever stored (never the raw fingerprint or any
raw device details), in the same store under ``fingerprints``. The
one-account-per-device rule applies to it exactly as to the device
ID — a match on EITHER the fingerprint OR the device ID blocks a
second account — and admin unbind clears both bindings for the user.
When no fingerprint is sent, only the device-ID rule applies.

Local-dev storage: ``backend/data/devices.json``. In production this
moves to Postgres: profiles.device_id (unique) + device_unbind_requests
+ audit_logs. Identity: local dev uses the email (auth is still a stub);
in production the identity is the Supabase user id.
"""
import hashlib
import json
import os
import time
from pathlib import Path

# None-aware env form (never `Path(os.environ.get("X", "")) or fallback`
# — Path("") is truthy, so that form silently resolves DATA_DIR to CWD
# and the server reads/writes ./devices.json instead of data/).
_DATA_DIR_ENV = os.environ.get("SHORTSAGE_DEVICES_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
DEVICES_PATH = DATA_DIR / "devices.json"
AUDIT_PATH = DATA_DIR / "device_audit.log"

DEVICE_BLOCKED_MESSAGE = (
    "This device is already linked to another ShortSage account. "
    "One account per device."
)


def _empty_store() -> dict:
    return {"bindings": {}, "fingerprints": {}, "unbind_requests": [],
            "verified_emails": [], "audit": []}


def _load() -> dict:
    if DEVICES_PATH.exists():
        try:
            with open(DEVICES_PATH, encoding="utf-8") as f:
                data = json.load(f)
            store = _empty_store()
            store.update(data)
            return store
        except (json.JSONDecodeError, OSError):
            return _empty_store()
    return _empty_store()


def _save(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = DEVICES_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, DEVICES_PATH)


def _audit(store: dict, event: str, device_id: str | None, email: str | None, detail: str = "") -> None:
    entry = {
        "event": event,
        "device_id": (device_id or "")[:16] + "…" if device_id else None,
        "email": email,
        "detail": detail,
        "at": int(time.time()),
    }
    store["audit"] = (store.get("audit") or [])[-199:] + [entry]
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError:
        pass  # Audit logging must never break the request itself.


def user_agent_hash(user_agent: str | None) -> str:
    """Truncated SHA-256 of the user-agent. The raw UA is never stored."""
    if not user_agent:
        return ""
    return hashlib.sha256(user_agent.encode()).hexdigest()[:16]


def fingerprint_hash(fingerprint: str | None) -> str:
    """SHA-256 of a device fingerprint. Only the hash is ever stored
    or logged — never the raw fingerprint or any raw device details."""
    if not fingerprint:
        return ""
    return hashlib.sha256(str(fingerprint).strip().encode()).hexdigest()


def device_owner(device_id: str) -> str | None:
    """Email the device is bound to, or None when unbound."""
    binding = _load()["bindings"].get(device_id or "")
    return binding["user_email"] if binding else None


def fingerprint_owner(fingerprint: str) -> str | None:
    """Email the fingerprint is bound to, or None when unbound."""
    fp_hash = fingerprint_hash(fingerprint)
    if not fp_hash:
        return None
    binding = _load().get("fingerprints", {}).get(fp_hash)
    return binding["user_email"] if binding else None


def mark_verified(email: str) -> None:
    """Called when an email verification succeeds."""
    email = (email or "").strip().lower()
    if not email:
        return
    store = _load()
    if email not in store["verified_emails"]:
        store["verified_emails"].append(email)
    _save(store)


def check_fingerprint(fingerprint: str | None, email: str, device_id: str | None = None) -> tuple[bool, str]:
    """Enforce one account per device fingerprint — the SAME rule as
    check_device (verified owner blocks, unverified claim re-binds).
    Returns (allowed, message). A missing fingerprint cannot be
    enforced, so it is allowed (the device-ID rule still applies).
    Only the fingerprint HASH is stored, never the raw value."""
    email = (email or "").strip().lower()
    fp_hash = fingerprint_hash(fingerprint)
    if not fp_hash:
        return True, "No fingerprint supplied — nothing to enforce."
    if not email or "@" not in email:
        return True, "No account email supplied — nothing to bind."
    store = _load()
    fps = store.setdefault("fingerprints", {})
    binding = fps.get(fp_hash)
    if binding is None:
        fps[fp_hash] = {
            "user_email": email,
            "device_id": (device_id or "")[:64],
            "bound_at": int(time.time()),
        }
        _audit(store, "fingerprint-bind", None, email,
               f"Fingerprint {fp_hash[:16]}… bound to account.")
        _save(store)
        return True, "Fingerprint bound to this account."
    if binding["user_email"] == email:
        return True, "Fingerprint already bound to this account."
    owner = binding["user_email"]
    if owner in store["verified_emails"]:
        _audit(store, "fingerprint-blocked", None, email,
               f"Fingerprint {fp_hash[:16]}… already linked to verified account {owner}.")
        _save(store)
        return False, DEVICE_BLOCKED_MESSAGE
    # The previous claim was never verified — release the fingerprint
    # to the new account instead of locking it forever on a typo.
    fps[fp_hash] = {
        "user_email": email,
        "device_id": (device_id or "")[:64],
        "bound_at": int(time.time()),
    }
    _audit(store, "fingerprint-rebind-unverified", None, email,
           f"Previous unverified fingerprint claim by {owner} released.")
    _save(store)
    return True, "Fingerprint re-bound: the previous claim was never verified."


def check_device(device_id: str | None, email: str, user_agent: str | None = None,
                 fingerprint: str | None = None) -> tuple[bool, str]:
    """Enforce one account per device.

    Returns (allowed, message). A missing device id cannot be enforced,
    so it is allowed (the frontend always sends one). When a
    ``fingerprint`` is supplied it is checked FIRST — it is the
    primary identifier (it survives clearing cookies/localStorage) —
    and a match on EITHER the fingerprint OR the device ID blocks a
    second account.
    """
    email = (email or "").strip().lower()
    # Fingerprint first: it is the primary identifier. A block here
    # must win even when the device ID is absent (localStorage was
    # cleared) or different. A successful fingerprint check also
    # binds/keeps the fingerprint; the device-ID check below then
    # runs as the secondary signal.
    if fingerprint:
        allowed, message = check_fingerprint(fingerprint, email, device_id)
        if not allowed:
            return False, message
    if not device_id:
        if fingerprint:
            return True, "Fingerprint bound to this account; no device id supplied."
        return True, "No device id supplied — nothing to enforce."
    if not email or "@" not in email:
        return True, "No account email supplied — nothing to bind."
    store = _load()
    binding = store["bindings"].get(device_id)
    if binding is None:
        store["bindings"][device_id] = {
            "user_email": email,
            "user_agent_hash": user_agent_hash(user_agent),
            "bound_at": int(time.time()),
        }
        _audit(store, "bind", device_id, email, "Device bound to account.")
        _save(store)
        return True, "Device bound to this account."
    if binding["user_email"] == email:
        return True, "Device already bound to this account."
    owner = binding["user_email"]
    if owner in store["verified_emails"]:
        _audit(store, "blocked", device_id, email, f"Device already linked to verified account {owner}.")
        _save(store)
        return False, DEVICE_BLOCKED_MESSAGE
    # The previous claim was never verified — release the device to the
    # new account instead of locking it forever on a typo.
    store["bindings"][device_id] = {
        "user_email": email,
        "user_agent_hash": user_agent_hash(user_agent),
        "bound_at": int(time.time()),
    }
    _audit(store, "rebind-unverified", device_id, email, f"Previous unverified claim by {owner} released.")
    _save(store)
    return True, "Device re-bound: the previous claim was never verified."


def my_devices(email: str) -> dict:
    email = (email or "").strip().lower()
    store = _load()
    mine = [
        {"device_id": did, **info}
        for did, info in store["bindings"].items()
        if info["user_email"] == email
    ]
    fingerprints = [
        {"fingerprint_hash": fp_hash, **info}
        for fp_hash, info in (store.get("fingerprints") or {}).items()
        if info["user_email"] == email
    ]
    requests = [r for r in store["unbind_requests"] if r["user_email"] == email]
    return {
        "email": email,
        "devices": mine,
        "fingerprints": fingerprints,
        "unbind_requests": sorted(requests, key=lambda r: r["created_at"], reverse=True),
    }


def request_unbind(email: str, device_id: str, reason: str = "") -> dict:
    email = (email or "").strip().lower()
    store = _load()
    binding = store["bindings"].get(device_id or "")
    if not binding or binding["user_email"] != email:
        raise ValueError("That device is not linked to your account.")
    if any(r["device_id"] == device_id and r["status"] == "pending" for r in store["unbind_requests"]):
        raise ValueError("An unbind request for this device is already pending.")
    req = {
        "id": f"ur-{int(time.time())}-{len(store['unbind_requests'])}",
        "user_email": email,
        "device_id": device_id,
        "reason": (reason or "")[:300],
        "status": "pending",
        "created_at": int(time.time()),
    }
    store["unbind_requests"].append(req)
    _audit(store, "unbind-requested", device_id, email, req["reason"])
    _save(store)
    return dict(req)


def request_unbind_by_other(requester_email: str, device_id: str, reason: str = "") -> dict:
    """A second account asks for a device bound to someone else to be
    unbound, so this account can use it. The request is recorded for
    the admin (who decides); nothing is unbound here, and no penalty
    lands on either account. Raises ValueError when the device is
    not bound to anyone, is already bound to the requester, or
    already has a pending request."""
    requester_email = (requester_email or "").strip().lower()
    store = _load()
    binding = store["bindings"].get(device_id or "")
    if not binding:
        raise ValueError("That device is not linked to any account.")
    if binding["user_email"] == requester_email:
        raise ValueError("That device is already linked to your account — use the normal unbind request.")
    if any(r["device_id"] == device_id and r["status"] == "pending" for r in store["unbind_requests"]):
        raise ValueError("An unbind request for this device is already pending.")
    req = {
        "id": f"ur-{int(time.time())}-{len(store['unbind_requests'])}",
        "user_email": binding["user_email"],
        "requested_by": requester_email,
        "device_id": device_id,
        "reason": (reason or "")[:300],
        "status": "pending",
        "created_at": int(time.time()),
    }
    store["unbind_requests"].append(req)
    _audit(store, "unbind-requested-by-other", device_id, requester_email, req["reason"])
    _save(store)
    return dict(req)


def admin_unbind(user_id: str) -> dict:
    """Unbind every device AND every fingerprint linked to a user.
    user_id is the email in local dev (the Supabase user id in
    production). Returns what was removed; raises ValueError when
    nothing was bound."""
    key = (user_id or "").strip().lower()
    store = _load()
    removed = [did for did, b in store["bindings"].items() if b["user_email"] == key]
    removed_fps = [fp for fp, b in (store.get("fingerprints") or {}).items()
                   if b["user_email"] == key]
    if not removed and not removed_fps:
        # Also accept a referral code as the identifier.
        from .referrals import _load as _load_referrals

        owner = _load_referrals()["codes"].get(key.upper())
        if owner:
            removed = [did for did, b in store["bindings"].items() if b["user_email"] == owner]
            removed_fps = [fp for fp, b in (store.get("fingerprints") or {}).items()
                           if b["user_email"] == owner]
            key = owner
    if not removed and not removed_fps:
        raise ValueError(f"No device is linked to {user_id}.")
    for did in removed:
        del store["bindings"][did]
        _audit(store, "unbind-admin", did, key, "Admin unbound the device.")
    for fp_hash in removed_fps:
        del store["fingerprints"][fp_hash]
        _audit(store, "fingerprint-unbind-admin", None, key,
               f"Admin unbound fingerprint {fp_hash[:16]}….")
    for req in store["unbind_requests"]:
        if req["user_email"] == key and req["status"] == "pending":
            req["status"] = "approved"
    _save(store)
    return {"user_email": key, "unbound_devices": removed,
            "unbound_fingerprints": removed_fps}


def admin_overview() -> dict:
    store = _load()
    return {
        "bindings": [
            {"device_id": did, **info} for did, info in store["bindings"].items()
        ],
        "fingerprints": [
            {"fingerprint_hash": fp_hash, **info}
            for fp_hash, info in (store.get("fingerprints") or {}).items()
        ],
        "pending_unbind_requests": [r for r in store["unbind_requests"] if r["status"] == "pending"],
        "all_unbind_requests": sorted(store["unbind_requests"], key=lambda r: r["created_at"], reverse=True),
        "audit_tail": (store.get("audit") or [])[-50:],
    }
