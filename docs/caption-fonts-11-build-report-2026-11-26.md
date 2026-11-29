# Caption fonts for the 11 no-font languages — build report

**Date:** 2026-11-26
**Repo:** `~/workspace/shortwave` (dev only — nothing committed, pushed, or deployed)
**Status:** 8 of 11 languages registered with native fonts and verified at 1080p.
3 languages (ps, sd, ku) HELD OUT pending a decision — see "Decision owed".

## Result at a glance

| Scribe code | Language | Font (Bold + Regular) | libass factor | Cmap coverage | 1080p render |
|---|---|---|---|---|---|
| am | Amharic | Noto Sans Ethiopic | 0.7342 | 495 glyphs, 0 missing | PASS — clear, bold, correct syllables |
| he | Hebrew | Noto Sans Hebrew | 0.7353 | 134, 0 missing | PASS — correct RTL, highlight works |
| hy | Armenian | Noto Sans Armenian | 0.7353 | 96, 0 missing | PASS — clear |
| ka | Georgian | Noto Sans Georgian | 0.7257 | 174, 0 missing | PASS — wraps to 2 lines correctly |
| km | Khmer | Battambang | 0.6305 | 104 actual letters, 0 missing | PASS — subscript consonants distinct (ស្រឡាញ់) |
| lo | Lao | Noto Sans Lao | 0.6079 | 83, 0 missing | PASS — tone marks / vowel signs correct |
| my | Burmese | Padauk | 0.6781 | 223, 0 missing | PASS — stacks correct; see note below |
| si | Sinhala | Noto Sans Sinhala | 0.7669 | 91, 0 missing | PASS — conjunct ශ්‍රී distinct |
| ps | Pashto | HELD OUT — Noto Naskh Arabic (factor 0.5872) | below 0.6 floor | 84, 0 missing | EVIDENCE ONLY (see below) |
| sd | Sindhi | HELD OUT — Noto Naskh Arabic (factor 0.5872) | below 0.6 floor | 90, 0 missing | EVIDENCE ONLY |
| ku | Kurdish (Sorani) | HELD OUT — Noto Naskh Arabic (factor 0.5872) | below 0.6 floor | 78, 0 missing | EVIDENCE ONLY |

Registry now has **34 languages** (was 26). `worker/fonts/` is now 153 files, 75 MB (was 137 files, 72 MB — the 8 new languages added 16 files, ~3 MB).

Scribe coverage after this work: **34 native + 63 shared-script fallback + 3 unsupported** (was 26 + 63 + 11). So 97 of 100 languages now get burned-in captions. The 3 held out still get video + SRT, no burned-in captions for Arabic-script text (Latin/Cyrillic text for ku/sd still resolves through the script fallback).

## How the fonts were built

All fonts are OFL-licensed. Canonical Noto variable fonts downloaded from
google/fonts, instantiated to static Bold 700 + Regular 400 with fontTools
`varLib.instancer`. Exception: Padauk (Burmese) is a SIL OFL static font,
not a Noto variable font; Battambang (Khmer) likewise a static OFL font.
The libass factor for every font was measured from WIN metrics on the final
shipped file: factor = upem / (OS/2 usWinAscent + usWinDescent). Every
registered font is inside the [0.6, 1.0] rule and the registry cap of 15
fonts per language is respected (2 per language).

## The 3 held out: Noto Naskh Arabic factor evidence

Every full-coverage OFL Arabic font measured is below the 0.6 floor:

| Font | Factor | Covers ps/sd/ku extra letters? |
|---|---|---|
| Noto Sans Arabic | 0.4610 | yes |
| Scheherazade New | 0.4109 | yes |
| Amiri | 0.3623 | yes |
| Harmattan | 0.5057 | yes |
| Noto Kufi Arabic | 0.4636 | yes |
| Cairo | 0.5311 | yes |
| Noto Naskh Arabic (google/fonts build) | 0.4904 | yes |
| Noto Naskh Arabic (OS-shipped static build) | **0.5872** | yes |
| IBM Plex Sans Arabic | 0.5784 | yes |
| Readex Pro | 0.5698 | yes |
| Vazirmatn | 0.5851 | yes |
| Tajawal | 0.6775 | NO — misses 25 ps / 31 sd / 18 ku letters (incl. چ ژ ک گ ی) |
| Almarai | 0.6406 | NO — misses the extra letters |
| Markazi Text | 0.7705 | NO — misses the extra letters (already in registry for ar/ur) |

Noto Naskh Arabic is the only full-coverage candidate that comes close
(0.5872 for the OS-shipped static build). The fonts that pass the factor
cannot render the extra Pashto/Sindhi/Kurdish letters at all, so they are
not a fallback — registering one would produce tofu on real words.

### What the exception would actually buy (measured, not assumed)

Two 1080p evidence renders were made for ps/sd/ku with Naskh, through the
real `render_clip` (monkeypatched resolver + factor only — no shipped code
changed):

1. **Clamped render (current rule):** ASS size 96 = 72/0.75. Text renders
   correctly, all extra letters present, RTL correct — but glyphs are
   ~22% smaller than every other language (56px instead of the intended
   72px). Bright-pixel counts: ps 2417, sd 2915, ku 4281.
2. **True-factor render (0.5872):** ASS size 123 = 72/0.5872. Glyphs at the
   full intended size, matching the other languages. Bright-pixel counts
   up ~70%: ps 4073, sd 4926, ku 7241. Caption block height 70–91px —
   **no line-box blowout**; the tall-Naskh worry does not materialise at
   this size.

### The clamp lives in TWO places

While making the evidence renders, the first run produced ASS size 96 even
with the factor patched — because `ass_px()` in `caption_style.py` clamps
any factor outside [0.6, 1.0] back to 0.75 on its own. Any exception for
Naskh must relax BOTH `font_libass_factor()` (returns None outside the
range) AND `ass_px()` (clamps to 0.75), or the registry factor is ignored.
No clamp was changed in this work.

## Khmer caveat (documented, not a letter gap)

Battambang covers every actual Khmer letter (U+1780–U+17E9: consonants,
vowels, signs, digits) with 0 missing. It does NOT cover the archaic symbols
U+17F0–U+17F9 and U+19E0–U+19FF (old currency/number symbols, never in
modern caption text). Rejected alternatives: Noto Sans Khmer 0.5371 and
Noto Serif Khmer 0.4688 (both full coverage, factor fail); "Khmer" font
0.5851 + missing real vowel signs U+17B4/U+17B5.

## Kurdish script resolution

Scribe's `ku` is Sorani (Arabic script) as the primary form; Kurmanji is
Latin and Cyrillic Kurdish also exists. The resolver already handles ku/sd
by actual text (step 4): Latin text → Noto Sans, Cyrillic → Noto Sans,
Arabic-script text → unsupported for now. No resolver change was made.
**If Naskh is ever registered for ku/sd, the resolver MUST be reordered so
the text-script check runs before the registry check, or Kurmanji Latin
text would be rendered in Naskh (tofu).**

## Myanmar dotted-circle check

The 1080p Burmese frame shows small dotted circles below two words
(မင်္ဂလာပါ, ကမ္ဘာလောက). This was checked against a PIL + HarfBuzz
(raqm) reference render of the same strings with the same font: the
reference shows the SAME dotted circles in the SAME places. It is the
font's own shaping of the asat/virama stack, identical in libass and in
the project's HarfBuzz ground truth — not a coverage failure and not a
libass bug. Test strings were verified codepoint-by-codepoint as correct
standard spellings.

## 1080p render verification

Script: `~/workspace/.tmp/fonts11/render_check_1080.py` — renders each
language at 1080x1920 through real `render_clip` (plan creator, 9:16,
source upscaled to 1920x1080), extracts one frame while a
conjunct/subscript-heavy word is highlighted, measures bright/yellow
pixels in the bottom 40%. Frames in
`~/workspace/.tmp/fonts11/renders1080/` (`am.png` … `ku.png`, plus
`ps_true.png` / `sd_true.png` / `ku_true.png` for the true-factor Naskh
evidence and `my_pil_ref.png` for the Burmese reference). All 11 frames
were visually inspected. All 8 registered languages: word-highlight mode,
captions at the bottom, lowest caption row 1758–1776 of 1920, no overflow.
Render script run twice with identical pixel counts (deterministic).

## Tests

`backend/tests/test_caption_language_fallback.py` — updated: audit counts
34/63/3, cmap checks for the 8 new fonts, resolver rows now "native" for
the 8, `font_for_language("he")` returns
("Noto Sans Hebrew", "NotoSansHebrew-Bold.ttf") instead of raising, render
loop for all 8 new languages (word mode, native, frame pixels, ASS text),
Pashto no-captions block replacing the old Hebrew one.

Deep-test runs (10 full runs as ordered):

| Run | Result |
|---|---|
| 1 | 131 passed, 1 failed (Sinhala test string contained a stray unassigned U+0DBC, not a real letter — fixed in the test) |
| 2–10 | 132 passed, 0 failed (9 consecutive green runs) |

The suite covers the 63 shared-script fallback languages via audit +
resolver + renders; all still pass.

## Backend status fields

`caption_font_status` / `caption_font_note` come from the resolver status
in `render.py` (line ~701), so they are accurate automatically: "native"
for the 8 new languages, "unsupported" for ps/sd/ku Arabic-script text.
No change needed. The frontend font-status display (point 2) was NOT
built, per the task.

## Files changed

- `backend/app/caption_fonts.json` — +8 languages (am, he, hy, ka, km, lo,
  my, si), each with sample sentence + Bold/Regular entries.
  Backup: `backend/app/caption_fonts.json.bak-20261126`.
- `backend/app/captions.py` — header comment (34 native, 3 unsupported,
  Naskh evidence + decision owed); `UNSUPPORTED_CAPTION_LANGUAGES` shrunk
  to {ps, sd, ku}; step 6 simplified (ps branch + defensive generic
  return; stale `script_names` dict removed).
- `backend/tests/test_caption_language_fallback.py` — as above.
- `worker/fonts/` — 16 new files: NotoSansEthiopic-Bold/Regular,
  NotoSansHebrew-Bold/Regular, NotoSansArmenian-Bold/Regular,
  NotoSansGeorgian-Bold/Regular, Battambang-Bold/Regular,
  NotoSansLao-Bold/Regular, Padauk-Bold/Regular,
  NotoSansSinhala-Bold/Regular.

Scratch (not shipped): `~/workspace/.tmp/fonts11/` — `build_fonts11.py`
(build script), `eval_candidates.py`, `eval_round2.py`, `build_run2.log`,
`render_check_1080.py`, `render_naskh_true.py`, `renders1080/`,
`vf/`, `static/`, `cand/`, `cand2/`.

## Decision owed (parent / user)

**ps / sd / ku:** accept Noto Naskh Arabic (OS-shipped static build,
factor 0.5872) as a rule exception — requires relaxing the factor clamp in
both `font_libass_factor()` and `ass_px()` for this font, plus the
resolver reorder for ku/sd noted above — or leave the 3 unsupported
(video + SRT, no burned-in captions for Arabic-script text). Evidence
above shows the exception renders at full size with no line-box blowout.
Nothing was registered and no clamp was changed; the decision is open.
