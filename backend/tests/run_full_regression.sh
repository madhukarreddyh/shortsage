#!/usr/bin/env bash
# ShortSage FULL regression — every python suite + both deep suites.
# Each python suite starts its own server (own port). Deep suites run
# against a fresh :8128 server. Prints one summary line per suite.
# Usage: bash tests/run_full_regression.sh 2>&1 | tee tests/logs/full_regression_$(date +%Y%m%d_%H%M).log
cd ~/workspace/shortwave/backend || exit 1
echo "=== full regression start $(date) ==="
# Full per-suite output is kept under tests/logs/ so a failure's
# CHECK names survive (2026-11-25 lesson: tail -2 alone swallowed
# the 13 admin_login failure names in one full run, and the failure
# never reproduced standalone). Console output stays the same.
PARTS="tests/logs/regression_parts_$(date +%Y%m%d_%H%M)"
mkdir -p "$PARTS"
echo "per-suite logs: $PARTS"
for t in test_pin test_phase2 test_phase3 test_phase4 test_phase5 test_combine test_admin_login test_opus_features test_social_publish test_ai_fallback test_terms_agreement test_auth_gate test_connections test_security test_rate_limits test_followup test_watermark_10x test_password_reset_unit; do
  echo "--- $t ---"
  .venv/bin/python -u "tests/$t.py" > "$PARTS/$t.log" 2>&1
  tail -2 "$PARTS/$t.log"
done
echo "--- test_opus_features x10 ---"
for i in 1 2 3 4 5 6 7 8 9 10; do
  echo "opus run $i:"
  .venv/bin/python -u tests/test_opus_features.py > "$PARTS/opus_run_$i.log" 2>&1
  tail -1 "$PARTS/opus_run_$i.log"
done
echo "--- deep suites on fresh :8128 ---"
# The deep suites log in as the test admin via cookie (D1: no header
# auth). Bootstrap a test admin credential (hash + salt only) into a
# temp admin data dir so the live admin credential is never touched;
# all other stores stay on the live data dir, as before.
TMP_ADMIN_DIR="$(mktemp -d)"
CRED_JSON="$(.venv/bin/python -c "
import hashlib, json, os
salt = os.urandom(16)
print(json.dumps({'email': 'admin@test.com', 'salt': salt.hex(), 'password_hash': hashlib.pbkdf2_hmac('sha256', b'test-admin-pass', salt, 200_000).hex()}))
")"
export ADMIN_EMAIL="admin@test.com" ADMIN_PASSWORD="test-admin-pass"
ADMIN_TOKEN=test123 SHORTSAGE_ADMIN_DATA_DIR="$TMP_ADMIN_DIR" SHORTSAGE_ADMIN_CREDENTIALS_JSON="$CRED_JSON" SUPABASE_URL= SUPABASE_ANON_KEY= SUPABASE_SERVICE_KEY= .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8128 > tests/logs/srv8128.log 2>&1 &
SRV=$!
sleep 5
curl -s http://127.0.0.1:8128/api/health > /dev/null && echo "8128 up" || echo "8128 DOWN"
bash tests/deep_test.sh http://127.0.0.1:8128 7 > "$PARTS/deep_test.log" 2>&1
tail -3 "$PARTS/deep_test.log"
bash tests/deep_test_new.sh http://127.0.0.1:8128 7 > "$PARTS/deep_test_new.log" 2>&1
tail -3 "$PARTS/deep_test_new.log"
kill $SRV 2>/dev/null
rm -rf "$TMP_ADMIN_DIR" 2>/dev/null
echo "--- live supabase auth suite (own :8124 server, REAL keys) ---"
ADMIN_TOKEN=test123 .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8124 > tests/logs/srv8124.log 2>&1 &
SRV=$!
sleep 5
curl -s http://127.0.0.1:8124/api/health > /dev/null && echo "8124 up" || echo "8124 DOWN"
TEST_BASE=http://127.0.0.1:8124 .venv/bin/python -u tests/test_supabase_auth_live.py > "$PARTS/test_supabase_auth_live.log" 2>&1
tail -2 "$PARTS/test_supabase_auth_live.log"
kill $SRV 2>/dev/null
echo "=== full regression end $(date) ==="
