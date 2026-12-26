"""Coalesced API token activity, independent of authorization."""

from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from logging import getLogger
from threading import Event, Lock, Thread
from weakref import WeakKeyDictionary

from sqlalchemy import Engine, bindparam, or_, update
from sqlalchemy.exc import SQLAlchemyError

from app.models.user import ApiToken

_INTERVAL_SECONDS = 60
_MAX_PENDING = 4096
_lock = Lock()
_pending: WeakKeyDictionary[Engine, OrderedDict[str, datetime]] = WeakKeyDictionary()
_logger = getLogger(__name__)


def record_token_activity(engine: Engine, token: ApiToken, observed_at: datetime) -> None:
    last_use = token.last_used_at
    if last_use is not None:
        last_use = last_use.replace(tzinfo=timezone.utc) if last_use.tzinfo is None else last_use
        if observed_at - last_use < timedelta(seconds=_INTERVAL_SECONDS):
            return
    with _lock:
        pending = _pending.setdefault(engine, OrderedDict())
        pending[token.id] = max(observed_at, pending.get(token.id, observed_at))
        pending.move_to_end(token.id)
        if len(pending) > _MAX_PENDING:
            pending.popitem(last=False)


def flush_token_activity(engine: Engine) -> None:
    with _lock:
        batch = _pending.pop(engine, None)
    if not batch:
        return
    table = ApiToken.__table__
    statement = update(table).where(
        table.c.id == bindparam("token_id"),
        table.c.is_active.is_(True),
        or_(table.c.last_used_at.is_(None), table.c.last_used_at < bindparam("observed_at")),
    ).values(last_used_at=bindparam("observed_at"))
    try:
        with engine.begin() as connection:
            connection.execute(statement, [
                {"token_id": token_id, "observed_at": at} for token_id, at in batch.items()
            ])
    except SQLAlchemyError:
        _logger.warning("Could not persist API token activity. Retrying the latest observations.")
        with _lock:
            pending = _pending.setdefault(engine, OrderedDict())
            for token_id, at in reversed(batch.items()):
                if token_id in pending:
                    pending[token_id] = max(pending[token_id], at)
                elif len(pending) < _MAX_PENDING:
                    pending[token_id] = at
                    pending.move_to_end(token_id, last=False)


@contextmanager
def token_activity_writer(engine: Engine) -> Iterator[None]:
    stop = Event()

    def write_activity() -> None:
        while not stop.wait(_INTERVAL_SECONDS):
            flush_token_activity(engine)
        flush_token_activity(engine)

    worker = Thread(target=write_activity, name="depot-token-activity", daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join()
