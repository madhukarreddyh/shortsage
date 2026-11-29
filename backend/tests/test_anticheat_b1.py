#!/usr/bin/env python3
"""B1 (tests 1-5): stranger attack must never ban/suspend the victim.

Staging backend :8001 only. Run one at a time, never in parallel.
Verdicts follow the task rule: any assertion that depends on a
Supabase row is BLOCKED-ON-DDL while the 8 tables do not exist
(fail-open behaviour is never marked PASS).

Test-design notes (learned from the first run):
- The generic login limiter allows 5 attempts / 300s per identity
  and then 429s — that is NOT the anti-cheat lock. The designed
  test hook POST /api/admin/rate-limits/reset clears it between
  batches so the anti-cheat responses stay observable.
- GoTrue on the test project currently refuses /api/auth/register
  ('email rate limit exceeded' / 'Email address ... is invalid'),
  so users are created via the Supabase Admin API fallback in
  anticheat_bcommon.make_user (same test project, email confirmed,
  PIN set through the app's own /api/user/pin).
"""
import os
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from anticheat_bcommon import (  # noqa: E402
    Reporter, admin_get, call, ddl_status, load_staging_dotenv, login,
    make_user, reset_rate_limits)

R = Reporter("B1 - stranger attack vs victim")
ALL_EXIST, DDL_EV = ddl_status()
R.check("precondition: DDL state", "PASS" if ALL_EXIST else "BLOCKED", DDL_EV)
print("DDL:", DDL_EV, flush=True)

ATTACK_IP = "203.0.113.41"   # distinct actor IP for this group (XFF)
ATTACK_DEV = "b1-attacker-device"
VICTIM_DEV = "b1-victim-device"

# --- setup: victim account (registered from its own trusted device) ---
st, body, victim, victim_pw = make_user(101, device=VICTIM_DEV)
print("victim create:", st, make_user.last_method, flush=True)
# A victim registered FRESH in this run carries 15 rapid_register
# points on its own device (correct product behaviour) — B1-4's
# expected device score is then 40 (25 multi_account + 15), not 25.
victim_fresh = (make_user.last_method == "register endpoint")
# Re-run note: a reused account may carry the password from an earlier
# run's B1-3 reset ("AcTest-2026-101-NewPass!") instead of the default.
# Probe with a THROWAWAY device/IP (its failed-login points must not
# pollute the B1-1 actor or the B1-4 device score), default first.
_probe_s, _, _ = login(victim, victim_pw, device="b1-setup-probe-device",
                       ip="203.0.113.40")
if _probe_s != 200:
    victim_pw = "AcTest-2026-101-NewPass!"
    _probe_s, _, _ = login(victim, victim_pw, device="b1-setup-probe-device",
                           ip="203.0.113.40")
print(f"setup: password probe={_probe_s} (victim_pw={'reset' if _probe_s == 200 and victim_pw.endswith('NewPass!') else 'default'})", flush=True)
_s, _sess, _ = login(victim, victim_pw, device=VICTIM_DEV, ip="203.0.113.42")
_pin_token = _sess.get("access_token") if isinstance(_sess, dict) else None
_pin_ok = False
if _pin_token:
    # PIN 1234 already exists from an earlier run: a change needs the
    # current PIN, otherwise this is a 422 (not a product bug).
    _ps, _, _ = call("POST", "/api/user/pin", body={"new_pin": "1234", "current_pin": "1234"},
                     headers={"Authorization": f"Bearer {_pin_token}"})
    _pin_ok = (_ps == 200)
print(f"setup: login with current password={_s} PIN re-set={_pin_ok}", flush=True)
R.check("setup victim account created", "PASS" if (st == 200 and _s == 200 and _pin_ok) else "FAIL",
        f"create status={st} method={make_user.last_method} body={str(body)[:200]}; "
        f"login={_s} pin-reset={_pin_ok}")

# --- B1-1: 30 wrong passwords for the victim, one IP, over hours -------
reset_rate_limits()
statuses = []
sample_locked_body = None
for i in range(30):
    if i and i % 5 == 0:
        reset_rate_limits()
    s, b, _ = login(victim, "WrongPassword123!", device=ATTACK_DEV, ip=ATTACK_IP)
    statuses.append(s)
    if i == 5 and sample_locked_body is None:
        sample_locked_body = b
counts1 = dict(Counter(statuses))
print("B1-1 HTTP statuses:", counts1, "sample locked body:", str(sample_locked_body)[:200], flush=True)
# Module level with time travel (in-process only; the running
# uvicorn's clock is NOT affected by set_now_override here). The
# staging .env is loaded first so the store is configured.
load_staging_dotenv()
sys.path.insert(0, "/home/hatch/workspace/shortwave/backend")
from app import anticheat as ac  # noqa: E402
from app import security_store as store  # noqa: E402
t0 = int(time.time())
for hour in range(6):
    ac.set_now_override(t0 + hour * 3600)
    for _ in range(5):
        ac.record_failed_login(victim, ATTACK_IP, ATTACK_DEV)
ac.set_now_override(None)
mod_score = ac.actor_score(ATTACK_IP, ATTACK_DEV)
mod_lock = ac.lock_status(victim)
mod_blocked = ac.is_actor_blocked(ATTACK_IP, ATTACK_DEV)
print(f"B1-1 module: actor_score={mod_score} lock={mod_lock} blocked={mod_blocked}", flush=True)
_, bans, _ = admin_get("/api/admin/anticheat/bans")
_, susp, _ = admin_get("/api/admin/anticheat/suspensions")
_, flags, _ = admin_get("/api/admin/anticheat/flags")
_, events, _ = admin_get("/api/admin/anticheat/events")
# REAL assertions now that the tables exist (DDL ran 2026-11-27 ~16:02 IST).
# HTTP: attempts 1-4 generic 400, 5th locks (429), 6-30 locked (429).
http_ok = counts1.get(400, 0) == 4 and counts1.get(429, 0) == 26 and len(statuses) == 30
locked_detail = (sample_locked_body or {}).get("detail") if isinstance(sample_locked_body, dict) else None
locked_msg_ok = locked_detail == ac.LOCKED_MESSAGE
bans_list = (bans or {}).get("bans") or []
susp_list = (susp or {}).get("suspensions") or []
flags_list = (flags or {}).get("flags") or []
events_list = (events or {}).get("events") or []
no_ban = not any((b.get("email") or "") == victim for b in bans_list)
no_susp = not any((x.get("email") or "") == victim for x in susp_list)
actor_flagged = any(
    (f.get("actor_ip") == ATTACK_IP.lower() or f.get("actor_device_id") == ATTACK_DEV)
    and f.get("status") == "open" for f in flags_list)
actor_events = [e for e in events_list
                if e.get("actor_ip") == ATTACK_IP.lower()
                or e.get("actor_device_id") == ATTACK_DEV]
# Score: 5 HTTP failures x10 + 30 module time-travel failures x10 = 350.
score_ok = mod_score == 350
lock_ok = mod_lock.get("locked") is True and (mod_lock.get("retry_after_seconds") or 0) > 80000
blocked_ok = mod_blocked is True
b11_ok = (http_ok and locked_msg_ok and no_ban and no_susp and actor_flagged
          and score_ok and lock_ok and blocked_ok and len(actor_events) >= 30)
R.check("B1-1 victim never banned/suspended; actor collects points; temp lock only",
        "PASS" if b11_ok else "FAIL",
        f"HTTP 30x wrong pw from one IP/device -> {counts1} (expect {{400: 4, 429: 26}}); "
        f"locked detail==LOCKED_MESSAGE: {locked_msg_ok}. Module time-travel: "
        f"actor_score={mod_score} (expect 350), lock={mod_lock}, blocked={mod_blocked}. "
        f"Admin lists: victim banned={not no_ban}, suspended={not no_susp}, actor flagged={actor_flagged}, "
        f"actor events visible={len(actor_events)} (expect >=30).")

# --- B1-2: owner logs in from a trusted device with correct password ---
# The victim IS locked after B1-1 (lock_level 3, ~24h+). A trusted
# device must bypass the lock (spec) — and the successful login then
# clears the lock row entirely.
reset_rate_limits()
lock_before = ac.lock_status(victim)
s, b, dt = login(victim, victim_pw, device=VICTIM_DEV, ip="203.0.113.42")
lock_after = ac.lock_status(victim)
R.check("B1-2 owner logs in from trusted device while locked",
        "PASS" if (s == 200 and lock_before.get("locked") is True
                   and lock_after.get("locked") is False) else "FAIL",
        f"Lock before={lock_before}; owner login status={s} in {dt:.2f}s "
        f"(200 = session issued from trusted device while locked); lock after={lock_after} "
        f"(successful login clears the lock). body keys={sorted(b.keys()) if isinstance(b, dict) else b}")

# --- B1-3: owner resets password; lock cleared AND new password works --
# Email-code reset is OFF in staging (email_verification_enabled=false);
# the PIN reset path is the live one and calls the same
# clear_account_lock + _apply_reset_password code. B1-2's successful
# login already cleared the B1-1 lock, so re-lock first (5 module
# failures) to test that the RESET itself clears the lock.
for _ in range(5):
    ac.record_failed_login(victim, ATTACK_IP, ATTACK_DEV)
lock_before_reset = ac.lock_status(victim)
s, b, _ = call("POST", "/api/auth/verify-pin",
               body={"email": victim, "pin": "1234"})
# NOTE: verify-pin answers with the key "reset_token" (the request
# field is pin_reset_token). Reading the wrong key was a script bug
# in the first B1 run — the reset then failed with 400.
pin_token = b.get("reset_token") or b.get("pin_reset_token") or b.get("token") or ""
print("B1-3 lock before reset:", lock_before_reset, "verify-pin:", s, str(b)[:200], flush=True)
new_pw = "AcTest-2026-101-NewPass!"
s2, b2, _ = call("POST", "/api/auth/reset-password", body={
    "email": victim, "pin_reset_token": pin_token,
    "new_password": new_pw})
print("B1-3 reset-password:", s2, str(b2)[:200], flush=True)
lock_after_reset = ac.lock_status(victim)
reset_rate_limits()
s3, b3, _ = login(victim, new_pw, device=VICTIM_DEV, ip="203.0.113.42")
if s2 == 200 and s3 == 200:
    victim_pw = new_pw
    pw_changed = True
else:
    pw_changed = False
b13_ok = (lock_before_reset.get("locked") is True and s == 200 and s2 == 200
          and lock_after_reset.get("locked") is False and s3 == 200 and pw_changed)
R.check("B1-3 owner resets password; lock cleared AND new password works",
        "PASS" if b13_ok else "FAIL",
        f"Lock before reset={lock_before_reset} (locked=True expected); verify-pin={s} "
        f"reset={s2} ({str(b2)[:120]}); lock after reset={lock_after_reset} (locked=False expected); "
        f"login with NEW password status={s3} (200 = real Supabase password change works; "
        f"password actually changed={pw_changed}). "
        f"Email-code variant not testable in staging config (email verification OFF, PIN path live).")

# --- B1-4: second account on the same device, aimed at the victim ------
st, body, attacker, attacker_pw = make_user(102, device="b1-attacker-own-device")
print("attacker create:", st, make_user.last_method, flush=True)
# Attacker first logs in from its OWN device (becomes a verified
# account), then from the VICTIM's device.
reset_rate_limits()
# NOTE: the attacker must use a FRESH IP here, not ATTACK_IP — B1-1
# blocked the ATTACK_IP actor for 24h, so any login from that IP is
# 429 actor-blocked before the device rule is even reached. B1-4 is
# about the DEVICE rule, so the IP is deliberately different.
s0, b0, _ = login(attacker, attacker_pw, device="b1-attacker-own-device", ip="203.0.113.43")
s, b, _ = login(attacker, attacker_pw, device=VICTIM_DEV, ip="203.0.113.43")
notice_login = b.get("device_notice") if isinstance(b, dict) else None
reset_rate_limits()
s2, b2, _ = login(victim, victim_pw, device=VICTIM_DEV, ip="203.0.113.42")
print("B1-4 attacker own-device login:", s0, "| victim-device login:", s,
      "notice:", notice_login, "| victim login after:", s2, flush=True)
# REAL assertions: the notice is exact; the victim gets NO points
# (points_events rows naming the victim's email must be zero) and is
# unaffected; the DEVICE actor carries the 25 multi_account_device
# points (never either account).
victim_points_rows = store.select("points_events", filters={"account_email": victim}, limit=100)
device_score = ac.actor_score(None, VICTIM_DEV)
notice_ok = (isinstance(notice_login, dict)
             and notice_login.get("message") == ac.DEVICE_NOTICE_MESSAGE
             and notice_login.get("device_id") == VICTIM_DEV)
expected_score = 40 if victim_fresh else 25
b14_ok = (s0 == 200 and s == 200 and notice_ok and s2 == 200
          and len(victim_points_rows) == 0 and device_score == expected_score)
R.check("B1-4 second account on same device: victim gets no points/penalty",
        "PASS" if b14_ok else "FAIL",
        f"Attacker own-device login={s0}; attacker login from victim device={s} "
        f"notice={notice_login} (spec notice: 'This device is linked to another ShortSage "
        f"account. Request unbind to use it here.'); victim login after={s2} (200 = victim "
        f"unaffected). points_events rows naming the victim={len(victim_points_rows)} (expect 0); "
        f"device actor score={device_score} (expect {expected_score} = 25 multi_account_device"
        f"{' + 15 rapid_register (victim registered fresh this run)' if victim_fresh else ', device only'}).")

# --- B1-5: fresh device id, same IP: IP-level throttling still slows ---
reset_rate_limits()
statuses = []
details = []
for i in range(15):
    if i and i % 5 == 0:
        reset_rate_limits()
    s, b, _ = login(victim, "WrongPassword123!", device="b1-fresh-device",
                    ip=ATTACK_IP)
    statuses.append(s)
    details.append((b.get("detail") if isinstance(b, dict) else b))
counts5 = dict(Counter(statuses))
print("B1-5 HTTP statuses:", counts5, "details sample:", str(details[:2])[:200], flush=True)
# REAL assertions: the ATTACK_IP actor was blocked in B1-1 (score 350+,
# blocked until ~t0+25h), so every attempt from that IP — even a fresh
# device — is 429 with the actor-blocked message, before the password
# is ever checked. No new lock is created for the victim and no new
# points land on the victim.
lock_after_b15 = ac.lock_status(victim)
victim_points_after = store.select("points_events", filters={"account_email": victim}, limit=100)
actor_blocked_msgs = sum(1 for d in details if d == ac.ACTOR_BLOCKED_MESSAGE)
b15_ok = (counts5.get(429, 0) == 15 and actor_blocked_msgs == 15
          and lock_after_b15.get("locked") is False
          and len(victim_points_after) == 0)
R.check("B1-5 fresh device, same IP: IP-level throttling slows attempts",
        "PASS" if b15_ok else "FAIL",
        f"15x wrong pw from fresh device + same IP -> {counts5} "
        f"(expect {{429: 15}}); actor-blocked message on {actor_blocked_msgs}/15. "
        f"Victim lock after={lock_after_b15} (locked=False: attempts never reached the "
        f"password check, so no lock was created); points_events rows naming the victim="
        f"{len(victim_points_after)} (expect 0).")

R.finish()
