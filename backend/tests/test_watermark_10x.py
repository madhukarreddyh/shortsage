"""ShortSage watermark — 10x test run.

Every check runs 10 times; any failure is fixed and the item is
re-tested 10 more times. Run:  .venv/bin/python backend/tests/test_watermark_10x.py
from ~/workspace/shortwave/ (it starts its own uvicorn on port 8001
with ADMIN_TOKEN=test-wm-10x and stops it afterwards).

Checks (x10 each):
- plan watermark flags: starter/creator True, studio-pro/enterprise False
- public settings: starter watermark_on True, studio-pro False
- admin GET/PATCH with token (200), without token (401), invalid values (422)
- make_transparent(): white-background test logo -> PNG with real alpha
- build_ffmpeg_watermark_filters(): new defaults (user decision
  2026-11-22) — ONE moving logo, text OFF, tiles OFF; text + tiles
  still work when explicitly enabled (admin choice); Pro/Enterprise -> ""
- forensic code: POST creates SS-<12 hex>, GET returns the same code,
  re-POST is deterministic; no token -> 401
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

BASE = "http://127.0.0.1:8001"
TOKEN = "test-wm-10x"
RUNS = 10

# Rate-limit isolation: the API now enforces per-IP limits (admin
# 30/min, general per plan) — see backend/app/rate_limits.py. This
# test fires ~15 admin calls per run, so every run gets its own
# simulated client IP, exactly like test_rate_limits.py does.
# Without this, run 2+ trips the admin 30/min rule with 429s.
CTX = {"ip": "203.0.113.150"}

passed: dict[str, int] = {}
failed: dict[str, list[str]] = {}


def check(name: str, ok: bool, detail: str = "") -> None:
    passed[name] = passed.get(name, 0) + (1 if ok else 0)
    if not ok:
        failed.setdefault(name, []).append(detail or "failed")


def req(method: str, path: str, body: dict | None = None, token: str | None = None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Admin-Token"] = token
        # Admin calls NEVER carry the rotating X-Forwarded-For: the
        # emergency "new admin IP" trigger locks the whole app down when
        # a valid admin token appears from a second IP (seen 2026-11-21:
        # this test's per-run IPs 203.0.113.150-159 locked the live
        # server mid-run and broke the Phase 2 suite with 503s).
        # Loopback is never learned and never triggers (emergency.py).
        # The admin 30/min bucket is reset per run below instead.
    else:
        headers["X-Forwarded-For"] = CTX["ip"]
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def main() -> int:
    from PIL import Image, ImageDraw  # noqa: PLC0415
    from app.watermark import (  # noqa: PLC0415
        WatermarkSettings,
        build_ffmpeg_watermark_filters,
        generate_forensic_code,
        load_settings,
        make_transparent,
        png_has_alpha,
    )

    # --- start the API on its own port (pid-tracked, killed by pid) ---
    settings_path = BACKEND / "data" / "watermark.json"
    original_settings = settings_path.read_text(encoding="utf-8")
    env = dict(os.environ, ADMIN_TOKEN=TOKEN)
    proc = subprocess.Popen(
        [str(BACKEND / ".venv" / "bin" / "uvicorn"), "app.main:app", "--port", "8001", "--log-level", "warning"],
        cwd=str(BACKEND), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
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

        for i in range(RUNS):
            CTX["ip"] = f"203.0.113.{150 + i}"
            # Fresh admin rate-limit bucket per run: admin calls now all
            # come from loopback (see req()), so they share one bucket
            # (~15 calls/run would trip the admin 30/min rule by run 3).
            req("POST", "/api/admin/rate-limits/reset", token=TOKEN)
            # --- plan flags ---
            status, plans = req("GET", "/api/plans")
            flags = {p["slug"]: p["watermark"] for p in plans} if status == 200 else {}
            check("plan flags starter/creator ON, pro/enterprise OFF",
                  flags == {"starter": True, "creator": True, "studio-pro": False, "enterprise": False},
                  f"run {i}: {flags}")

            # --- public settings ---
            status, s = req("GET", "/api/watermark/settings?plan_slug=starter")
            check("public settings starter watermark_on", status == 200 and s.get("watermark_on") is True, f"run {i}: {s}")
            status, s = req("GET", "/api/watermark/settings?plan_slug=studio-pro")
            check("public settings studio-pro watermark_on False", status == 200 and s.get("watermark_on") is False, f"run {i}: {s}")

            # --- admin GET ---
            status, _ = req("GET", "/api/admin/watermark")
            check("admin GET without token -> 401", status == 401, f"run {i}: {status}")
            status, s = req("GET", "/api/admin/watermark", token=TOKEN)
            check("admin GET with token -> 200", status == 200 and s.get("text") == "ShortSage", f"run {i}: {status}")

            # --- admin PATCH valid (toggle off, verify, toggle on, verify) ---
            status, s = req("PATCH", "/api/admin/watermark", {"text_enabled": False}, token=TOKEN)
            check("admin PATCH text off -> 200", status == 200 and s.get("text_enabled") is False, f"run {i}: {status} {s}")
            status, s = req("PATCH", "/api/admin/watermark", {"text_enabled": True}, token=TOKEN)
            check("admin PATCH text on -> 200", status == 200 and s.get("text_enabled") is True, f"run {i}: {status} {s}")

            # --- admin PATCH auth + validation ---
            status, _ = req("PATCH", "/api/admin/watermark", {"text_enabled": False})
            check("admin PATCH without token -> 401", status == 401, f"run {i}: {status}")
            for bad, name in [({"opacity": 0.9}, "opacity 0.9"), ({"opacity": 0.1}, "opacity 0.1"),
                              ({"font_size": 200}, "font_size 200"), ({"text_position": "middle"}, "bad position"),
                              ({"move_interval_sec": 1}, "interval 1")]:
                status, _ = req("PATCH", "/api/admin/watermark", bad, token=TOKEN)
                check(f"admin PATCH invalid {name} -> 422", status == 422, f"run {i}: {status}")

            # --- logo auto-transparency (vary the logo each run) ---
            colors = [(124, 58, 237), (37, 99, 235), (220, 38, 38), (5, 150, 105)]
            color = colors[i % len(colors)]
            img = Image.new("RGB", (200, 200), "white")
            d = ImageDraw.Draw(img)
            d.ellipse([40 + i, 40, 160 + i, 160], fill=color)
            img.save("/tmp/wm10_logo.jpg", quality=95)
            out = make_transparent("/tmp/wm10_logo.jpg")
            import io as _io
            import numpy as _np
            arr = _np.asarray(Image.open(_io.BytesIO(out)).convert("RGBA"))
            check("logo auto-transparent (alpha, corners 0, body opaque)",
                  png_has_alpha(out) and arr[0, 0, 3] == 0 and arr[-1, -1, 3] == 0
                  and int(_np.sum(arr[:, :, 3] == 255)) > 1000,
                  f"run {i}: corners={arr[0,0,3]}/{arr[-1,-1,3]} opaque={int(_np.sum(arr[:,:,3]==255))}")

            # --- filter string: new defaults (user decision 2026-11-22) ---
            # Text OFF, tiles OFF, logo ON + moving. ONE moving logo,
            # no text, no tiles. Explicit settings object — the admin
            # PATCH checks above flip the live file, so load_settings()
            # cannot be trusted for this check inside the loop.
            st = WatermarkSettings(text_enabled=False, tile_enabled=False,
                                   logo_enabled=True, logo_url="https://example.com/logo.png")
            f = build_ffmpeg_watermark_filters("starter", st, 1080, 1920,
                                               font_file="/fonts/NotoSans-Regular.ttf",
                                               bold_font_file="/fonts/NotoSans-Bold.ttf")
            check("filter: single moving logo, no text, no tiles",
                  "[1:v]" in f and "overlay=x='" in f and "mod(floor(t/2),4)" in f
                  and "drawtext" not in f and f.count("overlay") == 1, f"run {i}")
            # Text + tiles when explicitly enabled (admin choice).
            st2 = st.model_copy(update={"text_enabled": True, "tile_enabled": True})
            f2 = build_ffmpeg_watermark_filters("starter", st2, 1080, 1920,
                                                font_file="/fonts/NotoSans-Regular.ttf",
                                                bold_font_file="/fonts/NotoSans-Bold.ttf")
            check("filter: bold font for main text", "NotoSans-Bold.ttf" in f2, f"run {i}")
            check("filter: moving corners every 2s", "mod(floor(t/2),4)" in f2, f"run {i}")
            check("filter: bottom-right home (x=W-tw-20 first)", "x='(if(eq(mod(floor(t/2),4),0),W-tw-20" in f2, f"run {i}")
            check("filter: two diagonal tile layers", f2.count("mod(t*40,W)") >= 2 and "H/W" in f2, f"run {i}")
            check("filter: logo overlay moving", "overlay=x='" in f2 and "W-w-20" in f2, f"run {i}")
            check("filter: shadow readable light+dark", "shadowcolor=black@0.6" in f2, f"run {i}")
            check("filter: Pro/Enterprise -> empty",
                  build_ffmpeg_watermark_filters("studio-pro", st, 1080, 1920) == ""
                  and build_ffmpeg_watermark_filters("enterprise", st, 1080, 1920) == "",
                  f"run {i}")

            # --- forensic code ---
            clip = f"clip-10x-{i}"
            status, rec = req("POST", f"/api/admin/clips/{clip}/forensic", {"user_id": "tester@example.com"}, token=TOKEN)
            code = rec.get("code", "")
            check("forensic POST -> SS-<12 hex>", status == 200 and re.fullmatch(r"SS-[0-9A-F]{12}", code) is not None,
                  f"run {i}: {status} {rec}")
            check("forensic code deterministic", generate_forensic_code("tester@example.com", clip) == code, f"run {i}")
            status, rec2 = req("GET", f"/api/admin/clips/{clip}/forensic", token=TOKEN)
            check("forensic GET returns same code", status == 200 and rec2.get("code") == code, f"run {i}: {status}")
            status, _ = req("POST", "/api/admin/clips/x/forensic", {"user_id": "a@b.c"})
            check("forensic POST without token -> 401", status == 401, f"run {i}: {status}")
            check("forensic not claimed embedded", rec.get("embedded") is False, f"run {i}: {rec}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        settings_path.write_text(original_settings, encoding="utf-8")

    print(f"\n=== watermark 10x results ({RUNS} runs per check) ===")
    all_ok = True
    for name in sorted(set(list(passed) + list(failed))):
        n = passed.get(name, 0)
        ok = n == RUNS and name not in failed
        all_ok = all_ok and ok
        print(f"{'PASS' if ok else 'FAIL'}  {n}/{RUNS}  {name}")
        for detail in failed.get(name, [])[:2]:
            print(f"       -> {detail}")
    print("ALL GREEN" if all_ok else "FAILURES PRESENT — fix and re-run 10x")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
