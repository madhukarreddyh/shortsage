"""Security + maintenance tests for ShortSage (stdlib only — run with the backend venv).

Starts a fresh uvicorn on port 8124 with ADMIN_TOKEN=test123, then checks:
  * security headers on success AND error responses (HSTS only on HTTPS);
  * classic SQL-injection payloads against the live API -> 400/422/404,
    never a 500 or an SQL error (payloads are plain invalid input);
  * the security.py validators directly (allowlists, SQLi detector,
    upload validation, parameterized-query rule);
  * oversized JSON bodies -> 413;
  * the global per-IP burst net (300/min) -> 429 + Retry-After;
  * maintenance mode: public routes 503, health + status + admin keep
    working, admin token bypasses, begin/end-update cycle, and the
    30-minute safety timeout auto-disables a crashed update.

Distinct X-Forwarded-For IPs isolate each section (the limiter reads
CF-Connecting-IP, then X-Forwarded-For, then the socket address).
The saved maintenance.json is left disabled at the end — the test
never leaves the app in maintenance.

Run:  backend/.venv/bin/python backend/tests/test_security.py
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # backend/
sys.path.insert(0, str(ROOT))
# The test server port is picked at runtime (8124 first, then spares):
# parallel agents run their own suites, and a busy port means our
# spawn dies on bind — the test must then NEVER talk to the stranger
# server on that port (its buckets/admin token are someone else's).
# Identity is proven by an admin GET with our per-run token.
BASE = ["http://127.0.0.1:8124"]
ADMIN = {"X-Admin-Token": "test-sec"}

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def req(method: str, path: str, body: dict | None = None, headers: dict | None = None, raw: bytes | None = None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    h.setdefault("X-User-Email", "test@shortsage.dev")
    r = urllib.request.Request(BASE[0] + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode()


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def admin_reset(ip: str = "203.0.113.254") -> None:
    status, _, _ = req("POST", "/api/admin/rate-limits/reset", headers={**ADMIN, "X-Forwarded-For": ip})
    assert status == 200, f"admin reset failed: {status}"


# Emergency state is reset for the run and restored afterwards (same
# pattern as the other suites). TWO auto-lockdown triggers are OFF
# for this run only, because the suite deliberately fires them:
#   * sqli_burst — section 2 sends 7 SQLi payloads from one IP
#     (threshold is 3/min), which would lock the app down and 503
#     every later mutating check;
#   * new_admin_ip — admin calls here use several XFF IPs (.254 for
#     resets, .100 for maintenance), so the second IP would look
#     "new" and lock down too.
# Both triggers are covered properly by test_followup.py section E
# (real lockdown engage + unlock + resume); disabling them here is
# test isolation, not a product change.
_EMERGENCY_SNAPS: dict[str, str | None] = {}


def _reset_emergency_state() -> None:
    for name in ("emergency.json", "security_events.json"):
        p = ROOT / "data" / name
        _EMERGENCY_SNAPS[name] = p.read_text(encoding="utf-8") if p.exists() else None
    seed = {
        "lockdown": False, "reason": None, "triggered_by": None, "triggered_at": None,
        "auto_lockdown": {"admin_login_burst": True, "sqli_burst": False,
                          "auth_failures": True, "mass_delete": True,
                          "new_admin_ip": False},
        "known_admin_ips": [],
    }
    (ROOT / "data" / "emergency.json").write_text(json.dumps(seed, indent=2), encoding="utf-8")
    (ROOT / "data" / "security_events.json").write_text(json.dumps({"events": []}),
                                                        encoding="utf-8")


def _restore_emergency_state() -> None:
    for name, content in _EMERGENCY_SNAPS.items():
        p = ROOT / "data" / name
        if content is None:
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        else:
            p.write_text(content, encoding="utf-8")


def main() -> int:
    _reset_emergency_state()
    # Per-run admin token + port hunt: if 8124 is busy (another agent's
    # suite), our spawn dies on bind and we MUST NOT test against the
    # stranger server — identity is proven by an admin GET with our token.
    token = f"test-sec-{os.getpid()}"
    ADMIN["X-Admin-Token"] = token
    env = dict(os.environ, ADMIN_TOKEN=token, PYTHONUNBUFFERED="1",
               SUPABASE_URL="", SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    proc = None
    for port in (8124, 18224, 18225, 18226, 18227):
        BASE[0] = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen(
            [str(ROOT / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
             "--port", str(port), "--log-level", "warning"],
            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        ok = False
        for _ in range(40):
            if proc.poll() is not None:
                break  # died on bind (port busy) — try the next port
            try:
                status, _, _ = req("GET", "/api/health")
                if status == 200:
                    a_status, _, _ = req("GET", "/api/admin/rate-limits", headers=ADMIN)
                    if a_status == 200:
                        ok = True
                        break
            except Exception:
                pass
            time.sleep(0.5)
        if ok:
            print(f"(test server on :{port}, admin token is per-run)")
            break
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            pass
        proc = None
    if proc is None:
        print("FAIL: could not start our own test server (all ports busy)")
        _restore_emergency_state()
        return 1
    try:

        # --- 1. Security headers -------------------------------------------
        print("== security headers ==")
        ip_h = "203.0.113.10"
        status, headers, _ = req("GET", "/api/health", headers={"X-Forwarded-For": ip_h})
        check("health 200", status == 200, str(status))
        check("nosniff header", headers.get("x-content-type-options") == "nosniff", headers.get("x-content-type-options", ""))
        check("frame DENY header", headers.get("x-frame-options") == "DENY", headers.get("x-frame-options", ""))
        check("referrer-policy header", "referrer-policy" in headers, "")
        check("CSP header", "content-security-policy" in headers and "frame-ancestors 'none'" in headers.get("content-security-policy", ""), headers.get("content-security-policy", "")[:60])
        check("no HSTS on plain http", "strict-transport-security" not in headers, "HSTS must only be sent over HTTPS")
        status, headers, _ = req("GET", "/api/plans/nope-plan", headers={"X-Forwarded-For": ip_h})
        check("404 still carries security headers", status == 404 and headers.get("x-content-type-options") == "nosniff", str(status))
        status, headers, _ = req("GET", "/api/health", headers={"X-Forwarded-For": ip_h, "X-Forwarded-Proto": "https"})
        check("HSTS present on https", headers.get("strict-transport-security", "").startswith("max-age=31536000"), headers.get("strict-transport-security", ""))

        # --- 2. SQL injection payloads on the live API ---------------------
        print("== SQL injection payloads (live API) ==")
        ip_s = "203.0.113.11"
        payloads = [
            ("GET", "/api/plans/%27%20OR%20%271%27%3D%271", None),
            ("GET", "/api/plans/1%20UNION%20SELECT%20password%20FROM%20users--", None),
            ("GET", "/api/plans/DROP%20TABLE%20users", None),
            ("POST", "/api/clips/validate", {"plan_slug": "' OR '1'='1", "requested_clips": 5}),
            ("POST", "/api/clips/abc/ratio", {"ratio": "9:16' UNION SELECT * --", "plan_slug": "starter"}),
            ("POST", "/api/auth/register", {"email": "' OR '1'='1", "password": "ShortSage@7391", "name": "x"}),
            ("POST", "/api/auth/login", {"email": "admin'--", "password": "ShortSage@7391"}),
        ]
        for method, path, body in payloads:
            status, _, text = req(method, path, body=body, headers={"X-Forwarded-For": ip_s})
            check(f"{method} {path[:45]} -> not executed", status in (400, 401, 422, 404) and status != 500,
                  f"got {status}: {text[:120]}")
            check(f"{method} {path[:45]} -> no SQL error leaked",
                  "sql" not in text.lower() or "unknown plan" in text.lower() or "invalid" in text.lower(),
                  text[:120])
        status, _, _ = req("GET", "/api/plans/definitely-not-a-plan", headers={"X-Forwarded-For": ip_s})
        check("normal unknown plan still 404", status == 404, str(status))

        # --- 3. Validators, directly ----------------------------------------
        print("== security.py validators (direct) ==")
        from app.security import (
            looks_like_sql_injection,
            parameterized_query,
            validate_code,
            validate_country_code,
            validate_language_code,
            validate_ratio_id,
            validate_upload_file,
        )
        for payload in ["' OR '1'='1", "1 UNION SELECT password FROM users", "x'; DROP TABLE users; --",
                        "' OR 1=1 --", "/* comment */ SELECT", "a'; DELETE FROM profiles; --"]:
            check(f"detector flags {payload[:28]!r}", looks_like_sql_injection(payload))
        for legit in ["My Summer Vlog", "Select the best moments", "How to drop a beat",
                      "Update: new clips!", "The Union of clips"]:
            check(f"detector leaves legit text alone: {legit!r}", not looks_like_sql_injection(legit))
        for bad in ["' OR '1'='1", "STARTER", "a/b", "x" * 65, "plan; DROP"]:
            try:
                validate_code(bad, "plan slug")
                check(f"allowlist rejects {bad[:20]!r}", False, "accepted")
            except ValueError:
                check(f"allowlist rejects {bad[:20]!r}", True)
        check("allowlist accepts starter", validate_code("starter", "plan slug") == "starter")
        check("allowlist accepts studio-pro", validate_code("studio-pro", "plan slug") == "studio-pro")
        check("language code fr-CA ok", validate_language_code("fr-CA") == "fr-CA")
        check("language code te ok", validate_language_code("te") == "te")
        try:
            validate_language_code("en' OR '1'='1")
            check("language allowlist rejects payload", False, "accepted")
        except ValueError:
            check("language allowlist rejects payload", True)
        check("ratio 9:16 ok", validate_ratio_id("9:16") == "9:16")
        try:
            validate_ratio_id("9:16' UNION SELECT")
            check("ratio allowlist rejects payload", False, "accepted")
        except ValueError:
            check("ratio allowlist rejects payload", True)
        check("country IN ok", validate_country_code("IN") == "IN")
        try:
            validate_country_code("in")
            check("country code must be uppercase", False, "accepted lowercase")
        except ValueError:
            check("country code must be uppercase", True)
        ok = validate_upload_file("clip.mp4", "video/mp4", 100 * 1024 * 1024, 500)
        check("upload mp4 100MB ok", ok["extension"] == "mp4")
        for name, mime, size, cap in [
            ("clip.mp4.exe", "video/mp4", 1000, 500),
            ("clip.exe", "application/x-msdownload", 1000, 500),
            ("clip.mp4", "image/png", 1000, 500),
            ("clip.mp4", "video/mp4", 600 * 1024 * 1024, 500),
            ("../clip.mp4", "video/mp4", 1000, 500),
            ("clip.mp4", "video/mp4", 0, 500),
            ("clip.avi", "video/x-msvideo", 1000, 500),
        ]:
            try:
                validate_upload_file(name, mime, size, cap)
                check(f"upload rejects {name} / {mime}", False, "accepted")
            except ValueError:
                check(f"upload rejects {name} / {mime}", True)
        check("parameterized query passes through",
              parameterized_query("SELECT * FROM plans WHERE slug = %s", ("starter",))[0].startswith("SELECT"))
        try:
            parameterized_query("SELECT * FROM plans WHERE slug = 'starter'", ("starter",))
            check("parameterized rule refuses quoted literal", False, "accepted interpolated SQL")
        except ValueError:
            check("parameterized rule refuses quoted literal", True)

        # --- 4. Oversized JSON body -> 413 ----------------------------------
        # The size cap is decided from the Content-Length header alone,
        # so the server answers before the body arrives. The test sends
        # headers first and reads the reply BEFORE sending any body —
        # if it streamed the 11 MB first, the server would close the
        # socket mid-upload (TCP RST) and the 413 would be unreadable.
        print("== request size ==")
        import http.client
        _port = int(BASE[0].rsplit(":", 1)[-1])
        conn = http.client.HTTPConnection("127.0.0.1", _port, timeout=15)
        big_len = 11 * 1024 * 1024
        conn.putrequest("POST", "/api/auth/password-strength")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(big_len))
        conn.putheader("X-Forwarded-For", "203.0.113.12")
        conn.endheaders()
        resp = conn.getresponse()
        resp.read()
        conn.close()
        check("11 MB JSON body -> 413", resp.status == 413, f"got {resp.status}")

        # --- 5. Global burst net: 300/min per IP ---------------------------
        print("== global burst net (300/min per IP) ==")
        ip_b = "203.0.113.99"
        admin_reset()
        ok_count = 0
        blocked_at = None
        for i in range(301):
            status, headers, _ = req("GET", "/api/plans",
                                     headers={"X-Forwarded-For": ip_b, "X-User-Email": f"burst{i}@example.com"})
            if status == 200:
                ok_count += 1
            elif status == 429 and blocked_at is None:
                blocked_at = i + 1
        check("first 300 burst requests pass", ok_count == 300, f"ok={ok_count}")
        check("301st burst request -> 429", blocked_at == 301, f"blocked_at={blocked_at}")
        status, headers, _ = req("GET", "/api/plans",
                                 headers={"X-Forwarded-For": ip_b, "X-User-Email": "burst301@example.com"})
        check("burst 429 carries Retry-After", status == 429 and headers.get("retry-after", "").isdigit(),
              f"status={status} retry-after={headers.get('retry-after')}")
        admin_reset()
        status, _, _ = req("GET", "/api/plans", headers={"X-Forwarded-For": ip_b})
        check("admin reset clears the burst bucket", status == 200, str(status))

        # --- 6. Maintenance mode --------------------------------------------
        print("== maintenance mode ==")
        ip_m = "203.0.113.100"
        status, _, text = req("GET", "/api/maintenance/status", headers={"X-Forwarded-For": ip_m})
        check("status public, starts disabled", status == 200 and body_json(text).get("enabled") is False, text[:100])
        status, _, _ = req("GET", "/api/admin/maintenance", headers={"X-Forwarded-For": ip_m})
        check("admin maintenance GET without token -> 401", status == 401, str(status))
        status, _, _ = req("PATCH", "/api/admin/maintenance", {"enabled": True}, headers={"X-Forwarded-For": ip_m})
        check("admin maintenance PATCH without token -> 401", status == 401, str(status))
        status, _, text = req("PATCH", "/api/admin/maintenance",
                              {"enabled": True, "message": "Test maintenance — back soon."},
                              headers={**ADMIN, "X-Forwarded-For": ip_m})
        data = body_json(text)
        check("admin enables maintenance", status == 200 and data.get("enabled") is True, text[:150])
        check("safety timeout armed (~30 min)",
              data.get("auto_disable_at") is not None and 1700 < data["auto_disable_at"] - time.time() <= 1800,
              str(data.get("auto_disable_at")))
        status, headers, text = req("GET", "/api/plans", headers={"X-Forwarded-For": ip_m})
        check("public route -> 503 in maintenance", status == 503, str(status))
        check("503 carries Retry-After", headers.get("retry-after", "").isdigit(), headers.get("retry-after", ""))
        check("503 body carries the admin message", "Test maintenance" in text, text[:120])
        status, _, _ = req("GET", "/api/plans", headers={**ADMIN, "X-Forwarded-For": ip_m})
        check("admin token bypasses maintenance", status == 200, str(status))
        status, _, _ = req("GET", "/api/health", headers={"X-Forwarded-For": ip_m})
        check("health stays 200 in maintenance", status == 200, str(status))
        status, _, text = req("GET", "/api/maintenance/status", headers={"X-Forwarded-For": ip_m})
        check("status endpoint stays readable", status == 200 and body_json(text).get("enabled") is True, text[:100])
        status, _, _ = req("GET", "/api/admin/rate-limits", headers={**ADMIN, "X-Forwarded-For": ip_m})
        check("admin routes keep working", status == 200, str(status))
        status, _, text = req("POST", "/api/admin/maintenance/end-update", headers={**ADMIN, "X-Forwarded-For": ip_m})
        check("end-update disables maintenance", status == 200 and body_json(text).get("enabled") is False, text[:150])
        status, _, _ = req("GET", "/api/plans", headers={"X-Forwarded-For": ip_m})
        check("public route works again", status == 200, str(status))
        status, _, text = req("POST", "/api/admin/maintenance/begin-update", headers={**ADMIN, "X-Forwarded-For": ip_m})
        data = body_json(text)
        check("begin-update enables with update message",
              status == 200 and data.get("enabled") is True and "updated" in data.get("message", "").lower(), text[:150])
        status, _, text = req("POST", "/api/admin/maintenance/end-update", headers={**ADMIN, "X-Forwarded-For": ip_m})
        check("end-update after begin-update", status == 200 and body_json(text).get("enabled") is False, text[:150])
        # Safety timeout: 2-second deadline must auto-disable by itself.
        status, _, text = req("PATCH", "/api/admin/maintenance",
                              {"enabled": True, "auto_disable_after_seconds": 2},
                              headers={**ADMIN, "X-Forwarded-For": ip_m})
        check("short-deadline enable ok", status == 200 and body_json(text).get("enabled") is True, text[:150])
        time.sleep(3)
        status, _, text = req("GET", "/api/maintenance/status", headers={"X-Forwarded-For": ip_m})
        check("safety timeout auto-disables", status == 200 and body_json(text).get("enabled") is False, text[:150])
        status, _, _ = req("GET", "/api/plans", headers={"X-Forwarded-For": ip_m})
        check("app back to normal after auto-disable", status == 200, str(status))
        # Leave maintenance disabled, whatever happened above.
        req("PATCH", "/api/admin/maintenance", {"enabled": False}, headers={**ADMIN, "X-Forwarded-For": ip_m})
        admin_reset()

        # --- 6. Admin session tokens are NOT failed admin-token attempts --
        # Regression test for the emergency-middleware bug (2026-11-23):
        # the middleware used to count EVERY /api/admin/* request whose
        # X-Admin-Token was not the raw ADMIN_TOKEN — including the
        # signed session tokens the admin panel sends — so 10 normal
        # admin-panel calls in 60 s auto-locked the app on its own
        # admin. A valid session must never count; a burst with NEITHER
        # a valid session NOR the raw token must still lock down.
        print("== admin session vs failed admin-token attempts ==")
        ip_s, ip_w = "203.0.113.200", "203.0.113.201"
        admin_reset(ip_s)
        admin_reset(ip_w)
        # Mint a session token the same way POST /api/admin/login does
        # (HMAC-signed with the per-run ADMIN_TOKEN) — no password is
        # involved; the token is only usable against this test server.
        os.environ["ADMIN_TOKEN"] = ADMIN["X-Admin-Token"]
        from app import admin_auth as admin_auth_mod  # noqa: E402
        session = admin_auth_mod.create_admin_session("admin@shortsage.test")
        check("session token mints for the test", bool(session and session.get("token")),
              str(session)[:60] if session else "None")
        sess_headers = {"X-Admin-Token": session["token"], "X-Forwarded-For": ip_s} if session else {}
        ok_20 = True
        for _ in range(20):
            status, _, _ = req("GET", "/api/admin/rate-limits", headers=sess_headers)
            if status != 200:
                ok_20 = False
                break
        check("20 admin calls with a valid session -> all 200", ok_20, f"last status {status}")
        status, _, text = req("GET", "/api/emergency/status", headers={"X-Forwarded-For": ip_s})
        check("no lockdown after 20 session calls",
              status == 200 and body_json(text).get("lockdown") is False, text[:120])
        ok_401 = True
        for _ in range(10):
            status, _, _ = req("GET", "/api/admin/rate-limits",
                               headers={"X-Admin-Token": "wrong-token", "X-Forwarded-For": ip_w})
            if status != 401:
                ok_401 = False
                break
        check("10 wrong-token admin calls -> all 401", ok_401, f"last status {status}")
        status, _, text = req("GET", "/api/emergency/status", headers={"X-Forwarded-For": ip_w})
        check("wrong-token burst still engages lockdown",
              status == 200 and body_json(text).get("lockdown") is True, text[:120])
        status, _, text = req("POST", "/api/admin/emergency/unlock",
                              headers={**ADMIN, "X-Forwarded-For": ip_w})
        check("unlock after the burst works", status == 200, f"{status} {text[:120]}")
        status, _, text = req("GET", "/api/emergency/status", headers={"X-Forwarded-For": ip_w})
        check("lockdown off again after unlock",
              status == 200 and body_json(text).get("lockdown") is False, text[:120])
        admin_reset(ip_s)
        admin_reset(ip_w)

    finally:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=10)
            if FAILURES:
                print("\n--- server output (tail) ---")
                print("\n".join((out or "").splitlines()[-30:]))
        except subprocess.TimeoutExpired:
            proc.kill()
        _restore_emergency_state()

    print(f"\n{CHECKS} checks, {len(FAILURES)} failures")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(" -", f)
        return 1
    print("ALL SECURITY + MAINTENANCE CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
