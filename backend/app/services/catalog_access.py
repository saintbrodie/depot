"""Authorize each occurrence in its source context."""

from __future__ import annotations

import json
import os
from enum import StrEnum

from sqlalchemy import and_, case, exists, func, literal, or_, select
from sqlalchemy.orm import Session, aliased

from app.models.asset import Asset, AssetVersion
from app.models.catalog import CatalogItem, CatalogLibraryGrant, CatalogLibraryPolicy, CatalogOccurrence, CatalogRelationship
from app.models.library import Library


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


def occurrence_access(occurrence, operation: Operation):
    allowed = _operation_in_json(occurrence.allowed_operations_json, operation)
    if operation == Operation.EXPORT:
        return and_(occurrence.license_status == "known", allowed)
    legacy = occurrence.allowed_operations_json.is_(None)
    if operation == Operation.DOWNLOAD:
        legacy = and_(legacy, occurrence.license_status != "restricted")
    return or_(legacy, allowed)


def _library_case_sensitive_sql(library_model=Library):
    """Per-library case sensitivity from discovery_config_json, falling back to host OS default."""
    default_cs = 0 if os.name == "nt" else 1
    valid = func.json_valid(library_model.discovery_config_json) == 1
    extracted = case(
        (valid, func.json_extract(library_model.discovery_config_json, "$.case_sensitive")),
        else_=None,
    )
    return func.coalesce(extracted, default_cs) == 1


def _no_restricted_aliases(operation: Operation):
    """Keep rights when the same local path gains a different package boundary.

    Uses an uncorrelated fast-path guard plus separate B-Tree indexable exact,
    child-range, and AssetVersion alias checks (live SQL, zero permission caching).
    Always probes lowercase B-Tree indexes (`ix_assets_lib_rel_lower`,
    `ix_asset_versions_asset_rel_lower`) and refines exact case per-library.
    """
    occ_check = aliased(CatalogOccurrence)
    no_restricted_anywhere = ~exists(
        select(1).select_from(occ_check).where(
            occ_check.member_key == "",
            ~occurrence_access(occ_check, operation),
        )
    )

    container_lower = func.lower(Asset.relative_path)

    source_exact = aliased(Asset)
    occ_exact = aliased(CatalogOccurrence)
    lib_exact = aliased(Library)
    exact_alias = (
        select(1)
        .select_from(source_exact)
        .join(
            occ_exact,
            and_(occ_exact.container_asset_id == source_exact.id, occ_exact.member_key == ""),
        )
        .join(lib_exact, lib_exact.id == source_exact.library_id)
        .where(
            source_exact.library_id == Asset.library_id,
            func.lower(source_exact.relative_path) == container_lower,
            source_exact.id != Asset.id,
            ~occurrence_access(occ_exact, operation),
            or_(
                ~_library_case_sensitive_sql(lib_exact),
                source_exact.relative_path == Asset.relative_path,
            ),
        )
    )

    source_child = aliased(Asset)
    occ_child = aliased(CatalogOccurrence)
    lib_child = aliased(Library)
    # ASCII '0' == chr(ord('/') + 1), giving an exact B-Tree prefix range for container + "/..."
    child_alias = (
        select(1)
        .select_from(source_child)
        .join(
            occ_child,
            and_(occ_child.container_asset_id == source_child.id, occ_child.member_key == ""),
        )
        .join(lib_child, lib_child.id == source_child.library_id)
        .where(
            Asset.relative_path != "",
            source_child.library_id == Asset.library_id,
            func.lower(source_child.relative_path) >= container_lower + "/",
            func.lower(source_child.relative_path) < container_lower + "0",
            source_child.id != Asset.id,
            ~occurrence_access(occ_child, operation),
            or_(
                ~_library_case_sensitive_sql(lib_child),
                and_(
                    source_child.relative_path >= Asset.relative_path + "/",
                    source_child.relative_path < Asset.relative_path + "0",
                ),
            ),
        )
    )

    source_ver = aliased(Asset)
    occ_ver = aliased(CatalogOccurrence)
    lib_ver = aliased(Library)
    version = aliased(AssetVersion)
    version_alias = (
        select(1)
        .select_from(version)
        .where(
            version.asset_id == Asset.id,
            exists(
                select(1)
                .select_from(source_ver)
                .join(
                    occ_ver,
                    and_(occ_ver.container_asset_id == source_ver.id, occ_ver.member_key == ""),
                )
                .join(lib_ver, lib_ver.id == source_ver.library_id)
                .where(
                    source_ver.library_id == Asset.library_id,
                    func.lower(source_ver.relative_path) == func.lower(version.relative_path),
                    source_ver.id != Asset.id,
                    ~occurrence_access(occ_ver, operation),
                    or_(
                        ~_library_case_sensitive_sql(lib_ver),
                        source_ver.relative_path == version.relative_path,
                    ),
                )
                .correlate(Asset, version)
            ),
        )
    )

    return or_(
        no_restricted_anywhere,
        and_(~exists(exact_alias), ~exists(child_alias), ~exists(version_alias)),
    )


def relationship_allows(operation: Operation):
    allowed = CatalogRelationship.allowed_operations_json
    return or_(allowed.is_(None), _operation_in_json(allowed, operation))


def asset_access(user_id: str, operation: Operation = Operation.SEARCH, *, apply_discovery_policy: bool = True):
    """SQL predicate for a physical asset. Apply it before counting or paging."""
    occurrence = aliased(CatalogOccurrence)
    root = and_(occurrence.container_asset_id == Asset.id, occurrence.member_key == "")
    allowed = exists(select(1).where(root, occurrence_access(occurrence, operation)))
    if operation != Operation.EXPORT:
        allowed = or_(~exists(select(1).where(root)), allowed)
    discovery = _automatic_path_access() if apply_discovery_policy else literal(True)
    return and_(library_access(Asset.library_id, user_id, operation), allowed,
                _no_restricted_aliases(operation), discovery)


def _automatic_path_access():
    lib_check = aliased(Library)
    no_auto_libs = ~exists(select(1).select_from(lib_check).where(lib_check.library_type == "automatic"))
    config = case((func.json_valid(Library.discovery_config_json) == 1, Library.discovery_config_json), else_="{}")
    excluded = func.json_each(func.json_extract(config, "$.exclude_paths")).table_valued("value")
    is_cs = _library_case_sensitive_sql(Library)
    path_cs, blocked_cs = Asset.relative_path, excluded.c.value
    path_ci, blocked_ci = func.lower(Asset.relative_path), func.lower(excluded.c.value)
    cs_rules = or_(
        path_cs == blocked_cs,
        func.substr(path_cs, 1, func.length(blocked_cs) + 1) == blocked_cs + "/",
        func.substr(blocked_cs, 1, func.length(path_cs) + 1) == path_cs + "/",
    )
    ci_rules = or_(
        path_ci == blocked_ci,
        func.substr(path_ci, 1, func.length(blocked_ci) + 1) == blocked_ci + "/",
        func.substr(blocked_ci, 1, func.length(path_ci) + 1) == path_ci + "/",
    )
    matches = exists(
        select(1)
        .select_from(excluded)
        .where(case((is_cs, cs_rules), else_=ci_rules))
        .correlate(Asset, Library)
    )
    software = exists(select(1).where(
        CatalogItem.asset_id == Asset.id, CatalogItem.kind == "software",
    ).correlate(Asset))
    software_disabled = func.coalesce(func.json_extract(config, "$.allow_software"), 0) != 1
    return or_(
        no_auto_libs,
        ~exists(select(1).where(
            Library.id == Asset.library_id, Library.library_type == "automatic",
            or_(matches, and_(software_disabled, software)),
        ).correlate(Asset)),
    )


def visible_asset(db: Session, asset_id: str, user_id: str, operation: Operation = Operation.SEARCH) -> Asset | None:
    return db.scalar(select(Asset).where(Asset.id == asset_id, asset_access(user_id, operation)))


def intact_container_allowed(db: Session, asset_id: str, operation: Operation) -> bool:
    """Whole-container reads cannot bypass explicitly restricted embedded occurrences."""
    return db.scalar(select(CatalogOccurrence.id).where(
        CatalogOccurrence.container_asset_id == asset_id, CatalogOccurrence.member_key != "",
        ~occurrence_access(CatalogOccurrence, operation),
    ).limit(1)) is None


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
            occurrence_access(occurrence, operation),
            relationship_allows(operation),
        )
    ) is not None
