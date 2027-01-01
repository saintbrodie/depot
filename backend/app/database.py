"""SQLAlchemy 2.0 database engine, session management, and SQLite PRAGMAs."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Generator
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings
from app.core.file_lock import FileLockBusy, exclusive_file_lock


class Base(DeclarativeBase):
    pass


class _CatalogConnection(sqlite3.Connection):
    """Keep writes and their automatic WAL checkpoints under one cross-process lease."""

    def __init__(self, database, *args, **kwargs):
        super().__init__(database, *args, **kwargs)
        self._write_lease = None
        self._write_lock_path = None
        if database not in ("", ":memory:"):
            catalog = Path(database).resolve()
            self._write_lock_path = catalog.with_name(catalog.name + ".depot-write-lock")

    def acquire_writer(self) -> None:
        if self._write_lock_path is None or self._write_lease is not None:
            return
        lease = exclusive_file_lock(self._write_lock_path, wait_seconds=15)
        try:
            lease.__enter__()
        except FileLockBusy as exc:
            raise sqlite3.OperationalError("Another Depot catalog writer did not finish in time") from exc
        self._write_lease = lease

    def release_writer(self) -> None:
        if self._write_lease is not None:
            lease, self._write_lease = self._write_lease, None
            lease.__exit__(None, None, None)

    def commit(self) -> None:
        try:
            super().commit()
        finally:
            if not self.in_transaction:
                self.release_writer()

    def rollback(self) -> None:
        try:
            super().rollback()
        finally:
            if not self.in_transaction:
                self.release_writer()

    def close(self) -> None:
        try:
            super().close()
        finally:
            self.release_writer()


_READ_ONLY_SQL = re.compile(r"\s*(?:SELECT|EXPLAIN)\b", re.IGNORECASE)


def _before_catalog_statement(connection, _cursor, statement, _params, context, _many):
    compiled = context.compiled.statement if context.compiled is not None else None
    if not getattr(compiled, "is_select", False) and not _READ_ONLY_SQL.match(statement):
        connection.connection.driver_connection.acquire_writer()


def _after_catalog_statement(connection, _cursor, _statement, _params, _context, _many):
    driver = connection.connection.driver_connection
    if not driver.in_transaction:
        driver.release_writer()


def _release_on_statement_error(context):
    connection = context.connection
    if connection is not None and not context.is_disconnect:
        driver = connection.connection.driver_connection
        if not driver.in_transaction:
            driver.release_writer()


def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: Any) -> None:
    from app.services.scope_rules import scope_visible
    from app.services.source_evidence import is_public_reference

    dbapi_connection.create_function("depot_scope_visible", 2, scope_visible, deterministic=True)
    dbapi_connection.create_function("depot_casefold", 1, str.casefold, deterministic=True)
    dbapi_connection.create_function("depot_public_reference", 1, is_public_reference, deterministic=True)
    cursor = dbapi_connection.cursor()
    if cursor.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        dbapi_connection.acquire_writer()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.fetchone()
        finally:
            dbapi_connection.release_writer()
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=15000")
    cursor.execute("PRAGMA temp_store=MEMORY")
    # Each pooled reader keeps its own page cache and mapping.
    cursor.execute("PRAGMA cache_size=-32768")
    cursor.execute("PRAGMA mmap_size=134217728")
    cursor.execute("PRAGMA journal_size_limit=67108864")
    cursor.close()


_engine = None
_SessionLocal = None


def _make_engine(url: str):
    if not url.startswith("sqlite"):
        return create_engine(url, future=True)
    engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 15, "factory": _CatalogConnection})
    event.listen(engine, "connect", _configure_sqlite_connection)
    event.listen(engine, "before_cursor_execute", _before_catalog_statement)
    event.listen(engine, "after_cursor_execute", _after_catalog_statement)
    event.listen(engine, "handle_error", _release_on_statement_error)
    return engine


def get_engine():
    global _engine
    if _engine is None:
        _engine = _make_engine(get_settings().resolved_database_url)
    return _engine


def get_session_factory():
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            class_=Session,
        )
    return _SessionLocal


def reset_engine_for_tests(database_url: str) -> None:
    """Rebind the global engine and session factory (used by automated tests)."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = _make_engine(database_url)
    _SessionLocal = sessionmaker(
        bind=_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        class_=Session,
    )


def get_db() -> Generator[Session, None, None]:
    factory = get_session_factory()
    db = factory()
    try:
        yield db
    finally:
        db.close()
