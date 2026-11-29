"""Move existing local uploads to Cloudflare R2 (one-time migration).

Usage (from backend/, with the backend venv):
    python3 scripts/migrate_uploads_to_r2.py [--execute] [--prefix PREFIX]

- Default is a DRY RUN: lists every file under backend/data/uploads
  (or SHORTSAGE_UPLOADS_DIR) with size + sha256, says what WOULD
  move, and moves nothing.
- ``--execute`` copies each file to R2 under ``<prefix>/<relpath>``
  (default prefix ``uploads``), then verifies by reading the object
  back and comparing sha256. A file whose read-back hash differs is
  reported FAILED, never claimed as moved.
- Files already on R2 with a matching size are SKIPPED (re-running
  the tool is safe).
- Local originals are NEVER deleted by this tool. After verifying
  the report, the admin deletes them manually. This is deliberate:
  deleting the only copy of a video on a migration script's say-so
  would be reckless.

R2 credentials come from the same place the app reads them (env
vars first, else the admin-stored r2_secret.json). Nothing here
invents credentials, and no credential value is ever printed.

Exit code: 0 when every file moved/skipped cleanly, 1 when any
file failed or R2 is not configured.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from app import storage as storage_mod  # noqa: E402


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def list_local_files(root: Path) -> list[dict]:
    """Every file under the uploads root: relpath, size, sha256."""
    out: list[dict] = []
    if not root.is_dir():
        return out
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name.startswith("."):
            continue
        try:
            out.append({"path": path.relative_to(root).as_posix(),
                        "full": path,
                        "size_bytes": path.stat().st_size,
                        "sha256": sha256_file(path)})
        except OSError as e:
            out.append({"path": path.relative_to(root).as_posix(),
                        "full": path, "size_bytes": None, "sha256": None,
                        "error": str(e)[:200]})
    return out


def migrate(root: Path, backend, prefix: str, execute: bool) -> dict:
    """Copy (or, dry-run, list) local files to R2. ``backend`` must be
    an R2Storage. Returns the report dict."""
    files = list_local_files(root)
    report = {"dry_run": not execute, "prefix": prefix,
              "total_files": len(files),
              "total_bytes": sum(f.get("size_bytes") or 0 for f in files),
              "moved": [], "skipped": [], "failed": [],
              "note": ("LOCAL ORIGINALS WERE NOT DELETED. Delete them "
                       "manually only after verifying this report and "
                       "spot-checking downloads from R2.")}
    for entry in files:
        rel = entry["path"]
        key = f"{prefix}/{rel}" if prefix else rel
        if entry.get("sha256") is None:
            report["failed"].append({"path": rel,
                                     "error": entry.get("error") or "unreadable"})
            continue
        if not execute:
            report["moved"].append({"path": rel, "key": key,
                                    "size_bytes": entry["size_bytes"],
                                    "sha256": entry["sha256"],
                                    "would_move": True})
            continue
        try:
            if backend.exists(key):
                try:
                    same_size = backend.size(key) == entry["size_bytes"]
                except Exception:  # noqa: BLE001
                    same_size = False
                if same_size:
                    report["skipped"].append(
                        {"path": rel, "key": key,
                         "reason": "already on R2 with the same size"})
                    continue
            backend.save_file(key, str(entry["full"]))
            back = hashlib.sha256(backend.read_bytes(key)).hexdigest()
            if back != entry["sha256"]:
                raise ValueError("read-back sha256 mismatch")
            report["moved"].append({"path": rel, "key": key,
                                    "size_bytes": entry["size_bytes"],
                                    "sha256": entry["sha256"]})
        except Exception as e:  # noqa: BLE001 — one bad file must not stop the rest
            report["failed"].append({"path": rel, "key": key,
                                     "error": str(e)[:200]})
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true",
                        help="Actually copy files to R2 (default: dry run).")
    parser.add_argument("--prefix", default="uploads",
                        help="R2 key prefix for migrated files (default: uploads).")
    parser.add_argument("--root", default=None,
                        help="Uploads root (default: SHORTSAGE_UPLOADS_DIR or backend/data/uploads).")
    args = parser.parse_args()

    root = Path(args.root) if args.root else storage_mod.LOCAL_ROOT
    print(f"Uploads root: {root}")
    if not storage_mod.r2_configured():
        missing = [n for n in storage_mod.R2_ENV_VARS
                   if not storage_mod.get_r2_value(n)]
        print("R2 is NOT configured — nothing to migrate to.")
        print(f"Missing: {', '.join(missing)}")
        print("Set the four R2 values in the backend environment or on the "
              "admin Storage page, then re-run.")
        return 1
    try:
        backend = storage_mod.R2Storage()
    except ValueError as e:
        print(f"R2 is not usable: {e}")
        return 1
    if not args.execute:
        print("DRY RUN — nothing will be copied. Pass --execute to copy.")
    report = migrate(root, backend, args.prefix, args.execute)
    print(f"Files: {report['total_files']} "
          f"({report['total_bytes']} bytes total)")
    print(f"{'Would move' if report['dry_run'] else 'Moved'}: "
          f"{len(report['moved'])}")
    print(f"Skipped: {len(report['skipped'])}")
    print(f"Failed: {len(report['failed'])}")
    for item in report["failed"]:
        print(f"  FAILED {item['path']}: {item.get('error')}")
    for item in report["skipped"]:
        print(f"  SKIPPED {item['path']}: {item.get('reason')}")
    print(report["note"])
    if report["dry_run"]:
        print("Dry run complete — no files were copied and no local files "
              "were touched.")
    return 0 if not report["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
