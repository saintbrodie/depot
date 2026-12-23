"""Select a read-only discovery handler for all catalog entry points."""

from __future__ import annotations

import json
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


def library_reader(library_id: str, root: str, subtree: str = "") -> ReadOnlyLibrary:
    settings = get_settings()
    candidate = Path(root)
    if not candidate.is_absolute():
        raise PathSecurityError("A library needs an explicit absolute source root.")
    actual = candidate.resolve()
    # Include the local database when it is configured outside DEPOT_DATA_DIR.
    from sqlalchemy.engine import make_url

    db_path = make_url(settings.resolved_database_url).database
    check_storage_separation(str(actual), Path(db_path) if db_path else settings.db_file, settings.data_path)
    return ReadOnlyLibrary(library_id, actual, subtree)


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
    handler = UnrealDiscoveryHandler(
        "unreal" if library.library_type == "unreal" else "legacy",
        options if options is not None else json.loads(library.discovery_config_json or "{}"),
        max_items,
    )
    try:
        reader = library_reader(library.id, root if root is not None else library.root_path, request.subtree)
        if target is None:
            return handler.discover(reader, request)
        return handler.discover_one(reader, request, normalize_relative_path(target))
    except (OSError, PathSecurityError, ValueError, CatalogSchemaError) as error:
        code = ScanStatus.OFFLINE if isinstance(error, FileNotFoundError) else ScanStatus.FAILED
        return DiscoveryResult((), ScanCoverage(code, request.subtree, (CoverageGap(request.subtree, code.value),)),
                               ("Unable to inspect the selected library location.",))
