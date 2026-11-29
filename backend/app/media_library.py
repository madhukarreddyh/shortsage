"""Media library: free music, sound effects and motion-graphics
overlays for rendered clips and whole videos.

See docs/media-library-spec.md. Everything comes from free sources
only: a built-in catalogue of real Pixabay audio files (verified
live 2026-11-26 — HEAD 200 + audio/mpeg, downloaded and measured
with ffprobe) and motion-graphics overlays generated on this server
with ffmpeg. Live Pixabay animation-video search runs when a
Pixabay API key is configured (the same key B-roll uses); the
Pixabay API has no audio endpoint, so there is no live music/SFX
search — the built-in catalogue is the whole music/SFX library,
and the API says so plainly.

Adding items only changes the clip/project library record.
Applying renders a NEW clip (per clip) or ONE master file (per
project); the original is never touched. Timing never changes —
music loops to the clip length, SFX sit at offsets, overlays sit
in time windows — so duration, resolution, burned-in captions
and SRT timings never change. Like a clean / enhance / auto-edit,
applying never re-transcribes and never charges processing minutes
(the minutes were charged once, at analyze); a render-safety claim
is taken first (see main.py).

Audio mixing is sample-exact in numpy on decoded PCM: this VM's
ffmpeg 8.1.2 has a 2x timebase bug on adelay/afade time parameters
(AGENTS.md), so fades and placement never use ffmpeg delay/fade
filters. Music sits at volume 0.2 under the speech by default,
SFX at 0.8. If the mix would clip, one linear gain scales the
whole mix to peak 0.99 — no compression, the voice stays natural.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
import wave
from pathlib import Path

import numpy as np

from . import broll as broll_mod
from . import projects as projects_mod
from . import render as render_mod
from .queue import enqueue
from . import progress as progress_mod

# --- tuning ---------------------------------------------------------------

MUSIC_DEFAULT_VOLUME = 0.2
MUSIC_MIN_VOLUME = 0.05
MUSIC_MAX_VOLUME = 0.5
SFX_DEFAULT_VOLUME = 0.8
SFX_MIN_VOLUME = 0.1
SFX_MAX_VOLUME = 1.0
FADE_SEC = 0.5          # music fade in/out at the clip edges
SFX_FADE_SEC = 0.05     # tiny fade on each SFX so it never clicks
MIX_SR = 48000
MIX_CHANNELS = 2
PEAK_CEILING = 0.99
DURATION_TOLERANCE_SEC = 0.75  # same as clean / enhance
BAND_SHARE = 0.12       # lower-third / top-banner height share
SEARCH_CACHE_TTL_SEC = 86400  # 24 h, same as B-roll (Pixabay terms)

PIXABAY_LICENCE = (
    "Free for commercial use, including modification, with no "
    "attribution required (Pixabay Content License). Do not sell or "
    "redistribute the file unaltered, do not put it on another stock "
    "platform, do not use it as a trademark, and do not show an "
    "identifiable person in a bad light or imply endorsement.")
GENERATED_LICENCE = "Made by ShortSage — free to use in your videos."
PIXABAY_MUSIC_PAGE = "https://pixabay.com/music/"
PIXABAY_SFX_PAGE = "https://pixabay.com/sound-effects/"
PIXABAY_VIDEO_PAGE = "https://pixabay.com/videos/"

# --- built-in catalogue (verified 2026-11-26, see the spec) --------------

_CDN = "https://cdn.pixabay.com/audio/"


def _audio_item(item_id, title, description, tags, duration_sec, path, page_url):
    return {
        "id": item_id,
        "kind": "music" if item_id.startswith("music-") else "sfx",
        "title": title,
        "description": description,
        "tags": tags,
        "duration_sec": duration_sec,
        "preview_url": _CDN + path,
        "download_url": _CDN + path,
        "page_url": page_url,
        "author": "Pixabay",
        "source": "Pixabay",
        "licence": PIXABAY_LICENCE,
        "credit": ("Music from Pixabay" if item_id.startswith("music-")
                   else "Sound from Pixabay"),
    }


BUILTIN_CATALOGUE = [
    _audio_item("music-slideshow", "Slideshow soundtrack",
                "Background music — used as the soundtrack in public slideshow tutorials.",
                ["background", "slideshow", "music"], 104.0,
                "2022/03/23/audio_07b2a04be3.mp3", PIXABAY_MUSIC_PAGE),
    _audio_item("music-page", "Background music",
                "Background music — used as page music in a public demo.",
                ["background", "music"], 100.0,
                "2023/05/21/audio_310c30ff46.mp3", PIXABAY_MUSIC_PAGE),
    _audio_item("music-sting", "Short music sting",
                "A short music sting — used as the soundtrack in a marketing video.",
                ["sting", "short", "music"], 14.9,
                "2022/02/21/audio_4e7e25d719.mp3", PIXABAY_MUSIC_PAGE),
    _audio_item("music-loop", "Music loop",
                "A short music loop — used in an audio-visualizer demo.",
                ["loop", "music"], 18.3,
                "2024/09/29/audio_5c67567261.mp3", PIXABAY_MUSIC_PAGE),
    _audio_item("music-game", "Game background music",
                "Background music — used in a public rocket-landing game.",
                ["background", "game", "music"], 42.5,
                "2022/03/09/audio_d5b8225d33.mp3", PIXABAY_MUSIC_PAGE),
    _audio_item("sfx-applause", "Applause",
                "Crowd applause — a short burst of clapping.",
                ["applause", "crowd", "cheer"], 3.3,
                "2023/10/18/audio_29c8b4314c.mp3", PIXABAY_SFX_PAGE),
    _audio_item("sfx-explosion", "Explosion",
                "An explosion sound.",
                ["explosion", "boom", "impact"], 6.6,
                "2024/02/08/audio_b7f03fb030.mp3", PIXABAY_SFX_PAGE),
    _audio_item("sfx-rocket", "Rocket",
                "A rocket sound — a long loop.",
                ["rocket", "space", "launch"], 26.6,
                "2024/10/22/audio_4ea8695cbf.mp3", PIXABAY_SFX_PAGE),
    _audio_item("sfx-beep", "Timer beep",
                "A short beep — used as a timer sound.",
                ["beep", "timer", "alert"], 3.0,
                "2024/07/11/audio_7e5021ff67.mp3", PIXABAY_SFX_PAGE),
    _audio_item("sfx-landing", "Landing clunk",
                "A short mechanical clunk — used for landing legs.",
                ["landing", "clunk", "mechanical"], 2.7,
                "2021/08/09/audio_a823b87433.mp3", PIXABAY_SFX_PAGE),
]

OVERLAY_STYLES = {
    "lower-third": {
        "id": "gfx-lower-third", "kind": "motion", "title": "Lower third",
        "description": "A dark band across the bottom of the frame that fades in and out.",
        "tags": ["lower third", "banner", "band"],
        "duration_sec": None, "preview_url": None, "download_url": None,
        "page_url": None, "author": "ShortSage", "source": "ShortSage",
        "licence": GENERATED_LICENCE, "credit": "Made by ShortSage",
        "style": "lower-third", "position": "bottom",
    },
    "top-banner": {
        "id": "gfx-top-banner", "kind": "motion", "title": "Top banner",
        "description": "A dark band across the top of the frame that fades in and out.",
        "tags": ["top", "banner", "band"],
        "duration_sec": None, "preview_url": None, "download_url": None,
        "page_url": None, "author": "ShortSage", "source": "ShortSage",
        "licence": GENERATED_LICENCE, "credit": "Made by ShortSage",
        "style": "top-banner", "position": "top",
    },
    "light-sweep": {
        "id": "gfx-light-sweep", "kind": "motion", "title": "Light sweep",
        "description": "A soft band of light that moves across the frame.",
        "tags": ["light", "sweep", "glow"],
        "duration_sec": None, "preview_url": None, "download_url": None,
        "page_url": None, "author": "ShortSage", "source": "ShortSage",
        "licence": GENERATED_LICENCE, "credit": "Made by ShortSage",
        "style": "light-sweep", "position": "full",
    },
    # Opus-style features (2026-11-26): six more built-in overlays,
    # same pattern as the three above — ffmpeg lavfi, "Made by
    # ShortSage". Positions follow the apply step: "top"/"bottom"
    # overlays are built as a band (BAND_SHARE of the height) and
    # placed at the frame edge; "full" overlays cover the frame.
    "corner-frame": {
        "id": "gfx-corner-frame", "kind": "motion", "title": "Corner frame",
        "description": "A thin light frame around the edges of the picture.",
        "tags": ["frame", "border", "edges"],
        "duration_sec": None, "preview_url": None, "download_url": None,
        "page_url": None, "author": "ShortSage", "source": "ShortSage",
        "licence": GENERATED_LICENCE, "credit": "Made by ShortSage",
        "style": "corner-frame", "position": "full",
    },
    "soft-edges": {
        "id": "gfx-soft-edges", "kind": "motion", "title": "Soft edges",
        "description": "The corners darken gently, so the middle of the picture stands out.",
        "tags": ["vignette", "edges", "darken"],
        "duration_sec": None, "preview_url": None, "download_url": None,
        "page_url": None, "author": "ShortSage", "source": "ShortSage",
        "licence": GENERATED_LICENCE, "credit": "Made by ShortSage",
        "style": "soft-edges", "position": "full",
    },
    "top-accent": {
        "id": "gfx-top-accent", "kind": "motion", "title": "Top accent line",
        "description": "A warm line across the top of the frame.",
        "tags": ["top", "line", "accent"],
        "duration_sec": None, "preview_url": None, "download_url": None,
        "page_url": None, "author": "ShortSage", "source": "ShortSage",
        "licence": GENERATED_LICENCE, "credit": "Made by ShortSage",
        "style": "top-accent", "position": "top",
    },
    "bottom-shade": {
        "id": "gfx-bottom-shade", "kind": "motion", "title": "Bottom shade",
        "description": "A soft shade at the bottom of the frame — captions stay easy to read.",
        "tags": ["bottom", "shade", "gradient"],
        "duration_sec": None, "preview_url": None, "download_url": None,
        "page_url": None, "author": "ShortSage", "source": "ShortSage",
        "licence": GENERATED_LICENCE, "credit": "Made by ShortSage",
        "style": "bottom-shade", "position": "bottom",
    },
    "side-bars": {
        "id": "gfx-side-bars", "kind": "motion", "title": "Side bars",
        "description": "Dark bars on the left and right edges of the frame.",
        "tags": ["sides", "bars", "frame"],
        "duration_sec": None, "preview_url": None, "download_url": None,
        "page_url": None, "author": "ShortSage", "source": "ShortSage",
        "licence": GENERATED_LICENCE, "credit": "Made by ShortSage",
        "style": "side-bars", "position": "full",
    },
    "moving-line": {
        "id": "gfx-moving-line", "kind": "motion", "title": "Moving line",
        "description": "A soft line of light that sweeps down the frame.",
        "tags": ["line", "sweep", "light"],
        "duration_sec": None, "preview_url": None, "download_url": None,
        "page_url": None, "author": "ShortSage", "source": "ShortSage",
        "licence": GENERATED_LICENCE, "credit": "Made by ShortSage",
        "style": "moving-line", "position": "full",
    },
}

# --- data dir / store -------------------------------------------------------

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_MEDIA_LIBRARY_DATA_DIR")
_DATA_DIR_FALLBACK = os.environ.get("SHORTSAGE_DATA_DIR")
DATA_DIR = (Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else
            Path(_DATA_DIR_FALLBACK) if _DATA_DIR_FALLBACK else
            Path(__file__).resolve().parent.parent / "data")
STORE_PATH = DATA_DIR / "media_library.json"
CACHE_DIR = DATA_DIR / "library_cache"
GENERATED_DIR = CACHE_DIR / "generated"
_LOCK = threading.RLock()

_CATALOGUE_FILE_ENV = "SHORTSAGE_MEDIA_LIBRARY_CATALOGUE_FILE"


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _load_store() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("clips", {})
                data.setdefault("projects", {})
                data.setdefault("search_cache", {})
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {"clips": {}, "projects": {}, "search_cache": {}}


def _save_store(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2, ensure_ascii=False)
    os.replace(tmp, STORE_PATH)


# --- catalogue --------------------------------------------------------------

def _catalogue_override() -> list[dict] | None:
    """Test seam: a JSON file of catalogue items (local fake-server
    URLs) replaces the built-in catalogue when the env var is set.
    Invalid files are ignored — the built-in catalogue is used."""
    path = os.environ.get(_CATALOGUE_FILE_ENV)
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list) and all(isinstance(i, dict) and i.get("id") and i.get("kind") for i in data):
            return data
    except (OSError, ValueError):
        pass
    return None


def list_catalogue() -> list[dict]:
    """All library items: built-in audio + generated overlays.
    Each item carries its source, licence and credit line."""
    override = _catalogue_override()
    audio = override if override is not None else [dict(i) for i in BUILTIN_CATALOGUE]
    overlays = [dict(v) for v in OVERLAY_STYLES.values()]
    return audio + overlays


# Live Pixabay motion results from searches in this server process,
# keyed by item id — so the preview/download endpoint can resolve
# them later. In-memory only; a server restart clears it and the
# user searches again.
_LIVE_CACHE: dict[str, dict] = {}


def find_catalogue_item(item_id: str) -> dict | None:
    for item in list_catalogue():
        if str(item.get("id") or "") == str(item_id or ""):
            return dict(item)
    return None


def search_catalogue(query: str = "", kind: str = "", licence: str = "",
                     live_motion: bool = False) -> list[dict]:
    """Search the built-in catalogue (music, SFX, built-in motion
    graphics) by words in the title, description, mood, tags or
    style, optionally filtered by kind (music / sfx / motion) or
    licence (substring match — the Pixabay licence is a long text).
    ``live_motion=True`` also asks Pixabay for matching animation
    videos (only when a key is configured). Results are the public
    shape only — never a local path. Live results are cached in
    memory so the preview/download endpoint can resolve them later
    in the same server process."""
    q = (query or "").strip().lower()
    words = [w for w in re.split(r"\s+", q) if w]
    k = (kind or "").strip().lower()
    lic = (licence or "").strip().lower()
    out: list[dict] = []
    for item in list_catalogue():
        if k and str(item.get("kind") or "").lower() != k:
            continue
        if lic and lic not in str(item.get("licence") or "").lower():
            continue
        if words:
            hay = " ".join([str(item.get("title") or ""),
                            str(item.get("description") or ""),
                            str(item.get("mood") or ""),
                            str(item.get("style") or ""),
                            " ".join(str(t) for t in (item.get("tags") or []))]).lower()
            if not all(w in hay for w in words):
                continue
        out.append(public_item(item))
    if live_motion and (not k or k == "motion") and not lic:
        for item in _live_motion_search(query or ""):
            if item not in out:
                out.append(item)
                _LIVE_CACHE[item["id"]] = item
    return out


def find_live_item(item_id: str) -> dict | None:
    """A live Pixabay motion item from an earlier search in this
    server process, or None."""
    if not item_id:
        return None
    return _LIVE_CACHE.get(str(item_id))


def _live_motion_search(query: str, per_page: int = 3) -> list[dict]:
    """Pixabay animation search as public library items. Returns []
    when no key is configured (the built-in overlays are the whole
    motion library then) or the search fails — never raises."""
    try:
        options, _from_cache = search_motion_live(query, per_page=per_page)
    except ValueError:
        return []
    return [public_item(live_motion_item(o)) for o in options]


def provider_status() -> dict:
    """Whether live Pixabay animation search is available, and the
    licence notes. The key itself is never included."""
    return {
        "pixabay_configured": bool(broll_mod.get_pixabay_api_key()),
        "pixabay_licence": PIXABAY_LICENCE,
        "audio_note": ("Music and sound effects are not available through "
                       "the Pixabay API — the built-in library is the whole "
                       "music and sound-effects catalogue."),
        "motion_note": ("Stock animation search needs a Pixabay API key "
                        "(free from pixabay.com/api/docs). Without one, the "
                        "nine built-in overlays are the whole motion library."),
    }


# --- live Pixabay animation search (key required) ---------------------------

def _search_pixabay_animation(keyword: str, per_page: int, api_key: str) -> list[dict]:
    """Pixabay videos API with video_type=animation. Same endpoint
    shape as B-roll's film search, only the type differs."""
    base = broll_mod._pixabay_base()
    params = {"key": api_key, "q": keyword, "per_page": 10,
              "video_type": "animation", "safesearch": "true", "order": "popular"}
    try:
        with broll_mod._http_client_for(base) as client:
            resp = client.get(base, params=params)
    except Exception as e:  # noqa: BLE001 — network failure is a plain error
        raise ValueError(f"Pixabay search failed: {e}") from e
    if resp.status_code == 400:
        raise ValueError("Pixabay search failed: the search was rejected (HTTP 400) — check the keyword.")
    if resp.status_code in (401, 403):
        raise ValueError("Pixabay search failed: the Pixabay API key was rejected — ask an admin to check it.")
    if resp.status_code == 429:
        raise ValueError("Pixabay search failed: Pixabay's rate limit was hit — try again in a little while.")
    if resp.status_code >= 400:
        raise ValueError(f"Pixabay search failed (HTTP {resp.status_code}).")
    try:
        data = resp.json()
    except ValueError:
        raise ValueError("Pixabay search failed: the reply could not be read.") from None
    hits: list[dict] = []
    for hit in (data.get("hits") or []) if isinstance(data, dict) else []:
        if not isinstance(hit, dict):
            continue
        videos = hit.get("videos") or {}
        if not isinstance(videos, dict):
            continue
        best = None
        for size_name in ("large", "medium", "small", "tiny"):
            rend = videos.get(size_name)
            if isinstance(rend, dict) and str(rend.get("url") or "").startswith("http"):
                best = rend
                break
        if best is None:
            continue
        small = videos.get("small") or best
        hits.append({
            "provider": "pixabay",
            "stock_id": str(hit.get("id") or ""),
            "preview_url": str((small or {}).get("url") or best.get("url") or ""),
            "download_url": str(best.get("url") or ""),
            "page_url": str(hit.get("pageURL") or ""),
            "author": str(hit.get("user") or "Unknown"),
            "width": int(best.get("width") or 0),
            "height": int(best.get("height") or 0),
            "duration_sec": float(hit.get("duration") or 0),
        })
    return broll_mod._pick_options(hits, per_page)


def search_motion_live(keyword: str, per_page: int = 3) -> tuple[list[dict], bool]:
    """(live motion items, from_cache). Raises ValueError when no
    Pixabay key is configured or the search fails. Results are
    cached 24 h per keyword, like B-roll (Pixabay's terms)."""
    keyword = (keyword or "").strip()
    if not keyword:
        return [], False
    api_key = broll_mod.get_pixabay_api_key()
    if not api_key:
        raise ValueError(
            "Stock animation search needs a Pixabay API key — ask an admin "
            "to add one (free from pixabay.com/api/docs). The three built-in "
            "overlays are available without a key.")
    store = _load_store()
    cache = store.get("search_cache") or {}
    entry = cache.get("motion:" + keyword.lower())
    now = time.time()
    if isinstance(entry, dict):
        try:
            searched_at = float(entry.get("searched_at") or 0)
        except (TypeError, ValueError):
            searched_at = 0
        if now - searched_at < SEARCH_CACHE_TTL_SEC and isinstance(entry.get("options"), list):
            return [dict(o) for o in entry["options"]][:per_page], True
    options = _search_pixabay_animation(keyword, per_page, api_key)
    cache["motion:" + keyword.lower()] = {"searched_at": now, "options": [dict(o) for o in options]}
    store["search_cache"] = cache
    _save_store(store)
    return options, False


def live_motion_item(option: dict) -> dict:
    """A Pixabay animation hit as a library item (kind motion)."""
    return {
        "id": f"pixabay-{option.get('provider') or 'pixabay'}-{option.get('stock_id') or 'unknown'}",
        "kind": "motion",
        "title": f"Animation video {option.get('stock_id') or ''}".strip(),
        "description": "Stock animation video from Pixabay — overlay it on your clip.",
        "tags": ["animation", "stock"],
        "duration_sec": float(option.get("duration_sec") or 0) or None,
        "preview_url": str(option.get("preview_url") or ""),
        "download_url": str(option.get("download_url") or ""),
        "page_url": str(option.get("page_url") or ""),
        "author": str(option.get("author") or "Unknown"),
        "source": "Pixabay",
        "licence": PIXABAY_LICENCE,
        "credit": f"Video by {str(option.get('author') or 'Unknown')} on Pixabay",
        "style": "stock",
        "position": "bottom",
        "_stock_option": dict(option),
    }


def public_item(item: dict) -> dict:
    """The item as the API returns it — never leaks internal fields
    (the stored stock option is internal)."""
    return {k: v for k, v in (item or {}).items() if not k.startswith("_")}


# --- downloads (server-side, cached, ffprobe-verified) ----------------------

def _ffprobe_ok(path: str, want: str) -> bool:
    """True when ffprobe sees a stream of the wanted type."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", path],
            capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return False
        data = json.loads(r.stdout or "{}")
        return any(s.get("codec_type") == want for s in data.get("streams", []))
    except (subprocess.SubprocessError, OSError, ValueError):
        return False


def _audio_cache_path(item: dict) -> Path:
    item_id = re.sub(r"[^A-Za-z0-9_-]+", "_", str(item.get("id") or "unknown")) or "unknown"
    return CACHE_DIR / f"{item_id}.mp3"


def download_item(item: dict) -> str:
    """Download a library item server-side into the cache dir and
    return its local path. A cached, ffprobe-valid file is reused.
    Stock animation videos reuse B-roll's download cache.
    Raises ValueError when the download fails or the file is not
    the media it claims to be."""
    if not isinstance(item, dict):
        raise ValueError("No library item was given to download.")
    if (item.get("kind") or "") == "motion" and item.get("_stock_option"):
        return broll_mod.download_stock(item["_stock_option"])
    url = str(item.get("download_url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("This library item has no download link — it may be a built-in overlay, which needs no download.")
    want = "audio" if (item.get("kind") or "") in ("music", "sfx") else "video"
    path = _audio_cache_path(item)
    if path.exists() and path.stat().st_size > 0 and _ffprobe_ok(str(path), want):
        return str(path)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        with broll_mod._http_client_for(url, timeout_s=180.0) as client:
            with client.stream("GET", url, follow_redirects=True) as resp:
                if resp.status_code >= 400:
                    raise ValueError(f"Library download failed (HTTP {resp.status_code}).")
                with open(tmp, "wb") as f:
                    for chunk in resp.iter_bytes(1024 * 64):
                        f.write(chunk)
    except ValueError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    except Exception as e:  # noqa: BLE001 — network failure is a plain error
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ValueError(f"Library download failed: {e}") from e
    if not tmp.exists() or tmp.stat().st_size <= 0 or not _ffprobe_ok(str(tmp), want):
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ValueError("The downloaded library file is not a real media file.")
    os.replace(tmp, path)
    return str(path)


def media_duration(path: str) -> float:
    """Duration in seconds of a media file, via ffprobe."""
    facts = render_mod._ffprobe(str(path))
    duration = float(facts.get("format", {}).get("duration") or 0)
    if duration <= 0:
        raise ValueError("Could not read this media file — it may be damaged.")
    return duration


# --- generated overlays (ffmpeg lavfi, cached) ------------------------------

def _overlay_cache_path(style: str, width: int, height: int, duration_sec: float) -> Path:
    safe = re.sub(r"[^a-z0-9]+", "", style.lower()) or "overlay"
    # .mov, not .mp4: the overlay MUST carry an alpha channel, and
    # libx264 (MP4) cannot encode alpha — it silently converts
    # yuva420p to yuv420p, so every overlay composited as a solid
    # opaque rectangle (a solid black band instead of a 55% band —
    # found by the Opus Step 4 pixel check 2026-11-26). PNG in MOV
    # keeps the alpha, encodes fast for flat graphics, and ffmpeg
    # reads it fine as an overlay input.
    return GENERATED_DIR / f"{safe}_{width}x{height}_{duration_sec:.2f}s.mov"


def build_overlay_video(style: str, width: int, height: int, duration_sec: float) -> str:
    """Build (or reuse the cached) overlay video for a generated
    style. Returns the local path. The video carries an alpha
    channel (PNG in MOV, rgba) so it composites as a graphic, not a
    solid rectangle — MP4/libx264 cannot hold alpha and silently
    drops it. Raises ValueError on a bad style or a failed build."""
    if style not in ("lower-third", "top-banner", "light-sweep",
                     "corner-frame", "soft-edges", "top-accent",
                     "bottom-shade", "side-bars", "moving-line"):
        raise ValueError(f"Unknown overlay style: {style}.")
    if width <= 0 or height <= 0 or duration_sec <= 0:
        raise ValueError("Overlay needs a real size and duration.")
    path = _overlay_cache_path(style, width, height, duration_sec)
    if path.exists() and path.stat().st_size > 0 and _ffprobe_ok(str(path), "video"):
        return str(path)
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    fade_in = "fade=t=in:st=0:d=0.5:alpha=1"
    fade_out = f"fade=t=out:st={max(0.0, duration_sec - 0.5):.3f}:d=0.5:alpha=1"
    if style == "light-sweep":
        band_w = max(2, int(width * 0.15))
        lavfi = (f"color=c=white@0.12:s={band_w}x{height}:d={duration_sec:.3f}:r=25,"
                 f"format=yuva420p")
    elif style in ("lower-third", "top-banner"):
        band_h = max(2, int(height * BAND_SHARE))
        lavfi = (f"color=c=black@0.55:s={width}x{band_h}:d={duration_sec:.3f}:r=25,"
                 f"format=yuva420p,fade=t=in:st=0:d=0.5:alpha=1,"
                 f"fade=t=out:st={max(0.0, duration_sec - 0.5):.3f}:d=0.5:alpha=1")
    elif style == "corner-frame":
        # A thin light border. Built with geq, not drawbox: drawbox
        # writes RGB but leaves the alpha plane untouched, so a
        # border drawn on a transparent base stays transparent.
        # The ring is 5 px thick, 10 px in from the frame edge.
        ring = ("(between(X,10,14)+between(X,W-15,W-11))*between(Y,10,H-11)"
                "+(between(Y,10,14)+between(Y,H-15,H-11))*between(X,10,W-11)")
        lavfi = (f"nullsrc=s={width}x{height}:d={duration_sec:.3f}:r=25,"
                 f"format=rgba,"
                 f"geq=r='255':g='255':b='255':a='if({ring},217,0)',"
                 f"{fade_in},{fade_out}")
    elif style == "soft-edges":
        # Darkening that grows from the middle toward the edges
        # (alpha 0 at the centre, 0.45 at the frame edge).
        lavfi = (f"nullsrc=s={width}x{height}:d={duration_sec:.3f}:r=25,"
                 f"format=yuva420p,"
                 f"geq=lum='0':cb='128':cr='128':"
                 f"a='255*0.45*pow(2*max(abs(X/W-0.5),abs(Y/H-0.5)),2)',"
                 f"{fade_in},{fade_out}")
    elif style == "top-accent":
        # A warm line across the top of the band (built as a band,
        # like lower-third/top-banner — the apply step places it).
        # geq, not drawbox (drawbox leaves alpha untouched).
        band_h = max(2, int(height * BAND_SHARE))
        line_h = max(3, band_h // 5)
        lavfi = (f"nullsrc=s={width}x{band_h}:d={duration_sec:.3f}:r=25,"
                 f"format=rgba,"
                 f"geq=r='232':g='145':b='45':a='if(lt(Y,{line_h}),242,0)',"
                 f"{fade_in},{fade_out}")
    elif style == "bottom-shade":
        # A shade that grows from transparent at the top of the band
        # to dark at the bottom (built as a band, placed at the
        # frame's bottom edge by the apply step).
        band_h = max(2, int(height * BAND_SHARE))
        lavfi = (f"nullsrc=s={width}x{band_h}:d={duration_sec:.3f}:r=25,"
                 f"format=yuva420p,"
                 f"geq=lum='0':cb='128':cr='128':a='255*0.65*(Y/H)',"
                 f"{fade_in},{fade_out}")
    elif style == "side-bars":
        # Dark bars on the left and right edges (geq, not drawbox —
        # drawbox leaves alpha untouched).
        bar_w = max(4, int(width * 0.06))
        lavfi = (f"nullsrc=s={width}x{height}:d={duration_sec:.3f}:r=25,"
                 f"format=rgba,"
                 f"geq=r='0':g='0':b='0':"
                 f"a='if(lt(X,{bar_w})+gt(X,W-{bar_w + 1}),128,0)',"
                 f"{fade_in},{fade_out}")
    elif style == "moving-line":
        # A soft line of light that sweeps from the top of the frame
        # to the bottom over the overlay's duration. geq, not
        # drawbox (drawbox leaves alpha untouched); the line's top
        # edge follows the frame time T.
        lavfi = (f"nullsrc=s={width}x{height}:d={duration_sec:.3f}:r=25,"
                 f"format=rgba,"
                 f"geq=r='255':g='255':b='255':"
                 f"a='if(between(Y,(H-10)*T/{duration_sec:.3f},"
                 f"(H-10)*T/{duration_sec:.3f}+9),102,0)',"
                 f"{fade_in},{fade_out}")
    tmp = path.with_suffix(".tmp.mov")
    cmd = ["ffmpeg", "-hide_banner", "-y", "-f", "lavfi", "-i", lavfi,
           "-frames:v", str(max(1, int(duration_sec * 25))),
           "-c:v", "png", "-pix_fmt", "rgba", "-r", "25", str(tmp)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired as e:
        raise ValueError("Overlay build timed out.") from e
    if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size <= 0:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ValueError("Could not build this overlay — the video filter failed.")
    os.replace(tmp, path)
    return str(path)


# --- audio mix (numpy, sample-exact) ----------------------------------------

def _decode_pcm(path: str, sr: int = MIX_SR, channels: int = MIX_CHANNELS) -> np.ndarray:
    """Decode any audio file to float64 PCM, shape (samples, channels).
    Decodes to the file's NATIVE channel count first, then duplicates
    a mono track to stereo in numpy — ffmpeg's own mono-to-stereo
    upmix scales by 1/sqrt(2) (power-preserving), which would make a
    mono clip ~3 dB quieter after a library apply."""
    fd, wav_path = tempfile.mkstemp(prefix="shortsage-lib-mix-", suffix=".wav")
    os.close(fd)
    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-y", "-v", "error", "-i", str(path),
             "-vn", "-ar", str(sr), "-sample_fmt", "s16",
             wav_path],
            capture_output=True, text=True, timeout=300)
        if proc.returncode != 0 or not os.path.exists(wav_path) or os.path.getsize(wav_path) == 0:
            raise ValueError(f"Could not read the audio in {os.path.basename(str(path))} — it may be damaged.")
        with wave.open(wav_path, "rb") as w:
            n = w.getnframes()
            ch = w.getnchannels()
            pcm = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float64) / 32768.0
        if pcm.size == 0:
            raise ValueError("That audio file is empty.")
        pcm = pcm.reshape(-1, ch)
        if ch == 1:
            pcm = np.repeat(pcm, channels, axis=1)
        elif ch > channels:
            pcm = pcm[:, :channels]
        return pcm
    finally:
        try:
            os.remove(wav_path)
        except OSError:
            pass


def _write_pcm_wav(path: str, pcm: np.ndarray, sr: int = MIX_SR) -> None:
    clipped = np.clip(pcm, -1.0, 1.0)
    data = (clipped * 32767.0).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(data.shape[1])
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(data.tobytes())


def _fade(pcm: np.ndarray, fade_sec: float, sr: int = MIX_SR) -> np.ndarray:
    """Linear fade in and out, sample-exact."""
    n = len(pcm)
    if n == 0:
        return pcm
    k = max(1, int(fade_sec * sr))
    k = min(k, n // 2 if n >= 2 else n)
    out = pcm.copy()
    ramp = np.linspace(0.0, 1.0, k, endpoint=False).reshape(-1, 1)
    out[:k] *= ramp
    out[n - k:] *= ramp[::-1]
    return out


def mix_audio(clip_path: str, duration_sec: float, music: dict | None,
              sfx: list[dict], out_wav: str) -> dict:
    """Mix music + SFX over the clip's audio, sample-exact in numpy.
    Returns {music_db, sfx_count, peak_before, peak_after}. The
    clip's own audio is the base; when the clip has no audio track
    the base is silence. Music loops to the clip length at its
    volume with 0.5 s fades; each SFX sits at its start offset with
    a 0.05 s fade. One linear gain keeps the mix under peak 0.99 —
    no compression."""
    total = max(1, int(round(duration_sec * MIX_SR)))
    probe = render_mod._ffprobe(str(clip_path))
    if render_mod._has_audio(probe):
        base = _decode_pcm(str(clip_path))
        if len(base) > total:
            base = base[:total]
        elif len(base) < total:
            base = np.vstack([base, np.zeros((total - len(base), MIX_CHANNELS))])
    else:
        base = np.zeros((total, MIX_CHANNELS))
    peak_before = float(np.max(np.abs(base))) if base.size else 0.0
    mix = base.copy()
    music_db = None
    if music:
        music_path = download_item(music)
        track = _decode_pcm(music_path)
        if len(track) == 0:
            raise ValueError("The music track is empty.")
        repeats = int(np.ceil(total / len(track)))
        looped = np.tile(track, (repeats, 1))[:total]
        vol = float(music.get("volume") or MUSIC_DEFAULT_VOLUME)
        looped = _fade(looped, FADE_SEC) * vol
        mix = mix + looped
        music_db = round(float(20.0 * np.log10(np.sqrt(np.mean(looped ** 2)) + 1e-12)), 1)
    count = 0
    for entry in (sfx or []):
        sfx_path = download_item(entry)
        try:
            clip = _decode_pcm(sfx_path)
        except ValueError:
            raise ValueError(f"Could not read the sound effect '{entry.get('title') or entry.get('id')}'.") from None
        start = int(round(float(entry.get("start_sec") or 0) * MIX_SR))
        if start >= total:
            continue
        vol = float(entry.get("volume") or SFX_DEFAULT_VOLUME)
        clip = _fade(clip, SFX_FADE_SEC) * vol
        end = min(total, start + len(clip))
        mix[start:end] += clip[:end - start]
        count += 1
    peak = float(np.max(np.abs(mix))) if mix.size else 0.0
    if peak > PEAK_CEILING:
        mix = mix * (PEAK_CEILING / peak)
        peak = PEAK_CEILING
    _write_pcm_wav(out_wav, mix)
    return {"music_db": music_db, "sfx_count": count,
            "peak_before": round(peak_before, 3), "peak_after": round(peak, 3)}


# --- core apply ---------------------------------------------------------------

def _clip_path(project_id: str, clip_id: str) -> Path:
    return render_mod.CLIPS_DIR / project_id / f"{clip_id}.mp4"


def _resolve_overlay_files(record: dict, width: int, height: int) -> list[dict]:
    """Each overlay entry -> {path, position, start_sec, duration_sec,
    style}. Generated styles are built on demand; stock animation
    videos are downloaded (and looped at apply time)."""
    out = []
    for entry in (record.get("overlays") or []):
        style = str(entry.get("style") or "")
        dur = float(entry.get("duration_sec") or 0)
        if style in OVERLAY_STYLES:
            path = build_overlay_video(style, width, height, dur)
        elif entry.get("download_url"):
            path = download_item(entry)
        else:
            raise ValueError(f"Overlay '{entry.get('title') or entry.get('id')}' has no video to use.")
        out.append({"path": path, "position": str(entry.get("position") or "bottom"),
                    "start_sec": float(entry.get("start_sec") or 0),
                    "duration_sec": dur, "style": style})
    return out


def apply_library_to_video(input_path: str, record: dict, output_path: str,
                           timeout: int = 900) -> dict:
    """Apply a library record to one video file. Music/SFX are mixed
    sample-exact in numpy; overlays are composited with ffmpeg.
    Video is copied untouched when there are no overlays. Raises
    ValueError/RuntimeError on any failure. Returns ffprobe facts."""
    probe = render_mod._ffprobe(str(input_path))
    if render_mod._video_stream(probe) is None:
        raise ValueError("This file has no video track to add library items to.")
    duration = float(probe.get("format", {}).get("duration") or 0)
    if duration <= 0:
        raise ValueError("This file has no duration to add library items to.")
    vstream = render_mod._video_stream(probe)
    width = int(vstream.get("width") or 0)
    height = int(vstream.get("height") or 0)
    if width <= 0 or height <= 0:
        raise ValueError("Could not read this video's size.")
    has_audio = render_mod._has_audio(probe)
    music = record.get("music")
    sfx = record.get("sfx") or []
    overlays = _resolve_overlay_files(record, width, height)
    needs_audio = bool(music or sfx)
    mixed_wav = None
    try:
        if needs_audio:
            fd, mixed_wav = tempfile.mkstemp(prefix="shortsage-lib-audio-", suffix=".wav")
            os.close(fd)
            mix_audio(str(input_path), duration, music, sfx, mixed_wav)
        # Build the ffmpeg command.
        cmd = ["ffmpeg", "-hide_banner", "-y"]
        inputs = [str(input_path)]
        for ov in overlays:
            inputs.append(ov["path"])
        if needs_audio:
            inputs.append(mixed_wav)
        for path in inputs:
            if path in [ov["path"] for ov in overlays]:
                cmd += ["-stream_loop", "-1"]
            cmd += ["-i", path]
        audio_input_idx = (1 + len(overlays)) if needs_audio else None
        if overlays:
            filters: list[str] = []
            prev = "[0:v]"
            for i, ov in enumerate(overlays):
                band_h = max(2, int(height * BAND_SHARE))
                if ov["position"] == "full":
                    if ov["style"] == "light-sweep":
                        # The sweep is a NARROW band that moves across
                        # the frame — it must keep its own width, not
                        # be scaled to cover the frame (the old
                        # cover-scale made it full-width, so the
                        # moving x below was always 0 and the whole
                        # frame just lightened — found by the Opus
                        # Step 4 pixel check 2026-11-26).
                        scale = f"[{i + 1}:v]scale=-2:{height},setsar=1[ov{i}]"
                    else:
                        scale = f"[{i + 1}:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1[ov{i}]"
                    x_expr, y_expr = "0", "0"
                else:
                    scale = (f"[{i + 1}:v]scale={width}:{band_h}:force_original_aspect_ratio=increase,"
                             f"crop={width}:{band_h},setsar=1[ov{i}]")
                    x_expr = "(W-w)/2"
                    y_expr = "H-h" if ov["position"] == "bottom" else "0"
                filters.append(scale)
                start = ov["start_sec"]
                end = start + ov["duration_sec"]
                if ov["style"] == "light-sweep":
                    x_expr = f"(W-w)*(t-{start:.3f})/{max(0.1, ov['duration_sec']):.3f}"
                    y_expr = "0"
                filters.append(
                    f"{prev}[ov{i}]overlay=x='{x_expr}':y='{y_expr}':"
                    f"enable='between(t,{start:.3f},{end:.3f})'[vout{i}]")
                prev = f"[vout{i}]"
            cmd += ["-filter_complex", ";".join(filters), "-map", prev]
            video_codec = ["-c:v", "libx264", "-crf", "18", "-preset", "veryfast"]
        else:
            cmd += ["-map", "0:v"]
            video_codec = ["-c:v", "copy"]
        if needs_audio:
            cmd += ["-map", f"{audio_input_idx}:a", "-c:a", "aac", "-b:a", "128k"]
        elif has_audio:
            cmd += ["-map", "0:a", "-c:a", "copy"]
        cmd += video_codec + ["-t", f"{duration:.3f}", "-movflags", "+faststart", str(output_path)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise ValueError("Applying the library timed out — the clip is too long.") from e
        if proc.returncode != 0:
            detail = render_mod._ffmpeg_error_summary(proc.stderr or "")
            raise RuntimeError(f"Applying the library failed in FFmpeg. Detail: {detail}")
    finally:
        if mixed_wav:
            try:
                os.remove(mixed_wav)
            except OSError:
                pass
    facts = render_mod._ffprobe(str(output_path))
    if render_mod._video_stream(facts) is None:
        raise RuntimeError("The library version has no video stream.")
    out_duration = float(facts.get("format", {}).get("duration") or 0)
    if out_duration <= 0:
        raise RuntimeError("The library version has no duration.")
    if abs(out_duration - duration) > DURATION_TOLERANCE_SEC:
        raise RuntimeError(
            f"The library version is {out_duration:.1f}s but {duration:.1f}s was expected — validation failed.")
    expect_audio = has_audio or needs_audio
    if expect_audio and not render_mod._has_audio(facts):
        raise RuntimeError("The library version has no audio stream.")
    return {
        "width": int(render_mod._video_stream(facts).get("width") or 0),
        "height": int(render_mod._video_stream(facts).get("height") or 0),
        "duration_sec": round(out_duration, 3),
        "has_audio": render_mod._has_audio(facts),
        "size_bytes": os.path.getsize(output_path),
    }


# --- records ------------------------------------------------------------------

def default_record(scope_id: str) -> dict:
    return {"scope_id": scope_id, "music": None, "sfx": [], "overlays": [],
            "applied_clip_id": None, "status": "preview",
            "created_at": None, "updated_at": None}


def _scope_key(scope: str) -> str:
    if scope not in ("clip", "project"):
        raise ValueError("Library scope must be 'clip' or 'project'.")
    return "clips" if scope == "clip" else "projects"


def get_record(scope: str, scope_id: str) -> dict:
    """The scope's library record, or the default (empty) when
    nothing is stored yet."""
    key = _scope_key(scope)
    entry = _load_store().get(key, {}).get(scope_id)
    if isinstance(entry, dict):
        record = default_record(scope_id)
        record.update(entry)
        record["scope_id"] = scope_id
        return record
    return default_record(scope_id)


def save_record(scope: str, record: dict) -> dict:
    """Persist a library record. Returns the stored record."""
    key = _scope_key(scope)
    store = _load_store()
    stored = dict(record)
    stored["updated_at"] = _now_iso()
    if not stored.get("created_at"):
        stored["created_at"] = stored["updated_at"]
    store.setdefault(key, {})[record["scope_id"]] = stored
    _save_store(store)
    return stored


def record_view(record: dict) -> dict:
    """Public shape: items + placement, never local paths."""
    return {
        "scope_id": record.get("scope_id"),
        "music": public_item(record.get("music")) if record.get("music") else None,
        "sfx": [public_item(e) for e in (record.get("sfx") or [])],
        "overlays": [public_item(e) for e in (record.get("overlays") or [])],
        "applied_clip_id": record.get("applied_clip_id"),
        "status": record.get("status") or "preview",
        "created_at": record.get("created_at"),
        "updated_at": record.get("updated_at"),
    }


def _scope_duration(scope: str, scope_id: str) -> tuple[dict | None, float]:
    """(owner object, duration seconds) for a scope. Raises
    ValueError when the owner is unknown or has no duration."""
    if scope == "clip":
        project_id, clip = render_mod.find_clip(scope_id)
        if clip is None or project_id is None:
            raise ValueError(f"Clip not found: {scope_id}.")
        if (clip.get("status") or "") != "done":
            raise ValueError("Only a finished clip can use the media library.")
        duration = float(clip.get("end") or 0) - float(clip.get("start") or 0)
        if duration <= 0:
            raise ValueError("This clip has no duration.")
        return clip, duration
    project = projects_mod.get_project(scope_id)
    if project is None:
        raise ValueError(f"Project not found: {scope_id}.")
    duration = float(project.get("duration_sec") or 0)
    if duration <= 0:
        raise ValueError("This project has no duration yet — the video is still being prepared.")
    return project, duration


def _volume(value, default: float, low: float, high: float, name: str) -> float:
    if value is None:
        return default
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number.") from None
    if v < low or v > high:
        raise ValueError(f"{name} must be between {low} and {high}.")
    return round(v, 2)


def add_item(scope: str, scope_id: str, kind: str, item_id: str | None = None,
             style: str | None = None, position: str | None = None,
             start_sec: float | None = None, duration_sec: float | None = None,
             volume: float | None = None) -> tuple[dict, str]:
    """Add one item to a scope's record. Music replaces the current
    track; SFX and overlays append. Returns (record_view, message).
    Raises ValueError on bad input (API: 422)."""
    _owner, duration = _scope_duration(scope, scope_id)
    record = get_record(scope, scope_id)
    message = ""
    if kind == "music":
        item = find_catalogue_item(item_id) if item_id else None
        if item is None or str(item.get("kind") or "") != "music":
            raise ValueError("Pick a music track from the library first.")
        entry = dict(item)
        entry["volume"] = _volume(volume, MUSIC_DEFAULT_VOLUME,
                                  MUSIC_MIN_VOLUME, MUSIC_MAX_VOLUME, "Music volume")
        record["music"] = entry
        message = f"Added '{entry['title']}' as the background music."
    elif kind == "sfx":
        item = find_catalogue_item(item_id) if item_id else None
        if item is None or str(item.get("kind") or "") != "sfx":
            raise ValueError("Pick a sound effect from the library first.")
        try:
            start = float(start_sec or 0)
        except (TypeError, ValueError):
            raise ValueError("The sound effect needs a start time in seconds.") from None
        if start < 0 or start >= duration:
            raise ValueError(f"The sound effect must start inside the clip (0 to {duration:.1f} seconds).")
        entry = dict(item)
        entry["entry_id"] = f"sfx_{uuid.uuid4().hex[:8]}"
        entry["start_sec"] = round(start, 2)
        entry["volume"] = _volume(volume, SFX_DEFAULT_VOLUME,
                                  SFX_MIN_VOLUME, SFX_MAX_VOLUME, "Sound volume")
        item_len = float(item.get("duration_sec") or 0)
        if item_len and start + item_len > duration:
            message = (f"Added '{entry['title']}' at {start:.1f}s — it is longer than "
                       f"the time left, so it fades out at the end of the clip.")
        else:
            message = f"Added '{entry['title']}' at {start:.1f}s."
        record.setdefault("sfx", []).append(entry)
    elif kind == "overlay":
        if style in OVERLAY_STYLES:
            item = dict(OVERLAY_STYLES[style])
            item["style"] = style
        elif item_id:
            item = find_catalogue_item(item_id) or find_live_item(item_id)
            if item is None or str(item.get("kind") or "") != "motion":
                raise ValueError("Pick a motion graphic from the library first.")
            item = dict(item)
        else:
            raise ValueError("Pick a motion graphic from the library first.")
        pos = (position or item.get("position") or "bottom").strip().lower()
        if pos not in ("bottom", "top", "full"):
            raise ValueError("Overlay position must be bottom, top or full.")
        try:
            start = float(start_sec or 0)
        except (TypeError, ValueError):
            raise ValueError("The overlay needs a start time in seconds.") from None
        try:
            dur = float(duration_sec) if duration_sec is not None else duration
        except (TypeError, ValueError):
            raise ValueError("The overlay needs a duration in seconds.") from None
        if start < 0 or start >= duration:
            raise ValueError(f"The overlay must start inside the clip (0 to {duration:.1f} seconds).")
        if dur <= 0:
            raise ValueError("The overlay needs a duration longer than 0 seconds.")
        if start + dur > duration:
            dur = round(duration - start, 2)
            message = (f"Added '{item['title']}' at {start:.1f}s — shortened to "
                       f"{dur:.1f}s so it fits inside the clip.")
        else:
            message = f"Added '{item['title']}' at {start:.1f}s for {dur:.1f}s."
        entry = dict(item)
        entry["entry_id"] = f"ov_{uuid.uuid4().hex[:8]}"
        entry["position"] = pos
        entry["start_sec"] = round(start, 2)
        entry["duration_sec"] = round(dur, 2)
        record.setdefault("overlays", []).append(entry)
    else:
        raise ValueError("Library item kind must be music, sfx or overlay.")
    save_record(scope, record)
    view = record_view(record)
    view["message"] = message
    return view, message


def remove_entry(scope: str, scope_id: str, entry_id: str) -> dict:
    """Remove one entry from a scope's record: "music" clears the
    track, otherwise the SFX/overlay entry with that entry_id.
    Raises ValueError when nothing matches."""
    record = get_record(scope, scope_id)
    if str(entry_id or "") == "music":
        if not record.get("music"):
            raise ValueError("There is no background music to remove.")
        record["music"] = None
    else:
        before_sfx = len(record.get("sfx") or [])
        record["sfx"] = [e for e in (record.get("sfx") or [])
                         if str(e.get("entry_id") or "") != str(entry_id)]
        before_ov = len(record.get("overlays") or [])
        record["overlays"] = [e for e in (record.get("overlays") or [])
                              if str(e.get("entry_id") or "") != str(entry_id)]
        if len(record["sfx"]) == before_sfx and len(record["overlays"]) == before_ov:
            raise ValueError(f"No library item {entry_id} is on this clip.")
    save_record(scope, record)
    return record_view(record)


def _record_is_empty(record: dict) -> bool:
    return (not record.get("music") and not (record.get("sfx") or [])
            and not (record.get("overlays") or []))


def _applied_clip_still_exists(record: dict) -> bool:
    applied = record.get("applied_clip_id")
    if not applied:
        return False
    _pid, clip = render_mod.find_clip(applied)
    return clip is not None


# --- clip-level apply ---------------------------------------------------------

def trigger_apply_clip(clip_id: str, user_email: str | None) -> dict:
    """Queue a library apply for one rendered clip. Returns
    {job, queue_position, clip} or raises ValueError (API: 422)."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a rendered clip can get library items — this one did not finish rendering.")
    if clip.get("library_applied"):
        raise ValueError("This clip already has library items applied — undo it to apply again from the original.")
    record = get_record("clip", clip_id)
    if _record_is_empty(record):
        raise ValueError("Add music, a sound effect or a motion graphic to this clip first — the library is empty.")
    if _applied_clip_still_exists(record):
        raise ValueError("This clip already has library items applied — undo it to apply again from the original.")
    job = progress_mod.create_job(
        video_name=(clip.get("title") or clip_id),
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(clip.get("duration_sec") or 0),
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="library_apply_clip",
    )
    progress_mod.JOBS[job["id"]]["library_apply_clip"] = {
        "clip_id": clip_id, "project_id": project_id,
    }
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clip": clip}


def process_apply_clip_job(job_id: str) -> None:
    """Queue-worker step: apply the clip's library record and save
    the result as a NEW clip record. The original is never touched;
    on any failure the job fails honestly and no clip is created.
    No transcription, no minutes charged."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("library_apply_clip") or {}
    clip_id = spec.get("clip_id")
    project_id = spec.get("project_id")
    project = projects_mod.get_project(project_id) if project_id else None
    if project is None or not clip_id:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Library apply stopped: project or clip not found.",
                                     error="Project or clip not found.")
        return
    clips = render_mod._load_clips(project_id)
    clip = next((c for c in clips if c.get("id") == clip_id), None)
    if clip is None or (clip.get("status") or "") != "done":
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Library apply stopped: clip not found or not rendered.",
                                     error="Clip not found or not rendered.")
        return
    record = get_record("clip", clip_id)
    if _record_is_empty(record):
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Library apply stopped: the library is empty — add an item first.",
                                     error="Library is empty.")
        return
    path = _clip_path(project_id, clip_id)
    if not path.is_file():
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Library apply stopped: this clip's video file is gone — render it again.",
                                     error="Clip file is gone.")
        return
    progress_mod.report_progress(job_id, "rendering", stage_fraction=0.2,
                                 message=f"Applying the library to '{clip.get('title') or clip_id}'.",
                                 current_clip=1, total_clips=1)
    out_dir = render_mod.CLIPS_DIR / project_id
    out_dir.mkdir(parents=True, exist_ok=True)
    new_id = f"clip_{uuid.uuid4().hex[:12]}"
    tmp_mp4 = str(out_dir / f"{new_id}.tmp.mp4")
    final_mp4 = str(out_dir / f"{new_id}.mp4")
    final_srt = str(out_dir / f"{new_id}.srt")
    src_srt = str(out_dir / f"{clip_id}.srt")
    started = time.monotonic()
    try:
        facts = apply_library_to_video(str(path), record, tmp_mp4)
    except Exception as e:  # noqa: BLE001 — a failed apply must not touch the original
        try:
            os.remove(tmp_mp4)
        except OSError:
            pass
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Library apply failed: {e}", error=str(e)[:300])
        return
    os.replace(tmp_mp4, final_mp4)
    # Timings never change, so the original subtitles still match
    # exactly — copy them to the new clip.
    if os.path.exists(src_srt):
        try:
            import shutil
            shutil.copyfile(src_srt, final_srt)
        except OSError:
            pass
    try:
        from . import usage_limits as _usage_mod

        _usage_mod.record_render(
            job.get("user_email") or "", project_id, new_id,
            clip.get("title") or clip_id, time.monotonic() - started,
            kind="rerender")
    except Exception:  # noqa: BLE001 — render-time accounting never breaks an apply
        pass
    new_clip = dict(clip)
    bits = []
    if record.get("music"):
        bits.append(f"music '{record['music'].get('title')}'")
    if record.get("sfx"):
        bits.append(f"{len(record['sfx'])} sound effect(s)")
    if record.get("overlays"):
        bits.append(f"{len(record['overlays'])} overlay(s)")
    new_clip.update({
        "id": new_id,
        "status": "done",
        "duration_sec": facts["duration_sec"],
        "width": facts["width"],
        "height": facts["height"],
        "library_applied": True,
        "video_url": f"/api/clips/{new_id}/download",
        "srt_url": f"/api/clips/{new_id}/srt",
        "size_bytes": facts.get("size_bytes", new_clip.get("size_bytes")),
        "has_audio": facts.get("has_audio", new_clip.get("has_audio")),
        "library": {
            "music_title": (record.get("music") or {}).get("title"),
            "sfx_count": len(record.get("sfx") or []),
            "overlay_count": len(record.get("overlays") or []),
            "original_clip_id": clip_id,
        },
    })
    clips.append(new_clip)
    render_mod._save_clips(project_id, clips)
    record["applied_clip_id"] = new_id
    save_record("clip", record)
    progress_mod.JOBS[job_id]["library_apply_clip"]["applied_clip_id"] = new_id
    progress_mod._save()
    msg = f"Library applied to '{clip.get('title') or clip_id}' — " + ", ".join(bits) + "."
    progress_mod.mark_done(job_id, msg)


def undo_apply_clip(applied_clip_id: str, user_email: str | None) -> dict:
    """Delete a library-applied clip and return its original. The
    original clip is never touched. Raises ValueError (API: 422/404)."""
    project_id, clip = render_mod.find_clip(applied_clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {applied_clip_id}.")
    library = clip.get("library") or {}
    original_id = library.get("original_clip_id")
    if not clip.get("library_applied") or not original_id:
        raise ValueError("This clip does not have library items applied — there is nothing to undo.")
    clips = render_mod._load_clips(project_id)
    original = next((c for c in clips if c.get("id") == original_id), None)
    if original is None:
        raise ValueError("The original clip is gone — nothing to go back to.")
    out_dir = render_mod.CLIPS_DIR / project_id
    for suffix in (".mp4", ".srt", ".ass"):
        try:
            os.remove(out_dir / f"{applied_clip_id}{suffix}")
        except OSError:
            pass
    clips = [c for c in clips if c.get("id") != applied_clip_id]
    render_mod._save_clips(project_id, clips)
    record = get_record("clip", original_id)
    if record.get("applied_clip_id") == applied_clip_id:
        record["applied_clip_id"] = None
        save_record("clip", record)
    return {"undone": True, "original_clip": original}


# --- project-level apply ------------------------------------------------------

LIBRARY_FILES_DIR = DATA_DIR / "library_masters"


def _master_video_path(project_id: str) -> Path:
    return LIBRARY_FILES_DIR / f"{project_id}.mp4"


def _master_srt_path(project_id: str) -> Path:
    return LIBRARY_FILES_DIR / f"{project_id}.srt"


def trigger_apply_project(project_id: str, user_email: str | None) -> dict:
    """Queue a library apply for a whole video. Returns
    {job, queue_position, library} or raises ValueError (API: 422).
    Starting while a job is already running returns the running job;
    starting when a master already exists replaces it."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError(f"Project not found: {project_id}.")
    record = get_record("project", project_id)
    if _record_is_empty(record):
        raise ValueError("Add music, a sound effect or a motion graphic first — the library is empty.")
    for job in list(progress_mod.JOBS.values()):
        spec = (job or {}).get("library_apply_project") or {}
        if (job.get("kind") == "library_apply_project" and spec.get("project_id") == project_id
                and (job.get("status") or "") not in ("done", "failed", "cancelled")):
            return {"job": job, "queue_position": 0, "library": None}
    _delete_project_master(project_id)
    job = progress_mod.create_job(
        video_name=f"Library: {project.get('name') or project_id}",
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(project.get("duration_sec") or 0),
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="library_apply_project",
    )
    progress_mod.JOBS[job["id"]]["library_apply_project"] = {"project_id": project_id}
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "library": None}


def _delete_project_master(project_id: str) -> bool:
    record = get_record("project", project_id)
    had = bool(record.get("status") == "accepted" or _master_video_path(project_id).exists())
    record["status"] = "preview"
    save_record("project", record)
    for p in (_master_video_path(project_id), _master_srt_path(project_id)):
        try:
            os.remove(p)
        except OSError:
            pass
    return had


def process_apply_project_job(job_id: str) -> None:
    """Queue-worker step: apply the project's library record to the
    whole source video and save ONE master file. The original is
    never touched; on failure the job fails honestly and no master
    is created. No transcription, no minutes charged."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("library_apply_project") or {}
    project_id = spec.get("project_id")
    project = projects_mod.get_project(project_id) if project_id else None
    if project is None or not project_id:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Library apply stopped: project not found.",
                                     error="Project not found.")
        return
    record = get_record("project", project_id)
    if _record_is_empty(record):
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Library apply stopped: the library is empty — add an item first.",
                                     error="Library is empty.")
        return
    progress_mod.report_progress(job_id, "rendering", stage_fraction=0.2,
                                 message="Applying the library to the whole video.",
                                 current_clip=1, total_clips=1)
    LIBRARY_FILES_DIR.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = str(LIBRARY_FILES_DIR / f"{project_id}.tmp.mp4")
    tmp_srt = str(LIBRARY_FILES_DIR / f"{project_id}.tmp.srt")
    try:
        source_path = str(render_mod._source_path(project))
        facts = apply_library_to_video(source_path, record, tmp_mp4, timeout=1800)
        # Subtitles for the whole video come from the stored analysis.
        from . import analysis as analysis_mod

        analysis = analysis_mod.load_analysis(project_id) or {}
        segments = analysis.get("segments") or []
        with open(tmp_srt, "w", encoding="utf-8") as f:
            f.write(render_mod.build_srt(segments, 0, facts["duration_sec"]))
    except Exception as e:  # noqa: BLE001 — a failed apply must not touch the original
        for p in (tmp_mp4, tmp_srt):
            try:
                os.remove(p)
            except OSError:
                pass
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Library apply failed: {e}", error=str(e)[:300])
        return
    os.replace(tmp_mp4, _master_video_path(project_id))
    os.replace(tmp_srt, _master_srt_path(project_id))
    record["status"] = "preview"
    save_record("project", record)
    bits = []
    if record.get("music"):
        bits.append(f"music '{record['music'].get('title')}'")
    if record.get("sfx"):
        bits.append(f"{len(record['sfx'])} sound effect(s)")
    if record.get("overlays"):
        bits.append(f"{len(record['overlays'])} overlay(s)")
    msg = "Library version ready — " + ", ".join(bits) + ". Preview it, then keep it or discard it."
    progress_mod.mark_done(job_id, msg)


def project_library_view(project_id: str) -> dict:
    """The project's library record plus its master download URLs."""
    record = get_record("project", project_id)
    view = record_view(record)
    view["video_url"] = f"/api/projects/{project_id}/library/video"
    view["srt_url"] = f"/api/projects/{project_id}/library/srt"
    view["has_master"] = _master_video_path(project_id).is_file()
    return view


def accept_project_library(project_id: str, user_email: str | None) -> dict:
    """Keep the library master: status "preview" -> "accepted".
    Raises ValueError (API: 422) when there is nothing to keep."""
    record = get_record("project", project_id)
    if not _master_video_path(project_id).is_file():
        raise ValueError("There is no library version for this project yet — apply the library first.")
    if record.get("status") == "accepted":
        return {"library": project_library_view(project_id)}
    record["status"] = "accepted"
    save_record("project", record)
    return {"library": project_library_view(project_id)}


def discard_project_library(project_id: str, user_email: str | None) -> dict:
    """Discard the library master: delete the file, the subtitles
    and reset the status. The original video is never touched.
    Raises ValueError (API: 422) when there is nothing to discard."""
    if not _master_video_path(project_id).is_file():
        raise ValueError("There is no library version for this project to discard.")
    _delete_project_master(project_id)
    return {"discarded": True}
