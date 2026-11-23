"""Redis-backed rate-limit tests for ShortSage (run with the backend venv).

Boots a fresh uvicorn on port 8160 with ADMIN_TOKEN=test123 and
Supabase blanked, then proves the limiter enforces the SAME rules /
limits / headers / endpoints when its buckets live in Redis instead
of process memory — plus that it degrades honestly when Redis is
unreachable (a second server on port 8161 with REDIS_URL pointed at
a dead port: limits still enforced, no crash).

Which Redis? If a real redis-server binary was built into
~/workspace/.tmp/redis-build/redis-stable/src/redis-server (Phase 7A
workstream 1), the suite starts it on port 6390 and tests against
REAL Redis — including the restart-persistence check (counters
survive a backend restart). Otherwise it uses REDIS_URL=fakeredis://
(the in-process fake; test-only scheme supported by rate_limits.py)
and skips the restart check, saying so loudly in the output. Either
way the verdict line names the backend used — never claim real-Redis
verification you did not do.

Run:  backend/.venv/bin/python backend/tests/test_redis_rate_limits.py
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
BASE = "http://127.0.0.1:8160"
FALLBACK_BASE = "http://127.0.0.1:8161"
ADMIN = {"X-Admin-Token": "test123", "X-Forwarded-For": "203.0.113.254"}
STRONG_PASSWORD = "ShortSage@7391"  # passes the strong policy (no 123 run)
REDIS_BUILD = Path.home() / "workspace" / ".tmp" / "redis-build" / "redis-stable" / "src" / "redis-server"
REAL_REDIS_PORT = 6390

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def req(base: str, method: str, path: str, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    h.setdefault("X-User-Email", "test@shortsage.dev")
    r = urllib.request.Request(base + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode()


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def admin_reset(base: str = BASE, ip: str = "203.0.113.254") -> None:
    status, _, _ = req(base, "POST", "/api/admin/rate-limits/reset",
                       headers={**ADMIN, "X-Forwarded-For": ip})
    assert status == 200, f"admin reset failed on {base}: {status}"


_EMERGENCY_SEED = {
    "lockdown": False, "reason": None, "triggered_by": None, "triggered_at": None,
    "auto_lockdown": {"admin_login_burst": True, "sqli_burst": True, "auth_failures": True,
                      "mass_delete": True, "new_admin_ip": True},
    "known_admin_ips": [],
}


def _reset_emergency_state() -> dict:
    snaps: dict[str, str | None] = {}
    for name in ("emergency.json", "security_events.json"):
        p = ROOT / "data" / name
        snaps[name] = p.read_text(encoding="utf-8") if p.exists() else None
    (ROOT / "data" / "emergency.json").write_text(json.dumps(_EMERGENCY_SEED, indent=2),
                                                  encoding="utf-8")
    (ROOT / "data" / "security_events.json").write_text(json.dumps({"events": []}),
                                                        encoding="utf-8")
    return snaps


def _restore_emergency_state(snaps: dict[str, str | None]) -> None:
    for name, content in snaps.items():
        p = ROOT / "data" / name
        if content is None:
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        else:
            p.write_text(content, encoding="utf-8")


def start_server(port: int, redis_url: str) -> subprocess.Popen:
    env = dict(os.environ, ADMIN_TOKEN="test123", PYTHONUNBUFFERED="1",
               REDIS_URL=redis_url,
               SUPABASE_URL="", SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    proc = subprocess.Popen(
        [str(ROOT / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--port", str(port), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(60):
        try:
            status, _, _ = req(base, "GET", "/api/health")
            if status == 200:
                return proc
        except Exception:
            pass
        time.sleep(0.5)
    out = ""
    try:
        out = proc.stdout.read() if proc.stdout else ""  # type: ignore[union-attr]
    except Exception:
        pass
    proc.kill()
    raise RuntimeError(f"server on :{port} did not come up; output tail: {out[-2000:]}")


def stop_server(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def main() -> int:
    emergency_snaps = _reset_emergency_state()
    redis_proc: subprocess.Popen | None = None
    proc: subprocess.Popen | None = None
    fallback_proc: subprocess.Popen | None = None
    try:
        # --- Pick the Redis backend: real server if built, else fake ---
        # A 0-byte placeholder exists while make is still linking, so
        # require a real executable, not just a path that exists.
        if REDIS_BUILD.is_file() and REDIS_BUILD.stat().st_size > 0 \
                and os.access(REDIS_BUILD, os.X_OK):
            print(f"Real redis-server found at {REDIS_BUILD} — starting on :{REAL_REDIS_PORT}")
            redis_proc = subprocess.Popen(
                [str(REDIS_BUILD), "--port", str(REAL_REDIS_PORT),
                 "--save", "", "--appendonly", "no", "--daemonize", "no"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            redis_url = f"redis://127.0.0.1:{REAL_REDIS_PORT}/0"
            real_redis = True
            for _ in range(30):
                try:
                    import socket
                    with socket.create_connection(("127.0.0.1", REAL_REDIS_PORT), timeout=1):
                        break
                except OSError:
                    time.sleep(0.5)
            else:
                print("FAIL: real redis-server did not come up — aborting")
                return 1
        else:
            print("No real redis-server binary — using fakeredis:// (test-only fake).")
            print("Real-Redis verification is NOT covered by this run.")
            redis_url = "fakeredis://"
            real_redis = False
        print(f"BACKEND UNDER TEST: {'REAL redis' if real_redis else 'fakeredis'} ({redis_url})")

        proc = start_server(8160, redis_url)

        # Guard: release a lockdown left over from a previous run.
        try:
            st, _, txt = req(BASE, "GET", "/api/emergency/status", headers=ADMIN)
            if st == 200 and body_json(txt).get("lockdown"):
                ust, _, _ = req(BASE, "POST", "/api/admin/emergency/unlock", headers=ADMIN)
                assert ust == 200, f"emergency unlock failed: {ust}"
        except AssertionError:
            raise
        except Exception:
            pass

        # --- 1. General limit enforced via Redis, with headers ---
        print("1. General limit (Starter 60/min) via Redis backend")
        admin_reset()
        ip = "203.0.113.41"
        statuses = [req(BASE, "GET", "/api/plans", headers={"X-Forwarded-For": ip})[0]
                    for _ in range(60)]
        check("first 60 plans reads -> 200", all(s == 200 for s in statuses),
              f"non-200 in first 60: {[s for s in statuses if s != 200][:3]}")
        status, headers, text = req(BASE, "GET", "/api/plans", headers={"X-Forwarded-For": ip})
        check("61st plans read -> 429", status == 429, f"got {status}: {text[:120]}")
        check("429 has numeric Retry-After",
              headers.get("retry-after", "").isdigit() and int(headers["retry-after"]) > 0,
              str(headers.get("retry-after")))
        check("429 has X-RateLimit-Limit: 60", headers.get("x-ratelimit-limit") == "60",
              str(headers.get("x-ratelimit-limit")))
        check("429 has X-RateLimit-Remaining: 0", headers.get("x-ratelimit-remaining") == "0",
              str(headers.get("x-ratelimit-remaining")))
        check("429 has numeric X-RateLimit-Reset",
              headers.get("x-ratelimit-reset", "").isdigit(),
              str(headers.get("x-ratelimit-reset")))

        # --- 2. Reset endpoint clears the Redis buckets ---
        print("2. Admin reset clears Redis buckets")
        st, _, txt = req(BASE, "POST", "/api/admin/rate-limits/reset", headers=ADMIN)
        check("reset -> 200", st == 200, f"got {st}: {txt[:120]}")
        check("reset reports buckets cleared",
              body_json(txt).get("buckets_cleared", 0) >= 1, txt[:200])
        status, _, _ = req(BASE, "GET", "/api/plans", headers={"X-Forwarded-For": ip})
        check("plans read after reset -> 200 again", status == 200, f"got {status}")

        # --- 3. Counters survive a backend restart (real Redis only) ---
        # fakeredis lives inside the backend process, so a restart
        # would wipe it — the check is meaningless there and skipped.
        print("3. Counters survive a backend restart (real Redis only)")
        if real_redis:
            admin_reset()
            ip = "203.0.113.42"
            statuses = [req(BASE, "GET", "/api/plans", headers={"X-Forwarded-For": ip})[0]
                        for _ in range(60)]
            check("60 plans reads before restart -> 200",
                  all(s == 200 for s in statuses), str([s for s in statuses if s != 200][:3]))
            stop_server(proc)
            proc = start_server(8160, redis_url)
            status, _, _ = req(BASE, "GET", "/api/plans", headers={"X-Forwarded-For": ip})
            check("61st read after restart still -> 429 (bucket lived in Redis)",
                  status == 429, f"got {status}")
            admin_reset()
            status, _, _ = req(BASE, "GET", "/api/plans", headers={"X-Forwarded-For": ip})
            check("read after reset post-restart -> 200", status == 200, f"got {status}")
        else:
            print("  [SKIP] restart-persistence needs a real Redis server")

        # --- 4. Login lock preserved on the Redis backend ---
        print("4. Login lock (5 attempts, then locked) via Redis")
        admin_reset()
        ip = "203.0.113.43"
        email = "rl-redis-login@example.com"
        device = {"X-Device-Id": "55555555-5555-4555-8555-555555555555", "X-Forwarded-For": ip}
        # Supabase is blanked, so the handler answers 501 "auth not
        # configured" — the limiter still counts every attempt, and
        # the 6th is OUR 429 with the lock message.
        statuses = [req(BASE, "POST", "/api/auth/login",
                        {"email": email, "password": STRONG_PASSWORD}, device)[0]
                    for _ in range(5)]
        check("first 5 logins reach handler (501 auth-not-configured)",
              all(s == 501 for s in statuses), str(statuses))
        status, headers, text = req(BASE, "POST", "/api/auth/login",
                                    {"email": email, "password": STRONG_PASSWORD}, device)
        check("6th login -> 429", status == 429, f"got {status}: {text[:120]}")
        check("6th login mentions lock", "locked" in text.lower(), text[:120])
        check("6th login Retry-After is ~300 (lock_seconds)",
              headers.get("retry-after", "").isdigit()
              and 290 <= int(headers["retry-after"]) <= 300,
              str(headers.get("retry-after")))
        # Still locked a moment later — the lock lives in Redis, not
        # just in the request that tripped it.
        status, _, text = req(BASE, "POST", "/api/auth/login",
                              {"email": email, "password": STRONG_PASSWORD}, device)
        check("7th login still -> 429 (lock persists)", status == 429, f"got {status}")
        admin_reset()
        status, _, _ = req(BASE, "POST", "/api/auth/login",
                           {"email": email, "password": STRONG_PASSWORD}, device)
        check("login after reset reaches handler again (501)", status == 501, f"got {status}")

        # --- 5. Global burst limiter shares the Redis backend ---
        print("5. Global burst limit (300/min per IP) via Redis")
        admin_reset()
        ip = "203.0.113.44"
        # Rotating X-User-Email keeps each request under its own
        # general bucket (60/min) so only the 300/min global burst
        # can trip — the 301st request from this IP must be 429.
        statuses = []
        for i in range(301):
            s, _, _ = req(BASE, "GET", "/api/plans",
                          headers={"X-Forwarded-For": ip,
                                   "X-User-Email": f"burst-{i}@example.com"})
            statuses.append(s)
        check("first 300 burst requests -> 200", all(s == 200 for s in statuses[:300]),
              f"non-200 in first 300: {[s for s in statuses[:300] if s != 200][:3]}")
        check("301st burst request -> 429", statuses[300] == 429, str(statuses[300]))
        admin_reset()

        # --- 6. Fallback: dead REDIS_URL -> in-memory, still limited ---
        print("6. Fallback to in-memory when Redis is unreachable")
        fallback_proc = start_server(8161, "redis://127.0.0.1:6399/0")
        try:
            st, _, txt = req(FALLBACK_BASE, "GET", "/api/emergency/status", headers=ADMIN)
            if st == 200 and body_json(txt).get("lockdown"):
                req(FALLBACK_BASE, "POST", "/api/admin/emergency/unlock", headers=ADMIN)
        except Exception:
            pass
        admin_reset(FALLBACK_BASE)
        ip = "203.0.113.45"
        statuses = [req(FALLBACK_BASE, "GET", "/api/plans",
                        headers={"X-Forwarded-For": ip})[0] for _ in range(60)]
        check("fallback server boots and serves (60 x 200)",
              all(s == 200 for s in statuses),
              f"non-200: {[s for s in statuses if s != 200][:3]}")
        status, headers, text = req(FALLBACK_BASE, "GET", "/api/plans",
                                    headers={"X-Forwarded-For": ip})
        check("fallback: 61st read still -> 429 (limits enforced, not unlimited)",
              status == 429, f"got {status}: {text[:120]}")
        check("fallback: 429 has Retry-After",
              headers.get("retry-after", "").isdigit(), str(headers.get("retry-after")))
        # A second identity is unaffected — the fallback buckets are
        # real per-key counters, not a blanket block. (The general
        # rule keys on X-User-Email when present, so the second IP
        # needs its own email too — same as the main server.)
        status, _, _ = req(FALLBACK_BASE, "GET", "/api/plans",
                           headers={"X-Forwarded-For": "203.0.113.46",
                                    "X-User-Email": "other-user@example.com"})
        check("fallback: different IP still -> 200", status == 200, f"got {status}")
        admin_reset(FALLBACK_BASE)
        status, _, _ = req(FALLBACK_BASE, "GET", "/api/plans",
                           headers={"X-Forwarded-For": ip})
        check("fallback: read after reset -> 200", status == 200, f"got {status}")

        print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed "
              f"(backend: {'REAL redis' if real_redis else 'fakeredis ONLY'}).")
        if FAILURES:
            print("FAILURES:")
            for f in FAILURES:
                print(f"  - {f}")
            return 1
        print("ALL GREEN")
        return 0
    finally:
        if proc is not None:
            stop_server(proc)
        if fallback_proc is not None:
            stop_server(fallback_proc)
        if redis_proc is not None:
            redis_proc.terminate()
            try:
                redis_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                redis_proc.kill()
        _restore_emergency_state(emergency_snaps)


if __name__ == "__main__":
    sys.exit(main())
