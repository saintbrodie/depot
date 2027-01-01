"""Versioned folder selection shared by read-only traversal, coverage and SQLite."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache

from app.core.path_guard import normalize_relative_path
from app.services.creative_formats import software_extension


def prefixes(path: str):
    while path:
        yield path
        path = path.rpartition("/")[0]


def _paths(values, sensitive: bool) -> tuple[str, ...]:
    if not isinstance(values, list) or len(values) > 2000:
        raise ValueError("Choose up to 1,000 folders per rule set.")
    by_key = {}
    for value in values:
        if not isinstance(value, str) or len(value) > 1024:
            raise ValueError("Each folder rule must be a relative path of up to 1,024 characters.")
        path = normalize_relative_path(value)
        if not path:
            raise ValueError("Choose a folder below the connection root.")
        key = path if sensitive else path.casefold()
        if key in by_key and by_key[key] != path:
            raise ValueError("Folder rules have an ambiguous case collision.")
        by_key[key] = path
    result = tuple(by_key[key] for key in sorted(by_key) if not any(
        prefix in by_key for prefix in prefixes(key.rpartition("/")[0])
    ))
    if len(result) > 1000:
        raise ValueError("Choose up to 1,000 folders per rule set.")
    return result


@dataclass(frozen=True, slots=True)
class ScopeRules:
    mode: str
    includes: tuple[str, ...]
    excludes: tuple[str, ...]
    sensitive: bool
    include_keys: frozenset
    exclude_keys: frozenset
    ancestors: frozenset
    excluded_ancestors: frozenset
    runtime: bool
    software: bool
    extra_names: tuple[str, ...]
    skipped_names: frozenset

    @classmethod
    def parse(cls, config: dict) -> ScopeRules:
        if type(config.get("scope_version")) is not int or config["scope_version"] != 2:
            raise ValueError("Unsupported folder scope version.")
        mode = config.get("selection_mode")
        if mode not in ("selected", "all"):
            raise ValueError("Choose all folders or only selected folders.")
        sensitive = config.get("case_sensitive")
        if sensitive is None:
            sensitive = os.name != "nt"
        if not isinstance(sensitive, bool):
            raise ValueError("case_sensitive must be a boolean.")
        includes = _paths(config.get("include_paths", []), sensitive)
        excludes = _paths(config.get("exclude_paths", []), sensitive)
        if (mode == "selected") != bool(includes):
            raise ValueError("Only selected mode requires one or more included folders.")
        def keys(paths):
            return frozenset(p if sensitive else p.casefold() for p in paths)
        def ancestors(paths):
            return frozenset(p for k in paths for p in prefixes(k.rpartition("/")[0]))
        inc, exc = keys(includes), keys(excludes)
        from app.services.discovery import DEFAULT_RUNTIME_EXCLUDE_NAMES

        runtime = config.get("exclude_runtime_dirs", True)
        software = config.get("allow_software", False)
        if not isinstance(runtime, bool) or not isinstance(software, bool):
            raise ValueError("Software and runtime folder options must be boolean.")
        names = config.get("exclude_dir_names", [])
        if not isinstance(names, list) or any(not isinstance(n, str) for n in names):
            raise ValueError("Excluded folder names must be text.")
        names = [n.strip() for n in names]
        skipped = frozenset(n.casefold() for n in (*names, *(DEFAULT_RUNTIME_EXCLUDE_NAMES if runtime else ())))
        rules = cls(mode, includes, excludes, sensitive, inc, exc, ancestors(inc), ancestors(exc),
                    runtime, software, tuple(names), skipped)
        if includes and not any(rules.decision(path) == "eligible" for path in includes):
            raise ValueError("Select at least one folder outside the exclusions.")
        return rules

    def decision(self, path: str) -> str:
        from app.services.discovery import DEFAULT_DISCOVERY_CONFIG, _is_ignored

        if any(_is_ignored(part, DEFAULT_DISCOVERY_CONFIG) or part.casefold() in self.skipped_names
               or (not self.software and software_extension(part))
               for part in path.split("/")):
            return "skip"
        key = path if self.sensitive else path.casefold()
        if any(p in self.exclude_keys for p in prefixes(key)):
            return "skip"
        if self.mode == "all" or any(p in self.include_keys for p in prefixes(key)):
            return "eligible"
        return "traverse" if not key or key in self.ancestors else "skip"

    def contains_exclusion(self, path: str) -> bool:
        key = path if self.sensitive else path.casefold()
        return key in self.excluded_ancestors or (not key and bool(self.excludes))

    def config(self):
        return {"scope_version": 2, "selection_mode": self.mode, "include_paths": list(self.includes),
                "exclude_paths": list(self.excludes), "case_sensitive": self.sensitive, "allow_software": self.software,
                "exclude_runtime_dirs": self.runtime, "exclude_dir_names": list(self.extra_names)}


@lru_cache(maxsize=32)
def compiled_scope(raw: str) -> ScopeRules:
    return ScopeRules.parse(json.loads(raw))


@lru_cache(maxsize=16)
def _path_filter(raw: str):
    scope = compiled_scope(raw)

    @lru_cache(maxsize=4096)
    def visible(path: str):
        return scope.decision(path) == "eligible" and not scope.contains_exclusion(path)

    return visible


def scope_visible(raw: str, path: str) -> bool:
    try:
        return _path_filter(raw)(path)
    except (ValueError, TypeError, AttributeError):
        return False
