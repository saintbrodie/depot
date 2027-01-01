"""Administration dashboard, issue center, jobs, settings, audit logs, and catalog export API."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import socket
import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, exists, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from app.api.deps import get_client_ip, require_admin, require_search, serialize_library, token_allows
from app.config import get_settings
from app.core.security import log_audit
from app.database import get_db
from app.models.ai import AiSuggestion
from app.models.asset import Asset, AssetLink, AssetPreview
from app.models.catalog import CatalogItem, CatalogOccurrence, CatalogRelationship
from app.models.job import AppSetting, BackgroundJob, DownloadHistory
from app.models.library import Library
from app.models.taxonomy import AssetTag, Category, Tag
from app.models.user import AuditLog, User
from app.services.archives import clear_archive_cache, get_archive_cache_stats
from app.services.catalog import deduplicated_storage_bytes
from app.services.descriptors import slugify
from app.services.catalog_access import Operation, asset_access, library_access
from app.services.inference import find_exact_duplicates
from app.services.jobs import enqueue_job
from app.services.search import bump_catalog_generation, sync_asset_fts
from app.services.zip_exports import ZIP_EXPORT_JOB
from app.services.discovery_policy import POLICY_REVIEW_JOB

PRIVATE_JOB_TYPES = (ZIP_EXPORT_JOB, POLICY_REVIEW_JOB)

router = APIRouter(prefix="/api/admin", tags=["admin"])
jobs_router = APIRouter(prefix="/api/jobs", tags=["jobs"])
health_router = APIRouter(prefix="/api/health", tags=["health"])


@health_router.get("/catalog")
def get_catalog_health(
    request: Request,
    library_id: str | None = Query(default=None),
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    """Viewer-scoped catalog health view with denominators, duplicates, missing previews, and review counts."""
    visible_libs_stmt = select(Library).where(library_access(Library.id, user.id, Operation.SEARCH))
    if library_id:
        target_lib = db.scalar(visible_libs_stmt.where(Library.id == library_id))
        if target_lib is None:
            raise HTTPException(status_code=404, detail="Library not found")
        visible_libs = [target_lib]
    else:
        visible_libs = list(db.scalars(visible_libs_stmt.order_by(Library.name)).all())

    lib_ids = [lib.id for lib in visible_libs]
    excluded_rules_count = 0
    for lib in visible_libs:
        try:
            cfg = json.loads(lib.discovery_config_json or "{}")
            ex = cfg.get("exclude_paths") if isinstance(cfg, dict) else None
            if isinstance(ex, list):
                excluded_rules_count += len([e for e in ex if isinstance(e, str) and e.strip()])
        except (TypeError, ValueError):
            pass

    conds = [asset_access(user.id, Operation.SEARCH)]
    if library_id:
        conds.append(Asset.library_id == library_id)
    visible_ids_subq = select(Asset.id).where(*conds).correlate(None)
    total_assets = int(db.scalar(select(func.count(Asset.id)).where(*conds)) or 0)

    unknown_cond = or_(
        Asset.package_format == "unknown",
        CatalogItem.kind.is_(None),
        CatalogItem.kind == "unknown",
    )
    unknown_format_count = int(
        db.scalar(
            select(func.count(Asset.id))
            .outerjoin(CatalogItem, CatalogItem.asset_id == Asset.id)
            .where(*conds, unknown_cond)
        )
        or 0
    )

    uncat_cond = or_(
        Asset.category_id.is_(None),
        Category.slug == "uncategorized",
        CatalogItem.kind.is_(None),
        CatalogItem.kind == "unknown",
    )
    uncat_base = (
        select(
            Asset.id,
            Asset.title,
            Asset.relative_path,
            Asset.package_format,
            func.coalesce(CatalogItem.kind, "unknown").label("kind"),
        )
        .outerjoin(Category, Category.id == Asset.category_id)
        .outerjoin(CatalogItem, CatalogItem.asset_id == Asset.id)
        .where(*conds, uncat_cond)
    )
    uncategorized_count = int(
        db.scalar(
            select(func.count(Asset.id))
            .outerjoin(Category, Category.id == Asset.category_id)
            .outerjoin(CatalogItem, CatalogItem.asset_id == Asset.id)
            .where(*conds, uncat_cond)
        )
        or 0
    )
    uncategorized_items = [
        {
            "id": row.id,
            "title": row.title,
            "relative_path": row.relative_path,
            "package_format": row.package_format,
            "kind": row.kind,
        }
        for row in db.execute(uncat_base.order_by(Asset.title).limit(50)).all()
    ]

    no_preview_cond = ~exists(
        select(1).where(AssetPreview.asset_id == Asset.id).correlate(Asset)
    )
    missing_preview_count = int(
        db.scalar(select(func.count(Asset.id)).where(*conds, no_preview_cond)) or 0
    )
    missing_preview_items = [
        {
            "id": row.id,
            "title": row.title,
            "relative_path": row.relative_path,
            "package_format": row.package_format,
        }
        for row in db.execute(
            select(Asset.id, Asset.title, Asset.relative_path, Asset.package_format)
            .where(*conds, no_preview_cond)
            .order_by(Asset.title)
            .limit(50)
        ).all()
    ]

    stale_previews_count = 0
    for (tech_json,) in db.execute(
        select(Asset.technical_metadata_json).where(
            *conds,
            Asset.technical_metadata_json.like('%"media"%'),
        )
    ).all():
        try:
            tech = json.loads(tech_json or "{}")
            media = tech.get("media") if isinstance(tech, dict) and isinstance(tech.get("media"), dict) else {}
            if media.get("status") == "error" or media.get("stale") is True:
                stale_previews_count += 1
        except (TypeError, ValueError):
            pass

    offline_or_missing_count = int(
        db.scalar(
            select(func.count(Asset.id)).where(*conds, Asset.availability_status != "available")
        )
        or 0
    )

    exact_dups = find_exact_duplicates(db, user.id, library_id=library_id)

    failed_jobs_stmt = select(func.count(BackgroundJob.id)).where(
        BackgroundJob.status == "failed",
        BackgroundJob.job_type.not_in(PRIVATE_JOB_TYPES),
        or_(
            BackgroundJob.library_id.is_(None),
            BackgroundJob.library_id.in_(lib_ids or ["__none__"]),
        ),
        or_(
            BackgroundJob.asset_id.is_(None),
            BackgroundJob.asset_id.in_(visible_ids_subq),
        ),
    )
    failed_jobs_count = int(db.scalar(failed_jobs_stmt) or 0)

    pending_reviews: dict[str, int] | None = None
    if user.role == "admin" and token_allows(request, Operation.ADMIN):
        parent_asset = aliased(Asset)
        child_asset = aliased(Asset)
        rel_pending = int(
            db.scalar(
                select(func.count(CatalogRelationship.id))
                .join(CatalogItem, CatalogItem.id == CatalogRelationship.parent_id)
                .join(parent_asset, parent_asset.id == CatalogItem.asset_id)
                .join(CatalogOccurrence, CatalogOccurrence.id == CatalogRelationship.occurrence_id)
                .join(child_asset, child_asset.id == CatalogOccurrence.container_asset_id)
                .where(
                    CatalogRelationship.decision == "suggested",
                    CatalogRelationship.method == "automatic",
                    parent_asset.id.in_(visible_ids_subq),
                    child_asset.id.in_(visible_ids_subq),
                )
            )
            or 0
        )
        photo_pending = int(
            db.scalar(
                select(func.count(CatalogRelationship.id))
                .join(CatalogItem, CatalogItem.id == CatalogRelationship.parent_id)
                .join(CatalogOccurrence, CatalogOccurrence.id == CatalogRelationship.occurrence_id)
                .join(child_asset, child_asset.id == CatalogOccurrence.container_asset_id)
                .where(
                    CatalogRelationship.decision == "suggested",
                    CatalogRelationship.method != "automatic",
                    child_asset.id.in_(visible_ids_subq),
                )
            )
            or 0
        )
        ai_pending = int(
            db.scalar(
                select(func.count(AiSuggestion.id)).where(
                    AiSuggestion.decision == "pending",
                    AiSuggestion.asset_id.in_(visible_ids_subq),
                )
            )
            or 0
        )
        pending_reviews = {
            "photo_reviews": photo_pending,
            "relationship_reviews": rel_pending,
            "ai_suggestions": ai_pending,
        }

    return {
        "library_id": library_id,
        "denominators": {
            "total_assets": total_assets,
            "total_libraries": len(visible_libs),
            "online_libraries": sum(1 for lib in visible_libs if lib.health_status in ("online", "degraded")),
            "offline_libraries": sum(1 for lib in visible_libs if lib.health_status == "offline"),
            "excluded_rules_count": excluded_rules_count,
        },
        "uncategorized": {
            "count": uncategorized_count,
            "items": uncategorized_items,
        },
        "unknown_format_count": unknown_format_count,
        "missing_previews": {
            "count": missing_preview_count,
            "items": missing_preview_items,
        },
        "stale_previews_count": stale_previews_count,
        "offline_or_missing_count": offline_or_missing_count,
        "exact_duplicates": {
            "group_count": len(exact_dups),
            "groups": exact_dups[:20],
        },
        "failed_jobs_count": failed_jobs_count,
        "pending_reviews": pending_reviews,
    }


def _serialize_job(j: BackgroundJob, lib_names: dict[str, str]) -> dict[str, Any]:
    pct: int | None = None
    if j.progress_total and j.progress_total > 0:
        pct = min(100, int(round((j.progress_current / j.progress_total) * 100)))
    try:
        details = json.loads(j.checkpoint_json or "{}")
        if not isinstance(details, dict):
            details = {}
    except (TypeError, ValueError):
        details = {}
    return {
        "id": j.id,
        "job_type": j.job_type,
        "library_id": j.library_id,
        "library_name": lib_names.get(j.library_id) if j.library_id else None,
        "asset_id": j.asset_id,
        "status": j.status,
        "progress_current": j.progress_current,
        "progress_total": j.progress_total,
        "percent": pct,
        "stage": j.stage,
        "progress_details": details,
        "result": json.loads(j.result_json or "{}"),
        "error_message": j.error_message,
        "created_at": j.created_at.isoformat() if j.created_at else None,
        "started_at": j.started_at.isoformat() if j.started_at else None,
        "finished_at": j.finished_at.isoformat() if j.finished_at else None,
    }


@jobs_router.get("/active")
def get_active_jobs(request: Request, user: User = Depends(require_search), db: Session = Depends(get_db)):
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=15)
    libraries = select(Library).where(library_access(Library.id, user.id))
    lib_names = {lib.id: lib.name for lib in db.scalars(libraries)}
    visible = select(BackgroundJob).where(
        BackgroundJob.job_type.not_in(PRIVATE_JOB_TYPES),
        or_(BackgroundJob.library_id.is_(None), BackgroundJob.library_id.in_(libraries.with_only_columns(Library.id))),
        or_(
            BackgroundJob.asset_id.is_(None),
            BackgroundJob.asset_id.in_(select(Asset.id).where(asset_access(user.id))),
        ),
    )

    def serialize(job: BackgroundJob) -> dict[str, Any]:
        data = _serialize_job(job, lib_names)
        if user.role != "admin" or not token_allows(request, Operation.ADMIN):
            data.update(stage=job.status, progress_details={}, result={}, error_message=None)
        return data

    active_rows = db.scalars(
        visible
        .where(BackgroundJob.status.in_(["queued", "running"]))
        .order_by(BackgroundJob.created_at.asc())
        .limit(20)
    ).all()
    recent_rows = db.scalars(
        visible
        .where(
            BackgroundJob.status.in_(["completed", "failed", "cancelled"]),
            BackgroundJob.finished_at.is_not(None),
            BackgroundJob.finished_at >= cutoff,
        )
        .order_by(desc(BackgroundJob.finished_at))
        .limit(5)
    ).all()
    return {
        "active": [serialize(j) for j in active_rows],
        "recently_finished": [serialize(j) for j in recent_rows],
    }


class SettingsUpdateRequest(BaseModel):
    updates: dict[str, Any]


class NetworkSettingsRequest(BaseModel):
    expose_to_lan: bool | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    auto_restart: bool = True


RESTART_EXIT_CODE = 42


def _check_port_available(host: str, port: int) -> None:
    """Verify a TCP port can be bound before persisting a live port switch."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
        except PermissionError:
            raise HTTPException(
                status_code=400,
                detail=f"Permission denied binding port {port}. Try a port between 1024 and 65535.",
            )
        except OSError:
            raise HTTPException(
                status_code=409,
                detail=f"Port {port} is already in use by another application. Choose a different port.",
            )


def _detect_lan_urls(port: int) -> dict[str, Any]:
    hostname = socket.gethostname()
    primary_ip: str | None = None
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith(("127.", "169.254.")):
                primary_ip = ip
    except OSError:
        pass

    discovered_ips: list[str] = []
    if primary_ip:
        discovered_ips.append(primary_ip)
    try:
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith(("127.", "169.254.")) and ip not in discovered_ips:
                discovered_ips.append(ip)
    except OSError:
        pass

    lan_urls: list[dict[str, str]] = []
    for ip in discovered_ips:
        label = "Primary LAN IP" if ip == primary_ip else "Alternate Interface IP"
        lan_urls.append({"label": label, "url": f"http://{ip}:{port}"})
    if hostname:
        lan_urls.append({"label": "Hostname", "url": f"http://{hostname}:{port}"})

    firewall_command = (
        f'New-NetFirewallRule -DisplayName "Depot Asset Library (TCP {port})" '
        f"-Direction Inbound -Protocol TCP -LocalPort {port} -Action Allow -Profile Private,Domain"
    )
    return {
        "hostname": hostname,
        "primary_lan_ip": primary_ip,
        "lan_urls": lan_urls,
        "firewall_command": firewall_command,
    }


def _read_network_state(db: Session) -> dict[str, Any]:
    settings = get_settings()
    row = db.get(AppSetting, "expose_to_lan")
    if row is not None:
        try:
            expose_to_lan = bool(json.loads(row.value_json or "false"))
        except (ValueError, TypeError):
            expose_to_lan = False
    else:
        expose_to_lan = bool(settings.expose_lan)

    effective_host = os.environ.get("DEPOT_EFFECTIVE_HOST") or (
        "0.0.0.0" if settings.expose_lan else settings.host
    )
    try:
        effective_port = int(os.environ.get("DEPOT_EFFECTIVE_PORT") or settings.port)
    except ValueError:
        effective_port = settings.port

    port_row = db.get(AppSetting, "server_port")
    configured_port = effective_port
    if port_row is not None:
        try:
            parsed = int(json.loads(port_row.value_json or str(effective_port)))
            if 1 <= parsed <= 65535:
                configured_port = parsed
        except (ValueError, TypeError):
            configured_port = effective_port

    desired_host = "0.0.0.0" if expose_to_lan else "127.0.0.1"
    is_exposed_now = effective_host in ("0.0.0.0", "::", "")
    can_auto_restart = os.environ.get("DEPOT_MANAGED_BY_LAUNCHER") == "1"
    host_restart_needed = (expose_to_lan != is_exposed_now) if expose_to_lan else (effective_host != desired_host)
    restart_required = host_restart_needed or (configured_port != effective_port)

    info = _detect_lan_urls(configured_port)
    return {
        "expose_to_lan": expose_to_lan,
        "configured_port": configured_port,
        "effective_host": effective_host,
        "effective_port": effective_port,
        "is_exposed_now": is_exposed_now,
        "restart_required": restart_required,
        "can_auto_restart": can_auto_restart,
        **info,
    }


@router.get("/network")
def get_network_settings(_admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return _read_network_state(db)


@router.patch("/network")
def update_network_settings(
    body: NetworkSettingsRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    current = _read_network_state(db)
    if body.expose_to_lan is None and body.port is None:
        return {**current, "restarting": False}

    if body.port is not None and body.port != current["effective_port"]:
        target_expose = body.expose_to_lan if body.expose_to_lan is not None else current["expose_to_lan"]
        target_host = "0.0.0.0" if target_expose else "127.0.0.1"
        _check_port_available(target_host, body.port)

    if body.expose_to_lan is not None:
        val_json = json.dumps(bool(body.expose_to_lan))
        row = db.get(AppSetting, "expose_to_lan")
        if row:
            row.value_json = val_json
        else:
            db.add(
                AppSetting(
                    key="expose_to_lan",
                    value_json=val_json,
                    description="Bind server to 0.0.0.0 so other devices on your LAN can access Depot",
                )
            )

    if body.port is not None:
        port_json = json.dumps(int(body.port))
        port_row = db.get(AppSetting, "server_port")
        if port_row:
            port_row.value_json = port_json
        else:
            db.add(
                AppSetting(
                    key="server_port",
                    value_json=port_json,
                    description="TCP port Depot listens on (1-65535; recommended 1024-65535)",
                )
            )

    db.commit()

    state = _read_network_state(db)
    log_audit(
        db,
        "network_settings_update",
        "settings",
        "network",
        user=admin,
        details={
            "expose_to_lan": state["expose_to_lan"],
            "configured_port": state["configured_port"],
            "effective_host": state["effective_host"],
            "effective_port": state["effective_port"],
            "restart_required": state["restart_required"],
            "auto_restart": body.auto_restart,
        },
        ip_address=get_client_ip(request),
    )

    restarting = False
    if body.auto_restart and state["restart_required"] and state["can_auto_restart"]:
        restarting = True
        threading.Timer(0.4, lambda: os._exit(RESTART_EXIT_CODE)).start()

    return {**state, "restarting": restarting}


class MergePublishersRequest(BaseModel):
    source_publishers: list[str] = Field(min_length=1, max_length=200)
    target_publisher: str = Field(min_length=1, max_length=200)


class MergeTagsRequest(BaseModel):
    source_tag_ids: list[str] = Field(min_length=1, max_length=200)
    target_name: str = Field(min_length=1, max_length=100)


class LinkUpdateRequest(BaseModel):
    url: str = Field(min_length=4, max_length=2000)


def _normalize_publisher_key(name: str) -> str:
    n = re.sub(
        r"\b(llc|inc|ltd|corp|co|studios?|games?|interactive|entertainment|digital|3d)\b",
        "",
        name.lower(),
    )
    return re.sub(r"[^a-z0-9]+", "", n)


@router.get("/publishers")
def list_publishers_admin(
    q: str | None = Query(default=None),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rows = db.execute(
        select(Asset.publisher, func.count(Asset.id))
        .where(Asset.publisher.is_not(None), Asset.publisher != "")
        .group_by(Asset.publisher)
        .order_by(desc(func.count(Asset.id)), func.lower(Asset.publisher))
    ).all()

    all_items = [{"name": name, "asset_count": cnt} for name, cnt in rows]

    # Detect near-duplicate publisher variants across ALL publishers
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in all_items:
        key = _normalize_publisher_key(item["name"])
        if key:
            groups[key].append(item)

    suggestions = []
    for key, members in groups.items():
        if len(members) > 1:
            members_sorted = sorted(members, key=lambda x: (-x["asset_count"], len(x["name"]), x["name"].lower()))
            suggestions.append(
                {
                    "key": key,
                    "suggested_target": members_sorted[0]["name"],
                    "variants": members_sorted,
                    "total_assets": sum(m["asset_count"] for m in members_sorted),
                }
            )
    suggestions.sort(key=lambda s: -s["total_assets"])

    filtered = all_items
    if q and q.strip():
        needle = q.strip().lower()
        filtered = [i for i in all_items if needle in i["name"].lower()]

    return {"items": filtered, "total": len(all_items), "suggestions": suggestions}


@router.post("/publishers/merge")
def merge_publishers(
    body: MergePublishersRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    target = body.target_publisher.strip()
    if not target:
        raise HTTPException(status_code=400, detail="target_publisher cannot be empty")
    sources = list({s.strip() for s in body.source_publishers if s and s.strip()})
    if not sources:
        raise HTTPException(status_code=400, detail="No valid source publishers provided")

    assets = db.scalars(select(Asset).where(Asset.publisher.in_(sources))).all()
    updated = 0
    for asset in assets:
        overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
        changed = asset.publisher != target
        asset.publisher = target
        if "publisher" not in overrides:
            overrides.add("publisher")
            asset.manual_override_fields_json = json.dumps(sorted(overrides))
        if changed:
            updated += 1
        sync_asset_fts(db, asset.id)

    if updated:
        bump_catalog_generation(db)
    db.commit()
    log_audit(
        db,
        "publisher_merge",
        "publisher",
        target,
        user=admin,
        details={"sources": sources, "target": target, "updated_assets": updated},
        ip_address=get_client_ip(request),
    )
    return {"status": "merged", "target_publisher": target, "updated_assets": updated, "matched_assets": len(assets)}


@router.post("/tags/merge")
def merge_tags(
    body: MergeTagsRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    target_name = body.target_name.strip()
    target_slug = slugify(target_name)
    if not target_slug:
        raise HTTPException(status_code=400, detail="Invalid target tag name")

    source_ids = list(dict.fromkeys(body.source_tag_ids))
    source_tags = db.scalars(select(Tag).where(Tag.id.in_(source_ids))).all()
    if not source_tags:
        raise HTTPException(status_code=404, detail="No matching source tags found")

    target_tag = db.scalar(select(Tag).where(Tag.slug == target_slug))
    if target_tag is None:
        # Reuse the first source tag when doing a pure rename to preserve its ID
        if len(source_tags) == 1:
            target_tag = source_tags[0]
            target_tag.name = target_name
            target_tag.slug = target_slug
            db.flush()
        else:
            target_tag = Tag(name=target_name, slug=target_slug)
            db.add(target_tag)
            db.flush()
    else:
        target_tag.name = target_name

    affected_assets: set[str] = set()
    existing_target_items = set(
        db.scalars(select(AssetTag.item_id).where(AssetTag.tag_id == target_tag.id)).all()
    )
    removed_tags = 0

    for st in source_tags:
        if st.id == target_tag.id:
            links = db.scalars(select(AssetTag).where(AssetTag.tag_id == st.id)).all()
            affected_assets.update(l.asset_id for l in links if l.asset_id)
            continue
        links = db.scalars(select(AssetTag).where(AssetTag.tag_id == st.id)).all()
        for lnk in links:
            if lnk.asset_id:
                affected_assets.add(lnk.asset_id)
            if lnk.item_id in existing_target_items:
                db.delete(lnk)
            else:
                lnk.tag_id = target_tag.id
                existing_target_items.add(lnk.item_id)
        db.flush()
        db.delete(st)
        removed_tags += 1

    db.flush()
    for aid in affected_assets:
        sync_asset_fts(db, aid)
    bump_catalog_generation(db)
    db.commit()

    log_audit(
        db,
        "tag_merge",
        "tag",
        target_tag.id,
        user=admin,
        details={
            "target_name": target_name,
            "source_count": len(source_tags),
            "removed_tags": removed_tags,
            "affected_assets": len(affected_assets),
        },
        ip_address=get_client_ip(request),
    )
    return {
        "status": "merged",
        "target_tag": {"id": target_tag.id, "name": target_tag.name, "slug": target_tag.slug},
        "affected_assets": len(affected_assets),
        "removed_tags": removed_tags,
    }


@router.get("/dashboard")
def get_dashboard(_admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    all_asset_rows = db.execute(select(Asset.library_id, Asset.relative_path, Asset.total_size_bytes, Asset.category_id)).all()
    total_assets = len(all_asset_rows)
    total_bytes = deduplicated_storage_bytes((lid, rel, sz) for lid, rel, sz, _ in all_asset_rows)
    cat_entries: dict[str | None, list[tuple[str, str, int]]] = defaultdict(list)
    for lid, rel, sz, cid in all_asset_rows:
        cat_entries[cid].append((lid, rel, sz))
    with_desc = db.scalar(select(func.count(Asset.id)).where(Asset.description != "")) or 0
    with_pub = db.scalar(select(func.count(Asset.id)).where(Asset.publisher.is_not(None), Asset.publisher != "")) or 0
    with_preview_subq = select(AssetPreview.asset_id).where(AssetPreview.media_type == "image").distinct()
    with_preview = db.scalar(select(func.count(Asset.id)).where(Asset.id.in_(with_preview_subq))) or 0
    with_link_subq = select(AssetLink.asset_id).distinct()
    with_link = db.scalar(select(func.count(Asset.id)).where(Asset.id.in_(with_link_subq))) or 0

    broken_links = db.scalar(
        select(func.count(AssetLink.id)).where(AssetLink.status.in_(["broken", "error"]))
    ) or 0
    failed_jobs = db.scalar(
        select(func.count(BackgroundJob.id)).where(BackgroundJob.status == "failed", BackgroundJob.job_type.not_in(PRIVATE_JOB_TYPES))
    ) or 0

    cat_rows = db.execute(
        select(Category.id, Category.name, Category.slug, Category.color, func.count(Asset.id))
        .outerjoin(Asset, Asset.category_id == Category.id)
        .group_by(Category.id)
        .order_by(desc(func.count(Asset.id)))
    ).all()

    fmt_rows = db.execute(
        select(Asset.package_format, func.count(Asset.id))
        .group_by(Asset.package_format)
        .order_by(desc(func.count(Asset.id)))
    ).all()

    libs = db.scalars(select(Library).order_by(Library.name)).all()
    recent_dls = db.scalars(select(DownloadHistory).order_by(desc(DownloadHistory.created_at)).limit(10)).all()

    completeness = {
        "description_pct": round((with_desc / total_assets) * 100, 1) if total_assets else 0.0,
        "publisher_pct": round((with_pub / total_assets) * 100, 1) if total_assets else 0.0,
        "preview_pct": round((with_preview / total_assets) * 100, 1) if total_assets else 0.0,
        "link_pct": round((with_link / total_assets) * 100, 1) if total_assets else 0.0,
    }

    return {
        "totals": {
            "assets": total_assets,
            "storage_bytes": total_bytes,
            "libraries": len(libs),
            "libraries_online": sum(1 for l in libs if l.health_status in ("online", "degraded")),
            "assets_without_previews": total_assets - with_preview,
            "broken_links": broken_links,
            "failed_jobs": failed_jobs,
            "downloads_total": db.scalar(select(func.count(DownloadHistory.id))) or 0,
        },
        "completeness": completeness,
        "categories": [
            {"name": n, "slug": s, "color": c, "count": cnt, "size_bytes": deduplicated_storage_bytes(cat_entries.get(cid, ()))}
            for cid, n, s, c, cnt in cat_rows
        ],
        "formats": [{"format": f, "count": cnt} for f, cnt in fmt_rows],
        "libraries": [serialize_library(l) for l in libs],
        "archive_cache": get_archive_cache_stats(),
        "recent_downloads": [
            {
                "id": d.id,
                "asset_id": d.asset_id,
                "filename": d.filename,
                "bytes_sent": d.bytes_sent,
                "delivery_mode": d.delivery_mode,
                "created_at": d.created_at.isoformat() if d.created_at else None,
            }
            for d in recent_dls
        ],
    }


@router.get("/issues")
def get_issues(_admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    # 1. Broken/blocked links
    bad_links = db.scalars(
        select(AssetLink)
        .where(AssetLink.status.in_(["broken", "blocked", "error"]))
        .order_by(AssetLink.last_checked_at.desc())
        .limit(100)
    ).all()
    broken_items = []
    for l in bad_links:
        a = db.get(Asset, l.asset_id)
        broken_items.append(
            {
                "link_id": l.id,
                "asset_id": l.asset_id,
                "asset_title": a.title if a else "Unknown",
                "url": l.url,
                "marketplace": l.marketplace,
                "status": l.status,
                "http_status": l.http_status,
                "error": l.last_error,
            }
        )

    # 2. Assets without previews
    with_prev_subq = select(AssetPreview.asset_id).where(AssetPreview.media_type == "image").distinct()
    no_prev_assets = db.scalars(
        select(Asset).where(~Asset.id.in_(with_prev_subq)).order_by(Asset.title).limit(100)
    ).all()

    # 3. Potential duplicates (same slug)
    dup_slugs = [
        r[0]
        for r in db.execute(
            select(Asset.slug, func.count(Asset.id)).group_by(Asset.slug).having(func.count(Asset.id) > 1)
        ).all()
    ]
    duplicates = []
    for sl in dup_slugs[:40]:
        group = db.scalars(select(Asset).where(Asset.slug == sl)).all()
        duplicates.append(
            {
                "slug": sl,
                "count": len(group),
                "assets": [
                    {
                        "id": a.id,
                        "title": a.title,
                        "relative_path": a.relative_path,
                        "size_bytes": a.total_size_bytes,
                        "package_format": a.package_format,
                    }
                    for a in group
                ],
            }
        )

    return {
        "broken_links": broken_items,
        "missing_previews": [
            {
                "id": a.id,
                "title": a.title,
                "relative_path": a.relative_path,
                "package_format": a.package_format,
                "has_link": len(a.links) > 0,
            }
            for a in no_prev_assets
        ],
        "potential_duplicates": duplicates,
    }


@router.get("/jobs")
def list_jobs(
    limit: int = Query(default=40, ge=1, le=200),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    jobs = db.scalars(select(BackgroundJob).where(BackgroundJob.job_type.not_in(PRIVATE_JOB_TYPES))
                      .order_by(desc(BackgroundJob.created_at)).limit(limit)).all()
    lib_ids = {j.library_id for j in jobs if j.library_id}
    lib_names: dict[str, str] = {}
    if lib_ids:
        lib_names = dict(
            db.execute(select(Library.id, Library.name).where(Library.id.in_(lib_ids))).all()
        )
    return {
        "items": [_serialize_job(j, lib_names) for j in jobs]
    }


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    job = db.get(BackgroundJob, job_id)
    if job is None or job.job_type in PRIVATE_JOB_TYPES:
        raise HTTPException(status_code=404, detail="Job not found")
    db.execute(update(BackgroundJob).where(
        BackgroundJob.id == job_id, BackgroundJob.status.in_(("queued", "running")),
    ).values(status="cancelled", stage="Cancelled by admin", finished_at=datetime.now(timezone.utc)))
    db.commit()
    db.refresh(job)
    return {"status": job.status}


@router.patch("/links/{link_id}")
def update_link_url(
    link_id: str,
    body: LinkUpdateRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    link = db.get(AssetLink, link_id)
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")
    clean_url = body.url.strip()
    if not clean_url.lower().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="URL must start with http:// or https://")
    link.url = clean_url
    link.normalized_url = clean_url.rstrip("/")
    link.status = "pending"
    link.http_status = None
    link.last_error = None
    db.commit()
    db.refresh(link)
    log_audit(
        db,
        "link_update",
        "asset_link",
        link.id,
        user=admin,
        details={"asset_id": link.asset_id, "url": clean_url},
        ip_address=get_client_ip(request),
    )
    return {
        "id": link.id,
        "asset_id": link.asset_id,
        "url": link.url,
        "normalized_url": link.normalized_url,
        "marketplace": link.marketplace,
        "status": link.status,
        "http_status": link.http_status,
        "last_error": link.last_error,
    }


@router.post("/links/{link_id}/recheck")
def recheck_link(
    link_id: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    link = db.get(AssetLink, link_id)
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")
    link.status = "pending"
    link.http_status = None
    link.last_error = None
    db.commit()
    job = enqueue_job(db, "enrich_asset", asset_id=link.asset_id, created_by=admin.id)
    return {"job_id": job.id, "status": job.status}


@router.get("/settings")
def get_settings_api(_admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(AppSetting).order_by(AppSetting.key)).all()
    return {
        "items": [
            {
                "key": r.key,
                "value": json.loads(r.value_json or "null"),
                "description": r.description,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            for r in rows
        ]
    }


@router.patch("/settings")
def update_settings_api(
    body: SettingsUpdateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    for k, v in body.updates.items():
        row = db.get(AppSetting, k)
        if row:
            row.value_json = json.dumps(v)
        else:
            db.add(AppSetting(key=k, value_json=json.dumps(v), description=""))
    db.commit()
    return {"status": "updated"}


@router.post("/cache/clear")
def clear_cache_api(_admin: User = Depends(require_admin)):
    return clear_archive_cache()


@router.post("/cache/cleanup")
def enqueue_cache_cleanup(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    job = enqueue_job(db, "cache_cleanup", created_by=admin.id)
    return {"job_id": job.id, "status": job.status}


@router.get("/audit-logs")
def list_audit_logs(
    limit: int = Query(default=100, ge=1, le=500),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rows = db.scalars(select(AuditLog).order_by(desc(AuditLog.created_at)).limit(limit)).all()
    return {
        "items": [
            {
                "id": r.id,
                "username": r.username,
                "action": r.action,
                "resource_type": r.resource_type,
                "resource_id": r.resource_id,
                "details": json.loads(r.details_json or "{}"),
                "ip_address": r.ip_address,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }


class RelationshipReviewRequest(BaseModel):
    decision: Literal["accepted", "rejected"]


@router.get("/relationships/review")
def list_relationship_reviews(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    parent_asset = aliased(Asset)
    child_asset = aliased(Asset)
    visible_ids = select(Asset.id).where(asset_access(admin.id)).correlate(None)
    rows = db.execute(
        select(CatalogRelationship, parent_asset, child_asset)
        .join(CatalogItem, CatalogItem.id == CatalogRelationship.parent_id)
        .join(parent_asset, parent_asset.id == CatalogItem.asset_id)
        .join(CatalogOccurrence, CatalogOccurrence.id == CatalogRelationship.occurrence_id)
        .join(child_asset, child_asset.id == CatalogOccurrence.container_asset_id)
        .where(
            CatalogRelationship.method == "automatic",
            CatalogRelationship.decision == "suggested",
            CatalogOccurrence.member_key == "",
            parent_asset.availability_status != "missing",
            child_asset.availability_status != "missing",
            parent_asset.id.in_(visible_ids),
            child_asset.id.in_(visible_ids),
            library_access(parent_asset.library_id, admin.id),
            library_access(child_asset.library_id, admin.id),
        )
        .order_by(CatalogRelationship.id)
    ).all()
    return {
        "items": [
            {
                "id": relation.id,
                "parent_id": parent.id,
                "parent_filename": parent.original_name,
                "parent_path": parent.relative_path,
                "child_id": child.id,
                "child_filename": child.original_name,
                "child_path": child.relative_path,
                "role": relation.role,
                "method": relation.method,
                "confidence": relation.confidence,
                "evidence": relation.evidence,
            }
            for relation, parent, child in rows
        ]
    }


@router.post("/relationships/review/{relationship_id}")
def review_catalog_relationship(
    relationship_id: str,
    body: RelationshipReviewRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    parent_asset = aliased(Asset)
    child_asset = aliased(Asset)
    visible_ids = select(Asset.id).where(asset_access(admin.id)).correlate(None)
    row = db.execute(
        select(CatalogRelationship, parent_asset, child_asset)
        .join(CatalogItem, CatalogItem.id == CatalogRelationship.parent_id)
        .join(parent_asset, parent_asset.id == CatalogItem.asset_id)
        .join(CatalogOccurrence, CatalogOccurrence.id == CatalogRelationship.occurrence_id)
        .join(child_asset, child_asset.id == CatalogOccurrence.container_asset_id)
        .where(
            CatalogRelationship.id == relationship_id,
            CatalogRelationship.method == "automatic",
            CatalogOccurrence.member_key == "",
            parent_asset.id.in_(visible_ids),
            child_asset.id.in_(visible_ids),
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Relationship review item not found")
    relation, _parent, _child = row
    if relation.decision != "suggested":
        raise HTTPException(status_code=409, detail="Review item has already been resolved")
    relation.decision = body.decision
    relation.reviewed_by = admin.id
    log_audit(
        db,
        "catalog_relationship_review",
        "catalog_relationship",
        relation.id,
        user=admin,
        details={"decision": body.decision, "evidence_revision": relation.evidence_revision},
        ip_address=get_client_ip(request),
    )
    return {"id": relation.id, "decision": relation.decision}


@router.get("/export")
def export_catalog(
    fmt: str = Query(default="json", pattern="^(json|csv)$"),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    assets = db.scalars(select(Asset).order_by(Asset.title)).all()
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "id", "title", "category", "subcategory", "publisher",
            "package_format", "ue_versions", "total_size_bytes",
            "availability_status", "relative_path", "primary_url",
        ])
        for a in assets:
            cat_name = a.category.name if a.category else ""
            primary_url = a.links[0].url if a.links else ""
            writer.writerow([
                a.id, a.title, cat_name, a.subcategory or "", a.publisher or "",
                a.package_format, ",".join(json.loads(a.ue_versions_json or "[]")),
                a.total_size_bytes, a.availability_status, a.relative_path, primary_url,
            ])
        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="depot-catalog.csv"'},
        )

    payload = [
        {
            "id": a.id,
            "library_id": a.library_id,
            "title": a.title,
            "original_name": a.original_name,
            "category": a.category.slug if a.category else None,
            "subcategory": a.subcategory,
            "publisher": a.publisher,
            "description": a.description,
            "package_format": a.package_format,
            "ue_versions": json.loads(a.ue_versions_json or "[]"),
            "total_size_bytes": a.total_size_bytes,
            "relative_path": a.relative_path,
            "availability_status": a.availability_status,
            "links": [l.url for l in a.links],
            "tags": [at.tag.name for at in a.asset_tags if at.tag],
        }
        for a in assets
    ]
    raw = json.dumps({"count": len(payload), "assets": payload}, indent=2)
    return StreamingResponse(
        iter([raw]),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="depot-catalog.json"'},
    )
