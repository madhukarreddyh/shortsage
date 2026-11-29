"""Storage abstraction for ShortSage (Phase 2).

Two backends behind one interface:
- ``LocalStorage`` — the working backend today. Files live under
  ``backend/data/uploads/`` on this server's disk. Real files, real
  bytes — the upload, probe and download paths all use it.
- ``R2Storage`` — Cloudflare R2 (S3-compatible, private bucket,
  presigned download URLs). ACTIVE when fully configured: all four
  ``R2_*`` values present, read env-first per value, else from the
  admin-stored secret file ``backend/data/r2_secret.json`` (Fernet-
  encrypted at rest via the connections.py pattern, mode 0600 —
  same as the Scribe key). ``get_storage()`` returns R2 only then;
  otherwise local disk, with a clear log line saying R2 is OFF.
  Nothing is faked — ``GET /api/admin/storage`` reports R2 as "not
  configured" until real credentials are set, and reports bucket
  reachability when configured. Never invent keys.

The active backend is chosen once, at import time, by
``get_storage()``: R2 when (and only when) it is fully configured,
local disk otherwise. Uploaded files are always stored under a
generated key (``projects/<project_id>/source.<ext>``), never the
user-supplied filename.

Local writes are atomic: every save goes to a temp file in the same
directory, fsync, then an atomic rename — a kill -9 mid-write
leaves either the old file or a stray .tmp, never a silently
corrupt target file.
"""
import json
import logging
import os
import shutil
from pathlib import Path

logger = logging.getLogger("shortsage.storage")

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
# Test override (None-aware form, never Path(os.environ.get("X", ""))
# — the storage suite points uploads at a temp dir so a test upload
# never lands in the live backend/data/uploads/).
_LOCAL_ROOT_ENV = os.environ.get("SHORTSAGE_UPLOADS_DIR")
LOCAL_ROOT = Path(_LOCAL_ROOT_ENV) if _LOCAL_ROOT_ENV else DATA_DIR / "uploads"

R2_ENV_VARS = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET")

# Admin-stored R2 credentials (same secrets pattern as the Scribe key
# and the Pixabay key: env first, else a 0600 secret file under
# backend/data/). Values are Fernet-encrypted at rest via
# connections.encrypt_token — the file never holds a plaintext
# secret. Env override for tests: SHORTSAGE_R2_SECRET_FILE.
_R2_SECRET_ENV = os.environ.get("SHORTSAGE_R2_SECRET_FILE")
R2_SECRET_FILE = (Path(_R2_SECRET_ENV) if _R2_SECRET_ENV
                  else DATA_DIR / "r2_secret.json")

_R2_OFF_LOGGED = False


def _read_secret_file() -> dict:
    """Stored R2 values (decrypted). Never logs or returns values to
    an API caller — this is a read helper only."""
    try:
        with open(R2_SECRET_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        from . import connections as connections_mod

        out: dict = {}
        for name in R2_ENV_VARS:
            raw = data.get(name)
            if isinstance(raw, str) and raw:
                try:
                    out[name] = connections_mod.decrypt_token(raw, DATA_DIR)
                except Exception:  # noqa: BLE001 — a bad record reads as unset
                    out[name] = ""
        return out
    except (OSError, ValueError):
        return {}


def get_r2_value(name: str) -> str | None:
    """One R2 setting: backend environment first, else the stored
    secret file. None when unset in both places. Never logged."""
    value = (os.getenv(name) or "").strip()
    if value:
        return value
    stored = _read_secret_file().get(name) or ""
    return stored.strip() or None


def r2_value_sources() -> dict:
    """Where each R2 value comes from: "env" | "file" | "unset".
    Names only, never values."""
    stored = _read_secret_file()
    out: dict = {}
    for name in R2_ENV_VARS:
        if (os.getenv(name) or "").strip():
            out[name] = "env"
        elif (stored.get(name) or "").strip():
            out[name] = "file"
        else:
            out[name] = "unset"
    return out


def r2_resolved_config() -> dict:
    """All four R2 values (env-first, else secret file). Callers must
    never log or return this dict — it holds secrets."""
    return {name: get_r2_value(name) for name in R2_ENV_VARS}


def set_r2_config(values: dict) -> dict:
    """Store R2 credentials in the 0600 secret file, Fernet-encrypted
    (the connections.py pattern, same as the Scribe key). ``values``
    maps R2_* names to new values; an empty string clears that value
    (env vars still win when set — clearing the file never clears
    the environment). Unknown names raise ValueError. Returns the
    masked public view (set/unset only, never values)."""
    unknown = [k for k in values if k not in R2_ENV_VARS]
    if unknown:
        raise ValueError(f"Unknown R2 setting(s): {', '.join(unknown)}.")
    from . import connections as connections_mod

    stored = _read_secret_file()
    for name, value in values.items():
        value = (value or "").strip()
        if value:
            stored[name] = connections_mod.encrypt_token(value, DATA_DIR)
        else:
            stored.pop(name, None)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = R2_SECRET_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(stored, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, R2_SECRET_FILE)
    try:
        os.chmod(R2_SECRET_FILE, 0o600)
    except OSError:
        pass
    return r2_public_settings()


def clear_r2_config() -> dict:
    """Delete the stored R2 credentials file (env vars, when set,
    still apply — they are outside this file). Returns the masked
    public view."""
    try:
        R2_SECRET_FILE.unlink()
    except OSError:
        pass
    return r2_public_settings()


def r2_public_settings() -> dict:
    """Masked R2 settings for the admin UI/API: which values are set
    and where from — never the values themselves."""
    sources = r2_value_sources()
    return {"values": {name: (sources[name] != "unset") for name in R2_ENV_VARS},
            "sources": sources,
            "configured": r2_configured(),
            "endpoint": (f"https://{get_r2_value('R2_ACCOUNT_ID')}"
                         ".r2.cloudflarestorage.com"
                         if get_r2_value("R2_ACCOUNT_ID") else None),
            "bucket": get_r2_value("R2_BUCKET") if r2_configured() else None}


def r2_env_status() -> dict:
    """Which R2 settings exist — names only, never values."""
    return {name: bool(get_r2_value(name)) for name in R2_ENV_VARS}


def r2_configured() -> bool:
    """True only when every R2 setting is present (env or stored
    secret file). No credentials are invented or defaulted — a
    missing value means not configured."""
    return all(get_r2_value(name) for name in R2_ENV_VARS)


def test_r2_connection(timeout_seconds: int = 10) -> dict:
    """Check the configured R2 bucket is reachable (HEAD bucket).
    Returns {"reachable": bool, "bucket": ...|None, "error": ...|None}.
    Never includes a credential. Raises ValueError when R2 is not
    configured at all."""
    if not r2_configured():
        raise ValueError("R2 is not configured — set all four R2 values first.")
    try:
        import boto3  # type: ignore[import-not-found]
        from botocore.config import Config
    except ImportError as e:
        return {"reachable": False, "bucket": get_r2_value("R2_BUCKET"),
                "error": "boto3 is not installed."}
    config = r2_resolved_config()
    try:
        client = boto3.client(
            "s3",
            endpoint_url=f"https://{config['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
            aws_access_key_id=config["R2_ACCESS_KEY_ID"],
            aws_secret_access_key=config["R2_SECRET_ACCESS_KEY"],
            region_name="auto",
            config=Config(connect_timeout=timeout_seconds,
                          read_timeout=timeout_seconds, retries={"max_attempts": 1}),
        )
        client.head_bucket(Bucket=config["R2_BUCKET"])
        return {"reachable": True, "bucket": config["R2_BUCKET"], "error": None}
    except Exception as e:  # noqa: BLE001 — any R2 error means "not reachable"
        return {"reachable": False, "bucket": config["R2_BUCKET"],
                "error": str(e)[:200]}


class LocalStorage:
    """Disk storage under backend/data/uploads/. The working backend."""

    name = "local"

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else LOCAL_ROOT

    def path_for(self, key: str) -> Path:
        # Keys are generated server-side (projects/<uuid>/source.<ext>);
        # still, never let a key escape the root.
        clean = key.replace("\\", "/").lstrip("/")
        if ".." in clean.split("/"):
            raise ValueError("Invalid storage key.")
        return self.root / clean

    def _atomic_write(self, dest: Path, data: bytes) -> None:
        """Write via temp file + fsync + atomic rename, so a kill -9
        mid-write never leaves a partial file at the destination."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.tmp-{os.getpid()}")
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)

    def save_file(self, key: str, source_path: str) -> str:
        dest = self.path_for(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.tmp-{os.getpid()}")
        shutil.copyfile(source_path, tmp)
        with open(tmp, "rb") as f:
            os.fsync(f.fileno())
        os.replace(tmp, dest)
        return key

    def save_bytes(self, key: str, data: bytes) -> str:
        dest = self.path_for(key)
        self._atomic_write(dest, data)
        return key

    def read_bytes(self, key: str) -> bytes:
        return self.path_for(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self.path_for(key).is_file()

    def size(self, key: str) -> int:
        return self.path_for(key).stat().st_size

    def delete(self, key: str) -> bool:
        path = self.path_for(key)
        if not path.is_file():
            return False
        path.unlink()
        return True

    def download_url(self, key: str, expires_seconds: int = 3600) -> str | None:
        # Local files are served by the API download endpoint, not by a
        # signed URL — there is nothing to sign.
        return None


class R2Storage:
    """Cloudflare R2 via the S3 API. Active only when fully configured
    (env vars or the admin-stored secret file — see r2_configured()).
    boto3 is imported lazily so the app runs fine without it installed
    when R2 is not configured.

    Flows covered: upload (save_file / save_bytes), download
    (read_bytes, plus presigned URLs via download_url for the
    private bucket), delete, exists/size checks, and listing
    (list_keys, used by the R2 migration tool and backup restore).
    R2 files have no local path: path_for() raises a clear error
    instead of an AttributeError — callers that need a filesystem
    path must branch on isinstance(storage, LocalStorage) (see
    analysis.py / uploads.py, which already do)."""

    name = "r2"

    def __init__(self, config: dict | None = None) -> None:
        cfg = config or r2_resolved_config()
        if not all(cfg.get(name) for name in R2_ENV_VARS):
            missing = [n for n in R2_ENV_VARS if not cfg.get(n)]
            raise ValueError(
                "R2 is not configured — set R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, "
                f"R2_SECRET_ACCESS_KEY and R2_BUCKET (missing: {', '.join(missing)}). "
                "No credentials are invented."
            )
        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError as e:
            raise ValueError(
                "R2 is not configured — boto3 is not installed. "
                "Add boto3 to backend/requirements.txt and install it."
            ) from e
        self._boto3 = boto3
        self.account_id = cfg["R2_ACCOUNT_ID"]
        self.bucket = cfg["R2_BUCKET"]
        self.endpoint = f"https://{self.account_id}.r2.cloudflarestorage.com"
        self._client = boto3.client(
            "s3",
            endpoint_url=self.endpoint,
            aws_access_key_id=cfg["R2_ACCESS_KEY_ID"],
            aws_secret_access_key=cfg["R2_SECRET_ACCESS_KEY"],
            region_name="auto",
        )

    def path_for(self, key: str) -> Path:
        # R2 objects have no local path. Raise a clear error — never
        # silently pretend the object is on disk.
        raise NotImplementedError(
            "R2 files have no local path — use read_bytes() (or "
            "download_url() for a presigned link) instead of path_for()."
        )

    def list_keys(self, prefix: str = "") -> list[str]:
        """All object keys under a prefix (paginated)."""
        keys: list[str] = []
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                keys.append(obj["Key"])
        return keys

    def save_file(self, key: str, source_path: str) -> str:
        self._client.upload_file(source_path, self.bucket, key)
        return key

    def save_bytes(self, key: str, data: bytes) -> str:
        self._client.put_object(Bucket=self.bucket, Key=key, Body=data)
        return key

    def read_bytes(self, key: str) -> bytes:
        obj = self._client.get_object(Bucket=self.bucket, Key=key)
        return obj["Body"].read()

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception:  # noqa: BLE001 — any R2 error means "not there / not reachable"
            return False

    def size(self, key: str) -> int:
        return int(self._client.head_object(Bucket=self.bucket, Key=key)["ContentLength"])

    def delete(self, key: str) -> bool:
        self._client.delete_object(Bucket=self.bucket, Key=key)
        return True

    def download_url(self, key: str, expires_seconds: int = 3600) -> str:
        # Private bucket: the only way to download is a signed URL.
        return str(self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": key},
            ExpiresIn=expires_seconds,
        ))


def get_storage() -> LocalStorage | R2Storage:
    """The active backend. R2 only when fully configured (env vars or
    the admin-stored secret file); local disk otherwise. When R2 is
    off this logs one clear line per process saying so — the local
    fallback is never silent and never claimed to be R2."""
    global _R2_OFF_LOGGED
    if r2_configured():
        try:
            return R2Storage()
        except ValueError as e:
            logger.warning("R2 is configured but unusable (%s) — "
                           "falling back to local disk.", str(e)[:200])
    if not _R2_OFF_LOGGED:
        _R2_OFF_LOGGED = True
        missing = [name for name in R2_ENV_VARS if not get_r2_value(name)]
        logger.info("R2 is OFF (missing: %s) — local disk storage is in use.",
                    ", ".join(missing))
    return LocalStorage()


def storage_status() -> dict:
    """What GET /api/admin/storage reports. Never includes a secret.
    When R2 is configured this also reports bucket reachability
    (a live HEAD bucket check, short timeout)."""
    active = get_storage()
    r2_ready = r2_configured()
    try:
        import boto3  # type: ignore[import-not-found]  # noqa: F401
        boto3_installed = True
    except ImportError:
        boto3_installed = False
    r2_reachable: bool | None = None
    r2_error: str | None = None
    if r2_ready:
        if not boto3_installed:
            note = "R2 credentials are set but boto3 is not installed — local disk is in use."
        else:
            probe = test_r2_connection()
            r2_reachable = probe["reachable"]
            r2_error = probe["error"]
            note = ("R2 is configured and the bucket is reachable."
                    if r2_reachable else
                    f"R2 is configured but the bucket is NOT reachable: {r2_error or 'unknown error'} "
                    "— local disk is in use.")
            if active.name == "r2" and r2_reachable:
                note = "R2 is configured and active."
    else:
        missing = [name for name in R2_ENV_VARS if not get_r2_value(name)]
        note = (
            "R2 is NOT configured — local disk storage is in use. "
            f"Missing: {', '.join(missing)}. Set them in the backend environment "
            "or on the admin Storage page to use R2."
        )
    return {
        "backend": active.name,
        "configured": active.name == "r2",
        "r2_configured": r2_ready,
        "r2_env_present": r2_env_status(),
        "r2_sources": r2_value_sources(),
        "r2_reachable": r2_reachable,
        "r2_error": r2_error,
        "boto3_installed": boto3_installed,
        "bucket": get_r2_value("R2_BUCKET") if r2_ready else None,
        "endpoint": (f"https://{get_r2_value('R2_ACCOUNT_ID')}.r2.cloudflarestorage.com"
                     if r2_ready else None),
        "local_root": str(LOCAL_ROOT),
        "note": note,
    }
