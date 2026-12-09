#!/usr/bin/env bash
set -o errexit

python -m pip install --upgrade pip
python -m pip install -r requirements.txt

# Persist Chromium inside the deployed project directory for Native Python builds.
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$(pwd)/.playwright}"

if ! python -m playwright install --with-deps chromium; then
  echo "playwright install --with-deps chromium failed without root; falling back to browser-only install."
  python -m playwright install chromium
fi

chmod -R a+rX "$PLAYWRIGHT_BROWSERS_PATH"

python -c "import importlib.metadata as m, os; from playwright.sync_api import sync_playwright; p = sync_playwright().start(); exe = p.chromium.executable_path; assert os.path.isfile(exe) and os.access(exe, os.X_OK), f'Invalid Chromium executable: {exe}'; b = p.chromium.launch(headless=True, args=['--no-sandbox', '--disable-setuid-sandbox', '--disable-dev-shm-usage', '--disable-gpu']); print('Verified Playwright', m.version('playwright'), 'Chromium', b.version, exe); b.close(); p.stop()"
