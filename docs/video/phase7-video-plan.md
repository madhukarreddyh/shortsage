# Phase 7 video plan — Beta + security hardening (~2 minutes)

> DONE — recorded 2026-11-23. `ShortSage_Phase7_Walkthrough.mp4`
> exists in this folder: 132s (2:12), 1280x720, narration throughout,
> all 7 planned shots in order + an Honest Limits end card. Frames were
> verified shot-by-shot. Produced VM-locally (Playwright screenshots +
> TTS narration + ffmpeg); the cloud browser could not reach the dev
> servers. The quality-notice close-up was not captured (login
> rate-limit + projects being in-memory/lost-on-restart); the tour uses
> the demo project page, which shows "never upscaled beyond your
> source video". Shot 3 shows the alerts page with no webhook
> configured — no test alert was fired.

Standing phase-video rule: ~2-minute video of the WHOLE app with
BEFORE/AFTER, showing the admin panel. For Phase 7 the story is:
before, admin actions were invisible, lockdowns and payment failures
were silent, rate limits forgot themselves on every restart, and there
was nothing ready to deploy; after, every admin action is audited,
alerts fire out of band, limits survive restarts on Redis, and the
deploy files are ready.

## Shots (in order, ~2:00 total)

| # | Shot | What to show on screen | Narration (approx.) |
|---|------|------------------------|---------------------|
| 1 | BEFORE — cold open (0:00–0:15) | Admin panel as it was: no audit page, no alerts page. Text: "An admin changed a plan. Nobody could see who, or when." | "Before Phase 7, an admin could change anything — and nobody could see who did it, or when. A lockdown or a failed payment happened in silence." |
| 2 | AFTER — audit page (0:15–0:35) | /handrika/audit: the audit table — every admin action with who, what, when. Open one entry. | "Now every admin action is written down — who, what, when. Twenty-six gaps closed. Nothing mutating happens without a record." |
| 3 | AFTER — alerts (0:35–0:55) | /handrika/alerts: webhook configured, alert on lockdown engaged and on payment failure. Show a test alert firing. | "And when something serious happens — a lockdown, a failed payment — an alert fires out of band, straight to the webhook. No more silent failures." |
| 4 | AFTER — rate limits (0:55–1:15) | /handrika/security + rate-limit settings: Redis-backed limits, in-memory fallback if Redis is down. Show the limit surviving a restart. | "Rate limits now live on Redis, so they survive a restart. If Redis is down, they fall back to memory — never silently unlimited." |
| 5 | AFTER — deploy prep (1:15–1:30) | The deploy files: railway.json, render.yaml, Dockerfiles, backend/.env.example, docs/DEPLOY.md. Pre-deploy check passing. | "And the app is ready to leave this machine — deploy files, Docker images, environment template, and a pre-deploy check that passes." |
| 6 | Whole app tour (1:30–1:50) | Dashboard → a project → Live Watch page → storage meter → the real-4K notice on the project page. Fast cuts, real screens. | "All of it on top of the app you know — projects, Live Watch, the storage meter, and honest 4K that never upscales beyond your source." |
| 7 | Close (1:50–2:00) | Split screen BEFORE/AFTER: invisible admin vs. audited admin. ShortSage logo + "Phase 7 — seen, heard, ready." | "Before: invisible. After: every action seen, every failure heard, and ready to deploy." |

## Recording notes (for the browser task)

- Needs dev servers running (frontend :3000, backend :8000 — both up)
  + a signed-in admin session. The browser keeps cookies between
  tasks, so the session may already be signed in — try first.
- If NOT signed in: do NOT ask the user for a password and do NOT
  type any password from chat. Capture the public pages, assemble
  what you can, and report back that admin sign-in is needed.
- Full regression behind this video: 35 suites, 2,192 checks, 2,191
  passed (the one miss is live Gemini rate-limiting, external).
- Narration: plain words, no jargon. Total target ~2:00, hard cap 2:30.
- Save the finished video as `ShortSage_Phase7_Walkthrough.mp4` in
  this folder, alongside the other phase videos.

## Honest limits to keep in the video (do not cut these)

- Payment alerts cover verified-webhook failures only — a gateway
  order-creation 502 or a finalize failure does not alert yet.
- Docker image builds are unverified — no Docker binary on this machine.
- The Path("") data-dir fix is done in one module (render.py); 16
  modules still need the per-module migration.
- No live deploy yet — hosting and domain are not decided.
