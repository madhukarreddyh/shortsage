# ShortSage — Pricing (4 plans, India ₹ / International $)

**Pricing and features are ADMIN-CONFIGURABLE — not hardcoded.** Plans live in
`backend/data/plans.json` and are edited in Admin → `/handrika/plans`
(GET/PATCH `/api/admin/plans/{slug}`, X-Admin-Token required). `GET /api/plans`
reads the same store, so the public pricing page updates the moment an admin
saves. The frontend never hardcodes prices. Gateway currency follows user
country (IN → INR, others → USD).

## Monthly + Yearly billing
Every paid plan has both a monthly and a yearly price. The pricing page has
a Monthly / Yearly toggle: yearly shows the full-year total, the per-month
equivalent, and a "Save X%" badge.

| Plan | Monthly | Yearly (20% off default) | Yearly per month |
|---|---|---|---|
| Starter | ₹0 / $0 | ₹0 / $0 (yearly off — free forever) | ₹0 / $0 |
| Creator | ₹299 / $4.99 | ₹2,870/yr / $47.90/yr | ₹239/mo / $3.99/mo |
| Studio Pro | ₹799 / $12.99 | ₹7,670/yr / $124.70/yr | ₹639/mo / $10.39/mo |
| Enterprise | ₹2,499 / $39.99 | ₹23,990/yr / $383.90/yr | ₹1,999/mo / $31.99/mo |

Admin controls per plan (`/handrika/plans` → Yearly billing):
- `yearly_discount_pct` (0–50, default 20) — the discount applied to 12× monthly.
- `yearly_price_inr` / `yearly_price_usd` — optional direct override. Leave
  empty and the yearly price is auto-calculated as
  `monthly × 12 × (1 − discount/100)`; enter a value to override it.
- `yearly_enabled` toggle — turns the yearly option on/off for that plan
  (Starter ships with yearly off, since it is free).

The API returns the effective yearly totals on every plan
(`yearly_total_inr`, `yearly_total_usd`, `yearly_monthly_inr`,
`yearly_monthly_usd`), so the frontend never re-implements the maths.

## Clip cap — max 20 highlights per video, plan-dependent
No video ever generates more than 20 clips, on any plan. The backend
rejects a larger request with 422 (`POST /api/clips/validate`).

| Plan | Max clips per video | Clips / month |
|---|---|---|
| Starter | 3 | 10 |
| Creator | 5 | 60 |
| Studio Pro | 10 | 200 |
| Enterprise | 20 | Unlimited within minutes |

## Export quality — maximum per plan (never upscaled)
Quality is the **maximum** export resolution for the plan. A clip renders at
source resolution when the source is lower — **never upscaled beyond source**.

| Plan | Export quality |
|---|---|
| Starter | 720p (720x1280) |
| Creator | 1080p (1080x1920) |
| Studio Pro | Up to 4K (2160x3840 vertical) |
| Enterprise | Up to 4K (2160x3840 vertical) |

The admin plan form offers exactly these three quality levels: 720p / 1080p / up to 4K.

## 1. Starter — Free — ₹0 / $0
- 30 processing minutes / month
- 10 clips / month, max 3 clips per video
- Max video 15 min, 500 MB
- 720p exports, watermark on
- Storage 2 GB, retention 7 days — **fixed, not changeable**
- 1 project active at a time, standard subtitles (English), no translation
- Community support

## 2. Creator — ₹299/mo / $4.99/mo
- 180 minutes / month
- 60 clips / month, max 5 clips per video
- Max video 30 min, 1 GB
- 1080p exports, ShortSage watermark on
- Storage 10 GB, retention **you pick: 7 / 14 / 30 days** (default 30)
- All crop modes, standard + animated subtitles, EN/HI/TE captions
- Titles + hashtags + descriptions, ZIP download
- Email support

## 3. Studio Pro — ₹799/mo / $12.99/mo
- 600 minutes / month
- 200 clips / month, max 10 clips per video
- Max video 60 min, 2 GB
- Up to 4K exports, no watermark
- Storage 50 GB, retention **you pick: 30 / 60 / 90 days or Permanent** (default 90)
- Translation (EN/HI/TE), custom fonts, brand kit, logo overlay
- Priority queue, subtitle editor, batch (3 videos)
- Priority support

## 4. Enterprise — ₹2,499/mo / $39.99/mo (custom on request)
- 2,000 minutes / month (top-up available)
- Unlimited clips within minutes, max 20 clips per video
- Max video 120 min, 5 GB
- Up to 4K exports, highest quality
- Storage 200 GB, retention **Permanent by default** — or pick 30 / 60 / 90 / 180 days
- Team seats (5 included), API access, SSO (later), dedicated worker priority
- Custom retention, custom branding, SLA, account manager

## Watermark — forced ON for Starter + Creator, OFF for Pro + Enterprise
| Plan | Watermark |
|---|---|
| Starter (Free) | **ON** — ShortSage text + logo, burned into the pixels |
| Creator (₹299 / $4.99) | **ON** — ShortSage text + logo, burned into the pixels |
| Studio Pro (₹799 / $12.99) | **OFF** — no watermark |
| Enterprise (₹2,499 / $39.99) | **OFF** — no watermark |

The per-plan switch is the `watermark` field in `backend/data/plans.json`
(admin toggles it in `/handrika/plans`, PATCH `/api/admin/plans/{slug}`).
A user can never turn their own watermark off — the renderer checks the
plan server-side, not the dashboard.

**Admin customisation** (`/handrika/watermark`, GET/PATCH
`/api/admin/watermark`, X-Admin-Token): the text watermark and the logo
watermark are **separate switches** — turn either on or off on its own.
Admin sets the text (default "ShortSage"), the logo (URL now; R2 upload
lands in Phase 2), starting positions, opacity (0.3–0.8), font size and
text colour. The logo always sits in the corner opposite the text unless
the admin sets both positions explicitly.

**Hard to remove — how it works:** the watermark is **burned into the
video pixels with FFmpeg** (`drawtext` / `overlay`) at render time, in
the same filter chain as the clip itself. It is not a player overlay, not
metadata, not a subtitle track — there is no clean original hidden in the
file. Four layers work together: (1) the **text is bold** (bold, bottom-right style —
bold font, small but clear, semi-transparent, light text with a dark
shadow so it reads on light AND dark video) and it **moves** — every 2
seconds it jumps to the next corner (bottom-right → bottom-left →
top-right → top-left, cycling, with a slight drift), so no fixed crop
box or blur spot can ever cover it; (2) the **logo stays fixed
bottom-right**, just above the text's home corner, so text + logo read
as one brand mark when the text is home, and the frame always carries
marks in different places; (3) a **faint tiled repeat** of the text runs
**diagonally** across the whole frame at low opacity (two layers, opposite
directions), so no single blur spot or corner crop hides it; (4) an
**invisible forensic code** per user per clip (`SS-…`, generated by
`generate_forensic_code()` in `backend/app/watermark.py`, stored per clip
— Phase 4 embeds its bits into the video's luma LSB, so even if every
visible mark is attacked the clip can still be traced to the account).
The exact visible filter is built by `build_ffmpeg_watermark_filters()`
(Phase 4 worker calls it, passing the bold Noto Sans font for the text).

**Logo auto-transparency:** an uploaded logo (JPG/PNG with a white or
solid-colour background) is **automatically converted to a transparent
PNG** before it ever touches a video — `make_transparent()` in
`backend/app/watermark.py` (PIL + numpy: background colour sampled from
the corners, distance threshold with a soft edge) removes the background
and stores the transparent version. A logo is never burned in with a
white box around it. If the background is not a solid colour and cannot
be removed, the logo layer is skipped and the admin is told — never a
white box on the video.

**Honest limit:** no watermark is 100% unremovable. A determined attacker
with time and AI inpainting can attack any watermark. This design makes
removal very hard, slow, and visibly damaging — a blurred, cropped or
AI-cleaned copy looks obviously damaged, which is the point.

## Country lock — set once, never changeable by the user
Your country decides your billing currency: **India = ₹ (INR), every other country = $ (USD)**. The country is set once at signup — from the IP country (Cloudflare) or the country you pick on the signup form — and then it is **locked**. `PATCH /api/user/country` always returns 403: "Country is locked after signup. Contact support to change it." Only an admin can change it (`POST /api/admin/users/{id}/country`, X-Admin-Token, audit-logged). Settings shows the country as a disabled field with that message. The lock exists to prevent switching country to switch prices.

## Video ratios — user picks, 9:16 by default
The user picks the frame their clips render in. The **default is 9:16 (1080x1920, Shorts / Reels)** — a clip with no ratio chosen renders 9:16, so the user never has to pick anything. Other ratios are plan-gated, and the server enforces the gate (422), not just the picker:
| Ratio | Size | Plans |
|---|---|---|
| 9:16 Shorts / Reels (default) | 1080x1920 | All plans |
| 16:9 YouTube | 1920x1080 | Creator and above |
| 1:1 Feed | 1080x1080 | Creator and above |
| 4:5 Feed portrait | 1080x1350 | Studio Pro and above |
Admins manage ratios at `/handrika/ratios` (enable/disable, change the minimum plan, move the default). Rendering centre-crops the source to the target aspect and scales down to the target size — never upscaled beyond the source (`build_ffmpeg_ratio_filter()` in `backend/app/ratios.py`; real FFmpeg rendering is Phase 4).

## Captions — multi-language, admin-addable
Captions ship in 26 languages: English, Hindi, Telugu, Tamil, Kannada, Marathi, Gujarati, Bengali, Punjabi, Urdu, Spanish, French, German, Portuguese, Arabic, Japanese, Korean, Chinese, Russian, Indonesian, Turkish, Vietnamese, Thai, Malayalam, Odia and Assamese. Admins add more at `/handrika/captions/languages` — any language, any script, with its own font, so nothing renders as garbled boxes.
Availability depends on plan:
| Plan | Captions |
|---|---|
| Starter | English standard subtitles only |
| Creator | English, Hindi, Telugu captions |
| Studio Pro | All enabled languages + translation (EN/HI/TE and more) |
| Enterprise | All enabled languages + translation |

## Credit rules (configurable in admin)
- Transcription: 1 credit / minute of source
- AI analysis: 5 credits / video
- Rendering: 2 credits / clip-minute (rounded up)
- Re-render (style/crop only, no re-transcribe): 1 credit / clip-minute
- Translation: +2 credits / clip
- Failed render: 0 credits (auto-refund per policy)
- 1 minute processing = 1 credit for simplicity in v1; admin can change the table above.

## Retention / storage by plan — Permanent + user-selectable + delete anytime
`retention_days = null` in the plan store means **Permanent** (no auto-delete).

| Plan | Default retention | User can pick |
|---|---|---|
| Starter | 7 days | 7 days only (fixed) |
| Creator | 30 days | 7 / 14 / 30 days |
| Studio Pro | 90 days | 30 / 60 / 90 days / Permanent |
| Enterprise | Permanent | 30 / 60 / 90 / 180 days / Permanent |

- Change it per project: dashboard project view → retention dropdown →
  `PATCH /api/projects/{id}/retention`. The API validates the choice against
  the plan's allowed options (invalid choice → 422).
- **Delete anytime:** `DELETE /api/projects/{id}` (dashboard → Delete project)
  removes the source video, generated clips and transcripts immediately.
  Deleting an account schedules deletion of all objects + profile within 7 days
  (stated in Privacy Policy, not promised instant if backups exist).
- **Cleanup rule:** a nightly job deletes only expired, non-permanent objects
  (`expires_at` passed and `retention_days` not null). Permanent objects are
  deleted only when the user deletes the project/account. Users see the expiry
  date (or "Permanent") on every project.

## Refer and Earn (admin-configurable)
Each user gets a unique referral code + link (`/register?ref=CODE`).
Rules live in `backend/data/referrals.json` and are edited in Admin →
`/handrika/referrals` (GET/PATCH `/api/admin/referrals`, X-Admin-Token).

| Rule | Default |
|---|---|
| Max referrals per user | **10** (admin-configurable, 0–100) |
| Referrer reward (on referee email verification) | +30 minutes, +30 credits |
| Referee reward (on own email verification) | +15 minutes, +15 credits |
| Upgrade bonus (referrer, when referee upgrades to a paid plan) | 0 credits (admin can set it; paid by Phase 6 payments) |
| Reward trigger | Email verification only (`signup_verified`) |

- **No reward** for self-referral, for a referral from the same device as
  the referrer, for a disabled code, or beyond the limit (11th referral →
  422 "Referral limit reached (10)").
- Reward is **auto-credited** when the referee verifies their email
  (`GET /api/auth/verify-email` pays it) — there is no manual claim step.
- Users see their code, link, count / limit, earned total and referred
  users (masked emails) at `/dashboard/referrals`. Admins can disable a
  code and view all referrals at `/handrika/referrals`.

## Single device, single account
- One account per device. The frontend stores a random device UUID in
  localStorage (`shortsage-device-id`) and sends it as `X-Device-Id` on
  register/login. The server stores only that UUID + a truncated
  user-agent hash — no browser fingerprinting, no IP-only blocking.
- A different account registering/logging in from a device already bound
  to another **verified** account gets 403: "This device is already
  linked to another ShortSage account. One account per device." The same
  account logging in again from the same device is always allowed.
- A binding to an *unverified* account can be re-bound (an unverified
  claim never locks a device forever).
- Only an admin can unbind (`POST /api/admin/devices/{user_id}/unbind`).
  Users request an unbind from `/dashboard/referrals`; the request stays
  pending until an admin approves it. Every bind / block / unbind is
  written to the audit log (`backend/data/device_audit.log`).

## Email verification (SMTP)
- Verification emails are sent via SMTP (`SMTP_HOST`, `SMTP_PORT`,
  `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS`).
- Admin can view/edit host, port, from address and TLS in
  `/handrika/plans` → Email (SMTP) section (GET/PATCH `/api/admin/smtp`).
  The SMTP password is **never** shown or stored in the admin store — it
  stays in the backend environment only.
- Flow: register → "Check your email to verify" state → link
  (`/verify-email?token=…`, 24h, HMAC-signed, single-use) → verified.
  Resend: `POST /api/auth/send-verification`. If SMTP is not configured the
  endpoint returns 501 honestly; the token is logged server-side only.
