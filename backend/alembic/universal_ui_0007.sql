CREATE TABLE smart_collections (
    id TEXT NOT NULL PRIMARY KEY,
    name TEXT NOT NULL,
    slug TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'team',
    project_code TEXT,
    color TEXT NOT NULL DEFAULT '#38bdf8',
    owner_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    query_version TEXT NOT NULL DEFAULT '1',
    definition_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX ix_smart_collections_scope_owner ON smart_collections (scope, owner_id);

CREATE TABLE bulk_change_batches (
    id TEXT NOT NULL PRIMARY KEY,
    user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    action TEXT NOT NULL,
    summary_json TEXT NOT NULL DEFAULT '{}',
    undo_snapshot_json TEXT NOT NULL DEFAULT '{}',
    reverted_at TEXT,
    reverted_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX ix_bulk_change_batches_created_at ON bulk_change_batches (created_at);
