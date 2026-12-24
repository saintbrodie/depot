"""Tests for the first-time setup wizard API and read-only folder browser endpoint."""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import delete, select

from app.models import Library, User
from app.models.job import AppSetting, BackgroundJob


def _login(client, username: str = "admin") -> None:
    pw = "test-admin-pass-123" if username == "admin" else "artist-pass-123"
    assert client.post("/api/auth/login", json={"username": username, "password": pw}).status_code == 200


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
