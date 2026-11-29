"""Security store: the Supabase-backed store for the anti-cheat /
points / lockout / ban system (redesign 2026-11-27).

All security-relevant state lives in Supabase tables in the TEST
project (never in local JSON files, never in memory only) so it
survives restarts and stays consistent across server instances:

  points_events, login_attempts, account_locks, device_blocks,
  flags, suspensions, bans, security_audit_log

Access is over HTTPS (PostgREST) with the service_role key — direct
Postgres (port 5432) is blocked from this VM. Configuration comes
from the environment:

  SHORTSAGE_SECURITY_SUPABASE_URL / SHORTSAGE_SECURITY_SUPABASE_SERVICE_KEY
  (fall back to the app's SUPABASE_URL / SUPABASE_SERVICE_KEY)

The store never raises into request paths by itself: every function
returns None / [] / False on error and logs the failure. Callers
that enforce (locks, bans) treat a store error as "no record"
(fail open, exactly like the old JSON store did) and log loudly.

Keys are read from the environment at runtime only and are never
logged.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

TABLES = (
    "points_events",
    "login_attempts",
    "account_locks",
    "device_blocks",
    "flags",
    "suspensions",
    "bans",
    "security_audit_log",
)


def _env(name: str, fallback: str | None = None) -> str | None:
    value = (os.environ.get(name) or "").strip()
    if value:
        return value
    if fallback:
        value = (os.environ.get(fallback) or "").strip()
        return value or None
    return None


def base_url() -> str | None:
    return _env("SHORTSAGE_SECURITY_SUPABASE_URL", "SUPABASE_URL")


def service_key() -> str | None:
    return _env("SHORTSAGE_SECURITY_SUPABASE_SERVICE_KEY", "SUPABASE_SERVICE_KEY")


def configured() -> bool:
    return bool(base_url() and service_key())


def _proxy() -> str | None:
    """Egress proxy from the environment (credentials stay in the env,
    never in code or logs). Direct egress does not work from this VM."""
    return os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None


def _client():
    """A fresh httpx client per call (the app already depends on
    httpx; no new dependency). Raises SecurityStoreError when the
    store is not configured."""
    import httpx

    url = base_url()
    key = service_key()
    if not url or not key:
        raise SecurityStoreError("security store is not configured (no Supabase URL/key)")
    # trust_env=False: httpx crashes parsing this VM's NO_PROXY list
    # (bracketed IPv6 entries like [::1]) when it builds its proxy
    # patterns ("Invalid port: ':1]'"). The proxy is passed explicitly
    # instead — same pattern as supabase_auth._client. Verification
    # stays ON; the egress proxy MITMs TLS with its own CA whose
    # bundle is at SSL_CERT_FILE. Never verify=False.
    verify = os.getenv("SSL_CERT_FILE") or True
    return httpx.Client(
        base_url=url.rstrip("/") + "/rest/v1",
        headers={
            "apikey": key,
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        },
        timeout=15.0,
        trust_env=False,
        proxy=_proxy(),
        verify=verify,
    )


class SecurityStoreError(Exception):
    pass


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def insert(table: str, row: dict) -> dict | None:
    """Insert one row. Returns the inserted row (with id) or None on
    any failure (logged, never raised)."""
    if table not in TABLES:
        logger.error("security store: unknown table %r", table)
        return None
    try:
        with _client() as client:
            resp = client.post("/" + table, json=row)
    except Exception as e:  # noqa: BLE001 - store must never break a request
        logger.error("security store insert %s failed: %s", table, e)
        return None
    if resp.status_code not in (200, 201):
        logger.error("security store insert %s -> %s: %s", table, resp.status_code, resp.text[:300])
        return None
    try:
        rows = resp.json()
    except Exception:  # noqa: BLE001
        return None
    if isinstance(rows, list) and rows:
        return rows[0]
    return None


def select(table: str, filters: dict | None = None, order: str = "created_at.desc",
           limit: int = 100) -> list[dict]:
    """Select rows. ``filters`` maps column -> ("eq"|"gte"|"lte"|"neq"|"is", value)
    or a plain value (means eq). Returns [] on any failure (logged)."""
    if table not in TABLES:
        logger.error("security store: unknown table %r", table)
        return []
    params: dict[str, str] = {"order": order, "limit": str(max(1, min(int(limit), 1000)))}
    for col, cond in (filters or {}).items():
        if isinstance(cond, tuple):
            op, value = cond
        else:
            op, value = "eq", cond
        if value is None and op == "eq":
            params[col] = "is.null"
        elif value is None:
            continue
        else:
            params[col] = f"{op}.{value}"
    try:
        with _client() as client:
            resp = client.get("/" + table, params=params)
    except Exception as e:  # noqa: BLE001
        logger.error("security store select %s failed: %s", table, e)
        return []
    if resp.status_code == 400 and "created_at" in resp.text:
        # A table without a created_at column (account_locks had only
        # updated_at until migration fix 2026-11-27): ordering by it
        # is a 42703. Retry once without the order instead of
        # fail-opening every lock read — a silent fail-open here
        # broke the whole progressive lock (no lock ever engaged).
        params.pop("order", None)
        try:
            with _client() as client:
                resp = client.get("/" + table, params=params)
        except Exception as e:  # noqa: BLE001
            logger.error("security store select %s retry failed: %s", table, e)
            return []
    if resp.status_code != 200:
        logger.error("security store select %s -> %s: %s", table, resp.status_code, resp.text[:300])
        return []
    try:
        rows = resp.json()
    except Exception:  # noqa: BLE001
        return []
    return rows if isinstance(rows, list) else []


def select_or(table: str, or_groups: list[tuple[str, str, str]], filters: dict | None = None,
              order: str = "created_at.desc", limit: int = 100) -> list[dict]:
    """Select with an OR clause: or_groups is a list of
    (column, operator, value), combined as ``or=(a.op.v,b.op.v)``.
    Plain ``filters`` are ANDed with the OR group."""
    if table not in TABLES:
        logger.error("security store: unknown table %r", table)
        return []
    or_expr = ",".join(f"{col}.{op}.{val}" for col, op, val in or_groups)
    params: dict[str, str] = {"or": f"({or_expr})", "order": order,
                              "limit": str(max(1, min(int(limit), 1000)))}
    for col, cond in (filters or {}).items():
        if isinstance(cond, tuple):
            op, value = cond
        else:
            op, value = "eq", cond
        if value is None:
            continue
        params[col] = f"{op}.{value}"
    try:
        with _client() as client:
            resp = client.get("/" + table, params=params)
    except Exception as e:  # noqa: BLE001
        logger.error("security store select_or %s failed: %s", table, e)
        return []
    if resp.status_code == 400 and "created_at" in resp.text:
        # Same guard as select(): a table without created_at must not
        # fail-open every read. Retry once without the order.
        params.pop("order", None)
        try:
            with _client() as client:
                resp = client.get("/" + table, params=params)
        except Exception as e:  # noqa: BLE001
            logger.error("security store select_or %s retry failed: %s", table, e)
            return []
    if resp.status_code != 200:
        logger.error("security store select_or %s -> %s: %s", table, resp.status_code, resp.text[:300])
        return []
    try:
        rows = resp.json()
    except Exception:  # noqa: BLE001
        return []
    return rows if isinstance(rows, list) else []


def update_by_id(table: str, row_id: int, patch: dict) -> dict | None:
    """Patch one row by id. Returns the updated row or None."""
    if table not in TABLES:
        logger.error("security store: unknown table %r", table)
        return None
    try:
        with _client() as client:
            resp = client.patch(f"/{table}?id=eq.{int(row_id)}", json=patch)
    except Exception as e:  # noqa: BLE001
        logger.error("security store update %s#%s failed: %s", table, row_id, e)
        return None
    if resp.status_code != 200:
        logger.error("security store update %s#%s -> %s: %s", table, row_id, resp.status_code, resp.text[:300])
        return None
    try:
        rows = resp.json()
    except Exception:  # noqa: BLE001
        return None
    if isinstance(rows, list) and rows:
        return rows[0]
    return None


def delete_by_filter(table: str, filters: dict) -> bool:
    """Delete rows matching ``filters`` (column -> eq value). Returns
    True on HTTP success (even when nothing matched)."""
    if table not in TABLES:
        logger.error("security store: unknown table %r", table)
        return False
    params = {col: f"eq.{value}" for col, value in filters.items()}
    try:
        with _client() as client:
            resp = client.delete("/" + table, params=params)
    except Exception as e:  # noqa: BLE001
        logger.error("security store delete %s failed: %s", table, e)
        return False
    if resp.status_code not in (200, 204):
        logger.error("security store delete %s -> %s: %s", table, resp.status_code, resp.text[:300])
        return False
    return True


def health() -> dict:
    """Table-existence check (one cheap select per table). Returns
    {table: True/False, ...} plus "configured". A False here means
    the migration has not run yet — callers must not treat it as an
    error in the request path, only as a startup warning."""
    out: dict[str, bool] = {"configured": configured()}
    if not configured():
        for table in TABLES:
            out[table] = False
        return out
    for table in TABLES:
        out[table] = _table_exists(table)
    return out


def _table_exists(table: str) -> bool:
    """True when PostgREST knows the table (a 404 means it does not
    exist yet)."""
    try:
        with _client() as client:
            resp = client.get("/" + table, params={"select": "id", "limit": "1"})
    except Exception:  # noqa: BLE001
        return False
    if resp.status_code == 404:
        return False
    return resp.status_code == 200
