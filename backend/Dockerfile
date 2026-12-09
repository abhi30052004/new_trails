FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# Base libraries needed by OpenCV / RapidOCR / Playwright runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    libglib2.0-0 \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright \
    && python -c "import os; from playwright.sync_api import sync_playwright; p = sync_playwright().start(); exe = p.chromium.executable_path; assert os.path.isfile(exe) and os.access(exe, os.X_OK), f'Invalid Chromium executable: {exe}'; b = p.chromium.launch(headless=True, args=['--no-sandbox', '--disable-setuid-sandbox', '--disable-dev-shm-usage', '--disable-gpu']); print('Verified Chromium:', b.version, exe); b.close(); p.stop()" \
    && rm -rf /var/lib/apt/lists/*

COPY app ./app

EXPOSE 10000

# Single worker is required because MonitorScheduler runs in-process.
CMD ["sh", "-c", "python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1"]
