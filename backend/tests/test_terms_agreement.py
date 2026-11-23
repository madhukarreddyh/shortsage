"""ShortSage terms agreement tests — registration is refused without
the "I agree to the Terms and Privacy Policy" tick, and the agreement
is recorded server-side when registration succeeds."""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PORT = 8143
BASE = f"http://127.0.0.1:{PORT}"

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"FAIL {name} — {detail}")


def req(method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", "test@shortsage.dev")
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def main():
    global passed, failed
    print("== unit: agreement record ==")
    from app import terms_agreement as ta_mod
    from pathlib import Path as _Path
    with tempfile.TemporaryDirectory() as td:
        ta_mod.AGREEMENTS_FILE = _Path(td) / "terms_agreements.json"
        check("record-has-agreed-false-first", ta_mod.has_agreed("nobody@test.com") is False)
        rec = ta_mod.record_agreement("Agree@Test.com")
        check("record-lowercases-email", rec["email"] == "agree@test.com", str(rec))
        check("record-version", rec["terms_version"] == ta_mod.TERMS_VERSION, str(rec))
        check("record-has-agreed-true", ta_mod.has_agreed("agree@test.com") is True)
        check("record-persisted",
              json.load(open(ta_mod.AGREEMENTS_FILE)).get("agree@test.com", {}).get("terms_version") == ta_mod.TERMS_VERSION)

    print("== api: fresh server on :8143 ==")
    with tempfile.TemporaryDirectory() as td:
        env = dict(os.environ)
        env["ADMIN_TOKEN"] = "test123"
        env["SUPABASE_URL"] = ""
        env["SUPABASE_ANON_KEY"] = ""
        env["SUPABASE_SERVICE_KEY"] = ""
        env["SHORTSAGE_TERMS_DATA_DIR"] = td
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(PORT)],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.time() + 60
            up = False
            while time.time() < deadline:
                code, _ = req("GET", "/api/health")
                if code == 200:
                    up = True
                    break
                time.sleep(1)
            check("api-health", up)
            hdr = {"X-Forwarded-For": "10.9.9.1"}
            # No tick -> 422 naming the agreement, before any other check.
            code, body = req("POST", "/api/auth/register",
                             {"name": "No Tick", "email": "notick@test.com",
                              "password": "Strong!90417", "pin": "4826"},
                             hdr)
            check("register-no-tick-422",
                  code == 422 and "agree" in str(body.get("detail", "")).lower(),
                  f"{code} {body}")
            # Tick + weak password -> 422 naming the password rule
            # (the agreement check must not mask password validation).
            code, body = req("POST", "/api/auth/register",
                             {"name": "Weak", "email": "weak@test.com",
                              "password": "weak", "pin": "4826", "agreed_to_terms": True},
                             {"X-Forwarded-For": "10.9.9.2"})
            check("register-tick-weak-password-422",
                  code == 422 and "agree" not in str(body.get("detail", "")).lower(),
                  f"{code} {body}")
            # Tick + valid data -> passes local checks, reaches the
            # Supabase gate (501 here, keys blanked) — i.e. no 422.
            code, body = req("POST", "/api/auth/register",
                             {"name": "Good", "email": "good@test.com",
                              "password": "Strong!90417", "pin": "4826", "agreed_to_terms": True},
                             {"X-Forwarded-For": "10.9.9.3"})
            check("register-tick-valid-passes-local", code == 501, f"{code} {body}")
            # No agreement was recorded for the refused attempts.
            check("no-agreement-recorded-on-refusal",
                  not os.path.exists(os.path.join(td, "terms_agreements.json")))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()

    print(f"\nTerms agreement tests: {passed} passed, {failed} failed")
    if failures:
        print("Failed:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
