#!/usr/bin/env bash
# ShortSage VPS rollback — switch the services back to a previous release.
#
# A rollback swaps CODE ONLY. Data (projects, uploads, payments,
# subscriptions, credits, accounts) is NEVER rolled back — it lives
# in the shared data directory outside the release dirs, and this
# script never touches it.
#
# Usage:
#   scripts/rollback.sh --deploy-root DIR --target VERSION
#       [--actor admin|auto|script] [--reason TEXT]
#       [--backend-port N] [--frontend-port N] [--no-notify]
#   scripts/rollback.sh --deploy-root DIR --previous   (newest non-live release)
#
# --actor auto is used by deploy.sh and the post-deploy watch when a
# deploy fails; it records an "auto_rollback" event and notifies the
# admin. --actor admin records a plain "rollback" event.
set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

DEPLOY_ROOT="${SHORTSAGE_DEPLOY_ROOT:-/opt/shortsage}"
TARGET=""
USE_PREVIOUS=0
ACTOR="${SHORTSAGE_ROLLBACK_ACTOR:-script}"
REASON=""
BACKEND_PORT="${SHORTSAGE_BACKEND_PORT:-8000}"
FRONTEND_PORT="${SHORTSAGE_FRONTEND_PORT:-3000}"
NO_NOTIFY=0

while [ $# -gt 0 ]; do
    case "$1" in
        --deploy-root) DEPLOY_ROOT="$2"; shift 2;;
        --target) TARGET="$2"; shift 2;;
        --previous) USE_PREVIOUS=1; shift;;
        --actor) ACTOR="$2"; shift 2;;
        --reason) REASON="$2"; shift 2;;
        --backend-port) BACKEND_PORT="$2"; shift 2;;
        --frontend-port) FRONTEND_PORT="$2"; shift 2;;
        --no-notify) NO_NOTIFY=1; shift;;
        *) echo "unknown argument: $1" >&2; exit 2;;
    esac
done

export DEPLOY_ROOT BACKEND_PORT FRONTEND_PORT
# shellcheck source=services.sh
. "${SCRIPT_DIR}/services.sh"

[ -d "$DEPLOY_ROOT" ] || { log "ROLLBACK FAILED: deploy root does not exist: $DEPLOY_ROOT"; exit 1; }
CURRENT="$(current_version)"
if [ "$USE_PREVIOUS" = 1 ]; then
    # Newest release by mtime that is not the live one.
    for dir in $(ls -dt "${DEPLOY_ROOT}"/releases/*/ 2>/dev/null); do
        name="$(basename "$dir")"
        if [ "$name" != "$CURRENT" ]; then TARGET="$name"; break; fi
    done
fi
[ -n "$TARGET" ] || { log "ROLLBACK FAILED: no target version given and no previous release found"; exit 1; }
[ -d "$(release_dir "$TARGET")" ] || { log "ROLLBACK FAILED: no release ${TARGET} at $(release_dir "$TARGET")"; exit 1; }
[ "$TARGET" != "$CURRENT" ] || { log "ROLLBACK FAILED: ${TARGET} is already the live version"; exit 1; }
[ -f "$(release_dir "$TARGET")/version.json" ] || { log "ROLLBACK FAILED: release ${TARGET} has no manifest — refusing to roll back to an unverified release"; exit 1; }

log "rolling back ${CURRENT:-<none>} -> ${TARGET} (actor: ${ACTOR}; reason: ${REASON:-<none>})"
maintenance begin-update || true
switch_to "$TARGET"
if ! svc_restart; then
    log "ROLLBACK FAILED: service restart failed after switching to ${TARGET} — manual intervention needed"
    maintenance end-update || true
    exit 1
fi
if ! wait_health 120; then
    log "ROLLBACK FAILED: backend on ${TARGET} did not become healthy within 120s — manual intervention needed"
    maintenance end-update || true
    exit 1
fi
if ! wait_version "$TARGET" 60; then
    log "ROLLBACK FAILED: GET /api/version does not report ${TARGET} (got '$(live_version)') — manual intervention needed"
    maintenance end-update || true
    exit 1
fi
if ! python3 "${DEPLOY_ROOT}/scripts/verify_manifest.py" --release-dir "$(release_dir "$TARGET")" --quiet; then
    log "ROLLBACK WARNING: manifest of ${TARGET} does not verify, but it is live and healthy — investigate"
fi
wait_frontend 60 || log "ROLLBACK WARNING: frontend did not answer within 60s on ${TARGET} — investigate"
maintenance end-update || true

# History + admin notice. Use the TARGET release's code (known good).
EVENT="rollback"
[ "$ACTOR" = "auto" ] && EVENT="auto_rollback"
record_event "$(release_dir "$TARGET")/backend" "$EVENT" "$TARGET" "$CURRENT" "" "$ACTOR" "Rolled back ${CURRENT:-<none>} -> ${TARGET}. Reason: ${REASON:-<none>}. Data was not touched."
if [ "$NO_NOTIFY" = 0 ]; then
    if [ "$ACTOR" = "auto" ]; then
        notify_admin "$(release_dir "$TARGET")/backend" "deploy_rollback" "Auto-rollback to ${TARGET}" "A deploy failed (${REASON:-no reason given}) and the site was automatically rolled back to ${TARGET}. Data was not touched."
    else
        notify_admin "$(release_dir "$TARGET")/backend" "deploy_rollback" "Rolled back to ${TARGET}" "The site was rolled back from ${CURRENT:-<unknown>} to ${TARGET} by ${ACTOR}. Reason: ${REASON:-<none>}. Data was not touched."
    fi
fi
log "ROLLBACK OK: ${TARGET} is live (was ${CURRENT:-<none>}). Data was not touched."
