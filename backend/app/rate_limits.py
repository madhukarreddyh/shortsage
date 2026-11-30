"""Rate limits for ShortSage — admin-configurable, whole-API.

Defaults live in ``backend/data/rate_limits.json`` (tracked config, like
plans.json). Admins change them at GET/PATCH /api/admin/rate-limits
(signed-in admin session cookie); changes take effect on the very next request — the
config is re-read from disk on every check, the same pattern plans use.

How it works:
- A FastAPI middleware (``RateLimitMiddleware``) maps each request to
  one rule (auth endpoints get their own rule, everything else under
  /api/ gets the per-plan "general" rule). The bucket is a sliding
  window of request timestamps, keyed per IP + per verified user (the
  Bearer token's Supabase identity; the X-User-Email header only as a
  local-dev fallback when Supabase is unconfigured). The general
  rule's limit comes from the server-owned subscription — the
  X-Plan-Slug header is never read.
- Over the limit -> HTTP 429 with a ``Retry-After`` header (seconds)
  and ``X-RateLimit-Limit`` / ``X-RateLimit-Remaining`` /
  ``X-RateLimit-Reset`` headers, plus a plain JSON error. Never a crash.
- DDoS safety net (see ``security.py``): on top of the per-rule
  limits, one IP may not make more than ``GLOBAL_BURST_LIMIT``
  requests/minute to the API as a whole, whatever the endpoint.
  300/min is 5x the loosest per-user general limit, so it never
  binds legitimate use — only a burst / flood. /api/health,
  /api/version and OPTIONS stay exempt (monitoring must not trip it).
- The login rule (and verify-reset-code) also LOCKS the identity for
  ``lock_seconds`` once the limit is hit: further attempts get 429
  with the remaining lock time until it expires.
- /api/health, /api/version, /api/maintenance/status and CORS
  preflights (OPTIONS) are never limited — uptime checks and the
  maintenance banner poll must not trip the limiter.

Storage: Redis when reachable (``REDIS_URL`` env, default
``redis://localhost:6379/0``; docker-compose sets
``redis://redis:6379/0``), so limits are shared across backend
instances and survive a process restart. Buckets are sorted sets
(``shortsage:ratelimit:bucket:<rule>:<identity>``) and locks are
plain keys (``shortsage:ratelimit:lock:<rule>:<identity>``), all
with TTLs. When Redis is unreachable the limiter falls back to
the in-memory buckets (``_BUCKETS`` / ``_LOCKS``) — it logs a
warning, NEVER crashes, and NEVER goes unlimited: the fallback
still enforces every limit. Honest caveat: a process restart
while on fallback resets the counters (they live only in that
process), and in-memory counters are per-instance, so two
backends behind a load balancer would each enforce their own
copy of the limit while Redis is down. Redis is a deployment
dependency, not an optional extra — if it is down, fix it;
the fallback exists so a Redis outage degrades to per-instance
limits instead of an outage or an open door.

One more honest caveat: the Redis check is a pipeline, not a
Lua script, so two requests landing in the same instant from
different processes can both slip under the limit by one hit
(a Lua script would close that race, but fakeredis — the
test double — cannot run Lua without lupa, so the pipeline
keeps the test suite honest). For a rate limiter that
off-by-one under perfect simultaneity is acceptable; the
limit is never bypassed by any meaningful margin.

IP detection: Cloudflare's ``CF-Connecting-IP`` first (authoritative
when Cloudflare is in front), then the first ``X-Forwarded-For``
entry (local-dev fallback — and what the test suite uses to simulate
different clients), then the socket address.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware

from . import anticheat as anticheat_mod
from . import subscriptions as subscriptions_mod
from . import supabase_auth as supabase_auth_mod

logger = logging.getLogger(__name__)

try:  # redis-py is a hard requirement (see backend/requirements.txt),
    # but a missing/broken install must never crash the app at import
    # time — the limiter just runs on the in-memory fallback instead.
    import redis as _redis_lib
except Exception:  # pragma: no cover - import failure path
    _redis_lib = None  # type: ignore[assignment]

try:
    import fakeredis as _fakeredis_lib
except Exception:  # pragma: no cover - test-only dependency
    _fakeredis_lib = None  # type: ignore[assignment]

# Redis connection: REDIS_URL env (docker-compose sets
# redis://redis:6379/0 for backend+worker); localhost default for
# plain local runs. The "fakeredis://" scheme is TEST-ONLY: it
# selects the in-process fake so the test suite can exercise the
# Redis code path without a real server.
REDIS_URL = os.environ.get("REDIS_URL") or "redis://localhost:6379/0"
REDIS_KEY_PREFIX = "shortsage:ratelimit:"
# After a failed connect/ping, don't hammer the dead server on every
# request — stay on the in-memory fallback for this long, then retry.
_REDIS_DOWN_COOLDOWN_SECONDS = 30.0

_REDIS_CLIENT: object | None = None
_REDIS_CLIENT_URL: str | None = None
_REDIS_DOWN_UNTIL: float = 0.0
_REDIS_WARNED_AT: float = 0.0
_REDIS_LOCK = threading.Lock()

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_RATE_LIMITS_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
RATE_LIMITS_PATH = DATA_DIR / "rate_limits.json"

# Fallback seed if rate_limits.json is ever deleted — mirrors the JSON store.
_SEED: dict = {
    "version": 1,
    "note": "Admin-editable rate-limit store. See docs/ARCHITECTURE.md — Rate limits.",
    "rules": {
        "login": {"limit": 5, "window_seconds": 300, "lock_seconds": 300, "enabled": True,
                  "description": "Login attempts: 5 per 5 minutes, per IP and per email. After the 5th, the email + IP are locked for 5 minutes."},
        "register": {"limit": 3, "window_seconds": 600, "lock_seconds": 0, "enabled": True,
                     "description": "New accounts: 3 per 10 minutes per IP."},
        "forgot-password": {"limit": 3, "window_seconds": 3600, "lock_seconds": 0, "enabled": True,
                            "description": "Reset-code requests: 3 per hour per email/IP."},
        "verify-reset-code": {"limit": 5, "window_seconds": 600, "lock_seconds": 600, "enabled": True,
                              "description": "Reset-code guesses: 5 per 10 minutes, then locked 10 minutes. (The code itself is also invalidated after 5 wrong guesses.)"},
        "verify-pin": {"limit": 5, "window_seconds": 600, "lock_seconds": 600, "enabled": True,
                       "description": "PIN guesses: 5 per 10 minutes, then locked 10 minutes. (The PIN itself also locks for 10 minutes after 5 wrong guesses.)"},
        "verify-email-resend": {"limit": 3, "window_seconds": 3600, "lock_seconds": 0, "enabled": True,
                                "description": "Verification-email resends: 3 per hour per email/IP."},
        "phone-otp-send": {"limit": 3, "window_seconds": 3600, "lock_seconds": 0, "enabled": True,
                           "description": "Phone OTP sends: 3 per hour per phone number and per IP (phone_verification.py)."},
        "password-strength": {"limit": 30, "window_seconds": 60, "lock_seconds": 0, "enabled": True,
                              "description": "Password-strength checks: 30 per minute per IP."},
        "upload": {"limit": 5, "window_seconds": 3600, "lock_seconds": 0, "enabled": True,
                   "description": "Upload initiations: 5 per hour per user."},
        "render": {"limit": 60, "window_seconds": 3600, "lock_seconds": 0, "enabled": True,
                   "description": "Render starts: 60 per hour per user AND per IP (fair-use safety limits, 2026-11-23)."},
        "rerender": {"limit": 60, "window_seconds": 3600, "lock_seconds": 0, "enabled": True,
                     "description": "Re-render / trim starts: 60 per hour per user AND per IP (fair-use safety limits, 2026-11-23)."},
        "regenerate": {"limit": 60, "window_seconds": 3600, "lock_seconds": 0, "enabled": True,
                       "description": "Re-analysis / regenerate starts: 60 per hour per user AND per IP (fair-use safety limits, 2026-11-23)."},
        "contact": {"limit": 5, "window_seconds": 3600, "lock_seconds": 0, "enabled": True,
                    "description": "Contact-form submissions: 5 per hour per IP."},
        "support": {"limit": 10, "window_seconds": 3600, "lock_seconds": 0, "enabled": True,
                    "description": "Support-ticket + Business-contact creations: 10 per hour per IP."},
        "security-report": {"limit": 5, "window_seconds": 3600, "lock_seconds": 0, "enabled": True,
                            "description": "Security reports: 5 per hour per IP."},
        "admin": {"limit": 30, "window_seconds": 60, "lock_seconds": 0, "enabled": True,
                  "description": "Admin endpoints: 30 per minute per IP."},
        "general": {"limit": 60, "window_seconds": 60, "lock_seconds": 0, "enabled": True,
                    "description": "General API: per minute per user, by plan (Free 60, Creator 120, Studio Pro 300, Business 1000).",
                    "per_plan": {"starter": 60, "creator": 120, "studio-pro": 300, "enterprise": 1000}},
    },
}

# In-memory buckets: key -> sorted list of request epoch seconds.
_BUCKETS: dict[str, list[float]] = {}
# Locks: key -> epoch second the lock expires.
_LOCKS: dict[str, float] = {}
_STORE_LOCK = threading.Lock()


def _redis_client():  # type: ignore[no-untyped-def]
    """The shared Redis client, or None when Redis is unavailable.

    Connects lazily on first use (ping-verified). A failed connect or
    ping marks Redis down for ``_REDIS_DOWN_COOLDOWN_SECONDS`` so a
    dead server costs one log line, not one timeout per request.
    ``fakeredis://`` URLs return an in-process fake (test-only)."""
    global _REDIS_CLIENT, _REDIS_CLIENT_URL, _REDIS_DOWN_UNTIL, _REDIS_WARNED_AT
    now = time.time()
    with _REDIS_LOCK:
        if _REDIS_CLIENT is not None and _REDIS_CLIENT_URL == REDIS_URL:
            if now < _REDIS_DOWN_UNTIL:
                return None
            return _REDIS_CLIENT
        if now < _REDIS_DOWN_UNTIL and _REDIS_CLIENT_URL == REDIS_URL:
            return None
        url = REDIS_URL
        try:
            if url.startswith("fakeredis://"):
                if _fakeredis_lib is None:
                    raise RuntimeError("fakeredis is not installed")
                client = _fakeredis_lib.FakeRedis(decode_responses=True)
            else:
                if _redis_lib is None:
                    raise RuntimeError("redis-py is not installed")
                client = _redis_lib.Redis.from_url(
                    url, socket_connect_timeout=2, socket_timeout=2,
                    decode_responses=True)
                client.ping()
        except Exception as exc:
            _REDIS_DOWN_UNTIL = now + _REDIS_DOWN_COOLDOWN_SECONDS
            _REDIS_CLIENT = None
            _REDIS_CLIENT_URL = url
            if now - _REDIS_WARNED_AT > 60:
                _REDIS_WARNED_AT = now
                logger.warning(
                    "Rate limiter: Redis unreachable at %s (%s) — "
                    "falling back to in-memory limits (still enforced, "
                    "per-instance, reset on restart).", url, exc)
            return None
        _REDIS_CLIENT = client
        _REDIS_CLIENT_URL = url
        _REDIS_DOWN_UNTIL = 0.0
        return client


def storage_backend() -> str:
    """Which store is actually enforcing limits right now: "redis"
    or "memory" (fallback). Used by tests and ops; never a secret."""
    return "redis" if _redis_client() is not None else "memory"


def _bucket_key(key: str) -> str:
    return f"{REDIS_KEY_PREFIX}bucket:{key}"


def _lock_key(key: str) -> str:
    return f"{REDIS_KEY_PREFIX}lock:{key}"


def _check_bucket_redis(key: str, rule: RateLimitRule, now: float, record: bool = True) -> CheckResult:
    """Sliding-window check against Redis (sorted set of hits + a
    lock key). Raises on any Redis error so the caller can fall
    back to in-memory — a Redis error must never become a 500 or
    an unlimited pass. With record=False it only peeks: no hit is
    stored and no lock is set — the caller records later, only
    when the work actually happened."""
    client = _redis_client()
    if client is None:
        raise ConnectionError("Redis unavailable")
    bucket = _bucket_key(key)
    lock = _lock_key(key)
    window = rule.window_seconds

    ttl = client.ttl(lock)
    if ttl is not None and ttl > 0:
        retry = int(ttl) + 1
        return CheckResult(allowed=False, retry_after=retry, limit=rule.limit,
                           remaining=0, reset_in=retry, locked=True)

    if not record:
        # Peek: read-only — count the in-window hits and find the
        # oldest in-window hit without removing or adding anything
        # (zcount / zrangebyscore never mutate the sorted set).
        count = client.zcount(bucket, now - window, now)
        oldest = client.zrangebyscore(bucket, now - window, now, start=0, num=1, withscores=True)
        oldest_ts = oldest[0][1] if oldest else None
        reset_in = int(window - (now - oldest_ts)) + 1 if oldest_ts is not None else window
        if count >= rule.limit:
            return CheckResult(allowed=False, retry_after=max(reset_in, 1), limit=rule.limit,
                               remaining=0, reset_in=max(reset_in, 1), locked=False)
        return CheckResult(allowed=True, retry_after=0, limit=rule.limit,
                           remaining=rule.limit - count,
                           reset_in=max(reset_in, 1))

    pipe = client.pipeline()
    pipe.zremrangebyscore(bucket, 0, now - window)
    pipe.zrange(bucket, 0, 0, withscores=True)
    pipe.zcard(bucket)
    _, oldest, count = pipe.execute()
    oldest_ts = oldest[0][1] if oldest else None

    if count >= rule.limit:
        reset_in = int(window - (now - oldest_ts)) + 1 if oldest_ts is not None else window
        reset_in = max(reset_in, 1)
        if rule.lock_seconds > 0:
            client.set(lock, "1", ex=rule.lock_seconds)
            return CheckResult(allowed=False, retry_after=rule.lock_seconds,
                               limit=rule.limit, remaining=0,
                               reset_in=rule.lock_seconds, locked=True)
        return CheckResult(allowed=False, retry_after=reset_in, limit=rule.limit,
                           remaining=0, reset_in=reset_in, locked=False)

    member = f"{now:.6f}:{uuid.uuid4().hex[:8]}"
    pipe = client.pipeline()
    pipe.zadd(bucket, {member: now})
    pipe.expire(bucket, window)
    pipe.execute()
    reset_in = int(window - (now - oldest_ts)) + 1 if oldest_ts is not None else window
    return CheckResult(allowed=True, retry_after=0, limit=rule.limit,
                       remaining=rule.limit - count - 1,
                       reset_in=max(reset_in, 1))

# Plan used when no plan header is sent — the free plan is the default,
# so anonymous traffic never gets a paid plan's higher limit.
DEFAULT_PLAN_SLUG = "starter"

# DDoS safety net: max requests/minute per IP across the whole API,
# whatever the endpoint. Fixed (not admin-configurable) on purpose —
# it is the last line of defence, not a product setting. The edge
# layer in production is Cloudflare WAF + Turnstile (see security.py).
GLOBAL_BURST_LIMIT = 300
GLOBAL_BURST_WINDOW_SECONDS = 60


class RateLimitRule(BaseModel):
    limit: int = Field(..., ge=1)
    window_seconds: int = Field(..., ge=1)
    lock_seconds: int = Field(default=0, ge=0)
    enabled: bool = True
    description: str = ""
    per_plan: dict[str, int] | None = None


class RateLimitRulePatch(BaseModel):
    """Fields an admin may change on one rule. All optional."""
    limit: int | None = Field(default=None, ge=1)
    window_seconds: int | None = Field(default=None, ge=1)
    lock_seconds: int | None = Field(default=None, ge=0)
    enabled: bool | None = None
    description: str | None = None
    per_plan: dict[str, int] | None = None


class RateLimitsUpdate(BaseModel):
    rules: dict[str, RateLimitRulePatch] = Field(default_factory=dict)


@dataclass
class CheckResult:
    allowed: bool
    retry_after: int  # seconds to wait when blocked; 0 when allowed
    limit: int
    remaining: int
    reset_in: int  # seconds until the oldest hit leaves the window
    locked: bool = False


def _read_raw() -> dict:
    if RATE_LIMITS_PATH.exists():
        try:
            with open(RATE_LIMITS_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {"version": 1, "rules": {}}
    return {"version": 1, "rules": {}}


def load_config() -> dict:
    """Full config: {"version", "note", "rules": {key: RateLimitRule}}.
    Falls back to the in-code seed when the file is missing/empty.
    Seed rules missing from an existing file are merged in (an old
    config predating a new rule — e.g. "contact" — must not leave
    that endpoint unlimited). Existing rules are never overwritten:
    an admin's edited limits always win over the seed."""
    raw = _read_raw()
    rules = raw.get("rules") or {}
    if not rules:
        rules = _SEED["rules"]
    parsed = {}
    for key, value in rules.items():
        try:
            parsed[key] = RateLimitRule(**value)
        except Exception:
            continue
    for key, value in _SEED["rules"].items():
        if key not in parsed:
            try:
                parsed[key] = RateLimitRule(**value)
            except Exception:
                continue
    return {"version": raw.get("version", 1), "note": raw.get("note", _SEED["note"]), "rules": parsed}


def save_config(config: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": config.get("version", 1),
        "note": config.get("note", _SEED["note"]),
        "rules": {k: v.model_dump() for k, v in config["rules"].items()},
    }
    tmp = RATE_LIMITS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True)
    os.replace(tmp, RATE_LIMITS_PATH)


def update_rules(update: RateLimitsUpdate) -> dict:
    """Apply an admin PATCH. Unknown rule -> ValueError; bad per-plan
    slug or non-positive limit -> ValueError (endpoint turns it 422)."""
    config = load_config()
    for key, patch in update.rules.items():
        if key not in config["rules"]:
            raise ValueError(f"Unknown rate-limit rule: {key}.")
        rule = config["rules"][key]
        changes = patch.model_dump(exclude_unset=True)
        per_plan = changes.pop("per_plan", None)
        merged = rule.model_dump()
        merged.update(changes)
        if per_plan is not None:
            known = set(rule.per_plan or {}) | {"starter", "creator", "studio-pro", "enterprise"}
            for slug, value in per_plan.items():
                if slug not in known:
                    raise ValueError(f"Unknown plan for rate limits: {slug}.")
                if not isinstance(value, int) or value < 1:
                    raise ValueError(f"Per-plan limit for {slug} must be a positive number.")
            merged_per_plan = dict(rule.per_plan or {})
            merged_per_plan.update(per_plan)
            merged["per_plan"] = merged_per_plan
        config["rules"][key] = RateLimitRule(**merged)
    save_config(config)
    return config


def reset_buckets() -> dict:
    """Clear every counter + lock, Redis and in-memory (admin test/ops
    hook). Used by the test suite between sections so one test's burst
    never leaks into the next. Does not touch the saved limits."""
    cleared = 0
    with _STORE_LOCK:
        cleared += len(_BUCKETS) + len(_LOCKS)
        _BUCKETS.clear()
        _LOCKS.clear()
    client = _redis_client()
    if client is not None:
        try:
            cursor = 0
            while True:
                cursor, keys = client.scan(cursor, match=f"{REDIS_KEY_PREFIX}*", count=200)
                if keys:
                    cleared += client.delete(*keys)
                if cursor == 0:
                    break
        except Exception as exc:  # Redis died mid-reset: log, don't crash
            logger.warning("Rate limiter: Redis reset failed (%s); "
                           "in-memory buckets were still cleared.", exc)
    return {"detail": "Rate-limit counters cleared.", "buckets_cleared": cleared}


def client_ip(request: Request) -> str:
    """Best-effort client IP. CF-Connecting-IP is authoritative behind
    Cloudflare; X-Forwarded-For is the local-dev fallback."""
    cf_ip = (request.headers.get("CF-Connecting-IP") or "").strip()
    if cf_ip:
        return cf_ip
    forwarded = (request.headers.get("X-Forwarded-For") or "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_bucket_memory(key: str, rule: RateLimitRule, now: float, record: bool = True) -> CheckResult:
    """Sliding-window check for one bucket key, in-memory. Records the
    hit when allowed (record=True). Sets a lock when the limit is hit
    and the rule locks. Also the fallback when Redis is unreachable —
    identical semantics, per-process storage only. With record=False
    it only peeks: no hit is stored, no lock is set, no bucket is
    written — the caller records later, only when the work actually
    happened."""
    window = rule.window_seconds
    with _STORE_LOCK:
        locked_until = _LOCKS.get(key, 0)
        if locked_until > now:
            return CheckResult(allowed=False, retry_after=int(locked_until - now) + 1,
                               limit=rule.limit, remaining=0,
                               reset_in=int(locked_until - now) + 1, locked=True)
        if locked_until and record:
            del _LOCKS[key]
        hits = [t for t in _BUCKETS.get(key, []) if now - t < window]
        if len(hits) >= rule.limit:
            reset_in = int(window - (now - hits[0])) + 1 if hits else window
            if rule.lock_seconds > 0 and record:
                _LOCKS[key] = now + rule.lock_seconds
                return CheckResult(allowed=False, retry_after=rule.lock_seconds,
                                   limit=rule.limit, remaining=0,
                                   reset_in=rule.lock_seconds, locked=True)
            if record:
                _BUCKETS[key] = hits
            return CheckResult(allowed=False, retry_after=max(reset_in, 1),
                               limit=rule.limit, remaining=0,
                               reset_in=max(reset_in, 1), locked=False)
        if record:
            hits.append(now)
            _BUCKETS[key] = hits
        return CheckResult(allowed=True, retry_after=0, limit=rule.limit,
                           remaining=rule.limit - len(hits),
                           reset_in=int(window - (now - hits[0])) + 1 if hits else window)


def _check_bucket(key: str, rule: RateLimitRule, now: float, record: bool = True) -> CheckResult:
    """One bucket check: Redis when reachable, in-memory fallback
    otherwise. A Redis error mid-check falls back too — the request
    is still limited, just by the per-process counters. With
    record=False it only peeks (no hit stored)."""
    try:
        return _check_bucket_redis(key, rule, now, record=record)
    except ConnectionError:
        # Redis is down (already warned, throttled, inside
        # _redis_client) — fall back silently, still limited.
        return _check_bucket_memory(key, rule, now, record=record)
    except Exception as exc:
        logger.warning("Rate limiter: Redis check failed (%s) — using "
                       "in-memory fallback for this request.", exc)
        return _check_bucket_memory(key, rule, now, record=record)


def _record_bucket_memory(key: str, rule: RateLimitRule, now: float) -> CheckResult:
    """Record one hit in the in-memory bucket. Returns the post-record
    state (allowed=True, remaining after this hit)."""
    window = rule.window_seconds
    with _STORE_LOCK:
        hits = [t for t in _BUCKETS.get(key, []) if now - t < window]
        hits.append(now)
        _BUCKETS[key] = hits
        return CheckResult(allowed=True, retry_after=0, limit=rule.limit,
                           remaining=max(rule.limit - len(hits), 0),
                           reset_in=int(window - (now - hits[0])) + 1 if hits else window)


def _record_bucket_redis(key: str, rule: RateLimitRule, now: float) -> CheckResult:
    """Record one hit in the Redis bucket (sorted set + expiry).
    Raises on any Redis error so the caller can fall back to
    in-memory. Returns the post-record state."""
    client = _redis_client()
    if client is None:
        raise ConnectionError("Redis unavailable")
    bucket = _bucket_key(key)
    window = rule.window_seconds
    member = f"{now:.6f}:{uuid.uuid4().hex[:8]}"
    pipe = client.pipeline()
    pipe.zremrangebyscore(bucket, 0, now - window)
    pipe.zadd(bucket, {member: now})
    pipe.expire(bucket, window)
    pipe.zcard(bucket)
    _, _, _, count = pipe.execute()
    oldest = client.zrange(bucket, 0, 0, withscores=True)
    oldest_ts = oldest[0][1] if oldest else None
    reset_in = int(window - (now - oldest_ts)) + 1 if oldest_ts is not None else window
    return CheckResult(allowed=True, retry_after=0, limit=rule.limit,
                       remaining=max(rule.limit - count, 0),
                       reset_in=max(reset_in, 1))


def _record_bucket(key: str, rule: RateLimitRule, now: float) -> CheckResult:
    """Record one hit: Redis when reachable, in-memory fallback
    otherwise. A Redis error mid-record falls back too — the hit is
    still counted, just by the per-process counters."""
    try:
        return _record_bucket_redis(key, rule, now)
    except ConnectionError:
        return _record_bucket_memory(key, rule, now)
    except Exception as exc:
        logger.warning("Rate limiter: Redis record failed (%s) — using "
                       "in-memory fallback for this request.", exc)
        return _record_bucket_memory(key, rule, now)


def check(rule_key: str, identity: str, rule: RateLimitRule, plan_slug: str | None = None) -> CheckResult:
    """Check one identity against a rule. The general rule's limit comes
    from the caller's plan (per_plan map), defaulting to Starter."""
    limit = rule.limit
    if rule.per_plan and plan_slug:
        limit = rule.per_plan.get(plan_slug.strip().lower(), rule.limit)
    effective = rule.model_copy(update={"limit": limit}) if limit != rule.limit else rule
    return _check_bucket(f"{rule_key}:{identity}", effective, time.time())


def peek(rule_key: str, identity: str, rule: RateLimitRule, plan_slug: str | None = None) -> CheckResult:
    """Check one identity against a rule WITHOUT recording a hit.
    Pairs with record(): peek first to enforce the limit, record
    only when the work actually happened. Used by /complete, where
    a failed or retried complete must not burn one of the 5 hourly
    uploads."""
    limit = rule.limit
    if rule.per_plan and plan_slug:
        limit = rule.per_plan.get(plan_slug.strip().lower(), rule.limit)
    effective = rule.model_copy(update={"limit": limit}) if limit != rule.limit else rule
    return _check_bucket(f"{rule_key}:{identity}", effective, time.time(), record=False)


def record(rule_key: str, identity: str, rule: RateLimitRule, plan_slug: str | None = None) -> CheckResult:
    """Record one hit for an identity against a rule (after the fact).
    Pairs with peek(): the hit counts only when the work actually
    happened — for /complete, only when a new project was created."""
    limit = rule.limit
    if rule.per_plan and plan_slug:
        limit = rule.per_plan.get(plan_slug.strip().lower(), rule.limit)
    effective = rule.model_copy(update={"limit": limit}) if limit != rule.limit else rule
    return _record_bucket(f"{rule_key}:{identity}", effective, time.time())


# --- Verified identity + server-side plan (2026-11-27) -------------------
# The general rule used to trust the X-Plan-Slug header — and the browser
# sends no plan header at all, so every paid user was capped at the
# Starter 60/min. The plan now comes from the server-owned subscription
# and the identity from the verified Bearer token. The X-Plan-Slug
# header is never read anywhere in this module.
#
# Identity rule (exactly main._signed_in_email):
# - Bearer token + Supabase configured -> verify with Supabase; the
#   email comes from Supabase, never from a client header.
# - No Bearer token + Supabase NOT configured -> local-dev fallback:
#   the X-User-Email header is the identity (the endpoints treat it
#   the same way in local dev / test servers).
# - No Bearer token + Supabase configured -> no verified identity:
#   anonymous (IP bucket, Starter limit).
# A failed verification (invalid/expired token, Supabase down) is also
# anonymous — the endpoint still returns its own 401/501/502, so the
# limiter never turns an auth failure into a pass, and never into a
# 500 either.
#
# Token verification is cached in supabase_auth (SHA-256 of the
# token -> public user, 60 s TTL) so a page load's dozen API calls
# cost one Supabase round-trip per minute, not one per request. The
# cache lives in ONE place (supabase_auth.get_user_cached) and the
# middleware shares it with the endpoints — the middleware's own
# private cache was removed 2026-11-27 so the TTL has a single
# source of truth. The cache only affects BUCKETING: a revoked
# token is still accepted here for up to the TTL window (the
# tradeoff, user-approved 2026-11-27), while the endpoint's own
# resolver re-checks through the same cache. Raw tokens are never
# stored or logged — only their hash.
async def _verified_email(request: Request) -> str | None:
    """Best-effort verified identity email for rate limiting. Never
    raises — any failure means 'anonymous'."""
    authorization = request.headers.get("Authorization") or ""
    if authorization.startswith("Bearer "):
        token = authorization[len("Bearer "):].strip()
        if not token:
            return None
        if not supabase_auth_mod.configured():
            # A Bearer token with no auth backend cannot be verified.
            return None
        # Sync fast path: a cached verification needs no thread and no
        # Supabase round-trip.
        cached = supabase_auth_mod.get_cached_user(token)
        if cached is not None:
            email = (cached.get("email") or "").strip().lower()
            return email if "@" in email else None
        try:
            # Sync httpx call — run off the event loop so one slow
            # Supabase round-trip never stalls other requests.
            # The shared cache is populated on success, so the
            # endpoint's own resolver hits it right after.
            user = await asyncio.to_thread(supabase_auth_mod.get_user_cached, token)
        except Exception:  # noqa: BLE001 - invalid token / Supabase down
            return None
        email = (user.get("email") or "").strip().lower()
        if not email or "@" not in email:
            return None
        return email
    if supabase_auth_mod.configured():
        return None
    email = (request.headers.get("X-User-Email") or "").strip().lower()
    return email if "@" in email else None


def _server_plan_slug(email: str | None) -> str:
    """The caller's server-owned plan slug. Starter when unknown, or
    when the subscription store cannot be read — fail closed to the
    lowest limit, never open."""
    if not email:
        return DEFAULT_PLAN_SLUG
    try:
        return str(subscriptions_mod.effective_plan(email).slug)
    except Exception:  # noqa: BLE001 - unreadable store means Starter
        return DEFAULT_PLAN_SLUG


def _rule_for(request: Request) -> str | None:
    """Which rule governs this request, or None for exempt paths."""
    if request.method == "OPTIONS":
        return None
    path = request.url.path
    if path in ("/api/health", "/api/version"):
        return None
    # The maintenance status poll is the maintenance heartbeat:
    # LiveProgress polls every 2 s when SSE is down. If that poll
    # counted against the per-IP general bucket, a busy page could
    # fill its own bucket and then get 429 on the very poll that
    # would show the maintenance banner. Status reads are tiny and
    # read-only; exempt them.
    if path == "/api/maintenance/status":
        return None
    if not path.startswith("/api/"):
        return None
    if request.method == "POST" and path == "/api/auth/login":
        return "login"
    if request.method == "POST" and path == "/api/staff/login":
        return "login"
    if request.method == "POST" and path == "/api/auth/google":
        return "login"
    if request.method == "POST" and path == "/api/auth/register":
        return "register"
    if request.method == "POST" and path == "/api/auth/forgot-password":
        return "forgot-password"
    if request.method == "POST" and path == "/api/contact":
        return "contact"
    if request.method == "POST" and path in ("/api/support/tickets", "/api/support/business-contact"):
        return "support"
    if request.method == "POST" and path == "/api/security/reports":
        return "security-report"
    if request.method == "POST" and path == "/api/auth/verify-reset-code":
        return "verify-reset-code"
    if request.method == "POST" and path == "/api/auth/verify-pin":
        return "verify-pin"
    if request.method == "POST" and path == "/api/auth/send-verification":
        return "verify-email-resend"
    if request.method == "POST" and path == "/api/auth/password-strength":
        return "password-strength"
    if path.startswith("/api/upload/chunks/"):
        # Chunked upload: init / chunk PUT / status / abort are parts
        # of ONE upload, not separate uploads — they ride the general
        # per-plan API limit. Only the complete call counts as an
        # upload (5/hour), once, at completion.
        if path.endswith("/complete"):
            return "upload"
        return "general"
    if path.startswith("/api/upload"):
        return "upload"
    if request.method == "POST" and path.startswith("/api/projects/") and path.endswith("/analyze"):
        return "regenerate"
    if request.method == "POST" and path.startswith("/api/projects/") and path.endswith("/render"):
        return "render"
    if request.method == "POST" and path.startswith("/api/clips/") and path.endswith("/trim"):
        return "rerender"
    if path.startswith("/api/admin"):
        return "admin"
    return "general"


def _rate_limit_headers(result: CheckResult) -> dict[str, str]:
    headers = {
        "X-RateLimit-Limit": str(result.limit),
        "X-RateLimit-Remaining": str(max(result.remaining, 0)),
        "X-RateLimit-Reset": str(result.reset_in),
    }
    if not result.allowed:
        headers["Retry-After"] = str(result.retry_after)
    return headers


def _blocked_response(rule_key: str, result: CheckResult) -> JSONResponse:
    if result.locked and rule_key == "login":
        detail = (
            f"Too many login attempts — this account is locked for "
            f"{max(result.retry_after // 60, 1)} minute(s). Try again later."
        )
    elif result.locked:
        detail = f"Too many attempts — try again in {result.retry_after} seconds."
    elif result.retry_after >= 60:
        minutes = (result.retry_after + 59) // 60
        detail = f"Too many requests — try again in about {minutes} minute(s)."
    else:
        detail = f"Too many requests — try again in {result.retry_after} seconds."
    return JSONResponse(status_code=429, content={"detail": detail},
                        headers=_rate_limit_headers(result))


async def _body_email(request: Request) -> str | None:
    """Best-effort email from a JSON request body (pre-auth endpoints).
    Starlette caches the body, so downstream handlers still read it."""
    try:
        body = await request.body()
        if not body:
            return None
        data = json.loads(body.decode("utf-8", "ignore"))
        email = str(data.get("email") or "").strip().lower()
        return email or None
    except Exception:
        return None


def is_chunked_complete(request: Request) -> bool:
    """True for POST /api/upload/chunks/{id}/complete — the one call
    that counts as an upload. Its hit is recorded only when the
    handler actually creates a new project (see dispatch)."""
    return (request.method == "POST"
            and request.url.path.startswith("/api/upload/chunks/")
            and request.url.path.endswith("/complete"))


def _new_upload_created(request: Request, response) -> bool:
    """True when /complete created a NEW project. The handler sets
    request.state.chunked_upload_created only on the fresh-success
    path (after accept_stored_file); a retried complete returns the
    stored result without setting it, and a failed complete never
    reaches it. The response must also be 2xx."""
    return (200 <= response.status_code < 300
            and bool(getattr(request.state, "chunked_upload_created", False)))


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Enforces the rule for each /api request. Login is checked twice
    — once per IP, once per email — so rotating emails from one IP, or
    hammering one email from many IPs, both hit a limit."""

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        rule_key = _rule_for(request)
        if rule_key is None:
            return await call_next(request)
        ip = client_ip(request)
        # DDoS safety net first: one IP hammering the whole API trips
        # this before any per-rule bucket is even consulted. It runs
        # through the same check() as every other rule, so it shares
        # the Redis backend (and the in-memory fallback) — admin
        # reset clears it too.
        burst = check("global", f"ip:{ip}", RateLimitRule(
            limit=GLOBAL_BURST_LIMIT, window_seconds=GLOBAL_BURST_WINDOW_SECONDS))
        if not burst.allowed:
            anticheat_mod.record_event("rate_limit_burst", ip=ip, evidence="Global burst limit")
            return _blocked_response("global", burst)
        config = load_config()
        rule = config["rules"].get(rule_key)
        if rule is None or not rule.enabled:
            return await call_next(request)

        # /complete defers its upload hit: the buckets below are
        # only recorded after the handler, and only when a new
        # project was actually created (see _new_upload_created).
        defer_upload_record = False
        record_buckets: list[tuple[str, str, RateLimitRule]] = []

        if rule_key in ("login", "register", "forgot-password", "verify-reset-code", "verify-pin", "verify-email-resend"):
            # Pre-auth: key on the IP, and (when the body carries one)
            # on the email too — a bot rotating emails still trips the
            # IP bucket, and one email hammered from many IPs still
            # trips its own bucket + lock.
            result = check(rule_key, f"ip:{ip}", rule)
            if not result.allowed:
                anticheat_mod.record_event("rate_limit_burst", ip=ip, evidence=f"Rate limit: {rule_key}")
                return _blocked_response(rule_key, result)
            email = await _body_email(request)
            if email:
                result_email = check(rule_key, f"email:{email}", rule)
                if not result_email.allowed:
                    anticheat_mod.record_event("rate_limit_burst", ip=ip, evidence=f"Rate limit: {rule_key}")
                    return _blocked_response(rule_key, result_email)
                result = result_email
        elif rule_key == "general":
            # Identity from the verified Bearer token (local-dev
            # X-User-Email fallback only when Supabase is unconfigured);
            # the limit from the server-owned subscription — the
            # X-Plan-Slug header is never trusted. Anonymous requests
            # (no verified identity) get the IP bucket + Starter limit.
            email = await _verified_email(request)
            plan_slug = _server_plan_slug(email)
            identity = f"user:{email}" if email else f"ip:{ip}"
            result = check(rule_key, identity, rule, plan_slug=plan_slug)
            if not result.allowed:
                anticheat_mod.record_event("rate_limit_burst", ip=ip, evidence="Rate limit: general")
                return _blocked_response(rule_key, result)
        elif rule_key in ("upload", "render", "rerender", "regenerate"):
            # Fair-use endpoints are limited per user AND per IP: both
            # buckets must allow the request (a bot rotating accounts
            # from one IP still trips the IP bucket; one account
            # hammering from many IPs still trips its own bucket).
            # The user bucket keys on the verified identity, never on
            # a client-sent header.
            # /complete is special: peek first, record only when a
            # new project is actually created (see _new_upload_created
            # after call_next). A failed complete (422) or a retried
            # complete (stored result) must not burn one of the 5
            # hourly uploads.
            defer_upload_record = rule_key == "upload" and is_chunked_complete(request)
            check_fn = peek if defer_upload_record else check
            result = check_fn(rule_key, f"ip:{ip}", rule)
            if not result.allowed:
                anticheat_mod.record_event("rate_limit_burst", ip=ip, evidence=f"Rate limit: {rule_key}")
                return _blocked_response(rule_key, result)
            user = await _verified_email(request)
            if user:
                result_user = check_fn(rule_key, f"user:{user}", rule)
                if not result_user.allowed:
                    anticheat_mod.record_event("rate_limit_burst", ip=ip, evidence=f"Rate limit: {rule_key}")
                    return _blocked_response(rule_key, result_user)
                result = result_user
            if defer_upload_record:
                record_buckets = [(rule_key, f"ip:{ip}", rule)]
                if user:
                    record_buckets.append((rule_key, f"user:{user}", rule))
        else:
            identity = f"ip:{ip}"
            result = check(rule_key, identity, rule)
            if not result.allowed:
                anticheat_mod.record_event("rate_limit_burst", ip=ip, evidence=f"Rate limit: {rule_key}")
                return _blocked_response(rule_key, result)

        response = await call_next(request)
        if defer_upload_record and _new_upload_created(request, response):
            # The upload really happened — count it now (both buckets).
            for rk, ident, rl in record_buckets:
                result = record(rk, ident, rl)
        for key, value in _rate_limit_headers(result).items():
            response.headers[key] = value
        return response


def public_config(config: dict) -> dict:
    """What the admin GET returns: version + every rule with its
    per-plan limits. No secrets are stored in this file."""
    return {
        "version": config.get("version", 1),
        "note": config.get("note", ""),
        "rules": {k: v.model_dump() for k, v in config["rules"].items()},
    }
