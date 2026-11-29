#!/usr/bin/env bash
# Render the ShortSage systemd units from the templates in
# deploy/systemd/ and install them.
#
# The templates carry placeholders (@DEPLOY_ROOT@, @BACKEND_PORT@,
# @FRONTEND_PORT@, @SERVICE_USER@, @UNIT_PREFIX@) so the same files
# serve the real VPS (/opt/shortsage, shortsage-backend) and a
# simulation (a scratch deploy root, shortsage-sim-backend).
#
# Usage:
#   scripts/install_units.sh [--deploy-root DIR] [--backend-port N]
#       [--frontend-port N] [--user USER] [--unit-prefix PREFIX]
#       [--no-enable]
#
# Installs to /etc/systemd/system/ (needs sudo) and reloads systemd.
# With --no-enable the units are installed but not enabled/started;
# deploy.sh restarts them on the next deploy.
set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

DEPLOY_ROOT="${SHORTSAGE_DEPLOY_ROOT:-/opt/shortsage}"
BACKEND_PORT="${SHORTSAGE_BACKEND_PORT:-8000}"
FRONTEND_PORT="${SHORTSAGE_FRONTEND_PORT:-3000}"
SERVICE_USER=""
UNIT_PREFIX="${SHORTSAGE_UNIT_PREFIX:-shortsage}"
NO_ENABLE=0

while [ $# -gt 0 ]; do
    case "$1" in
        --deploy-root) DEPLOY_ROOT="$2"; shift 2;;
        --backend-port) BACKEND_PORT="$2"; shift 2;;
        --frontend-port) FRONTEND_PORT="$2"; shift 2;;
        --user) SERVICE_USER="$2"; shift 2;;
        --unit-prefix) UNIT_PREFIX="$2"; shift 2;;
        --no-enable) NO_ENABLE=1; shift;;
        *) echo "unknown argument: $1" >&2; exit 2;;
    esac
done

# Default to the real login name (id -un), NOT $USER — $USER can name
# a different account than the one running the install (on this VM
# $USER is "hatch" while the account is root, and a unit with
# User=hatch fails with 217/USER).
SERVICE_USER="${SERVICE_USER:-$(id -un)}"

render() { # $1 = template, $2 = destination unit name
    local template="$1" dest="$2"
    sed -e "s|@DEPLOY_ROOT@|${DEPLOY_ROOT}|g" \
        -e "s|@BACKEND_PORT@|${BACKEND_PORT}|g" \
        -e "s|@FRONTEND_PORT@|${FRONTEND_PORT}|g" \
        -e "s|@SERVICE_USER@|${SERVICE_USER}|g" \
        -e "s|@UNIT_PREFIX@|${UNIT_PREFIX}|g" \
        "$template" > "/tmp/${dest}"
    # @PROXY_ENV@ (backend only): if this host reaches the internet
    # through an egress proxy, the operator's shell already has
    # http_proxy/https_proxy set — bake those variables into the unit
    # so the backend (Supabase, gateways) can reach the outside world
    # too. On a normal VPS there is no proxy, so nothing is baked and
    # the placeholder line is dropped. The proxy URL may carry an
    # auth token: it is written to the root-owned unit file and is
    # NEVER printed by this script.
    if grep -q '@PROXY_ENV@' "/tmp/${dest}"; then
        PROXY_LINES="$(python3 -c '
import os
keys = ["http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
        "no_proxy", "NO_PROXY", "ALL_PROXY", "all_proxy"]
out = []
for k in keys:
    v = os.environ.get(k)
    if v:
        v = v.replace("\\", "\\\\").replace("\"", "\\\"")
        out.append(f"Environment=\"{k}={v}\"")
print("\n".join(out))
')"
        python3 - "/tmp/${dest}" "$PROXY_LINES" <<'PYEOF'
import sys
path, lines = sys.argv[1], sys.argv[2]
text = open(path).read()
text = text.replace("@PROXY_ENV@\n", (lines + "\n") if lines else "")
open(path, "w").write(text)
PYEOF
        if [ -n "$PROXY_LINES" ]; then
            echo "proxy env baked into ${dest} (values not shown)"
        fi
    fi
    echo "rendered /tmp/${dest} from ${template}"
    sudo -n cp "/tmp/${dest}" "/etc/systemd/system/${dest}"
    echo "installed /etc/systemd/system/${dest}"
}

render "${REPO_ROOT}/deploy/systemd/shortsage-backend.service" "${UNIT_PREFIX}-backend.service"
render "${REPO_ROOT}/deploy/systemd/shortsage-frontend.service" "${UNIT_PREFIX}-frontend.service"
sudo -n systemctl daemon-reload
echo "systemd reloaded"
if [ "$NO_ENABLE" = 0 ]; then
    sudo -n systemctl enable "${UNIT_PREFIX}-backend.service" "${UNIT_PREFIX}-frontend.service"
    echo "units enabled: ${UNIT_PREFIX}-backend, ${UNIT_PREFIX}-frontend"
fi
