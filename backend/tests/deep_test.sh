#!/usr/bin/env bash
# ShortSage deep test — one full backend suite run.
# Usage: ADMIN_TOKEN=test123 ./deep_test.sh [base_url] [run_id]
# Resets local-dev stores (referrals/devices/tokens/projects are in-memory
# or JSON test stores), mutates plans then REVERTS them, and exits non-zero
# if any assertion fails. Safe to run 10-20x.
set -u
BASE="${1:-http://localhost:8000}"
RUN="${2:-1}"
ADMIN="test123"
PASS=0; FAIL=0

# Auth gate: every user endpoint needs sign-in. The suites run against a
# server with Supabase blanked, where X-User-Email is the local-dev
# identity — send a default test identity on every curl call below.
curl() {
  # Only add the default test identity when the caller did not pass one:
  # an explicit X-User-Email (e.g. the device tests' alice/dave) must win,
  # or uploads would all share one identity and trip the per-user limit.
  local has_id=0
  for a in "$@"; do case "$a" in X-User-Email*) has_id=1;; esac; done
  if [ "$has_id" = 1 ]; then command curl "$@"; else command curl -H "X-User-Email: test@shortsage.dev" "$@"; fi
}
# Rate limits are live: clear the in-memory buckets so each run starts clean.
curl -s -X POST "$BASE/api/admin/rate-limits/reset" -H "X-Admin-Token: $ADMIN" >/dev/null
# Emergency hygiene (mirrors test_rate_limits.py): a previous run may have
# left the shared emergency.json locked down — this script's own no-token /
# wrong-token 401s trip the admin-login-burst trigger (10/min) — and the
# burst counters are in-memory per server process, so the caller restarts
# the server per run (fresh counters) and we unlock here (clears the file).
curl -s -X POST "$BASE/api/admin/emergency/unlock" -H "X-Admin-Token: $ADMIN" >/dev/null
log() { echo "[run $RUN] $*"; }

# jq-free JSON field extraction via python3
jget() { python3 -c "import json,sys; d=json.load(sys.stdin); print(d$1)" 2>/dev/null; }

check() { # check <name> <expected_status> <actual_status>
  if [ "$2" = "$3" ]; then PASS=$((PASS+1)); # echo "  PASS $1 ($3)"
  else FAIL=$((FAIL+1)); echo "  FAIL $1: expected $2 got $3"; fi
}
check_contains() { # check_contains <name> <needle> <body>
  if printf '%s' "$3" | grep -qF "$2"; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "  FAIL $1: missing '$2' in: $(printf '%s' "$3" | head -c 300)"; fi
}
check_not_contains() {
  if printf '%s' "$3" | grep -qF "$2"; then FAIL=$((FAIL+1)); echo "  FAIL $1: should NOT contain '$2'"; else PASS=$((PASS+1)); fi
}
# reset test stores (fresh referrals/devices/tokens each run; plans reverted at end)
rm -f ~/workspace/shortwave/backend/data/referrals.json ~/workspace/shortwave/backend/data/devices.json ~/workspace/shortwave/backend/data/device_audit.log ~/workspace/shortwave/backend/data/verification_tokens.json
# projects are in-memory: restart of the server per run is expected by the caller.
# --- health / version ---
B=$(curl -s "$BASE/api/health"); S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/health"); check "health-200" 200 "$S"; check_contains "health-app" "ShortSage" "$B"; check_contains "health-auth-false" '"auth_configured":false' "$B"
B=$(curl -s "$BASE/api/version"); S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/version"); check "version-200" 200 "$S"; check_contains "version-app" "ShortSage" "$B"
# --- plans: all 4, prices, yearly, caps, quality, storage, retention ---
B=$(curl -s "$BASE/api/plans")
for slug in starter creator studio-pro enterprise; do check_contains "plans-has-$slug" "\"slug\":\"$slug\"" "$B"; done
check_contains "plan-starter-0" '"price_inr":0' "$B"
check_contains "plan-creator-299" '"price_inr":299' "$B"
check_contains "plan-pro-799" '"price_inr":799' "$B"
check_contains "plan-ent-2499" '"price_inr":2499' "$B"
check_contains "yearly-creator-2870" '"yearly_total_inr":2870' "$B"
check_contains "yearly-pro-7670" '"yearly_total_inr":7670' "$B"
check_contains "yearly-ent-23990" '"yearly_total_inr":23990' "$B"
check_contains "yearly-usd-creator" '"yearly_total_usd":47.9' "$B"
for spec in "starter|3|720x1280|2|7" "creator|5|1080x1920|20|30" "studio-pro|10|2160x3840|100|90"; do
  s=${spec%%|*}; rest=${spec#*|}; check_contains "plan-$s-caps" "\"clips_per_video\":${rest%%|*}" "$B"
done
check_contains "plan-ent-cap20" '"clips_per_video":20' "$B"
check_contains "plan-ent-storage500" '"storage_gb":500' "$B"
# single plan + unknown
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/plans/creator"); check "plan-single-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/plans/nope"); check "plan-unknown-404" 404 "$S"
# --- clips validate ---
vc() { curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/clips/validate" -H 'Content-Type: application/json' -d "{\"plan_slug\":\"$1\",\"requested_clips\":$2}"; }
check "clip-starter-3-ok" 200 "$(vc starter 3)"; check "clip-starter-4-422" 422 "$(vc starter 4)"
check "clip-creator-5-ok" 200 "$(vc creator 5)"; check "clip-creator-6-422" 422 "$(vc creator 6)"
check "clip-pro-10-ok" 200 "$(vc studio-pro 10)"; check "clip-pro-11-422" 422 "$(vc studio-pro 11)"
check "clip-ent-20-ok" 200 "$(vc enterprise 20)"
check "clip-ent-21-422" 422 "$(vc enterprise 21)"
check "clip-unknown-422" 422 "$(vc nope 3)"
check "clip-zero-422" 422 "$(vc creator 0)"
# --- auth stubs ---
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/user/me"); check "me-no-token-401" 401 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -H 'Authorization: Bearer x' "$BASE/api/user/me"); check "me-bearer-501" 501 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/register" -H "X-Forwarded-For: 10.2.$RUN.1" -H 'Content-Type: application/json' -d '{"name":"Test User","email":"t@test.com","password":"Test!90417","pin":"4826","agreed_to_terms":true}'); check "register-valid-501" 501 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/register" -H "X-Forwarded-For: 10.2.$RUN.2" -H 'Content-Type: application/json' -d '{"name":"T","email":"bad","password":"x"}'); check "register-bad-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/login" -H "X-Forwarded-For: 10.2.$RUN.8" -H 'Content-Type: application/json' -d '{"email":"t@test.com","password":"Test1234!"}'); check "login-501" 501 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/google" -H "X-Forwarded-For: 10.2.$RUN.9" -H 'Content-Type: application/json' -d '{"id_token":"x"}'); check "google-501" 501 "$S"
# --- SMTP / verify ---
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/send-verification" -H 'Content-Type: application/json' -d '{"email":"verify@test.com"}')
# 501 with no SMTP configured, honest 502 when SMTP is configured but the
# send fails (this VM blocks SMTP login) — either way the endpoint does NOT
# fake a success. (Stale-501 fix 2026-11-21, same as test_rate_limits.py.)
if [ "$S" = "501" ] || [ "$S" = "502" ]; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "  FAIL send-verif-no-smtp-501/502: got $S"; fi
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/auth/verify-email?token=badtoken123"); check "verify-bad-400" 400 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/auth/verify-email"); check "verify-missing-400" 400 "$S"
# --- admin plans ---
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/admin/plans"); check "admin-plans-no-token-401" 401 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -H "X-Admin-Token: wrong" "$BASE/api/admin/plans"); check "admin-plans-bad-token-401" 401 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -H "X-Admin-Token: $ADMIN" "$BASE/api/admin/plans"); check "admin-plans-ok-200" 200 "$S"
ap() { curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/plans/$1" -H "X-Admin-Token: $ADMIN" -H 'Content-Type: application/json' -d "$2"; }
check "admin-plan-discount60-422" 422 "$(ap creator '{"yearly_discount_pct":60}')"
check "admin-plan-clips25-422" 422 "$(ap creator '{"clips_per_video":25}')"
check "admin-plan-price-neg-422" 422 "$(ap creator '{"price_inr":-5}')"
check "admin-plan-unknown-404" 404 "$(ap nope '{"price_inr":1}')"
check "admin-plan-price349-200" 200 "$(ap creator '{"price_inr":349}')"
B=$(curl -s "$BASE/api/plans"); check_contains "admin-plan-price349-visible" '"price_inr":349' "$B"
check "admin-plan-revert299-200" 200 "$(ap creator '{"price_inr":299}')"
B=$(curl -s "$BASE/api/plans"); check_contains "admin-plan-reverted299" '"price_inr":299' "$B"
check "admin-plan-discount25-200" 200 "$(ap creator '{"yearly_discount_pct":25}')"
B=$(curl -s "$BASE/api/plans"); check_contains "admin-plan-yearly2691" '"yearly_total_inr":2691' "$B"
check "admin-plan-discount20-restore" 200 "$(ap creator '{"yearly_discount_pct":20}')"
# --- admin SMTP ---
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/admin/smtp"); check "admin-smtp-no-token-401" 401 "$S"
B=$(curl -s -H "X-Admin-Token: $ADMIN" "$BASE/api/admin/smtp"); S=$(curl -s -o /dev/null -w '%{http_code}' -H "X-Admin-Token: $ADMIN" "$BASE/api/admin/smtp"); check "admin-smtp-ok-200" 200 "$S"; check_not_contains "admin-smtp-no-password" "password" "$B"
# --- devices: second account same device 403, same user 200, unbind ---
DEV_A="dev-test-$RUN-a"; DEV_B="dev-test-$RUN-b"
ALICE="alice$RUN@test.com"; DAVE="dave$RUN@test.com"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/register" -H "X-Forwarded-For: 10.2.$RUN.3" -H "X-Device-Id: $DEV_A" -H 'Content-Type: application/json' -d "{\"name\":\"Alice\",\"email\":\"$ALICE\",\"password\":\"Test!90417\",\"pin\":\"4826\",\"agreed_to_terms\":true}"); check "device-alice-register-501" 501 "$S"
# verify Alice so her device binding becomes verified (token read from server-side file)
curl -s -X POST "$BASE/api/auth/send-verification" -H "X-Forwarded-For: 10.2.$RUN.10" -H 'Content-Type: application/json' -d "{\"email\":\"$ALICE\"}" >/dev/null
TOK=$(python3 -c "import json; d=json.load(open('/home/hatch/workspace/shortwave/backend/data/verification_tokens.json')); print([k for k,v in d.items() if v['email']=='$ALICE'][0])" 2>/dev/null)
if [ -n "$TOK" ]; then B=$(curl -s "$BASE/api/auth/verify-email?token=$TOK"); check_contains "device-alice-verify" "Email verified" "$B"; else FAIL=$((FAIL+1)); echo "  FAIL device-alice-verify: no token found"; fi
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/register" -H "X-Forwarded-For: 10.2.$RUN.4" -H "X-Device-Id: $DEV_A" -H 'Content-Type: application/json' -d "{\"name\":\"Dave\",\"email\":\"$DAVE\",\"password\":\"Test!90417\",\"pin\":\"4826\"}"); check "device-dave-same-403" 403 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/register" -H "X-Forwarded-For: 10.2.$RUN.5" -H "X-Device-Id: $DEV_A" -H 'Content-Type: application/json' -d "{\"name\":\"Alice\",\"email\":\"$ALICE\",\"password\":\"Test!90417\",\"pin\":\"4826\",\"agreed_to_terms\":true}"); check "device-alice-again-501" 501 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/devices/check" -H "X-Device-Id: $DEV_A" -H 'Content-Type: application/json' -d "{\"email\":\"$DAVE\"}"); check "device-check-dave-403" 403 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/devices/check" -H "X-Device-Id: $DEV_A" -H 'Content-Type: application/json' -d "{\"email\":\"$ALICE\"}"); check "device-check-alice-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/devices/request-unbind" -H "X-User-Email: $DAVE" -H 'Content-Type: application/json' -d "{\"device_id\":\"$DEV_A\"}"); check "device-unbind-wrong-user-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/devices/request-unbind" -H "X-User-Email: $ALICE" -H 'Content-Type: application/json' -d "{\"device_id\":\"$DEV_A\",\"reason\":\"new phone\"}"); check "device-unbind-request-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/devices/$ALICE/unbind" -H "X-Admin-Token: $ADMIN"); check "device-admin-unbind-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/register" -H "X-Forwarded-For: 10.2.$RUN.6" -H "X-Device-Id: $DEV_A" -H 'Content-Type: application/json' -d "{\"name\":\"Dave\",\"email\":\"$DAVE\",\"password\":\"Test!90417\",\"pin\":\"4826\",\"agreed_to_terms\":true}"); check "device-dave-after-unbind-501" 501 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/admin/devices"); check "admin-devices-no-token-401" 401 "$S"
# --- referrals ---
# NOTE: device tests above unbound DEV_A (rebound to Dave). Re-bind Alice to a
# fresh device DEV_C here so the same-device referral check is valid.
DEV_C="dev-test-$RUN-c"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/register" -H "X-Forwarded-For: 10.2.$RUN.7" -H "X-Device-Id: $DEV_C" -H 'Content-Type: application/json' -d "{\"name\":\"Alice\",\"email\":\"$ALICE\",\"password\":\"Test!90417\",\"pin\":\"4826\",\"agreed_to_terms\":true}"); check "ref-alice-rebind-501" 501 "$S"
B=$(curl -s -H "X-Admin-Token: $ADMIN" "$BASE/api/admin/referrals"); check_contains "ref-default-max10" '"max_referrals_per_user":10' "$B"; check_contains "ref-default-referrer30" '"referrer_reward_credits":30' "$B"; check_contains "ref-default-referee15" '"referee_reward_credits":15' "$B"
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/admin/referrals"); check "admin-ref-no-token-401" 401 "$S"
B=$(curl -s -H "X-User-Email: $ALICE" "$BASE/api/referrals/me"); CODE=$(printf '%s' "$B" | python3 -c "import json,sys; print(json.load(sys.stdin)['code'])")
check_contains "ref-alice-code" '"code":' "$B"; check_contains "ref-alice-remaining10" '"remaining":10' "$B"
# No identity here on purpose: the curl() wrapper above adds a default
# X-User-Email, so this check must bypass it with `command curl`.
S=$(command curl -s -o /dev/null -w '%{http_code}' "$BASE/api/referrals/me"); check "ref-me-no-email-401" 401 "$S"
# self-referral, bad code, same-device
BOB="bob$RUN@test.com"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/referrals/apply" -H "X-User-Email: $ALICE" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\",\"referee_email\":\"$ALICE\"}"); check "ref-self-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/referrals/apply" -H "X-User-Email: $BOB" -H 'Content-Type: application/json' -d "{\"code\":\"NOPE1234\",\"referee_email\":\"$BOB\"}"); check "ref-badcode-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/referrals/apply" -H "X-User-Email: $BOB" -H "X-Device-Id: $DEV_C" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\",\"referee_email\":\"$BOB\",\"device_id\":\"$DEV_C\"}"); check "ref-samedevice-422" 422 "$S"
# Bob applies cleanly (different device), then verify -> rewards
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/referrals/apply" -H "X-User-Email: $BOB" -H "X-Device-Id: $DEV_B" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\",\"referee_email\":\"$BOB\",\"device_id\":\"$DEV_B\"}"); check "ref-bob-apply-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/referrals/apply" -H "X-User-Email: $BOB" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\",\"referee_email\":\"$BOB\"}"); check "ref-bob-duplicate-422" 422 "$S"
curl -s -X POST "$BASE/api/auth/send-verification" -H 'Content-Type: application/json' -d "{\"email\":\"$BOB\"}" >/dev/null
TOKB=$(python3 -c "import json; d=json.load(open('/home/hatch/workspace/shortwave/backend/data/verification_tokens.json')); print([k for k,v in d.items() if v['email']=='$BOB' and not v.get('used')][0])" 2>/dev/null)
B=$(curl -s "$BASE/api/auth/verify-email?token=$TOKB"); check_contains "ref-bob-verify-reward" "Referral reward credited" "$B"
B=$(curl -s -H "X-User-Email: $ALICE" "$BASE/api/referrals/me"); check_contains "ref-alice-earned30" '"earned_credits":30' "$B"; check_contains "ref-alice-count1" '"count":1' "$B"
B=$(curl -s -H "X-User-Email: $BOB" "$BASE/api/referrals/me"); check_contains "ref-bob-earned15" '"earned_credits":15' "$B"
# fill to 10, 11th fails
for i in 2 3 4 5 6 7 8 9 10; do
  S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/referrals/apply" -H "X-User-Email: ref$i$RUN@test.com" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\",\"referee_email\":\"ref$i$RUN@test.com\"}"); check "ref-fill-$i-200" 200 "$S"
done
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/referrals/apply" -H "X-User-Email: ref11$RUN@test.com" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\",\"referee_email\":\"ref11$RUN@test.com\"}"); check "ref-11th-422" 422 "$S"
# disable / enable
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/referrals/disable" -H "X-Admin-Token: $ADMIN" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\"}"); check "ref-disable-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/referrals/apply" -H "X-User-Email: new$RUN@test.com" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\",\"referee_email\":\"new$RUN@test.com\"}"); check "ref-disabled-apply-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/referrals/enable" -H "X-Admin-Token: $ADMIN" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\"}"); check "ref-enable-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/referrals/disable" -H "X-Admin-Token: $ADMIN" -H 'Content-Type: application/json' -d "{\"code\":\"NOPE9999\"}"); check "ref-disable-unknown-404" 404 "$S"
# admin referrals settings patch + restore
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/referrals" -H "X-Admin-Token: $ADMIN" -H 'Content-Type: application/json' -d '{"max_referrals_per_user":5}'); check "ref-admin-patch-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/referrals" -H "X-Admin-Token: $ADMIN" -H 'Content-Type: application/json' -d '{"max_referrals_per_user":10}'); check "ref-admin-restore-200" 200 "$S"
# --- projects / retention ---
PID="proj-$RUN"
B=$(curl -s -X POST "$BASE/api/projects" -H 'Content-Type: application/json' -d "{\"name\":\"Deep test $RUN\",\"plan_slug\":\"creator\"}"); S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/projects" -H 'Content-Type: application/json' -d "{\"name\":\"Deep test $RUN\",\"plan_slug\":\"creator\"}"); check "project-create-201" 201 "$S"
# use the demo project for retention (in-memory, always present) + a fresh one via GET id from create response
PID2=$(curl -s -X POST "$BASE/api/projects" -H 'Content-Type: application/json' -d "{\"name\":\"Ret $RUN\",\"plan_slug\":\"creator\"}" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/projects/$PID2/retention" -H 'Content-Type: application/json' -d '{"retention_days":14}'); check "retention-14-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/projects/$PID2/retention" -H 'Content-Type: application/json' -d '{"retention_days":null}'); check "retention-perm-creator-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/projects/$PID2/retention" -H 'Content-Type: application/json' -d '{"retention_days":99}'); check "retention-99-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/projects/$PID2/retention" -H 'Content-Type: application/json' -d '{"retention_days":30}'); check "retention-30-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/projects/nope123/retention" -H 'Content-Type: application/json' -d '{"retention_days":14}'); check "retention-unknown-404" 404 "$S"
PID3=$(curl -s -X POST "$BASE/api/projects" -H 'Content-Type: application/json' -d '{"name":"Pro $RUN","plan_slug":"studio-pro","retention_days":null,"retention_set":true}' | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])" 2>/dev/null)
if [ -n "$PID3" ]; then B=$(curl -s "$BASE/api/projects/$PID3"); check_contains "retention-pro-permanent" '"retention_days":null' "$B"; else FAIL=$((FAIL+1)); echo "  FAIL retention-pro-permanent: no project id"; fi
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/projects" -H 'Content-Type: application/json' -d '{"name":"Bad","plan_slug":"nope"}'); check "project-badplan-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X DELETE "$BASE/api/projects/$PID2"); check "project-delete-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/projects/$PID2"); check "project-get-after-delete-404" 404 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X DELETE "$BASE/api/projects/$PID2"); check "project-delete-again-404" 404 "$S"
# --- summary ---
echo "RUN $RUN: PASS=$PASS FAIL=$FAIL"
[ "$FAIL" -eq 0 ]
