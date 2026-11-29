#!/usr/bin/env bash
# ShortSage Public API — full integration example (curl).
#
# Run against the real API:
#   SHORTSAGE_API_KEY=sk_live_... SHORTSAGE_API_BASE_URL=http://127.0.0.1:8104 \
#     bash docs/public-api/examples/curl.sh [path/to/video.mp4]
#
# Flow: health -> upload -> wait for validation -> analyze -> wait ->
# list clips -> render -> wait -> list clips -> download -> wallet ->
# analytics. Every step checks its HTTP status and fails loudly.
# Reuse mode: set SHORTSAGE_API_VIDEO_ID to an already-analysed
# video id to skip upload + analyze.
set -euo pipefail

BASE="${SHORTSAGE_API_BASE_URL:-http://127.0.0.1:8104}"
KEY="${SHORTSAGE_API_KEY:-}"
VIDEO="${1:-backend/tests/media/test_en.mp4}"
[ -n "$KEY" ] || { echo "SHORTSAGE_API_KEY is required (create one from your API access page)." >&2; exit 1; }

auth=(-H "X-API-Key: $KEY")
jq_get() { python3 -c "import sys,json; print(json.load(sys.stdin)$1)"; }

echo "== 1. health =="
curl -sS --fail-with-body "${auth[@]}" "$BASE/v1/health" | python3 -m json.tool

VIDEO_ID="${SHORTSAGE_API_VIDEO_ID:-}"
if [ -z "$VIDEO_ID" ]; then
  echo "== 2. upload $VIDEO =="
  # NOTE: curl sends application/octet-stream for the file part
  # unless you say ;type=video/mp4 — the server rejects other
  # MIME types (mp4/mov/webm only), so the type is required here.
  UPLOAD_JSON="$(curl -sS --fail-with-body "${auth[@]}" -F "file=@$VIDEO;type=video/mp4" -F "name=curl example" "$BASE/v1/videos")"
  echo "$UPLOAD_JSON" | python3 -m json.tool
  VIDEO_ID="$(echo "$UPLOAD_JSON" | jq_get "['video_id']")"
  JOB_ID="$(echo "$UPLOAD_JSON" | jq_get "['job']['id']")"
  echo "video_id=$VIDEO_ID job_id=$JOB_ID"

  echo "== 3. wait for upload validation (status ready) =="
  for _ in $(seq 1 60); do
    STATUS="$(curl -sS --fail-with-body "${auth[@]}" "$BASE/v1/videos/$VIDEO_ID" | jq_get "['status']")"
    echo "  status=$STATUS"
    [ "$STATUS" = "ready" ] && break
    [ "$STATUS" = "failed" ] && { echo "upload validation failed" >&2; exit 1; }
    sleep 2
  done

  echo "== 4. analyze =="
  ANALYZE_JSON="$(curl -sS --fail-with-body "${auth[@]}" -H 'Content-Type: application/json' \
    -H 'Idempotency-Key: curl-example-analyze-1' \
    -d '{"language":"en"}' "$BASE/v1/videos/$VIDEO_ID/analyze")"
  echo "$ANALYZE_JSON" | python3 -m json.tool
  JOB_ID="$(echo "$ANALYZE_JSON" | jq_get "['job']['id']")"
  echo "analyze job_id=$JOB_ID"

  echo "== 5. wait for analysis (job done) =="
  for _ in $(seq 1 300); do
    JOB="$(curl -sS --fail-with-body "${auth[@]}" "$BASE/v1/videos/$VIDEO_ID/jobs/$JOB_ID")"
    JSTATUS="$(echo "$JOB" | jq_get "['job']['status']")"
    echo "  job status=$JSTATUS"
    [ "$JSTATUS" = "done" ] && break
    [ "$JSTATUS" = "failed" ] && { echo "analysis failed: $JOB" >&2; exit 1; }
    sleep 2
  done
else
  echo "== reuse video $VIDEO_ID (skipping upload + analyze) =="
fi

echo "== 6. list clips (before render: empty) =="
curl -sS --fail-with-body "${auth[@]}" "$BASE/v1/videos/$VIDEO_ID/clips" | python3 -m json.tool

echo "== 7. render =="
RENDER_JSON="$(curl -sS --fail-with-body "${auth[@]}" -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: curl-example-render-1' \
  -d '{}' "$BASE/v1/videos/$VIDEO_ID/render")"
echo "$RENDER_JSON" | python3 -m json.tool
JOB_ID="$(echo "$RENDER_JSON" | jq_get "['job']['id']")"

echo "== 8. wait for render (job done) =="
for _ in $(seq 1 300); do
  JOB="$(curl -sS --fail-with-body "${auth[@]}" "$BASE/v1/videos/$VIDEO_ID/jobs/$JOB_ID")"
  JSTATUS="$(echo "$JOB" | jq_get "['job']['status']")"
  echo "  job status=$JSTATUS"
  [ "$JSTATUS" = "done" ] && break
  [ "$JSTATUS" = "failed" ] && { echo "render failed: $JOB" >&2; exit 1; }
  sleep 2
done

echo "== 9. list clips (after render) =="
CLIPS_JSON="$(curl -sS --fail-with-body "${auth[@]}" "$BASE/v1/videos/$VIDEO_ID/clips")"
echo "$CLIPS_JSON" | python3 -m json.tool
CLIP_ID="$(echo "$CLIPS_JSON" | jq_get "['clips'][0]['clip_id']")"
[ -n "$CLIP_ID" ] && [ "$CLIP_ID" != "None" ] || { echo "no clips rendered" >&2; exit 1; }

echo "== 10. download clip $CLIP_ID =="
curl -sS --fail-with-body "${auth[@]}" -o "/tmp/shortsage-api-example-$CLIP_ID.mp4" \
  "$BASE/v1/clips/$CLIP_ID/download"
ls -l "/tmp/shortsage-api-example-$CLIP_ID.mp4"

echo "== 11. wallet =="
curl -sS --fail-with-body "${auth[@]}" "$BASE/v1/wallet" | python3 -m json.tool

echo "== 12. analytics =="
curl -sS --fail-with-body "${auth[@]}" "$BASE/v1/analytics" | python3 -m json.tool

echo "OK: video_id=$VIDEO_ID clip_id=$CLIP_ID"
