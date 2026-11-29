"""Versions + rollback for ShortSage (Phase 6 — admin settings only).

Three things live here, and the admin page says exactly what each
does:

1. Build/version history — every server start records one entry
   {version, phase, started_at} so the admin can see what build is
   running and when it started. GET /api/version returns the same
   facts publicly.

2. Settings snapshots + rollback — before an admin changes plans or
   feature flags, the CURRENT settings are snapshotted (plans, flags,
   and keys *metadata* only — configured true/false, never a secret
   value). POST /api/admin/versions/{id}/rollback restores the
   plans + flags from that snapshot.

3. Release history — the VPS deploy / rollback scripts record one
   entry per deploy, rollback and auto-rollback
   (record_release_event). GET /api/admin/releases lists them plus
   the release directories on disk. A code rollback NEVER touches
   user data — no credits, subscriptions, payments, projects, clips,
   or accounts are changed or deleted. It only swaps the code
   directory the services run from. There is no code rollback in the
   settings snapshot above: restoring a previous app build is a
   deploy action, not a settings action.

What rollback does NOT do (stated on the admin page and in the
rollback response): it never touches user data — no credits,
subscriptions, payments, projects, clips, or accounts are changed
or deleted. It only restores admin-managed settings. There is no
code rollback here: restoring a previous app build is a deploy
action, not a settings action.

Storage: ``backend/data/versions.json`` (env override
``SHORTSAGE_VERSIONS_DATA_DIR`` — the None-aware form). At most 50
snapshots are kept (oldest pruned); build entries are never pruned
below the most recent 20; release events are kept up to the most
recent 50.
"""
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_VERSIONS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "versions.json"

MAX_SNAPSHOTS = 50
MAX_BUILDS = 20
MAX_RELEASE_EVENTS = 50

# Release events recorded by the VPS deploy / rollback scripts
# (scripts/deploy.sh, scripts/rollback.sh): "deploy", "rollback",
# "auto_rollback", "rollback_requested", "deploy_failed",
# "watch_passed". They live in the same versions.json store as
# builds and snapshots — and because the store sits in the SHARED
# data directory (outside any release dir), the history survives
# every deploy and rollback.
RELEASE_EVENTS = (
    "deploy",
    "rollback",
    "auto_rollback",
    "rollback_requested",
    "deploy_failed",
    "watch_passed",
)

_LOCK = threading.RLock()
_BOOT_RECORDED = False


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _empty_store() -> dict:
    return {"entries": []}


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("entries"), list):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return _empty_store()


def _save(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, STORE_PATH)


def _prune(store: dict) -> None:
    builds = [e for e in store["entries"] if e.get("kind") == "build"][-MAX_BUILDS:]
    snaps = [e for e in store["entries"] if e.get("kind") == "snapshot"][-MAX_SNAPSHOTS:]
    releases = [e for e in store["entries"] if e.get("kind") == "release"][-MAX_RELEASE_EVENTS:]
    store["entries"] = sorted(builds + snaps + releases, key=lambda e: e.get("created_at") or "")


def record_build(version: str, phase: int) -> dict:
    """One entry per server start (guarded so a repeated import in
    one process records once). Returns the entry."""
    global _BOOT_RECORDED
    with _LOCK:
        if _BOOT_RECORDED:
            store = _load()
            for entry in reversed(store["entries"]):
                if entry.get("kind") == "build":
                    return entry
            _BOOT_RECORDED = False
        entry = {
            "id": f"ver_{uuid.uuid4().hex[:12]}",
            "kind": "build",
            "version": version,
            "phase": phase,
            "created_at": _now_iso(),
            "note": f"Server started on {version} (phase {phase}).",
        }
        store = _load()
        store["entries"].append(entry)
        _prune(store)
        _save(store)
        _BOOT_RECORDED = True
        return dict(entry)


def snapshot(note: str) -> dict:
    """Capture the current admin-managed settings (plans + flags +
    keys metadata only — never a secret value). Called BEFORE an
    admin mutation so rollback can restore the previous state.
    Returns the snapshot entry (without the payload)."""
    from . import flags as flags_mod
    from . import plans as plans_mod
    from . import turnstile as turnstile_mod
    from . import ai_providers as ai_mod

    with _LOCK:
        payload = {
            "plans": plans_mod._read_raw(),
            "flags": flags_mod.all_flags(),
            "turnstile_configured": turnstile_mod.configured(),
            "turnstile_enabled": turnstile_mod.is_enabled(),
            "ai_configured": ai_mod.get_provider().configured() if hasattr(ai_mod, "get_provider") else False,
        }
        entry = {
            "id": f"snap_{uuid.uuid4().hex[:12]}",
            "kind": "snapshot",
            "version": None,
            "phase": None,
            "created_at": _now_iso(),
            "note": note,
            "data": payload,
        }
        store = _load()
        store["entries"].append(entry)
        _prune(store)
        _save(store)
        out = {k: v for k, v in entry.items() if k != "data"}
        out["covers"] = ["plans", "flags", "turnstile (metadata only)", "ai (metadata only)"]
        return out


def list_entries(limit: int = 50) -> list[dict]:
    """Version history, newest first. Snapshot payloads are never
    listed (they can be large); rollback fetches one by id."""
    with _LOCK:
        store = _load()
        out = []
        for entry in sorted(store["entries"], key=lambda e: e.get("created_at") or "", reverse=True):
            row = {k: v for k, v in entry.items() if k != "data"}
            if entry.get("kind") == "snapshot":
                row["covers"] = ["plans", "flags", "turnstile (metadata only)", "ai (metadata only)"]
            out.append(row)
        return out[: max(1, min(limit, 200))]


def get_snapshot(snapshot_id: str) -> dict | None:
    with _LOCK:
        store = _load()
        for entry in store["entries"]:
            if entry.get("id") == snapshot_id and entry.get("kind") == "snapshot":
                return json.loads(json.dumps(entry))
        return None


def rollback(snapshot_id: str) -> dict:
    """Restore plans + flags from a snapshot. NEVER touches user
    data (credits, subscriptions, payments, projects, clips,
    accounts). Raises KeyError for an unknown id and ValueError
    for a snapshot without restorable data. Returns what was
    restored, explicitly listing what was NOT touched."""
    from . import flags as flags_mod
    from . import plans as plans_mod

    entry = get_snapshot(snapshot_id)
    if entry is None:
        raise KeyError(f"Unknown snapshot: {snapshot_id}.")
    data = entry.get("data") or {}
    restored: list[str] = []
    with _LOCK:
        if isinstance(data.get("plans"), list) and data["plans"]:
            plans = [plans_mod.Plan(**p) for p in data["plans"]]
            plans_mod.save_plans(plans)
            restored.append("plans")
        if isinstance(data.get("flags"), dict):
            flags_mod.set_flags({k: bool(v) for k, v in data["flags"].items() if k in flags_mod.FLAGS})
            restored.append("flags")
    if not restored:
        raise ValueError("That snapshot has nothing restorable (no plans or flags saved).")
    return {
        "detail": f"Rolled back to the snapshot from {entry.get('created_at')} ({entry.get('note')}).",
        "snapshot_id": snapshot_id,
        "restored": restored,
        "not_touched": ["credits", "subscriptions", "payments", "projects", "clips", "accounts"],
    }


# --- VPS releases (code deploys + rollbacks) ---------------------------
# A code release is a directory under <deploy-root>/releases/<version>
# with a version.json manifest. The deploy root is configured on the
# VPS only, via the SHORTSAGE_DEPLOY_ROOT env var. A dev checkout has
# no deploy root — get_deploy_root() returns None and the admin
# releases endpoints say so honestly instead of inventing one.
#
# Data is NEVER part of a release: the shared data directory lives
# outside the release dirs, so a deploy or rollback swaps code only.
# Rolling back never touches projects, uploads, payments,
# subscriptions, credits or accounts.


def get_deploy_root() -> Path | None:
    """The VPS deploy root, or None on a host without one."""
    env = os.environ.get("SHORTSAGE_DEPLOY_ROOT")
    if not env:
        return None
    return Path(env)


def record_release_event(
    event: str,
    version: str,
    previous_version: str | None = None,
    commit: str | None = None,
    deployed_by: str | None = None,
    note: str = "",
) -> dict:
    """One history entry per deploy / rollback / auto-rollback.
    ``event`` must be one of RELEASE_EVENTS. Returns the entry."""
    if event not in RELEASE_EVENTS:
        raise ValueError(f"Unknown release event: {event!r}.")
    with _LOCK:
        entry = {
            "id": f"rel_{uuid.uuid4().hex[:12]}",
            "kind": "release",
            "event": event,
            "version": version,
            "previous_version": previous_version,
            "commit": commit,
            "deployed_by": deployed_by,
            "created_at": _now_iso(),
            "note": note,
        }
        store = _load()
        store["entries"].append(entry)
        _prune(store)
        _save(store)
        return dict(entry)


def list_release_events(limit: int = 50) -> list[dict]:
    """Release history, newest first (deploy / rollback /
    auto-rollback events only)."""
    with _LOCK:
        store = _load()
        rows = [e for e in store["entries"] if e.get("kind") == "release"]
        rows.sort(key=lambda e: e.get("created_at") or "", reverse=True)
        return [dict(e) for e in rows[: max(1, min(limit, 200))]]


def scan_releases(deploy_root: Path) -> list[dict]:
    """Every release directory under <deploy-root>/releases that has
    a readable version.json manifest, newest first by build time.
    Each row is marked is_current when the `current` symlink points
    at it. Directories without a manifest are skipped honestly
    (they are not releases)."""
    deploy_root = Path(deploy_root)
    releases_dir = deploy_root / "releases"
    current_target = None
    current_link = deploy_root / "current"
    try:
        if current_link.is_symlink():
            current_target = os.path.realpath(current_link)
    except OSError:
        current_target = None
    out: list[dict] = []
    if releases_dir.is_dir():
        for child in sorted(releases_dir.iterdir(), key=lambda p: p.name):
            if not child.is_dir():
                continue
            manifest_path = child / "version.json"
            if not manifest_path.is_file():
                continue
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if not isinstance(data, dict) or not data.get("version"):
                continue
            out.append(
                {
                    "version": data.get("version"),
                    "commit": data.get("commit"),
                    "build_time": data.get("build_time"),
                    "deployed_by": data.get("deployed_by"),
                    "file_count": data.get("file_count"),
                    "files_sha256": data.get("files_sha256"),
                    "path": str(child),
                    "is_current": bool(current_target)
                    and os.path.realpath(child) == current_target,
                }
            )
    out.sort(key=lambda r: r.get("build_time") or "", reverse=True)
    return out


def current_release(deploy_root: Path) -> dict | None:
    """The release the `current` symlink points at, or None."""
    for row in scan_releases(deploy_root):
        if row.get("is_current"):
            return row
    return None
