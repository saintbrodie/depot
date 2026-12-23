-- Depot 0.1.0 SQLite schema captured from a3827a1.
-- SQLite creates FTS5 shadow tables automatically. Alembic manages its separate revision table.

CREATE TABLE app_settings (
	"key" VARCHAR(120) NOT NULL,
	value_json TEXT NOT NULL,
	description TEXT NOT NULL,
	updated_at DATETIME NOT NULL,
	PRIMARY KEY ("key")
);

CREATE TABLE libraries (
	id VARCHAR(36) NOT NULL,
	name VARCHAR(160) NOT NULL,
	library_type VARCHAR(64) NOT NULL,
	root_path VARCHAR(1024) NOT NULL,
	unc_path VARCHAR(1024),
	access_mode VARCHAR(32) NOT NULL,
	enabled BOOLEAN NOT NULL,
	health_status VARCHAR(32) NOT NULL,
	last_health_check_at DATETIME,
	last_error TEXT,
	scan_schedule_cron VARCHAR(120),
	scan_concurrency INTEGER NOT NULL,
	discovery_config_json TEXT NOT NULL,
	last_scan_at DATETIME,
	asset_count INTEGER NOT NULL,
	total_size_bytes BIGINT NOT NULL,
	created_at DATETIME NOT NULL,
	updated_at DATETIME NOT NULL,
	PRIMARY KEY (id)
);

CREATE TABLE categories (
	id VARCHAR(36) NOT NULL,
	slug VARCHAR(100) NOT NULL,
	name VARCHAR(120) NOT NULL,
	description TEXT NOT NULL,
	icon VARCHAR(64) NOT NULL,
	color VARCHAR(32) NOT NULL,
	sort_order INTEGER NOT NULL,
	is_system BOOLEAN NOT NULL,
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (name)
);

CREATE UNIQUE INDEX ix_categories_slug ON categories (slug);

CREATE TABLE tags (
	id VARCHAR(36) NOT NULL,
	name VARCHAR(100) NOT NULL,
	slug VARCHAR(100) NOT NULL,
	color VARCHAR(32) NOT NULL,
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (name)
);

CREATE UNIQUE INDEX ix_tags_slug ON tags (slug);

CREATE TABLE users (
	id VARCHAR(36) NOT NULL,
	username VARCHAR(80) NOT NULL,
	email VARCHAR(200) NOT NULL,
	display_name VARCHAR(160) NOT NULL,
	password_hash VARCHAR(512) NOT NULL,
	role VARCHAR(24) NOT NULL,
	is_active BOOLEAN NOT NULL,
	auth_provider VARCHAR(32) NOT NULL,
	external_id VARCHAR(255),
	must_change_password BOOLEAN NOT NULL,
	created_at DATETIME NOT NULL,
	last_login_at DATETIME,
	PRIMARY KEY (id),
	UNIQUE (email)
);

CREATE UNIQUE INDEX ix_users_username ON users (username);

CREATE TABLE audit_logs (
	id VARCHAR(36) NOT NULL,
	user_id VARCHAR(36),
	username VARCHAR(80),
	action VARCHAR(80) NOT NULL,
	resource_type VARCHAR(64) NOT NULL,
	resource_id VARCHAR(64),
	details_json TEXT NOT NULL,
	ip_address VARCHAR(64),
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id)
);

CREATE INDEX ix_audit_logs_action ON audit_logs (action);

CREATE INDEX ix_audit_logs_user_id ON audit_logs (user_id);

CREATE INDEX ix_audit_logs_created_at ON audit_logs (created_at);

CREATE TABLE assets (
	id VARCHAR(36) NOT NULL,
	library_id VARCHAR(36) NOT NULL,
	relative_path VARCHAR(1024) NOT NULL,
	slug VARCHAR(255) NOT NULL,
	title VARCHAR(255) NOT NULL,
	original_name VARCHAR(255) NOT NULL,
	description TEXT NOT NULL,
	publisher VARCHAR(200),
	category_id VARCHAR(36),
	subcategory VARCHAR(160),
	package_format VARCHAR(64) NOT NULL,
	total_size_bytes BIGINT NOT NULL,
	file_count INTEGER NOT NULL,
	source_mtime FLOAT,
	content_fingerprint VARCHAR(128) NOT NULL,
	ue_versions_json TEXT NOT NULL,
	technical_metadata_json TEXT NOT NULL,
	availability_status VARCHAR(32) NOT NULL,
	enrichment_status VARCHAR(32) NOT NULL,
	manual_override_fields_json TEXT NOT NULL,
	is_demo BOOLEAN NOT NULL,
	view_count INTEGER NOT NULL,
	download_count INTEGER NOT NULL,
	last_viewed_at DATETIME,
	indexed_at DATETIME NOT NULL,
	created_at DATETIME NOT NULL,
	updated_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_assets_library_relpath UNIQUE (library_id, relative_path),
	FOREIGN KEY(library_id) REFERENCES libraries (id) ON DELETE CASCADE,
	FOREIGN KEY(category_id) REFERENCES categories (id) ON DELETE SET NULL
);

CREATE INDEX ix_assets_library_id ON assets (library_id);

CREATE INDEX ix_assets_subcategory ON assets (subcategory);

CREATE INDEX ix_assets_package_format ON assets (package_format);

CREATE INDEX ix_assets_availability_status ON assets (availability_status);

CREATE INDEX ix_assets_enrichment_status ON assets (enrichment_status);

CREATE INDEX ix_assets_publisher ON assets (publisher);

CREATE INDEX ix_assets_slug ON assets (slug);

CREATE INDEX ix_assets_title ON assets (title);

CREATE INDEX ix_assets_category_id ON assets (category_id);

CREATE TABLE library_relocation_logs (
	id VARCHAR(36) NOT NULL,
	library_id VARCHAR(36) NOT NULL,
	old_root_path VARCHAR(1024) NOT NULL,
	new_root_path VARCHAR(1024) NOT NULL,
	old_unc_path VARCHAR(1024),
	new_unc_path VARCHAR(1024),
	matched_count INTEGER NOT NULL,
	missing_count INTEGER NOT NULL,
	new_count INTEGER NOT NULL,
	performed_by VARCHAR(36),
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(library_id) REFERENCES libraries (id) ON DELETE CASCADE
);

CREATE INDEX ix_library_relocation_logs_library_id ON library_relocation_logs (library_id);

CREATE TABLE collections (
	id VARCHAR(36) NOT NULL,
	name VARCHAR(160) NOT NULL,
	slug VARCHAR(180) NOT NULL,
	description TEXT NOT NULL,
	scope VARCHAR(24) NOT NULL,
	project_code VARCHAR(64),
	color VARCHAR(32) NOT NULL,
	owner_id VARCHAR(36),
	created_at DATETIME NOT NULL,
	updated_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX ix_collections_slug ON collections (slug);

CREATE INDEX ix_collections_scope ON collections (scope);

CREATE INDEX ix_collections_owner_id ON collections (owner_id);

CREATE TABLE user_sessions (
	id VARCHAR(36) NOT NULL,
	token_hash VARCHAR(128) NOT NULL,
	user_id VARCHAR(36) NOT NULL,
	expires_at DATETIME NOT NULL,
	ip_address VARCHAR(64),
	user_agent VARCHAR(512),
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX ix_user_sessions_token_hash ON user_sessions (token_hash);

CREATE INDEX ix_user_sessions_user_id ON user_sessions (user_id);

CREATE INDEX ix_user_sessions_expires_at ON user_sessions (expires_at);

CREATE TABLE api_tokens (
	id VARCHAR(36) NOT NULL,
	name VARCHAR(160) NOT NULL,
	token_prefix VARCHAR(16) NOT NULL,
	token_hash VARCHAR(128) NOT NULL,
	user_id VARCHAR(36) NOT NULL,
	scopes_json TEXT NOT NULL,
	is_active BOOLEAN NOT NULL,
	last_used_at DATETIME,
	expires_at DATETIME,
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_api_tokens_user_id ON api_tokens (user_id);

CREATE UNIQUE INDEX ix_api_tokens_token_hash ON api_tokens (token_hash);

CREATE TABLE asset_versions (
	id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36) NOT NULL,
	label VARCHAR(200) NOT NULL,
	ue_version VARCHAR(32),
	package_format VARCHAR(64) NOT NULL,
	relative_path VARCHAR(1024) NOT NULL,
	part_paths_json TEXT NOT NULL,
	size_bytes BIGINT NOT NULL,
	source_mtime FLOAT,
	is_primary BOOLEAN NOT NULL,
	availability_status VARCHAR(32) NOT NULL,
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_asset_versions_relpath UNIQUE (asset_id, relative_path),
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE
);

CREATE INDEX ix_asset_versions_ue_version ON asset_versions (ue_version);

CREATE INDEX ix_asset_versions_asset_id ON asset_versions (asset_id);

CREATE TABLE asset_links (
	id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36) NOT NULL,
	url VARCHAR(2048) NOT NULL,
	normalized_url VARCHAR(2048) NOT NULL,
	marketplace VARCHAR(64) NOT NULL,
	source_file VARCHAR(512),
	title_hint VARCHAR(255),
	status VARCHAR(32) NOT NULL,
	http_status INTEGER,
	last_error TEXT,
	last_checked_at DATETIME,
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE
);

CREATE INDEX ix_asset_links_asset_id ON asset_links (asset_id);

CREATE INDEX ix_asset_links_marketplace ON asset_links (marketplace);

CREATE INDEX ix_asset_links_status ON asset_links (status);

CREATE TABLE asset_previews (
	id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36) NOT NULL,
	media_type VARCHAR(16) NOT NULL,
	origin VARCHAR(32) NOT NULL,
	source_relative_path VARCHAR(1024),
	remote_url VARCHAR(2048),
	cached_filename VARCHAR(512),
	mime_type VARCHAR(64) NOT NULL,
	width INTEGER,
	height INTEGER,
	is_primary BOOLEAN NOT NULL,
	sort_order INTEGER NOT NULL,
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE
);

CREATE INDEX ix_asset_previews_asset_id ON asset_previews (asset_id);

CREATE TABLE asset_file_manifests (
	id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36) NOT NULL,
	entries_json TEXT NOT NULL,
	entry_count INTEGER NOT NULL,
	truncated BOOLEAN NOT NULL,
	scanned_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX ix_asset_file_manifests_asset_id ON asset_file_manifests (asset_id);

CREATE TABLE asset_embeddings (
	id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36) NOT NULL,
	provider VARCHAR(64) NOT NULL,
	model VARCHAR(128) NOT NULL,
	dimensions INTEGER NOT NULL,
	vector_json TEXT NOT NULL,
	updated_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX ix_asset_embeddings_asset_id ON asset_embeddings (asset_id);

CREATE TABLE background_jobs (
	id VARCHAR(36) NOT NULL,
	job_type VARCHAR(64) NOT NULL,
	library_id VARCHAR(36),
	asset_id VARCHAR(36),
	status VARCHAR(32) NOT NULL,
	progress_current INTEGER NOT NULL,
	progress_total INTEGER NOT NULL,
	stage VARCHAR(200) NOT NULL,
	payload_json TEXT NOT NULL,
	checkpoint_json TEXT NOT NULL,
	result_json TEXT NOT NULL,
	error_message TEXT,
	created_by VARCHAR(36),
	created_at DATETIME NOT NULL,
	started_at DATETIME,
	finished_at DATETIME,
	PRIMARY KEY (id),
	FOREIGN KEY(library_id) REFERENCES libraries (id) ON DELETE SET NULL,
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE SET NULL
);

CREATE INDEX ix_background_jobs_job_type ON background_jobs (job_type);

CREATE INDEX ix_background_jobs_status ON background_jobs (status);

CREATE INDEX ix_background_jobs_created_at ON background_jobs (created_at);

CREATE INDEX ix_background_jobs_library_id ON background_jobs (library_id);

CREATE INDEX ix_background_jobs_asset_id ON background_jobs (asset_id);

CREATE TABLE asset_tags (
	id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36) NOT NULL,
	tag_id VARCHAR(36) NOT NULL,
	added_by VARCHAR(36),
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_asset_tag UNIQUE (asset_id, tag_id),
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE,
	FOREIGN KEY(tag_id) REFERENCES tags (id) ON DELETE CASCADE
);

CREATE INDEX ix_asset_tags_asset_id ON asset_tags (asset_id);

CREATE INDEX ix_asset_tags_tag_id ON asset_tags (tag_id);

CREATE TABLE collection_assets (
	id VARCHAR(36) NOT NULL,
	collection_id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36) NOT NULL,
	added_by VARCHAR(36),
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_collection_asset UNIQUE (collection_id, asset_id),
	FOREIGN KEY(collection_id) REFERENCES collections (id) ON DELETE CASCADE,
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE
);

CREATE INDEX ix_collection_assets_collection_id ON collection_assets (collection_id);

CREATE INDEX ix_collection_assets_asset_id ON collection_assets (asset_id);

CREATE TABLE favorites (
	id VARCHAR(36) NOT NULL,
	user_id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36) NOT NULL,
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_favorite_user_asset UNIQUE (user_id, asset_id),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE
);

CREATE INDEX ix_favorites_asset_id ON favorites (asset_id);

CREATE INDEX ix_favorites_user_id ON favorites (user_id);

CREATE TABLE asset_notes (
	id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36) NOT NULL,
	user_id VARCHAR(36),
	content TEXT NOT NULL,
	visibility VARCHAR(24) NOT NULL,
	created_at DATETIME NOT NULL,
	updated_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE,
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX ix_asset_notes_asset_id ON asset_notes (asset_id);

CREATE TABLE download_history (
	id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36) NOT NULL,
	version_id VARCHAR(36),
	user_id VARCHAR(36),
	filename VARCHAR(512) NOT NULL,
	bytes_sent BIGINT NOT NULL,
	delivery_mode VARCHAR(32) NOT NULL,
	ip_address VARCHAR(64),
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE,
	FOREIGN KEY(version_id) REFERENCES asset_versions (id) ON DELETE SET NULL,
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX ix_download_history_user_id ON download_history (user_id);

CREATE INDEX ix_download_history_created_at ON download_history (created_at);

CREATE INDEX ix_download_history_asset_id ON download_history (asset_id);

CREATE VIRTUAL TABLE assets_fts USING fts5(
    asset_id UNINDEXED,
    title,
    original_name,
    description,
    publisher,
    category_name,
    subcategory,
    tags_text,
    filenames_text,
    technical_text,
    notes_text,
    tokenize='unicode61 remove_diacritics 2'
);
