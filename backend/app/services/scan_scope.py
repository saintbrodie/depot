"""Read-only validation shared by connection reviews and scoped scan workers."""
import hashlib
import json
import os

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.models.asset import Asset
from app.models.catalog import CatalogItem
from app.models.library import Library
from app.services.automatic_discovery import AutomaticOptions
from app.services.handlers import library_reader
from app.services.scope_rules import ScopeRules


def validate_folder_rules(source: str, config: dict, db: Session | None = None, library_id: str | None = None) -> list:
    if config.get("scope_version") != 2:
        return []
    reader = library_reader("", source)
    identities = []
    options = AutomaticOptions.from_config(config)
    from app.services.platform_adapters import is_native_package_folder

    selected = set(options.scope.includes)
    ancestors = {}
    for rule in (*options.scope.includes, *options.scope.excludes):
        if rule in selected and options.scope.decision(rule) == "skip":
            continue
        parts = rule.split("/")
        if any(is_native_package_folder(part) for part in (reader.configured_root.name, *parts[:-1])):
            raise ValueError("Select the complete native package folder.")
        for index, part in enumerate(parts):
            parent = "/".join(parts[:index])
            ancestors.setdefault(parent, set()).add(part.casefold())
    if ancestors and db is not None and library_id:
        native = select(Asset.relative_path).join(CatalogItem, CatalogItem.asset_id == Asset.id).where(
            Asset.library_id == library_id, CatalogItem.handler_id == "unreal",
            Asset.package_format.in_(("uproject", "uplugin", "vaultcache", "extracted_folder")),
        )
        parent_keys = {p if options.scope.sensitive else p.casefold() for p in ancestors}
        if any((p if options.scope.sensitive else p.casefold()) in parent_keys for p in db.scalars(native)):
            raise ValueError("Select the complete native package folder.")
    for parent, next_names in ancestors.items():
        # Inspect only immediate names on explicit rule ancestry. Never follow a peer or open its payload.
        try:
            with os.scandir(reader.resolve_path(parent)) as entries:
                seen = set()
                markers = set()
                for entry in entries:
                    name = entry.name.casefold()
                    if name in {"data", "manifest", "assets", "projectsettings"}:
                        markers.add(name)
                    if (name.endswith((".uproject", ".uplugin")) or name == "project.godot"
                            or {"data", "manifest"} <= markers or {"assets", "projectsettings"} <= markers):
                        raise ValueError("Select the complete native package folder.")
                    if not options.scope.sensitive and name in next_names:
                        if name in seen:
                            raise ValueError("Folder rules have an ambiguous case collision.")
                        seen.add(name)
        except FileNotFoundError:
            continue
        except (OSError, PathSecurityError) as exc:
            raise ValueError("Choose accessible folders without links.") from exc
    for rule in (*options.scope.includes, *options.scope.excludes):
        if rule in selected and options.scope.decision(rule) == "skip":
            continue
        try:
            folder = reader.resolve_path(rule)
            info = folder.stat()
        except FileNotFoundError:
            if rule in options.scope.excludes:
                continue  # Explicit reservations can outlive their source.
            raise ValueError("A selected folder is unavailable.")
        except (OSError, PathSecurityError) as exc:
            raise ValueError("Choose accessible folders without links.") from exc
        if rule in selected and not folder.is_dir():
            raise ValueError("Select a folder.")
        identities.append([rule, info.st_dev, info.st_ino])
    return identities


def scoped_scan(db: Session, library: Library, requested: str) -> tuple[str, str]:
    """Bind a subtree request to its saved scope, physical folder and mount."""
    path = normalize_relative_path(requested)
    if not path:
        raise ValueError("Choose a folder below the connection root.")
    config = json.loads(library.discovery_config_json or "{}")
    rules = ScopeRules.parse({"scope_version": 2, "selection_mode": "all", **config})
    if rules.decision(path) != "eligible":
        raise ValueError("The folder is outside the connection's scan scope.")
    inspected = {**config, "scope_version": 2, "selection_mode": "selected", "include_paths": [path],
                 "exclude_paths": []}
    folders = validate_folder_rules(library.root_path, inspected, db, library.id)
    reader = library_reader(library.id, library.root_path)
    root = reader.configured_root.stat()
    marker = None
    if sentinel := config.get("mount_sentinel"):
        info = reader.resolve_path(sentinel).stat()
        marker = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    state = [library.id, library.root_path, library.library_type, config, root.st_dev, root.st_ino, marker, folders]
    return path, hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()

