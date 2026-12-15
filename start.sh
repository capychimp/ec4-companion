#!/usr/bin/env bash
set -e

mkdir -p /app/data/psacc

# Start PSA Car Controller i baggrunden fra det isolerede venv
if [ -x /opt/psacc-venv/bin/psa-car-controller ]; then
  (
    cd /app/data/psacc
    /opt/psacc-venv/bin/psa-car-controller \
      -l 127.0.0.1 -p 5000 \
      -f /app/data/psacc/config.json \
      -c /app/data/psacc/charge_config.json \
      -r --web-conf \
      >/app/data/psacc/psacc.log 2>&1 &
  )
fi

PORT="${PORT:-7860}"
exec uvicorn backend.main:app --host 0.0.0.0 --port "$PORT"
