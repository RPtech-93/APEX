#!/usr/bin/env bash
# Apex production hardening — 2026-10-06
#   #6  Ollama KV cache f16 -> q8_0 (halves context memory: ~8 GB mistral, ~6 GB qwen)
#   #8  Ollama (11434) and Flask (8005) listen on localhost only
#   #3/#5 gunicorn gthread workers (4 x 16 threads) + generation queue (code already on disk)
#   #11 /auth/employee-profile 500 fix, auth pages use same-origin /auth (code already on disk)
#
# Run as admin in your own terminal (NOT with sudo, NOT via Claude's "!"): it asks for the
# sudo password once. Chat is unavailable for ~1-2 minutes while services restart.
set -euo pipefail
APEX=/home/admin/apex/apex-production

wait_for() {  # wait_for <url> <name>
  for _ in $(seq 1 60); do
    curl -s -m 2 -o /dev/null "$1" && { echo "    $2 is up"; return 0; }
    sleep 2
  done
  echo "    !! $2 did not come up — check: $3"; exit 1
}

echo "[1/4] Ollama: q8_0 KV cache + localhost-only"
sudo tee /etc/systemd/system/ollama.service.d/zz-apex-hardening.conf >/dev/null <<'EOF'
# Apex 2026-10-06. Loaded after override.conf/parallel.conf, so these values win.
[Service]
Environment="OLLAMA_FLASH_ATTENTION=1"
Environment="OLLAMA_KV_CACHE_TYPE=q8_0"
Environment="OLLAMA_HOST=127.0.0.1:11434"
EOF
sudo systemctl daemon-reload
sudo systemctl restart ollama
wait_for http://127.0.0.1:11434/api/tags Ollama "journalctl -u ollama -n 50"

echo "[2/4] Backend: gthread workers, localhost-only"
cd "$APEX/backend"
pm2 delete apex-backend >/dev/null 2>&1 || true
pm2 start "$APEX/backend/venv/bin/gunicorn" --name apex-backend --cwd "$APEX/backend" --interpreter none -- \
  -k gthread -w 4 --threads 16 -b 127.0.0.1:8005 --timeout 120 --graceful-timeout 60 --keep-alive 5 "app:create_app()"
wait_for http://127.0.0.1:8005/assistant/models Backend "pm2 logs apex-backend --lines 50"

echo "[3/4] Frontend: rebuild + restart"
cd "$APEX/frontend"
npx next build >/tmp/apex_next_build.log 2>&1 || { echo "    !! build failed — see /tmp/apex_next_build.log (old frontend still running)"; exit 1; }
pm2 restart apex-frontend >/dev/null
wait_for http://127.0.0.1:3000/ Frontend "pm2 logs apex-frontend --lines 50"

pm2 save >/dev/null
echo "[4/4] Done. Listening ports:"
ss -ltn | awk 'NR==1 || /:(3000|8005|11434|11500) /'
echo "Tell Claude it ran — it will run the live verification."
