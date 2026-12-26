"""Phase 7 Core Pilot validation: WAL-safe backup/restore scripts, lock refusal, empty/wrong mounts, relocation, and Unreal parity."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import PROJECT_ROOT, get_settings
from app.core.security import create_api_token
from app.database import get_engine, get_session_factory, reset_engine_for_tests
from app.main import create_app
from app.models.asset import Asset, AssetLink, AssetVersion
from app.models.catalog import CatalogGroup, CatalogItem, CatalogLibraryGrant, CatalogLibraryPolicy, CatalogProductSource
from app.models.library import Library
from app.models.taxonomy import AssetNote, AssetTag, Collection, CollectionAsset, Favorite, Tag
from app.models.user import User
from app.services import schema
from app.services.indexer import apply_library_relocation, preview_library_relocation, scan_library
from app.services.seed import ensure_schema, seed_defaults


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int]]:
    out: dict[str, tuple[str, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[p.relative_to(root).as_posix()] = (hashlib.sha256(p.read_bytes()).hexdigest(), st.st_mtime_ns)
    return out


def _catalog_digest(db_path: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        return {
            "libraries": db.execute("SELECT id, name, library_type, root_path FROM libraries ORDER BY id").fetchall(),
            "assets": db.execute("SELECT id, library_id, relative_path, title, manual_override_fields_json FROM assets ORDER BY id").fetchall(),
            "versions": db.execute("SELECT id, asset_id, relative_path, ue_version FROM asset_versions ORDER BY id").fetchall(),
            "links": db.execute("SELECT id, asset_id, normalized_url FROM asset_links ORDER BY id").fetchall(),
            "items": db.execute("SELECT id, library_id, asset_id, kind, format FROM catalog_items ORDER BY id").fetchall(),
            "groups": db.execute("SELECT item_id, group_kind, boundary_key FROM catalog_groups ORDER BY item_id").fetchall(),
            "favorites": db.execute("SELECT id, user_id, item_id, asset_id FROM favorites ORDER BY id").fetchall(),
            "asset_tags": db.execute("SELECT id, item_id, asset_id, tag_id FROM asset_tags ORDER BY id").fetchall(),
            "collection_assets": db.execute("SELECT id, collection_id, item_id, asset_id FROM collection_assets ORDER BY id").fetchall(),
            "notes": db.execute("SELECT id, item_id, asset_id, visibility, content FROM asset_notes ORDER BY id").fetchall(),
            "policies": db.execute("SELECT library_id, revision FROM catalog_library_policies ORDER BY library_id").fetchall(),
            "grants": db.execute("SELECT library_id, user_id, operation FROM catalog_library_grants ORDER BY library_id, user_id, operation").fetchall(),
        }


def test_core_pilot_wal_backup_restore_lock_refusal_relocation_and_empty_mount(tmp_path: Path, monkeypatch):
    """Rehearse WAL-safe backup -> empty destination restore -> lock refusal -> wrong/empty mount -> relocation."""
    state_a = tmp_path / "state_live_sim"
    state_b = tmp_path / "state_restored_empty"
    backups_dir = tmp_path / "backups_out"
    ue_root = tmp_path / "ue_9_11_6"
    ue_relocated = tmp_path / "ue_9_11_6_relocated"
    empty_mount = tmp_path / "empty_mount"
    for d in (state_a, backups_dir, ue_root, empty_mount):
        d.mkdir(parents=True)

    # Create canonical 9-package, 11-version, 6-link Unreal fixture with mount sentinel
    (ue_root / ".depot-sentinel").write_text("sentinel-v1", encoding="utf-8")
    for idx in range(1, 10):
        pkg = ue_root / f"HarborPack_{idx:02d}"
        pkg.mkdir()
        with zipfile.ZipFile(pkg / f"HarborPack_{idx:02d}_5.3.zip", "w") as zf:
            zf.writestr(f"Content/P{idx}/Mesh.uasset", b"\xc1\x83\x2a\x9e" + bytes([idx]) * 16)
        if idx in (1, 2):
            with zipfile.ZipFile(pkg / f"HarborPack_{idx:02d}_5.4.zip", "w") as zf:
                zf.writestr(f"Content/P{idx}/Mesh.uasset", b"\xc1\x83\x2a\x9e" + bytes([idx + 10]) * 16)
        if idx <= 6:
            (pkg / "Fab.url").write_text(
                f"[InternetShortcut]\nURL=https://www.fab.com/listings/00000000-0000-4000-8000-00000000000{idx}\n",
                encoding="utf-8",
            )
    before_source_snap = _snapshot_tree(ue_root)

    db_a = state_a / "depot.db"
    env_a = {
        "DEPOT_DATA_DIR": str(state_a),
        "DEPOT_DATABASE_URL": f"sqlite:///{db_a.as_posix()}",
        "DEPOT_DEFAULT_UNREAL_PATH": "",
        "DEPOT_DEFAULT_UNREAL_UNC": "",
        "DEPOT_ENRICH_ENABLED": "false",
        "DEPOT_EXTERNAL_PROVIDERS_ENABLED": "false",
        "DEPOT_ADMIN_PASSWORD": "pilot-admin-pass-123",
    }
    for k, v in env_a.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()

    reset_engine_for_tests(env_a["DEPOT_DATABASE_URL"])
    ensure_schema(get_engine())
    factory = get_session_factory()
    with factory() as db:
        seed_defaults(db)
        admin = db.scalar(select(User).where(User.role == "admin"))
        lib = Library(
            name="UE Pilot",
            library_type="unreal",
            root_path=str(ue_root),
            discovery_config_json=json.dumps({"mount_sentinel": ".depot-sentinel"}),
        )
        db.add(lib)
        db.commit()
        lib_id = lib.id
        scan_library(db, lib_id)

        assets = db.scalars(select(Asset).where(Asset.library_id == lib_id).order_by(Asset.relative_path)).all()
        versions = db.scalars(select(AssetVersion).join(Asset).where(Asset.library_id == lib_id)).all()
        links = db.scalars(select(AssetLink).join(Asset).where(Asset.library_id == lib_id)).all()
        assert (len(assets), len(versions), len(links)) == (9, 11, 6)

        # Add manual override, favorite, tag, collection, private note, and explicit library policy/grant
        a0 = assets[0]
        a0.title = "Custom Harbor Title"
        a0.manual_override_fields_json = json.dumps(["title"])
        tag = Tag(name="Hero", slug="hero")
        col = Collection(name="Pilot Shots", slug="pilot-shots", owner_id=admin.id, scope="team")
        db.add_all([tag, col])
        db.flush()
        db.add_all([
            Favorite(user_id=admin.id, item_id=a0.id, asset_id=a0.id),
            AssetTag(item_id=a0.id, asset_id=a0.id, tag_id=tag.id, added_by=admin.id),
            CollectionAsset(collection_id=col.id, item_id=a0.id, asset_id=a0.id, added_by=admin.id),
            AssetNote(item_id=a0.id, asset_id=a0.id, user_id=admin.id, content="Keep for Episode 1", visibility="private"),
            CatalogLibraryPolicy(library_id=lib_id, revision="pilot-pol-1"),
            CatalogLibraryGrant(library_id=lib_id, user_id=admin.id, operation="search"),
            CatalogLibraryGrant(library_id=lib_id, user_id=admin.id, operation="preview"),
            CatalogLibraryGrant(library_id=lib_id, user_id=admin.id, operation="download"),
        ])
        db.commit()
        a0_id = a0.id

    expected_digest = _catalog_digest(db_a)

    # 1. Execute the real platform backup script while DB is in WAL mode
    script_env = {**os.environ, **env_a}
    if os.name == "nt":
        backup_cmd = [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            str(PROJECT_ROOT / "scripts" / "backup.ps1"),
            "-BackupDir", str(backups_dir),
            "-DataDir", str(state_a),
        ]
    else:
        backup_cmd = ["bash", str(PROJECT_ROOT / "scripts" / "backup.sh"), str(backups_dir)]
    res_bak = subprocess.run(backup_cmd, env=script_env, capture_output=True, text=True, check=False)
    assert res_bak.returncode == 0, res_bak.stderr + res_bak.stdout
    backup_files = sorted(backups_dir.glob("depot_*.db"))
    assert len(backup_files) == 1
    backup_file = backup_files[0]
    assert list(backups_dir.glob("env_*.bak")) == []

    source_target = ue_root / "unexpected-catalog.db"
    blocked_source_restore = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "backend/scripts/restore_catalog.py"), str(backup_file), str(source_target)],
        env=script_env, capture_output=True, text=True, check=False,
    )
    assert blocked_source_restore.returncode != 0
    assert "overlaps a source library" in blocked_source_restore.stderr
    assert not list(ue_root.glob("unexpected-catalog.db*"))

    # 2. Verify restore script REFUSES to overwrite while catalog lock is held
    db_b = state_b / "depot.db"
    env_b = {
        **env_a,
        "DEPOT_DATA_DIR": str(state_b),
        "DEPOT_DATABASE_URL": f"sqlite:///{db_b.as_posix()}",
    }
    restore_env = {**os.environ, **env_b}
    if os.name == "nt":
        restore_cmd = [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            str(PROJECT_ROOT / "scripts" / "restore.ps1"),
            "-BackupFile", str(backup_file),
            "-DataDir", str(state_b),
        ]
    else:
        restore_cmd = ["bash", str(PROJECT_ROOT / "scripts" / "restore.sh"), str(backup_file)]

    with schema.catalog_lock(db_b):
        blocked_restore = subprocess.run(restore_cmd, env=restore_env, capture_output=True, text=True, check=False)
        assert blocked_restore.returncode != 0
        assert "holds the catalog lock" in blocked_restore.stderr

    # 3. Timed restore into empty stopped destination succeeds and produces identical digest!
    t0 = time.perf_counter()
    ok_restore = subprocess.run(restore_cmd, env=restore_env, capture_output=True, text=True, check=False)
    restore_ms = (time.perf_counter() - t0) * 1000.0
    assert ok_restore.returncode == 0, ok_restore.stderr + ok_restore.stdout
    assert restore_ms < 15_000.0
    assert _catalog_digest(db_b) == expected_digest

    # F6: a stopped catalog can still have a committed transaction in a WAL.
    populated = state_b / "populated.db"
    shutil.copyfile(backup_file, populated)
    subprocess.run([sys.executable, "-c", """
import os, sqlite3, sys
connection = sqlite3.connect(sys.argv[1])
connection.execute("PRAGMA journal_mode=WAL")
connection.execute("PRAGMA wal_autocheckpoint=0")
connection.execute("UPDATE asset_notes SET content='Latest committed curation'")
connection.commit()
os._exit(0)
""", str(populated)], check=True)
    wal = populated.with_name(populated.name + "-wal")
    assert wal.is_file()
    saved = (populated.read_bytes(), wal.read_bytes())
    populated_env = {**restore_env, "DEPOT_DATABASE_URL": f"sqlite:///{populated.as_posix()}"}
    refusal = subprocess.run(restore_cmd, env=populated_env, capture_output=True, text=True, check=False)
    assert refusal.returncode != 0
    assert "empty destination" in refusal.stderr
    assert saved == (populated.read_bytes(), wal.read_bytes())
    with closing(sqlite3.connect(populated.as_uri() + "?mode=ro", uri=True)) as current:
        assert current.execute("SELECT content FROM asset_notes").fetchone() == ("Latest committed curation",)

    # 4. Boot Depot against restored DB completely offline (all external providers off) and verify API + wrong/empty mount + relocation
    for k, v in env_b.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    reset_engine_for_tests(env_b["DEPOT_DATABASE_URL"])
    ensure_schema(get_engine())
    factory_b = get_session_factory()

    with TestClient(create_app()) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pilot-admin-pass-123"}).status_code == 200
        res_list = client.get("/api/assets", params={"library_id": lib_id})
        assert res_list.status_code == 200 and res_list.json()["total"] == 9
        detail = client.get(f"/api/items/{a0_id}").json()
        assert detail["title"] == "Custom Harbor Title"
        assert detail["is_favorite"] is True

        # Wrong / empty mount guard: swap sentinel-less empty folder in place -> scan MUST NOT mark assets missing or delete!
        with factory_b() as db:
            lib_row = db.get(Library, lib_id)
            lib_row.root_path = str(empty_mount)
            db.commit()
            empty_res = scan_library(db, lib_id)
            assert empty_res["status"] == "offline"
            assert db.scalar(select(Asset).where(Asset.id == a0_id)).availability_status == "offline"

            # Restore path and execute staged relocation preview + apply to ue_relocated -> preserves exact IDs, overrides, and curation!
            lib_row.root_path = str(ue_root)
            db.commit()
            shutil.copytree(ue_root, ue_relocated)
            prev_reloc = preview_library_relocation(db, lib_id, str(ue_relocated))
            assert prev_reloc["matched_count"] == 9 and prev_reloc["missing_count"] == 0
            reloc = apply_library_relocation(db, lib_id, str(ue_relocated))
            assert reloc["matched_count"] == 9 and reloc["missing_count"] == 0
            assert db.get(Asset, a0_id).title == "Custom Harbor Title"

    # Original read-only source directory remained 100% untouched!
    assert _snapshot_tree(ue_root) == before_source_snap
    get_settings.cache_clear()


def test_f14_relocation_refuses_replacement_with_same_path_and_size(app_client, tmp_path):
    client, factory, _ = app_client
    original = tmp_path / "OriginalSource"
    target = tmp_path / "RelocationTarget"
    original.mkdir()
    target.mkdir()
    (original / "Poster.txt").write_bytes(b"edition A")
    (target / "Poster.txt").write_bytes(b"edition B")
    with factory() as db:
        lib = Library(name="Source", root_path=str(original), library_type="automatic")
        db.add(lib)
        db.commit()
        assert scan_library(db, lib.id)["status"] == "completed"
        report = preview_library_relocation(db, lib.id, str(target))
        assert report["matched_count"] == report["compared_files"] == 1
        assert report["changed_samples"] == ["Poster.txt"]
        from pytest import raises

        with raises(ValueError, match="changed files"):
            apply_library_relocation(db, lib.id, str(target))
        assert lib.root_path == str(original)
        replacement = target / "Poster.txt"
        replacement.unlink()
        replacement.mkdir()
        with raises(ValueError, match="changed files"):
            apply_library_relocation(db, lib.id, str(target))
        replacement.rmdir()
        (target / "Poster.txt").write_bytes(b"edition A")
        assert apply_library_relocation(db, lib.id, str(target))["status"] == "relocated"
