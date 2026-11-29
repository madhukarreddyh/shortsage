"""Support tickets + Business contact tests (user order 2026-11-27).

Own uvicorn on :8161 with Supabase keys blanked (so the
X-User-Email local-dev fallback is the test identity) and every
store pointed at temp dirs — nothing here touches the live
backend/data/ files. Admin auth is cookie-only, from a test admin
credential bootstrapped via SHORTSAGE_ADMIN_CREDENTIALS_JSON.

Attachments are fake bytes (a 67-byte PNG, a small .mp4 header):
the server validates content-type + extension + size only — no
media is decoded, so no real video is needed to prove the store /
auto-delete paths.

Covers: create/list/view/reply/close flow; category + message
validation (422); user isolation (user B gets 404 on user A's
ticket, and B's list never contains it); image + video upload;
oversize + wrong-type rejection; admin settings caps round-trip;
admin reply (incl. reopen of a resolved ticket); resolve/close
auto-delete PROVEN FROM DISK (the files are gone, the rows say
deleted, download answers 404); notifications on created/replied/
resolved read back from the stored notifications file; Business
contact (403 for non-Business, 201 for enterprise, separate admin
inbox — never in the ticket list); admin-only routes reject
non-admin (401); "support" rate rule (10/hour/IP — reset first,
then 10 creates pass and the 11th 429s); public POST /api/contact
still works (regression guard).

Run: python3 tests/test_support_tickets.py   (from backend/)
"""
import hashlib
import json
import os
import shutil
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

PORT = 8161
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test-admin-token-8161"
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Test-Admin-8161-Strong!"

USER_A = "ticket-alice@shortsage.dev"
USER_B = "ticket-bob@shortsage.dev"
USER_C = "ticket-carol@shortsage.dev"  # becomes Business (enterprise)

PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082")
MP4_BYTES = b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00isomiso2" + b"\x00" * 64

CHECKS = 0
FAILURES = []


def check(name, cond, extra=""):
    global CHECKS
    CHECKS += 1
    if cond:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name} {extra}")
        FAILURES.append(name)


def http(method, path, headers=None, body=None, raw_headers=None):
    req = urllib.request.Request(BASE + path, method=method,
                                 headers=headers or {}, data=body)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:  # noqa: BLE001 — connection errors are failures too
        return 0, str(e).encode()


def j(method, path, headers=None, body=None):
    status, raw = http(method, path, headers, body)
    try:
        return status, json.loads(raw.decode())
    except Exception:  # noqa: BLE001
        return status, raw.decode(errors="replace")


def user_headers(email):
    return {"X-User-Email": email}


def multipart(fields, files):
    """files: [(field, filename, content_type, bytes)]"""
    boundary = "----testboundary" + uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    for name, filename, ctype, data in files:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n".encode() + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def post_ticket(email, fields, files=()):
    body, ctype = multipart(fields, list(files))
    return j("POST", "/api/support/tickets",
             {"X-User-Email": email, "Content-Type": ctype}, body)


def post_reply(email, ticket_id, fields, files=()):
    body, ctype = multipart(fields, list(files))
    return j("POST", f"/api/support/tickets/{ticket_id}/replies",
             {"X-User-Email": email, "Content-Type": ctype}, body)


def admin_post_reply(cookie, ticket_id, fields, files=()):
    body, ctype = multipart(fields, list(files))
    return j("POST", f"/api/admin/support/tickets/{ticket_id}/replies",
             {"Cookie": cookie, "Content-Type": ctype}, body)


def _admin_credential_json():
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login():
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    req = urllib.request.Request(BASE + "/api/admin/login", method="POST",
                                 headers={"Content-Type": "application/json"}, data=data)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            cookie = r.headers.get("Set-Cookie", "")
            return cookie.split(";")[0] if cookie else ""
    except urllib.error.HTTPError as e:
        print("  admin login failed:", e.code, e.read()[:200])
        return ""


def wait_health(timeout=60):
    for _ in range(int(timeout * 2)):
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    return False


def main():
    tmp = Path(tempfile.mkdtemp(prefix="support-test-"))
    tmp_api = tmp / "api"
    tmp_api.mkdir(parents=True)
    shutil.copy(BACKEND / "data" / "plans.json", tmp_api / "plans.json")
    env = dict(os.environ)
    for _v in ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET"):
        env[_v] = ""
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    env["SMTP_HOST"] = ""
    env["SMTP_USER"] = ""
    env["SMTP_PASSWORD"] = ""
    env["SHORTSAGE_SUPPORT_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_NOTIFICATIONS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_ADMIN_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_ADMIN_AUDIT_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_ADMIN_SETTINGS_FILE"] = str(tmp_api / "admin_settings.json")
    env["SHORTSAGE_AUTH_METHODS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_PLANS_FILE"] = str(tmp_api / "plans.json")
    env["SHORTSAGE_RATE_LIMITS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_CONTACT_DATA_DIR"] = str(tmp_api)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if not wait_health():
            print("server did not come up")
            return 1
        cookie = admin_login()
        check("admin-login", bool(cookie))
        if not cookie:
            return 1

        # ---- unauthenticated + admin-only gates --------------------
        s, _ = j("GET", "/api/support/tickets")
        check("user-list-needs-auth", s == 401, f"got {s}")
        s, _ = j("GET", "/api/admin/support/tickets")
        check("admin-list-needs-cookie", s == 401, f"got {s}")

        # ---- validation --------------------------------------------
        s, b = post_ticket(USER_A, {"category": "nope", "subject": "x",
                                    "message": "long enough message here"})
        check("bad-category-422", s == 422, f"got {s}: {b}")
        s, b = post_ticket(USER_A, {"category": "billing", "subject": "Refund?",
                                    "message": "short"})
        check("short-message-422", s == 422, f"got {s}: {b}")
        s, b = post_ticket(USER_A, {"category": "billing", "subject": "",
                                    "message": "long enough message here"})
        check("empty-subject-422", s == 422, f"got {s}: {b}")

        # ---- create with an image ----------------------------------
        s, t1 = post_ticket(USER_A, {
            "category": "video_problem", "subject": "No sound in my clip",
            "message": "My rendered clip has no sound at all, please check this problem."},
            [("files", "shot.png", "image/png", PNG_BYTES)])
        check("create-ticket-201", s == 201, f"got {s}: {t1}")
        tid = t1["id"]
        check("ticket-open", t1.get("status") == "open")
        check("ticket-category", t1.get("category") == "video_problem")
        att = t1["messages"][0]["attachments"][0]
        check("image-attachment-recorded",
              att["filename"] == "shot.png" and att["kind"] == "image"
              and att["size_bytes"] == len(PNG_BYTES) and not att["deleted"])
        att_path = tmp_api / "ticket_attachments" / tid / os.path.basename(
            json.loads((tmp_api / "support_tickets.json").read_text())[0]
            ["messages"][0]["attachments"][0]["stored_name"])
        check("image-file-on-disk", att_path.is_file(), str(att_path))
        att_id = att["id"]

        # ---- wrong type + too many files ---------------------------
        s, b = post_ticket(USER_A, {
            "category": "account", "subject": "Bad file",
            "message": "Trying to upload something that is not media."},
            [("files", "evil.exe", "application/octet-stream", b"MZ" + b"\x00" * 10)])
        check("exe-upload-422", s == 422, f"got {s}: {b}")
        s, rows = j("GET", "/api/support/tickets", user_headers(USER_A))
        check("bad-upload-no-ticket", len(rows) == 1, f"got {len(rows)}")

        # ---- list / view / isolation -------------------------------
        s, rows = j("GET", "/api/support/tickets", user_headers(USER_A))
        check("list-own", s == 200 and len(rows) == 1 and rows[0]["id"] == tid)
        s, rows = j("GET", "/api/support/tickets", user_headers(USER_B))
        check("list-other-empty", s == 200 and rows == [], f"got {rows}")
        s, _ = j("GET", f"/api/support/tickets/{tid}", user_headers(USER_B))
        check("other-user-get-404", s == 404, f"got {s}")
        s, got = j("GET", f"/api/support/tickets/{tid}", user_headers(USER_A))
        check("own-get-200", s == 200 and got["id"] == tid)
        s, _ = j("POST", f"/api/support/tickets/{tid}/replies",
                 {"X-User-Email": USER_B, "Content-Type": "application/x-www-form-urlencoded"},
                 urllib.parse.urlencode({"message": "hijack"}).encode())
        check("other-user-reply-404", s == 404, f"got {s}")

        # ---- download before solving -------------------------------
        s, raw = http("GET", f"/api/support/tickets/{tid}/attachments/{att_id}",
                      user_headers(USER_A))
        check("download-own-200", s == 200 and raw == PNG_BYTES, f"got {s}")
        s, _ = http("GET", f"/api/support/tickets/{tid}/attachments/{att_id}",
                    user_headers(USER_B))
        check("download-other-404", s == 404, f"got {s}")

        # ---- user reply with a video -------------------------------
        s, t1 = post_reply(USER_A, tid, {"message": "Here is a screen recording of the problem."},
                           [("files", "rec.mp4", "video/mp4", MP4_BYTES)])
        check("user-reply-200", s == 200, f"got {s}: {t1}")
        check("user-reply-appended", len(t1["messages"]) == 2
              and t1["messages"][1]["author"] == "user")
        vid = t1["messages"][1]["attachments"][0]
        check("video-attachment-recorded", vid["kind"] == "video" and vid["filename"] == "rec.mp4")
        s, _ = j("GET", "/api/support/tickets", user_headers(USER_A))
        check("reply-keeps-one-ticket", len(_) == 1)

        # ---- admin: list, reply, reopen ----------------------------
        s, rows = j("GET", "/api/admin/support/tickets", {"Cookie": cookie})
        check("admin-list-all", s == 200 and len(rows) == 1 and rows[0]["id"] == tid)
        s, rows = j("GET", "/api/admin/support/tickets?status=open", {"Cookie": cookie})
        check("admin-filter-open", s == 200 and len(rows) == 1)
        s, rows = j("GET", "/api/admin/support/tickets?status=resolved", {"Cookie": cookie})
        check("admin-filter-resolved-empty", s == 200 and rows == [])
        s, _ = j("GET", "/api/admin/support/tickets?status=bogus", {"Cookie": cookie})
        check("admin-filter-bad-422", s == 422, f"got {s}")

        s, t1 = admin_post_reply(cookie, tid, {"message": "We are looking into the sound issue."})
        check("admin-reply-200", s == 200, f"got {s}: {t1}")
        check("admin-reply-appended", len(t1["messages"]) == 3
              and t1["messages"][2]["author"] == "admin")

        # ---- admin resolve -> auto-delete from disk ----------------
        s, t1 = j("PATCH", f"/api/admin/support/tickets/{tid}",
                  {"Cookie": cookie, "Content-Type": "application/json"},
                  json.dumps({"status": "resolved"}).encode())
        check("admin-resolve-200", s == 200 and t1["status"] == "resolved", f"got {s}: {t1}")
        check("resolve-marks-deleted", t1.get("attachments_deleted") is True)
        check("resolve-rows-deleted",
              all(a["deleted"] for m in t1["messages"] for a in m["attachments"]))
        files_left = list((tmp_api / "ticket_attachments" / tid).glob("*")) \
            if (tmp_api / "ticket_attachments" / tid).exists() else []
        check("files-gone-from-disk", files_left == [], str(files_left))
        s, _ = http("GET", f"/api/support/tickets/{tid}/attachments/{att_id}",
                    user_headers(USER_A))
        check("download-after-resolve-404", s == 404, f"got {s}")
        s, b = post_reply(USER_A, tid, {"message": "Still broken."})
        check("user-reply-on-resolved-409", s == 409, f"got {s}: {b}")

        # ---- admin reply reopens (attachments stay deleted) --------
        s, t1 = admin_post_reply(cookie, tid, {"message": "Reopening to double-check the fix."})
        check("admin-reply-reopens", s == 200 and t1["status"] == "in_progress",
              f"got {s}: {t1}")
        check("reopen-keeps-deleted",
              all(a["deleted"] for m in t1["messages"] for a in m["attachments"]))

        # ---- user close deletes files too --------------------------
        s, t2 = post_ticket(USER_A, {
            "category": "billing", "subject": "Charged twice",
            "message": "My card was charged twice for the Creator plan this month."},
            [("files", "bill.png", "image/png", PNG_BYTES)])
        check("second-ticket-201", s == 201, f"got {s}")
        tid2 = t2["id"]
        s, t2 = j("POST", f"/api/support/tickets/{tid2}/close", user_headers(USER_A))
        check("user-close-200", s == 200 and t2["status"] == "closed", f"got {s}: {t2}")
        check("close-marks-deleted", t2.get("attachments_deleted") is True)
        files_left = list((tmp_api / "ticket_attachments" / tid2).glob("*")) \
            if (tmp_api / "ticket_attachments" / tid2).exists() else []
        check("close-files-gone", files_left == [], str(files_left))
        s, _ = j("POST", f"/api/support/tickets/{tid2}/close", user_headers(USER_B))
        check("other-user-close-404", s == 404, f"got {s}")

        # ---- admin settings caps -----------------------------------
        s, caps = j("GET", "/api/admin/support/settings", {"Cookie": cookie})
        check("settings-defaults",
              s == 200 and caps["max_image_bytes"] == 10 * 1024 * 1024
              and caps["max_video_bytes"] == 100 * 1024 * 1024
              and caps["max_files_per_upload"] == 5 and caps["max_files_per_ticket"] == 10,
              f"got {s}: {caps}")
        s, caps = j("PATCH", "/api/admin/support/settings",
                    {"Cookie": cookie, "Content-Type": "application/json"},
                    json.dumps({"max_image_bytes": 1024, "max_video_bytes": 1024}).encode())
        check("settings-patch-200", s == 200 and caps["max_image_bytes"] == 1024, f"got {s}: {caps}")
        s, b = post_ticket(USER_A, {
            "category": "other", "subject": "Tiny cap test",
            "message": "This upload should be rejected by the tiny test cap."},
            [("files", "big.png", "image/png", PNG_BYTES * 40)])
        check("over-cap-422", s == 422, f"got {s}: {b}")
        s, b = j("PATCH", "/api/admin/support/settings",
                 {"Cookie": cookie, "Content-Type": "application/json"},
                 json.dumps({"max_image_bytes": 1}).encode())
        check("bad-cap-422", s == 422, f"got {s}: {b}")
        s, caps = j("PATCH", "/api/admin/support/settings",
                    {"Cookie": cookie, "Content-Type": "application/json"},
                    json.dumps({"max_image_bytes": 10 * 1024 * 1024,
                                "max_video_bytes": 100 * 1024 * 1024}).encode())
        check("settings-restored", s == 200 and caps["max_image_bytes"] == 10 * 1024 * 1024)

        # ---- notifications (stored data, not just responses) --------
        notifs = json.loads((tmp_api / "notifications.json").read_text())["notifications"]
        mine = [n["title"] for n in notifs
                if n.get("audience") == USER_A and n.get("type") == "support"]
        check("notify-created", "Support ticket created" in mine, str(mine))
        check("notify-replied", "Reply on your support ticket" in mine, str(mine))
        check("notify-resolved", "Your support ticket is resolved" in mine, str(mine))
        adm = [n["title"] for n in notifs
               if n.get("audience") == "admin" and n.get("type") == "support"]
        check("notify-admin-new", any("New support ticket" in t for t in adm), str(adm))

        # ---- Business contact --------------------------------------
        s, b = j("POST", "/api/support/business-contact",
                 {**user_headers(USER_A), "Content-Type": "application/json"},
                 json.dumps({"name": "Alice", "company": "Acme", "team_size": 5,
                             "contact_email": "alice-biz@example.com",
                             "message": "We want Business plan details please."}).encode())
        check("business-nonbusiness-403", s == 403, f"got {s}: {b}")
        s, b = j("POST", f"/api/admin/users/{USER_C}/plan",
                 {"Cookie": cookie, "Content-Type": "application/json"},
                 json.dumps({"plan_slug": "enterprise"}).encode())
        check("set-business-plan", s == 200, f"got {s}: {b}")
        s, bc = j("POST", "/api/support/business-contact",
                  {**user_headers(USER_C), "Content-Type": "application/json"},
                  json.dumps({"name": "Carol", "company": "Globex", "team_size": 42,
                              "contact_email": "carol-biz@example.com",
                              "message": "We need custom limits for our team please."}).encode())
        check("business-create-201", s == 201, f"got {s}: {bc}")
        bc_id = bc["id"]
        check("business-status-new", bc.get("status") == "new")
        s, rows = j("GET", "/api/support/business-contact", user_headers(USER_C))
        check("business-list-own", s == 200 and len(rows) == 1 and rows[0]["id"] == bc_id)
        s, rows = j("GET", "/api/support/business-contact", user_headers(USER_A))
        check("business-list-other-empty", s == 200 and rows == [])
        s, rows = j("GET", "/api/admin/support/tickets", {"Cookie": cookie})
        check("business-not-in-tickets",
              all(r["id"] != bc_id for r in rows) and len(rows) == 2, f"got {len(rows)}")
        s, rows = j("GET", "/api/admin/support/business-contacts", {"Cookie": cookie})
        check("business-admin-list", s == 200 and len(rows) == 1 and rows[0]["id"] == bc_id)
        s, bc = j("PATCH", f"/api/admin/support/business-contacts/{bc_id}",
                  {"Cookie": cookie})
        check("business-mark-replied", s == 200 and bc["status"] == "replied", f"got {s}: {bc}")
        s, _ = j("PATCH", "/api/admin/support/business-contacts/nope",
                 {"Cookie": cookie})
        check("business-mark-unknown-404", s == 404, f"got {s}")
        s, b = j("POST", "/api/support/business-contact",
                 {**user_headers(USER_C), "Content-Type": "application/json"},
                 json.dumps({"name": "Carol", "company": "Globex", "team_size": 42,
                             "contact_email": "not-an-email",
                             "message": "Bad email should be rejected here."}).encode())
        check("business-bad-email-422", s == 422, f"got {s}: {b}")

        # ---- public contact still works ----------------------------
        s, sub = j("POST", "/api/contact", {"Content-Type": "application/json"},
                   json.dumps({"name": "Visitor", "email": "visitor@example.com",
                               "company": "V Ltd", "plan_interest": "Business",
                               "message": "Tell me about the Business plan please."}).encode())
        check("public-contact-201", s == 201, f"got {s}: {sub}")

        # ---- support rate rule (10/hour/IP) ------------------------
        s, _ = j("POST", "/api/admin/rate-limits/reset", {"Cookie": cookie})
        check("rate-reset", s == 200, f"got {s}")
        ok = 0
        for i in range(10):
            s, _ = post_ticket(USER_A, {
                "category": "other", "subject": f"Rate probe {i}",
                "message": "Rate-limit probe ticket, please ignore this one."})
            if s == 201:
                ok += 1
        check("rate-10-allowed", ok == 10, f"got {ok}")
        s, b = post_ticket(USER_A, {
            "category": "other", "subject": "Rate probe 11",
            "message": "This eleventh ticket should be rate limited."})
        check("rate-11th-429", s == 429, f"got {s}: {b}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\nSupport ticket tests: {CHECKS} checks, {len(FAILURES)} failed")
    if FAILURES:
        print("FAILED:", ", ".join(FAILURES))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
