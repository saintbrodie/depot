"""Regression cases for work eliminated by the corrective performance pass."""

import json
import os
import time
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

from sqlalchemy import event, insert, select, text

from app.models import Asset, Library, User
from app.models.catalog import CatalogOccurrence, CatalogProduct
from app.services import source_observations
from app.services.catalog import sync_physical_item
from app.services.indexer import scan_library
from app.services.search import get_catalog_generation, search_assets, sync_item_fts
from test_audit_delivery_guards import login, scan_fixture


def test_unchanged_observations_skip_source_reads_only_on_trusted_mounts(app_client, tmp_path, monkeypatch):
    _, factory, _ = app_client
    root = tmp_path / "Materials"
    root.mkdir()
    material = root / "Surface.mtl"
    material.write_bytes(b"newmtl surface\nmap_Kd blue.png\n")
    archive = root / "Shapes.zip"
    with ZipFile(archive, "w") as target:
        target.writestr("Shapes/Anchor.obj", "v 0 0 0\n")
    # Exercise adapter behavior independently of the CI runner's storage type and timestamp age.
    actual_init = source_observations.SourceObservations.__init__
    filesystem = "ext4"

    def configure(self, path, *, reuse):
        actual_init(self, path, reuse=reuse)
        self.mounts = [(path, "test-mount", filesystem)]

    monkeypatch.setattr(source_observations.SourceObservations, "__init__", configure)
    clock = time.time_ns
    monkeypatch.setattr(source_observations.time, "time_ns", lambda: clock() + 2_000_000_000)
    opens = Counter()
    actual_open = Path.open

    def counted_open(path, *args, **kwargs):
        if path in (material, archive):
            opens[path] += 1
        return actual_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counted_open)
    library_id, ids = scan_fixture(factory, root)
    assert opens[material] and opens[archive]
    opens.clear()
    with factory() as db:
        generation = get_catalog_generation(db)
        writes = []
        engine = db.get_bind()

        def collect(_conn, _cursor, sql, _params, _context, _executemany):
            if sql.lstrip().upper().startswith(("INSERT", "DELETE", "UPDATE")):
                writes.append(sql.lower())

        event.listen(engine, "before_cursor_execute", collect)
        try:
            result = scan_library(db, library_id, compute_dir_sizes=False)
        finally:
            event.remove(engine, "before_cursor_execute", collect)
        assert result["skipped"] == 2
        assert get_catalog_generation(db) == generation
        assert writes
        assert not any(name in sql for sql in writes for name in ("catalog_products", "catalog_memberships", "_fts"))
        assert not opens
        scan_library(db, library_id, compute_dir_sizes=False, force=True)
        assert opens[material] and opens[archive]

    filesystem = "cifs"
    original_stat = material.stat()
    material.write_bytes(b"newmtl surface\nmap_Kd gold.png\n")
    os.utime(material, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    assert material.stat().st_size == original_stat.st_size
    opens.clear()
    scan_fixture(factory, root, library_id=library_id)
    assert opens[material] and opens[archive]
    with factory() as db:
        metadata = json.loads(db.get(Asset, ids["Surface.mtl"]).technical_metadata_json)
        assert metadata["creative"]["referenced_paths"] == ["gold.png"]


def test_item_fts_backfills_existing_documents_and_replaces_by_rowid(app_client, tmp_path):
    _, factory, _ = app_client
    root = tmp_path / "LegacyIndex"
    root.mkdir()
    (root / "Original.txt").write_text("synthetic", encoding="utf-8")
    library_id, ids = scan_fixture(factory, root)
    item_id = ids["Original.txt"]
    with factory() as db:
        db.execute(text("DELETE FROM catalog_search_meta WHERE key LIKE 'items_fts_row%'"))
        db.execute(text("INSERT INTO items_fts (item_id, library_id, title) VALUES (:iid, :lid, 'ObsoleteFixture')"),
                   {"iid": item_id, "lid": library_id})
        db.commit()
        db.get(CatalogProduct, item_id).title_override = "ReplacementFixture"
        sync_item_fts(db, item_id)
        db.commit()
        rowid, title = db.execute(text("SELECT rowid, title FROM items_fts WHERE item_id = :iid"), {"iid": item_id}).one()
        assert title == "ReplacementFixture"
        assert int(db.execute(text("SELECT value_text FROM catalog_search_meta WHERE key = :key"),
                              {"key": f"items_fts_row:{item_id}"}).scalar_one()) == rowid
        db.get(CatalogProduct, item_id).title_override = "UpdatedFixture"
        sync_item_fts(db, item_id)
        db.commit()
        assert db.execute(text("SELECT rowid, title FROM items_fts WHERE item_id = :iid"),
                          {"iid": item_id}).one() == (rowid, "UpdatedFixture")
        assert db.execute(text("SELECT count(*) FROM items_fts WHERE items_fts MATCH 'ObsoleteFixture'")).scalar_one() == 0


def test_search_pages_large_authorized_candidate_set_before_hydration(app_client, tmp_path):
    _, factory, _ = app_client
    count = 35020
    with factory() as db:
        library = Library(name="LargeCandidates", root_path=str(tmp_path), library_type="automatic")
        db.add(library)
        db.flush()
        db.execute(insert(Asset), [
            {"id": f"fixture-{n:05d}", "library_id": library.id, "relative_path": f"{n:05d}.txt",
             "title": "Fjord", "original_name": f"{n:05d}.txt", "slug": f"fixture-{n:05d}", "package_format": "txt"}
            for n in range(count)
        ])
        db.execute(text("INSERT INTO assets_fts(asset_id, title) SELECT id, title FROM assets WHERE library_id = :lid"),
                   {"lid": library.id})
        denied = db.get(Asset, "fixture-00000")
        sync_physical_item(db, library, denied, kind="document", handler_id="automatic")
        db.get(CatalogOccurrence, denied.id).allowed_operations_json = '["preview"]'
        db.commit()
        user_id = db.scalar(select(User.id).where(User.username == "artist"))
        db.expunge_all()
        loaded_assets = []

        def loaded(_db, instance):
            if isinstance(instance, Asset):
                loaded_assets.append(instance.id)

        event.listen(db, "loaded_as_persistent", loaded)
        first = search_assets(db, q="fjord", viewer_id=user_id, page_size=3, include_facets=False, sort="relevance")
        assert first["total"] == count - 1
        assert [asset.id for asset in first["items"]] == ["fixture-00001", "fixture-00002", "fixture-00003"]
        second = search_assets(db, q="fjord", viewer_id=user_id, page_size=3, include_facets=False,
                               sort="relevance", cursor=first["next_cursor"])
        assert [asset.id for asset in second["items"]] == ["fixture-00004", "fixture-00005", "fixture-00006"]
        assert loaded_assets == [asset.id for asset in first["items"] + second["items"]]


def test_browse_continuation_uses_live_authorized_anchor(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Anchors"
    root.mkdir()
    for name in ("Alpha", "Bravo", "Charlie", "Delta"):
        (root / f"{name}.txt").write_text(name, encoding="utf-8")
    library_id, ids = scan_fixture(factory, root)
    login(client, artist=True)
    params = {"library_id": library_id, "sort": "name_asc", "page_size": 2}
    first = client.get("/api/assets", params=params).json()
    assert [item["title"] for item in first["items"]] == ["Alpha", "Bravo"]
    cursor = first["next_cursor"]
    with factory() as db:
        # Simulate a live source removal before the anchor without publishing a generation yet.
        db.delete(db.get(Asset, ids["Alpha.txt"]))
        db.commit()
    second = client.get("/api/assets", params={**params, "cursor": cursor})
    assert second.status_code == 200, second.text
    assert [item["title"] for item in second.json()["items"]] == ["Charlie", "Delta"]
    with factory() as db:
        db.get(CatalogOccurrence, ids["Bravo.txt"]).allowed_operations_json = '["preview"]'
        db.commit()
    assert client.get("/api/assets", params={**params, "cursor": cursor}).status_code == 409
