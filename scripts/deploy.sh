#!/usr/bin/env bash
# ShortSage VPS deploy — build a release, verify it, switch traffic.
#
# Layout on the VPS (DEPLOY_ROOT, default /opt/shortsage):
#   releases/<version>/   one directory per release (code only)
#   current -> releases/<version>/   atomic symlink; services run from here
#   data/                 SHARED data (projects, uploads, JSON stores,
#                         versions.json history) — NEVER inside a release,
#                         NEVER deleted or rolled back
#   shared/backend.env    secrets (ADMIN_TOKEN, Supabase, Razorpay...)
#   scripts/              this deploy system (self-updated each deploy)
#   logs/                 deploy / rollback / service logs
#   run/                  pidfiles (pidfile service manager only)
#
# What a deploy does, in order:
#   1. read the version from the source VERSION file (--version must
#      match it — the version number is checked, not just the commit)
#   2. copy the source into releases/<version>/ (code only)
#   3. run scripts/pre_deploy_check.py on the new release
#   4. build version.json (version + commit + build time + SHA-256
#      of every shipped file) and VERIFY it before switching
#   5. maintenance ON, atomic symlink switch, restart services
#   6. health + version + manifest + frontend checks; on ANY failure
#      automatically roll back to the previous release
#   7. maintenance OFF, smoke check (version + login + dashboard
#      data endpoints when test credentials are given), record the
#      deploy in the release history, spawn the 5-minute watch
#
# Data is NEVER rolled back — a rollback swaps code only. If the
# deploy fails, the previous release is restored and the admin is
# notified in the admin inbox.
#
# Usage:
#   scripts/deploy.sh [--source DIR] [--deps-from DIR] [--version VER] [--deploy-root DIR]
#       [--deployed-by NAME] [--backend-port N] [--frontend-port N]
#       [--service-manager systemd|pidfile] [--api-url URL] [--app-url URL]
#       [--no-frontend-build] [--build-from DIR] [--install-deps]
#       [--skip-pre-check] [--no-watch] [--no-smoke]
#       [--smoke-user EMAIL] [--smoke-pass PASS]
#       [--self-test-tamper] [--force]
#
# --deps-from DIR: a checkout that holds backend/.venv and
# frontend/node_modules, used when the source is a lean copy without
# them (test copies). --install-deps builds them instead (real VPS).
#
# --self-test-tamper is a TEST-ONLY flag: it corrupts one file after
# the manifest is built, to prove the pre-switch check refuses the
# deploy. Never use it for a real deploy.
set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

SOURCE="${REPO_ROOT}"
DEPS_FROM=""
VERSION_ARG=""
DEPLOY_ROOT="${SHORTSAGE_DEPLOY_ROOT:-/opt/shortsage}"
DEPLOYED_BY="${USER:-admin}"
BACKEND_PORT="${SHORTSAGE_BACKEND_PORT:-8000}"
FRONTEND_PORT="${SHORTSAGE_FRONTEND_PORT:-3000}"
API_URL=""
APP_URL=""
NO_FRONTEND_BUILD=0
BUILD_FROM=""
INSTALL_DEPS=0
SKIP_PRE_CHECK=0
NO_WATCH=0
NO_SMOKE=0
SMOKE_USER=""
SMOKE_PASS=""
SELF_TEST_TAMPER=0
FORCE=0

while [ $# -gt 0 ]; do
    case "$1" in
        --source) SOURCE="$2"; shift 2;;
        --deps-from) DEPS_FROM="$2"; shift 2;;
        --version) VERSION_ARG="$2"; shift 2;;
        --deploy-root) DEPLOY_ROOT="$2"; shift 2;;
        --deployed-by) DEPLOYED_BY="$2"; shift 2;;
        --backend-port) BACKEND_PORT="$2"; shift 2;;
        --frontend-port) FRONTEND_PORT="$2"; shift 2;;
        --service-manager) export SHORTSAGE_SERVICE_MANAGER="$2"; shift 2;;
        --api-url) API_URL="$2"; shift 2;;
        --app-url) APP_URL="$2"; shift 2;;
        --no-frontend-build) NO_FRONTEND_BUILD=1; shift;;
        --build-from) BUILD_FROM="$2"; shift 2;;
        --install-deps) INSTALL_DEPS=1; shift;;
        --skip-pre-check) SKIP_PRE_CHECK=1; shift;;
        --no-watch) NO_WATCH=1; shift;;
        --no-smoke) NO_SMOKE=1; shift;;
        --smoke-user) SMOKE_USER="$2"; shift 2;;
        --smoke-pass) SMOKE_PASS="$2"; shift 2;;
        --self-test-tamper) SELF_TEST_TAMPER=1; shift;;
        --force) FORCE=1; shift;;
        *) echo "unknown argument: $1" >&2; exit 2;;
    esac
done

export DEPLOY_ROOT BACKEND_PORT FRONTEND_PORT
# shellcheck source=services.sh
. "${SCRIPT_DIR}/services.sh"

API_URL="${API_URL:-http://127.0.0.1:${BACKEND_PORT}}"
APP_URL="${APP_URL:-http://127.0.0.1:${FRONTEND_PORT}}"

fail() { # $1 = message — record + notify, then exit 1
    log "DEPLOY FAILED: $1"
    record_event "${SOURCE}/backend" "deploy_failed" "${VERSION:-unknown}" "${PREVIOUS:-}" "${COMMIT:-unknown}" "$DEPLOYED_BY" "Deploy failed: $1" || true
    notify_admin "${SOURCE}/backend" "deploy_failed" "Deploy ${VERSION:-unknown} failed" "Deploy failed: $1. The previous version is still live." || true
    exit 1
}

rollback_now() { # $1 = reason — flip back to PREVIOUS via rollback.sh
    local reason="$1"
    log "DEPLOY FAILED: $reason — rolling back to ${PREVIOUS:-<none>}"
    maintenance end-update || true
    if [ -n "${PREVIOUS:-}" ]; then
        bash "${DEPLOY_ROOT}/scripts/rollback.sh" \
            --deploy-root "$DEPLOY_ROOT" --target "$PREVIOUS" \
            --actor auto --reason "deploy of ${VERSION} failed: ${reason}" \
            --backend-port "$BACKEND_PORT" --frontend-port "$FRONTEND_PORT" || \
            log "WARNING: rollback script itself failed — manual intervention needed"
    else
        svc_stop || true
        log "WARNING: no previous release — services stopped, nothing to roll back to"
    fi
    record_event "${SOURCE}/backend" "deploy_failed" "${VERSION}" "${PREVIOUS:-}" "${COMMIT:-unknown}" "$DEPLOYED_BY" "Deploy failed: ${reason}; rolled back to ${PREVIOUS:-none}." || true
    notify_admin "${SOURCE}/backend" "deploy_rollback" "Deploy ${VERSION} failed — rolled back" "Deploy failed: ${reason}. The site is back on ${PREVIOUS:-the previous version}." || true
    exit 1
}

# --- 1. version ----------------------------------------------------------
[ -f "${SOURCE}/VERSION" ] || fail "no VERSION file in source ${SOURCE}"
VERSION="$(tr -d '[:space:]' < "${SOURCE}/VERSION")"
[ -n "$VERSION" ] || fail "empty VERSION file in source ${SOURCE}"
if [ -n "$VERSION_ARG" ] && [ "$VERSION_ARG" != "$VERSION" ]; then
    fail "--version ${VERSION_ARG} does not match the source VERSION file (${VERSION}) — refusing to deploy a version number the code does not carry"
fi
case "$VERSION" in
    *[!0-9A-Za-z.+-]*) fail "version '${VERSION}' is not a valid version string";;
esac
COMMIT="$(git -C "$SOURCE" rev-parse HEAD 2>/dev/null || echo unknown)"
RELEASE_DIR="$(release_dir "$VERSION")"
PREVIOUS="$(current_version)"
log "deploy ${VERSION} (commit ${COMMIT}) from ${SOURCE} to ${DEPLOY_ROOT}; previous live: ${PREVIOUS:-<none>}"

if [ -d "$RELEASE_DIR" ]; then
    if [ "$FORCE" = 1 ] && [ "$PREVIOUS" != "$VERSION" ]; then
        log "release dir ${RELEASE_DIR} exists — --force: rebuilding it"
        rm -rf "$RELEASE_DIR"
    else
        fail "release ${VERSION} already exists at ${RELEASE_DIR} (use --force to rebuild a non-live release)"
    fi
fi

# --- 2. sync this deploy system into the deploy root --------------------
mkdir -p "${DEPLOY_ROOT}/scripts" "${DEPLOY_ROOT}/releases" "${DEPLOY_ROOT}/logs" "${DEPLOY_ROOT}/run"
cp "${SCRIPT_DIR}/services.sh" "${SCRIPT_DIR}/deploy.sh" "${SCRIPT_DIR}/rollback.sh" \
   "${SCRIPT_DIR}/post_deploy_watch.sh" "${SCRIPT_DIR}/build_manifest.py" \
   "${SCRIPT_DIR}/verify_manifest.py" "${SCRIPT_DIR}/record_release_event.py" \
   "${SCRIPT_DIR}/notify_admin.py" "${SCRIPT_DIR}/mint_admin_cookie.py" \
   "${DEPLOY_ROOT}/scripts/"
chmod +x "${DEPLOY_ROOT}/scripts/"*.sh "${DEPLOY_ROOT}/scripts/"*.py

# --- 3. shared data + secrets (first deploy seeds them) ----------------
mkdir -p "${DEPLOY_ROOT}/data/uploads" "${DEPLOY_ROOT}/shared"
if [ ! -f "${DEPLOY_ROOT}/shared/backend.env" ]; then
    if [ -f "${SOURCE}/backend/.env" ]; then
        cp "${SOURCE}/backend/.env" "${DEPLOY_ROOT}/shared/backend.env"
        chmod 600 "${DEPLOY_ROOT}/shared/backend.env"
        log "seeded shared/backend.env from source backend/.env"
    else
        log "WARNING: no backend/.env in source and none in shared/ — the backend will start without secrets"
    fi
fi
if [ ! -f "${DEPLOY_ROOT}/data/plans.json" ] && [ -d "${SOURCE}/backend/data" ]; then
    # Seed the shared data dir from the source checkout's data files
    # (JSON stores only — uploads are per-host and never copied).
    rsync -a --exclude 'uploads' --exclude '*.log' --exclude '*.tmp' \
        "${SOURCE}/backend/data/" "${DEPLOY_ROOT}/data/" 2>/dev/null || \
        cp -a "${SOURCE}/backend/data/." "${DEPLOY_ROOT}/data/" 2>/dev/null || true
    log "seeded shared data dir from source backend/data"
fi

# --- 4. build the release directory (code only) -------------------------
log "copying source into ${RELEASE_DIR}"
rsync -a --delete \
    --exclude '.git' --exclude 'node_modules' --exclude '.next' \
    --exclude '.venv' --exclude '__pycache__' --exclude 'backend/data' \
    --exclude 'backend/.env' --exclude 'frontend/.env.local' \
    --exclude 'docs/video' --exclude '*.mp4' --exclude '*.webm' \
    "${SOURCE}/" "${RELEASE_DIR}/" || fail "rsync of source into release dir failed"
# Shared data + secrets are wired in, never copied into the release.
rm -rf "${RELEASE_DIR}/backend/data"
ln -s "${DEPLOY_ROOT}/data" "${RELEASE_DIR}/backend/data"
ln -s "${DEPLOY_ROOT}/shared/backend.env" "${RELEASE_DIR}/backend/.env"
# Runtime deps: symlink the shared venv / node_modules in simulation;
# a real VPS install runs with --install-deps instead.
if [ "$INSTALL_DEPS" = 1 ]; then
    log "installing backend deps (pip) — this takes a while"
    python3 -m venv "${RELEASE_DIR}/backend/.venv" || fail "venv creation failed"
    "${RELEASE_DIR}/backend/.venv/bin/pip" install -q -r "${RELEASE_DIR}/backend/requirements.txt" || fail "pip install failed"
    log "installing frontend deps (npm ci)"
    (cd "${RELEASE_DIR}/frontend" && npm ci --no-audit --no-fund) || fail "npm ci failed"
else
    # Runtime deps: symlink the shared venv / node_modules. The source
    # usually carries them (a full checkout); a lean source (a test
    # copy without .venv / node_modules) takes them from --deps-from
    # instead. A real VPS install runs with --install-deps.
    VENV_SRC=""
    NODE_SRC=""
    [ -d "${SOURCE}/backend/.venv" ] && VENV_SRC="${SOURCE}/backend/.venv"
    [ -z "$VENV_SRC" ] && [ -n "$DEPS_FROM" ] && [ -d "${DEPS_FROM}/backend/.venv" ] && VENV_SRC="${DEPS_FROM}/backend/.venv"
    [ -d "${SOURCE}/frontend/node_modules" ] && NODE_SRC="${SOURCE}/frontend/node_modules"
    [ -z "$NODE_SRC" ] && [ -n "$DEPS_FROM" ] && [ -d "${DEPS_FROM}/frontend/node_modules" ] && NODE_SRC="${DEPS_FROM}/frontend/node_modules"
    if [ -n "$VENV_SRC" ]; then
        ln -sfn "$VENV_SRC" "${RELEASE_DIR}/backend/.venv"
    else
        fail "no backend .venv in source (and none in --deps-from) and --install-deps not given"
    fi
    if [ -n "$NODE_SRC" ]; then
        ln -sfn "$NODE_SRC" "${RELEASE_DIR}/frontend/node_modules"
    else
        fail "no frontend node_modules in source (and none in --deps-from) and --install-deps not given"
    fi
fi
# Frontend env for the build (API/APP URLs are baked in at build time).
if [ -f "${SOURCE}/frontend/.env.local" ]; then
    cp "${SOURCE}/frontend/.env.local" "${RELEASE_DIR}/frontend/.env.local"
else
    : > "${RELEASE_DIR}/frontend/.env.local"
fi
{
    grep -v '^NEXT_PUBLIC_API_URL=' "${RELEASE_DIR}/frontend/.env.local" | grep -v '^NEXT_PUBLIC_APP_URL=' || true
    printf 'NEXT_PUBLIC_API_URL=%s\nNEXT_PUBLIC_APP_URL=%s\n' "$API_URL" "$APP_URL"
} > "${RELEASE_DIR}/frontend/.env.local.new"
mv "${RELEASE_DIR}/frontend/.env.local.new" "${RELEASE_DIR}/frontend/.env.local"

# --- 5. frontend build ---------------------------------------------------
if [ "$NO_FRONTEND_BUILD" = 1 ]; then
    BUILD_SRC="${BUILD_FROM:-}"
    if [ -z "$BUILD_SRC" ] && [ -n "$PREVIOUS" ] && [ -d "$(release_dir "$PREVIOUS")/frontend/.next" ]; then
        BUILD_SRC="$(release_dir "$PREVIOUS")/frontend/.next"
    elif [ -z "$BUILD_SRC" ] && [ -d "${SOURCE}/frontend/.next" ]; then
        BUILD_SRC="${SOURCE}/frontend/.next"
    fi
    [ -n "$BUILD_SRC" ] && [ -d "$BUILD_SRC" ] || fail "--no-frontend-build needs a .next to copy (give --build-from, or keep a previous release)"
    log "reusing frontend build from ${BUILD_SRC} (--no-frontend-build)"
    cp -a "$BUILD_SRC" "${RELEASE_DIR}/frontend/.next"
else
    log "building frontend (npm run build)"
    (cd "${RELEASE_DIR}/frontend" && npm run build) >>"${DEPLOY_ROOT}/logs/deploy-${VERSION}.log" 2>&1 \
        || fail "frontend build failed — see ${DEPLOY_ROOT}/logs/deploy-${VERSION}.log"
    # Next.js standalone output needs the static assets + public dir.
    if [ -d "${RELEASE_DIR}/frontend/.next/standalone" ]; then
        mkdir -p "${RELEASE_DIR}/frontend/.next/standalone/.next"
        cp -a "${RELEASE_DIR}/frontend/.next/static" "${RELEASE_DIR}/frontend/.next/standalone/.next/static" 2>/dev/null || true
        cp -a "${RELEASE_DIR}/frontend/public" "${RELEASE_DIR}/frontend/.next/standalone/public" 2>/dev/null || true
    fi
    log "frontend build done"
fi

# --- 6. pre-deploy checks ------------------------------------------------
if [ "$SKIP_PRE_CHECK" = 1 ]; then
    log "pre-deploy checks skipped (--skip-pre-check)"
else
    log "running pre-deploy checks on the new release"
    (cd "$RELEASE_DIR" && python3 scripts/pre_deploy_check.py) || fail "pre-deploy checks failed on the new release"
fi

# --- 7. manifest: build, then VERIFY before any switch ------------------
log "building release manifest"
python3 "${DEPLOY_ROOT}/scripts/build_manifest.py" \
    --release-dir "$RELEASE_DIR" --commit "$COMMIT" \
    --deployed-by "$DEPLOYED_BY" --source-dir "$SOURCE" || fail "manifest build failed"
if [ "$SELF_TEST_TAMPER" = 1 ]; then
    # TEST ONLY: corrupt one shipped file after the manifest is built,
    # to prove the pre-switch check below refuses the deploy.
    printf '\n# TEST TAMPER — this line breaks the manifest hash\n' >> "${RELEASE_DIR}/backend/app/version_info.py"
    log "self-test tamper applied to backend/app/version_info.py"
fi
log "verifying manifest before switching traffic"
if ! python3 "${DEPLOY_ROOT}/scripts/verify_manifest.py" --release-dir "$RELEASE_DIR"; then
    fail "manifest verification failed — the release on disk is not the release that was built; old version stays live"
fi

# --- 8. switch ------------------------------------------------------------
maintenance begin-update || true
switch_to "$VERSION"
if ! svc_restart; then
    rollback_now "service restart failed"
fi
if ! wait_health 120; then
    rollback_now "backend did not become healthy within 120s"
fi
if ! wait_version "$VERSION" 60; then
    rollback_now "GET /api/version does not report ${VERSION} (got '$(live_version)')"
fi
if ! python3 "${DEPLOY_ROOT}/scripts/verify_manifest.py" --release-dir "$RELEASE_DIR" --quiet; then
    rollback_now "manifest no longer verifies on the live release"
fi
if ! wait_frontend 60; then
    rollback_now "frontend did not start serving within 60s"
fi
maintenance end-update || true

# --- 9. smoke check -------------------------------------------------------
smoke_ok() {
    health_ok || { log "smoke: /api/health failed"; return 1; }
    version_is "$VERSION" || { log "smoke: /api/version is not ${VERSION}"; return 1; }
    curl -fsS --max-time 10 "${API_BASE}/api/plans" >/dev/null 2>&1 || { log "smoke: /api/plans failed"; return 1; }
    if [ -n "$SMOKE_USER" ] && [ -n "$SMOKE_PASS" ]; then
        # Login is retried: the sign-in round-trips to Supabase, and a
        # transient network blip (502/ConnectError) must not roll back
        # an otherwise good deploy. Three attempts, 5s apart; the HTTP
        # status is logged so a real auth failure is diagnosable.
        local token="" resp="" attempt=0 login_code="000"
        while [ "$attempt" -lt 3 ] && [ -z "$token" ]; do
            attempt=$((attempt + 1))
            resp="$(curl -s -w '\n%{http_code}' --max-time 20 -X POST -H 'Content-Type: application/json' \
                -d "{\"email\":\"${SMOKE_USER}\",\"password\":\"${SMOKE_PASS}\"}" \
                "${API_BASE}/api/auth/login" 2>/dev/null)" || resp=""
            login_code="$(printf '%s' "$resp" | tail -n 1)"
            if [ "$login_code" = "200" ]; then
                # The response body is everything except the final
                # status-code line curl appended — feed ONLY the body
                # to the JSON parser (parsing body+code together
                # fails, so the token came back empty and a good
                # login looked like a failure; found 2026-11-27).
                token="$(printf '%s' "$resp" | sed '$d' | python3 -c "import json,sys; print(json.load(sys.stdin).get('access_token') or '')" 2>/dev/null)"
            fi
            if [ -z "$token" ] && [ "$attempt" -lt 3 ]; then
                log "smoke: login attempt ${attempt} failed (HTTP ${login_code}) — retrying in 5s"
                sleep 5
            fi
        done
        if [ -z "$token" ]; then
            log "smoke: login failed after 3 attempts (last HTTP ${login_code})"
            return 1
        fi
        curl -fsS --max-time 10 -H "Authorization: Bearer ${token}" "${API_BASE}/api/projects" >/dev/null 2>&1 || { log "smoke: /api/projects failed"; return 1; }
        curl -fsS --max-time 10 -H "Authorization: Bearer ${token}" "${API_BASE}/api/usage" >/dev/null 2>&1 || { log "smoke: /api/usage failed"; return 1; }
        log "smoke: login + /api/projects + /api/usage ok"
    else
        log "smoke: no test credentials given — login/dashboard checks skipped honestly"
    fi
    return 0
}
if [ "$NO_SMOKE" = 1 ]; then
    log "smoke check skipped (--no-smoke)"
elif ! smoke_ok; then
    rollback_now "post-deploy smoke check failed"
fi

# --- 10. record, watch, prune --------------------------------------------
record_event "${RELEASE_DIR}/backend" "deploy" "$VERSION" "$PREVIOUS" "$COMMIT" "$DEPLOYED_BY" "Deployed ${VERSION} (commit ${COMMIT})."
if [ "$NO_WATCH" = 1 ]; then
    log "post-deploy watch skipped (--no-watch)"
else
    nohup bash "${DEPLOY_ROOT}/scripts/post_deploy_watch.sh" \
        --deploy-root "$DEPLOY_ROOT" --version "$VERSION" --previous "$PREVIOUS" \
        --timeout 300 --interval 15 \
        --backend-port "$BACKEND_PORT" --frontend-port "$FRONTEND_PORT" \
        >>"${DEPLOY_ROOT}/logs/watch-${VERSION}.log" 2>&1 &
    log "post-deploy watch started (5 min, checks every 15s)"
fi
# Keep the last 3 releases: the live one + the 2 most recent others.
prune_count=0
for dir in $(ls -dt "${DEPLOY_ROOT}"/releases/*/ 2>/dev/null); do
    name="$(basename "$dir")"
    [ "$name" = "$VERSION" ] && continue
    prune_count=$((prune_count + 1))
    if [ "$prune_count" -gt 2 ]; then
        log "pruning old release ${name}"
        rm -rf "$dir"
    fi
done
log "DEPLOY OK: ${VERSION} is live (previous: ${PREVIOUS:-<none>}). Data was not touched."
