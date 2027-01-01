"""Replay the Astra and Antigravity pilot workloads through Depot's real scan queue."""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import math
import os
import platform
import statistics
import sys
import time
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
from sqlalchemy import event, select, update
from sqlalchemy.engine import Engine

BACKEND = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BACKEND), str(BACKEND / "tests")]

from app.config import get_settings
from app.core.security import create_api_token
from app.database import _CatalogConnection, get_engine, get_session_factory, reset_engine_for_tests
from app.main import create_app
from app.models import Asset, Library, User
from app.models.catalog import CatalogLibraryGrant, CatalogLibraryPolicy, CatalogOccurrence
from app.models.job import BackgroundJob
from app.services import jobs, scan_process
from app.services.library_scope import scope_review
from test_product_search import _build_nine_discipline_fixture, _write_png

_serve_scans = scan_process._serve_scans


def _memory_mib():
    if os.name == "nt":
        from ctypes import wintypes

        class ProcessMemory(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("page_faults", wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in (
                    "peak_rss", "rss", "peak_paged", "paged", "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile",
                )
            ]

        counters = ProcessMemory()
        counters.cb = ctypes.sizeof(counters)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(counters), counters.cb):
            raise OSError("Could not read working set")
        return counters.rss / 2**20, counters.peak_rss / 2**20
    import resource

    high_water = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (2**20 if sys.platform == "darwin" else 2**10)
    if sys.platform == "linux":
        resident_pages = int(Path("/proc/self/statm").read_text().split()[1])
        return resident_pages * os.sysconf("SC_PAGE_SIZE") / 2**20, high_water
    return high_water, high_water


def _source_hook(root, active_counts):
    # Windows TEMP can use a short path while the scanner uses the resolved root.
    prefixes = {os.path.normcase(str(path)) for path in (root, root.resolve())}
    managed = tuple(os.path.join(prefix, os.path.normcase("Managed")) for prefix in prefixes)

    def audit(name, args):
        if name not in ("open", "os.scandir") or not args or not isinstance(args[0], (str, bytes)):
            return
        counts = active_counts()
        if counts is None:
            return
        path = os.path.normcase(os.fsdecode(args[0]))
        if any(path == prefix or path.startswith(prefix + os.sep) for prefix in prefixes):
            counts[name] += 1
            if any(path == prefix or path.startswith(prefix + os.sep) for prefix in managed):
                counts[f"excluded_managed:{name}"] += 1

    sys.addaudithook(audit)


def _profile_scanner(connection, catalog, settings):
    """Attach counters inside the production worker, then run its ordinary control loop."""
    root = Path(os.environ["DEPOT_PILOT_BENCH_ROOT"])
    output = Path(os.environ["DEPOT_PILOT_BENCH_METRICS"])
    report = None
    _source_hook(root, lambda: report["filesystem"] if report is not None else None)
    writer_started = {}
    acquire_writer = _CatalogConnection.acquire_writer
    release_writer = _CatalogConnection.release_writer

    def acquire(driver):
        started = time.perf_counter()
        acquire_writer(driver)
        if report is not None and driver._write_lease is not None and driver not in writer_started:
            acquired = time.perf_counter()
            writer_started[driver] = acquired
            report["writer_wait_ms"].append((acquired - started) * 1000)

    def release(driver):
        started = writer_started.pop(driver, None)
        release_writer(driver)
        if started is not None:
            report["writer_window_ms"].append((time.perf_counter() - started) * 1000)

    _CatalogConnection.acquire_writer = acquire
    _CatalogConnection.release_writer = release

    @event.listens_for(Engine, "before_cursor_execute")
    def count_statement(_connection, _cursor, sql, _parameters, _context, _many):
        if report is not None:
            operation = sql.lstrip().split(None, 1)[0].upper()
            report["sql"][operation] += 1

    original = jobs.JobWorker._execute_job

    def execute(worker, job_id, **kwargs):
        nonlocal report
        report = dict(started=time.perf_counter(), filesystem=Counter(), sql=Counter(),
                      writer_window_ms=[], writer_wait_ms=[])
        try:
            return original(worker, job_id, **kwargs)
        finally:
            report.update(finished=time.perf_counter(), peak_working_set_mib=_memory_mib()[1])
            path = output / f"{job_id}.json"
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(report), encoding="utf-8")
            temporary.replace(path)
            report = None

    jobs.JobWorker._execute_job = execute
    _serve_scans(connection, catalog, settings)


def _fixture(root, size, workload):
    _build_nine_discipline_fixture(root)
    if workload == "antigravity":
        archives = root / "Archives"
        archives.mkdir()
        for number in range(10):
            with zipfile.ZipFile(archives / f"MaterialPack_{number:02}.zip", "w") as archive:
                for member in range(15):
                    archive.writestr(f"Textures/Mat_{number:02}_{member:02}.png", b"\x89PNG\r\n\x1a\n" + bytes(64))
        for number in range(50):
            _write_png(root / "Department00" / "Images" / f"MaterialTile_{number:04}.png", (number, 120, 80))
    extra_files = size - (97 if workload == "antigravity" else 37)
    extensions = ("txt", "fbx", "wav", "obj", "json", "mtl", "txt", "txt", "txt", "txt")
    for number in range(extra_files):
        directory = root / f"Department{number % 25:02}"
        suffix = "txt"
        payload = "local fixture"
        stem = "Material" if number % 4 == 0 else "Studio"
        if workload == "antigravity":
            if number % 5 == 0:
                directory /= f"Sub{(number // 25) % 4:02}"
            stem = "Material_Asset" if number % 4 == 0 else "Creative_Item"
            suffix = extensions[number % len(extensions)]
            payload = {"json": '{"name":"synthetic"}', "mtl": "newmtl mat0\nKd 0.8 0.8 0.8\n"}.get(
                suffix, f"synthetic asset payload {number}",
            )
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{stem}_{number:05}.{suffix}").write_text(payload, encoding="utf-8")


def _wait(factory, job_id, predicate, timeout=120):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with factory() as db:
            job = db.get(BackgroundJob, job_id)
            if job.status in ("failed", "cancelled"):
                raise RuntimeError(f"Failed scan {job.id}: {job.error_message or job.stage}")
            if predicate(job):
                return job
        time.sleep(0.04)
    raise TimeoutError(f"Scan {job_id} did not progress")


def _read(client, headers, library_id, rounds, folder_prefix=""):
    responses = []
    for number in range(rounds):
        for endpoint, path, params in (
            ("keyword", "/api/assets", {"q": "Material", "page_size": 36}),
            ("folders", "/api/assets/folders", {"folder": f"{folder_prefix}Department{number % 25:02}"}),
        ):
            started = time.perf_counter()
            response = client.get(path, params={"library_id": library_id, **params}, headers=headers)
            finished = time.perf_counter()
            response.raise_for_status()
            responses.append((endpoint, started, finished, len(response.content),
                              int(response.headers["X-Pilot-SQL-Statements"])))
    return responses


def _latency(responses, scans=()):
    output = {}
    for endpoint in ("keyword", "folders"):
        samples = [(started, finished, size, sql) for name, started, finished, size, sql in responses if name == endpoint]
        ms = sorted((finished - started) * 1000 for started, finished, _, _ in samples)
        output[endpoint] = dict(
            requests=len(ms), median_ms=statistics.median(ms), p95_ms=ms[math.ceil(len(ms) * 0.95) - 1],
            median_bytes=statistics.median(size for _, _, size, _ in samples),
            median_sql_statements=statistics.median(sql for _, _, _, sql in samples),
            overlapping_scan=sum(any(started < scan["finished"] and finished > scan["started"] for scan in scans)
                                 for started, finished, _, _ in samples),
        )
    return output


@contextmanager
def _benchmark_directory():
    with TemporaryDirectory(prefix="depot-pilot-bench-") as folder:
        try:
            yield Path(folder)
        finally:
            get_engine().dispose()
            logger = logging.getLogger()
            for handler in list(logger.handlers):
                if isinstance(handler, logging.FileHandler) and Path(handler.baseFilename).is_relative_to(folder):
                    logger.removeHandler(handler)
                    handler.close()


def run(size, workload, rounds, scope_rules=0):
    readers = 5 if size >= 50000 else 3
    with _benchmark_directory() as base:
        data, source, metrics = base / "state", base / "source", base / "scan-metrics"
        data.mkdir()
        metrics.mkdir()
        folder_prefix = "Included/" if scope_rules else ""
        _fixture(source / folder_prefix, size, workload)
        includes = ["Included", *(f"Selected{i}" for i in range(1, scope_rules))]
        if scope_rules:
            for path in includes[1:]:
                (source / path).mkdir()
            (source / "Managed").mkdir()
            (source / "Managed" / "protected.txt").write_bytes(b"synthetic reserved branch")
        url = f"sqlite:///{(data / 'pilot.db').as_posix()}"
        os.environ.update(DEPOT_DATA_DIR=str(data), DEPOT_DATABASE_URL=url, DEPOT_DEFAULT_UNREAL_PATH="",
                          DEPOT_DEFAULT_UNREAL_UNC="", DEPOT_ENRICH_ENABLED="false", DEPOT_SEMANTIC_PROVIDER="none",
                          DEPOT_EXTERNAL_PROVIDERS_ENABLED="false", DEPOT_AUTH_ENABLED="true", DEPOT_EXPOSE_LAN="false",
                          DEPOT_PILOT_BENCH_ROOT=str(source), DEPOT_PILOT_BENCH_METRICS=str(metrics))
        get_settings.cache_clear()
        reset_engine_for_tests(url)
        factory = get_session_factory()
        api_source_reads = Counter()
        _source_hook(source, lambda: api_source_reads)
        request_sql = ContextVar("request_sql", default=None)

        @event.listens_for(get_engine(), "before_cursor_execute")
        def count_request_sql(_connection, _cursor, _sql, _parameters, _context, _many):
            count = request_sql.get()
            if count is not None:
                count["statements"] += 1

        app = create_app()
        access_totals = None

        @app.middleware("http")
        async def profile_request(request, call_next):
            count = Counter()
            measurement = request_sql.set(count)
            try:
                response = await call_next(request)
                response.headers["X-Pilot-SQL-Statements"] = str(count["statements"])
                return response
            finally:
                request_sql.reset(measurement)

        with TestClient(app) as client:
            idle_working_set = _memory_mib()[0]
            with factory() as db:
                library = Library(name="Synthetic pilot", root_path=str(source), library_type="automatic")
                user = db.scalar(select(User).where(User.role == "admin"))
                if scope_rules:
                    db.add(Library(name="Managed", root_path=str(source / "Managed"), library_type="unreal"))
                    db.flush()
                    config = {"scope_version": 2, "selection_mode": "selected", "include_paths": includes}
                    _, plan, _ = scope_review(db, user.id, str(source), None, "automatic", config)
                    assert plan["can_apply"] and plan["effective_discovery_config"]["exclude_paths"] == ["Managed"]
                    library.discovery_config_json = json.dumps(plan["effective_discovery_config"])
                db.add(library)
                db.commit()
                library_id = library.id
                tokens = [create_api_token(db, user, f"reader {i}", ["search", "preview"])[0] for i in range(readers)]
                started = time.perf_counter()
                cold = jobs.enqueue_job(db, "scan_library", library_id=library_id)
                cold_id = cold.id
            headers = [{"Authorization": f"Bearer {token}"} for token in tokens]
            _wait(factory, cold_id, lambda job: job.progress_current > 0 or job.status == "completed")
            for _ in range(120):
                response = client.get("/api/assets", params={"library_id": library_id, "page_size": 24},
                                      headers=headers[0])
                response.raise_for_status()
                if len(response.json()["items"]) == 24:
                    break
                time.sleep(0.25)
            else:
                raise TimeoutError("The first gallery page did not become usable")
            first_batch_ms = (time.perf_counter() - started) * 1000
            cold_result = json.loads(_wait(factory, cold_id, lambda job: job.status == "completed",
                                           timeout=max(120, size / 40)).result_json)
            assert cold_result["discovered"] == size, cold_result
            if scope_rules:
                with factory() as db:
                    measured, drift = db.connection().exec_driver_sql("""
                        SELECT COUNT(*), SUM(v.visible != depot_scope_visible(l.discovery_config_json, a.relative_path)
                            OR v.scope_revision != COALESCE((SELECT MAX(id) FROM library_scope_history
                                                              WHERE library_id = l.id), 0))
                        FROM assets a JOIN libraries l ON l.id = a.library_id
                        JOIN library_scope_visibility v ON v.asset_id = a.id WHERE l.id = ?
                    """, (library_id,)).one()
                    assert measured == size and drift == 0, (measured, drift)
            if workload == "antigravity":
                with factory() as db:
                    restricted = db.scalars(select(CatalogOccurrence).join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
                        .where(Asset.library_id == library_id, Asset.relative_path.like(folder_prefix + "Department%"), CatalogOccurrence.member_key == "")
                        .order_by(Asset.relative_path).limit(50)).all()
                    for occurrence in restricted:
                        occurrence.allowed_operations_json = '["preview"]'
                        occurrence.license_status = "restricted"
                    db.commit()
            _read(client, headers[0], library_id, 1, folder_prefix)
            with ThreadPoolExecutor(max_workers=readers) as pool:
                idle = sum(pool.map(lambda hdr: _read(client, hdr, library_id, rounds, folder_prefix), headers), [])
                with factory() as db:
                    scans = [BackgroundJob(job_type="scan_library", library_id=library_id) for _ in range(96)]
                    db.add_all(scans)
                    db.commit()
                    scan_ids = [scan.id for scan in scans]
                _wait(factory, scan_ids[0], lambda job: job.progress_total > 0 or job.stage.startswith("Discovering"))
                concurrent = sum(pool.map(lambda hdr: _read(client, hdr, library_id, rounds, folder_prefix), headers), [])
            with factory() as db:
                db.execute(update(BackgroundJob).where(BackgroundJob.id.in_(scan_ids), BackgroundJob.status == "queued")
                           .values(status="cancelled", stage="Benchmark complete"))
                db.commit()
                running_id = db.scalar(select(BackgroundJob.id).where(BackgroundJob.id.in_(scan_ids), BackgroundJob.status == "running"))
            if running_id:
                _wait(factory, running_id, lambda job: job.status == "completed", timeout=max(120, size / 40))
            if scope_rules:
                # Check three access levels separately so a denied request never improves a timing sample.
                with factory() as db:
                    owner = db.scalar(select(User).where(User.role == "admin"))
                    db.add(CatalogLibraryPolicy(library_id=library_id, revision="fixture-rights"))
                    for op in ("search", "preview"):
                        db.add(CatalogLibraryGrant(library_id=library_id, user_id=owner.id, operation=op))
                    search_only, denied = [User(username=name, email=f"{name}@fixture.invalid", display_name=name,
                                                password_hash="disabled") for name in ("scope-search", "scope-denied")]
                    db.add_all([search_only, denied])
                    db.flush()
                    db.add(CatalogLibraryGrant(library_id=library_id, user_id=search_only.id, operation="search"))
                    check_tokens = [tokens[0], *(create_api_token(db, u, "scope-check", ["search", "preview"])[0]
                                                  for u in (search_only, denied))]
                totals = []
                for token in check_tokens:
                    response = client.get("/api/assets", params={"library_id": library_id, "page_size": 1},
                                          headers={"Authorization": f"Bearer {token}"})
                    response.raise_for_status()
                    totals.append(response.json()["total"])
                assert totals[0] == totals[1] > 0 and totals[2] == 0, totals
                access_totals = dict(zip(("search_and_preview", "search_only", "denied"), totals))
        scans = [json.loads(path.read_text(encoding="utf-8")) for path in metrics.glob("*.json") if path.stem != cold_id]
        assert scans and not api_source_reads, (len(scans), api_source_reads)
        cold = json.loads((metrics / f"{cold_id}.json").read_text(encoding="utf-8"))
        assert cold["filesystem"].get("os.scandir"), "The source audit hook missed cold directory enumeration"
        excluded_events = {
            operation: sum(scan["filesystem"].get(f"excluded_managed:{operation}", 0) for scan in (cold, *scans))
            for operation in ("open", "os.scandir")
        } if scope_rules else None
        assert not excluded_events or not any(excluded_events.values()), excluded_events
        api_peak = _memory_mib()[1]
        scanner_peak = max(scan["peak_working_set_mib"] for scan in [cold, *scans])
        return dict(size=size, workload=workload, scope_rules=scope_rules, idle=_latency(idle), concurrent=_latency(concurrent, scans),
                    first_catalog_batch_ms=first_batch_ms, cold=cold, unchanged_scans=scans,
                    api_source_events=dict(api_source_reads), api_idle_mib=idle_working_set, api_peak_mib=api_peak,
                    scanner_peak_mib=scanner_peak, excluded_managed_events=excluded_events, access_totals=access_totals,
                    combined_peak_above_api_idle_bound_mib=api_peak + scanner_peak - idle_working_set)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workload", choices=("astra", "antigravity"), required=True)
    parser.add_argument("--sizes", nargs="+", type=int, default=(1000, 5000, 10000))
    parser.add_argument("--rounds", type=int, default=34, help="Requests per reader and endpoint in each condition")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scope-rules", type=int, choices=(0, 1, 64, 1000), default=0)
    args = parser.parse_args()
    if args.rounds < 1 or any(size < 100 for size in args.sizes):
        parser.error("Use at least one round and at least 100 items")
    logging.disable(logging.INFO)
    scan_process._serve_scans = _profile_scanner
    output = {"platform": platform.platform(), "python": platform.python_version(), "logical_cpus": os.cpu_count(),
              "processor": platform.processor(), "storage": "local synthetic fixtures",
              "inference": "disabled", "external_providers": "disabled", "runs": []}
    for size in args.sizes:
        result = run(size, args.workload, args.rounds, args.scope_rules)
        output["runs"].append(result)
        args.output.write_text(json.dumps(output, indent=2), encoding="utf-8")
        print(json.dumps({key: result[key] for key in (
            "size", "scope_rules", "first_catalog_batch_ms", "idle", "concurrent", "api_source_events",
            "combined_peak_above_api_idle_bound_mib",
        )}), flush=True)


if __name__ == "__main__":
    main()
