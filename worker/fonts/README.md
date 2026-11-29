# worker/fonts — bundled caption fonts (ShortSage)

200 TTF files, all SIL OFL, sourced from the google/fonts GitHub repo
(static TTFs, or variable fonts instanced to static per-weight TTFs).
Listed per language in `backend/app/caption_fonts.json` (the registry);
the admin font picker and the renderer read that file, never this
directory directly.

## Patched files (Arabic/Urdu) — 2026-11-24

10 files were patched in place with fontTools (originals backed up in
`/tmp/patched_orig/`; the patcher is `/tmp/patch_arabic.py`):

- Tajawal-Regular/Bold/ExtraBold, Almarai-Regular/Bold/ExtraBold,
  ElMessiri-Regular/Bold, MarkaziText-Regular/Bold

Why: libass runs caption text through FriBidi `log2vis`, which emits
Arabic **presentation-form codepoints** (U+FB50–U+FEFF) plus a U+FEFF
separator. These fonts' cmaps lacked many of those codepoints, so
HarfBuzz returned gid 0 and libass rendered hollow `.notdef` boxes —
e.g. السلام rendered as "السلا▯م", and isolated ا/م/س as bare boxes.
The patch maps each missing presentation form to the glyph the font's
own GSUB produces for that (letter, position) (shaped with HarfBuzz
from a forcing context), and maps bidi control chars
(U+200B–200F, U+202A–202E, U+FEFF) to a blank zero-width glyph —
the same mappings Noto ships. Only cmap entries were added; no
outlines, metrics, or names were touched, so `libass_factor` values
are unchanged. Verified: the ar/ur sample sentences render with
zero `.notdef` glyphs through the real FriBidi→HarfBuzz→libass path
in all 10 patched files (frames in `~/workspace/.tmp/fonts-backend-shots/`
`ar-fixed-tajawal.png`, `ur-fixed-almarai.png`).

Unpatched system fonts still box: the ar/ur **defaults**
(NotoSansArabic, NotoNastaliqUrdu) are NOT bundled — they resolve via
the host fontconfig, and the system Noto Sans Arabic still renders a
box for the FriBidi-inserted U+FEFF. Switch ar/ur to a bundled font
(Tajawal/Almarai/El Messiri/Markazi Text) via
POST /api/admin/captions/languages/{code}/font to get clean Arabic.

## libass factor

The per-font `libass_factor` in the registry is
upem / (OS/2 usWinAscent + usWinDescent) — the WIN metrics, NOT hhea
(verified by cap-height renders; see `backend/app/caption_style.py`).
Fonts with a win factor outside [0.6, 1.0] are rejected and never
listed (44 dropped in the 2026-11-24 rebuild).
