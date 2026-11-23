#!/usr/bin/env python3
"""Run the real ShortSage pipeline on a video file and print a
benchmark summary table.

Usage:
    python run_benchmark.py --file sample.mp4 --clips 3 --concurrency 1 3

By default the script starts its own backend (uvicorn on a free
port, all data in a temp dir or --data-dir, Supabase blanked) so it
never touches the live backend/data/. It uploads the file once per
concurrency slot, runs the real pipeline on each copy (upload ->
analyse -> render N clips), reads the measured stage timings back
from the Cost test API, and prints a summary table.

--concurrency takes one or more levels (e.g. 1 3). Each level runs
that many copies of the file at once. NOTE: the in-process queue
runs at most 2 jobs at once (see backend/app/queue.py), so a level
of 3 submits 3 jobs and 2 run at a time — the table reports the
measured wall time honestly, it does not pretend 3 ran in parallel.

The benchmark user is given a large weekly-minutes override (and
the Creator plan) through the admin API first, so a long video is
never blocked by usage limits mid-run. Pass --base-url to run
against an existing backend instead (with --admin-email /
--admin-password for the admin login); the script then does not
start or stop any server.
"""
import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

BACKEND = os.path.abspath(os.path.dirname(__file__))
sys.path.insert(0, BACKEND)

ADMIN_TOKEN = "test123"
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_CONTACT_DATA_DIR",
    "SHORTSAGE_COUNTRY_DATA_DIR", "SHORTSAGE_CREDITS_DATA_DIR",
    "SHORTSAGE_CUSTOM_AI_DATA_DIR", "SHORTSAGE_DEVICES_DATA_DIR",
    "SHORTSAGE_EMAIL_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_JOB_TIMINGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_OFFERS_DATA_DIR",
    "SHORTSAGE_PAGES_DATA_DIR", "SHORTSAGE_PAYMENTS_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR", "SHORTSAGE_RATIOS_DATA_DIR",
    "SHORTSAGE_RAZORPAY_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TOPUPS_DATA_DIR", "SHORTSAGE_TURNSTILE_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USER_WATERMARK_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
]


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Client:
    def __init__(self, base: str, user: str):
        self.base = base
        self.user = user
        self.admin_cookie = ""

    def req(self, method, path, body=None, headers=None, timeout=120):
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        if self.admin_cookie and "Cookie" not in h:
            h["Cookie"] = self.admin_cookie
        h.setdefault("X-User-Email", self.user)
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=timeout) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.load(e)
            except Exception:
                return e.code, {}
        except Exception as e:
            return 0, {"error": str(e)}

    def upload(self, filepath: str, plan_slug: str = "creator"):
        boundary = "----" + uuid.uuid4().hex
        h = {"Content-Type": f"multipart/form-data; boundary={boundary}",
             "X-User-Email": self.user}
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\n"
                f"{plan_slug}\r\n").encode()
        filename = os.path.basename(filepath)
        with open(filepath, "rb") as f:
            content = f.read()
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                 f"filename=\"{filename}\"\r\nContent-Type: video/mp4\r\n\r\n").encode() \
            + content + f"\r\n--{boundary}--\r\n".encode()
        r = urllib.request.Request(self.base + "/api/upload", data=body, method="POST", headers=h)
        try:
            with urllib.request.urlopen(r, timeout=600) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.load(e)
            except Exception:
                return e.code, {}
        except Exception as e:
            return 0, {"error": str(e)}

    def admin_login(self, email: str, password: str) -> bool:
        data = json.dumps({"email": email, "password": password}).encode()
        r = urllib.request.Request(self.base + "/api/admin/login", data=data, method="POST",
                                   headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                cookie = next((v for k, v in resp.headers.items() if k.lower() == "set-cookie"), "")
                if resp.status == 200 and cookie.startswith("shortsage-admin="):
                    self.admin_cookie = cookie.split(";", 1)[0]
                    return True
        except Exception:
            pass
        return False

    def wait_job(self, job_id: str, want: str = "done", timeout: int = 1800):
        t0 = time.time()
        while time.time() - t0 < timeout:
            code, body = self.req("GET", f"/api/jobs/{job_id}/progress")
            job = body.get("job") or body
            if job.get("status") in (want, "failed"):
                return job
            time.sleep(3)
        return {}

    def wait_project_ready(self, pid: str, timeout: int = 300) -> bool:
        t0 = time.time()
        while time.time() - t0 < timeout:
            code, body = self.req("GET", f"/api/projects/{pid}")
            if body.get("status") == "ready":
                return True
            time.sleep(2)
        return False


def run_one_level(client: Client, filepath: str, clips: int, concurrency: int):
    """Run the full pipeline on `concurrency` copies of the file.
    Returns the per-job timing records for this level."""
    print(f"\n== concurrency {concurrency}: {concurrency} cop{'y' if concurrency == 1 else 'ies'} of "
          f"{os.path.basename(filepath)} ==")
    t_level0 = time.time()
    projects = []
    for i in range(concurrency):
        code, up = client.upload(filepath)
        pid = (up.get("project") or {}).get("id") or ""
        if code not in (200, 202) or not pid:
            print(f"  copy {i + 1}: upload failed ({code}) {json.dumps(up)[:200]}")
            continue
        ok = client.wait_project_ready(pid)
        print(f"  copy {i + 1}: uploaded, project {pid[:8]}… ready={ok}")
        if not ok:
            continue
        projects.append(pid)
    # Analyse all copies, then wait for all of them.
    analyze_jobs = {}
    for pid in projects:
        code, an = client.req("POST", f"/api/projects/{pid}/analyze", body={})
        analyze_jobs[pid] = (an.get("job") or {}).get("id", "")
        print(f"  {pid[:8]}…: analyze started ({code})")
    for pid in projects:
        job = client.wait_job(analyze_jobs[pid], timeout=1800) if analyze_jobs[pid] else {}
        print(f"  {pid[:8]}…: analyze {job.get('status')}")
    # Render up to `clips` highlights per project (or one custom clip
    # when the analysis found none), then wait for all renders.
    render_jobs = {}
    for pid in projects:
        code, analysis = client.req("GET", f"/api/projects/{pid}/analysis")
        highlights = (analysis or {}).get("highlights") or []
        if not highlights:
            client.req("PATCH", f"/api/projects/{pid}/highlights",
                       body={"selected": [{"start": 0, "end": 30, "title": "Sample clip"}]})
            print(f"  {pid[:8]}…: no highlights — using one custom clip")
        elif len(highlights) > clips:
            client.req("PATCH", f"/api/projects/{pid}/highlights",
                       body={"selected": highlights[:clips]})
        code, body = client.req("POST", f"/api/projects/{pid}/render", body={})
        render_jobs[pid] = (body.get("job") or {}).get("id", "")
        print(f"  {pid[:8]}…: render started ({code}), "
              f"{min(len(highlights) or 1, clips)} clip(s)")
    for pid in projects:
        job = client.wait_job(render_jobs[pid], timeout=1200) if render_jobs[pid] else {}
        print(f"  {pid[:8]}…: render {job.get('status')}")
    wall = time.time() - t_level0
    # Pull the timing records for this level's projects.
    code, jobs_body = client.req("GET", "/api/admin/cost-test/jobs?limit=200",
                                 headers={"Cookie": client.admin_cookie})
    records = [r for r in (jobs_body.get("jobs") or []) if r.get("project_id") in projects]
    return records, wall


def fmt_table(rows, headers):
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    line = " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    sep = "-+-".join("-" * w for w in widths)
    out = [line, sep]
    for row in rows:
        out.append(" | ".join(str(c).ljust(widths[i]) for i, c in enumerate(row)))
    return "\n".join(out)


def main():
    # Unbuffered progress lines: when stdout is redirected to a log
    # file the run's progress must still be visible while it runs.
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="Benchmark the real ShortSage pipeline.")
    ap.add_argument("--file", required=True, help="Video file to run through the pipeline.")
    ap.add_argument("--clips", type=int, default=3, help="Clips to render per job (default 3).")
    ap.add_argument("--concurrency", type=int, nargs="+", default=[1],
                    help="Concurrency level(s), e.g. --concurrency 1 3.")
    ap.add_argument("--user", default="benchmark@test.com", help="Benchmark user email.")
    ap.add_argument("--data-dir", default=None,
                    help="Keep the backend data dir here (default: a temp dir, deleted afterwards).")
    ap.add_argument("--base-url", default=None,
                    help="Run against an existing backend instead of starting one.")
    ap.add_argument("--admin-email", default=ADMIN_EMAIL)
    ap.add_argument("--admin-password", default=ADMIN_PASSWORD)
    args = ap.parse_args()

    if not os.path.isfile(args.file):
        print(f"File not found: {args.file}")
        sys.exit(2)
    filepath = os.path.abspath(args.file)
    if args.clips < 1:
        print("--clips must be at least 1")
        sys.exit(2)

    proc = None
    data_dir = args.data_dir
    base = args.base_url
    if base is None:
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        data_dir = data_dir or tempfile.mkdtemp(prefix="benchmark_")
        env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
                   SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
        for var in _DATA_DIR_VARS:
            env[var] = data_dir
        env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(data_dir, "uploads")
        env["SHORTSAGE_ADMIN_DATA_DIR"] = data_dir
        salt = os.urandom(16)
        env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = json.dumps({
            "email": args.admin_email, "salt": salt.hex(),
            "password_hash": hashlib.pbkdf2_hmac(
                "sha256", args.admin_password.encode(), salt, 200_000).hex(),
        })
        print(f"Starting a scratch backend on {base} (data in {data_dir}) …")
        proc = subprocess.Popen(
            [os.path.join(BACKEND, ".venv", "bin", "uvicorn"), "app.main:app",
             "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=BACKEND, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = Client(base, args.user)
    try:
        for _ in range(30):
            code, _ = client.req("GET", "/api/health")
            if code == 200:
                break
            time.sleep(1)
        if code != 200:
            print("Backend did not come up.")
            sys.exit(1)
        if not client.admin_login(args.admin_email, args.admin_password):
            print("Admin login failed.")
            sys.exit(1)
        # The benchmark user gets the Creator plan and a large weekly
        # override so a long video is never blocked mid-run.
        client.req("POST", f"/api/admin/users/{args.user}/plan",
                   body={"plan_slug": "creator", "billing": "monthly"},
                   headers={"Cookie": client.admin_cookie})
        code, _ = client.req("PUT", f"/api/admin/users/{args.user}/overrides",
                             body={"weekly_minutes": 100000, "reason": "benchmark"},
                             headers={"Cookie": client.admin_cookie})
        print(f"Benchmark user ready (plan=creator, weekly override set: {code}).")
        print("NOTE: the in-process queue runs at most 2 jobs at once, so a")
        print("concurrency above 2 queues the extra jobs — wall time shows it.")

        all_records = []
        level_rows = []
        for level in args.concurrency:
            records, wall = run_one_level(client, filepath, args.clips, level)
            all_records.extend(records)
            # Per-project end-to-end numbers for this level.
            by_project: dict[str, dict] = {}
            for r in records:
                key = r.get("project_id") or r["job_id"]
                bucket = by_project.setdefault(key, {"minutes": None, "seconds": 0.0})
                bucket["seconds"] += float(r.get("total_server_seconds") or 0)
                if r.get("video_minutes"):
                    bucket["minutes"] = float(r["video_minutes"])
            tot_s = sum(b["seconds"] for b in by_project.values() if b["minutes"])
            tot_m = sum(b["minutes"] for b in by_project.values() if b["minutes"])
            avg = round(tot_s / tot_m, 2) if tot_m else None
            level_rows.append([level, len(by_project), f"{tot_m:.2f}", f"{tot_s:.1f}",
                               f"{avg}" if avg is not None else "—", f"{wall:.0f}s"])

        # --- Summary table ---
        print("\n================ BENCHMARK SUMMARY ================")
        print(f"File: {os.path.basename(filepath)}  Clips per job: {args.clips}")
        print(fmt_table(level_rows, ["concurrency", "jobs", "video min", "server s",
                                     "server s / video min", "wall time"]))
        print("\nPer-job stage timings:")
        job_rows = []
        for r in sorted(all_records, key=lambda x: (x.get("project_id") or "", x.get("kind") or "")):
            stages = ", ".join(f"{s['stage']}={s['seconds']}s" for s in r.get("stages") or [])
            job_rows.append([r.get("kind") or "?", (r.get("video_name") or "")[:24],
                             f"{r.get('video_minutes') or '—'}",
                             f"{r.get('total_server_seconds') or '—'}",
                             f"{r.get('server_seconds_per_video_minute') or '—'}",
                             r.get("status") or "?", stages[:110]])
        print(fmt_table(job_rows, ["kind", "video", "video min", "server s", "s/min", "status", "stages"]))
        code, summary = client.req("GET", "/api/admin/cost-test",
                                   headers={"Cookie": client.admin_cookie})
        if code == 200:
            print("\nCost test (all measured jobs on this backend):")
            print(f"  avg server seconds / video minute: {summary.get('avg_server_seconds_per_video_minute')}")
            for m in summary.get("by_model") or []:
                print(f"    model {m['model']}: {m['avg_server_seconds_per_video_minute']} s/min "
                      f"({m['jobs']} jobs, {m['video_minutes']} video min)")
            print(f"  avg CPU: {summary.get('avg_cpu_percent')}%  avg peak RAM: "
                  f"{summary.get('avg_peak_rss_mb')} MB")
            print(f"  monthly capacity (default settings): "
                  f"{summary.get('monthly_capacity_video_minutes')} video minutes")
        report = {
            "file": filepath, "clips": args.clips,
            "concurrency_levels": args.concurrency,
            "levels": [{"concurrency": int(r[0]), "jobs": int(r[1]),
                        "video_minutes": float(r[2]), "total_server_seconds": float(r[3]),
                        "avg_server_seconds_per_video_minute": (float(r[4]) if r[4] != "—" else None),
                        "wall_seconds": r[5]} for r in level_rows],
            "jobs": all_records,
            "cost_test": summary if code == 200 else None,
        }
        report_path = os.path.join(data_dir or tempfile.gettempdir(), "benchmark_report.json")
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        print(f"\nFull JSON report: {report_path}")
        if data_dir:
            print(f"Backend data kept in: {data_dir}")
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
