"""Publish rendered clips to TikTok (Opus-style direct posting).

Flow (one-time setup, needs the user's TikTok developer account):
1. Admin stores the TikTok OAuth client (client key + client secret
   from the "ShortSage" app at developers.tiktok.com) via
   POST /api/admin/publish/tiktok/client — or the env vars
   TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET.
2. Admin opens GET /api/publish/tiktok/auth-url, signs in with the
   TikTok account, grants the video.publish scope, and copies the
   ``code`` from the redirect address bar (localhost does not load —
   the code is in the URL). The same redirect URI must be registered
   in the TikTok console (Login Kit -> Redirect URIs).
3. Admin posts the code to POST /api/publish/tiktok/exchange; the
   refresh token is stored in data/tiktok_oauth.json (0600,
   gitignored). The access token refreshes itself from then on.
4. POST /api/clips/{id}/publish/tiktok uploads the rendered MP4
   (chunked PUT) as a Direct Post. Default privacy is SELF_ONLY
   ("Only me") — the app never publishes publicly without the user
   picking it.

Per-user flow (same OAuth, tokens stored per user): exchange_code_for_user
+ publish_video_as_user, backed by connections.save_tiktok. The
Settings page does not yet offer a TikTok connect button (only YouTube
has one there); the /api/connections/tiktok/* endpoints exist for it.

API facts (TikTok for Developers, Content Posting API v2 — verified
2026-11-22 from developers.tiktok.com):
- Direct Post init: POST https://open.tiktokapis.com/v2/post/publish/video/init/
  scope video.publish; 6 requests/min per user access_token.
- Body: post_info {title (max 2200 UTF-16 runes), privacy_level
  (PUBLIC_TO_EVERYONE | MUTUAL_FOLLOW_FRIENDS | FOLLOWER_OF_CREATOR |
  SELF_ONLY), disable_duet, disable_stitch, disable_comment,
  video_cover_timestamp_ms, brand_content_toggle, brand_organic_toggle,
  is_aigc}, source_info {source: FILE_UPLOAD, video_size, chunk_size,
  total_chunk_count}. Returns data.publish_id + data.upload_url
  (upload_url valid 1 hour).
- Chunked upload: PUT the whole upload_url (query params included),
  Content-Type video/mp4 (or quicktime/webm), Content-Length, and
  Content-Range "bytes FIRST-LAST/TOTAL". Media Transfer Guide: each
  chunk 5-64 MB except the final chunk (up to 128 MB); videos under
  5 MB go as one chunk with chunk_size equal to the whole file.
- Status: POST https://open.tiktokapis.com/v2/post/publish/status/fetch/
  body {publish_id}; 30 requests/min. data.status is PROCESSING_UPLOAD,
  PROCESSING_DOWNLOAD, SEND_TO_USER_INBOX, PUBLISH_COMPLETE or FAILED
  (with fail_reason); publicaly_available_post_id is returned only for
  posts published for public viewership.
- Video limits: MP4 (recommended) / WebM / MOV; H.264 (recommended) /
  H.265 / VP8 / VP9; 23-60 fps; 360-4096 px per side; at most 4 GB;
  longest a developer can send is 10 minutes (all creators can post
  3 minutes, some 5 or 10). ShortSage clips are at most 120 s, so
  duration is never the binding limit here.
- OAuth: authorize at https://www.tiktok.com/v2/auth/authorize/
  (client_key, scope, response_type=code, redirect_uri); token at
  POST https://open.tiktokapis.com/v2/oauth/token/ (form-urlencoded:
  client_key, client_secret, code, grant_type=authorization_code,
  redirect_uri). Access token lasts 24 h, refresh token 365 days;
  the auth code is one-time use and expires in 5 minutes.
- Honest limits: unaudited clients are restricted to private viewing
  mode (TikTok: "All content posted by unaudited clients will be
  restricted to private viewing mode"), so SELF_ONLY is the only safe
  default until the app passes TikTok's audit. A post is only truly
  "published" when status/fetch says PUBLISH_COMPLETE — an accepted
  init or a finished upload is not a published post.

No real upload happens without stored tokens — the endpoint returns
501 "TikTok is not connected yet" instead of faking a publish. The
client secret is write-only: no GET ever returns it.
"""
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from app.connections import DATA_DIR as _CONNECTIONS_DATA_DIR
from app.connections import decrypt_token, encrypt_token

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_TIKTOK_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
CLIENT_PATH = DATA_DIR / "tiktok_client.json"
OAUTH_PATH = DATA_DIR / "tiktok_oauth.json"

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"
STATUS_URL = "https://open.tiktokapis.com/v2/post/publish/status/fetch/"
USER_INFO_URL = "https://open.tiktokapis.com/v2/user/info/"
CREATOR_INFO_URL = "https://open.tiktokapis.com/v2/post/publish/creator_info/query/"

# Direct Post needs video.publish. video.upload is the app's other
# Content Posting API scope (draft/inbox uploads); user.info.basic lets
# us read the connected account's display name. If TikTok rejects the
# consent for a scope, that scope must be enabled in the TikTok console
# (Content Posting API) first.
SCOPES = ["user.info.basic", "video.upload", "video.publish"]
SCOPE = ",".join(SCOPES)
# Desktop-style flow, mirroring YouTube: the user copies the code out
# of the redirect URL. Register this exact URI in the TikTok console
# (Login Kit -> Redirect URIs) or the consent page refuses it.
REDIRECT_URI = "http://localhost"

PRIVACY_OPTIONS = ("SELF_ONLY", "PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR")
DEFAULT_PRIVACY = "SELF_ONLY"
MAX_TITLE_UTF16 = 2200
# Media Transfer Guide: chunks 5-64 MB, final chunk up to 128 MB;
# videos under 5 MB go as a single chunk. 10 MB matches TikTok's own
# init example (chunk_size 10000000).
CHUNK_SIZE = 10_000_000
MIN_SINGLE_CHUNK = 5 * 1024 * 1024
MAX_VIDEO_BYTES = 4 * 1024 * 1024 * 1024  # 4 GB, per the docs
# Status polling after the upload: 30 polls x 5 s = 150 s. TikTok
# usually finishes in 30 s-2 min; if it is still processing after the
# budget, publish_video returns status "processing" honestly instead
# of pretending the post is live.
STATUS_POLLS = 30
STATUS_POLL_SEC = 5


def _load_json(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_json_0600(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def get_client() -> dict:
    """OAuth client key/secret: env first, else the stored file."""
    client_key = (os.getenv("TIKTOK_CLIENT_KEY") or "").strip()
    client_secret = (os.getenv("TIKTOK_CLIENT_SECRET") or "").strip()
    if client_key and client_secret:
        return {"client_key": client_key, "client_secret": client_secret}
    stored = _load_json(CLIENT_PATH)
    stored_secret = str(stored.get("client_secret") or "")
    try:
        client_secret = decrypt_token(stored_secret, _CONNECTIONS_DATA_DIR)
    except Exception:  # noqa: BLE001 — a bad record decrypts to '' (re-save)
        client_secret = ""
    return {
        "client_key": str(stored.get("client_key") or "").strip(),
        "client_secret": client_secret,
    }


def set_client(client_key: str, client_secret: str) -> dict:
    """Store the TikTok OAuth client. Raises ValueError for empty values."""
    clean_key = (client_key or "").strip()
    clean_secret = (client_secret or "").strip()
    if not clean_key or not clean_secret:
        raise ValueError("Both client_key and client_secret are required.")
    _save_json_0600(CLIENT_PATH, {
        "client_key": clean_key,
        "client_secret": encrypt_token(clean_secret, _CONNECTIONS_DATA_DIR)})
    return {"client_key": clean_key}


def build_auth_url() -> str:
    """TikTok consent URL for the video.publish scope. Raises
    ValueError when no OAuth client is stored yet."""
    client = get_client()
    if not client["client_key"]:
        raise ValueError("TikTok publishing is not set up yet — the admin needs to add the client key and secret first.")
    params = {
        "client_key": client["client_key"],
        "scope": SCOPE,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def _utf16_len(text: str) -> int:
    """Length in UTF-16 code units — how TikTok counts the 2200 limit
    (an emoji counts 2, a plain letter counts 1)."""
    return len((text or "").encode("utf-16-le")) // 2


def _chunk_plan(file_size: int) -> tuple[int, int]:
    """(chunk_size, total_chunk_count) for a file, per the Media
    Transfer Guide: under 5 MB goes as one chunk whose size is the
    whole file; otherwise 10 MB chunks (5-64 MB each, final chunk
    holds the remainder)."""
    if file_size <= MIN_SINGLE_CHUNK:
        return file_size, 1
    return CHUNK_SIZE, math.ceil(file_size / CHUNK_SIZE)


def _chunk_ranges(file_size: int, chunk_size: int) -> list[tuple[int, int]]:
    """(start, end_inclusive) byte ranges for each chunk."""
    ranges = []
    start = 0
    while start < file_size:
        end = min(start + chunk_size, file_size) - 1
        ranges.append((start, end))
        start = end + 1
    return ranges


def _error_message(data: dict, http_status: int) -> str:
    """Turn a TikTok error body into plain words. Never raises."""
    error = data.get("error") if isinstance(data, dict) else None
    code = str((error or {}).get("code") or "")
    message = str((error or {}).get("message") or "").strip()
    # Specific codes first: scope_not_authorized also arrives as HTTP
    # 401, so it must be checked before the generic 401 fallback.
    if code == "scope_not_authorized":
        return "TikTok refused — the account did not grant the video publishing permission. Connect again and approve it."
    if code == "access_token_invalid" or http_status == 401:
        return "The TikTok connection expired or was revoked — connect the TikTok account again."
    if code == "unaudited_client_can_only_post_to_private_accounts":
        return "TikTok refused — this app is not audited yet, so TikTok only allows posts to a private account. Use \"Only me\" privacy."
    if code in ("spam_risk_too_many_posts", "reached_active_user_cap"):
        return "TikTok refused — the daily posting limit for this account is reached. Try again tomorrow."
    if code == "spam_risk_user_banned_from_posting":
        return "TikTok refused — this account is not allowed to post right now."
    if code == "privacy_level_option_mismatch":
        return "TikTok refused that privacy choice for this account — pick another privacy level."
    if code == "rate_limit_exceeded" or http_status == 429:
        return "TikTok is rate-limiting requests right now — try again in a minute."
    if code == "invalid_publish_id":
        return "TikTok does not know that publish id."
    if http_status >= 500:
        return "TikTok's servers had a problem — try again later."
    if message:
        return f"TikTok refused the request — {message}"
    if code and code != "ok":
        return f"TikTok refused the request ({code})."
    return "TikTok refused the request."


def _post_form(url: str, payload: dict) -> dict:
    """POST form-urlencoded (the OAuth token endpoint). Raises
    ValueError with plain words on any failure. Never leaks the
    client secret."""
    body = urllib.parse.urlencode(payload).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    req.add_header("Cache-Control", "no-cache")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
            status = resp.status
    except urllib.error.HTTPError as e:
        try:
            data = json.load(e)
        except Exception:
            data = {}
        raise ValueError(_error_message(data, e.code)) from e
    except Exception as e:  # noqa: BLE001 - network failure
        raise ValueError(f"TikTok sign-in failed — could not reach TikTok. Detail: {e}") from e
    if isinstance(data, dict) and data.get("error"):
        raise ValueError(f"TikTok sign-in failed — TikTok said: {data.get('error_description') or data['error']}")
    if not isinstance(data, dict):
        raise ValueError("TikTok sign-in failed — TikTok answered in a form I cannot read.")
    return data


def _post_json(url: str, payload: dict, access_token: str) -> dict:
    """POST JSON to a TikTok API endpoint with a Bearer token. Raises
    ValueError with plain words on any failure. Kept as a small
    module-level function so tests can monkeypatch it."""
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=UTF-8")
    req.add_header("Authorization", f"Bearer {access_token}")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.load(resp)
            status = resp.status
    except urllib.error.HTTPError as e:
        try:
            data = json.load(e)
        except Exception:
            data = {}
        raise ValueError(_error_message(data, e.code)) from e
    except Exception as e:  # noqa: BLE001 - network failure
        raise ValueError(f"TikTok did not answer — could not reach TikTok. Detail: {e}") from e
    if not isinstance(data, dict):
        raise ValueError("TikTok answered in a form I cannot read.")
    error = data.get("error") or {}
    if isinstance(error, dict) and str(error.get("code") or "ok") != "ok":
        raise ValueError(_error_message(data, status))
    return data


def _put_bytes(url: str, data: bytes, content_type: str, content_range: str) -> None:
    """PUT one chunk to the upload_url TikTok returned. Raises
    ValueError with plain words on failure. Kept as a small
    module-level function so tests can monkeypatch it."""
    req = urllib.request.Request(url, data=data, method="PUT")
    req.add_header("Content-Type", content_type)
    req.add_header("Content-Length", str(len(data)))
    req.add_header("Content-Range", content_range)
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            resp.read()
    except urllib.error.HTTPError as e:
        raise ValueError(f"TikTok refused the video upload (HTTP {e.code}) — try again later.") from e
    except Exception as e:  # noqa: BLE001 - network failure
        raise ValueError(f"TikTok video upload failed — could not reach TikTok. Detail: {e}") from e


def _fetch_account_name(access_token: str) -> str:
    """Best-effort display name for the connected TikTok account (''
    when the lookup fails — never raises)."""
    try:
        url = USER_INFO_URL + "?" + urllib.parse.urlencode({"fields": "open_id,display_name"})
        req = urllib.request.Request(url, method="GET")
        req.add_header("Authorization", f"Bearer {access_token}")
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
        user = (data.get("data") or {}).get("user") or {}
        return str(user.get("display_name") or "")
    except Exception:  # noqa: BLE001 - account name is best effort
        return ""


def _store_tokens(tokens: dict) -> dict:
    record = {
        "refresh_token": str(tokens.get("refresh_token") or ""),
        "access_token": str(tokens.get("access_token") or ""),
        "expires_at": int(time.time()) + int(tokens.get("expires_in") or 86400),
        "refresh_expires_at": int(time.time()) + int(tokens.get("refresh_expires_in") or 365 * 86400),
        "scope": str(tokens.get("scope") or SCOPE),
        "open_id": str(tokens.get("open_id") or ""),
        "stored_at": int(time.time()),
    }
    return record


def exchange_code(code: str) -> dict:
    """Exchange the pasted auth code for tokens and store them (owner
    account). Returns {account_name} (best effort)."""
    clean = (code or "").strip()
    if not clean:
        raise ValueError("The sign-in code is required.")
    client = get_client()
    if not client["client_key"] or not client["client_secret"]:
        raise ValueError("TikTok publishing is not set up yet — the admin needs to add the client key and secret first.")
    data = _post_form(TOKEN_URL, {
        "client_key": client["client_key"],
        "client_secret": client["client_secret"],
        "code": clean,
        "grant_type": "authorization_code",
        "redirect_uri": REDIRECT_URI,
    })
    if not data.get("access_token"):
        raise ValueError("TikTok did not return an access token — sign in again and approve the access.")
    record = _store_tokens(data)
    record["account_name"] = _fetch_account_name(record["access_token"])
    _save_json_0600(OAUTH_PATH, record)
    return {"account_name": record["account_name"]}


def exchange_code_for_workspace(workspace_id: str, code: str, shared_by: str = "") -> dict:
    """Workspace version of exchange_code_for_user (§11.5): the
    pasted auth code is exchanged and the tokens are stored under
    the WORKSPACE's connection only (0600, encrypted), with
    shared_by recording who connected it. The member's personal
    TikTok record is never touched. Returns {account_name}
    (best effort)."""
    from . import connections as connections_mod

    clean = (code or "").strip()
    if not clean:
        raise ValueError("The sign-in code is required.")
    client = get_client()
    if not client["client_key"] or not client["client_secret"]:
        raise ValueError("TikTok publishing is not set up yet — the admin needs to add the client key and secret first.")
    data = _post_form(TOKEN_URL, {
        "client_key": client["client_key"],
        "client_secret": client["client_secret"],
        "code": clean,
        "grant_type": "authorization_code",
        "redirect_uri": REDIRECT_URI,
    })
    if not data.get("access_token"):
        raise ValueError("TikTok did not return an access token — sign in again and approve the access.")
    record = _store_tokens(data)
    record["account_name"] = _fetch_account_name(record["access_token"])
    connections_mod.save_workspace_connection(workspace_id, "tiktok", record,
                                              account_name=record["account_name"],
                                              shared_by=shared_by)
    return {"account_name": record["account_name"]}


def exchange_code_for_user(user_email: str, code: str) -> dict:
    """Per-user version of exchange_code: the pasted auth code is
    exchanged and the tokens are stored under THIS user's account only
    (0600). Returns {account_name} (best effort)."""
    from . import connections as connections_mod

    clean = (code or "").strip()
    if not clean:
        raise ValueError("The sign-in code is required.")
    client = get_client()
    if not client["client_key"] or not client["client_secret"]:
        raise ValueError("TikTok publishing is not set up yet — the admin needs to add the client key and secret first.")
    data = _post_form(TOKEN_URL, {
        "client_key": client["client_key"],
        "client_secret": client["client_secret"],
        "code": clean,
        "grant_type": "authorization_code",
        "redirect_uri": REDIRECT_URI,
    })
    if not data.get("access_token"):
        raise ValueError("TikTok did not return an access token — sign in again and approve the access.")
    record = _store_tokens(data)
    record["account_name"] = _fetch_account_name(record["access_token"])
    connections_mod.save_tiktok(user_email, record, account_name=record["account_name"])
    return {"account_name": record["account_name"]}


def get_oauth() -> dict:
    """Stored owner tokens (refresh token never leaves this module
    except to TikTok's token endpoint)."""
    return _load_json(OAUTH_PATH)


def is_connected() -> bool:
    return bool(get_oauth().get("refresh_token"))


def status() -> dict:
    """What the status endpoint and the admin page need."""
    tokens = get_oauth()
    return {
        "connected": is_connected(),
        "client_configured": bool(get_client().get("client_key")),
        "account_name": str(tokens.get("account_name") or ""),
    }


def _refresh_access_token(record: dict, save) -> str:
    """Refresh an expired access token from the stored refresh token
    (the refresh response rotates the refresh token — the new one is
    saved). Returns the fresh access token. Raises ValueError when
    the connection is dead."""
    client = get_client()
    if not client["client_key"] or not client["client_secret"]:
        raise ValueError("TikTok publishing is not set up yet — the admin needs to add the client key and secret first.")
    refresh = str(record.get("refresh_token") or "")
    if not refresh:
        raise ValueError("TikTok is not connected yet — connect the TikTok account first.")
    data = _post_form(TOKEN_URL, {
        "client_key": client["client_key"],
        "client_secret": client["client_secret"],
        "grant_type": "refresh_token",
        "refresh_token": refresh,
    })
    if not data.get("access_token"):
        raise ValueError("The TikTok connection expired or was revoked — connect the TikTok account again.")
    fresh = _store_tokens(data)
    fresh["account_name"] = str(record.get("account_name") or "")
    fresh["open_id"] = str(data.get("open_id") or record.get("open_id") or "")
    save(fresh)
    return fresh["access_token"]


def _access_token() -> str:
    """A fresh access token for the OWNER's TikTok account (refreshes
    from the stored refresh token when expired). Raises ValueError
    when not connected."""
    record = get_oauth()
    if not record.get("refresh_token"):
        raise ValueError("TikTok is not connected yet — connect the TikTok account in the admin panel first.")
    token = str(record.get("access_token") or "")
    if token and int(record.get("expires_at") or 0) > int(time.time()) + 60:
        return token
    return _refresh_access_token(record, lambda fresh: _save_json_0600(OAUTH_PATH, fresh))


def _access_token_for_workspace(workspace_id: str) -> str:
    """A fresh access token for a WORKSPACE's stored TikTok tokens
    (refreshes from the workspace's refresh token when expired, and
    saves the rotated tokens back to the workspace record).
    Raises ValueError when the workspace has no TikTok account."""
    from . import connections as connections_mod

    record = connections_mod.get_workspace_connection(workspace_id, "tiktok")
    if not record:
        raise ValueError("TikTok is not connected for this workspace yet — connect the workspace's TikTok account first.")
    token = str(record.get("access_token") or "")
    if token and int(record.get("expires_at") or 0) > int(time.time()) + 60:
        return token
    return _refresh_access_token(
        record,
        lambda fresh: connections_mod.update_workspace_connection(workspace_id, "tiktok", fresh),
    )


def _access_token_for_user(user_email: str) -> str:
    """A fresh access token for ONE user's stored TikTok tokens.
    Raises ValueError when that user has not connected TikTok."""
    from . import connections as connections_mod

    record = connections_mod.get_tiktok_tokens(user_email)
    if not record:
        raise ValueError("TikTok is not connected for your account — connect it in Settings first.")
    token = str(record.get("access_token") or "")
    if token and int(record.get("expires_at") or 0) > int(time.time()) + 60:
        return token
    return _refresh_access_token(
        record,
        lambda fresh: connections_mod.update_tiktok_tokens(user_email, fresh),
    )


def _validate_publish_input(file_path: str, title: str, privacy: str) -> tuple[str, str, int]:
    """Server-side validation of everything the frontend sends.
    Returns (clean_title, clean_privacy, file_size). Raises ValueError
    with plain words — the frontend is never trusted."""
    src = Path(file_path)
    if not src.is_file():
        raise ValueError("The clip file is missing — render it again first.")
    if src.suffix.lower() != ".mp4":
        raise ValueError("TikTok needs an MP4 video — this clip is not one.")
    size = src.stat().st_size
    if size <= 0:
        raise ValueError("The clip file is empty — render it again first.")
    if size > MAX_VIDEO_BYTES:
        raise ValueError("This clip is over 4 GB, so TikTok will not accept it.")
    clean_title = (title or "ShortSage clip").strip()
    if not clean_title:
        clean_title = "ShortSage clip"
    if _utf16_len(clean_title) > MAX_TITLE_UTF16:
        raise ValueError(f"The title is too long — TikTok allows {MAX_TITLE_UTF16} characters.")
    clean_privacy = (privacy or DEFAULT_PRIVACY).strip()
    if clean_privacy not in PRIVACY_OPTIONS:
        raise ValueError(f"Unknown privacy level — pick one of: {', '.join(PRIVACY_OPTIONS)}.")
    return clean_title, clean_privacy, size


def init_upload(access_token: str, title: str, privacy: str, file_size: int) -> dict:
    """Initialize a Direct Post: returns {publish_id, upload_url}.
    Raises ValueError with plain words on failure."""
    chunk_size, total_chunks = _chunk_plan(file_size)
    payload = {
        "post_info": {
            "title": title,
            "privacy_level": privacy,
            "disable_duet": False,
            "disable_stitch": False,
            "disable_comment": False,
            # The clip is not a paid partnership and does not promote a
            # business; TikTok lists brand_content_toggle as required,
            # so both are sent explicitly as false.
            "brand_content_toggle": False,
            "brand_organic_toggle": False,
            # is_aigc is deliberately NOT sent: the footage is the
            # user's own video — only the highlight choice was
            # AI-assisted — so labelling it AI-generated would be wrong.
        },
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": file_size,
            "chunk_size": chunk_size,
            "total_chunk_count": total_chunks,
        },
    }
    data = _post_json(INIT_URL, payload, access_token)
    inner = data.get("data") or {}
    publish_id = str(inner.get("publish_id") or "")
    upload_url = str(inner.get("upload_url") or "")
    if not publish_id or not upload_url:
        raise ValueError("TikTok accepted the post but gave no publish id or upload address.")
    return {"publish_id": publish_id, "upload_url": upload_url}


def upload_chunks(upload_url: str, file_path: str, file_size: int) -> int:
    """PUT the video to TikTok in chunks. Returns the number of chunks
    sent. Raises ValueError with plain words on failure."""
    chunk_size, _ = _chunk_plan(file_size)
    sent = 0
    with open(file_path, "rb") as f:
        for start, end in _chunk_ranges(file_size, chunk_size):
            f.seek(start)
            data = f.read(end - start + 1)
            _put_bytes(
                upload_url,
                data,
                "video/mp4",
                f"bytes {start}-{end}/{file_size}",
            )
            sent += 1
    return sent


def fetch_status(publish_id: str, access_token: str) -> dict:
    """One status poll: returns {status, fail_reason, post_id}.
    status is one of PROCESSING_UPLOAD, PROCESSING_DOWNLOAD,
    SEND_TO_USER_INBOX, PUBLISH_COMPLETE, FAILED."""
    clean = (publish_id or "").strip()
    if not clean:
        raise ValueError("A publish id is required to check the status.")
    data = _post_json(STATUS_URL, {"publish_id": clean}, access_token)
    inner = data.get("data") or {}
    status = str(inner.get("status") or "")
    post_ids = inner.get("publicaly_available_post_id") or []
    post_id = str(post_ids[0]) if isinstance(post_ids, list) and post_ids else ""
    return {
        "status": status,
        "fail_reason": str(inner.get("fail_reason") or ""),
        "post_id": post_id,
    }


def _poll_until_done(publish_id: str, access_token: str) -> dict:
    """Poll status/fetch until PUBLISH_COMPLETE / FAILED, or the poll
    budget runs out (then the result is honestly 'processing')."""
    last = {"status": "PROCESSING_UPLOAD", "fail_reason": "", "post_id": ""}
    for _ in range(STATUS_POLLS):
        last = fetch_status(publish_id, access_token)
        if last["status"] in ("PUBLISH_COMPLETE", "FAILED"):
            return last
        time.sleep(STATUS_POLL_SEC)
    return last


def _publish_with_token(access_token: str, file_path: str, title: str, privacy: str) -> dict:
    """Shared publish core for the owner token and a user token.
    Returns {publish_id, status, post_id, url}. status is
    'published', 'processing' or 'failed'. Raises ValueError with
    plain words on failure."""
    clean_title, clean_privacy, size = _validate_publish_input(file_path, title, privacy)
    init = init_upload(access_token, clean_title, clean_privacy, size)
    upload_chunks(init["upload_url"], file_path, size)
    final = _poll_until_done(init["publish_id"], access_token)
    raw = final["status"]
    if raw == "FAILED":
        reason = final.get("fail_reason") or "TikTok gave no reason."
        raise ValueError(f"TikTok could not publish the video — {reason}")
    if raw == "PUBLISH_COMPLETE":
        status = "published"
    else:
        # Still PROCESSING_UPLOAD / PROCESSING_DOWNLOAD: the upload is
        # on TikTok's servers, the post is not live yet.
        status = "processing"
    post_id = final.get("post_id") or ""
    return {
        "publish_id": init["publish_id"],
        "status": status,
        "post_id": post_id,
        # A public post id can be opened on TikTok; without one there
        # is no public link yet (private posts have none).
        "url": f"https://www.tiktok.com/video/{post_id}" if post_id else "",
        "title": clean_title,
        "privacy": clean_privacy,
    }


def get_creator_info(access_token: str) -> dict:
    """The creator's current posting settings (TikTok's audit UX
    rules): nickname, the privacy levels this creator may pick,
    and the max video length. The publish dialog shows these before
    the user presses Post. Raises ValueError with plain words when
    TikTok refuses. Returns {"creator_nickname", "creator_username",
    "privacy_level_options", "max_video_post_duration_sec", ...}."""
    data = _post_json(CREATOR_INFO_URL, {}, access_token)
    info = data.get("data") or {}
    if not isinstance(info, dict):
        raise ValueError("TikTok answered in a form I cannot read.")
    options = info.get("privacy_level_options") or []
    if not isinstance(options, list) or not options:
        options = list(PRIVACY_OPTIONS)
    return {
        "creator_nickname": str(info.get("creator_nickname") or ""),
        "creator_username": str(info.get("creator_username") or ""),
        "creator_avatar_url": str(info.get("creator_avatar_url") or ""),
        "privacy_level_options": [str(o) for o in options],
        "comment_disabled": bool(info.get("comment_disabled", False)),
        "duet_disabled": bool(info.get("duet_disabled", False)),
        "stitch_disabled": bool(info.get("stitch_disabled", False)),
        "max_video_post_duration_sec": int(info.get("max_video_post_duration_sec") or 0),
    }


def get_creator_info_for_workspace(workspace_id: str) -> dict:
    """Creator info for a WORKSPACE's TikTok connection (fresh token
    first). Raises ValueError when not connected."""
    return get_creator_info(_access_token_for_workspace(workspace_id))


def get_creator_info_for_user(user_email: str) -> dict:
    """Creator info for the calling user's own TikTok connection
    (fresh token first). Raises ValueError when not connected."""
    return get_creator_info(_access_token_for_user(user_email))


def publish_video(file_path: str, title: str, privacy: str = DEFAULT_PRIVACY) -> dict:
    """Publish one rendered MP4 to the OWNER's TikTok account as a
    Direct Post. Returns {publish_id, status, post_id, url, title,
    privacy}. Raises ValueError with plain words on failure."""
    # Validate the caller's input BEFORE the token check, so bad
    # input is a 422 even when the account is not connected yet.
    _validate_publish_input(file_path, title, privacy)
    return _publish_with_token(_access_token(), file_path, title, privacy)


def publish_video_as_workspace(workspace_id: str, file_path: str, title: str, privacy: str = DEFAULT_PRIVACY) -> dict:
    """Publish one rendered MP4 to the WORKSPACE's TikTok account
    (its stored tokens). Same rules as publish_video_as_user. Never
    touches any member's personal TikTok account."""
    _validate_publish_input(file_path, title, privacy)
    return _publish_with_token(_access_token_for_workspace(workspace_id), file_path, title, privacy)


def publish_video_as_user(user_email: str, file_path: str, title: str, privacy: str = DEFAULT_PRIVACY) -> dict:
    """Publish one rendered MP4 to the CALLING user's own TikTok
    account (their stored tokens). Same rules as publish_video."""
    _validate_publish_input(file_path, title, privacy)
    return _publish_with_token(_access_token_for_user(user_email), file_path, title, privacy)
