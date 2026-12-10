#!/usr/bin/env bash
set -o errexit

echo "Render build working directory: $(pwd)"
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

# Persist Chromium & Chrome Headless Shell inside the deployed application artifact.
if [ -z "${PLAYWRIGHT_BROWSERS_PATH:-}" ]; then
  if [ -d "/opt/render/project/src" ]; then
    export PLAYWRIGHT_BROWSERS_PATH="/opt/render/project/src/.playwright-browsers"
  else
    export PLAYWRIGHT_BROWSERS_PATH="$(pwd)/.playwright-browsers"
  fi
fi

echo "Using PLAYWRIGHT_BROWSERS_PATH=${PLAYWRIGHT_BROWSERS_PATH}"
mkdir -p "${PLAYWRIGHT_BROWSERS_PATH}"

# Do not use --with-deps in native Render builds (fails with: su: Authentication failure).
python -m playwright install chromium
python -m playwright install --list
ls -la "${PLAYWRIGHT_BROWSERS_PATH}"
python verify_playwright.py
