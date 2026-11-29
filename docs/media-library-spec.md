# Media library spec — music, sound effects, motion graphics

Free background music, sound effects and motion-graphics overlays a
user can add to a rendered clip or a whole video. Everything comes
from free sources only. Nothing is committed, pushed or deployed by
this step (dev only).

## Sources and licences (checked 2026-11-26)

**Pixabay (stock audio + stock animation video).** All content on
Pixabay — photos, videos, music and sound effects — is free under
the Pixabay Content License: free for commercial use, including
modification, with no attribution required. You may not sell or
redistribute a file unaltered, put it on another stock platform,
use it as a trademark, or show an identifiable person in a bad
light / imply endorsement. Pixabay's API covers images and videos
only — music and sound effects are NOT available through the API
(Pixabay API docs; confirmed by search 2026-11-26), so the music
and SFX in this library come from a built-in catalogue of real
Pixabay files (direct CDN links), not from a live search. The API
key is still needed for live animation-video search (see below).

**Built-in catalogue — how each item was verified.** Every audio
URL was checked live on 2026-11-26: HEAD returned 200 with
`audio/mpeg`, and the file was downloaded and measured with ffprobe
(duration below). Titles are ShortSage's plain descriptions of
what the item is verified to be used for — the original creator
titles are not recoverable from the files (no ID3 tags) and the
API does not expose audio metadata, so no creator title is claimed.
Author is shown as "Pixabay" (the source), never a guessed name.
The page link for each audio item is Pixabay's browse page for
that media type, not a per-item page (none is known).

Music (5) — all `https://cdn.pixabay.com/audio/...`:

| id | name | length | file | verified use |
|---|---|---|---|---|
| music-slideshow | Slideshow soundtrack | 104.0 s | 2022/03/23/audio_07b2a04be3.mp3 | background music in public Shotstack slideshow tutorials |
| music-page | Background music | 100.0 s | 2023/05/21/audio_310c30ff46.mp3 | page background music in a public demo |
| music-sting | Short music sting | 14.9 s | 2022/02/21/audio_4e7e25d719.mp3 | soundtrack in a Shotstack marketing video |
| music-loop | Music loop | 18.3 s | 2024/09/29/audio_5c67567261.mp3 | track in an audio-visualizer demo |
| music-game | Game background music | 42.5 s | 2022/03/09/audio_d5b8225d33.mp3 | background music in a public rocket-landing game |

Sound effects (5):

| id | name | length | file | verified use |
|---|---|---|---|---|
| sfx-applause | Applause | 3.3 s | 2023/10/18/audio_29c8b4314c.mp3 | crowd applause sound |
| sfx-explosion | Explosion | 6.6 s | 2024/02/08/audio_b7f03fb030.mp3 | explosion sound |
| sfx-rocket | Rocket | 26.6 s | 2024/10/22/audio_4ea8695cbf.mp3 | rocket sound |
| sfx-beep | Timer beep | 3.0 s | 2024/07/11/audio_7e5021ff67.mp3 | short beep used as a timer sound |
| sfx-landing | Landing clunk | 2.7 s | 2021/08/09/audio_a823b87433.mp3 | short mechanical sound used for landing legs |

One candidate was dropped: `audio_1e824452a9.mp3` (244.7 s) is
labelled "boosterSound" in the game that uses it, but a 4-minute
file does not match a short effect — its contents could not be
described honestly, so it is not in the catalogue.

**Generated overlays (ShortSage-made, no rights question).**
Three animated overlays are generated on the server with ffmpeg
and cached: "Lower third" (dark band across the bottom),
"Top banner" (dark band across the top) and "Light sweep" (a soft
light band that moves across the frame). Each fades in and out.
Source "ShortSage", licence "Made by ShortSage — free to use in
your videos."

**Live search.** `GET /api/media-library?q=&kind=&live=true`
filters the built-in catalogue by name/tags and, for
`kind=motion` with a Pixabay API key configured, also searches
the Pixabay videos API (`video_type=animation`) — the same key
B-roll uses, the same 24-hour search cache, the same
server-side download cache. With no key, motion search returns
the three generated overlays and says plainly that stock
animation search needs a Pixabay key. Music/SFX live search
does not exist (the API has no audio endpoint) — the built-in
catalogue is the whole music/SFX library, and the response
says so.

## Behaviour

- **Preview before adding.** Music/SFX preview in the browser
  from the item's direct URL (`<audio>`); motion overlays are
  shown by name, position and duration and can be toggled on/off
  in the record before anything is applied. Nothing is applied
  until the user presses "Apply".
- **Non-destructive.** Adding items only changes the clip/project
  library record. Applying renders a NEW clip (per clip) or ONE
  master file (per project); the original is never touched.
  Removing an item from the record, or Undo on an applied clip,
  deletes only the new copy. A clip with library items applied
  cannot be applied again — undo it first (same rule as clean /
  enhance).
- **Timing never changes.** Music loops to the clip length, SFX
  sit at offsets inside the clip, overlays sit in time windows.
  Duration, resolution, burned-in captions and SRT timings never
  change; the SRT is copied to the new clip.
- **Audio mix (sample-exact, numpy).** This VM's ffmpeg 8.1.2 has
  a 2x timebase bug on `adelay`/`afade` time parameters
  (AGENTS.md), so fades and placement are done sample-exact in
  numpy on decoded PCM, never with ffmpeg delay/fade filters.
  Music is mixed at volume 0.2 by default (under the speech),
  SFX at 0.8. Fades are 0.5 s linear in/out. If the mix would clip,
  one linear gain scales the whole mix to peak 0.99 (no
  compression — the voice stays natural). A clip with no audio
  track still accepts music/SFX (they become the audio track);
  an overlay-only apply on a no-audio clip keeps it video-only.
  Decoding keeps the file's native channel count and duplicates a
  mono track to stereo in numpy — ffmpeg's own mono-to-stereo
  upmix scales by 1/√2, which would make a mono clip ~3 dB
  quieter after an apply (caught by the suite 2026-11-26).
- **No minutes, no plan changes.** Applying is a re-render only:
  a render-safety claim is taken first, the real render seconds
  are recorded as kind="rerender", and no processing minutes are
  charged (the minutes were charged once, at analyze) — same as
  clean / enhance / auto-edit.
- **Licence shown everywhere.** Every item in every response
  carries `source`, `licence` and `page_url`. The UI shows the
  credit line ("Music from Pixabay" / "Sound from Pixabay" /
  "Made by ShortSage") under each item. No AI provider names
  appear in any user-facing copy.

## Records

One JSON store, `backend/data/media_library.json` (env override
`SHORTSAGE_MEDIA_LIBRARY_DATA_DIR`, same pattern as B-roll):
`{"clips": {clip_id: record}, "projects": {project_id: record}}`.

Record: `{scope_id, music: item | null, sfx: [entry], overlays:
[entry], applied_clip_id | null, status ("preview"|"accepted"
for projects), created_at, updated_at}`. An entry is the item
snapshot (id, kind, title, source, licence, page_url, author,
duration_sec, download_url, preview_url) plus its placement
(`volume` for audio; `position`, `start_sec`, `duration_sec`
for overlays; `start_sec`, `volume` for SFX). Entries carry a
stable `entry_id` for removal. No local file paths ever leak.

## Endpoints (all behind the `media_library` flag, default ON)

- `GET /api/media-library?q=&kind=&licence=&live=` — public
  catalogue search: all items with licence and source. `kind`
  is music / sfx / motion; `licence` is a substring match (the
  Pixabay licence is a long text). `live=true` also searches
  Pixabay for animation videos when a key is configured. Never
  returns a local path.
- `GET /api/media-library/provider-status` — whether live
  Pixabay animation search is available, and the licence notes.
  The key itself is never included.
- `GET /api/media-library/{item_id}/download` — 307 redirect to
  the item's source URL (preview / download). 404 for an unknown
  item or a built-in overlay (no file to download).
- `GET /api/clips/{clip_id}/library` — the clip's record.
- `POST /api/clips/{clip_id}/library/add` — add one item
  (`kind` music|sfx|overlay; `item_id` for a catalogue or live
  stock item, `style` for a built-in overlay; music replaces the
  current track; sfx/overlay append). 422 on unknown item, bad
  times, or a clip that is not rendered yet. 403 for a workspace
  Viewer. The response includes a plain `message` saying what
  was added (and when a SFX/overlay was trimmed to fit).
- `DELETE /api/clips/{clip_id}/library/{entry_id}` — remove one
  item; `entry_id` = `music` clears the track.
- `POST /api/clips/{clip_id}/library/apply` (202) — queue the
  apply job; poll the job. Fails fast with 422 when the record
  is empty. Takes a render-safety claim first (re-render caps),
  dropped on failure — same as a clean / enhance.
- `POST /api/clips/{clip_id}/library/undo` — delete the applied
  clip, original back. `clip_id` is the applied clip's id.
- `GET /api/projects/{project_id}/library`,
  `POST /api/projects/{project_id}/library/add`,
  `DELETE /api/projects/{project_id}/library/{entry_id}`,
  `POST /api/projects/{project_id}/library/apply` (202),
  `GET /api/projects/{project_id}/library/video`,
  `GET /api/projects/{project_id}/library/srt`,
  `POST /api/projects/{project_id}/library/accept`,
  `POST /api/projects/{project_id}/library/discard` — same record
  shape for the whole video; one master file per project;
  accept keeps it, discard deletes it (like auto-edit).

## What is NOT in this step

- No live music/SFX search (no API exists for it).
- No per-item Pixabay page links for the built-in audio (the
  pages are not known; the browse pages are linked instead).
- No upload of the user's own music/SFX (only the library).
- No volume ducking tied to speech (music sits at a fixed low
  volume under the speech).
