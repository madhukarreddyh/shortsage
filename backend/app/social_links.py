"""Footer social links — the YouTube / Instagram / Twitter / Facebook
links shown in the site footer, set by the admin from /handrika/social.

These are the SHORTSAGE company's own public profile links (not a
user's connected accounts — those live in connections.py). An empty
string hides that icon from the footer. Values are plain public URLs,
never secrets.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_SOCIAL_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
LINKS_FILE = DATA_DIR / "social_links.json"

PROVIDERS = ("youtube", "instagram", "twitter", "facebook")
LABELS = {
    "youtube": "YouTube",
    "instagram": "Instagram",
    "twitter": "Twitter",
    "facebook": "Facebook",
}
MAX_URL_LEN = 500


def load_links() -> dict[str, str]:
    """{youtube, instagram, twitter, facebook} — "" when unset."""
    links = {p: "" for p in PROVIDERS}
    try:
        data = json.loads(LINKS_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return links
    if not isinstance(data, dict):
        return links
    for provider in PROVIDERS:
        value = data.get(provider, "")
        if isinstance(value, str):
            links[provider] = value.strip()[:MAX_URL_LEN]
    return links


def _check_url(provider: str, value: str) -> str:
    value = (value or "").strip()[:MAX_URL_LEN]
    if value and not (value.startswith("https://") or value.startswith("http://")):
        raise ValueError(f"{LABELS[provider]} link must start with https:// (or be left empty).")
    return value


def save_links(patch: dict) -> dict[str, str]:
    """Merge a partial update into the stored links and persist it."""
    links = load_links()
    for provider in PROVIDERS:
        if provider in patch and patch[provider] is not None:
            if not isinstance(patch[provider], str):
                raise ValueError(f"{LABELS[provider]} link must be text.")
            links[provider] = _check_url(provider, patch[provider])
    LINKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = LINKS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(links, indent=2))
    os.replace(tmp, LINKS_FILE)
    return links
