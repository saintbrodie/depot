"""Explicit Windows/local capacity replay. Run separately from routine pytest."""

import shutil
import time
from zipfile import ZipFile

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import Asset, Library
from app.services.indexer import scan_library
from app.services.prepared_packages import _cache_file
from test_automatic_catalog import _login
from test_prepared_packages import _request


@pytest.mark.parametrize("size", (138 * 2**20, 635 * 2**20, int(1.4 * 2**30), 4 * 2**30 + 65536),
                         ids=("138-MiB", "635-MiB", "1.4-GiB", "ZIP64-member"))
def test_generated_prepared_capacity(app_client, tmp_path, monkeypatch, size):
    client, factory, _ = app_client
    free = shutil.disk_usage(tmp_path)
    if free.free - free.total // 10 < 3 * size:
        pytest.skip("Disposable scratch does not have enough free space above the configured reserve")
    monkeypatch.setenv("DEPOT_PREPARED_PACKAGE_MAX_MIB", "6144")
    get_settings.cache_clear()
    _login(client)
    root = tmp_path / "Sources"
    path = root / "Generated Pack" / "Content" / "Payload.uasset"
    path.parent.mkdir(parents=True)
    with path.open("wb") as handle:
        handle.write(b"\xc1\x83\x2a\x9e")
        handle.truncate(size)
    original = path.stat()
    try:
        with factory() as db:
            library = Library(name="Generated capacity", library_type="unreal", root_path=str(root))
            db.add(library)
            db.commit()
            scan_library(db, library.id, compute_dir_sizes=False)
            item_id = db.scalar(select(Asset.id).where(Asset.library_id == library.id))
        started = time.monotonic()
        url, body = _request(client, item_id)
        queued = client.post(url, json=body)
        assert queued.status_code == 202, queued.text
        job_id = queued.json()["id"]
        try:
            deadline = started + 300
            while time.monotonic() < deadline:
                status = client.get(f"/api/packages/{job_id}").json()
                if status["status"] not in ("queued", "running"):
                    break
                time.sleep(.4)
            assert status["status"] == "completed", status
            with ZipFile(_cache_file(job_id)) as archive:
                record, = archive.infolist()
                assert record.file_size == size
                if size > 4 * 2**30:
                    assert record.extract_version >= 45
                with archive.open(record) as member:
                    assert member.read(4) == b"\xc1\x83\x2a\x9e"
            result = client.get(f"/api/packages/{job_id}/file", headers={"Range": "bytes=-64"})
            assert result.status_code == 206 and len(result.content) == 64
            assert path.stat().st_size == size and path.stat().st_mtime_ns == original.st_mtime_ns
            print(f"Prepared {size} source bytes in {time.monotonic() - started:.2f} seconds.")
        finally:
            client.delete(f"/api/packages/{job_id}")
    finally:
        path.unlink(missing_ok=True)
        get_settings.cache_clear()
