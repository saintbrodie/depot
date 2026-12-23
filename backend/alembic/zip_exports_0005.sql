-- Frozen SQLite private ZIP export request schema.
CREATE TABLE zip_export_requests (
    job_id VARCHAR(36) NOT NULL PRIMARY KEY REFERENCES background_jobs (id) ON DELETE CASCADE,
    request_key VARCHAR(64) NOT NULL UNIQUE,
    asset_id VARCHAR(36) NOT NULL REFERENCES assets (id) ON DELETE CASCADE,
    token_id VARCHAR(36),
    source_revision VARCHAR(64) NOT NULL,
    selected_ids_json TEXT NOT NULL
);
