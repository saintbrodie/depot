"""Add explicit local AI consent/processing mode, input scope, retry scheduling, and host probe capabilities.

Revision ID: 0013_inference_policy
Revises: 0012_item_search
Create Date: 2026-12-25 23:00:00
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "0013_inference_policy"
down_revision = "0012_item_search"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()

    op.execute(text("ALTER TABLE ai_library_policies ADD COLUMN processing_mode VARCHAR(16) NOT NULL DEFAULT 'off'"))
    op.execute(text("ALTER TABLE ai_library_policies ADD COLUMN policy_revision INTEGER NOT NULL DEFAULT 1"))
    op.execute(text("ALTER TABLE ai_library_policies ADD COLUMN input_scope_json TEXT NOT NULL DEFAULT '{}'"))
    op.execute(text("ALTER TABLE ai_library_policies ADD COLUMN allow_query_embedding BOOLEAN NOT NULL DEFAULT 0"))
    op.execute(text("ALTER TABLE ai_library_policies ADD COLUMN last_refill_asset_path VARCHAR(1024)"))

    op.execute(text("ALTER TABLE inference_jobs ADD COLUMN next_retry_at VARCHAR(40)"))
    op.execute(text("ALTER TABLE inference_jobs ADD COLUMN policy_revision INTEGER NOT NULL DEFAULT 1"))
    op.execute(text("ALTER TABLE inference_jobs ADD COLUMN source_revision VARCHAR(128) NOT NULL DEFAULT ''"))
    op.execute(text("CREATE INDEX ix_inference_jobs_due ON inference_jobs (host_id, status, next_retry_at, created_at)"))

    op.execute(text("ALTER TABLE inference_hosts ADD COLUMN last_probe_at VARCHAR(40)"))
    op.execute(text("ALTER TABLE inference_hosts ADD COLUMN capabilities_json TEXT NOT NULL DEFAULT '{}'"))
    op.execute(text("ALTER TABLE inference_hosts ADD COLUMN consecutive_failures INTEGER NOT NULL DEFAULT 0"))

    # Safely migrate any pre-existing enabled library policies to 'manual' (never auto-enabling background sends)
    bind.execute(text(
        "UPDATE ai_library_policies SET processing_mode = CASE WHEN allow_inference = 1 THEN 'manual' ELSE 'off' END"
    ))
    # Backfill source_revision on existing jobs from current asset fingerprints offline
    bind.execute(text(
        "UPDATE inference_jobs SET source_revision = COALESCE("
        "(SELECT a.content_fingerprint FROM assets a WHERE a.id = inference_jobs.asset_id), '')"
    ))


def downgrade() -> None:
    raise RuntimeError("Forward-only catalog migration; restore a verified backup instead.")
