"""M11 acceptance tests: cross-platform filesystem, case sensitivity, mount guards, relocation, remote LAN inference, and deployment artifacts."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from PIL import Image
from sqlalchemy import select, text

from app.config import PROJECT_ROOT
from app.core.path_guard import (
    check_library_accessibility,
    probe_filesystem_case_sensitivity,
    resolve_display_path,
)
from app.models import Asset, AssetNote, AssetTag, Collection, CollectionAsset, Favorite, Library, LibraryRelocationLog, Tag, User
from app.models.ai import AiObservation, CatalogVector
from app.models.catalog import CatalogOccurrence
from app.services.automatic_discovery import AutomaticOptions
from app.services.catalog import sync_physical_item
from app.services.catalog_access import Operation, asset_access, visible_asset
from app.services.indexer import apply_library_relocation, preview_library_relocation, scan_library
from app.services.inference import dispatch_host_jobs, enqueue_inference_for_library
from app.services.inference_adapters import set_inference_transport_for_tests
from app.services.search import search_assets, sync_asset_fts


def _login(client, username: str = "admin") -> None:
    pw = "test-admin-pass-123" if username == "admin" else "artist-pass-123"
    assert client.post("/api/auth/login", json={"username": username, "password": pw}).status_code == 200


@pytest.fixture(autouse=True)
def _reset_inference_transport():
    yield
    set_inference_transport_for_tests(None)


def test_m11_per_library_case_sensitivity_independent_of_host_os(app_client, tmp_path: Path):
    """Per-library case_sensitive overrides host OS for restrictions, exclusions, folders, and discovery."""
    _client, factory, _ = app_client

    # Verify read-only probe detects filesystem case sensitivity without creating any files.
    probe_dir = tmp_path / "ProbeRoot"
    probe_dir.mkdir()
    (probe_dir / "SampleFile.txt").write_text("ok", encoding="utf-8")
    probed = probe_filesystem_case_sensitivity(str(probe_dir))
    assert isinstance(probed, bool)
    assert list(p.name for p in probe_dir.iterdir()) == ["SampleFile.txt"]

    # AutomaticOptions respects explicit case_sensitive independent of host OS.
    cs_opts = AutomaticOptions.from_config({"exclude_paths": ["Private"], "case_sensitive": True})
    ci_opts = AutomaticOptions.from_config({"exclude_paths": ["Private"], "case_sensitive": False})
    assert cs_opts.excludes("Private/a.png") is True
    assert cs_opts.excludes("private/a.png") is False
    assert ci_opts.excludes("Private/a.png") is True
    assert ci_opts.excludes("private/a.png") is True

    with factory() as db:
        artist = db.scalar(select(User).where(User.username == "artist"))
        assert artist is not None

        lib_cs = Library(
            name="CaseSensitiveLib",
            library_type="automatic",
            root_path=str(tmp_path / "cs_root"),
            discovery_config_json=json.dumps({"case_sensitive": True, "exclude_paths": ["Secret"]}),
        )
        lib_ci = Library(
            name="CaseInsensitiveLib",
            library_type="automatic",
            root_path=str(tmp_path / "ci_root"),
            discovery_config_json=json.dumps({"case_sensitive": False, "exclude_paths": ["Secret"]}),
        )
        db.add_all([lib_cs, lib_ci])
        db.flush()

        # Exact-case vs different-case assets for exclude_paths & restricted aliases.
        cs_excluded = Asset(
            library_id=lib_cs.id, relative_path="Secret/doc.txt", title="CS Secret",
            original_name="doc.txt", slug="cs-secret", package_format="txt",
        )
        cs_visible = Asset(
            library_id=lib_cs.id, relative_path="secret/doc.txt", title="CS Lowercase Visible",
            original_name="doc.txt", slug="cs-visible", package_format="txt",
        )
        cs_restricted = Asset(
            library_id=lib_cs.id, relative_path="Kit", title="CS Restricted Kit",
            original_name="Kit", slug="cs-kit", package_format="extracted_folder",
        )
        cs_lower_kit = Asset(
            library_id=lib_cs.id, relative_path="kit", title="CS Lowercase Kit",
            original_name="kit", slug="cs-kit-lower", package_format="extracted_folder",
        )

        ci_excluded_exact = Asset(
            library_id=lib_ci.id, relative_path="Secret/doc.txt", title="CI Secret",
            original_name="doc.txt", slug="ci-secret", package_format="txt",
        )
        ci_excluded_lower = Asset(
            library_id=lib_ci.id, relative_path="secret/doc.txt", title="CI Lowercase Secret",
            original_name="doc.txt", slug="ci-secret-lower", package_format="txt",
        )
        ci_restricted = Asset(
            library_id=lib_ci.id, relative_path="Pack", title="CI Restricted Pack",
            original_name="Pack", slug="ci-pack", package_format="extracted_folder",
        )
        ci_alias_lower = Asset(
            library_id=lib_ci.id, relative_path="pack", title="CI Lowercase Pack Alias",
            original_name="pack", slug="ci-pack-lower", package_format="extracted_folder",
        )

        db.add_all([
            cs_excluded, cs_visible, cs_restricted, cs_lower_kit,
            ci_excluded_exact, ci_excluded_lower, ci_restricted, ci_alias_lower,
        ])
        db.flush()
        for a in (
            cs_excluded, cs_visible, cs_restricted, cs_lower_kit,
            ci_excluded_exact, ci_excluded_lower, ci_restricted, ci_alias_lower,
        ):
            sync_physical_item(db, lib_cs if a.library_id == lib_cs.id else lib_ci, a, kind="other", handler_id="automatic")
            sync_asset_fts(db, a.id)
        db.flush()

        # Restrict uppercase "Kit" (CS) and "Pack" (CI)
        db.get(CatalogOccurrence, cs_restricted.id).allowed_operations_json = "[]"
        db.get(CatalogOccurrence, ci_restricted.id).allowed_operations_json = "[]"
        db.commit()

        # Case-sensitive library: "Secret/doc.txt" hidden, "secret/doc.txt" visible;
        # "Kit" hidden, "kit" visible (distinct path on case-sensitive FS).
        assert visible_asset(db, cs_excluded.id, artist.id, Operation.SEARCH) is None
        assert visible_asset(db, cs_visible.id, artist.id, Operation.SEARCH) is not None
        assert visible_asset(db, cs_restricted.id, artist.id, Operation.SEARCH) is None
        assert visible_asset(db, cs_lower_kit.id, artist.id, Operation.SEARCH) is not None

        # Case-insensitive library: both "Secret" & "secret" hidden;
        # both "Pack" & "pack" hidden (same case-folded alias on case-insensitive FS).
        assert visible_asset(db, ci_excluded_exact.id, artist.id, Operation.SEARCH) is None
        assert visible_asset(db, ci_excluded_lower.id, artist.id, Operation.SEARCH) is None
        assert visible_asset(db, ci_restricted.id, artist.id, Operation.SEARCH) is None
        assert visible_asset(db, ci_alias_lower.id, artist.id, Operation.SEARCH) is None

        # Folder filter respects per-library case sensitivity.
        cs_upper = search_assets(db, library_id=lib_cs.id, folder="Secret", include_facets=False, viewer_id=artist.id)
        cs_lower = search_assets(db, library_id=lib_cs.id, folder="secret", include_facets=False, viewer_id=artist.id)
        assert cs_upper["total"] == 0
        assert cs_lower["total"] == 1
        assert cs_lower["items"][0].id == cs_visible.id

        # Ensure M10 index plan is preserved (no full table scan inside _no_restricted_aliases).
        stmt = select(Asset.id).where(asset_access(artist.id, Operation.SEARCH))
        compiled = stmt.compile(bind=db.get_bind(), compile_kwargs={"literal_binds": True})
        plan_rows = db.execute(text(f"EXPLAIN QUERY PLAN {compiled}")).fetchall()
        plan_text = "\n".join(str(row) for row in plan_rows)
        assert "ix_assets_lib_rel_lower" in plan_text, f"Expected ix_assets_lib_rel_lower in plan:\n{plan_text}"
        assert (
            "ix_asset_versions_asset_rel_lower" in plan_text
            or "sqlite_autoindex_asset_versions_2" in plan_text
        ), f"Expected indexed asset_versions seek in plan:\n{plan_text}"


def test_m11_disconnected_empty_mount_guard_and_sentinel(app_client, tmp_path: Path):
    """Unmounted empty mountpoints or missing sentinels must preserve catalog state as offline."""
    client, factory, _ = app_client
    _login(client)

    root = tmp_path / "NasMount"
    root.mkdir()
    Image.new("RGB", (32, 32), "teal").save(root / "Hero.png")
    (root / "Readme.txt").write_text("asset notes", encoding="utf-8")

    resp = client.post(
        "/api/libraries",
        json={
            "name": "NAS Mount",
            "library_type": "automatic",
            "root_path": str(root),
            "discovery_config": {"mount_sentinel": ".depot-mount-ok"},
        },
    )
    assert resp.status_code == 201, resp.text
    lib_id = resp.json()["id"]

    # Missing sentinel -> offline immediately (before even scanning).
    test_missing = client.post(f"/api/libraries/{lib_id}/test")
    assert test_missing.status_code == 200
    assert test_missing.json()["accessible"] is False
    assert test_missing.json()["status"] == "offline"

    # Place sentinel -> online and scan completes.
    sentinel = root / ".depot-mount-ok"
    sentinel.write_text("mounted", encoding="utf-8")
    test_ok = client.post(f"/api/libraries/{lib_id}/test")
    assert test_ok.status_code == 200
    assert test_ok.json()["accessible"] is True
    assert isinstance(test_ok.json()["case_sensitive"], bool)

    with factory() as db:
        res = scan_library(db, lib_id, compute_dir_sizes=False)
        assert res["status"] == "completed"
        before_ids = {
            a.relative_path: a.id
            for a in db.scalars(select(Asset).where(Asset.library_id == lib_id)).all()
        }
        assert "Hero.png" in before_ids

        # Simulate sentinel disappearing (stale/partial mount) -> offline, zero marked missing.
        sentinel.unlink()
        sentinel_off = scan_library(db, lib_id, compute_dir_sizes=False)
        assert sentinel_off["status"] == "offline"
        assert sentinel_off["marked_missing"] == 0
        for a in db.scalars(select(Asset).where(Asset.library_id == lib_id)).all():
            assert a.availability_status == "offline"

    # Now test empty_mount_guard WITHOUT a sentinel.
    root2 = tmp_path / "EmptyGuardMount"
    root2.mkdir()
    img_bytes = (root / "Hero.png").read_bytes()
    (root2 / "Hero.png").write_bytes(img_bytes)
    lib2_resp = client.post(
        "/api/libraries",
        json={"name": "Empty Guard Lib", "library_type": "automatic", "root_path": str(root2)},
    )
    assert lib2_resp.status_code == 201
    lib2_id = lib2_resp.json()["id"]

    with factory() as db:
        assert scan_library(db, lib2_id, compute_dir_sizes=False)["status"] == "completed"
        hero_id = db.scalar(select(Asset.id).where(Asset.library_id == lib2_id, Asset.original_name == "Hero.png"))
        assert hero_id is not None

        # Simulate unmounted Linux/Docker directory: root exists but is completely empty.
        (root2 / "Hero.png").unlink()
        guarded = scan_library(db, lib2_id, compute_dir_sizes=False)
        assert guarded["status"] == "offline"
        assert guarded["reason"] == "empty_mount_guard"
        assert guarded["marked_missing"] == 0
        assert db.get(Asset, hero_id).availability_status == "offline"

        # Restore mount contents -> recovers available with identical stable Asset.id.
        (root2 / "Hero.png").write_bytes(img_bytes)
        recovered = scan_library(db, lib2_id, compute_dir_sizes=False)
        assert recovered["status"] == "completed"
        assert db.get(Asset, hero_id).availability_status == "available"


def test_m11_cross_os_relocation_unicode_symlinks_and_display_paths(app_client, tmp_path: Path):
    """Cross-OS relocation preserves stable IDs, tags, collections, favorites, notes, Unicode paths, and POSIX formatting."""
    client, factory, _ = app_client
    _login(client)

    src_a = tmp_path / "WinSource"
    src_b = tmp_path / "PosixTarget"
    src_a.mkdir()
    src_b.mkdir()

    unicode_name = "Café_素材_日本語.png"
    Image.new("RGB", (32, 32), "coral").save(src_a / unicode_name)
    Image.new("RGB", (32, 32), "coral").save(src_b / unicode_name)

    # Create an external symlink if the OS permits unprivileged symlinks; verify it is excluded.
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    try:
        os.symlink(outside, src_a / "linked_escape.txt")
        symlink_created = True
    except (OSError, NotImplementedError):
        symlink_created = False

    resp = client.post(
        "/api/libraries",
        json={"name": "CrossOS Lib", "library_type": "automatic", "root_path": str(src_a)},
    )
    assert resp.status_code == 201
    lib_id = resp.json()["id"]

    with factory() as db:
        scan = scan_library(db, lib_id, compute_dir_sizes=False)
        assert scan["status"] == "completed"
        if symlink_created:
            assert db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.original_name == "linked_escape.txt")) is None

        asset = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.original_name == unicode_name))
        assert asset is not None
        asset_id = asset.id

        admin = db.scalar(select(User).where(User.username == "admin"))
        tag = Tag(name="Hero", slug="hero")
        col = Collection(name="CrossOS Set", slug="crossos-set", owner_id=admin.id)
        db.add_all([tag, col])
        db.flush()
        db.add(AssetTag(asset_id=asset_id, tag_id=tag.id))
        db.add(CollectionAsset(collection_id=col.id, asset_id=asset_id))
        db.add(Favorite(user_id=admin.id, asset_id=asset_id))
        db.add(AssetNote(asset_id=asset_id, user_id=admin.id, content="Keep across OS migration"))
        db.commit()

        # Verify display path formatting across Windows, UNC, Linux, Docker, and macOS styles.
        assert resolve_display_path(
            Library(name="L", root_path=r"X:\Studio\Mix", unc_path=r"\\nas\Studio\Mix"),
            f"Props/{unicode_name}",
        ) == rf"\\nas\Studio\Mix\Props\{unicode_name}"
        assert resolve_display_path(
            Library(name="L", root_path="/assets/mix", unc_path=None),
            f"Props/{unicode_name}",
            prefer_unc=False,
        ) == f"/assets/mix/Props/{unicode_name}"
        assert resolve_display_path(
            Library(name="L", root_path="/Volumes/Studio/Mix", unc_path=None),
            "scene.glb",
            prefer_unc=False,
        ) == "/Volumes/Studio/Mix/scene.glb"

        # Empty target relocation must be blocked by empty_mount_guard.
        empty_target = tmp_path / "EmptyTarget"
        empty_target.mkdir()
        blocked = preview_library_relocation(db, lib_id, str(empty_target))
        assert blocked["accessible"] is False
        assert blocked["reason"] == "empty_mount_guard"

        # Simulate relocating from Windows path + stale UNC to new populated root.
        lib = db.get(Library, lib_id)
        lib.unc_path = r"\\old-nas\Studio\Mix"
        db.commit()

        preview = preview_library_relocation(db, lib_id, str(src_b))
        assert preview["accessible"] is True
        assert preview["matched_count"] == 1
        assert isinstance(preview["detected_case_sensitive"], bool)

        applied = apply_library_relocation(db, lib_id, new_root_path=str(src_b), performed_by=admin.id)
        assert applied["status"] == "relocated"
        assert applied["matched_count"] == 1
        # Relocating to a non-UNC path without explicit new_unc_path clears stale Windows UNC.
        if not str(src_b).startswith("\\\\") and os.name != "nt":
            assert applied["new_unc_path"] is None

        # Verify 100% of Asset ID, tags, collections, favorites, notes, and relocation log survived.
        db.expire_all()
        surviving = db.get(Asset, asset_id)
        assert surviving is not None and surviving.availability_status == "available"
        assert db.scalar(select(AssetTag).where(AssetTag.asset_id == asset_id, AssetTag.tag_id == tag.id)) is not None
        assert db.scalar(select(CollectionAsset).where(CollectionAsset.asset_id == asset_id, CollectionAsset.collection_id == col.id)) is not None
        assert db.scalar(select(Favorite).where(Favorite.asset_id == asset_id, Favorite.user_id == admin.id)) is not None
        assert db.scalar(select(AssetNote).where(AssetNote.asset_id == asset_id)).content == "Keep across OS migration"
        assert db.scalar(select(LibraryRelocationLog).where(LibraryRelocationLog.library_id == lib_id)) is not None


def test_m11_remote_lan_inference_and_offline_resilience(app_client, tmp_path: Path):
    """Depot connects to separate macOS Ollama & Windows LM Studio LAN hosts and stays usable offline."""
    client, factory, _ = app_client
    _login(client)

    root = tmp_path / "LanRoot"
    root.mkdir()
    img_path = root / "StudioLantern.png"
    Image.new("RGB", (32, 32), "orange").save(img_path)
    lib_id = client.post(
        "/api/libraries",
        json={"name": "LAN Inference Lib", "library_type": "automatic", "root_path": str(root)},
    ).json()["id"]
    assert client.patch(f"/api/ai/libraries/{lib_id}/policy", json={"allow_inference": True}).status_code == 200

    with factory() as db:
        assert scan_library(db, lib_id, compute_dir_sizes=False)["status"] == "completed"
        asset_id = db.scalar(select(Asset.id).where(Asset.library_id == lib_id))

    assert client.put(f"/api/ai/assets/{asset_id}/analysis-permission", json={"allow": True}).status_code == 200

    # Host 1: simulated macOS Apple Silicon Ollama host for embeddings.
    mac_host = client.post(
        "/api/ai/hosts",
        json={
            "name": "Mac Studio Ollama",
            "provider": "ollama",
            "endpoint_url": "http://192.168.10.50:11434",
            "enabled_operations": ["text_embed"],
            "models": {"text_embed": "nomic-embed-text"},
            "max_active_jobs": 2,
            "schedule_mode": "immediate",
            "window_timezone": "UTC",
            "window_start_hour": 0,
            "window_end_hour": 24,
        },
    ).json()
    # Host 2: simulated Windows workstation LM Studio host for vision.
    win_host = client.post(
        "/api/ai/hosts",
        json={
            "name": "Windows LM Studio",
            "provider": "lm_studio",
            "endpoint_url": "http://192.168.10.60:1234",
            "enabled_operations": ["vision"],
            "models": {"vision": "qwen-vl"},
            "max_active_jobs": 1,
            "schedule_mode": "immediate",
            "window_timezone": "UTC",
            "window_start_hour": 0,
            "window_end_hour": 24,
        },
    ).json()

    def _online_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "192.168.10.50" and request.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[0.9, 0.1, 0.0]]})
        if request.url.host == "192.168.10.60" and request.url.path == "/v1/chat/completions":
            content = json.dumps({"short_description": "Warm orange lantern icon", "confidence": 0.9})
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
        return httpx.Response(404)

    set_inference_transport_for_tests(lambda: httpx.MockTransport(_online_handler))
    now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    with factory() as db:
        enq = enqueue_inference_for_library(db, lib_id)
        assert enq["enqueued"] == 2
        res_mac = dispatch_host_jobs(db, mac_host["id"], now=now)
        res_win = dispatch_host_jobs(db, win_host["id"], now=now)
        assert res_mac["completed"] == 1
        assert res_win["completed"] == 1
        assert db.scalar(select(CatalogVector).where(CatalogVector.asset_id == asset_id)) is not None
        assert db.scalar(select(AiObservation).where(AiObservation.asset_id == asset_id)) is not None

    # Take both remote LAN inference hosts offline; browsing, keyword search, hybrid fallback & downloads must still work.
    def _offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("LAN inference host unreachable", request=request)

    set_inference_transport_for_tests(lambda: httpx.MockTransport(_offline_handler))

    kw = client.get("/api/assets", params={"q": "StudioLantern"})
    assert kw.status_code == 200 and kw.json()["total"] == 1

    hyb = client.get("/api/assets", params={"q": "StudioLantern", "mode": "hybrid"})
    assert hyb.status_code == 200 and hyb.json()["total"] == 1

    dl = client.get(f"/api/downloads/assets/{asset_id}")
    assert dl.status_code == 200
    assert dl.content == img_path.read_bytes()


def test_m11_docker_scripts_and_ci_artifacts_integrity():
    """Verify M11 Docker, Compose, POSIX shell scripts, and CI/release workflows exist with clean LF endings."""
    expected_scripts = [
        PROJECT_ROOT / "docker" / "entrypoint.sh",
        PROJECT_ROOT / "scripts" / "banner.sh",
        PROJECT_ROOT / "scripts" / "setup.sh",
        PROJECT_ROOT / "scripts" / "install.sh",
        PROJECT_ROOT / "scripts" / "install-docker.sh",
        PROJECT_ROOT / "scripts" / "init-db.sh",
        PROJECT_ROOT / "scripts" / "dev.sh",
        PROJECT_ROOT / "scripts" / "start.sh",
        PROJECT_ROOT / "scripts" / "start-docker.sh",
        PROJECT_ROOT / "scripts" / "backup.sh",
        PROJECT_ROOT / "scripts" / "restore.sh",
        PROJECT_ROOT / "scripts" / "update.sh",
    ]
    for path in expected_scripts:
        assert path.is_file(), f"Missing script: {path}"
        raw = path.read_bytes()
        assert b"\r\n" not in raw, f"CRLF line ending found in POSIX script: {path}"
        text_content = raw.decode("utf-8")
        assert text_content.startswith("#!/usr/bin/env bash"), f"Missing bash shebang in {path}"
        assert "set -euo pipefail" in text_content

    dockerfile = (PROJECT_ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    for token in ("ffmpeg", "p7zip-full", "HEALTHCHECK", "STOPSIGNAL SIGTERM", "USER depot", "ENTRYPOINT"):
        assert token in dockerfile, f"Missing {token!r} in docker/Dockerfile"

    compose_prod = (PROJECT_ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    for token in (":ro", "healthcheck:", "stop_grace_period:", "DEPOT_APPROVED_INFERENCE_HOSTS", "DEPOT_DATA_DIR"):
        assert token in compose_prod, f"Missing {token!r} in docker/docker-compose.yml"

    compose_dev = (PROJECT_ROOT / "docker" / "docker-compose.dev.yml").read_text(encoding="utf-8")
    assert "depot-dev-data" in compose_dev and "--reload" in compose_dev

    assert (PROJECT_ROOT / ".dockerignore").is_file()
    ci_yml = (PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for token in ("ubuntu-latest", "windows-latest", "macos-latest", "docker-smoke", "alembic current", "_SCHEMA_FILES"):
        assert token in ci_yml, f"Missing {token!r} in .github/workflows/ci.yml"

    rel_yml = (PROJECT_ROOT / ".github" / "workflows" / "release-container.yml").read_text(encoding="utf-8")
    assert "ghcr.io" in rel_yml and "linux/amd64,linux/arm64" in rel_yml

    install_ps1 = (PROJECT_ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8")
    for token in ("alembic upgrade head", ".env.example", "DEPOT_SECRET_KEY", "requirements.txt"):
        assert token in install_ps1, f"Missing {token!r} in scripts/install.ps1"

    banner_ps1 = (PROJECT_ROOT / "scripts" / "banner.ps1").read_text(encoding="utf-8")
    assert "Show-DepotBanner" in banner_ps1
    start_ps1 = (PROJECT_ROOT / "scripts" / "start.ps1").read_text(encoding="utf-8")
    for token in ("Show-DepotBanner", "alembic upgrade head", "run_server.py"):
        assert token in start_ps1, f"Missing {token!r} in scripts/start.ps1"

    # Guard against accidental hardcoded secrets or private Windows UNC paths in deployment artifacts.
    forbidden = re.compile(r"(\\\\[a-zA-Z0-9._-]+\\!Assets|X:\\!Assets|ghp_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,})")
    for rel in (
        "docker/Dockerfile",
        "docker/docker-compose.yml",
        "docker/docker-compose.dev.yml",
        ".github/workflows/ci.yml",
        ".github/workflows/release-container.yml",
        ".env.example",
        "scripts/banner.ps1",
        "scripts/banner.sh",
        "scripts/install.ps1",
        "scripts/install.sh",
        "scripts/install-docker.sh",
        "scripts/start.ps1",
        "scripts/start.sh",
        "scripts/start-docker.sh",
    ):
        assert not forbidden.search((PROJECT_ROOT / rel).read_text(encoding="utf-8")), f"Forbidden pattern in {rel}"
