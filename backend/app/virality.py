"""Virality score for ShortSage highlights.

The AI is asked for three sub-scores per clip — hook, context and
engagement, each 0-100 — plus a short reason. The combined
``virality_score`` is calculated HERE, on the server, from the three
sub-scores with weights from the admin config (default 40/30/30) —
the AI's numbers are never trusted blindly: every sub-score is
clamped to 0-100, and a clip whose sub-scores are missing or unusable
gets no combined score (legacy single ``score`` values from older
providers / the local rule picker are carried through as the combined
score instead, so old clips still sort).

Weights live in the shared ``backend/data/admin_settings.json`` under
the "virality" section (the same file billing / auth_methods /
support use) — admins edit them from /handrika/ai
(PATCH /api/admin/virality/weights, audit-logged). They must be
non-negative numbers that sum to 100.

The score is an AI ESTIMATE — no text anywhere in the product may
claim it predicts views. The UI shows the label "AI estimate" and the
tooltip "This is an AI estimate and does not guarantee views."

Multimodal (Step 3a): a clip may also carry a ``visual_score``
(0-100, from the vision pass over extracted frames — see
``visual.py``). It is fused into the combined score with a SEPARATE
admin-configurable ``visual_weight`` (default 15, 0-50) stored in
the same "virality" settings section — deliberately NOT a fourth
entry in ``weights``: the text weights must keep summing to 100
(40/30/30 default) so existing behaviour is unchanged when no
visual signal exists. Fusion is a blend:
``(1 - w) * text_combined + w * visual`` with w = visual_weight/100.
A clip with no visual_score keeps exactly its text-only combined
score; a clip with no text score keeps no combined score at all.

Emotions (Opus-style features): a clip may also carry an
``emotion_score`` (0-100, from the audio-signal emotion pass —
see ``emotions.py``) with an ``emotion`` label (any of the 60
detected emotions — applause, cheering, laughter, crying,
whispering, shouting, excitement, joy, sadness, anger, fear,
surprise, disgust, calm, confusion, tension, pride, love,
boredom) and an ``emotion_reason`` in plain words. It is fused
the same way, with its own admin-configurable
``emotion_weight`` (default 15, 0-50), applied AFTER the visual
fusion — so a moment with a strong feeling in it lifts its
clip's score and surfaces first in the "Best first" sort. A clip
with no emotion underneath keeps exactly its pre-emotion score.
"""
import json
import os
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SETTINGS_PATH = (
    Path(os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"])
    if os.environ.get("SHORTSAGE_ADMIN_SETTINGS_FILE")
    else DATA_DIR / "admin_settings.json"
)

DEFAULT_WEIGHTS = {"hook": 40, "context": 30, "engagement": 30}
DEFAULT_VISUAL_WEIGHT = 15
MAX_VISUAL_WEIGHT = 50
DEFAULT_EMOTION_WEIGHT = 15
MAX_EMOTION_WEIGHT = 50


def _load_all() -> dict:
    if SETTINGS_PATH.exists():
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_all(data: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, SETTINGS_PATH)


def get_weights() -> dict:
    """The admin's virality weights merged over the 40/30/30 default."""
    section = _load_all().get("virality") or {}
    weights = dict(DEFAULT_WEIGHTS)
    raw = section.get("weights") if isinstance(section, dict) else None
    if isinstance(raw, dict):
        for key in weights:
            try:
                weights[key] = float(raw.get(key, weights[key]))
            except (TypeError, ValueError):
                pass
    return weights


def validate_weights(weights: dict) -> dict:
    """Validate a weights dict. Returns normalised {hook, context,
    engagement} floats, or raises ValueError (the endpoint answers
    422). Rules: all three present, each 0-100, and they sum to 100."""
    if not isinstance(weights, dict):
        raise ValueError("Weights must be an object with hook, context and engagement.")
    out = {}
    for key in ("hook", "context", "engagement"):
        if key not in weights:
            raise ValueError(f"Weights need a '{key}' value.")
        try:
            value = float(weights[key])
        except (TypeError, ValueError):
            raise ValueError(f"Weight '{key}' must be a number.") from None
        if value < 0 or value > 100:
            raise ValueError(f"Weight '{key}' must be between 0 and 100.")
        out[key] = value
    total = sum(out.values())
    if abs(total - 100.0) > 0.01:
        raise ValueError(f"Weights must add up to 100 (they add up to {total:g}).")
    return out


def set_weights(weights: dict) -> dict:
    """Store admin weights (validated). Returns the stored weights.
    Preserves the visual_weight entry (if any) in the same section."""
    valid = validate_weights(weights)
    data = _load_all()
    section = data.get("virality") if isinstance(data.get("virality"), dict) else {}
    section["weights"] = valid
    data["virality"] = section
    _save_all(data)
    return dict(valid)


def get_visual_weight() -> float:
    """The admin's visual fusion weight (0-50, default 15): the
    share of the combined virality score that comes from the
    visual sub-score when one exists. Invalid stored values fall
    back to the default — never crash scoring on a bad setting."""
    section = _load_all().get("virality") or {}
    raw = section.get("visual_weight") if isinstance(section, dict) else None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(DEFAULT_VISUAL_WEIGHT)
    if value < 0 or value > MAX_VISUAL_WEIGHT:
        return float(DEFAULT_VISUAL_WEIGHT)
    return value


def validate_visual_weight(value: object) -> float:
    """Validate a visual weight: a number 0-50. Raises ValueError
    (the endpoint answers 422)."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValueError("Visual weight must be a number.") from None
    if number < 0 or number > MAX_VISUAL_WEIGHT:
        raise ValueError(
            f"Visual weight must be between 0 and {MAX_VISUAL_WEIGHT}.")
    return number


def set_visual_weight(value: object) -> float:
    """Store the admin visual weight (validated). Preserves the
    text weights in the same section. Returns the stored weight."""
    valid = validate_visual_weight(value)
    data = _load_all()
    section = data.get("virality") if isinstance(data.get("virality"), dict) else {}
    section["visual_weight"] = valid
    data["virality"] = section
    _save_all(data)
    return valid


def get_emotion_weight() -> float:
    """The admin's emotion fusion weight (0-50, default 15): the
    share of the combined virality score that comes from the
    emotion sub-score when one exists. Invalid stored values fall
    back to the default — never crash scoring on a bad setting."""
    section = _load_all().get("virality") or {}
    raw = section.get("emotion_weight") if isinstance(section, dict) else None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(DEFAULT_EMOTION_WEIGHT)
    if value < 0 or value > MAX_EMOTION_WEIGHT:
        return float(DEFAULT_EMOTION_WEIGHT)
    return value


def validate_emotion_weight(value: object) -> float:
    """Validate an emotion weight: a number 0-50. Raises ValueError
    (the endpoint answers 422)."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValueError("Emotion weight must be a number.") from None
    if number < 0 or number > MAX_EMOTION_WEIGHT:
        raise ValueError(
            f"Emotion weight must be between 0 and {MAX_EMOTION_WEIGHT}.")
    return number


def set_emotion_weight(value: object) -> float:
    """Store the admin emotion weight (validated). Preserves the
    text weights in the same section. Returns the stored weight."""
    valid = validate_emotion_weight(value)
    data = _load_all()
    section = data.get("virality") if isinstance(data.get("virality"), dict) else {}
    section["emotion_weight"] = valid
    data["virality"] = section
    _save_all(data)
    return valid


def fuse_emotion_score(text_score: int | None, emotion_score: int | None,
                       emotion_weight: float | None = None) -> int | None:
    """Blend a combined score with an emotion sub-score — the same
    blend as ``fuse_visual_score`` with the emotion weight
    (default 15). Returns None when either side is missing."""
    if text_score is None or emotion_score is None:
        return None
    try:
        w = float(emotion_weight if emotion_weight is not None
                  else get_emotion_weight()) / 100.0
    except (TypeError, ValueError):
        w = DEFAULT_EMOTION_WEIGHT / 100.0
    w = max(0.0, min(0.5, w))
    total = (1.0 - w) * int(text_score) + w * int(emotion_score)
    return max(0, min(100, int(round(total))))


def fuse_visual_score(text_score: int | None, visual_score: int | None,
                      visual_weight: float | None = None) -> int | None:
    """Blend a text-only combined score with a visual sub-score.
    Returns None when either side is missing — a fused score from
    partial data would be misleading. Otherwise
    ``(1 - w) * text + w * visual`` with w = visual_weight / 100
    (default 15), rounded to the nearest whole number, 0-100."""
    if text_score is None or visual_score is None:
        return None
    try:
        w = float(visual_weight if visual_weight is not None
                  else get_visual_weight()) / 100.0
    except (TypeError, ValueError):
        w = DEFAULT_VISUAL_WEIGHT / 100.0
    w = max(0.0, min(0.5, w))
    total = (1.0 - w) * int(text_score) + w * int(visual_score)
    return max(0, min(100, int(round(total))))


def clean_subscore(raw: object) -> int | None:
    """Parse one sub-score into an int 0-100, or None when the AI
    did not give a usable one. Out-of-range values are clamped, not
    rejected — a 150 hook is a 100 hook, not a reason to drop the clip."""
    try:
        value = int(round(float(raw)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return max(0, min(100, value))


def compute_virality(hook: int | None, context: int | None,
                     engagement: int | None, weights: dict | None = None) -> int | None:
    """Combined virality score from the three sub-scores, weighted.
    Returns None when ANY sub-score is missing — a combined score
    from partial data would be misleading. Rounded to the nearest
    whole number, always 0-100."""
    if hook is None or context is None or engagement is None:
        return None
    w = weights or get_weights()
    try:
        total = (
            float(w.get("hook", 40)) * hook
            + float(w.get("context", 30)) * context
            + float(w.get("engagement", 30)) * engagement
        ) / 100.0
    except (TypeError, ValueError, AttributeError):
        total = (40 * hook + 30 * context + 30 * engagement) / 100.0
    return max(0, min(100, int(round(total))))


def score_breakdown(raw: dict, weights: dict | None = None) -> dict:
    """Score fields for one AI highlight dict: the three cleaned
    sub-scores, the server-computed combined ``virality_score``, and
    the legacy single ``score`` for backwards compatibility (kept
    when the AI gave one and no sub-scores, or when the local rule
    picker set it). When the raw dict also carries a ``visual_score``
    (vision pass — see visual.py), it is cleaned, kept, and fused
    into the combined score with the admin's visual weight; when
    absent, the output is exactly the text-only breakdown."""
    hook = clean_subscore(raw.get("hook_score"))
    context = clean_subscore(raw.get("context_score"))
    engagement = clean_subscore(raw.get("engagement_score"))
    combined = compute_virality(hook, context, engagement, weights)
    legacy = clean_subscore(raw.get("score"))
    if combined is None:
        combined = legacy
    out = {
        "hook_score": hook,
        "context_score": context,
        "engagement_score": engagement,
        "virality_score": combined,
        "score": combined,
        "score_reason": str(raw.get("score_reason") or "").strip()[:200],
    }
    visual = clean_subscore(raw.get("visual_score"))
    if visual is not None:
        out["visual_score"] = visual
        fused = fuse_visual_score(combined, visual)
        if fused is not None:
            out["virality_score"] = fused
            out["score"] = fused
    return out


def apply_visual_to_highlights(highlights: list[dict], segments: list[dict],
                               visual_scores: dict | None,
                               visual_reasons: dict | None = None,
                               visual_weight: float | None = None) -> list[dict]:
    """Fuse per-segment visual scores into picked highlights.

    ``visual_scores`` maps segment index -> visual sub-score 0-100
    (from ``visual.score_segments_visual``). Each clip gets the
    overlap-weighted average of the visual scores of the segments
    it covers, stored as ``visual_score``, and its combined
    ``virality_score`` / ``score`` is re-blended with
    ``fuse_visual_score`` (default visual weight 15). The clip's
    ``visual_reason`` comes from the highest-weight scored segment
    it covers. Clips with no scored segment underneath are returned
    unchanged; when ``visual_scores`` is empty or None the input
    list is returned untouched, so text-only runs keep exactly
    their old scores. Returns new dicts (never mutates the input).
    Pure function — no network, no state."""
    if not highlights or not visual_scores:
        return list(highlights)
    try:
        weight = float(visual_weight if visual_weight is not None
                       else get_visual_weight())
    except (TypeError, ValueError):
        weight = float(DEFAULT_VISUAL_WEIGHT)
    fused: list[dict] = []
    for clip in highlights:
        try:
            start = float(clip.get("start") or 0)
            end = float(clip.get("end") or 0)
        except (TypeError, ValueError):
            fused.append(dict(clip))
            continue
        weighted_sum = 0.0
        weight_total = 0.0
        best_reason = ""
        best_share = 0.0
        for idx, seg in enumerate(segments or []):
            score = visual_scores.get(idx)
            if score is None:
                continue
            try:
                score = int(score)
                s = float(seg.get("start") or 0)
                e = float(seg.get("end") or 0)
            except (TypeError, ValueError):
                continue
            share = max(0.0, min(end, e) - max(start, s))
            if share <= 0:
                continue
            weighted_sum += score * share
            weight_total += share
            if share > best_share and visual_reasons:
                reason = str(visual_reasons.get(idx) or "").strip()
                if reason:
                    best_reason = reason
                    best_share = share
        if weight_total <= 0:
            fused.append(dict(clip))
            continue
        visual = max(0, min(100, int(round(weighted_sum / weight_total))))
        new = dict(clip)
        new["visual_score"] = visual
        if best_reason:
            new["visual_reason"] = best_reason[:200]
        combined = clip.get("virality_score")
        if not isinstance(combined, (int, float)):
            combined = clip.get("score")
        if isinstance(combined, (int, float)):
            blended = fuse_visual_score(int(round(float(combined))), visual, weight)
            if blended is not None:
                new["virality_score"] = blended
                new["score"] = blended
        fused.append(new)
    return fused


def apply_emotions_to_highlights(highlights: list[dict], segments: list[dict],
                                 segment_emotions: dict | None,
                                 emotion_weight: float | None = None) -> list[dict]:
    """Fuse per-segment emotion signals into picked highlights —
    the same pattern as ``apply_visual_to_highlights``.

    ``segment_emotions`` maps segment index (int or str) ->
    {"emotion", "score" 0-100, "reason"} (from
    ``emotions.detect_emotion_moments``). Each clip gets the
    overlap-weighted average of the emotion scores of the segments
    it covers, stored as ``emotion_score``, plus the ``emotion``
    label and ``emotion_reason`` from the segment it overlaps most,
    and its combined ``virality_score`` / ``score`` is re-blended
    with ``fuse_emotion_score`` (default emotion weight 15). A
    moment with a strong feeling in it therefore lifts its clip's
    score so it surfaces first in the "Best first" sort. Clips
    with no emotion underneath are returned unchanged; when
    ``segment_emotions`` is empty or None the input list is
    returned untouched, so runs without emotion detection keep
    exactly their old scores. Returns new dicts (never mutates the
    input). Pure function — no network, no state."""
    if not highlights or not segment_emotions:
        return list(highlights)
    try:
        weight = float(emotion_weight if emotion_weight is not None
                       else get_emotion_weight())
    except (TypeError, ValueError):
        weight = float(DEFAULT_EMOTION_WEIGHT)
    # Normalise keys to int (analysis stores them as str).
    emotions: dict[int, dict] = {}
    for key, value in (segment_emotions or {}).items():
        if not isinstance(value, dict):
            continue
        try:
            emotions[int(key)] = value
        except (TypeError, ValueError):
            continue
    if not emotions:
        return list(highlights)
    fused: list[dict] = []
    for clip in highlights:
        try:
            start = float(clip.get("start") or 0)
            end = float(clip.get("end") or 0)
        except (TypeError, ValueError):
            fused.append(dict(clip))
            continue
        weighted_sum = 0.0
        weight_total = 0.0
        best_reason = ""
        best_emotion = ""
        best_share = 0.0
        for idx, seg in enumerate(segments or []):
            entry = emotions.get(idx)
            if entry is None:
                continue
            try:
                score = int(entry.get("score"))
                s = float(seg.get("start") or 0)
                e = float(seg.get("end") or 0)
            except (TypeError, ValueError):
                continue
            share = max(0.0, min(end, e) - max(start, s))
            if share <= 0:
                continue
            weighted_sum += score * share
            weight_total += share
            if share > best_share:
                reason = str(entry.get("reason") or "").strip()
                label = str(entry.get("emotion") or "").strip()
                if reason or label:
                    best_reason = reason
                    best_emotion = label
                    best_share = share
        if weight_total <= 0:
            fused.append(dict(clip))
            continue
        emotion_score = max(0, min(100, int(round(weighted_sum / weight_total))))
        new = dict(clip)
        new["emotion_score"] = emotion_score
        if best_emotion:
            new["emotion"] = best_emotion
        if best_reason:
            new["emotion_reason"] = best_reason[:200]
        combined = clip.get("virality_score")
        if not isinstance(combined, (int, float)):
            combined = clip.get("score")
        if isinstance(combined, (int, float)):
            blended = fuse_emotion_score(int(round(float(combined))), emotion_score, weight)
            if blended is not None:
                new["virality_score"] = blended
                new["score"] = blended
        fused.append(new)
    return fused
