#!/usr/bin/env bash
set -e

mkdir -p /app/data/psacc

# På Render Free (512 MB RAM) slår vi Chromium fra, så serveren ikke genstarter pga. RAM.
# På Hugging Face Spaces (16 GB RAM) forbliver Chromium aktiv til 100% automatisk login.
if [ -n "${RENDER:-}" ]; then
  export PLAYWRIGHT_BROWSERS_PATH=/nonexistent
fi

# Start PSA Car Controller i baggrunden fra det isolerede venv (-c aktiverer ladegrænse, -r optager ture)
if [ -x /opt/psacc-venv/bin/psa-car-controller ]; then
  (
    cd /app/data/psacc
    /opt/psacc-venv/bin/psa-car-controller -l 127.0.0.1 -p 5000 -c charge_config.json -r --web-conf \
      >/app/data/psacc/psacc.log 2>&1 &
  )
fi

PORT="${PORT:-7860}"
exec uvicorn backend.main:app --host 0.0.0.0 --port "$PORT"
