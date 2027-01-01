"""Keep legacy physical asset identity and source policy distinct from discovery."""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import and_, case, false, func, literal, or_, select, update
from sqlalchemy.orm import Session

from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.models.asset import Asset, AssetLink, AssetPreview
from app.models.catalog import (
    CatalogApplication,
    CatalogDecision,
    CatalogGroup,
    CatalogItem,
    CatalogLegacyMapping,
    CatalogMembership,
    CatalogOccurrence,
    CatalogProduct,
    CatalogProductChild,
    CatalogProductField,
    CatalogProductSource,
    CatalogRelationship,
)
from app.models.library import Library
from app.models.taxonomy import AssetNote, AssetTag, Collection, CollectionAsset, Favorite, Tag
from app.services.covers import cover_override, gallery_order
from app.services.handler_contracts import RelationshipObservation, ScanCoverage
from app.services.source_observations import SourceObservations

PRODUCT_DETAIL_SCHEMA_VERSION = "1"
_PROVENANCE_RANK = {
    "manual": 0,
    "approved_suggestion": 1,
    "local_fact": 2,
    "listing": 3,
    "inferred": 4,
    "legacy_unknown": 5,
}
LEGACY_SEQUENCE_FRAME_PREFIX = "sequence-frame/"


def sync_legacy_sequence_frame(db: Session, anchor: Asset, frame: Any) -> None:
    """Keep the observed frame addressable under the retained compatibility anchor."""
    anchor_item, _, anchor_occurrence = resolve_catalog_item(db, anchor.id)
    if anchor_item is None:
        return
    member_key = LEGACY_SEQUENCE_FRAME_PREFIX + PurePosixPath(frame.relative_path).name
    frame_id = str(uuid5(NAMESPACE_URL, f"depot:legacy-sequence-frame:{anchor_item.id}:{member_key}"))
    item = db.get(CatalogItem, frame_id)
    if item is None:
        item = CatalogItem(
            id=frame_id, library_id=anchor.library_id, asset_id=None,
            kind=frame.kind or "image", format=frame.package_format, handler_id="automatic", handler_revision="1",
        )
        db.add(item)
        db.flush()
    occurrence = db.get(CatalogOccurrence, frame_id)
    if occurrence is None:
        occurrence = CatalogOccurrence(
            id=frame_id, item_id=frame_id, container_asset_id=anchor.id, member_key=member_key,
            source_revision=frame.content_fingerprint,
        )
        db.add(occurrence)
    occurrence.parent_occurrence_id = anchor_occurrence.id if anchor_occurrence else None
    occurrence.source_revision = frame.content_fingerprint
    occurrence.observed_size_bytes = frame.total_size_bytes
    occurrence.state = "available"
    ensure_product_profile(
        db, item, product_kind="standalone", title_override=frame.original_name, inventory_state="complete",
    )


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def resolve_catalog_item(
    db: Session,
    target_id: str,
    *,
    legacy_kind: str | None = None,
) -> tuple[CatalogItem | None, Asset | None, CatalogOccurrence | None]:
    """Single item resolver: resolves CatalogItem, physical Asset (if any), and root Occurrence.

    Never assumes CatalogItem.id == Asset.id and never falls back to an unrelated ID on lookup failure.
    """
    if not target_id:
        return None, None, None

    item = db.get(CatalogItem, target_id)
    occ: CatalogOccurrence | None = None
    asset: Asset | None = None

    if item is None:
        if legacy_kind is not None:
            mapping = db.get(CatalogLegacyMapping, (legacy_kind, target_id))
        else:
            mapping = db.scalar(
                select(CatalogLegacyMapping)
                .where(CatalogLegacyMapping.legacy_id == target_id)
                .order_by(CatalogLegacyMapping.legacy_kind)
                .limit(1)
            )
        if mapping is not None:
            item = db.get(CatalogItem, mapping.item_id)
            if mapping.occurrence_id:
                occ = db.get(CatalogOccurrence, mapping.occurrence_id)

    if item is None:
        item = db.scalar(select(CatalogItem).where(CatalogItem.asset_id == target_id).limit(1))

    if item is None:
        return None, None, None

    if item.asset_id is not None:
        asset = db.get(Asset, item.asset_id)
        if occ is None and asset is not None:
            occ = db.scalar(
                select(CatalogOccurrence)
                .where(CatalogOccurrence.container_asset_id == asset.id, CatalogOccurrence.member_key == "")
                .limit(1)
            )
    elif occ is None:
        occ = db.scalar(
            select(CatalogOccurrence).where(CatalogOccurrence.item_id == item.id).limit(1)
        )

    return item, asset, occ


def resolve_item_id_for_asset(db: Session, asset_id: str) -> str | None:
    """Resolve the authoritative CatalogItem.id for a physical Asset.id via mapping/bridge."""
    item = db.scalar(select(CatalogItem).where(CatalogItem.asset_id == asset_id).limit(1))
    if item is not None:
        return item.id
    mapping = db.get(CatalogLegacyMapping, ("asset", asset_id))
    if mapping is not None:
        return mapping.item_id
    return None


def sync_legacy_mapping(
    db: Session,
    legacy_kind: str,
    legacy_id: str,
    item_id: str,
    occurrence_id: str | None = None,
) -> CatalogLegacyMapping:
    mapping = db.get(CatalogLegacyMapping, (legacy_kind, legacy_id))
    if mapping is None:
        mapping = CatalogLegacyMapping(
            legacy_kind=legacy_kind,
            legacy_id=legacy_id,
            item_id=item_id,
            occurrence_id=occurrence_id,
            created_at=_iso_now(),
        )
        db.add(mapping)
    else:
        mapping.item_id = item_id
        if occurrence_id is not None:
            mapping.occurrence_id = occurrence_id
    return mapping


def infer_product_kind(package_format: str, kind: str) -> str:
    fmt = (package_format or "").casefold()
    k = (kind or "").casefold()
    if fmt in {"uproject", "uplugin", "aep", "aet", "aepx", "prproj", "drp", "blend", "unity_project", "godot_project"}:
        return "project"
    if fmt in {
        "extracted_folder", "vaultcache", "pbr_material", "webfont_kit", "3d_pack",
        "zip", "7z", "rar", "multipart_7z", "multipart_zip", "multipart_rar",
    } or k in {"package", "motion_project", "video_project", "material_project"}:
        return "pack"
    if k in {"published_collection", "collection_product"}:
        return "published_collection"
    return "standalone"


def would_create_item_cycle(db: Session, parent_item_id: str, child_item_id: str) -> bool:
    """Reject cycles across BOTH catalog_memberships and catalog_product_children."""
    if parent_item_id == child_item_id:
        return True
    visited: set[str] = set()
    stack: list[str] = [child_item_id]
    while stack:
        node = stack.pop()
        if node == parent_item_id:
            return True
        if node in visited:
            continue
        visited.add(node)
        # Follow catalog_product_children edges (virtual/nested products)
        for next_child in db.scalars(
            select(CatalogProductChild.child_item_id).where(
                CatalogProductChild.parent_item_id == node,
                CatalogProductChild.state.in_(("active", "suggested")),
            )
        ).all():
            if next_child not in visited:
                stack.append(next_child)
        # Follow catalog_memberships edges via CatalogOccurrence.item_id
        for next_item in db.scalars(
            select(CatalogOccurrence.item_id)
            .join(CatalogMembership, CatalogMembership.occurrence_id == CatalogOccurrence.id)
            .where(
                CatalogMembership.parent_item_id == node,
                CatalogMembership.state.in_(("active", "suggested")),
            )
        ).all():
            if next_item not in visited:
                stack.append(next_item)
    return False


def ensure_product_profile(
    db: Session,
    item: CatalogItem,
    *,
    product_kind: str | None = None,
    local_boundary_key: str = "",
    original_publisher: str | None = None,
    inventory_state: str = "unknown",
    title_override: str | None = None,
    description_override: str | None = None,
) -> CatalogProduct:
    prod = db.get(CatalogProduct, item.id)
    now = _iso_now()
    if prod is None:
        prod = CatalogProduct(
            item_id=item.id,
            product_kind=product_kind or infer_product_kind(item.format, item.kind),
            local_boundary_key=local_boundary_key,
            profile_revision="1",
            inventory_state=inventory_state,
            original_publisher=original_publisher,
            title_override=title_override,
            description_override=description_override,
            created_at=now,
            updated_at=now,
        )
        db.add(prod)
    else:
        if product_kind:
            prod.product_kind = product_kind
        if local_boundary_key:
            prod.local_boundary_key = local_boundary_key
        if original_publisher and not prod.original_publisher:
            prod.original_publisher = original_publisher
        if inventory_state != "unknown":
            prod.inventory_state = inventory_state
        if db.is_modified(prod):
            prod.updated_at = now
    return prod


def add_product_member(
    db: Session,
    parent_item_id: str,
    occurrence_id: str,
    *,
    role: str = "component",
    sort_order: int = 0,
    state: str = "active",
    source_revision: str = "",
    relationship_id: str | None = None,
    decision_id: str | None = None,
) -> CatalogMembership:
    occ = db.get(CatalogOccurrence, occurrence_id)
    if occ is None:
        raise ValueError(f"Occurrence not found: {occurrence_id}")
    if would_create_item_cycle(db, parent_item_id, occ.item_id):
        raise ValueError("Cannot add product member: would create a cycle")
    existing = db.get(CatalogMembership, (parent_item_id, occurrence_id, role))
    if existing is None:
        existing = CatalogMembership(
            parent_item_id=parent_item_id,
            occurrence_id=occurrence_id,
            role=role,
            sort_order=sort_order,
            relationship_id=relationship_id,
            decision_id=decision_id,
            state=state,
            source_revision=source_revision or occ.source_revision,
        )
        db.add(existing)
    else:
        existing.sort_order = sort_order
        existing.state = state
        if relationship_id is not None:
            existing.relationship_id = relationship_id
        if decision_id is not None:
            existing.decision_id = decision_id
        if source_revision:
            existing.source_revision = source_revision
    return existing


def add_product_child(
    db: Session,
    parent_item_id: str,
    child_item_id: str,
    *,
    role: str = "component",
    sort_order: int = 0,
    state: str = "active",
    evidence_revision: str = "",
    decision_id: str | None = None,
) -> CatalogProductChild:
    if would_create_item_cycle(db, parent_item_id, child_item_id):
        raise ValueError("Cannot add nested product child: would create a cycle")
    existing = db.get(CatalogProductChild, (parent_item_id, child_item_id))
    if existing is None:
        existing = CatalogProductChild(
            parent_item_id=parent_item_id,
            child_item_id=child_item_id,
            role=role,
            sort_order=sort_order,
            evidence_revision=evidence_revision,
            decision_id=decision_id,
            state=state,
        )
        db.add(existing)
    else:
        existing.role = role
        existing.sort_order = sort_order
        existing.state = state
        if evidence_revision:
            existing.evidence_revision = evidence_revision
        if decision_id is not None:
            existing.decision_id = decision_id
    return existing


def record_catalog_decision(
    db: Session,
    *,
    scope: str,
    target_key: str,
    item_id: str | None,
    actor_id: str | None,
    action: str,
    rule_name: str = "",
    evidence_revision: str = "",
    reason: str = "",
    payload: dict[str, Any] | None = None,
) -> CatalogDecision:
    """Append an immutable decision and atomically swap the unique current pointer for (scope, target_key)."""
    previous = db.scalar(
        select(CatalogDecision).where(
            CatalogDecision.scope == scope,
            CatalogDecision.target_key == target_key,
            CatalogDecision.is_current == 1,
        )
    )
    prev_id = previous.id if previous is not None else None
    if previous is not None:
        previous.is_current = 0
        db.flush()
    decision = CatalogDecision(
        id=str(uuid4()),
        scope=scope,
        target_key=target_key,
        item_id=item_id,
        actor_id=actor_id,
        action=action,
        rule_name=rule_name,
        evidence_revision=evidence_revision,
        reason=reason,
        payload_json=json.dumps(payload or {}, sort_keys=True),
        previous_decision_id=prev_id,
        is_current=1,
        created_at=_iso_now(),
    )
    db.add(decision)
    db.flush()
    return decision


def get_current_decision(db: Session, scope: str, target_key: str) -> CatalogDecision | None:
    return db.scalar(
        select(CatalogDecision).where(
            CatalogDecision.scope == scope,
            CatalogDecision.target_key == target_key,
            CatalogDecision.is_current == 1,
        )
    )


CREATIVE_GROUP_KINDS = frozenset({"variant", "variant_kit", "font_family", "material_set"})


def visible_group_members(db: Session, item_id: str, user_id: str, *, include_inactive: bool = False) -> bool:
    """Check current authorized physical sources across a virtual product's nested groups."""
    from app.services.catalog_access import Operation, asset_access, occurrence_access

    states = ("active", "suggested", "split", "ignored") if include_inactive else ("active",)
    parents = select(literal(item_id).label("id")).cte(recursive=True)
    parents = parents.union(select(CatalogProductChild.child_item_id).where(
        CatalogProductChild.parent_item_id == parents.c.id, CatalogProductChild.state.in_(states),
    ))
    return db.scalar(
        select(CatalogOccurrence.id).select_from(CatalogMembership)
        .join(CatalogOccurrence, CatalogOccurrence.id == CatalogMembership.occurrence_id)
        .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
        .where(
            CatalogMembership.parent_item_id.in_(select(parents.c.id)), CatalogMembership.state.in_(states),
            CatalogOccurrence.state == "available", Asset.availability_status == "available",
            occurrence_access(CatalogOccurrence, Operation.SEARCH), asset_access(user_id),
        ).limit(1)
    ) is not None


def effective_group_action(decision: CatalogDecision | None) -> str:
    if decision is None:
        return "automatic"
    if decision.action != "undo":
        return decision.action
    return json.loads(decision.payload_json or "{}").get("restored_action", "automatic")


def _approved_member_revisions(decision: CatalogDecision | None) -> dict:
    return json.loads(decision.payload_json or "{}").get("approved_members", {}) if decision else {}


def _member_review_key(member: CatalogMembership) -> str:
    return f"{member.occurrence_id}:{member.role}"


def _reviewed_membership_state(member: CatalogMembership, action: str, approved: dict) -> str:
    if action == "show_separately":
        return "split"
    if action == "ignore":
        return "ignored"
    if member.anchor_occurrence_id or member.anchor_revision:
        revision = [member.source_revision, member.anchor_revision]
        return "active" if approved.get(_member_review_key(member)) == revision else "suggested"
    return "active"


def _manual_membership_state(db: Session, member: CatalogMembership) -> str | None:
    decision = db.get(CatalogDecision, member.decision_id) if member.decision_id else None
    if decision and decision.scope == "membership" and decision.action == "move" and decision.is_current:
        return "split" if decision.item_id == member.parent_item_id else "active"
    return None


def apply_group_decision(
    db: Session,
    group_item_id: str,
    *,
    action: str,
    actor_id: str | None,
    reason: str = "",
    evidence_revision: str = "",
) -> CatalogDecision:
    """Record and apply a durable group decision ('keep_together' | 'show_separately' | 'ignore')."""
    if action not in {"keep_together", "show_separately", "ignore"}:
        raise ValueError(f"Unsupported group decision action: {action}")
    members = db.scalars(select(CatalogMembership).where(CatalogMembership.parent_item_id == group_item_id)).all()
    approved = {}
    if action == "keep_together" and actor_id:
        from app.services.catalog_access import Operation, asset_access, occurrence_access

        authorized = set(db.scalars(
            select(CatalogOccurrence.id).select_from(CatalogMembership)
            .join(CatalogOccurrence, CatalogOccurrence.id == CatalogMembership.occurrence_id)
            .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
            .where(CatalogMembership.parent_item_id == group_item_id, CatalogMembership.state != "missing",
                   occurrence_access(CatalogOccurrence, Operation.SEARCH), asset_access(actor_id))
        ))
        approved = {_member_review_key(member): [member.source_revision, member.anchor_revision]
                    for member in members if member.occurrence_id in authorized and member.anchor_revision}
    decision = record_catalog_decision(
        db,
        scope="grouping",
        target_key=f"group:{group_item_id}",
        item_id=group_item_id,
        actor_id=actor_id,
        action=action,
        rule_name="manual_review",
        evidence_revision=evidence_revision,
        reason=reason,
        payload={"approved_members": approved} if approved else None,
    )
    new_state = {
        "keep_together": "active",
        "show_separately": "split",
        "ignore": "ignored",
    }[action]
    for mem in members:
        manual = _manual_membership_state(db, mem)
        if mem.state != "missing":
            mem.state = manual if manual and action == "keep_together" else _reviewed_membership_state(mem, action, approved)
        if not manual:
            mem.decision_id = decision.id
    for child in db.scalars(
        select(CatalogProductChild).where(CatalogProductChild.parent_item_id == group_item_id)
    ).all():
        if child.state != "missing":
            child.state = new_state
        child.decision_id = decision.id
    group = db.get(CatalogGroup, group_item_id)
    if group is not None:
        group.group_revision = hashlib.sha256(f"{group_item_id}:{decision.id}:{new_state}".encode()).hexdigest()[:24]
    from app.services.search import bump_catalog_generation

    bump_catalog_generation(db)
    db.flush()
    return decision


def undo_catalog_decision(
    db: Session,
    decision_id: str,
    *,
    actor_id: str | None,
    reason: str = "Undo",
) -> CatalogDecision:
    """Append an undo decision restoring the previous state without deleting history."""
    target = db.get(CatalogDecision, decision_id)
    if target is None or not target.is_current or target.action == "undo":
        raise ValueError("Current decision not found")
    prev = db.get(CatalogDecision, target.previous_decision_id) if target.previous_decision_id else None
    restored_action = effective_group_action(prev)
    if target.scope == "grouping" and target.item_id is not None:
        approved = _approved_member_revisions(prev)
        undo_dec = record_catalog_decision(
            db,
            scope="grouping",
            target_key=target.target_key,
            item_id=target.item_id,
            actor_id=actor_id,
            action="undo",
            rule_name="manual_undo",
            evidence_revision=target.evidence_revision,
            reason=reason,
            payload={"reverted_decision_id": target.id, "restored_action": restored_action, "approved_members": approved},
        )
        restored_state = {
            "keep_together": "active",
            "show_separately": "split",
            "ignore": "ignored",
        }.get(restored_action, "active")
        for mem in db.scalars(
            select(CatalogMembership).where(CatalogMembership.parent_item_id == target.item_id)
        ).all():
            manual = _manual_membership_state(db, mem)
            if mem.state != "missing":
                mem.state = manual if manual and restored_state == "active" else _reviewed_membership_state(mem, restored_action, approved)
            if not manual:
                mem.decision_id = undo_dec.id
        for child in db.scalars(
            select(CatalogProductChild).where(CatalogProductChild.parent_item_id == target.item_id)
        ).all():
            if child.state != "missing":
                child.state = restored_state
            child.decision_id = undo_dec.id
        group = db.get(CatalogGroup, target.item_id)
        if group is not None:
            group.group_revision = hashlib.sha256(f"{group.group_revision}:{undo_dec.id}".encode()).hexdigest()[:24]
        from app.services.search import bump_catalog_generation

        bump_catalog_generation(db)
        db.flush()
        return undo_dec
    return record_catalog_decision(
        db,
        scope=target.scope,
        target_key=target.target_key,
        item_id=target.item_id,
        actor_id=actor_id,
        action="undo",
        rule_name="manual_undo",
        evidence_revision=target.evidence_revision,
        reason=reason,
        payload={"reverted_decision_id": target.id, "restored_action": restored_action},
    )


def sync_product_sources_from_links(
    db: Session, item_id: str, links: list[AssetLink], retired_ids: Sequence[str] = (),
) -> None:
    """Synchronize AssetLink rows into catalog_product_sources without altering AssetLink IDs."""
    from app.services.source_evidence import public_reference

    now = _iso_now()
    if retired_ids:
        for source in db.scalars(select(CatalogProductSource).where(
            CatalogProductSource.item_id == item_id,
            CatalogProductSource.asset_link_id.in_(retired_ids),
            CatalogProductSource.association_state.in_(("suggested", "confirmed", "verified_local")),
        )):
            source.association_state = "stale"
    references = []
    for lnk in links:
        try:
            references.append((lnk, public_reference(lnk.normalized_url or lnk.url)))
        except ValueError:
            continue
    descriptors = {(ref.provider_key, ref.product_id) for link, ref in references
                   if ref.product_id and (link.source_file or "").lower().endswith((".uplugin", ".uproject", "manifest"))}
    unreal = db.get(CatalogApplication, (item_id, "unreal", "")) is not None if descriptors else False
    for lnk, identified in references:
        source_id = str(uuid5(NAMESPACE_URL, f"depot:product-source:link:{lnk.id}"))
        src_file = lnk.source_file or ""
        if src_file == "fab_search_match":
            assoc_state = "suggested"
            ev_type = "fab_search_match"
        elif src_file.lower().endswith((".uplugin", ".uproject", "manifest")):
            assoc_state = "verified_local" if unreal and identified.product_id and len(descriptors) == 1 else (
                "conflict" if len(descriptors) > 1 else "suggested"
            )
            ev_type = "local_descriptor"
        elif src_file.lower().endswith((".url", ".webloc")):
            assoc_state = "suggested"
            ev_type = "local_shortcut"
        else:
            assoc_state = "suggested"
            ev_type = "local_reference"

        existing = db.get(CatalogProductSource, source_id)
        canonical = identified.canonical_url or lnk.normalized_url or lnk.url
        revision = hashlib.sha256(f"{canonical}:{src_file}:{assoc_state}".encode()).hexdigest()[:24]
        if existing is None:
            db.add(
                CatalogProductSource(
                    source_id=source_id,
                    item_id=item_id,
                    asset_link_id=lnk.id,
                    provider_key=identified.provider_key if identified.provider_key != "unknown" else (lnk.marketplace or "other"),
                    external_id=identified.product_id,
                    canonical_url=canonical,
                    evidence_type=ev_type,
                    evidence_revision=revision,
                    association_state=assoc_state,
                    fetch_status="disabled",
                    last_observed_at=now,
                )
            )
        else:
            if existing.review_decision_id is None or existing.evidence_revision != revision:
                existing.association_state = assoc_state
                if existing.evidence_revision != revision and existing.review_decision_id is not None:
                    # The new reference requires its own review. Retain the earlier decision as history.
                    from app.services.source_matching import _retire_review_fields

                    _retire_review_fields(db, existing)
                    existing.review_decision_id = None
            # A repaired URL invalidates previous verification.
            if existing.canonical_url != canonical:
                existing.canonical_url = canonical
                existing.external_id = identified.product_id
                existing.provider_key = identified.provider_key
            existing.evidence_revision = revision
            existing.last_observed_at = now


def record_product_field(
    db: Session,
    item_id: str,
    *,
    source_id: str,
    field_name: str,
    value: Any,
    provenance: str,
    evidence: str = "",
    ordinal: int = 0,
    revision: str = "1",
    status: str = "active",
    expires_at: str | None = None,
) -> CatalogProductField:
    row = db.get(CatalogProductField, (item_id, source_id, field_name, ordinal, revision))
    encoded = json.dumps(value, ensure_ascii=False)
    now = _iso_now()
    if row is None:
        row = CatalogProductField(
            item_id=item_id,
            source_id=source_id,
            field_name=field_name,
            ordinal=ordinal,
            revision=revision,
            value_json=encoded,
            provenance=provenance,
            evidence=evidence,
            status=status,
            observed_at=now,
            expires_at=expires_at,
        )
        db.add(row)
    else:
        row.value_json = encoded
        row.provenance = provenance
        row.evidence = evidence
        row.status = status
        row.observed_at = now
        row.expires_at = expires_at
    return row


def record_web_source(db: Session, item_id: str, url: str, summary: str) -> CatalogProductSource:
    """Record a user-confirmed reference without creating a server-fetchable AssetLink."""
    from app.services.source_evidence import public_reference

    reference = public_reference(url)
    source = db.scalar(
        select(CatalogProductSource)
        .where(CatalogProductSource.item_id == item_id, CatalogProductSource.canonical_url == reference.canonical_url,
               CatalogProductSource.evidence_type == "manual_web_reference")
        .order_by(CatalogProductSource.source_id)
        .limit(1)
    )
    if source is None:
        source = CatalogProductSource(
            source_id=str(uuid5(NAMESPACE_URL, f"depot:web-source:{item_id}:{reference.canonical_url}")),
            item_id=item_id,
            provider_key=reference.provider_key if reference.provider_key != "unknown" else "other",
            external_id=reference.product_id,
            canonical_url=reference.canonical_url,
            evidence_type="manual_web_reference",
            fetch_status="disabled",
        )
        db.add(source)
    if source.association_state != "verified_local":
        source.association_state = "confirmed"
    source.last_observed_at = _iso_now()
    if summary:
        record_product_field(
            db, item_id, source_id=source.source_id, field_name="reference_summary",
            value=summary, provenance="manual", evidence=source.canonical_url,
        )
    return source


def eligible_product_fields(now):
    """Shared precedence and expiry rules for detail and review projections."""
    field = CatalogProductField
    return select(field).where(
        field.status == "active",
        or_(field.expires_at.is_(None), field.expires_at == "", field.expires_at > now),
        ~select(CatalogProductSource.source_id).where(
            CatalogProductSource.item_id == field.item_id,
            CatalogProductSource.source_id == field.source_id,
            CatalogProductSource.association_state.in_(("stale", "unlinked", "rejected", "conflict")),
        ).exists(),
    ).order_by(case(_PROVENANCE_RANK, value=field.provenance, else_=99), field.ordinal, field.source_id)


def resolve_product_field(
    db: Session,
    item_id: str,
    field_name: str,
    *,
    fallback: Any = None,
) -> tuple[Any, dict[str, Any] | None]:
    """Project a product field by strict precedence: manual > approved_suggestion > local_fact > unexpired listing > inferred."""
    eligible = db.scalars(eligible_product_fields(_iso_now()).where(
        CatalogProductField.item_id == item_id, CatalogProductField.field_name == field_name,
    )).all()
    if not eligible:
        return fallback, None
    best = eligible[0]
    try:
        val = json.loads(best.value_json)
    except (TypeError, ValueError):
        val = fallback
    meta = {
        "source_id": best.source_id,
        "provenance": best.provenance,
        "evidence": best.evidence,
        "observed_at": best.observed_at,
        "expires_at": best.expires_at,
        "competing_count": max(0, len(eligible) - 1),
    }
    return val, meta


def build_product_detail(
    db: Session,
    item_id: str,
    user: Any,
    *,
    show_previews: bool = True,
    show_download: bool = True,
    show_path: bool = False,
) -> dict[str, Any] | None:
    """Authorized ProductDetail v1 projection usable for both physical and virtual items offline."""
    from app.services.catalog_access import Operation, asset_access, check_download_eligibility, occurrence_access, preview_allowed, visible_asset

    item, asset, root_occ = resolve_catalog_item(db, item_id)
    if item is None:
        return None
    legacy_frame_source = None
    if asset is not None:
        if visible_asset(db, asset.id, user.id, Operation.SEARCH) is None:
            return None
    else:
        from app.services.catalog_access import library_access

        if db.scalar(select(Library.id).where(Library.id == item.library_id, library_access(Library.id, user.id))) is None:
            return None
        if root_occ is not None and root_occ.member_key.startswith(LEGACY_SEQUENCE_FRAME_PREFIX):
            legacy_frame_source = visible_asset(db, root_occ.container_asset_id, user.id, Operation.SEARCH)
            if (
                legacy_frame_source is None
                or db.scalar(select(CatalogOccurrence.id).where(
                    CatalogOccurrence.id == root_occ.id, occurrence_access(CatalogOccurrence, Operation.SEARCH),
                )) is None
            ):
                return None

    lib = db.get(Library, item.library_id)
    product = db.get(CatalogProduct, item.id)
    group = db.get(CatalogGroup, item.id)
    creative_group = group is not None and group.group_kind in CREATIVE_GROUP_KINDS
    if creative_group and asset is None and not visible_group_members(db, item.id, user.id, include_inactive=True):
        return None

    # Resolve title / description / publisher with provenance
    default_title = (
        (product.title_override if product and product.title_override else None)
        or (asset.title if asset else None)
        or (group.boundary_key.rsplit("/", 1)[-1] if group else None)
        or item.id
    )
    overrides = set(json.loads(asset.manual_override_fields_json or "[]")) if asset else set()

    def resolve_field(name: str, fallback: Any):
        if asset is not None and name in overrides:
            return getattr(asset, name), {"provenance": "manual", "source_id": "manual"}
        return resolve_product_field(db, item.id, name, fallback=fallback)

    title, title_prov = resolve_field("title", default_title)
    desc, desc_prov = resolve_field(
        "description", asset.description if asset else (product.description_override if product else ""),
    )
    publisher, pub_prov = resolve_field(
        "publisher", asset.publisher if asset else (product.original_publisher if product else None),
    )

    creator_credits = []
    if product and product.creator_credits_json:
        try:
            creator_credits = json.loads(product.creator_credits_json)
        except (TypeError, ValueError):
            creator_credits = []

    # Item-level curation (authoritative on item_id after 0010_item_curation)
    is_favorite = (
        db.scalar(select(Favorite.id).where(Favorite.user_id == user.id, Favorite.item_id == item.id))
        is not None
    )
    tags = [
        {"id": t.id, "name": t.name, "slug": t.slug, "color": t.color}
        for t in db.scalars(
            select(Tag).join(AssetTag, AssetTag.tag_id == Tag.id).where(AssetTag.item_id == item.id).order_by(Tag.name)
        ).all()
    ]
    collections = []
    for col in db.scalars(
        select(Collection)
        .join(CollectionAsset, CollectionAsset.collection_id == Collection.id)
        .where(CollectionAsset.item_id == item.id)
        .order_by(Collection.name)
    ).all():
        if col.scope == "personal" and col.owner_id != user.id and getattr(user, "role", None) != "admin":
            continue
        collections.append({"id": col.id, "name": col.name, "scope": col.scope, "color": col.color})

    # Authorized physical members via catalog_memberships (never leaks restricted members)
    def has_blender_signature(source: Asset) -> bool:
        return source.package_format == "blend" and json.loads(source.technical_metadata_json or "{}").get(
            "discovery_reason",
        ) in {"signature", "signature_overrides_extension"}

    observed_blender = asset is not None and has_blender_signature(asset)
    members_out: list[dict[str, Any]] = []
    total_authorized_members = 0
    member_download = asset_access(user.id, Operation.DOWNLOAD) if show_download else false()
    for mem, occ, member_asset, member_item, can_dl_member in db.execute(
        select(CatalogMembership, CatalogOccurrence, Asset, CatalogItem, member_download.label("can_download"))
        .join(CatalogOccurrence, CatalogOccurrence.id == CatalogMembership.occurrence_id)
        .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
        .join(CatalogItem, CatalogItem.id == CatalogOccurrence.item_id)
        .where(
            CatalogMembership.parent_item_id == item.id, CatalogMembership.state == "active",
            occurrence_access(CatalogOccurrence, Operation.SEARCH),
            asset_access(user.id, Operation.SEARCH),
        )
        .order_by(CatalogMembership.sort_order.asc(), CatalogMembership.role.asc(), CatalogOccurrence.id.asc())
    ).all():
        total_authorized_members += 1
        if not observed_blender and occ.member_key == "":
            observed_blender = has_blender_signature(member_asset)
        metadata = json.loads(member_asset.technical_metadata_json or "{}")
        dimensions = metadata.get("photography", {}) or metadata.get("media", {})
        declared = metadata.get("creative", {}).get("declared_dimensions") or (None, None)
        members_out.append({
            "item_id": occ.item_id,
            "asset_id": member_asset.id if occ.member_key == "" else None,
            "occurrence_id": occ.id,
            "member_key": occ.member_key,
            "role": mem.role,
            "title": member_asset.title if occ.member_key == "" else PurePosixPath(occ.member_key).name,
            "kind": member_item.kind if member_item else "unknown",
            "format": member_item.format if member_item else member_asset.package_format,
            "size_bytes": occ.observed_size_bytes if occ.observed_size_bytes is not None else member_asset.total_size_bytes,
            "width": dimensions.get("width") or declared[0],
            "height": dimensions.get("height") or declared[1],
            "availability_status": member_asset.availability_status,
            "download_url": f"/api/downloads/assets/{member_asset.id}" if (can_dl_member and occ.member_key == "") else None,
        })

    # Authorized nested virtual children via catalog_product_children
    nested_children: list[dict[str, Any]] = []
    for child_link, child_item in db.execute(
        select(CatalogProductChild, CatalogItem)
        .join(CatalogItem, CatalogItem.id == CatalogProductChild.child_item_id)
        .where(CatalogProductChild.parent_item_id == item.id, CatalogProductChild.state == "active")
        .order_by(CatalogProductChild.sort_order.asc(), CatalogProductChild.child_item_id.asc())
    ).all():
        if child_item.asset_id is not None and visible_asset(db, child_item.asset_id, user.id, Operation.SEARCH) is None:
            continue
        if child_item.asset_id is None and not visible_group_members(db, child_item.id, user.id):
            continue
        child_prod = db.get(CatalogProduct, child_item.id)
        child_asset = db.get(Asset, child_item.asset_id) if child_item.asset_id else None
        nested_children.append({
            "item_id": child_item.id,
            "asset_id": child_item.asset_id,
            "role": child_link.role,
            "product_kind": child_prod.product_kind if child_prod else "standalone",
            "title": (
                (child_prod.title_override if child_prod and child_prod.title_override else None)
                or (child_asset.title if child_asset else child_item.id)
            ),
            "kind": child_item.kind,
            "format": child_item.format,
        })

    # Sources (read association_state separately from fetch_status)
    sources_out = [
        {
            "source_id": s.source_id,
            "asset_link_id": s.asset_link_id,
            "provider_key": s.provider_key,
            "external_id": s.external_id,
            "canonical_url": s.canonical_url,
            "evidence_type": s.evidence_type,
            "association_state": s.association_state,
            "fetch_status": s.fetch_status,
            "last_observed_at": s.last_observed_at,
            "summary": json.loads(summary_json) if summary_json and s.association_state in ("confirmed", "verified_local") else None,
        }
        for s, summary_json in db.execute(
            select(CatalogProductSource, CatalogProductField.value_json)
            .outerjoin(CatalogProductField, and_(
                CatalogProductField.item_id == CatalogProductSource.item_id,
                CatalogProductField.source_id == CatalogProductSource.source_id,
                CatalogProductField.field_name == "reference_summary",
                CatalogProductField.ordinal == 0,
                CatalogProductField.revision == "1",
                CatalogProductField.status == "active",
            ))
            .where(CatalogProductSource.item_id == item.id)
            .order_by(CatalogProductSource.provider_key, CatalogProductSource.source_id)
        ).all()
    ]

    # Format and discovery hints do not establish an editor version or import compatibility.
    platform = (json.loads(asset.technical_metadata_json or "{}").get("platform") or {}) if asset else {}
    unity_version = platform.get("engine_version") if platform.get("ecosystem") == "unity" else None
    local_compat = []
    inferred_compat = []
    for application in db.scalars(
        select(CatalogApplication).where(CatalogApplication.item_id == item.id)
        .order_by(CatalogApplication.application, CatalogApplication.version)
    ):
        if application.application == "unity" and unity_version:
            local_compat.append({
                "application": "unity", "version": unity_version, "origin": "local_fact",
                "evidence": "Unity ProjectSettings/ProjectVersion.txt",
            })
        elif application.application == "blender" and observed_blender:
            local_compat.append({
                "application": "blender", "version": "", "origin": "local_fact",
                "evidence": "Blender file signature",
            })
        else:
            inferred_compat.append({
                "application": application.application, "version": application.version,
                "origin": "inferred", "evidence": application.evidence,
            })
    advertised_compat, _ = resolve_product_field(db, item.id, "listed_compatibility", fallback=[])

    # Local releases vs advertised releases
    local_releases: list[dict[str, Any]] = []
    if asset is not None:
        for v in sorted(asset.versions, key=lambda x: (not x.is_primary, -(x.size_bytes or 0))):
            elig, reason, _ = check_download_eligibility(db, asset, v)
            local_releases.append({
                "id": v.id,
                "label": v.label,
                "ue_version": v.ue_version,
                "package_format": v.package_format,
                "size_bytes": v.size_bytes,
                "is_primary": v.is_primary,
                "availability_status": v.availability_status,
                "download_url": f"/api/downloads/assets/{asset.id}?version_id={v.id}" if (show_download and elig) else None,
                "download_blocked_reason": reason if (show_download and not elig) else None,
            })
    advertised_releases, _ = resolve_product_field(db, item.id, "advertised_releases", fallback=[])

    # Ordered authorized gallery (never falls back to unauthorized member thumbnails)
    gallery: list[dict[str, Any]] = []
    if show_previews and asset is not None and visible_asset(db, asset.id, user.id, Operation.PREVIEW) is not None:
        previews = [p for p in asset.previews if (p.cached_filename or p.source_relative_path) and preview_allowed(db, p, asset, user.id)]
        override = cover_override(asset)
        override_id = override if any(p.id == override for p in previews) else None
        for p in gallery_order(asset, previews):
            gallery.append({
                "id": p.id,
                "media_type": p.media_type,
                "origin": p.origin,
                "mime_type": p.mime_type,
                "url": f"/api/media/thumbnails/{p.id}",
                "width": p.width,
                "height": p.height,
                "is_primary": p.id == override_id if override_id and p.media_type == "image" else p.is_primary,
            })
    if show_previews and asset is None and group is not None and (creative_group or group.group_kind == "sequence"):
        from app.services.search import _id_values

        member_ids = [member["asset_id"] for member in members_out if member["asset_id"]]
        if nested_children:
            member_ids.extend(db.scalars(
                select(CatalogOccurrence.container_asset_id).join(CatalogMembership,
                    CatalogMembership.occurrence_id == CatalogOccurrence.id)
                .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
                .where(CatalogMembership.parent_item_id.in_([child["item_id"] for child in nested_children]),
                       CatalogMembership.state == "active", occurrence_access(CatalogOccurrence, Operation.PREVIEW),
                       occurrence_access(CatalogOccurrence, Operation.SEARCH), asset_access(user.id))
            ))
        candidates = defaultdict(list)
        if member_ids:
            for preview, frame in db.execute(
                select(AssetPreview, Asset)
                .join(Asset, Asset.id == AssetPreview.asset_id)
                .where(
                    Asset.id.in_(_id_values(member_ids)), Asset.availability_status == "available",
                    asset_access(user.id, Operation.PREVIEW), AssetPreview.media_type == "image",
                    AssetPreview.cached_filename.is_not(None),
                ).order_by(AssetPreview.is_primary.desc(), AssetPreview.sort_order, AssetPreview.id)
            ):
                candidates[frame.id].append((preview, frame))
        preferred, _ = resolve_product_field(db, item.id, "cover_occurrence", fallback=None)
        if preferred:
            preferred = next((member["asset_id"] for member in members_out if member["occurrence_id"] == preferred), None)
        if group.group_kind == "sequence":
            center = (len(members_out) - 1) / 2
            cover_order = [members_out[i]["asset_id"] for i in sorted(range(len(members_out)), key=lambda i: abs(i - center))]
        else:
            cover_order = list(dict.fromkeys(([preferred] if preferred else []) + member_ids))
        for member_id in cover_order:
            cover = next((preview for preview, frame in candidates.get(member_id, ())
                          if preview_allowed(db, preview, frame, user.id)), None)
            if cover is not None:
                gallery.append({
                    "id": cover.id, "media_type": cover.media_type, "origin": cover.origin,
                    "mime_type": cover.mime_type, "url": f"/api/media/thumbnails/{cover.id}",
                    "width": cover.width, "height": cover.height, "is_primary": True,
                })
                break

    # Delivery blockers / options
    delivery_blockers: list[str] = []
    if asset is not None:
        elig, reason, _ = check_download_eligibility(db, asset)
        if not elig and reason:
            delivery_blockers.append(reason)
    elif legacy_frame_source is not None:
        delivery_blockers.append("Individual frame retrieval requires review of the legacy locator.")
    elif product is not None and total_authorized_members == 0 and not nested_children:
        delivery_blockers.append("Virtual product has no authorized local files available for delivery.")

    current_group_dec = get_current_decision(db, "grouping", f"group:{item.id}") if group else None
    missing_dependencies = db.scalar(
        select(func.count()).select_from(CatalogMembership)
        .join(CatalogOccurrence, CatalogOccurrence.id == CatalogMembership.occurrence_id)
        .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
        .where(CatalogMembership.parent_item_id == item.id, CatalogMembership.role == "dependency",
               CatalogMembership.state == "missing", asset_access(user.id),
               occurrence_access(CatalogOccurrence, Operation.SEARCH))
    ) if group else 0
    suggested = []
    if creative_group:
        suggested = [
            {"occurrence_id": occurrence_id, "title": title, "role": role}
            for occurrence_id, title, role in db.execute(
                select(CatalogOccurrence.id, Asset.title, CatalogMembership.role)
                .join(CatalogOccurrence, CatalogOccurrence.container_asset_id == Asset.id)
                .join(CatalogMembership, CatalogMembership.occurrence_id == CatalogOccurrence.id)
                .where(CatalogMembership.parent_item_id == item.id, CatalogMembership.state == "suggested",
                       occurrence_access(CatalogOccurrence, Operation.SEARCH), asset_access(user.id))
                .order_by(CatalogMembership.sort_order, CatalogOccurrence.id).limit(100)
            )
        ]

    return {
        "schema_version": PRODUCT_DETAIL_SCHEMA_VERSION,
        "item_id": item.id,
        "asset_id": item.asset_id,
        "occurrence_id": root_occ.id if root_occ else None,
        "library_id": item.library_id,
        "library_name": lib.name if lib else None,
        "product_kind": product.product_kind if product else infer_product_kind(item.format, item.kind),
        "kind": item.kind,
        "format": item.format,
        "title": title,
        "description": desc or "",
        "creator_credits": creator_credits,
        "original_publisher": publisher,
        "provenance": {
            "title": title_prov,
            "description": desc_prov,
            "publisher": pub_prov,
        },
        "sources": sources_out,
        "tags": tags,
        "collections": collections,
        "is_favorite": is_favorite,
        "gallery": gallery,
        "compatibility": {
            "detected_local": local_compat,
            "inferred_local": inferred_compat,
            "advertised": advertised_compat if isinstance(advertised_compat, list) else [],
            "dependency_status": "incomplete" if missing_dependencies else "unknown",
        },
        "local_releases": local_releases,
        "advertised_releases": advertised_releases if isinstance(advertised_releases, list) else [],
        "inventory_state": product.inventory_state if product else ("complete" if asset and asset.availability_status == "available" else "unknown"),
        "contents": {
            "total_authorized_members": total_authorized_members,
            "members": members_out,
            "nested_children": nested_children,
        },
        "grouping": (
            {
                "group_kind": group.group_kind,
                "boundary_key": group.boundary_key if show_path else group.boundary_key.rsplit("/", 1)[-1],
                "group_revision": group.group_revision,
                "decision": effective_group_action(current_group_dec),
                "decision_id": current_group_dec.id if current_group_dec and current_group_dec.action != "undo" else None,
                "reason": json.loads(item.technical_json or "{}").get("grouping_rule") if creative_group else None,
                "suggested_members": suggested,
            }
            if group
            else None
        ),
        "delivery_blockers": delivery_blockers,
        "availability_status": (
            (asset or legacy_frame_source).availability_status if asset or legacy_frame_source
            else ("available" if total_authorized_members > 0 or nested_children else "virtual")
        ),
    }


def deduplicated_storage_bytes(
    entries: Iterable[tuple[str, str, int]],
    *,
    case_sensitive_by_library: dict[str, bool] | None = None,
) -> int:
    """Sum physical bytes per library without double-counting nested packages and members."""
    by_library: dict[str, dict[str, int]] = defaultdict(dict)
    for library_id, relative_path, size_bytes in entries:
        if not relative_path:
            continue
        if "\\" in relative_path or ".." in relative_path or relative_path.startswith("/") or relative_path.endswith("/"):
            try:
                normalized = normalize_relative_path(relative_path)
            except PathSecurityError:
                normalized = relative_path.replace("\\", "/").strip("/")
        else:
            normalized = relative_path
        is_cs = (
            case_sensitive_by_library[library_id]
            if case_sensitive_by_library and library_id in case_sensitive_by_library
            else (os.name != "nt")
        )
        key = normalized if is_cs else normalized.lower()
        if not key:
            continue
        size = max(0, int(size_bytes or 0))
        existing = by_library[library_id].get(key, 0)
        by_library[library_id][key] = max(existing, size)

    total = 0
    for paths in by_library.values():
        if not paths:
            continue
        children: dict[str, list[str]] = defaultdict(list)
        roots: list[str] = []
        for key in paths:
            parent_key: str | None = None
            pos = key.rfind("/")
            while pos > 0:
                anc = key[:pos]
                if anc in paths:
                    parent_key = anc
                    break
                pos = key.rfind("/", 0, pos)
            if parent_key is not None:
                children[parent_key].append(key)
            else:
                roots.append(key)
        computed: dict[str, int] = {}
        for key in sorted(paths, key=lambda item: (-item.count("/"), -len(item), item)):
            child_sum = sum(computed[child] for child in children.get(key, ()))
            computed[key] = max(paths[key], child_sum)
        total += sum(computed[root] for root in roots)
    return total


def sync_physical_item(
    db: Session,
    library: Library,
    asset: Asset,
    *,
    kind: str = "package",
    handler_id: str | None = None,
    handler_revision: str = "1",
    capabilities: dict[str, str] | None = None,
    applications: tuple[str, ...] | None = None,
    is_new: bool = False,
) -> None:
    handler = handler_id or ("unreal" if library.library_type == "unreal" else "legacy")
    cap_json = json.dumps(capabilities or {"cataloging": "available", "native_export": "unsupported"})
    if is_new:
        item = CatalogItem(
            id=asset.id,
            asset_id=asset.id,
            library_id=library.id,
            kind=kind,
            format=asset.package_format,
            handler_id=handler,
            handler_revision=handler_revision,
            capability_json=cap_json,
        )
        db.add(item)
        # Preserve FK order with mapped tables using the independent catalog registry.
        db.flush()
        occ = CatalogOccurrence(
            id=asset.id,
            item_id=item.id,
            container_asset_id=asset.id,
            source_revision=asset.content_fingerprint or "",
            state=asset.availability_status or "available",
            observed_size_bytes=asset.total_size_bytes,
            observed_mtime_ns=int(asset.source_mtime * 1_000_000_000) if asset.source_mtime is not None else None,
        )
        db.add(occ)
        db.flush()
        sync_legacy_mapping(db, "asset", asset.id, item.id, occ.id)
        ensure_product_profile(
            db,
            item,
            product_kind=infer_product_kind(asset.package_format, kind),
            local_boundary_key=asset.relative_path,
            original_publisher=asset.publisher,
        )
        if handler == "unreal":
            db.add(CatalogApplication(item_id=item.id, application="unreal", version="", evidence="Unreal discovery"))
        if applications:
            evidence = "Automatic format classification"
            for name in dict.fromkeys(applications):
                if not (name == "unreal" and handler == "unreal"):
                    db.add(CatalogApplication(item_id=item.id, application=name, version="", evidence=evidence))
        return

    # Phase 2A: Resolve CatalogItem via asset_id bridge first (no equal-ID assumption).
    item = db.scalar(select(CatalogItem).where(CatalogItem.asset_id == asset.id).limit(1))
    if item is None:
        item = db.get(CatalogItem, asset.id)
    if item is None:
        item = CatalogItem(id=asset.id, asset_id=asset.id, library_id=library.id)
        db.add(item)
    item.kind = kind
    item.format = asset.package_format
    item.handler_id = handler
    item.handler_revision = handler_revision
    item.capability_json = cap_json

    occurrence = db.scalar(
        select(CatalogOccurrence)
        .where(CatalogOccurrence.container_asset_id == asset.id, CatalogOccurrence.member_key == "")
        .limit(1)
    )
    if occurrence is None:
        # A separate flush preserves FK order with mapped tables using the independent catalog registry.
        db.flush()
        occurrence = CatalogOccurrence(id=item.id, item_id=item.id, container_asset_id=asset.id)
        db.add(occurrence)
    occurrence.item_id = item.id
    occurrence.source_revision = asset.content_fingerprint or ""
    occurrence.state = asset.availability_status or "available"
    occurrence.observed_size_bytes = asset.total_size_bytes
    if asset.source_mtime is not None:
        occurrence.observed_mtime_ns = int(asset.source_mtime * 1_000_000_000)
    db.flush()
    sync_legacy_mapping(db, "asset", asset.id, item.id, occurrence.id)
    ensure_product_profile(
        db,
        item,
        product_kind=infer_product_kind(asset.package_format, kind),
        local_boundary_key=asset.relative_path,
        original_publisher=asset.publisher,
    )
    if handler == "unreal" and db.get(CatalogApplication, (item.id, "unreal", "")) is None:
        db.add(CatalogApplication(item_id=item.id, application="unreal", version="", evidence="Unreal discovery"))
    if applications is not None:
        observed = db.scalars(select(CatalogApplication).where(
            CatalogApplication.item_id == item.id, CatalogApplication.version == "",
        )).all()
        by_application = {application.application: application for application in observed}
        evidence = "Automatic format classification"
        for name, link in by_application.items():
            if name not in applications and link.evidence == evidence:
                db.delete(link)
        for name in applications:
            if name not in by_application and not (name == "unreal" and handler == "unreal"):
                db.add(CatalogApplication(item_id=item.id, application=name, version="", evidence=evidence))


def sync_catalog_relationships(
    db: Session,
    library: Library,
    relationships: tuple[RelationshipObservation, ...],
    coverage: ScanCoverage,
) -> None:
    """Persist non-photography mixed-project relationship evidence while preserving review decisions."""
    if not coverage.can_reconcile:
        return
    pending_rels = [obs for obs in relationships if obs.method != "photography"]
    if not pending_rels:
        return
    paths = {path for rel in pending_rels for path in (rel.parent_key, rel.child_key)}
    assets = {
        asset.relative_path: asset
        for asset in db.scalars(select(Asset).where(Asset.library_id == library.id, Asset.relative_path.in_(paths)))
    }
    adjacency: dict[str, set[str]] = defaultdict(set)
    for parent_id, occurrence_id in db.execute(
        select(CatalogRelationship.parent_id, CatalogRelationship.occurrence_id)
        .join(CatalogItem, CatalogItem.id == CatalogRelationship.parent_id)
        .where(CatalogItem.library_id == library.id, CatalogRelationship.decision != "rejected")
    ):
        adjacency[parent_id].add(occurrence_id)

    def _creates_cycle(parent_id: str, child_id: str) -> bool:
        stack = [child_id]
        visited: set[str] = set()
        while stack:
            node = stack.pop()
            if node == parent_id:
                return True
            if node in visited:
                continue
            visited.add(node)
            stack.extend(adjacency.get(node, ()))
        return False

    for obs in pending_rels:
        parent = assets.get(obs.parent_key)
        child = assets.get(obs.child_key)
        if not parent or not child or parent.id == child.id or not (
            coverage.covers(parent.relative_path) and coverage.covers(child.relative_path)
        ):
            continue
        if db.get(CatalogItem, parent.id) is None or db.get(CatalogOccurrence, child.id) is None:
            continue
        relation_id = str(uuid5(NAMESPACE_URL, f"depot:rel:{parent.id}:{child.id}:{obs.role}:{obs.revision}"))
        existing = db.get(CatalogRelationship, relation_id)
        if existing is not None:
            continue
        if _creates_cycle(parent.id, child.id):
            continue
        decision = obs.decision
        evidence = obs.evidence
        reviewed = db.scalar(select(CatalogRelationship.id).where(
            CatalogRelationship.parent_id == parent.id,
            CatalogRelationship.occurrence_id == child.id,
            CatalogRelationship.role == obs.role,
            CatalogRelationship.reviewed_by.is_not(None),
        ).limit(1))
        if reviewed:
            decision = "suggested"
            evidence = f"Source evidence changed after review. {evidence}"
        db.add(CatalogRelationship(
            id=relation_id,
            parent_id=parent.id,
            occurrence_id=child.id,
            role=obs.role,
            method=obs.method,
            evidence=evidence,
            evidence_revision=obs.revision,
            confidence=obs.confidence,
            decision=decision,
        ))
        if decision != "rejected":
            adjacency[parent.id].add(child.id)
    db.flush()


def sync_zip_member_items(
    db: Session,
    library: Library,
    asset: Asset,
    *,
    allow_software: bool = False,
    coverage: ScanCoverage | None = None,
    source_observations: SourceObservations | None = None,
) -> bool:
    """Index bounded standalone ZIP entries as independently searchable L1 components."""
    if asset.package_format != "zip" or not asset.relative_path.lower().endswith(".zip"):
        return False
    if coverage is not None and not coverage.covers(asset.relative_path):
        return False
    from app.services.creative_formats import classify_file, software_extension
    from app.services.folder_delivery import BundleError, readonly_source_opener
    from app.services.handlers import library_reader
    from app.services.schema import CatalogSchemaError
    from app.services.zip_members import inspect_zip

    try:
        path = library_reader(library.id, library.root_path, policy=library.discovery_config_json).resolve_path(asset.relative_path)
        revision = (
            source_observations.revision(path, path.lstat())
            if source_observations is not None and source_observations.mounts else None
        )
        cache_key = ("zip-members", library.id, path, asset.id)
        members = source_observations.lookup(cache_key, revision) if source_observations is not None else None
        if members is None:
            with open(path, "rb", opener=readonly_source_opener) as source:
                if revision is not None and source_observations.revision(path, os.fstat(source.fileno())) != revision:
                    raise OSError("ZIP changed before inspection")
                members = inspect_zip(source, asset.id)
                if revision is not None and source_observations.revision(path, os.fstat(source.fileno())) != revision:
                    raise OSError("ZIP changed during inspection")
            if source_observations is not None:
                source_observations.remember(cache_key, revision, members)
    except (BundleError, OSError, PathSecurityError, CatalogSchemaError):
        return False

    all_member_names = {member.name for member in members}
    capabilities = json.dumps({
        "cataloging": "available", "metadata": "unsupported",
        "preview": "unsupported", "native_export": "unsupported",
    })
    filtered_members = [
        (member, classify_file(member.name, b""))
        for member in members
        if not (software_extension(member.name) and not allow_software)
    ]
    member_ids = [member.id for member, _ in filtered_members]
    existing_items = (
        {
            row.id: row
            for row in db.scalars(select(CatalogItem).where(CatalogItem.id.in_(member_ids)))
        }
        if member_ids
        else {}
    )
    existing_occs = {
        row.id: row
        for row in db.scalars(
            select(CatalogOccurrence).where(
                CatalogOccurrence.container_asset_id == asset.id, CatalogOccurrence.member_key != "",
            )
        )
    }
    existing_apps_by_item: dict[str, dict[str, CatalogApplication]] = defaultdict(dict)
    if member_ids:
        for app_row in db.scalars(
            select(CatalogApplication).where(
                CatalogApplication.item_id.in_(member_ids), CatalogApplication.version == "",
            )
        ):
            existing_apps_by_item[app_row.item_id][app_row.application] = app_row

    # Pass 1: upsert all CatalogItems before a single flush so FK constraints hold without per-member flushes.
    item_changed = False
    for member, classification in filtered_members:
        technical = json.dumps({
            "member_name": member.name, "size_bytes": member.size, "crc": member.crc,
            "confidence": classification.confidence, "evidence": classification.evidence,
        })
        item = existing_items.get(member.id)
        if item is not None and (
            item.library_id, item.kind, item.format, item.handler_id, item.handler_revision,
            item.capability_json, item.technical_json,
        ) == (library.id, classification.kind, classification.format, "zip", "1", capabilities, technical):
            continue
        if item is None:
            item = CatalogItem(id=member.id, library_id=library.id, asset_id=None)
            db.add(item)
            existing_items[member.id] = item
        item.library_id = library.id
        item.kind = classification.kind
        item.format = classification.format
        item.handler_id = "zip"
        item.handler_revision = "1"
        item.capability_json = capabilities
        item.technical_json = technical
        item_changed = True
    if item_changed:
        db.flush()

    # Pass 2: upsert all CatalogOccurrences and flush before FK-dependent legacy mappings.
    occurrence_changed = False
    for member, _classification in filtered_members:
        occurrence = existing_occs.get(member.id) or db.get(CatalogOccurrence, member.id)
        source_revision = f"{asset.content_fingerprint}:{member.crc}:{member.size}"
        if occurrence is None:
            occurrence = CatalogOccurrence(
                id=member.id, item_id=member.id, container_asset_id=asset.id,
                member_key=member.name, source_revision=source_revision,
            )
            db.add(occurrence)
            occurrence_changed = True
        elif (occurrence.item_id, occurrence.member_key, occurrence.source_revision) != (
            member.id, member.name, source_revision,
        ):
            occurrence.item_id = member.id
            occurrence.member_key = member.name
            occurrence.source_revision = source_revision
            occurrence_changed = True
    if occurrence_changed:
        db.flush()

    # Pass 3: upsert legacy mappings and CatalogApplications in one batch.
    mapped_members = set(db.scalars(
        select(CatalogLegacyMapping.legacy_id).where(
            CatalogLegacyMapping.legacy_kind == "zip_member",
            CatalogLegacyMapping.legacy_id.in_(member_ids),
            CatalogLegacyMapping.item_id == CatalogLegacyMapping.legacy_id,
            CatalogLegacyMapping.occurrence_id == CatalogLegacyMapping.legacy_id,
        )
    )) if member_ids else set()
    evidence = "ZIP member extension classification"
    links_changed = False
    for member, classification in filtered_members:
        if member.id not in mapped_members:
            sync_legacy_mapping(db, "zip_member", member.id, member.id, member.id)
            links_changed = True

        by_app = existing_apps_by_item.get(member.id, {})
        for name, link in by_app.items():
            if name not in classification.applications and link.evidence == evidence:
                db.delete(link)
                links_changed = True
        for name in classification.applications:
            if name not in by_app:
                db.add(CatalogApplication(item_id=member.id, application=name, version="", evidence=evidence))
                links_changed = True

    # Phase 1A: Only remove prior ZIP member records on complete coverage when the member
    # is genuinely absent from the archive (never on incomplete or software-filtered inspection).
    if coverage is not None and coverage.can_reconcile and coverage.covers(asset.relative_path):
        for occurrence in existing_occs.values():
            if occurrence.member_key not in all_member_names:
                item = db.get(CatalogItem, occurrence.item_id)
                db.delete(occurrence)
                if item is not None and item.asset_id is None:
                    db.delete(item)
                links_changed = True
    if links_changed:
        db.flush()
    return item_changed or occurrence_changed or links_changed



def _reconcile_local_product_fields(
    db: Session, item: CatalogItem, asset: Asset, evidence: dict[str, Any],
) -> None:
    from app.services.source_matching import synchronize_structured_sources

    synchronize_structured_sources(db, item, asset, evidence.get("source_candidates") or [])
    src_key = f"local:{item.id}"
    overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
    existing = {
        row.field_name: row for row in db.scalars(select(CatalogProductField).where(
            CatalogProductField.item_id == item.id,
            CatalogProductField.source_id == src_key,
            CatalogProductField.status == "active",
        ))
    }
    observed = {name: evidence.get(name) for name in ("description", "publisher", "license", "local_product_id")}
    reindex = False
    tech = json.loads(asset.technical_metadata_json or "{}")
    original_baseline = tech.get("manual_override_baseline") or {}
    baseline = original_baseline.copy()
    for name, value in observed.items():
        current = existing.get(name)
        previous_value = json.loads(current.value_json) if current else None
        if current is not None and previous_value != value:
            current.status = "stale"
        if value and previous_value != value:
            revision = hashlib.sha256(json.dumps(value).encode("utf-8")).hexdigest()[:24]
            record_product_field(
                db, item.id, source_id=src_key, field_name=name, value=value, revision=revision,
                provenance="local_fact", evidence=str(evidence.get("manifest_file") or "local_documentation"),
            )
        if name in ("description", "publisher"):
            old = getattr(asset, name)
            replacement = value or ("" if name == "description" else None)
            if name in overrides and (value or current is not None):
                baseline[name] = replacement
            elif name not in overrides and (value or old == previous_value) and old != replacement:
                setattr(asset, name, replacement)
                reindex = True
    if baseline != original_baseline:
        tech["manual_override_baseline"] = baseline
        asset.technical_metadata_json = json.dumps(tech)
    if tech.get("local_product_evidence") != evidence:
        tech["local_product_evidence"] = evidence
        asset.technical_metadata_json = json.dumps(tech)
        reindex = True
    if reindex:
        db.flush()
        from app.services.search import sync_asset_fts

        sync_asset_fts(db, asset.id)


def sync_discovered_groups(
    db: Session,
    library: Library,
    groups: tuple[Any, ...],
    coverage: ScanCoverage,
    *,
    force: bool = False,
) -> dict[str, int]:
    """Reconcile discovered product packs and virtual image sequences into catalog_groups & catalog_memberships.

    Preserves durable human decisions (show_separately, ignore, keep_together) and never overwrites
    physical frame identities. Negative membership pruning runs only under complete scan coverage.
    """
    needed_paths: set[str] = set()
    for obs in groups:
        if obs.parent_relative_path:
            needed_paths.add(obs.parent_relative_path)
        for mem in obs.members:
            needed_paths.add(mem.relative_path)
            if mem.anchor_relative_path:
                needed_paths.add(mem.anchor_relative_path)

    assets_by_rel = (
        {
            a.relative_path: a
            for a in db.scalars(
                select(Asset).where(Asset.library_id == library.id, Asset.relative_path.in_(needed_paths))
            ).all()
        }
        if needed_paths
        else {}
    )
    asset_ids = [a.id for a in assets_by_rel.values()]
    occ_by_asset = (
        {
            occ.container_asset_id: occ
            for occ in db.scalars(
                select(CatalogOccurrence).where(
                    CatalogOccurrence.container_asset_id.in_(asset_ids),
                    CatalogOccurrence.member_key == "",
                )
            ).all()
        }
        if asset_ids
        else {}
    )
    item_by_asset = (
        {
            it.asset_id: it
            for it in db.scalars(select(CatalogItem).where(CatalogItem.asset_id.in_(asset_ids))).all()
            if it.asset_id
        }
        if asset_ids
        else {}
    )
    sequence_frames = (
        {
            occurrence.container_asset_id: occurrence for occurrence in db.scalars(
                select(CatalogOccurrence).where(
                    CatalogOccurrence.container_asset_id.in_(asset_ids),
                    CatalogOccurrence.member_key.startswith(LEGACY_SEQUENCE_FRAME_PREFIX),
                )
            )
        } if coverage.can_reconcile and asset_ids and any(observation.group_kind == "sequence" for observation in groups) else {}
    )

    groups_synced = 0
    members_synced = 0
    observed_groups = {}
    nested_work = []

    for obs in groups:
        if obs.parent_relative_path is not None:
            parent_asset = assets_by_rel.get(obs.parent_relative_path)
            if parent_asset is None:
                continue
            parent_item = item_by_asset.get(parent_asset.id)
            if parent_item is None:
                continue
        else:
            # Deterministic virtual CatalogItem UUID keyed by library + group_kind + boundary_key (excludes bounds/count/cover)
            existing_grp = db.scalar(
                select(CatalogGroup).where(
                    CatalogGroup.library_id == library.id,
                    CatalogGroup.group_kind == obs.group_kind,
                    CatalogGroup.boundary_key == obs.boundary_key,
                    CatalogGroup.split_subkey == "",
                )
            )
            if existing_grp is not None:
                parent_item = db.get(CatalogItem, existing_grp.item_id)
            else:
                virtual_id = str(
                    uuid5(NAMESPACE_URL, f"depot:group:{library.id}:{obs.group_kind}:{obs.boundary_key}")
                )
                parent_item = db.get(CatalogItem, virtual_id)
                if parent_item is None:
                    parent_item = CatalogItem(
                        id=virtual_id,
                        library_id=library.id,
                        asset_id=None,
                        kind=obs.kind,
                        format=obs.format,
                        handler_id="automatic",
                        handler_revision="1",
                        technical_json=json.dumps(obs.metadata or {}),
                    )
                    db.add(parent_item)
                    db.flush()
            if parent_item is None:
                continue
            parent_item.technical_json = json.dumps(obs.metadata or {})

        # Ensure CatalogGroup row
        cur_dec = get_current_decision(db, "grouping", f"group:{parent_item.id}")
        revision = obs.evidence_revision
        if cur_dec:
            revision = hashlib.sha256(f"{revision}:{cur_dec.id}".encode()).hexdigest()[:24]
        grp = db.get(CatalogGroup, parent_item.id)
        refresh_index = force or grp is None or grp.group_revision != revision or db.is_modified(parent_item)
        if grp is None:
            grp = CatalogGroup(
                item_id=parent_item.id,
                library_id=library.id,
                group_kind=obs.group_kind,
                boundary_key=obs.boundary_key,
                split_subkey="",
                group_revision=revision,
            )
            db.add(grp)
        else:
            grp.group_revision = revision
        observed_groups[(obs.group_kind, obs.boundary_key)] = parent_item.id

        # Ensure CatalogProduct profile
        profile = ensure_product_profile(
            db,
            parent_item,
            product_kind=obs.product_kind,
            local_boundary_key=obs.boundary_key,
            inventory_state="complete" if coverage.can_reconcile else "partial",
            title_override=obs.title if obs.parent_relative_path is None else None,
        )

        refresh_index = refresh_index or profile in db.new or db.is_modified(profile)
        local_ev = (obs.metadata or {}).get("local_product_evidence") or {}
        if coverage.can_reconcile and isinstance(local_ev, dict) and obs.parent_relative_path:
            _reconcile_local_product_fields(db, parent_item, assets_by_rel[obs.parent_relative_path], local_ev)
        db.flush()

        # Respect durable human grouping decision (show_separately / ignore suppress active memberships)
        suppressed_state = None
        action = effective_group_action(cur_dec)
        if action == "show_separately":
            suppressed_state = "split"
        elif action == "ignore":
            suppressed_state = "ignored"
        approved = _approved_member_revisions(cur_dec)
        if obs.children or obs.parent_relative_path:
            nested_work.append((parent_item.id, obs, suppressed_state, cur_dec))

        existing_mems = {
            (m.occurrence_id, m.role): m
            for m in db.scalars(
                select(CatalogMembership).where(CatalogMembership.parent_item_id == parent_item.id)
            ).all()
        }
        seen_keys: set[tuple[str, str]] = set()
        for mem_obs in obs.members:
            mem_asset = assets_by_rel.get(mem_obs.relative_path)
            if mem_asset is None:
                continue
            occ = sequence_frames.get(mem_asset.id) if mem_obs.role == "frame" else None
            if occ is not None and (anchor_occ := occ_by_asset.get(mem_asset.id)) is not None:
                replaced = existing_mems.pop((anchor_occ.id, mem_obs.role), None)
                if replaced is not None:
                    db.delete(replaced)
            if occ is None:
                occ = occ_by_asset.get(mem_asset.id)
            if occ is None:
                continue
            key = (occ.id, mem_obs.role)
            seen_keys.add(key)
            existing = existing_mems.get(key)
            anchor_asset = assets_by_rel.get(mem_obs.anchor_relative_path)
            anchor = occ_by_asset.get(anchor_asset.id) if anchor_asset else None
            anchor_revision = anchor.source_revision if anchor else ("ambiguous" if mem_obs.state == "suggested" else "")
            chosen = approved.get(f"{occ.id}:{mem_obs.role}") == [occ.source_revision, anchor_revision]
            target_state = suppressed_state or ("active" if chosen else mem_obs.state)
            if existing is None:
                if not would_create_item_cycle(db, parent_item.id, occ.item_id):
                    db.add(
                        CatalogMembership(
                            parent_item_id=parent_item.id,
                            occurrence_id=occ.id,
                            role=mem_obs.role,
                            sort_order=mem_obs.sort_order,
                            decision_id=cur_dec.id if cur_dec else None,
                            state=target_state,
                            source_revision=occ.source_revision,
                            anchor_occurrence_id=anchor.id if anchor else None,
                            anchor_revision=anchor_revision,
                        )
                    )
                    members_synced += 1
            else:
                existing.sort_order = mem_obs.sort_order
                existing.source_revision = occ.source_revision
                existing.anchor_occurrence_id = anchor.id if anchor else None
                existing.anchor_revision = anchor_revision
                manual = _manual_membership_state(db, existing)
                existing.state = suppressed_state or manual or target_state
                members_synced += 1

        # Negative reconciliation ONLY on complete verified coverage
        real_boundary = obs.parent_relative_path or obs.metadata.get("boundary_path", "")
        if coverage.can_reconcile and coverage.covers(real_boundary):
            for key, mem_row in existing_mems.items():
                if key not in seen_keys and mem_row.state != "missing":
                    manual = _manual_membership_state(db, mem_row)
                    if manual:
                        occurrence = db.get(CatalogOccurrence, mem_row.occurrence_id)
                        if occurrence is not None and occurrence.state == "available":
                            mem_row.state = suppressed_state or manual
                            continue
                    mem_row.state = "missing"

        groups_synced += 1
        if refresh_index:
            from app.services.search import sync_item_fts

            sync_item_fts(db, parent_item.id)

    for parent_id, obs, suppressed_state, decision in nested_work:
        observed_children = set()
        for index, child in enumerate(obs.children):
            child_id = observed_groups.get((child.group_kind, child.boundary_key))
            if child_id is None or would_create_item_cycle(db, parent_id, child_id):
                continue
            existing_child = db.get(CatalogProductChild, (parent_id, child_id))
            if existing_child is None or existing_child.evidence_revision.startswith("automatic:"):
                add_product_child(db, parent_id, child_id, role=child.role, sort_order=index,
                                  state=suppressed_state or "active", evidence_revision=f"automatic:{obs.evidence_revision}",
                                  decision_id=decision.id if decision else None)
            observed_children.add(child_id)
            db.flush()
        if coverage.can_reconcile and coverage.covers(obs.parent_relative_path or obs.metadata.get("boundary_path", "")):
            for child in db.scalars(select(CatalogProductChild).where(CatalogProductChild.parent_item_id == parent_id)):
                if child.evidence_revision.startswith("automatic:") and child.child_item_id not in observed_children:
                    child.state = "missing"
    if coverage.can_reconcile:
        _retire_unobserved_creative_groups(db, library, set(observed_groups.values()), coverage)
    db.flush()
    return {"groups_synced": groups_synced, "members_synced": members_synced}


def _retire_unobserved_creative_groups(db: Session, library: Library, observed: set[str], coverage: ScanCoverage) -> None:
    unseen = []
    for group, item in db.execute(select(CatalogGroup, CatalogItem)
                                  .join(CatalogItem, CatalogItem.id == CatalogGroup.item_id)
                                  .where(CatalogGroup.library_id == library.id,
                                         CatalogGroup.group_kind.in_(CREATIVE_GROUP_KINDS))):
        if group.item_id not in observed and coverage.covers(json.loads(item.technical_json).get("boundary_path", "")):
            unseen.append(group.item_id)
    if unseen:
        db.execute(update(CatalogMembership).where(CatalogMembership.parent_item_id.in_(unseen),
                                                CatalogMembership.state != "missing").values(state="missing"))
        db.execute(update(CatalogProductChild).where(CatalogProductChild.parent_item_id.in_(unseen),
                                                    CatalogProductChild.state != "missing").values(state="missing"))
