"""Storage abstraction for ShortSage (Phase 2).

Two backends behind one interface:
- ``LocalStorage`` — the working backend today. Files live under
  ``backend/data/uploads/`` on this server's disk. Real files, real
  bytes — the upload, probe and download paths all use it.
- ``R2Storage`` — Cloudflare R2 (S3-compatible, private bucket,
  presigned download URLs). The code is written and ready, but it is
  INACTIVE: no R2 credentials exist anywhere (no R2_* vars in the
  backend environment), so ``R2Storage.configured()`` is False and
  ``get_storage()`` always returns LocalStorage today. Nothing is
  faked — ``GET /api/admin/storage`` reports R2 as "not configured"
  until real credentials are set. Never invent keys.

The active backend is chosen once, at import time, by
``get_storage()``: R2 when (and only when) it is fully configured,
local disk otherwise. Uploaded files are always stored under a
generated key (``projects/<project_id>/source.<ext>``), never the
user-supplied filename.
"""
import os
import shutil
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
# Test override (None-aware form, never Path(os.environ.get("X", ""))
# — the storage suite points uploads at a temp dir so a test upload
# never lands in the live backend/data/uploads/).
_LOCAL_ROOT_ENV = os.environ.get("SHORTSAGE_UPLOADS_DIR")
LOCAL_ROOT = Path(_LOCAL_ROOT_ENV) if _LOCAL_ROOT_ENV else DATA_DIR / "uploads"

R2_ENV_VARS = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET")


def r2_env_status() -> dict:
    """Which R2 settings exist — names only, never values."""
    return {name: bool(os.getenv(name)) for name in R2_ENV_VARS}


def r2_configured() -> bool:
    """True only when every R2 setting is present. No credentials are
    invented or defaulted — a missing value means not configured."""
    return all(os.getenv(name) for name in R2_ENV_VARS)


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

    def save_file(self, key: str, source_path: str) -> str:
        dest = self.path_for(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_path, dest)
        return key

    def save_bytes(self, key: str, data: bytes) -> str:
        dest = self.path_for(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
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
    """Cloudflare R2 via the S3 API. INACTIVE until real credentials
    exist — see module docstring. boto3 is imported lazily so the app
    runs fine without it installed."""

    name = "r2"

    def __init__(self) -> None:
        if not r2_configured():
            raise ValueError(
                "R2 is not configured — set R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, "
                "R2_SECRET_ACCESS_KEY and R2_BUCKET in the backend environment. "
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
        self.account_id = os.getenv("R2_ACCOUNT_ID")
        self.bucket = os.getenv("R2_BUCKET")
        self.endpoint = f"https://{self.account_id}.r2.cloudflarestorage.com"
        self._client = boto3.client(
            "s3",
            endpoint_url=self.endpoint,
            aws_access_key_id=os.getenv("R2_ACCESS_KEY_ID"),
            aws_secret_access_key=os.getenv("R2_SECRET_ACCESS_KEY"),
            region_name="auto",
        )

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
    """The active backend. R2 only when fully configured; local disk
    otherwise. R2 credentials do not exist yet, so this returns
    LocalStorage today."""
    if r2_configured():
        try:
            return R2Storage()
        except ValueError:
            pass  # e.g. boto3 missing — fall back to local, honestly reported below
    return LocalStorage()


def storage_status() -> dict:
    """What GET /api/admin/storage reports. Never includes a secret."""
    active = get_storage()
    r2_ready = r2_configured()
    try:
        import boto3  # type: ignore[import-not-found]  # noqa: F401
        boto3_installed = True
    except ImportError:
        boto3_installed = False
    if r2_ready and not boto3_installed:
        note = "R2 credentials are set but boto3 is not installed — local disk is in use."
    elif r2_ready:
        note = "R2 is configured and active."
    else:
        missing = [name for name in R2_ENV_VARS if not os.getenv(name)]
        note = (
            "R2 is NOT configured — local disk storage is in use. "
            f"Missing: {', '.join(missing)}. Set them in the backend environment to use R2."
        )
    return {
        "backend": active.name,
        "configured": active.name == "r2",
        "r2_configured": r2_ready,
        "r2_env_present": r2_env_status(),
        "boto3_installed": boto3_installed,
        "bucket": os.getenv("R2_BUCKET") if r2_ready else None,
        "local_root": str(LOCAL_ROOT),
        "note": note,
    }
