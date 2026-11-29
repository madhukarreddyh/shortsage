# Durable queue + job/project stores — operations

ShortSage's queue, projects and job progress live in Postgres
(Supabase, TEST project for now) so they survive a backend
restart. This doc is for the person who runs the server. It does
NOT install anything on this VM — there is no systemd/supervisor
unit installed here; the unit below is a template to copy onto
the host.

## What lives where

| State | Table | Notes |
|---|---|---|
| Projects (+ clips, transcripts, highlights in `data`) | `projects` | Full project dict in `data` JSONB; `owner_email` / `title` / `status` mirrored as columns. |
| Queue jobs + progress | `jobs` | `status` is the QUEUE-STEP lifecycle (`queued` / `running` / `done` / `failed`); the user-facing pipeline state (`stage`, `percent`, `error`, …) is in `progress` JSONB; the rest of the record is in `payload` JSONB. |
| Worker claim | RPC `claim_job` | FIFO, `SELECT … FOR UPDATE SKIP LOCKED`; sets `running`, `heartbeat_at=now()`, `claimed_by`, `attempts+1`. |
| Heartbeat | RPC `heartbeat_job` | Every 30 s while a job runs. |
| Completion | RPC `complete_job` | `done` / `failed` + final `progress`. |

Schema: `backend/migrations/durable_v1_001.sql` (worker W1).
Code: `backend/app/durable_store.py`, `app/queue.py`,
`app/projects.py`, `app/progress.py`.

## Numbers (all documented in code — do not change one without the other)

- Heartbeat interval: **30 s** (`HEARTBEAT_INTERVAL_SEC`).
- Stale threshold: **300 s (5 minutes)** (`RECOVERY_STALE_SEC`).
  A `running` job whose heartbeat is older than this is presumed
  dead. 5 minutes was chosen over 2× the heartbeat interval
  (60 s) deliberately: 60 s could requeue a live job whose
  heartbeat RPC was briefly slow; 300 s needs 10 consecutive
  missed heartbeats.
- Attempt cap: **2 total attempts** (`MAX_ATTEMPTS` = initial + 1
  retry). A job that dies twice fails for good; attempts are
  NEVER reset to 0 by recovery, so a crashing job cannot loop
  forever.
- Per-job timeout: **1800 s default** (admin setting
  `job_timeout_sec`, 1–7200 s). A timed-out job fails honestly
  and is NEVER retried — its handler thread cannot be killed
  from Python and may still be running as an orphaned daemon
  thread.
- Retry: at most **1 retry**, TRANSIENT errors only (timeout,
  connection/network, rate limit, 502/503/504). Validation
  errors are never retried.
- Shutdown grace: **30 s** (`SHUTDOWN_GRACE_SEC`). Running jobs
  may finish inside it; anything still running is released back
  to `queued` with its heartbeat cleared.
- Concurrency: admin setting `max_heavy_jobs`, default **1**,
  range 1–8, read live on every job start.

## Startup

On boot, before any worker claims (workers start lazily on first
enqueue), the backend runs, in order:

1. `queue.recover_stale_jobs()` — requeues stale `running` jobs
   (attempts preserved), fails the ones at the attempt cap.
2. `projects.load_projects_from_db()` — hydrates the project cache.
3. `progress.load_jobs_from_db()` — hydrates the progress cache
   (non-terminal jobs + 200 most recent).

If the durable store is not configured, or its DDL has not run
yet, all three are no-ops with a warning log and the backend runs
on the in-memory queue exactly as before — check
`GET /api/admin/queue` (`backend` field) and `/api/health`
(`queue_depth.backend`) to see which backend is live. `postgres`
means durable; `in-memory (…)` names the reason.

## Restart policy (template — copy to the host, do not run here)

```ini
[Unit]
Description=ShortSage backend
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=shortsage
WorkingDirectory=/srv/shortsage/backend
EnvironmentFile=/srv/shortsage/backend/.env
ExecStart=/srv/shortsage/backend/.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# Let the app finish its graceful shutdown (30 s grace + margin)
# instead of SIGKILLing a job mid-render.
TimeoutStopSec=60
KillMode=mixed
KillSignal=SIGTERM
# Always come back: a crash must not need a human to restart it.
Restart=always
RestartSec=5
# Never restart forever on a config error: 5 failures in 10 min
# stops the loop so a bad deploy is visible instead of spinning.
StartLimitIntervalSec=600
StartLimitBurst=5

[Install]
WantedBy=multi-user.target
```

Health checks (what a supervisor / load balancer should poll):

- `GET /api/health` → 200 with `{"status": "ok", …,
  "queue_depth": {"backend": "postgres", "pending": N,
  "active": M}}`. A `pending` count that keeps growing while
  `active` stays 0 means the workers are not claiming — check
  the logs for `claim_job failed`.
- `GET /api/admin/queue` (admin session) → full queue state.

What a restart does to jobs: `running` jobs are recovered on the
next boot (see Startup). `queued` jobs are claimed normally.
`done` / `failed` jobs are never re-run. A job released by a
graceful shutdown is `queued` again and runs from scratch on the
next boot — handlers re-run the pipeline from stage 0, and
progress is reset to 0% on release, so nothing claims partial
work as complete.

## Redis (optional speed layer — OFF by default)

No Redis is needed or used. If one is ever added as a cache in
front of the jobs table, ALL of the following are mandatory:

- AOF persistence ON (`appendonly yes`, `appendfsync everysec`
  minimum) — Redis with persistence OFF keeps data in RAM only
  and a restart/crash can still lose jobs.
- Redis is rebuildable from Postgres at any time and is NEVER
  the only copy of a job, a project, or progress. If Redis is
  wiped, the queue is rebuilt by re-reading the `jobs` table.
- No queue operation may depend on Redis being up: a Redis
  failure falls back to direct Postgres access.

## Failure modes

| Symptom | Cause / fix |
|---|---|
| `backend: in-memory (durable store not configured …)` | No Supabase URL/key in env. Set `SUPABASE_URL` + `SUPABASE_SERVICE_KEY` (or the `SHORTSAGE_DURABLE_*` overrides) and restart. |
| `backend: in-memory (… tables/RPCs missing — DDL not run yet?)` | The durable migration has not run in this Supabase project. Run `backend/migrations/durable_v1_001.sql` and restart. Jobs keep working in-memory meanwhile; they just do not survive a restart. |
| Enqueue raises `DurableStoreError` | The store IS configured but failing (network / 5xx / timeout). This is deliberate: a job is never silently lost. Fix connectivity / Supabase, then retry the upload — nothing was enqueued. |
| A job sits `running` forever | Its worker died without a graceful shutdown AND recovery did not run (e.g. the backend was started with the store off). Restart with the store on: recovery requeues it (or fails it at the attempt cap). |
| Same job runs twice | Only possible if two processes claim without the RPC (e.g. an old in-memory worker + a durable worker on the same data). Never run two backends against one Supabase project with different queue modes. |
| `pending` grows, `active` stays 0 | Workers are not claiming: check logs for `claim_job failed` (RPC missing → run the DDL) or `max_heavy_jobs` set to an unreachable value. |

## What this does NOT cover

- Publish jobs (`publish_jobs.py`) and scheduled posts still use
  their own JSON stores — out of scope for this build.
- Usage limits / credits / payments are untouched.
- The 60 s login-token cache is untouched.
