"""Short-lived, principal-bound incremental listings for the admin folder picker."""
from __future__ import annotations

import os
import secrets
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from app.config import get_settings


class ListingChanged(ValueError):
    pass


@dataclass
class Listing:
    root: Path
    principal: str
    revision: tuple
    entries: os.ScandirIterator
    expires: float = 0


_lock = threading.Lock()
_open: dict[str, Listing] = {}


def _revision(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_mtime_ns


def list_page(target: Path, principal: str, cursor: str | None, limit: int):
    root = target.resolve(strict=True)
    state_dir = get_settings().data_path.resolve()
    if root.is_relative_to(state_dir):
        raise PermissionError("Application storage is unavailable.")
    now = time.monotonic()
    with _lock:
        for key, old in list(_open.items()):
            if old.expires <= now:
                _open.pop(key).entries.close()
        if cursor:
            listing = _open.get(cursor)
            if not listing or listing.root != root or listing.principal != principal:
                raise ListingChanged("The listing expired. Refresh this folder.")
            del _open[cursor]
        else:
            listing = None
    revision = _revision(root)
    if listing is None:
        listing = Listing(root, principal, revision, os.scandir(root))
    retained = False
    try:
        if listing.revision != revision:
            raise ListingChanged("The folder changed. Refresh this folder.")
        page, errors, more = [], False, True
        for _ in range(max(256, limit * 4)):
            entry = next(listing.entries, None)
            if entry is None:
                more = False
                break
            try:
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
                if os.name == "nt" and entry.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                if Path(entry.path) == state_dir:
                    continue
                page.append({"name": entry.name, "path": entry.path})
            except OSError:
                errors = True
            if len(page) == limit:
                break
        if _revision(root) != revision:
            raise ListingChanged("The folder changed. Refresh this folder.")
        token = None
        if more:
            token = secrets.token_urlsafe(24)
            listing.expires = time.monotonic() + 90
            with _lock:
                if len(_open) >= 32:
                    oldest = min(_open, key=lambda key: _open[key].expires)
                    _open.pop(oldest).entries.close()
                _open[token] = listing
            retained = True
        return {"current_path": str(root), "parent_path": str(root.parent) if root != root.parent else "",
                "entries": sorted(page, key=lambda entry: entry["name"].casefold()),
                "next_cursor": token, "truncated": more, "partial": more or errors, "entry_errors": errors}
    finally:
        if not retained:
            listing.entries.close()
