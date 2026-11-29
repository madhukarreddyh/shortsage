"""Device fingerprint tests for ShortSage — rewritten 2026-11-28 for
the ANTI-CHEAT REDESIGN (user order 2026-11-27). Stdlib only — run
with the backend venv.

Starts a fresh uvicorn on port 8152 with every data dir pointed at a
temp dir and TEST-project Supabase env from the runner (never blanked
— an empty SUPABASE_* var would shadow it). Real users are created
via the Supabase Admin API and deleted afterwards.

The REDESIGN rule this suite proves (the old 403 device gate is
GONE and is never re-added): a second account on a device gets a
NOTICE, never a block. Login/register SUCCEED (200) and the session
carries ``device_notice`` ("This device is linked to another
ShortSage account. Request unbind to use it here."). The fingerprint
is the PRIMARY identifier (it survives clearing localStorage — a
match on the fingerprint alone still notices); the device ID is the
secondary signal. Only the SHA-256 HASH of a fingerprint is ever
stored, never the raw value. A second account can ask the admin to
unbind the device; only an admin unbind frees it.

Run (TEST env):
  set -a; source ~/workspace/.tmp/anticheat-test/supabase_test.env; set +a
  export SUPABASE_SERVICE_KEY="$SUPABASE_SERVICE_ROLE_KEY"
  backend/.venv/bin/python backend/tests/test_device_fingerprint.py
Exits 0 only when every check passes.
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

ROOT = Path(__file__).resolve().parent.parent  # backend/
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=False)

PORTS = (8152, 18152, 18153, 18154, 18155)
BASE = ["http://127.0.0.1:8152"]
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"
STRONG_PASSWORD = "Str0ng!Pass9"
PW = "Test@" + "".join(secrets.choice("482913576") for _ in range(8))
DEVICE_NOTICE = "This device is linked to another ShortSage account. Request unbind to use it here."
FP_A = "fp-test-aaaaaaaa-1111"
FP_B = "fp-test-bbbbbbbb-2222"
FP_C = "fp-test-cccccccc-3333"
FP_A_HASH = hashlib.sha256(FP_A.encode()).hexdigest()

TAG = secrets.token_hex(4)
EMAIL_ALICE = f"shortsage-test-device-{TAG}a@gmail.com"
EMAIL_BOB = f"shortsage-test-device-{TAG}b@gmail.com"
EMAIL_CAROL = f"shortsage-test-device-{TAG}c@gmail.com"
EMAIL_DAVE = f"shortsage-test-device-{TAG}d@gmail.com"
EMAIL_ERIN = f"shortsage-test-device-{TAG}e@gmail.com"
EMAIL_GRACE = f"shortsage-test-device-{TAG}g@gmail.com"
EMAIL_HEIDI = f"shortsage-test-device-{TAG}h@gmail.com"
EMAIL_FRANK = f"shortsage-test-device-{TAG}f@gmail.com"
GHOST = f"shortsage-test-device-{TAG}-ghost@gmail.com"
DEV_ALICE = "fp-dev-alice-1"
DEV_BOB = "fp-dev-bob-1"
DEV_DAVE = "fp-dev-dave-9"
DEV_ERIN = "fp-dev-erin-1"
DEV_GRACE = "fp-dev-grace-1"
DEV_FRANK = "fp-dev-frank-1"

_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_RATE_LIMITS_DATA_DIR",
    "SHORTSAGE_PUBLISH_JOBS_DATA_DIR", "SHORTSAGE_PUBLISH_SETTINGS_DATA_DIR",
    "SHORTSAGE_QUOTA_DATA_DIR",
    "SHORTSAGE_RATIOS_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
    "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_UPLOADS_DIR",
]

CHECKS = 0
FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def _admin_credential_json() -> str:
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE[0] + "/api/admin/login", data=data, method="POST",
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


def req(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    r = urllib.request.Request(BASE[0] + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except Exception as e:
        return 0, json.dumps({"error": str(e)})


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def reset_rate_limits() -> None:
    status, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    if status != 200:
        print(f"    (rate-limit reset answered {status} — continuing)")


_ip_counter = [100]


def next_ip() -> str:
    _ip_counter[0] += 1
    return f"203.0.113.{_ip_counter[0]}"


def login(email: str, password: str, device_id: str | None, fingerprint: str | None):
    """Login after clearing the generic limiter bucket, from a fresh
    TEST-NET IP each time so one account's attempts never leak into
    another's. Returns (status, body dict)."""
    reset_rate_limits()
    headers = {"X-Forwarded-For": next_ip()}
    if device_id:
        headers["X-Device-Id"] = device_id
    body = {"email": email, "password": password}
    if fingerprint:
        body["device_fingerprint"] = fingerprint
    status, text = req("POST", "/api/auth/login", body, headers)
    return status, body_json(text)


def register(email: str, device_id: str | None, fingerprint: str | None):
    reset_rate_limits()
    headers = {"X-Forwarded-For": next_ip()}
    if device_id:
        headers["X-Device-Id"] = device_id
    body = {"name": "Test", "email": email, "password": STRONG_PASSWORD,
            "pin": "1234", "agreed_to_terms": True}
    if fingerprint:
        body["device_fingerprint"] = fingerprint
    status, text = req("POST", "/api/auth/register", body, headers)
    return status, body_json(text)


def notice_of(session: dict) -> dict | None:
    notice = session.get("device_notice")
    return notice if isinstance(notice, dict) else None


def main() -> int:
    from app import supabase_auth as sb

    if not sb.service_configured():
        print("FAIL: Supabase service key not configured (TEST env).")
        return 1

    created_ids: list[str] = []
    created_emails: list[str] = []
    try:
        for u in sb.admin_list_all_users():
            em = (u.get("email") or "")
            if em.startswith("shortsage-test-device-"):
                sb.delete_user(u["id"])
                print(f"(cleaned up leftover test user {em[:30]}...)")
    except Exception as exc:
        print(f"FAIL: could not list Supabase users for cleanup: {exc}")
        return 1

    live_data = ROOT / "data"
    live_devices = live_data / "devices.json"
    devices_existed_before = live_devices.exists()

    tmpdir = Path(tempfile.mkdtemp(prefix="device_fp_"))
    # Email verification OFF in the temp server, so register
    # auto-confirms and returns a session (the login path marks the
    # account verified the same way). Stored under "auth_methods" in
    # admin_settings.json (SHORTSAGE_AUTH_METHODS_DATA_DIR).
    (tmpdir / "admin_settings.json").write_text(json.dumps({
        "auth_methods": {"email_verification_enabled": False,
                         "pin_enabled": True, "google_login_enabled": True},
    }), encoding="utf-8")

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        if not env.get(var):
            env.pop(var, None)
    for var in _DATA_DIR_VARS:
        env[var] = str(tmpdir)

    proc = None
    server_log = tmpdir / "uvicorn.log"
    log_f = open(server_log, "w", encoding="utf-8")
    try:
        for port in PORTS:
            BASE[0] = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [str(ROOT / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
                 "--port", str(port), "--log-level", "warning"],
                cwd=ROOT, env=env, stdout=log_f, stderr=subprocess.STDOUT, text=True,
            )
            ok = False
            for _ in range(60):
                if proc.poll() is not None:
                    break
                try:
                    status, _ = req("GET", "/api/health")
                    if status == 200:
                        if not admin_login():
                            break
                        a_status, _ = req("GET", "/api/admin/users?limit=1", headers=ADMIN)
                        if a_status == 200:
                            ok = True
                            break
                except Exception:
                    pass
                time.sleep(0.5)
            if ok:
                print(f"(test server on :{port}, temp data dir {tmpdir})")
                break
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                pass
            proc = None
        if proc is None:
            print("FAIL: could not start our own test server (all ports busy)")
            return 1

        # --- setup: create the login users -----------------------------
        print("== setup: create test users ==")
        for email in (EMAIL_ALICE, EMAIL_BOB, EMAIL_CAROL, EMAIL_DAVE,
                      EMAIL_ERIN, EMAIL_GRACE, EMAIL_HEIDI):
            created = sb.admin_create_user(email, PW, name="Device Test")
            created_ids.append(created["id"])
            created_emails.append(email)
            check(f"created test user {email[:30]}...", bool(created.get("id")),
                  str(created)[:120])
        time.sleep(1)

        # --- 1. first account binds the fingerprint --------------------
        print("1. First account binds the fingerprint (login succeeds, no notice)")
        status, sess = login(EMAIL_ALICE, PW, DEV_ALICE, FP_A)
        token_alice = sess.get("access_token")
        check("alice login -> 200 + token", status == 200 and bool(token_alice),
              f"{status} token={'yes' if token_alice else 'no'}")
        check("alice login carries NO device_notice",
              notice_of(sess) is None, str(sess.get("device_notice")))
        check("alice login is never a 403", status != 403, str(status))

        # --- 2. second account, same fingerprint -> NOTICE, never block -
        print("2. Second account, same fingerprint -> 200 + device_notice (never 403)")
        status, sess = login(EMAIL_BOB, PW, DEV_BOB, FP_A)
        token_bob = sess.get("access_token")
        check("bob login (same fingerprint, new device id) -> 200 + token",
              status == 200 and bool(token_bob),
              f"{status} token={'yes' if token_bob else 'no'}")
        check("bob login is never a 403", status != 403, str(status))
        note = notice_of(sess)
        check("bob session carries device_notice",
              note is not None, str(sess.get("device_notice")))
        check("device_notice has the exact redesign message",
              note is not None and note.get("message") == DEVICE_NOTICE,
              str(note))
        auth_bob = {"Authorization": f"Bearer {token_bob}"} if token_bob else {}
        status, _ = req("GET", "/api/me/storage", headers=auth_bob)
        check("bob can still use the API despite the notice -> 200",
              status == 200, str(status))
        # Bob binds his own device with a fresh fingerprint, so the
        # own-device unbind 422 below has something to point at.
        status, sess = login(EMAIL_BOB, PW, DEV_BOB, FP_C)
        check("bob login (own fresh fingerprint) -> 200, no notice",
              status == 200 and notice_of(sess) is None,
              f"{status} notice={sess.get('device_notice')}")
        token_bob = sess.get("access_token") or token_bob
        auth_bob = {"Authorization": f"Bearer {token_bob}"} if token_bob else {}

        # --- 3. clearing localStorage does NOT evade the notice --------
        print("3. Clearing localStorage does NOT evade the notice")
        status, sess = login(EMAIL_CAROL, PW, None, FP_A)
        check("carol login, same fingerprint, NO X-Device-Id -> 200 + notice",
              status == 200 and notice_of(sess) is not None
              and notice_of(sess).get("message") == DEVICE_NOTICE,
              f"{status} notice={sess.get('device_notice')}")
        status, sess = login(EMAIL_DAVE, PW, DEV_DAVE, FP_A)
        check("dave login, same fingerprint, another fresh device id -> 200 + notice",
              status == 200 and notice_of(sess) is not None
              and notice_of(sess).get("message") == DEVICE_NOTICE,
              f"{status} notice={sess.get('device_notice')}")

        # --- 4. a different fingerprint is fine -------------------------
        print("4. A different fingerprint can log in (no notice)")
        status, sess = login(EMAIL_ERIN, PW, DEV_ERIN, FP_B)
        check("erin login, different fingerprint -> 200, no notice",
              status == 200 and notice_of(sess) is None,
              f"{status} notice={sess.get('device_notice')}")

        # --- 5. device-ID-only behaviour (no fingerprint) ---------------
        print("5. No fingerprint: device-ID-only notice")
        status, sess = login(EMAIL_GRACE, PW, DEV_GRACE, None)
        check("grace login, no fingerprint, fresh device -> 200, no notice",
              status == 200 and notice_of(sess) is None,
              f"{status} notice={sess.get('device_notice')}")
        status, sess = login(EMAIL_HEIDI, PW, DEV_GRACE, None)
        check("heidi login, no fingerprint, grace's device id -> 200 + notice",
              status == 200 and notice_of(sess) is not None
              and notice_of(sess).get("message") == DEVICE_NOTICE,
              f"{status} notice={sess.get('device_notice')}")

        # --- 6. register path: second account on a device is noticed ----
        print("6. Register on the same fingerprint -> 200 + session + notice")
        status, sess = register(EMAIL_FRANK, DEV_FRANK, FP_A)
        token_frank = sess.get("access_token")
        check("frank register (alice's fingerprint) -> 200 + session",
              status == 200 and bool(token_frank),
              f"{status} {str(sess)[:200]}")
        check("frank register is never a 403", status != 403, str(status))
        check("frank session carries device_notice",
              notice_of(sess) is not None
              and notice_of(sess).get("message") == DEVICE_NOTICE,
              str(sess.get("device_notice")))
        created_emails.append(EMAIL_FRANK)
        auth_frank = {"Authorization": f"Bearer {token_frank}"} if token_frank else {}
        status, _ = req("GET", "/api/me/storage", headers=auth_frank)
        check("frank can still use the API despite the notice -> 200",
              status == 200, str(status))

        # --- 7. no penalty lands on either account ----------------------
        print("7. The notice is not a penalty (both accounts stay active)")
        status, text = req("GET", f"/api/admin/users?limit=100&search={TAG}", headers=ADMIN)
        by_email = {u.get("email"): u for u in body_json(text).get("users", [])}
        check("admin users list shows alice active",
              by_email.get(EMAIL_ALICE, {}).get("status") == "active",
              str(by_email.get(EMAIL_ALICE)))
        check("admin users list shows bob active",
              by_email.get(EMAIL_BOB, {}).get("status") == "active",
              str(by_email.get(EMAIL_BOB)))

        # --- 8. request-unbind flow -------------------------------------
        print("8. Request-unbind works (second account asks, admin decides)")
        status, text = req("POST", "/api/user/device/request-unbind",
                           {"device_id": DEV_ALICE, "reason": "shared laptop"},
                           headers=auth_bob)
        data = body_json(text)
        check("bob requests unbind of alice's device -> 200 pending",
              status == 200 and (data.get("request") or {}).get("status") == "pending",
              f"{status} {text[:300]}")
        check("request is recorded against the OWNER (alice), requested by bob",
              (data.get("request") or {}).get("user_email") == EMAIL_ALICE
              and (data.get("request") or {}).get("requested_by") == EMAIL_BOB,
              text[:300])
        status, text = req("POST", "/api/user/device/request-unbind",
                           {"device_id": DEV_ALICE}, headers=auth_bob)
        check("duplicate unbind request -> 422 already pending",
              status == 422 and "already pending" in text,
              f"{status} {text[:200]}")
        status, text = req("POST", "/api/user/device/request-unbind",
                           {"device_id": "fp-dev-nothing-1"}, headers=auth_bob)
        check("unbind request for an unbound device -> 422",
              status == 422 and "not linked to any account" in text,
              f"{status} {text[:200]}")
        status, text = req("POST", "/api/user/device/request-unbind",
                           {"device_id": DEV_BOB}, headers=auth_bob)
        check("unbind request for your OWN device -> 422 (use the normal request)",
              status == 422 and "already linked to your account" in text,
              f"{status} {text[:200]}")
        status, text = req("GET", "/api/admin/devices", headers=ADMIN)
        overview = body_json(text)
        pending = overview.get("pending_unbind_requests", [])
        check("admin devices overview lists the pending request",
              status == 200 and any(r.get("device_id") == DEV_ALICE
                                    and r.get("requested_by") == EMAIL_BOB
                                    for r in pending),
              f"{status} {text[:300]}")
        check("admin overview lists fingerprints (hashes, never raw values)",
              status == 200 and any(f.get("fingerprint_hash") == FP_A_HASH
                                    for f in overview.get("fingerprints", [])),
              text[:300])
        check("admin overview never contains the raw fingerprint",
              FP_A not in text and FP_B not in text and FP_C not in text,
              text[:300])

        # --- 9. admin unbind frees the fingerprint + device -------------
        print("9. Admin unbind clears fingerprint + device; re-login works")
        status, text = req("POST", f"/api/admin/devices/{EMAIL_ALICE}/unbind",
                           {}, headers=ADMIN)
        data = body_json(text)
        check("admin unbind alice -> 200", status == 200, f"{status} {text[:200]}")
        check("unbind result lists the fingerprint hash",
              FP_A_HASH in (data.get("unbound_fingerprints") or []),
              text[:300])
        check("unbind result lists the device",
              DEV_ALICE in (data.get("unbound_devices") or []),
              text[:300])
        status, sess = login(EMAIL_BOB, PW, DEV_BOB, FP_A)
        check("bob login on the freed fingerprint -> 200, no notice (now his)",
              status == 200 and notice_of(sess) is None,
              f"{status} notice={sess.get('device_notice')}")
        status, sess = login(EMAIL_ALICE, PW, DEV_ALICE, FP_A)
        check("alice login after bob re-bound it -> 200 + notice (binding moved)",
              status == 200 and notice_of(sess) is not None
              and notice_of(sess).get("message") == DEVICE_NOTICE,
              f"{status} notice={sess.get('device_notice')}")
        status, text = req("POST", f"/api/admin/devices/{GHOST}/unbind",
                           {}, headers=ADMIN)
        check("admin unbind with nothing bound -> 404", status == 404,
              f"{status} {text[:200]}")

        # --- 10. audit log records fingerprint events, hash-only --------
        print("10. Audit log records fingerprint events (hash-only)")
        audit_path = tmpdir / "device_audit.log"
        audit = audit_path.read_text(encoding="utf-8") if audit_path.exists() else ""
        check("audit has a fingerprint-bind event", "fingerprint-bind" in audit,
              audit[-300:])
        check("audit has a fingerprint-blocked event (the notice path)",
              "fingerprint-blocked" in audit, audit[-300:])
        check("audit has a fingerprint-unbind-admin event",
              "fingerprint-unbind-admin" in audit, audit[-300:])
        check("audit has an unbind-requested-by-other event",
              "unbind-requested-by-other" in audit, audit[-300:])
        check("audit never contains any raw fingerprint",
              FP_A not in audit and FP_B not in audit and FP_C not in audit,
              audit[-300:])

        # --- live-data guard -------------------------------------------
        print("== live-data guard ==")
        live_after = live_devices.read_text(encoding="utf-8") if live_devices.exists() else None
        check("live devices.json was not created",
              live_devices.exists() == devices_existed_before,
              f"exists={live_devices.exists()} before={devices_existed_before}")
        check("live devices.json has no test-user rows",
              live_after is None or (TAG not in live_after
                                     and EMAIL_ALICE not in live_after
                                     and EMAIL_BOB not in live_after))
        if live_after is not None:
            try:
                json.loads(live_after)
                valid_json = True
            except json.JSONDecodeError:
                valid_json = False
            check("live devices.json is still valid JSON", valid_json)
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            log_f.close()
        except Exception:
            pass
        # Delete the test users (incl. the registered frank), verifying
        # they are gone. Frank was created by register, not the admin
        # API, so find his id from the admin list first.
        try:
            all_users = sb.admin_list_all_users()
            for email in created_emails:
                uid = next((u.get("id") for u in all_users
                            if (u.get("email") or "") == email), None)
                if uid:
                    sb.delete_user(uid)
            time.sleep(1)
            remaining = {u.get("email") for u in sb.admin_list_all_users()
                         if u.get("email")}
            for email in created_emails:
                check(f"test user {email[:30]}... deleted",
                      email not in remaining,
                      f"still present: {email in remaining}")
        except Exception as exc:
            check("test-user cleanup ran", False, str(exc))
        shutil.rmtree(tmpdir, ignore_errors=True)

    # Verdict AFTER the finally: the cleanup checks above must be able
    # to flip the exit code too.
    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("ALL DEVICE FINGERPRINT CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
