#!/usr/bin/env bash
set -o errexit

python -m pip install --upgrade pip
pip install -r requirements.txt

# Persist Chromium inside the deployed project directory for Native Python builds.
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$(pwd)/.playwright}"

if ! python -m playwright install --with-deps chromium; then
  echo "playwright install --with-deps chromium failed without root; falling back to browser-only install."
  python -m playwright install chromium
fi

python -c "import os; from playwright.sync_api import sync_playwright; p = sync_playwright().start(); exe = p.chromium.executable_path; p.stop(); assert os.path.isfile(exe), f'Missing Chromium executable: {exe}'; print('Verified Chromium:', exe)"
