#!/usr/bin/env bash
set -e

mkdir -p /app/data/psacc

# Start PSA Car Controller i baggrunden (kun lokalt inde i containeren)
if command -v psa-car-controller >/dev/null 2>&1; then
  (
    cd /app/data/psacc
    psa-car-controller -l 127.0.0.1 -p 5000 -f /app/data/psacc/config.json -c /app/data/psacc/charge_config.json -r --web-conf \
      >/app/data/psacc/psacc.log 2>&1 &
  )
fi

PORT="${PORT:-8000}"
exec uvicorn backend.main:app --host 0.0.0.0 --port "$PORT"
