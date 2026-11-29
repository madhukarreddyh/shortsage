"""Phase 7 §11.5 workspace publish tests: the OAuth callback wiring
and the publish execution path for team workspaces.

Covers:
- Workspace connections routes: list, per-provider auth-url,
  YouTube / TikTok / Meta exchange, Meta select-page, disconnect,
  TikTok creator-info — role gates (Owner/Admin only for connect /
  disconnect; any member may read), non-member 404, unknown
  provider 422, honest failures (fake code -> 422, wrong Meta
  state -> 422, no pending token -> 422).
- Exchange success (in-process, provider HTTP helpers stubbed):
  the exchanged tokens land in the WORKSPACE record only
  (connections/ws_<sha256(workspace_id)>.json), encrypted at rest,
  with shared_by + account name; the member's personal record is
  never created or touched.
- Publish job creation (HTTP, live workspace clip): a workspace
  clip publishes only through the WORKSPACE connection, only by an
  Editor+ member with can_post_social, on the OWNER's plan; the job
  records the acting member, the workspace id and the workspace
  account name. Viewer / no-posting / outsider are refused.
  Personal-vs-workspace isolation: a member's personal connection
  is NEVER used for a workspace clip (workspace disconnected +
  personal connected -> 501 naming the workspace).
- Budgets keyed by workspace (§5.6 / §11.5): the central daily
  budget counts the workspace's own posts, and one workspace cannot
  spend another's budget.
- Worker execution (in-process, platform uploaders stubbed): a
  workspace job uploads through the workspace uploader for every
  platform — never the member's personal account — and the old
  "still being wired up" failure is gone. Quota use is tallied
  under the workspace's own key as well as the app-wide key.
- Delete cleanup: deleting the workspace deletes its connection
  file (tokens do not linger).

SAFETY: this suite NEVER posts a real video. The live publish
checks use fake tokens, and the worker checks stub the platform
uploaders — no HTTP call to YouTube / Meta / TikTok ever leaves
the machine with a real upload. A real post happens only when a
user presses Publish in the app with a real account chosen.

Own uvicorn on :8177 (ADMIN_TOKEN=<redacted> SHORTSAGE_*_DATA_DIR
pointed at a temp dir — nothing here touches the live
backend/data/ files or the live dev servers).

Run: python3 tests/test_workspace_publish.py   (from backend/)
"""
import hashlib
import json
import os
import secrets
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

PORT = 8177
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

OWNER = "ws-owner-pub@test.com"
ED = "ws-editor-pub@test.com"
ED_NOPOST = "ws-editor-nopost@test.com"
VIEWER = "ws-viewer-pub@test.com"
OUTSIDER = "ws-outsider-pub@test.com"

FAKE_YT_REFRESH = "ws-pub-fake-yt-refresh-abc123"
FAKE_YT_ACCESS = "ws-pub-fake-yt-access-abc123"
FAKE_IG_TOKEN = "ws-pub-fake-ig-token-abc123"
FAKE_FB_TOKEN = "ws-pub-fake-fb-token-abc123"
FAKE_FB_PAGE_TOKEN = "ws-pub-fake-fb-page-token-abc123"
FAKE_TT_REFRESH = "ws-pub-fake-tt-refresh-abc123"
FAKE_TT_ACCESS = "ws-pub-fake-tt-access-abc123"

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


def req_file(path, fields, filename, filepath, user=None):
    boundary = "----shortsage-test-" + secrets.token_hex(8)
    data = Path(filepath).read_bytes()
    parts = []
    for k, v in fields.items():
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n"
                     f"{v}\r\n".encode())
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                 f"filename=\"{filename}\"\r\nContent-Type: video/mp4\r\n\r\n".encode()
                 + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)
    r = urllib.request.Request(BASE + path, data=body, method="POST")
    r.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    if user:
        r.add_header("X-User-Email", user)
    try:
        with urllib.request.urlopen(r, timeout=180) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"raw": e.read().decode(errors="replace")[:300]}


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


def _admin_credential_json():
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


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
    "SHORTSAGE_CAPTIONS_DATA_DIR", "SHORTSAGE_CLIP_EDITS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_FILLER_WORDS_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_JOB_TIMINGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_META_OAUTH_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_PUBLISH_JOBS_DATA_DIR",
    "SHORTSAGE_PUBLISH_SETTINGS_DATA_DIR",
    "SHORTSAGE_QUOTA_DATA_DIR",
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


def build_env(tmp):
    env = dict(os.environ, ADMIN_TOKEN="test123", PYTHONUNBUFFERED="1")
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        env[var] = ""
    for var in DATA_DIR_VARS:
        env[var] = str(tmp)
    # The connections store gets its own subdir (its real layout):
    # count_connections globs *.json in its dir, so sharing the flat
    # tmpdir with every other store would inflate the user count.
    env["SHORTSAGE_CONNECTIONS_DATA_DIR"] = str(tmp / "connections")
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmp / "uploads")
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["APP_URL"] = BASE
    from cryptography.fernet import Fernet
    env["SHORTSAGE_TOKEN_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    return env


def start_server(tmp):
    kill_stale_server(PORT)
    env = build_env(tmp)
    os.environ.update({k: v for k, v in env.items()
                       if k.startswith("SHORTSAGE_") or k == "ADMIN_TOKEN"
                       or k.startswith("SUPABASE_") or k == "APP_URL"})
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


def invite_and_accept(ws_id, email, role, can_post_social=False, inviter=OWNER):
    """Create an invite in-process (only there does the raw token
    exist) and accept it over HTTP. Returns (status, body)."""
    from app import workspaces as w

    _public, raw = w.create_invite(ws_id, email, role, can_post_social, inviter)
    return req("POST", "/api/workspaces/invites/accept", {"token": raw}, email=email)


def wait_job(job_id, want="done", timeout=420, email=None):
    # The progress endpoint is sign-in gated: an anonymous poll
    # gets 401 forever, so the caller must pass the acting user's
    # email (a diag run proved the job itself completes fine — the
    # unauthenticated poll was the only failure).
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/jobs/{job_id}/progress", email=email)
        job = body.get("job") or body
        if job.get("status") == want:
            return job
        if job.get("status") == "failed":
            return job
        time.sleep(2)
    return {}


def wait_project_ready(pid, timeout=180, user=None):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/projects/{pid}", email=user)
        if body.get("status") == "ready":
            return True
        time.sleep(2)
    return False


def ws_connections_path(tmp):
    return tmp / "connections"


def ws_file(tmp, ws_id):
    return ws_connections_path(tmp) / f"ws_{hashlib.sha256(str(ws_id).encode()).hexdigest()}.json"


def main():
    global passed, failed
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-ws-pub-"))
    proc = None
    try:
        # The server start also installs the temp env in THIS
        # process; the app modules MUST be imported after that, or
        # their DATA_DIRs point at the live backend/data/ instead of
        # the temp dir (in-process calls would then write to live
        # data the server never sees).
        proc = start_server(tmp)
        from app import connections as connections_mod
        from app import facebook_graph as facebook_graph_mod
        from app import instagram_graph as instagram_graph_mod
        from app import meta_graph as meta_graph_mod
        from app import meta_oauth as meta_oauth_mod
        from app import publish_jobs as publish_jobs_mod
        from app import tiktok_publish as tiktok_publish_mod
        from app import youtube_publish as youtube_publish_mod
        from app.schemas import MetaExchangeRequest, MetaSelectPageRequest

        # Email verification off (as in the other workspace suites):
        # invite accepts require a confirmed email, and these test
        # accounts never go through the verification flow.
        from app import auth_methods as auth_methods_mod

        auth_methods_mod.update_methods(email_verification_enabled=False)

        check("api-health", True)
        check("admin-login-cookie", bool(ADMIN.get("Cookie")))
        check("rate-limits-reset", reset_limits())

        # --- Setup: owner on Studio Pro (publishing needs a paid
        # plan, and the workspace needs 4 seats: owner + 2 editors +
        # 1 viewer — Creator's 2 seats would fill up), team
        # workspace, members with distinct posting rights. ---
        print("== setup: workspace + members + platform clients ==")
        for email in (OWNER,):
            code, sub = req("POST", f"/api/admin/users/{email}/plan",
                            body={"plan_slug": "studio-pro", "billing": "monthly"},
                            headers=ADMIN)
            check(f"set-plan-studio-pro-{email}", code in (200, 201),
                  f"{code} {json.dumps(sub)[:200]}")
        code, ws_body = req("POST", "/api/workspaces", {"name": "Publish Team"}, email=OWNER)
        check("create-team-workspace-201", code == 201 and bool((ws_body or {}).get("id")),
              f"{code} {json.dumps(ws_body)[:200]}")
        ws_id = (ws_body or {}).get("id") or ""
        if not ws_id:
            raise RuntimeError("no workspace id — cannot continue")
        code, _ = invite_and_accept(ws_id, ED, "editor", can_post_social=True)
        check("invite-accept-editor-posting", code == 200, f"{code}")
        code, _ = invite_and_accept(ws_id, ED_NOPOST, "editor", can_post_social=False)
        check("invite-accept-editor-nopost", code == 200, f"{code}")
        code, _ = invite_and_accept(ws_id, VIEWER, "viewer")
        check("invite-accept-viewer", code == 200, f"{code}")
        # A second workspace (budget-isolation checks only).
        code, ws_b_body = req("POST", "/api/workspaces", {"name": "Second Team"}, email=OWNER)
        check("create-second-workspace-201", code == 201 and bool((ws_b_body or {}).get("id")),
              f"{code} {json.dumps(ws_b_body)[:200]}")
        ws_b_id = (ws_b_body or {}).get("id") or ""

        # Platform clients (admin-saved, as in production setup).
        code, _ = req("POST", "/api/admin/publish/youtube/client",
                      body={"client_id": "ws-pub-yt-client-id",
                            "client_secret": "ws-pub-yt-client-secret"}, headers=ADMIN)
        check("admin-youtube-client-saved", code == 200, f"{code}")
        code, _ = req("POST", "/api/admin/publish/meta/client",
                      body={"app_id": "ws-pub-meta-app-id",
                            "app_secret": "ws-pub-meta-app-secret"}, headers=ADMIN)
        check("admin-meta-client-saved", code == 200, f"{code}")
        code, _ = req("POST", "/api/admin/publish/tiktok/client",
                      body={"client_key": "ws-pub-tt-key",
                            "client_secret": "ws-pub-tt-secret"}, headers=ADMIN)
        check("admin-tiktok-client-saved", code == 200, f"{code}")

        # --- (1) Connections routes: gates + honest failures. ---
        print("== (1) connections routes ==")
        code, conns = req("GET", f"/api/workspaces/{ws_id}/connections", email=OWNER)
        by_provider = {c.get("provider"): c for c in (conns.get("connections") or [])}
        check("list-connections-owner-200",
              code == 200 and len(by_provider) == 4
              and by_provider.get("youtube", {}).get("status") == "not_connected"
              and by_provider.get("instagram", {}).get("status") == "needs_setup"
              and "refresh_token" not in json.dumps(conns),
              f"{code} {json.dumps(conns)[:300]}")
        code, _ = req("GET", f"/api/workspaces/{ws_id}/connections", email=VIEWER)
        check("list-connections-viewer-may-read", code == 200, f"{code}")
        code, _ = req("GET", f"/api/workspaces/{ws_id}/connections", email=OUTSIDER)
        check("list-connections-outsider-404", code == 404, f"{code}")
        code, _ = req("GET", f"/api/workspaces/{ws_id}/connections/youtube/auth-url", email=ED)
        check("auth-url-editor-403", code == 403, f"{code}")
        code, au = req("GET", f"/api/workspaces/{ws_id}/connections/youtube/auth-url", email=OWNER)
        check("auth-url-youtube-owner-200",
              code == 200 and "ws-pub-yt-client-id" in str(au.get("auth_url") or ""),
              f"{code} {json.dumps(au)[:200]}")
        code, au = req("GET", f"/api/workspaces/{ws_id}/connections/instagram/auth-url", email=OWNER)
        check("auth-url-meta-owner-200",
              code == 200 and ws_id in str(au.get("redirect_uri") or "")
              and bool(au.get("state")) and bool(au.get("auth_url")),
              f"{code} {json.dumps(au)[:200]}")
        meta_state = str(au.get("state") or "")
        meta_redirect = str(au.get("redirect_uri") or "")
        code, au = req("GET", f"/api/workspaces/{ws_id}/connections/tiktok/auth-url", email=OWNER)
        check("auth-url-tiktok-owner-200",
              code == 200 and "ws-pub-tt-key" in str(au.get("auth_url") or ""),
              f"{code} {json.dumps(au)[:200]}")
        code, _ = req("GET", f"/api/workspaces/{ws_id}/connections/nope/auth-url", email=OWNER)
        check("auth-url-unknown-provider-422", code == 422, f"{code}")
        # Exchanges with a fake code: the gate must pass first, then
        # the provider refuses honestly — and nothing is bound.
        code, body = req("POST", f"/api/workspaces/{ws_id}/connections/youtube/exchange",
                         {"code": "fake-code"}, email=ED)
        check("exchange-youtube-editor-403", code == 403, f"{code} {json.dumps(body)[:200]}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/connections/youtube/exchange",
                         {"code": "fake-code"}, email=OWNER)
        check("exchange-youtube-fake-code-422",
              code == 422 and not ws_file(tmp, ws_id).exists(),
              f"{code} {json.dumps(body)[:200]}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/connections/meta/exchange",
                         {"code": "fake-code", "provider": "instagram",
                          "state": "wrong-state", "redirect_uri": meta_redirect},
                         email=OWNER)
        check("exchange-meta-wrong-state-422",
              code == 422 and "expired" in str(body.get("detail") or ""),
              f"{code} {json.dumps(body)[:200]}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/connections/meta/exchange",
                         {"code": "fake-code", "provider": "instagram",
                          "state": meta_state, "redirect_uri": meta_redirect},
                         email=OWNER)
        check("exchange-meta-right-state-fake-code-422",
              code == 422 and not ws_file(tmp, ws_id).exists(),
              f"{code} {json.dumps(body)[:200]}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/connections/meta/select-page",
                         {"page_id": "page_x"}, email=OWNER)
        check("select-page-no-pending-token-422",
              code == 422 and "Connect with Meta first" in str(body.get("detail") or ""),
              f"{code} {json.dumps(body)[:200]}")
        code, body = req("POST", f"/api/workspaces/{ws_id}/connections/tiktok/exchange",
                         {"code": "fake-code"}, email=OWNER)
        check("exchange-tiktok-fake-code-422",
              code == 422 and not ws_file(tmp, ws_id).exists(),
              f"{code} {json.dumps(body)[:200]}")
        code, body = req("DELETE", f"/api/workspaces/{ws_id}/connections/youtube", email=ED)
        check("disconnect-editor-403", code == 403, f"{code}")
        code, body = req("DELETE", f"/api/workspaces/{ws_id}/connections/youtube", email=OWNER)
        check("disconnect-not-connected-404", code == 404, f"{code}")
        code, body = req("DELETE", f"/api/workspaces/{ws_id}/connections/nope", email=OWNER)
        check("disconnect-unknown-provider-422", code == 422, f"{code}")
        code, body = req("GET", f"/api/workspaces/{ws_id}/connections/tiktok/creator-info", email=OWNER)
        check("creator-info-not-connected-501", code == 501, f"{code} {json.dumps(body)[:150]}")

        # --- (2) Exchange success (in-process, provider HTTP stubbed):
        # tokens land in the WORKSPACE record only. ---
        print("== (2) exchange success (stubbed providers) ==")
        _orig_yt_post = youtube_publish_mod._post_token
        _orig_yt_chan = youtube_publish_mod.get_channel_info_for_workspace
        youtube_publish_mod._post_token = lambda payload: {
            "refresh_token": FAKE_YT_REFRESH, "access_token": FAKE_YT_ACCESS,
            "expires_in": 3600, "scope": "https://www.googleapis.com/auth/youtube.upload"}
        youtube_publish_mod.get_channel_info_for_workspace = lambda ws: {
            "id": "chan_ws", "title": "WS Channel"}
        try:
            res = youtube_publish_mod.exchange_code_for_workspace(ws_id, "fake-code", shared_by=OWNER)
        finally:
            youtube_publish_mod._post_token = _orig_yt_post
            youtube_publish_mod.get_channel_info_for_workspace = _orig_yt_chan
        check("youtube-exchange-stubbed-channel",
              res.get("channel_title") == "WS Channel", json.dumps(res))
        _orig_tt_post = tiktok_publish_mod._post_form
        _orig_tt_name = tiktok_publish_mod._fetch_account_name
        tiktok_publish_mod._post_form = lambda url, payload: {
            "access_token": FAKE_TT_ACCESS, "refresh_token": FAKE_TT_REFRESH,
            "expires_in": 86400, "refresh_expires_in": 31536000,
            "open_id": "ws-open-1", "scope": "user.info.basic,video.upload"}
        tiktok_publish_mod._fetch_account_name = lambda token: "ws_tiktok"
        try:
            res = tiktok_publish_mod.exchange_code_for_workspace(ws_id, "fake-code", shared_by=OWNER)
        finally:
            tiktok_publish_mod._post_form = _orig_tt_post
            tiktok_publish_mod._fetch_account_name = _orig_tt_name
        check("tiktok-exchange-stubbed-name",
              res.get("account_name") == "ws_tiktok", json.dumps(res))
        # Meta: call the route functions directly with the Meta
        # Graph API stubbed (the server process cannot be patched,
        # so the HTTP tests above cover the route gates + failure
        # paths; here the route logic + binding is exercised).
        import app.main as main_mod

        def _meta_exchange_code(app_id, app_secret, redirect_uri, code):
            return {"ok": True, "access_token": "meta-short-token"}

        def _meta_long_lived(app_id, app_secret, token):
            return {"ok": True, "access_token": "meta-long-token", "expires_in": 5000000}

        def _meta_list_pages(token):
            return {"ok": True, "pages": [{"id": "page_ws", "name": "WS Page",
                                           "access_token": "page-token-ws"}]}

        def _meta_ig_account(page_id, page_token):
            return {"ok": True, "instagram_user_id": "ig_ws_1"}

        def _meta_ig_profile(ig_user_id, token):
            return {"ok": True, "username": "ws_ig", "account_type": "BUSINESS"}

        _orig = {k: getattr(meta_graph_mod, k) for k in (
            "exchange_code", "exchange_long_lived_token", "list_pages",
            "get_instagram_account", "get_instagram_profile")}
        meta_graph_mod.exchange_code = _meta_exchange_code
        meta_graph_mod.exchange_long_lived_token = _meta_long_lived
        meta_graph_mod.list_pages = _meta_list_pages
        meta_graph_mod.get_instagram_account = _meta_ig_account
        meta_graph_mod.get_instagram_profile = _meta_ig_profile
        try:
            state_ig = meta_oauth_mod.issue_state_for_workspace(OWNER, ws_id)
            res = main_mod.workspace_meta_exchange(
                ws_id, MetaExchangeRequest(code="fake-code", provider="instagram",
                                           state=state_ig, redirect_uri=meta_redirect), OWNER)
            check("meta-exchange-ig-pages",
                  len(res.get("pages") or []) == 1
                  and (res.get("pages") or [{}])[0].get("has_instagram") is True,
                  json.dumps(res)[:300])
            res = main_mod.workspace_meta_select_page(
                ws_id, MetaSelectPageRequest(page_id="page_ws"), OWNER)
            check("meta-select-page-ig-connected",
                  res.get("connected") is True and res.get("account_name") == "ws_ig",
                  json.dumps(res)[:300])
            state_fb = meta_oauth_mod.issue_state_for_workspace(OWNER, ws_id)
            res = main_mod.workspace_meta_exchange(
                ws_id, MetaExchangeRequest(code="fake-code", provider="facebook",
                                           state=state_fb, redirect_uri=meta_redirect), OWNER)
            check("meta-exchange-fb-pages",
                  len(res.get("pages") or []) == 1, json.dumps(res)[:300])
            res = main_mod.workspace_meta_select_page(
                ws_id, MetaSelectPageRequest(page_id="page_ws"), OWNER)
            check("meta-select-page-fb-connected",
                  res.get("connected") is True and res.get("page_name") == "WS Page",
                  json.dumps(res)[:300])
        finally:
            for k, v in _orig.items():
                setattr(meta_graph_mod, k, v)

        # Storage assertions on the workspace record.
        raw = ws_file(tmp, ws_id).read_text() if ws_file(tmp, ws_id).exists() else ""
        check("ws-connection-file-exists", ws_file(tmp, ws_id).exists())
        check("ws-tokens-encrypted-at-rest",
              "enc:v1:" in raw and FAKE_YT_REFRESH not in raw
              and FAKE_IG_TOKEN not in raw and FAKE_TT_REFRESH not in raw,
              raw[:200])
        rec_yt = connections_mod.get_workspace_connection(ws_id, "youtube")
        rec_ig = connections_mod.get_workspace_connection(ws_id, "instagram")
        rec_fb = connections_mod.get_workspace_connection(ws_id, "facebook")
        rec_tt = connections_mod.get_workspace_connection(ws_id, "tiktok")
        check("ws-youtube-record",
              rec_yt and rec_yt.get("refresh_token") == FAKE_YT_REFRESH
              and rec_yt.get("account_name") == "WS Channel"
              and rec_yt.get("shared_by") == OWNER, json.dumps(rec_yt or {})[:200])
        check("ws-instagram-record",
              rec_ig and rec_ig.get("ig_user_id") == "ig_ws_1"
              and rec_ig.get("account_name") == "ws_ig"
              and rec_ig.get("page_id") == "page_ws"
              and rec_ig.get("shared_by") == OWNER, json.dumps(rec_ig or {})[:200])
        check("ws-facebook-record",
              rec_fb and rec_fb.get("page_token") == "page-token-ws"
              and rec_fb.get("page_id") == "page_ws"
              and rec_fb.get("page_name") == "WS Page", json.dumps(rec_fb or {})[:200])
        check("ws-tiktok-record",
              rec_tt and rec_tt.get("refresh_token") == FAKE_TT_REFRESH
              and rec_tt.get("account_name") == "ws_tiktok"
              and rec_tt.get("shared_by") == OWNER, json.dumps(rec_tt or {})[:200])
        owner_personal = (ws_connections_path(tmp)
                          / f"{hashlib.sha256(OWNER.encode()).hexdigest()}.json")
        check("no-personal-record-created-for-owner", not owner_personal.exists())
        code, conns = req("GET", f"/api/workspaces/{ws_id}/connections", email=OWNER)
        by_provider = {c.get("provider"): c for c in (conns.get("connections") or [])}
        check("list-connections-after-connect",
              code == 200
              and by_provider.get("youtube", {}).get("status") == "connected"
              and by_provider.get("youtube", {}).get("account_name") == "WS Channel"
              and by_provider.get("youtube", {}).get("shared_by") == OWNER
              and by_provider.get("instagram", {}).get("account_name") == "ws_ig"
              and by_provider.get("facebook", {}).get("account_name") == "WS Page"
              and by_provider.get("tiktok", {}).get("account_name") == "ws_tiktok"
              and "refresh_token" not in json.dumps(conns),
              f"{code} {json.dumps(conns)[:400]}")
        updated = connections_mod.update_workspace_connection(
            ws_id, "youtube", {"access_token": "ws-yt-access-3"})
        check("update-workspace-connection-merges",
              updated and updated.get("access_token") == "ws-yt-access-3"
              and updated.get("refresh_token") == FAKE_YT_REFRESH
              and updated.get("account_name") == "WS Channel"
              and updated.get("shared_by") == OWNER, json.dumps(updated or {})[:200])

        # --- (3) Live workspace clip (upload -> analyse -> render). ---
        print("== (3) live workspace clip ==")
        check("rate-limits-reset-2", reset_limits())
        code, up = req_file("/api/upload",
                            {"name": "ws pub clip", "plan_slug": "starter",
                             "workspace_id": ws_id},
                            "test_en.mp4", BACKEND / "tests" / "media" / "test_en.mp4",
                            user=ED)
        check("upload-into-workspace-202", code in (200, 202), f"{code} {json.dumps(up)[:200]}")
        pid = (up.get("project") or {}).get("id") or ""
        if not pid:
            raise RuntimeError("no project id from upload")
        check("project-ready", wait_project_ready(pid, user=ED), pid)
        job = {}
        for attempt in (1, 2):
            code, an = req("POST", f"/api/projects/{pid}/analyze", body={}, email=ED)
            check(f"analyze-202-attempt-{attempt}", code in (200, 202),
                  f"{code} {json.dumps(an)[:200]}")
            job = wait_job((an.get("job") or {}).get("id", ""), want="done", email=ED)
            if job.get("status") == "done":
                break
        check("analyze-done", job.get("status") == "done", json.dumps(job)[:200])
        if job.get("status") != "done":
            raise RuntimeError("analyse failed — cannot run publish tests")
        code, sel = req("PATCH", f"/api/projects/{pid}/highlights",
                        body={"selected": [{"start": 0, "end": 10, "title": "WS clip"}]},
                        email=ED)
        check("custom-clip-saved",
              code == 200 and len(sel.get("selected") or []) == 1,
              f"{code} {json.dumps(sel)[:200]}")
        code, body = req("POST", f"/api/projects/{pid}/render", body={}, email=ED)
        check("render-202", code in (200, 202), f"{code} {json.dumps(body)[:200]}")
        job = wait_job((body.get("job") or {}).get("id", ""), want="done", email=ED)
        check("render-done", job.get("status") == "done", json.dumps(job)[:200])
        code, clips = req("GET", f"/api/projects/{pid}/clips", email=ED)
        first = (clips.get("clips") or [{}])[0]
        check("clip-rendered", bool(first.get("id")) and first.get("status") == "done",
              json.dumps(first)[:300])
        clip_id = first.get("id") or ""
        if not clip_id:
            raise RuntimeError("no rendered clip — cannot run publish tests")

        # --- (4) Publish job creation (HTTP). ---
        print("== (4) publish job creation ==")
        code, out = req("POST", f"/api/clips/{clip_id}/publish/youtube",
                        {"title": "WS YouTube clip"}, email=ED)
        yt_job = (out.get("job") or {})
        check("publish-youtube-workspace-202",
              code == 202 and yt_job.get("connection_id") == "workspace"
              and yt_job.get("workspace_id") == ws_id
              and yt_job.get("user_id") == ED
              and yt_job.get("connection_account") == "WS Channel",
              f"{code} {json.dumps(out)[:300]}")
        for platform, title in (("instagram", "WS IG clip"),
                                ("facebook", "WS FB clip"),
                                ("tiktok", "WS TikTok clip")):
            code, out = req("POST", f"/api/clips/{clip_id}/publish",
                            {"platform": platform, "title": title}, email=ED)
            job = (out.get("job") or {})
            check(f"publish-{platform}-workspace-202",
                  code == 202 and job.get("connection_id") == "workspace"
                  and job.get("workspace_id") == ws_id
                  and job.get("user_id") == ED,
                  f"{code} {json.dumps(out)[:300]}")
        code, out = req("POST", f"/api/clips/{clip_id}/publish/youtube",
                        {"title": "nope"}, email=ED_NOPOST)
        check("publish-youtube-no-posting-permission-403",
              code == 403 and "not enabled" in str(out.get("detail") or ""),
              f"{code} {json.dumps(out)[:200]}")
        code, out = req("POST", f"/api/clips/{clip_id}/publish/youtube",
                        {"title": "nope"}, email=VIEWER)
        check("publish-youtube-viewer-403", code == 403, f"{code} {json.dumps(out)[:200]}")
        code, out = req("POST", f"/api/clips/{clip_id}/publish/youtube",
                        {"title": "nope"}, email=OUTSIDER)
        check("publish-youtube-outsider-404", code == 404, f"{code} {json.dumps(out)[:200]}")
        # Isolation: the member's OWN connection is never used for a
        # workspace clip — workspace disconnected + personal
        # connected must still refuse with the workspace message.
        connections_mod.save_youtube(
            ED, {"refresh_token": "ed-personal-yt-refresh",
                 "access_token": "ed-personal-yt-access",
                 "expires_at": 1999999999, "scope": ""},
            account_name="ED Personal Channel")
        code, body = req("DELETE", f"/api/workspaces/{ws_id}/connections/youtube", email=OWNER)
        check("disconnect-workspace-youtube-200", code == 200, f"{code} {json.dumps(body)[:150]}")
        code, out = req("POST", f"/api/clips/{clip_id}/publish/youtube",
                        {"title": "nope"}, email=ED)
        check("publish-youtube-ws-disconnected-personal-ignored-501",
              code == 501 and "for this workspace" in str(out.get("detail") or ""),
              f"{code} {json.dumps(out)[:250]}")
        ed_personal = (ws_connections_path(tmp)
                       / f"{hashlib.sha256(ED.encode()).hexdigest()}.json")
        check("personal-connection-untouched-by-disconnect", ed_personal.exists())
        # Re-connect the workspace YouTube account for the rest.
        connections_mod.save_workspace_connection(
            ws_id, "youtube",
            {"refresh_token": FAKE_YT_REFRESH, "access_token": FAKE_YT_ACCESS,
             "expires_at": 1999999999, "scope": ""},
            account_name="WS Channel", account_id="chan_ws", shared_by=OWNER)
        # The publish form's data: the OWNER's plan governs a team
        # clip, even though the acting member is on Free.
        code, jobs = req("GET", f"/api/clips/{clip_id}/publish-jobs", email=ED)
        check("publish-jobs-owner-plan",
              code == 200 and jobs.get("plan_auto_post_enabled") is True,
              f"{code} {json.dumps(jobs)[:300]}")

        # --- (5) Budgets keyed by workspace. Section (4) already
        # created one queued instagram job for this workspace, so the
        # boundary is budget 2: the next post fits, the one after
        # defers. ---
        print("== (5) workspace budgets ==")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"instagram_daily_budget_posts": 2}, headers=ADMIN)
        check("set-ig-budget-2",
              code == 200 and (ps.get("settings") or {}).get("instagram_daily_budget_posts") == 2,
              f"{code} {json.dumps(ps)[:200]}")
        code, out1 = req("POST", f"/api/clips/{clip_id}/publish",
                         {"platform": "instagram", "title": "budget 1"}, email=ED)
        check("ws-ig-job-1-not-deferred",
              code == 202 and out1.get("deferred") is False,
              f"{code} {json.dumps(out1)[:200]}")
        code, out2 = req("POST", f"/api/clips/{clip_id}/publish",
                         {"platform": "instagram", "title": "budget 2"}, email=ED)
        check("ws-ig-job-2-deferred-workspace-budget",
              code == 202 and out2.get("deferred") is True,
              f"{code} {json.dumps(out2)[:200]}")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"instagram_daily_budget_posts": 50}, headers=ADMIN)
        check("restore-ig-budget-50",
              code == 200 and (ps.get("settings") or {}).get("instagram_daily_budget_posts") == 50,
              f"{code} {json.dumps(ps)[:200]}")
        before_a = publish_jobs_mod.posts_today_for_workspace(ws_id, "instagram")
        before_b = publish_jobs_mod.posts_today_for_workspace(ws_b_id, "instagram")
        publish_jobs_mod.create_job(ED, pid, clip_id, "ws-b job", platform="instagram",
                                    workspace_id=ws_b_id, connection="workspace")
        check("posts-today-for-workspace-isolated",
              publish_jobs_mod.posts_today_for_workspace(ws_b_id, "instagram") == before_b + 1
              and publish_jobs_mod.posts_today_for_workspace(ws_id, "instagram") == before_a,
              f"a={before_a} b={before_b}")

        # --- (6) Worker execution (in-process, uploaders stubbed). ---
        print("== (6) worker execution ==")
        calls = []

        def _fake_yt(ws, path, title, description="", privacy="private", tags=None):
            calls.append(("youtube", ws, title))
            return {"video_id": "yt_ws_1", "url": "https://youtu.be/yt_ws_1",
                    "title": title, "privacy": privacy, "actual_privacy": privacy}

        def _fake_ig(ws, path, caption, base_url, ttl=60):
            calls.append(("instagram", ws, caption[:40]))
            return {"video_id": "ig_ws_1", "url": "https://www.instagram.com/p/ig_ws_1/",
                    "privacy": "public", "actual_privacy": "public", "container_id": "c1"}

        def _fake_fb(ws, path, caption, page_id=None):
            calls.append(("facebook", ws, caption[:40]))
            return {"video_id": "fb_ws_1", "url": "https://www.facebook.com/watch/?v=fb_ws_1",
                    "privacy": "public", "actual_privacy": "public", "processing": False}

        def _fake_tt(ws, path, title, privacy="SELF_ONLY"):
            calls.append(("tiktok", ws, title))
            return {"publish_id": "tt_ws_1", "status": "published",
                    "post_id": "tt_ws_1", "url": "https://www.tiktok.com/video/tt_ws_1",
                    "title": title, "privacy": privacy}

        _orig_long = meta_graph_mod.exchange_long_lived_token
        meta_graph_mod.exchange_long_lived_token = lambda *a, **k: {"ok": False}
        _origs = {
            "yt": youtube_publish_mod.upload_video_as_workspace,
            "ig": instagram_graph_mod.publish_reel_as_workspace,
            "fb": facebook_graph_mod.publish_reel_as_workspace,
            "tt": tiktok_publish_mod.publish_video_as_workspace,
        }
        youtube_publish_mod.upload_video_as_workspace = _fake_yt
        instagram_graph_mod.publish_reel_as_workspace = _fake_ig
        facebook_graph_mod.publish_reel_as_workspace = _fake_fb
        tiktok_publish_mod.publish_video_as_workspace = _fake_tt
        try:
            worker_done = []
            for platform in ("youtube", "instagram", "facebook", "tiktok"):
                job = publish_jobs_mod.create_job(
                    ED, pid, clip_id, f"worker {platform}", platform=platform,
                    connection="workspace", workspace_id=ws_id)
                done = publish_jobs_mod.process_one_job(job["id"])
                worker_done.append(done or {})
                check(f"worker-{platform}-published",
                      done is not None and done.get("status") == "published"
                      and bool(done.get("platform_url")),
                      json.dumps(done or {})[:250])
            # The background publish worker (5s tick, publish_jobs.py
            # _worker_loop) also drains the stale queued jobs left by
            # earlier sections through these same stubs, racing this
            # loop — so the call list holds MORE than the 4 worker jobs
            # on a loaded VM (81/81 on quiet runs, flaky under load).
            # Assert the substance instead: every call went through a
            # workspace uploader (never a personal one), and all 4
            # worker jobs are present, one per platform.
            worker_calls = {(c[0], c[2]) for c in calls}
            check("worker-used-workspace-uploaders",
                  all((c[1] or "").startswith("ws_") for c in calls)
                  and {(p, f"worker {p}") for p in
                       ("youtube", "instagram", "facebook", "tiktok")} <= worker_calls,
                  json.dumps(calls))
            check("worker-no-wired-up-failure",
                  all("wired up" not in str(d.get("error_message") or "")
                      and "wired up" not in str(d.get("last_error") or "")
                      for d in worker_done),
                  json.dumps(worker_done)[:300])
            q_before = publish_jobs_mod.quota_used_today("youtube", workspace_id=ws_id)
            job = publish_jobs_mod.create_job(
                ED, pid, clip_id, "worker quota", platform="youtube",
                connection="workspace", workspace_id=ws_id)
            done = publish_jobs_mod.process_one_job(job["id"])
            q_after = publish_jobs_mod.quota_used_today("youtube", workspace_id=ws_id)
            check("worker-quota-tallied-per-workspace",
                  done is not None and done.get("status") == "published"
                  and q_after >= q_before + 1600,
                  f"before={q_before} after={q_after}")
            check("worker-quota-ws-key-separate",
                  publish_jobs_mod.quota_used_today("youtube", workspace_id=ws_b_id) == 0,
                  f"ws_b={publish_jobs_mod.quota_used_today('youtube', workspace_id=ws_b_id)}")
        finally:
            youtube_publish_mod.upload_video_as_workspace = _origs["yt"]
            instagram_graph_mod.publish_reel_as_workspace = _origs["ig"]
            facebook_graph_mod.publish_reel_as_workspace = _origs["fb"]
            tiktok_publish_mod.publish_video_as_workspace = _origs["tt"]
            meta_graph_mod.exchange_long_lived_token = _orig_long

        # --- (7) Delete cleanup. ---
        print("== (7) delete cleanup ==")
        code, body = req("DELETE", f"/api/workspaces/{ws_id}",
                         {"confirm": True}, email=OWNER)
        check("delete-workspace-200", code == 200, f"{code} {json.dumps(body)[:150]}")
        check("delete-removes-ws-connection-file", not ws_file(tmp, ws_id).exists())
        code, _ = req("GET", f"/api/workspaces/{ws_id}/connections", email=OWNER)
        check("connections-gone-with-workspace-404", code == 404, f"{code}")

        print(f"\n{passed} passed, {failed} failed")
        if failures:
            print("failures:", failures)
    finally:
        stop_server(proc)
        shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
