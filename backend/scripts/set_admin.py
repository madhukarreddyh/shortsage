#!/usr/bin/env python3
"""One-time admin credential setup for ShortSage.

Reads {"email": ..., "password": ...} as JSON on stdin, hashes the
password (PBKDF2, 200k rounds) and writes backend/data/admin_credentials.json.
The plaintext password is never written to disk, never printed, never
logged — only the hash + salt are stored.

Usage:
  echo '{"email": "admin@example.com", "password": "..."}' | .venv/bin/python scripts/set_admin.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import admin_auth as admin_auth_mod


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print("ERROR: pass JSON {\"email\": ..., \"password\": ...} on stdin.", file=sys.stderr)
        return 2
    try:
        record = admin_auth_mod.set_admin_credential(payload.get("email", ""), payload.get("password", ""))
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Admin credential saved for {record['email']}. Password is stored as a hash only.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
