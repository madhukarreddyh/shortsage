# Auto-renewal — how it works (plain language)

> W4 (durable system), 2026-11-27. Verified against
> `backend/app/razorpay_billing.py` in the staging copy. Anything
> marked "not verified from code" needs a real Razorpay TEST-mode
> run with keys — no live keys exist in this environment.

## The short version

1. You subscribe once. Razorpay then charges your saved card / UPI
   automatically at the start of every billing cycle — you do
   nothing each month or year.
2. Every time Razorpay takes a payment, it calls our server
   (a "webhook"). Our server checks the call is really from
   Razorpay (signature check), then renews your plan, tops up
   your minutes, and creates your invoice.
3. If a payment fails, you keep your plan until the current paid
   period ends. You get a warning and a chance to fix your payment
   method. Only after the period ends without a successful payment
   do you move to the Free plan.
4. Cancelling never cuts you off immediately — your plan runs
   until the period you already paid for ends, then it becomes Free.

## Step by step

### Subscribing

- In the app you pick a plan (Creator / Studio Pro) and monthly or
  yearly billing. The price and currency are decided by the server
  (INR for India, USD otherwise) — the app never trusts a price
  sent from the browser.
- The server creates a real Razorpay Subscription. It starts as
  "created": **no plan is given yet**. The plan is only given when
  Razorpay confirms the first payment by webhook (below).
- A subscription runs for up to 120 monthly cycles or 10 yearly
  cycles, then ends on its own.

### Each renewal (auto-debit)

- Razorpay charges the saved payment method automatically when the
  next cycle starts and sends a `subscription.charged` webhook to
  `POST /api/webhooks/razorpay`.
- The server first verifies the webhook signature (HMAC-SHA256
  with the webhook secret). A bad signature is rejected (401) and
  nothing happens — no plan, no minutes, no invoice.
- Then, idempotently (a duplicate delivery can never grant twice):
  the subscription is marked active, the plan's minutes are granted
  for the new period, and **an invoice is generated** (number
  `SS-2026-0001`, `SS-2026-0002`, … — sequential per year).
- The very first payment works the same way, via the
  `subscription.activated` webhook. The checkout confirmation page
  ("Payment received, activating") never grants anything by itself
  and never creates an invoice — only the verified webhook does.

### If a payment fails

- Razorpay sends `payment.failed`. No minutes are added, no invoice
  is created, and you are notified: *"Your payment failed — your
  plan stays active until the current period ends. Please update
  your payment method."*
- If the payment is still pending, the subscription is marked
  `pending` and you are warned to update your payment method.
- After repeated failures Razorpay halts the subscription
  (`subscription.halted`): the plan still stays active until the
  period ends, then moves to Free.
- A scheduled job (`run_downgrade_job`, via
  `POST /api/admin/razorpay/run-downgrades`) does the move to Free.
  For a subscription whose period ended with no renewal event, the
  job first asks Razorpay for the live status — it only downgrades
  when Razorpay says the subscription is halted / cancelled /
  completed, or the period ended with no renewal. While Razorpay
  still says the subscription is live, the user is marked
  `past_due` and warned, not downgraded.

### Cancelling

- Cancel in the app (`POST /api/billing/cancel`). Razorpay is told
  to cancel **at the end of the current cycle** — auto-renew stops,
  but the plan you paid for keeps running until its end date.
- At the period end the scheduled job moves you to Free.
- The Billing page shows the warning *"Auto-renew is off — your
  plan stays active until the period ends, then moves to Free."*

### Changing plan

- **Upgrade** (a plan with a higher monthly price): applies **now**.
  The new plan and its minutes are set immediately.
- **Downgrade** (a cheaper plan): applies **at the end of the
  current cycle**. The new plan is stored as "pending" and the
  scheduled job applies it when the period ends.
- Top-ups (extra 60 minutes for ₹299 / $4.99) are one-time
  purchases. They never auto-renew. A top-up invoice is created
  only after the verified `payment.captured` / `order.paid`
  webhook grants the minutes.

### Invoices

- Every successful payment — first purchase, renewal, and top-up —
  creates exactly one invoice. A replayed webhook never creates a
  second invoice for the same payment.
- You can list, view, and download your invoices at
  Dashboard → My invoices. Admins can list all invoices at
  `GET /api/admin/invoices`. Invoices cannot be deleted — there is
  no delete endpoint anywhere, by design.

## What I could NOT verify from the code

- **Upgrade charges:** when an upgrade applies "now", the code
  grants the new plan and minutes immediately, but the invoice for
  the upgrade charge depends on Razorpay sending a
  `subscription.charged` webhook for that immediate charge. The
  code handles that event correctly *if* it arrives; whether
  Razorpay actually sends it for an immediate plan change was not
  verifiable without real TEST keys and a live TEST-mode run.
- **Real auto-debit timing:** the exact day/time Razorpay retries a
  failed auto-debit, and how many retries happen before a
  subscription is halted, are Razorpay-side behaviour — the code
  only reacts to the webhooks Razorpay sends.
- **Payment entity on renewals:** the invoice amount normally comes
  from the payment inside the webhook. If a renewal webhook ever
  arrives without a payment attached, the code falls back to the
  plan's stored price for that billing period and currency — that
  fallback is in the code, but the no-payment-entity case itself
  was not observed live.
- **End-to-end live run:** no Razorpay TEST keys exist in this
  environment, so no real subscription, renewal, or failure was
  ever executed against Razorpay here. All of the above was verified
  against the fake-Razorpay test suites (`test_razorpay_billing.py`,
  `test_invoices.py`), which simulate verified webhooks.
