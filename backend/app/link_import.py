"""Paste-link video import for ShortSage.

A user pastes a link to their own video — YouTube, Google Drive, or a
direct video file — and ShortSage fetches it server-side, then hands
the downloaded file to :func:`uploads.accept_stored_file`, the exact
same intake as a file upload. Everything downstream (validation job,
transcription, highlights, rendering) is identical; nothing about the
pipeline changes.

Server-only: parsing, validation, limits and metering all happen
here, on the server. The frontend never sends a duration, size or
plan — the server re-derives them all.

Supported links:
- YouTube (youtube.com/watch, youtu.be, /shorts, /embed, /live) —
  fetched with yt-dlp (the same binary Live Watch uses), best
  quality within the plan's max resolution.
- Google Drive (drive.google.com/file/d/... and /uc?id=...) —
  downloaded directly. Only links shared as "anyone with the link"
  work; a private file fails with a plain message. Handles Drive's
  large-file confirm flow.
- Direct video URLs (.mp4/.mov/.webm) — plain download with a
  content-type check.

Safety:
- Host allowlist: YouTube + Drive hosts for their kinds; direct
  URLs may live on any host, but every host is SSRF-checked.
- SSRF: http(s) only, no credentials in the URL, the host must
  resolve to a public IP (loopback, RFC1918, link-local, multicast
  and reserved ranges are refused). Redirects are followed at most
  5 times and the final host is re-checked.
- A download is capped at the plan's max upload size AS the bytes
  arrive, with a wall-clock timeout; YouTube duration is checked
  from metadata BEFORE any byte is downloaded.

Test hooks (env, never trusted from the client):
- ``LINK_IMPORT_YTDLP_BIN`` — yt-dlp binary to use (tests point it
  at a stub).
- ``LINK_IMPORT_YTDLP_INSECURE_TLS=1`` — retry a yt-dlp call once
  with --no-check-certificates after a CERTIFICATE_VERIFY_FAILED
  (same rule as Live Watch: only for a MITM egress proxy).
- ``LINK_IMPORT_ALLOW_PRIVATE_HOSTS=1`` — skip the SSRF IP check
  (tests serve a video from a local test server).
"""
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

from . import storage as storage_mod
from . import uploads as uploads_mod
from .plans import get_plan

logger = logging.getLogger("shortsage.link_import")

# ------------------------------------------------------------------ errors


class LinkImportError(ValueError):
    """A plain-words import failure (surfaced as a 422 / failed import)."""


UNSUPPORTED_MESSAGE = (
    "That link is not supported. Paste a YouTube link, a Google Drive "
    "link, or a direct link to a video file (mp4, mov or webm)."
)

# ------------------------------------------------------------------ parsing

YOUTUBE_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com",
    "music.youtube.com", "youtu.be", "www.youtu.be",
}
DRIVE_HOSTS = {"drive.google.com", "www.drive.google.com"}
VIDEO_EXTENSIONS = {"mp4", "mov", "webm"}
EXTENSION_MIME = {"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm"}
MIME_EXTENSION = {v: k for k, v in EXTENSION_MIME.items()}

_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_DRIVE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,}$")


def parse_link(url: str) -> dict:
    """Classify a pasted link. Returns {"kind", ...} or raises
    LinkImportError with a plain message. No network is touched."""
    raw = (url or "").strip()
    if not raw:
        raise LinkImportError("Paste a video link first.")
    if len(raw) > 2048:
        raise LinkImportError("That link is too long.")
    try:
        parts = urlparse(raw)
    except ValueError as e:
        raise LinkImportError("That link does not look like a web link.") from e
    if parts.scheme not in ("http", "https"):
        raise LinkImportError(UNSUPPORTED_MESSAGE)
    if parts.username or parts.password:
        raise LinkImportError("Links with a username or password in them are not allowed.")
    host = (parts.hostname or "").lower()
    if not host:
        raise LinkImportError("That link has no address in it.")
    if host in YOUTUBE_HOSTS:
        video_id = _youtube_id(parts)
        if video_id is None:
            raise LinkImportError(
                "That YouTube link has no video in it. Open the video and copy its link.")
        return {"kind": "youtube", "video_id": video_id, "url": raw}
    if host in DRIVE_HOSTS:
        file_id = _drive_id(parts)
        if file_id is None:
            raise LinkImportError(
                "That Google Drive link has no file in it. Open the file and copy its link.")
        return {"kind": "drive", "file_id": file_id, "url": raw}
    # Direct video URL: the path must end in a video extension.
    path = (parts.path or "").lower()
    ext = path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else ""
    if ext in VIDEO_EXTENSIONS:
        return {"kind": "direct", "url": raw}
    raise LinkImportError(UNSUPPORTED_MESSAGE)


def _youtube_id(parts) -> str | None:
    """The 11-character video id from a YouTube URL, or None."""
    host = (parts.hostname or "").lower()
    if host in ("youtu.be", "www.youtu.be"):
        candidate = (parts.path or "").strip("/").split("/")[0]
        return candidate if _YT_ID_RE.match(candidate) else None
    path = parts.path or ""
    for prefix in ("/shorts/", "/embed/", "/live/", "/v/"):
        if path.startswith(prefix):
            candidate = path[len(prefix):].split("/")[0].split("?")[0]
            return candidate if _YT_ID_RE.match(candidate) else None
    if path == "/watch":
        values = parse_qs(parts.query or {}).get("v") or []
        if values and _YT_ID_RE.match(values[0]):
            return values[0]
    return None


def _drive_id(parts) -> str | None:
    """The file id from a Google Drive URL, or None."""
    path = parts.path or ""
    match = re.search(r"/file/d/([A-Za-z0-9_-]+)", path)
    if match and _DRIVE_ID_RE.match(match.group(1)):
        return match.group(1)
    values = parse_qs(parts.query or {}).get("id") or []
    if values and _DRIVE_ID_RE.match(values[0]):
        return values[0]
    return None


# ------------------------------------------------------------------ SSRF guard

# Networks a fetched host must never resolve to. 198.18.0.0/15 (the
# benchmarking range) is NOT in this list on purpose: this VM's
# egress proxy answers DNS with 198.18.x.x for every public host,
# so blocking it would block the whole public internet here. It is
# allowed only while an egress proxy is configured (see below); on
# a host with real DNS a public name never resolves there.
_BLOCKED_NETWORKS = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/29"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.88.99.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("255.255.255.255/32"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fc00::/7"),
]
_PROXY_RANGE = ipaddress.ip_network("198.18.0.0/15")


def _proxy_configured() -> bool:
    return bool(os.getenv("HTTPS_PROXY") or os.getenv("https_proxy"))


def _ip_blocked(ip: ipaddress._BaseAddress) -> bool:
    if any(ip in net for net in _BLOCKED_NETWORKS):
        return True
    if ip in _PROXY_RANGE and not _proxy_configured():
        return True
    return False


def assert_public_url(url: str) -> None:
    """Refuse a URL whose host resolves to a non-public address.
    Raises LinkImportError. When the test hook
    LINK_IMPORT_ALLOW_PRIVATE_HOSTS=1 is set the check is skipped
    (tests serve video from a local server)."""
    if os.environ.get("LINK_IMPORT_ALLOW_PRIVATE_HOSTS") == "1":
        return
    host = (urlparse(url).hostname or "").lower()
    if host in ("localhost",):
        raise LinkImportError("That link points to this server itself — it cannot be imported.")
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError) as e:
        raise LinkImportError("Could not open that link — its address does not resolve.") from e
    ips = {info[4][0] for info in infos}
    if not ips:
        raise LinkImportError("Could not open that link — its address does not resolve.")
    for raw_ip in sorted(ips):
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            raise LinkImportError("Could not open that link — its address is not valid.") from None
        if _ip_blocked(ip):
            raise LinkImportError(
                "That link points to a private or internal address — it cannot be imported.")


# ------------------------------------------------------------------ http

def _host_is_local(host: str) -> bool:
    """True when a host is loopback/private — it must be reached
    directly, never through the egress proxy (the proxy cannot route
    to it). Only matters when LINK_IMPORT_ALLOW_PRIVATE_HOSTS=1
    lets such hosts through at all (tests serve video locally)."""
    host = (host or "").lower()
    if host in ("localhost",):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        return False
    ips = {info[4][0] for info in infos}
    if not ips:
        return False
    parsed = []
    for raw in ips:
        try:
            parsed.append(ipaddress.ip_address(raw))
        except ValueError:
            return False
    return all(_ip_blocked(ip) for ip in parsed)


def _httpx_client(timeout: httpx.Timeout, url: str | None = None) -> httpx.Client:
    # Same proxy rule as security_store: this VM's NO_PROXY list
    # breaks httpx's env parsing (bracketed IPv6), so env is not
    # trusted and the proxy is passed explicitly. Local hosts bypass
    # the proxy entirely — it cannot route to them.
    #
    # TLS: httpx verifies with certifi by default and ignores the
    # SSL_CERT_FILE env var, but this VM's egress proxy MITMs TLS
    # and its CA lives in that bundle (the same bundle curl uses).
    # Without it every public HTTPS download fails with
    # CERTIFICATE_VERIFY_FAILED even though the chain is fine. So
    # the client verifies against the env bundle when present, and
    # against certifi's default bundle otherwise — verification is
    # never disabled, the trust store is only extended to the
    # environment's own CA. On a real deploy without the proxy,
    # SSL_CERT_FILE is unset and nothing changes.
    proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    if url is not None and _host_is_local(urlparse(url).hostname or ""):
        proxy = None
    verify: str | bool = os.environ.get("SSL_CERT_FILE") or True
    return httpx.Client(trust_env=False, proxy=proxy, timeout=timeout,
                        follow_redirects=True, max_redirects=5,
                        verify=verify)


def _sniff_video_ext(path: str) -> str | None:
    """mp4 / mov / webm from the file's first bytes, or None."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return None
    if len(head) >= 4 and head[0:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    if len(head) >= 8 and head[4:8] == b"ftyp":
        brand = head[8:12] if len(head) >= 12 else b""
        return "mov" if brand == b"qt  " else "mp4"
    return None


# ------------------------------------------------------------------ yt-dlp

def _ytdlp_bin() -> str:
    explicit = os.environ.get("LINK_IMPORT_YTDLP_BIN")
    if explicit:
        return explicit
    import shutil

    venv_bin = Path(__file__).resolve().parent.parent / ".venv" / "bin" / "yt-dlp"
    if venv_bin.exists():
        return str(venv_bin)
    return shutil.which("yt-dlp") or "yt-dlp"


def _source_max_height(plan) -> int:
    """The source height cap for a plan, from its quality string
    ("720x1280" -> 720, "1080x1920" -> 1080, "2160x3840" -> 2160)."""
    try:
        parts = (plan.quality or "").lower().split("x")
        return min(int(parts[0]), int(parts[1]))
    except (ValueError, IndexError, AttributeError):
        return int(getattr(plan, "max_export_height", 1080) or 1080)


def _ytdlp_format(max_height: int) -> str:
    return f"bv*[height<={max_height}]+ba/b[height<={max_height}]/b"


def _run_ytdlp(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    """Run yt-dlp once; on a TLS verification failure retry once
    with --no-check-certificates only when the env flag allows it
    (same MITM-proxy rule as Live Watch)."""
    cmd = [_ytdlp_bin()] + args
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as e:
        raise LinkImportError("The video downloader is not installed on this server.") from e
    except subprocess.TimeoutExpired as e:
        raise LinkImportError("YouTube took too long to answer — try again.") from e
    if proc.returncode != 0 and "CERTIFICATE_VERIFY_FAILED" in (proc.stderr or ""):
        if os.environ.get("LINK_IMPORT_YTDLP_INSECURE_TLS") == "1":
            logger.warning("link_import: TLS verification failed (MITM egress proxy); "
                           "retrying yt-dlp once with --no-check-certificates")
            try:
                proc = subprocess.run(cmd + ["--no-check-certificates"],
                                      capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired as e:
                raise LinkImportError("YouTube took too long to answer — try again.") from e
        else:
            raise LinkImportError("Could not open that YouTube video right now (TLS verification failed).")
    return proc


def _youtube_metadata(url: str, plan) -> dict:
    """Metadata for a YouTube video (no download). Checks the plan's
    max duration and max size BEFORE any byte is fetched. Raises
    LinkImportError with a plain message."""
    max_height = _source_max_height(plan)
    proc = _run_ytdlp(["--no-playlist", "--no-warnings", "-j",
                       "-f", _ytdlp_format(max_height), url], timeout=90)
    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        last = err.splitlines()[-1][:200] if err.splitlines() else "yt-dlp failed"
        if "Private video" in err or "Video unavailable" in err:
            raise LinkImportError("That YouTube video is unavailable or private.")
        if "is a live" in err.lower() or "live stream" in err.lower():
            raise LinkImportError("Live videos cannot be imported — paste a link to a finished video.")
        raise LinkImportError(f"Could not open that YouTube video — {last}")
    try:
        info = json.loads((proc.stdout or "").strip().splitlines()[0])
    except (ValueError, IndexError) as e:
        raise LinkImportError("Could not read that YouTube video's details — try again.") from e
    if info.get("is_live"):
        raise LinkImportError("Live videos cannot be imported — paste a link to a finished video.")
    duration = info.get("duration")
    if duration is not None:
        try:
            duration = float(duration)
        except (TypeError, ValueError):
            duration = None
    if duration is not None:
        max_sec = plan.max_video_minutes * 60
        if duration > max_sec:
            minutes = duration / 60
            raise LinkImportError(
                f"This video is {minutes:.0f} minutes long — the {plan.name} plan "
                f"allows max {plan.max_video_minutes} minutes per video.")
    size = info.get("filesize_approx") or info.get("filesize")
    max_bytes = plan.max_upload_mb * 1024 * 1024
    if size is not None:
        try:
            size = int(size)
        except (TypeError, ValueError):
            size = None
    if size is not None and size > max_bytes:
        raise LinkImportError(
            f"This video is about {size // (1024 * 1024)} MB — the {plan.name} plan "
            f"allows max {plan.max_upload_mb} MB per video.")
    return {
        "title": (info.get("title") or "").strip() or None,
        "duration_sec": duration,
        "size_bytes": size,
    }


def _download_youtube(url: str, dest_dir: Path, max_bytes: int, max_height: int,
                      progress_cb, timeout: int = 1800) -> tuple[str, str]:
    """Download a YouTube video with yt-dlp into dest_dir. Returns
    (path, filename). Progress is polled from the growing file."""
    out_template = str(dest_dir / "video.%(ext)s")
    cmd = [_ytdlp_bin(), "--no-playlist", "--no-warnings", "--no-part",
           "--no-progress", "-f", _ytdlp_format(max_height),
           "--merge-output-format", "mp4", "-o", out_template, url]
    insecure = os.environ.get("LINK_IMPORT_YTDLP_INSECURE_TLS") == "1"
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + timeout
    stderr_tail = ""
    try:
        while proc.poll() is None:
            if time.monotonic() > deadline:
                proc.kill()
                raise LinkImportError("The download took too long — try again later.")
            downloaded = sum(p.stat().st_size for p in dest_dir.iterdir() if p.is_file())
            if downloaded > max_bytes:
                proc.kill()
                raise LinkImportError(
                    f"This video is over the plan's size limit ({max_bytes // (1024 * 1024)} MB).")
            progress_cb(downloaded, None)
            time.sleep(0.5)
        _out, err = proc.communicate()
        stderr_tail = err or ""
    except LinkImportError:
        try:
            proc.kill()
        except OSError:
            pass
        raise
    if proc.returncode != 0 and "CERTIFICATE_VERIFY_FAILED" in stderr_tail and insecure:
        logger.warning("link_import: TLS verification failed (MITM egress proxy); "
                       "retrying yt-dlp download once with --no-check-certificates")
        return _download_youtube_retry(cmd, dest_dir, max_bytes, progress_cb, timeout)
    if proc.returncode != 0:
        err = (stderr_tail or "").strip()
        last = err.splitlines()[-1][:200] if err.splitlines() else "yt-dlp failed"
        if "Private video" in err or "Video unavailable" in err:
            raise LinkImportError("That YouTube video is unavailable or private.")
        raise LinkImportError(f"The YouTube download failed — {last}")
    files = [p for p in dest_dir.iterdir() if p.is_file()]
    if not files:
        raise LinkImportError("The YouTube download finished but no video file arrived.")
    path = max(files, key=lambda p: p.stat().st_size)
    return str(path), path.name


def _download_youtube_retry(cmd, dest_dir, max_bytes, progress_cb, timeout):
    """The --no-check-certificates retry for a download."""
    proc = subprocess.Popen(cmd + ["--no-check-certificates"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + timeout
    try:
        while proc.poll() is None:
            if time.monotonic() > deadline:
                proc.kill()
                raise LinkImportError("The download took too long — try again later.")
            downloaded = sum(p.stat().st_size for p in dest_dir.iterdir() if p.is_file())
            if downloaded > max_bytes:
                proc.kill()
                raise LinkImportError(
                    f"This video is over the plan's size limit ({max_bytes // (1024 * 1024)} MB).")
            progress_cb(downloaded, None)
            time.sleep(0.5)
        _out, err = proc.communicate()
    except LinkImportError:
        try:
            proc.kill()
        except OSError:
            pass
        raise
    if proc.returncode != 0:
        err = (err or "").strip()
        last = err.splitlines()[-1][:200] if err.splitlines() else "yt-dlp failed"
        raise LinkImportError(f"The YouTube download failed — {last}")
    files = [p for p in dest_dir.iterdir() if p.is_file()]
    if not files:
        raise LinkImportError("The YouTube download finished but no video file arrived.")
    path = max(files, key=lambda p: p.stat().st_size)
    return str(path), path.name


# ------------------------------------------------------------------ Drive

_DRIVE_PRIVATE_MARKERS = [
    "does not exist",
    "you need access",
    "request access",
    "needs your permission",
    "can't view or download this file",
    "is not available",
]
_DRIVE_QUOTA_MARKERS = [
    "download quota",
    "too many users have viewed or downloaded",
    "exceeded the download",
]


def drive_error_from_html(html: str) -> str | None:
    """A plain message when a Drive HTML page is an error page, else
    None (the page is a download-warning page, which is fine)."""
    low = (html or "").lower()
    if any(m in low for m in _DRIVE_QUOTA_MARKERS):
        return ("Too many people downloaded this file, so Google blocked it for now. "
                "Try again later, or upload the file instead.")
    if any(m in low for m in _DRIVE_PRIVATE_MARKERS):
        return ("That Google Drive file is private. Make it 'Anyone with the link' "
                "and try again, or upload the file instead.")
    if "sign in" in low and "accounts.google.com" in low:
        return ("That Google Drive file is private. Make it 'Anyone with the link' "
                "and try again, or upload the file instead.")
    return None


def _drive_filename(headers) -> str | None:
    disp = headers.get("content-disposition") or ""
    match = re.search(r"filename\*=UTF-8''([^;]+)", disp)
    if match:
        from urllib.parse import unquote

        return unquote(match.group(1)).strip('"')
    match = re.search(r'filename="([^"]+)"', disp)
    if match:
        return match.group(1)
    match = re.search(r"filename=([^;]+)", disp)
    if match:
        return match.group(1).strip().strip('"')
    return None


def _download_drive(file_id: str, dest_dir: Path, max_bytes: int,
                    progress_cb, timeout: int = 1800) -> tuple[str, str]:
    """Download a Drive file (public link only). Handles the
    large-file confirm flow. Returns (path, filename)."""
    timeout_cfg = httpx.Timeout(connect=15.0, read=120.0, write=30.0, pool=15.0)
    base = f"https://drive.google.com/uc?export=download&id={file_id}"
    dest = dest_dir / "video"
    downloaded = 0
    t0 = time.monotonic()
    with _httpx_client(timeout_cfg, url=base) as client:
        # Step 1: the landing page — a small HTML page carrying the
        # confirm token for large files, or an error page.
        try:
            first = client.get(base, timeout=timeout_cfg)
        except httpx.HTTPError as e:
            raise LinkImportError("Could not reach Google Drive — check the link and try again.") from e
        if str(first.url).startswith("https://accounts.google.com"):
            raise LinkImportError(
                "That Google Drive file is private. Make it 'Anyone with the link' "
                "and try again, or upload the file instead.")
        ctype = (first.headers.get("content-type") or "").lower()
        if "text/html" in ctype:
            html = first.text
            err = drive_error_from_html(html)
            if err:
                raise LinkImportError(err)
            match = re.search(r"confirm=([0-9A-Za-z_\-]+)", html)
            token = match.group(1) if match else None
            if not token:
                # The newer usercontent host accepts a plain confirm=t.
                url = (f"https://drive.usercontent.google.com/download?id={file_id}"
                       f"&export=download&confirm=t")
            else:
                url = base + f"&confirm={token}"
            try:
                resp = client.get(url, timeout=timeout_cfg)
            except httpx.HTTPError as e:
                raise LinkImportError("Could not reach Google Drive — check the link and try again.") from e
            if str(resp.url).startswith("https://accounts.google.com"):
                raise LinkImportError(
                    "That Google Drive file is private. Make it 'Anyone with the link' "
                    "and try again, or upload the file instead.")
            ctype = (resp.headers.get("content-type") or "").lower()
            if "text/html" in ctype:
                err = drive_error_from_html(resp.text)
                raise LinkImportError(err or "Google Drive would not give that file — check the link.")
        else:
            resp = first
        filename = _drive_filename(resp.headers)
        total = resp.headers.get("content-length")
        try:
            total_bytes = int(total) if total else None
        except ValueError:
            total_bytes = None
        if total_bytes is not None and total_bytes > max_bytes:
            raise LinkImportError(
                f"This video is about {total_bytes // (1024 * 1024)} MB — over the plan's size limit.")
        try:
            with open(dest, "wb") as out:
                for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                    if time.monotonic() - t0 > timeout:
                        raise LinkImportError("The download took too long — try again later.")
                    downloaded += len(chunk)
                    if downloaded > max_bytes:
                        raise LinkImportError(
                            f"This video is over the plan's size limit ({max_bytes // (1024 * 1024)} MB).")
                    out.write(chunk)
                    progress_cb(downloaded, total_bytes)
        except httpx.HTTPError as e:
            raise LinkImportError("The Google Drive download broke off — try again.") from e
    return str(dest), filename or "video"


# ------------------------------------------------------------------ direct

def _download_direct(url: str, dest_dir: Path, max_bytes: int,
                     progress_cb, timeout: int = 1800) -> tuple[str, str]:
    """Download a direct video URL. Returns (path, filename)."""
    assert_public_url(url)
    timeout_cfg = httpx.Timeout(connect=15.0, read=120.0, write=30.0, pool=15.0)
    dest = dest_dir / "video"
    downloaded = 0
    t0 = time.monotonic()
    with _httpx_client(timeout_cfg, url=url) as client:
        try:
            with client.stream("GET", url, timeout=timeout_cfg) as resp:
                # Redirects are followed by the client — re-check the
                # host we actually landed on before reading a byte.
                assert_public_url(str(resp.url))
                if resp.status_code != 200:
                    raise LinkImportError(
                        f"That link answered {resp.status_code} — the video could not be downloaded.")
                ctype = (resp.headers.get("content-type") or "").lower().split(";")[0].strip()
                if ctype.startswith("text/html"):
                    raise LinkImportError("That link is a web page, not a video file.")
                if ctype and not ctype.startswith("video/") and ctype != "application/octet-stream":
                    raise LinkImportError(
                        f"That link is not a video file (it sent {ctype or 'an unknown type'}).")
                filename = _drive_filename(resp.headers)
                if not filename:
                    filename = "video." + (urlparse(str(resp.url)).path.rsplit(".", 1)[-1].lower()
                                           if "." in urlparse(str(resp.url)).path.rsplit("/", 1)[-1] else "mp4")
                total = resp.headers.get("content-length")
                try:
                    total_bytes = int(total) if total else None
                except ValueError:
                    total_bytes = None
                if total_bytes is not None and total_bytes > max_bytes:
                    raise LinkImportError(
                        f"This video is about {total_bytes // (1024 * 1024)} MB — over the plan's size limit.")
                try:
                    with open(dest, "wb") as out:
                        for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                            if time.monotonic() - t0 > timeout:
                                raise LinkImportError("The download took too long — try again later.")
                            downloaded += len(chunk)
                            if downloaded > max_bytes:
                                raise LinkImportError(
                                    f"This video is over the plan's size limit ({max_bytes // (1024 * 1024)} MB).")
                            out.write(chunk)
                            progress_cb(downloaded, total_bytes)
                except httpx.HTTPError as e:
                    raise LinkImportError("The download broke off — try again.") from e
        except httpx.HTTPError as e:
            raise LinkImportError("Could not open that link — check it and try again.") from e
    return str(dest), filename


# ------------------------------------------------------------------ registry

IMPORTS: dict[str, dict] = {}
_LOCK = threading.Lock()
_TMP_BASE = Path(storage_mod.DATA_DIR) / "link-import-tmp"


def get_import(import_id: str) -> dict | None:
    with _LOCK:
        rec = IMPORTS.get(import_id)
        return dict(rec) if rec else None


def public_record(rec: dict) -> dict:
    """What the status endpoint returns — no internal fields."""
    return {
        "import_id": rec["id"],
        "status": rec["status"],
        "source": rec["source"],
        "title": rec.get("title"),
        "bytes_downloaded": rec.get("bytes_downloaded", 0),
        "total_bytes": rec.get("total_bytes"),
        "error": rec.get("error"),
        "project_id": rec.get("project_id"),
        "job_id": rec.get("job_id"),
    }


def _update(import_id: str, **fields) -> None:
    with _LOCK:
        rec = IMPORTS.get(import_id)
        if rec is not None:
            rec.update(fields)


def start_import(url: str, name: str | None, plan_slug: str,
                 user_email: str, workspace_id: str | None = None) -> dict:
    """Validate a link fast (parse + SSRF + YouTube metadata) and
    start the download in a background thread. Returns the import
    record. Raises LinkImportError (422) when the link is bad — the
    download itself reports through the record."""
    parsed = parse_link(url)
    plan = get_plan(plan_slug)
    if plan is None:
        raise LinkImportError(f"Unknown plan: {plan_slug}.")
    kind = parsed["kind"]
    metadata: dict = {}
    if kind == "youtube":
        metadata = _youtube_metadata(parsed["url"], plan)
    elif kind == "drive":
        assert_public_url("https://drive.google.com")
    else:
        assert_public_url(parsed["url"])
    import_id = str(uuid.uuid4())
    rec = {
        "id": import_id,
        "status": "downloading",
        "source": kind,
        "url": parsed["url"],
        "title": metadata.get("title"),
        "bytes_downloaded": 0,
        "total_bytes": metadata.get("size_bytes"),
        "error": None,
        "project_id": None,
        "job_id": None,
        "user_email": user_email,
        "plan_slug": plan_slug,
        "workspace_id": workspace_id,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    with _LOCK:
        IMPORTS[import_id] = rec
    thread = threading.Thread(
        target=_run_import,
        args=(import_id, parsed, plan, name, metadata),
        name=f"link-import-{import_id[:8]}", daemon=True)
    thread.start()
    return dict(rec)


def _run_import(import_id: str, parsed: dict, plan, name: str | None,
                metadata: dict) -> None:
    """Background thread: download, then the exact upload intake."""
    rec = get_import(import_id)
    if rec is None:
        return
    max_bytes = plan.max_upload_mb * 1024 * 1024
    t0 = time.monotonic()
    # Temp downloads live under the data dir, not /tmp: /tmp here is
    # a 512 MB tmpfs and a video can be up to 5 GB.
    _TMP_BASE.mkdir(parents=True, exist_ok=True)
    tmpdir = Path(tempfile.mkdtemp(prefix="shortsage-link-", dir=str(_TMP_BASE)))
    try:
        def progress(downloaded: int, total):
            _update(import_id, bytes_downloaded=downloaded,
                    total_bytes=total if total is not None else get_import(import_id).get("total_bytes"))

        kind = parsed["kind"]
        if kind == "youtube":
            path, filename = _download_youtube(
                parsed["url"], tmpdir, max_bytes, _source_max_height(plan), progress)
        elif kind == "drive":
            path, filename = _download_drive(parsed["file_id"], tmpdir, max_bytes, progress)
        else:
            path, filename = _download_direct(parsed["url"], tmpdir, max_bytes, progress)
        size_bytes = Path(path).stat().st_size
        if size_bytes == 0:
            raise LinkImportError("The download arrived empty — try again.")
        # The file's real type wins over whatever the link claimed:
        # sniff the magic bytes and fix the name + MIME to match.
        ext = _sniff_video_ext(path)
        if ext is None:
            raise LinkImportError("That file is not a video (mp4, mov or webm).")
        base = (filename or "video").rsplit(".", 1)[0] or "video"
        filename = f"{base}.{ext}"
        content_type = EXTENSION_MIME[ext]
        title = rec.get("title")
        _update(import_id, status="processing", bytes_downloaded=size_bytes)
        result = uploads_mod.accept_stored_file(
            path, filename, content_type, size_bytes,
            name or title, plan.slug, user_email=rec["user_email"],
            workspace_id=rec.get("workspace_id"),
            download_seconds=time.monotonic() - t0,
        )
        _update(import_id, status="done",
                project_id=result["project"]["id"], job_id=result["job"]["id"])
    except LinkImportError as e:
        logger.info("link_import %s failed: %s", import_id, e)
        _update(import_id, status="failed", error=str(e))
    except Exception:  # noqa: BLE001 — a worker thread must never die silently
        logger.exception("link_import %s crashed", import_id)
        _update(import_id, status="failed",
                error="The download failed. Check the link and try again.")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
