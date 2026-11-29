#!/usr/bin/env bash
# ShortSage post-deploy watch — the auto-rollback safety net.
#
# deploy.sh spawns this detached after a successful deploy. For 5
# minutes it checks /api/health + /api/version every 15 seconds. If
# either check fails, the new version is treated as broken and the
# site is automatically rolled back to the previous release (via
# rollback.sh), the admin is notified, and the event is recorded.
# If the 5 minutes pass clean, a "watch_passed" event is recorded
# and the watcher exits.
#
# The watcher never touches data — rollback swaps code only.
#
# Usage:
#   scripts/post_deploy_watch.sh --deploy-root DIR --version VER
#       --previous VER --timeout 300 --interval 15
#       [--backend-port N] [--frontend-port N]
set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

DEPLOY_ROOT="${SHORTSAGE_DEPLOY_ROOT:-/opt/shortsage}"
VERSION=""
PREVIOUS=""
TIMEOUT=300
INTERVAL=15
BACKEND_PORT="${SHORTSAGE_BACKEND_PORT:-8000}"
FRONTEND_PORT="${SHORTSAGE_FRONTEND_PORT:-3000}"

while [ $# -gt 0 ]; do
    case "$1" in
        --deploy-root) DEPLOY_ROOT="$2"; shift 2;;
        --version) VERSION="$2"; shift 2;;
        --previous) PREVIOUS="$2"; shift 2;;
        --timeout) TIMEOUT="$2"; shift 2;;
        --interval) INTERVAL="$2"; shift 2;;
        --backend-port) BACKEND_PORT="$2"; shift 2;;
        --frontend-port) FRONTEND_PORT="$2"; shift 2;;
        *) echo "unknown argument: $1" >&2; exit 2;;
    esac
done

export DEPLOY_ROOT BACKEND_PORT FRONTEND_PORT
# shellcheck source=services.sh
. "${SCRIPT_DIR}/services.sh"

[ -n "$VERSION" ] || { log "watch: no --version given"; exit 2; }
log "watch started for ${VERSION} (timeout ${TIMEOUT}s, every ${INTERVAL}s; previous: ${PREVIOUS:-<none>})"
elapsed=0
while [ "$elapsed" -lt "$TIMEOUT" ]; do
    sleep "$INTERVAL"
    elapsed=$((elapsed + INTERVAL))
    if ! health_ok; then
        reason="/api/health failed ${elapsed}s after deploy"
        log "watch: ${reason} — auto-rolling back to ${PREVIOUS:-<none>}"
        if [ -n "$PREVIOUS" ]; then
            bash "${DEPLOY_ROOT}/scripts/rollback.sh" --deploy-root "$DEPLOY_ROOT" \
                --target "$PREVIOUS" --actor auto --reason "$reason" \
                --backend-port "$BACKEND_PORT" --frontend-port "$FRONTEND_PORT" || \
                log "watch: rollback script failed — manual intervention needed"
        else
            notify_admin "${DEPLOY_ROOT}/releases/${VERSION}/backend" "deploy_rollback" "Deploy ${VERSION} failed after going live" "${reason}, but there is no previous release to roll back to. Manual intervention needed."
        fi
        exit 1
    fi
    if ! version_is "$VERSION"; then
        reason="/api/version reported '$(live_version)' instead of ${VERSION} ${elapsed}s after deploy"
        log "watch: ${reason} — auto-rolling back to ${PREVIOUS:-<none>}"
        if [ -n "$PREVIOUS" ]; then
            bash "${DEPLOY_ROOT}/scripts/rollback.sh" --deploy-root "$DEPLOY_ROOT" \
                --target "$PREVIOUS" --actor auto --reason "$reason" \
                --backend-port "$BACKEND_PORT" --frontend-port "$FRONTEND_PORT" || \
                log "watch: rollback script failed — manual intervention needed"
        else
            notify_admin "${DEPLOY_ROOT}/releases/${VERSION}/backend" "deploy_rollback" "Deploy ${VERSION} failed after going live" "${reason}, but there is no previous release to roll back to. Manual intervention needed."
        fi
        exit 1
    fi
done
log "watch passed: ${VERSION} healthy for ${TIMEOUT}s"
record_event "${DEPLOY_ROOT}/releases/${VERSION}/backend" "watch_passed" "$VERSION" "$PREVIOUS" "" "watch" "Post-deploy watch passed: ${VERSION} stayed healthy for ${TIMEOUT}s."
exit 0
