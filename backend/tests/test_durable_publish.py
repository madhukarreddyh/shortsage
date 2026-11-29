"""W3 — Durable publish jobs + scheduled posts (2026-11-27).

Run:  .venv/bin/python backend/tests/test_durable_publish.py
Checks (stdlib only; own uvicorn on :8013; ALL data dirs temp —
live backend/data/ is never touched):
- Unit (JSON fallback store): idempotency at creation AND at claim
  (same key twice returns the first job; a retry never posts twice
  — stub uploader call count == 1); scheduled post survives a
  module reload ("restart") and fires at its time; missed-schedule
  catch-up on startup_recovery (flagged missed_schedule, original
  scheduled_for kept); crashed uploading job re-queued, processing
  job left alone; per-platform claim concurrency 1 (two claimers,
  one job -> exactly one runs; wrong-claim process_one_job stands
  down); platform isolation (an instagram claimer never gets a
  youtube job); two "instances" (8 racing threads) never claim the
  same job; stale-claim takeover after 120 s; quota/cap behaviour
  unchanged (uploads_today, quota_used_today/record_quota_use,
  posts_today); retention sweeper still refuses a project with a
  pending scheduled post (reads through publish_jobs, i.e. the
  store) and frees it after cancel.
- Live server on :8013: boot -> health 200 -> a pre-seeded due
  scheduled job is picked up by the per-platform worker on its own
  (attempts rise with no test-process call) -> kill server -> reboot
  -> the job record survives with attempts preserved.
- DB-backed tests (only with SHORTSAGE_PUBLISH_JOBS_DB_TEST=1):
  same create/claim/idempotency checks against the TEST Supabase
  project (ref rhldkaiklpxkhvslfrkf) with STORE=db. When the W1 DDL
  has not been run yet, PostgREST answers PGRST205/PGRST202 and
  every DB test reports BLOCKED-ON-DDL — never PASS. Keys come only
  from the test env file at runtime and are never printed.
"""
import importlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)

PORT = 8013
BASE = f"http://127.0.0.1:{PORT}"

RESULTS = []  # (name, status, detail) — status: PASS/FAIL/BLOCKED


def check(name, ok, detail=""):
    RESULTS.append((name, "PASS" if ok else "FAIL", detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def blocked(name, detail=""):
    RESULTS.append((name, "BLOCKED", detail))
    print(f"[BLOCKED] {name} — {detail}")


def fresh_env():
    """Temp data dirs for this process; workers OFF unless a test
    turns them on (tests drive process_one_job themselves)."""
    d = tempfile.mkdtemp(prefix="w3-publish-")
    os.environ["SHORTSAGE_PUBLISH_JOBS_DATA_DIR"] = d
    os.environ["SHORTSAGE_QUOTA_DATA_DIR"] = d
    os.environ["SHORTSAGE_PUBLISH_JOBS_DATA_DIR"] = d
    os.environ["SHORTSAGE_PUBLISH_JOBS_WORKERS_ENABLED"] = "0"
    os.environ["SHORTSAGE_PUBLISH_JOBS_STORE"] = "json"
    os.environ.pop("SUPABASE_URL", None)
    os.environ.pop("SUPABASE_SERVICE_KEY", None)
    os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
    return d


def load_publish_jobs():
    import app.publish_jobs as pj
    importlib.reload(pj)
    pj._reset_store_cache()
    pj._WORKER_STARTED.clear()
    return pj


USER = "w3@test.com"


def stub_uploader(counter, video_id="vid_w3_1"):
    def _up(job):
        counter["n"] += 1
        return {"video_id": video_id, "url": f"https://youtu.be/{video_id}",
                "privacy": "private", "actual_privacy": "private"}
    return _up


def test_idempotency_and_retry(pj):
    c = {"n": 0}
    j1 = pj.create_job(USER, "proj1", "clip1", "Clip 1", platform="youtube",
                       idempotency_key="idem-1")
    j2 = pj.create_job(USER, "proj1", "clip1", "Clip 1", platform="youtube",
                       idempotency_key="idem-1")
    check("idem: same key twice returns first job",
          j1["id"] == j2["id"] and len(pj.list_jobs_for_user(USER)) == 1,
          f"id={j1['id']}")
    out = pj.process_one_job(j1["id"], uploader=stub_uploader(c))
    check("idem: stub posts once, job published with platform id",
          out and out["status"] == "published"
          and out["platform_video_id"] == "vid_w3_1" and c["n"] == 1,
          f"status={out and out['status']} calls={c['n']}")
    j3 = pj.create_job(USER, "proj1", "clip1", "Clip 1", platform="youtube",
                       idempotency_key="idem-1")
    check("idem: replay AFTER publish returns the published job",
          j3["id"] == j1["id"] and j3["status"] == "published" and c["n"] == 1,
          f"status={j3['status']} calls={c['n']}")
    check("idem: reprocessing a published job is a no-op",
          pj.process_one_job(j1["id"], uploader=stub_uploader(c)) is None
          and c["n"] == 1, f"calls={c['n']}")
    # Retry path: a failing job, retried, posts exactly once.
    c2 = {"n": 0}
    jf = pj.create_job(USER, "proj1", "clipF", "Clip F", platform="youtube",
                       idempotency_key="idem-fail")
    for _ in range(3):
        pj.process_one_job(jf["id"], uploader=lambda job: (_ for _ in ()).throw(
            RuntimeError("boom")))
        jf = pj.get_job(jf["id"])
        # clear the backoff so the next attempt is due immediately
        pj._update_job(jf["id"], next_attempt_at=None)
    check("retry: 3 failed attempts -> failed",
          pj.get_job(jf["id"])["status"] == "failed"
          and pj.get_job(jf["id"])["attempts"] == 3,
          f"status={pj.get_job(jf['id'])['status']}")
    pj.retry_job(jf["id"], USER)
    out = pj.process_one_job(jf["id"], uploader=stub_uploader(c2, "vid_w3_2"))
    check("retry: retried job posts exactly once",
          out and out["status"] == "published" and c2["n"] == 1,
          f"calls={c2['n']}")
    check("retry: second process call after publish is a no-op",
          pj.process_one_job(jf["id"], uploader=stub_uploader(c2)) is None
          and c2["n"] == 1, f"calls={c2['n']}")


def test_scheduled_restart_and_missed(pj):
    c = {"n": 0}
    when = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
    j = pj.create_job(USER, "proj1", "clipS", "Sched", platform="youtube",
                      scheduled_for=when, idempotency_key="idem-sched")
    check("scheduled: job created in scheduled state",
          j["status"] == "scheduled" and j["scheduled_for"] == when,
          f"status={j['status']}")
    # "Restart": reload the module (fresh process state, same store).
    pj2 = load_publish_jobs()
    again = pj2.get_job(j["id"])
    check("restart: scheduled post survives a backend restart",
          again is not None and again["status"] == "scheduled"
          and again["scheduled_for"] == when,
          f"status={again and again['status']}")
    time.sleep(3)  # its time comes while the "backend" is down
    summary = pj2.startup_recovery()
    after = pj2.get_job(j["id"])
    check("missed: due scheduled post is re-queued on startup (catch-up)",
          after["status"] == "queued" and summary["missed_schedule"] == 1,
          f"status={after['status']} summary={summary}")
    check("missed: catch-up is visible on the job record",
          after.get("missed_schedule") is True
          and after.get("scheduled_for") == when,
          f"missed={after.get('missed_schedule')} scheduled_for kept={after.get('scheduled_for') == when}")
    out = pj2.process_one_job(j["id"], uploader=stub_uploader(c, "vid_w3_s"))
    check("missed: caught-up post fires exactly once at its (past) time",
          out and out["status"] == "published" and c["n"] == 1,
          f"calls={c['n']}")
    return pj2


def test_crash_recovery(pj):
    j = pj.create_job(USER, "proj1", "clipC", "Crash", platform="youtube",
                      idempotency_key="idem-crash")
    # Crashed worker: heartbeat 300 s old -> stale -> re-queued.
    pj._update_job(j["id"], status="uploading", attempts=1,
                   claimed_by="publish-youtube-999",
                   heartbeat_at=(datetime.now(timezone.utc)
                                 - timedelta(seconds=300)).isoformat())
    # Live worker: fresh heartbeat -> must NOT be stolen from.
    jlive = pj.create_job(USER, "proj1", "clipL", "Live", platform="youtube",
                          idempotency_key="idem-live-worker")
    pj._update_job(jlive["id"], status="running", attempts=1,
                   claimed_by="publish-youtube-777",
                   heartbeat_at=datetime.now(timezone.utc).isoformat())
    jp = pj.create_job(USER, "proj1", "clipP", "Proc", platform="youtube",
                       idempotency_key="idem-proc")
    pj._update_job(jp["id"], status="processing",
                   platform_video_id="vid_processing")
    summary = pj.startup_recovery()
    after = pj.get_job(j["id"])
    check("crash: stale uploading job re-queued with flag, attempts kept",
          after["status"] == "queued" and after.get("recovered_from_crash") is True
          and after["attempts"] == 1 and after.get("claimed_by") is None,
          f"status={after['status']} flag={after.get('recovered_from_crash')}")
    check("crash: fresh-heartbeat running job is left alone (live worker)",
          pj.get_job(jlive["id"])["status"] == "running",
          f"status={pj.get_job(jlive['id'])['status']}")
    check("crash: processing job left alone (platform may have it)",
          pj.get_job(jp["id"])["status"] == "processing"
          and summary["left_processing"] == 1,
          f"summary={summary}")
    # Drain the re-queued job so later claim tests start with exactly
    # one due job (a leftover due job would be a legitimate second
    # claim, not a concurrency failure).
    c = {"n": 0}
    out = pj.process_one_job(j["id"], uploader=stub_uploader(c, "vid_w3_c"))
    check("crash: re-queued job then publishes normally",
          out and out["status"] == "published" and c["n"] == 1,
          f"calls={c['n']}")


def test_claim_concurrency(pj):
    j = pj.create_job(USER, "proj1", "clipQ", "Claim", platform="youtube",
                      idempotency_key="idem-claim")
    results = {}

    def claim_as(name):
        results[name] = pj.claim_next_job("youtube", name)

    threads = [threading.Thread(target=claim_as, args=(f"w-{i}",))
               for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    winners = [v for v in results.values() if v is not None]
    check("concurrency: 8 racing claimers, exactly one wins",
          len(winners) == 1 and winners[0]["id"] == j["id"],
          f"winners={len(winners)}")
    winner = winners[0]["claimed_by"]
    claimed_row = pj.get_job(j["id"])
    check("claim: claim moves job to running and counts the attempt once (RPC parity)",
          claimed_row["status"] == "running" and claimed_row["attempts"] == 1,
          f"status={claimed_row['status']} attempts={claimed_row['attempts']}")
    check("concurrency: wrong-claim process stands down (no double post)",
          pj.process_one_job(j["id"], uploader=stub_uploader({"n": 0}),
                             expected_claim="someone-else") is None,
          f"winner={winner}")
    c = {"n": 0}
    out = pj.process_one_job(j["id"], uploader=stub_uploader(c, "vid_w3_q"))
    check("concurrency: a direct call (no claim) still drives a claimed job",
          out and out["status"] == "published" and c["n"] == 1,
          f"calls={c['n']}")
    check("claim: no double-count — attempts stays 1 after the claimed run",
          pj.get_job(j["id"])["attempts"] == 1,
          f"attempts={pj.get_job(j['id'])['attempts']}")
    check("concurrency: the claiming worker's call afterwards is a no-op",
          pj.process_one_job(j["id"], uploader=stub_uploader(c),
                             expected_claim=winner) is None and c["n"] == 1,
          f"calls={c['n']}")
    # Platform isolation.
    ji = pj.create_job(USER, "proj1", "clipI", "IG", platform="instagram",
                       idempotency_key="idem-iso")
    check("isolation: a youtube claimer never gets an instagram job",
          pj.claim_next_job("youtube", "w-yt") is None,
          "youtube claim returned None with only an instagram job due")
    got = pj.claim_next_job("instagram", "w-ig")
    check("isolation: an instagram claimer gets the instagram job",
          got is not None and got["id"] == ji["id"],
          f"got={got and got['id']}")
    # Stale-claim takeover.
    old = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
    pj._update_job(ji["id"], heartbeat_at=old)
    retaken = pj.claim_next_job("instagram", "w-ig2")
    check("stale-claim: a 300 s-old claim can be taken over",
          retaken is not None and retaken["claimed_by"] == "w-ig2",
          f"claimed_by={retaken and retaken.get('claimed_by')}")
    pj.release_claim(ji["id"], "w-ig2")
    check("release: claim given back, job claimable again",
          pj.claim_next_job("instagram", "w-ig3") is not None,
          "")


def test_file_lock_cross_process(pj):
    """Regression for the 2026-11-27 phase3 failure: two processes
    racing whole-table JSON writes lost updates (a published job
    reverted to queued, a failed job vanished from the admin
    failures list). A second process holding _jobs_file_lock must
    block this process's _update_job until it releases."""
    j = pj.create_job(USER, "proj1", "clipLK", "Lock", platform="youtube",
                      idempotency_key="idem-lock")
    child_src = (
        "import sys, time\n"
        "sys.path.insert(0, %r)\n"
        "from app import publish_jobs as pj\n"
        "pj._reset_store_cache()\n"
        "from app.publish_jobs import _jobs_file_lock\n"
        "with _jobs_file_lock():\n"
        "    print('child holding lock', flush=True)\n"
        "    time.sleep(5)\n"
        "print('child released', flush=True)\n" % BACKEND
    )
    child_path = os.path.join(tempfile.mkdtemp(prefix="w3-lockchild-"),
                             "hold_lock.py")
    with open(child_path, "w") as f:
        f.write(child_src)
    holder = subprocess.Popen(
        [sys.executable, child_path],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        # Wait until the child actually holds the lock (its print
        # comes from inside the with block), then time our update.
        first_line = holder.stdout.readline()
        t0 = time.time()
        pj._update_job(j["id"], title="Lock-updated")
        elapsed = time.time() - t0
        check("file-lock: cross-process write blocks until the lock releases",
              first_line.strip() == "child holding lock" and elapsed >= 3.0,
              f"first={first_line.strip()!r} elapsed={elapsed:.1f}s")
        check("file-lock: the blocked update still lands afterwards",
              pj.get_job(j["id"]).get("title") == "Lock-updated", "")
    finally:
        try:
            holder.wait(timeout=10)
        except subprocess.TimeoutExpired:
            holder.kill()


def test_quota_caps_unchanged(pj):
    quser = "w3quota@test.com"  # fresh user: earlier tests' jobs must not count
    pj.create_job(quser, "proj1", "clipU1", "U1", platform="youtube",
                  idempotency_key="idem-u1")
    pj.create_job(quser, "proj1", "clipU2", "U2", platform="instagram",
                  idempotency_key="idem-u2")
    check("caps: uploads_today counts queued attempts (2)",
          pj.uploads_today(quser) == 2, f"got={pj.uploads_today(quser)}")
    check("caps: uploads_today filters by platform",
          pj.uploads_today(quser, "youtube") == 1
          and pj.uploads_today(quser, "instagram") == 1, "")
    before = pj.quota_used_today("youtube")
    pj.record_quota_use("youtube", 1600)
    check("quota: record/use still tallies in api_quota_usage.json",
          pj.quota_used_today("youtube") == before + 1600,
          f"before={before} after={pj.quota_used_today('youtube')}")
    check("quota: posts_today counts attempts incl. scheduled",
          pj.posts_today("youtube") >= 1 and pj.posts_today("instagram") >= 1,
          f"yt={pj.posts_today('youtube')} ig={pj.posts_today('instagram')}")


def test_retention_sweeper(pj):
    from app import storage_sweep as sweep_mod
    proj = {"id": "proj-sweep", "name": "Sweep",
            "expires_at": (datetime.now(timezone.utc)
                           - timedelta(days=1)).isoformat()}
    orig = sweep_mod.projects_mod.list_projects
    sweep_mod.projects_mod.list_projects = lambda: [proj]
    try:
        j = pj.create_job(USER, "proj-sweep", "clipSW", "SW",
                          platform="youtube",
                          scheduled_for=(datetime.now(timezone.utc)
                                         + timedelta(hours=1)).isoformat(),
                          idempotency_key="idem-sweep")
        check("retention: expired project with pending scheduled post is skipped",
              sweep_mod.find_expired_projects() == []
              and [p["id"] for p in sweep_mod.find_skipped_projects()] == ["proj-sweep"],
              "")
        check("retention: has_pending_jobs reads the store",
              pj.has_pending_jobs_for_project("proj-sweep") is True, "")
        pj.cancel_job(j["id"], USER)
        check("retention: after cancel the project becomes expirable",
              [p["id"] for p in sweep_mod.find_expired_projects()] == ["proj-sweep"]
              and sweep_mod.find_skipped_projects() == [],
              "")
    finally:
        sweep_mod.projects_mod.list_projects = orig


def http_get(path, timeout=10):
    try:
        with urllib.request.urlopen(BASE + path, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, str(e)


def wait_health(proc, timeout=90):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, _ = http_get("/api/health", timeout=5)
        if code == 200:
            return True
        if proc.poll() is not None:
            return False
        time.sleep(2)
    return False


def test_live_restart():
    """Boot the real server on :8013 with a pre-seeded due scheduled
    job; the per-platform worker must pick it up on its own
    (attempts rise, no test-process call); kill it; reboot; the job
    record must survive with attempts preserved."""
    import socket
    # A previous run's server can leave the port in TIME_WAIT for a
    # few seconds; retry the probe instead of failing the test.
    port_free = False
    for _ in range(10):
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", PORT))
            port_free = True
        except OSError:
            time.sleep(1)
        finally:
            s.close()
        if port_free:
            break
    if not port_free:
        blocked("live-restart: port 8013 already in use", "cannot boot own server")
        return
    d = tempfile.mkdtemp(prefix="w3-live-")
    job_id = "pub_w3live001"
    when = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
    now = datetime.now(timezone.utc).isoformat()
    seed = {job_id: {
        "id": job_id, "user_id": USER, "project_id": "proj-live",
        "clip_id": "clip-live", "connection_id": "user",
        "platform": "youtube", "title": "Live", "description": "",
        "tags": [], "privacy": "private", "status": "scheduled",
        "platform_video_id": None, "platform_url": None,
        "actual_privacy": None, "forced_private": False,
        "error_code": None, "error_message": None, "deferred_reason": None,
        "next_attempt_at": None, "attempts": 0, "last_error": None,
        "scheduled_for": when, "timezone": "UTC",
        "idempotency_key": "idem-live", "page_id": None,
        "commercial_content": False, "music_consent": True, "is_aigc": False,
        "workspace_id": None, "connection_account": "",
        "claimed_by": None, "heartbeat_at": None,
        "missed_schedule": False, "recovered_from_crash": False,
        "created_at": now, "updated_at": now}}
    with open(os.path.join(d, "publish_jobs.json"), "w") as f:
        json.dump(seed, f)
    with open(os.path.join(d, "api_quota_usage.json"), "w") as f:
        json.dump({}, f)
    env = dict(os.environ)
    for var in ("SHORTSAGE_PUBLISH_JOBS_DATA_DIR", "SHORTSAGE_QUOTA_DATA_DIR",
                "SHORTSAGE_PUBLISH_JOBS_STORE"):
        env.pop(var, None)
    env.update({
        "SHORTSAGE_PUBLISH_JOBS_DATA_DIR": d,
        "SHORTSAGE_QUOTA_DATA_DIR": d,
        "SHORTSAGE_STORAGE_SWEEP_ENABLED": "0",
        "SHORTSAGE_PRO_WAIT_SWEEP_ENABLED": "0",
        # Workers ON (default): the per-platform claimers must run.
        "SHORTSAGE_PUBLISH_JOBS_WORKERS_ENABLED": "1",
        "SHORTSAGE_PUBLISH_JOBS_STORE": "json",
    })
    env.pop("SUPABASE_URL", None)
    env.pop("SUPABASE_SERVICE_KEY", None)
    env.pop("SUPABASE_SERVICE_ROLE_KEY", None)
    proc = subprocess.Popen(
        [os.path.join(BACKEND, ".venv", "bin", "uvicorn"), "app.main:app",
         "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=BACKEND, env=env,
        stdout=open(os.path.join(d, "server1.log"), "w"),
        stderr=subprocess.STDOUT)
    try:
        if not wait_health(proc):
            blocked("live-restart: server did not come up on :8013",
                    "see server log in temp dir")
            return
        check("live-restart: server boots, /api/health 200", True, "")
        # The worker runs the due job on its own: the real uploader
        # fails (no clip file) so attempts rise and it goes back to
        # queued with backoff — the point is the worker touched it
        # with no test-process call.
        attempts = None
        t0 = time.time()
        while time.time() - t0 < 30:
            with open(os.path.join(d, "publish_jobs.json")) as f:
                cur = json.load(f).get(job_id) or {}
            attempts = cur.get("attempts")
            if attempts and attempts >= 1:
                break
            time.sleep(1)
        check("live-restart: per-platform worker picks up the due job alone",
              attempts is not None and attempts >= 1,
              f"attempts={attempts}")
        with open(os.path.join(d, "publish_jobs.json")) as f:
            before = json.load(f).get(job_id) or {}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    # Reboot: the record must survive the restart.
    proc2 = subprocess.Popen(
        [os.path.join(BACKEND, ".venv", "bin", "uvicorn"), "app.main:app",
         "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=BACKEND, env=env,
        stdout=open(os.path.join(d, "server2.log"), "w"),
        stderr=subprocess.STDOUT)
    try:
        if not wait_health(proc2):
            check("live-restart: server reboots after kill", False,
                  "second boot did not come up")
            return
        with open(os.path.join(d, "publish_jobs.json")) as f:
            after = json.load(f).get(job_id) or {}
        check("live-restart: job record survives a backend restart",
              after.get("id") == job_id
              and after.get("attempts") == before.get("attempts"),
              f"attempts before={before.get('attempts')} after={after.get('attempts')}")
    finally:
        proc2.terminate()
        try:
            proc2.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc2.kill()


def _load_test_supabase_env():
    """Keys ONLY from the test env file at runtime; never printed."""
    path = (os.environ.get("SHORTSAGE_SUPABASE_TEST_ENV")
            or os.path.expanduser("~/workspace/.tmp/anticheat-test/supabase_test.env"))
    if not os.path.exists(path):
        return None
    vals = {}
    for line in open(path):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def test_db_backed():
    """DB tests, gated. Without the W1 DDL they report
    BLOCKED-ON-DDL (PGRST205/PGRST202) — never PASS."""
    vals = _load_test_supabase_env()
    if not vals or not vals.get("SUPABASE_URL"):
        blocked("db: test env file missing", "no keys available at runtime")
        return
    os.environ["SUPABASE_URL"] = vals["SUPABASE_URL"]
    os.environ["SUPABASE_SERVICE_KEY"] = (
        vals.get("SUPABASE_SERVICE_ROLE_KEY") or vals.get("SUPABASE_SERVICE_KEY") or "")
    os.environ["SHORTSAGE_PUBLISH_JOBS_STORE"] = "db"
    os.environ["SHORTSAGE_PUBLISH_JOBS_WORKERS_ENABLED"] = "0"
    pj = load_publish_jobs()
    if not pj._db_available():
        blocked("db: publish_jobs table reachable", "BLOCKED-ON-DDL (PGRST205: table missing)")
        blocked("db: create scheduled post survives restart", "BLOCKED-ON-DDL")
        blocked("db: idempotency (same key twice, retry never posts twice)", "BLOCKED-ON-DDL")
        blocked("db: claim_publish_job — two claimers, one job", "BLOCKED-ON-DDL")
        blocked("db: per-platform claim isolation", "BLOCKED-ON-DDL")
        return
    # Table exists — run the real DB checks (cleanup afterwards).
    created_ids = []
    try:
        j = pj.create_job("w3db@test.com", "proj-db", "clip-db", "DB",
                          platform="youtube", idempotency_key="idem-w3db-1")
        created_ids.append(j["id"])
        check("db: create returns a row-backed job",
              j["id"].startswith("pub_") and j["status"] == "queued", f"id={j['id']}")
        j2 = pj.create_job("w3db@test.com", "proj-db", "clip-db", "DB",
                           platform="youtube", idempotency_key="idem-w3db-1")
        check("db: same idempotency key returns the first job",
              j2["id"] == j["id"], "")
        got = pj.get_job(j["id"])
        check("db: row re-read from the table (restart-equivalent)",
              got is not None and got["idempotency_key"] == "idem-w3db-1", "")
        c = {"n": 0}
        claimed = pj.claim_next_job("youtube", "w3db-worker-1")
        check("db: RPC claims the due job for its platform",
              claimed is not None and claimed["id"] == j["id"],
              f"claimed={claimed and claimed['id']}")
        again = pj.claim_next_job("youtube", "w3db-worker-2")
        check("db: second claimer gets nothing (SKIP LOCKED)",
              again is None or again["id"] != j["id"], "")
        out = pj.process_one_job(j["id"], uploader=stub_uploader(c, "vid_w3db"),
                                 expected_claim="w3db-worker-1")
        check("db: claimed job publishes once via stub",
              out and out["status"] == "published" and c["n"] == 1,
              f"calls={c['n']}")
        check("db: platform video id recorded on the row",
              pj.get_job(j["id"]).get("platform_video_id") == "vid_w3db", "")
    finally:
        for job_id in created_ids:
            try:
                pj._db_request("DELETE", "/rest/v1/publish_jobs",
                               params={"id": f"eq.{job_id}"})
            except Exception:
                pass


def main():
    fresh_env()
    pj = load_publish_jobs()
    check("store: JSON fallback selected without Supabase config",
          pj.store_backend() == "json", f"backend={pj.store_backend()}")
    test_idempotency_and_retry(pj)
    pj = test_scheduled_restart_and_missed(pj)
    test_crash_recovery(pj)
    test_claim_concurrency(pj)
    test_file_lock_cross_process(pj)
    test_quota_caps_unchanged(pj)
    test_retention_sweeper(pj)
    test_live_restart()
    if os.environ.get("SHORTSAGE_PUBLISH_JOBS_DB_TEST") == "1":
        test_db_backed()
    else:
        blocked("db: DB-backed tests (not requested)",
                "set SHORTSAGE_PUBLISH_JOBS_DB_TEST=1 to run against the TEST project")
    print("\n==== W3 test_durable_publish summary ====")
    for name, status, detail in RESULTS:
        print(f"{status:8} {name}" + (f" — {detail}" if detail else ""))
    n_pass = sum(1 for _, s, _ in RESULTS if s == "PASS")
    n_fail = sum(1 for _, s, _ in RESULTS if s == "FAIL")
    n_block = sum(1 for _, s, _ in RESULTS if s == "BLOCKED")
    print(f"PASS {n_pass}  FAIL {n_fail}  BLOCKED {n_block}")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
