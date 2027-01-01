"""Storage & Libraries management endpoints including connection test, dry-run, scan & relocation."""

from __future__ import annotations

import json
import os
import string
import time
from collections.abc import Iterator
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.api.deps import (
    get_client_ip, require_admin, require_operation, require_search, request_token, serialize_library, token_allows,
)
from app.core.path_guard import PathSecurityError, check_library_accessibility, detect_windows_unc
from app.core.security import log_audit
from app.database import get_db
from app.models.asset import Asset
from app.models.job import BackgroundJob
from app.models.library import Library, LibraryRelocationLog
from app.models.user import AuditLog, User
from app.services.automatic_discovery import AutomaticDiscoveryHandler, AutomaticOptions
from app.services.catalog import deduplicated_storage_bytes
from app.services.catalog_access import Operation, asset_access, library_access
from app.services.discovery import describe_discovery
from app.services.discovery_policy import (
    DiscoveryPolicyError, apply_policy, issue_confirmation, normalized_discovery_config, review_policy,
    POLICY_REVIEW_JOB, review_job_revision,
)
from app.services.handler_contracts import DiscoveryRequest
from app.services.handlers import library_reader, observe_library
from app.services.indexer import apply_library_relocation, preview_library_relocation
from app.services.jobs import enqueue_job
from app.services import folder_browse, library_scope
from app.services.photography import PhotographyHandler
from app.services.scan_scope import scoped_scan, validate_folder_rules
from app.services.schema import CatalogLockHeld, CatalogSchemaError, catalog_path, library_scan_lock

router = APIRouter(prefix="/api/libraries", tags=["libraries"])


class LibraryCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    library_type: str = Field(default="automatic")
    root_path: str = Field(min_length=1)
    unc_path: str | None = None
    access_mode: str = Field(default="read_only", pattern="^(read_only)$")
    enabled: bool = True
    scan_schedule_cron: str | None = None
    scan_concurrency: int = Field(default=2, ge=1, le=16)
    discovery_config: dict[str, Any] = Field(default_factory=dict)
    auto_scan: bool = False
    confirmation: str | None = Field(default=None, max_length=80)


class LibraryUpdateRequest(BaseModel):
    name: str | None = None
    library_type: str | None = None
    unc_path: str | None = None
    enabled: bool | None = None
    scan_schedule_cron: str | None = None
    scan_concurrency: int | None = Field(default=None, ge=1, le=16)
    discovery_config: dict[str, Any] | None = None
    auto_scan: bool = False


class TestPathRequest(BaseModel):
    root_path: str | None = None


class DryRunRequest(BaseModel):
    compute_dir_sizes: bool = False
    max_items: int | None = Field(default=None, ge=1, le=20000)


class AutomaticPolicyRequest(BaseModel):
    discovery_config: dict[str, Any] = Field(default_factory=dict)


class ApplyAutomaticPolicyRequest(AutomaticPolicyRequest):
    confirmation: str = Field(min_length=1, max_length=80)


class ScanRequest(BaseModel):
    subtree: str | None = Field(default=None, max_length=1024)
    force: bool = False
    compute_dir_sizes: bool | None = None
    allow_empty_root: bool = False


class RelocateRequest(BaseModel):
    new_root_path: str = Field(min_length=1)
    new_unc_path: str | None = None


class EnrichRequest(BaseModel):
    only_pending: bool = True


class DerivativesRequest(BaseModel):
    include_video_proxy: bool | None = None


def _guard_source_change(
    library_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db),
) -> Iterator[None]:
    library = db.get(Library, library_id)
    if library is None:
        raise HTTPException(status_code=404, detail="Library not found")
    try:
        with library_scan_lock(catalog_path(db.get_bind()), library_id):
            db.expire(library)
            yield
    except CatalogLockHeld as exc:
        raise HTTPException(status_code=409, detail="A scan or storage change is already active for this library.") from exc


@router.get("")
def list_libraries(request: Request, user: User = Depends(require_search), db: Session = Depends(get_db)):
    libs = db.scalars(select(Library).where(library_access(Library.id, user.id)).order_by(Library.created_at.asc()))
    return {"items": [_visible_library(db, lib, user, request) for lib in libs]}


def _default_browse_roots() -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(name: str, p: Path) -> None:
        raw = str(p)
        key = raw.lower() if os.name == "nt" else raw
        if key in seen:
            return
        try:
            if p.is_dir():
                seen.add(key)
                entries.append({"name": name, "path": raw})
        except OSError:
            pass

    if os.name == "nt":
        for letter in string.ascii_uppercase:
            drive = Path(f"{letter}:\\")
            _add(f"{letter}:\\", drive)
        home = Path.home()
        if home.is_dir():
            _add(f"Home ({home.name})", home)
    else:
        for label, cand in (
            ("Assets (/assets)", Path("/assets")),
            ("Mounts (/mnt)", Path("/mnt")),
            ("Volumes (/Volumes)", Path("/Volumes")),
            ("Media (/media)", Path("/media")),
            (f"Home ({Path.home().name})", Path.home()),
            ("Root (/)", Path("/")),
        ):
            _add(label, cand)
    return entries


@router.get("/browse")
def browse_folders(
    request: Request,
    cursor: str | None = Query(default=None, max_length=80),
    within: str | None = Query(default=None, max_length=4096),
    page_size: int = Query(default=250, ge=1, le=250),
    path: str | None = Query(default=None),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Strictly read-only directory browser for picking library folders (lists only non-symlink subfolders)."""
    raw = (path or "").strip()
    if "\x00" in raw:
        raise HTTPException(status_code=400, detail="Invalid folder path")
    if not raw:
        return {
            "current_path": "",
            "parent_path": None,
            "entries": _default_browse_roots(),
            "truncated": False,
        }

    target = Path(raw)
    managed = []
    if within:
        try:
            reader = library_reader("", within)
            relative = target.relative_to(Path(within)).as_posix()
            base = library_scope.identify(within, None)
            for row in library_scope.topology(db, _admin.id):
                owner = library_scope.identify(row.root, row.unc)
                children = {r for parent in base.paths for child in owner.paths
                            if (r := library_scope.relative(child, parent, os.name != "nt"))}
                if not row.visible and children:
                    raise HTTPException(status_code=403, detail="Location has a reserved subtree.")
                for child in children:
                    if library_scope.relative(Path(relative), Path(child), os.name != "nt") is not None:
                        raise HTTPException(status_code=403, detail="This folder is managed by another connection.")
                    managed.append(child)
            target = reader.resolve_path(relative)
        except (OSError, ValueError, CatalogSchemaError) as exc:
            raise HTTPException(status_code=422, detail="Choose a folder within the selected location.") from exc
    try:
        if not target.exists():
            raise HTTPException(status_code=404, detail="Folder not found")
        if not target.is_dir():
            raise HTTPException(status_code=400, detail="Selected path is not a folder")
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"Unable to open folder: {exc}") from exc

    token = request_token(request)
    principal = f"{_admin.id}:{token.id if token else 'session'}"
    if not target.is_absolute():
        raise HTTPException(status_code=422, detail="Choose an absolute folder.")
    try:
        return {**folder_browse.list_page(target, principal, cursor, page_size), "managed": sorted(set(managed))}
    except folder_browse.ListingChanged as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Access to this folder is denied.") from exc
    except OSError as exc:
        raise HTTPException(status_code=400, detail="Unable to read the folder.") from exc


def _visible_library(db: Session, library: Library, user: User, request: Request):
    data = serialize_library(library)
    visible_count = int(
        db.scalar(
            select(func.count(Asset.id)).where(Asset.library_id == library.id, asset_access(user.id))
        )
        or 0
    )
    total_count = int(
        db.scalar(select(func.count(Asset.id)).where(Asset.library_id == library.id)) or 0
    )
    if visible_count == 0:
        data.update(asset_count=0, total_size_bytes=0)
    elif visible_count == total_count and library.asset_count == total_count:
        data.update(asset_count=library.asset_count, total_size_bytes=library.total_size_bytes)
    else:
        rows = db.execute(
            select(Asset.library_id, Asset.relative_path, Asset.total_size_bytes)
            .where(Asset.library_id == library.id, asset_access(user.id))
        ).all()
        data.update(asset_count=len(rows), total_size_bytes=deduplicated_storage_bytes(rows))
    expose = (
        user.role == "admin" and request_token(request) is None and token_allows(request, Operation.DOWNLOAD)
        and db.scalar(select(library_access(library.id, user.id, Operation.DOWNLOAD)))
    )
    if not expose:
        data.update(root_path=None, unc_path=None, last_error=None, discovery_config={})
    return data


def _conflict(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": code, "message": message, "review": "/api/libraries/plan"})


def _lock_scope(db: Session, actor: str, state: tuple) -> None:
    try:
        library_scope.lock_topology(db, actor, state)
    except library_scope.ScopeChanged as exc:
        raise _conflict("stale_plan", "Connections changed. Review the location again.") from exc


def _connection_plan(body: LibraryCreateRequest, request: Request, admin: User, db: Session):
    kind, source = body.library_type.strip(), body.root_path.strip()
    config = _validated_discovery_config(kind, body.discovery_config)
    if not Path(source).is_absolute() or "\x00" in source or ".." in Path(source).parts:
        raise HTTPException(status_code=422, detail="Choose an absolute source folder without traversal.")
    _validate_source_root(source)
    try:
        if not Path(source).is_dir():
            raise ValueError
        # Test read access without enumerating a possibly large directory.
        with os.scandir(source):
            pass
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Choose an accessible source folder.") from exc
    state, report, identities = library_scope.scope_review(db, admin.id, source, body.unc_path, kind, config)
    if report["can_apply"]:
        identities.extend(_validate_folder_rules(source, report["effective_discovery_config"]))
    token = request_token(request)
    binding = {"principal": (admin.id, token.id if token else None),
               "candidate": body.model_dump(exclude={"confirmation"}), "topology": state,
               "identities": identities, "review": report}
    return state, report, binding


@router.post("/plan")
def plan_library(body: LibraryCreateRequest, request: Request, admin: User = Depends(require_admin),
                 db: Session = Depends(get_db)):
    _, report, binding = _connection_plan(body, request, admin, db)
    scan_binding = {**binding, "candidate": {**binding["candidate"], "auto_scan": True}}
    return {**report, "confirmation": library_scope.confirmation(binding) if report["can_apply"] else None,
            "scan_confirmation": library_scope.confirmation(scan_binding) if report["can_apply"] else None}


def _existing_scope(db: Session, lib: Library, actor: str, source: str, unc: str | None, kind: str, config: dict):
    if not db.scalar(select(library_access(lib.id, actor))):
        raise HTTPException(status_code=404, detail="Connection not available")
    state, report, _ = library_scope.scope_review(db, actor, source, unc, kind, config, lib.id)
    if report["conflicts"]:
        conflict = report["conflicts"][0]
        raise _conflict(conflict["code"], conflict["message"])
    if kind == "automatic":
        options = AutomaticOptions.from_config(config)
        explicit = AutomaticOptions(exclude_paths=options.exclude_paths, allow_software=False, hint="automatic",
                                    subtree_hints=(), case_sensitive=options.case_sensitive)
        if any(not explicit.excludes(item["relative_path"]) for item in report["managed_exclusions"]):
            raise _conflict("managed_child", "Keep the exclusion for each folder managed by another connection.")
    return state, report


def _validate_folder_rules(source: str, config: dict, db: Session | None = None, library_id: str | None = None) -> list:
    try:
        return validate_folder_rules(source, config, db, library_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{library_id}")
def get_library(
    library_id: str, request: Request, user: User = Depends(require_search), db: Session = Depends(get_db),
):
    lib = db.scalar(select(Library).where(Library.id == library_id, library_access(Library.id, user.id)))
    if lib is None:
        raise HTTPException(status_code=404, detail="Library not found")
    logs = db.scalars(
        select(LibraryRelocationLog)
        .where(LibraryRelocationLog.library_id == library_id)
        .order_by(LibraryRelocationLog.created_at.desc())
        .limit(10)
    ).all()
    data = _visible_library(db, lib, user, request)
    data["relocation_history"] = [
        {
            "id": r.id,
            "old_root_path": r.old_root_path,
            "new_root_path": r.new_root_path,
            "matched_count": r.matched_count,
            "missing_count": r.missing_count,
            "new_count": r.new_count,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in logs if data["root_path"] and user.role == "admin"
    ]
    return data


@router.post("", status_code=201)
def create_library(
    body: LibraryCreateRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    kind = body.library_type.strip()
    state, report, binding = _connection_plan(body, request, admin, db)
    if body.confirmation and not library_scope.confirmed(body.confirmation, binding):
        raise _conflict("stale_plan", "The connection review changed or expired. Review the location again.")
    if report["conflicts"]:
        conflict = report["conflicts"][0]
        raise _conflict(conflict["code"], conflict["message"])
    if report["managed_exclusions"] and not body.confirmation:
        raise _conflict("review_required", "Review the managed folders before saving.")
    config = report["effective_discovery_config"]
    unc = detect_windows_unc(body.root_path.strip())
    _lock_scope(db, admin.id, state)
    lib = Library(
        name=body.name.strip(),
        library_type=kind,
        root_path=body.root_path.strip(),
        unc_path=(body.unc_path or "").strip() or unc,
        access_mode="read_only",
        enabled=body.enabled,
        health_status="online",
        last_health_check_at=datetime.now(timezone.utc),
        scan_schedule_cron=(body.scan_schedule_cron or "").strip() or None,
        scan_concurrency=body.scan_concurrency,
        discovery_config_json=json.dumps(config),
    )
    db.add(lib)
    db.commit()
    db.refresh(lib)
    log_audit(
        db,
        "library_create",
        "library",
        lib.id,
        user=admin,
        details={"managed_exclusions": {m["relative_path"]: m["library_id"] for m in report["managed_exclusions"]},
                 "exclusion_count": len(config.get("exclude_paths", []))},
        ip_address=get_client_ip(request),
    )
    payload = serialize_library(lib)
    if body.auto_scan and lib.enabled:
        job = enqueue_job(
            db,
            "scan_library",
            library_id=lib.id,
            payload={"force": False, "compute_dir_sizes": False, "allow_empty_root": False},
            created_by=admin.id,
        )
        payload["scan_job_id"] = job.id
    return payload


@router.patch("/{library_id}", dependencies=[Depends(_guard_source_change)])
def update_library(
    library_id: str,
    body: LibraryUpdateRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    lib = db.get(Library, library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Library not found")
    kind = body.library_type.strip() if body.library_type is not None else lib.library_type
    if kind != lib.library_type and "automatic" in (kind, lib.library_type):
        raise HTTPException(status_code=409, detail="Changing an existing connection to or from Automatic requires a policy preview.")
    if body.discovery_config is not None and kind == "automatic":
        existing = _validated_discovery_config(kind, json.loads(lib.discovery_config_json or "{}"))
        candidate = _validated_discovery_config(kind, body.discovery_config)
        if AutomaticOptions.from_config(existing) != AutomaticOptions.from_config(candidate):
            raise HTTPException(status_code=409, detail="Changing Automatic exclusions requires a policy preview.")
    if body.enabled or body.unc_path is not None or body.discovery_config is not None or kind != lib.library_type:
        proposed_unc = lib.unc_path if body.unc_path is None else body.unc_path
        config = body.discovery_config if body.discovery_config is not None else json.loads(lib.discovery_config_json)
        if body.unc_path is not None:
            _validate_source_root(lib.root_path)
        state, _ = _existing_scope(db, lib, admin.id, lib.root_path, proposed_unc, kind, config)
        _lock_scope(db, admin.id, state)
    if body.name is not None:
        lib.name = body.name.strip()
    if body.library_type is not None:
        lib.library_type = kind
    if body.unc_path is not None:
        lib.unc_path = body.unc_path.strip() or None
    if body.enabled is not None:
        lib.enabled = body.enabled
    if body.scan_schedule_cron is not None:
        lib.scan_schedule_cron = body.scan_schedule_cron.strip() or None
    if body.scan_concurrency is not None:
        lib.scan_concurrency = body.scan_concurrency
    if body.discovery_config is not None:
        lib.discovery_config_json = json.dumps(_validated_discovery_config(kind, body.discovery_config))
    db.commit()
    db.refresh(lib)
    log_audit(db, "library_update", "library", lib.id, user=admin, ip_address=get_client_ip(request))
    payload = serialize_library(lib)
    if body.auto_scan and lib.enabled:
        job = enqueue_job(
            db,
            "scan_library",
            library_id=lib.id,
            payload={"force": False, "compute_dir_sizes": False, "allow_empty_root": False},
            created_by=admin.id,
        )
        payload["scan_job_id"] = job.id
    return payload


def _bulk_delete_library_sqlite_safe(db: Session, library_id: str) -> None:
    """Delete a library and all dependent rows leaf-to-root in bulk SQL.

    Avoids loading tens of thousands of ORM rows into Python and avoids O(N*M)
    unindexed SQLite FK cascade scans (notably catalog_occurrences.version_id
    when asset_versions are deleted before catalog_occurrences).
    """
    params = {"lid": library_id}
    bind = db.get_bind()

    # 1. Clean FTS5 index before deleting assets (avoid orphaned search hits).
    if bind.dialect.name == "sqlite":
        has_other_assets = db.scalar(
            select(Asset.id).where(Asset.library_id != library_id).limit(1)
        ) is not None
        if not has_other_assets:
            db.execute(text("DELETE FROM assets_fts"))
        else:
            db.execute(
                text(
                    "DELETE FROM assets_fts WHERE asset_id IN "
                    "(SELECT id FROM assets WHERE library_id = :lid)"
                ),
                params,
            )

    # 2. Detach background jobs referencing this library or its assets.
    db.execute(
        text(
            "UPDATE background_jobs SET asset_id = NULL "
            "WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)"
        ),
        params,
    )
    db.execute(
        text("UPDATE background_jobs SET library_id = NULL WHERE library_id = :lid"),
        params,
    )

    # 3. Delete leaf tables first in reverse FK order so parent deletes trigger zero unindexed cascades.
    statements = (
        # Photography leaves
        "DELETE FROM photo_links WHERE group_id IN (SELECT id FROM photo_groups WHERE library_id = :lid) "
        "OR occurrence_id IN (SELECT id FROM catalog_occurrences WHERE container_asset_id IN (SELECT id FROM assets WHERE library_id = :lid)) "
        "OR anchor_id IN (SELECT id FROM catalog_occurrences WHERE container_asset_id IN (SELECT id FROM assets WHERE library_id = :lid))",
        "DELETE FROM photo_tags WHERE group_id IN (SELECT id FROM photo_groups WHERE library_id = :lid)",
        "DELETE FROM photo_collections WHERE group_id IN (SELECT id FROM photo_groups WHERE library_id = :lid)",
        "DELETE FROM photo_favorites WHERE group_id IN (SELECT id FROM photo_groups WHERE library_id = :lid)",
        "DELETE FROM photo_groups WHERE library_id = :lid",
        # Item search index & folder prefix index (0012)
        "DELETE FROM catalog_search_meta WHERE key IN (SELECT 'items_fts_row:' || item_id FROM items_fts WHERE library_id = :lid)",
        "DELETE FROM items_fts WHERE library_id = :lid",
        "DELETE FROM catalog_folder_index WHERE library_id = :lid",
        # Delivery snapshots (0011)
        "DELETE FROM delivery_members WHERE manifest_id IN (SELECT id FROM delivery_manifests WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid))",
        "DELETE FROM delivery_manifests WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        "DELETE FROM download_history WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        "DELETE FROM asset_previews WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        # Product & item-identity graph leaves (0009/0010)
        "DELETE FROM catalog_product_fields WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        "DELETE FROM catalog_product_sources WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        "DELETE FROM catalog_product_children WHERE parent_item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid) "
        "OR child_item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        "DELETE FROM catalog_products WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        "DELETE FROM catalog_memberships WHERE parent_item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid) "
        "OR occurrence_id IN (SELECT id FROM catalog_occurrences WHERE container_asset_id IN (SELECT id FROM assets WHERE library_id = :lid))",
        "DELETE FROM catalog_decisions WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        "DELETE FROM catalog_groups WHERE library_id = :lid",
        "DELETE FROM catalog_legacy_mappings WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        # Item-level curation (including virtual items belonging to this library)
        "DELETE FROM asset_notes WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        "DELETE FROM favorites WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        "DELETE FROM collection_assets WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        "DELETE FROM asset_tags WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        # Catalog graph leaves (delete occurrences BEFORE asset_versions!)
        "DELETE FROM catalog_relationships WHERE parent_id IN (SELECT id FROM catalog_items WHERE library_id = :lid) "
        "OR occurrence_id IN (SELECT id FROM catalog_occurrences WHERE container_asset_id IN (SELECT id FROM assets WHERE library_id = :lid))",
        "DELETE FROM catalog_occurrences WHERE container_asset_id IN (SELECT id FROM assets WHERE library_id = :lid) "
        "OR item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        "DELETE FROM catalog_applications WHERE item_id IN (SELECT id FROM catalog_items WHERE library_id = :lid)",
        "DELETE FROM catalog_items WHERE library_id = :lid",
        # AI & delivery leaves
        "DELETE FROM ai_suggestions WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM ai_observations WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM catalog_vectors WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM asset_content_hashes WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM inference_jobs WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM zip_export_requests WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM folder_delivery_manifests WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        # Asset children (download_history before asset_versions to avoid version_id FK scan)
        "DELETE FROM download_history WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM asset_notes WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM favorites WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM collection_assets WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM asset_tags WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM asset_embeddings WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM asset_file_manifests WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM asset_previews WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM asset_links WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        "DELETE FROM asset_versions WHERE asset_id IN (SELECT id FROM assets WHERE library_id = :lid)",
        # Assets & library-scoped metadata
        "DELETE FROM assets WHERE library_id = :lid",
        "DELETE FROM library_relocation_logs WHERE library_id = :lid",
        "DELETE FROM catalog_library_grants WHERE library_id = :lid",
        "DELETE FROM catalog_library_policies WHERE library_id = :lid",
        "DELETE FROM catalog_scan_coverage WHERE library_id = :lid",
        "DELETE FROM ai_library_policies WHERE library_id = :lid",
        "DELETE FROM libraries WHERE id = :lid",
    )
    for sql in statements:
        db.execute(text(sql), params)
    db.expire_all()


@router.delete("/{library_id}", dependencies=[Depends(_guard_source_change)])
def delete_library(
    library_id: str,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    lib = db.get(Library, library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Library not found")
    name = lib.name
    _bulk_delete_library_sqlite_safe(db, library_id)
    db.commit()
    log_audit(
        db,
        "library_delete",
        "library",
        library_id,
        user=admin,
        details={"name": name},
        ip_address=get_client_ip(request),
    )
    return {"status": "deleted"}


@router.post("/test-path")
def test_arbitrary_path(body: TestPathRequest, _admin: User = Depends(require_admin)):
    if not body.root_path:
        raise HTTPException(status_code=400, detail="root_path is required")
    res = check_library_accessibility(body.root_path)
    return {
        "accessible": res.accessible,
        "status": res.status,
        "latency_ms": res.latency_ms,
        "entry_count": res.entry_count,
        "resolved_unc": res.resolved_unc,
        "case_sensitive": res.case_sensitive,
        "error": res.error,
        "access_mode": "read_only",
    }


@router.post("/{library_id}/test")
def test_library_connection(
    library_id: str,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    lib = db.get(Library, library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Library not found")
    cfg = json.loads(lib.discovery_config_json or "{}")
    sentinel = cfg.get("mount_sentinel") if isinstance(cfg, dict) else None
    res = check_library_accessibility(lib.root_path, mount_sentinel=sentinel if isinstance(sentinel, str) else None,
                                      count_entries=cfg.get("selection_mode") != "selected")
    lib.health_status = res.status
    lib.last_health_check_at = datetime.now(timezone.utc)
    lib.last_error = res.error
    if res.resolved_unc and not lib.unc_path:
        lib.unc_path = res.resolved_unc
    db.commit()
    return {
        "accessible": res.accessible,
        "status": res.status,
        "latency_ms": res.latency_ms,
        "entry_count": res.entry_count,
        "resolved_unc": res.resolved_unc,
        "case_sensitive": res.case_sensitive,
        "error": res.error,
        "access_mode": "read_only",
    }


@router.post("/{library_id}/dry-run")
def dry_run_library(
    library_id: str,
    body: DryRunRequest = DryRunRequest(),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    lib = db.get(Library, library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Library not found")
    override = json.loads(lib.discovery_config_json or "{}")
    override["compute_dir_sizes"] = body.compute_dir_sizes
    started = time.perf_counter()
    _validate_source_root(lib.root_path, lib.unc_path)
    result = observe_library(lib, DiscoveryRequest(), options=override, max_items=body.max_items)
    if result.coverage.status in {"offline", "failed"}:
        raise HTTPException(status_code=503, detail="Unable to read the selected library.")
    report = describe_discovery(lib.root_path, result, started)
    if lib.library_type == "automatic":
        relationships = AutomaticDiscoveryHandler(override, body.max_items).group(result.assets).relationships
    elif lib.library_type in {"photography", "mixed"}:
        relationships = PhotographyHandler().group(result.assets).relationships
    else:
        relationships = ()
    return {
        "library_id": lib.id,
        "root_path": report.root_path,
        "elapsed_ms": report.elapsed_ms,
        "total_assets": report.total_assets,
        "total_versions": report.total_versions,
        "total_size_bytes": report.total_size_bytes,
        "category_counts": report.category_counts,
        "format_counts": report.format_counts,
        "links_found": report.links_found,
        "assets_with_links": report.assets_with_links,
        "suspected_dead_links": report.suspected_dead_links,
        "assets_with_local_previews": report.assets_with_local_previews,
        "assets_with_videos": report.assets_with_videos,
        "assets_with_descriptors": report.assets_with_descriptors,
        "warnings": report.warnings,
        "sample_assets": report.sample_assets,
        "coverage": asdict(result.coverage),
        "photo_relationships": [
            asdict(link) for link in relationships if link.method == "photography"
        ][:100],
        "relationships": [
            asdict(link) for link in relationships[:100]
        ],
    }


def _review_subject(
    db: Session, library_id: str, admin: User, request: Request,
) -> tuple[Library, str]:
    require_operation(request, Operation.SEARCH)
    lib = db.get(Library, library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Connection not available")
    if not db.scalar(select(library_access(lib.id, admin.id))):
        raise HTTPException(status_code=404, detail="Connection not available")
    token = request_token(request)
    return lib, f"{admin.id}:{token.id if token else 'session'}"


@router.post("/{library_id}/discovery-policy/preview")
def preview_discovery_policy(
    library_id: str, body: AutomaticPolicyRequest, request: Request,
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    lib, principal = _review_subject(db, library_id, admin, request)
    config = _validated_discovery_config("automatic", body.discovery_config)
    state, scope = _existing_scope(db, lib, admin.id, lib.root_path, lib.unc_path, "automatic", config)
    _validate_folder_rules(lib.root_path, config, db, lib.id)
    try:
        review = review_policy(db, lib, admin.id, config, ownership=state)
    except DiscoveryPolicyError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return {**review.report, "obsolete_managed_exclusions": _obsolete_managed(db, lib, scope),
            "confirmation": issue_confirmation(review, principal)}


def _obsolete_managed(db: Session, lib: Library, scope: dict):
    creation = db.scalar(select(AuditLog.details_json).where(
        AuditLog.action == "library_create", AuditLog.resource_id == lib.id,
    ).limit(1))
    original = json.loads(creation or "{}").get("managed_exclusions", {})
    active = {m["relative_path"]: m["library_id"] for m in scope["managed_exclusions"]}
    saved = AutomaticOptions.from_config(json.loads(lib.discovery_config_json or "{}"))
    return [path for path, owner in original.items() if active.get(path) != owner and saved.excludes(path)]


@router.get("/{library_id}/discovery-policy/history")
def policy_history(library_id: str, request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    _review_subject(db, library_id, admin, request)
    rows = db.execute(text(
        "SELECT id, library_type, config_json, changed_at FROM library_scope_history "
        "WHERE library_id = :lib ORDER BY id DESC LIMIT 50"
    ), {"lib": library_id})
    return [{"id": row.id, "mode": row.library_type, "discovery_config": json.loads(row.config_json),
             "changed_at": row.changed_at} for row in rows]


@router.post("/{library_id}/discovery-policy/estimate")
def estimate_policy(library_id: str, body: AutomaticPolicyRequest, request: Request,
                    admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Count cached, viewer-visible rows inside a proposed selector, without source I/O."""
    lib, _ = _review_subject(db, library_id, admin, request)
    config = _validated_discovery_config("automatic", body.discovery_config)
    if config.get("scope_version") != 2:
        raise HTTPException(status_code=422, detail="Choose a versioned folder selector.")
    eligible = func.depot_scope_visible(json.dumps(config), Asset.relative_path) == 1
    count = db.scalar(select(func.count(Asset.id)).where(
        Asset.library_id == lib.id, asset_access(admin.id), eligible,
    )) if lib.last_scan_at else None
    return {"catalog_items": count, "as_of": lib.last_scan_at, "raw_files": None, "bytes": None}


@router.post("/{library_id}/discovery-policy/reviews", status_code=202)
def queue_policy_review(library_id: str, body: AutomaticPolicyRequest, request: Request,
                        admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    lib, _ = _review_subject(db, library_id, admin, request)
    config = _validated_discovery_config("automatic", body.discovery_config)
    state, scope = _existing_scope(db, lib, admin.id, lib.root_path, lib.unc_path, "automatic", config)
    _validate_folder_rules(lib.root_path, config, db, lib.id)
    token = request_token(request)
    job = enqueue_job(db, POLICY_REVIEW_JOB, library_id=lib.id, created_by=admin.id, payload={
        "config": config, "token_id": token.id if token else None, "obsolete": _obsolete_managed(db, lib, scope),
        "revision": review_job_revision(db, lib.id, admin.id, state),
    })
    return {"id": job.id, "status": job.status}


@router.api_route("/{library_id}/discovery-policy/reviews/{job_id}", methods=["GET", "DELETE"])
def policy_review_status(library_id: str, job_id: str, request: Request,
                         admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    lib, _ = _review_subject(db, library_id, admin, request)
    job = db.get(BackgroundJob, job_id)
    if not job or job.job_type != POLICY_REVIEW_JOB or job.library_id != lib.id or job.created_by != admin.id:
        raise HTTPException(status_code=404, detail="Review unavailable.")
    payload = json.loads(job.payload_json)
    token = request_token(request)
    if payload["token_id"] != (token.id if token else None):
        raise HTTPException(status_code=404, detail="Review unavailable.")
    if request.method == "DELETE":
        db.execute(update(BackgroundJob).where(BackgroundJob.id == job.id,
                   BackgroundJob.status.in_(("queued", "running"))).values(
                       status="cancelled", stage="Cancelled", finished_at=datetime.now(timezone.utc)))
        db.commit()
    elif payload["revision"] != review_job_revision(db, lib.id, admin.id, library_scope.topology(db, admin.id)):
        raise HTTPException(status_code=409, detail="Connections or permissions changed. Review the policy again.")
    return {"status": job.status, "stage": job.stage, "entries": job.progress_current,
            "report": json.loads(job.result_json) if job.status == "completed" else None,
            "error": "Review failed. Check access and retry." if job.status == "failed" else None}


@router.post("/{library_id}/discovery-policy/apply", dependencies=[Depends(_guard_source_change)])
def confirm_discovery_policy(
    library_id: str, body: ApplyAutomaticPolicyRequest, request: Request,
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    lib, principal = _review_subject(db, library_id, admin, request)
    config = _validated_discovery_config("automatic", body.discovery_config)
    state, _ = _existing_scope(db, lib, admin.id, lib.root_path, lib.unc_path, "automatic", config)
    _validate_folder_rules(lib.root_path, config, db, lib.id)
    try:
        review = review_policy(db, lib, admin.id, config, ownership=state)
        apply_policy(db, lib, admin.id, principal, review, body.confirmation)
    except DiscoveryPolicyError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    log_audit(db, "library_discovery_policy_applied", "library", library_id, user=admin,
              details={"mode": "automatic", "observed_count": review.report["observed_count"]},
              ip_address=get_client_ip(request))
    return serialize_library(db.get(Library, library_id))


def _validate_source_root(root: str, unc: str | None = None) -> None:
    try:
        for source in (root.strip(), (unc or "").strip()):
            if source:
                library_reader("", source)
    except (OSError, PathSecurityError, CatalogSchemaError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _validated_discovery_config(kind: str, config: dict[str, Any]) -> dict[str, Any]:
    try:
        return normalized_discovery_config(kind, config)
    except (PathSecurityError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{library_id}/scan")
def trigger_scan(
    library_id: str,
    body: ScanRequest = ScanRequest(),
    request: Request = None,  # type: ignore[assignment]
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    lib = db.get(Library, library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Library not found")
    selection = {}
    if body.subtree is not None:
        if not db.scalar(select(library_access(lib.id, admin.id, Operation.ADMIN))):
            raise HTTPException(status_code=404, detail="Connection unavailable")
        try:
            folder, stamp = scoped_scan(db, lib, body.subtree)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        selection = {"subtree": folder, "scope_stamp": stamp}
    db.rollback()
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    existing = db.scalar(
        select(BackgroundJob)
        .where(
            BackgroundJob.library_id == lib.id,
            BackgroundJob.job_type == "scan_library",
            BackgroundJob.status.in_(["queued", "running"]),
        )
        .limit(1)
    )
    if existing is not None:
        running = json.loads(existing.payload_json or "{}")
        if running.get("subtree") != selection.get("subtree") or running.get("scope_stamp") != selection.get("scope_stamp"):
            raise HTTPException(status_code=409, detail="A different scan scope is already queued for this connection.")
        return {"job_id": existing.id, "status": existing.status, "already_running": True}
    job = enqueue_job(
        db,
        "scan_library",
        library_id=lib.id,
        payload={
            **selection,
            "force": body.force,
            "compute_dir_sizes": bool(body.compute_dir_sizes) if body.compute_dir_sizes is not None else False,
            "allow_empty_root": body.allow_empty_root,
        },
        created_by=admin.id,
    )
    if request:
        log_audit(db, "library_scan_queued", "library", lib.id, user=admin, ip_address=get_client_ip(request))
    return {"job_id": job.id, "status": job.status, "already_running": False}


@router.post("/{library_id}/enrich")
def trigger_library_enrich(
    library_id: str,
    body: EnrichRequest = EnrichRequest(),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    lib = db.get(Library, library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Library not found")
    existing = db.scalar(
        select(BackgroundJob)
        .where(
            BackgroundJob.library_id == lib.id,
            BackgroundJob.job_type == "enrich_library",
            BackgroundJob.status.in_(["queued", "running"]),
        )
        .limit(1)
    )
    if existing is not None:
        return {"job_id": existing.id, "status": existing.status, "already_running": True}
    job = enqueue_job(
        db,
        "enrich_library",
        library_id=lib.id,
        payload={"only_pending": body.only_pending},
        created_by=admin.id,
    )
    return {"job_id": job.id, "status": job.status, "already_running": False}


@router.post("/{library_id}/derivatives", status_code=202)
def trigger_library_derivatives(
    library_id: str,
    body: DerivativesRequest = DerivativesRequest(),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    lib = db.get(Library, library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Library not found")
    job = enqueue_job(
        db,
        "generate_library_derivatives",
        library_id=lib.id,
        payload={"include_video_proxy": body.include_video_proxy},
        created_by=admin.id,
    )
    return {"job_id": job.id, "status": job.status}


@router.post("/{library_id}/relocate/preview")
def relocate_preview(
    library_id: str,
    body: RelocateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _validate_source_root(body.new_root_path)
    lib = db.get(Library, library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="Library not found")
    _existing_scope(db, lib, _admin.id, body.new_root_path, body.new_unc_path, lib.library_type,
                    json.loads(lib.discovery_config_json))
    try:
        return preview_library_relocation(db, library_id, body.new_root_path)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/{library_id}/relocate/apply", dependencies=[Depends(_guard_source_change)])
def relocate_apply(
    library_id: str,
    body: RelocateRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _validate_source_root(body.new_root_path)
    lib = db.get(Library, library_id)
    state, _ = _existing_scope(db, lib, admin.id, body.new_root_path, body.new_unc_path, lib.library_type,
                            json.loads(lib.discovery_config_json))
    try:
        result = apply_library_relocation(
            db,
            library_id,
            new_root_path=body.new_root_path,
            new_unc_path=body.new_unc_path,
            performed_by=admin.id,
            before_write=lambda: _lock_scope(db, admin.id, state),
        )
        log_audit(
            db,
            "library_relocate",
            "library",
            library_id,
            user=admin,
            details=result,
            ip_address=get_client_ip(request),
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
