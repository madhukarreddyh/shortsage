# XML export — project timeline for desktop editors (spec)

## What it is

One button on the project page ("Export XML", in the Download centre)
downloads the project's rendered clips as a timeline file a desktop
video editor can open — Final Cut Pro, DaVinci Resolve, or Premiere
Pro — so the user can keep editing outside ShortSage: re-order,
trim, add transitions, restyle captions.

## Format choice: Final Cut Pro XML (FCPXML) 1.11

- FCPXML is the one timeline format all three editors import:
  Final Cut Pro (native), DaVinci Resolve (File > Import > Timeline),
  Premiere Pro (File > Import, FCPXML).
- Version 1.11 (not the newest 1.14): every feature used here
  (`asset-clip`, `caption`, rational times) exists in 1.11, and 1.11
  is the version Resolve and Premiere accept most reliably. A newer
  version would buy nothing and risk an import rejection.
- Times are rational seconds on the frames of the sequence
  (`720/25s`, `23s`) — never floats — per Apple's FCPXML Reference.
- Captions use the native FCPXML `<caption>` element (since 1.8),
  role `iTT?captionFormat=ITT.<lang>`, anchored to the clip they
  belong to, with the transcript text. That is the format's own
  caption mechanism — no invented extension.

## What the file contains

- One `<asset>` per rendered clip (status `done`, MP4 file on disk),
  in the project's display order.
- One `<asset-clip>` per clip in the `<spine>`, back to back from
  `0s`, each using the full rendered clip file (`start="0s"`).
- The format comes from probing the first clip file (width, height,
  frame rate, audio rate) — never guessed from the plan or the
  filename.
- One `<caption>` per transcript segment overlapping the clip,
  clip-relative, from the same segments the clip's SRT is built
  from. Captions travel even for languages whose captions ShortSage
  cannot burn in — the transcript is still the user's words, and
  the editor can style them there.
- A `<note>` on the sequence saying the file came from ShortSage
  and that it belongs next to the clip files.

## Media relinking — why the file names matter

- Each `<media-rep>` points at a file name, not a path on this
  server: `{NN} - {title}.mp4` — exactly the names the
  "Download all clips (ZIP)" uses. The ZIP also contains the
  `.fcpxml` itself, so unzipping gives a folder the editor can
  open straight away. The standalone Export XML download is the
  same file; the page says to open it from the same folder as the
  clip files.
- The entry-name rule lives in one place (`xml_export.clip_entry_name`)
  and the ZIP builder uses it, so the two can never drift apart.

## What it never does

- Never invents clips, timings, or words: every clip, start, end,
  and caption comes from the project's real records. A clip whose
  file is gone is skipped; if none remain, the export answers 422
  with a plain-words message instead of an empty timeline.
- Never re-renders, re-transcribes, or charges minutes: the XML is
  built from records + one ffprobe per clip file.
- Never changes plans, prices, or limits. The endpoint is a plain
  download (viewer role, like "Download all clips").
- No transitions, no effects, no colour work, no combined videos:
  the timeline is the clips, in order, with their captions. The
  editor is where the rest happens.

## Endpoint

`GET /api/projects/{project_id}/export-xml` — 404 unknown project,
403 another account, 422 no rendered clips yet. Returns the
`.fcpxml` as an attachment.

## Limits (honest)

- The file has not been opened in Final Cut Pro, Resolve, or
  Premiere Pro on this machine (none is installed here) — the suite
  validates well-formedness, the FCPXML structure (version,
  resources, spine, cumulative offsets, caption roles and text),
  and that every media name in the XML is a file in the ZIP.
  A real-editor import is still owed and is called out in the
  test report.
- Captions are segment-level (one cue per transcript segment), not
  the word-grouped lines the caption editor shows.
- Clips are the rendered vertical files; the timeline does not
  carry the original source video, so trims cannot be extended
  past a clip's edges in the editor.
