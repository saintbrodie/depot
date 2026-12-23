-- Frozen SQLite catalog foundation schema.

CREATE TABLE catalog_items (
	id VARCHAR(36) NOT NULL,
	library_id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36),
	kind VARCHAR(48) NOT NULL,
	format VARCHAR(64) NOT NULL,
	handler_id VARCHAR(64) NOT NULL,
	handler_revision VARCHAR(32) NOT NULL,
	capability_json TEXT NOT NULL,
	technical_json TEXT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(library_id) REFERENCES libraries (id) ON DELETE CASCADE,
	UNIQUE (asset_id),
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE
);

CREATE INDEX ix_catalog_items_format ON catalog_items (format);

CREATE INDEX ix_catalog_items_kind ON catalog_items (kind);

CREATE INDEX ix_catalog_items_library_id ON catalog_items (library_id);

CREATE TABLE catalog_library_grants (
	library_id VARCHAR(36) NOT NULL,
	user_id VARCHAR(36) NOT NULL,
	operation VARCHAR(24) NOT NULL,
	PRIMARY KEY (library_id, user_id, operation),
	FOREIGN KEY(library_id) REFERENCES libraries (id) ON DELETE CASCADE,
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE catalog_library_policies (
	library_id VARCHAR(36) NOT NULL,
	revision VARCHAR(64) NOT NULL,
	PRIMARY KEY (library_id),
	FOREIGN KEY(library_id) REFERENCES libraries (id) ON DELETE CASCADE
);

CREATE TABLE catalog_scan_coverage (
	id VARCHAR(36) NOT NULL,
	library_id VARCHAR(36) NOT NULL,
	handler_id VARCHAR(64) NOT NULL,
	status VARCHAR(16) NOT NULL,
	coverage_json TEXT NOT NULL,
	finished_at VARCHAR(40) NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_catalog_scan_status CHECK (status IN ('complete', 'partial', 'offline', 'failed', 'cancelled')),
	FOREIGN KEY(library_id) REFERENCES libraries (id) ON DELETE CASCADE
);

CREATE INDEX ix_catalog_scan_library_finished ON catalog_scan_coverage (library_id, finished_at);

CREATE TABLE catalog_applications (
	item_id VARCHAR(36) NOT NULL,
	application VARCHAR(96) NOT NULL,
	version VARCHAR(48) NOT NULL,
	evidence TEXT NOT NULL,
	PRIMARY KEY (item_id, application, version),
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE
);

CREATE TABLE catalog_occurrences (
	id VARCHAR(36) NOT NULL,
	item_id VARCHAR(36) NOT NULL,
	container_asset_id VARCHAR(36) NOT NULL,
	version_id VARCHAR(36),
	member_key VARCHAR(1024) NOT NULL,
	source_revision VARCHAR(128) NOT NULL,
	owner VARCHAR(255),
	license_reference TEXT,
	license_status VARCHAR(24) NOT NULL,
	provenance_json TEXT NOT NULL,
	policy_revision VARCHAR(64) NOT NULL,
	allowed_operations_json TEXT,
	PRIMARY KEY (id),
	CONSTRAINT uq_catalog_occurrence_locator UNIQUE (container_asset_id, member_key),
	CONSTRAINT ck_catalog_license_status CHECK (license_status IN ('unknown', 'known', 'restricted')),
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(container_asset_id) REFERENCES assets (id) ON DELETE CASCADE,
	FOREIGN KEY(version_id) REFERENCES asset_versions (id) ON DELETE CASCADE
);

CREATE INDEX ix_catalog_occurrences_item_id ON catalog_occurrences (item_id);

CREATE TABLE catalog_relationships (
	id VARCHAR(36) NOT NULL,
	parent_id VARCHAR(36) NOT NULL,
	occurrence_id VARCHAR(36) NOT NULL,
	role VARCHAR(32) NOT NULL,
	method VARCHAR(48) NOT NULL,
	evidence TEXT NOT NULL,
	evidence_revision VARCHAR(128) NOT NULL,
	confidence FLOAT NOT NULL,
	decision VARCHAR(16) NOT NULL,
	reviewed_by VARCHAR(36),
	allowed_operations_json TEXT,
	PRIMARY KEY (id),
	CONSTRAINT uq_catalog_relationship UNIQUE (parent_id, occurrence_id, role, evidence_revision),
	CONSTRAINT ck_catalog_relationship_decision CHECK (decision IN ('suggested', 'accepted', 'rejected')),
	CONSTRAINT ck_catalog_relationship_confidence CHECK (confidence >= 0 AND confidence <= 1),
	FOREIGN KEY(parent_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(occurrence_id) REFERENCES catalog_occurrences (id) ON DELETE CASCADE,
	FOREIGN KEY(reviewed_by) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX ix_catalog_relationships_occurrence_id ON catalog_relationships (occurrence_id);

CREATE INDEX ix_catalog_relationships_parent_id ON catalog_relationships (parent_id);
