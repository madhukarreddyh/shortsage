"""Public API (v1) for ShortSage — STEP 4 (2026-11-25).

Self-serve Business API (user, 2026-11-24 11:37 IST — this WINS over
the 2026-11-24 §3 "admin-only key creation" rule and the 2026-11-23
spec): a customer buys the Business API plan THEMSELVES through the
app payment flow, then creates their OWN API key from their API
access page. Only Business-plan accounts can create keys — anyone
else gets a 404 and the attempt is logged. There is NO manual admin
credit-adding system: API credits/minutes are bought self-serve
(top-up packs / plan minutes through the payment flow) and the
Business wallet shows balance/used/left from real purchases only.
The admin keeps full key control (view / disable / enable / rotate /
revoke, audited) but never adds credits.

Master switch ``public_api_enabled`` defaults OFF (false). When OFF:
every /v1 endpoint returns 404 (no data leaked); the developer
PAGES show "Developer tools coming soon" (frontend, not a 404).
Enabling is admin-only, audited. The flag lives in the shared
feature_flags.json store; this module reads/writes that file
directly (in addition to flags_mod) so it works both before and
after the flag is added to flags.FLAGS by the coordinator — the
coordinator's registration snippet adds it properly; until then
nothing here depends on it being registered.

Server-only (standing rule): every limit, price and minute charge is
resolved server-side. API calls consume processing minutes through
the SAME weekly minutes system as the app (usage_limits) — the API
can never bypass limits. Minutes are charged once, at analyze,
exactly like the app; a render charges no additional minutes.

Keys: shown ONCE at creation, stored only as SHA-256 hash + visible
prefix. Webhook secrets: Fernet-encrypted at rest (connections.py
pattern), HMAC-SHA256 signed deliveries. Nothing secret ever appears
in a response, an error message, or a log line.

Watermark (user, 2026-11-24 §6): API videos DO get the ShortSage
watermark, same plan rules as the app, ON by default. Free plan:
forced ON. Business: ON by default; the customer may switch their
API watermark to their own logo (the paid-plan custom logo) or off,
from their API access page. Burned into pixels at render time by
the same moving-corners filters — see render.trigger_render's
``watermark_plan_slug`` parameter.

Registration (coordinator — this module is NOT imported by main.py
yet; see docs/public-api-registration-snippets.md for the exact
snippets): ``app.include_router(api_v1.router)`` plus the
``public_api_enabled`` flag entry in flags.py plus the production
docs switch in the FastAPI constructor.

Storage: ``backend/data/public_api.json`` (env override
``SHORTSAGE_PUBLIC_API_DATA_DIR``), mode 0600. In production this
moves to Postgres + a secrets store, like every other JSON store
in this codebase.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import admin_audit as admin_audit_mod
from . import admin_auth as admin_auth_mod
from . import analysis as analysis_mod
from . import ban_cache as ban_cache_mod
from . import hybrid_stt as hybrid_stt_mod
from . import connections as connections_mod
from . import credits as credits_mod
from . import flags as flags_mod
from . import projects as projects_mod
from . import anticheat as anticheat_mod
from . import progress as progress_mod
from . import pro_wait as pro_wait_mod
from . import render as render_mod
from . import subscriptions as subscriptions_mod
from . import supabase_auth as supabase_auth_mod
from . import uploads as uploads_mod
from . import usage_limits as usage_limits_mod
from . import user_bans as user_bans_mod

logger = logging.getLogger("shortsage.public_api")

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_PUBLIC_API_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "public_api.json"
FLAGS_STORE_PATH = DATA_DIR / "feature_flags.json" if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data" / "feature_flags.json"

FLAG_NAME = "public_api_enabled"
BUSINESS_PLAN_SLUG = "enterprise"  # the "Business" plan
KEY_PREFIX = "sk_live_"
API_RATE_LIMIT = 120          # requests per minute per API key
API_RATE_WINDOW = 60
KEY_CREATE_LIMIT = 5          # key creations per hour per user
KEY_CREATE_WINDOW = 3600
MAX_EVENTS = 5000             # analytics events kept (ring buffer)
MAX_IDEMPOTENCY = 1000
IDEMPOTENCY_TTL = 24 * 3600

SCOPES = ("videos:read", "videos:write", "wallet:read", "analytics:read", "webhooks:manage")
WEBHOOK_EVENTS = ("video.analyzed", "clip.rendered", "clip.failed", "webhook.test")

COMING_SOON = "Developer tools coming soon"


# --- production detection ---------------------------------------------------
# This codebase had NO production detection before this module (no
# ENVIRONMENT / SHORTSAGE_ENV read anywhere). The rule the
# coordinator wires into main.py's FastAPI constructor is: production
# <=> SHORTSAGE_ENV (or ENVIRONMENT) is "production" / "prod". In
# production /docs + /redoc + /openapi.json are DISABLED
# (docs_url=None, redoc_url=None, openapi_url=None); the public
# schema is served instead from /api/developers/openapi.json (this
# router) and rendered by the /developers page with no third-party
# scripts.

def is_production() -> bool:
    return (os.getenv("SHORTSAGE_ENV") or os.getenv("ENVIRONMENT") or "").strip().lower() in ("production", "prod")


# --- store --------------------------------------------------------------------

_LOCK = threading.RLock()


def _empty_store() -> dict:
    return {
        "keys": [], "webhooks": [], "events": [], "deliveries": [],
        "idempotency": [], "audit": [], "fired_jobs": [],
        "pricing": {"price_per_minute_inr_paise": None,
                    "price_per_minute_usd_cents": None,
                    "currency_note": "", "updated_at": None, "updated_by": None},
        "api_watermark": {},  # email -> {"mode": "shortsage"|"custom"|"none"}
    }


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                store = _empty_store()
                store.update(data)
                return store
        except (json.JSONDecodeError, OSError):
            pass
    return _empty_store()


def _save(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STORE_PATH)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _audit(event: str, detail: str, actor: str | None = None) -> None:
    """Local audit trail for API access attempts (denied key creation,
    disabled-key use, admin key actions are ALSO in the admin audit
    log). Never records a full key or a secret."""
    with _LOCK:
        store = _load()
        store.setdefault("audit", []).append(
            {"event": event, "detail": detail, "actor": actor, "at": _now_iso()})
        store["audit"] = store["audit"][-1000:]
        _save(store)


# --- master switch ------------------------------------------------------------

def public_api_enabled() -> bool:
    """True only when the admin has enabled the Public API. Reads the
    shared feature_flags.json directly (the flag may not yet be in
    flags.FLAGS — all_flags() drops unknown names) and merges the
    flags module view. Default: False (ships OFF)."""
    try:
        if FLAGS_STORE_PATH.exists():
            with open(FLAGS_STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            flags = (data or {}).get("flags") or {}
            if FLAG_NAME in flags:
                return bool(flags[FLAG_NAME])
    except (json.JSONDecodeError, OSError):
        pass
    try:
        return bool(flags_mod.all_flags().get(FLAG_NAME, False))
    except Exception:  # noqa: BLE001 - a broken flags store means OFF
        return False


def set_public_api_enabled(enabled: bool, admin_email: str) -> bool:
    """Admin-only enable/disable. Writes the shared flags store
    directly AND through flags_mod.set_flags when the flag is
    registered there. Audited."""
    enabled = bool(enabled)
    with _LOCK:
        flags_data: dict = {"flags": {}}
        try:
            if FLAGS_STORE_PATH.exists():
                with open(FLAGS_STORE_PATH, encoding="utf-8") as f:
                    flags_data = json.load(f) or flags_data
        except (json.JSONDecodeError, OSError):
            flags_data = {"flags": {}}
        if not isinstance(flags_data, dict):
            flags_data = {"flags": {}}
        flags_data.setdefault("flags", {})[FLAG_NAME] = enabled
        FLAGS_STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = FLAGS_STORE_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(flags_data, f, indent=2)
        os.replace(tmp, FLAGS_STORE_PATH)
    try:
        flags_mod.set_flags({FLAG_NAME: enabled})
    except ValueError:
        pass  # flag not yet registered in flags.FLAGS — direct write above stands
    admin_audit_mod.log_admin_event(
        "public_api_enabled" if enabled else "public_api_disabled",
        f"Admin {'enabled' if enabled else 'disabled'} the Public API.",
        admin_email,
    )
    return enabled


def require_public_api() -> None:
    """404 (no data leaked) when the Public API is OFF — for every
    /v1 endpoint AND every key/wallet/analytics page API."""
    if not public_api_enabled():
        raise HTTPException(status_code=404, detail="Not found.")


# --- identity (same rules as main.py — Bearer wins, X-User-Email is a
# local-dev fallback ONLY when no Supabase keys are configured) -----------

def _auth_configured() -> bool:
    return bool(os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_ANON_KEY")
                and os.getenv("SUPABASE_SERVICE_KEY"))


def _identity_email(
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> str:
    if authorization and authorization.startswith("Bearer "):
        if not _auth_configured():
            raise HTTPException(status_code=501, detail="Auth is not configured.")
        try:
            user = supabase_auth_mod.get_user_cached(authorization[len("Bearer "):].strip())
        except supabase_auth_mod.SupabaseAuthError as e:
            raise HTTPException(status_code=e.status, detail=e.detail) from e
        email = (user.get("email") or "").strip().lower()
        if not email or "@" not in email:
            raise HTTPException(status_code=401, detail="Invalid or expired session. Sign in again.")
        _enforce_not_banned(email)
        return email
    if _auth_configured():
        raise HTTPException(status_code=401, detail="Sign in required.")
    email = (x_user_email or "").strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=401, detail="Sign in required.")
    _enforce_not_banned(email)
    return email


def _enforce_not_banned(email: str | None) -> None:
    """A banned or suspended account cannot use the public API.
    Cached ban gate (durable W6) — the message never carries the
    ban reason (redesign 2026-11-27); the wording comes from
    user_bans.banned_message(), which the merge aligned to the
    redesign wording."""
    ban_cache_mod.enforce_not_banned(email)


def _enforce_not_banned_direct(email: str | None) -> None:
    """Direct ban gate (SENSITIVE /v1 actions: render start, API key
    creation): always reads the ban stores, never the cache."""
    ban_cache_mod.enforce_not_banned_direct(email)


def _admin_session_email(request: Request) -> str | None:
    token = request.cookies.get("shortsage-admin")
    if not token:
        return None
    try:
        return admin_auth_mod.verify_admin_session(token)
    except Exception:  # noqa: BLE001 - unreadable session is "not admin"
        return None


def _require_admin(request: Request) -> str:
    """Admin gate, cookie-only (same as main.require_admin)."""
    if not os.getenv("ADMIN_TOKEN"):
        raise HTTPException(status_code=501, detail="Admin access is not configured.")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = (request.headers.get("origin") or "").strip().lower()
        referer = (request.headers.get("referer") or "").strip().lower()
        allowed = {o.strip().lower() for o in os.getenv(
            "CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",") if o.strip()}
        if "*" not in allowed:
            for value in (origin, referer):
                if not value:
                    continue
                if value.split("://", 1)[-1].split("/", 1)[0] not in {
                        o.split("://", 1)[-1].split("/", 1)[0] for o in allowed}:
                    raise HTTPException(status_code=403, detail="Cross-origin admin request refused.")
    email = _admin_session_email(request)
    if not email:
        raise HTTPException(status_code=401, detail="Admin sign-in required.")
    return email


def is_business_api_customer(email: str) -> bool:
    """Business API plan = the 'enterprise' (Business) plan, resolved
    server-side from the subscription — never from a client value."""
    try:
        return subscriptions_mod.effective_plan(email).slug == BUSINESS_PLAN_SLUG
    except Exception:  # noqa: BLE001 - no subscription means not Business
        return False


def _require_business(email: str) -> None:
    """404 (same as a nonexistent route) + logged, for anyone without
    the Business API plan — dashboard, wallet, key creation."""
    if not is_business_api_customer(email):
        _audit("api_access_denied", "Non-Business account attempted a Business API action.", email)
        raise HTTPException(status_code=404, detail="Not found.")


# --- API keys -------------------------------------------------------------------
# Full key: "sk_live_" + 48 hex chars. Stored: SHA-256 hash + visible
# prefix (first 11 chars, e.g. "sk_live_ab"). The full key is returned
# exactly ONCE, in the creation response, and never again anywhere.

def _client_ip(request: Request) -> str | None:
    """The calling IP for actor attribution (X-Forwarded-For first,
    then the direct peer). Mirrors rate_limits.client_ip without
    importing that module here."""
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client else None


def _hash_key(full_key: str) -> str:
    return hashlib.sha256(full_key.encode()).hexdigest()


def _public_key(rec: dict) -> dict:
    """What any list/detail response shows: prefix only, never the
    hash, never the full key."""
    return {
        "id": rec["id"], "name": rec.get("name") or "",
        "prefix": rec.get("prefix") or "", "scopes": list(rec.get("scopes") or []),
        "status": rec.get("status") or "active",
        "owner_email": rec.get("owner_email") or "",
        "created_at": rec.get("created_at"), "last_used_at": rec.get("last_used_at"),
        "usage_count": int(rec.get("usage_count") or 0),
    }


def create_key(owner_email: str, name: str, scopes: list[str] | None = None) -> tuple[dict, str]:
    """Create a key record. Returns (record, full_key) — the caller
    returns full_key exactly once and never stores it."""
    full_key = KEY_PREFIX + secrets.token_hex(24)
    rec = {
        "id": f"key_{uuid.uuid4().hex[:16]}",
        "owner_email": owner_email.strip().lower(),
        "name": (name or "Default key").strip()[:100] or "Default key",
        "prefix": full_key[:11],
        "key_hash": _hash_key(full_key),
        "scopes": sorted(set(scopes or list(SCOPES))),
        "status": "active",
        "created_at": _now_iso(), "last_used_at": None, "usage_count": 0,
    }
    with _LOCK:
        store = _load()
        store.setdefault("keys", []).append(rec)
        _save(store)
    return rec, full_key


def revoke_all_keys_for_user(owner_email: str) -> int:
    """Revoke every active API key owned by one account (ban effect).
    Returns how many keys were revoked."""
    owner_email = (owner_email or "").strip().lower()
    count = 0
    with _LOCK:
        store = _load()
        for rec in store.get("keys") or []:
            if (rec.get("owner_email") or "") == owner_email and rec.get("status") == "active":
                rec["status"] = "revoked"
                count += 1
        if count:
            _save(store)
    return count


def _find_key_by_hash(key_hash: str) -> dict | None:
    with _LOCK:
        for rec in _load().get("keys") or []:
            if hmac.compare_digest(str(rec.get("key_hash") or ""), key_hash):
                return rec
    return None


def _touch_key(rec: dict) -> None:
    with _LOCK:
        store = _load()
        for item in store.get("keys") or []:
            if item["id"] == rec["id"]:
                item["last_used_at"] = _now_iso()
                item["usage_count"] = int(item.get("usage_count") or 0) + 1
                break
        _save(store)


def authenticate_api_key(request: Request) -> dict:
    """Resolve X-API-Key -> key record. 404 when the API is off (no
    leak), 401 on a missing/unknown/revoked key, 403 on a disabled
    key. The key value itself is never logged."""
    require_public_api()
    raw = (request.headers.get("x-api-key") or "").strip()
    if not raw:
        raise HTTPException(status_code=401, detail="Missing API key. Send it in the X-API-Key header.")
    rec = _find_key_by_hash(_hash_key(raw))
    if rec is None:
        raise HTTPException(status_code=401, detail="Invalid API key.")
    if rec.get("status") == "revoked":
        raise HTTPException(status_code=401, detail="Invalid API key.")
    if rec.get("status") != "active":
        raise HTTPException(status_code=403, detail="This API key is disabled.")
    _enforce_not_banned(rec.get("owner_email"))
    _touch_key(rec)
    return rec


def _require_scope(key: dict, scope: str) -> None:
    if scope not in (key.get("scopes") or []):
        raise HTTPException(status_code=403, detail=f"This API key does not have the {scope} scope.")


# --- rate limiting (in-memory token buckets, per key / per user) --------------
# Deliberately separate from rate_limits.py: that module's rules are
# admin-configured per rule key and its Redis bucket needs a rule
# entry; the API's own 120/min/key limit must hold even when no
# admin ever touched the rate-limit config. Same shape as the app's
# limiter (429 + Retry-After), enforced server-side on every /v1 call.

_RATE_BUCKETS: dict[str, list[float]] = {}
_RATE_LOCK = threading.Lock()


def _check_rate(bucket: str, limit: int, window: int) -> None:
    now = time.time()
    with _RATE_LOCK:
        hits = [t for t in _RATE_BUCKETS.get(bucket, []) if t > now - window]
        if len(hits) >= limit:
            retry = max(1, int(window - (now - hits[0])))
            raise HTTPException(status_code=429, detail="Too many requests. Slow down and retry.",
                                headers={"Retry-After": str(retry)})
        hits.append(now)
        _RATE_BUCKETS[bucket] = hits


# --- idempotency ---------------------------------------------------------------
# POSTs honour Idempotency-Key: the same key + same key-owner replays
# the stored response instead of doing the work twice (no double
# upload, no double analyze, no double key). 24h TTL.

def _idempotency_lookup(owner: str, idem_key: str) -> dict | None:
    if not idem_key:
        return None
    digest = hashlib.sha256(f"{owner}|{idem_key}".encode()).hexdigest()
    with _LOCK:
        store = _load()
        for row in store.get("idempotency") or []:
            if row.get("digest") == digest and time.time() < float(row.get("expires_at") or 0):
                return {"status": int(row["status"]), "body": row["body"]}
    return None


def _idempotency_store(owner: str, idem_key: str, status: int, body: dict) -> None:
    if not idem_key:
        return
    digest = hashlib.sha256(f"{owner}|{idem_key}".encode()).hexdigest()
    with _LOCK:
        store = _load()
        rows = [r for r in (store.get("idempotency") or []) if r.get("digest") != digest]
        rows.append({"digest": digest, "status": status, "body": body,
                     "expires_at": time.time() + IDEMPOTENCY_TTL})
        store["idempotency"] = rows[-MAX_IDEMPOTENCY:]
        _save(store)


def _replay_response(cached: dict) -> JSONResponse:
    return JSONResponse(status_code=cached["status"], content=cached["body"],
                        headers={"X-Idempotency-Replayed": "true"})


# --- analytics -----------------------------------------------------------------
# Every /v1 request is logged (server-side) with endpoint template,
# status, latency and minutes charged. No key material, no request
# bodies, no other customer's data — owner email is the key owner
# only, and each customer reads ONLY their own events.

def record_event(owner: str, key_id: str, method: str, endpoint: str,
                 status: int, latency_ms: float, minutes_charged: float = 0.0,
                 error_code: str | None = None) -> None:
    with _LOCK:
        store = _load()
        events = store.get("events") or []
        events.append({
            "ts": _now_iso(), "owner": owner, "key_id": key_id,
            "method": method, "endpoint": endpoint, "status": int(status),
            "latency_ms": round(float(latency_ms), 2),
            "minutes_charged": round(float(minutes_charged), 2),
            "error_code": error_code,
        })
        store["events"] = events[-MAX_EVENTS:]
        _save(store)


def _events_for(owner: str | None = None) -> list[dict]:
    with _LOCK:
        events = list(_load().get("events") or [])
    if owner is None:
        return events
    owner = owner.strip().lower()
    return [e for e in events if (e.get("owner") or "") == owner]


def build_analytics(owner: str | None = None) -> dict:
    """Every analytic the dashboard shows, computed from the real
    event log: totals, per-endpoint, success vs failure, latency,
    error rate + codes, minutes per request, top endpoints, busiest
    hours/days, usage over time, webhook delivery status."""
    events = _events_for(owner)
    total = len(events)
    ok = [e for e in events if 200 <= int(e.get("status") or 0) < 400]
    failed = [e for e in events if int(e.get("status") or 0) >= 400]
    by_endpoint = Counter(e.get("endpoint") or "unknown" for e in events)
    by_status = Counter(str(e.get("status")) for e in events)
    error_codes = Counter(e.get("error_code") or str(e.get("status")) for e in failed)
    latencies = sorted(float(e.get("latency_ms") or 0) for e in events)
    minutes_total = round(sum(float(e.get("minutes_charged") or 0) for e in events), 2)
    per_day: dict[str, dict] = {}
    for e in events:
        day = str(e.get("ts") or "")[:10]
        row = per_day.setdefault(day, {"date": day, "requests": 0, "failures": 0, "minutes": 0.0})
        row["requests"] += 1
        if int(e.get("status") or 0) >= 400:
            row["failures"] += 1
        row["minutes"] = round(row["minutes"] + float(e.get("minutes_charged") or 0), 2)
    by_hour = Counter()
    by_weekday = Counter()
    for e in events:
        try:
            dt = datetime.fromisoformat(str(e.get("ts")).replace("Z", "+00:00"))
        except ValueError:
            continue
        by_hour[str(dt.hour)] += 1
        by_weekday[dt.strftime("%A")] += 1
    with _LOCK:
        deliveries = list(_load().get("deliveries") or [])
    if owner is not None:
        with _LOCK:
            own_webhook_ids = {w["id"] for w in (_load().get("webhooks") or [])
                               if (w.get("owner_email") or "") == owner.strip().lower()}
        deliveries = [d for d in deliveries if d.get("webhook_id") in own_webhook_ids]
    delivered = sum(1 for d in deliveries if d.get("status") == "delivered")
    return {
        "total_requests": total,
        "successful_requests": len(ok),
        "failed_requests": len(failed),
        "error_rate": round(len(failed) / total, 4) if total else 0.0,
        "error_codes": dict(error_codes),
        "requests_by_endpoint": dict(by_endpoint),
        "requests_by_status": dict(by_status),
        "top_endpoints": [{"endpoint": k, "requests": v} for k, v in by_endpoint.most_common(10)],
        "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
        "p95_latency_ms": round(latencies[int(len(latencies) * 0.95)] if latencies else 0, 2),
        "total_minutes_charged": minutes_total,
        "minutes_per_request": round(minutes_total / total, 4) if total else 0.0,
        "usage_over_time": [per_day[d] for d in sorted(per_day)],
        "busiest_hours_utc": dict(sorted(by_hour.items(), key=lambda kv: -kv[1])[:8]),
        "busiest_days": dict(sorted(by_weekday.items(), key=lambda kv: -kv[1])),
        "webhook_deliveries": {"total": len(deliveries), "delivered": delivered,
                               "failed": len(deliveries) - delivered,
                               "recent": deliveries[-20:]},
    }


# --- wallet ----------------------------------------------------------------------
# The Business wallet reads the SAME minutes system as the app
# (usage_limits weekly ledger + credits top-up pool). API usage is
# tracked SEPARATELY (api_minutes_used, from the analytics events)
# so the customer sees exactly what the API used — but it draws
# from the same pool: no separate free pool, no bypass.

def build_wallet(email: str) -> dict:
    email = email.strip().lower()
    usage = usage_limits_mod.get_usage(email)
    try:
        balance = credits_mod.get_balance(email)
        topup_minutes = float(balance.get("topup_minutes") or 0)
        topup_expires_at = balance.get("topup_expires_at")
    except Exception:  # noqa: BLE001 - wallet must still render without the legacy pool
        topup_minutes, topup_expires_at = 0.0, None
    # get_usage shape (weekly-only): {"weekly": {"used","limit",
    # "resets_at"}, "topup_minutes", ...} — read it as it is.
    weekly = usage.get("weekly") or {}
    weekly_limit = weekly.get("limit")
    weekly_used = float(weekly.get("used") or 0)
    weekly_remaining = (round(float(weekly_limit) - weekly_used, 2)
                        if weekly_limit is not None else None)
    plan = subscriptions_mod.effective_plan(email)
    events = _events_for(email)
    cutoff = time.time() - 7 * 24 * 3600
    api_minutes_week = 0.0
    for e in events:
        try:
            ts = datetime.fromisoformat(str(e.get("ts")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if ts >= cutoff:
            api_minutes_week += float(e.get("minutes_charged") or 0)
    return {
        "email": email,
        "plan_slug": plan.slug,
        "plan_name": plan.name,
        "weekly_limit_minutes": weekly_limit,
        "weekly_used_minutes": round(weekly_used, 2),
        "weekly_remaining_minutes": weekly_remaining,
        "week_resets_at": weekly.get("resets_at"),
        "api_minutes_used_this_week": round(api_minutes_week, 2),
        "api_minutes_used_total": round(sum(float(e.get("minutes_charged") or 0) for e in events), 2),
        "api_requests_total": len(events),
        "topup_minutes": round(topup_minutes, 2),
        "topup_expires_at": topup_expires_at,
        "app_minutes_used_this_week": round(max(0.0, weekly_used - api_minutes_week), 2),
    }


# --- webhooks ----------------------------------------------------------------------
# Per-key secret, Fernet-encrypted at rest (connections.py pattern),
# HMAC-SHA256 over the raw JSON body. Deliveries are recorded with
# status + HTTP code; a failed delivery never breaks the API call
# that fired it (background thread).

def _webhook_public(rec: dict) -> dict:
    return {"id": rec["id"], "url": rec.get("url") or "",
            "events": list(rec.get("events") or []),
            "owner_email": rec.get("owner_email") or "",
            "key_id": rec.get("key_id") or "",
            "created_at": rec.get("created_at"),
            "secret_hint": (rec.get("secret_prefix") or "") + "...",
            "deliveries": sum(1 for d in _load().get("deliveries") or []
                              if d.get("webhook_id") == rec["id"])}


def create_webhook(owner_email: str, key_id: str, url: str, events: list[str]) -> tuple[dict, str]:
    """Returns (record, plain_secret) — the secret is shown once,
    stored Fernet-encrypted."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Enter a valid webhook URL starting with http:// or https://.")
    wanted = [e for e in (events or []) if e in WEBHOOK_EVENTS] or ["video.analyzed", "clip.rendered", "clip.failed"]
    secret = "whsec_" + secrets.token_hex(24)
    rec = {
        "id": f"wh_{uuid.uuid4().hex[:16]}",
        "owner_email": owner_email.strip().lower(), "key_id": key_id,
        "url": url.strip(), "events": wanted,
        "secret_encrypted": connections_mod.encrypt_token(secret, connections_mod.DATA_DIR),
        "secret_prefix": secret[:10],
        "created_at": _now_iso(),
    }
    with _LOCK:
        store = _load()
        store.setdefault("webhooks", []).append(rec)
        _save(store)
    return rec, secret


def _webhook_secret(rec: dict) -> str:
    try:
        return connections_mod.decrypt_token(str(rec.get("secret_encrypted") or ""), connections_mod.DATA_DIR)
    except Exception:  # noqa: BLE001 - an undecryptable secret cannot sign
        return ""


def _deliver_webhook(rec: dict, event: str, payload: dict) -> None:
    """POST one signed delivery in a background thread; record the
    outcome (status + HTTP code) for the analytics dashboard."""
    body = json.dumps({"event": event, "data": payload, "sent_at": _now_iso()},
                      separators=(",", ":"), sort_keys=True).encode()
    secret = _webhook_secret(rec)
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest() if secret else ""
    status, http_status = "failed", None
    try:
        req = urllib.request.Request(rec["url"], data=body, method="POST", headers={
            "Content-Type": "application/json",
            "X-ShortSage-Signature": f"sha256={sig}",
            "X-ShortSage-Event": event,
            "User-Agent": "ShortSage-Webhooks/1.0",
        })
        with urllib.request.urlopen(req, timeout=15) as resp:
            http_status = resp.status
            status = "delivered" if 200 <= resp.status < 300 else "failed"
    except urllib.error.HTTPError as e:
        http_status = e.code
    except Exception:  # noqa: BLE001 - delivery failure is recorded, never raised
        pass
    with _LOCK:
        store = _load()
        store.setdefault("deliveries", []).append({
            "id": f"dlv_{uuid.uuid4().hex[:12]}", "webhook_id": rec["id"],
            "event": event, "status": status, "http_status": http_status,
            "at": _now_iso()})
        store["deliveries"] = store["deliveries"][-1000:]
        _save(store)


def fire_webhook_event(owner_email: str, event: str, payload: dict) -> None:
    """Fire an event to every webhook of this owner subscribed to it.
    Called when a job reaches a terminal state (observed on the next
    status poll) and from the /test endpoint."""
    with _LOCK:
        hooks = [w for w in (_load().get("webhooks") or [])
                 if (w.get("owner_email") or "") == owner_email.strip().lower()
                 and event in (w.get("events") or [])]
    for hook in hooks:
        threading.Thread(target=_deliver_webhook, args=(hook, event, payload), daemon=True).start()


def _maybe_fire_job_events(owner_email: str, job: dict, project_id: str) -> None:
    """Fire each terminal job event exactly once: analyze done ->
    video.analyzed; render done -> clip.rendered; any job failed ->
    clip.failed. The fired set is persisted so a second poll does
    not re-fire."""
    status = (job.get("status") or "")
    if status not in ("done", "failed"):
        return
    kind = job.get("kind") or ""
    with _LOCK:
        store = _load()
        fired = set(store.get("fired_jobs") or [])
        marker = f"{job.get('id')}:{status}"
        if marker in fired:
            return
        fired.add(marker)
        store["fired_jobs"] = sorted(fired)[-2000:]
        _save(store)
    if status == "failed":
        fire_webhook_event(owner_email, "clip.failed",
                           {"project_id": project_id, "job_id": job.get("id"), "kind": kind})
    elif kind == "analyze":
        fire_webhook_event(owner_email, "video.analyzed",
                           {"project_id": project_id, "job_id": job.get("id")})
    elif kind == "render":
        clips = render_mod.list_clips(project_id)
        fire_webhook_event(owner_email, "clip.rendered",
                           {"project_id": project_id, "job_id": job.get("id"),
                            "clips": [{"clip_id": c.get("clip_id"), "title": c.get("title")} for c in clips]})


def _on_job_terminal(job: dict) -> None:
    """Progress-hook: when ANY job reaches a terminal state, fire
    the owner's webhook events (exactly-once via the fired_jobs
    marker set — the same path the poll endpoints use, so a job
    observed both ways still fires once). This is what makes
    webhook delivery reliable: without it, events only fired when
    somebody polled the job. Returns early while the Public API
    is disabled, so no event data leaves the server while the
    API is off. Registered once, at import."""
    if not public_api_enabled():
        return
    email = (job.get("user_email") or "").strip().lower()
    project_id = job.get("project_id") or ""
    if not email or not project_id:
        return
    try:
        _maybe_fire_job_events(email, job, project_id)
    except Exception:  # noqa: BLE001 - webhook firing never breaks job completion
        logger.exception("job-terminal webhook firing failed for %s", job.get("id"))


progress_mod.register_job_terminal_callback(_on_job_terminal)


# --- API pricing (configurable, NEVER hardcoded) --------------------------------
# No price is shown to customers until the user (admin) sets it:
# both fields start null and the public pricing answer reports
# configured=false. The admin sets it from the admin panel; the
# purchase itself goes through the existing plan/top-up payment
# flow (Business plan), never through a manual credit grant.

def get_pricing() -> dict:
    with _LOCK:
        pricing = dict((_load().get("pricing") or {}))
    configured = pricing.get("price_per_minute_inr_paise") is not None or \
        pricing.get("price_per_minute_usd_cents") is not None
    return {**pricing, "configured": configured}


def set_pricing(patch: dict, admin_email: str) -> dict:
    if not isinstance(patch, dict):
        raise ValueError("Provide the pricing to change.")
    with _LOCK:
        store = _load()
        pricing = dict(store.get("pricing") or {})
        for field in ("price_per_minute_inr_paise", "price_per_minute_usd_cents"):
            if field in patch:
                value = patch[field]
                if value is not None:
                    if not isinstance(value, (int, float)) or float(value) < 0:
                        raise ValueError(f"{field} must be a positive number of minor units, or null.")
                    pricing[field] = int(value)
                else:
                    pricing[field] = None
        if "currency_note" in patch and patch["currency_note"] is not None:
            pricing["currency_note"] = str(patch["currency_note"])[:500]
        pricing["updated_at"] = _now_iso()
        pricing["updated_by"] = admin_email
        store["pricing"] = pricing
        _save(store)
    admin_audit_mod.log_admin_event("public_api_pricing",
                                    "Admin updated Public API pricing.", admin_email)
    return get_pricing()


# --- API watermark preference ----------------------------------------------------
# Default "shortsage" (ON). Business customers may switch to
# "custom" (their own paid-plan logo, when one is enabled) or
# "none". Free-plan API use is impossible (keys are Business-only),
# but the rule is enforced anyway: a non-Business plan always gets
# the ShortSage mark.

def api_watermark_mode(email: str) -> str:
    with _LOCK:
        mode = (_load().get("api_watermark") or {}).get(email.strip().lower(), {}).get("mode")
    return mode if mode in ("shortsage", "custom", "none") else "shortsage"


def set_api_watermark_mode(email: str, mode: str) -> dict:
    if mode not in ("shortsage", "custom", "none"):
        raise ValueError("mode must be shortsage, custom or none.")
    with _LOCK:
        store = _load()
        store.setdefault("api_watermark", {})[email.strip().lower()] = {"mode": mode, "updated_at": _now_iso()}
        _save(store)
    return {"mode": mode}


def _watermark_plan_slug(email: str) -> str | None:
    """The plan slug render_clip uses ONLY for the watermark decision:
    'starter' forces the ShortSage mark on (its plan has
    watermark=True); None leaves the caller's plan rule in place
    (Business plan => no mark, or the custom logo when enabled)."""
    mode = api_watermark_mode(email)
    if mode == "shortsage":
        return "starter"
    if mode == "none":
        return None  # plan rule: Business has no mark; caller must be Business
    return None  # custom: render_clip resolves the user's own logo itself


# --- router -------------------------------------------------------------------------

router = APIRouter()

_NOT_FOUND = "Not found."


class KeyCreateBody(BaseModel):
    name: str = "Default key"
    scopes: list[str] | None = None


class KeyRotateBody(BaseModel):
    pass


class WebhookCreateBody(BaseModel):
    url: str
    events: list[str] | None = None


class WatermarkBody(BaseModel):
    mode: str


class PricingBody(BaseModel):
    price_per_minute_inr_paise: int | None = None
    price_per_minute_usd_cents: int | None = None
    currency_note: str | None = None


class SettingsBody(BaseModel):
    enabled: bool | None = None
    pricing: dict | None = None


class AnalyzeBody(BaseModel):
    language: str | None = None
    # Picker choice ("standard" | "pro"). Business API owners are
    # paid, so absent means Pro; an explicit "standard" uses
    # Standard. Unknown values are a 422.
    transcription_quality: str | None = None


class RenderBody(BaseModel):
    ratio_id: str | None = None
    caption_code: str | None = None
    clip_titles: list[str] | None = None


def _owner_project(email: str, project_id: str) -> dict:
    """A project the caller owns, or a generic 404 (never confirm
    another customer's project exists)."""
    project = projects_mod.get_project(project_id)
    if project is None or (project.get("user_email") or "").strip().lower() != email.strip().lower():
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return project


def _api_key_dep(request: Request) -> dict:
    return authenticate_api_key(request)


def _timed(request: Request, key: dict, status: int, started: float,
           minutes: float = 0.0, error_code: str | None = None) -> None:
    route = request.scope.get("route")
    endpoint = getattr(route, "path", request.url.path) if route else request.url.path
    record_event(key.get("owner_email") or "", key.get("id") or "",
                 request.method, endpoint, status,
                 (time.monotonic() - started) * 1000.0,
                 minutes_charged=minutes, error_code=error_code)


# --- public status (never 404s — the coming-soon page reads it) ---------------

@router.get("/api/public-api/status", summary="Public API status")
def public_status() -> dict:
    """Whether the Public API is enabled. Always answers, even when
    the API is OFF — the /developers page uses it to choose between
    the docs and the 'Developer tools coming soon' page."""
    return {"enabled": public_api_enabled(), "coming_soon_message": COMING_SOON if not public_api_enabled() else None}


@router.get("/api/public-api/pricing", summary="Public API pricing")
def public_pricing() -> dict:
    """API pricing as the admin set it. Until the user sets a price
    this reports configured=false and shows NO price to customers."""
    pricing = get_pricing()
    if not pricing.get("configured"):
        return {"configured": False, "message": "API pricing has not been set yet."}
    return {"configured": True,
            "price_per_minute_inr_paise": pricing.get("price_per_minute_inr_paise"),
            "price_per_minute_usd_cents": pricing.get("price_per_minute_usd_cents"),
            "currency_note": pricing.get("currency_note") or ""}


@router.get("/api/developers/openapi.json", summary="Public API OpenAPI schema")
def public_openapi(request: Request) -> dict:
    """The public OpenAPI schema for /v1, generated from this
    router's own routes and served by us — no third-party scripts.
    Served even when the API is OFF (the docs page then shows the
    coming-soon message instead of the schema)."""
    paths: dict = {}
    for route in router.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/v1"):
            continue
        methods = getattr(route, "methods", set()) or set()
        doc = (getattr(route, "endpoint", None).__doc__ or "").strip().split("\n")[0] if getattr(route, "endpoint", None) else ""
        for method in sorted(methods):
            paths.setdefault(path, {})[method.lower()] = {
                "summary": doc or f"{method} {path}",
                "security": [{"ApiKeyAuth": []}],
                "responses": {"200": {"description": "Success"},
                              "401": {"description": "Missing or invalid API key"},
                              "403": {"description": "Disabled key or missing scope"},
                              "404": {"description": "Not found (also when the Public API is disabled)"},
                              "422": {"description": "Validation or limit error"},
                              "429": {"description": "Too many requests"}},
            }
    return {
        "openapi": "3.0.3",
        "info": {"title": "ShortSage Public API", "version": "1.0.0",
                 "description": ("Upload a video, analyse it, list clips, render and download — "
                                 "through the same minutes system as the ShortSage app. "
                                 "Authenticate with X-API-Key. Full guide: /developers.")},
        "servers": [{"url": "/"}],
        "components": {"securitySchemes": {"ApiKeyAuth": {
            "type": "apiKey", "in": "header", "name": "X-API-Key"}}},
        "paths": paths,
    }


# --- /v1: videos ---------------------------------------------------------------------

@router.get("/v1/health", summary="API health")
def v1_health(request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    """Liveness check for an API key. 200 means the key works and the
    Public API is enabled."""
    started = time.monotonic()
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    _timed(request, key, 200, started)
    return {"status": "ok", "key_prefix": key.get("prefix"), "scopes": key.get("scopes")}


@router.post("/v1/videos", status_code=202, summary="Upload a video")
async def v1_upload_video(
    request: Request,
    file: UploadFile = File(...),
    name: str | None = Form(default=None),
    key: dict = Depends(_api_key_dep),
) -> JSONResponse:
    """Upload a video (mp4/mov/webm). 202 means stored and queued
    for validation, NOT processed — poll the job. The plan, size cap
    and storage quota come from the key owner's Business plan,
    server-side. Supports Idempotency-Key."""
    started = time.monotonic()
    _require_scope(key, "videos:write")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    email = key["owner_email"]
    idem = (request.headers.get("idempotency-key") or "").strip()
    cached = _idempotency_lookup(email, idem)
    if cached is not None:
        return _replay_response(cached)
    plan_slug = subscriptions_mod.effective_plan(email).slug
    try:
        result = await uploads_mod.accept_upload(file, name, plan_slug, user_email=email)
    except ValueError as e:
        _timed(request, key, 422, started, error_code="upload_failed")
        msg = str(e).lower()
        if "too big" in msg or "exceed" in msg or ("over" in msg and "mb" in msg):
            # API-level plan-limit attempt: points to the ACTOR (the
            # calling IP), never the key owner's account. A normal UI
            # "too long" error scores nothing (see main.py upload).
            anticheat_mod.record_event(
                "plan_limit_exceeded", ip=_client_ip(request),
                account_email=email, evidence=str(e)[:200])
        raise HTTPException(status_code=422, detail=str(e)) from e
    project = result["project"]
    body = {"video_id": project["id"], "project_id": project["id"],
            "name": project.get("name"), "status": project.get("status"),
            "job": result.get("job"), "queue_position": result.get("queue_position")}
    _idempotency_store(email, idem, 202, body)
    _timed(request, key, 202, started)
    return JSONResponse(status_code=202, content=body)


@router.get("/v1/videos", summary="List my videos")
def v1_list_videos(request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    """List the key owner's videos, newest first. Only the owner's
    own projects are ever returned."""
    started = time.monotonic()
    _require_scope(key, "videos:read")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    email = key["owner_email"]
    mine = [p for p in projects_mod.list_projects()
            if (p.get("user_email") or "").strip().lower() == email]
    _timed(request, key, 200, started)
    return {"videos": mine}


@router.get("/v1/videos/{video_id}", summary="Get a video")
def v1_get_video(video_id: str, request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    """One video: project record + analysis state + job state.
    Analysis states: not_started / running / done / failed."""
    started = time.monotonic()
    _require_scope(key, "videos:read")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    email = key["owner_email"]
    project = _owner_project(email, video_id)
    analysis = analysis_mod.load_analysis(video_id)
    job = progress_mod.active_job_for(video_id, kind="analyze") or progress_mod.active_job_for(video_id, kind="render")
    if analysis is not None:
        analysis_state = "done"
    elif job is not None:
        analysis_state = "failed" if job.get("status") == "failed" else "running"
    else:
        analysis_state = "not_started"
    out = dict(project)
    out["analysis_state"] = analysis_state
    out["analysis"] = {"language": (analysis or {}).get("language"),
                       "clips_suggested": len((analysis or {}).get("highlights") or []),
                       "clips_selected": len((analysis or {}).get("selected") or [])} if analysis else None
    out["job"] = job
    if job is not None:
        _maybe_fire_job_events(email, job, video_id)
    _timed(request, key, 200, started)
    return out


@router.post("/v1/videos/{video_id}/analyze", status_code=202, summary="Start analysis")
def v1_analyze_video(video_id: str, body: AnalyzeBody | None, request: Request,
                     key: dict = Depends(_api_key_dep)) -> JSONResponse:
    """Start transcription + highlight analysis. 202 means queued,
    NOT analysed — poll the job. Minutes are charged ONCE here,
    against the owner's weekly minutes (same system as the app);
    a re-analysis of a video that already has a transcript charges
    nothing, and an already-running job is reused, never doubled.
    Supports Idempotency-Key."""
    started = time.monotonic()
    _require_scope(key, "videos:write")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    email = key["owner_email"]
    idem = (request.headers.get("idempotency-key") or "").strip()
    cached = _idempotency_lookup(email, idem)
    if cached is not None:
        return _replay_response(cached)
    project = _owner_project(email, video_id)
    minutes = round(float(project.get("duration_sec") or 0) / 60, 2)
    reservation = None
    try:
        if credits_mod.weekly_only_limits():
            reservation = usage_limits_mod.check_and_reserve_for_analyze(email, project)
        else:
            ok, message = credits_mod.check_available(email, max(minutes, 0.01), 1)
            if not ok:
                raise HTTPException(status_code=422, detail=message)
    except usage_limits_mod.LimitError as e:
        _timed(request, key, e.status, started, error_code=e.code)
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    try:
        result = analysis_mod.trigger_analysis(
            video_id, user_email=email,
            reserve_id=reservation["reserve_id"] if reservation else None,
            language=body.language if body else None,
            transcription_quality=body.transcription_quality if body else None)
    except hybrid_stt_mod.ProUpgradeRequiredError as e:
        if reservation is not None:
            usage_limits_mod.release_reserve(reservation["reserve_id"])
        _timed(request, key, 402, started, error_code="pro_upgrade_required")
        raise HTTPException(status_code=402, detail=str(e)) from e
    except ValueError as e:
        if reservation is not None:
            usage_limits_mod.release_reserve(reservation["reserve_id"])
        _timed(request, key, 422, started, error_code="analyze_failed")
        raise HTTPException(status_code=422, detail=str(e)) from e
    if reservation is not None and result.get("reused"):
        usage_limits_mod.release_reserve(reservation["reserve_id"])
    charged = 0.0 if result.get("reused") else minutes
    out = {"job": result.get("job"), "queue_position": result.get("queue_position"),
           "reused": bool(result.get("reused")),
           "minutes_charged": charged,
           "transcription_timeout_sec": result.get("transcription_timeout_sec"),
           "job_lifecycle": ("queued -> transcribing -> highlights -> done; "
                             "poll GET /v1/videos/{id}/jobs/{job_id}")}
    _idempotency_store(email, idem, 202, out)
    _timed(request, key, 202, started, minutes=charged)
    return JSONResponse(status_code=202, content=out)


@router.get("/v1/videos/{video_id}/jobs/{job_id}", summary="Get job status")
def v1_job_status(video_id: str, job_id: str, request: Request,
                  key: dict = Depends(_api_key_dep)) -> dict:
    """Poll a job: status (queued / done / failed / cancelled),
    percent, current stage and message. A terminal job fires the
    owner's webhook events exactly once."""
    started = time.monotonic()
    _require_scope(key, "videos:read")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    email = key["owner_email"]
    _owner_project(email, video_id)
    job = progress_mod.get_job(job_id)
    if job is None or (job.get("project_id") or "") != video_id:
        _timed(request, key, 404, started, error_code="job_not_found")
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    _maybe_fire_job_events(email, job, video_id)
    _timed(request, key, 200, started)
    return {"job": job}


def _enforce_pro_wait_flag() -> None:
    """503 with a plain message when the pro_wait kill switch is off
    (mirrors main.py _enforce_flag)."""
    try:
        flags_mod.require("pro_wait")
    except ValueError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


@router.get("/v1/videos/{video_id}/pro-wait", summary="Pro-wait state for a video")
def v1_pro_wait(video_id: str, request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    """Whether this video's analysis is paused waiting for ShortSage
    Pro, why, and how long it has waited. 404 when the video never
    waited. The message is plain words, never a provider name. Reads
    the wait record only — it never touches the job, so it cannot
    fire webhook events."""
    started = time.monotonic()
    _require_scope(key, "videos:read")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    email = key["owner_email"]
    _owner_project(email, video_id)
    wait = pro_wait_mod.get_wait(video_id)
    if wait is None:
        _timed(request, key, 404, started, error_code="not_waiting")
        raise HTTPException(status_code=404, detail="This video is not waiting for ShortSage Pro.")
    _timed(request, key, 200, started)
    return pro_wait_mod.public(wait)


@router.post("/v1/videos/{video_id}/pro-wait/check", summary="Check whether ShortSage Pro is back")
def v1_pro_wait_check(video_id: str, request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    """Manual "Check now": re-check whether ShortSage Pro is back for
    a waiting job, and resume it when it is. Throttled to one check
    per video per 30 seconds. 409 when not waiting, 410 when the
    waiting job was lost in a server restart."""
    started = time.monotonic()
    _require_scope(key, "videos:write")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    _enforce_pro_wait_flag()
    email = key["owner_email"]
    _owner_project(email, video_id)
    result = pro_wait_mod.check_now(video_id)
    if result["reason"] == "not_waiting":
        _timed(request, key, 409, started, error_code="not_waiting")
        raise HTTPException(status_code=409, detail="This video is not waiting for ShortSage Pro.")
    if result["reason"] == "job_gone":
        _timed(request, key, 410, started, error_code="job_gone")
        raise HTTPException(status_code=410, detail="The waiting job was lost when the server restarted. Please analyse this video again.")
    if result["available"]:
        job = progress_mod.get_job((result["wait"] or {}).get("job_id") or "")
        _timed(request, key, 200, started)
        return {"available": True, "wait": result["wait"], "job": job}
    _timed(request, key, 200, started)
    return {"available": False, "reason": result["reason"],
            "throttled": result["throttled"], "wait": result["wait"]}


@router.post("/v1/videos/{video_id}/pro-wait/use-lite", summary="Use ShortSage Lite now for a waiting video")
def v1_pro_wait_use_lite(video_id: str, request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    """Use ShortSage Lite now: the waiting job re-runs with Standard
    quality right away. The saved analysis carries
    lite_accuracy_notice so the caller can say the script may not be
    fully accurate. The free Pro taste is untouched — Pro never ran.
    409 when not waiting, 410 when the waiting job was lost."""
    started = time.monotonic()
    _require_scope(key, "videos:write")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    _enforce_pro_wait_flag()
    email = key["owner_email"]
    _owner_project(email, video_id)
    ok, reason, wait = pro_wait_mod.use_lite(video_id)
    if not ok and reason == "job_gone":
        _timed(request, key, 410, started, error_code="job_gone")
        raise HTTPException(status_code=410, detail="The waiting job was lost when the server restarted. Please analyse this video again.")
    if not ok:
        _timed(request, key, 409, started, error_code="not_waiting")
        raise HTTPException(status_code=409, detail="This video is not waiting for ShortSage Pro.")
    job = progress_mod.get_job((wait or {}).get("job_id") or "")
    _timed(request, key, 200, started)
    return {"wait": pro_wait_mod.public(wait), "job": job}


@router.post("/v1/videos/{video_id}/pro-wait/cancel", summary="Cancel a waiting video")
def v1_pro_wait_cancel(video_id: str, request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    """Cancel a waiting job. The held minutes are released — a
    cancellation never charges. Works even when the pro_wait flag is
    off: a caller must always be able to stop waiting. 409 when not
    waiting."""
    started = time.monotonic()
    _require_scope(key, "videos:write")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    email = key["owner_email"]
    _owner_project(email, video_id)
    ok, reason, wait = pro_wait_mod.cancel_wait(video_id)
    if not ok:
        _timed(request, key, 409, started, error_code="not_waiting")
        raise HTTPException(status_code=409, detail="This video is not waiting for ShortSage Pro.")
    job = progress_mod.get_job((wait or {}).get("job_id") or "")
    _timed(request, key, 200, started)
    return {"wait": pro_wait_mod.public(wait), "job": job}


@router.get("/v1/videos/{video_id}/clips", summary="List rendered clips")
def v1_list_clips(video_id: str, request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    """The video's rendered clips (empty until a render finishes),
    with download URLs and the watermark each clip carries."""
    started = time.monotonic()
    _require_scope(key, "videos:read")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    email = key["owner_email"]
    _owner_project(email, video_id)
    clips = render_mod.list_clips(video_id)
    out = []
    for clip in clips:
        # Clip records carry the id under "id" (render.py); expose it
        # as clip_id too, so API clients have one stable name.
        row = dict(clip)
        clip_id = clip.get("clip_id") or clip.get("id") or ""
        row["clip_id"] = clip_id
        row["download_url"] = f"/v1/clips/{clip_id}/download"
        out.append(row)
    _timed(request, key, 200, started)
    return {"video_id": video_id, "clips": out}


@router.post("/v1/videos/{video_id}/render", status_code=202, summary="Render clips")
def v1_render_video(video_id: str, body: RenderBody | None, request: Request,
                    key: dict = Depends(_api_key_dep)) -> JSONResponse:
    """Render the video's SAVED clip selection into vertical MP4s.
    202 means queued, NOT rendered — poll the job. Renders charge
    NO additional minutes (minutes were charged once, at analyze).
    The ShortSage watermark is ON by default for API renders (the
    customer's API watermark setting decides: shortsage / custom /
    none). Supports Idempotency-Key."""
    started = time.monotonic()
    _require_scope(key, "videos:write")
    # Sensitive action (ban_cache, W6): API render start always reads
    # the ban stores directly, never the cache.
    _enforce_not_banned_direct(key["owner_email"])
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    email = key["owner_email"]
    idem = (request.headers.get("idempotency-key") or "").strip()
    cached = _idempotency_lookup(email, idem)
    if cached is not None:
        return _replay_response(cached)
    project = _owner_project(email, video_id)
    plan_slug = subscriptions_mod.effective_plan(email).slug
    analysis = analysis_mod.load_analysis(video_id)
    selected = (analysis or {}).get("selected") or []
    if body and body.clip_titles:
        wanted = set(body.clip_titles)
        selected = [c for c in selected if (c.get("title") or "") in wanted]
    try:
        safety = usage_limits_mod.check_render_safety(
            email, video_id, selected,
            caption_only=False, crop_only=False)
    except usage_limits_mod.LimitError as e:
        _timed(request, key, e.status, started, error_code=e.code)
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    try:
        result = render_mod.trigger_render(
            video_id, user_email=email, plan_slug=plan_slug,
            ratio_id=body.ratio_id if body else None,
            caption_code=body.caption_code if body else None,
            clip_titles=body.clip_titles if body else None,
            watermark_plan_slug=_watermark_plan_slug(email),
        )
    except ValueError as e:
        usage_limits_mod.drop_claim(safety.get("claim_id"))
        _timed(request, key, 422, started, error_code="render_failed")
        raise HTTPException(status_code=422, detail=str(e)) from e
    out = {"job": result.get("job"), "queue_position": result.get("queue_position"),
           "clips": result.get("clips"), "caption_code": result.get("caption_code"),
           "watermark_mode": api_watermark_mode(email),
           "minutes_charged": 0.0,
           "job_lifecycle": "queued -> rendering -> done; poll GET /v1/videos/{id}/jobs/{job_id}"}
    _idempotency_store(email, idem, 202, out)
    _timed(request, key, 202, started)
    return JSONResponse(status_code=202, content=out)


@router.get("/v1/clips/{clip_id}/download", summary="Download a rendered clip")
def v1_download_clip(clip_id: str, request: Request, key: dict = Depends(_api_key_dep)):
    """Download one rendered clip (real MP4 on disk). The clip must
    belong to one of the key owner's videos."""
    started = time.monotonic()
    _require_scope(key, "videos:read")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    email = key["owner_email"]
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        _timed(request, key, 404, started, error_code="clip_not_found")
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    _owner_project(email, project_id)
    path = render_mod.CLIPS_DIR / project_id / f"{clip_id}.mp4"
    if not path.is_file():
        _timed(request, key, 404, started, error_code="clip_file_missing")
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    _timed(request, key, 200, started)
    return FileResponse(path, media_type="video/mp4",
                        filename=f"{clip.get('title') or clip_id}.mp4")


# --- /v1: wallet + analytics (key-authenticated, owner-scoped) ------------------

@router.get("/v1/wallet", summary="Business wallet")
def v1_wallet(request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    """The Business wallet: weekly minutes balance, used, left, and
    what the API used (tracked separately from app usage, same
    minutes system)."""
    started = time.monotonic()
    _require_scope(key, "wallet:read")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    wallet = build_wallet(key["owner_email"])
    _timed(request, key, 200, started)
    return wallet


@router.get("/v1/analytics", summary="API analytics")
def v1_analytics(request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    """Usage analytics for this key's owner only: requests, per
    endpoint, success vs failure, latency, error rate/codes, minutes
    per request, top endpoints, busiest hours/days, webhook
    delivery status."""
    started = time.monotonic()
    _require_scope(key, "analytics:read")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    data = build_analytics(key["owner_email"])
    _timed(request, key, 200, started)
    return data


@router.get("/v1/keys/me", summary="Current API key info")
def v1_key_me(request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    """Info about the key used for this call: prefix, scopes, usage.
    The full key is never returned."""
    started = time.monotonic()
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    _timed(request, key, 200, started)
    return _public_key(key)


# --- /v1: webhooks (key-authenticated) --------------------------------------------

@router.get("/v1/webhooks", summary="List webhooks")
def v1_list_webhooks(request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    started = time.monotonic()
    _require_scope(key, "webhooks:manage")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    with _LOCK:
        hooks = [_webhook_public(w) for w in (_load().get("webhooks") or [])
                 if (w.get("owner_email") or "") == key["owner_email"]]
    _timed(request, key, 200, started)
    return {"webhooks": hooks}


@router.post("/v1/webhooks", status_code=201, summary="Register a webhook")
def v1_create_webhook(body: WebhookCreateBody, request: Request,
                      key: dict = Depends(_api_key_dep)) -> dict:
    """Register a webhook URL. The signing secret is returned ONCE
    in this response (secret, plus a masked hint afterwards) and
    stored Fernet-encrypted. Deliveries are HMAC-SHA256 signed."""
    started = time.monotonic()
    _require_scope(key, "webhooks:manage")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    try:
        rec, secret = create_webhook(key["owner_email"], key["id"], body.url, body.events)
    except ValueError as e:
        _timed(request, key, 422, started, error_code="webhook_invalid")
        raise HTTPException(status_code=422, detail=str(e)) from e
    out = _webhook_public(rec)
    out["secret"] = secret  # shown ONCE
    _timed(request, key, 201, started)
    return out


@router.delete("/v1/webhooks/{webhook_id}", summary="Delete a webhook")
def v1_delete_webhook(webhook_id: str, request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    started = time.monotonic()
    _require_scope(key, "webhooks:manage")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    with _LOCK:
        store = _load()
        before = len(store.get("webhooks") or [])
        store["webhooks"] = [w for w in (store.get("webhooks") or [])
                             if not (w["id"] == webhook_id and (w.get("owner_email") or "") == key["owner_email"])]
        _save(store)
        removed = before - len(store["webhooks"])
    if not removed:
        _timed(request, key, 404, started, error_code="webhook_not_found")
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    _timed(request, key, 200, started)
    return {"detail": "Webhook deleted."}


@router.post("/v1/webhooks/{webhook_id}/test", summary="Send a test webhook event")
def v1_test_webhook(webhook_id: str, request: Request, key: dict = Depends(_api_key_dep)) -> dict:
    """Send a signed webhook.test event to one webhook and record
    the delivery outcome (visible in analytics)."""
    started = time.monotonic()
    _require_scope(key, "webhooks:manage")
    _check_rate(f"key:{key['id']}", API_RATE_LIMIT, API_RATE_WINDOW)
    with _LOCK:
        rec = next((w for w in (_load().get("webhooks") or [])
                    if w["id"] == webhook_id and (w.get("owner_email") or "") == key["owner_email"]), None)
    if rec is None:
        _timed(request, key, 404, started, error_code="webhook_not_found")
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    _deliver_webhook(rec, "webhook.test", {"webhook_id": webhook_id, "owner": key["owner_email"]})
    _timed(request, key, 200, started)
    return {"detail": "Test event sent. Check the delivery status in analytics."}


# --- /api/me: the customer's own API access page (signed-in user) --------------
# Self-serve key creation (Business plan only). Anyone else: 404,
# logged. The full key is shown ONCE, in the creation response.

@router.get("/api/me/api-access", summary="My API access status")
def me_api_access(request: Request, email: str = Depends(_identity_email)) -> dict:
    """What the dashboard uses to decide whether to show ANY API
    menu item: Business plan + whether the API is enabled + whether
    the customer already has a key. Non-Business customers get
    has_access=false here (the page itself never appears); the
    wallet/analytics/keys endpoints below answer 404 instead."""
    return {"has_access": is_business_api_customer(email) and public_api_enabled(),
            "is_business": is_business_api_customer(email),
            "api_enabled": public_api_enabled(),
            "plan_slug": subscriptions_mod.effective_plan(email).slug,
            "watermark_mode": api_watermark_mode(email)}


@router.get("/api/me/api-keys", summary="List my API keys")
def me_list_keys(request: Request, email: str = Depends(_identity_email)) -> dict:
    require_public_api()
    _require_business(email)
    with _LOCK:
        keys = [_public_key(k) for k in (_load().get("keys") or [])
                if (k.get("owner_email") or "") == email]
    return {"keys": keys}


@router.post("/api/me/api-keys", status_code=201, summary="Create my API key")
def me_create_key(body: KeyCreateBody, request: Request,
                  email: str = Depends(_identity_email)) -> JSONResponse:
    require_public_api()
    _require_business(email)
    # Sensitive action (ban_cache, W6): API key creation always reads
    # the ban stores directly, never the cache.
    _enforce_not_banned_direct(email)
    _check_rate(f"keycreate:{email}", KEY_CREATE_LIMIT, KEY_CREATE_WINDOW)
    idem = (request.headers.get("idempotency-key") or "").strip()
    cached = _idempotency_lookup(email, idem)
    if cached is not None:
        return _replay_response(cached)
    scopes = [s for s in (body.scopes or list(SCOPES)) if s in SCOPES] or list(SCOPES)
    rec, full_key = create_key(email, body.name, scopes)
    out = _public_key(rec)
    out["api_key"] = full_key  # shown ONCE — never stored, never returned again
    _idempotency_store(email, idem, 201, out)
    return JSONResponse(status_code=201, content=out)


@router.delete("/api/me/api-keys/{key_id}", summary="Revoke my API key")
def me_revoke_key(key_id: str, request: Request, email: str = Depends(_identity_email)) -> dict:
    require_public_api()
    _require_business(email)
    with _LOCK:
        store = _load()
        rec = next((k for k in (store.get("keys") or [])
                    if k["id"] == key_id and (k.get("owner_email") or "") == email), None)
        if rec is None:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        rec["status"] = "revoked"
        _save(store)
    return {"detail": "API key revoked."}


@router.post("/api/me/api-keys/{key_id}/rotate", status_code=201, summary="Rotate my API key")
def me_rotate_key(key_id: str, request: Request, email: str = Depends(_identity_email)) -> dict:
    """Rotate: the old key is revoked and a new key (same name and
    scopes) is issued. The new full key is shown ONCE."""
    require_public_api()
    _require_business(email)
    with _LOCK:
        store = _load()
        rec = next((k for k in (store.get("keys") or [])
                    if k["id"] == key_id and (k.get("owner_email") or "") == email), None)
        if rec is None:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        rec["status"] = "revoked"
        _save(store)
    new_rec, full_key = create_key(email, rec.get("name") or "Default key", rec.get("scopes"))
    out = _public_key(new_rec)
    out["api_key"] = full_key
    out["rotated_from"] = key_id
    return out


@router.get("/api/me/api-wallet", summary="My Business wallet")
def me_wallet(request: Request, email: str = Depends(_identity_email)) -> dict:
    """Business wallet. Business API buyers ONLY — everyone else
    gets the same 404 as a nonexistent route."""
    require_public_api()
    _require_business(email)
    return build_wallet(email)


@router.get("/api/me/api-analytics", summary="My API analytics")
def me_analytics(request: Request, email: str = Depends(_identity_email)) -> dict:
    """Analytics dashboard data. Business API buyers ONLY — everyone
    else gets the same 404 as a nonexistent route."""
    require_public_api()
    _require_business(email)
    return build_analytics(email)


@router.get("/api/me/api-webhooks", summary="List my webhooks")
def me_list_webhooks(request: Request, email: str = Depends(_identity_email)) -> dict:
    require_public_api()
    _require_business(email)
    with _LOCK:
        hooks = [_webhook_public(w) for w in (_load().get("webhooks") or [])
                 if (w.get("owner_email") or "") == email]
    return {"webhooks": hooks}


@router.post("/api/me/api-webhooks", status_code=201, summary="Register my webhook")
def me_create_webhook(body: WebhookCreateBody, request: Request,
                      email: str = Depends(_identity_email)) -> dict:
    require_public_api()
    _require_business(email)
    with _LOCK:
        key = next((k for k in (_load().get("keys") or [])
                    if (k.get("owner_email") or "") == email and k.get("status") == "active"), None)
    try:
        rec, secret = create_webhook(email, key["id"] if key else "", body.url, body.events)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    out = _webhook_public(rec)
    out["secret"] = secret  # shown ONCE
    return out


@router.delete("/api/me/api-webhooks/{webhook_id}", summary="Delete my webhook")
def me_delete_webhook(webhook_id: str, request: Request, email: str = Depends(_identity_email)) -> dict:
    require_public_api()
    _require_business(email)
    with _LOCK:
        store = _load()
        before = len(store.get("webhooks") or [])
        store["webhooks"] = [w for w in (store.get("webhooks") or [])
                             if not (w["id"] == webhook_id and (w.get("owner_email") or "") == email)]
        _save(store)
        removed = before - len(store["webhooks"])
    if not removed:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return {"detail": "Webhook deleted."}


@router.get("/api/me/api-watermark", summary="My API watermark setting")
def me_get_watermark(request: Request, email: str = Depends(_identity_email)) -> dict:
    require_public_api()
    _require_business(email)
    return {"mode": api_watermark_mode(email),
            "note": "shortsage = ShortSage watermark ON (default); custom = your own logo when enabled; none = no watermark."}


@router.patch("/api/me/api-watermark", summary="Set my API watermark")
def me_set_watermark(body: WatermarkBody, request: Request,
                     email: str = Depends(_identity_email)) -> dict:
    require_public_api()
    _require_business(email)
    try:
        return set_api_watermark_mode(email, body.mode)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


# --- admin: master switch, pricing, key control ---------------------------------

@router.get("/api/admin/public-api/settings", summary="Admin Public API settings")
def admin_get_settings(request: Request) -> dict:
    _require_admin(request)
    return {"enabled": public_api_enabled(), "pricing": get_pricing()}


@router.patch("/api/admin/public-api/settings", summary="Admin Public API settings")
def admin_update_settings(body: SettingsBody, request: Request) -> dict:
    """Admin-only enable/disable + pricing. Audited. Pricing is
    never hardcoded: the admin sets it here, and nothing is shown
    to customers until it is set."""
    admin_email = _require_admin(request)
    if body.enabled is not None:
        set_public_api_enabled(body.enabled, admin_email)
    if body.pricing is not None:
        set_pricing(body.pricing, admin_email)
    return {"enabled": public_api_enabled(), "pricing": get_pricing()}


@router.get("/api/admin/public-api/keys", summary="Admin: list all API keys")
def admin_list_keys(request: Request) -> dict:
    """Every key, all customers — prefix only, never a hash, never
    a full key. Admin only."""
    _require_admin(request)
    with _LOCK:
        keys = [_public_key(k) for k in (_load().get("keys") or [])]
    return {"keys": keys}


@router.patch("/api/admin/public-api/keys/{key_id}", summary="Admin: disable/enable a key")
def admin_update_key(key_id: str, body: dict, request: Request) -> dict:
    """Disable / enable any key, with a reason. Audited."""
    admin_email = _require_admin(request)
    status = str((body or {}).get("status") or "").strip().lower()
    if status not in ("active", "disabled"):
        raise HTTPException(status_code=422, detail="status must be active or disabled.")
    with _LOCK:
        store = _load()
        rec = next((k for k in (store.get("keys") or []) if k["id"] == key_id), None)
        if rec is None:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        rec["status"] = status
        _save(store)
    admin_audit_mod.log_admin_event(
        "public_api_key_disabled" if status == "disabled" else "public_api_key_enabled",
        f"Admin set API key {rec.get('prefix')} ({rec.get('owner_email')}) to {status}. "
        f"Reason: {str((body or {}).get('reason') or '')[:200]}",
        admin_email)
    return _public_key(rec)


@router.post("/api/admin/public-api/keys/{key_id}/revoke", summary="Admin: revoke a key")
def admin_revoke_key(key_id: str, body: dict, request: Request) -> dict:
    admin_email = _require_admin(request)
    with _LOCK:
        store = _load()
        rec = next((k for k in (store.get("keys") or []) if k["id"] == key_id), None)
        if rec is None:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        rec["status"] = "revoked"
        _save(store)
    admin_audit_mod.log_admin_event(
        "public_api_key_revoked",
        f"Admin revoked API key {rec.get('prefix')} ({rec.get('owner_email')}). "
        f"Reason: {str((body or {}).get('reason') or '')[:200]}",
        admin_email)
    return _public_key(rec)


@router.post("/api/admin/public-api/keys/{key_id}/rotate", status_code=201, summary="Admin: rotate a key")
def admin_rotate_key(key_id: str, request: Request) -> dict:
    """Rotate any key: old key revoked, new key issued. The new full
    key is shown ONCE to the admin (who passes it to the customer
    through a secure channel). Audited."""
    admin_email = _require_admin(request)
    with _LOCK:
        store = _load()
        rec = next((k for k in (store.get("keys") or []) if k["id"] == key_id), None)
        if rec is None:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        rec["status"] = "revoked"
        _save(store)
    new_rec, full_key = create_key(rec.get("owner_email") or "", rec.get("name") or "Default key",
                                   rec.get("scopes"))
    admin_audit_mod.log_admin_event(
        "public_api_key_rotated",
        f"Admin rotated API key {rec.get('prefix')} ({rec.get('owner_email')}).",
        admin_email)
    out = _public_key(new_rec)
    out["api_key"] = full_key
    out["rotated_from"] = key_id
    return out


@router.get("/api/admin/public-api/analytics", summary="Admin: all API analytics")
def admin_analytics(request: Request) -> dict:
    """All customers' API analytics (admin only)."""
    _require_admin(request)
    return build_analytics(None)


@router.get("/api/admin/public-api/audit", summary="Admin: Public API audit trail")
def admin_audit(request: Request) -> dict:
    _require_admin(request)
    with _LOCK:
        return {"audit": list(reversed((_load().get("audit") or [])))[:200]}
