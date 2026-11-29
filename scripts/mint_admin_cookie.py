#!/usr/bin/env python3
"""Mint an admin session cookie for the deploy scripts.

The deploy / rollback scripts need to call admin endpoints
(maintenance begin-update / end-update) on the live backend.
Admin auth is cookie-only, so this helper mints a session the same
way POST /api/admin/login does — HMAC-signed with ADMIN_TOKEN,
never printed to a log beyond this one line.

Reads ADMIN_TOKEN from --env-file (the shared backend env file on
the VPS: <deploy-root>/shared/backend.env). The admin email comes
from --email (default madhukarreddy1237@gmail.com) or the
SHORTSAGE_ADMIN_EMAIL env var.

Prints exactly one line to stdout:
  shortsage-admin=<token>

Usage:
  python3 scripts/mint_admin_cookie.py --env-file DIR/backend.env --backend-dir DIR/backend [--email admin@example.com]
"""

import argparse
import os
import sys
from pathlib import Path


def _read_env_file(path: Path) -> dict:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description="Mint an admin session cookie.")
    parser.add_argument("--env-file", required=True, help="Backend env file holding ADMIN_TOKEN.")
    parser.add_argument("--backend-dir", required=True, help="Backend dir holding app/admin_auth.py.")
    parser.add_argument("--email", default=None, help="Admin email (default: SHORTSAGE_ADMIN_EMAIL or madhukarreddy1237@gmail.com).")
    args = parser.parse_args()

    env_values = _read_env_file(Path(args.env_file))
    admin_token = env_values.get("ADMIN_TOKEN") or os.environ.get("ADMIN_TOKEN")
    if not admin_token:
        print("FAILED: no ADMIN_TOKEN in env file or environment", file=sys.stderr)
        return 1
    os.environ["ADMIN_TOKEN"] = admin_token
    email = args.email or os.environ.get("SHORTSAGE_ADMIN_EMAIL") or "madhukarreddy1237@gmail.com"

    backend_dir = Path(args.backend_dir).resolve()
    app_dir = backend_dir / "app"
    if not app_dir.is_dir():
        print(f"FAILED: no app dir at {app_dir}", file=sys.stderr)
        return 1
    sys.path.insert(0, str(app_dir))
    from admin_auth import create_admin_session  # noqa: E402

    session = create_admin_session(email)
    if not session:
        print("FAILED: could not mint an admin session (ADMIN_TOKEN unset?)", file=sys.stderr)
        return 1
    print(f"shortsage-admin={session['token']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
