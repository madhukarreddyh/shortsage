# MCP for ShortSage — spec (2026-11-26)

## Goal

Let AI assistants drive ShortSage through the Public API (`/v1`, see
`docs/public-api-integration.md`): an MCP server. It wraps the SAME `/v1`
endpoints — no duplicated logic, no bypass of plans, minutes,
rate limits, or the watermark rules.

Zapier was removed completely on 2026-11-26 (user order: paid service,
not needed). No Zapier app exists. The Public API webhook
infrastructure stays — it is a Public API feature, not a Zapier
feature — so any automation tool can subscribe to the same events.

## What already existed (reused, not rebuilt)

- `/v1` endpoints: health, videos (upload/list/get/analyze/jobs),
  clips (list/render/download), wallet, analytics, keys/me,
  webhooks (list/create/delete/test). Key auth (`X-API-Key`),
  scopes, 120 req/min per key (429 + Retry-After), master switch
  `public_api_enabled` (default OFF).
- Webhook events `video.analyzed`, `clip.rendered`, `clip.failed`,
  `webhook.test`: signed (HMAC-SHA256, `X-ShortSage-Signature`),
  secret shown once, Fernet-encrypted at rest, deliveries
  recorded for analytics.
- **Gap found:** events only fired when a job status was POLLED
  (`v1_get_video` / `v1_job_status` call `_maybe_fire_job_events`).
  A webhook consumer waiting for "clip ready" would never fire unless
  somebody polled. Fixed here (see §2) — events now also fire when
  the worker marks a job terminal.

## 1. MCP server (`backend/mcp_server.py`)

Stdio JSON-RPC 2.0 server, MCP protocol version `2024-11-05`,
Python stdlib only (no new dependency). It runs on the USER'S
machine (Claude Desktop / any MCP client) and calls the backend's
`/v1` HTTP API — every validation, minute charge, rate limit and
watermark rule is the server's, exactly as for any API client.

- Config: `SHORTSAGE_API_KEY` (required, never printed or logged),
  `SHORTSAGE_API_BASE_URL` (default `http://127.0.0.1:8000` —
  point it at the production backend for real use).
- Protocol: `initialize` (capabilities `{tools: {}}`, server info),
  `ping`, `tools/list`, `tools/call`; notifications are ignored
  (no reply). Logging goes to stderr only — stdout is the protocol.
- Tools (20), each a thin wrapper over one `/v1` call:
  `shortsage_health`, `shortsage_list_videos`,
  `shortsage_upload_video` (local file path → multipart upload;
  the file part carries `Content-Type: video/mp4` etc., as the
  API requires), `shortsage_get_video`, `shortsage_analyze_video`
  (optional `language`, `transcription_quality`),
  `shortsage_get_job`, `shortsage_wait_for_job` (polls every 2 s
  until terminal, default timeout 300 s, max 900 s),
  `shortsage_list_clips`, `shortsage_render_video` (optional
  `ratio_id`, `caption_code`, `clip_titles`),
  `shortsage_download_clip` (saves the MP4 to a local path),
  `shortsage_wallet`, `shortsage_analytics`, `shortsage_key_info`,
  `shortsage_list_webhooks`, `shortsage_create_webhook`,
  `shortsage_delete_webhook`, `shortsage_test_webhook`, plus the
  Pro-wait tools (2026-11-26, see `docs/pro-wait-spec.md`):
  `shortsage_pro_wait_status`, `shortsage_pro_wait_use_lite`,
  `shortsage_pro_wait_cancel` — the same Wait / Use-Lite choice
  website users have, over the API.
- Errors: plain messages with the HTTP status (`401` invalid key,
  `403` disabled key / missing scope, `404` not found or API
  disabled, `422` validation/limit, `429` too many requests).
  The key value never appears in any message or log.
- `shortsage_wait_for_job` also fires webhook events as a side
  effect (it polls job status, and polling fires terminal events
  exactly once) — documented, not hidden. When the polled job is
  waiting for ShortSage Pro (`waiting_for_pro`) it returns right
  away with the waiting state (reason, plain-words message, what
  to do) instead of burning its whole timeout — a waiting job is
  not a terminal job, and the caller must not hang.

## 2. Server-side change: fire webhook events on job completion

`backend/app/progress.py` gains a tiny terminal-callback registry:

- `register_job_terminal_callback(fn)` (dedupes by identity),
  `_notify_job_terminal(job)` (each callback in try/except —
  a bad callback can never break job completion).
- Called at the end of `mark_done` (success) and in the
  `report_progress` error branch (failure). `mark_done` is the
  single choke point every worker finishes through, so every
  job kind is covered.
- `backend/app/api_v1.py` registers `_on_job_terminal(job)` at
  import: it reads `user_email` + `project_id` from the job and
  calls the existing `_maybe_fire_job_events` (exactly-once via
  the persisted `fired_jobs` marker set, so the completion hook
  and the poll path can never double-fire). It returns early
  when the Public API is disabled, so no event data leaves the
  server while the API is off.

No other behaviour changes: no plans, prices, limits, or
existing endpoints touched.

## 3. What is NOT built here (remaining steps, honest)

- **MCP over HTTP.** Only stdio is built (the standard for
  desktop MCP clients). A hosted HTTP/SSE MCP endpoint is a
  separate step if the user wants ShortSage-hosted MCP.

## 4. Test plan (`backend/tests/test_mcp.py`)

Own uvicorn on port 8105, isolated temp data dirs, same harness
shape as `tests/test_public_api.py`. Covers: MCP protocol
(initialize/list/call, unknown method), every MCP tool end to
end (upload → analyze → render → download, wallet, analytics,
key info, webhooks), webhook subscribe → real event delivery to a
local catch server with HMAC verification → unsubscribe stops
delivery, cross-owner isolation (another customer's webhook
gets nothing), bad key → 401, disabled API → 404, rate limit
→ 429, no key/secret/hash in any MCP output, and the Pro-wait
path end to end on the keyless server (analyze pauses as
`waiting_for_pro`, wait_for_job returns the waiting state
promptly, use-lite runs it with Lite and the analysis carries
`lite_accuracy_notice`; cancel releases the held minutes;
cross-account pro-wait → 404; use-lite after cancel → 409).
**105 checks** (88 before the Zapier removal on 2026-11-26,
minus the 3 Zapier driver checks = 85, plus 20 new Pro-wait
checks).

## 5. Status (2026-11-26)

Built and deep-tested. `backend/tests/test_mcp.py`
**88/88 checks passed** before the Zapier trim (runs 2–10; run 1
was 80/87 — see fixes below). After the trim the suite is 85
checks; the paid-fallback wait then broke it (26 passed, 6
failed, crash `IndexError` at test_mcp.py:528 — a Business
user's Pro analyze paused as `waiting_for_pro` on the keyless
test server with no API way to resolve it), and the API-choice
fix (2026-11-26) brought it to **105/105** with 20 new
Pro-wait checks.

Two test bugs found and fixed in run 1 (no app code changed):
HMAC verification looked up the signature header with the
wrong case (urllib sends `X-shortsage-signature`); the
webhook.test check filtered by project_id, which a test
event does not carry. One driver gap fixed: the driver
analysed immediately after upload — it now waits for the
upload check (`status: ready`) first, as a real client would.

The developers page (`/developers`) now has an "Automate
ShortSage" section: MCP setup (config snippet + 20-tool list).

**Zapier removal (2026-11-26, user order):** the `zapier/`
directory was deleted, the developers-page Zapier section was
removed, the `api_v1.py` comment was reworded ("This is what
makes Zapier triggers reliable" → "webhook delivery reliable"),
and the test file was renamed `test_mcp_zapier.py` →
`test_mcp.py` with the Zapier node-driver checks removed.
`backend/data/job_timings.json` still holds old test-run labels
("zapier e2e", "zapier url upload") — runtime data, not code
or UI, left untouched.
