#!/usr/bin/env python3
"""B4 (tests 10-13): points per event type, flag/block thresholds,
30-day temp-block window, referral/payment-fraud suspension pending
review + 24h reminder. Staging backend :8001 only."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from anticheat_bcommon import (  # noqa: E402
    Reporter, admin_get, admin_post, call, ddl_status, load_staging_dotenv,
    make_user)

R = Reporter("B4 - points, thresholds, suspensions")
ALL_EXIST, DDL_EV = ddl_status()
R.check("precondition: DDL state", "PASS" if ALL_EXIST else "BLOCKED", DDL_EV)

load_staging_dotenv()
sys.path.insert(0, "/home/hatch/workspace/shortwave/backend")
from app import anticheat as ac  # noqa: E402

# --- B4-10: each event type scores points on the right actor; 24h expiry
EXPECTED_POINTS = {"failed_login": 10, "failed_admin_login": 15,
                   "rapid_register": 15, "referral_abuse": 25,
                   "rate_limit_burst": 5, "plan_limit_exceeded": 10,
                   "multi_account_device": 25}
constants_ok = ac.RULE_POINTS == EXPECTED_POINTS
t0 = int(time.time())
ac.set_now_override(t0)
results = {}
for rule in EXPECTED_POINTS:
    r = ac.record_event(rule, ip="203.0.113.71", device_id="b4-device")
    results[rule] = r
score_now = ac.actor_score("203.0.113.71", "b4-device")
ac.set_now_override(t0 + 25 * 3600)  # past the 24h points window
score_later = ac.actor_score("203.0.113.71", "b4-device")
ac.set_now_override(None)
print("B4-10 record_event returns:", results, flush=True)
print(f"B4-10 actor_score now={score_now} (spec sum={sum(EXPECTED_POINTS.values())}) "
      f"after 25h={score_later} (spec 0)", flush=True)
# REAL assertions: running scores accumulate 10, 25, 40, 65, 70, 80, 105;
# the 105 total crosses the flag threshold (100) but not the block (150).
expected_running = {"failed_login": 10, "failed_admin_login": 25,
                    "rapid_register": 40, "referral_abuse": 65,
                    "rate_limit_burst": 70, "plan_limit_exceeded": 80,
                    "multi_account_device": 105}
running_ok = all(
    isinstance(results.get(rule), dict)
    and results[rule].get("score") == expected_running[rule]
    for rule in EXPECTED_POINTS)
flagged_at_end = results.get("multi_account_device", {}).get("flagged") is True
blocked_at_end = results.get("multi_account_device", {}).get("blocked") is False
b410_ok = (constants_ok and running_ok and flagged_at_end and blocked_at_end
           and score_now == 105 and score_later == 0)
R.check("B4-10 each event type scores on the right actor; expiry after 24h",
        "PASS" if b410_ok else "FAIL",
        f"RULE_POINTS constants match spec exactly: {constants_ok} {ac.RULE_POINTS}. "
        f"Running scores ok={running_ok} (expect 10/25/40/65/70/80/105); flagged at 105="
        f"{flagged_at_end}, blocked={blocked_at_end}. actor_score now={score_now} "
        f"(expect 105) / after-25h={score_later} (expect 0: points expired).")

# --- B4-11: flag at 100 (flag, no block); block at 150 (actor blocked) ---
ac.set_now_override(t0)
for _ in range(10):  # 10 x failed_login = 100 -> flag threshold
    ac.record_event("failed_login", ip="203.0.113.72", device_id="b4-device-11")
flag_state = {"score": ac.actor_score("203.0.113.72", "b4-device-11"),
              "blocked": ac.is_actor_blocked("203.0.113.72", "b4-device-11")}
for _ in range(5):   # +50 = 150 -> block threshold
    ac.record_event("failed_login", ip="203.0.113.72", device_id="b4-device-11")
block_state = {"score": ac.actor_score("203.0.113.72", "b4-device-11"),
               "blocked": ac.is_actor_blocked("203.0.113.72", "b4-device-11"),
               "remaining": ac.actor_block_remaining("203.0.113.72", "b4-device-11")}
ac.set_now_override(None)
st, flags, _ = admin_get("/api/admin/anticheat/flags")
st2, summary, _ = admin_get("/api/admin/anticheat")
print("B4-11 at-100:", flag_state, "at-150:", block_state, flush=True)
flags_list = (flags or {}).get("flags") or []
actor_flag = [f for f in flags_list
              if f.get("actor_ip") == "203.0.113.72"
              and f.get("status") == "open"]
totals = (summary or {}).get("totals") or {}
b411_ok = (flag_state == {"score": 100, "blocked": False}
           and block_state.get("score") == 150
           and block_state.get("blocked") is True
           and 0 < (block_state.get("remaining") or 0) <= 86400
           and len(actor_flag) >= 1
           and totals.get("active_blocks", 0) >= 1)
R.check("B4-11 flag at 100 (flag, no block); block at 150 (actor blocked <=24h, account not banned)",
        "PASS" if b411_ok else "FAIL",
        f"At 100 pts: {flag_state} (spec: flagged, not blocked). At 150 pts: {block_state} "
        f"(spec: blocked, remaining<=86400). Admin flags for this actor (open)={len(actor_flag)}; "
        f"summary totals={totals}. No account is banned by a points threshold (ban is admin-only).")

# --- B4-12: temp-block counts older than 30 days no longer count --------
ac.set_now_override(t0)
n_now = ac._temp_blocks_in_30d("203.0.113.72", "b4-device-11")
ac.set_now_override(t0 + 31 * 24 * 3600)
n_later = ac._temp_blocks_in_30d("203.0.113.72", "b4-device-11")
ac.set_now_override(None)
print(f"B4-12 temp blocks in 30d now={n_now} after 31d={n_later}", flush=True)
R.check("B4-12 temp-block counts older than 30 days no longer count",
        "PASS" if (n_now == 1 and n_later == 0) else "FAIL",
        f"_temp_blocks_in_30d now={n_now} (expect 1: the B4-11 block), after 31 days={n_later} "
        f"(expect 0: older than the 30-day window).")

# --- B4-13: referral abuse + payment fraud -> suspended pending review ---
st, body, referrer, _ = make_user(401, device="b4-referrer-device")
referrer_ok = st == 200
# Referral abuse, module level: 3 flags for the same referrer in 24h.
ac.set_now_override(t0)
flag_rows = []
for i in range(3):
    flag_rows.append(ac.flag_referral_abuse(
        referrer, f"anticheat-test-40{i}@shortsage.dev",
        evidence=f"test referral abuse {i+1}"))
susp = ac.get_active_suspension(referrer)
# Payment fraud: create_suspension directly (no live detector exists).
pay = ac.create_suspension(referrer, "payment fraud",
                           evidence="test payment-fraud suspension")
reminders = ac.check_suspension_reminders()
ac.set_now_override(t0 + 25 * 3600)  # past the 24h decision due time
reminders_late = ac.check_suspension_reminders()
ac.set_now_override(None)
print("B4-13 referral flags:", flag_rows, "suspension:", susp, "payment-fraud:", pay,
      "reminders now:", reminders, "reminders late:", reminders_late, flush=True)
# HTTP level: the admin suspend endpoint (fail-open -> 502 before DDL).
s, b, _ = admin_post("/api/admin/anticheat/suspend",
                     {"email": referrer, "reason": "test suspension",
                      "evidence": "B4-13 probe"})
st2, susp_list, _ = admin_get("/api/admin/anticheat/suspensions")
susp_rows = (susp_list or {}).get("suspensions") or []
referrer_susp = [x for x in susp_rows if (x.get("email") or "") == referrer]
# REAL assertions: 3 referral-abuse flags (rows, not None) trigger the
# suspension on the 3rd; payment-fraud suspension is a row; no reminder
# before the 24h due time, both suspensions reminded after 25h; the
# admin endpoint records a suspension (200) and it appears in the list.
b413_ok = (referrer_ok
           and all(isinstance(f, dict) and f.get("id") for f in flag_rows)
           and isinstance(susp, dict) and susp.get("status") == "pending_review"
           and isinstance(pay, dict) and pay.get("status") == "pending_review"
           and reminders == [] and len(reminders_late) == 2
           and s == 200 and isinstance(b, dict) and isinstance(b.get("suspension"), dict)
           and len(referrer_susp) >= 3)
R.check("B4-13 referral abuse / payment fraud -> suspended pending review; 24h reminder; admin decides",
        "PASS" if b413_ok else "FAIL",
        f"Referrer registered={referrer_ok}. flag_referral_abuse x3 -> "
        f"{len([f for f in flag_rows if isinstance(f, dict)])}/3 rows; active suspension after 3rd="
        f"{susp.get('status') if isinstance(susp, dict) else susp}; payment-fraud "
        f"create_suspension={pay.get('status') if isinstance(pay, dict) else pay}; reminders now="
        f"{len(reminders)} (expect 0), after 25h={len(reminders_late)} (expect 2). "
        f"POST /api/admin/anticheat/suspend -> {s} (expect 200 with a row). "
        f"Admin suspensions list has {len(referrer_susp)} row(s) for the referrer (expect >=3).")

R.finish()
