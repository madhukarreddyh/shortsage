"""Admin-managed custom pages (policy pages and any other pages).

The admin adds, edits, hides and deletes pages from /handrika/pages;
public pages render at /<slug>. Content is markdown-ish plain text —
NEVER raw HTML: the frontend renderer escapes HTML first, so a stored
page can never inject markup or scripts.

Slugs that would collide with a built-in route are reserved and can
never be created. Pages are stored in backend/data/custom_pages.json
(atomic writes via tmp + os.replace); the file holds public content
only, so it is not a secret file.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field

# NOTE: Path("") is truthy, so `Path(os.environ.get("X", "")) or <fallback>`
# would silently resolve to the process CWD. Read the var as None-aware.
_pages_dir = os.environ.get("SHORTSAGE_PAGES_DATA_DIR")
DATA_DIR = Path(_pages_dir) if _pages_dir else Path(__file__).resolve().parent.parent / "data"
PAGES_FILE = DATA_DIR / "custom_pages.json"

SLUG_RE = re.compile(r"^[a-z0-9-]{1,60}$")
MAX_TITLE_LEN = 120
MAX_CONTENT_LEN = 50000

# Slugs that would collide with a built-in route (or the API) and can
# never be created as a custom page. Static Next.js routes win over the
# /[slug] dynamic route anyway, but the reservation keeps the admin
# from creating a page that could never be reached.
RESERVED_SLUGS = frozenset({
    "dashboard", "login", "register", "forgot-password", "verify-email",
    "handrika", "pricing", "privacy", "terms", "cookies", "refund",
    "copyright", "acceptable-use", "data-deletion", "features",
    "how-it-works", "faq", "contact", "maintenance", "api", "admin",
    "sitemap.xml", "robots.txt",
})


class CustomPageCreate(BaseModel):
    slug: str
    title: str
    content: str
    visible: bool = True


class CustomPageUpdate(BaseModel):
    title: str | None = None
    content: str | None = None
    visible: bool | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load() -> dict[str, dict]:
    try:
        data = json.loads(PAGES_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def _save(pages: dict[str, dict]) -> None:
    PAGES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PAGES_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(pages, indent=2), encoding="utf-8")
    os.replace(tmp, PAGES_FILE)


def _validate(slug: str, title: str, content: str) -> tuple[str, str, str]:
    slug = (slug or "").strip().lower()
    if not SLUG_RE.match(slug):
        raise ValueError("Slug must be 1-60 characters of lowercase letters, numbers and hyphens only.")
    if slug in RESERVED_SLUGS:
        raise ValueError(f"'{slug}' is a built-in page and cannot be used for a custom page.")
    title = (title or "").strip()
    if not title or len(title) > MAX_TITLE_LEN:
        raise ValueError(f"Title must be 1-{MAX_TITLE_LEN} characters.")
    if not isinstance(content, str) or not content.strip() or len(content) > MAX_CONTENT_LEN:
        raise ValueError(f"Content must be 1-{MAX_CONTENT_LEN} characters.")
    return slug, title, content


def list_pages() -> list[dict]:
    """Every page, including hidden ones (admin view), newest first."""
    pages = sorted(_load().values(), key=lambda p: p.get("created_at", ""), reverse=True)
    return [dict(p) for p in pages]


def list_public_pages() -> list[dict]:
    """Visible pages only: slug + title (footer / sitemap use)."""
    pages = [p for p in _load().values() if p.get("visible", True)]
    pages.sort(key=lambda p: p.get("title", "").lower())
    return [{"slug": p["slug"], "title": p["title"]} for p in pages]


def get_page(slug: str) -> dict | None:
    page = _load().get((slug or "").strip().lower())
    return dict(page) if page else None


def create_page(slug: str, title: str, content: str, visible: bool = True) -> dict:
    """Create a page. Raises FileExistsError on a duplicate slug."""
    slug, title, content = _validate(slug, title, content)
    pages = _load()
    if slug in pages:
        raise FileExistsError(f"A page with slug '{slug}' already exists.")
    now = _now()
    page = {
        "slug": slug,
        "title": title,
        "content": content,
        "visible": bool(visible),
        "created_at": now,
        "updated_at": now,
    }
    pages[slug] = page
    _save(pages)
    return dict(page)


def update_page(slug: str, title: str | None = None, content: str | None = None,
                visible: bool | None = None) -> dict:
    """Update a page. Raises KeyError on an unknown slug."""
    pages = _load()
    key = (slug or "").strip().lower()
    if key not in pages:
        raise KeyError(f"No page with slug '{slug}'.")
    page = pages[key]
    if title is not None:
        title = title.strip()
        if not title or len(title) > MAX_TITLE_LEN:
            raise ValueError(f"Title must be 1-{MAX_TITLE_LEN} characters.")
        page["title"] = title
    if content is not None:
        if not isinstance(content, str) or not content.strip() or len(content) > MAX_CONTENT_LEN:
            raise ValueError(f"Content must be 1-{MAX_CONTENT_LEN} characters.")
        page["content"] = content
    if visible is not None:
        page["visible"] = bool(visible)
    page["updated_at"] = _now()
    _save(pages)
    return dict(page)


def delete_page(slug: str) -> None:
    """Delete a page. Raises KeyError on an unknown slug."""
    pages = _load()
    key = (slug or "").strip().lower()
    if key not in pages:
        raise KeyError(f"No page with slug '{slug}'.")
    del pages[key]
    _save(pages)
