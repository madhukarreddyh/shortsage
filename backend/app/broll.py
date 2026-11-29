"""Phase 5 (B) — stock B-roll.

Short stock-video inserts overlaid on a rendered clip, Studio Pro
and above (plans.broll_enabled), OFF by default per clip. One record
per clip in ``backend/data/clip_broll.json`` (gitignored user data,
same atomic-write pattern as ``clip_reframes.json`` in reframe.py):

    {clip_id, enabled (default False),
     slots: [{id, start, end, keyword, duration_sec,
              status ("suggested"|"chosen"|"removed"|"skipped_no_result"),
              options: [{provider, stock_id, preview_url, download_url,
                         page_url, author, width, height, duration_sec}],
              chosen_option (index or null),
              chosen (full option incl. source/author/URL or null),
              skip_reason (plain words or null)}],
     suggestions_source ("ai" — the provider name is internal only,
       never shown to users), transcript_hash,
     created_at, updated_at}

Rules (all server-side, never trusted from the client):
- Nothing is suggested or overlaid until the user turns B-roll ON
  for that clip (POST .../broll/enable) and picks options. Turning
  it off keeps the saved slots (re-enabling restores them).
- ONE AI call per (clip, transcript): the model is asked for up to
  N insert points (default 3, admin setting), each with a keyword
  and a 1-3 s duration (admin setting). The reply is validated
  strictly — a bad reply stores nothing. The AI call goes through
  ``ai_providers.generate_text_with_fallback`` only, never a
  provider SDK directly. No AI video is ever generated.
- Stock search is server-side only (the API keys never reach the
  browser): Pixabay first (GET https://pixabay.com/api/videos/),
  Pexels second (GET https://api.pexels.com/videos/search, only
  when a PEXELS_API_KEY is configured — Pexels has paused new API
  key requests, so an unconfigured Pexels reports "not configured"
  honestly and Pixabay is used). Results are CACHED per keyword
  for the admin-configured TTL (default 24 h — Pixabay's terms
  require search results to be cached for 24 hours), so the same
  keyword is never searched twice inside the TTL. A cached
  suggestion is reused without any AI or stock call (same
  transcript hash, like translation does).
- The chosen stock file is downloaded server-side to
  ``backend/data/broll_cache/`` and reused across renders of the
  same clip; the download is verified as a real video (ffprobe)
  before it is used. The raw stock file is never sold or handed
  out — inserts are short clips edited INSIDE the user's own Short
  (a new work), which is within both licences. Every clip used
  stores its source/author/URL, and the UI shows the credit
  ("Video by {author} on Pixabay/Pexels") — appreciated by both
  providers, and required by Pexels' API guidelines for API apps.
- Licence summary (checked 2026-11-24): Pexels and Pixabay both
  allow free commercial use with modification and no required
  attribution. Both forbid selling/redistributing clips unaltered,
  putting them on other stock platforms, using them as a
  trademark, and showing identifiable people in a bad light or
  implying endorsement. Pexels videos have no audio.
- Rate limits: Pexels 200 requests/hour, 20,000/month by default.
  Pixabay documents 5,000 requests/hour (and 100/minute in its
  API docs) — this module stays well inside both by caching
  searches for 24 h and searching at most once per keyword.
- A slot with NO stock result is marked "skipped_no_result" with
  the plain skip_reason the UI shows ("No stock video found for
  '{keyword}' — this moment keeps the original footage.") and the
  user is told — the moment simply keeps the original footage.
- A B-roll re-render is a render only: temp-file +
  replace-on-success like restyle, NO re-transcribe, NO new
  AI/stock call at render time, and the real render seconds are
  recorded in the safety budget (kind="rerender"). The B-roll
  SUGGESTION time does NOT count toward the render budget (it is
  not a render).
- Render note (verified empirically 2026-11-24, and it contradicts
  the assumption in the Phase 5 brief): the FFmpeg filter timeline
  ``t`` under this render command's output seeking (``-i src -ss
  start -t dur``) is the ABSOLUTE source time, not clip-relative —
  an overlay ``enable='between(t,1,4)'`` on a clip starting at 5 s
  never fires, while ``between(t,6,9)`` fires at output 2 s, and
  the same holds for the subtitles filter (an ASS event at
  clip-relative 0-10 s on a clip starting at 5 s shows only during
  output 0-5 s). So the render converts each slot's clip-relative
  [start, end] to ABSOLUTE times (clip start + slot offset) in the
  overlay's enable expression. Slot times are STORED clip-relative;
  only the FFmpeg expression is absolute. The original audio is
  kept untouched (stock videos are silent; stock audio is never
  mixed in — the render maps audio from the source only).
"""
import hashlib
import json
import os
import re
import subprocess
import time
import uuid
from pathlib import Path

# --- tuning (config values, not hardcoded magic in the call sites) ----
DEFAULT_MAX_SLOTS = 3
MAX_SLOTS_CAP = 10
DEFAULT_MIN_SLOT_SEC = 1.0
DEFAULT_MAX_SLOT_SEC = 3.0
MAX_SLOT_SEC_CAP = 10.0
DEFAULT_CACHE_TTL_SEC = 86400  # 24 h — Pixabay's terms require it
MAX_CACHE_TTL_SEC = 7 * 86400
OPTIONS_PER_SLOT = 3
SEARCH_FETCH = 10  # fetch this many per keyword, keep the best 3
MAX_OUTPUT_TOKENS = 4096
NO_RESULT_MESSAGE = ("No stock video found for '{keyword}' — "
                     "this moment keeps the original footage.")

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_BROLL_DATA_DIR")
_DATA_DIR_FALLBACK = os.environ.get("SHORTSAGE_DATA_DIR")
DATA_DIR = (Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else
            Path(_DATA_DIR_FALLBACK) if _DATA_DIR_FALLBACK else
            Path(__file__).resolve().parent.parent / "data")
BROLL_PATH = DATA_DIR / "clip_broll.json"
CACHE_PATH = DATA_DIR / "broll_search_cache.json"
CACHE_DIR = DATA_DIR / "broll_cache"
PIXABAY_SECRET_FILE = DATA_DIR / "pixabay_secret.json"
PEXELS_SECRET_FILE = DATA_DIR / "pexels_secret.json"
SETTINGS_PATH = (
    Path(os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"])
    if os.environ.get("SHORTSAGE_ADMIN_SETTINGS_FILE")
    else DATA_DIR / "admin_settings.json"
)

PIXABAY_DEFAULT_BASE = "https://pixabay.com/api/videos/"
PEXELS_DEFAULT_BASE = "https://api.pexels.com/videos/search"

LICENCE_NOTES = {
    "pixabay": {
        "name": "Pixabay",
        "licence": ("Free for commercial use, including modification, with no "
                    "required attribution (credit is appreciated and shown). "
                    "Do not sell or redistribute clips unaltered, do not put "
                    "them on other stock platforms, do not use them as a "
                    "trademark, and do not show identifiable people in a bad "
                    "light or imply endorsement."),
        "rate_limit": ("Pixabay documents 5,000 requests/hour (100/minute). "
                       "Searches are cached for 24 hours, as Pixabay's terms require."),
        "key_note": "Free key from pixabay.com/api/docs — set PIXABAY_API_KEY in the backend environment.",
    },
    "pexels": {
        "name": "Pexels",
        "licence": ("Free for commercial use, including modification, with no "
                    "required attribution — but Pexels' API guidelines ask API "
                    "apps to show the credit, so every clip shows "
                    "\"Video by {author} on Pexels\". Do not sell or "
                    "redistribute clips unaltered, do not put them on other "
                    "stock platforms, do not use them as a trademark, and do "
                    "not show identifiable people in a bad light or imply "
                    "endorsement. Pexels videos have no audio."),
        "rate_limit": "Pexels allows 200 requests/hour and 20,000/month by default.",
        "key_note": ("Pexels has PAUSED new API key requests — Pexels activates only "
                     "when a PEXELS_API_KEY is configured. Until then Pixabay is used."),
    },
}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _pixabay_base() -> str:
    return (os.environ.get("PIXABAY_API_BASE_URL") or PIXABAY_DEFAULT_BASE).rstrip("/") + "/"


def _pexels_base() -> str:
    return (os.environ.get("PEXELS_API_BASE_URL") or PEXELS_DEFAULT_BASE).rstrip("/") + "/"


def _http_client_for(url: str, timeout_s: float = 30.0):
    """httpx client honouring the VM's egress proxy — except loopback
    hosts (a local test server), which go direct like
    ``ai_providers._client_for_url``. Verification stays ON."""
    import httpx
    from urllib.parse import urlparse

    host = (urlparse(url or "").hostname or "").lower()
    proxy = None
    if host not in ("127.0.0.1", "localhost", "::1"):
        proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    verify = os.getenv("SSL_CERT_FILE") or True
    return httpx.Client(timeout=httpx.Timeout(timeout_s), trust_env=False,
                        proxy=proxy, verify=verify)


# --- plan gate ---------------------------------------------------------------

def broll_allowed(plan) -> bool:
    """True when the plan (Plan model or dict) enables stock B-roll."""
    if plan is None:
        return False
    if isinstance(plan, dict):
        return bool(plan.get("broll_enabled"))
    return bool(getattr(plan, "broll_enabled", False))


def require_broll(plan) -> None:
    """Raise ValueError (API maps to 422) naming the plan needed when
    the user's plan does not include stock B-roll."""
    if broll_allowed(plan):
        return
    name = "Free"
    if plan is not None:
        name = (plan.get("name") if isinstance(plan, dict)
                else getattr(plan, "name", None)) or "Free"
    raise ValueError(
        f"Stock B-roll needs the Studio Pro plan or above. Your {name} plan "
        f"does not include it — upgrade to Studio Pro to add stock B-roll.")


# --- admin settings ----------------------------------------------------------

def _load_settings_all() -> dict:
    if SETTINGS_PATH.exists():
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_settings_all(data: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, SETTINGS_PATH)


def get_settings() -> dict:
    """The B-roll admin settings (max slots, slot duration, cache TTL)."""
    section = _load_settings_all().get("broll") or {}
    try:
        max_slots = int(section.get("max_slots", DEFAULT_MAX_SLOTS))
    except (TypeError, ValueError):
        max_slots = DEFAULT_MAX_SLOTS
    max_slots = max(1, min(MAX_SLOTS_CAP, max_slots))
    try:
        min_sec = float(section.get("min_slot_sec", DEFAULT_MIN_SLOT_SEC))
    except (TypeError, ValueError):
        min_sec = DEFAULT_MIN_SLOT_SEC
    try:
        max_sec = float(section.get("max_slot_sec", DEFAULT_MAX_SLOT_SEC))
    except (TypeError, ValueError):
        max_sec = DEFAULT_MAX_SLOT_SEC
    min_sec = max(0.5, min(MAX_SLOT_SEC_CAP, min_sec))
    max_sec = max(min_sec, min(MAX_SLOT_SEC_CAP, max_sec))
    try:
        ttl = int(section.get("cache_ttl_sec", DEFAULT_CACHE_TTL_SEC))
    except (TypeError, ValueError):
        ttl = DEFAULT_CACHE_TTL_SEC
    ttl = max(60, min(MAX_CACHE_TTL_SEC, ttl))
    return {"max_slots": max_slots, "min_slot_sec": round(min_sec, 2),
            "max_slot_sec": round(max_sec, 2), "cache_ttl_sec": ttl}


def set_settings(updates: dict) -> dict:
    """Store admin B-roll settings (validated). Partial updates keep
    the previously stored values. Returns the merged settings."""
    if not isinstance(updates, dict):
        raise ValueError("B-roll settings must be an object.")
    current = get_settings()
    merged = dict(current)
    if "max_slots" in updates:
        try:
            v = int(updates["max_slots"])
        except (TypeError, ValueError):
            raise ValueError("max_slots must be a whole number of slots.") from None
        if v < 1 or v > MAX_SLOTS_CAP:
            raise ValueError(f"max_slots must be between 1 and {MAX_SLOTS_CAP}.")
        merged["max_slots"] = v
    for key in ("min_slot_sec", "max_slot_sec"):
        if key in updates:
            try:
                v = float(updates[key])
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a number of seconds.") from None
            if v < 0.5 or v > MAX_SLOT_SEC_CAP:
                raise ValueError(f"{key} must be between 0.5 and {MAX_SLOT_SEC_CAP} seconds.")
            merged[key] = round(v, 2)
    if merged["max_slot_sec"] < merged["min_slot_sec"]:
        raise ValueError("max_slot_sec must be at least min_slot_sec.")
    if "cache_ttl_sec" in updates:
        try:
            v = int(updates["cache_ttl_sec"])
        except (TypeError, ValueError):
            raise ValueError("cache_ttl_sec must be a whole number of seconds.") from None
        if v < 60 or v > MAX_CACHE_TTL_SEC:
            raise ValueError(f"cache_ttl_sec must be between 60 and {MAX_CACHE_TTL_SEC} seconds.")
        merged["cache_ttl_sec"] = v
    data = _load_settings_all()
    data["broll"] = merged
    _save_settings_all(data)
    return dict(merged)


# --- provider keys + status (never logged, never returned) -------------------

def _read_secret_file(path: Path, field: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        key = str(data.get(field) or "").strip()
        return key or None
    except (OSError, ValueError, AttributeError):
        return None


def get_pixabay_api_key() -> str | None:
    """Pixabay key: env first, else the 0600 secret file. Never
    logged or returned by any GET — this is a read helper only."""
    key = (os.getenv("PIXABAY_API_KEY") or "").strip()
    if key:
        return key
    return _read_secret_file(PIXABAY_SECRET_FILE, "pixabay_api_key")


def get_pexels_api_key() -> str | None:
    """Pexels key: env first, else the 0600 secret file. Never
    logged or returned by any GET — this is a read helper only."""
    key = (os.getenv("PEXELS_API_KEY") or "").strip()
    if key:
        return key
    return _read_secret_file(PEXELS_SECRET_FILE, "pexels_api_key")


def provider_status() -> dict:
    """Each provider's configured status + licence note. Keys are
    NEVER included — only configured true/false."""
    pixabay_key = get_pixabay_api_key()
    pexels_key = get_pexels_api_key()
    out = {}
    for slug, configured in (("pixabay", bool(pixabay_key)),
                             ("pexels", bool(pexels_key))):
        note = LICENCE_NOTES[slug]
        out[slug] = {"provider": slug, "name": note["name"],
                     "configured": configured, "licence": note["licence"],
                     "rate_limit": note["rate_limit"],
                     "key_note": note["key_note"]}
    return out


def cache_stats() -> dict:
    """Stock search-cache + download-cache stats for the admin page:
    cached keywords, downloaded files, total bytes. Never lists keys."""
    cache = _load_cache()
    entries = cache.get("entries") or {}
    files = 0
    total_bytes = 0
    try:
        if CACHE_DIR.exists():
            for p in CACHE_DIR.iterdir():
                if p.is_file():
                    files += 1
                    try:
                        total_bytes += p.stat().st_size
                    except OSError:
                        pass
    except OSError:
        pass
    return {"keywords_cached": len(entries), "files": files,
            "bytes": total_bytes,
            "ttl_sec": get_settings()["cache_ttl_sec"]}


# --- stock providers ---------------------------------------------------------

def _clean_option(raw: dict) -> dict | None:
    """Normalise one search hit into the stored option shape. Returns
    None when the hit has no usable download URL."""
    if not isinstance(raw, dict):
        return None
    download_url = str(raw.get("download_url") or "").strip()
    if not download_url.startswith(("http://", "https://")):
        return None
    try:
        width = int(raw.get("width") or 0)
        height = int(raw.get("height") or 0)
        duration = float(raw.get("duration_sec") or 0)
    except (TypeError, ValueError):
        return None
    return {
        "provider": str(raw.get("provider") or ""),
        "stock_id": str(raw.get("stock_id") or ""),
        "preview_url": str(raw.get("preview_url") or download_url),
        "download_url": download_url,
        "page_url": str(raw.get("page_url") or ""),
        "author": str(raw.get("author") or "Unknown"),
        "width": width,
        "height": height,
        "duration_sec": round(duration, 2),
    }


def _pick_options(hits: list[dict], per_page: int) -> list[dict]:
    """Keep the best ``per_page`` options: portrait (9:16-friendly)
    first, then the largest frame. Every option carries its
    source/author/URL."""
    cleaned = [o for o in (_clean_option(h) for h in hits) if o is not None]
    cleaned.sort(key=lambda o: (0 if (o["height"] or 0) > (o["width"] or 0) else 1,
                                -((o["width"] or 0) * (o["height"] or 0))))
    return cleaned[: max(1, per_page)]


def _search_pixabay(keyword: str, per_page: int, api_key: str) -> list[dict]:
    """Pixabay video search: GET /api/videos/?key=...&q=... — the
    endpoint/params from Pixabay's API docs (verified 2026-11-24).
    Hits carry videos.{tiny,small,medium,large} renditions; the
    largest is the download, the small one the preview."""
    params = {"key": api_key, "q": keyword, "per_page": SEARCH_FETCH,
              "video_type": "film", "safesearch": "true", "order": "popular"}
    try:
        with _http_client_for(_pixabay_base()) as client:
            resp = client.get(_pixabay_base(), params=params)
    except Exception as e:  # noqa: BLE001 — network failure is a plain error
        raise ValueError(f"Pixabay search failed: {e}") from e
    if resp.status_code == 400:
        raise ValueError(f"Pixabay search failed: the search was rejected (HTTP 400) — check the keyword.")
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
    return _pick_options(hits, per_page)


def _search_pexels(keyword: str, per_page: int, api_key: str) -> list[dict]:
    """Pexels video search: GET /videos/search with an Authorization
    header. Only runs when a key is configured (Pexels has paused
    new API key requests). Portrait orientation is requested first —
    the picker still prefers portrait hits either way."""
    params = {"query": keyword, "per_page": SEARCH_FETCH,
              "orientation": "portrait"}
    try:
        with _http_client_for(_pexels_base()) as client:
            resp = client.get(_pexels_base(), params=params,
                              headers={"Authorization": api_key})
    except Exception as e:  # noqa: BLE001 — network failure is a plain error
        raise ValueError(f"Pexels search failed: {e}") from e
    if resp.status_code in (401, 403):
        raise ValueError("Pexels search failed: the Pexels API key was rejected — ask an admin to check it.")
    if resp.status_code == 429:
        raise ValueError("Pexels search failed: Pexels' rate limit was hit (200/hour) — try again later.")
    if resp.status_code >= 400:
        raise ValueError(f"Pexels search failed (HTTP {resp.status_code}).")
    try:
        data = resp.json()
    except ValueError:
        raise ValueError("Pexels search failed: the reply could not be read.") from None
    hits: list[dict] = []
    for video in (data.get("videos") or []) if isinstance(data, dict) else []:
        if not isinstance(video, dict):
            continue
        files = [f for f in (video.get("video_files") or [])
                 if isinstance(f, dict) and f.get("file_type") == "video/mp4"
                 and str(f.get("link") or "").startswith("http")]
        if not files:
            continue
        files.sort(key=lambda f: (0 if (int(f.get("height") or 0) > int(f.get("width") or 0)) else 1,
                                  -int(f.get("height") or 0)))
        best = files[0]
        user = video.get("user") or {}
        hits.append({
            "provider": "pexels",
            "stock_id": str(video.get("id") or ""),
            "preview_url": str(video.get("image") or best.get("link") or ""),
            "download_url": str(best.get("link") or ""),
            "page_url": str(video.get("url") or ""),
            "author": str(user.get("name") or "Unknown"),
            "width": int(best.get("width") or 0),
            "height": int(best.get("height") or 0),
            "duration_sec": float(video.get("duration") or 0),
        })
    return _pick_options(hits, per_page)


def search_stock(keyword: str, per_page: int = OPTIONS_PER_SLOT) -> list[dict]:
    """Search the stock providers for one keyword (Pixabay first,
    Pexels second when configured). Returns up to ``per_page``
    options, or [] when nothing matches. Raises ValueError when NO
    provider is configured or every configured provider fails —
    a failed search never returns fake options."""
    keyword = (keyword or "").strip()
    if not keyword:
        return []
    pixabay_key = get_pixabay_api_key()
    pexels_key = get_pexels_api_key()
    if not pixabay_key and not pexels_key:
        raise ValueError(
            "No stock provider is configured yet — ask an admin to add a "
            "Pixabay API key (free from pixabay.com/api/docs).")
    options: list[dict] = []
    errors: list[str] = []
    if pixabay_key:
        try:
            options.extend(_search_pixabay(keyword, per_page, pixabay_key))
        except ValueError as e:
            errors.append(str(e))
    if len(options) < per_page and pexels_key:
        try:
            options.extend(_search_pexels(keyword, per_page, pexels_key))
        except ValueError as e:
            errors.append(str(e))
    if not options and errors:
        raise ValueError(errors[0])
    return _pick_options(options, per_page)


# --- search cache (per keyword, TTL from settings) ---------------------------

def _load_cache() -> dict:
    if CACHE_PATH.exists():
        try:
            with open(CACHE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("entries"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            return {"entries": {}}
    return {"entries": {}}


def _save_cache(cache: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CACHE_PATH)


def search_stock_cached(keyword: str, per_page: int = OPTIONS_PER_SLOT) -> tuple[list[dict], bool]:
    """(options, cached). A search inside the TTL returns the cached
    options with NO API call; otherwise the providers are searched
    and the result cached (including an empty result, so a keyword
    with no matches does not hammer the API)."""
    keyword = (keyword or "").strip().lower()
    if not keyword:
        return [], False
    ttl = get_settings()["cache_ttl_sec"]
    now = time.time()
    cache = _load_cache()
    entry = (cache.get("entries") or {}).get(keyword)
    if isinstance(entry, dict):
        try:
            searched_at = float(entry.get("searched_at") or 0)
        except (TypeError, ValueError):
            searched_at = 0
        if now - searched_at < ttl and isinstance(entry.get("options"), list):
            return [dict(o) for o in entry["options"]][:per_page], True
    options = search_stock(keyword, per_page)
    cache.setdefault("entries", {})[keyword] = {
        "searched_at": now, "options": [dict(o) for o in options]}
    _save_cache(cache)
    return options, False


# --- stock download (server-side, cached, ffprobe-verified) ------------------

def _ffprobe_ok(path: str) -> bool:
    """True when ffprobe sees a video stream in the file."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", path],
            capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return False
        data = json.loads(r.stdout or "{}")
        return any(s.get("codec_type") == "video" for s in data.get("streams", []))
    except (subprocess.SubprocessError, OSError, ValueError):
        return False


def stock_cache_path(option: dict) -> Path:
    """Where a stock option's downloaded file lives (reused across
    renders of the same clip — and across clips, since the file is
    the same stock video)."""
    provider = re.sub(r"[^a-z0-9]+", "", str(option.get("provider") or "stock").lower()) or "stock"
    stock_id = re.sub(r"[^A-Za-z0-9_-]+", "_", str(option.get("stock_id") or "unknown")) or "unknown"
    return CACHE_DIR / f"{provider}_{stock_id}.mp4"


def download_stock(option: dict) -> str:
    """Download a stock option server-side into the cache dir and
    return its local path. A cached, ffprobe-valid file is reused
    with no download. Raises ValueError when the download fails or
    the file is not a real video — the caller skips that slot
    instead of failing the render."""
    if not isinstance(option, dict):
        raise ValueError("No stock video was chosen for this slot.")
    url = str(option.get("download_url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("The chosen stock video has no download link.")
    path = stock_cache_path(option)
    if path.exists() and path.stat().st_size > 0 and _ffprobe_ok(str(path)):
        return str(path)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        with _http_client_for(url, timeout_s=120.0) as client:
            with client.stream("GET", url, follow_redirects=True) as resp:
                if resp.status_code >= 400:
                    raise ValueError(f"Stock download failed (HTTP {resp.status_code}).")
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
        raise ValueError(f"Stock download failed: {e}") from e
    if not tmp.exists() or tmp.stat().st_size <= 0 or not _ffprobe_ok(str(tmp)):
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ValueError("The downloaded stock file is not a real video.")
    os.replace(tmp, path)
    return str(path)


# --- B-roll store --------------------------------------------------------------

def default_record(clip_id: str) -> dict:
    return {"clip_id": clip_id, "enabled": False, "slots": [],
            "suggestions_source": None, "transcript_hash": None,
            "created_at": None, "updated_at": None}


def _load_store() -> dict:
    if BROLL_PATH.exists():
        try:
            with open(BROLL_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("clips"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            return {"clips": {}}
    return {"clips": {}}


def _save_store(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = BROLL_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2, ensure_ascii=False)
    os.replace(tmp, BROLL_PATH)


def get_record(clip_id: str) -> dict:
    """The clip's B-roll record, or the default (enabled False, no
    slots) when nothing is stored yet."""
    entry = _load_store()["clips"].get(clip_id)
    if isinstance(entry, dict):
        record = default_record(clip_id)
        record.update(entry)
        record["clip_id"] = clip_id
        return record
    return default_record(clip_id)


def save_record(record: dict) -> dict:
    """Persist a B-roll record. Returns the stored record."""
    store = _load_store()
    stored = dict(record)
    stored["updated_at"] = _now_iso()
    if not stored.get("created_at"):
        stored["created_at"] = stored["updated_at"]
    store.setdefault("clips", {})[record["clip_id"]] = stored
    _save_store(store)
    return stored


def set_enabled(clip_id: str, enabled: bool) -> dict:
    """Turn B-roll on/off for a clip. Turning it off keeps the saved
    slots (re-enabling restores them)."""
    record = get_record(clip_id)
    record["enabled"] = bool(enabled)
    return save_record(record)


def _find_slot(record: dict, slot_id: str) -> dict | None:
    for slot in (record.get("slots") or []):
        if str(slot.get("id") or "") == str(slot_id or ""):
            return slot
    return None


def choose_option(clip_id: str, slot_id: str, option_index: int) -> dict:
    """Pick one of a slot's options (validates the index). Sets the
    slot to "chosen" with the full option (source/author/URL) stored.
    Raises ValueError on a bad slot, a removed slot or a bad index."""
    record = get_record(clip_id)
    slot = _find_slot(record, slot_id)
    if slot is None:
        raise ValueError(f"No B-roll slot {slot_id} exists for this clip.")
    if (slot.get("status") or "") == "removed":
        raise ValueError("That B-roll slot was removed — suggest B-roll again to get a new one.")
    if (slot.get("status") or "") == "skipped_no_result":
        raise ValueError("That moment has no stock video to pick from — it keeps the original footage.")
    options = slot.get("options") or []
    try:
        idx = int(option_index)
    except (TypeError, ValueError):
        raise ValueError("Pick one of the suggested stock videos (option_index must be a number).") from None
    if idx < 0 or idx >= len(options):
        raise ValueError(f"There is no stock video {idx} for this moment — pick one of the {len(options)} shown.")
    slot["chosen_option"] = idx
    slot["chosen"] = dict(options[idx])
    slot["status"] = "chosen"
    return save_record(record)


def remove_slot(clip_id: str, slot_id: str) -> dict:
    """Remove a slot (status "removed"). The slot stays in the record
    so the user can see what was removed; a render ignores it."""
    record = get_record(clip_id)
    slot = _find_slot(record, slot_id)
    if slot is None:
        raise ValueError(f"No B-roll slot {slot_id} exists for this clip.")
    slot["status"] = "removed"
    slot["chosen_option"] = None
    slot["chosen"] = None
    return save_record(record)


def chosen_slots(record: dict) -> list[dict]:
    """Slots with status "chosen" and a chosen option — the only
    slots a render overlays."""
    out = []
    for slot in (record or {}).get("slots") or []:
        if (slot.get("status") or "") == "chosen" and slot.get("chosen"):
            out.append(slot)
    return out


def credit_line(option: dict) -> str:
    """The credit line the UI shows for a chosen option."""
    provider = str((option or {}).get("provider") or "").lower()
    name = LICENCE_NOTES.get(provider, {}).get("name") or provider.title() or "stock"
    return f"Video by {str((option or {}).get('author') or 'Unknown')} on {name}"


# --- the AI call ----------------------------------------------------------------

def transcript_hash(source_segments: list, clip_duration: float) -> str:
    """sha256 of the source segments JSON (start/end/text) + clip
    duration. A changed transcript changes the hash and re-suggests."""
    payload = {
        "segments": [
            {"start": round(float(s.get("start") or 0), 3),
             "end": round(float(s.get("end") or 0), 3),
             "text": str(s.get("text") or "").strip()}
            for s in (source_segments or [])
        ],
        "duration": round(float(clip_duration or 0), 3),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def build_prompt(source_segments: list, clip_duration: float,
                 max_slots: int, min_sec: float, max_sec: float) -> str:
    """ONE batched prompt: the transcript, numbered, with its
    timestamps for context. The model returns insert points only —
    timestamps are never taken from the model unvalidated (see
    parse_ai_suggestions)."""
    lines = []
    for i, seg in enumerate(source_segments, 1):
        lines.append(
            f"{i}. [{float(seg.get('start') or 0):.2f}s - {float(seg.get('end') or 0):.2f}s] "
            f"{str(seg.get('text') or '').strip()}")
    numbered = "\n".join(lines)
    return (
        f"This is the transcript of a short vertical video clip that is {clip_duration:.1f} seconds long. "
        f"Pick up to {max_slots} moments where a short stock-video insert (B-roll) would add something "
        f"the original footage does not show — for example a place, an object, an action or a feeling "
        f"named in the speech. Each insert must be {min_sec:g} to {max_sec:g} seconds long, start at or "
        f"after 0s, end at or before {clip_duration:.1f}s, and must not overlap another insert.\n"
        f"Return ONLY a JSON array of objects, one per insert, in time order, each with exactly these keys: "
        f"\"start\" (seconds, number), \"end\" (seconds, number), \"keyword\" (a short search phrase, 1-4 words, "
        f"for finding the stock video). Do not include any other text — just the JSON array.\n\n"
        f"{numbered}"
    )


def _strip_fences(text: str) -> str:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\\s*", "", text)
        text = re.sub(r"\\s*```$", "", text)
    return text.strip()


def _extract_json(text: str):
    """Parse the model's reply as JSON. A bare JSON array/object
    parses directly; prose around the JSON (e.g. "Here are the
    moments: [...]") is tolerated by decoding the first array or
    object found in the text. Only the WRAPPING is tolerated — the
    contents are still validated strictly by the caller. Raises
    ValueError when no JSON value can be found at all."""
    cleaned = _strip_fences(text)
    try:
        return json.loads(cleaned)
    except (json.JSONDecodeError, ValueError):
        pass
    for opener in ("[", "{"):
        idx = cleaned.find(opener)
        if idx < 0:
            continue
        try:
            data, _end = json.JSONDecoder().raw_decode(cleaned[idx:])
            return data
        except (json.JSONDecodeError, ValueError):
            continue
    raise ValueError(
        "The AI suggestions came back in a form we could not read — nothing was saved. Please try again.")


def parse_ai_suggestions(text: str, clip_duration: float,
                         min_sec: float, max_sec: float,
                         max_slots: int) -> list[dict]:
    """Parse the model's reply strictly: a JSON list of
    {start, end, keyword} objects (or {"slots": [...]}). Prose
    around the JSON is tolerated; the CONTENTS are not — each item
    must have a non-empty keyword and a time range inside the clip;
    a duration outside [min, max] is CLAMPED to the range (never
    invented from nothing — a slot that cannot fit is dropped, not
    moved). Overlapping slots keep the earliest only; at most
    max_slots are kept. Anything unparseable, or zero usable slots,
    raises ValueError with plain words — no partial or fake
    suggestion is ever stored."""
    try:
        data = _extract_json(text)
    except ValueError:
        raise ValueError(
            "The AI suggestions came back in a form we could not read — nothing was saved. Please try again.") from None
    if isinstance(data, dict):
        data = data.get("slots") or data.get("suggestions") or data.get("inserts")
    if not isinstance(data, list):
        raise ValueError(
            "The AI suggestions came back in a form we could not read — nothing was saved. Please try again.")
    if not data:
        raise ValueError(
            "The AI could not find a moment for B-roll in this clip — nothing was saved. Please try again.")
    duration = float(clip_duration or 0)
    if duration <= 0:
        raise ValueError("This clip has no duration — B-roll cannot be suggested.")
    out: list[dict] = []
    for i, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(
                f"The AI suggestion {i + 1} is not an object — nothing was saved. Please try again.")
        keyword = str(item.get("keyword") or "").strip()
        if not keyword:
            raise ValueError(
                f"The AI suggestion {i + 1} has no keyword — nothing was saved. Please try again.")
        if len(keyword) > 100:
            keyword = keyword[:100].strip()
        try:
            s = float(item["start"])
            e = float(item["end"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(
                f"The AI suggestion {i + 1} has no usable start/end time — nothing was saved. Please try again.") from None
        if s < 0 or s >= duration:
            continue  # a slot starting outside the clip is dropped, not moved
        e = min(e, duration)
        if e - s > max_sec:
            e = s + max_sec
        elif e - s < min_sec:
            e = s + min_sec
            if e > duration:
                continue  # cannot fit even the shortest insert — drop it
        if e - s < 0.1:
            continue
        out.append({"start": round(s, 2), "end": round(e, 2),
                    "keyword": keyword, "duration_sec": round(e - s, 2)})
    out.sort(key=lambda s: s["start"])
    kept: list[dict] = []
    for slot in out:
        if any(slot["start"] < k["end"] - 0.01 and slot["end"] > k["start"] + 0.01
               for k in kept):
            continue  # overlapping the slot already kept — keep the earliest
        kept.append(slot)
        if len(kept) >= max(1, int(max_slots)):
            break
    if not kept:
        raise ValueError(
            "The AI suggestions did not fit inside this clip — nothing was saved. Please try again.")
    return kept


def suggest_slots(clip_id: str, source_segments: list,
                  clip_duration: float) -> tuple[dict, bool]:
    """Return (record, cached). A stored record whose hash matches
    the current transcript is returned WITHOUT calling the AI or any
    stock provider; otherwise the AI is called ONCE, each keyword is
    searched (cached per keyword), and the new record is stored.
    Raises ValueError on any failure (AI error, bad reply, no stock
    provider) — nothing partial is stored. A slot with no stock
    result IS stored, as "skipped_no_result" with the plain
    skip_reason — that is a real answer, not a failure."""
    if not isinstance(source_segments, list) or not source_segments:
        raise ValueError("There is no transcript to suggest B-roll for on this clip.")
    settings = get_settings()
    h = transcript_hash(source_segments, clip_duration)
    existing = get_record(clip_id)
    if (existing.get("transcript_hash") == h and existing.get("slots")
            and existing.get("suggestions_source")):
        return existing, True
    from . import ai_providers as ai_providers_mod

    prompt = build_prompt(source_segments, clip_duration,
                          settings["max_slots"], settings["min_slot_sec"],
                          settings["max_slot_sec"])
    try:
        reply, _source, _usage = ai_providers_mod.generate_text_with_fallback(
            prompt, max_output_tokens=MAX_OUTPUT_TOKENS)
    except ValueError as e:
        raise ValueError(f"B-roll suggestions failed: {e}") from e
    if not (reply or "").strip():
        raise ValueError("B-roll suggestions failed: the AI provider returned an empty reply.")
    suggestions = parse_ai_suggestions(
        reply, clip_duration, settings["min_slot_sec"],
        settings["max_slot_sec"], settings["max_slots"])
    slots: list[dict] = []
    for sug in suggestions:
        options, _cached = search_stock_cached(sug["keyword"], OPTIONS_PER_SLOT)
        slot = {
            "id": f"slot_{uuid.uuid4().hex[:8]}",
            "start": sug["start"], "end": sug["end"],
            "keyword": sug["keyword"], "duration_sec": sug["duration_sec"],
            "status": "suggested" if options else "skipped_no_result",
            "options": options,
            "chosen_option": None,
            "chosen": None,
            "skip_reason": (None if options
                            else NO_RESULT_MESSAGE.format(keyword=sug["keyword"])),
        }
        slots.append(slot)
    now = _now_iso()
    record = {
        "clip_id": clip_id,
        "enabled": bool(existing.get("enabled")),
        "slots": slots,
        "suggestions_source": "ai",
        "transcript_hash": h,
        "created_at": existing.get("created_at") or now,
        "updated_at": now,
    }
    return save_record(record), False


# --- clip source ---------------------------------------------------------------

def get_clip_source(clip_id: str) -> tuple[str, dict, list[dict], float]:
    """(project_id, clip, clip-relative source segments, clip
    duration seconds) for a clip. Raises ValueError when the clip is
    unknown or has no transcript to suggest from."""
    from . import analysis as analysis_mod
    from . import render as render_mod

    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    analysis = analysis_mod.load_analysis(project_id) or {}
    segments = analysis.get("segments") or []
    clip_segments = render_mod.clip_segments(
        segments, float(clip.get("start") or 0), float(clip.get("end") or 0))
    if not clip_segments:
        raise ValueError("This clip has no transcript to suggest B-roll for.")
    duration = float(clip.get("end") or 0) - float(clip.get("start") or 0)
    if duration <= 0:
        raise ValueError("This clip has no duration.")
    return project_id, clip, clip_segments, duration


# --- jobs (queue-worker steps, same shape as translation / reframe) ----------

def trigger_broll_suggest(clip_id: str, user_email: str | None) -> dict:
    """Queue B-roll suggestions for one rendered clip. Returns
    {job, queue_position, clip} or raises ValueError (API maps to
    422). The worker checks the cache first — a cached suggestion
    finishes without any AI or stock call."""
    from . import progress as progress_mod
    from . import queue as queue_mod
    from . import render as render_mod

    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a rendered clip can get B-roll suggestions — this one did not finish rendering.")
    job = progress_mod.create_job(
        video_name=(clip.get("title") or clip_id),
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(clip.get("duration_sec") or 0),
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="broll_suggest",
    )
    progress_mod.JOBS[job["id"]]["broll_suggest"] = {
        "clip_id": clip_id, "project_id": project_id,
    }
    progress_mod._save()
    queue_pos = queue_mod.enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clip": clip}


def process_broll_suggest_job(job_id: str) -> None:
    """Queue-worker step: suggest B-roll insert points with real
    progress. Cache hit -> done with no AI or stock call. A failed
    AI/stock call fails the job with the real reason — never fake
    suggestions."""
    from . import progress as progress_mod

    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("broll_suggest") or {}
    clip_id = spec.get("clip_id")
    if not clip_id:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="B-roll stopped: the job has no clip.",
                                     error="B-roll job is missing its clip.")
        return
    progress_mod.report_progress(job_id, "analysing", stage_fraction=0.2,
                                 message="Finding moments for stock B-roll…",
                                 current_clip=1, total_clips=1)
    try:
        _pid, _clip, source_segments, clip_duration = get_clip_source(clip_id)
    except ValueError as e:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"B-roll stopped: {e}", error=str(e))
        return
    try:
        record, cached = suggest_slots(clip_id, source_segments, clip_duration)
    except ValueError as e:
        progress_mod.report_progress(job_id, "analysing", stage_fraction=1.0,
                                     message=f"B-roll suggestions failed: {e}", error=str(e)[:300])
        return
    skipped = sum(1 for s in (record.get("slots") or [])
                  if (s.get("status") or "") == "skipped_no_result")
    if cached:
        msg = "B-roll suggestions ready from the saved copy — no AI or stock call was needed."
    elif skipped:
        msg = (f"B-roll suggestions ready — {len(record.get('slots') or [])} moment(s) found, "
               f"{skipped} without a stock video (those keep the original footage).")
    else:
        msg = "B-roll suggestions ready — pick a stock video for each moment."
    progress_mod.report_progress(job_id, "analysing", stage_fraction=1.0,
                                 message=msg, current_clip=1, total_clips=1)
    progress_mod.mark_done(job_id, msg)


def trigger_broll_render(clip_id: str, user_email: str | None,
                         reservation_id: str | None = None) -> dict:
    """Queue a re-render of ONE rendered clip with the CHOSEN B-roll
    slots overlaid. Returns {job, queue_position, clip} or raises
    ValueError (API maps to 422). B-roll must be enabled for the clip
    and at least one slot chosen."""
    from . import progress as progress_mod
    from . import queue as queue_mod
    from . import render as render_mod

    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a rendered clip can be re-rendered — this one did not finish rendering.")
    record = get_record(clip_id)
    if not record.get("enabled"):
        raise ValueError("Turn B-roll on for this clip first — B-roll is off for this clip.")
    if not chosen_slots(record):
        raise ValueError("Pick a stock video for at least one B-roll moment first — nothing is chosen yet.")
    job = progress_mod.create_job(
        video_name=(clip.get("title") or clip_id),
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(clip.get("duration_sec") or 0),
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="broll_render",
    )
    progress_mod.JOBS[job["id"]]["broll_render"] = {
        "clip_id": clip_id, "project_id": project_id,
        "reservation_id": reservation_id,
    }
    progress_mod._save()
    queue_pos = queue_mod.enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clip": clip}


def process_broll_render_job(job_id: str) -> None:
    """Queue-worker step: re-render one clip with the CHOSEN B-roll
    slots overlaid. Renders to temp files; only on success replaces
    the clip's MP4 + SRT and updates the record (a "broll" marker
    with the slots used). A failure leaves the original clip
    untouched. NO re-transcribe, NO new AI/stock call — the stock
    files come from the server-side download cache (a download that
    fails now skips that slot instead of failing the render). The
    real render seconds are recorded in the safety budget
    (kind="rerender"); suggestion time is not."""
    import time as _time

    from . import progress as progress_mod
    from . import render as render_mod

    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("broll_render") or {}
    clip_id = spec.get("clip_id")
    project_id = spec.get("project_id")
    project = None
    try:
        from . import projects as projects_mod

        project = projects_mod.get_project(project_id) if project_id else None
    except Exception:  # noqa: BLE001
        project = None
    if project is None or not clip_id:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Re-render stopped: project or clip not found.",
                                     error="Project or clip not found.")
        return
    clips = render_mod._load_clips(project_id)
    clip = next((c for c in clips if c.get("id") == clip_id), None)
    if clip is None:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Re-render stopped: clip not found.",
                                     error="Clip not found.")
        return
    record = get_record(clip_id)
    chosen = chosen_slots(record)
    if not record.get("enabled") or not chosen:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Re-render stopped: B-roll is off or nothing is chosen for this clip.",
                                     error="B-roll is off or nothing is chosen for this clip.")
        return
    progress_mod.report_progress(job_id, "rendering", stage_fraction=0.2,
                                 message=f"Re-rendering '{clip.get('title') or clip_id}' with the chosen B-roll.",
                                 current_clip=1, total_clips=1)
    try:
        source_path = str(render_mod._source_path(project))
    except ValueError as e:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"Re-render stopped: {e}", error=str(e))
        return
    # Download (or reuse from the cache) each chosen stock file. A
    # file that cannot be downloaded or verified skips its slot —
    # the render still goes ahead with the slots that are ready.
    broll_inputs: list[dict] = []
    skipped_ids: list[str] = []
    for slot in chosen:
        try:
            local_path = download_stock(slot.get("chosen") or {})
        except ValueError:
            skipped_ids.append(str(slot.get("id") or ""))
            continue
        broll_inputs.append({"slot_id": str(slot.get("id") or ""),
                             "start": float(slot.get("start") or 0),
                             "end": float(slot.get("end") or 0),
                             "path": local_path})
    if not broll_inputs:
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=("Re-render stopped: none of the chosen stock videos "
                                              "could be downloaded — the original clip is unchanged."),
                                     error="None of the chosen stock videos could be downloaded.")
        return
    from . import analysis as analysis_mod
    from . import ratios as ratios_mod

    analysis = analysis_mod.load_analysis(project_id) or {}
    segments = analysis.get("segments") or []
    plan_slug = project.get("plan_slug") or "starter"
    try:
        from . import subscriptions as subscriptions_mod
        if job.get("user_email"):
            plan_slug = subscriptions_mod.effective_plan(job["user_email"]).slug
    except Exception:  # noqa: BLE001 — fall back to the recorded plan
        pass
    ratio = ratios_mod.get_ratio(clip.get("ratio") or "9:16") or ratios_mod.get_default_ratio()
    caption_code = clip.get("caption_code") or "en"
    # Captions stay exactly as the clip has them now: a stored
    # translation (if the clip was re-rendered with one) burns in
    # again, else the clip's edited caption lines, else the
    # transcript segments.
    caption_lines = clip.get("caption_lines")
    translation_lang = clip.get("caption_translation")
    if translation_lang:
        try:
            from . import translation as translation_mod

            trec = translation_mod.get_translation(clip_id, translation_lang)
            if trec is not None and (trec.get("status") or "") == "ready":
                caption_lines = [{
                    "start": float(s.get("start") or 0), "end": float(s.get("end") or 0),
                    "text": str(s.get("text") or ""), "words": [],
                } for s in (trec.get("segments") or [])]
        except Exception:  # noqa: BLE001 — fall back to the clip's lines
            pass
    # Framing stays as the clip has it: a non-centre reframe spec is
    # passed through so a B-roll re-render does not silently reset
    # the crop; the centre default is the plain old crop.
    reframe_spec = None
    try:
        from . import reframe as reframe_mod

        _spec = reframe_mod.get_spec(clip_id)
        if str((_spec or {}).get("mode") or "center") != "center":
            reframe_spec = _spec
    except Exception:  # noqa: BLE001 — no reframe spec, plain crop
        reframe_spec = None
    out_dir = render_mod.CLIPS_DIR / project_id
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = str(out_dir / f"{clip_id}.broll.mp4")
    tmp_ass = str(out_dir / f"{clip_id}.broll.ass")
    tmp_srt = str(out_dir / f"{clip_id}.broll.srt")
    orig_mp4 = str(out_dir / f"{clip_id}.mp4")
    orig_srt = str(out_dir / f"{clip_id}.srt")
    started = _time.monotonic()
    try:
        facts = render_mod.render_clip(
            source_path,
            {"start": float(clip.get("start") or 0), "end": float(clip.get("end") or 0),
             "title": clip.get("title") or clip_id},
            ratio, plan_slug, caption_code, segments, tmp_mp4, tmp_ass,
            user_email=job.get("user_email"),
            caption_lines=caption_lines,
            reframe=reframe_spec,
            broll=broll_inputs,
            # Phase 7 (§5.6): a workspace project's B-roll render
            # applies the WORKSPACE brand kit, never the member's
            # personal kit.
            workspace_id=(project or {}).get("workspace_id"),
        )
        # Fair-use safety limits: a B-roll re-render is a re-render
        # of the same clip — record its real render time so the
        # per-clip re-render cap and the render-seconds budget see
        # it. Suggestion (AI + stock search) time is NOT recorded.
        try:
            from . import usage_limits as _usage_mod

            _usage_mod.record_render(
                job.get("user_email") or "", project_id, clip_id,
                clip.get("title") or clip_id, _time.monotonic() - started,
                kind="rerender")
        except Exception:  # noqa: BLE001
            pass
    except Exception as e:  # noqa: BLE001 — a failed re-render must not touch the original
        for p in (tmp_mp4, tmp_ass, tmp_srt):
            try:
                os.remove(p)
            except OSError:
                pass
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Re-render failed: {e}", error=str(e)[:300])
        return
    os.replace(tmp_mp4, orig_mp4)
    if os.path.exists(tmp_srt):
        os.replace(tmp_srt, orig_srt)
    try:
        os.remove(tmp_ass)
    except OSError:
        pass
    used_ids = [b["slot_id"] for b in broll_inputs]
    for c in clips:
        if c.get("id") == clip_id:
            c["duration_sec"] = facts["duration_sec"]
            c["width"] = facts["width"]
            c["height"] = facts["height"]
            c["size_bytes"] = facts["size_bytes"]
            c["has_audio"] = facts["has_audio"]
            c["watermark_on"] = facts.get("watermark_on", c.get("watermark_on"))
            c["watermark_kind"] = facts.get("watermark_kind", c.get("watermark_kind"))
            c["caption_mode"] = facts.get("caption_mode", "sentence")
            c["caption_fallback"] = facts.get("caption_fallback", "")
            c["broll"] = {"enabled": True, "slots_used": used_ids,
                          "slots_skipped": sorted(set(skipped_ids)
                                                  | set(facts.get("broll_skipped") or []))}
            break
    render_mod._save_clips(project_id, clips)
    skipped_note = (f" ({len(skipped_ids)} chosen moment(s) skipped — the stock video could not be downloaded, "
                    f"so those moments keep the original footage.)" if skipped_ids else "")
    done_msg = (f"Re-rendered '{clip.get('title') or clip_id}' with B-roll "
                f"on {len(used_ids)} moment(s).{skipped_note}")
    progress_mod.report_progress(job_id, "subtitles", stage_fraction=1.0,
                                 message=done_msg, current_clip=1, total_clips=1)
    progress_mod.mark_done(job_id, done_msg)
