"""Add item-keyed FTS5 index, catalog generation counter, and folder prefix index.

Revision ID: 0012_item_search
Revises: 0011_delivery_snapshots
Create Date: 2026-12-25 22:15:00
"""

from __future__ import annotations

from datetime import datetime, timezone

from alembic import op
from sqlalchemy import text

revision = "0012_item_search"
down_revision = "0011_delivery_snapshots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    now_iso = datetime.now(timezone.utc).isoformat()

    op.execute(text("""
CREATE TABLE catalog_search_meta (
	key VARCHAR(64) NOT NULL,
	value_text TEXT NOT NULL DEFAULT '',
	updated_at VARCHAR(40) NOT NULL DEFAULT '',
	PRIMARY KEY (key)
)
"""))

    op.execute(text("""
CREATE TABLE catalog_folder_index (
	library_id VARCHAR(36) NOT NULL,
	folder_path VARCHAR(1024) NOT NULL,
	parent_folder VARCHAR(1024) NOT NULL DEFAULT '',
	depth INTEGER NOT NULL DEFAULT 0,
	direct_item_count INTEGER NOT NULL DEFAULT 0,
	updated_at VARCHAR(40) NOT NULL DEFAULT '',
	PRIMARY KEY (library_id, folder_path),
	FOREIGN KEY(library_id) REFERENCES libraries (id) ON DELETE CASCADE
)
"""))
    op.execute(text("CREATE INDEX ix_catalog_folder_index_parent ON catalog_folder_index (library_id, parent_folder)"))
    op.execute(text("CREATE INDEX ix_catalog_folder_index_depth ON catalog_folder_index (library_id, depth, folder_path)"))

    op.execute(text("""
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
)
"""))

    # Seed catalog generation counter offline
    bind.execute(
        text(
            "INSERT OR IGNORE INTO catalog_search_meta (key, value_text, updated_at) "
            "VALUES ('catalog_generation', '1', :now)"
        ),
        {"now": now_iso},
    )

    # Backfill items_fts offline from existing catalog_items, assets, catalog_products, tags, and team notes
    bind.execute(text("""
INSERT INTO items_fts (
    item_id, library_id, title, original_name, description, publisher,
    creator_credits, category_name, subcategory, tags_text, filenames_text,
    technical_text, notes_text
)
SELECT
    ci.id,
    ci.library_id,
    COALESCE(cp.title_override, a.title, cg.boundary_key, ci.id),
    COALESCE(a.original_name, cg.boundary_key, ''),
    COALESCE(cp.description_override, a.description, ''),
    COALESCE(cp.original_publisher, a.publisher, ''),
    COALESCE(cp.creator_credits_json, ''),
    COALESCE((SELECT c.name FROM categories c WHERE c.id = a.category_id), ''),
    COALESCE(a.subcategory, ''),
    COALESCE((SELECT GROUP_CONCAT(t.name, ' ') FROM asset_tags at JOIN tags t ON t.id = at.tag_id WHERE at.item_id = ci.id), ''),
    COALESCE(a.relative_path, cg.boundary_key, ''),
    TRIM(COALESCE(ci.kind, '') || ' ' || COALESCE(ci.format, '') || ' ' || COALESCE(a.package_format, '') || ' ' || COALESCE(a.ue_versions_json, '')),
    COALESCE((SELECT GROUP_CONCAT(an.content, ' ') FROM asset_notes an WHERE an.item_id = ci.id AND an.visibility = 'team'), '')
FROM catalog_items ci
LEFT JOIN assets a ON a.id = ci.asset_id
LEFT JOIN catalog_products cp ON cp.item_id = ci.id
LEFT JOIN catalog_groups cg ON cg.item_id = ci.id
"""))

    # Backfill catalog_folder_index offline from existing assets
    rows = bind.execute(text("SELECT library_id, relative_path FROM assets")).all()
    folder_counts: dict[tuple[str, str], int] = {}
    for lib_id, rel in rows:
        if not rel or "/" not in rel:
            continue
        folder = rel.rsplit("/", 1)[0]
        folder_counts[(lib_id, folder)] = folder_counts.get((lib_id, folder), 0) + 1
        # Ensure ancestor folders exist in the prefix index with 0 direct count if absent
        parts = folder.split("/")
        for depth in range(1, len(parts)):
            anc = "/".join(parts[:depth])
            folder_counts.setdefault((lib_id, anc), 0)

    for (lib_id, folder), count in sorted(folder_counts.items()):
        parent = folder.rsplit("/", 1)[0] if "/" in folder else ""
        depth = folder.count("/") + 1
        bind.execute(
            text(
                "INSERT OR REPLACE INTO catalog_folder_index "
                "(library_id, folder_path, parent_folder, depth, direct_item_count, updated_at) "
                "VALUES (:lid, :fp, :pf, :d, :cnt, :now)"
            ),
            {"lid": lib_id, "fp": folder, "pf": parent, "d": depth, "cnt": count, "now": now_iso},
        )


def downgrade() -> None:
    raise RuntimeError("Only forward catalog upgrades are allowed. Restore a verified backup for recovery.")
