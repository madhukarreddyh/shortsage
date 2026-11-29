# Prompt-to-clip / topic search — spec (2026-11-26)

## Goal

The user types a moment or topic in plain words ("the part where he
talks about money") and ShortSage finds the matching moments in the
video and offers them as clips — preview, render, and publish exactly
like normal clips.

## Matching approach (decided)

**Keyword search over the transcript segments, with a rerank.**
No embeddings exist anywhere in this codebase and no new provider
or API dependency is added. The search is deterministic, free, and
runs server-side over the saved analysis transcript:

1. Tokenize the prompt (Unicode words, case-folded); drop a small
   English stopword list ("the part where he talks about" → "money").
   A prompt with no usable words left gets an honest message, never
   a guessed search.
2. Score every transcript segment by matched query terms (distinct
   terms matter most; repeated hits and terms close together score
   extra; an exact phrase match scores extra).
3. Build clip windows on segment boundaries around the matches
   (merge matches within ~10 s; extend forward for the payoff,
   capped at the project's max clip length, default 60 s; never
   shorter than 3 s). The shared `validate_highlights` validator
   is the final safety net when a match becomes a clip (the
   `PATCH /highlights` save clamps, dedups >50% overlap, caps
   at 20) — the search response itself keeps score order.
4. Return the top 5 with start/end, title, a short reason built
   only from the actual matched words ("You asked for 'money'. The
   speaker says 'money' 2 times in this moment."), and the matched
   snippet. A prompt with no match returns an empty list and says
   so honestly — never an unrelated clip, never an invented moment.

Semantic matching (embeddings) was considered and NOT built: it
would need a new capability (no embedding call exists in the
codebase) and a per-search AI call; keyword search covers the
plain-words use case ("money", a name, a place) without cost.

## Language and captions

- The search runs over the project's own transcript, in the
  project's language (forced or detected). A prompt in another
  language than the transcript simply finds nothing — reported
  honestly. A non-English prompt (Telugu, Hindi, …) works the same
  way: Unicode tokenization, no English-only assumptions.
- Caption font status comes from `captions.resolve_caption_font`
  for the project language, with the matched text as the sample
  (this is what decides Kurdish/Sindhi Arabic-script text).
  Unsupported languages (Pashto; Kurdish/Sindhi Arabic-script
  text) still return transcript-based matches; each result carries
  `caption_font_status` + `caption_font_note` (the point-2 reason),
  and the clip renders without burned-in captions — the render
  worker resolves the same status again at render time.

## API

`POST /api/projects/{project_id}/search-moments` (signed-in,
project viewer or better — read-only, no minutes charged, no AI
call). Body: `{prompt}` (max 200 chars). 404 when the project or
its analysis is missing; 422 when the prompt is empty. Response:
`{project_id, language, prompt, keywords, matches[], message,
caption_font_status, caption_font_note}`. `matches[]` items are
highlight-shaped (`start, end, title, reason, snippet,
matched_terms, score`) so the UI can add one to the saved clip
selection through the existing `PATCH /highlights` flow — no new
clip-creation endpoint.

## UI

A "Find a moment..." search box on the project page, inside the
Transcript & highlights section (only once an analysis exists).
Results show timestamp, reason, snippet, and a "Make a clip"
button per result, which adds it to the clip list exactly like
"Add my own clip" (then Save + Render as usual). No match shows
the honest message. The caption note shows when the language has
no burned-in captions. Copy is plain and simple; no provider or
model names; no language singled out; no emojis.

## Tests

`backend/tests/test_prompt_to_clip.py` (own uvicorn, isolated
data dirs): unit checks on the matcher (English / Telugu /
Pashto fixtures, no-match, stopwords-only, overlap dedup,
window bounds) + live HTTP checks on real analysed videos
(English, Hindi, Telugu test videos; Pashto via a seeded
analysis) including "make a clip" through PATCH /highlights.
