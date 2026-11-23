#!/usr/bin/env bash
# Start the vLLM load balancer as a second PM2 instance of ~/ollama_lb.py (2026-10-07).
#
#   scripts/start_vllm_lb.sh [PORT_ON_SPARKS]     # default 8001 = qwen3-coder vLLM container port
#
# Same balancer code as the "ollama-lb" PM2 app (least-busy, health checks, chunked
# re-framing, Stop -> upstream disconnect), configured by env for vLLM:
# listens on 127.0.0.1:11501, health-checks /health on each Spark's vLLM container.
# Remove it again with:  pm2 delete vllm-lb && pm2 save
set -euo pipefail
P=${1:-8001}
BACKENDS="127.0.0.1:$P=spark-097c (local),192.168.200.11:$P=spark-60ea (QSFP)"
for h in 127.0.0.1 192.168.200.11; do
  printf '%-16s ' "$h:$P"; curl -s -m 3 "http://$h:$P/v1/models" | head -c 120 || true; echo
done
pm2 delete vllm-lb >/dev/null 2>&1 || true
LB_NAME=vllm-lb LB_PORT=11501 LB_HEALTH_PATH=/health LB_BACKENDS="$BACKENDS" \
  pm2 start /home/admin/ollama_lb.py --name vllm-lb --interpreter python3
pm2 save
sleep 2
curl -s -m 5 http://127.0.0.1:11501/v1/models | head -c 200; echo
