#!/usr/bin/env bash
# Quick curl smoke test against a running `hippo serve` proxy.
set -euo pipefail

BASE_URL="${HIPPO_BASE_URL:-http://127.0.0.1:8787}"
API_KEY="${OPENAI_API_KEY:-${DEEPSEEK_API_KEY:-${HIPPO_API_KEY:-sk-placeholder}}}"
MODEL="${HIPPO_MODEL:-deepseek-chat}"

echo "==> Health check"
curl -sS "${BASE_URL}/health"
echo ""

echo "==> Chat completion via hippo-proxy proxy"
curl -sS "${BASE_URL}/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer ${API_KEY}" \
  -H "X-Hippo-Session: curl-demo" \
  -d "{
    \"model\": \"${MODEL}\",
    \"messages\": [{\"role\": \"user\", \"content\": \"Hello! Remember that my favorite database is SQLite.\"}]
  }"
echo ""
