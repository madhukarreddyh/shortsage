"""Phase 7 team-workspaces tests: CRUD, roles, caps, transfer, leave,
delete, summary, the enabled flag (spec §3.1, §3.7).

Own uvicorn on :8171 (ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR pointed at a temp dir — nothing here touches
the live backend/data/ files or the live dev servers).

Run: python3 tests/test_workspaces.py   (from backend/)
"""
import hashlib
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

PORT = 8171
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

OWNER = "ws-owner@test.com"
ED = "ws-editor@test.com"
VIEWER = "ws-viewer@test.com"
VIEWER2 = "ws-viewer2@test.com"
OUTSIDER = "ws-outsider@test.com"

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
    env = dict(os.environ, ADMIN_TOKEN="test123", PYTHONUNBUFFERED="1")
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


def invite_and_accept(ws_id, email, role, can_post_social=False):
    """Create an invite in-process (only there does the raw token
    exist) and accept it over HTTP. Returns (status, body)."""
    from app import workspaces as w

    _public, raw = w.create_invite(ws_id, email, role, can_post_social, OWNER)
    return req("POST", "/api/workspaces/invites/accept", {"token": raw}, email=email)


def make_video(path, seconds, w=1080, h=1920):
    """A tiny real MP4 (colour video + tone audio) for render tests."""
    cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i",
           f"color=c=0x224488:s={w}x{h}:d={seconds}",
           "-f", "lavfi", "-i", f"sine=frequency=440:d={seconds}",
           "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-shortest", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"ffmpeg fixture failed: {r.stderr[-300:]}"
    return path


def ffprobe_duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_format",
                        "-of", "json", str(path)],
                       capture_output=True, text=True, timeout=60)
    try:
        return float(json.loads(r.stdout or "{}").get("format", {}).get("duration") or 0)
    except (ValueError, TypeError):
        return 0.0


def upload_video(path, email, workspace_id=None):
    """Multipart upload exactly like test_phase5's helper, plus an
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


def wait_job(job_id, timeout=180):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        code, last = req("GET", f"/api/jobs/{job_id}/progress", email=OWNER)
        if code == 200 and last.get("status") in ("done", "failed"):
            return last
        time.sleep(2)
    return last


def wait_project_ready(project_id, email, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, proj = req("GET", f"/api/projects/{project_id}", email=email)
        if code == 200 and proj.get("status") == "ready":
            return proj
        time.sleep(2)
    return {}


def seed_clip(tmp, project_id, clip_id, start=0.0, end=12.0):
    """Write one finished clip record straight into the clip store
    (the server reads clips from disk per request)."""
    clips_dir = tmp / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    clip = {"id": clip_id, "project_id": project_id, "title": "Gap clip",
            "start": start, "end": end, "duration_sec": end - start,
            "status": "done", "ratio": "9:16", "caption_code": "en",
            "created_at": 0}
    with open(clips_dir / f"{project_id}.json", "w", encoding="utf-8") as f:
        json.dump({"project_id": project_id, "clips": [clip]}, f)
    return clip


def main():
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-ws-"))
    env = build_env(tmp)
    os.environ.update({k: v for k, v in env.items()
                       if k.startswith("SHORTSAGE_") or k == "ADMIN_TOKEN"
                       or k.startswith("SUPABASE_") or k == "APP_URL"})

    from app import admin_auth as aa  # noqa: E402
    from app import auth_methods as auth_methods_mod  # noqa: E402
    from app import subscriptions as subs  # noqa: E402

    aa.set_admin_credential(ADMIN_EMAIL, ADMIN_PASSWORD)
    auth_methods_mod.update_methods(email_verification_enabled=False)
    subs.set_plan(OWNER, "studio-pro")
    subs.set_plan(ED, "starter")
    subs.set_plan(VIEWER, "starter")

    # --- (a) flag OFF: workspace routes 503, projects behave pre-Phase-7
    print("== (a) SHORTSAGE_WORKSPACES_ENABLED=0 ==")
    proc = start_server(tmp, {"SHORTSAGE_WORKSPACES_ENABLED": "0"})
    try:
        code, body = req("POST", "/api/workspaces", {"name": "Nope"}, email=OWNER)
        check("flag-off POST /api/workspaces is 503",
              code == 503 and "turned off" in str(body.get("detail", "")), f"{code} {body}")
        code, body = req("GET", "/api/workspaces", email=OWNER)
        check("flag-off GET /api/workspaces is 503", code == 503, f"{code} {body}")
        code, body = req("GET", "/api/projects", email=OWNER)
        check("flag-off GET /api/projects still works (pre-Phase-7)",
              code == 200 and isinstance(body, list), f"{code} {body}")
    finally:
        stop_server(proc)

    # --- (b) flag ON: CRUD
    print("== (b) workspace CRUD ==")
    proc = start_server(tmp)
    try:
        code, ws = req("POST", "/api/workspaces", {"name": "Acme Team"}, email=OWNER)
        check("create workspace 201, owner, 5 seats (Studio Pro)",
              code == 201 and ws.get("my_role") == "owner" and ws.get("seat_limit") == 5
              and ws.get("seats_used") == 1 and ws.get("kind") == "team"
              and str(ws.get("id", "")).startswith("ws_"),
              f"{code} {ws}")
        ws_id = ws.get("id")
        code, body = req("POST", "/api/workspaces", {"name": ""}, email=OWNER)
        check("empty name is 422", code == 422, f"{code} {body}")
        code, body = req("POST", "/api/workspaces", {"name": "x" * 101}, email=OWNER)
        check("101-char name is 422", code == 422, f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}", email=OUTSIDER)
        check("non-member detail is 404 (never confirm the room exists)",
              code == 404, f"{code} {body}")
        code, body = req("GET", "/api/workspaces", email=OWNER)
        check("list shows the workspace",
              code == 200 and any(w.get("id") == ws_id for w in body.get("workspaces", [])),
              f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}", email=OWNER)
        check("detail has members incl. owner",
              code == 200 and any(m.get("email") == OWNER and m.get("role") == "owner"
                                  for m in body.get("members", [])),
              f"{code} {body}")
        reset_limits()

        # --- members via invite + accept
        code, body = invite_and_accept(ws_id, ED, "editor", can_post_social=True)
        check("editor accepts invite (can_post_social True verbatim)",
              code == 200 and body.get("role") == "editor", f"{code} {body}")
        code, body = invite_and_accept(ws_id, VIEWER, "viewer")
        check("viewer accepts invite", code == 200 and body.get("role") == "viewer",
              f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}", email=OWNER)
        members = body.get("members", [])
        ed_row = next((m for m in members if m.get("email") == ED), {})
        check("editor member row shows can_post_social True",
              ed_row.get("can_post_social") is True, str(ed_row))
        check("seats_used is 3 after two accepts",
              body.get("seats_used") == 3, str(body.get("seats_used")))
        reset_limits()

        # --- role management
        code, body = req("PATCH", f"/api/workspaces/{ws_id}/members/{ED}/role",
                         {"role": "admin"}, email=OWNER)
        check("owner promotes editor to admin",
              code == 200 and body.get("role") == "admin", f"{code} {body}")
        code, body = req("PATCH", f"/api/workspaces/{ws_id}/members/{ED}/role",
                         {"role": "editor"}, email=ED)
        check("admin cannot change own role (403)",
              code == 403, f"{code} {body}")
        code, body = req("PATCH", f"/api/workspaces/{ws_id}/members/{OWNER}/role",
                         {"role": "editor"}, email=ED)
        check("admin cannot manage the owner (403)",
              code == 403, f"{code} {body}")
        code, body = req("PATCH", f"/api/workspaces/{ws_id}/members/{VIEWER}/role",
                         {"role": "owner"}, email=OWNER)
        check("role 'owner' is 422", code == 422, f"{code} {body}")
        code, body = req("PATCH", f"/api/workspaces/{ws_id}/members/{VIEWER}/role",
                         {"role": "editor"}, email=VIEWER)
        check("viewer cannot manage roles (403)",
              code == 403, f"{code} {body}")
        code, body = req("PATCH", f"/api/workspaces/{ws_id}/members/{VIEWER}/role",
                         {"role": "editor"}, email=OWNER)
        check("owner promotes viewer to editor",
              code == 200 and body.get("role") == "editor", f"{code} {body}")
        reset_limits()

        # --- caps + posting
        code, body = req("PATCH", f"/api/workspaces/{ws_id}/members/{VIEWER}/cap",
                         {"cap_minutes": 20}, email=OWNER)
        check("set member cap 20",
              code == 200 and body.get("cap_minutes") == 20, f"{code} {body}")
        code, body = req("PATCH", f"/api/workspaces/{ws_id}/members/{VIEWER}/cap",
                         {"cap_minutes": -1}, email=OWNER)
        check("negative cap is 422", code == 422, f"{code} {body}")
        code, body = req("PATCH", f"/api/workspaces/{ws_id}/members/{VIEWER}/cap",
                         {"cap_minutes": None}, email=OWNER)
        check("null cap clears it",
              code == 200 and body.get("cap_minutes") is None, f"{code} {body}")
        code, body = req("PATCH", f"/api/workspaces/{ws_id}/members/{VIEWER}/posting",
                         {"can_post_social": True}, email=ED)
        check("admin toggles member posting",
              code == 200 and body.get("can_post_social") is True, f"{code} {body}")
        code, body = req("PATCH", f"/api/workspaces/{ws_id}/members/{VIEWER}/posting",
                         {"can_post_social": False}, email=VIEWER)
        check("viewer cannot toggle posting (403)",
              code == 403, f"{code} {body}")
        reset_limits()

        # --- rename / transfer / leave
        code, body = req("PATCH", f"/api/workspaces/{ws_id}", {"name": "Acme 2"}, email=VIEWER)
        check("viewer cannot rename (403)", code == 403, f"{code} {body}")
        code, body = req("PATCH", f"/api/workspaces/{ws_id}", {"name": "Acme 2"}, email=ED)
        check("admin renames", code == 200 and body.get("name") == "Acme 2",
              f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/transfer",
                         {"new_owner_email": VIEWER}, email=OWNER)
        check("transfer to non-admin is 409 NEW_OWNER_NOT_ADMIN",
              code == 409 and "NEW_OWNER_NOT_ADMIN" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("PATCH", f"/api/workspaces/{ws_id}/members/{VIEWER}/role",
                         {"role": "admin"}, email=OWNER)
        check("owner promotes viewer to admin first", code == 200, f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/transfer",
                         {"new_owner_email": VIEWER}, email=OWNER)
        check("transfer to admin succeeds, old owner becomes admin",
              code == 200 and body.get("owner_email") == VIEWER, f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}", email=OWNER)
        old_owner = next((m for m in body.get("members", []) if m.get("email") == OWNER), {})
        check("old owner is now admin", old_owner.get("role") == "admin", str(old_owner))
        code, body = req("POST", f"/api/workspaces/{ws_id}/leave", {}, email=VIEWER)
        check("new owner cannot leave (409 OWNER_MUST_TRANSFER)",
              code == 409 and "OWNER_MUST_TRANSFER" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/leave", {}, email=ED)
        check("admin member leaves", code == 200, f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}", email=ED)
        check("leaver is now a non-member (404)", code == 404, f"{code} {body}")
        reset_limits()

        # --- summary: usage null for editors, present for owner/admin
        code, summ = req("GET", f"/api/workspaces/{ws_id}/summary", email=OWNER)
        check("summary for owner has usage + members + pending_invites",
              code == 200 and summ.get("usage") is not None
              and "weekly" in summ["usage"] and summ.get("pending_invites") == 0
              and len(summ.get("members", [])) == 2, f"{code} {summ}")
        code, summ2 = req("GET", f"/api/workspaces/{ws_id}/summary", email=VIEWER)
        check("summary for admin has usage (admin role)",
              code == 200 and summ2.get("usage") is not None, f"{code} {summ2}")
        reset_limits()

        # --- member removal (owner is now VIEWER after the transfer)
        code, body = req("DELETE", f"/api/workspaces/{ws_id}/members/{VIEWER}", email=OWNER)
        check("admin cannot remove the owner (409 CANNOT_REMOVE_OWNER)",
              code == 409 and "CANNOT_REMOVE_OWNER" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("DELETE", f"/api/workspaces/{ws_id}/members/{VIEWER}", email=VIEWER)
        check("cannot remove self (403)", code == 403, f"{code} {body}")
        code, body = req("DELETE", f"/api/workspaces/{ws_id}/members/{OWNER}", email=OWNER)
        check("cannot remove self as admin either (403)",
              code == 403, f"{code} {body}")
        code, body = req("DELETE", f"/api/workspaces/{ws_id}/members/{ED}", email=OWNER)
        check("removing a non-member is 404", code == 404, f"{code} {body}")
        reset_limits()

        # --- delete: confirm + personal guard + project removal
        code, proj = req("POST", "/api/projects",
                         {"name": "Team video", "workspace_id": ws_id}, email=VIEWER)
        check("project created inside the workspace",
              code == 201 and proj.get("workspace_id") == ws_id, f"{code} {proj}")
        proj_id = proj.get("id")
        code, body = req("DELETE", f"/api/workspaces/{ws_id}", {}, email=OWNER)
        check("non-owner cannot delete (403)", code == 403, f"{code} {body}")
        code, body = req("DELETE", f"/api/workspaces/{ws_id}", {}, email=VIEWER)
        check("delete without confirm is 422", code == 422, f"{code} {body}")
        code, body = req("DELETE", f"/api/workspaces/{ws_id}", {"confirm": True}, email=VIEWER)
        check("delete as new owner works",
              code == 200 and "cannot be undone" in str(body.get("detail", "")).lower(),
              f"{code} {body}")
        code, body = req("GET", f"/api/projects/{proj_id}", email=OWNER)
        check("workspace project is gone after delete (404)",
              code == 404, f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}", email=OWNER)
        check("deleted workspace is 404", code == 404, f"{code} {body}")
        reset_limits()

        # --- (c) GAP1: clip routes enforce workspace roles (spec §2);
        #     GAP2: renders apply the workspace kit / personal kit (§5.6)
        print("== (c) clip-route roles + brand-kit threading ==")
        code, ws2 = req("POST", "/api/workspaces", {"name": "Clips Team"}, email=OWNER)
        check("gap workspace created", code == 201, f"{code} {ws2}")
        ws2_id = ws2.get("id")
        code, body = invite_and_accept(ws2_id, ED, "editor")
        check("gap editor joins ws2", code == 200, f"{code} {body}")
        code, body = invite_and_accept(ws2_id, VIEWER2, "viewer")
        check("gap viewer joins ws2", code == 200, f"{code} {body}")
        reset_limits()

        src = make_video(tmp / "gap_src.mp4", 12.0)
        code, up = upload_video(src, ED, workspace_id=ws2_id)
        check("gap workspace upload 202", code == 202, f"{code} {up}")
        pid2 = (up.get("project") or {}).get("id")
        proj2 = wait_project_ready(pid2, ED)
        check("gap workspace project ready",
              bool(proj2.get("status") == "ready"), str(proj2)[:300])
        check("gap uploaded project is in ws2",
              proj2.get("workspace_id") == ws2_id, str(proj2)[:300])
        seed_clip(tmp, pid2, "clip_gap1")
        reset_limits()

        # Viewer: every mutating clip route is 403.
        clip = "clip_gap1"
        _viewer_edits = [
            ("trim", "POST", f"/api/clips/{clip}/trim", {"start": 2, "end": 8}),
            ("restyle", "POST", f"/api/clips/{clip}/restyle", {"style": {}}),
            ("caption-lines save", "PUT", f"/api/clips/{clip}/caption-lines",
             {"lines": [{"start": 0, "end": 2, "text": "viewer wrote this", "words": []}]}),
            ("clean preview", "POST", f"/api/clips/{clip}/clean/preview",
             {"remove_silence": True, "remove_fillers": False, "strength": "normal"}),
            ("clean", "POST", f"/api/clips/{clip}/clean",
             {"remove_silence": True, "remove_fillers": False, "strength": "normal"}),
            ("clean undo", "POST", f"/api/clips/{clip}/clean/undo", None),
            ("reframe save", "POST", f"/api/clips/{clip}/reframe", {"mode": "center"}),
            ("reframe analyze", "POST", f"/api/clips/{clip}/reframe/analyze", None),
            ("reframe preview", "POST", f"/api/clips/{clip}/reframe/preview", None),
            ("reframe render", "POST", f"/api/clips/{clip}/reframe/render", None),
            ("translate", "POST", f"/api/clips/{clip}/translate", {"target_language": "hi"}),
            ("translation lines", "POST", f"/api/clips/{clip}/translations/hi/lines",
             {"lines": [{"start": 0, "end": 2, "text": "viewer wrote this", "words": []}]}),
            ("translation render", "POST", f"/api/clips/{clip}/translations/hi/render", None),
            ("broll enable", "POST", f"/api/clips/{clip}/broll/enable", {"enabled": True}),
            ("broll suggest", "POST", f"/api/clips/{clip}/broll/suggest", None),
            ("broll render", "POST", f"/api/clips/{clip}/broll/render", None),
        ]
        for _name, _method, _path, _payload in _viewer_edits:
            code, body = req(_method, _path, _payload, email=VIEWER2)
            check(f"viewer cannot {_name} (403)", code == 403, f"{code} {body}")
        # Viewer: reads are 200; a missing translation is an honest 404, not 403.
        for _name, _path in [
            ("reframe", f"/api/clips/{clip}/reframe"),
            ("translations", f"/api/clips/{clip}/translations"),
            ("broll", f"/api/clips/{clip}/broll"),
            ("caption-lines", f"/api/clips/{clip}/caption-lines"),
            ("publish-jobs", f"/api/clips/{clip}/publish-jobs"),
        ]:
            code, body = req("GET", _path, email=VIEWER2)
            check(f"viewer can read {_name} (200)", code == 200, f"{code} {body}")
        code, body = req("GET", f"/api/clips/{clip}/translations/hi/srt", email=VIEWER2)
        check("viewer translation SRT is 404 (no translation), not 403",
              code == 404, f"{code} {body}")
        code, body = req("POST", f"/api/clips/{clip}/trim",
                         {"start": 2, "end": 8}, email=OUTSIDER)
        check("outsider trim is 404", code == 404, f"{code} {body}")
        code, body = req("GET", f"/api/clips/{clip}/reframe", email=OUTSIDER)
        check("outsider reframe read is 404", code == 404, f"{code} {body}")
        # No side effect from any viewer call: clip + caption lines
        # unchanged, and no trim job was queued.
        code, clips_body = req("GET", f"/api/projects/{pid2}/clips", email=OWNER)
        _got = (clips_body.get("clips") or [{}])[0]
        check("viewer calls left the clip untouched",
              _got.get("id") == clip and float(_got.get("start")) == 0
              and float(_got.get("end")) == 12, f"{code} {clips_body}")
        code, lines_body = req("GET", f"/api/clips/{clip}/caption-lines", email=OWNER)
        check("viewer caption-lines PUT saved nothing",
              code == 200 and lines_body.get("lines") == [], f"{code} {lines_body}")
        code, jobs = req("GET", "/api/jobs?limit=50", email=OWNER)
        check("viewer calls queued no trim job",
              code == 200 and not any(isinstance(j, dict) and j.get("kind") == "trim"
                                      for j in jobs),
              f"{code} {str(jobs)[:300]}")
        reset_limits()

        # Editor passes the gate: reframe save works.
        code, body = req("POST", f"/api/clips/{clip}/reframe",
                         {"mode": "center"}, email=ED)
        check("editor can save reframe (200)", code == 200, f"{code} {body}")
        reset_limits()

        # GAP2: give the workspace a 2s intro; the owner's personal
        # kit stays empty. A workspace trim must come back 6s + 2s,
        # a personal trim just 6s.
        intro = make_video(tmp / "gap_intro.mp4", 2.0)
        _ws_key = "ws_" + hashlib.sha256(ws2_id.encode()).hexdigest()[:16]
        _ws_dir = tmp / "brandkit" / _ws_key
        _ws_dir.mkdir(parents=True, exist_ok=True)
        _intro_path = _ws_dir / "intro.mp4"
        shutil.copyfile(intro, _intro_path)
        _store_path = tmp / "brandkit.json"
        _store = {"users": {}, "workspaces": {}}
        if _store_path.exists():
            try:
                _store = json.loads(_store_path.read_text())
            except ValueError:
                _store = {"users": {}, "workspaces": {}}
        _store.setdefault("workspaces", {})[ws2_id] = {
            "colours": {"primary": "#FFFFFF", "secondary": "#000000",
                        "caption_highlight": "#FFFF00"},
            "logos": [], "fonts": [], "templates": [],
            "default_template_id": None,
            "intro": {"path": str(_intro_path), "duration_sec": 2.0},
            "outro": None}
        _store_path.write_text(json.dumps(_store))
        code, tr = req("POST", f"/api/clips/{clip}/trim",
                       {"start": 2, "end": 8}, email=ED)
        check("workspace trim queues (202)", code == 202, f"{code} {tr}")
        _st = wait_job((tr.get("job") or {}).get("id") or "")
        check("workspace trim job done", _st.get("status") == "done",
              json.dumps(_st)[:300])
        _ws_dur = ffprobe_duration(tmp / "clips" / pid2 / "clip_gap1.mp4")
        check("workspace trim carries the workspace intro (6s trim + 2s intro)",
              7.4 <= _ws_dur <= 8.6, f"duration={_ws_dur}")
        reset_limits()

        code, up3 = upload_video(src, OWNER)
        check("personal upload 202", code == 202, f"{code} {up3}")
        pid3 = (up3.get("project") or {}).get("id")
        proj3 = wait_project_ready(pid3, OWNER)
        check("personal project ready",
              bool(proj3.get("status") == "ready"), str(proj3)[:300])
        check("personal project has no workspace",
              proj3.get("workspace_id") in (None, ""), str(proj3)[:300])
        seed_clip(tmp, pid3, "clip_gap1p")
        code, tr3 = req("POST", "/api/clips/clip_gap1p/trim",
                        {"start": 2, "end": 8}, email=OWNER)
        check("personal trim queues (202)", code == 202, f"{code} {tr3}")
        _st3 = wait_job((tr3.get("job") or {}).get("id") or "")
        check("personal trim job done", _st3.get("status") == "done",
              json.dumps(_st3)[:300])
        _p_dur = ffprobe_duration(tmp / "clips" / pid3 / "clip_gap1p.mp4")
        check("personal trim has no intro (6s trim only)",
              5.4 <= _p_dur <= 6.6, f"duration={_p_dur}")
        check("workspace render is ~2s longer than the personal render",
              abs((_ws_dur - _p_dur) - 2.0) <= 0.6, f"ws={_ws_dur} personal={_p_dur}")
        reset_limits()

        # --- personal workspace: cannot invite / delete / transfer
        from app import workspaces as w  # noqa: E402

        personal = w.get_or_create_personal_workspace(OWNER)
        pid = personal["id"]
        code, body = req("GET", f"/api/workspaces/{pid}", email=OWNER)
        check("personal workspace exists, kind personal",
              code == 200 and body.get("kind") == "personal", f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{pid}/invites",
                         {"email": "x@test.com", "role": "editor"}, email=OWNER)
        check("invite into personal workspace is 422 PERSONAL_WORKSPACE",
              code == 422 and "PERSONAL_WORKSPACE" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("DELETE", f"/api/workspaces/{pid}", {"confirm": True}, email=OWNER)
        check("personal workspace cannot be deleted (409)",
              code == 409 and "PERSONAL_WORKSPACE_DELETE" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{pid}/transfer",
                         {"new_owner_email": ED}, email=OWNER)
        check("personal workspace cannot transfer (409)",
              code == 409, f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{pid}/leave", {}, email=OWNER)
        check("cannot leave personal workspace (409 LAST_MEMBER)",
              code == 409, f"{code} {body}")
        code, body = req("GET", "/api/workspaces", email=OWNER)
        ws_list = body.get("workspaces", [])
        check("list is personal-first",
              code == 200 and ws_list and ws_list[0].get("kind") == "personal",
              f"{code} {body}")
    finally:
        stop_server(proc)

    print(f"\n{passed} passed, {failed} failed")
    if failures:
        print("failures:", failures)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
