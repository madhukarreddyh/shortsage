"""Automated weekly home-page showcase.

The landing page shows a rotating set of the best clips (the clip
marquee) plus a scrolling row of the creators behind them. Everything
here is automatic — nobody picks clips by hand each week.

RULES (decided by the product owner, 2026-11-29):
- Week anchor: the week starts Monday 00:00 Asia/Kolkata. The
  current week's set is picked once, stored, and served all week.
- Best first: clips are ranked by virality score, highest first.
- No repeats while the pool is big enough: a clip featured in an
  earlier week is not picked again until every eligible clip has
  had a turn.
- Shortage fallback: when fewer fresh clips remain than a full
  week's set, the set is topped up from previously featured clips —
  the ones that have not been shown for the longest, highest score
  first. A week may therefore repeat older clips, but only when
  there is nothing fresh to show.
- Stock base: the five licensed Pexels demo clips are always in
  the pool, so the showcase is never empty — even before any real
  user has generated a clip.
- Real creators only: the creators row is built from the owners of
  the featured user clips. With zero featured creators the row is
  empty and the frontend hides it entirely — no fake names, no
  placeholder profiles, no invented counts.
- Consent: signup requires agreeing to the Terms of Service and
  Privacy Policy, and the policy states best clips may be shown on
  the home page. Clips are never sold and never used to train
  models. Banned users' clips are never featured.

Storage: one JSON file (``showcase.json``) in the app data dir,
holding the picked clip ids per week key. The file is append-only
in practice — past weeks are kept as a record for the admin view.
The data dir honours SHORTSAGE_SHOWCASE_DATA_DIR (tests isolate
it the same way other stores do).

The public response never contains owner emails — only a display
name per featured creator, and only for clips actually featured.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# The showcase shows five clips, matching the landing marquee's
# five unique cards.
WEEK_SIZE = 5

_data_dir = os.environ.get("SHORTSAGE_SHOWCASE_DATA_DIR")
DATA_DIR = Path(_data_dir) if _data_dir else Path(__file__).resolve().parent.parent / "data"
STORE_FILE = DATA_DIR / "showcase.json"


def _fmt_clock(seconds: float) -> str:
    """Seconds -> "M:SS" as the landing page shows durations."""
    total = int(seconds or 0)
    return f"{total // 60}:{total % 60:02d}"


def _fmt_range(start: float, end: float) -> str:
    """Start/end seconds -> "0:02 – 0:14" as the demo clips show."""
    return f"{_fmt_clock(start)} – {_fmt_clock(end)}"


# The five licensed Pexels demo clips, mirroring
# frontend/src/components/landing/clips.ts exactly (same ids,
# images, videos, scores, durations, emotions and captions).
# They are the permanent base of the pool and the fallback when
# no user clip exists yet. owner_email None = stock, not a user.
STOCK_CLIPS: list[dict] = [
    {
        "id": "stock-clip1",
        "title": "AI writes code faster than any human alive.",
        "score": 97,
        "duration_sec": 12.0,
        "start": 2.0,
        "end": 14.0,
        "emotion": "High Energy",
        "caption": "AI writes code faster than any human alive.",
        "source": "stock",
        "owner_email": None,
        "thumbnail_url": "/landing/clip1.jpg",
        "video_url": "/landing/clip1.mp4",
    },
    {
        "id": "stock-clip2",
        "title": "On SWE-bench Verified, AI coding jumped from 60% to nearly 100% in one year.",
        "score": 99,
        "duration_sec": 12.0,
        "start": 2.0,
        "end": 14.0,
        "emotion": "Surprise",
        "caption": "On SWE-bench Verified, AI coding jumped from 60% to nearly 100% in one year.",
        "source": "stock",
        "owner_email": None,
        "thumbnail_url": "/landing/clip2.jpg",
        "video_url": "/landing/clip2.mp4",
    },
    {
        "id": "stock-clip3",
        "title": "The first AI model that can reason like a scientist.",
        "score": 98,
        "duration_sec": 10.0,
        "start": 0.0,
        "end": 10.0,
        "emotion": "Curiosity",
        "caption": "The first AI model that can reason like a scientist.",
        "source": "stock",
        "owner_email": None,
        "thumbnail_url": "/landing/clip3.jpg",
        "video_url": "/landing/clip3.mp4",
    },
    {
        "id": "stock-clip4",
        "title": "Robots learned to walk, run, and dance this year.",
        "score": 96,
        "duration_sec": 10.0,
        "start": 0.0,
        "end": 10.0,
        "emotion": "Excitement",
        "caption": "Robots learned to walk, run, and dance this year.",
        "source": "stock",
        "owner_email": None,
        "thumbnail_url": "/landing/clip4.jpg",
        "video_url": "/landing/clip4.mp4",
    },
    {
        "id": "stock-clip5",
        "title": "The next decade belongs to those who build with AI.",
        "score": 98,
        "duration_sec": 13.0,
        "start": 0.0,
        "end": 13.0,
        "emotion": "Inspiring",
        "caption": "The next decade belongs to those who build with AI.",
        "source": "stock",
        "owner_email": None,
        "thumbnail_url": "/landing/clip5.jpg",
        "video_url": "/landing/clip5.mp4",
    },
]


def week_key_for(when: datetime | None = None) -> str:
    """Week key for a moment: the Monday (Asia/Kolkata) as YYYY-MM-DD.

    A Sunday belongs to the week that started the previous Monday;
    a Monday 00:00 IST starts the new week.
    """
    moment = when or datetime.now(timezone.utc)
    day = moment.astimezone(IST).date()
    monday = day - timedelta(days=day.weekday())
    return monday.isoformat()


def _load_store() -> dict:
    try:
        with open(STORE_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {"weeks": {}}
    if not isinstance(data, dict) or not isinstance(data.get("weeks"), dict):
        return {"weeks": {}}
    return data


def _save_store(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2, ensure_ascii=False)
    os.replace(tmp, STORE_FILE)


def _clip_sort_key(clip: dict) -> tuple:
    """Best first: highest score, then id for a stable order.

    Reads "score" (the pool's normalized field), falling back to
    a raw clip record's "virality_score", so pick_week accepts
    either shape."""
    score = clip.get("score")
    if not isinstance(score, (int, float)):
        score = clip.get("virality_score")
    score = score if isinstance(score, (int, float)) else 0
    return (-score, str(clip.get("id") or ""))


def pick_week(pool: list[dict], history: dict, week_key: str) -> list[dict]:
    """Pick this week's set from the pool, honouring the no-repeat rule.

    ``pool`` is every eligible clip (stock + user), each with at
    least ``id`` and a numeric ``score``. ``history`` maps earlier
    week keys to {"clip_ids": [...]}. Pure function — no I/O, so
    tests can drive it with fixtures.

    Fresh (never featured) clips go first, best score first. When
    fewer fresh clips remain than WEEK_SIZE, the set is topped up
    from previously featured clips, longest-unshown first, then
    best score first. A week never contains the same clip twice.
    """
    size = WEEK_SIZE
    # (week_key, clip_id) in the order they were featured, so the
    # longest-unshown clip sorts first on reuse.
    featured_order: list[tuple[str, str]] = []
    featured_ids: set[str] = set()
    for wk in sorted(history):
        if wk == week_key:
            continue
        for cid in (history[wk] or {}).get("clip_ids", []) or []:
            if cid not in featured_ids:
                featured_ids.add(cid)
                featured_order.append((wk, cid))
    reuse_rank = {cid: i for i, (_wk, cid) in enumerate(featured_order)}

    by_id = {str(c.get("id")): c for c in pool if c.get("id")}
    fresh = sorted(
        (c for c in pool if str(c.get("id")) not in featured_ids),
        key=_clip_sort_key,
    )
    picked = fresh[:size]
    if len(picked) < size:
        reuse = sorted(
            (by_id[cid] for cid in featured_ids if cid in by_id),
            key=lambda c: (reuse_rank.get(str(c.get("id")), 0), _clip_sort_key(c)),
        )
        for clip in reuse:
            if len(picked) >= size:
                break
            if clip not in picked:
                picked.append(clip)
    return picked


def build_user_pool() -> list[dict]:
    """Eligible real-user clips, best-score order irrelevant here.

    A clip is eligible when it is a finished render with a numeric
    virality score, its MP4 is on disk, and its owner is known and
    not banned. Clips without a score cannot be ranked as "best"
    and are skipped. Owner comes from the project record; a clip
    whose project is gone (or whose owner is unknown) is skipped —
    an unattributed clip must never be showcased.
    """
    from . import anticheat as anticheat_mod
    from . import projects as projects_mod
    from . import render as render_mod

    pool: list[dict] = []
    clips_dir = render_mod.CLIPS_DIR
    if not clips_dir.exists():
        return pool
    for path in sorted(clips_dir.glob("*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            continue
        project_id = data.get("project_id") or path.stem
        project = projects_mod.PROJECTS.get(project_id) or {}
        owner = (project.get("user_email") or "").strip().lower() or None
        if not owner:
            continue
        if anticheat_mod.is_banned(owner):
            continue
        for clip in data.get("clips", []) or []:
            if clip.get("status") != "done":
                continue
            score = clip.get("virality_score")
            if not isinstance(score, (int, float)):
                continue
            clip_id = str(clip.get("id") or "")
            if not clip_id:
                continue
            mp4 = clips_dir / project_id / f"{clip_id}.mp4"
            if not mp4.is_file():
                continue
            start = float(clip.get("start") or 0)
            end = float(clip.get("end") or start)
            duration = float(clip.get("duration_sec") or max(0.0, end - start))
            pool.append(
                {
                    "id": clip_id,
                    "title": str(clip.get("title") or "Untitled clip"),
                    "score": score,
                    "duration_sec": duration,
                    "start": start,
                    "end": end,
                    "emotion": "",
                    "caption": str(clip.get("title") or ""),
                    "source": "user",
                    "owner_email": owner,
                    "project_id": project_id,
                    "thumbnail_url": f"/api/showcase/clips/{clip_id}/thumbnail",
                    "video_url": f"/api/showcase/clips/{clip_id}/video",
                }
            )
    return pool


def build_pool() -> list[dict]:
    """The whole eligible pool: stock base + real-user clips."""
    return [dict(c) for c in STOCK_CLIPS] + build_user_pool()


def _public_clip(clip: dict) -> dict:
    """The clip shape the landing page renders (no owner email)."""
    duration_sec = float(clip.get("duration_sec") or 0)
    return {
        "id": str(clip.get("id")),
        "title": str(clip.get("title") or ""),
        "score": clip.get("score"),
        "duration": _fmt_clock(duration_sec),
        "duration_sec": duration_sec,
        "range": _fmt_range(
            float(clip.get("start") or 0), float(clip.get("end") or duration_sec)
        ),
        "emotion": str(clip.get("emotion") or ""),
        "caption": str(clip.get("caption") or clip.get("title") or ""),
        "source": str(clip.get("source") or "user"),
        "thumbnail_url": str(clip.get("thumbnail_url") or ""),
        "video_url": str(clip.get("video_url") or ""),
    }


def resolve_creator_name(email: str) -> str:
    """Display name for a featured creator — real data only.

    Prefer the connected YouTube channel name (the creator's own
    public name); otherwise the part of the email before the "@".
    Never an invented name.
    """
    try:
        from . import connections as connections_mod

        record = connections_mod.get_connection(email, "youtube")
        name = ((record or {}).get("account_name") or "").strip()
        if name:
            return name
    except Exception:
        pass
    return (email or "").split("@")[0].strip() or "Creator"


def _creator_platform(email: str) -> str | None:
    """"youtube" when the creator connected YouTube, else None."""
    try:
        from . import connections as connections_mod

        if connections_mod.get_connection(email, "youtube"):
            return "youtube"
    except Exception:
        pass
    return None


def creators_for(clips: list[dict]) -> list[dict]:
    """The creators row for a week's clips — real owners only.

    One card per distinct owner of a featured user clip, in the
    order their clips appear. No photo is stored for users, and no
    subscriber count is stored anywhere, so both stay null — the
    frontend shows initials and omits the count rather than
    inventing either. Empty when no user clip is featured.
    """
    creators: list[dict] = []
    seen: set[str] = set()
    for clip in clips:
        owner = (clip.get("owner_email") or "").strip().lower()
        if not owner or owner in seen:
            continue
        seen.add(owner)
        creators.append(
            {
                "name": resolve_creator_name(owner),
                "photo_url": None,
                "subscribers": None,
                "platform": _creator_platform(owner),
            }
        )
    return creators


def get_week(now: datetime | None = None) -> dict:
    """This week's picked set (stored on first call of the week).

    Returns {"week_key", "week_start", "clips": [internal dicts]}.
    A stored week is served as-is; a clip that has since been
    deleted simply drops out of the response, and when nothing of
    a stored week survives, the week is re-picked from the current
    pool and the stored ids are replaced.
    """
    week_key = week_key_for(now)
    store = _load_store()
    weeks = store.setdefault("weeks", {})
    pool = build_pool()
    by_id = {str(c.get("id")): c for c in pool}
    stored = weeks.get(week_key)
    if stored:
        clips = [by_id[cid] for cid in (stored.get("clip_ids") or []) if cid in by_id]
        if clips:
            return {"week_key": week_key, "week_start": week_key, "clips": clips}
    picked = pick_week(pool, weeks, week_key)
    weeks[week_key] = {
        "clip_ids": [str(c.get("id")) for c in picked],
        "created_at": int(datetime.now(timezone.utc).timestamp()),
    }
    _save_store(store)
    return {"week_key": week_key, "week_start": week_key, "clips": picked}


def public_week(now: datetime | None = None) -> dict:
    """The public API shape. Never raises — on any failure the
    stock-only week is served, so the landing page never breaks."""
    try:
        week = get_week(now)
        clips = week["clips"]
    except Exception:
        week = {"week_key": week_key_for(now), "week_start": week_key_for(now)}
        clips = [dict(c) for c in STOCK_CLIPS]
    return {
        "week_key": week["week_key"],
        "week_start": week["week_start"],
        "clips": [_public_clip(c) for c in clips],
        "creators": creators_for(clips),
    }


def get_history() -> list[dict]:
    """Stored weeks, newest first, for the admin read-only view."""
    store = _load_store()
    weeks = store.get("weeks", {})
    pool = {str(c.get("id")): c for c in build_pool()}
    out = []
    for week_key in sorted(weeks, reverse=True):
        ids = (weeks[week_key] or {}).get("clip_ids", []) or []
        out.append(
            {
                "week_key": week_key,
                "clip_ids": ids,
                "clips": [
                    {"id": cid, "title": str(pool[cid].get("title") or cid)}
                    for cid in ids
                    if cid in pool
                ],
            }
        )
    return out


def featured_clip_ids() -> set[str]:
    """Every clip id ever featured — the public media allowlist."""
    store = _load_store()
    ids: set[str] = set()
    for week in (store.get("weeks") or {}).values():
        ids.update((week or {}).get("clip_ids", []) or [])
    return ids
