-- Frozen SQLite schema for 0010_item_curation (checked SQLite table rebuild moving curation to item_id).

CREATE TABLE asset_tags_new (
	id VARCHAR(36) NOT NULL,
	item_id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36),
	tag_id VARCHAR(36) NOT NULL,
	added_by VARCHAR(36),
	created_at DATETIME NOT NULL,
	provenance VARCHAR(32) NOT NULL DEFAULT 'legacy',
	PRIMARY KEY (id),
	CONSTRAINT uq_asset_tag_item UNIQUE (item_id, tag_id),
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE,
	FOREIGN KEY(tag_id) REFERENCES tags (id) ON DELETE CASCADE
);

DROP TABLE asset_tags;
ALTER TABLE asset_tags_new RENAME TO asset_tags;

CREATE INDEX ix_asset_tags_item_id ON asset_tags (item_id);
CREATE INDEX ix_asset_tags_asset_id ON asset_tags (asset_id);
CREATE INDEX ix_asset_tags_tag_id ON asset_tags (tag_id);

CREATE TABLE favorites_new (
	id VARCHAR(36) NOT NULL,
	user_id VARCHAR(36) NOT NULL,
	item_id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36),
	created_at DATETIME NOT NULL,
	provenance VARCHAR(32) NOT NULL DEFAULT 'legacy',
	PRIMARY KEY (id),
	CONSTRAINT uq_favorite_user_item UNIQUE (user_id, item_id),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE
);

DROP TABLE favorites;
ALTER TABLE favorites_new RENAME TO favorites;

CREATE INDEX ix_favorites_user_id ON favorites (user_id);
CREATE INDEX ix_favorites_item_id ON favorites (item_id);
CREATE INDEX ix_favorites_asset_id ON favorites (asset_id);

CREATE TABLE collection_assets_new (
	id VARCHAR(36) NOT NULL,
	collection_id VARCHAR(36) NOT NULL,
	item_id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36),
	added_by VARCHAR(36),
	created_at DATETIME NOT NULL,
	provenance VARCHAR(32) NOT NULL DEFAULT 'legacy',
	PRIMARY KEY (id),
	CONSTRAINT uq_collection_item UNIQUE (collection_id, item_id),
	FOREIGN KEY(collection_id) REFERENCES collections (id) ON DELETE CASCADE,
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE
);

DROP TABLE collection_assets;
ALTER TABLE collection_assets_new RENAME TO collection_assets;

CREATE INDEX ix_collection_assets_collection_id ON collection_assets (collection_id);
CREATE INDEX ix_collection_assets_item_id ON collection_assets (item_id);
CREATE INDEX ix_collection_assets_asset_id ON collection_assets (asset_id);

CREATE TABLE asset_notes_new (
	id VARCHAR(36) NOT NULL,
	item_id VARCHAR(36) NOT NULL,
	asset_id VARCHAR(36),
	user_id VARCHAR(36),
	content TEXT NOT NULL,
	visibility VARCHAR(24) NOT NULL,
	created_at DATETIME NOT NULL,
	updated_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(item_id) REFERENCES catalog_items (id) ON DELETE CASCADE,
	FOREIGN KEY(asset_id) REFERENCES assets (id) ON DELETE CASCADE,
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE SET NULL
);

DROP TABLE asset_notes;
ALTER TABLE asset_notes_new RENAME TO asset_notes;

CREATE INDEX ix_asset_notes_item_id ON asset_notes (item_id);
CREATE INDEX ix_asset_notes_asset_id ON asset_notes (asset_id);
