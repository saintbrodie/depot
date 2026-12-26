"""Compact, authorized, budget-bounded agent retrieval context (M8.6)."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import time
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.path_guard import normalize_relative_path
from app.models.asset import Asset
from app.models.catalog import (
    CatalogApplication, CatalogItem, CatalogLibraryGrant, CatalogLibraryPolicy, CatalogOccurrence, CatalogRelationship,
)
from app.models.user import User
from app.services.catalog import build_product_detail
from app.services.catalog_access import (
    Operation,
    asset_access,
    check_download_eligibility,
    preview_allowed,
    relationship_access,
    visible_asset,
)
from app.services.folder_context import summarize_asset_folders
from app.services.search import search_assets

CONTEXT_SCHEMA_VERSION = "1"
DEFAULT_LIMIT = 8
MAX_LIMIT = 24
DEFAULT_MAX_BYTES = 12000
MIN_MAX_BYTES = 512
MAX_MAX_BYTES = 32768

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_WS_RE = re.compile(r"\s+")


def encode_cursor(offset: int, *, gen: int | None = None, sig: str | None = None) -> str:
    body: dict[str, Any] = {"v": CONTEXT_SCHEMA_VERSION, "offset": max(0, int(offset))}
    if gen is not None:
        body["g"] = int(gen)
    if sig is not None:
        body["s"] = str(sig)
    payload = json.dumps(body, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(
    cursor: str | None,
    *,
    expected_gen: int | None = None,
    expected_sig: str | None = None,
) -> int:
    if cursor is None or not str(cursor).strip():
        return 0
    raw = str(cursor).strip()
    if len(raw) > 256:
        raise ValueError("Invalid cursor")
    try:
        padding = "=" * (-len(raw) % 4)
        data = json.loads(base64.urlsafe_b64decode((raw + padding).encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise ValueError("Invalid cursor") from exc
    if not isinstance(data, dict):
        raise ValueError("Invalid cursor")
    if data.get("v") != CONTEXT_SCHEMA_VERSION:
        raise ValueError("restart_required: cursor was not issued for this context format")
    offset = data.get("offset")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError("Invalid cursor")
    if expected_sig is not None and ("s" not in data or "g" not in data):
        raise ValueError("restart_required: cursor is missing its permission and generation binding")
    if "g" in data and expected_gen is not None and int(data["g"]) != int(expected_gen):
        raise ValueError("restart_required: catalog generation changed since cursor was issued")
    if "s" in data and expected_sig is not None and str(data["s"]) != str(expected_sig):
        raise ValueError("restart_required: query or filter parameters changed since cursor was issued")
    return offset


def _cursor_sig(
    *,
    viewer_id: str,
    q: str | None,
    library_id: str | None,
    category: str | None,
    kind: str | None,
    application: str | None,
    package_format: str | None,
    folder: str | None,
    tags: list[str] | None,
    availability: str | None,
    mode: str,
    include_unreviewed: bool,
    result_mode: str,
    rights: str,
) -> str:
    raw = json.dumps(
        [
            viewer_id, q or "", library_id or "", category or "", kind or "",
            application or "", package_format or "", folder or "",
            sorted(tags or []), availability or "", mode, include_unreviewed, result_mode, rights,
        ],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _context_rights_revision(
    db: Session, user_id: str, library_id: str | None, operations: frozenset[str],
) -> str:
    digest = hashlib.sha256(json.dumps(sorted(operations)).encode("utf-8"))
    grants = select(CatalogLibraryGrant.library_id, CatalogLibraryGrant.operation).where(
        CatalogLibraryGrant.user_id == user_id,
    ).order_by(CatalogLibraryGrant.library_id, CatalogLibraryGrant.operation)
    policies = select(CatalogLibraryPolicy.library_id, CatalogLibraryPolicy.revision).order_by(CatalogLibraryPolicy.library_id)
    overrides = select(
        CatalogOccurrence.id, CatalogOccurrence.allowed_operations_json,
        CatalogOccurrence.license_status, CatalogOccurrence.policy_revision,
    ).join(Asset, Asset.id == CatalogOccurrence.container_asset_id).where(
        or_(CatalogOccurrence.allowed_operations_json.is_not(None), CatalogOccurrence.license_status == "restricted"),
    ).order_by(CatalogOccurrence.id)
    if library_id:
        grants = grants.where(CatalogLibraryGrant.library_id == library_id)
        policies = policies.where(CatalogLibraryPolicy.library_id == library_id)
        overrides = overrides.where(Asset.library_id == library_id)
    for query in (grants, policies, overrides):
        for row in db.execute(query):
            digest.update(json.dumps(tuple(row), separators=(",", ":")).encode("utf-8"))
            digest.update(b"\0")
    return digest.hexdigest()[:16]


def _clean_text(value: Any, max_len: int) -> str:
    if value is None:
        return ""
    text = _CONTROL_RE.sub(" ", str(value))
    text = _WS_RE.sub(" ", text).strip()
    if len(text) <= max_len:
        return text
    return text[: max(1, max_len - 1)].rstrip() + "…"


def _compact_technical(asset: Asset) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        ue_versions = json.loads(asset.ue_versions_json or "[]")
        if isinstance(ue_versions, list) and ue_versions:
            out["ue_versions"] = [str(v)[:24] for v in ue_versions[:6]]
    except (TypeError, ValueError):
        pass
    try:
        tech = json.loads(asset.technical_metadata_json or "{}")
    except (TypeError, ValueError):
        tech = {}
    media = tech.get("media") if isinstance(tech, dict) and isinstance(tech.get("media"), dict) else {}
    for key in (
        "width",
        "height",
        "duration_seconds",
        "video_codec",
        "audio_codec",
        "map_role",
        "font_family",
        "page_count",
        "status",
    ):
        val = media.get(key, media.get("duration_sec") if key == "duration_seconds" else None)
        if val is not None and val != "":
            out[key] = _clean_text(val, 64) if isinstance(val, str) else val
    return out


def _serialized_size(obj: dict[str, Any]) -> int:
    return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _strip_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    slim = {
        "id": candidate["id"],
        "title": _clean_text(candidate.get("title"), 80),
        "source_ref": _clean_text(candidate.get("source_ref"), 120),
        "library_id": candidate["library_id"],
        "kind": candidate["kind"],
        "format": candidate["format"],
        "category": candidate["category"],
        "availability_status": candidate["availability_status"],
        "evidence": candidate["evidence"],
        "allowed_operations": candidate["allowed_operations"],
        "actions": candidate["actions"],
    }
    summary = _clean_text(candidate.get("summary"), 80)
    if summary:
        slim["summary"] = summary
    return slim


def _build_candidate(
    db: Session,
    asset: Asset,
    user: User,
    *,
    authorized_ops: list[Operation],
    retrieval_evidence: dict[str, Any] | None,
    search_mode_actual: str,
    active_filters: list[str],
    base_url: str,
) -> dict[str, Any]:
    prefix = base_url.rstrip("/")
    lib_name = _clean_text(asset.library.name if asset.library else "library", 64)
    rel_path = _clean_text(asset.relative_path, 220)
    source_ref = f"{lib_name}/{rel_path}" if rel_path else lib_name

    item = db.get(CatalogItem, asset.id)
    kind = item.kind if item is not None else "unknown"
    apps = sorted(
        set(
            db.scalars(
                select(CatalogApplication.application).where(CatalogApplication.item_id == asset.id)
            ).all()
        )
    )[:6]

    title = _clean_text(asset.title, 140)
    summary = _clean_text(asset.description, 220)
    if summary.casefold() == title.casefold():
        summary = ""

    if retrieval_evidence and retrieval_evidence.get("source") == "unreviewed_local_observation":
        obs_desc = _clean_text(retrieval_evidence.get("short_description"), 180)
        if not summary and obs_desc:
            summary = obs_desc
        evidence = {
            "source": "unreviewed_local_observation",
            "verified": False,
            "confidence": retrieval_evidence.get("confidence"),
            "label": "Unreviewed local model observation (data only)",
        }
    else:
        evidence = {
            "source": "catalog_metadata",
            "verified": False,
            "confidence": None,
            "label": "Catalog metadata",
        }

    match_reasons: list[str] = []
    if search_mode_actual == "hybrid":
        match_reasons.append("hybrid_rrf")
    elif search_mode_actual == "semantic":
        match_reasons.append("semantic_vector")
    else:
        match_reasons.append("keyword_match")
    if retrieval_evidence and retrieval_evidence.get("source") == "unreviewed_local_observation":
        match_reasons.append("unreviewed_local_observation")
    for flt in active_filters:
        if flt not in match_reasons:
            match_reasons.append(flt)

    # Deduplicated tag names (bounded)
    tags: list[str] = []
    seen_tags: set[str] = set()
    for at in asset.asset_tags:
        if at.tag and at.tag.name:
            tname = _clean_text(at.tag.name, 40)
            key = tname.casefold()
            if tname and key not in seen_tags:
                seen_tags.add(key)
                tags.append(tname)
                if len(tags) >= 8:
                    break

    # Visible accepted relationship hints (never leak hidden targets)
    related_hints: list[dict[str, str]] = []
    rels = db.scalars(
        select(CatalogRelationship)
        .where(
            CatalogRelationship.decision == "accepted",
            or_(CatalogRelationship.parent_id == asset.id, CatalogRelationship.occurrence_id == asset.id),
        )
        .order_by(CatalogRelationship.role, CatalogRelationship.id)
        .limit(8)
    ).all()
    for rel in rels:
        if len(related_hints) >= 3:
            break
        if not relationship_access(db, rel.id, user.id, Operation.SEARCH):
            continue
        other_id = rel.occurrence_id if rel.parent_id == asset.id else rel.parent_id
        other = visible_asset(db, other_id, user.id, Operation.SEARCH)
        if other is None:
            continue
        related_hints.append({
            "role": rel.role,
            "id": other.id,
            "title": _clean_text(other.title, 80),
        })

    effective_ops = [op.value for op in authorized_ops]
    download_blocked_reason = None
    if Operation.DOWNLOAD in authorized_ops:
        download_eligible, download_blocked_reason, _ = check_download_eligibility(db, asset)
        if not download_eligible:
            effective_ops.remove(Operation.DOWNLOAD.value)

    actions: dict[str, str] = {
        "detail_url": f"{prefix}/api/assets/{asset.id}",
    }
    if Operation.PREVIEW.value in effective_ops:
        images = [p for p in asset.previews if p.media_type == "image" and preview_allowed(db, p, asset, user.id)]
        primary_img = next(
            (p for p in images if p.is_primary),
            images[0] if images else None,
        )
        if primary_img is not None:
            actions["preview_url"] = f"{prefix}/api/media/thumbnails/{primary_img.id}"
    if Operation.DOWNLOAD.value in effective_ops:
        actions["download_url"] = f"{prefix}/api/downloads/assets/{asset.id}"

    candidate: dict[str, Any] = {
        "id": asset.id,
        "title": title,
        "source_ref": source_ref,
        "library_id": asset.library_id,
        "kind": kind,
        "format": asset.package_format,
        "category": asset.category.slug if asset.category else "uncategorized",
        "applications": apps,
        "size_bytes": asset.total_size_bytes,
        "availability_status": asset.availability_status,
        "match_reasons": match_reasons,
        "evidence": evidence,
        "allowed_operations": effective_ops,
        "actions": actions,
    }
    if summary:
        candidate["summary"] = summary
    if download_blocked_reason:
        candidate["download_blocked_reason"] = download_blocked_reason
    technical = _compact_technical(asset)
    if technical:
        candidate["technical"] = technical
    if tags:
        candidate["tags"] = tags
    if related_hints:
        candidate["related_hints"] = related_hints
    return candidate


def build_agent_context(
    db: Session,
    user: User,
    *,
    allowed_ops: frozenset[str],
    query: str | None = None,
    task: str | None = None,
    library_id: str | None = None,
    category: str | None = None,
    kind: str | None = None,
    application: str | None = None,
    package_format: str | None = None,
    folder: str | None = None,
    tags: list[str] | None = None,
    availability: str | None = None,
    mode: str = "hybrid",
    include_unreviewed: bool = False,
    result_mode: str = "combined",
    limit: int = DEFAULT_LIMIT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    cursor: str | None = None,
    base_url: str = "",
) -> dict[str, Any]:
    started = time.perf_counter()
    clean_folder = normalize_relative_path(folder) if folder is not None and folder.strip() else None
    clamped_limit = max(1, min(MAX_LIMIT, int(limit)))
    clamped_budget = max(MIN_MAX_BYTES, min(MAX_MAX_BYTES, int(max_bytes)))

    raw_query = _clean_text(query, 300) if query else ""
    raw_task = _clean_text(task, 300) if task else ""
    effective_q = raw_query or raw_task or None
    requested_mode = mode if mode in ("keyword", "semantic", "hybrid") else "hybrid"
    requested_result_mode = result_mode if result_mode in ("combined", "packs", "files") else "combined"
    clean_tags = [t.strip() for t in (tags or []) if t and t.strip()]

    from app.services.search import get_catalog_generation

    current_gen = get_catalog_generation(db)
    sig = _cursor_sig(
        viewer_id=user.id,
        q=effective_q,
        library_id=library_id,
        category=category,
        kind=kind,
        application=application,
        package_format=package_format,
        folder=clean_folder,
        tags=clean_tags,
        availability=availability,
        mode=requested_mode,
        include_unreviewed=include_unreviewed,
        result_mode=requested_result_mode,
        rights=_context_rights_revision(db, user.id, library_id, allowed_ops),
    )

    offset = decode_cursor(cursor, expected_gen=current_gen, expected_sig=sig)
    result = search_assets(
        db,
        q=effective_q,
        library_id=library_id or None,
        category_slug=category or None,
        tag_slugs=clean_tags or None,
        package_format=package_format or None,
        kind=kind or None,
        application=application or None,
        folder=clean_folder,
        availability=availability or None,
        sort="relevance" if effective_q else "recent",
        page=1,
        page_size=clamped_limit,
        include_facets=False,
        viewer_id=user.id,
        previews_allowed=(Operation.PREVIEW in allowed_ops),
        group_photos=True,
        mode=requested_mode,
        include_unreviewed=include_unreviewed,
        include_sequences=True,
        result_mode=requested_result_mode,
        offset_override=offset,
    )

    total_matches = int(result["total"])
    search_mode_actual = result.get("search_mode_actual", "keyword")
    fallback_reason = result.get("fallback_reason")
    evidence_map = result.get("retrieval_evidence") or {}
    result_meta_map = result.get("result_meta") or {}

    active_filters: list[str] = []
    if library_id:
        active_filters.append("filter:library")
    if category:
        active_filters.append(f"filter:category={_clean_text(category, 40)}")
    if kind:
        active_filters.append(f"filter:kind={_clean_text(kind, 40)}")
    if application:
        active_filters.append(f"filter:application={_clean_text(application, 40)}")
    if package_format:
        active_filters.append(f"filter:format={_clean_text(package_format, 40)}")
    if clean_folder:
        active_filters.append("filter:folder")
    if tags:
        active_filters.append("filter:tags")

    page_items = result["items"][:clamped_limit]
    page_ids = [asset.id for asset in page_items]
    # Apply the same live rights predicates once per scoped operation across the page.
    authorized_ids_by_op = {
        op: set(db.scalars(select(Asset.id).where(Asset.id.in_(page_ids), asset_access(user.id, op))))
        for op in (Operation.SEARCH, Operation.PREVIEW, Operation.DOWNLOAD, Operation.EXPORT)
        if page_ids and op in allowed_ops and (op != Operation.EXPORT or user.auth_provider != "guest")
    }
    raw_candidates = []
    for asset in page_items:
        cand = _build_candidate(
            db,
            asset,
            user,
            authorized_ops=[op for op, ids in authorized_ids_by_op.items() if asset.id in ids],
            retrieval_evidence=evidence_map.get(asset.id),
            search_mode_actual=search_mode_actual,
            active_filters=active_filters,
            base_url=base_url,
        )
        meta = result_meta_map.get(asset.id)
        if meta:
            cand["item_id"] = meta["item_id"]
            cand["result_kind"] = meta["result_kind"]
            cand["product_kind"] = meta["product_kind"]
            if meta.get("parent_context"):
                cand["parent_context"] = meta["parent_context"]
            if meta.get("matched_member_count"):
                cand["matched_member_count"] = meta["matched_member_count"]
                cand["matching_members"] = meta["matching_members"]
        raw_candidates.append(cand)

    if result.get("sequence_ids"):
        prefix = base_url.rstrip("/")
        for item_id in result["sequence_ids"]:
            detail = build_product_detail(
                db, item_id, user, show_previews=Operation.PREVIEW in allowed_ops, show_download=False,
            )
            if detail is None:
                continue
            actions = {"detail_url": f"{prefix}/api/items/{item_id}"}
            operations = [Operation.SEARCH.value]
            if detail["gallery"]:
                actions["preview_url"] = f"{prefix}{detail['gallery'][0]['url']}"
                operations.append(Operation.PREVIEW.value)
            raw_candidates.append({
                "id": item_id,
                "item_id": item_id,
                "title": _clean_text(detail["title"], 140),
                "source_ref": _clean_text(detail["library_name"], 64),
                "library_id": detail["library_id"],
                "kind": detail["kind"],
                "format": detail["format"],
                "category": "uncategorized",
                "result_kind": "pack",
                "product_kind": "image_sequence",
                "availability_status": detail["availability_status"],
                "evidence": {"source": "catalog_metadata", "verified": False, "label": "Catalog sequence"},
                "allowed_operations": operations,
                "actions": actions,
            })
        by_id = {candidate["id"]: candidate for candidate in raw_candidates}
        raw_candidates = [by_id[item_id] for item_id in result["page_order"] if item_id in by_id]

    envelope: dict[str, Any] = {
        "schema_version": CONTEXT_SCHEMA_VERSION,
        "data_isolation": "untrusted_catalog_metadata_as_data_only",
        "candidates": [],
        "total_matches": total_matches,
        "returned": 0,
        "truncated": False,
        "truncation_reason": None,
        "next_cursor": None,
        "search_mode_requested": requested_mode,
        "search_mode_actual": search_mode_actual,
        "fallback_reason": fallback_reason,
        "result_mode": result.get("result_mode", requested_result_mode),
        "intent_reason": result.get("intent_reason", "broad_browse"),
        "catalog_generation": result.get("catalog_generation", 1),
        "serialized_bytes": 0,
        "estimated_tokens": 0,
        "token_count_method": "estimated_chars_div_4",
        "latency_ms": 0.0,
    }

    accepted: list[dict[str, Any]] = []
    budget_truncated = False
    min_required_bytes: int | None = None
    cursor_gen = int(result.get("catalog_generation", current_gen))

    for cand in raw_candidates:
        probe = {
            **envelope,
            "candidates": [*accepted, cand],
            "returned": len(accepted) + 1,
            "truncated": True,
            "truncation_reason": "byte_budget",
            "next_cursor": encode_cursor(offset + len(accepted) + 1, gen=cursor_gen, sig=sig),
            "serialized_bytes": clamped_budget,
            "estimated_tokens": math.ceil(clamped_budget / 4),
            "latency_ms": 99999.9,
        }
        if _serialized_size(probe) <= clamped_budget:
            accepted.append(cand)
            continue
        slim = _strip_candidate(cand)
        probe_slim = {**probe, "candidates": [*accepted, slim]}
        slim_size = _serialized_size(probe_slim)
        if slim_size <= clamped_budget:
            accepted.append(slim)
            continue
        if not accepted:
            min_required_bytes = slim_size
        budget_truncated = True
        break

    if not accepted and raw_candidates and min_required_bytes is not None:
        envelope["truncated"] = True
        envelope["truncation_reason"] = "budget_too_small"
        envelope["minimum_bytes"] = min_required_bytes
        envelope["next_cursor"] = None
        envelope["latency_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        for _ in range(2):
            size = _serialized_size(envelope)
            envelope["serialized_bytes"] = size
            envelope["estimated_tokens"] = math.ceil(size / 4)
        return envelope

    has_more = (offset + len(accepted)) < total_matches
    truncated = bool(budget_truncated or has_more)
    truncation_reason: str | None = None
    if budget_truncated:
        truncation_reason = "byte_budget"
    elif has_more:
        truncation_reason = "result_limit"

    envelope["candidates"] = accepted
    envelope["returned"] = len(accepted)
    envelope["truncated"] = truncated
    envelope["truncation_reason"] = truncation_reason
    envelope["next_cursor"] = encode_cursor(offset + len(accepted), gen=cursor_gen, sig=sig) if has_more else None
    envelope["latency_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
    # When the first REST page is also the last, stdio may still need to trim it.
    # Other pages already carry their binding in the input or output cursor.
    if accepted and not has_more and not cursor:
        bound = {**envelope, "cursor_binding": sig}
        if _serialized_size(bound) + 16 <= clamped_budget:
            envelope = bound

    # Attach compact folder/pack context rollups when they fit cleanly inside the byte budget.
    if clamped_budget >= 2000 and result["items"]:
        folder_ctx = summarize_asset_folders(result["items"], max_folders=6)
        if folder_ctx:
            while folder_ctx:
                probe_ctx = {**envelope, "folder_contexts": folder_ctx}
                if _serialized_size(probe_ctx) + 32 <= clamped_budget:
                    envelope["folder_contexts"] = folder_ctx
                    break
                folder_ctx = folder_ctx[:-1]

    # Compute exact UTF-8 byte length (converging in 2 iterations for digit width)
    for _ in range(2):
        size = _serialized_size(envelope)
        envelope["serialized_bytes"] = size
        envelope["estimated_tokens"] = math.ceil(size / 4)

    return envelope
