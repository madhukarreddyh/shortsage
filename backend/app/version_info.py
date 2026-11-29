"""Single source of truth for the ShortSage version number.

The version lives in ONE place: the ``VERSION`` file at the repo
root (semantic versioning, e.g. ``0.6.0-phase6``). The backend reads
it here; the frontend reads the same file at build time
(``frontend/next.config.mjs``). There is no hardcoded version string
anywhere else in the app — ``main.py`` gets ``VERSION`` from
``get_version()``.

A release build also ships ``version.json`` (the release manifest)
next to ``VERSION``. ``get_manifest()`` reads it when present; a
plain dev checkout has no manifest, and callers must treat that
honestly (``manifest_present: false``) instead of inventing one.

Stdlib only — this module is imported at backend startup and by the
deploy scripts, so it must never import any app module.
"""

import json
import os
import re
from pathlib import Path

_FALLBACK_VERSION = "0.0.0-dev"

# Loose semver: MAJOR.MINOR.PATCH with an optional prerelease tag
# (e.g. 0.6.0-phase6, 1.0.0). Build metadata (+...) is also allowed.
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


def _version_file() -> Path | None:
    """Locate the VERSION file: explicit env override first, then
    walk up from this file (backend/app -> backend -> repo root)."""
    env = os.environ.get("SHORTSAGE_VERSION_FILE")
    if env:
        candidate = Path(env)
        if candidate.is_file():
            return candidate
        return None
    here = Path(__file__).resolve()
    for parent in (here.parent, *here.parents):
        candidate = parent / "VERSION"
        if candidate.is_file():
            return candidate
    return None


def _repo_root() -> Path | None:
    version_file = _version_file()
    return version_file.parent if version_file is not None else None


def get_version() -> str:
    """The version string from the VERSION file, or the honest
    ``0.0.0-dev`` fallback when no VERSION file exists."""
    version_file = _version_file()
    if version_file is None:
        return _FALLBACK_VERSION
    try:
        value = version_file.read_text(encoding="utf-8").strip()
    except OSError:
        return _FALLBACK_VERSION
    return value or _FALLBACK_VERSION


def is_valid_version(value: str) -> bool:
    """True when the string looks like a semantic version."""
    return bool(value and _VERSION_RE.match(value.strip()))


def get_manifest() -> dict | None:
    """The release manifest (``version.json``) for this checkout, or
    None when this is a plain dev checkout with no manifest."""
    root = _repo_root()
    if root is None:
        return None
    manifest_path = root / "version.json"
    if not manifest_path.is_file():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def version_summary() -> dict:
    """What GET /api/version reports about this build: version
    number, commit, build time and the manifest hash summary. A dev
    checkout reports ``manifest_present: false`` and nulls — never
    invented values."""
    manifest = get_manifest() or {}
    return {
        "version": get_version(),
        "commit": manifest.get("commit"),
        "build_time": manifest.get("build_time"),
        "deployed_by": manifest.get("deployed_by"),
        "file_count": manifest.get("file_count"),
        "files_sha256": manifest.get("files_sha256"),
        "manifest_present": bool(manifest),
    }
