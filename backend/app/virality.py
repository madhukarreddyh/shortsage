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
    """Store admin weights (validated). Returns the stored weights."""
    valid = validate_weights(weights)
    data = _load_all()
    data["virality"] = {"weights": valid}
    _save_all(data)
    return dict(valid)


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
    picker set it)."""
    hook = clean_subscore(raw.get("hook_score"))
    context = clean_subscore(raw.get("context_score"))
    engagement = clean_subscore(raw.get("engagement_score"))
    combined = compute_virality(hook, context, engagement, weights)
    legacy = clean_subscore(raw.get("score"))
    if combined is None:
        combined = legacy
    return {
        "hook_score": hook,
        "context_score": context,
        "engagement_score": engagement,
        "virality_score": combined,
        "score": combined,
        "score_reason": str(raw.get("score_reason") or "").strip()[:200],
    }
