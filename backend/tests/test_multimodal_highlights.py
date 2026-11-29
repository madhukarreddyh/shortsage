"""Multimodal highlights tests (Step 3a).

Stdlib only; run from backend/:
  .venv/bin/python tests/test_multimodal_highlights.py
Exits 0 only when every check passes. Prints a line per check.

Coverage:
- Unit: virality fusion math (incl. the 40/30/30 text regression
  guards), visual-weight admin config (isolated temp settings
  file — the live admin_settings.json is never touched), frame
  alignment / caps / scene cuts (real ffmpeg on
  tests/media/test_en.mp4, 15.04 s), vision prompt + reply
  parsing, mocked vision calls (ok / 429 / not configured),
  SDK + connector vision transports (fake genai module, no
  network), fusion through suggest_highlights_with_fallback
  (mocked AI picks: strong-visual clip outscores an identical
  talking-head clip; no visual scores = byte-identical old
  behaviour).
- Live (ONE real call, informational): a real Gemini vision call
  on real frames from test_en.mp4. It never fails the suite —
  a 429 prints LIVE-VISION-UNTESTED with the reason, honestly.

No server is started, no live data dir is written, and no user
video is used (test_en.mp4 only).
"""
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Isolate the virality settings BEFORE importing app.virality
# (its SETTINGS_PATH is computed at import time).
_SETTINGS_TMP = tempfile.mkdtemp(prefix="mm_virality_")
os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"] = os.path.join(_SETTINGS_TMP, "admin_settings.json")

MEDIA = "tests/media/test_en.mp4"
DURATION = 15.04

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


def main():
    from app import ai_providers as ai_mod
    from app import virality as virality_mod
    from app import visual as visual_mod

    print("== unit: virality fusion math ==")
    # Default visual weight 15: (1-0.15)*text + 0.15*visual.
    check("fuse-default-80-100", virality_mod.fuse_visual_score(80, 100) == 83,
          str(virality_mod.fuse_visual_score(80, 100)))
    check("fuse-default-80-0", virality_mod.fuse_visual_score(80, 0) == 68)
    check("fuse-weight-0-unchanged", virality_mod.fuse_visual_score(80, 100, 0) == 80)
    check("fuse-weight-50-half", virality_mod.fuse_visual_score(80, 100, 50) == 90)
    check("fuse-weight-25", virality_mod.fuse_visual_score(70, 90, 25) == 75)
    check("fuse-missing-none",
          virality_mod.fuse_visual_score(None, 90) is None
          and virality_mod.fuse_visual_score(80, None) is None)
    check("fuse-clamped", virality_mod.fuse_visual_score(100, 100) == 100
          and virality_mod.fuse_visual_score(0, 0) == 0)
    # Regression guards: text-only virality is exactly as before.
    check("text-math-40-30-30", virality_mod.compute_virality(90, 80, 70) == 81)
    check("text-math-custom", virality_mod.compute_virality(80, 60, 40,
          {"hook": 50, "context": 25, "engagement": 25}) == 65)
    check("text-weights-default",
          virality_mod.get_weights() == {"hook": 40, "context": 30, "engagement": 30},
          str(virality_mod.get_weights()))

    print("== unit: visual weight admin config ==")
    check("visual-weight-default", virality_mod.get_visual_weight() == 15.0,
          str(virality_mod.get_visual_weight()))
    try:
        virality_mod.validate_visual_weight(51)
        check("visual-weight-51-rejected", False, "no error raised")
    except ValueError as e:
        check("visual-weight-51-rejected", "50" in str(e), str(e))
    try:
        virality_mod.validate_visual_weight(-1)
        check("visual-weight-neg-rejected", False, "no error raised")
    except ValueError:
        check("visual-weight-neg-rejected", True)
    check("visual-weight-set-25", virality_mod.set_visual_weight(25) == 25.0
          and virality_mod.get_visual_weight() == 25.0)
    check("visual-weight-preserves-text-weights",
          virality_mod.get_weights() == {"hook": 40, "context": 30, "engagement": 30})
    check("visual-weight-set-weights-preserves-visual",
          virality_mod.set_weights({"hook": 50, "context": 25, "engagement": 25})
          == {"hook": 50, "context": 25, "engagement": 25}
          and virality_mod.get_visual_weight() == 25.0)
    virality_mod.set_weights({"hook": 40, "context": 30, "engagement": 30})
    virality_mod.set_visual_weight(15)

    print("== unit: score_breakdown carries + fuses visual ==")
    bd = virality_mod.score_breakdown(
        {"hook_score": 90, "context_score": 80, "engagement_score": 70,
         "visual_score": 100, "score_reason": "r"})
    check("breakdown-visual-fused", bd["visual_score"] == 100
          and bd["virality_score"] == 84 and bd["score"] == 84, str(bd))
    bd2 = virality_mod.score_breakdown(
        {"hook_score": 90, "context_score": 80, "engagement_score": 70})
    check("breakdown-no-visual-unchanged", bd2["virality_score"] == 81
          and "visual_score" not in bd2, str(bd2))

    print("== unit: apply_visual_to_highlights ==")
    segs = [
        {"start": 0.0, "end": 10.0, "text": "First moment here."},
        {"start": 10.0, "end": 20.0, "text": "Second moment here."},
    ]
    clip = {"start": 0.0, "end": 20.0, "title": "Both", "reason": "r",
            "hook_score": 80, "context_score": 80, "engagement_score": 80,
            "virality_score": 80, "score": 80, "score_reason": "r"}
    out = virality_mod.apply_visual_to_highlights(
        [clip], segs, {0: 90, 1: 30}, {0: "Action shot", 1: "Static head"})
    # Overlap-weighted visual = (90*10 + 30*10)/20 = 60; fused = 0.85*80 + 0.15*60 = 77.
    check("apply-weighted-average", out[0]["visual_score"] == 60
          and out[0]["virality_score"] == 77 and out[0]["score"] == 77, str(out[0]))
    check("apply-visual-reason", out[0].get("visual_reason") == "Action shot", str(out[0]))
    check("apply-does-not-mutate-input", "visual_score" not in clip, str(clip))
    out1 = virality_mod.apply_visual_to_highlights(
        [dict(clip, start=0.0, end=10.0)], segs, {0: 90, 1: 30})
    check("apply-single-segment", out1[0]["visual_score"] == 90
          and out1[0]["virality_score"] == 82, str(out1[0]))
    # Strong visual beats talking head on identical text scores (text 80).
    # talking: 0.85*80 + 0.15*20 = 71; strong: 0.85*80 + 0.15*95 = 82.25 -> 82.
    talking = dict(clip, start=0.0, end=10.0)
    strong = dict(clip, start=10.0, end=20.0)
    both = virality_mod.apply_visual_to_highlights(
        [talking, strong], segs, {0: 20, 1: 95})
    check("apply-visual-lifts-strong-clip",
          both[1]["virality_score"] > both[0]["virality_score"]
          and both[1]["virality_score"] == 82 and both[0]["virality_score"] == 71,
          str([(c["virality_score"], c["visual_score"]) for c in both]))
    # No scores at all: byte-identical old behaviour.
    untouched = virality_mod.apply_visual_to_highlights([clip], segs, {})
    check("apply-empty-noop", untouched == [clip], str(untouched))
    untouched2 = virality_mod.apply_visual_to_highlights([clip], segs, None)
    check("apply-none-noop", untouched2 == [clip], str(untouched2))
    # Clip covering no scored segment is left alone.
    far = dict(clip, start=30.0, end=40.0)
    out_far = virality_mod.apply_visual_to_highlights([far], segs, {0: 90})
    check("apply-unscored-clip-unchanged", "visual_score" not in out_far[0], str(out_far[0]))
    # Clip with no text score keeps no combined score but records visual.
    noscore = {"start": 0.0, "end": 10.0, "title": "N", "reason": "r"}
    out_ns = virality_mod.apply_visual_to_highlights([noscore], segs, {0: 90})
    check("apply-no-text-score-keeps-none",
          out_ns[0]["visual_score"] == 90 and out_ns[0].get("virality_score") is None,
          str(out_ns[0]))

    print("== unit: frame index sampling ==")
    check("pick-all-when-few", visual_mod._pick_segment_indices(3, 24) == [0, 1, 2])
    picked = visual_mod._pick_segment_indices(100, 10)
    check("pick-capped-even", len(picked) == 10 and picked[0] == 0 and picked[-1] == 99
          and len(set(picked)) == 10, str(picked))
    check("pick-one", visual_mod._pick_segment_indices(50, 1) == [0])

    print("== unit: vision prompt + reply parsing ==")
    frames = [
        {"timestamp": 2.5, "segment_index": 0, "path": "/tmp/a.jpg", "scene_cut": False},
        {"timestamp": 7.5, "segment_index": 1, "path": "/tmp/b.jpg", "scene_cut": True},
    ]
    prompt = visual_mod.build_vision_prompt(frames, segs)
    check("prompt-has-timestamps", "2.5s" in prompt and "7.5s" in prompt, prompt[:300])
    check("prompt-has-segment-text", "First moment here." in prompt)
    check("prompt-flags-scene-cut", "scene changes inside this segment" in prompt)
    check("prompt-asks-json", "visual_score" in prompt and "JSON ONLY" in prompt)
    scores, reasons = visual_mod.parse_visual_scores(
        '```json\n[{"segment_index": 0, "visual_score": 150, "visual_reason": "Big action"},'
        ' {"segment_index": 1, "visual_score": 40, "visual_reason": "Static"}]```', 2)
    check("parse-fences-and-clamp", scores == {0: 100, 1: 40}
          and reasons[0] == "Big action", f"{scores} {reasons}")
    scores, _ = visual_mod.parse_visual_scores(
        '[{"segment_index": 9, "visual_score": 80}, {"segment_index": 0, "visual_score": "junk"}]', 2)
    check("parse-drops-bad-idx-and-junk", scores == {}, str(scores))
    scores, _ = visual_mod.parse_visual_scores("not json at all", 2)
    check("parse-junk-empty", scores == {}, str(scores))
    scores, _ = visual_mod.parse_visual_scores("", 2)
    check("parse-empty-empty", scores == {}, str(scores))

    print("== unit: vision scoring, mocked provider ==")
    class FakeProvider:
        def __init__(self, text=None, error=None, configured=True):
            self.text, self.error, self._configured = text, error, configured
        def configured(self):
            return self._configured
        def generate_with_images(self, prompt, images):
            if self.error is not None:
                raise self.error
            return self.text

    fake_frames = {"frames": [
        {"timestamp": 2.5, "segment_index": 0, "path": "/tmp/a.jpg"},
        {"timestamp": 7.5, "segment_index": 1, "path": "/tmp/b.jpg"},
    ], "tmpdir": "/tmp"}
    # Files do not exist, so image bytes cannot be read -> "failed" before any call.
    res = visual_mod.score_segments_visual(fake_frames, segs, provider=FakeProvider('[]'))
    check("vision-missing-files-failed", res["status"] == "failed"
          and res["frames_sent"] == 0, str(res))
    with tempfile.TemporaryDirectory() as td:
        import base64
        tiny_jpg = base64.b64decode(
            "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////"
            "2wBDAf//////////////////////////////////////////////////////////////////////////////////////wAARCAABAAEDASIAAhEBAxEB/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/xAAUAQEAAAAAAAAAAAAAAAAAAAAA/8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAwDAQACEQMRAD8AvwH/2Q==")
        paths = []
        for i in range(2):
            p = os.path.join(td, f"f{i}.jpg")
            with open(p, "wb") as f:
                f.write(tiny_jpg)
            paths.append(p)
        real_frames = {"frames": [
            {"timestamp": 2.5, "segment_index": 0, "path": paths[0]},
            {"timestamp": 7.5, "segment_index": 1, "path": paths[1]},
        ], "tmpdir": td}
        res = visual_mod.score_segments_visual(
            real_frames, segs,
            provider=FakeProvider('[{"segment_index": 0, "visual_score": 85, "visual_reason": "Action"},'
                                  ' {"segment_index": 1, "visual_score": 40, "visual_reason": "Static head"}]'))
        check("vision-mocked-ok", res["status"] == "ok" and res["scores"] == {0: 85, 1: 40}
              and res["frames_sent"] == 2, str(res))
        res = visual_mod.score_segments_visual(
            real_frames, segs,
            provider=FakeProvider(error=ValueError(
                "AI highlights failed — the AI provider is rate-limiting requests right now. Try again later.")))
        check("vision-429-rate-limited", res["status"] == "rate_limited"
              and res["scores"] == {}, str(res))
        res = visual_mod.score_segments_visual(
            real_frames, segs,
            provider=FakeProvider(error=ValueError("AI highlights failed — the provider returned an error (HTTP 500).")))
        check("vision-500-failed", res["status"] == "failed" and res["scores"] == {}, str(res))
        res = visual_mod.score_segments_visual(
            real_frames, segs, provider=FakeProvider(text="[]"))
        check("vision-empty-reply-failed", res["status"] == "failed", str(res))
        res = visual_mod.score_segments_visual(
            real_frames, segs, provider=FakeProvider(configured=False))
        check("vision-not-configured", res["status"] == "not_configured", str(res))
    res = visual_mod.score_segments_visual(None, segs, provider=FakeProvider('[]'))
    check("vision-no-frames-skipped", res["status"] == "skipped", str(res))

    print("== unit: GeminiProvider.generate_with_images transports (no network) ==")
    # Connector path: no stored key, connector available, canned reply.
    with patch.object(ai_mod, "get_gemini_api_key", return_value=None):
        fake_conn = SimpleNamespace(
            connector_available=lambda: True,
            generate_content_with_images=lambda p, imgs, model="gemini-2.5-flash": '[{"segment_index": 0, "visual_score": 77}]')
        with patch.dict("sys.modules", {"app.gemini_connector": fake_conn}):
            import app.gemini_connector as gc_mod
            with patch.object(gc_mod, "connector_available", lambda: True), \
                 patch.object(gc_mod, "generate_content_with_images",
                              lambda p, imgs, model="gemini-2.5-flash": '[{"segment_index": 0, "visual_score": 77}]'):
                out = ai_mod.GeminiProvider().generate_with_images("prompt", [("image/jpeg", b"xx")])
                check("vision-connector-path", out == '[{"segment_index": 0, "visual_score": 77}]', out)
    # SDK path: fake google.generativeai module, success + 429 mapping.
    class FakeGenModel:
        def __init__(self, model):
            self.model = model
        def generate_content(self, parts, generation_config=None):
            if getattr(FakeGenModel, "fail_429", False):
                raise Exception("429 ResourceExhausted: quota exceeded")
            return SimpleNamespace(text='[{"segment_index": 0, "visual_score": 66}]')
    fake_genai = SimpleNamespace(
        configure=lambda api_key=None: None,
        GenerationConfig=lambda **kw: kw,
        GenerativeModel=FakeGenModel)
    with patch.object(ai_mod, "get_gemini_api_key", return_value="fake-key"), \
         patch.dict("sys.modules", {"google.generativeai": fake_genai}):
        out = ai_mod.GeminiProvider().generate_with_images("prompt", [("image/jpeg", b"xx")])
        check("vision-sdk-path", out == '[{"segment_index": 0, "visual_score": 66}]', out)
        FakeGenModel.fail_429 = True
        try:
            ai_mod.GeminiProvider().generate_with_images("prompt", [("image/jpeg", b"xx")])
            check("vision-sdk-429-wording", False, "no error raised")
        except ValueError as e:
            check("vision-sdk-429-wording", "rate-limiting" in str(e), str(e))
        finally:
            FakeGenModel.fail_429 = False
    try:
        ai_mod.GeminiProvider().generate_with_images("prompt", [])
        check("vision-no-images-rejected", False, "no error raised")
    except ValueError:
        check("vision-no-images-rejected", True)

    print("== unit: fusion through the highlight chain (mocked AI picks) ==")
    chain_segs = [
        {"start": 0.0, "end": 20.0, "text": "The secret is simple, never start boring, always open with the most shocking moment first!"},
        {"start": 30.0, "end": 50.0, "text": "Why does this work? Because the first three seconds decide everything, and most creators waste them!"},
        {"start": 60.0, "end": 80.0, "text": "Here is the best trick I learned, cut everything that does not earn its place, keep only the strongest lines!"},
    ]
    fake_ai = [
        {"start": 0.0, "end": 20.0, "title": "The secret", "reason": "r",
         "hook_score": 90, "context_score": 80, "engagement_score": 85,
         "score_reason": "Hook in 2s"},
        {"start": 60.0, "end": 80.0, "title": "Best trick", "reason": "r",
         "hook_score": 80, "context_score": 80, "engagement_score": 80,
         "score_reason": "Strong tip"},
    ]
    with patch.object(ai_mod.GeminiProvider, "suggest_highlights", return_value=fake_ai), \
         patch.object(ai_mod.GeminiProvider, "configured", return_value=True):
        h, src, err = ai_mod.suggest_highlights_with_fallback(
            chain_segs, 85.0, 5, visual_scores={0: 95, 2: 20},
            visual_reasons={0: "Live demo", 2: "Static head"})
        check("chain-fusion-source-ai", src == "ai" and len(h) == 2, f"{src} {len(h)}")
        # Text scores: clip0 = 0.4*90+0.3*80+0.3*85 = 85.5 -> 86? (36+24+25.5=85.5, round-half-even -> 86)
        # fused clip0 = 0.85*86 + 0.15*95 = 73.1+14.25 = 87.35 -> 87; clip1 text 80, fused 0.85*80+0.15*20 = 71.
        check("chain-fusion-scores", h[0].get("visual_score") == 95
              and h[0]["virality_score"] == 87 and h[1].get("visual_score") == 20
              and h[1]["virality_score"] == 71, str(h))
        check("chain-fusion-keeps-picks", h[0]["start"] == 0.0 and h[1]["start"] == 60.0, str(h))
        check("chain-fusion-reason", h[0].get("visual_reason") == "Live demo", str(h[0]))
        h2, src2, _ = ai_mod.suggest_highlights_with_fallback(chain_segs, 85.0, 5)
        check("chain-no-visual-unchanged", h2[0]["virality_score"] == 86
              and "visual_score" not in h2[0] and h2[1]["virality_score"] == 80, str(h2))

    print("== real ffmpeg: frame extraction on test_en.mp4 ==")
    t0 = time.time()
    segs3 = [
        {"start": 0.0, "end": 5.0, "text": "Hello and welcome."},
        {"start": 5.0, "end": 10.0, "text": "This is the middle part."},
        {"start": 10.0, "end": 15.04, "text": "And this is the end."},
    ]
    fs = visual_mod.extract_frames(MEDIA, segs3, DURATION)
    dt = time.time() - t0
    try:
        check("frames-count-3", len(fs["frames"]) == 3, str(fs))
        got_ts = [f["timestamp"] for f in fs["frames"]]
        check("frames-aligned-to-midpoints",
              abs(got_ts[0] - 2.5) < 0.05 and abs(got_ts[1] - 7.5) < 0.05
              and abs(got_ts[2] - 12.52) < 0.05, str(got_ts))
        check("frames-segment-index", [f["segment_index"] for f in fs["frames"]] == [0, 1, 2],
              str(fs["frames"]))
        ok_jpeg = True
        sizes = []
        for f in fs["frames"]:
            with open(f["path"], "rb") as fh:
                head = fh.read(3)
                sizes.append(os.path.getsize(f["path"]))
            if head != b"\xff\xd8\xff":
                ok_jpeg = False
        check("frames-are-jpegs", ok_jpeg and all(s > 100 for s in sizes), str(sizes))
        print(f"  (3 frames extracted in {dt:.2f}s; sizes {sizes} bytes)")
        check("frames-fast-enough", dt < 30.0, f"{dt:.2f}s")
    finally:
        visual_mod.cleanup_frame_set(fs)
        check("frames-cleanup", not os.path.exists(fs["tmpdir"]), fs["tmpdir"])
    # Cap: 20 segments, max_frames=4 -> 4 frames incl. first/last segment.
    segs20 = [{"start": i * 0.75, "end": (i + 1) * 0.75, "text": f"Part {i}."} for i in range(20)]
    fs4 = visual_mod.extract_frames(MEDIA, segs20, DURATION, max_frames=4)
    try:
        idxs = [f["segment_index"] for f in fs4["frames"]]
        check("frames-capped-4", len(fs4["frames"]) == 4 and idxs[0] == 0 and idxs[-1] == 19,
              str(idxs))
    finally:
        visual_mod.cleanup_frame_set(fs4)
    # Scene cuts: list of in-range floats (no count claim — content-dependent).
    cuts = visual_mod.detect_scene_cuts(MEDIA)
    check("scene-cuts-in-range",
          isinstance(cuts, list) and all(0.0 <= c <= DURATION for c in cuts), str(cuts))
    print(f"  (scene cuts in test_en.mp4: {len(cuts)} -> {cuts[:5]})")
    try:
        visual_mod.extract_frames("tests/media/nope.mp4", segs3, DURATION)
        check("frames-missing-file-raises", False, "no error raised")
    except ValueError:
        check("frames-missing-file-raises", True)
    try:
        visual_mod.extract_frames(MEDIA, [], DURATION)
        check("frames-no-segments-raises", False, "no error raised")
    except ValueError:
        check("frames-no-segments-raises", True)

    print("== live: ONE real Gemini vision call on real frames (informational) ==")
    provider = ai_mod.get_provider()
    if not provider.configured():
        print("  LIVE-VISION-SKIPPED: no AI provider configured (no stored key, no connected credential)")
    else:
        fs_live = visual_mod.extract_frames(MEDIA, segs3, DURATION)
        try:
            t0 = time.time()
            res = visual_mod.score_segments_visual(fs_live, segs3, provider=provider)
            dt = time.time() - t0
            if res["status"] == "ok" and res["scores"]:
                print(f"  LIVE-VISION-OK: scores={res['scores']} reasons={res['reasons']} "
                      f"frames_sent={res['frames_sent']} in {dt:.1f}s")
                check("live-vision-scores-returned", True)
                check("live-vision-scores-in-range",
                      all(0 <= v <= 100 for v in res["scores"].values()), str(res["scores"]))
            else:
                print(f"  LIVE-VISION-UNTESTED: status={res['status']} error={res['error']}")
        finally:
            visual_mod.cleanup_frame_set(fs_live)

    print(f"\n== multimodal-highlights: {passed} passed, {failed} failed ==")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
