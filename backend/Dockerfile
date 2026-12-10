FROM mcr.microsoft.com/playwright/python:v1.65.3-noble

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# OpenMP runtime (rapidocr-onnxruntime) and tini (PID 1 signal forwarding & Chromium zombie reaping)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    tini \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY . .

# Verify pre-installed Chromium and Chrome Headless Shell in /ms-playwright without re-downloading
RUN python -m playwright install --list && python verify_playwright.py

EXPOSE 10000

ENTRYPOINT ["/usr/bin/tini", "--"]

# Single worker is required because MonitorScheduler runs in-process; exec ensures SIGTERM reaches Uvicorn.
CMD ["sh", "-c", "exec python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000}"]
