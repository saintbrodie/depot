"""Select a read-only discovery handler for all catalog entry points."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.models.library import Library
from app.services.discovery import discover_unreal
from app.services.handler_contracts import (
    AssetHandler, CoverageGap, DiscoveryRequest, DiscoveryResult, ReadOnlyLibrary, ScanCoverage, ScanStatus,
)
from app.services.schema import CatalogSchemaError, check_storage_separation
from app.services.photography import PhotographyHandler


class UnrealDiscoveryHandler(AssetHandler):
    revision = "1"

    def __init__(self, handler_id: str, options: dict[str, Any], max_items: int | None):
        self.handler_id = handler_id
        self.options = options
        self.max_items = max_items

    def discover(self, reader: ReadOnlyLibrary, request: DiscoveryRequest) -> DiscoveryResult:
        reader.resolve_path(request.subtree)
        return discover_unreal(
            reader.configured_root, request, config_override=self.options, max_items=self.max_items,
        )

    def discover_one(self, reader: ReadOnlyLibrary, request: DiscoveryRequest, relative_path: str) -> DiscoveryResult:
        return discover_unreal(
            reader.configured_root, request, config_override=self.options, target=relative_path,
        )


def library_reader(library_id: str, root: str, subtree: str = "", *, policy: str | None = None) -> ReadOnlyLibrary:
    settings = get_settings()
    candidate = Path(root)
    if not candidate.is_absolute():
        raise PathSecurityError("A library needs an explicit absolute source root.")
    actual = candidate.resolve()
    # Include the local database when it is configured outside DEPOT_DATA_DIR.
    from sqlalchemy.engine import make_url

    db_path = make_url(settings.resolved_database_url).database
    check_storage_separation(str(actual), Path(db_path) if db_path else settings.db_file, settings.data_path)
    return ReadOnlyLibrary(library_id, actual, subtree, policy if policy and '"scope_version"' in policy else None)


def observe_library(
    library: Library,
    request: DiscoveryRequest,
    *,
    root: str | None = None,
    options: dict[str, Any] | None = None,
    max_items: int | None = None,
    target: str | None = None,
) -> DiscoveryResult:
    """Use the same package boundary logic for scans, previews, reindex and relocation."""
    config = options if options is not None else json.loads(library.discovery_config_json or "{}")
    handler = UnrealDiscoveryHandler(
        "unreal" if library.library_type == "unreal" else "legacy",
        config,
        max_items,
    )
    try:
        reader = library_reader(library.id, root if root is not None else library.root_path, request.subtree)
        if library.library_type == "automatic":
            from app.services.automatic_discovery import AutomaticDiscoveryHandler

            automatic = AutomaticDiscoveryHandler(config, max_items)
            if target is None:
                return automatic.discover(reader, request)
            return automatic.discover_one(reader, request, target)
        if library.library_type == "photography":
            photos = PhotographyHandler(max_items)
            if target is None:
                return photos.discover(reader, request)
            return photos.discover_one(reader, request, normalize_relative_path(target))
        if library.library_type == "mixed":
            if target is None:
                return _observe_mixed(handler, reader, request, max_items)
            target = normalize_relative_path(target)
            unreal = handler.discover_one(reader, request, target)
            if unreal.assets and _unreal_package(unreal.assets[0]):
                return unreal
            if not unreal.coverage.covers(target):
                return unreal
            return PhotographyHandler(max_items).discover_one(reader, request, target)
        if target is None:
            return handler.discover(reader, request)
        return handler.discover_one(reader, request, normalize_relative_path(target))
    except (OSError, PathSecurityError, ValueError, CatalogSchemaError) as error:
        code = ScanStatus.OFFLINE if isinstance(error, FileNotFoundError) else ScanStatus.FAILED
        return DiscoveryResult((), ScanCoverage(code, request.subtree, (CoverageGap(request.subtree, code.value),)),
                               ("Unable to inspect the selected library location.",))


def _unreal_package(asset) -> bool:
    return asset.package_format in {"uproject", "uplugin", "vaultcache", "zip", "7z", "rar", "mixed"} or (
        asset.package_format.startswith("multipart_")
        or asset.technical_metadata.get("discovery_reason") in {"ue_content", "payload_wrapper", "shortcut_wrapper"}
    )


def _observe_mixed(
    unreal: UnrealDiscoveryHandler, reader: ReadOnlyLibrary, request: DiscoveryRequest, max_items: int | None,
) -> DiscoveryResult:
    first = unreal.discover(reader, request)
    packages = tuple(replace(asset, handler_id="unreal") for asset in first.assets if _unreal_package(asset))
    if max_items is not None and len(packages) >= max_items:
        coverage = replace(first.coverage, status=ScanStatus.PARTIAL,
                           gaps=(*first.coverage.gaps, CoverageGap(request.subtree, "sample_limit")))
        return DiscoveryResult(packages, coverage, first.warnings)
    if first.coverage.status in {ScanStatus.CANCELLED, ScanStatus.OFFLINE, ScanStatus.FAILED}:
        return DiscoveryResult(packages, first.coverage, first.warnings)
    photos = PhotographyHandler(
        None if max_items is None else max_items - len(packages),
        excluded_packages=tuple(asset.relative_path for asset in packages),
    ).discover(reader, request)
    status = photos.coverage.status if first.coverage.can_reconcile else first.coverage.status
    if photos.coverage.status == ScanStatus.CANCELLED:
        status = ScanStatus.CANCELLED
    coverage = ScanCoverage(
        status, request.subtree, (*first.coverage.gaps, *photos.coverage.gaps),
        exclusions=(*first.coverage.exclusions, *(
            exclusion for exclusion in photos.coverage.exclusions if exclusion.reason != "handled_as_package"
        )),
    )
    return DiscoveryResult(packages + photos.assets, coverage, first.warnings + photos.warnings)
