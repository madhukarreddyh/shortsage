"""Automatic weekly backup + restore for ShortSage (durable system, W5).

A backend-owned scheduled job — NO admin click needed. Weekly, on an
admin-configurable day/time (default Sunday 03:00 IST, stored in the
shared ``backend/data/admin_settings.json`` under the ``"backup"``
section; an admin change applies on the next cycle without restart).

Coverage — exactly what is and is NOT backed up:
(a) DATABASE tables, exported row-by-row over the Supabase REST API
    (HTTPS only — no direct Postgres; port 5432 is blocked from this
    VM). Tables: ``projects``, ``jobs``, ``publish_jobs``,
    ``invoices``, ``usage_records``, ``backups`` itself, plus the
    anti-cheat tables ``user_bans`` and ``devices`` when they are
    readable. Read-only — the backup never writes those tables except
    its own row in ``backups``. When a table does not exist yet
    (PostgREST ``PGRST205`` — the durable DDL has not been run) the
    table is recorded as ``missing`` and the backup continues with
    the sections that ARE available; nothing is faked as backed up.
(b) JSON stores under ``backend/data`` — every ``*.json`` file except
    the ones listed in :data:`SECRET_FILES` and :data:`SKIPPED_DIRS`
    (credentials, tokens, codes and caches — see the lists; each skip
    is recorded in the artifact with its reason). Per-project analysis
    JSONs under ``data/analysis/`` ARE included.
(c) UPLOADS MANIFEST — every file under ``backend/data/uploads``
    listed with relative path, size and sha256. The video BYTES
    themselves go into the backup ONLY when R2 is configured: then
    each manifest file is also copied to R2 under
    ``backups/<name>/uploads/<relpath>`` and verified by read-back
    sha256. When R2 is NOT configured the manifest is still backed
    up, the artifact says so plainly, and the video bytes are NOT
    in the backup — restoring a backup without R2 restores the
    database rows + JSON stores and reports exactly which video
    files are missing. Derived renders under ``data/clips`` /
    ``data/combined`` are NOT backed up (they can be re-rendered
    from the source + project record); the manifest covers the
    source uploads only.

After every run the artifact is verified (re-read from disk, sha256
recomputed, row counts re-checked against the live tables) and the
result is recorded in the ``backups`` table (or the local
``backups.json`` fallback registry when the table does not exist
yet) plus a run log (``backup_runs.json``). A failed verification
marks the backup ``failed`` — never ``ok`` — and alerts the admin
via ``notifications.notify_admin``.

Restore (admin-only, confirmation required) re-imports the JSON
stores + DB rows from a chosen backup. Video files are checked
against the manifest and reported missing when absent — bytes the
backup does not have are never pretended to be restored.

Scheduler: a daemon thread (:func:`ensure_started`, same pattern as
``storage_sweep``) that sleeps until the next configured run. No-op
when ``SHORTSAGE_AUTO_BACKUP_ENABLED`` is ``0``/``false`` (test
suites run with it off and trigger manually instead).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger("shortsage.auto_backup")

# --- Data-dir / settings resolution (None-aware env form, as elsewhere) ---
_DATA_DIR_ENV = os.environ.get("SHORTSAGE_AUTO_BACKUP_DATA_DIR")
_DATA_DIR_FALLBACK = os.environ.get("SHORTSAGE_DATA_DIR")
DATA_DIR = (Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else
            Path(_DATA_DIR_FALLBACK) if _DATA_DIR_FALLBACK else
            Path(__file__).resolve().parent.parent / "data")
BACKUP_DIR = DATA_DIR / "backups"
RUN_LOG_PATH = DATA_DIR / "backup_runs.json"
LOCAL_REGISTRY_PATH = DATA_DIR / "backups.json"
SETTINGS_PATH = (
    Path(os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"])
    if os.environ.get("SHORTSAGE_ADMIN_SETTINGS_FILE")
    else DATA_DIR / "admin_settings.json"
)
_UPLOADS_ENV = os.environ.get("SHORTSAGE_UPLOADS_DIR")

SETTINGS_SECTION = "backup"

DEFAULT_SETTINGS = {
    "enabled": True,
    "day_of_week": 6,  # 0=Mon .. 6=Sun; 6 = Sunday
    "hour": 3,
    "minute": 0,
    "timezone": "Asia/Kolkata",
    "keep_last": 8,
}
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
             "Saturday", "Sunday"]

# Tables exported from Postgres (REST). The anti-cheat tables are
# attempted read-only; a missing table is recorded, never fatal.
DURABLE_TABLES = ("projects", "jobs", "publish_jobs", "invoices",
                  "usage_records", "backups")
ANTICHEAT_TABLES = ("user_bans", "devices")
ALL_TABLES = DURABLE_TABLES + ANTICHEAT_TABLES

# JSON files NEVER embedded in a backup artifact — credentials,
# tokens, one-time codes, or encrypted key material. Each skip is
# recorded in the artifact with its reason. Names are matched by
# basename (any directory).
SECRET_FILES = {
    # Admin / auth credentials and sessions.
    "admin_credentials.json": "admin credentials — never leave the server",
    "admin_revoked_sessions.json": "revoked admin sessions — server-only state",
    # API keys / provider secrets (0600 secret files).
    "pixabay_secret.json": "provider API key",
    "pexels_secret.json": "provider API key",
    "smtp_secret.json": "SMTP password",
    "gemini_secret.json": "provider API key",
    "openrouter_secret.json": "provider API key",
    "r2_secret.json": "R2 credentials (account id + secret key)",
    "scribe_settings.json": "holds the Fernet-encrypted Scribe API key",
    "youtube_oauth.json": "YouTube OAuth tokens",
    "youtube_client.json": "YouTube OAuth client secret",
    # One-time codes / reset material — useless and dangerous in a backup.
    "password_reset_codes.json": "password-reset codes",
    "verification_tokens.json": "email-verification tokens",
    "recovery_pins.json": "account-recovery PINs",
    "forensic_codes.json": "forensic watermark codes",
    # The backups registry / run log themselves (meta, not content).
    "backups.json": "backup registry — written separately, not embedded",
    "backup_runs.json": "backup run log — written separately, not embedded",
}
# Directories under DATA_DIR whose *.json is never embedded.
SKIPPED_DIRS = {
    "backups": "backup artifacts live here — never back up backups",
    "connections": "holds encrypted per-workspace OAuth tokens",
    "uploads": "video bytes — covered by the manifest, not embedded",
    "clips": "derived renders — re-renderable from source + project",
    "combined": "derived renders — re-renderable from source + project",
    "thumbnails": "derived images — regenerable from source",
    "reframe_previews": "derived previews — regenerable",
    "demo": "demo fixtures — not user data",
    "library_cache": "cache — recomputable",
}
MAX_EMBEDDED_JSON_BYTES = 10 * 1024 * 1024  # one store over 10 MB is skipped, recorded
_RUN_LOG_MAX = 100

_SETTINGS_LOCK = threading.Lock()
_SCHEDULER_STARTED = False
_SCHEDULER_LOCK = threading.Lock()


# --- Settings ---------------------------------------------------------------
def get_settings() -> dict:
    """Backup schedule settings (admin_settings.json "backup" section).
    Stored values merged over defaults; a corrupt / out-of-range
    stored value falls back to its default instead of breaking the
    scheduler."""
    try:
        raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        section = raw.get(SETTINGS_SECTION) if isinstance(raw, dict) else None
    except (OSError, ValueError):
        section = None
    settings = dict(DEFAULT_SETTINGS)
    if not isinstance(section, dict):
        return settings
    if isinstance(section.get("enabled"), bool):
        settings["enabled"] = section["enabled"]
    try:
        day = int(section.get("day_of_week", DEFAULT_SETTINGS["day_of_week"]))
        if 0 <= day <= 6:
            settings["day_of_week"] = day
    except (TypeError, ValueError):
        pass
    for key, lo, hi in (("hour", 0, 23), ("minute", 0, 59), ("keep_last", 1, 52)):
        try:
            value = int(section.get(key, DEFAULT_SETTINGS[key]))
            if lo <= value <= hi:
                settings[key] = value
        except (TypeError, ValueError):
            pass
    tz = section.get("timezone")
    if isinstance(tz, str) and tz.strip():
        try:
            ZoneInfo(tz.strip())
            settings["timezone"] = tz.strip()
        except Exception:  # noqa: BLE001 — bad tz name falls back to default
            pass
    return settings


def update_settings(patch: dict) -> dict:
    """Validate + save backup settings. Raises ValueError on bad input.
    Takes effect on the next scheduled cycle — no restart."""
    current = get_settings()
    if "enabled" in patch:
        if not isinstance(patch["enabled"], bool):
            raise ValueError("enabled must be true or false.")
        current["enabled"] = patch["enabled"]
    if "day_of_week" in patch:
        day = patch["day_of_week"]
        if not isinstance(day, int) or isinstance(day, bool) or not 0 <= day <= 6:
            raise ValueError("day_of_week must be 0 (Monday) to 6 (Sunday).")
        current["day_of_week"] = day
    if "hour" in patch:
        hour = patch["hour"]
        if not isinstance(hour, int) or isinstance(hour, bool) or not 0 <= hour <= 23:
            raise ValueError("hour must be 0 to 23.")
        current["hour"] = hour
    if "minute" in patch:
        minute = patch["minute"]
        if not isinstance(minute, int) or isinstance(minute, bool) or not 0 <= minute <= 59:
            raise ValueError("minute must be 0 to 59.")
        current["minute"] = minute
    if "timezone" in patch:
        tz = patch["timezone"]
        if not isinstance(tz, str) or not tz.strip():
            raise ValueError("timezone must be an IANA timezone name, e.g. Asia/Kolkata.")
        try:
            ZoneInfo(tz.strip())
        except Exception as e:
            raise ValueError(f"Unknown timezone: {tz.strip()}.") from e
        current["timezone"] = tz.strip()
    if "keep_last" in patch:
        keep = patch["keep_last"]
        if not isinstance(keep, int) or isinstance(keep, bool) or not 1 <= keep <= 52:
            raise ValueError("keep_last must be 1 to 52.")
        current["keep_last"] = keep
    with _SETTINGS_LOCK:
        try:
            all_settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if not isinstance(all_settings, dict):
                all_settings = {}
        except (OSError, ValueError):
            all_settings = {}
        all_settings[SETTINGS_SECTION] = current
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(all_settings, f, indent=2)
        os.replace(tmp, SETTINGS_PATH)
    return dict(current)


def describe_schedule(settings: dict | None = None) -> str:
    """Plain-words schedule, e.g. 'Every Sunday at 03:00 Asia/Kolkata'."""
    settings = settings or get_settings()
    day = DAY_NAMES[settings["day_of_week"]]
    return (f"Every {day} at {settings['hour']:02d}:{settings['minute']:02d} "
            f"{settings['timezone']}")


def next_run_at(settings: dict | None = None,
                now: datetime | None = None) -> datetime:
    """Next scheduled run after ``now`` (timezone-aware, in the
    configured timezone). Pure function — unit-testable."""
    settings = settings or get_settings()
    tz = ZoneInfo(settings["timezone"])
    now = now or datetime.now(tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc).astimezone(tz)
    else:
        now = now.astimezone(tz)
    target_day = settings["day_of_week"]  # Monday=0, Python weekday()
    days_ahead = (target_day - now.weekday()) % 7
    candidate = now.replace(hour=settings["hour"], minute=settings["minute"],
                            second=0, microsecond=0) + timedelta(days=days_ahead)
    if candidate <= now:
        candidate += timedelta(days=7)
    return candidate


# --- Supabase REST (HTTPS only; no direct Postgres) -------------------------
def _supabase_config() -> tuple[str, str]:
    """(url, service key) from the runtime environment, read fresh on
    every call so tests can point at a fake. Empty when unconfigured
    — callers treat that as 'database unavailable', never as an error
    to invent credentials for.

    The key lives under SUPABASE_SERVICE_KEY — the name the rest of
    the app uses (durable_store, ban_cache, publish_jobs, invoices).
    The older SUPABASE_SERVICE_ROLE_KEY name still works first, in
    case anything sets it. Reading only the ROLE_KEY name made every
    backup "partial": the key was set, but under the other name, so
    the database tables were never exported."""
    url = (os.getenv("SUPABASE_URL") or "").rstrip("/")
    key = (os.getenv("SUPABASE_SERVICE_ROLE_KEY")
           or os.getenv("SUPABASE_SERVICE_KEY") or "")
    return url, key


def _rest_client():
    """httpx client with the VM's egress proxy + CA bundle (same
    handling as supabase_auth). Returns None when Supabase is not
    configured. Tests monkeypatch this to return a fake."""
    url, key = _supabase_config()
    if not url or not key:
        return None
    import httpx

    verify = os.getenv("SSL_CERT_FILE") or True
    proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    return httpx.Client(timeout=httpx.Timeout(30.0), trust_env=False,
                        proxy=proxy, verify=verify)


def _rest_headers() -> dict:
    _, key = _supabase_config()
    return {"apikey": key, "Authorization": f"Bearer {key}",
            "Content-Type": "application/json"}


def _fetch_table(table: str, client=None) -> tuple[list, dict | None]:
    """All rows of one table via PostgREST, paginated. Returns
    (rows, error). error is None on success, else a dict with at
    least ``code`` (e.g. ``PGRST205`` = table missing) and
    ``message``. Never raises for a missing table or a down DB."""
    url, _ = _supabase_config()
    own_client = client if client is not None else _rest_client()
    if own_client is None:
        return [], {"code": "not-configured",
                    "message": "Supabase is not configured (SUPABASE_URL / "
                               "SUPABASE_SERVICE_ROLE_KEY or SUPABASE_SERVICE_KEY "
                               "missing) — database tables cannot be exported."}
    url = url or "http://fake.supabase.local"
    rows: list = []
    offset = 0
    limit = 1000
    try:
        while True:
            resp = own_client.get(
                f"{url}/rest/v1/{table}",
                params={"select": "*", "limit": limit, "offset": offset},
                headers=_rest_headers())
            if resp.status_code == 404:
                try:
                    body = resp.json()
                    code = body.get("code") or "PGRST205"
                    msg = body.get("message") or "table not found"
                except Exception:  # noqa: BLE001
                    code, msg = "PGRST205", "table not found"
                return [], {"code": code, "message": msg}
            if resp.status_code >= 400:
                return [], {"code": f"http-{resp.status_code}",
                            "message": f"Supabase returned HTTP {resp.status_code} "
                                       f"for table {table}."}
            page = resp.json()
            if not isinstance(page, list):
                return [], {"code": "bad-response",
                            "message": f"Supabase returned a non-list for {table}."}
            rows.extend(page)
            if len(page) < limit:
                break
            offset += limit
        return rows, None
    except Exception as e:  # noqa: BLE001 — a down DB must not crash the backup
        return [], {"code": "request-failed", "message": str(e)[:200]}
    finally:
        if client is None and own_client is not None:
            try:
                own_client.close()
            except Exception:  # noqa: BLE001
                pass


def _count_table(table: str, client=None) -> tuple[int | None, dict | None]:
    """Live row count for one table (HEAD with Prefer: count=exact).
    Returns (count, error); count None when unknowable."""
    url, _ = _supabase_config()
    own_client = client if client is not None else _rest_client()
    if own_client is None:
        return None, {"code": "not-configured", "message": "Supabase not configured."}
    url = url or "http://fake.supabase.local"
    try:
        resp = own_client.head(
            f"{url}/rest/v1/{table}",
            params={"select": "id"},
            headers={**_rest_headers(), "Prefer": "count=exact"})
        if resp.status_code == 404:
            return None, {"code": "PGRST205", "message": "table not found"}
        if resp.status_code >= 400:
            return None, {"code": f"http-{resp.status_code}",
                          "message": f"Supabase returned HTTP {resp.status_code}."}
        crange = resp.headers.get("content-range", "")
        try:
            total = int(crange.rsplit("/", 1)[-1])
            return total, None
        except (ValueError, IndexError):
            return None, {"code": "no-count",
                          "message": "Supabase did not return a row count."}
    except Exception as e:  # noqa: BLE001
        return None, {"code": "request-failed", "message": str(e)[:200]}
    finally:
        if client is None and own_client is not None:
            try:
                own_client.close()
            except Exception:  # noqa: BLE001
                pass


def _upsert_rows(table: str, rows: list, client=None) -> dict:
    """Upsert rows into one table (PostgREST merge-duplicates on the
    primary key). Returns {"inserted": n, "error": ...|None}."""
    if not rows:
        return {"inserted": 0, "error": None}
    url, _ = _supabase_config()
    own_client = client if client is not None else _rest_client()
    if own_client is None:
        return {"inserted": 0, "error": {"code": "not-configured",
                "message": "Supabase not configured — rows not restored."}}
    url = url or "http://fake.supabase.local"
    try:
        resp = own_client.post(
            f"{url}/rest/v1/{table}",
            params={"on_conflict": "id"},
            headers={**_rest_headers(),
                     "Prefer": "resolution=merge-duplicates,return=minimal"},
            json=rows)
        if resp.status_code in (200, 201, 204):
            return {"inserted": len(rows), "error": None}
        if resp.status_code == 404:
            return {"inserted": 0, "error": {"code": "PGRST205",
                    "message": f"table {table} does not exist yet"}}
        return {"inserted": 0, "error": {"code": f"http-{resp.status_code}",
                "message": f"Supabase returned HTTP {resp.status_code} for {table}."}}
    except Exception as e:  # noqa: BLE001
        return {"inserted": 0, "error": {"code": "request-failed",
                                         "message": str(e)[:200]}}
    finally:
        if client is None and own_client is not None:
            try:
                own_client.close()
            except Exception:  # noqa: BLE001
                pass


def _insert_backup_row(row: dict, client=None) -> dict:
    """Record one backup in the ``backups`` table. When the table does
    not exist yet (PGRST205) the row goes to the local fallback
    registry (``backups.json``) instead — history keeps working and
    the record source is reported honestly. Returns
    {"source": "db"|"local", "row": ...}."""
    url, _ = _supabase_config()
    own_client = client if client is not None else _rest_client()
    if own_client is not None:
        try:
            resp = own_client.post(
                f"{url}/rest/v1/backups",
                headers={**_rest_headers(), "Prefer": "return=representation"},
                json={k: v for k, v in row.items() if k != "id"})
            if resp.status_code in (200, 201):
                saved = resp.json()
                saved_row = saved[0] if isinstance(saved, list) and saved else row
                return {"source": "db", "row": saved_row}
        except Exception:  # noqa: BLE001 — fall through to the local registry
            logger.exception("Could not insert backups row via REST; using local registry.")
        finally:
            if client is None:
                try:
                    own_client.close()
                except Exception:  # noqa: BLE001
                    pass
    with _SETTINGS_LOCK:
        try:
            registry = json.loads(LOCAL_REGISTRY_PATH.read_text(encoding="utf-8"))
            if not isinstance(registry, list):
                registry = []
        except (OSError, ValueError):
            registry = []
        registry.append(dict(row))
        registry.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        LOCAL_REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = LOCAL_REGISTRY_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(registry, f, indent=2)
        os.replace(tmp, LOCAL_REGISTRY_PATH)
    return {"source": "local", "row": row}


def list_backups(client=None) -> dict:
    """Backup history, newest first. DB rows when the ``backups``
    table is reachable, else the local fallback registry. Returns
    {"source": "db"|"local"|"none", "backups": [...],
     "db_error": ...|None}."""
    url, _ = _supabase_config()
    own_client = client if client is not None else _rest_client()
    if own_client is not None:
        try:
            resp = own_client.get(
                f"{url}/rest/v1/backups",
                params={"select": "*",
                        "order": "created_at.desc", "limit": 100},
                headers=_rest_headers())
            if resp.status_code == 200:
                rows = resp.json()
                if isinstance(rows, list):
                    return {"source": "db", "backups": rows, "db_error": None}
            if resp.status_code == 404:
                err = {"code": "PGRST205",
                       "message": "backups table does not exist yet — "
                                  "the durable DDL has not been run"}
            else:
                err = {"code": f"http-{resp.status_code}",
                       "message": f"Supabase returned HTTP {resp.status_code}."}
        except Exception as e:  # noqa: BLE001
            err = {"code": "request-failed", "message": str(e)[:200]}
        finally:
            if client is None:
                try:
                    own_client.close()
                except Exception:  # noqa: BLE001
                    pass
    else:
        err = {"code": "not-configured",
               "message": "Supabase not configured — showing the local registry."}
    try:
        registry = json.loads(LOCAL_REGISTRY_PATH.read_text(encoding="utf-8"))
        rows = registry if isinstance(registry, list) else []
    except (OSError, ValueError):
        rows = []
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return {"source": "local" if rows else "none", "backups": rows,
            "db_error": err}


# --- File helpers -------------------------------------------------------------
def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write bytes so a kill -9 mid-write never leaves a partial file
    at the target: tmp file in the same directory, fsync, atomic
    rename. A crash leaves either the old file or a stray .tmp —
    never a silently corrupt target."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _uploads_root() -> Path:
    if _UPLOADS_ENV:
        return Path(_UPLOADS_ENV)
    return DATA_DIR / "uploads"


def build_uploads_manifest() -> dict:
    """sha256 + size + relative path for every file under the uploads
    root. Video BYTES are not copied here — this is the manifest
    only (see module docstring for the R2 rule)."""
    root = _uploads_root()
    files: list[dict] = []
    total_bytes = 0
    if root.is_dir():
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.name.startswith("."):
                continue
            try:
                size = path.stat().st_size
                files.append({"path": path.relative_to(root).as_posix(),
                              "size_bytes": size,
                              "sha256": _sha256_file(path)})
                total_bytes += size
            except OSError as e:
                files.append({"path": path.relative_to(root).as_posix(),
                              "size_bytes": None, "sha256": None,
                              "error": str(e)[:200]})
    return {"root": str(root), "files": files, "file_count": len(files),
            "total_bytes": total_bytes,
            "video_bytes_included": False,
            "note": ("Manifest only — video bytes are NOT in this backup. "
                     "Configure R2 to include the video bytes; see the "
                     "backup page.")}


def collect_json_stores() -> tuple[dict, list]:
    """Every embeddable *.json store under DATA_DIR: {relpath: parsed
    content}. Returns (stores, skipped) where skipped lists
    {path, reason} for every file left out and why."""
    stores: dict = {}
    skipped: list = []
    if not DATA_DIR.is_dir():
        return stores, skipped
    for path in sorted(DATA_DIR.rglob("*.json")):
        rel = path.relative_to(DATA_DIR).as_posix()
        top = rel.split("/")[0]
        if top in SKIPPED_DIRS:
            skipped.append({"path": rel,
                            "reason": SKIPPED_DIRS[top]})
            continue
        if path.name in SECRET_FILES:
            skipped.append({"path": rel,
                            "reason": SECRET_FILES[path.name]})
            continue
        if any(part in SKIPPED_DIRS for part in rel.split("/")[:-1]):
            skipped.append({"path": rel,
                            "reason": "under a skipped directory"})
            continue
        try:
            if path.stat().st_size > MAX_EMBEDDED_JSON_BYTES:
                skipped.append({"path": rel,
                                "reason": f"over {MAX_EMBEDDED_JSON_BYTES} bytes — too large to embed"})
                continue
            stores[rel] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            skipped.append({"path": rel,
                            "reason": f"unreadable ({str(e)[:120]})"})
    return stores, skipped


# --- Backup run ---------------------------------------------------------------
def _log_run(entry: dict) -> None:
    try:
        log = json.loads(RUN_LOG_PATH.read_text(encoding="utf-8"))
        if not isinstance(log, list):
            log = []
    except (OSError, ValueError):
        log = []
    log.append(entry)
    log = sorted(log, key=lambda e: e.get("created_at") or "")[-_RUN_LOG_MAX:]
    try:
        RUN_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = RUN_LOG_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(log, f, indent=2)
        os.replace(tmp, RUN_LOG_PATH)
    except OSError:
        logger.exception("Could not write backup run log.")


def _prune_old_artifacts(keep_last: int) -> list:
    """Delete local artifacts beyond keep_last (newest kept). R2
    copies are never pruned automatically — the admin deletes those
    by hand after verifying. Returns the pruned names."""
    pruned: list = []
    try:
        artifacts = sorted(BACKUP_DIR.glob("backup-*.json"),
                           key=lambda p: p.stat().st_mtime, reverse=True)
        for old in artifacts[keep_last:]:
            try:
                old.unlink()
                pruned.append(old.name)
            except OSError:
                pass
    except OSError:
        pass
    return pruned


def run_backup(kind: str = "weekly-auto", client=None) -> dict:
    """Run one backup end to end: export, write artifact, verify,
    record. ``kind`` is 'weekly-auto' or 'manual'. Never raises for
    a section failure — the failure is recorded in the result and
    the backup is marked failed/partial honestly."""
    if kind not in ("weekly-auto", "manual"):
        raise ValueError("kind must be 'weekly-auto' or 'manual'.")
    started = datetime.now(timezone.utc)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    # Random suffix: two runs in the same second must never share a
    # name (the second would silently overwrite the first artifact).
    name = f"backup-{stamp}-{kind}-{secrets.token_hex(3)}"
    settings = get_settings()

    # (a) Database tables over REST (read-only).
    db_tables: dict = {}
    snapshot_counts: dict = {}
    for table in ALL_TABLES:
        rows, error = _fetch_table(table, client=client)
        if error is None:
            db_tables[table] = {"status": "ok", "rows": len(rows), "data": rows}
            snapshot_counts[table] = len(rows)
        else:
            db_tables[table] = {"status": ("missing" if error.get("code") == "PGRST205"
                                           else "error"),
                                "rows": 0, "data": [],
                                "error": error}
    # (b) JSON stores.
    stores, skipped = collect_json_stores()

    # (c) Uploads manifest (bytes only when R2 is active — below).
    manifest = build_uploads_manifest()

    artifact = {
        "format": "shortsage-backup-v1",
        "name": name,
        "kind": kind,
        "created_at": started.isoformat(),
        "db": {"tables": {t: {"status": v["status"], "rows": v["rows"],
                              **({"error": v["error"]} if v.get("error") else {})}
                         for t, v in db_tables.items()},
               "data": {t: v["data"] for t, v in db_tables.items()
                        if v["status"] == "ok"}},
        "json_stores": stores,
        "json_skipped": skipped,
        "uploads_manifest": manifest,
        "r2": None,
    }
    artifact_bytes = json.dumps(artifact, indent=2, ensure_ascii=False).encode("utf-8")

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    artifact_path = BACKUP_DIR / f"{name}.json"
    _atomic_write_bytes(artifact_path, artifact_bytes)
    sha256 = _sha256_file(artifact_path)
    size_bytes = artifact_path.stat().st_size
    location = str(artifact_path)

    # R2: when the active storage backend is R2, the artifact AND the
    # video bytes go to R2 too (verified by read-back sha256).
    r2_info: dict | None = None
    r2_errors: list = []
    try:
        from . import storage as storage_mod

        backend = storage_mod.get_storage()
    except Exception as e:  # noqa: BLE001 — storage failure must not kill the local backup
        logger.exception("Could not resolve storage backend for backup.")
        backend = None
        r2_errors.append(f"storage backend lookup failed: {str(e)[:200]}")
    if backend is not None and getattr(backend, "name", "local") == "r2":
        from . import storage as storage_mod

        r2_info = {"bucket": getattr(backend, "bucket", None),
                   "artifact_key": f"backups/{name}.json",
                   "files_copied": 0, "files_failed": [], "verified": False}
        try:
            backend.save_bytes(r2_info["artifact_key"], artifact_bytes)
            back = backend.read_bytes(r2_info["artifact_key"])
            if hashlib.sha256(back).hexdigest() != sha256:
                raise ValueError("R2 artifact read-back sha256 mismatch.")
            r2_info["verified"] = True
            location = f"r2://{r2_info['bucket']}/{r2_info['artifact_key']}"
            manifest["video_bytes_included"] = True
            manifest["note"] = ("Video bytes copied to R2 under "
                                f"backups/{name}/uploads/ and verified by "
                                "read-back sha256.")
            copied = 0
            for entry in manifest["files"]:
                if entry.get("sha256") is None:
                    continue
                rel = entry["path"]
                key = f"backups/{name}/uploads/{rel}"
                try:
                    src = _uploads_root() / rel
                    backend.save_file(key, str(src))
                    check = hashlib.sha256(backend.read_bytes(key)).hexdigest()
                    if check != entry["sha256"]:
                        raise ValueError("read-back sha256 mismatch")
                    copied += 1
                except Exception as e:  # noqa: BLE001 — one bad file must not kill the rest
                    r2_info["files_failed"].append({"path": rel, "error": str(e)[:200]})
            r2_info["files_copied"] = copied
            artifact["r2"] = r2_info
            artifact["uploads_manifest"] = manifest
            # The artifact now records the R2 copy — rewrite it (local
            # copy stays the source of truth for the sha below).
            artifact_bytes = json.dumps(artifact, indent=2, ensure_ascii=False).encode("utf-8")
            _atomic_write_bytes(artifact_path, artifact_bytes)
            sha256 = _sha256_file(artifact_path)
            size_bytes = artifact_path.stat().st_size
            if r2_info["verified"]:
                try:
                    backend.save_bytes(r2_info["artifact_key"], artifact_bytes)
                except Exception:  # noqa: BLE001
                    logger.exception("Could not re-upload updated artifact to R2.")
        except Exception as e:  # noqa: BLE001
            r2_errors.append(str(e)[:300])
            r2_info = r2_info or {"bucket": getattr(backend, "bucket", None),
                                  "artifact_key": f"backups/{name}.json",
                                  "files_copied": 0, "files_failed": [],
                                  "verified": False}
            r2_info["error"] = str(e)[:300]
            artifact["r2"] = r2_info

    # Verify: re-read the artifact, recompute sha256, re-check live
    # row counts (a live count LOWER than the backup means rows were
    # lost between export and verify — that fails the backup).
    verification = verify_artifact_file(artifact_path, expected_sha256=sha256,
                                        client=client)
    errors: list = list(r2_errors)
    if not verification["ok"]:
        errors.extend(verification.get("errors", []))
    if r2_info is not None and r2_info.get("files_failed"):
        errors.append(f"{len(r2_info['files_failed'])} video file(s) failed to copy to R2.")

    durable_missing = [t for t in DURABLE_TABLES
                       if db_tables[t]["status"] != "ok"]
    if errors:
        status = "failed" if not verification["ok"] else "partial"
    elif durable_missing:
        status = "partial"  # some durable table could not be exported
        errors.append("Database tables unavailable or missing: "
                      + ", ".join(durable_missing) + " — this backup holds "
                      "the tables that WERE readable, plus JSON stores + "
                      "the uploads manifest.")
    else:
        status = "ok"

    row = {"name": name, "kind": kind, "location": location,
           "size_bytes": size_bytes, "sha256": sha256, "status": status,
           "created_at": started.isoformat(),
           "verified_at": (datetime.now(timezone.utc).isoformat()
                           if verification["ok"] and status in ("ok", "partial")
                           else None)}
    recorded = _insert_backup_row(row, client=client)
    _prune_old_artifacts(settings["keep_last"])

    result = {"name": name, "kind": kind, "status": status,
              "location": location, "size_bytes": size_bytes, "sha256": sha256,
              "record_source": recorded["source"],
              "db_tables": {t: {"status": v["status"], "rows": v["rows"]}
                            for t, v in db_tables.items()},
              "json_stores": len(stores), "json_skipped": skipped,
              "uploads_manifest": {"file_count": manifest["file_count"],
                                   "total_bytes": manifest["total_bytes"],
                                   "video_bytes_included": manifest["video_bytes_included"]},
              "r2": r2_info,
              "verification": verification,
              "errors": errors,
              "created_at": started.isoformat()}
    _log_run({"created_at": started.isoformat(), "name": name, "kind": kind,
              "status": status, "location": location, "size_bytes": size_bytes,
              "sha256": sha256, "errors": errors,
              "verification": verification.get("checks")})
    if status == "failed":
        try:
            from . import notifications as notifications_mod

            notifications_mod.notify_admin(
                "admin", "Backup verification failed",
                f"Backup {name} failed verification: "
                f"{'; '.join(errors)[:500]} Check the Backups admin page.")
        except Exception:  # noqa: BLE001 — alerting must never break the run
            logger.exception("Could not notify admin of failed backup.")
    logger.info("Backup %s finished: status=%s location=%s", name, status, location)
    return result


def verify_artifact_file(path: Path, expected_sha256: str | None = None,
                         client=None) -> dict:
    """Verify one artifact file: re-read it, recompute sha256, parse
    it, and re-check live row counts. Returns {"ok": bool, "checks":
    [...], "errors": [...]}. A live count lower than the artifact's
    count fails verification; a DB that cannot be reached makes the
    count checks 'skipped', not failed — the sha256 + structure
    checks still decide."""
    checks: list = []
    errors: list = []
    try:
        actual_sha = _sha256_file(path)
    except OSError as e:
        return {"ok": False, "checks": checks,
                "errors": [f"cannot read artifact: {e}"]}
    if expected_sha256 is not None and actual_sha != expected_sha256:
        checks.append({"check": "sha256", "ok": False,
                       "detail": "sha256 mismatch — artifact was modified or truncated"})
        return {"ok": False, "checks": checks,
                "errors": ["sha256 mismatch — artifact was modified or truncated"]}
    checks.append({"check": "sha256", "ok": True, "detail": actual_sha[:16] + "…"})
    try:
        artifact = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        checks.append({"check": "parse", "ok": False, "detail": str(e)[:200]})
        return {"ok": False, "checks": checks,
                "errors": [f"artifact is not valid JSON: {e}"]}
    if artifact.get("format") != "shortsage-backup-v1":
        checks.append({"check": "format", "ok": False,
                       "detail": "unknown backup format"})
        return {"ok": False, "checks": checks,
                "errors": ["unknown backup format"]}
    checks.append({"check": "format", "ok": True, "detail": "shortsage-backup-v1"})
    if not isinstance(artifact.get("json_stores"), dict):
        checks.append({"check": "json_stores", "ok": False,
                       "detail": "json_stores missing"})
        errors.append("json_stores missing from artifact")
    else:
        checks.append({"check": "json_stores", "ok": True,
                       "detail": f"{len(artifact['json_stores'])} stores"})
    tables = (artifact.get("db") or {}).get("tables") or {}
    data = (artifact.get("db") or {}).get("data") or {}
    for table, info in tables.items():
        if info.get("status") != "ok":
            checks.append({"check": f"db:{table}", "ok": True,
                           "detail": f"not backed up ({info.get('status')}) — skipped"})
            continue
        live, err = _count_table(table, client=client)
        if err is not None:
            checks.append({"check": f"db:{table}", "ok": True,
                           "detail": "live count unavailable — skipped "
                                     f"({err.get('code')})"})
            continue
        artifact_rows = len(data.get(table) or [])
        if live is not None and live < artifact_rows:
            checks.append({"check": f"db:{table}", "ok": False,
                           "detail": f"live rows ({live}) < backup rows ({artifact_rows})"})
            errors.append(f"table {table}: live rows ({live}) fewer than "
                          f"backup rows ({artifact_rows}) — rows were lost")
        else:
            checks.append({"check": f"db:{table}", "ok": True,
                           "detail": f"backup {artifact_rows} rows, live {live}"})
    return {"ok": not errors, "checks": checks, "errors": errors}


def verify_backup(name: str, client=None) -> dict:
    """Verify a recorded backup by name. Returns the verification
    dict plus the backup row (or an error when unknown)."""
    history = list_backups(client=client)
    row = next((b for b in history["backups"] if b.get("name") == name), None)
    if row is None:
        return {"ok": False, "error": f"Unknown backup: {name}"}
    location = row.get("location") or ""
    if location.startswith("r2://"):
        return {"ok": False,
                "error": "This backup lives on R2 only — download it to "
                         "backend/data/backups/ first, then verify."}
    path = Path(location)
    if not path.is_file():
        path = BACKUP_DIR / f"{name}.json"
    if not path.is_file():
        return {"ok": False, "error": f"Artifact file not found: {location}"}
    result = verify_artifact_file(path, expected_sha256=row.get("sha256"),
                                  client=client)
    result["name"] = name
    return result


# --- Restore ------------------------------------------------------------------
def restore_backup(name: str, confirm: bool = False, client=None) -> dict:
    """Restore a backup: re-import JSON stores + DB rows, check the
    uploads manifest. ``confirm`` must be True (the admin page asks
    first). Never deletes anything. Video bytes the backup does not
    have are reported missing, never pretended to be restored."""
    if not confirm:
        raise ValueError("Restore needs confirm=true — this overwrites "
                         "live JSON stores and upserts database rows.")
    history = list_backups(client=client)
    row = next((b for b in history["backups"] if b.get("name") == name), None)
    if row is None:
        raise ValueError(f"Unknown backup: {name}")
    location = row.get("location") or ""
    if location.startswith("r2://"):
        raise ValueError("This backup lives on R2 only — download it to "
                         "backend/data/backups/ first, then restore.")
    path = Path(location)
    if not path.is_file():
        path = BACKUP_DIR / f"{name}.json"
    if not path.is_file():
        raise ValueError(f"Artifact file not found: {location}")
    try:
        artifact = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"Backup artifact is unreadable: {e}") from e
    if artifact.get("format") != "shortsage-backup-v1":
        raise ValueError("Unknown backup format — refusing to restore.")

    # JSON stores back (atomic writes; secrets are never in an
    # artifact, and any path escaping DATA_DIR is refused).
    restored_stores: list = []
    skipped_stores: list = []
    for rel, content in (artifact.get("json_stores") or {}).items():
        if rel in SECRET_FILES or rel.split("/")[0] in SKIPPED_DIRS:
            skipped_stores.append({"path": rel, "reason": "secret/skipped file — never restored"})
            continue
        target = DATA_DIR / rel
        try:
            target.resolve().relative_to(DATA_DIR.resolve())
        except ValueError:
            skipped_stores.append({"path": rel, "reason": "path escapes the data dir"})
            continue
        try:
            _atomic_write_bytes(target, json.dumps(content, indent=2).encode("utf-8"))
            restored_stores.append(rel)
        except OSError as e:
            skipped_stores.append({"path": rel, "reason": str(e)[:200]})

    # DB rows back (upsert; a missing table is reported, not fatal).
    db_report: dict = {}
    for table, rows in ((artifact.get("db") or {}).get("data") or {}).items():
        if not isinstance(rows, list):
            continue
        db_report[table] = _upsert_rows(table, rows, client=client)

    # Uploads manifest: which video files are actually present now?
    try:
        from . import storage as storage_mod

        backend = storage_mod.get_storage()
    except Exception:  # noqa: BLE001
        backend = None
    manifest = artifact.get("uploads_manifest") or {}
    present: list = []
    missing: list = []
    for entry in manifest.get("files") or []:
        rel = entry.get("path") or ""
        local_path = _uploads_root() / rel
        ok = False
        if local_path.is_file() and entry.get("sha256"):
            try:
                ok = _sha256_file(local_path) == entry["sha256"]
            except OSError:
                ok = False
        elif local_path.is_file():
            ok = True
        if not ok and backend is not None and getattr(backend, "name", "") == "r2":
            try:
                ok = backend.exists(f"backups/{name}/uploads/{rel}")
            except Exception:  # noqa: BLE001
                ok = False
        (present if ok else missing).append(rel)
    report = {
        "name": name, "kind": row.get("kind"),
        "restored_json_stores": restored_stores,
        "skipped_json_stores": skipped_stores,
        "db": {t: {"inserted": v["inserted"],
                   "error": v["error"]} for t, v in db_report.items()},
        "uploads": {"present": present, "missing": missing,
                    "video_bytes_included": bool(manifest.get("video_bytes_included")),
                    "note": ("Video files listed under 'missing' were NOT "
                             "restored — this backup holds only their manifest "
                             "entry (configure R2 for byte-level backups).")
                            if missing else "All manifest files present."},
    }
    try:
        from . import admin_audit as admin_audit_mod

        admin_audit_mod.log_admin_event(
            "backup_restored",
            f"Admin restored backup {name}: {len(restored_stores)} JSON stores, "
            f"{len(present)} upload files present, {len(missing)} missing.",
            "admin")
    except Exception:  # noqa: BLE001
        pass
    return report


def list_run_log(limit: int = 20) -> list:
    """Recent backup runs, newest first."""
    try:
        log = json.loads(RUN_LOG_PATH.read_text(encoding="utf-8"))
        rows = log if isinstance(log, list) else []
    except (OSError, ValueError):
        rows = []
    rows.sort(key=lambda e: e.get("created_at") or "", reverse=True)
    return rows[: max(1, min(limit, 100))]


# --- Scheduler ------------------------------------------------------------------
def _scheduler_enabled() -> bool:
    return (os.getenv("SHORTSAGE_AUTO_BACKUP_ENABLED", "1").strip().lower()
            not in ("0", "false", "no", "off"))


def ensure_started() -> bool:
    """Start the weekly backup daemon thread (once per process).
    No-op when SHORTSAGE_AUTO_BACKUP_ENABLED=0. Returns True when
    the thread is (now) running."""
    global _SCHEDULER_STARTED
    with _SCHEDULER_LOCK:
        if _SCHEDULER_STARTED:
            return True
        if not _scheduler_enabled():
            logger.info("Auto-backup scheduler is OFF "
                        "(SHORTSAGE_AUTO_BACKUP_ENABLED=0).")
            return False
        _SCHEDULER_STARTED = True
    thread = threading.Thread(target=_scheduler_loop, daemon=True,
                              name="shortsage-auto-backup")
    thread.start()
    logger.info("Auto-backup scheduler started: %s", describe_schedule())
    return True


def _scheduler_loop() -> None:
    while True:
        try:
            settings = get_settings()
            if not settings["enabled"]:
                time.sleep(3600)
                continue
            nxt = next_run_at(settings)
            wait = max(0.0, (nxt - datetime.now(nxt.tzinfo)).total_seconds())
            logger.info("Next automatic backup at %s (in %.0f seconds).",
                        nxt.isoformat(), wait)
            time.sleep(wait)
            # Settings may have changed while sleeping — re-read.
            settings = get_settings()
            if settings["enabled"]:
                run_backup("weekly-auto")
        except Exception:  # noqa: BLE001 — the daemon must never die
            logger.exception("Auto-backup scheduler error; retrying in 1 hour.")
            time.sleep(3600)
