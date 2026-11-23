"""Publish a rendered ShortSage clip as a Facebook Reel.

Uses the linked Facebook account through ``facebook-cli``:
- personal Reel: ``post create --message <caption> --file <video>``
  (one video, no other media, is a Reel on the personal profile)
- Page Reel: ``pages posts create --page-id <id> --text <caption>
  --privacy PUBLIC --file <video>`` (one MP4 on a Page is a Reel)

Honest limits (from the connector docs):
- No Facebook account linked -> "not connected" (501 upstream).
  ``facebook-cli me`` returns {} when nothing is linked.
- Page post text is at most 1,024 characters.
- On this VM a video over 100 MB is refused before posting.
- A receipt with post_id and state published confirms it; a
  "processing" video is reported as posted-but-processing, never as
  a finished public Reel until Facebook says so.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

FACEBOOK_CLI = "/opt/hatch/bin/facebook-cli"
MAX_VIDEO_BYTES = 100 * 1024 * 1024
MAX_PAGE_TEXT_LEN = 1024
PUBLISH_TIMEOUT_SEC = 600


def _run_cli(args: list[str], timeout: int = 120) -> dict:
    """Run facebook-cli with an arg list (never a shell string).

    Returns the parsed JSON on success, or {"ok": False, "error": ...}
    when the CLI fails, times out, or returns unparseable output.
    Never raises.
    """
    try:
        proc = subprocess.run(
            [FACEBOOK_CLI, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        return {"ok": False, "error": "Facebook is not set up on this server (facebook-cli is missing)."}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "Facebook took too long to answer; nothing was confirmed published."}
    except Exception as exc:  # noqa: BLE001 - report, never raise
        return {"ok": False, "error": f"Facebook command failed: {exc}"}
    out = (proc.stdout or "").strip()
    if proc.returncode != 0:
        detail = (proc.stderr or out or f"facebook-cli exited {proc.returncode}").strip()
        return {"ok": False, "error": detail[:500]}
    if not out:
        return {"ok": False, "error": "Facebook answered with nothing."}
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return {"ok": False, "error": f"Facebook answered in a form I cannot read: {out[:200]}"}
    if isinstance(data, dict):
        return data
    return {"ok": False, "error": f"Unexpected Facebook answer: {out[:200]}"}


def me() -> dict:
    """The linked Facebook user ({name, fb_user_id}) or {} when none."""
    data = _run_cli(["me"], timeout=60)
    if isinstance(data, dict) and data.get("fb_user_id"):
        return {"name": str(data.get("name") or ""), "fb_user_id": str(data["fb_user_id"])}
    return {}


def list_pages() -> list[dict]:
    """Pages the user manages: [{id, name}]. [] when none / not linked."""
    data = _run_cli(["pages", "list"], timeout=60)
    pages = data.get("pages") if isinstance(data, dict) else None
    if pages is None:
        # Some versions return the list at the top level.
        pages = data.get("data") if isinstance(data, dict) else None
    if not isinstance(pages, list):
        return []
    cleaned = []
    for page in pages:
        if not isinstance(page, dict):
            continue
        pid = page.get("id") or page.get("page_id")
        name = page.get("name") or page.get("title") or ""
        if pid:
            cleaned.append({"id": str(pid), "name": str(name)})
    return cleaned


def is_connected() -> bool:
    """True when a Facebook account is linked."""
    return bool(me())


def status() -> dict:
    """{connected, name, pages} — what the publish UI needs."""
    user = me()
    return {
        "connected": bool(user),
        "name": user.get("name", ""),
        "pages": list_pages() if user else [],
    }


def publish_reel(video_path: str, destination: str, caption: str) -> dict:
    """Post one rendered clip as a Facebook Reel.

    destination "personal" posts to the profile; any other value must
    be a Page id from list_pages(). Returns {"ok": True, ...} on a
    confirmed post (or a processing video, flagged honestly), or
    {"ok": False, "error": ...}. Raises ValueError for not-connected,
    an unknown destination, over-long Page text, or an over-size video.
    """
    user = me()
    if not user:
        raise ValueError("Facebook is not connected — link the account in Meta Accounts Center first.")
    src = Path(video_path)
    if src.is_file() and src.stat().st_size > MAX_VIDEO_BYTES:
        raise ValueError("This clip is over 100 MB, so Facebook will not accept it as a Reel.")
    if destination in ("", "personal"):
        args = ["post", "create", "--message", caption, "--file", str(video_path)]
        dest_name = user.get("name") or "your profile"
    else:
        pages = list_pages()
        page = next((p for p in pages if p["id"] == str(destination)), None)
        if page is None:
            raise ValueError("That Facebook Page is not one you manage here.")
        if len(caption) > MAX_PAGE_TEXT_LEN:
            raise ValueError(f"Page posts allow {MAX_PAGE_TEXT_LEN} characters of text.")
        args = ["pages", "posts", "create", "--page-id", str(destination),
                "--text", caption, "--privacy", "PUBLIC", "--file", str(video_path)]
        dest_name = page["name"] or "the Page"
    result = _run_cli(args, timeout=PUBLISH_TIMEOUT_SEC)
    if isinstance(result, dict) and result.get("ok") is False:
        return {"ok": False, "error": str(result.get("error") or "Facebook refused the post.")[:500]}
    if not isinstance(result, dict):
        return {"ok": False, "error": "Facebook answered in a form I cannot read."}
    state = str(result.get("state") or "")
    post_id = str(result.get("post_id") or result.get("story_id") or "")
    url = str(result.get("post_url") or result.get("url") or "")
    if state and state not in ("published", "processing"):
        return {"ok": False, "error": f"Facebook did not publish it (state: {state})."[:500]}
    if not post_id and not url and state != "processing":
        return {"ok": False, "error": "Facebook gave no post id or link back, so the post is unconfirmed."}
    return {
        "ok": True,
        "url": url,
        "post_id": post_id,
        "state": state or "published",
        "destination": dest_name,
        "processing": state == "processing",
    }
