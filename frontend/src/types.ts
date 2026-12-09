export type ExecutionStatus = "pending" | "running" | "completed" | "failed";
export type JourneyType = "auto" | "uswitch" | "three_uk" | "custom";

export interface CaptureOptionsPayload {
  enable_long_scroll: boolean;
  enable_load_more: boolean;
  enable_pagination: boolean;
  max_scroll_steps: number;
  max_load_more_clicks: number;
  max_pagination_pages: number;
  crawl_site: boolean;
  max_crawl_pages: number;
}

export interface JourneyStepSpec {
  action:
  | "navigate"
  | "click"
  | "open_menu"
  | "select_dropdown"
  | "expand_see_more"
  | "read_variants"
  | "select_storage"
  | "select_colour"
  | "select_plan"
  | "select_addon"
  | "select_insurance"
  | "add_to_basket"
  | "verify_state"
  | "wait";
  label: string;
  selector?: string;
  value?: string;
  verify_selector?: string;
  verify_text?: string;
  optional?: boolean;
  capture_screenshot?: boolean;
}

export interface JourneyStepResult {
  step_index: number;
  step_name: string;
  action: string;
  status: "completed" | "skipped" | "failed";
  message: string | null;
  url: string | null;
  verified: boolean;
  verification_detail: string | null;
  screenshot_path: string | null;
  screenshot_url: string | null;
  discovered: Record<string, unknown>;
  selected: Record<string, unknown>;
  duration_ms: number;
}

export interface JourneyRequestPayload {
  website_url?: string;
  journey_type: JourneyType;
  brand?: string;
  device_model?: string;
  custom_device?: string;
  storage?: string;
  colour?: string;
  plan_preference?: string;
  contract_term?: string;
  upfront_payment?: string;
  include_addons?: boolean;
  include_insurance?: boolean;
  add_to_basket?: boolean;
  steps?: JourneyStepSpec[];
}

export interface JourneyPreset {
  id: string;
  name: string;
  default_url: string;
  description: string;
  brands: string[];
  devices_by_brand: Record<string, string[]>;
  supports_basket: boolean;
}

export interface JourneyPresetsResponse {
  presets: JourneyPreset[];
}

export interface ExecutionRecord {
  execution_id: string;
  domain: string | null;
  website_url: string;
  page_title: string | null;
  final_url: string | null;
  execution_timestamp: string;
  duration_seconds: number | null;
  execution_type?: "capture" | "journey";
  journey_name?: string | null;
  viewport_dimensions: number[] | null;
  full_page_dimensions: number[] | null;
  viewport_screenshot_path: string | null;
  full_page_screenshot_path: string | null;
  scroll_screenshot_paths: string[];
  page_screenshot_paths?: string[];
  journey_screenshot_paths?: string[];
  journey_steps?: JourneyStepResult[];
  selected_options?: Record<string, unknown>;
  discovered_options?: Record<string, string[]>;
  pricing_summary?: Record<string, unknown>;
  pages_captured?: number;
  load_more_clicks?: number;
  metadata_path: string | null;
  status: ExecutionStatus;
  error_details: string | null;
}

export interface JourneyResponse {
  execution: ExecutionRecord;
  journey_type: string;
  steps: JourneyStepResult[];
  selected_options: Record<string, unknown>;
  discovered_options: Record<string, string[]>;
  pricing_summary: Record<string, unknown>;
}

export interface ScreenshotItem {
  filename: string;
  kind: "viewport" | "full_page" | "scroll" | "page" | "journey";
  relative_path: string;
  url: string;
  download_url: string;
  width: number | null;
  height: number | null;
  size_bytes: number;
}

export interface ExecutionScreenshotsResponse {
  execution_id: string;
  domain: string | null;
  screenshots: ScreenshotItem[];
}

export interface WebsiteSummary {
  domain: string;
  total_captures: number;
  completed_captures: number;
  failed_captures: number;
  latest_timestamp: string;
  latest_status: string;
  executions: ExecutionRecord[];
}

export interface WebsitesResponse {
  total_websites: number;
  total_captures: number;
  websites: WebsiteSummary[];
}

export interface HealthResponse {
  status: string;
  database_connected: boolean;
  database_path: string;
  storage_dir: string;
}

export interface ClearExecutionsResponse {
  status: string;
  deleted_records: number;
  skipped_active?: number;
  message?: string;
}

export interface DeleteExecutionResponse {
  status: string;
  execution_id: string;
}

export interface SavedSite {
  id: string;
  name: string;
  url: string;
  created_at: string;
}

export type MonitorIntervalPreset = "15m" | "1h" | "1d" | "custom";
export type PagePriority = "high" | "medium" | "low";

export type MonitorCheckStatus =
  | "pending"
  | "capturing"
  | "comparing"
  | "baseline_saved"
  | "unchanged"
  | "changed"
  | "failed"
  | "blocked";

export type ExecutionLifecycleStatus =
  | "PENDING"
  | "CAPTURING"
  | "COMPARING"
  | "UNCHANGED"
  | "CHANGED"
  | "FAILED";

export type Tier1Decision =
  | "baseline"
  | "no_change"
  | "dom_only"
  | "visual_only"
  | "both";

export interface MonitorTargetConfigPayload {
  url: string;
  target_id?: string;
  name?: string;
  interval_preset: MonitorIntervalPreset;
  custom_interval_seconds?: number;
  viewport_width?: number;
  viewport_height?: number;
  timeout_ms?: number;
  wait_after_load_ms?: number;
  disable_animations?: boolean;
  scroll_to_load?: boolean;
  confirm_noise?: boolean;
  noise_confirm_delay_ms?: number;
  allow_private_urls?: boolean | null;
  enabled?: boolean;
}

export interface MonitorTarget {
  target_id: string;
  url: string;
  domain: string;
  name: string;
  interval_preset: MonitorIntervalPreset;
  interval_seconds: number;
  viewport_width: number;
  viewport_height: number;
  timeout_ms: number;
  wait_after_load_ms: number;
  disable_animations: boolean;
  scroll_to_load: boolean;
  confirm_noise: boolean;
  noise_confirm_delay_ms: number;
  allow_private_urls: boolean | null;
  enabled: boolean;
  latest_version: number;
  last_checked_at: string | null;
  next_run_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface MonitorTargetListResponse {
  total: number;
  targets: MonitorTarget[];
}

export interface FingerprintSet {
  dom_content_hash: string;
  dom_structure_hash: string;
  screenshot_phash: string;
}

export interface ChangedRegion {
  x: number;
  y: number;
  width: number;
  height: number;
  area: number;
  change_ratio: number;
  region_type: "image" | "canvas" | "visual" | "dom_mapped";
  ocr_text: string | null;
  ocr_status: string | null;
  confirmed: boolean;
}

export interface SemanticChange {
  change_type: string;
  severity: "high" | "medium" | "low";
  summary: string;
  element_key: string | null;
  old_value: string | null;
  new_value: string | null;
  selector_hint: string | null;
  parent_context: string | null;
  coordinates: number[] | null;
}

export interface MonitorVersionRecord {
  version_id: string;
  target_id: string;
  version_number: number;
  url: string;
  final_url: string;
  page_title: string;
  captured_at: string;
  fingerprints: FingerprintSet;
  dom_snapshot_path: string;
  screenshot_path: string;
  screenshot_width: number;
  screenshot_height: number;
  change_classifications: string[];
  changed_regions: ChangedRegion[];
  change_summary: Record<string, unknown>;
  status: string;
  is_baseline: boolean;
}

export interface MonitorCheckRecord {
  check_id: string;
  target_id: string;
  checked_at: string;
  started_at?: string | null;
  completed_at?: string | null;
  duration_seconds: number;
  status: MonitorCheckStatus;
  execution_status?: ExecutionLifecycleStatus;
  capture_status?: string;
  comparison_status?: string;
  screenshot_generation_status?: string;
  baseline_version_number: number | null;
  new_version_number: number | null;
  baseline_snapshot_id?: string | null;
  new_snapshot_id?: string | null;
  url: string;
  final_url: string | null;
  page_title: string | null;
  fingerprints: FingerprintSet | null;
  tier1_decision: Tier1Decision | null;
  ssim_score: number | null;
  visual_diff_ratio: number | null;
  change_categories?: string[];
  change_classifications: string[];
  changed_regions: ChangedRegion[];
  semantic_changes: SemanticChange[];
  ocr_findings: Record<string, unknown>[];
  noise_filtered_count: number;
  error_details: string | null;
}

export interface MonitorChecksResponse {
  target_id: string;
  total: number;
  checks: MonitorCheckRecord[];
}

export interface MonitorVersionsResponse {
  target_id: string;
  total: number;
  versions: MonitorVersionRecord[];
}

export interface MonitorVersionDetailResponse {
  version: MonitorVersionRecord;
  change_classifications: string[];
  changed_regions: ChangedRegion[];
  semantic_changes: SemanticChange[];
  change_summary: Record<string, unknown>;
}

export interface MonitorDeleteResponse {
  status: string;
  target_id: string;
}

export type SiteStatus = "registered" | "discovering" | "completed" | "failed";
export type PageDiscoveryStatus = "discovered" | "failed";
export type MonitoringScope = "same_domain" | "subdomains" | "include_subdomains" | "path_prefix";
export type PageCategory =
  | "Homepage"
  | "Category Page"
  | "Product Page"
  | "Search Page"
  | "Content Page"
  | "Blog Page"
  | "Landing Page"
  | "Other / Unknown";
export type DiscoverySource =
  | "seed"
  | "sitemap"
  | "robots_sitemap"
  | "internal_link"
  | "dynamic_js"
  | "pagination"
  | "api_discovery";
export type PageMonitoringStatus =
  | "discovered"
  | "pending"
  | "monitored"
  | "failed"
  | "disabled";
export type QueueJobStatus = "pending" | "running" | "completed" | "failed";
export type ScanOutcomeStatus = "initial_baseline" | "changed" | "no_changes" | "failed";

export interface QueryParamRules {
  mode?: "default" | "keep_all" | "strip_all" | "allowlist" | "denylist";
  params?: string[];
}

export interface SiteRegisterPayload {
  url: string;
  name?: string;
  max_pages?: number;
  monitor_interval_seconds?: number;
  sitemap_url?: string | null;
  crawl_depth?: number;
  monitoring_scope?: MonitoringScope;
  query_param_rules?: QueryParamRules;
  discover_api_endpoints?: boolean;
}

export interface SiteConfigUpdatePayload {
  name?: string;
  max_pages?: number;
  monitor_interval_seconds?: number;
  sitemap_url?: string | null;
  crawl_depth?: number;
  monitoring_scope?: MonitoringScope;
  query_param_rules?: QueryParamRules;
  discover_api_endpoints?: boolean;
}

export interface RegisteredSite {
  site_id: string;
  name: string;
  base_url: string;
  domain: string;
  status: SiteStatus;
  max_pages: number;
  monitor_interval_seconds: number;
  allow_private_urls: boolean | null;
  sitemap_url?: string | null;
  crawl_depth: number;
  monitoring_scope: MonitoringScope;
  query_param_rules?: QueryParamRules;
  discover_api_endpoints: boolean;
  api_endpoints?: Array<{
    url: string;
    method?: string;
    status?: number;
    content_type?: string;
    discovered_on?: string;
  }>;
  pages_discovered: number;
  pages_failed: number;
  pages_monitored: number;
  discovery_started_at: string | null;
  discovery_completed_at: string | null;
  discovery_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface SiteListResponse {
  total: number;
  sites: RegisteredSite[];
}

export interface SiteDiscoveryPayload {
  max_pages?: number;
  monitor_interval_seconds?: number;
  register_for_monitoring?: boolean;
  background?: boolean;
}

export interface SiteDiscoveryStatus {
  site_id: string;
  status: SiteStatus;
  pages_discovered: number;
  pages_failed: number;
  pages_monitored: number;
  max_pages: number;
  monitor_interval_seconds: number;
  discovery_started_at: string | null;
  discovery_completed_at: string | null;
  error_details: string | null;
}

export interface DiscoveredPageRecord {
  page_id: string;
  site_id: string;
  url: string;
  original_url?: string | null;
  canonical_url?: string | null;
  title: string;
  crawl_depth: number;
  page_category?: PageCategory;
  discovery_source?: DiscoverySource;
  monitoring_status?: PageMonitoringStatus;
  priority?: PagePriority;
  discovery_status: PageDiscoveryStatus;
  http_status: number | null;
  error_details: string | null;
  monitor_target_id: string | null;
  last_successful_scan_at?: string | null;
  last_scan_error?: string | null;
  discovered_at: string;
  updated_at: string;
}

export interface DiscoveredPagesResponse {
  site_id: string;
  total: number;
  pages: DiscoveredPageRecord[];
}

export interface PageOverviewRecord {
  page_id: string;
  site_id: string;
  site_name: string;
  site_base_url: string;
  url: string;
  original_url?: string | null;
  canonical_url?: string | null;
  title: string;
  crawl_depth: number;
  page_category?: PageCategory;
  discovery_source?: DiscoverySource;
  monitoring_status?: PageMonitoringStatus;
  priority?: PagePriority;
  discovery_status: PageDiscoveryStatus;
  http_status: number | null;
  error_details: string | null;
  monitor_target_id: string | null;
  monitoring_enabled: boolean;
  interval_seconds: number | null;
  last_checked_at: string | null;
  last_successful_scan_at?: string | null;
  last_scan_error?: string | null;
  next_run_at: string | null;
  last_check_status: MonitorCheckStatus | null;
  last_execution_status?: ExecutionLifecycleStatus | null;
  last_screenshot_generation_status?: string | null;
  last_check_error: string | null;
  latest_page_hash: string | null;
  snapshot_count: number;
  event_count: number;
  last_event_at: string | null;
  discovered_at: string;
}

export interface PagesOverviewResponse {
  total: number;
  limit: number;
  offset: number;
  pages: PageOverviewRecord[];
}

export interface PageSnapshotSummary {
  snapshot_id: string;
  site_id: string | null;
  page_id: string;
  target_id: string;
  version_number: number;
  url: string;
  final_url: string;
  page_title: string;
  captured_at: string;
  viewport: Record<string, number>;
  page_hash: string;
  dom_content_hash: string;
  dom_structure_hash: string;
  resources_hash?: string;
  visual_hash?: string;
  api_hash?: string;
  component_count: number;
  entity_counts: Record<string, number>;
  layout_count: number;
  is_baseline: boolean;
  is_active_baseline?: boolean;
}

export interface ExtractedComponent {
  component_id: string;
  component_type: string;
  label: string;
  tag: string;
  selector_hint: string;
  order_index: number;
  parent_component_id: string | null;
  entity_count: number;
  section_hash?: string;
}

export interface LayoutElementMetadata {
  selector: string;
  stable_id: string | null;
  element_type: string;
  x: number;
  y: number;
  width: number;
  height: number;
  visible: boolean;
  parent_component: string;
}

export interface ElementHashEntry {
  element_id: string;
  component_id: string;
  element_type: string;
  hash: string;
}

export interface PageSnapshotRecord extends PageSnapshotSummary {
  section_hashes: Record<string, string>;
  element_hashes: ElementHashEntry[];
  components: ExtractedComponent[];
  entities: Record<string, Record<string, unknown>[]>;
  layout: LayoutElementMetadata[];
}

export interface PageSnapshotsHistoryResponse {
  page_id: string;
  total: number;
  snapshots: PageSnapshotSummary[];
}

export interface PageComponentsResponse {
  page_id: string;
  snapshot_id: string;
  version_number: number;
  page_hash: string;
  components: ExtractedComponent[];
  entities: Record<string, Record<string, unknown>[]>;
  layout: LayoutElementMetadata[];
}

export interface PageHashesResponse {
  page_id: string;
  snapshot_id: string;
  version_number: number;
  captured_at: string;
  page_hash: string;
  dom_content_hash: string;
  dom_structure_hash: string;
  section_hashes: Record<string, string>;
  element_hashes: ElementHashEntry[];
}

export type EventSeverity = "minor" | "moderate" | "major" | "critical";
export type EventStatus = "new" | "acknowledged" | "resolved" | "ignored";
export type EventEvidenceStatus = "none" | "pending" | "ready" | "partial_missing_before" | "failed";
export type EvidenceStatus = "ready" | "partial_missing_before" | "failed";
export type CaptureMode = "full_page" | "viewport";

export interface ChangeEventRecord {
  event_id: string;
  site_id: string | null;
  page_id: string;
  target_id: string;
  previous_snapshot_id: string;
  current_snapshot_id: string;
  change_category: string;
  severity: EventSeverity;
  classification_reason: string;
  changed_component: string;
  changed_entities: Record<string, unknown>[];
  before_values: Record<string, unknown>;
  after_values: Record<string, unknown>;
  detected_at: string;
  status: EventStatus;
  evidence_status: EventEvidenceStatus;
  evidence_id: string | null;
  updated_at: string;
}

export interface ChangeEventListResponse {
  total: number;
  events: ChangeEventRecord[];
}

export interface ChangeEvidenceRecord {
  evidence_id: string;
  event_id: string;
  site_id: string | null;
  page_id: string;
  target_id: string;
  previous_snapshot_id: string;
  current_snapshot_id: string;
  before_screenshot_path: string | null;
  after_screenshot_path: string | null;
  diff_screenshot_path: string | null;
  capture_mode: CaptureMode;
  viewport_width: number;
  viewport_height: number;
  page_url: string;
  final_url: string;
  difference_percentage: number | null;
  changed_regions: ChangedRegion[];
  difference_summary: Record<string, unknown>;
  captured_at: string;
  evidence_status: EvidenceStatus;
  evidence_policy?: string;
  screenshot_generation_status?: string;
  error_details: string | null;
  created_at: string;
  updated_at: string;
}

export interface MonitorHealthResponse {
  status: string;
  database_connected: boolean;
  database_path: string;
  scheduler: {
    running: boolean;
    poll_interval_seconds: number;
  };
}

export interface DashboardSummary {
  total_sites: number;
  discovering_sites: number;
  total_discovered_pages: number;
  total_failed_pages: number;
  total_targets: number;
  active_targets: number;
  total_events: number;
  events_by_severity: Record<string, number>;
  events_by_status: Record<string, number>;
  recent_checks: MonitorCheckRecord[];
  recent_events: ChangeEventRecord[];
  recent_errors: MonitorCheckRecord[];
}

export interface MonitoringClearRequest {
  scope: "all" | "site";
  site_id?: string | null;
  delete_registered_sites?: boolean;
}

export interface MonitoringClearResponse {
  status: string;
  scope: "all" | "site";
  site_id: string | null;
  deleted_sites: number;
  deleted_pages: number;
  deleted_targets: number;
  deleted_snapshots: number;
  deleted_events: number;
  deleted_evidence: number;
  deleted_artifact_dirs: number;
  capture_db_preserved: boolean;
}

export interface DatabaseClearResponse {
  status: string;
  deleted_sites: number;
  deleted_pages: number;
  deleted_targets: number;
  deleted_snapshots: number;
  deleted_versions: number;
  deleted_checks: number;
  deleted_events: number;
  deleted_evidence: number;
  deleted_scans: number;
  deleted_scan_pages: number;
  deleted_artifact_dirs: number;
  database_preserved: boolean;
}

export interface SiteDeleteResponse {
  status: string;
  site_id: string;
  deleted_pages: number;
  deleted_targets: number;
  deleted_snapshots: number;
  deleted_events: number;
  deleted_evidence: number;
}

export interface PageDeleteResponse {
  status: string;
  page_id: string;
  deleted_snapshots: number;
  deleted_events: number;
  deleted_evidence: number;
}

export interface ManualSnapshotCaptureResponse {
  capture_status: string;
  page_id: string;
  site_id: string;
  target_id: string;
  url: string;
  final_url: string;
  page_title: string;
  captured_at: string;
  snapshot_id: string | null;
  version_number: number | null;
  page_hash: string | null;
  meaningful_changes_detected: boolean;
  event_id: string | null;
  duration_seconds: number;
  error_details: string | null;
}

export interface EventComparisonResponse {
  event: ChangeEventRecord;
  previous_snapshot_id: string;
  current_snapshot_id: string;
  previous_version_number: number;
  current_version_number: number;
  previous_captured_at: string;
  current_captured_at: string;
  previous_page_hash: string;
  current_page_hash: string;
  previous_components: ExtractedComponent[];
  current_components: ExtractedComponent[];
  added_sections: string[];
  removed_sections: string[];
  changed_sections: string[];
  added_elements: Record<string, unknown>[];
  removed_elements: Record<string, unknown>[];
  modified_elements: Record<string, unknown>[];
  entity_changes: Record<string, unknown>[];
  layout_diff: {
    has_layout_changes?: boolean;
    major_structural_change?: boolean;
    position_changes?: Record<string, unknown>[];
    size_changes?: Record<string, unknown>[];
    visibility_changes?: Record<string, unknown>[];
    added_elements?: Record<string, unknown>[];
    removed_elements?: Record<string, unknown>[];
  };
  visual_resource_diff?: Record<string, unknown>;
  api_diff?: {
    has_api_changes?: boolean;
    changes?: {
      kind?: string;
      change_type?: string;
      endpoint?: string;
      path?: string;
      field_path?: string;
      before?: unknown;
      after?: unknown;
      old_value?: unknown;
      new_value?: unknown;
      is_price?: boolean;
      is_availability?: boolean;
    }[];
    added_fields?: number;
    removed_fields?: number;
    modified_fields?: number;
    endpoints_before?: number;
    endpoints_after?: number;
  };
  previous_dom_snippet: string;
  current_dom_snippet: string;
  unified_dom_diff: string[];
}

export interface SnapshotComparisonResponse extends Omit<EventComparisonResponse, "event"> {
  page_id: string;
}

export interface BaselineRestoreResponse {
  status: string;
  page_id: string;
  target_id: string;
  restored_snapshot_id: string;
  restored_version_number: number;
  previous_active_version_number: number | null;
}

export type ScanCompareMode = "previous_scan" | "latest_baseline" | "initial";
export type ScanRunStatus = "running" | "completed" | "failed";
export type ScanPageStatus = "changed" | "unchanged" | "failed" | "baseline";

export interface ScanStartPayload {
  url: string;
  max_pages: number;
  compare_against?: ScanCompareMode;
  include_summary?: boolean;
  include_screenshots?: boolean;
  sitemap_url?: string | null;
  crawl_depth?: number;
  monitoring_scope?: MonitoringScope;
  discover_api_endpoints?: boolean;
}

export interface ScanRunRecord {
  scan_id: string;
  scan_number: number;
  site_id: string | null;
  url: string;
  max_pages: number;
  compare_against: ScanCompareMode;
  include_summary: boolean;
  include_screenshots: boolean;
  status: ScanRunStatus;
  scan_status?: ScanOutcomeStatus | null;
  is_baseline?: boolean;
  previous_scan_id?: string | null;
  previous_scan_number?: number | null;
  baseline_scan_id?: string | null;
  baseline_description: string;
  pages_scanned: number;
  changed_count: number;
  change_count?: number;
  unchanged_count: number;
  failed_count: number;
  started_at: string;
  completed_at: string | null;
  previous_captured_at?: string | null;
  current_captured_at?: string | null;
  error_details: string | null;
}

export interface ScanQueueJobRecord {
  job_id: string;
  site_id: string;
  page_id: string | null;
  scan_id: string | null;
  url: string;
  job_type: string;
  status: QueueJobStatus;
  priority: number;
  attempts: number;
  max_attempts: number;
  scheduled_at: string;
  started_at: string | null;
  completed_at: string | null;
  last_error: string | null;
  worker_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface ScanQueueSummaryResponse {
  pending: number;
  running: number;
  completed: number;
  failed: number;
  retrying: number;
  jobs: ScanQueueJobRecord[];
}

export interface ScanPageChangeDetail {
  category: string;
  what: string;
  where: string;
  previous_value?: unknown;
  current_value?: unknown;
  kind?: string;
  page_url?: string;
  detection_method?: string;
  timestamp?: string | null;
  evidence_reference?: string | null;
}

export interface ScanPageResultRecord {
  result_id: string;
  scan_id: string;
  page_id: string | null;
  target_id: string | null;
  url: string;
  title: string;
  result_status: ScanPageStatus;
  check_id: string | null;
  previous_snapshot_id: string | null;
  current_snapshot_id: string | null;
  event_id: string | null;
  previous_version_number: number | null;
  current_version_number: number | null;
  content_change_count: number;
  visual_change_count: number;
  change_categories: string[];
  category_flags: {
    text?: boolean;
    html?: boolean;
    image?: boolean;
    css_visual?: boolean;
    api?: boolean;
  };
  summary_lines: string[];
  change_details: ScanPageChangeDetail[];
  screenshot_generation_status: string;
  severity?: string | null;
  previous_captured_at?: string | null;
  current_captured_at?: string | null;
  comparison_label?: string;
  before_screenshot_url: string | null;
  after_screenshot_url: string | null;
  diff_screenshot_url: string | null;
  snapshot_screenshot_url: string | null;
  error_details: string | null;
  detected_at: string | null;
}

export interface ScanListResponse {
  total: number;
  scans: ScanRunRecord[];
}

export interface ScanDetailResponse {
  scan: ScanRunRecord;
  pages: ScanPageResultRecord[];
}
