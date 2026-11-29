"""Payments for ShortSage (Phase 6 — server-only, test/sandbox mode).

Eight gateways: Razorpay, Cashfree, Paytm, PayU, Stripe, Easybuzz,
PayPal, PhonePe. Every rule that matters runs on the server:

- The AMOUNT is computed server-side from plans.json (monthly price
  or the yearly total with the admin-configurable discount) in the
  user's country currency (INR for India, USD otherwise). The client
  never sends an amount, a price, or a plan it can afford — it only
  picks a gateway + plan + billing, and the server re-derives
  everything.
- An order is created server-side against the gateway's SANDBOX
  API (test mode only — no real charges). Gateway keys live in
  gitignored 0600 secret files (or env vars) and are added/edited
  ONLY from the admin panel; no GET ever returns them.
- A plan is activated ONLY after a verified webhook: the gateway's
  signature is checked server-side (HMAC per gateway), the amount
  is re-checked against the stored order, and activation is
  idempotent — a replayed webhook cannot activate (or charge)
  twice.
- Without keys configured, the order endpoint answers 501 honestly
  and never pretends a payment succeeded. No real gateway keys
  exist yet — the user adds them from the admin panel after
  deployment (his order 2026-11-22).

Gateway notes (sandbox):
- Razorpay: POST /v1/orders (Basic auth key_id:secret), amount in
  paise. Webhook: X-Razorpay-Signature = HMAC-SHA256(raw body,
  webhook secret).
- Cashfree: POST /pg/orders (x-client-id / x-client-secret,
  x-api-version 2023-08-01), amount as a decimal. Webhook:
  x-webhook-signature = HMAC-SHA256(timestamp + raw body, secret).
- Paytm: POST /theia/api/v1/initiateTransaction (checksum-signed
  body, staging). Webhook (callback): CHECKSUMHASH verified with
  the merchant key (SHA256 + AES-128-CBC, per Paytm's algorithm).
- PayU: no server order API — the server creates the order record
  and a signed checkout hash (SHA512); the browser posts the form
  to PayU. Webhook (surl/furl post-back): reverse SHA512 hash
  verified with the salt.
- Stripe: POST /v1/payment_intents (Basic auth secret key),
  amount in cents. Webhook: Stripe-Signature
  t=<ts>,v1=<HMAC-SHA256(ts + "." + raw body, webhook secret)>.
- Easybuzz: POST /payment/initiateLink (form; SHA512 hash
  key|txnid|amount|productinfo|firstname|email|udf1..udf10|salt —
  the same format as PayU, per Easebuzz's official kit), returns
  an access key; the user pays at {base}/pay/<access key>.
  Webhook (surl/furl post-back): reverse SHA512 hash verified
  with the salt, same as PayU. Refund: POST
  /transaction/v1/refund on the dashboard host (hash
  key|txnid|amount|refund_amount|email|phone|salt).
- PayPal: OAuth2 client credentials (POST /v1/oauth2/token),
  POST /v2/checkout/orders (intent CAPTURE), the buyer approves
  at the returned link, then the server captures with POST
  /v2/checkout/orders/{id}/capture. Webhook: POST
  /v1/notifications/verify-webhook-signature (needs the webhook
  id, saved as an optional field). Refund: POST
  /v2/payments/captures/{id}/refund. Sandbox base
  api-m.sandbox.paypal.com.
- PhonePe: POST /pg/v1/pay (base64 JSON payload + X-VERIFY
  SHA256(base64 + path + salt key) + "###" + salt index), the
  user pays at the returned redirect URL. Status:
  GET /pg/v1/status/{merchantId}/{txnId}. Callback: X-VERIFY
  over the base64 response + salt key. Refund:
  POST /pg/v1/refund (same base64 + X-VERIFY signing). UAT base
  api-preprod.phonepe.com/apis/pg-sandbox.

Gateway fallback: the admin sets a priority order (stored
server-side). Order creation tries the gateway the user picked
first; when it is not configured, rejects the order, or fails
with a network/server error, the server automatically tries the
next CONFIGURED gateway in priority order and the response names
the gateway actually used (gateway_used / fallback_used). A
refund NEVER falls back across gateways — it always goes through
the gateway that took the payment, using the same keys as
collections (the same-keys rule holds for all eight gateways).

For tests, each gateway's base URL is overridable with
PAYMENTS_<GATEWAY>_BASE_URL (tests point it at a local mock —
never a real gateway). The webhook tests sign payloads with the
test secrets saved via the admin endpoint.
"""
import base64
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import country as country_mod
from . import offers as offers_mod
from . import referrals as referrals_mod
from . import subscriptions as subscriptions_mod
from .plans import get_plan

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_PAYMENTS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
ORDERS_PATH = DATA_DIR / "payments.json"
AUDIT_PATH = DATA_DIR / "payments_audit.log"

# Payment orders must be paid within this long of creation. A webhook
# for an older order is refused — the user creates a fresh order.
# (Gateway-side tokens may expire sooner; this is the server's own
# ceiling, and it is what the expiry test enforces.)
ORDER_TTL_HOURS = 24

_LOCK = threading.RLock()

GATEWAYS = {
    "razorpay": {"name": "Razorpay", "currencies": ["INR", "USD"], "sandbox_url": "https://api.razorpay.com/v1"},
    "cashfree": {"name": "Cashfree", "currencies": ["INR"], "sandbox_url": "https://sandbox.cashfree.com/pg"},
    "paytm": {"name": "Paytm", "currencies": ["INR"], "sandbox_url": "https://securegw-stage.paytm.in"},
    "payu": {"name": "PayU", "currencies": ["INR"], "sandbox_url": "https://test.payu.in"},
    "stripe": {"name": "Stripe", "currencies": ["INR", "USD"], "sandbox_url": "https://api.stripe.com/v1"},
    "easybuzz": {"name": "Easybuzz", "currencies": ["INR"], "sandbox_url": "https://testpay.easebuzz.in"},
    "paypal": {"name": "PayPal", "currencies": ["INR", "USD"], "sandbox_url": "https://api-m.sandbox.paypal.com"},
    "phonepe": {"name": "PhonePe", "currencies": ["INR"], "sandbox_url": "https://api-preprod.phonepe.com/apis/pg-sandbox"},
}

# Required key fields per gateway (env var names in brackets).
GATEWAY_KEY_FIELDS = {
    "razorpay": [("key_id", "RAZORPAY_KEY_ID"), ("key_secret", "RAZORPAY_KEY_SECRET")],
    "cashfree": [("app_id", "CASHFREE_APP_ID"), ("secret_key", "CASHFREE_SECRET_KEY")],
    "paytm": [("mid", "PAYTM_MID"), ("merchant_key", "PAYTM_MERCHANT_KEY")],
    "payu": [("key", "PAYU_KEY"), ("salt", "PAYU_SALT")],
    "stripe": [("publishable_key", "STRIPE_PUBLISHABLE_KEY"), ("secret_key", "STRIPE_SECRET_KEY")],
    "easybuzz": [("key", "EASEBUZZ_KEY"), ("salt", "EASEBUZZ_SALT")],
    "paypal": [("client_id", "PAYPAL_CLIENT_ID"), ("client_secret", "PAYPAL_CLIENT_SECRET")],
    "phonepe": [("merchant_id", "PHONEPE_MERCHANT_ID"), ("salt_key", "PHONEPE_SALT_KEY"),
                ("salt_index", "PHONEPE_SALT_INDEX")],
}
# Optional extra fields (never required, never returned).
GATEWAY_OPTIONAL_FIELDS = {
    "razorpay": ["webhook_secret"],
    "cashfree": [],
    "paytm": ["website_name"],
    "payu": [],
    "stripe": ["webhook_secret"],
    "easybuzz": [],
    "paypal": ["webhook_id"],
    "phonepe": [],
}

# Default gateway priority for fallback (admin-editable, stored
# server-side). Razorpay first because it is the most-used Indian
# gateway; PayPal last because its flow needs the extra capture
# step after the buyer approves.
DEFAULT_GATEWAY_PRIORITY = ["razorpay", "payu", "easybuzz", "cashfree",
                            "phonepe", "paytm", "stripe", "paypal"]
PRIORITY_PATH = DATA_DIR / "gateway_priority.json"


def get_gateway_priority() -> list[str]:
    """Admin-set gateway priority order (fallback order). Falls back
    to the default when no valid order is stored."""
    try:
        data = json.loads(PRIORITY_PATH.read_text(encoding="utf-8"))
        order = data.get("order") if isinstance(data, dict) else None
        if isinstance(order, list) and sorted(order) == sorted(GATEWAYS):
            return list(order)
    except (OSError, ValueError):
        pass
    return list(DEFAULT_GATEWAY_PRIORITY)


def set_gateway_priority(order: list[str]) -> list[str]:
    """Save the admin's gateway priority. Must list every gateway
    exactly once — a partial or unknown list is a 422, never a
    silent partial order. Returns the saved order."""
    if not isinstance(order, list) or sorted(order) != sorted(GATEWAYS):
        raise ValueError(
            "Gateway priority must list every gateway exactly once: "
            + ", ".join(sorted(GATEWAYS)) + ".")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PRIORITY_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"order": list(order), "updated_at": _now_iso()}, f)
    os.replace(tmp, PRIORITY_PATH)
    _audit("priority_updated", None, None,
           "Gateway fallback priority set to: " + " > ".join(order) + ".")
    return list(order)


GATEWAY_SETTINGS_PATH = DATA_DIR / "gateway_settings.json"


def get_gateway_settings() -> dict:
    """Per-gateway admin settings ({gateway: {"enabled": bool}}).
    A gateway is enabled unless the admin explicitly switched it
    off — missing entries default to enabled, so old installs and
    fresh deploys behave exactly as before."""
    try:
        data = json.loads(GATEWAY_SETTINGS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def gateway_enabled(gateway: str) -> bool:
    """True unless the admin explicitly disabled this gateway."""
    entry = get_gateway_settings().get(gateway)
    if isinstance(entry, dict):
        return entry.get("enabled", True) is not False
    return True


def set_gateway_enabled(gateway: str, enabled: bool) -> dict:
    """Enable/disable a gateway (admin only). A disabled gateway is
    never offered at checkout and never takes an order, even when
    its keys are saved — the admin can switch one off without
    deleting its keys, and switch it back on without re-pasting
    them. Stored 0600, audit-logged. Returns {gateway, enabled}."""
    if gateway not in GATEWAYS:
        raise ValueError(f"Unknown gateway: {gateway}.")
    settings = get_gateway_settings()
    settings[gateway] = {"enabled": bool(enabled)}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = GATEWAY_SETTINGS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(settings, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, GATEWAY_SETTINGS_PATH)
    _audit("gateway_enabled" if enabled else "gateway_disabled", None, None,
           f"{GATEWAYS[gateway]['name']} {'enabled' if enabled else 'disabled'} by admin.")
    return {"gateway": gateway, "enabled": bool(enabled)}


class PaymentNotConfigured(Exception):
    """A gateway has no keys — the API answers 501 honestly."""


class PaymentError(Exception):
    """A gateway call failed or a payload did not verify."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _base_url(gateway: str) -> str:
    override = (os.getenv(f"PAYMENTS_{gateway.upper()}_BASE_URL") or "").strip()
    return override or GATEWAYS[gateway]["sandbox_url"]


def _httpx_client(base_url: str, timeout: float = 30.0):
    """Egress-proxy-aware client (mirrors turnstile._httpx_client):
    trust_env=False (httpx crashes parsing this VM's NO_PROXY list),
    proxy from HTTPS_PROXY except for loopback (the test mock)."""
    import httpx
    from urllib.parse import urlparse

    host = (urlparse(base_url).hostname or "").lower()
    proxy = None
    if host not in ("127.0.0.1", "localhost", "::1"):
        proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    verify = os.getenv("SSL_CERT_FILE") or True
    return httpx.Client(timeout=httpx.Timeout(timeout), trust_env=False, proxy=proxy, verify=verify)


# --- Gateway keys (0600 secret files, env first) ---------------------------

def _secret_path(gateway: str) -> Path:
    return DATA_DIR / f"payments_{gateway}_secret.json"


def get_gateway_keys(gateway: str) -> dict | None:
    """All key fields for a gateway (env first, else the 0600 secret
    file). Returns None when any required field is missing. This
    returns secrets — call it only from server-side code, never from
    an API response."""
    if gateway not in GATEWAYS:
        return None
    keys: dict[str, str] = {}
    for field, env_name in GATEWAY_KEY_FIELDS[gateway]:
        value = (os.getenv(env_name) or "").strip()
        if not value:
            try:
                with open(_secret_path(gateway), encoding="utf-8") as f:
                    value = str(json.load(f).get(field) or "").strip()
            except (OSError, ValueError, AttributeError):
                value = ""
        keys[field] = value
    for field in GATEWAY_OPTIONAL_FIELDS.get(gateway, []):
        value = (os.getenv(f"{gateway.upper()}_{field.upper()}") or "").strip()
        if not value:
            try:
                with open(_secret_path(gateway), encoding="utf-8") as f:
                    value = str(json.load(f).get(field) or "").strip()
            except (OSError, ValueError, AttributeError):
                value = ""
        if value:
            keys[field] = value
    if any(not keys.get(field) for field, _ in GATEWAY_KEY_FIELDS[gateway]):
        return None
    return keys


def gateway_configured(gateway: str) -> bool:
    return get_gateway_keys(gateway) is not None


def set_gateway_keys(gateway: str, patch: dict) -> dict:
    """Save gateway keys from the admin panel. Unknown fields and
    unknown gateways raise ValueError. Only given fields update;
    the file is 0600. Returns {gateway, configured} — never values."""
    if gateway not in GATEWAYS:
        raise ValueError(f"Unknown gateway: {gateway}.")
    allowed = {f for f, _ in GATEWAY_KEY_FIELDS[gateway]} | set(GATEWAY_OPTIONAL_FIELDS.get(gateway, []))
    unknown = sorted(set(patch) - allowed)
    if unknown:
        raise ValueError(f"Unknown key field(s) for {gateway}: {', '.join(unknown)}.")
    current: dict = {}
    try:
        with open(_secret_path(gateway), encoding="utf-8") as f:
            current = json.load(f) or {}
    except (OSError, ValueError):
        current = {}
    for field, value in patch.items():
        clean = str(value or "").strip()
        if clean:
            current[field] = clean
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _secret_path(gateway).with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(current, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, _secret_path(gateway))
    # Audit-logged (field names only — a key value is never written
    # to any log). Before this, saving gateway keys left no trace.
    _audit("gateway_keys_saved", None, None,
           f"{GATEWAYS[gateway]['name']} keys updated (fields: {', '.join(sorted(patch))}).")
    return {"gateway": gateway, "configured": gateway_configured(gateway)}


def list_gateways() -> list[dict]:
    """Public metadata: name, supported currencies, configured or
    not, enabled or not. Never any key material. Listed in the
    admin's priority (fallback) order, so the upgrade page shows
    them that way."""
    return [
        {"gateway": gw, "name": GATEWAYS[gw]["name"], "currencies": list(GATEWAYS[gw]["currencies"]),
         "configured": gateway_configured(gw), "enabled": gateway_enabled(gw)}
        for gw in get_gateway_priority()
    ]


# --- Gateway balances (admin only, server-side) ---------------------------
# Which gateways actually expose a merchant balance API was verified
# against each gateway's own docs (2026-11-23). Only two do, using
# the keys this app already stores:
# - Stripe: GET /v1/balance (Basic auth secret key). Response:
#   {"available": [{"amount": 666670, "currency": "usd"}], "pending": [...]}
#   — amount is in the currency's minor unit.
# - PayPal: GET /v1/reporting/balances (OAuth2 client-credentials
#   token; needs the reporting/balances/read scope). Response:
#   {"balances": [{"currency": "USD", "total_balance": {"value": "1.00",
#   "currency_code": "USD"}, "available_balance": {...},
#   "withheld_balance": {...}}]} — value is a decimal string.
# The other six have NO merchant balance API on the payment-gateway
# product with the keys this app stores, so they are reported
# honestly as "not_supported" and NEVER show a number:
# - Razorpay: only RazorpayX GET /v1/banking_balances exists, and
#   that is a separate RazorpayX current-account product, not the
#   PG keys.
# - Cashfree PG: the PG API has settlements and Easy Split vendor
#   balances only — no merchant balance.
# - Paytm: the fetchBalance APIs return a CUSTOMER's wallet/postpaid
#   balance and need a transaction token — not a merchant balance.
# - PayU: check_balance is a customer's Sodexo wallet; the Payouts
#   getAccountDetail API belongs to a separate Payouts product with
#   a different merchant id.
# - Easybuzz: no PG balance API (Neo connected-banking is separate).
# - PhonePe: PG v1/v2 expose pay/status/refund only.
NOT_SUPPORTED_BALANCE_NOTE = "this gateway does not provide a balance API — check its dashboard"

BALANCE_SUPPORTED_GATEWAYS = {"stripe", "paypal"}

# Balance reads are read-only and fast: 10s timeout, no retries.
_BALANCE_TIMEOUT = 10.0


def _balance_error_text(gateway_name: str, r) -> str:
    """The gateway's own error message for a failed balance call
    (never a made-up number)."""
    msg = ""
    try:
        data = r.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = str(err.get("message") or "")
        if not msg:
            msg = str(data.get("message") or data.get("name") or "")
    if not msg:
        msg = (r.text or "").strip()[:200]
    if msg:
        return f"{gateway_name} refused the balance request ({r.status_code}): {msg}"
    return f"{gateway_name} refused the balance request ({r.status_code})."


def _stripe_balance(base: str, keys: dict) -> tuple[float, str]:
    """Stripe GET /v1/balance. Returns (balance_major, currency).
    The available balance is used; pending is only the fallback
    when nothing is available yet. Raises PaymentError with the
    gateway's own message on any failure."""
    with _httpx_client(base, timeout=_BALANCE_TIMEOUT) as client:
        r = client.get(f"{base.rstrip('/')}/balance", auth=(keys["secret_key"], ""))
    if r.status_code not in (200, 201):
        raise PaymentError(_balance_error_text("Stripe", r))
    try:
        data = r.json()
    except ValueError as e:
        raise PaymentError("Stripe returned a balance that is not valid JSON.") from e
    entries = data.get("available") or data.get("pending") or []
    if not isinstance(entries, list) or not entries:
        raise PaymentError("Stripe returned no balance entries.")
    first = entries[0] if isinstance(entries[0], dict) else {}
    try:
        amount_minor = int(first.get("amount"))
    except (TypeError, ValueError) as e:
        raise PaymentError("Stripe returned a balance without an amount.") from e
    currency = str(first.get("currency") or "").upper()
    if not currency:
        raise PaymentError("Stripe returned a balance without a currency.")
    return round(amount_minor / 100, 2), currency


def _paypal_balance(base: str, keys: dict) -> tuple[float, str]:
    """PayPal GET /v1/reporting/balances (OAuth2 token, same
    client-credentials flow as order creation). Returns
    (balance_major, currency) from the available balance, falling
    back to the total balance. A 403 here means the REST app lacks
    the reporting/balances/read scope — reported as an error with
    PayPal's own message, never as a number."""
    token = _paypal_access_token(base, keys)
    with _httpx_client(base, timeout=_BALANCE_TIMEOUT) as client:
        r = client.get(f"{base.rstrip('/')}/v1/reporting/balances",
                       headers={"Authorization": f"Bearer {token}",
                                "Content-Type": "application/json"})
    if r.status_code not in (200, 201):
        raise PaymentError(_balance_error_text("PayPal", r))
    try:
        data = r.json()
    except ValueError as e:
        raise PaymentError("PayPal returned balances that are not valid JSON.") from e
    balances = data.get("balances") or []
    if not isinstance(balances, list) or not balances:
        raise PaymentError("PayPal returned no balances.")
    first = balances[0] if isinstance(balances[0], dict) else {}
    money = first.get("available_balance") or first.get("total_balance") or {}
    if not isinstance(money, dict):
        raise PaymentError("PayPal returned a balance without an amount.")
    try:
        value = float(money.get("value"))
    except (TypeError, ValueError) as e:
        raise PaymentError("PayPal returned a balance without an amount.") from e
    currency = str(first.get("currency") or money.get("currency_code") or "").upper()
    if not currency:
        raise PaymentError("PayPal returned a balance without a currency.")
    return round(value, 2), currency


def get_gateway_balances() -> list[dict]:
    """Real balance per gateway (admin only, server-side). One row
    per gateway in the admin's priority order:
    {gateway, name, status, balance, currency, note} where status is
    "ok" (real balance + currency exactly as the gateway returned
    it), "not_supported" (no balance API exists for this gateway),
    "not_configured" (no keys saved), or "error" (the call failed,
    with the gateway's own message). balance/currency are null for
    every non-ok status — a gateway with no balance API or a failed
    call NEVER shows a number, not even 0."""
    results: list[dict] = []
    for gw in get_gateway_priority():
        name = GATEWAYS[gw]["name"]
        keys = get_gateway_keys(gw)
        if keys is None:
            results.append({"gateway": gw, "name": name, "status": "not_configured",
                            "balance": None, "currency": None,
                            "note": "No keys saved for this gateway yet — add them in /handrika/payments."})
            continue
        if gw not in BALANCE_SUPPORTED_GATEWAYS:
            results.append({"gateway": gw, "name": name, "status": "not_supported",
                            "balance": None, "currency": None,
                            "note": NOT_SUPPORTED_BALANCE_NOTE})
            continue
        try:
            base = _base_url(gw)
            if gw == "stripe":
                balance, currency = _stripe_balance(base, keys)
            else:
                balance, currency = _paypal_balance(base, keys)
        except PaymentError as e:
            results.append({"gateway": gw, "name": name, "status": "error",
                            "balance": None, "currency": None, "note": str(e)})
            continue
        except Exception as e:  # noqa: BLE001 — network/parse failures are an honest error, never a number
            results.append({"gateway": gw, "name": name, "status": "error",
                            "balance": None, "currency": None,
                            "note": f"{name} balance request failed: {e}"})
            continue
        results.append({"gateway": gw, "name": name, "status": "ok",
                        "balance": balance, "currency": currency, "note": None})
    return results


# --- Amounts (server-side only) --------------------------------------------

def currency_for_user(email: str) -> str:
    """INR for India, USD otherwise (country lock). Unknown country
    defaults to INR (India-first product)."""
    rec = country_mod.get_country(email)
    country = (rec or {}).get("country") if isinstance(rec, dict) else None
    if not country:
        return "INR"
    return country_mod.currency_for_country(str(country))


def amount_for(plan_slug: str, billing: str, currency: str) -> tuple[int, float]:
    """(amount_minor, amount_major) for a plan + billing in a
    currency, from plans.json. Prices are stored in MINOR units
    (paise / cents) and read directly — no unit conversion here.
    Yearly uses the plan's STORED yearly total when present, else
    monthly x 12 x (1 - the plan's auto yearly discount). Raises
    ValueError for an unknown plan, a disabled plan, a contact plan
    (no price — Business), a free plan, disabled yearly, or an
    unsupported currency."""
    plan = get_plan(plan_slug)
    if plan is None:
        raise ValueError(f"Unknown plan: {plan_slug}.")
    if not plan.is_active:
        raise ValueError("This plan is disabled. Please choose another plan.")
    if plan.pricing_mode == "contact":
        raise ValueError("The Business plan is custom-priced — please contact us for a quote.")
    billing = (billing or "monthly").strip().lower()
    if billing not in ("monthly", "yearly"):
        raise ValueError("Billing must be 'monthly' or 'yearly'.")
    if billing == "yearly" and not plan.yearly_enabled:
        raise ValueError(f"The {plan.name} plan has no yearly billing.")
    currency = (currency or "INR").strip().upper()
    if currency not in ("INR", "USD"):
        raise ValueError(f"Unsupported currency: {currency}.")
    monthly_minor = plan.price_monthly_inr_paise if currency == "INR" else plan.price_monthly_usd_cents
    if billing == "monthly":
        minor = monthly_minor
    else:
        total_minor = plan.price_yearly_total_inr_paise if currency == "INR" else plan.price_yearly_total_usd_cents
        if total_minor is not None:
            minor = int(total_minor)
        elif monthly_minor is not None:
            minor = int(round(monthly_minor * 12 * (1 - plan.yearly_discount_pct / 100)))
        else:
            minor = None
    if minor is None or minor <= 0:
        raise ValueError(f"The {plan.name} plan is free — no payment needed.")
    return int(minor), round(int(minor) / 100, 2)


# --- Order store -------------------------------------------------------------

def _empty_store() -> dict:
    return {"orders": {}, "processed_events": {}}


def _audit(event: str, order_id: str | None, email: str | None, detail: str) -> None:
    """Append one payment event to the server-side audit log
    (JSONL, one line per event). Every payment event is logged:
    order created/failed, webhook received/verified/rejected,
    signature results, amount checks, activation, duplicates,
    expiry refusals, refunds. The admin reads it via
    GET /api/admin/payments/audit. Never raises — a logging failure
    must not break a payment."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        line = json.dumps({
            "ts": int(time.time()),
            "at": _now_iso(),
            "event": event,
            "order_id": order_id,
            "email": email,
            "detail": detail[:500],
        })
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def list_audit(limit: int = 100) -> list[dict]:
    """Audit events, newest first (admin only)."""
    try:
        lines = AUDIT_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    out.sort(key=lambda e: e.get("ts", 0), reverse=True)
    return out[: max(1, min(limit, 500))]


def _load_orders() -> dict:
    if ORDERS_PATH.exists():
        try:
            with open(ORDERS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("orders"), dict):
                # Older files predate the processed-event store.
                data.setdefault("processed_events", {})
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return _empty_store()


def _save_orders(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = ORDERS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, ORDERS_PATH)


def get_order(order_id: str) -> dict | None:
    with _LOCK:
        order = _load_orders()["orders"].get(order_id)
        return json.loads(json.dumps(order)) if order else None


def get_order_by_gateway_ref(gateway: str, gateway_order_id: str) -> dict | None:
    with _LOCK:
        for order in _load_orders()["orders"].values():
            if order.get("gateway") == gateway and order.get("gateway_order_id") == gateway_order_id:
                return json.loads(json.dumps(order))
        return None


def get_order_for_user(order_id: str, email: str) -> dict | None:
    order = get_order(order_id)
    if order and order.get("email") == (email or "").strip().lower():
        return order
    return None


def list_orders(limit: int = 100) -> list[dict]:
    with _LOCK:
        orders = sorted(_load_orders()["orders"].values(),
                        key=lambda o: o.get("created_at") or "", reverse=True)
        return [json.loads(json.dumps(o)) for o in orders[: max(1, min(limit, 500))]]


def _store_order(order: dict) -> dict:
    with _LOCK:
        store = _load_orders()
        store["orders"][order["order_id"]] = order
        _save_orders(store)
        return json.loads(json.dumps(order))

# --- Order creation (server-side, sandbox) ---------------------------------

def create_order(gateway: str, email: str, plan_slug: str, billing: str,
                 idempotency_key: str | None = None, phone: str | None = None) -> dict:
    """Create a payment order: amount from plans.json, currency from
    the user's country, gateway order from the sandbox API. The
    client sends ONLY a plan_slug + gateway (+ an optional
    Idempotency-Key header and an optional phone number, which
    Easybuzz requires and which is never used for pricing) — any
    amount, price, currency or discount in the request is ignored:
    there is no such field on the request schema, and the amount
    below comes only from the server. Raises PaymentNotConfigured
    (API -> 501) when the gateway has no keys, ValueError (API ->
    422) for a bad plan/billing/currency. The order is stored as
    pending BEFORE the user is sent to any gateway. A repeated call
    with the same idempotency key returns the SAME pending order
    instead of creating a second one (double-submit safety).
    Returns {order, checkout} — checkout holds only PUBLIC data
    (publishable keys, session ids, signed hashes), never a secret.
    For fallback behaviour see create_order_with_fallback()."""
    email = (email or "").strip().lower()
    if gateway not in GATEWAYS:
        raise ValueError(f"Unknown gateway: {gateway}.")
    plan = get_plan(plan_slug)
    if plan is None:
        raise ValueError(f"Unknown plan: {plan_slug}.")
    if not plan.is_active:
        raise ValueError("This plan is disabled. Please choose another plan.")
    billing = (billing or "monthly").strip().lower()
    currency = currency_for_user(email)
    if currency not in GATEWAYS[gateway]["currencies"]:
        raise ValueError(
            f"{GATEWAYS[gateway]['name']} only accepts {', '.join(GATEWAYS[gateway]['currencies'])} — "
            f"your billing currency is {currency}. Pick another gateway."
        )
    # The amount is priced BEFORE the keys check: a free plan needs
    # no payment at all, so it is a 422 even when the gateway has no
    # keys configured — the user must never be told to "configure a
    # gateway" for something that costs nothing.
    amount_minor, amount_major = amount_for(plan_slug, billing, currency)
    # Launch offer (server-side only): a FIRST yearly purchase gets
    # the admin-set discount — the first year costs the yearly total
    # minus months_free x the monthly price (months_free comes from
    # the offer record, default 1), or the yearly total less the
    # admin-set percent for a percent-off offer. The gateway is
    # charged the DISCOUNTED amount, and the order records the offer
    # so the summary and the webhook amount check both see the same
    # number. There is NO fixed 9x multiplier: with per-currency
    # yearly totals the first-year price differs by currency
    # (Studio Pro INR: 23,988 − 2,500 = 21,488; USD: 300 − 30 = 270).
    offer_info: dict | None = None
    # Flash sale first: when a live flash sale covers this plan +
    # billing it REPLACES the launch offer (no stacking — one offer
    # per order, recorded on the order so the webhook amount check
    # sees the same number the buyer paid). Otherwise the launch
    # offer applies exactly as before.
    flash = _flash_sale_offer(plan_slug, billing)
    if flash is not None:
        base_minor, base_major = amount_minor, amount_major
        percent = float(flash["percent"])
        amount_major = round(base_major * (1 - percent / 100), 2)
        amount_minor = int(round(amount_major * 100))
        offer_info = {
            "id": flash["offer"]["id"],
            "name": flash["offer"]["name"],
            "kind": "flash_sale",
            "months_free": None,
            "percent": percent,
            "base_amount_minor": base_minor,
            "base_amount_major": base_major,
            "discount_minor": base_minor - amount_minor,
            "discount_major": round(base_major - amount_major, 2),
        }
    else:
        applied = _first_yearly_offer(email, plan, billing, currency)
        if applied is not None:
            base_minor, base_major = amount_minor, amount_major
            monthly_major = applied["monthly_major"]
            if applied["kind"] == "first_yearly_percent_off":
                percent = float(applied["percent"])
                amount_major = round(base_major * (1 - percent / 100), 2)
            else:
                months_free = int(applied["months_free"])
                amount_major = round(base_major - months_free * monthly_major, 2)
            amount_minor = int(round(amount_major * 100))
            offer_info = {
                "id": applied["offer"]["id"],
                "name": applied["offer"]["name"],
                "kind": applied["kind"],
                "months_free": applied.get("months_free"),
                "percent": applied.get("percent"),
                "base_amount_minor": base_minor,
                "base_amount_major": base_major,
                "discount_minor": base_minor - amount_minor,
                "discount_major": round(base_major - amount_major, 2),
            }
    # Double-submit: the same key + user + gateway + plan + billing
    # returns the still-pending order instead of a second one.
    key = (idempotency_key or "").strip() or None
    if key:
        with _LOCK:
            for existing in _load_orders()["orders"].values():
                if (existing.get("idempotency_key") == key
                        and existing.get("email") == email
                        and existing.get("gateway") == gateway
                        and existing.get("plan_slug") == plan_slug
                        and existing.get("billing") == billing
                        and existing.get("status") == "created"):
                    _audit("order_duplicate_suppressed", existing["order_id"], email,
                           f"Idempotency-Key {key[:12]}… replayed — returned the pending order.")
                    return {"order": _public_order(existing), "checkout": existing.get("checkout") or {}}
    keys = get_gateway_keys(gateway)
    if keys is None:
        raise PaymentNotConfigured(
            f"{GATEWAYS[gateway]['name']} is not configured yet — the admin needs to add its keys in /handrika/payments."
        )
    order_id = f"ord_{uuid.uuid4().hex[:16]}"
    now = _now_iso()
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    expires_at = (_dt.now(_tz.utc) + _td(hours=ORDER_TTL_HOURS)).isoformat().replace("+00:00", "Z")
    order: dict = {
        "order_id": order_id,
        "gateway": gateway,
        "gateway_order_id": None,
        "email": email,
        "plan_slug": plan_slug,
        "billing": billing,
        "amount_minor": amount_minor,
        "amount_major": amount_major,
        "currency": currency,
        "offer": offer_info,
        "status": "created",
        "created_at": now,
        "expires_at": expires_at,
        "paid_at": None,
        "gateway_payment_id": None,
        "idempotency_key": key,
        "phone": (phone or "").strip(),
        "refund": None,
    }
    checkout: dict = {}
    base = _base_url(gateway)
    try:
        if gateway == "razorpay":
            order["gateway_order_id"], checkout = _razorpay_create(base, keys, order_id, amount_minor, currency)
        elif gateway == "cashfree":
            order["gateway_order_id"], checkout = _cashfree_create(base, keys, order_id, amount_major, currency)
        elif gateway == "paytm":
            order["gateway_order_id"], checkout = _paytm_create(base, keys, order_id, amount_major, currency, email)
        elif gateway == "payu":
            order["gateway_order_id"], checkout = _payu_create(keys, order_id, amount_major, currency, email, plan)
        elif gateway == "stripe":
            order["gateway_order_id"], checkout = _stripe_create(base, keys, order_id, amount_minor, currency, plan_slug, billing)
        elif gateway == "easybuzz":
            order["gateway_order_id"], checkout = _easybuzz_create(
                base, keys, order_id, amount_major, currency, email, plan, phone)
        elif gateway == "paypal":
            order["gateway_order_id"], checkout = _paypal_create(
                base, keys, order_id, amount_major, currency, plan)
        elif gateway == "phonepe":
            order["gateway_order_id"], checkout = _phonepe_create(
                base, keys, order_id, amount_minor, currency, email, phone)
    except PaymentError:
        raise
    except Exception as e:  # noqa: BLE001 — gateway HTTP errors become a plain 502
        raise PaymentError(f"{GATEWAYS[gateway]['name']} order creation failed: {e}") from e
    order["checkout"] = checkout
    _store_order(order)
    offer_note = "."
    if offer_info:
        if offer_info.get("kind") == "flash_sale":
            offer_note = (f" — flash sale '{offer_info['id']}': {offer_info.get('percent')}% off, "
                          f"base {offer_info['base_amount_minor']}.")
        elif offer_info.get("kind") == "first_yearly_percent_off":
            offer_note = (f" — launch offer '{offer_info['id']}': {offer_info.get('percent')}% off, "
                          f"base {offer_info['base_amount_minor']}.")
        else:
            months = int(offer_info.get("months_free") or 1)
            offer_note = (f" — launch offer '{offer_info['id']}': first {months} month(s) free, "
                          f"base {offer_info['base_amount_minor']}.")
    _audit("order_created", order_id, email,
           f"{GATEWAYS[gateway]['name']} {plan_slug}/{billing} "
           f"{amount_minor} {currency} (server-priced; expires {expires_at})"
           + offer_note)
    return {"order": _public_order(order), "checkout": checkout}


def _find_pending_by_idempotency(key: str, email: str, plan_slug: str, billing: str) -> dict | None:
    """A still-pending order with the same idempotency key + user +
    plan + billing, whatever gateway it was created on. Used by the
    fallback wrapper so a double-submit never creates a second
    order on a different gateway after a fallback."""
    with _LOCK:
        for existing in _load_orders()["orders"].values():
            if (existing.get("idempotency_key") == key
                    and existing.get("email") == email
                    and existing.get("plan_slug") == plan_slug
                    and existing.get("billing") == billing
                    and existing.get("status") == "created"):
                return json.loads(json.dumps(existing))
    return None


def create_order_with_fallback(requested_gateway: str, email: str, plan_slug: str, billing: str,
                               idempotency_key: str | None = None,
                               phone: str | None = None) -> dict:
    """Create a payment order with gateway fallback. The gateway the
    user picked is tried first; when it is not configured, does not
    accept the user's currency, needs a phone number the user did
    not give, or fails with a network/server error, the server
    automatically tries the next CONFIGURED gateway in the admin's
    priority order. The response ALWAYS names the gateway actually
    used (gateway_used) and whether a fallback happened
    (fallback_used), plus every attempt — a switch is never silent.
    A bad plan/billing is a hard 422 (retrying another gateway
    cannot fix it). When nothing is configured the answer is a
    PaymentNotConfigured (API -> 501); when every configured
    gateway failed it is a PaymentError (API -> 502) listing what
    each one said. Refunds are NOT part of fallback — they always
    go through the gateway that took the payment."""
    email = (email or "").strip().lower()
    if requested_gateway not in GATEWAYS:
        raise ValueError(f"Unknown gateway: {requested_gateway}.")
    # Hard validation first: a bad plan/billing/amount aborts
    # before any gateway is tried.
    plan = get_plan(plan_slug)
    if plan is None:
        raise ValueError(f"Unknown plan: {plan_slug}.")
    if not plan.is_active:
        raise ValueError("This plan is disabled. Please choose another plan.")
    if plan.pricing_mode == "contact":
        raise ValueError("This plan is sold by talking to us — please use the contact form instead of checkout.")
    amount_for(plan_slug, billing, currency_for_user(email))
    key = (idempotency_key or "").strip() or None
    if key:
        existing = _find_pending_by_idempotency(key, email, plan_slug, billing)
        if existing is not None:
            _audit("order_duplicate_suppressed", existing["order_id"], email,
                   f"Idempotency-Key {key[:12]}… replayed — returned the pending order "
                   f"on {GATEWAYS[existing['gateway']]['name']}.")
            return {"order": _public_order(existing), "checkout": existing.get("checkout") or {},
                    "gateway_used": existing["gateway"], "requested_gateway": requested_gateway,
                    "fallback_used": existing["gateway"] != requested_gateway,
                    "attempts": [{"gateway": existing["gateway"], "ok": True,
                                  "detail": "existing pending order"}]}
    currency = currency_for_user(email)
    candidates = [requested_gateway] + [g for g in get_gateway_priority() if g != requested_gateway]
    attempts: list[dict] = []
    for candidate in candidates:
        if currency not in GATEWAYS[candidate]["currencies"]:
            attempts.append({"gateway": candidate, "ok": False,
                             "detail": f"{GATEWAYS[candidate]['name']} does not accept {currency}."})
            continue
        if not gateway_enabled(candidate):
            attempts.append({"gateway": candidate, "ok": False,
                             "detail": f"{GATEWAYS[candidate]['name']} is disabled by the admin."})
            continue
        if not gateway_configured(candidate):
            attempts.append({"gateway": candidate, "ok": False,
                             "detail": f"{GATEWAYS[candidate]['name']} is not configured."})
            continue
        try:
            result = create_order(candidate, email, plan_slug, billing,
                                  idempotency_key=key, phone=phone)
        except PaymentNotConfigured as e:
            attempts.append({"gateway": candidate, "ok": False, "detail": str(e)})
            continue
        except PaymentError as e:
            attempts.append({"gateway": candidate, "ok": False, "detail": str(e)})
            continue
        except ValueError as e:
            # Only a currency mismatch is a skip reason; any other
            # bad input aborts the whole checkout.
            if "only accepts" in str(e):
                attempts.append({"gateway": candidate, "ok": False, "detail": str(e)})
                continue
            raise
        attempts.append({"gateway": candidate, "ok": True, "detail": "ok"})
        used = candidate != requested_gateway
        if used:
            failed = "; ".join(f"{GATEWAYS[a['gateway']]['name']}: {a['detail']}"
                               for a in attempts if not a["ok"])
            _audit("order_fallback", result["order"]["order_id"], email,
                   f"Requested {GATEWAYS[requested_gateway]['name']} failed ({failed}) — "
                   f"order created on {GATEWAYS[candidate]['name']} instead.")
        return {"order": result["order"], "checkout": result["checkout"],
                "gateway_used": candidate, "requested_gateway": requested_gateway,
                "fallback_used": used, "attempts": attempts}
    if not any(gateway_configured(g) and gateway_enabled(g) for g in GATEWAYS):
        raise PaymentNotConfigured(
            "No payment gateway is enabled and configured yet — the admin needs to enable a gateway and add its keys in /handrika/payments.")
    summary = "; ".join(f"{GATEWAYS[a['gateway']]['name']}: {a['detail']}" for a in attempts)
    _audit("order_fallback_failed", None, email,
           f"All configured gateways failed for {plan_slug}/{billing}: {summary}")
    raise PaymentError(f"All configured gateways failed — {summary} Please try again later.")


def _has_paid_yearly_order(email: str) -> bool:
    """True when the user has already PAID for a yearly order. (A
    pending order does not count — an unpaid order is not a
    purchase.) Read from the orders store directly."""
    email = (email or "").strip().lower()
    for order in _load_orders()["orders"].values():
        if (order.get("email") == email
                and (order.get("billing") or "").lower() == "yearly"
                and order.get("status") == "paid"):
            return True
    return False


def _flash_sale_offer(plan_slug: str, billing: str) -> dict | None:
    """The live flash sale covering this plan + billing, or None.
    Server-side only: the sale's percent comes from the offer
    record, never from the client. A flash sale REPLACES the launch
    offer for a purchase it covers (no stacking) — see create_order."""
    sale = offers_mod.flash_sale_for(plan_slug, billing)
    if sale is None:
        return None
    percent = sale.get("percent")
    if percent is None:
        return None
    return {"offer": sale, "kind": "flash_sale", "percent": float(percent)}


def _first_yearly_offer(email: str, plan, billing: str, currency: str) -> dict | None:
    """The launch offer as it applies to this order, or None. The
    offer is server-side only: it applies when (a) the billing is
    yearly, (b) a first-yearly offer is active, and (c) the user has
    never had a yearly purchase — no yearly subscription (current or
    in history) and no paid yearly order. The discount comes from
    the offer record (months_free, default 1, or percent for a
    percent-off offer) — never a hardcoded multiplier. Returns the
    offer + the monthly price in the order currency."""
    if (billing or "").strip().lower() != "yearly":
        return None
    offer = offers_mod.active_offer("first_yearly_month_free") or offers_mod.active_offer("first_yearly_percent_off")
    if offer is None:
        return None
    if subscriptions_mod.has_had_yearly(email):
        return None
    if _has_paid_yearly_order(email):
        return None
    monthly_minor = plan.price_monthly_inr_paise if currency == "INR" else plan.price_monthly_usd_cents
    if monthly_minor is None:
        return None
    monthly_major = float(monthly_minor) / 100
    if monthly_major <= 0:
        return None
    kind = str(offer.get("kind") or "first_yearly_month_free")
    months_free = int(offer.get("months_free") or 1) if kind == "first_yearly_month_free" else None
    percent = float(offer["percent"]) if kind == "first_yearly_percent_off" and offer.get("percent") is not None else None
    return {"offer": offer, "kind": kind, "months_free": months_free,
            "percent": percent, "monthly_major": monthly_major}


def _public_order(order: dict) -> dict:
    """Order as the user/admin may see it (no checkout secrets, no
    stored phone number)."""
    return {k: v for k, v in order.items() if k not in ("checkout", "phone")}


def _razorpay_create(base: str, keys: dict, order_id: str, amount_minor: int, currency: str) -> tuple[str, dict]:
    with _httpx_client(base) as client:
        r = client.post(f"{base.rstrip('/')}/orders",
                        auth=(keys["key_id"], keys["key_secret"]),
                        json={"amount": amount_minor, "currency": currency, "receipt": order_id})
    if r.status_code not in (200, 201):
        raise PaymentError(f"Razorpay refused the order ({r.status_code}): {(r.text or '')[:200]}")
    data = r.json()
    gid = str(data.get("id") or "")
    if not gid:
        raise PaymentError("Razorpay returned no order id.")
    checkout = {"key_id": keys["key_id"], "order_id": gid, "amount": amount_minor, "currency": currency,
                "name": "ShortSage", "description": f"ShortSage plan payment ({order_id})"}
    return gid, checkout


def _cashfree_create(base: str, keys: dict, order_id: str, amount_major: float, currency: str) -> tuple[str, dict]:
    headers = {"x-client-id": keys["app_id"], "x-client-secret": keys["secret_key"],
               "x-api-version": "2023-08-01", "Content-Type": "application/json"}
    with _httpx_client(base) as client:
        r = client.post(f"{base.rstrip('/')}/orders", headers=headers,
                        json={"order_id": order_id, "order_amount": amount_major, "order_currency": currency})
    if r.status_code not in (200, 201):
        raise PaymentError(f"Cashfree refused the order ({r.status_code}): {(r.text or '')[:200]}")
    data = r.json()
    session_id = str(data.get("payment_session_id") or "")
    if not session_id:
        raise PaymentError("Cashfree returned no payment session.")
    return order_id, {"payment_session_id": session_id, "order_id": order_id}


def _paytm_checksum(params: dict, merchant_key: str) -> str:
    """Paytm checksum: sorted values joined with '|', + '|' + a
    random 4-char salt, SHA256, then AES-128-CBC encrypt (iv
    '@@@@&&&&####$$$$', PKCS7 pad) and base64. Per Paytm's docs."""
    import secrets
    import string as _string
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives import padding

    salt = "".join(secrets.choice(_string.ascii_letters + _string.digits) for _ in range(4))
    joined = "|".join(str(params[k]) for k in sorted(params)) + "|" + salt
    digest = hashlib.sha256(joined.encode()).hexdigest() + salt
    padder = padding.PKCS7(128).padder()
    padded = padder.update(digest.encode()) + padder.finalize()
    cipher = Cipher(algorithms.AES(merchant_key.encode()[:16].ljust(16, b"\0")),
                    modes.CBC(b"@@@@&&&&####$$$$"))
    enc = cipher.encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode()


def _paytm_verify_checksum(params: dict, checksum: str, merchant_key: str) -> bool:
    """Verify a Paytm checksum: decrypt, split hash|salt, recompute
    the SHA256 over the sorted values + salt. compare_digest."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives import padding

    try:
        cipher = Cipher(algorithms.AES(merchant_key.encode()[:16].ljust(16, b"\0")),
                        modes.CBC(b"@@@@&&&&####$$$$"))
        dec = cipher.decryptor()
        raw = dec.update(base64.b64decode(checksum)) + dec.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        plain = (unpadder.update(raw) + unpadder.finalize()).decode()
    except Exception:
        return False
    if len(plain) < 4:
        return False
    salt, digest = plain[-4:], plain[:-4]
    joined = "|".join(str(params[k]) for k in sorted(params)) + "|" + salt
    expected = hashlib.sha256(joined.encode()).hexdigest()
    return hmac.compare_digest(expected, digest)


def _paytm_create(base: str, keys: dict, order_id: str, amount_major: float, currency: str, email: str) -> tuple[str, dict]:
    body = {
        "requestType": "Payment",
        "mid": keys["mid"],
        "websiteName": keys.get("website_name") or "WEBSTAGING",
        "orderId": order_id,
        "callbackUrl": f"{_app_url()}/api/payments/webhook/paytm",
        "txnAmount": {"value": f"{amount_major:.2f}", "currency": currency},
        "userInfo": {"custId": email},
    }
    signature = _paytm_checksum(body, keys["merchant_key"])
    with _httpx_client(base) as client:
        r = client.post(f"{base.rstrip('/')}/theia/api/v1/initiateTransaction?mid={keys['mid']}&orderId={order_id}",
                        json={"body": body, "head": {"signature": signature}})
    if r.status_code not in (200, 201):
        raise PaymentError(f"Paytm refused the order ({r.status_code}): {(r.text or '')[:200]}")
    data = r.json()
    resp_body = data.get("body") or {}
    token = str(resp_body.get("txnToken") or "")
    if not token or (resp_body.get("resultInfo") or {}).get("resultStatus") not in (None, "S"):
        raise PaymentError(f"Paytm did not return a transaction token: {(r.text or '')[:200]}")
    return order_id, {"mid": keys["mid"], "order_id": order_id, "txn_token": token}


def _payu_hash(key: str, txnid: str, amount: str, productinfo: str, firstname: str, email: str, salt: str) -> str:
    """PayU request hash: sha512(key|txnid|amount|productinfo|
    firstname|email|udf1..udf10|salt), udfs empty here."""
    fields = [key, txnid, amount, productinfo, firstname, email] + [""] * 10 + [salt]
    return hashlib.sha512("|".join(fields).encode()).hexdigest()


def _payu_response_hash(salt: str, status: str, email: str, firstname: str, productinfo: str,
                        amount: str, txnid: str, key: str) -> str:
    """PayU response hash (reverse order): sha512(salt|status|
    udf10..udf1|email|firstname|productinfo|amount|txnid|key)."""
    fields = [salt, status] + [""] * 10 + [email, firstname, productinfo, amount, txnid, key]
    return hashlib.sha512("|".join(fields).encode()).hexdigest()


def _app_url() -> str:
    return (os.getenv("APP_URL") or os.getenv("NEXT_PUBLIC_APP_URL") or "http://localhost:8000").rstrip("/")


def _payu_create(keys: dict, order_id: str, amount_major: float, currency: str, email: str, plan) -> tuple[str, dict]:
    # PayU has no server order API: the server creates the order
    # record and signs the checkout form. The browser posts the form
    # to PayU; PayU posts the result back to surl/furl (webhook).
    amount = f"{amount_major:.2f}"
    productinfo = f"ShortSage {plan.name} plan"
    firstname = (email.split("@")[0] or "ShortSage user")[:50]
    webhook = f"{_app_url()}/api/payments/webhook/payu"
    digest = _payu_hash(keys["key"], order_id, amount, productinfo, firstname, email, keys["salt"])
    checkout = {
        "action": f"{_base_url('payu').rstrip('/')}/_payment",
        "key": keys["key"], "txnid": order_id, "amount": amount,
        "productinfo": productinfo, "firstname": firstname, "email": email,
        "hash": digest, "surl": webhook, "furl": webhook,
    }
    return order_id, checkout


def _stripe_create(base: str, keys: dict, order_id: str, amount_minor: int, currency: str,
                   plan_slug: str, billing: str) -> tuple[str, dict]:
    with _httpx_client(base) as client:
        r = client.post(f"{base.rstrip('/')}/payment_intents",
                        auth=(keys["secret_key"], ""),
                        data={"amount": str(amount_minor), "currency": currency.lower(),
                              # Auto-pay: the card used for this first
                              # payment must be reusable off-session by
                              # the gateway subscription created at
                              # activation. Without this Stripe refuses
                              # the later subscription ("no payment
                              # method") and auto-pay stays off.
                              "setup_future_usage": "off_session",
                              "metadata[order_id]": order_id,
                              "metadata[plan_slug]": plan_slug,
                              "metadata[billing]": billing})
    if r.status_code not in (200, 201):
        raise PaymentError(f"Stripe refused the order ({r.status_code}): {(r.text or '')[:200]}")
    data = r.json()
    pid = str(data.get("id") or "")
    secret = str(data.get("client_secret") or "")
    if not pid or not secret:
        raise PaymentError("Stripe returned no payment intent.")
    return pid, {"publishable_key": keys["publishable_key"], "client_secret": secret,
                 "payment_intent_id": pid}


def _frontend_url() -> str:
    """The web app's own URL (where a gateway sends the buyer back
    after approval/payment). Defaults to the dev frontend."""
    return (os.getenv("NEXT_PUBLIC_APP_URL") or os.getenv("APP_URL")
            or "http://localhost:3000").rstrip("/")


def _easybuzz_create(base: str, keys: dict, order_id: str, amount_major: float, currency: str,
                     email: str, plan, phone: str | None) -> tuple[str, dict]:
    """Easybuzz initiate: POST {base}/payment/initiateLink (form).
    The hash is the same SHA512 sequence as PayU's — verified from
    Easebuzz's official kit (docs.easebuzz.in + the easebuzz
    paywitheasebuzz kit): sha512(key|txnid|amount|productinfo|
    firstname|email|udf1..udf10|salt). Returns an access key; the
    buyer pays at {base}/pay/<access key>. Phone is a mandatory
    Easebuzz field — without one this raises PaymentError so the
    fallback tries the next gateway instead of failing the order."""
    clean_phone = "".join(ch for ch in (phone or "") if ch.isdigit())
    if not clean_phone:
        raise PaymentError(
            "Easybuzz needs a phone number for the payment — add one "
            "and try again, or pick another gateway.")
    amount = f"{amount_major:.2f}"
    productinfo = f"ShortSage {plan.name} plan"[:45]
    firstname = (email.split("@")[0] or "ShortSage user")[:150]
    webhook = f"{_app_url()}/api/payments/webhook/easybuzz"
    digest = _payu_hash(keys["key"], order_id, amount, productinfo, firstname, email, keys["salt"])
    form = {
        "key": keys["key"], "txnid": order_id, "amount": amount,
        "productinfo": productinfo, "firstname": firstname, "email": email,
        "phone": clean_phone, "surl": webhook, "furl": webhook,
        "hash": digest,
    }
    with _httpx_client(base) as client:
        r = client.post(f"{base.rstrip('/')}/payment/initiateLink", data=form)
    if r.status_code not in (200, 201):
        raise PaymentError(f"Easybuzz refused the order ({r.status_code}): {(r.text or '')[:200]}")
    data = r.json()
    if int(data.get("status") or 0) != 1:
        raise PaymentError(f"Easybuzz refused the order: {(data.get('data') or data.get('error') or 'unknown error')}")
    access_key = str(data.get("data") or "")
    if not access_key:
        raise PaymentError("Easybuzz returned no access key.")
    return order_id, {"pay_url": f"{base.rstrip('/')}/pay/{access_key}", "access_key": access_key}


def _paypal_access_token(base: str, keys: dict) -> str:
    """PayPal OAuth2 client-credentials token (POST /v1/oauth2/token,
    Basic auth client_id:secret). One token per call — no caching;
    correctness over saving a round-trip at this scale."""
    with _httpx_client(base) as client:
        r = client.post(f"{base.rstrip('/')}/v1/oauth2/token",
                        auth=(keys["client_id"], keys["client_secret"]),
                        data={"grant_type": "client_credentials"})
    if r.status_code not in (200, 201):
        raise PaymentError(f"PayPal refused the login ({r.status_code}): {(r.text or '')[:200]}")
    token = str(r.json().get("access_token") or "")
    if not token:
        raise PaymentError("PayPal returned no access token.")
    return token


def _paypal_create(base: str, keys: dict, order_id: str, amount_major: float, currency: str,
                   plan) -> tuple[str, dict]:
    """PayPal Orders v2: POST /v2/checkout/orders (intent CAPTURE).
    custom_id carries our order id so the webhook can find it. The
    buyer approves at the returned link; the server captures later
    (finalize) — creating the order never moves money by itself."""
    token = _paypal_access_token(base, keys)
    return_url = f"{_frontend_url()}/dashboard/upgrade?paypal=return&order={order_id}"
    cancel_url = f"{_frontend_url()}/dashboard/upgrade?paypal=cancel&order={order_id}"
    payload = {
        "intent": "CAPTURE",
        "purchase_units": [{
            "reference_id": order_id,
            "custom_id": order_id,
            "description": f"ShortSage {plan.name} plan",
            "amount": {"currency_code": currency, "value": f"{amount_major:.2f}"},
        }],
        "application_context": {
            "brand_name": "ShortSage", "user_action": "PAY_NOW",
            "return_url": return_url, "cancel_url": cancel_url,
        },
    }
    with _httpx_client(base) as client:
        r = client.post(f"{base.rstrip('/')}/v2/checkout/orders",
                        headers={"Authorization": f"Bearer {token}",
                                 "Content-Type": "application/json",
                                 "PayPal-Request-Id": f"ord-{order_id}"},
                        json=payload)
    if r.status_code not in (200, 201):
        raise PaymentError(f"PayPal refused the order ({r.status_code}): {(r.text or '')[:200]}")
    data = r.json()
    pid = str(data.get("id") or "")
    approve = ""
    for link in data.get("links") or []:
        if str(link.get("rel") or "") == "approve":
            approve = str(link.get("href") or "")
    if not pid or not approve:
        raise PaymentError("PayPal returned no order id or approval link.")
    return pid, {"approve_url": approve, "paypal_order_id": pid}


def _phonepe_xverify(payload_b64: str, path: str, salt_key: str, salt_index: str) -> str:
    """PhonePe X-VERIFY: SHA256(base64 payload + api path + salt key)
    + '###' + salt index. For callbacks the path is empty (the
    base64 response + salt key only)."""
    digest = hashlib.sha256(f"{payload_b64}{path}{salt_key}".encode()).hexdigest()
    return f"{digest}###{salt_index}"


def _phonepe_create(base: str, keys: dict, order_id: str, amount_minor: int, currency: str,
                    email: str, phone: str | None) -> tuple[str, dict]:
    """PhonePe PG v1: POST /pg/v1/pay with a base64 JSON payload and
    the X-VERIFY checksum. Amount is in paise. The buyer pays at
    the returned redirect URL; the payment is confirmed later
    (finalize / webhook) — creating the payment never moves money."""
    payload: dict = {
        "merchantId": keys["merchant_id"],
        "merchantTransactionId": order_id,
        "merchantUserId": email,
        "amount": amount_minor,
        "redirectUrl": f"{_frontend_url()}/dashboard/upgrade?phonepe=return&order={order_id}",
        "redirectMode": "REDIRECT",
        "callbackUrl": f"{_app_url()}/api/payments/webhook/phonepe",
        "paymentInstrument": {"type": "PAY_PAGE"},
    }
    clean_phone = "".join(ch for ch in (phone or "") if ch.isdigit())
    if clean_phone:
        payload["mobileNumber"] = clean_phone
    b64 = base64.b64encode(json.dumps(payload).encode()).decode()
    xverify = _phonepe_xverify(b64, "/pg/v1/pay", keys["salt_key"], str(keys["salt_index"]))
    with _httpx_client(base) as client:
        r = client.post(f"{base.rstrip('/')}/pg/v1/pay",
                        headers={"Content-Type": "application/json", "X-VERIFY": xverify},
                        json={"request": b64})
    if r.status_code not in (200, 201):
        raise PaymentError(f"PhonePe refused the order ({r.status_code}): {(r.text or '')[:200]}")
    data = r.json()
    if not data.get("success"):
        raise PaymentError(
            f"PhonePe refused the order: {(data.get('message') or data.get('code') or 'unknown error')}")
    resp = (data.get("data") or {}).get("instrumentResponse") or {}
    url = str(((resp.get("redirectInfo") or {}).get("url")) or "")
    if not url:
        raise PaymentError("PhonePe returned no payment page URL.")
    return order_id, {"redirect_url": url}


# --- Webhook verification (server-side, per gateway) -------------------------

def _find_order(gateway: str, gateway_order_id: str, our_order_id: str | None = None) -> dict:
    order = get_order_by_gateway_ref(gateway, gateway_order_id) if gateway_order_id else None
    if order is None and our_order_id:
        order = get_order(our_order_id)
    if order is None or order.get("gateway") != gateway:
        raise ValueError(f"No {GATEWAYS[gateway]['name']} order found for this payment.")
    return order


def verify_webhook(gateway: str, raw_body: bytes, headers: dict) -> tuple[dict, dict]:
    """Verify a gateway webhook and return (order, payment_info).
    payment_info = {gateway_payment_id, amount_minor, currency}.
    Raises PaymentError (bad signature — API -> 401) or ValueError
    (unknown order / wrong event / malformed payload — API -> 422).
    Activation happens separately in activate_order() so a verified
    but mismatched payment never activates a plan."""
    if gateway not in GATEWAYS:
        raise ValueError(f"Unknown gateway: {gateway}.")
    lowered = {str(k).lower(): v for k, v in (headers or {}).items()}
    _audit("webhook_received", None, None, f"{GATEWAYS[gateway]['name']} webhook received.")
    try:
        if gateway == "razorpay":
            order, info = _verify_razorpay(raw_body, lowered)
        elif gateway == "cashfree":
            order, info = _verify_cashfree(raw_body, lowered)
        elif gateway == "paytm":
            order, info = _verify_paytm(raw_body, lowered)
        elif gateway == "payu":
            order, info = _verify_payu(raw_body, lowered)
        elif gateway == "stripe":
            order, info = _verify_stripe(raw_body, lowered)
        elif gateway == "easybuzz":
            order, info = _verify_easybuzz(raw_body, lowered)
        elif gateway == "paypal":
            order, info = _verify_paypal(raw_body, lowered)
        else:
            order, info = _verify_phonepe(raw_body, lowered)
    except PaymentError as e:
        _audit("webhook_signature_failed", None, None,
               f"{GATEWAYS[gateway]['name']} webhook rejected — signature did not verify.")
        raise
    except ValueError as e:
        _audit("webhook_rejected", None, None,
               f"{GATEWAYS[gateway]['name']} webhook rejected — {e}")
        raise
    _audit("webhook_verified", order["order_id"], order.get("email"),
           f"{GATEWAYS[gateway]['name']} {info.get('event')} payment "
           f"{info.get('gateway_payment_id')} — {info.get('amount_minor')} {info.get('currency')}.")
    return order, info


def _verify_razorpay(raw_body: bytes, headers: dict) -> tuple[dict, dict]:
    keys = get_gateway_keys("razorpay")
    secret = (keys or {}).get("webhook_secret") or ""
    if not secret:
        raise PaymentError("Razorpay webhook secret is not configured — set it from the admin panel.")
    sig = str(headers.get("x-razorpay-signature") or "")
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    if not sig or not hmac.compare_digest(expected, sig):
        raise PaymentError("Razorpay webhook signature did not verify.")
    try:
        body = json.loads(raw_body.decode())
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError("Razorpay webhook body is not valid JSON.") from e
    event = str(body.get("event") or "")
    if event not in ("payment.captured", "order.paid"):
        raise ValueError(f"Razorpay event '{event}' is not a payment — ignored.")
    payload = body.get("payload") or {}
    entity = (payload.get("payment") or {}).get("entity") or (payload.get("order") or {}).get("entity") or {}
    order = _find_order("razorpay", str(entity.get("order_id") or ""))
    return order, {
        "gateway_payment_id": str(entity.get("id") or ""),
        "amount_minor": int(entity.get("amount") or 0),
        "currency": str(entity.get("currency") or "").upper(),
        "event": event,
    }


def _verify_cashfree(raw_body: bytes, headers: dict) -> tuple[dict, dict]:
    keys = get_gateway_keys("cashfree")
    if keys is None:
        raise PaymentError("Cashfree is not configured.")
    sig = str(headers.get("x-webhook-signature") or "")
    ts = str(headers.get("x-webhook-timestamp") or "")
    expected = hmac.new(keys["secret_key"].encode(), f"{ts}{raw_body.decode()}".encode(), hashlib.sha256).hexdigest()
    if not sig or not hmac.compare_digest(expected, sig):
        raise PaymentError("Cashfree webhook signature did not verify.")
    try:
        body = json.loads(raw_body.decode())
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError("Cashfree webhook body is not valid JSON.") from e
    if str(body.get("type") or "") != "PAYMENT_SUCCESS_WEBHOOK":
        raise ValueError(f"Cashfree event '{body.get('type')}' is not a payment — ignored.")
    data = body.get("data") or {}
    order_data = data.get("order") or {}
    payment = data.get("payment") or {}
    if str(payment.get("payment_status") or "").upper() != "SUCCESS":
        raise ValueError("Cashfree payment was not successful.")
    order = _find_order("cashfree", str(order_data.get("order_id") or ""))
    amount_major = float(payment.get("payment_amount") or order_data.get("order_amount") or 0)
    return order, {
        "gateway_payment_id": str(payment.get("cf_payment_id") or payment.get("payment_id") or ""),
        "amount_minor": int(round(amount_major * 100)),
        "currency": str(payment.get("payment_currency") or order_data.get("order_currency") or "").upper(),
        "event": "PAYMENT_SUCCESS_WEBHOOK",
    }


def _verify_paytm(raw_body: bytes, headers: dict) -> tuple[dict, dict]:
    keys = get_gateway_keys("paytm")
    if keys is None:
        raise PaymentError("Paytm is not configured.")
    params = {k: v[0] for k, v in urllib.parse.parse_qs(raw_body.decode()).items()}
    checksum = str(params.pop("CHECKSUMHASH", "") or "")
    if not checksum or not _paytm_verify_checksum(params, checksum, keys["merchant_key"]):
        raise PaymentError("Paytm callback checksum did not verify.")
    if str(params.get("STATUS") or "") != "TXN_SUCCESS":
        raise ValueError(f"Paytm transaction was not successful (STATUS={params.get('STATUS')}).")
    order = _find_order("paytm", str(params.get("ORDERID") or ""))
    return order, {
        "gateway_payment_id": str(params.get("TXNID") or ""),
        "amount_minor": int(round(float(params.get("TXNAMOUNT") or 0) * 100)),
        "currency": str(params.get("CURRENCY") or "INR").upper(),
        "event": "TXN_SUCCESS",
    }


def _verify_payu(raw_body: bytes, headers: dict) -> tuple[dict, dict]:
    keys = get_gateway_keys("payu")
    if keys is None:
        raise PaymentError("PayU is not configured.")
    params = {k: v[0] for k, v in urllib.parse.parse_qs(raw_body.decode()).items()}
    posted_hash = str(params.get("hash") or "")
    expected = _payu_response_hash(
        keys["salt"], str(params.get("status") or ""), str(params.get("email") or ""),
        str(params.get("firstname") or ""), str(params.get("productinfo") or ""),
        str(params.get("amount") or ""), str(params.get("txnid") or ""), keys["key"])
    if not posted_hash or not hmac.compare_digest(expected, posted_hash):
        raise PaymentError("PayU response hash did not verify.")
    if str(params.get("status") or "").lower() != "success":
        raise ValueError(f"PayU payment was not successful (status={params.get('status')}).")
    order = _find_order("payu", str(params.get("txnid") or ""))
    return order, {
        "gateway_payment_id": str(params.get("mihpayid") or ""),
        "amount_minor": int(round(float(params.get("amount") or 0) * 100)),
        "currency": "INR",
        "event": "success",
    }


def _verify_stripe(raw_body: bytes, headers: dict) -> tuple[dict, dict]:
    keys = get_gateway_keys("stripe")
    secret = (keys or {}).get("webhook_secret") or ""
    if not secret:
        raise PaymentError("Stripe webhook secret is not configured — set it from the admin panel.")
    sig_header = str(headers.get("stripe-signature") or "")
    parts = dict(p.split("=", 1) for p in sig_header.split(",") if "=" in p)
    ts, sigs = parts.get("t", ""), [v for k, v in (p.split("=", 1) for p in sig_header.split(",") if "=" in p) if k == "v1"]
    if not ts or not sigs:
        raise PaymentError("Stripe webhook signature header is missing or malformed.")
    try:
        if abs(time.time() - int(ts)) > 300:
            raise PaymentError("Stripe webhook timestamp is too old (replay protection).")
    except ValueError:
        raise PaymentError("Stripe webhook timestamp is invalid.") from None
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + raw_body, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, s) for s in sigs):
        raise PaymentError("Stripe webhook signature did not verify.")
    try:
        body = json.loads(raw_body.decode())
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError("Stripe webhook body is not valid JSON.") from e
    if str(body.get("type") or "") != "payment_intent.succeeded":
        raise ValueError(f"Stripe event '{body.get('type')}' is not a payment — ignored.")
    obj = (body.get("data") or {}).get("object") or {}
    meta = obj.get("metadata") or {}
    order = _find_order("stripe", str(obj.get("id") or ""), str(meta.get("order_id") or ""))
    return order, {
        "gateway_payment_id": str(obj.get("id") or ""),
        "amount_minor": int(obj.get("amount") or 0),
        "currency": str(obj.get("currency") or "").upper(),
        "event": "payment_intent.succeeded",
    }


def _verify_easybuzz(raw_body: bytes, headers: dict) -> tuple[dict, dict]:
    """Easybuzz surl/furl post-back (form POST). The response hash is
    the same reverse SHA512 as PayU's — verified from Easebuzz's
    official kit (_getReverseHashKey): sha512(salt|status|
    udf10..udf1|email|firstname|productinfo|amount|txnid|key).
    txnid is our order id; easepayid is Easebuzz's payment id."""
    keys = get_gateway_keys("easybuzz")
    if keys is None:
        raise PaymentError("Easybuzz is not configured.")
    params = {k: v[0] for k, v in urllib.parse.parse_qs(raw_body.decode()).items()}
    posted_hash = str(params.get("hash") or "")
    expected = _payu_response_hash(
        keys["salt"], str(params.get("status") or ""), str(params.get("email") or ""),
        str(params.get("firstname") or ""), str(params.get("productinfo") or ""),
        str(params.get("amount") or ""), str(params.get("txnid") or ""), keys["key"])
    if not posted_hash or not hmac.compare_digest(expected, posted_hash):
        raise PaymentError("Easybuzz response hash did not verify.")
    if str(params.get("status") or "").lower() != "success":
        raise ValueError(f"Easybuzz payment was not successful (status={params.get('status')}).")
    order = _find_order("easybuzz", str(params.get("txnid") or ""))
    return order, {
        "gateway_payment_id": str(params.get("easepayid") or ""),
        "amount_minor": int(round(float(params.get("amount") or 0) * 100)),
        "currency": "INR",
        "event": "success",
    }


def _verify_paypal(raw_body: bytes, headers: dict) -> tuple[dict, dict]:
    """PayPal webhook: the signature is verified by asking PayPal
    itself (POST /v1/notifications/verify-webhook-signature) — the
    documented postback method. Needs the webhook id, saved as an
    optional field; without it the webhook fails closed (payments
    still activate through the capture step). Only
    PAYMENT.CAPTURE.COMPLETED activates; custom_id carries our
    order id."""
    keys = get_gateway_keys("paypal")
    if keys is None:
        raise PaymentError("PayPal is not configured.")
    webhook_id = (keys.get("webhook_id") or "").strip()
    if not webhook_id:
        raise PaymentError(
            "PayPal webhook ID is not configured — set it from the admin panel. "
            "Payments still activate through the capture step.")
    try:
        body = json.loads(raw_body.decode())
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError("PayPal webhook body is not valid JSON.") from e
    if str(body.get("event_type") or "") != "PAYMENT.CAPTURE.COMPLETED":
        raise ValueError(f"PayPal event '{body.get('event_type')}' is not a payment — ignored.")
    base = _base_url("paypal")
    token = _paypal_access_token(base, keys)
    verify_payload = {
        "auth_algo": str(headers.get("paypal-auth-algo") or ""),
        "cert_url": str(headers.get("paypal-cert-url") or ""),
        "transmission_id": str(headers.get("paypal-transmission-id") or ""),
        "transmission_sig": str(headers.get("paypal-transmission-sig") or ""),
        "transmission_time": str(headers.get("paypal-transmission-time") or ""),
        "webhook_id": webhook_id,
        "webhook_event": body,
    }
    with _httpx_client(base) as client:
        r = client.post(f"{base.rstrip('/')}/v1/notifications/verify-webhook-signature",
                        headers={"Authorization": f"Bearer {token}",
                                 "Content-Type": "application/json"},
                        json=verify_payload)
    if r.status_code not in (200, 201):
        raise PaymentError(f"PayPal webhook verification failed ({r.status_code}).")
    if str(r.json().get("verification_status") or "") != "SUCCESS":
        raise PaymentError("PayPal webhook signature did not verify.")
    resource = body.get("resource") or {}
    our_order_id = str(resource.get("custom_id") or "")
    order = get_order(our_order_id)
    if order is None or order.get("gateway") != "paypal":
        raise ValueError("No PayPal order found for this payment.")
    amount = resource.get("amount") or {}
    return order, {
        "gateway_payment_id": str(resource.get("id") or ""),
        "amount_minor": int(round(float(amount.get("value") or 0) * 100)),
        "currency": str(amount.get("currency_code") or "").upper(),
        "event": "PAYMENT.CAPTURE.COMPLETED",
    }


def _verify_phonepe(raw_body: bytes, headers: dict) -> tuple[dict, dict]:
    """PhonePe callback: JSON {"response": base64} + X-VERIFY header
    (SHA256(base64 response + salt key) + '###' + salt index).
    Only a COMPLETED state activates; merchantTransactionId is our
    order id, transactionId is PhonePe's payment id."""
    keys = get_gateway_keys("phonepe")
    if keys is None:
        raise PaymentError("PhonePe is not configured.")
    try:
        body = json.loads(raw_body.decode())
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError("PhonePe callback body is not valid JSON.") from e
    b64 = str(body.get("response") or "")
    if not b64:
        raise ValueError("PhonePe callback has no response payload.")
    expected = _phonepe_xverify(b64, "", keys["salt_key"], str(keys["salt_index"]))
    sig = str(headers.get("x-verify") or "")
    if not sig or not hmac.compare_digest(expected, sig):
        raise PaymentError("PhonePe callback checksum did not verify.")
    try:
        data = json.loads(base64.b64decode(b64).decode())
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError("PhonePe callback payload is not valid JSON.") from e
    if str(data.get("state") or "").upper() != "COMPLETED":
        raise ValueError(f"PhonePe payment was not successful (state={data.get('state')}).")
    order = _find_order("phonepe", str(data.get("merchantTransactionId") or ""))
    return order, {
        "gateway_payment_id": str(data.get("transactionId") or ""),
        "amount_minor": int(data.get("amount") or 0),
        "currency": "INR",
        "event": "COMPLETED",
    }


# --- Activation (idempotent, amount-checked) ---------------------------------

def activate_order(order: dict, gateway_payment_id: str, amount_minor: int, currency: str,
                   event_key: str | None = None) -> tuple[dict, bool]:
    """Activate the plan for a VERIFIED payment. The plan, billing
    and amount activated are ALWAYS the ones in the server-side
    stored order — never anything from the webhook payload (a
    swapped plan_slug or currency in the payload changes nothing).
    Idempotent in two layers: (1) the processed-event store —
    the same gateway event (gateway + payment id + event type)
    is processed exactly once, even concurrently; (2) an
    already-paid order returns (order, False) and nothing happens
    twice. The amount is re-checked against the stored order: a
    tampered payment never activates, and the mismatch is written
    to the audit log as an admin-visible alert. An order paid after
    its expiry is refused. If plan activation itself fails after
    the order was marked paid, the flip is rolled back so a later
    retry can still activate. Returns (order, activated)."""
    from datetime import datetime as _dt, timezone as _tz

    order_id = order["order_id"]
    key = (event_key or "").strip() or f"{order.get('gateway')}:{gateway_payment_id}:payment"
    with _LOCK:
        store = _load_orders()
        current = store["orders"].get(order_id)
        if current is None:
            raise ValueError(f"Unknown order: {order_id}.")
        # (1) Processed-event store: the same event twice (replay,
        # double delivery, concurrent duplicates) activates once.
        processed = store.setdefault("processed_events", {})
        if key in processed:
            _audit("event_duplicate", order_id, current.get("email"),
                   f"Webhook event {key} already processed — ignored, no second activation.")
            return json.loads(json.dumps(current)), False
        # (2) Expiry: an order paid late is refused outright.
        try:
            expires = _dt.fromisoformat(str(current.get("expires_at") or "").replace("Z", "+00:00"))
        except ValueError:
            expires = None
        if expires is not None and _dt.now(_tz.utc) > expires:
            _audit("order_expired", order_id, current.get("email"),
                   f"Payment arrived after the order expired ({current.get('expires_at')}) — refused, no activation.")
            raise ValueError(
                f"This order expired at {current.get('expires_at')} — create a fresh order to pay.")
        if current.get("status") == "paid":
            processed[key] = {"order_id": order_id, "ts": int(time.time()), "result": "already_paid"}
            _save_orders(store)
            _audit("activation_skipped_already_paid", order_id, current.get("email"),
                   "Order was already paid — duplicate delivery ignored.")
            return json.loads(json.dumps(current)), False
        # (3) Amount + currency must equal the server-computed order.
        if int(amount_minor) != int(current.get("amount_minor") or 0) or str(currency).upper() != str(current.get("currency") or "").upper():
            _audit("amount_mismatch", order_id, current.get("email"),
                   f"ALERT: payment amount {amount_minor} {currency} does not match order "
                   f"{current.get('amount_minor')} {current.get('currency')} — NOT activating.")
            raise ValueError(
                f"Payment amount {amount_minor} {currency} does not match order "
                f"{current.get('amount_minor')} {current.get('currency')} — not activating."
            )
        current["status"] = "paid"
        current["paid_at"] = _now_iso()
        current["gateway_payment_id"] = gateway_payment_id
        processed[key] = {"order_id": order_id, "ts": int(time.time()), "result": "activated"}
        _save_orders(store)
    # Outside the order lock: plan activation + referral bonus. If
    # activation fails, roll the order back to pending so a retry
    # can still activate it (the event record is removed too).
    try:
        subscriptions_mod.set_plan(
            current["email"], current["plan_slug"], billing=current["billing"],
            gateway=current["gateway"], gateway_ref=gateway_payment_id, actor="payment")
    except Exception as e:  # noqa: BLE001 — paid-but-not-activated must be retryable
        with _LOCK:
            store = _load_orders()
            rec = store["orders"].get(order_id)
            if rec is not None and rec.get("status") == "paid":
                rec["status"] = "created"
                rec["paid_at"] = None
                rec["gateway_payment_id"] = None
                store.get("processed_events", {}).pop(key, None)
                _save_orders(store)
        _audit("activation_failed", order_id, current.get("email"),
               f"Plan activation failed after payment ({e}) — order rolled back to pending for retry.")
        raise ValueError(f"Payment received but the plan could not be activated: {e}") from e
    try:
        referrals_mod.apply_upgrade_bonus(current["email"])
    except Exception:
        pass  # referral bonus is best-effort; the payment already activated
    _audit("activated", order_id, current.get("email"),
           f"Plan {current['plan_slug']}/{current['billing']} activated for "
           f"{current.get('amount_minor')} {current.get('currency')} via {current['gateway']}.")
    return get_order(order_id), True


# --- Finalize (buyer returns from the gateway) ---------------------------

def _phonepe_status(base: str, keys: dict, order_id: str) -> dict:
    """PhonePe status check: GET /pg/v1/status/{merchantId}/{txnId}
    with X-VERIFY over the path + salt key. Returns the data dict
    ({state, transactionId, amount, ...})."""
    path = f"/pg/v1/status/{keys['merchant_id']}/{order_id}"
    xverify = _phonepe_xverify("", path, keys["salt_key"], str(keys["salt_index"]))
    with _httpx_client(base) as client:
        r = client.get(f"{base.rstrip('/')}{path}",
                       headers={"Content-Type": "application/json", "X-VERIFY": xverify})
    if r.status_code not in (200, 201):
        raise PaymentError(f"PhonePe status check failed ({r.status_code}): {(r.text or '')[:200]}")
    data = r.json()
    if not data.get("success"):
        raise PaymentError(
            f"PhonePe status check failed: {(data.get('message') or data.get('code') or 'unknown error')}")
    return data.get("data") or {}


def finalize_order(order: dict) -> tuple[dict, bool]:
    """Finish a payment after the buyer returns from the gateway.
    PayPal: capture the approved order. PhonePe: check the payment
    status server-side. Both amount-check and activate through the
    same activate_order() as webhooks, so a replayed return can
    never activate twice. Other gateways complete through their
    webhook only — finalizing them is a 422 naming that."""
    gateway = str(order.get("gateway") or "")
    order_id = order["order_id"]
    keys = get_gateway_keys(gateway)
    if keys is None:
        raise PaymentNotConfigured(f"{GATEWAYS[gateway]['name']} is not configured.")
    base = _base_url(gateway)
    if order.get("status") == "paid":
        return json.loads(json.dumps(order)), False
    try:
        if gateway == "paypal":
            token = _paypal_access_token(base, keys)
            with _httpx_client(base) as client:
                r = client.post(
                    f"{base.rstrip('/')}/v2/checkout/orders/{order.get('gateway_order_id')}/capture",
                    headers={"Authorization": f"Bearer {token}",
                             "Content-Type": "application/json",
                             "PayPal-Request-Id": f"capture-{order_id}"},
                    json={})
            if r.status_code not in (200, 201):
                raise PaymentError(f"PayPal capture failed ({r.status_code}): {(r.text or '')[:200]}")
            data = r.json()
            captures = (((data.get("purchase_units") or [{}])[0].get("payments") or {})
                        .get("captures") or [])
            cap = captures[0] if captures else {}
            if str(cap.get("status") or "").upper() != "COMPLETED":
                raise PaymentError(
                    f"PayPal payment is not complete (capture status: {cap.get('status') or data.get('status')}).")
            amount = cap.get("amount") or {}
            return activate_order(
                order, str(cap.get("id") or ""),
                int(round(float(amount.get("value") or 0) * 100)),
                str(amount.get("currency_code") or "").upper(),
                event_key=f"paypal:{cap.get('id')}:capture")
        if gateway == "phonepe":
            data = _phonepe_status(base, keys, order_id)
            if str(data.get("state") or "").upper() != "COMPLETED":
                raise PaymentError(
                    f"PhonePe payment is not complete (state: {data.get('state') or 'unknown'}).")
            return activate_order(
                order, str(data.get("transactionId") or ""),
                int(data.get("amount") or 0), "INR",
                event_key=f"phonepe:{data.get('transactionId')}:COMPLETED")
    except PaymentError:
        raise
    except ValueError:
        raise
    except Exception as e:  # noqa: BLE001 — gateway HTTP errors become a plain 502
        raise PaymentError(f"{GATEWAYS[gateway]['name']} finalize failed: {e}") from e
    raise ValueError(
        f"{GATEWAYS[gateway]['name']} payments complete through their webhook — "
        "no capture step. Refresh the order status instead.")


# --- Refunds (admin-only, server-side, through the gateway API) -----------

def _easybuzz_refund_base(pay_base: str) -> str:
    """Easebuzz refunds go to the dashboard host, not the pay host:
    testpay.easebuzz.in -> testdashboard.easebuzz.in,
    pay.easebuzz.in -> dashboard.easebuzz.in. A mock base (tests)
    is used as-is."""
    host = pay_base.rstrip("/").lower()
    if "testpay.easebuzz.in" in host:
        return "https://testdashboard.easebuzz.in"
    if "pay.easebuzz.in" in host:
        return "https://dashboard.easebuzz.in"
    return pay_base

def _payu_refund_hash(key: str, command: str, mihpayid: str, salt: str) -> str:
    """PayU refund hash: sha512(key|command|var1|salt), var1 = mihpayid."""
    return hashlib.sha512("|".join([key, command, mihpayid, salt]).encode()).hexdigest()


def _gateway_refund(gateway: str, order: dict, refund_id: str) -> str:
    """Call the gateway's refund API for a paid order (FULL refund of
    the stored order amount — the amount comes from the stored order,
    never from a client). Returns the gateway's refund id. Raises
    PaymentError when the gateway refuses. Sandbox/test mode only
    until real keys exist."""
    keys = get_gateway_keys(gateway)
    if keys is None:
        raise PaymentNotConfigured(f"{GATEWAYS[gateway]['name']} is not configured.")
    base = _base_url(gateway)
    payment_id = str(order.get("gateway_payment_id") or "")
    amount_major = float(order.get("amount_major") or 0)
    try:
        if gateway == "razorpay":
            with _httpx_client(base) as client:
                r = client.post(f"{base.rstrip('/')}/payments/{payment_id}/refund",
                                auth=(keys["key_id"], keys["key_secret"]), json={})
            if r.status_code not in (200, 201):
                raise PaymentError(f"Razorpay refused the refund ({r.status_code}): {(r.text or '')[:200]}")
            rid = str(r.json().get("id") or "")
            if not rid:
                raise PaymentError("Razorpay returned no refund id.")
            return rid
        if gateway == "stripe":
            with _httpx_client(base) as client:
                r = client.post(f"{base.rstrip('/')}/refunds",
                                auth=(keys["secret_key"], ""),
                                data={"payment_intent": payment_id})
            if r.status_code not in (200, 201):
                raise PaymentError(f"Stripe refused the refund ({r.status_code}): {(r.text or '')[:200]}")
            rid = str(r.json().get("id") or "")
            if not rid:
                raise PaymentError("Stripe returned no refund id.")
            return rid
        if gateway == "cashfree":
            headers = {"x-client-id": keys["app_id"], "x-client-secret": keys["secret_key"],
                       "x-api-version": "2023-08-01", "Content-Type": "application/json"}
            with _httpx_client(base) as client:
                r = client.post(f"{base.rstrip('/')}/orders/{order.get('gateway_order_id')}/refunds",
                                headers=headers,
                                json={"refund_amount": amount_major, "refund_id": refund_id,
                                      "refund_note": "ShortSage refund"})
            if r.status_code not in (200, 201):
                raise PaymentError(f"Cashfree refused the refund ({r.status_code}): {(r.text or '')[:200]}")
            data = r.json()
            rid = str(data.get("cf_refund_id") or data.get("refund_id") or "")
            if not rid:
                raise PaymentError("Cashfree returned no refund id.")
            return rid
        if gateway == "paytm":
            body = {"mid": keys["mid"], "orderId": order["order_id"], "refId": refund_id,
                    "txnId": payment_id, "txnAmount": f"{amount_major:.2f}"}
            signature = _paytm_checksum(body, keys["merchant_key"])
            with _httpx_client(base) as client:
                r = client.post(f"{base.rstrip('/')}/theia/api/v1/refund",
                                json={"body": body, "head": {"signature": signature}})
            if r.status_code not in (200, 201):
                raise PaymentError(f"Paytm refused the refund ({r.status_code}): {(r.text or '')[:200]}")
            result = ((r.json().get("body") or {}).get("resultInfo") or {}).get("resultStatus")
            if result != "S":
                raise PaymentError(f"Paytm refund did not succeed: {(r.text or '')[:200]}")
            return refund_id
        if gateway == "payu":
            command = "cancel_refund_transaction"
            digest = _payu_refund_hash(keys["key"], command, payment_id, keys["salt"])
            form = {"key": keys["key"], "command": command, "var1": payment_id,
                    "var2": order["order_id"], "var3": f"{amount_major:.2f}", "hash": digest}
            with _httpx_client(base) as client:
                r = client.post(f"{base.rstrip('/')}/merchant/postservice.php?form=2", data=form)
            if r.status_code not in (200, 201):
                raise PaymentError(f"PayU refused the refund ({r.status_code}): {(r.text or '')[:200]}")
            data = r.json()
            if int(data.get("status") or 0) != 1:
                raise PaymentError(f"PayU refund did not succeed: {(r.text or '')[:200]}")
            return str(data.get("request_id") or refund_id)
        if gateway == "easybuzz":
            # Same keys as collections (key + salt) — the same-keys
            # rule. Endpoint + hash from Easebuzz's official kit:
            # POST {dashboard}/transaction/v1/refund, hash
            # sha512(key|txnid|amount|refund_amount|email|phone|salt).
            digest = hashlib.sha512("|".join([
                keys["key"], order["order_id"], f"{amount_major:.2f}",
                f"{amount_major:.2f}", str(order.get("email") or ""),
                str(order.get("phone") or ""), keys["salt"]]).encode()).hexdigest()
            form = {"key": keys["key"], "txnid": order["order_id"],
                    "amount": f"{amount_major:.2f}", "refund_amount": f"{amount_major:.2f}",
                    "email": str(order.get("email") or ""),
                    "phone": str(order.get("phone") or ""), "hash": digest}
            rbase = _easybuzz_refund_base(base)
            with _httpx_client(rbase) as client:
                r = client.post(f"{rbase.rstrip('/')}/transaction/v1/refund", data=form)
            if r.status_code not in (200, 201):
                raise PaymentError(f"Easybuzz refused the refund ({r.status_code}): {(r.text or '')[:200]}")
            data = r.json()
            if int(data.get("status") or 0) != 1:
                raise PaymentError(f"Easybuzz refund did not succeed: {(r.text or '')[:200]}")
            payload = data.get("data") or {}
            if isinstance(payload, dict):
                return str(payload.get("refund_id") or payload.get("id") or refund_id)
            return refund_id
        if gateway == "paypal":
            # Same keys as collections (client_id + client_secret) —
            # the same-keys rule.
            token = _paypal_access_token(base, keys)
            with _httpx_client(base) as client:
                r = client.post(f"{base.rstrip('/')}/v2/payments/captures/{payment_id}/refund",
                                headers={"Authorization": f"Bearer {token}",
                                         "Content-Type": "application/json",
                                         "PayPal-Request-Id": refund_id},
                                json={"amount": {"currency_code": str(order.get("currency") or "INR"),
                                                 "value": f"{amount_major:.2f}"}})
            if r.status_code not in (200, 201):
                raise PaymentError(f"PayPal refused the refund ({r.status_code}): {(r.text or '')[:200]}")
            rid = str(r.json().get("id") or "")
            if not rid:
                raise PaymentError("PayPal returned no refund id.")
            return rid
        if gateway == "phonepe":
            # Same keys as collections (merchant_id + salt key +
            # salt index) — the same-keys rule. originalTransactionId
            # is PhonePe's own transaction id of the original payment.
            payload = {
                "merchantId": keys["merchant_id"],
                "merchantUserId": str(order.get("email") or ""),
                "originalTransactionId": payment_id,
                "merchantTransactionId": refund_id,
                "amount": int(order.get("amount_minor") or 0),
                "callbackUrl": f"{_app_url()}/api/payments/webhook/phonepe",
            }
            b64 = base64.b64encode(json.dumps(payload).encode()).decode()
            xverify = _phonepe_xverify(b64, "/pg/v1/refund", keys["salt_key"], str(keys["salt_index"]))
            with _httpx_client(base) as client:
                r = client.post(f"{base.rstrip('/')}/pg/v1/refund",
                                headers={"Content-Type": "application/json", "X-VERIFY": xverify},
                                json={"request": b64})
            if r.status_code not in (200, 201):
                raise PaymentError(f"PhonePe refused the refund ({r.status_code}): {(r.text or '')[:200]}")
            data = r.json()
            if not data.get("success"):
                raise PaymentError(f"PhonePe refund did not succeed: {(r.text or '')[:200]}")
            resp = data.get("data") or {}
            if (str(resp.get("paymentState") or "").upper() != "COMPLETED"
                    and str(resp.get("responseCode") or "").upper() != "SUCCESS"):
                raise PaymentError(f"PhonePe refund did not succeed: {(r.text or '')[:200]}")
            return str(resp.get("transactionId") or refund_id)
    except PaymentError:
        raise
    except PaymentNotConfigured:
        raise
    except Exception as e:  # noqa: BLE001 — gateway HTTP errors become a plain 502
        raise PaymentError(f"{GATEWAYS[gateway]['name']} refund failed: {e}") from e
    raise PaymentError(f"Unknown gateway: {gateway}.")


def refund_order(order_id: str, reason: str, admin_email: str) -> tuple[dict, bool]:
    """Refund a paid order, admin-only, server-side. The refund goes
    through the gateway's own API for the STORED order amount (full
    refund only — partial refunds are not offered). On success the
    order becomes 'refunded' and the buyer's plan is reversed: if
    their current paid plan is the one this order bought, they are
    downgraded to the free plan immediately, so no paid credits
    survive a refund. If they have since moved to a different paid
    plan, that plan is left alone (the audit log says so). A
    referrer's upgrade bonus is NOT clawed back — it sits in the
    referrer's own reward ledger for a referral that did convert.
    Idempotent: refunding an already-refunded order returns the
    existing refund record. Returns (order, refunded)."""
    order_id = (order_id or "").strip()
    with _LOCK:
        store = _load_orders()
        current = store["orders"].get(order_id)
        if current is None:
            raise ValueError(f"Unknown order: {order_id}.")
        if current.get("status") == "refunded":
            return json.loads(json.dumps(current)), False
        if current.get("status") != "paid":
            raise ValueError(f"Only a paid order can be refunded (this one is '{current.get('status')}').")
        email = current.get("email")
        plan_slug = current.get("plan_slug")
        gateway = current.get("gateway")
    _audit("refund_requested", order_id, email,
           f"Admin {admin_email} requested a refund of {current.get('amount_minor')} "
           f"{current.get('currency')} ({gateway} {plan_slug}). Reason: {reason or '—'}.")
    refund_id = f"rfnd_{uuid.uuid4().hex[:12]}"
    try:
        gateway_refund_id = _gateway_refund(gateway, current, refund_id)
    except (PaymentError, PaymentNotConfigured) as e:
        _audit("refund_failed", order_id, email,
               f"Gateway refused the refund ({e}) — order stays paid, plan untouched.")
        raise
    with _LOCK:
        store = _load_orders()
        rec = store["orders"].get(order_id)
        if rec is None:
            raise ValueError(f"Unknown order: {order_id}.")
        rec["status"] = "refunded"
        rec["refund"] = {"id": refund_id, "gateway_refund_id": gateway_refund_id,
                         "reason": reason or "", "by": admin_email, "at": _now_iso(),
                         "amount_minor": rec.get("amount_minor"), "currency": rec.get("currency")}
        _save_orders(store)
    # Reverse the buyer's plan — but only when the plan they hold
    # now is the one this order bought.
    reversed_plan = False
    try:
        sub = subscriptions_mod.get_subscription(email)
        if sub.get("plan_slug") == plan_slug and sub.get("gateway_ref") == current.get("gateway_payment_id"):
            subscriptions_mod.cancel_to_free(email, actor="refund")
            reversed_plan = True
    except Exception:
        pass
    _audit("refund_succeeded", order_id, email,
           f"Refunded {current.get('amount_minor')} {current.get('currency')} via {gateway} "
           f"(gateway refund {gateway_refund_id}). Plan "
           f"{'reversed to the free plan' if reversed_plan else 'left untouched — user has since moved to another plan'}. "
           f"Referrer bonus, if any, was not clawed back.")
    return get_order(order_id), True
