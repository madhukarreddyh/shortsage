"""Phase 6 Brand Kit tests (backend/app/brandkit.py).

Own uvicorn on :8161 serving a tiny app that includes only the
brandkit router — nothing here touches the live backend/data/
(the brandkit store, plans, subscriptions, topups and job timings
all point at a temp dir). Run: python3 tests/test_phase6_brandkit.py
(from backend/).

Covers: untrusted-upload rejection (renamed exe, scripted SVG, huge
image, corrupt font), valid PNG/JPG/SVG logos stored as real PNGs
(never raw SVG), caption-safe-area placement, Telugu glyph-coverage
warnings, intro/outro 5 s gate + normalise/concat (ffprobe-verified),
template presets + application, and per-plan limits (Free blocked,
Creator's 2nd logo rejected) — both in-process and over HTTP.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="brandkit_test_")
BACKEND = Path(__file__).resolve().parent.parent
MEDIA = BACKEND / "tests" / "media"
sys.path.insert(0, str(BACKEND))

# --- temp data dirs (BEFORE any app import: modules read env at import) ---
for _var in ("SHORTSAGE_BRANDKIT_DATA_DIR", "SHORTSAGE_DATA_DIR",
             "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR", "SHORTSAGE_TOPUPS_DATA_DIR",
             "SHORTSAGE_JOB_TIMINGS_DATA_DIR"):
    os.environ[_var] = TMP
os.environ["SHORTSAGE_PLANS_FILE"] = str(Path(TMP) / "plans.json")
os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"] = str(Path(TMP) / "admin_settings.json")

from app import brandkit as bk  # noqa: E402
from app import plans as plans_mod  # noqa: E402
from app import subscriptions as subs_mod  # noqa: E402

PORT = 8161
BASE = f"http://127.0.0.1:{PORT}"

FREE = "brandkit-free@test.com"
CREATOR = "brandkit-creator@test.com"
STUDIO = "brandkit-studio@test.com"

RESULTS: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))


def expect_raises(name, fn, kinds=(ValueError, PermissionError), must_contain=""):
    try:
        fn()
    except kinds as e:
        ok = must_contain.lower() in str(e).lower() if must_contain else True
        check(name, ok, f"raised {type(e).__name__}: {e}")
        return str(e)
    except Exception as e:  # noqa: BLE001
        check(name, False, f"wrong exception {type(e).__name__}: {e}")
        return ""
    check(name, False, "no error raised (fake success)")
    return ""


def read_fixture(name):
    return (MEDIA / name).read_bytes()


def png_bytes():
    return read_fixture("brandkit_logo.png")


def jpg_bytes():
    return read_fixture("brandkit_logo.jpg")


def svg_bytes():
    return read_fixture("brandkit_logo.svg")


def make_video(path: Path, seconds: float, w: int = 640, h: int = 360,
               audio: bool = False, color: str = "0x336699"):
    cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i",
           f"color=c={color}:s={w}x{h}:d={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:d={seconds}",
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest"]
    else:
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    cmd += [str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"ffmpeg fixture failed: {r.stderr[-300:]}"
    return path


def ffprobe(path: str) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"ffprobe failed on {path}: {r.stderr[:200]}"
    return json.loads(r.stdout or "{}")


# ---------------------------------------------------------------- HTTP helpers
def req(method, path, body=None, email=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if email:
        h["X-User-Email"] = email
    if headers:
        h.update(headers)
    request = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return e.code, {"detail": raw.decode(errors="replace")}


def req_file(path, filename, data, email, field="file"):
    boundary = "----brandkit-test-boundary"
    body = (f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n").encode() + data + \
        f"\r\n--{boundary}--\r\n".encode()
    h = {"Content-Type": f"multipart/form-data; boundary={boundary}",
         "X-User-Email": email}
    request = urllib.request.Request(BASE + path, data=body, headers=h, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=120) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return e.code, {"detail": raw.decode(errors="replace")}


def start_server():
    app_file = Path(TMP) / "brandkit_test_app.py"
    app_file.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(BACKEND)!r})\n"
        "from fastapi import FastAPI\n"
        "from app import brandkit as bk\n"
        "app = FastAPI()\n"
        "app.include_router(bk.router)\n")
    env = dict(os.environ)
    env["PYTHONPATH"] = TMP + os.pathsep + str(BACKEND)
    # main.py load_dotenv()s backend/.env (real Supabase keys) at
    # import, which would make _identity_email demand a Bearer token.
    # load_dotenv never overrides vars that already exist, so blanking
    # them here keeps auth unconfigured in the test server and the
    # local-dev X-User-Email fallback works. The test never touches
    # the live Supabase project.
    for _var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        env[_var] = ""
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "brandkit_test_app:app",
         "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            status, _ = req("GET", "/api/brandkit", email=FREE)
            if status == 200:
                return proc
        except Exception:  # noqa: BLE001 - server not up yet
            pass
        time.sleep(0.5)
    proc.kill()
    raise RuntimeError("brandkit test server did not come up on :8161")


# ---------------------------------------------------------------- in-process
def test_plan_limits():
    check("limits: starter is 0/0/0/no-intro",
          bk.brandkit_limits({"slug": "starter"}) == {"logos": 0, "fonts": 0, "templates": 0, "intro_outro": False})
    check("limits: creator is 1/2/3/intro",
          bk.brandkit_limits({"slug": "creator"}) == {"logos": 1, "fonts": 2, "templates": 3, "intro_outro": True})
    check("limits: studio-pro is 3/5/10/intro",
          bk.brandkit_limits({"slug": "studio-pro"}) == {"logos": 3, "fonts": 5, "templates": 10, "intro_outro": True})
    check("limits: enterprise is 10/10/100/intro",
          bk.brandkit_limits({"slug": "enterprise"}) == {"logos": 10, "fonts": 10, "templates": 100, "intro_outro": True})
    check("limits: unknown slug falls back to Free values",
          bk.brandkit_limits({"slug": "nope"}) == {"logos": 0, "fonts": 0, "templates": 0, "intro_outro": False})
    check("limits: real plan fields win over the slug table",
          bk.brandkit_limits({"slug": "starter", "brandkit_max_logos": 2,
                              "brandkit_max_fonts": 1, "brandkit_max_templates": 1,
                              "brandkit_intro_outro": True})["logos"] == 2)


def test_logo_rejections():
    expect_raises("logo: renamed executable (.exe bytes as logo.png) rejected",
                  lambda: bk.convert_logo_upload(read_fixture("brandkit_fake_logo.png"), "logo.png"),
                  must_contain="PNG, JPG or SVG")
    expect_raises("logo: scripted SVG (<script>) rejected",
                  lambda: bk.convert_logo_upload(read_fixture("brandkit_logo_script.svg"), "logo.svg"),
                  must_contain="script")
    huge = png_bytes() + b"\x00" * (2 * 1024 * 1024 + 1)
    expect_raises("logo: image over 2 MB rejected",
                  lambda: bk.convert_logo_upload(huge, "big.png"),
                  must_contain="2 MB")
    expect_raises("logo: empty upload rejected",
                  lambda: bk.convert_logo_upload(b"", "logo.png"),
                  must_contain="empty")
    expect_raises("logo: Free plan cannot upload a logo",
                  lambda: bk.upload_logo(FREE, {"slug": "starter"}, png_bytes(), "logo.png"),
                  kinds=(PermissionError,), must_contain="Creator")


def test_logo_acceptance():
    email = "brandkit-logo-a@test.com"
    rec = bk.upload_logo(email, {"slug": "creator"}, png_bytes(), "logo.png")
    stored = Path(bk.logo_path(email)).read_bytes()
    check("logo: valid PNG accepted and stored as a real PNG",
          stored[:8] == b"\x89PNG\r\n\x1a\n" and rec["width"] == 200 and rec["height"] == 100,
          f"stored head={stored[:8]!r}")
    email2 = "brandkit-logo-b@test.com"
    bk.upload_logo(email2, {"slug": "creator"}, jpg_bytes(), "logo.jpg")
    stored2 = Path(bk.logo_path(email2)).read_bytes()
    check("logo: valid JPG accepted and re-encoded to PNG",
          stored2[:8] == b"\x89PNG\r\n\x1a\n")
    email3 = "brandkit-logo-c@test.com"
    rec3 = bk.upload_logo(email3, {"slug": "creator"}, svg_bytes(), "logo.svg")
    stored3 = Path(bk.logo_path(email3)).read_bytes()
    check("logo: valid SVG accepted, stored file is a real PNG (never raw SVG)",
          stored3[:8] == b"\x89PNG\r\n\x1a\n" and b"<svg" not in stored3[:500]
          and rec3["width"] > 0)
    # Creator's 2nd logo is rejected (limit 1).
    expect_raises("logo: Creator's 2nd logo rejected (limit 1)",
                  lambda: bk.upload_logo(email, {"slug": "creator"}, png_bytes(), "logo2.png"),
                  must_contain="at most 1")


def test_logo_placement():
    check("placement: top-right logo passes",
          bk.validate_logo_placement("top-right", 0.14, 200, 100)["y"] == 20)
    check("placement: top-left logo passes",
          bk.validate_logo_placement("top-left", 0.14, 200, 100)["x"] == 20)
    check("placement: bottom-centre rect overlaps the caption safe area",
          bk.rect_overlaps_caption({"x": 350, "y": 1700, "w": 380, "h": 200}))
    expect_raises("placement: bottom-left logo at size 0.30 rejected (covers captions)",
                  lambda: bk.validate_logo_placement("bottom-left", 0.30, 200, 200),
                  must_contain="captions")
    check("placement: small bottom-left logo (0.05) passes",
          bk.validate_logo_placement("bottom-left", 0.05, 200, 100) is not None)
    email = "brandkit-logo-d@test.com"
    bk.upload_logo(email, {"slug": "creator"}, png_bytes(), "logo.png")
    logo_id = bk.get_brandkit(email)["logos"][0]["id"]
    expect_raises("placement: logo settings moving it over the captions rejected",
                  lambda: bk.set_logo_settings(email, logo_id, {"corner": "bottom-right", "size": 0.30}),
                  must_contain="captions")
    ok = bk.set_logo_settings(email, logo_id, {"corner": "top-left", "size": 0.14, "opacity": 0.8})
    check("placement: logo settings to a top corner accepted",
          ok["corner"] == "top-left" and ok["opacity"] == 0.8)
    expect_raises("placement: bad opacity rejected",
                  lambda: bk.set_logo_settings(email, logo_id, {"opacity": 5}),
                  must_contain="opacity")


def test_colours():
    email = "brandkit-colours@test.com"
    got = bk.set_colours(email, {"primary": "#112233", "secondary": "#445566",
                                 "caption_highlight": "#FFD60A"})
    check("colours: valid hex colours stored",
          got == {"primary": "#112233", "secondary": "#445566", "caption_highlight": "#FFD60A"})
    check("colours: get_brand_colours returns the stored colours",
          bk.get_brand_colours(email)["primary"] == "#112233")
    expect_raises("colours: bad hex rejected",
                  lambda: bk.set_colours(email, {"primary": "red", "secondary": "#445566",
                                                 "caption_highlight": "#FFD60A"}),
                  must_contain="primary")


def test_fonts():
    expect_raises("font: corrupt font rejected",
                  lambda: bk.validate_font(read_fixture("brandkit_corrupt_font.ttf"),
                                          "brandkit_corrupt_font.ttf"),
                  must_contain="corrupt")
    expect_raises("font: renamed executable as .ttf rejected",
                  lambda: bk.validate_font(read_fixture("brandkit_fake_logo.png"), "font.ttf"),
                  must_contain="not a valid font")
    expect_raises("font: Free plan cannot upload a font",
                  lambda: bk.upload_font(FREE, {"slug": "starter"},
                                         read_fixture("brandkit_font.ttf"), "font.ttf"),
                  kinds=(PermissionError,), must_contain="Creator")
    email = "brandkit-font-a@test.com"
    rec = bk.upload_font(email, {"slug": "creator"}, read_fixture("brandkit_font.ttf"),
                         "brandkit_font.ttf")
    check("font: valid TTF accepted with family + format",
          rec["format"] == "ttf" and rec["family"] == "BrandkitTest",
          f"rec={rec}")
    path = bk.font_path(email, rec["id"])
    cov = bk.check_font_coverage(path, "Hello")
    check("font: English caption fully covered (no warning)",
          cov["missing"] == [] and cov["warning"] is None, f"cov={cov}")
    cov_te = bk.check_font_coverage(path, "Hello \u0c05\u0c2e\u0c4d\u0c2e")
    check("font: Telugu caption warns naming the missing characters",
          "\u0c05" in cov_te["missing"] and "\u0c2e" in cov_te["missing"]
          and cov_te["warning"] is not None and "\u0c05" in cov_te["warning"],
          f"cov={cov_te}")
    # Creator font limit is 2: a 2nd upload passes, a 3rd is rejected.
    bk.upload_font(email, {"slug": "creator"}, read_fixture("brandkit_font.ttf"), "font2.ttf")
    expect_raises("font: Creator's 3rd font rejected (limit 2)",
                  lambda: bk.upload_font(email, {"slug": "creator"},
                                         read_fixture("brandkit_font.ttf"), "font3.ttf"),
                  must_contain="at most 2")


def test_templates():
    presets = bk.list_presets()
    check("templates: 5 presets shipped",
          len(presets) == 5 and {p["id"] for p in presets} == {
              "bold-pop", "clean-minimal", "cinema", "neon-night",
              "news-lower-third"})
    bold = bk.apply_template("brandkit-x@test.com", "bold-pop")
    check("templates: Bold Pop preset resolves its caption style + colours",
          bold["caption_style"]["font_size"] == 72 and bold["caption_style"]["outline"] == 4
          and bold["caption_style"]["shadow"] == 2
          and bold["caption_style"]["highlight_color"] == "#FFD60A"
          and bold["colours"]["caption_highlight"] == "#FFD60A", f"bold={bold}")
    expect_raises("templates: unknown template id rejected",
                  lambda: bk.apply_template("brandkit-x@test.com", "nope"),
                  must_contain="No template")
    expect_raises("templates: Free plan cannot save a template",
                  lambda: bk.create_template(FREE, {"slug": "starter"}, {"name": "Mine"}),
                  kinds=(PermissionError,), must_contain="Creator")
    email = "brandkit-tpl@test.com"
    saved = bk.create_template(email, {"slug": "creator"},
                               {"name": "Mine", "caption_style": {"font_size": 60},
                                "crop_mode": "center",
                                "colours": {"primary": "#123456", "secondary": "#654321",
                                            "caption_highlight": "#123456"}})
    applied = bk.apply_template(email, saved["id"])
    check("templates: saved template applies its style + colours",
          applied["caption_style"]["font_size"] == 60
          and applied["colours"]["primary"] == "#123456", f"applied={applied}")
    bk.set_default_template(email, saved["id"])
    check("templates: default template stored",
          bk.get_brandkit(email)["default_template_id"] == saved["id"])
    # Creator template limit is 3.
    bk.create_template(email, {"slug": "creator"}, {"name": "Two"})
    bk.create_template(email, {"slug": "creator"}, {"name": "Three"})
    expect_raises("templates: Creator's 4th template rejected (limit 3)",
                  lambda: bk.create_template(email, {"slug": "creator"}, {"name": "Four"}),
                  must_contain="at most 3")


def test_brand_video_validation():
    long_clip = make_video(Path(TMP) / "intro6.mp4", 6.0, color="0x990000")
    short_clip = make_video(Path(TMP) / "intro2.mp4", 2.0, color="0x009900")
    expect_raises("intro/outro: clip over 5 s rejected",
                  lambda: bk.validate_brand_video(long_clip.read_bytes(), "intro6.mp4", "intro"),
                  must_contain="5 seconds")
    info = bk.validate_brand_video(short_clip.read_bytes(), "intro2.mp4", "intro")
    check("intro/outro: valid <=5 s clip accepted with duration",
          1.5 < info["duration_sec"] <= 5.0, f"info={info}")
    expect_raises("intro/outro: Free plan cannot upload an intro",
                  lambda: bk.upload_brand_video(FREE, {"slug": "starter"},
                                                short_clip.read_bytes(), "intro2.mp4", "intro"),
                  kinds=(PermissionError,), must_contain="Creator")
    expect_raises("intro/outro: non-video bytes rejected",
                  lambda: bk.validate_brand_video(b"not a video at all", "intro.mp4", "intro"),
                  must_contain="real MP4")


def test_post_process():
    clip = make_video(Path(TMP) / "clip4.mp4", 4.0, w=1080, h=1920, audio=True)
    intro = make_video(Path(TMP) / "intro2b.mp4", 2.0, w=640, h=360, audio=False)
    outro = make_video(Path(TMP) / "outro3.mp4", 3.0, w=640, h=360, audio=False)
    norm = Path(TMP) / "intro_norm.mp4"
    info = bk.normalise_brand_video(str(intro), str(norm), str(clip))
    probe = ffprobe(str(norm))
    v = next(s for s in probe["streams"] if s["codec_type"] == "video")
    check("post-process: intro normalises to 1080x1920 with audio",
          (int(v["width"]), int(v["height"])) == (1080, 1920)
          and any(s["codec_type"] == "audio" for s in probe["streams"]),
          f"info={info} video={v['width']}x{v['height']}")
    email = "brandkit-post@test.com"
    bk.upload_logo(email, {"slug": "creator"}, png_bytes(), "logo.png")
    spec = {"logo_path": bk.logo_path(email), "logo_corner": "top-right",
            "logo_size": 0.14, "logo_opacity": 0.9,
            "intro_path": str(intro), "outro_path": str(outro)}
    out = Path(TMP) / "branded.mp4"
    facts = bk.apply_brand_to_clip(str(clip), spec, str(out))
    probe = ffprobe(str(out))
    dur = float(probe["format"]["duration"])
    check("post-process: intro+outro+logo concat duration = clip+intro+outro (ffprobe)",
          abs(dur - 9.0) <= 0.6 and facts["logo_applied"] and facts["intro_applied"]
          and facts["outro_applied"] and facts["has_audio"],
          f"dur={dur:.2f} facts={facts}")
    check("post-process: branded output stays 1080x1920",
          (facts["width"], facts["height"]) == (1080, 1920))
    out2 = Path(TMP) / "logo_only.mp4"
    facts2 = bk.apply_brand_to_clip(str(clip), {"logo_path": bk.logo_path(email),
                                                "logo_corner": "top-left", "logo_size": 0.14,
                                                "logo_opacity": 1.0}, str(out2))
    check("post-process: logo-only keeps duration + audio in sync",
          abs(float(ffprobe(str(out2))["format"]["duration"]) - 4.0) <= 0.6
          and facts2["has_audio"] and facts2["logo_applied"])
    out3 = Path(TMP) / "noop.mp4"
    facts3 = bk.apply_brand_to_clip(str(clip), {}, str(out3))
    check("post-process: empty spec copies the clip unchanged",
          abs(float(ffprobe(str(out3))["format"]["duration"]) - 4.0) <= 0.6
          and not facts3["logo_applied"] and not facts3["intro_applied"])


def test_usage_and_delete():
    email = "brandkit-usage@test.com"
    check("usage: fresh user uses 0 bytes", bk.brandkit_usage(email) == 0)
    bk.upload_logo(email, {"slug": "creator"}, png_bytes(), "logo.png")
    bk.upload_font(email, {"slug": "creator"}, read_fixture("brandkit_font.ttf"), "font.ttf")
    used = bk.brandkit_usage(email)
    check("usage: brand files counted after uploads", used > 1000, f"used={used}")
    spec = bk.default_brand_spec_for_render(email)
    check("render spec: default spec carries the logo path",
          spec["logo_path"] == bk.logo_path(email) and spec["colours"]["primary"] == "#FFD60A")
    result = bk.delete_user_brandkit(email)
    check("delete: account deletion removes all brand assets",
          result["deleted_bytes"] == used and result["files_deleted"] >= 2
          and bk.brandkit_usage(email) == 0
          and bk.get_brandkit(email)["logos"] == [],
          f"result={result}")


# ---------------------------------------------------------------- HTTP tests
def test_http():
    proc = start_server()
    try:
        status, body = req("GET", "/api/brandkit", email=FREE)
        check("http: GET /api/brandkit works for a Free user",
              status == 200 and body["limits"]["logos"] == 0, f"{status} {body}")
        status, body = req("GET", "/api/brandkit/presets", email=FREE)
        check("http: GET /api/brandkit/presets returns 6 presets",
              status == 200 and len(body.get("presets", [])) == 6
              and body["presets"][0]["caption_style"]["highlight_color"] == "#FFD60A",
              f"{status} {body}")
        status, body = req_file("/api/brandkit/logo", "logo.png", png_bytes(), FREE)
        check("http: Free logo upload is 403 (plan-gated server-side)",
              status == 403, f"{status} {body}")
        status, body = req("POST", "/api/brandkit/templates",
                           {"name": "Mine"}, email=FREE)
        check("http: Free template save is 403",
              status == 403, f"{status} {body}")
        status, body = req_file("/api/brandkit/logo", "logo.png", png_bytes(), CREATOR)
        check("http: Creator logo upload succeeds",
              status == 200 and body.get("id"), f"{status} {body}")
        stored = Path(bk.logo_path(CREATOR)).read_bytes()
        check("http: uploaded logo on disk is a real PNG",
              stored[:8] == b"\x89PNG\r\n\x1a\n")
        status, body = req_file("/api/brandkit/logo", "logo2.png", png_bytes(), CREATOR)
        check("http: Creator's 2nd logo upload is 422",
              status == 422, f"{status} {body}")
        status, body = req_file("/api/brandkit/logo", "logo.png",
                                read_fixture("brandkit_fake_logo.png"), STUDIO)
        check("http: renamed-executable logo upload is 422",
              status == 422, f"{status} {body}")
        status, body = req_file("/api/brandkit/fonts", "bad.ttf",
                                read_fixture("brandkit_corrupt_font.ttf"), CREATOR)
        check("http: corrupt font upload is 422",
              status == 422, f"{status} {body}")
        status, body = req_file("/api/brandkit/fonts", "brandkit_font.ttf",
                                read_fixture("brandkit_font.ttf"), CREATOR)
        check("http: valid font upload succeeds",
              status == 200 and body.get("format") == "ttf", f"{status} {body}")
        font_id = body.get("id")
        status, body = req("POST", "/api/brandkit/fonts/coverage",
                           {"font_id": font_id, "text": "Hello \u0c05\u0c2e"},
                           email=CREATOR)
        check("http: font coverage warns about missing Telugu characters",
              status == 200 and body.get("warning") is not None
              and "\u0c05" in "".join(body.get("missing", [])),
              f"{status} {body}")
        status, body = req("POST", "/api/brandkit/colours",
                           {"primary": "#112233", "secondary": "#445566",
                            "caption_highlight": "#FFD60A"}, email=CREATOR)
        check("http: brand colours save",
              status == 200 and body["colours"]["primary"] == "#112233",
              f"{status} {body}")
        long_intro = make_video(Path(TMP) / "intro6_http.mp4", 6.0, color="0x990000")
        status, body = req_file("/api/brandkit/intro", "intro.mp4",
                                long_intro.read_bytes(), CREATOR)
        check("http: intro over 5 s is 422",
              status == 422 and "5" in str(body.get("detail", "")), f"{status} {body}")
        short_intro = make_video(Path(TMP) / "intro2_http.mp4", 2.0, color="0x009900")
        status, body = req_file("/api/brandkit/intro", "intro.mp4",
                                short_intro.read_bytes(), CREATOR)
        check("http: valid intro upload succeeds",
              status == 200 and 1.5 < body.get("duration_sec", 0) <= 5.0,
              f"{status} {body}")
        status, body = req("DELETE", "/api/brandkit/intro", email=CREATOR)
        check("http: intro delete succeeds",
              status == 200 and body.get("deleted") is True, f"{status} {body}")
        status, body = req("GET", "/api/brandkit", email=CREATOR)
        check("http: GET reflects the uploaded logo + font + colours",
              status == 200 and body["logo"] is not None and len(body["fonts"]) == 1
              and body["colours"]["primary"] == "#112233", f"{status} {body}")
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


def main():
    plans_mod.seed_plans()
    subs_mod.set_plan(CREATOR, "creator", billing="monthly", actor="test")
    subs_mod.set_plan(STUDIO, "studio-pro", billing="monthly", actor="test")
    test_plan_limits()
    test_logo_rejections()
    test_logo_acceptance()
    test_logo_placement()
    test_colours()
    test_fonts()
    test_templates()
    test_brand_video_validation()
    test_post_process()
    test_usage_and_delete()
    test_http()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} brandkit checks passed. Temp dir: {TMP}")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"FAILED: {name} — {detail}")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
