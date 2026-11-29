"""Driver for the Opus transition worker test (Step 3).

Run ONLY by backend/tests/test_opus_style.py, in a subprocess with
SHORTSAGE_DATA_DIR pointed at a temp dir (set here from argv[1]
before any app import, so the real stores are never touched):
    python tests/opus_combine_driver.py <data_dir>

Builds one fake project with two real 6 s rendered clips (one with
audio, one without), then runs process_combine_job for each
transition — cut, crossfade, dip, slide — and checks the combined
record, the output file, and the shifted SRT. Prints PASS lines and
exits 0 only when every check passes.
"""
import os
import subprocess
import sys

DATA_DIR = sys.argv[1]
os.environ["SHORTSAGE_DATA_DIR"] = DATA_DIR
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import combine as combine_mod  # noqa: E402
from app import projects as projects_mod  # noqa: E402
from app import progress as progress_mod  # noqa: E402
from app import render as render_mod  # noqa: E402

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


def _srt_time(sec):
    ms = round(sec * 1000)
    return f"{ms // 3600000:02d}:{(ms // 60000) % 60:02d}:{(ms // 1000) % 60:02d},{ms % 1000:03d}"


def _cue_start(srt_text, needle):
    """Start time (seconds) of the cue whose body contains needle."""
    for block in srt_text.strip().split("\n\n"):
        lines = block.strip().splitlines()
        if len(lines) >= 3 and needle in "\n".join(lines[2:]):
            start = lines[1].split(" --> ")[0].strip()
            h, m, rest = start.split(":")
            s, ms = rest.split(",")
            return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0
    return None


def main():
    project_id = "opus-transitions"
    projects_mod.create_project(project_id, "Transition test", "starter", user_email=None)
    clip_dir = render_mod.CLIPS_DIR / project_id
    clip_dir.mkdir(parents=True, exist_ok=True)
    # Two real 6 s clips: red with a tone, blue silent. Distinct SRT
    # cue text per clip so the combined SRT can be checked by content.
    specs = [("clip0", "red", True, "one"), ("clip1", "blue", False, "two")]
    records = []
    for cid, color, with_audio, tag in specs:
        path = clip_dir / f"{cid}.mp4"
        cmd = ["ffmpeg", "-y", "-v", "error",
               "-f", "lavfi", "-i", f"color=c={color}:s=360x640:d=6:r=30"]
        if with_audio:
            cmd += ["-f", "lavfi", "-i", "sine=frequency=440:d=6",
                    "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac"]
        else:
            cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-an"]
        cmd.append(str(path))
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        check(f"worker-fixture-{cid}", r.returncode == 0, (r.stderr or "")[:200])
        srt = "".join(
            f"{i + 1}\n{_srt_time(a)} --> {_srt_time(b)}\n{tag}-{chr(97 + i)}\n\n"
            for i, (a, b) in enumerate([(0.0, 2.0), (3.0, 5.0)]))
        (clip_dir / f"{cid}.srt").write_text(srt)
        records.append({"id": cid, "project_id": project_id, "title": f"Clip {tag}",
                        "start": 0.0, "end": 6.0, "duration_sec": 6.0,
                        "status": "done", "order": len(records),
                        "width": 360, "height": 640, "created_at": 1})
    render_mod._save_clips(project_id, records)

    expected_dur = {"cut": 12.0, "crossfade": 11.5, "dip": 11.5, "slide": 11.5}
    expected_second_cue = {"cut": 6.0, "crossfade": 5.5, "dip": 5.5, "slide": 5.5}
    for transition in ("cut", "crossfade", "dip", "slide"):
        res = combine_mod.trigger_combine(
            project_id, None, ["clip0", "clip1"],
            title=f"Combined {transition}", transition=transition)
        combine_mod.process_combine_job(res["job"]["id"])
        items = combine_mod.list_combined(project_id)
        rec = items[0] if items else None
        check(f"worker-{transition}-record",
              rec is not None and rec.get("transition") == transition
              and rec.get("title") == f"Combined {transition}", str(rec))
        if rec is None:
            continue
        check(f"worker-{transition}-duration",
              abs(float(rec.get("duration_sec") or 0) - expected_dur[transition]) < 1.0,
              str(rec.get("duration_sec")))
        out_path = clip_dir / f"{rec['id']}.mp4"
        check(f"worker-{transition}-file", out_path.exists() and out_path.stat().st_size > 0)
        probe = render_mod._ffprobe(str(out_path))
        vs = render_mod._video_stream(probe)
        check(f"worker-{transition}-dims",
              vs is not None and int(vs.get("width") or 0) == 360
              and int(vs.get("height") or 0) == 640, str(vs))
        check(f"worker-{transition}-has-audio", render_mod._has_audio(probe))
        srt_text = (clip_dir / f"{rec['id']}.srt").read_text()
        check(f"worker-{transition}-srt-second-clip",
              _cue_start(srt_text, "two-a") == expected_second_cue[transition],
              srt_text[:200])
        check(f"worker-{transition}-job-done",
              (progress_mod.JOBS.get(res["job"]["id"]) or {}).get("status") == "done")
    # A bad transition never queues — trigger raises first.
    try:
        combine_mod.trigger_combine(project_id, None, ["clip0", "clip1"], transition="spin")
        check("worker-bad-transition-raises", False)
    except ValueError:
        check("worker-bad-transition-raises", True)
    # A clip shorter than the transition fails honestly: no combined
    # record is created for it.
    before = len(combine_mod.list_combined(project_id))
    short_path = clip_dir / "clip_short.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                    "-i", "color=c=green:s=360x640:d=0.4:r=30",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(short_path)],
                   capture_output=True, timeout=60)
    (clip_dir / "clip_short.srt").write_text("")
    records.append({"id": "clip_short", "project_id": project_id, "title": "Short",
                    "start": 0.0, "end": 0.4, "duration_sec": 0.4,
                    "status": "done", "order": 2, "width": 360, "height": 640,
                    "created_at": 2})
    render_mod._save_clips(project_id, records)
    res = combine_mod.trigger_combine(project_id, None, ["clip0", "clip_short"],
                                      title="Too short", transition="crossfade")
    combine_mod.process_combine_job(res["job"]["id"])
    check("worker-short-clip-no-record",
          len(combine_mod.list_combined(project_id)) == before)
    print(f"worker: {passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
