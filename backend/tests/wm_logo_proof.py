#!/usr/bin/env python3
"""Watermark-logo proof: upload test_en.mp4 (Starter plan, watermark ON),
analyse (AI highlights now real), render one clip, extract a frame and
save it for visual inspection. Run from backend/ with the dev server
on :8000. Prints the clip path + frame path."""
import http.client
import json
import mimetypes
import os
import subprocess
import sys
import time
import uuid

PORT = 8000
EMAIL = "logo@test.com"


def req(method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    try:
        return resp.status, json.loads(data or b"{}")
    except Exception:
        return resp.status, {"raw": data[:200]}


def upload_file(path, plan="starter"):
    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        content = f.read()
    ctype = mimetypes.guess_type(path)[0] or "video/mp4"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{os.path.basename(path)}\"\r\nContent-Type: {ctype}\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\n{plan}\r\n--{boundary}--\r\n".encode()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    conn.request("POST", "/api/upload", body=body,
                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                          "X-User-Email": EMAIL})
    resp = conn.getresponse()
    data = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, data


def wait_job(job_id, want_status="done", timeout=240):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, last = req("GET", f"/api/jobs/{job_id}/progress")
        if code == 200 and last.get("status") == want_status:
            return last
        time.sleep(2)
    raise RuntimeError(f"job {job_id} did not reach {want_status}: {last}")


def main():
    code, up = upload_file("tests/media/test_en.mp4", plan="starter")
    assert code in (200, 201, 202), f"upload {code} {up}"
    pid = up["project"]["id"]
    print("project:", pid)
    wait_job(up["job"]["id"])
    print("upload validated")
    code, an = req("POST", f"/api/projects/{pid}/analyze", body={}, headers={"X-User-Email": EMAIL})
    assert code == 202, f"analyze {code} {an}"
    wait_job(an["job"]["id"])
    code, analysis = req("GET", f"/api/projects/{pid}/analysis")
    print("ai_status:", analysis.get("ai_status"), "| highlights:", len(analysis.get("highlights", [])))
    code, saved = req("PATCH", f"/api/projects/{pid}/highlights",
                      body={"selected": [{"start": 2, "end": 10, "title": "Welcome highlight"}]},
                      headers={"X-User-Email": EMAIL})
    assert code == 200, f"highlights {code} {saved}"
    code, rn = req("POST", f"/api/projects/{pid}/render",
                   body={"ratio": "9:16", "caption_lang": "en"},
                   headers={"X-User-Email": EMAIL})
    assert code == 202, f"render {code} {rn}"
    wait_job(rn["job"]["id"])
    code, clips = req("GET", f"/api/projects/{pid}/clips")
    clip = clips["clips"][0]
    print("clip:", clip["id"], clip["width"], "x", clip["height"], "forensic:", clip.get("forensic_code"))
    out = f"/tmp/wm_clip_{clip['id']}.mp4"
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    conn.request("GET", f"/api/clips/{clip['id']}/download")
    resp = conn.getresponse()
    with open(out, "wb") as f:
        f.write(resp.read())
    conn.close()
    frame = "/tmp/wm_frame.png"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "5", "-i", out,
                    "-frames:v", "1", frame], check=True)
    print("frame:", frame)
    # Also confirm the transparent cache file was created by the render.
    cache = "/home/hatch/workspace/shortwave/backend/data/watermark/logo.transparent.png"
    print("transparent cache exists:", os.path.exists(cache))


if __name__ == "__main__":
    main()
