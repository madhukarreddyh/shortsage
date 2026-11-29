#!/usr/bin/env python3
"""Verify the ShortSage durable-system v1 schema in the TEST Supabase project.

Checks, via the service_role REST API (HTTPS only, no direct Postgres):
  - tables: projects, jobs, publish_jobs, invoices, backups, usage_records
  - RPCs: claim_job, heartbeat_job, complete_job, claim_publish_job

Keys are read at runtime from ~/workspace/.tmp/anticheat-test/supabase_test.env
(0600, TEST project only). They are never printed, logged, or written anywhere.

Exit 0 only if EVERYTHING is present and readable.
Exit 1 if anything is MISSING / permission-denied / unreachable.
No tracebacks on the missing case — a missing table is a clean report line.

Table missing via REST shows as PGRST205 ("Could not find the table ...").
Permission denied shows as 42501 — reported as a FAILURE, not as present.
Transient proxy glitches (IncompleteRead / connection closed) are retried
up to 3 times before being reported as errors.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from http.client import IncompleteRead

ENV_PATH = os.path.expanduser("~/.tmp/anticheat-test/supabase_test.env")
# Fallback absolute path (same file; expanduser resolves to /home/hatch).
if not os.path.exists(ENV_PATH):
    ENV_PATH = "/home/hatch/workspace/.tmp/anticheat-test/supabase_test.env"

EXPECTED_REF = "rhldkaiklpxkhvslfrkf"
EXPECTED_URL = "https://rhldkaiklpxkhvslfrkf.supabase.co"

TABLES = ["projects", "jobs", "publish_jobs", "invoices", "backups", "usage_records"]
# (rpc name, JSON body to POST — read-only/safe probes only)
RPCS = [
    ("claim_job", {"p_worker": "verify_durable_v1"}),
    ("heartbeat_job", {"p_job_id": "__verify_missing__"}),
    ("complete_job", {"p_job_id": "__verify_missing__", "p_status": "failed", "p_progress": {}}),
    ("claim_publish_job", {"p_platform": "__verify_missing__", "p_worker": "verify_durable_v1"}),
]

MAX_RETRIES = 3


def load_env(path):
    env = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip('"').strip("'")
    return env


def request(url, api_key, method="GET", body=None, timeout=30):
    """One HTTP request. Returns (status, parsed_json_or_text). Raises on
    transport errors (IncompleteRead / URLError) so the caller can retry."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("apikey", api_key)
    req.add_header("Authorization", "Bearer " + api_key)
    req.add_header("Content-Type", "application/json")
    req.add_header("Prefer", "return=representation")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(raw) if raw else None
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as e:
        # W7 fix: e.read() on a 404 error body can itself raise
        # IncompleteRead (proxy glitch) — that escaped as a traceback
        # instead of the clean MISSING line. Surface it as a retryable
        # transport error so with_retries handles it.
        try:
            raw = e.read().decode("utf-8", "replace")
        except IncompleteRead as ir:
            partial = ir.partial.decode("utf-8", "replace") if getattr(ir, "partial", None) else ""
            raise ConnectionError("IncompleteRead reading error body (partial %d chars)" % len(partial))
        try:
            return e.code, json.loads(raw) if raw else None
        except json.JSONDecodeError:
            return e.code, raw
    except IncompleteRead as e:
        # Proxy glitch: partial body. Surface the bytes we did get, if any.
        partial = e.partial.decode("utf-8", "replace") if getattr(e, "partial", None) else ""
        raise ConnectionError("IncompleteRead (partial %d chars)" % len(partial))


def with_retries(fn, label):
    """Run fn(); retry transient transport errors up to MAX_RETRIES times.
    Returns fn()'s result, or ('ERROR', message) after retries are exhausted."""
    last_err = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            return fn()
        except (ConnectionError, urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            if attempt < MAX_RETRIES:
                time.sleep(1.0 * attempt)
    return ("ERROR", "transport error after %d tries: %s" % (MAX_RETRIES, last_err))


def check_table(base_url, api_key, table):
    url = "%s/rest/v1/%s?select=id&limit=1" % (base_url, table)

    def _do():
        return request(url, api_key)

    status, payload = with_retries(_do, table)
    if status == "ERROR":
        return "ERROR", payload
    if status == 200:
        return "PRESENT", "readable (HTTP 200)"
    if isinstance(payload, dict):
        code = str(payload.get("code", ""))
        msg = str(payload.get("message", ""))[:160]
        if code == "PGRST205" or "Could not find the table" in msg:
            return "MISSING", "PGRST205 — table does not exist yet"
        if code == "42501" or status in (401, 403):
            return "FAIL", "permission denied (%s %s)" % (status, msg or code)
        return "FAIL", "HTTP %s %s" % (status, msg or code)
    return "FAIL", "HTTP %s: %s" % (status, str(payload)[:160])


def check_rpc(base_url, api_key, name, body):
    url = "%s/rest/v1/rpc/%s" % (base_url, name)

    def _do():
        return request(url, api_key, method="POST", body=body)

    status, payload = with_retries(_do, name)
    if status == "ERROR":
        return "ERROR", payload
    if status == 200:
        return "PRESENT", "callable (HTTP 200)"
    if status == 204:
        # Void RPCs (heartbeat_job, complete_job return void) correctly
        # answer 204 No Content via PostgREST — callable, nothing to return.
        return "PRESENT", "callable (HTTP 204, void RPC)"
    if isinstance(payload, dict):
        code = str(payload.get("code", ""))
        msg = str(payload.get("message", ""))[:160]
        if code == "PGRST202" or "Could not find the function" in msg:
            return "MISSING", "PGRST202 — function does not exist yet"
        if code == "42501" or status in (401, 403):
            return "FAIL", "permission denied (%s %s)" % (status, msg or code)
        return "FAIL", "HTTP %s %s" % (status, msg or code)
    return "FAIL", "HTTP %s: %s" % (status, str(payload)[:160])


def main():
    print("ShortSage durable v1 — schema verification (TEST project only)")
    print("=" * 70)
    if not os.path.exists(ENV_PATH):
        print("ERROR: env file not found: %s" % ENV_PATH)
        print("Cannot verify without TEST Supabase keys. Exiting 1.")
        return 1
    try:
        env = load_env(ENV_PATH)
    except OSError as exc:
        print("ERROR: cannot read env file: %s" % exc)
        return 1

    url = env.get("SUPABASE_URL", "").rstrip("/")
    ref = env.get("SUPABASE_PROJECT_REF", "")
    api_key = env.get("SUPABASE_SERVICE_ROLE_KEY", "") or env.get("SUPABASE_SERVICE_KEY", "")

    if ref and ref != EXPECTED_REF:
        print("ABORT: env file points at project ref %r, expected TEST ref %r."
              % (ref, EXPECTED_REF))
        print("Refusing to probe any other project. Exiting 1.")
        return 1
    if url and url != EXPECTED_URL:
        print("ABORT: SUPABASE_URL %r does not match expected TEST URL %r."
              % (url, EXPECTED_URL))
        print("Refusing to probe any other project. Exiting 1.")
        return 1
    if not url or not api_key:
        print("ERROR: SUPABASE_URL or service-role key missing from env file.")
        return 1

    print("Project: %s (%s)" % (env.get("SUPABASE_PROJECT_NAME", "?"), EXPECTED_REF))
    print()

    results = []
    print("Tables:")
    for table in TABLES:
        status, detail = check_table(url, api_key, table)
        results.append(status)
        print("  %-14s %-8s %s" % (table, status, detail))

    print("RPC functions:")
    for name, body in RPCS:
        status, detail = check_rpc(url, api_key, name, body)
        results.append(status)
        print("  %-18s %-8s %s" % (name, status, detail))

    print()
    bad = [r for r in results if r != "PRESENT"]
    if not bad:
        print("RESULT: PASS — all %d tables + %d RPCs present and readable."
              % (len(TABLES), len(RPCS)))
        return 0
    missing = sum(1 for r in results if r == "MISSING")
    if missing:
        print("RESULT: BLOCKED-ON-DDL — %d of %d checks MISSING "
              "(DDL not run yet in the TEST project). "
              "Run backend/migrations/durable_v1_001.sql in the dashboard "
              "SQL editor, then re-run this script." % (missing, len(results)))
    else:
        print("RESULT: FAIL — %d of %d checks not PRESENT (see lines above)."
              % (len(bad), len(results)))
    return 1


if __name__ == "__main__":
    sys.exit(main())
