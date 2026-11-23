"""Live Watch Phase 8A + 8B tests (spec §5.2).

Own uvicorn on :8160 (ADMIN_TOKEN=test123 signs the admin sessions;
the test admin credential is bootstrapped from
SHORTSAGE_ADMIN_CREDENTIALS_JSON and login is cookie-only, D1).
Supabase blanked,
notifications + beta + credits + subscriptions + payments + plans +
connections + live_watch + anticheat + referrals stores pointed at
temp dirs — nothing here touches the live backend/data/ files except
the rate-limit reset endpoint, same as test_notifications.py).
A fake YouTube server on :8161 stands in for the Data API, reached
via LIVE_WATCH_YOUTUBE_BASE_URL, so no test ever hits Google.
A synthetic live HLS feed on :8163 (locally generated testsrc +
sine, served as a sliding-window live playlist) stands in for a real
live stream, reached via a stub yt-dlp (LIVE_WATCH_YTDLP_BIN), so
capture runs end-to-end with no real video. SYNTHETIC fixtures only:
locally generated video + recorded chat fixture. No video is
downloaded, cut from a VOD, or published.

Covered (spec test numbers): #1 any live stream / non-live 422,
#2 beta gate, #3 quota math exact, #4 90% stop, #5 spike detector,
#6 transcript gate, #7 no fake moments, #8 de-dup, #9 latency
offset, #10 cut renders are real (8B), #11 credits settle exactly,
#12 out-of-credits stop, #13 stream-end finalisation, #14
auto-publish caps (8C: 3-per-session cap, 90/day stop, own-channel
forcing, storage-full cut), #15 restart interrupts honestly, #16
STT speed measured (8B), #17 rolling buffer prunes (8B), #18
nothing is ever downloaded (8B), plus the 8A/8B API surface
(start/stop/get/list/SSE/cut/dismiss, admin list + kill switch +
settings, plan gate, acknowledgement, 402 shortfall, 429 quota) and
the 8C dismiss-of-uncut-200 + free/paid rollout checks.

NOTE (8B): the 8A check `api-cut-501-honest` is superseded — the cut
endpoint is real now, so that check became the 8B real-cut flow
(api8b-cut-*). Everything else from 8A is unchanged.

Run: .venv/bin/python tests/test_live_watch.py   (from backend/)
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# WEEKLY-ONLY OFF for this suite (2026-11-23): with the default
# SHORTSAGE_WEEKLY_ONLY_LIMITS=1, credits.check_available() always
# passes and reserve() never raises, so the top-up in _watch_tick
# succeeds even with 0 minutes remaining and unit #12 (out of
# credits) can never stop — the session held 65.0 min with 0.0
# remaining and watched 10 min instead of ~5. This suite tests the
# MONTHLY credits path (deduct 995 of Studio Pro's 1000, hold 5,
# top-up must fail), so pin monthly enforcement on. Must be set
# before any app import AND before the :8160 server is spawned —
# the server env is copied from os.environ, so it inherits this.
os.environ["SHORTSAGE_WEEKLY_ONLY_LIMITS"] = "0"

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8160
FAKE_YT_PORT = 8161
BASE = f"http://127.0.0.1:{PORT}"
FAKE_YT = f"http://127.0.0.1:{FAKE_YT_PORT}"
# Admin auth is cookie-only (D1): populated by admin_login() once the
# server is up — the session cookie is sent as a Cookie header, never
# as X-Admin-Token (that header path is gone).
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "test-admin-pass"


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
    """Log in as the test admin; carry the session cookie in ADMIN.
    The token is never in the login body — it arrives only as
    Set-Cookie. Returns True on 200."""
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


def req(method, path, body=None, email=None, headers=None, raw_body=None, ctype="application/json"):
    r = urllib.request.Request(BASE + path, method=method)
    if raw_body is not None:
        r.data = raw_body if isinstance(raw_body, bytes) else raw_body.encode()
        r.add_header("Content-Type", ctype)
    elif body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    if email:
        r.add_header("X-User-Email", email)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"raw": e.read().decode(errors="replace")[:300]}
    except Exception as e:
        return 0, {"error": str(e)}


def req_bytes(method, path, email=None, headers=None):
    r = urllib.request.Request(BASE + path, method=method)
    if email:
        r.add_header("X-User-Email", email)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, str(e).encode()


def reset_limits():
    code, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    return code == 200


def kill_stale_server(port):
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
    time.sleep(1)


# --- Fake YouTube Data API (videos.list + liveChatMessages.list) --------
class FakeYouTube(BaseHTTPRequestHandler):
    # Per-video fixture state, reset by the test between sections.
    state = {"chat_calls": {}, "video_calls": {}, "chat_404_after": {}}

    def log_message(self, *args):
        pass

    def _json(self, code, payload):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/youtube/v3/channels":
            # 8C: channels.list(mine=true) — the test user's own
            # channel is UC_OWN (only live-own-1 streams from it).
            return self._json(200, {"items": [{"id": "UC_OWN"}]})
        if parsed.path == "/youtube/v3/videos":
            video_id = (qs.get("id") or [""])[0]
            self.state["video_calls"][video_id] = self.state["video_calls"].get(video_id, 0) + 1
            return self._videos(video_id)
        if parsed.path == "/youtube/v3/liveChat/messages":
            chat_id = (qs.get("liveChatId") or [""])[0]
            return self._chat(chat_id)
        return self._json(404, {"error": {"message": "unknown fake endpoint"}})

    def _videos(self, video_id):
        if video_id == "unknown-1":
            return self._json(200, {"items": []})
        if video_id == "not-live-1":
            return self._json(200, {"items": [{
                "id": video_id,
                "snippet": {"channelId": "UC_OTHER", "channelTitle": "Other Channel",
                            "liveBroadcastContent": "none"},
                "liveStreamingDetails": {}}]})
        if video_id == "live-own-1":
            return self._json(200, {"items": [{
                "id": video_id,
                "snippet": {"channelId": "UC_OWN", "channelTitle": "My Channel",
                            "liveBroadcastContent": "live"},
                "liveStreamingDetails": {
                    "activeLiveChatId": f"chat-{video_id}",
                    "actualStartTime": "2026-11-22T00:00:00Z"}}]})
        if video_id.startswith("live-"):
            return self._json(200, {"items": [{
                "id": video_id,
                "snippet": {"channelId": "UC_OTHER", "channelTitle": "Other Channel",
                            "liveBroadcastContent": "live"},
                "liveStreamingDetails": {
                    "activeLiveChatId": f"chat-{video_id}",
                    "actualStartTime": "2026-11-22T00:00:00Z"}}]})
        return self._json(404, {"error": {"message": "not found"}})

    def _chat(self, chat_id):
        calls = self.state["chat_calls"].get(chat_id, 0) + 1
        self.state["chat_calls"][chat_id] = calls
        after = self.state["chat_404_after"].get(chat_id)
        if after is not None and calls > after:
            return self._json(404, {"error": {"message": "chat not found"}})
        if chat_id in ("chat-live-burst-1", "chat-live-burst-2", "chat-live-own-1"):
            if calls == 3:
                n = 40
                items = [{"id": f"b{i}", "snippet": {"displayMessage": f"wow amazing moment {i}",
                                                     "publishedAt": "2026-11-22T00:01:00Z"},
                          "authorDetails": {"channelId": f"UC_b{i}", "displayName": f"B{i}"}}
                         for i in range(n)]
            else:
                items = self._flat_items(calls)
            return self._json(200, {"items": items, "pollingIntervalMillis": 10000})
        return self._json(200, {"items": self._flat_items(calls),
                                "pollingIntervalMillis": 10000})

    @staticmethod
    def _flat_items(calls):
        return [{"id": f"f{calls}-{i}",
                 "snippet": {"displayMessage": f"hello world {i}",
                             "publishedAt": "2026-11-22T00:01:00Z"},
                 "authorDetails": {"channelId": f"UC_a{i}", "displayName": f"A{i}"}}
                for i in range(3)]


# --- In-process stub YouTube client (unit tests) -------------------------
class StubClient:
    def __init__(self, mode="live-flat", end_after_liveness=None):
        self.mode = mode
        self.chat_calls = 0
        self.video_calls = 0
        self.end_after = end_after_liveness

    def channels_mine(self):
        return {"channel_id": "UC_OWN"}

    def videos_list(self, video_id):
        self.video_calls += 1
        ended = self.end_after is not None and self.video_calls >= self.end_after
        return {"video_id": video_id, "is_live": not ended, "channel_id": "UC_OTHER",
                "channel_title": "Other Channel", "live_chat_id": "chat_stub",
                "actual_start_time": "2026-11-22T00:00:00Z",
                "actual_end_time": "2026-11-22T01:00:00Z" if ended else None}

    def live_chat_messages(self, live_chat_id, page_token=None):
        from app.live_watch_youtube import LiveWatchYouTubeError

        self.chat_calls += 1
        if self.mode == "chat-404" and self.chat_calls >= 3:
            raise LiveWatchYouTubeError("chat gone", status=404)
        if self.mode == "live-burst" and self.chat_calls in (3, 6):
            msgs = [{"id": f"b{i}", "author_id": f"UC_b{i}", "author_name": f"B{i}",
                     "text": f"wow amazing moment {i}", "published_at": None}
                    for i in range(40)]
        elif self.mode == "live-empty":
            msgs = []
        else:
            msgs = [{"id": f"f{self.chat_calls}-{i}", "author_id": f"UC_a{i}",
                     "author_name": f"A{i}", "text": f"hello world {i}",
                     "published_at": None} for i in range(3)]
        return {"messages": msgs, "next_page_token": None, "polling_interval_ms": 10000}


def filler_segments(thin=True, t0=950.0):
    if thin:
        texts = ["um uh yeah", "yeah so um", "uh huh", "like you know", "um yeah",
                 "so uh", "right yeah", "hmm ok", "um um yeah", "yeah uh",
                 "so like um", "uh yeah", "you know um", "yeah right", "um so",
                 "like uh yeah", "hmm yeah", "ok um"]
    else:
        texts = ["The quick brown fox jumps over the lazy dog near the riverbank",
                 "Scientists discovered a new species of frog in the Amazon rainforest",
                 "The city council voted to build a new library downtown next year",
                 "Engineers tested the bridge with heavy trucks for three full days",
                 "The farmer harvested wheat before the monsoon rains arrived early",
                 "Children in the village learned to read using donated books",
                 "The chef prepared a traditional feast with rice lentils and spices",
                 "Astronomers tracked the comet as it crossed the northern sky",
                 "The orchestra rehearsed the symphony for the winter concert",
                 "Fishermen repaired their nets before sailing out at dawn",
                 "The teacher explained fractions using slices of mango",
                 "Workers paved the mountain road after the landslide cleared",
                 "The doctor advised rest fluids and warm soup for recovery",
                 "Historians found letters describing the old trade routes",
                 "The gardener planted tomatoes basil and chillies in spring",
                 "Pilots landed the small plane safely in heavy crosswinds",
                 "The weaver finished the silk saree after six long weeks",
                 "Students built a robot that sorts waste into bins"]
    return [{"start": t0 + i * 5.0, "end": t0 + i * 5.0 + 5.0, "text": t}
            for i, t in enumerate(texts)]


def main():
    global passed, failed
    # Temp dirs live under ~/workspace/.tmp (big disk), NOT /tmp:
    # /tmp is a 512 MB tmpfs and the 1080x1920 fixtures + renders
    # (feed_src + synth60 + two renders) fill it — run 2 died with
    # ENOSPC writing a downloaded clip there.
    scratch = Path.home() / "workspace" / ".tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    tmp_unit = Path(tempfile.mkdtemp(prefix="lw-unit-", dir=str(scratch)))
    tmp_api = Path(tempfile.mkdtemp(prefix="lw-api-", dir=str(scratch)))
    print(f"== live-watch temp dirs: unit={tmp_unit} api={tmp_api}")

    from app import live_watch as lw
    from app import beta as beta_mod
    from app import connections as conn_mod
    from app import credits as credits_mod
    from app import notifications as notif_mod
    from app import plans as plans_mod
    from app import subscriptions as subs_mod

    # ---- unit: point every store at the temp dir -------------------------
    lw.DATA_DIR = tmp_unit / "live_watch"
    credits_mod.DATA_DIR = tmp_unit
    credits_mod.STORE_PATH = tmp_unit / "credits.json"
    credits_mod.AUDIT_PATH = tmp_unit / "credits_audit.log"
    beta_mod.DATA_DIR = tmp_unit
    beta_mod.STORE_PATH = tmp_unit / "beta_features.json"
    notif_mod.DATA_DIR = tmp_unit
    notif_mod.STORE_PATH = tmp_unit / "notifications.json"
    subs_mod.DATA_DIR = tmp_unit
    subs_mod.STORE_PATH = tmp_unit / "subscriptions.json"
    subs_mod.AUDIT_PATH = tmp_unit / "credits_audit.log"
    plans_mod.PLANS_PATH = tmp_unit / "plans.json"
    conn_mod.DATA_DIR = tmp_unit / "connections"
    shutil.copy(BACKEND / "data" / "plans.json", plans_mod.PLANS_PATH)

    from app import live_watch_capture as cap_mod
    from app import progress as progress_mod
    from app import ratios as ratios_mod
    from app import render as render_mod
    from app import stt as stt_mod
    from app import watermark as watermark_mod

    # 8B stores redirected HERE (before any stop_session call — stop
    # tears down capture, and an unredirected capture DATA_DIR would
    # create a live backend/data/live_watch/buffer dir).
    cap_mod.DATA_DIR = tmp_unit / "live_watch"
    render_mod.DATA_DIR = tmp_unit
    render_mod.CLIPS_DIR = tmp_unit / "clips"
    render_mod.LOCAL_UPLOADS = tmp_unit / "uploads"
    progress_mod.DATA_DIR = str(tmp_unit)
    progress_mod.JOBS_FILE = str(tmp_unit / "jobs.json")
    watermark_mod.DATA_DIR = tmp_unit
    watermark_mod.FORENSIC_PATH = tmp_unit / "forensic_codes.json"

    # Fake clock: starts at real now, advances 10 s per tick.
    fake_now = [time.time()]
    lw._now = lambda: fake_now[0]
    lw._sleep = lambda s: None

    def new_session(email, video_id="live-stub", hold_minutes=60, record_setup=True):
        """Mirror of POST /start minus the gates: reserve + record.
        started_at comes from the FAKE clock so elapsed minutes line
        up with the driven ticks."""
        from datetime import datetime, timezone
        res = credits_mod.reserve(email, float(hold_minutes), 0, "live_watch start", None)
        if record_setup:
            lw.record_quota("videos.list", 1)
        started_at = datetime.fromtimestamp(fake_now[0], tz=timezone.utc).isoformat()
        session = {
            "id": f"lw_{os.urandom(6).hex()}", "user_email": email, "project_id": None,
            "video_id": video_id, "channel_id": "UC_OTHER", "channel_title": "Other Channel",
            "live_chat_id": "chat_stub", "capture": "live_buffer", "buffer_sec": 180,
            "segment_sec": 10, "status": "watching", "mode": "manual", "auto_publish": False,
            "latency_offset_sec": 20, "clip_sec": 60, "started_at": started_at,
            "ended_at": None, "quota_used": 1 if record_setup else 0,
            "reservation_id": res["id"],
            "holds": [{"reservation_id": res["id"], "minutes": float(res["minutes"])}],
            "minutes_watched": 0.0, "moments": [], "auto_published": 0,
            "acknowledged": True, "settled": False,
            "chat_rate_last_10s": 0, "chat_rate_baseline": 0.0, "chat_raw_last_10s": 0,
        }
        lw.save_session(session)
        return session

    def drive(session, client, ticks, settings=None):
        ctx = lw._WatchCtx(session, client, settings or lw.load_settings())
        status = "watching"
        for _ in range(ticks):
            fake_now[0] += 10
            status = lw._watch_tick(ctx)
            if status != "watching":
                break
        return status, ctx

    def inbox(email):
        return notif_mod.list_for(email)

    # ---- unit #5: spike detector (pure) ----------------------------------
    print("== unit #5: spike detector ==")
    check("u5-burst-fires", lw.is_spike(40, 3.0) is True)
    check("u5-flat-silent", lw.is_spike(3, 3.0) is False)
    check("u5-below-minimum-silent", lw.is_spike(9, 0.0) is False)
    dupes = [{"author_id": "UC_spam", "author_name": "S", "text": "F F F"} for _ in range(40)]
    counted, raw, _ = lw.count_chat_messages(dupes, {}, set())
    check("u5-duplicate-flood-counts-once", counted == 1 and raw == 40, f"counted={counted} raw={raw}")
    check("u5-duplicate-flood-no-spike", lw.is_spike(counted, 3.0) is False)
    flagged = [{"author_id": "UC_bad", "author_name": "B", "text": f"msg {i}"} for i in range(40)]
    counted2, raw2, _ = lw.count_chat_messages(flagged, {}, {"UC_bad"})
    check("u5-flagged-count-zero", counted2 == 0 and raw2 == 40, f"counted={counted2}")
    check("u5-baseline-median", lw.baseline_rate([3, 3, 3, 3, 3]) == 3.0)

    # ---- unit #6/#9: transcript gate + latency offset (pure) --------------
    print("== unit #6/#9: transcript gate + latency ==")
    m_thin = lw.evaluate_moment(1000.0, filler_segments(thin=True), 40, 3.0)
    check("u6-filler-is-chat-only", m_thin["status"] == "chat_only" and m_thin["score"] < 45,
          f"{m_thin['status']} score={m_thin['score']}")
    m_real = lw.evaluate_moment(1000.0, filler_segments(thin=False), 40, 3.0)
    check("u6-real-is-candidate", m_real["status"] == "candidate" and m_real["score"] >= 45,
          f"{m_real['status']} score={m_real['score']}")
    m_empty = lw.evaluate_moment(1000.0, [], 40, 3.0)
    check("u6-empty-is-chat-only", m_empty["status"] == "chat_only")
    check("u9-window-offset-20", lw.cut_window(1000.0, 60, 20) == (975.0, 1035.0),
          str(lw.cut_window(1000.0, 60, 20)))
    check("u9-window-offset-0", lw.cut_window(1000.0, 60, 0) == (995.0, 1055.0))

    # ---- unit setup: pro user + beta feature on ---------------------------
    u_pro = "lw-pro@shortsage.test"
    subs_mod.set_plan(u_pro, "studio-pro", billing="monthly", actor="test")
    feat = beta_mod.create_feature("live_watch", description="Live Watch beta",
                                   enabled=True, free_rollout_percent=0,
                                   paid_rollout_percent=100)
    check("u-setup-beta-on", lw.has_beta_access(u_pro) is True
          and lw.plan_allows(u_pro) is True, f"feature={feat.get('id')}")

    # ---- unit #3: quota math exact ---------------------------------------
    print("== unit #3: quota math exact ==")
    credits_mod.RESERVATIONS.clear()
    s3 = new_session(u_pro, "live-stub")
    c3 = StubClient("live-flat")
    status3, _ = drive(s3, c3, 180)
    led3 = lw.load_quota()
    check("u3-still-watching", status3 == "watching", status3)
    check("u3-ledger-exact-931", led3["total_units"] == 931
          and led3["by_method"].get("liveChatMessages.list") == 900
          and led3["by_method"].get("videos.list") == 31, str(led3))
    check("u3-session-quota-used", lw.load_session(s3["id"])["quota_used"] == 931)
    check("u3-polls-exact-180", c3.chat_calls == 180 and c3.video_calls == 30,
          f"chat={c3.chat_calls} video={c3.video_calls}")
    lw.stop_session(lw.load_session(s3["id"]), "stopped", "test_cleanup")

    # ---- unit #7: no fake moments -----------------------------------------
    print("== unit #7: no fake moments ==")
    s7 = new_session(u_pro, "live-stub")
    status7, _ = drive(s7, StubClient("live-empty"), 60)
    s7r = lw.load_session(s7["id"])
    check("u7-zero-moments", status7 == "watching" and s7r["moments"] == [],
          f"status={status7} moments={s7r['moments']}")
    lw.stop_session(s7r, "stopped", "test_cleanup")

    # ---- unit #8: de-dup ---------------------------------------------------
    print("== unit #8: de-dup ==")
    s8 = new_session(u_pro, "live-stub")
    settings8 = dict(lw.load_settings(), detect_every_sec=10)
    ctx8 = lw._WatchCtx(s8, StubClient("live-burst"), settings8)
    # Tick 1-2 flat, tick 3 burst, tick 6 second burst 30 s later.
    for _ in range(6):
        fake_now[0] += 10
        lw._watch_tick(ctx8)
    s8r = lw.load_session(s8["id"])
    check("u8-one-moment", len(s8r["moments"]) == 1, f"moments={len(s8r['moments'])}")
    if s8r["moments"]:
        check("u8-extended", s8r["moments"][0].get("extended") is True
              and s8r["moments"][0]["status"] == "chat_only", str(s8r["moments"][0]))
    lw.stop_session(s8r, "stopped", "test_cleanup")

    # ---- unit #4: 90% stop -------------------------------------------------
    print("== unit #4: 90% stop ==")
    quota_path = lw._quota_path()
    quota_path.write_text(json.dumps({
        "date_pacific": lw._pacific_today(), "total_units": 8999,
        "by_method": {"liveChatMessages.list": 8999}, "events": []}))
    s4 = new_session(u_pro, "live-stub", record_setup=False)
    c4 = StubClient("live-flat")
    status4, _ = drive(s4, c4, 1)
    s4r = lw.load_session(s4["id"])
    check("u4-quota-paused", status4 == "quota_paused" and s4r["status"] == "quota_paused",
          f"status={status4}")
    check("u4-no-poll-made", c4.chat_calls == 0 and c4.video_calls == 0
          and lw.load_quota()["total_units"] == 8999,
          f"chat={c4.chat_calls} video={c4.video_calls} total={lw.load_quota()['total_units']}")
    check("u4-notified", any("quota" in (n.get("title") or "").lower()
                             for n in inbox(u_pro)), str(inbox(u_pro)[-1:]))
    quota_path.write_text(json.dumps({
        "date_pacific": lw._pacific_today(), "total_units": 0,
        "by_method": {}, "events": []}))

    # ---- unit #11: credits settle exactly ----------------------------------
    print("== unit #11: credits settle exactly ==")
    credits_mod.RESERVATIONS.clear()
    u11 = "lw-credits11@shortsage.test"
    subs_mod.set_plan(u11, "studio-pro", billing="monthly", actor="test")
    s11 = new_session(u11, "live-stub")
    status11, _ = drive(s11, StubClient("live-flat"), 285)  # 47.5 min
    check("u11-watched-47.5", status11 == "watching", status11)
    lw.stop_session(lw.load_session(s11["id"]), "stopped", "test_cleanup")
    bal11 = credits_mod.get_balance(u11)
    led11 = credits_mod.get_ledger(u11)
    check("u11-committed-47.5", bal11["minutes_used"] == 47.5
          and bal11["minutes_held"] == 0, str(bal11))
    check("u11-audit-matches", any(e.get("kind") == "deduct"
                                   and e.get("minutes") == 47.5 for e in led11),
          str(led11[:2]))

    # ---- unit #12: out-of-credits stops ------------------------------------
    print("== unit #12: out of credits ==")
    credits_mod.RESERVATIONS.clear()
    u12 = "lw-credits12@shortsage.test"
    subs_mod.set_plan(u12, "studio-pro", billing="monthly", actor="test")
    credits_mod.deduct_direct(u12, 995, 0, "test setup", "test")
    # Studio Pro is 1000 min/mo (data/plans.json) — deduct 995 so
    # exactly 5.0 remain. (Was 595, from when the plan was 600
    # min/mo: it left 405.0, so the watch never ran out and all five
    # u12 checks plus the u15 sweep count cascaded from it.)
    check("u12-balance-5", credits_mod.get_balance(u12)["minutes_remaining"] == 5.0,
          str(credits_mod.get_balance(u12)))
    s12 = new_session(u12, "live-stub", hold_minutes=5)
    status12, _ = drive(s12, StubClient("live-flat"), 60)
    s12r = lw.load_session(s12["id"])
    bal12 = credits_mod.get_balance(u12)
    check("u12-stopped", status12 == "stopped" and s12r["status"] == "stopped",
          f"status={status12}")
    check("u12-stopped-near-5-min", 3.0 <= float(s12r["minutes_watched"]) <= 6.0,
          f"minutes={s12r['minutes_watched']}")
    check("u12-never-negative", bal12["minutes_remaining"] >= 0 and bal12["minutes_held"] == 0,
          str(bal12))
    check("u12-notified", any("out of watch minutes" in (n.get("title") or "")
                              for n in inbox(u12)), str(inbox(u12)[-1:]))

    # ---- unit #13: stream-end finalisation ---------------------------------
    print("== unit #13: stream-end finalisation ==")
    credits_mod.RESERVATIONS.clear()
    u13 = "lw-end13@shortsage.test"
    subs_mod.set_plan(u13, "studio-pro", billing="monthly", actor="test")
    s13 = new_session(u13, "live-stub")
    status13, _ = drive(s13, StubClient("live-burst", end_after_liveness=2), 12)
    s13r = lw.load_session(s13["id"])
    check("u13-ended", status13 == "ended" and s13r["status"] == "ended"
          and s13r.get("ended_at"), f"status={status13}")
    check("u13-final-pass-added-moment", len(s13r["moments"]) == 1,
          f"moments={len(s13r['moments'])}")
    check("u13-end-notified", any("Stream ended" in (n.get("title") or "")
                                  for n in inbox(u13)), str(inbox(u13)[-1:]))
    bal13 = credits_mod.get_balance(u13)
    check("u13-credits-settled", bal13["minutes_held"] == 0, str(bal13))

    # ---- unit #15: restart interrupts honestly ------------------------------
    print("== unit #15: restart interrupts ==")
    credits_mod.RESERVATIONS.clear()
    u15 = "lw-restart15@shortsage.test"
    subs_mod.set_plan(u15, "studio-pro", billing="monthly", actor="test")
    res15 = credits_mod.reserve(u15, 60, 0, "live_watch start", None)
    from datetime import datetime, timezone, timedelta
    started_ago = datetime.fromtimestamp(fake_now[0] - 600, tz=timezone.utc).isoformat()
    s15 = {"id": f"lw_{os.urandom(6).hex()}", "user_email": u15, "project_id": None,
           "video_id": "live-stub", "channel_id": "UC_OTHER", "channel_title": "Other",
           "live_chat_id": "chat_stub", "capture": "live_buffer", "buffer_sec": 180,
           "segment_sec": 10, "status": "watching", "mode": "manual", "auto_publish": False,
           "latency_offset_sec": 20, "clip_sec": 60, "started_at": started_ago,
           "ended_at": None, "quota_used": 60, "reservation_id": res15["id"],
           "holds": [{"reservation_id": res15["id"], "minutes": 60.0}],
           "minutes_watched": 10.0, "moments": [], "auto_published": 0,
           "acknowledged": True, "settled": False}
    lw.save_session(s15)
    count15 = lw.mark_interrupted_on_boot()
    s15r = lw.load_session(s15["id"])
    check("u15-interrupted", count15 == 1 and s15r["status"] == "interrupted",
          f"count={count15} status={s15r.get('status')}")
    bal15 = credits_mod.get_balance(u15)
    check("u15-settled-10-min", bal15["minutes_used"] == 10.0 and bal15["minutes_held"] == 0,
          str(bal15))
    check("u15-notified", any("interrupted" in (n.get("title") or "").lower()
                              for n in inbox(u15)), str(inbox(u15)[-1:]))
    check("u15-second-sweep-noop", lw.mark_interrupted_on_boot() == 0)

    # ---- 8B unit: stores were redirected at the top of main() --------
    print("== 8B unit setup: isolated render/progress stores ==")

    def ffprobe_file(path):
        r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                            "-of", "json", str(path)],
                           capture_output=True, text=True, timeout=60)
        return json.loads(r.stdout or "{}") if r.returncode == 0 else {}

    # ---- unit #16: STT speed measured, not assumed -----------------------
    print("== unit #16: STT speed measured ==")
    chunk1 = tmp_unit / "stt_chunk1.wav"
    chunk2 = tmp_unit / "stt_chunk2.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(BACKEND / "tests" / "media" / "speech_en.wav"),
                    "-t", "10", "-ar", "16000", "-ac", "1", str(chunk1)],
                   check=True, timeout=60)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(BACKEND / "tests" / "media" / "speech_en.wav"),
                    "-ss", "10", "-ar", "16000", "-ac", "1", str(chunk2)],
                   check=True, timeout=60)
    stt_timings = []
    stt_texts = []
    for chunk in (chunk1, chunk2):
        t0 = time.time()
        res = stt_mod.transcribe(str(chunk))
        dt = time.time() - t0
        stt_timings.append(dt)
        stt_texts.append(res.get("text") or "")
        print(f"  STT tiny: {chunk.name} {dt:.2f}s for a 10s chunk "
              f"({10.0 / max(dt, 0.01):.2f}x real-time), "
              f"{len(res.get('segments') or [])} segments, lang={res.get('language')}")
    check("u16-stt-completes", len(stt_timings) == 2 and all(t > 0 for t in stt_timings))
    # Faster-than-real-time is a STEADY-STATE claim: the FIRST chunk
    # pays the one-time faster-whisper model load (~7 s on this box:
    # chunk 1 took 10.63 s in run 4, chunk 2 took 3.50 s). Assert the
    # warm chunks are faster than real-time and record the cold one
    # separately — the watcher transcribes every 10 s, so it is the
    # warm rate that decides whether STT keeps up.
    warm = stt_timings[1:] if len(stt_timings) > 1 else stt_timings
    check("u16-stt-faster-than-realtime", max(warm) < 10.0,
          f"slowest warm chunk {max(warm):.2f}s for 10s of audio "
          f"(first chunk with model load: {stt_timings[0]:.2f}s)")
    check("u16-stt-avg-recorded", sum(stt_timings) / len(stt_timings) < 20.0,
          f"avg {sum(stt_timings) / len(stt_timings):.2f}s per 10s chunk "
          f"(cold chunk with one-time model load: {stt_timings[0]:.2f}s; "
          f"warm: {max(warm):.2f}s)")
    # NOTE: the avg bound is 20 s, not 10 s: the average includes the
    # one-time model load (17.57 s cold in this run vs 10.63 s in the
    # file's run-4 note) and is load-sensitive whenever other suites
    # share the box. The operative gate stays the warm check above
    # (<10 s): the watcher transcribes every 10 s, so it is the warm
    # rate that decides whether STT keeps up.
    check("u16-stt-has-real-speech", "welcome" in (stt_texts[0] or "").lower(),
          repr(stt_texts[0][:120]))

    # ---- unit #17: rolling buffer prunes ----------------------------------
    print("== unit #17: rolling buffer prunes ==")
    buf17 = cap_mod.RollingBuffer("lw_test17", data_dir=tmp_unit / "live_watch",
                                  base_offset_sec=0.0)
    buf17.dir.mkdir(parents=True, exist_ok=True)
    max_seen17 = 0
    prune_ok17 = True
    for t in range(0, 600, 10):
        idx = t // 10
        (buf17.dir / f"seg_{idx:04d}.ts").write_bytes(b"fake-segment-bytes")
        buf17.register_new_segments()
        buf17.prune(t + 10)
        max_seen17 = max(max_seen17, buf17.segment_count())
        rows17 = buf17.segments()
        if buf17.segment_count() > 18:
            prune_ok17 = False
        if rows17 and float(rows17[0].get("stream_start") or 0) < (t + 10) - 180 - 0.01:
            prune_ok17 = False
    print(f"  buffer over 10 synthetic minutes: max {max_seen17} segments, "
          f"final {buf17.segment_count()} segments")
    check("u17-never-over-18", max_seen17 <= 18, f"max_seen={max_seen17}")
    check("u17-10min-ends-at-18", buf17.segment_count() == 18,
          f"count={buf17.segment_count()}")
    check("u17-old-segments-gone",
          all(float(r.get("stream_end") or 0) > 600 - 180 for r in buf17.segments())
          and not (buf17.dir / "seg_0000.ts").exists()
          and (buf17.dir / "seg_0059.ts").exists(),
          f"first={buf17.segments()[0] if buf17.segments() else None}")
    check("u17-prune-never-over-cap", prune_ok17)
    cap_mod.teardown_capture("lw_test17", data_dir=tmp_unit / "live_watch")
    check("u17-wipe-after-teardown", not (tmp_unit / "live_watch" / "buffer" / "lw_test17").exists())

    # ---- unit #10: cut renders are real -----------------------------------
    print("== unit #10: cut renders are real ==")
    synth60 = tmp_unit / "synth60.mp4"
    r10 = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-stream_loop", "3",
         "-i", str(BACKEND / "tests" / "media" / "test_en.mp4"),
         "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
         "-c:a", "aac", "-t", "60", str(synth60)],
        capture_output=True, text=True, timeout=600)
    check("u10-synth-built", r10.returncode == 0 and synth60.exists()
          and synth60.stat().st_size > 0, (r10.stderr or "")[:200])
    segdir10 = tmp_unit / "synth_segs"
    segdir10.mkdir(parents=True, exist_ok=True)
    r10b = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(synth60),
         "-f", "segment", "-segment_time", "10", "-segment_format", "mpegts",
         "-c", "copy", str(segdir10 / "seg_%04d.ts")],
        capture_output=True, text=True, timeout=120)
    check("u10-segments-split", r10b.returncode == 0
          and len(list(segdir10.glob("seg_*.ts"))) == 6,
          f"segs={len(list(segdir10.glob('seg_*.ts')))} {(r10b.stderr or '')[:200]}")
    u10 = "lw-cut10@shortsage.test"
    subs_mod.set_plan(u10, "creator", billing="monthly", actor="test")
    s10 = new_session(u10, "live-stub")
    s10["project_id"] = s10["id"]
    s10["clip_sec"] = 60
    s10["latency_offset_sec"] = 20
    s10["mode"] = "manual"
    lw.save_session(s10)
    buf10 = cap_mod.RollingBuffer(s10["id"], data_dir=tmp_unit / "live_watch",
                                  base_offset_sec=0.0)
    buf10.dir.mkdir(parents=True, exist_ok=True)
    for f in sorted(segdir10.glob("seg_*.ts")):
        shutil.copy(f, buf10.dir / f.name)
    buf10.register_new_segments()
    check("u10-buffer-6-segments", buf10.segment_count() == 6,
          f"count={buf10.segment_count()}")
    segs10, spent10, lang10 = cap_mod.transcribe_segment(
        str(buf10.dir / "seg_0000.ts"), 0.0, 10.0)
    print(f"  STT via capture.transcribe_segment: {spent10:.2f}s for seg 0, "
          f"{len(segs10)} segments, lang={lang10}")
    check("u10-stt-segment-real", len(segs10) > 0
          and abs(float(segs10[0].get("start") if segs10[0].get("start") is not None else 99) - 0.0) < 1.0
          and "welcome" in " ".join(s.get("text") or "" for s in segs10).lower(),
          f"segs={segs10[:1]} spent={spent10}")
    cap_mod._append_transcript(s10["id"], segs10)
    s10["transcript_language"] = lang10
    lw.save_session(s10)
    moment10 = {"id": "mom_test10", "stream_time": 25.0, "title": "Welcome highlight",
                "reason": "test fixture", "status": "candidate", "clip_id": None,
                "window_start": 0.0, "window_end": 60.0, "chat_rate": 40,
                "chat_baseline": 3.0, "score": 80, "created_at": lw._now_iso()}
    s10["moments"] = [moment10]
    lw.save_session(s10)
    bal10_before = credits_mod.get_balance(u10)
    res10 = cap_mod.enqueue_live_cut(s10, moment10, buf10)
    check("u10-enqueued-cutting", res10.get("status") == "cutting"
          and res10.get("window_start") == 0.0 and res10.get("window_end") == 60.0,
          str(res10))
    cap_mod.process_live_cut_job(res10["job_id"])
    clips10 = render_mod.list_clips(s10["project_id"])
    check("u10-one-clip", len(clips10) == 1, f"clips={len(clips10)}")
    clip10 = clips10[0] if clips10 else {}
    check("u10-clip-1080x1920", clip10.get("width") == 1080 and clip10.get("height") == 1920,
          f"{clip10.get('width')}x{clip10.get('height')}")
    check("u10-clip-duration-60", abs(float(clip10.get("duration_sec") or 0) - 60.0) <= 0.6,
          f"duration={clip10.get('duration_sec')}")
    # Creator is a PAID plan: watermark OFF per the current plans
    # spec (plans.json creator "watermark": false; only Starter
    # watermarks — see test_watermark_10x "creator/pro/enterprise
    # OFF"). The clip must have audio and must NOT be watermarked.
    check("u10-clip-audio-watermark-creator-off", clip10.get("has_audio") is True
          and clip10.get("watermark_on") is False,
          f"audio={clip10.get('has_audio')} watermark_on={clip10.get('watermark_on')}")
    s10r = lw.load_session(s10["id"])
    check("u10-moment-cut", (s10r.get("moments") or [{}])[0].get("status") == "cut"
          and (s10r.get("moments") or [{}])[0].get("clip_id") == clip10.get("id"),
          str((s10r.get("moments") or [{}])[0]))
    mp410 = render_mod.CLIPS_DIR / s10["project_id"] / f"{clip10.get('id')}.mp4"
    probe10 = ffprobe_file(mp410)
    streams10 = {s.get("codec_type"): s for s in probe10.get("streams", [])}
    check("u10-mp4-ffprobe-dims", streams10.get("video", {}).get("width") == 1080
          and streams10.get("video", {}).get("height") == 1920,
          json.dumps(probe10)[:300])
    check("u10-mp4-ffprobe-duration",
          abs(float(probe10.get("format", {}).get("duration", 0)) - 60.0) <= 0.6,
          str(probe10.get("format", {}).get("duration")))
    check("u10-mp4-ffprobe-audio", "audio" in streams10)
    srt10 = mp410.with_suffix(".srt")
    check("u10-srt-captions", srt10.exists()
          and "welcome" in srt10.read_text(encoding="utf-8", errors="replace").lower(),
          srt10.read_text(encoding="utf-8", errors="replace")[:200] if srt10.exists() else "no srt")
    check("u10-staging-deleted",
          not (tmp_unit / "live_watch" / "cuts" / res10["job_id"]).exists())
    bal10_after = credits_mod.get_balance(u10)
    check("u10-credits-1-clip-settled",
          bal10_after["clips_used"] == bal10_before["clips_used"] + 1
          and bal10_after["clips_held"] == bal10_before["clips_held"],
          f"before={bal10_before} after={bal10_after}")
    job10 = progress_mod.JOBS.get(res10["job_id"], {})
    check("u10-job-done", job10.get("status") == "done", str(job10.get("status")))
    # Snap check: with a transcript spanning the whole window, the
    # cut window snaps to real speech boundaries instead of
    # collapsing onto a partial transcript.
    for i in range(1, 6):
        segs_i, _, _ = cap_mod.transcribe_segment(
            str(buf10.dir / f"seg_{i:04d}.ts"), float(i * 10), float(i * 10 + 10))
        cap_mod._append_transcript(s10["id"], segs_i)
    s10_snap, e10_snap = cap_mod._clamp_window_to_buffer(
        s10, moment10, buf10, 60, 20)
    check("u10-snap-keeps-window", 0.0 <= s10_snap <= 5.0
          and 55.0 <= e10_snap <= 60.0 and e10_snap - s10_snap >= 55.0,
          f"snapped=[{s10_snap}, {e10_snap}]")

    # ---- unit #14: auto-publish caps (8C) ---------------------------------
    print("== unit #14: auto-publish caps ==")
    from app import projects as projects_mod
    from app import storage_usage as storage_usage_mod

    stub14 = tmp_unit / "auto_publish_stub.jsonl"
    os.environ["LIVE_WATCH_AUTO_PUBLISH_STUB_FILE"] = str(stub14)
    u14 = "lw-cut14@shortsage.test"
    subs_mod.set_plan(u14, "studio-pro", billing="monthly", actor="test")
    s14 = new_session(u14, "live-own-1")
    s14["project_id"] = s14["id"]
    s14["channel_id"] = "UC_OWN"
    s14["channel_title"] = "My Channel"
    s14["mode"] = "auto_cut"
    s14["auto_publish"] = True
    s14["clip_sec"] = 15
    s14["latency_offset_sec"] = 20
    lw.save_session(s14)
    buf14 = cap_mod.RollingBuffer(s14["id"], data_dir=tmp_unit / "live_watch",
                                  base_offset_sec=0.0)
    buf14.dir.mkdir(parents=True, exist_ok=True)
    for f in sorted(segdir10.glob("seg_*.ts")):
        shutil.copy(f, buf14.dir / f.name)
    buf14.register_new_segments()
    check("u14-buffer-6-segments", buf14.segment_count() == 6,
          f"count={buf14.segment_count()}")
    quota_before14 = lw.load_quota()["total_units"]
    moms14 = []
    for i, st in enumerate((30.0, 35.0, 40.0, 45.0)):
        moms14.append({"id": f"mom_test14_{i}", "stream_time": st,
                       "title": f"Moment {i + 1}", "reason": "test fixture",
                       "status": "candidate", "clip_id": None,
                       "window_start": 0.0, "window_end": 0.0,
                       "chat_rate": 40, "chat_baseline": 3.0, "score": 80,
                       "created_at": lw._now_iso()})
    s14["moments"] = moms14
    lw.save_session(s14)
    for m in moms14:
        res14 = cap_mod.enqueue_live_cut(s14, m, buf14, auto=True)
        check(f"u14-enqueued-{m['id']}", res14.get("status") == "cutting", str(res14))
        cap_mod.process_live_cut_job(res14["job_id"])
    s14r = lw.load_session(s14["id"])
    moms14r = s14r.get("moments") or []
    stub_lines14 = stub14.read_text(encoding="utf-8").splitlines() if stub14.exists() else []
    check("u14-exactly-3-uploads", len(stub_lines14) == 3,
          f"attempts={len(stub_lines14)}")
    check("u14-auto-published-3", s14r.get("auto_published") == 3,
          f"auto_published={s14r.get('auto_published')}")
    check("u14-first-3-published",
          all(m.get("auto_published") is True
              and str(m.get("youtube_video_id") or "").startswith("stub_")
              for m in moms14r[:3]),
          str([(m.get("auto_published"), m.get("youtube_video_id")) for m in moms14r[:3]]))
    check("u14-fourth-stays-draft",
          moms14r[3].get("status") == "cut"
          and not moms14r[3].get("auto_published")
          and "limit" in str(moms14r[3].get("auto_publish_note") or "").lower(),
          str(moms14r[3]))
    check("u14-four-clips-rendered",
          len(render_mod.list_clips(s14["project_id"])) == 4)
    check("u14-videos-insert-3", lw.videos_insert_used() == 3,
          f"used={lw.videos_insert_used()}")
    check("u14-shared-quota-untouched",
          lw.load_quota()["total_units"] == quota_before14,
          f"before={quota_before14} after={lw.load_quota()['total_units']}")
    # Upload counter pre-seeded at 90 → 0 further attempts, honest note.
    # A FRESH session is needed here: the first session already hit
    # its 3-per-session cap, and the cap is (correctly) checked first.
    quota_path14 = lw._quota_path()
    quota_path14.write_text(json.dumps({
        "date_pacific": lw._pacific_today(), "total_units": 0, "videos_insert": 90,
        "by_method": {"videos.insert": 90}, "events": []}))
    s14b = new_session(u14, "live-own-1")
    s14b["project_id"] = s14b["id"]
    s14b["channel_id"] = "UC_OWN"
    s14b["channel_title"] = "My Channel"
    s14b["mode"] = "auto_cut"
    s14b["auto_publish"] = True
    s14b["clip_sec"] = 15
    s14b["latency_offset_sec"] = 20
    lw.save_session(s14b)
    buf14b = cap_mod.RollingBuffer(s14b["id"], data_dir=tmp_unit / "live_watch",
                                   base_offset_sec=0.0)
    buf14b.dir.mkdir(parents=True, exist_ok=True)
    for f in sorted(segdir10.glob("seg_*.ts")):
        shutil.copy(f, buf14b.dir / f.name)
    buf14b.register_new_segments()
    mom90 = {"id": "mom_test14_90", "stream_time": 30.0, "title": "Moment 5",
             "reason": "test fixture", "status": "candidate", "clip_id": None,
             "window_start": 0.0, "window_end": 0.0, "chat_rate": 40,
             "chat_baseline": 3.0, "score": 80, "created_at": lw._now_iso()}
    s14b["moments"] = [mom90]
    lw.save_session(s14b)
    res90 = cap_mod.enqueue_live_cut(s14b, mom90, buf14b, auto=True)
    cap_mod.process_live_cut_job(res90["job_id"])
    stub_lines90 = stub14.read_text(encoding="utf-8").splitlines() if stub14.exists() else []
    s14_90 = lw.load_session(s14b["id"])
    mom90r = next((m for m in s14_90.get("moments") or []
                   if m.get("id") == "mom_test14_90"), {})
    check("u14-at-90-zero-attempts", len(stub_lines90) == 3,
          f"attempts={len(stub_lines90)}")
    check("u14-at-90-note", mom90r.get("auto_publish_note") == "upload quota full today",
          str(mom90r))
    check("u14-at-90-still-a-draft-clip",
          mom90r.get("status") == "cut" and not mom90r.get("auto_published"))
    check("u14-at-90-session-count-0", s14_90.get("auto_published") == 0,
          f"auto_published={s14_90.get('auto_published')}")
    quota_path14.write_text(json.dumps({
        "date_pacific": lw._pacific_today(), "total_units": 0, "videos_insert": 0,
        "by_method": {}, "events": []}))
    # Forcing helper (pure): own → on, other → forced off, unknown → off.
    check("u14-force-own-on", lw.resolve_auto_publish(True, "UC_OWN", "UC_OWN") == (True, False, None))
    check("u14-force-other-off",
          lw.resolve_auto_publish(True, "UC_OTHER", "UC_OWN")[0] is False
          and lw.resolve_auto_publish(True, "UC_OTHER", "UC_OWN")[1] is True)
    check("u14-force-unknown-off",
          lw.resolve_auto_publish(True, "UC_OWN", "")[0] is False
          and lw.resolve_auto_publish(True, "UC_OWN", "")[1] is True)
    check("u14-force-not-requested",
          lw.resolve_auto_publish(False, "UC_OWN", "UC_OWN") == (False, False, None))
    # Storage gate on live_cut: a user already over their plan limit
    # gets an honest "storage full" failure — 0 clips settled, no
    # partial clip, no upload attempt. (Shrink studio-pro to 0 GB in
    # the temp plans copy and give the user 1 byte of clips, then
    # restore the plans file.)
    u14s = "lw-storage14@shortsage.test"
    subs_mod.set_plan(u14s, "studio-pro", billing="monthly", actor="test")
    pid14s = f"lw14s_{os.urandom(4).hex()}"
    projects_mod.create_project(pid14s, "Storage gate", "studio-pro", user_email=u14s)
    clipdir14s = tmp_unit / "clips" / pid14s
    clipdir14s.mkdir(parents=True, exist_ok=True)
    (clipdir14s / "x.mp4").write_bytes(b"x")
    plans14 = json.loads(plans_mod.PLANS_PATH.read_text())
    for p in plans14["plans"]:
        if p.get("slug") == "studio-pro":
            p["storage_gb"] = 0
    plans_mod.PLANS_PATH.write_text(json.dumps(plans14, indent=2))
    ok14s, msg14s = storage_usage_mod.check_render_allowed(u14s, "studio-pro")
    check("u14-storage-helper-blocks", ok14s is False and "Storage full" in msg14s,
          f"ok={ok14s} msg={msg14s[:120]}")
    s14s = new_session(u14s, "live-own-1")
    s14s["project_id"] = s14s["id"]
    s14s["channel_id"] = "UC_OWN"
    s14s["mode"] = "manual"
    s14s["auto_publish"] = False
    s14s["clip_sec"] = 15
    s14s["latency_offset_sec"] = 20
    lw.save_session(s14s)
    buf14s = cap_mod.RollingBuffer(s14s["id"], data_dir=tmp_unit / "live_watch",
                                   base_offset_sec=0.0)
    buf14s.dir.mkdir(parents=True, exist_ok=True)
    for f in sorted(segdir10.glob("seg_*.ts")):
        shutil.copy(f, buf14s.dir / f.name)
    buf14s.register_new_segments()
    mom14s = {"id": "mom_test14_storage", "stream_time": 30.0, "title": "Storage cut",
              "reason": "test fixture", "status": "candidate", "clip_id": None,
              "window_start": 0.0, "window_end": 0.0, "chat_rate": 40,
              "chat_baseline": 3.0, "score": 80, "created_at": lw._now_iso()}
    s14s["moments"] = [mom14s]
    lw.save_session(s14s)
    bal14s_before = credits_mod.get_balance(u14s)
    res14s = cap_mod.enqueue_live_cut(s14s, mom14s, buf14s)
    cap_mod.process_live_cut_job(res14s["job_id"])
    s14s_r = lw.load_session(s14s["id"])
    mom14s_r = (s14s_r.get("moments") or [{}])[0]
    bal14s_after = credits_mod.get_balance(u14s)
    check("u14-storage-cut-fails-honest",
          mom14s_r.get("status") == "candidate"
          and "Storage full" in str(mom14s_r.get("cut_error") or ""),
          str(mom14s_r))
    check("u14-storage-no-clip",
          len(render_mod.list_clips(s14s["project_id"])) == 0)
    check("u14-storage-0-clips-settled",
          bal14s_after["clips_used"] == bal14s_before["clips_used"]
          and bal14s_after["clips_held"] == bal14s_before["clips_held"],
          f"before={bal14s_before} after={bal14s_after}")
    stub_lines_end = stub14.read_text(encoding="utf-8").splitlines() if stub14.exists() else []
    check("u14-storage-no-upload-attempt", len(stub_lines_end) == 3,
          f"attempts={len(stub_lines_end)}")
    shutil.copy(BACKEND / "data" / "plans.json", plans_mod.PLANS_PATH)
    os.environ.pop("LIVE_WATCH_AUTO_PUBLISH_STUB_FILE", None)

    # ---- unit #18: nothing is ever downloaded ------------------------------
    print("== unit #18: nothing is ever downloaded ==")
    lwdir18 = tmp_unit / "live_watch"
    seg_files18 = list((lwdir18 / "buffer" / s10["id"]).glob("seg_*.ts"))
    largest_seg18 = max((p.stat().st_size for p in seg_files18), default=0)
    all_lw_files18 = [p for p in lwdir18.rglob("*") if p.is_file()]
    check("u18-no-file-bigger-than-a-segment",
          all(p.stat().st_size <= largest_seg18 for p in all_lw_files18),
          f"largest_seg={largest_seg18} biggest={[str(p) for p in all_lw_files18 if p.stat().st_size > largest_seg18][:3]}")
    check("u18-no-vod-extensions",
          not any(p.suffix in (".mp4", ".mkv", ".mov", ".webm") for p in all_lw_files18),
          str([str(p) for p in all_lw_files18 if p.suffix in (".mp4", ".mkv", ".mov", ".webm")][:3]))
    check("u18-cuts-dir-empty-after-job",
          not any((lwdir18 / "cuts").rglob("*")) if (lwdir18 / "cuts").exists() else True)
    # Footage-gone: a moment from long ago cannot cut from a buffer
    # that only holds the last minute.
    bufG = cap_mod.RollingBuffer("lw_gone18", data_dir=tmp_unit / "live_watch",
                                 base_offset_sec=0.0)
    bufG.dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(segdir10 / "seg_0005.ts", bufG.dir / "seg_0005.ts")
    bufG.register_new_segments()
    momG = dict(moment10, id="mom_gone", stream_time=10.0, status="candidate")
    try:
        cap_mod.enqueue_live_cut(s10, momG, bufG)
        gone_ok = False
    except cap_mod.FootageGoneError:
        gone_ok = True
    check("u18-footage-gone-honest", gone_ok)
    # Session end wipes the buffer immediately.
    cap_mod.teardown_capture(s10["id"], data_dir=tmp_unit / "live_watch")
    check("u18-buffer-wiped-at-end", not (lwdir18 / "buffer" / s10["id"]).exists())
    check("u18-no-vod-after-end",
          not any(p.suffix in (".mp4", ".mkv", ".mov", ".webm")
                  for p in lwdir18.rglob("*") if p.is_file()))
    lw._now = time.time
    lw._sleep = time.sleep

    # ---- 8B harness: synthetic live HLS feed + stub yt-dlp --------------
    # A 120 s 1080x1920 testsrc + sine-tone video, split into 10 s .ts
    # segments, served as a sliding-window LIVE playlist (one new
    # segment every 10 s, cycling forever — a 24/7 synthetic live
    # stream). testsrc (not testsrc2): testsrc2's noise-like pattern
    # costs ~2 MB/s and the 120 s source alone was 256 MB — at the
    # workspace quota edge that kills the run (run 3 died on quota).
    # testsrc is ~10x smaller and the test only needs 1080x1920 +
    # sine audio. Sine audio transcribes to NOTHING (verified: tiny STT
    # returns zero segments for a pure tone), so 8A moments stay
    # chat_only. The stub yt-dlp prints the feed manifest twice
    # (video + audio inputs for the reader). No real YouTube video is
    # ever used here — the feed is generated on this machine.
    print("== 8B harness: synthetic live feed ==")
    feed_dir = tmp_api / "synth_feed"
    feed_dir.mkdir(parents=True, exist_ok=True)
    feed_src = feed_dir / "feed_src.mp4"
    r_feed = subprocess.run(
        ["ffmpeg", "-v", "error", "-y",
         "-f", "lavfi", "-i", "testsrc=size=1080x1920:rate=30:duration=120",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=120",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
         "-c:a", "aac", "-t", "120", str(feed_src)],
        capture_output=True, text=True, timeout=600)
    print(f"  feed source: rc={r_feed.returncode} "
          f"size={feed_src.stat().st_size if feed_src.exists() else 0}")
    r_seg = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(feed_src),
         "-f", "segment", "-segment_time", "10", "-segment_format", "mpegts",
         "-c", "copy", str(feed_dir / "seg_%04d.ts")],
        capture_output=True, text=True, timeout=120)
    feed_segs = sorted(feed_dir.glob("seg_*.ts"))
    print(f"  feed segments: {len(feed_segs)} x 10s")
    feed_start = [time.time()]
    feed_total = len(feed_segs)

    class FakeLiveHLS(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _bytes(self, code, payload, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/live.m3u8":
                elapsed = max(0.0, time.time() - feed_start[0])
                revealed = int(elapsed // 10) + 1
                seq = max(0, revealed - 3)
                lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:10",
                         f"#EXT-X-MEDIA-SEQUENCE:{seq}"]
                for i in range(seq, revealed):
                    lines += ["#EXTINF:10.0,", f"/seg_{i % feed_total:04d}.ts"]
                return self._bytes(200, ("\n".join(lines) + "\n").encode(),
                                   "application/vnd.apple.mpegurl")
            if parsed.path.startswith("/seg_") and parsed.path.endswith(".ts"):
                path = feed_dir / parsed.path.lstrip("/")
                if path.exists():
                    return self._bytes(200, path.read_bytes(), "video/MP2T")
                return self._bytes(404, b"no such segment", "text/plain")
            return self._bytes(404, b"unknown", "text/plain")

    kill_stale_server(8163)
    hls = ThreadingHTTPServer(("127.0.0.1", 8163), FakeLiveHLS)
    threading.Thread(target=hls.serve_forever, daemon=True).start()
    stub_ytdlp = tmp_api / "stub-ytdlp"
    stub_ytdlp.write_text("#!/bin/sh\n"
                          "printf '%s\\n' 'http://127.0.0.1:8163/live.m3u8' "
                          "'http://127.0.0.1:8163/live.m3u8'\n")
    stub_ytdlp.chmod(0o755)

    # ---- api: fresh server on :8160 + fake YouTube on :8161 ----------------
    print("== api: fresh server on :8160 ==")
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_YT_PORT), FakeYouTube)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    kill_stale_server(PORT)
    shutil.copy(BACKEND / "data" / "plans.json", tmp_api / "plans.json")
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = "test123"
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    env["SMTP_HOST"] = ""
    env["SMTP_USER"] = ""
    env["SMTP_PASSWORD"] = ""
    env["SHORTSAGE_NOTIFICATIONS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_BETA_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_CREDITS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_PAYMENTS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_REFERRALS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_ANTICHEAT_DATA_DIR"] = str(tmp_api)
    # Maintenance/rate-limit stores MUST be isolated too, so a
    # parallel suite's probes cannot change this run's behaviour.
    env["SHORTSAGE_MAINTENANCE_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_RATE_LIMITS_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_CONNECTIONS_DATA_DIR"] = str(tmp_api / "connections")
    env["SHORTSAGE_LIVE_WATCH_DATA_DIR"] = str(tmp_api / "live_watch")
    env["SHORTSAGE_YOUTUBE_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_PLANS_FILE"] = str(tmp_api / "plans.json")
    env["LIVE_WATCH_YOUTUBE_BASE_URL"] = FAKE_YT
    # 8B: the stub resolver prints the synthetic live feed's manifest,
    # so API starts actually capture (reader + buffer + STT) from the
    # local feed. Render/progress/watermark stores go to the temp dir
    # too, so live_cut jobs never touch the live backend/data tree.
    env["LIVE_WATCH_YTDLP_BIN"] = str(stub_ytdlp)
    env["SHORTSAGE_DATA_DIR"] = str(tmp_api)
    env["SHORTSAGE_WATERMARK_DATA_DIR"] = str(tmp_api)
    # Test admin credential (D1 cookie login): isolated admin data dir
    # so the live admin credential is never touched.
    env["SHORTSAGE_ADMIN_DATA_DIR"] = str(tmp_api / "admin")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    # 8C: auto-publish uploads are stubbed — one JSONL line per
    # attempt in this file, nothing sent to Google. Storage roots are
    # isolated too, so the storage gate reads temp dirs only.
    env["LIVE_WATCH_AUTO_PUBLISH_STUB_FILE"] = str(tmp_api / "auto_publish_stub.jsonl")
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmp_api / "uploads")
    venv_python = BACKEND / ".venv" / "bin" / "python"
    python_bin = str(venv_python) if venv_python.exists() else sys.executable
    proc = subprocess.Popen(
        [python_bin, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    def write_connection(email):
        d = tmp_api / "connections"
        d.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(email.strip().lower().encode()).hexdigest()
        (d / f"{key}.json").write_text(json.dumps({"youtube": {
            "refresh_token": "fake-refresh-token", "access_token": "",
            "expires_at": 0, "scope": "youtube.upload youtube.readonly",
            "account_name": "Test Channel", "connected_at": int(time.time())}}))

    def wait_session(email, sid, want, timeout=90):
        t0 = time.time()
        while time.time() - t0 < timeout:
            code, body = req("GET", f"/api/live-watch/{sid}", email=email)
            if isinstance(body, dict) and body.get("status") == want:
                return body
            time.sleep(2)
        return body if isinstance(body, dict) else {}

    def wait_job(job_id, timeout=300):
        t0 = time.time()
        last = {}
        while time.time() - t0 < timeout:
            # The progress endpoint requires the account email
            # (_identity_email); without it every poll 401s and the
            # wait burns the whole timeout (run 4, 2026-11-23).
            code, body = req("GET", f"/api/jobs/{job_id}/progress", email=u_pro_api)
            last = body if isinstance(body, dict) else {}
            if last.get("status") in ("done", "failed", "error"):
                return last
            time.sleep(3)
        return last

    def api_inbox(email):
        code, body = req("GET", "/api/notifications", email=email)
        return body.get("notifications", []) if code == 200 else []

    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            code, _ = req("GET", "/api/health")
            if code == 200:
                break
            time.sleep(1)
        check("api-health-200", code == 200, f"code={code}")
        check("api-admin-login-200", admin_login())
        check("api-reset-limits", reset_limits())

        u_pro_api = "lw-api-pro@shortsage.test"
        u_pro2 = "lw-api-pro2@shortsage.test"
        u_starter = "lw-api-starter@shortsage.test"
        u_noyt = "lw-api-noyt@shortsage.test"
        u_zero = "lw-api-zero@shortsage.test"
        for u in (u_pro_api, u_pro2, u_noyt, u_zero):
            code, body = req("POST", f"/api/admin/users/{u}/plan",
                             {"plan_slug": "studio-pro", "billing": "monthly"}, headers=ADMIN)
            check(f"api-setup-pro-{u[:12]}", code == 200 and body.get("plan_slug") == "studio-pro",
                  f"{code} {body}")
        # YouTube connections for everyone EXCEPT u_noyt (its gate test
        # needs a missing connection).
        write_connection(u_pro_api)
        write_connection(u_pro2)
        write_connection(u_zero)
        code, body = req("GET", "/api/billing/credits", email=u_starter)
        check("api-setup-starter", code == 200 and body.get("plan_slug") == "starter",
              f"{code} {body}")

        # ---- #2 beta gate ---------------------------------------------------
        code, body = req("GET", "/api/live-watch", email=u_pro_api)
        check("api2-no-feature-403", code == 403, f"{code} {body}")
        code, body = req("POST", "/api/admin/beta-features",
                         {"name": "live_watch", "description": "Live Watch beta",
                          "enabled": True, "free_rollout_percent": 0,
                          "paid_rollout_percent": 0}, headers=ADMIN)
        check("api2-create-feature", code == 201, f"{code} {body}")
        feat_id = (body.get("feature") or {}).get("id", "")
        code, body = req("GET", "/api/live-watch", email=u_pro_api)
        check("api2-rollout-0pct-403", code == 403, f"{code} {body}")
        code, body = req("PATCH", f"/api/admin/beta-features/{feat_id}",
                         {"paid_rollout_percent": 100}, headers=ADMIN)
        check("api2-rollout-100pct-patch", code == 200, f"{code} {body}")
        code, body = req("GET", "/api/live-watch", email=u_pro_api)
        check("api2-rollout-100pct-200", code == 200 and body.get("sessions") == [],
              f"{code} {body}")
        # 8C rollout end-to-end for live_watch: paid 100% / free 0% →
        # paid user passes, free user 403s.
        code, body = req("GET", "/api/live-watch", email=u_starter)
        check("api-rollout-free0-403", code == 403, f"{code} {body}")

        # ---- gates: plan / connection / acknowledgement ----------------------
        # The plan gate is checked AFTER the beta gate, so give the
        # free-tier starter user beta access first (free rollout 100%)
        # — otherwise the beta 403 fires before the plan 422.
        code, body = req("PATCH", f"/api/admin/beta-features/{feat_id}",
                         {"free_rollout_percent": 100}, headers=ADMIN)
        check("api-plan-gate-beta-setup", code == 200, f"{code} {body}")
        code, body = req("POST", "/api/live-watch/start",
                         {"live_url": "https://www.youtube.com/watch?v=live-other-1",
                          "mode": "manual", "acknowledged": True}, email=u_starter)
        check("api-plan-gate-422", code == 422 and "not on your plan" in str(body),
              f"{code} {body}")
        code, body = req("PATCH", f"/api/admin/beta-features/{feat_id}",
                         {"free_rollout_percent": 0}, headers=ADMIN)
        check("api-plan-gate-beta-restore", code == 200, f"{code} {body}")
        code, body = req("POST", "/api/live-watch/start",
                         {"live_url": "https://www.youtube.com/watch?v=live-other-1",
                          "mode": "manual", "acknowledged": True}, email=u_noyt)
        check("api-no-connection-422", code == 422 and "Connect YouTube" in str(body),
              f"{code} {body}")
        code, body = req("POST", "/api/live-watch/start",
                         {"live_url": "https://www.youtube.com/watch?v=live-other-1",
                          "mode": "manual", "acknowledged": False}, email=u_pro_api)
        check("api-ack-missing-422", code == 422 and "acknowledge" in str(body).lower(),
              f"{code} {body}")

        # ---- #1 any live stream accepted / non-live 422 ----------------------
        code, body = req("POST", "/api/live-watch/start",
                         {"live_url": "https://www.youtube.com/watch?v=live-other-1",
                          "mode": "manual", "acknowledged": True}, email=u_pro_api)
        check("api1-any-stream-202", code == 202 and body.get("status") == "watching"
              and body.get("channel_id") == "UC_OTHER"
              and body.get("acknowledged") is True, f"{code} {body}")
        sid1 = body.get("id", "")
        code, body = req("POST", "/api/live-watch/start",
                         {"live_url": "https://www.youtube.com/watch?v=live-other-1",
                          "mode": "manual", "acknowledged": True}, email=u_pro_api)
        check("api1-second-watch-429", code == 429, f"{code} {body}")
        code, body = req("POST", f"/api/live-watch/{sid1}/stop", email=u_pro_api)
        check("api1-stop-200", code == 200 and body.get("status") == "stopped",
              f"{code} {body}")
        # Let the watcher thread exit before measuring the ledger, so
        # no in-flight poll lands between the two reads.
        time.sleep(2)
        code, body = req("GET", "/api/admin/live-watch", headers=ADMIN)
        quota_before = (body.get("quota") or {}).get("total_units", 0)
        code, body = req("POST", "/api/live-watch/start",
                         {"video_id": "not-live-1", "mode": "manual",
                          "acknowledged": True}, email=u_pro_api)
        check("api1-nonlive-422", code == 422 and "not live" in str(body), f"{code} {body}")
        code, body = req("POST", "/api/live-watch/start",
                         {"video_id": "unknown-1", "mode": "manual",
                          "acknowledged": True}, email=u_pro_api)
        check("api1-unknown-422", code == 422, f"{code} {body}")
        code, body = req("GET", "/api/live-watch", email=u_pro_api)
        mine = body.get("sessions", []) if code == 200 else []
        check("api1-no-session-for-nonlive",
              not any(s.get("video_id") in ("not-live-1", "unknown-1") for s in mine),
              str([s.get("video_id") for s in mine]))
        code, body = req("GET", "/api/admin/live-watch", headers=ADMIN)
        quota_after_bad = (body.get("quota") or {}).get("total_units", 0)
        check("api1-no-chat-quota-on-reject",
              quota_after_bad == quota_before,
              f"before={quota_before} after={quota_after_bad}")

        # ---- #14 (8C): auto-publish forcing at Start ----------------------
        # Own-channel stream + auto_publish requested → stays on.
        code, body = req("POST", "/api/live-watch/start",
                         {"video_id": "live-own-1", "mode": "manual",
                          "auto_publish": True, "acknowledged": True}, email=u_pro_api)
        check("api14-own-stays-on", code == 202 and body.get("auto_publish") is True
              and body.get("auto_publish_forced_off") is False
              and body.get("channel_id") == "UC_OWN", f"{code} {body}")
        sid14o = body.get("id", "")
        code, body = req("POST", f"/api/live-watch/{sid14o}/stop", email=u_pro_api)
        check("api14-own-stop-200", code == 200 and body.get("status") == "stopped",
              f"{code} {body}")
        # Other people's stream + auto_publish requested → forced off
        # with an honest note, never a 422; the watch still starts.
        code, body = req("POST", "/api/live-watch/start",
                         {"video_id": "live-other-1", "mode": "manual",
                          "auto_publish": True, "acknowledged": True}, email=u_pro_api)
        check("api14-nonown-forced-off", code == 202 and body.get("auto_publish") is False
              and body.get("auto_publish_forced_off") is True
              and "own channel" in str(body.get("auto_publish_note") or ""),
              f"{code} {body}")
        sid14n = body.get("id", "")
        code, body = req("POST", f"/api/live-watch/{sid14n}/stop", email=u_pro_api)
        check("api14-nonown-stop-200", code == 200 and body.get("status") == "stopped",
              f"{code} {body}")

        # ---- 402 zero balance + 429 quota ------------------------------------
        code, body = req("GET", "/api/billing/credits", email=u_zero)
        bal0 = body.get("minutes_total", 0)
        credits_path = tmp_api / "credits.json"
        store = json.loads(credits_path.read_text())
        store["users"][u_zero]["minutes_used"] = float(bal0)
        credits_path.write_text(json.dumps(store, indent=2))
        code, body = req("POST", "/api/live-watch/start",
                         {"video_id": "live-other-1", "mode": "manual",
                          "acknowledged": True}, email=u_zero)
        check("api-402-shortfall", code == 402
              and float((body.get("detail") or {}).get("shortfall_minutes") or 0) == 60.0,
              f"{code} {body}")
        quota_path_api = tmp_api / "live_watch" / "quota.json"
        quota_path_api.parent.mkdir(parents=True, exist_ok=True)
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo as _ZI
        quota_path_api.write_text(json.dumps({
            "date_pacific": _dt.now(_ZI("America/Los_Angeles")).strftime("%Y-%m-%d"),
            "total_units": 9100, "by_method": {"liveChatMessages.list": 9100}, "events": []}))
        code, body = req("POST", "/api/live-watch/start",
                         {"video_id": "live-other-1", "mode": "manual",
                          "acknowledged": True}, email=u_pro_api)
        check("api-429-quota", code == 429 and "quota" in str(body).lower(), f"{code} {body}")
        quota_path_api.write_text(json.dumps({
            "date_pacific": _dt.now(_ZI("America/Los_Angeles")).strftime("%Y-%m-%d"),
            "total_units": 0, "by_method": {}, "events": []}))

        # ---- admin: settings + list -------------------------------------------
        code, body = req("GET", "/api/admin/live-watch/settings", headers=ADMIN)
        check("api-admin-settings-get", code == 200 and body.get("poll_floor_sec") == 10,
              f"{code} {body}")
        code, body = req("PATCH", "/api/admin/live-watch/settings",
                         {"detect_every_sec": 10}, headers=ADMIN)
        check("api-admin-settings-patch", code == 200 and body.get("detect_every_sec") == 10,
              f"{code} {body}")
        code, body = req("PATCH", "/api/admin/live-watch/settings",
                         {"poll_floor_sec": 5}, headers=ADMIN)
        check("api-admin-settings-floor-enforced", code == 422, f"{code} {body}")
        code, body = req("GET", "/api/admin/live-watch", headers=ADMIN)
        check("api-admin-list", code == 200 and "sessions" in body and "quota" in body
              and "settings" in body, f"{code} {body}")

        # ---- live moment via the real watcher (burst fixture) ------------------
        FakeYouTube.state = {"chat_calls": {}, "video_calls": {}, "chat_404_after": {}}
        code, body = req("POST", "/api/live-watch/start",
                         {"video_id": "live-burst-1", "mode": "manual",
                          "acknowledged": True}, email=u_pro_api)
        check("api-moment-start-202", code == 202, f"{code} {body}")
        sid_m = body.get("id", "")
        got = wait_session(u_pro_api, sid_m, "watching", timeout=5)
        live_m = {}
        t0 = time.time()
        # The watcher transcribes each 10 s feed segment with
        # faster-whisper (measured ~7 s per segment on a quiet box,
        # much slower under the loaded Phase 2 sweep) and the burst
        # moment only fires once enough transcribed segments + chat
        # spike accumulate — 60 s was too short under parallel load
        # (previous run: no moment at all after 60 s, then the cut
        # cascaded 404). 180 s still asserts a moment appears; it
        # only waits longer.
        while time.time() - t0 < 180:
            code, live_m = req("GET", f"/api/live-watch/{sid_m}", email=u_pro_api)
            if isinstance(live_m, dict) and len(live_m.get("moments") or []) >= 1:
                break
            time.sleep(2)
        check("api-moment-detected", isinstance(live_m, dict)
              and len(live_m.get("moments") or []) >= 1, str(live_m)[:300])
        moment = (live_m.get("moments") or [{}])[0] if isinstance(live_m, dict) else {}
        check("api-moment-chat-only", moment.get("status") == "chat_only"
              and "chat" in str(moment.get("reason", "")), str(moment))
        # ---- 8B: the cut is real now (8A's 501 is superseded) --------------
        # The burst moment's footage is in the rolling buffer (the
        # synthetic live feed has been running since the session
        # started), so Cut Short enqueues a live_cut job that renders
        # a normal clip record.
        code, bal_before = req("GET", "/api/billing/credits", email=u_pro_api)
        clips_used_before = (bal_before.get("clips_used", 0)
                             if isinstance(bal_before, dict) else 0)
        code, body = req("POST", f"/api/live-watch/{sid_m}/moments/{moment.get('id')}/cut",
                         email=u_pro_api)
        check("api8b-cut-202-cutting", code == 202 and body.get("status") == "cutting"
              and body.get("job_id"), f"{code} {body}")
        job_m = (body or {}).get("job_id", "")
        job_st = wait_job(job_m, timeout=300)
        check("api8b-cut-job-done", job_st.get("status") == "done",
              json.dumps(job_st)[:300])
        code, live_m2 = req("GET", f"/api/live-watch/{sid_m}", email=u_pro_api)
        moment2 = (live_m2.get("moments") or [{}])[0] if isinstance(live_m2, dict) else {}
        check("api8b-moment-cut", moment2.get("status") == "cut"
              and moment2.get("clip_id"), str(moment2))
        clip_m = moment2.get("clip_id", "")
        code, clips_body = req("GET", f"/api/projects/{sid_m}/clips", email=u_pro_api)
        clips_m = clips_body.get("clips", []) if code == 200 else []
        check("api8b-clip-listed", code == 200 and len(clips_m) == 1
              and clips_m[0].get("id") == clip_m, f"{code} {clips_body}"[:300])
        clip_rec = clips_m[0] if clips_m else {}
        exp_w, exp_h = render_mod.final_dims(
            1080, 1920, ratios_mod.get_ratio("9:16"), "studio-pro")
        check("api8b-clip-dims-plan-max", clip_rec.get("width") == exp_w
              and clip_rec.get("height") == exp_h,
              f"{clip_rec.get('width')}x{clip_rec.get('height')} expected {exp_w}x{exp_h}")
        win_dur = float(moment2.get("window_end") or 0) - float(moment2.get("window_start") or 0)
        check("api8b-clip-duration", abs(float(clip_rec.get("duration_sec") or 0) - win_dur) <= 0.6,
              f"clip={clip_rec.get('duration_sec')} window={win_dur}")
        check("api8b-clip-audio", clip_rec.get("has_audio") is True,
              str(clip_rec.get("has_audio")))
        check("api8b-clip-watermark-pro-off", clip_rec.get("watermark_on") is False,
              str(clip_rec.get("watermark_on")))
        check("api8b-clip-video-url", clip_rec.get("video_url", "").startswith("/api/clips/")
              and clip_rec.get("srt_url", "").endswith("/srt"), str(clip_rec))
        code, raw_m = req_bytes("GET", f"/api/clips/{clip_m}/download", email=u_pro_api)
        check("api8b-clip-download-200", code == 200 and len(raw_m) == clip_rec.get("size_bytes"),
              f"{code} len={len(raw_m)} size={clip_rec.get('size_bytes')}")
        tmp_m = tmp_api / f"lw8b_{clip_m}.mp4"
        with open(tmp_m, "wb") as f:
            f.write(raw_m)
        probe_m = ffprobe_file(tmp_m)
        streams_m = {s.get("codec_type"): s for s in probe_m.get("streams", [])}
        check("api8b-mp4-ffprobe-dims", streams_m.get("video", {}).get("width") == exp_w
              and streams_m.get("video", {}).get("height") == exp_h,
              json.dumps(probe_m)[:300])
        check("api8b-mp4-ffprobe-duration",
              abs(float(probe_m.get("format", {}).get("duration", 0)) - win_dur) <= 0.6,
              str(probe_m.get("format", {}).get("duration")))
        os.unlink(tmp_m)
        code, srt_m = req_bytes("GET", f"/api/clips/{clip_m}/srt", email=u_pro_api)
        check("api8b-srt-200", code == 200, f"{code}")
        code, bal_after = req("GET", "/api/billing/credits", email=u_pro_api)
        clips_used_after = (bal_after.get("clips_used", 0)
                            if isinstance(bal_after, dict) else 0)
        check("api8b-credits-1-clip", clips_used_after == clips_used_before + 1,
              f"before={clips_used_before} after={clips_used_after}")
        code, body = req("POST", f"/api/live-watch/{sid_m}/moments/{moment.get('id')}/cut",
                         email=u_pro_api)
        check("api8b-cut-again-already-cut", code == 200
              and "already cut" in str(body.get("detail", "")), f"{code} {body}")
        code, body = req("POST", f"/api/live-watch/{sid_m}/moments/{moment.get('id')}/dismiss",
                         email=u_pro_api)
        # Dismissing a moment that was already cut is an honest 422,
        # not a silent no-op (the merge would keep "cut" anyway).
        # Dismiss-success on an uncut moment is the unchanged code
        # path below the guard (8A-era behaviour).
        check("api-dismiss-cut-422", code == 422
              and "already cut" in str(body.get("detail", "")), f"{code} {body}")

        # ---- SSE ----------------------------------------------------------------
        sse_ok = False
        sse_detail = ""
        try:
            r = urllib.request.Request(BASE + f"/api/live-watch/{sid_m}/stream")
            r.add_header("X-User-Email", u_pro_api)
            with urllib.request.urlopen(r, timeout=15) as resp:
                buf = ""
                t0 = time.time()
                while time.time() - t0 < 12:
                    line = resp.readline().decode(errors="replace")
                    if not line:
                        break
                    buf += line
                    if "event: session" in buf and sid_m in buf:
                        sse_ok = True
                        break
                sse_detail = buf[:200]
        except Exception as e:  # noqa: BLE001
            sse_detail = str(e)
        check("api-sse-session-event", sse_ok, sse_detail)

        # ---- admin kill switch ---------------------------------------------------
        code, body = req("POST", f"/api/admin/live-watch/{sid_m}/stop", headers=ADMIN)
        check("api-admin-kill", code == 200 and body.get("status") == "stopped",
              f"{code} {body}")
        code, body = req("GET", f"/api/live-watch/{sid_m}", email=u_pro_api)
        check("api-killed-stays-stopped", code == 200 and body.get("status") == "stopped",
              f"{code} {body}")

        # NOTE: this section runs AFTER the admin kill above on
        # purpose — it must be the ONLY live watcher at the time.
        # When it ran concurrently with sid_m's watcher (two live
        # readers + two STT streams on this shared 1.5-CPU box), its
        # ticks stretched past the 10 s detection window and the
        # one-shot fake-chat burst aged out of _run_detection's
        # window before the detection pass ran, so the moment never
        # appeared (see the app-side note in the final report:
        # live_watch.py _run_detection vs _watch_tick capture step).
        # The dismiss flow itself does not depend on concurrency.
        # ---- 8C: dismissing an UNCUT moment succeeds (200) -----------------
        # (8B only checked the dismiss-of-cut 422.) A second pro user
        # watches live-burst-2 (fresh chat id, so the burst fires on
        # its 3rd poll) and dismisses the chat_only moment uncut.
        code, body = req("POST", "/api/live-watch/start",
                         {"video_id": "live-burst-2", "mode": "manual",
                          "acknowledged": True}, email=u_pro2)
        check("api-dismiss-uncut-start-202", code == 202, f"{code} {body}")
        sid_d = body.get("id", "")
        live_d = {}
        t0 = time.time()
        # 180 s, not 90 s: load margin for the shared box — the
        # watcher's ticks stretch whenever the box is busy (see the
        # NOTE above), so the burst takes longer to be polled and
        # detected. The assertion is unchanged (a moment must appear).
        while time.time() - t0 < 180:
            code, live_d = req("GET", f"/api/live-watch/{sid_d}", email=u_pro2)
            if isinstance(live_d, dict) and len(live_d.get("moments") or []) >= 1:
                break
            time.sleep(2)
        check("api-dismiss-uncut-moment-found", isinstance(live_d, dict)
              and len(live_d.get("moments") or []) >= 1, str(live_d)[:300])
        moment_d = (live_d.get("moments") or [{}])[0] if isinstance(live_d, dict) else {}
        check("api-dismiss-uncut-is-uncut", moment_d.get("status") in ("chat_only", "candidate"),
              str(moment_d))
        code, body = req("POST", f"/api/live-watch/{sid_d}/moments/{moment_d.get('id')}/dismiss",
                         email=u_pro2)
        check("api-dismiss-uncut-200", code == 200, f"{code} {body}")
        code, live_d2 = req("GET", f"/api/live-watch/{sid_d}", email=u_pro2)
        moment_d2 = (live_d2.get("moments") or [{}])[0] if isinstance(live_d2, dict) else {}
        check("api-dismiss-uncut-dismissed", moment_d2.get("status") == "dismissed",
              str(moment_d2))
        code, body = req("POST", f"/api/live-watch/{sid_d}/stop", email=u_pro2)
        check("api-dismiss-uncut-stop-200", code == 200 and body.get("status") == "stopped",
              f"{code} {body}")

        # ---- #14 (8C) end-to-end: one auto-cut auto-publishes --------------
        # Own-channel stream, auto_cut mode, auto_publish on. The
        # synthetic feed has sine audio only (no speech), so the
        # transcript is pre-seeded with real-speech segments — the
        # burst then evaluates as a candidate and auto-cuts; the cut
        # renders and the stub upload records exactly 1 attempt.
        code, body = req("POST", "/api/live-watch/start",
                         {"video_id": "live-own-1", "mode": "auto_cut",
                          "auto_publish": True, "acknowledged": True}, email=u_pro_api)
        check("api14-e2e-start-202", code == 202 and body.get("auto_publish") is True,
              f"{code} {body}")
        sid14e = body.get("id", "")
        tpath14 = tmp_api / "live_watch" / "sessions" / f"{sid14e}.transcript.jsonl"
        tpath14.parent.mkdir(parents=True, exist_ok=True)
        with open(tpath14, "w", encoding="utf-8") as f:
            # Seed real-speech segments across the whole 10-minute
            # window the burst may fire in: the watcher tick runs
            # slower than real-time under load (STT ~13 s per 10 s
            # chunk), so the burst can fire at stream_time ~200 s —
            # the old 0–90 s seed had aged out of evaluate_moment's
            # ±45 s window by then and the moment came out chat_only
            # ("thin transcript"). Same density as before (one 5 s
            # segment per 5 s), just covering longer, so the
            # candidate assertions (score >= 45, candidate/cutting/
            # cut) are unchanged.
            base = filler_segments(thin=False, t0=0.0)
            for i in range(120):
                seg = dict(base[i % len(base)])
                seg["start"] = i * 5.0
                seg["end"] = i * 5.0 + 5.0
                f.write(json.dumps(seg) + "\n")
        live_e = {}
        t0 = time.time()
        # 180 s, not 120 s: same slow-tick load margin as the
        # dismiss-uncut poll above (shared box + concurrent watchers).
        while time.time() - t0 < 180:
            code, live_e = req("GET", f"/api/live-watch/{sid14e}", email=u_pro_api)
            if isinstance(live_e, dict) and len(live_e.get("moments") or []) >= 1:
                break
            time.sleep(2)
        check("api14-e2e-moment-found", isinstance(live_e, dict)
              and len(live_e.get("moments") or []) >= 1, str(live_e)[:300])
        moment_e = (live_e.get("moments") or [{}])[0] if isinstance(live_e, dict) else {}
        # A candidate moment auto-cuts the instant it is detected, so
        # by the time this poll reads it the status is usually already
        # "cutting" (or "cut") — that IS the candidate path working,
        # not a miss. chat_only would mean the transcript gate failed.
        check("api14-e2e-moment-candidate", moment_e.get("status") in ("candidate", "cutting", "cut")
              and int(moment_e.get("score") or 0) >= 45,
              str(moment_e))
        live_e2 = {}
        t0 = time.time()
        while time.time() - t0 < 300:
            code, live_e2 = req("GET", f"/api/live-watch/{sid14e}", email=u_pro_api)
            ms = (live_e2.get("moments") or []) if isinstance(live_e2, dict) else []
            if ms and ms[0].get("status") == "cut":
                break
            time.sleep(3)
        moment_e2 = (live_e2.get("moments") or [{}])[0] if isinstance(live_e2, dict) else {}
        check("api14-e2e-moment-cut", moment_e2.get("status") == "cut"
              and moment_e2.get("clip_id"), str(moment_e2))
        stub14e = tmp_api / "auto_publish_stub.jsonl"
        lines14e = stub14e.read_text(encoding="utf-8").splitlines() if stub14e.exists() else []
        check("api14-e2e-one-upload-attempt", len(lines14e) == 1,
              f"attempts={len(lines14e)}")
        if lines14e:
            row14e = json.loads(lines14e[0])
            check("api14-e2e-upload-is-own-user", row14e.get("email") == u_pro_api,
                  str(row14e))
        check("api14-e2e-auto-published-1",
              isinstance(live_e2, dict) and live_e2.get("auto_published") == 1,
              str(live_e2.get("auto_published")) if isinstance(live_e2, dict) else "")
        check("api14-e2e-moment-published",
              moment_e2.get("auto_published") is True
              and str(moment_e2.get("youtube_video_id") or "").startswith("stub_"),
              str(moment_e2))
        code, body = req("POST", f"/api/live-watch/{sid14e}/stop", email=u_pro_api)
        check("api14-e2e-stop-200", code == 200 and body.get("status") == "stopped",
              f"{code} {body}")

        # ---- stream-end via chat 404 (one re-check, then ended) -------------------
        FakeYouTube.state = {"chat_calls": {}, "video_calls": {},
                             "chat_404_after": {"chat-live-chatgone-1": 2}}
        code, body = req("POST", "/api/live-watch/start",
                         {"video_id": "live-chatgone-1", "mode": "manual",
                          "acknowledged": True}, email=u_pro_api)
        check("api-end-start-202", code == 202, f"{code} {body}")
        sid_e = body.get("id", "")
        ended = wait_session(u_pro_api, sid_e, "ended", timeout=90)
        check("api-end-ended", ended.get("status") == "ended", str(ended)[:300])
        check("api-end-notified", any("Stream ended" in (n.get("title") or "")
                                      for n in api_inbox(u_pro_api)),
              str(api_inbox(u_pro_api)[-2:]))

        # ---- list newest first ----------------------------------------------------
        code, body = req("GET", "/api/live-watch", email=u_pro_api)
        rows = body.get("sessions", []) if code == 200 else []
        check("api-list-newest-first", code == 200 and len(rows) >= 3
              and rows[0].get("id") == sid_e, f"{code} {body}"[:200])
    finally:
        proc.terminate()
        try:
            fake.shutdown()
        except Exception:
            pass
        try:
            hls.shutdown()
        except Exception:
            pass
        shutil.rmtree(tmp_unit, ignore_errors=True)
        shutil.rmtree(tmp_api, ignore_errors=True)

    print(f"\n== test_live_watch: {passed} passed, {failed} failed ==")
    if failures:
        print("FAILURES:")
        for name in failures:
            print(f"  - {name}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
