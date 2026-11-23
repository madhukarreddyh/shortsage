"""Follow-up test pass for ShortSage (stdlib only).

Covers what landed AFTER the deep-test final run: video ratios,
maintenance mode and live progress. Also unit-checks the FFmpeg
ratio filter math (never upscale, even dims) and the real-job
advance refusal.

Starts a fresh uvicorn on a scratch port (hunts from 8141) with a
per-run ADMIN_TOKEN. Saves + restores ratios.json, maintenance.json,
jobs.json and clip_ratios.json, so the repo is left
exactly as it was found. No Supabase calls are made (register/login
are never hit here).

Run:  backend/.venv/bin/python backend/tests/test_followup.py
"""
import hashlib
import json
import os
import socket
import subprocess
import tempfile
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # backend/
DATA = ROOT / "data"
sys.path.insert(0, str(ROOT))  # for unit-level imports (ratios, progress)

FAILURES: list[str] = []
CHECKS = 0
ADMIN_TOKEN = "fu-" + uuid.uuid4().hex[:10]
# Admin auth is cookie-only (D1): ADMIN gains the session cookie
# from admin_login() once the server is up — never an X-Admin-Token
# header (that path is gone). The X-Forwarded-For stays: the
# admin calls in this suite are keyed to that test IP.
ADMIN = {"X-Forwarded-For": "203.0.113.99"}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"


def _admin_credential_json() -> str:
    """Test admin credential record for the SHORTSAGE_ADMIN_CREDENTIALS_JSON
    bootstrap: hash + salt only, never a plaintext password. The server
    writes it to SHORTSAGE_ADMIN_DATA_DIR on first start."""
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
    """Log in as the test admin; carry the session cookie in ADMIN."""
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            cookie = next((v for k, v in resp.headers.items() if k.lower() == "set-cookie"), "")
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False
RUN_ID = uuid.uuid4().hex[:8]


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def free_port(start: int) -> int:
    for port in range(start, start + 50):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free port")


PORT = free_port(8141)
BASE = f"http://127.0.0.1:{PORT}"


def req(method: str, path: str, body: dict | None = None, headers: dict | None = None,
        raw_headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    h.setdefault("X-User-Email", "test@shortsage.dev")
    if raw_headers:
        h.update(raw_headers)
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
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


# --- state snapshots (restored in finally) ----------------------------------
SNAPSHOTS: dict[str, str | None] = {}
for _name in ("ratios.json", "maintenance.json", "jobs.json",
              "clip_ratios.json"):
    _p = DATA / _name
    SNAPSHOTS[_name] = _p.read_text(encoding="utf-8") if _p.exists() else None


def restore_state() -> None:
    for name, content in SNAPSHOTS.items():
        p = DATA / name
        if content is None:
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        else:
            p.write_text(content, encoding="utf-8")






def main() -> int:
    admin_tmpdir = tempfile.mkdtemp(prefix="followup_admin_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1",
               SUPABASE_URL="", SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    proc = subprocess.Popen(
        [str(ROOT / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        for _ in range(60):
            try:
                status, _, _ = req("GET", "/api/health")
                if status == 200:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        else:
            print("FAIL: server did not come up")
            print(proc.stdout.read() if proc.stdout else "")
            return 1


        # =====================================================================
        check("admin-login-cookie", admin_login())
        print("A. Video ratios (API)")
        # =====================================================================
        status, _, text = req("GET", "/api/ratios")
        ratios = body_json(text) if status == 200 else []
        check("GET /api/ratios -> 200 with 4 ratios", status == 200 and len(ratios) == 4,
              f"{status} {text[:150]}")
        defaults = [r for r in ratios if r.get("is_default")]
        check("exactly one default and it is 9:16",
              len(defaults) == 1 and defaults[0]["id"] == "9:16", str(defaults))
        check("16:9 needs creator, 4:5 needs studio-pro",
              {r["id"]: r["min_plan"] for r in ratios}.get("16:9") == "creator"
              and {r["id"]: r["min_plan"] for r in ratios}.get("4:5") == "studio-pro",
              str(ratios))

        def set_ratio(clip: str, ratio: str, plan: str):
            return req("POST", f"/api/clips/{clip}/ratio",
                       {"ratio": ratio, "plan_slug": plan})

        def set_plan(slug: str):
            # Phase 6: the ratio gate uses the user's EFFECTIVE plan
            # (subscription), never the body plan_slug -- so each plan
            # group below sets the real subscription first.
            s, _, t = req("POST", "/api/admin/users/test@shortsage.dev/plan",
                          {"plan_slug": slug, "billing": "monthly"}, ADMIN)
            assert s == 200, f"set plan {slug}: {s} {t[:150]}"

        c1 = f"fu-{RUN_ID}-a"
        set_plan("starter")
        s, _, t = set_ratio(c1, "16:9", "starter")
        check("Starter + 16:9 -> 422 naming Creator", s == 422 and "Creator" in t,
              f"{s} {t[:120]}")
        s, _, t = set_ratio(c1, "9:16", "starter")
        check("Starter + 9:16 -> 200", s == 200, f"{s} {t[:120]}")
        set_plan("creator")
        s, _, t = set_ratio(c1, "16:9", "creator")
        check("Creator + 16:9 -> 200", s == 200, f"{s} {t[:120]}")
        s, _, t = set_ratio(c1, "4:5", "creator")
        check("Creator + 4:5 -> 422 naming Studio Pro", s == 422 and "Studio Pro" in t,
              f"{s} {t[:120]}")
        set_plan("studio-pro")
        s, _, t = set_ratio(c1, "4:5", "studio-pro")
        check("Studio Pro + 4:5 -> 200", s == 200, f"{s} {t[:120]}")
        set_plan("enterprise")
        s, _, t = set_ratio(c1, "4:5", "enterprise")
        check("Enterprise + 4:5 -> 200", s == 200, f"{s} {t[:120]}")
        s, _, t = set_ratio(c1, "21:9", "enterprise")
        check("Unknown ratio 21:9 -> 422", s == 422, f"{s} {t[:120]}")
        s, _, t = set_ratio(c1, "16:9", "no-such-plan")
        check("Unknown plan -> 422", s == 422, f"{s} {t[:120]}")
        s, _, t = req("GET", f"/api/clips/fu-{RUN_ID}-fresh/ratio")
        d = body_json(t)
        check("fresh clip ratio is default 9:16", s == 200 and d.get("ratio") == "9:16"
              and d.get("is_default") is True, f"{s} {t[:150]}")

        # Admin ratio edits (restored in-section).
        s, _, _ = req("PATCH", "/api/admin/ratios/9:16", {"enabled": False}, ADMIN)
        check("disable the default ratio -> 422", s == 422, f"got {s}")
        s, _, _ = req("PATCH", "/api/admin/ratios/1:1", {"enabled": False}, ADMIN)
        check("disable 1:1 -> 200", s == 200, f"got {s}")
        s, _, _ = set_ratio(c1, "1:1", "creator")
        check("disabled 1:1 -> 422 for Creator", s == 422, f"got {s}")
        s, _, _ = req("PATCH", "/api/admin/ratios/1:1", {"enabled": True}, ADMIN)
        check("re-enable 1:1 -> 200", s == 200, f"got {s}")
        s, _, _ = req("PATCH", "/api/admin/ratios/16:9", {"is_default": True}, ADMIN)
        check("set default to 16:9 -> 200", s == 200, f"got {s}")
        s, _, _ = req("PATCH", "/api/admin/ratios/9:16", {"is_default": True}, ADMIN)
        check("restore default to 9:16 -> 200", s == 200, f"got {s}")
        s, _, _ = req("PATCH", "/api/admin/ratios/21:9", {"enabled": False}, ADMIN)
        check("PATCH unknown ratio -> 404", s == 404, f"got {s}")
        s, _, _ = req("PATCH", "/api/admin/ratios/1:1", {"min_plan": "mega"}, ADMIN)
        check("PATCH bad min_plan -> 422", s == 422, f"got {s}")
        s, _, _ = req("PATCH", "/api/admin/ratios/1:1", {"enabled": False})
        check("PATCH ratios without token -> 401", s == 401, f"got {s}")
        # Leave the shared user on Starter, as the other suites do.
        s, _, t = req("POST", "/api/admin/users/test@shortsage.dev/cancel", headers=ADMIN)
        check("section A leaves user on Starter", s == 200, f"got {s}")

        # =====================================================================
        print("B. Maintenance mode")
        # =====================================================================
        s, _, t = req("GET", "/api/maintenance/status")
        check("status OFF at start", s == 200 and body_json(t).get("enabled") is False,
              f"{s} {t[:120]}")
        s, _, _ = req("GET", "/api/admin/maintenance")
        check("admin GET maintenance without token -> 401", s == 401, f"got {s}")
        s, _, t = req("POST", "/api/admin/maintenance/begin-update", headers=ADMIN)
        b = body_json(t)
        check("begin-update -> 200, enabled, update message",
              s == 200 and b.get("enabled") is True and "updat" in (b.get("message") or "").lower(),
              f"{s} {t[:150]}")
        check("begin-update arms ~30min auto-disable",
              b.get("auto_disable_at") is not None
              and 1700 < b["auto_disable_at"] - time.time() < 1900,
              str(b.get("auto_disable_at")))
        s, _, t = req("GET", "/api/plans")
        check("while ON: GET /api/plans -> 503", s == 503, f"got {s} {t[:100]}")
        check("503 body carries retry_after_seconds",
              body_json(t).get("retry_after_seconds") == 900, t[:120])
        s, h, _ = req("GET", "/api/plans")
        check("503 carries Retry-After header", h.get("retry-after") == "900",
              str(h.get("retry-after")))
        s, _, _ = req("GET", "/api/health")
        check("while ON: health still 200", s == 200, f"got {s}")
        s, _, _ = req("GET", "/api/version")
        check("while ON: version still 200", s == 200, f"got {s}")
        s, _, _ = req("GET", "/api/maintenance/status")
        check("while ON: status still 200", s == 200, f"got {s}")
        s, _, _ = req("GET", "/api/admin/rate-limits", headers=ADMIN)
        check("while ON: admin routes still 200", s == 200, f"got {s}")
        s, _, _ = req("POST", "/api/auth/password-strength", {"password": "Test@90417"})
        check("while ON: mutating public route -> 503", s == 503, f"got {s}")
        s, _, _ = req("GET", "/api/plans", headers=ADMIN)
        # Cookie admins DO bypass maintenance on public routes (maintenance.py
        # is_admin_bypass verifies the shortsage-admin session cookie).
        # /api/admin/* routes also work during maintenance (above).
        check("while ON: admin cookie bypasses public 503", s == 200, f"got {s}")
        s, _, t = req("POST", "/api/admin/maintenance/end-update", headers=ADMIN)
        check("end-update -> 200, disabled", s == 200 and body_json(t).get("enabled") is False,
              f"{s} {t[:120]}")
        s, _, _ = req("GET", "/api/plans")
        check("after end-update: plans back to 200", s == 200, f"got {s}")

        # Safety timeout, short override: enable for 2s, wait, must self-off.
        s, _, t = req("PATCH", "/api/admin/maintenance",
                      {"enabled": True, "auto_disable_after_seconds": 2}, ADMIN)
        check("PATCH enable with 2s timeout -> 200 enabled", s == 200
              and body_json(t).get("enabled") is True, f"{s} {t[:120]}")
        time.sleep(3)
        s, _, t = req("GET", "/api/maintenance/status")
        b = body_json(t)
        check("after deadline: auto-disabled", s == 200 and b.get("enabled") is False,
              f"{s} {t[:150]}")
        check("auto-disable reason recorded",
              "auto-disabled" in (b.get("reason") or ""), str(b.get("reason")))
        s, _, t = req("PATCH", "/api/admin/maintenance",
                      {"message": "Test maintenance message"}, ADMIN)
        check("custom message PATCH -> 200", s == 200
              and body_json(t).get("message") == "Test maintenance message",
              f"{s} {t[:120]}")
        s, _, _ = req("PATCH", "/api/admin/maintenance", {"enabled": False}, ADMIN)
        check("maintenance OFF at end of section B", s == 200, f"got {s}")

        # =====================================================================
        print("C. Live progress")
        # =====================================================================
        s, _, t = req("POST", "/api/jobs", {"video_name": "Followup test video",
                                            "total_clips": 5})
        job = body_json(t)
        jid = job.get("id")
        check("create demo job -> 201, demo, queued, 0.0%",
              s == 201 and job.get("demo") is True and job.get("status") == "queued"
              and job.get("percent") == 0.0, f"{s} {t[:150]}")
        if jid:
            percents = [job["percent"]]
            for _ in range(9):
                s, _, t = req("POST", f"/api/jobs/{jid}/advance")
                job = body_json(t)
                percents.append(job.get("percent"))
            check("9 advances: percent strictly increasing to 100.0",
                  all(isinstance(b, (int, float)) and isinstance(a, (int, float)) and b > a
                      for a, b in zip(percents, percents[1:]))
                  and percents[-1] == 100.0, str(percents))
            check("final state done", job.get("status") == "done", str(job.get("status")))
        else:
            check("9 advances: percent strictly increasing to 100.0", False,
                  "no job id — creation failed above")
            check("final state done", False, "no job id")
        check("stage weights sum to 100",
              abs(sum(w for _, _, w in __import__("app.progress", fromlist=["STAGES"]).STAGES) - 100.0) < 1e-9,
              "weights do not sum to 100")

        # Worker report: rendering clip 3 of 5 at 0.5 -> 78.0%.
        s, _, t = req("POST", "/api/jobs", {"video_name": "Render report video",
                                            "total_clips": 5})
        jid2 = body_json(t).get("id")
        s, _, t = req("POST", f"/api/jobs/{jid2}/report",
                      {"stage": "rendering", "stage_fraction": 0.5,
                       "current_clip": 3, "total_clips": 5})
        check("report rendering clip 3/5 at 0.5 -> 78.0%",
              s == 200 and body_json(t).get("percent") == 78.0, f"{s} {t[:150]}")
        s, _, t = req("POST", f"/api/jobs/{jid2}/report",
                      {"stage": "transcribing", "stage_fraction": 1.0})
        check("backwards report ignored (stays 78.0%)",
              s == 200 and body_json(t).get("percent") == 78.0, f"{s} {t[:150]}")
        s, _, t = req("POST", f"/api/jobs/{jid2}/report", {"stage": "no-such-stage"})
        check("unknown stage report -> 422", s == 422, f"got {s} {t[:100]}")
        s, _, t = req("POST", f"/api/jobs/{jid2}/report",
                      {"stage": "rendering", "error": "ffmpeg crashed"})
        b = body_json(t)
        check("error report fails job, percent frozen at 78.0",
              s == 200 and b.get("status") == "failed" and b.get("percent") == 78.0,
              f"{s} {t[:150]}")
        s, _, t = req("POST", f"/api/jobs/{jid2}/report",
                      {"stage": "subtitles", "stage_fraction": 1.0})
        check("report on failed job ignored (still failed, 78.0)",
              s == 200 and body_json(t).get("status") == "failed"
              and body_json(t).get("percent") == 78.0, f"{s} {t[:150]}")

        # Cancel.
        s, _, t = req("POST", "/api/jobs", {"video_name": "Cancel video"})
        jid3 = body_json(t).get("id")
        s, _, t = req("POST", f"/api/jobs/{jid3}/cancel")
        check("cancel -> status cancelled", s == 200
              and body_json(t).get("status") == "cancelled", f"{s} {t[:120]}")
        s, _, t = req("POST", f"/api/jobs/{jid3}/advance")
        check("advance after cancel stays cancelled",
              s == 200 and body_json(t).get("status") == "cancelled", f"{s} {t[:120]}")

        # 404s.
        s, _, _ = req("GET", "/api/jobs/nope-not-real/progress")
        check("progress for unknown job -> 404", s == 404, f"got {s}")
        s, _, _ = req("POST", "/api/jobs/nope-not-real/advance")
        check("advance unknown job -> 404", s == 404, f"got {s}")
        s, _, _ = req("POST", "/api/jobs/nope-not-real/cancel")
        check("cancel unknown job -> 404", s == 404, f"got {s}")

        # SSE: open stream in a thread, advance the job to done, expect
        # progress events ending at 100%.
        s, _, t = req("POST", "/api/jobs", {"video_name": "SSE video"})
        jid4 = body_json(t).get("id")
        events: list[str] = []

        def _read_stream() -> None:
            try:
                r = urllib.request.Request(BASE + f"/api/jobs/{jid4}/stream")
                with urllib.request.urlopen(r, timeout=20) as resp:
                    for raw in resp:
                        line = raw.decode(errors="ignore").strip()
                        if line.startswith("data: "):
                            events.append(line[6:])
            except Exception as e:  # noqa: BLE001 - record and let the check judge
                events.append(f"__stream_error__:{e}")

        th = threading.Thread(target=_read_stream, daemon=True)
        th.start()
        time.sleep(0.5)
        for _ in range(9):
            req("POST", f"/api/jobs/{jid4}/advance")
            time.sleep(0.15)
        th.join(timeout=20)
        try:
            snaps = [json.loads(e) for e in events if not e.startswith("__stream_error__")]
            pcts = [x.get("percent") for x in snaps]
            check("SSE delivered progress events ending at 100.0",
                  len(snaps) >= 2 and pcts[-1] == 100.0
                  and all(b >= a for a, b in zip(pcts, pcts[1:])),
                  f"events={len(snaps)} pcts={pcts}")
        except (ValueError, IndexError) as e:
            check("SSE delivered progress events ending at 100.0", False,
                  f"unparsable events: {events[:3]} err={e}")

        # Real job (unit-level: the API has no way to create one — the
        # Phase 2 worker does). advance() must raise ValueError, which
        # the endpoint maps to 403.
        import app.progress as progress_mod  # noqa: E402
        real = progress_mod.create_job("Real job (unit)", demo=False)
        try:
            progress_mod.advance(real["id"])
            check("advance() on a real job raises ValueError", False, "no error raised")
        except ValueError as e:
            check("advance() on a real job raises ValueError",
                  "Only demo jobs" in str(e), str(e))
        # Clean up the unit-level real job from the in-memory store.
        progress_mod.JOBS.pop(real["id"], None)

        # =====================================================================
        print("D. FFmpeg ratio filter math (unit-level)")
        # =====================================================================
        from app.ratios import build_ffmpeg_ratio_filter, get_ratio  # noqa: E402
        f = build_ffmpeg_ratio_filter(get_ratio("9:16"), 3840, 2160)
        check("3840x2160 -> 9:16 exact filter",
              f == "crop=1214:2160:1313:0,scale=1078:1920", f)
        f = build_ffmpeg_ratio_filter(get_ratio("16:9"), 720, 1280)
        check("720x1280 -> 16:9 never upscales (caps at 720 wide)",
              f == "crop=720:404:0:438,scale=720:404", f)
        f = build_ffmpeg_ratio_filter(get_ratio("16:9"), 1920, 1080)
        check("same-aspect source is not cropped", f == "scale=1920:1080", f)
        f = build_ffmpeg_ratio_filter(get_ratio("9:16"), 1080, 1920)
        check("1080x1920 -> 9:16 is scale-only", f == "scale=1080:1920", f)
        # Never-upscale matrix: output dims never exceed source dims,
        # always even, for every ratio x several sources.
        import re as _re  # noqa: E402
        ok_matrix, bad = True, ""
        for sw, sh in [(1920, 1080), (1280, 720), (720, 1280), (640, 480),
                       (3840, 2160), (1080, 1920), (200, 200)]:
            for rid in ("9:16", "16:9", "1:1", "4:5"):
                flt = build_ffmpeg_ratio_filter(get_ratio(rid), sw, sh)
                m = _re.search(r"scale=(\d+):(\d+)", flt)
                ow, oh = int(m.group(1)), int(m.group(2))
                if ow > sw or oh > sh or ow % 2 or oh % 2 or ow < 2 or oh < 2:
                    ok_matrix, bad = False, f"{sw}x{sh} -> {rid}: {flt}"
                    break
            if not ok_matrix:
                break
        check("never-upscale + even-dims matrix (7 sources x 4 ratios)", ok_matrix, bad)
        try:
            build_ffmpeg_ratio_filter(get_ratio("9:16"), 0, 1080)
            check("zero-width source raises ValueError", False, "no error")
        except ValueError:
            check("zero-width source raises ValueError", True)

        print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed.")
        if FAILURES:
            print("FAILURES:")
            for f in FAILURES:
                print(f"  - {f}")
            return 1
        print("ALL GREEN")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        restore_state()


if __name__ == "__main__":
    sys.exit(main())
