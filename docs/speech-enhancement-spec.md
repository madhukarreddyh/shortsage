# Speech enhancement — spec (2026-11-26)

One-click speech enhancement for rendered clips and for whole videos.
The user hears the difference before they commit: every step reports
measured numbers, never a feeling.

## What it is

- **Per clip:** "Enhance speech" on a rendered clip. The enhanced clip
  is a NEW clip record (like a clean); the original stays untouched
  and "Undo" deletes the enhanced copy and brings the original back.
- **Per project:** "Enhance speech" on the whole video. One enhanced
  master per project (like auto-edit); the user previews it, then
  keeps it or discards it. Accepting keeps the enhanced version — it
  does NOT replace the project source and does NOT change existing
  clips or the analysis.

Both share one core (`backend/app/speech_enhance.py`). No new
provider, dependency, or AI call. No minutes are charged (a re-render
only, like a clean — the minutes were charged once, at analyze); a
render-safety claim is taken first. New feature flag
`speech_enhancement` (default ON, admin kill switch).

## How it works (measured, not guessed)

Enhancement is audio-only. The video stream is copied untouched, so
duration, resolution, burned-in captions and SRT timings never
change. The chain is FFmpeg only:

1. **Measure** the audio first (always, before any decision):
   - Loudness via the FFmpeg `loudnorm` measure pass (EBU R128,
     JSON output): integrated loudness (LUFS), true peak, loudness
     range.
   - Noise floor and speech level from the decoded 16 kHz mono PCM
     (numpy): the audio is split into 100 ms windows; the noise
     floor is the 10th percentile of window RMS (the quietest parts
     of the clip) and the speech level is the 90th percentile.
     SNR = speech − noise.
2. **Decide** from the measurement (never blindly):
   - Reduce background noise only when the noise floor is above
     −50 dBFS. `afftdn` with `nf` set a few dB ABOVE the measured
     noise floor and `nr` capped so the floor never goes below
     −60 dBFS. `nf` is also capped at 6 dB below the speech level,
     so quiet speech is never eaten.
   - Even out loudness only when the measured loudness is more than
     1 LU from the −16 LUFS target, using a dual-pass loudnorm with
     the measured values (`linear=true` — a plain gain, no pumping).
   - A gentle 80 Hz high-pass runs in both cases (rumble removal).
3. **Enhance** with one FFmpeg command (video copied, audio
   re-encoded AAC 128k), then re-measure the output and store the
   before/after numbers on the record. The output is ffprobe-validated
   (duration within 0.75 s, has audio, has video).

### Why the measurement drives the settings

Calibration on this VM (2026-11-26, synthetic + real speech):

- `afftdn`'s `nf` is the level BELOW which content counts as noise.
  The default `nf=-50` does nothing at all for −26 dBFS white noise
  (measured: 1 dB change, all of it loudnorm gain). With `nf` set
  above the noise (`nf=-20`, `nr=20`) the same noise fell 20 dB
  with speech untouched; on real speech + white noise the adaptive
  settings cut the noise floor 14.8 dB (−26.0 → −40.8 dBFS) and
  raised SNR from ~11 dB to ~28 dB.
- On already-clean audio `afftdn` can ADD artefacts (a 0.1 s tail
  at −20 dBFS after each phrase, measured) — so clean audio skips
  denoising entirely instead of being "enhanced" into worse audio.

### Honest cases

- **Already clear** (noise floor ≤ −50 dBFS and loudness within 1 LU
  of target): the preview says so in plain words and starting an
  enhancement is a 422 with the same message — exactly like
  auto-edit's nothing-to-remove.
- **No audio track / silent audio** (nothing audible, max level below
  −60 dBFS): a 422 with a plain message, never a silent output.
- **Noisy audio:** the preview states what will be done ("Background
  noise will be reduced, loudness evened out toward −16 LUFS") and the
  finished record states what WAS done, with measured before/after
  numbers (noise floor, loudness, SNR). The loudness is a plain gain,
  never compression, so when the speech peaks are already near full
  scale it lands as close to −16 LUFS as a plain gain allows (the
  noisy fixture lands at −17.3 LUFS, inside the 1.5 LU tolerance the
  suite asserts) — the preview always shows the real measured
  after-numbers, never the target as a promise. When denoise and
  normalize run together, the loudnorm gain is measured on the
  denoised audio (two stages), not on the original.

## API

Clip (editor role; a workspace Viewer gets 403):

- `POST /api/clips/{clip_id}/enhance/preview` — measurement + plan,
  no file, no minutes.
- `POST /api/clips/{clip_id}/enhance` (202) — queue the job; poll the
  returned job. Fails fast with 422 when the audio is already clear,
  has no audio, or the clip is already enhanced.
- `POST /api/clips/{clip_id}/enhance/undo` — delete the enhanced
  clip, return the original.

Project (editor role; a workspace Viewer gets 403):

- `POST /api/projects/{project_id}/enhance/preview` — measurement +
  plan for the whole video. Needs no analysis (enhancement never
  reads the transcript); needs a ready project with a local source.
- `POST /api/projects/{project_id}/enhance` (202) — queue the job.
  Starting twice returns the same running job; a fresh run replaces
  the previous enhanced version.
- `GET /api/projects/{project_id}/enhance` — the current record or
  `{enhancement: null}`.
- `POST /api/projects/{project_id}/enhance/accept` — preview →
  accepted. `POST /api/projects/{project_id}/enhance/discard` —
  delete the file and the record.
- `GET /api/projects/{project_id}/enhance/video` — the enhanced
  master as a download.

Response shapes (both surfaces carry the same measurement fields):

```
preview: {clip_id|project_id, language, duration_seconds,
  noise_dbfs, speech_dbfs, snr_db, loudness_lufs, true_peak_db,
  denoise, normalize, noise_after_dbfs_estimate, message, warnings}
record:  preview fields + {status: "preview"|"accepted",
  noise_after_dbfs, loudness_after_lufs, snr_after_db,
  video_url, created_at}
```

`noise_after_dbfs_estimate` is the preview's honest estimate
(measured noise − nr, floored at −60 dBFS); the record carries the
RE-measured numbers from the finished file.

## UI

- **Clip:** an "Enhance speech" box next to the clean-up box on the
  previewed clip. It shows the measured noise floor and loudness,
  what the enhancement will do (or that the audio is already clear),
  a "Check the audio" preview button and an "Enhance speech" button.
  The enhanced clip appears in the clip list like a cleaned clip,
  with its own player (before = original clip, after = enhanced
  clip) and a line of measured before/after numbers; "Undo — use
  original" deletes it.
- **Project:** an "Enhance speech" box next to the Auto-edit box
  (so it shows once the analysis exists, like Auto-edit — the API
  itself needs no analysis). Preview stats, "Check the audio",
  "Create enhanced version", then a preview player with measured
  before/after numbers and Keep / Download / Discard.
- Copy is plain and simple. No provider or model names, no language
  singled out, no emojis. The caption font status note shows where
  relevant (same as auto-edit).

## Rules that must not change

- The original clip / source video is never modified (verified by
  file hashes in the suite).
- Captions are untouched: burned-in captions survive (video copied),
  SRT timings are unchanged (clip: the original SRT is copied to the
  enhanced clip; project: no new SRT — the transcript still matches).
- A clip that is already enhanced cannot be enhanced again (undo
  first, like clean). A cleaned clip CAN be enhanced (from the
  cleaned copy); an enhanced clip CAN be cleaned (from the enhanced
  copy) — each step works from the latest version.
- Plans, prices, limits: untouched. Enhancement never charges
  minutes and never bypasses a plan limit.

## Follow-ups (not this step)

- Using an accepted project-level enhanced master as the source for
  future renders (today renders still use the original source).
- A "strong" mode with a higher `nr` cap for very noisy audio.
- Real-editor / real-user listening check (the suite measures
  numbers; ears are still owed).
