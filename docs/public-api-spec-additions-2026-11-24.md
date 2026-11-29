# Public API — user additions (2026-11-24 ~10:59 IST)

These additions come from the user and sit ON TOP of the Public API spec
(user spec, 2026-11-23 18:26 IST). Where they conflict, the newer instruction wins.

## 1. Integration docs — working and tested

- The docs must include WORKING, TESTED integration examples, not just descriptions.
  Every code sample (curl, Python, Node) must be run against the real API and
  verified before the docs ship. A sample that was never run is not done.
- Docs must explain clearly, step by step:
  - How to integrate ShortSage into their own app (get a key → upload a video
    → start analysis → list clips → render → download the finished clip).
  - How EACH endpoint works (what it takes, what it returns, what errors mean).
  - How the whole process works end to end (the job lifecycle, what happens at
    each stage, how long each stage takes, how to check status).
- Docs live at /developers, generated from the public OpenAPI schema, served by
  us, no third-party scripts.

## 2. API disabled → "Developer tools coming soon"

- CHANGED from the earlier spec (2026-11-23: complete disappearance, /developers
  returns a 404 identical to a nonexistent route). New rule (user, 2026-11-24):
  when the public API is disabled, the developer pages show
  "Developer tools coming soon" instead of a 404.
- The /v1 API endpoints themselves still return 404 when disabled (no functional
  API, no data leaked). Only the developer-facing PAGES show the coming-soon message.
- A developer entry point (nav/footer link to /developers) may exist while the API
  is off, because it leads to the coming-soon page.

## 3. Admin-only API key creation

- Only the admin can create API keys, and only from the admin panel
  (admin API). Users cannot create, view, or regenerate keys anywhere.
  Attempts return 404/403 and are logged. (Confirms the 2026-11-23 spec.)

## 4. API pricing — set later

- Do NOT hardcode API prices now. Pricing for the API will be decided later by
  the user. The API build must leave pricing configurable (admin setting /
  plan field), with no price shown to customers until the user sets it.

## 5. No leaks, encryption

- Docs, error messages, logs, and API responses must NEVER leak confidential
  things: no full keys, no secrets, no other customer's data, no internal
  endpoints, no server details.
- API keys: shown ONCE at creation, stored only as a SHA-256 hash + visible prefix.
- Webhook secrets: encrypted at rest (per-key secret, HMAC-SHA256 signing).
- Tokens and secrets never appear in logs, browser output, or error messages.

## 6. Watermark on API videos — YES

- User's question (2026-11-24): "if they use api what about our watermark?
  For their videos that videos get watermark na?"
- Answer: YES. Videos rendered through the API get the ShortSage watermark,
  same rules as the app (the customer's plan decides: Free plan watermark is
  FORCED ON; paid/Business customers may use their own logo or none, and the
  ShortSage watermark is ON by default for API renders). The watermark is burned
  into the pixels at render time, same moving-corners behaviour, and it must be
  verified on a real API-rendered clip before the API ships.
- If the user later wants the ShortSage watermark forced ON for ALL API videos
  regardless of plan, that is a one-line plan-rule change — ask him before
  changing it.

## 7. Everything must work

- The API is not done until every endpoint is tested end to end against the real
  server (upload → analyze → clips → render → download), the docs examples are
  run and verified, the disabled-state behaviour (coming soon / 404) is verified,
  and the watermark is verified on a real API-rendered clip. No untested claims.

## 8. API billing system + Business wallet + analytics dashboard (user, 2026-11-24 ~11:01 IST)

- **Billing system for API use.** API customers must have a billing system for
  their API usage. API calls consume processing minutes through the SAME minutes
  system as the app (the API can never bypass limits, weekly caps, or top-up
  rules). All billing is server-side only (standing server-only rule). Prices
  are NOT hardcoded — the user sets API pricing later (see §4).
- **Business wallet.** A wallet for Business API customers, inside the billing
  system. It holds and shows their API credits/minutes balance, what was used,
  and what is left. API usage is tracked separately from app usage so the
  customer can see exactly what the API used, but it draws from the same minutes
  system (no separate free pool, no bypass).
- **Analytics dashboard — Business API customers ONLY.** A separate dashboard
  that shows each and every analytic for their API use:
  - Credits/minutes usage: used, remaining, usage over time (per day/week/month).
  - Requests: total requests, per endpoint, success vs failure, over time.
  - Every analytic: latency, error rate and error codes, minutes per request,
    top endpoints, busiest hours/days, webhook delivery status.
  - The dashboard is read-only for the customer (view usage; keys are
    admin-only, see §3).
- **Access control — buyers only, others see nothing.** This dashboard (and the
  Business wallet view) is available ONLY to customers who bought the Business
  API plan. Everyone else sees NOTHING: no menu item, no dashboard link, no
  page. Accessing the dashboard URL without the Business API plan returns the
  same 404 as a nonexistent route. The same rule applies to the API docs page
  visibility (key holders + admins by default, per the 2026-11-23 spec).
- **Build it properly, step by step, nothing missed.** The Public API build must
  cover all of the above — billing, wallet, analytics dashboard, and access
  control — as part of the same build, not as an afterthought. Each piece is
  tested end to end (a real API call must move the wallet balance and appear in
  the analytics; a non-Business user must get a 404 on the dashboard) before the
  API ships.

## 10. API disabled by default, enable later; build working, test everything (user, 2026-11-24 ~11:43 IST)

- **Disabled by default.** The public API ships with the master switch OFF
  (public_api_enabled = false, per the 2026-11-23 spec). It stays off until the
  user enables it. Enabling is an admin-only action, audited. When off: /v1
  endpoints return 404, developer pages show "Developer tools coming soon"
  (see §2). No API access, no keys, no data leaked while off.
- **Build a complete working system.** The API is built fully functional —
  every endpoint real, every flow working (upload → analyze → clips → render
  → download, keys, wallet, analytics, webhooks). No stubs, no placeholder
  endpoints, no "coming soon" inside the API itself.
- **Test each and everything.** Every endpoint and every flow is tested end to
  end before the API ships. Build a fake/test page (a test client page, e.g. a
  /developers/test or admin test page) that exercises every endpoint against
  the real API — create key, upload, analyze, list clips, render, download,
  wallet balance, analytics, webhook delivery — so each thing can be verified
  working by clicking through it. The test page is for testing only (not a
  customer feature); it must not bypass auth, rate limits, or the minutes
  system. Each endpoint's test result (pass/fail) is recorded; nothing ships
  with an untested endpoint.

## 9. How a customer gets API access — SELF-SERVE purchase, then customer creates the key (user, 2026-11-24 ~11:37 IST)

- CHANGED from the 2026-11-24 11:05 flow ("customer contacts us (email/UID) →
  admin adds credits and converts to Business → customer creates key"). New rule
  (user, 2026-11-24): **users buy the plan / API credits THEMSELVES — there is
  NO manual system where the admin adds credits.**
- **Step 1 — customer buys the Business API plan themselves.** Self-serve,
  through the app's own payment flow (same checkout as other plans/top-ups,
  server-side, Razorpay etc.). No contacting us first, no admin manual step to
  grant access. The price is set by the user later (see §4); until pricing is
  set, the purchase flow shows nothing to buy.
- **Step 2 — customer creates their own API key.** Once the account has the
  Business API plan (bought by the customer), the customer can create their own
  API key from their API access page. Only Business plan accounts can create
  keys — anyone else gets a 404/403 and the attempt is logged.
- **Step 3 — customer sees docs and more.** After the key exists, the customer
  can see the API docs, the analytics dashboard, and the Business wallet
  (see §8). Before that, they see nothing.
- **API credits/minutes are also self-serve.** The customer buys API
  credits/minutes themselves (top-up packs / plan minutes through the payment
  flow). The admin does NOT manually add credits to any account — that system
  does not exist. The Business wallet shows balance/used/left from real
  purchases only.
- **Admin keeps full control.** The admin can view, disable, enable, rotate, and
  revoke ANY key at any time, with a reason, and every admin action is audited.
  Keys are shown ONCE at creation and stored only as a SHA-256 hash + visible
  prefix (see §5). The admin does NOT add credits — only key control.
