"""MrBeast demo: run a real big-YouTuber video end-to-end through
ShortSage on its own test server (port 8154, ADMIN_TOKEN=test123,
Supabase blanked) and save the rendered clips + a report under
backend/data/demo/mrbeast/.

Flow: grant demo@test.com a Creator plan + 100 clips -> upload the
MrBeast MP4 -> analyse (default 60s) -> read the best-accuracy
recommendation -> set the clip length to the recommendation ->
re-analyse (re-picks at the new max) -> save the top 5 highlights
-> render -> ffprobe each clip -> copy clips + report to
data/demo/mrbeast/.

Nothing is published anywhere. Run:
  python tests/demo_mrbeast.py
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

PORT = 8154
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = "test123"
USER = "demo@test.com"
VIDEO = os.path.join(os.path.dirname(__file__), "..", "data", "demo", "mrbeast",
                     "mrbeast-pizza-480p.mp4")
OUT_DIR = os.path.join(os.path.dirname(__file__), "..", "data", "demo", "mrbeast")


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


def wait_job(job_id, want_status="done", timeout=600):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        code, last = req_json("GET", f"/api/jobs/{job_id}/progress")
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
    print("== MrBeast demo: own server on :8154 ==", flush=True)
    env = dict(os.environ, ADMIN_TOKEN=ADMIN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=os.path.join(os.path.dirname(__file__), ".."), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    report = {"video": {}, "analysis_first": {}, "analysis_final": {}, "clips": []}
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
        code, body = req_json("POST", "/api/admin/credits/grant",
                              body={"email": USER, "minutes": 0, "clips": 100,
                                    "reason": "mrbeast demo top-up"},
                              headers={"X-Admin-Token": ADMIN})
        print(f"credits-topup: {code}", flush=True)
        code, body = req_json("POST", f"/api/admin/users/{USER}/plan",
                              body={"plan_slug": "creator", "billing": "monthly"},
                              headers={"X-Admin-Token": ADMIN})
        print(f"set-creator-plan: {code}", flush=True)

        probe = ffprobe(VIDEO)
        report["video"] = {
            "title": "I Ate The World's Largest Slice Of Pizza",
            "url": "https://youtu.be/Rj_vssRaZlQ",
            "channel": "MrBeast",
            "duration_sec": float(probe.get("format", {}).get("duration", 0)),
            "file": os.path.basename(VIDEO),
            "size_bytes": int(probe.get("format", {}).get("size", 0)),
        }
        print(f"video: {report['video']['duration_sec']:.0f}s", flush=True)

        code, up = upload_file(VIDEO)
        print(f"upload: {code}", flush=True)
        assert code == 202, f"upload failed {code} {up}"
        pid = up["project"]["id"]
        report["project_id"] = pid
        wait_project_ready(pid)
        print("project ready", flush=True)

        code, an = req_json("POST", f"/api/projects/{pid}/analyze", body={})
        assert code == 202, f"analyze {code} {an}"
        st = wait_job(an["job"]["id"])
        print(f"first analysis: {st.get('status')}", flush=True)
        assert st.get("status") == "done", f"analysis failed: {st}"
        code, analysis = req_json("GET", f"/api/projects/{pid}/analysis")
        report["analysis_first"] = {
            "ai_status": analysis.get("ai_status"),
            "ai_error": analysis.get("ai_error"),
            "language": analysis.get("language"),
            "segments": len(analysis.get("segments", [])),
            "max_clip_sec": analysis.get("max_clip_sec"),
            "recommended_max_clip_sec": analysis.get("recommended_max_clip_sec"),
            "recommended_reason": analysis.get("recommended_reason"),
            "highlights": analysis.get("highlights", []),
        }
        print(f"first analysis: ai_status={analysis.get('ai_status')} "
              f"recommended={analysis.get('recommended_max_clip_sec')}s", flush=True)
        print(f"  reason: {analysis.get('recommended_reason')}", flush=True)

        rec = analysis.get("recommended_max_clip_sec") or 60
        code, body = req_json("PATCH", f"/api/projects/{pid}/clip-duration",
                              body={"max_clip_sec": rec})
        print(f"set duration to recommended {rec}s: {code}", flush=True)
        code, an = req_json("POST", f"/api/projects/{pid}/analyze", body={})
        assert code == 202, f"re-analyze {code} {an}"
        st = wait_job(an["job"]["id"])
        print(f"re-analysis: {st.get('status')}", flush=True)
        assert st.get("status") == "done", f"re-analysis failed: {st}"
        code, analysis = req_json("GET", f"/api/projects/{pid}/analysis")
        report["analysis_final"] = {
            "ai_status": analysis.get("ai_status"),
            "ai_error": analysis.get("ai_error"),
            "language": analysis.get("language"),
            "segments": len(analysis.get("segments", [])),
            "max_clip_sec": analysis.get("max_clip_sec"),
            "recommended_max_clip_sec": analysis.get("recommended_max_clip_sec"),
            "recommended_reason": analysis.get("recommended_reason"),
            "highlights": analysis.get("highlights", []),
        }
        print(f"final analysis: ai_status={analysis.get('ai_status')} "
              f"max={analysis.get('max_clip_sec')}s "
              f"highlights={len(analysis.get('highlights', []))}", flush=True)

        highlights = sorted(analysis.get("highlights", []),
                            key=lambda h: (h.get("score") or -1), reverse=True)[:5]
        code, body = req_json("PATCH", f"/api/projects/{pid}/highlights",
                              body={"selected": highlights})
        print(f"save {len(highlights)} highlights: {code}", flush=True)
        assert code == 200, f"save highlights {code} {body}"
        code, rn = req_json("POST", f"/api/projects/{pid}/render", body={})
        print(f"render: {code}", flush=True)
        assert code == 202, f"render {code} {rn}"
        st = wait_job(rn["job"]["id"], timeout=900)
        print(f"render job: {st.get('status')}", flush=True)
        assert st.get("status") == "done", f"render failed: {st}"
        code, clips_body = req_json("GET", f"/api/projects/{pid}/clips")
        clips = clips_body.get("clips", [])
        print(f"rendered {len(clips)} clips", flush=True)
        clips_dir = os.path.join(OUT_DIR, "clips")
        os.makedirs(clips_dir, exist_ok=True)
        for i, clip in enumerate(clips, start=1):
            src = os.path.join(os.path.dirname(__file__), "..", "data", "clips",
                               pid, f"{clip['id']}.mp4")
            probe = ffprobe(src)
            streams = {s.get("codec_type"): s for s in probe.get("streams", [])}
            v = streams.get("video", {})
            entry = {
                "title": clip.get("title"),
                "start": clip.get("start"),
                "end": clip.get("end"),
                "duration_sec": clip.get("duration_sec"),
                "score": clip.get("score"),
                "score_reason": clip.get("score_reason"),
                "width": v.get("width"),
                "height": v.get("height"),
                "size_bytes": clip.get("size_bytes"),
                "file": f"{i:02d}-{clip['id']}.mp4",
            }
            shutil.copyfile(src, os.path.join(clips_dir, entry["file"]))
            srt_src = os.path.join(os.path.dirname(__file__), "..", "data", "clips",
                                   pid, f"{clip['id']}.srt")
            if os.path.exists(srt_src):
                shutil.copyfile(srt_src, os.path.join(clips_dir, f"{i:02d}-{clip['id']}.srt"))
            report["clips"].append(entry)
            print(f"  clip {i}: {entry['title']} {entry['duration_sec']}s "
                  f"{entry['width']}x{entry['height']} score={entry['score']}", flush=True)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    with open(os.path.join(OUT_DIR, "demo_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(f"report saved: {os.path.join(OUT_DIR, 'demo_report.json')}", flush=True)
    print(json.dumps(report, indent=2, ensure_ascii=False)[:3000], flush=True)


if __name__ == "__main__":
    main()
