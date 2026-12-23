"""Acceptance tests for selected ZIP members, scopes and private export jobs."""

from __future__ import annotations

import io
import random
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core.security import create_api_token
from app.models import Asset, Library, User
from app.models.catalog import CatalogItem, CatalogOccurrence
from app.models.job import BackgroundJob
from app.models.user import ApiToken
from app.services.catalog import sync_physical_item
from app.services.folder_delivery import BundleError
from app.services.jobs import job_worker
from app.services.zip_members import inspect_zip, write_selected_zip


def _token(raw):
    return {"Authorization": f"Bearer {raw}"}


def _zip(path, entries, compression=ZIP_DEFLATED):
    with ZipFile(path, "w", compression=compression) as archive:
        for name, content in entries:
            archive.writestr(name, content)


@pytest.fixture
def archive_fixture(app_client):
    client, factory, root = app_client
    entries = [
        ("maps/Oak-Albedo.png", b"opaque synthetic pixel bytes"),
        ("maps/Oak-Normal.png", b"normal synthetic pixel bytes"),
        ("LICENSE.txt", b"required attribution bytes"),
        ("other/clip.mov", b"unrelated synthetic clip bytes"),
        ("other/LICENSE.txt", b"attribution for the unrelated clip"),
    ]
    paths = [root / name for name in ("Delivery A.zip", "Delivery B.zip")]
    for path in paths:
        _zip(path, entries)
    with factory() as db:
        library = db.scalar(select(Library))
        ids = []
        for path in paths:
            asset = Asset(library_id=library.id, relative_path=path.name, title=path.stem,
                          slug=path.stem, original_name=path.name, package_format="zip")
            db.add(asset)
            db.flush()
            sync_physical_item(db, library, asset)
            db.flush()
            occurrence = db.get(CatalogOccurrence, asset.id)
            occurrence.license_status = "known"
            occurrence.license_reference = "Fixture permission record"
            occurrence.allowed_operations_json = '["search","download","export"]'
            ids.append(asset.id)
        admin = db.scalar(select(User).where(User.username == "admin"))
        artist = db.scalar(select(User).where(User.username == "artist"))
        owner = create_api_token(db, admin, "owner", ["search", "export", "download"])[0]
        other = create_api_token(db, admin, "other token of same user", ["search", "export", "download"])[0]
        visitor = create_api_token(db, artist, "another reader", ["search", "export", "download"])[0]
        download = create_api_token(db, artist, "download only", ["download"])[0]
        export = create_api_token(db, artist, "export only", ["export"])[0]
    return client, factory, paths, ids, owner, other, visitor, download, export


def _members(client, asset, token):
    response = client.get(f"/api/assets/{asset}/zip-members", headers=_token(token))
    assert response.status_code == 200, response.text
    return {value["name"]: value["id"] for value in response.json()["members"]}


def _wait(client, job_id, auth):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = client.get(f"/api/jobs/{job_id}", headers=_token(auth))
        assert result.status_code == 200, result.text
        status = result.json()
        if status["status"] not in {"queued", "running"}:
            return status
        time.sleep(0.05)
    pytest.fail("ZIP export did not finish")


def test_zip_export_deduplicates_concurrent_requests_and_returns_exact_selected_bytes(archive_fixture):
    client, _, paths, ids, owner, other, visitor, download, _ = archive_fixture
    original = paths[0].read_bytes()
    mtime = paths[0].stat().st_mtime_ns
    members = _members(client, ids[0], owner)
    assert members == _members(client, ids[0], owner)
    foreign = _members(client, ids[1], owner)
    endpoint = f"/api/assets/{ids[0]}/exports"
    rejected = client.post(endpoint, json={"member_ids": [foreign["maps/Oak-Albedo.png"]]}, headers=_token(owner))
    assert rejected.status_code == 404
    selection = {"member_ids": [members["maps/Oak-Albedo.png"]]}
    assert client.post(endpoint, json=selection, headers=_token(download)).status_code == 403

    def submit():
        result = client.post(endpoint, json=selection, headers=_token(owner))
        assert result.status_code == 202, result.text
        return result.json()["job_id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: submit(), range(2)))
    assert first == second
    result = _wait(client, first, owner)
    assert result["status"] == "ready"
    assert submit() == first
    snapshot = client.get("/api/jobs/active", headers=_token(owner)).json()
    assert all(job["id"] != first for job in snapshot["active"] + snapshot["recently_finished"])
    for denied in (other, visitor):
        assert client.get(f"/api/jobs/{first}", headers=_token(denied)).status_code == 404
        assert client.get(result["download_url"], headers=_token(denied)).status_code == 404
    response = client.get(result["download_url"], headers=_token(owner))
    assert response.status_code == 200, response.text
    with ZipFile(io.BytesIO(response.content)) as delivered:
        assert set(delivered.namelist()) == {"maps/Oak-Albedo.png", "LICENSE.txt"}
        assert delivered.read("maps/Oak-Albedo.png") == b"opaque synthetic pixel bytes"
        assert delivered.read("LICENSE.txt") == b"required attribution bytes"
    assert paths[0].read_bytes() == original and paths[0].stat().st_mtime_ns == mtime


def test_export_only_cannot_download_and_license_change_invalidates_cache(archive_fixture):
    client, factory, _, ids, owner, _, _, download, export = archive_fixture
    member = _members(client, ids[0], owner)["maps/Oak-Normal.png"]
    endpoint = f"/api/assets/{ids[0]}/exports"
    selection = {"member_ids": [member]}
    result = client.post(endpoint, json=selection, headers=_token(export))
    assert result.status_code == 202, result.text
    job_id = result.json()["job_id"]
    ready = _wait(client, job_id, export)
    assert ready["status"] == "ready" and ready["download_url"] is None
    assert client.get(f"/api/exports/{job_id}/download", headers=_token(export)).status_code == 403
    assert client.get(f"/api/exports/{job_id}/download", headers=_token(download)).status_code == 403

    result = client.post(endpoint, json=selection, headers=_token(owner))
    assert result.status_code == 202
    job_id = result.json()["job_id"]
    ready = _wait(client, job_id, owner)
    assert ready["status"] == "ready"
    with factory() as db:
        occurrence = db.get(CatalogOccurrence, ids[0])
        occurrence.license_reference = "Amended fixture record"
        occurrence.policy_revision = "2"
        db.commit()
    assert client.get(ready["download_url"], headers=_token(owner)).status_code == 409
    with factory() as db:
        db.get(CatalogOccurrence, ids[0]).allowed_operations_json = '["search"]'
        db.commit()
    assert client.get(ready["download_url"], headers=_token(owner)).status_code == 404
    with factory() as db:
        token = db.scalar(select(ApiToken).where(ApiToken.name == "owner"))
        token.is_active = False
        db.commit()
    assert client.get(ready["download_url"], headers=_token(owner)).status_code == 401


def test_restricted_member_does_not_leak_through_whole_archive_or_legacy_manifest(archive_fixture):
    client, factory, _, ids, owner, _, _, _, _ = archive_fixture
    asset_id = ids[0]
    members = _members(client, asset_id, owner)
    restricted_id = members["other/clip.mov"]
    with factory() as db:
        asset = db.get(Asset, asset_id)
        db.add(CatalogItem(id=restricted_id, library_id=asset.library_id,
                           kind="footage", format="mov", handler_id="zip", handler_revision="1"))
        db.flush()
        db.add(CatalogOccurrence(id=restricted_id, item_id=restricted_id, container_asset_id=asset_id,
                                 member_key="other/clip.mov", source_revision="fixture",
                                 license_status="restricted", allowed_operations_json="[]"))
        db.commit()
    assert restricted_id not in _members(client, asset_id, owner).values()
    assert client.get(f"/api/assets/{asset_id}/manifest", headers=_token(owner)).status_code == 404
    assert client.get(f"/api/downloads/assets/{asset_id}", headers=_token(owner)).status_code == 404
    result = client.post(
        f"/api/assets/{asset_id}/exports", json={"member_ids": [members["maps/Oak-Albedo.png"]]},
        headers=_token(owner),
    )
    ready = _wait(client, result.json()["job_id"], owner)
    assert ready["status"] == "ready"
    assert client.get(ready["download_url"], headers=_token(owner)).status_code == 200


def test_zip_jobs_recover_after_restart_expire_and_cancel_privately(archive_fixture):
    client, factory, _, ids, owner, other, _, _, _ = archive_fixture
    members = _members(client, ids[0], owner)
    endpoint = f"/api/assets/{ids[0]}/exports"
    client.portal.call(job_worker.stop)
    cancelled = client.post(endpoint, json={"member_ids": [members["maps/Oak-Albedo.png"]]}, headers=_token(owner))
    assert cancelled.status_code == 202
    cancel_id = cancelled.json()["job_id"]
    cancel_url = f"/api/jobs/{cancel_id}/cancel"
    assert client.post(cancel_url, headers=_token(other)).status_code == 404
    assert client.post(cancel_url, headers=_token(owner)).json()["status"] == "cancelled"
    request = {"member_ids": [members["maps/Oak-Normal.png"]]}
    resumable = client.post(endpoint, json=request, headers=_token(owner))
    assert resumable.status_code == 202
    resume_id = resumable.json()["job_id"]
    with factory() as db:
        db.get(BackgroundJob, resume_id).status = "running"
        db.commit()
    client.portal.call(job_worker.start)
    ready = _wait(client, resume_id, owner)
    assert ready["status"] == "ready"
    assert client.get(f"/api/jobs/{cancel_id}", headers=_token(owner)).json()["status"] == "cancelled"

    with factory() as db:
        finished = db.get(BackgroundJob, resume_id)
        finished.finished_at = datetime.now(timezone.utc) - timedelta(seconds=20)
        db.commit()
    assert client.get(f"/api/jobs/{resume_id}", headers=_token(owner)).json()["status"] == "ready"
    with factory() as db:
        finished = db.get(BackgroundJob, resume_id)
        finished.finished_at = datetime.now(timezone.utc) - timedelta(seconds=get_settings().zip_export_ttl_seconds + 1)
        db.commit()
    assert client.get(f"/api/jobs/{resume_id}", headers=_token(owner)).json()["status"] == "expired"
    assert client.get(ready["download_url"], headers=_token(owner)).status_code == 410
    retried = client.post(endpoint, json=request, headers=_token(owner))
    assert retried.status_code == 202 and retried.json()["job_id"] == resume_id
    assert _wait(client, resume_id, owner)["status"] == "ready"


def test_zip_quota_evicts_old_results_and_changed_sources_need_a_new_export(archive_fixture, monkeypatch):
    client, _, paths, ids, owner, _, _, _, _ = archive_fixture
    monkeypatch.setattr(get_settings(), "zip_export_cache_mib", 1)
    payload = random.Random(0).randbytes(700 * 1024)
    for path in paths:
        _zip(path, [("large-map.png", payload)], ZIP_STORED)
    results = []
    for asset_id in ids:
        members = _members(client, asset_id, owner)
        response = client.post(
            f"/api/assets/{asset_id}/exports", json={"member_ids": [members["large-map.png"]]},
            headers=_token(owner),
        )
        assert response.status_code == 202
        job = _wait(client, response.json()["job_id"], owner)
        assert job["status"] == "ready"
        results.append(job)
    assert client.get(results[0]["download_url"], headers=_token(owner)).status_code == 410
    assert client.get(results[1]["download_url"], headers=_token(owner)).status_code == 200
    _zip(paths[1], [("large-map.png", payload + b"amended")], ZIP_STORED)
    assert client.get(results[1]["download_url"], headers=_token(owner)).status_code == 409
    new_members = _members(client, ids[1], owner)
    assert new_members == members
    retried = client.post(
        f"/api/assets/{ids[1]}/exports", json={"member_ids": [new_members["large-map.png"]]},
        headers=_token(owner),
    )
    assert retried.status_code == 202 and retried.json()["job_id"] != results[1]["job_id"]


def test_corrupt_zip_member_bytes_fail_without_a_result(archive_fixture):
    client, _, paths, ids, owner, _, _, _, _ = archive_fixture
    payload = b"test data remains deliberately invalid"
    _zip(paths[0], [("bad.txt", payload)], ZIP_STORED)
    paths[0].write_bytes(paths[0].read_bytes().replace(payload, b"!" * len(payload)))
    members = _members(client, ids[0], owner)
    response = client.post(f"/api/assets/{ids[0]}/exports", json={"member_ids": [members["bad.txt"]]},
                           headers=_token(owner))
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    assert _wait(client, job_id, owner)["status"] == "failed"
    cache = get_settings().archive_cache_dir / "zip_exports"
    assert not (cache / f"{job_id}.zip").exists()
    assert not list(cache.glob("*.part"))


@pytest.mark.parametrize("kind", [
    "bad-name", "duplicate", "link", "ratio", "truncated", "missing-format", "encrypted",
])
def test_zip_component_inventory_fails_as_a_unit(tmp_path, kind):
    path = tmp_path / "synthetic.zip"
    entries = [("safe/texture.png", b"placeholder image")]
    if kind == "bad-name":
        entries.append(("aux.txt", b"ordinary dummy bytes"))
    elif kind == "duplicate":
        entries.append(("safe/Texture.png", b"another ordinary file"))
    elif kind == "link":
        info = ZipInfo("linked-asset")
        info.create_system = 3
        info.external_attr = 0o120777 << 16
        entries.append((info, b"fixture-label"))
    elif kind == "ratio":
        entries.append(("uniform.txt", b"x" * (1024 * 1024)))
    _zip(path, entries)
    if kind == "truncated":
        path.write_bytes(path.read_bytes()[:-8])
    elif kind == "missing-format":
        path.write_bytes(b"fixture container with unsupported contents")
    elif kind == "encrypted":
        # Mark a harmless fixture as sealed so the reader must refuse it before any member read.
        data = bytearray(path.read_bytes())
        central_flags = data.index(b"PK\x01\x02") + 8
        data[central_flags] |= 1
        path.write_bytes(data)
    with path.open("rb") as source, pytest.raises(BundleError):
        inspect_zip(source, "catalog-fixture")


def test_zip_missing_bytes_are_never_a_verified_result(tmp_path, monkeypatch):
    from app.services import zip_members

    path = tmp_path / "fixture.zip"
    _zip(path, [("first.txt", b"fixture bytes")])
    with path.open("rb") as source:
        member, = inspect_zip(source, "fixture")
        with pytest.raises(BundleError, match="cancelled"):
            write_selected_zip(source, io.BytesIO(), "fixture", frozenset({member.id}), lambda: True)
        with monkeypatch.context() as limited:
            limited.setattr(zip_members, "_MAX_ENTRIES", 0)
            with pytest.raises(BundleError, match="inspection limit"):
                inspect_zip(source, "fixture")
