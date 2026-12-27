#!/bin/sh
set -eu
: "${BOT_TOKEN:?BOT_TOKEN is not set}"
: "${TELEGRAM_API_ID:?TELEGRAM_API_ID is not set}"
: "${TELEGRAM_API_HASH:?TELEGRAM_API_HASH is not set}"
mkdir -p /data/downloads /data/tgapi
# Local Bot API server: --local lifts uploads to 2 GB. Bound to localhost
# only; it must never be exposed publicly.
telegram-bot-api \
  --local \
  --api-id="$TELEGRAM_API_ID" \
  --api-hash="$TELEGRAM_API_HASH" \
  --http-ip-address=127.0.0.1 \
  --http-port=8081 \
  --dir=/data/tgapi &
exec python3 /app/bot.py
