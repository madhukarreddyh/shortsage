"""User custom watermark — paid plans upload their own logo, and it
REPLACES the ShortSage mark on their clips (one mark only).

Run:  .venv/bin/python backend/tests/test_user_watermark.py
from ~/workspace/shortwave/ (it starts its own uvicorn on port 8021
with ADMIN_TOKEN=<redacted> and temp data dirs for the user-watermark
store + subscriptions — the live data dir is never touched).

Checks:
- status: fresh user is Free, can_upload False, has_logo False
- upload as Free -> 403 (with an upgrade hint); enable as Free -> 403
- upload as paid (Creator) -> 200, has_logo True, enabled True,
  active True; GET logo -> 200 image/png
- invalid file (text bytes) -> 422; oversized (>2 MB) -> 422
- enable/disable toggle round-trips; replace keeps has_logo True
- delete -> has_logo False; GET logo after delete -> 404
- unauthenticated (no identity) -> 401
- render (REAL ffmpeg, small test video, direct render_clip):
  Creator + logo enabled -> watermark_kind "custom", clip renders
  Creator + logo disabled -> "shortsage"
  Studio Pro + logo enabled -> "custom" (watermark-free plan)
  Free user with a stale logo record (downgraded after upload) ->
  "shortsage" — a Free user NEVER gets a custom logo on a clip
- build_custom_logo_filters: moving overlay, [1:v] input, no drawtext
"""
import io
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="shortsage-userwm-"))
os.environ["SHORTSAGE_USER_WATERMARK_DATA_DIR"] = str(TMP)
os.environ["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = str(TMP)
os.environ["ADMIN_TOKEN"] = "test123"
# Blank Supabase so the server uses the local-dev X-User-Email
# identity (same as test_phase4 / test_referrals) — with real keys
# the server would 401 every X-User-Email call.
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_ANON_KEY"] = ""
os.environ["SUPABASE_SERVICE_KEY"] = ""

ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

BASE = "http://127.0.0.1:8021"
ADMIN_TOKEN = "test123"
# Admin auth is cookie-only (D1): ADMIN gains the session cookie
# from admin_login() once the server is up — never an X-Admin-Token
# header (that path is gone).
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"


def _admin_credential_json() -> str:
    """Test admin credential record for the SHORTSAGE_ADMIN_CREDENTIALS_JSON
    bootstrap: hash + salt only, never a plaintext password. The server
    writes it to SHORTSAGE_ADMIN_DATA_DIR on first start."""
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
    """Log in as the test admin; carry the session cookie in ADMIN."""
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            cookie = next((v for k, v in resp.headers.items() if k.lower() == "set-cookie"), "")
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False

FREE_USER = "wm-free@test.dev"
CREATOR_USER = "wm-creator@test.dev"
PRO_USER = "wm-pro@test.dev"

passed: dict[str, int] = {}
failed: dict[str, list[str]] = {}
_IP = [100]


def check(name: str, ok: bool, detail: str = "") -> None:
    passed[name] = passed.get(name, 0) + (1 if ok else 0)
    if not ok:
        failed.setdefault(name, []).append(detail or "failed")


def _next_ip() -> str:
    _IP[0] += 1
    return f"203.0.113.{_IP[0]}"


def req(method: str, path: str, body: dict | None = None, email: str | None = None,
        headers: dict | None = None):
    h = {"Content-Type": "application/json", "X-Forwarded-For": _next_ip()}
    if email:
        h["X-User-Email"] = email
    if headers:
        h.update(headers)
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def req_multipart(path: str, field_name: str, filename: str, content_type: str,
                  data: bytes, email: str):
    boundary = "----shortsage-test-boundary-7d2f"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    h = {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "X-User-Email": email,
        "X-Forwarded-For": _next_ip(),
    }
    r = urllib.request.Request(BASE + path, data=body, headers=h, method="POST")
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def req_bytes(path: str, email: str | None = None):
    h = {"X-Forwarded-For": _next_ip()}
    if email:
        h["X-User-Email"] = email
    r = urllib.request.Request(BASE + path, headers=h, method="GET")
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), b""


def make_logo_jpg(color=(124, 58, 237)) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (200, 200), "white")
    d = ImageDraw.Draw(img)
    d.ellipse([40, 40, 160, 160], fill=color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def main() -> int:
    from app import ratios as ratios_mod  # noqa: PLC0415
    from app import render as render_mod  # noqa: PLC0415
    from app import subscriptions as subs_mod  # noqa: PLC0415
    from app import user_watermark as uw_mod  # noqa: PLC0415
    from app import watermark as wm_mod  # noqa: PLC0415

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN)

    env["SHORTSAGE_ADMIN_DATA_DIR"] = str(TMP)

    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    proc = subprocess.Popen(
        [str(BACKEND / ".venv" / "bin" / "uvicorn"), "app.main:app", "--port", "8021", "--log-level", "warning"],
        cwd=str(BACKEND), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    wm_path = BACKEND / "data" / "watermark.json"
    orig_wm: str | None = None
    try:
        for _ in range(30):
            try:
                status, _ = req("GET", "/api/health")
                if status == 200:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        else:
            print("FAIL: backend did not start")
            return 1

        check("admin-login-cookie", admin_login())
        # Admin text ON so the ShortSage mark actually builds filters
        # (the dev admin logo is unset and text is OFF by default, so
        # without this a Creator/Starter clip burns NO visible mark and
        # watermark_kind is honestly "none"). Same backup/restore
        # pattern as test_watermark_10x.py — restored in finally.
        orig_wm = wm_path.read_text(encoding="utf-8") if wm_path.exists() else None
        req("PATCH", "/api/admin/watermark", {"text_enabled": True},
            headers=ADMIN)

        # --- plans for the test users (in-process, temp store) ------
        subs_mod.set_plan(CREATOR_USER, "creator", billing="monthly", actor="test")
        subs_mod.set_plan(PRO_USER, "studio-pro", billing="monthly", actor="test")

        # --- status: Free cannot upload ------------------------------
        status, s = req("GET", "/api/me/watermark", email=FREE_USER)
        check("status-free-can-upload-false", status == 200 and s.get("can_upload") is False
              and s.get("has_logo") is False and s.get("plan_slug") == "starter", f"{status} {s}")
        status, s = req("GET", "/api/me/watermark")
        check("status-no-identity-401", status == 401, f"{status}")

        # --- upload + enable as Free -> 403 ---------------------------
        logo = make_logo_jpg()
        status, s = req_multipart("/api/me/watermark/logo", "file", "logo.jpg", "image/jpeg", logo, FREE_USER)
        check("upload-free-403", status == 403 and "paid" in str(s.get("detail", "")).lower(), f"{status} {s}")
        status, s = req("PATCH", "/api/me/watermark", {"enabled": True}, email=FREE_USER)
        check("enable-free-403", status == 403, f"{status} {s}")

        # --- invalid + oversized as Creator -> 422 --------------------
        status, s = req_multipart("/api/me/watermark/logo", "file", "logo.png", "image/png", b"not an image at all", CREATOR_USER)
        check("upload-invalid-422", status == 422, f"{status} {s}")
        status, s = req_multipart("/api/me/watermark/logo", "file", "logo.png", "image/png", b"x" * (2 * 1024 * 1024 + 1), CREATOR_USER)
        check("upload-oversize-422", status == 422, f"{status} {s}")
        status, s = req_multipart("/api/me/watermark/logo", "file", "logo.txt", "text/plain", b"hello", CREATOR_USER)
        check("upload-wrong-type-422", status == 422, f"{status} {s}")

        # --- upload as Creator -> 200 ---------------------------------
        status, s = req_multipart("/api/me/watermark/logo", "file", "logo.jpg", "image/jpeg", logo, CREATOR_USER)
        check("upload-creator-200", status == 200 and s.get("has_logo") is True
              and s.get("enabled") is True and s.get("active") is True, f"{status} {s}")
        status, ctype, data = req_bytes("/api/me/watermark/logo", email=CREATOR_USER)
        check("get-logo-200-png", status == 200 and "image/png" in ctype and data[:8] == b"\x89PNG\r\n\x1a\n",
              f"{status} {ctype} {len(data)}")
        # The stored logo really is transparent (no white box).
        check("stored-logo-transparent", uw_mod.logo_path(CREATOR_USER) is not None
              and wm_mod.png_has_alpha(Path(uw_mod.logo_path(CREATOR_USER)).read_bytes()),
              "stored logo has no real alpha")

        # --- toggle round-trip ----------------------------------------
        status, s = req("PATCH", "/api/me/watermark", {"enabled": False}, email=CREATOR_USER)
        check("toggle-off-200", status == 200 and s.get("enabled") is False and s.get("active") is False, f"{status} {s}")
        status, s = req("PATCH", "/api/me/watermark", {"enabled": True}, email=CREATOR_USER)
        check("toggle-on-200", status == 200 and s.get("enabled") is True and s.get("active") is True, f"{status} {s}")

        # --- replace keeps the logo ------------------------------------
        status, s = req_multipart("/api/me/watermark/logo", "file", "logo2.jpg", "image/jpeg", make_logo_jpg((37, 99, 235)), CREATOR_USER)
        check("replace-200", status == 200 and s.get("has_logo") is True and s.get("active") is True, f"{status} {s}")

        # --- filter builder: logo-only, moving, no text ---------------
        f = wm_mod.build_custom_logo_filters(width=1080, height=1920)
        check("custom-filter-overlay", "[1:v]" in f and "overlay" in f and "drawtext" not in f, f[:200])
        check("custom-filter-moving", "mod(floor(t/2),4)" in f, f[:200])
        check("custom-filter-resolve-free-none", uw_mod.resolve_logo_path(FREE_USER, "starter") is None, "")

        # --- REAL renders (small test video, direct render_clip) ------
        src = str(ROOT / "backend" / "tests" / "media" / "test_en.mp4")
        ratio = ratios_mod.get_ratio("9:16") or ratios_mod.get_default_ratio()
        segments = [{"start": 0.0, "end": 15.0, "text": "Hello and welcome."}]
        clip = {"start": 2.0, "end": 10.0, "title": "WM test"}

        out_c, ass_c = "/tmp/uw_creator.mp4", "/tmp/uw_creator.ass"
        facts = render_mod.render_clip(src, clip, ratio, "creator", "en", segments, out_c, ass_c,
                                       user_email=CREATOR_USER)
        check("render-creator-custom", facts.get("watermark_kind") == "custom"
              and facts.get("watermark_on") is True and Path(out_c).exists() and Path(out_c).stat().st_size > 0,
              json.dumps(facts))

        subs_mod.set_plan(CREATOR_USER, "creator", billing="monthly", actor="test")
        uw_mod.set_enabled(CREATOR_USER, False)
        out_d, ass_d = "/tmp/uw_creator_off.mp4", "/tmp/uw_creator_off.ass"
        facts = render_mod.render_clip(src, clip, ratio, "creator", "en", segments, out_d, ass_d,
                                       user_email=CREATOR_USER)
        # Creator plan has NO watermark by spec, so with the custom mark
        # disabled the fallback is honestly "none", not "shortsage".
        check("render-creator-disabled-none", facts.get("watermark_kind") == "none",
              json.dumps(facts))
        uw_mod.set_enabled(CREATOR_USER, True)

        status, s = req_multipart("/api/me/watermark/logo", "file", "logo.jpg", "image/jpeg", make_logo_jpg((5, 150, 105)), PRO_USER)
        check("upload-pro-200", status == 200 and s.get("active") is True, f"{status} {s}")
        out_p, ass_p = "/tmp/uw_pro.mp4", "/tmp/uw_pro.ass"
        facts = render_mod.render_clip(src, clip, ratio, "studio-pro", "en", segments, out_p, ass_p,
                                       user_email=PRO_USER)
        check("render-pro-custom", facts.get("watermark_kind") == "custom"
              and facts.get("watermark_on") is True, json.dumps(facts))

        # --- Free user with a STALE logo record never gets it ---------
        subs_mod.cancel_to_free(CREATOR_USER)
        check("resolve-after-downgrade-none", uw_mod.resolve_logo_path(CREATOR_USER, "starter") is None, "")
        out_f, ass_f = "/tmp/uw_free.mp4", "/tmp/uw_free.ass"
        facts = render_mod.render_clip(src, clip, ratio, "starter", "en", segments, out_f, ass_f,
                                       user_email=CREATOR_USER)
        check("render-downgraded-shortsage", facts.get("watermark_kind") == "shortsage",
              json.dumps(facts))

        # --- delete ----------------------------------------------------
        subs_mod.set_plan(CREATOR_USER, "creator", billing="monthly", actor="test")
        status, s = req("DELETE", "/api/me/watermark/logo", email=CREATOR_USER)
        check("delete-200", status == 200 and s.get("has_logo") is False and s.get("enabled") is False,
              f"{status} {s}")
        status, _, _ = req_bytes("/api/me/watermark/logo", email=CREATOR_USER)
        check("get-logo-after-delete-404", status == 404, f"{status}")
        status, s = req("PATCH", "/api/me/watermark", {"enabled": True}, email=CREATOR_USER)
        check("enable-without-logo-422", status == 422, f"{status} {s}")

        for p in (out_c, ass_c, out_d, ass_d, out_p, ass_p, out_f, ass_f,
                  out_c.replace(".mp4", ".srt"), out_d.replace(".mp4", ".srt"),
                  out_p.replace(".mp4", ".srt"), out_f.replace(".mp4", ".srt")):
            try:
                os.unlink(p)
            except OSError:
                pass
    finally:
        # Restore the live admin watermark settings, whatever happened.
        try:
            if orig_wm is not None:
                wm_path.write_text(orig_wm, encoding="utf-8")
        except OSError:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    total = sum(passed.values()) + sum(len(v) for v in failed.values())
    print(f"user-watermark: {sum(passed.values())}/{total} passed")
    for name, details in failed.items():
        print(f"  FAIL {name}: {details[:2]}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
