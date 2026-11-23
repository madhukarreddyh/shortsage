"""Publish a rendered ShortSage clip as an Instagram Reel.

Uses the linked Instagram account through ``instagram-cli`` (the same
tool Muse uses for the user's own Instagram). One MP4 + a JPEG cover +
a caption posts a reel shared to the feed and profile grid.

Honest limits (from the connector docs):
- The account must be linked through Meta Accounts Center first; when
  nothing is linked this module reports "not connected" (501 upstream)
  instead of pretending to publish.
- Publishing asks for the user's own action: in ShortSage the user
  presses the Publish button for that clip with the account and caption
  shown — that press IS the request to post.
- Instagram enforces a daily publishing limit per account; a limit or
  platform error is returned honestly, never hidden.
- The CLI takes a local file under ~/workspace/ — ShortSage clips live
  under backend/data/clips/, which qualifies.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

INSTAGRAM_CLI = "/opt/hatch/bin/instagram-cli"
MAX_CAPTION_LEN = 2200
COVER_OFFSET_SEC = 1.2
PUBLISH_TIMEOUT_SEC = 600


def _run_cli(args: list[str], timeout: int = 120) -> dict:
    """Run instagram-cli with an arg list (never a shell string).

    Returns the parsed JSON on success, or {"ok": False, "error": ...}
    when the CLI fails, times out, or returns unparseable output.
    Never raises.
    """
    try:
        proc = subprocess.run(
            [INSTAGRAM_CLI, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        return {"ok": False, "error": "Instagram is not set up on this server (instagram-cli is missing)."}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "Instagram took too long to answer; nothing was confirmed published."}
    except Exception as exc:  # noqa: BLE001 - report, never raise
        return {"ok": False, "error": f"Instagram command failed: {exc}"}
    out = (proc.stdout or "").strip()
    if proc.returncode != 0:
        # The CLI prints JSON errors; keep the human-readable part.
        detail = (proc.stderr or out or f"instagram-cli exited {proc.returncode}").strip()
        return {"ok": False, "error": detail[:500]}
    if not out:
        return {"ok": False, "error": "Instagram answered with nothing."}
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return {"ok": False, "error": f"Instagram answered in a form I cannot read: {out[:200]}"}
    if isinstance(data, dict):
        return data
    return {"ok": False, "error": f"Unexpected Instagram answer: {out[:200]}"}


def list_accounts() -> list[dict]:
    """Linked Instagram accounts: [{user_fbid, username, is_professional}].

    Returns [] when nothing is linked or the command fails. Never raises.
    """
    data = _run_cli(["accounts"], timeout=60)
    accounts = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(accounts, list):
        return []
    cleaned = []
    for acc in accounts:
        if not isinstance(acc, dict):
            continue
        cleaned.append(
            {
                "user_fbid": str(acc.get("user_fbid", "")),
                "username": str(acc.get("username", "")),
                "is_professional": bool(acc.get("is_professional", False)),
            }
        )
    return [a for a in cleaned if a["user_fbid"] and a["username"]]


def is_connected() -> bool:
    """True when at least one Instagram account is linked."""
    return bool(list_accounts())


def make_cover(video_path: str, at_sec: float = COVER_OFFSET_SEC) -> str | None:
    """Render a JPEG cover frame from the clip (needed for video posts).

    Writes ``<video-stem>.cover.jpg`` next to the video. Returns the
    cover path, or None when ffmpeg cannot make one. Never raises.
    """
    src = Path(video_path)
    cover = src.with_name(f"{src.stem}.cover.jpg")
    try:
        proc = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", str(at_sec), "-i", str(src),
             "-frames:v", "1", "-q:v", "3", str(cover)],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except Exception:  # noqa: BLE001 - a missing cover is a 422, not a crash
        return None
    if proc.returncode != 0 or not cover.is_file() or cover.stat().st_size == 0:
        return None
    return str(cover)


def _find_url(result: dict) -> str:
    """Pull a post URL out of a post-feed result, whatever key it used."""
    for key in ("url", "permalink", "post_url", "media_url"):
        value = result.get(key)
        if isinstance(value, str) and value.startswith("http"):
            return value
    # Some results nest the media under "media" or "post".
    for key in ("media", "post"):
        nested = result.get(key)
        if isinstance(nested, dict):
            found = _find_url(nested)
            if found:
                return found
    return ""


def publish_reel(video_path: str, account_id: str, caption: str) -> dict:
    """Post one rendered clip as an Instagram Reel.

    Returns {"ok": True, "url": ..., "username": ...} on success, or
    {"ok": False, "error": ...} on any failure. Raises ValueError with
    plain words for the two states the API maps: not connected (the
    account is not linked) and bad input (caption too long / no cover).
    """
    if len(caption) > MAX_CAPTION_LEN:
        raise ValueError(f"Caption is too long — Instagram allows {MAX_CAPTION_LEN} characters.")
    accounts = list_accounts()
    account = next((a for a in accounts if a["user_fbid"] == str(account_id)), None)
    if account is None:
        if not accounts:
            raise ValueError("Instagram is not connected — link an account in Meta Accounts Center first.")
        raise ValueError("That Instagram account is not linked here.")
    cover = make_cover(video_path)
    if cover is None:
        raise ValueError("Could not make a cover image from this clip, so Instagram will not accept it.")
    result = _run_cli(
        ["post-feed", "--account-id", str(account_id),
         "--file", str(video_path), "--cover", cover,
         "--caption", caption],
        timeout=PUBLISH_TIMEOUT_SEC,
    )
    if not result.get("ok", True) and result.get("error"):
        # _run_cli already shaped the failure.
        return {"ok": False, "error": str(result["error"])[:500]}
    if isinstance(result, dict) and result.get("ok") is False:
        return {"ok": False, "error": str(result.get("error") or "Instagram refused the post.")[:500]}
    url = _find_url(result) if isinstance(result, dict) else ""
    return {
        "ok": True,
        "url": url,
        "username": account["username"],
        "post_id": str(result.get("post_id") or result.get("media_id") or ""),
    }
