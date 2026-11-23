#!/usr/bin/env bash
# Ollama part of the 2026-10-06 hardening (the rest is already live):
#   - KV cache f16 -> q8_0  (~half the context memory, ~14 GB freed on this Spark)
#   - listen on 127.0.0.1 only (nothing outside this host uses 11434; the LB on 11500 does)
# Run in a terminal ON THE SERVER as admin:  ./apply_ollama_q8_localhost.sh
# It asks for the sudo password. Chat pauses ~30-60 s while models reload.
set -euo pipefail

sudo tee /etc/systemd/system/ollama.service.d/zz-apex-hardening.conf >/dev/null <<'EOF'
# Apex 2026-10-06. Loaded after override.conf/parallel.conf, so these values win.
[Service]
Environment="OLLAMA_FLASH_ATTENTION=1"
Environment="OLLAMA_KV_CACHE_TYPE=q8_0"
Environment="OLLAMA_HOST=127.0.0.1:11434"
EOF
sudo systemctl daemon-reload
sudo systemctl restart ollama

for _ in $(seq 1 30); do curl -s -m 2 -o /dev/null http://127.0.0.1:11434/api/tags && break; sleep 2; done
# load the two active models back right away instead of on the first user's request
for m in qwen3-coder:30b mistral:7b; do
  curl -s -m 120 -o /dev/null http://127.0.0.1:11434/api/generate -d "{\"model\":\"$m\",\"keep_alive\":-1}"
done
ollama ps
echo "Done. Tell Claude — it will re-run the verification."
