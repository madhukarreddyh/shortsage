"""Meta Graph API client (Phase 3) — Instagram + Facebook publishing.

One thin client for both Meta paths, checked against Meta's docs as
published November 2026 (Graph API v26.0):

- Instagram Login path: host ``graph.instagram.com``, scopes
  ``instagram_business_basic`` + ``instagram_business_content_publish``.
  No Facebook Page is needed; the account must be professional
  (Business or Creator).
- Facebook Login path: host ``graph.facebook.com``, scopes
  ``instagram_basic``, ``instagram_content_publish``,
  ``pages_read_engagement`` (Instagram via a linked Page) and
  ``pages_show_list``, ``pages_read_engagement``,
  ``pages_manage_posts`` (Facebook Page Reels).

Instagram Reel publish (container dance — never one call):
  1. POST /{ig-user-id}/media media_type=REELS, video_url, caption
     (video_url must be publicly fetchable for the whole processing
     window — ShortSage uses a signed URL with a 60-minute life).
  2. Poll GET /{container-id}?fields=status_code until FINISHED
     (Meta: ~once a minute, ceiling ~5 minutes).
  3. POST /{ig-user-id}/media_publish creation_id=<container-id>.
  A container expires after 24 h if never published. Cap: 50
  API-published posts per rolling 24 h per account.

Facebook Page Reel publish (Reels Publishing API, Page only — never
a personal profile):
  1. POST /{page-id}/video_reels upload_phase=start -> video_id +
     upload_url.
  2. POST the bytes to rupload.facebook.com with header
     ``Authorization: OAuth <page-token>``.
  3. POST /{page-id}/video_reels video_id, upload_phase=finish,
     video_state=PUBLISHED, description. Poll
     GET /{video-id}?fields=status until ready.
  Reels: 3-90 s, 9:16, 24-60 fps. Cap: 30 API-published Reels per
  24 h moving period per Page.

All HTTP goes through ``request`` — a module-level seam the test
suite replaces with a stub, so no test ever touches Meta. The
default transport is stdlib urllib only. Nothing here raises for a
platform error: every call returns a dict with ``ok`` and a readable
``error``; callers decide what a failure means for the job.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

GRAPH_VERSION = "v26.0"
FB_GRAPH_HOST = "https://graph.facebook.com"
IG_GRAPH_HOST = "https://graph.instagram.com"
RU_UPLOAD_HOST = "https://rupload.facebook.com"

# Instagram Login scopes (no Page needed) and Facebook Login scopes.
IG_LOGIN_SCOPES = ["instagram_business_basic", "instagram_business_content_publish"]
FB_LOGIN_SCOPES = ["instagram_basic", "instagram_content_publish",
                    "pages_read_engagement", "pages_show_list", "pages_manage_posts"]

IG_CONTAINER_TIMEOUT_SEC = 300
IG_CONTAINER_POLL_SEC = 15
FB_REEL_POLL_SEC = 10
FB_REEL_TIMEOUT_SEC = 300
HTTP_TIMEOUT_SEC = 60


def _default_request(method: str, url: str, data: dict | None = None,
                     files: dict | None = None, headers: dict | None = None,
                     raw_body: bytes | None = None,
                     content_type: str | None = None) -> dict:
    """One HTTP call. ``data`` is form-encoded; ``files`` is a single
    file field {name: (filename, bytes, mime)} sent multipart;
    ``raw_body`` is sent as-is (used for the rupload byte PUT).
    Returns the parsed JSON body, or {"_http_error": ..., "_status": n}
    when the server answered with an error. Never raises."""
    body: bytes | None = None
    content_type_header = content_type
    if raw_body is not None:
        body = raw_body
    elif files:
        boundary = "----shortsage-meta-boundary"
        parts: list[bytes] = []
        for key, value in (data or {}).items():
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode())
        for name, (filename, content, mime) in files.items():
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n".encode())
            parts.append(content)
            parts.append(b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        body = b"".join(parts)
        content_type_header = f"multipart/form-data; boundary={boundary}"
    elif data is not None:
        body = urllib.parse.urlencode(data).encode()
        content_type_header = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, method=method)
    if content_type_header:
        req.add_header("Content-Type", content_type_header)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
            text = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(text) if text else {}
        except json.JSONDecodeError:
            parsed = {}
        if not isinstance(parsed, dict):
            parsed = {}
        parsed["_http_error"] = True
        parsed["_status"] = e.code
        return parsed
    except Exception as exc:  # noqa: BLE001 - network failure is a readable error
        return {"_http_error": True, "_status": 0, "error": {"message": f"Could not reach Meta: {exc}"}}
    try:
        parsed = json.loads(text) if text else {}
    except json.JSONDecodeError:
        return {"_http_error": True, "_status": 0, "error": {"message": "Meta answered in a form I cannot read."}}
    if not isinstance(parsed, dict):
        return {"_http_error": True, "_status": 0, "error": {"message": "Meta answered in a form I cannot read."}}
    return parsed


# The transport seam: tests replace this with a stub.
request = _default_request


def _error_message(data: dict, fallback: str) -> str:
    """Meta's error shape: {"error": {"message": ..., "code": ...}}."""
    err = data.get("error")
    if isinstance(err, dict) and err.get("message"):
        message = str(err["message"])
        code = err.get("code")
        if code is not None:
            message = f"{message} (Meta error {code})"
        return message[:500]
    if data.get("_http_error"):
        return f"Meta answered with HTTP {data.get('_status') or '?'}."
    return fallback


def _get(url: str, token: str, auth_scheme: str = "Bearer") -> dict:
    sep = "&" if "?" in url else "?"
    return request("GET", f"{url}{sep}access_token={urllib.parse.quote(token)}",
                   headers={"Authorization": f"{auth_scheme} {token}"})


def _post_form(url: str, token: str, data: dict, auth_scheme: str = "Bearer") -> dict:
    return request("POST", url, data=data,
                   headers={"Authorization": f"{auth_scheme} {token}"})


# --- OAuth -----------------------------------------------------------------

def build_auth_url(app_id: str, redirect_uri: str, scopes: list[str],
                   state: str, host: str = "https://www.facebook.com") -> str:
    """Facebook Login authorize URL (both Instagram-via-Facebook and
    Facebook Page flows start here)."""
    params = urllib.parse.urlencode({
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "scope": ",".join(scopes),
        "response_type": "code",
        "state": state,
    })
    return f"{host}/{GRAPH_VERSION}/dialog/oauth?{params}"


def build_instagram_auth_url(app_id: str, redirect_uri: str, scopes: list[str],
                             state: str) -> str:
    """Instagram Login authorize URL (Instagram Login path)."""
    params = urllib.parse.urlencode({
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "scope": ",".join(scopes),
        "response_type": "code",
        "state": state,
    })
    return f"https://www.instagram.com/oauth/authorize?{params}"


def exchange_code(app_id: str, app_secret: str, redirect_uri: str,
                  code: str, host: str = FB_GRAPH_HOST) -> dict:
    """Exchange an auth code for a short-lived user access token.
    Returns {"ok": True, "access_token": ...} or {"ok": False, "error": ...}."""
    data = request("POST", f"{host}/{GRAPH_VERSION}/oauth/access_token", data={
        "client_id": app_id, "client_secret": app_secret,
        "redirect_uri": redirect_uri, "code": code,
    })
    if data.get("_http_error") or not data.get("access_token"):
        return {"ok": False, "error": _error_message(data, "Meta would not exchange the login code.")}
    return {"ok": True, "access_token": str(data["access_token"]),
            "expires_in": int(data.get("expires_in") or 0)}


def exchange_long_lived_token(app_id: str, app_secret: str,
                              short_token: str, host: str = FB_GRAPH_HOST) -> dict:
    """Swap a short-lived user token for a 60-day long-lived token.
    Returns {"ok": True, "access_token": ..., "expires_in": ...}."""
    data = request("GET", f"{host}/{GRAPH_VERSION}/oauth/access_token?" + urllib.parse.urlencode({
        "grant_type": "fb_exchange_token", "client_id": app_id,
        "client_secret": app_secret, "fb_exchange_token": short_token,
    }))
    if data.get("_http_error") or not data.get("access_token"):
        return {"ok": False, "error": _error_message(data, "Meta would not give a long-lived token.")}
    return {"ok": True, "access_token": str(data["access_token"]),
            "expires_in": int(data.get("expires_in") or 0)}


def list_pages(user_token: str) -> dict:
    """Pages the user manages: [{id, name, access_token}] (the Page
    token is what publishes). Returns {"ok": True, "pages": [...]}."""
    data = _get(f"{FB_GRAPH_HOST}/{GRAPH_VERSION}/me/accounts?fields=id,name,access_token&limit=100",
                user_token)
    if data.get("_http_error"):
        return {"ok": False, "error": _error_message(data, "Meta would not list your Pages.")}
    pages = data.get("data") if isinstance(data.get("data"), list) else []
    cleaned = []
    for page in pages:
        if not isinstance(page, dict) or not page.get("id"):
            continue
        cleaned.append({"id": str(page["id"]), "name": str(page.get("name") or ""),
                        "access_token": str(page.get("access_token") or "")})
    return {"ok": True, "pages": cleaned}


def get_instagram_account(page_id: str, page_token: str) -> dict:
    """The Instagram professional account linked to a Page (or an
    empty account id when the Page has no linked IG account)."""
    data = _get(f"{FB_GRAPH_HOST}/{GRAPH_VERSION}/{page_id}?fields=instagram_business_account",
                page_token)
    if data.get("_http_error"):
        return {"ok": False, "error": _error_message(data, "Meta would not read that Page.")}
    linked = data.get("instagram_business_account") or {}
    ig_id = str(linked.get("id") or "")
    if not ig_id:
        return {"ok": True, "instagram_user_id": "", "not_linked": True}
    return {"ok": True, "instagram_user_id": ig_id}


def get_instagram_profile(ig_user_id: str, token: str, host: str = IG_GRAPH_HOST) -> dict:
    """Username + account type for an IG user id (proves it is a
    professional account before publishing)."""
    data = _get(f"{host}/{GRAPH_VERSION}/{ig_user_id}?fields=id,username,account_type",
                token)
    if data.get("_http_error"):
        return {"ok": False, "error": _error_message(data, "Meta would not read that Instagram account.")}
    return {"ok": True, "id": str(data.get("id") or ""), "username": str(data.get("username") or ""),
            "account_type": str(data.get("account_type") or "")}


# --- Instagram Reel publish -------------------------------------------------

def create_ig_container(ig_user_id: str, token: str, video_url: str,
                        caption: str, host: str = IG_GRAPH_HOST) -> dict:
    """Step 1: create the Reel media container. Returns
    {"ok": True, "container_id": ...} or {"ok": False, "error": ...}."""
    data = _post_form(f"{host}/{GRAPH_VERSION}/{ig_user_id}/media", token, {
        "media_type": "REELS", "video_url": video_url,
        "caption": caption[:2200], "share_to_feed": "true",
    })
    if data.get("_http_error") or not data.get("id"):
        return {"ok": False, "error": _error_message(data, "Instagram would not create the Reel container.")}
    return {"ok": True, "container_id": str(data["id"])}


def get_ig_container_status(container_id: str, token: str, host: str = IG_GRAPH_HOST) -> dict:
    """Step 2: one poll. Returns {"ok": True, "status_code": ...}."""
    data = _get(f"{host}/{GRAPH_VERSION}/{container_id}?fields=status_code,status",
                token)
    if data.get("_http_error"):
        return {"ok": False, "error": _error_message(data, "Instagram would not report the container status.")}
    return {"ok": True, "status_code": str(data.get("status_code") or ""),
            "status": str(data.get("status") or "")}


def publish_ig_container(ig_user_id: str, token: str, container_id: str,
                         host: str = IG_GRAPH_HOST) -> dict:
    """Step 3: publish the finished container. Returns
    {"ok": True, "media_id": ...} or {"ok": False, "error": ...}."""
    data = _post_form(f"{host}/{GRAPH_VERSION}/{ig_user_id}/media_publish", token,
                      {"creation_id": container_id})
    if data.get("_http_error") or not data.get("id"):
        return {"ok": False, "error": _error_message(data, "Instagram would not publish the Reel.")}
    return {"ok": True, "media_id": str(data["id"])}


def get_ig_permalink(media_id: str, token: str, host: str = IG_GRAPH_HOST) -> str:
    """The public link for a published Reel ('' when Meta will not say)."""
    data = _get(f"{host}/{GRAPH_VERSION}/{media_id}?fields=permalink", token)
    if data.get("_http_error"):
        return ""
    return str(data.get("permalink") or "")


def publish_instagram_reel(ig_user_id: str, token: str, video_url: str,
                           caption: str, host: str = IG_GRAPH_HOST,
                           poll_sec: float = IG_CONTAINER_POLL_SEC,
                           timeout_sec: float = IG_CONTAINER_TIMEOUT_SEC) -> dict:
    """The whole container dance: create -> poll until FINISHED ->
    publish. Returns {"ok": True, "media_id": ..., "url": ...} or
    {"ok": False, "error": ..., "stage": ...}. A container that ends
    in ERROR is reported honestly, never as published."""
    created = create_ig_container(ig_user_id, token, video_url, caption, host)
    if not created.get("ok"):
        return {"ok": False, "error": created["error"], "stage": "create_container"}
    container_id = created["container_id"]
    deadline = time.time() + timeout_sec
    while True:
        status = get_ig_container_status(container_id, token, host)
        if not status.get("ok"):
            return {"ok": False, "error": status["error"], "stage": "poll_container",
                    "container_id": container_id}
        code = status["status_code"]
        if code == "FINISHED":
            break
        if code == "ERROR":
            return {"ok": False, "error": "Instagram could not process this video (container error). Try a shorter clip.",
                    "stage": "poll_container", "container_id": container_id}
        if time.time() >= deadline:
            return {"ok": False, "error": "Instagram is still processing this video — try again in a few minutes.",
                    "stage": "poll_container", "container_id": container_id,
                    "processing": True}
        time.sleep(poll_sec)
    published = publish_ig_container(ig_user_id, token, container_id, host)
    if not published.get("ok"):
        return {"ok": False, "error": published["error"], "stage": "publish",
                "container_id": container_id}
    media_id = published["media_id"]
    url = get_ig_permalink(media_id, token, host) or f"https://www.instagram.com/p/{media_id}/"
    return {"ok": True, "media_id": media_id, "url": url, "container_id": container_id}


# --- Facebook Page Reel publish ----------------------------------------------

def start_fb_reel_upload(page_id: str, page_token: str) -> dict:
    """Step 1: open the upload session. Returns
    {"ok": True, "video_id": ..., "upload_url": ...}."""
    data = _post_form(f"{FB_GRAPH_HOST}/{GRAPH_VERSION}/{page_id}/video_reels",
                      page_token, {"upload_phase": "start"})
    if data.get("_http_error") or not data.get("video_id"):
        return {"ok": False, "error": _error_message(data, "Facebook would not start the Reel upload.")}
    return {"ok": True, "video_id": str(data["video_id"]),
            "upload_url": str(data.get("upload_url") or "")}


def upload_fb_reel_bytes(upload_url: str, page_token: str, video_bytes: bytes,
                         file_size: int) -> dict:
    """Step 2: send the bytes to rupload. The auth scheme here is
    ``OAuth``, not ``Bearer`` — the wrong word silently fails."""
    data = request("POST", upload_url, raw_body=video_bytes,
                   headers={"Authorization": f"OAuth {page_token}",
                            "Content-Type": "application/octet-stream",
                            "offset": "0", "file_size": str(file_size)})
    if data.get("_http_error"):
        return {"ok": False, "error": _error_message(data, "Facebook would not take the video bytes.")}
    return {"ok": True}


def finish_fb_reel_upload(page_id: str, page_token: str, video_id: str,
                          description: str) -> dict:
    """Step 3: publish the Reel. Returns {"ok": True} or an error."""
    data = _post_form(f"{FB_GRAPH_HOST}/{GRAPH_VERSION}/{page_id}/video_reels",
                      page_token, {"video_id": video_id, "upload_phase": "finish",
                                   "video_state": "PUBLISHED", "description": description[:5000]})
    if data.get("_http_error"):
        return {"ok": False, "error": _error_message(data, "Facebook would not publish the Reel.")}
    return {"ok": True, "video_id": video_id}


def get_fb_video_status(video_id: str, page_token: str) -> dict:
    """One status poll: {"ok": True, "status": ..., "video_status": ...}."""
    data = _get(f"{FB_GRAPH_HOST}/{GRAPH_VERSION}/{video_id}?fields=status", page_token)
    if data.get("_http_error"):
        return {"ok": False, "error": _error_message(data, "Facebook would not report the Reel status.")}
    status = data.get("status") or {}
    return {"ok": True, "status": str(status.get("video_status") or status.get("status") or ""),
            "raw": status}


def publish_facebook_reel(page_id: str, page_token: str, video_bytes: bytes,
                          description: str,
                          poll_sec: float = FB_REEL_POLL_SEC,
                          timeout_sec: float = FB_REEL_TIMEOUT_SEC) -> dict:
    """The whole Reels flow: start -> upload bytes -> finish -> poll
    until ready. Returns {"ok": True, "video_id": ..., "url": ...} or
    {"ok": False, "error": ..., "stage": ...}. "processing" is
    reported honestly when Meta is still working on it after the
    poll budget."""
    started = start_fb_reel_upload(page_id, page_token)
    if not started.get("ok"):
        return {"ok": False, "error": started["error"], "stage": "start_upload"}
    video_id = started["video_id"]
    uploaded = upload_fb_reel_bytes(started["upload_url"], page_token, video_bytes,
                                    len(video_bytes))
    if not uploaded.get("ok"):
        return {"ok": False, "error": uploaded["error"], "stage": "upload_bytes",
                "video_id": video_id}
    finished = finish_fb_reel_upload(page_id, page_token, video_id, description)
    if not finished.get("ok"):
        return {"ok": False, "error": finished["error"], "stage": "finish",
                "video_id": video_id}
    deadline = time.time() + timeout_sec
    while True:
        status = get_fb_video_status(video_id, page_token)
        if status.get("ok"):
            state = (status.get("status") or "").lower()
            if state in ("ready", "upload_complete", "published"):
                break
            if state in ("error", "expired", "upload_failed"):
                return {"ok": False, "error": f"Facebook could not process this Reel (status: {state}).",
                        "stage": "poll_status", "video_id": video_id}
        if time.time() >= deadline:
            return {"ok": True, "video_id": video_id,
                    "url": f"https://www.facebook.com/watch/?v={video_id}",
                    "processing": True}
        time.sleep(poll_sec)
    return {"ok": True, "video_id": video_id,
            "url": f"https://www.facebook.com/watch/?v={video_id}"}
