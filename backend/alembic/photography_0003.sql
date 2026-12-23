-- Frozen SQLite photography organization schema.

CREATE TABLE photo_groups (
	id VARCHAR(36) NOT NULL,
	library_id VARCHAR(36) NOT NULL,
	capture_key VARCHAR(1024) NOT NULL,
	folder VARCHAR(1024) NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_photo_group_capture UNIQUE (library_id, capture_key),
	FOREIGN KEY(id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(library_id) REFERENCES libraries (id) ON DELETE CASCADE
);

CREATE INDEX ix_photo_groups_library_id ON photo_groups (library_id);

CREATE TABLE photo_collections (
	group_id VARCHAR(36) NOT NULL,
	collection_id VARCHAR(36) NOT NULL,
	PRIMARY KEY (group_id, collection_id),
	FOREIGN KEY(group_id) REFERENCES photo_groups (id) ON DELETE CASCADE,
	FOREIGN KEY(collection_id) REFERENCES collections (id) ON DELETE CASCADE
);

CREATE TABLE photo_favorites (
	group_id VARCHAR(36) NOT NULL,
	user_id VARCHAR(36) NOT NULL,
	PRIMARY KEY (group_id, user_id),
	FOREIGN KEY(group_id) REFERENCES photo_groups (id) ON DELETE CASCADE,
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE photo_tags (
	group_id VARCHAR(36) NOT NULL,
	tag_id VARCHAR(36) NOT NULL,
	PRIMARY KEY (group_id, tag_id),
	FOREIGN KEY(group_id) REFERENCES photo_groups (id) ON DELETE CASCADE,
	FOREIGN KEY(tag_id) REFERENCES tags (id) ON DELETE CASCADE
);

CREATE TABLE photo_links (
	group_id VARCHAR(36) NOT NULL,
	occurrence_id VARCHAR(36) NOT NULL,
	role VARCHAR(32) NOT NULL,
	relationship_id VARCHAR(36) NOT NULL,
	source_revision VARCHAR(128) NOT NULL,
	anchor_id VARCHAR(36) NOT NULL,
	anchor_revision VARCHAR(128) NOT NULL,
	PRIMARY KEY (group_id, occurrence_id, role),
	FOREIGN KEY(group_id) REFERENCES photo_groups (id) ON DELETE CASCADE,
	FOREIGN KEY(occurrence_id) REFERENCES catalog_occurrences (id) ON DELETE CASCADE,
	UNIQUE (relationship_id),
	FOREIGN KEY(relationship_id) REFERENCES catalog_relationships (id) ON DELETE CASCADE,
	FOREIGN KEY(anchor_id) REFERENCES catalog_occurrences (id) ON DELETE CASCADE
);

CREATE INDEX ix_photo_links_occurrence_role ON photo_links (occurrence_id, role);
