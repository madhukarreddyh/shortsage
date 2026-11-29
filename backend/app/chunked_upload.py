"""Chunked / resumable video upload for ShortSage.

Slow, unstable mobile data (0.5 KB/s 4G) kills a single-shot POST:
one dropped connection loses the whole file and the user starts
from zero. This module splits the upload into ~5 MB chunks, each
uploaded and confirmed separately, so a drop only loses the chunk
in flight and the client resumes from the last confirmed chunk.

Endpoints (registered in main.py, next to POST /api/upload):
  POST /api/upload/chunks/init            create a session
  POST /api/upload/chunks/{id}/{index}    store one chunk (raw bytes)
  GET  /api/upload/chunks/{id}            resume status (received indexes)
  POST /api/upload/chunks/{id}/complete   assemble + run the normal pipeline
  DELETE /api/upload/chunks/{id}          abandon + delete

Rate limits: the middleware counts /api/upload/* as one "upload"
(5/hour). Chunk init / PUT / status / abort are parts of ONE upload,
so rate_limits._rule_for maps them to "general" and only the
complete call counts as an upload, once, at completion.

Storage: <data>/chunked_uploads/<upload_id>/meta.json + one file per
chunk index. The session survives a server restart (it is on disk),
and abandoned sessions older than 24h are swept at init time.
Completing deletes the chunk files but keeps the meta (with the
result) until the sweep, so a retried complete returns the same
project instead of uploading twice.
"""

import json
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path

from . import security as security_mod
from .plans import get_plan

logger = logging.getLogger("shortsage.chunked_upload")

DEFAULT_CHUNK_SIZE = 5 * 1024 * 1024  # 5 MB chunks
MIN_CHUNK_SIZE = 256 * 1024  # a client may ask for smaller chunks
MAX_CHUNK_SIZE = 5 * 1024 * 1024
STALE_SECONDS = 24 * 3600  # abandoned sessions are swept after 24h

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_DATA_DIR")
_DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
_CHUNK_ENV = os.environ.get("SHORTSAGE_CHUNKED_UPLOADS_DIR")
CHUNK_ROOT = Path(_CHUNK_ENV) if _CHUNK_ENV else _DATA_DIR / "chunked_uploads"


class ChunkedUploadError(ValueError):
    """A chunked-upload failure with an HTTP status for the API layer."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


class SessionNotFound(ChunkedUploadError):
    """Unknown upload id, or an id owned by someone else (404 either
    way, so one user can never probe another user's sessions)."""

    def __init__(self):
        super().__init__("Upload session not found.", 404)


# One lock per upload id (plus a lock for the lock dict itself), so
# two chunk PUTs for the same session never interleave a meta write.
_locks_lock = threading.Lock()
_locks: dict[str, threading.Lock] = {}


def _lock_for(upload_id: str) -> threading.Lock:
    with _locks_lock:
        lock = _locks.get(upload_id)
        if lock is None:
            lock = threading.Lock()
            _locks[upload_id] = lock
        return lock


def total_chunks_for(total_size: int, chunk_size: int) -> int:
    return (total_size + chunk_size - 1) // chunk_size


def expected_chunk_size(index: int, total_size: int, chunk_size: int, total_chunks: int) -> int:
    if index == total_chunks - 1:
        return total_size - chunk_size * (total_chunks - 1)
    return chunk_size


def _session_dir(upload_id: str) -> Path:
    # The id is a server-generated uuid hex — no user input reaches
    # the path, so there is no traversal to guard against here.
    return CHUNK_ROOT / upload_id


def _meta_path(upload_id: str) -> Path:
    return _session_dir(upload_id) / "meta.json"


def _chunk_path(upload_id: str, index: int) -> Path:
    return _session_dir(upload_id) / f"{index:06d}.chunk"


def _read_meta(upload_id: str) -> dict | None:
    try:
        return json.loads(_meta_path(upload_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_meta(upload_id: str, meta: dict) -> None:
    meta["updated_at"] = int(time.time())
    path = _meta_path(upload_id)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _load_session(upload_id: str, owner_email: str) -> dict:
    """The session record, or 404 when it does not exist, belongs to
    someone else, or is already completed (a completed session's
    chunks are gone — only its stored result answers a repeat
    complete)."""
    meta = _read_meta(upload_id)
    if meta is None or meta.get("owner_email") != owner_email:
        raise SessionNotFound
    return meta


def create_session(
    owner_email: str,
    filename: str,
    content_type: str,
    total_size: int,
    chunk_size: int | None,
    plan_slug: str,
    workspace_id: str | None,
    name: str | None,
) -> dict:
    """Create a chunked upload session. Validates the file (extension
    + MIME) and the plan size cap on the TOTAL size up front, so a
    too-big or bad file fails before any byte is uploaded. Returns
    the public session record."""
    plan = get_plan(plan_slug)
    if plan is None:
        raise ChunkedUploadError(f"Unknown plan: {plan_slug}.")
    if total_size <= 0:
        raise ChunkedUploadError("File is empty.")
    if total_size > plan.max_upload_mb * 1024 * 1024:
        raise ChunkedUploadError(
            f"File is too big: over {plan.max_upload_mb} MB "
            f"(max {plan.max_upload_mb} MB on the {plan.name} plan)."
        )
    # Extension + MIME + size, same validator the single-shot upload
    # uses — a bad file fails here, before any chunk lands.
    try:
        security_mod.validate_upload_file(filename, content_type, total_size, plan.max_upload_mb)
    except ValueError as e:
        raise ChunkedUploadError(str(e)) from e
    size = chunk_size or DEFAULT_CHUNK_SIZE
    size = max(MIN_CHUNK_SIZE, min(MAX_CHUNK_SIZE, int(size)))
    total_chunks = total_chunks_for(total_size, size)
    upload_id = uuid.uuid4().hex
    now = int(time.time())
    meta = {
        "upload_id": upload_id,
        "owner_email": owner_email,
        "filename": filename,
        "content_type": content_type,
        "total_size": total_size,
        "chunk_size": size,
        "total_chunks": total_chunks,
        "plan_slug": plan_slug,
        "workspace_id": workspace_id,
        "name": (name or "").strip() or None,
        "received": {},
        "created_at": now,
        "updated_at": now,
        "completed": False,
        "result": None,
    }
    CHUNK_ROOT.mkdir(parents=True, exist_ok=True)
    _session_dir(upload_id).mkdir(parents=True, exist_ok=True)
    _write_meta(upload_id, meta)
    sweep_stale()
    return _public(meta)


def _public(meta: dict) -> dict:
    return {
        "upload_id": meta["upload_id"],
        "filename": meta["filename"],
        "total_size": meta["total_size"],
        "chunk_size": meta["chunk_size"],
        "total_chunks": meta["total_chunks"],
        "received": sorted(int(i) for i in meta.get("received", {})),
        "completed": bool(meta.get("completed")),
    }


def get_status(upload_id: str, owner_email: str) -> dict:
    """Resume status: which chunk indexes are already confirmed on
    the server. A client that dropped out asks here and uploads only
    the missing indexes."""
    meta = _load_session(upload_id, owner_email)
    return _public(meta)


def put_chunk(upload_id: str, owner_email: str, index: int, data: bytes) -> dict:
    """Store one chunk. Out-of-order is fine (each index is its own
    file). A duplicate chunk with the same size is accepted
    idempotently — the client never needs to know whether its last
    PUT landed before the connection dropped."""
    with _lock_for(upload_id):
        meta = _load_session(upload_id, owner_email)
        if meta.get("completed"):
            raise ChunkedUploadError("This upload is already complete.", 409)
        total_chunks = int(meta["total_chunks"])
        if index < 0 or index >= total_chunks:
            raise ChunkedUploadError(
                f"Chunk index {index} is out of range (0..{total_chunks - 1}).")
        want = expected_chunk_size(
            index, int(meta["total_size"]), int(meta["chunk_size"]), total_chunks)
        if len(data) != want:
            raise ChunkedUploadError(
                f"Chunk {index} is {len(data)} bytes, expected {want}.")
        path = _chunk_path(upload_id, index)
        received = meta.setdefault("received", {})
        if path.exists() and path.stat().st_size == len(data):
            # Duplicate: already stored, same bytes — confirm it.
            return _public(meta)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        received[str(index)] = len(data)
        _write_meta(upload_id, meta)
        return _public(meta)


def missing_chunks(meta: dict) -> list[int]:
    received = {int(i) for i in meta.get("received", {})}
    return [i for i in range(int(meta["total_chunks"])) if i not in received]


def assemble(upload_id: str, owner_email: str) -> tuple[str, dict]:
    """Verify every chunk is present, then stream them in order into
    a temp file and return (tmp_path, meta). The caller owns the temp
    file and must delete it. Raises 422 naming the missing chunks
    when the upload is incomplete."""
    with _lock_for(upload_id):
        meta = _load_session(upload_id, owner_email)
        if meta.get("completed"):
            raise ChunkedUploadError("This upload is already complete.", 409)
        missing = missing_chunks(meta)
        if missing:
            raise ChunkedUploadError(
                "Upload is incomplete — missing chunk(s): "
                + ", ".join(str(i) for i in missing)
                + ". Upload them first, then complete.")
        total_size = int(meta["total_size"])
        fd, tmp_path = tempfile.mkstemp(prefix="shortsage-chunked-", suffix=".tmp")
        written = 0
        try:
            with os.fdopen(fd, "wb") as out:
                for i in range(int(meta["total_chunks"])):
                    with open(_chunk_path(upload_id, i), "rb") as src:
                        while True:
                            buf = src.read(1024 * 1024)
                            if not buf:
                                break
                            out.write(buf)
                            written += len(buf)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        if written != total_size:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise ChunkedUploadError(
                f"Assembled file is {written} bytes, expected {total_size}.")
        return tmp_path, meta


def mark_completed(upload_id: str, owner_email: str, result: dict) -> dict:
    """Record the pipeline result and delete the chunk files (the
    bytes now live in storage). The meta stays until the sweep, so a
    retried complete returns the same result instead of a second
    project."""
    with _lock_for(upload_id):
        meta = _load_session(upload_id, owner_email)
        meta["completed"] = True
        meta["result"] = {
            "project": result.get("project"),
            "job": result.get("job"),
            "queue_position": result.get("queue_position"),
            "storage_backend": result.get("storage_backend"),
            "quality": result.get("quality"),
        }
        for i in range(int(meta["total_chunks"])):
            try:
                _chunk_path(upload_id, i).unlink()
            except OSError:
                pass
        _write_meta(upload_id, meta)
        return meta["result"]


def completed_result(upload_id: str, owner_email: str) -> dict | None:
    """The stored result of an already-completed session, or None."""
    meta = _read_meta(upload_id)
    if meta is None or meta.get("owner_email") != owner_email:
        raise SessionNotFound
    if not meta.get("completed"):
        return None
    return meta.get("result")


def delete_session(upload_id: str, owner_email: str) -> None:
    """Abandon an upload: delete its chunks and meta."""
    with _lock_for(upload_id):
        meta = _read_meta(upload_id)
        if meta is None or meta.get("owner_email") != owner_email:
            raise SessionNotFound
        shutil.rmtree(_session_dir(upload_id), ignore_errors=True)


def sweep_stale(max_age_seconds: int = STALE_SECONDS) -> int:
    """Delete abandoned sessions older than max_age_seconds. Returns
    how many were removed. Corrupt/unreadable dirs are removed too
    (they can never complete)."""
    removed = 0
    try:
        entries = list(CHUNK_ROOT.iterdir())
    except OSError:
        return 0
    now = int(time.time())
    for entry in entries:
        if not entry.is_dir():
            continue
        meta = None
        try:
            meta = json.loads((entry / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = None
        if meta is None:
            # No readable meta — age by directory mtime.
            try:
                age = now - int(entry.stat().st_mtime)
            except OSError:
                continue
            if age > max_age_seconds:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
            continue
        updated = int(meta.get("updated_at") or meta.get("created_at") or 0)
        if now - updated > max_age_seconds:
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
    return removed
