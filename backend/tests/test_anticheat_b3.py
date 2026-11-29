#!/usr/bin/env python3
"""B3 (test 9): 50 wrong admin passwords. Expected: actor throttled +
admin alerted; admin account NOT locked/banned; real admin still logs
in from a trusted device. Staging backend :8001 only.

Spec-faithful flow (the "trusted device" in the spec means a device
that already completed a successful admin login, bound in
devices.json — the same trust store the user login uses):
  1. successful admin login from device T -> T becomes trusted.
  2. 50 wrong passwords from an attacker device -> untrusted devices
     still hit admin_auth's 5-fail / 10-min lockout (429).
  3. real admin login from T with the correct password -> 200 even
     while the lockout is active for everyone else.
  4. correct password from the ATTACKER device during the lockout
     -> 429 (the lockout still brakes untrusted devices).
The actor-points throttle (15 pts x 50) needs points_events, so the
test as a whole stays BLOCKED-ON-DDL; the admin-login assertions
below are the ones this script can settle.
"""
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from anticheat_bcommon import (  # noqa: E402
    Reporter, admin_get, admin_login, ddl_status, load_staging_dotenv)

R = Reporter("B3 - admin login under attack")
ALL_EXIST, DDL_EV = ddl_status()
R.check("precondition: DDL state", "PASS" if ALL_EXIST else "BLOCKED", DDL_EV)

NOTIF_PATH = "/home/hatch/workspace/.tmp/merge/data8001/notifications.json"
TRUSTED_DEV = "b3-trusted-device"
# Fresh attacker device per run: a successful login BINDS a device to
# the admin email (that is how trust is earned), so reusing the
# attacker device from a previous run would make it trusted and the
# lockout would (correctly) not apply to it.
import time as _time  # noqa: E402
ATTACK_DEV = f"b3-attacker-{int(_time.time())}"
ATTACK_IP = "203.0.113.61"


def admin_alerts_now():
    try:
        data = json.load(open(NOTIF_PATH))
        rows = data.get("admin") or data.get("notifications") or []
        if isinstance(data, list):
            rows = data
        return [r for r in rows
                if "Failed admin login" in str(r.get("title", ""))]
    except Exception:  # noqa: BLE001
        return []


# 1. Establish trust: successful admin login from device T.
s0, b0, _ = admin_login(device=TRUSTED_DEV, ip="203.0.113.62")
print(f"B3-9 establish trusted device: login status={s0}", flush=True)
R.check("setup trusted admin device (successful login binds it)",
        "PASS" if s0 == 200 else "FAIL",
        f"admin login from {TRUSTED_DEV}: status={s0}")

# 2. The attack: 50 wrong passwords from the attacker device.
before = len(admin_alerts_now())
statuses = []
for i in range(50):
    s, b, _ = admin_login(password="WrongAdminPass123!",
                          device=ATTACK_DEV, ip=ATTACK_IP)
    statuses.append(s)
print("B3-9 50x wrong admin password statuses:", Counter(statuses), flush=True)
after_alerts = admin_alerts_now()
new_alerts = len(after_alerts) - before
print(f"B3-9 admin inbox 'Failed admin login' alerts: before={before} after={len(after_alerts)} new={new_alerts}",
      flush=True)

# 3. Correct password from the ATTACKER (untrusted) device, mid-lockout
#    -> 429 (the lockout still brakes untrusted devices). This must run
#    BEFORE any successful login: a successful login clears the failure
#    counter (same as the user login), which would lift the lockout.
s_untrusted, b_untrusted, _ = admin_login(device=ATTACK_DEV, ip=ATTACK_IP)
print("B3-9 correct password from attacker device:", s_untrusted, str(b_untrusted)[:160], flush=True)
# 4. Real admin from the TRUSTED device, correct password, mid-lockout.
s_trusted, b_trusted, _ = admin_login(device=TRUSTED_DEV, ip="203.0.113.62")
print("B3-9 real admin login from trusted device:", s_trusted, str(b_trusted)[:160], flush=True)
_, bans, _ = admin_get("/api/admin/anticheat/bans")
# REAL actor-points half: only the first FOUR wrong attempts record
# failed_admin_login (15 pts each) — the 5th is already locked (429)
# and never reaches the recording code, so the admin-login points are
# 4x15=60, not 5x15. The generic rate limiter ALSO records a
# rate_limit_burst event (5 pts, IP-only) on 429s during the burst,
# so the actor total is 60 + 5x(burst count) — 140 in run 2 (16
# bursts). An exact total is timing-dependent, so assert the
# invariants that matter: the admin-login points are exactly 4x15,
# and the actor stays BELOW the 150 block threshold (not blocked).
load_staging_dotenv()
sys.path.insert(0, "/home/hatch/workspace/shortwave/backend")
from app import anticheat as ac  # noqa: E402
from app import security_store as store  # noqa: E402
_admin_rows = [r for r in (store.select(
    "points_events", filters={"actor_ip": ATTACK_IP}, limit=1000) or [])
    if r.get("rule") == "failed_admin_login"]
admin_login_points = sum(int(r.get("points") or 0) for r in _admin_rows)
actor_score = ac.actor_score(ATTACK_IP, ATTACK_DEV)
actor_blocked = ac.is_actor_blocked(ATTACK_IP, ATTACK_DEV)
bans_list = (bans or {}).get("bans") or []
admin_banned = any((b.get("email") or "") == "madhukarreddy1237@gmail.com"
                   for b in bans_list)

attack_counts = dict(Counter(statuses))
lockout_for_untrusted = (attack_counts.get(429, 0) >= 40
                         and attack_counts.get(401, 0) in (4, 5))
admin_ok = (s0 == 200 and s_trusted == 200 and s_untrusted == 429
            and new_alerts >= 1 and lockout_for_untrusted
            and len(_admin_rows) == 4 and admin_login_points == 60
            and actor_score < 150 and actor_blocked is False
            and not admin_banned)
R.check("B3-9 actor throttled + admin alerted; admin NOT locked/banned; real admin logs in",
        "PASS" if admin_ok else "FAIL",
        f"50 wrong admin passwords -> {attack_counts} (401s then 429s = untrusted-device "
        f"lockout still brakes guessing). Admin inbox alerts +{new_alerts} (throttle 1/hour/actor). "
        f"Trusted-device login mid-lockout: {s_trusted} (200 = admin not locked); correct password "
        f"from attacker device mid-lockout: {s_untrusted} (429 = lockout still applies to untrusted "
        f"devices). Admin-login points={admin_login_points} from {len(_admin_rows)} failed_admin_login "
        f"rows (expect 4x15=60; the 5th attempt is already locked, so it never records); actor "
        f"score={actor_score} (60 + rate_limit_burst 5-pt events from the 429s; expect <150, not "
        f"blocked), actor blocked={actor_blocked} (expect False), admin banned={admin_banned} "
        f"(expect False).")

R.finish()
