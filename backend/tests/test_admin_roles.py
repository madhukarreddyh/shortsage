"""Admin roles + teams + staff auth/2FA/gates tests (roles build).

Own uvicorn on :8160 (ADMIN_TOKEN=<redacted> staff + admin stores in a
temp dir — nothing touches the live backend/data/ files). Real
Supabase TEST-project users are created for staff members (unique
emails per run) and deleted at the end. No pytest: run as
`.venv/bin/python tests/test_admin_roles.py` from backend/.

Covers: built-in + custom roles, teams + permission union, invite
create/resend/revoke/accept, register, login + TOTP enrollment +
wrong-code rejection, raw-Supabase-token bypass rejection, staff
can never reach any /api/admin/* route, feature gates (agreement,
KYC "verification under review"), staff unban (never ban), staff
remove-user, disable/enable/fire/re-hire, email-verification toggle
+ code confirm, agreement version bump, admin 2FA reset, team view.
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
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8160
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
ADMIN_EMAIL = "roles-admin@shortsage.dev"
ADMIN_PASSWORD = "Roles-Admin1!"
STAFF_PASSWORD = "Test-Strong1!"

CHECKS = 0
FAILURES: list[str] = []
CREATED_SUPABASE: list[str] = []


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


def multipart_req(path: str, fields: dict, files: dict, headers: dict | None = None):
    boundary = "----test" + uuid.uuid4().hex[:8]
    out = b""
    for k, v in fields.items():
        out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    for k, (fn, ct, data) in files.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; "
                f"filename=\"{fn}\"\r\nContent-Type: {ct}\r\n\r\n").encode() + data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    h = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if headers:
        h.update(headers)
    r = urllib.request.Request(BASE + path, data=out, headers=h, method="POST")
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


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
    """Clear the rate-limit buckets (login is IP-keyed, 5/5 min)."""
    status, _, text = req("POST", "/api/admin/rate-limits/reset", headers=admin)
    assert status == 200, f"rate-limit reset failed: {status} {text[:150]}"



def _verify_email_now(email: str) -> None:
    """Issue an email code in-process (shared store) and confirm it
    over HTTP — the send step is simulated, the verify path is real."""
    import os as _os
    _os.environ["SHORTSAGE_STAFF_DATA_DIR"] = str(TMP_HOLDER[0])
    from app import staff as staff_mod
    code = staff_mod.issue_email_code(email)
    status, _, text = req("POST", "/api/staff/verify-email/confirm",
                          {"email": email, "code": code})
    assert status == 200, f"email confirm failed: {status} {text[:150]}"


def totp_code(secret: str) -> str:
    from app import staff_totp
    return staff_totp.current_code(secret)


def onboard(email: str, name: str, role: str, admin: dict,
            team_ids: list | None = None) -> dict:
    """Invite + register + login + TOTP enroll. Returns
    {token, member, email} (session token, no agreement/KYC yet)."""
    reset_limits(ADMIN_HOLDER[0])
    status, _, text = req("POST", "/api/admin/staff/invites",
                          {"email": email, "role_id": role, "team_ids": team_ids or []}, admin)
    assert status == 200, f"invite failed: {status} {text[:200]}"
    link = body_json(text)["invite_link"]
    token = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)["invite"][0]
    status, _, text = req("POST", "/api/staff/register",
                          {"token": token, "name": name, "password": STAFF_PASSWORD})
    assert status == 200, f"register failed: {status} {text[:200]}"
    status, _, text = req("POST", "/api/staff/login", {"email": email, "password": STAFF_PASSWORD})
    if status == 403 and "Email verification" in text:
        # Toggle is on: verify by code first, then log in again.
        _verify_email_now(email)
        status, _, text = req("POST", "/api/staff/login", {"email": email, "password": STAFF_PASSWORD})
    assert status == 200, f"login failed: {status} {text[:200]}"
    d = body_json(text)
    assert d.get("totp_setup_required") is True, f"expected totp setup: {text[:200]}"
    pending = d["pending_token"]
    status, _, text = req("POST", "/api/staff/totp/setup", {"pending_token": pending})
    assert status == 200, f"totp setup failed: {status} {text[:200]}"
    secret = body_json(text)["secret"]
    status, _, text = req("POST", "/api/staff/totp/enable",
                          {"pending_token": pending, "code": totp_code(secret)})
    assert status == 200, f"totp enable failed: {status} {text[:200]}"
    d = body_json(text)
    CREATED_SUPABASE.append(email)
    return {"token": d["token"], "member": d["member"], "email": email}


def staff_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def accept_agreement(token: str) -> None:
    status, _, text = req("GET", "/api/staff/agreement", headers=staff_headers(token))
    assert status == 200, f"agreement get failed: {status} {text[:150]}"
    version = body_json(text)["agreement"]["version"]
    status, _, text = req("POST", "/api/staff/agreement/accept",
                          {"version": version}, staff_headers(token))
    assert status == 200, f"agreement accept failed: {status} {text[:150]}"


PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC")


def approve_kyc(email: str, token: str, admin: dict, document_type: str = "aadhaar") -> None:
    files = {"front": ("front.png", "image/png", PNG_1PX),
             "back": ("back.png", "image/png", PNG_1PX),
             "live": ("live.png", "image/png", PNG_1PX)}
    status, text = multipart_req("/api/staff/kyc",
                                 {"document_type": document_type, "real_name": "Test Person"},
                                 files, staff_headers(token))
    assert status == 200, f"kyc submit failed: {status} {text[:200]}"
    status, _, text = req("GET", "/api/admin/staff/kyc?status=pending", headers=admin)
    assert status == 200
    recs = [r for r in body_json(text)["records"] if r["email"] == email]
    assert recs, "kyc record not found for admin"
    status, _, text = req("POST", f"/api/admin/staff/kyc/{recs[0]['id']}/review",
                          {"approve": True}, admin)
    assert status == 200, f"kyc approve failed: {status} {text[:200]}"


def fully_onboard(email: str, name: str, role: str, admin: dict,
                  team_ids: list | None = None) -> dict:
    out = onboard(email, name, role, admin, team_ids)
    accept_agreement(out["token"])
    approve_kyc(email, out["token"], admin)
    return out


def supabase_env() -> dict:
    """Supabase project for the admin API calls this suite makes
    (create/delete the victim user). Prefers SUPABASE_* already in
    the environment — the merge runner exports the TEST project so
    the suite never touches the live project — and falls back to
    backend/.env. The test server inherits the same environment, so
    both sides always point at the same project; the admin ban in
    the merged app writes to the Supabase `bans` table, which only
    exists where the anticheat DDL ran (the test project)."""
    env = {}
    for _k in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        if os.environ.get(_k):
            env[_k] = os.environ[_k]
    if env.get("SUPABASE_URL") and env.get("SUPABASE_SERVICE_KEY"):
        return env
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


ADMIN_HOLDER: list = []
TMP_HOLDER: list = []


def main() -> int:
    tmpdir = tempfile.mkdtemp(prefix="roles-test-")
    TMP_HOLDER.append(tmpdir)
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
    env["SHORTSAGE_PHONE_VERIFICATION_DATA_DIR"] = str(tmp_api)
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
        ADMIN_HOLDER.append(admin)
        run = uuid.uuid4().hex[:8]
        mgr_email = f"roles-mgr-{run}@shortsage.dev"
        emp_email = f"roles-emp-{run}@shortsage.dev"
        ops_email = f"roles-ops-{run}@shortsage.dev"
        victim_email = f"roles-victim-{run}@shortsage.dev"

        print("== 1. roles ==")
        status, _, text = req("GET", "/api/admin/staff/roles", headers=admin)
        roles = body_json(text)["roles"]
        check("5 built-in roles", len([r for r in roles if r.get("builtin")]) == 5,
              f"got {len(roles)}")
        check("manager has users.view",
              "users.view" in next(r for r in roles if r["id"] == "manager")["permissions"])
        status, _, text = req("POST", "/api/admin/staff/roles",
                              {"name": "Ops", "permissions": ["users.view", "users.remove"]}, admin)
        check("create custom role -> 200", status == 200, f"got {status}: {text[:150]}")
        ops_role = body_json(text)["role"]["id"]
        status, _, text = req("POST", "/api/admin/staff/roles",
                              {"name": "Bad", "permissions": ["nope"]}, admin)
        check("unknown permission -> 422", status == 422, f"got {status}")
        status, _, text = req("PATCH", f"/api/admin/staff/roles/{ops_role}",
                              {"permissions": ["users.view", "users.remove", "users.unban"]}, admin)
        check("update custom role -> 200", status == 200, f"got {status}")
        status, _, text = req("DELETE", "/api/admin/staff/roles/manager", headers=admin)
        check("delete built-in role -> 422", status == 422, f"got {status}")

        print("== 2. teams ==")
        status, _, text = req("POST", "/api/admin/staff/teams",
                              {"name": "Support", "lead_email": mgr_email,
                               "permissions": ["chat.reply"]}, admin)
        check("team lead must be staff -> 422", status == 422, f"got {status}")
        status, _, text = req("POST", "/api/admin/staff/teams",
                              {"name": "Support", "permissions": ["chat.reply"]}, admin)
        check("create team -> 200", status == 200, f"got {status}: {text[:150]}")
        team_id = body_json(text)["team"]["id"]

        print("== 3. invites ==")
        status, _, text = req("POST", "/api/admin/staff/invites",
                              {"email": mgr_email, "role_id": "manager"}, admin)
        check("create invite -> 200", status == 200, f"got {status}: {text[:150]}")
        inv = body_json(text)
        check("invite hides token hash/enc",
              "token_hash" not in inv["invite"] and "token_enc" not in inv["invite"], str(inv["invite"].keys()))
        link1 = inv["invite_link"]
        status, _, text = req("POST", "/api/admin/staff/invites",
                              {"email": mgr_email, "role_id": "manager"}, admin)
        check("re-invite pending keeps same link",
              body_json(text)["invite_link"] == link1, f"got {text[:150]}")
        token = urllib.parse.parse_qs(urllib.parse.urlparse(link1).query)["invite"][0]
        status, _, text = req("GET", f"/api/staff/invites/accept?token={token}")
        check("invite accept-check -> 200", status == 200, f"got {status}")
        status, _, text = req("GET", "/api/staff/invites/accept?token=bogus")
        check("bad invite token -> 404", status == 404, f"got {status}")

        print("== 4. register + login + 2FA ==")
        status, _, text = req("POST", "/api/staff/register",
                              {"token": token, "name": "Mgr One", "password": "weak"})
        check("weak password -> 422", status == 422, f"got {status}")
        status, _, text = req("POST", "/api/staff/login",
                              {"email": mgr_email, "password": "Wrong-Pass1!"})
        check("login unknown member -> 401", status == 401, f"got {status}")
        status, _, text = req("POST", "/api/staff/register",
                              {"token": token, "name": "Mgr One", "password": STAFF_PASSWORD})
        check("register -> 200", status == 200, f"got {status}: {text[:200]}")
        CREATED_SUPABASE.append(mgr_email)
        status, _, text = req("POST", "/api/staff/register",
                              {"token": token, "name": "Mgr One", "password": STAFF_PASSWORD})
        check("same invite twice -> 404", status == 404, f"got {status}")
        status, _, text = req("POST", "/api/staff/login",
                              {"email": mgr_email, "password": "Wrong-Pass1!"})
        check("login wrong password -> 401", status == 401, f"got {status}")
        status, _, text = req("POST", "/api/staff/login",
                              {"email": mgr_email, "password": STAFF_PASSWORD})
        d = body_json(text)
        check("login ok -> totp_setup_required", d.get("totp_setup_required") is True,
              f"got {text[:150]}")
        pending = d["pending_token"]
        status, _, text = req("POST", "/api/staff/totp/setup", {"pending_token": pending})
        secret = body_json(text).get("secret")
        check("totp setup returns secret", bool(secret), f"got {text[:150]}")
        status, _, text = req("POST", "/api/staff/totp/enable",
                              {"pending_token": pending, "code": "000000"})
        check("totp enable wrong code -> 401", status == 401, f"got {status}")
        status, _, text = req("POST", "/api/staff/totp/enable",
                              {"pending_token": pending, "code": totp_code(secret)})
        check("totp enable right code -> 200 + session", status == 200 and "token" in body_json(text),
              f"got {status}: {text[:150]}")
        mgr_token = body_json(text)["token"]
        # A raw Supabase token must NOT work on staff endpoints.
        status, _, text = req("POST", "/api/staff/login",
                              {"email": mgr_email, "password": STAFF_PASSWORD})
        pending2 = body_json(text)["pending_token"]
        # sign in via the normal user login to get a raw Supabase token
        status, _, text = req("POST", "/api/auth/login",
                              {"email": mgr_email, "password": STAFF_PASSWORD,
                               "turnstile_token": None})
        raw = body_json(text).get("access_token")
        if raw:
            status, _, text = req("GET", "/api/staff/me",
                                  headers={"Authorization": f"Bearer {raw}"})
            check("raw Supabase token on staff endpoint -> 401", status == 401,
                  f"got {status}")
        else:
            check("raw Supabase token on staff endpoint -> 401 (no token minted)",
                  False, f"user login: {text[:150]}")

        print("== 5. staff can never reach admin ==")
        status, _, text = req("GET", "/api/admin/staff/members",
                              headers=staff_headers(mgr_token))
        check("staff -> admin members -> 401", status == 401, f"got {status}")
        status, _, text = req("GET", "/api/admin/users",
                              headers=staff_headers(mgr_token))
        check("staff -> admin users -> 401", status == 401, f"got {status}")
        status, _, text = req("POST", "/api/admin/staff/invites",
                              {"email": "x@shortsage.dev", "role_id": "employee"},
                              staff_headers(mgr_token))
        check("staff -> admin invite create -> 401", status == 401, f"got {status}")

        print("== 6. gates: agreement then KYC ==")
        status, _, text = req("POST", "/api/staff/attendance/check-in", {},
                              staff_headers(mgr_token))
        check("features before agreement -> 403", status == 403, f"got {status}: {text[:150]}")
        accept_agreement(mgr_token)
        status, _, text = req("POST", "/api/staff/attendance/check-in", {},
                              staff_headers(mgr_token))
        check("features before KYC -> 403 under review",
              status == 403 and "under review" in text, f"got {status}: {text[:150]}")
        approve_kyc(mgr_email, mgr_token, admin)
        status, _, text = req("GET", "/api/staff/me", headers=staff_headers(mgr_token))
        check("KYC approved in gates",
              body_json(text)["member"]["gates"]["kyc_status"] == "approved", f"got {text[:200]}")

        print("== 7. permissions ==")
        emp = onboard(emp_email, "Emp One", "employee", admin)
        CREATED_SUPABASE.append(emp_email)
        accept_agreement(emp["token"])
        approve_kyc(emp_email, emp["token"], admin)
        status, _, text = req("GET", "/api/staff/users", headers=staff_headers(emp["token"]))
        check("employee list users -> 403", status == 403, f"got {status}")
        status, _, text = req("GET", "/api/staff/users", headers=staff_headers(mgr_token))
        check("manager list users -> 200", status == 200, f"got {status}: {text[:150]}")
        # Team permission union: employee joins a team with users.view.
        status, _, text = req("POST", "/api/admin/staff/teams",
                              {"name": "Viewers", "permissions": ["users.view"]}, admin)
        viewers_team = body_json(text)["team"]["id"]
        status, _, text = req("POST", f"/api/admin/staff/teams/{viewers_team}/members",
                              {"email": emp_email}, admin)
        check("add member to team -> 200", status == 200, f"got {status}")
        status, _, text = req("GET", "/api/staff/users", headers=staff_headers(emp["token"]))
        check("team permission union grants users.view", status == 200, f"got {status}")
        # Team view: lead sees the team.
        status, _, text = req("PATCH", f"/api/admin/staff/teams/{team_id}",
                              {"lead_email": mgr_email}, admin)
        check("set team lead -> 200", status == 200, f"got {status}")
        status, _, text = req("POST", f"/api/admin/staff/teams/{team_id}/members",
                              {"email": emp_email}, admin)
        status, _, text = req("GET", "/api/staff/team", headers=staff_headers(mgr_token))
        teams = body_json(text)["teams"]
        check("team lead sees their team",
              any(t["team"]["id"] == team_id and t["is_lead"] for t in teams),
              f"got {text[:200]}")

        print("== 8. unban (never ban) + remove ==")
        # Victim: a real Supabase user on the TEST project.
        env2 = supabase_env()
        os.environ["SUPABASE_URL"] = env2["SUPABASE_URL"]
        os.environ["SUPABASE_ANON_KEY"] = env2.get("SUPABASE_ANON_KEY", "")
        os.environ["SUPABASE_SERVICE_KEY"] = env2["SUPABASE_SERVICE_KEY"]
        from app import supabase_auth
        supabase_auth.admin_create_user(victim_email, STAFF_PASSWORD, "Victim")
        CREATED_SUPABASE.append(victim_email)
        status, _, text = req("POST", f"/api/admin/users/{victim_email}/ban",
                              {"reason": "test ban"}, admin)
        check("admin bans victim -> 200", status == 200, f"got {status}: {text[:150]}")
        status, _, text = req("POST", f"/api/staff/users/{victim_email}/ban", {},
                              staff_headers(mgr_token))
        check("staff ban attempt -> 403 always", status == 403, f"got {status}")
        status, _, text = req("POST", f"/api/staff/users/{victim_email}/unban", {},
                              staff_headers(mgr_token))
        check("manager unban -> 200", status == 200, f"got {status}: {text[:150]}")
        status, _, text = req("POST", f"/api/staff/users/{victim_email}/unban", {},
                              staff_headers(mgr_token))
        check("unban a non-banned user -> 404", status == 404, f"got {status}")
        status, _, text = req("POST", f"/api/staff/users/{victim_email}/unban", {},
                              staff_headers(emp["token"]))
        check("employee unban -> 403 (no permission)", status == 403, f"got {status}")
        # Remove: ops member with users.remove.
        ops = fully_onboard(ops_email, "Ops One", ops_role, admin)
        CREATED_SUPABASE.append(ops_email)
        status, _, text = req("POST", f"/api/staff/users/{victim_email}/remove", {},
                              staff_headers(ops["token"]))
        check("ops remove user -> 200", status == 200, f"got {status}: {text[:200]}")
        CREATED_SUPABASE.remove(victim_email)
        try:
            supabase_auth.sign_in(victim_email, STAFF_PASSWORD)
            check("removed user cannot sign in", False, "sign-in still works")
        except supabase_auth.SupabaseAuthError:
            check("removed user cannot sign in", True)
        status, _, text = req("POST", f"/api/staff/users/{mgr_email}/remove", {},
                              staff_headers(ops["token"]))
        check("staff cannot remove a staff account -> 403", status == 403, f"got {status}")
        # Delete a role that still has members -> 409.
        status, _, text = req("DELETE", f"/api/admin/staff/roles/{ops_role}", headers=admin)
        check("delete role with members -> 409", status == 409, f"got {status}")

        print("== 9. disable / enable / fire / re-hire ==")
        reset_limits(admin)
        status, _, text = req("POST", f"/api/admin/staff/members/{emp_email}/disable", {}, admin)
        check("admin disable -> 200", status == 200, f"got {status}")
        status, _, text = req("POST", "/api/staff/login",
                              {"email": emp_email, "password": STAFF_PASSWORD})
        check("disabled member login -> 403", status == 403, f"got {status}: {text[:150]}")
        status, _, text = req("POST", f"/api/admin/staff/members/{emp_email}/enable", {}, admin)
        check("admin enable -> 200", status == 200, f"got {status}")
        status, _, text = req("POST", "/api/staff/login",
                              {"email": emp_email, "password": STAFF_PASSWORD})
        check("re-enabled member login ok", status == 200 and "totp_required" in text,
              f"got {status}: {text[:150]}")
        status, _, text = req("POST", f"/api/admin/staff/members/{emp_email}/fire",
                              {"reason": ""}, admin)
        check("fire without reason -> 422", status == 422, f"got {status}")
        status, _, text = req("POST", f"/api/admin/staff/members/{emp_email}/fire",
                              {"reason": "Test termination"}, admin)
        check("fire with reason -> 200", status == 200, f"got {status}")
        status, _, text = req("POST", "/api/staff/login",
                              {"email": emp_email, "password": STAFF_PASSWORD})
        check("fired member login -> 403", status == 403, f"got {status}")
        status, _, text = req("GET", "/api/staff/me", headers=staff_headers(emp["token"]))
        check("fired member session -> 403", status == 403, f"got {status}")
        status, _, text = req("POST", f"/api/admin/staff/members/{emp_email}/rehire", {}, admin)
        check("re-hire -> 200", status == 200, f"got {status}")
        status, _, text = req("POST", "/api/staff/login",
                              {"email": emp_email, "password": STAFF_PASSWORD})
        check("re-hired member login ok", status == 200, f"got {status}")

        print("== 10. email verification toggle + code ==")
        reset_limits(admin)
        status, _, text = req("PATCH", "/api/admin/staff/settings",
                              {"email_verification_enabled": True}, admin)
        check("toggle email verification on -> 200", status == 200, f"got {status}")
        ver_email = f"roles-ver-{run}@shortsage.dev"
        # Manual invite + register (no auto-verify): the member must
        # be unverified at this point.
        reset_limits(admin)
        status, _, text = req("POST", "/api/admin/staff/invites",
                              {"email": ver_email, "role_id": "employee"}, admin)
        assert status == 200, f"invite failed: {status} {text[:150]}"
        link = body_json(text)["invite_link"]
        token = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)["invite"][0]
        status, _, text = req("POST", "/api/staff/register",
                              {"token": token, "name": "Ver One", "password": STAFF_PASSWORD})
        assert status == 200, f"register failed: {status} {text[:150]}"
        CREATED_SUPABASE.append(ver_email)
        status, _, text = req("GET", "/api/admin/staff/members", headers=admin)
        ver_member = next(m for m in body_json(text)["members"] if m["email"] == ver_email)
        check("new member email_verified false when toggle on",
              ver_member["email_verified"] is False, f"got {ver_member}")
        status, _, text = req("POST", "/api/staff/login",
                              {"email": ver_email, "password": STAFF_PASSWORD})
        check("unverified member login -> 403", status == 403, f"got {status}: {text[:150]}")
        # Issue the code in-process (same shared store) and confirm over HTTP.
        os.environ["SHORTSAGE_STAFF_DATA_DIR"] = str(tmp_api)
        from app import staff as staff_mod
        code = staff_mod.issue_email_code(ver_email)
        assert code and len(code) == 6 and code.isdigit(), "code not issued"
        status, _, text = req("POST", "/api/staff/verify-email/confirm",
                              {"email": ver_email, "code": "000000"})
        check("wrong email code -> 422", status == 422, f"got {status}")
        status, _, text = req("POST", "/api/staff/verify-email/confirm",
                              {"email": ver_email, "code": code})
        check("right email code -> 200 verified", status == 200, f"got {status}: {text[:150]}")
        status, _, text = req("POST", "/api/staff/login",
                              {"email": ver_email, "password": STAFF_PASSWORD})
        check("verified member login ok", status == 200, f"got {status}")
        status, _, text = req("PATCH", "/api/admin/staff/settings",
                              {"email_verification_enabled": False}, admin)
        check("toggle email verification off -> 200", status == 200, f"got {status}")

        print("== 11. agreement version bump ==")
        status, _, text = req("PATCH", "/api/admin/staff/agreement",
                              {"text": "ShortSage staff agreement — updated rules. "
                                       "1. Never share your login with anyone. "
                                       "2. Never share confidential details outside the staff. "
                                       "3. Never share anything happening inside with anyone outside the staff."},
                              admin)
        check("agreement update bumps version", status == 200 and body_json(text)["agreement"]["version"] == 2,
              f"got {status}: {text[:150]}")
        status, _, text = req("POST", "/api/staff/attendance/check-in", {},
                              staff_headers(mgr_token))
        check("old acceptance no longer counts -> 403", status == 403, f"got {status}")
        accept_agreement(mgr_token)
        status, _, text = req("GET", "/api/admin/staff/agreement", headers=admin)
        check("admin sees acceptances",
              any(a["email"] == mgr_email and a["version"] == 2
                  for a in body_json(text)["acceptances"]), f"got {text[:200]}")

        print("== 12. admin 2FA reset ==")
        reset_limits(admin)
        status, _, text = req("POST", f"/api/admin/staff/members/{mgr_email}/totp/reset", {}, admin)
        check("admin 2FA reset -> 200", status == 200, f"got {status}")
        status, _, text = req("POST", "/api/staff/login",
                              {"email": mgr_email, "password": STAFF_PASSWORD})
        check("after reset login asks for setup again",
              body_json(text).get("totp_setup_required") is True, f"got {status}: {text[:150]}")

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
