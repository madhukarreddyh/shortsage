# ShortSage deploy runbook (Phase 7A deploy prep)

> **Status: NO live deploy has happened. Hosting is NOT chosen yet.**
> The user has not picked Railway, Render, Vercel, or a VPS. Everything
> below is ready to run the moment they choose — nothing in this file
> deploys anything by itself. Do NOT deploy, create accounts, or spend
> money without the user's explicit go-ahead for a specific host.

## 0. What is ready

| Piece | File | State |
|---|---|---|
| Backend image | `backend/Dockerfile` | Builds the FastAPI app + ffmpeg + Noto fonts + all pipeline pip deps (faster-whisper, opencv, av — these were missing from `requirements.txt` and are now pinned) |
| Worker image | `worker/Dockerfile` | Builds the same backend image; see §1 — there is no separate worker process yet |
| Frontend image | `frontend/Dockerfile` | Next.js `output: 'standalone'` (set in `frontend/next.config.mjs`); verified: `npm run build` exits 0 |
| Local stack | `docker-compose.yml` | postgres + redis + backend + worker; worker service is buildable again |
| Render | `render.yaml` | Web (backend) + worker + frontend + Postgres + Key Value — the config that fits `docker-compose.yml` best |
| Railway | `railway.json` (backend), `railway/worker.railway.json` (worker) | Per-service configs; point each Railway service at its file in Service → Settings → Config File |
| Env reference | `backend/.env.example` | EVERY var the code reads, grouped, placeholder-only |
| Pre-deploy checks | `scripts/pre_deploy_check.py` | Run before every deploy; see §6 |

Repo size note: pure source is only ~7 MB (~41,000 lines, 138 code
files). The 2.1 GB on disk is `.venv` (874 MB), `node_modules`
(464 MB), `.next` (190 MB), `backend/data` user videos (471 MB) and
`docs/video` (79 MB) — none of that ships. `.dockerignore` files
exclude all of it from image builds.

## 1. The worker — read this before touching it

There is **no standalone worker process**. Verified in code:

- `backend/app/queue.py` — the "worker" is threads inside the FastAPI
  process (`_worker()`, started lazily by `enqueue()`).
- `backend/app/uploads.py:250` — `register_handler(process_job)` at
  import time; `process_job()` routes upload / analyze / render /
  combine jobs to the real pipeline steps.
- The queue is **in-memory**, so a job enqueued by the API process is
  only visible to that same process.

Consequences:

- `worker/Dockerfile` builds the backend image and runs the same
  entrypoint (`uvicorn app.main:app`). That is intentional, not a
  copy-paste error — see the comment at the top of that file.
- The worker service in `docker-compose.yml` / `render.yaml` is a
  **warm standby** that keeps the topology buildable. It does NOT
  process jobs today. Real processing happens in the backend
  container's queue threads.
- Do NOT invent a worker script. The follow-up that makes the worker
  real is the **Redis queue migration** (`queue.py`: "Phase 7 moves
  the queue to Redis, shared across instances"). Until that lands,
  scale by running ONE backend replica (two replicas would each hold
  a different in-memory queue and a different `backend/data/`).

## 2. Hosting choice (still open)

Prices as recorded 2026-11-22 (re-verify at deploy time — hosts
change prices; these are planning numbers, not quotes):

| Host | Cost | Notes |
|---|---|---|
| Railway Hobby | $5/mo minimum (incl. $5 usage credit); usage $20/vCPU/mo + $10/GB RAM/mo — bill is max($5, usage), NOT a $5 cap | `railway.json` + `railway/worker.railway.json`; add Postgres + Redis plugins from the dashboard; `DATABASE_URL` / `REDIS_URL` are injected |
| Render | Backend/worker Standard $25/mo each (1 CPU / 2 GB — the minimum that fits faster-whisper + FFmpeg; Starter 0.5 CPU / 512 MB will OOM on renders); frontend Starter $7/mo; Postgres basic-256mb; Key Value free 25 MB | `render.yaml` provisions everything; free Postgres expires after 90 days |
| Vercel (frontend only) | **Hobby $0 is PERSONAL / NON-COMMERCIAL ONLY — not allowed for ShortSage, which sells subscriptions. Vercel Pro is $20/mo/seat.** | No `vercel.json` is shipped on purpose. If the user picks Vercel it must be Pro, and the backend still needs Railway/Render/a VPS |
| Hetzner CX22 VPS | ~€3.79/mo ex-VAT (~€4.50 incl. VAT, ~₹400) — 2 vCPU / 4 GB / 40 GB NVMe / 20 TB traffic | Runs the whole stack via the existing `docker-compose.yml`; cheapest path, most ops work |

Supabase free + R2 free (10 GB) + Upstash Redis free + Cloudflare
free are all $0 at launch. A `.com` domain is ~$10–12/year.

## 3. Before the first deploy — user pastes these

Nothing below is stored in the repo. The user pastes each value into
the host's dashboard (or `/handrika` after first boot) at deploy time.

1. **Secrets** (host dashboard → env vars; generate with
   `openssl rand -hex 32`): `JWT_SECRET`, `ADMIN_TOKEN`,
   `EMAIL_TOKEN_SECRET`.
2. **Domain + DNS**: buy the domain, point DNS at the host. Cloudflare
   in front (free plan): DNS + WAF on, proxy the frontend + API
   hostnames. HTTPS everywhere; the backend must only be reachable
   through Cloudflare / the host's TLS.
3. **Cloudflare Turnstile**: create the site in the Cloudflare
   dashboard, paste `CLOUDFLARE_TURNSTILE_SITE_KEY` +
   `CLOUDFLARE_TURNSTILE_SECRET_KEY` into the backend env (or into
   `/handrika/security` after boot — saving keys there turns the check
   on; the switch can pause it without deleting keys).
4. **R2** (Cloudflare dashboard → R2): create a private bucket, make
   an API token, paste `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`,
   `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`. Until all four are set the app
   stays on local disk (`backend/data/uploads/`) — see §5. `boto3` is
   already in `requirements.txt`.
5. **AI**: `GEMINI_API_KEY` (env, or paste in `/handrika/ai` —
   env wins, admin-saved file is the fallback) and/or
   `OPENROUTER_API_KEY`.
6. **SMTP**: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`,
   `SMTP_FROM` — password is env-only, never stored by admin settings.
7. **Payments**: gateway keys live in `/handrika/payments` (admin
   panel) or as env vars — see `backend/.env.example` for the exact
   names per gateway (note `EASEBUZZ_*`, `PAYU_KEY`/`PAYU_SALT`,
   `PAYTM_MID`). No gateway is configured until a key is pasted.
8. **Social publish**: `YOUTUBE_CLIENT_ID`/`YOUTUBE_CLIENT_SECRET`,
   `TIKTOK_CLIENT_KEY`/`TIKTOK_CLIENT_SECRET` — app-level OAuth
   clients; each user still connects their own account in-app.
9. **Frontend build args**: `NEXT_PUBLIC_API_URL` and
   `NEXT_PUBLIC_APP_URL` are inlined into the JS at BUILD time.
   Set them as build args on the frontend service with the real
   public URLs, then rebuild the frontend. Changing them later needs
   another frontend rebuild.

## 4. The deploy itself — maintenance-wrapped, every time

Maintenance mode is the deploy wrapper. Endpoints (verified in
`backend/app/main.py` ~lines 2396–2440, backed by
`backend/app/maintenance.py`):

| Call | What it does |
|---|---|
| `POST /api/admin/maintenance/begin-update` + header `X-Admin-Token: <ADMIN_TOKEN>` | Maintenance ON with the "being updated" message + a **30-minute auto-disable safety timeout**. Do this FIRST, before touching any code. |
| `POST /api/admin/maintenance/end-update` + same header | Maintenance OFF after a successful deploy + health check. |
| `GET /api/maintenance/status` | Public: is maintenance on, and what message to show. Never blocked by maintenance. |
| `GET /api/health`, `GET /api/version` | Always live, even during maintenance (monitoring). |
| `GET/PATCH /api/admin/maintenance` | Full state / manual on-off (PATCH `{"enabled": true/false}` re-arms the 30-min timeout when enabling). |

While maintenance is ON, every public `/api/*` route answers **503**
with the maintenance message + `Retry-After`; `/api/admin/*`,
`/api/health`, `/api/version` and `/api/maintenance/status` keep
working, and a request carrying a valid `X-Admin-Token` bypasses the
503. If the deploy crashes and `end-update` never runs, maintenance
switches itself off at the 30-minute deadline — the app can never get
stuck in maintenance.

Steps (run from the operator's machine; `$API` is the backend's public
URL, `$TOKEN` is `ADMIN_TOKEN`):

```bash
# 0. Pre-deploy checks — must be green (see §6).
python3 scripts/pre_deploy_check.py

# 1. Maintenance ON (before touching any code).
curl -s -X POST "$API/api/admin/maintenance/begin-update" \
  -H "X-Admin-Token: $TOKEN"

# 2. Confirm the site is in maintenance (public route -> 503).
curl -s -o /dev/null -w "%{http_code}\n" "$API/api/projects"
#    expect: 503
curl -s "$API/api/maintenance/status"   # expect: {"enabled": true, ...}

# 3. Deploy. One of:
#    Render:  push to the connected branch (autoDeploy) or
#             Dashboard -> service -> Manual Deploy -> Deploy latest commit.
#    Railway: push to the connected branch, or `railway up --service <id>`.
#    VPS:     scripts/deploy.sh --source <checkout> (see §8 — the VPS
#             update + rollback system; do NOT git-pull in place, the
#             release-directory deploy is the supported VPS path).
#    (VPS note: in-flight jobs are in-memory and do NOT survive a
#    restart — deploy in a quiet window until the durable queue
#    lands; a rollback swaps code only and never touches data.)

# 4. Health-check the new code (these stay live during maintenance).
curl -s "$API/api/health"    # expect: 200
curl -s "$API/api/version"   # expect: 200, and the new version/commit

# 5. Smoke checks (§5). Only if they pass:

# 6. Maintenance OFF — the app is back.
curl -s -X POST "$API/api/admin/maintenance/end-update" \
  -H "X-Admin-Token: $TOKEN"

# 7. Confirm public traffic works again.
curl -s -o /dev/null -w "%{http_code}\n" "$API/api/maintenance/status"
curl -s "$API/api/maintenance/status"   # expect: {"enabled": false, ...}
```

**If step 4 or 5 fails:** do NOT call `end-update`. Roll back first
(Render/Railway: redeploy the previous commit from the dashboard;
VPS: `git checkout <last-good-sha> && docker compose up -d --build`),
re-run the health check, and only then call `end-update`. If you
walk away without rolling back, maintenance auto-disables after
30 minutes and the broken build goes live — so roll back before the
deadline, or re-enable maintenance with
`PATCH /api/admin/maintenance {"enabled": true}` to buy another
30 minutes.

## 5. Post-deploy smoke checks

Run these against the LIVE URL after step 4, before `end-update`
(use the admin token where marked; `X-Admin-Token` bypasses
maintenance, so these work while the site is still in maintenance):

```bash
curl -s "$API/api/health"                    # 200
curl -s "$API/api/version"                   # 200, new version
curl -s "$API/api/maintenance/status"        # enabled: true (still in maintenance)
curl -s -H "X-Admin-Token: $TOKEN" "$API/api/admin/storage"
#   expect: {"backend": "local"|"r2", "r2_configured": true|false, ...}
#   "local" + r2_configured false is CORRECT until R2 keys are pasted.
curl -s -H "X-Admin-Token: $TOKEN" "$API/api/admin/queue"
#   expect: {"backend": "in-memory ...", "max_concurrent_jobs": 2, ...}
curl -s "$API/api/projects"                  # 503 while in maintenance (correct)
```

Then in the browser: open the frontend, sign in, upload a short test
video, confirm analysis + render complete and a clip downloads.
Check `/handrika`: plans load, gateway list shows the configured
gateways, Turnstile switch state is as expected.

**R2 check.** `GET /api/admin/storage` is the honest reporter. It
says `r2_configured: false` and lists the missing vars until all four
(`R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`,
`R2_BUCKET`) are set — then `backend: "r2"`. The adapter code is in
`backend/app/storage.py` (`R2Storage`, `r2_configured()`); it is
INACTIVE today because no credentials exist. Do NOT "activate" it by
inventing keys. R2 stays inactive until the user pastes real keys.

**Ephemeral-disk warning (Render/Railway).** Until R2 is configured,
uploads live on the container's local disk (`backend/data/uploads/`).
On Render/Railway that disk does not survive a redeploy unless a
persistent disk/volume is attached — set R2 vars before launch, or
accept that uploads vanish on the next deploy.

## 6. Pre-deploy checklist

```bash
python3 scripts/pre_deploy_check.py
```

It actually runs the checks (no string-asserting): builds both
Dockerfiles with `docker build` (reports SKIPPED with the reason when
Docker is not available in the VM — a skip is not a pass); verifies
every var in `backend/.env.example` is documented; verifies the
maintenance endpoints exist in `backend/app/main.py` and that
`begin_update`/`end_update` are callable in `maintenance.py`;
scans `.env.example` for non-placeholder (real-looking) secret values;
and imports `backend/app/storage.py` to confirm the R2 adapter exists
and reports not-configured with no credentials set. It never touches
the live `backend/data/` directory. Exit code 0 = all checks pass or
honestly skipped; 1 = a check failed.

## 7. First-boot admin checklist (after the first successful deploy)

1. Open `/handrika/login`, sign in with `ADMIN_TOKEN` (or the admin
   credentials set in `/handrika`).
2. Paste Turnstile keys (`/handrika/security`) if not set as env vars.
3. Paste Gemini / OpenRouter keys (`/handrika/ai`) if not set as env.
4. Paste gateway keys (`/handrika/payments`) if not set as env.
5. Paste R2 keys (backend env vars — there is no admin UI for R2;
   restart the backend after setting them).
6. Verify plans, ratios and pages load from the admin dashboard.
7. Upload the first real test video end-to-end (upload → analyse →
   render → download) before telling any user the site is live.

## 8. VPS update + rollback system (scripts/deploy.sh)

The VPS path deploys by release directory — never by editing the
live code in place. Full spec: `docs/VERSIONING.md`.

Layout on the VPS (`/opt/shortsage` by default):

| Path | What lives there |
|---|---|
| `releases/<version>/` | One directory per release (code only) |
| `current -> releases/<version>/` | Atomic symlink; the services run from here |
| `data/` | SHARED data (projects, uploads, JSON stores, release history) — never inside a release, never deleted or rolled back |
| `shared/backend.env` | Secrets (ADMIN_TOKEN, Supabase, Razorpay, ...) |
| `scripts/` | This deploy system (self-updated on every deploy) |
| `logs/` | Deploy / rollback / service logs |

Deploy:

```bash
# From a checkout of the version to ship:
scripts/deploy.sh --source /opt/shortsage/source --deployed-by you@example.com
# --version must match the source VERSION file, or the deploy refuses.
```

What it does: copies the source into `releases/<version>/`, runs
`scripts/pre_deploy_check.py`, builds `version.json` (version +
commit + build time + SHA-256 of every shipped file) and verifies
it **before** switching traffic, turns maintenance on, flips the
`current` symlink atomically, restarts the backend + frontend,
then health-checks `GET /api/health` and `GET /api/version` (the
reported version must equal the new version) and the manifest.
On ANY failure it automatically rolls back to the previous
release and notifies the admin inbox. After a good deploy it runs
a smoke check (version + login + dashboard data endpoints when
`--smoke-user` / `--smoke-pass` are given) and spawns a 5-minute
post-deploy watch that auto-rolls-back if the new version fails
later. The last 3 releases are kept; older ones are pruned.

Rollback (manual):

```bash
scripts/rollback.sh --deploy-root /opt/shortsage --target 0.6.0-phase6 --reason "bad release"
# or from the admin UI: /handrika/releases (confirmed action),
# or the API: POST /api/admin/releases/{version}/rollback {"confirm": true}
```

A rollback restores the previous release directory and restarts
the services on it. **It is code only — data is never rolled
back.** Every deploy and rollback is recorded in the release
history (`GET /api/admin/releases`).

**Admin-API rollback survival:** the API starts `rollback.sh`
detached, and the script restarts the backend service — the very
service the API runs in. systemd kills every process in a
service's cgroup on restart, so a plainly spawned script would
die mid-rollback (the switch happens, but the health check,
history record and admin notice never run). The endpoint
therefore starts the script in its own transient scope with
`systemd-run --scope` (falling back to a plain spawn on hosts
without systemd), so the restart cannot kill it. The backend
unit also exports its own unit names and ports
(`SHORTSAGE_BACKEND_UNIT`, `SHORTSAGE_FRONTEND_UNIT`,
`SHORTSAGE_SERVICE_MANAGER`, `SHORTSAGE_BACKEND_PORT`,
`SHORTSAGE_FRONTEND_PORT`) so any process the backend spawns
restarts the same units and health-checks the right ports.

**Egress proxy:** if the host reaches the internet through a
proxy, export `http_proxy` / `https_proxy` (and `no_proxy`) in
the shell before running `install_units.sh` — the installer bakes
those variables into the backend unit so the backend (Supabase,
gateways) can reach the outside world. On a normal VPS there is
no proxy and nothing is baked. A proxy URL may carry an auth
token: it is written to the root-owned unit file and never
printed by the installer.

Systemd units (`deploy/systemd/`): the backend and frontend run
as `shortsage-backend.service` / `shortsage-frontend.service`.
Install them with:

```bash
scripts/install_units.sh --deploy-root /opt/shortsage --user shortsage
```

On a host without working systemd units, the scripts fall back to
a pidfile service manager (`SHORTSAGE_SERVICE_MANAGER=pidfile`);
that path exists for simulation only — the VPS uses systemd.

What the VPS system does NOT do: it does not change the
Render/Vercel auto-deploy path (push to main still deploys the
test site), and it does not back up data — backups are the
durable-build's weekly auto-backup system.
