#!/usr/bin/env python3
"""Verify a release directory against its version.json manifest.

Recomputes the SHA-256 of every file listed in the manifest and
compares it with the recorded hash. Also reports files listed in
the manifest that are missing, and files on disk that the manifest
does not know about (unexpected extra files in a hashed tree are a
warning, not a failure — the deploy only refuses on a hash
MISMATCH or a MISSING file, because those mean the release on disk
is not the release that was built).

Exit 0 = every listed file matches. Exit 1 = mismatch / missing /
no manifest / unreadable manifest. The deploy script runs this
BEFORE switching traffic; a failure means the old version stays
live.

Usage:
  python3 scripts/verify_manifest.py --release-dir DIR [--quiet]
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify(release_dir: Path) -> tuple[bool, list[str], list[str]]:
    """Returns (ok, problems, warnings)."""
    problems: list[str] = []
    warnings: list[str] = []
    manifest_path = release_dir / "version.json"
    if not manifest_path.is_file():
        return False, [f"no manifest: {manifest_path} does not exist"], warnings
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        return False, [f"unreadable manifest {manifest_path}: {e}"], warnings
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        return False, ["manifest has no files list"], warnings

    seen: set[str] = set()
    for entry in manifest["files"]:
        rel = entry.get("path")
        expected = entry.get("sha256")
        if not rel or not expected:
            problems.append(f"manifest entry without path/hash: {entry!r}")
            continue
        seen.add(rel)
        path = release_dir / rel
        if not path.is_file() or path.is_symlink():
            problems.append(f"missing: {rel}")
            continue
        actual = _sha256_file(path)
        if actual != expected:
            problems.append(f"hash mismatch: {rel} (on disk {actual[:12]}... != manifest {expected[:12]}...)")

    listed = "\n".join(
        f"{e['path']}:{e['sha256']}" for e in manifest["files"] if e.get("path") and e.get("sha256")
    )
    summary = hashlib.sha256(listed.encode("utf-8")).hexdigest()
    if manifest.get("files_sha256") and manifest["files_sha256"] != summary:
        problems.append("files_sha256 summary does not match the file list")
    if manifest.get("file_count") is not None and manifest["file_count"] != len(manifest["files"]):
        problems.append("file_count does not match the file list")

    # Extra files in the hashed trees: warn, do not fail.
    from build_manifest import HASH_TREES, STATIC_PATHS  # noqa: E402

    expected_paths = set(seen)
    for rel in STATIC_PATHS:
        expected_paths.add(rel)
    for tree in HASH_TREES:
        base = release_dir / tree
        if base.is_dir():
            for path in sorted(base.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    expected_paths.add(str(path.relative_to(release_dir)))
    for path in sorted(release_dir.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = str(path.relative_to(release_dir))
        if rel == "version.json":
            continue
        if rel.startswith(("backend/data/", ".git/")):
            continue
        if rel not in expected_paths:
            warnings.append(f"unlisted file on disk (not in manifest): {rel}")
    return (not problems), problems, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify a release dir against its version.json manifest.")
    parser.add_argument("--release-dir", required=True)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    release_dir = Path(args.release_dir).resolve()
    ok, problems, warnings = verify(release_dir)
    if not args.quiet:
        if ok:
            print(f"manifest OK: {release_dir} (all listed files match)")
        else:
            print(f"manifest FAILED: {release_dir}")
            for problem in problems:
                print(f"  - {problem}")
        for warning in warnings:
            print(f"  warning: {warning}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
