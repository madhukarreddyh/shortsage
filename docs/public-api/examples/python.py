#!/usr/bin/env python3
"""ShortSage Public API — full integration example (Python, stdlib only).

Run against the real API:
    SHORTSAGE_API_KEY=sk_live_... SHORTSAGE_API_BASE_URL=http://127.0.0.1:8104 \
        python3 docs/public-api/examples/python.py [path/to/video.mp4]

Flow: health -> upload -> wait for validation -> analyze -> wait ->
list clips -> render -> wait -> list clips -> download -> wallet ->
analytics. Every step checks its HTTP status and fails loudly.
Reuse mode: --video-id <id> skips upload + analyze.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = os.environ.get("SHORTSAGE_API_BASE_URL", "http://127.0.0.1:8104")
KEY = os.environ.get("SHORTSAGE_API_KEY", "")


def req(method, path, body=None, headers=None, raw_body=None):
    url = BASE + path
    data = raw_body
    h = {"X-API-Key": KEY}
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    if headers:
        h.update(headers)
    r = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{method} {path} -> HTTP {e.code}: {e.read().decode()[:300]}")


def call(method, path, body=None, headers=None, raw_body=None):
    status, raw = req(method, path, body, headers, raw_body)
    if not (200 <= status < 300):
        raise SystemExit(f"{method} {path} -> HTTP {status}: {raw[:300]!r}")
    return json.loads(raw) if raw else {}


def multipart(path, fields, file_path):
    """Minimal multipart/form-data upload (stdlib only)."""
    boundary = "----shortsage-" + uuid.uuid4().hex
    chunks = []
    for name, value in fields.items():
        chunks.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
    with open(file_path, "rb") as f:
        data = f.read()
    filename = os.path.basename(file_path)
    chunks.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
                  f"Content-Type: video/mp4\r\n\r\n".encode())
    chunks.append(data)
    chunks.append(f"\r\n--{boundary}--\r\n".encode())
    return call("POST", path, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                raw_body=b"".join(chunks))


def wait_job(video_id, job_id, what, timeout=600):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = call("GET", f"/v1/videos/{video_id}/jobs/{job_id}")["job"]
        status = job.get("status")
        print(f"  {what}: status={status} percent={job.get('percent')} stage={job.get('stage')}")
        if status == "done":
            return job
        if status in ("failed", "cancelled"):
            raise SystemExit(f"{what} failed: {job}")
        time.sleep(2)
    raise SystemExit(f"{what} timed out after {timeout}s")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video", nargs="?", default="backend/tests/media/test_en.mp4")
    ap.add_argument("--video-id", default=os.environ.get("SHORTSAGE_API_VIDEO_ID", ""))
    args = ap.parse_args()
    if not KEY:
        raise SystemExit("SHORTSAGE_API_KEY is required (create one from your API access page).")

    print("== 1. health ==")
    print(call("GET", "/v1/health"))

    video_id = args.video_id
    if not video_id:
        print(f"== 2. upload {args.video} ==")
        up = multipart("/v1/videos", {"name": "python example"}, args.video)
        print(up)
        video_id = up["video_id"]
        print("== 3. wait for upload validation ==")
        deadline = time.time() + 120
        while time.time() < deadline:
            status = call("GET", f"/v1/videos/{video_id}")["status"]
            print(f"  status={status}")
            if status == "ready":
                break
            if status == "failed":
                raise SystemExit("upload validation failed")
            time.sleep(2)
        print("== 4. analyze ==")
        an = call("POST", f"/v1/videos/{video_id}/analyze", {"language": "en"},
                  headers={"Idempotency-Key": "python-example-analyze-1"})
        print(an)
        print("== 5. wait for analysis ==")
        wait_job(video_id, an["job"]["id"], "analyze")
    else:
        print(f"== reuse video {video_id} (skipping upload + analyze) ==")

    print("== 6. list clips (before render) ==")
    print(call("GET", f"/v1/videos/{video_id}/clips"))

    print("== 7. render ==")
    rn = call("POST", f"/v1/videos/{video_id}/render", {},
              headers={"Idempotency-Key": "python-example-render-1"})
    print(rn)
    print("== 8. wait for render ==")
    wait_job(video_id, rn["job"]["id"], "render")

    print("== 9. list clips (after render) ==")
    clips = call("GET", f"/v1/videos/{video_id}/clips")["clips"]
    print(clips)
    if not clips:
        raise SystemExit("no clips rendered")
    clip_id = clips[0]["clip_id"]

    print(f"== 10. download clip {clip_id} ==")
    status, raw = req("GET", f"/v1/clips/{clip_id}/download")
    out = f"/tmp/shortsage-api-example-{clip_id}.mp4"
    with open(out, "wb") as f:
        f.write(raw)
    print(f"saved {out} ({len(raw)} bytes)")

    print("== 11. wallet ==")
    print(call("GET", "/v1/wallet"))
    print("== 12. analytics ==")
    print(call("GET", "/v1/analytics"))

    print(f"OK: video_id={video_id} clip_id={clip_id}")


if __name__ == "__main__":
    main()
