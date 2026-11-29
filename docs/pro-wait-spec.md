# Pro wait — paid-fallback fix (user decision 2026-11-26)

## The decision

When ShortSage Pro is unavailable or its cap is hit, paid users (and
free users on their one Pro taste) NEVER silently fall back to
ShortSage Lite. Instead they see a clear message + a choice:

- **Wait for ShortSage Pro** — the job waits until Pro is available
  again. There is no maximum wait: it waits as long as it takes, or
  until the user cancels.
- **Use ShortSage Lite now** — the job runs with Lite right away, and
  the UI shows a clean message that the script may not be fully
  accurate.

User-facing copy never says "Whisper" (only "ShortSage Lite"), never
says "Scribe" / "ElevenLabs" (only "ShortSage Pro"). Backend code,
logs, and admin pages may keep technical labels.

## When the choice appears

Whenever a Pro job would have silently fallen back — every reason,
one mechanism:

| Reason | Public code | How it is caught |
|---|---|---|
| Pro disabled in settings | `pro_unavailable` | pre-check in the worker |
| No Pro key configured | `pro_unavailable` | pre-check in the worker |
| Per-user or global daily cap hit | `pro_limit` | pre-check in the worker |
| Balance below the low-credit threshold | `pro_unavailable` | pre-check in the worker |
| Pro call fails mid-job (network, 4xx/5xx, 429, unreadable reply) | `pro_error` | post-check on the transcribe result |

The pre-check (`hybrid_stt.pro_available`) runs the same gates
`transcribe_for_user` runs — enabled, key configured, caps, low
credit — without transcribing anything, so a paused job never wastes
a Lite transcription. The post-check catches a failure that happens
after the pre-check passed; the Lite transcript it produced is
discarded, never analysed.

A user who never picked Pro (Standard quality) is unaffected: their
job runs with Lite immediately, no wait, no choice. A free user whose
Pro taste is already spent still gets the 402 upgrade refusal before
queueing (unchanged); a free user whose taste is still unused gets
the same choice, and the taste is NOT consumed by a Lite-now run.

## How the wait works

- **Pause** (`pro_wait.pause_job`, called from the analysis worker):
  the job status becomes `waiting_for_pro` (non-terminal — the
  frontend keeps polling it, and a second Analyse click reuses it
  instead of queueing a duplicate). The stage stays `transcribing`.
  The usage reserve stays HELD across the wait (reserves never
  expire): the resumed job settles it on completion, a cancel
  releases it. A wait record is written to
  `backend/data/pro_wait.json` (one per project): project, user,
  job, reason, plain-words message, forced language, waiting-since,
  status (`waiting` / `resumed` / `used_lite` / `cancelled`).
- **Status the user sees**: the job poll (`GET /api/jobs/{id}/progress`)
  carries `pro_wait: {reason, since}`; `GET /api/projects/{id}/pro-wait`
  returns the full record (message, waited seconds, Lite note) so a
  page reload restores the box.
- **Resume**: a sweeper daemon (`pro_wait.ensure_started`, 60s tick,
  same pattern as `storage_sweep`) re-checks every waiting job and
  resumes it the moment Pro is available — same job id, re-queued
  from the top of the analysis (audio re-extracted, transcription
  with Pro). `POST .../pro-wait/check` is the manual "Check now"
  (throttled to one manual check per project per 30s — the
  sweeper's own checks do not consume the user's budget). No cron
  exists; the daemon is an in-process thread like the storage sweeper.
  Concurrency: the whole check-and-reset runs under one lock hold,
  so a manual check racing the sweeper cannot report a false
  job-gone — the loser re-reads "resumed" (found by the deep-test
  loop, run 4). If the sweeper already resumed the job, "Check now"
  still answers "available" and "Use Lite now" answers success with
  the resumed job (Pro is already running — Lite is pointless).
- **Max wait**: none. The job waits indefinitely until Pro returns
  or the user cancels. The message says so honestly: the cap reason
  names the reset time (daily limit resets at 5:30 AM IST — UTC
  midnight); the other reasons say "when Pro is back / ready".
- **Cancel** (`POST .../pro-wait/cancel`): the job is cancelled
  (terminal) and the held minutes are released — a cancellation
  never charges. Cancel works even when the `pro_wait` flag is off.
- **Use Lite now** (`POST .../pro-wait/use-lite`): the same job
  re-runs with Standard quality. The saved analysis carries
  `lite_accuracy_notice: true` so the project page shows a
  persistent note under the script: "This script was made with
  ShortSage Lite, so it may not be fully accurate."
- **Flag**: `pro_wait` (default ON, admin kill switch). When OFF, the
  worker does not pause (old silent fallback), and the sweeper
  converts already-waiting jobs to Lite instead of resuming them
  with Pro — a killed feature must never leave a job hanging.

## Messages (server copy, single source of truth)

- `pro_limit`: "ShortSage Pro's daily limit is reached. Your video
  is waiting — it will start automatically when the limit resets at
  5:30 AM (IST)."
- `pro_unavailable`: "ShortSage Pro is not available right now. Your
  video is waiting — it will start automatically when Pro is back."
- `pro_error`: "ShortSage Pro had a problem just now. Your video is
  waiting — it will start automatically when Pro is ready."
- Lite choice note: "ShortSage Lite starts right away, but the
  script may not be fully accurate."
- Lite accuracy notice (saved with the analysis): "This script was
  made with ShortSage Lite, so it may not be fully accurate."

## Endpoints

- `GET /api/projects/{id}/pro-wait` — the wait record (404 when the
  project never waited). Any project viewer may read it.
- `POST /api/projects/{id}/pro-wait/check` — check now + auto-resume.
  Editor role, `pro_wait` flag enforced, 409 when not waiting.
- `POST /api/projects/{id}/pro-wait/use-lite` — run with Lite now.
  Editor role, flag enforced, 409 when not waiting.
- `POST /api/projects/{project_id}/pro-wait/cancel` — cancel the wait.
  Editor role, flag NOT enforced, 409 when not waiting.

## API clients get the same choice (2026-11-26)

The web choice above is mirrored on the Public API, with the same
reuse of `pro_wait.py` (no duplicated pause/resume code) and the
same semantics. The /v1 analyze call itself stays 202 + job —
Wait is the default, same as the web.

- `GET /v1/videos/{id}/pro-wait` — the wait record
  (`videos:read` scope). 404 when the video never waited. Reads
  the wait record only — it never touches the job, so it cannot
  fire webhook events.
- `POST /v1/videos/{id}/pro-wait/check` — check now + auto-resume
  (`videos:write` scope, `pro_wait` flag enforced — 503 when the
  flag is off). 409 when not waiting, 410 when the waiting job was
  lost in a server restart.
- `POST /v1/videos/{id}/pro-wait/use-lite` — run with Lite now
  (`videos:write` scope, flag enforced). 409 when not waiting,
  410 when the job was lost.
- `POST /v1/videos/{id}/pro-wait/cancel` — cancel the wait
  (`videos:write` scope, flag NOT enforced — a caller must always
  be able to stop waiting). 409 when not waiting.

Ownership on /v1 follows the other /v1 endpoints: a key only ever
sees its own owner's videos, and a cross-account video is a generic
404 (never a confirmation that another customer's video exists) —
unlike the web endpoints, which answer 403 there. All four
endpoints count against the 120/min/key rate limit and are recorded
in API analytics like every other /v1 call.

MCP tools (`backend/mcp_server.py`, 3 new — 20 tools total):

- `shortsage_pro_wait_status` — GET the wait record for a video.
- `shortsage_pro_wait_use_lite` — use ShortSage Lite now.
- `shortsage_pro_wait_cancel` — cancel the wait.

And `shortsage_wait_for_job` no longer burns its whole timeout on
a waiting job: when the polled job is `waiting_for_pro` it returns
right away with the job plus `waiting_for_pro: true` and the
`pro_wait` record (reason, plain-words message, Lite note), so the
caller can choose instead of hanging.

## Known edges (not fixed here)

- **Low-credit balance bug (separate decision, open):**
  `fetch_credit_balance()` returns the character allowance labelled
  as credits, so the low-credit guard can trip wrongly (359 < 1000
  threshold on the dev key). When it trips, the wait choice appears
  with the `pro_unavailable` message — the choice itself is correct,
  but the reason is wrong until the balance bug is fixed. The
  balance-reading fix is a separate decision.
- **Reserve held across the weekly reset:** a cap-hit wait routinely
  crosses the 5:30 AM reset; the resumed job settles the reserve
  created the day before, so those minutes count against the old
  week, not the new one. Same class as the existing retried-job
  under-charge noted in `progress.requeue_job` — accepted, not
  silently re-reserved (re-reserving would touch money logic).
- **Public API / MCP:** v1 and MCP clients see the waiting status on
  the job and the sweeper auto-resumes it (Wait is the default); the
  Lite-now / cancel choice is available on /v1 and through MCP
  tools too (see "API clients get the same choice" below) — the
  same Wait / Use-Lite choice website users have, never a silent
  fallback.
- **API clients cannot resolve a wait — RESOLVED 2026-11-26 (see
  "API clients get the same choice" below):** the MCP verification
  had proved it — `test_mcp.py` re-run (26 passed, 6 failed, then
  crash `IndexError` at test_mcp.py:528) because the analyze job
  for a Business user (default quality Pro) on a server with no Pro
  key paused as `waiting_for_pro` and never completed; the MCP
  `wait_for_job` tool polled until its own timeout and the client
  had no API way to pick Lite-now or cancel. A test-only fix
  (analyze with Standard in the test) would have hidden the real
  gap — not done. The user's own 07:43 rule ("give the choice,
  never silently fall back") already covers API users, so option
  (a) was built: expose the choice on /v1.
- **Scribe outage detection:** the pre-check cannot detect a Pro
  outage (it does not probe the STT endpoint — a probe would cost a
  call). An outage surfaces when the resumed job's transcribe
  attempt fails, and the job pauses again with `pro_error`.

## Files

- New: `backend/app/pro_wait.py`, `backend/tests/test_pro_wait.py`,
  `docs/pro-wait-spec.md`
- Modified: `backend/app/hybrid_stt.py` (`pro_available`,
  `pro_wait_message`, `LITE_ACCURACY_NOTICE`, `LITE_CHOICE_NOTE`),
  `backend/app/progress.py` (`pro_wait` in the polled snapshot,
  `resume_waiting_job`), `backend/app/analysis.py` (pause hooks,
  `lite_accuracy_notice` in both saves), `backend/app/flags.py`
  (`pro_wait` flag), `backend/app/main.py` (4 endpoints + sweeper
  start), `frontend/src/lib/api.ts` (types + fetchers),
  `frontend/src/app/dashboard/projects/[id]/page.tsx` (wait box,
  restore on load, Lite note under the script).
- API choice (2026-11-26): `backend/app/api_v1.py` (4 mirrored
  /v1 pro-wait endpoints + flag helper, reusing `pro_wait.py`),
  `backend/mcp_server.py` (3 new tools +
  `shortsage_wait_for_job` prompt return on a waiting job),
  `backend/tests/test_mcp.py` (wait path end to end + cancel
  flow + error semantics, 85 → 105 checks).

## Tests

`backend/tests/test_pro_wait.py` — fake Scribe server (no real calls,
no real credits), own uvicorn, isolated temp dirs. Covers: cap hit →
waiting; Scribe down → waiting; low balance → waiting; wait → fix
Scribe → sweeper resumes → Pro transcript; check-now resumes;
cancel releases the reserve; Lite-now → Lite transcript + accuracy
notice + taste NOT consumed; free Pro taste gets the same choice;
Standard user unaffected (no wait); flag off → old silent fallback;
no "Whisper" / "Scribe" / "ElevenLabs" in any user-facing response;
cross-account 403; 409s when not waiting.
