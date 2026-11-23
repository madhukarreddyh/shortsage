# ShortSage Phase 8 — Live Watch: Build Spec

> SPEC AND RESEARCH ONLY — written 2026-11-22. No code was changed for this spec.
> One-line definition in `docs/ARCHITECTURE.md` (section H): "P8 (flagged OFF by
> default): Live Watch — YouTube/live chat watch + cut live into Shorts."
> This document turns that one line into a buildable plan. Every API claim is
> grounded in the installed code or a source cited inline; anything that could
> not be verified is marked **UNVERIFIED**.
>
> **REVISION 2026-11-22 ~23:36 IST — live-only design (user's order: "No
> need to download videos — it watches and make clips live only").** The
> system NEVER downloads a video file: no full-stream download, no VOD
> download, no stored full video. It watches the live stream as it happens
> and cuts clips live from a short rolling buffer only (§2.2). REMOVED by
> this revision: the yt-dlp-download capture route, the replay-from-recorded-
> VOD build step, the own-streams-only restriction (any stream now, per the
> user's 2026-11-22 ~23:35 IST order), and RTMP ingest as the default
> capture (OBS setup is now moot for other people's streams). What this does
> NOT change: watching still receives stream data while watching
> (unavoidable); the ToS exposure is lowered, not removed (§4.1). Decided
> in the same round: higher plans only (Studio Pro + Enterprise).

## 0. The decision this whole phase turns on

**Live only — nothing is ever downloaded.** The user pastes any live stream
link; ShortSage watches the stream as it happens and cuts Shorts live from
a short rolling buffer (§2.2). No video file is ever downloaded: no
full-stream download, no VOD download, no stored full video, no
replay-from-VOD mode. A moment missed live is gone — there is no going back
to re-cut it later.

What "live only" does and does not mean (say it plainly, never hide it):

- It DOES mean: no file is written to disk except the ~3-minute rolling
  buffer and the Shorts the user actually cuts; nothing is kept beyond the
  buffer window; nothing is redistributed in full.
- It does NOT mean "nothing is received": watching IS receiving — the
  watcher reads the live stream data in real time, which is unavoidable.
  It also does not mean "no ToS exposure": reading the live stream outside
  YouTube's player still accesses stream data outside YouTube-provided
  features (§4.1). The exposure is lowered, not removed.
- The capture path is a live HLS/DASH reader (§2.2): a manifest resolver
  turns the pasted URL into a live manifest URL (no file download), and
  ffmpeg reads the live segments into the rolling buffer. **VERIFIED
  2026-11-22:** ffmpeg 8.1.2 alone CANNOT read a pasted YouTube watch URL
  (tested: `ffprobe https://youtu.be/Rj_vssRaZlQ` → "Invalid data found
  when processing input" — a watch URL is a web page, not media). A
  resolver step is therefore required; yt-dlp 2026.10.26 is installed in
  `backend/.venv/bin` (not referenced by any app code today) and can
  resolve a manifest URL without downloading (`--get-url`).
  **UNVERIFIED:** whether the installed yt-dlp can currently resolve a
  LIVE manifest without a PoToken failure — YouTube actively breaks
  resolvers, so 8B must prove this against a real live stream before
  anything is promised.
- RTMP ingest (creator adds ShortSage as a second OBS destination) is NOT
  part of v1: for other people's streams there is no OBS to set up, and
  the user ordered paste-a-link-and-watch. It stays on the table as a
  later, own-streams-only option (compliant, robust) if the user ever
  wants it — it is not built now.

---

## 1. Exact user-facing behaviour

### 1.1 Who can use it

- Feature-flagged OFF by default (`beta.py` — see §2.7). Admin enables it per
  plan/user with the existing free/paid rollout percents; a user without
  access gets an honest "Live Watch is not on your plan yet" (never a fake
  button that pretends to work).
- Plan gate (DECIDED 2026-11-22 ~23:35 IST, user's words: "Higher plan get
  this feature not all"): Studio Pro + Enterprise only in v1. It is the
  most expensive feature in the app (YouTube quota + hours of CPU +
  credits), and Starter/Creator economics do not cover it.
- Requires a connected YouTube account (`connections.py` — per-user OAuth,
  `youtube.upload` + `youtube.readonly` scopes, already wired). Without a
  connection, Start answers 422 with "Connect YouTube first".

### 1.2 Starting a watch (step by step)

1. User opens **Dashboard → Live Watch** (new page) and pastes any YouTube
   live URL — any channel (user's order 2026-11-22 ~23:35 IST). The server
   checks only that the video is actually live right now (via
   `videos.list` → `liveStreamingDetails`, 1 unit); a non-live or unknown
   video is rejected with an honest 422. There is NO channel-ownership
   check in v1 — that restriction was removed by the live-only revision.
   The page shows a warning before Start, in plain words: "You are
   watching someone else's live stream. ShortSage cuts clips live and
   never downloads the video. Only post clips you have the right to use
   — the original creator can report re-uploads." The user acknowledges
   it once per session (checkbox), and the acknowledgement is stored on
   the session record.
2. User picks a stream and a mode:
   - **Cut mode:** `Manual` (default) or `Auto-cut` (cut every detected
     moment without asking).
   - **Publish:** `Drafts only` — always, for other people's streams
     (safeguard decision 2026-11-22). A cut Short lands as a draft for
     review; nothing posts by itself. Auto-publish is NOT offered for
     other people's streams at all. (If the stream IS the user's own
     channel, auto-publish is an opt-in checkbox, capped at 3 per session
     — §2.6.)
   - **Clip length:** 60 s default (the existing `clip_duration` choices
     15/30/60/90/120/180; Live Watch cuts default 60 s).
   - **Live-only notice:** the page states plainly that clips are cut
     live from a ~3-minute rolling buffer and a moment missed live is
     gone — there is no rewind and no re-cut from a recording later.
3. User taps **Start watching**. The server:
   - Checks beta access + plan gate + YouTube connection (all server-side).
   - Checks the YouTube quota ledger (§2.5): if today's remaining quota
     cannot cover at least 30 more minutes of polling, Start answers 429
     with "YouTube quota nearly used up today — try again tomorrow".
   - Reserves credits: a hold of 60 watch-minutes via `credits.reserve()`
     (server-only ledger, §2.6). If the balance cannot cover the hold,
     Start answers 402 with the exact shortfall.
   - Creates the session (status `watching`) and starts the watcher thread.
   - The page switches to the live session view: elapsed time, chat rate
     graph, moments as they appear, quota used so far, credits held.

### 1.3 While the stream is live

- **Moments appear in the feed as they are detected** (never pre-filled,
  never invented): each moment shows the timestamp in the stream, a title
  from the transcript, the reason it fired (e.g. "chat burst ×4.2 + AI
  score 78"), a 15-second preview clip if it has been cut, and buttons
  **Cut Short** / **Dismiss**.
- In `Auto-cut` mode, moments are cut automatically and appear as rendered
  Shorts in the project's clip list, exactly like normal Phase 4 clips
  (preview, trim, reorder, download, publish — all existing flows work
  unchanged, because a live cut IS a normal clip record).
- In `Manual` mode, a moment is only a candidate until the user taps
  **Cut Short**; the cut then renders through the normal queue.
- **A manual cut must be tapped while its footage is still in the
  buffer.** The buffer holds only the last ~3 minutes (§2.2): a moment's
  footage is deleted ~3 minutes after it airs. A moment the user does not
  cut in time shows "Footage gone — missed live" and cannot be cut later.
  There is no rewind, no recording to go back to. In `Auto-cut` mode this
  never bites, because the cut is enqueued the moment it is detected.
- **Notifications:** the bell (`notifications.notify_user`) pings the user
  for each auto-cut Short and when the stream ends. No email spam: one
  notification per Short, one for stream end.
- **The user can stop watching at any time** (Stop button). Stopping ends
  the watcher, settles credits for actual minutes watched, and keeps every
  clip already cut. Stopping never deletes anything.

### 1.4 When the stream ends

- The watcher detects the end (see §2.4) within ~60 seconds, then:
  1. Runs one final moment pass over the session transcript + chat log
     (text only — local picker; Gemini only if enabled and quota
     remains). Any moment it finds can be cut ONLY if its segments are
     still inside the ~3-minute buffer (i.e. from the last minutes of the
     stream); older moments are listed as "missed live — footage gone".
     There is no recording to re-cut from — that is the live-only design,
     not a bug.
  2. Adds any final moments to the feed and cuts any auto-cut moments
     still pending (subject to the per-session cut cap, §2.6).
  3. Settles credits: commits actual watched minutes + clips cut, releases
     the unused hold (`credits.commit` / `release`).
  4. Marks the session `ended`, records the real end time, and sends the
     "Stream ended — N Shorts ready" notification.
  5. The session page stays available with the full moment list, transcript,
     and clips — it becomes a normal project page. The rolling buffer is
     deleted immediately at session end. NO captured video is kept under
     plan retention (there is nothing to keep — the buffer is gone);
     only the Shorts the user actually cut are kept, under the normal
     clip retention rule.
- If the server restarts mid-watch (or the watcher crashes), the session is
  marked `interrupted` on the next boot, credits are settled for the minutes
  actually watched, and the user is told honestly what happened. A v1 watch
  does NOT auto-resume after a restart (see §4.5).

### 1.5 What the user NEVER sees

- No fake "LIVE" badge when nothing is being watched. No invented chat
  activity, no fake viewer counts, no fake moments. A quiet stream with flat
  chat produces an empty moments feed that says so: "No spikes yet — still
  watching." A moment always names its evidence (chat rate + transcript
  text). If detection finds nothing, the feed stays empty — that is a
  correct result, not a failure to hide.

---

## 2. Technical design

### 2.1 Building blocks reused (read, not reinvented)

| Block | File | What Live Watch reuses |
|---|---|---|
| Speech-to-text | `backend/app/stt.py` | `transcribe(wav_path, model_name="tiny")` → `{language, segments: [{start, end, text, words?}], text}`. Faster-whisper, local, CPU int8. |
| Audio extraction | `backend/app/audio.py` | `extract_audio(video_path, dest_path)` → 16 kHz mono WAV. |
| Highlight picking | `backend/app/ai_providers.py` | `local_highlights(segments, duration_sec, max_clips, ...)` (free, no API), `suggest_highlights_with_fallback(...)` (Gemini → OpenRouter → custom → local), `validate_highlights(...)`, `_snap_to_boundaries(...)`, `filter_low_quality(...)`. |
| Rendering | `backend/app/render.py` | `render_clip(source_path, clip, ratio, plan_slug, caption_code, segments, out_path, ass_path)` — ratio crop, plan quality cap, ASS captions, watermark, FFprobe validation. A live cut calls this with the buffered segments as `source_path`. |
| Queue | `backend/app/queue.py` | `MAX_CONCURRENT_JOBS = 2`, `enqueue(job_id)`, daemon worker threads. Live CUT jobs go through this queue. The WATCHER does NOT — see §2.3. |
| Job progress / SSE | `backend/app/progress.py` | Same `report_progress` / `mark_done` + `GET /api/jobs/{id}/stream` pattern for the live session view. |
| Credits (server-only) | `backend/app/credits.py` | `reserve(email, minutes, clips, reason, ref)` → `commit(reservation_id, actual_minutes, actual_clips)` / `release(reservation_id)`; `get_balance`, `check_available`; audit in `credits_audit.log`. |
| Plans | `backend/app/plans.py` | `Plan` model + `plans.json` (admin-editable). Live Watch needs a plan field (see §2.7). |
| Feature flags | `backend/app/beta.py` | `create_feature("live_watch", enabled=False, ...)`, `user_has_beta_access(email, feature_id)`, deterministic `bucket_for`, `rollout_percent`, `notify_recipients`. The registry starts EMPTY — the feature must be created by an admin, never auto-created at import. |
| Notifications | `backend/app/notifications.py` | `notify_user(email, ntype, title, body, link)`, `notify_admin(...)`, `broadcast(...)`. |
| YouTube OAuth | `backend/app/youtube_publish.py` | `SCOPES = [youtube.upload, youtube.readonly]`; per-user tokens via `connections.get_youtube_tokens()` / `save_youtube()`; `upload_video_as_user(email, file_path, title, description, ...)` → `videos().insert` (Shorts upload). |
| Analysis store | `backend/app/analysis.py` | `save_analysis` / `load_analysis` on `backend/data/analysis/<project_id>.json` — the pattern for the new live-watch store (§2.8). |
| Clip duration | `backend/app/clip_duration.py` | Existing choices 15/30/60/90/120/180, default 60. |

### 2.2 Capture — live-only rolling buffer (the build)

**The rule: nothing is ever downloaded as a file.** The watcher receives
the live stream in real time and keeps ONLY a short rolling buffer. No
full-stream download, no VOD download, no stored full video, no
replay-from-VOD mode. When the stream ends, the buffer is deleted.

**How it works, step by step:**

1. User pastes a live URL. The server resolves it to a live manifest URL
   with a manifest resolver (yt-dlp `--get-url` — outputs ONLY the
   manifest URL, downloads nothing). **VERIFIED 2026-11-22:** ffmpeg
   8.1.2 cannot read a pasted YouTube watch URL directly (`ffprobe`
   returns "Invalid data found" — a watch page is HTML, not media), so
   the resolver step is required. yt-dlp 2026.10.26 is installed in
   `backend/.venv/bin` (not referenced by any app code today).
   **UNVERIFIED:** whether the installed yt-dlp can currently resolve a
   LIVE manifest without a PoToken failure. YouTube actively breaks
   resolvers (2025–2026 PoToken changes); 8B must prove this against a
   real live stream before anything is promised. If resolution fails,
   Start answers 422 with "Could not open this live stream right now"
   and spends no quota and no credits.
2. ffmpeg reads the live HLS/DASH manifest and writes the incoming
   stream to disk as 10-second segments
   (`-f segment -segment_time 10 -segment_format mpegts`), each indexed
   by stream time. ffmpeg is a READER here, not a downloader: it consumes
   the live feed as it airs and stops when the stream ends.
3. **The rolling buffer: 3 minutes = 18 × 10-second segments.** Every 10
   seconds the watcher deletes any segment older than 180 seconds. At
   any instant the disk holds at most ~3 minutes of the stream
   (~30–60 MB at 1080p) plus the Shorts already cut. The buffer directory
   is wiped when the session ends, stops, or is killed.
4. A cut takes the segments covering its window out of the buffer and
   hands them to `render_clip` as the source (concatenated first, or
   passed as a segment list — decided at build time). The cut is a normal
   Phase 4 render from there.

**Why 3 minutes (and not 1, or 10):**

- Detection needs time: a moment is confirmed only after ~60 s of
  transcript + a 10 s chat window (§2.4), and its cut window runs to
  T+55 s. A 60-second buffer would delete the start of the moment before
  detection even finishes.
- The user needs reaction time: in Manual mode the moment appears in the
  feed ~60 s after it airs; 3 minutes leaves ~2 minutes to tap Cut
  before its footage is deleted.
- 10 minutes would hold ~100–200 MB per watch and keep other people's
  content far longer than "live only" justifies. 3 minutes is the
  smallest window that still lets detection + a human tap finish.
- 10-second segments (not 60): they match the 10 s chat-polling floor,
  keep STT latency low, and make pruning cheap (delete one file per
  10 s). 60-second segments would delay detection by up to a minute.

**What this is NOT:** it is not a download (no file is fetched and kept),
not a recording (nothing survives the session), and not a replay (there is
no VOD to replay from). It IS live reception: the watcher receives stream
data while watching, which is unavoidable — watching is receiving (§4.1).

**Option B (later, own streams only — NOT in v1): RTMP ingest.** The
creator adds ShortSage as a second OBS destination; ShortSage receives a
feed the creator sends it. Compliant and robust, and it removes the
manifest-resolver fragility entirely — but it needs OBS setup and only
works for the creator's own streams, so it is not the v1 path for a
paste-any-link feature. Keep the door open; do not build it now.

**Removed by this revision:** the yt-dlp-download capture route (Option A
in the previous revision — downloading the public live playback as a file)
and the replay-from-recorded-VOD build step (§5.1 old 8B). Neither is part
of this design.

### 2.3 The watcher — a long-lived thread, NOT a queue job

- The queue (`queue.py`) runs max 2 concurrent jobs and is for bounded work
  (a render finishes in minutes). A live watch runs for HOURS. Putting a
  watch in the queue would occupy a worker slot for the whole stream and
  block every other user's renders. So the watcher is a separate daemon
  thread registry (same pattern as `queue._worker`: `threading.Thread(
  target=_watch_loop, daemon=True)`), one thread per active session,
  with a stop flag per session.
- Watcher loop (one session), all server-side:
  1. Every 10 s (never faster than the API's returned
     `pollingIntervalMillis`, and never below a 10 s floor): poll
     `liveChatMessages.list` (5 units/page, §2.5). Append messages to the
     chat log with arrival timestamps. Update the chat-rate window.
  2. Every 60 s: check stream liveness via `videos.list`
     (`liveStreamingDetails.actualEndTime`, 1 unit). If ended → finalise
     (§1.4). If the chat poll 404s (chat disabled / stream gone) → treat
     as ended after one re-check.
  3. Every 10 s: take the newest completed 10 s buffer segment →
     `audio.extract_audio` → `stt.transcribe` (tiny) → append segments
     with absolute stream offsets to the session transcript. Then prune
     the buffer: delete every segment older than 180 s. The buffer never
     holds more than ~3 minutes.
  4. Every 60 s: run moment detection (§2.4) over the newest transcript
     window + chat window.
  5. On a detected moment: create the moment record; in auto-cut mode
     enqueue a `live_cut` job (normal queue, FIFO); in manual mode just
     record it + notify.
- The watcher writes session JSON + append-only JSONL transcript/chat
  logs to disk as it goes, so a crash loses at most the current 10 s
  window — never the whole session. Buffer segments are NOT part of that
  durability promise: they are deleted on prune, and a crash deletes the
  whole buffer with the session marked `interrupted`.
- Concurrency caps (enforced server-side, admin-configurable): 1 active
  watch per user; max 2 concurrent watches platform-wide in v1 — the
  YouTube quota allows barely one 3-hour stream a day (§2.5), so a higher
  cap would only let users burn the quota faster.

### 2.4 Moment detection — chat spike + transcript, never chat alone

Chat alone is gameable (spam, raid, "F" floods) and says nothing about
whether the moment is worth a Short. Every moment needs BOTH signals:

1. **Chat spike.** Chat rate in the last 10 s window vs the rolling
   5-minute median rate. Spike when `rate > 3 × baseline AND rate ≥ 10
   messages / 10 s`. (Thresholds are admin settings, not hard-coded.)
   Chat messages are also filtered before counting: duplicate identical
   messages from one author within 30 s count once; messages from
   accounts the anti-cheat already flagged count zero. The raw counts are
   stored so a spike can be audited later.
2. **Transcript check.** The 90 s of transcript around the spike must pass
   the existing `filter_low_quality()` (the same filter Phase 3/accuracy
   work uses: rejects intros/outros, subscribe asks, sponsor reads, dead
   air, filler, repeats, context-only lines) and the local picker
   (`local_highlights`) must score the window ≥ 45 (the existing score
   floor). If the transcript is thin, the moment is recorded as
   `chat_only` and is NOT auto-cut — the user may still cut it manually,
   with the label visible.
3. **Gemini is NOT in the live loop by default.** Gemini rate-limits after
   ~12 analyses (observed 2026-11-22) and each live call would consume the
   shared budget. The local picker runs every 60 s for free. An admin
   toggle may enable `suggest_highlights_with_fallback` at most once per
   5 minutes per session, and only when the local picker already found a
   candidate — Gemini re-ranks, it never originates a moment live.
4. **De-duplication.** One moment per 60 s of stream time, minimum.
   A second spike inside the window extends the first moment's end time
   instead of creating a new one.
5. **Latency alignment.** YouTube shows viewers the stream 15–60 s after
   the creator does it (Normal latency 15–30 s, up to 60 s; Low 5–10 s;
   Ultra-low 2–5 s). Chat reacts to what viewers SEE, so a chat spike at
   wall-clock T refers to video from T − latency. The session stores a
   `latency_offset_sec` (creator picks their Studio latency mode at Start;
   default Normal = 20 s) and the cut window is shifted back by that
   offset. **UNVERIFIED:** whether the Data API exposes a broadcast's
   latency mode — the spec assumes it does not, and the offset is a
   user-supplied setting. If the API does expose it, read it instead.

Cut window for a moment at stream time T: `[T − 5 s, T + 55 s]` by default
(60 s), clamped to the clip-duration rules, snapped to segment boundaries
with the existing `_snap_to_boundaries()`, and never extending past the
latest captured segment (a cut can only cover video ShortSage already has
on disk — never a future timestamp, never a guess). It is also clamped to
the rolling buffer: a cut can only cover segments still in the ~3-minute
window. A manual cut tapped after its footage has been pruned fails
honestly with "Footage gone — missed live".

### 2.5 Quota — the binding constraint

YouTube Data API v3 default quota (Google's quota calculator, last updated
2026-10-15): **10,000 units/day shared** across all methods except
`search.list` (100 calls/day, own bucket) and `videos.insert` (100
calls/day, own bucket). Quota resets at midnight Pacific Time. More quota
needs a compliance audit, not a payment — Google lists no price for it.

| Call | Cost | Use in Live Watch |
|---|---|---|
| `liveChatMessages.list` (one page) | 5 units | Chat polling — the main cost |
| `liveBroadcasts.list` / `liveStreams.list` | 1 unit | Finding live broadcasts (only if the user picks from their own channel; not used in the paste-a-link flow) |
| `videos.list` | 1 unit | Liveness check + channel ownership check |
| `videos.insert` (upload a Short) | 1 unit, own 100/day bucket | Auto-publish — NOT from the 10,000 |
| `liveChatMessages.insert` (post a message) | 20 units | NOT used — Live Watch never posts to chat |

**The math (verify it yourself before building):**

- Chat poll every 10 s → 360 polls/hour × 5 units = **1,800 units/hour**.
- One 3-hour stream at 10 s polling: 5,400 (chat) + ~180 liveness checks
  + ~10 setup calls ≈ **5,600 units** — more than half the entire daily
  quota. (Independent measurement: the streamtui project reports ~1,800
  units/hour idle and ~5,800 units for a 3-hour live.)
- Daily budget 10,000 units ÷ 5 units per poll = 2,000 polls/day =
  **~5.5 hours of chat polling per day at 10 s intervals**, or ~2.8 hours
  at 5 s intervals. Two 3-hour streams in one day exhaust the quota.
- At 5 s polling the same 3-hour stream costs ~10,800 units — over the
  whole daily quota by itself. **So 10 s is the floor, not 5 s.**
- Uploads are separate but shared across ALL users: 100 Shorts/day for the
  whole app. Auto-publish must be capped (§2.6) or one user's stream
  eats every other user's uploads.

**Quota guard (build it first, in 8A):** `backend/data/live_watch/
quota.json` — a local ledger counting units spent today (per method,
with timestamps). The watcher checks it before every poll; at 9,000
units (90%) it stops polling, marks the session `quota_paused`, and
tells the user honestly. The ledger is a local estimate — Google Cloud
Console is the truth, and the admin page links to it. The ledger resets
at midnight Pacific.

### 2.6 Credits — billed server-side, like everything else

Standing rule (2026-11-22): payments, credits, processing — everything
runs server-side only, never trust the frontend. Live Watch billing:

- **Watch minutes:** 1 credit-minute per minute watched (same unit as
  Phase 6 processing minutes). A hold of 60 minutes is reserved at Start
  (`credits.reserve`); the hold is topped up in 60-minute steps while
  watching; on stop/end the real minutes are committed and the unused
  hold released (`credits.commit` / `release`). If the balance cannot
  cover the next top-up, the watch stops honestly with a notification —
  it never goes negative, never watches for free.
- **Cut clips:** 1 clip from `clips_per_month` per rendered Short, settled
  when the cut succeeds (`_settle_reservation` pattern from
  `render.process_render_job`). A failed cut settles 0 clips.
- **Auto-publish:** no extra ShortSage credit — but capped at 3
  auto-published Shorts per session (admin setting), and hard-stopped
  when the day's `videos.insert` usage reaches 90 of 100 (tracked in the
  same quota ledger). A 4th moment stays a draft with "upload quota full
  today" on it. Auto-publish exists ONLY for the user's own channel;
  other people's streams are drafts-only, always (§1.2).
- **Per-session caps (admin settings):** max watch hours per session
  (default 4), max moments auto-cut per session (default 10), max
  concurrent watches (default 2 platform-wide). All enforced server-side;
  the frontend only displays them.

### 2.7 Feature flag + plan gating

- New beta feature `live_watch`, created by an admin via the existing
  beta admin page — `create_feature("live_watch", enabled=False, ...)`
  with free/paid rollout percents. `user_has_beta_access()` gates every
  Live Watch endpoint. It ships OFF by default and stays off until the
  admin turns it on — per the one-line definition.
- Plan model: add a `live_watch: bool` field to `Plan`
  (`backend/app/plans.py` + `backend/data/plans.json`, default False for
  all four plans; admin enables it per plan). Decided v1: Studio Pro +
  Enterprise only (user's order 2026-11-22 ~23:35 IST).
- Admin page: new `/handrika/live-watch` — active sessions, per-session
  quota used, kill switch per session, the quota ledger, and the settings
  (poll floor, spike thresholds, caps). Kill switch stops a watch
  immediately and settles credits — the same pattern as the
  other admin controls (e.g. maintenance mode).

### 2.8 Data model + API endpoints

New store, following the existing JSON-file pattern (atomic writes,
`backend/data/`):

```
backend/data/live_watch/
  sessions/<session_id>.json     # session record (see below)
  sessions/<session_id>.chat.jsonl      # appended chat messages
  sessions/<session_id>.transcript.jsonl # appended STT segments
  buffer/<session_id>/seg_0000.ts ... # ROLLING buffer: max 18 x 10 s
                                        # segments (~3 min, ~30-60 MB).
                                        # Pruned every 10 s, wiped at
                                        # session end. NEVER a full video.
  quota.json                      # today's quota ledger
```

Session record:

```json
{
  "id": "lw_...",
  "user_email": "...",
  "project_id": "...",
  "video_id": "...",
  "channel_id": "...",
  "channel_title": "...",
  "capture": "live_buffer",
  "buffer_sec": 180,
  "segment_sec": 10,
  "status": "watching | ended | stopped | quota_paused | interrupted",
  "mode": "manual | auto_cut",
  "auto_publish": false,
  "latency_offset_sec": 20,
  "started_at": "2026-..T..Z",
  "ended_at": null,
  "quota_used": 1234,
  "reservation_id": "...",
  "minutes_watched": 47.5,
  "moments": [{"id": "...", "stream_time": 1234.5, "title": "...",
               "reason": "chat x4.2 + score 78", "status": "candidate | cut | dismissed",
               "clip_id": "..."}],
  "auto_published": 0
}
```

Endpoints (all Bearer-gated, beta-gated, server-side checks only):

| Endpoint | What it does |
|---|---|
| `POST /api/live-watch/start` | Body: `{video_id \| live_url, mode, auto_publish, clip_sec}`. 202 → session. 422 stream not live / manifest unresolvable / no YouTube connection / plan gate. 429 quota. 402 credits. |
| `GET /api/live-watch` | My sessions, newest first. |
| `GET /api/live-watch/{id}` | Session + moments + quota used + credits held. |
| `GET /api/live-watch/{id}/stream` | SSE — new moments + status changes (same pattern as `GET /api/jobs/{id}/stream`). |
| `POST /api/live-watch/{id}/stop` | Stop watching, settle credits. |
| `POST /api/live-watch/{id}/moments/{moment_id}/cut` | Cut this moment now (normal render queue). |
| `POST /api/live-watch/{id}/moments/{moment_id}/dismiss` | Dismiss a candidate. |
| `GET /api/admin/live-watch` | All sessions, quota ledger, settings. |
| `POST /api/admin/live-watch/{id}/stop` | Admin kill switch. |
| `GET/PATCH /api/admin/live-watch/settings` | Poll floor, spike thresholds, caps. |

New job kind: `live_cut`, routed in `uploads.process_job` next to
`analyze`/`render`/`trim`/`combine`, calling `render.process_render_job`
with the captured segment as source. Cut clips are normal clip records
(`render.list_clips`), so preview/trim/reorder/download/publish all work
with zero extra frontend work.

---

## 3. Quota / cost analysis — what breaks first

Ranked by what hits the wall first at the default quota:

1. **YouTube chat quota (first wall).** ~5.5 hours of polling per day,
   total, across all users. One 3-hour stream eats 56% of it. This — not
   CPU, not money — is the reason v1 caps concurrent watches at 2 and
   why the quota ledger + 90% stop are built in 8A, before any cutting.
2. **Upload bucket (second wall).** 100 Shorts/day for the whole app.
   Auto-publish without a cap would let one stream take all 100. The
   3-per-session cap + 90/day stop exist for this.
3. **CPU (third wall).** One watch costs: ffmpeg live reader + manifest
   resolution (negligible) + STT tiny on 10 s chunks (must be measured —
   **UNVERIFIED** whether tiny transcribes faster than real-time on the
   launch-sized box (2 vCPU — Hostinger KVM 2 Mumbai per the 2026-11-22
   hosting correction in MEMORY.md); the live test in §5 measures it) +
   one render per cut (same cost as a normal Phase 4 render). Two
   concurrent watches + two renders is the most a 2-vCPU box should run;
   the queue's max-2 rule already enforces the render half. Disk is NOT
   a wall any more: the rolling buffer is ~30–60 MB per watch, deleted
   on prune — there is no VOD storage cost in this design.
4. **Gemini budget (fourth wall).** Only if enabled for live re-ranking
   (§2.4) — capped at one call per 5 minutes per session, and it never
   originates moments. Default: off.
5. **Money.** The YouTube Data API default quota is free; more quota
   needs a compliance audit, not a payment. So the cost of Live Watch is
   server CPU + the creator's time, not API fees — until a quota extension
   is granted (weeks, audit required).

**When to apply for a quota extension:** after 8A+8B prove the quota math
on real live watches. The application needs real numbers — hours
watched per day × poll rate — and this spec provides them (§2.5). Ask for
50,000–100,000 units/day with that math attached; do not ask for millions
with no justification.

---

## 4. Risks and honest limits

### 4.1 YouTube Terms of Service — the biggest risk in this phase

- YouTube's Terms of Service bar accessing, reproducing, downloading or
  otherwise using any part of the Service or any Content unless the Service
  expressly authorises it or YouTube gives prior written permission. A
  converter site, yt-dlp, or screen recording of someone else's video is
  not something the Service itself offers, so using one on third-party
  content needs YouTube's prior written permission. (YouTube ToS, checked
  Nov 2026; see sources.)
- Downloading your own uploads is the generally-fine case (YouTube Studio
  / Takeout); downloading other people's videos breaches the ToS and may
  infringe copyright depending on jurisdiction. Breaking the ToS is a
  contract issue, not a criminal one, in most jurisdictions — the realistic
  consequence is account action from Google, not a courtroom.
- Consequences for ShortSage if it ships the wrong design: the Google
  Cloud project's API access can be revoked, the owner's YouTube
  connection can be actioned, and the app's OAuth client (the "ShortSage"
  Desktop app already created for uploads) is the asset at risk. That
  client is also what normal Shorts uploads depend on — a Live Watch ToS
  violation could break Phase 4 publishing for everyone.
- **What the live-only design changes about this risk:** it LOWERS the
  exposure but does NOT remove it. Lower, because nothing is downloaded
  as a file, nothing is stored, nothing is redistributed in full, and a
  clip is only ever a short excerpt the user reviews as a draft first.
  Not removed, because the watcher still receives live stream data
  outside YouTube's player (watching IS receiving), and the manifest
  resolver (yt-dlp) is the same class of tool YouTube actively breaks
  with PoToken changes — if resolution stops working, live capture stops
  with it, with no warning. Say both halves plainly; do not claim the
  no-download design is compliant.
- **Mitigations built into this spec:** live-only capture (rolling
  buffer, ~3 min, nothing kept); drafts-only for other people's streams
  (no auto-publish of others' content); separate Google Cloud project
  for Live Watch, so an enforcement action against Live Watch cannot
  take down normal Shorts uploads (user's safeguard decision 2026-11-22);
  per-user caps; admin kill switch; quota ledger as an audit trail; an
  in-app warning + per-session acknowledgement that re-uploading others'
  content can draw copyright reports.
- **UNVERIFIED:** whether resolving a live manifest with yt-dlp
  `--get-url` (no file downloaded) is treated by YouTube/Google any
  differently from downloading — the spec assumes it is NOT treated
  differently (same access, same tool class) until proven otherwise, and
  the separate-project safeguard exists precisely because of that
  assumption. 8B must prove live resolution works before anything is
  promised.

### 4.2 Chat spam and gaming

- Chat spikes can be manufactured (spam bots, raids, "F" floods). The
  transcript check (§2.4) is the guard: a spike with no substantive
  speech never auto-cuts. Duplicate-message collapsing + anti-cheat
  flag filtering are in the counting path, and every spike's raw counts
  are stored for audit. A moment's reason always shows both signals so
  the user can see when chat alone fired.

### 4.3 Latency and missed moments

- YouTube live latency: Normal 15–30 s (up to 60 s), Low 5–10 s,
  Ultra-low 2–5 s. A "live" cut is therefore always 15–60 s behind real
  life on a Normal-latency stream. The cut window is shifted by the
  latency offset (§2.4), but the offset is a setting, not a measurement —
  if the creator picks the wrong mode, cuts land a few seconds off. The
  trim editor (Phase 5) is the fix: every live cut can be re-trimmed
  after the fact.
- Moments can be missed: a great 20-second moment with quiet chat and a
  local-picker score of 44 (floor 45) is not detected. That is by design —
  a missed moment is better than a false Short. In the live-only design a
  missed moment is gone for good: there is no recording to go back to,
  and no Phase 3 re-analysis of a VOD can recover it, because no VOD was
  ever stored. The transcript + chat log are kept, so the user can still
  SEE what was said — they just cannot cut video for it afterwards.

### 4.4 Telugu and non-English streams

- Known from Phase 3 work: faster-whisper tiny transcribes real Telugu
  in Roman letters; Gemini picks sensible highlights from it; Telugu-script
  captions are still not possible locally. Live Telugu detection works
  the same way (Roman-letter transcript → local picker), with the same
  limits. Do not promise Telugu-script live captions.

### 4.5 Restarts, disconnects, and the "live" promise

- A server restart kills active watches in v1 (watcher threads are
  in-process; the session is marked `interrupted` and credits settled).
  Auto-resume after restart is v2 work (needs the Phase 7 Redis queue
  and a re-attach path for the live reader).
- If the live feed stops arriving (manifest unresolvable, ffmpeg reader
  errors, or the stream ends without YouTube reporting it yet), the
  watcher waits 120 s, then marks the session `interrupted` (or `ended`
  if YouTube also reports the broadcast complete). The buffer is deleted
  with the session.
- If YouTube's API 403s mid-watch (quota exhausted), polling stops
  immediately — the watcher never retries in a loop (that would burn
  quota on failed calls; every request costs at least 1 unit, including
  failed ones).

### 4.6 What this phase will NOT build

- No fake "live" detection: no simulated chat, no invented moments, no
  fake viewer counts, no pre-filled moments feed.
- No downloading videos, ever — no full-stream download, no VOD
  download, no stored full video, no replay-from-VOD mode. The rolling
  buffer is the only video on disk, and it is wiped at session end.
- No posting to live chat, no chat moderation actions (no
  `liveChatMessages.insert` — 20 units a message — and no bans: 200 units).
- No Twitch, Facebook Live, or Instagram Live in v1 — YouTube only.
  (The watcher is written so a second platform is a new poller module,
  not a rewrite — but it is not built now.)
- No 24/7 always-on watching. A watch is a bounded session with caps;
  the app never watches anything the user did not explicitly start.
- No auto-publish without the user's explicit per-session opt-in, and
  never to anyone else's channel. No auto-publish of other people's
  streams at all — drafts only. (Auto-publish opt-in exists only for the
  user's own channel, capped at 3.)

---

## 5. Build phases (smallest shippable first) + test plan

### 5.1 Build phases

**8A — Watch-only (API only, no video).** Session start/stop, live check
(`videos.list` → `liveStreamingDetails`), chat polling at the 10 s floor,
quota ledger + 90% stop, chat-spike detection (chat-only moments,
labelled "chat buzz"), moments feed + SSE, notifications, admin page +
kill switch, beta flag OFF. No capture, no cutting, no publishing.
*Proves: auth, quota math, detection thresholds on real chat.*

**8B — Live rolling-buffer cutter (the real feature).** Manifest
resolution + ffmpeg live reader + 10 s segment buffer with 180 s pruning,
incremental STT on each new segment, live local-picker detection,
`live_cut` queue jobs reading from the buffer, manual + auto-cut modes,
stream-end finalisation with immediate buffer wipe. Proved against a REAL
live stream (any public live stream — read live only, nothing downloaded).
*Proves: a Short cut while the stream is still live, from the buffer,
with nothing stored.*

**8B build note (built + verified 2026-11-23).** Implementation:
`backend/app/live_watch_capture.py` (manifest resolution, `RollingBuffer`,
`LiveReader`, `capture_tick`, `enqueue_live_cut`, `process_live_cut_job`),
`live_watch.py` (real `cut_moment` endpoint, auto-cut, `_merge_moments` +
locked `save_session`, capture fields), `uploads.py` (`live_cut` job kind),
`render.py` (one-line `DATA_DIR` fix), dashboard + admin live-watch pages
(cut state, Cut Short button, 15 s preview). Full suite
`backend/tests/test_live_watch.py`: **127 passed, 0 failed** (8A 80 + 8B
47, incl. #10 real cut render, #16 STT speed, #17 buffer prune, #18
nothing downloaded). Live proof `backend/tests/live_watch_live_proof.py`
run 4: **PROVED** against Solara Lo-Fi Radio (24/7 live): manifest
resolved in ~7 s, reader + buffer + STT ran 132 s wall, one real Short
cut (1080×1920, 25.03 s, audio, watermark, empty SRT — music stream, no
speech), buffer wiped, 0 files stored, 0 YouTube Data API units. Run 1
against a live WION news stream proved the same pipeline on real speech
(real SRT captions, 720×1280 — the source itself is 720p, so 720×1280 is
the correct output under the real-4K rule, not a failure). Read-only
probe (2026-11-23): `yt-dlp --get-url` resolves a live manifest (2 HLS
URLs) with NO PoToken failure; the plain command fails only on this VM's
MITM egress proxy (`SSL: CERTIFICATE_VERIFY_FAILED`) — the code retries
once with `--no-check-certificates` only when
`LIVE_WATCH_YTDLP_INSECURE_TLS=1` is set. STT (faster-whisper tiny, this
dev box): ~2.7–3.2 s per 10 s chunk warm (~0.3× real-time; first chunk
~10.6 s incl. one-time model load) — faster than real-time, chunking
unchanged. Two honest limits measured on this VM: (a) the reader captured
only ~70 s of footage in 132 s wall (run 4) — the VM's egress proxy
intermittently times out reading `manifest.googlevideo.com` (proven:
`Read timed out` on yt-dlp's m3u8 fetch; a WION proof run stalled the
same way at ~40 s and cut honestly failed `FootageGoneError`). The
product handles partial capture correctly (clamped windows, correct
renders); on a healthy network path the reader should capture ~100% of
wall time — re-verify at deploy. (b) The transcript lives in the
transcript JSONL file only; `session["transcript"]` is never populated.
Known gap (for the storage-fix track): `live_cut` does NOT check the
storage quota — spec §2.6 requires credit settling only, which is done
(1 clip on success, 0 on failure).

**8C — Auto-publish + rollout.** `upload_video_as_user` auto-publish
(own-channel streams only, 3-per-session cap + 90/day stop; drafts-only
for everyone else's streams, unchanged), plan gating (Studio Pro +
Enterprise — decided), beta rollout percents, quota-extension application
with the real numbers from 8A–8B, Phase 8 video (per the standing
phase-video rule: ~2-minute video of the whole app with BEFORE/AFTER,
showing the admin panel).

**8C build note (built + verified 2026-11-23).** Implementation:
`live_watch.py` (`resolve_auto_publish`, `upload_short`,
`try_auto_publish_cut`, `record_videos_insert` /
`videos_insert_used`, Start-time own-channel check via new
`channels_mine()` in `live_watch_youtube.py`); `live_watch_capture.py`
(`live_cut` job records `auto_cut`, storage gate + auto-publish call
in `process_live_cut_job`); dashboard page (auto-publish checkbox
only in Auto-cut mode, session auto-publish state, "Published to
YouTube" link per moment). Rules as built: auto-publish ONLY for
auto-cut moments on the user's own channel (verified at Start with
`channels.list(mine=true)`, 1 unit); a non-own stream forces
`auto_publish` off with an honest note, never a 422; manual cuts
never auto-publish (the opt-in is for auto-cut mode only — decided
in 8C, the task text ties auto-publish to auto-cut moments); uploads
are private by default; cap 3 per session + hard stop at 90
`videos.insert`/day (own 100/day bucket, tracked in the same
`quota.json` ledger but NEVER added to the shared 10,000-unit total);
a 4th moment stays a draft with the cap note, a moment past 90/day
stays a draft with "upload quota full today"; auto-publish costs no
extra ShortSage credit; a failed upload never un-cuts the Short.
Storage gap from 8B CLOSED: `live_cut` now calls the clean helper
`storage_usage.check_render_allowed(email, plan_slug)` — the same
helper `render.py`/`combine.py` use — BEFORE rendering; over quota
fails honestly with "Storage full", 0 clips settled, no partial clip
(verified by a unit check that shrinks Studio Pro to 0 GB in the
temp plans copy). Note: `storage.py` itself has NO quota helper (it
is only the storage-backend abstraction); enforcement lives in
`storage_usage.py`. Two real concurrency bugs caught by test #14
and fixed: (1) `save_session` now max-merges the monotonic
`auto_published` / `auto_cut_count` counters — a stale in-memory
session was resetting the counter to 0 and publishing 4 times
instead of 3; (2) `_merge_moments` now lets a failed cut's
cutting→candidate reset (with `cut_error`) win over "cutting" — the
rank merge was keeping a storage-full cut stuck at "cutting"
forever. Full suite `backend/tests/test_live_watch.py`: **173 passed,
0 failed** (127 existing + 46 new 8C checks, incl. #14 cap/90-day/
forcing/storage, dismiss-of-uncut 200, free/paid rollout, and an
API end-to-end auto-cut→stub-upload). Regressions (one at a time):
test_phase4 106 passed / 2 failed (pre-existing: `caption-pro-fr`
"Unknown caption language: fr" and `wm-starter-chain` empty —
untouched caption/watermark modules, live data mtimes pre-date 8C);
test_phase6 222 passed / 0 failed (61 test-run notification rows
cleaned out of the live notifications file afterwards, all verified
test audiences); test_notifications (the beta suite) 107 passed /
9 failed (pre-existing, one root cause: SMTP is not configured in
this environment while the suite expects host+user set with a wrong
password — its own comments say so; every beta rollout check in it
passed). Beta rollout verified end-to-end for live_watch (feature
created paid 100% / free 0% → paid user passes, free user 403s).
The reader auto-restart idea from 8B is a product decision — NOT
built. The Phase 8 video is PLANNED only
(`docs/video/phase8-video-plan.md` — shot list + narration); the
recording itself needs a parent-side browser task after the dev
servers restart.

**Quota-extension numbers (measured, 8A/8B — for the user's Google
application; the application itself is the USER's job, not the
agent's):** chat polling 1,800 units/hour at the 10 s floor;
~5,600 units per 3-hour stream (5,400 chat + ~180 liveness +
~10 setup); daily budget 10,000 units ≈ 5.5 hours of polling/day
across ALL users; uploads are a separate bucket — 100 Shorts/day
for the whole app, auto-publish hard-stops at 90. Ask for
50,000–100,000 units/day with this math attached (spec §3); more
quota needs a compliance audit, not a payment, and takes weeks.

**Replay testing (not a build phase):** if a replay harness is needed, it
uses SYNTHETIC fixtures only — a locally generated video file (ffmpeg
`testsrc`/`sine`, made on this machine) + a recorded chat fixture
(JSON of real chat messages with timestamps, captured once through the
8A poller). It NEVER uses a downloaded YouTube video or VOD. The old
8B replay-from-recorded-VOD step was removed by the live-only revision
because it required downloading.

### 5.2 Test plan — what a green suite must prove

New suite `backend/tests/test_live_watch.py`, run on its own server
(like every suite — own port, Supabase blanked, ADMIN_TOKEN=test123),
plus a synthetic-feed harness in `backend/tests/live_watch_synth.py`
(locally generated video + recorded chat fixture). The 8B live-buffer
proof runs against a real live stream (read live only — nothing
downloaded).

| # | What the suite must prove | How |
|---|---|---|
| 1 | Any live stream accepted (no channel check) | Start with a fixture `video_id` whose `channelId` ≠ connected channel → 202, session created; a non-live `video_id` → 422, no session, no quota spent |
| 2 | Beta gate blocks when OFF | Flag off → 403 on every endpoint; flag on + rollout 0% → 403; rollout 100% → 200 |
| 3 | Quota math is exact | Synthetic 30-min fixture at 10 s polling → ledger counts exactly 180 polls × 5 + setup calls; no more, no less |
| 4 | 90% stop works | Ledger pre-seeded at 8,999 units → next poll is refused, session `quota_paused`, honest message |
| 5 | Spike detector fires on a real burst, not on noise | Fixture chat: a 40-msg/10 s burst over a 3-msg baseline fires once; a flat 3-msg chat fires zero times; a duplicate-spam flood (same text, one author) fires zero times |
| 6 | Transcript gate blocks thin moments | Spike + filler-only transcript → moment recorded as `chat_only`, NOT auto-cut |
| 7 | No fake moments | Zero chat + flat transcript for 10 synthetic minutes → zero moments, empty feed |
| 8 | De-duplication | Two spikes 30 s apart → one moment, extended end time |
| 9 | Latency offset applied | Fixture with latency 20 s → cut window is `[T-25, T+35]`, not `[T-5, T+55]` |
| 10 | Cut renders are real | Buffer moment → `live_cut` job reading from the rolling buffer → valid 1080×1920 MP4 + SRT, captions burned in, watermark present, duration = cut ±0.6 s |
| 11 | Credits settle exactly | Start (60-min hold) → watch 47.5 min → 2 cuts → stop: committed 47.5 min + 2 clips, hold released, ledger audit row matches |
| 12 | Out-of-credits stops the watch | Balance 5 min → watch stops at ~5 min with notification, clips kept, no negative balance |
| 13 | Stream-end finalisation runs | Fixture ends → final pass adds the last moment, session `ended`, end notification sent |
| 14 | Auto-publish caps hold | 4 moments + auto-publish on → exactly 3 uploads attempted, 4th stays draft; upload counter at 90 → 0 attempts |
| 15 | Restart interrupts honestly | Kill the watcher thread mid-watch → session `interrupted`, buffer deleted, credits settled for minutes watched |
| 16 | STT speed is measured, not assumed | Live test measures tiny-model transcription time per 10 s chunk on the dev box and records it; if slower than real-time, the spec's 10 s chunking is re-opened |
| 17 | Rolling buffer prunes | Watch a 10-minute synthetic live feed → at every instant the buffer holds ≤ 18 segments (≤ ~3 min); segments older than 180 s are gone |
| 18 | Nothing is ever downloaded | After a full synthetic watch + session end: no file in the session directory is a full video (largest file ≤ one 10 s segment before wipe; buffer dir empty after end); no VOD file exists anywhere under `backend/data/live_watch/` |

Regression: `test_phase4` (render), `test_phase6` (credits),
`test_notifications`, `test_beta` (whichever the beta suite is called)
re-run after the new code lands — one suite at a time, per the standing
rule (suites writing the live `backend/data` dir never run in parallel).

---

## 6. What is needed from the user

1. **Streams: DECIDED 2026-11-22 ~23:35 IST — any stream.** The user
   ordered: paste any live link, watch the whole stream, cut highlights,
   read that stream's live chat. No channel-ownership check in v1.
2. **Capture: DECIDED 2026-11-22 ~23:36 IST — live only, no downloads.**
   The OBS-second-destination question is MOOT for other people's
   streams (no OBS needed — paste a link and watch). RTMP ingest stays
   a possible later option for own streams only.
3. **Plans: DECIDED 2026-11-22 ~23:35 IST — higher plans only**
   (user's words: "Higher plan get this feature not all"): Studio Pro +
   Enterprise.
4. **Approve-first or auto-publish?** DECIDED for other people's
   streams: drafts only, always — auto-publish is not offered. For the
   user's OWN channel, auto-publish stays opt-in per stream, capped at
   3. The remaining question is only whether to build at all — the user
   was asked to confirm with the safeguards in §4.1.
5. **Quota extension:** after 8A/8B prove the numbers, do you want me to
   apply to Google for a quota increase (compliance audit, takes weeks)?
   It is the only way past ~5.5 hours of watching a day.
6. **Max watch length:** spec caps a session at 4 hours. Your longest
   streams — is 4 hours enough, or do you need longer?

### Deploy note — Live Watch credentials (added with 8A)

Live Watch YouTube calls go through `backend/app/live_watch_youtube.py`
only, never through `youtube_publish.py`. At deploy time set ONE of:

- `LIVE_WATCH_GOOGLE_API_KEY` — an API key from the **separate** Live
  Watch Google Cloud project (Data API calls only), or
- `LIVE_WATCH_YOUTUBE_CLIENT_JSON` — that project's OAuth client file
  (`{"client_id": ..., "client_secret": ...}`), used with each user's
  per-user refresh token from `connections.get_youtube_tokens()`.

If neither is set, Live Watch falls back to the user's per-user OAuth
token with the app's main stored OAuth client and logs a clear warning
that it is running on the main project's credentials. That fallback
exists so 8A can be tested without a second project; it is NOT the
deploy configuration — the separate project is the user's job at
deploy time, and no account, project, or OAuth client is created by
this code. The beta feature `live_watch` is created by an admin via
the existing beta admin page (`create_feature("live_watch",
enabled=False, ...)`); it is never auto-created at import, and ships
OFF. Plans gate it: `live_watch: true` on Studio Pro + Enterprise
only (`backend/data/plans.json`, editable via PATCH
`/api/admin/plans/{slug}`).

---

## Sources

- YouTube Data API quota calculator (Google for Developers, last updated
  2026-10-15): default 10,000 units/day shared; `search.list` 100/day and
  `videos.insert` 100/day in separate buckets; `liveChatMessages.list` 5
  units; `liveBroadcasts`/`liveStreams` list 1 unit.
  https://developers.google.com/youtube/data/determine_quota_cost
- Independent quota guides (Nov 2026) confirming the June 2026 bucket
  change and the 5-unit chat cost:
  https://www.socialfetch.dev/blog/youtube-data-api-quota-limits,
  https://ix-xs.github.io/youtube.api/basics/quota/
- streamtui (measured): ~1,800 units/hour idle live, ~5,800 units for a
  3-hour live; quota warning at 90%.
  https://forge.baptistebca.com/baptistebca/streamtui
- YouTube Terms of Service (checked Nov 2026): downloading/reproducing
  content only via YouTube-provided features or prior written permission;
  own uploads downloadable via Studio/Takeout; yt-dlp on third-party
  content needs permission. Summarised in:
  https://tech-insider.org/download-youtube-videos-safely-301000-monthly-searches-2026/
  and https://softsnoop.com/blog/how-to-download-youtube-videos/
- YouTube live latency modes: Normal 15–30 s (up to 60 s), Low 5–10 s,
  Ultra-low 2–5 s.
  https://digitash.com/google/youtube/configure-ultra-low-latency-dvr-stream-keys-youtube-studio/
- YouTube Shorts rules (since 15 Oct 2024): square or vertical video up
  to 3 minutes is a Short; 1080×1920 recommended; over 1 minute with an
  active Content ID claim is blocked globally.
  https://www.hubstudio.ai/resources/insights/youtube-shorts-specs
- Capture verification (2026-11-22, this machine): ffmpeg 8.1.2 installed
  (`/usr/bin/ffmpeg`); `ffprobe https://youtu.be/Rj_vssRaZlQ` →
  "Invalid data found when processing input" — ffmpeg cannot read a
  YouTube watch URL directly. yt-dlp 2026.10.26 installed in
  `backend/.venv/bin` (not referenced by any app code); whether it can
  currently resolve a LIVE manifest without a PoToken failure is
  UNVERIFIED.
- Installed code (read 2026-11-22): `backend/app/stt.py`,
  `ai_providers.py`, `render.py` (`render_clip`, `process_render_job`),
  `queue.py` (`MAX_CONCURRENT_JOBS = 2`), `credits.py` (reserve/commit/
  release), `beta.py` (`user_has_beta_access`), `notifications.py`,
  `youtube_publish.py` (`SCOPES = [youtube.upload, youtube.readonly]`,
  `upload_video_as_user`), `connections.py` (per-user tokens),
  `analysis.py` (JSON store pattern), `docs/ARCHITECTURE.md` §H (P8
  one-liner) and §F (7-day retention default).
