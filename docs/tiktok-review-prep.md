# TikTok review submission — prep (2026-11-22)

App: ShortSage (ID 7710935616879495186, client key awa6c5dfuk57uuqa)
Console: https://developers.tiktok.com/app/7710935616879495186/pending

## The 8 items — status
1. App icon 1024x1024 — DONE: docs/brand/shortsage-app-icon-1024.png (mark on dark #090A0F, verified visually)
2. Category — user order 2026-11-22 ~18:23 IST: NOT Entertainment. Pick in order: Photo & Video, else Productivity, else Tools (video-creation AI tool)
3. Description — DRAFT (113/120 chars):
   ShortSage turns long videos into viral vertical Shorts — AI highlights, face-centred crop and one-tap publishing.
4. Terms of Service URL — FILLED 2026-11-22 ~18:20 IST (temporary): https://drive.google.com/file/d/1aBJpo2hnED82fXVoQb9X-_FHeb_LQjYd/view?usp=drivesdk (public Drive copy of the real terms; replace with the real site URL after deployment)
5. Privacy Policy URL — FILLED 2026-11-22 ~18:20 IST (temporary): https://drive.google.com/file/d/13OLFW-LW7RyvVYvyxIUlG1aSHa9Vm3Qu/view?usp=drivesdk (public Drive copy of the real policy; replace after deployment)
6. Platforms — Web (ShortSage is a web app)
7. App review explanation — DRAFT (535/1000 chars):
   ShortSage is a web app that turns long videos into short vertical clips. A user uploads a long video, our AI finds the best highlight moments, and the app renders them as 9:16 clips with subtitles. When the user chooses to publish, they connect their own TikTok account with Login Kit, pick a clip, and ShortSage uploads it as a draft through the Content Posting API (video.upload scope) so the creator can review and post it in TikTok. We never post anything without the user pressing Publish, and we only upload the clip they choose.
8. Demo video — PARTIAL: docs/video/ShortSage_Real_Episode_Demo.mp4 (4m53s) shows the full clipping flow
   (upload → AI highlights → render → combine), but it cannot show the TikTok posting step yet because the
   TikTok publish integration is NOT built in code. A complete demo needs the publish step built first.

## Still needed before submit
- Deploy ShortSage (unblocks Terms/Privacy URLs) + retrieve the masked client secret (user paste).
- Build the TikTok publish integration in code, then record a demo that includes the posting step.
