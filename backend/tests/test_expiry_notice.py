"""2-day auto-expiry notice tests (2026-11-25).

Own uvicorn on :8167 (ADMIN_TOKEN=<redacted>
all data dirs pointed at temp dirs — nothing here touches the live
backend/data/ files or the live dev servers).

Covers:
- Countdown labels from the sweeper's own expires_at (same parser):
  2 days -> "Deletes in 2 days", under 1 day -> hours,
  under 1 hour -> "Expires in less than 1 hour",
  expired -> "Expired", Permanent (None) -> "Never auto-deletes".
- Warning fires at exactly 2 days before expiry, not at 3 days,
  not for expired projects, never for Permanent.
- In-app notice appears (bell, GET /api/notifications) with type
  "expiry" and the project link; email path exercised with a fake
  mailer (no real emails) -> email_status "sent"; with SMTP
  unconfigured -> honest "skipped-no-smtp".
- Dedupe: a second sweep run does not re-warn (already_warned=1,
  still one notification); extending retention re-arms the warning
  for the new expiry; a project with no owner email is skipped.
- Deletion STILL happens on schedule after the warning (warn, then
  advance past expiry, sweep deletes the warned project) — proven
  in-process; over HTTP the API forbids a 0-day retention (ge=1),
  so expiry cannot be forced to "now" through the live endpoint,
  and the HTTP test instead proves the warning sweep never deletes
  the warned project early.
- HTTP end to end on a real server: upload on a 2-day-retention
  plan -> admin sweep warns -> bell shows it -> second sweep does
  not re-warn -> warned project still present;
  Permanent (Enterprise) never warned/deleted.

Run: python3 tests/test_expiry_notice.py   (from backend/)
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8167
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"
VIDEO = BACKEND / "tests" / "media" / "test_en.mp4"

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


def req(method, path, body=None, headers=None, base=BASE):
    r = urllib.request.Request(base + path, method=method)
    if body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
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


def req_upload(email, path):
    boundary = "----shortsage-expiry-test-boundary"
    data = Path(path).read_bytes()
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"test-video.mp4\"\r\nContent-Type: video/mp4\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    r = urllib.request.Request(BASE + "/api/upload", method="POST", data=body)
    r.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    r.add_header("X-User-Email", email)
    try:
        with urllib.request.urlopen(r, timeout=180) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"raw": e.read().decode(errors="replace")[:300]}
    except Exception as e:
        return 0, {"error": str(e)}


def user_headers(email):
    return {"X-User-Email": email}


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
            cookie = next((v for k, v in resp.headers.items() if k.lower() == "set-cookie"), "")
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


def kill_stale_server(port):
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return
    for line in out.splitlines():
        if f":{port}" not in line or "pid=" not in line:
            continue
        try:
            pid = int(line.split("pid=")[1].split(",")[0])
            os.kill(pid, 15)
        except Exception:
            pass
    time.sleep(1)


def wait_for_free_port_range(lo=8130, hi=8166, timeout=120):
    waited = 0
    while waited < timeout:
        try:
            out = subprocess.run(["ss", "-tln"], capture_output=True, text=True, timeout=10).stdout
        except Exception:
            return True
        busy = [ln for ln in out.splitlines()
                if any(f":{p} " in ln or f":{p}\t" in ln for p in range(lo, hi + 1))]
        if not busy:
            return True
        print(f"  .. waiting for sibling test server to finish ({len(busy)} ports busy)")
        time.sleep(10)
        waited += 10
    return False


def seed_plans(path):
    """Standard four + a 2-day flex plan (the warning window) that
    can also be shortened to 0 days to force expiry on demand."""
    base = {"price_inr": 0, "price_usd": 0.0, "yearly_discount_pct": 20,
            "yearly_price_inr": None, "yearly_price_usd": None, "yearly_enabled": False,
            "minutes_monthly": 30, "clips_per_month": 10, "clips_per_video": 3,
            "max_duration_min": 15, "max_file_mb": 500, "storage_gb": 2,
            "retention_days": 7, "retention_options": [7],
            "quality": "720x1280", "watermark": True, "translation": False,
            "seats": 1, "enabled": True, "features": ["test plan"]}

    def plan(slug, name, **over):
        d = dict(base)
        d.update({"slug": slug, "name": name})
        d.update(over)
        return d

    plans = [
        plan("starter", "Starter"),
        plan("creator", "Creator", price_inr=299, price_usd=4.99, yearly_enabled=True,
             minutes_monthly=180, clips_per_month=60, clips_per_video=5,
             max_duration_min=30, max_file_mb=1024, storage_gb=10,
             retention_days=30, retention_options=[7, 14, 30], quality="1080x1920"),
        plan("studio-pro", "Studio Pro", price_inr=799, price_usd=12.99, yearly_enabled=True,
             minutes_monthly=600, clips_per_month=200, clips_per_video=10,
             max_duration_min=60, max_file_mb=2048, storage_gb=50,
             retention_days=90, retention_options=[30, 60, 90, None], quality="2160x3840",
             watermark=False, translation=True),
        plan("enterprise", "Enterprise", price_inr=2499, price_usd=39.99, yearly_enabled=True,
             minutes_monthly=2000, clips_per_month=1000000, clips_per_video=20,
             max_duration_min=120, max_file_mb=5120, storage_gb=200,
             retention_days=None, retention_options=[30, 60, 90, 180, None],
             quality="2160x3840", watermark=False, translation=True, seats=5),
        plan("flex", "Flexible", storage_gb=10, minutes_monthly=180,
             retention_days=2, retention_options=[2, 0]),
    ]
    path.write_text(json.dumps({"version": 1, "plans": plans}, indent=2))


def main():
    global passed, failed
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-expiry-test-"))
    tmp_unit = tmp / "unit"
    tmp_api = tmp / "api"
    tmp_unit.mkdir(parents=True)
    tmp_api.mkdir(parents=True)
    print(f"== tmp data dir: {tmp} ==\n-- in-process unit tests --")

    # Env BEFORE importing app modules (module-level DATA_DIRs).
    # No SMTP config anywhere under tmp_unit -> the honest
    # "skipped-no-smtp" path; the fake-mailer test patches it.
    os.environ["SHORTSAGE_STORAGE_SWEEP_DATA_DIR"] = str(tmp_unit)
    os.environ["SHORTSAGE_NOTIFICATIONS_DATA_DIR"] = str(tmp_unit)
    os.environ["SHORTSAGE_EMAIL_DATA_DIR"] = str(tmp_unit)
    os.environ["SHORTSAGE_ADMIN_AUDIT_DATA_DIR"] = str(tmp_unit)
    os.environ["SHORTSAGE_PLANS_FILE"] = str(tmp_unit / "plans.json")
    seed_plans(tmp_unit / "plans.json")

    from app import expiry_notice as notice_mod  # noqa: E402
    from app import notifications as notif_mod  # noqa: E402
    from app import projects as projects_mod  # noqa: E402
    from app import storage_sweep as sweep_mod  # noqa: E402
    from app import email as email_mod  # noqa: E402

    now = datetime.now(timezone.utc)
    iso = lambda dt: dt.isoformat()  # noqa: E731

    # --- countdown labels (same expires_at the sweeper parses) --------
    check("countdown-permanent",
          notice_mod.countdown(None)["label"] == "Never auto-deletes"
          and notice_mod.countdown(None)["permanent"] is True)
    check("countdown-2-days",
          notice_mod.countdown(iso(now + timedelta(days=2)), now)["label"] == "Deletes in 2 days"
          and notice_mod.countdown(iso(now + timedelta(days=2)), now)["days_left"] == 2
          and notice_mod.countdown(iso(now + timedelta(days=2)), now)["urgency"] == "soon",
          str(notice_mod.countdown(iso(now + timedelta(days=2)), now)))
    check("countdown-3-days",
          notice_mod.countdown(iso(now + timedelta(days=3)), now)["label"] == "Deletes in 3 days"
          and notice_mod.countdown(iso(now + timedelta(days=3)), now)["urgency"] == "none")
    check("countdown-hours",
          notice_mod.countdown(iso(now + timedelta(hours=23)), now)["label"] == "Expires in 23 hours"
          and notice_mod.countdown(iso(now + timedelta(hours=23)), now)["urgency"] == "urgent")
    check("countdown-under-1-hour",
          notice_mod.countdown(iso(now + timedelta(minutes=30)), now)["label"] == "Expires in less than 1 hour")
    check("countdown-expired",
          notice_mod.countdown(iso(now - timedelta(hours=1)), now)["label"] == "Expired"
          and notice_mod.countdown(iso(now - timedelta(hours=1)), now)["expired"] is True)
    check("countdown-uses-sweeper-parser",
          notice_mod.countdown("not-a-date")["permanent"] is True)

    # --- warning fires at exactly 2 days, not at 3 ----------------------
    u = "u-expiry@test.com"

    def mk(pid, email, expires):
        p = projects_mod.create_project(pid, f"Exp {pid}", "creator",
                                        retention_days=30, user_email=email)
        if expires is None:
            p["expires_at"] = None
        else:
            p["expires_at"] = iso(expires)
        return p

    p_due = mk("p-due-1", u, now + timedelta(days=2))
    p_early = mk("p-early-1", u, now + timedelta(days=3))
    p_perm = mk("p-perm-1", u, None)
    p_exp = mk("p-exp-1", u, now - timedelta(hours=1))
    p_noemail = mk("p-noemail-1", None, now + timedelta(days=2))
    p_noemail["user_email"] = None
    due = notice_mod.find_due_projects(now)
    check("due-only-2-day-window",
          [p["id"] for p in due] == ["p-due-1"], str([p["id"] for p in due]))
    check("due-excludes-permanent-expired-early-noemail",
          all(x not in [p["id"] for p in due]
              for x in ("p-early-1", "p-perm-1", "p-exp-1", "p-noemail-1")))

    # --- in-app notice + honest no-SMTP status ---------------------------
    res = notice_mod.warn_due(now=now)
    check("warn-due-warns-one",
          [w["project_id"] for w in res["warned"]] == ["p-due-1"]
          and res["warned"][0]["label"] == "Deletes in 2 days", str(res))
    inbox = notif_mod.list_for(u)
    check("in-app-notice-appears",
          len(inbox) == 1 and inbox[0]["type"] == "expiry"
          and "auto-deletes" in inbox[0]["title"]
          and inbox[0]["link"] == "/dashboard/projects/p-due-1"
          and inbox[0]["email_status"] == "skipped-no-smtp", str(inbox))
    check("notice-body-names-expiry",
          "202" in inbox[0]["body"] and "Download" in inbox[0]["body"], inbox[0]["body"][:200])

    # --- dedupe: second run does not re-warn ----------------------------
    res2 = notice_mod.warn_due(now=now)
    check("second-run-no-rewarn",
          res2["warned"] == [] and res2["already_warned"] == 1, str(res2))
    check("still-one-notification", len(notif_mod.list_for(u)) == 1)

    # --- dry run warns nobody ---------------------------------------------
    p_dry = mk("p-dry-1", u, now + timedelta(days=2))
    res_dry = notice_mod.warn_due(now=now, dry_run=True)
    check("dry-run-would-warn",
          [w["project_id"] for w in res_dry["would_warn"]] == ["p-dry-1"], str(res_dry))
    check("dry-run-stores-nothing",
          len(notif_mod.list_for(u)) == 1
          and not notice_mod.was_warned("p-dry-1", p_dry["expires_at"]))
    projects_mod.delete_project("p-dry-1")

    # --- fake mailer: email attempted, status "sent", no real mail -------
    sent = []
    orig_configured = email_mod.smtp_configured
    orig_send = email_mod.send_email
    email_mod.smtp_configured = lambda: True  # type: ignore[method-assign]
    email_mod.send_email = lambda to, subject, body, html_body=None: sent.append(  # type: ignore[method-assign]
        {"to": to, "subject": subject, "body": body})
    try:
        p_mail = mk("p-mail-1", u, now + timedelta(days=2))
        r_mail = notice_mod.warn_project(p_mail, now=now)
        check("fake-mailer-sent",
              r_mail["email_status"] == "sent" and len(sent) == 1
              and sent[0]["to"] == u and "auto-deletes" in sent[0]["subject"]
              and "p-mail-1" not in sent[0]["subject"], str(sent))
        inbox2 = notif_mod.list_for(u)
        check("fake-mailer-row-says-sent",
              any(n["type"] == "expiry" and n["email_status"] == "sent" for n in inbox2),
              str([(n["type"], n["email_status"]) for n in inbox2]))
    finally:
        email_mod.smtp_configured = orig_configured
        email_mod.send_email = orig_send
    projects_mod.delete_project("p-mail-1")

    # --- extending retention re-arms the warning for the new expiry -------
    # New expiry must still sit inside the 2-day window (47h), with a
    # different expires_at value than the one already warned for.
    p_due["expires_at"] = iso(now + timedelta(hours=47))
    res3 = notice_mod.warn_due(now=now)
    check("retention-extended-rearms",
          [w["project_id"] for w in res3["warned"]] == ["p-due-1"], str(res3))
    check("rearm-adds-second-notice", len(notif_mod.list_for(u)) == 3)

    # --- sweep still deletes the warned project on its expiry date -------
    p_due["expires_at"] = iso(now - timedelta(minutes=1))
    swept = sweep_mod.sweep(now=now)
    check("sweep-result-has-warning-keys",
          "warned" in swept and "would_warn" in swept and "already_warned" in swept,
          str(sorted(swept.keys())))
    check("sweep-deletes-warned-project-on-expiry",
          {d["project_id"] for d in swept["deleted"]} == {"p-due-1", "p-exp-1"}
          and projects_mod.get_project("p-due-1") is None
          and projects_mod.get_project("p-exp-1") is None, str(swept))
    check("sweep-keeps-permanent-early-noemail",
          projects_mod.get_project("p-perm-1") is not None
          and projects_mod.get_project("p-early-1") is not None
          and projects_mod.get_project("p-noemail-1") is not None)

    # --- sweep dry run reports would_warn, warns nobody -------------------
    p_dry2 = mk("p-dry-2", u, now + timedelta(days=2))
    before = len(notif_mod.list_for(u))
    dry = sweep_mod.sweep(dry_run=True, now=now)
    check("sweep-dry-run-would-warn",
          [w["project_id"] for w in dry["would_warn"]] == ["p-dry-2"]
          and dry["would_delete"] == [], str(dry))
    check("sweep-dry-run-no-notice-stored", len(notif_mod.list_for(u)) == before)
    for pid in ("p-early-1", "p-perm-1", "p-noemail-1", "p-dry-2"):
        projects_mod.delete_project(pid)

    # ================= HTTP tests (own server :8167) ======================
    print("\n-- HTTP tests --")
    if not wait_for_free_port_range():
        check("no-sibling-test-server-running", False, "another suite holds test ports")
        return _finish()
    kill_stale_server(PORT)
    seed_plans(tmp_api / "plans.json")
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    for var in ("CREDITS", "SUBSCRIPTIONS", "FLAGS", "VERSIONS", "PAYMENTS",
                "CONNECTIONS", "YOUTUBE", "TIKTOK", "ADMIN_AUDIT", "ADMIN",
                "WATERMARK", "RATIOS", "CAPTIONS", "EMAIL", "RATE_LIMITS",
                "MAINTENANCE", "REFERRALS", "DEVICES",
                "AUTH_METHODS", "RECOVERY_PIN", "COUNTRY", "TURNSTILE",
                "AI_PROVIDERS", "CUSTOM_AI", "BETA", "PAGES", "SOCIAL",
                "NOTIFICATIONS", "ANTICHEAT", "STORAGE_SWEEP", "ALERTS",
                "USAGE_LIMITS", "TOPUPS"):
        env[f"SHORTSAGE_{var}_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_PLANS_FILE"] = str(tmp_api / "plans.json")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmp_api / "uploads")
    env["SHORTSAGE_STORAGE_SWEEP_ENABLED"] = "0"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        up = False
        for _ in range(60):
            code, _ = req("GET", "/api/health")
            if code == 200:
                up = True
                break
            time.sleep(1)
        check("server-up", up)
        if not up:
            return _finish()
        check("admin-login-cookie", admin_login())

        def set_plan(email, plan_slug):
            code, _ = req("POST", f"/api/admin/users/{email}/plan",
                          body={"plan_slug": plan_slug, "billing": "monthly"}, headers=ADMIN)
            return code == 200

        def grant(email, minutes=60):
            code, _ = req("POST", f"/api/admin/users/{email}/grant-minutes",
                          body={"minutes": minutes, "source": "promo", "expiry_days": 30,
                                "reason": "expiry test top-up"}, headers=ADMIN)
            return code == 200

        def reset_limits():
            code, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
            return code == 200

        uh = "u-http@test.com"
        ue = "u-http-perm@test.com"
        check("set-plan-flex", set_plan(uh, "flex"))
        check("set-plan-enterprise", set_plan(ue, "enterprise"))
        check("grant-http", grant(uh))
        check("grant-perm", grant(ue))
        reset_limits()

        # Upload on the 2-day plan: real project, expires in ~2 days.
        code, up1 = req_upload(uh, VIDEO)
        check("http-upload-2day-plan", code == 202, str(code) + str(up1)[:200])
        proj = (up1.get("project") or {}).get("id")
        code, got = req("GET", f"/api/projects/{proj}", headers=user_headers(uh))
        exp = (got or {}).get("expires_at")
        check("http-project-expires-in-2-days",
              code == 200 and exp is not None
              and 0 < (datetime.fromisoformat(exp) - datetime.now(timezone.utc)).total_seconds() <= 2 * 86400,
              str(exp))
        reset_limits()

        # Admin sweep warns it; the bell shows the notice.
        code, swept1 = req("POST", "/api/admin/storage/sweep", headers=ADMIN)
        check("http-sweep-warns-2day-project",
              code == 200 and [w["project_id"] for w in swept1.get("warned", [])] == [proj]
              and swept1.get("warned", [{}])[0].get("label") == "Deletes in 2 days",
              str(swept1)[:400])
        code, bell = req("GET", "/api/notifications", headers=user_headers(uh))
        notes = [n for n in (bell or {}).get("notifications", []) if n.get("type") == "expiry"]
        check("http-bell-shows-expiry-notice",
              code == 200 and len(notes) == 1
              and "auto-deletes" in notes[0]["title"]
              and notes[0]["link"] == f"/dashboard/projects/{proj}"
              and notes[0]["email_status"] == "skipped-no-smtp", str(notes)[:400])
        code, bell_other = req("GET", "/api/notifications", headers=user_headers(ue))
        check("http-notice-not-visible-to-other-user",
              all(n.get("type") != "expiry" for n in (bell_other or {}).get("notifications", [])))

        # Second sweep: no re-warning.
        code, swept2 = req("POST", "/api/admin/storage/sweep", headers=ADMIN)
        check("http-second-sweep-no-rewarn",
              code == 200 and swept2.get("warned") == []
              and swept2.get("already_warned") == 1, str(swept2)[:300])
        code, bell = req("GET", "/api/notifications", headers=user_headers(uh))
        check("http-still-one-notice",
              len([n for n in (bell or {}).get("notifications", []) if n.get("type") == "expiry"]) == 1)
        reset_limits()

        # The warning sweep must NOT delete the warned project early.
        code, _ = req("GET", f"/api/projects/{proj}", headers=user_headers(uh))
        check("http-warned-project-not-deleted-early", code == 200, str(code))

        # Permanent (Enterprise) upload: never warned, never deleted.
        code, up2 = req_upload(ue, VIDEO)
        check("http-permanent-upload", code == 202, str(code))
        proj_e = (up2.get("project") or {}).get("id")
        code, swept3 = req("POST", "/api/admin/storage/sweep", headers=ADMIN)
        check("http-sweep-never-warns-permanent",
              code == 200 and all(w["project_id"] != proj_e for w in swept3.get("warned", [])),
              str(swept3)[:300])
        code, _ = req("GET", f"/api/projects/{proj_e}", headers=user_headers(ue))
        check("http-permanent-project-kept", code == 200, str(code))
        reset_limits()

        # Deletion after the warning is proven in-process above
        # (warn, advance past expiry, sweep deletes): the API's
        # RetentionRequest forbids 0 days (ge=1), so expiry cannot be
        # forced to "now" over HTTP, and no fake clock is injected
        # into the live endpoint.
        code, _ = req("DELETE", f"/api/projects/{proj}", headers=user_headers(uh))
        check("cleanup-delete-warned", code == 200, str(code))
        code, _ = req("DELETE", f"/api/projects/{proj_e}", headers=user_headers(ue))
        check("cleanup-delete-permanent", code == 200, str(code))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    return _finish()


def _finish():
    print(f"\n== expiry notice: {passed} passed, {failed} failed ==")
    if failures:
        print("FAILURES:", ", ".join(failures))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
