FROM mcr.microsoft.com/playwright/python:v1.65.3-noble

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# OpenMP runtime needed by rapidocr-onnxruntime on Ubuntu Noble
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY . .

# Verify pre-installed Chromium and Chrome Headless Shell in /ms-playwright without re-downloading
RUN python -m playwright install --list && python verify_playwright.py

EXPOSE 10000

# Single worker is required because MonitorScheduler runs in-process.
CMD ["sh", "-c", "python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1"]
