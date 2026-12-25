-- Frozen SQLite schema for Phase 4A (0012_item_search):
-- Item-keyed FTS5 index, catalog generation metadata for cursor binding, and maintained folder prefix index.

CREATE TABLE catalog_search_meta (
	key VARCHAR(64) NOT NULL,
	value_text TEXT NOT NULL DEFAULT '',
	updated_at VARCHAR(40) NOT NULL DEFAULT '',
	PRIMARY KEY (key)
);

CREATE TABLE catalog_folder_index (
	library_id VARCHAR(36) NOT NULL,
	folder_path VARCHAR(1024) NOT NULL,
	parent_folder VARCHAR(1024) NOT NULL DEFAULT '',
	depth INTEGER NOT NULL DEFAULT 0,
	direct_item_count INTEGER NOT NULL DEFAULT 0,
	updated_at VARCHAR(40) NOT NULL DEFAULT '',
	PRIMARY KEY (library_id, folder_path),
	FOREIGN KEY(library_id) REFERENCES libraries (id) ON DELETE CASCADE
);

CREATE INDEX ix_catalog_folder_index_parent ON catalog_folder_index (library_id, parent_folder);

CREATE INDEX ix_catalog_folder_index_depth ON catalog_folder_index (library_id, depth, folder_path);

CREATE VIRTUAL TABLE items_fts USING fts5(
    item_id UNINDEXED,
    library_id UNINDEXED,
    title,
    original_name,
    description,
    publisher,
    creator_credits,
    category_name,
    subcategory,
    tags_text,
    filenames_text,
    technical_text,
    notes_text,
    tokenize='unicode61 remove_diacritics 2'
);
