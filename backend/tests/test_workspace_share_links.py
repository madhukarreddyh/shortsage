"""Phase 7 team-workspaces tests: share links — create/list/revoke,
public view, signed media URLs, expiry (spec §7, §10).

Own uvicorn on :8174 (ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR pointed at a temp dir — nothing here touches
the live backend/data/ files or the live dev servers).

Clips are seeded by writing clips/<project_id>.json + a small mp4
(+ srt) under SHORTSAGE_DATA_DIR, the way a finished render leaves
them. The share view mints signed media URLs (60-min TTL) for
rendered clips only — never the source video.

Run: python3 tests/test_workspace_share_links.py   (from backend/)
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8174
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

OWNER = "share-owner@test.com"
ED = "share-editor@test.com"
VIEWER = "share-viewer@test.com"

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


def req(method, path, body=None, email=None, headers=None, raw_url=None):
    url = raw_url or (BASE + path)
    r = urllib.request.Request(url, method=method)
    if body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    if email:
        r.add_header("X-User-Email", email)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            ctype = resp.headers.get("Content-Type", "")
            data = resp.read()
            if "application/json" in ctype:
                return resp.status, json.loads(data)
            return resp.status, {"bytes": len(data), "content_type": ctype}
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


def make_video(path: Path, seconds: int = 5) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=320x240:rate=10",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
         "-c:a", "aac", "-shortest", str(path)],
        check=True, timeout=300)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-ws-share-"))
    env = dict(os.environ, ADMIN_TOKEN="test123", PYTHONUNBUFFERED="1")
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        env[var] = ""
    for var in DATA_DIR_VARS:
        env[var] = str(tmp)
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmp / "uploads")
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    env["APP_URL"] = BASE
    os.environ.update({k: v for k, v in env.items()
                       if k.startswith("SHORTSAGE_") or k == "ADMIN_TOKEN"
                       or k.startswith("SUPABASE_") or k == "APP_URL"})

    from app import admin_auth as aa  # noqa: E402
    from app import auth_methods as auth_methods_mod  # noqa: E402
    from app import subscriptions as subs  # noqa: E402
    from app import workspaces as w  # noqa: E402

    aa.set_admin_credential(ADMIN_EMAIL, ADMIN_PASSWORD)
    auth_methods_mod.update_methods(email_verification_enabled=False)
    subs.set_plan(OWNER, "studio-pro")

    kill_stale_server(PORT)
    proc = subprocess.Popen(
        [str(BACKEND / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=BACKEND, env=env, stdout=open(tmp / "uvicorn.log", "w", encoding="utf-8"),
        stderr=subprocess.STDOUT, text=True)
    try:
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
            print("FAIL: could not start test server")
            return 1

        ws = w.create_workspace("Share Team", OWNER)
        ws_id = ws["id"]
        for email, role in ((ED, "editor"), (VIEWER, "viewer")):
            _p, raw = w.create_invite(ws_id, email, role, False, OWNER)
            code, body = req("POST", "/api/workspaces/invites/accept",
                             {"token": raw}, email=email)
            assert code == 200, (email, body)

        # Seed a workspace project with one finished clip (created
        # over HTTP: projects live in the server's in-memory dict).
        code, proj = req("POST", "/api/projects",
                         {"name": "Shared Video", "workspace_id": ws_id}, email=OWNER)
        assert code == 201, (code, proj)
        proj_id = proj["id"]
        clips_dir = tmp / "clips" / proj_id
        clips_dir.mkdir(parents=True, exist_ok=True)
        make_video(clips_dir / "clip1.mp4", 5)
        (clips_dir / "clip1.srt").write_text(
            "1\n00:00:00,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
        (tmp / "clips" / f"{proj_id}.json").write_text(json.dumps({
            "project_id": proj_id,
            "clips": [{"id": "clip1", "title": "First clip", "status": "done",
                       "duration_sec": 5, "created_at": 1700000000}]}),
            encoding="utf-8")

        # --- (a) create + list
        print("== (a) share-link create/list ==")
        code, body = req("POST", f"/api/workspaces/{ws_id}/projects/{proj_id}/share-links",
                         {"expires_in_days": 7}, email=OWNER)
        check("create share link 201 with a public URL, no token in the record",
              code == 201 and body.get("url", "").startswith(f"{BASE}/share/")
              and "token" not in json.dumps(body.get("share_link", {}))
              and body.get("share_link", {}).get("project_id") == proj_id,
              f"{code} {body}")
        link_id = body.get("share_link", {}).get("id")
        raw_token = body["url"].rsplit("/share/", 1)[1]
        check("raw share token is never stored in plaintext",
              raw_token not in (tmp / "workspace_share_links.json").read_text(),
              "token leaked into the store file")
        code, body = req("POST", f"/api/workspaces/{ws_id}/projects/{proj_id}/share-links",
                         {"expires_in_days": 31}, email=OWNER)
        check("expiry over 30 days is 422 SHARE_EXPIRY_TOO_LONG",
              code == 422 and "SHARE_EXPIRY_TOO_LONG" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/projects/{proj_id}/share-links",
                         {"expires_in_days": 0}, email=OWNER)
        check("expiry under 1 day is 422", code == 422, f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/projects/{proj_id}/share-links",
                         {"expires_in_days": 7}, email=VIEWER)
        check("viewer cannot create a share link (403)",
              code == 403, f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/projects/nope/share-links",
                         {"expires_in_days": 7}, email=OWNER)
        check("project not in workspace is 404", code == 404, f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}/projects/{proj_id}/share-links",
                         email=VIEWER)
        check("any member can list share links (viewer 200, no tokens)",
              code == 200 and len(body.get("share_links", [])) == 1
              and "token" not in json.dumps(body), f"{code} {body}")
        reset_limits()

        # --- (b) public view
        print("== (b) public share view ==")
        code, view = req("GET", f"/api/share/{raw_token}")
        check("public share view 200, no auth needed",
              code == 200 and view.get("project", {}).get("name") == "Shared Video",
              f"{code} {view}")
        clips = view.get("clips", [])
        check("view lists the rendered clip with signed media URLs",
              len(clips) == 1 and clips[0].get("id") == "clip1"
              and "/api/media/signed/" in str(clips[0].get("video_url", ""))
              and "/api/media/signed/" in str(clips[0].get("srt_url", "")),
              f"{code} {view}")
        check("view leaks nothing else (no members, no usage, no workspace name, no source)",
              "members" not in view and "usage" not in view
              and "workspace" not in json.dumps(view).lower()
              and "storage_key" not in json.dumps(view)
              and "transcript" not in json.dumps(view).lower(), str(view))
        video_url = clips[0]["video_url"]
        code, media = req("GET", "", raw_url=video_url)
        check("signed video URL serves the clip file",
              code == 200 and media.get("content_type", "").startswith("video/")
              and media.get("bytes", 0) > 1000, f"{code} {media}")
        code, view2 = req("GET", f"/api/share/{raw_token}")
        code, body = req("GET", f"/api/workspaces/{ws_id}/projects/{proj_id}/share-links",
                         email=OWNER)
        shown = next((l for l in body.get("share_links", []) if l.get("id") == link_id), {})
        check("view_count increments (2 views)",
              shown.get("view_count") == 2, str(shown))
        code, body = req("GET", "/api/share/no-such-token")
        check("unknown token is 404", code == 404, f"{code} {body}")
        reset_limits()

        # --- (c) expiry (store edit) + revoke kills minted URLs
        print("== (c) expiry and revoke ==")
        _pub, raw2 = w.create_share_link(ws_id, proj_id, OWNER, 7)
        store = json.loads((tmp / "workspace_share_links.json").read_text())
        for lk in store["links"]:
            if lk["id"] == _pub["id"]:
                lk["expires_at"] = "2020-01-01T00:00:00+00:00"
        (tmp / "workspace_share_links.json").write_text(json.dumps(store))
        code, body = req("GET", f"/api/share/{raw2}")
        check("expired link is 404 (same as unknown)",
              code == 404, f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/share-links/{link_id}/revoke",
                         {}, email=ED)
        check("editor cannot revoke a share link (403, Owner/Admin only)",
              code == 403, f"{code} {body}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/share-links/{link_id}/revoke",
                         {}, email=OWNER)
        check("owner revokes the share link",
              code == 200, f"{code} {body}")
        code, body = req("GET", f"/api/share/{raw_token}")
        check("revoked link is 404", code == 404, f"{code} {body}")
        code, media = req("GET", "", raw_url=video_url)
        check("minted media URL dies on revoke (404)",
              code == 404, f"{code} {media}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/share-links/{link_id}/revoke",
                         {}, email=OWNER)
        check("double revoke is 409", code == 409, f"{code} {body}")
        reset_limits()
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            pass

    print(f"\n{passed} passed, {failed} failed")
    if failures:
        print("failures:", failures)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
