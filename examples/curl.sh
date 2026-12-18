#!/usr/bin/env bash
# Usage: APIMAKER_BASE_URL=... APIMAKER_TOKEN=... ./examples/curl.sh owner/repo "fix X" anthropic/claude-sonnet-4-5
set -euo pipefail
REPO="${1:?owner/name}"; PROMPT="${2:?task prompt}"; MODEL="${3:-anthropic/claude-sonnet-4-5}"
JOB=$(curl -fsS -X POST "$APIMAKER_BASE_URL/v1/jobs" \
  -H "Authorization: Bearer $APIMAKER_TOKEN" -H "Content-Type: application/json" \
  -d "{\"repo\":\"$REPO\",\"prompt\":\"$PROMPT\",\"model\":\"$MODEL\",\"client\":\"curl\"}")
echo "$JOB"
ID=$(echo "$JOB" | python3 -c "import sys,json;print(json.load(sys.stdin)['id'])")
while :; do
  sleep 20
  S=$(curl -fsS "$APIMAKER_BASE_URL/v1/jobs/$ID" -H "Authorization: Bearer $APIMAKER_TOKEN")
  echo "$S"
  echo "$S" | grep -qE '"status": ?"(succeeded|failed)"' && break
done
