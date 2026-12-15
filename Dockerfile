FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libxml2-dev \
    libxslt1-dev \
    zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

# 1) Installer e-C4 Companion (FastAPI + Pydantic v2)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 2) Installer psa-car-controller + headless Chromium (til 100% automatisk MyCitroën-login på Hugging Face 16 GB RAM)
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
COPY patch_psacc.py ./patch_psacc.py
RUN python3 -m venv /opt/psacc-venv \
    && /opt/psacc-venv/bin/pip install --no-cache-dir psa-car-controller \
    && /opt/psacc-venv/bin/playwright install --with-deps --only-shell chromium \
    && chmod -R a+rx /opt/ms-playwright \
    && python3 ./patch_psacc.py

COPY backend ./backend
COPY static ./static
COPY start.sh ./start.sh

RUN mkdir -p /app/data/psacc /app/data/.cache \
    && chmod +x /app/start.sh \
    && chmod -R 777 /app/data

ENV HOME=/app/data
ENV XDG_CACHE_HOME=/app/data/.cache
ENV EC4_MODE=demo
ENV PSACC_URL=http://127.0.0.1:5000
ENV PORT=7860

EXPOSE 7860
CMD ["./start.sh"]
