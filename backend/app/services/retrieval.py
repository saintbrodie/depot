"""Compatible vector retrieval, Reciprocal Rank Fusion, image search, and opt-in observation matching."""

from __future__ import annotations

import base64
import io
import json
import math
import re
from typing import Any

from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.ai import AiLibraryPolicy, AiObservation, CatalogVector, InferenceHost
from app.models.asset import Asset
from app.services.library_sets import member_scope
from app.services.catalog_access import Operation, asset_access, library_access, source_analysis_access, visible_asset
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
    host_id: str | None = None,
    eligible_ids: set[str],
    limit: int = 200,
) -> list[tuple[str, float]]:
    """Rank ONLY compatible active vectors belonging to authorized assets whose libraries currently permit AI."""
    if not query_vector or not eligible_ids:
        return []
    dims = len(query_vector)
    statement = (
        select(CatalogVector, Asset, AiLibraryPolicy)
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
            AiLibraryPolicy.processing_mode.in_(("manual", "automatic")),
            Asset.availability_status == "available",
        )
    )
    if host_id is not None:
        statement = statement.where(CatalogVector.host_id == host_id)
    rows = db.execute(statement).all()
    best: dict[str, float] = {}
    current_revisions: dict[tuple[str, str, str | None], str | None] = {}
    for vector, asset, policy in rows:
        key = (asset.id, vector.preprocessing_revision, vector.host_id if modality == "image" else None)
        if key not in current_revisions:
            current_revisions[key] = _current_vector_revision(db, vector, asset, policy)
        if current_revisions[key] != vector.input_revision:
            continue
        try:
            vec = json.loads(vector.vector_json)
        except ValueError:
            continue
        score = cosine_similarity(query_vector, vec)
        if score is None:
            continue
        if asset.id not in best or score > best[asset.id]:
            best[asset.id] = score
    ranked = sorted(best.items(), key=lambda pair: (-pair[1], pair[0]))
    return ranked[:limit]


def _current_vector_revision(
    db: Session, vector: CatalogVector, asset: Asset, policy: AiLibraryPolicy,
) -> str | None:
    from app.services.inference import (
        PREPROCESSING_REVISION, build_safe_image_input, build_safe_text_input, get_library_ai_policy_record,
    )

    if vector.preprocessing_revision != PREPROCESSING_REVISION:
        return None
    scope = get_library_ai_policy_record(db, policy.library_id)["input_scope"]
    if vector.modality == "text":
        return build_safe_text_input(db, asset, input_scope=scope)[1]
    host = db.get(InferenceHost, vector.host_id) if vector.host_id else None
    prepared = build_safe_image_input(db, asset, host, input_scope=scope) if host is not None else None
    return prepared[1] if prepared is not None else None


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

    selected = db.execute(
        select(CatalogVector, AiLibraryPolicy)
        .join(Asset, Asset.id == CatalogVector.asset_id)
        .join(AiLibraryPolicy, AiLibraryPolicy.library_id == Asset.library_id)
        .where(
            CatalogVector.asset_id == source_asset_id,
            CatalogVector.modality == modality,
            CatalogVector.is_active.is_(True),
            source_analysis_access(),
            AiLibraryPolicy.allow_inference.is_(True),
            AiLibraryPolicy.processing_mode.in_(("manual", "automatic")),
            Asset.availability_status == "available",
        )
        .order_by(CatalogVector.created_at.desc())
        .limit(1)
    ).first()
    if selected is None:
        return {"items": [], "modality": modality, "unavailable_reason": "source_vector_unavailable"}
    chosen, policy = selected
    host = db.get(InferenceHost, chosen.host_id) if chosen.host_id else None
    operation = f"{modality}_embed"
    if (host is None or not host.enabled or host.paused
            or operation not in json.loads(host.enabled_operations_json or "[]")
            or json.loads(host.models_json or "{}").get(operation) != chosen.model):
        return {"items": [], "modality": modality, "unavailable_reason": "source_vector_unavailable"}
    host_libraries = None if host.allowed_libraries_json is None else json.loads(host.allowed_libraries_json)
    if host_libraries is not None and source.library_id not in host_libraries:
        return {"items": [], "modality": modality, "unavailable_reason": "source_vector_unavailable"}
    if _current_vector_revision(db, chosen, source, policy) != chosen.input_revision:
        return {"items": [], "modality": modality, "unavailable_reason": "source_vector_unavailable"}

    try:
        query_vec = json.loads(chosen.vector_json)
    except ValueError:
        return {"items": [], "modality": modality, "unavailable_reason": "invalid_source_vector"}

    eligible = select(Asset.id).where(Asset.id != source_asset_id, asset_access(viewer_id, Operation.SEARCH))
    if host_libraries is not None:
        eligible = eligible.where(Asset.library_id.in_(host_libraries))
    eligible_ids = set(db.scalars(eligible).all())
    ranked = search_compatible_vectors(
        db, query_vec,
        modality=chosen.modality, provider=chosen.provider,
        model=chosen.model, model_revision=chosen.model_revision, host_id=host.id,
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
    library_set_id: str | None = None,
    limit: int = 24,
) -> dict[str, Any]:
    """Strip metadata, embed query image on an active image_embed host, and rank authorized matches."""
    search_libraries = select(AiLibraryPolicy.library_id).where(
        AiLibraryPolicy.allow_inference.is_(True),
        AiLibraryPolicy.processing_mode.in_(("manual", "automatic")),
        library_access(AiLibraryPolicy.library_id, viewer_id),
    )
    members = member_scope(db, library_set_id, viewer_id, library_id)
    if members is not None:
        search_libraries = search_libraries.where(AiLibraryPolicy.library_id.in_(members))
    if library_id:
        search_libraries = search_libraries.where(AiLibraryPolicy.library_id == library_id)
    host_libraries = set(db.scalars(search_libraries))
    if not host_libraries:
        reason = "inference_disabled_for_library" if library_id else "inference_disabled_for_scope"
        return {"items": [], "unavailable_reason": reason}

    found = find_active_host_for_op(db, "image_embed", library_ids=host_libraries)
    if found is None:
        return {"items": [], "unavailable_reason": "image_embedding_provider_unavailable"}
    host, model = found

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            if img.width * img.height > get_settings().max_image_pixels:
                return {"items": [], "unavailable_reason": "invalid_query_image"}
            img.thumbnail((640, 640), Image.Resampling.LANCZOS)
            work = ImageOps.exif_transpose(img).convert("RGB")
            work.info.clear()
            buf = io.BytesIO()
            work.save(buf, format="WEBP", quality=80, method=2)
            clean_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return {"items": [], "unavailable_reason": "invalid_query_image"}

    adapter = get_adapter(host.provider)
    try:
        query_vec = adapter.embed_image(
            host.endpoint_url, model, clean_b64,
            timeout=float(host.timeout_seconds), secret_ref=host.secret_ref,
        )
    except (InferencePolicyError, InferenceUnavailableError) as exc:
        return {"items": [], "unavailable_reason": str(exc)[:200]}

    stmt = select(Asset.id).where(asset_access(viewer_id, Operation.SEARCH), Asset.library_id.in_(search_libraries))
    eligible_ids = set(db.scalars(stmt).all())
    ranked = search_compatible_vectors(
        db, query_vec,
        modality="image", provider=host.provider, model=model, model_revision="default", host_id=host.id,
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
