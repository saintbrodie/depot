"""I8 and I9 against generated sources and a disposable catalog."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
import time
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models import Asset, Library, User
from app.models.catalog import CatalogLibraryGrant, CatalogLibraryPolicy
from app.models.job import BackgroundJob
from app.services.indexer import scan_library
from app.core.security import create_api_token
from app.mcp_server.server import invoke_tool


def _login(client, artist=False):
    credentials = ("artist", "artist-pass-123") if artist else ("admin", "test-admin-pass-123")
    assert client.post("/api/auth/login", json=dict(zip(("username", "password"), credentials))).is_success


def _location(path: Path):
    path.mkdir(parents=True)
    (path / "shared.txt").write_bytes(path.name.encode())
    return {"name": path.name, "root_path": str(path), "auto_scan": False}


def _plan(client, body):
    reply = client.post("/api/library-sets/plan", json=body)
    assert reply.is_success, reply.text
    return reply.json()


def test_atomic_multi_location_review_and_reuse(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    roots = [_location(tmp_path / name) for name in ("Art", "Audio", "Existing")]
    existing = client.post("/api/libraries", json=roots[2]).json()["id"]
    body = {"request_id": str(uuid4()), "name": "Studio", "shared_with_team": True,
            "members": [{"location": r} for r in roots[:2]] + [{"library_id": existing}]}
    plan = _plan(client, body)
    assert plan["confirmation"]
    reply = client.post("/api/library-sets", json={**body, "confirmation": plan["confirmation"]})
    assert reply.status_code == 201, reply.text
    result = reply.json()
    assert [m["name"] for m in result["members"]] == ["Art", "Audio", "Existing"]
    assert client.post("/api/library-sets", json={**body, "confirmation": plan["confirmation"]}).json()["id"] == result["id"]
    ids = [m["library_id"] for m in result["members"]]
    outside = client.post("/api/libraries", json=_location(tmp_path / "Outside")).json()["id"]
    with factory() as db:
        assert not db.scalar(select(BackgroundJob.id).where(BackgroundJob.library_id.in_(ids)))
        for physical in ids:
            scan_library(db, physical)
        scan_library(db, outside)
        records = db.scalars(select(Asset).where(Asset.library_id.in_(ids))).all()
        assert len({r.id for r in records if r.relative_path == "shared.txt"}) == 3
        admin = db.scalar(select(User).where(User.username == "admin"))
        db.add(CatalogLibraryPolicy(library_id=ids[1], revision="fixture-private"))
        for op in ("admin", "search"):
            db.add(CatalogLibraryGrant(library_id=ids[1], user_id=admin.id, operation=op))
        db.commit()
    smart = client.post("/api/smart-collections", json={"name": "Set results", "scope": "team",
                        "definition": {"library_set_id": result["id"]}})
    assert smart.status_code == 201 and smart.json()["asset_count"] == 3
    _login(client, artist=True)
    params = {"library_set_id": result["id"]}
    summary = client.get("/api/library-sets/" + result["id"]).json()
    assert [m["name"] for m in summary["members"]] == ["Art", "Existing"]
    assert "revision" not in summary
    search = client.get("/api/assets", params=params).json()
    assert search["total"] == 2
    assert {r["id"] for r in search["facets"]["libraries"]} == {ids[0], ids[2]}
    assert client.get("/api/assets", params={**params, "library_id": ids[1]}).json()["total"] == 0
    ctx = client.post("/api/search/context", json={**params, "mode": "keyword"}).json()
    assert {c["library_id"] for c in ctx["candidates"]} == {ids[0], ids[2]}
    with factory() as db:
        artist = db.scalar(select(User).where(User.username == "artist"))
        token, _ = create_api_token(db, artist, "set fixture", ["search"])
        mcp = invoke_tool(db, "search_asset_context", {**params, "mode": "keyword"}, api_token=token)
        assert {c["id"] for c in mcp["candidates"]} == {c["id"] for c in ctx["candidates"]}
    assert client.get("/api/smart-collections/" + smart.json()["id"]).json()["total"] == 2
    assert client.get("/api/assets/folders", params=params).json()["total_asset_count"] == 2
    assert client.get("/api/assets", params={**params, "library_id": outside}).json()["total"] == 0
    assert client.get("/api/assets", params={"library_set_id": str(uuid4())}).status_code == 404
    _login(client)
    moved = tmp_path / "NewArtLocation"
    (tmp_path / "Art").rename(moved)
    for action in ("preview", "apply"):
        relocation = client.post(f"/api/libraries/{ids[0]}/relocate/{action}", json={"new_root_path": str(moved)})
        assert relocation.is_success, relocation.text
    assert client.get("/api/assets", params={**params, "library_id": ids[0]}).json()["total"] == 1
    url = f"/api/library-sets/{result['id']}/members/{existing}"
    assert client.delete(url, params={"revision": result["revision"]}).is_success
    assert client.get(f"/api/libraries/{existing}").is_success
    with factory() as db:
        assert db.scalar(select(Asset.id).where(Asset.library_id == existing))


def test_failed_member_rolls_back_and_stale_sets_do_not_enqueue(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    members = [{"location": {**_location(tmp_path / name), "auto_scan": True}} for name in ("Assets", "Music")]
    body = {"request_id": str(uuid4()), "name": "Pilot", "members": members}
    plan = _plan(client, body)
    (tmp_path / "Music").rename(tmp_path / "Offline")
    assert client.post("/api/library-sets", json={**body, "confirmation": plan["confirmation"]}).status_code in (409, 422)
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(Library).where(Library.name.in_(("Assets", "Music")))) == 0
        assert db.scalar(select(func.count()).select_from(BackgroundJob)) == 0
    (tmp_path / "Offline").rename(tmp_path / "Music")
    duplicate = {**body, "members": [members[0], members[0]]}
    assert not _plan(client, duplicate)["confirmation"]
    overlap = {**body, "members": [members[0], {"location": _location(tmp_path / "Assets" / "Managed")}]}
    reviewed = _plan(client, overlap)
    assert reviewed["members"][0]["managed_exclusions"][0]["relative_path"] == "Managed"
    saved = client.post("/api/library-sets", json={**overlap, "confirmation": reviewed["confirmation"]}).json()
    assert saved["members"][0]["scan_job_id"] and not saved["members"][1]["scan_job_id"]
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(BackgroundJob)) == 1


def test_disconnected_member_retry_keeps_other_connection_searchable(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    body = {"request_id": str(uuid4()), "name": "Edit bays", "members": [
        {"location": _location(tmp_path / name)} for name in ("East", "West")
    ]}
    saved = client.post("/api/library-sets", json={**body, "confirmation": _plan(client, body)["confirmation"]}).json()
    east, west = [m["library_id"] for m in saved["members"]]
    with factory() as db:
        scan_library(db, east)
        scan_library(db, west)

    def wait_job(job_id):
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            with factory() as db:
                state = db.get(BackgroundJob, job_id).status
                if state not in ("queued", "running"):
                    assert state == "completed"
                    return
            time.sleep(.1)
        raise AssertionError("Timed out waiting for synthetic member scan")

    path = "/api/library-sets/" + saved["id"]
    (tmp_path / "West").rename(tmp_path / "Detached")
    wait_job(client.post(f"/api/libraries/{west}/scan", json={}).json()["job_id"])
    failed = client.get(path).json()["members"][1]
    assert failed["can_retry"] and failed["health_status"] == "offline"
    assert client.get("/api/assets", params={"library_set_id": saved["id"], "library_id": east}).json()["total"] == 1
    (tmp_path / "Detached").rename(tmp_path / "West")
    retried = client.post(f"{path}/members/{west}/retry")
    assert retried.is_success, retried.text
    wait_job(retried.json()["scan_job_id"])
    assert not client.get(path).json()["members"][1]["can_retry"]
    with factory() as db:
        assert db.scalars(select(BackgroundJob.library_id)).all() == [west, west]


def test_simultaneous_set_replay_queues_one_scan(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    body = {"request_id": str(uuid4()), "name": "Editing", "members": [
        {"location": {**_location(tmp_path / "Broll"), "auto_scan": True}}
    ]}
    body["confirmation"] = _plan(client, body)["confirmation"]
    barrier = Barrier(2)

    def save():
        session = TestClient(client.app)
        try:
            session.cookies.update(client.cookies)
            barrier.wait(timeout=10)
            response = session.post("/api/library-sets", json=body)
            assert response.is_success, response.text
            return response.json()
        finally:
            session.close()

    with ThreadPoolExecutor(2) as pool:
        first, second = [f.result() for f in [pool.submit(save), pool.submit(save)]]
    assert first["id"] == second["id"]
    assert first["members"][0]["scan_job_id"] == second["members"][0]["scan_job_id"]
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(BackgroundJob)) == 1
