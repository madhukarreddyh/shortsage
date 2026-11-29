"""Staff KYC tests (roles build).

Own uvicorn on :8162 (ADMIN_TOKEN=<redacted> staff + KYC stores in a
temp dir). Real Supabase TEST-project users for staff members
(unique emails per run), deleted at the end. No pytest: run as
`.venv/bin/python tests/test_staff_kyc.py` from backend/.

Covers: validation (document type, missing file, wrong file type,
empty name), submit -> pending + features blocked with
"verification under review", Fernet encryption at rest (bytes on
disk are not the image, no image bytes in the store JSON),
admin-only document serving + audit log, reject needs a reason,
rejected member stays blocked, resubmit -> pending again, approve
-> features work, PAN + Driving Licence variants, a member sees
only their own KYC.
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

PORT = 8162
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
ADMIN_EMAIL = "kyc-admin@shortsage.dev"
ADMIN_PASSWORD = "Kyc-Admin1!"
STAFF_PASSWORD = "Test-Strong1!"

CHECKS = 0
FAILURES: list[str] = []
CREATED_SUPABASE: list[str] = []
TMP_HOLDER: list = []

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC")
TXT_BYTES = b"this is not an image at all"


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
    """Invite + register + login + TOTP + agreement (no KYC yet)."""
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
    return {"token": token_staff, "email": email}


def submit_kyc(token: str, document_type: str = "aadhaar",
               real_name: str = "Test Person",
               files: dict | None = None):
    if files is None:
        files = {"front": ("front.png", "image/png", PNG_1PX),
                 "back": ("back.png", "image/png", PNG_1PX),
                 "live": ("live.png", "image/png", PNG_1PX)}
    boundary = "----test" + uuid.uuid4().hex[:8]
    out = b""
    for k, v in {"document_type": document_type, "real_name": real_name}.items():
        out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    for k, (fn, ct, data) in files.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; "
                f"filename=\"{fn}\"\r\nContent-Type: {ct}\r\n\r\n").encode() + data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    r = urllib.request.Request(BASE + "/api/staff/kyc", data=out, method="POST",
                               headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                                        "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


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
    tmpdir = tempfile.mkdtemp(prefix="kyc-test-")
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
        email = f"kyc-user-{run}@shortsage.dev"
        other_email = f"kyc-other-{run}@shortsage.dev"
        member = onboard(email, "Kyc User", "employee", admin)
        token = member["token"]

        print("== 1. validation ==")
        status, text = submit_kyc(token, document_type="passport")
        check("bad document type -> 422", status == 422, f"got {status}: {text[:150]}")
        status, text = submit_kyc(token, real_name="")
        check("empty real name -> 422", status == 422, f"got {status}")
        bad_files = {"front": ("front.txt", "text/plain", TXT_BYTES),
                     "back": ("back.png", "image/png", PNG_1PX),
                     "live": ("live.png", "image/png", PNG_1PX)}
        status, text = submit_kyc(token, files=bad_files)
        check("text file as photo -> 422", status == 422, f"got {status}: {text[:150]}")
        missing_files = {"front": ("front.png", "image/png", PNG_1PX),
                         "back": ("back.png", "image/png", PNG_1PX)}
        # missing live photo: build the request without it
        boundary = "----test" + uuid.uuid4().hex[:8]
        out = b""
        for k, v in {"document_type": "aadhaar", "real_name": "Test Person"}.items():
            out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        for k, (fn, ct, data) in missing_files.items():
            out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; "
                    f"filename=\"{fn}\"\r\nContent-Type: {ct}\r\n\r\n").encode() + data + b"\r\n"
        out += f"--{boundary}--\r\n".encode()
        r = urllib.request.Request(BASE + "/api/staff/kyc", data=out, method="POST",
                                   headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                                            "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                status, text = resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            status, text = e.code, e.read().decode()
        check("missing live photo -> 422", status == 422, f"got {status}")

        print("== 2. submit aadhaar ==")
        status, text = submit_kyc(token, document_type="aadhaar")
        check("submit aadhaar -> 200 pending", status == 200 and body_json(text)["status"] == "pending",
              f"got {status}: {text[:200]}")
        record_id = body_json(text)["record"]["id"]
        check("record hides file data",
              "files" not in body_json(text)["record"], f"got {text[:200]}")
        status, _, text = req("POST", "/api/staff/attendance/check-in", {},
                              staff_headers(token))
        check("features while pending -> 403 under review",
              status == 403 and "under review" in text, f"got {status}: {text[:150]}")
        status, _, text = req("GET", "/api/staff/kyc", headers=staff_headers(token))
        check("member sees own KYC",
              body_json(text)["record"]["email"] == email, f"got {text[:200]}")

        print("== 3. encrypted at rest ==")
        enc_dir = tmp_api / "staff_kyc" / record_id
        enc_files = sorted(p.name for p in enc_dir.glob("*.enc")) if enc_dir.exists() else []
        check("three encrypted files on disk", enc_files == ["back.enc", "front.enc", "live.enc"],
              f"got {enc_files}")
        raw = b"".join(p.read_bytes() for p in enc_dir.glob("*.enc")) if enc_dir.exists() else b""
        check("disk bytes are not the image", PNG_1PX not in raw)
        store_text = (tmp_api / "staff_kyc.json").read_text()
        check("store JSON has no image bytes", "iVBOR" not in store_text)
        check("store JSON has no document number field",
              "number" not in store_text.lower(), store_text[:200])

        print("== 4. admin-only document serving ==")
        r = urllib.request.Request(BASE + f"/api/admin/staff/kyc/{record_id}/document/front",
                                   method="GET", headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                s2 = resp.status
        except urllib.error.HTTPError as e:
            s2 = e.code
        check("staff token cannot fetch document -> 401", s2 == 401, f"got {s2}")
        r = urllib.request.Request(BASE + f"/api/admin/staff/kyc/{record_id}/document/front",
                                   method="GET", headers=admin)
        with urllib.request.urlopen(r, timeout=10) as resp:
            data = resp.read()
            check("admin fetches document -> bytes match original",
                  resp.status == 200 and data == PNG_1PX, f"got {resp.status}, {len(data)} bytes")
        audit = (tmp_api / "admin_audit.log").read_text() if (tmp_api / "admin_audit.log").exists() else ""
        check("document view audit-logged",
              "staff_kyc_document_viewed" in audit and record_id in audit, audit[-200:])

        print("== 5. reject -> resubmit -> approve ==")
        status, _, text = req("POST", f"/api/admin/staff/kyc/{record_id}/review",
                              {"approve": False}, admin)
        check("reject without reason -> 422", status == 422, f"got {status}")
        status, _, text = req("POST", f"/api/admin/staff/kyc/{record_id}/review",
                              {"approve": False, "reason": "Photo is blurry."}, admin)
        check("reject with reason -> 200", status == 200, f"got {status}: {text[:150]}")
        status, _, text = req("POST", "/api/staff/attendance/check-in", {},
                              staff_headers(token))
        check("rejected member stays blocked",
              status == 403 and "rejected" in text, f"got {status}: {text[:150]}")
        status, text = submit_kyc(token, document_type="pan")
        check("resubmit after rejection -> 200 pending",
              status == 200 and body_json(text)["status"] == "pending",
              f"got {status}: {text[:150]}")
        record_id2 = body_json(text)["record"]["id"]
        check("resubmit uses PAN", body_json(text)["record"]["document_type"] == "pan",
              f"got {text[:150]}")
        status, _, text = req("POST", f"/api/admin/staff/kyc/{record_id2}/review",
                              {"approve": True}, admin)
        check("approve -> 200", status == 200, f"got {status}")
        status, _, text = req("GET", "/api/staff/me", headers=staff_headers(token))
        check("KYC approved in gates",
              body_json(text)["member"]["gates"]["kyc_status"] == "approved",
              f"got {text[:200]}")
        status, _, text = req("POST", f"/api/admin/staff/kyc/{record_id2}/review",
                              {"approve": True}, admin)
        check("review an decided record -> 409", status == 409, f"got {status}")

        print("== 6. driving licence + isolation ==")
        other = onboard(other_email, "Other User", "employee", admin)
        status, text = submit_kyc(other["token"], document_type="driving_licence")
        check("submit driving licence -> 200", status == 200, f"got {status}: {text[:150]}")
        status, _, text = req("GET", "/api/staff/kyc", headers=staff_headers(other["token"]))
        check("other member sees only their own KYC",
              body_json(text)["record"]["email"] == other_email, f"got {text[:200]}")
        status, _, text = req("GET", "/api/admin/staff/kyc?status=pending", headers=admin)
        check("admin lists pending KYC",
              any(r["email"] == other_email for r in body_json(text)["records"]),
              f"got {text[:200]}")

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
