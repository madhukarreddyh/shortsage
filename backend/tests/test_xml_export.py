"""XML export tests (spec: docs/xml-export-spec.md).

Stdlib only; unit checks run in-process, then live HTTP checks run
their own uvicorn on port 8175 with ADMIN_TOKEN=<redacted>
Supabase blanked, all data dirs isolated to a temp dir:
  python tests/test_xml_export.py
Exits 0 only when every check passes. Prints a line per check.

Coverage:
- Unit: rational times (whole, fractional, 29.97 fps, frame
  duration), caption role per language, build_timeline_xml with
  two seeded clips (version 1.11, assets, spine offsets, sequence
  duration, caption text/role/offsets, media-rep file names, XML
  escaping of & < > in titles and text, DOCTYPE), empty entries /
  zero-duration clip / sub-frame cue / empty cue text all handled,
  no provider names and no emoji anywhere in the output.
- Live: real video (test_p2_en.mp4) analysed + two clips rendered
  for real -> GET /api/projects/{id}/export-xml is 200 with the
  right Content-Type and .fcpxml filename; the XML parses, has 2
  asset-clips in order with cumulative offsets, real transcript
  captions, and media names that are exactly the ZIP entry names;
  the download-all ZIP contains the same .fcpxml and its media
  names are all members of the ZIP.
- Live seeded: one clip -> one asset-clip; clip file missing ->
  skipped; no rendered clips -> 422 with a plain message; unknown
  project -> 404; another account -> 403; Pashto analysis ->
  captions still travel with role iTT.ps.
"""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
import zipfile
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app.xml_export as xml_export_mod  # noqa: E402

PORT = 8175
BASE = f"http://127.0.0.1:{PORT}"

ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "ae-admin-pass-1"
USER_EN = "xe-en@test.com"
USER_B = "xe-b@test.com"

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
            cookie = resp.headers.get("Set-Cookie") or ""
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


def _entries():
    return [
        {"clip_id": "c1", "title": "Money & <savings>",
         "filename": "01 - Money.mp4", "duration_sec": 30.0,
         "width": 1080, "height": 1920, "fps": Fraction(25, 1),
         "has_audio": True, "audio_rate": 48000, "audio_channels": 2,
         "captions": [{"start": 1.0, "end": 3.0, "text": "Save money every month"},
                      {"start": 5.0, "end": 7.5, "text": "Second <line> & more"}]},
        {"clip_id": "c2", "title": "Second clip",
         "filename": "02 - Second clip.mp4", "duration_sec": 15.0,
         "width": 1080, "height": 1920, "fps": Fraction(25, 1),
         "has_audio": True, "audio_rate": 48000, "audio_channels": 2,
         "captions": []},
    ]


def unit_checks():
    print("== unit: rational times + builder ==")
    x = xml_export_mod
    check("unit-time-zero", x._fmt_time(0, Fraction(25, 1)) == "0s")
    check("unit-time-whole", x._fmt_time(23, Fraction(25, 1)) == "23s")
    check("unit-time-frac", x._fmt_time(2.5, Fraction(30, 1)) == "5/2s")
    check("unit-time-2997", x._fmt_time(1.2, Fraction(30000, 1001)) == "3003/2500s",
          x._fmt_time(1.2, Fraction(30000, 1001)))
    check("unit-frame-dur-25", x._frame_duration(Fraction(25, 1)) == "1/25s")
    check("unit-frame-dur-2997", x._frame_duration(Fraction(30000, 1001)) == "1001/30000s")
    check("unit-role-te", x._caption_role("te") == "iTT?captionFormat=ITT.te")
    check("unit-role-region", x._caption_role("pt_BR") == "iTT?captionFormat=ITT.pt-br")
    check("unit-role-empty", x._caption_role("") == "iTT?captionFormat=ITT")
    check("unit-entry-name",
          x.clip_entry_name(1, {"title": "Money & stuff", "id": "c1"}) == "01 - Money & stuff.mp4",
          x.clip_entry_name(1, {"title": "Money & stuff", "id": "c1"}))

    xml = x.build_timeline_xml("My Project", _entries(), "en")
    check("unit-doctype",
          xml.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n'),
          xml[:120])
    root = ET.fromstring(xml)
    check("unit-version", root.tag == "fcpxml" and root.get("version") == "1.11",
          f"{root.tag} {root.get('version')}")
    fmt = root.find("resources/format")
    check("unit-format", fmt is not None and fmt.get("width") == "1080"
          and fmt.get("height") == "1920" and fmt.get("frameDuration") == "1/25s",
          ET.tostring(fmt, encoding="unicode") if fmt is not None else "no format")
    check("unit-two-assets", len(root.findall("resources/asset")) == 2)
    check("unit-media-src",
          [a.find("media-rep").get("src") for a in root.findall("resources/asset")]
          == ["01 - Money.mp4", "02 - Second clip.mp4"])
    spine = root.findall(".//sequence/spine/asset-clip")
    check("unit-spine-two", len(spine) == 2)
    check("unit-spine-offsets",
          spine[0].get("offset") == "0s" and spine[1].get("offset") == "30s",
          [c.get("offset") for c in spine])
    check("unit-seq-duration", root.find(".//sequence").get("duration") == "45s")
    check("unit-asset-clip-start",
          all(c.get("start") == "0s" for c in spine))
    caps = root.findall(".//caption")
    check("unit-two-captions", len(caps) == 2)
    check("unit-caption-role", all(c.get("role") == "iTT?captionFormat=ITT.en" for c in caps))
    check("unit-caption-text",
          caps[0].find("text/text-style").text == "Save money every month"
          and caps[1].find("text/text-style").text == "Second <line> & more",
          [c.find("text/text-style").text for c in caps])
    check("unit-caption-offset-dur",
          caps[0].get("offset") == "1s" and caps[0].get("duration") == "2s"
          and caps[1].get("offset") == "5s" and caps[1].get("duration") == "63/25s",
          [(c.get("offset"), c.get("duration")) for c in caps])
    check("unit-caption-style-ids-unique",
          len({d.get("id") for d in root.findall(".//text-style-def")}) == 2)
    check("unit-escaping",
          root.findall("resources/asset")[0].get("name") == "Money & <savings>")
    check("unit-note", (root.find(".//sequence/note") is not None
                        and "same folder" in (root.find(".//sequence/note").text or "")))
    check("unit-no-provider-names",
          all(w not in xml for w in ("Gemini", "Whisper", "ElevenLabs", "Scribe",
                                      "OpenAI", "GPT", "Anthropic", "Claude")))
    check("unit-no-emoji", all(ord(ch) < 0x1F000 for ch in xml))

    try:
        x.build_timeline_xml("P", [])
        check("unit-empty-raises", False, "no ValueError")
    except ValueError as e:
        check("unit-empty-raises", "Nothing to export" in str(e), str(e))
    zero = _entries()
    zero[0]["duration_sec"] = 0
    xml2 = x.build_timeline_xml("P", zero, "en")
    check("unit-zero-duration-skipped",
          len(ET.fromstring(xml2).findall(".//asset-clip")) == 1)
    bad = _entries()
    bad[0]["captions"] = [{"start": 1.0, "end": 1.01, "text": "too short"},
                          {"start": 2.0, "end": 4.0, "text": "  "},
                          {"start": 3.0, "end": 5.0, "text": "kept"}]
    xml3 = x.build_timeline_xml("P", bad, "en")
    kept = [c.find("text/text-style").text for c in ET.fromstring(xml3).findall(".//caption")]
    check("unit-subframe-and-blank-cues-dropped", kept == ["kept"], json.dumps(kept))
    nodim = _entries()
    nodim[0]["width"] = 0
    try:
        x.build_timeline_xml("P", nodim, "en")
        check("unit-no-dims-raises", False, "no ValueError")
    except ValueError:
        check("unit-no-dims-raises", True)


def _run(cmd, timeout=120):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        print(r.stdout[-2000:])
        print(r.stderr[-2000:])
    return r.returncode == 0


def _ffprobe_duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=60)
    try:
        return float((r.stdout or "0").strip())
    except ValueError:
        return 0.0


def main():
    unit_checks()
    print("== api: fresh server on :8175 ==")
    tmp = tempfile.mkdtemp(prefix="xe_")
    admin_tmpdir = tempfile.mkdtemp(prefix="xe_admin_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_DATA_DIR"] = tmp
    env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(tmp, "uploads")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    for var in ("CREDITS", "SUBSCRIPTIONS", "FLAGS", "VERSIONS", "PAYMENTS",
                "CONNECTIONS", "YOUTUBE", "TIKTOK", "ADMIN_AUDIT", "ADMIN",
                "WATERMARK", "RATIOS", "CAPTIONS", "EMAIL", "RATE_LIMITS",
                "MAINTENANCE", "REFERRALS", "DEVICES",
                "AUTH_METHODS", "RECOVERY_PIN", "COUNTRY", "TURNSTILE",
                "AI_PROVIDERS", "CUSTOM_AI", "BETA", "PAGES", "SOCIAL",
                "NOTIFICATIONS", "ANTICHEAT", "TOPUPS"):
        env[f"SHORTSAGE_{var}_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_PLANS_FILE"] = str(os.path.join(tmp, "plans.json"))
    server_log_path = os.path.join(tmp, "server.log")
    print(f"server log: {server_log_path}")
    server_log = open(server_log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=os.path.join(os.path.dirname(__file__), ".."), env=env,
        stdout=server_log, stderr=subprocess.STDOUT)
    try:
        def req(method, path, body=None, headers=None, email=None, raw=False):
            data = json.dumps(body).encode() if body is not None else None
            r = urllib.request.Request(BASE + path, data=data, method=method)
            if data:
                r.add_header("Content-Type", "application/json")
            for k, v in (headers or {}).items():
                r.add_header(k, v)
            if email:
                r.add_header("X-User-Email", email)
            try:
                with urllib.request.urlopen(r, timeout=180) as resp:
                    payload = resp.read()
                    if raw:
                        return resp.status, payload, dict(resp.headers)
                    return resp.status, json.loads(payload or b"{}")
            except urllib.error.HTTPError as e:
                try:
                    payload = e.read()
                    if raw:
                        return e.code, payload, {}
                    return e.code, json.loads(payload or b"{}")
                except Exception:
                    return e.code, {} if not raw else (e.code, b"", {})

        def upload_file(path, plan="creator", email=USER_EN):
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
            ).encode() + content + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\n{plan}\r\n--{boundary}--\r\n".encode()
            conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=180)
            conn.request("POST", "/api/upload", body=body,
                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                                  "X-User-Email": email})
            resp = conn.getresponse()
            data = json.loads(resp.read() or b"{}")
            conn.close()
            return resp.status, data

        def wait_job(job_id, want_status=None, timeout=300, email=None):
            deadline = time.time() + timeout
            last = {}
            while time.time() < deadline:
                code, last = req("GET", f"/api/jobs/{job_id}/progress", email=email)
                if code == 200 and (want_status is None or last.get("status") == want_status):
                    return last
                if code == 200 and last.get("status") == "failed":
                    return last
                time.sleep(2)
            return last

        def wait_project_ready(project_id, timeout=120, email=None):
            deadline = time.time() + timeout
            while time.time() < deadline:
                code, proj = req("GET", f"/api/projects/{project_id}", email=email)
                if code == 200 and isinstance(proj, dict) and proj.get("status") == "ready":
                    return proj
                time.sleep(2)
            return {}

        def seed_clips(pid, specs):
            """Write clip records + copy a real MP4 per clip into the
            isolated clips dir. specs: [{id, title, start, end}]."""
            clips_dir = os.path.join(tmp, "clips", pid)
            os.makedirs(clips_dir, exist_ok=True)
            src = os.path.join(os.path.dirname(__file__), "media", "sample10.mp4")
            records = []
            for s in specs:
                shutil.copyfile(src, os.path.join(clips_dir, f"{s['id']}.mp4"))
                records.append({"id": s["id"], "title": s["title"],
                                "start": s["start"], "end": s["end"],
                                "duration_sec": s["end"] - s["start"],
                                "status": "done", "ratio": "9:16",
                                "width": 640, "height": 360,
                                "caption_code": "en",
                                "created_at": 1000})
            with open(os.path.join(tmp, "clips", f"{pid}.json"), "w", encoding="utf-8") as f:
                json.dump({"project_id": pid, "clips": records}, f)

        def seed_analysis(pid, language, segments):
            path = os.path.join(tmp, "analysis", f"{pid}.json")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"language": language, "language_probability": 1.0,
                           "language_forced": True,
                           "segments": segments,
                           "text": " ".join(s["text"] for s in segments),
                           "highlights": [], "selected": [], "ai_status": "fallback",
                           "max_clips": 3}, f, ensure_ascii=False)

        def export_xml(pid, email=USER_EN):
            code, payload, headers = req("GET", f"/api/projects/{pid}/export-xml",
                                         email=email, raw=True)
            return code, payload, headers

        def parse_xml(payload):
            try:
                return ET.fromstring(payload.decode("utf-8"))
            except Exception:
                return None

        for _ in range(60):
            try:
                code, _ = req("GET", "/api/health")
                if code == 200:
                    break
            except Exception:
                pass
            time.sleep(1)
        check("api-admin-login-cookie", admin_login())
        code, _ = req("POST", "/api/admin/rate-limits/reset",
                      body={}, headers=ADMIN)
        check("api-rate-reset", code == 200, str(code))

        # --- Real end to end: analyse + render two clips, export -------
        code, up = upload_file("tests/media/test_p2_en.mp4", plan="creator", email=USER_EN)
        check("api-e2e-upload-202", code == 202, f"{code} {up}")
        pid = (up.get("project") or {}).get("id", "")
        check("api-e2e-project-ready", bool(wait_project_ready(pid, email=USER_EN)), pid)
        code, an = req("POST", f"/api/projects/{pid}/analyze", body={}, email=USER_EN)
        check("api-e2e-analyze-202", code == 202, f"{code} {an}")
        st = wait_job((an.get("job") or {}).get("id", ""), want_status="done", email=USER_EN)
        check("api-e2e-analyze-done", st.get("status") == "done", json.dumps(st)[:300])
        code, analysis = req("GET", f"/api/projects/{pid}/analysis", email=USER_EN)
        check("api-e2e-analysis-segments", code == 200 and len(analysis.get("segments", [])) > 0,
              f"{code} segments={len(analysis.get('segments', [])) if isinstance(analysis, dict) else '?'}")
        highlights = (analysis or {}).get("highlights", []) or []
        two = highlights[:2]
        if len(two) < 2:
            # Fall back to two hand-picked ranges inside the video.
            dur = float((up.get("project") or {}).get("duration_sec") or 30)
            two = [{"start": 0, "end": min(10, dur / 2), "title": "First moment", "reason": "test"},
                   {"start": min(10, dur / 2), "end": min(20, dur), "title": "Second moment", "reason": "test"}]
        code, saved = req("PATCH", f"/api/projects/{pid}/highlights",
                          body={"selected": two}, email=USER_EN)
        check("api-e2e-highlights-saved", code == 200 and len(saved.get("selected", [])) == 2,
              f"{code} {json.dumps(saved)[:200]}")
        code, rn = req("POST", f"/api/projects/{pid}/render",
                       body={"caption_code": "en"}, email=USER_EN)
        check("api-e2e-render-202", code == 202, f"{code} {rn}")
        if code == 202:
            st = wait_job((rn.get("job") or {}).get("id", ""), want_status="done", email=USER_EN)
            check("api-e2e-render-done", st.get("status") == "done", json.dumps(st)[:300])
        code, clips_body = req("GET", f"/api/projects/{pid}/clips", email=USER_EN)
        clips = clips_body.get("clips", [])
        check("api-e2e-two-clips-rendered", code == 200 and len(clips) == 2,
              f"{code} clips={len(clips)}")

        code, payload, headers = export_xml(pid)
        ctype = (headers.get("Content-Type") or headers.get("content-type") or "")
        cdisp = (headers.get("Content-Disposition") or headers.get("content-disposition") or "")
        check("api-e2e-export-200", code == 200 and len(payload) > 500
              and "xml" in ctype and cdisp.endswith('.fcpxml"'),
              f"{code} bytes={len(payload)} {ctype} {cdisp}")
        root = parse_xml(payload)
        check("api-e2e-xml-parses", root is not None and root.tag == "fcpxml"
              and root.get("version") == "1.11")
        if root is not None:
            spine = root.findall(".//sequence/spine/asset-clip")
            check("api-e2e-spine-two", len(spine) == 2,
                  f"asset-clips={len(spine)}")
            offs = [c.get("offset") for c in spine]
            durs = [c.get("duration") for c in spine]
            check("api-e2e-offsets-cumulative",
                  offs[0] == "0s" and offs[1] == durs[0],
                  f"offsets={offs} durations={durs}")
            check("api-e2e-names-in-order",
                  [c.get("name") for c in spine] == [c.get("title") for c in clips],
                  f"{[c.get('name') for c in spine]} vs {[c.get('title') for c in clips]}")
            caps = root.findall(".//caption")
            check("api-e2e-real-captions", len(caps) > 0,
                  f"captions={len(caps)}")
            first_texts = [c.find("text/text-style").text for c in caps[:3]]
            check("api-e2e-caption-words-real",
                  all(t and len(t) > 1 for t in first_texts),
                  json.dumps(first_texts))
            check("api-e2e-caption-role-en",
                  all(c.get("role") == "iTT?captionFormat=ITT.en" for c in caps),
                  json.dumps(sorted({c.get("role") for c in caps})))
            srcs = [a.find("media-rep").get("src") for a in root.findall("resources/asset")]
            check("api-e2e-media-names-zip-style",
                  all(s.startswith(("01 - ", "02 - ")) and s.endswith(".mp4") for s in srcs),
                  json.dumps(srcs))
            # The ZIP must hold the same XML and the same file names.
            code, zip_payload, _h = req("GET", f"/api/projects/{pid}/download-all",
                                        email=USER_EN, raw=True)
            check("api-e2e-zip-200", code == 200 and len(zip_payload) > 10000,
                  f"{code} bytes={len(zip_payload)}")
            try:
                zf = zipfile.ZipFile(io.BytesIO(zip_payload))
                names = zf.namelist()
                check("api-e2e-zip-has-xml", any(n.endswith(".fcpxml") for n in names),
                      json.dumps(names))
                check("api-e2e-zip-media-match-xml",
                      all(s in names for s in srcs), f"srcs={srcs} zip={names}")
                xml_in_zip = zf.read([n for n in names if n.endswith(".fcpxml")][0])
                check("api-e2e-zip-xml-same",
                      ET.fromstring(xml_in_zip.decode("utf-8")).tag == "fcpxml"
                      and len(ET.fromstring(xml_in_zip.decode("utf-8")).findall(".//asset-clip")) == 2)
            except Exception as e:  # noqa: BLE001 — zip failure is a check failure
                check("api-e2e-zip-readable", False, str(e))

        # --- Errors ------------------------------------------------------
        code, _p, _h = export_xml("no-such-project")
        check("api-unknown-404", code == 404, str(code))
        code, _p, _h = export_xml(pid, email=USER_B)
        check("api-other-account-403", code == 403, str(code))

        # --- Seeded: one clip, missing file skipped, no clips -----------
        code, up2 = upload_file("tests/media/test_p2_en.mp4", plan="creator", email=USER_EN)
        check("api-seed-upload-202", code == 202, f"{code} {up2}")
        pid2 = (up2.get("project") or {}).get("id", "")
        check("api-seed-project-ready", bool(wait_project_ready(pid2, email=USER_EN)), pid2)
        code, _p, _h = export_xml(pid2)
        check("api-no-clips-422", code == 422, str(code))
        seed_analysis(pid2, "en", [
            {"start": 0.0, "end": 4.0, "text": "Hello world, this is a test."},
            {"start": 4.0, "end": 9.0, "text": "Second sentence here."}])
        seed_clips(pid2, [
            {"id": "seed1", "title": "Seeded one", "start": 0, "end": 9},
            {"id": "seed2", "title": "Ghost clip", "start": 0, "end": 5},
        ])
        # Remove the second clip's file: it must be skipped, not invented.
        os.remove(os.path.join(tmp, "clips", pid2, "seed2.mp4"))
        code, payload, _h = export_xml(pid2)
        root = parse_xml(payload)
        check("api-seed-one-clip-200", code == 200 and root is not None,
              f"{code}")
        if root is not None:
            check("api-seed-one-asset-clip",
                  len(root.findall(".//asset-clip")) == 1
                  and root.findall(".//asset-clip")[0].get("name") == "Seeded one")
            check("api-seed-captions-from-segments",
                  [c.find("text/text-style").text for c in root.findall(".//caption")]
                  == ["Hello world, this is a test.", "Second sentence here."])
            check("api-seed-seq-duration",
                  root.find(".//sequence").get("duration") is not None)

        # --- Seeded Pashto: captions travel even when burn-in can't ----
        code, _ = req("POST", "/api/admin/rate-limits/reset",
                      body={}, headers=ADMIN)
        code, up3 = upload_file("tests/media/test_p2_en.mp4", plan="creator", email=USER_EN)
        check("api-ps-upload-202", code == 202, f"{code} {up3}")
        pid3 = (up3.get("project") or {}).get("id", "")
        check("api-ps-project-ready", bool(wait_project_ready(pid3, email=USER_EN)), pid3)
        seed_analysis(pid3, "ps", [
            {"start": 0.0, "end": 3.0, "text": "دا یو ازموینه ده"}])
        seed_clips(pid3, [{"id": "seedps", "title": "Pashto clip", "start": 0, "end": 3}])
        code, payload, _h = export_xml(pid3)
        root = parse_xml(payload)
        check("api-ps-export-200", code == 200 and root is not None, f"{code}")
        if root is not None:
            caps = root.findall(".//caption")
            check("api-ps-caption-role",
                  len(caps) == 1 and caps[0].get("role") == "iTT?captionFormat=ITT.ps",
                  json.dumps([c.get("role") for c in caps]))
            check("api-ps-caption-text",
                  caps[0].find("text/text-style").text == "دا یو ازموینه ده")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        server_log.close()


if __name__ == "__main__":
    main()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)
