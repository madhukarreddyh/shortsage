"""New-device lockdown handling tests for ShortSage (stdlib only —
run with the backend venv).

Starts a fresh uvicorn on port 8171 with ADMIN_TOKEN=test123 and ALL
SHORTSAGE_*_DATA_DIR overrides pointed at a throwaway temp dir, so the
live backend/data/ files are never touched (the suite hashes the live
emergency.json + notifications.json before and after and fails if
either changed). Admin calls use a real admin SESSION token minted
with the app's own admin_auth.create_admin_session, exactly as
test_security.py does — never the raw token in the XFF tests.

Covers:
  (a) a valid admin session from a fresh TEST-NET IP makes admin calls
      -> lockdown engages via new_admin_ip;
  (b) unlock via the API -> lockdown off AND that IP is in the known
      list; unlocking from a NEVER-SEEN IP also trusts that IP;
  (c) a second admin call from the same IP -> NO lockdown;
  (d) with the new_admin_ip switch OFF -> a fresh TEST-NET IP does
      NOT lock (but is still learned); the switch is restored ON;
  (e) DELETE a known IP -> gone from the list + an audit row exists;
  (f) DELETE an unknown IP -> 404.

All IPs are 203.0.113.x (TEST-NET, never real). The new_admin_ip
default stays ON at the end, as do all other triggers.

Run:  backend/.venv/bin/python backend/tests/test_emergency_ips.py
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

ROOT = Path(__file__).resolve().parent.parent  # backend/
sys.path.insert(0, str(ROOT))

BASE = ["http://127.0.0.1:8171"]
ADMIN_TOKEN = "test123"
ADMIN = {"X-Admin-Token": ADMIN_TOKEN}

# TEST-NET IPs (RFC 5737 — never real addresses).
IP_BOOT = "203.0.113.201"   # first admin IP: bootstraps the known list
IP_A = "203.0.113.202"      # fresh IP that triggers the lockdown in (a)
IP_B = "203.0.113.203"      # fresh IP for the switch-OFF check in (d)
IP_C = "203.0.113.204"      # never-seen IP that unlocks in (b)
IP_UNKNOWN = "203.0.113.209"

# Every data-dir override the backend honours -> the temp dir, so no
# suite write can ever land in the live backend/data/.
_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_EMERGENCY_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_RATE_LIMITS_DATA_DIR",
    "SHORTSAGE_RATIOS_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
]

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def req(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    r = urllib.request.Request(BASE[0] + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def _hash(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def main() -> int:
    # Live-data guard: the suite must not change these two files.
    live_before = {n: _hash(ROOT / "data" / n) for n in ("emergency.json", "notifications.json")}

    tmpdir = Path(tempfile.mkdtemp(prefix="emergency_ips_"))
    seed = {
        "lockdown": False, "reason": None, "triggered_by": None, "triggered_at": None,
        "auto_lockdown": {"admin_login_burst": True, "sqli_burst": True,
                          "auth_failures": True, "mass_delete": True,
                          "new_admin_ip": True},
        "known_admin_ips": [],
    }
    (tmpdir / "emergency.json").write_text(json.dumps(seed, indent=2), encoding="utf-8")
    (tmpdir / "security_events.json").write_text(json.dumps({"events": []}), encoding="utf-8")

    # Mint a real admin session token with the app's own code (the
    # server verifies it against the same ADMIN_TOKEN=test123).
    os.environ["ADMIN_TOKEN"] = ADMIN_TOKEN
    from app import admin_auth as admin_auth_mod
    from app import emergency as emergency_mod

    session = admin_auth_mod.create_admin_session("admin@shortsage.test")
    assert session, "could not mint an admin session (ADMIN_TOKEN unset?)"
    SESSION = {"X-Admin-Token": session["token"]}

    # The new_admin_ip default must be ON in code, not just in our seed.
    check("new_admin_ip default is ON in code",
          emergency_mod._seed()["auto_lockdown"]["new_admin_ip"] is True)

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1",
               SUPABASE_URL="", SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    for var in _DATA_DIR_VARS:
        env[var] = str(tmpdir)

    proc = None
    server_log = tmpdir / "uvicorn.log"
    log_f = open(server_log, "w", encoding="utf-8")
    try:
        for port in (8171, 18171, 18172, 18173, 18174):
            BASE[0] = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [str(ROOT / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
                 "--port", str(port), "--log-level", "warning"],
                cwd=ROOT, env=env, stdout=log_f, stderr=subprocess.STDOUT, text=True,
            )
            ok = False
            for _ in range(40):
                if proc.poll() is not None:
                    break  # died on bind (port busy) — try the next port
                try:
                    status, _ = req("GET", "/api/health")
                    if status == 200:
                        a_status, _ = req("GET", "/api/admin/emergency", headers=ADMIN)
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

        def admin_state(ip: str):
            """GET /api/admin/emergency as the session admin from ip."""
            status, text = req("GET", "/api/admin/emergency",
                               headers={**SESSION, "X-Forwarded-For": ip})
            return status, body_json(text)

        def public_status():
            status, text = req("GET", "/api/emergency/status")
            return status, body_json(text)

        def audit_events(source: str = "admin"):
            status, text = req("GET", f"/api/admin/audit?source={source}&limit=100",
                               headers={**SESSION, "X-Forwarded-For": IP_BOOT})
            assert status == 200, f"audit read failed: {status} {text[:200]}"
            return body_json(text).get("events", [])

        # --- (a) fresh TEST-NET IP with a valid session -> lockdown ----
        print("== (a) new admin IP triggers lockdown ==")
        status, st = admin_state(IP_BOOT)
        check("bootstrap admin call 200", status == 200, str(status))
        check("first IP bootstraps the known list", IP_BOOT in (st.get("known_admin_ips") or []),
              str(st.get("known_admin_ips")))
        check("no lockdown after bootstrap", st.get("lockdown") is False, str(st.get("lockdown")))
        status, _ = req("GET", "/api/admin/emergency",
                        headers={**SESSION, "X-Forwarded-For": IP_A})
        check("admin call from fresh IP_A 200 (admin exempt)", status == 200, str(status))
        status, pub = public_status()
        check("lockdown ON after fresh IP", status == 200 and pub.get("lockdown") is True,
              f"{status} {pub}")
        check("triggered by new_admin_ip",
              "new IP" in str(pub.get("triggered_by") or ""), str(pub.get("triggered_by")))
        status, st = admin_state(IP_BOOT)
        check("IP_A is in the known list", IP_A in (st.get("known_admin_ips") or []),
              str(st.get("known_admin_ips")))

        # --- (b) unlock -> off + IP known; fresh-IP unlock trusts it ---
        print("== (b) unlock releases + trusts the unlocking IP ==")
        status, text = req("POST", "/api/admin/emergency/unlock",
                           headers={**SESSION, "X-Forwarded-For": IP_A})
        check("unlock from IP_A 200", status == 200, f"{status} {text[:200]}")
        status, pub = public_status()
        check("lockdown OFF after unlock", pub.get("lockdown") is False, str(pub))
        status, st = admin_state(IP_BOOT)
        check("IP_A still known after unlock", IP_A in (st.get("known_admin_ips") or []),
              str(st.get("known_admin_ips")))
        check("unlock wrote an audit row",
              any(e.get("event") == "emergency_unlocked" for e in audit_events()),
              "no emergency_unlocked row in the admin audit log")
        # Unlocking from a NEVER-SEEN IP must trust that IP too.
        status, text = req("POST", "/api/admin/emergency/lockdown",
                           {"reason": "test re-lock for unlock-trust check"},
                           headers={**SESSION, "X-Forwarded-For": IP_BOOT})
        check("manual re-lock 200", status == 200, f"{status} {text[:200]}")
        status, pub = public_status()
        check("re-locked", pub.get("lockdown") is True, str(pub))
        status, text = req("POST", "/api/admin/emergency/unlock",
                           headers={**SESSION, "X-Forwarded-For": IP_C})
        check("unlock from never-seen IP_C 200", status == 200, f"{status} {text[:200]}")
        status, pub = public_status()
        check("lockdown OFF after IP_C unlock", pub.get("lockdown") is False, str(pub))
        status, st = admin_state(IP_BOOT)
        check("IP_C is now in the known list", IP_C in (st.get("known_admin_ips") or []),
              str(st.get("known_admin_ips")))

        # --- (c) same IP again -> NO lockdown ---------------------------
        print("== (c) known IP does not lock again ==")
        status, st = admin_state(IP_A)
        check("second admin call from IP_A 200", status == 200, str(status))
        status, pub = public_status()
        check("still no lockdown", pub.get("lockdown") is False
              and pub.get("triggered_by") is None, str(pub))

        # --- (d) switch OFF -> fresh IP does NOT lock -------------------
        print("== (d) new_admin_ip OFF: fresh IP does not lock ==")
        status, text = req("PATCH", "/api/admin/emergency",
                           {"auto_lockdown": {"new_admin_ip": False}},
                           headers={**SESSION, "X-Forwarded-For": IP_BOOT})
        st = body_json(text)
        check("switch OFF 200", status == 200, f"{status} {text[:200]}")
        check("switch reads OFF", st.get("auto_lockdown", {}).get("new_admin_ip") is False,
              str(st.get("auto_lockdown")))
        status, _ = req("GET", "/api/admin/emergency",
                        headers={**SESSION, "X-Forwarded-For": IP_B})
        check("admin call from fresh IP_B 200", status == 200, str(status))
        status, pub = public_status()
        check("no lockdown with switch OFF", pub.get("lockdown") is False, str(pub))
        status, st = admin_state(IP_BOOT)
        check("IP_B still learned (no lock, but known)",
              IP_B in (st.get("known_admin_ips") or []), str(st.get("known_admin_ips")))
        status, text = req("PATCH", "/api/admin/emergency",
                           {"auto_lockdown": {"new_admin_ip": True}},
                           headers={**SESSION, "X-Forwarded-For": IP_BOOT})
        st = body_json(text)
        check("switch restored ON", status == 200
              and st.get("auto_lockdown", {}).get("new_admin_ip") is True,
              f"{status} {text[:200]}")

        # --- (e) DELETE a known IP --------------------------------------
        print("== (e) DELETE a known IP ==")
        status, text = req("DELETE", f"/api/admin/emergency/known-ips/{IP_B}",
                           headers={**SESSION, "X-Forwarded-For": IP_BOOT})
        gone = body_json(text)
        check("DELETE known IP_B 200", status == 200, f"{status} {text[:200]}")
        check("response list drops IP_B", IP_B not in (gone.get("known_admin_ips") or []),
              str(gone.get("known_admin_ips")))
        status, st = admin_state(IP_BOOT)
        check("IP_B gone from the list", IP_B not in (st.get("known_admin_ips") or []),
              str(st.get("known_admin_ips")))
        check("DELETE wrote an audit row",
              any(e.get("event") == "emergency_known_ip_removed"
                  and IP_B in str(e.get("detail") or "") for e in audit_events()),
              "no emergency_known_ip_removed row for IP_B in the admin audit log")
        status, text = req("GET", "/api/admin/emergency/events?limit=100",
                           headers={**SESSION, "X-Forwarded-For": IP_BOOT})
        evs = body_json(text).get("events", [])
        check("security event logged for the removal",
              any(e.get("type") == "admin_ip_removed" and e.get("ip") == IP_B for e in evs),
              f"{len(evs)} events")

        # --- (f) DELETE an unknown IP -> 404 ----------------------------
        print("== (f) DELETE an unknown IP ==")
        status, text = req("DELETE", f"/api/admin/emergency/known-ips/{IP_UNKNOWN}",
                           headers={**SESSION, "X-Forwarded-For": IP_BOOT})
        check("DELETE unknown IP 404", status == 404, f"{status} {text[:200]}")

        # --- final state --------------------------------------------------
        print("== final state ==")
        status, st = admin_state(IP_BOOT)
        check("lockdown OFF at end", st.get("lockdown") is False, str(st.get("lockdown")))
        check("new_admin_ip ON at end",
              st.get("auto_lockdown", {}).get("new_admin_ip") is True,
              str(st.get("auto_lockdown")))
        check("other triggers still ON at end",
              all(st.get("auto_lockdown", {}).get(k) is True
                  for k in ("admin_login_burst", "sqli_burst", "auth_failures", "mass_delete")),
              str(st.get("auto_lockdown")))
        live_after = {n: _hash(ROOT / "data" / n) for n in ("emergency.json", "notifications.json")}
        check("live backend/data untouched", live_after == live_before,
              f"before={live_before} after={live_after}")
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
        shutil.rmtree(tmpdir, ignore_errors=True)

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("ALL GREEN")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
