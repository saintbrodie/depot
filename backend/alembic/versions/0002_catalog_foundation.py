"""Add catalog identity, per-source rights, relationships and scan coverage."""

import sqlite3
from pathlib import Path

from alembic import op

revision = "0002_catalog_foundation"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    ddl = Path(__file__).resolve().parents[1] / "catalog_0002.sql"
    statement = ""
    for line in ddl.read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            bind.exec_driver_sql(statement)
            statement = ""
    if statement.strip():
        raise RuntimeError("Incomplete catalog migration SQL.")

    bind.exec_driver_sql("""
        INSERT INTO catalog_items
            (id, library_id, asset_id, kind, format, handler_id, handler_revision, capability_json, technical_json)
        SELECT a.id, a.library_id, a.id, 'package', a.package_format,
            CASE WHEN l.library_type = 'unreal' THEN 'unreal' ELSE 'legacy' END,
            '1', '{"cataloging":"available","native_export":"unsupported"}', '{}'
        FROM assets AS a JOIN libraries AS l ON l.id = a.library_id
    """)
    bind.exec_driver_sql("""
        INSERT INTO catalog_occurrences
            (id, item_id, container_asset_id, member_key, source_revision, license_status,
             provenance_json, policy_revision)
        SELECT id, id, id, '', coalesce(content_fingerprint, ''), 'unknown', '{}', 'legacy'
        FROM assets
    """)
    bind.exec_driver_sql("""
        INSERT INTO catalog_applications (item_id, application, version, evidence)
        SELECT id, 'unreal', '', 'Legacy Unreal library'
        FROM catalog_items WHERE handler_id = 'unreal'
    """)


def downgrade() -> None:
    raise RuntimeError("Restore a validated catalog backup to roll back this migration.")
