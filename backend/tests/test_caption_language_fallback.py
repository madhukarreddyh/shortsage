"""Caption language fallback: Scribe 100 vs caption fonts 34.

Run:  .venv/bin/python backend/tests/test_caption_language_fallback.py
Checks (no live server, no live data writes — direct render_clip calls
read live backend/data read-only, exactly like the unit renders in
test_virality_captions.py; renders run serially, one ffmpeg at a time):
- Audit: Scribe's roster is exactly 100 languages; the 34 registry
  languages are all in it; native (34) + script fallback (63) +
  unsupported (3: Pashto, Sindhi, Kurdish-Sorani) partition the 100
  with no overlap; every script fallback font exists in worker/fonts/
  and is in the registry with a measured libass factor.
- Glyph proof (fontTools cmap): the script-fallback fonts really
  cover the letters those languages need (Latin/Cyrillic/Greek,
  Nepali Devanagari, Persian Arabic, Cantonese Han), and Almarai
  really does NOT cover Pashto/Sindhi/Kurdish letters — which is
  why those three are unsupported instead of script-fallback; and
  the 8 fonts added 2026-11-26 really cover their languages'
  letters (Amharic, Hebrew, Armenian, Georgian, Khmer, Lao,
  Burmese, Sinhala).
- Resolver unit: native / script / unsupported statuses, the
  Kurdish + Sindhi text rule (Latin text renders, Arabic text does
  not), Whisper-only codes (e.g. "la") from their text, and
  font_for_language() returning the Hebrew font (it used to raise
  before Hebrew had a font).
- Gate (user decision 2026-11-25, all plans include all languages):
  caption_allowed_for_plan() allows every Scribe language on every
  plan and still refuses unknown codes.
- Real renders (real ffmpeg, real fonts, crafted segments): Telugu,
  Hindi, Arabic (RTL) and Japanese (CJK) burn captions in word
  mode with caption pixels in the frame; Persian and Swedish burn
  captions through the script fallback (status "script"); the 8
  languages that got fonts on 2026-11-26 burn captions in word
  mode with status "native"; Pashto renders the video + SRT with
  NO burned-in captions (caption_mode "none", plain reason on the
  clip, no .ass file).
"""
import json
import os
import subprocess
import sys
import tempfile

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"FAIL {name} — {detail}")


def ffprobe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        return {}
    return json.loads(r.stdout or "{}")


def frame_caption_pixels(path, at_sec, width, height):
    """Bright (white text) and yellow (highlight) pixels in the
    caption safe area (bottom 22% of the frame). Same helper as
    test_virality_captions.py."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(at_sec), "-i", path,
                        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24",
                        "-s", f"{width}x{height}", "-"],
                       capture_output=True, timeout=60)
    data = r.stdout
    if len(data) < width * height * 3:
        return 0, 0
    bright = yellow = 0
    y0 = int(height * 0.78)
    for y in range(y0, height):
        base = y * width * 3
        for x in range(width):
            i = base + x * 3
            rr, gg, bb = data[i], data[i + 1], data[i + 2]
            if rr > 200 and gg > 200 and bb > 200:
                bright += 1
            if rr > 200 and gg > 150 and bb < 110:
                yellow += 1
    return bright, yellow


def _segs(words):
    """Crafted word segments: [(word, start, end), ...] -> the
    segment list render_clip expects."""
    text = " ".join(w for w, _, _ in words)
    return [{"start": 0.0, "end": 4.0, "text": text,
             "words": [{"start": s, "end": e, "word": w} for w, s, e in words]}]


def main():
    global passed, failed
    from app import captions as captions_mod
    from app import render as render_mod
    from app import ratios as ratios_mod

    fonts_dir = os.path.join(BACKEND, "..", "worker", "fonts")
    registry = captions_mod.load_font_registry().get("languages") or {}
    scribe = captions_mod.SCRIBE_LANGUAGES
    script = captions_mod.SCRIPT_FALLBACK_FONTS
    unsupported = captions_mod.UNSUPPORTED_CAPTION_LANGUAGES

    print("== audit: Scribe 100 vs caption fonts 34 ==")
    check("audit-scribe-100", len(scribe) == 100, f"len={len(scribe)}")
    check("audit-registry-34", len(registry) == 34, f"len={len(registry)}")
    check("audit-registry-in-scribe", set(registry) <= set(scribe),
          f"outside={sorted(set(registry) - set(scribe))}")
    check("audit-script-63", len(script) == 63, f"len={len(script)}")
    check("audit-unsupported-3", len(unsupported) == 3,
          f"len={len(unsupported)} {sorted(unsupported)}")
    check("audit-partition-disjoint",
          not (set(registry) & set(script))
          and not (set(registry) & set(unsupported))
          and not (set(script) & set(unsupported)))
    check("audit-partition-covers-100",
          (set(registry) | set(script) | set(unsupported)) == set(scribe),
          f"missing={sorted(set(scribe) - set(registry) - set(script) - set(unsupported))} "
          f"extra={sorted((set(registry) | set(script) | set(unsupported)) - set(scribe))}")
    # Every script-fallback font is a real bundled file, listed in
    # the registry, with a measured libass factor — so the fallback
    # works on any deploy, not just this VM.
    bad_fonts = []
    for code, (family, font_file, script_name) in sorted(script.items()):
        if not os.path.isfile(os.path.join(fonts_dir, font_file)):
            bad_fonts.append(f"{code}: missing file {font_file}")
        elif captions_mod.font_libass_factor(font_file) is None:
            bad_fonts.append(f"{code}: no libass factor for {font_file}")
    check("audit-script-fonts-bundled-and-measured", not bad_fonts, "; ".join(bad_fonts))
    check("audit-unsupported-in-scribe", set(unsupported) <= set(scribe))
    check("audit-unsupported-not-in-registry",
          not (set(unsupported) & set(registry)))

    print("== glyph proof: cmap checks (fontTools) ==")
    try:
        from fontTools.ttLib import TTFont

        def missing(font_file, text):
            cmap = TTFont(os.path.join(fonts_dir, font_file)).getBestCmap()
            return sorted({ch for ch in text if ord(ch) not in cmap and not ch.isspace()})

        check("cmap-latin-noto-sans",
              not missing("NotoSans-Regular.ttf",
                          "Za szybko brązowy lis ąęłńśżź Příliš žluťoučký kůň řůěščďťň "
                          "Vulpea rapidă ăâîșț Brza smeđa čćšđž ŵŷ þð ġħ ɓɗƙƴɛɔŋịọụ"),
              "Latin Extended / African letters missing from Noto Sans")
        check("cmap-cyrillic-noto-sans",
              not missing("NotoSans-Regular.ttf",
                          "Бързата кафява лисица Швидка коричнева лисиця їєґў "
                          "Жылдам қоңыр түлкі Ылдам күрөң түлкү Рӯбоҳи қаҳвагӣ "
                          "Брза смеђа лисица ђњљћџ ӨөҮү ҶҷӢӣӮӯ"),
              "Cyrillic letters missing from Noto Sans")
        check("cmap-greek-noto-sans",
              not missing("NotoSans-Regular.ttf",
                          "Η γρήγορη καφέ αλεπού πηδά πάνω από το τεμπέλικο σκυλί"),
              "Greek letters missing from Noto Sans")
        check("cmap-nepali-devanagari",
              not missing("NotoSansDevanagari-Bold.ttf",
                          "छिटो खैरो स्याल अल्छी कुकुरमाथि हाम फाल्छ नमस्ते दुनिया"),
              "Nepali letters missing from Noto Sans Devanagari")
        check("cmap-persian-almarai",
              not missing("Almarai-ExtraBold.ttf",
                          "روباه قهوه‌ای سریع از روی سگ تنبل می‌پرد پچژگ"),
              "Persian letters missing from Almarai")
        check("cmap-cantonese-sc",
              not missing("NotoSansSC-Bold.ttf",
                          "敏捷嘅棕色狐狸跳過懶惰嘅狗 廣東話 係 唔 咗 呢"),
              "Cantonese characters missing from Noto Sans SC")
        # The reason Pashto / Sindhi / Kurdish are unsupported, not
        # script-fallback: Almarai is missing letters they need.
        for code, text in (("ps", "ګړندۍ نسواري ګیدړه ښږړڼېۍټڅګ"),
                           ("sd", "تيز ناسي شغال سست ڪتي ڀٿڃڄڏڍڳٽٿڪ"),
                           ("ku", "ڕێوی قاوەیی خێرا ڕڵۆۇۊێە")):
            miss = missing("Almarai-ExtraBold.ttf", text)
            check(f"cmap-almarai-misses-{code}", len(miss) > 0,
                  f"expected missing letters, got none for {code}")
        # And the eight no-font scripts really have no coverage in
        # the Latin font — burning them in Noto Sans would be boxes.
        for code, text in (("he", "השועל החום המהיר קופץ מעל הכלב העצלן"),
                           ("hy", "Արագ շագանակագույն աղվեսը ցատկում է"),
                           ("ka", "სწრაფი ყავისფერი მელა ხტება"),
                           ("am", "ሰላም ዓለም ይህ ቆንጆ ቀን ነው"),
                           ("km", "សួស្តីពិភពលោកនេះគឺជាថ្ងៃដ៏ស្រស់ស្អាត"),
                           ("lo", "ສະບາຍດີໂລກນີ້ແມ່ນມື້ທີ່ສວຍງາມ"),
                           ("my", "မင်္ဂလာပါကမ္ဘာ ဒါလှပတဲ့နေ့ပါ"),
                           ("si", "ආයුබෝවන් ලෝකය මෙය ලස්සන දවසක්")):
            miss = missing("NotoSans-Regular.ttf", text)
            check(f"cmap-noto-sans-misses-{code}", len(miss) > 0,
                  f"expected missing letters, got none for {code}")
        # The 8 fonts added 2026-11-26 really cover their languages
        # (consonants, vowels, signs, digits; Khmer/Burmese/Sinhala
        # strings include subscript/stacked conjuncts).
        for font_file, text in (
                ("NotoSansEthiopic-Bold.ttf",
                 "ሰላም ዓለም ይህ ቆንጆ ቀን ነው ሀለሐመሠረሰቀበተኀነአከወዐዘየደገጠጨጰጸፈፐ"),
                ("NotoSansHebrew-Bold.ttf",
                 "השועל החום המהיר קופץ מעל הכלב העצלן אבגדהוזחטיכלמנסעפצקרשתךםןףץ"),
                ("NotoSansArmenian-Bold.ttf",
                 "Արագ շագանակագույն աղվեսը ցատկում է ԱԲԳԴԵԶԷԸԹԺԻԼԽԾԿՀՁՂՃՄՅՆՇՈՉՊՋՌՍՎՏՐՑՒՓՔՕՖև"),
                ("NotoSansGeorgian-Bold.ttf",
                 "სწრაფი ყავისფერი მელა ხტება აბგდევზთიკლმნოპჟრსტუფქღყშჩცძწჭხჯჰ"),
                ("Battambang-Bold.ttf",
                 "ខ្មែរ កម្ពុជា ស្រឡាញ់ សួស្តី ១២៣៤៥ កខគឃងចឆជឈញដឋឌឍណតថទធនបផពភមយរលវសហឡអឥឦឧឨឩឪឫឬឭឮឯឰឱឲឳ"),
                ("NotoSansLao-Bold.ttf",
                 "ສະບາຍດີໂລກນີ້ແມ່ນມື້ທີ່ສວຍງາມ ກຂຄງຈສຊຍດຕຖທນບປຜຝພຟມຢຣລວສຫອຮ ໑໒໓"),
                ("Padauk-Bold.ttf",
                 "မင်္ဂလာပါကမ္ဘာ မြန်မာ ကျောင်း သင်ခန်း ၁၂၃၄၅ ကခဂဃငစဆဇဈဉညဋဌဍဎဏတထဒဓနပဖဗဘမယရလဝသဟဠအ"),
                ("NotoSansSinhala-Bold.ttf",
                 "ආයුබෝවන් ලෝකය ශ්‍රී ලංකා මෙය ලස්සන දවසක් අආඇඈඉඊඋඌඍඎඏඐඑඒඓඔඕඖකඛගඝඞඟචඡජඣඤඥටඨඩඪණඬතථදධනඳපඵබභමඹයරලවශෂසහළෆ")):
            miss = missing(font_file, text)
            check(f"cmap-new-{font_file}", not miss,
                  f"missing: {[hex(ord(c)) for c in miss]}")
    except ImportError as e:
        check("cmap-fonttools-available", False, f"fontTools missing: {e}")

    print("== resolver unit ==")
    for code, text, want_status, want_file in (
            ("te", "", "native", "NotoSansTelugu-ExtraBold.ttf"),
            ("hi", "", "native", "NotoSansDevanagari-Regular.ttf"),
            ("en", "", "native", "NotoSans-Regular.ttf"),
            ("ar", "", "native", "Almarai-ExtraBold.ttf"),
            ("ja", "", "native", "NotoSansJP-Regular.ttf"),
            ("fr", "", "native", "NotoSans-Regular.ttf"),
            ("sv", "", "script", "NotoSans-Bold.ttf"),
            ("uk", "", "script", "NotoSans-Bold.ttf"),
            ("el", "", "script", "NotoSans-Bold.ttf"),
            ("ne", "", "script", "NotoSansDevanagari-Bold.ttf"),
            ("fa", "", "script", "Almarai-ExtraBold.ttf"),
            ("yue", "", "script", "NotoSansSC-Bold.ttf"),
            ("am", "", "native", "NotoSansEthiopic-Bold.ttf"),
            ("he", "", "native", "NotoSansHebrew-Bold.ttf"),
            ("hy", "", "native", "NotoSansArmenian-Bold.ttf"),
            ("ka", "", "native", "NotoSansGeorgian-Bold.ttf"),
            ("km", "", "native", "Battambang-Bold.ttf"),
            ("lo", "", "native", "NotoSansLao-Bold.ttf"),
            ("my", "", "native", "Padauk-Bold.ttf"),
            ("si", "", "native", "NotoSansSinhala-Bold.ttf"),
            ("ps", "", "unsupported", ""),
            ("ku", "", "unsupported", ""),
            ("sd", "", "unsupported", ""),
            ("xx", "", "unsupported", ""),
            ("ku", "Ez kurdi dibejim", "script", "NotoSans-Bold.ttf"),
            ("ku", "ڕێوی قاوەیی خێرا", "unsupported", ""),
            ("sd", "Sindhi boli", "script", "NotoSans-Bold.ttf"),
            ("sd", "تيز ناسي شغال", "unsupported", ""),
            ("la", "hello world", "script", "NotoSans-Bold.ttf"),
            ("la", "", "unsupported", "")):
        got = captions_mod.resolve_caption_font(code, text)
        check(f"resolver-{code}-{want_status}-{len(text)}",
              got["status"] == want_status and got["font_file"] == want_file,
              json.dumps(got))
    check("resolver-he-native-no-message",
          captions_mod.resolve_caption_font("he")["status"] == "native"
          and captions_mod.resolve_caption_font("he")["message"] == "")
    check("resolver-ps-message-missing-letters",
          "missing letters" in captions_mod.resolve_caption_font("ps")["message"])
    check("resolver-script-note-names-font",
          "Almarai" in captions_mod.resolve_caption_font("fa")["message"])
    check("font-for-language-he",
          captions_mod.font_for_language("he")
          == ("Noto Sans Hebrew", "NotoSansHebrew-Bold.ttf"),
          str(captions_mod.font_for_language("he")))
    check("font-for-language-sv",
          captions_mod.font_for_language("sv") == ("Noto Sans", "NotoSans-Bold.ttf"),
          str(captions_mod.font_for_language("sv")))

    print("== gate: all plans include all languages ==")
    check("gate-starter-te", render_mod.caption_allowed_for_plan("te", "starter")[0] is True)
    check("gate-starter-sv", render_mod.caption_allowed_for_plan("sv", "starter")[0] is True)
    check("gate-starter-he", render_mod.caption_allowed_for_plan("he", "starter")[0] is True)
    check("gate-creator-fr", render_mod.caption_allowed_for_plan("fr", "creator")[0] is True)
    check("gate-unknown-xx", render_mod.caption_allowed_for_plan("xx", "enterprise")[0] is False)

    print("== real renders (serial, real ffmpeg) ==")
    tmpdir = tempfile.mkdtemp(prefix="cap_fallback_")
    ratio = ratios_mod.get_ratio("9:16")
    src = "tests/media/test_en.mp4"
    clip = {"start": 0.0, "end": 4.0, "title": "t"}

    def render(code, words, tag):
        out = os.path.join(tmpdir, f"{tag}.mp4")
        ass = os.path.join(tmpdir, f"{tag}.ass")
        facts = render_mod.render_clip(src, clip, ratio, "creator", code,
                                       _segs(words), out, ass)
        probe = ffprobe(out)
        vstreams = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"]
        ok_dims = (len(vstreams) == 1 and vstreams[0].get("width") == 360
                   and vstreams[0].get("height") == 640)
        return facts, out, ass, ok_dims

    # Covered languages: Telugu, Hindi, Arabic (RTL), Japanese (CJK).
    te_words = [("నమస్కారం", 0.2, 0.8), ("ప్రపంచం", 0.9, 1.5),
                ("ఇది", 1.6, 1.9), ("ఒక", 2.0, 2.3), ("పరీక్ష", 2.4, 3.0)]
    facts_te, out_te, ass_te, dims_te = render("te", te_words, "te")
    check("render-telugu-word-mode", facts_te["caption_mode"] == "word"
          and facts_te["caption_font_status"] == "native", json.dumps(facts_te))
    check("render-telugu-ffprobe", dims_te)
    bright, yellow = frame_caption_pixels(out_te, 1.0, 360, 640)
    check("render-telugu-frame-captions", bright > 20 and yellow > 0,
          f"bright={bright} yellow={yellow}")

    hi_words = [("नमस्ते", 0.2, 0.8), ("दुनिया", 0.9, 1.4),
                ("यह", 1.5, 1.8), ("एक", 1.9, 2.2), ("परीक्षण", 2.3, 2.9)]
    facts_hi, out_hi, ass_hi, dims_hi = render("hi", hi_words, "hi")
    check("render-hindi-word-mode", facts_hi["caption_mode"] == "word"
          and facts_hi["caption_font_status"] == "native", json.dumps(facts_hi))
    check("render-hindi-ffprobe", dims_hi)
    bright, yellow = frame_caption_pixels(out_hi, 1.0, 360, 640)
    check("render-hindi-frame-captions", bright > 20 and yellow > 0,
          f"bright={bright} yellow={yellow}")

    ar_words = [("السلام", 0.2, 0.8), ("عليكم", 0.9, 1.4),
                ("أيها", 1.5, 1.8), ("العالم", 1.9, 2.5)]
    facts_ar, out_ar, ass_ar, dims_ar = render("ar", ar_words, "ar")
    check("render-arabic-word-mode", facts_ar["caption_mode"] == "word"
          and facts_ar["caption_font_status"] == "native", json.dumps(facts_ar))
    check("render-arabic-ffprobe", dims_ar)
    bright, yellow = frame_caption_pixels(out_ar, 1.0, 360, 640)
    check("render-arabic-frame-captions", bright > 20 and yellow > 0,
          f"bright={bright} yellow={yellow}")
    check("render-arabic-ass-has-text",
          os.path.isfile(ass_ar) and "السلام" in open(ass_ar, encoding="utf-8").read())

    ja_words = [("こんにちは", 0.2, 0.8), ("世界", 0.9, 1.4),
                ("これは", 1.5, 1.8), ("美しい", 1.9, 2.4), ("日です", 2.5, 3.0)]
    facts_ja, out_ja, ass_ja, dims_ja = render("ja", ja_words, "ja")
    check("render-japanese-word-mode", facts_ja["caption_mode"] == "word"
          and facts_ja["caption_font_status"] == "native", json.dumps(facts_ja))
    check("render-japanese-ffprobe", dims_ja)
    bright, yellow = frame_caption_pixels(out_ja, 1.0, 360, 640)
    check("render-japanese-frame-captions", bright > 20 and yellow > 0,
          f"bright={bright} yellow={yellow}")

    # Script fallback, RTL: Persian renders with the Arabic font.
    fa_words = [("سلام", 0.2, 0.8), ("دنیا", 0.9, 1.4),
                ("این", 1.5, 1.8), ("یک", 1.9, 2.2), ("روز", 2.3, 2.9)]
    facts_fa, out_fa, ass_fa, dims_fa = render("fa", fa_words, "fa")
    check("render-persian-script-fallback", facts_fa["caption_mode"] == "word"
          and facts_fa["caption_font_status"] == "script"
          and "Almarai" in facts_fa["caption_font_note"], json.dumps(facts_fa))
    check("render-persian-ffprobe", dims_fa)
    bright_fa, yellow_fa = frame_caption_pixels(out_fa, 1.0, 360, 640)
    check("render-persian-frame-captions", bright_fa > 20 and yellow_fa > 0,
          f"bright={bright_fa} yellow={yellow_fa}")
    check("render-persian-ass-has-text",
          os.path.isfile(ass_fa) and "سلام" in open(ass_fa, encoding="utf-8").read())

    # Script fallback, Latin: Swedish renders with Noto Sans.
    sv_words = [("Hej", 0.2, 0.7), ("världen", 0.8, 1.3),
                ("detta", 1.4, 1.8), ("är", 1.9, 2.1), ("ett", 2.2, 2.5), ("test", 2.6, 3.0)]
    facts_sv, out_sv, ass_sv, dims_sv = render("sv", sv_words, "sv")
    check("render-swedish-script-fallback", facts_sv["caption_mode"] == "word"
          and facts_sv["caption_font_status"] == "script"
          and "Noto Sans" in facts_sv["caption_font_note"], json.dumps(facts_sv))
    check("render-swedish-ffprobe", dims_sv)
    bright, yellow = frame_caption_pixels(out_sv, 1.0, 360, 640)
    check("render-swedish-frame-captions", bright > 20 and yellow > 0,
          f"bright={bright} yellow={yellow}")

    # New native fonts 2026-11-26: all 8 burn word-mode captions.
    new_lang_words = {
        "he": [("שלום", 0.2, 0.8), ("עולם", 0.9, 1.4),
               ("זה", 1.5, 1.8), ("יום", 1.9, 2.4), ("יפה", 2.5, 3.0)],
        "am": [("ሰላም", 0.2, 0.8), ("ዓለም", 0.9, 1.4),
               ("ይህ", 1.5, 1.8), ("ቆንጆ", 1.9, 2.4), ("ቀን", 2.5, 3.0)],
        "hy": [("Բարեւ", 0.2, 0.8), ("աշխարհ", 0.9, 1.4),
               ("այս", 1.5, 1.8), ("օրը", 1.9, 2.4), ("գեղեցիկ", 2.5, 3.0)],
        "ka": [("გამარჯობა", 0.2, 0.8), ("მსოფლიო", 0.9, 1.4),
               ("ეს", 1.5, 1.8), ("დღე", 1.9, 2.4), ("ლამაზია", 2.5, 3.0)],
        "km": [("សួស្តី", 0.2, 0.8), ("ពិភពលោក", 0.9, 1.4),
               ("ថ្ងៃនេះ", 1.5, 1.8), ("ស្អាត", 1.9, 2.4), ("ណាស់", 2.5, 3.0)],
        "lo": [("ສະບາຍດີ", 0.2, 0.8), ("ຊາວໂລກ", 0.9, 1.4),
               ("ມື້ນີ້", 1.5, 1.8), ("ງາມ", 1.9, 2.4), ("ຫຼາຍ", 2.5, 3.0)],
        "my": [("မင်္ဂလာပါ", 0.2, 0.8), ("ကမ္ဘာလောက", 0.9, 1.4),
               ("ယနေ့", 1.5, 1.8), ("လှပ", 1.9, 2.4), ("တဲ့", 2.5, 3.0)],
        "si": [("ආයුබෝවන්", 0.2, 0.8), ("ලෝකය", 0.9, 1.4),
               ("මෙය", 1.5, 1.8), ("ලස්සන", 1.9, 2.4), ("දවසක්", 2.5, 3.0)],
    }
    for code, words in new_lang_words.items():
        facts, out, ass, dims = render(code, words, f"new_{code}")
        check(f"render-{code}-word-mode",
              facts["caption_mode"] == "word"
              and facts["caption_font_status"] == "native", json.dumps(facts))
        check(f"render-{code}-ffprobe", dims)
        bright, yellow = frame_caption_pixels(out, 1.0, 360, 640)
        check(f"render-{code}-frame-captions", bright > 20 and yellow > 0,
              f"bright={bright} yellow={yellow}")
        check(f"render-{code}-ass-has-text",
              os.path.isfile(ass) and words[0][0] in open(ass, encoding="utf-8").read())

    # Unsupported: Pashto renders the video + SRT with NO captions.
    ps_words = [("سلام", 0.2, 0.8), ("نړۍ", 0.9, 1.4),
                ("نن", 1.5, 1.8), ("ورځ", 1.9, 2.4), ("ښکلې", 2.5, 3.0)]
    facts_ps, out_ps, ass_ps, dims_ps = render("ps", ps_words, "ps")
    check("render-pashto-no-captions", facts_ps["caption_mode"] == "none"
          and facts_ps["caption_font_status"] == "unsupported"
          and "Pashto" in facts_ps["caption_fallback"]
          and "without burned-in captions" in facts_ps["caption_fallback"],
          json.dumps(facts_ps))
    check("render-pashto-ffprobe", dims_ps)
    check("render-pashto-no-ass-file", not os.path.exists(ass_ps), ass_ps)
    srt_ps = os.path.join(tmpdir, "ps.srt")
    check("render-pashto-srt-kept",
          os.path.isfile(srt_ps) and "سلام" in open(srt_ps, encoding="utf-8").read(),
          srt_ps)
    # No-caption baseline: same source, empty segments, English.
    facts_base, out_base, _, _ = render("en", [], "base")
    bright_base, _ = frame_caption_pixels(out_base, 1.0, 360, 640)
    bright_ps, _ = frame_caption_pixels(out_ps, 1.0, 360, 640)
    check("render-pashto-frame-no-captions",
          bright_ps <= bright_base + 30,
          f"pashto bright={bright_ps} baseline bright={bright_base} "
          f"(persian bright={bright_fa} for comparison)")

    print(f"\n{passed} passed, {failed} failed")
    if failures:
        print("FAILURES:", ", ".join(failures))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
