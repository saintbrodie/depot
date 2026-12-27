"""Small cross-platform advisory locks for Depot's local catalog files."""

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class FileLockBusy(RuntimeError):
    pass


@contextmanager
def exclusive_file_lock(path: Path, *, wait_seconds: float = 0) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        deadline = time.monotonic() + wait_seconds
        while True:
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise FileLockBusy(path.name) from exc
                time.sleep(min(0.025, max(0.0, deadline - time.monotonic())))
        yield
