"""Publish a rendered clip as an Instagram Reel through the user's
OWN Instagram professional account (Phase 3, Graph API).

Flow: the clip file gets a short-lived signed URL (60 min, revoked
when the job finishes), Meta fetches it, the container is polled
until FINISHED, then it is published. The job is marked published
only when Meta returns a media id.

The connection record (connections.save_instagram) holds:
  ig_user_id, account_name, page_id (when linked via Facebook Login),
  access_token (long-lived user token, encrypted at rest).

Returns {video_id, url, privacy, actual_privacy} on success so the
publish-jobs worker can store it like every other platform; raises
ValueError with plain words on any failure. Never marks anything
published without Meta's confirmation.
"""
from __future__ import annotations

from pathlib import Path

from . import connections as connections_mod
from . import meta_graph as meta_graph_mod
from . import signed_urls as signed_urls_mod

MAX_CAPTION_LEN = 2200


def _signed_video_url(clip_path: str, base_url: str, ttl_minutes: int) -> tuple[str, str]:
    """Mint the signed URL Meta will fetch. Returns (url, token) so
    the caller can revoke the token when the job finishes."""
    minted = signed_urls_mod.mint(clip_path, ttl_minutes)
    base = str(base_url).rstrip("/")
    url = f"{base}/api/media/signed/{minted['token']}?exp={minted['exp']}&sig={minted['sig']}"
    return url, minted["token"]


def publish_reel_as_user(user_email: str, clip_path: str, caption: str,
                         base_url: str, ttl_minutes: int = 60) -> dict:
    """Publish one clip as a Reel to the user's own Instagram account.
    Raises ValueError with plain words when the account is not
    connected, the token is bad, or Meta refuses the post."""
    record = connections_mod.get_instagram_tokens(user_email)
    if not record:
        raise ValueError("Instagram is not connected — connect your Instagram account in Settings first.")
    ig_user_id = str(record.get("ig_user_id") or "")
    token = str(record.get("access_token") or "")
    if not ig_user_id or not token:
        raise ValueError("Instagram is not connected — connect your Instagram account in Settings first.")
    if len(caption) > MAX_CAPTION_LEN:
        raise ValueError(f"Caption is too long — Instagram allows {MAX_CAPTION_LEN} characters.")
    path = Path(clip_path)
    if not path.is_file():
        raise ValueError("The clip file is missing — render it again first.")
    video_url, url_token = _signed_video_url(str(path), base_url, ttl_minutes)
    try:
        result = meta_graph_mod.publish_instagram_reel(
            ig_user_id, token, video_url, caption)
    finally:
        # The signed URL dies the moment the publish attempt ends —
        # Meta has already fetched the video (or failed trying).
        signed_urls_mod.revoke(url_token)
    if not result.get("ok"):
        raise ValueError(str(result.get("error") or "Instagram refused the post."))
    return {
        "video_id": str(result.get("media_id") or ""),
        "url": str(result.get("url") or ""),
        "privacy": "public",
        "actual_privacy": "public",
        "container_id": str(result.get("container_id") or ""),
    }


def publish_reel_as_workspace(workspace_id: str, clip_path: str, caption: str,
                              base_url: str, ttl_minutes: int = 60) -> dict:
    """Publish one clip as a Reel to the WORKSPACE's Instagram
    account (its stored tokens + IG user id). Same rules as
    publish_reel_as_user. Never touches any member's personal
    Instagram account."""
    record = connections_mod.get_workspace_connection(workspace_id, "instagram")
    if not record:
        raise ValueError("Instagram is not connected for this workspace yet — connect the workspace's Instagram account first.")
    ig_user_id = str(record.get("ig_user_id") or "")
    token = str(record.get("access_token") or "")
    if not ig_user_id or not token:
        raise ValueError("Instagram is not connected for this workspace yet — connect the workspace's Instagram account first.")
    if len(caption) > MAX_CAPTION_LEN:
        raise ValueError(f"Caption is too long — Instagram allows {MAX_CAPTION_LEN} characters.")
    path = Path(clip_path)
    if not path.is_file():
        raise ValueError("The clip file is missing — render it again first.")
    video_url, url_token = _signed_video_url(str(path), base_url, ttl_minutes)
    try:
        result = meta_graph_mod.publish_instagram_reel(
            ig_user_id, token, video_url, caption)
    finally:
        # The signed URL dies the moment the publish attempt ends —
        # Meta has already fetched the video (or failed trying).
        signed_urls_mod.revoke(url_token)
    if not result.get("ok"):
        raise ValueError(str(result.get("error") or "Instagram refused the post."))
    return {
        "video_id": str(result.get("media_id") or ""),
        "url": str(result.get("url") or ""),
        "privacy": "public",
        "actual_privacy": "public",
        "container_id": str(result.get("container_id") or ""),
    }


def refresh_token_for_workspace(workspace_id: str) -> bool:
    """Refresh the workspace's long-lived Instagram token before it
    expires (60-day tokens). Returns True when a fresh token was
    saved to the workspace record. Never raises — a failed refresh
    means the next publish attempt re-connects the workspace."""
    try:
        from . import meta_oauth as meta_oauth_mod

        record = connections_mod.get_workspace_connection(workspace_id, "instagram")
        if not record or not record.get("access_token"):
            return False
        client = meta_oauth_mod.get_client()
        if not client.get("configured"):
            return False
        result = meta_graph_mod.exchange_long_lived_token(
            client["app_id"], client["app_secret"], str(record["access_token"]))
        if not result.get("ok"):
            return False
        connections_mod.update_workspace_connection(workspace_id, "instagram", {
            "access_token": str(result["access_token"]),
            "expires_at": int(__import__("time").time()) + int(result.get("expires_in") or 0),
        })
        return True
    except Exception:  # noqa: BLE001 - a failed refresh never breaks a publish
        return False


def refresh_token_for_user(user_email: str) -> bool:
    """Refresh the user's long-lived Instagram token before it
    expires (60-day tokens). Returns True when a fresh token was
    saved. Never raises — a failed refresh means the next publish
    attempt re-connects the user."""
    try:
        from . import meta_oauth as meta_oauth_mod

        record = connections_mod.get_instagram_tokens(user_email)
        if not record or not record.get("access_token"):
            return False
        client = meta_oauth_mod.get_client()
        if not client.get("configured"):
            return False
        result = meta_graph_mod.exchange_long_lived_token(
            client["app_id"], client["app_secret"], str(record["access_token"]))
        if not result.get("ok"):
            return False
        connections_mod.update_instagram_tokens(user_email, {
            "access_token": str(result["access_token"]),
            "expires_at": int(__import__("time").time()) + int(result.get("expires_in") or 0),
        })
        return True
    except Exception:  # noqa: BLE001 - a failed refresh never breaks a publish
        return False
