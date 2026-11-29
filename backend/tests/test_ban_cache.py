#!/usr/bin/env python3
"""Ban cache + session revoke tests (Durable System build, W6).

Staging backend ONLY, on port 8016 (never 8002/8001/8000). TEST
Supabase project ONLY (keys read at runtime from
~/workspace/.tmp/anticheat-test/supabase_test.env — never printed,
never written anywhere except in-memory env). All SHORTSAGE_* data
dirs point at a throwaway temp dir, so no suite write can ever land
in the live backend/data/.

Covers (live HTTP against the staging server, plus in-process unit
checks of ban_cache for the store-unreachable paths):
  T1  TTL setting defaults to 30 and is reported by the admin API.
  T2  TTL setting rejects out-of-range values (14 / 31 -> 422);
      15 is accepted.
  T3  Ban takes effect within the TTL for a normal action (GET
      /api/billing/credits): poll after the ban, assert 403 with
      elapsed <= TTL + 5s.
  T4  Ban takes effect IMMEDIATELY for sensitive actions (render
      start, publish create, payment order creation, checkout
      verify): 403 on the first call after the ban, no waiting.
  T5  Unban clears the cache: access returns within ~2s, not after
      the TTL.
  T6  Sessions revoked on ban: the admin ban reports
      sessions_revoked=true; the old refresh token can no longer
      mint a session (400 user_banned) and the old access token is
      rejected by GoTrue GET /user (403) — both checked directly
      against Supabase. Mechanism: GoTrue ban_duration (see
      ban_cache.revoke_sessions — the DELETE .../sessions route
      404s on this GoTrue and POST /logout needs the user's own
      token, probed 2026-11-27).
  T7  Primary Supabase read: a bans row inserted directly via REST
      (no JSON ban) blocks the account after the TTL, and lifting
      the row restores it after the TTL.
  T8  Suspension read: a suspensions row (pending_review) blocks
      with the suspended wording, and lifting it restores access.
  T9  In-process: Supabase unreachable -> fallback JSON read works
      and sensitive actions fail with a CLEAR 502 (not a silent
      pass); stored TTL out of range / malformed falls back to 30;
      clear() drops exactly one account.
  T10 API key creation direct check is covered in-process (the live
      path also needs the Public API on + a Business plan, which
      this suite does not provision — the wiring is asserted by
      code inspection in the W6 report, not claimed live).

Verdicts: PASS / FAIL / BLOCKED (BLOCKED = a Supabase row the
assertion depends on cannot exist because the bans/suspensions
tables are not reachable). Fail-open behaviour is NEVER recorded
as PASS.

Run:  backend/.venv/bin/python backend/tests/test_ban_cache.py
"""

import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # backend/
sys.path.insert(0, str(ROOT))

ENV_FILE = Path("/home/hatch/workspace/.tmp/anticheat-test/supabase_test.env")
PORTS = (8016, 18016, 18017, 18018)
BASE = ["http://127.0.0.1:8016"]
ADMIN_TOKEN = "test-token-bancache-20261127"
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin-" + "".join(secrets.choice("482913576") for _ in range(8))

TAG = secrets.token_hex(4)
USERS = {}
for _tag in ("a", "b", "c", "d", "e"):
    USERS[_tag] = f"shortsage-test-bancache-{TAG}{_tag}@gmail.com"
PW = "Test@" + "".join(secrets.choice("482913576") for _ in range(8))
REASON = "W6 test ban — automated test account, safe to remove"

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
    "SHORTSAGE_RATIOS_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
    "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_UPLOADS_DIR",
]

FAILURES: list[str] = []
BLOCKED: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def blocked(name: str, detail: str) -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [BLOCKED] {name} — {detail}")
    BLOCKED.append(f"{name}: {detail}")


def load_test_env() -> dict:
    env = {}
    for line in open(ENV_FILE, errors="ignore"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip("'\"")
    return env


TEST_ENV = load_test_env()
SB_URL = TEST_ENV.get("SUPABASE_URL", "")
SB_SERVICE = TEST_ENV.get("SUPABASE_SERVICE_ROLE_KEY", "")
SB_ANON = TEST_ENV.get("SUPABASE_ANON_KEY", "")


def _json(raw: bytes):
    try:
        return json.loads(raw or b"{}")
    except Exception:  # noqa: BLE001
        return {"raw": raw[:300].decode("utf-8", "replace")}


def req(method: str, path: str, body: dict | None = None,
        headers: dict | None = None, base: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    r = urllib.request.Request((base or BASE[0]) + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except Exception as e:  # noqa: BLE001 - transport failure is data
        return 0, json.dumps({"transport_error": f"{type(e).__name__}: {e}"})


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


ADMIN = {}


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
            cookie = resp.headers.get("Set-Cookie") or ""
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:  # noqa: BLE001
        return False


def user_login(email: str, password: str) -> dict:
    """Login via the app. Returns the session dict (access_token /
    refresh_token) or {} on failure."""
    status, text = req("POST", "/api/auth/login", {"email": email, "password": password})
    if status != 200:
        print(f"    (login for {email[:30]}... -> HTTP {status}: {text[:200]})")
        return {}
    return body_json(text)


def auth_h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def admin_ban(email: str) -> tuple[int, dict]:
    status, text = req("POST", f"/api/admin/users/{email}/ban",
                       {"reason": REASON}, headers=ADMIN)
    return status, body_json(text)


def admin_unban(email: str) -> tuple[int, dict]:
    status, text = req("POST", f"/api/admin/users/{email}/unban", {}, headers=ADMIN)
    return status, body_json(text)


def credits(token: str) -> int:
    status, _ = req("GET", "/api/billing/credits", headers=auth_h(token))
    return status


# --- direct Supabase REST (service key, stdlib urllib) ----------------------

def sb_req(method: str, path: str, body: dict | None = None,
           anon: bool = False, token: str | None = None):
    """Direct Supabase call via httpx (proxy-safe, trust_env=False —
    urllib chokes on chunked responses through the egress proxy with
    IncompleteRead, which made the DDL probe report status 0)."""
    import httpx
    key = SB_ANON if anon else SB_SERVICE
    h = {"apikey": key,
         "Authorization": f"Bearer {token or key}",
         "Content-Type": "application/json",
         "Prefer": "return=representation"}
    verify = os.getenv("SSL_CERT_FILE") or True
    proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    try:
        with httpx.Client(timeout=30.0, trust_env=False, proxy=proxy,
                          verify=verify) as c:
            r = c.request(method, SB_URL + path, json=body, headers=h)
        return r.status_code, r.content
    except Exception as e:  # noqa: BLE001
        return 0, json.dumps({"transport_error": f"{type(e).__name__}: {e}"}).encode()


def ddl_ok() -> tuple[bool, str]:
    """True when the bans + suspensions tables answer REST 200."""
    missing = []
    for table in ("bans", "suspensions", "security_audit_log"):
        status, _ = sb_req("GET", f"/rest/v1/{table}?select=id&limit=1")
        if status != 200:
            missing.append(f"{table}={status}")
    if missing:
        return False, "DDL missing/unreachable: " + ", ".join(missing)
    return True, "bans + suspensions + security_audit_log answer REST 200"


def sb_insert_ban(email: str) -> tuple[int, dict]:
    status, raw = sb_req("POST", "/rest/v1/bans",
                         {"email": email, "reason": REASON,
                          "banned_by": "w6-test", "status": "active"})
    return status, _json(raw)


def sb_lift_bans(email: str) -> int:
    status, raw = sb_req("GET", f"/rest/v1/bans?select=id&email=eq.{email}&status=eq.active")
    rows = _json(raw) if status == 200 else []
    n = 0
    for row in rows if isinstance(rows, list) else []:
        s, _ = sb_req("PATCH", f"/rest/v1/bans?id=eq.{int(row['id'])}",
                      {"status": "lifted"})
        if s in (200, 204):
            n += 1
    return n


def sb_insert_suspension(email: str) -> tuple[int, dict]:
    from datetime import datetime, timedelta, timezone
    due = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
    status, raw = sb_req("POST", "/rest/v1/suspensions",
                         {"email": email, "reason": REASON, "evidence": "w6-test",
                          "status": "pending_review", "created_by": "w6-test",
                          "review_due_at": due})
    return status, _json(raw)


def sb_lift_suspensions(email: str) -> int:
    status, raw = sb_req("GET", f"/rest/v1/suspensions?select=id,status&email=eq.{email}")
    rows = _json(raw) if status == 200 else []
    n = 0
    for row in rows if isinstance(rows, list) else []:
        if (row.get("status") or "") in ("pending_review", "confirmed"):
            s, _ = sb_req("PATCH", f"/rest/v1/suspensions?id=eq.{int(row['id'])}",
                          {"status": "lifted"})
            if s in (200, 204):
                n += 1
    return n


# --- in-process unit checks (store-unreachable paths) ------------------------

def unit_tests(tmpdir: Path) -> None:
    print("T9  store-unreachable + TTL-file + clear() (in-process unit checks)")
    # Env for the test-process import: same temp data dir as the
    # server, Supabase configured (real test project values).
    os.environ["SUPABASE_URL"] = SB_URL
    os.environ["SUPABASE_ANON_KEY"] = SB_ANON
    os.environ["SUPABASE_SERVICE_KEY"] = SB_SERVICE
    os.environ["SHORTSAGE_DATA_DIR"] = str(tmpdir)
    os.environ["SHORTSAGE_USER_BANS_DATA_DIR"] = str(tmpdir)
    for var in _DATA_DIR_VARS:
        os.environ.setdefault(var, str(tmpdir))
    from app import ban_cache as bc
    from app import user_bans as ub

    # (a) Invalid stored TTL falls back to 30, never crashes.
    settings_path = tmpdir / "admin_settings.json"
    settings_path.write_text(json.dumps(
        {"anticheat": {"ban_cache_ttl_seconds": 999}}), encoding="utf-8")
    check("T9a invalid stored TTL 999 -> 30", bc.get_ban_cache_ttl() == 30,
          f"got {bc.get_ban_cache_ttl()}")
    settings_path.write_text(json.dumps(
        {"anticheat": {"ban_cache_ttl_seconds": 5}}), encoding="utf-8")
    check("T9b invalid stored TTL 5 -> 30", bc.get_ban_cache_ttl() == 30,
          f"got {bc.get_ban_cache_ttl()}")
    settings_path.write_text(json.dumps(
        {"anticheat": {"ban_cache_ttl_seconds": "abc"}}), encoding="utf-8")
    check("T9c malformed stored TTL -> 30", bc.get_ban_cache_ttl() == 30,
          f"got {bc.get_ban_cache_ttl()}")
    settings_path.write_text(json.dumps({"anticheat": {}}), encoding="utf-8")
    check("T9d missing stored TTL -> 30", bc.get_ban_cache_ttl() == 30,
          f"got {bc.get_ban_cache_ttl()}")
    check("T9e set_ban_cache_ttl(14) raises ValueError", _raises_valueerror(
        lambda: bc.set_ban_cache_ttl(14)))
    check("T9f set_ban_cache_ttl(31) raises ValueError", _raises_valueerror(
        lambda: bc.set_ban_cache_ttl(31)))
    check("T9g set_ban_cache_ttl(15) stores 15",
          bc.set_ban_cache_ttl(15) == 15 and bc.get_ban_cache_ttl() == 15,
          f"got {bc.get_ban_cache_ttl()}")
    bc.set_ban_cache_ttl(30)

    # (b) Store unreachable: fallback JSON read works, sensitive
    #     actions fail with a CLEAR 502 (not a silent pass).
    victim = f"shortsage-test-bancache-{TAG}unit@gmail.com"
    ub.ban_user(victim, REASON, banned_by="w6-test")
    real_select = bc._rest_select
    bc._rest_select = lambda *a, **k: (_ for _ in ()).throw(  # noqa: SLF001
        bc.BanStoreUnavailable("simulated outage"))
    try:
        got = bc.get_ban(victim)
        check("T9h fallback read finds JSON ban while store is down",
              got is not None and got.get("kind") == "ban", f"got {got}")
        try:
            bc.enforce_not_banned_direct(victim)
            check("T9i direct check 403s a banned user while store is down", False,
                  "no exception raised")
        except Exception as e:  # noqa: BLE001
            check("T9i direct check 403s a banned user while store is down",
                  getattr(e, "status_code", None) == 403, f"got {e}")
        clean = f"shortsage-test-bancache-{TAG}clean@gmail.com"
        try:
            bc.enforce_not_banned_direct(clean)
            check("T9j direct check fails CLOSED (502, clear msg) while store is down", False,
                  "no exception raised — silent pass")
        except Exception as e:  # noqa: BLE001
            detail = str(getattr(e, "detail", e))
            check("T9j direct check fails CLOSED (502, clear msg) while store is down",
                  getattr(e, "status_code", None) == 502
                  and "could not be verified" in detail.lower(),
                  f"status={getattr(e, 'status_code', None)} detail={detail[:160]}")
        # (c) clear(email) drops exactly that account.
        bc.clear()
        _ = bc.get_ban(victim)  # populates cache: banned
        _ = bc.get_ban(clean)   # populates cache: not banned
        bc.clear(victim)
        ub.unban_user(victim)
        got2 = bc.get_ban(victim)
        check("T9k clear(email) re-reads after unban (no stale ban)",
              got2 is None, f"got {got2}")
    finally:
        bc._rest_select = real_select  # noqa: SLF001
        ub.unban_user(victim)
        bc.clear()

    # (d) API key creation direct check (live path needs Public API
    #     on + Business plan — not provisioned here): the helper
    #     itself 403s a banned email immediately.
    ub.ban_user(victim, REASON, banned_by="w6-test")
    try:
        bc.enforce_not_banned_direct(victim)
        check("T10 direct check 403s for API key creation path", False, "no exception")
    except Exception as e:  # noqa: BLE001
        check("T10 direct check 403s for API key creation path",
              getattr(e, "status_code", None) == 403, f"got {e}")
    finally:
        ub.unban_user(victim)
        bc.clear()


def _raises_valueerror(fn) -> bool:
    try:
        fn()
    except ValueError:
        return True
    except Exception:  # noqa: BLE001
        return False
    return False


# --- main --------------------------------------------------------------------

def main() -> int:
    from app import supabase_auth as sb

    if not SB_URL or not SB_SERVICE or not SB_ANON:
        print("FAIL: supabase_test.env is missing SUPABASE_URL / keys.")
        return 1

    tmpdir = Path(tempfile.mkdtemp(prefix="ban_cache_"))
    print(f"temp data dir: {tmpdir}")
    print(f"test users: {list(USERS.values())}")

    # Server env: test Supabase keys (service_role -> SERVICE_KEY),
    # admin bootstrap, every data dir -> temp dir.
    env = dict(os.environ)
    env["SUPABASE_URL"] = SB_URL
    env["SUPABASE_ANON_KEY"] = SB_ANON
    env["SUPABASE_SERVICE_KEY"] = SB_SERVICE
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["PYTHONUNBUFFERED"] = "1"
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        if not env.get(var):
            env.pop(var, None)
    for var in _DATA_DIR_VARS:
        env[var] = str(tmpdir)

    created_ids: list[str] = []
    proc = None
    server_log = tmpdir / "uvicorn.log"
    log_f = open(server_log, "w", encoding="utf-8")
    try:
        # --- create test users (test process env, service key) ---
        os.environ["SUPABASE_URL"] = SB_URL
        os.environ["SUPABASE_ANON_KEY"] = SB_ANON
        os.environ["SUPABASE_SERVICE_KEY"] = SB_SERVICE
        try:
            for u in sb.admin_list_all_users():
                em = (u.get("email") or "")
                if em.startswith("shortsage-test-bancache-"):
                    sb.delete_user(u["id"])
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL: could not list Supabase users for cleanup: {exc}")
            return 1
        for tag, email in USERS.items():
            user = sb.admin_create_user(email, PW)
            created_ids.append(user["id"])
        print(f"created {len(created_ids)} test users")

        # --- start server on 8016 (fallbacks) ---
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
                    if status == 200 and admin_login():
                        ok = True
                        break
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(1)
            if ok:
                print(f"server up on {BASE[0]}")
                break
            proc = None
        if proc is None:
            print("FAIL: server did not come up on any port; see uvicorn.log")
            return 1

        ddl, ddl_evidence = ddl_ok()
        print(f"DDL: {ddl_evidence}")

        # --- T1: TTL default 30 ---
        status, text = req("GET", "/api/admin/anticheat/settings", headers=ADMIN)
        settings = body_json(text)
        check("T1 TTL default is 30", status == 200 and settings.get("ban_cache_ttl_seconds") == 30,
              f"status={status} body={text[:200]}")

        # --- T2: TTL validation ---
        for bad in (14, 31):
            status, text = req("PUT", "/api/admin/anticheat/settings",
                               {"auto_ban_after_blocks": 3, "ban_cache_ttl_seconds": bad},
                               headers=ADMIN)
            check(f"T2 TTL {bad} rejected (422)", status == 422,
                  f"status={status} body={text[:160]}")
        status, text = req("PUT", "/api/admin/anticheat/settings",
                           {"auto_ban_after_blocks": 3, "ban_cache_ttl_seconds": 15},
                           headers=ADMIN)
        check("T2 TTL 15 accepted", status == 200
              and body_json(text).get("ban_cache_ttl_seconds") == 15,
              f"status={status} body={text[:160]}")
        TTL = 15

        # --- logins (tokens for A/B/C/D/E) ---
        sessions = {}
        for tag, email in USERS.items():
            s = user_login(email, PW)
            if not s.get("access_token"):
                print(f"FAIL: login failed for user {tag}")
                return 1
            sessions[tag] = s
        print("all 5 test users logged in")

        # --- T3: normal action takes effect within TTL ---
        tok_a = sessions["a"]["access_token"]
        check("T3 pre-ban credits 200", credits(tok_a) == 200,
              f"got {credits(tok_a)}")
        status, ban_body = admin_ban(USERS["a"])
        check("T3 admin ban A 200", status == 200, f"status={status} body={ban_body}")
        t0 = time.monotonic()
        got403, elapsed = False, None
        while time.monotonic() - t0 < TTL + 10:
            if credits(tok_a) == 403:
                got403, elapsed = True, time.monotonic() - t0
                break
            time.sleep(1)
        check("T3 normal action 403s within TTL+5s", bool(got403) and elapsed is not None
              and elapsed <= TTL + 5,
              f"got403={got403} elapsed={elapsed}")

        # --- T4: sensitive actions immediate ---
        tok_b = sessions["b"][ "access_token"]
        pre_r = req("POST", "/api/projects/no-such-project/render", {},
                    headers=auth_h(tok_b))[0]
        pre_p = req("POST", "/api/clips/no-such-clip/publish/youtube", {},
                    headers=auth_h(tok_b))[0]
        print(f"    (pre-ban render={pre_r} publish={pre_p} — expect 404/503, not 403)")
        status, ban_body = admin_ban(USERS["b"])
        check("T4 admin ban B 200", status == 200, f"status={status}")
        r_status = req("POST", "/api/projects/no-such-project/render", {},
                       headers=auth_h(tok_b))[0]
        check("T4a render start 403 immediately after ban", r_status == 403,
              f"got {r_status}")
        p_status = req("POST", "/api/clips/no-such-clip/publish/youtube", {},
                       headers=auth_h(tok_b))[0]
        check("T4b publish create 403 immediately after ban", p_status == 403,
              f"got {p_status}")
        o_status = req("POST", "/api/payments/order",
                       {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                       headers=auth_h(tok_b))[0]
        check("T4c payment order creation 403 immediately after ban", o_status == 403,
              f"got {o_status}")
        v_status = req("POST", "/api/billing/verify",
                       {"razorpay_payment_id": "x", "razorpay_subscription_id": "y",
                        "razorpay_signature": "z"},
                       headers=auth_h(tok_b))[0]
        check("T4d checkout verify 403 immediately after ban", v_status == 403,
              f"got {v_status}")

        # --- T5: unban clears cache ---
        status, _ = admin_unban(USERS["a"])
        check("T5 admin unban A 200", status == 200, f"status={status}")
        t0 = time.monotonic()
        attempts = 0
        ok200, elapsed = False, None
        while time.monotonic() - t0 < 5:
            attempts += 1
            if credits(tok_a) == 200:
                ok200, elapsed = True, time.monotonic() - t0
                break
            time.sleep(0.25)
        check("T5 access returns immediately after unban (first poll 200, not after TTL)",
              bool(ok200) and attempts == 1 and elapsed is not None and elapsed <= 5,
              f"ok200={ok200} attempts={attempts} elapsed={elapsed}")

        # --- T6: sessions revoked on ban ---
        tok_c = sessions["c"]["access_token"]
        refresh_c = sessions["c"].get("refresh_token") or ""
        status, ban_body = admin_ban(USERS["c"])
        check("T6 admin ban C 200", status == 200, f"status={status}")
        check("T6 ban reports sessions_revoked=true",
              ban_body.get("sessions_revoked") is True, f"body={ban_body}")
        if refresh_c:
            s, raw = sb_req("POST", "/auth/v1/token?grant_type=refresh_token",
                            {"refresh_token": refresh_c}, anon=True)
            check("T6 old refresh token can no longer mint a session",
                  s in (400, 401), f"status={s} body={raw[:160]!r}")
        else:
            blocked("T6 old refresh token check", "login returned no refresh_token")
        s, raw = sb_req("GET", "/auth/v1/user", token=tok_c, anon=True)
        check("T6 old access token rejected by GoTrue after revoke",
              s == 403, f"status={s} body={raw[:160]!r}")

        # --- T7/T8: Supabase primary read (only if DDL present) ---
        if not ddl:
            blocked("T7 Supabase bans row blocks account", ddl_evidence)
            blocked("T8 Supabase suspension blocks account", ddl_evidence)
        else:
            tok_d = sessions["d"]["access_token"]
            check("T7 pre-insert credits 200", credits(tok_d) == 200)
            s, row = sb_insert_ban(USERS["d"])
            check("T7 insert bans row via REST", s in (200, 201), f"status={s} row={row}")
            time.sleep(TTL + 1)  # let the cached "not banned" entry expire
            check("T7 Supabase ban row blocks after TTL", credits(tok_d) == 403,
                  f"got {credits(tok_d)}")
            n = sb_lift_bans(USERS["d"])
            check("T7 lift bans row via REST", n >= 1, f"lifted={n}")
            time.sleep(TTL + 1)
            check("T7 access returns after row lifted + TTL", credits(tok_d) == 200,
                  f"got {credits(tok_d)}")

            s, row = sb_insert_suspension(USERS["e"])
            check("T8 insert suspensions row via REST", s in (200, 201),
                  f"status={s} row={row}")
            # The login rule is 5 attempts / 5 min per IP: the 5
            # initial logins exhausted the shared-IP budget, so reset
            # the generic limiter before this login (the same reset
            # the anti-cheat suites use) — otherwise the 429 masks
            # the suspension 403.
            req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
            status, text = req("POST", "/api/auth/login",
                               {"email": USERS["e"], "password": PW})
            check("T8 suspension message says suspended", status == 403
                  and "suspended" in text.lower(), f"status={status} body={text[:200]}")
            n = sb_lift_suspensions(USERS["e"])
            check("T8 lift suspensions row via REST", n >= 1, f"lifted={n}")
            time.sleep(TTL + 1)
            req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
            s2 = user_login(USERS["e"], PW)
            check("T8 access returns after suspension lifted + TTL",
                  bool(s2.get("access_token")), f"login={bool(s2.get('access_token'))}")

        # --- T9/T10: in-process unit checks ---
        unit_tests(tmpdir)

        print(f"\n{CHECKS} checks, {len(FAILURES)} failures, {len(BLOCKED)} blocked")
        for f in FAILURES:
            print(f"  FAIL: {f}")
        for b in BLOCKED:
            print(f"  BLOCKED: {b}")
        return 1 if FAILURES else 0
    finally:
        # Cleanup: unban JSON bans, lift Supabase rows, delete users,
        # stop the server (by PID — never pkill).
        try:
            for email in USERS.values():
                try:
                    admin_unban(email)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    sb_lift_bans(email)
                    sb_lift_suspensions(email)
                except Exception:  # noqa: BLE001
                    pass
            for uid in created_ids:
                try:
                    sb.delete_user(uid)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        try:
            log_f.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    sys.exit(main())
