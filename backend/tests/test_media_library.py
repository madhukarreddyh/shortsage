"""Media library tests (spec: docs/media-library-spec.md).

Stdlib + numpy only; unit checks run in-process, then live HTTP
checks run their own uvicorn on port 8179 with ADMIN_TOKEN=<redacted>
Supabase blanked, all data dirs isolated to a temp dir:
  python tests/test_media_library.py
Exits 0 only when every check passes. Prints a line per check.

Coverage:
- Unit: catalogue (19 items, 5 music / 5 SFX / 9 overlays, every
  item carries source + licence + credit, no local path leaks),
  search (words, kind, licence substring, no match), provider
  status (no key, notes, no key value), overlay builds (9 styles,
  cached, bad style/size -> ValueError), numpy mix (music loops,
  SFX at offset, peak <= 0.99, no-audio clip gains an audio track,
  no items -> base unchanged), apply to video (music-only,
  overlay-only, both, empty record = copy, no-video file ->
  ValueError), records (add/replace/remove, volume bounds, SFX
  trim message, overlay clamp message, bad input -> ValueError,
  view leaks no paths), trigger validation (unknown clip, empty
  record -> ValueError).
- Live: catalogue endpoints (browse/search/filter/live-without-key/
  provider-status, download 307 to the Pixabay CDN, built-in
  overlay 404, unknown 404), a real rendered clip -> add music +
  SFX + overlay (422s for bad volume / bad time / bad position /
  unknown item) -> replace music -> remove -> apply -> done -> NEW
  clip record (library_applied, original id, same length, same
  captions) -> download + ffprobe -> SRT copied -> original file
  hash unchanged -> apply again 422 -> undo -> gone, original back
  -> undo again 422 -> empty record apply 422 -> re-add + apply
  again works. Cross-account 403, flag off 503 / on 200. Project:
  add + apply -> master video + SRT downloads -> source hash
  unchanged -> accept -> discard -> 404s -> accept/discard with
  nothing 422. No-audio video + music -> done, master HAS audio.
  No provider names in any returned message.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app.media_library as ml_mod  # noqa: E402

PORT = 8179
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "se-admin-pass-1"
USER = "ml-user@test.com"
USER_OTHER = "ml-other@test.com"
USER_PROJ = "ml-proj@test.com"
USER_NOAUDIO = "ml-noaudio@test.com"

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
            cookie = resp.headers.get("Set-Cookie", "")
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


def _run(cmd, timeout=180):
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:4])} failed: {(proc.stderr or '')[-400:]}")
    return proc


# --- Fixtures -----------------------------------------------------------------

def _save_wav(path, pcm, sr):
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(pcm, -0.99, 0.99) * 32767).astype(np.int16).tobytes())


def _mux(wav_path, out_path, dur, width=360, height=640):
    _run(["ffmpeg", "-hide_banner", "-y",
          "-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r=25:d={dur}",
          "-i", str(wav_path), "-t", str(dur),
          "-c:v", "libx264", "-pix_fmt", "yuv420p",
          "-c:a", "aac", "-b:a", "128k", "-shortest", str(out_path)])


def _read_wav_rms(path):
    import wave
    with wave.open(str(path), "rb") as w:
        n = w.getnframes()
        ch = w.getnchannels()
        pcm = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float64) / 32768.0
    return pcm.reshape(-1, ch)


def build_fixtures(d):
    """6 s tone video (440 Hz, 0.4) + a 1 s SFX tone (1200 Hz, 0.5)."""
    sr = 48000
    t = np.arange(int(sr * 6.0)) / sr
    tone = 0.4 * np.sin(2 * np.pi * 440.0 * t)
    _save_wav(d / "tone.wav", tone, sr)
    _mux(d / "tone.wav", d / "clip.mp4", 6.0)
    t1 = np.arange(int(sr * 1.0)) / sr
    sfx = 0.5 * np.sin(2 * np.pi * 1200.0 * t1)
    _save_wav(d / "sfx.wav", sfx, sr)
    return {"tone_wav": d / "tone.wav", "clip_mp4": d / "clip.mp4",
            "sfx_wav": d / "sfx.wav", "dur": 6.0}


def ffprobe_duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, timeout=60)
    try:
        return float((out.stdout or "").strip())
    except ValueError:
        return -1.0


def ffprobe_streams(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,codec_name",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=60)
    try:
        return json.loads(out.stdout or "{}").get("streams", [])
    except json.JSONDecodeError:
        return []


def ffprobe_has_audio(path):
    return any(s.get("codec_type") == "audio" for s in ffprobe_streams(path))


# --- Unit checks (in-process, temp data dir) ---------------------------------

def unit_checks():
    print("== unit: catalogue + search + mix + apply + records ==")
    tmpu = Path(tempfile.mkdtemp(prefix="ml_unit_"))
    ml_mod.DATA_DIR = tmpu
    ml_mod.STORE_PATH = tmpu / "media_library.json"
    ml_mod.CACHE_DIR = tmpu / "library_cache"
    ml_mod.GENERATED_DIR = tmpu / "library_cache" / "generated"
    # The "no key" checks below need the Pixabay key hidden: the
    # media library reads it through the B-roll module, which has
    # its OWN data dir (real backend/data by default — the key file
    # landed there 2026-11-26, after this suite's last green run,
    # and the two no-key checks started failing). Point B-roll at
    # the same temp dir and drop any key from the environment.
    import app.broll as broll_mod
    broll_mod.DATA_DIR = tmpu
    broll_mod.PIXABAY_SECRET_FILE = tmpu / "pixabay_secret.json"
    broll_mod.PEXELS_SECRET_FILE = tmpu / "pexels_secret.json"
    os.environ.pop("PIXABAY_API_KEY", None)
    fx = build_fixtures(tmpu)
    noaudio = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) / "tests" / "media" / "noaudio.mp4"

    # --- catalogue ---
    items = ml_mod.list_catalogue()
    kinds = {k: len([i for i in items if i.get("kind") == k]) for k in ("music", "sfx", "motion")}
    check("unit-catalogue-19-items-5-5-9",
          len(items) == 19 and kinds == {"music": 5, "sfx": 5, "motion": 9}, json.dumps(kinds))
    check("unit-catalogue-every-item-licence-source-credit",
          all(i.get("id") and i.get("title") and i.get("source") and i.get("licence") and i.get("credit")
              for i in items))
    check("unit-catalogue-audio-licence-pixabay",
          all("Pixabay Content License" in str(i.get("licence") or "")
              for i in items if i.get("kind") in ("music", "sfx")))
    check("unit-catalogue-audio-urls-https",
          all(str(i.get("download_url") or "").startswith("https://cdn.pixabay.com/audio/")
              and str(i.get("preview_url") or "").startswith("https://cdn.pixabay.com/audio/")
              for i in items if i.get("kind") in ("music", "sfx")))
    check("unit-catalogue-overlays-made-by-shortsage",
          all(i.get("source") == "ShortSage" and "Made by ShortSage" in str(i.get("licence") or "")
              for i in items if i.get("kind") == "motion"))
    check("unit-catalogue-public-no-local-paths",
          "tmp" not in json.dumps([ml_mod.public_item(i) for i in items])
          and "/home/" not in json.dumps([ml_mod.public_item(i) for i in items]))

    # --- search ---
    check("unit-search-slideshow", [i["id"] for i in ml_mod.search_catalogue("slideshow")] == ["music-slideshow"])
    check("unit-search-applause", [i["id"] for i in ml_mod.search_catalogue("applause")] == ["sfx-applause"])
    check("unit-search-kind-music-5", len(ml_mod.search_catalogue("", kind="music")) == 5)
    check("unit-search-kind-sfx-5", len(ml_mod.search_catalogue("", kind="sfx")) == 5)
    check("unit-search-kind-motion-9", len(ml_mod.search_catalogue("", kind="motion")) == 9)
    check("unit-search-licence-substring-10",
          len(ml_mod.search_catalogue("", licence="pixabay content license")) == 10)
    check("unit-search-no-match-empty", ml_mod.search_catalogue("zzzznope") == [])
    check("unit-search-live-no-key-builtins-only",
          len(ml_mod.search_catalogue("band", live_motion=True)) == 3)

    # --- provider status ---
    status = ml_mod.provider_status()
    check("unit-provider-status-no-key",
          status.get("pixabay_configured") is False
          and "Pixabay Content License" in status.get("pixabay_licence", "")
          and "not available" in status.get("audio_note", "")
          and "Pixabay API key" in status.get("motion_note", ""), json.dumps(status)[:300])
    check("unit-provider-status-no-key-value",
          "api_key" not in json.dumps(status).lower() and "key=" not in json.dumps(status))

    # --- generated overlays (all 9 styles, incl. the 6 Opus additions) ---
    for style in sorted(ml_mod.OVERLAY_STYLES):
        path = ml_mod.build_overlay_video(style, 360, 640, 2.0)
        streams = ffprobe_streams(path)
        check(f"unit-overlay-build-{style}",
              os.path.exists(path) and os.path.getsize(path) > 1000
              and any(s.get("codec_type") == "video" for s in streams)
              and abs(ffprobe_duration(path) - 2.0) <= 0.25, f"{path} {streams}")
        path2 = ml_mod.build_overlay_video(style, 360, 640, 2.0)
        check(f"unit-overlay-cached-{style}", path2 == path)
    try:
        ml_mod.build_overlay_video("nope", 360, 640, 2.0)
        check("unit-overlay-bad-style-422", False, "no error raised")
    except ValueError as e:
        check("unit-overlay-bad-style-422", "Unknown overlay style" in str(e), str(e))
    try:
        ml_mod.build_overlay_video("lower-third", 0, 640, 2.0)
        check("unit-overlay-bad-size-422", False, "no error raised")
    except ValueError as e:
        check("unit-overlay-bad-size-422", "real size" in str(e), str(e))

    # --- numpy mix (download patched to local files) ---
    # The fixture clip is mono: decoding must keep its level —
    # ffmpeg's own mono-to-stereo upmix scales by 1/sqrt(2).
    dec = ml_mod._decode_pcm(str(fx["clip_mp4"]))
    check("unit-decode-mono-level-preserved",
          abs(float(np.max(np.abs(dec))) - 0.5095) <= 0.01
          and abs(float(np.sqrt(np.mean(dec ** 2))) - 0.2825) <= 0.01,
          f"peak={float(np.max(np.abs(dec))):.4f} rms={float(np.sqrt(np.mean(dec ** 2))):.4f}")
    real_download = ml_mod.download_item
    ml_mod.download_item = lambda item: str(fx["tone_wav"] if (item or {}).get("kind") == "music" else fx["sfx_wav"])
    try:
        music = ml_mod.find_catalogue_item("music-sting")
        sfx_item = ml_mod.find_catalogue_item("sfx-beep")
        out_wav = str(tmpu / "mixed.wav")
        facts = ml_mod.mix_audio(str(fx["clip_mp4"]), 6.0, music,
                                 [{"id": "sfx-beep", "title": "Timer beep",
                                   "start_sec": 1.0, "volume": 0.8}], out_wav)
        pcm = _read_wav_rms(out_wav)
        check("unit-mix-facts",
              facts.get("sfx_count") == 1 and facts.get("music_db") is not None
              and facts.get("peak_after", 99) <= 0.99, json.dumps(facts))
        check("unit-mix-duration-6s", abs(len(pcm) / 48000 - 6.0) <= 0.02, f"len={len(pcm)}")
        decoded_base = ml_mod._decode_pcm(str(fx["clip_mp4"]))
        check("unit-mix-louder-than-base",
              float(np.sqrt(np.mean(pcm ** 2))) > float(np.sqrt(np.mean(decoded_base ** 2))))
        # The SFX sits at 1.0-2.0 s: that window is louder than the
        # same window with music only (no SFX).
        out_wav2 = str(tmpu / "mixed_nomusic.wav")
        ml_mod.mix_audio(str(fx["clip_mp4"]), 6.0, None, [], out_wav2)
        pcm2 = _read_wav_rms(out_wav2)
        win = slice(int(1.0 * 48000), int(2.0 * 48000))
        check("unit-mix-sfx-at-offset",
              float(np.sqrt(np.mean(pcm[win] ** 2))) > float(np.sqrt(np.mean(pcm2[win] ** 2))) * 1.2,
              f"{float(np.sqrt(np.mean(pcm[win] ** 2))):.3f} vs {float(np.sqrt(np.mean(pcm2[win] ** 2))):.3f}")
        check("unit-mix-no-items-base-unchanged",
              abs(float(np.max(np.abs(pcm2))) - float(np.max(np.abs(decoded_base)))) <= 0.005)
        # No-audio clip + music -> the music becomes the audio track.
        out_wav3 = str(tmpu / "mixed_noaudio.wav")
        facts3 = ml_mod.mix_audio(str(noaudio), 3.0, music, [], out_wav3)
        pcm3 = _read_wav_rms(out_wav3)
        check("unit-mix-noaudio-gains-audio",
              float(np.sqrt(np.mean(pcm3 ** 2))) > 0.01 and facts3.get("music_db") is not None,
              json.dumps(facts3))
    finally:
        ml_mod.download_item = real_download

    # --- apply to video (download patched) ---
    ml_mod.download_item = lambda item: str(fx["tone_wav"] if (item or {}).get("kind") == "music" else fx["sfx_wav"])
    try:
        out1 = str(tmpu / "applied_music.mp4")
        f1 = ml_mod.apply_library_to_video(str(fx["clip_mp4"]),
                                           {"music": ml_mod.find_catalogue_item("music-sting"),
                                            "sfx": [], "overlays": []}, out1)
        check("unit-apply-music-only",
              abs(f1["duration_sec"] - 6.0) <= 0.75 and f1["has_audio"]
              and f1["width"] == 360 and f1["height"] == 640, json.dumps(f1))
        out2 = str(tmpu / "applied_overlay.mp4")
        f2 = ml_mod.apply_library_to_video(str(fx["clip_mp4"]),
                                           {"music": None, "sfx": [],
                                            "overlays": [{"style": "lower-third", "position": "bottom",
                                                          "start_sec": 1.0, "duration_sec": 3.0}]}, out2)
        check("unit-apply-overlay-only",
              abs(f2["duration_sec"] - 6.0) <= 0.75 and f2["has_audio"], json.dumps(f2))
        out3 = str(tmpu / "applied_both.mp4")
        f3 = ml_mod.apply_library_to_video(str(fx["clip_mp4"]),
                                           {"music": ml_mod.find_catalogue_item("music-sting"),
                                            "sfx": [{"id": "sfx-beep", "title": "Timer beep",
                                                     "start_sec": 1.0, "volume": 0.8}],
                                            "overlays": [{"style": "light-sweep", "position": "full",
                                                          "start_sec": 0.0, "duration_sec": 6.0}]}, out3)
        check("unit-apply-music-sfx-overlay",
              abs(f3["duration_sec"] - 6.0) <= 0.75 and f3["has_audio"], json.dumps(f3))
        out4 = str(tmpu / "applied_empty.mp4")
        f4 = ml_mod.apply_library_to_video(str(fx["clip_mp4"]),
                                           {"music": None, "sfx": [], "overlays": []}, out4)
        check("unit-apply-empty-record-is-copy",
              abs(f4["duration_sec"] - 6.0) <= 0.75 and f4["has_audio"], json.dumps(f4))
        try:
            # An audio-only file has no video track to apply to.
            ml_mod.apply_library_to_video(str(fx["tone_wav"]),
                                          {"music": ml_mod.find_catalogue_item("music-sting"),
                                           "sfx": [], "overlays": []}, str(tmpu / "bad.mp4"))
            check("unit-apply-no-video-422", False, "no error raised")
        except ValueError as e:
            check("unit-apply-no-video-422", "no video track" in str(e), str(e))
    finally:
        ml_mod.download_item = real_download

    # --- records (scope owners faked in-process) ---
    real_find_clip = ml_mod.render_mod.find_clip
    real_get_project = ml_mod.projects_mod.get_project
    ml_mod.render_mod.find_clip = lambda cid: (("proj1", {"id": cid, "status": "done", "start": 0.0, "end": 10.0})
                                               if cid == "clip1" else (None, None))
    ml_mod.projects_mod.get_project = lambda pid: ({"id": pid, "duration_sec": 20.0} if pid == "proj1" else None)
    try:
        view, msg = ml_mod.add_item("clip", "clip1", "music", item_id="music-sting", volume=0.2)
        check("unit-record-add-music",
              view["music"] and view["music"]["id"] == "music-sting" and view["music"]["volume"] == 0.2
              and "Short music sting" in msg, msg)
        view, _ = ml_mod.add_item("clip", "clip1", "music", item_id="music-loop")
        check("unit-record-music-replaces", view["music"]["id"] == "music-loop" and len(view["sfx"]) == 0)
        try:
            ml_mod.add_item("clip", "clip1", "music", item_id="music-loop", volume=0.6)
            check("unit-record-music-volume-max-422", False, "no error raised")
        except ValueError as e:
            check("unit-record-music-volume-max-422", "between 0.05 and 0.5" in str(e), str(e))
        try:
            ml_mod.add_item("clip", "clip1", "music", item_id="music-loop", volume=0.01)
            check("unit-record-music-volume-min-422", False, "no error raised")
        except ValueError as e:
            check("unit-record-music-volume-min-422", "between 0.05 and 0.5" in str(e), str(e))
        view, msg = ml_mod.add_item("clip", "clip1", "sfx", item_id="sfx-beep", start_sec=9.5)
        check("unit-record-add-sfx",
              len(view["sfx"]) == 1 and view["sfx"][0]["start_sec"] == 9.5
              and view["sfx"][0].get("entry_id"), json.dumps(view["sfx"]))
        check("unit-record-sfx-trim-message", "longer than the time left" in msg, msg)
        try:
            ml_mod.add_item("clip", "clip1", "sfx", item_id="sfx-beep", start_sec=10.0)
            check("unit-record-sfx-past-end-422", False, "no error raised")
        except ValueError as e:
            check("unit-record-sfx-past-end-422", "inside the clip" in str(e), str(e))
        view, msg = ml_mod.add_item("clip", "clip1", "overlay", style="lower-third",
                                    position="top", start_sec=8.0, duration_sec=5.0)
        check("unit-record-overlay-clamped",
              len(view["overlays"]) == 1 and view["overlays"][0]["duration_sec"] == 2.0
              and view["overlays"][0]["position"] == "top" and "shortened" in msg, msg)
        try:
            ml_mod.add_item("clip", "clip1", "overlay", style="lower-third", position="side")
            check("unit-record-overlay-bad-position-422", False, "no error raised")
        except ValueError as e:
            check("unit-record-overlay-bad-position-422", "bottom, top or full" in str(e), str(e))
        try:
            ml_mod.add_item("clip", "clip1", "music", item_id="nope")
            check("unit-record-unknown-item-422", False, "no error raised")
        except ValueError as e:
            check("unit-record-unknown-item-422", "Pick a music track" in str(e), str(e))
        try:
            ml_mod.add_item("clip", "clip1", "overlay")
            check("unit-record-overlay-no-item-422", False, "no error raised")
        except ValueError as e:
            check("unit-record-overlay-no-item-422", "Pick a motion graphic" in str(e), str(e))
        entry_id = view["sfx"][0]["entry_id"]
        view = ml_mod.remove_entry("clip", "clip1", entry_id)
        check("unit-record-remove-sfx", len(view["sfx"]) == 0 and len(view["overlays"]) == 1)
        try:
            ml_mod.remove_entry("clip", "clip1", "nope")
            check("unit-record-remove-unknown-422", False, "no error raised")
        except ValueError as e:
            check("unit-record-remove-unknown-422", "No library item" in str(e), str(e))
        view = ml_mod.remove_entry("clip", "clip1", "music")
        check("unit-record-remove-music", view["music"] is None)
        check("unit-record-view-no-local-paths",
              str(tmpu) not in json.dumps(ml_mod.record_view(ml_mod.get_record("clip", "clip1"))))
        try:
            ml_mod.trigger_apply_clip("nope", USER)
            check("unit-trigger-unknown-clip-422", False, "no error raised")
        except ValueError as e:
            check("unit-trigger-unknown-clip-422", "Clip not found" in str(e), str(e))
        # Empty record (music + sfx removed, overlay still there) ->
        # remove the overlay too, then the trigger must refuse.
        ov_id = ml_mod.get_record("clip", "clip1")["overlays"][0]["entry_id"]
        ml_mod.remove_entry("clip", "clip1", ov_id)
        try:
            ml_mod.trigger_apply_clip("clip1", USER)
            check("unit-trigger-empty-record-422", False, "no error raised")
        except ValueError as e:
            check("unit-trigger-empty-record-422", "library is empty" in str(e), str(e))
    finally:
        ml_mod.render_mod.find_clip = real_find_clip
        ml_mod.projects_mod.get_project = real_get_project
    return fx


# --- Live checks (own uvicorn) ----------------------------------------------

def main():
    fx = unit_checks()
    print("== api: fresh server on :8179 ==")
    tmp = tempfile.mkdtemp(prefix="ml_")
    admin_tmpdir = tempfile.mkdtemp(prefix="ml_admin_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_DATA_DIR"] = tmp
    env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(tmp, "uploads")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SHORTSAGE_MEDIA_LIBRARY_DATA_DIR"] = tmp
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

        def req_no_redirect(method, path, email=None):
            """One request that does NOT follow redirects (for the 307 check)."""
            import http.client
            conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
            hdrs = {}
            if email:
                hdrs["X-User-Email"] = email
            conn.request(method, path, headers=hdrs)
            resp = conn.getresponse()
            location = resp.getheader("Location") or ""
            resp.read()
            conn.close()
            return resp.status, location

        def upload_file(path, plan="creator", email=USER):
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

        def seed_analysis(pid, language, segments):
            segs = []
            for s in segments:
                words = []
                text = s["text"]
                parts = text.split()
                span = (s["end"] - s["start"]) / max(1, len(parts))
                for i, w in enumerate(parts):
                    words.append({"start": round(s["start"] + i * span, 3),
                                  "end": round(s["start"] + (i + 1) * span, 3),
                                  "word": w})
                d = dict(s)
                d["words"] = words
                segs.append(d)
            path = os.path.join(tmp, "analysis", f"{pid}.json")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"language": language, "language_probability": 1.0,
                           "language_forced": True,
                           "segments": segs,
                           "text": " ".join(s["text"] for s in segs),
                           "highlights": [], "selected": [], "ai_status": "fallback",
                           "max_clips": 3}, f, ensure_ascii=False)

        def uploads_snapshot():
            out = {}
            base = os.path.join(tmp, "uploads")
            for root, _dirs, files in os.walk(base):
                for name in files:
                    p = os.path.join(root, name)
                    with open(p, "rb") as f:
                        digest = hashlib.sha256(f.read()).hexdigest()
                    st = os.stat(p)
                    out[p] = (st.st_size, st.st_mtime_ns, digest)
            return out

        def render_one_clip(pid, email, start=0.0, end=6.0, title="Test clip"):
            code, saved = req("PATCH", f"/api/projects/{pid}/highlights",
                              body={"selected": [{"start": start, "end": end,
                                                  "title": title, "reason": "test"}]},
                              email=email)
            if code != 200:
                return None, f"highlights {code} {saved}"
            code, rn = req("POST", f"/api/projects/{pid}/render",
                           body={"caption_code": "en"}, email=email)
            if code != 202:
                return None, f"render {code} {rn}"
            st = wait_job((rn.get("job") or {}).get("id", ""), want_status="done", email=email)
            if st.get("status") != "done":
                return None, f"render job {json.dumps(st)[:300]}"
            code, clips_body = req("GET", f"/api/projects/{pid}/clips", email=email)
            clips = clips_body.get("clips", [])
            done = [c for c in clips if c.get("status") == "done"]
            if not done:
                return None, f"no done clip in {json.dumps(clips_body)[:300]}"
            return done[0], ""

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

        # --- Catalogue endpoints (public, no sign-in) ---
        code, lib = req("GET", "/api/media-library")
        items = lib.get("items", [])
        check("api-library-19-items",
              code == 200 and len(items) == 19, f"{code} {len(items)}")
        check("api-library-every-item-licence-source",
              code == 200 and all(i.get("licence") and i.get("source") and i.get("credit")
                                  for i in items))
        check("api-library-no-local-paths",
              code == 200 and tmp not in json.dumps(lib) and "/home/" not in json.dumps(lib))
        code, lib = req("GET", "/api/media-library?q=slideshow")
        check("api-library-search-slideshow",
              code == 200 and [i["id"] for i in lib.get("items", [])] == ["music-slideshow"])
        code, lib = req("GET", "/api/media-library?kind=sfx")
        check("api-library-filter-sfx-5",
              code == 200 and len(lib.get("items", [])) == 5)
        code, lib = req("GET", "/api/media-library?kind=motion&live=true")
        check("api-library-live-no-key-builtins-only",
              code == 200 and len(lib.get("items", [])) == 9, f"{code} {len(lib.get('items', []))}")
        code, st = req("GET", "/api/media-library/provider-status")
        check("api-library-provider-status",
              code == 200 and st.get("pixabay_configured") is False
              and "Pixabay Content License" in st.get("pixabay_licence", ""), json.dumps(st)[:200])
        code, loc = req_no_redirect("GET", "/api/media-library/music-sting/download")
        check("api-library-download-307-pixabay",
              code == 307 and loc.startswith("https://cdn.pixabay.com/audio/"),
              f"{code} {loc}")
        code, res = req("GET", "/api/media-library/gfx-lower-third/download")
        check("api-library-download-builtin-404", code == 404, f"{code} {res}")
        code, res = req("GET", "/api/media-library/nope/download")
        check("api-library-download-unknown-404", code == 404, f"{code} {res}")

        # --- Real rendered clip ---
        code, up = upload_file(str(fx["clip_mp4"]), plan="creator", email=USER)
        check("api-clip-upload-202", code == 202, f"{code} {up}")
        pid = (up.get("project") or {}).get("id", "")
        check("api-clip-project-ready", bool(wait_project_ready(pid, email=USER)), pid)
        seed_analysis(pid, "en", [
            {"start": 0, "end": 3, "text": "Hello and welcome to this short test clip."},
            {"start": 3, "end": 6, "text": "Thank you for watching this test."},
        ])
        clip, err = render_one_clip(pid, USER, 0.0, 6.0, "Library clip")
        check("api-clip-rendered", clip is not None, err)
        if clip is None:
            print(f"\n{passed} passed, {failed} failed")
            return
        clip_id = clip["id"]
        clip_path = os.path.join(tmp, "clips", pid, f"{clip_id}.mp4")
        with open(clip_path, "rb") as f:
            clip_hash_before = hashlib.sha256(f.read()).hexdigest()
        clip_srt_path = os.path.join(tmp, "clips", pid, f"{clip_id}.srt")
        clip_srt_before = open(clip_srt_path, "rb").read() if os.path.exists(clip_srt_path) else b""

        # --- Clip record: add / validate / remove ---
        code, rec = req("GET", f"/api/clips/{clip_id}/library", email=USER)
        lib = rec.get("library", {})
        check("api-clip-library-empty-record",
              code == 200 and lib.get("music") is None and lib.get("sfx") == []
              and lib.get("overlays") == [], json.dumps(rec)[:200])
        code, rec = req("POST", f"/api/clips/{clip_id}/library/add",
                        body={"kind": "music", "item_id": "music-sting", "volume": 0.2}, email=USER)
        lib = rec.get("library", {})
        check("api-clip-add-music-200",
              code == 200 and (lib.get("music") or {}).get("id") == "music-sting"
              and "Short music sting" in (lib.get("message") or ""), f"{code} {json.dumps(rec)[:300]}")
        code, res = req("POST", f"/api/clips/{clip_id}/library/add",
                        body={"kind": "music", "item_id": "music-sting", "volume": 0.6}, email=USER)
        check("api-clip-add-music-volume-422", code == 422, f"{code} {res}")
        code, rec = req("POST", f"/api/clips/{clip_id}/library/add",
                        body={"kind": "sfx", "item_id": "sfx-beep", "start_sec": 2.0, "volume": 0.8}, email=USER)
        lib = rec.get("library", {})
        check("api-clip-add-sfx-200",
              code == 200 and len(lib.get("sfx", [])) == 1
              and lib["sfx"][0].get("start_sec") == 2.0
              and lib["sfx"][0].get("entry_id"), f"{code} {json.dumps(rec)[:300]}")
        sfx_entry = lib["sfx"][0]["entry_id"]
        code, res = req("POST", f"/api/clips/{clip_id}/library/add",
                        body={"kind": "sfx", "item_id": "sfx-beep", "start_sec": 99.0}, email=USER)
        check("api-clip-add-sfx-past-end-422", code == 422, f"{code} {res}")
        code, rec = req("POST", f"/api/clips/{clip_id}/library/add",
                        body={"kind": "overlay", "style": "lower-third", "position": "bottom",
                              "start_sec": 1.0, "duration_sec": 3.0}, email=USER)
        lib = rec.get("library", {})
        check("api-clip-add-overlay-200",
              code == 200 and len(lib.get("overlays", [])) == 1
              and lib["overlays"][0].get("style") == "lower-third", f"{code} {json.dumps(rec)[:300]}")
        code, res = req("POST", f"/api/clips/{clip_id}/library/add",
                        body={"kind": "overlay", "style": "lower-third", "position": "side"}, email=USER)
        check("api-clip-add-overlay-bad-position-422", code == 422, f"{code} {res}")
        code, res = req("POST", f"/api/clips/{clip_id}/library/add",
                        body={"kind": "music", "item_id": "nope"}, email=USER)
        check("api-clip-add-unknown-item-422", code == 422, f"{code} {res}")
        code, rec = req("POST", f"/api/clips/{clip_id}/library/add",
                        body={"kind": "music", "item_id": "music-loop"}, email=USER)
        check("api-clip-add-music-replaces",
              code == 200 and (rec.get("library", {}).get("music") or {}).get("id") == "music-loop",
              f"{code} {json.dumps(rec)[:200]}")
        code, rec = req("DELETE", f"/api/clips/{clip_id}/library/{sfx_entry}", email=USER)
        check("api-clip-remove-sfx-200",
              code == 200 and len(rec.get("library", {}).get("sfx", [])) == 0, f"{code} {rec}")
        code, res = req("DELETE", f"/api/clips/{clip_id}/library/nope", email=USER)
        check("api-clip-remove-unknown-422", code == 422, f"{code} {res}")

        # --- Clip apply: real render, new clip record ---
        code, st = req("POST", f"/api/clips/{clip_id}/library/apply", email=USER)
        check("api-clip-apply-202", code == 202, f"{code} {st}")
        job_id = st.get("job_id", "")
        done = wait_job(job_id, want_status="done", email=USER) if job_id else {}
        check("api-clip-apply-job-done", done.get("status") == "done", json.dumps(done)[:300])
        code, clips_body = req("GET", f"/api/projects/{pid}/clips", email=USER)
        clips = clips_body.get("clips", [])
        applied = [c for c in clips if c.get("library_applied")]
        check("api-clip-applied-record",
              code == 200 and len(applied) == 1
              and (applied[0].get("library") or {}).get("original_clip_id") == clip_id,
              json.dumps(clips_body)[:400])
        if applied:
            a = applied[0]
            check("api-clip-applied-same-length",
                  abs(float(a.get("duration_sec") or 0) - float(clip.get("duration_sec") or 0)) <= 0.75,
                  f"{a.get('duration_sec')} vs {clip.get('duration_sec')}")
            check("api-clip-applied-captions-kept",
                  a.get("caption_code") == clip.get("caption_code"), json.dumps(a)[:200])
            applied_id = a["id"]
            code, payload, headers = req("GET", f"/api/clips/{applied_id}/download",
                                         email=USER, raw=True)
            ctype = (headers.get("Content-Type") or headers.get("content-type") or "")
            check("api-clip-applied-download-200",
                  code == 200 and len(payload) > 10000 and "video/mp4" in ctype,
                  f"{code} bytes={len(payload)} {ctype}")
            if code == 200:
                vpath = os.path.join(tmp, "applied_clip.mp4")
                with open(vpath, "wb") as f:
                    f.write(payload)
                check("api-clip-applied-duration-matches",
                      0 < ffprobe_duration(vpath)
                      and abs(ffprobe_duration(vpath) - float(clip.get("duration_sec") or 0)) <= 0.75,
                      f"dur={ffprobe_duration(vpath)}")
                check("api-clip-applied-has-audio", ffprobe_has_audio(vpath))
            srt_path = os.path.join(tmp, "clips", pid, f"{applied_id}.srt")
            check("api-clip-applied-srt-copied",
                  os.path.exists(srt_path) and open(srt_path, "rb").read() == clip_srt_before)
            with open(clip_path, "rb") as f:
                clip_hash_after = hashlib.sha256(f.read()).hexdigest()
            check("api-clip-original-untouched", clip_hash_after == clip_hash_before)
            code, res = req("POST", f"/api/clips/{clip_id}/library/apply", email=USER)
            check("api-clip-apply-again-422", code == 422, f"{code} {res}")
            code, res = req("POST", f"/api/clips/{applied_id}/library/apply", email=USER)
            check("api-clip-apply-applied-clip-422", code == 422, f"{code} {res}")
            code, res = req("POST", f"/api/clips/{applied_id}/library/undo", email=USER)
            check("api-clip-undo-200",
                  code == 200 and res.get("undone") is True
                  and (res.get("original_clip") or {}).get("id") == clip_id, f"{code} {res}")
            code, clips_body = req("GET", f"/api/projects/{pid}/clips", email=USER)
            check("api-clip-undo-gone-original-back",
                  code == 200 and len([c for c in clips_body.get("clips", [])
                                       if c.get("library_applied")]) == 0
                  and any(c.get("id") == clip_id for c in clips_body.get("clips", [])))
            code, res = req("POST", f"/api/clips/{applied_id}/library/undo", email=USER)
            check("api-clip-undo-again-404", code == 404, f"{code} {res}")
            # Empty record apply -> 422, then re-add and apply again.
            code, rec = req("DELETE", f"/api/clips/{clip_id}/library/music", email=USER)
            code, rec = req("DELETE", f"/api/clips/{clip_id}/library/{(rec.get('library', {}).get('overlays') or [{}])[0].get('entry_id', 'x')}", email=USER)
            code, res = req("POST", f"/api/clips/{clip_id}/library/apply", email=USER)
            check("api-clip-apply-empty-record-422", code == 422, f"{code} {res}")
            code, rec = req("POST", f"/api/clips/{clip_id}/library/add",
                            body={"kind": "music", "item_id": "music-sting", "volume": 0.2}, email=USER)
            code, rec = req("POST", f"/api/clips/{clip_id}/library/add",
                            body={"kind": "sfx", "item_id": "sfx-beep", "start_sec": 1.0, "volume": 0.8}, email=USER)
            check("api-clip-readd-sfx-200",
                  code == 200 and len(rec.get("library", {}).get("sfx", [])) == 1, f"{code} {rec}")
            code, rec = req("POST", f"/api/clips/{clip_id}/library/add",
                            body={"kind": "overlay", "style": "light-sweep", "position": "full",
                                  "start_sec": 0.0, "duration_sec": 6.0}, email=USER)
            code, st = req("POST", f"/api/clips/{clip_id}/library/apply", email=USER)
            job_id = st.get("job_id", "")
            done = wait_job(job_id, want_status="done", email=USER) if job_id else {}
            check("api-clip-reapply-after-undo-done", done.get("status") == "done", json.dumps(done)[:300])
            code, clips_body = req("GET", f"/api/projects/{pid}/clips", email=USER)
            applied2 = [c for c in clips_body.get("clips", []) if c.get("library_applied")]
            if applied2:
                code, res = req("POST", f"/api/clips/{applied2[0]['id']}/library/undo", email=USER)
                check("api-clip-undo-second-200", code == 200 and res.get("undone") is True)

        # --- Errors: unknown clip, cross-account, flag off ---
        code, res = req("GET", "/api/clips/nope/library", email=USER)
        check("api-unknown-clip-library-404", code == 404, str(code))
        code, res = req("GET", f"/api/clips/{clip_id}/library", email=USER_OTHER)
        check("api-other-account-library-403", code == 403, f"{code} {res}")
        code, res = req("POST", f"/api/clips/{clip_id}/library/add",
                        body={"kind": "music", "item_id": "music-sting"}, email=USER_OTHER)
        check("api-other-account-add-403", code == 403, f"{code} {res}")
        flags_path = os.path.join(tmp, "feature_flags.json")
        with open(flags_path, "w", encoding="utf-8") as f:
            json.dump({"flags": {"media_library": False}}, f)
        code, res = req("GET", "/api/media-library")
        check("api-flag-off-library-503", code == 503, f"{code} {res}")
        code, res = req("POST", f"/api/clips/{clip_id}/library/add",
                        body={"kind": "music", "item_id": "music-sting"}, email=USER)
        check("api-flag-off-add-503", code == 503, f"{code} {res}")
        with open(flags_path, "w", encoding="utf-8") as f:
            json.dump({"flags": {"media_library": True}}, f)
        code, res = req("GET", "/api/media-library")
        check("api-flag-on-library-200-again", code == 200, f"{code} {res}")

        # --- Project level: whole video ---
        snap_before = uploads_snapshot()
        code, up2 = upload_file(str(fx["clip_mp4"]), plan="creator", email=USER_PROJ)
        check("api-project-upload-202", code == 202, f"{code} {up2}")
        pid2 = (up2.get("project") or {}).get("id", "")
        check("api-project-ready", bool(wait_project_ready(pid2, email=USER_PROJ)), pid2)
        # The master SRT comes from the stored analysis — seed one so
        # the SRT download has real cues (a real project is analysed).
        seed_analysis(pid2, "en", [
            {"start": 0, "end": 3, "text": "Hello and welcome to this short test clip."},
            {"start": 3, "end": 6, "text": "Thank you for watching this test."},
        ])
        code, rec = req("GET", f"/api/projects/{pid2}/library", email=USER_PROJ)
        check("api-project-library-empty",
              code == 200 and rec.get("library", {}).get("music") is None
              and rec.get("library", {}).get("has_master") is False, json.dumps(rec)[:200])
        code, res = req("POST", f"/api/projects/{pid2}/library/apply", email=USER_PROJ)
        check("api-project-apply-empty-422", code == 422, f"{code} {res}")
        code, rec = req("POST", f"/api/projects/{pid2}/library/add",
                        body={"kind": "music", "item_id": "music-sting", "volume": 0.2}, email=USER_PROJ)
        check("api-project-add-music-200",
              code == 200 and (rec.get("library", {}).get("music") or {}).get("id") == "music-sting")
        code, rec = req("POST", f"/api/projects/{pid2}/library/add",
                        body={"kind": "overlay", "style": "top-banner", "position": "top",
                              "start_sec": 0.0, "duration_sec": 6.0}, email=USER_PROJ)
        check("api-project-add-overlay-200",
              code == 200 and len(rec.get("library", {}).get("overlays", [])) == 1)
        code, st = req("POST", f"/api/projects/{pid2}/library/apply", email=USER_PROJ)
        check("api-project-apply-202", code == 202, f"{code} {st}")
        job_id = st.get("job_id", "")
        done = wait_job(job_id, want_status="done", email=USER_PROJ) if job_id else {}
        check("api-project-apply-job-done", done.get("status") == "done", json.dumps(done)[:300])
        code, rec = req("GET", f"/api/projects/{pid2}/library", email=USER_PROJ)
        lib2 = rec.get("library", {})
        check("api-project-library-has-master",
              code == 200 and lib2.get("has_master") is True and lib2.get("status") == "preview",
              json.dumps(rec)[:300])
        code, payload, headers = req("GET", f"/api/projects/{pid2}/library/video",
                                     email=USER_PROJ, raw=True)
        ctype = (headers.get("Content-Type") or headers.get("content-type") or "")
        check("api-project-master-download-200",
              code == 200 and len(payload) > 10000 and "video/mp4" in ctype,
              f"{code} bytes={len(payload)} {ctype}")
        if code == 200:
            vpath = os.path.join(tmp, "project_master.mp4")
            with open(vpath, "wb") as f:
                f.write(payload)
            check("api-project-master-duration-matches",
                  0 < ffprobe_duration(vpath) and abs(ffprobe_duration(vpath) - 6.0) <= 0.75,
                  f"dur={ffprobe_duration(vpath)}")
            check("api-project-master-has-audio", ffprobe_has_audio(vpath))
        code, payload, headers = req("GET", f"/api/projects/{pid2}/library/srt",
                                     email=USER_PROJ, raw=True)
        check("api-project-master-srt-200",
              code == 200 and len(payload) > 0, f"{code} bytes={len(payload)}")
        snap_after = uploads_snapshot()
        check("api-project-source-untouched", snap_after == snap_before or all(
            snap_after.get(k) == v for k, v in snap_before.items() if k in snap_after),
            "uploads dir changed")
        code, rec = req("POST", f"/api/projects/{pid2}/library/accept", email=USER_PROJ)
        check("api-project-accept-200",
              code == 200 and rec.get("library", {}).get("status") == "accepted", f"{code} {rec}")
        code, res = req("POST", f"/api/projects/{pid2}/library/discard", email=USER_PROJ)
        check("api-project-discard-200", code == 200 and res.get("discarded") is True, f"{code} {res}")
        code, res = req("GET", f"/api/projects/{pid2}/library/video", email=USER_PROJ)
        check("api-project-master-gone-after-discard", code == 404, f"{code} {res}")
        code, res = req("GET", f"/api/projects/{pid2}/library/srt", email=USER_PROJ)
        check("api-project-srt-gone-after-discard", code == 404, f"{code} {res}")
        code, res = req("POST", f"/api/projects/{pid2}/library/accept", email=USER_PROJ)
        check("api-project-accept-nothing-422", code == 422, f"{code} {res}")
        code, res = req("POST", f"/api/projects/{pid2}/library/discard", email=USER_PROJ)
        check("api-project-discard-nothing-422", code == 422, f"{code} {res}")

        # --- No-audio video + music -> the master HAS audio ---
        code, up3 = upload_file(
            str(Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) / "tests" / "media" / "noaudio.mp4"),
            plan="creator", email=USER_NOAUDIO)
        check("api-noaudio-upload-202", code == 202, f"{code} {up3}")
        pid3 = (up3.get("project") or {}).get("id", "")
        check("api-noaudio-project-ready", bool(wait_project_ready(pid3, email=USER_NOAUDIO)), pid3)
        code, rec = req("POST", f"/api/projects/{pid3}/library/add",
                        body={"kind": "music", "item_id": "music-sting", "volume": 0.2}, email=USER_NOAUDIO)
        check("api-noaudio-add-music-200", code == 200, f"{code} {rec}")
        code, st = req("POST", f"/api/projects/{pid3}/library/apply", email=USER_NOAUDIO)
        job_id = st.get("job_id", "")
        done = wait_job(job_id, want_status="done", timeout=300, email=USER_NOAUDIO) if job_id else {}
        check("api-noaudio-apply-job-done", done.get("status") == "done", json.dumps(done)[:300])
        code, payload, headers = req("GET", f"/api/projects/{pid3}/library/video",
                                     email=USER_NOAUDIO, raw=True)
        if code == 200:
            vpath = os.path.join(tmp, "noaudio_master.mp4")
            with open(vpath, "wb") as f:
                f.write(payload)
            check("api-noaudio-master-has-audio", ffprobe_has_audio(vpath))

        # --- Branding: no provider names in any returned message ---
        code, lib = req("GET", "/api/media-library")
        blob = json.dumps(lib) + json.dumps(done)
        bad = [w for w in ("Scribe", "ElevenLabs", "Whisper", "Gemini", "OpenAI", "tiny", "small")
               if w in blob]
        check("api-no-provider-names-in-messages", code == 200 and not bad,
              f"found={bad} blob={blob[:300]}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        server_log.close()


if __name__ == "__main__":
    main()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)
