"""Publish a rendered clip as a Facebook Reel to a Page the user
manages (Phase 3, Reels Publishing API).

Flow: start an upload session on /{page-id}/video_reels, send the
bytes to rupload.facebook.com (Authorization: OAuth <page-token>),
finish with video_state=PUBLISHED, then poll until Meta says the
Reel is ready. The job is marked published only when Meta confirms
it — a Reel still processing after the poll budget is reported as
"processing", never as published.

The connection record (connections.save_facebook) holds:
  page_id, page_name, page_token (encrypted at rest), plus the user
  token used to refresh it.

Returns {video_id, url, privacy, actual_privacy} on success; raises
ValueError with plain words on any failure.
"""
from __future__ import annotations

from pathlib import Path

from . import connections as connections_mod
from . import meta_graph as meta_graph_mod

MAX_CAPTION_LEN = 5000


def publish_reel_as_user(user_email: str, clip_path: str, caption: str,
                         page_id: str | None = None) -> dict:
    """Publish one clip as a Reel to the user's Facebook Page.
    page_id defaults to the Page saved on the connection. Raises
    ValueError with plain words when nothing is connected or Meta
    refuses the post."""
    record = connections_mod.get_facebook_tokens(user_email)
    if not record:
        raise ValueError("Facebook is not connected — connect your Facebook account in Settings first.")
    chosen_page = (page_id or "").strip() or str(record.get("page_id") or "")
    page_token = str(record.get("page_token") or "")
    if not chosen_page or not page_token:
        raise ValueError("Facebook is not connected — connect your Facebook account and pick a Page in Settings first.")
    if len(caption) > MAX_CAPTION_LEN:
        raise ValueError(f"Caption is too long — Facebook allows {MAX_CAPTION_LEN} characters.")
    path = Path(clip_path)
    if not path.is_file():
        raise ValueError("The clip file is missing — render it again first.")
    video_bytes = path.read_bytes()
    result = meta_graph_mod.publish_facebook_reel(
        chosen_page, page_token, video_bytes, caption)
    if not result.get("ok"):
        raise ValueError(str(result.get("error") or "Facebook refused the post."))
    return {
        "video_id": str(result.get("video_id") or ""),
        "url": str(result.get("url") or ""),
        "privacy": "public",
        "actual_privacy": "public",
        "processing": bool(result.get("processing")),
    }


def publish_reel_as_workspace(workspace_id: str, clip_path: str, caption: str,
                              page_id: str | None = None) -> dict:
    """Publish one clip as a Reel to the WORKSPACE's Facebook Page
    (its stored Page token). page_id defaults to the Page saved on
    the workspace connection. Same rules as publish_reel_as_user.
    Never touches any member's personal Facebook account."""
    record = connections_mod.get_workspace_connection(workspace_id, "facebook")
    if not record:
        raise ValueError("Facebook is not connected for this workspace yet — connect the workspace's Facebook account first.")
    chosen_page = (page_id or "").strip() or str(record.get("page_id") or "")
    page_token = str(record.get("page_token") or "")
    if not chosen_page or not page_token:
        raise ValueError("Facebook is not connected for this workspace yet — connect the workspace's Facebook account and pick a Page first.")
    if len(caption) > MAX_CAPTION_LEN:
        raise ValueError(f"Caption is too long — Facebook allows {MAX_CAPTION_LEN} characters.")
    path = Path(clip_path)
    if not path.is_file():
        raise ValueError("The clip file is missing — render it again first.")
    video_bytes = path.read_bytes()
    result = meta_graph_mod.publish_facebook_reel(
        chosen_page, page_token, video_bytes, caption)
    if not result.get("ok"):
        raise ValueError(str(result.get("error") or "Facebook refused the post."))
    return {
        "video_id": str(result.get("video_id") or ""),
        "url": str(result.get("url") or ""),
        "privacy": "public",
        "actual_privacy": "public",
        "processing": bool(result.get("processing")),
    }


def refresh_page_token_for_workspace(workspace_id: str) -> bool:
    """Refresh the workspace's long-lived user token, then re-fetch
    the Page token for the saved Page (Page tokens follow the user
    token). Returns True when a fresh Page token was saved to the
    workspace record. Never raises."""
    try:
        from . import meta_oauth as meta_oauth_mod

        record = connections_mod.get_workspace_connection(workspace_id, "facebook")
        if not record or not record.get("access_token"):
            return False
        client = meta_oauth_mod.get_client()
        if not client.get("configured"):
            return False
        result = meta_graph_mod.exchange_long_lived_token(
            client["app_id"], client["app_secret"], str(record["access_token"]))
        if not result.get("ok"):
            return False
        user_token = str(result["access_token"])
        pages = meta_graph_mod.list_pages(user_token)
        if not pages.get("ok"):
            return False
        page_id = str(record.get("page_id") or "")
        page = next((p for p in pages["pages"] if p["id"] == page_id), None)
        if page is None and pages["pages"]:
            page = pages["pages"][0]
        if page is None:
            return False
        connections_mod.update_workspace_connection(workspace_id, "facebook", {
            "access_token": user_token,
            "expires_at": int(__import__("time").time()) + int(result.get("expires_in") or 0),
            "page_token": str(page.get("access_token") or ""),
            "page_id": str(page.get("id") or ""),
            "page_name": str(page.get("name") or ""),
        })
        return True
    except Exception:  # noqa: BLE001 - a failed refresh never breaks a publish
        return False


def refresh_page_token_for_user(user_email: str) -> bool:
    """Refresh the user's long-lived user token, then re-fetch the
    Page token for the saved Page (Page tokens follow the user token).
    Returns True when a fresh Page token was saved. Never raises."""
    try:
        from . import meta_oauth as meta_oauth_mod

        record = connections_mod.get_facebook_tokens(user_email)
        if not record or not record.get("access_token"):
            return False
        client = meta_oauth_mod.get_client()
        if not client.get("configured"):
            return False
        result = meta_graph_mod.exchange_long_lived_token(
            client["app_id"], client["app_secret"], str(record["access_token"]))
        if not result.get("ok"):
            return False
        user_token = str(result["access_token"])
        pages = meta_graph_mod.list_pages(user_token)
        if not pages.get("ok"):
            return False
        page_id = str(record.get("page_id") or "")
        page = next((p for p in pages["pages"] if p["id"] == page_id), None)
        if page is None and pages["pages"]:
            page = pages["pages"][0]
        if page is None:
            return False
        connections_mod.update_facebook_tokens(user_email, {
            "access_token": user_token,
            "expires_at": int(__import__("time").time()) + int(result.get("expires_in") or 0),
            "page_token": str(page.get("access_token") or ""),
            "page_id": str(page.get("id") or ""),
            "page_name": str(page.get("name") or ""),
        })
        return True
    except Exception:  # noqa: BLE001 - a failed refresh never breaks a publish
        return False
