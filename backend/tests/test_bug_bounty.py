"""Bug bounty / responsible disclosure tests.

Covers: public submit (valid + invalid), reporters can NEVER read
reports back (no public read route at all), admin triage through
every status, illegal status moves rejected, reward fields
(money/minutes/thanks, admin's choice), hall of fame rules (consent
+ fixed/rewarded + admin-marked thanks only, name only), rate limit,
security.txt, and — when the staging frontend is up on :3007 — the
public /security page rendering + sitemap entry.

Run alone (it owns its temp data dirs and port 8189):
    cd backend && .venv/bin/python tests/test_bug_bounty.py
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time

import requests

APP_PORT = 8189
APP_URL = f"http://127.0.0.1:{APP_PORT}"
FRONTEND_URL = os.environ.get("SHORTSAGE_FRONTEND_URL", "http://127.0.0.1:3007")
ADMIN_EMAIL = "admin@bountytest.com"
ADMIN_PASSWORD = "Bounty-Admin-2026-Strong!"

CHECKS = {"passed": 0, "failed": 0, "skipped": 0}
FAILURES = []


def check(name, ok, detail=""):
    if ok:
        CHECKS["passed"] += 1
        print(f"[PASS] {name} {detail}", flush=True)
    else:
        CHECKS["failed"] += 1
        FAILURES.append(name)
        print(f"[FAIL] {name} {detail}", flush=True)


def skip(name, detail=""):
    CHECKS["skipped"] += 1
    print(f"[SKIP] {name} {detail}", flush=True)


# --- Temp data dirs (own them; never touch live backend/data) ---------------
_TMP = tempfile.mkdtemp(prefix="shortsage-bugbounty-test-")
_DIR_VARS = (
    "SHORTSAGE_SECURITY_REPORTS_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR",
    "SHORTSAGE_ADMIN_CREDENTIALS_PATH",
)
for _var in _DIR_VARS:
    os.environ[_var] = _TMP
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_ANON_KEY"] = ""
os.environ["SUPABASE_SERVICE_ROLE_KEY"] = ""
os.environ["ADMIN_TOKEN"] = "test123"
os.environ["SHORTSAGE_ADMIN_DATA_DIR"] = _TMP
_salt = os.urandom(16)
os.environ["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = json.dumps({
    "email": ADMIN_EMAIL, "salt": _salt.hex(),
    "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), _salt, 200_000).hex(),
})

ADMIN = {}
_IP_N = [0]


def _next_ip():
    _IP_N[0] += 1
    return f"10.6.6.{_IP_N[0] % 250 + 1}"


def _pub_headers(ip=None):
    return {"X-Forwarded-For": ip or _next_ip()}


def _admin_headers(ip=None):
    return {**ADMIN, "X-Forwarded-For": ip or _next_ip()}


def admin_login():
    r = requests.post(f"{APP_URL}/api/admin/login",
                      json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=10)
    cookie = r.headers.get("set-cookie", "")
    if r.status_code == 200 and cookie.startswith("shortsage-admin="):
        ADMIN["Cookie"] = cookie.split(";", 1)[0]
        return True
    print("admin login failed:", r.status_code, r.text[:300])
    return False


def _wait_up(url, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = requests.get(url, timeout=2)
            if r.status_code in (200, 404):
                return True
        except requests.RequestException:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"server did not come up: {url}")


def _boot():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(APP_PORT)],
        cwd=root, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _wait_up(f"{APP_URL}/api/health")
    return proc


def _shutdown(proc):
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def _submit(**over):
    body = {
        "title": "Anyone can change another user's plan",
        "description": "A signed-in user can change the plan of any other user by guessing the request.",
        "steps": "1. Sign in as user A. 2. Send the plan-change request for user B. 3. See user B's plan change.",
        "severity": "high",
        "contact_email": "researcher@bountytest.com",
        "reporter_name": "Test Researcher",
        "hall_of_fame_consent": True,
    }
    body.update(over)
    return requests.post(f"{APP_URL}/api/security/reports",
                         headers=_pub_headers(), json=body, timeout=10)


def _patch(report_id, patch, headers=None):
    return requests.patch(f"{APP_URL}/api/admin/security-reports/{report_id}",
                          headers=headers or _admin_headers(), json=patch, timeout=10)


def main():
    proc = _boot()
    try:
        assert admin_login(), "admin cookie login failed"

        # 1. Valid public submit.
        r = _submit()
        check("public submit valid -> 201 with id only",
              r.status_code == 201
              and r.json().get("status") == "new"
              and r.json().get("id")
              and "description" not in r.json()
              and "contact_email" not in r.json(),
              f"-> {r.status_code} {str(r.json())[:160]}")
        rid = r.json().get("id") if r.status_code == 201 else None

        # 2. Invalid submits rejected.
        bad_sev = _submit(severity="extreme")
        check("invalid severity -> 422", bad_sev.status_code == 422,
              f"-> {bad_sev.status_code}")
        bad_email = _submit(contact_email="not-an-email")
        check("invalid email -> 422", bad_email.status_code == 422,
              f"-> {bad_email.status_code}")
        short_title = _submit(title="x")
        check("short title -> 422", short_title.status_code == 422,
              f"-> {short_title.status_code}")
        short_steps = _submit(steps="do it")
        check("short steps -> 422", short_steps.status_code == 422,
              f"-> {short_steps.status_code}")

        # 3. Reporters can NEVER read reports back.
        no_cookie = requests.get(f"{APP_URL}/api/admin/security-reports", timeout=10)
        check("admin list without cookie -> 401", no_cookie.status_code == 401,
              f"-> {no_cookie.status_code}")
        no_route = requests.get(f"{APP_URL}/api/security/reports", timeout=10)
        check("no public list route -> 404/405, no data",
              no_route.status_code in (404, 405) and "description" not in no_route.text,
              f"-> {no_route.status_code}")
        no_single = requests.get(f"{APP_URL}/api/security/reports/{rid}", timeout=10)
        check("no public single-report route -> 404", no_single.status_code == 404,
              f"-> {no_single.status_code}")
        forged = requests.get(
            f"{APP_URL}/api/admin/security-reports",
            headers={"Cookie": "shortsage-admin=deadbeefdeadbeef"}, timeout=10)
        check("admin list with forged cookie -> 401", forged.status_code == 401,
              f"-> {forged.status_code}")

        # 4. Hall of fame is empty before anything is fixed.
        hof0 = requests.get(f"{APP_URL}/api/security/hall-of-fame", timeout=10)
        check("hall of fame empty at start",
              hof0.status_code == 200 and hof0.json().get("hall_of_fame") == [],
              f"-> {hof0.status_code} {hof0.text[:80]}")

        # 5. Admin sees the full report; triage through every status.
        admin_list = requests.get(f"{APP_URL}/api/admin/security-reports",
                                  headers=_admin_headers(), timeout=10)
        check("admin list -> 200 with full report",
              admin_list.status_code == 200
              and len(admin_list.json()) == 1
              and admin_list.json()[0].get("description", "").startswith("A signed-in user"),
              f"-> {admin_list.status_code} count={len(admin_list.json()) if admin_list.status_code == 200 else '?'}")
        triage_ok = True
        for nxt in ("triaging", "confirmed", "fixed", "rewarded"):
            pr = _patch(rid, {"status": nxt})
            if pr.status_code != 200 or pr.json().get("status") != nxt:
                triage_ok = False
                print(f"   triage to {nxt} failed: {pr.status_code} {pr.text[:160]}")
        check("admin triage new->triaging->confirmed->fixed->rewarded", triage_ok)
        # Hall of fame needs the admin's thanks: mark this report so.
        thanks = _patch(rid, {"reward_type": "thanks"})
        check("admin marks reward thanks",
              thanks.status_code == 200 and thanks.json().get("reward_type") == "thanks",
              f"-> {thanks.status_code} {thanks.text[:120]}")
        # Rewarded report with consent + thanks appears in the hall of fame, name only.
        hof1 = requests.get(f"{APP_URL}/api/security/hall-of-fame", timeout=10)
        entries = hof1.json().get("hall_of_fame") or []
        check("hall of fame lists consented fixed report, name only",
              len(entries) == 1 and entries[0].get("name") == "Test Researcher"
              and "contact_email" not in json.dumps(entries)
              and "description" not in json.dumps(entries),
              f"-> {hof1.text[:160]}")

        # 6. Illegal status moves rejected; unknown id -> 404.
        r2 = _submit(title="Second problem, no consent",
                     reporter_name="Quiet Researcher", hall_of_fame_consent=False)
        rid2 = r2.json().get("id") if r2.status_code == 201 else None
        illegal = _patch(rid2, {"status": "fixed"})
        check("illegal move new->fixed -> 422", illegal.status_code == 422,
              f"-> {illegal.status_code} {str(illegal.json().get('detail'))[:80]}")
        illegal2 = _patch(rid, {"status": "triaging"})
        check("illegal move rewarded->triaging -> 422", illegal2.status_code == 422,
              f"-> {illegal2.status_code}")
        unknown = _patch("doesnotexist", {"status": "triaging"})
        check("unknown report PATCH -> 404", unknown.status_code == 404,
              f"-> {unknown.status_code}")
        no_cookie_patch = requests.patch(
            f"{APP_URL}/api/admin/security-reports/{rid2}",
            json={"status": "triaging"}, timeout=10)
        check("triage without cookie -> 401", no_cookie_patch.status_code == 401,
              f"-> {no_cookie_patch.status_code}")

        # 7. Reward fields + notes; declined path; hall of fame rules.
        notes = _patch(rid2, {"admin_notes": "Checked: not a real problem, the request is server-checked.",
                              "reward_amount": 0, "reward_minutes": 0, "reward_type": "minutes"})
        check("admin notes saved",
              notes.status_code == 200 and "server-checked" in (notes.json().get("admin_notes") or ""),
              f"-> {notes.status_code}")
        bad_reward = _patch(rid2, {"reward_type": "gold"})
        check("unknown reward type -> 422", bad_reward.status_code == 422,
              f"-> {bad_reward.status_code}")
        to_fixed = _patch(rid2, {"status": "triaging"})
        to_fixed = _patch(rid2, {"status": "confirmed"})
        reward = _patch(rid2, {"status": "fixed", "reward_type": "minutes", "reward_amount": 500, "reward_minutes": 100})
        check("reward amount + minutes saved on fix",
              reward.status_code == 200 and reward.json().get("reward_amount") == 500
              and reward.json().get("reward_minutes") == 100
              and reward.json().get("reward_type") == "minutes",
              f"-> {reward.status_code} {str(reward.json())[:200]}")
        hof2 = requests.get(f"{APP_URL}/api/security/hall-of-fame", timeout=10)
        names2 = [e.get("name") for e in (hof2.json().get("hall_of_fame") or [])]
        check("no-consent fixed report NOT in hall of fame",
              "Quiet Researcher" not in names2 and "Test Researcher" in names2,
              f"-> {names2}")
        # Hall of fame needs the admin's thanks, not just a fix: a
        # consented fixed report rewarded with minutes stays out
        # until the admin marks it thanks.
        r4 = _submit(title="Fourth problem, minutes reward",
                     reporter_name="Minutes Researcher", hall_of_fame_consent=True)
        rid4 = r4.json().get("id") if r4.status_code == 201 else None
        _patch(rid4, {"status": "triaging"})
        _patch(rid4, {"status": "confirmed"})
        _patch(rid4, {"status": "fixed", "reward_type": "minutes", "reward_minutes": 60})
        hof4 = requests.get(f"{APP_URL}/api/security/hall-of-fame", timeout=10)
        names4 = [e.get("name") for e in (hof4.json().get("hall_of_fame") or [])]
        check("consented fixed report with minutes reward NOT in hall of fame",
              "Minutes Researcher" not in names4, f"-> {names4}")
        _patch(rid4, {"reward_type": "thanks"})
        hof5 = requests.get(f"{APP_URL}/api/security/hall-of-fame", timeout=10)
        names5 = [e.get("name") for e in (hof5.json().get("hall_of_fame") or [])]
        check("same report listed once the admin marks thanks",
              "Minutes Researcher" in names5, f"-> {names5}")
        # A consented report still "new" must not appear.
        r3 = _submit(title="Third problem, still new",
                     reporter_name="Early Researcher", hall_of_fame_consent=True)
        hof3 = requests.get(f"{APP_URL}/api/security/hall-of-fame", timeout=10)
        names3 = [e.get("name") for e in (hof3.json().get("hall_of_fame") or [])]
        check("consented but unfixed report NOT in hall of fame",
              "Early Researcher" not in names3, f"-> {names3}")
        declined = _patch(r3.json().get("id"), {"status": "declined"})
        check("decline from new -> 200", declined.status_code == 200
              and declined.json().get("status") == "declined",
              f"-> {declined.status_code}")

        # 8. Rate limit: 5/hour per IP on the public form.
        rip = "10.7.7.7"
        codes = []
        for i in range(6):
            rr = requests.post(f"{APP_URL}/api/security/reports",
                               headers=_pub_headers(rip),
                               json={"title": f"Rate test {i}",
                                     "description": "Rate limit probe description.",
                                     "steps": "1. Submit many reports fast.",
                                     "severity": "low",
                                     "contact_email": f"rate{i}@bountytest.com"},
                               timeout=10)
            codes.append(rr.status_code)
        check("rate limit holds (5 pass, 6th 429)",
              codes[:5] == [201] * 5 and codes[5] == 429,
              f"-> {codes}")

        # 9. security.txt from the backend.
        txt = requests.get(f"{APP_URL}/.well-known/security.txt", timeout=10)
        check("security.txt serves with contact + policy",
              txt.status_code == 200
              and "Contact: mailto:" in txt.text
              and "Policy: https://shortsage.vercel.app/security" in txt.text,
              f"-> {txt.status_code} {txt.text[:120]!r}")

        # 10. Frontend checks (only when :3007 is up).
        try:
            page = requests.get(f"{FRONTEND_URL}/security", timeout=10)
            html = page.text
            check("frontend /security renders policy + form",
                  page.status_code == 200
                  and "What is out of scope" in html
                  and "Report a problem" in html
                  and "Hall of fame" in html,
                  f"-> {page.status_code}")
        except requests.RequestException as e:
            skip("frontend /security renders policy + form", f"frontend not up: {e}")
        try:
            sm = requests.get(f"{FRONTEND_URL}/sitemap.xml", timeout=10)
            check("sitemap lists /security",
                  sm.status_code == 200 and "/security" in sm.text,
                  f"-> {sm.status_code}")
        except requests.RequestException as e:
            skip("sitemap lists /security", f"frontend not up: {e}")
        try:
            ftxt = requests.get(f"{FRONTEND_URL}/.well-known/security.txt", timeout=10)
            check("frontend security.txt serves",
                  ftxt.status_code == 200 and "Contact: mailto:" in ftxt.text,
                  f"-> {ftxt.status_code}")
        except requests.RequestException as e:
            skip("frontend security.txt serves", f"frontend not up: {e}")
    finally:
        _shutdown(proc)
    print(f"\nBUG BOUNTY SUITE: {CHECKS['passed']} passed, {CHECKS['failed']} failed, "
          f"{CHECKS['skipped']} skipped; failed: {FAILURES or 'none'}", flush=True)
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
