"""Tests for the first-time setup wizard API and read-only folder browser endpoint."""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.models import Library, User
from app.models.job import AppSetting, BackgroundJob
from app.services.indexer import scan_library
from app.services.inference_adapters import set_inference_transport_for_tests


def _login(client, username: str = "admin") -> None:
    pw = "test-admin-pass-123" if username == "admin" else "artist-pass-123"
    assert client.post("/api/auth/login", json={"username": username, "password": pw}).status_code == 200


def test_setup_can_open_shared_collections_without_opening_admin(app_client):
    client, _, _ = app_client
    _login(client)
    open_team = {"auth_required": False, "no_login_role": "user", "allow_guest_collection_editing": True}
    assert client.post("/api/setup/complete", json=open_team).status_code == 200
    status = client.get("/api/setup/status").json()
    assert {key: status[key] for key in open_team} == open_team
    client.post("/api/auth/logout")

    assert client.post("/api/collections", json={"name": "Studio project", "scope": "project"}).status_code == 201
    assert client.get("/api/admin/dashboard").status_code == 403
    assert client.post("/api/setup/complete", json={"no_login_role": "local"}).status_code == 403
    _login(client, "artist")
    assert client.get("/api/admin/dashboard").status_code == 403
    _login(client)
    assert client.get("/api/admin/dashboard").status_code == 200


def test_solo_local_grants_unsigned_admin_only_to_direct_local_requests(app_client):
    client, _, _ = app_client
    _login(client)
    settings_url = "/api/auth/access-settings"
    dashboard = "/api/admin/dashboard"
    assert client.patch(settings_url, json={"auth_required": False, "no_login_role": "local"}).status_code == 200
    client.post("/api/auth/logout")
    assert client.get(dashboard).status_code == 401

    local_url = "http://127.0.0.1:8000"
    local = TestClient(client.app, base_url=local_url, client=("127.0.0.1", 51000))
    lan = TestClient(client.app, base_url=local_url, client=("192.168.1.20", 52000))
    lan_destination = TestClient(client.app, base_url="http://192.168.1.10:8000", client=("127.0.0.1", 51000))
    try:
        assert local.get(dashboard).status_code == 200
        assert local.get("/api/auth/me").json()["is_authenticated_session"] is False
        assert local.get(dashboard, headers={"Origin": local_url}).status_code == 200
        assert local.get(dashboard, headers={"Origin": "http://localhost:3000"}).status_code == 401
        assert local.get(dashboard, headers={"Forwarded": "for=192.168.1.20"}).status_code == 401
        assert lan_destination.get(dashboard).status_code == 401
        assert lan.get(dashboard).status_code == 401
        _login(lan)
        assert lan.get(dashboard).status_code == 200

        open_team = {"auth_required": False, "no_login_role": "user", "allow_guest_collection_editing": True}
        switched = local.patch(settings_url, json=open_team, headers={"Origin": local_url})
        assert switched.status_code == 200
        assert "set-cookie" not in switched.headers
        assert local.get(dashboard).status_code == 403
        assert local.get("/api/auth/me").json()["user"]["is_guest"] is True
    finally:
        local.close()
        lan.close()
        lan_destination.close()


def test_setup_wizard_lifecycle_and_permissions(app_client, tmp_path: Path):
    client, factory, _ = app_client

    # Existing fixture has a seeded library -> needs_setup must be False.
    status_existing = client.get("/api/setup/status")
    assert status_existing.status_code == 200
    assert status_existing.json()["needs_setup"] is False
    assert status_existing.json()["has_libraries"] is True

    # Simulate a clean first-run database (0 libraries, no setup_completed marker).
    with factory() as db:
        db.execute(delete(Library))
        marker = db.get(AppSetting, "setup_completed")
        if marker:
            db.delete(marker)
        db.commit()

    cfg = client.get("/api/auth/config")
    assert cfg.status_code == 200 and cfg.json()["needs_setup"] is True
    status_fresh = client.get("/api/setup/status")
    assert status_fresh.status_code == 200 and status_fresh.json()["needs_setup"] is True

    # Non-admin user cannot complete setup.
    _login(client, "artist")
    denied = client.post("/api/setup/complete", json={"auth_required": True})
    assert denied.status_code == 403
    client.post("/api/auth/logout")

    # Admin completes setup with wrong current password -> 400 (no state mutated).
    _login(client, "admin")
    bad_pw = client.post(
        "/api/setup/complete",
        json={"current_password": "wrong-password", "new_password": "brand-new-password-123"},
    )
    assert bad_pw.status_code == 400

    # Add a library and finish setup (without changing password), queuing initial scan.
    lib_dir = tmp_path / "FirstLib"
    lib_dir.mkdir()
    (lib_dir / "hello.txt").write_text("hi", encoding="utf-8")
    created = client.post(
        "/api/libraries",
        json={"name": "FirstLib", "library_type": "automatic", "root_path": str(lib_dir)},
    )
    assert created.status_code == 201
    lib_id = created.json()["id"]

    done = client.post(
        "/api/setup/complete",
        json={
            "auth_required": True,
            "enrich_enabled": False,
            "scan_library_ids": [lib_id],
        },
    )
    assert done.status_code == 200
    body = done.json()
    assert body["status"] == "completed"
    assert body["needs_setup"] is False
    assert len(body["queued_scans"]) == 1

    # Even if libraries are removed later, setup_completed keeps needs_setup=False.
    with factory() as db:
        assert db.get(BackgroundJob, body["queued_scans"][0]) is not None
        enrich_row = db.get(AppSetting, "enrich_enabled")
        assert enrich_row is not None and enrich_row.value_json == "false"
        db.execute(delete(Library))
        db.commit()

    assert client.get("/api/auth/config").json()["needs_setup"] is False
    assert client.get("/api/auth/me").json()["needs_setup"] is False


def test_folder_browser_lists_only_subdirs_and_enforces_admin(app_client, tmp_path: Path):
    client, _factory, _ = app_client

    # Non-admin denied.
    _login(client, "artist")
    assert client.get("/api/libraries/browse").status_code == 403
    client.post("/api/auth/logout")

    # Admin browses root list.
    _login(client, "admin")
    roots = client.get("/api/libraries/browse")
    assert roots.status_code == 200
    assert roots.json()["current_path"] == ""
    assert len(roots.json()["entries"]) >= 1

    # Build a synthetic folder containing subdirs, a file, and (if supported) a symlink dir.
    sample = tmp_path / "BrowseSample"
    (sample / "Alpha").mkdir(parents=True)
    (sample / "beta").mkdir()
    (sample / "secret.txt").write_text("do not list files", encoding="utf-8")
    outside_dir = tmp_path / "OutsideDir"
    outside_dir.mkdir()
    try:
        os.symlink(outside_dir, sample / "LinkedDir")
        linked_created = True
    except (OSError, NotImplementedError):
        linked_created = False

    res = client.get("/api/libraries/browse", params={"path": str(sample)})
    assert res.status_code == 200
    data = res.json()
    names = [e["name"] for e in data["entries"]]
    assert names == ["Alpha", "beta"]
    assert "secret.txt" not in names
    if linked_created:
        assert "LinkedDir" not in names
    assert data["parent_path"] == str(tmp_path)
    assert data["truncated"] is False

    # Missing directory -> 404; file path -> 400.
    assert client.get("/api/libraries/browse", params={"path": str(tmp_path / "Nope")}).status_code == 404
    assert client.get("/api/libraries/browse", params={"path": str(sample / "secret.txt")}).status_code == 400


def test_ai_probe_endpoint_validates_policy_and_discovers_models(app_client):
    client, _factory, _ = app_client

    # Non-admin denied.
    _login(client, "artist")
    assert (
        client.post(
            "/api/ai/probe",
            json={"provider": "ollama", "endpoint_url": "http://127.0.0.1:11434"},
        ).status_code
        == 403
    )
    client.post("/api/auth/logout")

    _login(client, "admin")

    # Public internet URL blocked by local/LAN policy -> 422.
    blocked = client.post(
        "/api/ai/probe",
        json={"provider": "ollama", "endpoint_url": "https://api.example.com"},
    )
    assert blocked.status_code == 422

    # Mocked Ollama and LM Studio discovery + unreachable host handling.
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "192.168.1.50" and request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={"models": [{"name": "nomic-embed-text:latest", "digest": "abcdef1234567890"}]},
            )
        if request.url.host == "192.168.1.60" and request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={"data": [{"id": "qwen2.5-vl-7b"}]},
            )
        raise httpx.ConnectError("Connection refused", request=request)

    set_inference_transport_for_tests(lambda: httpx.MockTransport(handler))
    try:
        ollama = client.post(
            "/api/ai/probe",
            json={"provider": "ollama", "endpoint_url": "http://192.168.1.50:11434"},
        )
        assert ollama.status_code == 200
        assert ollama.json()["reachable"] is True
        assert ollama.json()["provider"] == "ollama"
        assert [m["name"] for m in ollama.json()["models"]] == ["nomic-embed-text:latest"]

        lm = client.post(
            "/api/ai/probe",
            json={"provider": "lm_studio", "endpoint_url": "http://192.168.1.60:1234"},
        )
        assert lm.status_code == 200
        assert lm.json()["reachable"] is True
        assert lm.json()["provider"] == "lm_studio"
        assert [m["name"] for m in lm.json()["models"]] == ["qwen2.5-vl-7b"]

        offline = client.post(
            "/api/ai/probe",
            json={"provider": "ollama", "endpoint_url": "http://192.168.1.77:11434"},
        )
        assert offline.status_code == 200
        body = offline.json()
        assert body["reachable"] is False
        assert body["models"] == []
        assert body["error"]
    finally:
        set_inference_transport_for_tests(None)


def test_scan_library_emits_live_progress_details_and_rbac_strips_paths(app_client, tmp_path: Path):
    client, factory, _ = app_client

    lib_dir = tmp_path / "ProgressLib"
    (lib_dir / "SubFolder").mkdir(parents=True)
    (lib_dir / "SubFolder" / "texture.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    (lib_dir / "notes.txt").write_text("asset notes", encoding="utf-8")

    _login(client, "admin")
    created = client.post(
        "/api/libraries",
        json={"name": "ProgressLib", "library_type": "automatic", "root_path": str(lib_dir)},
    )
    assert created.status_code == 201
    lib_id = created.json()["id"]

    observed_details: list[dict] = []
    with factory() as db:
        result = scan_library(db, lib_id, details_cb=lambda d: observed_details.append(dict(d)))
    assert result["status"] == "completed"
    assert result["added"] >= 1

    discovering = [d for d in observed_details if d.get("phase") == "discovering"]
    indexing = [d for d in observed_details if d.get("phase") == "indexing"]
    assert discovering
    assert any(
        d.get("dirs_scanned", 0) >= 1
        and d.get("entries_scanned", 0) >= 1
        and d.get("assets_found", 0) >= 1
        and d.get("recent_items")
        for d in discovering
    )
    assert indexing
    assert any(d.get("added", 0) >= 1 and d.get("recent_items") for d in indexing)

    # Seed a running BackgroundJob with live checkpoint_json to verify API serialization + RBAC.
    checkpoint = {
        "phase": "discovering",
        "phase_label": "Discovering files",
        "current_path": "SubFolder/texture.png",
        "dirs_scanned": 2,
        "entries_scanned": 5,
        "assets_found": 2,
        "recent_items": ["SubFolder/texture.png"],
    }
    with factory() as db:
        job = BackgroundJob(
            job_type="scan_library",
            library_id=lib_id,
            status="running",
            progress_current=1,
            progress_total=2,
            stage="Discovering · 2 assets found",
            checkpoint_json=json.dumps(checkpoint),
        )
        db.add(job)
        db.commit()
        job_id = job.id

    admin_jobs = client.get("/api/admin/jobs")
    assert admin_jobs.status_code == 200
    admin_row = next(j for j in admin_jobs.json()["items"] if j["id"] == job_id)
    assert admin_row["library_name"] == "ProgressLib"
    assert admin_row["percent"] == 50
    assert admin_row["progress_details"]["current_path"] == "SubFolder/texture.png"
    assert admin_row["progress_details"]["assets_found"] == 2

    admin_active = client.get("/api/jobs/active")
    assert admin_active.status_code == 200
    active_row = next(j for j in admin_active.json()["active"] if j["id"] == job_id)
    assert active_row["progress_details"]["current_path"] == "SubFolder/texture.png"

    # Non-admin user must NOT receive filesystem paths or progress_details.
    client.post("/api/auth/logout")
    _login(client, "artist")
    artist_active = client.get("/api/jobs/active")
    assert artist_active.status_code == 200
    artist_rows = [j for j in artist_active.json()["active"] if j["id"] == job_id]
    if artist_rows:
        assert artist_rows[0]["progress_details"] == {}
        assert artist_rows[0]["stage"] == "running"
