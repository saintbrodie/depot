"""Bounded format work that runs after Automatic has published inventory."""

import json

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.path_guard import PathSecurityError
from app.models.asset import Asset
from app.models.catalog import CatalogOccurrence
from app.models.job import BackgroundJob
from app.models.library import Library
from app.services.catalog import sync_physical_item
from app.services.catalog_access import Operation, discovery_path_access, occurrence_access
from app.services.folder_delivery import BundleError, regular_file_revision
from app.services.handlers import library_reader
from app.services.media_inspectors import GIF_RENDERER_REVISION
from app.services.schema import CatalogSchemaError
from app.services.search import bump_catalog_generation, sync_asset_fts
from app.services.workflow_formats import MAX_WORKFLOW_BYTES, WORKFLOW_REVISION, inspect_workflow


WORKFLOW_JOB = "inspect_workflow"


def queue_format_inspection(db: Session, asset: Asset, metadata: dict) -> None:
    workflow = metadata.get("workflow", {})
    provenance = metadata.get("media", {}).get("provenance", {})
    if workflow.get("status") == "pending":
        job_type = WORKFLOW_JOB
    elif asset.package_format == "gif" and (
        provenance.get("asset_revision") != asset.content_fingerprint
        or provenance.get("tool_version") != GIF_RENDERER_REVISION
        or provenance.get("decoder_enabled") != get_settings().optional_decoders_enabled
    ):
        if not db.scalar(select(CatalogOccurrence.id).where(
            CatalogOccurrence.container_asset_id == asset.id, CatalogOccurrence.member_key == "",
            occurrence_access(CatalogOccurrence, Operation.PREVIEW),
        ).limit(1)):
            return
        job_type = "generate_derivatives"
    else:
        return
    payload = json.dumps({"source_revision": asset.content_fingerprint})
    if not db.scalar(select(BackgroundJob.id).where(
        BackgroundJob.asset_id == asset.id, BackgroundJob.job_type == job_type,
        BackgroundJob.payload_json == payload, BackgroundJob.status.in_(("queued", "running")),
    ).limit(1)):
        db.add(BackgroundJob(job_type=job_type, library_id=asset.library_id, asset_id=asset.id, payload_json=payload))


def inspect_catalog_workflow(db: Session, asset_id: str, revision: str, *, cancelled) -> dict:
    conditions = (
        Asset.id == asset_id, Asset.package_format == "json", Asset.availability_status == "available",
        Asset.content_fingerprint == revision, discovery_path_access(),
    )
    asset = db.scalar(select(Asset).where(*conditions))
    if asset is None:
        return {"status": "stale"}
    library = db.get(Library, asset.library_id)
    if library is None or cancelled():
        return {"status": "cancelled" if library else "stale"}
    try:
        source = library_reader(library.id, library.root_path, policy=library.discovery_config_json).resolve_path(asset.relative_path)
        before = regular_file_revision(source)
        with source.open("rb") as stream:
            sample = stream.read(MAX_WORKFLOW_BYTES + 1)
        evidence = inspect_workflow(sample, complete=len(sample) == before[2])
        if regular_file_revision(source) != before:
            return {"status": "stale"}
    except (BundleError, CatalogSchemaError, OSError, PathSecurityError):
        return {"status": "unavailable"}
    if cancelled():
        return {"status": "cancelled"}

    recognized = evidence["status"] == "recognized"
    kind, applications = ("workflow", ("comfyui",)) if recognized else ("data", ())
    fields = ["$.workflow", func.json(json.dumps(evidence))]
    if recognized:
        fields.extend((
            "$.creative.kind", kind, "$.creative.applications", func.json(json.dumps(applications)),
            "$.creative.confidence", "high", "$.creative.container", "json", "$.discovery_reason", "workflow_structure",
        ))
    changed = db.scalar(update(Asset).where(*conditions)
                        .values(technical_metadata_json=func.json_set(Asset.technical_metadata_json, *fields))
                        .returning(Asset.id))
    if changed is None:
        return {"status": "stale"}
    db.refresh(asset)
    sync_physical_item(db, library, asset, kind=kind, handler_id="automatic", handler_revision=WORKFLOW_REVISION,
                       applications=applications, capabilities={
                           "cataloging": "available", "metadata": "available" if recognized else "unsupported",
                           "preview": "unsupported", "native_export": "unsupported",
                       })
    sync_asset_fts(db, asset_id)
    if cancelled():
        db.rollback()
        return {"status": "cancelled"}
    bump_catalog_generation(db)
    db.commit()
    return {"status": "completed", "inspection": evidence["status"]}
