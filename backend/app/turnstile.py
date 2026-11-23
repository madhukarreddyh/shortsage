"""Cloudflare Turnstile bot protection for ShortSage.

Turnstile is the bot check on login, register and forgot-password.
The token is verified SERVER-SIDE ONLY (POST to Cloudflare's
siteverify endpoint with the secret key) — nothing the frontend
sends is ever trusted on its own.

Keys come from, in priority order:
  (1) env vars CLOUDFLARE_TURNSTILE_SITE_KEY /
      CLOUDFLARE_TURNSTILE_SECRET_KEY,
  (2) the admin-saved keys in backend/data/turnstile_site.json
      (key "turnstile_site_key") and
      backend/data/turnstile_secret.json (0600, key
      "turnstile_secret_key"), saved from /handrika/security.

Until BOTH keys are set, configured() is False and there is NO bot
check at all — login/register work exactly as before. A bot check
is never faked: an unconfigured app says so honestly on the admin
page and renders no widget.

Fail closed when configured: a bad token, a missing token, or a
network failure talking to siteverify all return False, and the
auth endpoints answer 422. verify_token() never raises.

The siteverify URL is overridable with TURNSTILE_SITEVERIFY_URL
(default: Cloudflare's documented endpoint) so tests can point it
at a local mock — the test suite never calls Cloudflare for real.
"""
import json
import os

DATA_DIR = os.environ.get("SHORTSAGE_TURNSTILE_DATA_DIR") or os.path.join(os.path.dirname(__file__), "..", "data")
SITE_KEY_FILE = os.path.join(DATA_DIR, "turnstile_site.json")
SECRET_KEY_FILE = os.path.join(DATA_DIR, "turnstile_secret.json")
SETTINGS_FILE = os.path.join(DATA_DIR, "turnstile_settings.json")
DEFAULT_SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"

# Cloudflare's documented test keys (public, for tests only):
# site key 1x00000000000000000000AA + secret
# 1x0000000000000000000000000000000AA always pass verification.
TEST_SITE_KEY = "1x00000000000000000000AA"


def _siteverify_url() -> str:
    return (os.getenv("TURNSTILE_SITEVERIFY_URL") or "").strip() or DEFAULT_SITEVERIFY_URL


def get_site_key() -> str | None:
    """Read the Turnstile site key: env first, else the admin-saved
    file. The site key is public by design — it is returned by the
    public /api/auth/turnstile/site-key endpoint. Returns None when
    not configured."""
    key = (os.getenv("CLOUDFLARE_TURNSTILE_SITE_KEY") or "").strip()
    if key:
        return key
    try:
        with open(SITE_KEY_FILE, encoding="utf-8") as f:
            data = json.load(f)
        key = str(data.get("turnstile_site_key") or "").strip()
        return key or None
    except (OSError, ValueError, AttributeError):
        return None


def set_site_key(key: str) -> None:
    """Store the Turnstile site key. Raises ValueError for an empty
    key. The file is NOT 0600 — the site key is public by design."""
    clean = (key or "").strip()
    if not clean:
        raise ValueError("Site key cannot be empty.")
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = SITE_KEY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"turnstile_site_key": clean}, f)
    os.replace(tmp, SITE_KEY_FILE)


def get_secret_key() -> str | None:
    """Read the Turnstile secret key: env first, else the 0600
    secret file. Returns None when not configured. Never logged or
    returned by any API — this is a read helper only."""
    key = (os.getenv("CLOUDFLARE_TURNSTILE_SECRET_KEY") or "").strip()
    if key:
        return key
    try:
        with open(SECRET_KEY_FILE, encoding="utf-8") as f:
            data = json.load(f)
        key = str(data.get("turnstile_secret_key") or "").strip()
        return key or None
    except (OSError, ValueError, AttributeError):
        return None


def set_secret_key(key: str) -> None:
    """Store the Turnstile secret key in the 0600 secret file.
    Raises ValueError for an empty key."""
    clean = (key or "").strip()
    if not clean:
        raise ValueError("Secret key cannot be empty.")
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = SECRET_KEY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"turnstile_secret_key": clean}, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, SECRET_KEY_FILE)


def configured() -> bool:
    """True only when BOTH the site key and the secret are present.
    Until then there is no bot check anywhere."""
    return bool(get_site_key()) and bool(get_secret_key())


def is_enabled() -> bool:
    """Admin on/off switch for the bot check (saved from
    /handrika/security). Defaults to True when never set, so saving
    both keys turns the check on — the admin flips it off to pause
    the check without deleting the keys."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return bool(data.get("enabled", True))
    except (OSError, ValueError, AttributeError):
        return True


def set_enabled(enabled: bool) -> None:
    """Store the admin on/off switch. Atomic write, like the keys."""
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"enabled": bool(enabled)}, f)
    os.replace(tmp, SETTINGS_FILE)


def active() -> bool:
    """True only when the keys are configured AND the admin switch
    is on. This is the only condition under which the bot check runs."""
    return configured() and is_enabled()


def _httpx_client():
    """httpx client that honours the VM's egress proxy (direct egress
    fails here) and the proxy's CA bundle. Mirrors
    supabase_auth._client(): trust_env=False because httpx crashes
    parsing this VM's NO_PROXY list (bracketed IPv6 entries). The
    egress proxy times out on loopback, so when the siteverify URL
    points at localhost (the test mock) no proxy is used."""
    import httpx
    from urllib.parse import urlparse

    host = (urlparse(_siteverify_url()).hostname or "").lower()
    proxy = None
    if host not in ("127.0.0.1", "localhost", "::1"):
        proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    verify = os.getenv("SSL_CERT_FILE") or True
    return httpx.Client(timeout=httpx.Timeout(10.0), trust_env=False, proxy=proxy, verify=verify)


def verify_token(token: str | None, remoteip: str | None = None) -> bool:
    """Verify a Turnstile token against Cloudflare's siteverify
    endpoint. Returns True ONLY when the response JSON has
    success=true. Never raises: a missing/empty token, a missing
    secret, a bad token, a non-JSON response, or any network failure
    all return False (fail closed when configured)."""
    if not token or not isinstance(token, str) or not token.strip():
        return False
    secret = get_secret_key()
    if not secret:
        return False
    payload = {"secret": secret, "response": token.strip()}
    if remoteip:
        payload["remoteip"] = remoteip
    try:
        with _httpx_client() as client:
            resp = client.post(_siteverify_url(), data=payload)
        if resp.status_code != 200:
            return False
        data = resp.json()
    except Exception:  # noqa: BLE001 — any failure verifies as False
        return False
    return isinstance(data, dict) and data.get("success") is True
