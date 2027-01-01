"""Access log filtering for successful reads and cache hits."""

import logging

import pytest

from app.core.logging import _QuietAccessLogFilter


@pytest.mark.parametrize(
    ("method", "target", "status", "keep"),
    [
        ("GET", "/api/jobs/active", 200, False),
        ("GET", "/api/admin/jobs?limit=40", 200, False),
        ("GET", "/api/media/thumbnails/example", 200, False),
        ("GET", "/api/media/thumbnails/example", 304, False),
        ("HEAD", "/static/main.js", 304, False),
        ("GET", "/api/jobs/active", 401, True),
        ("GET", "/api/media/thumbnails/example", 404, True),
        ("GET", "/api/admin/jobs?limit=40", 500, True),
        ("GET", "/api/assets", 200, False),
        ("GET", "/api/downloads/example", 206, False),
        ("GET", "/api/assets/", 307, True),
        ("POST", "/api/admin/jobs", 201, True),
    ],
)
def test_successful_reads_and_cache_hits_are_quiet(method, target, status, keep):
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:12345", method, target, "1.1", status), None,
    )
    assert _QuietAccessLogFilter().filter(record) is keep
