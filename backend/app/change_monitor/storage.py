"""Neon PostgreSQL persistence, object storage integration, and schemas for change monitoring."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import threading
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, TypeVar

import psycopg
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.object_storage import (
    NeonObjectStorage,
    check_postgres_health,
    get_connection,
    normalize_object_key,
    resolve_database_url,
    run_with_db_retry,
)
from app.config import (
    DEFAULT_DOM_WAIT_MS,
    DEFAULT_NAVIGATION_TIMEOUT_MS,
    DEFAULT_PAGE_INIT_WAIT_MS,
    normalize_http_url,
    sanitize_domain,
    validate_http_url,
)

IntervalPreset = Literal["15m", "1h", "1d", "custom"]
CheckStatus = Literal["pending", "capturing", "comparing", "baseline_saved", "unchanged", "changed", "failed", "blocked"]
ExecutionLifecycleStatus = Literal["PENDING", "CAPTURING", "COMPARING", "UNCHANGED", "CHANGED", "FAILED"]
Tier1Decision = Literal["baseline", "no_change", "dom_only", "visual_only", "both"]
SiteStatus = Literal["registered", "discovering", "completed", "failed"]
PageDiscoveryStatus = Literal["discovered", "failed"]
PagePriority = Literal["high", "medium", "low"]
EventSeverity = Literal["minor", "moderate", "major", "critical"]
EventStatus = Literal["new", "acknowledged", "resolved", "ignored"]
EvidenceStatus = Literal["ready", "partial_missing_before", "failed"]
EventEvidenceStatus = Literal["none", "pending", "ready", "partial_missing_before", "failed"]
CaptureMode = Literal["full_page", "viewport"]
ScanCompareMode = Literal["previous_scan", "latest_baseline", "initial"]
ScanRunStatus = Literal["running", "completed", "failed"]
ScanOutcomeStatus = Literal["running", "initial_baseline", "changed", "no_changes", "failed"]
ScanPageStatus = Literal["changed", "unchanged", "failed", "baseline"]
MonitoringScope = Literal["same_domain", "subdomains", "path_prefix"]


def _normalize_monitoring_scope_input(value: Any) -> Any:
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned == "include_subdomains":
            return "subdomains"
        return cleaned
    return value
PageCategory = Literal[
    "Homepage",
    "Category Page",
    "Product Page",
    "Search Page",
    "Content Page",
    "Blog Page",
    "Landing Page",
    "Other / Unknown",
]
DiscoverySource = Literal["sitemap", "internal_link", "dynamic_js", "pagination", "manual"]
PageMonitoringStatus = Literal["discovered", "pending", "monitored", "failed", "disabled"]
QueueJobStatus = Literal["pending", "running", "completed", "failed"]


class DuplicateSiteError(ValueError):
    """Raised when attempting to register a website whose normalized base URL already exists."""
ChangeType = Literal[
    "item_added",
    "item_deleted",
    "item_modified",
    "price_changed",
    "button_or_link_text_changed",
    "section_added_or_removed",
    "layout_or_ordering_changed",
    "text_content_changed",
    "css_or_visual_changed",
]

INTERVAL_SECONDS_MAP: dict[str, int] = {
    "15m": 15 * 60,
    "1h": 60 * 60,
    "1d": 24 * 60 * 60,
}


def resolve_interval_seconds(
    interval_preset: IntervalPreset,
    custom_interval_seconds: int | None = None,
) -> int:
    """Resolve a monitoring interval preset or custom duration into seconds."""
    if interval_preset in INTERVAL_SECONDS_MAP:
        return INTERVAL_SECONDS_MAP[interval_preset]
    if custom_interval_seconds is None or custom_interval_seconds < 1:
        raise ValueError("Custom interval requires custom_interval_seconds >= 1.")
    return custom_interval_seconds


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def compute_next_run_iso(interval_seconds: int, from_dt: datetime | None = None) -> str:
    """Return the next scheduled UTC timestamp given an interval in seconds."""
    base = from_dt or datetime.now(timezone.utc)
    return (base + timedelta(seconds=interval_seconds)).isoformat()


def _int_env(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _default_monitor_database_url() -> str | None:
    raw = os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip()
    return raw or None


class MonitorSettings(BaseModel):
    """Configuration for the Neon-backed change monitoring package."""

    model_config = ConfigDict(extra="ignore")

    database_url: str | None = Field(default_factory=_default_monitor_database_url)
    allow_private_urls: bool = Field(
        default_factory=lambda: os.getenv(
            "CHANGE_MONITOR_ALLOW_PRIVATE_URLS",
            os.getenv("SCRAPER_ALLOW_PRIVATE_URLS", "false"),
        ).lower()
        in {"1", "true", "yes"}
    )
    default_headless: bool = Field(
        default_factory=lambda: os.getenv("SCRAPER_HEADLESS", "true").lower()
        not in {"0", "false", "no"}
    )
    default_viewport_width: int = Field(default=1440, ge=320, le=3840)
    default_viewport_height: int = Field(default=900, ge=240, le=2160)
    default_timeout_ms: int = Field(default=DEFAULT_NAVIGATION_TIMEOUT_MS, ge=1000, le=120000)
    default_dom_wait_ms: int = Field(default=DEFAULT_DOM_WAIT_MS, ge=500, le=30000)
    default_page_init_wait_ms: int = Field(default=DEFAULT_PAGE_INIT_WAIT_MS, ge=0, le=15000)
    default_wait_after_load_ms: int = Field(default=1500, ge=0, le=30000)
    discovery_max_attempts: int = Field(default=2, ge=1, le=2)
    max_concurrent_checks: int = Field(
        default_factory=lambda: _int_env("CHANGE_MONITOR_MAX_CONCURRENT_CHECKS", 1, minimum=1, maximum=10),
        ge=1,
        le=10,
    )
    phash_threshold: int = Field(default=2, ge=0, le=64)
    ssim_threshold: float = Field(default=0.992, ge=0.0, le=1.0)
    min_region_area: int = Field(default=120, ge=1)
    max_ocr_regions: int = Field(default=8, ge=0, le=50)
    noise_confirm_delay_ms: int = Field(default=1200, ge=0, le=15000)
    layout_position_threshold_px: int = Field(default=12, ge=0, le=500)
    layout_size_threshold_px: int = Field(default=12, ge=0, le=500)
    layout_major_shift_ratio: float = Field(default=0.35, ge=0.05, le=1.0)
    enable_periodic_visual_check: bool = Field(default=True)
    visual_verify_every_n_checks: int = Field(default=5, ge=1, le=100)
    shutdown_grace_seconds: float = Field(
        default_factory=lambda: float(
            _int_env("CHANGE_MONITOR_SHUTDOWN_GRACE_SECONDS", 10, minimum=1, maximum=120)
        ),
        ge=0.5,
        le=120.0,
    )
    severity_rules: dict[str, EventSeverity] = Field(default_factory=dict)


class MonitorTargetConfig(BaseModel):
    """Configuration payload to register or update a monitored website target."""

    url: str
    target_id: str | None = None
    name: str | None = None
    interval_preset: IntervalPreset = "1h"
    custom_interval_seconds: int | None = Field(default=None, ge=1)
    viewport_width: int = Field(default=1440, ge=320, le=3840)
    viewport_height: int = Field(default=900, ge=240, le=2160)
    timeout_ms: int = Field(default=30000, ge=1000, le=120000)
    wait_after_load_ms: int = Field(default=1500, ge=0, le=30000)
    disable_animations: bool = True
    scroll_to_load: bool = True
    confirm_noise: bool = True
    noise_confirm_delay_ms: int = Field(default=1200, ge=0, le=15000)
    allow_private_urls: bool | None = None
    priority: PagePriority = "medium"
    initial_next_run_at: str | None = None
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def _clean_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Target URL cannot be empty.")
        return cleaned

    @model_validator(mode="after")
    def _validate_interval(self) -> MonitorTargetConfig:
        resolve_interval_seconds(self.interval_preset, self.custom_interval_seconds)
        return self


class MonitorTarget(BaseModel):
    """Persisted monitored website configuration and schedule state."""

    target_id: str
    url: str
    domain: str
    name: str
    interval_preset: IntervalPreset
    interval_seconds: int
    viewport_width: int
    viewport_height: int
    timeout_ms: int
    wait_after_load_ms: int
    disable_animations: bool
    scroll_to_load: bool
    confirm_noise: bool
    noise_confirm_delay_ms: int
    allow_private_urls: bool | None = None
    priority: PagePriority = "medium"
    initial_next_run_at: str | None = None
    enabled: bool = True
    latest_version: int = 0
    active_baseline_version: int | None = None
    last_checked_at: str | None = None
    next_run_at: str | None = None
    created_at: str
    updated_at: str


class FingerprintSet(BaseModel):
    """Separate DOM content, DOM structure, and screenshot perceptual fingerprints."""

    dom_content_hash: str
    dom_structure_hash: str
    screenshot_phash: str


class ChangedRegion(BaseModel):
    """Bounding box and metadata for a visually changed screenshot region."""

    x: int
    y: int
    width: int
    height: int
    area: int
    change_ratio: float = 0.0
    region_type: Literal["image", "canvas", "visual", "dom_mapped"] = "visual"
    ocr_text: str | None = None
    ocr_status: str | None = None
    confirmed: bool = True


class SemanticChange(BaseModel):
    """Structured semantic DOM change classification."""

    change_type: ChangeType
    severity: Literal["high", "medium", "low"] = "medium"
    summary: str
    element_key: str | None = None
    old_value: str | None = None
    new_value: str | None = None
    selector_hint: str | None = None
    parent_context: str | None = None
    coordinates: list[int] | None = None


class MonitorVersionRecord(BaseModel):
    """Immutable baseline or changed website version stored in SQLite + artifacts."""

    version_id: str
    target_id: str
    version_number: int
    url: str
    final_url: str
    page_title: str
    captured_at: str
    fingerprints: FingerprintSet
    dom_snapshot_path: str
    screenshot_path: str
    screenshot_width: int
    screenshot_height: int
    change_classifications: list[str] = Field(default_factory=list)
    changed_regions: list[ChangedRegion] = Field(default_factory=list)
    change_summary: dict[str, Any] = Field(default_factory=dict)
    status: str = "completed"
    is_baseline: bool = False


class MonitorCheckRecord(BaseModel):
    """Execution record for a single monitoring check (pending, capturing, comparing, unchanged, changed, or failed)."""

    check_id: str
    target_id: str
    checked_at: str
    started_at: str | None = None
    completed_at: str | None = None
    duration_seconds: float = 0.0
    status: CheckStatus
    execution_status: ExecutionLifecycleStatus = "UNCHANGED"
    capture_status: str = "completed"
    comparison_status: str = "completed"
    screenshot_generation_status: str = "not_run"
    baseline_version_number: int | None = None
    new_version_number: int | None = None
    baseline_snapshot_id: str | None = None
    new_snapshot_id: str | None = None
    url: str
    final_url: str | None = None
    page_title: str | None = None
    fingerprints: FingerprintSet | None = None
    tier1_decision: Tier1Decision | None = None
    ssim_score: float | None = None
    visual_diff_ratio: float | None = None
    change_categories: list[str] = Field(default_factory=list)
    change_classifications: list[str] = Field(default_factory=list)
    changed_regions: list[ChangedRegion] = Field(default_factory=list)
    semantic_changes: list[SemanticChange] = Field(default_factory=list)
    ocr_findings: list[dict[str, Any]] = Field(default_factory=list)
    noise_filtered_count: int = 0
    error_details: str | None = None


class SiteRegisterRequest(BaseModel):
    """Request payload to register a website for automatic page discovery."""

    url: str
    name: str | None = None
    sitemap_url: str | None = None
    crawl_depth: int = Field(default=6, ge=0, le=10)
    max_pages: int = Field(default=25, ge=1, le=1000)
    monitor_interval_seconds: int = Field(default=40, ge=1)
    monitoring_scope: MonitoringScope = "same_domain"

    @field_validator("monitoring_scope", mode="before")
    @classmethod
    def _normalize_scope(cls, value: Any) -> Any:
        if value is None:
            return "same_domain"
        return _normalize_monitoring_scope_input(value)
    query_param_rules: dict[str, Any] = Field(
        default_factory=lambda: {"mode": "default", "params": []}
    )
    discover_api_endpoints: bool = False
    auth_config: dict[str, Any] | None = None
    allow_private_urls: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_base_url_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and "url" not in data and "base_url" in data:
            return {**data, "url": data["base_url"]}
        return data

    @field_validator("url")
    @classmethod
    def _clean_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Website URL cannot be empty.")
        return cleaned

    @field_validator("sitemap_url")
    @classmethod
    def _clean_sitemap_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class SiteConfigUpdateRequest(BaseModel):
    """Request payload to update centralized discovery and monitoring settings for a site."""

    name: str | None = None
    sitemap_url: str | None = None
    crawl_depth: int | None = Field(default=None, ge=0, le=10)
    max_pages: int | None = Field(default=None, ge=1, le=1000)
    monitor_interval_seconds: int | None = Field(default=None, ge=1)
    monitoring_scope: MonitoringScope | None = None
    query_param_rules: dict[str, Any] | None = None
    discover_api_endpoints: bool | None = None
    auth_config: dict[str, Any] | None = None

    @field_validator("monitoring_scope", mode="before")
    @classmethod
    def _normalize_scope(cls, value: Any) -> Any:
        return _normalize_monitoring_scope_input(value)


class RegisteredSite(BaseModel):
    """Persisted registered website and its discovery summary."""

    site_id: str
    name: str
    base_url: str
    domain: str
    status: SiteStatus
    sitemap_url: str | None = None
    crawl_depth: int = 6
    max_pages: int
    monitor_interval_seconds: int
    monitoring_scope: MonitoringScope = "same_domain"
    query_param_rules: dict[str, Any] = Field(
        default_factory=lambda: {"mode": "default", "params": []}
    )
    discover_api_endpoints: bool = False
    has_auth_config: bool = False
    api_endpoints: list[dict[str, Any]] = Field(default_factory=list)
    allow_private_urls: bool | None = None
    pages_discovered: int = 0
    pages_failed: int = 0
    pages_monitored: int = 0
    discovery_started_at: str | None = None
    discovery_completed_at: str | None = None
    discovery_error: str | None = None
    created_at: str
    updated_at: str


class DiscoveredPageRecord(BaseModel):
    """Persisted discovered internal page linked to a registered website and monitor target."""

    page_id: str
    site_id: str
    url: str
    original_url: str = ""
    canonical_url: str | None = None
    title: str
    crawl_depth: int
    priority: PagePriority = "medium"
    page_category: PageCategory = "Other / Unknown"
    discovery_source: DiscoverySource = "internal_link"
    discovery_status: PageDiscoveryStatus
    monitoring_status: PageMonitoringStatus = "discovered"
    http_status: int | None = None
    error_details: str | None = None
    last_successful_scan_at: str | None = None
    last_scan_error: str | None = None
    monitor_target_id: str | None = None
    discovered_at: str
    updated_at: str


class SiteDiscoveryRequest(BaseModel):
    """Optional parameters when starting automatic website discovery."""

    sitemap_url: str | None = None
    crawl_depth: int | None = Field(default=None, ge=0, le=10)
    max_pages: int | None = Field(default=None, ge=1, le=1000)
    monitor_interval_seconds: int | None = Field(default=None, ge=1)
    monitoring_scope: MonitoringScope | None = None
    discover_api_endpoints: bool | None = None
    register_for_monitoring: bool = True
    background: bool = False

    @field_validator("monitoring_scope", mode="before")
    @classmethod
    def _normalize_scope(cls, value: Any) -> Any:
        return _normalize_monitoring_scope_input(value)


class SiteDiscoveryStatus(BaseModel):
    """Discovery status summary for a registered website."""

    site_id: str
    status: SiteStatus
    pages_discovered: int
    pages_failed: int
    pages_monitored: int
    max_pages: int
    monitor_interval_seconds: int
    discovery_started_at: str | None = None
    discovery_completed_at: str | None = None
    error_details: str | None = None


class PageSnapshotSummary(BaseModel):
    """Metadata and Merkle root summary for a stored Phase 3 DOM snapshot."""

    snapshot_id: str
    site_id: str | None = None
    page_id: str
    target_id: str
    version_number: int
    url: str
    final_url: str
    page_title: str
    captured_at: str
    viewport: dict[str, int] = Field(default_factory=dict)
    page_hash: str
    dom_content_hash: str
    dom_structure_hash: str
    resources_hash: str = ""
    visual_hash: str = ""
    api_hash: str = ""
    normalized_dom_path: str
    screenshot_path: str | None = None
    component_count: int = 0
    entity_counts: dict[str, int] = Field(default_factory=dict)
    layout_count: int = 0
    is_baseline: bool = False
    is_active_baseline: bool = False


class PageSnapshotRecord(PageSnapshotSummary):
    """Full Phase 3 snapshot including components, structured entities, layout, and Merkle hashes."""

    section_hashes: dict[str, str] = Field(default_factory=dict)
    element_hashes: list[dict[str, str]] = Field(default_factory=list)
    components: list[dict[str, Any]] = Field(default_factory=list)
    entities: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    layout: list[dict[str, Any]] = Field(default_factory=list)
    resources: dict[str, Any] = Field(default_factory=dict)
    api_data: list[dict[str, Any]] = Field(default_factory=list)


class ChangeEventRecord(BaseModel):
    """Structured change event persisted in SQLite with snapshot references."""

    event_id: str
    site_id: str | None = None
    page_id: str
    target_id: str
    previous_snapshot_id: str
    current_snapshot_id: str
    change_category: str
    severity: EventSeverity
    classification_reason: str
    changed_component: str
    changed_entities: list[dict[str, Any]] = Field(default_factory=list)
    before_values: dict[str, Any] = Field(default_factory=dict)
    after_values: dict[str, Any] = Field(default_factory=dict)
    detected_at: str
    status: EventStatus = "new"
    evidence_status: EventEvidenceStatus = "none"
    evidence_id: str | None = None
    updated_at: str


class ChangeEvidenceRecord(BaseModel):
    """Persisted visual evidence metadata and screenshot paths for a confirmed change event."""

    evidence_id: str
    event_id: str
    site_id: str | None = None
    page_id: str
    target_id: str
    previous_snapshot_id: str
    current_snapshot_id: str
    before_screenshot_path: str | None = None
    after_screenshot_path: str | None = None
    diff_screenshot_path: str | None = None
    capture_mode: CaptureMode = "full_page"
    viewport_width: int = 1440
    viewport_height: int = 900
    page_url: str
    final_url: str
    difference_percentage: float | None = None
    changed_regions: list[ChangedRegion] = Field(default_factory=list)
    difference_summary: dict[str, Any] = Field(default_factory=dict)
    captured_at: str
    evidence_status: EvidenceStatus
    evidence_policy: str = "full"
    screenshot_generation_status: str = "full_before_after_diff"
    error_details: str | None = None
    created_at: str
    updated_at: str


class EventStatusUpdateRequest(BaseModel):
    """Request payload to update a change event's workflow status."""

    status: EventStatus


class PageOverviewRecord(BaseModel):
    """Joined discovered page, monitoring status, snapshot summary, and event counts."""

    page_id: str
    site_id: str
    site_name: str
    site_base_url: str
    url: str
    original_url: str = ""
    canonical_url: str | None = None
    title: str
    crawl_depth: int
    priority: PagePriority = "medium"
    page_category: PageCategory = "Other / Unknown"
    discovery_source: DiscoverySource = "internal_link"
    discovery_status: PageDiscoveryStatus
    monitoring_status: PageMonitoringStatus = "discovered"
    http_status: int | None = None
    error_details: str | None = None
    last_successful_scan_at: str | None = None
    last_scan_error: str | None = None
    monitor_target_id: str | None = None
    monitoring_enabled: bool = False
    interval_seconds: int | None = None
    last_checked_at: str | None = None
    next_run_at: str | None = None
    last_check_status: CheckStatus | None = None
    last_execution_status: ExecutionLifecycleStatus | None = None
    last_screenshot_generation_status: str | None = None
    last_check_error: str | None = None
    latest_page_hash: str | None = None
    snapshot_count: int = 0
    event_count: int = 0
    last_event_at: str | None = None
    discovered_at: str


class DashboardSummary(BaseModel):
    """Aggregated Phase 6 monitoring dashboard overview statistics."""

    total_sites: int = 0
    discovering_sites: int = 0
    total_discovered_pages: int = 0
    total_failed_pages: int = 0
    total_targets: int = 0
    active_targets: int = 0
    total_events: int = 0
    events_by_severity: dict[str, int] = Field(default_factory=dict)
    events_by_status: dict[str, int] = Field(default_factory=dict)
    recent_checks: list[MonitorCheckRecord] = Field(default_factory=list)
    recent_events: list[ChangeEventRecord] = Field(default_factory=list)
    recent_errors: list[MonitorCheckRecord] = Field(default_factory=list)


class ScanStartRequest(BaseModel):
    """Request payload to start a scan-based website monitoring run."""

    url: str
    max_pages: int = Field(default=10, ge=1, le=1000)
    crawl_depth: int | None = Field(default=None, ge=0, le=10)
    sitemap_url: str | None = None
    monitoring_scope: MonitoringScope | None = None
    discover_api_endpoints: bool | None = None
    monitor_interval_seconds: int | None = Field(default=None, ge=1)
    compare_against: ScanCompareMode = "previous_scan"
    include_summary: bool = True
    include_screenshots: bool = True

    @field_validator("monitoring_scope", mode="before")
    @classmethod
    def _normalize_scope(cls, value: Any) -> Any:
        return _normalize_monitoring_scope_input(value)

    @field_validator("url")
    @classmethod
    def _clean_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Website URL cannot be empty.")
        return cleaned


class ScanRunRecord(BaseModel):
    """Persisted scan run summary shown in Scan History and Scan Details."""

    scan_id: str
    scan_number: int
    site_id: str | None = None
    target_id: str | None = None
    url: str
    max_pages: int
    compare_against: ScanCompareMode
    include_summary: bool = True
    include_screenshots: bool = True
    status: ScanRunStatus = "running"
    scan_status: ScanOutcomeStatus = "running"
    is_baseline: bool = False
    previous_scan_id: str | None = None
    previous_scan_number: int | None = None
    baseline_scan_id: str | None = None
    baseline_description: str = ""
    pages_scanned: int = 0
    changed_count: int = 0
    change_count: int = 0
    unchanged_count: int = 0
    failed_count: int = 0
    started_at: str
    completed_at: str | None = None
    previous_captured_at: str | None = None
    current_captured_at: str | None = None
    error_details: str | None = None


class ScanQueueJobRecord(BaseModel):
    """Persisted scan queue job managed by the SQLite Scan Queue Manager."""

    job_id: str
    scan_id: str | None = None
    site_id: str | None = None
    page_id: str | None = None
    target_id: str
    url: str
    job_type: Literal["scan", "scheduled_check", "manual_check"] = "scan"
    status: QueueJobStatus = "pending"
    priority: PagePriority = "medium"
    attempt_count: int = 0
    max_retries: int = 2
    next_retry_at: str | None = None
    error_details: str | None = None
    created_at: str
    started_at: str | None = None
    completed_at: str | None = None
    updated_at: str


class ScanQueueSummaryResponse(BaseModel):
    """Response payload for GET /api/queue."""

    pending: int = 0
    running: int = 0
    completed: int = 0
    failed: int = 0
    retrying: int = 0
    jobs: list[ScanQueueJobRecord] = Field(default_factory=list)


class ScanPageResultRecord(BaseModel):
    """Per-page outcome, diff summary, and evidence links for a scan run."""

    result_id: str
    scan_id: str
    page_id: str | None = None
    target_id: str | None = None
    url: str
    title: str = ""
    result_status: ScanPageStatus = "unchanged"
    check_id: str | None = None
    previous_snapshot_id: str | None = None
    current_snapshot_id: str | None = None
    event_id: str | None = None
    previous_version_number: int | None = None
    current_version_number: int | None = None
    content_change_count: int = 0
    visual_change_count: int = 0
    change_categories: list[str] = Field(default_factory=list)
    category_flags: dict[str, bool] = Field(default_factory=dict)
    summary_lines: list[str] = Field(default_factory=list)
    change_details: list[dict[str, Any]] = Field(default_factory=list)
    screenshot_generation_status: str = "not_run"
    severity: str | None = None
    previous_captured_at: str | None = None
    current_captured_at: str | None = None
    comparison_label: str = ""
    before_screenshot_url: str | None = None
    after_screenshot_url: str | None = None
    diff_screenshot_url: str | None = None
    snapshot_screenshot_url: str | None = None
    error_details: str | None = None
    detected_at: str | None = None


class ScanListResponse(BaseModel):
    """Response payload for GET /api/scans."""

    total: int
    scans: list[ScanRunRecord]


class ScanDetailResponse(BaseModel):
    """Response payload for GET /api/scans/{scan_id}."""

    scan: ScanRunRecord
    pages: list[ScanPageResultRecord]


CREATE_MONITOR_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS monitor_targets (
    target_id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    domain TEXT NOT NULL,
    name TEXT NOT NULL,
    interval_preset TEXT NOT NULL,
    interval_seconds INTEGER NOT NULL,
    viewport_width INTEGER NOT NULL,
    viewport_height INTEGER NOT NULL,
    timeout_ms INTEGER NOT NULL,
    wait_after_load_ms INTEGER NOT NULL,
    disable_animations INTEGER NOT NULL,
    scroll_to_load INTEGER NOT NULL,
    confirm_noise INTEGER NOT NULL,
    noise_confirm_delay_ms INTEGER NOT NULL,
    allow_private_urls INTEGER,
    priority TEXT NOT NULL DEFAULT 'medium',
    enabled INTEGER NOT NULL,
    latest_version INTEGER NOT NULL DEFAULT 0,
    active_baseline_version INTEGER,
    last_checked_at TEXT,
    next_run_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS monitor_versions (
    version_id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL,
    version_number INTEGER NOT NULL,
    url TEXT NOT NULL,
    final_url TEXT NOT NULL,
    page_title TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    dom_content_hash TEXT NOT NULL,
    dom_structure_hash TEXT NOT NULL,
    screenshot_phash TEXT NOT NULL,
    dom_snapshot_path TEXT NOT NULL,
    screenshot_path TEXT NOT NULL,
    screenshot_width INTEGER NOT NULL,
    screenshot_height INTEGER NOT NULL,
    change_classifications TEXT NOT NULL,
    changed_regions TEXT NOT NULL,
    change_summary TEXT NOT NULL,
    status TEXT NOT NULL,
    is_baseline INTEGER NOT NULL,
    UNIQUE(target_id, version_number),
    FOREIGN KEY(target_id) REFERENCES monitor_targets(target_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS monitor_checks (
    check_id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    duration_seconds DOUBLE PRECISION NOT NULL,
    status TEXT NOT NULL,
    baseline_version_number INTEGER,
    new_version_number INTEGER,
    url TEXT NOT NULL,
    final_url TEXT,
    page_title TEXT,
    dom_content_hash TEXT,
    dom_structure_hash TEXT,
    screenshot_phash TEXT,
    tier1_decision TEXT,
    ssim_score DOUBLE PRECISION,
    visual_diff_ratio DOUBLE PRECISION,
    change_classifications TEXT NOT NULL,
    changed_regions TEXT NOT NULL,
    semantic_changes TEXT NOT NULL,
    ocr_findings TEXT NOT NULL,
    noise_filtered_count INTEGER NOT NULL DEFAULT 0,
    error_details TEXT,
    execution_status TEXT NOT NULL DEFAULT 'UNCHANGED',
    started_at TEXT,
    completed_at TEXT,
    capture_status TEXT NOT NULL DEFAULT 'completed',
    comparison_status TEXT NOT NULL DEFAULT 'completed',
    screenshot_generation_status TEXT NOT NULL DEFAULT 'not_run',
    baseline_snapshot_id TEXT,
    new_snapshot_id TEXT,
    change_categories TEXT NOT NULL DEFAULT '[]',
    FOREIGN KEY(target_id) REFERENCES monitor_targets(target_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_monitor_versions_target
    ON monitor_versions(target_id, version_number DESC);
CREATE INDEX IF NOT EXISTS idx_monitor_checks_target
    ON monitor_checks(target_id, checked_at DESC);

CREATE TABLE IF NOT EXISTS registered_sites (
    site_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL UNIQUE,
    domain TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'registered',
    sitemap_url TEXT,
    crawl_depth INTEGER NOT NULL DEFAULT 6,
    max_pages INTEGER NOT NULL DEFAULT 25,
    monitor_interval_seconds INTEGER NOT NULL DEFAULT 40,
    monitoring_scope TEXT NOT NULL DEFAULT 'same_domain',
    query_param_rules_json TEXT NOT NULL DEFAULT '{"mode":"default","params":[]}',
    discover_api_endpoints INTEGER NOT NULL DEFAULT 0,
    auth_config_json TEXT,
    api_endpoints_json TEXT NOT NULL DEFAULT '[]',
    allow_private_urls INTEGER,
    discovery_started_at TEXT,
    discovery_completed_at TEXT,
    discovery_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS discovered_pages (
    page_id TEXT PRIMARY KEY,
    site_id TEXT NOT NULL,
    url TEXT NOT NULL,
    original_url TEXT NOT NULL DEFAULT '',
    canonical_url TEXT,
    title TEXT NOT NULL DEFAULT '',
    crawl_depth INTEGER NOT NULL DEFAULT 0,
    priority TEXT NOT NULL DEFAULT 'medium',
    page_category TEXT NOT NULL DEFAULT 'Other / Unknown',
    discovery_source TEXT NOT NULL DEFAULT 'internal_link',
    discovery_status TEXT NOT NULL DEFAULT 'discovered',
    monitoring_status TEXT NOT NULL DEFAULT 'discovered',
    http_status INTEGER,
    error_details TEXT,
    last_successful_scan_at TEXT,
    last_scan_error TEXT,
    monitor_target_id TEXT,
    discovered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(site_id, url),
    FOREIGN KEY(site_id) REFERENCES registered_sites(site_id) ON DELETE CASCADE,
    FOREIGN KEY(monitor_target_id) REFERENCES monitor_targets(target_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_discovered_pages_site
    ON discovered_pages(site_id, crawl_depth ASC, discovered_at ASC);

CREATE TABLE IF NOT EXISTS page_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    site_id TEXT,
    page_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    version_number INTEGER NOT NULL,
    url TEXT NOT NULL,
    final_url TEXT NOT NULL,
    page_title TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    viewport_width INTEGER NOT NULL,
    viewport_height INTEGER NOT NULL,
    page_hash TEXT NOT NULL,
    dom_content_hash TEXT NOT NULL,
    dom_structure_hash TEXT NOT NULL,
    section_hashes_json TEXT NOT NULL,
    element_hashes_json TEXT NOT NULL,
    components_json TEXT NOT NULL,
    entities_json TEXT NOT NULL,
    layout_json TEXT NOT NULL,
    resources_hash TEXT NOT NULL DEFAULT '',
    visual_hash TEXT NOT NULL DEFAULT '',
    api_hash TEXT NOT NULL DEFAULT '',
    resources_json TEXT NOT NULL DEFAULT '{}',
    api_data_json TEXT NOT NULL DEFAULT '[]',
    normalized_dom_path TEXT NOT NULL,
    screenshot_path TEXT,
    is_baseline INTEGER NOT NULL DEFAULT 0,
    is_active_baseline INTEGER NOT NULL DEFAULT 0,
    UNIQUE(target_id, version_number),
    FOREIGN KEY(target_id) REFERENCES monitor_targets(target_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_page_snapshots_page
    ON page_snapshots(page_id, version_number DESC);
CREATE INDEX IF NOT EXISTS idx_page_snapshots_target
    ON page_snapshots(target_id, version_number DESC);
CREATE INDEX IF NOT EXISTS idx_page_snapshots_site
    ON page_snapshots(site_id, captured_at DESC);

CREATE TABLE IF NOT EXISTS change_events (
    event_id TEXT PRIMARY KEY,
    site_id TEXT,
    page_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    previous_snapshot_id TEXT NOT NULL,
    current_snapshot_id TEXT NOT NULL,
    change_category TEXT NOT NULL,
    severity TEXT NOT NULL,
    classification_reason TEXT NOT NULL,
    changed_component TEXT NOT NULL,
    changed_entities_json TEXT NOT NULL,
    before_values_json TEXT NOT NULL,
    after_values_json TEXT NOT NULL,
    event_fingerprint TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    evidence_status TEXT NOT NULL DEFAULT 'none',
    evidence_id TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(target_id, previous_snapshot_id, current_snapshot_id),
    FOREIGN KEY(target_id) REFERENCES monitor_targets(target_id) ON DELETE CASCADE,
    FOREIGN KEY(previous_snapshot_id) REFERENCES page_snapshots(snapshot_id) ON DELETE CASCADE,
    FOREIGN KEY(current_snapshot_id) REFERENCES page_snapshots(snapshot_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_change_events_site
    ON change_events(site_id, detected_at DESC);
CREATE INDEX IF NOT EXISTS idx_change_events_page
    ON change_events(page_id, detected_at DESC);
CREATE INDEX IF NOT EXISTS idx_change_events_target
    ON change_events(target_id, detected_at DESC);
CREATE INDEX IF NOT EXISTS idx_change_events_severity_status
    ON change_events(severity, status, detected_at DESC);

CREATE TABLE IF NOT EXISTS change_evidence (
    evidence_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE,
    site_id TEXT,
    page_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    previous_snapshot_id TEXT NOT NULL,
    current_snapshot_id TEXT NOT NULL,
    before_screenshot_path TEXT,
    after_screenshot_path TEXT,
    diff_screenshot_path TEXT,
    capture_mode TEXT NOT NULL DEFAULT 'full_page',
    viewport_width INTEGER NOT NULL DEFAULT 1440,
    viewport_height INTEGER NOT NULL DEFAULT 900,
    page_url TEXT NOT NULL,
    final_url TEXT NOT NULL,
    difference_percentage DOUBLE PRECISION,
    changed_regions_json TEXT NOT NULL,
    difference_summary_json TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    evidence_status TEXT NOT NULL,
    evidence_policy TEXT NOT NULL DEFAULT 'full',
    screenshot_generation_status TEXT NOT NULL DEFAULT 'full_before_after_diff',
    error_details TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(event_id) REFERENCES change_events(event_id) ON DELETE CASCADE,
    FOREIGN KEY(target_id) REFERENCES monitor_targets(target_id) ON DELETE CASCADE,
    FOREIGN KEY(previous_snapshot_id) REFERENCES page_snapshots(snapshot_id) ON DELETE CASCADE,
    FOREIGN KEY(current_snapshot_id) REFERENCES page_snapshots(snapshot_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_change_evidence_event
    ON change_evidence(event_id);
CREATE INDEX IF NOT EXISTS idx_change_evidence_target
    ON change_evidence(target_id, captured_at DESC);
CREATE INDEX IF NOT EXISTS idx_change_evidence_page
    ON change_evidence(page_id, captured_at DESC);
CREATE INDEX IF NOT EXISTS idx_change_evidence_site
    ON change_evidence(site_id);

CREATE TABLE IF NOT EXISTS scan_runs (
    scan_id TEXT PRIMARY KEY,
    scan_number INTEGER NOT NULL,
    site_id TEXT,
    target_id TEXT,
    url TEXT NOT NULL,
    max_pages INTEGER NOT NULL DEFAULT 10,
    compare_against TEXT NOT NULL DEFAULT 'previous_scan',
    include_summary INTEGER NOT NULL DEFAULT 1,
    include_screenshots INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'running',
    scan_status TEXT NOT NULL DEFAULT 'running',
    is_baseline INTEGER NOT NULL DEFAULT 0,
    previous_scan_id TEXT,
    previous_scan_number INTEGER,
    baseline_scan_id TEXT,
    baseline_description TEXT NOT NULL DEFAULT '',
    pages_scanned INTEGER NOT NULL DEFAULT 0,
    changed_count INTEGER NOT NULL DEFAULT 0,
    change_count INTEGER NOT NULL DEFAULT 0,
    unchanged_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    previous_captured_at TEXT,
    current_captured_at TEXT,
    error_details TEXT
);

CREATE INDEX IF NOT EXISTS idx_scan_runs_number
    ON scan_runs(scan_number DESC);

CREATE TABLE IF NOT EXISTS scan_queue (
    job_id TEXT PRIMARY KEY,
    scan_id TEXT,
    site_id TEXT,
    page_id TEXT,
    target_id TEXT NOT NULL,
    url TEXT NOT NULL,
    job_type TEXT NOT NULL DEFAULT 'scan',
    status TEXT NOT NULL DEFAULT 'pending',
    priority TEXT NOT NULL DEFAULT 'medium',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 2,
    next_retry_at TEXT,
    error_details TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(site_id) REFERENCES registered_sites(site_id) ON DELETE CASCADE,
    FOREIGN KEY(target_id) REFERENCES monitor_targets(target_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_scan_queue_status_priority
    ON scan_queue(status, next_retry_at, priority, created_at);
CREATE INDEX IF NOT EXISTS idx_scan_queue_target_status
    ON scan_queue(target_id, status);
CREATE INDEX IF NOT EXISTS idx_scan_queue_scan_id
    ON scan_queue(scan_id, status);

CREATE TABLE IF NOT EXISTS scan_page_results (
    result_id TEXT PRIMARY KEY,
    scan_id TEXT NOT NULL,
    page_id TEXT,
    target_id TEXT,
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    result_status TEXT NOT NULL DEFAULT 'unchanged',
    check_id TEXT,
    previous_snapshot_id TEXT,
    current_snapshot_id TEXT,
    event_id TEXT,
    previous_version_number INTEGER,
    current_version_number INTEGER,
    content_change_count INTEGER NOT NULL DEFAULT 0,
    visual_change_count INTEGER NOT NULL DEFAULT 0,
    change_categories_json TEXT NOT NULL DEFAULT '[]',
    category_flags_json TEXT NOT NULL DEFAULT '{}',
    summary_lines_json TEXT NOT NULL DEFAULT '[]',
    change_details_json TEXT NOT NULL DEFAULT '[]',
    screenshot_generation_status TEXT NOT NULL DEFAULT 'not_run',
    severity TEXT,
    previous_captured_at TEXT,
    current_captured_at TEXT,
    comparison_label TEXT NOT NULL DEFAULT '',
    before_screenshot_url TEXT,
    after_screenshot_url TEXT,
    diff_screenshot_url TEXT,
    snapshot_screenshot_url TEXT,
    error_details TEXT,
    detected_at TEXT,
    FOREIGN KEY(scan_id) REFERENCES scan_runs(scan_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_scan_page_results_scan
    ON scan_page_results(scan_id);
"""


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str) or not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


_MONITOR_SCHEMA_LOCK = threading.Lock()
_MONITOR_SCHEMA_INITIALIZED: set[str] = set()
_T = TypeVar("_T")


class MonitorStorage:
    """Neon PostgreSQL + BYTEA object store manager for website change monitoring."""

    def __init__(self, settings: MonitorSettings | None = None) -> None:
        self.settings = settings or MonitorSettings()
        self.object_store = NeonObjectStorage(self.settings.database_url)

    def _db_url(self) -> str:
        return resolve_database_url(self.settings.database_url)

    def _connect(self):
        return get_connection(self._db_url())

    def _run_tx(self, fn: Callable[[psycopg.Connection[dict[str, Any]]], _T]) -> _T:
        """Execute a transactional DB callback with automatic retry on closed/stale Neon connections."""
        def _op() -> _T:
            with self._connect() as conn:
                return fn(conn)

        return run_with_db_retry(_op)

    def check_health(self) -> bool:
        """Verify live Neon PostgreSQL connectivity and monitoring schema."""
        try:
            self.init_db()
            return check_postgres_health(self._db_url())
        except Exception:
            return False

    def init_db(self) -> None:
        """Create monitoring tables, object store table, safe column migrations, and indexes in Neon."""
        db_url = self._db_url()
        if db_url in _MONITOR_SCHEMA_INITIALIZED:
            return
        with _MONITOR_SCHEMA_LOCK:
            if db_url in _MONITOR_SCHEMA_INITIALIZED:
                return

            required_tables = (
                "monitor_targets",
                "monitor_versions",
                "monitor_checks",
                "registered_sites",
                "discovered_pages",
                "page_snapshots",
                "change_events",
                "change_evidence",
                "scan_runs",
                "scan_queue",
                "scan_page_results",
            )
            column_migrations: tuple[tuple[str, str, str], ...] = (
                ("page_snapshots", "screenshot_path", "TEXT"),
                ("page_snapshots", "resources_hash", "TEXT NOT NULL DEFAULT ''"),
                ("page_snapshots", "visual_hash", "TEXT NOT NULL DEFAULT ''"),
                ("page_snapshots", "resources_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("page_snapshots", "api_hash", "TEXT NOT NULL DEFAULT ''"),
                ("page_snapshots", "api_data_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("page_snapshots", "is_active_baseline", "INTEGER NOT NULL DEFAULT 0"),
                ("monitor_targets", "active_baseline_version", "INTEGER"),
                ("monitor_targets", "priority", "TEXT NOT NULL DEFAULT 'medium'"),
                ("registered_sites", "sitemap_url", "TEXT"),
                ("registered_sites", "crawl_depth", "INTEGER NOT NULL DEFAULT 6"),
                ("registered_sites", "monitoring_scope", "TEXT NOT NULL DEFAULT 'same_domain'"),
                (
                    "registered_sites",
                    "query_param_rules_json",
                    """TEXT NOT NULL DEFAULT '{"mode":"default","params":[]}'""",
                ),
                ("registered_sites", "discover_api_endpoints", "INTEGER NOT NULL DEFAULT 0"),
                ("registered_sites", "auth_config_json", "TEXT"),
                ("registered_sites", "api_endpoints_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("discovered_pages", "priority", "TEXT NOT NULL DEFAULT 'medium'"),
                ("discovered_pages", "original_url", "TEXT NOT NULL DEFAULT ''"),
                ("discovered_pages", "canonical_url", "TEXT"),
                ("discovered_pages", "page_category", "TEXT NOT NULL DEFAULT 'Other / Unknown'"),
                ("discovered_pages", "discovery_source", "TEXT NOT NULL DEFAULT 'internal_link'"),
                ("discovered_pages", "monitoring_status", "TEXT NOT NULL DEFAULT 'discovered'"),
                ("discovered_pages", "last_successful_scan_at", "TEXT"),
                ("discovered_pages", "last_scan_error", "TEXT"),
                ("change_events", "evidence_status", "TEXT NOT NULL DEFAULT 'none'"),
                ("change_events", "evidence_id", "TEXT"),
                ("change_evidence", "evidence_policy", "TEXT NOT NULL DEFAULT 'full'"),
                (
                    "change_evidence",
                    "screenshot_generation_status",
                    "TEXT NOT NULL DEFAULT 'full_before_after_diff'",
                ),
                ("monitor_checks", "execution_status", "TEXT NOT NULL DEFAULT 'UNCHANGED'"),
                ("monitor_checks", "started_at", "TEXT"),
                ("monitor_checks", "completed_at", "TEXT"),
                ("monitor_checks", "capture_status", "TEXT NOT NULL DEFAULT 'completed'"),
                ("monitor_checks", "comparison_status", "TEXT NOT NULL DEFAULT 'completed'"),
                ("monitor_checks", "screenshot_generation_status", "TEXT NOT NULL DEFAULT 'not_run'"),
                ("monitor_checks", "baseline_snapshot_id", "TEXT"),
                ("monitor_checks", "new_snapshot_id", "TEXT"),
                ("monitor_checks", "change_categories", "TEXT NOT NULL DEFAULT '[]'"),
                ("scan_runs", "target_id", "TEXT"),
                ("scan_runs", "scan_status", "TEXT NOT NULL DEFAULT 'running'"),
                ("scan_runs", "is_baseline", "INTEGER NOT NULL DEFAULT 0"),
                ("scan_runs", "previous_scan_id", "TEXT"),
                ("scan_runs", "previous_scan_number", "INTEGER"),
                ("scan_runs", "baseline_scan_id", "TEXT"),
                ("scan_runs", "change_count", "INTEGER NOT NULL DEFAULT 0"),
                ("scan_runs", "previous_captured_at", "TEXT"),
                ("scan_runs", "current_captured_at", "TEXT"),
                ("scan_page_results", "severity", "TEXT"),
                ("scan_page_results", "previous_captured_at", "TEXT"),
                ("scan_page_results", "current_captured_at", "TEXT"),
                ("scan_page_results", "comparison_label", "TEXT NOT NULL DEFAULT ''"),
            )
            post_migration_indexes: tuple[tuple[str, str], ...] = (
                (
                    "idx_discovered_pages_category_status",
                    "CREATE INDEX IF NOT EXISTS idx_discovered_pages_category_status "
                    "ON discovered_pages(site_id, page_category, monitoring_status);",
                ),
                (
                    "idx_scan_runs_site_number",
                    "CREATE INDEX IF NOT EXISTS idx_scan_runs_site_number "
                    "ON scan_runs(site_id, scan_number DESC);",
                ),
                (
                    "idx_scan_runs_status",
                    "CREATE INDEX IF NOT EXISTS idx_scan_runs_status "
                    "ON scan_runs(status, started_at DESC);",
                ),
                (
                    "idx_discovered_pages_target",
                    "CREATE INDEX IF NOT EXISTS idx_discovered_pages_target "
                    "ON discovered_pages(monitor_target_id);",
                ),
                (
                    "idx_page_snapshots_target_active",
                    "CREATE INDEX IF NOT EXISTS idx_page_snapshots_target_active "
                    "ON page_snapshots(target_id, is_active_baseline, version_number DESC);",
                ),
                (
                    "idx_scan_runs_url_status",
                    "CREATE INDEX IF NOT EXISTS idx_scan_runs_url_status "
                    "ON scan_runs(url, status, scan_number DESC);",
                ),
                (
                    "idx_monitor_targets_due",
                    "CREATE INDEX IF NOT EXISTS idx_monitor_targets_due "
                    "ON monitor_targets(enabled, next_run_at);",
                ),
            )

            def _ensure() -> None:
                with self._connect() as conn:
                    col_rows = conn.execute(
                        """
                        SELECT table_name, column_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = ANY(%s)
                        """,
                        (list(required_tables),),
                    ).fetchall()
                    existing_tables = {str(r["table_name"]) for r in col_rows}
                    existing_cols = {(str(r["table_name"]), str(r["column_name"])) for r in col_rows}

                    if not set(required_tables).issubset(existing_tables):
                        for stmt in CREATE_MONITOR_TABLES_SQL.strip().split(";"):
                            s = stmt.strip()
                            if s:
                                conn.execute(s)
                        col_rows = conn.execute(
                            """
                            SELECT table_name, column_name
                            FROM information_schema.columns
                            WHERE table_schema = 'public' AND table_name = ANY(%s)
                            """,
                            (list(required_tables),),
                        ).fetchall()
                        existing_cols = {
                            (str(r["table_name"]), str(r["column_name"])) for r in col_rows
                        }

                    self.object_store.init_schema(conn)

                    for tbl, col, ddl in column_migrations:
                        if (tbl, col) not in existing_cols:
                            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS {col} {ddl};")

                    idx_names = [name for name, _ in post_migration_indexes]
                    existing_idx_rows = conn.execute(
                        """
                        SELECT indexname
                        FROM pg_indexes
                        WHERE schemaname = 'public' AND indexname = ANY(%s)
                        """,
                        (idx_names,),
                    ).fetchall()
                    existing_idx = {str(r["indexname"]) for r in existing_idx_rows}
                    for idx_name, idx_sql in post_migration_indexes:
                        if idx_name not in existing_idx:
                            conn.execute(idx_sql)

            run_with_db_retry(_ensure)
            _MONITOR_SCHEMA_INITIALIZED.add(db_url)

    def load_artifact_bytes(self, stored_key: str) -> bytes | None:
        """Load stored binary object bytes from Neon object storage."""
        return self.object_store.get_bytes(stored_key)

    def delete_target(self, target_id: str) -> bool:
        """Delete a monitor target row (cascading versions/checks) and its Neon stored objects."""
        self.init_db()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> bool:
            cur = conn.execute(
                "DELETE FROM monitor_targets WHERE target_id = %s",
                (target_id,),
            )
            deleted = int(cur.rowcount or 0) > 0
            if not deleted:
                return False
            self.object_store.delete_prefix(f"targets/{target_id}", conn=conn)
            return True

        return self._run_tx(_op)

    def get_version_with_changes(
        self,
        version_id: str,
    ) -> tuple[MonitorVersionRecord | None, list[SemanticChange]]:
        """Fetch a stored version by version_id and any linked semantic changes from monitor_checks."""
        self.init_db()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> tuple[MonitorVersionRecord | None, list[SemanticChange]]:
            row = conn.execute(
                "SELECT * FROM monitor_versions WHERE version_id = %s",
                (version_id,),
            ).fetchone()
            if row is None:
                return None, []
            version = self._row_to_version(row)
            check_row = conn.execute(
                """
                SELECT * FROM monitor_checks
                WHERE target_id = %s AND new_version_number = %s
                ORDER BY checked_at DESC
                LIMIT 1
                """,
                (version.target_id, version.version_number),
            ).fetchone()
            semantic_changes = (
                self._row_to_check(check_row).semantic_changes
                if check_row is not None
                else []
            )
            return version, semantic_changes

        return self._run_tx(_op)

    def _row_to_target(self, row: Mapping[str, Any]) -> MonitorTarget:
        keys = row.keys()
        allow_priv = row["allow_private_urls"]
        return MonitorTarget(
            target_id=row["target_id"],
            url=row["url"],
            domain=row["domain"],
            name=row["name"],
            interval_preset=row["interval_preset"],
            interval_seconds=int(row["interval_seconds"]),
            viewport_width=int(row["viewport_width"]),
            viewport_height=int(row["viewport_height"]),
            timeout_ms=int(row["timeout_ms"]),
            wait_after_load_ms=int(row["wait_after_load_ms"]),
            disable_animations=bool(row["disable_animations"]),
            scroll_to_load=bool(row["scroll_to_load"]),
            confirm_noise=bool(row["confirm_noise"]),
            noise_confirm_delay_ms=int(row["noise_confirm_delay_ms"]),
            allow_private_urls=None if allow_priv is None else bool(allow_priv),
            priority=row["priority"] if "priority" in keys and row["priority"] else "medium",
            enabled=bool(row["enabled"]),
            latest_version=int(row["latest_version"]),
            active_baseline_version=(
                int(row["active_baseline_version"])
                if "active_baseline_version" in keys and row["active_baseline_version"] is not None
                else None
            ),
            last_checked_at=row["last_checked_at"],
            next_run_at=row["next_run_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _row_to_version(self, row: Mapping[str, Any]) -> MonitorVersionRecord:
        regions_raw = _parse_json(row["changed_regions"], [])
        return MonitorVersionRecord(
            version_id=row["version_id"],
            target_id=row["target_id"],
            version_number=int(row["version_number"]),
            url=row["url"],
            final_url=row["final_url"],
            page_title=row["page_title"],
            captured_at=row["captured_at"],
            fingerprints=FingerprintSet(
                dom_content_hash=row["dom_content_hash"],
                dom_structure_hash=row["dom_structure_hash"],
                screenshot_phash=row["screenshot_phash"],
            ),
            dom_snapshot_path=row["dom_snapshot_path"],
            screenshot_path=row["screenshot_path"],
            screenshot_width=int(row["screenshot_width"]),
            screenshot_height=int(row["screenshot_height"]),
            change_classifications=_parse_json(row["change_classifications"], []),
            changed_regions=[ChangedRegion.model_validate(item) for item in regions_raw],
            change_summary=_parse_json(row["change_summary"], {}),
            status=row["status"],
            is_baseline=bool(row["is_baseline"]),
        )

    @staticmethod
    def _infer_execution_status(status: str) -> ExecutionLifecycleStatus:
        mapping: dict[str, ExecutionLifecycleStatus] = {
            "pending": "PENDING",
            "capturing": "CAPTURING",
            "comparing": "COMPARING",
            "changed": "CHANGED",
            "failed": "FAILED",
            "blocked": "FAILED",
            "unchanged": "UNCHANGED",
            "baseline_saved": "UNCHANGED",
        }
        return mapping.get(status, "UNCHANGED")

    def _row_to_check(self, row: Mapping[str, Any]) -> MonitorCheckRecord:
        keys = row.keys()
        fps: FingerprintSet | None = None
        if row["dom_content_hash"] and row["dom_structure_hash"] and row["screenshot_phash"]:
            fps = FingerprintSet(
                dom_content_hash=row["dom_content_hash"],
                dom_structure_hash=row["dom_structure_hash"],
                screenshot_phash=row["screenshot_phash"],
            )
        regions_raw = _parse_json(row["changed_regions"], [])
        semantic_raw = _parse_json(row["semantic_changes"], [])
        raw_exec_status = row["execution_status"] if "execution_status" in keys and row["execution_status"] else None
        exec_status = raw_exec_status or self._infer_execution_status(str(row["status"]))
        return MonitorCheckRecord(
            check_id=row["check_id"],
            target_id=row["target_id"],
            checked_at=row["checked_at"],
            started_at=row["started_at"] if "started_at" in keys else None,
            completed_at=row["completed_at"] if "completed_at" in keys else None,
            duration_seconds=float(row["duration_seconds"]),
            status=row["status"],
            execution_status=exec_status,
            capture_status=row["capture_status"] if "capture_status" in keys and row["capture_status"] else "completed",
            comparison_status=row["comparison_status"] if "comparison_status" in keys and row["comparison_status"] else "completed",
            screenshot_generation_status=(
                row["screenshot_generation_status"]
                if "screenshot_generation_status" in keys and row["screenshot_generation_status"]
                else "not_run"
            ),
            baseline_version_number=row["baseline_version_number"],
            new_version_number=row["new_version_number"],
            baseline_snapshot_id=row["baseline_snapshot_id"] if "baseline_snapshot_id" in keys else None,
            new_snapshot_id=row["new_snapshot_id"] if "new_snapshot_id" in keys else None,
            url=row["url"],
            final_url=row["final_url"],
            page_title=row["page_title"],
            fingerprints=fps,
            tier1_decision=row["tier1_decision"],
            ssim_score=row["ssim_score"],
            visual_diff_ratio=row["visual_diff_ratio"],
            change_categories=_parse_json(row["change_categories"], []) if "change_categories" in keys else [],
            change_classifications=_parse_json(row["change_classifications"], []),
            changed_regions=[ChangedRegion.model_validate(item) for item in regions_raw],
            semantic_changes=[SemanticChange.model_validate(item) for item in semantic_raw],
            ocr_findings=_parse_json(row["ocr_findings"], []),
            noise_filtered_count=int(row["noise_filtered_count"] or 0),
            error_details=row["error_details"],
        )

    def upsert_target(self, config: MonitorTargetConfig) -> MonitorTarget:
        """Register or update a monitored website target."""
        self.init_db()
        allow_private = (
            self.settings.allow_private_urls
            if config.allow_private_urls is None
            else config.allow_private_urls
        )
        validated_url = validate_http_url(config.url, allow_private=allow_private)
        domain = sanitize_domain(validated_url)
        interval_seconds = resolve_interval_seconds(
            config.interval_preset,
            config.custom_interval_seconds,
        )
        now = utc_now_iso()
        target_id = config.target_id or str(uuid.uuid4())
        name = (config.name or domain).strip() or domain
        allow_priv_db = None if config.allow_private_urls is None else int(config.allow_private_urls)

        existing_row: dict[str, Any] | None = None
        initial_next_run = config.initial_next_run_at or now

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> dict[str, Any]:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"target:{target_id}",),
            )
            existing = conn.execute(
                "SELECT 1 FROM monitor_targets WHERE target_id = %s",
                (target_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO monitor_targets (
                        target_id, url, domain, name, interval_preset, interval_seconds,
                        viewport_width, viewport_height, timeout_ms, wait_after_load_ms,
                        disable_animations, scroll_to_load, confirm_noise, noise_confirm_delay_ms,
                        allow_private_urls, priority, enabled, latest_version, last_checked_at, next_run_at,
                        created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0, NULL, %s, %s, %s)
                    """,
                    (
                        target_id,
                        validated_url,
                        domain,
                        name,
                        config.interval_preset,
                        interval_seconds,
                        config.viewport_width,
                        config.viewport_height,
                        config.timeout_ms,
                        config.wait_after_load_ms,
                        int(config.disable_animations),
                        int(config.scroll_to_load),
                        int(config.confirm_noise),
                        config.noise_confirm_delay_ms,
                        allow_priv_db,
                        config.priority,
                        int(config.enabled),
                        initial_next_run,
                        now,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE monitor_targets
                    SET url = %s, domain = %s, name = %s, interval_preset = %s, interval_seconds = %s,
                        viewport_width = %s, viewport_height = %s, timeout_ms = %s, wait_after_load_ms = %s,
                        disable_animations = %s, scroll_to_load = %s, confirm_noise = %s,
                        noise_confirm_delay_ms = %s, allow_private_urls = %s, priority = %s, enabled = %s, updated_at = %s
                    WHERE target_id = %s
                    """,
                    (
                        validated_url,
                        domain,
                        name,
                        config.interval_preset,
                        interval_seconds,
                        config.viewport_width,
                        config.viewport_height,
                        config.timeout_ms,
                        config.wait_after_load_ms,
                        int(config.disable_animations),
                        int(config.scroll_to_load),
                        int(config.confirm_noise),
                        config.noise_confirm_delay_ms,
                        allow_priv_db,
                        config.priority,
                        int(config.enabled),
                        now,
                        target_id,
                    ),
                )
            stored_row = conn.execute(
                "SELECT * FROM monitor_targets WHERE target_id = %s",
                (target_id,),
            ).fetchone()
            assert stored_row is not None
            return stored_row

        existing_row = self._run_tx(_op)
        return self._row_to_target(existing_row)

    def get_target(self, target_id: str) -> MonitorTarget | None:
        """Fetch a single monitored target by ID."""
        self.init_db()
        def _query() -> dict[str, Any] | None:
            with self._connect() as conn:
                return conn.execute(
                    "SELECT * FROM monitor_targets WHERE target_id = %s",
                    (target_id,),
                ).fetchone()

        row = run_with_db_retry(_query)
        return self._row_to_target(row) if row is not None else None

    def list_targets(self, *, enabled_only: bool = False) -> list[MonitorTarget]:
        """List registered monitoring targets."""
        self.init_db()
        sql = "SELECT * FROM monitor_targets"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY created_at DESC"
        def _query() -> list[dict[str, Any]]:
            with self._connect() as conn:
                return conn.execute(sql).fetchall()

        rows = run_with_db_retry(_query)
        return [self._row_to_target(row) for row in rows]

    def list_due_targets(self, now_iso: str | None = None) -> list[MonitorTarget]:
        """List enabled targets whose next_run_at is unset or due at or before now_iso."""
        self.init_db()
        cutoff = now_iso or utc_now_iso()
        def _query() -> list[dict[str, Any]]:
            with self._connect() as conn:
                return conn.execute(
                    """
                    SELECT * FROM monitor_targets
                    WHERE enabled = 1 AND (next_run_at IS NULL OR next_run_at <= %s)
                    ORDER BY
                        CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END ASC,
                        COALESCE(next_run_at, created_at) ASC
                    """,
                    (cutoff,),
                ).fetchall()

        rows = run_with_db_retry(_query)
        return [self._row_to_target(row) for row in rows]

    def update_target_schedule(
        self,
        target_id: str,
        *,
        checked_at: str,
        next_run_at: str,
    ) -> None:
        """Update last_checked_at and next_run_at after a check finishes."""
        self.init_db()
        self._run_tx(
            lambda conn: conn.execute(
                """
                UPDATE monitor_targets
                SET last_checked_at = %s, next_run_at = %s, updated_at = %s
                WHERE target_id = %s
                """,
                (checked_at, next_run_at, utc_now_iso(), target_id),
            )
        )

    def get_latest_version(self, target_id: str) -> MonitorVersionRecord | None:
        """Return the latest successful stored version for a target."""
        self.init_db()
        row = self._run_tx(
            lambda conn: conn.execute(
                """
                SELECT * FROM monitor_versions
                WHERE target_id = %s
                ORDER BY version_number DESC
                LIMIT 1
                """,
                (target_id,),
            ).fetchone()
        )
        return self._row_to_version(row) if row is not None else None

    def get_active_baseline_version(self, target_id: str) -> MonitorVersionRecord | None:
        """Return the active comparison baseline version for a target (falling back to latest)."""
        target = self.get_target(target_id)
        if target is not None and target.active_baseline_version is not None:
            explicit = self.get_version(target_id, target.active_baseline_version)
            if explicit is not None:
                return explicit
        return self.get_latest_version(target_id)

    def get_version(self, target_id: str, version_number: int) -> MonitorVersionRecord | None:
        """Fetch a specific version number for a target."""
        self.init_db()
        row = self._run_tx(
            lambda conn: conn.execute(
                """
                SELECT * FROM monitor_versions
                WHERE target_id = %s AND version_number = %s
                """,
                (target_id, version_number),
            ).fetchone()
        )
        return self._row_to_version(row) if row is not None else None

    def list_versions(self, target_id: str, limit: int = 50) -> list[MonitorVersionRecord]:
        """List versions for a target ordered newest first."""
        self.init_db()
        rows = self._run_tx(
            lambda conn: conn.execute(
                """
                SELECT * FROM monitor_versions
                WHERE target_id = %s
                ORDER BY version_number DESC
                LIMIT %s
                """,
                (target_id, limit),
            ).fetchall()
        )
        return [self._row_to_version(row) for row in rows]

    def save_version(
        self,
        *,
        target_id: str,
        url: str,
        final_url: str,
        page_title: str,
        captured_at: str,
        fingerprints: FingerprintSet,
        normalized_dom_payload: dict[str, Any],
        screenshot_bytes: bytes,
        screenshot_width: int,
        screenshot_height: int,
        change_classifications: list[str] | None = None,
        changed_regions: list[ChangedRegion] | None = None,
        change_summary: dict[str, Any] | None = None,
        force: bool = False,
    ) -> tuple[MonitorVersionRecord, bool]:
        """Save a new website version (baseline or meaningful change) without duplicating identical versions."""
        self.init_db()
        compressed_dom = gzip.compress(
            json.dumps(normalized_dom_payload, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        )
        classifications = change_classifications or []
        regions = changed_regions or []
        summary = change_summary or {}

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> tuple[MonitorVersionRecord, bool]:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"version:{target_id}",),
            )
            latest_row = conn.execute(
                """
                SELECT * FROM monitor_versions
                WHERE target_id = %s
                ORDER BY version_number DESC
                LIMIT 1
                """,
                (target_id,),
            ).fetchone()
            latest = self._row_to_version(latest_row) if latest_row is not None else None

            target_row = conn.execute(
                "SELECT active_baseline_version FROM monitor_targets WHERE target_id = %s",
                (target_id,),
            ).fetchone()
            active: MonitorVersionRecord | None = latest
            if target_row is not None and target_row["active_baseline_version"] is not None:
                explicit_row = conn.execute(
                    "SELECT * FROM monitor_versions WHERE target_id = %s AND version_number = %s",
                    (target_id, int(target_row["active_baseline_version"])),
                ).fetchone()
                if explicit_row is not None:
                    active = self._row_to_version(explicit_row)

            if (
                not force
                and active is not None
                and active.fingerprints.dom_content_hash == fingerprints.dom_content_hash
                and active.fingerprints.dom_structure_hash == fingerprints.dom_structure_hash
                and active.fingerprints.screenshot_phash == fingerprints.screenshot_phash
                and not classifications
                and not regions
            ):
                return active, False

            next_version = 1 if latest is None else latest.version_number + 1
            version_id = str(uuid.uuid4())
            is_baseline = latest is None

            dom_rel = f"targets/{target_id}/versions/v{next_version:04d}/dom_snapshot.json.gz"
            shot_rel = f"targets/{target_id}/versions/v{next_version:04d}/screenshot.png"
            self.object_store.put_bytes(
                dom_rel, compressed_dom, content_type="application/gzip", conn=conn
            )
            self.object_store.put_bytes(
                shot_rel, screenshot_bytes, content_type="image/png", conn=conn
            )
            conn.execute(
                """
                INSERT INTO monitor_versions (
                    version_id, target_id, version_number, url, final_url, page_title,
                    captured_at, dom_content_hash, dom_structure_hash, screenshot_phash,
                    dom_snapshot_path, screenshot_path, screenshot_width, screenshot_height,
                    change_classifications, changed_regions, change_summary, status, is_baseline
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'completed', %s)
                """,
                (
                    version_id,
                    target_id,
                    next_version,
                    url,
                    final_url,
                    page_title,
                    captured_at,
                    fingerprints.dom_content_hash,
                    fingerprints.dom_structure_hash,
                    fingerprints.screenshot_phash,
                    dom_rel,
                    shot_rel,
                    screenshot_width,
                    screenshot_height,
                    json.dumps(classifications),
                    json.dumps([region.model_dump() for region in regions]),
                    json.dumps(summary),
                    int(is_baseline),
                ),
            )
            conn.execute(
                """
                UPDATE monitor_targets
                SET latest_version = %s, active_baseline_version = %s, updated_at = %s
                WHERE target_id = %s
                """,
                (next_version, next_version, utc_now_iso(), target_id),
            )
            saved_row = conn.execute(
                "SELECT * FROM monitor_versions WHERE version_id = %s",
                (version_id,),
            ).fetchone()
            assert saved_row is not None
            return self._row_to_version(saved_row), True

        return self._run_tx(_op)

    def load_dom_snapshot(self, version: MonitorVersionRecord) -> dict[str, Any]:
        """Decompress and parse the stored normalized DOM snapshot for a version."""
        raw_bytes = self.object_store.get_bytes(version.dom_snapshot_path)
        if raw_bytes is None:
            raise FileNotFoundError(f"DOM snapshot object '{version.dom_snapshot_path}' not found in Neon.")
        raw = gzip.decompress(raw_bytes).decode("utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}

    def load_screenshot_bytes(self, version: MonitorVersionRecord) -> bytes:
        """Read the PNG screenshot bytes for a stored version."""
        raw_bytes = self.object_store.get_bytes(version.screenshot_path)
        if raw_bytes is None:
            raise FileNotFoundError(f"Screenshot object '{version.screenshot_path}' not found in Neon.")
        return raw_bytes

    def record_check(self, check: MonitorCheckRecord) -> MonitorCheckRecord:
        """Persist or update a check execution record without modifying website version history."""
        self.init_db()
        self._run_tx(
            lambda conn: conn.execute(
                """
                INSERT INTO monitor_checks (
                    check_id, target_id, checked_at, duration_seconds, status,
                    baseline_version_number, new_version_number, url, final_url, page_title,
                    dom_content_hash, dom_structure_hash, screenshot_phash, tier1_decision,
                    ssim_score, visual_diff_ratio, change_classifications, changed_regions,
                    semantic_changes, ocr_findings, noise_filtered_count, error_details,
                    execution_status, started_at, completed_at, capture_status,
                    comparison_status, screenshot_generation_status,
                    baseline_snapshot_id, new_snapshot_id, change_categories
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(check_id) DO UPDATE SET
                    checked_at = excluded.checked_at,
                    duration_seconds = excluded.duration_seconds,
                    status = excluded.status,
                    baseline_version_number = excluded.baseline_version_number,
                    new_version_number = excluded.new_version_number,
                    final_url = excluded.final_url,
                    page_title = excluded.page_title,
                    dom_content_hash = excluded.dom_content_hash,
                    dom_structure_hash = excluded.dom_structure_hash,
                    screenshot_phash = excluded.screenshot_phash,
                    tier1_decision = excluded.tier1_decision,
                    ssim_score = excluded.ssim_score,
                    visual_diff_ratio = excluded.visual_diff_ratio,
                    change_classifications = excluded.change_classifications,
                    changed_regions = excluded.changed_regions,
                    semantic_changes = excluded.semantic_changes,
                    ocr_findings = excluded.ocr_findings,
                    noise_filtered_count = excluded.noise_filtered_count,
                    error_details = excluded.error_details,
                    execution_status = excluded.execution_status,
                    started_at = COALESCE(monitor_checks.started_at, excluded.started_at),
                    completed_at = excluded.completed_at,
                    capture_status = excluded.capture_status,
                    comparison_status = excluded.comparison_status,
                    screenshot_generation_status = excluded.screenshot_generation_status,
                    baseline_snapshot_id = excluded.baseline_snapshot_id,
                    new_snapshot_id = excluded.new_snapshot_id,
                    change_categories = excluded.change_categories
                """,
                (
                    check.check_id,
                    check.target_id,
                    check.checked_at,
                    check.duration_seconds,
                    check.status,
                    check.baseline_version_number,
                    check.new_version_number,
                    check.url,
                    check.final_url,
                    check.page_title,
                    check.fingerprints.dom_content_hash if check.fingerprints else None,
                    check.fingerprints.dom_structure_hash if check.fingerprints else None,
                    check.fingerprints.screenshot_phash if check.fingerprints else None,
                    check.tier1_decision,
                    check.ssim_score,
                    check.visual_diff_ratio,
                    json.dumps(check.change_classifications),
                    json.dumps([region.model_dump() for region in check.changed_regions]),
                    json.dumps([change.model_dump() for change in check.semantic_changes]),
                    json.dumps(check.ocr_findings),
                    check.noise_filtered_count,
                    check.error_details,
                    check.execution_status,
                    check.started_at,
                    check.completed_at,
                    check.capture_status,
                    check.comparison_status,
                    check.screenshot_generation_status,
                    check.baseline_snapshot_id,
                    check.new_snapshot_id,
                    json.dumps(check.change_categories),
                ),
            )
        )
        return check

    def list_checks(self, target_id: str, limit: int = 50) -> list[MonitorCheckRecord]:
        """List check execution metadata for a target ordered newest first."""
        self.init_db()
        rows = self._run_tx(
            lambda conn: conn.execute(
                """
                SELECT * FROM monitor_checks
                WHERE target_id = %s
                ORDER BY checked_at DESC
                LIMIT %s
                """,
                (target_id, limit),
            ).fetchall()
        )
        return [self._row_to_check(row) for row in rows]

    def get_target_by_url(self, url: str) -> MonitorTarget | None:
        """Find an existing monitoring target matching an exact or normalized URL."""
        self.init_db()
        normalized = normalize_http_url(url)

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> MonitorTarget | None:
            row = conn.execute(
                "SELECT * FROM monitor_targets WHERE url = %s LIMIT 1",
                (normalized or url,),
            ).fetchone()
            if row is not None:
                return self._row_to_target(row)
            if normalized:
                for candidate in conn.execute("SELECT * FROM monitor_targets").fetchall():
                    if normalize_http_url(candidate["url"]) == normalized:
                        return self._row_to_target(candidate)
            return None

        return self._run_tx(_op)

    def _get_site_counts(self, conn: psycopg.Connection[dict[str, Any]], site_id: str) -> tuple[int, int, int]:
        row = conn.execute(
            """
            SELECT
                SUM(CASE WHEN discovery_status = 'discovered' THEN 1 ELSE 0 END) AS discovered_count,
                SUM(CASE WHEN discovery_status = 'failed' THEN 1 ELSE 0 END) AS failed_count,
                SUM(CASE WHEN monitor_target_id IS NOT NULL THEN 1 ELSE 0 END) AS monitored_count
            FROM discovered_pages
            WHERE site_id = %s
            """,
            (site_id,),
        ).fetchone()
        if row is None:
            return (0, 0, 0)
        return (
            int(row["discovered_count"] or 0),
            int(row["failed_count"] or 0),
            int(row["monitored_count"] or 0),
        )

    def _row_to_site(
        self,
        row: Mapping[str, Any],
        counts: tuple[int, int, int] = (0, 0, 0),
    ) -> RegisteredSite:
        keys = row.keys()
        allow_priv = row["allow_private_urls"]
        auth_raw = row["auth_config_json"] if "auth_config_json" in keys else None
        qrules_raw = row["query_param_rules_json"] if "query_param_rules_json" in keys else None
        api_raw = row["api_endpoints_json"] if "api_endpoints_json" in keys else None
        return RegisteredSite(
            site_id=row["site_id"],
            name=row["name"],
            base_url=row["base_url"],
            domain=row["domain"],
            status=row["status"],
            sitemap_url=row["sitemap_url"] if "sitemap_url" in keys else None,
            crawl_depth=int(row["crawl_depth"]) if "crawl_depth" in keys and row["crawl_depth"] is not None else 6,
            max_pages=int(row["max_pages"]),
            monitor_interval_seconds=int(row["monitor_interval_seconds"]),
            monitoring_scope=(
                row["monitoring_scope"]
                if "monitoring_scope" in keys and row["monitoring_scope"]
                else "same_domain"
            ),
            query_param_rules=_parse_json(qrules_raw, {"mode": "default", "params": []}),
            discover_api_endpoints=(
                bool(row["discover_api_endpoints"])
                if "discover_api_endpoints" in keys and row["discover_api_endpoints"] is not None
                else False
            ),
            has_auth_config=bool(auth_raw and auth_raw not in {"null", "{}"}),
            api_endpoints=_parse_json(api_raw, []),
            allow_private_urls=None if allow_priv is None else bool(allow_priv),
            pages_discovered=counts[0],
            pages_failed=counts[1],
            pages_monitored=counts[2],
            discovery_started_at=row["discovery_started_at"],
            discovery_completed_at=row["discovery_completed_at"],
            discovery_error=row["discovery_error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _row_to_discovered_page(self, row: Mapping[str, Any]) -> DiscoveredPageRecord:
        keys = row.keys()
        return DiscoveredPageRecord(
            page_id=row["page_id"],
            site_id=row["site_id"],
            url=row["url"],
            original_url=(
                row["original_url"]
                if "original_url" in keys and row["original_url"]
                else row["url"]
            ),
            canonical_url=row["canonical_url"] if "canonical_url" in keys else None,
            title=row["title"],
            crawl_depth=int(row["crawl_depth"]),
            priority=row["priority"] if "priority" in keys and row["priority"] else "medium",
            page_category=(
                row["page_category"]
                if "page_category" in keys and row["page_category"]
                else "Other / Unknown"
            ),
            discovery_source=(
                row["discovery_source"]
                if "discovery_source" in keys and row["discovery_source"]
                else "internal_link"
            ),
            discovery_status=row["discovery_status"],
            monitoring_status=(
                row["monitoring_status"]
                if "monitoring_status" in keys and row["monitoring_status"]
                else ("failed" if row["discovery_status"] == "failed" else "discovered")
            ),
            http_status=row["http_status"],
            error_details=row["error_details"],
            last_successful_scan_at=(
                row["last_successful_scan_at"] if "last_successful_scan_at" in keys else None
            ),
            last_scan_error=row["last_scan_error"] if "last_scan_error" in keys else None,
            monitor_target_id=row["monitor_target_id"],
            discovered_at=row["discovered_at"],
            updated_at=row["updated_at"],
        )

    def register_site(self, request: SiteRegisterRequest) -> RegisteredSite:
        """Register a new website for discovery, rejecting duplicate normalized base URLs."""
        self.init_db()
        allow_private = (
            self.settings.allow_private_urls
            if request.allow_private_urls is None
            else request.allow_private_urls
        )
        validated_url = validate_http_url(request.url, allow_private=allow_private)
        base_url = normalize_http_url(validated_url, query_param_rules=request.query_param_rules)
        if not base_url:
            raise ValueError(f"Invalid HTTP/HTTPS URL '{request.url}'.")

        validated_sitemap: str | None = None
        if request.sitemap_url:
            validated_sitemap = validate_http_url(request.sitemap_url, allow_private=allow_private)

        domain = sanitize_domain(base_url)
        name = (request.name or domain).strip() or domain
        now = utc_now_iso()
        site_id = str(uuid.uuid4())
        allow_priv_db = None if request.allow_private_urls is None else int(request.allow_private_urls)
        qrules_json = json.dumps(request.query_param_rules or {"mode": "default", "params": []})
        auth_json = json.dumps(request.auth_config) if request.auth_config else None

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> None:
            existing = conn.execute(
                "SELECT site_id FROM registered_sites WHERE base_url = %s",
                (base_url,),
            ).fetchone()
            if existing is not None:
                raise DuplicateSiteError(f"Website '{base_url}' is already registered.")
            conn.execute(
                """
                INSERT INTO registered_sites (
                    site_id, name, base_url, domain, status,
                    sitemap_url, crawl_depth, max_pages, monitor_interval_seconds,
                    monitoring_scope, query_param_rules_json, discover_api_endpoints,
                    auth_config_json, api_endpoints_json, allow_private_urls,
                    created_at, updated_at
                ) VALUES (%s, %s, %s, %s, 'registered', %s, %s, %s, %s, %s, %s, %s, %s, '[]', %s, %s, %s)
                """,
                (
                    site_id,
                    name,
                    base_url,
                    domain,
                    validated_sitemap,
                    request.crawl_depth,
                    request.max_pages,
                    request.monitor_interval_seconds,
                    request.monitoring_scope,
                    qrules_json,
                    int(request.discover_api_endpoints),
                    auth_json,
                    allow_priv_db,
                    now,
                    now,
                ),
            )

        try:
            self._run_tx(_op)
        except psycopg.IntegrityError as exc:
            raise DuplicateSiteError(f"Website '{base_url}' is already registered.") from exc

        stored = self.get_site(site_id)
        assert stored is not None
        return stored

    def get_site_auth_config(self, site_id: str) -> dict[str, Any] | None:
        """Fetch raw optional auth_config JSON for internal crawler/check use."""
        self.init_db()
        row = self._run_tx(
            lambda conn: conn.execute(
                "SELECT auth_config_json FROM registered_sites WHERE site_id = %s",
                (site_id,),
            ).fetchone()
        )
        if row is None or not row["auth_config_json"]:
            return None
        parsed = _parse_json(row["auth_config_json"], None)
        return parsed if isinstance(parsed, dict) else None

    def update_site_config(
        self,
        site_id: str,
        payload: SiteConfigUpdateRequest,
    ) -> RegisteredSite | None:
        """Update centralized configuration on an existing registered website."""
        existing = self.get_site(site_id)
        if existing is None:
            return None
        allow_private = (
            self.settings.allow_private_urls
            if existing.allow_private_urls is None
            else existing.allow_private_urls
        )
        updates: list[str] = []
        params: list[Any] = []
        if payload.name is not None and payload.name.strip():
            updates.append("name = %s")
            params.append(payload.name.strip())
        if payload.sitemap_url is not None:
            cleaned_sm = payload.sitemap_url.strip()
            if cleaned_sm:
                cleaned_sm = validate_http_url(cleaned_sm, allow_private=allow_private)
            updates.append("sitemap_url = %s")
            params.append(cleaned_sm or None)
        if payload.crawl_depth is not None:
            updates.append("crawl_depth = %s")
            params.append(payload.crawl_depth)
        if payload.max_pages is not None:
            updates.append("max_pages = %s")
            params.append(payload.max_pages)
        if payload.monitor_interval_seconds is not None:
            updates.append("monitor_interval_seconds = %s")
            params.append(payload.monitor_interval_seconds)
        if payload.monitoring_scope is not None:
            updates.append("monitoring_scope = %s")
            params.append(payload.monitoring_scope)
        if payload.query_param_rules is not None:
            updates.append("query_param_rules_json = %s")
            params.append(json.dumps(payload.query_param_rules))
        if payload.discover_api_endpoints is not None:
            updates.append("discover_api_endpoints = %s")
            params.append(int(payload.discover_api_endpoints))
        if payload.auth_config is not None:
            updates.append("auth_config_json = %s")
            params.append(json.dumps(payload.auth_config) if payload.auth_config else None)
        if not updates:
            return existing
        updates.append("updated_at = %s")
        params.append(utc_now_iso())
        params.append(site_id)
        self._run_tx(
            lambda conn: conn.execute(
                f"UPDATE registered_sites SET {', '.join(updates)} WHERE site_id = %s",
                tuple(params),
            )
        )
        return self.get_site(site_id)

    def save_site_api_endpoints(self, site_id: str, endpoints: list[dict[str, Any]]) -> None:
        """Persist discovered public JSON API endpoint metadata on a registered website."""
        self.init_db()
        self._run_tx(
            lambda conn: conn.execute(
                "UPDATE registered_sites SET api_endpoints_json = %s, updated_at = %s WHERE site_id = %s",
                (json.dumps(endpoints[:50], ensure_ascii=False), utc_now_iso(), site_id),
            )
        )

    def get_site(self, site_id: str) -> RegisteredSite | None:
        """Fetch a registered website and its page counts by ID."""
        self.init_db()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> RegisteredSite | None:
            row = conn.execute(
                "SELECT * FROM registered_sites WHERE site_id = %s",
                (site_id,),
            ).fetchone()
            if row is None:
                return None
            counts = self._get_site_counts(conn, site_id)
            return self._row_to_site(row, counts)

        return self._run_tx(_op)

    def list_sites(self) -> list[RegisteredSite]:
        """List all registered websites ordered newest first with aggregated page counts."""
        self.init_db()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> list[RegisteredSite]:
            rows = conn.execute(
                """
                SELECT
                    rs.*,
                    COALESCE(dc.discovered_count, 0) AS discovered_count,
                    COALESCE(dc.failed_count, 0) AS failed_count,
                    COALESCE(dc.monitored_count, 0) AS monitored_count
                FROM registered_sites rs
                LEFT JOIN (
                    SELECT
                        site_id,
                        SUM(CASE WHEN discovery_status = 'discovered' THEN 1 ELSE 0 END) AS discovered_count,
                        SUM(CASE WHEN discovery_status = 'failed' THEN 1 ELSE 0 END) AS failed_count,
                        SUM(CASE WHEN monitor_target_id IS NOT NULL THEN 1 ELSE 0 END) AS monitored_count
                    FROM discovered_pages
                    GROUP BY site_id
                ) dc ON dc.site_id = rs.site_id
                ORDER BY rs.created_at DESC
                """
            ).fetchall()
            return [
                self._row_to_site(
                    row,
                    (
                        int(row["discovered_count"] or 0),
                        int(row["failed_count"] or 0),
                        int(row["monitored_count"] or 0),
                    ),
                )
                for row in rows
            ]

        return self._run_tx(_op)

    def update_site_discovery_state(
        self,
        site_id: str,
        *,
        status: SiteStatus,
        sitemap_url: str | None = None,
        crawl_depth: int | None = None,
        max_pages: int | None = None,
        monitor_interval_seconds: int | None = None,
        monitoring_scope: MonitoringScope | None = None,
        discover_api_endpoints: bool | None = None,
        discovery_started_at: str | None = None,
        discovery_completed_at: str | None = None,
        discovery_error: str | None = None,
    ) -> None:
        """Update discovery status and timestamps on a registered site."""
        self.init_db()
        self._run_tx(
            lambda conn: conn.execute(
                """
                UPDATE registered_sites
                SET status = %s,
                    sitemap_url = COALESCE(%s, sitemap_url),
                    crawl_depth = COALESCE(%s, crawl_depth),
                    max_pages = COALESCE(%s, max_pages),
                    monitor_interval_seconds = COALESCE(%s, monitor_interval_seconds),
                    monitoring_scope = COALESCE(%s, monitoring_scope),
                    discover_api_endpoints = COALESCE(%s, discover_api_endpoints),
                    discovery_started_at = COALESCE(%s, discovery_started_at),
                    discovery_completed_at = %s,
                    discovery_error = %s,
                    updated_at = %s
                WHERE site_id = %s
                """,
                (
                    status,
                    sitemap_url,
                    crawl_depth,
                    max_pages,
                    monitor_interval_seconds,
                    monitoring_scope,
                    int(discover_api_endpoints) if discover_api_endpoints is not None else None,
                    discovery_started_at,
                    discovery_completed_at,
                    discovery_error,
                    utc_now_iso(),
                    site_id,
                ),
            )
        )

    def upsert_discovered_page(
        self,
        *,
        site_id: str,
        url: str,
        title: str,
        crawl_depth: int,
        discovery_status: PageDiscoveryStatus,
        priority: PagePriority = "medium",
        original_url: str | None = None,
        canonical_url: str | None = None,
        page_category: PageCategory = "Other / Unknown",
        discovery_source: DiscoverySource = "internal_link",
        monitoring_status: PageMonitoringStatus | None = None,
        http_status: int | None = None,
        error_details: str | None = None,
        monitor_target_id: str | None = None,
        query_param_rules: dict[str, Any] | None = None,
    ) -> DiscoveredPageRecord:
        """Insert or update a normalized discovered page for a site without creating duplicates."""
        self.init_db()
        normalized_url = (
            normalize_http_url(url, query_param_rules=query_param_rules) or url.strip()
        )
        orig = (original_url or url).strip() or normalized_url
        now = utc_now_iso()
        clean_title = (title or "").strip()
        resolved_mon_status: PageMonitoringStatus = monitoring_status or (
            "failed"
            if discovery_status == "failed"
            else ("pending" if monitor_target_id else "discovered")
        )

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> dict[str, Any] | None:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"page:{site_id}:{normalized_url}",),
            )
            existing = conn.execute(
                "SELECT * FROM discovered_pages WHERE site_id = %s AND url = %s",
                (site_id, normalized_url),
            ).fetchone()
            if existing is None:
                page_id = str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO discovered_pages (
                        page_id, site_id, url, original_url, canonical_url, title,
                        crawl_depth, priority, page_category, discovery_source,
                        discovery_status, monitoring_status, http_status, error_details,
                        monitor_target_id, discovered_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        page_id,
                        site_id,
                        normalized_url,
                        orig,
                        canonical_url,
                        clean_title,
                        crawl_depth,
                        priority,
                        page_category,
                        discovery_source,
                        discovery_status,
                        resolved_mon_status,
                        http_status,
                        error_details,
                        monitor_target_id,
                        now,
                        now,
                    ),
                )
            else:
                page_id = existing["page_id"]
                existing_mon = (
                    existing["monitoring_status"]
                    if "monitoring_status" in existing.keys() and existing["monitoring_status"]
                    else "discovered"
                )
                next_mon = (
                    "failed"
                    if discovery_status == "failed"
                    else (
                        "monitored"
                        if existing_mon == "monitored"
                        else (monitoring_status or ("pending" if monitor_target_id else existing_mon))
                    )
                )
                conn.execute(
                    """
                    UPDATE discovered_pages
                    SET title = %s,
                        original_url = CASE WHEN original_url = '' THEN %s ELSE original_url END,
                        canonical_url = COALESCE(%s, canonical_url),
                        crawl_depth = LEAST(crawl_depth, %s),
                        priority = %s,
                        page_category = CASE WHEN %s != 'Other / Unknown' THEN %s ELSE page_category END,
                        discovery_source = COALESCE(NULLIF(discovery_source, ''), %s),
                        discovery_status = %s,
                        monitoring_status = %s,
                        http_status = %s,
                        error_details = %s,
                        monitor_target_id = COALESCE(%s, monitor_target_id),
                        updated_at = %s
                    WHERE page_id = %s
                    """,
                    (
                        clean_title or existing["title"],
                        orig,
                        canonical_url,
                        crawl_depth,
                        priority,
                        page_category,
                        page_category,
                        discovery_source,
                        discovery_status,
                        next_mon,
                        http_status,
                        error_details,
                        monitor_target_id,
                        now,
                        page_id,
                    ),
                )
            return conn.execute(
                "SELECT * FROM discovered_pages WHERE page_id = %s",
                (page_id,),
            ).fetchone()

        row = self._run_tx(_op)
        assert row is not None
        return self._row_to_discovered_page(row)

    def update_page_monitoring_outcome(
        self,
        *,
        target_id: str,
        monitoring_status: PageMonitoringStatus,
        last_successful_scan_at: str | None = None,
        last_scan_error: str | None = None,
        clear_error: bool = False,
    ) -> None:
        """Update discovered_pages inventory status after a monitoring check completes or fails."""
        self.init_db()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> None:
            if clear_error:
                conn.execute(
                    """
                    UPDATE discovered_pages
                    SET monitoring_status = %s,
                        last_successful_scan_at = COALESCE(%s, last_successful_scan_at),
                        last_scan_error = NULL,
                        updated_at = %s
                    WHERE monitor_target_id = %s
                    """,
                    (monitoring_status, last_successful_scan_at, utc_now_iso(), target_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE discovered_pages
                    SET monitoring_status = %s,
                        last_successful_scan_at = COALESCE(%s, last_successful_scan_at),
                        last_scan_error = COALESCE(%s, last_scan_error),
                        updated_at = %s
                    WHERE monitor_target_id = %s
                    """,
                    (
                        monitoring_status,
                        last_successful_scan_at,
                        last_scan_error,
                        utc_now_iso(),
                        target_id,
                    ),
                )

        self._run_tx(_op)

    def list_discovered_pages(self, site_id: str) -> list[DiscoveredPageRecord]:
        """List discovered pages for a website ordered by priority, crawl depth, and discovery time."""
        self.init_db()
        rows = self._run_tx(
            lambda conn: conn.execute(
                """
                SELECT * FROM discovered_pages
                WHERE site_id = %s
                ORDER BY
                    CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END ASC,
                    crawl_depth ASC,
                    discovered_at ASC
                """,
                (site_id,),
            ).fetchall()
        )
        return [self._row_to_discovered_page(row) for row in rows]

    def get_site_discovery_status(self, site_id: str) -> SiteDiscoveryStatus | None:
        """Return discovery status and page counts for a registered website."""
        site = self.get_site(site_id)
        if site is None:
            return None
        return SiteDiscoveryStatus(
            site_id=site.site_id,
            status=site.status,
            pages_discovered=site.pages_discovered,
            pages_failed=site.pages_failed,
            pages_monitored=site.pages_monitored,
            max_pages=site.max_pages,
            monitor_interval_seconds=site.monitor_interval_seconds,
            discovery_started_at=site.discovery_started_at,
            discovery_completed_at=site.discovery_completed_at,
            error_details=site.discovery_error,
        )

    def get_site_page_for_target(self, target_id: str) -> tuple[str | None, str]:
        """Return (site_id, page_id) for a monitor target, falling back to (None, target_id)."""
        self.init_db()
        row = self._run_tx(
            lambda conn: conn.execute(
                "SELECT site_id, page_id FROM discovered_pages WHERE monitor_target_id = %s LIMIT 1",
                (target_id,),
            ).fetchone()
        )
        if row is not None:
            return row["site_id"], row["page_id"]
        return None, target_id

    def resolve_page_or_target(self, page_or_target_id: str) -> tuple[str | None, str, str | None] | None:
        """Resolve either a discovered page_id or monitor target_id to (site_id, page_id, target_id)."""
        self.init_db()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> tuple[str | None, str, str | None] | None:
            page_row = conn.execute(
                "SELECT site_id, page_id, monitor_target_id FROM discovered_pages WHERE page_id = %s LIMIT 1",
                (page_or_target_id,),
            ).fetchone()
            if page_row is not None:
                return page_row["site_id"], page_row["page_id"], page_row["monitor_target_id"]
            target_row = conn.execute(
                "SELECT target_id FROM monitor_targets WHERE target_id = %s LIMIT 1",
                (page_or_target_id,),
            ).fetchone()
            if target_row is not None:
                linked = conn.execute(
                    "SELECT site_id, page_id FROM discovered_pages WHERE monitor_target_id = %s LIMIT 1",
                    (page_or_target_id,),
                ).fetchone()
                if linked is not None:
                    return linked["site_id"], linked["page_id"], page_or_target_id
                return None, page_or_target_id, page_or_target_id
            return None

        return self._run_tx(_op)

    def _row_to_page_snapshot(self, row: Mapping[str, Any]) -> PageSnapshotRecord:
        keys = row.keys()
        components = _parse_json(row["components_json"], [])
        entities = _parse_json(row["entities_json"], {})
        layout = _parse_json(row["layout_json"], [])
        resources = _parse_json(row["resources_json"], {}) if "resources_json" in keys else {}
        api_data = _parse_json(row["api_data_json"], []) if "api_data_json" in keys else []
        section_hashes = _parse_json(row["section_hashes_json"], {})
        element_hashes = _parse_json(row["element_hashes_json"], [])
        entity_counts = {
            k: len(v) if isinstance(v, list) else 0 for k, v in entities.items()
        }
        return PageSnapshotRecord(
            snapshot_id=row["snapshot_id"],
            site_id=row["site_id"],
            page_id=row["page_id"],
            target_id=row["target_id"],
            version_number=int(row["version_number"]),
            url=row["url"],
            final_url=row["final_url"],
            page_title=row["page_title"],
            captured_at=row["captured_at"],
            viewport={
                "width": int(row["viewport_width"]),
                "height": int(row["viewport_height"]),
            },
            page_hash=row["page_hash"],
            dom_content_hash=row["dom_content_hash"],
            dom_structure_hash=row["dom_structure_hash"],
            resources_hash=row["resources_hash"] if "resources_hash" in keys and row["resources_hash"] else "",
            visual_hash=row["visual_hash"] if "visual_hash" in keys and row["visual_hash"] else "",
            api_hash=row["api_hash"] if "api_hash" in keys and row["api_hash"] else "",
            normalized_dom_path=row["normalized_dom_path"],
            screenshot_path=row["screenshot_path"] if "screenshot_path" in keys else None,
            component_count=len(components),
            entity_counts=entity_counts,
            layout_count=len(layout),
            is_baseline=bool(row["is_baseline"]),
            is_active_baseline=(
                bool(row["is_active_baseline"])
                if "is_active_baseline" in keys and row["is_active_baseline"] is not None
                else False
            ),
            section_hashes=section_hashes,
            element_hashes=element_hashes,
            components=components,
            entities=entities,
            layout=layout,
            resources=resources if isinstance(resources, dict) else {},
            api_data=api_data if isinstance(api_data, list) else [],
        )

    def _row_to_page_snapshot_summary(self, row: Mapping[str, Any]) -> PageSnapshotSummary:
        full = self._row_to_page_snapshot(row)
        return PageSnapshotSummary.model_validate(full.model_dump())

    def count_checks(self, target_id: str) -> int:
        """Return total executed checks recorded for a monitoring target."""
        self.init_db()
        row = self._run_tx(
            lambda conn: conn.execute(
                "SELECT COUNT(*) AS cnt FROM monitor_checks WHERE target_id = %s",
                (target_id,),
            ).fetchone()
        )
        return int(row["cnt"] or 0) if row is not None else 0

    def save_page_snapshot(
        self,
        *,
        site_id: str | None,
        page_id: str,
        target_id: str,
        url: str,
        final_url: str,
        page_title: str,
        captured_at: str,
        processed: dict[str, Any],
        screenshot_path: str | None = None,
        raw_html: str | None = None,
        force: bool = False,
    ) -> tuple[PageSnapshotRecord, bool]:
        """Save a baseline or changed Phase 3 page snapshot, avoiding duplicate identical snapshots."""
        self.init_db()
        page_hash = str(processed["page_hash"])
        resources_hash = str(processed.get("resources_hash") or "")
        visual_hash = str(processed.get("visual_hash") or "")
        api_hash = str(processed.get("api_hash") or "")
        dom_payload = {
            "url": processed.get("url", final_url),
            "page_title": processed.get("page_title", page_title),
            "html": raw_html or "",
            "normalized_dom": processed.get("normalized_dom", ""),
            "legacy_snapshot": processed.get("legacy_snapshot", {}),
            "resources": processed.get("resources", {}),
            "api_data": processed.get("api_data", []),
        }
        compressed_dom = gzip.compress(
            json.dumps(dom_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
        viewport = processed.get("viewport") or {"width": 1440, "height": 900}

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> tuple[PageSnapshotRecord, bool]:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"snapshot:{target_id}",),
            )
            latest_row = conn.execute(
                """
                SELECT * FROM page_snapshots
                WHERE page_id = %s OR target_id = %s
                ORDER BY version_number DESC
                LIMIT 1
                """,
                (target_id, target_id),
            ).fetchone()
            latest = self._row_to_page_snapshot(latest_row) if latest_row is not None else None

            active_row = conn.execute(
                """
                SELECT * FROM page_snapshots
                WHERE (page_id = %s OR target_id = %s) AND is_active_baseline = 1
                ORDER BY version_number DESC
                LIMIT 1
                """,
                (target_id, target_id),
            ).fetchone()
            active = self._row_to_page_snapshot(active_row) if active_row is not None else latest

            if (
                not force
                and active is not None
                and active.page_hash == page_hash
                and active.resources_hash == resources_hash
                and active.visual_hash == visual_hash
                and active.api_hash == api_hash
            ):
                return active, False

            next_version = 1 if latest is None else latest.version_number + 1
            snapshot_id = str(uuid.uuid4())
            is_baseline = latest is None
            dom_rel = f"targets/{target_id}/snapshots/s{next_version:04d}_dom.json.gz"

            self.object_store.put_bytes(
                dom_rel, compressed_dom, content_type="application/gzip", conn=conn
            )
            conn.execute(
                "UPDATE page_snapshots SET is_active_baseline = 0 WHERE target_id = %s",
                (target_id,),
            )
            conn.execute(
                """
                INSERT INTO page_snapshots (
                    snapshot_id, site_id, page_id, target_id, version_number,
                    url, final_url, page_title, captured_at,
                    viewport_width, viewport_height,
                    page_hash, dom_content_hash, dom_structure_hash,
                    resources_hash, visual_hash, api_hash,
                    section_hashes_json, element_hashes_json,
                    components_json, entities_json, layout_json, resources_json, api_data_json,
                    normalized_dom_path, screenshot_path, is_baseline, is_active_baseline
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1)
                """,
                (
                    snapshot_id,
                    site_id,
                    page_id,
                    target_id,
                    next_version,
                    url,
                    final_url,
                    page_title,
                    captured_at,
                    int(viewport.get("width", 1440)),
                    int(viewport.get("height", 900)),
                    page_hash,
                    str(processed["dom_content_hash"]),
                    str(processed["dom_structure_hash"]),
                    resources_hash,
                    visual_hash,
                    api_hash,
                    json.dumps(processed.get("section_hashes", {}), ensure_ascii=False),
                    json.dumps(processed.get("element_hashes", []), ensure_ascii=False),
                    json.dumps(processed.get("components", []), ensure_ascii=False),
                    json.dumps(processed.get("entities", {}), ensure_ascii=False),
                    json.dumps(processed.get("layout", []), ensure_ascii=False),
                    json.dumps(processed.get("resources", {}), ensure_ascii=False),
                    json.dumps(processed.get("api_data", []), ensure_ascii=False),
                    dom_rel,
                    screenshot_path,
                    int(is_baseline),
                ),
            )
            saved_row = conn.execute(
                "SELECT * FROM page_snapshots WHERE snapshot_id = %s",
                (snapshot_id,),
            ).fetchone()
            assert saved_row is not None
            return self._row_to_page_snapshot(saved_row), True

        return self._run_tx(_op)

    def update_page_snapshot_screenshot(self, snapshot_id: str, screenshot_path: str) -> None:
        """Associate a valid stored screenshot path with a Phase 3 snapshot."""
        self.init_db()
        self._run_tx(
            lambda conn: conn.execute(
                "UPDATE page_snapshots SET screenshot_path = %s WHERE snapshot_id = %s",
                (screenshot_path, snapshot_id),
            )
        )

    def get_latest_page_snapshot(self, page_or_target_id: str) -> PageSnapshotRecord | None:
        """Fetch the latest stored Phase 3 snapshot by page_id or target_id."""
        self.init_db()
        row = self._run_tx(
            lambda conn: conn.execute(
                """
                SELECT * FROM page_snapshots
                WHERE page_id = %s OR target_id = %s
                ORDER BY version_number DESC
                LIMIT 1
                """,
                (page_or_target_id, page_or_target_id),
            ).fetchone()
        )
        return self._row_to_page_snapshot(row) if row is not None else None

    def get_active_baseline_page_snapshot(self, page_or_target_id: str) -> PageSnapshotRecord | None:
        """Fetch the active comparison baseline Phase 3 snapshot, falling back to the latest snapshot."""
        self.init_db()
        row = self._run_tx(
            lambda conn: conn.execute(
                """
                SELECT * FROM page_snapshots
                WHERE (page_id = %s OR target_id = %s) AND is_active_baseline = 1
                ORDER BY version_number DESC
                LIMIT 1
                """,
                (page_or_target_id, page_or_target_id),
            ).fetchone()
        )
        if row is not None:
            return self._row_to_page_snapshot(row)
        return self.get_latest_page_snapshot(page_or_target_id)

    def restore_page_baseline(
        self,
        page_or_target_id: str,
        snapshot_id: str,
    ) -> tuple[PageSnapshotRecord, int | None]:
        """Set a historical snapshot version as the active baseline without deleting history."""
        self.init_db()
        resolved = self.resolve_page_or_target(page_or_target_id)
        if resolved is None:
            raise KeyError(f"Page '{page_or_target_id}' not found.")
        _, resolved_page_id, resolved_target_id = resolved
        target_snap = self.get_page_snapshot_by_id(snapshot_id)
        if target_snap is None or (
            target_snap.page_id != resolved_page_id and target_snap.target_id != resolved_target_id
        ):
            raise KeyError(f"Snapshot '{snapshot_id}' not found for page '{page_or_target_id}'.")

        prev_active = self.get_active_baseline_page_snapshot(target_snap.target_id)
        prev_active_ver = prev_active.version_number if prev_active is not None else None

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> None:
            conn.execute(
                "UPDATE page_snapshots SET is_active_baseline = 0 WHERE target_id = %s",
                (target_snap.target_id,),
            )
            conn.execute(
                "UPDATE page_snapshots SET is_active_baseline = 1 WHERE snapshot_id = %s",
                (target_snap.snapshot_id,),
            )
            conn.execute(
                """
                UPDATE monitor_targets
                SET active_baseline_version = %s, updated_at = %s
                WHERE target_id = %s
                """,
                (target_snap.version_number, utc_now_iso(), target_snap.target_id),
            )

        self._run_tx(_op)

        restored = self.get_page_snapshot_by_id(snapshot_id)
        assert restored is not None
        return restored, prev_active_ver

    def get_page_snapshot_by_id(self, snapshot_id: str) -> PageSnapshotRecord | None:
        """Fetch a single stored Phase 3 snapshot by snapshot_id."""
        self.init_db()
        row = self._run_tx(
            lambda conn: conn.execute(
                "SELECT * FROM page_snapshots WHERE snapshot_id = %s",
                (snapshot_id,),
            ).fetchone()
        )
        return self._row_to_page_snapshot(row) if row is not None else None

    def list_page_snapshots(self, page_or_target_id: str, limit: int = 50) -> list[PageSnapshotSummary]:
        """List stored Phase 3 snapshot history for a page or target newest first without loading full hash blobs."""
        self.init_db()
        rows = self._run_tx(
            lambda conn: conn.execute(
                """
                SELECT
                    snapshot_id, site_id, page_id, target_id, version_number,
                    url, final_url, page_title, captured_at,
                    viewport_width, viewport_height,
                    page_hash, dom_content_hash, dom_structure_hash,
                    resources_hash, visual_hash, api_hash,
                    normalized_dom_path, screenshot_path,
                    components_json, entities_json, layout_json,
                    is_baseline, is_active_baseline
                FROM page_snapshots
                WHERE page_id = %s OR target_id = %s
                ORDER BY version_number DESC
                LIMIT %s
                """,
                (page_or_target_id, page_or_target_id, limit),
            ).fetchall()
        )
        summaries: list[PageSnapshotSummary] = []
        for row in rows:
            keys = row.keys()
            components = _parse_json(row["components_json"], [])
            entities = _parse_json(row["entities_json"], {})
            layout = _parse_json(row["layout_json"], [])
            entity_counts = {
                k: len(v) if isinstance(v, list) else 0 for k, v in entities.items()
            }
            summaries.append(
                PageSnapshotSummary(
                    snapshot_id=row["snapshot_id"],
                    site_id=row["site_id"],
                    page_id=row["page_id"],
                    target_id=row["target_id"],
                    version_number=int(row["version_number"]),
                    url=row["url"],
                    final_url=row["final_url"],
                    page_title=row["page_title"],
                    captured_at=row["captured_at"],
                    viewport={
                        "width": int(row["viewport_width"]),
                        "height": int(row["viewport_height"]),
                    },
                    page_hash=row["page_hash"],
                    dom_content_hash=row["dom_content_hash"],
                    dom_structure_hash=row["dom_structure_hash"],
                    resources_hash=row["resources_hash"] if "resources_hash" in keys and row["resources_hash"] else "",
                    visual_hash=row["visual_hash"] if "visual_hash" in keys and row["visual_hash"] else "",
                    api_hash=row["api_hash"] if "api_hash" in keys and row["api_hash"] else "",
                    normalized_dom_path=row["normalized_dom_path"],
                    screenshot_path=row["screenshot_path"] if "screenshot_path" in keys else None,
                    component_count=len(components),
                    entity_counts=entity_counts,
                    layout_count=len(layout),
                    is_baseline=bool(row["is_baseline"]),
                    is_active_baseline=(
                        bool(row["is_active_baseline"])
                        if "is_active_baseline" in keys and row["is_active_baseline"] is not None
                        else False
                    ),
                )
            )
        return summaries

    def load_normalized_dom(self, snapshot: PageSnapshotSummary) -> dict[str, Any]:
        """Decompress and parse the stored normalized DOM JSON artifact."""
        raw_bytes = self.object_store.get_bytes(snapshot.normalized_dom_path)
        if raw_bytes is None:
            raise FileNotFoundError(
                f"Normalized DOM object '{snapshot.normalized_dom_path}' not found in Neon."
            )
        raw = gzip.decompress(raw_bytes).decode("utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}

    def _row_to_change_event(self, row: Mapping[str, Any]) -> ChangeEventRecord:
        keys = row.keys()
        return ChangeEventRecord(
            event_id=row["event_id"],
            site_id=row["site_id"],
            page_id=row["page_id"],
            target_id=row["target_id"],
            previous_snapshot_id=row["previous_snapshot_id"],
            current_snapshot_id=row["current_snapshot_id"],
            change_category=row["change_category"],
            severity=row["severity"],
            classification_reason=row["classification_reason"],
            changed_component=row["changed_component"],
            changed_entities=_parse_json(row["changed_entities_json"], []),
            before_values=_parse_json(row["before_values_json"], {}),
            after_values=_parse_json(row["after_values_json"], {}),
            detected_at=row["detected_at"],
            status=row["status"],
            evidence_status=row["evidence_status"] if "evidence_status" in keys and row["evidence_status"] else "none",
            evidence_id=row["evidence_id"] if "evidence_id" in keys else None,
            updated_at=row["updated_at"],
        )

    def create_change_event(
        self,
        *,
        site_id: str | None,
        page_id: str,
        target_id: str,
        previous_snapshot_id: str,
        current_snapshot_id: str,
        change_category: str,
        severity: EventSeverity,
        classification_reason: str,
        changed_component: str,
        changed_entities: list[dict[str, Any]],
        before_values: dict[str, Any],
        after_values: dict[str, Any],
        detected_at: str | None = None,
    ) -> tuple[ChangeEventRecord, bool]:
        """Persist a structured change event while preventing duplicate events for the same change."""
        self.init_db()
        fingerprint = hashlib.sha256(
            json.dumps(
                {
                    "target_id": target_id,
                    "change_category": change_category,
                    "changed_component": changed_component,
                    "before": before_values,
                    "after": after_values,
                },
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()

        now = detected_at or utc_now_iso()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> tuple[ChangeEventRecord, bool]:
            existing_pair = conn.execute(
                """
                SELECT * FROM change_events
                WHERE target_id = %s AND previous_snapshot_id = %s AND current_snapshot_id = %s
                LIMIT 1
                """,
                (target_id, previous_snapshot_id, current_snapshot_id),
            ).fetchone()
            if existing_pair is not None:
                return self._row_to_change_event(existing_pair), False

            latest_row = conn.execute(
                """
                SELECT * FROM change_events
                WHERE target_id = %s
                ORDER BY detected_at DESC
                LIMIT 1
                """,
                (target_id,),
            ).fetchone()
            if (
                latest_row is not None
                and latest_row["event_fingerprint"] == fingerprint
                and latest_row["status"] == "new"
            ):
                return self._row_to_change_event(latest_row), False

            event_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO change_events (
                    event_id, site_id, page_id, target_id,
                    previous_snapshot_id, current_snapshot_id,
                    change_category, severity, classification_reason,
                    changed_component, changed_entities_json,
                    before_values_json, after_values_json,
                    event_fingerprint, detected_at, status, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'new', %s)
                """,
                (
                    event_id,
                    site_id,
                    page_id,
                    target_id,
                    previous_snapshot_id,
                    current_snapshot_id,
                    change_category,
                    severity,
                    classification_reason,
                    changed_component,
                    json.dumps(changed_entities, ensure_ascii=False),
                    json.dumps(before_values, ensure_ascii=False),
                    json.dumps(after_values, ensure_ascii=False),
                    fingerprint,
                    now,
                    now,
                ),
            )
            created_row = conn.execute(
                "SELECT * FROM change_events WHERE event_id = %s",
                (event_id,),
            ).fetchone()
            assert created_row is not None
            return self._row_to_change_event(created_row), True

        return self._run_tx(_op)

    def get_change_event(self, event_id: str) -> ChangeEventRecord | None:
        """Retrieve a single persisted change event by ID."""
        self.init_db()
        row = self._run_tx(
            lambda conn: conn.execute(
                "SELECT * FROM change_events WHERE event_id = %s",
                (event_id,),
            ).fetchone()
        )
        return self._row_to_change_event(row) if row is not None else None

    def list_change_events(
        self,
        *,
        site_id: str | None = None,
        page_id: str | None = None,
        target_id: str | None = None,
        severity: EventSeverity | None = None,
        status: EventStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ChangeEventRecord]:
        """List change events with optional site, page, target, severity, and status filters."""
        self.init_db()
        clauses: list[str] = []
        params: list[Any] = []
        if site_id is not None:
            clauses.append("site_id = %s")
            params.append(site_id)
        if page_id is not None:
            clauses.append("(page_id = %s OR target_id = %s)")
            params.extend([page_id, page_id])
        if target_id is not None:
            clauses.append("target_id = %s")
            params.append(target_id)
        if severity is not None:
            clauses.append("severity = %s")
            params.append(severity)
        if status is not None:
            clauses.append("status = %s")
            params.append(status)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.extend([limit, offset])
        rows = self._run_tx(
            lambda conn: conn.execute(
                f"""
                SELECT * FROM change_events
                {where_sql}
                ORDER BY detected_at DESC
                LIMIT %s OFFSET %s
                """,
                tuple(params),
            ).fetchall()
        )
        return [self._row_to_change_event(row) for row in rows]

    def update_change_event_status(
        self,
        event_id: str,
        status: EventStatus,
    ) -> ChangeEventRecord | None:
        """Update the workflow status of an existing change event."""
        self.init_db()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> dict[str, Any] | None:
            cur = conn.execute(
                """
                UPDATE change_events
                SET status = %s, updated_at = %s
                WHERE event_id = %s
                """,
                (status, utc_now_iso(), event_id),
            )
            if cur.rowcount == 0:
                return None
            return conn.execute(
                "SELECT * FROM change_events WHERE event_id = %s",
                (event_id,),
            ).fetchone()

        row = self._run_tx(_op)
        return self._row_to_change_event(row) if row is not None else None



    def _row_to_change_evidence(self, row: Mapping[str, Any]) -> ChangeEvidenceRecord:
        keys = row.keys()
        regions_raw = _parse_json(row["changed_regions_json"], [])
        return ChangeEvidenceRecord(
            evidence_id=row["evidence_id"],
            event_id=row["event_id"],
            site_id=row["site_id"],
            page_id=row["page_id"],
            target_id=row["target_id"],
            previous_snapshot_id=row["previous_snapshot_id"],
            current_snapshot_id=row["current_snapshot_id"],
            before_screenshot_path=row["before_screenshot_path"],
            after_screenshot_path=row["after_screenshot_path"],
            diff_screenshot_path=row["diff_screenshot_path"],
            capture_mode=row["capture_mode"],
            viewport_width=int(row["viewport_width"]),
            viewport_height=int(row["viewport_height"]),
            page_url=row["page_url"],
            final_url=row["final_url"],
            difference_percentage=row["difference_percentage"],
            changed_regions=[ChangedRegion.model_validate(r) for r in regions_raw],
            difference_summary=_parse_json(row["difference_summary_json"], {}),
            captured_at=row["captured_at"],
            evidence_status=row["evidence_status"],
            evidence_policy=row["evidence_policy"] if "evidence_policy" in keys and row["evidence_policy"] else "full",
            screenshot_generation_status=(
                row["screenshot_generation_status"]
                if "screenshot_generation_status" in keys and row["screenshot_generation_status"]
                else "full_before_after_diff"
            ),
            error_details=row["error_details"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_change_evidence_by_event(self, event_id: str) -> ChangeEvidenceRecord | None:
        """Fetch stored screenshot evidence metadata for an event."""
        self.init_db()
        row = self._run_tx(
            lambda conn: conn.execute(
                "SELECT * FROM change_evidence WHERE event_id = %s",
                (event_id,),
            ).fetchone()
        )
        return self._row_to_change_evidence(row) if row is not None else None

    def update_change_event_evidence_status(
        self,
        event_id: str,
        *,
        evidence_status: EventEvidenceStatus,
        evidence_id: str | None = None,
    ) -> None:
        """Update evidence status and optional evidence_id on a change event."""
        self.init_db()
        self._run_tx(
            lambda conn: conn.execute(
                """
                UPDATE change_events
                SET evidence_status = %s, evidence_id = COALESCE(%s, evidence_id), updated_at = %s
                WHERE event_id = %s
                """,
                (evidence_status, evidence_id, utc_now_iso(), event_id),
            )
        )

    def save_change_evidence(
        self,
        *,
        event: ChangeEventRecord,
        capture_mode: CaptureMode,
        viewport_width: int,
        viewport_height: int,
        page_url: str,
        final_url: str,
        captured_at: str,
        before_png: bytes | None,
        after_png: bytes | None,
        diff_png: bytes | None,
        difference_percentage: float | None,
        changed_regions: list[dict[str, Any]],
        difference_summary: dict[str, Any],
        evidence_status: EvidenceStatus,
        reuse_before_screenshot_path: str | None = None,
        evidence_policy: str = "full",
        screenshot_generation_status: str = "full_before_after_diff",
        error_details: str | None = None,
    ) -> ChangeEvidenceRecord:
        """Persist evidence files under targets/<target_id>/evidence/<event_id>/ and metadata in SQLite."""
        self.init_db()
        existing = self.get_change_evidence_by_event(event.event_id)
        if existing is not None:
            return existing

        evidence_id = str(uuid.uuid4())
        evidence_prefix = f"targets/{event.target_id}/evidence/{event.event_id}"

        before_rel: str | None = reuse_before_screenshot_path
        after_rel: str | None = None
        diff_rel: str | None = None
        now = utc_now_iso()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> None:
            resolved_before = before_rel
            resolved_after = after_rel
            resolved_diff = diff_rel
            if before_png is not None:
                resolved_before = f"{evidence_prefix}/before.png"
                self.object_store.put_bytes(
                    resolved_before, before_png, content_type="image/png", conn=conn
                )
            if after_png is not None:
                resolved_after = f"{evidence_prefix}/after.png"
                self.object_store.put_bytes(
                    resolved_after, after_png, content_type="image/png", conn=conn
                )
            if diff_png is not None:
                resolved_diff = f"{evidence_prefix}/diff.png"
                self.object_store.put_bytes(
                    resolved_diff, diff_png, content_type="image/png", conn=conn
                )
            conn.execute(
                """
                INSERT INTO change_evidence (
                    evidence_id, event_id, site_id, page_id, target_id,
                    previous_snapshot_id, current_snapshot_id,
                    before_screenshot_path, after_screenshot_path, diff_screenshot_path,
                    capture_mode, viewport_width, viewport_height,
                    page_url, final_url, difference_percentage,
                    changed_regions_json, difference_summary_json,
                    captured_at, evidence_status, evidence_policy,
                    screenshot_generation_status, error_details,
                    created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    evidence_id,
                    event.event_id,
                    event.site_id,
                    event.page_id,
                    event.target_id,
                    event.previous_snapshot_id,
                    event.current_snapshot_id,
                    resolved_before,
                    resolved_after,
                    resolved_diff,
                    capture_mode,
                    viewport_width,
                    viewport_height,
                    page_url,
                    final_url,
                    difference_percentage,
                    json.dumps(changed_regions, ensure_ascii=False),
                    json.dumps(difference_summary, ensure_ascii=False),
                    captured_at,
                    evidence_status,
                    evidence_policy,
                    screenshot_generation_status,
                    error_details,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE change_events
                SET evidence_status = %s, evidence_id = %s, updated_at = %s
                WHERE event_id = %s
                """,
                (evidence_status, evidence_id, now, event.event_id),
            )

        self._run_tx(_op)

        stored = self.get_change_evidence_by_event(event.event_id)
        assert stored is not None
        return stored

    def list_pages_overview(
        self,
        *,
        site_id: str | None = None,
        discovery_status: PageDiscoveryStatus | None = None,
        page_category: PageCategory | None = None,
        monitoring_status: PageMonitoringStatus | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[int, list[PageOverviewRecord]]:
        """Return paginated discovered pages joined with site, monitoring, snapshot, and event stats."""
        self.init_db()
        clauses: list[str] = []
        params: list[Any] = []
        if site_id is not None:
            clauses.append("dp.site_id = %s")
            params.append(site_id)
        if discovery_status is not None:
            clauses.append("dp.discovery_status = %s")
            params.append(discovery_status)
        if page_category is not None:
            clauses.append("dp.page_category = %s")
            params.append(page_category)
        if monitoring_status is not None:
            clauses.append("dp.monitoring_status = %s")
            params.append(monitoring_status)
        if search and search.strip():
            like = f"%{search.strip()}%"
            clauses.append("(dp.url ILIKE %s OR dp.title ILIKE %s OR rs.name ILIKE %s)")
            params.extend([like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> tuple[int, list[dict[str, Any]]]:
            count_row = conn.execute(
                f"""
                SELECT COUNT(*) AS cnt
                FROM discovered_pages dp
                JOIN registered_sites rs ON rs.site_id = dp.site_id
                {where_sql}
                """,
                tuple(params),
            ).fetchone()
            total_matching = int(count_row["cnt"] or 0) if count_row is not None else 0

            rows = conn.execute(
                f"""
                SELECT
                    dp.*,
                    rs.name AS site_name,
                    rs.base_url AS site_base_url,
                    mt.enabled AS monitoring_enabled,
                    mt.interval_seconds AS interval_seconds,
                    mt.last_checked_at AS last_checked_at,
                    mt.next_run_at AS next_run_at,
                    lc.status AS last_check_status,
                    lc.execution_status AS last_execution_status,
                    lc.screenshot_generation_status AS last_screenshot_generation_status,
                    lc.error_details AS last_check_error,
                    ls.latest_page_hash AS latest_page_hash,
                    COALESCE(ss.snapshot_count, 0) AS snapshot_count,
                    COALESCE(es.event_count, 0) AS event_count,
                    es.last_event_at AS last_event_at
                FROM discovered_pages dp
                JOIN registered_sites rs ON rs.site_id = dp.site_id
                LEFT JOIN monitor_targets mt ON mt.target_id = dp.monitor_target_id
                LEFT JOIN LATERAL (
                    SELECT
                        mc.status,
                        mc.execution_status,
                        mc.screenshot_generation_status,
                        mc.error_details
                    FROM monitor_checks mc
                    WHERE mc.target_id = dp.monitor_target_id
                    ORDER BY mc.checked_at DESC
                    LIMIT 1
                ) lc ON dp.monitor_target_id IS NOT NULL
                LEFT JOIN LATERAL (
                    SELECT ps.page_hash AS latest_page_hash
                    FROM page_snapshots ps
                    WHERE ps.page_id = dp.page_id
                       OR (dp.monitor_target_id IS NOT NULL AND ps.target_id = dp.monitor_target_id)
                    ORDER BY ps.version_number DESC
                    LIMIT 1
                ) ls ON TRUE
                LEFT JOIN LATERAL (
                    SELECT COUNT(*) AS snapshot_count
                    FROM page_snapshots ps
                    WHERE ps.page_id = dp.page_id
                       OR (dp.monitor_target_id IS NOT NULL AND ps.target_id = dp.monitor_target_id)
                ) ss ON TRUE
                LEFT JOIN LATERAL (
                    SELECT
                        COUNT(*) AS event_count,
                        MAX(ce.detected_at) AS last_event_at
                    FROM change_events ce
                    WHERE ce.page_id = dp.page_id
                       OR (dp.monitor_target_id IS NOT NULL AND ce.target_id = dp.monitor_target_id)
                ) es ON TRUE
                {where_sql}
                ORDER BY dp.discovered_at DESC, dp.crawl_depth ASC
                LIMIT %s OFFSET %s
                """,
                tuple([*params, limit, offset]),
            ).fetchall()
            return total_matching, rows

        total_matching, rows = self._run_tx(_op)

        records = [
            PageOverviewRecord(
                page_id=row["page_id"],
                site_id=row["site_id"],
                site_name=row["site_name"],
                site_base_url=row["site_base_url"],
                url=row["url"],
                original_url=(
                    row["original_url"]
                    if "original_url" in row.keys() and row["original_url"]
                    else row["url"]
                ),
                canonical_url=row["canonical_url"] if "canonical_url" in row.keys() else None,
                title=row["title"],
                crawl_depth=int(row["crawl_depth"]),
                priority=row["priority"] if "priority" in row.keys() and row["priority"] else "medium",
                page_category=(
                    row["page_category"]
                    if "page_category" in row.keys() and row["page_category"]
                    else "Other / Unknown"
                ),
                discovery_source=(
                    row["discovery_source"]
                    if "discovery_source" in row.keys() and row["discovery_source"]
                    else "internal_link"
                ),
                discovery_status=row["discovery_status"],
                monitoring_status=(
                    row["monitoring_status"]
                    if "monitoring_status" in row.keys() and row["monitoring_status"]
                    else ("failed" if row["discovery_status"] == "failed" else "discovered")
                ),
                http_status=row["http_status"],
                error_details=row["error_details"],
                last_successful_scan_at=(
                    row["last_successful_scan_at"] if "last_successful_scan_at" in row.keys() else None
                ),
                last_scan_error=row["last_scan_error"] if "last_scan_error" in row.keys() else None,
                monitor_target_id=row["monitor_target_id"],
                monitoring_enabled=bool(row["monitoring_enabled"]) if row["monitoring_enabled"] is not None else False,
                interval_seconds=row["interval_seconds"],
                last_checked_at=row["last_checked_at"],
                next_run_at=row["next_run_at"],
                last_check_status=row["last_check_status"],
                last_execution_status=(
                    row["last_execution_status"]
                    if "last_execution_status" in row.keys() and row["last_execution_status"]
                    else None
                ),
                last_screenshot_generation_status=(
                    row["last_screenshot_generation_status"]
                    if "last_screenshot_generation_status" in row.keys()
                    and row["last_screenshot_generation_status"]
                    else None
                ),
                last_check_error=row["last_check_error"],
                latest_page_hash=row["latest_page_hash"],
                snapshot_count=int(row["snapshot_count"] or 0),
                event_count=int(row["event_count"] or 0),
                last_event_at=row["last_event_at"],
                discovered_at=row["discovered_at"],
            )
            for row in rows
        ]
        return total_matching, records

    def get_dashboard_summary(self) -> DashboardSummary:
        """Compute aggregated dashboard counts and recent monitoring/event activity."""
        self.init_db()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> DashboardSummary:
            site_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN status = 'discovering' THEN 1 ELSE 0 END) AS discovering
                FROM registered_sites
                """
            ).fetchone()
            page_row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN discovery_status = 'discovered' THEN 1 ELSE 0 END) AS discovered,
                    SUM(CASE WHEN discovery_status = 'failed' THEN 1 ELSE 0 END) AS failed
                FROM discovered_pages
                """
            ).fetchone()
            target_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) AS active
                FROM monitor_targets
                """
            ).fetchone()

            sev_counts = {"critical": 0, "major": 0, "moderate": 0, "minor": 0}
            status_counts = {"new": 0, "acknowledged": 0, "resolved": 0, "ignored": 0}
            total_events = 0
            for erow in conn.execute(
                "SELECT severity, status, COUNT(*) AS cnt FROM change_events GROUP BY severity, status"
            ).fetchall():
                cnt = int(erow["cnt"] or 0)
                total_events += cnt
                sev = str(erow["severity"])
                st = str(erow["status"])
                sev_counts[sev] = sev_counts.get(sev, 0) + cnt
                status_counts[st] = status_counts.get(st, 0) + cnt

            check_rows = conn.execute(
                "SELECT * FROM monitor_checks ORDER BY checked_at DESC LIMIT 10"
            ).fetchall()
            error_rows = conn.execute(
                "SELECT * FROM monitor_checks WHERE status IN ('failed', 'blocked') ORDER BY checked_at DESC LIMIT 10"
            ).fetchall()
            event_rows = conn.execute(
                "SELECT * FROM change_events ORDER BY detected_at DESC LIMIT 10"
            ).fetchall()

            return DashboardSummary(
                total_sites=int(site_row["total"] or 0) if site_row else 0,
                discovering_sites=int(site_row["discovering"] or 0) if site_row else 0,
                total_discovered_pages=int(page_row["discovered"] or 0) if page_row else 0,
                total_failed_pages=int(page_row["failed"] or 0) if page_row else 0,
                total_targets=int(target_row["total"] or 0) if target_row else 0,
                active_targets=int(target_row["active"] or 0) if target_row else 0,
                total_events=total_events,
                events_by_severity=sev_counts,
                events_by_status=status_counts,
                recent_checks=[self._row_to_check(r) for r in check_rows],
                recent_events=[self._row_to_change_event(r) for r in event_rows],
                recent_errors=[self._row_to_check(r) for r in error_rows],
            )

        return self._run_tx(_op)

    def get_discovered_page(self, page_id: str) -> DiscoveredPageRecord | None:
        """Fetch a single discovered page record by page_id."""
        self.init_db()
        row = self._run_tx(
            lambda conn: conn.execute(
                "SELECT * FROM discovered_pages WHERE page_id = %s",
                (page_id,),
            ).fetchone()
        )
        return self._row_to_discovered_page(row) if row is not None else None

    def link_page_target(self, page_id: str, target_id: str) -> None:
        """Link a discovered page row to its monitor_target_id."""
        self.init_db()
        self._run_tx(
            lambda conn: conn.execute(
                "UPDATE discovered_pages SET monitor_target_id = %s, updated_at = %s WHERE page_id = %s",
                (target_id, utc_now_iso(), page_id),
            )
        )

    def _remove_target_artifact_dirs(
        self,
        target_ids: set[str],
        extra_paths: set[str] | None = None,
        *,
        conn: psycopg.Connection[dict[str, Any]] | None = None,
    ) -> int:
        """Safely remove stored target prefixes and objects from Neon object storage."""
        removed = 0
        removed_prefixes: tuple[str, ...] = tuple(
            f"targets/{tid}/" for tid in target_ids if tid
        )
        for target_id in target_ids:
            if not target_id:
                continue
            deleted_count = self.object_store.delete_prefix(f"targets/{target_id}", conn=conn)
            if deleted_count > 0:
                removed += 1

        remaining_keys: list[str] = []
        for raw_path in extra_paths or set():
            if not raw_path:
                continue
            try:
                normalized_raw = normalize_object_key(raw_path)
            except ValueError:
                continue
            if removed_prefixes and normalized_raw.startswith(removed_prefixes):
                continue
            if normalized_raw.startswith("targets/"):
                remaining_keys.append(normalized_raw)
        if remaining_keys:
            self.object_store.delete_keys(remaining_keys, conn=conn)
        return removed

    def delete_site(self, site_id: str) -> dict[str, int] | None:
        """Transactionally delete a registered site, its pages/targets/snapshots/events/evidence, and artifact files."""
        self.init_db()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> dict[str, int] | None:
            exists = conn.execute(
                "SELECT 1 FROM registered_sites WHERE site_id = %s",
                (site_id,),
            ).fetchone()
            if exists is None:
                return None

            candidate_targets: set[str] = set()
            for sql in (
                "SELECT monitor_target_id AS tid FROM discovered_pages WHERE site_id = %s AND monitor_target_id IS NOT NULL",
                "SELECT DISTINCT target_id AS tid FROM page_snapshots WHERE site_id = %s AND target_id IS NOT NULL",
                "SELECT DISTINCT target_id AS tid FROM change_events WHERE site_id = %s AND target_id IS NOT NULL",
                "SELECT DISTINCT target_id AS tid FROM change_evidence WHERE site_id = %s AND target_id IS NOT NULL",
            ):
                for row in conn.execute(sql, (site_id,)).fetchall():
                    if row["tid"]:
                        candidate_targets.add(str(row["tid"]))

            other_referenced: set[str] = {
                str(r["tid"])
                for r in conn.execute(
                    "SELECT monitor_target_id AS tid FROM discovered_pages WHERE site_id != %s AND monitor_target_id IS NOT NULL",
                    (site_id,),
                ).fetchall()
                if r["tid"]
            }
            removable_targets = candidate_targets - other_referenced

            artifact_paths: set[str] = set()
            for row in conn.execute(
                "SELECT normalized_dom_path, screenshot_path FROM page_snapshots WHERE site_id = %s",
                (site_id,),
            ).fetchall():
                if row["normalized_dom_path"]:
                    artifact_paths.add(str(row["normalized_dom_path"]))
                if row["screenshot_path"]:
                    artifact_paths.add(str(row["screenshot_path"]))
            for row in conn.execute(
                "SELECT before_screenshot_path, after_screenshot_path, diff_screenshot_path FROM change_evidence WHERE site_id = %s",
                (site_id,),
            ).fetchall():
                for col in ("before_screenshot_path", "after_screenshot_path", "diff_screenshot_path"):
                    if row[col]:
                        artifact_paths.add(str(row[col]))

            del_evidence = conn.execute("DELETE FROM change_evidence WHERE site_id = %s", (site_id,)).rowcount
            del_events = conn.execute("DELETE FROM change_events WHERE site_id = %s", (site_id,)).rowcount
            del_snapshots = conn.execute("DELETE FROM page_snapshots WHERE site_id = %s", (site_id,)).rowcount
            del_pages = conn.execute("DELETE FROM discovered_pages WHERE site_id = %s", (site_id,)).rowcount
            del_sites = conn.execute("DELETE FROM registered_sites WHERE site_id = %s", (site_id,)).rowcount

            del_targets = 0
            if removable_targets:
                placeholders = ",".join("%s" for _ in removable_targets)
                del_targets = int(
                    conn.execute(
                        f"DELETE FROM monitor_targets WHERE target_id IN ({placeholders})",
                        tuple(removable_targets),
                    ).rowcount
                    or 0
                )

            removed_dirs = self._remove_target_artifact_dirs(
                removable_targets, artifact_paths, conn=conn
            )
            return {
                "deleted_sites": int(del_sites or 0),
                "deleted_pages": int(del_pages or 0),
                "deleted_targets": int(del_targets),
                "deleted_snapshots": int(del_snapshots or 0),
                "deleted_events": int(del_events or 0),
                "deleted_evidence": int(del_evidence or 0),
                "deleted_artifact_dirs": removed_dirs,
            }

        return self._run_tx(_op)

    def delete_discovered_page(self, page_id: str) -> dict[str, int] | None:
        """Transactionally delete a discovered page, unreferenced target, snapshots/events/evidence, and files."""
        self.init_db()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> dict[str, int] | None:
            row = conn.execute(
                "SELECT site_id, monitor_target_id FROM discovered_pages WHERE page_id = %s",
                (page_id,),
            ).fetchone()
            if row is None:
                return None

            target_id = str(row["monitor_target_id"]) if row["monitor_target_id"] else None
            removable_targets: set[str] = set()
            if target_id:
                other_ref = conn.execute(
                    "SELECT 1 FROM discovered_pages WHERE page_id != %s AND monitor_target_id = %s LIMIT 1",
                    (page_id, target_id),
                ).fetchone()
                if other_ref is None:
                    removable_targets.add(target_id)

            artifact_paths: set[str] = set()
            for srow in conn.execute(
                "SELECT normalized_dom_path, screenshot_path FROM page_snapshots WHERE page_id = %s",
                (page_id,),
            ).fetchall():
                if srow["normalized_dom_path"]:
                    artifact_paths.add(str(srow["normalized_dom_path"]))
                if srow["screenshot_path"]:
                    artifact_paths.add(str(srow["screenshot_path"]))
            for erow in conn.execute(
                "SELECT before_screenshot_path, after_screenshot_path, diff_screenshot_path FROM change_evidence WHERE page_id = %s",
                (page_id,),
            ).fetchall():
                for col in ("before_screenshot_path", "after_screenshot_path", "diff_screenshot_path"):
                    if erow[col]:
                        artifact_paths.add(str(erow[col]))

            del_evidence = conn.execute("DELETE FROM change_evidence WHERE page_id = %s", (page_id,)).rowcount
            del_events = conn.execute("DELETE FROM change_events WHERE page_id = %s", (page_id,)).rowcount
            del_snapshots = conn.execute("DELETE FROM page_snapshots WHERE page_id = %s", (page_id,)).rowcount
            del_pages = conn.execute("DELETE FROM discovered_pages WHERE page_id = %s", (page_id,)).rowcount

            del_targets = 0
            if removable_targets:
                placeholders = ",".join("%s" for _ in removable_targets)
                del_targets = int(
                    conn.execute(
                        f"DELETE FROM monitor_targets WHERE target_id IN ({placeholders})",
                        tuple(removable_targets),
                    ).rowcount
                    or 0
                )

            removed_dirs = self._remove_target_artifact_dirs(
                removable_targets, artifact_paths, conn=conn
            )
            return {
                "deleted_pages": int(del_pages or 0),
                "deleted_targets": int(del_targets),
                "deleted_snapshots": int(del_snapshots or 0),
                "deleted_events": int(del_events or 0),
                "deleted_evidence": int(del_evidence or 0),
                "deleted_artifact_dirs": removed_dirs,
            }

        return self._run_tx(_op)

    def clear_monitoring_data(
        self,
        *,
        site_id: str | None = None,
        delete_registered_sites: bool = False,
    ) -> dict[str, int]:
        """Transactionally clear all or one-site monitoring data without touching the capture DB."""
        self.init_db()
        now = utc_now_iso()

        if site_id is not None:
            site = self.get_site(site_id)
            if site is None:
                raise KeyError(f"Registered site '{site_id}' not found.")

            if delete_registered_sites:
                res = self.delete_site(site_id)
                assert res is not None
                return res

            def _clear_site(conn: psycopg.Connection[dict[str, Any]]) -> dict[str, int]:
                candidate_targets: set[str] = set()
                for sql in (
                    "SELECT monitor_target_id AS tid FROM discovered_pages WHERE site_id = %s AND monitor_target_id IS NOT NULL",
                    "SELECT DISTINCT target_id AS tid FROM page_snapshots WHERE site_id = %s AND target_id IS NOT NULL",
                    "SELECT DISTINCT target_id AS tid FROM change_events WHERE site_id = %s AND target_id IS NOT NULL",
                    "SELECT DISTINCT target_id AS tid FROM change_evidence WHERE site_id = %s AND target_id IS NOT NULL",
                ):
                    for row in conn.execute(sql, (site_id,)).fetchall():
                        if row["tid"]:
                            candidate_targets.add(str(row["tid"]))

                other_referenced: set[str] = {
                    str(r["tid"])
                    for r in conn.execute(
                        "SELECT monitor_target_id AS tid FROM discovered_pages WHERE site_id != %s AND monitor_target_id IS NOT NULL",
                        (site_id,),
                    ).fetchall()
                    if r["tid"]
                }
                removable_targets = candidate_targets - other_referenced

                artifact_paths: set[str] = set()
                for row in conn.execute(
                    "SELECT normalized_dom_path, screenshot_path FROM page_snapshots WHERE site_id = %s",
                    (site_id,),
                ).fetchall():
                    if row["normalized_dom_path"]:
                        artifact_paths.add(str(row["normalized_dom_path"]))
                    if row["screenshot_path"]:
                        artifact_paths.add(str(row["screenshot_path"]))
                for row in conn.execute(
                    "SELECT before_screenshot_path, after_screenshot_path, diff_screenshot_path FROM change_evidence WHERE site_id = %s",
                    (site_id,),
                ).fetchall():
                    for col in ("before_screenshot_path", "after_screenshot_path", "diff_screenshot_path"):
                        if row[col]:
                            artifact_paths.add(str(row[col]))

                del_evidence = conn.execute("DELETE FROM change_evidence WHERE site_id = %s", (site_id,)).rowcount
                del_events = conn.execute("DELETE FROM change_events WHERE site_id = %s", (site_id,)).rowcount
                del_snapshots = conn.execute("DELETE FROM page_snapshots WHERE site_id = %s", (site_id,)).rowcount
                del_pages = conn.execute("DELETE FROM discovered_pages WHERE site_id = %s", (site_id,)).rowcount
                del_targets = 0
                if removable_targets:
                    placeholders = ",".join("%s" for _ in removable_targets)
                    del_targets = int(
                        conn.execute(
                            f"DELETE FROM monitor_targets WHERE target_id IN ({placeholders})",
                            tuple(removable_targets),
                        ).rowcount
                        or 0
                    )

                conn.execute(
                    """
                    UPDATE registered_sites
                    SET status = 'registered',
                        discovery_started_at = NULL,
                        discovery_completed_at = NULL,
                        discovery_error = NULL,
                        updated_at = %s
                    WHERE site_id = %s
                    """,
                    (now, site_id),
                )

                removed_dirs = self._remove_target_artifact_dirs(
                    removable_targets, artifact_paths, conn=conn
                )
                return {
                    "deleted_sites": 0,
                    "deleted_pages": int(del_pages or 0),
                    "deleted_targets": int(del_targets),
                    "deleted_snapshots": int(del_snapshots or 0),
                    "deleted_events": int(del_events or 0),
                    "deleted_evidence": int(del_evidence or 0),
                    "deleted_artifact_dirs": removed_dirs,
                }

            return self._run_tx(_clear_site)

        # Clear all monitoring data across the monitoring store in leaf-to-root FK order.
        def _clear_all(conn: psycopg.Connection[dict[str, Any]]) -> dict[str, int]:
            del_evidence = conn.execute("DELETE FROM change_evidence").rowcount
            del_events = conn.execute("DELETE FROM change_events").rowcount
            del_scan_pages = conn.execute("DELETE FROM scan_page_results").rowcount
            conn.execute("DELETE FROM scan_queue")
            del_scans = conn.execute("DELETE FROM scan_runs").rowcount
            del_snapshots = conn.execute("DELETE FROM page_snapshots").rowcount
            del_versions = conn.execute("DELETE FROM monitor_versions").rowcount
            del_checks = conn.execute("DELETE FROM monitor_checks").rowcount
            del_pages = conn.execute("DELETE FROM discovered_pages").rowcount
            del_targets = conn.execute("DELETE FROM monitor_targets").rowcount
            if delete_registered_sites:
                del_sites = conn.execute("DELETE FROM registered_sites").rowcount
            else:
                del_sites = 0
                conn.execute(
                    """
                    UPDATE registered_sites
                    SET status = 'registered',
                        discovery_started_at = NULL,
                        discovery_completed_at = NULL,
                        discovery_error = NULL,
                        updated_at = %s
                    """,
                    (now,),
                )

            removed_dirs = self.object_store.delete_prefix("targets", conn=conn)
            return {
                "deleted_sites": int(del_sites or 0),
                "deleted_pages": int(del_pages or 0),
                "deleted_targets": int(del_targets or 0),
                "deleted_snapshots": int(del_snapshots or 0),
                "deleted_versions": int(del_versions or 0),
                "deleted_checks": int(del_checks or 0),
                "deleted_events": int(del_events or 0),
                "deleted_evidence": int(del_evidence or 0),
                "deleted_scans": int(del_scans or 0),
                "deleted_scan_pages": int(del_scan_pages or 0),
                "deleted_artifact_dirs": removed_dirs,
            }

        return self._run_tx(_clear_all)

    def get_site_by_base_url(self, url: str) -> RegisteredSite | None:
        """Fetch an existing registered site matching normalized base_url."""
        self.init_db()
        norm = normalize_http_url(url) or url.strip()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> RegisteredSite | None:
            row = conn.execute(
                "SELECT * FROM registered_sites WHERE base_url = %s LIMIT 1",
                (norm,),
            ).fetchone()
            if row is None:
                return None
            counts = self._get_site_counts(conn, row["site_id"])
            return self._row_to_site(row, counts)

        return self._run_tx(_op)

    def _row_to_scan_run(self, row: Mapping[str, Any]) -> ScanRunRecord:
        keys = row.keys()
        raw_status = row["status"]
        changed_count = int(row["changed_count"] or 0)
        raw_change_count = (
            int(row["change_count"] or 0)
            if "change_count" in keys and row["change_count"] is not None
            else 0
        )
        change_count = raw_change_count if raw_change_count > 0 else changed_count
        baseline_desc = row["baseline_description"] or ""
        raw_scan_status = row["scan_status"] if "scan_status" in keys and row["scan_status"] else None
        if raw_scan_status is None or (raw_status != "running" and raw_scan_status == "running"):
            if raw_status == "failed":
                derived_scan_status: ScanOutcomeStatus = "failed"
            elif changed_count > 0:
                derived_scan_status = "changed"
            elif baseline_desc == "Initial baseline created":
                derived_scan_status = "initial_baseline"
            elif raw_status == "completed":
                derived_scan_status = "no_changes"
            else:
                derived_scan_status = "running"
        else:
            derived_scan_status = raw_scan_status
        is_baseline = (
            bool(row["is_baseline"])
            if "is_baseline" in keys and row["is_baseline"] is not None
            else (derived_scan_status == "initial_baseline")
        )
        return ScanRunRecord(
            scan_id=row["scan_id"],
            scan_number=int(row["scan_number"]),
            site_id=row["site_id"],
            target_id=row["target_id"] if "target_id" in keys else None,
            url=row["url"],
            max_pages=int(row["max_pages"]),
            compare_against=row["compare_against"],
            include_summary=bool(row["include_summary"]),
            include_screenshots=bool(row["include_screenshots"]),
            status=raw_status,
            scan_status=derived_scan_status,
            is_baseline=is_baseline,
            previous_scan_id=row["previous_scan_id"] if "previous_scan_id" in keys else None,
            previous_scan_number=(
                int(row["previous_scan_number"])
                if "previous_scan_number" in keys and row["previous_scan_number"] is not None
                else None
            ),
            baseline_scan_id=row["baseline_scan_id"] if "baseline_scan_id" in keys else None,
            baseline_description=baseline_desc,
            pages_scanned=int(row["pages_scanned"] or 0),
            changed_count=changed_count,
            change_count=change_count,
            unchanged_count=int(row["unchanged_count"] or 0),
            failed_count=int(row["failed_count"] or 0),
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            previous_captured_at=row["previous_captured_at"] if "previous_captured_at" in keys else None,
            current_captured_at=row["current_captured_at"] if "current_captured_at" in keys else None,
            error_details=row["error_details"],
        )

    def _row_to_scan_page_result(self, row: Mapping[str, Any]) -> ScanPageResultRecord:
        keys = row.keys()
        return ScanPageResultRecord(
            result_id=row["result_id"],
            scan_id=row["scan_id"],
            page_id=row["page_id"],
            target_id=row["target_id"],
            url=row["url"],
            title=row["title"] or "",
            result_status=row["result_status"],
            check_id=row["check_id"],
            previous_snapshot_id=row["previous_snapshot_id"],
            current_snapshot_id=row["current_snapshot_id"],
            event_id=row["event_id"],
            previous_version_number=row["previous_version_number"],
            current_version_number=row["current_version_number"],
            content_change_count=int(row["content_change_count"] or 0),
            visual_change_count=int(row["visual_change_count"] or 0),
            change_categories=_parse_json(row["change_categories_json"], []),
            category_flags=_parse_json(row["category_flags_json"], {}),
            summary_lines=_parse_json(row["summary_lines_json"], []),
            change_details=_parse_json(row["change_details_json"], []),
            screenshot_generation_status=row["screenshot_generation_status"] or "not_run",
            severity=row["severity"] if "severity" in keys else None,
            previous_captured_at=row["previous_captured_at"] if "previous_captured_at" in keys else None,
            current_captured_at=row["current_captured_at"] if "current_captured_at" in keys else None,
            comparison_label=(row["comparison_label"] or "") if "comparison_label" in keys else "",
            before_screenshot_url=row["before_screenshot_url"],
            after_screenshot_url=row["after_screenshot_url"],
            diff_screenshot_url=row["diff_screenshot_url"],
            snapshot_screenshot_url=row["snapshot_screenshot_url"],
            error_details=row["error_details"],
            detected_at=row["detected_at"],
        )

    def get_latest_successful_scan(
        self,
        *,
        site_id: str | None = None,
        url: str | None = None,
        before_scan_number: int | None = None,
    ) -> ScanRunRecord | None:
        """Return the most recent completed successful scan for a website/URL."""
        self.init_db()
        clauses = ["status = 'completed'", "pages_scanned > failed_count"]
        params: list[Any] = []
        if site_id and url:
            clauses.append("(site_id = %s OR url = %s)")
            params.extend([site_id, url])
        elif site_id:
            clauses.append("site_id = %s")
            params.append(site_id)
        elif url:
            clauses.append("url = %s")
            params.append(url)
        if before_scan_number is not None:
            clauses.append("scan_number < %s")
            params.append(before_scan_number)

        row = self._run_tx(
            lambda conn: conn.execute(
                f"""
                SELECT * FROM scan_runs
                WHERE {' AND '.join(clauses)}
                ORDER BY scan_number DESC
                LIMIT 1
                """,
                tuple(params),
            ).fetchone()
        )
        return self._row_to_scan_run(row) if row is not None else None

    def site_has_snapshots(
        self,
        *,
        site_id: str | None = None,
        url: str | None = None,
    ) -> bool:
        """Return True if any page snapshots already exist for the given site or URL."""
        self.init_db()
        norm_url = normalize_http_url(url) or url if url else None

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> bool:
            if site_id:
                row = conn.execute(
                    "SELECT 1 FROM page_snapshots WHERE site_id = %s LIMIT 1",
                    (site_id,),
                ).fetchone()
                if row is not None:
                    return True
            if norm_url:
                row = conn.execute(
                    "SELECT 1 FROM page_snapshots WHERE url = %s OR final_url = %s LIMIT 1",
                    (norm_url, norm_url),
                ).fetchone()
                if row is not None:
                    return True
            return False

        return self._run_tx(_op)

    def create_scan_run(
        self,
        *,
        url: str,
        max_pages: int,
        compare_against: ScanCompareMode = "previous_scan",
        include_summary: bool = True,
        include_screenshots: bool = True,
        site_id: str | None = None,
        target_id: str | None = None,
        is_baseline: bool = False,
        previous_scan_id: str | None = None,
        previous_scan_number: int | None = None,
        baseline_scan_id: str | None = None,
        baseline_description: str = "",
    ) -> ScanRunRecord:
        """Create a new scan run entry with sequential scan_number."""
        self.init_db()
        scan_id = str(uuid.uuid4())
        started_at = utc_now_iso()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> None:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('scan_runs_seq'))")
            max_row = conn.execute("SELECT COALESCE(MAX(scan_number), 0) AS m FROM scan_runs").fetchone()
            scan_number = int(max_row["m"] or 0) + 1
            conn.execute(
                """
                INSERT INTO scan_runs (
                    scan_id, scan_number, site_id, target_id, url, max_pages, compare_against,
                    include_summary, include_screenshots, status, scan_status, is_baseline,
                    previous_scan_id, previous_scan_number, baseline_scan_id,
                    baseline_description, pages_scanned, changed_count, change_count,
                    unchanged_count, failed_count, started_at, completed_at, error_details
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'running', 'running', %s, %s, %s, %s, %s, 0, 0, 0, 0, 0, %s, NULL, NULL)
                """,
                (
                    scan_id,
                    scan_number,
                    site_id,
                    target_id,
                    url,
                    max_pages,
                    compare_against,
                    int(include_summary),
                    int(include_screenshots),
                    int(is_baseline),
                    previous_scan_id,
                    previous_scan_number,
                    baseline_scan_id,
                    baseline_description,
                    started_at,
                ),
            )

        self._run_tx(_op)
        created = self.get_scan_run(scan_id)
        assert created is not None
        return created

    def update_scan_run(
        self,
        scan_id: str,
        *,
        site_id: str | None = None,
        target_id: str | None = None,
        status: ScanRunStatus | None = None,
        scan_status: ScanOutcomeStatus | None = None,
        is_baseline: bool | None = None,
        previous_scan_id: str | None = None,
        previous_scan_number: int | None = None,
        baseline_scan_id: str | None = None,
        baseline_description: str | None = None,
        pages_scanned: int | None = None,
        changed_count: int | None = None,
        change_count: int | None = None,
        unchanged_count: int | None = None,
        failed_count: int | None = None,
        completed_at: str | None = None,
        previous_captured_at: str | None = None,
        current_captured_at: str | None = None,
        error_details: str | None = None,
    ) -> ScanRunRecord | None:
        """Update scan run progress, counts, or terminal state."""
        self.init_db()
        updates: list[str] = []
        params: list[Any] = []
        for col, val in (
            ("site_id", site_id),
            ("target_id", target_id),
            ("status", status),
            ("scan_status", scan_status),
            ("is_baseline", int(is_baseline) if is_baseline is not None else None),
            ("previous_scan_id", previous_scan_id),
            ("previous_scan_number", previous_scan_number),
            ("baseline_scan_id", baseline_scan_id),
            ("baseline_description", baseline_description),
            ("pages_scanned", pages_scanned),
            ("changed_count", changed_count),
            ("change_count", change_count),
            ("unchanged_count", unchanged_count),
            ("failed_count", failed_count),
            ("completed_at", completed_at),
            ("previous_captured_at", previous_captured_at),
            ("current_captured_at", current_captured_at),
            ("error_details", error_details),
        ):
            if val is not None:
                updates.append(f"{col} = %s")
                params.append(val)
        if not updates:
            return self.get_scan_run(scan_id)
        params.append(scan_id)
        self._run_tx(
            lambda conn: conn.execute(
                f"UPDATE scan_runs SET {', '.join(updates)} WHERE scan_id = %s",
                tuple(params),
            )
        )
        return self.get_scan_run(scan_id)

    def upsert_scan_page_result(self, item: ScanPageResultRecord) -> ScanPageResultRecord:
        """Persist or update one per-page result inside a scan run."""
        self.init_db()
        self._run_tx(
            lambda conn: conn.execute(
                """
                INSERT INTO scan_page_results (
                    result_id, scan_id, page_id, target_id, url, title, result_status,
                    check_id, previous_snapshot_id, current_snapshot_id, event_id,
                    previous_version_number, current_version_number,
                    content_change_count, visual_change_count,
                    change_categories_json, category_flags_json,
                    summary_lines_json, change_details_json,
                    screenshot_generation_status, severity,
                    previous_captured_at, current_captured_at, comparison_label,
                    before_screenshot_url,
                    after_screenshot_url, diff_screenshot_url, snapshot_screenshot_url,
                    error_details, detected_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(result_id) DO UPDATE SET
                    result_status = excluded.result_status,
                    check_id = excluded.check_id,
                    previous_snapshot_id = excluded.previous_snapshot_id,
                    current_snapshot_id = excluded.current_snapshot_id,
                    event_id = excluded.event_id,
                    previous_version_number = excluded.previous_version_number,
                    current_version_number = excluded.current_version_number,
                    content_change_count = excluded.content_change_count,
                    visual_change_count = excluded.visual_change_count,
                    change_categories_json = excluded.change_categories_json,
                    category_flags_json = excluded.category_flags_json,
                    summary_lines_json = excluded.summary_lines_json,
                    change_details_json = excluded.change_details_json,
                    screenshot_generation_status = excluded.screenshot_generation_status,
                    severity = excluded.severity,
                    previous_captured_at = excluded.previous_captured_at,
                    current_captured_at = excluded.current_captured_at,
                    comparison_label = excluded.comparison_label,
                    before_screenshot_url = excluded.before_screenshot_url,
                    after_screenshot_url = excluded.after_screenshot_url,
                    diff_screenshot_url = excluded.diff_screenshot_url,
                    snapshot_screenshot_url = excluded.snapshot_screenshot_url,
                    error_details = excluded.error_details,
                    detected_at = excluded.detected_at
                """,
                (
                    item.result_id,
                    item.scan_id,
                    item.page_id,
                    item.target_id,
                    item.url,
                    item.title,
                    item.result_status,
                    item.check_id,
                    item.previous_snapshot_id,
                    item.current_snapshot_id,
                    item.event_id,
                    item.previous_version_number,
                    item.current_version_number,
                    item.content_change_count,
                    item.visual_change_count,
                    json.dumps(item.change_categories, ensure_ascii=False),
                    json.dumps(item.category_flags, ensure_ascii=False),
                    json.dumps(item.summary_lines, ensure_ascii=False),
                    json.dumps(item.change_details, ensure_ascii=False),
                    item.screenshot_generation_status,
                    item.severity,
                    item.previous_captured_at,
                    item.current_captured_at,
                    item.comparison_label,
                    item.before_screenshot_url,
                    item.after_screenshot_url,
                    item.diff_screenshot_url,
                    item.snapshot_screenshot_url,
                    item.error_details,
                    item.detected_at,
                ),
            )
        )
        return item

    def list_scan_runs(
        self,
        *,
        site_id: str | None = None,
        limit: int = 50,
    ) -> list[ScanRunRecord]:
        """List scan runs ordered newest first, optionally filtered by website."""
        self.init_db()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> list[dict[str, Any]]:
            if site_id is not None:
                return conn.execute(
                    "SELECT * FROM scan_runs WHERE site_id = %s ORDER BY scan_number DESC LIMIT %s",
                    (site_id, limit),
                ).fetchall()
            return conn.execute(
                "SELECT * FROM scan_runs ORDER BY scan_number DESC LIMIT %s",
                (limit,),
            ).fetchall()

        rows = self._run_tx(_op)
        return [self._row_to_scan_run(r) for r in rows]

    def get_scan_run(self, scan_id: str) -> ScanRunRecord | None:
        """Fetch a single scan run record by ID."""
        self.init_db()
        row = self._run_tx(
            lambda conn: conn.execute(
                "SELECT * FROM scan_runs WHERE scan_id = %s LIMIT 1",
                (scan_id,),
            ).fetchone()
        )
        return self._row_to_scan_run(row) if row is not None else None

    def list_scan_page_results(self, scan_id: str) -> list[ScanPageResultRecord]:
        """List per-page scan results for a scan run, changed pages first and newest detections first."""
        self.init_db()
        rows = self._run_tx(
            lambda conn: conn.execute(
                """
                SELECT * FROM scan_page_results
                WHERE scan_id = %s
                ORDER BY
                    CASE result_status
                        WHEN 'changed' THEN 0
                        WHEN 'failed' THEN 1
                        WHEN 'baseline' THEN 2
                        ELSE 3
                    END ASC,
                    COALESCE(detected_at, '') DESC,
                    title ASC
                """,
                (scan_id,),
            ).fetchall()
        )
        return [self._row_to_scan_page_result(r) for r in rows]

    def delete_scan_run(self, scan_id: str) -> bool:
        """Remove a scan entry from Scan History without deleting snapshots or site data."""
        self.init_db()
        cur = self._run_tx(
            lambda conn: conn.execute("DELETE FROM scan_runs WHERE scan_id = %s", (scan_id,))
        )
        return (cur.rowcount or 0) > 0

    def _row_to_scan_queue_job(self, row: Mapping[str, Any]) -> ScanQueueJobRecord:
        return ScanQueueJobRecord(
            job_id=row["job_id"],
            scan_id=row["scan_id"],
            site_id=row["site_id"],
            page_id=row["page_id"],
            target_id=row["target_id"],
            url=row["url"],
            job_type=row["job_type"],
            status=row["status"],
            priority=row["priority"],
            attempt_count=int(row["attempt_count"] or 0),
            max_retries=int(row["max_retries"] or 0),
            next_retry_at=row["next_retry_at"],
            error_details=row["error_details"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            updated_at=row["updated_at"],
        )

    def enqueue_scan_job(
        self,
        *,
        target_id: str,
        url: str,
        site_id: str | None = None,
        page_id: str | None = None,
        scan_id: str | None = None,
        job_type: Literal["scan", "scheduled_check", "manual_check"] = "scan",
        priority: PagePriority = "medium",
        max_retries: int = 2,
    ) -> tuple[ScanQueueJobRecord, bool]:
        """Enqueue a page monitoring job if no active pending/running job already exists for it."""
        self.init_db()
        now = utc_now_iso()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> tuple[ScanQueueJobRecord, bool]:
            if scan_id is not None:
                existing = conn.execute(
                    """
                    SELECT * FROM scan_queue
                    WHERE target_id = %s AND scan_id = %s AND status IN ('pending', 'running')
                    LIMIT 1
                    """,
                    (target_id, scan_id),
                ).fetchone()
            else:
                existing = conn.execute(
                    """
                    SELECT * FROM scan_queue
                    WHERE target_id = %s AND scan_id IS NULL AND status IN ('pending', 'running')
                    LIMIT 1
                    """,
                    (target_id,),
                ).fetchone()
            if existing is not None:
                return self._row_to_scan_queue_job(existing), False

            job_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO scan_queue (
                    job_id, scan_id, site_id, page_id, target_id, url,
                    job_type, status, priority, attempt_count, max_retries,
                    next_retry_at, error_details, created_at, started_at, completed_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending', %s, 0, %s, NULL, NULL, %s, NULL, NULL, %s)
                """,
                (
                    job_id,
                    scan_id,
                    site_id,
                    page_id,
                    target_id,
                    url,
                    job_type,
                    priority,
                    max(0, max_retries),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM scan_queue WHERE job_id = %s",
                (job_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_scan_queue_job(row), True

        return self._run_tx(_op)

    def claim_scan_job(self, job_id: str) -> ScanQueueJobRecord | None:
        """Atomically transition a pending scan queue job to running and increment attempt_count."""
        self.init_db()
        now = utc_now_iso()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> dict[str, Any] | None:
            cur = conn.execute(
                """
                UPDATE scan_queue
                SET status = 'running',
                    attempt_count = attempt_count + 1,
                    started_at = COALESCE(started_at, %s),
                    updated_at = %s
                WHERE job_id = %s AND status = 'pending'
                """,
                (now, now, job_id),
            )
            if (cur.rowcount or 0) == 0:
                return None
            return conn.execute(
                "SELECT * FROM scan_queue WHERE job_id = %s",
                (job_id,),
            ).fetchone()

        row = self._run_tx(_op)
        return self._row_to_scan_queue_job(row) if row is not None else None

    def claim_next_due_queue_jobs(
        self,
        *,
        limit: int = 2,
        now_iso: str | None = None,
        scan_id: str | None = None,
        excluded_site_ids: set[str] | list[str] | None = None,
    ) -> list[ScanQueueJobRecord]:
        """Atomically claim up to `limit` pending due queue jobs ordered by priority and age."""
        self.init_db()
        cutoff = now_iso or utc_now_iso()
        excluded_list = [sid for sid in (excluded_site_ids or []) if sid]

        def _claim() -> list[ScanQueueJobRecord]:
            claimed: list[ScanQueueJobRecord] = []
            with self._connect() as conn:
                clauses = ["status = 'pending'", "(next_retry_at IS NULL OR next_retry_at <= %s)"]
                params: list[Any] = [cutoff]
                if scan_id is not None:
                    clauses.append("scan_id = %s")
                    params.append(scan_id)
                else:
                    # Scheduled polling must not steal active scan-orchestration jobs.
                    clauses.append("job_type <> 'scan'")
                if excluded_list:
                    clauses.append("(site_id IS NULL OR NOT (site_id = ANY(%s)))")
                    params.append(excluded_list)
                rows = conn.execute(
                    f"""
                    SELECT job_id FROM scan_queue
                    WHERE {' AND '.join(clauses)}
                    ORDER BY
                        CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END ASC,
                        created_at ASC
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                    """,
                    tuple([*params, max(1, limit)]),
                ).fetchall()
                for r in rows:
                    cur = conn.execute(
                        """
                        UPDATE scan_queue
                        SET status = 'running',
                            attempt_count = attempt_count + 1,
                            started_at = COALESCE(started_at, %s),
                            updated_at = %s
                        WHERE job_id = %s AND status = 'pending'
                        """,
                        (cutoff, cutoff, r["job_id"]),
                    )
                    if (cur.rowcount or 0) > 0:
                        job_row = conn.execute(
                            "SELECT * FROM scan_queue WHERE job_id = %s",
                            (r["job_id"],),
                        ).fetchone()
                        if job_row is not None:
                            claimed.append(self._row_to_scan_queue_job(job_row))
            return claimed

        return run_with_db_retry(_claim)

    def complete_scan_job(self, job_id: str) -> ScanQueueJobRecord | None:
        """Mark a running scan queue job completed."""
        self.init_db()
        now = utc_now_iso()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> dict[str, Any] | None:
            conn.execute(
                """
                UPDATE scan_queue
                SET status = 'completed',
                    completed_at = %s,
                    next_retry_at = NULL,
                    error_details = NULL,
                    updated_at = %s
                WHERE job_id = %s
                """,
                (now, now, job_id),
            )
            return conn.execute(
                "SELECT * FROM scan_queue WHERE job_id = %s",
                (job_id,),
            ).fetchone()

        row = self._run_tx(_op)
        return self._row_to_scan_queue_job(row) if row is not None else None

    def fail_or_retry_scan_job(
        self,
        job_id: str,
        error_details: str,
        *,
        retryable: bool = True,
        retry_delay_seconds: float = 2.0,
        consume_retry: bool = True,
    ) -> ScanQueueJobRecord | None:
        """Schedule a retry if attempts remain and error is transient, otherwise mark job failed."""
        self.init_db()
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> dict[str, Any] | None:
            row = conn.execute(
                "SELECT * FROM scan_queue WHERE job_id = %s",
                (job_id,),
            ).fetchone()
            if row is None:
                return None
            attempts = int(row["attempt_count"] or 0)
            max_retries = int(row["max_retries"] or 0)
            if retryable and not consume_retry:
                next_retry = (
                    now_dt + timedelta(seconds=max(0.05, retry_delay_seconds))
                ).isoformat()
                conn.execute(
                    """
                    UPDATE scan_queue
                    SET status = 'pending',
                        attempt_count = GREATEST(0, attempt_count - 1),
                        next_retry_at = %s,
                        error_details = %s,
                        updated_at = %s
                    WHERE job_id = %s
                    """,
                    (next_retry, error_details, now, job_id),
                )
            elif retryable and attempts <= max_retries:
                next_retry = (
                    now_dt + timedelta(seconds=max(0.05, retry_delay_seconds))
                ).isoformat()
                conn.execute(
                    """
                    UPDATE scan_queue
                    SET status = 'pending',
                        next_retry_at = %s,
                        error_details = %s,
                        updated_at = %s
                    WHERE job_id = %s
                    """,
                    (next_retry, error_details, now, job_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE scan_queue
                    SET status = 'failed',
                        completed_at = %s,
                        next_retry_at = NULL,
                        error_details = %s,
                        updated_at = %s
                    WHERE job_id = %s
                    """,
                    (now, error_details, now, job_id),
                )
            return conn.execute(
                "SELECT * FROM scan_queue WHERE job_id = %s",
                (job_id,),
            ).fetchone()

        updated = self._run_tx(_op)
        return self._row_to_scan_queue_job(updated) if updated is not None else None

    def recover_stale_running_jobs(self) -> dict[str, int]:
        """Recover or mark stale running queue jobs, scans, and checks after unexpected app restart."""
        self.init_db()
        now = utc_now_iso()
        recovered_requeued = 0
        recovered_failed = 0

        def _recover_jobs() -> tuple[int, int]:
            requeued = 0
            failed = 0
            with self._connect() as conn:
                stale_jobs = conn.execute(
                    """
                    SELECT job_id, job_type, attempt_count, max_retries
                    FROM scan_queue
                    WHERE status = 'running'
                    FOR UPDATE SKIP LOCKED
                    """
                ).fetchall()
                for j in stale_jobs:
                    attempts = int(j["attempt_count"] or 0)
                    max_retries = int(j["max_retries"] or 0)
                    if j["job_type"] == "scan":
                        conn.execute(
                            """
                            UPDATE scan_queue
                            SET status = 'failed',
                                completed_at = %s,
                                error_details = 'Scan interrupted by application restart.',
                                updated_at = %s
                            WHERE job_id = %s
                            """,
                            (now, now, j["job_id"]),
                        )
                        failed += 1
                    elif attempts <= max_retries:
                        conn.execute(
                            """
                            UPDATE scan_queue
                            SET status = 'pending',
                                next_retry_at = %s,
                                error_details = 'Recovered after application restart; queued for retry.',
                                updated_at = %s
                            WHERE job_id = %s
                            """,
                            (now, now, j["job_id"]),
                        )
                        requeued += 1
                    else:
                        conn.execute(
                            """
                            UPDATE scan_queue
                            SET status = 'failed',
                                completed_at = %s,
                                error_details = 'Aborted due to unexpected application restart.',
                                updated_at = %s
                            WHERE job_id = %s
                            """,
                            (now, now, j["job_id"]),
                        )
                        failed += 1
            return requeued, failed

        def _recover_scans() -> int:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE scan_runs
                    SET status = 'failed',
                        scan_status = 'failed',
                        completed_at = %s,
                        error_details = COALESCE(error_details, 'Scan interrupted by application restart.')
                    WHERE scan_id IN (
                        SELECT scan_id FROM scan_runs WHERE status = 'running' FOR UPDATE SKIP LOCKED
                    )
                    """,
                    (now,),
                )
                return int(cur.rowcount or 0)

        def _recover_checks() -> int:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE monitor_checks
                    SET status = 'failed',
                        execution_status = 'FAILED',
                        completed_at = %s,
                        error_details = COALESCE(error_details, 'Check interrupted by application restart.')
                    WHERE check_id IN (
                        SELECT check_id FROM monitor_checks
                        WHERE status IN ('pending', 'capturing', 'comparing')
                        FOR UPDATE SKIP LOCKED
                    )
                    """,
                    (now,),
                )
                return int(cur.rowcount or 0)

        def _recover_sites() -> int:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE registered_sites
                    SET status = 'failed',
                        discovery_completed_at = %s,
                        discovery_error = COALESCE(discovery_error, 'Discovery interrupted by application restart.'),
                        updated_at = %s
                    WHERE site_id IN (
                        SELECT site_id FROM registered_sites WHERE status = 'discovering' FOR UPDATE SKIP LOCKED
                    )
                    """,
                    (now, now),
                )
                return int(cur.rowcount or 0)

        recovered_requeued, recovered_failed = run_with_db_retry(_recover_jobs)
        stale_scans = run_with_db_retry(_recover_scans)
        stale_checks = run_with_db_retry(_recover_checks)
        stale_sites = run_with_db_retry(_recover_sites)

        return {
            "requeued_jobs": recovered_requeued,
            "failed_jobs": recovered_failed,
            "failed_scans": stale_scans,
            "failed_checks": stale_checks,
            "failed_sites": stale_sites,
        }

    def list_scan_queue(
        self,
        *,
        site_id: str | None = None,
        scan_id: str | None = None,
        status: QueueJobStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> ScanQueueSummaryResponse:
        """Return queue counts and recent queue jobs, optionally filtered by site or scan."""
        self.init_db()
        clauses: list[str] = []
        params: list[Any] = []
        if site_id is not None:
            clauses.append("site_id = %s")
            params.append(site_id)
        if scan_id is not None:
            clauses.append("scan_id = %s")
            params.append(scan_id)
        where_all = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        list_clauses = list(clauses)
        list_params = list(params)
        if status is not None:
            list_clauses.append("status = %s")
            list_params.append(status)
        where_list = f"WHERE {' AND '.join(list_clauses)}" if list_clauses else ""

        def _op(conn: psycopg.Connection[dict[str, Any]]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
            counts_row = conn.execute(
                f"""
                SELECT
                    SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending,
                    SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END) AS running,
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                    SUM(CASE WHEN status = 'pending' AND attempt_count > 0 THEN 1 ELSE 0 END) AS retrying
                FROM scan_queue
                {where_all}
                """,
                tuple(params),
            ).fetchone()
            if limit <= 0:
                return counts_row, []
            rows = conn.execute(
                f"""
                SELECT * FROM scan_queue
                {where_list}
                ORDER BY
                    CASE status WHEN 'running' THEN 0 WHEN 'pending' THEN 1 WHEN 'failed' THEN 2 ELSE 3 END ASC,
                    CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END ASC,
                    created_at DESC
                LIMIT %s OFFSET %s
                """,
                tuple([*list_params, limit, max(0, offset)]),
            ).fetchall()
            return counts_row, rows

        counts_row, rows = self._run_tx(_op)

        return ScanQueueSummaryResponse(
            pending=int(counts_row["pending"] or 0) if counts_row else 0,
            running=int(counts_row["running"] or 0) if counts_row else 0,
            completed=int(counts_row["completed"] or 0) if counts_row else 0,
            failed=int(counts_row["failed"] or 0) if counts_row else 0,
            retrying=int(counts_row["retrying"] or 0) if counts_row else 0,
            jobs=[self._row_to_scan_queue_job(r) for r in rows],
        )
