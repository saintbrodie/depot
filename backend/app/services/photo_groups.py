"""Persist independently reviewable photo relationships and shared organization."""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import asdict
from pathlib import PurePosixPath
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from app.core.path_guard import resolve_library_case_sensitivity
from app.models.asset import Asset
from app.models.catalog import CatalogGroup, CatalogItem, CatalogMembership, CatalogOccurrence, CatalogRelationship
from app.models.library import Library
from app.models.photography import PhotoGroup, PhotoLink
from app.services.catalog import sync_legacy_mapping
from app.services.catalog_access import Operation, asset_access, relationship_allows
from app.services.handler_contracts import RelationshipObservation, ScanCoverage

ORIGINAL_ROLES = ("original", "camera_jpeg")


def _capture_key(path: str, *, case_sensitive: bool | None = None) -> str:
    cs = (os.name != "nt") if case_sensitive is None else case_sensitive
    file = PurePosixPath(path)
    key = str(file.with_name(file.stem.casefold()))
    return key if cs else key.casefold()


def _group_id(library_id: str, path: str, *, case_sensitive: bool | None = None) -> str:
    return str(uuid5(NAMESPACE_URL, f"depot:photo:{library_id}:{_capture_key(path, case_sensitive=case_sensitive)}"))


def _ensure_group(db: Session, library: Library, path: str, *, case_sensitive: bool | None = None) -> PhotoGroup:
    key = _capture_key(path, case_sensitive=case_sensitive)
    group_id = _group_id(library.id, path, case_sensitive=case_sensitive)
    group = db.get(PhotoGroup, group_id)
    if group is not None:
        if db.get(CatalogGroup, group_id) is None:
            db.add(CatalogGroup(
                item_id=group_id, library_id=library.id, group_kind="photo_group", boundary_key=group.capture_key,
            ))
            sync_legacy_mapping(db, "photo_group", group_id, group_id)
            db.flush()
        return group
    db.add(CatalogItem(id=group_id, library_id=library.id, kind="photo_group", format="",
                       handler_id="photography", handler_revision="1"))
    db.flush()
    folder = str(PurePosixPath(path).parent)
    group = PhotoGroup(id=group_id, library_id=library.id, folder="" if folder == "." else folder, capture_key=key)
    db.add(group)
    db.add(CatalogGroup(
        item_id=group_id, library_id=library.id, group_kind="photo_group", boundary_key=key,
    ))
    sync_legacy_mapping(db, "photo_group", group_id, group_id)
    db.flush()
    return group


def _set_link(
    db: Session, group: PhotoGroup, asset: Asset, *, role: str, method: str, evidence: str,
    evidence_revision: str, confidence: float, decision: str, anchor: Asset | None = None,
) -> tuple[str, str, str]:
    key = (group.id, asset.id, role)
    current = db.get(PhotoLink, key)
    relation_id = str(uuid5(NAMESPACE_URL, f"depot:photo-link:{group.id}:{asset.id}:{role}:{evidence_revision}"))
    relation = db.get(CatalogRelationship, relation_id)
    if relation is None:
        reviewed = role != "original" and db.scalar(select(CatalogRelationship.id).where(
            CatalogRelationship.parent_id == group.id, CatalogRelationship.occurrence_id == asset.id,
            CatalogRelationship.role == role, CatalogRelationship.reviewed_by.is_not(None),
        ).limit(1))
        if reviewed:
            decision = "suggested"
            evidence = f"Source evidence changed after review. {evidence}"
        relation = CatalogRelationship(
            id=relation_id, parent_id=group.id, occurrence_id=asset.id,
            role=role, method=method, evidence=evidence, evidence_revision=evidence_revision,
            confidence=confidence, decision=decision,
        )
        db.add(relation)
        db.flush()
    source_revision = asset.content_fingerprint
    parent = anchor or asset
    occ = db.scalar(
        select(CatalogOccurrence).where(CatalogOccurrence.container_asset_id == asset.id, CatalogOccurrence.member_key == "").limit(1)
    )
    anchor_occ = db.scalar(
        select(CatalogOccurrence).where(CatalogOccurrence.container_asset_id == parent.id, CatalogOccurrence.member_key == "").limit(1)
    )
    occ_id = occ.id if occ is not None else asset.id
    anchor_occ_id = anchor_occ.id if anchor_occ is not None else parent.id
    if current is None:
        db.add(PhotoLink(
            group_id=group.id, occurrence_id=occ_id, role=role,
            relationship_id=relation.id, source_revision=source_revision, anchor_id=anchor_occ_id,
            anchor_revision=parent.content_fingerprint,
        ))
    else:
        current.relationship_id = relation.id
        current.source_revision = source_revision
        current.anchor_id = anchor_occ_id
        current.anchor_revision = parent.content_fingerprint
    # Mirror into generalized catalog_memberships (Phase 2A/2B)
    mem_state = "active" if relation.decision == "accepted" else ("ignored" if relation.decision == "rejected" else "suggested")
    mem = db.get(CatalogMembership, (group.id, occ_id, role))
    if mem is None:
        db.add(CatalogMembership(
            parent_item_id=group.id,
            occurrence_id=occ_id,
            role=role,
            relationship_id=relation.id,
            state=mem_state,
            source_revision=source_revision,
            anchor_occurrence_id=anchor_occ_id,
            anchor_revision=parent.content_fingerprint,
        ))
    else:
        mem.relationship_id = relation.id
        mem.state = mem_state
        mem.source_revision = source_revision
        mem.anchor_occurrence_id = anchor_occ_id
        mem.anchor_revision = parent.content_fingerprint
    return key


def sync_photo_groups(
    db: Session, library: Library, relationships: tuple[RelationshipObservation, ...], coverage: ScanCoverage,
) -> None:
    if not coverage.can_reconcile:
        return
    seen: set[tuple[str, str, str]] = set()
    paths = {path for link in relationships for path in (link.parent_key, link.child_key)}
    # Directory scope and primary file IDs remain independent of discovery order.
    assets = {
        asset.relative_path: asset
        for asset in db.scalars(select(Asset).where(Asset.library_id == library.id, Asset.relative_path.in_(paths)))
    }
    cs = resolve_library_case_sensitivity(library.discovery_config_json)
    for observation in relationships:
        parent = assets.get(observation.parent_key)
        child = assets.get(observation.child_key)
        if not parent or not child or parent.id == child.id or not (
            coverage.covers(parent.relative_path) and coverage.covers(child.relative_path)
        ):
            continue
        group = _ensure_group(db, library, parent.relative_path, case_sensitive=cs)
        original_key = (group.id, parent.id, "original")
        if original_key not in seen:
            seen.add(_set_link(
                db, group, parent, role="original", method="file_identity", evidence="Observed original",
                evidence_revision=parent.content_fingerprint, confidence=1.0, decision="accepted",
            ))
        values = asdict(observation)
        for name in ("parent_key", "child_key"):
            del values[name]
        values["evidence_revision"] = values.pop("revision")
        seen.add(_set_link(db, group, child, anchor=parent, **values))

    db.flush()
    previous = db.execute(
        select(PhotoLink, Asset.relative_path, Asset.availability_status, CatalogRelationship.decision)
        .join(PhotoGroup, PhotoGroup.id == PhotoLink.group_id)
        .join(CatalogOccurrence, CatalogOccurrence.id == PhotoLink.occurrence_id)
        .join(CatalogRelationship, CatalogRelationship.id == PhotoLink.relationship_id)
        .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
        .where(PhotoGroup.library_id == library.id)
    ).all()
    groups_seen = {key[0] for key in seen}
    surviving = Counter(
        row.group_id for row, _path, availability, decision in previous
        if row.role in ORIGINAL_ROLES and availability == "available" and decision == "accepted"
    )
    for row, path, availability, decision in previous:
        key = (row.group_id, row.occurrence_id, row.role)
        if key in seen or not coverage.covers(path):
            continue
        # Retain a surviving original when its partner disappears on a healthy scan.
        if (
            row.group_id not in groups_seen and surviving[row.group_id] == 1
            and row.role in ORIGINAL_ROLES and availability == "available" and decision == "accepted"
        ):
            group = db.get(PhotoGroup, row.group_id)
            asset = db.get(Asset, row.occurrence_id)
            if asset and group and _capture_key(path, case_sensitive=cs) == group.capture_key and row.source_revision == asset.content_fingerprint:
                _set_link(db, group, asset, role=row.role, method="file_identity", evidence="Observed original",
                          evidence_revision=asset.content_fingerprint, confidence=1.0, decision="accepted")
                continue
        db.delete(row)


def photo_membership(viewer_id: str, roles: tuple[str, ...] = ORIGINAL_ROLES):
    """Select eligible members. Pending and stale observations never join a group."""
    anchor = aliased(CatalogOccurrence)
    visible = select(Asset.id).where(asset_access(viewer_id)).correlate(None)
    return (
        select(Asset.id.label("asset_id"), PhotoLink.group_id.label("group_id"), PhotoLink.role.label("role"))
        .join(CatalogOccurrence, CatalogOccurrence.container_asset_id == Asset.id)
        .join(PhotoLink, PhotoLink.occurrence_id == CatalogOccurrence.id)
        .join(anchor, anchor.id == PhotoLink.anchor_id)
        .join(CatalogRelationship, CatalogRelationship.id == PhotoLink.relationship_id)
        .where(
            CatalogOccurrence.member_key == "", PhotoLink.role.in_(roles),
            CatalogRelationship.decision == "accepted", PhotoLink.source_revision == CatalogOccurrence.source_revision,
            PhotoLink.anchor_revision == anchor.source_revision,
            anchor.container_asset_id.in_(visible),
            Asset.availability_status != "missing", asset_access(viewer_id), relationship_allows(Operation.SEARCH),
        )
    )
