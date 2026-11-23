"""Admin login (email + password) for ShortSage — separate from the
user sign-in.

The admin panel lives at /handrika and used to take only the raw
ADMIN_TOKEN typed into a field on every page. The user asked for a
proper separate admin login page, so:

- The admin credential is ONE email + password, stored ONLY as a
  PBKDF2-HMAC-SHA256 hash with a per-credential random salt in
  ``backend/data/admin_credentials.json`` (gitignored, mode 0600).
  The plaintext password is NEVER stored, logged or returned.
- ``POST /api/admin/login`` checks the password (constant-time
  compare; unknown email and wrong password give the same 401, so
  the endpoint never reveals whether an email is the admin email)
  and returns a signed session token (HMAC-SHA256 over
  ``email.expiry`` with a secret derived from ADMIN_TOKEN, valid
  24 hours). The frontend keeps it in sessionStorage
  (``shortsage-admin``) and sends it as X-Admin-Token.
- ``require_admin`` (main.py) accepts the session token OR the raw
  ADMIN_TOKEN — the old token field keeps working.
- 5 wrong attempts per email lock logins for 10 minutes (429), the
  same shape as the recovery-PIN lockout.

Setup: the credential is created once by the operator with
``backend/scripts/set_admin.py`` (reads email + password from stdin,
hashes, writes the file). There is no API that sets the admin
password — a password-setting endpoint would put plaintext passwords
in request logs.

Deploy bootstrap: on hosts without a persistent disk (Render Free),
the file cannot be shipped in the repo (gitignored) and vanishes on
restart. When the file is missing and the environment variable
``SHORTSAGE_ADMIN_CREDENTIALS_JSON`` holds the same JSON record
(email + salt + password_hash), ``_load()`` writes it to the data
dir first (mode 0600) and then loads it. The variable is re-read
after every restart, so the credential survives redeploys. The
plaintext password is never in the variable — only the hash + salt.
"""
import base64
import hashlib
import hmac as hmac_mod
import json
import os
import re
import time
from pathlib import Path

DATA_DIR = Path(os.getenv("SHORTSAGE_ADMIN_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
CREDENTIALS_PATH = DATA_DIR / "admin_credentials.json"
CREDENTIALS_ENV_VAR = "SHORTSAGE_ADMIN_CREDENTIALS_JSON"

SESSION_TTL_SEC = 24 * 3600
MAX_ATTEMPTS = 5
LOCK_SECONDS = 600

_attempts: dict[str, dict] = {}


def _secret() -> bytes | None:
    token = os.getenv("ADMIN_TOKEN")
    if not token:
        return None
    return hashlib.sha256(f"shortsage-admin-session:{token}".encode()).digest()


def _hash_password(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000).hex()


def _bootstrap_from_env() -> None:
    """Recreate the credential file from the env var when it is
    missing (diskless deploys). Writes hash + salt only, never a
    plaintext password. No-op when the file already exists or the
    variable is unset/invalid."""
    if CREDENTIALS_PATH.exists():
        return
    raw = os.getenv(CREDENTIALS_ENV_VAR)
    if not raw:
        return
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return
        if not (data.get("email") and data.get("salt") and data.get("password_hash")):
            return
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CREDENTIALS_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, CREDENTIALS_PATH)
        try:
            os.chmod(CREDENTIALS_PATH, 0o600)
        except OSError:
            pass
    except (ValueError, OSError):
        return


def _load() -> dict | None:
    _bootstrap_from_env()
    if not CREDENTIALS_PATH.exists():
        return None
    try:
        with open(CREDENTIALS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("email") and data.get("salt") and data.get("password_hash"):
            return data
    except (json.JSONDecodeError, OSError):
        return None
    return None


def set_admin_credential(email: str, password: str) -> dict:
    """Create/replace the admin credential. Validates the email and
    the strong-password policy (8+, capital/small/number/special, no
    3-in-a-row sequences). Writes ONLY the hash + salt. Returns the
    stored record without any password material."""
    email = (email or "").strip().lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise ValueError("Enter a valid email address.")
    from .auth_password import validate_password

    try:
        validate_password(password or "")
    except ValueError as e:
        raise ValueError(str(e)) from e
    salt = os.urandom(16)
    record = {
        "email": email,
        "salt": salt.hex(),
        "password_hash": _hash_password(password, salt),
        "created_at": int(time.time()),
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CREDENTIALS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2)
    os.replace(tmp, CREDENTIALS_PATH)
    try:
        os.chmod(CREDENTIALS_PATH, 0o600)
    except OSError:
        pass
    return {"email": email, "created_at": record["created_at"]}


def verify_admin_password(email: str, password: str) -> bool:
    """True only when the email matches the stored admin email AND the
    password matches. Same cost for unknown emails (dummy hash) so
    timing does not reveal whether the email exists."""
    email = (email or "").strip().lower()
    record = _load()
    if record is None:
        return False
    expected = record["password_hash"]
    salt = bytes.fromhex(record["salt"])
    given = _hash_password(password or "", salt)
    email_ok = hmac_mod.compare_digest(email, record["email"])
    hash_ok = hmac_mod.compare_digest(given, expected)
    return bool(email_ok and hash_ok)


def admin_configured() -> bool:
    return _load() is not None


def _locked(email: str) -> int:
    """Seconds remaining on the lock for this email, 0 when not locked."""
    rec = _attempts.get(email)
    if not rec:
        return 0
    if rec.get("fails", 0) >= MAX_ATTEMPTS:
        remaining = int(rec.get("locked_until", 0) - time.time())
        if remaining > 0:
            return remaining
        _attempts.pop(email, None)
    return 0


def login_attempt(email: str, password: str) -> tuple[bool, int, str]:
    """Check a login attempt. Returns (ok, retry_after_seconds,
    message). A wrong password counts toward the lockout; 5 wrong
    attempts lock the email for 10 minutes (429 in the API)."""
    email = (email or "").strip().lower()
    remaining = _locked(email)
    if remaining > 0:
        return False, remaining, f"Too many wrong attempts — try again in about {max(1, remaining // 60)} minute(s)."
    if verify_admin_password(email, password):
        _attempts.pop(email, None)
        return True, 0, "OK"
    rec = _attempts.setdefault(email, {"fails": 0, "locked_until": 0})
    rec["fails"] += 1
    if rec["fails"] >= MAX_ATTEMPTS:
        rec["locked_until"] = time.time() + LOCK_SECONDS
        return False, LOCK_SECONDS, "Too many wrong attempts — try again in about 10 minutes."
    return False, 0, "Email or password is wrong."


def create_admin_session(email: str) -> dict | None:
    """Signed session token for the admin email. None when the server
    cannot sign (ADMIN_TOKEN unset)."""
    secret = _secret()
    if secret is None:
        return None
    email = (email or "").strip().lower()
    expiry = int(time.time()) + SESSION_TTL_SEC
    payload = f"{email}.{expiry}".encode()
    sig = hmac_mod.new(secret, payload, hashlib.sha256).hexdigest()
    token = base64.urlsafe_b64encode(payload).decode().rstrip("=") + "." + sig
    return {"token": token, "email": email, "expires_in": SESSION_TTL_SEC}


def verify_admin_session(token: str | None) -> str | None:
    """Return the admin email for a valid, unexpired session token, or
    None. The token is HMAC-signed, so it cannot be forged without
    ADMIN_TOKEN, and it expires after 24 hours."""
    secret = _secret()
    if not token or secret is None:
        return None
    try:
        b64, sig = token.rsplit(".", 1)
        payload = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4))
        expected = hmac_mod.new(secret, payload, hashlib.sha256).hexdigest()
        if not hmac_mod.compare_digest(sig, expected):
            return None
        email, expiry = payload.decode().rsplit(".", 1)
        if int(expiry) < int(time.time()):
            return None
        return email
    except (ValueError, TypeError, UnicodeDecodeError):
        return None
