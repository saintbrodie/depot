"""Ownership review on an isolated catalog and generated source trees."""
from __future__ import annotations

import builtins
import hashlib
import io
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.models import Asset, Library
from app.models.job import BackgroundJob
from app.services import library_scope, scan_process
from app.services.indexer import reindex_single_asset, scan_library


@pytest.fixture()
def connected(app_client, tmp_path):
    client, factory, fixture = app_client
    parent = tmp_path / "Creative"
    parent.mkdir()
    child = fixture.rename(parent / "Unreal")
    with factory() as db:
        lib = db.scalar(select(Library))
        lib.root_path = str(child)
        lib.scan_schedule_cron = "0 2 * * *"
        child_id = lib.id
        db.commit()
    for peer in ("Unreal Extras", "Logos/Unreal"):
        directory = parent / peer
        directory.mkdir(parents=True)
        (directory / "mark.txt").write_text("synthetic", encoding="utf-8")
    assert client.post("/api/auth/login", json={
        "username": "admin", "password": "test-admin-pass-123",
    }).status_code == 200
    return client, factory, parent, child_id


def request_for(path, **fields):
    return {"name": "Synthetic collection", "root_path": str(path), **fields}


def test_review_parent_and_scan_without_entering_managed_child(connected, monkeypatch):
    client, factory, parent, child_id = connected
    child = parent / "Unreal"
    def inventory(db):
        rows = db.scalars(select(Asset).where(Asset.library_id == child_id)).all()
        return sorted((a.id, sorted(v.id for v in a.versions), sorted(l.id for l in a.links)) for a in rows)
    with factory() as db:
        scan_library(db, child_id)
        before = inventory(db)
        assert (len(before), sum(len(v) for _, v, _ in before), sum(len(l) for _, _, l in before)) == (9, 11, 6)
    asset = before[0][0]
    endpoint = f"/api/assets/{asset}"
    assert client.post(f"/api/favorites/{asset}").is_success
    assert client.post(endpoint + "/tags", json={"name": "Synthetic tag"}).is_success
    assert client.post(endpoint + "/notes", json={"content": "Synthetic note"}).is_success
    collection = client.post("/api/collections", json={"name": "Synthetic collection"}).json()["id"]
    assert client.post(f"/api/collections/{collection}/assets", json={"asset_id": asset}).is_success
    artwork = io.BytesIO()
    Image.new("RGB", (128, 128), "blue").save(artwork, "PNG")
    assert client.post(endpoint + "/cover", files={"file": ("cover.png", artwork.getvalue(), "image/png")}).is_success
    detail = client.get(endpoint).json()
    def snapshot():
        return {p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest())
                for p in parent.rglob("*") if p.is_file()}
    original = snapshot()
    def guarded(fn):
        def check(path, *args, **kwargs):
            if isinstance(path, (str, Path)):
                assert not Path(path).is_relative_to(child), f"access to reserved tree: {path}"
            return fn(path, *args, **kwargs)
        return check
    with monkeypatch.context() as guard:
        for module, method in ((os, "scandir"), (io, "open"), (builtins, "open")):
            guard.setattr(module, method, guarded(getattr(module, method)))
        body = request_for(parent)
        assert client.post("/api/libraries", json=body).status_code == 409
        review = client.post("/api/libraries/plan", json=body).json()
        assert review["can_apply"]
        assert review["effective_discovery_config"]["exclude_paths"] == ["Unreal"]
        saved = client.post("/api/libraries", json={**body, "confirmation": review["confirmation"]})
        assert saved.status_code == 201, saved.text
        lib_id = saved.json()["id"]
        assert client.post(f"/api/libraries/{lib_id}/dry-run", json={"compute_dir_sizes": True}).is_success
        with factory() as db:
            for _ in range(2):
                scan_library(db, lib_id)
            reindex_single_asset(db, db.scalar(select(Asset.id).where(Asset.library_id == lib_id)))
            assert set(db.scalars(select(Asset.relative_path).where(Asset.library_id == lib_id))) == {
                "Logos/Unreal/mark.txt", "Unreal Extras/mark.txt",
            }
            assert inventory(db) == before
            assert db.get(Library, child_id).scan_schedule_cron == "0 2 * * *"
    assert snapshot() == original
    after = client.get(endpoint).json()
    # The detail endpoint records each view, including these two assertions.
    for record in (detail, after):
        record.pop("view_count")
        record.pop("updated_at")
    assert after == detail


def test_root_relations_limits_and_reservations(connected):
    client, _, parent, child_id = connected
    def plan(path, **fields):
        return client.post("/api/libraries/plan", json=request_for(path, **fields))
    assert client.patch(f"/api/libraries/{child_id}", json={"enabled": False}).is_success
    for path, code in ((parent / "Unreal", "duplicate_root"), (parent / "Unreal/Animations", "owned_by_parent")):
        review = plan(path).json()
        assert not review["can_apply"] and review["confirmation"] is None
        assert code in {item["code"] for item in review["conflicts"]}
    assert not plan(parent, library_type="unreal").json()["can_apply"]
    assert plan(parent / "Logos").json()["can_apply"]
    assert not plan(parent, discovery_config={"exclude_paths": [str(i) for i in range(64)]}).json()["can_apply"]
    assert plan(parent / "absent").status_code == 422
    assert not plan(parent, unc_path="invalid").json()["can_apply"]
    assert not plan(parent.parent).is_success  # contains the disposable catalog
    (parent / "Unreal").rename(parent / "Detached")
    assert plan(parent).json()["effective_discovery_config"]["exclude_paths"] == ["Unreal"]


def test_changed_topology_replay_and_mutation_paths(connected):
    client, _, parent, child_id = connected
    body = request_for(parent)
    review = client.post("/api/libraries/plan", json=body).json()
    sibling = client.post("/api/libraries", json=request_for(parent / "Logos")).json()
    stale = client.post("/api/libraries", json={**body, "confirmation": review["confirmation"]})
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "stale_plan"
    review = client.post("/api/libraries/plan", json=body).json()
    approved = {**body, "confirmation": review["confirmation"]}
    lib_id = client.post("/api/libraries", json=approved).json()["id"]
    assert client.post("/api/libraries", json=approved).status_code == 409
    for action in ("preview", "apply"):
        assert client.post(f"/api/libraries/{lib_id}/discovery-policy/{action}", json={
            "discovery_config": {}, "confirmation": "x",
        }).status_code == 409
        assert client.post(f"/api/libraries/{sibling['id']}/relocate/{action}", json={
            "new_root_path": str(parent / "Unreal"),
        }).status_code == 409
    client.post("/api/auth/logout")
    assert client.post("/api/libraries/plan", json=body).status_code in (401, 403)


_serve = scan_process._serve_scans


def _guarded_worker(connection, path, settings):
    reserved = Path(settings.default_unreal_path).parent / "Creative" / "Unreal"
    def record(event, args):
        if event in ("open", "os.scandir", "os.listdir") and isinstance(args[0], str):
            if Path(args[0]).is_relative_to(reserved):
                (path.parent / "reserved-access").touch()
    sys.addaudithook(record)
    _serve(connection, path, settings)


def test_concurrent_saves_one_worker_one_job(connected, monkeypatch):
    client, factory, parent, _ = connected
    monkeypatch.setattr(scan_process, "_serve_scans", _guarded_worker)
    body = request_for(parent, auto_scan=True)
    body["confirmation"] = client.post("/api/libraries/plan", json=body).json()["confirmation"]
    barrier = Barrier(2)
    def save():
        with_session = TestClient(client.app)
        try:
            with_session.cookies.update(client.cookies)
            barrier.wait(timeout=10)
            return with_session.post("/api/libraries", json=body)
        finally:
            with_session.close()
    with ThreadPoolExecutor(2) as pool:
        replies = [f.result() for f in [pool.submit(save), pool.submit(save)]]
    assert sorted(r.status_code for r in replies) == [201, 409]
    saved = next(r.json() for r in replies if r.is_success)
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        with factory() as db:
            job = db.scalars(select(BackgroundJob).where(BackgroundJob.library_id == saved["id"])).one()
            assert job.id == saved["scan_job_id"]
            status = job.status
        if status not in ("queued", "running"):
            break
        time.sleep(0.1)
    assert status == "completed"
    assert not (parent.parent / "depot_data" / "reserved-access").exists()


def test_mapped_alias_and_case_component_boundaries():
    p = PureWindowsPath
    parent = library_scope.Root((p("X:/Creative"), p("//server/share/Creative")), None, None)
    child = library_scope.Root((p("//server/share/creative/Unreal"),), None, None)
    row = library_scope.Reservation("child", "Engine", "unused", None, "unreal", "{}", True, True)
    plan = library_scope.resolve_scope(parent, "automatic", {"case_sensitive": False}, [(row, child)])
    assert plan["effective_discovery_config"]["exclude_paths"] == ["Unreal"]
    assert library_scope.relative(p("X:/Unreal Extras"), p("X:/Unreal"), False) is None
    assert library_scope.relative(p("X:/unreal"), p("X:/Unreal"), True) is None


def test_review_redacts_ungranted_owner_and_expires(connected):
    from app.models.catalog import CatalogLibraryPolicy

    client, factory, root, child_id = connected
    with factory() as db:
        db.add(CatalogLibraryPolicy(library_id=child_id, revision="synthetic"))
        db.commit()
    reply = client.post("/api/libraries/plan", json=request_for(root)).json()
    assert reply["conflicts"][0]["code"] == "reserved_scope"
    assert "Unreal" not in str(reply) and child_id not in str(reply)
    expired = library_scope.confirmation({}, int(time.time()) - 901)
    assert not library_scope.confirmed(expired, {})
    assert not library_scope.confirmed(library_scope.confirmation({"principal": "one"}), {"principal": "two"})


def test_excluded_child_registration_and_obsolete_skip_review(connected, tmp_path):
    client, factory, root, child_id = connected
    body = request_for(root, discovery_config={"exclude_paths": ["Future", "Unreal/Archive"]})
    review = client.post("/api/libraries/plan", json=body).json()
    parent = client.post("/api/libraries", json={**body, "confirmation": review["confirmation"]}).json()
    assert parent["discovery_config"]["exclude_paths"] == ["Future", "Unreal"]
    (root / "Future").mkdir()
    assert client.post("/api/libraries", json=request_for(root / "Future")).status_code == 201
    # An older catalog can already contain overlapping disabled roots.
    with factory() as db:
        legacy = Library(name="Old connection", root_path=str(root / "Logos"), enabled=False)
        db.add(legacy)
        db.commit()
        legacy_id = legacy.id
    assert client.patch(f"/api/libraries/{legacy_id}", json={"enabled": True}).status_code == 409
    assert client.delete(f"/api/libraries/{legacy_id}").is_success
    moved = tmp_path / "Moved"
    moved.mkdir()
    assert client.post(f"/api/libraries/{child_id}/relocate/apply", json={"new_root_path": str(moved)}).is_success
    report = client.post(f"/api/libraries/{parent['id']}/discovery-policy/preview",
                         json={"discovery_config": parent["discovery_config"]}).json()
    assert report["obsolete_managed_exclusions"] == ["Unreal"]
    assert "Unreal" in client.get(f"/api/libraries/{parent['id']}").json()["discovery_config"]["exclude_paths"]
