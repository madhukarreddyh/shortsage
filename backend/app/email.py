"""Email verification via SMTP (ShortSage).

Config (env, see .env.example):
  SMTP_HOST, SMTP_PORT (default 587), SMTP_USER, SMTP_PASSWORD,
  SMTP_FROM, SMTP_USE_TLS (default true), APP_URL / NEXT_PUBLIC_APP_URL.
Admin may view/edit host/port/user/from/use_tls via GET/PATCH /api/admin/smtp.
The password is env-first (SMTP_PASSWORD); if env has none, the admin may
set it through the admin form and it is kept in a 0600 gitignored secret
file (backend/data/smtp_secret.json). It is NEVER echoed back by any API,
never logged, and never appears in the admin settings file.

Tokens are HMAC-signed (email + expiry, 24h), stored in-memory and in
backend/data/verification_tokens.json so local-dev restarts keep them.
In production the token is only ever sent by email, never in an API
response. When SMTP is not configured the endpoint returns 501 honestly
and the token is written to the server log only (local-dev aid).
"""
import hashlib
import hmac
import json
import logging
import os
import smtplib
import time
import uuid
from email.message import EmailMessage
from pathlib import Path

logger = logging.getLogger("shortsage.email")

# None-aware env form (never `Path(os.environ.get("X", "")) or fallback`
# — Path("") is truthy, so that form silently resolves DATA_DIR to CWD
# and the server reads/writes ./verification_tokens.json instead of data/).
_DATA_DIR_ENV = os.environ.get("SHORTSAGE_EMAIL_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
TOKENS_PATH = DATA_DIR / "verification_tokens.json"
SETTINGS_PATH = DATA_DIR / "admin_settings.json"
SECRET_PATH = DATA_DIR / "smtp_secret.json"

TOKEN_TTL_SECONDS = 24 * 3600


def _secret() -> str:
    return os.getenv("EMAIL_TOKEN_SECRET") or os.getenv("JWT_SECRET") or "dev-only-email-secret-change-me"


def _settings_file() -> dict:
    if SETTINGS_PATH.exists():
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_settings(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, SETTINGS_PATH)


def _load_secret() -> dict:
    if SECRET_PATH.exists():
        try:
            with open(SECRET_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_secret(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SECRET_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, SECRET_PATH)
    try:
        os.chmod(SECRET_PATH, 0o600)
    except OSError:
        pass


def smtp_password() -> str:
    """SMTP password: env first, then the admin-set secret file. Never logged."""
    return os.getenv("SMTP_PASSWORD") or _load_secret().get("smtp_password") or ""


def smtp_settings() -> dict:
    """Host/port/from/use_tls/user — merged admin file over env. No password."""
    stored = _settings_file().get("smtp", {})
    user = stored.get("smtp_user") or os.getenv("SMTP_USER") or ""
    return {
        "smtp_host": stored.get("smtp_host") or os.getenv("SMTP_HOST") or "",
        "smtp_port": int(stored.get("smtp_port") or os.getenv("SMTP_PORT") or 587),
        "smtp_user": user,
        "smtp_from": stored.get("smtp_from") or os.getenv("SMTP_FROM") or os.getenv("SMTP_USER") or "",
        "smtp_use_tls": bool(stored.get("smtp_use_tls", os.getenv("SMTP_USE_TLS", "true").lower() in ("1", "true", "yes"))),
        "smtp_configured": bool((stored.get("smtp_host") or os.getenv("SMTP_HOST")) and user and smtp_password()),
    }


def update_smtp_settings(host: str | None, port: int | None, sender: str | None, use_tls: bool | None, smtp_user: str | None = None, smtp_password_value: str | None = None) -> dict:
    """Admin-editable SMTP settings. The password goes to a 0600 secret
    file (never the settings file, never echoed back). Empty password = keep
    the existing one."""
    data = _settings_file()
    smtp = data.get("smtp", {})
    if host is not None:
        smtp["smtp_host"] = host
    if port is not None:
        smtp["smtp_port"] = port
    if sender is not None:
        smtp["smtp_from"] = sender
    if use_tls is not None:
        smtp["smtp_use_tls"] = use_tls
    if smtp_user is not None:
        smtp["smtp_user"] = smtp_user
    if smtp_password_value:
        secret = _load_secret()
        secret["smtp_password"] = smtp_password_value
        _save_secret(secret)
    data["smtp"] = smtp
    _save_settings(data)
    return smtp_settings()


def smtp_configured() -> bool:
    return smtp_settings()["smtp_configured"]


def _load_tokens() -> dict:
    if TOKENS_PATH.exists():
        try:
            with open(TOKENS_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_tokens(tokens: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = TOKENS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(tokens, f, indent=2)
    os.replace(tmp, TOKENS_PATH)


def create_verification_token(email: str) -> str:
    """Create a signed, time-limited (24h) verification token for an email."""
    email = email.strip().lower()
    expires = int(time.time()) + TOKEN_TTL_SECONDS
    nonce = uuid.uuid4().hex[:16]
    payload = f"{email}|{expires}|{nonce}"
    sig = hmac.new(_secret().encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    token = f"{payload}|{sig}"
    tokens = _load_tokens()
    tokens[token] = {"email": email, "expires": expires, "used": False, "created_at": int(time.time())}
    _save_tokens(tokens)
    return token


def verify_token(token: str) -> tuple[str | None, str]:
    """Return (email, message). Marks the token used on success."""
    tokens = _load_tokens()
    record = tokens.get(token)
    if record is None:
        return None, "Invalid verification link."
    if record.get("used"):
        return None, "This verification link was already used."
    if int(time.time()) > int(record["expires"]):
        return None, "This verification link has expired (24 hours). Request a new one."
    email = record["email"]
    payload, _, sig = token.rpartition("|")
    expected = hmac.new(_secret().encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expected):
        return None, "Invalid verification link."
    record["used"] = True
    _save_tokens(tokens)
    return email, "Email verified."


def app_url() -> str:
    return os.getenv("APP_URL") or os.getenv("NEXT_PUBLIC_APP_URL") or "http://localhost:3000"


def send_email(to: str, subject: str, text_body: str, html_body: str | None = None) -> None:
    """Generic one-off email (used by the notifications system for
    release / refund / payment / terms / beta mail). Raises on
    failure; callers record the outcome honestly and never let a
    failed email break the in-app notification. SMTP must be
    configured (host + user + password) or this raises ValueError."""
    settings = smtp_settings()
    if not settings["smtp_configured"]:
        raise ValueError("SMTP is not configured.")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings["smtp_from"]
    msg["To"] = to
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    host, port = settings["smtp_host"], settings["smtp_port"]
    user, password = settings["smtp_user"], smtp_password()
    if settings["smtp_use_tls"]:
        server = smtplib.SMTP(host, port, timeout=30)
        server.starttls()
    else:
        server = smtplib.SMTP_SSL(host, port, timeout=30) if port == 465 else smtplib.SMTP(host, port, timeout=30)
    try:
        server.login(user, password)
        server.send_message(msg)
    finally:
        # quit() after a failed login raises SMTPServerDisconnected
        # ("please run connect() first") and would MASK the real error
        # (e.g. Gmail closing the connection on a bad password), so a
        # failed quit must never replace the original exception.
        try:
            server.quit()
        except Exception:
            pass


def send_workspace_invite_email(email: str, workspace_name: str, inviter_email: str,
                                role: str, accept_url: str, expires_at) -> None:
    """Invite email for a team workspace (Phase 7, spec §6.2). Sent
    via send_email() — same SMTP settings as the verification and
    reset emails. No provider names, no emojis. Raises on failure;
    the caller records the outcome honestly and never lets a failed
    email break the invite creation (201 with email_sent: false)."""
    from datetime import datetime as _dt

    if isinstance(expires_at, str):
        try:
            parsed = _dt.fromisoformat(expires_at.replace("Z", "+00:00"))
            expiry_date = parsed.strftime("%d %B %Y")
        except ValueError:
            expiry_date = str(expires_at)
    elif expires_at is not None:
        expiry_date = str(expires_at)
    else:
        expiry_date = ""
    subject = f"You are invited to join {workspace_name} on ShortSage"
    text_body = (
        f"{inviter_email} invited you to join the workspace "
        f'"{workspace_name}" on ShortSage as {role}.\n\n'
        "Use this link to accept. The link works once and expires on "
        f"{expiry_date}.\n\n"
        f"{accept_url}\n\n"
        "If you do not have a ShortSage account yet, create one first "
        "with this same email address, then use the link. If you were "
        "not expecting this invite, ignore this email.\n"
    )
    html_body = (
        f"<html><body><p>{inviter_email} invited you to join the workspace "
        f'"{workspace_name}" on ShortSage as {role}.</p>'
        f"<p>Use this link to accept. The link works once and expires on {expiry_date}.</p>"
        f'<p><a href="{accept_url}">Accept the invite</a></p>'
        "<p>If you do not have a ShortSage account yet, create one first "
        "with this same email address, then use the link. If you were "
        "not expecting this invite, ignore this email.</p></body></html>"
    )
    send_email(email, subject, text_body, html_body)


def send_verification_email(email: str, token: str) -> None:
    """Send the verification email via SMTP. Raises on failure."""
    settings = smtp_settings()
    verify_url = f"{app_url().rstrip('/')}/verify-email?token={token}"
    msg = EmailMessage()
    msg["Subject"] = "Verify your ShortSage email"
    msg["From"] = settings["smtp_from"]
    msg["To"] = email
    msg.set_content(
        "Welcome to ShortSage!\n\n"
        "Please verify your email address by opening this link (valid for 24 hours):\n"
        f"{verify_url}\n\n"
        "If you did not create a ShortSage account, you can ignore this email.\n"
    )
    msg.add_alternative(
        f"""<html><body><p>Welcome to ShortSage!</p>
        <p>Please verify your email address by clicking the link below (valid for 24 hours):</p>
        <p><a href="{verify_url}">Verify my email</a></p>
        <p>If you did not create a ShortSage account, you can ignore this email.</p>
        </body></html>""",
        subtype="html",
    )
    host, port = settings["smtp_host"], settings["smtp_port"]
    user, password = settings["smtp_user"], smtp_password()
    if settings["smtp_use_tls"]:
        server = smtplib.SMTP(host, port, timeout=30)
        server.starttls()
    else:
        server = smtplib.SMTP_SSL(host, port, timeout=30) if port == 465 else smtplib.SMTP(host, port, timeout=30)
    try:
        server.login(user, password)
        server.send_message(msg)
    finally:
        # A failed quit() must never mask the real send/login error
        # (SMTPServerDisconnected "please run connect() first").
        try:
            server.quit()
        except Exception:
            pass


def send_reset_code_email(email: str, code: str) -> None:
    """Send the 6-digit password-reset code via SMTP. Raises on failure.
    The code travels only by email — never in an API response or log."""
    settings = smtp_settings()
    msg = EmailMessage()
    msg["Subject"] = "Your ShortSage password reset code"
    msg["From"] = settings["smtp_from"]
    msg["To"] = email
    msg.set_content(
        "You asked to reset your ShortSage password.\n\n"
        f"Your 6-digit code is: {code}\n\n"
        "Enter this code on the forgot-password page. It expires in 10 minutes, "
        "works once, and stops working after 5 wrong attempts.\n\n"
        "If you did not ask for this, you can ignore this email — your password has not changed.\n"
    )
    msg.add_alternative(
        f"""<html><body><p>You asked to reset your ShortSage password.</p>
        <p>Your 6-digit code is: <strong style="font-size:20px;letter-spacing:4px">{code}</strong></p>
        <p>It expires in 10 minutes, works once, and stops working after 5 wrong attempts.</p>
        <p>If you did not ask for this, you can ignore this email — your password has not changed.</p>
        </body></html>""",
        subtype="html",
    )
    host, port = settings["smtp_host"], settings["smtp_port"]
    user, password = settings["smtp_user"], smtp_password()
    if settings["smtp_use_tls"]:
        server = smtplib.SMTP(host, port, timeout=30)
        server.starttls()
    else:
        server = smtplib.SMTP_SSL(host, port, timeout=30) if port == 465 else smtplib.SMTP(host, port, timeout=30)
    try:
        server.login(user, password)
        server.send_message(msg)
    finally:
        # A failed quit() must never mask the real send/login error
        # (SMTPServerDisconnected "please run connect() first").
        try:
            server.quit()
        except Exception:
            pass


def send_verification(email: str) -> tuple[bool, str]:
    """Create a token and send it. Returns (sent, message)."""
    token = create_verification_token(email)
    if not smtp_configured():
        # Local-dev aid only: token goes to the server log, never the API response.
        logger.warning("SMTP not configured — verification token for %s (dev log only): %s", email, token)
        return False, "SMTP not configured"
    send_verification_email(email, token)
    return True, "Verification email sent."
