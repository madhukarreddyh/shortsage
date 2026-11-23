"""ShortSage sign-in gate tests — without sign-in you can only explore.

Gated (401 without identity, 200 with the test identity): projects,
analysis, clips, downloads, job progress, validate, ratios, captions,
jobs list, user country, referrals, devices. Public (200 without
identity): plans, social links, health. The SSE stream stays open by
design (EventSource cannot send a header; a job id is a capability).
"""

import json
import os
import subprocess
import sys
import time
import urllib.request
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PORT = 8145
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
    if data:
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, str(e).encode()


def main():
    global passed, failed
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = "test123"
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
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
        while time.time() < deadline:
            code, _ = req("GET", "/api/health")
            if code == 200:
                break
            time.sleep(1)
        H = {"X-User-Email": "gate@test.com"}
        gated = [
            ("GET", "/api/projects", None),
            ("POST", "/api/projects", {"name": "x", "plan_slug": "starter"}),
            ("GET", "/api/projects/abc", None),
            ("GET", "/api/projects/abc/analysis", None),
            ("GET", "/api/projects/abc/clips", None),
            ("GET", "/api/clips/abc/download", None),
            ("GET", "/api/clips/abc/srt", None),
            ("GET", "/api/projects/abc/download-all", None),
            ("GET", "/api/projects/abc/combined", None),
            ("GET", "/api/jobs/abc/progress", None),
            ("GET", "/api/jobs", None),
            ("POST", "/api/clips/validate", {"plan_slug": "starter", "requested_clips": 1}),
            ("GET", "/api/clips/abc/ratio", None),
            ("GET", "/api/clips/abc/captions", None),
            ("GET", "/api/user/country", None),
            ("GET", "/api/referrals/me", None),
            ("GET", "/api/devices/me", None),
            ("POST", "/api/projects/abc/analyze", None),
            ("POST", "/api/clips/abc/trim", {"start": 0, "end": 10}),
            ("POST", "/api/projects/abc/combine", {"clip_ids": ["a", "b"]}),
        ]
        for method, path, body in gated:
            code, _ = req(method, path, body)
            check(f"gate-{method}-{path}-401", code == 401, f"got {code}")
        # Render checks the project first (404 for an unknown id) and
        # the identity inside trigger_render — so exercise it on a
        # REAL project created with the test identity.
        code, raw = req("POST", "/api/projects", {"name": "gate", "plan_slug": "starter"}, H)
        pid = ""
        try:
            pid = json.loads(raw).get("id", "")
        except Exception:
            pid = ""
        check("gate-setup-project-created", code == 201 and bool(pid), f"{code} {raw[:120]}")
        code, _ = req("POST", f"/api/projects/{pid}/render", {})
        check("gate-render-real-project-401", code == 401, f"got {code}")
        code, _ = req("POST", f"/api/projects/{pid}/render", {}, H)
        check("gate-render-real-project-not-401", code != 401, f"got {code}")
        for method, path, body in gated:
            code, _ = req(method, path, body, H)
            check(f"gate-{method}-{path}-not-401", code != 401, f"got {code}")
        public = [
            ("GET", "/api/health"),
            ("GET", "/api/plans"),
            ("GET", "/api/social-links"),
            ("GET", "/api/ratios"),
            ("GET", "/api/captions/languages"),
            ("GET", "/api/geo/country"),
            ("GET", "/api/watermark/settings"),
            ("GET", "/api/publish/youtube/status"),
            ("GET", "/api/publish/instagram/accounts"),
            ("GET", "/api/publish/facebook/status"),
        ]
        for method, path in public:
            code, _ = req(method, path)
            check(f"public-{method}-{path}-200", code == 200, f"got {code}")
        # SSE stream: unknown job is 404, never 401 (open by design).
        code, _ = req("GET", "/api/jobs/nope/stream")
        check("stream-unknown-404-not-401", code == 404, f"got {code}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    print(f"\nAuth gate tests: {passed} passed, {failed} failed")
    if failures:
        print("Failed:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
