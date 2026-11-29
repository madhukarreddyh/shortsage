# Auto-edit — whole-video clean-up (spec)

One-click automatic edit of a whole video: remove silences, dead air
and filler words from the full source video and produce one edited
version the user previews, then accepts or discards. The original
video is never touched.

## What already existed (reused, not rebuilt)

Per-clip cleaning (Phase 2, `backend/app/clip_clean.py`): preview
detection, FFmpeg silence detection, filler-word intervals from
word-level transcript timestamps, keep-segment building with the 35%
removal cap, the 30 ms crossfade join, caption re-timing
(`remap_segments`) and SRT writing (`render.build_srt`). Auto-edit
reuses all of these primitives on the whole-video window
`[0, duration]` instead of one clip window — no new cutting logic.

## Behaviour

- Requires an analysis (the transcript): without one the endpoints
  answer 422, "Analyze the video first — auto-edit needs the
  transcript to find silences and filler words." The Auto-edit box
  only shows once an analysis exists.
- Preview (`POST /api/projects/{id}/auto-edit/preview`, editor):
  detection only. Returns original/cleaned seconds, silence and
  filler seconds, the removal cap state, warnings, the spoken
  language, whether filler removal is Beta for that language, and
  the caption font status + note (from `captions.resolve_caption_font`
  on the transcript text — the same resolver the render uses).
  When nothing would be removed the preview says so honestly
  ("Nothing to remove — no silences or filler words were found in
  this video.") instead of offering an empty edit.
- Start (`POST /api/projects/{id}/auto-edit`, 202, editor): queues
  a job (`kind="auto_edit"`). Detection runs once at trigger time,
  so when there is nothing to remove the endpoint answers 422
  with the same honest message instead of queueing a job that
  would fail. A render-safety claim is taken first
  (same as a clean); **no processing minutes are charged** — the
  minutes were charged once at analyze, and auto-edit only
  re-renders from the stored transcript, like a clean/restyle.
  Starting while an auto-edit job is already running for the project
  returns the running job instead of a second one. Starting when an
  edited version already exists replaces it (old file deleted).
- Job (`process_auto_edit_job`): re-detects, builds the cleaned
  full-length video with `clip_clean.build_clean_source` (same
  resolution as the source, no watermark, no burned-in captions —
  it is a master edit, not a Short), re-times the transcript with
  `remap_segments`, writes the SRT from the re-timed segments, and
  ffprobe-validates the output duration against the preview (within
  0.75 s). On any failure the job fails honestly and no record is
  created; the original is untouched. The record's status is
  `"preview"` until the user decides.
- Accept (`POST /api/projects/{id}/auto-edit/accept`, editor):
  `"preview"` → `"accepted"`. The edited version is kept as the
  project's edited version (preview + download video + download
  subtitles). It does NOT replace the project source and does NOT
  change existing clips or the analysis — re-cutting highlights
  from the edited timeline is a follow-up, not this step.
- Discard (`POST /api/projects/{id}/auto-edit/discard`, editor):
  deletes the file, the SRT and the record.
- Read (`GET /api/projects/{id}/auto-edit`, viewer): the current
  record or `{auto_edit: null}`.
- Media (`GET /api/projects/{id}/auto-edit/video`,
  `GET /api/projects/{id}/auto-edit/srt`, viewer): the edited MP4
  / SRT via FileResponse, 404 when there is no accepted-or-preview
  record or the file is gone. The frontend loads them through the
  session token as blob URLs, like clip previews.
- One active edited version per project. Strength presets are the
  same as clip cleaning (gentle / normal / strong); the 35% removal
  cap and the minimum-length warning apply unchanged.
- Caption flow: the edited version keeps the same language as the
  analysis. For languages with no burned-in caption font
  (unsupported), the transcript and SRT are still written and the
  panel shows the resolver's reason (point-2 wording) — the edited
  master itself never has burned-in captions.
- Feature flag `auto_edit` (default ON, admin kill switch,
  `GET /api/flags` + the admin flags page). Off → 503 with a plain
  message, and the frontend hides the box.

## Files

- `backend/app/auto_edit.py` (new): store
  (`data/auto_edits.json`, env `SHORTSAGE_AUTO_EDITS_DATA_DIR`),
  files under `data/auto_edits/{project_id}.mp4|.srt`,
  preview / trigger / worker / accept / discard / read.
- `backend/app/uploads.py`: new `auto_edit` job kind.
- `backend/app/main.py`: the six endpoints above.
- `backend/app/flags.py` + admin flags page: the `auto_edit` flag.
- `frontend/src/lib/api.ts`: `AutoEditPreview` / `AutoEditRecord`
  + `previewAutoEdit` / `startAutoEdit` / `fetchAutoEdit` /
  `acceptAutoEdit` / `discardAutoEdit`.
- `frontend/src/app/dashboard/projects/[id]/page.tsx`: the
  Auto-edit box in the Transcript & highlights section.
- `backend/tests/test_auto_edit.py` (new): unit + live HTTP checks.

## Non-goals

- No re-analysis, no source replacement, no highlight/clip
  re-timing on accept. No minutes charged. No new provider,
  dependency or AI call (detection is FFmpeg + the stored
  transcript, both already in the codebase).
