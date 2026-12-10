"""Configuration, SSRF-safe URL validation, and API schemas."""

from __future__ import annotations

import ipaddress
import os
import re
import socket
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

BACKEND_DIR = Path(__file__).resolve().parent.parent


def load_env_file(env_path: Path | None = None) -> None:
    """Load key=value pairs from backend/.env into os.environ without overwriting existing env vars."""
    target = env_path or (BACKEND_DIR / ".env")
    if not target.is_file():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(dotenv_path=target, override=False)
        return
    except ImportError:
        pass

    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


load_env_file()

DEFAULT_CORS_ORIGINS: tuple[str, ...] = (
    "https://new-trails.vercel.app",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
)
DEFAULT_NAVIGATION_TIMEOUT_MS = 30000
DEFAULT_DOM_WAIT_MS = 5000
DEFAULT_PAGE_INIT_WAIT_MS = 1000

BLOCKED_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
        "metadata.goog",
        "metadata.azure.internal",
        "169.254.169.254",
    }
)


TRACKING_QUERY_PARAMS: frozenset[str] = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "fbclid",
        "gclid",
        "dclid",
        "gbraid",
        "wbraid",
        "msclkid",
        "yclid",
        "mc_cid",
        "mc_eid",
        "_ga",
        "_gl",
        "igshid",
        "mkt_tok",
        "vero_id",
    }
)


def normalize_http_url(
    raw_url: str | None,
    *,
    query_param_rules: dict[str, object] | None = None,
) -> str | None:
    """Normalize an HTTP/HTTPS URL: drop fragments, normalize host/ports/slashes, and apply query rules."""
    if not raw_url:
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        return None
    netloc = parsed.netloc.lower()
    if (scheme == "http" and netloc.endswith(":80")) or (scheme == "https" and netloc.endswith(":443")):
        netloc = netloc.rsplit(":", 1)[0]
    path = parsed.path or "/"
    if len(path) > 1:
        path = path.rstrip("/") or "/"

    rules = query_param_rules or {}
    mode = str(rules.get("mode") or "default").lower()
    rule_params = {str(p).strip().lower() for p in (rules.get("params") or []) if str(p).strip()}
    raw_pairs = parse_qsl(parsed.query, keep_blank_values=True)

    if mode == "strip_all":
        filtered_qs: list[tuple[str, str]] = []
    elif mode == "keep_all":
        filtered_qs = list(raw_pairs)
    elif mode == "allowlist":
        filtered_qs = [(k, v) for k, v in raw_pairs if k.lower() in rule_params]
    elif mode == "denylist":
        filtered_qs = [
            (k, v)
            for k, v in raw_pairs
            if k.lower() not in rule_params
            and k.lower() not in TRACKING_QUERY_PARAMS
            and not k.lower().startswith("utm_")
        ]
    else:
        filtered_qs = [
            (k, v)
            for k, v in raw_pairs
            if k.lower() not in TRACKING_QUERY_PARAMS and not k.lower().startswith("utm_")
        ]
    return urlunparse((scheme, netloc, path, "", urlencode(sorted(filtered_qs)), ""))


def is_same_site(host_a: str, host_b: str, *, allow_subdomains: bool = False) -> bool:
    """Compare hostnames: treat www/apex as same site, and optionally allow subdomains."""
    a = host_a.lower().removeprefix("www.")
    b = host_b.lower().removeprefix("www.")
    if not a or not b:
        return False
    if a == b:
        return True
    if allow_subdomains:
        return a.endswith(f".{b}") or b.endswith(f".{a}")
    return False


def sanitize_domain(raw_url: str) -> str:
    """Extract and sanitize a filesystem-safe domain folder name from a URL."""
    parsed = urlparse(raw_url.strip())
    host = (parsed.hostname or raw_url).lower().strip(".")
    sanitized = re.sub(r"[^a-z0-9.-]+", "_", host).strip("._")
    return sanitized or "unknown-site"


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if an IP address is private, loopback, link-local, reserved, or unspecified."""
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    )


def validate_http_url(raw_url: str, *, allow_private: bool = False) -> str:
    """Validate that a URL is a well-formed public HTTP/HTTPS URL safe from SSRF."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError("URL cannot be empty.")

    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme '{parsed.scheme}'. Only http and https are allowed.")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Invalid URL '{cleaned}': missing host.")

    hostname = parsed.hostname.lower().rstrip(".")
    if allow_private:
        return cleaned

    if hostname in BLOCKED_HOSTNAMES or hostname.endswith(".local") or hostname.endswith(".internal"):
        raise ValueError(f"Blocked host '{hostname}' is not allowed.")

    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal):
            raise ValueError(f"Blocked IP address '{hostname}' is not allowed.")
        return cleaned

    try:
        addr_infos = socket.getaddrinfo(
            hostname,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve hostname '{hostname}': {exc}") from exc

    resolved_ips = {info[4][0] for info in addr_infos if info[4]}
    if not resolved_ips:
        raise ValueError(f"Hostname '{hostname}' resolved to no addresses.")

    for raw_ip in resolved_ips:
        ip_obj = ipaddress.ip_address(raw_ip.split("%")[0])
        if _is_disallowed_ip(ip_obj):
            raise ValueError(f"Hostname '{hostname}' resolved to disallowed IP '{raw_ip}'.")

    return cleaned


def _int_env(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def get_cors_settings() -> tuple[list[str], str | None]:
    """Resolve allowed CORS origins and optional regex from CORS_ORIGINS, FRONTEND_URL, and CORS_ORIGIN_REGEX."""
    raw_origins = os.getenv("CORS_ORIGINS", "").strip()
    origins: list[str] = []
    if raw_origins:
        for item in raw_origins.split(","):
            cleaned = item.strip()
            if cleaned == "*":
                return ["*"], None
            cleaned = cleaned.rstrip("/")
            if cleaned and cleaned not in origins:
                origins.append(cleaned)
    else:
        origins.extend(DEFAULT_CORS_ORIGINS)

    frontend_url = os.getenv("FRONTEND_URL", "").strip().rstrip("/")
    if frontend_url and frontend_url not in origins:
        origins.append(frontend_url)

    raw_regex = os.getenv("CORS_ORIGIN_REGEX", "").strip()
    return origins, (raw_regex or None)


def cors_headers_for_origin(
    origin: str | None,
    allowed_origins: list[str],
    allowed_origin_regex: str | None,
) -> dict[str, str]:
    """Return CORS response headers when *origin* matches the configured policy."""
    if not origin:
        return {}
    if "*" in allowed_origins:
        return {"Access-Control-Allow-Origin": "*", "Vary": "Origin"}
    normalized = origin.strip().rstrip("/")
    if normalized in allowed_origins or (
        allowed_origin_regex and re.fullmatch(allowed_origin_regex, normalized)
    ):
        return {
            "Access-Control-Allow-Origin": normalized,
            "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
            "Vary": "Origin",
        }
    return {}


def _default_database_url() -> str | None:
    raw = os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip()
    return raw or None


class Settings(BaseModel):
    """Centralized application settings loaded from environment variables."""

    model_config = ConfigDict(extra="ignore")

    app_name: str = Field(default="Universal Website Screenshot Capture")
    database_url: str | None = Field(default_factory=_default_database_url)
    allow_private_urls: bool = Field(
        default_factory=lambda: os.getenv("SCRAPER_ALLOW_PRIVATE_URLS", "false").lower() in {"1", "true", "yes"}
    )
    default_headless: bool = Field(
        default_factory=lambda: os.getenv("SCRAPER_HEADLESS", "true").lower() not in {"0", "false", "no"}
    )
    default_viewport_width: int = Field(default=1440, ge=320, le=3840)
    default_viewport_height: int = Field(default=900, ge=240, le=2160)
    default_timeout_ms: int = Field(default=DEFAULT_NAVIGATION_TIMEOUT_MS, ge=1000, le=120000)
    default_dom_wait_ms: int = Field(default=DEFAULT_DOM_WAIT_MS, ge=500, le=30000)
    default_page_init_wait_ms: int = Field(default=DEFAULT_PAGE_INIT_WAIT_MS, ge=0, le=15000)
    default_scroll_step_px: int = Field(default=600, ge=100, le=2000)
    default_scroll_delay_ms: int = Field(default=300, ge=0, le=5000)
    default_wait_after_load_ms: int = Field(default=1500, ge=0, le=30000)
    default_max_scroll_steps: int = Field(default=50, ge=1, le=200)
    default_enable_long_scroll: bool = Field(default=True)
    default_enable_load_more: bool = Field(default=False)
    default_max_load_more_clicks: int = Field(default=5, ge=0, le=50)
    default_enable_pagination: bool = Field(default=False)
    default_max_pagination_pages: int = Field(default=3, ge=1, le=20)
    default_crawl_site: bool = Field(default=False)
    default_max_crawl_pages: int = Field(default=25, ge=1, le=1000)
    max_concurrent_captures: int = Field(
        default_factory=lambda: _int_env("SCRAPER_MAX_CONCURRENT_CAPTURES", 2, minimum=1, maximum=10),
        ge=1,
        le=10,
    )

    def resolve_options(self, options: CaptureOptions) -> ResolvedCaptureOptions:
        """Merge user-supplied CaptureOptions with centralized Settings defaults."""
        return ResolvedCaptureOptions(
            headless=self.default_headless if options.headless is None else options.headless,
            viewport_width=self.default_viewport_width if options.viewport_width is None else options.viewport_width,
            viewport_height=self.default_viewport_height if options.viewport_height is None else options.viewport_height,
            timeout_ms=self.default_timeout_ms if options.timeout_ms is None else options.timeout_ms,
            wait_after_load_ms=self.default_wait_after_load_ms if options.wait_after_load_ms is None else options.wait_after_load_ms,
            scroll_step_px=self.default_scroll_step_px if options.scroll_step_px is None else options.scroll_step_px,
            scroll_delay_ms=self.default_scroll_delay_ms if options.scroll_delay_ms is None else options.scroll_delay_ms,
            max_scroll_steps=self.default_max_scroll_steps if options.max_scroll_steps is None else options.max_scroll_steps,
            enable_long_scroll=self.default_enable_long_scroll if options.enable_long_scroll is None else options.enable_long_scroll,
            enable_load_more=self.default_enable_load_more if options.enable_load_more is None else options.enable_load_more,
            max_load_more_clicks=self.default_max_load_more_clicks if options.max_load_more_clicks is None else options.max_load_more_clicks,
            enable_pagination=self.default_enable_pagination if options.enable_pagination is None else options.enable_pagination,
            max_pagination_pages=self.default_max_pagination_pages if options.max_pagination_pages is None else options.max_pagination_pages,
            crawl_site=self.default_crawl_site if options.crawl_site is None else options.crawl_site,
            max_crawl_pages=self.default_max_crawl_pages if options.max_crawl_pages is None else options.max_crawl_pages,
            capture_viewport=options.capture_viewport,
            capture_full_page=options.capture_full_page,
            dismiss_popups=options.dismiss_popups,
        )


class CaptureOptions(BaseModel):
    """Optional per-request overrides for browser and screenshot capture."""

    headless: bool | None = Field(default=None, description="Run Chromium in headless mode.")
    viewport_width: int | None = Field(default=None, ge=320, le=3840)
    viewport_height: int | None = Field(default=None, ge=240, le=2160)
    timeout_ms: int | None = Field(default=None, ge=1000, le=120000)
    wait_after_load_ms: int | None = Field(default=None, ge=0, le=30000)
    scroll_step_px: int | None = Field(default=None, ge=100, le=2000)
    scroll_delay_ms: int | None = Field(default=None, ge=0, le=5000)
    max_scroll_steps: int | None = Field(default=None, ge=1, le=200)
    enable_long_scroll: bool | None = Field(default=None)
    enable_load_more: bool | None = Field(default=None)
    max_load_more_clicks: int | None = Field(default=None, ge=0, le=50)
    enable_pagination: bool | None = Field(default=None)
    max_pagination_pages: int | None = Field(default=None, ge=1, le=20)
    crawl_site: bool | None = Field(
        default=None,
        description="Follow same-site links from the start URL and capture a full-page screenshot of every page found.",
    )
    max_crawl_pages: int | None = Field(default=None, ge=1, le=1000)
    capture_viewport: bool = Field(default=True)
    capture_full_page: bool = Field(default=True)
    dismiss_popups: bool = Field(default=True)

    @model_validator(mode="after")
    def ensure_at_least_one_capture(self) -> CaptureOptions:
        """Ensure at least one screenshot type is enabled."""
        if not self.capture_viewport and not self.capture_full_page:
            raise ValueError("At least one of capture_viewport or capture_full_page must be True.")
        return self


class ResolvedCaptureOptions(BaseModel):
    """Fully resolved capture options with concrete values."""

    headless: bool
    viewport_width: int
    viewport_height: int
    timeout_ms: int
    wait_after_load_ms: int
    scroll_step_px: int
    scroll_delay_ms: int
    max_scroll_steps: int
    enable_long_scroll: bool
    enable_load_more: bool
    max_load_more_clicks: int
    enable_pagination: bool
    max_pagination_pages: int
    crawl_site: bool = False
    max_crawl_pages: int = 25
    capture_viewport: bool
    capture_full_page: bool
    dismiss_popups: bool


class CaptureRequest(BaseModel):
    """Request payload accepting either a single URL or a list of URLs."""

    url: str | None = Field(default=None, description="Single website URL to capture.")
    urls: list[str] | None = Field(default=None, description="Multiple website URLs to capture.")
    options: CaptureOptions = Field(default_factory=CaptureOptions)

    @field_validator("url")
    @classmethod
    def validate_single_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("URL cannot be empty.")
        parsed = urlparse(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
            raise ValueError(f"Invalid HTTP/HTTPS URL '{cleaned}'.")
        return cleaned

    @field_validator("urls")
    @classmethod
    def validate_url_list(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [cls.validate_single_url(item) or "" for item in value]

    @model_validator(mode="after")
    def resolve_urls(self) -> CaptureRequest:
        """Ensure at least one valid URL is provided."""
        if not self.resolved_urls:
            raise ValueError("Provide either 'url' or a non-empty 'urls' list.")
        return self

    @property
    def resolved_urls(self) -> list[str]:
        """Return deduplicated ordered list of URLs to capture."""
        items: list[str] = []
        if self.url:
            items.append(self.url)
        if self.urls:
            items.extend(self.urls)
        seen: set[str] = set()
        ordered: list[str] = []
        for item in items:
            if item not in seen:
                seen.add(item)
                ordered.append(item)
        return ordered


DEFAULT_JOURNEY_URLS: dict[str, str] = {
    "uswitch": "https://www.uswitch.com/mobiles/",
    "three_uk": "https://www.three.co.uk/",
}


class JourneyStepSpec(BaseModel):
    """Configurable step specification for custom or parameterized journeys."""

    action: Literal[
        "navigate",
        "click",
        "open_menu",
        "select_dropdown",
        "expand_see_more",
        "read_variants",
        "select_storage",
        "select_colour",
        "select_plan",
        "select_addon",
        "select_insurance",
        "add_to_basket",
        "verify_state",
        "wait",
    ]
    label: str = Field(min_length=1, max_length=120)
    selector: str | None = None
    value: str | None = None
    verify_selector: str | None = None
    verify_text: str | None = None
    optional: bool = False
    capture_screenshot: bool = True
    timeout_ms: int = Field(default=8000, ge=500, le=60000)


class JourneyStepResult(BaseModel):
    """Execution result and verification state for a single journey step."""

    step_index: int
    step_name: str
    action: str
    status: Literal["completed", "skipped", "failed"]
    message: str | None = None
    url: str | None = None
    verified: bool = False
    verification_detail: str | None = None
    screenshot_path: str | None = None
    screenshot_url: str | None = None
    discovered: dict[str, object] = Field(default_factory=dict)
    selected: dict[str, object] = Field(default_factory=dict)
    duration_ms: int = 0


class JourneyRequest(BaseModel):
    """Request payload to execute a website interaction journey."""

    website_url: str | None = Field(default=None, description="Target website URL.")
    journey_type: Literal["auto", "uswitch", "three_uk", "custom"] = Field(default="auto")
    brand: str | None = Field(default=None)
    device_model: str | None = Field(default=None)
    custom_device: str | None = Field(default=None)
    storage: str | None = Field(default=None)
    colour: str | None = Field(default=None)
    plan_preference: str | None = Field(default=None)
    contract_term: str | None = Field(default=None)
    upfront_payment: str | None = Field(default=None)
    include_addons: bool = Field(default=False)
    include_insurance: bool = Field(default=False)
    add_to_basket: bool = Field(default=True)
    steps: list[JourneyStepSpec] = Field(default_factory=list)
    options: CaptureOptions = Field(default_factory=CaptureOptions)

    @field_validator("website_url")
    @classmethod
    def validate_website_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        parsed = urlparse(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
            raise ValueError(f"Invalid HTTP/HTTPS URL '{cleaned}'.")
        return cleaned

    @model_validator(mode="after")
    def resolve_defaults(self) -> JourneyRequest:
        """Resolve default URL from journey preset and enforce valid configuration."""
        if not self.website_url:
            default_url = DEFAULT_JOURNEY_URLS.get(self.journey_type)
            if not default_url:
                raise ValueError("Provide 'website_url' or choose a built-in journey_type ('uswitch' or 'three_uk').")
            self.website_url = default_url
        if self.journey_type == "custom" and not self.steps:
            raise ValueError("Custom journey requires at least one step in 'steps'.")
        return self

    @property
    def target_device(self) -> str | None:
        """Return custom_device when provided, otherwise device_model."""
        if self.custom_device and self.custom_device.strip():
            return self.custom_device.strip()
        if self.device_model and self.device_model.strip():
            return self.device_model.strip()
        return None


class ExecutionRecord(BaseModel):
    """Persisted metadata for a single website capture or journey execution."""

    execution_id: str
    domain: str | None = None
    website_url: str
    page_title: str | None = None
    final_url: str | None = None
    execution_timestamp: str
    duration_seconds: float | None = None
    execution_type: Literal["capture", "journey"] = "capture"
    journey_name: str | None = None
    viewport_dimensions: list[int] | None = None
    full_page_dimensions: list[int] | None = None
    viewport_screenshot_path: str | None = None
    full_page_screenshot_path: str | None = None
    scroll_screenshot_paths: list[str] = Field(default_factory=list)
    page_screenshot_paths: list[str] = Field(default_factory=list)
    journey_screenshot_paths: list[str] = Field(default_factory=list)
    journey_steps: list[JourneyStepResult] = Field(default_factory=list)
    selected_options: dict[str, object] = Field(default_factory=dict)
    discovered_options: dict[str, list[str]] = Field(default_factory=dict)
    pricing_summary: dict[str, object] = Field(default_factory=dict)
    pages_captured: int = 1
    load_more_clicks: int = 0
    metadata_path: str | None = None
    status: Literal["pending", "running", "completed", "failed"]
    error_details: str | None = None


class CaptureResponse(BaseModel):
    """Response returned by POST /api/capture."""

    executions: list[ExecutionRecord]


class JourneyResponse(BaseModel):
    """Response returned by POST /api/journeys/run."""

    execution: ExecutionRecord
    journey_type: str
    steps: list[JourneyStepResult]
    selected_options: dict[str, object] = Field(default_factory=dict)
    discovered_options: dict[str, list[str]] = Field(default_factory=dict)
    pricing_summary: dict[str, object] = Field(default_factory=dict)


class JourneyPreset(BaseModel):
    """Metadata describing a built-in website journey preset."""

    id: str
    name: str
    default_url: str
    description: str
    brands: list[str]
    devices_by_brand: dict[str, list[str]]
    supports_basket: bool = False


class JourneyPresetsResponse(BaseModel):
    """Response returned by GET /api/journeys/presets."""

    presets: list[JourneyPreset]


class ScreenshotItem(BaseModel):
    """Metadata and safe API URLs for a single captured screenshot."""

    filename: str
    kind: Literal["viewport", "full_page", "scroll", "page", "journey"]
    relative_path: str
    url: str
    download_url: str
    width: int | None = None
    height: int | None = None
    size_bytes: int


class ExecutionScreenshotsResponse(BaseModel):
    """Response returned by GET /api/executions/{execution_id}/screenshots."""

    execution_id: str
    domain: str | None = None
    screenshots: list[ScreenshotItem]


class WebsiteSummary(BaseModel):
    """Website-wise grouped capture summary."""

    domain: str
    total_captures: int
    completed_captures: int
    failed_captures: int
    latest_timestamp: str
    latest_status: str
    executions: list[ExecutionRecord]


class WebsitesResponse(BaseModel):
    """Response returned by GET /api/websites."""

    total_websites: int
    total_captures: int
    websites: list[WebsiteSummary]


class HealthResponse(BaseModel):
    """Response returned by GET /api/health."""

    status: str
    database_connected: bool
    database_path: str
    storage_dir: str
    browser_available: bool = False
    playwright: dict[str, object] | None = None


def get_settings() -> Settings:
    """Return application settings."""
    return Settings()
