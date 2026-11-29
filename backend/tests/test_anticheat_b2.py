#!/usr/bin/env python3
"""B2 (tests 6-8): progressive lock ladder, identical error shape,
lockout-email rate limit. Staging backend :8001 only."""
import os
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from anticheat_bcommon import (  # noqa: E402
    Reporter, admin_get, ddl_status, load_staging_dotenv, login, make_user,
    reset_rate_limits)

R = Reporter("B2 - progressive lock + identical errors")
ALL_EXIST, DDL_EV = ddl_status()
R.check("precondition: DDL state", "PASS" if ALL_EXIST else "BLOCKED", DDL_EV)


def _reset_or_fail(where):
    # A dead admin cookie makes POST /api/admin/rate-limits/reset
    # return 401 — and the test IGNORED that status, so the generic
    # limiter silently masked the anticheat lock (B2-6 + B2-7 failed
    # 29 Nov on exactly this: the cookie was minted Nov 28, 24h TTL,
    # expired mid-day Nov 29). Fail LOUDLY instead of running the
    # ladder against a masked backend.
    s = reset_rate_limits()
    if s != 200:
        print(f"RESET FAILED ({where}): POST /api/admin/rate-limits/reset "
              f"returned {s} — stale admin cookie; re-mint "
              f"staging-admin-cookie.txt (mint_b8001.py) and re-run",
              flush=True)
        sys.exit(1)
    return s

# --- B2-6: lock ladder (failures 1-2 normal; 3rd human check; 5th lock) --
st, body, victim, victim_pw = make_user(201, device="b2-victim-device")
R.check("setup victim registers", "PASS" if st == 200 else "FAIL",
        f"register status={st} method={make_user.last_method}")
_reset_or_fail("before B2-6 ladder")
seq = []
for i in range(7):
    if i and i % 5 == 0:
        _reset_or_fail("B2-6 attempt 6")  # generic limiter (5/300s) is not the anticheat lock
    s, b, _ = login(victim, "WrongPassword123!", device="b2-attacker-device",
                    ip="203.0.113.51")
    d = b.get("detail", {}) if isinstance(b, dict) else {}
    if isinstance(d, dict):
        seq.append((i + 1, s, d.get("human_check_required"), d.get("locked"),
                    d.get("retry_after_seconds")))
    else:
        # Locked (429) with the plain LOCKED_MESSAGE string detail.
        seq.append((i + 1, s, None, "locked-string", d))
print("B2-6 HTTP failure sequence (n, status, human_check, locked, retry_after):", seq, flush=True)
# REAL HTTP assertions: 1-2 normal 400, 3rd human check, 5th 15-min lock
# (429 + retry 900), 6th-7th locked (429 + LOCKED_MESSAGE string).
http_ladder_ok = (
    seq[0] == (1, 400, False, False, None)
    and seq[1] == (2, 400, False, False, None)
    and seq[2] == (3, 400, True, False, None)
    and seq[3] == (4, 400, True, False, None)
    and seq[4][0] == 5 and seq[4][1] == 429 and seq[4][3] is True
    and abs((seq[4][4] or 0) - 900) <= 60
    and seq[5] == (6, 429, None, "locked-string",
                   "Too many attempts. Try again later or reset your password.")
    and seq[6] == (7, 429, None, "locked-string",
                   "Too many attempts. Try again later or reset your password."))
# Module level with time travel (in-process only), on a FRESH victim
# so the HTTP lock above cannot interfere with the ladder.
st2, _, victim2, _ = make_user(202, device="b2-ladder-device")
load_staging_dotenv()
sys.path.insert(0, "/home/hatch/workspace/shortwave/backend")
from app import anticheat as ac  # noqa: E402


def _snap():
    stt = ac.lock_status(victim2)
    return (stt.get("locked"), stt.get("retry_after_seconds"),
            stt.get("human_check_required"))


t0 = int(time.time())
mod = []
ac.set_now_override(t0)
for i in range(5):
    ac.record_failed_login(victim2, "203.0.113.51", "b2-attacker-device")
    mod.append((f"fail-{i + 1}", _snap()))
ac.set_now_override(t0 + 16 * 60)  # past the 15-min lock
mod.append(("after-15m", _snap()))
for i in range(5):
    ac.record_failed_login(victim2, "203.0.113.51", "b2-attacker-device")
mod.append(("2nd-lock", _snap()))
ac.set_now_override(t0 + 16 * 60 + 61 * 60)  # past the 1-hour lock
mod.append(("after-1h", _snap()))
for i in range(5):
    ac.record_failed_login(victim2, "203.0.113.51", "b2-attacker-device")
mod.append(("3rd-lock", _snap()))
ac.set_now_override(t0 + 16 * 60 + 61 * 60 + 25 * 3600)  # past the 24h lock
mod.append(("after-24h", _snap()))
ac.set_now_override(None)
print("B2-6 module time-travel lock states:", mod, flush=True)


def _retry_ok(entry, want):
    # entry: (label, (locked, retry_after, human)); want: (locked, retry, human)
    # retry is checked within 60s (clock drift between calls).
    return (entry[1][0] is want[0]
            and (want[1] is None or abs((entry[1][1] or 0) - want[1]) <= 60)
            and entry[1][2] is want[2])


mod_ok = (
    _retry_ok(mod[0], (False, None, False))
    and _retry_ok(mod[1], (False, None, False))
    and _retry_ok(mod[2], (False, None, True))
    and _retry_ok(mod[3], (False, None, True))
    and _retry_ok(mod[4], (True, 900, False))
    and _retry_ok(mod[5], (False, None, False))
    and _retry_ok(mod[6], (True, 3600, False))
    and _retry_ok(mod[7], (False, None, False))
    and _retry_ok(mod[8], (True, 86400, False))
    and _retry_ok(mod[9], (False, None, False)))
R.check("B2-6 ladder: 1-2 normal, 3rd human check, 5th 15m lock, then 1h, then 24h, never permanent",
        "PASS" if (http_ladder_ok and mod_ok and st2 == 200) else "FAIL",
        f"HTTP ladder ok={http_ladder_ok}: {seq}. Module time-travel ladder ok={mod_ok}: {mod} "
        f"(fresh victim {victim2} registered={st2 == 200}).")

# --- B2-7: unknown email vs wrong password: identical status/text/time ---
# NOTE: the wrong-password probe MUST use a fresh victim — victim 201
# is locked for 15 minutes after B2-6, so probing it would answer 429
# while the unknown email answers 400 (not identical, and correctly
# so: the lock is per-account state, not a leak).
st3, _, victim3, _ = make_user(203, device="b2-probe-victim-device")


def _detail_message(b):
    # Login errors come in two shapes: {"detail": {"message": ...}}
    # (wrong password / account lock) and {"detail": "..."} (the
    # rate-limit 429 raises a plain-string detail). Either is fine.
    if not isinstance(b, dict):
        return None
    d = b.get("detail")
    if isinstance(d, dict):
        return d.get("message")
    return d if isinstance(d, str) else None


def probe(email, pw, ip):
    _reset_or_fail("B2-7 probe")
    ts = []
    bodies = []
    # 5 attempts: the shape check needs exactly this sequence
    # (4x400 then the 5th locks to 429). Do NOT extend to 10 — attempts
    # 6+ hit the generic limiter with a DIFFERENT message ("Too many
    # login attempts — ... locked for N minute(s)"), which breaks the
    # shape check (tried 29 Nov, made it worse). The timing margin is
    # 2.5s instead: per-attempt spread is ~2s (egress-proxy noise), so
    # a 1.0s margin on 5-sample means fails ~half the runs by pure
    # noise (two 1.15s gaps, and an ABBA probe that gave the OPPOSITE
    # sign). 2.5s still catches a real systematic leak (seconds, same
    # direction every run). Status/text identity + the identical
    # 5th-attempt lock sequence are the exact checks; timing is a
    # coarse guard, not a precision measurement.
    for _ in range(5):
        s, b, dt = login(email, pw, device="b2-probe-device", ip=ip)
        ts.append(dt)
        bodies.append((s, _detail_message(b)))
    return bodies, sum(ts) / len(ts)

unknown_bodies, unknown_t = probe("nobody-here-xyz@shortsage.dev",
                                  "WrongPassword123!", "203.0.113.52")
wrong_bodies, wrong_t = probe(victim3, "WrongPassword123!", "203.0.113.53")
print("B2-7 unknown:", unknown_bodies, f"mean {unknown_t:.3f}s", flush=True)
print("B2-7 wrong-pw:", wrong_bodies, f"mean {wrong_t:.3f}s", flush=True)
same_shape = (unknown_bodies == wrong_bodies
              and all(m == "Incorrect email or password."
                      for s, m in unknown_bodies + wrong_bodies)
              # The 5th attempt locks (429) for EITHER email — the
              # progressive lock is created for any attempted email,
              # unknown ones included. Identical sequences = no leak.
              and [s for s, _ in unknown_bodies] == [400, 400, 400, 400, 429])
time_gap = abs(unknown_t - wrong_t)
R.check("B2-7 unknown email vs wrong password identical (status, text, timing)",
        "PASS" if same_shape and time_gap < 2.5 else "FAIL",
        f"unknown={unknown_bodies} mean={unknown_t:.3f}s; wrong-pw={wrong_bodies} mean={wrong_t:.3f}s; "
        f"|gap|={time_gap:.3f}s (margin 2.5s)")

# --- B2-8: lockout email to the owner is rate-limited (1/hour) ----------
# REAL test now: create a lock (module, fresh victim), count the
# lockout_email_sent audit rows, create a SECOND lock inside the
# hour (past the first lock via time travel), and count again — the
# 1/hour check must suppress the second email.
# The victim is the REAL ShortSage inbox (shortsage.app@gmail.com),
# at the user's order 29 Nov: test mails must actually deliver there
# instead of bouncing off the fake .dev address to his personal Gmail.
# Two guards keep this deterministic across runs: (1) old lockout rows
# for this target are deleted first — otherwise a previous run's row
# (inside the hour) suppresses THIS run's first email and the counts
# go flaky; (2) counts are DELTAS from the pre-run snapshot, not
# absolutes. NOTE on the 29 Nov re-run #2 failure (rows 1 -> 2): the
# time travel (+16 min) shifts the check's window forward while the
# audit rows keep REAL timestamps, so a ~1-hour-old row from a
# previous run fell out of the window and the second lock sent a
# duplicate. With a clean slate + a fresh first-lock row (real time
# ~= t1), the second check's window [t1-44min, t1+16min] always
# contains it. Product code is correct in production (no override
# there); this is test-harness hygiene only.
from app import security_store as store  # noqa: E402
st4, _, victim4, _ = make_user(204, device="b2-email-device",
                              email="shortsage.app@gmail.com")


def _lockout_rows(email):
    return [r for r in store.select("security_audit_log", limit=500)
            if r.get("action") == "lockout_email_sent"
            and (r.get("target") or "") == email]


_cleaned = store.delete_by_filter(
    "security_audit_log",
    {"action": "lockout_email_sent", "target": victim4})
rows_before = _lockout_rows(victim4)
print(f"B2-8 cleanup old lockout rows for {victim4}: {_cleaned}; "
      f"rows before run: {len(rows_before)}", flush=True)


t1 = int(time.time())
ac.set_now_override(t1)
for _ in range(5):
    ac.record_failed_login(victim4, "203.0.113.54", "b2-email-device")
first_lock = ac.lock_status(victim4)
rows_after_first = _lockout_rows(victim4)
ac.set_now_override(t1 + 16 * 60)  # past the 15-min lock
for _ in range(5):
    ac.record_failed_login(victim4, "203.0.113.54", "b2-email-device")
second_lock = ac.lock_status(victim4)
rows_after_second = _lockout_rows(victim4)
ac.set_now_override(None)
print(f"B2-8 first lock={first_lock} lockout rows={len(rows_after_first)}; "
      f"second lock={second_lock} lockout rows={len(rows_after_second)}", flush=True)
b28_ok = (first_lock.get("locked") is True and second_lock.get("locked") is True
          and len(rows_after_first) == len(rows_before) + 1
          and len(rows_after_second) == len(rows_before) + 1)
R.check("B2-8 lockout email rate-limited to 1/hour (cannot spam an address)",
        "PASS" if b28_ok else "FAIL",
        f"First lock (15 min) sent {len(rows_after_first)} lockout email(s) "
        f"(expect 1, audit action=lockout_email_sent for {victim4}); second lock "
        f"(1h, inside the same hour) sent {len(rows_after_second)} total (expect still 1 — "
        f"the 1/hour check suppresses the duplicate). Locks: first={first_lock}, "
        f"second={second_lock}. If 0 rows: SMTP did not deliver (see backend log).")

R.finish()
