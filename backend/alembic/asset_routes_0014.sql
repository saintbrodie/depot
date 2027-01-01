CREATE TABLE asset_routes (
    slug VARCHAR(255) NOT NULL PRIMARY KEY,
    asset_id VARCHAR(36) NOT NULL UNIQUE
);

CREATE VIEW asset_route_bases AS
    SELECT id, created_at, CASE
        WHEN slug = '' OR slug GLOB '*[^a-zA-Z0-9_-]*' THEN 'asset'
        WHEN length(slug) = 36 AND substr(slug, 9, 1) = '-' AND substr(slug, 14, 1) = '-'
             AND substr(slug, 19, 1) = '-' AND substr(slug, 24, 1) = '-'
            THEN 'asset-' || lower(slug)
        ELSE lower(slug)
    END AS base
    FROM assets;

INSERT INTO asset_routes (slug, asset_id)
    SELECT CASE WHEN position = 1 THEN base ELSE base || '~' || lower(id) END, id
    FROM (
        SELECT id, base, row_number() OVER (PARTITION BY base ORDER BY created_at, id) AS position
        FROM asset_route_bases
    );

CREATE TRIGGER asset_route_after_insert AFTER INSERT ON assets
BEGIN
    INSERT INTO asset_routes (slug, asset_id)
        SELECT CASE WHEN EXISTS (SELECT 1 FROM asset_routes WHERE slug = bases.base)
                    THEN bases.base || '~' || lower(NEW.id) ELSE bases.base END, NEW.id
        FROM asset_route_bases AS bases
        WHERE bases.id = NEW.id AND NOT EXISTS (SELECT 1 FROM asset_routes WHERE asset_id = NEW.id);
END;
