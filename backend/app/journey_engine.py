"""Anti-bot and human-verification page-state guards for Playwright navigation."""

from __future__ import annotations

from contextlib import suppress

from playwright.async_api import Page

ANTI_BOT_INDICATORS: tuple[str, ...] = (
    "verify you are human",
    "checking your browser before accessing",
    "attention required! | cloudflare",
    "cf-turnstile",
    "g-recaptcha",
    "hcaptcha",
    "please complete the security check",
)


class JourneyBlockedError(RuntimeError):
    """Raised when a target site presents a CAPTCHA or anti-bot gate."""


async def assert_safe_page_state(page: Page) -> None:
    """Detect CAPTCHA or Cloudflare gates and fail immediately without bypassing."""
    title = ""
    body_text = ""
    with suppress(Exception):
        title = (await page.title()).lower()
    with suppress(Exception):
        body_text = (
            await page.evaluate("() => (document.body?.innerText || '').slice(0, 2500)")
        ).lower()

    combined = f"{title}\n{body_text}"
    for marker in ANTI_BOT_INDICATORS:
        if marker in combined:
            raise JourneyBlockedError(
                f"Blocked by anti-bot / human-verification gate ('{marker}') at {page.url}."
            )

    challenge_frame = page.locator(
        "iframe[src*='recaptcha' i], iframe[src*='hcaptcha' i], iframe[src*='turnstile' i], #cf-challenge-running"
    ).first
    with suppress(Exception):
        if await challenge_frame.is_visible(timeout=300):
            raise JourneyBlockedError(
                f"Blocked by visible CAPTCHA / challenge widget at {page.url}."
            )
