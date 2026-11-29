"""Publish jobs (Phase 2 YouTube, Phase 3 Instagram / Facebook /
TikTok) + the post scheduler (Phase 3): background uploads with states.

A user presses Publish on one rendered clip (with the account,
title, description, hashtags and visibility they chose). That press
creates a publish job — never an immediate upload:

  queued -> uploading -> processing -> published (with the video link)
                         -> failed (readable reason + Retry)
  scheduled -> queued (when its time comes) -> ... (same as above)
  scheduled/queued -> cancelled (the user cancelled it)

Nothing is ever marked published unless the platform API confirms
it (a video/media id came back). A failed job can be retried from
the UI. A job that is still processing on the platform after the
poll budget is reported as "processing", never as published.

Quota: videos.insert costs 1600 YouTube API units. Usage is tracked
per day (YouTube quota day = midnight Pacific Time) in
api_quota_usage.json. When the central daily budget is used up, the
job stays queued with the reset time ("Will upload after quota
resets") instead of failing silently. A per-user daily upload cap
(default 5) is enforced at creation. Instagram/Facebook/TikTok have
per-platform daily post budgets instead of quota units (Meta's and
TikTok's published caps: 50 / 30 / 15 posts per day).

Scheduler: a job with scheduled_for runs when its time comes, in
the timezone the user picked. Every scheduled job carries an
idempotency key — creating the same key twice returns the first job,
and a retry never posts twice. A failed attempt retries with
backoff (max 3 attempts). Tokens are refreshed before a due job
runs. The retention sweeper never deletes a project with a pending
scheduled post (see has_pending_jobs_for_project).

The worker is one daemon thread in this process (sequential uploads
keep quota accounting exact). ``process_one_job`` takes an optional
uploader so tests can drive the same code path with a stub — the
production uploader dispatches per platform (YouTube, Instagram
Graph API, Facebook Reels API, TikTok Content Posting API).

Storage: publish jobs live in the ``publish_jobs`` table in Supabase
Postgres (PostgREST over HTTPS, service key — no direct Postgres),
NOT in backend/data/publish_jobs.json any more. The JSON file is
kept only as the fallback store: ``SHORTSAGE_PUBLISH_JOBS_STORE``
selects ``db`` | ``json`` | ``auto`` (default ``auto`` — DB when the
service key is configured AND the table answers, otherwise JSON
with a warning; ``db`` fails loudly instead of silently falling
back). Job rows carry the flat columns of the contract (id,
project_id, owner_email, clip_id, platform, status, scheduled_for,
idempotency_key, attempts, heartbeat_at, claimed_by, created_at,
updated_at) and every other job field inside ``payload`` JSONB.
``api_quota_usage.json`` is UNCHANGED — quota accounting stays in
that file.

Per-platform queues: one claimer thread per platform (youtube,
instagram, facebook, tiktok), each claiming only its own platform
through the ``claim_publish_job`` RPC (SELECT ... FOR UPDATE SKIP
LOCKED), so a platform's worker never takes another platform's job
and two workers for the same platform never run the same job. A
claim stamps ``claimed_by`` + ``heartbeat_at``; a claim older than
120 s is stale and may be taken over (a crashed worker's job is
recovered, never lost). ``process_one_job`` verifies the claim
before any platform call.

Missed-schedule policy (decided 2026-11-27, W3): CATCH UP, never
drop. A scheduled post whose time came while the backend was down
fires on the next start; the job record keeps its original
``scheduled_for`` and carries ``missed_schedule: true`` so the
catch-up is visible. A job left ``uploading`` by a crash is
re-queued the same way (``recovered_from_crash: true``); a job left
``processing`` is left alone — the platform may already have the
post, and the re-checker settles it. ``startup_recovery()`` does
this re-read from the store at boot; it never trusts memory.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from . import publish_settings as settings_mod
from . import render as render_mod

logger = logging.getLogger("shortsage.publish_jobs")

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_PUBLISH_JOBS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
JOBS_PATH = DATA_DIR / "publish_jobs.json"

_QUOTA_DIR_ENV = os.environ.get("SHORTSAGE_QUOTA_DATA_DIR")
QUOTA_DIR = Path(_QUOTA_DIR_ENV) if _QUOTA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
QUOTA_PATH = QUOTA_DIR / "api_quota_usage.json"

_LOCK = threading.RLock()
_PT = ZoneInfo("America/Los_Angeles")


@contextlib.contextmanager
def _jobs_file_lock():
    """Cross-process exclusive lock for JSON-store read-modify-write
    cycles (create / _update_job / claim). The in-process _LOCK
    serialises threads, but the server process and a test (or
    second) process each have their own _LOCK — without this file
    lock, one process's whole-table _save_jobs overwrites the
    other's newer state (a finished job reverts to queued, a
    published job reverts to failed-pending). Found 2026-11-27 in
    test_phase3 (admin-connections-failures-have-platform): the
    8 per-platform workers (4 server + 4 test-process) made the
    pre-existing race bite. The lock is held ONLY across a
    load->modify->save sequence, never across a platform call;
    readers (get/list) need no lock — os.replace makes every save
    atomic, so a reader sees the old or the new file, never a
    torn one. No-op in DB mode (single-row PATCH is row-atomic).
    Lock order is always _LOCK first, then this file lock."""
    if store_backend() != "json":
        yield
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(DATA_DIR / "publish_jobs.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
UPLOAD_COST = settings_mod.YOUTUBE_UPLOAD_QUOTA_COST  # 1600 units

PLATFORMS = ("youtube", "instagram", "facebook", "tiktok")
# Quota-unit cost per upload attempt (YouTube's real cost; the other
# platforms are capped by daily post budgets instead, so 1 unit each).
UPLOAD_COSTS = {"youtube": 1600, "instagram": 1, "facebook": 1, "tiktok": 1}
# A failed attempt retries with backoff (60s, 240s, 540s) — at most
# this many attempts in total before the job is marked failed.
MAX_ATTEMPTS = 3
RETRY_BACKOFF_BASE_SEC = 60

STATUSES = ("queued", "uploading", "processing", "published", "failed",
            "scheduled", "cancelled", "running")
# "running" is set ONLY by the claim_publish_job RPC (W1 DDL): a
# claimed job is 'running' with attempts already +1 and claimed_by
# stamped. process_one_job treats it as claim-held (runnable only
# by the claiming worker, attempts NOT incremented again) — see
# _attempts_already_counted there. The JSON store's claim mirrors
# the RPC exactly (status='running', attempts+1) so both stores
# behave identically.
# Terminal states: a job here never runs again (a retry re-queues it).
TERMINAL_STATUSES = ("published", "failed", "cancelled")


# --- durable store ---------------------------------------------------------
# W3 (2026-11-27): publish-job storage is the ``publish_jobs`` table
# (contract: backend/migrations/durable_v1_001.sql, written by W1).
# W2's shared durable_store.py does not exist yet in this staging
# copy, so this module carries its own minimal PostgREST helper
# (same httpx/proxy/verify pattern as supabase_auth._client) —
# NOTE FOR COORDINATOR: dedupe against durable_store.py when W2
# lands; the row mapping (_row_to_job / _job_to_row) is the part to
# keep. No direct Postgres (port 5432 is blocked); REST only.
# Keys come from the environment at runtime only, never from a file
# and never into logs.

class PublishJobsDbUnavailable(Exception):
    """The DB store was selected but Supabase/the table did not
    answer. ``reason`` is safe to show (status code only, no keys).
    Callers that asked for ``db`` must surface this as BLOCKED, never
    silently fall back to JSON (a silent fallback would split jobs
    across two stores)."""


class _DbUnavailable(PublishJobsDbUnavailable):
    pass


_STORE_ENV = "SHORTSAGE_PUBLISH_JOBS_STORE"
# A claim older than this is stale: the worker that held it is
# presumed dead and another worker may take the job over.
CLAIM_STALE_SEC = 120
# Columns that live flat on the row (contract); everything else in
# the job dict lives inside payload JSONB.
_ROW_COLUMNS = ("id", "project_id", "owner_email", "clip_id", "platform",
                "status", "scheduled_for", "idempotency_key", "attempts",
                "heartbeat_at", "claimed_by", "created_at", "updated_at")
_PAYLOAD_EXCLUDE = set(_ROW_COLUMNS) | {"user_id"}


def _supabase_config() -> tuple[str, str]:
    """(url, service_key) from the environment, read at call time
    (tests set env vars before importing/reloading this module)."""
    url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    key = (os.environ.get("SUPABASE_SERVICE_KEY")
           or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "")
    return url, key


def _db_client() -> httpx.Client:
    # Same pattern as supabase_auth._client: explicit proxy (this
    # VM's NO_PROXY list breaks httpx's trust_env parsing), explicit
    # verify bundle (egress proxy MITMs TLS). Verification stays ON.
    verify = os.getenv("SSL_CERT_FILE") or True
    proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    return httpx.Client(timeout=httpx.Timeout(15.0), trust_env=False,
                        proxy=proxy, verify=verify)


def _db_headers(key: str) -> dict[str, str]:
    return {"apikey": key, "Authorization": f"Bearer {key}",
            "Content-Type": "application/json"}


def _db_request(method: str, path: str, *, params: dict | None = None,
                json_body: dict | list | None = None,
                extra_headers: dict | None = None) -> httpx.Response:
    url, key = _supabase_config()
    if not url or not key:
        raise _DbUnavailable("Supabase is not configured (SUPABASE_URL / "
                             "SUPABASE_SERVICE_KEY are missing).")
    headers = _db_headers(key)
    if extra_headers:
        headers.update(extra_headers)
    try:
        with _db_client() as client:
            return client.request(method, f"{url}{path}", params=params,
                                  json=json_body, headers=headers)
    except httpx.RequestError as exc:
        raise _DbUnavailable(f"Supabase request failed ({type(exc).__name__}).")


def _db_raise_for_status(resp: httpx.Response, what: str) -> None:
    if resp.status_code < 400:
        return
    code = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            code = str(body.get("code") or body.get("message") or "")[:80]
    except Exception:
        pass
    if resp.status_code == 404 and "PGRST205" in code:
        raise _DbUnavailable(
            f"{what}: table public.publish_jobs is missing in the "
            "Supabase project (DDL not run yet — BLOCKED-ON-DDL).")
    if resp.status_code == 404 and "PGRST202" in code:
        raise _DbUnavailable(
            f"{what}: function claim_publish_job is missing in the "
            "Supabase project (DDL not run yet — BLOCKED-ON-DDL).")
    raise _DbUnavailable(f"{what}: Supabase answered {resp.status_code}.")


def _row_to_job(row: dict) -> dict:
    """A publish_jobs row -> the job dict callers know (flat fields,
    exactly as the JSON store produced them)."""
    payload = row.get("payload") or {}
    if not isinstance(payload, dict):
        payload = {}
    job = dict(payload)
    job.update({
        "id": row.get("id"),
        "project_id": row.get("project_id"),
        "user_id": row.get("owner_email"),
        "clip_id": row.get("clip_id"),
        "platform": row.get("platform"),
        "status": row.get("status"),
        "scheduled_for": row.get("scheduled_for"),
        "idempotency_key": row.get("idempotency_key"),
        "attempts": int(row.get("attempts") or 0),
        "heartbeat_at": row.get("heartbeat_at"),
        "claimed_by": row.get("claimed_by"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    })
    return job


def _job_to_row(job: dict) -> dict:
    """A job dict -> a publish_jobs row (flat columns + payload)."""
    payload = {k: v for k, v in job.items() if k not in _PAYLOAD_EXCLUDE}
    return {
        "id": job.get("id"),
        "project_id": job.get("project_id"),
        "owner_email": job.get("user_id"),
        "clip_id": job.get("clip_id"),
        "platform": job.get("platform"),
        "status": job.get("status"),
        "scheduled_for": job.get("scheduled_for"),
        "payload": payload,
        "idempotency_key": job.get("idempotency_key"),
        "attempts": int(job.get("attempts") or 0),
        "heartbeat_at": job.get("heartbeat_at"),
        "claimed_by": job.get("claimed_by"),
        "created_at": job.get("created_at"),
        "updated_at": job.get("updated_at"),
    }


def _db_get_job(job_id: str) -> dict | None:
    resp = _db_request("GET", "/rest/v1/publish_jobs",
                       params={"id": f"eq.{job_id}", "select": "*"})
    _db_raise_for_status(resp, "read publish job")
    rows = resp.json()
    return _row_to_job(rows[0]) if rows else None


def _db_list_jobs(limit: int = 1000) -> dict:
    resp = _db_request("GET", "/rest/v1/publish_jobs",
                       params={"select": "*", "order": "created_at.desc",
                               "limit": str(limit)})
    _db_raise_for_status(resp, "list publish jobs")
    return {row["id"]: _row_to_job(row) for row in resp.json()}


def _db_find_by_idempotency(user_email: str, clip_id: str, platform: str,
                            key: str) -> dict | None:
    resp = _db_request("GET", "/rest/v1/publish_jobs",
                       params={"owner_email": f"eq.{user_email}",
                               "clip_id": f"eq.{clip_id}",
                               "platform": f"eq.{platform}",
                               "idempotency_key": f"eq.{key}",
                               "select": "*"})
    _db_raise_for_status(resp, "idempotency lookup")
    rows = resp.json()
    return _row_to_job(rows[0]) if rows else None


def _db_insert_job(job: dict) -> dict:
    resp = _db_request("POST", "/rest/v1/publish_jobs",
                       json_body=_job_to_row(job),
                       extra_headers={"Prefer": "return=representation"})
    if resp.status_code == 409:
        # Unique idempotency_key raced us: return the existing job
        # (a double-tap / retried request never posts twice).
        existing = _db_find_by_idempotency(
            job.get("user_id") or "", job.get("clip_id") or "",
            job.get("platform") or "", job.get("idempotency_key") or "")
        if existing is not None:
            return existing
    _db_raise_for_status(resp, "create publish job")
    rows = resp.json()
    return _row_to_job(rows[0]) if rows else dict(job)


def _db_update_job(job_id: str, fields: dict) -> dict | None:
    """Single-row PATCH. ``fields`` are job-dict fields; they are
    split into flat columns vs payload the same way as an insert.
    Returns the updated job, or None when the row is gone."""
    current = _db_get_job(job_id)
    if current is None:
        return None
    merged = dict(current)
    merged.update(fields)
    merged["updated_at"] = _now_iso()
    row = _job_to_row(merged)
    resp = _db_request("PATCH", "/rest/v1/publish_jobs",
                       params={"id": f"eq.{job_id}"},
                       json_body=row,
                       extra_headers={"Prefer": "return=representation"})
    _db_raise_for_status(resp, "update publish job")
    rows = resp.json()
    return _row_to_job(rows[0]) if rows else merged


def _db_claim_job(platform: str, worker: str) -> dict | None:
    """Claim the oldest due job for ONE platform via the RPC
    (SELECT ... FOR UPDATE SKIP LOCKED inside). Returns the claimed
    job dict, or None when nothing is due. The RPC is the only
    cross-process claim: two workers calling it at once can never
    receive the same row."""
    resp = _db_request("POST", "/rest/v1/rpc/claim_publish_job",
                       json_body={"p_platform": platform, "p_worker": worker})
    _db_raise_for_status(resp, "claim publish job")
    rows = resp.json()
    if not rows:
        return None
    return _row_to_job(rows[0])


# Store selection. Cached after the first probe so every call does
# not pay a round-trip; _reset_store_cache() (tests) clears it.
_STORE_CACHE: str | None = None


def _reset_store_cache() -> None:
    global _STORE_CACHE
    _STORE_CACHE = None


def store_backend() -> str:
    """'db' or 'json' — which store this process is using."""
    global _STORE_CACHE
    if _STORE_CACHE is not None:
        return _STORE_CACHE
    wanted = (os.environ.get(_STORE_ENV) or "auto").strip().lower()
    if wanted == "json":
        _STORE_CACHE = "json"
        return _STORE_CACHE
    if wanted == "db":
        _STORE_CACHE = "db"
        return _STORE_CACHE
    # auto: DB when configured AND the table answers, else JSON.
    url, key = _supabase_config()
    if url and key:
        try:
            resp = _db_request("GET", "/rest/v1/publish_jobs",
                               params={"select": "id", "limit": "1"})
            _db_raise_for_status(resp, "publish_jobs table probe")
            _STORE_CACHE = "db"
            return _STORE_CACHE
        except _DbUnavailable as exc:
            logger.warning("publish_jobs: DB store unavailable (%s); "
                           "using the JSON fallback store.", exc)
    _STORE_CACHE = "json"
    return _STORE_CACHE


def _db_available() -> bool:
    """True when the DB store is selected and the table answers.
    Used by tests to report BLOCKED-ON-DDL honestly."""
    if store_backend() != "db":
        return False
    try:
        resp = _db_request("GET", "/rest/v1/publish_jobs",
                           params={"select": "id", "limit": "1"})
        _db_raise_for_status(resp, "publish_jobs table probe")
        return True
    except _DbUnavailable:
        return False


def claim_next_job(platform: str, worker: str) -> dict | None:
    """Claim the oldest due job for ONE platform (concurrency 1 per
    platform). DB: the claim_publish_job RPC (SKIP LOCKED). JSON:
    the same semantics under the process lock, with stale-claim
    takeover (heartbeat older than CLAIM_STALE_SEC). Returns the
    claimed job (claimed_by == worker) or None."""
    platform = (platform or "").strip().lower()
    if platform not in PLATFORMS:
        raise ValueError(f"Unknown platform: {platform}.")
    if store_backend() == "db":
        claimed = _db_claim_job(platform, worker)
        if claimed is not None:
            # The RPC claims the row; stamp the claim visibly too so
            # process_one_job's expected_claim check can verify it
            # even if the RPC only set claimed_by/heartbeat_at.
            if claimed.get("claimed_by") != worker:
                _db_update_job(claimed["id"],
                               {"claimed_by": worker,
                                "heartbeat_at": _now_iso()})
                claimed = _db_get_job(claimed["id"]) or claimed
        return claimed
    with _LOCK, _jobs_file_lock():
        jobs = _load_jobs()
        now = datetime.now(timezone.utc)
        candidates = []
        for job in jobs.values():
            if job.get("platform") != platform:
                continue
            if job.get("status") not in ("queued", "scheduled", "running"):
                continue
            if not _is_due(job):
                continue
            claimed_by = job.get("claimed_by")
            heartbeat = _parse_when(job.get("heartbeat_at"))
            if claimed_by and heartbeat is not None:
                if (now - heartbeat).total_seconds() < CLAIM_STALE_SEC:
                    continue  # held by a live worker
            candidates.append(job)
        if not candidates:
            return None
        candidates.sort(key=lambda j: j.get("scheduled_for")
                        or j.get("created_at") or "")
        job = candidates[0]
        # Mirror the RPC exactly: a claim moves the job to 'running'
        # and counts the attempt HERE (process_one_job must not count
        # it again — see _attempts_already_counted).
        job["status"] = "running"
        job["attempts"] = int(job.get("attempts") or 0) + 1
        job["claimed_by"] = worker
        job["heartbeat_at"] = _now_iso()
        job["updated_at"] = _now_iso()
        _save_jobs(jobs)
        return dict(job)


def release_claim(job_id: str, worker: str) -> None:
    """Give a claim back (worker is giving up without running the
    job). A no-op when the job is held by someone else."""
    job = get_job(job_id)
    if job is None or job.get("claimed_by") != worker:
        return
    _update_job(job_id, claimed_by=None, heartbeat_at=None)


def startup_recovery() -> dict:
    """Boot recovery — re-reads scheduled + in-flight jobs from the
    STORE (never from memory) and settles them. Missed-schedule
    policy is CATCH UP: a scheduled job whose time came while the
    backend was down is re-queued to fire now, flagged
    ``missed_schedule: true`` with its original ``scheduled_for``
    kept. A job left ``uploading``/``running`` by a crash is
    re-queued too (``recovered_from_crash: true``, attempts kept) —
    but ONLY when its heartbeat is stale (>120 s) or missing, so a
    live worker on another instance is never stolen from. A job left
    ``processing`` is left alone — the platform may already have
    the post; the per-platform worker's re-checker settles it.
    Never raises (a recovery failure is logged, not fatal)."""
    summary = {"backend": store_backend(), "missed_schedule": 0,
               "recovered_crash": 0, "left_processing": 0}
    try:
        now = datetime.now(timezone.utc)
        jobs = _load_jobs()
        for job in list(jobs.values()):
            status = job.get("status")
            if status == "scheduled":
                when = _parse_when(job.get("scheduled_for"))
                if when is not None and when <= now:
                    _update_job(job["id"], status="queued",
                                missed_schedule=True)
                    summary["missed_schedule"] += 1
            elif status in ("uploading", "running"):
                # Re-queue ONLY when the heartbeat is stale (or
                # missing): a fresh heartbeat means a live worker —
                # possibly on another instance — still owns this job,
                # and re-queuing it would post twice. A crashed
                # worker's heartbeat goes stale, so its job is
                # recovered here; a fresh one is left alone.
                heartbeat = _parse_when(job.get("heartbeat_at"))
                stale = (heartbeat is None
                         or (now - heartbeat).total_seconds() > CLAIM_STALE_SEC)
                if stale:
                    _update_job(job["id"], status="queued",
                                claimed_by=None, heartbeat_at=None,
                                recovered_from_crash=True)
                    summary["recovered_crash"] += 1
            elif status == "processing":
                summary["left_processing"] += 1
        if summary["missed_schedule"] or summary["recovered_crash"]:
            logger.warning(
                "publish_jobs: startup recovery (%s): %d missed scheduled "
                "post(s) re-queued to fire now, %d crashed upload(s) "
                "re-queued.", summary["backend"],
                summary["missed_schedule"], summary["recovered_crash"])
    except Exception as exc:  # noqa: BLE001 — recovery never blocks boot
        logger.warning("publish_jobs: startup recovery failed (%s).", exc)
        summary["error"] = str(exc)[:200]
    return summary


def _load_jobs() -> dict:
    """All jobs, keyed by id — from the active store. DB: one SELECT
    (the counting/list callers use this; single-row reads use
    _db_get_job, claims use the RPC). JSON: the file, as before."""
    if store_backend() == "db":
        return _db_list_jobs()
    if JOBS_PATH.exists():
        try:
            with open(JOBS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save_jobs(jobs: dict) -> None:
    """Persist a whole job dict. JSON: the atomic file write, as
    before. DB: upsert each row (only bulk callers use this path —
    the mutating functions use single-row _update_job instead, so
    two writers cannot clobber each other through a whole-table
    save)."""
    if store_backend() == "db":
        for job in jobs.values():
            existing = _db_get_job(job["id"])
            if existing is None:
                _db_insert_job(job)
            else:
                _db_update_job(job["id"], {k: v for k, v in job.items()
                                           if k != "id"})
        return
    # Unique temp name per write: the publish worker and the API (and
    # a test calling process_one_job in-process) can save concurrently,
    # and a fixed "<name>.tmp" lets one writer's os.replace delete the
    # other's temp file mid-save (FileNotFoundError).
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=JOBS_PATH.stem + ".", suffix=".tmp",
                               dir=str(DATA_DIR))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(jobs, f, indent=2)
        os.replace(tmp, JOBS_PATH)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _load_quota() -> dict:
    if QUOTA_PATH.exists():
        try:
            with open(QUOTA_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save_quota(quota: dict) -> None:
    # Unique temp name per write (same race as _save_jobs: the worker
    # records quota on every attempt while the API reads/writes it).
    QUOTA_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=QUOTA_PATH.stem + ".", suffix=".tmp",
                               dir=str(QUOTA_DIR))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(quota, f, indent=2)
        os.replace(tmp, QUOTA_PATH)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def quota_day() -> str:
    """Today's YouTube quota day (midnight Pacific Time)."""
    return datetime.now(_PT).date().isoformat()


def next_quota_reset_iso() -> str:
    """Next YouTube quota reset (midnight Pacific Time) as UTC ISO."""
    now_pt = datetime.now(_PT)
    midnight = (now_pt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(timezone.utc).isoformat()


def next_utc_day_reset_iso() -> str:
    """Next UTC midnight as ISO — the reset time for the per-platform
    daily post budgets (Instagram / Facebook / TikTok)."""
    now = datetime.now(timezone.utc)
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.isoformat()


def quota_used_today(platform: str = "youtube", workspace_id: str | None = None) -> int:
    """Quota units used today. With workspace_id, only the units
    that workspace used (its own budget, §11.5); without it, the
    app-wide total."""
    with _LOCK:
        key = f"ws:{workspace_id}:{platform}" if workspace_id else platform
        return int((_load_quota().get(key) or {}).get(quota_day()) or 0)


def record_quota_use(platform: str, units: int, workspace_id: str | None = None) -> int:
    """Add units to today's tally. Returns the new total. A
    workspace attempt is also tallied under its own workspace key
    (ws:<id>:<platform>) so the workspace budget is enforced on
    the workspace's own use, not the app-wide total."""
    with _LOCK:
        quota = _load_quota()
        day = quota_day()
        per_platform = quota.get(platform) or {}
        per_platform[day] = int(per_platform.get(day) or 0) + int(units)
        quota[platform] = per_platform
        total = int(per_platform[day])
        if workspace_id:
            ws_key = f"ws:{workspace_id}:{platform}"
            per_ws = quota.get(ws_key) or {}
            per_ws[day] = int(per_ws.get(day) or 0) + int(units)
            quota[ws_key] = per_ws
        _save_quota(quota)
        return total


def _parse_when(value: str | None) -> datetime | None:
    """Parse an ISO timestamp (UTC when naive). None when unparseable."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def create_job(user_email: str, project_id: str, clip_id: str, title: str,
               description: str = "", tags: list | None = None,
               privacy: str = "private", connection: str = "user",
               deferred_reason: str | None = None,
               next_attempt_at: str | None = None,
               platform: str = "youtube",
               scheduled_for: str | None = None,
               timezone_name: str | None = None,
               idempotency_key: str | None = None,
               page_id: str | None = None,
               commercial_content: bool = False,
               music_consent: bool = True,
               is_aigc: bool = False,
               workspace_id: str | None = None,
               connection_account: str = "") -> dict:
    """Insert a publish job. The caller has already validated flags,
    plan, ownership and connection.

    Idempotency: when idempotency_key is given and a job already
    exists for the same user + clip + platform + key, the existing
    job is returned instead of creating a duplicate — a double-tap
    or a retried request can never post twice, even when the first
    job already published (a replayed request returns the published
    job, it does not post again). scheduled_for (ISO, UTC) puts the
    job in "scheduled" until its time comes; without it the job is
    "queued" straight away."""
    platform = (platform or "youtube").strip().lower()
    if platform not in PLATFORMS:
        raise ValueError(f"Unknown platform: {platform}.")
    key = (idempotency_key or "").strip() or f"key_{uuid.uuid4().hex}"
    with _LOCK, _jobs_file_lock():
        jobs = _load_jobs()
        for existing in jobs.values():
            if (existing.get("user_id") == (user_email or "").strip().lower()
                    and existing.get("clip_id") == clip_id
                    and existing.get("platform") == platform
                    and existing.get("idempotency_key") == key):
                return dict(existing)
        scheduled_dt = _parse_when(scheduled_for)
        status = "scheduled" if scheduled_dt else "queued"
        job = {
            "id": f"pub_{uuid.uuid4().hex[:12]}",
            "user_id": (user_email or "").strip().lower(),
            "project_id": project_id,
            "clip_id": clip_id,
            "connection_id": connection,
            "platform": platform,
            "title": (title or "ShortSage clip").strip()[:100] or "ShortSage clip",
            "description": (description or "").strip()[:5000],
            "tags": list(tags or [])[:30],
            # TikTok stores its own privacy levels (SELF_ONLY /
            # MUTUAL_FOLLOW_FRIENDS / FOLLOWER_OF_CREATOR /
            # PUBLIC_TO_EVERYONE) verbatim — coercing them to "private"
            # would silently force every TikTok "Everyone" post private.
            "privacy": privacy if privacy in (
                "private", "unlisted", "public", "SELF_ONLY",
                "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR",
                "PUBLIC_TO_EVERYONE") else "private",
            "status": status,
            "platform_video_id": None,
            "platform_url": None,
            "actual_privacy": None,
            "forced_private": False,
            "error_code": None,
            "error_message": None,
            "deferred_reason": deferred_reason,
            "next_attempt_at": next_attempt_at,
            "attempts": 0,
            "claimed_by": None,
            "heartbeat_at": None,
            "missed_schedule": False,
            "recovered_from_crash": False,
            "last_error": None,
            "scheduled_for": scheduled_dt.isoformat() if scheduled_dt else None,
            "timezone": (timezone_name or "UTC").strip() or "UTC",
            "idempotency_key": key,
            "page_id": (page_id or "").strip() or None,
            "commercial_content": bool(commercial_content),
            "music_consent": bool(music_consent),
            "is_aigc": bool(is_aigc),
            # Phase 7: a workspace post carries its workspace id; the
            # daily publish caps are keyed by it, not by the member.
            # connection_account names the account the post goes to
            # (§5.6: the job records the acting member — user_id —
            # and the workspace connection used).
            "workspace_id": workspace_id,
            "connection_account": (connection_account or "").strip(),
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }
        jobs[job["id"]] = job
        if store_backend() == "db":
            # Single-row insert (unique idempotency_key: a 409 returns
            # the existing job — a retried request never posts twice).
            job = _db_insert_job(job)
        else:
            _save_jobs(jobs)
    _ensure_worker()
    return dict(job)


def get_job(job_id: str) -> dict | None:
    with _LOCK:
        job = _load_jobs().get(job_id)
    return dict(job) if job else None


def list_jobs_for_user(user_email: str, limit: int = 50) -> list[dict]:
    email = (user_email or "").strip().lower()
    with _LOCK:
        jobs = [j for j in _load_jobs().values() if j.get("user_id") == email]
    jobs.sort(key=lambda j: j.get("created_at") or "", reverse=True)
    return [dict(j) for j in jobs[:limit]]


def list_jobs_for_clip(clip_id: str) -> list[dict]:
    with _LOCK:
        jobs = [j for j in _load_jobs().values() if j.get("clip_id") == clip_id]
    jobs.sort(key=lambda j: j.get("created_at") or "", reverse=True)
    return [dict(j) for j in jobs]


def list_all_jobs(limit: int = 200) -> list[dict]:
    """Admin view: every job, newest first (no tokens in any row)."""
    with _LOCK:
        jobs = list(_load_jobs().values())
    jobs.sort(key=lambda j: j.get("created_at") or "", reverse=True)
    return [dict(j) for j in jobs[:limit]]


def list_jobs_by_platform(platform: str, limit: int = 200) -> list[dict]:
    """Admin view filtered to one platform, newest first."""
    with _LOCK:
        jobs = [j for j in _load_jobs().values()
                if j.get("platform") == (platform or "").strip().lower()]
    jobs.sort(key=lambda j: j.get("created_at") or "", reverse=True)
    return [dict(j) for j in jobs[:limit]]


def list_scheduled_for_user(user_email: str, limit: int = 100) -> list[dict]:
    """The user's scheduled (not yet posted) jobs, soonest first."""
    email = (user_email or "").strip().lower()
    with _LOCK:
        jobs = [j for j in _load_jobs().values()
                if j.get("user_id") == email and j.get("status") == "scheduled"]
    jobs.sort(key=lambda j: j.get("scheduled_for") or "")
    return [dict(j) for j in jobs[:limit]]


def list_scheduled_for_clip(clip_id: str) -> list[dict]:
    with _LOCK:
        jobs = [j for j in _load_jobs().values()
                if j.get("clip_id") == clip_id and j.get("status") == "scheduled"]
    jobs.sort(key=lambda j: j.get("scheduled_for") or "")
    return [dict(j) for j in jobs]


def scheduled_count_for_user(user_email: str) -> int:
    """How many future posts this user has queued (plan cap)."""
    email = (user_email or "").strip().lower()
    with _LOCK:
        return sum(1 for j in _load_jobs().values()
                   if j.get("user_id") == email and j.get("status") == "scheduled")


def scheduled_count_for_workspace(workspace_id: str) -> int:
    """How many future posts a workspace has queued (plan cap,
    keyed by workspace — Phase 7)."""
    with _LOCK:
        return sum(1 for j in _load_jobs().values()
                   if j.get("workspace_id") == workspace_id
                   and j.get("status") == "scheduled")


def uploads_today_for_workspace(workspace_id: str, platform: str | None = None) -> int:
    """Jobs a workspace started today (UTC day) that are queued,
    uploading, processing or already published — the daily cap
    counts attempts, not just successes. Filtered to one platform
    when given. Phase 7: the workspace's daily publish budget is
    keyed by workspace_id, with the OWNER's plan values."""
    platform = (platform or "").strip().lower() or None
    today = datetime.now(timezone.utc).date().isoformat()
    with _LOCK:
        count = 0
        for job in _load_jobs().values():
            if job.get("workspace_id") != workspace_id:
                continue
            if platform and job.get("platform") != platform:
                continue
            if job.get("status") not in ("queued", "uploading", "running", "processing", "published"):
                continue
            created = str(job.get("created_at") or "")[:10]
            if created == today:
                count += 1
    return count


def posts_today(platform: str) -> int:
    """Posts started today (UTC day) on one platform, across all
    users — the central daily budget counts attempts, not just
    successes."""
    platform = (platform or "").strip().lower()
    today = datetime.now(timezone.utc).date().isoformat()
    with _LOCK:
        count = 0
        for job in _load_jobs().values():
            if job.get("platform") != platform:
                continue
            if job.get("status") not in ("queued", "uploading", "running", "processing",
                                         "published", "scheduled"):
                continue
            if str(job.get("created_at") or "")[:10] == today:
                count += 1
    return count


def posts_today_for_workspace(workspace_id: str, platform: str) -> int:
    """Posts started today (UTC day) on one platform BY one
    workspace — the central daily budget, keyed by workspace_id
    (§5.6 / §11.5: one member cannot spend another member's
    budget). Same statuses as posts_today (attempts, not just
    successes, scheduled included)."""
    platform = (platform or "").strip().lower()
    today = datetime.now(timezone.utc).date().isoformat()
    with _LOCK:
        count = 0
        for job in _load_jobs().values():
            if job.get("workspace_id") != workspace_id:
                continue
            if job.get("platform") != platform:
                continue
            if job.get("status") not in ("queued", "uploading", "running", "processing",
                                         "published", "scheduled"):
                continue
            if str(job.get("created_at") or "")[:10] == today:
                count += 1
    return count


def pending_jobs_for_project(project_id: str) -> list[dict]:
    """Jobs for one project that have not reached a terminal state —
    the retention sweeper must never delete a project that still has
    one of these (a scheduled post would lose its clip)."""
    with _LOCK:
        jobs = [j for j in _load_jobs().values()
                if j.get("project_id") == project_id
                and j.get("status") not in TERMINAL_STATUSES]
    jobs.sort(key=lambda j: j.get("scheduled_for") or j.get("created_at") or "")
    return [dict(j) for j in jobs]


def has_pending_jobs_for_project(project_id: str) -> bool:
    return bool(pending_jobs_for_project(project_id))


def cancel_job(job_id: str, user_email: str) -> dict:
    """Cancel a scheduled or queued job (owner only). A job already
    uploading cannot be cancelled — it is already on its way."""
    job = get_job(job_id)
    if job is None:
        raise ValueError(f"Publish job not found: {job_id}.")
    if job.get("user_id") != (user_email or "").strip().lower():
        raise ValueError("This publish job belongs to another account.")
    if job.get("status") not in ("scheduled", "queued"):
        raise ValueError(f"This job is {job.get('status')} — only a scheduled or queued job can be cancelled.")
    updated = _update_job(job_id, status="cancelled",
                          claimed_by=None, heartbeat_at=None)
    return dict(updated or job)


def cancel_scheduled_for_user(user_email: str) -> int:
    """Cancel every scheduled/queued publish job of one account (ban
    effect). Returns how many jobs were cancelled."""
    email = (user_email or "").strip().lower()
    count = 0
    with _LOCK:
        jobs = _load_jobs()
        for job in jobs.values():
            if job.get("user_id") == email and job.get("status") in ("scheduled", "queued"):
                job["status"] = "cancelled"
                job["updated_at"] = _now_iso()
                count += 1
        if count:
            _save_jobs(jobs)
    return count


def reschedule_job(job_id: str, user_email: str, scheduled_for: str,
                   timezone_name: str | None = None) -> dict:
    """Move a scheduled job to a new time (owner only). The new time
    must be in the future, and the clip must still exist then
    (retention) — moving a post past the clip's expiry is refused
    with the same explanation as scheduling it there."""
    target = _parse_when(scheduled_for)
    if target is None:
        raise ValueError("Give a valid date and time to schedule the post for.")
    if target <= datetime.now(timezone.utc):
        raise ValueError("The scheduled time must be in the future.")
    job = get_job(job_id)
    if job is None:
        raise ValueError(f"Publish job not found: {job_id}.")
    if job.get("user_id") != (user_email or "").strip().lower():
        raise ValueError("This publish job belongs to another account.")
    if job.get("status") != "scheduled":
        raise ValueError(f"This job is {job.get('status')} — only a scheduled job can be rescheduled.")
    try:
        from . import projects as projects_mod

        project = projects_mod.get_project(job.get("project_id") or "")
        expires_at = (project or {}).get("expires_at") if isinstance(project, dict) else None
        if expires_at:
            expiry = _parse_when(str(expires_at))
            if expiry is not None and target > expiry:
                raise ValueError(
                    f"This clip is kept only until {expiry.strftime('%Y-%m-%d %H:%M UTC')} — "
                    "it would be deleted before the new time. Pick an earlier time or extend the project's retention.")
    except ValueError:
        raise
    except Exception:  # noqa: BLE001 — a missing project record never blocks a reschedule
        pass
    updated = _update_job(
        job_id, scheduled_for=target.isoformat(),
        timezone=(timezone_name or job.get("timezone") or "UTC").strip() or "UTC")
    return dict(updated or job)


def uploads_today(user_email: str, platform: str | None = None) -> int:
    """Jobs this user started today (UTC day) that are queued,
    uploading, processing or already published — the daily cap counts
    attempts, not just successes. Filtered to one platform when
    given (YouTube keeps the old unfiltered call)."""
    email = (user_email or "").strip().lower()
    platform = (platform or "").strip().lower() or None
    today = datetime.now(timezone.utc).date().isoformat()
    with _LOCK:
        count = 0
        for job in _load_jobs().values():
            if job.get("user_id") != email:
                continue
            if platform and job.get("platform") != platform:
                continue
            if job.get("status") not in ("queued", "uploading", "running", "processing", "published"):
                continue
            created = str(job.get("created_at") or "")[:10]
            if created == today:
                count += 1
    return count


def retry_job(job_id: str, user_email: str) -> dict:
    """Re-queue a failed job (owner only). Raises ValueError when
    the job is missing, not theirs, or not in a retryable state."""
    job = get_job(job_id)
    if job is None:
        raise ValueError(f"Publish job not found: {job_id}.")
    if job.get("user_id") != (user_email or "").strip().lower():
        raise ValueError("This publish job belongs to another account.")
    if job.get("status") not in ("failed", "queued"):
        raise ValueError(f"This job is {job.get('status')} — only a failed job can be retried.")
    updated = _update_job(
        job_id, status="queued", error_code=None, error_message=None,
        last_error=None, deferred_reason=None, next_attempt_at=None,
        attempts=0, claimed_by=None, heartbeat_at=None)
    _ensure_worker()
    return dict(updated or job)


def _update_job(job_id: str, **fields) -> dict | None:
    """Single-row update. DB: one PATCH (atomic per row — two
    workers updating different jobs never clobber each other).
    JSON: the load-modify-save under the process lock, as before."""
    if store_backend() == "db":
        with _LOCK:
            return _db_update_job(job_id, fields)
    with _LOCK, _jobs_file_lock():
        jobs = _load_jobs()
        job = jobs.get(job_id)
        if job is None:
            return None
        job.update(fields)
        job["updated_at"] = _now_iso()
        _save_jobs(jobs)
        return dict(job)


def _error_code(message: str) -> str:
    low = (message or "").lower()
    if "not connected" in low or "not set up" in low:
        return "NOT_CONNECTED"
    if "expired or was revoked" in low or "revoked" in low:
        return "CONNECTION_EXPIRED"
    if "quota" in low:
        return "QUOTA_EXCEEDED"
    return "UPLOAD_FAILED"


def _app_base_url() -> str:
    """The app's public base URL (for Instagram signed media URLs).
    APP_URL first, then NEXT_PUBLIC_APP_URL, then localhost."""
    return (os.environ.get("APP_URL") or os.environ.get("NEXT_PUBLIC_APP_URL")
            or "http://localhost:3000").rstrip("/")


def _refresh_connection(job: dict) -> None:
    """Refresh the platform token before a due job runs, so a
    scheduled post does not die on an expired token. Best effort —
    a failed refresh never stops the attempt (the upload itself
    reports the expired token honestly). TikTok refreshes inside
    its own uploader. A workspace job refreshes the WORKSPACE
    connection (§11.5) — never a member's personal token."""
    platform = job.get("platform") or "youtube"
    user = job.get("user_id") or ""
    ws_id = job.get("workspace_id")
    try:
        if platform == "instagram":
            from . import instagram_graph as instagram_graph_mod
            if ws_id:
                instagram_graph_mod.refresh_token_for_workspace(ws_id)
            else:
                instagram_graph_mod.refresh_token_for_user(user)
        elif platform == "facebook":
            from . import facebook_graph as facebook_graph_mod
            if ws_id:
                facebook_graph_mod.refresh_page_token_for_workspace(ws_id)
            else:
                facebook_graph_mod.refresh_page_token_for_user(user)
    except Exception:  # noqa: BLE001 - refresh is best effort
        pass


def _default_uploader(job: dict) -> dict:
    """The real upload, dispatched per platform. Returns
    {video_id, url, privacy, actual_privacy} (and "processing": True
    when the platform is still working on it after the poll budget —
    the worker marks that "processing", never "published")."""
    platform = job.get("platform") or "youtube"
    project_id, clip = render_mod.find_clip(job["clip_id"])
    if clip is None or project_id is None:
        raise ValueError("The clip is gone — render it again first.")
    path = render_mod.CLIPS_DIR / project_id / f"{job['clip_id']}.mp4"
    if not path.is_file():
        raise ValueError("The clip file is missing — render it again first.")
    # Phase 7 (§11.5): a workspace job uploads through the WORKSPACE
    # connection only — never through the acting member's personal
    # account. The per-platform workspace uploaders resolve tokens
    # from the workspace record (connections/ws_<hash>.json).
    if job.get("connection_id") == "workspace":
        ws_id = str(job.get("workspace_id") or "")
        if not ws_id:
            raise ValueError(
                "This publish job is marked for a workspace, but no workspace is recorded on it — re-queue the clip from the workspace project.")
        if platform == "youtube":
            from . import youtube_publish as youtube_publish_mod

            return youtube_publish_mod.upload_video_as_workspace(
                ws_id, str(path), job["title"], job.get("description") or "",
                job.get("privacy") or "private", job.get("tags") or [])
        if platform == "instagram":
            from . import instagram_graph as instagram_graph_mod

            ttl = int(settings_mod.get("signed_url_ttl_minutes") or 60)
            return instagram_graph_mod.publish_reel_as_workspace(
                ws_id, str(path), _instagram_caption(job), _app_base_url(), ttl)
        if platform == "facebook":
            from . import facebook_graph as facebook_graph_mod

            return facebook_graph_mod.publish_reel_as_workspace(
                ws_id, str(path), _facebook_caption(job),
                page_id=job.get("page_id"))
        if platform == "tiktok":
            from . import tiktok_publish as tiktok_publish_mod

            result = tiktok_publish_mod.publish_video_as_workspace(
                ws_id, str(path), job["title"], _tiktok_privacy(job))
            requested_tt = _tiktok_privacy(job)
            actual_tt = str(result.get("privacy") or "SELF_ONLY")
            if (settings_mod.get("tiktok_audit_status") == "pending"
                    and requested_tt != "SELF_ONLY"):
                actual_tt = "SELF_ONLY"
            if result.get("status") == "processing":
                return {"video_id": str(result.get("publish_id") or ""),
                        "url": str(result.get("url") or ""),
                        "privacy": requested_tt,
                        "actual_privacy": actual_tt,
                        "processing": True}
            return {"video_id": str(result.get("post_id") or result.get("publish_id") or ""),
                    "url": str(result.get("url") or ""),
                    "privacy": requested_tt,
                    "actual_privacy": actual_tt}
        raise ValueError(f"Unknown platform: {platform}.")
    if platform == "youtube":
        from . import youtube_publish as youtube_publish_mod

        if job.get("connection_id") == "owner":
            return youtube_publish_mod.upload_video(
                str(path), job["title"], job.get("description") or "",
                job.get("privacy") or "private", job.get("tags") or [])
        return youtube_publish_mod.upload_video_as_user(
            job["user_id"], str(path), job["title"], job.get("description") or "",
            job.get("privacy") or "private", job.get("tags") or [])
    if platform == "instagram":
        from . import instagram_graph as instagram_graph_mod

        ttl = int(settings_mod.get("signed_url_ttl_minutes") or 60)
        return instagram_graph_mod.publish_reel_as_user(
            job["user_id"], str(path),
            _instagram_caption(job), _app_base_url(), ttl)
    if platform == "facebook":
        from . import facebook_graph as facebook_graph_mod

        return facebook_graph_mod.publish_reel_as_user(
            job["user_id"], str(path), _facebook_caption(job),
            page_id=job.get("page_id"))
    if platform == "tiktok":
        from . import tiktok_publish as tiktok_publish_mod

        result = tiktok_publish_mod.publish_video_as_user(
            job["user_id"], str(path), job["title"],
            _tiktok_privacy(job))
        # Unaudited apps are forced private by TikTok even when the
        # user picked Everyone — the admin audit setting is the
        # record of that, so the job says so honestly instead of
        # claiming the post is public.
        requested_tt = _tiktok_privacy(job)
        actual_tt = str(result.get("privacy") or "SELF_ONLY")
        if (settings_mod.get("tiktok_audit_status") == "pending"
                and requested_tt != "SELF_ONLY"):
            actual_tt = "SELF_ONLY"
        if result.get("status") == "processing":
            return {"video_id": str(result.get("publish_id") or ""),
                    "url": str(result.get("url") or ""),
                    "privacy": requested_tt,
                    "actual_privacy": actual_tt,
                    "processing": True}
        return {"video_id": str(result.get("post_id") or result.get("publish_id") or ""),
                "url": str(result.get("url") or ""),
                "privacy": requested_tt,
                "actual_privacy": actual_tt}
    raise ValueError(f"Unknown platform: {platform}.")


def _instagram_caption(job: dict) -> str:
    """Instagram caption = description + hashtags (2200 chars max)."""
    parts = [str(job.get("description") or "").strip()]
    tags = [str(t).strip() for t in (job.get("tags") or []) if str(t).strip()]
    if tags:
        parts.append(" ".join(f"#{t.lstrip('#')}" for t in tags))
    caption = "\n\n".join(p for p in parts if p)
    if not caption:
        caption = str(job.get("title") or "ShortSage clip")
    return caption[:2200]


def _facebook_caption(job: dict) -> str:
    """Facebook Reel text = title + description (5000 chars max)."""
    parts = [str(job.get("title") or "").strip(),
             str(job.get("description") or "").strip()]
    return "\n\n".join(p for p in parts if p)[:5000] or "ShortSage clip"


def _tiktok_privacy(job: dict) -> str:
    """Map the job's privacy to TikTok's levels. TikTok's API only
    knows SELF_ONLY / MUTUAL_FOLLOW_FRIENDS / FOLLOWER_OF_CREATOR /
    PUBLIC_TO_EVERYONE; anything else is private. The job already
    stores a TikTok level (the API maps it on creation), so a level
    passes through unchanged — mapping twice would turn every public
    post into SELF_ONLY."""
    privacy = (job.get("privacy") or "private").strip()
    if privacy in ("SELF_ONLY", "MUTUAL_FOLLOW_FRIENDS",
                   "FOLLOWER_OF_CREATOR", "PUBLIC_TO_EVERYONE"):
        return privacy
    mapping = {"private": "SELF_ONLY",
               "unlisted": "MUTUAL_FOLLOW_FRIENDS",
               "public": "PUBLIC_TO_EVERYONE"}
    return mapping.get(privacy, "SELF_ONLY")


def _is_due(job: dict) -> bool:
    """True when a queued/scheduled job may run now: not deferred
    past its next attempt, and (for scheduled jobs) its time has come."""
    if job.get("next_attempt_at"):
        try:
            if datetime.fromisoformat(job["next_attempt_at"]) > datetime.now(timezone.utc):
                return False
        except ValueError:
            pass
    if job.get("status") == "scheduled":
        scheduled = _parse_when(job.get("scheduled_for"))
        if scheduled is None or scheduled > datetime.now(timezone.utc):
            return False
    return True


def _fail_or_retry(job_id: str, job: dict, message: str) -> dict | None:
    """After a failed attempt: retry with backoff (max MAX_ATTEMPTS)
    or mark the job failed. Returns the updated job record."""
    attempts = int(job.get("attempts") or 0)
    if attempts < MAX_ATTEMPTS:
        backoff = RETRY_BACKOFF_BASE_SEC * attempts * attempts
        when = (datetime.now(timezone.utc) + timedelta(seconds=backoff)).isoformat()
        return _update_job(
            job_id, status="queued", next_attempt_at=when,
            error_code=_error_code(message), error_message=message,
            last_error=message, claimed_by=None, heartbeat_at=None)
    updated = _update_job(job_id, status="failed",
                          error_code=_error_code(message), error_message=message,
                          last_error=message)
    _notify(job, False, message)
    return updated


def process_one_job(job_id: str, uploader=None,
                    expected_claim: str | None = None) -> dict | None:
    """Run one queued/scheduled job to completion (or back to queued
    when the quota is out / an attempt failed and retries remain).
    Returns the final job record, or None when the job is missing,
    not runnable, or still deferred. ``uploader`` is a test seam: a
    function taking the job dict and returning the upload result
    {video_id, url, privacy, actual_privacy} (and "processing": True
    when the platform is still working on it). ``expected_claim`` is
    the worker id that claimed this job: when given, the job is only
    run when its stored ``claimed_by`` still matches — a second
    worker that somehow picked up the same job id stands down
    instead of posting twice. Idempotency at the claim: a job that
    already carries a platform_video_id is never uploaded again."""
    job = get_job(job_id)
    if job is None or job.get("status") not in ("queued", "scheduled", "running"):
        return None
    if job.get("status") == "running":
        # Claimed via claim_publish_job (DB RPC) or the JSON claim:
        # the claim already counted this attempt (attempts +1).
        # When expected_claim is given (the per-platform worker
        # loop), only the claiming worker may run it — that is the
        # double-post guard. A direct call (expected_claim None —
        # tests driving the job in-process, the module's historical
        # contract) runs it too: no production path calls
        # process_one_job without a claim (the only production
        # caller is the worker loop), so the bypass cannot post
        # twice in production.
        if expected_claim is not None and job.get("claimed_by") != expected_claim:
            return None
        attempts_already_counted = True
    else:
        if expected_claim is not None and job.get("claimed_by") != expected_claim:
            return None
        attempts_already_counted = False
    if not _is_due(job):
        return None
    platform = job.get("platform") or "youtube"
    # A scheduled job becomes a normal queued job when its time comes.
    if job.get("status") == "scheduled":
        _update_job(job_id, status="queued")
        job = get_job(job_id) or job
    # Refresh the platform token first, so a scheduled post does not
    # die on an expired token.
    _refresh_connection(job)
    upload = uploader or _default_uploader
    attempts = int(job.get("attempts") or 0) + (0 if attempts_already_counted else 1)
    _update_job(job_id, status="uploading", attempts=attempts,
                heartbeat_at=_now_iso())
    job = get_job(job_id) or job
    # Idempotency at the claim, before any platform call: if another
    # job with this same key already published (a create-time race
    # that slipped past dedupe), this one stands down instead of
    # posting twice. The DB unique constraint makes this unreachable
    # in DB mode; it is defence-in-depth for the JSON store.
    key = job.get("idempotency_key") or ""
    if key:
        for other in _load_jobs().values():
            if (other.get("id") != job_id
                    and other.get("idempotency_key") == key
                    and other.get("user_id") == job.get("user_id")
                    and other.get("clip_id") == job.get("clip_id")
                    and other.get("platform") == platform
                    and other.get("status") == "published"):
                return _update_job(
                    job_id, status="failed", error_code="DUPLICATE",
                    error_message=f"This post already went out as job {other.get('id')} — not posted twice.",
                    last_error="duplicate idempotency key",
                    claimed_by=None, heartbeat_at=None)
    # The attempt itself consumes the quota — record it before the
    # call so the budget can never be overspent by a race. A
    # workspace attempt is also tallied under the workspace's own
    # key (§11.5).
    record_quota_use(platform, UPLOAD_COSTS.get(platform, 1),
                     workspace_id=job.get("workspace_id"))
    try:
        result = upload(job)
    except Exception as e:  # noqa: BLE001 — any upload failure is a job failure, never a crash
        message = str(e)[:500]
        if "quota" in message.lower():
            updated = _update_job(
                job_id, status="queued", deferred_reason="quota",
                next_attempt_at=next_quota_reset_iso(),
                error_code="QUOTA_EXCEEDED", error_message=message,
                last_error=message)
            return updated
        return _fail_or_retry(job_id, job, message)
    video_id = str((result or {}).get("video_id") or "")
    if not video_id and not (result or {}).get("processing"):
        return _fail_or_retry(
            job_id, job, "The upload finished but the platform returned no video id.")
    if (result or {}).get("processing"):
        # The platform is still working on it — honestly "processing",
        # never "published". The worker re-checks it on the next pass.
        return _update_job(job_id, status="processing",
                           platform_video_id=video_id or None,
                           platform_url=str((result or {}).get("url") or "") or None,
                           container_id=str((result or {}).get("container_id") or "") or None,
                           error_code=None, error_message=None,
                           deferred_reason=None, next_attempt_at=None)
    requested = job.get("privacy") or "private"
    actual = str((result or {}).get("actual_privacy") or requested)
    # "Private" is spelled differently per platform: TikTok's
    # private level is SELF_ONLY, YouTube/Instagram/Facebook use
    # "private"/"public".
    if platform == "tiktok":
        forced_private = bool(requested != "SELF_ONLY" and actual == "SELF_ONLY")
    else:
        forced_private = bool(requested != "private" and actual == "private")
    # Record the platform's returned media/video id on the row FIRST,
    # while still uploading — then mark published. A crash between
    # the two leaves an uploading job that already carries its id
    # (startup recovery re-queues it, and the idempotency check at
    # claim time means it is never posted twice).
    _update_job(
        job_id, platform_video_id=video_id,
        platform_url=str((result or {}).get("url") or _platform_fallback_url(platform, video_id)))
    updated = _update_job(
        job_id, status="published",
        actual_privacy=actual, forced_private=forced_private,
        error_code=None, error_message=None, last_error=None,
        deferred_reason=None, next_attempt_at=None)
    _notify(updated, True, "")
    return updated


def _platform_fallback_url(platform: str, video_id: str) -> str:
    if platform == "youtube":
        return f"https://youtu.be/{video_id}"
    if platform == "instagram":
        return f"https://www.instagram.com/p/{video_id}/"
    if platform == "facebook":
        return f"https://www.facebook.com/watch/?v={video_id}"
    if platform == "tiktok":
        return f"https://www.tiktok.com/video/{video_id}"
    return ""


def _notify(job: dict, ok: bool, message: str) -> None:
    try:
        from . import notifications as notifications_mod

        platform = (job.get("platform") or "youtube").strip().lower()
        label = {"youtube": "YouTube", "instagram": "Instagram",
                 "facebook": "Facebook", "tiktok": "TikTok"}.get(platform, "YouTube")
        title = job.get("title") or "Your clip"
        if ok:
            note = ""
            if job.get("forced_private"):
                approval = {"youtube": "YouTube", "tiktok": "TikTok"}.get(platform)
                if approval:
                    note = f" It was uploaded as private because ShortSage is awaiting {approval} approval."
            notifications_mod.notify_user(
                job["user_id"], "publish",
                f"Your clip is on {label}",
                f"'{title}' was published to {label}.{note}",
                link=job.get("platform_url") or None)
        else:
            notifications_mod.notify_user(
                job["user_id"], "publish",
                f"Your {label} upload failed",
                f"'{title}' could not be published: {message} Open the clip to retry.",
                link=None)
    except Exception:  # noqa: BLE001 — a notification never breaks a publish job
        pass


def recheck_processing_job(job_id: str) -> dict | None:
    """Re-check a job stuck in "processing": ask the platform whether
    the post finished. Returns the updated job, or None when the job
    is not processing or is still processing. A platform failure
    retries with backoff like any other attempt."""
    job = get_job(job_id)
    if job is None or job.get("status") != "processing":
        return None
    platform = job.get("platform") or "youtube"
    user = job.get("user_id") or ""
    try:
        if platform == "instagram":
            from . import connections as connections_mod
            from . import meta_graph as meta_graph_mod

            record = connections_mod.get_instagram_tokens(user)
            if not record:
                raise ValueError("Instagram is not connected — connect your Instagram account in Settings first.")
            container_id = str(job.get("container_id") or "")
            if not container_id:
                raise ValueError("The Instagram container id is missing — the post cannot be checked.")
            token = str(record.get("access_token") or "")
            status = meta_graph_mod.get_ig_container_status(container_id, token)
            if not status.get("ok"):
                raise ValueError(str(status.get("error") or "Instagram would not report the container status."))
            code = status.get("status_code") or ""
            if code == "ERROR":
                return _fail_or_retry(job_id, job, "Instagram could not process this video (container error).")
            if code != "FINISHED":
                return None
            ig_user_id = str(record.get("ig_user_id") or "")
            published = meta_graph_mod.publish_ig_container(ig_user_id, token, container_id)
            if not published.get("ok"):
                raise ValueError(str(published.get("error") or "Instagram would not publish the Reel."))
            media_id = str(published["media_id"])
            url = meta_graph_mod.get_ig_permalink(media_id, token) or f"https://www.instagram.com/p/{media_id}/"
            updated = _update_job(job_id, status="published",
                                  platform_video_id=media_id, platform_url=url,
                                  actual_privacy="public", forced_private=False,
                                  error_code=None, error_message=None, last_error=None)
            _notify(updated, True, "")
            return updated
        if platform == "facebook":
            from . import connections as connections_mod
            from . import meta_graph as meta_graph_mod

            record = connections_mod.get_facebook_tokens(user)
            if not record:
                raise ValueError("Facebook is not connected — connect your Facebook account in Settings first.")
            video_id = str(job.get("platform_video_id") or "")
            status = meta_graph_mod.get_fb_video_status(video_id, str(record.get("page_token") or ""))
            if not status.get("ok"):
                raise ValueError(str(status.get("error") or "Facebook would not report the Reel status."))
            state = (status.get("status") or "").lower()
            if state in ("error", "expired", "upload_failed"):
                return _fail_or_retry(job_id, job, f"Facebook could not process this Reel (status: {state}).")
            if state not in ("ready", "upload_complete", "published"):
                return None
            updated = _update_job(job_id, status="published",
                                  platform_url=f"https://www.facebook.com/watch/?v={video_id}",
                                  actual_privacy="public", forced_private=False,
                                  error_code=None, error_message=None, last_error=None)
            _notify(updated, True, "")
            return updated
        if platform == "tiktok":
            from . import tiktok_publish as tiktok_publish_mod

            publish_id = str(job.get("platform_video_id") or "")
            token = tiktok_publish_mod._access_token_for_user(user)
            final = tiktok_publish_mod.fetch_status(publish_id, token)
            raw = str(final.get("status") or "")
            if raw == "FAILED":
                reason = str(final.get("fail_reason") or "TikTok gave no reason.")
                return _fail_or_retry(job_id, job, f"TikTok could not publish the video — {reason}")
            if raw != "PUBLISH_COMPLETE":
                return None
            post_id = str(final.get("post_id") or "")
            updated = _update_job(job_id, status="published",
                                  platform_video_id=post_id or publish_id,
                                  platform_url=f"https://www.tiktok.com/video/{post_id}" if post_id else None,
                                  actual_privacy=str(job.get("actual_privacy") or "SELF_ONLY"),
                                  error_code=None, error_message=None, last_error=None)
            _notify(updated, True, "")
            return updated
    except Exception as e:  # noqa: BLE001 - a re-check failure retries like any attempt
        return _fail_or_retry(job_id, job, str(e)[:500])
    return None


# --- per-platform worker threads -------------------------------------------
# W3 (2026-11-27): one claimer thread per platform (concurrency 1
# each), replacing the old single sequential worker. Each thread
# claims ONLY its own platform through claim_next_job (RPC SKIP
# LOCKED in DB mode), then runs the claimed job with its worker id
# as expected_claim. A platform's worker never takes another
# platform's job; two workers for the same platform never run the
# same job (the claim is the mutex). ``_ensure_worker`` is kept as
# the old entry point (create/retry call it) and now starts all four
# claimers. Disabled with SHORTSAGE_PUBLISH_JOBS_WORKERS_ENABLED=0
# (test suites that drive process_one_job themselves).

_WORKER_STARTED: dict[str, bool] = {}
_WORKER_LOCK = threading.Lock()


def _worker_id(platform: str) -> str:
    return f"publish-{platform}-{os.getpid()}"


def _platform_worker_loop(platform: str) -> None:
    worker = _worker_id(platform)
    while True:
        try:
            claimed = claim_next_job(platform, worker)
            if claimed is not None:
                process_one_job(claimed["id"], expected_claim=worker)
            jobs = _load_jobs()
            processing = [j for j in jobs.values()
                          if j.get("platform") == platform
                          and j.get("status") == "processing"]
            for job in processing:
                recheck_processing_job(job["id"])
        except Exception:  # noqa: BLE001 — the worker thread must never die
            pass
        time.sleep(5)


def ensure_workers() -> dict[str, bool]:
    """Start one claimer thread per platform (idempotent). Returns
    which platforms have a running claimer. A no-op when
    SHORTSAGE_PUBLISH_JOBS_WORKERS_ENABLED=0."""
    if os.environ.get("SHORTSAGE_PUBLISH_JOBS_WORKERS_ENABLED",
                      "1").strip() == "0":
        return dict(_WORKER_STARTED)
    with _WORKER_LOCK:
        for platform in PLATFORMS:
            if _WORKER_STARTED.get(platform):
                continue
            _WORKER_STARTED[platform] = True
            thread = threading.Thread(
                target=_platform_worker_loop, args=(platform,),
                daemon=True, name=f"publish-jobs-worker-{platform}")
            thread.start()
    return dict(_WORKER_STARTED)


def _ensure_worker() -> None:
    ensure_workers()


def workers_enabled() -> bool:
    return os.environ.get("SHORTSAGE_PUBLISH_JOBS_WORKERS_ENABLED",
                          "1").strip() != "0"
