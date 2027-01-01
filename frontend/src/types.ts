export interface User {
  id: string;
  username: string;
  email: string;
  display_name: string;
  role: 'admin' | 'user';
  is_active: boolean;
  auth_provider: string;
  is_guest?: boolean;
  must_change_password: boolean;
  created_at: string | null;
  last_login_at: string | null;
}

export interface CategorySummary {
  id: string;
  slug: string;
  name: string;
  color: string;
  description?: string;
  icon?: string;
  asset_count?: number;
  is_system?: boolean;
}

export interface TagSummary {
  id: string;
  name: string;
  slug: string;
  color: string;
  asset_count?: number;
}

export interface AssetSummary {
  audio_preview_url?: string | null;
  id: string;
  library_id: string;
  library_name: string | null;
  library_health: string;
  title: string;
  slug: string;
  url_slug?: string | null;
  original_name: string;
  publisher: string | null;
  category: CategorySummary | null;
  subcategory: string | null;
  package_format: string;
  total_size_bytes: number;
  ue_versions: string[];
  version_count: number;
  link_count: number;
  availability_status: string;
  enrichment_status: string;
  is_demo: boolean;
  is_favorite: boolean;
  primary_preview_url: string | null;
  has_video: boolean;
  tags: TagSummary[];
  view_count: number;
  download_count: number;
  source_mtime: number | null;
  display_path: string;
  indexed_at: string | null;
  item_id?: string;
  result_kind?: 'pack' | 'file';
  product_kind?: string;
  virtual_item?: boolean;
  parent_context?: {
    item_id: string;
    asset_id: string | null;
    title: string;
    product_kind: string;
    role: string;
  } | null;
  matched_member_count?: number;
  matching_members?: {
    item_id: string;
    asset_id: string | null;
    title: string;
    original_name: string;
    format: string;
    size_bytes: number;
  }[];
  matching_members_cursor?: string | null;
  association_status?: string | null;
  photo_group?: PhotoGroup;
  retrieval_evidence?: {
    source: string;
    observation_id?: string;
    modality?: string;
    model?: string;
    confidence?: number | null;
    short_description?: string;
  };
}

export interface SmartCollectionDefinition {
  query_version?: '1';
  q?: string | null;
  library_id?: string | null;
  library_set_id?: string | null;
  category?: string | null;
  kind?: string | null;
  application?: string | null;
  package_format?: string | null;
  folder?: string | null;
  tags?: string[];
  availability?: string | null;
  has_preview?: boolean | null;
  mode?: 'keyword' | 'semantic' | 'hybrid';
  sort?: string;
}

export interface SmartCollection {
  id: string;
  name: string;
  slug: string;
  description: string;
  scope: 'personal' | 'team' | 'project';
  project_code: string | null;
  color: string;
  owner_id: string | null;
  query_version: string;
  definition: SmartCollectionDefinition;
  asset_count: number;
  created_at: string;
  updated_at: string;
}

export interface BulkPreviewResponse {
  action: string;
  target_count: number;
  affected_count: number;
  reversible: boolean;
  changes: { asset_id: string; title: string; before: unknown; after: unknown }[];
  warnings: string[];
}

export interface CatalogHealth {
  library_id: string | null;
  denominators: {
    total_assets: number;
    total_libraries: number;
    online_libraries: number;
    offline_libraries: number;
    excluded_rules_count: number;
  };
  uncategorized: {
    count: number;
    items: { id: string; title: string; relative_path: string; package_format: string; kind: string }[];
  };
  unknown_format_count: number;
  missing_previews: {
    count: number;
    items: { id: string; title: string; relative_path: string; package_format: string }[];
  };
  stale_previews_count: number;
  offline_or_missing_count: number;
  exact_duplicates: {
    group_count: number;
    groups: {
      sha256: string;
      byte_size: number;
      count: number;
      assets: { id: string; library_id: string; library_name: string; title: string; relative_path: string }[];
    }[];
  };
  failed_jobs_count: number;
  pending_reviews: {
    photo_reviews: number;
    relationship_reviews: number;
    ai_suggestions: number;
  } | null;
}

export interface PhotoFile extends AssetSummary {
  role: 'original' | 'camera_jpeg' | 'sidecar' | 'finished_edit';
  download_url: string | null;
}

export interface PhotoGroup {
  id: string;
  is_favorite: boolean;
  tags: TagSummary[];
  files: PhotoFile[];
  collections: { id: string; name: string }[];
  displayed_member_id?: string;
  matched_member_ids?: string[];
  selected_download_id?: string | null;
}

export interface AssetVersion {
  id: string;
  label: string;
  ue_version: string | null;
  package_format: string;
  relative_path: string;
  part_count: number;
  size_bytes: number;
  is_primary: boolean;
  availability_status: string;
  requires_zip_build: boolean;
  download_url: string | null;
  download_blocked_reason?: string | null;
}

export interface AssetLink {
  id: string;
  url: string;
  normalized_url: string;
  marketplace: string;
  source_file: string | null;
  title_hint: string | null;
  status: string;
  http_status: number | null;
  last_error: string | null;
  last_checked_at: string | null;
}

export interface AssetPreview {
  id: string;
  media_type: 'image' | 'video' | 'audio' | 'model';
  origin: string;
  mime_type?: string;
  url: string;
  remote_url: string | null;
  width: number | null;
  height: number | null;
  is_primary: boolean;
}

export interface AssetNote {
  id: string;
  content: string;
  visibility: 'private' | 'team' | 'admin';
  author: string;
  user_id: string | null;
  created_at: string | null;
}

export interface CollectionSummary {
  id: string;
  name: string;
  slug?: string;
  description?: string;
  scope: 'personal' | 'team' | 'project';
  project_code: string | null;
  color: string;
  owner_id?: string | null;
  owner_name?: string;
  asset_count?: number;
  created_at?: string | null;
}

export interface AssetDetail extends AssetSummary {
  original_stream_url?: string | null;
  description: string;
  relative_path: string;
  local_root_path: string | null;
  client_location_available?: boolean;
  file_count: number;
  technical_metadata: Record<string, unknown>;
  manual_override_fields: string[];
  versions: AssetVersion[];
  links: AssetLink[];
  previews: AssetPreview[];
  cover_preview_id?: string | null;
  collections: CollectionSummary[];
  notes: AssetNote[];
  manifest_entry_count: number | null;
  related_assets: AssetSummary[];
  handler_id?: string;
  photo_role?: PhotoFile['role'];
  download_url?: string | null;
  download_blocked_reason?: string | null;
  component_bundle_url?: string;
  zip_member_selection?: boolean;
  catalog_kind?: string;
  applications?: string[];
  capabilities?: Record<string, string>;
}

export interface Facets {
  categories: { slug: string; name: string; color: string; count: number }[];
  formats: { value: string; count: number }[];
  kinds?: { value: string; count: number }[];
  applications?: { value: string; count: number }[];
  folders?: { value: string; count: number }[];
  publishers: { value: string; count: number }[];
  libraries: { id: string; name: string; health_status: string; count: number }[];
  tags: { slug: string; name: string; color: string; count: number }[];
  ue_versions: { value: string; count: number }[];
}

export interface FolderTreeNode {
  name: string;
  path: string;
  asset_count: number;
  children?: FolderTreeNode[];
}

export interface SubfolderCard {
  name: string;
  path: string;
  asset_count: number;
  direct_asset_count: number;
  subfolder_count: number;
  total_size_bytes: number;
  dominant_category: { slug: string; name: string; color: string } | null;
  top_formats: { format: string; count: number }[];
  summary: string;
  preview_urls: string[];
}

export interface FolderBrowserResponse {
  current_folder: string;
  breadcrumbs: { name: string; path: string }[];
  direct_asset_count: number;
  total_asset_count: number;
  current_total_size_bytes?: number;
  current_dominant_category?: { slug: string; name: string; color: string } | null;
  current_formats?: { format: string; count: number }[];
  current_summary?: string;
  subfolders: SubfolderCard[];
  tree: FolderTreeNode[];
}

export interface Library {
  id: string;
  name: string;
  library_type: string;
  root_path: string;
  unc_path: string | null;
  access_mode: string;
  enabled: boolean;
  health_status: 'unknown' | 'online' | 'offline' | 'degraded';
  last_health_check_at: string | null;
  last_error: string | null;
  scan_schedule_cron: string | null;
  scan_concurrency: number;
  discovery_config: Record<string, unknown>;
  last_scan_at: string | null;
  asset_count: number;
  total_size_bytes: number;
  created_at: string | null;
}

export interface JobProgressDetails {
  phase?: string;
  phase_label?: string;
  pending_dirs?: number;
  recovery?: 'fresh' | 'recheck' | 'replan';
  retryable_gaps?: number;
  current_path?: string;
  dirs_scanned?: number;
  entries_scanned?: number;
  assets_found?: number;
  excluded_count?: number;
  added?: number;
  updated?: number;
  skipped?: number;
  completed?: number;
  unsupported?: number;
  failed?: number;
  rate_per_sec?: number | null;
  rate_unit?: string;
  eta_seconds?: number | null;
  recent_items?: string[];
  updated_at?: string;
}

export interface BackgroundJob {
  id: string;
  job_type: string;
  library_id: string | null;
  library_name?: string | null;
  asset_id: string | null;
  status: string;
  progress_current: number;
  progress_total: number;
  percent?: number | null;
  stage: string;
  progress_details?: JobProgressDetails;
  result: Record<string, unknown>;
  error_message: string | null;
  created_at: string | null;
  started_at?: string | null;
  finished_at: string | null;
}

export interface DeliveryPlanEntry {
  ordinal: number;
  occurrence_id: string | null;
  output_name: string;
  role: string;
  size_bytes: number;
  source_revision: string;
}

export interface DeliveryPlan {
  item_id: string;
  asset_id: string | null;
  scope: string;
  version_id: string | null;
  release_label: string | null;
  selection_revision: string;
  policy_revision: string;
  required_operation: string;
  output_type: 'file' | 'zip';
  output_filename: string;
  member_count: number;
  source_bytes_total: number;
  eligible: boolean;
  blocker_reason: string | null;
  blocker_status: number;
  warnings: string[];
  entries: DeliveryPlanEntry[];
  entries_truncated: boolean;
}

export interface ProductSource {
  source_id: string;
  asset_link_id: string | null;
  provider_key: string;
  external_id: string | null;
  canonical_url: string;
  evidence_type: string;
  association_state: string;
  fetch_status: string;
  last_observed_at: string;
  summary?: string | null;
}

export interface ProductMember {
  item_id: string;
  asset_id: string | null;
  occurrence_id: string;
  member_key: string;
  role: string;
  title: string;
  kind: string;
  format: string;
  size_bytes: number;
  width?: number | null;
  height?: number | null;
  availability_status: string;
  download_url: string | null;
}

export interface ProductDetail {
  schema_version: string;
  item_id: string;
  asset_id: string | null;
  occurrence_id: string | null;
  library_id: string;
  library_name: string | null;
  product_kind: string;
  kind: string;
  format: string;
  title: string;
  description: string;
  creator_credits: { name: string; role?: string }[];
  original_publisher: string | null;
  provenance: Record<string, { source_id: string; provenance: string; evidence: string; observed_at: string; competing_count: number } | null>;
  sources: ProductSource[];
  tags: TagSummary[];
  collections: { id: string; name: string; scope: string; color: string }[];
  is_favorite: boolean;
  gallery: { id: string; media_type: string; origin: string; mime_type: string; url: string; width: number | null; height: number | null; is_primary: boolean }[];
  compatibility: {
    detected_local: { application: string; version: string; evidence: string; origin: string }[];
    inferred_local?: { application: string; version: string; evidence: string; origin: string }[];
    advertised: { application?: string; version?: string; label?: string; origin?: string }[];
    dependency_status?: 'unknown' | 'incomplete';
  };
  local_releases: {
    id: string;
    label: string;
    ue_version: string | null;
    package_format: string;
    size_bytes: number;
    is_primary: boolean;
    availability_status: string;
    download_url: string | null;
    download_blocked_reason: string | null;
  }[];
  advertised_releases: { label?: string; version?: string }[];
  inventory_state: string;
  contents: {
    total_authorized_members: number;
    members: ProductMember[];
    nested_children: { item_id: string; asset_id: string | null; role: string; product_kind: string; title: string; kind: string; format: string }[];
  };
  grouping: {
    group_kind: string;
    boundary_key: string;
    group_revision: string;
    decision: string;
    decision_id: string | null;
    reason?: string | null;
    suggested_members?: { occurrence_id: string; title: string; role: string }[];
  } | null;
  delivery_blockers: string[];
  availability_status: string;
}
