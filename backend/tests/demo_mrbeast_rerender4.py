"""Re-render ONLY the 4th MrBeast highlight (332.47-341.31) on a fresh own
server (:8156) to get a clean server-side 'done' record. The clip file
itself already exists and is verified valid (orphaned ffmpeg from the
salvage run finished it); this run is for the clean job completion.
Server stderr is captured to tests/logs/srv8156.log so a server death
leaves evidence this time. Run:
  python tests/demo_mrbeast_rerender4.py
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

PORT = 8156
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = "test123"
USER = "demo@test.com"
OLD_PID = "5b4234f1-a7e0-4c50-84d3-eb65aac11da0"
VIDEO = os.path.join(os.path.dirname(__file__), "..", "data", "demo", "mrbeast",
                     "mrbeast-pizza-480p.mp4")
ROOT = os.path.join(os.path.dirname(__file__), "..")
LOG = os.path.join(ROOT, "tests", "logs", "srv8156.log")


def req(method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", USER)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def req_json(method, path, body=None, headers=None):
    code, raw = req(method, path, body, headers)
    try:
        return code, json.loads(raw or b"{}")
    except Exception:
        return code, {}


def upload_file(path):
    import http.client
    import mimetypes
    import uuid

    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        content = f.read()
    ctype = mimetypes.guess_type(path)[0] or "video/mp4"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{os.path.basename(path)}\"\r\nContent-Type: {ctype}\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\ncreator\r\n--{boundary}--\r\n".encode()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    conn.request("POST", "/api/upload", body=body,
                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                          "X-User-Email": USER})
    resp = conn.getresponse()
    data = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, data


def main():
    old_analysis = json.load(open(os.path.join(ROOT, "data", "analysis", OLD_PID + ".json")))
    fourth = [h for h in old_analysis["highlights"] if abs(h["start"] - 332.5) < 0.5][0]
    env = dict(os.environ, ADMIN_TOKEN=ADMIN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    logf = open(LOG, "wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        for _ in range(30):
            try:
                code, _ = req_json("GET", "/api/health")
                if code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        print("server up", flush=True)
        req_json("POST", "/api/admin/rate-limits/reset", body={},
                 headers={"X-Admin-Token": ADMIN})
        req_json("POST", "/api/admin/credits/grant",
                 body={"email": USER, "minutes": 0, "clips": 100,
                       "reason": "mrbeast rerender4 top-up"},
                 headers={"X-Admin-Token": ADMIN})
        req_json("POST", f"/api/admin/users/{USER}/plan",
                 body={"plan_slug": "creator", "billing": "monthly"},
                 headers={"X-Admin-Token": ADMIN})
        code, up = upload_file(VIDEO)
        assert code == 202, f"upload {code} {up}"
        new_pid = up["project"]["id"]
        print(f"new project: {new_pid}", flush=True)
        for _ in range(60):
            code, proj = req_json("GET", f"/api/projects/{new_pid}")
            if code == 200 and proj.get("status") == "ready":
                break
            time.sleep(3)
        restored = dict(old_analysis)
        restored["project_id"] = new_pid
        with open(os.path.join(ROOT, "data", "analysis", new_pid + ".json"),
                  "w", encoding="utf-8") as f:
            json.dump(restored, f, ensure_ascii=False)
        print("analysis restored", flush=True)
        req_json("PATCH", f"/api/projects/{new_pid}/clip-duration",
                 body={"max_clip_sec": 60})
        code, body = req_json("PATCH", f"/api/projects/{new_pid}/highlights",
                              body={"selected": [fourth]})
        assert code == 200, f"save {code} {body}"
        code, rn = req_json("POST", f"/api/projects/{new_pid}/render", body={})
        assert code == 202, f"render {code} {rn}"
        job_id = rn["job"]["id"]
        print(f"render job {job_id} started", flush=True)
        deadline = time.time() + 600
        last = {}
        while time.time() < deadline:
            try:
                code, last = req_json("GET", f"/api/jobs/{job_id}/progress")
            except Exception as e:
                print(f"poll error: {e}", flush=True)
                time.sleep(5)
                continue
            print(f"poll: {last.get('status')} {last.get('percent')}% "
                  f"{last.get('message')}", flush=True)
            if last.get("status") in ("done", "failed"):
                break
            time.sleep(5)
        print(f"FINAL: {last.get('status')} percent={last.get('percent')} "
              f"error={last.get('error')}", flush=True)
        print(f"NEW_PROJECT_ID={new_pid}", flush=True)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        logf.close()


if __name__ == "__main__":
    main()
