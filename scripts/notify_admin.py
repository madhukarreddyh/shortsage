#!/usr/bin/env python3
"""Send one notification to the admin inbox (in-app only).

Used by the deploy / rollback / watch scripts when a deploy fails
or an auto-rollback fires — the admin must hear about it even when
the new backend is broken, so this helper runs against the SHARED
data directory with the code of a known-good release. Env vars:

  SHORTSAGE_NOTIFICATIONS_DATA_DIR — data dir holding
  notifications.json (deploy scripts set this to
  <deploy-root>/data).
  PYTHONPATH must include the backend dir of a release that has
  the app code.

Never raises: a notification must never break the deploy action
that triggered it. Exit 0 always (a failure is printed, not fatal).

Usage:
  python3 scripts/notify_admin.py --type deploy_rollback --title "..." --body "..." [--link /handrika/releases]
"""

import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Notify the admin inbox.")
    parser.add_argument("--type", required=True, dest="ntype")
    parser.add_argument("--title", required=True)
    parser.add_argument("--body", required=True)
    parser.add_argument("--link", default=None)
    args = parser.parse_args()

    backend_dir = None
    for candidate in sys.path:
        if (Path(candidate) / "app" / "notifications.py").is_file():
            backend_dir = candidate
            break
    if backend_dir is None:
        repo = Path(__file__).resolve().parent.parent
        backend_dir = str(repo / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)

    try:
        from app import notifications as notifications_mod  # noqa: E402

        result = notifications_mod.notify_admin(args.ntype, args.title, args.body, args.link)
    except Exception as exc:  # noqa: BLE001 — notify must never raise
        print(f"notify_admin failed (non-fatal): {exc}")
        return 0
    if result is None:
        print("notify_admin returned nothing (notification may not have been stored)")
    else:
        print(f"admin notified: {args.ntype} — {args.title}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
