-- Frozen SQLite local AI, incremental vector, observation, review, and exact hash schema.
CREATE TABLE inference_hosts (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    name VARCHAR(120) NOT NULL UNIQUE,
    provider VARCHAR(24) NOT NULL,
    endpoint_url VARCHAR(512) NOT NULL,
    secret_ref VARCHAR(128),
    enabled BOOLEAN NOT NULL DEFAULT 1,
    paused BOOLEAN NOT NULL DEFAULT 0,
    enabled_operations_json TEXT NOT NULL DEFAULT '[]',
    models_json TEXT NOT NULL DEFAULT '{}',
    allowed_libraries_json TEXT,
    schedule_mode VARCHAR(16) NOT NULL DEFAULT 'immediate',
    window_timezone VARCHAR(64) NOT NULL DEFAULT 'UTC',
    window_start_hour INTEGER NOT NULL DEFAULT 0,
    window_end_hour INTEGER NOT NULL DEFAULT 24,
    max_active_jobs INTEGER NOT NULL DEFAULT 1,
    per_op_limits_json TEXT NOT NULL DEFAULT '{}',
    max_queue_depth INTEGER NOT NULL DEFAULT 256,
    max_input_bytes INTEGER NOT NULL DEFAULT 4194304,
    max_pixels INTEGER NOT NULL DEFAULT 2073600,
    batch_size INTEGER NOT NULL DEFAULT 1,
    timeout_seconds FLOAT NOT NULL DEFAULT 30.0,
    max_retries INTEGER NOT NULL DEFAULT 2,
    rate_limit_rpm INTEGER NOT NULL DEFAULT 60,
    last_probe_json TEXT,
    last_error TEXT,
    created_at VARCHAR(40) NOT NULL,
    updated_at VARCHAR(40) NOT NULL,
    CONSTRAINT ck_inference_host_provider CHECK (provider IN ('ollama', 'lm_studio', 'mock')),
    CONSTRAINT ck_inference_host_schedule CHECK (schedule_mode IN ('immediate', 'scheduled', 'manual')),
    CONSTRAINT ck_inference_host_window_start CHECK (window_start_hour >= 0 AND window_start_hour <= 23),
    CONSTRAINT ck_inference_host_window_end CHECK (window_end_hour >= 0 AND window_end_hour <= 24)
);

CREATE TABLE ai_library_policies (
    library_id VARCHAR(36) NOT NULL PRIMARY KEY REFERENCES libraries (id) ON DELETE CASCADE,
    allow_inference BOOLEAN NOT NULL DEFAULT 1,
    allow_unreviewed_retrieval BOOLEAN NOT NULL DEFAULT 0,
    updated_at VARCHAR(40) NOT NULL
);

CREATE TABLE catalog_vectors (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    asset_id VARCHAR(36) NOT NULL REFERENCES assets (id) ON DELETE CASCADE,
    modality VARCHAR(16) NOT NULL,
    input_revision VARCHAR(128) NOT NULL,
    preprocessing_revision VARCHAR(32) NOT NULL DEFAULT 'v1',
    provider VARCHAR(32) NOT NULL,
    host_id VARCHAR(36) REFERENCES inference_hosts (id) ON DELETE SET NULL,
    model VARCHAR(128) NOT NULL,
    model_revision VARCHAR(64) NOT NULL DEFAULT 'default',
    dimensions INTEGER NOT NULL,
    vector_json TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT 1,
    created_at VARCHAR(40) NOT NULL,
    CONSTRAINT ck_catalog_vector_modality CHECK (modality IN ('text', 'image')),
    CONSTRAINT ck_catalog_vector_dimensions CHECK (dimensions > 0),
    CONSTRAINT uq_catalog_vector_gen UNIQUE (asset_id, modality, provider, model, model_revision, preprocessing_revision, input_revision)
);

CREATE INDEX ix_catalog_vectors_compat ON catalog_vectors (modality, provider, model, model_revision, dimensions, is_active);
CREATE INDEX ix_catalog_vectors_asset_active ON catalog_vectors (asset_id, modality, is_active);

CREATE TABLE ai_observations (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    asset_id VARCHAR(36) NOT NULL REFERENCES assets (id) ON DELETE CASCADE,
    source_revision VARCHAR(128) NOT NULL,
    modality VARCHAR(16) NOT NULL,
    host_id VARCHAR(36) REFERENCES inference_hosts (id) ON DELETE SET NULL,
    provider VARCHAR(32) NOT NULL,
    model VARCHAR(128) NOT NULL,
    prompt_revision VARCHAR(64) NOT NULL DEFAULT 'v1',
    short_description TEXT NOT NULL DEFAULT '',
    structured_json TEXT NOT NULL DEFAULT '{}',
    confidence FLOAT NOT NULL DEFAULT 0.0,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at VARCHAR(40) NOT NULL,
    CONSTRAINT ck_ai_observation_modality CHECK (modality IN ('vision', 'text')),
    CONSTRAINT ck_ai_observation_status CHECK (status IN ('active', 'rejected', 'stale', 'disabled', 'invalid')),
    CONSTRAINT ck_ai_observation_confidence CHECK (confidence >= 0 AND confidence <= 1)
);

CREATE INDEX ix_ai_observations_asset_status ON ai_observations (asset_id, status);
CREATE INDEX ix_ai_observations_lookup ON ai_observations (asset_id, modality, source_revision, model, prompt_revision);

CREATE TABLE ai_suggestions (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    asset_id VARCHAR(36) NOT NULL REFERENCES assets (id) ON DELETE CASCADE,
    observation_id VARCHAR(36) NOT NULL REFERENCES ai_observations (id) ON DELETE CASCADE,
    field_name VARCHAR(32) NOT NULL,
    proposed_value_json TEXT NOT NULL,
    evidence TEXT NOT NULL,
    confidence FLOAT NOT NULL DEFAULT 0.0,
    host_id VARCHAR(36) REFERENCES inference_hosts (id) ON DELETE SET NULL,
    model VARCHAR(128) NOT NULL,
    source_revision VARCHAR(128) NOT NULL,
    decision VARCHAR(16) NOT NULL DEFAULT 'pending',
    reviewed_by VARCHAR(36) REFERENCES users (id) ON DELETE SET NULL,
    reviewed_at VARCHAR(40),
    created_at VARCHAR(40) NOT NULL,
    CONSTRAINT ck_ai_suggestion_field CHECK (field_name IN ('description', 'category_slug', 'tags')),
    CONSTRAINT ck_ai_suggestion_decision CHECK (decision IN ('pending', 'approved', 'rejected', 'stale')),
    CONSTRAINT ck_ai_suggestion_confidence CHECK (confidence >= 0 AND confidence <= 1),
    CONSTRAINT uq_ai_suggestion_unique UNIQUE (asset_id, field_name, source_revision, proposed_value_json)
);

CREATE INDEX ix_ai_suggestions_decision_asset ON ai_suggestions (decision, asset_id);

CREATE TABLE asset_content_hashes (
    asset_id VARCHAR(36) NOT NULL PRIMARY KEY REFERENCES assets (id) ON DELETE CASCADE,
    source_revision VARCHAR(128) NOT NULL,
    sha256 VARCHAR(64) NOT NULL,
    byte_size BIGINT NOT NULL,
    verified_at VARCHAR(40) NOT NULL
);

CREATE INDEX ix_asset_content_hashes_digest ON asset_content_hashes (sha256, byte_size);

CREATE TABLE inference_jobs (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    host_id VARCHAR(36) NOT NULL REFERENCES inference_hosts (id) ON DELETE CASCADE,
    asset_id VARCHAR(36) NOT NULL REFERENCES assets (id) ON DELETE CASCADE,
    operation VARCHAR(24) NOT NULL,
    input_revision VARCHAR(128) NOT NULL,
    model VARCHAR(128) NOT NULL,
    model_revision VARCHAR(64) NOT NULL DEFAULT 'default',
    prompt_revision VARCHAR(64) NOT NULL DEFAULT 'v1',
    status VARCHAR(16) NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 2,
    trigger_mode VARCHAR(16) NOT NULL DEFAULT 'immediate',
    lease_owner VARCHAR(64),
    lease_expires_at VARCHAR(40),
    last_error TEXT,
    created_at VARCHAR(40) NOT NULL,
    updated_at VARCHAR(40) NOT NULL,
    CONSTRAINT ck_inference_job_op CHECK (operation IN ('text_embed', 'image_embed', 'vision', 'text_generate')),
    CONSTRAINT ck_inference_job_status CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
    CONSTRAINT ck_inference_job_trigger CHECK (trigger_mode IN ('immediate', 'scheduled', 'manual')),
    CONSTRAINT uq_inference_job_key UNIQUE (host_id, asset_id, operation, input_revision, model, model_revision, prompt_revision)
);

CREATE INDEX ix_inference_jobs_host_status ON inference_jobs (host_id, status, created_at);
