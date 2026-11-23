"""ShortSage anti-cheat tests — heuristics detect abuse and temporarily
block it; scores are signals for review, never verdicts. IP signals
only ever flag, never block. Blocks are temporary (1 hour) and the
admin can lift them."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PORT = 8148
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
# Admin auth is cookie-only (D1): ADMIN gains the session cookie
# from admin_login() once the server is up — never an X-Admin-Token
# header (that path is gone).
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"


def _admin_credential_json() -> str:
    """Test admin credential record for the SHORTSAGE_ADMIN_CREDENTIALS_JSON
    bootstrap: hash + salt only, never a plaintext password. The server
    writes it to SHORTSAGE_ADMIN_DATA_DIR on first start."""
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
    """Log in as the test admin; carry the session cookie in ADMIN."""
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

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"FAIL {name} — {detail}")


def req(method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", "test@shortsage.dev")
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def kill_stale_server(port):
    """Kill any leftover listener on the test port (a previous run's
    uvicorn that did not die would make this run's server fail to bind
    and the checks would silently hit the OLD server)."""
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


def main():
    global passed, failed
    print("== unit: anticheat module ==")
    from pathlib import Path as _Path
    from app import anticheat as ac_mod
    with tempfile.TemporaryDirectory() as td:
        ac_mod.EVENTS_FILE = _Path(td) / "anticheat_events.jsonl"
        ac_mod.STATE_FILE = _Path(td) / "anticheat_state.json"
        check("unit-unknown-rule-none", ac_mod.record_event("nope", "email:a@test.com") is None)
        check("unit-bad-identity-none", ac_mod.record_event("failed_login", None) is None)
        check("unit-not-blocked-first", ac_mod.is_blocked("email:fresh@test.com") is False)
        check("unit-check-blocked-none", ac_mod.check_blocked(["email:fresh@test.com"]) is None)
        # 4 failed logins = 40 points: below the flag threshold.
        for _ in range(4):
            ac_mod.record_event("failed_login", "email:slow@test.com", "wrong password")
        state = ac_mod.admin_summary()
        check("unit-4-fails-no-flag", state["totals"]["flagged"] == 0, str(state["totals"]))
        check("unit-4-fails-not-blocked", ac_mod.is_blocked("email:slow@test.com") is False)
        # 5th failed login = 50 points: flagged for review, not blocked.
        ac_mod.record_event("failed_login", "email:slow@test.com", "wrong password")
        state = ac_mod.admin_summary()
        check("unit-5-fails-flagged", state["totals"]["flagged"] == 1, str(state["totals"]))
        check("unit-5-fails-not-blocked", ac_mod.is_blocked("email:slow@test.com") is False)
        # 10 failed logins = 100 points: auto-blocked for 1 hour.
        for _ in range(5):
            ac_mod.record_event("failed_login", "email:slow@test.com", "wrong password")
        check("unit-10-fails-blocked", ac_mod.is_blocked("email:slow@test.com") is True)
        check("unit-check-blocked-returns-key",
              ac_mod.check_blocked(["email:slow@test.com", "email:other@test.com"]) == "email:slow@test.com")
        state = ac_mod.admin_summary()
        check("unit-summary-blocks", state["totals"]["active_blocks"] == 1, str(state["totals"]))
        check("unit-summary-events", state["totals"]["events_total"] == 10, str(state["totals"]))
        # Unblock lifts the block but keeps the history.
        check("unit-unblock-true", ac_mod.unblock("email:slow@test.com") is True)
        check("unit-unblocked", ac_mod.is_blocked("email:slow@test.com") is False)
        check("unit-unblock-unknown-false", ac_mod.unblock("email:nobody@test.com") is False)
        # Device identities auto-block the same way.
        for _ in range(7):
            ac_mod.record_event("rapid_register", "device:dev-abuse-1", "new account")
        check("unit-device-blocked", ac_mod.is_blocked("device:dev-abuse-1") is True)
        # IP signals only ever flag — 30 bursts = 150 points, no block.
        for _ in range(30):
            ac_mod.record_event("rate_limit_burst", "ip:203.0.113.99", "429 burst")
        check("unit-ip-never-blocked", ac_mod.is_blocked("ip:203.0.113.99") is False)
        check("unit-ip-flagged", any(
            f["identity"] == "ip:203.0.113.99" for f in ac_mod.admin_summary()["flagged"]))
        check("unit-check-blocked-skips-ip",
              ac_mod.check_blocked(["ip:203.0.113.99"]) is None)
        # An expired block no longer blocks.
        state = ac_mod._load_state()
        state["identities"]["email:slow@test.com"]["blocked_until"] = int(time.time()) - 10
        ac_mod._save_state(state)
        check("unit-expired-block-free", ac_mod.is_blocked("email:slow@test.com") is False)
        # Events list: newest first, limit respected.
        events = ac_mod.list_events(5)
        check("unit-events-limit", len(events) == 5, str(len(events)))
        check("unit-events-newest-first",
              events[0]["ts"] >= events[-1]["ts"], str(events[0]["ts"]))
        check("unit-events-cap-200", len(ac_mod.list_events(500)) <= 200)

    print("== api: fresh server on :8148 ==")
    kill_stale_server(PORT)
    with tempfile.TemporaryDirectory() as td:
        env = dict(os.environ)
        env["ADMIN_TOKEN"] = ADMIN_TOKEN
        env["SUPABASE_URL"] = ""
        env["SUPABASE_ANON_KEY"] = ""
        env["SUPABASE_SERVICE_KEY"] = ""
        env["SHORTSAGE_ANTICHEAT_DATA_DIR"] = td
        env["SHORTSAGE_ADMIN_DATA_DIR"] = td
        env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(PORT)],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.time() + 60
            up = False
            while time.time() < deadline:
                code, _ = req("GET", "/api/health")
                if code == 200:
                    up = True
                    break
                time.sleep(1)
            check("api-health", up)
            check("admin-login-cookie", admin_login())
            code, body = req("GET", "/api/admin/anticheat")
            check("api-summary-no-token-401", code == 401, f"{code} {body}")
            code, body = req("GET", "/api/admin/anticheat", headers={"X-Admin-Token": "wrong"})
            check("api-summary-wrong-token-401", code == 401, f"{code} {body}")
            code, body = req("GET", "/api/admin/anticheat", headers=ADMIN)
            check("api-summary-200", code == 200 and body.get("totals", {}).get("events_total") == 0,
                  f"{code} {body}")
            code, body = req("GET", "/api/admin/anticheat/events", headers=ADMIN)
            check("api-events-200-empty", code == 200 and body.get("events") == [], f"{code} {body}")
            code, body = req("GET", "/api/admin/anticheat/events")
            check("api-events-no-token-401", code == 401, f"{code} {body}")
            code, body = req("POST", "/api/admin/anticheat/unblock", {"identity": "email:ghost@test.com"}, ADMIN)
            check("api-unblock-unknown-404", code == 404, f"{code} {body}")
            code, body = req("POST", "/api/admin/anticheat/unblock", {"identity": "email:ghost@test.com"})
            check("api-unblock-no-token-401", code == 401, f"{code} {body}")

            # Seed a blocked identity straight into the state file
            # (the server reads state from disk on every check).
            blocked_until = int(time.time()) + 3600
            state = {"identities": {
                "email:blocked@test.com": {
                    "score": 100, "flags": ["failed_login"],
                    "blocked_until": blocked_until, "reasons": ["failed_login"],
                },
            }}
            with open(os.path.join(td, "anticheat_state.json"), "w") as f:
                json.dump(state, f)
            code, body = req("POST", "/api/projects/does-not-exist/analyze",
                             headers={"X-User-Email": "blocked@test.com"})
            check("api-blocked-analyze-403", code == 403
                  and "temporarily blocked" in str(body.get("detail", "")).lower(), f"{code} {body}")
            check("api-blocked-no-score-leak", "100" not in str(body) and "failed_login" not in str(body),
                  str(body))
            code, body = req("POST", "/api/projects/does-not-exist/render",
                             headers={"X-User-Email": "blocked@test.com"})
            check("api-blocked-render-403", code == 403, f"{code} {body}")
            code, body = req("POST", "/api/projects/does-not-exist/analyze",
                             headers={"X-User-Email": "clean@test.com"})
            check("api-clean-analyze-not-403", code != 403, f"{code} {body}")
            code, body = req("GET", "/api/admin/anticheat", headers=ADMIN)
            check("api-summary-sees-block", code == 200
                  and body.get("totals", {}).get("active_blocks") == 1, f"{code} {body}")
            code, body = req("POST", "/api/admin/anticheat/unblock",
                             {"identity": "email:blocked@test.com"}, ADMIN)
            check("api-unblock-200", code == 200, f"{code} {body}")
            code, body = req("POST", "/api/projects/does-not-exist/analyze",
                             headers={"X-User-Email": "blocked@test.com"})
            check("api-unblocked-analyze-not-403", code != 403, f"{code} {body}")

            # An expired block (blocked_until in the past) does not block.
            state["identities"]["email:blocked@test.com"]["blocked_until"] = int(time.time()) - 5
            with open(os.path.join(td, "anticheat_state.json"), "w") as f:
                json.dump(state, f)
            code, body = req("POST", "/api/projects/does-not-exist/analyze",
                             headers={"X-User-Email": "blocked@test.com"})
            check("api-expired-block-not-403", code != 403, f"{code} {body}")

            # A high-score IP is flagged but never blocks a request.
            state = {"identities": {
                "ip:203.0.113.77": {
                    "score": 500, "flags": ["rate_limit_burst"],
                    "blocked_until": None, "reasons": ["rate_limit_burst"],
                },
            }}
            with open(os.path.join(td, "anticheat_state.json"), "w") as f:
                json.dump(state, f)
            code, body = req("POST", "/api/projects/does-not-exist/analyze",
                             headers={"X-User-Email": "clean@test.com",
                                      "X-Forwarded-For": "203.0.113.77"})
            check("api-high-score-ip-not-403", code != 403, f"{code} {body}")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()

    print(f"\nAnti-cheat tests: {passed} passed, {failed} failed")
    if failures:
        print("Failed:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
