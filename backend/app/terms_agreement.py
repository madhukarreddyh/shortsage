"""Terms agreement record — when a user creates an account they must
tick the "I agree to the Terms of Service and Privacy Policy" box.
The frontend enforces the tick; the backend enforces it again (422
without it) and records the agreement here, server-side, so the
fact that the user agreed — and when — is provable later.

Stored in ``backend/data/terms_agreements.json`` (email -> record),
the same pattern as recovery_pins.json. No password or token is ever
stored here, only the email, the agreement time, and the policy
version (the date of the terms the user agreed to).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_TERMS_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
AGREEMENTS_FILE = DATA_DIR / "terms_agreements.json"

# Date of the Terms + Privacy Policy the user agreed to.
TERMS_VERSION = "2026-11-22"


def _load() -> dict:
    try:
        data = json.loads(AGREEMENTS_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def record_agreement(email: str) -> dict:
    """Record that this email agreed to the current terms, now."""
    email = (email or "").strip().lower()
    if not email:
        raise ValueError("Email is required to record the agreement.")
    agreements = _load()
    record = {
        "email": email,
        "agreed_at": datetime.now(timezone.utc).isoformat(),
        "terms_version": TERMS_VERSION,
    }
    agreements[email] = record
    AGREEMENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = AGREEMENTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(agreements, indent=2))
    os.replace(tmp, AGREEMENTS_FILE)
    return record


def has_agreed(email: str) -> bool:
    return (email or "").strip().lower() in _load()
