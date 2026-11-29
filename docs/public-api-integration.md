# ShortSage Public API — integration guide

**Status: built and tested end to end 2026-11-25 (test suite
`backend/tests/test_public_api.py`, 82/82 checks). The master switch
ships OFF; nothing below works until an admin enables it.**

## Who can use it

Self-serve, Business only (user, 2026-11-24 11:37 IST):

1. The customer buys the Business API plan themselves through the
   app payment flow (same checkout as other plans/top-ups,
   server-side). There is no manual admin credit-adding system.
2. The customer creates their own API key from their API access page
   (`/dashboard/api/keys`). Only Business-plan accounts can create
   keys — anyone else gets a 404 and the attempt is logged.
3. After the key exists, the customer sees the API docs, the
   analytics dashboard and the Business wallet. Before that, they
   see nothing — no menu item, no link, no page.

The admin can view, disable, enable, rotate and revoke any key
(` /handrika/public-api`), audited. The admin never adds credits.

## Quick start

```bash
export SHORTSAGE_API_KEY=sk_live_...   # shown ONCE at creation
export SHORTSAGE_API_BASE_URL=https://your-backend   # http://127.0.0.1:8104 on a test server
bash docs/public-api/examples/curl.sh path/to/video.mp4
```

Working examples (each run against the real API and verified by
`backend/tests/test_public_api.py` §11):

- `docs/public-api/examples/curl.sh` — full flow in curl.
- `docs/public-api/examples/python.py` — full flow in Python (stdlib only).
- `docs/public-api/examples/node.mjs` — full flow in Node (no dependencies).

## The flow, step by step

| Step | Call | Answer | What it means |
|---|---|---|---|
| 1 | `GET /v1/health` | 200 | Your key works and the API is enabled. |
| 2 | `POST /v1/videos` (multipart `file`, `name`) | 202 | Stored and queued for validation — NOT processed. Poll `GET /v1/videos/{id}` until `status` is `ready`. |
| 3 | `POST /v1/videos/{id}/analyze` | 202 | Queued — NOT analysed. Poll `GET /v1/videos/{id}/jobs/{job_id}` until `status` is `done`. |
| 4 | `GET /v1/videos/{id}/clips` | 200 | Rendered clips. Empty until a render finishes. |
| 5 | `POST /v1/videos/{id}/render` | 202 | Queued — NOT rendered. Poll the job until `done`. |
| 6 | `GET /v1/clips/{clip_id}/download` | 200 | The finished vertical MP4. |

Authenticate every call with `X-API-Key: sk_live_...`.

### Job lifecycle

Upload: `queued -> validating -> ready` (or `failed` with the real
reason — a corrupt file or a video too long for the plan fails
honestly, nothing is faked). Analyse: `queued -> transcribing ->
highlights -> done`. Render: `queued -> rendering -> done`. A 202
always means "queued", never "finished" — poll the job.

### How long stages take (measured on the test server, 2026-11-25)

Test video: 15.04 s, 640x360, English speech (`backend/tests/media/test_en.mp4`).

- Upload validation: ~2 s.
- Analyse (transcription + highlights, ShortSage Lite transcription, first model
  load included): 12–31 s for the 15 s clip. Longer videos scale
  with length; the analyse response carries
  `transcription_timeout_sec` for the video.
- Render (one 4.6 s clip, 360x640): 6–17 s.
- A 202 response is immediate (under 1 s); the work happens on the
  job. Poll every 2 s.

### Minutes and billing

API calls consume processing minutes through the SAME weekly minutes
system as the app — the API can never bypass limits, weekly caps or
top-up rules. Minutes are charged once, at analyse (15.04 s of
video = 0.25 minutes). A re-analysis of a video that already has a
transcript charges nothing, and an already-running job is reused,
never doubled. A render charges no additional minutes.

The Business wallet (`GET /v1/wallet`, `/dashboard/api`) shows the
weekly limit, used, left, and what the API used — tracked separately
from app usage, from the same pool. API pricing is configurable
(admin setting, never hardcoded) and nothing is shown to customers
until the user sets it (`GET /api/public-api/pricing` reports
`configured: false` until then).

## Every endpoint

The live list is the public OpenAPI schema at
`GET /api/developers/openapi.json`, rendered by `/developers`
(no third-party scripts). Summary:

- `GET /v1/health` — key check.
- `POST /v1/videos` — upload (mp4/mov/webm; curl must send
  `;type=video/mp4` on the file part — curl otherwise sends
  `application/octet-stream`, which the server rejects with 422).
- `GET /v1/videos` — list your own videos only.
- `GET /v1/videos/{id}` — project + analysis state
  (`not_started` / `running` / `done` / `failed`).
- `POST /v1/videos/{id}/analyze` — body `{"language": "en"}` optional;
  forces transcription language, bypasses detection.
- `GET /v1/videos/{id}/jobs/{job_id}` — poll a job.
- `GET /v1/videos/{id}/clips` — rendered clips with download URLs
  and the watermark each clip carries.
- `POST /v1/videos/{id}/render` — body `{"ratio_id", "caption_code",
  "clip_titles"}` all optional; renders the saved clip selection.
- `GET /v1/clips/{clip_id}/download` — the MP4.
- `GET /v1/wallet` — Business wallet.
- `GET /v1/analytics` — usage analytics for the key's owner only.
- `GET /v1/keys/me` — the calling key's prefix, scopes, usage.
- `GET/POST/DELETE /v1/webhooks`, `POST /v1/webhooks/{id}/test`.

Key management (signed-in user, Business only): `GET/POST
/api/me/api-keys`, `DELETE /api/me/api-keys/{id}`,
`POST /api/me/api-keys/{id}/rotate`, `GET/PATCH
/api/me/api-watermark`, `GET/POST/DELETE /api/me/api-webhooks`.
Admin: `GET/PATCH /api/admin/public-api/settings`,
`GET /api/admin/public-api/keys`,
`PATCH /api/admin/public-api/keys/{id}`,
`POST /api/admin/public-api/keys/{id}/revoke|rotate`,
`GET /api/admin/public-api/analytics|audit`.

### Scopes

Keys carry scopes: `videos:read`, `videos:write`, `wallet:read`,
`analytics:read`, `webhooks:manage`. An endpoint outside the key's
scopes answers 403.

### Idempotency

Send `Idempotency-Key` with POSTs. Repeating a call with the same
key (same key owner, 24 h) returns the stored response with header
`X-Idempotency-Replayed: true` instead of doing the work twice.

### Rate limits

120 requests per minute per API key. Over that: 429 with a
`Retry-After` header. Key creation: 5 per hour per user.

### Errors

- `401` — missing, unknown or revoked API key.
- `403` — disabled key, or the key lacks the scope.
- `404` — not found. Also the answer for every /v1 endpoint while
  the Public API is disabled, and for resources belonging to another
  customer (existence is never confirmed across accounts).
- `422` — validation or limit error; the message says what to fix.
- `429` — too many requests.

## Watermark

API videos DO get the ShortSage watermark, burned into the pixels
at render time with the same moving-corners behaviour as the app.
Free plan: forced on. Business: on by default; the customer may
switch their API watermark to their own logo or off from their API
access page (`PATCH /api/me/api-watermark`,
`{"mode": "shortsage" | "custom" | "none"}`).

Verified 2026-11-25 on a real API-rendered clip: the clip record
says `watermark_on: true, watermark_kind: shortsage`, and the
rendered frames differ from a no-watermark control render of the
same clip (mean absolute pixel difference at t=1.0 s: 1.614 overall,
1.663 bottom-right, 2.053 bottom-left, 1.367–1.372 top corners).

## Webhooks

Register a URL (`POST /v1/webhooks`, events `video.analyzed`,
`clip.rendered`, `clip.failed`). The signing secret is returned
once and stored Fernet-encrypted. Every delivery is signed:
`X-ShortSage-Signature: sha256=<hmac-sha256 of the raw JSON body>`
and `X-ShortSage-Event: <event>`. Verify the signature before
trusting a delivery. Delivery status (delivered/failed, HTTP code)
shows in analytics. `POST /v1/webhooks/{id}/test` sends a signed
`webhook.test` event on demand.

## Keys and secrets

- Full API keys are shown ONCE, at creation. Stored only as a
  SHA-256 hash + visible prefix (`sk_live_abc…`).
- Webhook secrets are shown once, stored Fernet-encrypted.
- No full key, secret, hash or other customer's data ever appears
  in any other response, error message or log. Verified by the
  leak checks in `backend/tests/test_public_api.py` §10.

## Disabled state

Master switch `public_api_enabled`, default OFF, admin-only,
audited. While OFF: every /v1 endpoint answers 404 (no data
leaked); developer pages show "Developer tools coming soon"
(`GET /api/public-api/status` reports `enabled: false`); key
creation, wallet and analytics answer 404. The internal
`/docs`, `/redoc` and `/openapi.json` are disabled in production
(see `docs/public-api-registration-snippets.md`).

## Test client

`/developers/test` exercises every endpoint against the real API —
health, upload, analyze, list clips, render, download, wallet,
analytics, webhook delivery — with a pasted key and a chosen video
file, and records pass/fail per endpoint. It does not bypass auth,
rate limits or the minutes system.
