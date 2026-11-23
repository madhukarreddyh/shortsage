# ShortSage — Architecture Plan

Brand: **ShortSage** — "Turn one long video into a wave of viral Shorts."
Tagline: Turn Long Videos Into Viral Shorts.

## A. Architecture plan
Frontend (Next.js 14, React, TypeScript, Tailwind, shadcn/ui) — independent deploy (Vercel).
Backend API (Python FastAPI, Pydantic) — independent deploy (Railway / Render / VPS).
Worker (Python, FFmpeg, faster-whisper, Gemini) — independent deploy, Docker, CPU-only.
DB: PostgreSQL via Supabase (Auth + DB + RLS). Local dev: SQLite fallback / Postgres in Docker.
Storage: Cloudflare R2 (S3-compatible, private buckets, signed URLs, multipart).
Queue: Redis + RQ / Celery-compatible abstraction. Job table is source of truth.
Cache / rate-limit: Redis. Security: Cloudflare WAF + Turnstile, rate limits, signed URLs.
Payments: Gateway abstraction — Razorpay, Cashfree, Paytm, PayU, Stripe (intl). Each gateway enable/disable in admin. Webhooks verified server-side. No paid feature unlocked from frontend state.
Plans: admin-configurable store `backend/data/plans.json` (GET/PATCH /api/admin/plans, X-Admin-Token). Public pricing reads the same store. Clip cap: max 20 highlights per video (Starter 3, Creator 5, Studio Pro 10, Enterprise 20), enforced server-side (422). Export quality is a plan MAX: Starter 720p, Creator 1080p, Studio Pro/Enterprise up to 4K (2160x3840) — render at source resolution when lower, never upscale beyond source.
Storage: retention_days nullable (null = Permanent). Starter 7d fixed; Creator 7/14/30d; Studio Pro 30/60/90d or Permanent; Enterprise Permanent by default. User picks per project (PATCH /api/projects/{id}/retention); nightly cleanup deletes only expired non-permanent objects; user can delete a project/account anytime.
Email: verification via SMTP (smtplib), HMAC-signed 24h single-use token, admin-editable host/port/from (password env-only, never echoed).
AI: Provider abstraction — `AIProvider` interface. Gemini (default, user Google account), OpenAI-compatible, custom provider (base URL + key + model). Never expose keys in frontend.
> NOTE (admin-only): the provider name "Gemini" above is admin/developer configuration only — it must never appear in any user-facing place (site pages, dashboard, emails, API responses, SEO text). Users see only generic wording such as "ShortSage AI" / "AI highlights".
STT: Provider abstraction — `TranscriptionProvider`. Default: faster-whisper (self-hosted, CPU, models small/medium, free). Optional: Google Cloud STT V1 with admin monthly free-quota cap + auto-fallback to faster-whisper. Hosted provider only when enabled.
Feature rollout / auto-update: `feature_flags` + `app_versions` tables. Admin sets rollout % / beta users / plan gate. Frontend fetches flags. GitHub release → version check endpoint → deploy → health check → auto-rollback to previous version on failure.
Admin: hidden path `/handrika` (not /admin), server-side role check, 2FA-ready, IP allowlist option, audit log. **Separate admin login (2026-11-22):** `/handrika/login` (email + password, `POST /api/admin/login` → 24h HMAC session token; `backend/app/admin_auth.py`, hash-only credential in gitignored `backend/data/admin_credentials.json`); `require_admin` accepts the session token or the raw ADMIN_TOKEN; 5 wrong tries lock the email 10 min. **Test-suite lesson:** a suite that deliberately makes ~10 failed admin attempts trips the emergency auto-lockdown (admin-login burst) — disable that trigger for the run and restore it after; never leave the app locked.

Flow: Browser → Next.js → FastAPI → Postgres (job) → Redis queue → Worker (FFprobe → audio → STT → Gemini → clip select → FFmpeg 1080x1920 → subtitles → validate → R2) → Postgres status → Frontend poll.

## B. Folder structure
```
shortsage/
  frontend/  # Next.js App Router, src/app/(public|auth|dashboard|handrika)
  backend/   # FastAPI app/, api/, core/, services/, models/
  worker/    # worker.py, transcribe.py, ai.py, render.py
  db/migrations/  # SQL migrations, schema.sql
  docs/      # ARCHITECTURE, PRICING, SEO, DEPLOYMENT, SECURITY
  docker-compose.yml
  .env.example
```

## C. Database schema (core tables)
profiles(id uuid PK, email, name, plan_id, credits, storage_used_bytes, language, country (set once at signup, locked — only admin can change, audit-logged), currency INR for IN else USD, created_at, deleted_at)
plans(id, slug, name, price_inr, price_usd, minutes_monthly, clips_per_video, max_duration_min, max_file_mb, storage_gb, retention_days, quality, watermark, translation, seats)
subscriptions(id, user_id FK, plan_id FK, gateway, gateway_sub_id, status, current_period_end, country)
projects(id uuid PK, user_id FK, name, original_filename, storage_path, duration_sec, status, created_at, retention_days nullable, expires_at nullable)
source_files(id, project_id FK, r2_key, size_bytes, mime, expires_at)
processing_jobs(id uuid PK, project_id FK, user_id FK, stage, progress, error, attempts, created_at)
transcripts(id, project_id FK, language, text, segments jsonb)
clip_candidates(id, project_id FK, start_sec, end_sec, title, reason, hook_score, context_score, engagement_score)
generated_clips(id, project_id FK, candidate_id FK, r2_key, duration_sec, width, height, ratio default '9:16', srt_key, status)
subtitle_tracks(id, clip_id FK, language, srt_key, style jsonb)
caption_languages(code PK, name, native_name, direction ltr/rtl, font_family, font_file, is_active, is_default, supports_transcription, supports_translation) — admin-editable store backend/data/caption_languages.json (tracked config, like plans.json); caption tracks (user content) in backend/data/caption_tracks.json locally, Postgres subtitle_tracks in production.
usage_records(id, user_id FK, kind, amount, job_id, created_at)
credit_balances / credit_transactions, payments(id, gateway, gateway_payment_id, amount_inr/usd, currency, status)
admin_settings(key PK, value jsonb), feature_flags(key PK, enabled, rollout_pct, beta_users jsonb), app_versions(version, channel, rollout_pct, is_current)
announcements, audit_logs, notifications
referrals(id, referrer_id FK, referee_id FK, code, status pending_verification/rewarded, upgrade_bonus_paid, created_at, rewarded_at)
referral_settings(singleton: max_referrals_per_user, referrer_reward_minutes/credits, referee_reward_minutes/credits, upgrade_bonus_credits)
device_bindings(device_id PK, user_id FK unique, user_agent_hash, bound_at); device_unbind_requests(id, user_id FK, device_id, reason, status, created_at)
Local dev mirrors these in backend/data/referrals.json + devices.json + device_audit.log (gitignored user data; plans.json stays tracked).
Indexes on user_id, project_id, status, created_at. RLS: user can only see own rows. Admin bypass via service role only.

## D. API endpoints
POST /api/auth/register, /login, /google, /logout, /forgot, /reset, /delete-account
GET /api/user/me, /usage, /credits
POST /api/projects, GET /api/projects, GET /api/projects/{id}, PATCH, DELETE
POST /api/upload/initiate, /complete
POST /api/projects/{id}/analyze, GET /api/jobs/{id}, POST /api/jobs/{id}/cancel
GET /api/projects/{id}/clips, PATCH /api/clips/{id}, POST /api/clips/{id}/render, GET /api/clips/{id}/download, DELETE /api/clips/{id}
POST /api/jobs (demo job), GET /api/jobs/{id}/progress, GET /api/jobs/{id}/stream (SSE live updates), POST /api/jobs/{id}/advance (demo jobs only), POST /api/jobs/{id}/report (worker stage reports — the only way a real job's percent moves), POST /api/jobs/{id}/cancel
GET /api/admin/users, /jobs, POST /api/admin/jobs/{id}/retry, /gateways, /providers, /flags, /versions
GET /api/user/country, POST /api/user/country (set once — second call 403), PATCH /api/user/country (always 403, locked), POST /api/admin/users/{id}/country (admin only, audit-logged), GET /api/geo/country (IP country from Cloudflare)
GET /api/captions/languages (public, enabled only), GET/POST /api/admin/captions/languages, PATCH/DELETE /api/admin/captions/languages/{code} (X-Admin-Token; core en/te/hi never deletable; default cannot be disabled/deleted), POST /api/clips/{id}/captions {language, text} (422 unless language enabled), GET /api/clips/{id}/captions
GET /api/ratios (public, enabled only), GET/PATCH /api/admin/ratios/{id} (X-Admin-Token; enable/disable, change min_plan, move the default — the default cannot be disabled), POST /api/clips/{id}/ratio {ratio, plan_slug} (422 for unknown / disabled / plan-locked ratios), GET /api/clips/{id}/ratio (chosen ratio, or the 9:16 default). Default video ratio is 9:16 (Shorts / Reels, 1080x1920); 16:9 (1920x1080, YouTube) and 1:1 (1080x1080, Feed) need Creator+, 4:5 (1080x1350) needs Studio Pro+. Render: centre-crop to the target aspect + scale down, never upscale beyond source (`build_ffmpeg_ratio_filter()` in backend/app/ratios.py; real FFmpeg rendering is Phase 4).
GET /api/admin/plans, PATCH /api/admin/plans/{slug}, GET/PATCH /api/admin/smtp (X-Admin-Token)
GET /api/admin/rate-limits, PATCH /api/admin/rate-limits, POST /api/admin/rate-limits/reset (X-Admin-Token; whole-API rate limits — login 5/5min + 5-min lock, register 3/10min, forgot-password 3/hour, verify-reset-code 5 + 10-min lock, verify-email resend 3/hour, password-strength 30/min, upload 5/hour, admin 30/min, general per plan Starter 60 / Creator 120 / Studio Pro 300 / Enterprise 1000 per minute; over the limit -> 429 + Retry-After. See "Rate limits" below.)
GET /api/maintenance/status (public, never blocked), GET/PATCH /api/admin/maintenance, POST /api/admin/maintenance/begin-update|end-update (X-Admin-Token; maintenance mode — while ON, public API routes answer 503 except /api/health, /api/version, /api/maintenance/status and /api/admin/*; admin token bypasses; enabling always arms a 30-minute safety auto-disable. See "Maintenance mode" below.)
GET /api/watermark/settings (?plan_slug=), GET/PATCH /api/admin/watermark (X-Admin-Token; text + logo separately enable/disable-able), POST/GET /api/admin/clips/{clip_id}/forensic (X-Admin-Token; invisible per-user/per-clip code, stored per clip; LSB embedding is Phase 4). Plan field `watermark`: Starter + Creator true (forced ON), Studio Pro + Enterprise false (OFF).
POST /api/auth/send-verification, GET /api/auth/verify-email?token=... (pays any pending referral reward + marks the device binding verified)
POST /api/projects, PATCH /api/projects/{id}/retention, DELETE /api/projects/{id}, POST /api/clips/validate
GET /api/referrals/me, POST /api/referrals/apply, GET/PATCH /api/admin/referrals, POST /api/admin/referrals/disable|enable, POST /api/admin/referrals/upgrade-bonus
POST /api/devices/check, GET /api/devices/me, POST /api/devices/request-unbind, GET /api/admin/devices, POST /api/admin/devices/{user_id}/unbind
Identity is the Supabase JWT (Bearer token, verified server-side
via GET /auth/v1/user). The X-User-Email header is a local-dev fallback
ONLY when no Supabase keys are configured, and its use is logged. Device id is a random UUID from localStorage (shortsage-device-id), sent as X-Device-Id.
GET /api/health, /api/version
All auth via Supabase JWT, ownership checked server-side, rate-limited.

## E. Processing pipeline
1 Validate upload (type/size/duration) 2 FFprobe 3 Extract audio (16k mono wav) 4 Transcribe (faster-whisper default) 5 Language detect 6 Gemini highlight JSON (validated, timestamps clamped, dedup) 7 User selects/edits clips 8 FFmpeg cut + crop (centre / blur-bg / fit / manual) to the clip's chosen ratio — default 9:16 vertical (1080x1920); 16:9, 1:1 and 4:5 are plan-gated — via `build_ffmpeg_ratio_filter()` in `backend/app/ratios.py` (centre-crop to the target aspect, scale DOWN only, never upscale beyond source, even dimensions for H.264) → H.264 + AAC at the plan's MAX quality (720p / 1080p / up to 4K; render at source resolution when lower, never upscale), subtitles burned-in (SRT also saved) — **and, for Starter/Creator plans, the watermark burned into the pixels in the same filter chain** (`build_ffmpeg_watermark_filters()` in `backend/app/watermark.py`: BOLD text (Gemini style, light text + dark shadow, readable on light and dark video) that JUMPS corners every 2 seconds with a slight drift + logo fixed bottom-right just above the text's home corner (logo first auto-converted to a transparent PNG by `make_transparent()` — never a white box) + TWO faint tiled repeats scrolling diagonally in opposite directions; Studio Pro/Enterprise get no watermark filters at all) — **plus the invisible forensic code** for the clip (`record_forensic_code()` generates + stores it; the LSB embedding into the video is NOT implemented in Phase 4 — `forensic_embedded` stays `false`, do not claim it works). The watermark is pixel data, not a player overlay or metadata — it cannot be toggled off after render, and removing it means re-encoding the pixels, which visibly degrades the clip. Honest limit: no watermark is 100% unremovable, but moving bold text + fixed logo + diagonal tiles + forensic code together make removal impractical without visibly damaging the video. 9 FFprobe validate output (exists, non-empty, correct max dimensions, duration, audio) 10 Signed download URLs, credits deducted ONLY on success, failure = no charge + retry.

## Phase 5 — preview player + clip editor + download centre (VERIFIED 2026-11-22)
`backend/app/clips_editor.py`. Trim: `POST /api/clips/{id}/trim` (202, `kind: "trim"` job routed in `uploads.py process_job`) re-renders one clip from the source video with a new start/end — same ratio, caption language, plan quality cap and watermark — via `render.render_clip()`; it renders to temp files (`{clip_id}.trim.mp4/.ass/.srt`) and only `os.replace`s them over the originals on success, so a failed trim never corrupts the clip you have; the record keeps its id/title/URLs and gains `trimmed: true` + `trimmed_from: {start, end}`. Bounds are 422s (≥3s, ≤120s, inside the video), unknown clip is 404. Reorder: `PATCH /api/projects/{id}/clips/order` takes every clip id exactly once (missing/extra/duplicate → 422) and stores `order` on each record; `render.list_clips()` returns display order (clips without an order sort after, by creation time; new renders append with `order = len(existing)`). Download centre: `GET /api/projects/{id}/download-all` rebuilds `all-clips.zip` on every request (`01 - Title.mp4` + `.srt` per rendered clip, in display order); nothing rendered → 422, never an empty ZIP. Project page: Preview player (one big player for the selected clip, prev/next, clip counter), clip list (tap to preview, ↑/↓ to reorder), trim editor (start/end inputs + Trim & re-render with live job progress), download centre (Download all ZIP + per-clip MP4/SRT). Tests: `backend/tests/test_phase5.py` 46 checks; browser check `~/workspace/pwcheck/phase5_check.js` 11 checks.

## Clip combiner — join rendered clips into one video (VERIFIED 2026-11-22)
`backend/app/combine.py` (user order, before Phase 6). `POST /api/projects/{id}/combine` (202, `kind: "combine"` job routed in `uploads.py process_job`) joins 2–20 rendered clips into ONE video, in the clip list's display order. One ffmpeg re-encode: concat demuxer (`-f concat -safe 0`) → every clip scaled+padded into the FIRST clip's frame (`force_original_aspect_ratio=decrease`, `setsar=1`, never stretched) → libx264 veryfast crf 20, yuv420p, `+faststart`, AAC 128k when the first clip has audio else `-an` → temp files, FFprobe validation (video stream, duration ≈ sum of clip durations ±1.0s), then `os.replace` into place. Combined SRT: each clip's SRT shifted by the accumulated offset and entries renumbered (`_shift_srt` / `_parse_srt_time`, reusing `render._fmt_srt_time`). Records in `backend/data/combined/{project_id}.json`, files at `backend/data/clips/{project_id}/combined_<id>.mp4/.srt`; endpoints `GET /api/projects/{id}/combined` (newest first), `GET /api/combined/{id}/download`, `GET /api/combined/{id}/srt`. 422s: <2 clips, duplicates, unknown/not-rendered clip; unknown project 404. Original clips are never changed or deleted; no new plan gates (combining already-rendered clips; credits are Phase 6). Project page: checkbox per clip, optional title, "Combine N selected clips", live job progress, "Combined videos" section with player + Download MP4/SRT. **Two real bugs found by the combiner browser check and fixed the same day:** (1) the upload worker never called `mark_done` — the upload job sat at validating 15% forever; fixed in `app/uploads.py` (job now ends done / 100%), and `test_phase2.py` updated (72 → 71 checks: the transient "validating 15% / still queued" snapshot replaced by a "job done 100%" check). (2) The project page fetched the project once at mount — a project opened while validation was still running never showed the Analyse button until a manual refresh; fixed with an upload-job poll effect that refetches the project when the job finishes. Tests: `backend/tests/test_combine.py` 33 checks (10x loop 10/10 clean, 330 checks); browser check `~/workspace/pwcheck/combine_check.js` 10/10.

## Phase 4 — FFmpeg vertical render + subtitles + watermark (VERIFIED 2026-11-22)
`POST /api/projects/{id}/render` (202, project must be `ready`, `analysed` or `rendered`) creates a real `kind: "render"` job; the queue dispatcher routes it to `process_render_job()` in `backend/app/render.py`. Per selected clip: output-seeking cut `[start, end]` (frame-accurate so burned-in subtitles stay in sync) → ratio crop/scale (`ratios.build_ffmpeg_ratio_filter`, never upscale) → plan-quality cap (longest side ≤ Starter 1280 / Creator 1920 / Pro+Enterprise 3840) → ASS subtitles burned in with the caption language's own Noto font (`captions.font_for_language`, resolved from `worker/fonts/` then the system Noto dir by `render.resolve_font()` — never a Latin-only fallback) → watermark filters in the SAME filter chain (`watermark.build_ffmpeg_watermark_filters()` with the new `input_label` param, so the watermark sits after ratio + subtitles; Starter/Creator only) → H.264 + AAC, `-movflags +faststart` → FFprobe validation (dims ≤ plan cap, duration ≈ clip ±0.6s, audio when the source has audio) → SRT alongside. Clips at `backend/data/clips/{project_id}/{clip_id}.mp4` + `.srt`; endpoints `GET /api/projects/{id}/clips`, `GET /api/clips/{id}/download`, `GET /api/clips/{id}/srt`. Plan gates are 422s, never silent downgrades: locked ratios (4:5 needs Studio Pro), Starter = English captions only, Creator = EN/HI/TE, per-video clip cap. A failed clip is recorded failed and the job moves on; the job only fails when NOTHING renders. Forensic code is generated + stored per clip but LSB embedding is NOT implemented (`forensic_embedded: false`). Credits are NOT deducted in Phase 4 (Phase 6). The project page has a "Render clips" card (saved count, ratio + caption in use, watermark note, Render button, live job progress, clip list with video preview + Download MP4/SRT). **UX bug found by the browser check:** the page defaulted captions to Telugu while uploads default to Starter, so Render 422'd on the most common path — fixed by defaulting captions to the video's own language when the plan allows it, else English. Tests: `backend/tests/test_phase4.py` 56 checks (10x loop 10/10 clean); browser check `~/workspace/pwcheck/phase4_check.js` 12/12. **Browser-check lesson:** after a frontend recompile, `waitForSelector('input[type=file]')` fires on SSR HTML before React hydrates — `setInputFiles` then loses the change event and the Upload button stays disabled; wait for `#upload-plan option` with `state: 'attached'` first.

## Phase 3 — audio + STT + AI highlights (VERIFIED 2026-11-22)
`POST /api/projects/{id}/analyze` (202, project must be `ready` or `analysed`) creates a real `kind: "analyze"` job; the queue dispatcher routes it to `process_analysis_job()` in `backend/app/analysis.py`. Steps: validating → extracting_audio (FFmpeg to 16 kHz mono 16-bit PCM WAV, `backend/app/audio.py`; no audio track → honest failure, project stays `ready` so analysis can be retried) → transcribing (faster-whisper, `backend/app/stt.py`: lazy thread-locked model load, default `tiny`, CPU int8, `word_timestamps=True`, `vad_filter=True`) → analysing (Gemini via `backend/app/ai_providers.py`, model `gemini-2.5-flash`, JSON-only prompt with `[start-end]` timestamped transcript capped at 12,000 chars; response fences stripped, `validate_highlights()` clamps/dedupes/caps) → save + project `analysed`. Analysis JSON at `backend/data/analysis/{project_id}.json`: transcript segments + word timestamps, language, highlights, user-editable `selected` list, `ai_status` (`configured`/`not_configured`), `ai_error`, `max_clips`. Endpoints: `GET /api/projects/{id}/analysis` (404 until analysed), `PATCH /api/projects/{id}/highlights` (re-validates selection against real duration + plan cap; all-garbage → 422), `GET/PATCH /api/admin/ai` (X-Admin-Token; GET never returns the key). No Gemini key → `ai_status: "not_configured"` and an honest "AI highlights are not set up yet — transcript is ready, pick clips yourself" message; transcript still works. **Worker-completion rule (bug found by testing):** `report_progress()` rejects stage `"done"` — workers finish a job with `progress.mark_done(job_id, message)` (sets status/stage `done`, percent 100, mirrors to `jobs.json`); calling `report_progress(..., "done")` raises ValueError and the job freezes at its last percent. **STT benchmarks (espeak-ng synthetic speech, 2026-11-22):** English `tiny` — near-perfect (`en` 0.91, 4 segments); Telugu `tiny` — empty transcript (detects `la` 0.24); Telugu `base` — Latin-script gibberish (detects `la` 0.33); Telugu `small` — Latin-script gibberish (detects `la` 0.54); Hindi `tiny` — empty (detects `la` 0.20); forced `language="te"` detects `te` 1.0 but text still empty. Conclusion: free local faster-whisper cannot do Telugu on the test clip; decision pending with the user (cloud transcription vs English-first). **Dependency pins:** `av` pinned to 13.0.0 (av 19 broke faster-whisper; av 14.4.0 has no wheel here); `hf-xet` uninstalled. Tests: `backend/tests/test_phase3.py` 34 checks (10x loop 9/10 clean; the one failure was a disk-quota incident, not code); browser check `~/workspace/pwcheck/phase3_check.js` 12/12.

## Live progress — real-time, honest (backend/app/progress.py)
Users watch a job live while a video processes — SSE stream `GET /api/jobs/{id}/stream` (with 2-second polling fallback `GET /api/jobs/{id}/progress` if SSE fails), stage checklist, elapsed time + estimated time left. Stages: queued → uploading → validating → extracting_audio → transcribing → analysing → rendering → subtitles → finalising → done (or failed/cancelled). Weights: transcribing 30, rendering 20, analysing 16, uploading 8, extracting_audio 7, subtitles 7, validating 5, finalising 5, queued 2 (sum 100).
HONEST-PROGRESS RULE: the percent only ever moves when a real stage completes or the real worker reports it (`POST /api/jobs/{id}/report` — the worker's hook; a report for an earlier stage is ignored, progress never goes backwards; `error` fails the job and freezes the percent where it honestly stopped). There is NO timer, NO fake increment, NO setInterval nudging the percent in production code. If the worker is silent, the bar sits still and says so. `POST /api/jobs` creates a DEMO job (`demo: true`) whose stages move only via `POST /api/jobs/{id}/advance` — demo only, so the UI can be tested end-to-end; real jobs are created by the Phase 2 worker (demo=False) and can never advance that way (403). ETA is an estimate from file size + duration, labelled as such (`eta_is_estimate: true`). The frontend component is `LiveProgress.tsx` (SSE via EventSource, polling fallback).

## Captions — multi-language (admin-addable)
26 languages ship enabled: en, hi, te, ta, kn, mr, gu, bn, pa, ur (rtl), es, fr, de, pt, ar (rtl), ja, ko, zh, ru, id, tr, vi, th, ml, or, as. Admins add more at `/handrika/captions/languages` (code like `ne` / `fr-CA` / `zh-Hans`, name, native name, direction, font). Core languages en/te/hi can never be deleted; exactly one language is the default (en); the default cannot be disabled or deleted. A caption track is only accepted for an enabled language (422 otherwise).
Font mapping (the anti-garble rule): burned-in captions MUST render with the caption language's own font — never a Latin-only fallback. All fonts are Google Noto (SIL OFL, free to embed); the worker downloads them once into `worker/fonts/`:
- Telugu → Noto Sans Telugu (`NotoSansTelugu-Regular.ttf`); Hindi/Marathi → Noto Sans Devanagari; Tamil → Noto Sans Tamil; Kannada → Noto Sans Kannada; Gujarati → Noto Sans Gujarati; Bengali/Assamese → Noto Sans Bengali; Punjabi → Noto Sans Gurmukhi; Urdu → Noto Nastaliq Urdu; Arabic → Noto Sans Arabic; Japanese → Noto Sans JP; Korean → Noto Sans KR; Chinese → Noto Sans SC; Thai → Noto Sans Thai; Malayalam → Noto Sans Malayalam; Odia → Noto Sans Oriya; Latin scripts → Noto Sans.
The API returns `font_family`/`font_file` on every caption track (`POST /api/clips/{id}/captions`), and the worker reads it from there — it never guesses a font from the text. Transcription/translation quality varies by language (faster-whisper + Gemini); Phase 3 benchmarks English, Hindi, Telugu, English/Hindi and Telugu/English mixed speech before claiming equal accuracy. Caption/translation availability by plan: Starter — English standard subtitles only; Creator — EN/HI/TE captions; Studio Pro / Enterprise — all enabled languages + translation (see docs/PRICING.md).

## Video ratios — user picks, 9:16 by default (backend/app/ratios.py)
The user picks the frame their clips render in; the **default is 9:16 (1080x1920, Shorts / Reels)** — a clip with no ratio chosen renders 9:16, so the user never has to pick anything. Ratios live in the admin-editable store `backend/data/ratios.json` (tracked config, like plans.json); the chosen ratio per clip lives in `backend/data/clip_ratios.json` locally (Postgres `generated_clips` column in production). Plan gating by `min_plan`: 9:16 every plan; 16:9 (1920x1080, YouTube) and 1:1 (1080x1080, Feed) Creator and above; 4:5 (1080x1350, Feed portrait) Studio Pro and above. The picker shows locked ratios with a lock + the plan they need, but the server is the real gate — `POST /api/clips/{id}/ratio` answers 422 for an unknown, disabled or plan-locked ratio. Exactly one ratio is the default; the default cannot be disabled. Rendering: `build_ffmpeg_ratio_filter()` centre-crops the source to the target aspect and scales DOWN to the target size — never upscaled beyond the source, output dimensions forced even for H.264 (e.g. a 1920x1080 source to 9:16 gives `crop=606:1080:657:0,scale=606:1080` — only 606px wide, because the source has no more pixels to give). Real FFmpeg rendering is Phase 4; the helper only builds the filter string the worker will use.

## Rate limits

Whole-API, sliding-window, enforced by `RateLimitMiddleware`
(`backend/app/rate_limits.py`). Defaults live in the admin-editable
store `backend/data/rate_limits.json` (tracked config, like plans.json);
an admin PATCH takes effect on the very next request.

| Rule | Limit | Window | Lock after limit | Key |
|---|---|---|---|---|
| `login` | 5 | 5 min | 5 min | per IP **and** per email |
| `register` | 3 | 10 min | — | per IP and per email |
| `forgot-password` | 3 | 1 hour | — | per IP and per email |
| `verify-reset-code` | 5 | 10 min | 10 min | per IP and per email |
| `verify-email-resend` | 3 | 1 hour | — | per IP and per email |
| `password-strength` | 30 | 1 min | — | per IP |
| `upload` | 5 | 1 hour | — | per user |
| `admin` | 30 | 1 min | — | per IP |
| `general` (all other /api) | 60 / 120 / 300 / 1000 | 1 min | — | per user, by plan |

General-API limits are per plan: Starter 60, Creator 120, Studio Pro
300, Enterprise 1000 per minute. The plan is read from the
`X-Plan-Slug` header for now (local-dev stub); in production it comes
from the user's subscription (Supabase JWT). No header → Starter.

Over the limit the API answers **HTTP 429** with a `Retry-After`
header (seconds) plus `X-RateLimit-Limit`, `X-RateLimit-Remaining`
and `X-RateLimit-Reset`, and a plain JSON error — never a crash.
The login lock answers "Too many login attempts — this account is
locked for N minute(s)." The frontend reads `Retry-After` and shows
"Too many attempts — try again in X seconds" on the login, register
and forgot-password pages (`frontend/src/lib/api.ts`:
`rateLimitMessage` / `authErrorMessage`).

Wrong-password login attempts count separately and trigger the lock:
the login rule is checked per IP **and** per email, so rotating
emails from one IP still trips the IP bucket, and hammering one email
from many IPs still trips that email's bucket and locks the account
for 5 minutes. (Auth is wired to real Supabase Auth now — the login lock counts
real attempts; a wrong password returns Supabase's own 400.)

Admin endpoints (X-Admin-Token, 401 without it):
`GET /api/admin/rate-limits` (every rule + per-plan limits),
`PATCH /api/admin/rate-limits` (`{"rules": {"login": {"limit": 3}}}`,
`{"rules": {"general": {"per_plan": {"creator": 150}}}}`; unknown
rule/plan or a non-positive limit is a 422), and
`POST /api/admin/rate-limits/reset` (clears the live counters and
locks only — the saved limits are untouched).

IP detection: `CF-Connecting-IP` first (authoritative behind
Cloudflare), then the first `X-Forwarded-For` entry (local-dev
fallback), then the socket address. `/api/health`, `/api/version`
and CORS preflights are never limited.

**Honest limit:** the buckets live in process memory, so a restart
clears the counters. Limits hold per backend instance today; Phase 7
moves them to Redis (shared across instances, surviving restarts).
Cloudflare WAF + Turnstile sit in front in production as the outer
layer (see section A).

## Security hardening

Code: `backend/app/security.py` (headers, body cap, identifier
allowlists, SQLi detector, upload validation, parameterized-query
rule), `backend/app/maintenance.py` (maintenance mode). Tests:
`backend/tests/test_security.py` — 82 checks, all green (headers,
live SQLi payloads, validators, 413, burst net, maintenance cycle).

**DDoS protection.** Two layers in the app, one at the edge:
- Global burst net in `RateLimitMiddleware` (`backend/app/rate_limits.py`):
  300 requests/minute per IP across the whole API, whatever the
  endpoint — on top of the per-endpoint rules above. 300/min is 5x
  the loosest per-user general limit, so it never binds legitimate
  use, only a burst/flood. Over it -> 429 + Retry-After. It uses the
  same in-memory buckets, so the admin reset clears it too.
  `/api/health`, `/api/version` and OPTIONS are exempt (monitoring
  must not trip the limiter). Honest limit: per instance, in-memory
  (Redis in Phase 7).
- Production edge: Cloudflare WAF + Turnstile (keys
  `CLOUDFLARE_TURNSTILE_*` in `.env.example`). Turnstile is NOT
  faked anywhere: until the keys are set and the server-side verify
  call is wired (Phase 7), there is no bot check — the docs say so,
  and the app never claims otherwise.

**SQL injection protection.** The hard rule: parameterized queries
ONLY. User input is never concatenated, formatted or f-stringed into
SQL — values travel as bound parameters, separately from the query
string. `parameterized_query()` in `security.py` is the enforcement
point: it refuses a statement with a quoted literal and no
placeholders. When Postgres is wired (Phase 2), every query goes
through it (psycopg / SQLAlchemy bound params).
Identifiers in URLs/JSON (plan slugs, language codes, ratio ids,
country codes) are validated against strict allowlists
(`validate_code` family: `^[a-z0-9_-]+$` for slugs/codes, `fr-CA`
shape for languages, `9:16` shape for ratios, `^[A-Z]{2}$` for
countries) BEFORE any lookup — a payload like `' OR '1'='1` is
rejected as invalid input (400/422/404) and can never reach a query.
Free-text fields (video/clip titles, messages) are NOT scanned for
SQL keywords — "select" is a normal English word and blocking it
would break legitimate titles. Free text is safe because it only
ever travels as a bound parameter. `looks_like_sql_injection()` is a
detector for logging/tests, never a content filter.
Today the local stores are JSON files, not SQL — there is no SQL to
inject into. The rule is written now so Phase 2 needs no re-audit:
`test_security.py` proves classic payloads (`' OR '1'='1`,
`UNION SELECT`, `DROP TABLE`) are treated as plain invalid input on
the live API, never executed, never leaking an SQL error.

**Security headers** (`SecurityHeadersMiddleware`, every response
including 429/503/500): `X-Content-Type-Options: nosniff`,
`X-Frame-Options: DENY`, `Referrer-Policy:
strict-origin-when-cross-origin`, a basic Content-Security-Policy
(`default-src 'self'`, `object-src 'none'`, `frame-ancestors
'none'`), `Permissions-Policy` (camera/mic/geolocation off).
`Strict-Transport-Security` is sent ONLY when the request actually
arrived over HTTPS (`X-Forwarded-Proto: https` or https URL) —
sending HSTS over plain http would be wrong and could brick local
dev. `X-XSS-Protection: 0` (legacy filter disabled; CSP is the real
protection).

**XSS / CSRF.** React escapes all rendered text by default; the
backend never returns raw HTML. Auth is a Supabase JWT sent in the
`Authorization` header, not a cookie, so there is no ambient
credential for a cross-site form to ride on — no CSRF token is
needed for the API. Any future cookie-based session MUST add one.

**Request size.** JSON bodies over 10 MB are rejected with 413
before routing (decided from Content-Length, so the server answers
without reading the body). File uploads are multipart and go through
`validate_upload_file()` instead: only mp4/mov/webm, extension must
match MIME (`video/mp4`, `video/quicktime`, `video/webm`), no double
extensions (`clip.mp4.exe`), no `/`, `\` or `..` in the name, empty
files rejected, per-plan size cap enforced. Uploaded files are
stored under a generated key, never the user-supplied name, and
never served with an executable content type.

## Maintenance mode

Code: `backend/app/maintenance.py`, state in
`backend/data/maintenance.json` (tracked config, like plans.json).
Admin UI: `/handrika/maintenance`. Frontend: `MaintenancePage.tsx`
+ `/maintenance` route + `frontend/src/middleware.ts` (rewrites
public pages to `/maintenance` while ON; `/handrika` is never
rewritten, so an admin can always reach the off-switch; the check
fails OPEN — if the API cannot be reached, pages load normally).

While maintenance is ON, every public API route answers **503**
with the admin's message + `Retry-After`. Always working:
`/api/health`, `/api/version` (monitoring), `/api/maintenance/status`
(so the frontend can read the message), and ALL `/api/admin/*`
routes. A request with a valid `X-Admin-Token` bypasses the 503
when `allow_admin_bypass` is on; IPs in `allowed_ips` bypass too.

**Safety timeout (the rule that matters):** enabling maintenance
ALWAYS arms an auto-disable deadline — default 30 minutes. If an
update crashes and never calls end-update, the mode switches itself
off at the deadline (checked on every state read, no background job
needed), so the app can never stay stuck in maintenance.

**Auto-update flow (mandatory):** during ANY automated update the
app goes into maintenance FIRST, then updates, then comes back:
1. `POST /api/admin/maintenance/begin-update` — maintenance ON with
   the "being updated" message + 30-minute safety timeout.
2. Deploy the new code.
3. Health check (`GET /api/health` must be 200).
4. `POST /api/admin/maintenance/end-update` — maintenance OFF, app
   back to normal. If step 3 fails, roll back first, then end-update.
   If the updater itself dies, the safety timeout ends maintenance
   on its own.

## Emergency lockdown + intrusion alarm

Code: `backend/app/emergency.py`, state in `backend/data/emergency.json`,
events in `backend/data/security_events.json`. Admin UI: `/handrika/emergency`.
Frontend: `EmergencyBanner.tsx` (red banner on every page while locked down)
+ `/emergency-alarm.mp3` (generated two-tone siren, 6 s, loopable — built
with numpy + ffmpeg, no copyrighted sound).

**Triggers** (counted per IP in sliding windows by `EmergencyMiddleware`;
each can auto-engage lockdown or be switched off per trigger by the admin):
admin-login burst (10 failed admin-token attempts / 1 min), SQL-injection
burst (3 SQLi-shaped requests / 1 min), mass auth failures (50 HTTP 401/403
/ 1 min), mass deletes (5 DELETEs / 1 min), admin token from a new IP (the
first admin IP bootstraps the known list).

**While lockdown is ON:** the app still opens and read-only GETs keep
working (plans, health, project lists, job progress) so users see their
data is safe. EVERY mutating API call (register, login, upload, render,
payments, admin edits, delete) answers **503** "ShortSage is in emergency
lockdown — everything is paused, nothing is lost." All in-flight jobs are
PAUSED (status `paused`, percent frozen where it honestly stopped);
`POST /api/admin/emergency/unlock` resumes them exactly where they stopped
— never deleted, never failed. `/api/admin/*`, `/api/health`,
`/api/version` and `/api/emergency/status` are never blocked by lockdown.

**Alarm:** the admin emergency page has a "Sound the alarm" button that
loops the siren. Audio only ever starts after a click — browsers block
autoplay. Users see a speaker icon + "Alarm active" in the banner; no
sound is autoplayed for them.

**Honest limit (Phase 7):** the in-app alarm + event log are real now.
Out-of-band WEBHOOK alerts are built (Phase 7A, `backend/app/alerts.py`):
the admin saves one webhook URL at `/handrika/alerts` and lockdown +
payment failures POST a small JSON payload there (event + summary +
timestamp, no secrets). SIEM integration and phone/email paging are
still not built — nobody is paged by phone or email today.

## F. Hosting plan
Cheap start: Frontend Vercel free, Backend Railway/Render $5-7, Worker same VPS / Railway (CPU 2vCPU/4GB), Supabase free, R2 free tier (10GB), Redis Upstash free. Scale workers horizontally. No GPU needed.
Prod: Cloudflare in front (DNS, WAF, Turnstile, cache, R2). HTTPS everywhere. Backups: Postgres daily, R2 versioning off, retention job deletes source after plan retention (default 7 days).

## G. Cost risks
Transcription: free with faster-whisper, CPU time is the cost — limit concurrency (2 jobs/worker), queue. Gemini: pay per token — cap transcript length sent, cache analysis per project, no re-analyse on style-only change. Storage: R2 egress via Cloudflare is cheap, but auto-expiry is mandatory. Rendering: CPU-heavy — cap clip count/duration per plan, lower-res option for Free. Payments: gateway fees 2-3% — price in that.

## H. MVP phases
P1 Foundation: design system, public site + SEO, auth, dashboard, DB, profiles.
P2 Upload + R2 + projects + queue.
P3 FFprobe + audio + STT + Gemini highlights.
P4 FFmpeg vertical render + subtitles.
P5 Preview + editor + downloads + SRT.
P6 Credits + 4 plans + payments (5 gateways, enable/disable) + admin /handrika + flags/versions/rollback.
P7 Beta + security hardening (Cloudflare WAF/Turnstile, rate limits, audit) + deploy + auto-update.
P8 (flagged OFF by default): Live Watch — YouTube/live chat watch + cut live into Shorts.
