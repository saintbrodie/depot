"""Authorize each occurrence in its source context."""

from __future__ import annotations

import json
from enum import StrEnum

from sqlalchemy import and_, case, exists, func, literal, or_, select
from sqlalchemy.orm import Session, aliased

from app.models.asset import Asset
from app.models.catalog import CatalogItem, CatalogLibraryGrant, CatalogLibraryPolicy, CatalogOccurrence, CatalogRelationship


class Operation(StrEnum):
    SEARCH = "search"
    PREVIEW = "preview"
    DOWNLOAD = "download"
    EXPORT = "export"
    ADMIN = "admin"


def token_operations(raw: str | None) -> frozenset[str]:
    try:
        scopes = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return frozenset()
    if not isinstance(scopes, list) or any(not isinstance(scope, str) for scope in scopes):
        return frozenset()
    valid = set(scopes) & set(Operation)
    if "read" in scopes:
        valid.update((Operation.SEARCH, Operation.PREVIEW))
    return frozenset(valid)


def library_access(library_id, user_id: str, operation: Operation = Operation.SEARCH):
    """A legacy library has no allowlist. A restricted library requires its own grant."""
    policy = exists(select(1).where(CatalogLibraryPolicy.library_id == library_id))
    grant = exists(select(1).where(
        CatalogLibraryGrant.library_id == library_id,
        CatalogLibraryGrant.user_id == user_id,
        CatalogLibraryGrant.operation == operation.value,
    ))
    return or_(~policy, grant)


def _operation_in_json(column, operation: Operation):
    # In SQLite, json_each also accepts scalars and objects. Only allow a JSON array.
    valid_array = case((func.json_valid(column) == 1, func.json_type(column) == "array"), else_=False)
    entries = func.json_each(case((valid_array, column), else_="[]")).table_valued("value")
    return exists(select(1).select_from(entries).where(entries.c.value == operation.value))


def _occurrence_access(occurrence, operation: Operation):
    allowed = _operation_in_json(occurrence.allowed_operations_json, operation)
    if operation == Operation.EXPORT:
        return and_(occurrence.license_status == "known", allowed)
    return or_(occurrence.allowed_operations_json.is_(None), allowed)


def asset_access(user_id: str, operation: Operation = Operation.SEARCH):
    """SQL predicate for a physical asset. Apply it before counting or paging."""
    occurrence = aliased(CatalogOccurrence)
    root = and_(occurrence.container_asset_id == Asset.id, occurrence.member_key == "")
    allowed = exists(select(1).where(root, _occurrence_access(occurrence, operation)))
    if operation != Operation.EXPORT:
        allowed = or_(~exists(select(1).where(root)), allowed)
    return and_(library_access(Asset.library_id, user_id, operation), allowed)


def visible_asset(db: Session, asset_id: str, user_id: str, operation: Operation = Operation.SEARCH) -> Asset | None:
    return db.scalar(select(Asset).where(Asset.id == asset_id, asset_access(user_id, operation)))


def relationship_access(db: Session, relationship_id: str, user_id: str, operation: Operation) -> bool:
    """A link must never borrow grants from another context or an identical copy."""
    rel = CatalogRelationship
    occurrence = CatalogOccurrence
    parent = db.scalar(select(CatalogItem).join(rel, rel.parent_id == CatalogItem.id).where(rel.id == relationship_id))
    if parent is None:
        return False
    if parent.asset_id is not None and visible_asset(db, parent.asset_id, user_id, operation) is None:
        return False
    return db.scalar(
        select(rel.id)
        .join(occurrence, rel.occurrence_id == occurrence.id)
        .join(Asset, occurrence.container_asset_id == Asset.id)
        .where(
            rel.id == relationship_id,
            rel.decision == "accepted",
            library_access(literal(parent.library_id), user_id, operation),
            asset_access(user_id, operation),
            _occurrence_access(occurrence, operation),
            or_(rel.allowed_operations_json.is_(None), _operation_in_json(rel.allowed_operations_json, operation)),
        )
    ) is not None
