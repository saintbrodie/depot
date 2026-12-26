"""Restore a verified SQLite backup into an empty, stopped Depot destination."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.schema import (
    CatalogSchemaError,
    _expected_schema,
    _schema,
    catalog_lock,
    check_storage_separation,
)


def _verify_destination(connection: sqlite3.Connection, destination: Path) -> None:
    for root, unc in connection.execute("SELECT root_path, unc_path FROM libraries"):
        for path in (root, unc):
            if path:
                check_storage_separation(path, destination, destination.parent)


def _publish_backup(source: sqlite3.Connection, destination: Path) -> None:
    with catalog_lock(destination):
        for suffix in ("", "-wal", "-shm", "-journal"):
            target = destination.with_name(destination.name + suffix)
            if os.path.lexists(target):
                raise CatalogSchemaError("Restore requires an empty destination without SQLite sidecars.")

        with tempfile.NamedTemporaryFile(
            prefix=f".{destination.name}.", suffix=".restore", dir=destination.parent, delete=False,
        ) as temporary:
            staged = Path(temporary.name)
        try:
            with closing(sqlite3.connect(staged)) as copy:
                source.backup(copy)
                revisions = copy.execute("SELECT version_num FROM alembic_version").fetchall()
                if len(revisions) != 1 or _schema(copy.execute) != _expected_schema(revisions[0][0]):
                    raise CatalogSchemaError("Backup does not match a supported Depot catalog schema.")
                if (copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                        or copy.execute("PRAGMA foreign_key_check").fetchone() is not None):
                    raise CatalogSchemaError("Backup integrity verification failed.")
                _verify_destination(copy, destination)
                copy.execute("PRAGMA journal_mode=DELETE")
            with staged.open("r+b") as snapshot:
                os.fsync(snapshot.fileno())
            # Publish atomically without replacing a file created outside Depot's lock.
            os.link(staged, destination)
        finally:
            staged.unlink(missing_ok=True)


def restore(backup: Path, destination: Path) -> None:
    destination = destination.absolute()
    if destination.resolve() != destination:
        raise CatalogSchemaError("The restore destination cannot be redirected.")
    with closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        # Begin a read transaction so the preflight and backup refer to the same catalog snapshot.
        source.execute("BEGIN")
        _verify_destination(source, destination)
        _publish_backup(source, destination)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        restore(args.backup, args.destination)
    except (CatalogSchemaError, OSError, sqlite3.Error) as error:
        print(f"Depot restore refused: {error}", file=sys.stderr)
        return 1
    print(f"Restored verified Depot catalog to {args.destination}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
