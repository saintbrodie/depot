-- Frozen SQLite ordinary delivery schema.
CREATE TABLE folder_delivery_manifests (
    asset_id VARCHAR(36) NOT NULL PRIMARY KEY REFERENCES assets (id) ON DELETE CASCADE,
    revision VARCHAR(36) NOT NULL,
    relationship_ids_json TEXT NOT NULL
);
