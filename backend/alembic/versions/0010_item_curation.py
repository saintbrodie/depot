"""Move AssetTag, Favorite, CollectionAsset and AssetNote to item_id in one checked cutover."""

from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

from alembic import op

revision = "0010_item_curation"
down_revision = "0009_item_identity"
branch_labels = None
depends_on = None

_MIGRATION_EPOCH = "1970-01-01 00:00:00"


def _assert_all_mapped(bind, table_name: str) -> None:
    unmapped = bind.exec_driver_sql(f"""
        SELECT COUNT(*)
        FROM {table_name} AS src
        LEFT JOIN catalog_legacy_mappings AS m
            ON m.legacy_kind = 'asset' AND m.legacy_id = src.asset_id
        WHERE m.item_id IS NULL
    """).scalar()
    if unmapped:
        raise RuntimeError(f"Aborting 0010_item_curation: {unmapped} unmapped row(s) in {table_name}.")


def upgrade() -> None:
    bind = op.get_bind()

    # Verify every legacy physical curation row has an exact item_id mapping before mutating tables.
    for tbl in ("asset_tags", "favorites", "collection_assets", "asset_notes"):
        _assert_all_mapped(bind, tbl)

    # ---- 1. Rebuild asset_tags and import photo_tags ----
    bind.exec_driver_sql("""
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
        )
    """)
    bind.exec_driver_sql("""
        INSERT INTO asset_tags_new (id, item_id, asset_id, tag_id, added_by, created_at, provenance)
        SELECT src.id, m.item_id, src.asset_id, src.tag_id, src.added_by, src.created_at, 'legacy'
        FROM asset_tags AS src
        JOIN catalog_legacy_mappings AS m
            ON m.legacy_kind = 'asset' AND m.legacy_id = src.asset_id
    """)
    photo_tags = bind.exec_driver_sql(
        "SELECT group_id, tag_id FROM photo_tags ORDER BY group_id, tag_id"
    ).fetchall()
    for group_id, tag_id in photo_tags:
        det_id = str(uuid5(NAMESPACE_URL, f"depot:photo_tag:{group_id}:{tag_id}"))
        bind.exec_driver_sql(
            """
            INSERT INTO asset_tags_new (id, item_id, asset_id, tag_id, added_by, created_at, provenance)
            VALUES (?, ?, NULL, ?, NULL, ?, 'migrated_photo_group')
            """,
            (det_id, group_id, tag_id, _MIGRATION_EPOCH),
        )
    old_at_cnt = bind.exec_driver_sql("SELECT COUNT(*) FROM asset_tags").scalar() or 0
    new_at_cnt = bind.exec_driver_sql("SELECT COUNT(*) FROM asset_tags_new").scalar() or 0
    if new_at_cnt != old_at_cnt + len(photo_tags):
        raise RuntimeError("Aborting 0010_item_curation: asset_tags row count mismatch.")
    bind.exec_driver_sql("DROP TABLE asset_tags")
    bind.exec_driver_sql("ALTER TABLE asset_tags_new RENAME TO asset_tags")
    bind.exec_driver_sql("CREATE INDEX ix_asset_tags_item_id ON asset_tags (item_id)")
    bind.exec_driver_sql("CREATE INDEX ix_asset_tags_asset_id ON asset_tags (asset_id)")
    bind.exec_driver_sql("CREATE INDEX ix_asset_tags_tag_id ON asset_tags (tag_id)")

    # ---- 2. Rebuild favorites and import photo_favorites ----
    bind.exec_driver_sql("""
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
        )
    """)
    bind.exec_driver_sql("""
        INSERT INTO favorites_new (id, user_id, item_id, asset_id, created_at, provenance)
        SELECT src.id, src.user_id, m.item_id, src.asset_id, src.created_at, 'legacy'
        FROM favorites AS src
        JOIN catalog_legacy_mappings AS m
            ON m.legacy_kind = 'asset' AND m.legacy_id = src.asset_id
    """)
    photo_favs = bind.exec_driver_sql(
        "SELECT group_id, user_id FROM photo_favorites ORDER BY group_id, user_id"
    ).fetchall()
    for group_id, user_id in photo_favs:
        det_id = str(uuid5(NAMESPACE_URL, f"depot:photo_favorite:{group_id}:{user_id}"))
        bind.exec_driver_sql(
            """
            INSERT INTO favorites_new (id, user_id, item_id, asset_id, created_at, provenance)
            VALUES (?, ?, ?, NULL, ?, 'migrated_photo_group')
            """,
            (det_id, user_id, group_id, _MIGRATION_EPOCH),
        )
    old_fav_cnt = bind.exec_driver_sql("SELECT COUNT(*) FROM favorites").scalar() or 0
    new_fav_cnt = bind.exec_driver_sql("SELECT COUNT(*) FROM favorites_new").scalar() or 0
    if new_fav_cnt != old_fav_cnt + len(photo_favs):
        raise RuntimeError("Aborting 0010_item_curation: favorites row count mismatch.")
    bind.exec_driver_sql("DROP TABLE favorites")
    bind.exec_driver_sql("ALTER TABLE favorites_new RENAME TO favorites")
    bind.exec_driver_sql("CREATE INDEX ix_favorites_user_id ON favorites (user_id)")
    bind.exec_driver_sql("CREATE INDEX ix_favorites_item_id ON favorites (item_id)")
    bind.exec_driver_sql("CREATE INDEX ix_favorites_asset_id ON favorites (asset_id)")

    # ---- 3. Rebuild collection_assets and import photo_collections ----
    bind.exec_driver_sql("""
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
        )
    """)
    bind.exec_driver_sql("""
        INSERT INTO collection_assets_new (id, collection_id, item_id, asset_id, added_by, created_at, provenance)
        SELECT src.id, src.collection_id, m.item_id, src.asset_id, src.added_by, src.created_at, 'legacy'
        FROM collection_assets AS src
        JOIN catalog_legacy_mappings AS m
            ON m.legacy_kind = 'asset' AND m.legacy_id = src.asset_id
    """)
    photo_cols = bind.exec_driver_sql(
        "SELECT group_id, collection_id FROM photo_collections ORDER BY group_id, collection_id"
    ).fetchall()
    for group_id, collection_id in photo_cols:
        det_id = str(uuid5(NAMESPACE_URL, f"depot:photo_collection:{group_id}:{collection_id}"))
        bind.exec_driver_sql(
            """
            INSERT INTO collection_assets_new (id, collection_id, item_id, asset_id, added_by, created_at, provenance)
            VALUES (?, ?, ?, NULL, NULL, ?, 'migrated_photo_group')
            """,
            (det_id, collection_id, group_id, _MIGRATION_EPOCH),
        )
    old_ca_cnt = bind.exec_driver_sql("SELECT COUNT(*) FROM collection_assets").scalar() or 0
    new_ca_cnt = bind.exec_driver_sql("SELECT COUNT(*) FROM collection_assets_new").scalar() or 0
    if new_ca_cnt != old_ca_cnt + len(photo_cols):
        raise RuntimeError("Aborting 0010_item_curation: collection_assets row count mismatch.")
    bind.exec_driver_sql("DROP TABLE collection_assets")
    bind.exec_driver_sql("ALTER TABLE collection_assets_new RENAME TO collection_assets")
    bind.exec_driver_sql("CREATE INDEX ix_collection_assets_collection_id ON collection_assets (collection_id)")
    bind.exec_driver_sql("CREATE INDEX ix_collection_assets_item_id ON collection_assets (item_id)")
    bind.exec_driver_sql("CREATE INDEX ix_collection_assets_asset_id ON collection_assets (asset_id)")

    # ---- 4. Rebuild asset_notes ----
    bind.exec_driver_sql("""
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
        )
    """)
    bind.exec_driver_sql("""
        INSERT INTO asset_notes_new (id, item_id, asset_id, user_id, content, visibility, created_at, updated_at)
        SELECT src.id, m.item_id, src.asset_id, src.user_id, src.content, src.visibility, src.created_at, src.updated_at
        FROM asset_notes AS src
        JOIN catalog_legacy_mappings AS m
            ON m.legacy_kind = 'asset' AND m.legacy_id = src.asset_id
    """)
    old_an_cnt = bind.exec_driver_sql("SELECT COUNT(*) FROM asset_notes").scalar() or 0
    new_an_cnt = bind.exec_driver_sql("SELECT COUNT(*) FROM asset_notes_new").scalar() or 0
    if new_an_cnt != old_an_cnt:
        raise RuntimeError("Aborting 0010_item_curation: asset_notes row count mismatch.")
    bind.exec_driver_sql("DROP TABLE asset_notes")
    bind.exec_driver_sql("ALTER TABLE asset_notes_new RENAME TO asset_notes")
    bind.exec_driver_sql("CREATE INDEX ix_asset_notes_item_id ON asset_notes (item_id)")
    bind.exec_driver_sql("CREATE INDEX ix_asset_notes_asset_id ON asset_notes (asset_id)")


def downgrade() -> None:
    raise RuntimeError("Restore a validated catalog backup to roll back this migration.")
