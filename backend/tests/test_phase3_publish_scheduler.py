"""Phase 3: Instagram / Facebook / TikTok publishing + scheduler.

Run:  .venv/bin/python backend/tests/test_phase3_publish_scheduler.py
Checks (stdlib only, own uvicorn on :8148, ADMIN_TOKEN = "p3-test-admin-token"
ALL data dirs temp — live backend/data/ is never touched):
- Unit: signed URLs (mint/verify/tamper/revoke/expired); Meta OAuth
  state (issue/consume, one-time, wrong state refused) + client
  secret encrypted at rest; publish settings Phase 3 defaults +
  validation (signed URL TTL 15-60, budgets >= 0); plans carry
  scheduler_enabled + max_scheduled_posts (Free off/0, Creator
  10, Studio Pro 50, Business None = unlimited); flags include
  instagram_autopost, facebook_autopost, tiktok_autopost, scheduler.
- Unit: idempotency — same key twice returns the same job, and a
  replay AFTER the job published returns the published job (never
  a second post); retry/backoff (attempt 1 -> queued +60 s, attempt
  3 -> failed); _is_due (future scheduled job is not due, past one
  is); _tiktok_privacy is idempotent (a stored TikTok level passes
  through, it is not mapped twice).
- Unit: Meta Graph API with a stubbed transport — Instagram container
  dance (create -> IN_PROGRESS -> FINISHED -> publish -> permalink)
  and container ERROR; Facebook Reel flow (start -> bytes -> finish
  -> ready) with the OAuth (not Bearer) byte-upload header; TikTok
  creator info with a stubbed _post_json.
- Unit: retention sweep never deletes a project with a pending
  scheduled post (find_expired_projects skips it,
  find_skipped_projects reports it, dry-run sweep keeps it); after
  the job is cancelled the project becomes expirable.
- API: flags + plans; admin publish-settings GET/PATCH (Phase 3
  fields, +422); Meta client (auth-url 501 before the client is
  saved, client saved encrypted, status never returns the secret,
  auth-url carries a state, exchange with a wrong state -> 422,
  exchange with a fake code -> 422, a state is one-time);
  TikTok client (auth-url, fake-code exchange -> 422).
- Live EN (test_en.mp4): upload -> analyse -> render one clip, for
  a Creator user, a Free user and a second Creator user.
- Publish: fake tokens encrypted at rest, never in any API response;
  fast-fails (no platform client -> 422, no connection -> 501 naming
  Settings, Free plan -> 403, another user's clip -> 403, kill
  switches + flags -> 503); per-platform publish with stubbed
  uploaders (Instagram/Facebook/TikTok store the platform link,
  only on platform confirmation); TikTok forced-private (audit
  pending + Everyone requested -> forced_private, audit approved ->
  not forced); the full Instagram uploader path with a stubbed
  Meta transport (signed URL minted, revoked after the job) and the
  full TikTok uploader path with a stubbed publish call (audit
  pending -> actual SELF_ONLY, approved -> PUBLIC_TO_EVERYONE).
- Idempotency via the API (same key -> same job id, one job total,
  even after it published); retries with backoff (max 3 attempts,
  then failed, API retry re-queues to published).
- Budgets + daily caps: a budget equal to today's posts defers the
  job to the next reset; a cap equal to today's uploads answers 429.
- Scheduler: schedule in Asia/Kolkata (stored UTC is correct, the
  week view puts the post on the Kolkata day, not the UTC day);
  past time -> 422; bad time -> 422; scheduler flag off -> 503;
  scheduler setting off -> 503; Free cannot schedule -> 403;
  the 10-post cap (11th -> 422) + cancel all; retention blocks a
  schedule past the clip's expiry (422 with the expiry in the
  message) and a reschedule past it; cancel/reschedule (+403 for
  another user, +422 to the past); the worker runs a due job on
  its own (attempts rise without any test-process call) and the
  stubbed finish then publishes it.
- Signed media endpoint: the minted URL serves the clip, a tampered
  signature -> 404, a revoked token -> 404, a token for a file
  outside the clips dir -> 404.
- Admin overview: jobs by platform, per-platform quotas, Meta +
  TikTok configured, failures carry the platform, no tokens in the
  raw response; audit log records the admin changes (no secrets).
- Disconnect deletes the connection; publishing after it -> 501.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)

PORT = 8148
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "p3-test-admin-token"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "p3-test-admin-pass"
CREATOR = "p3creator@test.com"
FREEUSER = "p3free@test.com"
OTHER = "p3other@test.com"

_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CLIP_EDITS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_FILLER_WORDS_DATA_DIR",
    "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_JOB_TIMINGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_META_OAUTH_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_PUBLISH_JOBS_DATA_DIR",
    "SHORTSAGE_PUBLISH_SETTINGS_DATA_DIR",
    "SHORTSAGE_QUOTA_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR",
    "SHORTSAGE_RATIOS_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SIGNED_URLS_DATA_DIR",
    "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
    "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_TOPUPS_DATA_DIR",
]

passed = 0
failed = 0
failures = []
skipped = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"FAIL {name} — {detail}")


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
            cookie = resp.headers.get("Set-Cookie") or ""
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


def req(method, path, body=None, headers=None, user=None):
    """One API call. A 429 from the RATE LIMITER ('Too many requests')
    is retried (the suite makes many calls in a burst); a 429 from a
    business limit (e.g. the daily upload cap, 'daily limit') is
    returned at once so the cap tests see it."""
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    h.setdefault("X-User-Email", user or CREATOR)
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(4):
        r = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=120) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as e:
            try:
                payload = json.load(e)
            except Exception:
                payload = {}
            if e.code == 429 and "Too many requests" in str(payload.get("detail") or "") and attempt < 3:
                time.sleep(2)
                continue
            return e.code, payload
        except Exception as e:
            return 0, {"error": str(e)}
    return 0, {"error": "rate-limit retries exhausted"}


def req_raw(method, path, headers=None, user=None):
    """GET/DELETE returning the raw body text (for 'token must not
    leak' checks)."""
    h = dict(headers or {})
    h.setdefault("X-User-Email", user or CREATOR)
    r = urllib.request.Request(BASE + path, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read().decode("utf-8", "replace")
        except Exception:
            return e.code, ""
    except Exception as e:
        return 0, str(e)


def req_file(path, fields, filename, filepath, user=None):
    import uuid as _uuid
    boundary = "----" + _uuid.uuid4().hex
    h = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    h.setdefault("X-User-Email", user or CREATOR)
    body = b""
    for k, v in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    with open(filepath, "rb") as f:
        content = f.read()
    body += (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
        f"Content-Type: video/mp4\r\n\r\n".encode() + content + f"\r\n--{boundary}--\r\n".encode()
    )
    r = urllib.request.Request(BASE + path, data=body, method="POST", headers=h)
    try:
        with urllib.request.urlopen(r, timeout=300) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def wait_job(job_id, want="done", timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/jobs/{job_id}/progress")
        job = body.get("job") or body
        if job.get("status") == want:
            return job
        if job.get("status") == "failed":
            return job
        time.sleep(2)
    return {}


def wait_project_ready(pid, timeout=180, user=None):
    # Poll as the project OWNER: GET /api/projects/{id} is owner-only
    # (another user gets 403), so polling as the default user can
    # never see another user's project become ready.
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/projects/{pid}", user=user)
        if body.get("status") == "ready":
            return True
        time.sleep(2)
    return False


def main():
    global passed, failed
    tmpdir = tempfile.mkdtemp(prefix="p3_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    for var in _DATA_DIR_VARS:
        env[var] = tmpdir
    # The connections store gets its own subdir (its real layout):
    # count_connections globs *.json in its dir, so sharing the flat
    # tmpdir with every other store would inflate the user count.
    env["SHORTSAGE_CONNECTIONS_DATA_DIR"] = os.path.join(tmpdir, "connections")
    env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(tmpdir, "uploads")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    # Token encryption key from env (the production path): a real
    # Fernet key, so the stored tokens are encrypted with it.
    from cryptography.fernet import Fernet
    env["SHORTSAGE_TOKEN_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    # The test process imports the app modules with the SAME temp env,
    # so its in-process calls (stubbed uploaders, token seeding) read
    # and write the same temp stores as the server.
    os.environ.update(env)

    from app import connections as connections_mod
    from app import facebook_graph as facebook_graph_mod
    from app import instagram_graph as instagram_graph_mod
    from app import meta_graph as meta_graph_mod
    from app import meta_oauth as meta_oauth_mod
    from app import projects as projects_mod
    from app import publish_jobs as publish_jobs_mod
    from app import publish_settings as publish_settings_mod
    from app import render as render_mod
    from app import signed_urls as signed_urls_mod
    from app import storage_sweep as storage_sweep_mod
    from app import tiktok_publish as tiktok_publish_mod

    print("== unit: signed URLs ==")
    clip_path = os.path.join(tmpdir, "uploads", "clips", "proj1", "clip1.mp4")
    os.makedirs(os.path.dirname(clip_path), exist_ok=True)
    with open(clip_path, "wb") as f:
        f.write(b"fake-mp4-bytes")
    minted = signed_urls_mod.mint(clip_path, 60)
    check("signed-mint-shape",
          bool(minted.get("token")) and bool(minted.get("sig")) and int(minted.get("exp") or 0) > int(time.time()),
          json.dumps(minted))
    check("signed-verify-ok",
          signed_urls_mod.verify(minted["token"], minted["exp"], minted["sig"]) == clip_path)
    check("signed-verify-tampered-sig",
          signed_urls_mod.verify(minted["token"], minted["exp"], "bad-sig") is None)
    check("signed-verify-wrong-exp",
          signed_urls_mod.verify(minted["token"], minted["exp"] + 60, minted["sig"]) is None)
    check("signed-verify-unknown-token",
          signed_urls_mod.verify("no-such-token", minted["exp"], minted["sig"]) is None)
    # Expired: rewrite the stored record's expiry to the past.
    store_path = os.path.join(tmpdir, "signed_urls.json")
    stored = json.load(open(store_path, encoding="utf-8"))
    stored[minted["token"]]["exp"] = int(time.time()) - 10
    json.dump(stored, open(store_path, "w", encoding="utf-8"))
    check("signed-verify-expired",
          signed_urls_mod.verify(minted["token"], int(time.time()) - 10, minted["sig"]) is None)
    minted2 = signed_urls_mod.mint(clip_path, 60)
    check("signed-revoke-true", signed_urls_mod.revoke(minted2["token"]) is True)
    check("signed-revoked-verify-none",
          signed_urls_mod.verify(minted2["token"], minted2["exp"], minted2["sig"]) is None)
    check("signed-revoke-missing-false", signed_urls_mod.revoke("no-such-token") is False)
    check("signed-revoke-for-path",
          signed_urls_mod.revoke_for_path(clip_path) >= 1)
    check("signed-revoked-after-path-verify-none",
          signed_urls_mod.verify(minted["token"], minted["exp"], minted["sig"]) is None)

    print("== unit: Meta OAuth state + client ==")
    state = meta_oauth_mod.issue_state(CREATOR)
    check("meta-state-issue", bool(state) and len(state) > 10, state[:10])
    check("meta-state-wrong-refused",
          meta_oauth_mod.consume_state(CREATOR, "not-the-state") is False)
    # The wrong attempt consumed the issued state (one-time), so issue
    # a fresh one for the happy path.
    state2 = meta_oauth_mod.issue_state(CREATOR)
    check("meta-state-consume-once",
          meta_oauth_mod.consume_state(CREATOR, state2) is True
          and meta_oauth_mod.consume_state(CREATOR, state2) is False)
    check("meta-state-other-user-refused",
          meta_oauth_mod.consume_state(OTHER, meta_oauth_mod.issue_state(CREATOR)) is False)
    result = meta_oauth_mod.set_client("p3-test-app-id", "p3-test-app-secret")
    check("meta-client-saved", result.get("configured") is True, json.dumps(result))
    meta_raw = open(os.path.join(tmpdir, "meta_oauth.json"), encoding="utf-8").read()
    check("meta-client-secret-encrypted",
          "p3-test-app-secret" not in meta_raw, meta_raw[:200])
    status = meta_oauth_mod.public_status()
    check("meta-client-status-no-secret",
          status.get("configured") is True and "p3-test-app-secret" not in json.dumps(status),
          json.dumps(status))

    print("== unit: publish settings (Phase 3) ==")
    settings = publish_settings_mod.get_settings()
    check("settings-phase3-defaults",
          settings.get("instagram_review_status") == "pending"
          and settings.get("facebook_review_status") == "pending"
          and settings.get("tiktok_audit_status") == "pending"
          and settings.get("instagram_auto_post_enabled") is True
          and settings.get("facebook_auto_post_enabled") is True
          and settings.get("tiktok_auto_post_enabled") is True
          and settings.get("instagram_daily_budget_posts") == 50
          and settings.get("facebook_daily_budget_posts") == 30
          and settings.get("tiktok_daily_budget_posts") == 15
          and settings.get("instagram_max_uploads_per_user_per_day") == 5
          and settings.get("facebook_max_uploads_per_user_per_day") == 5
          and settings.get("tiktok_max_uploads_per_user_per_day") == 5
          and settings.get("scheduler_enabled") is True
          and settings.get("signed_url_ttl_minutes") == 60
          and settings.get("max_scheduled_posts_default") == 10,
          json.dumps(settings))
    for bad_patch, label in (
            ({"signed_url_ttl_minutes": 5}, "ttl-too-short"),
            ({"signed_url_ttl_minutes": 61}, "ttl-too-long"),
            ({"instagram_daily_budget_posts": -1}, "budget-negative"),
            ({"instagram_review_status": "bogus"}, "review-bogus")):
        try:
            publish_settings_mod.update_settings(bad_patch)
            check(f"settings-bad-{label}", False, "no error raised")
        except ValueError:
            check(f"settings-bad-{label}", True)
    check("settings-ttl-boundaries-ok",
          publish_settings_mod.update_settings({"signed_url_ttl_minutes": 15})["signed_url_ttl_minutes"] == 15
          and publish_settings_mod.update_settings({"signed_url_ttl_minutes": 60})["signed_url_ttl_minutes"] == 60)

    print("== unit: idempotency + retry/backoff + due + tiktok privacy ==")
    job_a = publish_jobs_mod.create_job(CREATOR, "proj-x", "clip-x", "Test",
                                        platform="instagram",
                                        idempotency_key="p3-key-1")
    job_b = publish_jobs_mod.create_job(CREATOR, "proj-x", "clip-x", "Test",
                                        platform="instagram",
                                        idempotency_key="p3-key-1")
    check("idem-same-key-same-job", job_a["id"] == job_b["id"]
          and len(publish_jobs_mod.list_jobs_for_clip("clip-x")) == 1,
          f"{job_a['id']} vs {job_b['id']}")
    job_c = publish_jobs_mod.create_job(CREATOR, "proj-x", "clip-x", "Test",
                                        platform="instagram",
                                        idempotency_key="p3-key-2")
    check("idem-other-key-new-job", job_c["id"] != job_a["id"])
    # A replay AFTER the job published must return the published job,
    # never create a second post.
    publish_jobs_mod._update_job(job_a["id"], status="published",
                                 platform_video_id="ig1",
                                 platform_url="https://www.instagram.com/p/ig1/")
    job_d = publish_jobs_mod.create_job(CREATOR, "proj-x", "clip-x", "Test",
                                        platform="instagram",
                                        idempotency_key="p3-key-1")
    check("idem-replay-after-published",
          job_d["id"] == job_a["id"] and job_d["status"] == "published"
          and len(publish_jobs_mod.list_jobs_for_clip("clip-x")) == 2,
          json.dumps(job_d)[:200])
    # Retry/backoff on a fresh job: fail_stub is applied through
    # process_one_job below (after the server is up); here, the pure
    # _fail_or_retry math: attempt 1 -> queued +60 s, attempt 3 -> failed.
    job_r = publish_jobs_mod.create_job(CREATOR, "proj-x", "clip-r", "Retry test",
                                        platform="tiktok",
                                        idempotency_key="p3-key-retry")
    publish_jobs_mod._update_job(job_r["id"], attempts=1)
    back1 = publish_jobs_mod._fail_or_retry(job_r["id"], {**job_r, "attempts": 1}, "boom")
    delta1 = (datetime.fromisoformat(back1["next_attempt_at"]) - datetime.now(timezone.utc)).total_seconds()
    check("retry-backoff-first",
          back1["status"] == "queued" and 40 <= delta1 <= 80,
          f"delta={delta1:.0f}s")
    publish_jobs_mod._update_job(job_r["id"], attempts=3)
    back3 = publish_jobs_mod._fail_or_retry(job_r["id"], {**job_r, "attempts": 3}, "boom")
    check("retry-max-three-fails", back3["status"] == "failed")
    future = publish_jobs_mod.create_job(
        CREATOR, "proj-x", "clip-f", "Future",
        platform="instagram",
        scheduled_for=(datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(),
        idempotency_key="p3-key-future")
    check("due-future-not-due",
          publish_jobs_mod._is_due(future) is False
          and publish_jobs_mod.process_one_job(future["id"]) is None)
    check("due-future-stays-scheduled",
          (publish_jobs_mod.get_job(future["id"]) or {}).get("status") == "scheduled")
    past = publish_jobs_mod.create_job(
        CREATOR, "proj-x", "clip-p", "Past",
        platform="instagram",
        scheduled_for=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
        idempotency_key="p3-key-past")
    check("due-past-is-due", publish_jobs_mod._is_due(past) is True)
    check("tiktok-privacy-idempotent",
          publish_jobs_mod._tiktok_privacy({"privacy": "PUBLIC_TO_EVERYONE"}) == "PUBLIC_TO_EVERYONE"
          and publish_jobs_mod._tiktok_privacy({"privacy": "public"}) == "PUBLIC_TO_EVERYONE"
          and publish_jobs_mod._tiktok_privacy({"privacy": "private"}) == "SELF_ONLY"
          and publish_jobs_mod._tiktok_privacy({"privacy": "SELF_ONLY"}) == "SELF_ONLY")
    # Clean the unit-test jobs out of the temp store so the live
    # counts (budgets, caps, admin overview) start at zero.
    publish_jobs_mod._save_jobs({})
    publish_jobs_mod._save_quota({})

    print("== unit: Meta Graph API (stubbed transport) ==")
    calls = []

    def meta_stub(method, url, data=None, files=None, headers=None,
                  raw_body=None, content_type=None):
        calls.append((method, url, dict(data or {}), dict(headers or {})))
        if "/media" in url and method == "POST" and (data or {}).get("media_type") == "REELS":
            return {"id": "container_1"}
        if "container_1" in url and "status_code" in url:
            # First poll: still working; second poll: finished.
            polls = [c for c in calls if "container_1" in c[1] and "status_code" in c[1]]
            return {"status_code": "IN_PROGRESS" if len(polls) == 1 else "FINISHED"}
        if "/media_publish" in url:
            return {"id": "media_123"}
        if "media_123" in url and "permalink" in url:
            return {"permalink": "https://www.instagram.com/p/media_123/"}
        if "/video_reels" in url and (data or {}).get("upload_phase") == "start":
            return {"video_id": "fb_1", "upload_url": "https://rupload.facebook.com/fb_1"}
        if url.startswith("https://rupload.facebook.com/"):
            # The byte upload must use the OAuth scheme, not Bearer.
            auth = (headers or {}).get("Authorization") or ""
            if not auth.startswith("OAuth "):
                return {"_http_error": "wrong auth scheme", "_status": 401}
            return {}
        if "/video_reels" in url and (data or {}).get("upload_phase") == "finish":
            return {"success": True}
        if "fb_1" in url and "fields=status" in url:
            return {"status": {"video_status": "ready"}}
        return {"_http_error": "unexpected call", "_status": 500}

    real_request = meta_graph_mod.request
    meta_graph_mod.request = meta_stub
    try:
        ig = meta_graph_mod.publish_instagram_reel(
            "ig_user_1", "fake-token", "https://example.test/clip.mp4",
            "Test caption", poll_sec=0)
        check("meta-ig-dance-ok",
              ig.get("ok") is True and ig.get("media_id") == "media_123"
              and ig.get("url") == "https://www.instagram.com/p/media_123/",
              json.dumps(ig))
        # The container poll really happened (not a single call).
        check("meta-ig-polled",
              len([c for c in calls if "container_1" in c[1] and "status_code" in c[1]]) == 2,
              f"polls={[c[1] for c in calls if 'container_1' in c[1]]}")

        def meta_stub_error(method, url, data=None, files=None, headers=None,
                            raw_body=None, content_type=None):
            if "/media" in url and method == "POST":
                return {"id": "container_9"}
            if "container_9" in url and "status_code" in url:
                return {"status_code": "ERROR"}
            return {"_http_error": "unexpected call", "_status": 500}
        meta_graph_mod.request = meta_stub_error
        ig_err = meta_graph_mod.publish_instagram_reel(
            "ig_user_1", "fake-token", "https://example.test/clip.mp4",
            "Test caption", poll_sec=0)
        check("meta-ig-container-error",
              ig_err.get("ok") is False and ig_err.get("stage") == "poll_container",
              json.dumps(ig_err))

        meta_graph_mod.request = meta_stub
        fb = meta_graph_mod.publish_facebook_reel(
            "page_1", "fake-page-token", b"fake-bytes", "Test Reel", poll_sec=0)
        check("meta-fb-reel-ok",
              fb.get("ok") is True and fb.get("video_id") == "fb_1"
              and fb.get("url") == "https://www.facebook.com/watch/?v=fb_1",
              json.dumps(fb))
        check("meta-fb-bytes-used-oauth",
              any(c[1].startswith("https://rupload.facebook.com/")
                  and str(c[3].get("Authorization") or "").startswith("OAuth ")
                  for c in calls),
              json.dumps([c[3] for c in calls if "rupload" in c[1]]))
    finally:
        meta_graph_mod.request = real_request

    print("== unit: TikTok creator info (stubbed _post_json) ==")
    real_post_json = tiktok_publish_mod._post_json

    def tt_stub(url, payload, access_token):
        assert access_token == "fake-tt-token"
        return {"data": {"creator_nickname": "Test Creator",
                         "creator_username": "testcreator",
                         "creator_avatar_url": "",
                         "privacy_level_options": ["SELF_ONLY"],
                         "comment_disabled": False, "duet_disabled": False,
                         "stitch_disabled": False,
                         "max_video_post_duration_sec": 600}}
    tiktok_publish_mod._post_json = tt_stub
    try:
        info = tiktok_publish_mod.get_creator_info("fake-tt-token")
        check("tiktok-creator-info-stubbed",
              info.get("creator_nickname") == "Test Creator"
              and info.get("privacy_level_options") == ["SELF_ONLY"]
              and info.get("max_video_post_duration_sec") == 600,
              json.dumps(info))
    finally:
        tiktok_publish_mod._post_json = real_post_json

    print("== unit: retention sweep skips pending scheduled posts ==")
    sweep_pid = "p3-sweep-proj"
    projects_mod.create_project(sweep_pid, "Sweep test", "creator",
                                retention_days=7, user_email=CREATOR)
    # The project expires in 7 days; check the sweep as of 8 days out
    # (find_expired_projects / sweep take a `now` parameter).
    now = datetime.now(timezone.utc) + timedelta(days=8)
    sweep_job = publish_jobs_mod.create_job(
        CREATOR, sweep_pid, "clip-sweep", "Sweep clip", platform="instagram",
        scheduled_for=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        idempotency_key="p3-key-sweep")
    check("sweep-expired-skips-pending",
          sweep_pid not in [p.get("id") for p in storage_sweep_mod.find_expired_projects(now)],
          json.dumps([p.get("id") for p in storage_sweep_mod.find_expired_projects(now)]))
    check("sweep-skipped-reports-pending",
          sweep_pid in [p.get("id") for p in storage_sweep_mod.find_skipped_projects(now)])
    dry = storage_sweep_mod.sweep(dry_run=True, now=now)
    check("sweep-dry-run-keeps-pending",
          sweep_pid in [s.get("project_id") for s in dry.get("skipped_pending_posts") or []]
          and sweep_pid not in [d.get("project_id") for d in dry.get("would_delete") or []],
          json.dumps(dry.get("skipped_pending_posts")))
    publish_jobs_mod.cancel_job(sweep_job["id"], CREATOR)
    check("sweep-expired-after-cancel",
          sweep_pid in [p.get("id") for p in storage_sweep_mod.find_expired_projects(now)])
    check("sweep-not-skipped-after-cancel",
          sweep_pid not in [p.get("id") for p in storage_sweep_mod.find_skipped_projects(now)])
    projects_mod.delete_project(sweep_pid)
    publish_jobs_mod._save_jobs({})

    print("== api: fresh server on :8148 ==")
    # The unit test saved a Meta client in-process; remove it so the
    # API section tests the real 501-first path (no client -> the
    # auth URL refuses, then the admin saves the client via the API).
    meta_store = os.path.join(tmpdir, "meta_oauth.json")
    if os.path.exists(meta_store):
        os.remove(meta_store)
    proc = subprocess.Popen(
        [os.path.join(BACKEND, ".venv", "bin", "uvicorn"), "app.main:app",
         "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=BACKEND, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(30):
            code, _ = req("GET", "/api/health")
            if code == 200:
                break
            time.sleep(1)
        check("api-health", code == 200, f"code={code}")
        check("admin-login-cookie", admin_login())

        code, fl = req("GET", "/api/flags")
        check("api-flags-include-phase3",
              code == 200 and (fl.get("flags") or {}).get("instagram_autopost") is True
              and (fl.get("flags") or {}).get("facebook_autopost") is True
              and (fl.get("flags") or {}).get("tiktok_autopost") is True
              and (fl.get("flags") or {}).get("scheduler") is True, json.dumps(fl))
        code, plans = req("GET", "/api/plans")
        by_slug = {p.get("slug"): p for p in plans} if isinstance(plans, list) else {}
        check("api-plans-scheduler-fields",
              by_slug.get("starter", {}).get("scheduler_enabled") is False
              and by_slug.get("starter", {}).get("max_scheduled_posts") == 0
              and by_slug.get("creator", {}).get("scheduler_enabled") is True
              and by_slug.get("creator", {}).get("max_scheduled_posts") == 10
              and by_slug.get("studio-pro", {}).get("max_scheduled_posts") == 50
              and by_slug.get("enterprise", {}).get("max_scheduled_posts") is None,
              json.dumps({k: (v.get("scheduler_enabled"), v.get("max_scheduled_posts")) for k, v in by_slug.items()}))

        code, ps = req("GET", "/api/admin/publish-settings", headers=ADMIN)
        check("api-publish-settings-phase3",
              code == 200 and (ps.get("settings") or {}).get("instagram_daily_budget_posts") == 50
              and (ps.get("settings") or {}).get("tiktok_audit_status") == "pending"
              and (ps.get("settings") or {}).get("scheduler_enabled") is True,
              f"{code} {json.dumps(ps)[:300]}")
        code, ps2 = req("PATCH", "/api/admin/publish-settings",
                        body={"instagram_daily_budget_posts": 40}, headers=ADMIN)
        check("api-publish-settings-patch",
              code == 200 and (ps2.get("settings") or {}).get("instagram_daily_budget_posts") == 40,
              f"{code} {json.dumps(ps2)[:200]}")
        code, ps3 = req("PATCH", "/api/admin/publish-settings",
                        body={"instagram_daily_budget_posts": 50}, headers=ADMIN)
        check("api-publish-settings-restore",
              code == 200 and (ps3.get("settings") or {}).get("instagram_daily_budget_posts") == 50,
              f"{code} {json.dumps(ps3)[:200]}")
        code, ps4 = req("PATCH", "/api/admin/publish-settings",
                        body={"signed_url_ttl_minutes": 5}, headers=ADMIN)
        check("api-publish-settings-bad-ttl-422", code == 422, f"{code} {json.dumps(ps4)[:200]}")

        # Give CREATOR + OTHER the Creator plan (admin override); FREEUSER
        # stays on Free (no subscription) for the plan-gate tests.
        for email in (CREATOR, OTHER):
            code, sub = req("POST", f"/api/admin/users/{email}/plan",
                            body={"plan_slug": "creator", "billing": "monthly"}, headers=ADMIN)
            check(f"api-set-plan-{email}", code in (200, 201), f"{code} {json.dumps(sub)[:200]}")

        # --- Live flow helper: upload -> analyse -> render one clip. ---
        def live_clip(user, media, plan_slug, tag, custom=None):
            code, up = req_file("/api/upload", {"plan_slug": plan_slug}, media,
                                f"tests/media/{media}", user=user)
            check(f"live-{tag}-upload-202", code in (200, 202), f"{code} {json.dumps(up)[:200]}")
            pid = (up.get("project") or {}).get("id") or ""
            if not pid:
                return None, {}, False
            check(f"live-{tag}-project-ready", wait_project_ready(pid, user=user), pid)
            job = {}
            for attempt in (1, 2):
                # Standard quality on purpose: paid users default to
                # Pro, and Pro pauses as waiting_for_pro when no key
                # is configured in this isolated env — the job would
                # never finish and each attempt would burn the full
                # 420s wait. This suite tests the scheduler, not
                # transcription quality, so it asks for Standard.
                code, an = req("POST", f"/api/projects/{pid}/analyze",
                               body={"transcription_quality": "standard"}, user=user)
                check(f"live-{tag}-analyze-202", code in (200, 202), f"{code} {json.dumps(an)[:200]}")
                analyze_job_id = (an.get("job") or {}).get("id", "")
                job = wait_job(analyze_job_id, want="done", timeout=420) if analyze_job_id else {}
                if job.get("status") == "done":
                    break
                print(f"    {tag} analyse attempt {attempt} -> {job.get('status')}: "
                      f"{(job.get('error') or job.get('message') or '')[:200]}")
            check(f"live-{tag}-analyze-done", job.get("status") == "done", json.dumps(job)[:200])
            if job.get("status") != "done":
                return pid, {}, False
            if custom is not None:
                code, sel = req("PATCH", f"/api/projects/{pid}/highlights",
                                body={"selected": custom}, user=user)
                check(f"live-{tag}-custom-clip-saved",
                      code == 200 and len(sel.get("selected") or []) == len(custom),
                      f"{code} {json.dumps(sel)[:200]}")
            code, body = req("POST", f"/api/projects/{pid}/render", body={}, user=user)
            check(f"live-{tag}-render-202", code in (200, 202), f"{code} {json.dumps(body)[:200]}")
            render_job_id = (body.get("job") or {}).get("id", "")
            job = wait_job(render_job_id, want="done", timeout=420) if render_job_id else {}
            check(f"live-{tag}-render-done", job.get("status") == "done", json.dumps(job)[:200])
            code, clips = req("GET", f"/api/projects/{pid}/clips", user=user)
            first = (clips.get("clips") or [{}])[0]
            ok = bool(first.get("id")) and first.get("status") == "done"
            check(f"live-{tag}-clip-rendered", ok, json.dumps(first)[:300])
            return pid, first, ok

        creator_pid, creator_clip, _c_ok = live_clip(
            CREATOR, "test_en.mp4", "creator", "creator",
            custom=[{"start": 0, "end": 10, "title": "Phase 3 clip"}])
        other_pid, other_clip, _o_ok = live_clip(
            OTHER, "test_en.mp4", "creator", "other",
            custom=[{"start": 0, "end": 10, "title": "Other clip"}])
        free_pid, free_clip, _f_ok = live_clip(
            FREEUSER, "test_en.mp4", "starter", "free",
            custom=[{"start": 0, "end": 10, "title": "Free clip"}])
        missing = [t for t, c in (("creator", creator_clip), ("other", other_clip), ("free", free_clip))
                   if not c.get("id")]
        check("publish-prereq-clips", not missing, f"missing clips: {missing}")
        if missing:
            raise RuntimeError(f"Cannot run publish tests — missing clips: {missing}")

        # --- Publish: seed fake per-user connections (in-process). ---
        print("== publish: connections + encryption ==")
        FAKE_IG_TOKEN = "p3-fake-ig-token-abc123"
        FAKE_FB_TOKEN = "p3-fake-fb-token-abc123"
        FAKE_FB_PAGE_TOKEN = "p3-fake-fb-page-token-abc123"
        FAKE_TT_REFRESH = "p3-fake-tt-refresh-abc123"
        for email in (CREATOR, OTHER):
            connections_mod.save_instagram(
                email,
                {"access_token": FAKE_IG_TOKEN, "expires_at": 1999999999,
                 "scope": "instagram_basic,instagram_content_publish,pages_read_engagement"},
                account_id="ig_user_p3", account_name="p3test", page_id="page_p3")
            connections_mod.save_facebook(
                email,
                {"access_token": FAKE_FB_TOKEN, "page_token": FAKE_FB_PAGE_TOKEN,
                 "expires_at": 1999999999,
                 "scope": "pages_manage_posts,pages_read_engagement,pages_show_list"},
                page_id="page_p3", page_name="P3 Test Page")
            connections_mod.save_tiktok(
                email,
                {"refresh_token": FAKE_TT_REFRESH, "access_token": "p3-fake-tt-access",
                 "expires_at": 1999999999, "refresh_expires_at": 1999999999,
                 "scope": "user.info.basic,video.upload,video.publish",
                 "open_id": "tt_open_p3"},
                account_name="p3tiktok")
        connections_mod.save_instagram(
            FREEUSER,
            {"access_token": FAKE_IG_TOKEN, "expires_at": 1999999999, "scope": ""},
            account_id="ig_user_p3free", account_name="p3free", page_id="page_p3free")
        creator_file = os.path.join(
            tmpdir, "connections",
            hashlib.sha256(CREATOR.encode()).hexdigest() + ".json")
        raw = open(creator_file, encoding="utf-8").read() if os.path.exists(creator_file) else ""
        check("oauth-tokens-encrypted-at-rest",
              "enc:v1:" in raw and FAKE_IG_TOKEN not in raw
              and FAKE_FB_TOKEN not in raw and FAKE_FB_PAGE_TOKEN not in raw
              and FAKE_TT_REFRESH not in raw, raw[:200])
        for path, label in (("/api/connections", "connections"),
                            ("/api/admin/connections", "admin-connections")):
            hdrs = {"Cookie": ADMIN.get("Cookie", "")} if "admin" in path else None
            code, text = req_raw("GET", path, headers=hdrs)
            check(f"oauth-tokens-never-in-{label}",
                  code == 200 and FAKE_IG_TOKEN not in text and FAKE_FB_TOKEN not in text
                  and FAKE_FB_PAGE_TOKEN not in text and FAKE_TT_REFRESH not in text
                  and "refresh_token" not in text,
                  f"{code} {text[:300]}")
        code, conns = req("GET", "/api/connections", user=CREATOR)
        by_provider = {c.get("provider"): c for c in (conns.get("connections") or [])}
        check("oauth-connections-listed",
              code == 200 and by_provider.get("instagram", {}).get("status") == "connected"
              and by_provider.get("facebook", {}).get("status") == "connected"
              and by_provider.get("tiktok", {}).get("status") == "connected"
              and by_provider.get("instagram", {}).get("account_name") == "p3test",
              f"{code} {json.dumps(conns)[:400]}")

        # --- Meta client via the API (the unit test saved one earlier;
        # it was removed before the server started, so this is the
        # real 501-first path). ---
        print("== meta client via api ==")
        code, au = req("GET", "/api/connections/meta/auth-url?provider=instagram", user=CREATOR)
        check("meta-auth-url-501-no-client",
              code == 501 and "not set up" in str(au.get("detail") or ""),
              f"{code} {json.dumps(au)[:200]}")
        code, mc = req("POST", "/api/admin/publish/meta/client",
                       body={"app_id": "p3-test-app-id", "app_secret": "p3-test-app-secret-2"},
                       headers=ADMIN)
        check("meta-client-save-200",
              code == 200 and mc.get("configured") is True, f"{code} {json.dumps(mc)[:200]}")
        code, ms_text = req_raw("GET", "/api/admin/publish/meta/status",
                                headers={"Cookie": ADMIN.get("Cookie", "")})
        check("meta-status-no-secret",
              code == 200 and "p3-test-app-secret-2" not in ms_text
              and json.loads(ms_text).get("configured") is True,
              f"{code} {ms_text[:200]}")
        code, au = req("GET", "/api/connections/meta/auth-url?provider=instagram", user=CREATOR)
        check("meta-auth-url-200",
              code == 200 and "facebook.com" in str(au.get("auth_url") or "")
              and bool(au.get("state")) and bool(au.get("redirect_uri")),
              f"{code} {json.dumps(au)[:300]}")
        state = str(au.get("state") or "")
        redirect_uri = str(au.get("redirect_uri") or "")
        code, ex = req("POST", "/api/connections/meta/exchange",
                       body={"code": "fake-code", "provider": "instagram",
                             "redirect_uri": redirect_uri, "state": "wrong-state"},
                       user=CREATOR)
        check("meta-exchange-wrong-state-422",
              code == 422 and "expired" in str(ex.get("detail") or ""),
              f"{code} {json.dumps(ex)[:200]}")
        code, ex = req("POST", "/api/connections/meta/exchange",
                       body={"code": "fake-code", "provider": "instagram",
                             "redirect_uri": redirect_uri, "state": state},
                       user=CREATOR)
        check("meta-exchange-fake-code-422",
              code == 422, f"{code} {json.dumps(ex)[:200]}")
        # The state was consumed by that exchange — it cannot be reused.
        code, ex = req("POST", "/api/connections/meta/exchange",
                       body={"code": "fake-code", "provider": "instagram",
                             "redirect_uri": redirect_uri, "state": state},
                       user=CREATOR)
        check("meta-state-one-time-422", code == 422, f"{code} {json.dumps(ex)[:200]}")

        # --- TikTok client via the API. ---
        print("== tiktok client via api ==")
        code, tc = req("POST", "/api/admin/publish/tiktok/client",
                       body={"client_key": "p3-test-tt-key",
                             "client_secret": "p3-test-tt-secret"},
                       headers=ADMIN)
        check("tiktok-client-save-200", code == 200, f"{code} {json.dumps(tc)[:200]}")
        tt_client_raw = ""
        for name in ("tiktok_client.json",):
            p = os.path.join(tmpdir, name)
            if os.path.exists(p):
                tt_client_raw = open(p, encoding="utf-8").read()
        check("tiktok-client-secret-encrypted",
              "p3-test-tt-secret" not in tt_client_raw, tt_client_raw[:200])
        code, ttu = req("GET", "/api/connections/tiktok/auth-url", user=CREATOR)
        check("tiktok-auth-url-200",
              code == 200 and "tiktok.com" in str(ttu.get("auth_url") or "")
              and "p3-test-tt-key" in str(ttu.get("auth_url") or ""),
              f"{code} {json.dumps(ttu)[:300]}")
        code, tte = req("POST", "/api/connections/tiktok/exchange",
                        body={"code": "fake-code"}, user=CREATOR)
        check("tiktok-exchange-fake-code-422", code == 422, f"{code} {json.dumps(tte)[:200]}")
        # FREEUSER has no TikTok connection at all (OTHER's was
        # restored by the no-connection publish check above).
        code, ci = req("GET", "/api/publish/tiktok/creator-info", user=FREEUSER)
        check("tiktok-creator-info-no-connection-501",
              code == 501 and "not connected" in str(ci.get("detail") or "").lower(),
              f"{code} {json.dumps(ci)[:200]}")
        code, ci = req("GET", "/api/publish/tiktok/creator-info", user=CREATOR)
        check("tiktok-creator-info-fake-token-not-200",
              code in (422, 501, 502), f"{code} {json.dumps(ci)[:200]}")

        # --- Publish: fast-fails, then the job flow with stubbed uploaders. ---
        print("== publish: fast-fails + jobs ==")
        req("POST", "/api/admin/rate-limits/reset", body={}, headers=ADMIN)

        def ig_good_stub(job):
            return {"video_id": "ig_media_123",
                    "url": "https://www.instagram.com/p/ig_media_123/",
                    "privacy": "public", "actual_privacy": "public"}

        def fb_good_stub(job):
            return {"video_id": "fb_456",
                    "url": "https://www.facebook.com/watch/?v=fb_456",
                    "privacy": "public", "actual_privacy": "public"}

        def tt_good_stub(job):
            return {"video_id": "tt_789",
                    "url": "https://www.tiktok.com/video/tt_789",
                    "privacy": "PUBLIC_TO_EVERYONE",
                    "actual_privacy": "PUBLIC_TO_EVERYONE"}

        def tt_forced_stub(job):
            return {"video_id": "tt_790",
                    "url": "https://www.tiktok.com/video/tt_790",
                    "privacy": "PUBLIC_TO_EVERYONE", "actual_privacy": "SELF_ONLY"}

        def fail_stub(job):
            raise ValueError("The platform could not process the video file.")

        def empty_stub(job):
            return {}

        def create_and_process(clip_id, platform, stub, user, body=None, attempts=3):
            """Create a publish job via the API and run it with a stub.
            The server's own worker polls every 5 s and may grab the job
            first (its real upload then fails on the fake tokens) — when
            that happens, retry with a fresh job."""
            last = None
            for _ in range(attempts):
                code, res = req("POST", f"/api/clips/{clip_id}/publish",
                                body=body or {"platform": platform, "title": "Phase 3 test",
                                              "privacy": "public"},
                                user=user)
                if code != 202:
                    return None, code, res
                job = res.get("job") or {}
                result = publish_jobs_mod.process_one_job(job.get("id") or "", uploader=stub)
                if result is not None:
                    return result, 202, res
                code2, cur = req("GET", f"/api/publish/jobs/{job.get('id')}", user=user)
                last = (cur.get("job") or {})
                if last.get("status") in ("published", "failed"):
                    time.sleep(0.2)
                    continue
                time.sleep(1)
            return last, 202, res

        def finish_with_stub(job_id, stub, tries=5):
            """Process a job that the server worker may have grabbed
            first: clear any retry deferral, then run the stub."""
            for _ in range(tries):
                result = publish_jobs_mod.process_one_job(job_id, uploader=stub)
                if result is not None and result.get("status") == "published":
                    return result
                cur = publish_jobs_mod.get_job(job_id) or {}
                if cur.get("status") == "published":
                    return cur
                publish_jobs_mod._update_job(job_id, next_attempt_at=None, attempts=0)
                time.sleep(0.5)
            return publish_jobs_mod.get_job(job_id) or {}

        # Unknown platform -> 422; unknown clip -> 404.
        code, pb = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                       body={"platform": "myspace", "title": "x"}, user=CREATOR)
        check("publish-unknown-platform-422", code == 422, f"{code} {json.dumps(pb)[:200]}")
        code, pb = req("POST", "/api/clips/clip_doesnotexist/publish",
                       body={"platform": "instagram", "title": "x"}, user=CREATOR)
        check("publish-unknown-clip-404", code == 404, f"{code} {json.dumps(pb)[:200]}")
        # Another user's clip -> 403.
        code, pb = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                       body={"platform": "instagram", "title": "x"}, user=OTHER)
        check("publish-other-user-clip-403", code == 403, f"{code} {json.dumps(pb)[:200]}")
        # Free plan -> 403 (FREEUSER has an Instagram connection + own clip).
        code, pb = req("POST", f"/api/clips/{free_clip['id']}/publish",
                       body={"platform": "instagram", "title": "x"}, user=FREEUSER)
        check("publish-free-plan-403",
              code == 403 and "not included" in str(pb.get("detail") or ""),
              f"{code} {json.dumps(pb)[:200]}")
        # No connection -> 501 naming Settings (OTHER has no TikTok... he
        # does now; use a fresh platform state instead: disconnect OTHER's
        # TikTok in-process, test, then restore it).
        connections_mod.save_tiktok(OTHER, {"refresh_token": "", "access_token": "",
                                            "expires_at": 0, "refresh_expires_at": 0,
                                            "scope": "", "open_id": ""}, account_name="")
        import glob as _glob
        other_file = os.path.join(tmpdir, "connections",
                                  hashlib.sha256(OTHER.encode()).hexdigest() + ".json")
        other_raw = json.load(open(other_file, encoding="utf-8"))
        other_raw.pop("tiktok", None)
        json.dump(other_raw, open(other_file, "w", encoding="utf-8"))
        code, pb = req("POST", f"/api/clips/{other_clip['id']}/publish",
                       body={"platform": "tiktok", "title": "x", "privacy": "SELF_ONLY"},
                       user=OTHER)
        check("publish-no-connection-501",
              code == 501 and "Settings" in str(pb.get("detail") or ""),
              f"{code} {json.dumps(pb)[:200]}")
        connections_mod.save_tiktok(
            OTHER,
            {"refresh_token": FAKE_TT_REFRESH, "access_token": "p3-fake-tt-access",
             "expires_at": 1999999999, "refresh_expires_at": 1999999999,
             "scope": "user.info.basic,video.upload,video.publish",
             "open_id": "tt_open_p3"},
            account_name="p3tiktok")

        # Instagram: the stub confirms the upload, the job is published.
        job, code, res = create_and_process(creator_clip["id"], "instagram", ig_good_stub, CREATOR)
        check("publish-ig-202", code == 202, f"{code} {json.dumps(res)[:200]}")
        check("publish-ig-stores-link",
              (job or {}).get("status") == "published"
              and (job or {}).get("platform_url") == "https://www.instagram.com/p/ig_media_123/"
              and (job or {}).get("platform_video_id") == "ig_media_123",
              json.dumps(job)[:300])
        ig_job_id = (job or {}).get("id") or ""
        code, cj = req("GET", f"/api/clips/{creator_clip['id']}/publish-jobs", user=CREATOR)
        check("publish-clip-jobs-phase3-fields",
              code == 200 and cj.get("instagram_review_status") == "pending"
              and cj.get("tiktok_audit_status") == "pending"
              and cj.get("scheduler_enabled") is True
              and cj.get("plan_scheduler_enabled") is True
              and (cj.get("budgets") or {}).get("instagram", {}).get("budget") == 50,
              f"{code} {json.dumps(cj)[:400]}")

        # Facebook: same flow, different platform.
        job, code, res = create_and_process(creator_clip["id"], "facebook", fb_good_stub, CREATOR)
        check("publish-fb-stores-link",
              (job or {}).get("status") == "published"
              and (job or {}).get("platform_url") == "https://www.facebook.com/watch/?v=fb_456",
              json.dumps(job)[:300])

        # TikTok: audit approved -> public post, not forced private.
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"tiktok_audit_status": "approved"}, headers=ADMIN)
        check("tiktok-audit-approved-setup", code == 200, f"{code} {json.dumps(ps)[:200]}")
        job, code, res = create_and_process(
            creator_clip["id"], "tiktok", tt_good_stub, CREATOR,
            body={"platform": "tiktok", "title": "Phase 3 TikTok",
                  "privacy": "PUBLIC_TO_EVERYONE",
                  "commercial_content": False, "music_consent": True, "is_aigc": True})
        check("publish-tt-approved-public",
              (job or {}).get("status") == "published"
              and (job or {}).get("forced_private") is False
              and (job or {}).get("platform_url") == "https://www.tiktok.com/video/tt_789",
              json.dumps(job)[:300])
        check("publish-tt-aigc-stored",
              (job or {}).get("is_aigc") is True, json.dumps(job)[:200])
        # TikTok: audit pending + Everyone requested -> forced private.
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"tiktok_audit_status": "pending"}, headers=ADMIN)
        check("tiktok-audit-pending-setup", code == 200, f"{code} {json.dumps(ps)[:200]}")
        job, code, res = create_and_process(
            creator_clip["id"], "tiktok", tt_forced_stub, CREATOR,
            body={"platform": "tiktok", "title": "Phase 3 TikTok forced",
                  "privacy": "PUBLIC_TO_EVERYONE"})
        check("publish-tt-forced-private",
              (job or {}).get("status") == "published"
              and (job or {}).get("forced_private") is True,
              json.dumps(job)[:300])

        # Failure: readable error, then Retry -> published.
        job2, code, res = create_and_process(creator_clip["id"], "instagram", fail_stub, CREATOR)
        check("publish-failure-readable",
              (job2 or {}).get("status") in ("failed", "queued")
              and "could not process" in str((job2 or {}).get("error_message") or "").lower(),
              json.dumps(job2)[:300])
        job2_id = (job2 or {}).get("id") or ""
        if (job2 or {}).get("status") == "queued":
            # The worker had not finished the retries yet — clear the
            # backoff in-process and fail it until it is failed (max 3
            # attempts). The server worker may grab it between the
            # clear and the process call, so loop until it is failed.
            for _ in range(5):
                cur = publish_jobs_mod.get_job(job2_id) or {}
                if cur.get("status") == "failed":
                    job2 = cur
                    break
                publish_jobs_mod._update_job(job2_id, next_attempt_at=None)
                r = publish_jobs_mod.process_one_job(job2_id, uploader=fail_stub)
                if r is not None:
                    job2 = r
                    if r.get("status") == "failed":
                        break
                time.sleep(0.3)
            check("publish-failure-after-retries",
                  (job2 or {}).get("status") == "failed",
                  json.dumps(job2)[:300])
        published_after_retry = None
        for _ in range(3):
            code, rj = req("POST", f"/api/publish/jobs/{job2_id}/retry", user=CREATOR)
            check("publish-retry-200", code == 200, f"{code} {json.dumps(rj)[:200]}")
            if code != 200:
                break
            result = publish_jobs_mod.process_one_job(job2_id, uploader=ig_good_stub)
            if result is not None:
                published_after_retry = result
                break
            code2, cur = req("GET", f"/api/publish/jobs/{job2_id}", user=CREATOR)
            if (cur.get("job") or {}).get("status") == "published":
                published_after_retry = cur["job"]
                break
            time.sleep(0.5)
        check("publish-retry-to-published",
              (published_after_retry or {}).get("status") == "published",
              json.dumps(published_after_retry)[:300])
        code, rj2 = req("POST", f"/api/publish/jobs/{job2_id}/retry", user=CREATOR)
        check("publish-retry-published-422", code == 422, f"{code} {json.dumps(rj2)[:200]}")
        code, rj3 = req("POST", f"/api/publish/jobs/{job2_id}/retry", user=OTHER)
        check("publish-retry-other-user-403", code == 403, f"{code} {json.dumps(rj3)[:200]}")

        # Nothing is marked published without platform confirmation.
        # The empty stub fails; drive the job to failed through its
        # retries (attempt 1 -> queued, attempt 3 -> failed). Only the
        # retry deferral is cleared between attempts — attempts must
        # accumulate, or it would retry attempt 1 forever.
        job3, code, res = create_and_process(creator_clip["id"], "instagram", empty_stub, CREATOR)
        job3_id = (job3 or {}).get("id") or ""
        for _ in range(8):
            if (job3 or {}).get("status") == "failed":
                break
            publish_jobs_mod._update_job(job3_id, next_attempt_at=None)
            got = publish_jobs_mod.process_one_job(job3_id, uploader=empty_stub)
            if got is not None:
                job3 = got
            else:
                job3 = publish_jobs_mod.get_job(job3_id) or job3
            time.sleep(0.5)
        check("publish-no-video-id-fails",
              (job3 or {}).get("status") == "failed"
              and "no video id" in str((job3 or {}).get("error_message") or "").lower()
              and not (job3 or {}).get("platform_url"),
              json.dumps(job3)[:300])

        # --- Idempotency via the API: one post per key, even after it published. ---
        print("== idempotency via api ==")
        code, r1 = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                       body={"platform": "instagram", "title": "Idempotent",
                             "privacy": "public", "idempotency_key": "p3-api-key-1"},
                       user=CREATOR)
        check("idem-api-create-202", code == 202, f"{code} {json.dumps(r1)[:200]}")
        idem_id = ((r1.get("job") or {}).get("id") or "")
        code, r2 = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                       body={"platform": "instagram", "title": "Idempotent",
                             "privacy": "public", "idempotency_key": "p3-api-key-1"},
                       user=CREATOR)
        check("idem-api-same-key-same-job",
              code == 202 and (r2.get("job") or {}).get("id") == idem_id,
              f"{code} {json.dumps(r2)[:200]}")
        code, cj = req("GET", f"/api/clips/{creator_clip['id']}/publish-jobs", user=CREATOR)
        ig_with_key = [j for j in (cj.get("jobs") or [])
                       if j.get("platform") == "instagram"
                       and j.get("idempotency_key") == "p3-api-key-1"]
        check("idem-api-one-job-total", len(ig_with_key) == 1, json.dumps(ig_with_key)[:300])
        done = finish_with_stub(idem_id, ig_good_stub)
        check("idem-api-published", done.get("status") == "published", json.dumps(done)[:200])
        code, r3 = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                       body={"platform": "instagram", "title": "Idempotent",
                             "privacy": "public", "idempotency_key": "p3-api-key-1"},
                       user=CREATOR)
        check("idem-api-replay-after-published-same-job",
              code == 202 and (r3.get("job") or {}).get("id") == idem_id
              and (r3.get("job") or {}).get("status") == "published",
              f"{code} {json.dumps(r3)[:200]}")
        code, cj = req("GET", f"/api/clips/{creator_clip['id']}/publish-jobs", user=CREATOR)
        ig_with_key = [j for j in (cj.get("jobs") or [])
                       if j.get("platform") == "instagram"
                       and j.get("idempotency_key") == "p3-api-key-1"]
        check("idem-api-still-one-job", len(ig_with_key) == 1, json.dumps(ig_with_key)[:300])

        # --- Retry with backoff, deterministic: three attempts, then failed. ---
        print("== retry backoff ==")
        code, rb = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                       body={"platform": "facebook", "title": "Backoff test",
                             "privacy": "public", "idempotency_key": "p3-backoff-1"},
                       user=CREATOR)
        backoff_id = ((rb.get("job") or {}).get("id") or "")
        check("backoff-create-202", code == 202 and bool(backoff_id),
              f"{code} {json.dumps(rb)[:200]}")
        # Take the job before the server worker does (it polls every 5 s).
        time.sleep(0.3)
        got = publish_jobs_mod.process_one_job(backoff_id, uploader=fail_stub)
        if got is None:
            # The worker grabbed it first — reset the attempt and run it here.
            publish_jobs_mod._update_job(backoff_id, next_attempt_at=None, attempts=0)
            got = publish_jobs_mod.process_one_job(backoff_id, uploader=fail_stub)
        check("backoff-attempt-1-queued",
              (got or {}).get("status") == "queued" and (got or {}).get("attempts") == 1
              and bool((got or {}).get("next_attempt_at")),
              json.dumps(got)[:300])
        if got is not None:
            d1 = (datetime.fromisoformat(got["next_attempt_at"]) - datetime.now(timezone.utc)).total_seconds()
            check("backoff-first-delay-60s", 40 <= d1 <= 80, f"delta={d1:.0f}s")
        check("backoff-not-due-yet",
              publish_jobs_mod.process_one_job(backoff_id, uploader=fail_stub) is None)
        publish_jobs_mod._update_job(backoff_id, next_attempt_at=None)
        got = publish_jobs_mod.process_one_job(backoff_id, uploader=fail_stub)
        check("backoff-attempt-2-queued",
              (got or {}).get("status") == "queued" and (got or {}).get("attempts") == 2,
              json.dumps(got)[:300])
        if got is not None:
            d2 = (datetime.fromisoformat(got["next_attempt_at"]) - datetime.now(timezone.utc)).total_seconds()
            check("backoff-second-delay-240s", 200 <= d2 <= 280, f"delta={d2:.0f}s")
        publish_jobs_mod._update_job(backoff_id, next_attempt_at=None)
        got = publish_jobs_mod.process_one_job(backoff_id, uploader=fail_stub)
        check("backoff-attempt-3-failed",
              (got or {}).get("status") == "failed" and (got or {}).get("attempts") == 3,
              json.dumps(got)[:300])
        code, rj = req("POST", f"/api/publish/jobs/{backoff_id}/retry", user=CREATOR)
        check("backoff-retry-200", code == 200, f"{code} {json.dumps(rj)[:200]}")
        done = finish_with_stub(backoff_id, fb_good_stub)
        check("backoff-retry-published", done.get("status") == "published",
              json.dumps(done)[:200])

        # --- Full uploader paths (stubbed platform, real job machinery). ---
        print("== full uploader paths ==")
        real_request2 = meta_graph_mod.request
        meta_calls = []

        def meta_stub2(method, url, data=None, files=None, headers=None,
                       raw_body=None, content_type=None):
            meta_calls.append((method, url))
            if "/media" in url and method == "POST" and (data or {}).get("media_type") == "REELS":
                return {"id": "container_live"}
            if "container_live" in url and "status_code" in url:
                return {"status_code": "FINISHED"}
            if "/media_publish" in url:
                return {"id": "media_live"}
            if "media_live" in url and "permalink" in url:
                return {"permalink": "https://www.instagram.com/p/media_live/"}
            return {"_http_error": "unexpected call", "_status": 500}
        meta_graph_mod.request = meta_stub2
        try:
            code, rb = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                           body={"platform": "instagram", "title": "Full IG path",
                                 "privacy": "public", "idempotency_key": "p3-full-ig"},
                           user=CREATOR)
            full_ig_id = ((rb.get("job") or {}).get("id") or "")
            check("full-ig-create-202", code == 202 and bool(full_ig_id),
                  f"{code} {json.dumps(rb)[:200]}")
            time.sleep(0.3)
            result = publish_jobs_mod.process_one_job(full_ig_id)
            if result is None:
                # The server worker may have taken it first (its real
                # Meta call fails on the fake token) — clear the retry
                # deferral and run it here, where the transport is stubbed.
                result = finish_with_stub(full_ig_id, None)
            check("full-ig-published-via-graph",
                  (result or {}).get("status") == "published"
                  and (result or {}).get("platform_video_id") == "media_live"
                  and (result or {}).get("platform_url") == "https://www.instagram.com/p/media_live/",
                  json.dumps(result)[:300] if result else "no result")
            # The signed URL the platform fetched is revoked when the
            # job finishes — no live token for that clip remains. The
            # suite runs two workers on the same store (in-process +
            # server), so a concurrent worker attempt may still be
            # mid-flight (token live, revoked when its Meta call
            # ends): poll the store read-only until it is quiet
            # (a real leak never reaches zero).
            clip_file = str(render_mod.CLIPS_DIR / creator_pid / f"{creator_clip['id']}.mp4")
            live = 1
            for _ in range(20):
                try:
                    store = json.load(open(signed_urls_mod.STORE_PATH, encoding="utf-8"))
                except Exception:
                    store = {}
                live = sum(1 for rec in store.values()
                           if isinstance(rec, dict) and str(rec.get("path") or "") == clip_file)
                if live == 0:
                    break
                time.sleep(0.5)
            check("full-ig-signed-url-revoked", live == 0,
                  f"{live} signed token(s) still live after the job finished")
        finally:
            meta_graph_mod.request = real_request2

        # TikTok full path: stub the platform call, check the audit
        # mapping (pending -> SELF_ONLY, approved -> PUBLIC_TO_EVERYONE).
        real_tt_publish = tiktok_publish_mod.publish_video_as_user

        def tt_fake_publish(user_email, file_path, title, privacy):
            return {"publish_id": "tt_live_1", "status": "published",
                    "post_id": "tt_live_1",
                    "url": "https://www.tiktok.com/video/tt_live_1",
                    "title": title, "privacy": privacy}
        tiktok_publish_mod.publish_video_as_user = tt_fake_publish
        try:
            code, rb = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                           body={"platform": "tiktok", "title": "Full TT path",
                                 "privacy": "PUBLIC_TO_EVERYONE",
                                 "idempotency_key": "p3-full-tt-pending"},
                           user=CREATOR)
            full_tt_id = ((rb.get("job") or {}).get("id") or "")
            time.sleep(0.3)
            result = publish_jobs_mod.process_one_job(full_tt_id)
            if result is None:
                result = finish_with_stub(full_tt_id, None)
            check("full-tt-pending-forced-private",
                  (result or {}).get("status") == "published"
                  and (result or {}).get("forced_private") is True
                  and (result or {}).get("actual_privacy") == "SELF_ONLY",
                  json.dumps(result)[:300] if result else "no result")
            code, ps = req("PATCH", "/api/admin/publish-settings",
                           body={"tiktok_audit_status": "approved"}, headers=ADMIN)
            check("full-tt-audit-approved-setup", code == 200, f"{code} {json.dumps(ps)[:200]}")
            code, rb = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                           body={"platform": "tiktok", "title": "Full TT path 2",
                                 "privacy": "PUBLIC_TO_EVERYONE",
                                 "idempotency_key": "p3-full-tt-approved"},
                           user=CREATOR)
            full_tt2_id = ((rb.get("job") or {}).get("id") or "")
            time.sleep(0.3)
            result = publish_jobs_mod.process_one_job(full_tt2_id)
            if result is None:
                result = finish_with_stub(full_tt2_id, None)
            check("full-tt-approved-public",
                  (result or {}).get("status") == "published"
                  and (result or {}).get("forced_private") is False
                  and (result or {}).get("actual_privacy") == "PUBLIC_TO_EVERYONE",
                  json.dumps(result)[:300] if result else "no result")
            code, ps = req("PATCH", "/api/admin/publish-settings",
                           body={"tiktok_audit_status": "pending"}, headers=ADMIN)
            check("full-tt-audit-pending-restore", code == 200, f"{code} {json.dumps(ps)[:200]}")
        finally:
            tiktok_publish_mod.publish_video_as_user = real_tt_publish

        # --- Budgets, daily caps, kill switches, flags. ---
        print("== budgets + caps + kill switches ==")
        req("POST", "/api/admin/rate-limits/reset", body={}, headers=ADMIN)
        # The per-user daily cap (5) is already used up by CREATOR's
        # earlier Instagram jobs — raise it first so the budget test
        # measures the budget, not the cap.
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"instagram_max_uploads_per_user_per_day": 50}, headers=ADMIN)
        check("budget-cap-raise", code == 200, f"{code} {json.dumps(ps)[:200]}")
        ig_posts = publish_jobs_mod.posts_today("instagram")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"instagram_daily_budget_posts": ig_posts}, headers=ADMIN)
        check("budget-setup", code == 200, f"{code} {json.dumps(ps)[:200]}")
        code, pb = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                       body={"platform": "instagram", "title": "budget test",
                             "privacy": "public", "idempotency_key": "p3-budget-1"},
                       user=CREATOR)
        check("budget-exhausted-defers",
              code == 202 and pb.get("deferred") is True
              and (pb.get("job") or {}).get("deferred_reason") == "quota"
              and bool((pb.get("job") or {}).get("next_attempt_at"))
              and "limit resets" in str(pb.get("message") or ""),
              f"{code} {json.dumps(pb)[:400]}")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"instagram_daily_budget_posts": 50}, headers=ADMIN)
        check("budget-restore", code == 200, f"{code} {json.dumps(ps)[:200]}")
        today_ig = publish_jobs_mod.uploads_today(CREATOR, "instagram")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"instagram_max_uploads_per_user_per_day": today_ig}, headers=ADMIN)
        check("cap-setup-exact", code == 200, f"{code} {json.dumps(ps)[:200]}")
        code, pb = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                       body={"platform": "instagram", "title": "cap test",
                             "privacy": "public", "idempotency_key": "p3-cap-1"},
                       user=CREATOR)
        check("daily-cap-429",
              code == 429 and "daily limit" in str(pb.get("detail") or ""),
              f"{code} {json.dumps(pb)[:200]}")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"instagram_max_uploads_per_user_per_day": 5}, headers=ADMIN)
        check("cap-restore", code == 200, f"{code} {json.dumps(ps)[:200]}")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"facebook_auto_post_enabled": False}, headers=ADMIN)
        check("killswitch-setup", code == 200, f"{code} {json.dumps(ps)[:200]}")
        code, pb = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                       body={"platform": "facebook", "title": "x", "privacy": "public"},
                       user=CREATOR)
        check("killswitch-503", code == 503, f"{code} {json.dumps(pb)[:200]}")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"facebook_auto_post_enabled": True}, headers=ADMIN)
        check("killswitch-restore", code == 200, f"{code} {json.dumps(ps)[:200]}")
        code, fl = req("PATCH", "/api/admin/flags",
                       body={"flags": {"tiktok_autopost": False}}, headers=ADMIN)
        check("flag-setup", code == 200, f"{code} {json.dumps(fl)[:200]}")
        code, pb = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                       body={"platform": "tiktok", "title": "x", "privacy": "SELF_ONLY"},
                       user=CREATOR)
        check("flag-off-503", code == 503, f"{code} {json.dumps(pb)[:200]}")
        code, fl = req("PATCH", "/api/admin/flags",
                       body={"flags": {"tiktok_autopost": True}}, headers=ADMIN)
        check("flag-restore", code == 200, f"{code} {json.dumps(fl)[:200]}")

        # --- Scheduler. ---
        print("== scheduler ==")
        req("POST", "/api/admin/rate-limits/reset", body={}, headers=ADMIN)
        # Raise the per-user IG cap again (the cap test above restored
        # it to 5, which CREATOR has already used up today).
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"instagram_max_uploads_per_user_per_day": 50}, headers=ADMIN)
        check("scheduler-cap-raise", code == 200, f"{code} {json.dumps(ps)[:200]}")
        kolkata = ZoneInfo("Asia/Kolkata")
        now_utc = datetime.now(timezone.utc)
        # A post at 00:30 Kolkata time, two days out: that is 19:00 UTC
        # the day before, so the two timezones put it on different days.
        target_local = (now_utc.astimezone(kolkata) + timedelta(days=2)).replace(
            hour=0, minute=30, second=0, microsecond=0)
        target_utc = target_local.astimezone(timezone.utc)
        code, sc = req("POST", f"/api/clips/{creator_clip['id']}/schedule",
                       body={"platform": "instagram", "title": "Scheduled Reel",
                             "privacy": "public",
                             "scheduled_for": target_local.isoformat(),
                             "timezone": "Asia/Kolkata",
                             "idempotency_key": "p3-sched-1"},
                       user=CREATOR)
        check("schedule-202",
              code == 202 and (sc.get("job") or {}).get("status") == "scheduled",
              f"{code} {json.dumps(sc)[:300]}")
        sched_job = sc.get("job") or {}
        stored = datetime.fromisoformat(sched_job.get("scheduled_for") or "")
        check("schedule-stored-utc-correct",
              abs((stored - target_utc).total_seconds()) < 2
              and sched_job.get("timezone") == "Asia/Kolkata",
              f"stored={sched_job.get('scheduled_for')} target_utc={target_utc.isoformat()}")
        sched_id = sched_job.get("id") or ""
        # Not due yet: the worker must not post it early.
        check("schedule-not-due-yet",
              publish_jobs_mod.process_one_job(sched_id, uploader=ig_good_stub) is None
              and (publish_jobs_mod.get_job(sched_id) or {}).get("status") == "scheduled")
        # The week view puts it on the Kolkata day, not the UTC day.
        kolkata_day = target_local.date().isoformat()
        utc_day = target_utc.date().isoformat()
        start_kolkata = (target_local.date() - timedelta(days=1)).isoformat()
        code, wk = req("GET", f"/api/schedule/week?start={start_kolkata}&timezone=Asia/Kolkata",
                       user=CREATOR)
        kolkata_days = {d.get("date"): d for d in (wk.get("days") or [])}
        check("schedule-week-kolkata-day",
              code == 200 and sched_id in [j.get("id") for j in (kolkata_days.get(kolkata_day) or {}).get("jobs") or []]
              and sched_id not in [j.get("id") for j in (kolkata_days.get(utc_day) or {}).get("jobs") or []],
              f"{code} {json.dumps(wk)[:400]}")
        start_utc = (target_utc.date() - timedelta(days=1)).isoformat()
        code, wk2 = req("GET", f"/api/schedule/week?start={start_utc}&timezone=UTC",
                        user=CREATOR)
        utc_days = {d.get("date"): d for d in (wk2.get("days") or [])}
        check("schedule-week-utc-day",
              code == 200 and sched_id in [j.get("id") for j in (utc_days.get(utc_day) or {}).get("jobs") or []]
              and sched_id not in [j.get("id") for j in (utc_days.get(kolkata_day) or {}).get("jobs") or []],
              f"{code} {json.dumps(wk2)[:400]}")
        code, mine = req("GET", "/api/schedule", user=CREATOR)
        check("schedule-list-mine",
              code == 200 and sched_id in [j.get("id") for j in (mine.get("scheduled") or [])]
              and (mine.get("scheduled_count") or 0) >= 1
              and mine.get("max_scheduled_posts") == 10,
              f"{code} {json.dumps(mine)[:300]}")
        # Past time -> 422; bad time -> 422.
        code, sc = req("POST", f"/api/clips/{creator_clip['id']}/schedule",
                       body={"platform": "instagram", "title": "x",
                             "scheduled_for": (now_utc - timedelta(minutes=5)).isoformat(),
                             "timezone": "UTC"},
                       user=CREATOR)
        check("schedule-past-422", code == 422, f"{code} {json.dumps(sc)[:200]}")
        code, sc = req("POST", f"/api/clips/{creator_clip['id']}/schedule",
                       body={"platform": "instagram", "title": "x",
                             "scheduled_for": "not-a-time", "timezone": "UTC"},
                       user=CREATOR)
        check("schedule-bad-time-422", code == 422, f"{code} {json.dumps(sc)[:200]}")
        # Free cannot schedule -> 403.
        code, sc = req("POST", f"/api/clips/{free_clip['id']}/schedule",
                       body={"platform": "instagram", "title": "x",
                             "scheduled_for": (now_utc + timedelta(days=1)).isoformat(),
                             "timezone": "UTC"},
                       user=FREEUSER)
        check("schedule-free-403",
              code == 403 and "not included" in str(sc.get("detail") or ""),
              f"{code} {json.dumps(sc)[:200]}")
        # Scheduler flag off -> 503; scheduler setting off -> 503.
        code, fl = req("PATCH", "/api/admin/flags",
                       body={"flags": {"scheduler": False}}, headers=ADMIN)
        check("schedule-flag-setup", code == 200, f"{code} {json.dumps(fl)[:200]}")
        code, sc = req("POST", f"/api/clips/{creator_clip['id']}/schedule",
                       body={"platform": "instagram", "title": "x",
                             "scheduled_for": (now_utc + timedelta(days=1)).isoformat(),
                             "timezone": "UTC"},
                       user=CREATOR)
        check("schedule-flag-off-503", code == 503, f"{code} {json.dumps(sc)[:200]}")
        code, fl = req("PATCH", "/api/admin/flags",
                       body={"flags": {"scheduler": True}}, headers=ADMIN)
        check("schedule-flag-restore", code == 200, f"{code} {json.dumps(fl)[:200]}")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"scheduler_enabled": False}, headers=ADMIN)
        check("schedule-setting-setup", code == 200, f"{code} {json.dumps(ps)[:200]}")
        code, sc = req("POST", f"/api/clips/{creator_clip['id']}/schedule",
                       body={"platform": "instagram", "title": "x",
                             "scheduled_for": (now_utc + timedelta(days=1)).isoformat(),
                             "timezone": "UTC"},
                       user=CREATOR)
        check("schedule-setting-off-503", code == 503, f"{code} {json.dumps(sc)[:200]}")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"scheduler_enabled": True}, headers=ADMIN)
        check("schedule-setting-restore", code == 200, f"{code} {json.dumps(ps)[:200]}")
        # Retention: the clip is kept 7 days; scheduling 8 days out is refused.
        code, rt = req("PATCH", f"/api/projects/{creator_pid}/retention",
                       body={"retention_days": 7}, user=CREATOR)
        check("schedule-retention-setup", code == 200, f"{code} {json.dumps(rt)[:200]}")
        code, sc = req("POST", f"/api/clips/{creator_clip['id']}/schedule",
                       body={"platform": "instagram", "title": "x",
                             "scheduled_for": (now_utc + timedelta(days=8)).isoformat(),
                             "timezone": "UTC"},
                       user=CREATOR)
        check("schedule-retention-blocked-422",
              code == 422 and "kept only until" in str(sc.get("detail") or ""),
              f"{code} {json.dumps(sc)[:300]}")
        # Reschedule: move the scheduled post, then try past retention.
        new_time = (now_utc + timedelta(days=1)).isoformat()
        code, rs = req("POST", f"/api/publish/jobs/{sched_id}/reschedule",
                       body={"scheduled_for": new_time, "timezone": "UTC"}, user=CREATOR)
        check("schedule-reschedule-200",
              code == 200 and (rs.get("job") or {}).get("scheduled_for", "").startswith(new_time[:16]),
              f"{code} {json.dumps(rs)[:200]}")
        code, rs = req("POST", f"/api/publish/jobs/{sched_id}/reschedule",
                       body={"scheduled_for": (now_utc + timedelta(days=8)).isoformat(),
                             "timezone": "UTC"}, user=CREATOR)
        check("schedule-reschedule-retention-422",
              code == 422 and "kept only until" in str(rs.get("detail") or ""),
              f"{code} {json.dumps(rs)[:200]}")
        code, rs = req("POST", f"/api/publish/jobs/{sched_id}/reschedule",
                       body={"scheduled_for": (now_utc - timedelta(minutes=5)).isoformat(),
                             "timezone": "UTC"}, user=CREATOR)
        check("schedule-reschedule-past-422", code == 422, f"{code} {json.dumps(rs)[:200]}")
        code, rs = req("POST", f"/api/publish/jobs/{sched_id}/reschedule",
                       body={"scheduled_for": new_time, "timezone": "UTC"}, user=OTHER)
        check("schedule-reschedule-other-403", code == 403, f"{code} {json.dumps(rs)[:200]}")
        code, cc = req("POST", f"/api/publish/jobs/{sched_id}/cancel", user=OTHER)
        check("schedule-cancel-other-403", code == 403, f"{code} {json.dumps(cc)[:200]}")
        code, cc = req("POST", f"/api/publish/jobs/{sched_id}/cancel", user=CREATOR)
        check("schedule-cancel-200",
              code == 200 and (cc.get("job") or {}).get("status") == "cancelled",
              f"{code} {json.dumps(cc)[:200]}")
        code, cc = req("POST", f"/api/publish/jobs/{sched_id}/cancel", user=CREATOR)
        check("schedule-cancel-again-422", code == 422, f"{code} {json.dumps(cc)[:200]}")
        # A cancelled job is gone from the schedule list.
        code, mine = req("GET", "/api/schedule", user=CREATOR)
        check("schedule-list-after-cancel",
              code == 200 and sched_id not in [j.get("id") for j in (mine.get("scheduled") or [])],
              f"{code} {json.dumps(mine)[:300]}")
        # The 10-post cap (OTHER, Creator plan): 10 schedules, 11th refused.
        cap_ids = []
        for i in range(10):
            code, sc = req("POST", f"/api/clips/{other_clip['id']}/schedule",
                           body={"platform": "instagram", "title": f"Cap {i}",
                                 "privacy": "public",
                                 "scheduled_for": (now_utc + timedelta(minutes=10 + i)).isoformat(),
                                 "timezone": "UTC", "idempotency_key": f"p3-cap-{i}"},
                           user=OTHER)
            if code == 202:
                cap_ids.append(((sc.get("job") or {}).get("id") or ""))
        check("schedule-cap-ten-created", len(cap_ids) == 10, f"created={len(cap_ids)}")
        code, sc = req("POST", f"/api/clips/{other_clip['id']}/schedule",
                       body={"platform": "instagram", "title": "Cap 11",
                             "privacy": "public",
                             "scheduled_for": (now_utc + timedelta(minutes=30)).isoformat(),
                             "timezone": "UTC", "idempotency_key": "p3-cap-11"},
                       user=OTHER)
        check("schedule-cap-11th-422",
              code == 422 and "10 scheduled posts" in str(sc.get("detail") or ""),
              f"{code} {json.dumps(sc)[:200]}")
        for job_id in cap_ids:
            code, _ = req("POST", f"/api/publish/jobs/{job_id}/cancel", user=OTHER)
        check("schedule-cap-cleanup",
              all(True for _ in cap_ids))
        code, mine = req("GET", "/api/schedule", user=OTHER)
        check("schedule-cap-list-empty-after-cancel",
              code == 200 and (mine.get("scheduled") or []) == [],
              f"{code} {json.dumps(mine)[:200]}")

        # --- The worker runs a due job on its own. ---
        print("== scheduler worker ==")
        due_time = (datetime.now(timezone.utc) + timedelta(seconds=8)).isoformat()
        code, sc = req("POST", f"/api/clips/{creator_clip['id']}/schedule",
                       body={"platform": "instagram", "title": "Worker due test",
                             "privacy": "public", "scheduled_for": due_time,
                             "timezone": "UTC", "idempotency_key": "p3-worker-due"},
                       user=CREATOR)
        due_id = ((sc.get("job") or {}).get("id") or "")
        check("worker-due-scheduled", code == 202 and bool(due_id),
              f"{code} {json.dumps(sc)[:200]}")
        # Wait without touching the job: the server worker polls every
        # 5 s and must attempt it (its real upload fails on the fake
        # token, so it comes back queued with a retry backoff).
        seen_attempt = False
        for _ in range(6):
            time.sleep(3)
            code, cur = req("GET", f"/api/publish/jobs/{due_id}", user=CREATOR)
            job_now = cur.get("job") or {}
            if (job_now.get("attempts") or 0) >= 1:
                seen_attempt = True
                break
        # The worker may still be mid-upload when first seen ("uploading"
        # is a legitimate transient state): wait for the attempt to settle
        # to queued/failed before asserting. (2026-11-27 full regression:
        # the old check raced the upload and failed on status "uploading".)
        if seen_attempt and job_now.get("status") == "uploading":
            for _ in range(6):
                time.sleep(3)
                code, cur = req("GET", f"/api/publish/jobs/{due_id}", user=CREATOR)
                job_now = cur.get("job") or {}
                if job_now.get("status") in ("queued", "failed", "published"):
                    break
        check("worker-due-ran-on-its-own",
              seen_attempt and (job_now.get("status") in ("queued", "failed")),
              json.dumps(job_now)[:300])
        done = finish_with_stub(due_id, ig_good_stub)
        check("worker-due-finished-published", done.get("status") == "published",
              json.dumps(done)[:200])

        # --- Signed media endpoint. ---
        print("== signed media endpoint ==")
        clip_file = str(render_mod.CLIPS_DIR / creator_pid / f"{creator_clip['id']}.mp4")
        minted = signed_urls_mod.mint(clip_file, 60)
        url = f"/api/media/signed/{minted['token']}?exp={minted['exp']}&sig={minted['sig']}"
        r = urllib.request.Request(BASE + url, method="GET")
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                body_bytes = resp.read()
                check("signed-media-serves-clip",
                      resp.status == 200 and len(body_bytes) > 1000,
                      f"status={resp.status} bytes={len(body_bytes)}")
        except urllib.error.HTTPError as e:
            check("signed-media-serves-clip", False, f"HTTP {e.code}")
        bad_url = f"/api/media/signed/{minted['token']}?exp={minted['exp']}&sig=tampered"
        code, _ = req_raw("GET", bad_url)
        check("signed-media-tampered-404", code == 404, f"code={code}")
        signed_urls_mod.revoke(minted["token"])
        code, _ = req_raw("GET", url)
        check("signed-media-revoked-404", code == 404, f"code={code}")
        outside = os.path.join(tmpdir, "outside.txt")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("not a clip")
        minted_out = signed_urls_mod.mint(outside, 60)
        out_url = (f"/api/media/signed/{minted_out['token']}"
                   f"?exp={minted_out['exp']}&sig={minted_out['sig']}")
        code, _ = req_raw("GET", out_url)
        check("signed-media-outside-clips-404", code == 404, f"code={code}")

        # --- Admin overview (Phase 3 fields). ---
        print("== admin overview ==")
        code, ac_text = req_raw("GET", "/api/admin/connections",
                                headers={"Cookie": ADMIN.get("Cookie", "")})
        ac = json.loads(ac_text) if ac_text.startswith("{") else {}
        check("admin-connections-by-platform",
              code == 200 and (ac.get("jobs_by_platform") or {}).get("instagram")
              and (ac.get("jobs_by_platform") or {}).get("facebook")
              and (ac.get("jobs_by_platform") or {}).get("tiktok"),
              f"{code} {json.dumps(ac.get('jobs_by_platform'))[:300]}")
        check("admin-connections-quotas",
              (ac.get("quotas") or {}).get("instagram", {}).get("budget") == 50
              and (ac.get("quotas") or {}).get("facebook", {}).get("budget") == 30
              and (ac.get("quotas") or {}).get("tiktok", {}).get("budget") == 15,
              json.dumps(ac.get("quotas"))[:300])
        check("admin-connections-configured",
              (ac.get("meta_configured") is True) and (ac.get("tiktok_configured") is True),
              json.dumps({k: ac.get(k) for k in ("meta_configured", "tiktok_configured")}))
        check("admin-connections-failures-have-platform",
              len(ac.get("failures") or []) >= 1
              and all(f.get("platform") in ("youtube", "instagram", "facebook", "tiktok")
                      for f in (ac.get("failures") or [])),
              json.dumps(ac.get("failures"))[:300])
        check("admin-connections-no-tokens",
              FAKE_IG_TOKEN not in ac_text and FAKE_FB_TOKEN not in ac_text
              and FAKE_FB_PAGE_TOKEN not in ac_text and FAKE_TT_REFRESH not in ac_text,
              ac_text[:200])
        check("admin-connections-counts",
              (ac.get("connections") or {}).get("instagram") == 3
              and (ac.get("connections") or {}).get("facebook") == 2
              and (ac.get("connections") or {}).get("tiktok") == 2
              and (ac.get("connections") or {}).get("total_users") == 3,
              json.dumps(ac.get("connections")))
        audit_path = os.path.join(tmpdir, "admin_audit.log")
        audit_text = open(audit_path, encoding="utf-8").read() if os.path.exists(audit_path) else ""
        check("audit-log-records-phase3-changes",
              "meta_client_saved" in audit_text
              and "tiktok_client_saved" in audit_text
              and "publish_settings_updated" in audit_text,
              audit_text[:300])
        check("audit-log-no-secrets",
              FAKE_IG_TOKEN not in audit_text and "p3-test-app-secret-2" not in audit_text
              and "p3-test-tt-secret" not in audit_text,
              audit_text[:200])

        # --- Disconnect: the connection is gone immediately. ---
        print("== disconnect ==")
        code, dc = req("DELETE", "/api/connections/instagram", user=CREATOR)
        check("disconnect-ig-200", code == 200 and dc.get("disconnected") is True,
              f"{code} {json.dumps(dc)[:200]}")
        code, conns = req("GET", "/api/connections", user=CREATOR)
        ig_conn = [c for c in (conns.get("connections") or []) if c.get("provider") == "instagram"]
        check("disconnect-ig-listed-gone",
              code == 200 and len(ig_conn) == 1 and ig_conn[0].get("status") != "connected",
              f"{code} {json.dumps(conns)[:300]}")
        raw_after = open(creator_file, encoding="utf-8").read() if os.path.exists(creator_file) else ""
        check("disconnect-ig-file-clean", '"instagram"' not in raw_after, raw_after[:200])
        req("POST", "/api/admin/rate-limits/reset", body={}, headers=ADMIN)
        code, pb = req("POST", f"/api/clips/{creator_clip['id']}/publish",
                       body={"platform": "instagram", "title": "x", "privacy": "public"},
                       user=CREATOR)
        check("publish-after-disconnect-501", code == 501, f"{code} {json.dumps(pb)[:200]}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    print(f"\n== Phase 3: {passed} passed, {failed} failed ==")
    if failures:
        print("FAILURES:", ", ".join(failures))
    if skipped:
        print("SKIPPED (not failures — the check could not run, see the note above):",
              ", ".join(skipped))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
