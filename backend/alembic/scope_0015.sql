CREATE TABLE library_scope_history (
    id INTEGER PRIMARY KEY,
    library_id VARCHAR(36) NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    actor_id VARCHAR(36) REFERENCES users(id) ON DELETE SET NULL,
    library_type VARCHAR(64) NOT NULL,
    config_json TEXT NOT NULL,
    changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX ix_library_scope_history_library ON library_scope_history(library_id, id);

CREATE TABLE library_scope_visibility (
    asset_id VARCHAR(36) PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    library_id VARCHAR(36) NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    scope_revision INTEGER NOT NULL DEFAULT 0,
    visible INTEGER NOT NULL CHECK (visible IN (0, 1))
);
CREATE INDEX ix_scope_visibility_library ON library_scope_visibility(library_id);
CREATE TRIGGER invalidate_reviewed_scope AFTER INSERT ON library_scope_history
BEGIN
    DELETE FROM library_scope_visibility WHERE library_id = NEW.library_id;
END;
CREATE TRIGGER invalidate_library_scope AFTER UPDATE OF discovery_config_json, library_type ON libraries
WHEN NEW.discovery_config_json IS NOT OLD.discovery_config_json OR NEW.library_type IS NOT OLD.library_type
BEGIN
    DELETE FROM library_scope_visibility WHERE library_id = OLD.id;
END;
CREATE TRIGGER invalidate_asset_scope AFTER UPDATE OF relative_path, library_id ON assets
WHEN NEW.relative_path IS NOT OLD.relative_path OR NEW.library_id IS NOT OLD.library_id
BEGIN
    DELETE FROM library_scope_visibility WHERE asset_id = OLD.id;
END;
CREATE TRIGGER invalidate_new_software_scope AFTER INSERT ON catalog_items
WHEN NEW.kind = 'software'
BEGIN
    DELETE FROM library_scope_visibility WHERE asset_id = NEW.asset_id;
END;
CREATE TRIGGER invalidate_changed_software_scope AFTER UPDATE OF asset_id, kind ON catalog_items
WHEN (OLD.kind = 'software' OR NEW.kind = 'software')
 AND (OLD.kind IS NOT NEW.kind OR OLD.asset_id IS NOT NEW.asset_id)
BEGIN
    DELETE FROM library_scope_visibility WHERE asset_id IN (OLD.asset_id, NEW.asset_id);
END;
CREATE TRIGGER invalidate_removed_software_scope AFTER DELETE ON catalog_items
WHEN OLD.kind = 'software'
BEGIN
    DELETE FROM library_scope_visibility WHERE asset_id = OLD.asset_id;
END;
