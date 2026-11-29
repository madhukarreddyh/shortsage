"""ShortSage showcase rotation tests — the automated weekly home-page
showcase (clip marquee + creators row).

Proves, with no manual picking anywhere:
- week keys anchor on Monday 00:00 Asia/Kolkata;
- the weekly pick takes the best clips first and never repeats a
  clip across weeks while fresh clips remain;
- on shortage the pick tops up from previously featured clips
  (longest-unshown first), never duplicating within a week;
- the public API returns the current week's set, stable across
  calls in the same week, with creators derived from featured
  user clips — and an empty creators list when no user clip is
  featured (the frontend hides the row then);
- featured-only media routes serve a featured clip's poster and
  video, and 404 anything never featured.

Runs its own isolated backend (fresh server on :8145, no Supabase,
its own showcase store). Fixture user clips are real tiny MP4s
made with ffmpeg plus clip JSON files written next to them; they
are removed again at the end, so the staging data dir is left
exactly as it was.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import showcase as showcase_mod  # noqa: E402

PORT = 8145
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "showcase-test-token"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "ShowcaseAdmin1!"
USER = "test@shortsage.dev"

passed = 0
failed = 0
failures = []
skipped = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"FAIL {name} — {detail}")


def skip(name, reason):
    skipped.append(name)
    print(f"SKIP {name} — {reason}")


def req(method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", USER)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            raw = resp.read()
            try:
                return resp.status, json.loads(raw)
            except Exception:
                return resp.status, {"_raw_len": len(raw)}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def req_bytes(method, path, headers=None):
    r = urllib.request.Request(BASE + path, method=method)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, "", b""
    except Exception as e:
        return 0, "", str(e).encode()


def _admin_credential_json():
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login():
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            cookie = resp.headers.get("Set-Cookie", "") or ""
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


def start_server(showcase_dir):
    admin_tmpdir = tempfile.mkdtemp(prefix="showcase_admin_")
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SHORTSAGE_SHOWCASE_DATA_DIR"] = showcase_dir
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
    deadline = time.time() + 60
    while time.time() < deadline:
        code, _ = req("GET", "/api/health")
        if code == 200:
            return proc
        time.sleep(1)
    raise RuntimeError("test server did not start")


def fixture_clip(cid, score, title):
    return {
        "id": cid,
        "project_id": "fixture",
        "title": title,
        "start": 0.0,
        "end": 8.0,
        "duration_sec": 8.0,
        "ratio": "9:16",
        "status": "done",
        "virality_score": score,
        "created_at": 1795000000,
    }


def make_tiny_mp4(path):
    """One second of black 360x640 video — a real file ffmpeg can read."""
    r = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "color=c=black:s=360x640:d=1",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        capture_output=True, timeout=60,
    )
    return r.returncode == 0 and path.is_file() and path.stat().st_size > 0


def main():
    global passed, failed
    from datetime import datetime, timezone

    print("== unit: week anchor (Monday 00:00 IST) ==")
    # 2026-11-29 is a Sunday -> week started Mon 2026-11-23.
    sunday = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    check("week-key-sunday", showcase_mod.week_key_for(sunday) == "2026-11-23",
          showcase_mod.week_key_for(sunday))
    monday = datetime(2026, 11, 30, 0, 30, tzinfo=timezone.utc)  # Mon 06:00 IST
    check("week-key-monday", showcase_mod.week_key_for(monday) == "2026-11-30",
          showcase_mod.week_key_for(monday))
    tuesday = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    check("week-key-tuesday", showcase_mod.week_key_for(tuesday) == "2026-11-30",
          showcase_mod.week_key_for(tuesday))

    print("== unit: pick — no repeats while fresh clips remain ==")
    pool = [fixture_clip(f"u{i}", 100 - i, f"Clip {i}") for i in range(12)]
    history = {}
    w1 = showcase_mod.pick_week(pool, history, "2026-11-23")
    check("pick-w1-size", len(w1) == 5, str(len(w1)))
    check("pick-w1-best-first", [c["id"] for c in w1] == ["u0", "u1", "u2", "u3", "u4"],
          str([c["id"] for c in w1]))
    history["2026-11-23"] = {"clip_ids": [c["id"] for c in w1]}
    w2 = showcase_mod.pick_week(pool, history, "2026-11-30")
    check("pick-w2-disjoint", not set(c["id"] for c in w2) & set(c["id"] for c in w1),
          str([c["id"] for c in w2]))
    check("pick-w2-next-best", [c["id"] for c in w2] == ["u5", "u6", "u7", "u8", "u9"],
          str([c["id"] for c in w2]))
    history["2026-11-30"] = {"clip_ids": [c["id"] for c in w2]}
    w3 = showcase_mod.pick_week(pool, history, "2026-12-07")
    check("pick-w3-last-fresh", [c["id"] for c in w3] == ["u10", "u11", "u0", "u1", "u2"],
          str([c["id"] for c in w3]))
    check("pick-w3-no-dupes", len({c["id"] for c in w3}) == 5)

    print("== unit: pick — shortage reuses oldest first ==")
    small = [fixture_clip(f"s{i}", 90 - i, f"Small {i}") for i in range(7)]
    hist = {"2026-11-23": {"clip_ids": ["s0", "s1", "s2", "s3", "s4"]}}
    w = showcase_mod.pick_week(small, hist, "2026-11-30")
    check("pick-shortage-size", len(w) == 5, str(len(w)))
    check("pick-shortage-fresh-first", [c["id"] for c in w[:2]] == ["s5", "s6"],
          str([c["id"] for c in w]))
    check("pick-shortage-reuse-oldest", [c["id"] for c in w[2:]] == ["s0", "s1", "s2"],
          str([c["id"] for c in w]))

    print("== unit: pick — stock-only pool ==")
    stock = [dict(c) for c in showcase_mod.STOCK_CLIPS]
    w = showcase_mod.pick_week(stock, {}, "2026-11-23")
    check("pick-stock-size", len(w) == 5, str(len(w)))
    check("pick-stock-best-first", w[0]["id"] == "stock-clip2" and w[0]["score"] == 99,
          str([(c["id"], c["score"]) for c in w]))

    print("== unit: creators — real owners only, deduped ==")
    clips = [
        {"id": "a", "owner_email": "alice@example.com", "source": "user"},
        {"id": "b", "owner_email": "alice@example.com", "source": "user"},
        {"id": "c", "owner_email": "bob@example.com", "source": "user"},
        {"id": "s", "owner_email": None, "source": "stock"},
    ]
    creators = showcase_mod.creators_for(clips)
    check("creators-two-owners", [c["name"] for c in creators] == ["alice", "bob"],
          str(creators))
    check("creators-no-invented-counts",
          all(c["photo_url"] is None and c["subscribers"] is None for c in creators),
          str(creators))
    check("creators-empty-when-stock-only",
          showcase_mod.creators_for([{"id": "s", "owner_email": None, "source": "stock"}]) == [])

    print("== api: fresh server on :8145 ==")
    backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    clips_dir = os.path.join(backend_dir, "data", "clips")
    showcase_dir = tempfile.mkdtemp(prefix="showcase_store_")
    proc = start_server(showcase_dir)
    fixture_project = None
    fixture_paths = []
    try:
        # Seed two real-user fixture clips BEFORE the first week call,
        # so the first pick sees them. The project is created through
        # the API (lands in the server's project cache with the caller
        # as owner); the clip files + tiny MP4s go next to it.
        code, body = req("POST", "/api/projects", {"name": "showcase fixture"})
        check("api-create-fixture-project", code == 201, f"{code} {body}")
        if code == 201:
            fixture_project = body.get("id") or body.get("project", {}).get("id")
        media_ok = False
        if fixture_project:
            proj_dir = os.path.join(clips_dir, fixture_project)
            os.makedirs(proj_dir, exist_ok=True)
            fixture_paths.append(proj_dir)
            from pathlib import Path as _Path
            ok1 = make_tiny_mp4(_Path(proj_dir) / "clip_fix1.mp4")
            ok2 = make_tiny_mp4(_Path(proj_dir) / "clip_fix2.mp4")
            media_ok = bool(ok1 and ok2)
            fixture_json = os.path.join(clips_dir, f"{fixture_project}.json")
            fixture_paths.append(fixture_json)
            clips = [fixture_clip("clip_fix1", 100, "Fixture best"),
                     fixture_clip("clip_fix2", 98, "Fixture second")]
            for c in clips:
                c["project_id"] = fixture_project
            with open(fixture_json, "w", encoding="utf-8") as f:
                json.dump({"project_id": fixture_project, "clips": clips}, f)
        if not media_ok:
            skip("api-fixture-media", "ffmpeg could not make the tiny MP4s")

        code, week = req("GET", "/api/showcase/week")
        check("api-week-200", code == 200, f"{code} {week}")
        if code == 200:
            expected_key = showcase_mod.week_key_for()
            check("api-week-key", week.get("week_key") == expected_key,
                  f"{week.get('week_key')} != {expected_key}")
            ids = [c["id"] for c in week.get("clips", [])]
            check("api-week-size", len(ids) == 5, str(ids))
            if fixture_project and media_ok:
                check("api-week-has-fixture-best", "clip_fix1" in ids, str(ids))
                check("api-week-best-first", ids[0] == "clip_fix1", str(ids))
                check("api-week-has-fixture-second", "clip_fix2" in ids, str(ids))
                # 100 fix1, 99 stock-clip2, 98 tie (clip_fix2 < stock-clip3 < stock-clip5).
                check("api-week-order",
                      ids == ["clip_fix1", "stock-clip2", "clip_fix2", "stock-clip3", "stock-clip5"],
                      str(ids))
                creators = week.get("creators", [])
                check("api-creators-one-real-owner",
                      len(creators) == 1 and creators[0]["name"] == "test",
                      str(creators))
                check("api-creators-no-email-leak",
                      "test@shortsage.dev" not in json.dumps(week), "owner email in response")
            else:
                check("api-week-stock-only", all(c["source"] == "stock" for c in week.get("clips", [])),
                      str(ids))
                check("api-creators-empty", week.get("creators", []) == [], str(week.get("creators")))
            code2, week2 = req("GET", "/api/showcase/week")
            check("api-week-stable",
                  code2 == 200 and [c["id"] for c in week2.get("clips", [])] == ids,
                  "second call picked a different set")
            clip = (week.get("clips", []) or [{}])[0]
            check("api-week-clip-shape",
                  all(k in clip for k in ("id", "title", "score", "duration", "thumbnail_url", "video_url", "source")),
                  str(sorted(clip.keys())))

        # Featured-only media routes.
        if fixture_project and media_ok:
            code, ctype, data = req_bytes("GET", "/api/showcase/clips/clip_fix1/video")
            check("api-featured-video-200", code == 200 and len(data) > 0, f"{code} {ctype} {len(data)}")
            code, ctype, data = req_bytes("GET", "/api/showcase/clips/clip_fix1/thumbnail")
            check("api-featured-thumbnail-200", code == 200 and ctype.startswith("image/"),
                  f"{code} {ctype}")
        code, _, _ = req_bytes("GET", "/api/showcase/clips/never-featured/thumbnail")
        check("api-unfeatured-thumbnail-404", code == 404, f"{code}")
        code, _, _ = req_bytes("GET", "/api/showcase/clips/never-featured/video")
        check("api-unfeatured-video-404", code == 404, f"{code}")

        # Admin read-only view.
        code, _ = req("GET", "/api/admin/showcase")
        check("api-admin-showcase-needs-auth", code == 401, f"{code}")
        check("api-admin-login", admin_login(), "admin login failed")
        code, admin_view = req("GET", "/api/admin/showcase", headers=ADMIN)
        check("api-admin-showcase-200", code == 200, f"{code} {admin_view}")
        if code == 200:
            check("api-admin-has-current-and-history",
                  "current" in admin_view and "history" in admin_view, str(sorted(admin_view.keys())))
            check("api-admin-history-excludes-current-week",
                  all(h.get("week_key") != admin_view["current"]["week_key"]
                      for h in admin_view.get("history", [])),
                  str(admin_view.get("history")))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        for p in fixture_paths:
            try:
                if os.path.isdir(p):
                    shutil.rmtree(p)
                elif os.path.isfile(p):
                    os.remove(p)
            except OSError:
                pass
        shutil.rmtree(showcase_dir, ignore_errors=True)
        # The fixture project record stays in the server's in-memory
        # cache only — the server is gone, so nothing persists.

    print(f"\nShowcase tests: {passed} passed, {failed} failed"
          + (f", {len(skipped)} skipped" if skipped else ""))
    if failures:
        print("Failed:")
        for name in failures:
            print(f"  - {name}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
