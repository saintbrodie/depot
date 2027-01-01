"""C8b prepared packages and approved client paths on generated sources."""

import hashlib
import io
import os
import time
from datetime import datetime, timedelta, timezone
from zipfile import ZipFile

from sqlalchemy import select

from app.config import get_settings
from app.core.security import create_api_token
from app.models import Asset, Library, User
from app.models.catalog import CatalogOccurrence
from app.models.job import BackgroundJob
from app.models.user import ApiToken
from app.services import prepared_packages
from app.services.indexer import scan_library
from app.services.jobs import job_worker
from test_automatic_catalog import _login, _snapshot


def _library(factory, root, size=1_200_000):
    content = root / "Generated Box" / "Content"
    content.mkdir(parents=True)
    file = content / "box.uasset"
    file.write_bytes(b"\xc1\x83\x2a\x9e" + b"a" * size)
    with factory() as db:
        library = Library(name="Packages", root_path=str(root), library_type="unreal", unc_path="//files.fixture/Creative")
        db.add(library)
        db.commit()
        scan_library(db, library.id, compute_dir_sizes=False)
        asset = db.scalar(select(Asset).where(Asset.library_id == library.id))
        return asset.id, file


def _request(client, item_id, headers=None):
    url = f"/api/packages/items/{item_id}"
    reviewed = client.post(url + "/preview", json={"scope": "directory_release"}, headers=headers)
    assert reviewed.is_success, reviewed.text
    return url, {"scope": "directory_release", "confirmation": reviewed.json()["confirmation"]}


def _wait(client, job_id, headers=None):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        response = client.get(f"/api/packages/{job_id}", headers=headers)
        assert response.is_success, response.text
        data = response.json()
        if data["status"] not in ("queued", "running"):
            return data
        time.sleep(.05)
    raise AssertionError("Prepared package did not finish")


def test_large_package_resumes_exact_bytes_and_refuses_expired_results(app_client, tmp_path, monkeypatch):
    client, factory, _ = app_client
    monkeypatch.setenv("DEPOT_FOLDER_BUNDLE_MAX_MIB", "1")
    monkeypatch.setenv("DEPOT_PREPARED_PACKAGE_MAX_MIB", "4")
    get_settings.cache_clear()
    _login(client)
    root = tmp_path / "Sources"
    asset_id, source = _library(factory, root)
    original = _snapshot(root)
    assert client.post(f"/api/items/{asset_id}/delivery-plan", json={"scope": "directory_release"}).status_code == 413
    url, request = _request(client, asset_id)
    queued = client.post(url, json=request)
    assert queued.status_code == 202, queued.text
    job_id = queued.json()["id"]
    status = _wait(client, job_id)
    assert status["status"] == "completed", status
    assert client.post(url, json=request).json()["id"] == job_id
    result_url = f"/api/packages/{job_id}/file"
    first = client.get(result_url, headers={"Range": "bytes=0-63"})
    assert first.status_code == 206
    etag = first.headers["etag"]
    rest = client.get(result_url, headers={"Range": "bytes=64-", "If-Range": etag})
    assert rest.status_code == 206
    data = first.content + rest.content
    assert etag == f'"{hashlib.sha256(data).hexdigest()}"'
    assert client.get(result_url, headers={"If-None-Match": etag}).status_code == 304
    assert client.get(result_url, headers={"Range": "bytes=99999999-"}).status_code == 416
    with ZipFile(io.BytesIO(data)) as archive:
        assert len(archive.namelist()) == 1
        assert archive.read(archive.namelist()[0]) == source.read_bytes()
    assert _snapshot(root) == original
    with factory() as db:
        db.get(BackgroundJob, job_id).finished_at = datetime.now(timezone.utc) - timedelta(days=8)
        db.commit()
    assert client.get(result_url).status_code == 410
    assert not prepared_packages._cache_file(job_id).exists()


def test_package_change_cancel_capacity_and_permission_revocation(app_client, tmp_path, monkeypatch):
    client, factory, _ = app_client
    _login(client)
    asset_id, source = _library(factory, tmp_path / "Sources", size=128)
    url, request = _request(client, asset_id)
    info = source.stat()
    source.write_bytes(b"\xc1\x83\x2a\x9e" + b"b" * 128)
    os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns))
    changed = client.post(url, json=request)
    if changed.status_code == 202:
        assert _wait(client, changed.json()["id"])["status"] == "failed"
    else:
        assert changed.status_code == 409
    url, request = _request(client, asset_id)
    with monkeypatch.context() as patch:
        usage = prepared_packages.shutil.disk_usage(tmp_path)
        patch.setattr(prepared_packages.shutil, "disk_usage", lambda _: type(usage)(usage.total, usage.total - 1, 1))
        assert client.post(url, json=request).status_code == 503
    queued = client.post(url, json=request).json()
    assert client.delete(f"/api/packages/{queued['id']}").is_success
    assert _wait(client, queued["id"])["status"] == "cancelled"
    assert not prepared_packages._cache_file(queued["id"]).exists()
    ready = client.post(url, json=request).json()
    assert _wait(client, ready["id"])["status"] == "completed"
    with factory() as db:
        occurrence = db.scalar(select(CatalogOccurrence).where(CatalogOccurrence.container_asset_id == asset_id))
        occurrence.allowed_operations_json = '["search"]'
        db.commit()
    assert client.get(f"/api/packages/{ready['id']}/file", headers={"Range": "bytes=8-"}).status_code == 404
    assert not prepared_packages._cache_file(ready["id"]).exists()


def test_windows_client_mapping_requires_explicit_account_and_session(app_client, tmp_path, monkeypatch):
    client, factory, _ = app_client
    _login(client)
    asset_id, _ = _library(factory, tmp_path / "Sources", size=128)
    url = f"/api/packages/location/{asset_id}"
    assert client.get(url, params={"platform": "windows"}).status_code == 404
    with factory() as db:
        admin = db.scalar(select(User).where(User.role == "admin"))
        monkeypatch.setenv("DEPOT_CLIENT_MAPPING_USER_IDS", admin.id)
        token, _ = create_api_token(db, admin, "mapping token", ["search", "download"])
    get_settings.cache_clear()
    assert client.get(url, params={"platform": "windows"}).json() == {"path": "\\\\files.fixture\\Creative\\Generated Box"}
    assert client.get(url, params={"platform": "linux"}).status_code == 404
    token_refusal = client.get(url, params={"platform": "windows"}, headers={"Authorization": f"Bearer {token}"})
    assert token_refusal.status_code == 403 and "fixture" not in token_refusal.text
    assert client.get(f"/api/assets/{asset_id}").json()["local_root_path"] is None
    assert not client.get(f"/api/assets/{asset_id}").json()["display_path"].startswith("\\\\")
    _login(client, "artist")
    assert client.get(url, params={"platform": "windows"}).status_code == 404


def test_package_is_bound_to_live_token_and_recovers_private_scratch(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    asset_id, _ = _library(factory, tmp_path / "Sources", size=128)
    with factory() as db:
        admin = db.scalar(select(User).where(User.role == "admin"))
        value, token = create_api_token(db, admin, "prepare synthetic", ["search", "download"])
        token_id = token.id
    headers = {"Authorization": f"Bearer {value}"}
    url, request = _request(client, asset_id, headers=headers)
    queued = client.post(url, json=request, headers=headers)
    assert queued.status_code == 202
    job_id = queued.json()["id"]
    status = _wait(client, job_id, headers=headers)
    assert status["status"] == "completed", status
    fake_partial = prepared_packages._cache_file(job_id, ".part")
    fake_partial.write_bytes(b"unfinished scratch fixture")
    prepared_packages.clean_prepared_packages(startup=True)
    assert not fake_partial.exists()
    path = f"/api/packages/{job_id}/file"
    assert client.get(path).status_code == 404
    assert client.get(path, headers={**headers, "Range": "bytes=0-3"}).content == b"PK\x03\x04"
    with factory() as db:
        db.get(ApiToken, token_id).is_active = False
        db.commit()
    denied = client.get(path, headers={**headers, "Range": "bytes=4-"})
    assert denied.status_code in (401, 403, 404)


def test_restart_requeues_approval_and_revocation_before_publish_discards_result(app_client, tmp_path, monkeypatch):
    client, factory, _ = app_client
    _login(client)
    asset_id, _ = _library(factory, tmp_path / "Sources", size=128)
    url, request = _request(client, asset_id)
    client.portal.call(job_worker.stop)
    try:
        queued = client.post(url, json=request)
        assert queued.status_code == 202
        job_id = queued.json()["id"]
        with factory() as db:
            db.get(BackgroundJob, job_id).status = "running"
            db.commit()
        staging = prepared_packages._cache_file(job_id, ".part")
        staging.write_bytes(b"interrupted draft")
        original = prepared_packages.execute_delivery_plan

        def revoke_after_staging(*args, **kwargs):
            result = original(*args, **kwargs)
            with factory() as db:
                occurrence = db.scalar(select(CatalogOccurrence).where(CatalogOccurrence.container_asset_id == asset_id))
                occurrence.allowed_operations_json = '["search"]'
                db.commit()
            return result

        monkeypatch.setattr(prepared_packages, "execute_delivery_plan", revoke_after_staging)
    finally:
        client.portal.call(job_worker.start)
    assert _wait(client, job_id)["status"] == "failed"
    assert not staging.exists()
    assert not prepared_packages._cache_file(job_id).exists()
