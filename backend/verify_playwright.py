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

from app.browser import (
    _configure_playwright_browsers_path,
    get_chromium_launch_args,
    resolve_playwright_cache_dir,
)


def verify_playwright_deployment() -> dict[str, str | int | bool | list[str]]:
    """Run an end-to-end headless Chromium launch, page render, screenshot, and clean close check."""
    configured_path = _configure_playwright_browsers_path()
    playwright_version = importlib.metadata.version("playwright")
    cwd = os.getcwd()
    launch_args = get_chromium_launch_args()

    with sync_playwright() as playwright:
        executable_path = playwright.chromium.executable_path
        cache_dir = resolve_playwright_cache_dir(executable_path)
        cache_path = Path(cache_dir)
        chromium_dirs = (
            [p.name for p in sorted(cache_path.glob("chromium-*")) if p.is_dir()]
            if cache_path.is_dir()
            else []
        )
        headless_shell_dirs = (
            [p.name for p in sorted(cache_path.glob("chromium_headless_shell-*")) if p.is_dir()]
            if cache_path.is_dir()
            else []
        )
        headless_shell_exists = bool(headless_shell_dirs)
        executable_exists = bool(executable_path and os.path.isfile(executable_path))
        executable_accessible = bool(
            executable_exists and os.access(executable_path, os.R_OK | os.X_OK)
        )

        print(f"Python executable: {sys.executable}")
        print(f"Working directory: {cwd}")
        print(f"Playwright version: {playwright_version}")
        print(f"PLAYWRIGHT_BROWSERS_PATH: {configured_path or '(default)'}")
        print(f"Browser cache directory: {cache_dir}")
        print(f"Expected Chromium executable path: {executable_path}")
        print(f"Executable exists: {executable_exists} (accessible={executable_accessible})")
        print(f"Chromium directories: {chromium_dirs}")
        print(f"Headless-shell exists: {headless_shell_exists} (dirs={headless_shell_dirs})")

        if not executable_exists:
            print("Headless launch result: FAILED (executable missing)")
            raise RuntimeError(
                f"Chromium executable does not exist at {executable_path!r} "
                f"(PLAYWRIGHT_BROWSERS_PATH={configured_path!r}, cache_dir={cache_dir!r})"
            )
        if not executable_accessible:
            print("Headless launch result: FAILED (executable not readable/executable)")
            raise RuntimeError(
                f"Chromium executable is not readable and executable: {executable_path!r}"
            )

        try:
            browser = playwright.chromium.launch(headless=True, args=launch_args)
        except Exception as exc:
            print(f"Headless launch result: FAILED ({exc})")
            raise

        chromium_version = browser.version
        print(f"Headless launch result: SUCCESS (chromium={chromium_version})")
        try:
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
        print("Browser close result: CLEAN")

    return {
        "python_executable": sys.executable,
        "cwd": cwd,
        "playwright_version": playwright_version,
        "chromium_version": chromium_version,
        "browsers_path": configured_path or "(default)",
        "cache_dir": cache_dir,
        "executable_path": executable_path,
        "executable_exists": executable_exists,
        "executable_accessible": executable_accessible,
        "chromium_dirs": chromium_dirs,
        "headless_shell_dirs": headless_shell_dirs,
        "headless_shell_exists": headless_shell_exists,
        "headless_launch_result": "SUCCESS",
        "test_url_opened": True,
        "browser_closed_cleanly": True,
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
        f"cache_dir={result['cache_dir']}",
        f"executable={result['executable_path']}",
        f"executable_exists={result['executable_exists']}",
        f"executable_accessible={result['executable_accessible']}",
        f"headless_launch_result={result['headless_launch_result']}",
        f"test_url_opened={result['test_url_opened']}",
        f"browser_closed_cleanly={result['browser_closed_cleanly']}",
        f"screenshot_bytes={result['screenshot_bytes']}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
