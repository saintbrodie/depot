"""Plan disjoint connection scopes from root identities without walking source trees."""

from __future__ import annotations

import hmac
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path, PurePath, PureWindowsPath
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.path_guard import PathSecurityError, detect_windows_unc, normalize_relative_path
from app.models.catalog import CatalogLibraryPolicy
from app.models.library import Library
from app.services.automatic_discovery import AutomaticOptions
from app.services.catalog_access import library_access
from app.services.scope_rules import prefixes


class ScopeChanged(ValueError):
    pass


class Reservation(NamedTuple):
    id: str
    name: str
    root: str
    unc: str | None
    mode: str
    config: str
    enabled: bool
    visible: bool
    policy_revision: str | None = None


def topology(db: Session, actor: str) -> tuple[Reservation, ...]:
    policy_revision = select(CatalogLibraryPolicy.revision).where(
        CatalogLibraryPolicy.library_id == Library.id
    ).correlate(Library).scalar_subquery()
    return tuple(Reservation(*row) for row in db.execute(select(
        Library.id, Library.name, Library.root_path, Library.unc_path, Library.library_type,
        Library.discovery_config_json, Library.enabled, library_access(Library.id, actor), policy_revision,
    ).order_by(Library.id)))


def lock_topology(db: Session, actor: str, expected: tuple) -> None:
    db.rollback()
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    if topology(db, actor) != expected:
        raise ScopeChanged("Connections changed during review.")


def relative(path: PurePath, parent: PurePath, sensitive: bool) -> str | None:
    parts, prefix = path.parts, parent.parts
    if not sensitive:
        parts = tuple(p.lower() for p in parts)
        prefix = tuple(p.lower() for p in prefix)
    if parts[:len(prefix)] == prefix:
        return "/".join(path.parts[len(prefix):])
    return None


@dataclass(frozen=True)
class Root:
    paths: tuple[PurePath, ...]
    file_id: tuple[int, int] | None
    unverified: PurePath | None


def identify(source: str, unc: str | None) -> Root:
    path = Path(source)
    aliases = [path]
    try:
        resolved = path.resolve()
        aliases.append(resolved)
        stat = resolved.stat()
        file_id = (stat.st_dev, stat.st_ino) if stat.st_ino else None
    except (OSError, RuntimeError):
        file_id = None
    mapped = detect_windows_unc(str(path))
    if mapped:
        aliases.append(PureWindowsPath(mapped))
    hint = PureWindowsPath(unc) if unc else None
    if hint and hint.is_absolute() and hint.as_posix().startswith("//") and any(
        relative(hint, known, False) == "" for known in aliases
    ):
        hint = None
    return Root(tuple({str(p): p for p in aliases}.values()), file_id, hint)


def _nearest(paths: list[str], sensitive: bool) -> list[str]:
    kept, keys = [], set()
    for path in sorted(paths, key=lambda p: (p.count("/"), p.lower(), p)):
        key = path if sensitive else path.casefold()
        if not any(p in keys for p in prefixes(key)):
            kept.append(path)
            keys.add(key)
    return kept


def resolve_scope(candidate: Root, kind: str, config: dict, connections: list) -> dict:
    """Only identities resolved by the host can establish ownership."""
    sensitive = config.get("case_sensitive", os.name != "nt")
    conflicts, managed, warnings = [], {}, []
    if candidate.unverified:
        conflicts.append({"code": "unresolved_alias", "message": "The host could not verify the alternate UNC path."})
    if os.name != "nt":
        warnings.append("Separate mount paths may refer to the same storage. Review manual exclusions for shared mounts.")
    for row, owner in connections:
        previous = json.loads(row.config or "{}")
        owner_sensitive = previous.get("case_sensitive", os.name != "nt")
        # An unverified historical mapping reserves its possible overlap but cannot authorize one.
        if owner.unverified and any(relative(path, owner.unverified, False) is not None
                                    or relative(owner.unverified, path, False) is not None for path in candidate.paths):
            conflicts.append({"code": "unresolved_alias", "message": "Verify the existing storage mapping."})
        children = {r for c in candidate.paths for p in owner.paths if (r := relative(p, c, sensitive)) is not None}
        parents = {r for c in candidate.paths for p in owner.paths if (r := relative(c, p, owner_sensitive)) is not None}
        same_file = candidate.file_id is not None and candidate.file_id == owner.file_id
        if not (children or parents or same_file):
            continue
        if not row.visible:
            conflicts.append({"code": "reserved_scope", "message": "An unavailable connection reserves this location."})
        elif same_file or "" in children or "" in parents:
            conflicts.append({"code": "duplicate_root", "message": f"View or edit the existing connection {row.name}.",
                              "library_id": row.id})
        elif parents:
            if row.mode != "automatic" or not all(AutomaticOptions.from_config(previous).excludes(r) for r in parents):
                conflicts.append({"code": "owned_by_parent", "message": f"Review the folder exclusions in {row.name}.",
                                  "library_id": row.id})
        elif kind != "automatic":
            conflicts.append({"code": "managed_child", "message": "This discovery mode cannot skip a managed child."})
        else:
            for r in children:
                managed[r] = {"relative_path": r, "reason": "managed_child", "display_name": row.name, "library_id": row.id}
            if not row.enabled or owner.file_id is None:
                warnings.append(f"{row.name} retains its folder reservation while disabled or unavailable.")
    boundaries = _nearest(list(managed), sensitive)
    effective = dict(config)
    if kind == "automatic":
        paths = _nearest([*config.get("exclude_paths", []), *boundaries], sensitive)
        try:
            representable = all(len(p) <= 1024 and normalize_relative_path(p) == p for p in paths)
        except PathSecurityError:
            representable = False
        limit = 1000 if config.get("scope_version") == 2 else 64
        if len(paths) > limit or not representable:
            conflicts.append({"code": "scope_limit", "message": "Use a nearer shared exclusion or choose a smaller root."})
        effective["exclude_paths"] = paths
    return {"can_apply": not conflicts, "managed_exclusions": [managed[p] for p in boundaries],
            "effective_discovery_config": effective, "conflicts": conflicts, "warnings": warnings}


def scope_review(db: Session, actor: str, source: str, unc: str | None, kind: str, config: dict, omit: str | None = None):
    state = topology(db, actor)
    candidate = identify(source, unc)
    connections = [(row, identify(row.root, row.unc)) for row in state if row.id != omit]
    report = resolve_scope(candidate, kind, config, connections)
    identities = [[list(map(str, root.paths)), root.file_id] for root in [candidate, *(r for _, r in connections)]]
    return state, report, identities


def confirmation(binding: dict, timestamp: int | None = None) -> str:
    stamp = int(time.time()) if timestamp is None else timestamp
    payload = json.dumps(["connect-library-v1", stamp, binding], sort_keys=True).encode()
    digest = hmac.digest(get_settings().secret_key.encode(), payload, "sha256").hex()
    return f"{stamp}.{digest}"


def confirmed(token: str, binding: dict) -> bool:
    stamp = token.partition(".")[0]
    return (token.isascii() and stamp.isdecimal() and len(stamp) <= 12 and
            0 <= time.time() - int(stamp) <= 900 and hmac.compare_digest(token, confirmation(binding, int(stamp))))
