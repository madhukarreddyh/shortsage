# Recipes — spec (2026-11-26)

## Goal

The user picks a recipe with one tap — "Podcast highlights", "Quick
tips", "Story moments", "Viral shorts" — and ShortSage applies that
recipe's settings to the project in one go, instead of the user
setting each option by hand. After applying, the page shows exactly
what changed, and the user can adjust any of the settings afterwards.

## What a recipe is (and is not)

A recipe is a shortcut for settings the user could already pick by
hand. It sets only settings that already exist on a project:

- `max_clip_sec` — the max length of each clip (15 / 30 / 60 / 90 /
  120 / 180, default 60). Stored on the project, validated by the
  existing `clip_duration.validate_max_clip_sec`, and enforced
  server-side everywhere: the next analysis picks highlights at the
  new length, renders never exceed it.
- Clean-up defaults — `remove_silence`, `remove_fillers`, `strength`
  (gentle / normal / strong, the Phase 2 `clip_clean.STRENGTHS`).
  Stored on the project as the defaults for the per-clip clean-up
  box and the auto-edit box. Each clean or auto-edit action still
  sends its own values and the server still validates them — the
  recipe only sets what the boxes start with.

A recipe NEVER sets, and cannot be used to bypass:

- the plan (no plan, minutes, or limits change — a recipe applies
  the same on Free and Studio Pro);
- the transcription quality (Standard / Pro stays the user's own
  choice at analysis time; a free account picking Pro after its one
  trial video is spent still gets the 402 upgrade refusal);
- the transcription language (content-dependent — the video's own
  language, forced or detected);
- the caption language (content-dependent);
- the clip count (the per-project clip cap is plan-derived and
  admin-configured; the user still picks the final clips from the
  highlights).

Caption style is deliberately NOT part of a recipe: it is a
user-level preference, not a per-project setting, and a recipe must
not silently change it.

## The recipes (4)

| Slug | Name | Clip length | Silences | Filler words | Strength |
|---|---|---|---|---|---|
| `podcast` | Podcast highlights | 90 s | removed | removed | gentle |
| `quick-tips` | Quick tips | 30 s | removed | removed | normal |
| `story` | Story moments | 60 s | removed | kept | normal |
| `viral` | Viral shorts | 15 s | removed | removed | strong |

- Podcast highlights: long conversations, kept whole — one
  complete thought per clip. Gentle clean-up so long-form speech
  is not cut too aggressively.
- Quick tips: short, punchy how-to moments, straight to the point.
- Story moments: talking-head stories, one complete moment each,
  with natural pauses kept (filler words stay, so the story still
  sounds like the speaker).
- Viral shorts: the shortest, punchiest moments — tight cuts, no
  dead air.

Every recipe differs from every other in at least one setting, so
applying a different recipe always changes something visible.

## Storage

The recipe slug and its settings live on the project record
(`projects.attach_source`, in-memory like the rest of the project
store): `recipe`, `max_clip_sec` (already stored), plus the new
`clean_remove_silence`, `clean_remove_fillers`, `clean_strength`.
A project that never had a recipe has none of these fields — the
page then behaves exactly as before (60 s, silences and fillers on,
normal strength).

A stored recipe is only true while its settings hold: setting the
clip length by hand to a value different from the stored recipe's
length clears the stored recipe (in `set_clip_duration`). The
picker highlights a recipe only when the current settings match it
exactly, so it never shows a recipe as active after the user
changed a setting by hand.

## API

`GET /api/recipes` (public, no sign-in needed — the same as the
caption font-status and transcription-language lists). Returns
`{"recipes": [{slug, name, description, settings}]}` in a fixed
order. No provider or model names anywhere in the payload.

`POST /api/projects/{project_id}/recipe` (signed-in, editor role
or above — the same gate as the clip-length and highlights
endpoints; a viewer gets 403, a non-member gets 404). Body:
`{"recipe": "<slug>"}`. Unknown or empty slug is a 422 with a
plain message pointing at `GET /api/recipes`; unknown project is
404. Returns `{"project_id", "recipe", "name", "applied", "settings",
"message"}` where `applied` is a plain-words list of what changed
("Clips up to 90 seconds", "Silences removed", "Filler words
removed", "Clean-up: gentle") and `message` is one sentence the
page shows ("Podcast highlights applied: clips up to 90 seconds,
silences and filler words removed gently. Change any of these
below, or re-analyse to pick highlights at the new length.").

Applying a recipe does not re-analyse and does not render: like
the clip-length picker, it shapes the NEXT analysis (and the next
render's clamp). The page says so.

## UI

A "Recipes" picker on the project page, in the Transcript &
highlights section, directly above the clip-length box — the same
visibility as that box (shown once a video is uploaded and ready),
because recipes shape the analysis. Each recipe is a button with
its name and one-line description; the currently applied recipe is
highlighted. Applying one updates the clip-length buttons and the
clean-up / auto-edit toggles on the page to the recipe's values,
and shows the message with what changed. No emojis, no provider
names, plain simple language.

## Tests

`backend/tests/test_recipes.py` (port 8173): unit checks for the
recipe table (all settings valid, every recipe distinct) and the
apply validation; live HTTP checks for the list endpoint, applying
each recipe (response + stored project fields), unknown/empty slug
422, unknown project 404, viewer 403; one end-to-end run — apply
"Quick tips" (30 s), analyse a real video, render one clip, the
rendered clip is at most 30 s.
