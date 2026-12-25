"""Verify scan coverage, Unreal package parity and source integrity on fixtures."""

from __future__ import annotations

import io
import itertools
import json
import os
import shutil
import stat
import subprocess
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import config
from app.models import Asset, Library
from app.models.catalog import CatalogScanCoverage
from app.services import discovery
from app.services.handler_contracts import ResourceLimits
from app.services.indexer import (
    apply_library_relocation,
    preview_library_relocation,
    reindex_single_asset,
    scan_library,
)


def _assets(db, library):
    return {asset.relative_path: asset for asset in db.scalars(select(Asset).where(Asset.library_id == library.id))}


def _presence(db, library):
    return {
        path: (
            asset.id,
            asset.availability_status,
            {version.relative_path: (version.id, version.availability_status) for version in asset.versions},
        )
        for path, asset in _assets(db, library).items()
    }


def _last_coverage(db, library):
    return db.scalar(
        select(CatalogScanCoverage)
        .where(CatalogScanCoverage.library_id == library.id)
        .order_by(CatalogScanCoverage.finished_at.desc())
        .limit(1)
    )


def _login(client):
    response = client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"})
    assert response.status_code == 200


def _root_archive(root):
    return root / "SpecialOps_UPDATE_UE_5.4+_V2.7z.001"


def _withdraw_archive(lead):
    lead.unlink()
    lead.with_suffix(".002").unlink()


@contextmanager
def _interrupt_directory(monkeypatch, target: Path, after_entry: bool):
    scandir = os.scandir

    @contextmanager
    def failing_directory(path):
        if not after_entry:
            raise PermissionError("Injected fixture enumeration denial")

        def interrupted(entries):
            yield next(entries)
            raise OSError("Injected fixture disconnect during enumeration")

        with scandir(path) as entries:
            yield interrupted(entries)

    def patched_scandir(path="."):
        if isinstance(path, (str, os.PathLike)) and Path(path) == target:
            return failing_directory(path)
        return scandir(path)

    with monkeypatch.context() as override:
        override.setattr(discovery.os, "scandir", patched_scandir)
        yield


@pytest.mark.parametrize("after_entry", [False, True], ids=["denied-directory", "mid-enumeration"])
def test_partial_scan_keeps_unseen_assets_and_versions_until_complete(app_client, monkeypatch, after_entry):
    _, factory, root = app_client
    dragon_version = next(root.rglob("Dragon IK Plugin v2.6.5 5.5.zip"))
    vanished_archive = _root_archive(root)
    with factory() as db:
        library = db.scalar(select(Library))
        assert scan_library(db, library.id, compute_dir_sizes=False)["status"] == "completed"
        db.refresh(library)
        initial_scan = library.last_scan_at
        before = _presence(db, library)
        version_path = dragon_version.relative_to(root).as_posix()
        dragon_path = dragon_version.parent.relative_to(root).as_posix()
        vanished_path = vanished_archive.relative_to(root).as_posix()
        assert before[dragon_path][2][version_path][1] == "available"
        assert before[vanished_path][1] == "available"

        # Withdraw one version and one entire asset during a synthetic access failure.
        dragon_version.unlink()
        _withdraw_archive(vanished_archive)
        with _interrupt_directory(monkeypatch, root / "Props", after_entry):
            partial = scan_library(db, library.id, compute_dir_sizes=False)
        assert partial["status"] == "partial"
        assert partial["marked_missing"] == 0
        assert {"relative_path": "Props", "reason": "directory_unreadable"} in partial["coverage"]["gaps"]
        assert _last_coverage(db, library).status == "partial"
        assert _presence(db, library) == before
        db.refresh(library)
        assert library.last_scan_at == initial_scan

        complete = scan_library(db, library.id, compute_dir_sizes=False)
        assert complete["status"] == "completed"
        assert complete["marked_missing"] == 1
        assert _last_coverage(db, library).status == "complete"
        after = _presence(db, library)
        assert after.keys() == before.keys()
        assert after[dragon_path][0] == before[dragon_path][0]
        assert after[dragon_path][1] == "available"
        assert after[dragon_path][2][version_path] == (before[dragon_path][2][version_path][0], "missing")
        assert after[vanished_path][0] == before[vanished_path][0]
        assert after[vanished_path][1] == "missing"
        assert {status for _, status in after[vanished_path][2].values()} == {"missing"}


@pytest.mark.parametrize("limit", ["timeout", "entry_limit"])
def test_scan_budget_exhaustion_leaves_previous_presence_intact(app_client, monkeypatch, limit):
    _, factory, root = app_client
    with factory() as db:
        library = db.scalar(select(Library))
        assert scan_library(db, library.id, compute_dir_sizes=False)["status"] == "completed"
        before = _presence(db, library)
        _withdraw_archive(_root_archive(root))
        next(root.rglob("Dragon IK Plugin v2.6.5 5.5.zip")).unlink()

        with monkeypatch.context() as override:
            if limit == "timeout":
                ticks = itertools.count(step=0.05)
                override.setattr(discovery, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
                budget = ResourceLimits(timeout_seconds=0.2)
            else:
                budget = ResourceLimits(max_entries=2)
            partial = scan_library(db, library.id, compute_dir_sizes=False, limits=budget)
        assert partial["status"] == "partial"
        assert any(gap["reason"] == limit for gap in partial["coverage"]["gaps"])
        assert partial["marked_missing"] == 0
        assert _presence(db, library) == before


def test_scan_cancelled_after_positive_updates_does_not_reconcile_absence(app_client):
    _, factory, root = app_client
    with factory() as db:
        library = db.scalar(select(Library))
        assert scan_library(db, library.id, compute_dir_sizes=False)["status"] == "completed"
        before = _presence(db, library)
        _withdraw_archive(_root_archive(root))
        next(root.rglob("Dragon IK Plugin v2.6.5 5.5.zip")).unlink()
        cancelled = False

        def progress(done, total, message):
            nonlocal cancelled
            if done and total and message.startswith(("Indexed", "Indexing")):
                cancelled = True

        stopped = scan_library(
            db, library.id, compute_dir_sizes=False, progress_cb=progress, cancelled=lambda: cancelled,
        )
        assert cancelled
        assert stopped["status"] == "cancelled"
        assert stopped["marked_missing"] == 0
        assert _last_coverage(db, library).status == "cancelled"
        assert _presence(db, library) == before


def test_relocation_with_unreadable_subtree_keeps_current_root_and_presence(app_client, tmp_path, monkeypatch):
    client, factory, root = app_client
    _login(client)
    copied = tmp_path / "Relocation-fixture"
    shutil.copytree(root, copied)
    old_version = next(copied.rglob("Dragon IK Plugin v2.6.5 5.5.zip"))
    version_path = old_version.relative_to(copied).as_posix()
    package_path = old_version.parent.relative_to(copied).as_posix()
    old_version.unlink()
    with factory() as db:
        library = db.scalar(select(Library))
        assert scan_library(db, library.id, compute_dir_sizes=False)["status"] == "completed"
        before = _presence(db, library)
        initial_root = library.root_path
        with _interrupt_directory(monkeypatch, copied / "Props", after_entry=False):
            report = preview_library_relocation(db, library.id, str(copied))
            assert report["accessible"]
            assert report["coverage"]["status"] == "partial"
            assert report["unknown_count"] > 0
            assert report["missing_count"] == 0
            response = client.post(
                f"/api/libraries/{library.id}/relocate/apply", json={"new_root_path": str(copied)}
            )
            assert response.status_code == 400
            assert "complete coverage" in response.json()["detail"]
        db.refresh(library)
        assert library.root_path == initial_root
        assert _presence(db, library) == before
        assert apply_library_relocation(db, library.id, str(copied))["status"] == "relocated"
        after = _presence(db, library)
        assert {path: record[0] for path, record in after.items()} == {
            path: record[0] for path, record in before.items()
        }
        assert after[package_path][1] == "available"
        assert after[package_path][2][version_path] == (before[package_path][2][version_path][0], "missing")


def test_archive_that_still_exists_is_available_after_package_boundary_changes(app_client):
    _, factory, root = app_client
    removed = next(root.rglob("CL_West_AA_Avenger_v2.0.1.zip"))
    present = next(root.rglob("CL_West_APC_Coyote_V2.0.2.zip"))
    removed_key, present_key = (path.relative_to(root).as_posix() for path in (removed, present))
    with factory() as db:
        library = db.scalar(select(Library))
        assert scan_library(db, library.id, compute_dir_sizes=False)["status"] == "completed"
        before = _presence(db, library)
        removed.unlink()

        # The legacy handler now sees a single-archive wrapper. The surviving archive still exists.
        report = scan_library(db, library.id, compute_dir_sizes=False)
        assert report["status"] == "completed"
        assert report["marked_missing"] == 1
        after = _presence(db, library)
        assert after[removed_key][0] == before[removed_key][0]
        assert after[removed_key][1] == "missing"
        assert after[present_key] == before[present_key]

        present_id = before[present_key][0]
        targeted = reindex_single_asset(db, present_id)
        assert targeted["status"] != "missing"
        assert _presence(db, library)[present_key] == before[present_key]


def test_nested_multipart_boundary_is_same_in_dry_run_scan_and_reindex(app_client):
    client, factory, root = app_client
    _login(client)
    nested = root / "Vigilante" / "West"
    lead = nested / "Fixture Rover UE 5.4.7z.001"
    tail = nested / "Fixture Rover UE 5.4.7z.002"
    lead.write_bytes(b"fixture part one")
    tail.write_bytes(b"fixture part two")
    relative = lead.relative_to(root).as_posix()
    with factory() as db:
        library = db.scalar(select(Library))
        preview = client.post(f"/api/libraries/{library.id}/dry-run", json={})
        assert preview.status_code == 200
        samples = {row["relative_path"]: row for row in preview.json()["sample_assets"]}
        assert samples[relative]["package_format"] == "multipart_7z"
        assert tail.relative_to(root).as_posix() not in samples

        assert scan_library(db, library.id, compute_dir_sizes=False)["status"] == "completed"
        sources = _assets(db, library)
        assert sources.keys() == samples.keys()
        asset = sources[relative]
        version, = asset.versions
        asset_id, version_id = asset.id, version.id
        parts = [relative, tail.relative_to(root).as_posix()]
        total_bytes = lead.stat().st_size + tail.stat().st_size
        assert json.loads(version.part_paths_json) == parts
        assert version.size_bytes == total_bytes
        assert reindex_single_asset(db, asset.id)["status"] == "completed"
        db.refresh(asset)
        assert asset.id == asset_id
        assert asset.relative_path == relative
        assert asset.package_format == "multipart_7z"
        updated, = asset.versions
        assert updated.id == version_id
        assert json.loads(updated.part_paths_json) == parts
        assert updated.size_bytes == total_bytes
        assert updated.availability_status == "available"


def _source_tree(root: Path):
    """Capture names, bytes, mtime and mode without following linked entries."""
    results = {}
    entries = [root]
    while entries:
        entry = entries.pop()
        info = entry.lstat()
        linked = stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
        content = None
        if linked:
            content = os.readlink(entry)
        elif stat.S_ISDIR(info.st_mode):
            entries.extend(entry.iterdir())
        elif stat.S_ISREG(info.st_mode):
            content = entry.read_bytes()
        results[entry.relative_to(root).as_posix()] = (info.st_mtime_ns, stat.S_IMODE(info.st_mode), content)
    return results


def _catalog_dump(db):
    return tuple(db.connection().connection.driver_connection.iterdump())


def test_dry_run_and_delivery_leave_read_only_source_and_sibling_intact(app_client, tmp_path):
    client, factory, root = app_client
    _login(client)
    sibling = tmp_path / "Unselected sibling"
    sibling.mkdir()
    (sibling / "outside.zip").write_bytes(b"separate synthetic library")
    plugin_source = next(root.rglob("*.uplugin")).parent
    (plugin_source / "Content" / "Mesh.uasset").write_bytes(b"synthetic mesh")
    root_mode = stat.S_IMODE(root.stat().st_mode)
    root.chmod(root_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    try:
        originals = _source_tree(root)
        outside = _source_tree(sibling)
        with factory() as db:
            library = db.scalar(select(Library))
            before = _catalog_dump(db)
            report = client.post(f"/api/libraries/{library.id}/dry-run", json={"max_items": 2})
            assert report.status_code == 200
            assert report.json()["coverage"]["status"] == "partial"
            assert report.json()["total_assets"] == 2
            assert _catalog_dump(db) == before
            assert _source_tree(root) == originals
            assert _source_tree(sibling) == outside

            overlap = client.post(
                "/api/libraries",
                json={"name": "Unusable library", "root_path": str(config.get_settings().data_path)},
            )
            assert overlap.status_code == 400
            assert _catalog_dump(db) == before

            assert scan_library(db, library.id, compute_dir_sizes=False)["status"] == "completed"
            assets = _assets(db, library)
            assert all("outside.zip" not in relative for relative in assets)
            plugin = next(item for item in assets.values() if item.package_format == "uplugin")
            preview = next(item for item in plugin.previews if item.media_type == "image")
            rendered = client.get(f"/api/media/thumbnails/{preview.id}")
            assert rendered.status_code == 200
            assert rendered.headers["content-type"] == "image/webp"
            assert rendered.content.startswith(b"RIFF")
            download = client.get(f"/api/downloads/assets/{plugin.id}")
            assert download.status_code == 200
            assert download.headers["x-depot-delivery-mode"] == "zip_cache"
            with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
                scenes = [name for name in archive.namelist() if name.endswith("/Content/Mesh.uasset")]
                assert len(scenes) == 1, archive.namelist()
                assert archive.read(scenes[0]) == b"synthetic mesh"

        assert _source_tree(root) == originals
        assert _source_tree(sibling) == outside
    finally:
        root.chmod(root_mode)


def _directory_link(link: Path, target: Path):
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except (NotImplementedError, OSError) as error:
        if os.name != "nt":
            pytest.skip(f"Creating a directory symlink is unavailable: {type(error).__name__}")
    # A Windows junction exercises actual reparse-point handling without Developer Mode.
    environment = {
        **os.environ,
        "DEPOT_TEST_JUNCTION": str(link),
        "DEPOT_TEST_JUNCTION_TARGET": str(target),
    }
    try:
        subprocess.run(
            [
                "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                "New-Item -ItemType Junction -Path $env:DEPOT_TEST_JUNCTION "
                "-Target $env:DEPOT_TEST_JUNCTION_TARGET -ErrorAction Stop | Out-Null",
            ],
            env=environment, check=True, capture_output=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as error:
        pytest.skip(f"Creating a Windows fixture junction is unavailable: {type(error).__name__}")
    assert link.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT


def test_scan_and_cached_folder_download_exclude_links(app_client, tmp_path, monkeypatch):
    client, factory, root = app_client
    _login(client)
    sibling = tmp_path / "Linked synthetic library"
    sibling.mkdir()
    (sibling / "source.zip").write_bytes(b"must remain in this fixture")
    package = next(root.rglob("*.uplugin")).parent
    _directory_link(root / "Linked sibling", sibling)
    _directory_link(package / "Linked dependency", sibling)
    before_root = _source_tree(root)
    before_sibling = _source_tree(sibling)
    scandir = os.scandir

    def check_scope(path="."):
        if isinstance(path, (str, os.PathLike)):
            assert not Path(path).resolve().is_relative_to(sibling), "Library traversal reached a linked sibling."
        return scandir(path)

    with factory() as db, monkeypatch.context() as scoped:
        scoped.setattr(discovery.os, "scandir", check_scope)
        library = db.scalar(select(Library))
        scan = scan_library(db, library.id, compute_dir_sizes=False)
        assert scan["status"] == "completed"
        exclusions = {entry["relative_path"] for entry in scan["coverage"]["exclusions"]}
        assert "Linked sibling" in exclusions
        assert (package / "Linked dependency").relative_to(root).as_posix() in exclusions
        assets = _assets(db, library)
        assert not any("source.zip" in key or key.startswith("Linked sibling") for key in assets)
        plugin = next(item for item in assets.values() if item.package_format == "uplugin")
        downloaded = client.get(f"/api/downloads/assets/{plugin.id}")
        assert downloaded.status_code == 200
        with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
            assert not any("Linked dependency" in name or name.endswith("/source.zip") for name in archive.namelist())
    assert _source_tree(root) == before_root
    assert _source_tree(sibling) == before_sibling
