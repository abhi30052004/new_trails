"""Monitoring orchestration, Playwright capture adapter, noise confirmation, and isolated scheduler."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
import traceback
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from io import BytesIO
from typing import Any
from urllib.parse import urlparse

from PIL import Image
from playwright.async_api import Page, TimeoutError as PlaywrightTimeoutError

from app.browser import BrowserSession, dismiss_popups, navigate_to_url
from app.capture import SKIPPED_LINK_EXTENSIONS, scroll_and_wait
from app.config import is_same_site, normalize_http_url
from app.journey_engine import JourneyBlockedError, assert_safe_page_state

from .analyzer import (
    analyze_semantic_dom_diff,
    analyze_visual_diff,
    classify_tier1,
    confirm_persistent_changes,
    compute_fingerprints,
    detect_layout_changes,
    detect_snapshot_changes,
    extract_dom_snapshot,
    extract_layout_metadata,
    generate_visual_diff_evidence,
    process_dom_snapshot,
    summarize_classifications,
)
from .storage import (
    CaptureMode,
    ChangedRegion,
    ChangeEvidenceRecord,
    ChangeEventRecord,
    MonitorCheckRecord,
    MonitorSettings,
    MonitorStorage,
    MonitorTarget,
    MonitorTargetConfig,
    PageSnapshotRecord,
    SemanticChange,
    SiteDiscoveryStatus,
    compute_next_run_iso,
    utc_now_iso,
)

logger = logging.getLogger(__name__)

DISABLE_ANIMATIONS_CSS = """
*, *::before, *::after {
    animation-duration: 0s !important;
    animation-delay: 0s !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0s !important;
    transition-delay: 0s !important;
    scroll-behavior: auto !important;
}
"""

LIVE_ELEMENTS_JS = """
() => {
    const out = [];
    const buildSelector = (el) => {
        const testId = el.getAttribute('data-testid');
        if (testId) return `${el.tagName.toLowerCase()}[data-testid="${testId}"]`;
        const prodId = el.getAttribute('data-product-id') || el.getAttribute('data-sku');
        if (prodId) return `${el.tagName.toLowerCase()}[data-product-id="${prodId}"]`;
        if (el.id && !/^(react-aria-|:r[0-9a-z]+:|ember\\d+|[0-9a-f]{8}-)/i.test(el.id)) {
            return `#${el.id}`;
        }
        const tag = el.tagName.toLowerCase();
        const cls = (typeof el.className === 'string' ? el.className : '')
            .split(/\\s+/).filter(Boolean).slice(0, 2).join('.');
        return cls ? `${tag}.${cls}` : tag;
    };
    const findParentComponent = (el) => {
        const compEl = el.parentElement
            ? el.parentElement.closest('header, nav, aside, main, section, footer, [role="navigation"], [role="banner"], [role="complementary"], [role="contentinfo"], [class*="filter" i], [class*="pagination" i], [class*="product-grid" i], [class*="sidebar" i]')
            : null;
        if (!compEl) return 'main_section:root';
        return buildSelector(compEl);
    };
    const nodes = document.querySelectorAll(
        'header, nav, aside, main, section, footer, form, img, canvas, svg, button, a[href], select, input, [role="tab"], [role="button"], [data-testid], [data-product-id], [data-sku], [class*="product" i], [class*="price" i], [class*="filter" i], [class*="pagination" i], h1, h2, h3'
    );
    const limit = Math.min(nodes.length, 400);
    for (let i = 0; i < limit; i++) {
        const el = nodes[i];
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        const visible = rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden' && parseFloat(style.opacity || '1') > 0;
        if (rect.width <= 0 || rect.height <= 0) continue;
        const stableId =
            el.getAttribute('data-testid') ||
            el.getAttribute('data-product-id') ||
            el.getAttribute('data-sku') ||
            el.id ||
            '';
        const tag = el.tagName.toLowerCase();
        out.push({
            tag: tag,
            kind: tag,
            element_type: el.getAttribute('role') || tag,
            selector: buildSelector(el),
            stable_id: stableId,
            visible: visible,
            parent_component: findParentComponent(el),
            href: el.getAttribute('href') || '',
            src: el.getAttribute('src') || el.getAttribute('data-src') || '',
            alt: el.getAttribute('alt') || '',
            text: (el.innerText || el.textContent || '').trim().slice(0, 140),
            bbox: [
                Math.max(0, Math.round(rect.left + window.scrollX)),
                Math.max(0, Math.round(rect.top + window.scrollY)),
                Math.round(rect.width),
                Math.round(rect.height),
            ],
        });
    }
    return out;
}
"""


@dataclass(slots=True)
class CapturedPageState:
    """Captured DOM HTML, live element bounding boxes, screenshot PNG, and page metadata."""

    url: str
    final_url: str
    page_title: str
    html: str
    screenshot_bytes: bytes
    screenshot_width: int
    screenshot_height: int
    live_elements: list[dict[str, Any]]
    captured_at: str
    viewport_screenshot_bytes: bytes | None = None
    has_overlay_or_fixed_state: bool = False


CaptureCallback = Callable[
    [MonitorTarget, MonitorSettings],
    Awaitable[tuple[CapturedPageState, Callable[[], Awaitable[CapturedPageState]] | None]],
]


async def _disable_page_animations(page: Page) -> None:
    """Disable CSS transitions/animations and pause Web Animations where practical."""
    with suppress(Exception):
        await page.add_style_tag(content=DISABLE_ANIMATIONS_CSS)
    with suppress(Exception):
        await page.evaluate(
            """
            () => {
                if (typeof document.getAnimations === 'function') {
                    for (const anim of document.getAnimations()) {
                        try { anim.pause(); } catch (_) {}
                    }
                }
            }
            """
        )


async def _read_page_state(page: Page, target_url: str) -> CapturedPageState:
    """Extract DOM HTML, live element coordinates, overlay state, and PNGs from an open page."""
    await assert_safe_page_state(page)
    page_title = await page.title()
    final_url = page.url
    html = await page.content()
    live_elements: list[dict[str, Any]] = []
    with suppress(Exception):
        live_elements = await page.evaluate(LIVE_ELEMENTS_JS)
    has_overlay = False
    with suppress(Exception):
        has_overlay = bool(
            await page.evaluate(
                """
                () => {
                    const els = document.querySelectorAll(
                        '[role="dialog"], [aria-modal="true"], [aria-expanded="true"], [class*="modal" i], [class*="dropdown" i], [class*="overlay" i]'
                    );
                    for (const el of els) {
                        const style = window.getComputedStyle(el);
                        if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') === 0) continue;
                        const rect = el.getBoundingClientRect();
                        if (rect.width <= 0 || rect.height <= 0) continue;
                        if (
                            el.getAttribute('aria-modal') === 'true' ||
                            el.getAttribute('role') === 'dialog' ||
                            el.getAttribute('aria-expanded') === 'true' ||
                            style.position === 'fixed'
                        ) {
                            return true;
                        }
                    }
                    return false;
                }
                """
            )
        )
    viewport_bytes = await page.screenshot(full_page=False, type="png")
    screenshot_bytes = await page.screenshot(full_page=True, type="png")
    with Image.open(BytesIO(screenshot_bytes)) as im:
        width, height = im.width, im.height
    return CapturedPageState(
        url=target_url,
        final_url=final_url,
        page_title=page_title,
        html=html,
        screenshot_bytes=screenshot_bytes,
        screenshot_width=width,
        screenshot_height=height,
        live_elements=live_elements,
        captured_at=utc_now_iso(),
        viewport_screenshot_bytes=viewport_bytes,
        has_overlay_or_fixed_state=has_overlay,
    )


async def _capture_and_evaluate_with_playwright(
    target: MonitorTarget,
    settings: MonitorSettings,
    *,
    has_baseline: bool,
    baseline_fp: Any | None,
    baseline_dom: dict[str, Any] | None,
    baseline_png: bytes | None,
) -> dict[str, Any]:
    """Run capture + optional same-session noise confirmation inside one BrowserSession."""
    allow_private = (
        settings.allow_private_urls
        if target.allow_private_urls is None
        else target.allow_private_urls
    )
    overall_timeout_s = max(15.0, (target.timeout_ms / 1000.0) * 3.0)

    async def _run() -> dict[str, Any]:
        async with BrowserSession(
            headless=settings.default_headless,
            viewport_width=target.viewport_width,
            viewport_height=target.viewport_height,
            allow_private_urls=allow_private,
            default_timeout_ms=target.timeout_ms,
        ) as session:
            assert session.page is not None
            page = session.page

            await navigate_to_url(
                page,
                target.url,
                timeout_ms=target.timeout_ms,
                allow_private_urls=allow_private,
                dom_wait_ms=settings.default_dom_wait_ms,
                init_wait_ms=settings.default_page_init_wait_ms,
            )
            await assert_safe_page_state(page)
            await dismiss_popups(page)

            if target.disable_animations:
                await _disable_page_animations(page)

            if target.wait_after_load_ms > 0:
                await page.wait_for_timeout(target.wait_after_load_ms)
                await dismiss_popups(page)

            if target.scroll_to_load:
                await scroll_and_wait(page)
                if target.disable_animations:
                    await _disable_page_animations(page)

            with suppress(PlaywrightTimeoutError):
                await page.wait_for_load_state("networkidle", timeout=4000)

            initial_state = await _read_page_state(page, target.url)
            initial_snapshot = extract_dom_snapshot(
                initial_state.html,
                url=initial_state.final_url,
                page_title=initial_state.page_title,
                live_elements=initial_state.live_elements,
            )
            initial_fp = compute_fingerprints(initial_snapshot, initial_state.screenshot_bytes)

            if not has_baseline or baseline_fp is None:
                return {
                    "state": initial_state,
                    "snapshot": initial_snapshot,
                    "fingerprints": initial_fp,
                    "confirm_state": None,
                    "confirm_snapshot": None,
                }

            tier1 = classify_tier1(
                baseline_fp,
                initial_fp,
                phash_threshold=settings.phash_threshold,
            )
            if tier1 == "no_change" or not target.confirm_noise:
                return {
                    "state": initial_state,
                    "snapshot": initial_snapshot,
                    "fingerprints": initial_fp,
                    "confirm_state": None,
                    "confirm_snapshot": None,
                }

            # Re-use the same Playwright session for noise confirmation after a brief wait.
            if target.noise_confirm_delay_ms > 0:
                await page.wait_for_timeout(target.noise_confirm_delay_ms)
            confirm_state = await _read_page_state(page, target.url)
            confirm_snapshot = extract_dom_snapshot(
                confirm_state.html,
                url=confirm_state.final_url,
                page_title=confirm_state.page_title,
                live_elements=confirm_state.live_elements,
            )
            return {
                "state": initial_state,
                "snapshot": initial_snapshot,
                "fingerprints": initial_fp,
                "confirm_state": confirm_state,
                "confirm_snapshot": confirm_snapshot,
            }

    return await asyncio.wait_for(_run(), timeout=overall_timeout_s)


def _run_playwright_in_proactor(
    target: MonitorTarget,
    settings: MonitorSettings,
    has_baseline: bool,
    baseline_fp: Any | None,
    baseline_dom: dict[str, Any] | None,
    baseline_png: bytes | None,
) -> dict[str, Any]:
    """Run Playwright inside a Windows ProactorEventLoop when caller runs on SelectorEventLoop."""
    return asyncio.run(
        _capture_and_evaluate_with_playwright(
            target,
            settings,
            has_baseline=has_baseline,
            baseline_fp=baseline_fp,
            baseline_dom=baseline_dom,
            baseline_png=baseline_png,
        ),
        loop_factory=asyncio.ProactorEventLoop,
    )


async def _extract_normalized_internal_links(page: Page, base_host: str) -> list[str]:
    """Extract normalized internal HTTP/HTTPS page URLs from the rendered DOM."""
    try:
        hrefs: list[str] = await page.evaluate(
            """
            () => Array.from(document.querySelectorAll('a[href]'))
                .filter((a) => !a.hasAttribute('download'))
                .map((a) => a.href)
            """
        )
    except Exception:
        return []

    links: list[str] = []
    seen: set[str] = set()
    for href in hrefs:
        normalized = normalize_http_url(href)
        if not normalized or normalized in seen:
            continue
        parsed = urlparse(normalized)
        if parsed.path.lower().endswith(SKIPPED_LINK_EXTENSIONS):
            continue
        if not is_same_site(parsed.hostname or "", base_host):
            continue
        seen.add(normalized)
        links.append(normalized)
    return links


def _classify_navigation_error(
    exc: BaseException,
    *,
    blocked_reason: str | None = None,
) -> tuple[str, bool]:
    """Classify a navigation/page-init exception into a clear reason and whether retry is useful."""
    msg = str(exc).strip() or type(exc).__name__
    lowered = msg.lower()

    if isinstance(exc, JourneyBlockedError) or blocked_reason is not None or any(
        marker in msg
        for marker in (
            "ERR_BLOCKED_BY_CLIENT",
            "Blocked host",
            "Blocked IP",
            "disallowed IP",
            "Unsupported URL scheme",
            "Blocked invalid URL",
        )
    ):
        detail = blocked_reason or msg
        return f"Blocked request: {detail}", False

    if isinstance(exc, (PlaywrightTimeoutError, TimeoutError)) or "timeout" in lowered:
        return f"Navigation timeout: {msg}", True

    if any(
        marker in msg
        for marker in (
            "ERR_NAME_NOT_RESOLVED",
            "ERR_NAME_RESOLUTION_FAILED",
            "Could not resolve hostname",
            "gaierror",
        )
    ):
        return f"DNS error: {msg}", True

    if any(
        marker in lowered
        for marker in (
            "err_cert_",
            "err_ssl_",
            "ssl error",
            "certificate",
        )
    ):
        return f"SSL error: {msg}", False

    if any(
        marker in msg
        for marker in (
            "ERR_HTTP_RESPONSE_CODE_FAILURE",
            "ERR_INVALID_RESPONSE",
            "ERR_EMPTY_RESPONSE",
            "HTTP ",
        )
    ):
        return f"HTTP error: {msg}", "ERR_EMPTY_RESPONSE" in msg

    return f"Navigation error: {msg}", True


async def _ensure_accessible_document(page: Page, *, dom_wait_ms: int) -> None:
    """Verify document accessibility and wait boundedly for usable DOM content without blocking on assets."""
    await assert_safe_page_state(page)
    if dom_wait_ms > 0:
        with suppress(PlaywrightTimeoutError):
            await page.wait_for_function(
                "() => Boolean(document.body && (document.body.innerText.trim().length > 0 || document.querySelectorAll('a[href]').length > 0))",
                timeout=dom_wait_ms,
            )
    has_body = False
    with suppress(Exception):
        has_body = bool(await page.evaluate("() => Boolean(document.body)"))
    if not has_body:
        raise RuntimeError(f"Document body is not accessible at {page.url}.")


async def _discover_site_with_playwright(
    base_url: str,
    *,
    max_pages: int,
    settings: MonitorSettings,
    allow_private_urls: bool,
    retry_urls: list[tuple[str, int]] | None = None,
) -> list[dict[str, Any]]:
    """Breadth-first Playwright crawl discovering accessible internal pages on the site domain."""
    start_norm = normalize_http_url(base_url) or base_url
    base_host = (urlparse(start_norm).hostname or "").lower()
    timeout_ms = settings.default_timeout_ms
    dom_wait_ms = settings.default_dom_wait_ms
    init_wait_ms = settings.default_page_init_wait_ms
    max_nav_attempts = min(2, settings.discovery_max_attempts)
    overall_timeout_s = max(
        30.0,
        max_pages * max(10.0, (timeout_ms / 1000.0) * max_nav_attempts),
    )

    async def _run() -> list[dict[str, Any]]:
        queue: deque[tuple[str, int]] = deque([(start_norm, 0)])
        queued: set[str] = {start_norm}
        for retry_url, retry_depth in retry_urls or ():
            retry_norm = normalize_http_url(retry_url) or retry_url
            retry_host = (urlparse(retry_norm).hostname or "").lower()
            if retry_norm not in queued and is_same_site(retry_host, base_host):
                queued.add(retry_norm)
                queue.append((retry_norm, max(0, retry_depth)))

        visited: set[str] = set()
        results: list[dict[str, Any]] = []
        accessible_count = 0
        attempts = 0
        max_attempts = max(max_pages * 3, max_pages + 10)

        async with BrowserSession(
            headless=settings.default_headless,
            viewport_width=settings.default_viewport_width,
            viewport_height=settings.default_viewport_height,
            allow_private_urls=allow_private_urls,
            default_timeout_ms=timeout_ms,
        ) as session:
            assert session.page is not None
            page = session.page

            while queue and accessible_count < max_pages and attempts < max_attempts:
                target_url, depth = queue.popleft()
                if target_url in visited:
                    continue
                visited.add(target_url)
                attempts += 1

                final_failure: dict[str, Any] | None = None
                for nav_attempt in range(1, max_nav_attempts + 1):
                    session.last_blocked_error = None
                    if page.is_closed():
                        page = await session.reset_page()
                    try:
                        response = await navigate_to_url(
                            page,
                            target_url,
                            timeout_ms=timeout_ms,
                            allow_private_urls=allow_private_urls,
                            dom_wait_ms=dom_wait_ms,
                            init_wait_ms=init_wait_ms,
                        )
                        http_status = response.status if response is not None else None
                        landed_norm = normalize_http_url(page.url) or page.url
                        landed_host = (urlparse(landed_norm).hostname or "").lower()
                        if not is_same_site(landed_host, base_host):
                            logger.info("Discovery skipped %s: redirected off-domain to %s", target_url, page.url)
                            final_failure = None
                            break
                        if landed_norm != target_url:
                            if landed_norm in visited:
                                final_failure = None
                                break
                            visited.add(landed_norm)

                        if http_status is not None and http_status >= 400:
                            is_transient_http = http_status >= 500 or http_status == 429
                            final_failure = {
                                "url": landed_norm,
                                "title": "",
                                "crawl_depth": depth,
                                "discovery_status": "failed",
                                "http_status": http_status,
                                "error_details": f"HTTP error: HTTP {http_status}",
                            }
                            if is_transient_http and nav_attempt < max_nav_attempts:
                                logger.warning(
                                    "Discovery transient HTTP %s for %s (attempt %d/%d); retrying",
                                    http_status,
                                    target_url,
                                    nav_attempt,
                                    max_nav_attempts,
                                )
                                continue
                            break

                        await _ensure_accessible_document(page, dom_wait_ms=dom_wait_ms)
                        with suppress(Exception):
                            await dismiss_popups(page)
                        if settings.default_wait_after_load_ms > 0:
                            await page.wait_for_timeout(min(settings.default_wait_after_load_ms, 500))

                        title = (await page.title()).strip()
                        results.append(
                            {
                                "url": landed_norm,
                                "title": title,
                                "crawl_depth": depth,
                                "discovery_status": "discovered",
                                "http_status": http_status,
                                "error_details": None,
                            }
                        )
                        accessible_count += 1
                        final_failure = None

                        if accessible_count < max_pages:
                            for link in await _extract_normalized_internal_links(page, base_host):
                                if link not in visited and link not in queued:
                                    queued.add(link)
                                    queue.append((link, depth + 1))
                        break
                    except Exception as exc:
                        error_details, should_retry = _classify_navigation_error(
                            exc,
                            blocked_reason=session.last_blocked_error,
                        )
                        final_failure = {
                            "url": target_url,
                            "title": "",
                            "crawl_depth": depth,
                            "discovery_status": "failed",
                            "http_status": None,
                            "error_details": error_details,
                        }
                        if should_retry and nav_attempt < max_nav_attempts:
                            logger.warning(
                                "Discovery attempt %d/%d failed for %s (%s); retrying",
                                nav_attempt,
                                max_nav_attempts,
                                target_url,
                                error_details,
                            )
                            page = await session.reset_page()
                            continue
                        logger.warning("Discovery failed for %s: %s", target_url, error_details)
                        break

                if final_failure is not None:
                    results.append(final_failure)

        return results

    return await asyncio.wait_for(_run(), timeout=overall_timeout_s)


def _run_discovery_in_proactor(
    base_url: str,
    max_pages: int,
    settings: MonitorSettings,
    allow_private_urls: bool,
    retry_urls: list[tuple[str, int]] | None = None,
) -> list[dict[str, Any]]:
    """Run Playwright site discovery inside a Windows ProactorEventLoop."""
    return asyncio.run(
        _discover_site_with_playwright(
            base_url,
            max_pages=max_pages,
            settings=settings,
            allow_private_urls=allow_private_urls,
            retry_urls=retry_urls,
        ),
        loop_factory=asyncio.ProactorEventLoop,
    )


class ChangeMonitorService:
    """Executes the full website change-detection pipeline for configured targets."""

    def __init__(
        self,
        storage: MonitorStorage | None = None,
        settings: MonitorSettings | None = None,
        *,
        capture_fn: CaptureCallback | None = None,
    ) -> None:
        self.settings = settings or (storage.settings if storage else MonitorSettings())
        self.storage = storage or MonitorStorage(self.settings)
        self.capture_fn = capture_fn
        self._target_locks: dict[tuple[int, str], asyncio.Lock] = {}
        self.active_targets: set[str] = set()

    def _get_target_lock(self, target_id: str) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        key = (loop_id, target_id)
        lock = self._target_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._target_locks[key] = lock
        return lock

    def register_target(self, config: MonitorTargetConfig) -> MonitorTarget:
        """Create or update a monitored website target."""
        return self.storage.upsert_target(config)

    async def _acquire_capture(
        self,
        target: MonitorTarget,
        *,
        has_baseline: bool,
        baseline_fp: Any | None,
        baseline_dom: dict[str, Any] | None,
        baseline_png: bytes | None,
    ) -> dict[str, Any]:
        if self.capture_fn is not None:
            initial_state, confirm_cb = await self.capture_fn(target, self.settings)
            initial_snapshot = extract_dom_snapshot(
                initial_state.html,
                url=initial_state.final_url,
                page_title=initial_state.page_title,
                live_elements=initial_state.live_elements,
            )
            initial_fp = compute_fingerprints(initial_snapshot, initial_state.screenshot_bytes)
            confirm_state = None
            confirm_snapshot = None
            if has_baseline and baseline_fp is not None and target.confirm_noise and confirm_cb is not None:
                tier1 = classify_tier1(
                    baseline_fp,
                    initial_fp,
                    phash_threshold=self.settings.phash_threshold,
                )
                if tier1 != "no_change":
                    if target.noise_confirm_delay_ms > 0:
                        await asyncio.sleep(target.noise_confirm_delay_ms / 1000.0)
                    confirm_state = await confirm_cb()
                    confirm_snapshot = extract_dom_snapshot(
                        confirm_state.html,
                        url=confirm_state.final_url,
                        page_title=confirm_state.page_title,
                        live_elements=confirm_state.live_elements,
                    )
            return {
                "state": initial_state,
                "snapshot": initial_snapshot,
                "fingerprints": initial_fp,
                "confirm_state": confirm_state,
                "confirm_snapshot": confirm_snapshot,
            }

        running_loop = asyncio.get_running_loop()
        if sys.platform == "win32" and not isinstance(running_loop, asyncio.ProactorEventLoop):
            return await asyncio.to_thread(
                _run_playwright_in_proactor,
                target,
                self.settings,
                has_baseline,
                baseline_fp,
                baseline_dom,
                baseline_png,
            )
        return await _capture_and_evaluate_with_playwright(
            target,
            self.settings,
            has_baseline=has_baseline,
            baseline_fp=baseline_fp,
            baseline_dom=baseline_dom,
            baseline_png=baseline_png,
        )

    async def run_check(self, target_id: str) -> MonitorCheckRecord:
        """Run a full monitoring check against a target without overlapping checks for the same target."""
        target = self.storage.get_target(target_id)
        if target is None:
            raise KeyError(f"Monitor target '{target_id}' not found.")

        async with self._get_target_lock(target_id):
            target = self.storage.get_target(target_id)
            if target is None:
                raise KeyError(f"Monitor target '{target_id}' not found.")
            self.active_targets.add(target_id)
            try:
                return await self._run_check_locked(target)
            finally:
                self.active_targets.discard(target_id)

    async def _run_check_locked(self, target: MonitorTarget) -> MonitorCheckRecord:
        target_id = target.target_id
        started = time.perf_counter()
        check_id = str(uuid.uuid4())
        checked_at = utc_now_iso()
        latest_version = self.storage.get_latest_version(target_id)
        prev_phase3_snap = self.storage.get_latest_page_snapshot(target_id)
        baseline_num = latest_version.version_number if latest_version else None

        try:
            baseline_dom = (
                self.storage.load_dom_snapshot(latest_version) if latest_version else None
            )
            baseline_png: bytes | None = None
            if latest_version is not None:
                with suppress(OSError):
                    baseline_png = self.storage.load_screenshot_bytes(latest_version)
            captured = await self._acquire_capture(
                target,
                has_baseline=latest_version is not None,
                baseline_fp=latest_version.fingerprints if latest_version else None,
                baseline_dom=baseline_dom,
                baseline_png=baseline_png,
            )
            state: CapturedPageState = captured["state"]
            snapshot: dict[str, Any] = captured["snapshot"]
            fingerprints = captured["fingerprints"]
            confirm_state: CapturedPageState | None = captured["confirm_state"]
            confirm_snapshot: dict[str, Any] | None = captured["confirm_snapshot"]

            if latest_version is None:
                saved_v1, _ = self.storage.save_version(
                    target_id=target_id,
                    url=target.url,
                    final_url=state.final_url,
                    page_title=state.page_title,
                    captured_at=state.captured_at,
                    fingerprints=fingerprints,
                    normalized_dom_payload=snapshot,
                    screenshot_bytes=state.screenshot_bytes,
                    screenshot_width=state.screenshot_width,
                    screenshot_height=state.screenshot_height,
                    change_classifications=[],
                    changed_regions=[],
                    change_summary={"baseline": True},
                )
                self._persist_phase3_and_detect_changes(
                    target,
                    state,
                    prev_phase3_snap,
                    current_screenshot_path=saved_v1.screenshot_path,
                )
                record = MonitorCheckRecord(
                    check_id=check_id,
                    target_id=target_id,
                    checked_at=checked_at,
                    duration_seconds=round(time.perf_counter() - started, 3),
                    status="baseline_saved",
                    baseline_version_number=None,
                    new_version_number=saved_v1.version_number,
                    url=target.url,
                    final_url=state.final_url,
                    page_title=state.page_title,
                    fingerprints=fingerprints,
                    tier1_decision="baseline",
                )
                return self._finalize_check(target, record)

            tier1 = classify_tier1(
                latest_version.fingerprints,
                fingerprints,
                phash_threshold=self.settings.phash_threshold,
            )

            if tier1 == "no_change":
                if prev_phase3_snap is None:
                    self._persist_phase3_and_detect_changes(
                        target,
                        state,
                        None,
                        current_screenshot_path=latest_version.screenshot_path,
                    )
                elif state.live_elements:
                    layout_only_diff = detect_layout_changes(
                        prev_phase3_snap,
                        {
                            "layout": extract_layout_metadata(
                                prev_phase3_snap.components,
                                prev_phase3_snap.entities,
                                state.live_elements,
                            )
                        },
                        position_threshold_px=self.settings.layout_position_threshold_px,
                        size_threshold_px=self.settings.layout_size_threshold_px,
                        major_shift_ratio=self.settings.layout_major_shift_ratio,
                    )
                    if layout_only_diff["has_layout_changes"]:
                        self._persist_phase3_and_detect_changes(
                            target,
                            state,
                            prev_phase3_snap,
                            prior_version_number=baseline_num,
                        )
                record = MonitorCheckRecord(
                    check_id=check_id,
                    target_id=target_id,
                    checked_at=checked_at,
                    duration_seconds=round(time.perf_counter() - started, 3),
                    status="unchanged",
                    baseline_version_number=baseline_num,
                    new_version_number=None,
                    url=target.url,
                    final_url=state.final_url,
                    page_title=state.page_title,
                    fingerprints=fingerprints,
                    tier1_decision="no_change",
                )
                return self._finalize_check(target, record)

            assert baseline_dom is not None
            semantic_changes: list[SemanticChange] = []
            changed_regions: list[ChangedRegion] = []
            ocr_findings: list[dict[str, Any]] = []
            ssim_score: float | None = None
            visual_diff_ratio: float | None = None

            if tier1 in {"dom_only", "both"}:
                semantic_changes = analyze_semantic_dom_diff(baseline_dom, snapshot)

            if tier1 in {"visual_only", "both"} and baseline_png is not None:
                ssim_score, visual_diff_ratio, changed_regions, ocr_findings = analyze_visual_diff(
                    baseline_png,
                    state.screenshot_bytes,
                    settings=self.settings,
                    visual_elements=snapshot.get("visual_elements"),
                    dom_only_visual_hint=(tier1 == "visual_only"),
                )

            noise_filtered_count = 0
            if (
                target.confirm_noise
                and baseline_png is not None
                and confirm_state is not None
                and confirm_snapshot is not None
                and (semantic_changes or changed_regions)
            ):
                changed_regions, semantic_changes, noise_filtered_count = confirm_persistent_changes(
                    baseline_png=baseline_png,
                    initial_regions=changed_regions,
                    initial_semantic_changes=semantic_changes,
                    confirm_png=confirm_state.screenshot_bytes,
                    confirm_snapshot=confirm_snapshot,
                    baseline_snapshot=baseline_dom,
                    settings=self.settings,
                )
                # Use confirmed capture artifacts when persisting confirmed changes.
                state = confirm_state
                snapshot = confirm_snapshot
                fingerprints = compute_fingerprints(snapshot, state.screenshot_bytes)

            if not semantic_changes and not changed_regions:
                record = MonitorCheckRecord(
                    check_id=check_id,
                    target_id=target_id,
                    checked_at=checked_at,
                    duration_seconds=round(time.perf_counter() - started, 3),
                    status="unchanged",
                    baseline_version_number=baseline_num,
                    new_version_number=None,
                    url=target.url,
                    final_url=state.final_url,
                    page_title=state.page_title,
                    fingerprints=fingerprints,
                    tier1_decision=tier1,
                    ssim_score=ssim_score,
                    visual_diff_ratio=visual_diff_ratio,
                    ocr_findings=ocr_findings,
                    noise_filtered_count=noise_filtered_count,
                )
                return self._finalize_check(target, record)

            classifications = summarize_classifications(
                semantic_changes,
                changed_regions,
                ocr_findings,
            )
            saved_version, created = self.storage.save_version(
                target_id=target_id,
                url=target.url,
                final_url=state.final_url,
                page_title=state.page_title,
                captured_at=state.captured_at,
                fingerprints=fingerprints,
                normalized_dom_payload=snapshot,
                screenshot_bytes=state.screenshot_bytes,
                screenshot_width=state.screenshot_width,
                screenshot_height=state.screenshot_height,
                change_classifications=classifications,
                changed_regions=changed_regions,
                change_summary={
                    "baseline_version": baseline_num,
                    "tier1_decision": tier1,
                    "ssim_score": ssim_score,
                    "visual_diff_ratio": visual_diff_ratio,
                    "semantic_change_count": len(semantic_changes),
                    "changed_region_count": len(changed_regions),
                    "ocr_findings": ocr_findings,
                    "noise_filtered_count": noise_filtered_count,
                },
            )
            self._persist_phase3_and_detect_changes(
                target,
                state,
                prev_phase3_snap,
                current_screenshot_path=saved_version.screenshot_path,
                prior_version_number=baseline_num,
            )
            record = MonitorCheckRecord(
                check_id=check_id,
                target_id=target_id,
                checked_at=checked_at,
                duration_seconds=round(time.perf_counter() - started, 3),
                status="changed" if created else "unchanged",
                baseline_version_number=baseline_num,
                new_version_number=saved_version.version_number if created else None,
                url=target.url,
                final_url=state.final_url,
                page_title=state.page_title,
                fingerprints=fingerprints,
                tier1_decision=tier1,
                ssim_score=ssim_score,
                visual_diff_ratio=visual_diff_ratio,
                change_classifications=classifications,
                changed_regions=changed_regions,
                semantic_changes=semantic_changes,
                ocr_findings=ocr_findings,
                noise_filtered_count=noise_filtered_count,
            )
            return self._finalize_check(target, record)

        except JourneyBlockedError as exc:
            logger.warning("Change monitor blocked by anti-bot gate for %s: %s", target.url, exc)
            record = MonitorCheckRecord(
                check_id=check_id,
                target_id=target_id,
                checked_at=checked_at,
                duration_seconds=round(time.perf_counter() - started, 3),
                status="blocked",
                baseline_version_number=baseline_num,
                url=target.url,
                error_details=str(exc),
            )
            return self._finalize_check(target, record)

        except TimeoutError:
            logger.warning("Change monitor timed out for %s", target.url)
            record = MonitorCheckRecord(
                check_id=check_id,
                target_id=target_id,
                checked_at=checked_at,
                duration_seconds=round(time.perf_counter() - started, 3),
                status="failed",
                baseline_version_number=baseline_num,
                url=target.url,
                error_details="TimeoutError: Monitoring capture exceeded timeout; baseline preserved.",
            )
            return self._finalize_check(target, record)

        except Exception:
            logger.exception("Change monitor failed for %s", target.url)
            record = MonitorCheckRecord(
                check_id=check_id,
                target_id=target_id,
                checked_at=checked_at,
                duration_seconds=round(time.perf_counter() - started, 3),
                status="failed",
                baseline_version_number=baseline_num,
                url=target.url,
                error_details=traceback.format_exc(),
            )
            return self._finalize_check(target, record)

    def _load_valid_before_png(
        self,
        previous_snapshot: PageSnapshotRecord,
        target_id: str,
        prior_version_number: int | None,
    ) -> tuple[bytes | None, str | None]:
        """Reuse a valid pre-change screenshot without ever relabeling post-change captures."""
        if previous_snapshot.screenshot_path:
            candidate = self.storage.resolve_artifact_path(previous_snapshot.screenshot_path)
            if candidate.is_file():
                data = candidate.read_bytes()
                if data:
                    return data, None

        if prior_version_number is not None:
            prior_version = self.storage.get_version(target_id, prior_version_number)
            if prior_version is not None:
                candidate = self.storage.resolve_artifact_path(prior_version.screenshot_path)
                if candidate.is_file():
                    data = candidate.read_bytes()
                    if data:
                        return data, None

        return None, "Previous snapshot screenshot unavailable; before evidence omitted."

    def _generate_evidence_for_event(
        self,
        target: MonitorTarget,
        event: ChangeEventRecord,
        *,
        previous_snapshot: PageSnapshotRecord,
        current_snapshot: PageSnapshotRecord,
        state: CapturedPageState,
        visual_elements: list[dict[str, Any]] | None,
        prior_version_number: int | None,
    ) -> ChangeEvidenceRecord | None:
        """Capture/store before, after, and diff PNG evidence for a confirmed change event."""
        existing = self.storage.get_change_evidence_by_event(event.event_id)
        if existing is not None:
            return existing

        try:
            capture_mode: CaptureMode = (
                "viewport"
                if state.has_overlay_or_fixed_state and state.viewport_screenshot_bytes
                else "full_page"
            )
            after_png = (
                state.viewport_screenshot_bytes
                if capture_mode == "viewport" and state.viewport_screenshot_bytes
                else state.screenshot_bytes
            )
            if not after_png:
                raise ValueError("After screenshot bytes are empty.")

            before_png, before_note = self._load_valid_before_png(
                previous_snapshot,
                target.target_id,
                prior_version_number,
            )

            diff_png: bytes | None = None
            diff_pct: float | None = None
            changed_regions: list[dict[str, Any]] = []
            diff_summary: dict[str, Any] = {}
            evidence_status = "ready"

            if before_png is not None:
                diff_res = generate_visual_diff_evidence(
                    before_png,
                    after_png,
                    settings=self.settings,
                    visual_elements=visual_elements,
                )
                diff_png = diff_res["diff_png_bytes"]
                diff_pct = diff_res["difference_percentage"]
                changed_regions = diff_res["changed_regions"]
                diff_summary = diff_res["difference_summary"]
            else:
                evidence_status = "partial_missing_before"
                diff_summary = {"summary_text": before_note or "Before screenshot unavailable."}

            evidence = self.storage.save_change_evidence(
                event=event,
                capture_mode=capture_mode,
                viewport_width=target.viewport_width,
                viewport_height=target.viewport_height,
                page_url=target.url,
                final_url=state.final_url,
                captured_at=state.captured_at,
                before_png=before_png,
                after_png=after_png,
                diff_png=diff_png,
                difference_percentage=diff_pct,
                changed_regions=changed_regions,
                difference_summary=diff_summary,
                evidence_status=evidence_status,  # type: ignore[arg-type]
                error_details=before_note,
            )
            if current_snapshot.screenshot_path is None and evidence.after_screenshot_path:
                self.storage.update_page_snapshot_screenshot(
                    current_snapshot.snapshot_id,
                    evidence.after_screenshot_path,
                )
            return evidence
        except Exception as exc:
            logger.exception("Failed generating evidence for event %s", event.event_id)
            with suppress(Exception):
                return self.storage.save_change_evidence(
                    event=event,
                    capture_mode="full_page",
                    viewport_width=target.viewport_width,
                    viewport_height=target.viewport_height,
                    page_url=target.url,
                    final_url=state.final_url,
                    captured_at=state.captured_at,
                    before_png=None,
                    after_png=None,
                    diff_png=None,
                    difference_percentage=None,
                    changed_regions=[],
                    difference_summary={},
                    evidence_status="failed",
                    error_details=str(exc),
                )
            self.storage.update_change_event_evidence_status(
                event.event_id,
                evidence_status="failed",
            )
            return None

    def _persist_phase3_and_detect_changes(
        self,
        target: MonitorTarget,
        state: CapturedPageState,
        previous_snapshot: PageSnapshotRecord | None,
        *,
        current_screenshot_path: str | None = None,
        prior_version_number: int | None = None,
    ) -> ChangeEventRecord | None:
        """Process snapshot, compare against previous snapshot, emit event and evidence when confirmed."""
        site_id, page_id = self.storage.get_site_page_for_target(target.target_id)
        processed = process_dom_snapshot(
            state.html,
            url=state.final_url,
            page_title=state.page_title,
            live_elements=state.live_elements,
            viewport_width=target.viewport_width,
            viewport_height=target.viewport_height,
        )

        if previous_snapshot is None:
            self.storage.save_page_snapshot(
                site_id=site_id,
                page_id=page_id,
                target_id=target.target_id,
                url=target.url,
                final_url=state.final_url,
                page_title=state.page_title,
                captured_at=state.captured_at,
                processed=processed,
                screenshot_path=current_screenshot_path,
            )
            return None

        detection = detect_snapshot_changes(
            previous_snapshot,
            processed,
            position_threshold_px=self.settings.layout_position_threshold_px,
            size_threshold_px=self.settings.layout_size_threshold_px,
            major_shift_ratio=self.settings.layout_major_shift_ratio,
            severity_rules=self.settings.severity_rules,
        )
        if not detection["has_changes"]:
            return None

        has_layout = bool(detection["layout_diff"].get("has_layout_changes"))
        current_snapshot, created = self.storage.save_page_snapshot(
            site_id=site_id,
            page_id=page_id,
            target_id=target.target_id,
            url=target.url,
            final_url=state.final_url,
            page_title=state.page_title,
            captured_at=state.captured_at,
            processed=processed,
            screenshot_path=current_screenshot_path,
            force=has_layout,
        )
        if not created or current_snapshot.snapshot_id == previous_snapshot.snapshot_id:
            return None

        event, event_created = self.storage.create_change_event(
            site_id=site_id,
            page_id=page_id,
            target_id=target.target_id,
            previous_snapshot_id=previous_snapshot.snapshot_id,
            current_snapshot_id=current_snapshot.snapshot_id,
            change_category=detection["change_category"],
            severity=detection["severity"],
            classification_reason=detection["classification_reason"],
            changed_component=detection["changed_component"],
            changed_entities=detection["changed_entities"],
            before_values=detection["before_values"],
            after_values=detection["after_values"],
            detected_at=state.captured_at,
        )
        if event_created:
            self._generate_evidence_for_event(
                target,
                event,
                previous_snapshot=previous_snapshot,
                current_snapshot=current_snapshot,
                state=state,
                visual_elements=processed.get("legacy_snapshot", {}).get("visual_elements"),
                prior_version_number=prior_version_number,
            )
            refreshed = self.storage.get_change_event(event.event_id)
            if refreshed is not None:
                event = refreshed
        return event

    def _finalize_check(self, target: MonitorTarget, record: MonitorCheckRecord) -> MonitorCheckRecord:
        self.storage.record_check(record)
        self.storage.update_target_schedule(
            target.target_id,
            checked_at=record.checked_at,
            next_run_at=compute_next_run_iso(target.interval_seconds),
        )
        return record

    async def discover_site(
        self,
        site_id: str,
        *,
        max_pages: int | None = None,
        monitor_interval_seconds: int | None = None,
        register_for_monitoring: bool = True,
    ) -> SiteDiscoveryStatus:
        """Crawl a registered website via Playwright BFS, store pages, and register monitor targets."""
        site = self.storage.get_site(site_id)
        if site is None:
            raise KeyError(f"Registered site '{site_id}' not found.")

        effective_max_pages = max_pages if max_pages is not None else site.max_pages
        effective_interval = (
            monitor_interval_seconds
            if monitor_interval_seconds is not None
            else site.monitor_interval_seconds
        )
        allow_private = (
            self.settings.allow_private_urls
            if site.allow_private_urls is None
            else site.allow_private_urls
        )

        self.storage.update_site_discovery_state(
            site_id,
            status="discovering",
            max_pages=effective_max_pages,
            monitor_interval_seconds=effective_interval,
            discovery_started_at=utc_now_iso(),
            discovery_completed_at=None,
            discovery_error=None,
        )

        existing_by_url = {
            page.url: page for page in self.storage.list_discovered_pages(site_id)
        }
        retry_urls = [
            (page.url, page.crawl_depth)
            for page in existing_by_url.values()
            if page.discovery_status == "failed"
        ]

        try:
            running_loop = asyncio.get_running_loop()
            if sys.platform == "win32" and not isinstance(running_loop, asyncio.ProactorEventLoop):
                crawled = await asyncio.to_thread(
                    _run_discovery_in_proactor,
                    site.base_url,
                    effective_max_pages,
                    self.settings,
                    allow_private,
                    retry_urls,
                )
            else:
                crawled = await _discover_site_with_playwright(
                    site.base_url,
                    max_pages=effective_max_pages,
                    settings=self.settings,
                    allow_private_urls=allow_private,
                    retry_urls=retry_urls,
                )

            current_site = self.storage.get_site(site_id)
            if current_site is None or current_site.status != "discovering":
                status_obj = self.storage.get_site_discovery_status(site_id)
                if status_obj is not None:
                    return status_obj
                raise KeyError(f"Registered site '{site_id}' no longer exists.")

            existing_by_url = {
                page.url: page for page in self.storage.list_discovered_pages(site_id)
            }
            accessible_count = 0
            root_error: str | None = None

            for item in crawled:
                page_url = str(item["url"])
                discovery_status = item["discovery_status"]
                target_id: str | None = None

                if discovery_status == "discovered":
                    accessible_count += 1
                    if register_for_monitoring:
                        existing_page = existing_by_url.get(page_url)
                        existing_target = (
                            self.storage.get_target(existing_page.monitor_target_id)
                            if existing_page and existing_page.monitor_target_id
                            else None
                        ) or self.storage.get_target_by_url(page_url)

                        if existing_target is not None:
                            target_id = existing_target.target_id
                        else:
                            target = self.register_target(
                                MonitorTargetConfig(
                                    url=page_url,
                                    name=str(item["title"] or page_url),
                                    interval_preset="custom",
                                    custom_interval_seconds=effective_interval,
                                    allow_private_urls=site.allow_private_urls,
                                    enabled=True,
                                )
                            )
                            target_id = target.target_id
                elif item["crawl_depth"] == 0 and root_error is None:
                    root_error = item.get("error_details")

                self.storage.upsert_discovered_page(
                    site_id=site_id,
                    url=page_url,
                    title=str(item["title"]),
                    crawl_depth=int(item["crawl_depth"]),
                    discovery_status=discovery_status,
                    http_status=item.get("http_status"),
                    error_details=item.get("error_details"),
                    monitor_target_id=target_id,
                )

            final_status = "failed" if accessible_count == 0 and root_error else "completed"
            self.storage.update_site_discovery_state(
                site_id,
                status=final_status,
                discovery_completed_at=utc_now_iso(),
                discovery_error=root_error if final_status == "failed" else None,
            )
        except Exception as exc:
            logger.exception("Site discovery failed for %s", site.base_url)
            self.storage.update_site_discovery_state(
                site_id,
                status="failed",
                discovery_completed_at=utc_now_iso(),
                discovery_error=str(exc),
            )

        status_obj = self.storage.get_site_discovery_status(site_id)
        assert status_obj is not None
        return status_obj


class MonitorScheduler:
    """Isolated async interval scheduler supporting 15m, 1h, 1d, and custom intervals."""

    def __init__(
        self,
        service: ChangeMonitorService,
        *,
        poll_interval_seconds: float = 30.0,
    ) -> None:
        self.service = service
        self.poll_interval_seconds = max(0.05, poll_interval_seconds)
        self._semaphore = asyncio.Semaphore(service.settings.max_concurrent_checks)
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def run_due_targets(self, now_iso: str | None = None) -> list[MonitorCheckRecord]:
        """Run checks for all enabled due targets, skipping any target already in flight."""
        due_targets = [
            t
            for t in self.service.storage.list_due_targets(now_iso=now_iso)
            if t.target_id not in self.service.active_targets
        ]
        if not due_targets:
            return []

        async def _guarded_run(target_id: str) -> MonitorCheckRecord | None:
            async with self._semaphore:
                try:
                    return await self.service.run_check(target_id)
                except Exception:
                    logger.exception("Scheduled check failed unexpectedly for target %s", target_id)
                    return None

        results = await asyncio.gather(*(_guarded_run(t.target_id) for t in due_targets))
        return [item for item in results if item is not None]

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.run_due_targets()
            except Exception:
                logger.exception("Error during monitor scheduler tick.")
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.poll_interval_seconds,
                )

    def start(self) -> None:
        """Start the isolated background monitoring loop when explicitly requested."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        """Stop the monitoring scheduler gracefully."""
        self._stop_event.set()
        if self._task is not None:
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
