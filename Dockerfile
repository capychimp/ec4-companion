FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libxml2-dev \
    libxslt1-dev \
    zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir psa-car-controller

COPY backend ./backend
COPY static ./static
COPY start.sh ./start.sh
RUN chmod +x ./start.sh

ENV EC4_MODE=demo
ENV PSACC_URL=http://127.0.0.1:5000
ENV PORT=8000

EXPOSE 8000
CMD ["./start.sh"]
