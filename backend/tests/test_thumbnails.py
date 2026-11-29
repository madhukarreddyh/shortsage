"""Thumbnail tests: one real still image per rendered clip and per
combined video, taken from the video itself (midpoint frame), cached
on disk, served through the same access gates as the clip download.

Checks:
  - thumbnail is a valid JPEG (magic bytes), 360 px wide, correct
    aspect (640 tall for 9:16, 202 tall for 16:9),
  - it is a real frame, not a blank/placeholder: pixel variation is
    high, it matches a frame grabbed directly at the midpoint within
    a small tolerance, and it differs from the first frame,
  - anything burned into the clip file (a white box standing in for
    the Free-plan watermark) appears in the thumbnail,
  - thumbnail_url is carried on the clip list and the combined list,
  - second request is served from cache (same bytes, same mtime),
  - replacing the clip file regenerates the thumbnail,
  - unknown clip/combined -> 404; another user's clip -> 403;
    workspace viewer -> 200, workspace outsider -> 404,
  - thumbnail requests charge no processing minutes,
  - deleting a project removes its cached thumbnails from disk,
  - clip file gone -> thumbnail 404 (same as the clip download).

Own uvicorn on :8187 (ADMIN_TOKEN=<redacted>
pointed at a temp dir — nothing here touches the live backend/data/
files or the live dev servers).

Run: python3 tests/test_thumbnails.py   (from backend/)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8187
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Thumb-Test-Admin-9xQ!"

OWNER = "thumb-owner@test.com"
OTHER = "thumb-other@test.com"
WS_OWNER = "thumb-ws-owner@test.com"
WS_ED = "thumb-ws-editor@test.com"
WS_VIEWER = "thumb-ws-viewer@test.com"
WS_OUTSIDER = "thumb-ws-outsider@test.com"

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"  FAIL {name} :: {detail[:400]}")


def req(method, path, body=None, email=None, headers=None):
    r = urllib.request.Request(BASE + path, method=method)
    if body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    if email:
        r.add_header("X-User-Email", email)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"raw": e.read().decode(errors="replace")[:300]}
    except Exception as e:
        return 0, {"error": str(e)}


def req_bytes(method, path, email=None):
    """Raw-bytes request (for the thumbnail endpoints). Returns
    (status, content_type, bytes)."""
    r = urllib.request.Request(BASE + path, method=method)
    if email:
        r.add_header("X-User-Email", email)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read()
    except Exception as e:
        return 0, "", str(e).encode()


def kill_stale_server(port):
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return
    for line in out.splitlines():
        if f":{port} " in line or f":{port}\t" in line:
            parts = line.split()
            pid = None
            for p in parts:
                if p.startswith("pid="):
                    pid = p.split("=", 1)[1].strip(",")
            if pid:
                subprocess.run(["kill", pid], capture_output=True, timeout=10)


def reset_limits():
    code, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    return code == 200


def admin_login():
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


DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_BRANDKIT_DATA_DIR",
    "SHORTSAGE_CAPTIONS_DATA_DIR", "SHORTSAGE_CONNECTIONS_DATA_DIR",
    "SHORTSAGE_COUNTRY_DATA_DIR", "SHORTSAGE_CREDITS_DATA_DIR",
    "SHORTSAGE_CUSTOM_AI_DATA_DIR", "SHORTSAGE_DEVICES_DATA_DIR",
    "SHORTSAGE_EMAIL_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_PUBLISH_JOBS_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR", "SHORTSAGE_RATIOS_DATA_DIR",
    "SHORTSAGE_RECOVERY_PIN_DATA_DIR", "SHORTSAGE_REFERRALS_DATA_DIR",
    "SHORTSAGE_SIGNED_URLS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_WORKSPACES_DATA_DIR",
    "SHORTSAGE_YOUTUBE_DATA_DIR", "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_TOPUPS_DATA_DIR",
]


def build_env(tmp, extra=None):
    env = dict(os.environ, ADMIN_TOKEN="thumb-test-admin-token", PYTHONUNBUFFERED="1")
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        env[var] = ""
    for var in DATA_DIR_VARS:
        env[var] = str(tmp)
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmp / "uploads")
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    env["APP_URL"] = BASE
    if extra:
        env.update(extra)
    return env


def start_server(tmp, extra=None):
    kill_stale_server(PORT)
    env = build_env(tmp, extra)
    log_f = open(tmp / "uvicorn.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(BACKEND / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=BACKEND, env=env, stdout=log_f, stderr=subprocess.STDOUT, text=True)
    ok = False
    for _ in range(60):
        if proc.poll() is not None:
            break
        try:
            status, _ = req("GET", "/api/health")
            if status == 200 and admin_login():
                ok = True
                break
        except Exception:
            pass
        time.sleep(0.5)
    if not ok:
        try:
            proc.terminate()
        except Exception:
            pass
        raise RuntimeError("could not start test server")
    return proc


def stop_server(proc):
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=10)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def invite_and_accept(ws_id, email, role, actor):
    """Create an invite in-process (only there does the raw token
    exist) and accept it over HTTP. Returns (status, body)."""
    from app import workspaces as w

    _public, raw = w.create_invite(ws_id, email, role, False, actor)
    return req("POST", "/api/workspaces/invites/accept", {"token": raw}, email=email)


def upload_video(path, email, workspace_id=None):
    """Multipart upload exactly like the dashboard form, plus an
    optional workspace_id form field. Returns (status, body)."""
    import http.client
    import mimetypes
    import uuid

    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        content = f.read()
    ctype = mimetypes.guess_type(str(path))[0] or "video/mp4"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"{Path(path).name}\"\r\nContent-Type: {ctype}\r\n\r\n").encode() + content
    body += (f"\r\n--{boundary}\r\nContent-Disposition: form-data; "
             f"name=\"plan_slug\"\r\n\r\nstarter\r\n").encode()
    if workspace_id:
        body += (f"--{boundary}\r\nContent-Disposition: form-data; "
                 f"name=\"workspace_id\"\r\n\r\n{workspace_id}\r\n").encode()
    body += f"--{boundary}--\r\n".encode()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    conn.request("POST", "/api/upload", body=body,
                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                          "X-User-Email": email})
    resp = conn.getresponse()
    data = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, data


def wait_project_ready(project_id, email, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, proj = req("GET", f"/api/projects/{project_id}", email=email)
        if code == 200 and proj.get("status") == "ready":
            return proj
        time.sleep(2)
    return {}


def make_two_color_clip(path, white_box=True):
    """A 6s vertical clip whose picture changes sharply: red for the
    first 2s, blue for the last 4s — so the midpoint frame (blue) is
    unmistakably different from the first frame (red). A white box
    is burned into the top-right corner, standing in for the watermark
    burned into a rendered clip."""
    vf = ("[0:v][1:v]concat=n=2:v=1:a=0,"
          "drawbox=x=900:y=40:w=140:h=140:color=white:t=fill[v]"
          if white_box else "[0:v][1:v]concat=n=2:v=1:a=0[v]")
    cmd = ["ffmpeg", "-y",
           "-f", "lavfi", "-i", "color=c=red:s=1080x1920:r=30:d=2",
           "-f", "lavfi", "-i", "color=c=blue:s=1080x1920:r=30:d=4",
           "-f", "lavfi", "-i", "sine=frequency=440:d=6",
           "-filter_complex", vf, "-map", "[v]", "-map", "2:a",
           "-t", "6", "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-shortest", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"ffmpeg fixture failed: {r.stderr[-300:]}"
    return path


def make_video(path, seconds, w=1080, h=1920, source="testsrc2", white_box=False):
    """A real MP4 whose picture changes over time (animated test
    pattern), so the midpoint frame differs from the first frame.
    white_box burns a white rectangle in the top-right corner —
    standing in for the watermark burned into a rendered clip."""
    vf = f"testsrc2=s={w}x{h}:r=30:d={seconds}" if source == "testsrc2" else \
        f"color=c={source}:s={w}x{h}:r=30:d={seconds}"
    if white_box:
        vf += ",drawbox=x=900:y=40:w=140:h=140:color=white:t=fill"
    cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i", vf,
           "-f", "lavfi", "-i", f"sine=frequency=440:d={seconds}",
           "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-shortest", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"ffmpeg fixture failed: {r.stderr[-300:]}"
    return path


def grab_frame(video, at_seconds, out, width=360):
    """One frame from a video with the same ffmpeg invocation the
    thumbnail generator uses (input seek, scale, JPEG q:v 3)."""
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", str(at_seconds), "-i", str(video),
           "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "3", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"frame grab failed: {r.stderr[-300:]}"
    return out


def jpeg_size(path):
    """(width, height) of a JPEG via ffprobe (no duration needed)."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True, timeout=30)
    w, h = (r.stdout.strip().split(",") + ["0", "0"])[:2]
    return int(w), int(h)


def decode_rgb(path):
    """Decode a JPEG to an (h, w, 3) uint8 numpy array."""
    import numpy as np

    w, h = jpeg_size(path)
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path),
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       capture_output=True, timeout=60)
    assert r.returncode == 0, f"decode failed: {r.stderr[-200:]}"
    arr = np.frombuffer(r.stdout, dtype=np.uint8)
    return arr.reshape((h, w, 3))


def mean_abs_diff(a, b):
    import numpy as np

    return float(np.mean(np.abs(a.astype(np.int16) - b.astype(np.int16))))


def save_clip_record(project_id, clip_id, title, duration_sec, w, h):
    """Write a rendered-clip record the way render.py does, pointing
    at a clip file already placed in clips/<project_id>/."""
    from app import render as render_mod

    record = {
        "id": clip_id, "project_id": project_id, "title": title,
        "start": 0, "end": duration_sec, "duration_sec": duration_sec,
        "ratio": "9:16" if h > w else "16:9",
        "ratio_label": "Vertical 9:16" if h > w else "Horizontal 16:9",
        "caption_code": "en", "width": w, "height": h,
        "size_bytes": 0, "has_audio": True, "watermark_on": True,
        "status": "done",
        "video_url": f"/api/clips/{clip_id}/download",
        "srt_url": f"/api/clips/{clip_id}/srt",
        "thumbnail_url": f"/api/clips/{clip_id}/thumbnail",
        "created_at": int(time.time()),
    }
    render_mod._save_clips(project_id, [record])
    return record


def save_combined_record(project_id, combined_id, title, duration_sec, w, h):
    """Write a combined-video record the way combine.py does."""
    from app import combine as combine_mod

    record = {
        "id": combined_id, "project_id": project_id, "title": title,
        "clip_ids": [], "clip_titles": [title], "transition": "cut",
        "status": "done", "duration_sec": duration_sec,
        "width": w, "height": h, "size_bytes": 0, "has_audio": True,
        "video_url": f"/api/combined/{combined_id}/download",
        "srt_url": f"/api/combined/{combined_id}/srt",
        "thumbnail_url": f"/api/combined/{combined_id}/thumbnail",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    combine_mod._save_combined(project_id, [record])
    return record


def main():
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-thumbnails-"))
    env = build_env(tmp)
    os.environ.update({k: v for k, v in env.items()
                       if k.startswith("SHORTSAGE_") or k == "ADMIN_TOKEN"
                       or k.startswith("SUPABASE_") or k == "APP_URL"})

    from app import admin_auth as aa  # noqa: E402
    from app import auth_methods as auth_methods_mod  # noqa: E402
    from app import subscriptions as subs  # noqa: E402

    aa.set_admin_credential(ADMIN_EMAIL, ADMIN_PASSWORD)
    auth_methods_mod.update_methods(email_verification_enabled=False)
    for email in (OWNER, OTHER, WS_ED, WS_VIEWER, WS_OUTSIDER):
        subs.set_plan(email, "starter")
    # The workspace owner needs a paid plan: a Free (starter) team
    # workspace has 1 seat (owner only), so no member could join.
    subs.set_plan(WS_OWNER, "studio-pro")

    proc = start_server(tmp)
    try:
        print("== thumbnails: personal clip ==")
        src = make_video(tmp / "up_src.mp4", 6.0)
        code, up = upload_video(src, OWNER)
        check("upload 202", code == 202 and bool(up.get("project", {}).get("id")),
              f"{code} {up}")
        pid = (up.get("project") or {}).get("id")
        proj = wait_project_ready(pid, OWNER)
        check("project ready", bool(proj), str(proj)[:200])

        # A rendered vertical clip: red for the first 2s, blue for the
        # last 4s, with a white box in the top-right corner (watermark
        # stand-in). The midpoint (3s) is blue; the first frame is red.
        clip_id = "thumb-clip-1"
        clip_src = make_two_color_clip(tmp / "clip1.mp4")
        clip_dir = tmp / "clips" / pid
        clip_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(clip_src, clip_dir / f"{clip_id}.mp4")
        save_clip_record(pid, clip_id, "Test clip", 6.0, 1080, 1920)

        code, body = req("GET", f"/api/projects/{pid}/clips", email=OWNER)
        clips = body.get("clips", []) if code == 200 else []
        check("clip list carries thumbnail_url",
              code == 200 and clips and clips[0].get("thumbnail_url") == f"/api/clips/{clip_id}/thumbnail",
              f"{code} {body}")

        code, ctype, data = req_bytes("GET", f"/api/clips/{clip_id}/thumbnail", email=OWNER)
        check("clip thumbnail 200 image/jpeg", code == 200 and "image/jpeg" in ctype,
              f"{code} {ctype}")
        check("thumbnail is a real JPEG (magic bytes)",
              data[:3] == b"\xff\xd8\xff", f"{data[:8]!r}")
        thumb_path = tmp / "thumb1.jpg"
        thumb_path.write_bytes(data)
        w, h = jpeg_size(thumb_path)
        check("thumbnail is 360 wide, 9:16 tall (360x640)", (w, h) == (360, 640), f"{w}x{h}")

        import numpy as np
        img = decode_rgb(thumb_path)
        # This fixture is mostly solid blue + a white box, so the
        # variation is small — but a solid-colour placeholder JPEG
        # would have stddev ~0. The blue dominance below is the
        # stronger proof it is the real midpoint frame.
        check("thumbnail is not blank (pixel variation)",
              float(np.std(img)) > 5, f"std={float(np.std(img)):.1f}")
        check("thumbnail shows the blue half (midpoint), not the red half",
              float(np.mean(img[:, :, 2])) > 150 and float(np.mean(img[:, :, 0])) < 100,
              f"B={float(np.mean(img[:, :, 2])):.0f} R={float(np.mean(img[:, :, 0])):.0f}")

        ref_path = tmp / "ref_mid.jpg"
        grab_frame(clip_src, 3.0, ref_path)
        ref = decode_rgb(ref_path)
        check("thumbnail matches the midpoint frame (mean abs diff < 5)",
              mean_abs_diff(img, ref) < 5, f"diff={mean_abs_diff(img, ref):.2f}")

        first_path = tmp / "ref_first.jpg"
        grab_frame(clip_src, 0.5, first_path)
        first = decode_rgb(first_path)
        check("thumbnail differs from the first frame (diff > 5)",
              mean_abs_diff(img, first) > 5, f"diff={mean_abs_diff(img, first):.2f}")

        # The white box (top-right, 900-1040 x 40-180 in the 1080x1920
        # source) lands at x 300-347, y 13-60 in the 360x640 thumbnail.
        box = img[20:50, 305:340, :]
        check("burned-in mark appears in the thumbnail (white box bright)",
              float(np.mean(box)) > 200, f"mean={float(np.mean(box)):.1f}")

        print("== thumbnails: cache ==")
        thumb_file = tmp / "thumbnails" / pid / f"{clip_id}.jpg"
        mtime1 = thumb_file.stat().st_mtime_ns
        code2, _ct2, data2 = req_bytes("GET", f"/api/clips/{clip_id}/thumbnail", email=OWNER)
        mtime2 = thumb_file.stat().st_mtime_ns
        check("second request is served from cache (same bytes, same mtime)",
              code2 == 200 and data2 == data and mtime2 == mtime1,
              f"{code2} mtime {mtime1} -> {mtime2}")

        print("== thumbnails: no minutes charged ==")
        _c, usage_before = req("GET", "/api/usage", email=OWNER)
        for _ in range(3):
            req_bytes("GET", f"/api/clips/{clip_id}/thumbnail", email=OWNER)
        _c, usage_after = req("GET", "/api/usage", email=OWNER)
        check("thumbnail requests charge no minutes (usage unchanged)",
              usage_before == usage_after, f"{usage_before} -> {usage_after}")

        print("== thumbnails: regeneration on source change ==")
        red_src = make_video(tmp / "clip1_red.mp4", 6.0, source="red")
        time.sleep(0.05)
        shutil.copyfile(red_src, clip_dir / f"{clip_id}.mp4")
        code3, _ct3, data3 = req_bytes("GET", f"/api/clips/{clip_id}/thumbnail", email=OWNER)
        check("replacing the clip file regenerates the thumbnail",
              code3 == 200 and data3 != data, f"{code3} same={data3 == data}")

        print("== thumbnails: access ==")
        code, _ct, _d = req_bytes("GET", "/api/clips/does-not-exist/thumbnail", email=OWNER)
        check("unknown clip -> 404", code == 404, f"{code}")
        code, _ct, _d = req_bytes("GET", f"/api/clips/{clip_id}/thumbnail", email=OTHER)
        check("another user's clip -> 403", code == 403, f"{code}")

        print("== thumbnails: combined video ==")
        combined_id = "thumb-combined-1"
        comb_src = make_video(tmp / "combined1.mp4", 8.0, w=1920, h=1080)
        shutil.copyfile(comb_src, clip_dir / f"{combined_id}.mp4")
        save_combined_record(pid, combined_id, "Combined test", 8.0, 1920, 1080)
        code, body = req("GET", f"/api/projects/{pid}/combined", email=OWNER)
        items = body.get("combined", []) if code == 200 else []
        check("combined list carries thumbnail_url",
              code == 200 and items and items[0].get("thumbnail_url") == f"/api/combined/{combined_id}/thumbnail",
              f"{code} {body}")
        code, ctype, cdata = req_bytes("GET", f"/api/combined/{combined_id}/thumbnail", email=OWNER)
        check("combined thumbnail 200 image/jpeg", code == 200 and "image/jpeg" in ctype,
              f"{code} {ctype}")
        comb_thumb = tmp / "comb_thumb.jpg"
        comb_thumb.write_bytes(cdata)
        w, h = jpeg_size(comb_thumb)
        check("combined thumbnail is 360 wide, 16:9 tall (360x202)",
              (w, h) == (360, 202), f"{w}x{h}")
        import numpy as np
        comb_img = decode_rgb(comb_thumb)
        check("combined thumbnail is not blank (pixel variation > 20)",
              float(np.std(comb_img)) > 20, f"std={float(np.std(comb_img)):.1f}")
        code, _ct, _d = req_bytes("GET", "/api/combined/does-not-exist/thumbnail", email=OWNER)
        check("unknown combined -> 404", code == 404, f"{code}")
        code, _ct, _d = req_bytes("GET", f"/api/combined/{combined_id}/thumbnail", email=OTHER)
        check("another user's combined -> 403", code == 403, f"{code}")
        reset_limits()

        print("== thumbnails: workspace access ==")
        code, ws = req("POST", "/api/workspaces", {"name": "Thumb Team"}, email=WS_OWNER)
        check("create team workspace 201", code == 201 and bool(ws.get("id")),
              f"{code} {ws}")
        ws_id = ws.get("id")
        code, body = invite_and_accept(ws_id, WS_ED, "editor", WS_OWNER)
        check("editor accepts invite", code == 200, f"{code} {body}")
        code, body = invite_and_accept(ws_id, WS_VIEWER, "viewer", WS_OWNER)
        check("viewer accepts invite", code == 200, f"{code} {body}")
        reset_limits()

        wsrc = make_video(tmp / "ws_up_src.mp4", 6.0)
        code, wup = upload_video(wsrc, WS_ED, workspace_id=ws_id)
        check("editor uploads into the workspace 202",
              code == 202 and bool((wup.get("project") or {}).get("id")), f"{code} {wup}")
        wpid = (wup.get("project") or {}).get("id")
        check("workspace project ready", bool(wait_project_ready(wpid, WS_ED)))
        ws_clip_id = "thumb-ws-clip-1"
        ws_clip_src = make_video(tmp / "ws_clip1.mp4", 6.0)
        ws_clip_dir = tmp / "clips" / wpid
        ws_clip_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ws_clip_src, ws_clip_dir / f"{ws_clip_id}.mp4")
        save_clip_record(wpid, ws_clip_id, "Workspace clip", 6.0, 1080, 1920)

        code, _ct, _d = req_bytes("GET", f"/api/clips/{ws_clip_id}/thumbnail", email=WS_VIEWER)
        check("workspace viewer may see the thumbnail (200)", code == 200, f"{code}")
        code, _ct, _d = req_bytes("GET", f"/api/clips/{ws_clip_id}/thumbnail", email=WS_OUTSIDER)
        check("workspace outsider gets 404", code == 404, f"{code}")

        print("== thumbnails: source gone, project deleted ==")
        (ws_clip_dir / f"{ws_clip_id}.mp4").unlink()
        code, _ct, _d = req_bytes("GET", f"/api/clips/{ws_clip_id}/thumbnail", email=WS_VIEWER)
        check("clip file gone -> thumbnail 404", code == 404, f"{code}")
        reset_limits()

        code, body = req("DELETE", f"/api/projects/{pid}", email=OWNER)
        check("delete personal project 200", code == 200, f"{code} {body}")
        check("deleting the project removes its cached thumbnails",
              not (tmp / "thumbnails" / pid).exists(),
              str(list((tmp / "thumbnails").glob("*"))))
        reset_limits()
    finally:
        stop_server(proc)
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\nThumbnail tests: {passed} passed, {failed} failed")
    if failures:
        print("Failures:", failures)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
