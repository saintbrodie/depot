-- Frozen SQLite schema for Phase 5 (0013_inference_policy):
-- Per-library explicit processing mode, policy revision, input scope, refill cursor,
-- job retry scheduling/source-revision binding, and host capability probe tracking.

ALTER TABLE ai_library_policies ADD COLUMN processing_mode VARCHAR(16) NOT NULL DEFAULT 'off';
ALTER TABLE ai_library_policies ADD COLUMN policy_revision INTEGER NOT NULL DEFAULT 1;
ALTER TABLE ai_library_policies ADD COLUMN input_scope_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE ai_library_policies ADD COLUMN allow_query_embedding BOOLEAN NOT NULL DEFAULT 0;
ALTER TABLE ai_library_policies ADD COLUMN last_refill_asset_path VARCHAR(1024);

ALTER TABLE inference_jobs ADD COLUMN next_retry_at VARCHAR(40);
ALTER TABLE inference_jobs ADD COLUMN policy_revision INTEGER NOT NULL DEFAULT 1;
ALTER TABLE inference_jobs ADD COLUMN source_revision VARCHAR(128) NOT NULL DEFAULT '';

CREATE INDEX ix_inference_jobs_due ON inference_jobs (host_id, status, next_retry_at, created_at);

ALTER TABLE inference_hosts ADD COLUMN last_probe_at VARCHAR(40);
ALTER TABLE inference_hosts ADD COLUMN capabilities_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE inference_hosts ADD COLUMN consecutive_failures INTEGER NOT NULL DEFAULT 0;
