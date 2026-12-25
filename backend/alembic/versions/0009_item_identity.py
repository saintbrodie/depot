"""Add item identity mappings, groups, decisions, memberships, and product profiles."""

import json
import sqlite3
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from alembic import op

revision = "0009_item_identity"
down_revision = "0008_catalog_performance"
branch_labels = None
depends_on = None


def _exec_sql_file(bind, filename: str) -> None:
    ddl = Path(__file__).resolve().parents[1] / filename
    statement = ""
    for line in ddl.read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            bind.exec_driver_sql(statement)
            statement = ""
    if statement.strip():
        raise RuntimeError(f"Incomplete migration SQL in {filename}.")


def upgrade() -> None:
    bind = op.get_bind()
    _exec_sql_file(bind, "item_identity_0009.sql")

    # 1. Ensure every existing physical Asset has a CatalogItem (joining on asset_id first)
    #    and a root CatalogOccurrence (member_key = '').
    bind.exec_driver_sql("""
        INSERT INTO catalog_items
            (id, library_id, asset_id, kind, format, handler_id, handler_revision, capability_json, technical_json)
        SELECT a.id, a.library_id, a.id, 'package', a.package_format,
            CASE WHEN l.library_type = 'unreal' THEN 'unreal' ELSE 'legacy' END,
            '1', '{"cataloging":"available","native_export":"unsupported"}', '{}'
        FROM assets AS a
        JOIN libraries AS l ON l.id = a.library_id
        LEFT JOIN catalog_items AS ci ON ci.asset_id = a.id
        WHERE ci.id IS NULL
    """)
    bind.exec_driver_sql("""
        INSERT INTO catalog_occurrences
            (id, item_id, container_asset_id, member_key, source_revision, license_status,
             provenance_json, policy_revision, state)
        SELECT ci.id, ci.id, a.id, '', coalesce(a.content_fingerprint, ''), 'unknown', '{}', 'legacy',
            coalesce(a.availability_status, 'available')
        FROM assets AS a
        JOIN catalog_items AS ci ON ci.asset_id = a.id
        LEFT JOIN catalog_occurrences AS occ
            ON occ.container_asset_id = a.id AND occ.member_key = ''
        WHERE occ.id IS NULL
    """)
    bind.exec_driver_sql("""
        UPDATE catalog_occurrences
        SET state = coalesce(
            (SELECT a.availability_status FROM assets AS a WHERE a.id = catalog_occurrences.container_asset_id),
            'available'
        )
        WHERE member_key = ''
    """)

    # 2. Populate catalog_legacy_mappings deterministically for assets, photo_groups, and ZIP members.
    bind.exec_driver_sql("""
        INSERT OR IGNORE INTO catalog_legacy_mappings (legacy_kind, legacy_id, item_id, occurrence_id, created_at)
        SELECT 'asset', a.id, ci.id, occ.id, coalesce(a.created_at, '')
        FROM assets AS a
        JOIN catalog_items AS ci ON ci.asset_id = a.id
        LEFT JOIN catalog_occurrences AS occ ON occ.container_asset_id = a.id AND occ.member_key = ''
    """)
    bind.exec_driver_sql("""
        INSERT OR IGNORE INTO catalog_legacy_mappings (legacy_kind, legacy_id, item_id, occurrence_id, created_at)
        SELECT 'photo_group', pg.id, pg.id, NULL, ''
        FROM photo_groups AS pg
        JOIN catalog_items AS ci ON ci.id = pg.id
    """)
    bind.exec_driver_sql("""
        INSERT OR IGNORE INTO catalog_legacy_mappings (legacy_kind, legacy_id, item_id, occurrence_id, created_at)
        SELECT 'zip_member', occ.id, occ.item_id, occ.id, ''
        FROM catalog_occurrences AS occ
        WHERE occ.member_key != ''
    """)

    # 3. Backfill catalog_groups and catalog_memberships from photo_groups and photo_links.
    bind.exec_driver_sql("""
        INSERT OR IGNORE INTO catalog_groups
            (item_id, library_id, group_kind, boundary_key, split_subkey, group_revision, prior_locators_json)
        SELECT pg.id, pg.library_id, 'photo_group', pg.capture_key, '', '', '[]'
        FROM photo_groups AS pg
        JOIN catalog_items AS ci ON ci.id = pg.id
    """)
    bind.exec_driver_sql("""
        INSERT OR IGNORE INTO catalog_memberships
            (parent_item_id, occurrence_id, role, sort_order, relationship_id, decision_id,
             state, source_revision, anchor_occurrence_id, anchor_revision)
        SELECT pl.group_id, pl.occurrence_id, pl.role, 0, pl.relationship_id, NULL,
            CASE WHEN cr.decision = 'accepted' THEN 'active'
                 WHEN cr.decision = 'rejected' THEN 'ignored'
                 ELSE 'suggested' END,
            coalesce(pl.source_revision, ''),
            pl.anchor_id,
            coalesce(pl.anchor_revision, '')
        FROM photo_links AS pl
        JOIN catalog_items AS ci ON ci.id = pl.group_id
        JOIN catalog_occurrences AS occ ON occ.id = pl.occurrence_id
        LEFT JOIN catalog_relationships AS cr ON cr.id = pl.relationship_id
    """)

    # 4. Backfill catalog_products from existing cataloged assets (offline, no provider calls).
    bind.exec_driver_sql("""
        INSERT OR IGNORE INTO catalog_products
            (item_id, product_kind, local_boundary_key, profile_revision, inventory_state,
             original_publisher, created_at, updated_at)
        SELECT ci.id,
            CASE
                WHEN a.package_format IN ('uproject', 'uplugin', 'aep', 'aet', 'aepx', 'prproj', 'drp', 'blend', 'unity_project', 'godot_project')
                    THEN 'project'
                WHEN a.package_format IN ('extracted_folder', 'vaultcache', 'pbr_material', 'webfont_kit', '3d_pack', 'zip', '7z', 'rar', 'multipart_7z', 'multipart_zip', 'multipart_rar')
                    OR ci.kind IN ('package', 'motion_project', 'video_project', 'material_project')
                    THEN 'pack'
                ELSE 'standalone'
            END,
            a.relative_path,
            '1',
            CASE WHEN a.availability_status = 'available' THEN 'unknown' ELSE 'partial' END,
            a.publisher,
            coalesce(a.created_at, ''),
            coalesce(a.updated_at, '')
        FROM assets AS a
        JOIN catalog_items AS ci ON ci.asset_id = a.id
    """)

    # 5. Backfill catalog_product_sources from asset_links (preserving IDs; fab_search_match -> suggested).
    links = bind.exec_driver_sql("""
        SELECT al.id, ci.id, al.marketplace, al.normalized_url, al.url, al.source_file,
               al.created_at, al.last_checked_at
        FROM asset_links AS al
        JOIN catalog_items AS ci ON ci.asset_id = al.asset_id
        ORDER BY al.id
    """).fetchall()
    for link_id, item_id, marketplace, norm_url, raw_url, source_file, created_at, last_checked in links:
        src_file = source_file or ""
        if src_file == "fab_search_match":
            assoc_state = "suggested"
            ev_type = "fab_search_match"
        elif src_file.lower().endswith((".uplugin", ".uproject", "manifest")):
            assoc_state = "verified_local"
            ev_type = "local_descriptor"
        elif src_file.lower().endswith((".url", ".webloc")):
            assoc_state = "suggested"
            ev_type = "local_shortcut"
        else:
            assoc_state = "suggested"
            ev_type = "legacy_unknown"

        ext_id = None
        canonical = norm_url or raw_url or ""
        if marketplace == "fab" and "/listings/" in canonical:
            tail = canonical.split("/listings/", 1)[1].split("/", 1)[0].split("?", 1)[0]
            if len(tail) == 36:
                ext_id = tail.lower()

        source_id = str(uuid5(NAMESPACE_URL, f"depot:product-source:link:{link_id}"))
        bind.exec_driver_sql(
            """
            INSERT OR IGNORE INTO catalog_product_sources
                (source_id, item_id, asset_link_id, provider_key, external_id, canonical_url,
                 evidence_type, evidence_revision, association_state, fetch_status, last_observed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'disabled', ?)
            """,
            (
                source_id,
                item_id,
                link_id,
                marketplace or "other",
                ext_id,
                canonical,
                ev_type,
                "legacy-0009",
                assoc_state,
                str(last_checked or created_at or ""),
            ),
        )

    # 6. Backfill catalog_product_fields for existing titles, descriptions, and publishers.
    #    Mark manual override fields as 'manual' and uncertain imported fields as 'legacy_unknown'.
    assets = bind.exec_driver_sql("""
        SELECT ci.id, a.title, a.description, a.publisher, a.manual_override_fields_json, a.updated_at
        FROM assets AS a
        JOIN catalog_items AS ci ON ci.asset_id = a.id
        ORDER BY ci.id
    """).fetchall()
    for item_id, title, desc, publisher, overrides_json, updated_at in assets:
        try:
            overrides = set(json.loads(overrides_json or "[]"))
        except (TypeError, ValueError):
            overrides = set()
        obs_at = str(updated_at or "")
        for field_name, override_key, value in (
            ("title", "title", title),
            ("description", "description", desc),
            ("publisher", "publisher", publisher),
        ):
            if not value:
                continue
            is_manual = override_key in overrides
            prov = "manual" if is_manual else "legacy_unknown"
            src = "manual" if is_manual else "legacy_unknown"
            bind.exec_driver_sql(
                """
                INSERT OR IGNORE INTO catalog_product_fields
                    (item_id, source_id, field_name, ordinal, revision, value_json,
                     provenance, evidence, status, observed_at, expires_at)
                VALUES (?, ?, ?, 0, '1', ?, ?, ?, 'active', ?, NULL)
                """,
                (
                    item_id,
                    src,
                    field_name,
                    json.dumps(value, ensure_ascii=False),
                    prov,
                    "Manual override" if is_manual else "Imported from pre-0009 catalog",
                    obs_at,
                ),
            )


def downgrade() -> None:
    raise RuntimeError("Restore a validated catalog backup to roll back this migration.")
