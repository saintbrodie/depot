"""Authorize each occurrence in its source context."""

from __future__ import annotations

import hashlib
import json
import os
from enum import StrEnum
from functools import lru_cache
from pathlib import PurePosixPath

from sqlalchemy import and_, case, column, exists, func, literal, or_, select, table, text, tuple_
from sqlalchemy.orm import Session, aliased

from app.models.asset import Asset, AssetPreview, AssetVersion
from app.models.catalog import CatalogGroup, CatalogItem, CatalogLibraryGrant, CatalogLibraryPolicy, CatalogOccurrence, CatalogRelationship
from app.models.library import Library
from app.models.photography import PhotoLink
from app.services.discovery import MULTIPART_CONT_RE, RAR_PART_CONT_RE
from app.services.playback import PLAYBACK_PROFILE, PLAYBACK_VARIANTS, is_playback_preview
from app.services.scope_rules import scope_visible


class Operation(StrEnum):
    SEARCH = "search"
    PREVIEW = "preview"
    DOWNLOAD = "download"
    EXPORT = "export"
    ADMIN = "admin"
    ANALYZE = "analyze"


def scope_revision(library_id):
    history = table("library_scope_history", column("library_id"), column("id"))
    return select(func.max(history.c.id)).where(history.c.library_id == library_id).correlate_except(history).scalar_subquery()


def permission_revision(
    db: Session, user_id: str, library_id: str | None, operations: frozenset[str],
    member_ids: tuple[str, ...] | None = None, *, include_library_metadata: bool = False,
    include_photo_permissions: bool = False,
) -> str:
    """Bind a continuation to the live policy inputs for its scope."""
    digest = hashlib.sha256(json.dumps([user_id, sorted(operations)]).encode("utf-8"))
    grants = select(CatalogLibraryGrant.library_id, CatalogLibraryGrant.operation).where(
        CatalogLibraryGrant.user_id == user_id,
    ).order_by(CatalogLibraryGrant.library_id, CatalogLibraryGrant.operation)
    policies = select(CatalogLibraryPolicy.library_id, CatalogLibraryPolicy.revision).order_by(
        CatalogLibraryPolicy.library_id,
    )
    scopes = select(Library.id, Library.library_type, Library.discovery_config_json, scope_revision(Library.id)).where(
        library_access(Library.id, user_id),
    ).order_by(Library.id)
    overrides = select(
        CatalogOccurrence.id, CatalogOccurrence.container_asset_id, CatalogOccurrence.member_key,
        CatalogOccurrence.allowed_operations_json,
        CatalogOccurrence.license_status, CatalogOccurrence.policy_revision,
    ).where(or_(
        CatalogOccurrence.allowed_operations_json.is_not(None), CatalogOccurrence.license_status == "restricted",
    )).order_by(CatalogOccurrence.id)
    # Catalog navigation facets also count the other visible libraries.
    if include_library_metadata:
        scopes = scopes.add_columns(Library.name, Library.health_status)
    scoped_ids = member_ids if member_ids is not None else (
        (library_id,) if library_id and not include_library_metadata else None
    )
    if scoped_ids is not None:
        scopes = scopes.where(Library.id.in_(scoped_ids))
        grants = grants.where(CatalogLibraryGrant.library_id.in_(scoped_ids))
        policies = policies.where(CatalogLibraryPolicy.library_id.in_(scoped_ids))
        overrides = overrides.where(select(1).where(
            Asset.id == CatalogOccurrence.container_asset_id, Asset.library_id.in_(scoped_ids),
        ).exists())
    queries = [grants, policies, overrides, scopes]
    if include_photo_permissions:
        queries.append(select(
            CatalogRelationship.id, CatalogRelationship.allowed_operations_json,
        ).join(PhotoLink, PhotoLink.relationship_id == CatalogRelationship.id).where(
            CatalogRelationship.allowed_operations_json.is_not(None),
        ).order_by(CatalogRelationship.id))
    for query in queries:
        for row in db.execute(query):
            digest.update(json.dumps(tuple(row), separators=(",", ":")).encode("utf-8"))
            digest.update(b"\0")
        digest.update(b"\1")
    return digest.hexdigest() if include_library_metadata else digest.hexdigest()[:16]


def token_operations(raw: str | None) -> frozenset[str]:
    try:
        scopes = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return frozenset()
    if not isinstance(scopes, list) or any(not isinstance(scope, str) for scope in scopes):
        return frozenset()
    valid = (set(scopes) & set(Operation)) - {Operation.ANALYZE}
    if "read" in scopes:
        valid.update((Operation.SEARCH, Operation.PREVIEW))
    return frozenset(valid)


def library_access(library_id, user_id: str, operation: Operation = Operation.SEARCH):
    """A legacy library has no allowlist. A restricted library requires its own grant."""
    no_policies = ~exists(select(1).select_from(CatalogLibraryPolicy))
    policy = exists(select(1).where(CatalogLibraryPolicy.library_id == library_id))
    grant = exists(select(1).where(
        CatalogLibraryGrant.library_id == library_id,
        CatalogLibraryGrant.user_id == user_id,
        CatalogLibraryGrant.operation == operation.value,
    ))
    return or_(no_policies, ~policy, grant)


def _operation_in_json(column, operation: Operation):
    # In SQLite, json_each also accepts scalars and objects. Only allow a JSON array.
    valid_array = case((func.json_valid(column) == 1, func.json_type(column) == "array"), else_=False)
    entries = func.json_each(case((valid_array, column), else_="[]")).table_valued("value")
    return exists(select(1).select_from(entries).where(entries.c.value == operation.value))


def occurrence_access(occurrence, operation: Operation):
    allowed = _operation_in_json(occurrence.allowed_operations_json, operation)
    legacy = occurrence.allowed_operations_json.is_(None)
    if operation == Operation.EXPORT:
        return and_(occurrence.license_status == "known", allowed)
    if operation == Operation.ANALYZE:
        return and_(occurrence.license_status != "restricted", or_(legacy, allowed))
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


def _alias_denials(operation: Operation):
    """B-Tree indexable exact, child-range, and AssetVersion alias checks (live SQL)."""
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

    return exact_alias, child_alias, version_alias


def _no_restricted_aliases(operation: Operation):
    """Keep rights when the same local path gains a different package boundary."""
    occ_check = aliased(CatalogOccurrence)
    no_restricted_anywhere = ~exists(
        select(1).select_from(occ_check).where(
            occ_check.member_key == "",
            ~occurrence_access(occ_check, operation),
        )
    )
    exact_alias, child_alias, version_alias = _alias_denials(operation)
    return or_(
        no_restricted_anywhere,
        and_(~exists(exact_alias), ~exists(child_alias), ~exists(version_alias)),
    )


def relationship_allows(operation: Operation):
    allowed = CatalogRelationship.allowed_operations_json
    return or_(allowed.is_(None), _operation_in_json(allowed, operation))


@lru_cache(maxsize=len(Operation))
def _occurrence_and_alias_access(operation: Operation):
    """Live SQL check for direct root occurrence rights plus restricted-alias protection."""
    occurrence = aliased(CatalogOccurrence)
    root = and_(occurrence.container_asset_id == Asset.id, occurrence.member_key == "")
    allowed = exists(select(1).where(root, occurrence_access(occurrence, operation)))
    if operation == Operation.EXPORT:
        return and_(allowed, _no_restricted_aliases(operation))

    occ_check = aliased(CatalogOccurrence)
    no_restricted_anywhere = ~exists(
        select(1).select_from(occ_check).where(
            occ_check.member_key == "",
            ~occurrence_access(occ_check, operation),
        )
    )
    direct_ok = or_(~exists(select(1).where(root)), allowed)
    exact_alias, child_alias, version_alias = _alias_denials(operation)
    # A denied child always blocks intact container delivery/export and ungrouped directory wrappers.
    # For CatalogGroup products whose contents are mediated individually via CatalogMembership,
    # search/preview of the authorized parent card remains allowed while restricted children stay hidden.
    if operation in (Operation.DOWNLOAD, Operation.EXPORT):
        alias_ok = and_(~exists(exact_alias), ~exists(child_alias), ~exists(version_alias))
    else:
        grouped_product = exists(
            select(1)
            .select_from(CatalogGroup)
            .join(CatalogItem, CatalogItem.id == CatalogGroup.item_id)
            .where(CatalogItem.asset_id == Asset.id)
            .correlate(Asset)
        )
        alias_ok = and_(~exists(exact_alias), ~exists(version_alias), or_(~exists(child_alias), grouped_product))
    return or_(
        no_restricted_anywhere,
        and_(direct_ok, alias_ok),
    )


@lru_cache(maxsize=128)
def asset_access(user_id: str, operation: Operation = Operation.SEARCH, *, apply_discovery_policy: bool = True):
    """SQL predicate for a physical asset. Apply it before counting or paging."""
    discovery = discovery_path_access() if apply_discovery_policy else literal(True)
    return and_(
        library_access(Asset.library_id, user_id, operation),
        _occurrence_and_alias_access(operation),
        discovery,
    )


@lru_cache(maxsize=1)
def _denied_search_ids():
    """Drive the bulk-search exclusion query from denied occurrences and their ancestors."""
    source = aliased(Asset)
    candidate = aliased(Asset)
    denied = select(source.id, source.library_id, source.relative_path.label("path"),
                    _library_case_sensitive_sql().label("sensitive")).select_from(CatalogOccurrence).join(
        source, source.id == CatalogOccurrence.container_asset_id
    ).join(Library, Library.id == source.library_id).where(
        CatalogOccurrence.member_key == "", ~occurrence_access(CatalogOccurrence, Operation.SEARCH),
    ).correlate(None).cte().prefix_with("MATERIALIZED")

    def same_path(column, path, sensitive):
        return and_(func.lower(column) == func.lower(path), or_(~sensitive, column == path))

    # Keep the small denied set on the driving side so SQLite can use the
    # expression indexes for each path instead of scanning assets and versions.
    aliases = select(candidate.id).select_from(denied).outerjoin(candidate, and_(
        candidate.library_id == denied.c.library_id,
        same_path(candidate.relative_path, denied.c.path, denied.c.sensitive),
    )).correlate(None)
    versions = select(candidate.id).select_from(denied).outerjoin(AssetVersion, same_path(
        AssetVersion.relative_path, denied.c.path, denied.c.sensitive,
    )).outerjoin(candidate, and_(candidate.id == AssetVersion.asset_id, candidate.library_id == denied.c.library_id,
                                 candidate.id != denied.c.id)).correlate(None)

    slash = func.instr(denied.c.path, "/")
    parents = select(denied.c.library_id, denied.c.sensitive, func.substr(denied.c.path, 1, slash - 1).label("path"),
                     func.substr(denied.c.path, slash + 1).label("rest")).where(slash > 0).cte(recursive=True)
    next_slash = func.instr(parents.c.rest, "/")
    parents = parents.union_all(select(
        parents.c.library_id, parents.c.sensitive,
        parents.c.path + literal("/") + func.substr(parents.c.rest, 1, next_slash - 1),
        func.substr(parents.c.rest, next_slash + 1),
    ).where(next_slash > 0))
    grouped = select(CatalogItem.asset_id).join(CatalogGroup, CatalogGroup.item_id == CatalogItem.id).where(
        CatalogItem.asset_id.is_not(None)).correlate(None)
    wrappers = select(candidate.id).select_from(parents).outerjoin(candidate, and_(
        candidate.library_id == parents.c.library_id, candidate.relative_path != "",
        same_path(candidate.relative_path, parents.c.path, parents.c.sensitive),
        candidate.id.not_in(grouped),
    )).correlate(None)
    denied_ids = select(denied.c.id).union(aliases, versions, wrappers).cte().prefix_with("MATERIALIZED")
    return select(denied_ids.c.id).where(denied_ids.c.id.is_not(None))


@lru_cache(maxsize=128)
def bulk_search_access(user_id: str):
    """Live SQL equivalent to the point search check for scans of many catalog rows."""
    return and_(library_access(Asset.library_id, user_id), discovery_path_access(),
                Asset.id.not_in(_denied_search_ids()))


def refresh_scope_projection(db: Session, library: Library) -> None:
    policy = library.discovery_config_json or "{}"
    if library.library_type != "automatic" or '"scope_version"' not in policy:
        return
    db.flush()
    db.execute(text("""
        INSERT INTO library_scope_visibility (asset_id, library_id, scope_revision, visible)
        SELECT a.id, a.library_id, (SELECT COALESCE(MAX(id), 0) FROM library_scope_history WHERE library_id = :lib),
            depot_scope_visible(:policy, a.relative_path)
            AND (:software OR NOT EXISTS (
                SELECT 1 FROM catalog_items i WHERE i.asset_id = a.id AND i.kind = 'software'
            ))
        FROM assets a WHERE a.library_id = :lib AND NOT EXISTS (
            SELECT 1 FROM library_scope_visibility cache WHERE cache.asset_id = a.id
        )
    """), {"lib": library.id, "policy": policy, "software": json.loads(policy).get("allow_software") is True})


@lru_cache(maxsize=1)
def discovery_path_access():
    lib_check = aliased(Library)
    ci_sw = aliased(CatalogItem)
    cache = table("library_scope_visibility", column("asset_id"), column("library_id"), column("visible"))
    lib_check_cfg = case(
        (func.json_valid(lib_check.discovery_config_json) == 1, lib_check.discovery_config_json),
        else_="{}",
    )
    # Both counts use library indexes. An up-to-date projection allows one
    # uncorrelated lookup of denied IDs for the entire result set.
    source_count = select(func.count()).select_from(Asset).where(
        Asset.library_id == lib_check.id).correlate(lib_check).scalar_subquery()
    cached_count = select(func.count()).select_from(cache).where(
        cache.c.library_id == lib_check.id).correlate(lib_check).scalar_subquery()
    legacy_filters = or_(
        func.json_array_length(lib_check_cfg, "$.exclude_paths") > 0,
        and_(
            func.coalesce(func.json_extract(lib_check_cfg, "$.allow_software"), 0) != 1,
            exists(select(1).select_from(ci_sw).where(ci_sw.kind == "software")),
        ),
    )
    no_live_filters = ~exists(
        select(1)
        .select_from(lib_check)
        .where(
            lib_check.library_type == "automatic",
            case((func.json_type(lib_check_cfg, "$.scope_version").is_not(None), source_count != cached_count),
                 else_=legacy_filters),
        )
    )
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
    software = exists(
        select(1).where(CatalogItem.asset_id == Asset.id, CatalogItem.kind == "software").correlate(Asset)
    )
    software_disabled = func.coalesce(func.json_extract(config, "$.allow_software"), 0) != 1
    projected = select(cache.c.visible).where(cache.c.asset_id == Asset.id).correlate(Asset).scalar_subquery()
    live = ~exists(
        select(1)
        .where(
            Library.id == Asset.library_id,
            Library.library_type == "automatic",
            or_(case((func.json_type(config, "$.scope_version").is_not(None),
                      func.depot_scope_visible(config, Asset.relative_path) == 0), else_=matches),
                and_(software_disabled, software)),
        )
        .correlate(Asset)
    )
    denied = select(cache.c.asset_id).where(cache.c.visible == 0)
    return and_(Asset.id.not_in(denied), or_(no_live_filters, func.coalesce(projected, live) == 1))


def visible_asset(db: Session, asset_id: str, user_id: str, operation: Operation = Operation.SEARCH) -> Asset | None:
    return db.scalar(select(Asset).where(Asset.id == asset_id, asset_access(user_id, operation)))


def preview_source(db: Session, preview: AssetPreview, parent: Asset | None) -> tuple[Asset | None, str | None]:
    """Resolve a companion against the live catalog, including older parent-bound preview rows."""
    occurrence = db.get(CatalogOccurrence, preview.input_occurrence_id) if preview.input_occurrence_id else None
    if preview.input_occurrence_id and occurrence is None:
        return None, None
    if parent is not None and preview.source_relative_path and preview.source_relative_path != parent.relative_path:
        source = db.scalar(select(Asset).where(
            Asset.library_id == parent.library_id, Asset.relative_path == preview.source_relative_path,
        ))
        if source is not None:
            return source, occurrence.id if occurrence is not None else None
    if occurrence is not None:
        return db.get(Asset, occurrence.container_asset_id), occurrence.id
    return parent, None


def preview_allowed(db: Session, preview: AssetPreview, parent: Asset | None, user_id: str) -> bool:
    if preview.state in ("stale", "revoked"):
        return False
    if parent is not None and preview.source_relative_path:
        policy = parent.library.discovery_config_json
        if policy and '"scope_version"' in policy and not scope_visible(policy, preview.source_relative_path):
            return False
    if preview.media_type in {"audio", "video"} and not is_playback_preview(preview):
        return False
    if preview.origin == "zip_artwork":
        return (
            parent is not None and preview.source_revision == parent.content_fingerprint
            and intact_container_allowed(db, parent.id, Operation.PREVIEW)
        )
    # Direct derivatives have already passed the parent's PREVIEW check in the calling projection.
    if parent is not None and not preview.input_occurrence_id and not preview.source_relative_path:
        return True
    source, occurrence_id = preview_source(db, preview, parent)
    if source is None:
        return False
    if parent is None or source.id != parent.id:
        if visible_asset(db, source.id, user_id, Operation.PREVIEW) is None:
            return False
    if occurrence_id:
        return db.scalar(select(CatalogOccurrence.id).where(
            CatalogOccurrence.id == occurrence_id, occurrence_access(CatalogOccurrence, Operation.PREVIEW),
        )) is not None
    return True


def ready_preview_access(user_id: str):
    """Match cached previews with the same source and occurrence checks as delivery."""
    p = AssetPreview
    companion = aliased(Asset)
    occurrence = aliased(CatalogOccurrence)
    companion_id = select(companion.id).where(
        companion.library_id == Asset.library_id, companion.relative_path == p.source_relative_path,
        p.source_relative_path != Asset.relative_path,
    ).correlate(Asset, p).scalar_subquery()
    occurrence_asset = select(occurrence.container_asset_id).where(
        occurrence.id == p.input_occurrence_id,
    ).correlate(p).scalar_subquery()
    source_id = func.coalesce(companion_id, occurrence_asset, Asset.id)
    permitted = select(Asset.id).where(asset_access(user_id, Operation.PREVIEW)).correlate(None)
    scoped_out = select(1).where(
        Library.id == Asset.library_id, Library.discovery_config_json.contains('"scope_version"'),
        func.depot_scope_visible(Library.discovery_config_json, p.source_relative_path) == 0,
    ).correlate(Asset, p).exists()
    input_allowed = select(1).where(
        occurrence.id == p.input_occurrence_id, occurrence_access(occurrence, Operation.PREVIEW),
    ).correlate(p).exists()
    intact = ~select(1).where(
        CatalogOccurrence.container_asset_id == Asset.id, CatalogOccurrence.member_key != "",
        ~occurrence_access(CatalogOccurrence, Operation.PREVIEW),
    ).correlate(Asset).exists()
    valid_media = or_(
        p.media_type.not_in(("audio", "video")),
        and_(p.profile == PLAYBACK_PROFILE, p.cached_filename != "", p.input_occurrence_id != "",
             p.source_revision != "", tuple_(p.origin, p.media_type, p.mime_type).in_(PLAYBACK_VARIANTS)),
    )
    return and_(
        asset_access(user_id, Operation.PREVIEW),
        select(1).where(
            p.asset_id == Asset.id, p.state == "ready", p.cached_filename.is_not(None), valid_media,
            or_(p.source_relative_path.is_(None), p.source_relative_path == "", ~scoped_out),
            case((p.origin == "zip_artwork", and_(p.source_revision == Asset.content_fingerprint, intact)),
                 else_=and_(or_(source_id == Asset.id, source_id.in_(permitted)),
                            or_(p.input_occurrence_id.is_(None), p.input_occurrence_id == "", input_allowed))),
        ).correlate(Asset).exists(),
    )


def source_analysis_access():
    """Check source restrictions when the library permits analysis."""
    return and_(discovery_path_access(), exists(select(1).where(
        CatalogOccurrence.container_asset_id == Asset.id,
        CatalogOccurrence.member_key == "",
        occurrence_access(CatalogOccurrence, Operation.ANALYZE),
    )))


def intact_container_allowed(db: Session, asset_id: str, operation: Operation) -> bool:
    """Whole-container reads cannot bypass explicitly restricted embedded occurrences."""
    return db.scalar(select(CatalogOccurrence.id).where(
        CatalogOccurrence.container_asset_id == asset_id, CatalogOccurrence.member_key != "",
        ~occurrence_access(CatalogOccurrence, operation),
    ).limit(1)) is None


def check_download_eligibility(
    db: Session,
    asset: Asset,
    version: AssetVersion | None = None,
) -> tuple[bool, str | None, int]:
    """Centralized Phase 1B fail-closed delivery guard shared by every download/detail/context route.

    Refuses:
    - Legacy image_sequence representative downloads (single frame standing in for a multi-frame set).
    - Multipart archive single-part downloads (part 1 standing in for the whole multi-part set).
    - Restricted intact containers (denied descendant occurrence).
    """
    if not intact_container_allowed(db, asset.id, Operation.DOWNLOAD):
        return False, "Asset not found", 404

    item = db.get(CatalogItem, asset.id)
    try:
        tech = json.loads(asset.technical_metadata_json or "{}")
    except (TypeError, ValueError):
        tech = {}
    if not isinstance(tech, dict):
        tech = {}
    seq_meta = tech.get("sequence") if isinstance(tech.get("sequence"), dict) else None
    is_sequence = (
        (item is not None and item.kind == "image_sequence")
        or tech.get("discovery_reason") == "image_sequence"
        or seq_meta is not None
    )
    if is_sequence:
        frame_count = int((seq_meta or {}).get("frame_count") or asset.file_count or 0)
        if frame_count != 1:
            return (
                False,
                "Image sequence set delivery is unavailable; downloading a single representative frame for a multi-frame set is disabled.",
                422,
            )

    effective_version = version
    if effective_version is None and asset.versions:
        effective_version = next((v for v in asset.versions if v.is_primary), None) or asset.versions[0]

    part_paths: list[str] = []
    if effective_version is not None:
        try:
            raw_parts = json.loads(effective_version.part_paths_json or "[]")
            if isinstance(raw_parts, list):
                part_paths = [str(p) for p in raw_parts if p]
        except (TypeError, ValueError):
            part_paths = []
    effective_format = (
        (effective_version.package_format if effective_version is not None else None)
        or asset.package_format
        or ""
    ).casefold()
    filename = PurePosixPath(effective_version.relative_path if effective_version else asset.relative_path).name
    if (len(part_paths) > 1 or effective_format.startswith("multipart_")
            or MULTIPART_CONT_RE.fullmatch(filename) or RAR_PART_CONT_RE.fullmatch(filename)):
        return (
            False,
            "Multipart archive set delivery is unavailable; returning only part 1 for a multi-part set is disabled.",
            422,
        )

    return True, None, 200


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
