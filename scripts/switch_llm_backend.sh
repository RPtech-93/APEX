#!/usr/bin/env bash
# Switch the Apex backend between Ollama and vLLM (2026-10-07).
#
#   scripts/switch_llm_backend.sh vllm     # move all model calls to vLLM
#   scripts/switch_llm_backend.sh ollama   # roll back to Ollama (exactly the old behaviour)
#
# What it does: sets LLM_BACKEND in backend/.env, gracefully reloads gunicorn
# (HUP: workers finish their current request, new workers read .env + code),
# then runs scripts/verify_hardening.py for the new backend.
# For vllm it first checks the vLLM LB / server answers, and refuses to switch if not.
set -euo pipefail
ROOT=/home/admin/apex/apex-production
ENV_FILE=$ROOT/backend/.env
PY=$ROOT/backend/venv/bin/python
TARGET=${1:-}
[[ "$TARGET" == "ollama" || "$TARGET" == "vllm" ]] || { echo "usage: $0 ollama|vllm"; exit 2; }

if [[ "$TARGET" == "vllm" ]]; then
  URL=$(grep -E '^VLLM_BASE_URL=' "$ENV_FILE" | tail -1 | cut -d= -f2-)
  URL=${URL:-http://127.0.0.1:11501}
  echo "Checking vLLM at $URL ..."
  curl -sf -m 5 "$URL/v1/models" | grep -q '"qwen3-coder:30b"' \
    || { echo "ABORT: $URL/v1/models does not list qwen3-coder:30b (is vllm-lb / the container up?)"; exit 1; }
fi

cp -p "$ENV_FILE" "$ENV_FILE.bak_switch_$(date +%Y%m%d_%H%M%S)"
if grep -qE '^LLM_BACKEND=' "$ENV_FILE"; then
  sed -i -E "s/^LLM_BACKEND=.*/LLM_BACKEND=$TARGET/" "$ENV_FILE"
else
  echo "LLM_BACKEND=$TARGET" >> "$ENV_FILE"
fi
echo "backend/.env: $(grep -E '^LLM_BACKEND=' "$ENV_FILE")"

MASTER=$(pgrep -o -f 'gunicorn.*create_app')
[[ -n "$MASTER" ]] || { echo "gunicorn master not found — start apex-backend with pm2"; exit 1; }
echo "Reloading gunicorn master $MASTER (graceful HUP) ..."
kill -HUP "$MASTER"
for i in $(seq 1 30); do
  sleep 2
  B=$(curl -s -m 5 http://127.0.0.1:8005/assistant/models | "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("backend",""))' 2>/dev/null || true)
  [[ "$B" == "$TARGET" ]] && break
done
echo "Backend now reports: ${B:-<no answer>}"
[[ "$B" == "$TARGET" ]] || { echo "WARNING: backend not on $TARGET yet — check pm2 logs apex-backend"; exit 1; }

"$PY" "$ROOT/scripts/verify_hardening.py" --backend "$TARGET"
