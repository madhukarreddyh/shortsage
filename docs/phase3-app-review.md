# Phase 3 — Platform app applications (DAY ONE)

Meta (Instagram + Facebook) and TikTok reviews take weeks. Start these
applications on day one of Phase 3; the code in this phase works in
testing/sandbox mode until the reviews pass. Nothing here is submitted
automatically — the owner must do the steps marked OWNER.

## What ShortSage publishes (for both applications)

- ShortSage turns a user's long video into vertical Shorts. The user
  picks one rendered clip, picks the account, title, description and
  visibility, and presses Publish (or schedules it). ShortSage uploads
  only that clip, to that account, on that press. Nothing is ever
  posted without the user's press for that clip.
- Platforms: YouTube (done, Phase 2), Instagram Reels, Facebook Page
  Reels, TikTok Direct Post.
- Scopes requested are the minimum for publishing only. ShortSage
  never reads a user's feed, messages, followers or analytics beyond
  the account name/id needed to show which account is connected.

## 1. Meta app (Instagram + Facebook) — developers.facebook.com

### App setup (OWNER, ~30 min)
1. Create a Meta app (type: Business) at developers.facebook.com.
   App name: **ShortSage**. Icon: 1024x1024 PNG.
2. Add products: **Facebook Login** (covers Instagram-via-Page and
   Facebook Page Reels) and **Instagram API with Instagram Login**
   (kept for a later direct-Instagram option).
   - Facebook Login path (chosen for ShortSage): the user signs in
     with Facebook; ShortSage lists the Pages they manage, they pick
     one, and the linked Instagram professional account is resolved
     from that Page. Scopes: `instagram_basic`,
     `instagram_content_publish`, `pages_read_engagement`,
     `pages_show_list`, `pages_manage_posts`. Host:
     `graph.facebook.com`, Graph API v26.0.
   - Instagram Login path (not built in Phase 3 — an alternative for
     users with no Facebook Page): the user signs in with Instagram;
     scopes `instagram_business_basic` +
     `instagram_business_content_publish`; host `graph.instagram.com`.
3. Set the app's Privacy Policy URL to
   `https://shortsage.vercel.app/privacy` and Terms of Service URL to
   `https://shortsage.vercel.app/terms`. Both pages already describe
   connected accounts (what ShortSage stores, that it only uploads
   clips the user chooses, and how to disconnect).
4. Add a test Instagram professional account (Business or Creator —
   personal accounts cannot publish through the API) and a test
   Facebook Page the owner manages. In testing mode only people with
   a role on the app can connect, so add the owner as an app admin.
5. Save the app ID + app secret in the ShortSage admin panel
   (Admin → Connected accounts → Meta app) or as env vars
   `META_APP_ID` / `META_APP_SECRET`. The secret is never shown in
   the UI and never leaves the server.

### App Review — what Meta asks for
- **Permissions to request Advanced Access:**
  `instagram_business_content_publish` (publish Reels),
  `instagram_business_basic` (read the profile),
  `pages_manage_posts`, `pages_read_engagement`, `pages_show_list`
  (Facebook Page Reels).
- **Business Verification** is required for Advanced Access (publishing
  for accounts the business does not own). The owner must verify the
  business (legal name HANDRIKA MADHUKAR REDDY) — Meta asks for
  business documents; this is the long pole, start it first.
- **Screencast / demo video** (record after the Phase 3 UI is live on
  the test deploy): see "Demo video script" below. Show the whole
  flow: sign in → connect Instagram → pick a clip → Publish → the
  Reel live on Instagram; same for a Facebook Page Reel; show the
  scheduler and the Disconnect button.
- **Review notes to paste:** "ShortSage is a video repurposing tool.
  A user uploads their own long video, ShortSage cuts vertical
  Shorts, and the user picks one clip and presses Publish to post it
  as a Reel to their own Instagram professional account (or their own
  Facebook Page). The app requests only the publish scope and the
  basic profile scope. No content is posted without the user's press
  for that clip. Test account: <owner's test IG handle>."

### Honest limits while review is pending
- Only accounts of people with a role on the Meta app can connect
  (testing mode). The UI says so when the Meta app is not approved:
  admin setting `instagram_review_status` / `facebook_review_status`
  = "pending".
- Instagram: 50 API-published posts per rolling 24h per account;
  Reels 3 s–15 min, up to 300 MB, 9:16, H.264/HEVC.
- Facebook: 30 API-published Reels per 24h moving period per Page;
  Reels 3–90 s, 9:16, 24–60 fps. Reels can only go to a Page, never
  to a personal profile.

## 2. TikTok app — developers.tiktok.com

### App setup (OWNER, ~30 min)
1. Create a developer account and an app named **ShortSage** at
   developers.tiktok.com. Icon 1024x1024 (up to 5 MB).
2. Add the **Content Posting API** product; enable **Direct Post**
   (scope `video.publish`). Do NOT add `video.upload` (inbox drafts)
   — ShortSage posts directly, it does not send drafts.
3. Configure the redirect URI used by ShortSage (the app's
   `/api/connections/tiktok/callback` URL on the live domain) and
   verify ownership of every URL the app uses (URL verification is
   required for Content Posting API apps).
4. Write the app description: what ShortSage does, with a real
   website (not just a landing/login page) and visible Privacy Policy
   and Terms links (same URLs as above).
5. Save the client key + client secret in the ShortSage admin panel
   (Admin → TikTok publishing) or as env vars `TIKTOK_CLIENT_KEY` /
   `TIKTOK_CLIENT_SECRET`. The secret is never shown in the UI.
   (The client key `awa6c5dfuk57uuqa` already exists from the earlier
   TikTok work; confirm it belongs to the "ShortSage" app and the
   secret is the one saved.)

### Content Posting Audit — what TikTok asks for
- **Demo video of the full flow** (up to 5 videos, 50 MB each; an
  app that has never been approved must record it in the sandbox):
  see "Demo video script" below. Reviewers check the posting screen
  against TikTok's UX rules, so the publish dialog MUST show: the
  creator's nickname, the privacy options the creator is allowed to
  pick, a Commercial Content disclosure (Brand Partnership / Your
  Brand checkboxes), and music-usage consent. All four are in the
  ShortSage publish dialog.
- **Audit takes 2–6 weeks** (TikTok: "several days to two weeks" for
  app review, longer for the audit; budget 6 weeks). Any later app
  change must be submitted for re-review.
- TikTok requires the client to serve a wide audience, not private
  or internal use — the application must describe ShortSage as a
  public creator tool.

### Honest limits while the audit is pending
- Every post is forced to **private** (`SELF_ONLY`), even if the
  user picks Everyone. The posting account itself must be private,
  and at most **5 users** can post through the app in 24 hours.
  The UI shows "Your video was uploaded as private because
  ShortSage is awaiting TikTok approval." (admin setting
  `tiktok_audit_status` = "pending").
- Direct Post: 6 requests/min per user token; about 15 posts/day
  per creator account. Access tokens last 24 h (ShortSage refreshes
  them automatically before a scheduled post runs).

## Demo video script (record once Phase 3 is on the test deploy)

Record a screen capture with voiceover, one continuous take per
platform (no cuts inside the publish flow). Total ~3 minutes.

1. (0:00) ShortSage home page; sign in as the test user.
2. (0:20) Dashboard → open a project with a rendered clip.
3. (0:35) Settings → Connected accounts → Connect Instagram → the
   Meta login screen → grant only the publish + basic scopes →
   back in ShortSage, "@testcreator connected".
4. (1:00) Back on the clip → Publish to Instagram → caption shown →
   press Post → job shows "processing" → "published" with the link
   → open the Reel on instagram.com (show it live).
5. (1:40) Same clip → Publish to Facebook → pick the test Page →
   press Post → open the Reel on the Page.
6. (2:10) Same clip → Publish to TikTok → privacy options shown,
   creator nickname shown, Commercial Content checkbox + music
   consent shown → press Post → "published" (private while unaudited).
7. (2:40) Scheduler: schedule a clip for tomorrow 10:00 IST → the
   schedule page shows it in the week view → Cancel it (shows cancel
   works) → Disconnect TikTok (shows disconnect deletes the token).
8. (2:55) Admin panel → Connected accounts: counts, jobs by status,
   quota, kill switches.

## What is ready now vs what still needs the owner

READY (in this repo, Phase 3):
- [x] Per-user OAuth code for Instagram (Instagram Login),
  Facebook (Facebook Login + Page token) and TikTok (Content
  Posting API Direct Post), tokens encrypted at rest, Disconnect
  revokes + deletes.
- [x] Publish dialog with per-platform tabs, TikTok UX rules
  (creator nickname, privacy options, commercial-content
  disclosure, music consent), scheduler with timezone + idempotency.
- [x] Privacy Policy + Terms pages describing connected accounts.
- [x] Admin Connected accounts page with counts, jobs, quota,
  kill switches and review/audit status settings.

NEEDS THE OWNER (cannot be done by the assistant):
- [ ] Meta: create the app, add Instagram + Facebook Login
  products, set Privacy/Terms URLs, verify the business, submit
  for App Review with the demo video.
- [ ] TikTok: confirm the "ShortSage" app + client key, save the
  client secret in the admin panel, submit for the Content Posting
  Audit with the demo video.
- [ ] Facebook: link a Facebook Page in Meta Accounts Center (the
  owner must do this in their own Facebook account; no one else can).
- [ ] Record the demo video on the test deploy (needs the owner's
  test Instagram professional account + Facebook Page + TikTok
  account, all in testing mode).
- [ ] A real website on the live domain (not just a landing/login
  page) before TikTok review — the test deploy counts once the
  pricing/features pages are live.
