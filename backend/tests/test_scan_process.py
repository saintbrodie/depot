"""End-to-end scanner lifecycle rehearsals on disposable catalogs and sources."""

from __future__ import annotations

import errno
import json
import multiprocessing
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.config import get_settings
from app.core.managed_cache import stage_preview
from app.database import get_engine, get_session_factory, reset_engine_for_tests
from app.main import create_app
from app.models import Asset, Library
from app.models.catalog import CatalogScanCoverage
from app.models.job import BackgroundJob
from app.services import jobs, scan_process
from app.services.indexer import scan_library
from app.services.schema import catalog_lock
from app.services.seed import ensure_schema


_serve_scans = scan_process._serve_scans


def _serve_with_progress_barrier(connection, path, settings):
    """Stop the real scan after its first full committed batch until the test releases it."""
    control = Path(os.environ["DEPOT_TEST_SCANNER_CONTROL"])
    original_scan = jobs.scan_library

    def scan(*args, progress_cb, cancelled, **kwargs):
        def progress(current, total, stage):
            progress_cb(current, total, stage)
            if current == 200 and (control / "hold").exists():
                signal = control / f"ready-{os.getpid()}"
                signal.touch()
                while (control / "hold").exists() and not cancelled():
                    time.sleep(0.025)

        return original_scan(*args, progress_cb=progress, cancelled=cancelled, **kwargs)

    jobs.scan_library = scan
    _serve_scans(connection, path, settings)


def _supervise_scan(database, job_id):
    scan_process._serve_scans = _serve_with_progress_barrier
    worker = scan_process.ScannerProcess()
    with catalog_lock(database):
        try:
            worker.run(job_id, lambda: False)
        finally:
            worker.close()


def _checkpoint_catalog(control):
    with get_engine().connect() as connection:
        (control / "checkpoint-started").touch()
        connection.exec_driver_sql("PRAGMA wal_checkpoint(PASSIVE)").one()
        (control / "checkpoint-finished").touch()


def _until(check, *, seconds=35):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.04)
    raise AssertionError("Timed out waiting for scanner state")


def _library(factory, source):
    source.mkdir()
    with factory() as db:
        lib = Library(name="Scanner fixtures", root_path=str(source), library_type="automatic")
        db.add(lib)
        db.commit()
        return lib.id


def _write_sources(root):
    for number in range(240):
        (root / f"Material_{number:04}.txt").write_text("Synthetic scanner fixture", encoding="utf-8")


def _job(factory, job_id, status):
    with factory() as db:
        row = db.get(BackgroundJob, job_id)
        return row if row and row.status == status else None


def _start_scan(client, library_id):
    response = client.post(f"/api/libraries/{library_id}/scan", json={})
    assert response.status_code == 200, response.text
    return response.json()["job_id"]


def _hold_scan(control):
    for signal in control.glob("ready-*"):
        signal.unlink()
    (control / "hold").touch()


def _scanner_pid(control):
    signal = _until(lambda: next(control.glob("ready-*"), None))
    pid = int(signal.name.removeprefix("ready-"))
    assert pid != os.getpid()
    return pid


def test_scan_process_cancellation_child_crash_and_graceful_resume(app_client, tmp_path, monkeypatch):
    client, factory, _ = app_client
    control = tmp_path / "control"
    control.mkdir()
    monkeypatch.setenv("DEPOT_TEST_SCANNER_CONTROL", str(control))
    monkeypatch.setattr(scan_process, "_serve_scans", _serve_with_progress_barrier)
    source = tmp_path / "disposable-assets"
    library_id = _library(factory, source)
    old = source / "Gone.txt"
    old.write_text("Previously cataloged source", encoding="utf-8")
    with factory() as db:
        scan_library(db, library_id)
        old_id = db.scalar(select(Asset.id).where(Asset.library_id == library_id))
    old.unlink()
    _write_sources(source)
    before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in source.iterdir()}
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).status_code == 200

    _hold_scan(control)
    job_id = _start_scan(client, library_id)
    first_pid = _scanner_pid(control)
    running = _job(factory, job_id, "running")
    assert running is not None and running.progress_current == 200
    checkpoint = json.loads(running.payload_json)["inventory_checkpoint"]
    assert checkpoint["run_id"] == job_id and checkpoint["observed"] == 200
    assert checkpoint["phase"] == "inventory" and checkpoint["pending"] == [""]
    assert client.post(f"/api/libraries/{library_id}/relocate/apply", json={"new_root_path": str(source)}).status_code == 409
    assert client.post(f"/api/admin/jobs/{job_id}/cancel").json()["status"] == "cancelled"

    def cancelled_coverage():
        with factory() as db:
            return db.scalar(select(CatalogScanCoverage.id).where(
                CatalogScanCoverage.library_id == library_id, CatalogScanCoverage.status == "cancelled",
            ))

    _until(cancelled_coverage)
    assert _job(factory, job_id, "cancelled").stage == "Cancelled by admin"
    with factory() as db:
        assert db.get(Asset, old_id).availability_status == "available"
        committed = dict(db.execute(select(Asset.relative_path, Asset.id).where(
            Asset.library_id == library_id, Asset.id != old_id,
        )).all())
    assert len(committed) == 200

    _hold_scan(control)
    job_id = _start_scan(client, library_id)
    assert _scanner_pid(control) == first_pid
    process = jobs.job_worker._scanner._process
    assert process is not None and process.pid == first_pid
    process.kill()
    _until(lambda: next((path for path in control.glob("ready-*") if path.name != f"ready-{first_pid}"), None))
    (control / "hold").unlink()
    assert _until(lambda: _job(factory, job_id, "completed")).stage == "Completed"
    with factory() as db:
        checkpoint = json.loads(db.get(BackgroundJob, job_id).payload_json)["inventory_checkpoint"]
        assert checkpoint["attempt"] == 2 and checkpoint["recovery"] == "recheck"
        assert checkpoint["phase"] == "complete" and checkpoint["pending"] == []
        assert db.get(Asset, old_id).availability_status == "missing"
        current = dict(db.execute(select(Asset.relative_path, Asset.id).where(Asset.library_id == library_id)).all())
        assert len(current) == len(before) + 1
        assert {path: current[path] for path in committed} == committed

    _hold_scan(control)
    job_id = _start_scan(client, library_id)
    _scanner_pid(control)
    assert client.portal is not None
    client.portal.call(jobs.job_worker.stop)
    assert _job(factory, job_id, "queued").stage == "Resuming after server restart"
    assert jobs.job_worker._scanner._process is None
    (control / "hold").unlink()
    client.portal.call(jobs.job_worker.start)
    _until(lambda: _job(factory, job_id, "completed"))
    assert {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in source.iterdir()} == before


def test_scanner_releases_fence_after_supervisor_is_killed(tmp_path, monkeypatch):
    control = tmp_path / "control"
    control.mkdir()
    (control / "hold").touch()
    data = tmp_path / "data"
    data.mkdir()
    database = data / "disposable.db"
    url = f"sqlite:///{database.as_posix()}"
    monkeypatch.setenv("DEPOT_TEST_SCANNER_CONTROL", str(control))
    monkeypatch.setenv("DEPOT_DATA_DIR", str(data))
    monkeypatch.setenv("DEPOT_DATABASE_URL", url)
    monkeypatch.setenv("DEPOT_DEFAULT_UNREAL_PATH", "")
    monkeypatch.setenv("DEPOT_DEFAULT_UNREAL_UNC", "")
    get_settings.cache_clear()
    reset_engine_for_tests(url)
    try:
        ensure_schema(get_engine())
        factory = get_session_factory()
        source = tmp_path / "disposable-assets"
        library_id = _library(factory, source)
        _write_sources(source)
        with factory() as db:
            job = BackgroundJob(job_type="scan_library", library_id=library_id, status="running")
            db.add(job)
            db.commit()
            job_id = job.id

        supervisor = multiprocessing.get_context("spawn").Process(target=_supervise_scan, args=(database, job_id))
        supervisor.start()
        try:
            _scanner_pid(control)
            supervisor.kill()
            supervisor.join(timeout=10)
            assert supervisor.exitcode is not None
            # Startup takes the same fence before recovery requeues a running job.
            with catalog_lock(database):
                assert _job(factory, job_id, "running") is not None
                with factory() as db:
                    assert db.scalar(select(func.count(Asset.id)).where(Asset.library_id == library_id)) == 200
        finally:
            if supervisor.is_alive():
                supervisor.kill()
                supervisor.join(timeout=10)
            supervisor.close()
        with TestClient(create_app()):
            _until(lambda: _job(factory, job_id, "completed"))
        with factory() as db:
            assert db.scalar(select(func.count(Asset.id)).where(Asset.library_id == library_id)) == 240
            for table in ("assets_fts", "items_fts"):
                assert db.execute(text(f"SELECT count(*) FROM {table} WHERE {table} MATCH 'Material*'")).scalar_one() == 240
        # Verify persisted bytes with the same fresh-reader procedure used by restore.
        # SQLite 3.45.3 can report a stale FTS integrity verdict on a warmed connection.
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as reader:
            assert reader.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert reader.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        get_settings.cache_clear()


def test_preview_write_failure_preserves_published_bytes(tmp_path):
    target = tmp_path / "managed" / "cover.webp"
    with stage_preview(target) as output:
        output.write(b"previous preview")
    with pytest.raises(OSError, match="simulated disk exhaustion"):
        with stage_preview(target) as output:
            output.write(b"partial replacement")
            raise OSError(errno.ENOSPC, "simulated disk exhaustion")
    assert target.read_bytes() == b"previous preview"
    assert list(target.parent.iterdir()) == [target]


def test_checkpoint_waits_for_other_process_writer_without_blocking_search(app_client, tmp_path):
    _, factory, _ = app_client
    contender = multiprocessing.get_context("spawn").Process(target=_checkpoint_catalog, args=(tmp_path,))
    contender.start()
    try:
        with factory() as writer:
            writer.execute(text("UPDATE libraries SET name = name"))
            _until((tmp_path / "checkpoint-started").exists)
            with factory() as reader:
                assert reader.scalar(select(func.count(Library.id))) >= 1
            time.sleep(0.2)
            assert not (tmp_path / "checkpoint-finished").exists()
            writer.commit()
        _until((tmp_path / "checkpoint-finished").exists)
        contender.join(timeout=10)
        assert contender.exitcode == 0
    finally:
        if contender.is_alive():
            contender.kill()
            contender.join(timeout=10)
        contender.close()
