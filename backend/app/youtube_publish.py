"""Publish rendered clips to YouTube (Opus-style direct publishing).

Flow (one-time setup, needs the user's Google account):
1. Admin stores the OAuth client (client_id + client_secret from a
   Google Cloud OAuth client, desktop type) via
   POST /api/admin/publish/youtube/client — or the env vars
   YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET.
2. Admin opens GET /api/publish/youtube/auth-url, signs in with the
   channel's Google account, grants the youtube.upload + youtube.readonly scopes, and
   copies the ``code`` from the redirect address bar (localhost does
   not load — the code is in the URL).
3. Admin posts the code to POST /api/publish/youtube/exchange; the
   refresh token is stored in data/youtube_oauth.json (0600,
   gitignored). The access token refreshes itself from then on.
4. POST /api/clips/{id}/publish/youtube uploads the rendered MP4
   (resumable upload) as a Short. Default privacy is "private" — the
   user flips it public on YouTube; the app never publishes anything
   publicly without the user saying so.

No real upload happens without a stored refresh token — the endpoint
returns 501 "YouTube publishing is not connected yet" instead of
faking a publish. The OAuth client itself is created in the Google
Cloud Console by the user (his account); this module only stores the
resulting client id/secret and runs the code exchange + upload.
"""
import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path

_YT_DATA_DIR = os.environ.get("SHORTSAGE_YOUTUBE_DATA_DIR")
# Tests point this at a temp dir so no test server can ever see the
# live owner connection (backend/data/youtube_oauth.json) and upload
# a real video. The live dev server never sets this variable.
DATA_DIR = Path(_YT_DATA_DIR) if _YT_DATA_DIR else Path(__file__).resolve().parent.parent / "data"
CLIENT_PATH = DATA_DIR / "youtube_client.json"
OAUTH_PATH = DATA_DIR / "youtube_oauth.json"

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
# youtube.upload lets the app upload videos; youtube.readonly lets it
# read the channel name (channels.list needs it — upload alone is
# NOT enough, Google answers 403 insufficient scopes). Both are
# requested at consent time; nothing else is read.
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
SCOPE = " ".join(SCOPES)
# Desktop-app flow: the user copies the code out of the redirect URL.
REDIRECT_URI = "http://localhost"

PRIVACY_OPTIONS = ("private", "unlisted", "public")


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


def _encrypt_oauth_record(record: dict) -> dict:
    """Encrypt the token fields of the owner's OAuth record before
    it touches the disk (same Fernet scheme as connections.py)."""
    from . import connections as connections_mod

    out = dict(record)
    for field in ("refresh_token", "access_token"):
        if out.get(field):
            out[field] = connections_mod.encrypt_token(str(out[field]), DATA_DIR)
    return out


def _decrypt_oauth_record(record: dict) -> dict:
    """Decrypt the token fields of a loaded OAuth record (in-memory
    only). Legacy plaintext values pass through unchanged."""
    from . import connections as connections_mod

    out = dict(record)
    for field in ("refresh_token", "access_token"):
        if out.get(field):
            try:
                out[field] = connections_mod.decrypt_token(str(out[field]), DATA_DIR)
            except Exception:  # noqa: BLE001 — a bad token decrypts to '' (re-connect)
                out[field] = ""
    return out


def _save_oauth(record: dict) -> None:
    _save_json_0600(OAUTH_PATH, _encrypt_oauth_record(record))


def _encrypt_client_record(record: dict) -> dict:
    """Encrypt the client secret (the client id is not sensitive)."""
    from . import connections as connections_mod

    out = dict(record)
    if out.get("client_secret"):
        out["client_secret"] = connections_mod.encrypt_token(str(out["client_secret"]), DATA_DIR)
    return out


def _decrypt_client_record(record: dict) -> dict:
    from . import connections as connections_mod

    out = dict(record)
    if out.get("client_secret"):
        try:
            out["client_secret"] = connections_mod.decrypt_token(str(out["client_secret"]), DATA_DIR)
        except Exception:  # noqa: BLE001 — a bad secret decrypts to '' (re-save the client)
            out["client_secret"] = ""
    return out


def revoke_token(refresh_token: str) -> bool:
    """Revoke a refresh token at Google (best effort — returns False
    when Google cannot be reached; the caller still deletes the
    local record). Never raises."""
    clean = (refresh_token or "").strip()
    if not clean:
        return False
    body = urllib.parse.urlencode({"token": clean}).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/revoke", data=body, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status == 200
    except Exception:  # noqa: BLE001 - revoke is best effort
        return False


def get_client() -> dict:
    """OAuth client id/secret: env first, else the stored file
    (the secret is encrypted at rest)."""
    client_id = (os.getenv("YOUTUBE_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("YOUTUBE_CLIENT_SECRET") or "").strip()
    if client_id and client_secret:
        return {"client_id": client_id, "client_secret": client_secret}
    stored = _decrypt_client_record(_load_json(CLIENT_PATH))
    return {
        "client_id": str(stored.get("client_id") or "").strip(),
        "client_secret": str(stored.get("client_secret") or "").strip(),
    }


def set_client(client_id: str, client_secret: str) -> dict:
    """Store the OAuth client. Raises ValueError for empty values."""
    clean_id = (client_id or "").strip()
    clean_secret = (client_secret or "").strip()
    if not clean_id or not clean_secret:
        raise ValueError("Both client_id and client_secret are required.")
    _save_json_0600(CLIENT_PATH, _encrypt_client_record({"client_id": clean_id, "client_secret": clean_secret}))
    return {"client_id": clean_id}


def build_auth_url() -> str:
    """Google consent URL for the youtube.upload + youtube.readonly scopes. Raises
    ValueError when no OAuth client is stored yet."""
    client = get_client()
    if not client["client_id"]:
        raise ValueError("YouTube publishing is not set up yet — the admin needs to add the OAuth client first.")
    params = {
        "client_id": client["client_id"],
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def _post_token(payload: dict) -> dict:
    """POST to Google's token endpoint. Raises ValueError with plain
    words on any failure (never leaks the client secret)."""
    body = urllib.parse.urlencode(payload).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
    except Exception as e:  # noqa: BLE001 - network/auth failure
        raise ValueError(f"YouTube sign-in failed — Google returned an error. Detail: {e}") from e
    if "error" in data:
        raise ValueError(f"YouTube sign-in failed — Google said: {data.get('error_description') or data['error']}")
    return data


def exchange_code(code: str) -> dict:
    """Exchange the pasted auth code for tokens and store the refresh
    token. Returns {channel_title} (best effort — empty when the
    channel lookup fails)."""
    clean = (code or "").strip()
    if not clean:
        raise ValueError("The sign-in code is required.")
    client = get_client()
    if not client["client_id"] or not client["client_secret"]:
        raise ValueError("YouTube publishing is not set up yet — the admin needs to add the OAuth client first.")
    data = _post_token({
        "code": clean,
        "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "redirect_uri": REDIRECT_URI,
        "grant_type": "authorization_code",
    })
    refresh = str(data.get("refresh_token") or "")
    if not refresh:
        raise ValueError("Google did not return a refresh token — sign in again and approve the access.")
    record = {
        "refresh_token": refresh,
        "access_token": str(data.get("access_token") or ""),
        "expires_at": int(time.time()) + int(data.get("expires_in") or 3600),
        "scope": str(data.get("scope") or SCOPE),
        "stored_at": int(time.time()),
    }
    _save_oauth(record)
    channel = get_channel_title()
    if channel:
        record["channel_title"] = channel
        _save_oauth(record)
    return {"channel_title": channel or ""}


def get_oauth() -> dict:
    """Stored tokens, decrypted in memory (refresh token never
    leaves this module except to Google's token endpoint)."""
    return _decrypt_oauth_record(_load_json(OAUTH_PATH))


def is_connected() -> bool:
    return bool(get_oauth().get("refresh_token"))


def _credentials():
    """google-auth Credentials with a fresh access token (refreshes
    from the stored refresh token). Raises ValueError when not
    connected."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    tokens = get_oauth()
    if not tokens.get("refresh_token"):
        raise ValueError("YouTube publishing is not connected yet — sign in with the channel's Google account first.")
    client = get_client()
    if not client["client_id"] or not client["client_secret"]:
        raise ValueError("YouTube publishing is not set up yet — the admin needs to add the OAuth client first.")
    creds = Credentials(
        token=tokens.get("access_token") or None,
        refresh_token=tokens["refresh_token"],
        token_uri=TOKEN_URL,
        client_id=client["client_id"],
        client_secret=client["client_secret"],
        scopes=SCOPES,
    )
    if not creds.valid:
        try:
            creds.refresh(Request())
        except Exception as e:  # noqa: BLE001 - revoked/expired refresh token
            raise ValueError("The YouTube connection expired or was revoked — sign in with the channel's Google account again.") from e
        tokens["access_token"] = creds.token or ""
        tokens["expires_at"] = int(time.time()) + 3600
        _save_oauth(tokens)
    return creds


def _credentials_for_user(user_email: str):
    """google-auth Credentials for ONE user's stored YouTube tokens
    (refreshes from their refresh token). Raises ValueError when that
    user has not connected YouTube."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    from . import connections as connections_mod

    tokens = connections_mod.get_youtube_tokens(user_email)
    if not tokens or not tokens.get("refresh_token"):
        raise ValueError("YouTube is not connected for your account — connect it in Settings first.")
    client = get_client()
    if not client["client_id"] or not client["client_secret"]:
        raise ValueError("YouTube publishing is not set up yet — the admin needs to add the OAuth client first.")
    creds = Credentials(
        token=tokens.get("access_token") or None,
        refresh_token=tokens["refresh_token"],
        token_uri=TOKEN_URL,
        client_id=client["client_id"],
        client_secret=client["client_secret"],
        scopes=SCOPES,
    )
    if not creds.valid:
        try:
            creds.refresh(Request())
        except Exception as e:  # noqa: BLE001 - revoked/expired refresh token
            raise ValueError("Your YouTube connection expired or was revoked — disconnect and connect it again in Settings.") from e
        connections_mod.update_youtube_tokens(user_email, {
            "access_token": creds.token or "",
            "expires_at": int(time.time()) + 3600,
        })
    return creds


def _credentials_for_workspace(workspace_id: str):
    """google-auth Credentials for a WORKSPACE's stored YouTube
    tokens (refreshes from the workspace's refresh token). Raises
    ValueError when the workspace has no YouTube account connected.
    The refreshed access token is saved back to the workspace
    record — never to any member's personal record."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    from . import connections as connections_mod

    tokens = connections_mod.get_workspace_connection(workspace_id, "youtube")
    if not tokens or not tokens.get("refresh_token"):
        raise ValueError("YouTube is not connected for this workspace yet — connect the workspace's YouTube account first.")
    client = get_client()
    if not client["client_id"] or not client["client_secret"]:
        raise ValueError("YouTube publishing is not set up yet — the admin needs to add the OAuth client first.")
    creds = Credentials(
        token=tokens.get("access_token") or None,
        refresh_token=tokens["refresh_token"],
        token_uri=TOKEN_URL,
        client_id=client["client_id"],
        client_secret=client["client_secret"],
        scopes=SCOPES,
    )
    if not creds.valid:
        try:
            creds.refresh(Request())
        except Exception as e:  # noqa: BLE001 - revoked/expired refresh token
            raise ValueError("The workspace's YouTube connection expired or was revoked — disconnect and connect it again from the workspace page.") from e
        connections_mod.update_workspace_connection(workspace_id, "youtube", {
            "access_token": creds.token or "",
            "expires_at": int(time.time()) + 3600,
        })
    return creds


def exchange_code_for_user(user_email: str, code: str) -> dict:
    """Per-user version of exchange_code: the pasted auth code is
    exchanged and the refresh token is stored under THIS user's
    account only (0600). Returns {channel_title} (best effort)."""
    from . import connections as connections_mod

    clean = (code or "").strip()
    if not clean:
        raise ValueError("The sign-in code is required.")
    client = get_client()
    if not client["client_id"] or not client["client_secret"]:
        raise ValueError("YouTube publishing is not set up yet — the admin needs to add the OAuth client first.")
    data = _post_token({
        "code": clean,
        "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "redirect_uri": REDIRECT_URI,
        "grant_type": "authorization_code",
    })
    refresh = str(data.get("refresh_token") or "")
    if not refresh:
        raise ValueError("Google did not return a refresh token — sign in again and approve the access.")
    tokens = {
        "refresh_token": refresh,
        "access_token": str(data.get("access_token") or ""),
        "expires_at": int(time.time()) + int(data.get("expires_in") or 3600),
        "scope": str(data.get("scope") or SCOPE),
    }
    connections_mod.save_youtube(user_email, tokens)
    info = {"id": "", "title": ""}
    try:
        info = get_channel_info_for_user(user_email)
    except Exception:  # noqa: BLE001 - channel lookup is best effort
        info = {"id": "", "title": ""}
    if info.get("title"):
        connections_mod.save_youtube(user_email, tokens, account_name=info["title"],
                                     account_id=info.get("id") or "")
    return {"channel_title": info.get("title") or ""}


def exchange_code_for_workspace(workspace_id: str, code: str, shared_by: str = "") -> dict:
    """Workspace version of exchange_code_for_user (§11.5): the
    pasted auth code is exchanged and the refresh token is stored
    under the WORKSPACE's connection only (0600, encrypted), with
    shared_by recording who connected it. The member's personal
    YouTube record is never touched. Returns {channel_title}
    (best effort)."""
    from . import connections as connections_mod

    clean = (code or "").strip()
    if not clean:
        raise ValueError("The sign-in code is required.")
    client = get_client()
    if not client["client_id"] or not client["client_secret"]:
        raise ValueError("YouTube publishing is not set up yet — the admin needs to add the OAuth client first.")
    data = _post_token({
        "code": clean,
        "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "redirect_uri": REDIRECT_URI,
        "grant_type": "authorization_code",
    })
    refresh = str(data.get("refresh_token") or "")
    if not refresh:
        raise ValueError("Google did not return a refresh token — sign in again and approve the access.")
    tokens = {
        "refresh_token": refresh,
        "access_token": str(data.get("access_token") or ""),
        "expires_at": int(time.time()) + int(data.get("expires_in") or 3600),
        "scope": str(data.get("scope") or SCOPE),
    }
    connections_mod.save_workspace_connection(workspace_id, "youtube", tokens,
                                              shared_by=shared_by)
    info = {"id": "", "title": ""}
    try:
        info = get_channel_info_for_workspace(workspace_id)
    except Exception:  # noqa: BLE001 - channel lookup is best effort
        info = {"id": "", "title": ""}
    if info.get("title"):
        connections_mod.save_workspace_connection(
            workspace_id, "youtube", tokens,
            account_name=info["title"], account_id=info.get("id") or "",
            shared_by=shared_by)
    return {"channel_title": info.get("title") or ""}


def _proxy_http():
    """httplib2 Http routed through the egress proxy (if configured).

    This VM reaches the internet through an egress proxy, but
    googleapiclient uses httplib2, which ignores the proxy env vars —
    a plain build() connects directly and fails with an SSL error
    (WRONG_VERSION_NUMBER: TLS spoken to the plain-HTTP proxy port).
    The token exchange works because it uses urllib (proxy-aware), so
    only the googleapiclient calls need this. When no proxy is
    configured this is a plain Http()."""
    import httplib2
    from urllib.parse import unquote, urlparse

    # httplib2 ignores the SSL_CERT_FILE env var and verifies against
    # its own bundled certs, but the egress proxy terminates TLS with
    # a self-signed CA that only the system bundle trusts — so pass
    # the bundle explicitly, or every call dies with
    # CERTIFICATE_VERIFY_FAILED.
    ca_certs = os.environ.get("SSL_CERT_FILE") or None
    http = None
    for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        raw = (os.environ.get(var) or "").strip()
        if not raw:
            continue
        parsed = urlparse(raw if "://" in raw else "http://" + raw)
        if parsed.hostname and parsed.port:
            http = httplib2.Http(
                ca_certs=ca_certs,
                proxy_info=httplib2.ProxyInfo(
                    httplib2.socks.PROXY_TYPE_HTTP,
                    parsed.hostname,
                    parsed.port,
                    proxy_user=unquote(parsed.username) if parsed.username else None,
                    proxy_pass=unquote(parsed.password) if parsed.password else None,
                ),
            )
        break
    if http is None:
        http = httplib2.Http(ca_certs=ca_certs)
    # httplib2 treats HTTP 308 as a redirect to follow, but for YouTube
    # resumable uploads 308 "Resume Incomplete" is the NORMAL per-chunk
    # progress reply — it carries no Location header, so following it
    # raises RedirectMissingLocation on the first chunk of any file
    # larger than one chunk (256 KB). Turning redirect-following off
    # lets googleapiclient's own 308 handling (in _process_response)
    # see the reply. The YouTube Data API calls used here never
    # legitimately redirect (channels.list / videos.insert initiation
    # answer 200 directly), so nothing else is affected.
    http.follow_redirects = False
    return http


def _youtube_service(creds):
    """YouTube Data API client routed through the egress proxy.

    build() refuses `http` together with `credentials`, so the
    credentials are wrapped into an AuthorizedHttp around the
    proxy-aware Http first, then passed as `http` alone."""
    from google_auth_httplib2 import AuthorizedHttp
    from googleapiclient.discovery import build

    return build("youtube", "v3", http=AuthorizedHttp(creds, http=_proxy_http()))


def get_channel_info_for_user(user_email: str) -> dict:
    """Best-effort channel id + title for one user's connected
    YouTube account ({'id': '', 'title': ''} when the lookup fails —
    never raises)."""
    try:
        youtube = _youtube_service(_credentials_for_user(user_email))
        resp = youtube.channels().list(part="snippet", mine=True).execute()
        items = resp.get("items") or []
        if not items:
            return {"id": "", "title": ""}
        return {
            "id": str(items[0].get("id") or ""),
            "title": str((items[0].get("snippet") or {}).get("title") or ""),
        }
    except Exception:  # noqa: BLE001 - channel lookup is best effort
        return {"id": "", "title": ""}


def get_channel_info_for_workspace(workspace_id: str) -> dict:
    """Best-effort channel id + title for a workspace's connected
    YouTube account ({'id': '', 'title': ''} when the lookup fails —
    never raises)."""
    try:
        youtube = _youtube_service(_credentials_for_workspace(workspace_id))
        resp = youtube.channels().list(part="snippet", mine=True).execute()
        items = resp.get("items") or []
        if not items:
            return {"id": "", "title": ""}
        return {
            "id": str(items[0].get("id") or ""),
            "title": str((items[0].get("snippet") or {}).get("title") or ""),
        }
    except Exception:  # noqa: BLE001 - channel lookup is best effort
        return {"id": "", "title": ""}


def get_channel_title_for_workspace(workspace_id: str) -> str:
    """Best-effort channel title for a workspace's connected YouTube
    account ('' when the lookup fails — never raises)."""
    return get_channel_info_for_workspace(workspace_id).get("title") or ""


def get_channel_title_for_user(user_email: str) -> str:
    """Best-effort channel title for one user's connected YouTube
    account ('' when the lookup fails — never raises)."""
    return get_channel_info_for_user(user_email).get("title") or ""


def get_channel_title() -> str:
    """Best-effort channel title for the connected account ('' when
    the lookup fails — never raises)."""
    try:
        youtube = _youtube_service(_credentials())
        resp = youtube.channels().list(part="snippet", mine=True).execute()
        items = resp.get("items") or []
        return str((items[0].get("snippet") or {}).get("title") or "")
    except Exception:  # noqa: BLE001 - channel lookup is best effort
        return ""


def upload_video_as_workspace(workspace_id: str, file_path: str, title: str, description: str = "",
                              privacy: str = "private", tags: list | None = None) -> dict:
    """Upload a rendered MP4 to the WORKSPACE's YouTube account (its
    stored tokens), as a Short. Same rules as upload_video_as_user:
    privacy defaults to private. The upload never touches any
    member's personal account."""
    return _upload_with_credentials(_credentials_for_workspace(workspace_id), file_path, title, description, privacy, tags)


def upload_video_as_user(user_email: str, file_path: str, title: str, description: str = "",
                         privacy: str = "private", tags: list | None = None) -> dict:
    """Upload a rendered MP4 to the CALLING user's own YouTube account
    (their stored tokens), as a Short. Same rules as upload_video:
    privacy defaults to private."""
    return _upload_with_credentials(_credentials_for_user(user_email), file_path, title, description, privacy, tags)


def _upload_with_credentials(creds, file_path: str, title: str, description: str = "",
                             privacy: str = "private", tags: list | None = None) -> dict:
    """Shared upload core: resumable upload with the given credentials.
    Returns {video_id, url, title, privacy, actual_privacy}.
    ``actual_privacy`` is what YouTube really set (an app awaiting
    approval may be forced to private even when public was asked
    for) — the caller must compare it with the requested privacy.
    Raises ValueError with plain words on failure."""
    clean_title = (title or "ShortSage clip").strip()[:100] or "ShortSage clip"
    clean_privacy = privacy if privacy in PRIVACY_OPTIONS else "private"
    if not os.path.isfile(file_path):
        raise ValueError("The clip file is missing — render it again first.")
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    body = {
        "snippet": {
            "title": clean_title,
            "description": (description or "").strip()[:5000],
            "tags": list(tags or [])[:30],
            "categoryId": "22",
        },
        "status": {"privacyStatus": clean_privacy},
    }
    try:
        youtube = _youtube_service(creds)
        media = MediaFileUpload(file_path, mimetype="video/mp4", resumable=True, chunksize=256 * 1024)
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            _, response = request.next_chunk()
    except HttpError as e:
        raise ValueError(f"YouTube upload failed — YouTube said: {e}") from e
    except Exception as e:  # noqa: BLE001 - upload failure
        raise ValueError(f"YouTube upload failed. Detail: {e}") from e
    video_id = str((response or {}).get("id") or "")
    if not video_id:
        raise ValueError("YouTube upload finished but returned no video id.")
    actual_privacy = str(((response or {}).get("status") or {}).get("privacyStatus") or clean_privacy)
    return {
        "video_id": video_id,
        "url": f"https://youtu.be/{video_id}",
        "title": clean_title,
        "privacy": clean_privacy,
        "actual_privacy": actual_privacy,
    }


def upload_video(file_path: str, title: str, description: str = "",
                 privacy: str = "private", tags: list | None = None) -> dict:
    """Upload a rendered MP4 to YouTube as a Short (resumable).
    Returns {video_id, url, title, privacy}. Raises ValueError with
    plain words on failure."""
    return _upload_with_credentials(_credentials(), file_path, title, description, privacy, tags)
