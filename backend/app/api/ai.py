"""M7 local AI host management, library policies, review queue, duplicates, and image search API."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_client_ip, require_admin, require_search, serialize_visible_assets
from app.core.security import log_audit
from app.database import get_db
from app.models.ai import (
    AiLibraryPolicy,
    AiObservation,
    AiSuggestion,
    CatalogVector,
    InferenceHost,
    InferenceJob,
)
from app.models.asset import Asset
from app.models.catalog import CatalogOccurrence
from app.models.library import Library
from app.models.user import User
from app.services.catalog_access import Operation, asset_access, visible_asset
from app.services.inference import (
    ReviewConflictError,
    build_payload_preview,
    compute_library_hashes,
    dispatch_host_jobs,
    enqueue_inference_for_library,
    find_exact_duplicates,
    get_library_ai_policy_record,
    probe_host_capabilities,
    reject_ai_observation,
    retry_inference_job,
    review_ai_suggestion,
    set_library_ai_policy,
)
from app.services.inference_adapters import (
    InferencePolicyError,
    InferenceUnavailableError,
    get_adapter,
    validate_inference_endpoint,
)
from app.services.retrieval import search_by_image

router = APIRouter(prefix="/api", tags=["local-ai"])
_MAX_QUERY_IMAGE_BYTES = 12 * 1024 * 1024


class SourceAnalysisPermission(BaseModel):
    allow: bool


@router.put("/ai/assets/{asset_id}/analysis-permission")
def set_source_analysis_permission(
    asset_id: str,
    body: SourceAnalysisPermission,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Record a per-source exception to the library's analysis policy."""
    if visible_asset(db, asset_id, admin.id, Operation.SEARCH) is None:
        raise HTTPException(status_code=404, detail="Asset not found")
    occurrence = db.scalar(select(CatalogOccurrence).where(
        CatalogOccurrence.container_asset_id == asset_id, CatalogOccurrence.member_key == "",
    ))
    if occurrence is None:
        raise HTTPException(status_code=404, detail="Source occurrence not found")
    if body.allow and occurrence.license_status == "restricted":
        raise HTTPException(status_code=409, detail="Source license does not permit analysis")
    if occurrence.allowed_operations_json is None:
        previous = [Operation.SEARCH, Operation.PREVIEW, Operation.ADMIN]
        if occurrence.license_status != "restricted":
            previous.append(Operation.DOWNLOAD)
    else:
        try:
            previous = json.loads(occurrence.allowed_operations_json)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail="Review the existing source rights first") from exc
        if not isinstance(previous, list) or any(not isinstance(op, str) for op in previous):
            raise HTTPException(status_code=409, detail="Review the existing source rights first")
    operations = set(previous) - {Operation.ANALYZE}
    if body.allow:
        operations.add(Operation.ANALYZE)
    if occurrence.allowed_operations_json is None or operations != set(previous):
        occurrence.allowed_operations_json = json.dumps(sorted(operations))
        occurrence.policy_revision = str(uuid4())
        db.commit()
        log_audit(db, "source_analysis_permission", "asset", asset_id, user=admin,
                  details={"allow": body.allow}, ip_address=get_client_ip(request))
    return {"allow": body.allow}


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize_host(host: InferenceHost) -> dict[str, Any]:
    return {
        "id": host.id,
        "name": host.name,
        "provider": host.provider,
        "endpoint_url": host.endpoint_url,
        "secret_configured": bool(host.secret_ref),
        "enabled": host.enabled,
        "paused": host.paused,
        "enabled_operations": json.loads(host.enabled_operations_json or "[]"),
        "models": json.loads(host.models_json or "{}"),
        "allowed_libraries": json.loads(host.allowed_libraries_json) if host.allowed_libraries_json is not None else None,
        "schedule_mode": host.schedule_mode,
        "window_timezone": host.window_timezone,
        "window_start_hour": host.window_start_hour,
        "window_end_hour": host.window_end_hour,
        "max_active_jobs": host.max_active_jobs,
        "per_op_limits": json.loads(host.per_op_limits_json or "{}"),
        "max_queue_depth": host.max_queue_depth,
        "max_input_bytes": host.max_input_bytes,
        "max_pixels": host.max_pixels,
        "batch_size": host.batch_size,
        "timeout_seconds": host.timeout_seconds,
        "max_retries": host.max_retries,
        "rate_limit_rpm": host.rate_limit_rpm,
        "last_probe": json.loads(host.last_probe_json) if host.last_probe_json else None,
        "last_probe_at": getattr(host, "last_probe_at", None),
        "capabilities": json.loads(getattr(host, "capabilities_json", "{}") or "{}"),
        "consecutive_failures": int(getattr(host, "consecutive_failures", 0) or 0),
        "last_error": host.last_error,
        "created_at": host.created_at,
        "updated_at": host.updated_at,
    }


class HostCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    provider: Literal["ollama", "lm_studio", "mock"]
    endpoint_url: str = Field(min_length=1, max_length=512)
    secret_ref: str | None = Field(default=None, max_length=128)
    enabled: bool = True
    paused: bool = False
    enabled_operations: list[str] = Field(default_factory=list)
    models: dict[str, str] = Field(default_factory=dict)
    allowed_libraries: list[str] | None = None
    schedule_mode: Literal["immediate", "scheduled", "manual"] = "immediate"
    window_timezone: str = "UTC"
    window_start_hour: int = Field(default=0, ge=0, le=23)
    window_end_hour: int = Field(default=24, ge=0, le=24)
    max_active_jobs: int = Field(default=1, ge=1, le=16)
    per_op_limits: dict[str, int] = Field(default_factory=dict)
    max_queue_depth: int = Field(default=256, ge=1, le=10000)
    max_input_bytes: int = Field(default=4194304, ge=4096, le=33554432)
    max_pixels: int = Field(default=2073600, ge=10000, le=16777216)
    batch_size: int = Field(default=1, ge=1, le=64)
    timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    max_retries: int = Field(default=2, ge=0, le=10)
    rate_limit_rpm: int = Field(default=60, ge=1, le=600)


class HostUpdateRequest(BaseModel):
    enabled: bool | None = None
    paused: bool | None = None
    endpoint_url: str | None = None
    enabled_operations: list[str] | None = None
    models: dict[str, str] | None = None
    allowed_libraries: list[str] | None = None
    schedule_mode: Literal["immediate", "scheduled", "manual"] | None = None
    window_timezone: str | None = None
    window_start_hour: int | None = Field(default=None, ge=0, le=23)
    window_end_hour: int | None = Field(default=None, ge=0, le=24)
    max_active_jobs: int | None = Field(default=None, ge=1, le=16)
    per_op_limits: dict[str, int] | None = None
    timeout_seconds: float | None = Field(default=None, gt=0, le=300)
    max_retries: int | None = Field(default=None, ge=0, le=10)


class LibraryAiPolicyRequest(BaseModel):
    allow_inference: bool | None = None
    allow_unreviewed_retrieval: bool | None = None
    processing_mode: Literal["off", "manual", "automatic"] | None = None
    input_scope: dict[str, bool] | None = None
    allow_query_embedding: bool | None = None


class EnqueueInferenceRequest(BaseModel):
    host_id: str | None = None
    operations: list[str] | None = None
    model_revision: str = "default"
    prompt_revision: str = "v1"
    trigger_mode: Literal["immediate", "scheduled", "manual"] | None = None


class ProbeEndpointRequest(BaseModel):
    provider: Literal["ollama", "lm_studio", "mock"]
    endpoint_url: str = Field(min_length=1, max_length=512)
    timeout_seconds: float = Field(default=10.0, gt=0, le=60)


class ReviewSuggestionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    override_value: Any | None = None


@router.post("/ai/probe")
def probe_endpoint(
    body: ProbeEndpointRequest,
    _admin: User = Depends(require_admin),
):
    try:
        endpoint = validate_inference_endpoint(body.endpoint_url)
    except InferencePolicyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        result = get_adapter(body.provider).probe(endpoint, timeout=body.timeout_seconds)
        if "models" not in result:
            result["models"] = []
        return result
    except InferencePolicyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except InferenceUnavailableError as exc:
        return {
            "reachable": False,
            "provider": body.provider,
            "models": [],
            "error": str(exc)[:240],
        }


@router.get("/ai/hosts")
def list_hosts(_admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    hosts = db.scalars(select(InferenceHost).order_by(InferenceHost.created_at.asc())).all()
    return {"items": [_serialize_host(h) for h in hosts]}


@router.post("/ai/hosts", status_code=201)
def create_host(
    body: HostCreateRequest, request: Request,
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    try:
        endpoint = validate_inference_endpoint(body.endpoint_url)
    except InferencePolicyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if db.scalar(select(InferenceHost.id).where(InferenceHost.name == body.name.strip())) is not None:
        raise HTTPException(status_code=409, detail="Inference host name already exists")
    now = _iso_now()
    host = InferenceHost(
        id=str(uuid4()),
        name=body.name.strip(),
        provider=body.provider,
        endpoint_url=endpoint,
        secret_ref=(body.secret_ref or "").strip() or None,
        enabled=body.enabled,
        paused=body.paused,
        enabled_operations_json=json.dumps(body.enabled_operations),
        models_json=json.dumps(body.models),
        allowed_libraries_json=json.dumps(body.allowed_libraries) if body.allowed_libraries is not None else None,
        schedule_mode=body.schedule_mode,
        window_timezone=body.window_timezone,
        window_start_hour=body.window_start_hour,
        window_end_hour=body.window_end_hour,
        max_active_jobs=body.max_active_jobs,
        per_op_limits_json=json.dumps(body.per_op_limits),
        max_queue_depth=body.max_queue_depth,
        max_input_bytes=body.max_input_bytes,
        max_pixels=body.max_pixels,
        batch_size=body.batch_size,
        timeout_seconds=body.timeout_seconds,
        max_retries=body.max_retries,
        rate_limit_rpm=body.rate_limit_rpm,
        created_at=now,
        updated_at=now,
    )
    db.add(host)
    db.commit()
    db.refresh(host)
    log_audit(db, "ai_host_create", "inference_host", host.id, user=admin,
              details={"name": host.name, "provider": host.provider}, ip_address=get_client_ip(request))
    return _serialize_host(host)


@router.patch("/ai/hosts/{host_id}")
def update_host(
    host_id: str, body: HostUpdateRequest,
    _admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    host = db.get(InferenceHost, host_id)
    if host is None:
        raise HTTPException(status_code=404, detail="Inference host not found")
    if body.endpoint_url is not None:
        try:
            host.endpoint_url = validate_inference_endpoint(body.endpoint_url)
        except InferencePolicyError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if body.enabled is not None:
        host.enabled = body.enabled
    if body.paused is not None:
        host.paused = body.paused
    if body.enabled_operations is not None:
        host.enabled_operations_json = json.dumps(body.enabled_operations)
    if body.models is not None:
        host.models_json = json.dumps(body.models)
    if body.allowed_libraries is not None:
        host.allowed_libraries_json = json.dumps(body.allowed_libraries)
    if body.schedule_mode is not None:
        host.schedule_mode = body.schedule_mode
    if body.window_timezone is not None:
        host.window_timezone = body.window_timezone
    if body.window_start_hour is not None:
        host.window_start_hour = body.window_start_hour
    if body.window_end_hour is not None:
        host.window_end_hour = body.window_end_hour
    if body.max_active_jobs is not None:
        host.max_active_jobs = body.max_active_jobs
    if body.per_op_limits is not None:
        host.per_op_limits_json = json.dumps(body.per_op_limits)
    if body.timeout_seconds is not None:
        host.timeout_seconds = body.timeout_seconds
    if body.max_retries is not None:
        host.max_retries = body.max_retries
    host.updated_at = _iso_now()
    db.commit()
    return _serialize_host(host)


@router.delete("/ai/hosts/{host_id}")
def delete_host(host_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    host = db.get(InferenceHost, host_id)
    if host is None:
        raise HTTPException(status_code=404, detail="Inference host not found")
    db.delete(host)
    db.commit()
    return {"status": "deleted"}


@router.post("/ai/hosts/{host_id}/probe")
def probe_host(
    host_id: str,
    verify_operations: bool = Query(default=True),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    try:
        return probe_host_capabilities(db, host_id, verify_operations=verify_operations)
    except ReviewConflictError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.post("/ai/hosts/{host_id}/pause")
def pause_host(host_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    host = db.get(InferenceHost, host_id)
    if host is None:
        raise HTTPException(status_code=404, detail="Inference host not found")
    host.paused = True
    host.updated_at = _iso_now()
    db.commit()
    return _serialize_host(host)


@router.post("/ai/hosts/{host_id}/resume")
def resume_host(host_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    host = db.get(InferenceHost, host_id)
    if host is None:
        raise HTTPException(status_code=404, detail="Inference host not found")
    host.paused = False
    host.consecutive_failures = 0
    host.updated_at = _iso_now()
    db.commit()
    return _serialize_host(host)


@router.post("/ai/hosts/{host_id}/dispatch")
def dispatch_host(
    host_id: str,
    manual: bool = Query(default=True),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    return dispatch_host_jobs(db, host_id, manual=manual)


@router.get("/ai/libraries/{library_id}/policy")
def get_library_ai_policy(
    library_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    if db.get(Library, library_id) is None:
        raise HTTPException(status_code=404, detail="Library not found")
    return get_library_ai_policy_record(db, library_id)


@router.patch("/ai/libraries/{library_id}/policy")
def update_library_ai_policy(
    library_id: str, body: LibraryAiPolicyRequest,
    _admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    if db.get(Library, library_id) is None:
        raise HTTPException(status_code=404, detail="Library not found")
    try:
        return set_library_ai_policy(
            db,
            library_id,
            allow_inference=body.allow_inference,
            allow_unreviewed_retrieval=body.allow_unreviewed_retrieval,
            processing_mode=body.processing_mode,
            input_scope=body.input_scope,
            allow_query_embedding=body.allow_query_embedding,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/ai/libraries/{library_id}/payload-preview")
def preview_library_ai_payload(
    library_id: str,
    asset_id: str | None = Query(default=None),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if db.get(Library, library_id) is None:
        raise HTTPException(status_code=404, detail="Library not found")
    return build_payload_preview(db, library_id, asset_id=asset_id)


@router.get("/ai/jobs")
def list_inference_jobs(
    status: str | None = Query(default=None),
    host_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    stmt = (
        select(InferenceJob, Asset.title, InferenceHost.name)
        .join(Asset, Asset.id == InferenceJob.asset_id)
        .join(InferenceHost, InferenceHost.id == InferenceJob.host_id)
    )
    if status:
        stmt = stmt.where(InferenceJob.status == status)
    if host_id:
        stmt = stmt.where(InferenceJob.host_id == host_id)
    rows = db.execute(stmt.order_by(InferenceJob.updated_at.desc()).limit(limit)).all()
    return {
        "items": [
            {
                "id": j.id,
                "host_id": j.host_id,
                "host_name": hname,
                "asset_id": j.asset_id,
                "asset_title": title,
                "operation": j.operation,
                "model": j.model,
                "status": j.status,
                "attempts": j.attempts,
                "max_retries": j.max_retries,
                "next_retry_at": j.next_retry_at,
                "policy_revision": j.policy_revision,
                "last_error": j.last_error,
                "created_at": j.created_at,
                "updated_at": j.updated_at,
            }
            for j, title, hname in rows
        ]
    }


@router.post("/ai/jobs/{job_id}/retry")
def retry_inference_job_endpoint(
    job_id: str,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    try:
        return retry_inference_job(db, job_id)
    except ReviewConflictError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.get("/ai/coverage")
def get_ai_coverage(_admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    libraries = db.scalars(select(Library).order_by(Library.name.asc())).all()
    items = []
    for lib in libraries:
        pol = get_library_ai_policy_record(db, lib.id)
        total_assets = db.scalar(
            select(func.count(Asset.id)).where(Asset.library_id == lib.id, Asset.availability_status == "available")
        ) or 0
        text_vecs = db.scalar(
            select(func.count(func.distinct(CatalogVector.asset_id)))
            .join(Asset, Asset.id == CatalogVector.asset_id)
            .where(Asset.library_id == lib.id, CatalogVector.modality == "text", CatalogVector.is_active.is_(True))
        ) or 0
        image_vecs = db.scalar(
            select(func.count(func.distinct(CatalogVector.asset_id)))
            .join(Asset, Asset.id == CatalogVector.asset_id)
            .where(Asset.library_id == lib.id, CatalogVector.modality == "image", CatalogVector.is_active.is_(True))
        ) or 0
        active_obs = db.scalar(
            select(func.count(func.distinct(AiObservation.asset_id)))
            .join(Asset, Asset.id == AiObservation.asset_id)
            .where(Asset.library_id == lib.id, AiObservation.status == "active")
        ) or 0
        pending_sugs = db.scalar(
            select(func.count(AiSuggestion.id))
            .join(Asset, Asset.id == AiSuggestion.asset_id)
            .where(Asset.library_id == lib.id, AiSuggestion.decision == "pending")
        ) or 0
        queued_jobs = db.scalar(
            select(func.count(InferenceJob.id))
            .join(Asset, Asset.id == InferenceJob.asset_id)
            .where(Asset.library_id == lib.id, InferenceJob.status.in_(("queued", "running")))
        ) or 0
        failed_jobs = db.scalar(
            select(func.count(InferenceJob.id))
            .join(Asset, Asset.id == InferenceJob.asset_id)
            .where(Asset.library_id == lib.id, InferenceJob.status == "failed")
        ) or 0
        items.append({
            "library_id": lib.id,
            "library_name": lib.name,
            "processing_mode": pol["processing_mode"],
            "allow_inference": pol["allow_inference"],
            "allow_unreviewed_retrieval": pol["allow_unreviewed_retrieval"],
            "allow_query_embedding": pol["allow_query_embedding"],
            "policy_revision": pol["policy_revision"],
            "input_scope": pol["input_scope"],
            "total_assets": total_assets,
            "text_vector_assets": text_vecs,
            "image_vector_assets": image_vecs,
            "observed_assets": active_obs,
            "pending_suggestions": pending_sugs,
            "queued_jobs": queued_jobs,
            "failed_jobs": failed_jobs,
        })
    return {"items": items}


@router.post("/ai/libraries/{library_id}/enqueue")
def enqueue_library_inference(
    library_id: str, body: EnqueueInferenceRequest = EnqueueInferenceRequest(),
    _admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    if db.get(Library, library_id) is None:
        raise HTTPException(status_code=404, detail="Library not found")
    return enqueue_inference_for_library(
        db, library_id,
        host_id=body.host_id, operations=body.operations,
        model_revision=body.model_revision, prompt_revision=body.prompt_revision,
        trigger_mode=body.trigger_mode,
    )


@router.post("/ai/libraries/{library_id}/hash")
def hash_library(library_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if db.get(Library, library_id) is None:
        raise HTTPException(status_code=404, detail="Library not found")
    return compute_library_hashes(db, library_id)


@router.get("/ai/suggestions")
def list_ai_suggestions(
    decision: str = Query(default="pending"),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    visible_ids = select(Asset.id).where(asset_access(_admin.id)).correlate(None)
    rows = db.execute(
        select(AiSuggestion, Asset.title, Asset.original_name)
        .join(Asset, Asset.id == AiSuggestion.asset_id)
        .where(AiSuggestion.decision == decision, Asset.id.in_(visible_ids))
        .order_by(AiSuggestion.created_at.desc(), AiSuggestion.id.asc())
        .limit(200)
    ).all()
    return {
        "items": [
            {
                "id": sug.id,
                "asset_id": sug.asset_id,
                "asset_title": title,
                "original_name": orig,
                "observation_id": sug.observation_id,
                "field_name": sug.field_name,
                "proposed_value": json.loads(sug.proposed_value_json),
                "evidence": sug.evidence,
                "confidence": sug.confidence,
                "host_id": sug.host_id,
                "model": sug.model,
                "source_revision": sug.source_revision,
                "decision": sug.decision,
                "created_at": sug.created_at,
            }
            for sug, title, orig in rows
        ]
    }


@router.post("/ai/suggestions/{suggestion_id}/review")
def review_suggestion_endpoint(
    suggestion_id: str, body: ReviewSuggestionRequest, request: Request,
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    try:
        res = review_ai_suggestion(
            db, suggestion_id, admin.id, body.decision, override_value=body.override_value,
        )
    except ReviewConflictError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    log_audit(db, "ai_suggestion_review", "ai_suggestion", suggestion_id, user=admin,
              details={"decision": body.decision, "field_name": res["field_name"]}, ip_address=get_client_ip(request))
    return res


@router.post("/ai/observations/{observation_id}/reject")
def reject_observation_endpoint(
    observation_id: str, admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    try:
        return reject_ai_observation(db, observation_id, admin.id)
    except ReviewConflictError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.get("/ai/status")
def get_ai_status(_admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    hosts = db.scalars(select(InferenceHost)).all()
    job_counts = dict(db.execute(
        select(InferenceJob.status, func.count(InferenceJob.id)).group_by(InferenceJob.status)
    ).all())
    vec_counts = dict(db.execute(
        select(CatalogVector.modality, func.count(CatalogVector.id))
        .where(CatalogVector.is_active.is_(True))
        .group_by(CatalogVector.modality)
    ).all())
    obs_counts = dict(db.execute(
        select(AiObservation.status, func.count(AiObservation.id)).group_by(AiObservation.status)
    ).all())
    return {
        "host_count": len(hosts),
        "enabled_hosts": sum(1 for h in hosts if h.enabled and not h.paused),
        "jobs": job_counts,
        "active_vectors": vec_counts,
        "observations": obs_counts,
        "pending_suggestions": db.scalar(select(func.count(AiSuggestion.id)).where(AiSuggestion.decision == "pending")) or 0,
    }


@router.get("/ai/duplicates")
def list_exact_duplicates(
    library_id: str | None = Query(default=None),
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    groups = find_exact_duplicates(db, user.id, library_id=library_id)
    return {"groups": groups, "total_groups": len(groups)}


@router.post("/search/image")
def search_image_endpoint(
    request: Request,
    file: UploadFile = File(...),
    library_id: str | None = Form(default=None),
    library_set_id: str | None = Form(default=None),
    limit: int = Form(default=24),
    include_assets: bool = Form(default=False),
    user: User = Depends(require_search),
    db: Session = Depends(get_db),
):
    raw = file.file.read(_MAX_QUERY_IMAGE_BYTES + 1)
    if not raw:
        raise HTTPException(status_code=422, detail="Empty query image")
    if len(raw) > _MAX_QUERY_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Choose an image up to 12 MB.")

    result = search_by_image(db, raw, user.id, library_id=library_id, library_set_id=library_set_id, limit=limit)
    if include_assets and result["items"]:
        ids = [item["id"] for item in result["items"]]
        assets = list(db.scalars(select(Asset).where(Asset.id.in_(ids), asset_access(user.id, Operation.SEARCH))))
        summaries = {asset["id"]: asset for asset in serialize_visible_assets(db, assets, user, request)}
        result["items"] = [
            {**item, "asset": summaries[item["id"]]} for item in result["items"] if item["id"] in summaries
        ]
    return result
