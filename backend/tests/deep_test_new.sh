#!/usr/bin/env bash
# ShortSage deep test — NEW systems (captions languages, watermark, country).
# One run; loop it 10x from the caller. Reverts every mutation it makes.
set -u
BASE="${1:-http://localhost:8000}"
RUN="${2:-1}"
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
# Fresh country store per run (country is once-only per email, so a stale
# store from a previous run would make the first set correctly 403).
rm -f ~/workspace/shortwave/backend/data/user_countries.json ~/workspace/shortwave/backend/data/country_audit.log
rm -f ~/workspace/shortwave/backend/data/password_reset_codes.json ~/workspace/shortwave/backend/data/recovery_pins.json
check() { if [ "$2" = "$3" ]; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "  FAIL $1: expected $2 got $3"; fi; }
cc() { if printf '%s' "$3" | grep -qF "$2"; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "  FAIL $1: missing '$2' in: $(printf '%s' "$3" | head -c 200)"; fi; }
# --- captions languages ---
B=$(curl -s "$BASE/api/captions/languages"); S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/captions/languages"); check "cap-public-200" 200 "$S"
for c in en hi te ta kn mr gu bn pa ur es fr de pt ar ja ko zh ru id tr vi th ml or as; do cc "cap-has-$c" "\"code\":\"$c\"" "$B"; done
cc "cap-te-font" "Noto Sans Telugu" "$B"
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/admin/captions/languages"); check "cap-admin-no-token-401" 401 "$S"
B=$(curl -s -H "Cookie: $ADMIN_COOKIE" "$BASE/api/admin/captions/languages"); S=$(curl -s -o /dev/null -w '%{http_code}' -H "Cookie: $ADMIN_COOKIE" "$BASE/api/admin/captions/languages"); check "cap-admin-200" 200 "$S"
# add Nepali (ne), duplicate -> 4xx, disable -> public hides it, enable -> back, delete -> gone
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/captions/languages" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"code":"ne","name":"Nepali","native_name":"नेपाली","direction":"ltr","font_family":"Noto Sans Devanagari","font_file":"NotoSansDevanagari-Regular.ttf"}'); check "cap-add-ne-201" 201 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/captions/languages" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"code":"ne","name":"Nepali","native_name":"नेपाली","direction":"ltr","font_family":"Noto Sans Devanagari","font_file":"NotoSansDevanagari-Regular.ttf"}'); check "cap-add-ne-dup-422" 422 "$S"
B=$(curl -s "$BASE/api/captions/languages"); cc "cap-ne-visible" '"code":"ne"' "$B"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/captions/languages/ne" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"is_active":false}'); check "cap-ne-disable-200" 200 "$S"
B=$(curl -s "$BASE/api/captions/languages"); if printf '%s' "$B" | grep -q '"code":"ne"'; then FAIL=$((FAIL+1)); echo "  FAIL cap-ne-hidden: disabled language still public"; else PASS=$((PASS+1)); fi
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/captions/languages/ne" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"is_active":true}'); check "cap-ne-enable-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/captions/languages/nope" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"is_active":false}'); check "cap-patch-unknown-404" 404 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X DELETE "$BASE/api/admin/captions/languages/ne" -H "Cookie: $ADMIN_COOKIE"); check "cap-ne-delete-200" 200 "$S"
B=$(curl -s "$BASE/api/captions/languages"); if printf '%s' "$B" | grep -q '"code":"ne"'; then FAIL=$((FAIL+1)); echo "  FAIL cap-ne-deleted: still present"; else PASS=$((PASS+1)); fi
# invalid code / bad direction
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/captions/languages" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"code":"TOOLONGCODE","name":"X","native_name":"X","direction":"ltr","font_family":"Noto Sans","font_file":"NotoSans-Regular.ttf"}'); check "cap-bad-code-422" 422 "$S"
# clip caption tracks
CLIP="clip-test-$RUN"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/clips/$CLIP/captions" -H 'Content-Type: application/json' -d '{"language":"te","text":"నమస్తే ప్రపంచం"}'); check "cap-track-save-201" 201 "$S"
B=$(curl -s "$BASE/api/clips/$CLIP/captions"); cc "cap-track-list-te" '"language":"te"' "$B"; cc "cap-track-telugu-text" "నమస్తే" "$B"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/clips/$CLIP/captions" -H 'Content-Type: application/json' -d '{"language":"xx","text":"hi"}'); check "cap-track-bad-lang-422" 422 "$S"
# --- watermark ---
B=$(curl -s "$BASE/api/watermark/settings?plan_slug=starter"); cc "wm-starter-on" '"watermark_on":true' "$B"; cc "wm-text-bottom-right" '"text_position":"bottom-right"' "$B"; cc "wm-logo-opposite" '"logo_position":"top-left"' "$B"
B=$(curl -s "$BASE/api/watermark/settings?plan_slug=creator"); cc "wm-creator-off" '"watermark_on":false' "$B"
B=$(curl -s "$BASE/api/watermark/settings?plan_slug=studio-pro"); cc "wm-pro-off" '"watermark_on":false' "$B"
B=$(curl -s "$BASE/api/watermark/settings?plan_slug=enterprise"); cc "wm-ent-off" '"watermark_on":false' "$B"
B=$(curl -s "$BASE/api/watermark/settings"); cc "wm-default-on" '"watermark_on":true' "$B"
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/admin/watermark"); check "wm-admin-no-token-401" 401 "$S"
B=$(curl -s -H "Cookie: $ADMIN_COOKIE" "$BASE/api/admin/watermark"); S=$(curl -s -o /dev/null -w '%{http_code}' -H "Cookie: $ADMIN_COOKIE" "$BASE/api/admin/watermark"); check "wm-admin-200" 200 "$S"; cc "wm-admin-text" '"text":"ShortSage"' "$B"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/watermark" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"opacity":0.7,"text":"TESTWM"}'); check "wm-patch-200" 200 "$S"
B=$(curl -s "$BASE/api/watermark/settings?plan_slug=starter"); cc "wm-patch-visible" '"text":"TESTWM"' "$B"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/watermark" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"opacity":0.5,"text":"ShortSage"}'); check "wm-revert-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/watermark" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"opacity":1.5}'); check "wm-opacity-over-422" 422 "$S"
# --- country ---
# geo returns country+source only by design; currency is computed by
# currency_for_country() (user-country endpoints + frontend).
B=$(curl -s -H "CF-IPCountry: IN" "$BASE/api/geo/country"); cc "geo-in-country" '"country":"IN"' "$B"; cc "geo-in-source" '"source":"cloudflare-ip"' "$B"
B=$(curl -s -H "CF-IPCountry: US" "$BASE/api/geo/country"); cc "geo-us-country" '"country":"US"' "$B"
B=$(curl -s "$BASE/api/geo/country"); S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/geo/country"); check "geo-no-header-200" 200 "$S"
U="country$RUN@test.com"
# No identity here on purpose: the curl() wrapper above adds a default
# X-User-Email, so this check must bypass it with `command curl`.
S=$(command curl -s -o /dev/null -w '%{http_code}' "$BASE/api/user/country"); check "country-me-no-email-401" 401 "$S"
# Single POST only: this endpoint is once-only, a second POST is a 403 by design.
TMPB=$(mktemp); S=$(curl -s -o "$TMPB" -w '%{http_code}' -X POST "$BASE/api/user/country" -H "X-User-Email: $U" -H 'Content-Type: application/json' -d '{"country":"IN"}'); B=$(cat "$TMPB"); rm -f "$TMPB"; check "country-set-once-201" 201 "$S"; cc "country-set-inr" '"currency":"INR"' "$B"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/user/country" -H "X-User-Email: $U" -H 'Content-Type: application/json' -d '{"country":"US"}'); check "country-second-set-403" 403 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/user/country" -H "X-User-Email: $U" -H 'Content-Type: application/json' -d '{"country":"US"}'); check "country-user-patch-403" 403 "$S"
B=$(curl -s -H "X-User-Email: $U" "$BASE/api/user/country"); cc "country-still-in" '"country":"IN"' "$B"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/users/$U/country" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"country":"US"}'); check "country-admin-change-200" 200 "$S"
B=$(curl -s -H "X-User-Email: $U" "$BASE/api/user/country"); cc "country-admin-changed-us" '"country":"US"' "$B"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/users/$U/country" -H 'Content-Type: application/json' -d '{"country":"IN"}'); check "country-admin-no-token-401" 401 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/user/country" -H "X-User-Email: bad$RUN@test.com" -H 'Content-Type: application/json' -d '{"country":"XX"}'); check "country-bad-code-422" 422 "$S"

# ---- password policy: 8+, capital, small, number, special; exact rule ----
B=$(curl -s -X POST "$BASE/api/auth/password-strength" -H 'Content-Type: application/json' -d '{"password":"abc"}'); cc "pw-strength-weak" '"label":"weak"' "$B"
B=$(curl -s -X POST "$BASE/api/auth/password-strength" -H 'Content-Type: application/json' -d '{"password":"Str0ng!Pass"}'); cc "pw-strength-strong" '"label":"strong"' "$B"
# register with a weak password per missing rule -> 422 naming that rule
# (fresh device id each case so the device check never interferes)
reg_pw() { curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/register" -H "X-Device-Id: pwdev-$RUN-$1" -H "X-Forwarded-For: 10.3.$RUN.$RANDOM" -H 'Content-Type: application/json' -d "{\"name\":\"Pw Test\",\"email\":\"pw$RUN-$1@test.com\",\"password\":\"$2\",\"pin\":\"4826\",\"agreed_to_terms\":true}"; }
reg_pw_body() { curl -s -X POST "$BASE/api/auth/register" -H "X-Device-Id: pwdev-$RUN-$1" -H "X-Forwarded-For: 10.3.$RUN.$RANDOM" -H 'Content-Type: application/json' -d "{\"name\":\"Pw Test\",\"email\":\"pw$RUN-$1@test.com\",\"password\":\"$2\",\"pin\":\"4826\",\"agreed_to_terms\":true}"; }
S=$(reg_pw short 'short'); check "pw-reg-short-422" 422 "$S"
B=$(reg_pw_body short 'short'); cc "pw-reg-short-rule" 'At least 8 characters' "$B"
S=$(reg_pw nocap 'alllowercase1!'); check "pw-reg-nocap-422" 422 "$S"
B=$(reg_pw_body nocap 'alllowercase1!'); cc "pw-reg-nocap-rule" 'capital letter' "$B"
S=$(reg_pw nosmall 'ALLUPPERCASE1!'); check "pw-reg-nosmall-422" 422 "$S"
B=$(reg_pw_body nosmall 'ALLUPPERCASE1!'); cc "pw-reg-nosmall-rule" 'small letter' "$B"
S=$(reg_pw nonum 'NoNumberHere!'); check "pw-reg-nonum-422" 422 "$S"
B=$(reg_pw_body nonum 'NoNumberHere!'); cc "pw-reg-nonum-rule" 'number' "$B"
S=$(reg_pw nospec 'NoSpecial123'); check "pw-reg-nospec-422" 422 "$S"
B=$(reg_pw_body nospec 'NoSpecial123'); cc "pw-reg-nospec-rule" 'special character' "$B"
S=$(reg_pw common 'Password1'); check "pw-reg-common-422" 422 "$S"
B=$(reg_pw_body common 'Password1'); cc "pw-reg-common-rule" 'common password' "$B"
S=$(reg_pw strong 'Str0ng!Pass'); check "pw-reg-strong-501" 501 "$S"
# change-password: weak new password -> 422; strong new -> 501 (old-password
# check needs Supabase, so a strong change is honestly 501 for now)
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/user/change-password" -H 'Content-Type: application/json' -d '{"email":"pwchange@test.com","old_password":"Old1!pass","new_password":"weak"}'); check "pw-change-weak-422" 422 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/user/change-password" -H 'Content-Type: application/json' -d '{"email":"pwchange@test.com","old_password":"Old1!pass","new_password":"Str0ng!Pass2"}'); check "pw-change-strong-501" 501 "$S"
# sequential rule: 3+ runs fail (user rule), random-looking numbers pass
S=$(reg_pw seq123 'Reddy@123456'); check "pw-reg-seq-422" 422 "$S"
B=$(reg_pw_body seq123 'Reddy@123456'); cc "pw-reg-seq-rule" 'sequential' "$B"
S=$(reg_pw seqrand 'Reddy@31165743689'); check "pw-reg-seqrand-501" 501 "$S"

# ---- forgot password: 6-digit code, 10 min, single-use, 5 attempts ----
# PIN is ON by default, so forgot-password answers 200 with methods
# ["pin"] for ANY email (never reveals whether the email exists) — the
# PIN fallback must never be blocked by a broken SMTP. But PIN is
# shared mutable state (another suite can leave it off), so make sure
# it is ON before asserting the PIN method.
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/auth-methods" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"pin_enabled":true}'); check "forgot-pin-ensure-on-200" 200 "$S"
B=$(curl -s -X POST "$BASE/api/auth/forgot-password" -H "X-Forwarded-For: 10.4.$RUN.1" -H 'Content-Type: application/json' -d "{\"email\":\"forgot-known-$RUN@test.com\"}")
if printf '%s' "$B" | grep -q '"methods":\["pin"\]'; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "  FAIL forgot-pin-method: got $B"; fi
B=$(curl -s -X POST "$BASE/api/auth/forgot-password" -H "X-Forwarded-For: 10.4.$RUN.2" -H 'Content-Type: application/json' -d "{\"email\":\"forgot-unknown-xyz-$RUN@test.com\"}")
if printf '%s' "$B" | grep -q '"methods":\["pin"\]'; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "  FAIL forgot-unknown-same-pin: got $B"; fi
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/auth-methods" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"pin_enabled":false}'); check "forgot-pin-off-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/forgot-password" -H "X-Forwarded-For: 10.4.$RUN.3" -H 'Content-Type: application/json' -d "{\"email\":\"forgot-known-$RUN@test.com\"}")
# 501 with no SMTP configured, honest 502 when SMTP is configured but the
# send fails (this VM blocks SMTP login) — either way it never reveals
# whether the email exists and never fakes a success. (Stale-501 fix
# 2026-11-21, same as test_rate_limits.py.)
if [ "$S" = "501" ] || [ "$S" = "502" ]; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "  FAIL forgot-no-smtp-501/502: got $S"; fi
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/auth-methods" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"pin_enabled":true}'); check "forgot-pin-back-on-200" 200 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/verify-reset-code" -H "X-Forwarded-For: 10.4.$RUN.3" -H 'Content-Type: application/json' -d '{"email":"forgot-known@test.com","code":"123456"}'); check "verify-reset-nocode-400" 400 "$S"
S=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/reset-password" -H "X-Forwarded-For: 10.4.$RUN.4" -H 'Content-Type: application/json' -d '{"email":"forgot-known@test.com","code":"123456","new_password":"Str0ng!Pass9"}'); check "reset-nocode-400" 400 "$S"
# white-box unit test for the real code flow (verify countdown, expiry,
# single-use, weak-password refusal) — runs once per suite run
if ~/workspace/shortwave/backend/.venv/bin/python ~/workspace/shortwave/backend/tests/test_password_reset_unit.py >/tmp/pwreset-unit-$RUN.log 2>&1; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "  FAIL pwreset-unit (see /tmp/pwreset-unit-$RUN.log)"; fi

# ---- rate limits: admin-configurable, 429 + Retry-After ----
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/admin/rate-limits"); check "rl-get-no-token-401" 401 "$S"
B=$(curl -s -H "Cookie: $ADMIN_COOKIE" "$BASE/api/admin/rate-limits"); S=$(curl -s -o /dev/null -w '%{http_code}' -H "Cookie: $ADMIN_COOKIE" "$BASE/api/admin/rate-limits"); check "rl-get-200" 200 "$S"
cc "rl-login-5" '"limit":5' "$B"; cc "rl-general-starter-60" '"starter":60' "$B"; cc "rl-general-enterprise-1000" '"enterprise":1000' "$B"
S=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/rate-limits" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"rules":{"nope":{"limit":1}}}'); check "rl-patch-unknown-422" 422 "$S"
B=$(curl -s -X PATCH "$BASE/api/admin/rate-limits" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"rules":{"login":{"limit":6}}}'); cc "rl-patch-login-6" '"limit":6' "$B"
curl -s -X PATCH "$BASE/api/admin/rate-limits" -H "Cookie: $ADMIN_COOKIE" -H 'Content-Type: application/json' -d '{"rules":{"login":{"limit":5}}}' >/dev/null
# password-strength burst: 30/min per IP -> 31st is 429 with Retry-After
RL_IP="10.9.$RUN.1"; N429=0; HAS_RA=0
for i in $(seq 1 31); do
  H=$(curl -s -D - -o /dev/null -X POST "$BASE/api/auth/password-strength" -H "X-Forwarded-For: $RL_IP" -H 'Content-Type: application/json' -d '{"password":"Str0ng!Pass"}')
  S=$(echo "$H" | grep -i '^HTTP' | tail -1 | awk '{print $2}'); [ "$S" = "429" ] && N429=$((N429+1)) && echo "$H" | grep -qi 'retry-after' && HAS_RA=1
done
check "rl-strength-burst-1x429" 1 "$N429"; check "rl-strength-retry-after" 1 "$HAS_RA"
# login burst: 5 per 5 min + lock -> 6th is 429
RL_IP="10.9.$RUN.2"; LAST=""
for i in $(seq 1 6); do LAST=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/login" -H "X-Forwarded-For: $RL_IP" -H 'Content-Type: application/json' -d "{\"email\":\"rl-login$RUN@test.com\",\"password\":\"Test!90417\"}"); done
check "rl-login-6th-429" 429 "$LAST"
# register burst: 3 per 10 min per IP -> 4th is 429
RL_IP="10.9.$RUN.3"; LAST=""
for i in 1 2 3 4; do LAST=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/register" -H "X-Device-Id: rldev-$RUN-$i" -H "X-Forwarded-For: $RL_IP" -H 'Content-Type: application/json' -d "{\"name\":\"Rl\",\"email\":\"rl-reg$RUN-$i@test.com\",\"password\":\"Str0ng!Pass$i\",\"agreed_to_terms\":true}"); done
check "rl-register-4th-429" 429 "$LAST"
# general per-plan: Starter 60/min -> 61st 429; Enterprise 1000/min -> 61st 200
RL_IP="10.9.$RUN.4"; LAST=""
for i in $(seq 1 61); do LAST=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/plans" -H "X-Forwarded-For: $RL_IP" -H "X-Plan-Slug: starter"); done
check "rl-general-starter-61st-429" 429 "$LAST"
RL_IP="10.9.$RUN.5"; LAST=""
for i in $(seq 1 61); do LAST=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/plans" -H "X-Forwarded-For: $RL_IP" -H "X-Plan-Slug: enterprise"); done
check "rl-general-enterprise-61st-200" 200 "$LAST"
# health/version are never limited
S=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/health"); check "rl-health-exempt-200" 200 "$S"
curl -s -X POST "$BASE/api/admin/rate-limits/reset" -H "Cookie: $ADMIN_COOKIE" >/dev/null
echo "RUN $RUN: PASS=$PASS FAIL=$FAIL"
[ "$FAIL" -eq 0 ]
