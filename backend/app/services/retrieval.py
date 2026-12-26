"""Compatible vector retrieval, Reciprocal Rank Fusion, image search, and opt-in observation matching."""

from __future__ import annotations

import base64
import io
import json
import math
import re
from typing import Any

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ai import AiLibraryPolicy, AiObservation, CatalogVector, InferenceHost
from app.models.asset import Asset
from app.services.catalog_access import Operation, asset_access, source_analysis_access, visible_asset
from app.services.inference_adapters import (
    InferencePolicyError,
    InferenceUnavailableError,
    get_adapter,
    validate_inference_endpoint,
)


def reciprocal_rank_fusion(
    ranked_lists: list[list[str]], *, k: int = 60,
) -> list[tuple[str, float]]:
    """Fuse multiple 1-based ranked ID lists with RRF score sum(1 / (k + rank))."""
    if k <= 0:
        raise ValueError("RRF constant k must be positive")
    scores: dict[str, float] = {}
    for ranked in ranked_lists:
        seen: set[str] = set()
        rank = 0
        for item_id in ranked:
            if item_id in seen:
                continue
            seen.add(item_id)
            rank += 1
            scores[item_id] = scores.get(item_id, 0.0) + (1.0 / (k + rank))
    return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))


def cosine_similarity(a: list[float], b: list[float]) -> float | None:
    """Compute cosine similarity only when vectors share identical non-zero dimensions."""
    if not a or len(a) != len(b):
        return None
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return None
    return dot / (na * nb)


def find_active_host_for_op(
    db: Session,
    operation: str,
    *,
    library_ids: set[str] | None = None,
) -> tuple[InferenceHost, str] | None:
    hosts = db.scalars(
        select(InferenceHost)
        .where(InferenceHost.enabled.is_(True), InferenceHost.paused.is_(False))
        .order_by(InferenceHost.created_at.asc(), InferenceHost.id.asc())
    ).all()
    for host in hosts:
        try:
            ops = json.loads(host.enabled_operations_json or "[]")
            models = json.loads(host.models_json or "{}")
            model = str(models.get(operation) or "").strip()
            if operation in ops and model:
                validate_inference_endpoint(host.endpoint_url)
                if library_ids is not None and host.allowed_libraries_json is not None:
                    allowed = json.loads(host.allowed_libraries_json)
                    if not isinstance(allowed, list) or not library_ids.issubset(set(allowed)):
                        continue
                return host, model
        except (ValueError, InferencePolicyError):
            continue
    return None


def search_compatible_vectors(
    db: Session,
    query_vector: list[float],
    *,
    modality: str,
    provider: str,
    model: str,
    model_revision: str = "default",
    eligible_ids: set[str],
    limit: int = 200,
) -> list[tuple[str, float]]:
    """Rank ONLY compatible active vectors belonging to authorized assets whose libraries currently permit AI."""
    if not query_vector or not eligible_ids:
        return []
    dims = len(query_vector)
    rows = db.execute(
        select(CatalogVector.asset_id, CatalogVector.vector_json)
        .join(Asset, Asset.id == CatalogVector.asset_id)
        .join(AiLibraryPolicy, AiLibraryPolicy.library_id == Asset.library_id)
        .where(
            CatalogVector.modality == modality,
            CatalogVector.provider == provider,
            CatalogVector.model == model,
            CatalogVector.model_revision == model_revision,
            CatalogVector.dimensions == dims,
            CatalogVector.is_active.is_(True),
            source_analysis_access(),
            CatalogVector.asset_id.in_(eligible_ids),
            AiLibraryPolicy.allow_inference.is_(True),
        )
    ).all()
    best: dict[str, float] = {}
    for asset_id, vec_json in rows:
        try:
            vec = json.loads(vec_json)
        except ValueError:
            continue
        score = cosine_similarity(query_vector, vec)
        if score is None:
            continue
        if asset_id not in best or score > best[asset_id]:
            best[asset_id] = score
    ranked = sorted(best.items(), key=lambda pair: (-pair[1], pair[0]))
    return ranked[:limit]


def search_unreviewed_observations(
    db: Session,
    q: str,
    eligible_ids: set[str],
) -> dict[str, dict[str, Any]]:
    """Match active observations ONLY for libraries that explicitly enabled unreviewed retrieval."""
    if not q or not q.strip() or not eligible_ids:
        return {}
    tokens = [t.casefold() for t in re.findall(r"[\w-]+", q, flags=re.UNICODE)[:12] if len(t) >= 2]
    if not tokens:
        return {}
    rows = db.execute(
        select(AiObservation, Asset.content_fingerprint)
        .join(Asset, Asset.id == AiObservation.asset_id)
        .join(AiLibraryPolicy, AiLibraryPolicy.library_id == Asset.library_id)
        .where(
            AiObservation.status == "active",
            source_analysis_access(),
            AiObservation.asset_id.in_(eligible_ids),
            AiLibraryPolicy.allow_inference.is_(True),
            AiLibraryPolicy.allow_unreviewed_retrieval.is_(True),
            AiObservation.source_revision == Asset.content_fingerprint,
        )
        .order_by(AiObservation.created_at.desc())
    ).all()
    hits: dict[str, dict[str, Any]] = {}
    for obs, _ in rows:
        if obs.asset_id in hits:
            continue
        haystack = f"{obs.short_description} {obs.structured_json}".casefold()
        if all(tok in haystack for tok in tokens):
            hits[obs.asset_id] = {
                "source": "unreviewed_local_observation",
                "observation_id": obs.id,
                "modality": obs.modality,
                "model": obs.model,
                "host_id": obs.host_id,
                "confidence": obs.confidence,
                "short_description": obs.short_description,
            }
    return hits


def find_similar_assets(
    db: Session,
    source_asset_id: str,
    viewer_id: str,
    *,
    modality: str = "image",
    limit: int = 12,
) -> dict[str, Any]:
    """Find authorized similar assets using compatible active vector spaces only."""
    source = visible_asset(db, source_asset_id, viewer_id, Operation.SEARCH)
    if source is None:
        return {"items": [], "unavailable_reason": "asset_not_found"}

    chosen = db.scalar(
        select(CatalogVector)
        .where(
            CatalogVector.asset_id == source_asset_id,
            CatalogVector.modality == modality,
            CatalogVector.is_active.is_(True),
        )
        .order_by(CatalogVector.created_at.desc())
        .limit(1)
    )
    if chosen is None:
        return {"items": [], "modality": modality, "unavailable_reason": "source_vector_unavailable"}

    try:
        query_vec = json.loads(chosen.vector_json)
    except ValueError:
        return {"items": [], "modality": modality, "unavailable_reason": "invalid_source_vector"}

    eligible_ids = set(db.scalars(
        select(Asset.id).where(Asset.id != source_asset_id, asset_access(viewer_id, Operation.SEARCH))
    ).all())
    ranked = search_compatible_vectors(
        db, query_vec,
        modality=chosen.modality, provider=chosen.provider,
        model=chosen.model, model_revision=chosen.model_revision,
        eligible_ids=eligible_ids, limit=max(1, min(60, limit)),
    )
    assets_map = {
        a.id: a for a in db.scalars(select(Asset).where(Asset.id.in_([aid for aid, _ in ranked]))).all()
    } if ranked else {}
    return {
        "source_asset_id": source_asset_id,
        "modality": chosen.modality,
        "provider": chosen.provider,
        "model": chosen.model,
        "model_revision": chosen.model_revision,
        "unavailable_reason": None,
        "items": [
            {
                "id": aid,
                "score": round(score, 6),
                "title": assets_map[aid].title,
                "original_name": assets_map[aid].original_name,
                "library_id": assets_map[aid].library_id,
                "package_format": assets_map[aid].package_format,
            }
            for aid, score in ranked if aid in assets_map
        ],
    }


def search_by_image(
    db: Session,
    image_bytes: bytes,
    viewer_id: str,
    *,
    library_id: str | None = None,
    limit: int = 24,
) -> dict[str, Any]:
    """Strip metadata, embed query image on an active image_embed host, and rank authorized matches."""
    if library_id:
        row = db.get(AiLibraryPolicy, library_id)
        if row is None or not row.allow_inference:
            return {"items": [], "unavailable_reason": "inference_disabled_for_library"}
    else:
        has_any = db.scalar(
            select(AiLibraryPolicy.library_id).where(AiLibraryPolicy.allow_inference.is_(True)).limit(1)
        )
        if has_any is None:
            return {"items": [], "unavailable_reason": "inference_disabled_for_scope"}
    found = find_active_host_for_op(db, "image_embed")
    if found is None:
        return {"items": [], "unavailable_reason": "image_embedding_provider_unavailable"}
    host, model = found

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            work = img.convert("RGB")
            work.thumbnail((640, 640), Image.Resampling.LANCZOS)
            work.info.clear()
            buf = io.BytesIO()
            work.save(buf, format="WEBP", quality=80, method=2)
            clean_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    except OSError:
        return {"items": [], "unavailable_reason": "invalid_query_image"}

    adapter = get_adapter(host.provider)
    try:
        query_vec = adapter.embed_image(
            host.endpoint_url, model, clean_b64,
            timeout=float(host.timeout_seconds), secret_ref=host.secret_ref,
        )
    except (InferencePolicyError, InferenceUnavailableError) as exc:
        return {"items": [], "unavailable_reason": str(exc)[:200]}

    stmt = select(Asset.id).where(asset_access(viewer_id, Operation.SEARCH))
    if library_id:
        stmt = stmt.where(Asset.library_id == library_id)
    eligible_ids = set(db.scalars(stmt).all())
    ranked = search_compatible_vectors(
        db, query_vec,
        modality="image", provider=host.provider, model=model, model_revision="default",
        eligible_ids=eligible_ids, limit=max(1, min(60, limit)),
    )
    assets_map = {
        a.id: a for a in db.scalars(select(Asset).where(Asset.id.in_([aid for aid, _ in ranked]))).all()
    } if ranked else {}
    return {
        "provider": host.provider,
        "model": model,
        "unavailable_reason": None,
        "items": [
            {
                "id": aid,
                "score": round(score, 6),
                "title": assets_map[aid].title,
                "original_name": assets_map[aid].original_name,
                "library_id": assets_map[aid].library_id,
                "package_format": assets_map[aid].package_format,
            }
            for aid, score in ranked if aid in assets_map
        ],
    }
