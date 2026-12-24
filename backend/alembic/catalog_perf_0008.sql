CREATE INDEX ix_assets_lib_rel_lower ON assets (library_id, lower(relative_path));

CREATE INDEX ix_asset_versions_asset_rel_lower ON asset_versions (asset_id, lower(relative_path));

CREATE INDEX ix_asset_versions_rel_lower ON asset_versions (lower(relative_path), asset_id);

CREATE INDEX ix_catalog_occ_root_rights ON catalog_occurrences (member_key, license_status, allowed_operations_json, container_asset_id);

CREATE INDEX ix_catalog_items_asset_kind ON catalog_items (asset_id, kind);

CREATE INDEX ix_assets_lib_indexed_at ON assets (library_id, indexed_at DESC);
