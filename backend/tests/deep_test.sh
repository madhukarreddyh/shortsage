#!/usr/bin/env bash
# ShortSage deep test — one full backend suite run.
# Usage: ADMIN_TOKEN=test123 ./deep_test.sh [base_url] [run_id]
# Resets local-dev stores (referrals/devices/tokens/projects are in-memory
# or JSON test stores), mutates plans then REVERTS them, and exits non-zero
# if any assertion fails. Safe to run 10-20x.
set -u
BASE="${1:-http://localhost:8000}"
RUN="${2:-1}"
# Anti-cheat state is file-backed with a 24h window, and this script
# deliberately triggers abuse signals (second-account-on-device,
# self-referral) — with deterministic RUN-only identities the score
# accumulates across runs until the device/email temp-blocks (100 pts)
# and register starts 403ing. So device/referral identities get a
# unique per-invocation tag; RUN stays for the fake-IP octets.
TAG="${RUN}-$(date +%s)"
# Admin auth (D1: cookie-only, no X-Admin-Token header). Log in as the
# test admin and carry the session cookie explicitly — a plain curl
# cookie jar does NOT send Secure cookies over plain HTTP, so the
# cookie value is extracted and sent as a header. The server must be
# bootstrapped with this credential (run_full_regression.sh does it).
# Login may 429 while sibling suites share the Redis login bucket
# (5 logins / 5 min per IP) — retry, honouring the wait the server
# asks for, instead of failing the whole suite on a busy minute.
ADMIN_EMAIL="${ADMIN_EMAIL:-admin@test.com}"
ADMIN_PASSWORD="${ADMIN_PASSWORD:-test-admin-pass}"
ADMIN_COOKIE=""
for _try in 1 2 3 4; do
  _hdr=$(mktemp)
  _body=$(command curl -s -D "$_hdr" -X POST "$BASE/api/admin/login" -H 'Content-Type: application/json' -d "{\"email\":\"$ADMIN_EMAIL\",\"password\":\"$ADMIN_PASSWORD\"}")
  ADMIN_COOKIE=$(HDR="$_hdr" python3 -c "
import os
for line in open(os.environ['HDR']):
    if line.lower().startswith('set-cookie:'):
        v = line.split(':', 1)[1].strip()
        if v.startswith('shortsage-admin='):
            print(v.split(';')[0])
            break
")
  rm -f "$_hdr"
  if [ -n "$ADMIN_COOKIE" ]; then break; fi
  _wait=$(printf '%s' "$_body" | python3 -c "
import json,sys,re
try: d = json.load(sys.stdin).get('detail') or ''
except Exception: d = ''
m = re.search(r'try again in (\d+) seconds', d)
if m: print(min(int(m.group(1)) + 2, 90)); sys.exit()
m = re.search(r'try again in about (\d+) minute', d)
print(min(int(m.group(1)) * 60 + 2, 90) if m else 30)
" 2>/dev/null)
  [ "$_try" -lt 4 ] && sleep "${_wait:-30}"
done
if [ -z "$ADMIN_COOKIE" ]; then echo "admin login failed for $ADMIN_EMAIL — is the server bootstrapped with the test admin?"; exit 1; fi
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
curl -s -X POST "$BASE/api/admin/rate-limits/reset" -H "Cookie: $ADMIN_COOKIE" >/dev/null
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
# Prices are paise now (price_inr is gone): Creator ₹799, Studio Pro
# ₹2,500; Business is contact-only (no list price). Yearly totals are
# floats (7668.0). USD is nulled for INR callers by the strict-currency
# rule — check it on a ?country=US read with a fresh identity (no
# locked country), where INR is nulled instead.
check_contains "plan-starter-0" '"price_monthly_inr_paise":0' "$B"
check_contains "plan-creator-799" '"price_monthly_inr_paise":79900' "$B"
check_contains "plan-pro-2500" '"price_monthly_inr_paise":250000' "$B"
check_contains "plan-ent-contact" '"pricing_mode":"contact"' "$B"
check_contains "yearly-creator-7668" '"yearly_total_inr":7668.0' "$B"
check_contains "yearly-pro-23988" '"yearly_total_inr":23988.0' "$B"
check_contains "yearly-ent-null" '"yearly_total_inr":null' "$B"
BUSD=$(curl -s -H "X-User-Email: usd$TAG@test.com" "$BASE/api/plans?country=US")
check_contains "yearly-usd-creator" '"yearly_total_usd":120.0' "$BUSD"
check_contains "monthly-usd-creator" '"price_monthly_usd_cents":1200' "$BUSD"
# The per-video clip cap is deliberately stripped from the PUBLIC
# /api/plans response (usage_limits.DEPRECATED_PUBLIC_FIELDS — the
# monthly/clips columns are not shown publicly), so verify the stored
# caps against the ADMIN plans endpoint, which returns the full plan.
BADMIN=$(curl -s -H "Cookie: $ADMIN_COOKIE" "$BASE/api/admin/plans")
for spec in "starter|3|720x1280|2|7" "creator|5|1080x1920|10|30" "studio-pro|10|2160x3840|50|90"; do
  s=${spec%%|*}; rest=${spec#*|}; check_contains "plan-$s-caps" "\"max_clips_per_video\":${rest%%|*}" "$BADMIN"
done
check_contains "plan-ent-cap20" '"max_clips_per_video":20' "$BADMIN"
check_contains "plan-ent-storage200" '"storage_gb":200' "$B"
# single plan + unknown
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/plans/creator"); check "plan-single-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/plans/nope"); check "plan-unknown-404" 404 "$S"
# --- clips validate ---
# Phase 6 server-only rule: the cap comes from the CALLER's own plan,
# never the body's plan_slug — so each plan is validated as a user the
# admin put on that plan (assigned + cancelled here, one probe user).
# Admin calls are rate-limited (30/min per IP, X-RateLimit-Limit: 30,
# Retry-After up to 59 s): a burst of plan assigns/cancels can 429.
# A short sleep does NOT clear it — rejected attempts keep the
# window full — so on 429 wait out the whole 60 s window (+margin)
# before retrying once.
admin_retry() {
  local code="" attempt=0
  while [ $attempt -lt 2 ]; do
    code=$("$@")
    [ "$code" != "429" ] && { echo "$code"; return 0; }
    sleep 65; attempt=$((attempt + 1))
  done
  echo "$code"
}
setplan() { admin_retry curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/users/$1/plan" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d "{\"plan_slug\":\"$2\"}"; }
cancelplan() { admin_retry curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/users/$1/cancel" -H "Cookie: $ADMIN_COOKIE"; }
PLANPROBE="planprobe$TAG@test.com"
vc() { curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/clips/validate" -H "X-User-Email: $3" -H 'Content-Type: application/json' -d "{\"plan_slug\":\"$1\",\"requested_clips\":$2}"; }
# test@shortsage.dev must be on the Free plan for the starter-cap
# checks below: an earlier suite in a sequential run may have left
# it on a paid plan (the subscriptions store is shared live state),
# which makes 4 clips legal and the 422 check fail with 200. Cancel
# it back to Free first — always 200, even with no prior
# subscription — and the checks below prove the resulting state.
cancelplan test@shortsage.dev >/dev/null
check "clip-starter-3-ok" 200 "$(vc starter 3 test@shortsage.dev)"; check "clip-starter-4-422" 422 "$(vc starter 4 test@shortsage.dev)"
check "plan-assign-creator-200" 200 "$(setplan "$PLANPROBE" creator)"
check "clip-creator-5-ok" 200 "$(vc creator 5 "$PLANPROBE")"; check "clip-creator-6-422" 422 "$(vc creator 6 "$PLANPROBE")"
check "plan-assign-pro-200" 200 "$(setplan "$PLANPROBE" studio-pro)"
check "clip-pro-10-ok" 200 "$(vc studio-pro 10 "$PLANPROBE")"; check "clip-pro-11-422" 422 "$(vc studio-pro 11 "$PLANPROBE")"
check "plan-assign-ent-200" 200 "$(setplan "$PLANPROBE" enterprise)"
check "clip-ent-20-ok" 200 "$(vc enterprise 20 "$PLANPROBE")"
check "clip-ent-21-422" 422 "$(vc enterprise 21 "$PLANPROBE")"
check "plan-cancel-probe-200" 200 "$(cancelplan "$PLANPROBE")"
check "clip-unknown-422" 422 "$(vc nope 3 test@shortsage.dev)"
check "clip-zero-422" 422 "$(vc creator 0 test@shortsage.dev)"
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
S=$(curl -s -o /dev/null -w '%{http_code}' -H "Cookie: shortsage-admin=wrong" "$BASE/api/admin/plans"); check "admin-plans-bad-token-401" 401 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -H "Cookie: $ADMIN_COOKIE" "$BASE/api/admin/plans"); check "admin-plans-ok-200" 200 "$S"
ap() { curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/plans/$1" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d "$2"; }
check "admin-plan-discount60-422" 422 "$(ap creator '{"yearly_discount_pct":60}')"
check "admin-plan-clips25-422" 422 "$(ap creator '{"max_clips_per_video":25}')"
check "admin-plan-price-neg-422" 422 "$(ap creator '{"price_monthly_inr_paise":-500}')"
check "admin-plan-unknown-404" 404 "$(ap nope '{"price_inr":1}')"
# Admin PATCH fields are the stored ones now (price_monthly_inr_paise);
# the old price_inr name is ignored. Price 349 is refused: the stored
# yearly total (7668) must stay below 12x the monthly price, so the
# probe price is 899 instead.
check "admin-plan-price899-200" 200 "$(ap creator '{"price_monthly_inr_paise":89900}')"
B=$(curl -s "$BASE/api/plans"); check_contains "admin-plan-price899-visible" '"price_monthly_inr_paise":89900' "$B"
check "admin-plan-revert799-200" 200 "$(ap creator '{"price_monthly_inr_paise":79900}')"
B=$(curl -s "$BASE/api/plans"); check_contains "admin-plan-reverted799" '"price_monthly_inr_paise":79900' "$B"
check "admin-plan-discount25-200" 200 "$(ap creator '{"yearly_discount_pct":25}')"
# The stored yearly total wins over the discount, so the total stays
# 7668.0 — the discount itself is what changes.
B=$(curl -s "$BASE/api/plans"); check_contains "admin-plan-discount25-visible" '"yearly_discount_pct":25.0' "$B"
check "admin-plan-discount-restore" 200 "$(ap creator '{"yearly_discount_pct":16.6667}')"
# --- admin SMTP ---
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/admin/smtp"); check "admin-smtp-no-token-401" 401 "$S"
B=$(curl -s -H "Cookie: $ADMIN_COOKIE" "$BASE/api/admin/smtp"); S=$(curl -s -o /dev/null -w '%{http_code}' -H "Cookie: $ADMIN_COOKIE" "$BASE/api/admin/smtp"); check "admin-smtp-ok-200" 200 "$S"; check_not_contains "admin-smtp-no-password" "password" "$B"
# --- devices: second account same device 403, same user 200, unbind ---
DEV_A="dev-test-$TAG-a"; DEV_B="dev-test-$TAG-b"
ALICE="alice$TAG@test.com"; DAVE="dave$TAG@test.com"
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
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/devices/$ALICE/unbind" -H "Cookie: $ADMIN_COOKIE"); check "device-admin-unbind-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/register" -H "X-Forwarded-For: 10.2.$RUN.6" -H "X-Device-Id: $DEV_A" -H 'Content-Type: application/json' -d "{\"name\":\"Dave\",\"email\":\"$DAVE\",\"password\":\"Test!90417\",\"pin\":\"4826\",\"agreed_to_terms\":true}"); check "device-dave-after-unbind-501" 501 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/admin/devices"); check "admin-devices-no-token-401" 401 "$S"
# --- referrals ---
# NOTE: device tests above unbound DEV_A (rebound to Dave). Re-bind Alice to a
# fresh device DEV_C here so the same-device referral check is valid.
DEV_C="dev-test-$TAG-c"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/register" -H "X-Forwarded-For: 10.2.$RUN.7" -H "X-Device-Id: $DEV_C" -H 'Content-Type: application/json' -d "{\"name\":\"Alice\",\"email\":\"$ALICE\",\"password\":\"Test!90417\",\"pin\":\"4826\",\"agreed_to_terms\":true}"); check "ref-alice-rebind-501" 501 "$S"
B=$(curl -s -H "Cookie: $ADMIN_COOKIE" "$BASE/api/admin/referrals"); check_contains "ref-default-max10" '"max_referrals_per_user":10' "$B"; check_contains "ref-default-referrer30" '"referrer_reward_credits":30' "$B"; check_contains "ref-default-referee15" '"referee_reward_credits":15' "$B"
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/admin/referrals"); check "admin-ref-no-token-401" 401 "$S"
B=$(curl -s -H "X-User-Email: $ALICE" "$BASE/api/referrals/me"); CODE=$(printf '%s' "$B" | python3 -c "import json,sys; print(json.load(sys.stdin)['code'])")
check_contains "ref-alice-code" '"code":' "$B"; check_contains "ref-alice-remaining10" '"remaining":10' "$B"
# No identity here on purpose: the curl() wrapper above adds a default
# X-User-Email, so this check must bypass it with `command curl`.
S=$(command curl -s -o /dev/null -w '%{http_code}' "$BASE/api/referrals/me"); check "ref-me-no-email-401" 401 "$S"
# self-referral, bad code, same-device
BOB="bob$TAG@test.com"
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
  S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/referrals/apply" -H "X-User-Email: ref$i$TAG@test.com" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\",\"referee_email\":\"ref$i$TAG@test.com\"}"); check "ref-fill-$i-200" 200 "$S"
done
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/referrals/apply" -H "X-User-Email: ref11$TAG@test.com" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\",\"referee_email\":\"ref11$TAG@test.com\"}"); check "ref-11th-422" 422 "$S"
# disable / enable
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/referrals/disable" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\"}"); check "ref-disable-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/referrals/apply" -H "X-User-Email: new$TAG@test.com" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\",\"referee_email\":\"new$TAG@test.com\"}"); check "ref-disabled-apply-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/referrals/enable" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d "{\"code\":\"$CODE\"}"); check "ref-enable-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/referrals/disable" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d "{\"code\":\"NOPE9999\"}"); check "ref-disable-unknown-404" 404 "$S"
# admin referrals settings patch + restore
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/referrals" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"max_referrals_per_user":5}'); check "ref-admin-patch-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/referrals" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"max_referrals_per_user":10}'); check "ref-admin-restore-200" 200 "$S"
# --- projects / retention ---
PID="proj-$RUN"
B=$(curl -s -X POST "$BASE/api/projects" -H 'Content-Type: application/json' -d "{\"name\":\"Deep test $RUN\",\"plan_slug\":\"creator\"}"); S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/projects" -H 'Content-Type: application/json' -d "{\"name\":\"Deep test $RUN\",\"plan_slug\":\"creator\"}"); check "project-create-201" 201 "$S"
# use the demo project for retention (in-memory, always present) + a fresh one via GET id from create response
# Retention is governed by the OWNER's plan (server-only rule): the
# probe user is put on Creator (options 7/14/30) then Studio Pro
# (30/60/90/Permanent) and cancelled afterwards.
check "plan-assign-ret-creator-200" 200 "$(setplan "$PLANPROBE" creator)"
PID2=$(curl -s -X POST "$BASE/api/projects" -H "X-User-Email: $PLANPROBE" -H 'Content-Type: application/json' -d "{\"name\":\"Ret $RUN\",\"plan_slug\":\"creator\"}" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/projects/$PID2/retention" -H "X-User-Email: $PLANPROBE" -H 'Content-Type: application/json' -d '{"retention_days":14}'); check "retention-14-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/projects/$PID2/retention" -H "X-User-Email: $PLANPROBE" -H 'Content-Type: application/json' -d '{"retention_days":null}'); check "retention-perm-creator-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/projects/$PID2/retention" -H "X-User-Email: $PLANPROBE" -H 'Content-Type: application/json' -d '{"retention_days":99}'); check "retention-99-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/projects/$PID2/retention" -H "X-User-Email: $PLANPROBE" -H 'Content-Type: application/json' -d '{"retention_days":30}'); check "retention-30-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/projects/nope123/retention" -H 'Content-Type: application/json' -d '{"retention_days":14}'); check "retention-unknown-404" 404 "$S"
check "plan-assign-ret-pro-200" 200 "$(setplan "$PLANPROBE" studio-pro)"
PID3=$(curl -s -X POST "$BASE/api/projects" -H "X-User-Email: $PLANPROBE" -H 'Content-Type: application/json' -d '{"name":"Pro $RUN","plan_slug":"studio-pro","retention_days":null,"retention_set":true}' | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])" 2>/dev/null)
if [ -n "$PID3" ]; then B=$(curl -s "$BASE/api/projects/$PID3" -H "X-User-Email: $PLANPROBE"); check_contains "retention-pro-permanent" '"retention_days":null' "$B"; else FAIL=$((FAIL+1)); echo "  FAIL retention-pro-permanent: no project id"; fi
check "plan-cancel-ret-probe-200" 200 "$(cancelplan "$PLANPROBE")"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/projects" -H 'Content-Type: application/json' -d '{"name":"Bad","plan_slug":"nope"}'); check "project-badplan-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X DELETE "$BASE/api/projects/$PID2" -H "X-User-Email: $PLANPROBE"); check "project-delete-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/projects/$PID2" -H "X-User-Email: $PLANPROBE"); check "project-get-after-delete-404" 404 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X DELETE "$BASE/api/projects/$PID2" -H "X-User-Email: $PLANPROBE"); check "project-delete-again-404" 404 "$S"
# --- cleanup: drop the probe user's subscription + notification rows
# (the plan assigns above notify + record the user; best-effort only) ---
python3 - "$PLANPROBE" <<'PYEOF' 2>/dev/null || true
import json, sys
email = sys.argv[1]
base = "/home/hatch/workspace/shortwave/backend/data"
try:
    s = json.load(open(f"{base}/subscriptions.json"))
    s.get("users", {}).pop(email, None)
    json.dump(s, open(f"{base}/subscriptions.json", "w"), indent=2)
    n = json.load(open(f"{base}/notifications.json"))
    n["notifications"] = [r for r in n.get("notifications", []) if r.get("audience") != email]
    json.dump(n, open(f"{base}/notifications.json", "w"), indent=2)
except Exception:
    pass
PYEOF
# --- summary ---
echo "RUN $RUN: PASS=$PASS FAIL=$FAIL"
[ "$FAIL" -eq 0 ]
