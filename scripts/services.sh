#!/usr/bin/env bash
# Shared helpers for the ShortSage VPS deploy system:
#   scripts/deploy.sh, scripts/rollback.sh, scripts/post_deploy_watch.sh
#
# Two service managers:
#   systemd — the real VPS path. Units are rendered from
#     deploy/systemd/*.service by scripts/install_units.sh and
#     restarted with `sudo -n systemctl ...`.
#   pidfile — simulation fallback on a machine without working
#     systemd units (this dev VM can run systemd, but the pidfile
#     path is kept for hosts that cannot). Services are started
#     with nohup and tracked in <deploy-root>/run/*.pid.
#
# Pick with SHORTSAGE_SERVICE_MANAGER=systemd|pidfile (default:
# systemd when the units exist, else pidfile). Unit names come from
# SHORTSAGE_BACKEND_UNIT / SHORTSAGE_FRONTEND_UNIT
# (default shortsage-backend / shortsage-frontend).
#
# Required env (set by the caller scripts):
#   DEPLOY_ROOT    — the VPS root, e.g. /opt/shortsage
#   BACKEND_PORT   — API port (default 8000)
#   FRONTEND_PORT  — web port (default 3000)
#
# This file is sourced, never executed directly.
# shellcheck disable=SC2034

DEPLOY_ROOT="${DEPLOY_ROOT:-/opt/shortsage}"
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-3000}"
BACKEND_UNIT="${SHORTSAGE_BACKEND_UNIT:-shortsage-backend}"
FRONTEND_UNIT="${SHORTSAGE_FRONTEND_UNIT:-shortsage-frontend}"
SERVICE_MANAGER="${SHORTSAGE_SERVICE_MANAGER:-auto}"

API_BASE="http://127.0.0.1:${BACKEND_PORT}"
WEB_BASE="http://127.0.0.1:${FRONTEND_PORT}"

log() { printf '%s %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"; }

# --- version / health probes (stdlib python, no jq dependency) --------
api_get_json() { # $1 = path ; prints the body, exit code = curl's
    curl -fsS --max-time 10 "${API_BASE}$1" 2>/dev/null
}

health_ok() { # true when GET /api/health answers status ok
    local body
    body="$(api_get_json /api/health)" || return 1
    printf '%s' "$body" | python3 -c "import json,sys; sys.exit(0 if json.load(sys.stdin).get('status') == 'ok' else 1)" 2>/dev/null
}

live_version() { # prints the version GET /api/version reports, or nothing
    local body
    body="$(api_get_json /api/version)" || return 1
    printf '%s' "$body" | python3 -c "import json,sys; print(json.load(sys.stdin).get('version') or '')" 2>/dev/null
}

version_is() { # $1 = expected version
    [ "$(live_version)" = "$1" ]
}

wait_health() { # $1 = timeout seconds (default 120)
    local timeout="${1:-120}" waited=0
    while [ "$waited" -lt "$timeout" ]; do
        if health_ok; then return 0; fi
        sleep 2; waited=$((waited + 2))
    done
    return 1
}

wait_version() { # $1 = expected version, $2 = timeout seconds (default 120)
    local want="$1" timeout="${2:-120}" waited=0
    while [ "$waited" -lt "$timeout" ]; do
        if version_is "$want"; then return 0; fi
        sleep 2; waited=$((waited + 2))
    done
    return 1
}

wait_frontend() { # $1 = timeout seconds (default 60) — any 2xx/3xx counts
    local timeout="${1:-60}" waited=0 code
    while [ "$waited" -lt "$timeout" ]; do
        code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "${WEB_BASE}/" 2>/dev/null || echo 000)"
        case "$code" in 2*|3*) return 0;; esac
        sleep 2; waited=$((waited + 2))
    done
    return 1
}

# --- release layout -----------------------------------------------------
# Atomic switch: build a fresh symlink and rename it over `current`.
# The rename is atomic — there is no moment where `current` points
# at nothing or at a half-copied release.
switch_to() { # $1 = version
    local version="$1" tmp_link="${DEPLOY_ROOT}/.current.tmp"
    rm -f "$tmp_link"
    ln -s "releases/${version}" "$tmp_link"
    mv -Tf "$tmp_link" "${DEPLOY_ROOT}/current"
    log "switched current -> releases/${version}"
}

current_version() { # version the `current` symlink points at, or empty
    local target
    [ -L "${DEPLOY_ROOT}/current" ] || return 0
    target="$(readlink "${DEPLOY_ROOT}/current")"
    basename "$target"
}

release_dir() { printf '%s/releases/%s' "$DEPLOY_ROOT" "$1"; }

# --- admin notifications + release history (via the python helpers) ---
# $1 = backend dir whose app code to use (a known-good release).
notify_admin() { # $1=backend-dir $2=type $3=title $4=body
    local backend_dir="$1" ntype="$2" title="$3" body="$4" out
    out="$(SHORTSAGE_NOTIFICATIONS_DATA_DIR="${DEPLOY_ROOT}/data" \
    PYTHONPATH="$backend_dir" \
    python3 "${DEPLOY_ROOT}/scripts/notify_admin.py" \
        --type "$ntype" --title "$title" --body "$body" --link "/handrika/releases" 2>&1)" || true
    log "notify: $out"
}

record_event() { # $1=backend-dir $2=event $3=version [$4=previous] [$5=commit] [$6=by] [$7=note]
    local backend_dir="$1" event="$2" version="$3" previous="${4:-}" commit="${5:-}" by="${6:-}" note="${7:-}" out
    out="$(SHORTSAGE_VERSIONS_DATA_DIR="${DEPLOY_ROOT}/data" \
    SHORTSAGE_DEPLOY_ROOT="${DEPLOY_ROOT}" \
    PYTHONPATH="$backend_dir" \
    python3 "${DEPLOY_ROOT}/scripts/record_release_event.py" \
        --event "$event" --version "$version" \
        ${previous:+--previous-version "$previous"} \
        ${commit:+--commit "$commit"} \
        ${by:+--deployed-by "$by"} \
        --note "$note" 2>&1)" || true
    log "history: $out"
}

# --- admin cookie (for maintenance begin/end-update) --------------------
# Prints "shortsage-admin=<token>" or nothing on failure.
mint_cookie() { # $1 = backend dir whose app code to use
    local backend_dir="$1"
    python3 "${DEPLOY_ROOT}/scripts/mint_admin_cookie.py" \
        --env-file "${DEPLOY_ROOT}/shared/backend.env" \
        --backend-dir "$backend_dir" 2>/dev/null || true
}

maintenance() { # $1 = begin-update|end-update ; best-effort, never fatal
    local action="$1" cookie backend_dir
    backend_dir="$(current_backend_dir)"
    [ -n "$backend_dir" ] || { log "maintenance $action: no live backend dir, skipping"; return 1; }
    cookie="$(mint_cookie "$backend_dir")"
    [ -n "$cookie" ] || { log "maintenance $action: could not mint admin cookie, skipping"; return 1; }
    if curl -fsS --max-time 10 -X POST -H "Cookie: $cookie" "${API_BASE}/api/admin/maintenance/${action}" >/dev/null 2>&1; then
        log "maintenance $action: ok"
        return 0
    fi
    log "maintenance $action: request failed (continuing anyway)"
    return 1
}

current_backend_dir() { # backend dir of the live release, or empty
    local current
    current="$(current_version)"
    [ -n "$current" ] || return 0
    local dir
    dir="$(release_dir "$current")/backend"
    [ -d "$dir" ] && printf '%s' "$dir"
}

# --- service control ----------------------------------------------------
_manager() {
    if [ "$SERVICE_MANAGER" != "auto" ]; then printf '%s' "$SERVICE_MANAGER"; return 0; fi
    if systemctl cat "${BACKEND_UNIT}.service" >/dev/null 2>&1 && systemctl cat "${FRONTEND_UNIT}.service" >/dev/null 2>&1; then
        printf 'systemd'
    else
        printf 'pidfile'
    fi
}

svc_systemd() { # $1 = start|stop|restart
    local action="$1"
    log "systemd $action $BACKEND_UNIT $FRONTEND_UNIT"
    sudo -n systemctl "$action" "${BACKEND_UNIT}.service" "${FRONTEND_UNIT}.service"
}

svc_pidfile_stop() { # $1 = name (backend|frontend)
    local name="$1" pidfile pid waited
    # NOTE: pidfile is assigned on its own line on purpose — bash
    # expands every right-hand side in a `local` statement BEFORE
    # assigning any of them, so `local name="$1"
    # pidfile=".../${name}.pid"` reads the still-unset $name and
    # dies with "unbound variable" under `set -u` (found 2026-11-27:
    # the admin-API rollback died here, after the switch, with the
    # old services never restarted).
    pidfile="${DEPLOY_ROOT}/run/${name}.pid"
    [ -f "$pidfile" ] || return 0
    pid="$(cat "$pidfile")"
    [ -n "$pid" ] || return 0
    if kill -0 "$pid" 2>/dev/null; then
        log "pidfile stop $name (pid $pid)"
        kill "$pid" 2>/dev/null || true
        waited=0
        while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt 10 ]; do sleep 1; waited=$((waited + 1)); done
        if kill -0 "$pid" 2>/dev/null; then
            log "pidfile stop $name: still alive after 10s, SIGKILL"
            kill -9 "$pid" 2>/dev/null || true
        fi
    fi
    rm -f "$pidfile"
}

svc_pidfile_start() { # starts both services from the `current` symlink
    local current backend_dir frontend_dir
    current="$(current_version)"
    [ -n "$current" ] || { log "pidfile start: no current release"; return 1; }
    backend_dir="$(release_dir "$current")/backend"
    frontend_dir="$(release_dir "$current")/frontend/.next/standalone"
    [ -d "$backend_dir" ] || { log "pidfile start: no backend dir $backend_dir"; return 1; }
    [ -f "$frontend_dir/server.js" ] || { log "pidfile start: no frontend standalone server at $frontend_dir/server.js"; return 1; }
    mkdir -p "${DEPLOY_ROOT}/run" "${DEPLOY_ROOT}/logs"
    log "pidfile start backend (port $BACKEND_PORT) from $backend_dir"
    (
        cd "$backend_dir" || exit 1
        SHORTSAGE_DATA_DIR="${DEPLOY_ROOT}/data" \
        SHORTSAGE_VERSIONS_DATA_DIR="${DEPLOY_ROOT}/data" \
        SHORTSAGE_NOTIFICATIONS_DATA_DIR="${DEPLOY_ROOT}/data" \
        SHORTSAGE_MAINTENANCE_DATA_DIR="${DEPLOY_ROOT}/data" \
        SHORTSAGE_ADMIN_DATA_DIR="${DEPLOY_ROOT}/data" \
        SHORTSAGE_DEPLOY_ROOT="${DEPLOY_ROOT}" \
        nohup ./.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "$BACKEND_PORT" \
            >>"${DEPLOY_ROOT}/logs/backend.log" 2>&1 &
        echo $! > "${DEPLOY_ROOT}/run/backend.pid"
    )
    log "pidfile start frontend (port $FRONTEND_PORT) from $frontend_dir"
    (
        cd "$frontend_dir" || exit 1
        PORT="$FRONTEND_PORT" HOSTNAME=127.0.0.1 \
        nohup node server.js >>"${DEPLOY_ROOT}/logs/frontend.log" 2>&1 &
        echo $! > "${DEPLOY_ROOT}/run/frontend.pid"
    )
    return 0
}

svc_start() {
    if [ "$(_manager)" = "systemd" ]; then svc_systemd start; else svc_pidfile_start; fi
}

svc_stop() {
    if [ "$(_manager)" = "systemd" ]; then svc_systemd stop; else svc_pidfile_stop backend; svc_pidfile_stop frontend; fi
}

svc_restart() {
    if [ "$(_manager)" = "systemd" ]; then svc_systemd restart; else svc_stop; svc_pidfile_start; fi
}
