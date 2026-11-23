# ShortSage — Deep Adversarial QA Report (Phase 1 + Phase 2)

**Date:** 2026-11-21 (IST) · **Repo:** `~/workspace/shortwave/` · **Tester:** Ren (subagent QA pass)
**Rule followed:** nothing is claimed working unless it was run and seen working. Real tests only.

## 0. Environment
- Backend: FastAPI on `127.0.0.1:8000` (venv `backend/.venv`), version `0.2.0-phase2`.
- Frontend: Next.js 14 dev on `127.0.0.1:3000` (also reachable as `http://localhost:3000`).
- Supabase: configured (auth real). R2: NOT configured (no keys — expected, Phase 2 local storage only).
- Test suites are stdlib scripts, run as `backend/.venv/bin/python backend/tests/<file>`.

## 1. Backend suite repetitions (10× each)
| Suite | Checks per run | Baseline 10× | After fix 10× |
|---|---|---|---|
| test_followup.py | 74 | 10/10 pass | — (no bug) |
| test_password_reset_unit.py | — | 10/10 pass | — (no bug) |
| test_phase2.py | 72 | 8/10 pass (runs 4–5: harness fault, see §3) | _to fill_ |
| test_rate_limits.py | 43 | 0/10 pass (41/43, 2 stale SMTP assertions) | _to fill_ |
| test_security.py | 82 | 10/10 pass | — (no bug) |
| test_watermark_10x.py | 10 iterations/run | 10/10 pass | _to fill_ |

## 2. Bugs found and fixed
### BUG 1 — CRITICAL: CORS blocked the whole dashboard when served at 127.0.0.1
- **Before:** backend `CORSMiddleware` allowed only origin `http://localhost:3000` (default `CORS_ORIGINS`). The app served at `http://127.0.0.1:3000` got `Access to fetch at 'http://localhost:8000/api/plans' … blocked by CORS policy: No 'Access-Control-Allow-Origin' header` for `/api/plans`, `/api/projects`, `/api/emergency/status`. In the browser: **"Upload failed — could not reach the server"** and **"Recent projects — Failed to fetch"**. Every dashboard API call failed.
- **Evidence:** browser console errors (probe) + screen recording `before.mp4` (~00:50, dashboard).
- **Fix:** `backend/app/main.py` — default `CORS_ORIGINS` is now `http://localhost:3000,http://127.0.0.1:3000` (comment explains why; production still sets `CORS_ORIGINS` explicitly). Live backend restarted.
- **Verified after fix:** `curl -H "Origin: http://127.0.0.1:3000"` → `access-control-allow-origin: http://127.0.0.1:3000`; `localhost` still allowed; `http://evil.example.com` gets NO allow header. Browser probe after fix: **0 request failures, all API calls 200** (`/api/plans`, `/api/projects`, `/api/emergency/status`).

### BUG 2 — Rate-limit suite: 2 stale SMTP assertions (41/43)
- **Before:** `test_rate_limits.py` expected forgot-password and send-verification to return **501** ("no SMTP"). The shared dev data dir now has real SMTP config, so the app honestly attempts the send and this VM's SMTP login is blocked → **502**. The app was right; the test's environment assumption was stale (the same drift this file already fixed once for Supabase auth).
- **Fix:** `backend/tests/test_rate_limits.py` — both checks now accept **501 (no SMTP) or 502 (send attempted, failed honestly)**; the strict part (first 3 reach the handler, 4th is 429) is unchanged.
- **Verified after fix:** _to fill (10× re-run)_.

### BUG 3 — Forgot-password test poisoned by the file-backed per-email backstop
- **Before:** after the BUG 2 fix, the suite went 41/43 → **42/43**: forgot-password returned **[429, 429, 429, 429]**. Cause: `password_reset.request_code()` enforces 3 codes/hour per email in the FILE-backed `backend/data/password_reset_codes.json` (survives restarts, NOT cleared by the admin rate-limit reset). The test reused the fixed email `rl-forgot@example.com` on every run, so after the first run the email stayed 429'd for an hour.
- **Fix:** `backend/tests/test_rate_limits.py` — the forgot-password section now uses a fresh email per run (`rl-forgot-<epoch>@example.com`). The app's backstop is correct production behaviour and was NOT changed.
- **Verified after fix:** _to fill (10× re-run)_.

### BUG 4 — CRITICAL: watermark test's rotating admin IPs tripped emergency lockdown and locked the LIVE server
- **Before:** `test_watermark_10x.py` rotated the client IP per run (`203.0.113.150` … `.159`) and sent the admin token with that `X-Forwarded-For`. The emergency module's **new-admin-IP trigger** treats a valid admin token from a second IP as an attack: run 1 (`.150`) bootstrapped `known_admin_ips`, run 2 (`.151`) engaged **emergency lockdown**. Because `backend/data/emergency.json` is shared, the **live server on :8000 went into lockdown too — every mutation returned 503** ("ShortSage is in emergency lockdown — everything is paused, nothing is lost"). The Phase 2 re-runs then failed with 503s (`AttributeError` knock-on in the test). The live server was unlocked manually (admin unlock endpoint) and verified (`lockdown:false`, project create 201).
- **Evidence:** `backend/data/security_events.json` — `admin_ip_learned 203.0.113.150`, then `lockdown_engaged … 203.0.113.151`, then `.152`–`.159` "(already in lockdown)".
- **Fix:** `backend/tests/test_watermark_10x.py` — (a) `req()` no longer sends `X-Forwarded-For` on admin-token calls (loopback is never learned and never triggers); non-admin calls keep the rotating IP for rate-limit isolation. (b) Each run iteration now calls `POST /api/admin/rate-limits/reset` first, so the single-IP admin calls don't trip the admin 30/min rule.
- **Verified after fix:** _to fill (10× re-run + live server stays unlocked)_.

## 3. Harness incident (NOT an app bug)
- A 486 MB test file I created on the 512 MB `/tmp` tmpfs filled it; `test_phase2.py` runs 4–5 failed with `No space left on device` while generating their own test video. Fixed by moving test videos to disk (`~/workspace/qa-videos/`). Runs 6–10 passed 72/72. Re-runs after the fix are recorded in §1.

## 4. Adversarial battery (live server :8000)
_to fill — script /tmp/qa/adversarial.sh: frontend routes, admin auth, SQLi/XSS, 11 MB JSON → 413, uploads (valid/corrupt/wrong-MIME/empty/double-extension/traversal/16-min too-long/549 MB oversize/concurrent), projects CRUD + byte-identical download, jobs/progress (no fake movement), SSE, maintenance on/off, country/device/referral, live rate limit, emergency status._

## 5. Shell suites (deep_test.sh / deep_test_new.sh / test_emergency.sh)
_to fill — 10× each against scratch backend :8150 (ADMIN_TOKEN=test123, Supabase env cleared)._

## 6. Video
- `~/workspace/shortwave/docs/shortsage-full-app-video.mp4` — ~120 s, before/after structure.
- BEFORE (~61 s): the app as built — home, pricing, register, login, dashboard + real upload, project page, admin pages, plus the before-evidence screen (CORS console errors + rate-limit failures). The dashboard upload FAILS on camera (CORS).
- AFTER (~61 s): same tour after the fixes — dashboard upload works, projects load, plus the after-evidence screen (43/43, 72/72, 0 CORS errors).
- Verified with ffprobe (duration, size, playable).

## 7. Honest NOT-WORKING list (do not claim these)
- **SMTP mail from this VM:** the app's SMTP config is saved (`smtp_configured: true`), but Gmail logins from this VM are cut off at the AUTH step (proven: even a deliberately wrong password is cut the same way — the block is at the VM/network layer, not the password). `POST /api/auth/forgot-password` and `POST /api/auth/send-verification` honestly return **502** ("Could not send …"). Supabase-side SMTP (same Gmail account) already works. App mail will work when deployed where SMTP is not gated.
- **Rendering / cutting / Shorts conversion:** NOT built yet — that is Phase 3 (transcribe + AI highlights) and Phase 4 (FFmpeg vertical render + subtitles). An uploaded video's job currently rests at stage `validating`, **15%**, and goes no further. Verified live: progress percent does not move without a worker report (no fake progress).
- **R2 storage:** adapter written but inactive (`r2_configured: false`, no keys). Local disk storage works.
- **Google sign-in button:** errors honestly until the Google provider is enabled in Supabase (needs OAuth credentials).
- **`POST /api/auth/reset-password`:** burns the code and validates, but does not yet write the new password into Supabase.

## 8. Files changed by this QA pass
- `backend/app/main.py` — CORS default origins (BUG 1).
- `backend/tests/test_rate_limits.py` — SMTP 501/502 acceptance + per-run forgot email (BUG 2, BUG 3).
- `backend/tests/test_watermark_10x.py` — admin calls via loopback + per-run rate-limit reset (BUG 4).
- No plans/pricing/branding changed. Supabase untouched. No real emails sent.
