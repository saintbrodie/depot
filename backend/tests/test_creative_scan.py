"""C4 acceptance against isolated, generated read-only source trees."""
import json
import time
import tracemalloc

import pytest
from sqlalchemy import select

from app.models import Asset, Library
from app.models.job import BackgroundJob
from app.services import scan_checkpoint
from app.services.indexer import scan_library


def test_subtree_scan_cannot_reconcile_peers_or_enter_skipped_branches(app_client, tmp_path):
    client, factory, _ = app_client
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).is_success
    root = tmp_path / "Footage"
    for name in ("Camera A", "Camera B", "Reserved"):
        directory = root / name
        directory.mkdir(parents=True)
        (directory / "clip.txt").write_bytes(name.encode())
    lib = client.post("/api/libraries", json={"name": root.name, "root_path": str(root),
                      "discovery_config": {"exclude_paths": ["Reserved"]}}).json()["id"]
    with factory() as db:
        assert scan_library(db, lib)["discovered"] == 2
    url = f"/api/libraries/{lib}/scan"
    for path in ("Reserved", "../Footage", "Camera A/clip.txt", "."):
        assert client.post(url, json={"subtree": path}).status_code == 422
    with factory() as db:
        assert not db.scalar(select(BackgroundJob.id))
    # Both files disappear from the generated fixture. Only Camera A is rescanned.
    for name in ("Camera A", "Camera B"):
        (root / name / "clip.txt").rename(tmp_path / (name + ".txt"))
    (root / "Camera A" / "new.txt").write_bytes(b"new clip")
    response = client.post(url, json={"subtree": "Camera A"})
    assert response.is_success, response.text
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        with factory() as db:
            job = db.get(BackgroundJob, response.json()["job_id"])
            if job.status not in ("running", "queued"):
                assert job.status == "completed", job.error_message
                result = json.loads(job.result_json)
                assert result["coverage"]["subtree"] == "Camera A"
                assert result["marked_missing"] == 1
                break
        time.sleep(.1)
    else:
        raise AssertionError("Subtree scan did not finish")
    with factory() as db:
        states = dict(db.execute(select(Asset.relative_path, Asset.availability_status).where(Asset.library_id == lib)).all())
        assert states == {"Camera A/clip.txt": "missing", "Camera A/new.txt": "available", "Camera B/clip.txt": "available"}


def test_large_folder_limits_pending_probes_and_cancels(tmp_path, monkeypatch):
    from app.services import automatic_discovery
    from app.services.handler_contracts import DiscoveryRequest, ReadOnlyLibrary

    source = tmp_path / "Sources"
    source.mkdir()
    for i in range(14_000):
        (source / f"sample{i:05}.txt").touch()
    excluded = source / "Engine"
    for i in range(60):
        (excluded / f"Plugin{i}" / "Content" / "Internal").mkdir(parents=True)
    submitted = []
    progress = []
    cancel_at = []

    class ProbePool:
        def __init__(self, max_workers):
            assert max_workers == 2

        def submit(self, probe, entry, directory):
            assert directory == source
            if not submitted:
                cancel_at.append(time.perf_counter())
            submitted.append(entry.name)
            return None  # Cancellation is checked before consuming the first result.

        def shutdown(self, **kwargs):
            assert kwargs.get("cancel_futures")

    monkeypatch.setattr(automatic_discovery, "ThreadPoolExecutor", ProbePool)
    handler = automatic_discovery.AutomaticDiscoveryHandler({"scan_concurrency": 2, "exclude_paths": ["Engine"]}, None)
    tracemalloc.start()
    try:
        result = handler.discover(ReadOnlyLibrary("synthetic", source),
                                  DiscoveryRequest(cancelled=lambda: bool(submitted), on_progress=progress.append))
        latency = time.perf_counter() - cancel_at[0]
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result.coverage.status.value == "cancelled"
    assert 0 < len(submitted) <= 4
    assert progress and progress[-1]["entries_scanned"] >= 14000
    print(f"Wide folder: {len(submitted)} pending, {peak / 2**20:.1f} MiB Python heap, {latency:.3f} s cancellation")


@pytest.mark.parametrize("change", ["root", "scope", "sentinel", "handler"])
def test_interrupted_batch_and_changed_resume_preserve_prior_catalog(app_client, tmp_path, monkeypatch, change):
    _, factory, _ = app_client
    root = tmp_path / "Journal"
    root.mkdir()
    marker = root / ".mount"
    marker.write_bytes(b"fixture one")
    old = root / "Earlier.txt"
    old.write_bytes(b"keep this identity")
    with factory() as db:
        library = Library(name="Journal", root_path=str(root), library_type="automatic",
                          discovery_config_json=json.dumps({"mount_sentinel": ".mount"}))
        db.add(library)
        db.commit()
        lib_id = library.id
        scan_library(db, lib_id)
        previous_id = db.scalar(select(Asset.id).where(Asset.library_id == lib_id, Asset.relative_path == old.name))
        job = BackgroundJob(library_id=lib_id, job_type="scan_library", status="running", payload_json="{}")
        db.add(job)
        db.commit()
        run_id = job.id
    old.rename(tmp_path / "Earlier.txt")
    for index in range(25):
        (root / f"New{index}.txt").write_bytes(b"fixture sample")
    def interrupt(*args):
        raise RuntimeError("interrupted before batch commit")
    with monkeypatch.context() as crash:
        crash.setattr(scan_checkpoint.ScanCheckpoint, "record", interrupt)
        with factory() as db, pytest.raises(RuntimeError, match="before batch commit"):
            scan_library(db, lib_id, job_id=run_id)
    with factory() as db:
        assert not db.scalar(select(Asset.id).where(Asset.library_id == lib_id, Asset.relative_path.like("New%")))
        assert db.get(Asset, previous_id).availability_status == "available"
        lib = db.get(Library, lib_id)
        if change == "root":
            moved = root.rename(tmp_path / "Moved")
            lib.root_path = str(moved)
        elif change == "scope":
            lib.discovery_config_json = json.dumps({"mount_sentinel": ".mount", "exclude_paths": ["Skipped"]})
        elif change == "sentinel":
            marker.write_bytes(b"another synthetic mount")
        else:
            monkeypatch.setattr(scan_checkpoint, "INVENTORY_REVISION", scan_checkpoint.INVENTORY_REVISION + 1)
        db.commit()
        outcome = scan_library(db, lib_id, job_id=run_id)
        checkpoint = json.loads(db.get(BackgroundJob, run_id).payload_json)["inventory_checkpoint"]
        assert checkpoint["recovery"] == "replan" and checkpoint["attempt"] == 2
        assert outcome["status"] == "partial" and outcome["marked_missing"] == 0
        assert db.get(Asset, previous_id).availability_status == "available"
