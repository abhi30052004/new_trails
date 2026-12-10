"""Monitoring orchestration, Playwright capture adapter, noise confirmation, and isolated scheduler."""

from __future__ import annotations

import asyncio
import gc
import heapq
import json
import logging
import re
import sys
import threading
import time
import traceback
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any, Literal, TypeVar
from urllib.parse import urljoin, urlparse

import httpx
from PIL import Image, ImageChops
from playwright._impl._errors import TargetClosedError
from playwright.async_api import (
    Error as PlaywrightError,
    Page,
    TimeoutError as PlaywrightTimeoutError,
)

from app.browser import (
    BrowserSession,
    click_load_more_buttons,
    dismiss_popups,
    get_active_browser_sessions,
    get_process_memory_mb,
    navigate_to_url,
)
from app.capture import SKIPPED_LINK_EXTENSIONS, scroll_and_wait
from app.config import is_same_site, normalize_http_url, validate_http_url
from app.journey_engine import JourneyBlockedError, assert_safe_page_state

from .analyzer import (
    analyze_semantic_dom_diff,
    analyze_visual_diff,
    classify_tier1,
    compare_api_snapshots,
    compare_merkle_hashes,
    compare_structured_entities,
    compare_visual_resources_and_styles,
    confirm_persistent_changes,
    compute_dom_fingerprints,
    compute_fingerprints,
    compute_phash,
    detect_layout_changes,
    detect_snapshot_changes,
    extract_api_snapshot,
    extract_dom_snapshot,
    extract_layout_metadata,
    extract_resource_and_style_fingerprints,
    generate_visual_diff_evidence,
    phash_distance,
    process_dom_snapshot,
    summarize_classifications,
)
from .storage import (
    CaptureMode,
    ChangedRegion,
    ChangeEvidenceRecord,
    ChangeEventRecord,
    DiscoverySource,
    FingerprintSet,
    MonitorCheckRecord,
    MonitorSettings,
    MonitorStorage,
    MonitorTarget,
    MonitorTargetConfig,
    MonitoringScope,
    PageCategory,
    PagePriority,
    PageSnapshotRecord,
    ScanOutcomeStatus,
    ScanPageResultRecord,
    ScanRunRecord,
    SemanticChange,
    SiteDiscoveryStatus,
    SiteRegisterRequest,
    compute_next_run_iso,
    utc_now_iso,
)

logger = logging.getLogger(__name__)
_T = TypeVar("_T")


class BrowserCrashError(RuntimeError):
    """Raised when the underlying Playwright browser or page process crashes/disconnects."""


def _is_target_closed_error(exc: BaseException) -> bool:
    if isinstance(exc, TargetClosedError):
        return True
    if isinstance(exc, PlaywrightError):
        msg = str(exc).lower()
        return (
            "target page, context or browser has been closed" in msg
            or "target closed" in msg
            or "browser has been closed" in msg
            or "context has been closed" in msg
        )
    return False


def _is_browser_crash_error(exc: BaseException) -> bool:
    if isinstance(exc, BrowserCrashError):
        return True
    if isinstance(exc, PlaywrightError):
        msg = str(exc).lower()
        return (
            "page crashed" in msg
            or "target crashed" in msg
            or "browser disconnected" in msg
            or "browser process exited" in msg
        )
    return False


async def _run_with_cancel_event(
    coro: Awaitable[_T],
    *,
    timeout_s: float,
    cancel_event: threading.Event | None = None,
) -> _T:
    """Execute a coroutine bounded by timeout_s while cancelling promptly when cancel_event is set."""
    if cancel_event is not None and cancel_event.is_set():
        close_fn = getattr(coro, "close", None)
        if callable(close_fn):
            close_fn()
        raise asyncio.CancelledError("Operation cancelled before start.")

    task = asyncio.ensure_future(coro)
    watcher: asyncio.Task[None] | None = None
    if cancel_event is not None:
        async def _watch_cancel() -> None:
            while not task.done():
                if cancel_event.is_set():
                    task.cancel()
                    return
                await asyncio.sleep(0.05)

        watcher = asyncio.create_task(_watch_cancel())

    try:
        return await asyncio.wait_for(task, timeout=timeout_s)
    finally:
        if watcher is not None:
            watcher.cancel()
            with suppress(BaseException):
                await watcher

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
    const isNoiseNode = (el) => {
        if (el.getAttribute('aria-busy') === 'true') return true;
        if (el.matches('.ad-banner, .ad-slot, .ad-container, .ad-unit, .adsbygoogle, .skeleton-loader, .loading-placeholder, [data-timestamp], [data-ad-client], [data-ad-slot]')) return true;
        return Boolean(el.closest('[aria-busy="true"], .ad-banner, .ad-slot, .ad-container, .ad-unit, .adsbygoogle, .skeleton-loader, .loading-placeholder'));
    };
    const nodes = document.querySelectorAll(
        'header, nav, aside, main, section, footer, form, img, canvas, svg, button, a[href], select, input, [role="tab"], [role="button"], [data-testid], [data-product-id], [data-sku], [class*="product" i], [class*="price" i], [class*="filter" i], [class*="pagination" i], h1, h2, h3'
    );
    const limit = Math.min(nodes.length, 400);
    for (let i = 0; i < limit; i++) {
        const el = nodes[i];
        if (isNoiseNode(el)) continue;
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


LIVE_STYLES_JS = """
() => {
    const out = [];
    const isVolatileId = (id) => !id || /^(react-aria-\\d+|:r[0-9a-z]+:|radix-[:a-z0-9-]+|headlessui-[a-z0-9-]+|mui-\\d+|select2-[a-z0-9_-]+|ember\\d+|ng-tns-c\\d+-\\d+|uid-\\d+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,}|\\d{6,})$/i.test(id.trim());
    const buildSel = (el) => {
        const testId = el.getAttribute('data-testid');
        if (testId) return `${el.tagName.toLowerCase()}[data-testid="${testId}"]`;
        if (!isVolatileId(el.id)) {
            return `#${el.id}`;
        }
        const tag = el.tagName.toLowerCase();
        const cls = (typeof el.className === 'string' ? el.className : '')
            .split(/\\s+/).filter(Boolean).slice(0, 2).join('.');
        return cls ? `${tag}.${cls}` : tag;
    };
    const isNoiseNode = (el) => {
        if (el.getAttribute('aria-busy') === 'true') return true;
        if (el.matches('.ad-banner, .ad-slot, .ad-container, .ad-unit, .adsbygoogle, .skeleton-loader, .loading-placeholder, [data-timestamp], [data-ad-client], [data-ad-slot]')) return true;
        return Boolean(el.closest('[aria-busy="true"], .ad-banner, .ad-slot, .ad-container, .ad-unit, .adsbygoogle, .skeleton-loader, .loading-placeholder'));
    };
    const nodes = document.querySelectorAll(
        'body, header, nav, main, footer, section, article, aside, h1, h2, h3, h4, h5, h6, p, button, a[href], img, svg, canvas, div[class], div[id], div[style], span[class], span[id], span[style], label, input, [id], [style], [class*="hero" i], [class*="banner" i], [class*="card" i], [class*="box" i], [class*="panel" i], [class*="btn" i], [class*="product" i], [class*="price" i]'
    );
    const limit = Math.min(nodes.length, 350);
    const selCounts = {};
    let cssSig = '';
    try {
        const chunks = [];
        for (const sheet of document.styleSheets) {
            try {
                const rules = sheet.cssRules;
                if (!rules) continue;
                const rLimit = Math.min(rules.length, 5000);
                for (let j = 0; j < rLimit; j++) {
                    chunks.push(rules[j].cssText);
                }
            } catch (_) {
                if (sheet.href) chunks.push(sheet.href);
            }
        }
        const rawCss = chunks.join('\\n');
        let h = 2166136261;
        for (let k = 0; k < rawCss.length; k++) {
            h ^= rawCss.charCodeAt(k);
            h = Math.imul(h, 16777619);
        }
        cssSig = `${rawCss.length}:${(h >>> 0).toString(16)}`;
    } catch (_) {}
    for (let i = 0; i < limit; i++) {
        const el = nodes[i];
        if (isNoiseNode(el)) continue;
        const st = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        const tag = el.tagName.toLowerCase();
        const baseSel = buildSel(el);
        selCounts[baseSel] = (selCounts[baseSel] || 0) + 1;
        const uniqueSel = selCounts[baseSel] === 1 ? baseSel : `${baseSel}::nth(${selCounts[baseSel]})`;
        const bw = Math.max(
            parseFloat(st.borderTopWidth || '0') || 0,
            parseFloat(st.borderRightWidth || '0') || 0,
            parseFloat(st.borderBottomWidth || '0') || 0,
            parseFloat(st.borderLeftWidth || '0') || 0,
            parseFloat(st.borderWidth || '0') || 0
        );
        const activeBorderColor = bw > 0
            ? (st.borderTopColor || st.borderLeftColor || st.borderColor || '')
            : '';
        out.push({
            tag: tag,
            selector: uniqueSel,
            color: st.color || '',
            backgroundColor: st.backgroundColor || '',
            borderColor: activeBorderColor,
            borderWidth: `${bw}px`,
            borderRadius: st.borderRadius || '',
            boxShadow: st.boxShadow || '',
            backgroundImage: st.backgroundImage || '',
            fontFamily: st.fontFamily || '',
            fontSize: st.fontSize || '',
            fontWeight: st.fontWeight || '',
            textAlign: st.textAlign || '',
            padding: st.padding || '',
            margin: st.margin || '',
            width: `${Math.round(rect.width)}px`,
            height: `${Math.round(rect.height)}px`,
            position: st.position || '',
            display: st.display || '',
            flexDirection: st.flexDirection || '',
            justifyContent: st.justifyContent || '',
            alignItems: st.alignItems || '',
            gap: st.gap || '',
            gridTemplateColumns: st.gridTemplateColumns || '',
            visibility: st.visibility || '',
            opacity: st.opacity || '',
            imgDimensions: tag === 'img' ? `${el.naturalWidth || 0}x${el.naturalHeight || 0} (${Math.round(rect.width)}x${Math.round(rect.height)})` : '',
            currentSrc: tag === 'img' ? (el.currentSrc || el.getAttribute('src') || '') : '',
            stylesheetRulesHash: i === 0 ? cssSig : '',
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
    live_styles: list[dict[str, Any]] = field(default_factory=list)
    api_responses: list[dict[str, Any]] = field(default_factory=list)
    noise_boxes: list[tuple[int, int, int, int]] = field(default_factory=list)


_IGNORED_API_PATH_HINTS: tuple[str, ...] = (
    "/auth",
    "/login",
    "/logout",
    "/signin",
    "/signup",
    "/oauth",
    "/token",
    "/session",
    "/user",
    "/account",
    "/profile",
    "/cart",
    "/checkout",
    "/payment",
    "/analytics",
    "/telemetry",
    "/metrics",
    "/beacon",
    "/collect",
    "/pixel",
    "/tracking",
    "/sentry",
    "/datadog",
    "/gtag",
)
_MAX_PUBLIC_API_RESPONSES = 25
_MAX_PUBLIC_API_BYTES = 262144


CaptureCallback = Callable[
    [MonitorTarget, MonitorSettings],
    Awaitable[tuple[CapturedPageState, Callable[[], Awaitable[CapturedPageState]] | None]],
]


async def _disable_page_animations(page: Page) -> None:
    """Disable CSS transitions/animations, finish active Web Animations, and let styles settle."""
    with suppress(Exception):
        await page.add_style_tag(content=DISABLE_ANIMATIONS_CSS)
    with suppress(Exception):
        await page.evaluate(
            """
            async () => {
                if (typeof document.getAnimations === 'function') {
                    for (const anim of document.getAnimations()) {
                        try {
                            anim.finish();
                        } catch (_) {
                            try { anim.pause(); } catch (__) {}
                        }
                    }
                }
                if (document.fonts && document.fonts.ready) {
                    await Promise.race([
                        document.fonts.ready,
                        new Promise((resolve) => setTimeout(resolve, 400)),
                    ]);
                }
                await new Promise((resolve) =>
                    requestAnimationFrame(() => requestAnimationFrame(resolve))
                );
            }
            """
        )


async def _read_page_state(
    page: Page,
    target_url: str,
    *,
    capture_full_page: bool = True,
) -> CapturedPageState:
    """Extract DOM HTML, live element coordinates, overlay state, and PNGs from an open page."""
    await assert_safe_page_state(page)
    page_title = await page.title()
    final_url = page.url
    html = await page.content()
    live_elements: list[dict[str, Any]] = []
    with suppress(Exception):
        live_elements = await page.evaluate(LIVE_ELEMENTS_JS)
    live_styles: list[dict[str, Any]] = []
    with suppress(Exception):
        live_styles = await page.evaluate(LIVE_STYLES_JS)
    noise_boxes: list[tuple[int, int, int, int]] = []
    with suppress(Exception):
        raw_noise_boxes = await page.evaluate(
            """
            () => {
                const boxes = [];
                const sel = '[aria-busy="true"], .skeleton-loader, .loading-placeholder, .ad-slot, .ad-banner, .ad-container, .ad-unit, .adsbygoogle, ins.adsbygoogle, [data-timestamp], [data-ad-client], [data-ad-slot]';
                for (const el of document.querySelectorAll(sel)) {
                    const rect = el.getBoundingClientRect();
                    if (rect.width <= 0 || rect.height <= 0) continue;
                    boxes.push([
                        Math.max(0, Math.round(rect.left + window.scrollX)),
                        Math.max(0, Math.round(rect.top + window.scrollY)),
                        Math.round(rect.width),
                        Math.round(rect.height),
                    ]);
                }
                return boxes;
            }
            """
        )
        noise_boxes = [
            (int(b[0]), int(b[1]), int(b[2]), int(b[3]))
            for b in (raw_noise_boxes or [])
            if isinstance(b, (list, tuple)) and len(b) == 4
        ]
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
    screenshot_bytes = (
        await page.screenshot(full_page=True, type="png")
        if capture_full_page
        else viewport_bytes
    )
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
        live_styles=live_styles,
        noise_boxes=noise_boxes,
    )


async def _capture_and_evaluate_with_playwright(
    target: MonitorTarget,
    settings: MonitorSettings,
    *,
    has_baseline: bool,
    baseline_fp: Any | None,
    baseline_dom: dict[str, Any] | None,
    baseline_png: bytes | None,
    baseline_resources_hash: str | None = None,
    baseline_viewport_phash: str | None = None,
    baseline_api_hash: str | None = None,
    baseline_layout: list[dict[str, Any]] | None = None,
    force_visual_check: bool = False,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run capture + optional same-session noise confirmation inside one BrowserSession."""
    allow_private = (
        settings.allow_private_urls
        if target.allow_private_urls is None
        else target.allow_private_urls
    )
    overall_timeout_s = max(15.0, (target.timeout_ms / 1000.0) * 3.0)
    base_site_domain = (urlparse(target.url).hostname or "").lower().removeprefix("www.")

    def _is_related_public_host(resp_host: str) -> bool:
        cleaned = resp_host.lower().removeprefix("www.")
        if not cleaned or not base_site_domain:
            return False
        return cleaned == base_site_domain or cleaned.endswith(f".{base_site_domain}")

    def _check_cancelled_or_crashed(session: BrowserSession, page: Page) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("Capture cancelled.")
        if session.page_crashed or session.browser_disconnected:
            raise BrowserCrashError(
                session.crash_reason or "Browser process crashed or disconnected."
            )
        if page.is_closed():
            raise TargetClosedError("Target page was closed before capture completed.")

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

            captured_api_responses: list[dict[str, Any]] = []
            seen_api_urls: set[str] = set()
            api_tasks: list[asyncio.Task[None]] = []

            async def _collect_public_json(resp: Any) -> None:
                if len(captured_api_responses) >= _MAX_PUBLIC_API_RESPONSES:
                    return
                try:
                    req = resp.request
                    if req.method.upper() != "GET" or not (200 <= resp.status < 300):
                        return
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if "json" not in ctype:
                        return
                    if req.resource_type not in {"xhr", "fetch", "other"}:
                        return
                    req_headers = {k.lower(): v for k, v in (req.headers or {}).items()}
                    if "authorization" in req_headers or "x-api-key" in req_headers:
                        return
                    resp_url = resp.url
                    parsed = urlparse(resp_url)
                    if not _is_related_public_host(parsed.hostname or ""):
                        return
                    path_lower = f"{parsed.path}?{parsed.query}".lower()
                    if any(hint in path_lower for hint in _IGNORED_API_PATH_HINTS):
                        return
                    validate_http_url(resp_url, allow_private=allow_private)
                    raw_body = await resp.body()
                    if not raw_body or len(raw_body) > _MAX_PUBLIC_API_BYTES:
                        return
                    parsed_json = json.loads(raw_body.decode("utf-8"))
                    if not isinstance(parsed_json, (dict, list)):
                        return
                    if resp_url not in seen_api_urls:
                        seen_api_urls.add(resp_url)
                        captured_api_responses.append(
                            {"url": resp_url, "status": int(resp.status), "data": parsed_json}
                        )
                except Exception:
                    return

            def _on_response(resp: Any) -> None:
                if not session._closing and len(api_tasks) < _MAX_PUBLIC_API_RESPONSES * 3:
                    api_tasks.append(asyncio.create_task(_collect_public_json(resp)))

            page.on("response", _on_response)
            try:
                _check_cancelled_or_crashed(session, page)

                if target.disable_animations:
                    css_literal = json.dumps(DISABLE_ANIMATIONS_CSS)
                    with suppress(Exception):
                        await page.add_init_script(
                            f"""
                            (() => {{
                                const inject = () => {{
                                    if (document.getElementById('__monitor_disable_anim')) return;
                                    const style = document.createElement('style');
                                    style.id = '__monitor_disable_anim';
                                    style.textContent = {css_literal};
                                    (document.head || document.documentElement).appendChild(style);
                                }};
                                if (document.documentElement) inject();
                                else document.addEventListener('DOMContentLoaded', inject, {{ once: true }});
                            }})();
                            """
                        )

                nav_response = await navigate_to_url(
                    page,
                    target.url,
                    timeout_ms=target.timeout_ms,
                    allow_private_urls=allow_private,
                    dom_wait_ms=settings.default_dom_wait_ms,
                    init_wait_ms=settings.default_page_init_wait_ms,
                )
                if nav_response is not None and nav_response.status >= 400:
                    raise RuntimeError(f"HTTP error: HTTP {nav_response.status} while loading {target.url}")
                await assert_safe_page_state(page)
                with suppress(PlaywrightTimeoutError):
                    await page.wait_for_load_state("load", timeout=min(4000, target.timeout_ms))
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

                if api_tasks:
                    await asyncio.gather(*api_tasks, return_exceptions=True)

                need_full_immediately = bool(
                    not has_baseline or baseline_fp is None or not baseline_viewport_phash or force_visual_check
                )
                initial_state = await _read_page_state(
                    page,
                    target.url,
                    capture_full_page=need_full_immediately,
                )
                initial_state.api_responses = list(captured_api_responses)
                initial_snapshot = extract_dom_snapshot(
                    initial_state.html,
                    url=initial_state.final_url,
                    page_title=initial_state.page_title,
                    live_elements=initial_state.live_elements,
                )

                if not has_baseline or baseline_fp is None:
                    initial_fp = compute_fingerprints(initial_snapshot, initial_state.screenshot_bytes)
                    return {
                        "state": initial_state,
                        "snapshot": initial_snapshot,
                        "fingerprints": initial_fp,
                        "confirm_state": None,
                        "confirm_snapshot": None,
                    }

                if not need_full_immediately and baseline_viewport_phash:
                    dom_content_hash, dom_structure_hash = compute_dom_fingerprints(initial_snapshot)
                    vp_bytes = initial_state.viewport_screenshot_bytes or initial_state.screenshot_bytes
                    vp_phash = compute_phash(vp_bytes)
                    res_fp = extract_resource_and_style_fingerprints(
                        initial_state.html,
                        base_url=initial_state.final_url,
                        live_styles=initial_state.live_styles,
                    )
                    _, curr_api_hash = extract_api_snapshot(initial_state.api_responses)
                    dom_changed = (
                        dom_content_hash != baseline_fp.dom_content_hash
                        or dom_structure_hash != baseline_fp.dom_structure_hash
                    )
                    vp_visual_changed = phash_distance(baseline_viewport_phash, vp_phash) > settings.phash_threshold
                    resources_changed = bool(
                        baseline_resources_hash and res_fp["resources_hash"] != baseline_resources_hash
                    )
                    layout_changed = False
                    if baseline_layout and initial_state.live_elements:
                        curr_layout = extract_layout_metadata([], {}, initial_state.live_elements)
                        if curr_layout:
                            layout_changed = bool(
                                detect_layout_changes(
                                    {"layout": baseline_layout},
                                    {"layout": curr_layout},
                                    position_threshold_px=settings.layout_position_threshold_px,
                                    size_threshold_px=settings.layout_size_threshold_px,
                                    major_shift_ratio=settings.layout_major_shift_ratio,
                                ).get("has_layout_changes")
                            )
                    if not dom_changed and not vp_visual_changed and not resources_changed and not layout_changed and baseline_png is not None:
                        with suppress(Exception), Image.open(BytesIO(vp_bytes)) as vp_im, Image.open(BytesIO(baseline_png)) as base_im:
                            crop_w = min(vp_im.width, base_im.width)
                            crop_h = min(vp_im.height, base_im.height)
                            if crop_w > 0 and crop_h > 0:
                                thumb_a = base_im.crop((0, 0, crop_w, crop_h)).convert("RGB").resize((320, 200))
                                thumb_b = vp_im.crop((0, 0, crop_w, crop_h)).convert("RGB").resize((320, 200))
                                diff_rgb = ImageChops.difference(thumb_a, thumb_b)
                                # Flag visual change if at least ~8 downsampled RGB pixels differ significantly (> 20)
                                sig_px = sum(
                                    1 for r, g, b in diff_rgb.getdata() if max(r, g, b) > 20
                                )
                                if sig_px >= 8:
                                    vp_visual_changed = True
                    api_changed = curr_api_hash != (baseline_api_hash or "")
                    if not dom_changed and not vp_visual_changed and not resources_changed and not layout_changed:
                        # Page visually/structurally unchanged (and API-only changes skip screenshots).
                        initial_fp = FingerprintSet(
                            dom_content_hash=dom_content_hash,
                            dom_structure_hash=dom_structure_hash,
                            screenshot_phash=baseline_fp.screenshot_phash,
                        )
                        if not api_changed:
                            return {
                                "state": initial_state,
                                "snapshot": initial_snapshot,
                                "fingerprints": initial_fp,
                                "confirm_state": None,
                                "confirm_snapshot": None,
                            }
                        return {
                            "state": initial_state,
                            "snapshot": initial_snapshot,
                            "fingerprints": initial_fp,
                            "confirm_state": None,
                            "confirm_snapshot": None,
                        }
                    # Change detected: capture full-page screenshot once on the already-open page.
                    full_png = await page.screenshot(full_page=True, type="png")
                    with Image.open(BytesIO(full_png)) as im:
                        initial_state.screenshot_bytes = full_png
                        initial_state.screenshot_width = im.width
                        initial_state.screenshot_height = im.height

                initial_fp = compute_fingerprints(initial_snapshot, initial_state.screenshot_bytes)

                tier1 = classify_tier1(
                    baseline_fp,
                    initial_fp,
                    phash_threshold=settings.phash_threshold,
                )
                if tier1 == "no_change":
                    res_fp = extract_resource_and_style_fingerprints(
                        initial_state.html,
                        base_url=initial_state.final_url,
                        live_styles=initial_state.live_styles,
                    )
                    resources_changed = bool(
                        baseline_resources_hash and res_fp["resources_hash"] != baseline_resources_hash
                    )
                    if resources_changed:
                        tier1 = "visual_only"
                    elif force_visual_check and target.confirm_noise and baseline_png is not None:
                        ssim_chk, ratio_chk, regions_chk, _ = await asyncio.to_thread(
                            analyze_visual_diff,
                            baseline_png,
                            initial_state.screenshot_bytes,
                            settings=settings,
                            visual_elements=initial_snapshot.get("visual_elements"),
                            dom_only_visual_hint=True,
                            ignore_regions=initial_state.noise_boxes,
                            ocr_fn=lambda _: (None, "skipped"),
                        )
                        if regions_chk or (ssim_chk < settings.ssim_threshold and ratio_chk > 0):
                            tier1 = "visual_only"

                if tier1 == "no_change" or not target.confirm_noise:
                    return {
                        "state": initial_state,
                        "snapshot": initial_snapshot,
                        "fingerprints": initial_fp,
                        "confirm_state": None,
                        "confirm_snapshot": None,
                    }

                # Re-use the same Playwright session for noise confirmation after a brief wait.
                _check_cancelled_or_crashed(session, page)
                if target.noise_confirm_delay_ms > 0:
                    await page.wait_for_timeout(target.noise_confirm_delay_ms)
                _check_cancelled_or_crashed(session, page)
                if api_tasks:
                    await asyncio.gather(*api_tasks, return_exceptions=True)
                confirm_state = await _read_page_state(page, target.url)
                confirm_state.api_responses = list(captured_api_responses)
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
            except Exception as exc:
                if session.page_crashed or session.browser_disconnected:
                    raise BrowserCrashError(
                        session.crash_reason or f"Browser crashed or disconnected: {exc}"
                    ) from exc
                raise
            finally:
                with suppress(Exception):
                    page.remove_listener("response", _on_response)
                pending_api = [t for t in api_tasks if not t.done()]
                for t in pending_api:
                    t.cancel()
                if pending_api:
                    with suppress(BaseException):
                        await asyncio.gather(*pending_api, return_exceptions=True)

    return await _run_with_cancel_event(
        _run(),
        timeout_s=overall_timeout_s,
        cancel_event=cancel_event,
    )


def _run_playwright_in_proactor(
    target: MonitorTarget,
    settings: MonitorSettings,
    has_baseline: bool,
    baseline_fp: Any | None,
    baseline_dom: dict[str, Any] | None,
    baseline_png: bytes | None,
    baseline_resources_hash: str | None = None,
    baseline_viewport_phash: str | None = None,
    baseline_api_hash: str | None = None,
    baseline_layout: list[dict[str, Any]] | None = None,
    force_visual_check: bool = False,
    cancel_event: threading.Event | None = None,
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
            baseline_resources_hash=baseline_resources_hash,
            baseline_viewport_phash=baseline_viewport_phash,
            baseline_api_hash=baseline_api_hash,
            baseline_layout=baseline_layout,
            force_visual_check=force_visual_check,
            cancel_event=cancel_event,
        ),
        loop_factory=asyncio.ProactorEventLoop,
    )


def _is_url_in_scope(
    candidate_url: str,
    base_url: str,
    monitoring_scope: MonitoringScope = "same_domain",
) -> bool:
    """Check whether a candidate URL satisfies the site's configured monitoring scope."""
    cand_parsed = urlparse(candidate_url)
    base_parsed = urlparse(base_url)
    cand_host = (cand_parsed.hostname or "").lower()
    base_host = (base_parsed.hostname or "").lower()
    if not cand_host or not base_host:
        return False
    allow_sub = monitoring_scope in {"subdomains", "include_subdomains"}
    if not is_same_site(cand_host, base_host, allow_subdomains=allow_sub):
        return False
    if monitoring_scope == "path_prefix":
        base_prefix = (base_parsed.path or "/").rstrip("/") or "/"
        if base_prefix != "/":
            cand_path = (cand_parsed.path or "/").rstrip("/") or "/"
            return cand_path == base_prefix or cand_path.startswith(f"{base_prefix}/")
    return True


def _is_pagination_url(url: str) -> bool:
    """Detect common pagination URL patterns like ?page=2, /page/2, or &p=2."""
    parsed = urlparse(url)
    if re.search(r"(?:^|/)(?:page|p)/\d+(?:/|$)", parsed.path or "", re.IGNORECASE):
        return True
    if re.search(r"(?:^|&)(?:page|pg|p|offset)=\d+(?:&|$)", parsed.query or "", re.IGNORECASE):
        return True
    return False


async def _extract_discovery_links(
    page: Page,
    base_url: str,
    *,
    monitoring_scope: MonitoringScope = "same_domain",
    query_param_rules: dict[str, Any] | None = None,
) -> tuple[list[str], list[str], str | None]:
    """Extract normalized internal links, pagination links, and canonical URL from the rendered DOM."""
    try:
        payload: dict[str, Any] = await page.evaluate(
            """
            () => {
                const regular = Array.from(document.querySelectorAll('a[href]'))
                    .filter((a) => !a.hasAttribute('download'))
                    .map((a) => a.href);
                const pagination = Array.from(
                    document.querySelectorAll(
                        'link[rel="next"][href], a[rel="next"][href], nav[aria-label*="pagination" i] a[href], [class*="pagination" i] a[href], a[aria-label*="next page" i][href]'
                    )
                ).map((el) => el.href);
                const canonEl = document.querySelector('link[rel="canonical"][href]');
                const canonical = canonEl ? canonEl.href : null;
                return { regular, pagination, canonical };
            }
            """
        )
    except Exception:
        return [], [], None

    def _filter_links(raw_list: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for href in raw_list:
            normalized = normalize_http_url(href, query_param_rules=query_param_rules)
            if not normalized or normalized in seen:
                continue
            parsed = urlparse(normalized)
            if parsed.path.lower().endswith(SKIPPED_LINK_EXTENSIONS):
                continue
            if not _is_url_in_scope(normalized, base_url, monitoring_scope):
                continue
            seen.add(normalized)
            out.append(normalized)
        return out

    pagination_links = _filter_links(list(payload.get("pagination") or []))
    pagination_set = set(pagination_links)
    regular_links: list[str] = []
    for link in _filter_links(list(payload.get("regular") or [])):
        if link in pagination_set:
            continue
        if _is_pagination_url(link):
            if len(pagination_links) < 10 and link not in pagination_set:
                pagination_links.append(link)
                pagination_set.add(link)
        else:
            regular_links.append(link)

    raw_canonical = payload.get("canonical")
    canonical_norm: str | None = None
    if isinstance(raw_canonical, str) and raw_canonical.strip():
        cand_canon = normalize_http_url(
            urljoin(page.url, raw_canonical.strip()),
            query_param_rules=query_param_rules,
        )
        if cand_canon and _is_url_in_scope(cand_canon, base_url, monitoring_scope):
            canonical_norm = cand_canon

    return regular_links, pagination_links[:10], canonical_norm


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


_HIGH_PRIORITY_PATH_RE = re.compile(
    r"(?:^|/)(?:home|index(?:\.html?)?|pricing|plans?|tariffs?|recharge|packages?|subscriptions?|products?|items?|shop|store|buy|offers?|deals?|features?|solutions?|platform|landing|demo|signup|get-started|checkout)(?:[/?#._-]|$)",
    re.IGNORECASE,
)
_LOW_PRIORITY_PATH_RE = re.compile(
    r"(?:^|/)(?:privacy(?:-policy)?|terms(?:-of-(?:service|use))?|polic(?:y|ies)|legal|cookies?|disclaimer|gdpr|compliance|sitemap|archives?|changelog|release-notes|press|careers?|jobs?|faqs?|authors?|tags?|20\d{2}/(?:0[1-9]|1[0-2]))(?:[/?#._-]|$)",
    re.IGNORECASE,
)
_PRIORITY_RANK: dict[PagePriority, int] = {
    "high": 0,
    "medium": 1,
    "low": 2,
}


def classify_page_priority(
    url: str,
    title: str = "",
    crawl_depth: int = 0,
) -> tuple[PagePriority, int]:
    """Classify a discovered URL into high/medium/low monitoring setup priority."""
    parsed = urlparse(url)
    path = (parsed.path or "/").rstrip("/") or "/"
    if crawl_depth <= 0 or path == "/":
        return "high", _PRIORITY_RANK["high"]

    combined = f"{path} {parsed.query} {title}".strip().lower()
    if _HIGH_PRIORITY_PATH_RE.search(path) or any(
        token in combined for token in ("pricing", "plans", "product", "landing", "buy now")
    ):
        return "high", _PRIORITY_RANK["high"]
    if _LOW_PRIORITY_PATH_RE.search(path) or any(
        token in combined for token in ("privacy policy", "terms of", "cookie policy", "archive")
    ):
        return "low", _PRIORITY_RANK["low"]
    return "medium", _PRIORITY_RANK["medium"]


_CATEGORY_SEARCH_RE = re.compile(
    r"(?:^|/)(?:search|find|results)(?:[/?#._-]|$)|(?:^|&)(?:q|query|s|search|keyword)=",
    re.IGNORECASE,
)
_CATEGORY_PRODUCT_RE = re.compile(
    r"(?:^|/)(?:products?|items?|sku|dp|p|plan|package|device)/",
    re.IGNORECASE,
)
_CATEGORY_LISTING_RE = re.compile(
    r"(?:^|/)(?:categor(?:y|ies)|collections?|catalog|shop|store|deals|tariffs?|plans)(?:[/?#._-]|$)",
    re.IGNORECASE,
)
_CATEGORY_BLOG_RE = re.compile(
    r"(?:^|/)(?:blog|news|articles?|posts?|journal|stories|20\d{2}/(?:0[1-9]|1[0-2]))(?:[/?#._-]|$)",
    re.IGNORECASE,
)
_CATEGORY_LANDING_RE = re.compile(
    r"(?:^|/)(?:landing|promo|campaign|offers?|get-started|demo|pricing|features?|solutions?)(?:[/?#._-]|$)",
    re.IGNORECASE,
)
_CATEGORY_CONTENT_RE = re.compile(
    r"(?:^|/)(?:about(?:-us)?|contact(?:-us)?|faqs?|help|support|docs?|guides?|privacy(?:-policy)?|terms(?:-of-(?:service|use))?|legal|careers?|jobs?|team)(?:[/?#._-]|$)",
    re.IGNORECASE,
)


def classify_page_category(
    url: str,
    title: str = "",
    *,
    base_url: str = "",
) -> PageCategory:
    """Classify a discovered URL into one of the standard page inventory categories."""
    parsed = urlparse(url)
    path = (parsed.path or "/").rstrip("/") or "/"
    base_path = (urlparse(base_url).path or "/").rstrip("/") or "/" if base_url else "/"
    if path == "/" or (base_url and path == base_path and not parsed.query):
        return "Homepage"

    target_str = f"{path}?{parsed.query}" if parsed.query else path
    if _CATEGORY_SEARCH_RE.search(target_str) or "search results" in title.lower():
        return "Search Page"
    if _CATEGORY_PRODUCT_RE.search(path):
        return "Product Page"
    if _CATEGORY_LISTING_RE.search(path) or _is_pagination_url(url):
        return "Category Page"
    if _CATEGORY_BLOG_RE.search(path):
        return "Blog Page"
    if _CATEGORY_LANDING_RE.search(path):
        return "Landing Page"
    if _CATEGORY_CONTENT_RE.search(path):
        return "Content Page"
    return "Other / Unknown"


async def _fetch_text_ssrf_safe(
    client: httpx.AsyncClient,
    url: str,
    *,
    allow_private_urls: bool,
    max_bytes: int = 2_000_000,
) -> str | None:
    """Fetch XML/robots text with SSRF validation across up to 3 redirects."""
    current = url
    for _ in range(4):
        try:
            validate_http_url(current, allow_private=allow_private_urls)
            resp = await client.get(current, follow_redirects=False)
        except Exception:
            return None
        if 300 <= resp.status_code < 400:
            loc = resp.headers.get("location")
            if not loc:
                return None
            current = urljoin(current, loc)
            continue
        if resp.status_code != 200 or len(resp.content) > max_bytes:
            return None
        return resp.text
    return None


async def _discover_sitemap_urls(
    base_url: str,
    *,
    configured_sitemap_url: str | None = None,
    max_urls: int = 200,
    allow_private_urls: bool = False,
    monitoring_scope: MonitoringScope = "same_domain",
    query_param_rules: dict[str, Any] | None = None,
    auth_headers: dict[str, str] | None = None,
) -> list[str]:
    """Discover normalized internal page URLs from configured or standard sitemaps & robots.txt."""
    parsed_base = urlparse(base_url)
    root_origin = f"{parsed_base.scheme}://{parsed_base.netloc}"
    candidates: list[str] = []
    if configured_sitemap_url:
        candidates.append(configured_sitemap_url.strip())
    candidates.extend([f"{root_origin}/sitemap.xml", f"{root_origin}/sitemap_index.xml"])

    headers = {"User-Agent": "WebsiteChangeMonitor/1.0", **(auth_headers or {})}
    discovered: list[str] = []
    seen_pages: set[str] = set()
    visited_sitemaps: set[str] = set()

    async with httpx.AsyncClient(timeout=6.0, headers=headers) as client:
        robots_txt = await _fetch_text_ssrf_safe(
            client,
            f"{root_origin}/robots.txt",
            allow_private_urls=allow_private_urls,
            max_bytes=256_000,
        )
        if robots_txt:
            for line in robots_txt.splitlines():
                if line.lower().startswith("sitemap:"):
                    sm = line.split(":", 1)[1].strip()
                    if sm and sm not in candidates:
                        candidates.insert(1 if configured_sitemap_url else 0, sm)

        queue = list(dict.fromkeys(candidates))
        while queue and len(visited_sitemaps) < 10 and len(discovered) < max_urls:
            sm_url = queue.pop(0)
            if sm_url in visited_sitemaps:
                continue
            visited_sitemaps.add(sm_url)
            xml_text = await _fetch_text_ssrf_safe(
                client,
                sm_url,
                allow_private_urls=allow_private_urls,
            )
            if not xml_text or "<" not in xml_text:
                continue
            try:
                root = ET.fromstring(xml_text)
            except ET.ParseError:
                continue

            tag_name = root.tag.rsplit("}", 1)[-1].lower()
            if tag_name == "sitemapindex":
                for loc in root.iter():
                    if loc.tag.rsplit("}", 1)[-1].lower() == "loc" and loc.text:
                        child_sm = loc.text.strip()
                        if child_sm and child_sm not in visited_sitemaps:
                            queue.append(child_sm)
            else:
                for url_el in root.iter():
                    if url_el.tag.rsplit("}", 1)[-1].lower() != "url":
                        continue
                    loc_el = next(
                        (
                            ch
                            for ch in url_el
                            if ch.tag.rsplit("}", 1)[-1].lower() == "loc" and ch.text
                        ),
                        None,
                    )
                    if loc_el is None or not loc_el.text:
                        continue
                    raw_loc = loc_el.text.strip()
                    norm = normalize_http_url(raw_loc, query_param_rules=query_param_rules)
                    if not norm or norm in seen_pages:
                        continue
                    if urlparse(norm).path.lower().endswith(SKIPPED_LINK_EXTENSIONS):
                        continue
                    if not _is_url_in_scope(norm, base_url, monitoring_scope):
                        continue
                    seen_pages.add(norm)
                    discovered.append(norm)
                    if len(discovered) >= max_urls:
                        break

    return discovered


async def _discover_site_with_playwright(
    base_url: str,
    *,
    max_pages: int,
    settings: MonitorSettings,
    allow_private_urls: bool,
    crawl_depth: int = 6,
    monitoring_scope: MonitoringScope = "same_domain",
    sitemap_url: str | None = None,
    query_param_rules: dict[str, Any] | None = None,
    discover_api_endpoints: bool = False,
    auth_config: dict[str, Any] | None = None,
    retry_urls: list[tuple[str, int]] | None = None,
    on_page_discovered: Callable[[dict[str, Any]], None] | None = None,
    on_api_endpoints: Callable[[list[dict[str, Any]]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> list[dict[str, Any]]:
    """Unified sitemap + Playwright BFS/dynamic/pagination crawler respecting crawl_depth and scope."""
    start_norm = normalize_http_url(base_url, query_param_rules=query_param_rules) or base_url
    base_host = (urlparse(start_norm).hostname or "").lower()
    base_site_domain = base_host.removeprefix("www.")
    timeout_ms = settings.default_timeout_ms
    dom_wait_ms = settings.default_dom_wait_ms
    init_wait_ms = settings.default_page_init_wait_ms
    max_nav_attempts = min(2, settings.discovery_max_attempts)
    max_crawl_depth = max(0, crawl_depth)
    overall_timeout_s = max(
        30.0,
        max_pages * max(10.0, (timeout_ms / 1000.0) * max_nav_attempts),
    )

    auth_headers: dict[str, str] = {}
    auth_cookies: list[dict[str, Any]] = []
    if isinstance(auth_config, dict):
        if isinstance(auth_config.get("headers"), dict):
            auth_headers = {str(k): str(v) for k, v in auth_config["headers"].items()}
        if isinstance(auth_config.get("cookies"), list):
            auth_cookies = [c for c in auth_config["cookies"] if isinstance(c, dict)]

    sitemap_urls = await _discover_sitemap_urls(
        start_norm,
        configured_sitemap_url=sitemap_url,
        max_urls=max_pages * 2,
        allow_private_urls=allow_private_urls,
        monitoring_scope=monitoring_scope,
        query_param_rules=query_param_rules,
        auth_headers=auth_headers,
    )

    async def _run() -> list[dict[str, Any]]:
        heap: list[tuple[int, int, int, str, str, DiscoverySource]] = []
        seq = 0
        queued: set[str] = set()

        def _push_candidate(
            candidate_url: str,
            candidate_depth: int,
            *,
            source: DiscoverySource = "internal_link",
            original_url: str | None = None,
        ) -> None:
            nonlocal seq
            if candidate_depth > max_crawl_depth and source != "sitemap":
                return
            norm = normalize_http_url(candidate_url, query_param_rules=query_param_rules) or candidate_url
            if norm in queued:
                return
            _, rank = classify_page_priority(norm, crawl_depth=candidate_depth)
            queued.add(norm)
            seq += 1
            heapq.heappush(
                heap,
                (rank, max(0, candidate_depth), seq, norm, original_url or candidate_url, source),
            )

        _push_candidate(start_norm, 0, source="internal_link", original_url=base_url)
        for sm_url in sitemap_urls:
            _push_candidate(sm_url, min(1, max_crawl_depth), source="sitemap", original_url=sm_url)
        for retry_url, retry_depth in retry_urls or ():
            retry_norm = normalize_http_url(retry_url, query_param_rules=query_param_rules) or retry_url
            if _is_url_in_scope(retry_norm, start_norm, monitoring_scope):
                _push_candidate(retry_norm, max(0, retry_depth), source="internal_link")

        visited: set[str] = set()
        results: list[dict[str, Any]] = []
        discovered_apis: dict[str, dict[str, Any]] = {}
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
            if session._context is not None:
                if auth_headers:
                    with suppress(Exception):
                        await session._context.set_extra_http_headers(auth_headers)
                if auth_cookies:
                    with suppress(Exception):
                        await session._context.add_cookies(auth_cookies)  # type: ignore[arg-type]
            page = session.page
            current_landed_url = start_norm

            def _attach_api_listener(pg: Page) -> None:
                if not discover_api_endpoints:
                    return

                def _on_resp(resp: Any) -> None:
                    if len(discovered_apis) >= 50:
                        return
                    with suppress(Exception):
                        req = resp.request
                        if req.method.upper() != "GET" or not (200 <= resp.status < 300):
                            return
                        ctype = (resp.headers.get("content-type") or "").lower()
                        if "json" not in ctype or req.resource_type not in {"xhr", "fetch", "other"}:
                            return
                        parsed = urlparse(resp.url)
                        resp_host = (parsed.hostname or "").lower().removeprefix("www.")
                        if not is_same_site(resp_host, base_site_domain, allow_subdomains=True):
                            return
                        path_low = f"{parsed.path}?{parsed.query}".lower()
                        if any(hint in path_low for hint in _IGNORED_API_PATH_HINTS):
                            return
                        if resp.url not in discovered_apis:
                            discovered_apis[resp.url] = {
                                "url": resp.url,
                                "method": "GET",
                                "status": int(resp.status),
                                "content_type": ctype,
                                "discovered_on": current_landed_url,
                            }

                pg.on("response", _on_resp)

            _attach_api_listener(page)

            while heap and accessible_count < max_pages and attempts < max_attempts:
                if cancel_event is not None and cancel_event.is_set():
                    break
                _, depth, _, target_url, orig_url, source = heapq.heappop(heap)
                if target_url in visited:
                    continue
                visited.add(target_url)
                attempts += 1

                final_failure: dict[str, Any] | None = None
                for nav_attempt in range(1, max_nav_attempts + 1):
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    session.last_blocked_error = None
                    if page.is_closed():
                        page = await session.reset_page()
                        _attach_api_listener(page)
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
                        landed_norm = (
                            normalize_http_url(page.url, query_param_rules=query_param_rules)
                            or page.url
                        )
                        if not _is_url_in_scope(landed_norm, start_norm, monitoring_scope):
                            logger.info("Discovery skipped %s: redirected out of scope to %s", target_url, page.url)
                            final_failure = None
                            break
                        if landed_norm != target_url:
                            if landed_norm in visited:
                                final_failure = None
                                break
                            visited.add(landed_norm)
                        current_landed_url = landed_norm

                        if http_status is not None and http_status >= 400:
                            is_transient_http = http_status >= 500 or http_status == 429
                            priority, _ = classify_page_priority(landed_norm, crawl_depth=depth)
                            final_failure = {
                                "url": landed_norm,
                                "original_url": orig_url,
                                "canonical_url": None,
                                "title": "",
                                "crawl_depth": depth,
                                "priority": priority,
                                "page_category": classify_page_category(landed_norm, base_url=start_norm),
                                "discovery_source": source,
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

                        initial_regular, initial_pag, canonical_norm = await _extract_discovery_links(
                            page,
                            start_norm,
                            monitoring_scope=monitoring_scope,
                            query_param_rules=query_param_rules,
                        )
                        if canonical_norm and canonical_norm != landed_norm:
                            # Only treat canonical as a duplicate redirect when it is already visited and shares path/no distinct query.
                            if canonical_norm in visited and not urlparse(landed_norm).query:
                                final_failure = None
                                break

                        # Scroll + optional Load More check to reveal dynamic JS links
                        dynamic_regular: list[str] = []
                        dynamic_pag: list[str] = []
                        if accessible_count < max_pages and depth < max_crawl_depth:
                            with suppress(Exception):
                                await scroll_and_wait(
                                    page,
                                    scroll_step_px=800,
                                    scroll_delay_ms=120,
                                    max_scroll_steps=4,
                                )
                                await click_load_more_buttons(page, max_clicks=2, wait_ms=350)
                                after_regular, after_pag, _ = await _extract_discovery_links(
                                    page,
                                    start_norm,
                                    monitoring_scope=monitoring_scope,
                                    query_param_rules=query_param_rules,
                                )
                                initial_reg_set = set(initial_regular)
                                initial_pag_set = set(initial_pag)
                                dynamic_regular = [u for u in after_regular if u not in initial_reg_set]
                                dynamic_pag = [u for u in after_pag if u not in initial_pag_set]

                        title = (await page.title()).strip()
                        priority, _ = classify_page_priority(landed_norm, title=title, crawl_depth=depth)
                        category = classify_page_category(landed_norm, title=title, base_url=start_norm)
                        discovered_item = {
                            "url": landed_norm,
                            "original_url": orig_url,
                            "canonical_url": canonical_norm,
                            "title": title,
                            "crawl_depth": depth,
                            "priority": priority,
                            "page_category": category,
                            "discovery_source": source,
                            "discovery_status": "discovered",
                            "http_status": http_status,
                            "error_details": None,
                        }
                        results.append(discovered_item)
                        if on_page_discovered is not None:
                            with suppress(Exception):
                                on_page_discovered(discovered_item)
                        accessible_count += 1
                        final_failure = None

                        if accessible_count < max_pages and depth < max_crawl_depth:
                            for link in initial_regular:
                                if link not in visited and link not in queued:
                                    _push_candidate(link, depth + 1, source="internal_link")
                            for link in dynamic_regular:
                                if link not in visited and link not in queued:
                                    _push_candidate(link, depth + 1, source="dynamic_js")
                            for link in [*initial_pag, *dynamic_pag]:
                                if link not in visited and link not in queued:
                                    _push_candidate(link, depth + 1, source="pagination")
                        break
                    except Exception as exc:
                        error_details, should_retry = _classify_navigation_error(
                            exc,
                            blocked_reason=session.last_blocked_error,
                        )
                        priority, _ = classify_page_priority(target_url, crawl_depth=depth)
                        final_failure = {
                            "url": target_url,
                            "original_url": orig_url,
                            "canonical_url": None,
                            "title": "",
                            "crawl_depth": depth,
                            "priority": priority,
                            "page_category": classify_page_category(target_url, base_url=start_norm),
                            "discovery_source": source,
                            "discovery_status": "failed",
                            "http_status": None,
                            "error_details": error_details,
                        }
                        if should_retry and nav_attempt < max_nav_attempts:
                            if session.browser_disconnected or session.page_crashed:
                                break
                            logger.warning(
                                "Discovery attempt %d/%d failed for %s (%s); retrying",
                                nav_attempt,
                                max_nav_attempts,
                                target_url,
                                error_details,
                            )
                            page = await session.reset_page()
                            _attach_api_listener(page)
                            continue
                        logger.warning("Discovery failed for %s: %s", target_url, error_details)
                        break

                if final_failure is not None:
                    results.append(final_failure)
                    if on_page_discovered is not None:
                        with suppress(Exception):
                            on_page_discovered(final_failure)

        if discover_api_endpoints and on_api_endpoints is not None:
            with suppress(Exception):
                on_api_endpoints(list(discovered_apis.values()))
        return results

    return await _run_with_cancel_event(
        _run(),
        timeout_s=overall_timeout_s,
        cancel_event=cancel_event,
    )


def _run_discovery_in_proactor(
    base_url: str,
    max_pages: int,
    settings: MonitorSettings,
    allow_private_urls: bool,
    crawl_depth: int = 6,
    monitoring_scope: MonitoringScope = "same_domain",
    sitemap_url: str | None = None,
    query_param_rules: dict[str, Any] | None = None,
    discover_api_endpoints: bool = False,
    auth_config: dict[str, Any] | None = None,
    retry_urls: list[tuple[str, int]] | None = None,
    on_page_discovered: Callable[[dict[str, Any]], None] | None = None,
    on_api_endpoints: Callable[[list[dict[str, Any]]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> list[dict[str, Any]]:
    """Run Playwright site discovery inside a Windows ProactorEventLoop."""
    return asyncio.run(
        _discover_site_with_playwright(
            base_url,
            max_pages=max_pages,
            settings=settings,
            allow_private_urls=allow_private_urls,
            crawl_depth=crawl_depth,
            monitoring_scope=monitoring_scope,
            sitemap_url=sitemap_url,
            query_param_rules=query_param_rules,
            discover_api_endpoints=discover_api_endpoints,
            auth_config=auth_config,
            retry_urls=retry_urls,
            on_page_discovered=on_page_discovered,
            on_api_endpoints=on_api_endpoints,
            cancel_event=cancel_event,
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
        self._check_semaphores: dict[int, asyncio.Semaphore] = {}
        self._discovery_semaphores: dict[int, asyncio.Semaphore] = {}
        self.active_targets: set[str] = set()
        self._mutation_epoch: int = 0
        self._global_invalidated_before_epoch: int = 0
        self._target_invalidated_before_epoch: dict[str, int] = {}
        self._discovery_cancel_events: dict[str, threading.Event] = {}
        self._active_site_work: dict[str, int] = {}
        self._site_work_lock = threading.Lock()
        self._shutting_down: bool = False
        self._shutdown_event: threading.Event = threading.Event()
        self._active_tasks: set[asyncio.Task[Any]] = set()
        self._active_capture_events: set[threading.Event] = set()

    @property
    def is_shutting_down(self) -> bool:
        """Return True once graceful shutdown has been initiated."""
        return self._shutting_down or self._shutdown_event.is_set()

    def begin_shutdown(self) -> None:
        """Stop accepting new monitoring jobs and signal shutdown."""
        self._shutting_down = True
        self._shutdown_event.set()

    def reset_shutdown(self) -> None:
        """Clear shutdown state so monitoring can resume after a temporary stop/restart."""
        self._shutting_down = False
        self._shutdown_event.clear()

    def _register_active_task(self) -> asyncio.Task[Any] | None:
        task = asyncio.current_task()
        if task is not None:
            self._active_tasks.add(task)
        return task

    def _unregister_active_task(self, task: asyncio.Task[Any] | None) -> None:
        if task is not None:
            self._active_tasks.discard(task)

    def _begin_site_work(self, site_id: str | None) -> None:
        if site_id:
            with self._site_work_lock:
                self._active_site_work[site_id] = self._active_site_work.get(site_id, 0) + 1

    def _end_site_work(self, site_id: str | None) -> None:
        if site_id:
            with self._site_work_lock:
                if site_id in self._active_site_work:
                    remaining = self._active_site_work[site_id] - 1
                    if remaining <= 0:
                        self._active_site_work.pop(site_id, None)
                    else:
                        self._active_site_work[site_id] = remaining

    def is_site_work_active(self, site_id: str | None) -> bool:
        if not site_id:
            return False
        with self._site_work_lock:
            return self._active_site_work.get(site_id, 0) > 0

    def active_site_ids(self) -> set[str]:
        with self._site_work_lock:
            return {sid for sid, count in self._active_site_work.items() if count > 0}

    async def shutdown(self, grace_period_seconds: float | None = None) -> None:
        """Gracefully wait for active monitoring tasks, then cancel remaining captures cleanly."""
        self.begin_shutdown()
        grace = (
            float(self.settings.shutdown_grace_seconds)
            if grace_period_seconds is None
            else max(0.0, float(grace_period_seconds))
        )
        pending = {t for t in list(self._active_tasks) if not t.done()}
        if pending and grace > 0:
            _, pending = await asyncio.wait(pending, timeout=grace)

        if pending:
            for ev in list(self._active_capture_events):
                ev.set()
            for ev in list(self._discovery_cancel_events.values()):
                ev.set()
            for task in pending:
                task.cancel()
            with suppress(BaseException):
                await asyncio.wait(pending, timeout=5.0)

    def invalidate_inflight(
        self,
        *,
        site_id: str | None = None,
        target_ids: list[str] | None = None,
    ) -> int:
        """Signal active discovery/check tasks for deleted or cleared targets to abort writes."""
        self._mutation_epoch += 1
        epoch = self._mutation_epoch
        if site_id is not None:
            ev = self._discovery_cancel_events.get(site_id)
            if ev is not None:
                ev.set()
        else:
            self._global_invalidated_before_epoch = epoch
            for ev in list(self._discovery_cancel_events.values()):
                ev.set()
        for tid in target_ids or []:
            self._target_invalidated_before_epoch[tid] = epoch
        return epoch

    def _is_invalidated(self, target_id: str, run_epoch: int | None) -> bool:
        if run_epoch is None:
            return False
        if run_epoch < self._global_invalidated_before_epoch:
            return True
        if run_epoch < self._target_invalidated_before_epoch.get(target_id, 0):
            return True
        return False

    def _get_target_lock(self, target_id: str) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        key = (loop_id, target_id)
        lock = self._target_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._target_locks[key] = lock
        return lock

    def get_check_semaphore(self) -> asyncio.Semaphore:
        """Return the shared check concurrency semaphore bound to the active event loop."""
        loop_id = id(asyncio.get_running_loop())
        sem = self._check_semaphores.get(loop_id)
        if sem is None:
            sem = asyncio.Semaphore(self.settings.max_concurrent_checks)
            self._check_semaphores[loop_id] = sem
        return sem

    def get_discovery_semaphore(self) -> asyncio.Semaphore:
        """Return the shared site-discovery semaphore bound to the active event loop.

        When max_concurrent_checks is 1 (e.g., 512MB containers), share the check semaphore
        so discovery and scheduled/manual checks never launch concurrent Chromium instances.
        """
        if self.settings.max_concurrent_checks <= 1:
            return self.get_check_semaphore()
        loop_id = id(asyncio.get_running_loop())
        sem = self._discovery_semaphores.get(loop_id)
        if sem is None:
            sem = asyncio.Semaphore(max(1, min(2, self.settings.max_concurrent_checks)))
            self._discovery_semaphores[loop_id] = sem
        return sem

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
        baseline_resources_hash: str | None = None,
        baseline_viewport_phash: str | None = None,
        baseline_api_hash: str | None = None,
        baseline_layout: list[dict[str, Any]] | None = None,
        force_visual_check: bool = False,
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
                if tier1 == "no_change" and baseline_resources_hash:
                    res_fp = extract_resource_and_style_fingerprints(
                        initial_state.html,
                        base_url=initial_state.final_url,
                        live_styles=initial_state.live_styles,
                    )
                    if res_fp["resources_hash"] != baseline_resources_hash:
                        tier1 = "visual_only"
                if tier1 != "no_change":
                    if target.noise_confirm_delay_ms > 0:
                        await asyncio.sleep(target.noise_confirm_delay_ms / 1000.0)
                    confirm_state = await confirm_cb()
                    if not confirm_state.api_responses and initial_state.api_responses:
                        confirm_state.api_responses = list(initial_state.api_responses)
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

        if self.is_shutting_down:
            raise asyncio.CancelledError("Monitoring service is shutting down.")

        capture_cancel = threading.Event()
        self._active_capture_events.add(capture_cancel)
        try:
            running_loop = asyncio.get_running_loop()
            if sys.platform == "win32" and not isinstance(running_loop, asyncio.ProactorEventLoop):
                worker_task = asyncio.ensure_future(
                    asyncio.to_thread(
                        _run_playwright_in_proactor,
                        target,
                        self.settings,
                        has_baseline,
                        baseline_fp,
                        baseline_dom,
                        baseline_png,
                        baseline_resources_hash,
                        baseline_viewport_phash,
                        baseline_api_hash,
                        baseline_layout,
                        force_visual_check,
                        capture_cancel,
                    )
                )
                try:
                    return await asyncio.shield(worker_task)
                except asyncio.CancelledError:
                    capture_cancel.set()
                    with suppress(BaseException):
                        await asyncio.wait_for(
                            worker_task,
                            timeout=min(5.0, max(1.0, float(self.settings.shutdown_grace_seconds))),
                        )
                    raise
            try:
                return await _capture_and_evaluate_with_playwright(
                    target,
                    self.settings,
                    has_baseline=has_baseline,
                    baseline_fp=baseline_fp,
                    baseline_dom=baseline_dom,
                    baseline_png=baseline_png,
                    baseline_resources_hash=baseline_resources_hash,
                    baseline_viewport_phash=baseline_viewport_phash,
                    baseline_api_hash=baseline_api_hash,
                    baseline_layout=baseline_layout,
                    force_visual_check=force_visual_check,
                    cancel_event=capture_cancel,
                )
            except asyncio.CancelledError:
                capture_cancel.set()
                raise
        finally:
            self._active_capture_events.discard(capture_cancel)

    async def run_check(
        self,
        target_id: str,
        *,
        force_visual_check: bool = False,
    ) -> MonitorCheckRecord:
        """Run a full monitoring check against a target without overlapping checks for the same target."""
        active_task = self._register_active_task()
        try:
            run_epoch = self._mutation_epoch

            def _load_initial() -> tuple[MonitorTarget | None, PageSnapshotRecord | None, Any]:
                tgt = self.storage.get_target(target_id)
                if tgt is None:
                    return None, None, None
                bsnap = self.storage.get_active_baseline_page_snapshot(target_id)
                bver = self.storage.get_active_baseline_version(target_id)
                return tgt, bsnap, bver

            target, baseline_snap, baseline_ver = await asyncio.to_thread(_load_initial)
            if target is None:
                raise KeyError(f"Monitor target '{target_id}' not found.")

            check_id = str(uuid.uuid4())
            started_at = utc_now_iso()

            if self.is_shutting_down:
                completed_at = utc_now_iso()
                return MonitorCheckRecord(
                    check_id=check_id,
                    target_id=target_id,
                    checked_at=completed_at,
                    started_at=started_at,
                    completed_at=completed_at,
                    duration_seconds=0.0,
                    status="failed",
                    execution_status="FAILED",
                    capture_status="cancelled",
                    comparison_status="skipped",
                    screenshot_generation_status="skipped_failed",
                    baseline_version_number=baseline_ver.version_number if baseline_ver else None,
                    baseline_snapshot_id=baseline_snap.snapshot_id if baseline_snap else None,
                    url=target.url,
                    error_details=(
                        f"CancelledError: Service shutting down; check skipped for {target.url}; "
                        "baseline preserved."
                    ),
                )

            if not self._is_invalidated(target_id, run_epoch):
                await asyncio.to_thread(
                    self.storage.record_check,
                    MonitorCheckRecord(
                        check_id=check_id,
                        target_id=target_id,
                        checked_at=started_at,
                        started_at=started_at,
                        duration_seconds=0.0,
                        status="pending",
                        execution_status="PENDING",
                        capture_status="pending",
                        comparison_status="pending",
                        screenshot_generation_status="pending",
                        baseline_version_number=baseline_ver.version_number if baseline_ver else None,
                        baseline_snapshot_id=baseline_snap.snapshot_id if baseline_snap else None,
                        url=target.url,
                    ),
                )

            async with self._get_target_lock(target_id):
                if self._is_invalidated(target_id, run_epoch) or self.is_shutting_down:
                    completed_at = utc_now_iso()
                    return MonitorCheckRecord(
                        check_id=check_id,
                        target_id=target_id,
                        checked_at=completed_at,
                        started_at=started_at,
                        completed_at=completed_at,
                        duration_seconds=0.0,
                        status="failed",
                        execution_status="FAILED",
                        capture_status="cancelled",
                        comparison_status="skipped",
                        screenshot_generation_status="skipped_failed",
                        baseline_version_number=baseline_ver.version_number if baseline_ver else None,
                        baseline_snapshot_id=baseline_snap.snapshot_id if baseline_snap else None,
                        url=target.url,
                        error_details=(
                            "CancelledError: Service shutting down before check started; baseline preserved."
                            if self.is_shutting_down
                            else "Target was deleted or cleared before check started."
                        ),
                    )
                target = await asyncio.to_thread(self.storage.get_target, target_id)
                if target is None:
                    raise KeyError(f"Monitor target '{target_id}' not found.")
                self.active_targets.add(target_id)
                try:
                    rec = await self._run_check_locked(
                        target,
                        check_id=check_id,
                        started_at=started_at,
                        run_epoch=run_epoch,
                        force_visual_check=force_visual_check,
                    )
                    logger.info(
                        "run_check finished (target=%s, status=%s, duration=%.2fs, active_browsers=%d, rss_mb=%s)",
                        target.url,
                        rec.status,
                        rec.duration_seconds,
                        get_active_browser_sessions(),
                        get_process_memory_mb(),
                    )
                    return rec
                finally:
                    self.active_targets.discard(target_id)
                    gc.collect()
        finally:
            self._unregister_active_task(active_task)

    async def _run_check_locked(
        self,
        target: MonitorTarget,
        *,
        check_id: str | None = None,
        started_at: str | None = None,
        run_epoch: int | None = None,
        force_visual_check: bool = False,
    ) -> MonitorCheckRecord:
        target_id = target.target_id
        started = time.perf_counter()
        check_id = check_id or str(uuid.uuid4())
        checked_at = started_at or utc_now_iso()
        baseline_num: int | None = None
        baseline_snap_id: str | None = None
        stage = "capturing"
        def _prepare_check_context() -> tuple[Any, Any, dict[str, Any] | None, bytes | None, int]:
            lv = self.storage.get_active_baseline_version(target_id)
            p3 = self.storage.get_active_baseline_page_snapshot(target_id)
            bdom = self.storage.load_dom_snapshot(lv) if lv else None
            bpng: bytes | None = None
            if lv is not None:
                with suppress(OSError):
                    bpng = self.storage.load_screenshot_bytes(lv)
            pchecks = self.storage.count_checks(target_id)
            return lv, p3, bdom, bpng, pchecks

        try:
            latest_version, prev_phase3_snap, baseline_dom, baseline_png, prior_check_count = (
                await asyncio.to_thread(_prepare_check_context)
            )
            baseline_num = latest_version.version_number if latest_version else None
            baseline_snap_id = prev_phase3_snap.snapshot_id if prev_phase3_snap else None

            if not self._is_invalidated(target_id, run_epoch):
                await asyncio.to_thread(
                    self.storage.record_check,
                    MonitorCheckRecord(
                        check_id=check_id,
                        target_id=target_id,
                        checked_at=checked_at,
                        started_at=checked_at,
                        duration_seconds=round(time.perf_counter() - started, 3),
                        status="capturing",
                        execution_status="CAPTURING",
                        capture_status="capturing",
                        comparison_status="pending",
                        screenshot_generation_status="pending",
                        baseline_version_number=baseline_num,
                        baseline_snapshot_id=baseline_snap_id,
                        url=target.url,
                    ),
                )

            periodic_visual_due = bool(
                force_visual_check
                or (
                    self.settings.enable_periodic_visual_check
                    and prior_check_count > 0
                    and ((prior_check_count + 1) % self.settings.visual_verify_every_n_checks == 0)
                )
            )
            baseline_vp_phash = (
                str(latest_version.change_summary.get("viewport_phash"))
                if latest_version and latest_version.change_summary.get("viewport_phash")
                else None
            )
            captured = await self._acquire_capture(
                target,
                has_baseline=latest_version is not None,
                baseline_fp=latest_version.fingerprints if latest_version else None,
                baseline_dom=baseline_dom,
                baseline_png=baseline_png,
                baseline_resources_hash=prev_phase3_snap.resources_hash if prev_phase3_snap else None,
                baseline_viewport_phash=baseline_vp_phash,
                baseline_api_hash=prev_phase3_snap.api_hash if prev_phase3_snap else None,
                baseline_layout=prev_phase3_snap.layout if prev_phase3_snap else None,
                force_visual_check=periodic_visual_due,
            )
            if self._is_invalidated(target_id, run_epoch) or (await asyncio.to_thread(self.storage.get_target, target_id)) is None:
                completed_at = utc_now_iso()
                return MonitorCheckRecord(
                    check_id=check_id,
                    target_id=target_id,
                    checked_at=completed_at,
                    started_at=checked_at,
                    completed_at=completed_at,
                    duration_seconds=round(time.perf_counter() - started, 3),
                    status="failed",
                    execution_status="FAILED",
                    capture_status="cancelled",
                    comparison_status="skipped",
                    screenshot_generation_status="skipped_failed",
                    url=target.url,
                    error_details="Target was deleted or cleared during capture.",
                )
            state: CapturedPageState = captured["state"]
            snapshot: dict[str, Any] = captured["snapshot"]
            fingerprints = captured["fingerprints"]
            confirm_state: CapturedPageState | None = captured["confirm_state"]
            confirm_snapshot: dict[str, Any] | None = captured["confirm_snapshot"]

            stage = "comparing"
            await asyncio.to_thread(
                self.storage.record_check,
                MonitorCheckRecord(
                    check_id=check_id,
                    target_id=target_id,
                    checked_at=checked_at,
                    started_at=checked_at,
                    duration_seconds=round(time.perf_counter() - started, 3),
                    status="comparing",
                    execution_status="COMPARING",
                    capture_status="completed",
                    comparison_status="comparing",
                    screenshot_generation_status="pending",
                    baseline_version_number=baseline_num,
                    baseline_snapshot_id=baseline_snap_id,
                    url=target.url,
                    final_url=state.final_url,
                    page_title=state.page_title,
                    fingerprints=fingerprints,
                ),
            )

            def _compare_and_persist_sync() -> MonitorCheckRecord:
                nonlocal state, snapshot, fingerprints
                if latest_version is None:
                    v1_summary: dict[str, Any] = {"baseline": True}
                    if state.viewport_screenshot_bytes:
                        v1_summary["viewport_phash"] = compute_phash(state.viewport_screenshot_bytes)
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
                        change_summary=v1_summary,
                    )
                    self._persist_phase3_and_detect_changes(
                        target,
                        state,
                        prev_phase3_snap,
                        current_screenshot_path=saved_v1.screenshot_path,
                    )
                    _, page_id = self.storage.get_site_page_for_target(target_id)
                    latest_snap = self.storage.get_latest_page_snapshot(page_id)
                    completed_at = utc_now_iso()
                    record = MonitorCheckRecord(
                        check_id=check_id,
                        target_id=target_id,
                        checked_at=completed_at,
                        started_at=checked_at,
                        completed_at=completed_at,
                        duration_seconds=round(time.perf_counter() - started, 3),
                        status="baseline_saved",
                        execution_status="UNCHANGED",
                        capture_status="completed",
                        comparison_status="skipped",
                        screenshot_generation_status="baseline_saved",
                        baseline_version_number=None,
                        new_version_number=saved_v1.version_number,
                        baseline_snapshot_id=None,
                        new_snapshot_id=latest_snap.snapshot_id if latest_snap else None,
                        url=target.url,
                        final_url=state.final_url,
                        page_title=state.page_title,
                        fingerprints=fingerprints,
                        tier1_decision="baseline",
                    )
                    return self._finalize_check(target, record, run_epoch=run_epoch)

                tier1 = classify_tier1(
                    latest_version.fingerprints,
                    fingerprints,
                    phash_threshold=self.settings.phash_threshold,
                )
                res_fp = extract_resource_and_style_fingerprints(
                    state.html,
                    base_url=state.final_url,
                    live_styles=state.live_styles,
                )
                resources_changed = bool(
                    prev_phase3_snap is not None
                    and prev_phase3_snap.resources_hash
                    and res_fp["resources_hash"] != prev_phase3_snap.resources_hash
                    and compare_visual_resources_and_styles(
                        prev_phase3_snap,
                        {"resources": res_fp},
                    ).get("has_visual_changes")
                )
                _, curr_api_hash = extract_api_snapshot(state.api_responses)
                api_changed = bool(
                    prev_phase3_snap is not None
                    and curr_api_hash != (prev_phase3_snap.api_hash or "")
                )
                layout_only_changed = False
                if prev_phase3_snap is not None and state.live_elements:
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
                    layout_only_changed = bool(layout_only_diff["has_layout_changes"])

                periodic_visual_hit: tuple[float, float, list[ChangedRegion], list[dict[str, Any]]] | None = None
                if tier1 == "no_change" and not resources_changed and not layout_only_changed and not api_changed:
                    if periodic_visual_due and baseline_png is not None:
                        ssim_chk, ratio_chk, regions_chk, ocr_chk = analyze_visual_diff(
                            baseline_png,
                            state.screenshot_bytes,
                            settings=self.settings,
                            visual_elements=snapshot.get("visual_elements"),
                            dom_only_visual_hint=True,
                            ignore_regions=state.noise_boxes,
                            ocr_fn=lambda _: (None, "skipped"),
                        )
                        if regions_chk or (ssim_chk < self.settings.ssim_threshold and ratio_chk > 0):
                            periodic_visual_hit = (ssim_chk, ratio_chk, regions_chk, ocr_chk)
                            tier1 = "visual_only"
                    if tier1 == "no_change":
                        if prev_phase3_snap is None:
                            self._persist_phase3_and_detect_changes(
                                target,
                                state,
                                None,
                                current_screenshot_path=latest_version.screenshot_path,
                            )
                        completed_at = utc_now_iso()
                        record = MonitorCheckRecord(
                            check_id=check_id,
                            target_id=target_id,
                            checked_at=completed_at,
                            started_at=checked_at,
                            completed_at=completed_at,
                            duration_seconds=round(time.perf_counter() - started, 3),
                            status="unchanged",
                            execution_status="UNCHANGED",
                            capture_status="completed",
                            comparison_status="completed",
                            screenshot_generation_status="skipped_unchanged",
                            baseline_version_number=baseline_num,
                            new_version_number=None,
                            baseline_snapshot_id=baseline_snap_id,
                            url=target.url,
                            final_url=state.final_url,
                            page_title=state.page_title,
                            fingerprints=fingerprints,
                            tier1_decision="no_change",
                        )
                        return self._finalize_check(target, record, run_epoch=run_epoch)
                elif tier1 == "no_change":
                    tier1 = "dom_only" if api_changed else "visual_only"

                assert baseline_dom is not None
                semantic_changes: list[SemanticChange] = []
                changed_regions: list[ChangedRegion] = []
                ocr_findings: list[dict[str, Any]] = []
                ssim_score: float | None = None
                visual_diff_ratio: float | None = None

                if tier1 in {"dom_only", "both"}:
                    semantic_changes = analyze_semantic_dom_diff(baseline_dom, snapshot)

                if periodic_visual_hit is not None:
                    ssim_score, visual_diff_ratio, changed_regions, ocr_findings = periodic_visual_hit
                elif (
                    tier1 in {"visual_only", "both"} or resources_changed or layout_only_changed
                ) and baseline_png is not None:
                    ssim_score, visual_diff_ratio, changed_regions, ocr_findings = analyze_visual_diff(
                        baseline_png,
                        state.screenshot_bytes,
                        settings=self.settings,
                        visual_elements=snapshot.get("visual_elements"),
                        dom_only_visual_hint=(tier1 == "visual_only"),
                        ignore_regions=state.noise_boxes,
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
                    if not confirm_state.api_responses and state.api_responses:
                        confirm_state.api_responses = list(state.api_responses)
                    state = confirm_state
                    snapshot = confirm_snapshot
                    fingerprints = compute_fingerprints(snapshot, state.screenshot_bytes)
                    res_fp = extract_resource_and_style_fingerprints(
                        state.html,
                        base_url=state.final_url,
                        live_styles=state.live_styles,
                    )
                    resources_changed = bool(
                        prev_phase3_snap is not None
                        and prev_phase3_snap.resources_hash
                        and res_fp["resources_hash"] != prev_phase3_snap.resources_hash
                        and compare_visual_resources_and_styles(
                            prev_phase3_snap,
                            {"resources": res_fp},
                            visual_diff={"has_pixel_changes": bool(changed_regions)},
                        ).get("has_visual_changes")
                    )
                elif resources_changed and prev_phase3_snap is not None:
                    resources_changed = bool(
                        compare_visual_resources_and_styles(
                            prev_phase3_snap,
                            {"resources": res_fp},
                            visual_diff={"has_pixel_changes": bool(changed_regions)},
                        ).get("has_visual_changes")
                    )

                if not semantic_changes and not changed_regions and not resources_changed and not layout_only_changed and not api_changed:
                    completed_at = utc_now_iso()
                    record = MonitorCheckRecord(
                        check_id=check_id,
                        target_id=target_id,
                        checked_at=completed_at,
                        started_at=checked_at,
                        completed_at=completed_at,
                        duration_seconds=round(time.perf_counter() - started, 3),
                        status="unchanged",
                        execution_status="UNCHANGED",
                        capture_status="completed",
                        comparison_status="completed",
                        screenshot_generation_status="skipped_unchanged",
                        baseline_version_number=baseline_num,
                        new_version_number=None,
                        baseline_snapshot_id=baseline_snap_id,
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
                    return self._finalize_check(target, record, run_epoch=run_epoch)

                visual_diff_payload = (
                    {
                        "has_pixel_changes": True,
                        "ssim_score": ssim_score,
                        "visual_diff_ratio": visual_diff_ratio,
                        "region_count": len(changed_regions),
                        "summary_text": f"Visual change across {len(changed_regions)} region(s).",
                    }
                    if changed_regions
                    else None
                )

                classifications = summarize_classifications(
                    semantic_changes,
                    changed_regions,
                    ocr_findings,
                )
                if not classifications and (resources_changed or layout_only_changed or api_changed):
                    if api_changed and not resources_changed and not layout_only_changed:
                        classifications = ["api_data_changed"]
                    else:
                        classifications = ["layout_changed" if layout_only_changed else "css_or_visual_changed"]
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
                        **(
                            {"viewport_phash": compute_phash(state.viewport_screenshot_bytes)}
                            if state.viewport_screenshot_bytes
                            else {}
                        ),
                    },
                    force=bool(resources_changed or layout_only_changed or changed_regions or api_changed),
                )
                emitted_event = self._persist_phase3_and_detect_changes(
                    target,
                    state,
                    prev_phase3_snap,
                    current_screenshot_path=saved_version.screenshot_path,
                    prior_version_number=baseline_num,
                    visual_diff=visual_diff_payload,
                )
                emitted_evidence = (
                    self.storage.get_change_evidence_by_event(emitted_event.event_id)
                    if emitted_event is not None
                    else None
                )
                categories: list[str] = []
                if emitted_event is not None:
                    categories.append(emitted_event.change_category)
                for item in classifications:
                    if item not in categories:
                        categories.append(item)
                completed_at = utc_now_iso()
                record = MonitorCheckRecord(
                    check_id=check_id,
                    target_id=target_id,
                    checked_at=completed_at,
                    started_at=checked_at,
                    completed_at=completed_at,
                    duration_seconds=round(time.perf_counter() - started, 3),
                    status="changed" if created else "unchanged",
                    execution_status="CHANGED" if created else "UNCHANGED",
                    capture_status="completed",
                    comparison_status="completed",
                    screenshot_generation_status=(
                        emitted_evidence.screenshot_generation_status
                        if emitted_evidence is not None
                        else ("skipped_unchanged" if not created else "not_run")
                    ),
                    baseline_version_number=baseline_num,
                    new_version_number=saved_version.version_number if created else None,
                    baseline_snapshot_id=baseline_snap_id,
                    new_snapshot_id=emitted_event.current_snapshot_id if emitted_event is not None else None,
                    url=target.url,
                    final_url=state.final_url,
                    page_title=state.page_title,
                    fingerprints=fingerprints,
                    tier1_decision=tier1,
                    ssim_score=ssim_score,
                    visual_diff_ratio=visual_diff_ratio,
                    change_categories=categories,
                    change_classifications=classifications,
                    changed_regions=changed_regions,
                    semantic_changes=semantic_changes,
                    ocr_findings=ocr_findings,
                    noise_filtered_count=noise_filtered_count,
                )
                return self._finalize_check(target, record, run_epoch=run_epoch)

            return await asyncio.to_thread(_compare_and_persist_sync)

        except JourneyBlockedError as exc:
            logger.warning("Change monitor blocked by anti-bot gate for %s: %s", target.url, exc)
            completed_at = utc_now_iso()
            record = MonitorCheckRecord(
                check_id=check_id,
                target_id=target_id,
                checked_at=completed_at,
                started_at=checked_at,
                completed_at=completed_at,
                duration_seconds=round(time.perf_counter() - started, 3),
                status="blocked",
                execution_status="FAILED",
                capture_status="blocked",
                comparison_status="failed" if stage == "comparing" else "skipped",
                screenshot_generation_status="skipped_failed",
                baseline_version_number=baseline_num,
                baseline_snapshot_id=baseline_snap_id,
                url=target.url,
                error_details=str(exc),
            )
            return await asyncio.to_thread(self._finalize_check, target, record, run_epoch=run_epoch)

        except BrowserCrashError as exc:
            logger.warning("Change monitor browser crashed/disconnected for %s: %s", target.url, exc)
            completed_at = utc_now_iso()
            record = MonitorCheckRecord(
                check_id=check_id,
                target_id=target_id,
                checked_at=completed_at,
                started_at=checked_at,
                completed_at=completed_at,
                duration_seconds=round(time.perf_counter() - started, 3),
                status="failed",
                execution_status="FAILED",
                capture_status="completed" if stage == "comparing" else "failed",
                comparison_status="failed" if stage == "comparing" else "skipped",
                screenshot_generation_status="skipped_failed",
                baseline_version_number=baseline_num,
                baseline_snapshot_id=baseline_snap_id,
                url=target.url,
                error_details=f"BrowserCrashError: {exc} (URL: {target.url}); baseline preserved.",
            )
            return await asyncio.to_thread(self._finalize_check, target, record, run_epoch=run_epoch, retry_promptly=True)

        except TargetClosedError as exc:
            logger.warning("Change monitor target/browser closed during capture for %s: %s", target.url, exc)
            completed_at = utc_now_iso()
            record = MonitorCheckRecord(
                check_id=check_id,
                target_id=target_id,
                checked_at=completed_at,
                started_at=checked_at,
                completed_at=completed_at,
                duration_seconds=round(time.perf_counter() - started, 3),
                status="failed",
                execution_status="FAILED",
                capture_status="completed" if stage == "comparing" else "failed",
                comparison_status="failed" if stage == "comparing" else "skipped",
                screenshot_generation_status="skipped_failed",
                baseline_version_number=baseline_num,
                baseline_snapshot_id=baseline_snap_id,
                url=target.url,
                error_details=(
                    f"TargetClosedError: Browser page or context closed for {target.url} ({exc}); "
                    "baseline preserved."
                ),
            )
            return await asyncio.to_thread(self._finalize_check, target, record, run_epoch=run_epoch, retry_promptly=True)

        except (PlaywrightTimeoutError, TimeoutError) as exc:
            logger.warning("Change monitor timed out for %s: %s", target.url, exc)
            completed_at = utc_now_iso()
            record = MonitorCheckRecord(
                check_id=check_id,
                target_id=target_id,
                checked_at=completed_at,
                started_at=checked_at,
                completed_at=completed_at,
                duration_seconds=round(time.perf_counter() - started, 3),
                status="failed",
                execution_status="FAILED",
                capture_status="completed" if stage == "comparing" else "failed",
                comparison_status="failed" if stage == "comparing" else "skipped",
                screenshot_generation_status="skipped_failed",
                baseline_version_number=baseline_num,
                baseline_snapshot_id=baseline_snap_id,
                url=target.url,
                error_details=f"TimeoutError: Monitoring capture exceeded timeout for {target.url}; baseline preserved.",
            )
            return await asyncio.to_thread(self._finalize_check, target, record, run_epoch=run_epoch, retry_promptly=True)

        except asyncio.CancelledError:
            logger.info("Change monitor cancelled for %s; baseline preserved.", target.url)
            completed_at = utc_now_iso()
            record = MonitorCheckRecord(
                check_id=check_id,
                target_id=target_id,
                checked_at=completed_at,
                started_at=checked_at,
                completed_at=completed_at,
                duration_seconds=round(time.perf_counter() - started, 3),
                status="failed",
                execution_status="FAILED",
                capture_status="cancelled",
                comparison_status="skipped",
                screenshot_generation_status="skipped_failed",
                baseline_version_number=baseline_num,
                baseline_snapshot_id=baseline_snap_id,
                url=target.url,
                error_details=f"CancelledError: Monitoring check cancelled for {target.url}; baseline preserved.",
            )
            with suppress(Exception):
                await asyncio.to_thread(self._finalize_check, target, record, run_epoch=run_epoch, retry_promptly=True)
            raise

        except Exception as exc:
            if _is_browser_crash_error(exc):
                logger.warning("Change monitor browser crash for %s: %s", target.url, exc)
                err_text = f"BrowserCrashError: {exc} (URL: {target.url}); baseline preserved."
                retry_soon = True
            elif _is_target_closed_error(exc):
                logger.warning("Change monitor target closed for %s: %s", target.url, exc)
                err_text = f"TargetClosedError: {exc} (URL: {target.url}); baseline preserved."
                retry_soon = True
            else:
                logger.exception("Change monitor failed for %s", target.url)
                err_text = traceback.format_exc()
                retry_soon = False
            completed_at = utc_now_iso()
            record = MonitorCheckRecord(
                check_id=check_id,
                target_id=target_id,
                checked_at=completed_at,
                started_at=checked_at,
                completed_at=completed_at,
                duration_seconds=round(time.perf_counter() - started, 3),
                status="failed",
                execution_status="FAILED",
                capture_status="completed" if stage == "comparing" else "failed",
                comparison_status="failed" if stage == "comparing" else "skipped",
                screenshot_generation_status="skipped_failed",
                baseline_version_number=baseline_num,
                baseline_snapshot_id=baseline_snap_id,
                url=target.url,
                error_details=err_text,
            )
            return await asyncio.to_thread(self._finalize_check, target, record, run_epoch=run_epoch, retry_promptly=retry_soon)

    def _load_valid_before_png_with_path(
        self,
        previous_snapshot: PageSnapshotRecord,
        target_id: str,
        prior_version_number: int | None,
    ) -> tuple[bytes | None, str | None, str | None]:
        """Reuse a valid pre-change screenshot and its stored object key without forging post-change captures."""
        if previous_snapshot.screenshot_path:
            data = self.storage.load_artifact_bytes(previous_snapshot.screenshot_path)
            if data:
                return data, None, previous_snapshot.screenshot_path

        if prior_version_number is not None:
            prior_version = self.storage.get_version(target_id, prior_version_number)
            if prior_version is not None:
                data = self.storage.load_artifact_bytes(prior_version.screenshot_path)
                if data:
                    return data, None, prior_version.screenshot_path

        return None, "Previous snapshot screenshot unavailable; before evidence omitted.", None

    def _load_valid_before_png(
        self,
        previous_snapshot: PageSnapshotRecord,
        target_id: str,
        prior_version_number: int | None,
    ) -> tuple[bytes | None, str | None]:
        data, note, _ = self._load_valid_before_png_with_path(
            previous_snapshot,
            target_id,
            prior_version_number,
        )
        return data, note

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
        """Apply policy-driven screenshot evidence generation (API-only skip, minor diff-only, major full)."""
        existing = self.storage.get_change_evidence_by_event(event.event_id)
        if existing is not None:
            return existing

        try:
            capture_mode: CaptureMode = (
                "viewport"
                if state.has_overlay_or_fixed_state and state.viewport_screenshot_bytes
                else "full_page"
            )
            is_api_only_event = (
                event.change_category.startswith("api_")
                and previous_snapshot.page_hash == current_snapshot.page_hash
                and previous_snapshot.resources_hash == current_snapshot.resources_hash
                and previous_snapshot.visual_hash == current_snapshot.visual_hash
            )
            if is_api_only_event:
                return self.storage.save_change_evidence(
                    event=event,
                    capture_mode=capture_mode,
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
                    difference_summary={
                        "summary_text": "Public JSON/API data change; screenshots skipped by evidence policy."
                    },
                    evidence_status="ready",
                    evidence_policy="api_only_no_screenshots",
                    screenshot_generation_status="skipped_api_only",
                )

            after_png = (
                state.viewport_screenshot_bytes
                if capture_mode == "viewport" and state.viewport_screenshot_bytes
                else state.screenshot_bytes
            )
            if not after_png:
                raise ValueError("After screenshot bytes are empty.")

            before_png, before_note, before_ref_path = self._load_valid_before_png_with_path(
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

            is_minor_event = event.severity == "minor"
            if is_minor_event:
                # Minor events reuse previous-version screenshot reference and generate only diff.png.
                evidence_policy = "minor_diff_only"
                shot_gen_status = (
                    "minor_diff_only" if before_png is not None else "partial_missing_before"
                )
                persisted_before_png = None
                persisted_after_png = None
                reuse_before_path = before_ref_path
            else:
                evidence_policy = "major_full_evidence" if event.severity in {"major", "critical"} else "full"
                shot_gen_status = (
                    "full_before_after_diff"
                    if before_png is not None
                    else "partial_missing_before"
                )
                persisted_before_png = before_png
                persisted_after_png = after_png
                reuse_before_path = None

            evidence = self.storage.save_change_evidence(
                event=event,
                capture_mode=capture_mode,
                viewport_width=target.viewport_width,
                viewport_height=target.viewport_height,
                page_url=target.url,
                final_url=state.final_url,
                captured_at=state.captured_at,
                before_png=persisted_before_png,
                after_png=persisted_after_png,
                diff_png=diff_png,
                difference_percentage=diff_pct,
                changed_regions=changed_regions,
                difference_summary=diff_summary,
                evidence_status=evidence_status,  # type: ignore[arg-type]
                reuse_before_screenshot_path=reuse_before_path,
                evidence_policy=evidence_policy,
                screenshot_generation_status=shot_gen_status,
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
        visual_diff: dict[str, Any] | None = None,
    ) -> ChangeEventRecord | None:
        """Process snapshot, compare against previous snapshot, emit event and evidence when confirmed."""
        site_id, page_id = self.storage.get_site_page_for_target(target.target_id)
        processed = process_dom_snapshot(
            state.html,
            url=state.final_url,
            page_title=state.page_title,
            live_elements=state.live_elements,
            live_styles=state.live_styles,
            api_responses=state.api_responses,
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
                raw_html=state.html,
            )
            return None

        detection = detect_snapshot_changes(
            previous_snapshot,
            processed,
            position_threshold_px=self.settings.layout_position_threshold_px,
            size_threshold_px=self.settings.layout_size_threshold_px,
            major_shift_ratio=self.settings.layout_major_shift_ratio,
            visual_diff=visual_diff,
            severity_rules=self.settings.severity_rules,
        )
        if not detection["has_changes"]:
            return None

        has_layout = bool(detection["layout_diff"].get("has_layout_changes"))
        has_visual = bool((detection.get("resource_diff") or {}).get("has_visual_changes"))
        has_api = bool((detection.get("api_diff") or {}).get("has_api_changes"))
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
            raw_html=state.html,
            force=bool(has_layout or has_visual or has_api),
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

    def _finalize_check(
        self,
        target: MonitorTarget,
        record: MonitorCheckRecord,
        *,
        run_epoch: int | None = None,
        retry_promptly: bool = False,
    ) -> MonitorCheckRecord:
        if self._is_invalidated(target.target_id, run_epoch) or self.storage.get_target(target.target_id) is None:
            return record
        self.storage.record_check(record)
        next_run_at = (
            utc_now_iso()
            if retry_promptly and record.capture_status == "cancelled"
            else (
                compute_next_run_iso(min(target.interval_seconds, 15))
                if retry_promptly
                else compute_next_run_iso(target.interval_seconds)
            )
        )
        self.storage.update_target_schedule(
            target.target_id,
            checked_at=record.checked_at,
            next_run_at=next_run_at,
        )
        if record.status in {"failed", "blocked"}:
            self.storage.update_page_monitoring_outcome(
                target_id=target.target_id,
                monitoring_status="failed",
                last_scan_error=record.error_details or "Monitoring check failed.",
            )
        else:
            self.storage.update_page_monitoring_outcome(
                target_id=target.target_id,
                monitoring_status="monitored",
                last_successful_scan_at=record.completed_at or record.checked_at,
                clear_error=True,
            )
        return record

    async def discover_site(
        self,
        site_id: str,
        *,
        sitemap_url: str | None = None,
        crawl_depth: int | None = None,
        max_pages: int | None = None,
        monitor_interval_seconds: int | None = None,
        monitoring_scope: MonitoringScope | None = None,
        discover_api_endpoints: bool | None = None,
        register_for_monitoring: bool = True,
        defer_schedule: bool = False,
    ) -> SiteDiscoveryStatus:
        """Crawl a registered website via Sitemap + Playwright BFS, store classified pages, and register targets."""
        def _prepare_discovery() -> tuple[Any, dict[str, Any] | None, dict[str, Any], list[tuple[str, int]]]:
            site_obj = self.storage.get_site(site_id)
            if site_obj is None:
                raise KeyError(f"Registered site '{site_id}' not found.")
            eff_sm = sitemap_url if sitemap_url is not None else site_obj.sitemap_url
            eff_depth = crawl_depth if crawl_depth is not None else site_obj.crawl_depth
            eff_max = max_pages if max_pages is not None else site_obj.max_pages
            eff_int = (
                monitor_interval_seconds
                if monitor_interval_seconds is not None
                else site_obj.monitor_interval_seconds
            )
            eff_sc = monitoring_scope if monitoring_scope is not None else site_obj.monitoring_scope
            eff_api = (
                discover_api_endpoints
                if discover_api_endpoints is not None
                else site_obj.discover_api_endpoints
            )
            auth_cfg = self.storage.get_site_auth_config(site_id)
            self.storage.update_site_discovery_state(
                site_id,
                status="discovering",
                sitemap_url=eff_sm,
                crawl_depth=eff_depth,
                max_pages=eff_max,
                monitor_interval_seconds=eff_int,
                monitoring_scope=eff_sc,
                discover_api_endpoints=eff_api,
                discovery_started_at=utc_now_iso(),
                discovery_completed_at=None,
                discovery_error=None,
            )
            by_url = {p.url: p for p in self.storage.list_discovered_pages(site_id)}
            r_urls = [
                (p.url, p.crawl_depth)
                for p in by_url.values()
                if p.discovery_status == "failed"
            ]
            return site_obj, auth_cfg, by_url, r_urls

        site, auth_config, existing_by_url, retry_urls = await asyncio.to_thread(_prepare_discovery)

        effective_sitemap = sitemap_url if sitemap_url is not None else site.sitemap_url
        effective_depth = crawl_depth if crawl_depth is not None else site.crawl_depth
        effective_max_pages = max_pages if max_pages is not None else site.max_pages
        effective_interval = (
            monitor_interval_seconds
            if monitor_interval_seconds is not None
            else site.monitor_interval_seconds
        )
        effective_scope = monitoring_scope if monitoring_scope is not None else site.monitoring_scope
        effective_api_disc = (
            discover_api_endpoints
            if discover_api_endpoints is not None
            else site.discover_api_endpoints
        )
        allow_private = (
            self.settings.allow_private_urls
            if site.allow_private_urls is None
            else site.allow_private_urls
        )
        persist_lock = threading.Lock()
        persisted_urls: set[str] = set()
        accessible_count = 0
        root_error: str | None = None

        def _compute_priority_next_run(priority: PagePriority) -> str:
            if defer_schedule:
                return compute_next_run_iso(max(effective_interval, 300))
            if priority == "high":
                return utc_now_iso()
            delay_seconds = 2 if priority == "medium" else min(effective_interval, 8)
            return (
                (datetime.now(timezone.utc) + timedelta(seconds=delay_seconds))
                .replace(microsecond=0)
                .isoformat()
            )

        def _persist_discovered_item(
            item: dict[str, Any],
            *,
            check_site_discovering: bool,
        ) -> None:
            nonlocal accessible_count, root_error
            page_url = str(item["url"])
            discovery_status = item["discovery_status"]
            title = str(item.get("title") or "")
            crawl_depth_val = int(item.get("crawl_depth") or 0)
            priority: PagePriority = item.get("priority") or classify_page_priority(
                page_url,
                title=title,
                crawl_depth=crawl_depth_val,
            )[0]
            page_category: PageCategory = item.get("page_category") or classify_page_category(
                page_url,
                title=title,
                base_url=site.base_url,
            )
            discovery_source: DiscoverySource = item.get("discovery_source") or "internal_link"

            with persist_lock:
                if page_url in persisted_urls:
                    return
                if check_site_discovering:
                    live_site = self.storage.get_site(site_id)
                    if live_site is None or live_site.status != "discovering":
                        return
                persisted_urls.add(page_url)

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
                                    name=title or page_url,
                                    interval_preset="custom",
                                    custom_interval_seconds=effective_interval,
                                    allow_private_urls=site.allow_private_urls,
                                    priority=priority,
                                    initial_next_run_at=_compute_priority_next_run(priority),
                                    enabled=True,
                                )
                            )
                            target_id = target.target_id
                elif crawl_depth_val == 0 and root_error is None:
                    root_error = item.get("error_details")

                self.storage.upsert_discovered_page(
                    site_id=site_id,
                    url=page_url,
                    original_url=str(item.get("original_url") or page_url),
                    canonical_url=item.get("canonical_url"),
                    title=title,
                    crawl_depth=crawl_depth_val,
                    priority=priority,
                    page_category=page_category,
                    discovery_source=discovery_source,
                    discovery_status=discovery_status,
                    http_status=item.get("http_status"),
                    error_details=item.get("error_details"),
                    monitor_target_id=target_id,
                    query_param_rules=site.query_param_rules,
                )

        def _on_page_discovered(item: dict[str, Any]) -> None:
            if not cancel_event.is_set():
                _persist_discovered_item(item, check_site_discovering=True)

        def _on_api_endpoints(endpoints: list[dict[str, Any]]) -> None:
            if not cancel_event.is_set() and endpoints:
                self.storage.save_site_api_endpoints(site_id, endpoints)

        active_task = self._register_active_task()
        self._begin_site_work(site_id)
        cancel_event = threading.Event()
        self._discovery_cancel_events[site_id] = cancel_event
        self._active_capture_events.add(cancel_event)
        logger.info(
            "Site discovery starting (site_id=%s, url=%s, max_pages=%d, rss_mb=%s)",
            site_id,
            site.base_url,
            effective_max_pages,
            get_process_memory_mb(),
        )
        try:
            if self.is_shutting_down:
                raise asyncio.CancelledError("Monitoring service is shutting down.")

            async with self.get_discovery_semaphore():
                running_loop = asyncio.get_running_loop()
                if sys.platform == "win32" and not isinstance(running_loop, asyncio.ProactorEventLoop):
                    worker_task = asyncio.ensure_future(
                        asyncio.to_thread(
                            _run_discovery_in_proactor,
                            site.base_url,
                            effective_max_pages,
                            self.settings,
                            allow_private,
                            effective_depth,
                            effective_scope,
                            effective_sitemap,
                            site.query_param_rules,
                            effective_api_disc,
                            auth_config,
                            retry_urls,
                            _on_page_discovered,
                            _on_api_endpoints,
                            cancel_event,
                        )
                    )
                    try:
                        crawled = await asyncio.shield(worker_task)
                    except asyncio.CancelledError:
                        cancel_event.set()
                        with suppress(BaseException):
                            await asyncio.wait_for(
                                worker_task,
                                timeout=min(5.0, max(1.0, float(self.settings.shutdown_grace_seconds))),
                            )
                        raise
                else:
                    crawled = await _discover_site_with_playwright(
                        site.base_url,
                        max_pages=effective_max_pages,
                        settings=self.settings,
                        allow_private_urls=allow_private,
                        crawl_depth=effective_depth,
                        monitoring_scope=effective_scope,
                        sitemap_url=effective_sitemap,
                        query_param_rules=site.query_param_rules,
                        discover_api_endpoints=effective_api_disc,
                        auth_config=auth_config,
                        retry_urls=retry_urls,
                        on_page_discovered=_on_page_discovered,
                        on_api_endpoints=_on_api_endpoints,
                        cancel_event=cancel_event,
                    )

            def _finalize_discovery_sync() -> SiteDiscoveryStatus | None:
                current_site = self.storage.get_site(site_id)
                if current_site is None or cancel_event.is_set():
                    raise asyncio.CancelledError(f"Discovery cancelled or site '{site_id}' removed.")
                if current_site.status != "discovering":
                    status_obj = self.storage.get_site_discovery_status(site_id)
                    if status_obj is not None:
                        return status_obj
                    raise KeyError(f"Registered site '{site_id}' no longer exists.")

                for item in crawled:
                    _persist_discovered_item(item, check_site_discovering=False)

                final_status = "failed" if accessible_count == 0 and root_error else "completed"
                self.storage.update_site_discovery_state(
                    site_id,
                    status=final_status,
                    discovery_completed_at=utc_now_iso(),
                    discovery_error=root_error if final_status == "failed" else None,
                )
                return None

            early_status = await asyncio.to_thread(_finalize_discovery_sync)
            if early_status is not None:
                return early_status
        except asyncio.CancelledError:
            cancel_event.set()
            raise
        except Exception as exc:
            logger.exception("Site discovery failed for %s", site.base_url)
            await asyncio.to_thread(
                self.storage.update_site_discovery_state,
                site_id,
                status="failed",
                discovery_completed_at=utc_now_iso(),
                discovery_error=str(exc),
            )
        finally:
            cancel_event.set()
            self._active_capture_events.discard(cancel_event)
            self._unregister_active_task(active_task)
            self._end_site_work(site_id)
            if self._discovery_cancel_events.get(site_id) is cancel_event:
                self._discovery_cancel_events.pop(site_id, None)
            logger.info(
                "Site discovery finished (site_id=%s, accessible=%d, active_browsers=%d, rss_mb=%s)",
                site_id,
                accessible_count,
                get_active_browser_sessions(),
                get_process_memory_mb(),
            )

        status_obj = await asyncio.to_thread(self.storage.get_site_discovery_status, site_id)
        assert status_obj is not None
        return status_obj

    def _build_scan_page_result_from_check(
        self,
        *,
        scan: ScanRunRecord,
        page_id: str | None,
        target_id: str | None,
        url: str,
        title: str,
        check_record: MonitorCheckRecord,
        previous_scan_number: int | None = None,
    ) -> ScanPageResultRecord:
        """Build human-readable ScanPageResultRecord strictly from real backend detection records."""
        result_id = str(uuid.uuid4())
        include_shots = scan.include_screenshots

        if check_record.status in {"failed", "blocked"}:
            return ScanPageResultRecord(
                result_id=result_id,
                scan_id=scan.scan_id,
                page_id=page_id,
                target_id=target_id,
                url=url,
                title=title or url,
                result_status="failed",
                check_id=check_record.check_id,
                previous_snapshot_id=check_record.baseline_snapshot_id,
                previous_version_number=check_record.baseline_version_number,
                screenshot_generation_status=check_record.screenshot_generation_status,
                summary_lines=[
                    check_record.error_details or "Page could not be captured during this scan."
                ],
                error_details=check_record.error_details or "Capture failed.",
                detected_at=check_record.completed_at or check_record.checked_at,
            )

        if check_record.status == "baseline_saved":
            snap_id = check_record.new_snapshot_id or check_record.baseline_snapshot_id
            snap_obj = self.storage.get_page_snapshot_by_id(snap_id) if snap_id else None
            shot_url = (
                f"/api/snapshots/{snap_id}/screenshot"
                if include_shots and snap_id and snap_obj and snap_obj.screenshot_path
                else None
            )
            ver = snap_obj.version_number if snap_obj else (check_record.new_version_number or 1)
            cap_at = snap_obj.captured_at if snap_obj else (check_record.completed_at or check_record.checked_at)
            return ScanPageResultRecord(
                result_id=result_id,
                scan_id=scan.scan_id,
                page_id=page_id,
                target_id=target_id,
                url=url,
                title=check_record.page_title or title or url,
                result_status="baseline",
                check_id=check_record.check_id,
                current_snapshot_id=snap_id,
                current_version_number=ver,
                screenshot_generation_status=check_record.screenshot_generation_status,
                previous_captured_at=None,
                current_captured_at=cap_at,
                comparison_label="Not available",
                snapshot_screenshot_url=shot_url,
                summary_lines=[
                    f"Initial baseline created (v{ver}) — no previous capture available."
                ],
                detected_at=check_record.completed_at or check_record.checked_at,
            )

        if check_record.status == "unchanged":
            snap_id = check_record.baseline_snapshot_id
            snap_obj = self.storage.get_page_snapshot_by_id(snap_id) if snap_id else None
            shot_url = (
                f"/api/snapshots/{snap_id}/screenshot"
                if include_shots and snap_id and snap_obj and snap_obj.screenshot_path
                else None
            )
            return ScanPageResultRecord(
                result_id=result_id,
                scan_id=scan.scan_id,
                page_id=page_id,
                target_id=target_id,
                url=url,
                title=check_record.page_title or title or url,
                result_status="unchanged",
                check_id=check_record.check_id,
                previous_snapshot_id=snap_id,
                current_snapshot_id=snap_id,
                previous_version_number=snap_obj.version_number if snap_obj else check_record.baseline_version_number,
                current_version_number=snap_obj.version_number if snap_obj else check_record.baseline_version_number,
                screenshot_generation_status=check_record.screenshot_generation_status,
                previous_captured_at=snap_obj.captured_at if snap_obj else None,
                current_captured_at=check_record.completed_at or check_record.checked_at,
                comparison_label=(
                    f"Scan #{previous_scan_number}"
                    if previous_scan_number is not None
                    else "Previous successful capture"
                ),
                snapshot_screenshot_url=shot_url,
                summary_lines=["Unchanged — no content, HTML, image, CSS/visual, or API changes detected."],
                detected_at=check_record.completed_at or check_record.checked_at,
            )

        # Changed page: synthesize accurate, non-hardcoded diff counts, categories, and details.
        curr_snap = (
            self.storage.get_page_snapshot_by_id(check_record.new_snapshot_id)
            if check_record.new_snapshot_id
            else (self.storage.get_latest_page_snapshot(page_id) if page_id else None)
        )
        prev_snap = (
            self.storage.get_page_snapshot_by_id(check_record.baseline_snapshot_id)
            if check_record.baseline_snapshot_id
            else None
        )
        matched_event: ChangeEventRecord | None = None
        if page_id:
            for ev in self.storage.list_change_events(page_id=page_id, limit=5, offset=0):
                if curr_snap and ev.current_snapshot_id == curr_snap.snapshot_id:
                    matched_event = ev
                    break
        evidence = (
            self.storage.get_change_evidence_by_event(matched_event.event_id)
            if matched_event is not None
            else None
        )

        details: list[dict[str, Any]] = []
        summary_lines: list[str] = []
        flags = {"text": False, "html": False, "image": False, "css_visual": False, "api": False}
        det_timestamp = (
            matched_event.detected_at
            if matched_event is not None
            else (check_record.completed_at or check_record.checked_at)
        )
        evidence_ref = (
            f"/api/events/{matched_event.event_id}/evidence"
            if matched_event is not None
            else (f"/api/checks/{check_record.check_id}" if check_record.check_id else None)
        )
        seen_detail_sigs: dict[tuple[str, str, str], int] = {}

        def _append_detail(entry: dict[str, Any], detection_method: str) -> None:
            sig = (
                str(entry.get("where") or "").strip().lower(),
                str(entry.get("previous_value") if entry.get("previous_value") is not None else ""),
                str(entry.get("current_value") if entry.get("current_value") is not None else ""),
            )
            if sig[1] or sig[2]:
                existing_idx = seen_detail_sigs.get(sig)
                if existing_idx is not None:
                    existing_entry = details[existing_idx]
                    prev_m = str(existing_entry.get("detection_method") or "")
                    methods = [m.strip() for m in prev_m.split(",") if m.strip()]
                    if detection_method not in methods:
                        methods.append(detection_method)
                        existing_entry["detection_method"] = ", ".join(methods)
                    return
                seen_detail_sigs[sig] = len(details)
            details.append(
                {
                    **entry,
                    "page_url": url,
                    "detection_method": detection_method,
                    "timestamp": det_timestamp,
                    "evidence_reference": evidence_ref,
                }
            )

        for sem in check_record.semantic_changes:
            is_price = sem.change_type == "price_changed"
            flags["text"] = True
            _append_detail(
                {
                    "category": "Text Changes",
                    "what": sem.summary,
                    "where": sem.parent_context or sem.selector_hint or sem.element_key or "Page content",
                    "previous_value": sem.old_value,
                    "current_value": sem.new_value,
                    "kind": "price" if is_price else sem.change_type,
                },
                "semantic_dom",
            )

        content_changes_n = len(check_record.semantic_changes)
        visual_changes_n = len(check_record.changed_regions)

        if prev_snap is not None and curr_snap is not None:
            merkle_diff = compare_merkle_hashes(prev_snap, curr_snap)
            affected = set(merkle_diff.get("affected_sections", []))
            entity_changes = compare_structured_entities(
                prev_snap,
                curr_snap,
                target_sections=affected if merkle_diff.get("page_changed") else set(),
            )
            layout_diff = detect_layout_changes(
                prev_snap,
                curr_snap,
                position_threshold_px=self.settings.layout_position_threshold_px,
                size_threshold_px=self.settings.layout_size_threshold_px,
                major_shift_ratio=self.settings.layout_major_shift_ratio,
            )
            resource_diff = compare_visual_resources_and_styles(prev_snap, curr_snap)
            api_diff = compare_api_snapshots(prev_snap, curr_snap)

            elem_diff = merkle_diff.get("element_diff") or {}
            added_elems = merkle_diff.get("added_elements") or elem_diff.get("added_elements") or []
            removed_elems = merkle_diff.get("removed_elements") or elem_diff.get("removed_elements") or []
            modified_elems = merkle_diff.get("modified_elements") or elem_diff.get("modified_elements") or []
            has_struct_change = bool(
                merkle_diff.get("added_sections")
                or merkle_diff.get("removed_sections")
                or merkle_diff.get("changed_sections")
                or added_elems
                or removed_elems
                or modified_elems
            )
            if has_struct_change:
                flags["html"] = True
                for sec in merkle_diff.get("added_sections", [])[:4]:
                    _append_detail(
                        {
                            "category": "HTML / Structure",
                            "what": f"Added page section '{sec}'",
                            "where": sec,
                            "previous_value": None,
                            "current_value": sec,
                            "kind": "added_section",
                        },
                        "merkle_tree",
                    )
                for sec in merkle_diff.get("removed_sections", [])[:4]:
                    _append_detail(
                        {
                            "category": "HTML / Structure",
                            "what": f"Removed page section '{sec}'",
                            "where": sec,
                            "previous_value": sec,
                            "current_value": None,
                            "kind": "removed_section",
                        },
                        "merkle_tree",
                    )
                for elem in modified_elems[:6]:
                    _append_detail(
                        {
                            "category": "HTML / Structure",
                            "what": f"Modified element '{elem.get('element_id')}' ({elem.get('element_type')})",
                            "where": str(elem.get("component_id") or "Page"),
                            "previous_value": elem.get("previous_hash"),
                            "current_value": elem.get("current_hash"),
                            "kind": "modified_element",
                        },
                        "merkle_tree",
                    )
                if not added_elems and not removed_elems and not modified_elems:
                    for sec in merkle_diff.get("changed_sections", [])[:4]:
                        _append_detail(
                            {
                                "category": "HTML / Structure",
                                "what": f"DOM structure or attributes updated in '{sec}'",
                                "where": sec,
                                "previous_value": (prev_snap.section_hashes or {}).get(sec),
                                "current_value": (curr_snap.section_hashes or {}).get(sec),
                                "kind": "changed_section",
                            },
                            "merkle_tree",
                        )

            for ch in entity_changes[:12]:
                etype = str(ch.get("entity_type") or "item")
                kind = str(ch.get("change_kind") or "modified")
                field_name = str(ch.get("change_field") or "")
                if etype == "images":
                    flags["image"] = True
                    cat_label = "Image Changes"
                elif etype in {"products", "prices"}:
                    flags["text"] = True
                    flags["html"] = True
                    cat_label = "Text Changes"
                elif etype in {"links", "buttons", "categories", "filters"}:
                    if field_name in {"href", "disabled", "action", "method", "fields"}:
                        flags["html"] = True
                        cat_label = "HTML / Structure"
                    else:
                        flags["text"] = True
                        flags["html"] = True
                        cat_label = "Text Changes"
                else:
                    flags["html"] = True
                    cat_label = "HTML / Structure"
                _append_detail(
                    {
                        "category": cat_label,
                        "what": f"{etype.title()} '{ch.get('entity_key')}' {kind}",
                        "where": str(ch.get("component_id") or "Page"),
                        "previous_value": ch.get("before"),
                        "current_value": ch.get("after"),
                        "kind": kind,
                    },
                    "structured_entity",
                )
            if not check_record.semantic_changes:
                content_changes_n += len(entity_changes)
                if merkle_diff.get("page_changed") and content_changes_n == 0 and not api_diff.get("has_api_changes"):
                    if prev_snap.dom_content_hash != curr_snap.dom_content_hash:
                        flags["text"] = True
                    else:
                        flags["html"] = True
                    content_changes_n = 1

            for rchange in resource_diff.get("changes", []):
                rkind = str(rchange.get("kind") or "")
                if rkind in {"image_replaced", "image_dimensions_changed"}:
                    flags["image"] = True
                    cat_label = "Image Changes"
                else:
                    flags["css_visual"] = True
                    cat_label = "CSS / Visual"
                _append_detail(
                    {
                        "category": cat_label,
                        "what": str(rchange.get("detail") or rkind.replace("_", " ").capitalize()),
                        "where": str(rchange.get("selector") or "Page styles"),
                        "previous_value": rchange.get("before"),
                        "current_value": rchange.get("after"),
                        "kind": rkind,
                    },
                    "css_and_resource",
                )

            if layout_diff.get("has_layout_changes"):
                flags["css_visual"] = True
                for kind_key in ("visibility_changes", "position_changes", "size_changes"):
                    for litem in (layout_diff.get(kind_key) or [])[:5]:
                        _append_detail(
                            {
                                "category": "CSS / Visual",
                                "what": f"{kind_key.replace('_', ' ').title()} on {litem.get('selector')}",
                                "where": str(litem.get("parent_component") or "Page layout"),
                                "previous_value": litem.get("before"),
                                "current_value": litem.get("after"),
                                "kind": kind_key,
                            },
                            "layout_geometry",
                        )
                visual_changes_n = max(
                    visual_changes_n,
                    len(resource_diff.get("changes", []))
                    + len(layout_diff.get("position_changes", []))
                    + len(layout_diff.get("size_changes", []))
                    + len(layout_diff.get("visibility_changes", [])),
                )
            elif resource_diff.get("changes"):
                visual_changes_n = max(visual_changes_n, len(resource_diff.get("changes", [])))

            if api_diff.get("has_api_changes"):
                flags["api"] = True
                for aitem in (api_diff.get("changes") or [])[:10]:
                    _append_detail(
                        {
                            "category": "API / Data",
                            "what": f"API {aitem.get('kind', 'updated')} at {aitem.get('path', 'payload')}",
                            "where": str(aitem.get("endpoint") or "Public JSON endpoint"),
                            "previous_value": aitem.get("before"),
                            "current_value": aitem.get("after"),
                            "kind": str(aitem.get("kind") or "modified"),
                        },
                        "network_api",
                    )
                content_changes_n += len(api_diff.get("changes") or [])

        if evidence and len(evidence.changed_regions) > 0:
            flags["css_visual"] = True
            visual_changes_n = max(visual_changes_n, len(evidence.changed_regions))
            if not any(d.get("category") == "CSS / Visual" for d in details):
                _append_detail(
                    {
                        "category": "CSS / Visual",
                        "what": f"Visual pixel differences detected ({len(evidence.changed_regions)} region(s))",
                        "where": "Rendered viewport / full page",
                        "previous_value": "Baseline screenshot",
                        "current_value": (
                            f"{evidence.difference_percentage:.2f}% pixel difference"
                            if evidence.difference_percentage is not None
                            else "Visual difference"
                        ),
                        "kind": "visual_pixel_changed",
                    },
                    "ssim_opencv",
                )

        if matched_event and matched_event.classification_reason:
            summary_lines.append(matched_event.classification_reason)
        if content_changes_n > 0:
            summary_lines.append(
                f"{content_changes_n} content/data change{'s' if content_changes_n != 1 else ''} detected."
            )
        if visual_changes_n > 0:
            summary_lines.append(
                f"{visual_changes_n} visual/style difference{'s' if visual_changes_n != 1 else ''} detected."
            )
        for d in details[:3]:
            if d["what"] and d["what"] not in summary_lines:
                prev_v = d.get("previous_value")
                curr_v = d.get("current_value")
                if isinstance(prev_v, str) and isinstance(curr_v, str) and len(prev_v) < 80 and len(curr_v) < 80:
                    summary_lines.append(f'{d["what"]}: "{prev_v}" → "{curr_v}"')
                else:
                    summary_lines.append(d["what"])

        before_url = (
            f"/api/events/{matched_event.event_id}/evidence/before"
            if include_shots and matched_event and evidence and evidence.before_screenshot_path
            else None
        )
        after_url = (
            f"/api/events/{matched_event.event_id}/evidence/after"
            if include_shots and matched_event and evidence and evidence.after_screenshot_path
            else None
        )
        diff_url = (
            f"/api/events/{matched_event.event_id}/evidence/diff"
            if include_shots and matched_event and evidence and evidence.diff_screenshot_path
            else None
        )
        snap_shot_url = (
            f"/api/snapshots/{curr_snap.snapshot_id}/screenshot"
            if include_shots and curr_snap and curr_snap.screenshot_path
            else None
        )

        return ScanPageResultRecord(
            result_id=result_id,
            scan_id=scan.scan_id,
            page_id=page_id,
            target_id=target_id,
            url=url,
            title=check_record.page_title or title or url,
            result_status="changed",
            check_id=check_record.check_id,
            previous_snapshot_id=prev_snap.snapshot_id if prev_snap else check_record.baseline_snapshot_id,
            current_snapshot_id=curr_snap.snapshot_id if curr_snap else check_record.new_snapshot_id,
            event_id=matched_event.event_id if matched_event else None,
            previous_version_number=prev_snap.version_number if prev_snap else check_record.baseline_version_number,
            current_version_number=curr_snap.version_number if curr_snap else check_record.new_version_number,
            content_change_count=content_changes_n,
            visual_change_count=visual_changes_n,
            change_categories=list(check_record.change_categories),
            category_flags=flags,
            summary_lines=summary_lines,
            change_details=details,
            screenshot_generation_status=(
                evidence.screenshot_generation_status
                if evidence is not None
                else check_record.screenshot_generation_status
            ),
            severity=matched_event.severity if matched_event else None,
            previous_captured_at=prev_snap.captured_at if prev_snap else None,
            current_captured_at=(
                curr_snap.captured_at
                if curr_snap
                else (check_record.completed_at or check_record.checked_at)
            ),
            comparison_label=(
                f"Scan #{previous_scan_number}"
                if previous_scan_number is not None
                else "Previous successful capture"
            ),
            before_screenshot_url=before_url,
            after_screenshot_url=after_url,
            diff_screenshot_url=diff_url,
            snapshot_screenshot_url=snap_shot_url,
            detected_at=matched_event.detected_at if matched_event else (check_record.completed_at or check_record.checked_at),
        )

    async def run_site_scan(self, scan_id: str) -> ScanRunRecord | None:
        """Execute a complete scan run (site discovery + queued per-page checks with retries) and persist results."""
        active_task = self._register_active_task()
        run_epoch = self._mutation_epoch
        scan = await asyncio.to_thread(self.storage.get_scan_run, scan_id)
        if scan is None:
            self._unregister_active_task(active_task)
            return None

        scan_site_id: str | None = scan.site_id
        self._begin_site_work(scan_site_id)
        prev_scan: ScanRunRecord | None = None
        logger.info(
            "Site scan starting (scan_id=%s, url=%s, max_pages=%d, rss_mb=%s)",
            scan_id,
            scan.url,
            scan.max_pages,
            get_process_memory_mb(),
        )

        def _scan_invalidated_sync() -> bool:
            return (
                run_epoch < self._global_invalidated_before_epoch
                or self.storage.get_scan_run(scan_id) is None
            )

        async def _scan_invalidated() -> bool:
            if run_epoch < self._global_invalidated_before_epoch:
                return True
            return (await asyncio.to_thread(self.storage.get_scan_run, scan_id)) is None

        try:
            if (await _scan_invalidated()) or self.is_shutting_down:
                return None

            def _init_scan_context() -> tuple[Any, ScanRunRecord | None]:
                site_obj = self.storage.get_site_by_base_url(scan.url)
                if site_obj is None:
                    site_obj = self.storage.register_site(
                        SiteRegisterRequest(
                            url=scan.url,
                            max_pages=scan.max_pages,
                            monitor_interval_seconds=3600,
                            allow_private_urls=self.settings.allow_private_urls,
                        )
                    )
                prev_obj = self.storage.get_latest_successful_scan(
                    site_id=site_obj.site_id,
                    url=scan.url,
                    before_scan_number=scan.scan_number,
                )
                has_prior = self.storage.site_has_snapshots(
                    site_id=site_obj.site_id,
                    url=scan.url,
                )
                b_desc = (
                    "Initial baseline created"
                    if (prev_obj is None and not has_prior)
                    else "Previous successful capture"
                )
                self.storage.update_scan_run(
                    scan_id,
                    site_id=site_obj.site_id,
                    previous_scan_id=prev_obj.scan_id if prev_obj else scan.previous_scan_id,
                    previous_scan_number=(
                        prev_obj.scan_number if prev_obj else scan.previous_scan_number
                    ),
                    baseline_description=b_desc,
                )
                return site_obj, prev_obj

            site, prev_scan = await asyncio.to_thread(_init_scan_context)
            if scan_site_id != site.site_id:
                self._end_site_work(scan_site_id)
                scan_site_id = site.site_id
                self._begin_site_work(scan_site_id)

            await self.discover_site(
                site.site_id,
                max_pages=scan.max_pages,
                monitor_interval_seconds=site.monitor_interval_seconds,
                register_for_monitoring=True,
                defer_schedule=True,
            )
            if await _scan_invalidated():
                return None

            def _load_scan_pages_and_prev() -> tuple[list[Any], dict[str, str], ScanRunRecord | None]:
                pages = self.storage.list_discovered_pages(site.site_id)[: scan.max_pages]
                primary_tid = next(
                    (p.monitor_target_id for p in pages if p.monitor_target_id),
                    None,
                )
                if primary_tid:
                    self.storage.update_scan_run(scan_id, target_id=primary_tid)
                if not pages:
                    latest_site = self.storage.get_site(site.site_id)
                    err_msg = (
                        (latest_site.discovery_error if latest_site else None)
                        or "No accessible pages were discovered for this website."
                    )
                    failed_run = self.storage.update_scan_run(
                        scan_id,
                        status="failed",
                        scan_status="failed",
                        is_baseline=False,
                        baseline_scan_id=(
                            (prev_scan.baseline_scan_id or prev_scan.scan_id)
                            if prev_scan is not None
                            else None
                        ),
                        baseline_description="Not available",
                        completed_at=utc_now_iso(),
                        error_details=err_msg,
                    )
                    return pages, {}, failed_run
                prev_map: dict[str, str] = {}
                if prev_scan is not None:
                    for prev_res in self.storage.list_scan_page_results(prev_scan.scan_id):
                        if prev_res.result_status != "failed" and prev_res.current_snapshot_id:
                            prev_map[prev_res.url] = prev_res.current_snapshot_id
                return pages, prev_map, None

            pages_to_scan, prev_scan_snap_by_url, early_failed = await asyncio.to_thread(_load_scan_pages_and_prev)
            if early_failed is not None or not pages_to_scan:
                return early_failed

            logger.info(
                "Site scan discovery complete; starting page scans (scan_id=%s, site_id=%s, pages=%d, active_browsers=%d, rss_mb=%s)",
                scan_id,
                site.site_id,
                len(pages_to_scan),
                get_active_browser_sessions(),
                get_process_memory_mb(),
            )

            sem = self.get_check_semaphore()
            lock = asyncio.Lock()
            counts = {
                "scanned": 0,
                "changed": 0,
                "total_changes": 0,
                "unchanged": 0,
                "failed": 0,
                "baseline": 0,
            }
            prev_capture_times: list[str] = []
            curr_capture_times: list[str] = []
            prev_scan_num = prev_scan.scan_number if prev_scan else scan.previous_scan_number

            async def _scan_one(page: Any) -> None:
                async with sem:
                    if (await _scan_invalidated()) or self.is_shutting_down:
                        return
                    current_scan = await asyncio.to_thread(self.storage.get_scan_run, scan_id)
                    if current_scan is None:
                        return
                    if page.discovery_status == "failed" or not page.monitor_target_id:
                        res = ScanPageResultRecord(
                            result_id=str(uuid.uuid4()),
                            scan_id=scan_id,
                            page_id=page.page_id,
                            target_id=page.monitor_target_id,
                            url=page.url,
                            title=page.title or page.url,
                            result_status="failed",
                            screenshot_generation_status="skipped_failed",
                            comparison_label="Not available",
                            summary_lines=[page.error_details or "Page could not be reached during discovery."],
                            error_details=page.error_details or "Page inaccessible.",
                            detected_at=utc_now_iso(),
                        )
                    else:
                        job, _ = await asyncio.to_thread(
                            self.storage.enqueue_scan_job,
                            target_id=page.monitor_target_id,
                            url=page.url,
                            site_id=site.site_id,
                            page_id=page.page_id,
                            scan_id=scan_id,
                            job_type="scan",
                            priority=page.priority,
                            max_retries=1,
                        )
                        res = None
                        while True:
                            if (await _scan_invalidated()) or self.is_shutting_down:
                                return
                            claimed = await asyncio.to_thread(self.storage.claim_scan_job, job.job_id)
                            if claimed is None:
                                return
                            try:
                                def _sync_baseline() -> None:
                                    target_baseline_snap_id = prev_scan_snap_by_url.get(page.url)
                                    if target_baseline_snap_id:
                                        ref_snap = self.storage.get_page_snapshot_by_id(target_baseline_snap_id)
                                        if ref_snap is not None and not ref_snap.is_active_baseline:
                                            self.storage.restore_page_baseline(page.page_id, ref_snap.snapshot_id)
                                    else:
                                        latest_snap = self.storage.get_latest_page_snapshot(page.monitor_target_id)
                                        if latest_snap is not None and not latest_snap.is_active_baseline:
                                            self.storage.restore_page_baseline(page.page_id, latest_snap.snapshot_id)

                                await asyncio.to_thread(_sync_baseline)
                                chk = await self.run_check(page.monitor_target_id, force_visual_check=True)
                                if chk.status in {"failed", "blocked"}:
                                    err_text = chk.error_details or "Check failed."
                                    is_transient = chk.status == "failed" and any(
                                        tok in err_text.lower()
                                        for tok in (
                                            "timeout",
                                            "targetclosederror",
                                            "browsercrasherror",
                                            "err_empty_response",
                                            "502",
                                            "503",
                                            "504",
                                        )
                                    )
                                    updated_job = await asyncio.to_thread(
                                        self.storage.fail_or_retry_scan_job,
                                        job.job_id,
                                        err_text,
                                        retryable=is_transient and not self.is_shutting_down,
                                        retry_delay_seconds=0.25,
                                    )
                                    if updated_job is not None and updated_job.status == "pending" and not self.is_shutting_down:
                                        await asyncio.sleep(0.25)
                                        continue
                                else:
                                    await asyncio.to_thread(self.storage.complete_scan_job, job.job_id)
                                res = await asyncio.to_thread(
                                    self._build_scan_page_result_from_check,
                                    scan=current_scan,
                                    page_id=page.page_id,
                                    target_id=page.monitor_target_id,
                                    url=page.url,
                                    title=page.title,
                                    check_record=chk,
                                    previous_scan_number=prev_scan_num,
                                )
                                break
                            except asyncio.CancelledError:
                                with suppress(Exception):
                                    await asyncio.to_thread(
                                        self.storage.fail_or_retry_scan_job,
                                        job.job_id,
                                        "Cancelled during shutdown or scan abort; queued for retry.",
                                        retryable=True,
                                        retry_delay_seconds=1.0,
                                    )
                                raise
                            except Exception as exc:
                                updated_job = await asyncio.to_thread(
                                    self.storage.fail_or_retry_scan_job,
                                    job.job_id,
                                    str(exc),
                                    retryable=True,
                                    retry_delay_seconds=0.25,
                                )
                                if updated_job is not None and updated_job.status == "pending":
                                    await asyncio.sleep(0.25)
                                    continue
                                res = ScanPageResultRecord(
                                    result_id=str(uuid.uuid4()),
                                    scan_id=scan_id,
                                    page_id=page.page_id,
                                    target_id=page.monitor_target_id,
                                    url=page.url,
                                    title=page.title or page.url,
                                    result_status="failed",
                                    screenshot_generation_status="skipped_failed",
                                    comparison_label="Not available",
                                    summary_lines=[str(exc)],
                                    error_details=str(exc),
                                    detected_at=utc_now_iso(),
                                )
                                break
                        assert res is not None

                    if await _scan_invalidated():
                        return
                    await asyncio.to_thread(self.storage.upsert_scan_page_result, res)
                    async with lock:
                        counts["scanned"] += 1
                        if res.result_status == "changed":
                            counts["changed"] += 1
                            counts["total_changes"] += max(
                                res.content_change_count + res.visual_change_count,
                                len(res.change_details),
                                1,
                            )
                        elif res.result_status == "failed":
                            counts["failed"] += 1
                        elif res.result_status == "baseline":
                            counts["baseline"] += 1
                            counts["unchanged"] += 1
                        else:
                            counts["unchanged"] += 1
                        if res.previous_captured_at:
                            prev_capture_times.append(res.previous_captured_at)
                        if res.current_captured_at:
                            curr_capture_times.append(res.current_captured_at)
                        await asyncio.to_thread(
                            self.storage.update_scan_run,
                            scan_id,
                            pages_scanned=counts["scanned"],
                            changed_count=counts["changed"],
                            change_count=counts["total_changes"],
                            unchanged_count=counts["unchanged"],
                            failed_count=counts["failed"],
                        )
                        logger.info(
                            "Site scan progress (scan_id=%s, scanned=%d/%d, url=%s, result=%s, active_browsers=%d, rss_mb=%s)",
                            scan_id,
                            counts["scanned"],
                            len(pages_to_scan),
                            page.url,
                            res.result_status,
                            get_active_browser_sessions(),
                            get_process_memory_mb(),
                        )

            await asyncio.gather(*(_scan_one(p) for p in pages_to_scan))
            if await _scan_invalidated():
                return None
            final_status: Literal["completed", "failed"] = (
                "failed" if counts["scanned"] > 0 and counts["failed"] == counts["scanned"] else "completed"
            )
            completed_ts = utc_now_iso()
            prev_ts = max(prev_capture_times) if prev_capture_times else (
                (prev_scan.current_captured_at or prev_scan.completed_at)
                if prev_scan is not None
                else None
            )
            curr_ts = max(curr_capture_times) if curr_capture_times else completed_ts
            is_initial_baseline = (
                final_status == "completed"
                and counts["baseline"] > 0
                and counts["baseline"] == (counts["scanned"] - counts["failed"])
                and prev_scan is None
            )
            if final_status == "failed":
                final_scan_status: ScanOutcomeStatus = "failed"
                final_desc = "Not available"
                final_baseline_scan_id = (
                    (prev_scan.baseline_scan_id or prev_scan.scan_id)
                    if prev_scan is not None
                    else None
                )
            elif is_initial_baseline:
                final_scan_status = "initial_baseline"
                final_desc = "Initial baseline created"
                final_baseline_scan_id = scan_id
            elif counts["changed"] > 0:
                final_scan_status = "changed"
                final_desc = "Previous successful capture"
                final_baseline_scan_id = scan_id
            else:
                final_scan_status = "no_changes"
                final_desc = "Previous successful capture"
                final_baseline_scan_id = scan_id
            return await asyncio.to_thread(
                self.storage.update_scan_run,
                scan_id,
                status=final_status,
                scan_status=final_scan_status,
                is_baseline=is_initial_baseline,
                baseline_scan_id=final_baseline_scan_id,
                baseline_description=final_desc,
                pages_scanned=counts["scanned"],
                changed_count=counts["changed"],
                change_count=counts["total_changes"],
                unchanged_count=counts["unchanged"],
                failed_count=counts["failed"],
                previous_captured_at=prev_ts,
                current_captured_at=curr_ts,
                completed_at=completed_ts,
            )
        except asyncio.CancelledError:
            if not (await asyncio.to_thread(_scan_invalidated_sync)):
                with suppress(Exception):
                    await asyncio.to_thread(
                        self.storage.update_scan_run,
                        scan_id,
                        status="failed",
                        scan_status="failed",
                        is_baseline=False,
                        baseline_scan_id=(
                            (prev_scan.baseline_scan_id or prev_scan.scan_id)
                            if prev_scan is not None
                            else None
                        ),
                        completed_at=utc_now_iso(),
                        error_details="Scan interrupted by shutdown or cancellation; baselines preserved.",
                    )
            raise
        except Exception as exc:
            if await asyncio.to_thread(_scan_invalidated_sync):
                return None
            logger.exception("Site scan failed for %s", scan.url)
            return await asyncio.to_thread(
                self.storage.update_scan_run,
                scan_id,
                status="failed",
                scan_status="failed",
                is_baseline=False,
                baseline_scan_id=(
                    (prev_scan.baseline_scan_id or prev_scan.scan_id)
                    if prev_scan is not None
                    else None
                ),
                completed_at=utc_now_iso(),
                error_details=str(exc),
            )
        finally:
            self._unregister_active_task(active_task)
            self._end_site_work(scan_site_id)
            logger.info(
                "Site scan finished (scan_id=%s, site_id=%s, active_browsers=%d, rss_mb=%s)",
                scan_id,
                scan_site_id,
                get_active_browser_sessions(),
                get_process_memory_mb(),
            )


class MonitorScheduler:
    """Isolated async interval scheduler + SQLite scan-queue worker."""

    def __init__(
        self,
        service: ChangeMonitorService,
        *,
        poll_interval_seconds: float = 30.0,
    ) -> None:
        self.service = service
        self.poll_interval_seconds = max(0.05, poll_interval_seconds)
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def run_due_targets(self, now_iso: str | None = None) -> list[MonitorCheckRecord]:
        """Enqueue due targets in scan_queue (deduplicated) and execute pending due queue jobs."""
        if self._stop_event.is_set() or self.service.is_shutting_down:
            return []
        stop_event = self._stop_event

        def _poll_and_claim() -> list[Any]:
            for t in self.service.storage.list_due_targets(now_iso=now_iso):
                if stop_event.is_set() or self.service.is_shutting_down:
                    break
                if t.target_id in self.service.active_targets:
                    continue
                site_id, page_id = self.service.storage.get_site_page_for_target(t.target_id)
                if self.service.is_site_work_active(site_id):
                    continue
                self.service.storage.enqueue_scan_job(
                    target_id=t.target_id,
                    url=t.url,
                    site_id=site_id,
                    page_id=page_id if site_id else None,
                    scan_id=None,
                    job_type="scheduled_check",
                    priority=t.priority,
                    max_retries=2,
                )

            if stop_event.is_set() or self.service.is_shutting_down:
                return []
            claim_limit = max(1, self.service.settings.max_concurrent_checks)
            return self.service.storage.claim_next_due_queue_jobs(
                limit=claim_limit,
                now_iso=now_iso,
                excluded_site_ids=self.service.active_site_ids(),
            )

        jobs = await asyncio.to_thread(_poll_and_claim)
        if not jobs:
            return []
        logger.info(
            "MonitorScheduler claimed %d queue job(s) (active_tasks=%d, active_browsers=%d, rss_mb=%s)",
            len(jobs),
            len(self.service._active_tasks),
            get_active_browser_sessions(),
            get_process_memory_mb(),
        )
        if stop_event.is_set() or self.service.is_shutting_down:
            for job in jobs:
                with suppress(Exception):
                    self.service.storage.fail_or_retry_scan_job(
                        job.job_id,
                        "Scheduler stopped before job started; queued for retry.",
                        retryable=True,
                        retry_delay_seconds=0.5,
                    )
            return []

        async def _guarded_job(job: Any) -> MonitorCheckRecord | None:
            if stop_event.is_set() or self.service.is_shutting_down:
                with suppress(Exception):
                    self.service.storage.fail_or_retry_scan_job(
                        job.job_id,
                        "Scheduler stopped before execution; queued for retry.",
                        retryable=True,
                        retry_delay_seconds=0.5,
                    )
                return None
            async with self.service.get_check_semaphore():
                if stop_event.is_set() or self.service.is_shutting_down:
                    with suppress(Exception):
                        await asyncio.to_thread(
                            self.service.storage.fail_or_retry_scan_job,
                            job.job_id,
                            "Scheduler stopped before execution; queued for retry.",
                            retryable=True,
                            retry_delay_seconds=0.5,
                        )
                    return None
                target_exists = await asyncio.to_thread(self.service.storage.get_target, job.target_id)
                if (
                    job.target_id in self.service.active_targets
                    or target_exists is None
                ):
                    await asyncio.to_thread(self.service.storage.complete_scan_job, job.job_id)
                    return None
                if self.service.is_site_work_active(job.site_id):
                    await asyncio.to_thread(
                        self.service.storage.fail_or_retry_scan_job,
                        job.job_id,
                        "Deferred while site scan/discovery is active.",
                        retryable=True,
                        retry_delay_seconds=15.0,
                        consume_retry=False,
                    )
                    return None
                try:
                    rec = await self.service.run_check(job.target_id)
                    if rec.status in {"failed", "blocked"}:
                        err_msg = rec.error_details or "Scheduled check failed."
                        await asyncio.to_thread(
                            self.service.storage.fail_or_retry_scan_job,
                            job.job_id,
                            err_msg,
                            retryable=(rec.status == "failed"),
                            retry_delay_seconds=5.0,
                        )
                    else:
                        await asyncio.to_thread(self.service.storage.complete_scan_job, job.job_id)
                    return rec
                except asyncio.CancelledError:
                    with suppress(Exception):
                        await asyncio.to_thread(
                            self.service.storage.fail_or_retry_scan_job,
                            job.job_id,
                            "Interrupted by shutdown; queued for retry.",
                            retryable=True,
                            retry_delay_seconds=1.0,
                        )
                    raise
                except Exception as exc:
                    logger.exception("Scheduled check failed unexpectedly for target %s", job.target_id)
                    await asyncio.to_thread(
                        self.service.storage.fail_or_retry_scan_job,
                        job.job_id,
                        str(exc),
                        retryable=True,
                        retry_delay_seconds=5.0,
                    )
                    return None

        results = await asyncio.gather(*(_guarded_job(job) for job in jobs))
        return [item for item in results if item is not None]

    async def _loop(self) -> None:
        stop_event = self._stop_event
        while not stop_event.is_set():
            try:
                await self.run_due_targets()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Error during monitor scheduler tick.")
            if stop_event.is_set():
                break
            with suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=self.poll_interval_seconds,
                )

    def start(self) -> None:
        """Start the isolated background monitoring loop when explicitly requested."""
        if self._task is not None and not self._task.done():
            return
        self.service.reset_shutdown()
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._loop())
        logger.info(
            "MonitorScheduler started (poll_interval=%.1fs, max_concurrent_checks=%d, rss_mb=%s)",
            self.poll_interval_seconds,
            self.service.settings.max_concurrent_checks,
            get_process_memory_mb(),
        )

    async def stop(self, *, timeout_seconds: float | None = None) -> None:
        """Stop scheduling new jobs and wait up to grace period before cancelling active scheduler work."""
        logger.info(
            "MonitorScheduler stopping (active_tasks=%d, active_browsers=%d, rss_mb=%s)",
            len(self.service._active_tasks),
            get_active_browser_sessions(),
            get_process_memory_mb(),
        )
        self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None:
            if timeout_seconds is not None:
                task.cancel()
                with suppress(asyncio.CancelledError, TimeoutError):
                    await asyncio.wait_for(task, timeout=max(0.05, timeout_seconds))
            else:
                grace = max(0.05, float(self.service.settings.shutdown_grace_seconds))
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=grace)
                except (TimeoutError, asyncio.CancelledError):
                    task.cancel()
                    with suppress(BaseException):
                        await asyncio.wait_for(task, timeout=5.0)
