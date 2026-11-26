#!/bin/sh
# Start the PoshanScan WhatsApp server on port 8000 (loads .env if present).
cd "$(dirname "$0")"
unset ANTHROPIC_BASE_URL ANTHROPIC_AUTH_TOKEN  # use the Claude API with the key in .env, not a local proxy
[ -f .env ] && set -a && . ./.env && set +a
exec .venv/bin/uvicorn poshanscan.server:app --host 0.0.0.0 --port 8000
