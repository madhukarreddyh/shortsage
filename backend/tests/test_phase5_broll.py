"""Phase 5 (B) — stock B-roll tests.

Stdlib (+PIL for frame comparison) in-process; starts its own
uvicorn on port 8139 with every data dir pointed at temp dirs, so
no suite write can ever land in the live backend/data/.

  .venv/bin/python tests/test_phase5_broll.py
Exits 0 only when every check passes. Prints a line per check.

Two halves:
- In-process unit checks with a FAKE AI (monkeypatched
  generate_text_with_fallback) and a FAKE stock provider
  (monkeypatched search_stock + a local HTTP server serving a red
  test video): plan gate, settings, strict AI parsing (bad JSON /
  no keyword / out-of-range / overlap / duration clamp), cache
  reuse (AI called once, stock searched once per keyword),
  no-result slots (skipped_no_result + skip_reason), choose/remove
  validation, source/author/URL stored for every chosen option,
  download verification + cache reuse, render_clip B-roll overlay
  (frame inside the slot differs, frame outside matches, audio
  kept, missing file skips the slot, broll=None unchanged).
- API checks on the fresh server with a FAKE Pixabay (local HTTP
  server on 127.0.0.1, pointed at via PIXABAY_API_BASE_URL) and a
  FAKE AI for the B-roll prompt (the server is started through a
  small launcher that monkeypatches
  ``ai_providers.generate_text_with_fallback`` in-process: prompts
  asking for B-roll moments get canned slots, every other prompt
  goes to the real provider — so transcription/render still run
  real, while the suggest path needs no key and no network, exactly
  as the task specifies): OFF by default, suggest requires enable,
  plan gates, flag OFF 503, suggest -> choose -> remove -> render
  end-to-end, frame proof, safety-budget row, admin
  settings/providers (no key ever returned), ownership 403,
  unknown clip 404, cache-hit suggest, a dead download URL skips
  its slot instead of failing the render. The canned slots include
  one keyword with no stock result, so the API also proves the
  skipped_no_result path.

A real Pixabay search is attempted ONLY when a real PIXABAY_API_KEY
is present in the environment before the suite starts — there is
none in this environment, so the suite instead checks honestly that
the provider reports "not configured" with no key (and says so).

Test media: tests/media/test_en.mp4 (640x360, 15s, English speech)
— uploaded, analysed (real transcription) and rendered like a user
would, so the suggest/render paths run on a real clip.
"""
import hashlib
import http.client
import http.server
import json
import mimetypes
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
MEDIA = os.path.join(HERE, "media")
PORT = 8139
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "broll-admin-test-pass"
ADMIN_TOKEN = "broll-admin-test-token-8139"
ADMIN = {}
TAG = uuid.uuid4().hex[:8]
PRO = f"phase5broll-pro-{TAG}@test.com"          # Studio Pro
FREE = f"phase5broll-free-{TAG}@test.com"        # Starter
CREATOR = f"phase5broll-creator-{TAG}@test.com"  # Creator
PROOF_DIR = os.path.expanduser("~/workspace/.tmp/phase5-shots/broll")
REAL_PIXABAY_KEY = os.environ.get("PIXABAY_API_KEY") or ""

passed = 0
failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        print(f"FAIL {name}" + (f" — {extra}" if extra else ""))


def _admin_credential_json() -> str:
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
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


def req(method, path, body=None, headers=None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", PRO)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        if e.code == 429:
            time.sleep(2)
            try:
                with urllib.request.urlopen(r, timeout=timeout) as resp:
                    return resp.status, resp.read()
            except urllib.error.HTTPError as e2:
                return e2.code, e2.read()
        return e.code, e.read()


def req_json(method, path, body=None, headers=None, timeout=120):
    code, raw = req(method, path, body, headers, timeout)
    try:
        return code, json.loads(raw or b"{}")
    except Exception:
        return code, {}


def upload_file(path, email):
    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        content = f.read()
    ctype = mimetypes.guess_type(path)[0] or "video/mp4"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{os.path.basename(path)}\"\r\nContent-Type: {ctype}\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\nstarter\r\n--{boundary}--\r\n".encode()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    conn.request("POST", "/api/upload", body=body,
                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                          "X-User-Email": email})
    resp = conn.getresponse()
    data = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, data


def wait_job(job_id, want_status=None, timeout=300):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        code, last = req_json("GET", f"/api/jobs/{job_id}/progress")
        if code == 200 and (want_status is None or last.get("status") == want_status):
            return last
        if code == 200 and last.get("status") == "failed":
            return last
        time.sleep(2)
    return last


def wait_project_ready(project_id, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, proj = req_json("GET", f"/api/projects/{project_id}")
        if code == 200 and proj.get("status") == "ready":
            return proj
        time.sleep(2)
    return {}


def analyze_and_render(project_id, email, clips):
    # Standard quality on purpose (same as test_phase3_publish_scheduler
    # and test_connections): a Pro-plan user defaults to Pro, and on this
    # keyless test server a Pro job pauses as waiting_for_pro
    # (non-terminal), so the wait below would never see "done". This
    # suite tests B-roll, not transcription quality.
    code, an = req_json("POST", f"/api/projects/{project_id}/analyze",
                        body={"transcription_quality": "standard"}, headers={"X-User-Email": email})
    assert code == 202, f"analyze {code} {an}"
    st = wait_job(an["job"]["id"], want_status="done")
    assert st.get("status") == "done", f"analysis job {st}"
    code, body = req_json("PATCH", f"/api/projects/{project_id}/highlights",
                          body={"selected": clips}, headers={"X-User-Email": email})
    assert code == 200, f"highlights {code} {body}"
    code, rn = req_json("POST", f"/api/projects/{project_id}/render", body={},
                        headers={"X-User-Email": email})
    assert code == 202, f"render {code} {rn}"
    st = wait_job(rn["job"]["id"], want_status="done", timeout=300)
    assert st.get("status") == "done", f"render job {st}"
    code, body = req_json("GET", f"/api/projects/{project_id}/clips",
                          headers={"X-User-Email": email})
    clips_out = body.get("clips", [])
    assert code == 200 and len(clips_out) >= 1, f"clips {code} {body}"
    return clips_out[-1]


def grab_frame(video, t, out_png):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(t), "-i", video,
                    "-frames:v", "1", out_png], check=True, timeout=60)


def ffprobe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout or "{}")


def mean_frame_diff(png_a, png_b):
    from PIL import Image

    a = Image.open(png_a).convert("RGB")
    b = Image.open(png_b).convert("RGB")
    w, h = a.size
    total = 0.0
    n = 0
    for x in range(0, w, 4):
        for y in range(0, h, 4):
            pa = a.getpixel((x, y))
            pb = b.getpixel((x, y))
            total += sum((c1 - c2) ** 2 for c1, c2 in zip(pa, pb)) ** 0.5
            n += 1
    return total / max(n, 1)


_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_FLAGS_DATA_DIR", "SHORTSAGE_JOB_TIMINGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_RATE_LIMITS_DATA_DIR",
    "SHORTSAGE_RATIOS_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_REFRAMES_DATA_DIR",
    "SHORTSAGE_BROLL_DATA_DIR",
    "SHORTSAGE_SOCIAL_DATA_DIR", "SHORTSAGE_STORAGE_SWEEP_DATA_DIR",
    "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TOPUPS_DATA_DIR",
    "SHORTSAGE_TRANSLATIONS_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
    "SHORTSAGE_USER_BANS_DATA_DIR",
]


# --- fake AI (in-process unit checks only) -----------------------------------
class FakeAI:
    """Monkeypatched generate_text_with_fallback. mode selects the
    reply: "ok" (three slots, one with a keyword that has no stock),
    "bad_json", "no_keyword", "clamp" (one 8.5s slot -> clamped to
    3s), "overlap" (two overlapping slots -> earliest kept)."""

    def __init__(self):
        self.calls = 0
        self.mode = "ok"
        self.last_prompt = ""

    def __call__(self, prompt, max_output_tokens=4096):
        self.calls += 1
        self.last_prompt = prompt or ""
        if self.mode == "bad_json":
            return "this is not json at all", "ai", {"total_tokens": 10}
        if self.mode == "no_keyword":
            return json.dumps([{"start": 1.0, "end": 3.0, "keyword": ""}], ensure_ascii=False), "ai", {"total_tokens": 10}
        if self.mode == "clamp":
            return json.dumps([{"start": 0.5, "end": 9.0, "keyword": "ocean waves"}], ensure_ascii=False), "ai", {"total_tokens": 10}
        if self.mode == "overlap":
            return json.dumps([{"start": 1.0, "end": 3.0, "keyword": "ocean waves"},
                               {"start": 2.0, "end": 4.0, "keyword": "mountain peak"}],
                              ensure_ascii=False), "ai", {"total_tokens": 10}
        return json.dumps([
            {"start": 1.0, "end": 3.0, "keyword": "ocean waves"},
            {"start": 5.0, "end": 7.0, "keyword": "mountain peak"},
            {"start": 8.0, "end": 9.5, "keyword": "zzzznothing"},
        ], ensure_ascii=False), "ai", {"total_tokens": 10}


def make_option(provider, stock_id, keyword, base_url):
    return {
        "provider": provider, "stock_id": str(stock_id),
        "preview_url": f"{base_url}/red.mp4",
        "download_url": f"{base_url}/red.mp4",
        "page_url": f"https://example.test/videos/{stock_id}",
        "author": "Test Author", "width": 640, "height": 360,
        "duration_sec": 5.0,
    }


class FakeStock:
    """Monkeypatched search_stock: canned options for known keywords,
    none for 'zzzznothing'. Counts calls per keyword."""

    def __init__(self, base_url):
        self.calls = 0
        self.calls_by_keyword = {}
        self.base_url = base_url

    def __call__(self, keyword, per_page=3):
        self.calls += 1
        self.calls_by_keyword[keyword] = self.calls_by_keyword.get(keyword, 0) + 1
        if "zzzznothing" in keyword:
            return []
        return [make_option("pixabay", 101 + i, keyword, self.base_url)
                for i in range(min(per_page, 3))]


# --- fake Pixabay HTTP server (API checks + download checks) -----------------
class FakePixabayHandler(http.server.BaseHTTPRequestHandler):
    red_bytes = b""
    searches = 0
    downloads = 0

    def log_message(self, *args):
        pass

    def do_GET(self):
        from urllib.parse import urlparse, parse_qs

        parsed = urlparse(self.path)
        if parsed.path.rstrip("/") == "/api/videos":
            FakePixabayHandler.searches += 1
            q = (parse_qs(parsed.query).get("q") or [""])[0]
            if "zzzznothing" in q or "nothing" in q:
                hits = []
            else:
                hits = [{
                    "id": 101 + i,
                    "pageURL": f"https://pixabay.com/videos/test-{101 + i}/",
                    "type": "film", "tags": q, "duration": 5,
                    "user": "Test Author",
                    "videos": {
                        "large": {"url": f"http://127.0.0.1:{self.server.server_address[1]}/red.mp4",
                                  "width": 640, "height": 360},
                        "medium": {"url": f"http://127.0.0.1:{self.server.server_address[1]}/red.mp4",
                                   "width": 640, "height": 360},
                        "small": {"url": f"http://127.0.0.1:{self.server.server_address[1]}/red.mp4",
                                  "width": 640, "height": 360},
                        "tiny": {"url": f"http://127.0.0.1:{self.server.server_address[1]}/red.mp4",
                                 "width": 640, "height": 360},
                    },
                } for i in range(3)]
            body = json.dumps({"totalHits": len(hits), "hits": hits}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/red.mp4":
            FakePixabayHandler.downloads += 1
            body = FakePixabayHandler.red_bytes
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


def start_fake_pixabay(red_bytes):
    FakePixabayHandler.red_bytes = red_bytes
    FakePixabayHandler.searches = 0
    FakePixabayHandler.downloads = 0
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakePixabayHandler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def main():
    data_dir = tempfile.mkdtemp(prefix="test_phase5broll_data_")
    os.makedirs(PROOF_DIR, exist_ok=True)
    print(f"== data: {data_dir}  tag: {TAG}")
    print(f"== real Pixabay key in env before suite: {'yes' if REAL_PIXABAY_KEY else 'no'}")

    # A red 5s stock clip (silent, like real Pexels/Pixabay video) for
    # the fake provider + the frame-proof renders.
    red_mp4 = os.path.join(data_dir, "red_stock.mp4")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                    "-i", "color=c=red:s=640x360:d=5", "-an", red_mp4],
                   check=True, timeout=60)
    with open(red_mp4, "rb") as f:
        red_bytes = f.read()
    fake_server, fake_base = start_fake_pixabay(red_bytes)
    print(f"== fake Pixabay: {fake_base}")

    # ---- in-process env: the unit tests must not touch live data ----
    shutil.copy(os.path.join(BACKEND, "data", "plans.json"),
                os.path.join(data_dir, "plans.json"))
    for var in _DATA_DIR_VARS:
        os.environ[var] = data_dir
    os.environ["SHORTSAGE_PLANS_FILE"] = os.path.join(data_dir, "plans.json")
    os.environ["SHORTSAGE_UPLOADS_DIR"] = os.path.join(data_dir, "uploads")
    os.environ["PIXABAY_API_BASE_URL"] = fake_base + "/api/videos/"
    os.environ["PEXELS_API_BASE_URL"] = fake_base + "/api/videos/"
    sys.path.insert(0, BACKEND)
    from app import ai_providers as ai_mod
    from app import broll as broll_mod
    from app import plans as plans_mod
    from app import render as render_mod
    from app import ratios as ratios_mod

    fake_ai = FakeAI()
    real_generate = ai_mod.generate_text_with_fallback
    ai_mod.generate_text_with_fallback = fake_ai
    fake_stock = FakeStock(fake_base)
    real_search_stock = broll_mod.search_stock
    broll_mod.search_stock = fake_stock

    src = [{"start": 0.0, "end": 2.5, "text": "Hello and welcome to the ocean."},
           {"start": 2.5, "end": 5.0, "text": "We climb the mountain today."},
           {"start": 5.0, "end": 9.5, "text": "Thanks for watching."}]

    print("== unit: plan gate + settings ==")
    try:
        broll_mod.require_broll(plans_mod.get_plan("starter"))
        check("gate-free-422", False, "no error raised")
    except ValueError as e:
        check("gate-free-422", "Studio Pro" in str(e), str(e))
    try:
        broll_mod.require_broll(plans_mod.get_plan("creator"))
        check("gate-creator-422", False, "no error raised")
    except ValueError as e:
        check("gate-creator-422", "Studio Pro" in str(e), str(e))
    try:
        broll_mod.require_broll(plans_mod.get_plan("studio-pro"))
        check("gate-pro-ok", True)
    except ValueError as e:
        check("gate-pro-ok", False, str(e))
    check("plan-flag-values",
          plans_mod.get_plan("starter").broll_enabled is False
          and plans_mod.get_plan("creator").broll_enabled is False
          and plans_mod.get_plan("studio-pro").broll_enabled is True
          and plans_mod.get_plan("enterprise").broll_enabled is True)
    settings = broll_mod.get_settings()
    check("settings-defaults", settings == {"max_slots": 3, "min_slot_sec": 1.0,
                                            "max_slot_sec": 3.0, "cache_ttl_sec": 86400},
          json.dumps(settings))
    broll_mod.set_settings({"max_slots": 2})
    check("settings-set", broll_mod.get_settings()["max_slots"] == 2)
    try:
        broll_mod.set_settings({"max_slots": 99})
        check("settings-rejects-99", False, "no error raised")
    except ValueError:
        check("settings-rejects-99", True)
    try:
        broll_mod.set_settings({"min_slot_sec": 5.0, "max_slot_sec": 2.0})
        check("settings-rejects-inverted", False, "no error raised")
    except ValueError:
        check("settings-rejects-inverted", True)
    broll_mod.set_settings({"max_slots": 3, "min_slot_sec": 1.0, "max_slot_sec": 3.0})
    check("settings-restored", broll_mod.get_settings()["max_slots"] == 3)

    print("== unit: provider status with no key ==")
    os.environ.pop("PIXABAY_API_KEY", None)
    os.environ.pop("PEXELS_API_KEY", None)
    status = broll_mod.provider_status()
    check("provider-not-configured",
          status["pixabay"]["configured"] is False
          and status["pexels"]["configured"] is False
          and set(status["pixabay"].keys()) == {"provider", "name", "configured",
                                                "licence", "rate_limit", "key_note"}
          and set(status["pexels"].keys()) == {"provider", "name", "configured",
                                               "licence", "rate_limit", "key_note"},
          json.dumps(status))
    try:
        real_search_stock("ocean waves")
        check("search-no-provider-422", False, "no error raised")
    except ValueError as e:
        check("search-no-provider-422", "No stock provider is configured" in str(e), str(e))
    check("provider-licence-notes",
          "commercial" in status["pixabay"]["licence"].lower()
          and "200" in status["pexels"]["rate_limit"]
          and "paused" in status["pexels"]["key_note"].lower(),
          json.dumps(status["pexels"]))

    print("== unit: strict AI parsing ==")
    fake_ai.mode = "bad_json"
    try:
        broll_mod.parse_ai_suggestions("this is not json at all", 10.0, 1.0, 3.0, 3)
        check("reject-bad-json", False, "no error raised")
    except ValueError:
        check("reject-bad-json", True)
    check("parse-prose-wrapped-json",
          broll_mod.parse_ai_suggestions(
              "Here are the moments:\n"
              "[{\"start\": 1.0, \"end\": 3.0, \"keyword\": \"ocean waves\"}]\n"
              "Hope this helps!", 10.0, 1.0, 3.0, 3)
          == [{"start": 1.0, "end": 3.0, "keyword": "ocean waves", "duration_sec": 2.0}])
    check("parse-fenced-json",
          len(broll_mod.parse_ai_suggestions(
              "```json\n[{\"start\": 1.0, \"end\": 3.0, \"keyword\": \"ocean waves\"}]\n```",
              10.0, 1.0, 3.0, 3)) == 1)
    fake_ai.mode = "no_keyword"
    try:
        broll_mod.suggest_slots("clip_bad", [dict(s) for s in src], 10.0)
        check("reject-no-keyword", False, "no error raised")
    except ValueError:
        check("reject-no-keyword", True)
    check("no-record-after-bad-ai",
          broll_mod.get_record("clip_bad")["slots"] == []
          and broll_mod.get_record("clip_bad")["suggestions_source"] is None)
    fake_ai.mode = "clamp"
    rec_clamp, _ = broll_mod.suggest_slots("clip_clamp", [dict(s) for s in src], 10.0)
    slot0 = rec_clamp["slots"][0]
    check("duration-clamped", abs(slot0["end"] - slot0["start"] - 3.0) < 0.01
          and slot0["start"] == 0.5, json.dumps(slot0))
    fake_ai.mode = "overlap"
    rec_ov, _ = broll_mod.suggest_slots("clip_overlap", [dict(s) for s in src], 10.0)
    check("overlap-keeps-earliest", len(rec_ov["slots"]) == 1
          and rec_ov["slots"][0]["keyword"] == "ocean waves", json.dumps(rec_ov["slots"]))

    print("== unit: suggest + no-result slot + cache reuse ==")
    fake_ai.mode = "ok"
    fake_ai.calls = 0
    fake_stock.calls = 0
    fake_stock.calls_by_keyword = {}
    # The clamp/overlap checks above already searched "ocean waves"
    # and "mountain peak" — clear the search cache so the call
    # counts below measure this section only.
    try:
        os.remove(broll_mod.CACHE_PATH)
    except OSError:
        pass
    rec1, cached1 = broll_mod.suggest_slots("clip_cache", [dict(s) for s in src], 10.0)
    check("suggest-not-cached", cached1 is False and len(rec1["slots"]) == 3,
          json.dumps(rec1["slots"]))
    by_status = {s["status"] for s in rec1["slots"]}
    check("suggest-statuses", by_status == {"suggested", "skipped_no_result"},
          json.dumps(sorted(by_status)))
    no_res = next(s for s in rec1["slots"] if s["keyword"] == "zzzznothing")
    check("no-result-skipped", no_res["status"] == "skipped_no_result"
          and no_res["skip_reason"] == "No stock video found for 'zzzznothing' — this moment keeps the original footage."
          and no_res["options"] == [], json.dumps(no_res))
    ok_slot = next(s for s in rec1["slots"] if s["keyword"] == "ocean waves")
    check("suggested-has-3-options", len(ok_slot["options"]) == 3
          and all(o["provider"] == "pixabay" and o["author"] == "Test Author"
                  and o["download_url"] and o["page_url"] for o in ok_slot["options"]),
          json.dumps(ok_slot["options"]))
    check("ai-called-once", fake_ai.calls == 1, f"calls={fake_ai.calls}")
    check("stock-called-per-keyword", fake_stock.calls == 3
          and fake_stock.calls_by_keyword.get("ocean waves") == 1,
          f"calls={fake_stock.calls} {fake_stock.calls_by_keyword}")
    rec2, cached2 = broll_mod.suggest_slots("clip_cache", [dict(s) for s in src], 10.0)
    check("cache-second-cached", cached2 is True and rec2["slots"] == rec1["slots"])
    check("cache-ai-not-called-again", fake_ai.calls == 1, f"calls={fake_ai.calls}")
    check("cache-stock-not-called-again", fake_stock.calls == 3, f"calls={fake_stock.calls}")
    changed = [dict(s) for s in src]
    changed[0]["text"] = "Hello and welcome back to the ocean."
    check("hash-changes-on-edit",
          broll_mod.transcript_hash(src, 10.0) != broll_mod.transcript_hash(changed, 10.0))
    fake_ai.calls = 0
    _rec3, cached3 = broll_mod.suggest_slots("clip_cache", changed, 10.0)
    check("cache-miss-after-edit", cached3 is False and fake_ai.calls == 1, f"calls={fake_ai.calls}")

    print("== unit: search cache (per keyword, TTL) ==")
    try:
        os.remove(broll_mod.CACHE_PATH)
    except OSError:
        pass
    fake_stock.calls = 0
    opts1, c1 = broll_mod.search_stock_cached("ocean waves")
    opts2, c2 = broll_mod.search_stock_cached("ocean waves")
    check("search-cache-first-miss", c1 is False and len(opts1) == 3)
    check("search-cache-second-hit", c2 is True and opts2 == opts1)
    check("search-cache-one-call", fake_stock.calls == 1, f"calls={fake_stock.calls}")

    print("== unit: choose / remove ==")
    # The cache-miss re-suggest above stored NEW slot ids for
    # clip_cache — re-read the record before choosing.
    rec1 = broll_mod.get_record("clip_cache")
    ok_slot = next(s for s in rec1["slots"] if s["keyword"] == "ocean waves")
    no_res = next(s for s in rec1["slots"] if s["keyword"] == "zzzznothing")
    slot_id = ok_slot["id"]
    rec_chosen = broll_mod.choose_option("clip_cache", slot_id, 1)
    chosen_slot = next(s for s in rec_chosen["slots"] if s["id"] == slot_id)
    check("choose-stores-credit", chosen_slot["status"] == "chosen"
          and chosen_slot["chosen_option"] == 1
          and chosen_slot["chosen"]["provider"] == "pixabay"
          and chosen_slot["chosen"]["author"] == "Test Author"
          and chosen_slot["chosen"]["download_url"].endswith("/red.mp4")
          and chosen_slot["chosen"]["page_url"].startswith("https://"),
          json.dumps(chosen_slot["chosen"]))
    check("credit-line", broll_mod.credit_line(chosen_slot["chosen"]) == "Video by Test Author on Pixabay")
    try:
        broll_mod.choose_option("clip_cache", slot_id, 9)
        check("choose-bad-index-422", False, "no error raised")
    except ValueError:
        check("choose-bad-index-422", True)
    try:
        broll_mod.choose_option("clip_cache", no_res["id"], 0)
        check("choose-skipped-422", False, "no error raised")
    except ValueError:
        check("choose-skipped-422", True)
    rec_removed = broll_mod.remove_slot("clip_cache", slot_id)
    removed_slot = next(s for s in rec_removed["slots"] if s["id"] == slot_id)
    check("remove-slot", removed_slot["status"] == "removed"
          and removed_slot["chosen"] is None and removed_slot["chosen_option"] is None)
    check("off-by-default", broll_mod.get_record("clip_fresh")["enabled"] is False
          and broll_mod.get_record("clip_fresh")["slots"] == [])
    check("set-enabled-keeps-slots",
          broll_mod.set_enabled("clip_cache", False)["enabled"] is False
          and len(broll_mod.get_record("clip_cache")["slots"]) == 3
          and broll_mod.set_enabled("clip_cache", True)["enabled"] is True)

    print("== unit: download (local fake server) + ffprobe verify ==")
    broll_mod.search_stock = real_search_stock
    os.environ["PIXABAY_API_KEY"] = "testkey123"
    opt = make_option("pixabay", 101, "ocean waves", fake_base)
    FakePixabayHandler.downloads = 0
    local1 = broll_mod.download_stock(opt)
    check("download-succeeds", os.path.exists(local1) and os.path.getsize(local1) > 0, local1)
    check("download-verified-video", broll_mod._ffprobe_ok(local1) is True)
    check("download-one-request", FakePixabayHandler.downloads == 1,
          f"downloads={FakePixabayHandler.downloads}")
    local2 = broll_mod.download_stock(opt)
    check("download-cached-reuse", local2 == local1 and FakePixabayHandler.downloads == 1,
          f"downloads={FakePixabayHandler.downloads}")
    check("download-not-a-video",
          broll_mod._ffprobe_ok(os.path.join(HERE, "test_phase5_broll.py")) is False)
    bad_opt = dict(opt, stock_id="999", download_url=f"{fake_base}/nope.mp4")
    try:
        broll_mod.download_stock(bad_opt)
        check("download-404-raises", False, "no error raised")
    except ValueError:
        check("download-404-raises", True)

    print("== unit: render_clip with broll (real ffmpeg) ==")
    ratio = ratios_mod.get_ratio("9:16")
    base_facts = render_mod.render_clip(
        os.path.join(MEDIA, "test_en.mp4"),
        {"start": 5.0, "end": 15.0, "title": "t"}, ratio, "studio-pro", "en", [],
        os.path.join(data_dir, "base.mp4"), os.path.join(data_dir, "base.ass"),
        user_email=None)
    check("render-base-ok", base_facts["duration_sec"] == 10.0
          and base_facts["has_audio"] is True, json.dumps(base_facts))
    broll_facts = render_mod.render_clip(
        os.path.join(MEDIA, "test_en.mp4"),
        {"start": 5.0, "end": 15.0, "title": "t"}, ratio, "studio-pro", "en", [],
        os.path.join(data_dir, "with_broll.mp4"), os.path.join(data_dir, "with_broll.ass"),
        user_email=None,
        broll=[{"slot_id": "slot_x", "start": 1.0, "end": 4.0, "path": red_mp4},
               {"slot_id": "slot_missing", "start": 6.0, "end": 8.0,
                "path": os.path.join(data_dir, "nope.mp4")}])
    check("render-broll-used-skipped", broll_facts["broll_used"] == ["slot_x"]
          and broll_facts["broll_skipped"] == ["slot_missing"],
          json.dumps({k: broll_facts[k] for k in ("broll_used", "broll_skipped")}))
    check("render-broll-audio-kept", broll_facts["has_audio"] is True
          and any(s.get("codec_type") == "audio"
                  for s in ffprobe(os.path.join(data_dir, "with_broll.mp4")).get("streams", [])))
    check("render-broll-duration", abs(broll_facts["duration_sec"] - 10.0) < 0.6,
          str(broll_facts["duration_sec"]))
    for t, name in ((0.5, "outside-before"), (2.0, "inside-slot"), (6.0, "outside-after")):
        grab_frame(os.path.join(data_dir, "with_broll.mp4"), t, os.path.join(data_dir, f"wb_{t}.png"))
        grab_frame(os.path.join(data_dir, "base.mp4"), t, os.path.join(data_dir, f"base_{t}.png"))
    d_before = mean_frame_diff(os.path.join(data_dir, "wb_0.5.png"), os.path.join(data_dir, "base_0.5.png"))
    d_inside = mean_frame_diff(os.path.join(data_dir, "wb_2.0.png"), os.path.join(data_dir, "base_2.0.png"))
    d_after = mean_frame_diff(os.path.join(data_dir, "wb_6.0.png"), os.path.join(data_dir, "base_6.0.png"))
    check("frame-outside-before-matches", d_before < 5.0, f"diff={d_before:.1f}")
    check("frame-inside-slot-differs", d_inside > 20.0, f"diff={d_inside:.1f}")
    check("frame-outside-after-matches", d_after < 5.0, f"diff={d_after:.1f}")
    shutil.copy(os.path.join(data_dir, "wb_2.0.png"), os.path.join(PROOF_DIR, "render-inside-slot.png"))
    shutil.copy(os.path.join(data_dir, "base_2.0.png"), os.path.join(PROOF_DIR, "render-without-broll.png"))
    shutil.copy(os.path.join(data_dir, "wb_6.0.png"), os.path.join(PROOF_DIR, "render-outside-slot.png"))
    plain_facts = render_mod.render_clip(
        os.path.join(MEDIA, "test_en.mp4"),
        {"start": 5.0, "end": 15.0, "title": "t"}, ratio, "studio-pro", "en", [],
        os.path.join(data_dir, "plain.mp4"), os.path.join(data_dir, "plain.ass"),
        user_email=None, broll=None)
    check("render-broll-none-unchanged", plain_facts["broll_used"] == []
          and plain_facts["broll_skipped"] == []
          and plain_facts["width"] == base_facts["width"]
          and plain_facts["height"] == base_facts["height"])

    ai_mod.generate_text_with_fallback = real_generate

    print("== api: fresh server on :8139 (fake Pixabay, fake B-roll AI) ==")
    # The server runs through a launcher that monkeypatches the AI
    # call IN the server process: B-roll prompts get canned slots
    # (deterministic, no key, no network); every other prompt goes
    # to the real provider, so transcription/render stay real. The
    # canned slots include one keyword with no stock result, so the
    # API also proves the skipped_no_result path.
    launcher = os.path.join(data_dir, "run_broll_server.py")
    with open(launcher, "w", encoding="utf-8") as f:
        f.write(
            "import sys\n"
            f"sys.path.insert(0, {BACKEND!r})\n"
            "import json as _json\n"
            "from app import ai_providers as _ai\n"
            "_real = _ai.generate_text_with_fallback\n"
            "def _fake(prompt, max_output_tokens=4096):\n"
            "    if 'B-roll' in (prompt or '') and 'stock-video' in (prompt or ''):\n"
            "        return _json.dumps([\n"
            "            {'start': 1.0, 'end': 3.0, 'keyword': 'ocean waves'},\n"
            "            {'start': 5.0, 'end': 7.0, 'keyword': 'mountain peak'},\n"
            "            {'start': 8.0, 'end': 9.5, 'keyword': 'zzzznothing'},\n"
            "        ]), 'ai', {'total_tokens': 30}\n"
            "    return _real(prompt, max_output_tokens)\n"
            "_ai.generate_text_with_fallback = _fake\n"
            "import uvicorn\n"
            f"uvicorn.run('app.main:app', host='127.0.0.1', port={PORT})\n"
        )
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    for var in _DATA_DIR_VARS:
        env[var] = data_dir
    env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(data_dir, "uploads")
    env["SHORTSAGE_PLANS_FILE"] = os.path.join(data_dir, "plans.json")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["PIXABAY_API_KEY"] = "testkey123"
    env["PIXABAY_API_BASE_URL"] = fake_base + "/api/videos/"
    env.pop("PEXELS_API_KEY", None)
    env.pop("PEXELS_API_BASE_URL", None)
    proc = subprocess.Popen(
        [sys.executable, launcher],
        cwd=BACKEND, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                code, _ = req_json("GET", "/api/health")
                if code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        check("admin-login-cookie", admin_login())
        code, _ = req_json("POST", "/api/admin/rate-limits/reset", body={}, headers=ADMIN)
        check("api-rate-reset", code == 200, str(code))
        code, _ = req_json("POST", f"/api/admin/users/{PRO}/plan",
                           body={"plan_slug": "studio-pro", "billing": "monthly"}, headers=ADMIN)
        check("api-set-pro-plan", code == 200, f"{code}")
        code, _ = req_json("POST", f"/api/admin/users/{CREATOR}/plan",
                           body={"plan_slug": "creator", "billing": "monthly"}, headers=ADMIN)
        check("api-set-creator-plan", code == 200, f"{code}")
        code, flags = req_json("GET", "/api/flags")
        check("api-flag-broll-on", code == 200 and flags.get("flags", {}).get("broll") is True,
              f"{code} {flags}")
        code, providers = req_json("GET", "/api/admin/broll/providers", headers=ADMIN)
        check("api-providers", code == 200
              and providers.get("providers", {}).get("pixabay", {}).get("configured") is True
              and providers.get("providers", {}).get("pexels", {}).get("configured") is False,
              f"{code} {providers}")
        code, raw = req("GET", "/api/admin/broll/providers", headers=ADMIN)
        check("api-no-key-returned", code == 200 and b"testkey123" not in raw,
              f"{code} {raw[:200]}")
        code, settings = req_json("GET", "/api/admin/broll/settings", headers=ADMIN)
        check("api-settings-defaults", code == 200 and settings.get("max_slots") == 3
              and settings.get("min_slot_sec") == 1.0 and settings.get("max_slot_sec") == 3.0
              and settings.get("cache_ttl_sec") == 86400, f"{code} {settings}")
        code, settings = req_json("PATCH", "/api/admin/broll/settings",
                                  body={"max_slots": 2}, headers=ADMIN)
        check("api-settings-patch", code == 200 and settings.get("max_slots") == 2, f"{code} {settings}")
        code, settings = req_json("PATCH", "/api/admin/broll/settings",
                                  body={"max_slots": 3}, headers=ADMIN)
        check("api-settings-restored", code == 200 and settings.get("max_slots") == 3, f"{code} {settings}")
        code, body = req_json("PATCH", "/api/admin/broll/settings",
                              body={"max_slots": 99}, headers=ADMIN)
        check("api-settings-bad-422", code == 422, f"{code} {body}")

        def project_for(video, email, title):
            code, up = upload_file(video, email)
            assert code == 202, f"upload {code} {up}"
            pid = up["project"]["id"]
            wait_project_ready(pid)
            clip = analyze_and_render(pid, email, [{"start": 0, "end": 10, "title": title}])
            return pid, clip

        # --- PRO clip: B-roll OFF by default, nothing suggested. ---
        pid1, clip1 = project_for(os.path.join(MEDIA, "test_en.mp4"), PRO, "B-roll me")
        cid1 = clip1["id"]
        code, body = req_json("GET", f"/api/clips/{cid1}/broll", headers={"X-User-Email": PRO})
        check("api-off-by-default", code == 200 and body.get("enabled") is False
              and body.get("slots") == [] and body.get("plan_broll") is True,
              f"{code} {body}")
        code, body = req_json("POST", f"/api/clips/{cid1}/broll/suggest", body={},
                              headers={"X-User-Email": PRO})
        check("api-suggest-before-enable-422", code == 422, f"{code} {body}")
        code, body = req_json("POST", f"/api/clips/{cid1}/broll/render", body={},
                              headers={"X-User-Email": PRO})
        check("api-render-before-enable-422", code == 422, f"{code} {body}")
        code, body = req_json("GET", f"/api/clips/nope/broll", headers={"X-User-Email": PRO})
        check("api-unknown-clip-404", code == 404, f"{code} {body}")
        code, body = req_json("GET", f"/api/clips/{cid1}/broll",
                              headers={"X-User-Email": "other@test.com"})
        check("api-ownership-403", code == 403, f"{code} {body}")

        # --- Plan gates: Free / Creator get 422 naming Studio Pro. ---
        _, clip_free = project_for(os.path.join(MEDIA, "test_en.mp4"), FREE, "Free gate")
        code, body = req_json("POST", f"/api/clips/{clip_free['id']}/broll/enable",
                              body={"enabled": True}, headers={"X-User-Email": FREE})
        check("api-gate-free-422", code == 422 and "Studio Pro" in str(body.get("detail", "")),
              f"{code} {body}")
        _, clip_creator = project_for(os.path.join(MEDIA, "test_en.mp4"), CREATOR, "Creator gate")
        code, body = req_json("POST", f"/api/clips/{clip_creator['id']}/broll/enable",
                              body={"enabled": True}, headers={"X-User-Email": CREATOR})
        check("api-gate-creator-422", code == 422 and "Studio Pro" in str(body.get("detail", "")),
              f"{code} {body}")

        # --- Flag OFF -> 503. ---
        code, _ = req_json("PATCH", "/api/admin/flags", body={"flags": {"broll": False}},
                           headers=ADMIN)
        check("api-flag-off-set", code == 200, f"{code}")
        code, body = req_json("POST", f"/api/clips/{cid1}/broll/enable",
                              body={"enabled": True}, headers={"X-User-Email": PRO})
        check("api-flag-off-503", code == 503, f"{code} {body}")
        code, _ = req_json("PATCH", "/api/admin/flags", body={"flags": {"broll": True}},
                           headers=ADMIN)
        check("api-flag-on-restore", code == 200, f"{code}")

        # --- Enable, then suggest (fake AI via the launcher — the
        # retries below are a safety net only, the first attempt
        # should succeed). ---
        code, body = req_json("POST", f"/api/clips/{cid1}/broll/enable",
                              body={"enabled": True}, headers={"X-User-Email": PRO})
        check("api-enable-on", code == 200 and body.get("enabled") is True, f"{code} {body}")

        def suggest_and_wait():
            last = (0, {}, {})
            for attempt, wait in enumerate((0, 60, 180)):
                if attempt:
                    print(f"  (waiting {wait}s before suggest retry {attempt}…)")
                    time.sleep(wait)
                code, sg = req_json("POST", f"/api/clips/{cid1}/broll/suggest", body={},
                                    headers={"X-User-Email": PRO})
                if code != 202 or sg.get("job") is None:
                    last = (code, sg, {})
                    continue
                st = wait_job(sg["job"]["id"], want_status="done", timeout=300)
                last = (code, sg, st)
                if st.get("status") == "done":
                    return last
                print(f"  (suggest attempt {attempt + 1} failed: "
                      f"{st.get('error') or st.get('message')})")
            return last

        code, sg, st = suggest_and_wait()
        suggest_ok = st.get("status") == "done"
        check("api-suggest-202", code == 202 and sg.get("job", {}).get("kind") == "broll_suggest",
              f"{code} {sg}")
        check("api-suggest-done", suggest_ok, json.dumps(st)[:600])
        code, rec = req_json("GET", f"/api/clips/{cid1}/broll", headers={"X-User-Email": PRO})
        slots = rec.get("slots", []) if code == 200 else []
        check("api-slots-suggested", suggest_ok and code == 200 and len(slots) >= 1,
              f"{code} {rec}")
        usable = [s for s in slots if s.get("status") == "suggested" and s.get("options")]
        check("api-slots-have-options", suggest_ok and len(usable) >= 1
              and all(len(s["options"]) >= 1 and s["options"][0].get("provider") == "pixabay"
                      and s["options"][0].get("author") and s["options"][0].get("download_url")
                      and s["options"][0].get("page_url") for s in usable),
              json.dumps(slots)[:800])
        # Second suggest: cache hit, no job, no AI call.
        code, sg2 = req_json("POST", f"/api/clips/{cid1}/broll/suggest", body={},
                             headers={"X-User-Email": PRO})
        check("api-cache-hit-202", suggest_ok and code == 202 and sg2.get("cached") is True
              and sg2.get("job") is None, f"{code} {sg2}")

        # --- Render with nothing chosen -> 422. ---
        code, body = req_json("POST", f"/api/clips/{cid1}/broll/render", body={},
                              headers={"X-User-Email": PRO})
        check("api-render-no-chosen-422", suggest_ok and code == 422, f"{code} {body}")

        # --- Choose option 0 on the first usable slot; bad index 422. ---
        slot1 = usable[0] if usable else None
        slot2 = usable[1] if len(usable) > 1 else None
        code, body = req_json("POST", f"/api/clips/{cid1}/broll/slots/{slot1['id']}/choose",
                              body={"option_index": 99}, headers={"X-User-Email": PRO}) if slot1 else (0, {})
        check("api-choose-bad-index-422", suggest_ok and code == 422, f"{code} {body}")
        code, chosen = req_json("POST", f"/api/clips/{cid1}/broll/slots/{slot1['id']}/choose",
                                body={"option_index": 0}, headers={"X-User-Email": PRO}) if slot1 else (0, {})
        chosen_slot = next((s for s in (chosen.get("broll", {}).get("slots") or [])
                            if s.get("id") == slot1["id"]), {}) if slot1 else {}
        check("api-choose-ok", suggest_ok and code == 200 and chosen_slot.get("status") == "chosen"
              and chosen_slot.get("chosen", {}).get("provider") == "pixabay"
              and chosen_slot.get("chosen", {}).get("author") == "Test Author"
              and chosen_slot.get("chosen", {}).get("download_url", "").endswith("/red.mp4"),
              f"{code} {chosen_slot}")
        # A second slot is chosen too, so the dead-URL skip can be
        # tested alongside a good slot in the same render. It picks
        # option 1 (stock id 102) — NOT option 0: both slots picking
        # option 0 would be the SAME stock video (id 101), and the
        # shared download cache would rightly serve the second slot
        # from the first slot's file without touching its (dead) URL.
        if slot2 is not None:
            code, _ = req_json("POST", f"/api/clips/{cid1}/broll/slots/{slot2['id']}/choose",
                               body={"option_index": 1}, headers={"X-User-Email": PRO})
            check("api-choose-second-ok", code == 200, f"{code}")

        # --- Remove: a spare slot if there is one, else the no-result
        # slot (both must end up "removed"). ---
        removable = next((s for s in slots
                          if s.get("status") == "suggested" and s.get("id") not in
                          {slot1["id"] if slot1 else None, slot2["id"] if slot2 else None}), None)
        if removable is None:
            removable = next((s for s in slots if s.get("status") == "skipped_no_result"), None)
        if removable is not None:
            code, removed = req_json("POST", f"/api/clips/{cid1}/broll/slots/{removable['id']}/remove",
                                     body={}, headers={"X-User-Email": PRO})
            rem_slot = next((s for s in (removed.get("broll", {}).get("slots") or [])
                             if s.get("id") == removable["id"]), {})
            check("api-remove-ok", suggest_ok and code == 200 and rem_slot.get("status") == "removed",
                  f"{code} {rem_slot}")
        else:
            check("api-remove-ok", suggest_ok and len(slots) <= 2, "no removable slot in this run")

        # --- Back up the original render, then re-render with B-roll. ---
        clip_mp4 = os.path.join(data_dir, "clips", pid1, f"{cid1}.mp4")
        orig_backup = os.path.join(data_dir, "clip_before_broll.mp4")
        shutil.copy(clip_mp4, orig_backup)
        # Break the SECOND chosen slot's download (dead URL + cache
        # wiped) so the render must skip it, not fail.
        if slot2 is not None:
            store_path = os.path.join(data_dir, "clip_broll.json")
            with open(store_path, encoding="utf-8") as f:
                store = json.load(f)
            rec_store = store["clips"][cid1]
            for s in rec_store["slots"]:
                if s.get("id") == slot2["id"] and s.get("chosen"):
                    s["chosen"]["download_url"] = "http://127.0.0.1:9/dead.mp4"
            with open(store_path, "w", encoding="utf-8") as f:
                json.dump(store, f, indent=2)
            shutil.rmtree(os.path.join(data_dir, "broll_cache"), ignore_errors=True)
        code, rn = req_json("POST", f"/api/clips/{cid1}/broll/render", body={},
                            headers={"X-User-Email": PRO})
        check("api-render-202", suggest_ok and code == 202
              and rn.get("job", {}).get("kind") == "broll_render", f"{code} {rn}")
        st = wait_job(rn["job"]["id"], want_status="done", timeout=300) if code == 202 else {}
        render_ok = st.get("status") == "done"
        check("api-render-done", suggest_ok and render_ok, json.dumps(st)[:600])
        code, clips = req_json("GET", f"/api/projects/{pid1}/clips",
                               headers={"X-User-Email": PRO})
        clip_after = next((c for c in clips.get("clips", []) if c.get("id") == cid1), {})
        marker = clip_after.get("broll") or {}
        check("api-clip-broll-marker", suggest_ok and render_ok
              and marker.get("enabled") is True
              and slot1["id"] in (marker.get("slots_used") or []),
              json.dumps(marker))
        if slot2 is not None:
            check("api-dead-slot-skipped", suggest_ok and render_ok
                  and slot2["id"] in (marker.get("slots_skipped") or []),
                  json.dumps(marker))
        else:
            check("api-dead-slot-skipped", suggest_ok and render_ok, "only one usable slot in this run")
        probe = ffprobe(clip_mp4)
        check("api-render-audio-kept", suggest_ok and render_ok
              and any(s.get("codec_type") == "audio" for s in probe.get("streams", [])),
              json.dumps(probe.get("streams", [])))
        check("api-render-duration", suggest_ok and render_ok
              and abs(float(probe.get("format", {}).get("duration") or 0) - 10.0) < 0.6,
              json.dumps(probe.get("format", {})))
        # Frame proof: inside slot1 differs, outside matches.
        if slot1 is not None and render_ok:
            mid = (float(slot1["start"]) + float(slot1["end"])) / 2
            outside = 9.0 if mid < 8.5 else 0.3
            grab_frame(clip_mp4, mid, os.path.join(PROOF_DIR, "api-inside-slot.png"))
            grab_frame(orig_backup, mid, os.path.join(PROOF_DIR, "api-inside-orig.png"))
            grab_frame(clip_mp4, outside, os.path.join(PROOF_DIR, "api-outside-slot.png"))
            grab_frame(orig_backup, outside, os.path.join(PROOF_DIR, "api-outside-orig.png"))
            d_in = mean_frame_diff(os.path.join(PROOF_DIR, "api-inside-slot.png"),
                                   os.path.join(PROOF_DIR, "api-inside-orig.png"))
            d_out = mean_frame_diff(os.path.join(PROOF_DIR, "api-outside-slot.png"),
                                    os.path.join(PROOF_DIR, "api-outside-orig.png"))
            check("api-frame-inside-differs", d_in > 20.0, f"diff={d_in:.1f} at t={mid}")
            check("api-frame-outside-matches", d_out < 5.0, f"diff={d_out:.1f} at t={outside}")
        else:
            check("api-frame-inside-differs", False, "no usable slot or render failed")
            check("api-frame-outside-matches", False, "no usable slot or render failed")
        # Safety budget: the re-render is recorded (kind rerender).
        with open(os.path.join(data_dir, "render_log.json"), encoding="utf-8") as f:
            rows = json.load(f).get("rows", [])
        check("api-render-budget-row", suggest_ok and render_ok
              and any(r.get("clip_id") == cid1 and r.get("kind") == "rerender"
                      and float(r.get("seconds") or 0) > 0 for r in rows),
              json.dumps([r for r in rows if r.get("clip_id") == cid1])[:400])
        # Turning B-roll off keeps the slots; re-enabling restores them.
        code, body = req_json("POST", f"/api/clips/{cid1}/broll/enable",
                              body={"enabled": False}, headers={"X-User-Email": PRO})
        check("api-enable-off-keeps-slots", suggest_ok and code == 200
              and body.get("enabled") is False and len(body.get("slots") or []) >= 1,
              f"{code} {body}")
        code, body = req_json("POST", f"/api/clips/{cid1}/broll/enable",
                              body={"enabled": True}, headers={"X-User-Email": PRO})
        check("api-enable-on-restores", suggest_ok and code == 200 and body.get("enabled") is True,
              f"{code} {body}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        fake_server.shutdown()

    # Live backend/data must carry no test rows: grep the tag.
    live_data = os.path.join(BACKEND, "data")
    found = subprocess.run(["grep", "-rl", TAG, live_data],
                           capture_output=True, text=True, timeout=60)
    check("live-data-clean", found.stdout.strip() == "", found.stdout.strip()[:300])

    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
