#!/usr/bin/env python3
"""B5 (tests 14-18): ban effects, banned-user rights, unban, wrong
password for a banned email, settings validation + audit. Staging
backend :8001 only."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from anticheat_bcommon import (  # noqa: E402
    Reporter, admin_get, admin_post, call, ddl_status, login, make_user,
    reset_rate_limits)

R = Reporter("B5 - bans")
ALL_EXIST, DDL_EV = ddl_status()
R.check("precondition: DDL state", "PASS" if ALL_EXIST else "BLOCKED", DDL_EV)
ADMIN_AUDIT = "/home/hatch/workspace/.tmp/merge/data8001/admin_audit.log"


def audit_lines():
    try:
        return open(ADMIN_AUDIT).read().splitlines()
    except Exception:  # noqa: BLE001
        return []


st, body, victim, victim_pw = make_user(501, device="b5-victim-device")
R.check("setup victim registers", "PASS" if st == 200 else "FAIL",
        f"register status={st}")
# A previous B5 run leaves the GENERIC login limiter (5 attempts /
# 300s per identity) full for this victim, so a re-run started within
# 5 minutes would 429 on its very first login and cascade-fail
# B5-14/15/16/17. Clear the generic buckets first (the anti-cheat
# lock is separate state and is NOT cleared by this).
reset_rate_limits()
s, sess, _ = login(victim, victim_pw, device="b5-victim-device")
token = sess.get("access_token") if isinstance(sess, dict) else None
R.check("setup victim login issues a token", "PASS" if s == 200 and token else "FAIL",
        f"login status={s} token={'yes' if token else 'no'}")
AUTH = {"Authorization": f"Bearer {token}"} if token else {}

# --- B5-14: admin bans the user with a reason -----------------------------
s1, b1, _ = admin_post(f"/api/admin/users/{victim}/ban", {"reason": "B5 test ban"})
s2, b2, _ = admin_post("/api/admin/anticheat/ban",
                       {"email": victim, "reason": "B5 test ban"})
print("B5-14 users-ban:", s1, str(b1)[:200], "| anticheat-ban:", s2, str(b2)[:200], flush=True)
s3, b3, _ = login(victim, victim_pw, device="b5-victim-device")
print("B5-14 login after (attempted) ban:", s3, str(b3)[:160], flush=True)
# REAL assertions (REDESIGN 2026-11-27): the first ban call records
# the ban (200); the second returns the same active ban (200 or 409 —
# never 502); login with the CORRECT password answers the SAME generic
# 400 as a wrong password — the ban is NEVER revealed to a stranger
# (no ban wording, no reason, no support contact). The OLD token is
# rejected on authenticated endpoints (403 with the fixed ban message
# + support contact). NOTE: /api/billing/me is allow-banned by design
# (invoices), so the strict check uses /api/me/storage (plain
# _identity_email).
_, bans_list, _ = admin_get("/api/admin/anticheat/bans")
banned_rows = [x for x in ((bans_list or {}).get("bans") or [])
               if (x.get("email") or "") == victim and x.get("status") == "active"]
ban_detail = (b3.get("detail") if isinstance(b3, dict) else b3)
r_api = call("GET", "/api/me/storage", headers=AUTH)
r_api_detail = (r_api[1] or {}).get("detail", "") if isinstance(r_api[1], dict) else ""
ban_msg_ok = (s3 == 400 and isinstance(ban_detail, dict)
              and ban_detail.get("message") == "Incorrect email or password."
              and "banned" not in str(b3).lower()
              and "shortsage.app@gmail.com" not in str(b3))
api_403_ok = (r_api[0] == 403 and isinstance(r_api_detail, str)
              and r_api_detail.startswith("Your account is banned.")
              and "shortsage.app@gmail.com" in r_api_detail)
b14_ok = (s1 == 200 and s2 in (200, 409) and len(banned_rows) == 1
          and ban_msg_ok and api_403_ok)
R.check("B5-14 admin ban: login answers the generic 400 (ban never revealed); old token 403 on API; sub/autopay stopped; keys+posts revoked",
        "PASS" if b14_ok else "FAIL",
        f"POST /api/admin/users/{{email}}/ban -> {s1}; "
        f"POST /api/admin/anticheat/ban -> {s2} (200 = recorded, 409 = already banned). "
        f"Active ban rows for the victim={len(banned_rows)} (expect 1). Login with correct "
        f"password after: {s3} {str(ban_detail)[:120]} (expect 400 generic, no ban text, "
        f"no support contact). "
        f"Old token on /api/me/storage -> {r_api[0]} {str(r_api_detail)[:80]} (expect 403 + "
        f"ban message + support contact). Ban effects ran with the "
        f"ban call (fresh user: no sub/autopay/keys/posts to revoke — vacuous).")

# --- B5-15: banned user can still export / delete / invoices --------------
# The victim IS banned now (B5-14), so these run with the banned token:
# export + deletion + invoices (allow-banned identity) must succeed,
# while the strict endpoints refuse the same token.
r_exp = call("POST", "/api/me/request-export", headers=AUTH)
r_del = call("POST", "/api/me/request-deletion", headers=AUTH)
r_bill = call("GET", "/api/billing/me", headers=AUTH)
r_xml = call("GET", "/api/projects/00000000-0000-0000-0000-000000000000/export-xml",
             headers=AUTH)
print("B5-15 banned export:", r_exp[0], "deletion:", r_del[0], "billing/me:", r_bill[0],
      "export-xml fake id:", r_xml[0], flush=True)
b15_ok = (r_exp[0] == 200 and r_del[0] == 200 and r_bill[0] == 200
          and r_xml[0] == 404)
R.check("B5-15 banned user can still request export, deletion, invoices (+project export)",
        "PASS" if b15_ok else "FAIL",
        f"Banned user: request-export={r_exp[0]} (expect 200), request-deletion={r_del[0]} "
        f"(expect 200), billing/me={r_bill[0]} (expect 200, invoices allowed), "
        f"export-xml(fake id)={r_xml[0]} (expect 404 = route reachable, no project — "
        f"export-xml uses the allow-banned identity too).")

# --- B5-16: unban clears blocks/counters/flags; login works; audit entry --
s1, b1, _ = admin_post("/api/admin/anticheat/unban", {"email": victim})
s2, b2, _ = admin_post(f"/api/admin/users/{victim}/unban")
s3, b3, _ = login(victim, victim_pw, device="b5-victim-device")
st, audit, _ = admin_get("/api/admin/anticheat/audit")
_, bans_after, _ = admin_get("/api/admin/anticheat/bans")
print("B5-16 unban:", s1, str(b1)[:140], "| users-unban:", s2, str(b2)[:140],
      "| login:", s3, "| audit:", audit, flush=True)
audit_rows = (audit or {}).get("audit") or []
unbanned_entries = [a for a in audit_rows
                    if a.get("action") in ("user_unbanned", "security_cleared")
                    and (a.get("target") or "") == victim]
bans_left = [x for x in ((bans_after or {}).get("bans") or [])
             if (x.get("email") or "") == victim and x.get("status") == "active"]
# First unban clears everything (200); the second finds no active ban
# (404 is the honest answer, 200 would be idempotent — accept either).
b16_ok = (s1 == 200 and s2 in (200, 404) and s3 == 200
          and len(bans_left) == 0 and len(unbanned_entries) >= 1)
R.check("B5-16 unban clears blocks/counters/flags; user logs in; audit log entry exists",
        "PASS" if b16_ok else "FAIL",
        f"POST /api/admin/anticheat/unban -> {s1} (expect 200); "
        f"POST /api/admin/users/{{email}}/unban -> {s2} (expect 404 = no active ban left, or 200); "
        f"login after={s3} (expect 200); active bans left for the victim={len(bans_left)} (expect 0); "
        f"security_audit_log unban/clear entries for the victim={len(unbanned_entries)} (expect >=1).")

# --- B5-17: wrong password for a banned email shows the generic error -----
# B5-16 unbanned the victim, so re-ban first to test the discriminating
# case (REDESIGN 2026-11-27): wrong password -> generic 400, never the
# ban text; correct password -> the SAME generic 400, never a 403 ban
# message — the ban is never revealed to a stranger. Then unban again
# to leave a tidy state.
sb, _bb, _ = admin_post("/api/admin/anticheat/ban",
                        {"email": victim, "reason": "B5-17 re-ban for test"})
s, b, _ = login(victim, "WrongPassword123!", device="b5-attacker-device",
                ip="203.0.113.81")
d = b.get("detail", {}) if isinstance(b, dict) else {}
print("B5-17 re-ban:", sb, "| wrong password for banned victim:", s, d, flush=True)
s_ok, b_ok, _ = login(victim, victim_pw, device="b5-victim-device")
su, _bu, _ = admin_post("/api/admin/anticheat/unban", {"email": victim})
# The suite has already used 5 login attempts for this victim inside
# the generic 5-attempts/300s login window (setup, B5-14, B5-16,
# B5-17 wrong + correct), so the next login would 429 on the GENERIC
# limiter, not on any anti-cheat state. Reset the generic buckets
# first — the anti-cheat state itself was already cleared by the unban.
reset_rate_limits()
s_after, _, _ = login(victim, victim_pw, device="b5-victim-device")
wrong_ok = (s == 400 and isinstance(d, dict)
            and d.get("message") == "Incorrect email or password."
            and "banned" not in str(d).lower())
d_ok = b_ok.get("detail", {}) if isinstance(b_ok, dict) else {}
correct_ok = (s_ok == 400 and isinstance(d_ok, dict)
              and d_ok.get("message") == "Incorrect email or password."
              and "banned" not in str(d_ok).lower())
identical = (s == s_ok and d.get("message") == d_ok.get("message")
             and d.get("locked") == d_ok.get("locked")
             and d.get("human_check_required") == d_ok.get("human_check_required"))
b17_ok = (sb == 200 and wrong_ok and correct_ok and identical and su == 200 and s_after == 200)
R.check("B5-17 wrong password for a banned email shows the generic error, never the ban message",
        "PASS" if b17_ok else "FAIL",
        f"Re-ban={sb}. Wrong password -> {s} {d} (expect generic 400, no ban text). "
        f"Correct password -> {s_ok} {d_ok} (expect the SAME generic 400, never 403). "
        f"Identical responses={identical}. Unban={su}, login after={s_after} "
        f"(expect 200).")

# --- B5-18: ban-limit rejects <2, requires confirmation; audit logged -----
before = len(audit_lines())
s1, b1, _ = call("PUT", "/api/admin/anticheat/settings",
                 body={"ban_limit": 1, "confirm": True},
                 cookie=__import__("anticheat_bcommon").admin_cookie())
s2, b2, _ = call("PUT", "/api/admin/anticheat/settings",
                 body={"ban_limit": 3},
                 cookie=__import__("anticheat_bcommon").admin_cookie())
s3, b3, _ = call("PUT", "/api/admin/anticheat/settings",
                 body={"ban_limit": 3, "confirm": True},
                 cookie=__import__("anticheat_bcommon").admin_cookie())
after = audit_lines()
new_entries = [ln for ln in after[before:]
               if "anticheat_settings" in ln]
s4, b4, _ = call("PUT", "/api/admin/anticheat/settings",
                 body={"ban_limit": 2, "confirm": True},
                 cookie=__import__("anticheat_bcommon").admin_cookie())
print("B5-18 ban_limit=1:", s1, "| no-confirm:", s2, "| ban_limit=3:", s3,
      "| restore:", s4, "| new audit entries:", len(new_entries), flush=True)
ok = (s1 == 422 and s2 == 422 and s3 == 200 and b3.get("ban_limit") == 3
      and len(new_entries) >= 1 and s4 == 200)
R.check("B5-18 ban-limit rejects <2, requires confirmation; each change in the audit log",
        "PASS" if ok else "FAIL",
        f"ban_limit=1+confirm -> {s1} (422); ban_limit=3 no-confirm -> {s2} (422); "
        f"ban_limit=3+confirm -> {s3} {b3}; restored to 2 -> {s4}. "
        f"Local admin_audit.log gained {len(new_entries)} anticheat_settings entr(ies). "
        f"(security_audit_log copy is blocked: {DDL_EV}; the endpoint audits to admin_audit.log.)")

R.finish()
