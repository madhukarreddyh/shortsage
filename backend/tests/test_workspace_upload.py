"""Workspace upload tests: a video lands in a team workspace only
through the workspace_id form field, with the OWNER's plan and the
workspace storage quota (spec §3.1, §4, §5.6).

The UI gap this covers: the dashboard upload form never sent
workspace_id, so every upload landed personal even with a team
workspace active. The backend already accepts workspace_id on
POST /api/upload — these checks pin that behaviour down:
  - editor upload with workspace_id -> 202, project in the workspace,
    recorded on the OWNER's plan (not the editor's),
  - the uploaded bytes count toward the workspace storage quota,
    not the editor's personal quota,
  - upload without workspace_id -> the caller's personal workspace,
    on their own plan,
  - viewer upload into a workspace -> 403, outsider -> 404,
    unknown workspace -> 404.

Own uvicorn on :8179 (ADMIN_TOKEN=test123, SHORTSAGE_*_DATA_DIR
pointed at a temp dir — nothing here touches the live backend/data/
files or the live dev servers).

Run: python3 tests/test_workspace_upload.py   (from backend/)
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

PORT = 8179
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "AdminPass!2026"

OWNER = "wsup-owner@test.com"
ED = "wsup-editor@test.com"
VIEWER = "wsup-viewer@test.com"
OUTSIDER = "wsup-outsider@test.com"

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
            cookie = resp.headers.get("Set-Cookie", "")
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
    """A tiny real MP4 (colour video + tone audio)."""
    cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i",
           f"color=c=0x224488:s={w}x{h}:d={seconds}",
           "-f", "lavfi", "-i", f"sine=frequency=440:d={seconds}",
           "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-shortest", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"ffmpeg fixture failed: {r.stderr[-300:]}"
    return path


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


def storage_used_bytes(usage):
    return ((usage or {}).get("storage") or {}).get("used_bytes", 0)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-ws-upload-"))
    env = build_env(tmp)
    os.environ.update({k: v for k, v in env.items()
                       if k.startswith("SHORTSAGE_") or k == "ADMIN_TOKEN"
                       or k.startswith("SUPABASE_") or k == "APP_URL"})

    from app import admin_auth as aa  # noqa: E402
    from app import auth_methods as auth_methods_mod  # noqa: E402
    from app import subscriptions as subs  # noqa: E402

    aa.set_admin_credential(ADMIN_EMAIL, ADMIN_PASSWORD)
    auth_methods_mod.update_methods(email_verification_enabled=False)
    # Owner on Studio Pro, everyone else on the Free plan — so the
    # owner's-plan rule is observable in the recorded plan slug.
    subs.set_plan(OWNER, "studio-pro")
    subs.set_plan(ED, "starter")
    subs.set_plan(VIEWER, "starter")
    subs.set_plan(OUTSIDER, "starter")

    proc = start_server(tmp)
    try:
        print("== workspace upload: setup ==")
        code, ws = req("POST", "/api/workspaces", {"name": "Upload Team"}, email=OWNER)
        check("create team workspace 201", code == 201 and bool(ws.get("id")),
              f"{code} {ws}")
        ws_id = ws.get("id")
        code, body = invite_and_accept(ws_id, ED, "editor")
        check("editor accepts invite", code == 200, f"{code} {body}")
        code, body = invite_and_accept(ws_id, VIEWER, "viewer")
        check("viewer accepts invite", code == 200, f"{code} {body}")
        # NOTE: the app's lazy personal-workspace provision
        # (workspaces.get_or_create_personal_workspace) currently has
        # no callers — production relies on the §8.2 migration, which
        # creates one per user. In this fresh env there is none yet,
        # so provision it here the way migration would, so the
        # personal-landing checks below test the real behaviour.
        from app import workspaces as wmod  # noqa: E402
        wmod.get_or_create_personal_workspace(ED)
        code, body = req("GET", "/api/workspaces", email=ED)
        ed_personal = next((w for w in body.get("workspaces", [])
                            if w.get("kind") == "personal"), {})
        check("editor has a personal workspace",
              bool(ed_personal.get("id")), str(body)[:300])
        ed_personal_id = ed_personal.get("id")
        reset_limits()

        src = make_video(tmp / "up_src.mp4", 12.0)
        file_size = src.stat().st_size
        check("fixture video exists", file_size > 0, str(file_size))

        print("== editor upload WITH workspace_id ==")
        code, ws_usage_before = req("GET", f"/api/usage?workspace_id={ws_id}", email=OWNER)
        check("workspace usage readable as owner",
              code == 200 and "storage" in (ws_usage_before or {}), f"{code} {ws_usage_before}")
        ws_before = storage_used_bytes(ws_usage_before)
        code, up = upload_video(src, ED, workspace_id=ws_id)
        check("editor upload into workspace 202", code == 202, f"{code} {up}")
        pid = (up.get("project") or {}).get("id")
        proj = wait_project_ready(pid, ED)
        check("workspace project ready",
              bool(proj.get("status") == "ready"), str(proj)[:300])
        check("uploaded project is in the workspace",
              proj.get("workspace_id") == ws_id, str(proj)[:300])
        check("workspace project is on the OWNER's plan (studio-pro)",
              proj.get("plan_slug") == "studio-pro",
              f"plan_slug={proj.get('plan_slug')}")
        code, ws_usage_after = req("GET", f"/api/usage?workspace_id={ws_id}", email=OWNER)
        ws_after = storage_used_bytes(ws_usage_after)
        check("workspace storage grew by at least the file size",
              ws_after >= ws_before + file_size,
              f"before={ws_before} after={ws_after} file={file_size}")
        check("workspace storage limit is the OWNER's plan (Studio Pro 50 GB)",
              ((ws_usage_after or {}).get("storage") or {}).get("limit_bytes")
              == 50 * 1024 ** 3,
              str((ws_usage_after or {}).get("storage")))
        code, ed_usage_after = req("GET", "/api/usage", email=ED)
        check("editor personal storage limit is the editor's own plan (Free 2 GB)",
              ((ed_usage_after or {}).get("storage") or {}).get("limit_bytes")
              == 2 * 1024 ** 3,
              str((ed_usage_after or {}).get("storage")))
        reset_limits()

        print("== editor upload WITHOUT workspace_id ==")
        code, up2 = upload_video(src, ED)
        check("editor upload without workspace_id 202", code == 202, f"{code} {up2}")
        pid2 = (up2.get("project") or {}).get("id")
        proj2 = wait_project_ready(pid2, ED)
        check("personal project ready",
              bool(proj2.get("status") == "ready"), str(proj2)[:300])
        check("upload without workspace_id lands in personal workspace",
              proj2.get("workspace_id") == ed_personal_id,
              f"workspace_id={proj2.get('workspace_id')} personal={ed_personal_id}")
        check("personal project is on the editor's own plan (starter)",
              proj2.get("plan_slug") == "starter",
              f"plan_slug={proj2.get('plan_slug')}")
        reset_limits()

        print("== refused uploads ==")
        code, body = upload_video(src, VIEWER, workspace_id=ws_id)
        check("viewer upload into workspace is 403",
              code == 403, f"{code} {body}")
        code, body = upload_video(src, OUTSIDER, workspace_id=ws_id)
        check("outsider upload into workspace is 404 (never confirm the room)",
              code == 404, f"{code} {body}")
        code, body = upload_video(src, ED, workspace_id="ws_doesnotexist")
        check("upload into unknown workspace is 404",
              code == 404, f"{code} {body}")
        reset_limits()

        print("== owner upload WITH workspace_id ==")
        code, up3 = upload_video(src, OWNER, workspace_id=ws_id)
        check("owner upload into workspace 202", code == 202, f"{code} {up3}")
        pid3 = (up3.get("project") or {}).get("id")
        proj3 = wait_project_ready(pid3, OWNER)
        check("owner workspace project is in the workspace",
              proj3.get("workspace_id") == ws_id, str(proj3)[:300])
        reset_limits()

        print("== workspace delete removes projects + files (spec §5.4) ==")
        code, ws2 = req("POST", "/api/workspaces", {"name": "Delete Test Team"}, email=OWNER)
        check("create delete-test workspace 201", code == 201 and bool(ws2.get("id")),
              f"{code} {ws2}")
        ws2_id = ws2.get("id")
        code, body = invite_and_accept(ws2_id, ED, "editor")
        check("editor accepts invite to delete-test workspace", code == 200, f"{code} {body}")
        reset_limits()
        del_pids = []
        del_files = []
        for i in (1, 2):
            code, up = upload_video(src, ED, workspace_id=ws2_id)
            check(f"delete-test upload {i} into workspace 202", code == 202, f"{code} {up}")
            pid = (up.get("project") or {}).get("id")
            proj = wait_project_ready(pid, ED)
            check(f"delete-test project {i} ready in the workspace",
                  proj.get("status") == "ready" and proj.get("workspace_id") == ws2_id,
                  str(proj)[:300])
            del_pids.append(pid)
            # The source file lives under the test uploads root.
            key = proj.get("storage_key") or f"projects/{pid}/source.mp4"
            del_files.append(tmp / "uploads" / key)
        check("both delete-test source files exist on disk",
              all(p.is_file() for p in del_files), str(del_files))
        code, ws_usage_before = req("GET", f"/api/usage?workspace_id={ws2_id}", email=OWNER)
        check("workspace storage is in use before delete",
              storage_used_bytes(ws_usage_before) >= 2 * file_size,
              str(ws_usage_before))
        reset_limits()
        # Guards first: non-owner cannot delete, confirm is required.
        code, body = req("DELETE", f"/api/workspaces/{ws2_id}", {"confirm": True}, email=ED)
        check("non-owner cannot delete the workspace (403)", code == 403, f"{code} {body}")
        code, body = req("DELETE", f"/api/workspaces/{ws2_id}", {}, email=OWNER)
        check("delete without confirm is 422", code == 422, f"{code} {body}")
        code, body = req("DELETE", f"/api/workspaces/{ws2_id}", {"confirm": True}, email=OWNER)
        check("owner delete with confirm is 200 and names the 2 projects",
              code == 200 and "2 projects" in str(body.get("detail", "")),
              f"{code} {body}")
        # The projects are really gone — not just hidden by the access
        # check: their source files are gone from disk, and the audit
        # line records the real count (read from the file, not the
        # response text).
        check("both source files are gone from disk after delete",
              all(not p.exists() for p in del_files), str(del_files))
        for pid in del_pids:
            code, body = req("GET", f"/api/projects/{pid}", email=OWNER)
            check(f"deleted workspace project {pid[:8]} is 404", code == 404, f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws2_id}", email=OWNER)
        check("deleted workspace is 404", code == 404, f"{code} {body}")
        code, body = req("GET", f"/api/projects?workspace_id={ws2_id}", email=OWNER)
        check("deleted workspace project list is 404", code == 404, f"{code} {body}")
        audit = (tmp / "workspaces_audit.log").read_text(encoding="utf-8")
        del_lines = [ln for ln in audit.splitlines()
                     if "\"workspace_deleted\"" in ln and ws2_id in ln]
        check("audit line records the real count (2 projects removed)",
              bool(del_lines) and "2 projects removed" in del_lines[-1], str(del_lines[-1:]))
        reset_limits()

        print("== workspace delete of an empty workspace ==")
        code, ws3 = req("POST", "/api/workspaces", {"name": "Empty Team"}, email=OWNER)
        check("create empty workspace 201", code == 201 and bool(ws3.get("id")),
              f"{code} {ws3}")
        ws3_id = ws3.get("id")
        code, body = req("DELETE", f"/api/workspaces/{ws3_id}", {"confirm": True}, email=OWNER)
        check("empty workspace delete is 200 and says it had no projects",
              code == 200 and "no projects" in str(body.get("detail", "")).lower(),
              f"{code} {body}")
        audit = (tmp / "workspaces_audit.log").read_text(encoding="utf-8")
        del_lines = [ln for ln in audit.splitlines()
                     if "\"workspace_deleted\"" in ln and ws3_id in ln]
        check("audit line records 0 projects removed for the empty workspace",
              bool(del_lines) and "0 projects removed" in del_lines[-1], str(del_lines[-1:]))
        reset_limits()

        print("== personal workspace cannot be deleted ==")
        code, body = req("DELETE", f"/api/workspaces/{ed_personal_id}", {"confirm": True}, email=ED)
        check("personal workspace cannot be deleted (409)",
              code == 409 and "PERSONAL_WORKSPACE_DELETE" in str(body.get("detail", "")),
              f"{code} {body}")
        reset_limits()
    finally:
        stop_server(proc)

    print(f"\nWorkspace upload tests: {passed} passed, {failed} failed")
    if failures:
        print("Failures:", failures)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
