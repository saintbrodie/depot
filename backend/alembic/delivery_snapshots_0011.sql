-- Frozen SQLite schema for Phase 3B (0011_delivery_snapshots):
-- Preview artifact bindings, authoritative delivery_manifests / delivery_members, and item-linked download_history.

CREATE TABLE asset_previews_new (
	id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36),
	item_id VARCHAR(36),
	input_occurrence_id VARCHAR(36),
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
	source_revision VARCHAR(128) NOT NULL DEFAULT '',
	profile VARCHAR(64) NOT NULL DEFAULT 'default',
	generator_revision VARCHAR(64) NOT NULL DEFAULT '',
	state VARCHAR(24) NOT NULL DEFAULT 'ready',
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_asset_previews_state CHECK (state IN ('queued', 'ready', 'unsupported', 'failed', 'missing', 'offline', 'stale', 'revoked')),
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE,
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(input_occurrence_id) REFERENCES catalog_occurrences (id) ON DELETE SET NULL
);

DROP TABLE asset_previews;

ALTER TABLE asset_previews_new RENAME TO asset_previews;

CREATE INDEX ix_asset_previews_asset_id ON asset_previews (asset_id);

CREATE INDEX ix_asset_previews_item_id ON asset_previews (item_id);

CREATE INDEX ix_asset_previews_occ_id ON asset_previews (input_occurrence_id);

CREATE TABLE delivery_manifests (
	id VARCHAR(36) NOT NULL,
	item_id VARCHAR(36) NOT NULL,
	requester_user_id VARCHAR(36),
	token_id VARCHAR(36),
	scope VARCHAR(32) NOT NULL,
	version_id VARCHAR(36),
	selection_revision VARCHAR(128) NOT NULL,
	policy_revision VARCHAR(128) NOT NULL DEFAULT '',
	output_type VARCHAR(32) NOT NULL,
	output_filename VARCHAR(512) NOT NULL,
	member_count INTEGER NOT NULL DEFAULT 0,
	source_bytes_total BIGINT NOT NULL DEFAULT 0,
	output_bytes_total BIGINT,
	manifest_digest VARCHAR(128) NOT NULL DEFAULT '',
	status VARCHAR(24) NOT NULL DEFAULT 'planned',
	blocker_reason TEXT,
	staged_filename VARCHAR(512),
	attribution_json TEXT NOT NULL DEFAULT '{}',
	created_at VARCHAR(40) NOT NULL DEFAULT '',
	completed_at VARCHAR(40),
	expires_at VARCHAR(40),
	PRIMARY KEY (id),
	CONSTRAINT ck_delivery_manifest_status CHECK (status IN ('planned', 'staged', 'completed', 'failed', 'expired', 'revoked', 'cancelled')),
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(requester_user_id) REFERENCES users (id) ON DELETE SET NULL,
	FOREIGN KEY(version_id) REFERENCES asset_versions (id) ON DELETE SET NULL
);

CREATE INDEX ix_delivery_manifests_item ON delivery_manifests (item_id, status);

CREATE INDEX ix_delivery_manifests_rev ON delivery_manifests (item_id, selection_revision);

CREATE TABLE delivery_members (
	manifest_id VARCHAR(36) NOT NULL,
	ordinal INTEGER NOT NULL,
	occurrence_id VARCHAR(36),
	source_relative_path VARCHAR(1024) NOT NULL,
	output_name VARCHAR(1024) NOT NULL,
	role VARCHAR(32) NOT NULL DEFAULT 'payload',
	source_revision VARCHAR(128) NOT NULL DEFAULT '',
	size_bytes BIGINT NOT NULL DEFAULT 0,
	sha256 VARCHAR(64),
	PRIMARY KEY (manifest_id, ordinal),
	FOREIGN KEY(manifest_id) REFERENCES delivery_manifests (id) ON DELETE CASCADE,
	FOREIGN KEY(occurrence_id) REFERENCES catalog_occurrences (id) ON DELETE SET NULL
);

CREATE INDEX ix_delivery_members_occ ON delivery_members (occurrence_id);

CREATE TABLE download_history_new (
	id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36),
	item_id VARCHAR(36),
	manifest_id VARCHAR(36),
	version_id VARCHAR(36),
	user_id VARCHAR(36),
	filename VARCHAR(512) NOT NULL,
	bytes_sent BIGINT NOT NULL,
	delivery_mode VARCHAR(32) NOT NULL,
	completion_status VARCHAR(24) NOT NULL DEFAULT 'completed',
	ip_address VARCHAR(64),
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_download_history_status CHECK (completion_status IN ('completed', 'interrupted', 'failed', 'legacy')),
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE,
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE SET NULL,
	FOREIGN KEY(manifest_id) REFERENCES delivery_manifests (id) ON DELETE SET NULL,
	FOREIGN KEY(version_id) REFERENCES asset_versions (id) ON DELETE SET NULL,
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE SET NULL
);

DROP TABLE download_history;

ALTER TABLE download_history_new RENAME TO download_history;

CREATE INDEX ix_download_history_user_id ON download_history (user_id);

CREATE INDEX ix_download_history_created_at ON download_history (created_at);

CREATE INDEX ix_download_history_asset_id ON download_history (asset_id);

CREATE INDEX ix_download_history_item_id ON download_history (item_id);

CREATE INDEX ix_download_history_manifest_id ON download_history (manifest_id);
