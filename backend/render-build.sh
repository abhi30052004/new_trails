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

python verify_playwright.py
