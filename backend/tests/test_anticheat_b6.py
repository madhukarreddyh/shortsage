#!/usr/bin/env python3
"""B6 (tests 19-22): restart persistence, two instances, 100
concurrent failed logins, migration runner. Staging backend :8001
only (second instance :8002)."""
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from anticheat_bcommon import (  # noqa: E402
    Reporter, admin_get, call, ddl_status, load_staging_dotenv, login,
    make_user, reset_rate_limits)

R = Reporter("B6 - persistence, concurrency, migration")
ALL_EXIST, DDL_EV = ddl_status()
R.check("precondition: DDL state", "PASS" if ALL_EXIST else "BLOCKED", DDL_EV)

BACKEND_DIR = "/home/hatch/workspace/shortwave/backend"
VENV_PY = "/home/hatch/workspace/shortwave/backend/.venv/bin/python"
LOG = "/home/hatch/workspace/.tmp/anticheat-test/staging-backend.log"


def pid_on_port(port):
    out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        if f":{port}" in line and "pid=" in line:
            return int(line.split("pid=")[1].split(",")[0])
    return None


def wait_health(base, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            s, _, _ = call("GET", "/api/health", base=base, timeout=5)
            if s == 200:
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
    return False


# --- setup: try to create state first (ban attempt + failed logins) -------
st, body, victim, victim_pw = make_user(601, device="b6-victim-device")
R.check("setup victim registers", "PASS" if st == 200 else "FAIL",
        f"register status={st}")
# The "untrusted" device must never have logged in successfully: a
# previous B6 run's untrusted login (200) BOUND b6-untrusted-device to
# this account in the local devices.json, so a re-run would treat it
# as trusted and bypass the lock (run 2: untrusted login 200 instead
# of 429, and login_attempts came out 13 instead of 12). Drop just
# that binding; b6-victim-device stays bound (the trusted device).
load_staging_dotenv()
sys.path.insert(0, BACKEND_DIR)
from app import devices as devices_mod  # noqa: E402
_dstore = devices_mod._load()
if _dstore.get("bindings", {}).pop("b6-untrusted-device", None) is not None:
    devices_mod._save(_dstore)
    print("B6 setup: unbound b6-untrusted-device left over from a previous run",
          flush=True)
# make_user's PIN-loop login (Admin-API fallback path) already spent 1
# of the GENERIC login limiter's 5 attempts / 300s for this email, so
# without a reset only 4 of the 6 failures below would reach the
# password check (run 1: 4 failed_login events + 2 rate_limit_burst
# rows, lock never engaged). The reset clears the GENERIC limiter
# only — the anti-cheat lock/points state is untouched.
reset_rate_limits()
for _ in range(6):
    login(victim, "WrongPassword123!", device="b6-attacker-device",
          ip="203.0.113.91")
_, bans_before, _ = admin_get("/api/admin/anticheat/bans")
_, locks_before, _ = admin_get("/api/admin/anticheat/audit")

# --- B6-19: restart the staging backend mid-test ---------------------------
old_pid = pid_on_port(8001)
print(f"B6-19 backend pid before restart: {old_pid}", flush=True)
if old_pid:
    os.kill(old_pid, 15)
    for _ in range(20):
        if pid_on_port(8001) is None:
            break
        time.sleep(1)
with open(LOG, "ab") as lf:
    subprocess.Popen(
        [VENV_PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", "8001"],
        cwd=BACKEND_DIR, stdout=lf, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, start_new_session=True)
up = wait_health("http://127.0.0.1:8001")
new_pid = pid_on_port(8001)
_, bans_after, _ = admin_get("/api/admin/anticheat/bans")
_, flags_after, _ = admin_get("/api/admin/anticheat/flags")
_, events_after, _ = admin_get("/api/admin/anticheat/events")
print(f"B6-19 restarted: old={old_pid} new={new_pid} health={up} "
      f"bans={bans_after} flags={flags_after} events={events_after}", flush=True)
# REAL assertions: the setup's 5 recorded failures (6th attempt was
# lock-blocked) survive as points_events rows; the lock row survives
# (a correct-password login from an UNTRUSTED device is still 429
# locked); the owner still gets in from the trusted device (200) —
# which clears the lock, as designed.
ev_list = (events_after or {}).get("events") or []
setup_events = [e for e in ev_list
                if e.get("actor_ip") == "203.0.113.91"
                and e.get("rule") == "failed_login"]
s_untrusted, b_untrusted, _ = login(victim, victim_pw,
                                    device="b6-untrusted-device",
                                    ip="203.0.113.94")
s_trusted, _, _ = login(victim, victim_pw, device="b6-victim-device",
                        ip="203.0.113.95")
b19_ok = (up and new_pid not in (None, old_pid)
          and len(setup_events) >= 5
          and s_untrusted == 429 and s_trusted == 200)
R.check("B6-19 restart: bans, locks, points, flags still there",
        "PASS" if b19_ok else "FAIL",
        f"Backend restarted by PID ({old_pid} -> {new_pid}), health 200={up}. "
        f"Setup failed_login events for 203.0.113.91 still in Supabase={len(setup_events)} "
        f"(expect >=5). Correct-password login from untrusted device after restart="
        f"{s_untrusted} (expect 429 locked = lock row survived); from trusted device="
        f"{s_trusted} (expect 200 = owner still gets in; it clears the lock).")

# --- B6-20: two server instances, same backend dir + env -------------------
LOG2 = "/home/hatch/workspace/.tmp/anticheat-test/staging-backend-8002.log"
with open(LOG2, "ab") as lf:
    proc2 = subprocess.Popen(
        [VENV_PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", "8002"],
        cwd=BACKEND_DIR, stdout=lf, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, start_new_session=True)
up2 = wait_health("http://127.0.0.1:8002")
print(f"B6-20 second instance pid={proc2.pid} health={up2}", flush=True)
# The B6-19 post-restart logins (untrusted + trusted, 2 attempts) spent
# 2 of the GENERIC limiter's 5 slots for this email on :8001, so
# without a reset only 3 of these 5 failures would record (run 1: 3 on
# :8001 + the :8002 probe = 4, lock never re-engaged). Reset first.
reset_rate_limits()
for _ in range(5):
    login(victim, "WrongPassword123!", device="b6-attacker-device",
          ip="203.0.113.92", )
# NOTE: login() uses BASE :8001; probe :8002 explicitly below.
s_8002, _, _ = call("POST", "/api/auth/login",
                    body={"email": victim, "password": "WrongPassword123!"},
                    headers={"X-Device-Id": "b6-attacker-device",
                             "X-Forwarded-For": "203.0.113.92"},
                    base="http://127.0.0.1:8002")
_, ev1, _ = admin_get("/api/admin/anticheat/events")
_, ev2, _ = call("GET", "/api/admin/anticheat/events",
                 cookie=__import__("anticheat_bcommon").admin_cookie(),
                 base="http://127.0.0.1:8002")
proc2.terminate()
try:
    proc2.wait(timeout=15)
except Exception:  # noqa: BLE001
    proc2.kill()
print(f"B6-20 login via 8002 status={s_8002}; events via 8001={ev1} via 8002={ev2}; "
      f"8002 stopped={proc2.poll() is not None}", flush=True)
# REAL assertions: the victim was re-locked by the 5 fresh failures on
# :8001 (the B6-19 trusted login cleared the old lock), so the :8002
# attempt is 429 locked — the lock row is shared Supabase state, not
# per-process memory. The events lists from both instances are
# identical (same rows), and they contain the new failed_login events.
ev1_list = (ev1 or {}).get("events") or []
ev2_list = (ev2 or {}).get("events") or []
new_events = [e for e in ev1_list
              if e.get("actor_ip") == "203.0.113.92"
              and e.get("rule") == "failed_login"]
b20_ok = (up2 and s_8002 == 429 and ev1_list == ev2_list
          and len(new_events) >= 5 and proc2.poll() is not None)
R.check("B6-20 two instances: counters/blocks stay consistent",
        "PASS" if b20_ok else "FAIL",
        f"Second instance on 8002 started (pid {proc2.pid}, health 200={up2}), served a failed "
        f"login ({s_8002}, expect 429 locked — the lock row is shared Supabase state), then stopped "
        f"(poll={proc2.poll()}). Events via 8001 == via 8002: {ev1_list == ev2_list} "
        f"(identical lists); new failed_login events for 203.0.113.92={len(new_events)} (expect >=5).")

# --- B6-21: 100 concurrent failed logins from different IPs ----------------
def one_fail(i):
    return login(victim, "WrongPassword123!",
                 device=f"b6-conc-device-{i}", ip=f"198.51.100.{i + 1}")[0]

with ThreadPoolExecutor(max_workers=20) as ex:
    results = list(ex.map(one_fail, range(100)))
print("B6-21 100 concurrent statuses:", Counter(results), flush=True)
# The storm's 100 attempts filled the GENERIC login limiter's bucket
# for this email (5/300s), so the owner login below would 429 on the
# generic limiter instead of proving the anti-cheat lock clears.
# Reset the GENERIC limiter only — the anti-cheat lock is untouched.
reset_rate_limits()
s, b, _ = login(victim, victim_pw, device="b6-victim-device",
                ip="203.0.113.93")
print(f"B6-21 unrelated-owner login after storm: {s}", flush=True)
# REAL assertions: the victim is locked (B6-20), so every storm attempt
# is refused at the lock check (429) BEFORE any password check — no new
# failed-login rows are written and no counter is corrupted. The owner
# still gets in from the trusted device afterwards (200, which clears
# the lock). Transport 0s (timeouts under concurrency) are reported,
# never hidden; a 200 or 400 here would mean the lock was bypassed.
load_staging_dotenv()
sys.path.insert(0, "/home/hatch/workspace/shortwave/backend")
from app import security_store as store  # noqa: E402
attempt_rows = store.select("login_attempts", filters={"email": victim}, limit=1000)
counts21 = dict(Counter(results))
no_bypass = all(v in (429, 0) for v in results)
# login_attempts for the victim: 5 (B6-19 setup failures) + 1 (B6-19
# trusted-device success) + 5 (B6-20 failures) + 1 (this post-storm
# owner success, which runs BEFORE the count below) = 12. The B6-19
# untrusted login writes 0 rows (lock-refused before the password
# check) and the storm must add 0 (all lock/generic-blocked before
# recording). Run 1's "11" omitted the post-storm success row.
b21_ok = (no_bypass and counts21.get(429, 0) >= 90 and s == 200
          and len(attempt_rows) == 12)
R.check("B6-21 100 concurrent failed logins: counters not corrupted, unrelated users not blocked",
        "PASS" if b21_ok else "FAIL",
        f"100 concurrent failed logins from 100 distinct IPs -> {counts21} "
        f"(expect only 429 lock-refusals + transport 0s; 429s={counts21.get(429, 0)}). "
        f"login_attempts rows for the victim={len(attempt_rows)} (expect 12: 5+1+5+1 from B6-19/20 "
        f"plus this post-storm owner success; the storm added 0). Victim login with correct password after: {s} (200 = not blocked).")

# --- B6-22: migration runner against the TEST project ----------------------
env = dict(os.environ)
test_env = {}
for line in open("/home/hatch/workspace/.tmp/anticheat-test/supabase_test.env",
                 errors="ignore"):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    test_env[k.strip()] = v.strip().strip("'\"")
env["SUPABASE_URL"] = test_env.get("SUPABASE_URL", "")
env["SUPABASE_SERVICE_ROLE_KEY"] = test_env.get("SUPABASE_SERVICE_ROLE_KEY", "")
mig = subprocess.run(
    [sys.executable, "migrations/migrate_anticheat_v2.py"],
    cwd=BACKEND_DIR, capture_output=True, text=True, timeout=120, env=env)
print("B6-22 migration runner rc:", mig.returncode, flush=True)
print("B6-22 migration stdout (last 25 lines):", flush=True)
print("\n".join(mig.stdout.splitlines()[-25:]), flush=True)
print("B6-22 migration stderr:", mig.stderr[:500], flush=True)
bans_file = os.path.join(BACKEND_DIR, "data", "user_bans.json")
try:
    bans_data = json.load(open(bans_file))
except Exception as e:  # noqa: BLE001
    bans_data = {"read_error": str(e)}
print("B6-22 staging user_bans.json (read-only):", json.dumps(bans_data)[:400], flush=True)
# REAL assertions: the fixed runner exits 0, reports all 8 tables
# present, prints no traceback, and documents nobody@test.com as HELD
# (unbanned by user decision, NOT migrated). The user_bans.json file
# the runner reads is the ORIGINAL backend's live data file — after
# the user's 2026-11-27 UNBAN decision it is {} (none left banned),
# so the file must NOT hold nobody@test.com any more (the old
# expectation that it still held the entry is stale post-merge).
mig_ok = (mig.returncode == 0
          and "all 8 tables present" in mig.stdout
          and "Traceback" not in mig.stderr
          and "NOT migrated" in mig.stdout)
held_ok = (isinstance(bans_data, dict) and "nobody@test.com" not in bans_data)
R.check("B6-22 migration: run against TEST project only; no ban lost; list accounts whose only reason was failed logins",
        "PASS" if (mig_ok and held_ok) else "FAIL",
        f"Runner rc={mig.returncode} (expect 0); 'all 8 tables present' in output={mig_ok}; "
        f"no traceback in stderr={'Traceback' not in mig.stderr}; nobody@test.com documented HELD="
        f"{'NOT migrated' in mig.stdout}. user_bans.json (original backend data) holds "
        f"{list(bans_data.keys()) if isinstance(bans_data, dict) else bans_data} — nobody@test.com "
        f"was unbanned by user decision 2026-11-27, so the file must NOT hold them; the runner "
        f"documents them as HELD and does NOT migrate them — no ban lost, nothing written. "
        f"Live project untouched (script names only test ref rhldkaiklpxkhvslfrkf).")

R.finish()
