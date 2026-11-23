# ShortSage test deploy — free tiers (Vercel Hobby + Render Free)

Status 2026-11-23 ~11:15 IST: the code is on GitHub (private repo
`madhukarreddyh/shortsage`, branch `main`). The two hosted steps below
still need a browser: Render service creation (no API key exists) and
Vercel OAuth (connector not connected yet). Nothing here is bought;
no paid service is created by following this sheet.

Repo: https://github.com/madhukarreddyh/shortsage (PRIVATE, 344 files).
Secrets audit passed: no `.env`, no `backend/data/`, no `.venv`,
no `node_modules`, no `.next`, no `backend/*.json`, no keys in the tree
(`git grep` for key patterns is empty). One deploy fix already in the
repo: `backend/Dockerfile` CMD now honours `$PORT` (Render injects it)
and creates `/app/data`.

## Step 1 — Render backend (do FIRST; the frontend build needs its URL)

Dashboard: https://dashboard.render.com → New → Web Service →
"Build and deploy from a Git repository" → select
`madhukarreddyh/shortsage`, branch `main`.

- Name: `shortsage-backend` (URL becomes
  `https://shortsage-backend.onrender.com`; if taken, Render appends a
  suffix — use the actual URL it shows)
- Region: Singapore
- Runtime: Docker
- Dockerfile Path: `./backend/Dockerfile`
- Docker Context: `./backend`
- Plan: **Free**
- Health Check Path: `/api/health`
- Auto-Deploy: Yes

### Environment variables — SET (read values from `backend/.env` on the
dev VM; never type them from chat, never paste them anywhere else)

- `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_KEY`
- `ADMIN_TOKEN`, `JWT_SECRET`, `EMAIL_TOKEN_SECRET`
- `STT_PROVIDER`, `STT_MODEL`, `GOOGLE_STT_MONTHLY_MINUTES_CAP`
- All `SHORTSAGE_*_DATA_DIR` vars (17 of them, same names as in
  `scripts/dev_env.sh`) → `/app/data`, except
  `SHORTSAGE_CONNECTIONS_DATA_DIR` → `/app/data/connections`
- `SHORTSAGE_PLANS_FILE` → `/app/data/plans.json`

### Environment variables — SKIP on this test deploy

- `REDIS_URL` — skip; the app falls back to in-memory rate limits.
- All gateway keys (`RAZORPAY_*`, `PAYU_*`, `EASEBUZZ_*`, `CASHFREE_*`,
  `PHONEPE_*`, `PAYTM_*`, `STRIPE_*`, `PAYPAL_*`, `PAYMENTS_*_BASE_URL`)
  — not configured yet; the user pastes them later. Endpoints answer
  501 honestly until then.
- `LIVE_WATCH_*` — skip; the separate Google Cloud project is not
  created yet.
- `CLOUDFLARE_TURNSTILE_*` — skip; keys not saved yet.
- `SMTP_*` — skip; test deploy needs no email (in-app bell works).
- `GEMINI_API_KEY` — skip (empty in `.env`); the Gemini key lives in
  Muse's connector store and is NOT available on Render. Highlights
  fall back to the local rule picker — honest, slower to improve.
- `HTTPS_PROXY`, `SSL_CERT_FILE` — VM-egress only. Do NOT set on Render.

### `CORS_ORIGINS` and `APP_URL` — set AFTER Step 2

- `CORS_ORIGINS` = the Vercel frontend URL (exact origin, e.g.
  `https://shortsage-xxx.vercel.app`). The backend defaults to
  localhost only, so the deployed frontend CANNOT call the API until
  this is set. After setting it, trigger a manual redeploy/restart
  of the Render service.
- `APP_URL` = the same Vercel frontend URL (referral links point at
  the frontend: `/register?ref=...`).

### Verify

`GET https://<render-url>/api/health` → `{"status":"ok",...}`.
First build takes several minutes (faster-whisper / av / opencv).

## Step 2 — Vercel frontend (do AFTER Step 1)

Prerequisite: the user completes Vercel OAuth at
https://agent.meta.ai/connectors/connect/vercel (connector currently
`not_connected`). Then, in Vercel: Add New → Project → Import
`madhukarreddyh/shortsage` →

- Root Directory: `frontend`
- Framework Preset: Next.js (auto-detected; no `vercel.json` needed)
- Environment variables (Production):
  - `NEXT_PUBLIC_API_URL` = `https://<render-url>` (from Step 1 —
    baked into the JS at build time; a wrong value needs a rebuild)
  - `NEXT_PUBLIC_APP_URL` = `https://<vercel-url>.vercel.app`
- Deploy. Note the URL.

## Step 3 — close the loop + verify live

1. Set Render `CORS_ORIGINS` + `APP_URL` (Step 1) and redeploy.
2. Open the Vercel URL — the landing page must load.
3. Log in as `test-user@shortsage.dev` (password only in
   `~/workspace/pwcheck/.test_user_pw`, in-memory only, never printed).
4. One small real render test (upload a short clip, render one clip):
   expect it to be slow or to OOM on 512 MB — report exactly what
   happened; do NOT claim video processing works on the free tier
   unless a real render succeeds.

## Free-tier limits (verified Nov 2026)

- Render Free: 512 MB RAM / 0.1 CPU; sleeps after 15 min idle,
  ~1 min to wake; 750 instance-hours/workspace/month (one service
  fits, two don't); 5 GB bandwidth/month; 500 build minutes/month;
  NO persistent disk — uploads, clips, plans edits and all JSON
  stores vanish on redeploy/restart/spin-down. No card required.
- Vercel Hobby: free, but personal/non-commercial use only per
  Vercel's terms — a subscription SaaS is outside that. Fine for a
  short test; Pro ($20/mo/seat) is the compliant Vercel tier.
- Supabase: already on its free tier; unchanged.
- What will NOT work (or will be degraded) on this test deploy:
  Gemini highlights (no key on Render — local picker fallback),
  payments (no gateway keys), Turnstile (no keys), Live Watch
  (no separate Google project), email sending (no SMTP).
  Admin edits (plans, pages, settings) work but are LOST on every
  Render restart — re-enter them after each redeploy, or accept it
  for testing.

## What changes at the Hostinger move (later, out of scope here)

- One KVM 2 server (~₹950/mo incl. GST) runs frontend + backend +
  worker + Redis on one box; no sleep, no 512 MB cap, persistent
  disk (uploads survive restarts).
- Real domain replaces the `.vercel.app` / `.onrender.com` URLs;
  `NEXT_PUBLIC_APP_URL`, `CORS_ORIGINS` and `APP_URL` all change to
  it (frontend rebuild + backend env update).
- Gemini key, Turnstile keys and gateway keys get pasted in the
  admin panel; Live Watch gets its separate Google Cloud project.
- The GitHub repo stays the deployment source (deploy from `main`).
