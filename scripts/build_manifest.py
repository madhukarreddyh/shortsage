#!/usr/bin/env python3
"""Build the release manifest (version.json) for a ShortSage release.

A release is a directory with the app code. The manifest records
WHO the release is — not just a git commit, but the version number
from the VERSION file AND the SHA-256 hash of every shipped file:

  {
    "version": "0.6.0-phase6",
    "commit": "025c950...",
    "build_time": "2026-11-27T14:30:00+00:00",
    "deployed_by": "madhukarreddy1237@gmail.com",
    "files": [{"path": "backend/app/main.py", "sha256": "...", "size": 12345}],
    "file_count": 212,
    "files_sha256": "<sha256 of the sorted path:hash list>",
    "third_party_excluded": ["frontend/.next/standalone/node_modules"]
  }

What is hashed (the files that ship):
  * VERSION, CHANGELOG.md
  * everything under backend/app/ (code + caption font registry)
  * backend/requirements.txt, backend/Dockerfile
  * the frontend build output: frontend/.next/BUILD_ID,
    frontend/.next/required-server-files.json,
    frontend/.next/server/**, frontend/.next/static/**,
    frontend/.next/standalone/server.js + standalone/.next/**
  * scripts used by the deploy itself (deploy.sh, rollback.sh, ...)

What is NOT hashed (and why, stated here, not hidden):
  * node_modules anywhere (third-party deps, pinned by
    package-lock.json; the lockfile itself IS hashed via the
    frontend build inputs below)
  * frontend/.next/cache (build cache, never ships)
  * frontend/.next/standalone/node_modules (third-party runtime
    deps copied into the standalone bundle)
  * backend/data/**, backend/.env (per-host data and secrets —
    they live OUTSIDE the release, never in it)
  * .git (history, not shipped code)

The manifest is written to <release-dir>/version.json. The deploy
script verifies it with verify_manifest.py BEFORE switching traffic:
if any file on disk differs from its recorded hash, the deploy is
refused and the old version stays live.

Usage:
  python3 scripts/build_manifest.py --release-dir DIR [--commit HASH]
      [--deployed-by NAME] [--source-dir DIR]

--source-dir is the checkout the release was built from; the commit
defaults to `git -C <source-dir> rev-parse HEAD`, or "unknown" when
the source has no git metadata.
"""

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

# Relative paths (from the release root) that are hashed exactly.
STATIC_PATHS = [
    "VERSION",
    "CHANGELOG.md",
    "backend/requirements.txt",
    "backend/Dockerfile",
    "frontend/package.json",
    "frontend/package-lock.json",
    "frontend/next.config.mjs",
    "frontend/.next/BUILD_ID",
    "frontend/.next/required-server-files.json",
    "frontend/.next/standalone/server.js",
]

# Directory trees hashed recursively (all files, relative paths).
HASH_TREES = [
    "backend/app",
    "scripts",
    "worker",
    "frontend/.next/server",
    "frontend/.next/static",
    "frontend/.next/standalone/.next",
]

# Trees that exist in the release but are third-party / cache — never
# hashed, listed in the manifest so the exclusion is visible.
THIRD_PARTY_EXCLUDED = [
    "frontend/.next/standalone/node_modules",
    "frontend/.next/cache",
    "node_modules",
    "backend/.venv",
]

# Never hashed even if present (per-host data / secrets / history).
NEVER_HASH = ("backend/data", "backend/.env", ".git", "version.json")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _collect(release_dir: Path) -> list[dict]:
    """All shippable files with their hashes, sorted by path."""
    found: dict[str, dict] = {}

    def add(rel: str, path: Path) -> None:
        if not path.is_file():
            return
        if path.is_symlink():
            return  # symlinks (node_modules, .venv, data) are host wiring, not shipped code
        found[rel] = {
            "path": rel,
            "sha256": _sha256_file(path),
            "size": path.stat().st_size,
        }

    for rel in STATIC_PATHS:
        add(rel, release_dir / rel)
    for tree in HASH_TREES:
        base = release_dir / tree
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and not path.is_symlink():
                add(str(path.relative_to(release_dir)), path)
    return [found[key] for key in sorted(found)]


def _git_commit(source_dir: Path | None) -> str:
    if source_dir is None:
        return "unknown"
    try:
        proc = subprocess.run(
            ["git", "-C", str(source_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    if proc.returncode != 0:
        return "unknown"
    return proc.stdout.strip() or "unknown"


def _version(release_dir: Path) -> str:
    version_file = release_dir / "VERSION"
    if version_file.is_file():
        value = version_file.read_text(encoding="utf-8").strip()
        if value:
            return value
    return "0.0.0-dev"


def build_manifest(release_dir: Path, commit: str, deployed_by: str) -> dict:
    files = _collect(release_dir)
    listing = "\n".join(f"{f['path']}:{f['sha256']}" for f in files)
    files_sha256 = hashlib.sha256(listing.encode("utf-8")).hexdigest()
    manifest = {
        "version": _version(release_dir),
        "commit": commit,
        "build_time": datetime.now(timezone.utc).isoformat(),
        "deployed_by": deployed_by,
        "files": files,
        "file_count": len(files),
        "files_sha256": files_sha256,
        "third_party_excluded": THIRD_PARTY_EXCLUDED,
    }
    with open(release_dir / "version.json", "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Build version.json for a release dir.")
    parser.add_argument("--release-dir", required=True, help="Release directory to manifest.")
    parser.add_argument("--commit", default=None, help="Git commit hash (default: git rev-parse HEAD of --source-dir).")
    parser.add_argument("--deployed-by", default="admin", help="Who is deploying (name or email).")
    parser.add_argument("--source-dir", default=None, help="Checkout the release was built from.")
    args = parser.parse_args()

    release_dir = Path(args.release_dir).resolve()
    if not release_dir.is_dir():
        print(f"FAILED: release dir does not exist: {release_dir}")
        return 1
    source_dir = Path(args.source_dir).resolve() if args.source_dir else None
    commit = args.commit or _git_commit(source_dir)
    manifest = build_manifest(release_dir, commit, args.deployed_by)
    print(
        f"manifest written: {release_dir / 'version.json'}\n"
        f"  version={manifest['version']} commit={manifest['commit']}\n"
        f"  files={manifest['file_count']} files_sha256={manifest['files_sha256'][:16]}..."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
