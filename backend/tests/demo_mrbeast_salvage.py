"""Salvage the MrBeast demo render after the first demo server was killed
mid-render by the parallel gateway agent's dev-server restart.

The upload + both analyses already succeeded and their records are durable
on disk (backend/data/analysis/5b4234f1-....json: 247 segments, 4 highlights
at the recommended 60s, ai_status fallback). This script:
  1. starts its own server on :8155 (ADMIN_TOKEN=test123, Supabase blanked)
  2. re-uploads the SAME MrBeast MP4 (new project id)
  3. restores the saved analysis record onto the new project id
     (same video -> same transcript; only the project_id field is updated)
  4. renders ONLY the 4th highlight (the one the kill interrupted)
  5. ffprobes all 4 clips, copies them to data/demo/mrbeast/clips/
     and writes data/demo/mrbeast/demo_report.json

Nothing is published anywhere. Run:
  python tests/demo_mrbeast_salvage.py
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

PORT = 8155
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = "test123"
USER = "demo@test.com"
OLD_PID = "5b4234f1-a7e0-4c50-84d3-eb65aac11da0"
VIDEO = os.path.join(os.path.dirname(__file__), "..", "data", "demo", "mrbeast",
                     "mrbeast-pizza-480p.mp4")
OUT_DIR = os.path.join(os.path.dirname(__file__), "..", "data", "demo", "mrbeast")
ROOT = os.path.join(os.path.dirname(__file__), "..")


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
        with urllib.request.urlopen(r, timeout=300) as resp:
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
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=300)
    conn.request("POST", "/api/upload", body=body,
                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                          "X-User-Email": USER})
    resp = conn.getresponse()
    data = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, data


def wait_job(job_id, want_status="done", timeout=900):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        try:
            code, last = req_json("GET", f"/api/jobs/{job_id}/progress")
        except Exception as e:
            print(f"  poll error (server busy?): {e}", flush=True)
            time.sleep(5)
            continue
        if code == 200 and last.get("status") == want_status:
            return last
        if code == 200 and last.get("status") == "failed":
            return last
        time.sleep(5)
    return last


def wait_project_ready(project_id, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, proj = req_json("GET", f"/api/projects/{project_id}")
        if code == 200 and proj.get("status") == "ready":
            return proj
        time.sleep(3)
    return {}


def ffprobe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout or "{}")


def main():
    print("== MrBeast demo salvage: own server on :8155 ==", flush=True)
    old_analysis = json.load(open(os.path.join(ROOT, "data", "analysis", OLD_PID + ".json")))
    old_clips = json.load(open(os.path.join(ROOT, "data", "clips", OLD_PID + ".json")))
    old_clips = old_clips if isinstance(old_clips, list) else old_clips.get("clips", [])
    fourth = [h for h in old_analysis["highlights"]
              if abs(h["start"] - 332.5) < 0.5][0]
    print(f"4th highlight to render: {fourth['title']} "
          f"{fourth['start']}-{fourth['end']} score {fourth.get('score')}", flush=True)

    env = dict(os.environ, ADMIN_TOKEN=ADMIN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    report = {
        "video": {
            "title": "I Ate The World's Largest Slice Of Pizza",
            "url": "https://youtu.be/Rj_vssRaZlQ",
            "channel": "MrBeast",
            "duration_sec": 482.074,
            "file": "mrbeast-pizza-480p.mp4",
            "size_bytes": 37659333,
        },
        "project_id": OLD_PID,
        "analysis": {
            "ai_status_first": "configured",
            "ai_status_final": old_analysis.get("ai_status"),
            "ai_error": old_analysis.get("ai_error"),
            "language": old_analysis.get("language"),
            "segments": len(old_analysis.get("segments", [])),
            "max_clip_sec": old_analysis.get("max_clip_sec"),
            "recommended_max_clip_sec": old_analysis.get("recommended_max_clip_sec"),
            "recommended_reason": old_analysis.get("recommended_reason"),
            "highlights": old_analysis.get("highlights", []),
        },
        "note": ("First demo run: upload + 2 analyses + save + render all succeeded; "
                 "the render job was interrupted when the parallel gateway agent "
                 "restarted the dev servers and killed the demo server mid-render "
                 "(3 of 4 clips done). This salvage re-rendered only the 4th clip "
                 "from the saved analysis of the same video."),
        "clips": [],
    }
    try:
        for _ in range(30):
            try:
                code, _ = req_json("GET", "/api/health")
                if code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        code, _ = req_json("POST", "/api/admin/rate-limits/reset",
                           body={}, headers={"X-Admin-Token": ADMIN})
        print(f"rate-reset: {code}", flush=True)
        code, _ = req_json("POST", "/api/admin/credits/grant",
                           body={"email": USER, "minutes": 0, "clips": 100,
                                 "reason": "mrbeast demo salvage top-up"},
                           headers={"X-Admin-Token": ADMIN})
        print(f"credits-topup: {code}", flush=True)
        code, _ = req_json("POST", f"/api/admin/users/{USER}/plan",
                           body={"plan_slug": "creator", "billing": "monthly"},
                           headers={"X-Admin-Token": ADMIN})
        print(f"set-creator-plan: {code}", flush=True)

        code, up = upload_file(VIDEO)
        print(f"re-upload: {code}", flush=True)
        assert code == 202, f"upload failed {code} {up}"
        new_pid = up["project"]["id"]
        wait_project_ready(new_pid)
        print(f"new project ready: {new_pid}", flush=True)

        # Restore the saved analysis (same video) onto the new project.
        restored = dict(old_analysis)
        restored["project_id"] = new_pid
        with open(os.path.join(ROOT, "data", "analysis", new_pid + ".json"),
                  "w", encoding="utf-8") as f:
            json.dump(restored, f, ensure_ascii=False)
        print("analysis restored onto new project", flush=True)

        code, body = req_json("PATCH", f"/api/projects/{new_pid}/clip-duration",
                              body={"max_clip_sec": 60})
        print(f"set duration 60s: {code}", flush=True)
        code, body = req_json("PATCH", f"/api/projects/{new_pid}/highlights",
                              body={"selected": [fourth]})
        print(f"save 4th highlight only: {code}", flush=True)
        assert code == 200, f"save highlights {code} {body}"
        code, rn = req_json("POST", f"/api/projects/{new_pid}/render", body={})
        print(f"render: {code}", flush=True)
        assert code == 202, f"render {code} {rn}"
        st = wait_job(rn["job"]["id"])
        print(f"render job: {st.get('status')}", flush=True)
        assert st.get("status") == "done", f"render failed: {st}"
        code, clips_body = req_json("GET", f"/api/projects/{new_pid}/clips")
        new_clips = clips_body.get("clips", [])
        print(f"newly rendered: {len(new_clips)} clip(s)", flush=True)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    # Gather all 4 clips (3 from the first run + 1 salvaged), ffprobe, copy.
    clips_dir = os.path.join(OUT_DIR, "clips")
    os.makedirs(clips_dir, exist_ok=True)
    # Remove the 0-byte orphan partial from the killed render.
    for name in os.listdir(os.path.join(ROOT, "data", "clips", OLD_PID)):
        p = os.path.join(ROOT, "data", "clips", OLD_PID, name)
        if os.path.getsize(p) == 0:
            print(f"removing 0-byte orphan: {name}", flush=True)
            os.remove(p)
    all_clips = list(old_clips) + list(new_clips)
    all_clips.sort(key=lambda c: c.get("start", 0))
    for i, clip in enumerate(all_clips, start=1):
        pid = OLD_PID if clip in old_clips else new_pid
        src = os.path.join(ROOT, "data", "clips", pid, f"{clip['id']}.mp4")
        probe = ffprobe(src)
        streams = {s.get("codec_type"): s for s in probe.get("streams", [])}
        v = streams.get("video", {})
        entry = {
            "title": clip.get("title"),
            "start": clip.get("start"),
            "end": clip.get("end"),
            "duration_sec": round(float(probe.get("format", {}).get("duration", clip.get("duration_sec", 0))), 2),
            "score": clip.get("score"),
            "score_reason": clip.get("score_reason"),
            "width": v.get("width"),
            "height": v.get("height"),
            "size_bytes": clip.get("size_bytes"),
            "file": f"{i:02d}-{clip['id']}.mp4",
        }
        shutil.copyfile(src, os.path.join(clips_dir, entry["file"]))
        srt_src = os.path.join(ROOT, "data", "clips", pid, f"{clip['id']}.srt")
        if os.path.exists(srt_src):
            shutil.copyfile(srt_src, os.path.join(clips_dir, f"{i:02d}-{clip['id']}.srt"))
        report["clips"].append(entry)
        print(f"  clip {i}: {entry['title']} {entry['duration_sec']}s "
              f"{entry['width']}x{entry['height']} score={entry['score']}", flush=True)
    with open(os.path.join(OUT_DIR, "demo_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(f"report saved: {os.path.join(OUT_DIR, 'demo_report.json')}", flush=True)


if __name__ == "__main__":
    main()
