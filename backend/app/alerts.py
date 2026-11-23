"""Out-of-band webhook alerts for ShortSage (Phase 7A).

When something serious happens — a payment fails — the admin
should hear about it OUTSIDE the app, not
just in the in-app notification inbox. This module POSTs a small
JSON payload to one admin-configured webhook URL (a Slack/Discord/
generic webhook receiver, or any URL that accepts a JSON POST).

What is built here (webhook only): no phone/SMS, no email paging —
those are still not built, as stated in docs/ARCHITECTURE.md.

Payload shape (every event, nothing secret in it):
    {
      "app": "ShortSage",
      "event": "payment_failed" | "test",
      "summary": "<short human-readable sentence>",
      "timestamp": "<ISO 8601 UTC>",
      ... event-specific fields (see fire() call sites)
    }
No secrets, no card data, no raw gateway payloads, no tokens, no
buyer email — only the order id / plan / gateway needed to find the
payment in the admin panel.

Secret-storage pattern (same as turnstile.py / custom_ai.py): the
webhook URL lives in a 0600 file under backend/data/
(alerts_webhook_secret.json, key "webhook_url") and is NEVER
returned by any API — GET only reports configured/enabled plus a
host-only hint. The on/off switch lives in alerts_settings.json
(key "enabled", defaults to True when never set, so saving a URL
turns alerts on).

Delivery never breaks the triggering flow: fire() hands the POST
to a daemon thread and returns immediately; every exception is
caught and logged. The admin Test action (send_test) is the only
synchronous send — it returns the honest delivery status.
"""
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from pydantic import BaseModel

logger = logging.getLogger("shortsage.alerts")

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_ALERTS_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
SECRET_FILE = DATA_DIR / "alerts_webhook_secret.json"
SETTINGS_FILE = DATA_DIR / "alerts_settings.json"

APP_NAME = "ShortSage"
TIMEOUT_SECONDS = 5.0


class AlertsUpdate(BaseModel):
    """Fields an admin may PATCH. All optional. An empty webhook_url
    clears the stored URL (alerts stop until a new one is saved)."""
    webhook_url: str | None = None
    enabled: bool | None = None


class AlertsNotConfigured(Exception):
    """The webhook URL is not set (or alerts are switched off)."""


def _validate_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean:
        raise ValueError("Webhook URL cannot be empty.")
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Webhook URL must be an http(s) URL with a host.")
    return clean


def get_webhook_url() -> str | None:
    """Read the admin-saved webhook URL. Returns None when not
    configured. Never logged or returned by any API — read helper
    only (same rule as turnstile.get_secret_key)."""
    try:
        with open(SECRET_FILE, encoding="utf-8") as f:
            data = json.load(f)
        url = str(data.get("webhook_url") or "").strip()
        return url or None
    except (OSError, ValueError, AttributeError):
        return None


def set_webhook_url(url: str) -> None:
    """Store the webhook URL in the 0600 secret file. Raises
    ValueError for an empty or non-http(s) URL."""
    clean = _validate_url(url)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SECRET_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"webhook_url": clean}, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, SECRET_FILE)


def clear_webhook_url() -> None:
    """Forget the stored webhook URL. Alerts stop until a new URL
    is saved. Missing file is not an error."""
    try:
        os.unlink(SECRET_FILE)
    except FileNotFoundError:
        pass
    except OSError:
        logger.exception("Could not clear the alerts webhook URL file.")


def is_enabled() -> bool:
    """Admin on/off switch. Defaults to True when never set, so
    saving a URL turns alerts on — the admin flips it off to pause
    alerts without deleting the URL."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return bool(data.get("enabled", True))
    except (OSError, ValueError, AttributeError):
        return True


def set_enabled(enabled: bool) -> None:
    """Store the admin on/off switch. Atomic write, like the keys."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"enabled": bool(enabled)}, f)
    os.replace(tmp, SETTINGS_FILE)


def configured() -> bool:
    """True only when a webhook URL is stored."""
    return get_webhook_url() is not None


def active() -> bool:
    """True only when a URL is stored AND the admin switch is on.
    This is the only condition under which an alert is sent."""
    return configured() and is_enabled()


def url_hint() -> str | None:
    """Host-only hint for the admin GET (e.g. "hooks.slack.com").
    The full URL is never returned — the host lets the admin confirm
    WHICH receiver is configured without leaking the path/token."""
    url = get_webhook_url()
    if not url:
        return None
    host = urlparse(url).hostname or ""
    return host or None


def status() -> dict:
    """What the admin GET returns: booleans + host hint only."""
    return {"configured": configured(), "enabled": is_enabled(), "url_hint": url_hint()}


def build_payload(event: str, summary: str, extra: dict | None = None) -> dict:
    """The exact payload sent for every event. No secrets, no card
    data, no raw gateway payloads, no tokens, no buyer email."""
    payload: dict = {
        "app": APP_NAME,
        "event": event,
        "summary": summary,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    if extra:
        payload.update({k: v for k, v in extra.items() if v is not None})
    return payload


def _httpx_client(url: str):
    """httpx client that honours the VM's egress proxy (direct egress
    fails here) and the proxy's CA bundle. Mirrors turnstile:
    trust_env=False because httpx crashes parsing this VM's NO_PROXY
    list (bracketed IPv6 entries). The egress proxy times out on
    loopback, so when the URL points at localhost (a local receiver
    or the test fake) no proxy is used."""
    import httpx

    host = (urlparse(url).hostname or "").lower()
    proxy = None
    if host not in ("127.0.0.1", "localhost", "::1"):
        proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    verify = os.getenv("SSL_CERT_FILE") or True
    return httpx.Client(timeout=httpx.Timeout(TIMEOUT_SECONDS), trust_env=False, proxy=proxy, verify=verify)


def _post(url: str, payload: dict) -> tuple[bool, int | None, str]:
    """One synchronous POST. Returns (delivered, http_status, detail).
    Never raises — every failure is a (False, None, reason) tuple."""
    try:
        with _httpx_client(url) as client:
            resp = client.post(url, json=payload)
        if resp.status_code in (200, 201, 202, 204):
            return True, resp.status_code, f"Delivered (HTTP {resp.status_code})."
        return False, resp.status_code, f"Receiver answered HTTP {resp.status_code}."
    except Exception as e:  # noqa: BLE001 — delivery must never raise
        return False, None, f"Delivery failed: {type(e).__name__}: {e}"


def _fire_sync(event: str, summary: str, extra: dict | None = None) -> dict:
    """Synchronous send used by the background thread. Returns the
    outcome dict and logs it; never raises."""
    url = get_webhook_url()
    if not url:
        return {"fired": False, "reason": "unconfigured"}
    payload = build_payload(event, summary, extra)
    delivered, status_code, detail = _post(url, payload)
    if delivered:
        logger.info("Alert %s delivered to webhook (HTTP %s).", event, status_code)
    else:
        logger.warning("Alert %s NOT delivered: %s", event, detail)
    return {"fired": delivered, "status": status_code, "detail": detail}


def fire(event: str, summary: str, extra: dict | None = None) -> dict:
    """Fire an alert WITHOUT blocking the caller: the POST runs on a
    daemon thread with a short timeout. Never raises, never blocks
    the triggering flow (payment handling). Returns
    {"fired": False, "reason": "unconfigured"|"disabled"} at once
    when there is nothing to send, else {"fired": True, "queued":
    True} — the thread logs the real delivery outcome."""
    if not configured():
        return {"fired": False, "reason": "unconfigured"}
    if not is_enabled():
        return {"fired": False, "reason": "disabled"}
    thread = threading.Thread(target=_fire_sync, args=(event, summary, extra), daemon=True)
    thread.start()
    return {"fired": True, "queued": True}


def send_test() -> dict:
    """Synchronous test ping for the admin Test button. Raises
    AlertsNotConfigured when no URL is stored or alerts are switched
    off. Otherwise returns {"delivered": bool, "status": int|None,
    "detail": str} — the honest delivery status, never faked."""
    if not configured():
        raise AlertsNotConfigured("No webhook URL is configured — save one first.")
    if not is_enabled():
        raise AlertsNotConfigured("Webhook alerts are switched off — turn them on first.")
    url = get_webhook_url()
    assert url is not None  # configured() just checked it
    payload = build_payload("test", "ShortSage webhook test — if you see this, alerts are working.")
    delivered, status_code, detail = _post(url, payload)
    return {"delivered": delivered, "status": status_code, "detail": detail}
