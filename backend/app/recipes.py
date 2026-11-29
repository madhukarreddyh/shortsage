"""One-tap preset recipes for ShortSage (spec: docs/recipes-spec.md).

A recipe is a shortcut for settings the user could already pick by
hand: the max clip length and the clean-up defaults (remove
silences, remove filler words, strength). Nothing else. A recipe
never sets the plan, the transcription quality, the transcription
language, the caption language, or the clip count — those stay the
user's own choices, and the plan-derived limits are enforced
server-side as before.

The recipes are server constants. ``apply_recipe`` validates every
value through the existing validators (``clip_duration`` and
``clip_clean``) and stores the slug + settings on the project
record via ``projects.attach_source``.
"""
from . import clip_clean as clip_clean_mod
from . import clip_duration as clip_duration_mod
from . import projects as projects_mod

RECIPES = [
    {
        "slug": "podcast",
        "name": "Podcast highlights",
        "description": "Long conversations, kept whole — one complete thought per clip.",
        "settings": {
            "max_clip_sec": 90,
            "remove_silence": True,
            "remove_fillers": True,
            "strength": "gentle",
        },
    },
    {
        "slug": "quick-tips",
        "name": "Quick tips",
        "description": "Short, punchy how-to moments, straight to the point.",
        "settings": {
            "max_clip_sec": 30,
            "remove_silence": True,
            "remove_fillers": True,
            "strength": "normal",
        },
    },
    {
        "slug": "story",
        "name": "Story moments",
        "description": "Talking-head stories, one complete moment each, with natural pauses kept.",
        "settings": {
            "max_clip_sec": 60,
            "remove_silence": True,
            "remove_fillers": False,
            "strength": "normal",
        },
    },
    {
        "slug": "viral",
        "name": "Viral shorts",
        "description": "The shortest, punchiest moments — tight cuts, no dead air.",
        "settings": {
            "max_clip_sec": 15,
            "remove_silence": True,
            "remove_fillers": True,
            "strength": "strong",
        },
    },
]


def list_recipes() -> list[dict]:
    """Public copies of the recipes, in fixed order. No internals."""
    return [
        {
            "slug": r["slug"],
            "name": r["name"],
            "description": r["description"],
            "settings": dict(r["settings"]),
        }
        for r in RECIPES
    ]


def get_recipe(slug: object) -> dict | None:
    """The recipe for this slug (case/space-insensitive), or None."""
    if not isinstance(slug, str):
        return None
    wanted = slug.strip().lower()
    for recipe in RECIPES:
        if recipe["slug"] == wanted:
            return recipe
    return None


def describe_settings(recipe: dict) -> list[str]:
    """Plain-words lines naming what this recipe sets, for the
    applied response and the page message. No numbers are invented:
    every line comes from the recipe's own settings."""
    settings = recipe["settings"]
    lines = [f"Clips up to {settings['max_clip_sec']} seconds"]
    if settings["remove_silence"]:
        lines.append("Silences removed")
    if settings["remove_fillers"]:
        lines.append("Filler words removed")
    else:
        lines.append("Filler words kept")
    lines.append(f"Clean-up: {settings['strength']}")
    return lines


def apply_recipe(project_id: str, slug: object) -> dict:
    """Apply a recipe to a project: validate the slug and every
    setting through the existing validators, store the slug +
    settings on the project, and return what changed. Raises
    ValueError with a plain message for an unknown slug or a
    missing project — the API maps those to 422 / 404."""
    recipe = get_recipe(slug)
    if recipe is None:
        raise ValueError(
            "Unknown recipe. Pick one from the recipe list "
            "(GET /api/recipes)."
        )
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError(f"Project not found: {project_id}.")
    settings = recipe["settings"]
    # Every value goes through the existing validators — a recipe
    # can never store a clip length or strength the server would
    # refuse anywhere else.
    max_clip_sec = clip_duration_mod.validate_max_clip_sec(settings["max_clip_sec"])
    clip_clean_mod._strength_settings(settings["strength"])
    projects_mod.attach_source(
        project_id,
        recipe=recipe["slug"],
        max_clip_sec=max_clip_sec,
        clean_remove_silence=bool(settings["remove_silence"]),
        clean_remove_fillers=bool(settings["remove_fillers"]),
        clean_strength=str(settings["strength"]),
    )
    applied = describe_settings(recipe)
    return {
        "project_id": project_id,
        "recipe": recipe["slug"],
        "name": recipe["name"],
        "applied": applied,
        "settings": dict(settings),
        "message": (
            f"{recipe['name']} applied: "
            + ", ".join(a.lower() for a in applied)
            + ". Change any of these below, or re-analyse to pick "
            "highlights at the new length."
        ),
    }
