"""Playwright Chromium browser lifecycle, navigation, and generic popup handling."""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import sys
import time
from contextlib import suppress
from pathlib import Path
from types import TracebackType
from urllib.parse import urljoin, urlparse

from playwright.async_api import (
    Browser,
    BrowserContext,
    Locator,
    Page,
    Playwright,
    Response,
    Route,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from .config import (
    DEFAULT_DOM_WAIT_MS,
    DEFAULT_NAVIGATION_TIMEOUT_MS,
    DEFAULT_PAGE_INIT_WAIT_MS,
    validate_http_url,
)

COOKIE_REJECT_OR_ESSENTIAL_SELECTORS: tuple[str, ...] = (
    "#onetrust-reject-all-handler",
    "#CybotCookiebotDialogBodyButtonDecline",
    "[data-testid='uc-deny-all-button']",
    "button:has-text('Reject all')",
    "button:has-text('Reject All')",
    "button:has-text('Reject optional')",
    "button:has-text('Essential only')",
    "button:has-text('Only essential')",
    "button:has-text('Necessary only')",
    "button:has-text('Use necessary cookies only')",
    "button:has-text('Save my preferences')",
    "button:has-text('Confirm my choices')",
    "button:has-text('Save preferences')",
    "button[aria-label*='Reject' i]",
    "button[id*='reject' i][id*='cookie' i]",
)

PROMO_CLOSE_SELECTORS: tuple[str, ...] = (
    "[role='dialog'] button[aria-label*='close' i]",
    "[role='dialog'] button[class*='close' i]",
    "[aria-modal='true'] button[aria-label*='close' i]",
    "[aria-modal='true'] button[class*='close' i]",
    "[class*='modal' i] button[aria-label*='close' i]",
    "[class*='drawer' i] button[aria-label*='close' i]",
    "[class*='drawer' i] button[class*='close' i]",
    "[class*='popup' i] button[aria-label*='close' i]",
    "[class*='popup' i] button[class*='close' i]",
    "[class*='overlay' i] button[aria-label*='close' i]",
    "[class*='offer' i] button[aria-label*='close' i]",
    "[class*='offer' i] button[class*='close' i]",
    "[class*='banner' i] button[aria-label*='close' i]",
)


logger = logging.getLogger(__name__)
BACKEND_DIR = Path(__file__).resolve().parent.parent

HOST_VALIDATION_CACHE_TTL_S = 60.0
HOST_VALIDATION_CACHE_MAX_ENTRIES = 512

_LAST_PLAYWRIGHT_RUNTIME_STATUS: dict[str, object] = {
    "checked": False,
    "available": False,
}
_ACTIVE_BROWSER_SESSIONS = 0


def get_active_browser_sessions() -> int:
    """Return the count of currently open Playwright BrowserSession instances."""
    return _ACTIVE_BROWSER_SESSIONS


def get_process_memory_mb() -> float | None:
    """Return current process RSS memory in MiB when available on the host OS."""
    proc_status = Path("/proc/self/status")
    if proc_status.is_file():
        with suppress(Exception):
            for line in proc_status.read_text(encoding="utf-8").splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return round(int(parts[1]) / 1024.0, 1)
    with suppress(Exception):
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        divisor = 1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0
        return round(usage / divisor, 1)
    return None


def get_playwright_runtime_status() -> dict[str, object]:
    """Return the most recent FastAPI startup Playwright verification snapshot."""
    return dict(_LAST_PLAYWRIGHT_RUNTIME_STATUS)


def get_chromium_launch_args() -> list[str]:
    """Return container-safe Chromium launch flags, respecting SCRAPER_CHROMIUM_ARGS."""
    raw_args = os.getenv("SCRAPER_CHROMIUM_ARGS", "").strip()
    if raw_args:
        return shlex.split(raw_args)
    if sys.platform.startswith("linux"):
        return [
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-default-apps",
            "--disable-sync",
            "--metrics-recording-only",
            "--mute-audio",
            "--no-first-run",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
        ]
    return []


def _configure_playwright_browsers_path() -> str | None:
    """Resolve PLAYWRIGHT_BROWSERS_PATH dynamically without hardcoding browser revisions.

    Respects an already configured PLAYWRIGHT_BROWSERS_PATH (e.g. /opt/render/project/src/.playwright-browsers,
    /ms-playwright in Docker, or 0). Falls back to a project-local .playwright-browsers/.playwright
    directory or package-local .local-browsers when present.
    """
    configured = os.getenv("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if configured:
        if (
            configured.startswith("/opt/render/")
            and not Path(configured).is_dir()
            and Path("/ms-playwright").is_dir()
        ):
            logger.warning(
                "PLAYWRIGHT_BROWSERS_PATH=%r does not exist in container; falling back to /ms-playwright",
                configured,
            )
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = "/ms-playwright"
            return "/ms-playwright"
        return configured

    for candidate in (
        BACKEND_DIR / ".playwright-browsers",
        BACKEND_DIR.parent / ".playwright-browsers",
        BACKEND_DIR / ".playwright",
        BACKEND_DIR.parent / ".playwright",
        Path("/ms-playwright"),
    ):
        if candidate.is_dir():
            resolved = str(candidate)
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = resolved
            return resolved

    with suppress(Exception):
        import playwright as _pw_pkg

        local_browsers = (
            Path(_pw_pkg.__file__).resolve().parent / "driver" / "package" / ".local-browsers"
        )
        if local_browsers.is_dir():
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = "0"
            return "0"
    return None


def resolve_playwright_cache_dir(executable_path: str | None = None) -> str:
    """Return the resolved Playwright browser cache directory for diagnostics."""
    configured = os.getenv("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if configured == "0":
        with suppress(Exception):
            import playwright as _pw_pkg

            return str(
                Path(_pw_pkg.__file__).resolve().parent / "driver" / "package" / ".local-browsers"
            )
        return "0"
    if configured:
        return os.path.abspath(configured)
    if executable_path:
        for parent in Path(executable_path).resolve().parents:
            if parent.name.startswith(("chromium-", "chromium_headless_shell-")):
                return str(parent.parent)
    if sys.platform.startswith("win"):
        base = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return str(Path(base) / "ms-playwright")
    if sys.platform == "darwin":
        return str(Path.home() / "Library" / "Caches" / "ms-playwright")
    xdg_cache = os.getenv("XDG_CACHE_HOME", "").strip() or str(Path.home() / ".cache")
    return str(Path(xdg_cache) / "ms-playwright")


async def verify_playwright_runtime() -> dict[str, object]:
    """Verify Playwright paths and run a real headless Chromium launch against https://example.com."""
    global _LAST_PLAYWRIGHT_RUNTIME_STATUS
    import importlib.metadata

    browsers_path = _configure_playwright_browsers_path()
    configured_env = browsers_path or os.getenv("PLAYWRIGHT_BROWSERS_PATH") or "(default)"
    python_executable = sys.executable
    cwd = os.getcwd()
    try:
        pw_version = importlib.metadata.version("playwright")
    except Exception:
        pw_version = "unknown"

    exe_override = os.getenv("SCRAPER_CHROMIUM_EXECUTABLE_PATH", "").strip() or None
    pw: Playwright | None = None
    try:
        pw = await async_playwright().start()
        exe_path = exe_override or pw.chromium.executable_path
        cache_dir = resolve_playwright_cache_dir(exe_path)
        cache_path = Path(cache_dir)
        exe_exists = bool(exe_path and os.path.isfile(exe_path))
        exe_accessible = bool(exe_exists and os.access(exe_path, os.X_OK))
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

        launch_ok = False
        browser_closed = False
        chromium_version: str | None = None
        example_title: str | None = None
        error_detail: str | None = None

        if not exe_exists or not exe_accessible:
            launch_result = (
                f"FAILED (executable missing or not executable at {exe_path!r})"
            )
            error_detail = launch_result
        else:
            browser: Browser | None = None
            context: BrowserContext | None = None
            try:
                launch_kwargs: dict[str, object] = {
                    "headless": True,
                    "handle_sigint": False,
                    "handle_sigterm": False,
                    "handle_sighup": False,
                }
                launch_args = get_chromium_launch_args()
                if launch_args:
                    launch_kwargs["args"] = launch_args
                if exe_override:
                    launch_kwargs["executable_path"] = exe_override

                browser = await pw.chromium.launch(**launch_kwargs)  # type: ignore[arg-type]
                chromium_version = browser.version
                context = await browser.new_context(viewport={"width": 1280, "height": 720})
                page = await context.new_page()
                await page.goto(
                    "https://example.com",
                    wait_until="domcontentloaded",
                    timeout=10000,
                )
                example_title = await page.title()
                await context.close()
                context = None
                await browser.close()
                browser = None
                browser_closed = True
                launch_ok = True
                launch_result = (
                    f"SUCCESS (chromium={chromium_version}, title={example_title!r}, closed=True)"
                )
            except Exception as exc:
                launch_ok = False
                error_detail = f"{type(exc).__name__}: {exc}"
                launch_result = f"FAILED ({error_detail})"
            finally:
                if context is not None:
                    with suppress(Exception):
                        await context.close()
                if browser is not None:
                    with suppress(Exception):
                        await browser.close()
                        browser_closed = True

        available = bool(exe_exists and exe_accessible and launch_ok and browser_closed)
        info: dict[str, object] = {
            "checked": True,
            "available": available,
            "python_executable": python_executable,
            "cwd": cwd,
            "playwright_version": pw_version,
            "browsers_path": configured_env,
            "cache_dir": cache_dir,
            "executable_path": exe_path,
            "executable_exists": exe_exists,
            "executable_accessible": exe_accessible,
            "chromium_dirs": chromium_dirs,
            "headless_shell_dirs": headless_shell_dirs,
            "headless_shell_exists": headless_shell_exists,
            "chromium_version": chromium_version,
            "launch_ok": launch_ok,
            "launch_result": launch_result,
            "test_url": "https://example.com",
            "test_page_title": example_title,
            "browser_closed": browser_closed,
        }
        if error_detail:
            info["error"] = error_detail

        if not available:
            logger.error(
                "Playwright startup verification FAILED (browser_available=False): "
                "playwright_version=%s python_executable=%s cwd=%s PLAYWRIGHT_BROWSERS_PATH=%s "
                "cache_dir=%s executable_path=%s executable_exists=%s executable_accessible=%s "
                "headless_shell_exists=%s headless_shell_dirs=%s launch_result=%s",
                pw_version,
                python_executable,
                cwd,
                configured_env,
                cache_dir,
                exe_path,
                exe_exists,
                exe_accessible,
                headless_shell_exists,
                headless_shell_dirs,
                launch_result,
            )
        else:
            logger.info(
                "Playwright startup verification PASSED (browser_available=True): "
                "playwright_version=%s python_executable=%s cwd=%s PLAYWRIGHT_BROWSERS_PATH=%s "
                "cache_dir=%s executable_path=%s executable_exists=%s executable_accessible=%s "
                "headless_shell_exists=%s headless_shell_dirs=%s launch_result=%s test_page_title=%r",
                pw_version,
                python_executable,
                cwd,
                configured_env,
                cache_dir,
                exe_path,
                exe_exists,
                exe_accessible,
                headless_shell_exists,
                headless_shell_dirs,
                launch_result,
                example_title,
            )
        _LAST_PLAYWRIGHT_RUNTIME_STATUS = dict(info)
        return info
    except Exception as exc:
        launch_result = f"FAILED ({type(exc).__name__}: {exc})"
        logger.exception(
            "Playwright startup verification FAILED (browser_available=False): "
            "playwright_version=%s python_executable=%s cwd=%s PLAYWRIGHT_BROWSERS_PATH=%s error=%s",
            pw_version,
            python_executable,
            cwd,
            configured_env,
            exc,
        )
        info = {
            "checked": True,
            "available": False,
            "python_executable": python_executable,
            "cwd": cwd,
            "playwright_version": pw_version,
            "browsers_path": configured_env,
            "cache_dir": resolve_playwright_cache_dir(),
            "executable_path": exe_override,
            "executable_exists": False,
            "executable_accessible": False,
            "headless_shell_dirs": [],
            "headless_shell_exists": False,
            "launch_ok": False,
            "launch_result": launch_result,
            "test_url": "https://example.com",
            "test_page_title": None,
            "browser_closed": False,
            "error": str(exc),
        }
        _LAST_PLAYWRIGHT_RUNTIME_STATUS = dict(info)
        return info
    finally:
        if pw is not None:
            with suppress(Exception):
                await pw.stop()


def _build_desktop_user_agent(browser: Browser) -> str:
    """Build a standard desktop Chrome User-Agent matching the launched browser major version."""
    raw_version = getattr(browser, "version", "") or ""
    major = raw_version.split(".", 1)[0] if raw_version else ""
    chrome_major = major if major.isdigit() else "131"
    return (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{chrome_major}.0.0.0 Safari/537.36"
    )


class BrowserSession:
    """Async context manager managing a Playwright Chromium browser session."""

    def __init__(
        self,
        headless: bool = True,
        viewport_width: int = 1440,
        viewport_height: int = 900,
        allow_private_urls: bool = False,
        user_agent: str | None = None,
        default_timeout_ms: int | None = None,
        handle_signals: bool = False,
    ) -> None:
        self.headless = headless
        self.viewport_width = viewport_width
        self.viewport_height = viewport_height
        self.allow_private_urls = allow_private_urls
        self.user_agent = user_agent
        self.default_timeout_ms = default_timeout_ms
        self.handle_signals = handle_signals
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self.page: Page | None = None
        self._host_validation_cache: dict[tuple[str, int], tuple[float, str | None]] = {}
        self._inflight_host_checks: dict[tuple[str, int], asyncio.Task[str | None]] = {}
        self.last_blocked_error: str | None = None
        self._closing: bool = False
        self.browser_disconnected: bool = False
        self.page_crashed: bool = False
        self.crash_reason: str | None = None

    async def _launch_browser(self) -> Browser:
        """Launch Playwright Chromium with container-safe flags and explicit failure diagnostics."""
        assert self._playwright is not None
        launch_args = get_chromium_launch_args()

        executable_path = os.getenv("SCRAPER_CHROMIUM_EXECUTABLE_PATH", "").strip() or None
        launch_kwargs: dict[str, object] = {
            "headless": self.headless,
            "handle_sigint": self.handle_signals,
            "handle_sigterm": self.handle_signals,
            "handle_sighup": self.handle_signals,
        }
        if launch_args:
            launch_kwargs["args"] = launch_args
        if executable_path:
            launch_kwargs["executable_path"] = executable_path

        try:
            return await self._playwright.chromium.launch(**launch_kwargs)  # type: ignore[arg-type]
        except Exception as exc:
            expected_exe = executable_path or self._playwright.chromium.executable_path
            logger.exception(
                "Playwright Chromium launch failed (PLAYWRIGHT_BROWSERS_PATH=%r, cache_dir=%r, expected_executable=%r, executable_exists=%s, headless=%s): %s",
                os.getenv("PLAYWRIGHT_BROWSERS_PATH"),
                resolve_playwright_cache_dir(expected_exe),
                expected_exe,
                bool(expected_exe and os.path.isfile(expected_exe)),
                self.headless,
                exc,
            )
            raise

    async def _validate_host_cached(self, req_url: str, host_key: tuple[str, int]) -> str | None:
        """Validate a parsed HTTP/HTTPS URL once per host/port within the session TTL."""
        now = time.monotonic()
        cached = self._host_validation_cache.get(host_key)
        if cached is not None:
            expires_at, err_msg = cached
            if now < expires_at:
                return err_msg
            self._host_validation_cache.pop(host_key, None)

        task = self._inflight_host_checks.get(host_key)
        if task is None:
            async def _check() -> str | None:
                try:
                    await asyncio.to_thread(
                        validate_http_url,
                        req_url,
                        allow_private=self.allow_private_urls,
                    )
                    err_msg: str | None = None
                except ValueError as exc:
                    err_msg = str(exc)

                if len(self._host_validation_cache) >= HOST_VALIDATION_CACHE_MAX_ENTRIES:
                    self._host_validation_cache.clear()
                self._host_validation_cache[host_key] = (
                    time.monotonic() + HOST_VALIDATION_CACHE_TTL_S,
                    err_msg,
                )
                return err_msg

            task = asyncio.create_task(_check())
            self._inflight_host_checks[host_key] = task

        try:
            return await asyncio.shield(task)
        finally:
            if task.done() and self._inflight_host_checks.get(host_key) is task:
                self._inflight_host_checks.pop(host_key, None)

    async def _guard_network_route(self, route: Route) -> None:
        """Validate every outbound browser network request (documents and subresources) against SSRF."""
        if self._closing:
            with suppress(Exception):
                await route.abort("aborted")
            return
        req_url = route.request.url
        scheme = req_url.split(":", 1)[0].lower() if ":" in req_url else ""
        if scheme in {"data", "blob", "about"}:
            with suppress(Exception):
                await route.continue_()
            return

        parsed = urlparse(req_url)
        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        except ValueError:
            port = None

        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or not parsed.hostname
            or port is None
        ):
            if (
                route.request.is_navigation_request()
                and self.page is not None
                and route.request.frame == self.page.main_frame
            ):
                self.last_blocked_error = f"Blocked invalid URL '{req_url}'."
            with suppress(Exception):
                await route.abort("blockedbyclient")
            return

        host_key = (parsed.hostname.lower().rstrip("."), port)
        err_msg = await self._validate_host_cached(req_url, host_key)
        if err_msg is not None:
            if (
                route.request.is_navigation_request()
                and self.page is not None
                and route.request.frame == self.page.main_frame
            ):
                self.last_blocked_error = err_msg
            with suppress(Exception):
                await route.abort("blockedbyclient")
            return

        with suppress(Exception):
            await route.continue_()

    def _attach_lifecycle_listeners(self, page: Page) -> None:
        """Track unexpected browser disconnects or page crashes distinct from intentional shutdown."""
        def _on_page_crash(*_args: object) -> None:
            if not self._closing:
                self.page_crashed = True
                self.crash_reason = "Page renderer process crashed."

        with suppress(Exception):
            page.on("crash", _on_page_crash)

    async def reset_page(self) -> Page:
        """Replace a closed or wedged page within the same context while keeping the SSRF guard."""
        if self.browser_disconnected or self._browser is None or not self._browser.is_connected():
            raise RuntimeError(self.crash_reason or "Browser disconnected unexpectedly.")

        async def _create_context() -> BrowserContext:
            assert self._browser is not None
            resolved_user_agent = self.user_agent or _build_desktop_user_agent(self._browser)
            ctx = await self._browser.new_context(
                viewport={"width": self.viewport_width, "height": self.viewport_height},
                user_agent=resolved_user_agent,
                locale="en-US",
            )
            if self.default_timeout_ms is not None:
                ctx.set_default_timeout(self.default_timeout_ms)
                ctx.set_default_navigation_timeout(self.default_timeout_ms)
            return ctx

        if self._context is None:
            self._context = await _create_context()
        if self.page is not None and not self.page.is_closed():
            with suppress(Exception):
                await self.page.unroute_all(behavior="ignoreErrors")
            with suppress(Exception):
                await self.page.close()
        try:
            self.page = await self._context.new_page()
        except Exception:
            if not self._browser.is_connected():
                raise
            with suppress(Exception):
                await self._context.close()
            self._context = await _create_context()
            self.page = await self._context.new_page()
        self._attach_lifecycle_listeners(self.page)
        if not self.allow_private_urls:
            await self.page.route("**/*", self._guard_network_route)
        return self.page

    async def __aenter__(self) -> BrowserSession:
        global _ACTIVE_BROWSER_SESSIONS
        self._closing = False
        self.browser_disconnected = False
        self.page_crashed = False
        self.crash_reason = None
        _configure_playwright_browsers_path()
        _ACTIVE_BROWSER_SESSIONS += 1
        self._counted_active = True
        try:
            self._playwright = await async_playwright().start()
            self._browser = await self._launch_browser()

            def _on_browser_disconnected(*_args: object) -> None:
                if not self._closing:
                    self.browser_disconnected = True
                    if not self.crash_reason:
                        self.crash_reason = "Browser disconnected unexpectedly."

            with suppress(Exception):
                self._browser.on("disconnected", _on_browser_disconnected)

            resolved_user_agent = self.user_agent or _build_desktop_user_agent(self._browser)
            self._context = await self._browser.new_context(
                viewport={"width": self.viewport_width, "height": self.viewport_height},
                user_agent=resolved_user_agent,
                locale="en-US",
            )

            def _on_context_close(*_args: object) -> None:
                if not self._closing:
                    self.page_crashed = True
                    if not self.crash_reason:
                        self.crash_reason = "Browser context closed unexpectedly."

            with suppress(Exception):
                self._context.on("close", _on_context_close)

            if self.default_timeout_ms is not None:
                self._context.set_default_timeout(self.default_timeout_ms)
                self._context.set_default_navigation_timeout(self.default_timeout_ms)
            self.page = await self._context.new_page()
            self._attach_lifecycle_listeners(self.page)
            if not self.allow_private_urls:
                await self.page.route("**/*", self._guard_network_route)
            return self
        except BaseException:
            await self.__aexit__(None, None, None)
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        global _ACTIVE_BROWSER_SESSIONS
        self._closing = True
        inflight_tasks = list(self._inflight_host_checks.values())
        self._inflight_host_checks.clear()
        for task in inflight_tasks:
            task.cancel()
        if inflight_tasks:
            with suppress(BaseException):
                await asyncio.gather(*inflight_tasks, return_exceptions=True)

        page = self.page
        context = self._context
        browser = self._browser
        playwright = self._playwright
        self.page = None
        self._context = None
        self._browser = None
        self._playwright = None

        try:
            if page is not None:
                with suppress(BaseException):
                    await asyncio.wait_for(page.unroute_all(behavior="ignoreErrors"), timeout=2.0)
                with suppress(BaseException):
                    if not page.is_closed():
                        await asyncio.wait_for(page.close(), timeout=3.0)
            if context is not None:
                try:
                    await asyncio.wait_for(context.close(), timeout=4.0)
                except BaseException as exc:
                    logger.warning("Playwright context close did not finish cleanly: %s", exc)
            if browser is not None:
                try:
                    await asyncio.wait_for(browser.close(), timeout=5.0)
                except BaseException as exc:
                    logger.warning("Playwright browser close did not finish cleanly: %s", exc)
            if playwright is not None:
                try:
                    await asyncio.wait_for(playwright.stop(), timeout=5.0)
                except BaseException as exc:
                    logger.warning("Playwright driver stop did not finish cleanly: %s", exc)
        finally:
            if getattr(self, "_counted_active", False):
                self._counted_active = False
                _ACTIVE_BROWSER_SESSIONS = max(0, _ACTIVE_BROWSER_SESSIONS - 1)


async def navigate_to_url(
    page: Page,
    url: str,
    timeout_ms: int = DEFAULT_NAVIGATION_TIMEOUT_MS,
    *,
    allow_private_urls: bool = False,
    dom_wait_ms: int = DEFAULT_DOM_WAIT_MS,
    init_wait_ms: int = DEFAULT_PAGE_INIT_WAIT_MS,
) -> Response | None:
    """Navigate with commit semantics, validate redirects/response, and allow bounded DOM init."""
    validate_http_url(url, allow_private=allow_private_urls)
    response = await page.goto(
        url,
        wait_until="commit",
        timeout=timeout_ms,
    )

    landed_url = page.url or ""
    if landed_url.startswith("chrome-error://"):
        raise RuntimeError(f"Navigation failed with browser error page for '{url}'.")
    if landed_url.startswith(("http://", "https://")):
        validate_http_url(landed_url, allow_private=allow_private_urls)
    elif response is None:
        raise RuntimeError(f"Navigation produced no valid HTTP response for '{url}'.")

    bounded_dom_wait = min(timeout_ms, max(0, dom_wait_ms))
    if bounded_dom_wait > 0:
        with suppress(PlaywrightTimeoutError):
            await page.wait_for_load_state("domcontentloaded", timeout=bounded_dom_wait)

    bounded_init_wait = min(timeout_ms, max(0, init_wait_ms))
    if bounded_init_wait > 0:
        await page.wait_for_timeout(bounded_init_wait)

    return response


async def _click_first_visible(page: Page, selectors: tuple[str, ...]) -> bool:
    """Click the first visible button matching any selector across main page or child frames."""
    targets = [page, *page.frames]
    for target in targets:
        for selector in selectors:
            locator = target.locator(selector).first
            with suppress(Exception):
                if await locator.is_visible(timeout=350):
                    await locator.click(timeout=1000)
                    await page.wait_for_timeout(300)
                    return True
    return False


async def _close_floating_promo_drawer(page: Page) -> bool:
    """Close a fixed/floating promotional overlay using its visible close control."""
    with suppress(Exception):
        closed = await page.evaluate(
            """
            () => {
                const closeRe = /^(close|dismiss|×|✕|✖)$/i;
                const fixedEls = Array.from(document.querySelectorAll('div, aside, section')).filter((el) => {
                    const style = window.getComputedStyle(el);
                    if (style.position !== 'fixed' || style.display === 'none' || style.visibility === 'hidden') {
                        return false;
                    }
                    const rect = el.getBoundingClientRect();
                    return rect.width > 120 && rect.height > 120 && rect.width < window.innerWidth * 0.9;
                });
                for (const container of fixedEls) {
                    const buttons = Array.from(container.querySelectorAll('button, [role="button"]'));
                    for (const btn of buttons) {
                        const aria = (btn.getAttribute('aria-label') || '').trim();
                        const title = (btn.getAttribute('title') || '').trim();
                        const text = (btn.textContent || '').trim();
                        if (/close|dismiss/i.test(aria) || /close|dismiss/i.test(title) || closeRe.test(text)) {
                            const rect = btn.getBoundingClientRect();
                            if (rect.width > 0 && rect.height > 0) {
                                btn.click();
                                return true;
                            }
                        }
                    }
                }
                return false;
            }
            """
        )
        if closed:
            await page.wait_for_timeout(300)
            return True
    return False


async def dismiss_popups(page: Page) -> None:
    """Best-effort dismissal of cookie dialogs (preferring reject/essential) and promo overlays."""
    await _click_first_visible(page, COOKIE_REJECT_OR_ESSENTIAL_SELECTORS)
    if not await _click_first_visible(page, PROMO_CLOSE_SELECTORS):
        await _close_floating_promo_drawer(page)


LOAD_MORE_SELECTORS: tuple[str, ...] = (
    "button:has-text('Load more')",
    "button:has-text('Load More')",
    "button:has-text('Show more')",
    "button:has-text('Show More')",
    "button:has-text('View more')",
    "a[role='button']:has-text('Load more')",
    "a[role='button']:has-text('Show more')",
    "button[aria-label*='load more' i]",
    "button[aria-label*='show more' i]",
)

NEXT_PAGE_SELECTORS: tuple[str, ...] = (
    "a[rel='next']",
    "nav[aria-label*='pagination' i] a:has-text('Next')",
    "nav[aria-label*='pagination' i] button:has-text('Next')",
    "[class*='pagination' i] a:has-text('Next')",
    "[class*='pagination' i] button:has-text('Next')",
    "a[aria-label*='Next page' i]",
    "button[aria-label*='Next page' i]",
    "a:has-text('Next page')",
    "button:has-text('Next page')",
    "a:has-text('Next')",
    "button:has-text('Next')",
)


async def click_load_more_buttons(
    page: Page,
    max_clicks: int = 5,
    wait_ms: int = 1000,
) -> int:
    """Click visible enabled Load More / Show More controls until exhausted or limit reached."""
    clicks = 0
    for _ in range(max_clicks):
        before_sig = await page.evaluate(
            "() => [Math.max(document.body.scrollHeight, document.documentElement.scrollHeight), document.body.innerText.length]"
        )
        clicked = False
        for selector in LOAD_MORE_SELECTORS:
            locator = page.locator(selector).first
            with suppress(Exception):
                if await locator.is_visible(timeout=300) and await locator.is_enabled(timeout=300):
                    await locator.scroll_into_view_if_needed(timeout=1500)
                    await locator.click(timeout=2000)
                    clicked = True
                    break
        if not clicked:
            break

        if wait_ms > 0:
            await page.wait_for_timeout(wait_ms)
        with suppress(PlaywrightTimeoutError):
            await page.wait_for_load_state("networkidle", timeout=4000)

        after_sig = await page.evaluate(
            "() => [Math.max(document.body.scrollHeight, document.documentElement.scrollHeight), document.body.innerText.length]"
        )
        if after_sig[0] <= before_sig[0] and after_sig[1] <= before_sig[1]:
            break
        clicks += 1
    return clicks


async def find_next_page_target(
    page: Page,
    visited_urls: set[str],
    current_page_num: int,
) -> Locator | None:
    """Locate a safe, same-host Next-page or numbered pagination control."""
    base_host = (urlparse(page.url).hostname or "").lower()

    async def _is_valid_candidate(loc: Locator) -> bool:
        with suppress(Exception):
            if not await loc.is_visible(timeout=300) or not await loc.is_enabled(timeout=300):
                return False
            href = await loc.get_attribute("href")
            if href:
                resolved = urljoin(page.url, href)
                parsed = urlparse(resolved)
                if parsed.scheme not in {"http", "https"}:
                    return False
                if (parsed.hostname or "").lower() != base_host:
                    return False
                if resolved in visited_urls:
                    return False
            aria_disabled = await loc.get_attribute("aria-disabled")
            if aria_disabled and aria_disabled.lower() == "true":
                return False
            return True
        return False

    for selector in NEXT_PAGE_SELECTORS:
        locator = page.locator(selector).first
        if await _is_valid_candidate(locator):
            return locator

    next_label = str(current_page_num + 1)
    for container_sel in (
        "nav[aria-label*='pagination' i] a, nav[aria-label*='pagination' i] button",
        "[class*='pagination' i] a, [class*='pagination' i] button",
    ):
        candidates = page.locator(container_sel)
        with suppress(Exception):
            count = min(await candidates.count(), 25)
            for idx in range(count):
                cand = candidates.nth(idx)
                text = (await cand.inner_text(timeout=200)).strip()
                if text == next_label and await _is_valid_candidate(cand):
                    return cand

    return None
