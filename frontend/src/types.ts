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
  id: string;
  library_id: string;
  library_name: string | null;
  library_health: string;
  title: string;
  slug: string;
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
  photo_group?: PhotoGroup;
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
  download_url: string;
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
  description: string;
  relative_path: string;
  local_root_path: string;
  file_count: number;
  technical_metadata: Record<string, unknown>;
  manual_override_fields: string[];
  versions: AssetVersion[];
  links: AssetLink[];
  previews: AssetPreview[];
  collections: CollectionSummary[];
  notes: AssetNote[];
  manifest_entry_count: number | null;
  related_assets: AssetSummary[];
  handler_id?: string;
  photo_role?: PhotoFile['role'];
  download_url?: string | null;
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
  result: Record<string, unknown>;
  error_message: string | null;
  created_at: string | null;
  finished_at: string | null;
}
