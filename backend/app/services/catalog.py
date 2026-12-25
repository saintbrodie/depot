"""Keep legacy physical asset identity and source policy distinct from discovery."""

from __future__ import annotations

import json
import os
from collections import defaultdict
from collections.abc import Iterable
from pathlib import PurePosixPath
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.models.asset import Asset
from app.models.catalog import CatalogApplication, CatalogItem, CatalogOccurrence, CatalogRelationship
from app.models.library import Library
from app.services.handler_contracts import RelationshipObservation, ScanCoverage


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
        db.add(
            CatalogOccurrence(
                id=asset.id,
                item_id=asset.id,
                container_asset_id=asset.id,
                source_revision=asset.content_fingerprint or "",
            )
        )
        if handler == "unreal":
            db.add(CatalogApplication(item_id=asset.id, application="unreal", version="", evidence="Unreal discovery"))
        if applications:
            evidence = "Automatic format classification"
            for name in dict.fromkeys(applications):
                if not (name == "unreal" and handler == "unreal"):
                    db.add(CatalogApplication(item_id=asset.id, application=name, version="", evidence=evidence))
        return

    item = db.get(CatalogItem, asset.id)
    if item is None:
        item = CatalogItem(id=asset.id, asset_id=asset.id, library_id=library.id)
        db.add(item)
    item.kind = kind
    item.format = asset.package_format
    item.handler_id = handler
    item.handler_revision = handler_revision
    item.capability_json = cap_json

    occurrence = db.get(CatalogOccurrence, asset.id)
    if occurrence is None:
        # A separate flush preserves FK order with mapped tables using the independent catalog registry.
        db.flush()
        occurrence = CatalogOccurrence(id=asset.id, item_id=asset.id, container_asset_id=asset.id)
        db.add(occurrence)
    occurrence.source_revision = asset.content_fingerprint or ""
    if handler == "unreal" and db.get(CatalogApplication, (asset.id, "unreal", "")) is None:
        db.add(CatalogApplication(item_id=asset.id, application="unreal", version="", evidence="Unreal discovery"))
    if applications is not None:
        observed = db.scalars(select(CatalogApplication).where(
            CatalogApplication.item_id == asset.id, CatalogApplication.version == "",
        )).all()
        by_application = {application.application: application for application in observed}
        evidence = "Automatic format classification"
        for name, link in by_application.items():
            if name not in applications and link.evidence == evidence:
                db.delete(link)
        for name in applications:
            if name not in by_application and not (name == "unreal" and handler == "unreal"):
                db.add(CatalogApplication(item_id=asset.id, application=name, version="", evidence=evidence))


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
) -> None:
    """Index bounded standalone ZIP entries as independently searchable L1 components."""
    if asset.package_format != "zip" or not asset.relative_path.lower().endswith(".zip"):
        return
    if coverage is not None and not coverage.covers(asset.relative_path):
        return
    from app.services.creative_formats import classify_file, software_extension
    from app.services.folder_delivery import BundleError, readonly_source_opener
    from app.services.handlers import library_reader
    from app.services.schema import CatalogSchemaError
    from app.services.zip_members import inspect_zip

    try:
        path = library_reader(library.id, library.root_path).resolve_path(asset.relative_path)
        with open(path, "rb", opener=readonly_source_opener) as source:
            members = inspect_zip(source, asset.id)
    except (BundleError, OSError, PathSecurityError, CatalogSchemaError):
        return

    all_member_names = {member.name for member in members}
    observed_keys: set[str] = set()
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
    for member, classification in filtered_members:
        observed_keys.add(member.name)
        item = existing_items.get(member.id)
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
        item.technical_json = json.dumps({
            "member_name": member.name, "size_bytes": member.size, "crc": member.crc,
            "confidence": classification.confidence, "evidence": classification.evidence,
        })
    db.flush()

    # Pass 2: upsert all CatalogOccurrences and CatalogApplications in one batch.
    evidence = "ZIP member extension classification"
    for member, classification in filtered_members:
        occurrence = existing_occs.get(member.id) or db.get(CatalogOccurrence, member.id)
        source_revision = f"{asset.content_fingerprint}:{member.crc}:{member.size}"
        if occurrence is None:
            occurrence = CatalogOccurrence(
                id=member.id, item_id=member.id, container_asset_id=asset.id,
                member_key=member.name, source_revision=source_revision,
            )
            db.add(occurrence)
        else:
            occurrence.item_id = member.id
            occurrence.member_key = member.name
            occurrence.source_revision = source_revision

        by_app = existing_apps_by_item.get(member.id, {})
        for name, link in by_app.items():
            if name not in classification.applications and link.evidence == evidence:
                db.delete(link)
        for name in classification.applications:
            if name not in by_app:
                db.add(CatalogApplication(item_id=member.id, application=name, version="", evidence=evidence))

    # Phase 1A: Only remove prior ZIP member records on complete coverage when the member
    # is genuinely absent from the archive (never on incomplete or software-filtered inspection).
    if coverage is not None and coverage.can_reconcile and coverage.covers(asset.relative_path):
        for occurrence in existing_occs.values():
            if occurrence.member_key not in all_member_names:
                item = db.get(CatalogItem, occurrence.item_id)
                db.delete(occurrence)
                if item is not None and item.asset_id is None:
                    db.delete(item)
    db.flush()
