"""Razorpay Subscriptions billing for ShortSage (TEST mode only).

The gateway is the source of truth for recurring charges: when a
user subscribes, a REAL Razorpay Subscription is created (monthly
or yearly, for the plan amount the server computes — never an
amount from the client); Razorpay charges on its own schedule and
our backend only extends the plan from a signature-verified
webhook (or a server-side status check). No fake payments, no
client-trusted amounts, no plan granted from a checkout callback.

Keys for THIS module (subscriptions + webhook verification) come
ONLY from environment variables — RAZORPAY_KEY_ID /
RAZORPAY_KEY_SECRET / RAZORPAY_WEBHOOK_SECRET (dev:
scripts/dev_env.sh / .env; Render: dashboard env vars). Checkout
(one-time orders) is different: payments.py reads the same two
key fields from the environment FIRST, else the admin-panel secret
file — so the admin panel's status() reports that checkout view.
Never a key value in a JSON store besides that 0600 secret file,
never in logs, never to the frontend. The admin panel shows only
configured / not-configured, never key values. No
Razorpay test keys exist in this environment, so the live TEST-mode
flow is UNTESTABLE here — it runs the moment the user adds his
Razorpay TEST keys (see RAZORPAY_BILLING.md for the setup steps).

DATA MODEL — JSON stores (NOT Postgres; Supabase is auth only),
following the existing store pattern (env-var data dir, None-aware
DATA_DIR, RLock):
- razorpay_subscriptions.json: one record per Razorpay
  subscription — user_id (email), plan_id (slug),
  razorpay_subscription_id (unique), status, billing_period,
  current_start / current_end (epoch seconds, from Razorpay),
  cancel_at_cycle_end, pending_plan_id / pending_billing_period
  (a downgrade waiting for the cycle end), failures, created_at,
  updated_at.
- razorpay_payments.json: user_id, subscription_id (null for a
  top-up), razorpay_payment_id (unique), razorpay_order_id,
  amount_paise, currency, status, method, failure_reason,
  created_at.
- razorpay_webhook_events.json: razorpay_event_id (unique),
  event_type, payload, processed_at, status. This is the
  idempotency record — a duplicate delivery is recognised and
  never grants twice.
- razorpay_credit_transactions.json: the audit trail for every
  grant of minutes (plan renewal, top-up, refund). The BALANCE
  effect itself goes through credits.py (record_period_grant /
  grant_topup) — this store is the billing-side record the admin
  payments page reads.
- razorpay_plans.json (sidecar): plan_slug, billing, razorpay_plan_id,
  amount_paise — the amount a Razorpay plan was created with, so a
  price change is detected and a NEW Razorpay plan is created
  (Razorpay plan amounts cannot be edited; existing subscribers
  keep their current price until they change plans).

RULES:
- A plan is granted / extended ONLY from a verified webhook
  (subscription.activated / subscription.charged) or a server-side
  status check — never from POST /api/billing/verify, which only
  confirms the checkout ("Payment received, activating").
- Idempotency: every grant is keyed by period
  (subscription_id:current_start) or by order_id (top-up), and
  every webhook by its X-Razorpay-Event-Id. A retry or a double
  delivery can never double-grant or double-charge.
- Cancel keeps the plan until the current period ends, then the
  scheduled job drops the user to Free. Upgrade applies now,
  downgrade at the cycle end (Razorpay schedule_change_at).
- Top-up: INR 299 / USD 4.99 for 60 minutes, 180-day expiry, paid
  plans only (from the topup_packs store, never hardcoded).
  Verified by signature AND confirmed by the payment.captured
  webhook before the minutes are added.
- Refunds: recorded and flagged for admin review. Credits are
  NEVER auto-reversed by a webhook — refunds are admin-only, via
  the gateway, with credits reversed by the admin.
- Razorpay plans exist per currency: INR plans for Indian users,
  USD plans for international users (international card payments
  are enabled on the account). The subscribe flow resolves the
  user's currency server-side from their locked country and picks
  the matching Razorpay plan id.
"""
import hashlib
import hmac
import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from . import credits as credits_mod
from . import invoices as invoices_mod
from . import notifications as notifications_mod
from . import plans as plans_mod
from . import subscriptions as subscriptions_mod
from . import topup_packs as topup_packs_mod
from . import topups as topups_mod

DATA_DIR = (
    Path(os.environ["SHORTSAGE_RAZORPAY_DATA_DIR"])
    if os.environ.get("SHORTSAGE_RAZORPAY_DATA_DIR")
    else Path(__file__).resolve().parent.parent / "data"
)
# None-aware form — never `Path(os.environ.get("X", "")) or fallback`
# (Path("") is truthy).
SUBS_PATH = (
    Path(os.environ["SHORTSAGE_RAZORPAY_SUBS_FILE"])
    if os.environ.get("SHORTSAGE_RAZORPAY_SUBS_FILE")
    else DATA_DIR / "razorpay_subscriptions.json"
)
PAYMENTS_PATH = (
    Path(os.environ["SHORTSAGE_RAZORPAY_PAYMENTS_FILE"])
    if os.environ.get("SHORTSAGE_RAZORPAY_PAYMENTS_FILE")
    else DATA_DIR / "razorpay_payments.json"
)
EVENTS_PATH = (
    Path(os.environ["SHORTSAGE_RAZORPAY_EVENTS_FILE"])
    if os.environ.get("SHORTSAGE_RAZORPAY_EVENTS_FILE")
    else DATA_DIR / "razorpay_webhook_events.json"
)
CREDIT_TX_PATH = (
    Path(os.environ["SHORTSAGE_RAZORPAY_CREDIT_TX_FILE"])
    if os.environ.get("SHORTSAGE_RAZORPAY_CREDIT_TX_FILE")
    else DATA_DIR / "razorpay_credit_transactions.json"
)
RZPLANS_PATH = (
    Path(os.environ["SHORTSAGE_RAZORPAY_PLANS_FILE"])
    if os.environ.get("SHORTSAGE_RAZORPAY_PLANS_FILE")
    else DATA_DIR / "razorpay_plans.json"
)
AUDIT_PATH = DATA_DIR / "razorpay_audit.log"

RAZORPAY_API_BASE = os.environ.get("RAZORPAY_API_BASE", "https://api.razorpay.com/v1")
# total_count: how many billing cycles a subscription runs before
# it ends on its own (120 months = 10 years, 10 years = 10 years).
TOTAL_COUNT = {"monthly": 120, "yearly": 10}

# Statuses a subscription can be in locally. "past_due" is set by
# the downgrade job when the period ended with no renewal event.
ACTIVE_STATUSES = ("created", "authenticated", "active", "pending", "paused")
TERMINAL_STATUSES = ("halted", "cancelled", "completed", "ended")


class RazorpayError(ValueError):
    """A billing failure with a plain-language message for the user.
    (ValueError so the endpoints map it to 422; a bad signature is
    raised as PaymentError below and maps to 401.)"""


class PaymentError(ValueError):
    """Signature verification failed (maps to 401)."""


class NotConfigured(RuntimeError):
    """Razorpay keys are missing — the admin must add them."""


def _now() -> int:
    return int(time.time())


def _audit(event: str, email: str | None, detail: str) -> None:
    """Append one billing event to the server-side audit log
    (JSONL). Never raises, never logs a key or a signature."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"ts": _now(), "event": event, "email": email, "detail": detail})
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# --- Keys -------------------------------------------------------------------
# Two stores, two questions — do not conflate them:
# - Checkout (one-time orders, payments.py::get_gateway_keys) reads the
#   keys from the environment FIRST, else the admin-panel secret file
#   (backend/data/payments_razorpay_secret.json, 0600). That is the
#   check the upgrade page and order creation use.
# - The subscription API + webhook verification below read ONLY the
#   environment variables (key_id()/key_secret()/webhook_secret()).
# So status() — the admin panel's "is Razorpay set up?" — reports the
# checkout view (env-or-file), while is_configured() stays env-only:
# it gates subscription API calls that would fail without env keys.


def key_id() -> str | None:
    return os.environ.get("RAZORPAY_KEY_ID") or None


def key_secret() -> str | None:
    return os.environ.get("RAZORPAY_KEY_SECRET") or None


def webhook_secret() -> str | None:
    return os.environ.get("RAZORPAY_WEBHOOK_SECRET") or None


def _effective_field_present(field: str, env_name: str) -> bool:
    """Whether one key field is present as checkout sees it: the env
    var first, else the admin-panel secret file. Boolean only — the
    value is never returned or logged. (Lazy import: payments.py
    does not import this module, so there is no cycle.)"""
    if (os.environ.get(env_name) or "").strip():
        return True
    try:
        from .payments import _secret_path
        with open(_secret_path("razorpay"), encoding="utf-8") as f:
            return bool(str(json.load(f).get(field) or "").strip())
    except (OSError, ValueError, AttributeError):
        return False


def is_configured() -> bool:
    """True only when ALL THREE env vars are set. This gates the
    subscription API + webhook verification, which read env keys
    directly — it is NOT the checkout view (see status())."""
    return bool(key_id() and key_secret() and webhook_secret())


def status() -> dict:
    """What the admin panel shows: configured / not-configured only.
    Never a key value. "configured" is the checkout view — the same
    check order creation uses (env first, then the admin-panel key
    file). The webhook secret has no admin-panel field, so
    webhook_secret_present is env-only and reported separately."""
    key_id_present = _effective_field_present("key_id", "RAZORPAY_KEY_ID")
    key_secret_present = _effective_field_present("key_secret", "RAZORPAY_KEY_SECRET")
    return {
        "gateway": "razorpay",
        "configured": bool(key_id_present and key_secret_present),
        "key_id_present": key_id_present,
        "key_secret_present": key_secret_present,
        "webhook_secret_present": bool(webhook_secret()),
        "plans_synced": len(_load_rzplans()["plans"]),
    }


# --- Stores -----------------------------------------------------------------

def _load(path: Path, key: str) -> dict:
    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) and key in data else {key: []}
        except (json.JSONDecodeError, OSError):
            return {key: []}
    return {key: []}


def _save(path: Path, store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, path)


def _load_subs() -> dict:
    return _load(SUBS_PATH, "subscriptions")


def _load_payments() -> dict:
    return _load(PAYMENTS_PATH, "payments")


def _load_events() -> dict:
    return _load(EVENTS_PATH, "events")


def _load_credit_tx() -> dict:
    return _load(CREDIT_TX_PATH, "transactions")


def _load_rzplans() -> dict:
    return _load(RZPLANS_PATH, "plans")


def _find_sub_by_rzp_id(subs: list, rzp_id: str) -> dict | None:
    for s in subs:
        if s.get("razorpay_subscription_id") == rzp_id:
            return s
    return None


def _active_sub_for(email: str) -> dict | None:
    email = (email or "").strip().lower()
    for s in _load_subs()["subscriptions"]:
        if s.get("user_id") == email and s.get("status") in ACTIVE_STATUSES:
            return s
    return None


def _record_credit_tx(email: str, kind: str, minutes: float, plan_id: str | None,
                      subscription_id: str | None, payment_id: str | None, ref: str | None) -> dict:
    store = _load_credit_tx()
    tx = {"user_id": email, "kind": kind, "minutes": minutes, "plan_id": plan_id,
          "subscription_id": subscription_id, "payment_id": payment_id,
          "ref": ref, "created_at": _now()}
    store["transactions"].append(tx)
    _save(CREDIT_TX_PATH, store)
    return tx


# --- Razorpay API client ----------------------------------------------------
# httpx with trust_env=False + an explicit proxy (mirrors
# payments._httpx_client): this VM's NO_PROXY list contains
# bracketed IPv6 entries that httpx mis-parses when it reads the
# environment itself. Loopback (the test mock) never uses a proxy.

def _rzp_client(timeout: float = 30.0):
    import httpx

    proxy = None
    proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    verify = os.getenv("SSL_CERT_FILE") or True
    return httpx.Client(timeout=httpx.Timeout(timeout), trust_env=False, proxy=proxy, verify=verify)


def _rzp_request(method: str, path: str, payload: dict | None = None) -> dict:
    """One Razorpay API call (Basic auth with the env-var keys).
    Raises RazorpayError with Razorpay's own message on failure.
    Test mode only: no live keys are ever used here — the keys come
    from the environment, and the user only ever adds TEST keys."""
    kid, secret = key_id(), key_secret()
    if not kid or not secret:
        raise NotConfigured("Razorpay is not configured yet — the admin needs to add the TEST keys (see RAZORPAY_BILLING.md).")
    url = f"{RAZORPAY_API_BASE}{path}"
    # The test mock runs on loopback — no proxy for it.
    host = (urlparse(url).hostname or "").lower()
    import httpx
    if host in ("127.0.0.1", "localhost", "::1"):
        client = httpx.Client(timeout=httpx.Timeout(30.0), trust_env=False, proxy=None)
    else:
        client = _rzp_client()
    with client as c:
        r = c.request(method, url, auth=(kid, secret), json=payload)
    if r.status_code >= 400:
        try:
            err = r.json().get("error", {})
            detail = str(err.get("description") or err.get("code") or r.text or r.status_code)
        except Exception:
            detail = (r.text or "")[:200] or str(r.status_code)
        raise RazorpayError(f"Razorpay refused the request ({r.status_code}): {detail}")
    try:
        return r.json()
    except Exception:
        return {}


# --- Plan sync ---------------------------------------------------------------

def sync_plans() -> dict:
    """Create Razorpay Plans for every fixed-price plan + period +
    currency (INR and USD). Never recreates a plan whose id already
    exists for the CURRENT amount in that currency; a price change
    creates a NEW Razorpay plan (amounts cannot be edited) and
    existing subscribers keep their current price until they change
    plans. Amounts are minor units: paise for INR, cents for USD.
    Returns {"synced": [...], "skipped": [...]}."""
    if not is_configured():
        raise NotConfigured("Razorpay is not configured yet — the admin needs to add the TEST keys first.")
    rzplans = _load_rzplans()
    by_key = {(p.get("plan_slug"), p.get("billing"), (p.get("currency") or "INR")): p
              for p in rzplans["plans"]}
    synced: list[dict] = []
    skipped: list[str] = []
    for plan in plans_mod.load_all_plans():
        if plan.pricing_mode != "fixed":
            skipped.append(f"{plan.slug} (contact — no Razorpay plan)")
            continue
        for billing in ("monthly", "yearly"):
            if billing == "yearly" and not plan.yearly_enabled:
                skipped.append(f"{plan.slug}/yearly (yearly billing off)")
                continue
            for currency in ("INR", "USD"):
                if currency == "INR":
                    amount = int(plan.price_monthly_inr_paise if billing == "monthly"
                                 else (plan.price_yearly_total_inr_paise or 0))
                else:
                    amount = int(plan.price_monthly_usd_cents if billing == "monthly"
                                 else (plan.price_yearly_total_usd_cents or 0))
                if amount <= 0:
                    skipped.append(f"{plan.slug}/{billing}/{currency} (free — no Razorpay plan)")
                    continue
                existing = by_key.get((plan.slug, billing, currency))
                if existing and existing.get("razorpay_plan_id") and int(existing.get("amount_paise") or 0) == amount:
                    synced.append({"slug": plan.slug, "billing": billing, "currency": currency,
                                   "razorpay_plan_id": existing["razorpay_plan_id"], "created": False})
                    continue
                suffix = " USD" if currency == "USD" else ""
                name = f"{plan.name} ({'Monthly' if billing == 'monthly' else 'Yearly'}){suffix}"
                data = _rzp_request("POST", "/plans", {
                    "period": billing, "interval": 1,
                    "item": {"name": name, "amount": amount, "currency": currency,
                             "description": f"ShortSage {plan.name} — {billing} subscription"},
                })
                rzp_id = str(data.get("id") or "")
                if not rzp_id:
                    raise RazorpayError("Razorpay returned no plan id.")
                record = {"plan_slug": plan.slug, "billing": billing, "currency": currency,
                          "razorpay_plan_id": rzp_id, "amount_paise": amount, "created_at": _now()}
                if existing:
                    existing.update(record)
                else:
                    rzplans["plans"].append(record)
                    by_key[(plan.slug, billing, currency)] = record
                _save(RZPLANS_PATH, rzplans)
                # Store the id on the plan record too (the admin page shows it).
                plans_mod.set_razorpay_plan_id(plan.slug, billing, rzp_id, currency)
                synced.append({"slug": plan.slug, "billing": billing, "currency": currency,
                               "razorpay_plan_id": rzp_id, "created": True})
                _audit("razorpay_plan_synced", None, f"{plan.slug}/{billing}/{currency} -> {rzp_id} ({amount} minor units)")
    return {"synced": synced, "skipped": skipped}


def _rzp_plan_id(plan_slug: str, billing: str, currency: str = "INR") -> str | None:
    currency = (currency or "INR").strip().upper()
    for p in _load_rzplans()["plans"]:
        if (p.get("plan_slug") == plan_slug and p.get("billing") == billing
                and (p.get("currency") or "INR") == currency):
            return str(p.get("razorpay_plan_id") or "") or None
    plan = plans_mod.get_plan(plan_slug)
    if plan is None:
        return None
    if currency == "USD":
        return plan.razorpay_plan_id_monthly_usd if billing == "monthly" else plan.razorpay_plan_id_yearly_usd
    return plan.razorpay_plan_id_monthly if billing == "monthly" else plan.razorpay_plan_id_yearly


# --- Subscribe / verify ------------------------------------------------------

def _cancel_unpaid_created(sub_id: str, email: str) -> None:
    """Cancel a subscription that was never paid for, immediately at
    Razorpay (cancel_at_cycle_end: false — it never started a paid
    cycle) and mark it cancelled locally, so the user can subscribe
    to something else. A subscription in status "created" was never
    authorised by the customer, so it can never charge them; the
    checkout that created it is dead once it is cancelled here.
    The gateway cancel is best-effort: if it fails (for example the
    subscription is already gone at Razorpay, or a transient
    network error), the local record is still marked cancelled and
    the failure is audited — an unpaid subscription must never be
    the thing that blocks the user from subscribing."""
    try:
        _rzp_request("POST", f"/subscriptions/{sub_id}/cancel",
                     {"cancel_at_cycle_end": False})
    except Exception as exc:  # noqa: BLE001 — audited, then proceed
        _audit("subscription_unpaid_cancel_failed", email,
               f"gateway cancel of unpaid subscription {sub_id} failed ({exc}); "
               "marked cancelled locally — the subscription was never paid, so it cannot charge")
    store = _load_subs()
    for rec in store["subscriptions"]:
        if rec.get("razorpay_subscription_id") == sub_id:
            rec["status"] = "cancelled"
            rec["cancel_at_cycle_end"] = True
            rec["cancelled_at"] = _now()
            _save_sub(rec)
            break
    _audit("subscription_unpaid_replaced", email,
           f"unpaid subscription {sub_id} cancelled and replaced by a new subscription")


def create_subscription(email: str, plan_slug: str, period: str, currency: str = "INR") -> dict:
    """Create a Razorpay Subscription for a user. The plan, period
    and amount are resolved server-side from the plans store. The
    currency is resolved server-side from the user's locked country
    ("INR" for India, "USD" otherwise) and picks the matching
    Razorpay plan id. The subscription starts as status "created" —
    the plan is granted only when the subscription.activated /
    .charged webhook arrives. Returns the subscription id + the
    public key id for Checkout.

    A user has at most one live subscription. A half-finished
    checkout (status "created") for the SAME plan+period+currency
    is resumed; a half-finished checkout for a DIFFERENT plan or
    period is cancelled and replaced — it was never paid, no money
    was taken, and it can never charge — so the user is never stuck
    behind an unpaid checkout. Only a subscription that is actually
    PAID (activated, charged, authenticated) blocks a new one:
    creating a second live subscription on top of a paid one would
    double-charge them."""
    email = (email or "").strip().lower()
    if not email:
        raise RazorpayError("Sign in required.")
    currency = (currency or "INR").strip().upper()
    if currency not in ("INR", "USD"):
        raise RazorpayError("Currency must be INR or USD.")
    if not is_configured():
        raise NotConfigured("Payments are opening soon — Razorpay is not configured yet.")
    plan = plans_mod.get_plan(plan_slug)
    if plan is None:
        raise RazorpayError(f"Unknown plan: {plan_slug}.")
    if plan.pricing_mode == "contact":
        raise RazorpayError("The Business plan is custom-priced — please contact us for a quote.")
    if not plan.is_active:
        raise RazorpayError("This plan is disabled. Please choose another plan.")
    period = (period or "monthly").strip().lower()
    if period not in ("monthly", "yearly"):
        raise RazorpayError("Billing must be 'monthly' or 'yearly'.")
    if period == "yearly" and not plan.yearly_enabled:
        raise RazorpayError(f"The {plan.name} plan has no yearly billing.")
    existing = _active_sub_for(email)
    if existing is not None:
        if (existing.get("status") == "created"
                and existing.get("plan_id") == plan_slug
                and existing.get("billing_period") == period
                and (existing.get("currency") or "INR") == currency):
            return {"razorpay_subscription_id": existing["razorpay_subscription_id"],
                    "key_id": key_id(), "plan_slug": plan_slug, "period": period,
                    "currency": currency, "status": "created", "resumed": True}
        if existing.get("status") == "created":
            # Unpaid checkout for a different plan/period: cancel it
            # and carry on with the new subscription (see
            # _cancel_unpaid_created). A paid subscription still
            # blocks — replacing it would double-charge.
            _cancel_unpaid_created(existing["razorpay_subscription_id"], email)
        else:
            raise RazorpayError(
                "You already have an active subscription — cancel it first, or change plans from the Billing page.")
    rzp_plan_id = _rzp_plan_id(plan_slug, period, currency)
    if not rzp_plan_id:
        raise RazorpayError("This plan is not synced to Razorpay yet — the admin needs to run 'Sync plans to Razorpay' first.")
    try:
        data = _rzp_request("POST", "/subscriptions", {
            "plan_id": rzp_plan_id,
            "total_count": TOTAL_COUNT[period],
            "customer_notify": 1,
            "notes": {"user_id": email, "plan_id": plan_slug},
        })
    except RazorpayError as e:
        # The gateway refused the order (e.g. a 502) — the user only
        # sees a checkout error, so alert the admin inbox too: without
        # this, a failing gateway is invisible until someone complains.
        _audit("subscription_create_failed", email,
               f"{plan_slug}/{period}/{currency}: {str(e)[:200]}")
        notifications_mod.notify_admin(
            "gateway_error", "Payment gateway failed at checkout",
            f"Razorpay refused a subscription for {email} "
            f"({plan_slug}/{period}/{currency}): {str(e)[:200]} — the user "
            "saw a checkout error. Check /handrika/payments.")
        raise
    rzp_id = str(data.get("id") or "")
    if not rzp_id:
        raise RazorpayError("Razorpay returned no subscription id.")
    store = _load_subs()
    record = {
        "user_id": email, "plan_id": plan_slug,
        "razorpay_subscription_id": rzp_id, "status": "created",
        "billing_period": period, "currency": currency,
        "current_start": None, "current_end": None,
        "cancel_at_cycle_end": False, "pending_plan_id": None,
        "pending_billing_period": None, "failures": 0,
        "created_at": _now(), "updated_at": _now(),
    }
    store["subscriptions"].append(record)
    _save(SUBS_PATH, store)
    _audit("subscription_created", email, f"{plan_slug}/{period}/{currency} -> {rzp_id}")
    return {"razorpay_subscription_id": rzp_id, "key_id": key_id(),
            "plan_slug": plan_slug, "period": period, "currency": currency,
            "status": "created", "resumed": False}


def verify_checkout_signature(payment_id: str, subscription_id: str, signature: str) -> bool:
    """HMAC-SHA256 of "payment_id|subscription_id" with the key
    secret, constant-time. This only CONFIRMS the checkout — it
    never grants the plan (the webhook does that)."""
    secret = key_secret()
    if not secret:
        return False
    payload = f"{payment_id}|{subscription_id}".encode()
    expected = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, (signature or "").strip())


def verify_webhook_signature(raw_body: bytes, signature: str) -> bool:
    """HMAC-SHA256 of the RAW webhook body with the webhook secret,
    constant-time."""
    secret = webhook_secret()
    if not secret:
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, (signature or "").strip())


# --- Webhook handling ---------------------------------------------------------

def _plan_price_minor(plan, billing_period: str, currency: str) -> int:
    """Server-side plan price in minor units, for the invoice
    fallback when the webhook carries no payment entity."""
    if plan is None:
        return 0
    if (billing_period or "monthly") == "yearly":
        if currency == "USD":
            return int(plan.price_yearly_total_usd_cents or 0)
        return int(plan.price_yearly_total_inr_paise or 0)
    if currency == "USD":
        return int(plan.price_monthly_usd_cents or 0)
    return int(plan.price_monthly_inr_paise or 0)


def _create_invoice_for_period(sub: dict, current_start: int, current_end: int,
                               payment: dict | None, event: str) -> None:
    """W4 hook: after a VERIFIED webhook grants a period, create the
    invoice (purchase for subscription.activated, renewal for
    subscription.charged). Best-effort and never raising: a failed
    invoice must never undo a paid grant — the failure is audited
    so it can be backfilled later. Idempotency lives in
    invoices.create_invoice (transaction_id) plus the grant guard
    in _grant_period, so a replayed webhook never invoices twice."""
    try:
        plan = plans_mod.get_plan(sub.get("plan_id"))
        currency = str((payment or {}).get("currency") or sub.get("currency") or "INR").upper()
        amount_minor = int((payment or {}).get("amount") or 0)
        if amount_minor <= 0:
            amount_minor = _plan_price_minor(plan, sub.get("billing_period"), currency)
        txn = str((payment or {}).get("razorpay_payment_id") or "")
        if not txn:
            # No payment entity in the webhook: the period itself is
            # the unique key (one invoice per subscription period).
            txn = f"{sub.get('razorpay_subscription_id')}:{current_start}"
        invoices_mod.create_invoice(
            user_email=str(sub.get("user_id") or ""),
            transaction_id=txn,
            plan_slug=str(sub.get("plan_id") or ""),
            plan_name=str(plan.name) if plan else str(sub.get("plan_id") or ""),
            billing_period=str(sub.get("billing_period") or "monthly"),
            amount_major=amount_minor / 100,
            currency=currency,
            start_date=invoices_mod.epoch_to_date(current_start),
            expiry_date=invoices_mod.epoch_to_date(current_end),
            kind="purchase" if event == "subscription.activated" else "renewal",
        )
    except Exception as e:  # noqa: BLE001 — audited, never breaks the grant
        _audit("invoice_failed", str(sub.get("user_id") or ""),
               f"{event} {sub.get('razorpay_subscription_id')}: {str(e)[:200]}")


def _create_invoice_for_topup(pending: dict, pack, valid_days: int) -> None:
    """W4 hook: after a VERIFIED top-up webhook grants the minutes,
    create the invoice. Same best-effort rule as above: never raises,
    failure is audited. The invoice goes to the paying user (the
    workspace owner receives the minutes for a workspace top-up;
    the payer holds the receipt)."""
    try:
        currency = str(pending.get("currency") or "INR").upper()
        amount_minor = int(pending.get("amount_minor") or pending.get("amount_paise") or 0)
        txn = str(pending.get("razorpay_payment_id") or pending.get("razorpay_order_id") or "")
        today = datetime.now(timezone.utc).date()
        invoices_mod.create_invoice(
            user_email=str(pending.get("user_id") or ""),
            transaction_id=txn,
            plan_slug=str(getattr(pack, "id", None) or "topup-60"),
            plan_name=str(getattr(pack, "name", None) or "Top-up 60 minutes"),
            billing_period="one-time",
            amount_major=amount_minor / 100,
            currency=currency,
            start_date=today.isoformat(),
            expiry_date=(today + timedelta(days=int(valid_days or 180))).isoformat(),
            kind="topup",
        )
    except Exception as e:  # noqa: BLE001 — audited, never breaks the grant
        _audit("invoice_failed", str(pending.get("user_id") or ""),
               f"top-up order {pending.get('razorpay_order_id')}: {str(e)[:200]}")


def _grant_period(sub: dict, current_start: int, current_end: int, payment: dict | None) -> bool:
    """Grant the plan's processing minutes for one period. Returns
    True when minutes were granted, False when this period was
    already granted (idempotency — the period key is
    subscription_id:current_start). The minutes themselves come
    from the plan's monthly allowance, which refreshes on the
    calendar-month reset — so this records the grant in the ledger
    (no double-counting) and sets the user's plan."""
    period_key = f"{sub['razorpay_subscription_id']}:{current_start}"
    txs = _load_credit_tx()["transactions"]
    if any(t.get("ref") == period_key and t.get("kind") == "plan_renewal" for t in txs):
        return False
    plan = plans_mod.get_plan(sub["plan_id"])
    minutes = int(plan.processing_minutes_per_month) if plan else 0
    credits_mod.record_period_grant(sub["user_id"], sub["plan_id"], minutes, 0, period=period_key)
    _record_credit_tx(sub["user_id"], "plan_renewal", float(minutes), sub["plan_id"],
                      sub["razorpay_subscription_id"],
                      (payment or {}).get("razorpay_payment_id"), period_key)
    subscriptions_mod.set_plan(sub["user_id"], sub["plan_id"], sub["billing_period"])
    return True


def _record_payment(email: str, subscription_id: str | None, payment_entity: dict,
                    status: str, failure_reason: str | None = None) -> dict:
    store = _load_payments()
    pid = str(payment_entity.get("id") or "")
    existing = next((p for p in store["payments"] if p.get("razorpay_payment_id") == pid), None) if pid else None
    if existing is not None:
        existing["status"] = status
        if failure_reason:
            existing["failure_reason"] = failure_reason
        _save(PAYMENTS_PATH, store)
        return existing
    record = {
        "user_id": email, "subscription_id": subscription_id,
        "razorpay_payment_id": pid or None,
        "razorpay_order_id": str(payment_entity.get("order_id") or "") or None,
        "amount_paise": int(payment_entity.get("amount") or 0),
        "currency": str(payment_entity.get("currency") or "INR"),
        "status": status,
        "method": str(payment_entity.get("method") or "") or None,
        "failure_reason": failure_reason,
        "created_at": _now(),
    }
    store["payments"].append(record)
    _save(PAYMENTS_PATH, store)
    return record


def handle_webhook(raw_body: bytes, headers: dict) -> dict:
    """Handle one Razorpay webhook delivery. Verifies the signature
    first (a bad signature is a PaymentError -> 401 and nothing
    happens), then processes idempotently by X-Razorpay-Event-Id:
    a duplicate delivery returns {"duplicate": True} and grants
    nothing twice. Returns {"event": ..., "status": ...}."""
    signature = ""
    event_id = ""
    for k, v in (headers or {}).items():
        lk = str(k).lower()
        if lk == "x-razorpay-signature":
            signature = str(v)
        elif lk == "x-razorpay-event-id":
            event_id = str(v)
    if not verify_webhook_signature(raw_body, signature):
        raise PaymentError("Bad Razorpay webhook signature.")
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise RazorpayError("Webhook body is not valid JSON.")
    event = str(payload.get("event") or "")
    if not event_id:
        event_id = str(payload.get("id") or "")
    if not event_id:
        raise RazorpayError("Webhook has no event id.")
    events = _load_events()
    if any(e.get("razorpay_event_id") == event_id for e in events["events"]):
        return {"event": event, "status": "duplicate", "razorpay_event_id": event_id}
    events["events"].append({
        "razorpay_event_id": event_id, "event_type": event, "payload": payload,
        "processed_at": _now(), "status": "processing",
    })
    _save(EVENTS_PATH, events)
    try:
        result = _dispatch_webhook(event, payload)
    except Exception as e:  # noqa: BLE001 — recorded, never leaks a secret
        events = _load_events()
        for ev in events["events"]:
            if ev.get("razorpay_event_id") == event_id:
                ev["status"] = "error"
                ev["error"] = str(e)[:300]
        _save(EVENTS_PATH, events)
        _audit("webhook_error", None, f"{event} {event_id}: {str(e)[:200]}")
        # The event row + audit log record the failure, but nobody
        # watches those — alert the admin inbox too, so a grant that
        # never lands (paid user, no plan) is noticed. Razorpay
        # retries a failed delivery, so a persistent failure adds one
        # row per retry (bounded by the notification store's prune).
        notifications_mod.notify_admin(
            "webhook_error", "Payment webhook failed",
            f"Razorpay {event} {event_id} failed to process: "
            f"{str(e)[:200]} — the event is logged in /handrika/payments; "
            "Razorpay will retry delivery.")
        raise
    events = _load_events()
    for ev in events["events"]:
        if ev.get("razorpay_event_id") == event_id:
            ev["status"] = "processed"
    _save(EVENTS_PATH, events)
    _audit("webhook_processed", None, f"{event} {event_id}")
    # "status" goes last on purpose: the dispatch result also carries
    # a "status" key (e.g. "active") and must not clobber "processed".
    return {"event": event, "razorpay_event_id": event_id, **result, "status": "processed"}


def _sub_entity(payload: dict) -> dict:
    return (payload.get("payload") or {}).get("subscription", {}).get("entity", {}) or {}


def _payment_entity(payload: dict) -> dict:
    return (payload.get("payload") or {}).get("payment", {}).get("entity", {}) or {}


def _save_sub(sub: dict) -> None:
    store = _load_subs()
    for i, s in enumerate(store["subscriptions"]):
        if s.get("razorpay_subscription_id") == sub.get("razorpay_subscription_id"):
            sub["updated_at"] = _now()
            store["subscriptions"][i] = sub
            break
    _save(SUBS_PATH, store)


def _grant_topup_by_order_id(order_id: str, email: str,
                             pay_entity: dict | None) -> dict | None:
    """Grant a pending top-up for a Razorpay order id (shared by
    payment.captured and order.paid). Returns the dispatch result,
    or None when there is no pending top-up for the order."""
    if not order_id:
        return None
    payments = _load_payments()["payments"]
    pending = next((p for p in payments
                    if p.get("razorpay_order_id") == order_id
                    and p.get("subscription_id") is None
                    and p.get("status") in ("created", "verified")), None)
    if pending is None:
        return None
    if pay_entity:
        _record_payment(email or pending["user_id"], None, pay_entity, "captured")
        pending = dict(pending)
        pending["razorpay_payment_id"] = pay_entity.get("id") or pending.get("razorpay_payment_id")
    granted = _grant_topup_for_order(pending)
    return {"topup": order_id, "minutes_granted": granted}


def _dispatch_webhook(event: str, payload: dict) -> dict:
    """Route one verified webhook event. Returns a small summary
    (never a secret). Unknown event types are recorded and ignored."""
    sub_entity = _sub_entity(payload)
    pay_entity = _payment_entity(payload)
    rzp_id = str(sub_entity.get("id") or pay_entity.get("subscription_id") or "")
    subs = _load_subs()["subscriptions"]
    sub = _find_sub_by_rzp_id(subs, rzp_id) if rzp_id else None
    email = (sub or {}).get("user_id") or str((sub_entity.get("notes") or {}).get("user_id") or "")

    if event == "subscription.authenticated":
        if sub is None:
            return {"ignored": "unknown subscription"}
        sub["status"] = "authenticated"
        _save_sub(sub)
        return {"subscription": rzp_id, "status": "authenticated"}

    if event in ("subscription.activated", "subscription.charged"):
        if sub is None:
            return {"ignored": "unknown subscription"}
        current_start = int(sub_entity.get("current_start") or 0)
        current_end = int(sub_entity.get("current_end") or 0)
        sub["status"] = "active"
        sub["failures"] = 0
        if current_start:
            sub["current_start"] = current_start
        if current_end:
            sub["current_end"] = current_end
        _save_sub(sub)
        payment = None
        if pay_entity:
            payment = _record_payment(email, rzp_id, pay_entity, "captured")
        granted = False
        if current_start:
            granted = _grant_period(sub, current_start, current_end, payment)
        if granted:
            # W4: invoice only after the verified webhook granted the
            # period — never from a client callback, never before
            # verification. A replayed webhook grants nothing twice,
            # so it invoices nothing twice either.
            _create_invoice_for_period(sub, current_start, current_end, payment, event)
        return {"subscription": rzp_id, "status": "active", "minutes_granted": granted}

    if event == "payment.failed":
        # Top-up failure first: a failed payment for a pending
        # top-up order marks the order failed and notifies the
        # user (no subscription logic runs for it).
        failed_order_id = str(pay_entity.get("order_id") or "")
        if failed_order_id:
            topup_row = topups_mod.get_order_by_razorpay_id(failed_order_id)
            if topup_row is not None and (topup_row.get("status") or "") in ("created", "verified"):
                reason = str(((pay_entity.get("error") or {}).get("description")
                              or pay_entity.get("error_reason") or "Payment failed"))
                topups_mod.mark_order_failed(failed_order_id)
                store = _load_payments()
                for p in store["payments"]:
                    if p.get("razorpay_order_id") == failed_order_id:
                        p["status"] = "failed"
                        p["failure_reason"] = reason
                _save(PAYMENTS_PATH, store)
                user = str(topup_row.get("user_id") or email or "")
                if user:
                    notifications_mod.notify_user(
                        user, "payment_failed", "Your top-up payment failed",
                        "Your top-up payment did not go through. No minutes were added "
                        "and you were not charged. Please try again.",
                        link="/dashboard/upgrade")
                return {"topup": failed_order_id, "status": "failed"}
        if pay_entity:
            reason = str(((pay_entity.get("error") or {}).get("description") or pay_entity.get("error_reason") or "Payment failed"))
            _record_payment(email, rzp_id or None, pay_entity, "failed", failure_reason=reason)
        if sub is not None:
            sub["failures"] = int(sub.get("failures") or 0) + 1
            _save_sub(sub)
        if email:
            notifications_mod.notify_user(
                email, "payment_failed", "Your payment failed",
                "Your ShortSage subscription payment did not go through. Please update your payment method — your plan stays active until the current period ends.",
                link="/dashboard/upgrade")
        return {"subscription": rzp_id, "status": "failed"}

    if event == "payment.captured":
        # Top-up confirmation: a captured payment whose order_id
        # matches a pending top-up order grants the pack minutes
        # exactly once. A subscription payment has no pending top-up
        # order and is ignored here (its grant comes from
        # subscription.charged, keyed by period).
        result = _grant_topup_by_order_id(str(pay_entity.get("order_id") or ""),
                                          email, pay_entity or None)
        return result if result is not None else {"ignored": "no pending top-up for this order"}

    if event == "order.paid":
        # Same grant as payment.captured: a paid order for a
        # pending top-up grants the pack minutes exactly once.
        # (The subscription webhook logic is untouched — this only
        # runs when the order is a pending top-up order.)
        order_entity = (payload.get("payload") or {}).get("order", {}).get("entity", {}) or {}
        result = _grant_topup_by_order_id(
            str(order_entity.get("id") or pay_entity.get("order_id") or ""),
            email, pay_entity or None)
        return result if result is not None else {"ignored": "no pending top-up for this order"}

    if event == "subscription.pending":
        if sub is not None:
            sub["status"] = "pending"
            _save_sub(sub)
        if email:
            notifications_mod.notify_user(
                email, "payment_pending", "Payment pending — update your payment method",
                "Your ShortSage subscription payment is pending. Please update your payment method so the renewal goes through.",
                link="/dashboard/upgrade")
        return {"subscription": rzp_id, "status": "pending"}

    if event == "subscription.halted":
        if sub is not None:
            sub["status"] = "halted"
            sub["cancel_at_cycle_end"] = True
            _save_sub(sub)
        if email:
            notifications_mod.notify_user(
                email, "subscription_halted", "Your subscription was halted",
                "Your ShortSage subscription was halted after repeated failed payments. Your plan stays active until the current period ends, then moves to Free. Update your payment method and resubscribe to keep your plan.",
                link="/dashboard/upgrade")
        return {"subscription": rzp_id, "status": "halted"}

    if event in ("subscription.cancelled", "subscription.completed"):
        if sub is not None:
            sub["status"] = "cancelled" if event == "subscription.cancelled" else "completed"
            sub["cancel_at_cycle_end"] = True
            _save_sub(sub)
        return {"subscription": rzp_id, "status": sub["status"] if sub else event}

    if event in ("subscription.paused", "subscription.resumed"):
        if sub is not None:
            sub["status"] = "paused" if event == "subscription.paused" else "active"
            _save_sub(sub)
        return {"subscription": rzp_id, "status": sub["status"] if sub else event}

    if event in ("payment.refunded", "refund.created", "refund.processed"):
        # Recorded and flagged for admin review. Credits are NEVER
        # auto-reversed by a webhook — refunds are admin-only, via
        # the gateway, with credits reversed by the admin.
        refund_entity = (payload.get("payload") or {}).get("refund", {}).get("entity", {}) or pay_entity
        if refund_entity:
            _record_payment(email, rzp_id or None, refund_entity, "refunded")
        _audit("refund_recorded", email or None, f"{event} for {email or rzp_id} — needs admin review")
        if email:
            notifications_mod.notify_admin(
                "refund_received", "A refund was recorded",
                f"Razorpay {event} for {email or rzp_id} — review it in /handrika/payments before reversing any minutes.")
        return {"subscription": rzp_id, "status": "refund_recorded"}

    return {"ignored": f"unhandled event {event}"}


def _grant_topup_for_order(pending: dict) -> bool:
    """Grant a top-up's minutes once, keyed by its order id. The
    pack (minutes + validity) comes from the topup_packs store.
    Task 3: the minutes land as exactly one minute_bucket
    (credits.grant_topup is bucket-backed now), the topup_orders
    row is marked paid, and the bucket is linked to the payment.
    Eligibility is re-checked here: if the plan ended between
    order and payment, nothing is granted — the order is marked
    refund_pending and the admin is notified (the money stays
    safe). Idempotency: the credit-tx ref (Razorpay order id) and
    the bucket ref (our order id) both dedupe, so a duplicate
    webhook — same event or a second event for the same order —
    never grants twice."""
    order_id = pending.get("razorpay_order_id")
    txs = _load_credit_tx()["transactions"]
    if any(t.get("ref") == order_id and t.get("kind") == "topup" for t in txs):
        return False
    order_row = topups_mod.get_order_by_razorpay_id(str(order_id or ""))
    if order_row is not None and (order_row.get("status") or "") == "paid":
        return False
    receipt = str((order_row or {}).get("id") or order_id or "")
    email = str(pending.get("user_id") or "")
    # Phase 7: a workspace top-up grants against the OWNER's plan
    # and lands in the ws: bucket, never on the buyer.
    ws_id = (order_row or {}).get("workspace_id")
    grant_owner_email = email
    if ws_id:
        try:
            from . import workspaces as workspaces_mod

            _ws = workspaces_mod.get_workspace(ws_id)
            if _ws is not None:
                grant_owner_email = _ws["owner_email"]
        except Exception:
            pass
    eligible, _code, _message = topups_mod.check_eligible(grant_owner_email)
    if not eligible:
        topups_mod.mark_order_refund_pending(str(order_id or ""))
        store = _load_payments()
        for p in store["payments"]:
            if p.get("razorpay_order_id") == order_id:
                p["status"] = "refund_pending"
        _save(PAYMENTS_PATH, store)
        _audit("topup_grant_refused", email,
               f"top-up order {order_id} not granted — plan ended before payment; marked for refund")
        notifications_mod.notify_admin(
            "topup_refund_needed", "Top-up needs a refund",
            f"Top-up order {order_id} for {email} was paid but the plan ended before "
            "payment, so no minutes were granted. Refund it from /handrika/payments.")
        return False
    pack = topup_packs_mod.get_pack(str(pending.get("pack_id") or "topup-60")) or topup_packs_mod.get_pack("topup-60")
    minutes = int(pack.minutes) if pack else 60
    valid_days = int(pack.valid_days) if pack else 180
    expires_at = _now() + valid_days * 24 * 60 * 60
    if ws_id:
        # Workspace purchase: one ws: bucket, deduped by the order
        # receipt — a duplicate webhook never grants twice.
        topups_mod.create_bucket(f"ws:{ws_id}", "topup", float(minutes),
                                 expires_at, pack_id=str(pack.id) if pack else None,
                                 reason="Razorpay top-up", ref=receipt)
        _audit("workspace_topup_purchased", grant_owner_email,
               f"workspace {ws_id} top-up {minutes} minutes (order {order_id})")
    else:
        credits_mod.grant_topup(email, float(minutes), "Razorpay top-up",
                                ref=receipt, expires_at=expires_at,
                                pack_id=str(pack.id) if pack else None)
    _record_credit_tx(email, "topup", float(minutes), None, None,
                      pending.get("razorpay_payment_id"), order_id)
    payment_id = str(pending.get("razorpay_payment_id") or "")
    topups_mod.mark_order_paid(str(order_id or ""), payment_id or None)
    if payment_id:
        topups_mod.set_bucket_payment(receipt, payment_id)
    store = _load_payments()
    for p in store["payments"]:
        if p.get("razorpay_order_id") == order_id:
            p["status"] = "granted"
    _save(PAYMENTS_PATH, store)
    # W4: invoice only after the verified webhook granted the top-up
    # minutes — never from a client callback, never before the
    # payment.captured / order.paid verification above.
    _create_invoice_for_topup(pending, pack, valid_days)
    return True


def refund_payment(payment_id: str, amount_paise: int | None = None) -> dict:
    """Create a Razorpay refund for a captured payment (admin
    top-up refunds). TEST mode only — same keys as everything
    else here. Returns Razorpay's refund object."""
    payload: dict = {}
    if amount_paise is not None:
        payload["amount"] = int(amount_paise)
    return _rzp_request("POST", f"/payments/{payment_id}/refunds", payload)


# --- Cancel / change plan ----------------------------------------------------

def cancel(email: str, subscription_id: str | None = None) -> dict:
    """Cancel at the end of the current cycle. The plan stays active
    until the period ends — the downgrade job moves the user to Free
    then. Never cancels at the gateway silently: Razorpay is told
    (cancel_at_cycle_end) so it stops charging."""
    email = (email or "").strip().lower()
    sub = None
    if subscription_id:
        sub = _find_sub_by_rzp_id(_load_subs()["subscriptions"], subscription_id)
        if sub is not None and sub.get("user_id") != email:
            raise RazorpayError("That subscription does not belong to you.")
    if sub is None:
        sub = _active_sub_for(email)
    if sub is None:
        raise RazorpayError("You have no active subscription to cancel.")
    if sub.get("status") in TERMINAL_STATUSES:
        raise RazorpayError("This subscription is already ended.")
    try:
        _rzp_request("POST", f"/subscriptions/{sub['razorpay_subscription_id']}/cancel",
                     {"cancel_at_cycle_end": True})
    except RazorpayError:
        # The gateway call failed (keys revoked, subscription already
        # gone at Razorpay). Record the local intent anyway — the
        # downgrade job enforces it at period end — and say so.
        _audit("cancel_gateway_failed", email, f"{sub['razorpay_subscription_id']} — local cancel recorded anyway")
    sub["cancel_at_cycle_end"] = True
    _save_sub(sub)
    _audit("subscription_cancelled", email, f"{sub['razorpay_subscription_id']} (at cycle end)")
    return {"razorpay_subscription_id": sub["razorpay_subscription_id"],
            "status": sub["status"], "cancel_at_cycle_end": True,
            "current_end": sub.get("current_end")}


def change_plan(email: str, new_plan_slug: str, new_period: str) -> dict:
    """Change plan. Upgrade (a higher monthly price) applies NOW;
    downgrade applies at the cycle end, via Razorpay's
    update-subscription API (schedule_change_at). Returns the
    updated subscription record."""
    email = (email or "").strip().lower()
    sub = _active_sub_for(email)
    if sub is None:
        raise RazorpayError("You have no active subscription — subscribe first.")
    plan = plans_mod.get_plan(new_plan_slug)
    if plan is None:
        raise RazorpayError(f"Unknown plan: {new_plan_slug}.")
    if plan.pricing_mode == "contact":
        raise RazorpayError("The Business plan is custom-priced — please contact us for a quote.")
    if not plan.is_active:
        raise RazorpayError("This plan is disabled. Please choose another plan.")
    new_period = (new_period or "monthly").strip().lower()
    if new_period not in ("monthly", "yearly"):
        raise RazorpayError("Billing must be 'monthly' or 'yearly'.")
    if new_period == "yearly" and not plan.yearly_enabled:
        raise RazorpayError(f"The {plan.name} plan has no yearly billing.")
    if new_plan_slug == sub.get("plan_id") and new_period == sub.get("billing_period"):
        raise RazorpayError("That is already your plan and billing period.")
    current_plan = plans_mod.get_plan(sub["plan_id"])
    current_monthly = int(current_plan.price_monthly_inr_paise or 0) if current_plan else 0
    new_monthly = int(plan.price_monthly_inr_paise or 0)
    is_upgrade = new_monthly > current_monthly
    rzp_plan_id = _rzp_plan_id(new_plan_slug, new_period)
    if not rzp_plan_id:
        raise RazorpayError("This plan is not synced to Razorpay yet — the admin needs to run 'Sync plans to Razorpay' first.")
    schedule = "now" if is_upgrade else "cycle_end"
    _rzp_request("PATCH", f"/subscriptions/{sub['razorpay_subscription_id']}",
                 {"plan_id": rzp_plan_id, "schedule_change_at": schedule})
    if is_upgrade:
        sub["plan_id"] = new_plan_slug
        sub["billing_period"] = new_period
        sub["pending_plan_id"] = None
        sub["pending_billing_period"] = None
        _save_sub(sub)
        subscriptions_mod.set_plan(email, new_plan_slug, new_period)
        upgrade_ref = f"upgrade:{sub['razorpay_subscription_id']}:{_now()}"
        credits_mod.record_period_grant(email, new_plan_slug,
                                        int(plan.processing_minutes_per_month), 0,
                                        period=upgrade_ref)
        _record_credit_tx(email, "plan_renewal", float(plan.processing_minutes_per_month),
                          new_plan_slug, sub["razorpay_subscription_id"], None,
                          upgrade_ref)
    else:
        sub["pending_plan_id"] = new_plan_slug
        sub["pending_billing_period"] = new_period
        _save_sub(sub)
    _audit("subscription_changed", email,
           f"{sub['razorpay_subscription_id']} -> {new_plan_slug}/{new_period} ({schedule})")
    return {"razorpay_subscription_id": sub["razorpay_subscription_id"],
            "plan_id": sub["plan_id"], "billing_period": sub["billing_period"],
            "pending_plan_id": sub.get("pending_plan_id"),
            "pending_billing_period": sub.get("pending_billing_period"),
            "applies": "now" if is_upgrade else "cycle_end"}


# --- Top-up -------------------------------------------------------------------

def create_topup(email: str, pack_id: str = "topup-60", workspace_id: str | None = None) -> dict:
    """Create a Razorpay Order for a top-up pack. The pack (price,
    minutes, validity) comes from the topup_packs store; the price
    is in the user's currency. Eligibility is enforced server-side
    (topups.check_eligible: active paid subscription, or the admin
    allow_topup flag for Business) — Free / expired / halted users
    get TOPUP_NOT_ALLOWED. The receipt is our topup_orders row id.
    Returns the order id + the public key id for Checkout. The
    minutes are added only after the payment.captured / order.paid
    webhook (see _grant_topup_for_order). With workspace_id the
    eligibility check runs against the workspace OWNER's plan and
    the minutes are granted to the workspace bucket (ws: key), never
    to the buyer — the buyer may be any Owner/Admin member."""
    email = (email or "").strip().lower()
    if not is_configured():
        raise NotConfigured("Payments are opening soon — Razorpay is not configured yet.")
    pack = topup_packs_mod.get_pack(pack_id) or topup_packs_mod.get_pack("topup-60")
    if pack is None:
        raise RazorpayError(f"Unknown top-up pack: {pack_id}.")
    eligibility_email = email
    if workspace_id:
        from . import workspaces as workspaces_mod

        ws = workspaces_mod.get_workspace(workspace_id)
        if ws is None:
            raise RazorpayError("WORKSPACE_NOT_FOUND: No workspace with that id.")
        eligibility_email = ws["owner_email"]
    if pack.paid_plans_only:
        eligible, code, message = topups_mod.check_eligible(eligibility_email)
        if not eligible:
            raise RazorpayError(f"{code or 'TOPUP_NOT_ALLOWED'}: {message or topups_mod.TOPUP_NOT_ALLOWED_MSG}")
    from . import country as country_mod
    record = country_mod.get_country(email)
    currency = country_mod.currency_for_country(record["country"]) if record else "INR"
    amount = pack.price_minor(currency)
    receipt = f"topup_{uuid.uuid4().hex[:12]}"
    try:
        data = _rzp_request("POST", "/orders", {
            "amount": amount, "currency": currency, "receipt": receipt,
            "notes": {"user_id": email, "pack_id": pack.id,
                      **({"workspace_id": workspace_id} if workspace_id else {})},
        })
    except RazorpayError as e:
        # Same gap as subscription creation: a gateway refusal at
        # top-up order time is user-visible only without this alert.
        _audit("topup_order_create_failed", email,
               f"{pack.id} ({amount} {currency}): {str(e)[:200]}")
        notifications_mod.notify_admin(
            "gateway_error", "Payment gateway failed at checkout",
            f"Razorpay refused a top-up order for {email} "
            f"({pack.id}, {amount} {currency}): {str(e)[:200]} — the user "
            "saw a checkout error. Check /handrika/payments.")
        raise
    order_id = str(data.get("id") or "")
    if not order_id:
        raise RazorpayError("Razorpay returned no order id.")
    store = _load_payments()
    store["payments"].append({
        "user_id": email, "subscription_id": None, "pack_id": pack.id,
        "razorpay_payment_id": None, "razorpay_order_id": order_id,
        "amount_paise": amount if currency == "INR" else amount,
        "amount_minor": amount, "currency": currency, "status": "created",
        "method": None, "failure_reason": None, "created_at": _now(),
        "workspace_id": workspace_id,
    })
    _save(PAYMENTS_PATH, store)
    topups_mod.create_order(receipt, email, pack.id, order_id, amount, currency,
                            workspace_id=workspace_id)
    _audit("topup_order_created", email, f"{pack.id} {order_id} ({amount} {currency})"
           + (f" workspace {workspace_id}" if workspace_id else ""))
    return {"order_id": receipt, "razorpay_order_id": order_id, "key_id": key_id(),
            "amount_minor": amount, "currency": currency, "pack_id": pack.id,
            "minutes": pack.minutes, "valid_days": pack.valid_days}


def verify_topup_signature(payment_id: str, order_id: str, signature: str) -> bool:
    """HMAC-SHA256 of "order_id|payment_id" with the key secret,
    constant-time. Confirms the checkout only — the minutes are
    added by the payment.captured webhook, never here. (Razorpay
    order signatures are order-first; the subscription signature
    is payment-first — do not mix them up.)"""
    secret = key_secret()
    if not secret:
        return False
    payload = f"{order_id}|{payment_id}".encode()
    expected = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, (signature or "").strip())


def confirm_topup_payment(email: str, payment_id: str, order_id: str) -> dict:
    """Record a verified top-up checkout (payment received,
    activating). The minutes are still only added by the
    payment.captured webhook — this just marks the order verified
    so the UI can poll honestly."""
    email = (email or "").strip().lower()
    store = _load_payments()
    pending = next((p for p in store["payments"]
                    if p.get("razorpay_order_id") == order_id
                    and p.get("subscription_id") is None
                    and p.get("status") == "created"), None)
    if pending is None:
        raise RazorpayError("No pending top-up order with that id.")
    if pending.get("user_id") != email:
        raise RazorpayError("That top-up order does not belong to you.")
    pending["razorpay_payment_id"] = payment_id
    pending["status"] = "verified"
    _save(PAYMENTS_PATH, store)
    return {"razorpay_order_id": order_id, "status": "verified",
            "detail": "Payment received — your minutes are added once the payment is confirmed."}


# --- Billing view + scheduled job ---------------------------------------------

def get_billing_me(email: str) -> dict:
    """Current plan, subscription status, next billing date, payment
    history and any warnings — everything the Billing page shows."""
    email = (email or "").strip().lower()
    sub = subscriptions_mod.get_subscription(email)
    plan = plans_mod.get_plan(sub.get("plan_slug") or subscriptions_mod.FREE_PLAN)
    rzp_sub = _active_sub_for(email)
    if rzp_sub is None:
        # A terminal subscription (cancelled/halted) — and a past-due
        # one — still shows until its period ends.
        for s in _load_subs()["subscriptions"]:
            if s.get("user_id") == email and (
                    s.get("status") in TERMINAL_STATUSES or s.get("status") == "past_due"):
                rzp_sub = s
                break
    payments = [p for p in _load_payments()["payments"] if p.get("user_id") == email]
    payments.sort(key=lambda p: int(p.get("created_at") or 0), reverse=True)
    warnings: list[str] = []
    if rzp_sub is not None:
        if rzp_sub.get("status") == "pending":
            warnings.append("Payment pending, update your payment method")
        if rzp_sub.get("status") == "halted":
            warnings.append("Your subscription was halted after repeated failed payments. It stays active until the period ends, then moves to Free.")
        if rzp_sub.get("status") == "past_due":
            warnings.append("Your last renewal payment did not go through. Update your payment method to keep your plan.")
        if rzp_sub.get("cancel_at_cycle_end"):
            warnings.append("Auto-renew is off — your plan stays active until the period ends, then moves to Free.")
        if rzp_sub.get("pending_plan_id"):
            warnings.append(f"Your plan changes to {rzp_sub['pending_plan_id']} at the end of the current period.")
    return {
        "email": email,
        "plan_slug": sub.get("plan_slug"),
        "plan_name": plan.name if plan else sub.get("plan_slug"),
        "billing": sub.get("billing"),
        "period_start": sub.get("period_start"),
        "period_end": sub.get("period_end"),
        "subscription": rzp_sub,
        "next_billing_date": (rzp_sub or {}).get("current_end"),
        "warnings": warnings,
        "payments": payments[:20],
        "razorpay_configured": is_configured(),
    }


def _rzp_subscription_status(rzp_id: str) -> str | None:
    """Server-side status check for one subscription (the job's
    backstop when no webhook arrived). Returns the Razorpay status
    or None on any failure (never raises — the job must not die)."""
    try:
        data = _rzp_request("GET", f"/subscriptions/{rzp_id}")
        return str(data.get("status") or "")
    except Exception:
        return None


def run_downgrade_job() -> dict:
    """The scheduled downgrade job: users whose period ended with
    no successful renewal move to Free. Also applies pending
    downgrades at the cycle end. A subscription that is past its
    period end with no renewal event is checked against Razorpay
    first (server-side status check) — it is only downgraded when
    Razorpay says it is halted / cancelled / completed, or when
    the period ended and the gateway has not renewed it. Returns a
    summary. Never raises."""
    now = _now()
    downgraded: list[str] = []
    past_due: list[str] = []
    applied_pending: list[str] = []
    errors: list[str] = []
    for sub in list(_load_subs()["subscriptions"]):
        email = sub.get("user_id") or ""
        current_end = int(sub.get("current_end") or 0)
        status = str(sub.get("status") or "")
        try:
            # Pending downgrade at the cycle end.
            if sub.get("pending_plan_id") and current_end and current_end <= now:
                pending_plan = str(sub["pending_plan_id"])
                pending_billing = str(sub.get("pending_billing_period") or "monthly")
                subscriptions_mod.set_plan(email, pending_plan, pending_billing)
                sub["plan_id"] = pending_plan
                sub["billing_period"] = pending_billing
                sub["pending_plan_id"] = None
                sub["pending_billing_period"] = None
                _save_sub(sub)
                applied_pending.append(email)
                _audit("downgrade_applied", email, f"{pending_plan}/{pending_billing} at cycle end")
                continue
            # Period ended: cancel-at-cycle-end / halted / cancelled /
            # completed -> Free now.
            if current_end and current_end <= now and (
                    sub.get("cancel_at_cycle_end") or status in ("halted", "cancelled", "completed")):
                subscriptions_mod.set_plan(email, subscriptions_mod.FREE_PLAN, "monthly")
                sub["status"] = "ended"
                _save_sub(sub)
                downgraded.append(email)
                _audit("downgraded_to_free", email, f"{sub['razorpay_subscription_id']} period ended")
                continue
            # Period ended with no renewal event and still "active"
            # (or already "past_due" from an earlier run): check
            # Razorpay before deciding. A past_due subscription must
            # be re-checked on every run — otherwise it would sit on
            # the paid plan forever once marked past_due.
            if current_end and current_end <= now and status in ("active", "past_due"):
                live = _rzp_subscription_status(sub["razorpay_subscription_id"])
                if live in ("halted", "cancelled", "completed"):
                    subscriptions_mod.set_plan(email, subscriptions_mod.FREE_PLAN, "monthly")
                    sub["status"] = "ended"
                    _save_sub(sub)
                    downgraded.append(email)
                    _audit("downgraded_to_free", email, f"{sub['razorpay_subscription_id']} Razorpay says {live}")
                elif live in ("active", "authenticated", "pending", "paused"):
                    sub["status"] = "past_due"
                    _save_sub(sub)
                    past_due.append(email)
                    if email:
                        notifications_mod.notify_user(
                            email, "payment_past_due", "Your renewal payment did not go through",
                            "Your ShortSage plan's billing period ended without a successful renewal. Update your payment method to keep your plan.",
                            link="/dashboard/upgrade")
        except Exception as e:  # noqa: BLE001 — one user must not stop the job
            errors.append(f"{email}: {str(e)[:200]}")
    return {"downgraded": downgraded, "past_due": past_due,
            "applied_pending": applied_pending, "errors": errors}


# --- Admin views ---------------------------------------------------------------

def admin_payments_overview() -> dict:
    """Payments, refunds, failed payments, subscriptions and a plan
    breakdown — everything the admin Payments page shows."""
    payments = _load_payments()["payments"]
    subs = _load_subs()["subscriptions"]
    refunds = [p for p in payments if p.get("status") == "refunded"]
    failed = [p for p in payments if p.get("status") == "failed"]
    by_plan: dict[str, int] = {}
    for s in subs:
        by_plan[str(s.get("plan_id"))] = by_plan.get(str(s.get("plan_id")), 0) + 1
    return {
        "payments": sorted(payments, key=lambda p: int(p.get("created_at") or 0), reverse=True)[:100],
        "refunds": refunds,
        "failed_payments": failed,
        "subscriptions": sorted(subs, key=lambda s: int(s.get("created_at") or 0), reverse=True)[:100],
        "plan_breakdown": by_plan,
        "razorpay_configured": is_configured(),
    }


def list_webhook_events(limit: int = 100) -> list[dict]:
    events = _load_events()["events"]
    events.sort(key=lambda e: int(e.get("processed_at") or 0), reverse=True)
    return events[:limit]


def replay_webhook_event(event_id: str) -> dict:
    """Re-process a recorded webhook event (the admin "Replay"
    button). Safe: the handler is idempotent by event id AND by
    period/order key, so replaying can never double-grant. The
    stored event is marked processed again with a new attempt."""
    events = _load_events()
    record = next((e for e in events["events"] if e.get("razorpay_event_id") == event_id), None)
    if record is None:
        raise RazorpayError(f"Unknown webhook event: {event_id}.")
    # Temporarily drop the idempotency marker so the handler runs
    # the dispatch again (the period/order grant keys still guard
    # against double-granting).
    events["events"] = [e for e in events["events"] if e.get("razorpay_event_id") != event_id]
    _save(EVENTS_PATH, events)
    payload = record.get("payload") or {}
    event = str(record.get("event_type") or payload.get("event") or "")
    result = _dispatch_webhook(event, payload)
    events = _load_events()
    events["events"].append({
        "razorpay_event_id": event_id, "event_type": event, "payload": payload,
        "processed_at": _now(), "status": "processed", "replayed": True,
    })
    _save(EVENTS_PATH, events)
    _audit("webhook_replayed", None, f"{event} {event_id}")
    return {"event": event, "status": "replayed", "razorpay_event_id": event_id, **result}
