#!/usr/bin/env python3
"""Record one release history event (deploy / rollback / auto_rollback /
rollback_requested / deploy_failed / watch_passed) in the shared
versions.json store.

Used by the deploy / rollback / watch scripts. The store lives in
the SHARED data directory (outside any release), so the history
survives every deploy and rollback. Env vars:

  SHORTSAGE_VERSIONS_DATA_DIR — data dir holding versions.json
  (deploy scripts set this to <deploy-root>/data).
  PYTHONPATH must include the backend dir of a release that has
  the app code (any release works — versions.py is stdlib-only).

Usage:
  python3 scripts/record_release_event.py --event deploy --version 0.7.0
      [--previous-version 0.6.0-phase6] [--commit abc123]
      [--deployed-by name] [--note "text"]
"""

import argparse
import os
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Record a release history event.")
    parser.add_argument("--event", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--previous-version", default=None)
    parser.add_argument("--commit", default=None)
    parser.add_argument("--deployed-by", default=None)
    parser.add_argument("--note", default="")
    args = parser.parse_args()

    backend_dir = None
    for candidate in sys.path:
        if (Path(candidate) / "app" / "versions.py").is_file():
            backend_dir = candidate
            break
    if backend_dir is None:
        # Fall back: this script lives in <repo>/scripts, backend is next door.
        repo = Path(__file__).resolve().parent.parent
        backend_dir = str(repo / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)

    from app import versions as versions_mod  # noqa: E402

    entry = versions_mod.record_release_event(
        args.event,
        args.version,
        previous_version=args.previous_version,
        commit=args.commit,
        deployed_by=args.deployed_by,
        note=args.note,
    )
    print(f"recorded release event: {entry['event']} {entry['version']} ({entry['id']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
