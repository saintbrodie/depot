"""Bind preview artifacts, add delivery manifests/members, and link download history to item_id.

Revision ID: 0011_delivery_snapshots
Revises: 0010_item_curation
Create Date: 2026-12-25 22:00:00
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "0011_delivery_snapshots"
down_revision = "0010_item_curation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()

    # 1. Checked SQLite rebuild of asset_previews with item_id, input_occurrence_id, revision, profile, state.
    old_preview_count = bind.execute(text("SELECT COUNT(*) FROM asset_previews")).scalar_one()

    op.execute(text("""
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
)
"""))

    op.execute(text("""
INSERT INTO asset_previews_new (
	id, asset_id, item_id, input_occurrence_id, media_type, origin,
	source_relative_path, remote_url, cached_filename, mime_type,
	width, height, is_primary, sort_order, source_revision, profile,
	generator_revision, state, created_at
)
SELECT
	ap.id,
	ap.asset_id,
	COALESCE(
		(SELECT clm.item_id FROM catalog_legacy_mappings clm
		 WHERE clm.legacy_kind = 'asset' AND clm.legacy_id = ap.asset_id LIMIT 1),
		(SELECT ci.id FROM catalog_items ci WHERE ci.asset_id = ap.asset_id LIMIT 1)
	),
	COALESCE(
		(SELECT clm.occurrence_id FROM catalog_legacy_mappings clm
		 WHERE clm.legacy_kind = 'asset' AND clm.legacy_id = ap.asset_id LIMIT 1),
		(SELECT co.id FROM catalog_occurrences co
		 WHERE co.container_asset_id = ap.asset_id AND co.member_key = '' LIMIT 1)
	),
	ap.media_type,
	ap.origin,
	ap.source_relative_path,
	ap.remote_url,
	ap.cached_filename,
	ap.mime_type,
	ap.width,
	ap.height,
	ap.is_primary,
	ap.sort_order,
	COALESCE((SELECT a.content_fingerprint FROM assets a WHERE a.id = ap.asset_id), ''),
	'default',
	'',
	CASE
		WHEN ap.cached_filename IS NOT NULL AND ap.cached_filename != '' THEN 'ready'
		WHEN ap.source_relative_path IS NOT NULL AND ap.source_relative_path != '' THEN 'ready'
		ELSE 'missing'
	END,
	ap.created_at
FROM asset_previews ap
"""))

    new_preview_count = bind.execute(text("SELECT COUNT(*) FROM asset_previews_new")).scalar_one()
    if new_preview_count != old_preview_count:
        raise RuntimeError(
            f"0011_delivery_snapshots aborted: asset_previews row count mismatch ({new_preview_count} != {old_preview_count})."
        )

    op.execute(text("DROP TABLE asset_previews"))
    op.execute(text("ALTER TABLE asset_previews_new RENAME TO asset_previews"))
    op.execute(text("CREATE INDEX ix_asset_previews_asset_id ON asset_previews (asset_id)"))
    op.execute(text("CREATE INDEX ix_asset_previews_item_id ON asset_previews (item_id)"))
    op.execute(text("CREATE INDEX ix_asset_previews_occ_id ON asset_previews (input_occurrence_id)"))

    # Bind catalog_products.cover_preview_id to primary authorized local preview where unset
    op.execute(text("""
UPDATE catalog_products
SET cover_preview_id = (
	SELECT ap.id FROM asset_previews ap
	WHERE ap.item_id = catalog_products.item_id
	  AND ap.media_type = 'image'
	  AND ap.state = 'ready'
	  AND (ap.cached_filename IS NOT NULL OR ap.source_relative_path IS NOT NULL)
	ORDER BY ap.is_primary DESC, ap.sort_order ASC, ap.id ASC
	LIMIT 1
)
WHERE cover_preview_id IS NULL
"""))

    # 2. Authoritative delivery_manifests and delivery_members tables
    op.execute(text("""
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
)
"""))
    op.execute(text("CREATE INDEX ix_delivery_manifests_item ON delivery_manifests (item_id, status)"))
    op.execute(text("CREATE INDEX ix_delivery_manifests_rev ON delivery_manifests (item_id, selection_revision)"))

    op.execute(text("""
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
)
"""))
    op.execute(text("CREATE INDEX ix_delivery_members_occ ON delivery_members (occurrence_id)"))

    # 3. Checked SQLite rebuild of download_history allowing nullable asset_id + item_id + manifest_id
    old_dl_count = bind.execute(text("SELECT COUNT(*) FROM download_history")).scalar_one()

    op.execute(text("""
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
)
"""))

    op.execute(text("""
INSERT INTO download_history_new (
	id, asset_id, item_id, manifest_id, version_id, user_id,
	filename, bytes_sent, delivery_mode, completion_status, ip_address, created_at
)
SELECT
	dh.id,
	dh.asset_id,
	COALESCE(
		(SELECT clm.item_id FROM catalog_legacy_mappings clm
		 WHERE clm.legacy_kind = 'asset' AND clm.legacy_id = dh.asset_id LIMIT 1),
		(SELECT ci.id FROM catalog_items ci WHERE ci.asset_id = dh.asset_id LIMIT 1)
	),
	NULL,
	dh.version_id,
	dh.user_id,
	dh.filename,
	dh.bytes_sent,
	dh.delivery_mode,
	'legacy',
	dh.ip_address,
	dh.created_at
FROM download_history dh
"""))

    new_dl_count = bind.execute(text("SELECT COUNT(*) FROM download_history_new")).scalar_one()
    if new_dl_count != old_dl_count:
        raise RuntimeError(
            f"0011_delivery_snapshots aborted: download_history row count mismatch ({new_dl_count} != {old_dl_count})."
        )

    op.execute(text("DROP TABLE download_history"))
    op.execute(text("ALTER TABLE download_history_new RENAME TO download_history"))
    op.execute(text("CREATE INDEX ix_download_history_user_id ON download_history (user_id)"))
    op.execute(text("CREATE INDEX ix_download_history_created_at ON download_history (created_at)"))
    op.execute(text("CREATE INDEX ix_download_history_asset_id ON download_history (asset_id)"))
    op.execute(text("CREATE INDEX ix_download_history_item_id ON download_history (item_id)"))
    op.execute(text("CREATE INDEX ix_download_history_manifest_id ON download_history (manifest_id)"))


def downgrade() -> None:
    raise RuntimeError("Only forward catalog upgrades are allowed. Restore a verified backup for recovery.")
