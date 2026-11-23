#!/usr/bin/env bash
# Emergency lockdown + intrusion alarm — live API test.
# Starts its own backend on port 8123 with ADMIN_TOKEN=test123, runs the
# checks, restores the pre-test emergency state, stops the server.
# Usage: bash backend/tests/test_emergency.sh
set -u
cd "$(dirname "$0")/.." || exit 1

PORT=8123
BASE="http://127.0.0.1:$PORT"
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
check() { # check <name> <expected-status> <actual-status>
  if [ "$2" = "$3" ]; then PASS=$((PASS+1)); echo "PASS: $1 ($3)"; else FAIL=$((FAIL+1)); echo "FAIL: $1 (expected $2, got $3)"; fi
}
check_contains() { # check_contains <name> <haystack> <needle>
  if printf '%s' "$2" | grep -qF "$3"; then PASS=$((PASS+1)); echo "PASS: $1"; else FAIL=$((FAIL+1)); echo "FAIL: $1 (missing '$3' in: $(printf '%s' "$2" | head -c 200))"; fi
}

# Backup pre-test state, start clean (unlocked, empty event log).
mkdir -p /tmp/emergency-test-backup
cp data/emergency.json /tmp/emergency-test-backup/emergency.json 2>/dev/null || true
cp data/security_events.json /tmp/emergency-test-backup/security_events.json 2>/dev/null || true
printf '{"lockdown":false,"reason":null,"triggered_by":null,"triggered_at":null,"auto_lockdown":{"admin_login_burst":true,"sqli_burst":true,"auth_failures":true,"mass_delete":true,"new_admin_ip":true},"known_admin_ips":[]}' > data/emergency.json
printf '{"events":[]}' > data/security_events.json
rm -f data/jobs.json

ADMIN_TOKEN=$ADMIN .venv/bin/python -m uvicorn app.main:app --port $PORT --log-level warning > /tmp/emergency-be.log 2>&1 &
BEPID=$!
# The kill above sends SIGTERM, but uvicorn takes a moment to release the
# port; if the next run starts its server while this one still holds it,
# the new uvicorn exits with "address already in use" — and its health
# check would pass against THIS (dying) server, which then drops mid-run
# and every later check fails with an empty body. Wait for the port to
# actually be free before this script exits, so the next run starts clean.
trap 'kill $BEPID 2>/dev/null; for _ in $(seq 1 15); do ss -ltn 2>/dev/null | grep -q ":$PORT " || break; sleep 1; done; cp /tmp/emergency-test-backup/emergency.json data/emergency.json 2>/dev/null || true; cp /tmp/emergency-test-backup/security_events.json data/security_events.json 2>/dev/null || true' EXIT
for _ in $(seq 1 30); do curl -s -o /dev/null -m 2 "$BASE/api/health" && break; sleep 1; done

# 1. Baseline: not locked down.
S=$(curl -s "$BASE/api/emergency/status")
check_contains "status endpoint says not locked" "$S" '"lockdown":false'

# 2. Create a demo job, advance it to ~52% (transcribing stage).
JOB=$(curl -s -X POST "$BASE/api/jobs" -H 'Content-Type: application/json' -d '{"video_name":"Lockdown test video","duration_sec":900,"size_mb":500,"total_clips":5}')
JOBID=$(printf '%s' "$JOB" | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")
for _ in 1 2 3 4 5; do curl -s -X POST "$BASE/api/jobs/$JOBID/advance" -o /dev/null; done
BEFORE=$(curl -s "$BASE/api/jobs/$JOBID/progress")
PCT_BEFORE=$(printf '%s' "$BEFORE" | python3 -c "import sys,json; print(json.load(sys.stdin)['percent'])")
check_contains "job advanced to transcribing 52%" "$BEFORE" '"percent":52.0'

# 3. SQLi burst (3 requests, one IP) -> auto-lockdown must engage.
EVIL_IP="203.0.113.99"
for _ in 1 2 3; do curl -s -o /dev/null -H "X-Forwarded-For: $EVIL_IP" "$BASE/api/plans?search=%27%20OR%20%271%27%3D%271"; done
S=$(curl -s "$BASE/api/emergency/status")
check_contains "SQLi burst auto-engaged lockdown" "$S" '"lockdown":true'
check_contains "lockdown reason names SQLi" "$S" "SQL-injection"

# 4. While locked down: mutating POST -> 503, read-only GET -> 200.
CODE=$(curl -s -o /tmp/em-body.json -w '%{http_code}' -X POST "$BASE/api/projects" -H 'Content-Type: application/json' -d '{"name":"Should fail","plan_slug":"starter"}')
check "mutating POST during lockdown" 503 "$CODE"
check_contains "503 body says paused, nothing lost" "$(cat /tmp/em-body.json)" "nothing is lost"
CODE=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/plans")
check "read-only GET /api/plans during lockdown" 200 "$CODE"
CODE=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/health")
check "health still 200 during lockdown" 200 "$CODE"

# 5. Job is PAUSED at the same percent, advance does nothing.
AFTER=$(curl -s "$BASE/api/jobs/$JOBID/progress")
check_contains "job status paused" "$AFTER" '"status":"paused"'
PCT_AFTER=$(printf '%s' "$AFTER" | python3 -c "import sys,json; print(json.load(sys.stdin)['percent'])")
if [ "$PCT_BEFORE" = "$PCT_AFTER" ]; then PASS=$((PASS+1)); echo "PASS: paused job percent frozen at $PCT_AFTER"; else FAIL=$((FAIL+1)); echo "FAIL: percent moved $PCT_BEFORE -> $PCT_AFTER"; fi
# Advance is a mutating POST, so the middleware itself answers 503 during
# lockdown — the job cannot move at all, which is the correct behaviour.
ADV_CODE=$(curl -s -o /tmp/em-adv.json -w '%{http_code}' -X POST "$BASE/api/jobs/$JOBID/advance")
check "advance (mutating) blocked with 503 during lockdown" 503 "$ADV_CODE"
STILL=$(curl -s "$BASE/api/jobs/$JOBID/progress")
check_contains "job still paused after blocked advance" "$STILL" '"status":"paused"'

# 6. Event log has the SQLi trigger + lockdown event.
EV=$(curl -s -H "X-Admin-Token: $ADMIN" "$BASE/api/admin/emergency/events?limit=20")
check_contains "event log has sqli_burst" "$EV" "sqli_burst"
check_contains "event log has lockdown_engaged" "$EV" "lockdown_engaged"

# 7. Admin unlock -> POST works again, job resumes at same percent.
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/emergency/unlock" -H "X-Admin-Token: $ADMIN")
check "admin unlock" 200 "$CODE"
S=$(curl -s "$BASE/api/emergency/status")
check_contains "status says unlocked after release" "$S" '"lockdown":false'
CODE=$(curl -s -o /tmp/em-body2.json -w '%{http_code}' -X POST "$BASE/api/projects" -H 'Content-Type: application/json' -d '{"name":"After unlock","plan_slug":"starter"}')
check "mutating POST works after unlock" 201 "$CODE"
RESUMED=$(curl -s "$BASE/api/jobs/$JOBID/progress")
check_contains "job resumed (not paused)" "$RESUMED" '"status":"queued"'
PCT_RESUMED=$(printf '%s' "$RESUMED" | python3 -c "import sys,json; print(json.load(sys.stdin)['percent'])")
if [ "$PCT_BEFORE" = "$PCT_RESUMED" ]; then PASS=$((PASS+1)); echo "PASS: resumed job percent still $PCT_RESUMED"; else FAIL=$((FAIL+1)); echo "FAIL: resumed percent $PCT_RESUMED != $PCT_BEFORE"; fi
ADV2=$(curl -s -X POST "$BASE/api/jobs/$JOBID/advance")
check_contains "advance works again after unlock" "$ADV2" '"percent":68.0'

# 8. Manual admin lockdown + unlock round-trip.
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/emergency/lockdown" -H "X-Admin-Token: $ADMIN" -H 'Content-Type: application/json' -d '{"reason":"Manual test lockdown"}')
check "admin manual lockdown" 200 "$CODE"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/auth/register" -H 'Content-Type: application/json' -d '{"email":"a@test.com","password":"Test!90417"}')
check "register blocked during manual lockdown" 503 "$CODE"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/admin/emergency/unlock" -H "X-Admin-Token: $ADMIN")
check "admin manual unlock" 200 "$CODE"

# 9. Admin endpoints without token -> 401; trigger toggle validation.
CODE=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/admin/emergency")
check "admin emergency without token" 401 "$CODE"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$BASE/api/admin/emergency" -H "X-Admin-Token: $ADMIN" -H 'Content-Type: application/json' -d '{"auto_lockdown":{"nope":true}}')
check "unknown trigger toggle -> 422" 422 "$CODE"

# 10. Admin-login burst trigger: 10 bad-token admin calls -> lockdown.
for _ in $(seq 1 10); do curl -s -o /dev/null -H "X-Forwarded-For: 198.51.100.7" -H "X-Admin-Token: wrong" "$BASE/api/admin/emergency"; done
S=$(curl -s "$BASE/api/emergency/status")
check_contains "admin-login burst auto-engaged lockdown" "$S" '"lockdown":true'
curl -s -X POST "$BASE/api/admin/emergency/unlock" -H "X-Admin-Token: $ADMIN" -o /dev/null
# Turn the new_admin_ip trigger OFF, then verify a new IP does NOT lock down.
curl -s -X PATCH "$BASE/api/admin/emergency" -H "X-Admin-Token: $ADMIN" -H 'Content-Type: application/json' -d '{"auto_lockdown":{"new_admin_ip":false}}' -o /dev/null
curl -s -H "X-Forwarded-For: 192.0.2.55" -H "X-Admin-Token: $ADMIN" "$BASE/api/admin/emergency" -o /dev/null
S=$(curl -s "$BASE/api/emergency/status")
check_contains "new admin IP with trigger OFF stays unlocked" "$S" '"lockdown":false'
curl -s -X PATCH "$BASE/api/admin/emergency" -H "X-Admin-Token: $ADMIN" -H 'Content-Type: application/json' -d '{"auto_lockdown":{"new_admin_ip":true}}' -o /dev/null

echo "---"
echo "EMERGENCY TEST: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
