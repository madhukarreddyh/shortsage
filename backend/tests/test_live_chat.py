"""Live chat tests (roles build).

Own uvicorn on :8161 (ADMIN_TOKEN=<redacted> staff + chat stores in a
temp dir). Real Supabase TEST-project users for staff members
(unique emails per run), deleted at the end. No pytest: run as
`.venv/bin/python tests/test_live_chat.py` from backend/.

Covers: chat OFF by default (no icon state, 503s), admin toggle,
visitor conversation + messages + isolation by visitor key, staff
inbox + reply (permission-gated), real-time SSE delivery both ways
(no reload), admin inbox + reply + close, presence -> agents
online, toggle off again.
"""
import hashlib
import http.client
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8161
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
ADMIN_EMAIL = "chat-admin@shortsage.dev"
ADMIN_PASSWORD = "Chat-Admin1!"
STAFF_PASSWORD = "Test-Strong1!"

CHECKS = 0
FAILURES: list[str] = []
CREATED_SUPABASE: list[str] = []
ADMIN_HOLDER: list = []
TMP_HOLDER: list = []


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
    d = body_json(text)
    # Onboard fully: agreement + KYC so chat (a feature) works.
    token_staff = d["token"]
    status, _, text = req("GET", "/api/staff/agreement", headers=staff_headers(token_staff))
    version = body_json(text)["agreement"]["version"]
    status, _, text = req("POST", "/api/staff/agreement/accept",
                          {"version": version}, staff_headers(token_staff))
    assert status == 200, f"agreement accept failed: {status} {text[:150]}"
    import base64
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC")
    boundary = "----test" + uuid.uuid4().hex[:8]
    out = b""
    for k, v in {"document_type": "pan", "real_name": name}.items():
        out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    for k in ("front", "back", "live"):
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; "
                f"filename=\"{k}.png\"\r\nContent-Type: image/png\r\n\r\n").encode() + png + b"\r\n"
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


def sse_reader(path: str, headers: dict | None, out_q: "queue.Queue[str]",
               stop: threading.Event) -> None:
    """Read an SSE stream in a thread; push data lines into out_q."""
    try:
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
        conn.request("GET", path, headers=headers or {})
        resp = conn.getresponse()
        out_q.put(("__status__", resp.status))
        out_q.put(("__ctype__", resp.getheader("Content-Type") or ""))
        buf = b""
        while not stop.is_set():
            chunk = resp.read(1)
            if not chunk:
                break
            buf += chunk
            while b"\n\n" in buf:
                event, buf = buf.split(b"\n\n", 1)
                out_q.put(("event", event.decode(errors="replace")))
    except Exception as e:  # noqa: BLE001 - reader errors surface as a missing event
        out_q.put(("error", str(e)))


def wait_event(out_q: "queue.Queue[str]", needle: str, timeout: int = 20) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            kind, value = out_q.get(timeout=max(1, deadline - time.time()))
        except queue.Empty:
            return False
        if kind == "event" and needle in value:
            return True
    return False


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
    tmpdir = tempfile.mkdtemp(prefix="chat-test-")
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
        ADMIN_HOLDER.append(admin)
        run = uuid.uuid4().hex[:8]
        mgr_email = f"chat-mgr-{run}@shortsage.dev"
        emp_email = f"chat-emp-{run}@shortsage.dev"

        print("== 1. chat off by default ==")
        status, _, text = req("GET", "/api/chat/status")
        check("chat disabled by default", body_json(text).get("enabled") is False,
              f"got {text[:150]}")
        status, _, text = req("POST", "/api/chat/conversations",
                              {"visitor_key": "v1", "name": "Visitor"})
        check("create conversation while off -> 503", status == 503, f"got {status}")

        print("== 2. admin enables chat ==")
        status, _, text = req("PATCH", "/api/admin/staff/chat/settings",
                              {"enabled": True}, admin)
        check("admin enables chat -> 200", status == 200, f"got {status}: {text[:150]}")
        status, _, text = req("GET", "/api/chat/status")
        check("status enabled true", body_json(text).get("enabled") is True,
              f"got {text[:150]}")
        check("no agents online yet", body_json(text).get("agents_online") == 0,
              f"got {text[:150]}")

        print("== 3. visitor conversation ==")
        status, _, text = req("POST", "/api/chat/conversations",
                              {"visitor_key": "v1", "name": "Visitor One"})
        check("visitor creates conversation -> 200", status == 200, f"got {status}: {text[:150]}")
        conv_id = body_json(text)["conversation"]["id"]
        status, _, text = req("POST", f"/api/chat/{conv_id}/messages",
                              {"visitor_key": "v1", "text": "Hello, I need help with my video."})
        check("visitor posts message -> 200", status == 200, f"got {status}: {text[:150]}")
        status, _, text = req("POST", f"/api/chat/{conv_id}/messages",
                              {"visitor_key": "v1", "text": ""})
        check("empty message -> 422", status == 422, f"got {status}")
        status, _, text = req("GET", f"/api/chat/{conv_id}/messages?visitor_key=v1")
        msgs = body_json(text)["messages"]
        check("visitor reads own messages", len(msgs) == 1 and msgs[0]["text"].startswith("Hello"),
              f"got {text[:200]}")
        status, _, text = req("GET", f"/api/chat/{conv_id}/messages?visitor_key=someone-else")
        check("another visitor key -> 404 (isolation)", status == 404, f"got {status}")
        status, _, text = req("GET", f"/api/chat/{conv_id}/messages?visitor_key=v1&since={msgs[0]['id']}")
        check("since= filters to newer only", body_json(text)["messages"] == [],
              f"got {text[:200]}")

        print("== 4. staff inbox + reply ==")
        mgr = onboard(mgr_email, "Chat Mgr", "manager", admin)
        emp = onboard(emp_email, "Chat Emp", "employee", admin)
        status, _, text = req("GET", "/api/staff/chat/conversations",
                              headers=staff_headers(emp["token"]))
        check("employee without chat.reply -> 403", status == 403, f"got {status}")
        status, _, text = req("GET", "/api/staff/chat/conversations",
                              headers=staff_headers(mgr["token"]))
        check("manager lists inbox -> 200", status == 200, f"got {status}")
        check("inbox shows the conversation",
              any(c["id"] == conv_id for c in body_json(text)["conversations"]),
              f"got {text[:200]}")
        status, _, text = req("POST", f"/api/staff/chat/{conv_id}/assign", {},
                              staff_headers(mgr["token"]))
        check("staff assigns chat to self -> 200", status == 200, f"got {status}")
        status, _, text = req("POST", f"/api/staff/chat/{conv_id}/reply",
                              {"text": "Hi! Tell me what happened with your video."},
                              staff_headers(mgr["token"]))
        check("staff replies -> 200", status == 200, f"got {status}: {text[:150]}")
        status, _, text = req("GET", f"/api/chat/{conv_id}/messages?visitor_key=v1")
        msgs = body_json(text)["messages"]
        check("visitor sees the staff reply",
              len(msgs) == 2 and msgs[1]["sender"] == "staff", f"got {text[:200]}")

        print("== 5. presence -> agents online ==")
        status, _, text = req("POST", "/api/staff/presence", {},
                              staff_headers(mgr["token"]))
        check("staff heartbeat -> 200", status == 200, f"got {status}")
        status, _, text = req("GET", "/api/chat/status")
        check("agents_online is 1 after heartbeat",
              body_json(text).get("agents_online") == 1, f"got {text[:150]}")

        print("== 6. SSE: visitor sees staff reply live ==")
        q: queue.Queue = queue.Queue()
        stop = threading.Event()
        t = threading.Thread(target=sse_reader,
                             args=(f"/api/chat/{conv_id}/stream?visitor_key=v1", None, q, stop),
                             daemon=True)
        t.start()
        kind, value = q.get(timeout=10)
        check("SSE status 200", kind == "__status__" and value == 200, f"got {kind} {value}")
        kind, value = q.get(timeout=10)
        check("SSE content type event-stream",
              kind == "__ctype__" and "text/event-stream" in value, f"got {kind} {value}")
        status, _, text = req("POST", f"/api/staff/chat/{conv_id}/reply",
                              {"text": "This is the live message."},
                              staff_headers(mgr["token"]))
        check("staff posts live message", status == 200, f"got {status}")
        check("visitor SSE receives the reply without reload",
              wait_event(q, "This is the live message.", timeout=20))
        stop.set()
        t.join(timeout=5)

        print("== 7. admin inbox + close ==")
        status, _, text = req("GET", "/api/admin/support-chat/conversations", headers=admin)
        check("admin lists chats -> 200", status == 200, f"got {status}")
        status, _, text = req("POST", f"/api/admin/support-chat/{conv_id}/reply",
                              {"text": "Admin here — anything else?"}, admin)
        check("admin replies -> 200", status == 200, f"got {status}: {text[:150]}")
        status, _, text = req("POST", f"/api/admin/support-chat/{conv_id}/close", {}, admin)
        check("admin closes chat -> 200", status == 200, f"got {status}")
        status, _, text = req("POST", f"/api/chat/{conv_id}/messages",
                              {"visitor_key": "v1", "text": "Are you still there?"})
        check("visitor post to closed chat -> 409", status == 409, f"got {status}")
        status, _, text = req("POST", f"/api/staff/chat/{conv_id}/reply",
                              {"text": "Hello?"}, staff_headers(mgr["token"]))
        check("staff reply to closed chat -> 409", status == 409, f"got {status}")

        print("== 8. toggle off again ==")
        status, _, text = req("PATCH", "/api/admin/staff/chat/settings",
                              {"enabled": False}, admin)
        check("admin disables chat -> 200", status == 200, f"got {status}")
        status, _, text = req("POST", "/api/chat/conversations",
                              {"visitor_key": "v2", "name": "Late Visitor"})
        check("create conversation while off -> 503", status == 503, f"got {status}")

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
