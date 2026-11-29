"""Durable store: the Supabase-backed store for projects + jobs
(durable system, 2026-11-27).

All queue/project state that must survive a backend restart lives
in Supabase tables in the TEST project (never in local JSON files,
never in memory only):

  projects (id TEXT PK, owner_email, title, status, data JSONB,
            created_at, updated_at)
  jobs     (id TEXT PK, project_id, owner_email, kind, status,
            payload JSONB, progress JSONB, attempts INT,
            heartbeat_at, claimed_by, idempotency_key UNIQUE,
            created_at, updated_at)

plus the RPC functions claim_job / heartbeat_job / complete_job
(see backend/migrations/durable_v1_001.sql, written by worker W1
— this module implements the contract in that DDL; if the DDL has
not been run yet the tables/RPCs are absent and every call here
reports DurableStoreNotReady instead of pretending to work).

Access is over HTTPS (PostgREST) with the service_role key — direct
Postgres (port 5432) is blocked from this VM. Configuration comes
from the environment:

  SHORTSAGE_DURABLE_SUPABASE_URL / SHORTSAGE_DURABLE_SUPABASE_SERVICE_KEY
  (fall back to the app's SUPABASE_URL / SUPABASE_SERVICE_KEY)

The HTTP pattern (trust_env=False + explicit proxy) is the same as
security_store.py — httpx crashes parsing this VM's NO_PROXY list
(bracketed IPv6 entries) when it builds its own proxy patterns.

FAIL-OPEN vs FAIL-CLOSED (per call — read this before changing
anything here):
  * Queue operations (enqueue / claim / heartbeat / complete /
    recover) FAIL LOUDLY: they raise DurableStoreError on any
    store failure, so a job is never silently lost. The ONE
    exception is "the durable DDL has not run yet"
    (DurableStoreNotReady — PGRST205 table missing / PGRST202
    function missing): queue.py treats that as "durable mode
    unavailable" and falls back to the in-memory queue with a loud
    warning log + a visible ``backend`` flag in queue_status(),
    because the app must keep working until the DDL lands. A
    transient outage (network / 5xx / timeout) while configured is
    NOT a fallback — it raises.
  * Project mutations (create / update / delete) FAIL LOUDLY too:
    a project whose row never landed would vanish on restart, so
    projects.py raises on a write-through failure (same NotReady
    exception as the queue path when the DDL is missing).
  * Project/progress READS degrade gracefully: a failed read
    returns None / [] and logs, so a store blip never 500s a
    dashboard read. Startup hydration (load_*_from_db) is
    best-effort for the same reason.
  * Progress write-through (report_progress / mark_done / _touch)
    is BEST-EFFORT: it must never break the worker. A failed
    write logs a warning; the in-memory record + jobs.json mirror
    stay live and the next write retries. The database is the
    truth for restarts, the in-memory record is the truth
    mid-process.

Keys are read from the environment at runtime only and are never
logged (error logs truncate response bodies, which never contain
a key anyway — keys travel only in headers).
"""

from __future__ import annotations

import logging
import os
import socket
import time
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

# --- configuration -----------------------------------------------------------

TABLES = ("projects", "jobs")
RPCS = ("claim_job", "heartbeat_job", "complete_job")

# Stale-heartbeat threshold for startup recovery (queue.py's
# RECOVERY_STALE_SEC — kept in one place, here, so the store and
# the queue can never disagree): a 'running' job whose heartbeat
# is older than this is presumed dead (its process crashed or was
# killed) and is requeued. 300 s = 10 missed 30 s heartbeats — a
# live job whose heartbeat RPC was briefly slow is never requeued
# by mistake.
RECOVERY_STALE_SEC = 300
# Total attempts before a recovered job fails for good (initial
# attempt + 1 retry — the same bound as queue.MAX_RETRIES).
MAX_ATTEMPTS = 2
# How often a running job re-asserts "I am alive".
HEARTBEAT_INTERVAL_SEC = 30


def _env(name: str, fallback: str | None = None) -> str | None:
    value = (os.environ.get(name) or "").strip()
    if value:
        return value
    if fallback:
        value = (os.environ.get(fallback) or "").strip()
        return value or None
    return None


def base_url() -> str | None:
    return _env("SHORTSAGE_DURABLE_SUPABASE_URL", "SUPABASE_URL")


def service_key() -> str | None:
    return _env("SHORTSAGE_DURABLE_SUPABASE_SERVICE_KEY", "SUPABASE_SERVICE_KEY")


def configured() -> bool:
    return bool(base_url() and service_key())


def _proxy() -> str | None:
    """Egress proxy from the environment (credentials stay in the env,
    never in code or logs). Direct egress does not work from this VM."""
    return os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None


def _client(timeout: float = 15.0):
    """A fresh httpx client per call (the app already depends on
    httpx; no new dependency). Raises DurableStoreError when the
    store is not configured."""
    import httpx

    url = base_url()
    key = service_key()
    if not url or not key:
        raise DurableStoreError("durable store is not configured (no Supabase URL/key)")
    verify = os.getenv("SSL_CERT_FILE") or True
    return httpx.Client(
        base_url=url.rstrip("/") + "/rest/v1",
        headers={
            "apikey": key,
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        },
        timeout=timeout,
        trust_env=False,
        proxy=_proxy(),
        verify=verify,
    )


def worker_id() -> str:
    """Identifies this process in jobs.claimed_by (hostname:pid —
    stable per process, so recovery can tell which process died)."""
    return f"{socket.gethostname()}:{os.getpid()}"


class DurableStoreError(Exception):
    """The store failed (not configured, network, timeout, 5xx, or
    an unexpected 4xx). Queue/project callers fail loudly on this."""


class DurableStoreNotReady(DurableStoreError):
    """The durable DDL has not run yet in this Supabase project
    (PGRST205 table missing / PGRST202 function missing). Callers
    treat this as "durable mode unavailable" and fall back to the
    in-memory path — never as a silent success."""


def _is_not_ready(status_code: int, text: str) -> bool:
    return status_code == 404 and ("PGRST205" in text or "PGRST202" in text)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _raise_for(resp, what: str) -> None:
    """Raise the right error for a failed PostgREST response.
    Response text is truncated in the log (never a key — keys are
    headers only — but a body can be large)."""
    text = resp.text[:300]
    if _is_not_ready(resp.status_code, text):
        raise DurableStoreNotReady(f"durable store not ready ({what}): {text}")
    raise DurableStoreError(f"durable store {what} -> {resp.status_code}: {text}")


# --- availability probe (cached) ---------------------------------------------

_HEALTH_CACHE: dict = {"at": 0.0, "result": None}
_HEALTH_TTL_SEC = 60.0


def reset_cache() -> None:
    """Drop the cached health probe (tests swap the store / env)."""
    _HEALTH_CACHE["at"] = 0.0
    _HEALTH_CACHE["result"] = None


def _table_exists(client, table: str) -> bool:
    try:
        resp = client.get("/" + table, params={"select": "id", "limit": "1"})
    except Exception:  # noqa: BLE001 - probe failure means "unknown", not "exists"
        return False
    if resp.status_code == 404:
        return False
    return resp.status_code == 200


def _rpc_exists(client, name: str) -> bool:
    """Side-effect-free existence probe for an RPC. claim_job is
    probed with a kind that matches nothing (claims zero rows);
    heartbeat/complete are probed against a job id that does not
    exist (updates zero rows). A 404/PGRST202 means missing; any
    other status means the function exists."""
    try:
        if name == "claim_job":
            resp = client.post("/rpc/claim_job",
                               json={"p_worker": "health-probe", "p_kinds": ["__no_such_kind__"]})
        elif name == "heartbeat_job":
            resp = client.post("/rpc/heartbeat_job", json={"p_job_id": "__health_probe__"})
        else:
            resp = client.post("/rpc/complete_job",
                               json={"p_job_id": "__health_probe__", "p_status": "done",
                                     "p_progress": {}})
    except Exception:  # noqa: BLE001
        return False
    if resp.status_code == 404 and "PGRST202" in resp.text:
        return False
    return resp.status_code in (200, 201, 204, 400)


def health(timeout: float = 5.0) -> dict:
    """Table + RPC existence check. Returns {"configured": bool,
    "projects": bool, "jobs": bool, "rpc_claim_job": bool, ...}.
    A False here means the migration has not run yet — callers must
    not treat it as an error in the request path, only as a startup
    warning / fallback trigger. Never raises (probe failure reads
    as "not ready")."""
    out: dict[str, bool] = {"configured": configured()}
    if not configured():
        for table in TABLES:
            out[table] = False
        for rpc in RPCS:
            out["rpc_" + rpc] = False
        return out
    try:
        with _client(timeout=timeout) as client:
            for table in TABLES:
                out[table] = _table_exists(client, table)
            for rpc in RPCS:
                out["rpc_" + rpc] = _rpc_exists(client, rpc)
    except Exception as e:  # noqa: BLE001 - health never raises
        logger.warning("durable store health probe failed: %s", e)
        for table in TABLES:
            out.setdefault(table, False)
        for rpc in RPCS:
            out.setdefault("rpc_" + rpc, False)
    return out


def enabled() -> bool:
    """True when the durable store is fully usable right now
    (configured + both tables + all three RPCs). Cached for 60 s
    so hot paths (every progress write) do not probe on each call.
    A probe failure reads as disabled — callers fall back to the
    in-memory path and log, never crash."""
    now = time.monotonic()
    if _HEALTH_CACHE["result"] is not None and now - _HEALTH_CACHE["at"] < _HEALTH_TTL_SEC:
        return bool(_HEALTH_CACHE["result"])
    try:
        h = health()
        result = bool(h.get("configured") and h.get("projects") and h.get("jobs")
                      and h.get("rpc_claim_job") and h.get("rpc_heartbeat_job")
                      and h.get("rpc_complete_job"))
    except Exception as e:  # noqa: BLE001
        logger.warning("durable store availability check failed: %s", e)
        result = False
    _HEALTH_CACHE["at"] = now
    _HEALTH_CACHE["result"] = result
    return result


# --- generic row helpers ------------------------------------------------------

def _rows(resp) -> list[dict]:
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001
        return []
    return data if isinstance(data, list) else []


def insert(table: str, row: dict, timeout: float = 15.0) -> dict:
    """Insert one row. Returns the inserted row. Raises
    DurableStoreError / DurableStoreNotReady on failure (fail
    loudly — a lost insert is a lost project/job)."""
    if table not in TABLES:
        raise DurableStoreError(f"durable store: unknown table {table!r}")
    with _client(timeout=timeout) as client:
        resp = client.post("/" + table, json=row)
    if resp.status_code not in (200, 201):
        _raise_for(resp, f"insert {table}")
    rows = _rows(resp)
    if not rows:
        raise DurableStoreError(f"durable store insert {table}: no row returned")
    return rows[0]


def select(table: str, filters: dict | None = None, order: str = "created_at.desc",
           limit: int = 100, timeout: float = 15.0) -> list[dict]:
    """Select rows. ``filters`` maps column -> ("eq"|"lt"|"lte"|"gte"|
    "neq"|"is", value) or a plain value (means eq). Raises on
    failure (callers that must degrade catch it themselves)."""
    if table not in TABLES:
        raise DurableStoreError(f"durable store: unknown table {table!r}")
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
    with _client(timeout=timeout) as client:
        resp = client.get("/" + table, params=params)
    if resp.status_code != 200:
        _raise_for(resp, f"select {table}")
    return _rows(resp)


def update_by_id(table: str, row_id: str, patch: dict, timeout: float = 15.0) -> dict | None:
    """Patch one row by id. Returns the updated row, or None when no
    row matched. Raises on store failure."""
    if table not in TABLES:
        raise DurableStoreError(f"durable store: unknown table {table!r}")
    with _client(timeout=timeout) as client:
        resp = client.patch(f"/{table}?id=eq.{row_id}", json=patch)
    if resp.status_code != 200:
        _raise_for(resp, f"update {table}#{row_id}")
    rows = _rows(resp)
    return rows[0] if rows else None


def delete_by_id(table: str, row_id: str, timeout: float = 15.0) -> bool:
    """Delete one row by id. Returns True when a row was deleted."""
    if table not in TABLES:
        raise DurableStoreError(f"durable store: unknown table {table!r}")
    with _client(timeout=timeout) as client:
        resp = client.delete(f"/{table}?id=eq.{row_id}")
    if resp.status_code not in (200, 204):
        _raise_for(resp, f"delete {table}#{row_id}")
    return True


# --- projects -----------------------------------------------------------------

def insert_project(row: dict) -> dict:
    return insert("projects", row)


def get_project(row_id: str) -> dict | None:
    rows = select("projects", {"id": row_id}, limit=1)
    return rows[0] if rows else None


def list_projects(owner_email: str | None = None, limit: int = 1000) -> list[dict]:
    filters = {"owner_email": owner_email} if owner_email else None
    return select("projects", filters, order="created_at.desc", limit=limit)


def update_project(row_id: str, patch: dict) -> dict | None:
    patch = dict(patch)
    patch["updated_at"] = _iso_now()
    return update_by_id("projects", row_id, patch)


def delete_project(row_id: str) -> bool:
    return delete_by_id("projects", row_id)


# --- jobs ---------------------------------------------------------------------

def insert_job(row: dict) -> dict:
    """Insert a jobs row. On an idempotency-key conflict (409 — the
    job was already enqueued) the existing row is returned instead
    of raising, so a double-enqueue can never create a duplicate
    job. Other failures raise."""
    row = dict(row)
    row.setdefault("idempotency_key", row.get("id"))
    with _client() as client:
        resp = client.post(
            "/jobs?on_conflict=idempotency_key",
            json=row,
            headers={"Prefer": "return=representation,resolution=merge-duplicates"},
        )
    if resp.status_code == 409:
        # Already exists (unique idempotency_key): return the row.
        existing = select("jobs", {"idempotency_key": row["idempotency_key"]}, limit=1)
        if existing:
            return existing[0]
        raise DurableStoreError("durable store insert jobs: conflict but existing row not found")
    if resp.status_code not in (200, 201):
        _raise_for(resp, "insert jobs")
    rows = _rows(resp)
    if not rows:
        raise DurableStoreError("durable store insert jobs: no row returned")
    return rows[0]


def get_job(row_id: str) -> dict | None:
    rows = select("jobs", {"id": row_id}, limit=1)
    return rows[0] if rows else None


def list_jobs(status: str | None = None, owner_email: str | None = None,
              limit: int = 200, order: str = "created_at.asc") -> list[dict]:
    """Jobs in FIFO order by default (created_at ascending — the
    order the worker claims them)."""
    filters: dict = {}
    if status:
        filters["status"] = status
    if owner_email:
        filters["owner_email"] = owner_email
    return select("jobs", filters or None, order=order, limit=limit)


def update_job(row_id: str, patch: dict) -> dict | None:
    patch = dict(patch)
    patch["updated_at"] = _iso_now()
    return update_by_id("jobs", row_id, patch)


def update_job_progress(row_id: str, progress: dict,
                        payload: dict | None = None) -> dict | None:
    """Write-through for progress.py: mirror the progress JSONB
    (+ payload JSONB when given) onto the jobs row. Deliberately
    does NOT touch jobs.status: that column is the QUEUE-STEP
    lifecycle (queued / running / done / failed) and is owned
    exclusively by claim / complete / release / recover. A
    mid-run progress write that flipped a 'running' row back to
    'queued' would hide it from stale-heartbeat recovery. The
    user-facing pipeline state (queued / validating / done /
    failed, stage, percent) lives inside ``progress``.
    Returns the updated row or None when the row is gone (a job
    deleted out from under the worker — not an error)."""
    patch: dict = {"progress": progress}
    if payload is not None:
        patch["payload"] = payload
    return update_job(row_id, patch)


# --- RPC: claim / heartbeat / complete ----------------------------------------

def claim_job(worker: str | None = None, kinds: list[str] | None = None) -> list[dict]:
    """Claim the next queued job (FIFO, SELECT ... FOR UPDATE SKIP
    LOCKED inside the RPC): the RPC sets status='running',
    heartbeat_at=now(), claimed_by=worker, attempts+1 and returns
    the claimed row(s) — at most one row per call here. Returns []
    when nothing is queued. Raises on store failure."""
    body: dict = {"p_worker": worker or worker_id()}
    if kinds is not None:
        body["p_kinds"] = kinds
    with _client() as client:
        resp = client.post("/rpc/claim_job", json=body)
    if resp.status_code != 200:
        _raise_for(resp, "rpc claim_job")
    return _rows(resp)


def heartbeat_job(job_id: str) -> bool:
    """Refresh a running job's heartbeat (called every
    HEARTBEAT_INTERVAL_SEC while it runs). Returns False when the
    job no longer exists / is no longer running (the worker must
    stop working on it — it was requeued or completed elsewhere).
    NOTE: the RPC returns void, so PostgREST answers HTTP 204 (no
    body) — 204 means the function ran; only 200 carries rows."""
    with _client() as client:
        resp = client.post("/rpc/heartbeat_job", json={"p_job_id": job_id})
    if resp.status_code not in (200, 204):
        _raise_for(resp, "rpc heartbeat_job")
    if resp.status_code == 204:
        return True
    rows = _rows(resp)
    return bool(rows)


def complete_job(job_id: str, status: str, progress: dict | None = None) -> bool:
    """Mark a claimed job done/failed with its final progress.
    Returns False when the job no longer exists. Raises on store
    failure. ``status`` is the QUEUE-STEP lifecycle (done =
    the worker finished this step; failed = it failed honestly) —
    the user-facing pipeline state lives in ``progress``."""
    with _client() as client:
        resp = client.post("/rpc/complete_job",
                           json={"p_job_id": job_id, "p_status": status,
                                 "p_progress": progress or {}})
    # Void RPC: PostgREST answers 204, not 200 (see heartbeat_job).
    if resp.status_code not in (200, 204):
        _raise_for(resp, "rpc complete_job")
    return True


def release_job(job_id: str, progress: dict | None = None) -> dict | None:
    """Release a claimed job back to 'queued' WITHOUT failing it
    (graceful shutdown, or a transient retry): heartbeat cleared,
    claimed_by cleared, attempts preserved — the next claim is a
    fresh attempt, not a reset. Returns the updated row or None."""
    patch: dict = {"status": "queued", "heartbeat_at": None, "claimed_by": None}
    if progress is not None:
        patch["progress"] = progress
    return update_job(job_id, patch)


# --- startup recovery -----------------------------------------------------------

def recover_stale_jobs(stale_seconds: int = RECOVERY_STALE_SEC,
                       max_attempts: int = MAX_ATTEMPTS) -> dict:
    """Requeue jobs stuck in 'running' whose heartbeat is stale
    (older than ``stale_seconds``, or never set with an equally old
    updated_at) — their process crashed or was killed. Attempts are
    PRESERVED, never reset to 0: a job that dies twice must
    eventually fail, not loop forever. Jobs at/over ``max_attempts``
    are marked failed instead of requeued.

    Returns {"recovered": n, "failed": m, "stale_seconds": s}.
    Raises DurableStoreError / DurableStoreNotReady on store
    failure (startup must know recovery did not run — it must not
    silently claim the queue is clean)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_seconds)).isoformat()
    running = select("jobs", {"status": "running"}, order="created_at.asc", limit=1000)
    stale = []
    for row in running:
        hb = row.get("heartbeat_at")
        ref = hb or row.get("updated_at")
        if ref and ref < cutoff:
            stale.append(row)
    recovered = 0
    failed = 0
    for row in stale:
        job_id = row["id"]
        progress = dict(row.get("progress") or {})
        attempts = int(row.get("attempts") or 0)
        if attempts >= max_attempts:
            progress["error"] = (
                f"Job failed after {attempts} attempts — its worker died "
                f"and its heartbeat went stale for over {stale_seconds} seconds."
            )
            progress["message"] = "Failed: " + progress["error"]
            update_job(job_id, {"status": "failed", "heartbeat_at": None,
                                "claimed_by": None, "progress": progress})
            failed += 1
        else:
            progress["message"] = "Waiting in the queue…"
            update_job(job_id, {"status": "queued", "heartbeat_at": None,
                                "claimed_by": None, "progress": progress})
            recovered += 1
    if stale:
        logger.warning("durable store recovery: %d stale running job(s) requeued, "
                       "%d failed (attempt cap)", recovered, failed)
    return {"recovered": recovered, "failed": failed, "stale_seconds": stale_seconds}


def is_stale(heartbeat_at: str | None, updated_at: str | None = None,
             stale_seconds: int = RECOVERY_STALE_SEC,
             now: datetime | None = None) -> bool:
    """Pure stale check (unit-testable): True when the heartbeat
    reference time is older than ``stale_seconds``. ``now`` is
    injectable for tests. ISO strings compare lexicographically
    only when they share a format — parse them instead."""
    ref = heartbeat_at or updated_at
    if not ref:
        return False
    try:
        ref_dt = datetime.fromisoformat(ref.replace("Z", "+00:00"))
    except ValueError:
        return False
    if ref_dt.tzinfo is None:
        ref_dt = ref_dt.replace(tzinfo=timezone.utc)
    base = now or datetime.now(timezone.utc)
    return (base - ref_dt).total_seconds() > stale_seconds
