-- Frozen SQLite schema for 0009_item_identity (groups, decisions, memberships, product profiles & sources).

ALTER TABLE catalog_occurrences ADD COLUMN state VARCHAR(24) NOT NULL DEFAULT 'available';
ALTER TABLE catalog_occurrences ADD COLUMN last_seen_scan_id VARCHAR(36);
ALTER TABLE catalog_occurrences ADD COLUMN observed_size_bytes BIGINT;
ALTER TABLE catalog_occurrences ADD COLUMN observed_mtime_ns BIGINT;
ALTER TABLE catalog_occurrences ADD COLUMN parent_occurrence_id VARCHAR(36);

CREATE INDEX ix_catalog_occ_lib_scan ON catalog_occurrences (container_asset_id, last_seen_scan_id);

CREATE INDEX ix_catalog_occ_item_state ON catalog_occurrences (item_id, state);

CREATE TABLE catalog_legacy_mappings (
	legacy_kind VARCHAR(32) NOT NULL,
	legacy_id VARCHAR(36) NOT NULL,
	item_id VARCHAR(36) NOT NULL,
	occurrence_id VARCHAR(36),
	created_at VARCHAR(40) NOT NULL DEFAULT '',
	PRIMARY KEY (legacy_kind, legacy_id),
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(occurrence_id) REFERENCES catalog_occurrences (id) ON DELETE SET NULL
);

CREATE INDEX ix_catalog_legacy_map_item ON catalog_legacy_mappings (item_id);

CREATE TABLE catalog_groups (
	item_id VARCHAR(36) NOT NULL,
	library_id VARCHAR(36) NOT NULL,
	group_kind VARCHAR(32) NOT NULL,
	boundary_key VARCHAR(1024) NOT NULL,
	split_subkey VARCHAR(128) NOT NULL DEFAULT '',
	group_revision VARCHAR(128) NOT NULL DEFAULT '',
	prior_locators_json TEXT NOT NULL DEFAULT '[]',
	PRIMARY KEY (item_id),
	CONSTRAINT uq_catalog_group_boundary UNIQUE (library_id, group_kind, boundary_key, split_subkey),
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(library_id) REFERENCES libraries (id) ON DELETE CASCADE
);

CREATE INDEX ix_catalog_groups_lib_kind ON catalog_groups (library_id, group_kind);

CREATE TABLE catalog_decisions (
	id VARCHAR(36) NOT NULL,
	scope VARCHAR(32) NOT NULL,
	target_key VARCHAR(255) NOT NULL,
	item_id VARCHAR(36),
	actor_id VARCHAR(36),
	action VARCHAR(32) NOT NULL,
	rule_name VARCHAR(64) NOT NULL DEFAULT '',
	evidence_revision VARCHAR(128) NOT NULL DEFAULT '',
	reason TEXT NOT NULL DEFAULT '',
	payload_json TEXT NOT NULL DEFAULT '{}',
	previous_decision_id VARCHAR(36),
	is_current INTEGER NOT NULL DEFAULT 1,
	created_at VARCHAR(40) NOT NULL DEFAULT '',
	PRIMARY KEY (id),
	CONSTRAINT ck_catalog_decision_current CHECK (is_current IN (0, 1)),
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(actor_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE UNIQUE INDEX uq_catalog_decisions_current_target ON catalog_decisions (scope, target_key) WHERE is_current = 1;

CREATE INDEX ix_catalog_decisions_item ON catalog_decisions (item_id, scope);

CREATE TABLE catalog_memberships (
	parent_item_id VARCHAR(36) NOT NULL,
	occurrence_id VARCHAR(36) NOT NULL,
	role VARCHAR(32) NOT NULL,
	sort_order INTEGER NOT NULL DEFAULT 0,
	relationship_id VARCHAR(36),
	decision_id VARCHAR(36),
	state VARCHAR(24) NOT NULL DEFAULT 'active',
	source_revision VARCHAR(128) NOT NULL DEFAULT '',
	anchor_occurrence_id VARCHAR(36),
	anchor_revision VARCHAR(128) NOT NULL DEFAULT '',
	PRIMARY KEY (parent_item_id, occurrence_id, role),
	CONSTRAINT ck_catalog_membership_state CHECK (state IN ('active', 'suggested', 'split', 'ignored', 'missing')),
	FOREIGN KEY(parent_item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(occurrence_id) REFERENCES catalog_occurrences (id) ON DELETE CASCADE,
	FOREIGN KEY(relationship_id) REFERENCES catalog_relationships (id) ON DELETE SET NULL,
	FOREIGN KEY(decision_id) REFERENCES catalog_decisions (id) ON DELETE SET NULL
);

CREATE INDEX ix_catalog_memberships_occ ON catalog_memberships (occurrence_id, role);

CREATE INDEX ix_catalog_memberships_parent_state ON catalog_memberships (parent_item_id, state);

CREATE TABLE catalog_products (
	item_id VARCHAR(36) NOT NULL,
	product_kind VARCHAR(32) NOT NULL,
	local_boundary_key VARCHAR(1024) NOT NULL DEFAULT '',
	profile_revision VARCHAR(128) NOT NULL DEFAULT '1',
	inventory_state VARCHAR(24) NOT NULL DEFAULT 'unknown',
	cover_preview_id VARCHAR(36),
	title_override VARCHAR(255),
	description_override TEXT,
	creator_credits_json TEXT NOT NULL DEFAULT '[]',
	original_publisher VARCHAR(200),
	created_at VARCHAR(40) NOT NULL DEFAULT '',
	updated_at VARCHAR(40) NOT NULL DEFAULT '',
	PRIMARY KEY (item_id),
	CONSTRAINT ck_catalog_product_kind CHECK (product_kind IN ('pack', 'project', 'published_collection', 'standalone')),
	CONSTRAINT ck_catalog_product_inventory CHECK (inventory_state IN ('complete', 'partial', 'excluded', 'unknown')),
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE
);

CREATE INDEX ix_catalog_products_kind ON catalog_products (product_kind);

CREATE TABLE catalog_product_children (
	parent_item_id VARCHAR(36) NOT NULL,
	child_item_id VARCHAR(36) NOT NULL,
	role VARCHAR(32) NOT NULL DEFAULT 'component',
	sort_order INTEGER NOT NULL DEFAULT 0,
	evidence_revision VARCHAR(128) NOT NULL DEFAULT '',
	decision_id VARCHAR(36),
	state VARCHAR(24) NOT NULL DEFAULT 'active',
	PRIMARY KEY (parent_item_id, child_item_id),
	CONSTRAINT ck_catalog_product_child_no_self CHECK (parent_item_id != child_item_id),
	CONSTRAINT ck_catalog_product_child_state CHECK (state IN ('active', 'suggested', 'split', 'ignored', 'missing')),
	FOREIGN KEY(parent_item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(child_item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(decision_id) REFERENCES catalog_decisions (id) ON DELETE SET NULL
);

CREATE INDEX ix_catalog_product_children_child ON catalog_product_children (child_item_id);

CREATE TABLE catalog_product_sources (
	source_id VARCHAR(36) NOT NULL,
	item_id VARCHAR(36) NOT NULL,
	asset_link_id VARCHAR(36),
	provider_key VARCHAR(64) NOT NULL,
	external_id VARCHAR(255),
	canonical_url VARCHAR(2048) NOT NULL DEFAULT '',
	evidence_type VARCHAR(64) NOT NULL DEFAULT 'legacy_unknown',
	evidence_revision VARCHAR(128) NOT NULL DEFAULT '',
	association_state VARCHAR(32) NOT NULL DEFAULT 'suggested',
	fetch_status VARCHAR(32) NOT NULL DEFAULT 'disabled',
	review_decision_id VARCHAR(36),
	last_observed_at VARCHAR(40) NOT NULL DEFAULT '',
	PRIMARY KEY (source_id),
	CONSTRAINT ck_product_source_assoc CHECK (association_state IN ('verified_local', 'confirmed', 'suggested', 'rejected', 'unlinked', 'stale', 'conflict')),
	CONSTRAINT ck_product_source_fetch CHECK (fetch_status IN ('disabled', 'not_fetched', 'fetched', 'unavailable', 'denied', 'rate_limited', 'invalid')),
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(asset_link_id) REFERENCES asset_links (id) ON DELETE SET NULL,
	FOREIGN KEY(review_decision_id) REFERENCES catalog_decisions (id) ON DELETE SET NULL
);

CREATE INDEX ix_catalog_product_sources_item ON catalog_product_sources (item_id, provider_key);

CREATE INDEX ix_catalog_product_sources_ext ON catalog_product_sources (provider_key, external_id);

CREATE TABLE catalog_product_fields (
	item_id VARCHAR(36) NOT NULL,
	source_id VARCHAR(36) NOT NULL,
	field_name VARCHAR(64) NOT NULL,
	ordinal INTEGER NOT NULL DEFAULT 0,
	revision VARCHAR(64) NOT NULL DEFAULT '1',
	value_json TEXT NOT NULL,
	provenance VARCHAR(32) NOT NULL DEFAULT 'legacy_unknown',
	evidence TEXT NOT NULL DEFAULT '',
	status VARCHAR(24) NOT NULL DEFAULT 'active',
	observed_at VARCHAR(40) NOT NULL DEFAULT '',
	expires_at VARCHAR(40),
	PRIMARY KEY (item_id, source_id, field_name, ordinal, revision),
	CONSTRAINT ck_product_field_provenance CHECK (provenance IN ('manual', 'approved_suggestion', 'local_fact', 'listing', 'inferred', 'legacy_unknown')),
	CONSTRAINT ck_product_field_status CHECK (status IN ('active', 'stale', 'revoked', 'superseded')),
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE
);

CREATE INDEX ix_catalog_product_fields_item_field ON catalog_product_fields (item_id, field_name, status);
