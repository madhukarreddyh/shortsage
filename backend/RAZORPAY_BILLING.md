# Razorpay Subscriptions — ShortSage billing

Auto-pay for ShortSage: a user buys a monthly/yearly plan once, Razorpay
charges it every period automatically, and our backend extends the plan
only when a signature-verified webhook (or a server-side gateway status
check) says the payment succeeded. **TEST mode only — no live keys.**

## How it works

- The gateway is the source of truth for recurring charges. Our backend
  never charges a card itself and never runs its own charging scheduler
  as the primary path. Razorpay charges on its own schedule; we listen.
- `POST /api/billing/subscribe` creates a REAL Razorpay Subscription
  (monthly `total_count` 120, yearly `total_count` 10, `customer_notify`
  1) for the plan amount the **server** computes from the plans store.
  The client sends only `plan_id` + `period` — never an amount.
- `POST /api/billing/verify` only confirms the Checkout signature
  (HMAC-SHA256 of `payment_id|subscription_id`). It **never grants**
  the plan. The user sees "Payment received, activating".
- `POST /api/webhooks/razorpay` is the webhook URL. It reads the RAW
  body, verifies `X-Razorpay-Signature` (HMAC-SHA256 of the raw body
  with the webhook secret), rejects on mismatch (401), then handles
  events idempotently by `X-Razorpay-Event-Id` (a duplicate delivery
  grants nothing twice):
  - `subscription.authenticated` → status authenticated.
  - `subscription.activated` / `subscription.charged` → status active,
    `current_start`/`current_end` updated, payment recorded, the plan's
    processing minutes granted for that period (once per
    `subscription_id:current_start` period key).
  - `payment.failed` → failure recorded, user notified, no minutes.
  - `subscription.pending` → warning: "Payment pending, update your
    payment method".
  - `subscription.halted` → downgrade to Free at period end, user
    notified.
  - `subscription.cancelled` / `subscription.completed` → access kept
    until `current_end`, then Free.
  - `subscription.paused` / `subscription.resumed` → status updated.
  - Refund events → refund recorded; **credits are NEVER auto-reversed
    — refunds are admin-only** (the admin reverses minutes by hand).
- `POST /api/billing/cancel` cancels at cycle end
  (`cancel_at_cycle_end = true`). The plan stays active until the
  period ends, then lapses to Free.
- `POST /api/billing/change-plan`: an upgrade (higher monthly price)
  applies now; a downgrade applies at the cycle end (Razorpay
  `schedule_change_at: "now"` / `"cycle_end"`).
- `POST /api/billing/topup` creates a Razorpay Order for the top-up
  pack (60 minutes, 180 days, paid plans only — price from the
  `topup_packs` store, never hardcoded). Minutes are added only by
  the `payment.captured` webhook, never by the checkout verify.
- `GET /api/billing/me`: current plan, status, next billing date,
  payment history, warnings.
- A downgrade job (`POST /api/admin/razorpay/run-downgrades`, also run
  by the nightly sweeper) moves users whose period ended with no
  successful renewal to Free, and marks past-due subscriptions after
  a server-side status check.
- Every admin action is audit-logged. Keys are env vars only, never
  in the JSON store, never in logs, never sent to the frontend. The
  admin panel shows configured / not-configured only.

## Data (JSON stores, NOT Postgres — Supabase is auth only)

`backend/data/` (each path overridable by env var, None-aware form):

| Store | File | Env var |
|---|---|---|
| Subscriptions | `razorpay_subscriptions.json` | `SHORTSAGE_RAZORPAY_SUBS_FILE` |
| Payments | `razorpay_payments.json` | `SHORTSAGE_RAZORPAY_PAYMENTS_FILE` |
| Webhook events (idempotency) | `razorpay_webhook_events.json` | `SHORTSAGE_RAZORPAY_EVENTS_FILE` |
| Credit transactions | `razorpay_credit_transactions.json` | `SHORTSAGE_RAZORPAY_CREDIT_TX_FILE` |
| Razorpay plan ids (sidecar) | `razorpay_plans.json` | `SHORTSAGE_RAZORPAY_PLANS_FILE` |
| Audit log | `razorpay_audit.log` | `SHORTSAGE_RAZORPAY_DATA_DIR` (dir) |

Plans live in `backend/data/plans.json` (`plans.py`). The plan record
carries `razorpay_plan_id_monthly` / `razorpay_plan_id_yearly`.
Top-up packs live in `backend/data/topup_packs.json` (`topup_packs.py`).

## Setup checklist (the user does this himself)

### 1. Razorpay account — ALREADY DONE (verified in the dashboard 2026-11-23)
- Account: HANDRIKA MADHUKAR REDDY / Hmkr, `acc_RomkiZYUYjy5Oh`,
  under madhukarreddy5671@gmail.com. **Activated Dec 07 2025, access
  complete.**
- **Auto-pay is ON: Card Recurring, UPI Autopay and eMandate for
  subscriptions are all switched on.**
- **0 subscriptions in Live AND Test mode** — nothing old to delete.
- **Brand name BLOCKED:** checkout shows the legal business name
  (HANDRIKA MADHUKAR REDDY) / "HMKR LABS", not "ShortSage".
  Razorpay requires the checkout Brand Name to match the legal
  business name or the registered website
  (myebookbazaar-production.up.railway.app). The legal name has no
  edit control — changing it needs Razorpay support / KYC. The
  Display Name change looked successful but reverted to "HMKR LABS"
  on reload. Users will see "HMKR LABS" at checkout until Razorpay
  approves a name change. Nothing to do in code for this.

### 2. TEST keys → environment variables (never in code, never in chat)
- In the Razorpay dashboard, switch to **Test Mode** and copy:
  `Key Id` and `Key Secret` (Settings → API Keys).
- Set in the dev environment (`scripts/dev_env.sh` / `.env`) and on
  Render (dashboard → Environment):
  - `RAZORPAY_KEY_ID`
  - `RAZORPAY_KEY_SECRET`
  - `RAZORPAY_WEBHOOK_SECRET` (created in step 3)
- No live keys. The app reads keys from the environment only; the
  admin panel shows configured / not-configured, never key values.
  Without keys the billing endpoints answer 503 and the Upgrade page
  shows "Payments are opening soon".

### 3. Webhook — paste this exact URL in the Razorpay dashboard
- Settings → Webhooks → Add New Webhook:
  - **Webhook URL:** `https://<your-app-domain>/api/webhooks/razorpay`
    (dev: `http://127.0.0.1:8000/api/webhooks/razorpay` is NOT
    reachable by Razorpay — use the deployed domain, or a tunnel
    such as ngrok for a local test).
  - **Secret:** generate one in the dashboard and put the same value
    in `RAZORPAY_WEBHOOK_SECRET`.
  - **Events:** select `subscription.authenticated`,
    `subscription.activated`, `subscription.charged`,
    `subscription.pending`, `subscription.halted`,
    `subscription.cancelled`, `subscription.completed`,
    `subscription.paused`, `subscription.resumed`, `payment.failed`,
    `payment.captured`, `payment.refunded`, `refund.created`,
    `refund.processed`.
- The same URL also receives one-time order webhooks
  (`/api/payments/webhook/razorpay` routes subscription/refund
  events here).

### 4. Sync the plans (admin, after keys are set)
- Admin → Plans → **"Sync plans to Razorpay"** (or
  `POST /api/admin/razorpay/sync-plans`). For each fixed-price plan
  × period it creates a Razorpay Plan (period monthly/yearly,
  interval 1, amount in paise, currency INR) and stores the ids.
  Razorpay plan amounts cannot be edited — a price change creates a
  NEW Razorpay plan; existing subscribers stay on their current
  price until they change plans.
- Current amounts (from the plans store, never hardcoded):
  Creator ₹799/mo, ₹7,668/yr; Studio Pro ₹2,500/mo, ₹23,988/yr.
  Free and Business (contact) are never synced.

### 5. Test the flow (TEST mode, test UPI / test card)
1. Sign up as a test user, pick Creator monthly, subscribe.
2. Complete the Razorpay Checkout with a test card/UPI autopay.
3. Confirm the webhook arrives (Admin → Razorpay → Webhook log shows
   `subscription.activated` processed) and the plan becomes active.
4. In the Razorpay dashboard, trigger a test `subscription.charged`
   for the next period and confirm the minutes extend once.
5. Cancel auto-renew and confirm the plan stays active until the
   period ends, then moves to Free.

## Known gaps (reported, not hidden)

- **Offer on subscriptions:** the launch offer (first yearly month
  free) lives on the one-time order path. Razorpay Subscriptions has
  no clean first-cycle discount, so a subscription charges the
  STANDARD yearly amount (Creator ₹7,668, Studio Pro ₹23,988). The
  offer stays on one-time yearly orders. If Razorpay later supports
  a first-cycle discount cleanly, wire it into `create_subscription`.
- **Renewals need the webhook:** on the free Render tier the service
  sleeps after 15 min idle, so the downgrade job and the webhook
  listener only run while the backend is up. A real scheduler (or
  the paid host) is needed for guaranteed downgrades; the gateway
  still charges on its own schedule regardless.
- **Brand name:** checkout shows "HMKR LABS" / the legal name, not
  "ShortSage" (see step 1).
- **Live TEST-mode flow not verified here:** no Razorpay TEST keys
  exist in this environment, so the real gateway was tested against
  a local fake only (see `backend/tests/test_razorpay_billing.py`).
  Run step 5 above once the TEST keys are set.

## Endpoints

| Method + path | Auth | What it does |
|---|---|---|
| `GET /api/billing/topup-packs` | public | Active top-up packs |
| `GET /api/billing/me` | user | Plan, status, next billing, history, warnings |
| `POST /api/billing/subscribe` | user | Create Razorpay Subscription |
| `POST /api/billing/verify` | user | Confirm checkout signature only |
| `POST /api/billing/cancel` | user | Cancel at cycle end |
| `POST /api/billing/change-plan` | user | Upgrade now / downgrade at cycle end |
| `POST /api/billing/topup` | user | Create top-up Razorpay Order |
| `POST /api/billing/topup/verify` | user | Confirm top-up checkout signature |
| `POST /api/webhooks/razorpay` | signature | Razorpay webhook (THE url) |
| `GET /api/admin/razorpay/status` | admin | configured / not-configured |
| `POST /api/admin/razorpay/sync-plans` | admin | Create Razorpay Plans |
| `GET /api/admin/razorpay/webhooks` | admin | Webhook log |
| `POST /api/admin/razorpay/webhooks/{id}/replay` | admin | Re-dispatch one event |
| `GET /api/admin/payments` | admin | Payments, refunds, failed, subscriptions |
| `POST /api/admin/razorpay/run-downgrades` | admin | Downgrade job |
