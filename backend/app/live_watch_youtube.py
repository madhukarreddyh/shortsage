"""Live Watch YouTube Data API client (Phase 8A).

ALL Live Watch YouTube calls go through this module — never through
``youtube_publish.py``'s client. It is a separate client on purpose:
Live Watch is meant to run under a SEPARATE Google Cloud project from
normal Shorts uploads (spec §4.1), so an enforcement action against
Live Watch cannot take down publishing.

Credentials, in order:
1. ``LIVE_WATCH_GOOGLE_API_KEY`` — an API key from the separate
   Live Watch Google Cloud project (Data API calls only).
2. ``LIVE_WATCH_YOUTUBE_CLIENT_JSON`` — a separate OAuth client file
   (``{"client_id": ..., "client_secret": ...}``) from that project,
   used with the user's per-user refresh token from
   ``connections.get_youtube_tokens()``.
3. Fallback: the user's per-user OAuth token with the app's stored
   OAuth client (env ``YOUTUBE_CLIENT_ID`` / ``YOUTUBE_CLIENT_SECRET``
   or ``backend/data/youtube_client.json``). When this fallback is
   used a clear warning is logged: Live Watch is running on the main
   project's credentials, and the separate project is the deploy-time
   job. This module never imports ``youtube_publish`` — it reads the
   stored client file directly.

``LIVE_WATCH_YOUTUBE_BASE_URL`` (tests only): when set, calls go to
that base URL as plain HTTP (``{base}/youtube/v3/videos`` etc.)
instead of googleapis.com, so the test suite can run against a local
fake YouTube server and never touches the real API.

Quota costs (Google's calculator): ``videos.list`` = 1 unit,
``liveChatMessages.list`` = 5 units per page. Every call made here
is the caller's job to record in the quota ledger (live_watch.py).
"""
import json
import logging
import os
import urllib.parse
import urllib.request
from pathlib import Path

logger = logging.getLogger("shortsage.live_watch_youtube")

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
TOKEN_URL = "https://oauth2.googleapis.com/token"

_DATA_DIR = os.environ.get("SHORTSAGE_YOUTUBE_DATA_DIR")
_YT_DATA_DIR = Path(_DATA_DIR) if _DATA_DIR else Path(__file__).resolve().parent.parent / "data"


class LiveWatchYouTubeError(Exception):
    """A YouTube API failure. ``status`` is the HTTP status when known
    (404 = video/chat not found, 403 = quota or access)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _base_url() -> str | None:
    return os.environ.get("LIVE_WATCH_YOUTUBE_BASE_URL") or None


def _separate_client() -> dict | None:
    """The separate Live Watch OAuth client, if configured. Returns
    {client_id, client_secret} or None."""
    path = os.environ.get("LIVE_WATCH_YOUTUBE_CLIENT_JSON")
    if path:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            cid = str(data.get("client_id") or "")
            sec = str(data.get("client_secret") or "")
            if cid and sec:
                return {"client_id": cid, "client_secret": sec}
        except (OSError, ValueError):
            logger.warning("LIVE_WATCH_YOUTUBE_CLIENT_JSON unreadable: %s", path)
    return None


def _main_client() -> dict:
    """The app's stored OAuth client (fallback only — read directly
    from the file/env, never via youtube_publish)."""
    cid = os.environ.get("YOUTUBE_CLIENT_ID") or ""
    sec = os.environ.get("YOUTUBE_CLIENT_SECRET") or ""
    if not cid or not sec:
        try:
            data = json.loads((_YT_DATA_DIR / "youtube_client.json").read_text(encoding="utf-8"))
            cid = str(data.get("client_id") or "")
            sec = str(data.get("client_secret") or "")
        except (OSError, ValueError):
            pass
    return {"client_id": cid, "client_secret": sec}


def credential_mode(email: str) -> dict:
    """How this process would authenticate Data API calls for this
    user. Purely descriptive — no network, no secrets returned."""
    if _base_url():
        return {"mode": "test_base_url", "using_main_project": False,
                "detail": "Test base URL override is set; no Google credentials are used."}
    if os.environ.get("LIVE_WATCH_GOOGLE_API_KEY"):
        return {"mode": "api_key", "using_main_project": False,
                "detail": "Separate Live Watch API key (LIVE_WATCH_GOOGLE_API_KEY)."}
    if _separate_client():
        return {"mode": "oauth_separate_client", "using_main_project": False,
                "detail": "Separate Live Watch OAuth client (LIVE_WATCH_YOUTUBE_CLIENT_JSON)."}
    return {"mode": "oauth_main_project_fallback", "using_main_project": True,
            "detail": ("WARNING: Live Watch is running on the main project's "
                       "credentials — set LIVE_WATCH_GOOGLE_API_KEY or "
                       "LIVE_WATCH_YOUTUBE_CLIENT_JSON for the separate "
                       "Live Watch Google Cloud project at deploy time.")}


class LiveWatchYouTubeClient:
    """Thin client for the two Data API calls Live Watch needs in 8A:
    ``videos.list`` (liveness + channel info, 1 unit) and
    ``liveChatMessages.list`` (chat polling, 5 units/page)."""

    def __init__(self, email: str):
        self.email = (email or "").strip().lower()
        self.base_url = _base_url()

    # -- test-base-URL path (plain HTTP, no Google libraries) ----------
    def _http_get(self, path: str, params: dict) -> dict:
        url = self.base_url.rstrip("/") + path + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8"))
                msg = str(body.get("error", {}).get("message") or body.get("error") or e)
            except Exception:
                msg = f"YouTube request failed with HTTP {e.code}"
            raise LiveWatchYouTubeError(msg, status=e.code) from e
        except Exception as e:  # noqa: BLE001 - network failure is a plain error
            raise LiveWatchYouTubeError(f"YouTube request failed: {e}") from e

    # -- real Google path (googleapiclient, imported lazily) ------------
    def _service(self):
        """A youtube v3 service for this user. API key when set,
        else OAuth with the separate client, else the main-project
        fallback (with the warning logged)."""
        from googleapiclient.discovery import build

        api_key = os.environ.get("LIVE_WATCH_GOOGLE_API_KEY")
        if api_key:
            return build("youtube", "v3", developerKey=api_key)
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        from . import connections as connections_mod

        tokens = connections_mod.get_youtube_tokens(self.email)
        if not tokens or not tokens.get("refresh_token"):
            raise LiveWatchYouTubeError(
                "YouTube is not connected for your account — connect it in Settings first.")
        client = _separate_client()
        if client is None:
            logger.warning(
                "Live Watch for %s is running on the MAIN project's YouTube "
                "credentials (no LIVE_WATCH_GOOGLE_API_KEY or "
                "LIVE_WATCH_YOUTUBE_CLIENT_JSON set). Set up the separate "
                "Live Watch Google Cloud project at deploy time so an "
                "enforcement action against Live Watch cannot take down "
                "normal Shorts uploads.", self.email)
            client = _main_client()
        if not client.get("client_id") or not client.get("client_secret"):
            raise LiveWatchYouTubeError(
                "YouTube publishing is not set up yet — the admin needs to add the OAuth client first.")
        creds = Credentials(
            token=tokens.get("access_token") or None,
            refresh_token=tokens.get("refresh_token"),
            token_uri=TOKEN_URL,
            client_id=client["client_id"],
            client_secret=client["client_secret"],
            scopes=SCOPES,
        )
        if not creds.valid:
            try:
                creds.refresh(Request())
            except Exception as e:  # noqa: BLE001 - revoked/expired refresh token
                raise LiveWatchYouTubeError(
                    "Your YouTube connection expired or was revoked — disconnect and "
                    "connect it again in Settings.") from e
            connections_mod.update_youtube_tokens(self.email, {
                "access_token": creds.token or "",
                "expires_at": int(__import__("time").time()) + 3600,
            })
        return build("youtube", "v3", credentials=creds)

    @staticmethod
    def _http_error_to_live_watch(e: Exception) -> LiveWatchYouTubeError:
        status = getattr(getattr(e, "resp", None), "status", None)
        try:
            body = json.loads(e.content.decode("utf-8"))  # type: ignore[attr-defined]
            msg = str(body.get("error", {}).get("message") or e)
        except Exception:
            msg = str(e)
        return LiveWatchYouTubeError(msg, status=status)

    # -- public calls ----------------------------------------------------
    def videos_list(self, video_id: str) -> dict:
        """``videos.list`` for one video. Returns:
        {video_id, is_live, channel_id, channel_title, live_chat_id,
        actual_start_time, actual_end_time}. 1 unit. Raises
        LiveWatchYouTubeError (404 when the video does not exist)."""
        video_id = (video_id or "").strip()
        if not video_id:
            raise LiveWatchYouTubeError("A video id is required.")
        if self.base_url:
            data = self._http_get("/youtube/v3/videos", {
                "part": "liveStreamingDetails,snippet", "id": video_id})
            items = data.get("items") or []
            if not items:
                raise LiveWatchYouTubeError(f"Video not found: {video_id}.", status=404)
            return _parse_video(items[0], video_id)
        try:
            from googleapiclient.errors import HttpError

            resp = self._service().videos().list(
                part="liveStreamingDetails,snippet", id=video_id).execute()
        except LiveWatchYouTubeError:
            raise
        except Exception as e:  # noqa: BLE001 - googleapiclient HttpError + transport
            if e.__class__.__name__ == "HttpError":
                raise self._http_error_to_live_watch(e) from e
            raise LiveWatchYouTubeError(f"videos.list failed: {e}") from e
        items = resp.get("items") or []
        if not items:
            raise LiveWatchYouTubeError(f"Video not found: {video_id}.", status=404)
        return _parse_video(items[0], video_id)

    def channels_mine(self) -> dict:
        """``channels.list(mine=true)`` — the user's own channel id.
        1 unit. Used ONLY when auto-publish is requested, to decide
        whether the stream is the user's own channel (8C). Raises
        LiveWatchYouTubeError when the lookup fails — the caller then
        fails safe to drafts-only, never to publishing."""
        if self.base_url:
            data = self._http_get("/youtube/v3/channels",
                                  {"part": "id", "mine": "true"})
            items = data.get("items") or []
            if not items or not str(items[0].get("id") or ""):
                raise LiveWatchYouTubeError(
                    "Could not find your YouTube channel.", status=404)
            return {"channel_id": str(items[0].get("id"))}
        try:
            resp = self._service().channels().list(
                part="id", mine=True).execute()
        except LiveWatchYouTubeError:
            raise
        except Exception as e:  # noqa: BLE001
            if e.__class__.__name__ == "HttpError":
                raise self._http_error_to_live_watch(e) from e
            raise LiveWatchYouTubeError(f"channels.list failed: {e}") from e
        items = resp.get("items") or []
        if not items or not str(items[0].get("id") or ""):
            raise LiveWatchYouTubeError(
                "Could not find your YouTube channel.", status=404)
        return {"channel_id": str(items[0].get("id"))}

    def live_chat_messages(self, live_chat_id: str, page_token: str | None = None) -> dict:
        """``liveChatMessages.list`` for one page. Returns:
        {messages: [{id, author_id, author_name, text, published_at}],
        next_page_token, polling_interval_ms}. 5 units per page.
        Raises LiveWatchYouTubeError (404 when chat is gone/disabled)."""
        live_chat_id = (live_chat_id or "").strip()
        if not live_chat_id:
            raise LiveWatchYouTubeError("A live chat id is required.")
        if self.base_url:
            params = {"liveChatId": live_chat_id, "part": "snippet,authorDetails"}
            if page_token:
                params["pageToken"] = page_token
            data = self._http_get("/youtube/v3/liveChat/messages", params)
            return _parse_chat(data)
        try:
            resp = self._service().liveChatMessages().list(
                liveChatId=live_chat_id, part="snippet,authorDetails",
                pageToken=page_token).execute()
        except LiveWatchYouTubeError:
            raise
        except Exception as e:  # noqa: BLE001
            if e.__class__.__name__ == "HttpError":
                raise self._http_error_to_live_watch(e) from e
            raise LiveWatchYouTubeError(f"liveChatMessages.list failed: {e}") from e
        return _parse_chat(resp)


def _parse_video(item: dict, video_id: str) -> dict:
    snippet = item.get("snippet") or {}
    details = item.get("liveStreamingDetails") or {}
    is_live = (
        bool(details.get("activeLiveChatId"))
        or str(snippet.get("liveBroadcastContent") or "") == "live"
    ) and not details.get("actualEndTime")
    return {
        "video_id": video_id,
        "is_live": bool(is_live),
        "channel_id": str(snippet.get("channelId") or ""),
        "channel_title": str(snippet.get("channelTitle") or ""),
        "live_chat_id": str(details.get("activeLiveChatId") or ""),
        "actual_start_time": details.get("actualStartTime"),
        "actual_end_time": details.get("actualEndTime"),
    }


def _parse_chat(data: dict) -> dict:
    messages = []
    for item in data.get("items") or []:
        snippet = item.get("snippet") or {}
        author = item.get("authorDetails") or {}
        messages.append({
            "id": str(item.get("id") or ""),
            "author_id": str(author.get("channelId") or ""),
            "author_name": str(author.get("displayName") or ""),
            "text": str(snippet.get("displayMessage") or ""),
            "published_at": snippet.get("publishedAt"),
        })
    return {
        "messages": messages,
        "next_page_token": data.get("nextPageToken"),
        "polling_interval_ms": int(data.get("pollingIntervalMillis") or 10000),
    }


def get_client(email: str) -> LiveWatchYouTubeClient:
    """Build the Live Watch YouTube client for one user."""
    return LiveWatchYouTubeClient(email)
