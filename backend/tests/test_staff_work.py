"""Staff work tests (roles build): shifts, attendance, leave,
reports, activities, complaints, salary.

Own uvicorn on :8163 (ADMIN_TOKEN=<redacted> staff + work stores in a
temp dir). Real Supabase TEST-project users for staff members
(unique emails per run), deleted at the end. No pytest: run as
`.venv/bin/python tests/test_staff_work.py` from backend/.

Covers: shift set (4 exact shifts, invalid rejected, shown in
/staff/me), attendance check-in/check-out (double check-in 409,
check-out without check-in 409, admin daily + monthly summaries),
leave request (bad dates 422, admin approve/reject, on-leave list,
own list), daily/weekly/monthly reports (empty 422, admin review,
own list only), activities (login/check-in/leave logged, admin
filter), complaints (create, staff reply, admin reply, resolve,
reply after resolve 409, isolation), salary (admin set, staff sees
own only, mark paid, payslip, bad month 422, staff cannot set).
"""
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8163
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
ADMIN_EMAIL = "work-admin@shortsage.dev"
ADMIN_PASSWORD = "Work-Admin1!"
STAFF_PASSWORD = "Test-Strong1!"

CHECKS = 0
FAILURES: list[str] = []
CREATED_SUPABASE: list[str] = []

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC")


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def req(method: str, path: str, body: dict | None = None,
        headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode()


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def kill_stale_server(port: int) -> None:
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


def _admin_credential_json() -> str:
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> dict:
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=10) as resp:
        cookie = next((v for k, v in resp.headers.items() if k.lower() == "set-cookie"), "")
        assert resp.status == 200 and cookie.startswith("shortsage-admin=")
        return {"Cookie": cookie.split(";", 1)[0]}


def reset_limits(admin: dict) -> None:
    status, _, text = req("POST", "/api/admin/rate-limits/reset", headers=admin)
    assert status == 200, f"rate-limit reset failed: {status} {text[:150]}"


def totp_code(secret: str) -> str:
    from app import staff_totp
    return staff_totp.current_code(secret)


def staff_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def onboard(email: str, name: str, role: str, admin: dict) -> dict:
    """Invite + register + login + TOTP + agreement + KYC approval."""
    reset_limits(admin)
    status, _, text = req("POST", "/api/admin/staff/invites",
                          {"email": email, "role_id": role}, admin)
    assert status == 200, f"invite failed: {status} {text[:200]}"
    link = body_json(text)["invite_link"]
    token = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)["invite"][0]
    status, _, text = req("POST", "/api/staff/register",
                          {"token": token, "name": name, "password": STAFF_PASSWORD})
    assert status == 200, f"register failed: {status} {text[:200]}"
    CREATED_SUPABASE.append(email)
    status, _, text = req("POST", "/api/staff/login", {"email": email, "password": STAFF_PASSWORD})
    assert status == 200, f"login failed: {status} {text[:200]}"
    d = body_json(text)
    pending = d["pending_token"]
    status, _, text = req("POST", "/api/staff/totp/setup", {"pending_token": pending})
    secret = body_json(text)["secret"]
    status, _, text = req("POST", "/api/staff/totp/enable",
                          {"pending_token": pending, "code": totp_code(secret)})
    assert status == 200, f"totp enable failed: {status} {text[:200]}"
    token_staff = body_json(text)["token"]
    status, _, text = req("GET", "/api/staff/agreement", headers=staff_headers(token_staff))
    version = body_json(text)["agreement"]["version"]
    status, _, text = req("POST", "/api/staff/agreement/accept",
                          {"version": version}, staff_headers(token_staff))
    assert status == 200, f"agreement accept failed: {status} {text[:150]}"
    boundary = "----test" + uuid.uuid4().hex[:8]
    out = b""
    for k, v in {"document_type": "pan", "real_name": name}.items():
        out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    for k in ("front", "back", "live"):
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; "
                f"filename=\"{k}.png\"\r\nContent-Type: image/png\r\n\r\n").encode() + PNG_1PX + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    r = urllib.request.Request(BASE + "/api/staff/kyc", data=out, method="POST",
                               headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                                        "Authorization": f"Bearer {token_staff}"})
    with urllib.request.urlopen(r, timeout=60) as resp:
        assert resp.status == 200, f"kyc submit failed: {resp.status}"
    status, _, text = req("GET", "/api/admin/staff/kyc?status=pending", headers=admin)
    recs = [x for x in body_json(text)["records"] if x["email"] == email]
    assert recs, "kyc record not found"
    status, _, text = req("POST", f"/api/admin/staff/kyc/{recs[0]['id']}/review",
                          {"approve": True}, admin)
    assert status == 200, f"kyc approve failed: {status} {text[:150]}"
    return {"token": token_staff, "email": email}


def supabase_env() -> dict:
    env = {}
    env_path = BACKEND / ".env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            if line.startswith("SUPABASE_") and "=" in line:
                k, _, v = line.partition("=")
                env[k.strip()] = v.strip()
    return env


def cleanup_supabase_users() -> None:
    if not CREATED_SUPABASE:
        return
    try:
        env = supabase_env()
        if not env.get("SUPABASE_URL") or not env.get("SUPABASE_SERVICE_KEY"):
            return
        os.environ["SUPABASE_URL"] = env["SUPABASE_URL"]
        os.environ["SUPABASE_ANON_KEY"] = env.get("SUPABASE_ANON_KEY", "")
        os.environ["SUPABASE_SERVICE_KEY"] = env["SUPABASE_SERVICE_KEY"]
        from app import supabase_auth
        users = supabase_auth.admin_list_all_users()
        for user in users:
            if (user.get("email") or "") in CREATED_SUPABASE and user.get("id"):
                try:
                    supabase_auth.delete_user(user["id"])
                except Exception:
                    pass
    except Exception as e:  # noqa: BLE001 - cleanup is best-effort
        print(f"  (supabase cleanup skipped: {e})")


def main() -> int:
    tmpdir = tempfile.mkdtemp(prefix="work-test-")
    tmp_api = Path(tmpdir)
    (tmp_api / "plans.json").write_text(
        (BACKEND / "data" / "plans.json").read_text(), encoding="utf-8")
    kill_stale_server(PORT)
    env = dict(os.environ)
    for _v in ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET"):
        env[_v] = ""
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SMTP_HOST"] = ""
    env["SMTP_USER"] = ""
    env["SMTP_PASSWORD"] = ""
    env["SHORTSAGE_STAFF_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_ADMIN_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_ADMIN_AUDIT_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                status, _, _ = req("GET", "/api/health")
                if status == 200:
                    break
            except Exception:
                pass
            time.sleep(1)
        else:
            print("FAIL: server did not start")
            return 1
        admin = admin_login()
        run = uuid.uuid4().hex[:8]
        mgr_email = f"work-mgr-{run}@shortsage.dev"
        emp_email = f"work-emp-{run}@shortsage.dev"
        mgr = onboard(mgr_email, "Work Mgr", "manager", admin)
        emp = onboard(emp_email, "Work Emp", "employee", admin)
        # The server uses Asia/Kolkata (IST) for work dates; the VM
        # clock is UTC, so compute today in IST.
        today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
        today_s = today.isoformat()
        month_s = today.strftime("%Y-%m")

        print("== 1. shifts ==")
        for shift in ("general", "morning", "evening", "night"):
            status, _, text = req("POST", f"/api/admin/staff/members/{emp_email}/shift",
                                  {"shift": shift}, admin)
            check(f"set shift {shift} -> 200", status == 200, f"got {status}: {text[:150]}")
        status, _, text = req("POST", f"/api/admin/staff/members/{emp_email}/shift",
                              {"shift": "midnight"}, admin)
        check("bad shift -> 422", status == 422, f"got {status}")
        status, _, text = req("POST", f"/api/admin/staff/members/{emp_email}/shift",
                              {"shift": "general"}, admin)
        assert status == 200
        status, _, text = req("GET", "/api/staff/me", headers=staff_headers(emp["token"]))
        me = body_json(text)["member"]
        check("member sees shift general with exact times",
              me["shift"] == "general" and me["shift_times"]["start"] == "09:00"
              and me["shift_times"]["end"] == "17:00"
              and me["shift_times"]["lunch_start"] == "13:00"
              and me["shift_times"]["lunch_end"] == "13:45", f"got {me}")
        status, _, text = req("POST", "/api/staff/presence", {},
                              staff_headers(emp["token"]))
        status, _, text = req("GET", "/api/admin/staff/presence", headers=admin)
        pres = {p["email"]: p for p in body_json(text)["members"]}
        p = pres.get(emp_email, {})
        check("admin presence shows member online with shift",
              p.get("online") is True
              and p.get("shift") == "general"
              and (p.get("shift_info") or {}).get("id") == "general", f"got {p}")

        print("== 2. attendance ==")
        status, _, text = req("POST", "/api/staff/attendance/check-out", {},
                              staff_headers(emp["token"]))
        check("check-out without check-in -> 409", status == 409, f"got {status}")
        status, _, text = req("POST", "/api/staff/attendance/check-in", {},
                              staff_headers(emp["token"]))
        check("check-in -> 200 present/late", status == 200
              and body_json(text)["record"]["status"] in ("present", "late"),
              f"got {status}: {text[:200]}")
        status, _, text = req("POST", "/api/staff/attendance/check-in", {},
                              staff_headers(emp["token"]))
        check("double check-in -> 409", status == 409, f"got {status}")
        status, _, text = req("POST", "/api/staff/attendance/check-out", {},
                              staff_headers(emp["token"]))
        rec = body_json(text)["record"]
        check("check-out -> 200 with minutes", status == 200
              and rec["status"] in ("present", "late", "half_day")
              and isinstance(rec.get("minutes_worked"), int),
              f"got {status}: {text[:200]}")
        status, _, text = req("POST", "/api/staff/attendance/check-out", {},
                              staff_headers(emp["token"]))
        check("double check-out -> 409", status == 409, f"got {status}")
        status, _, text = req("GET", f"/api/admin/staff/attendance?date={today_s}",
                              headers=admin)
        rows = body_json(text)["records"]
        check("admin daily summary has the record",
              any(r["email"] == emp_email for r in rows), f"got {text[:300]}")
        status, _, text = req("GET", f"/api/admin/staff/attendance/monthly?email={emp_email}&month={month_s}",
                              headers=admin)
        summ = body_json(text)
        check("admin monthly summary has the member",
              summ.get("days_recorded") == 1
              and any(r["email"] == emp_email for r in summ.get("records", [])),
              f"got {text[:300]}")

        print("== 3. leave ==")
        status, _, text = req("POST", "/api/staff/leave",
                              {"from_date": (today + timedelta(days=2)).isoformat(),
                               "to_date": today.isoformat(), "reason": "Family function"},
                              staff_headers(emp["token"]))
        check("end before start -> 422", status == 422, f"got {status}")
        status, _, text = req("POST", "/api/staff/leave",
                              {"from_date": today.isoformat(),
                               "to_date": (today + timedelta(days=1)).isoformat(),
                               "reason": "Family function"},
                              staff_headers(emp["token"]))
        check("leave request -> 200 pending", status == 200
              and body_json(text)["leave"]["status"] == "pending",
              f"got {status}: {text[:200]}")
        leave_id = body_json(text)["leave"]["id"]
        status, _, text = req("POST", f"/api/admin/staff/leave/{leave_id}/review",
                              {"approve": False}, admin)
        check("reject leave without reason -> 422", status == 422, f"got {status}")
        status, _, text = req("POST", f"/api/admin/staff/leave/{leave_id}/review",
                              {"approve": True}, admin)
        check("approve leave -> 200", status == 200, f"got {status}: {text[:150]}")
        status, _, text = req("GET", "/api/admin/staff/leave/current", headers=admin)
        check("on-leave-now lists the member",
              any(x["email"] == emp_email for x in body_json(text)["on_leave"]),
              f"got {text[:300]}")
        status, _, text = req("GET", "/api/staff/leave", headers=staff_headers(emp["token"]))
        check("member sees own leave",
              any(x["id"] == leave_id for x in body_json(text)["leave"]),
              f"got {text[:200]}")
        status, _, text = req("GET", "/api/staff/leave", headers=staff_headers(mgr["token"]))
        check("other member does not see it",
              not any(x["id"] == leave_id for x in body_json(text)["leave"]),
              f"got {text[:200]}")

        print("== 4. reports ==")
        status, _, text = req("POST", "/api/staff/reports",
                              {"kind": "daily", "period": today_s, "completed": [],
                               "notes": "Nothing done."}, staff_headers(emp["token"]))
        check("empty completed -> 422", status == 422, f"got {status}")
        rep_ids = {}
        for kind, period in (("daily", today_s),
                             ("weekly", today.strftime("%Y-W%V")),
                             ("monthly", month_s)):
            status, _, text = req("POST", "/api/staff/reports",
                                  {"kind": kind, "period": period,
                                   "completed": [f"Finished {kind} work"],
                                   "pending": ["One pending item"],
                                   "notes": f"{kind} notes"},
                                  staff_headers(emp["token"]))
            check(f"{kind} report -> 200", status == 200, f"got {status}: {text[:150]}")
            rep_ids[kind] = body_json(text)["report"]["id"]
        status, _, text = req("POST", f"/api/admin/staff/reports/{rep_ids['daily']}/review",
                              {"reviewer_notes": "Good work."}, admin)
        check("admin reviews daily report -> 200", status == 200, f"got {status}")
        status, _, text = req("GET", "/api/staff/reports", headers=staff_headers(emp["token"]))
        check("member lists own reports",
              len(body_json(text)["reports"]) == 3, f"got {text[:200]}")
        status, _, text = req("GET", "/api/staff/reports", headers=staff_headers(mgr["token"]))
        check("other member sees none of them",
              len(body_json(text)["reports"]) == 0, f"got {text[:200]}")

        print("== 5. activities ==")
        status, _, text = req("GET", "/api/admin/staff/activities", headers=admin)
        acts = body_json(text)["activities"]
        kinds = {a["action"] for a in acts if a["email"] == emp_email}
        check("activities log has check-in + leave + report",
              {"check_in", "leave_request", "report_submit"} <= kinds,
              f"got kinds {sorted(kinds)}")
        status, _, text = req("GET", f"/api/admin/staff/activities?email={emp_email}",
                              headers=admin)
        check("admin filters activities by member",
              all(a["email"] == emp_email for a in body_json(text)["activities"]),
              f"got {text[:200]}")

        print("== 6. complaints ==")
        status, _, text = req("POST", "/api/staff/complaints",
                              {"subject": "System is slow", "message": "The upload page hangs."},
                              staff_headers(emp["token"]))
        check("complaint -> 200 open", status == 200
              and body_json(text)["complaint"]["status"] == "open",
              f"got {status}: {text[:150]}")
        comp_id = body_json(text)["complaint"]["id"]
        status, _, text = req("POST", f"/api/staff/complaints/{comp_id}/reply",
                              {"message": "Any update on this?"}, staff_headers(mgr["token"]))
        check("other member cannot reply -> 404", status == 404, f"got {status}")
        status, _, text = req("POST", f"/api/staff/complaints/{comp_id}/reply",
                              {"message": "Any update on this?"}, staff_headers(emp["token"]))
        check("owner reply -> 200 in_progress", status == 200
              and body_json(text)["complaint"]["status"] == "in_progress",
              f"got {status}: {text[:150]}")
        status, _, text = req("POST", f"/api/admin/staff/complaints/{comp_id}/reply",
                              {"message": "We are looking into it."}, admin)
        check("admin reply -> 200", status == 200, f"got {status}")
        status, _, text = req("POST", f"/api/admin/staff/complaints/{comp_id}/resolve",
                              {"resolution": "Fixed in today's deploy."}, admin)
        check("admin resolves -> 200 resolved", status == 200
              and body_json(text)["complaint"]["status"] == "resolved",
              f"got {status}: {text[:150]}")
        status, _, text = req("POST", f"/api/staff/complaints/{comp_id}/reply",
                              {"message": "Thanks!"}, staff_headers(emp["token"]))
        check("reply after resolve -> 409", status == 409, f"got {status}")

        print("== 7. salary ==")
        status, _, text = req("POST", "/api/admin/staff/salary",
                              {"email": emp_email, "month": month_s, "amount": 25000}, admin)
        check("admin sets salary -> 200 unpaid", status == 200
              and body_json(text)["salary"]["status"] == "unpaid",
              f"got {status}: {text[:150]}")
        sal_id = body_json(text)["salary"]["id"]
        status, _, text = req("POST", "/api/admin/staff/salary",
                              {"email": emp_email, "month": "2026-13", "amount": 25000}, admin)
        check("bad month -> 422", status == 422, f"got {status}")
        status, _, text = req("POST", "/api/admin/staff/salary",
                              {"email": emp_email, "month": month_s, "amount": 26000}, admin)
        upd = body_json(text)["salary"]
        check("re-set unpaid salary updates it in place",
              status == 200 and upd["id"] == sal_id and upd["amount"] == 26000,
              f"got {status}: {text[:200]}")
        status, _, text = req("POST", "/api/admin/staff/salary",
                              {"email": emp_email, "month": month_s, "amount": 25000}, admin)
        check("salary restored to 25000", status == 200
              and body_json(text)["salary"]["amount"] == 25000, f"got {status}")
        status, _, text = req("GET", "/api/staff/salary", headers=staff_headers(emp["token"]))
        check("member sees own salary",
              any(s["id"] == sal_id for s in body_json(text)["salaries"]),
              f"got {text[:200]}")
        status, _, text = req("GET", "/api/staff/salary", headers=staff_headers(mgr["token"]))
        check("other member sees none",
              not any(s["id"] == sal_id for s in body_json(text)["salaries"]),
              f"got {text[:200]}")
        status, _, text = req("POST", "/api/admin/staff/salary",
                              {"email": emp_email, "month": month_s, "amount": 1},
                              staff_headers(emp["token"]))
        check("staff cannot set salary -> 401", status == 401, f"got {status}")
        status, _, text = req("POST", f"/api/admin/staff/salary/{sal_id}/mark-paid",
                              {"paid_date": today_s}, admin)
        check("mark paid -> 200", status == 200
              and body_json(text)["salary"]["status"] == "paid",
              f"got {status}: {text[:150]}")
        status, _, text = req("GET", f"/api/staff/salary/{sal_id}/payslip",
                              headers=staff_headers(emp["token"]))
        slip = body_json(text)["payslip"]
        check("payslip shows name + amount + month",
              slip.get("name") and slip.get("amount") == 25000
              and slip.get("month") == month_s, f"got {text[:200]}")
        status, _, text = req("GET", f"/api/staff/salary/{sal_id}/payslip",
                              headers=staff_headers(mgr["token"]))
        check("other member cannot see payslip -> 404", status == 404, f"got {status}")

        print(f"\nRESULT: {CHECKS - len(FAILURES)}/{CHECKS} passed")
        if FAILURES:
            for f in FAILURES:
                print(f"  FAILED: {f}")
        return 0 if not FAILURES else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        cleanup_supabase_users()


if __name__ == "__main__":
    sys.exit(main())
