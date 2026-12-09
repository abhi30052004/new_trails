"""Deployment-time Playwright and Chromium verification helper.

Verifies in the active Python environment and user context that:
1. ``playwright`` imports cleanly and configures ``PLAYWRIGHT_BROWSERS_PATH``.
2. The Chromium executable exists and is executable.
3. Chromium launches in headless mode.
4. A test HTML page opens and renders expected content.
5. Full-page PNG screenshot capture succeeds.

Any failure raises or exits with a non-zero status code so Render / Docker
builds fail fast rather than deploying a broken browser runtime.
"""

from __future__ import annotations

import importlib.metadata
import os
import sys
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright

from app.browser import _configure_playwright_browsers_path


def verify_playwright_deployment() -> dict[str, str | int]:
    """Run an end-to-end headless Chromium launch and screenshot check."""
    configured_path = _configure_playwright_browsers_path()
    playwright_version = importlib.metadata.version("playwright")

    launch_args = [
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu",
    ]
    if sys.platform.startswith("win"):
        launch_args = ["--disable-gpu"]

    with sync_playwright() as playwright:
        executable_path = playwright.chromium.executable_path
        if not executable_path or not os.path.isfile(executable_path):
            raise RuntimeError(
                f"Chromium executable does not exist at {executable_path!r} "
                f"(PLAYWRIGHT_BROWSERS_PATH={configured_path!r})"
            )
        if not os.access(executable_path, os.R_OK | os.X_OK):
            raise RuntimeError(
                f"Chromium executable is not readable and executable: {executable_path!r}"
            )

        browser = playwright.chromium.launch(headless=True, args=launch_args)
        try:
            chromium_version = browser.version
            context = browser.new_context(viewport={"width": 1280, "height": 720})
            try:
                page = context.new_page()
                test_html = """
                    <!doctype html>
                    <html>
                      <head><title>Playwright Verification</title></head>
                      <body>
                        <main id="status">Chromium OK</main>
                      </body>
                    </html>
                    """
                test_url = "data:text/html;charset=utf-8," + quote(test_html)
                page.goto(test_url, wait_until="load")
                title = page.title()
                body_text = page.locator("#status").inner_text()
                if (
                    not page.url.startswith("data:text/html")
                    or title != "Playwright Verification"
                    or body_text != "Chromium OK"
                ):
                    raise RuntimeError(
                        f"Unexpected rendered test page: url={page.url!r}, "
                        f"title={title!r}, body={body_text!r}"
                    )
                screenshot_bytes = page.screenshot(type="png")
                if not screenshot_bytes.startswith(b"\x89PNG") or len(screenshot_bytes) < 100:
                    raise RuntimeError(
                        f"Invalid PNG screenshot output (bytes={len(screenshot_bytes)})"
                    )
            finally:
                context.close()
        finally:
            browser.close()

    return {
        "playwright_version": playwright_version,
        "chromium_version": chromium_version,
        "browsers_path": configured_path or str(Path(executable_path).parent),
        "executable_path": executable_path,
        "executable_exists": True,
        "executable_accessible": True,
        "test_url_opened": True,
        "screenshot_bytes": len(screenshot_bytes),
    }


def main() -> int:
    try:
        result = verify_playwright_deployment()
    except Exception as exc:
        print(f"Playwright deployment verification FAILED: {exc}", file=sys.stderr)
        return 1

    print(
        "Playwright deployment verification PASSED:",
        f"playwright={result['playwright_version']}",
        f"chromium={result['chromium_version']}",
        f"browsers_path={result['browsers_path']}",
        f"executable={result['executable_path']}",
        f"executable_exists={result['executable_exists']}",
        f"executable_accessible={result['executable_accessible']}",
        f"test_url_opened={result['test_url_opened']}",
        f"screenshot_bytes={result['screenshot_bytes']}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
