# Phase 8 video plan — Live Watch (~2 minutes)

> PLAN ONLY — prepared 2026-11-23 (8C). NOT RECORDED: recording needs a
> live browser + running dev servers (:3000/:8000 are DOWN after a
> runtime restart). A parent-side browser task must record this after
> the servers are restarted. Do not present this plan as a finished
> video.

Standing phase-video rule: ~2-minute video of the WHOLE app with
BEFORE/AFTER, showing the admin panel. For Phase 8 the story is:
before, a live stream's best moments were gone the second they aired;
after, ShortSage watches live, cuts the moment into a Short while the
stream is still running, and (own channel only) publishes it.

## Shots (in order, ~2:00 total)

| # | Shot | What to show on screen | Narration (approx.) |
|---|------|------------------------|---------------------|
| 1 | BEFORE — cold open (0:00–0:15) | A live YouTube stream playing; a great moment happens in chat ("THAT GOAL!!" flooding). Cut to black with text: "The moment aired. It's gone." | "A live stream's best moment lasts seconds. Miss it, and it's gone — there is no rewind, no replay." |
| 2 | AFTER — Live Watch dashboard (0:15–0:35) | Dashboard → Live Watch page. Paste a live link, tick the warning acknowledgement, pick Auto-cut, 60 s. Start watching. Elapsed timer, chat-rate, quota used. | "ShortSage Live Watch watches the stream as it happens — the chat, the words, the spikes — and catches the moment live." |
| 3 | Moment detected (0:35–0:55) | A moment appears in the feed with its real reason ("chat ×4.2 + score 78"). Tap Cut Short — or in Auto-cut it cuts itself. Show status going candidate → cutting → cut. | "When chat erupts and the words are worth it, that's a moment. One tap — or auto-cut — and the Short is rendering while the stream is still live." |
| 4 | The Short (0:55–1:15) | The cut Short previewing vertical 1080×1920, captions burned in, watermark. Show it listed as a normal clip in the session's project (preview / download / publish all work). | "It lands as a normal Short — captions, watermark, ready to preview, download, or publish. Cut from a three-minute rolling buffer. Nothing is ever downloaded." |
| 5 | Auto-publish, own channel only (1:15–1:30) | Start a watch on the user's OWN channel with the auto-publish box ticked (visible only in Auto-cut mode). A cut publishes automatically — show "Published to YouTube" + link. Then start a watch on someone else's stream: the box is gone, session reads "Drafts only". | "Your own channel? Cuts can publish themselves — three per watch, max. Anyone else's stream? Drafts only, always. Nothing posts by itself." |
| 6 | Admin panel + kill switch (1:30–1:50) | /handrika/live-watch: active sessions, per-session quota used, the quota ledger, settings (caps, poll floor), the kill switch stopping a watch. Then the beta feature page: live_watch, paid 100% / free 0%. | "Admins see every live watch, the quota ledger, and a kill switch per session. And Live Watch ships off — Studio Pro and Enterprise only, enabled per plan." |
| 7 | Close (1:50–2:00) | Split screen BEFORE/AFTER: missed moment vs. published Short. ShortSage logo + "Live Watch — watch live, cut live." | "Before: the moment was gone. After: it's a Short before the stream ends." |

## Recording notes (for the browser task)

- Needs dev servers running (:3000 frontend, :8000 backend) + a signed-in
  Studio Pro test account with the live_watch beta enabled (paid 100%).
- Use a REAL live stream for shots 2–4 if one is live at recording time
  (any public live stream, read live only — same as the 8B live proof);
  otherwise use the synthetic-feed test server — never a downloaded video.
- Shot 5 needs the HMKR FILMS channel connection for the own-channel
  part; the "someone else's stream" part can be any other live stream.
- Do NOT publish a real Short during recording except a private test
  upload on the owner's own channel with his say-so; the auto-publish
  demo can show the stub/session state instead of a live upload.
- Keep the in-app warning visible in shot 2 (it is part of the feature).
- Narration: plain words, no jargon. Total target ~2:00, hard cap 2:30.

## Honest limits to keep in the video (do not cut these)

- A moment missed live is gone — no rewind, no re-cut later.
- YouTube quota is the wall: ~1,800 units/hour of chat polling,
  ~5,600 units per 3-hour stream, 10,000/day total. Watching stops at
  90% of the day's quota.
- Live Watch reads the live stream outside YouTube's player; the
  no-download design lowers the ToS exposure, it does not remove it.
