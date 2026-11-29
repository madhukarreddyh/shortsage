"""Caption font status display: GET /api/captions/font-status.

Own uvicorn on :8167 with SHORTSAGE_*_DATA_DIR pointed at a temp dir
— nothing here touches the live backend/data/ files or the live dev
servers. Run: python3 tests/test_caption_font_status.py (from backend/)

Covers the read-only endpoint the project page's caption font status
display is driven by (point 2):
- one language per status case: native (en, am — the 2026-11-26
  registry font), script fallback (fa, sv), unsupported (ps, ku, sd
  with no sample text — the deterministic language-table answer);
- the response shape: exactly code/name/status/font_family/message,
  no internal font file paths leak;
- the endpoint agrees with resolve_caption_font() for every one of
  Scribe's 100 languages, and the status is always one of the three
  known values;
- blank code is a 422, unknown code is "unsupported" with a plain
  reason, never a 500;
- a language that gains a font later is answered from the resolver,
  not from a frontend list (ps stays unsupported today; the display
  must flip to native on its own if it is ever registered).
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8167
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "TestFontStatus1!"

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"  FAIL {name} :: {detail[:400]}")


def reset_limits():
    code, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    return code == 200


def admin_login():
    """Log in as the test admin and carry the session cookie in
    ADMIN (Cookie header). The credential is created in-process
    before the server starts; the password is test-only."""
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            cookie = resp.headers.get("Set-Cookie") or ""
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


def req(method, path, body=None, headers=None):
    r = urllib.request.Request(BASE + path, method=method)
    if body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"raw": e.read().decode(errors="replace")[:300]}
    except Exception as e:
        return 0, {"error": str(e)}


def kill_stale_server(port):
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return
    for line in out.splitlines():
        if f":{port} " in line or f":{port}\t" in line:
            for p in line.split():
                if p.startswith("pid="):
                    subprocess.run(["kill", p.split("=", 1)[1].strip(",")],
                                   capture_output=True, timeout=10)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-font-status-"))
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = "test123"
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    for var in ("CREDITS", "SUBSCRIPTIONS", "FLAGS", "VERSIONS", "PAYMENTS",
                "CONNECTIONS", "YOUTUBE", "TIKTOK", "ADMIN_AUDIT", "ADMIN",
                "WATERMARK", "RATIOS", "CAPTIONS", "EMAIL", "RATE_LIMITS",
                "MAINTENANCE", "REFERRALS", "DEVICES",
                "AUTH_METHODS", "RECOVERY_PIN", "COUNTRY", "TURNSTILE",
                "AI_PROVIDERS", "CUSTOM_AI", "BETA", "PAGES", "SOCIAL",
                "NOTIFICATIONS", "ANTICHEAT", "TOPUPS"):
        env[f"SHORTSAGE_{var}_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    os.environ.update({k: v for k, v in env.items()
                       if k.startswith("SHORTSAGE_") or k == "ADMIN_TOKEN"})

    from app import admin_auth as aa
    from app import captions as captions_mod

    aa.set_admin_credential(ADMIN_EMAIL, ADMIN_PASSWORD)

    kill_stale_server(PORT)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            code, _ = req("GET", "/api/health")
            if code == 200:
                break
            time.sleep(1)
        else:
            check("server-up", False, "uvicorn did not become healthy")
            return 1

        # Admin session for rate-limit resets: the 100-code sweep
        # fires more requests than the 60/min per-identity limit, so
        # reset right before it and every 25 codes (the reset itself
        # is one request, and the case checks above already spent 11).
        check("admin-login", admin_login())
        check("reset-limits", reset_limits())

        def status_for(code):
            return req("GET", f"/api/captions/font-status?code={code}")

        print("== one language per status case ==")
        code, en = status_for("en")
        check("native-en", code == 200 and en.get("status") == "native"
              and en.get("message") == "" and en.get("font_family"),
              json.dumps(en)[:200])
        code, am = status_for("am")
        check("native-am-registry-font", code == 200 and am.get("status") == "native"
              and "Ethiopic" in (am.get("font_family") or ""),
              json.dumps(am)[:200])
        code, he = status_for("he")
        check("native-he-registry-font", code == 200 and he.get("status") == "native",
              json.dumps(he)[:200])
        code, fa = status_for("fa")
        check("script-fa", code == 200 and fa.get("status") == "script"
              and "Almarai" in (fa.get("message") or ""),
              json.dumps(fa)[:200])
        code, sv = status_for("sv")
        check("script-sv", code == 200 and sv.get("status") == "script"
              and sv.get("message"), json.dumps(sv)[:200])
        code, ps = status_for("ps")
        check("unsupported-ps", code == 200 and ps.get("status") == "unsupported"
              and "missing letters" in (ps.get("message") or "")
              and "without" in (ps.get("message") or "")
              and "burned-in captions" in (ps.get("message") or ""),
              json.dumps(ps)[:300])
        code, ku = status_for("ku")
        check("unsupported-ku-no-text", code == 200 and ku.get("status") == "unsupported"
              and "missing letters" in (ku.get("message") or ""),
              json.dumps(ku)[:300])
        code, sd = status_for("sd")
        check("unsupported-sd-no-text", code == 200 and sd.get("status") == "unsupported"
              and "missing letters" in (sd.get("message") or ""),
              json.dumps(sd)[:300])

        print("== shape and error handling ==")
        check("shape-exact-keys", set(en.keys()) == {"code", "name", "status", "font_family", "message"},
              f"keys={sorted(en.keys())}")
        check("shape-no-file-path", "font_file" not in en and ".ttf" not in json.dumps(en),
              json.dumps(en)[:200])
        code, blank = req("GET", "/api/captions/font-status?code=%20")
        check("blank-code-422", code == 422, f"code={code} body={json.dumps(blank)[:150]}")
        code, missing = req("GET", "/api/captions/font-status")
        check("missing-code-422", code == 422, f"code={code}")
        code, xx = status_for("xx")
        check("unknown-code-unsupported", code == 200 and xx.get("status") == "unsupported"
              and "Unknown caption language" in (xx.get("message") or ""),
              json.dumps(xx)[:200])

        print("== endpoint agrees with the resolver for all 100 ==")
        scribe = captions_mod.SCRIBE_LANGUAGES
        check("scribe-roster-100", len(scribe) == 100, f"len={len(scribe)}")
        reset_limits()  # fresh window for the sweep itself
        mismatches = []
        bad_status = []
        counts = {"native": 0, "script": 0, "unsupported": 0}
        by_status = {}
        for n, lang_code in enumerate(sorted(scribe)):
            if n in (25, 50, 75):
                reset_limits()
            code, got = status_for(lang_code)
            want = captions_mod.resolve_caption_font(lang_code)
            if code != 200 or got.get("status") != want["status"]:
                mismatches.append(lang_code)
            st = got.get("status")
            if st not in ("native", "script", "unsupported"):
                bad_status.append(lang_code)
            else:
                counts[st] += 1
                by_status[lang_code] = st
        check("endpoint-matches-resolver-100", not mismatches,
              f"mismatched={mismatches[:10]}")
        check("status-always-known-value", not bad_status,
              f"bad={bad_status[:10]}")
        print(f"  INFO scribe-100 partition: {counts}")
        check("partition-has-all-three-cases",
              counts["native"] > 0 and counts["script"] > 0 and counts["unsupported"] > 0,
              json.dumps(counts))
        check("unsupported-today-is-ps-ku-sd",
              sorted(c for c, s in by_status.items() if s == "unsupported") == ["ku", "ps", "sd"],
              json.dumps(counts))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    print(f"\n{passed} passed, {failed} failed")
    if failures:
        print("failures:", failures)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
