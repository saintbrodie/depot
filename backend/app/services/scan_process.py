"""Run catalog scans in one supervised child of the Depot server."""

from __future__ import annotations

import logging
import multiprocessing
import os
import signal
import time
import warnings
from collections.abc import Callable
from contextlib import nullcontext
from multiprocessing.connection import Connection
from pathlib import Path
from queue import SimpleQueue
from threading import Event, Thread

from app.config import Settings, get_settings, set_process_settings
from app.database import get_engine, get_session_factory
from app.services.schema import CatalogLockHeld, catalog_path, library_scan_lock, scanner_lock

SCAN_JOB_TYPES = ("scan_library", "reindex_asset")
_EXIT_GRACE_SECONDS = 5.0
_STARTUP_TIMEOUT_SECONDS = 20.0
logger = logging.getLogger(__name__)


class ScannerProcessError(RuntimeError):
    """The scan worker exited or could not start."""


def _serve_scans(connection: Connection, path: Path, settings: Settings) -> None:
    from PIL import Image
    from sqlalchemy import func, select

    set_process_settings(settings)
    # Console interrupts belong to the API process, which drains this worker through the pipe.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if os.name == "nt":
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)
    Image.MAX_IMAGE_PIXELS = settings.max_image_pixels
    warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)
    logging.basicConfig(level=logging.DEBUG if settings.debug else logging.INFO)
    from app.models.asset import Asset
    from app.models.job import BackgroundJob
    from app.services.jobs import JobWorker

    pending: SimpleQueue[str | None] = SimpleQueue()
    stopping = Event()
    stopped = Event()

    def receive_jobs() -> None:
        try:
            while True:
                pending.put(connection.recv_bytes(64).decode("ascii"))
        except (EOFError, OSError, UnicodeError):
            stopping.set()
            pending.put(None)
            # The pipe closes on orderly shutdown and when the API process dies.
            # A stuck filesystem call must not leave an unsupervised catalog writer.
            if not stopped.wait(_EXIT_GRACE_SECONDS):
                os._exit(1)

    with connection, scanner_lock(path):
        receiver = Thread(target=receive_jobs, name="depot-scan-control", daemon=True)
        receiver.start()
        try:
            if catalog_path(get_engine()) != path:
                raise ScannerProcessError("Scanner configuration resolved a different catalog.")
            connection.send_bytes(b"ready")
            logger.info("Scanner process %s ready", os.getpid())
            worker = JobWorker()
            factory = get_session_factory()
            while not stopping.is_set():
                job_id = pending.get()
                if job_id is None or stopping.is_set():
                    break
                while not stopping.is_set():
                    with factory() as db:
                        job = db.execute(
                            select(BackgroundJob.id, func.coalesce(BackgroundJob.library_id, Asset.library_id))
                            .outerjoin(Asset, Asset.id == BackgroundJob.asset_id)
                            .where(BackgroundJob.id == job_id, BackgroundJob.status == "running",
                                   BackgroundJob.job_type.in_(SCAN_JOB_TYPES))
                        ).one_or_none()
                    if job is None:
                        break
                    _, library_id = job
                    try:
                        with library_scan_lock(path, library_id) if library_id else nullcontext():
                            worker._execute_job(job_id, scanner_stopping=stopping.is_set)
                        break
                    except CatalogLockHeld:
                        stopping.wait(0.2)
                if not stopping.is_set():
                    connection.send_bytes(b"done")
        except (BrokenPipeError, EOFError):
            pass
        finally:
            stopped.set()


class ScannerProcess:
    """One serial scan lane. Job state and results are persisted by the existing executor."""

    def __init__(self) -> None:
        self._context = multiprocessing.get_context("spawn")
        self._process = None
        self._connection: Connection | None = None

    def _receive(self, expected: bytes, stopping: Callable[[], bool], timeout: float | None = None) -> bool:
        connection = self._connection
        process = self._process
        assert connection is not None and process is not None
        deadline = time.monotonic() + timeout if timeout is not None else None
        while not stopping():
            if connection.poll(0.1):
                if connection.recv_bytes(16) != expected:
                    raise ScannerProcessError("Unexpected scanner response.")
                return True
            if not process.is_alive():
                raise ScannerProcessError(f"Scanner process exited ({process.exitcode}).")
            if deadline is not None and time.monotonic() >= deadline:
                raise ScannerProcessError("Scanner did not start in time.")
        return False

    def _start(self, stopping: Callable[[], bool]) -> bool:
        if self._connection is not None and self._process is not None and self._process.is_alive():
            return True
        self.close()
        path = catalog_path(get_engine())
        settings = get_settings()
        settings = settings.model_copy(update={
            "database_url": f"sqlite:///{path.as_posix()}",
            "data_dir": str(settings.data_path.resolve()),
        })
        parent, child = self._context.Pipe()
        process = self._context.Process(target=_serve_scans, args=(child, path, settings), name="depot-scanner")
        try:
            process.start()
        except BaseException:
            parent.close()
            process.close()
            raise
        finally:
            child.close()
        self._connection = parent
        self._process = process
        return self._receive(b"ready", stopping, _STARTUP_TIMEOUT_SECONDS)

    def run(self, job_id: str, stopping: Callable[[], bool]) -> bool:
        try:
            if stopping() or not self._start(stopping) or stopping():
                self.close()
                return False
            assert self._connection is not None
            self._connection.send_bytes(job_id.encode("ascii"))
            completed = self._receive(b"done", stopping)
            if not completed:
                self.close()
            return completed
        except (EOFError, OSError, ScannerProcessError) as exc:
            self.close()
            raise ScannerProcessError("Scanner process stopped before acknowledging the job.") from exc

    def close(self) -> None:
        connection, self._connection = self._connection, None
        process, self._process = self._process, None
        if connection is not None:
            connection.close()
        if process is None:
            return
        process.join(_EXIT_GRACE_SECONDS + 0.5)
        if process.is_alive():
            process.kill()
            process.join(1.0)
        if process.is_alive():
            self._process = process
            raise ScannerProcessError(f"Scanner process {process.pid} did not exit. Its catalog fence remains active.")
        else:
            process.close()
