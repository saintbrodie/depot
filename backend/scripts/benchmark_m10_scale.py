"""M10.1 & M10.2 scalability benchmark and SQLite EXPLAIN QUERY PLAN profiler.

Runs strictly inside a disposable temporary directory (zero production/network access).
Benchmarks warm catalog listing, keyword search, facets, compact agent context, and
scoped catalog health across 1,000, 5,000, and 10,000 synthetic assets with both 0 and
50 restricted occurrences.

Usage:
    python scripts/benchmark_m10_scale.py
"""

from __future__ import annotations

import json
import math
import os
import platform
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


def _explain(db, stmt) -> list[str]:
    compiled = stmt.compile(dialect=db.get_bind().dialect, compile_kwargs={"literal_binds": True})
    rows = db.connection().exec_driver_sql(f"EXPLAIN QUERY PLAN {compiled}").fetchall()
    return [f"{r[0]}|{r[1]}|{r[2]}|{r[3]}" for r in rows]


def _seed_scale_catalog(db, *, lib_id: str, count: int, restricted_count: int) -> None:
    from app.models.asset import Asset, AssetVersion
    from app.models.catalog import CatalogItem, CatalogOccurrence
    from app.models.taxonomy import Category
    from app.services.search import sync_asset_fts

    cat_ids = list(db.scalars(select(Category.id)).all()) or [None]
    folders = ["Graphics", "Branding", "Materials", "Textures", "Video", "Audio", "Models", "Templates", "Docs", "Archive"]
    formats = ["png", "jpg", "mp4", "wav", "zip", "pdf", "glb", "psd", "svg", "txt"]
    kinds = ["image", "photo", "video", "audio", "archive", "document", "model", "design_document", "vector", "document"]
    now_iso = datetime.now(timezone.utc).isoformat()
    now_dt = datetime.now(timezone.utc)

    assets = []
    items = []
    occs = []
    versions = []
    fts_rows = []
    items_fts_rows = []
    for i in range(count):
        aid = f"m10-asset-{count}-{i:05d}"
        folder = folders[i % len(folders)]
        fmt = formats[i % len(formats)]
        kind = kinds[i % len(kinds)]
        rel = f"{folder}/sub_{i % 25:02d}/creative_asset_{i:05d}.{fmt}"
        title = f"Synthetic Material Asset {i:05d}" if i % 4 == 0 else f"Creative Pack Item {i:05d}"
        is_restricted = i < restricted_count
        assets.append({
            "id": aid,
            "library_id": lib_id,
            "relative_path": rel,
            "title": title,
            "original_name": f"creative_asset_{i:05d}.{fmt}",
            "slug": f"synthetic-asset-{i:05d}",
            "description": "Benchmark synthetic creative item metadata",
            "category_id": cat_ids[i % len(cat_ids)],
            "publisher": f"Studio {i % 12}",
            "package_format": fmt,
            "ue_versions_json": '["5.4"]' if i % 7 == 0 else "[]",
            "total_size_bytes": 1024 + (i * 17),
            "file_count": 1,
            "content_fingerprint": f"fp-{i}",
            "availability_status": "available",
            "enrichment_status": "none",
            "manual_override_fields_json": "[]",
            "technical_metadata_json": "{}",
            "is_demo": False,
            "view_count": i % 10,
            "download_count": i % 5,
            "indexed_at": now_dt,
            "created_at": now_dt,
            "updated_at": now_dt,
        })
        items.append({
            "id": aid,
            "library_id": lib_id,
            "asset_id": aid,
            "kind": kind,
            "format": fmt,
            "handler_id": "automatic",
            "handler_revision": "1",
            "capability_json": "{}",
            "technical_json": "{}",
            "provenance_json": "{}",
        })
        occs.append({
            "id": aid,
            "item_id": aid,
            "container_asset_id": aid,
            "member_key": "",
            "source_revision": f"fp-{i}",
            "license_status": "restricted" if is_restricted else "known",
            "allowed_operations_json": '["preview"]' if is_restricted else '["search","preview","download"]',
            "provenance_json": "{}",
        })
        if i % 10 == 0:
            versions.append({
                "id": f"m10-ver-{count}-{i:05d}",
                "asset_id": aid,
                "label": "v1",
                "package_format": fmt,
                "relative_path": rel,
                "part_count": 1,
                "size_bytes": 1024,
                "is_primary": True,
                "availability_status": "available",
                "part_files_json": "[]",
            })
        fts_rows.append({
            "aid": aid,
            "title": title,
            "orig": f"creative_asset_{i:05d}.{fmt}",
            "desc": "Benchmark synthetic creative item metadata",
            "pub": f"Studio {i % 12}",
            "cat": "",
            "sub": "",
            "tags": "",
            "fn": rel,
            "tech": fmt,
            "notes": "",
        })
        items_fts_rows.append({
            "iid": aid,
            "lid": lib_id,
            "title": title,
            "orig": f"creative_asset_{i:05d}.{fmt}",
            "desc": "Benchmark synthetic creative item metadata",
            "pub": f"Studio {i % 12}",
            "cc": "",
            "cat": "",
            "sub": "",
            "tags": "",
            "fn": rel,
            "tech": fmt,
            "notes": "",
        })

    db.execute(Asset.__table__.insert(), assets)
    db.execute(CatalogItem.__table__.insert(), items)
    db.execute(CatalogOccurrence.__table__.insert(), occs)
    if versions:
        db.execute(AssetVersion.__table__.insert(), versions)
    from sqlalchemy import text
    db.execute(
        text(
            "INSERT INTO assets_fts (asset_id, title, original_name, description, publisher, "
            "category_name, subcategory, tags_text, filenames_text, technical_text, notes_text) "
            "VALUES (:aid, :title, :orig, :desc, :pub, :cat, :sub, :tags, :fn, :tech, :notes)"
        ),
        fts_rows,
    )
    db.execute(
        text(
            "INSERT INTO items_fts (item_id, library_id, title, original_name, description, publisher, "
            "creator_credits, category_name, subcategory, tags_text, filenames_text, technical_text, notes_text) "
            "VALUES (:iid, :lid, :title, :orig, :desc, :pub, :cc, :cat, :sub, :tags, :fn, :tech, :notes)"
        ),
        items_fts_rows,
    )
    db.commit()


def run_scale_benchmark(sizes: tuple[int, ...] = (1000, 5000, 10000), restricted_counts: tuple[int, ...] = (0, 50)) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    plans: dict[str, list[str]] = {}

    for size in sizes:
        for restricted in restricted_counts:
            base = Path(tempfile.mkdtemp(prefix=f"depot_m10_{size}_{restricted}_"))
            data_dir = base / "data"
            root_dir = base / "root"
            data_dir.mkdir(parents=True, exist_ok=True)
            root_dir.mkdir(parents=True, exist_ok=True)

            saved_env = {k: os.environ.get(k) for k in (
                "DEPOT_DATA_DIR", "DEPOT_DATABASE_URL", "DEPOT_DEFAULT_UNREAL_PATH",
                "DEPOT_DEFAULT_UNREAL_UNC", "DEPOT_HOST", "DEPOT_EXPOSE_LAN",
                "DEPOT_ENRICH_ENABLED", "DEPOT_SEMANTIC_PROVIDER", "DEPOT_ADMIN_PASSWORD",
            )}
            db_path = data_dir / "scale.db"
            db_url = f"sqlite:///{db_path.as_posix()}"
            os.environ.update({
                "DEPOT_DATA_DIR": str(data_dir),
                "DEPOT_DATABASE_URL": db_url,
                "DEPOT_DEFAULT_UNREAL_PATH": str(root_dir),
                "DEPOT_DEFAULT_UNREAL_UNC": "",
                "DEPOT_HOST": "127.0.0.1",
                "DEPOT_EXPOSE_LAN": "false",
                "DEPOT_ENRICH_ENABLED": "false",
                "DEPOT_SEMANTIC_PROVIDER": "none",
                "DEPOT_ADMIN_PASSWORD": "m10-bench-password",
            })

            from app.config import get_settings
            from app.core.security import create_api_token, hash_password
            from app.database import get_engine, get_session_factory, reset_engine_for_tests
            from app.main import create_app
            from app.models.asset import Asset
            from app.models.library import Library
            from app.models.user import User
            from app.services.catalog_access import asset_access
            from app.services.seed import ensure_schema, seed_defaults

            try:
                get_settings.cache_clear()
                reset_engine_for_tests(db_url)
                ensure_schema(get_engine())
                get_settings().ensure_directories()
                factory = get_session_factory()
                with factory() as db:
                    seed_defaults(db)
                    lib = Library(
                        name="Scale Auto", library_type="automatic",
                        root_path=str(root_dir), health_status="online",
                    )
                    artist = User(
                        username="scale_artist", email="scale@local.depot",
                        display_name="Scale Artist", password_hash=hash_password("scale-pass"),
                        role="user", is_active=True,
                    )
                    db.add_all([lib, artist])
                    db.flush()
                    lib_id = lib.id
                    artist_id = artist.id
                    _seed_scale_catalog(db, lib_id=lib_id, count=size, restricted_count=restricted)
                    tok, _ = create_api_token(db, artist, name="scale-tok", scopes=["search", "preview", "download"])

                    if size == sizes[-1]:
                        stmt = select(Asset.id).where(asset_access(artist_id)).limit(36)
                        plans[f"assets_{size}_restricted_{restricted}"] = _explain(db, stmt)

                hdrs = {"Authorization": f"Bearer {tok}"}
                with TestClient(create_app()) as client:
                    # Warm once
                    client.get("/api/assets", headers=hdrs, params={"page_size": 36})
                    client.get("/api/assets", headers=hdrs, params={"q": "Material", "page_size": 36})
                    client.post("/api/search/context", headers=hdrs, json={"task": "Material", "limit": 8, "mode": "keyword"})
                    client.get("/api/health/catalog", headers=hdrs)

                    def _measure(fn, runs: int = 5) -> dict[str, float]:
                        times = []
                        last_status = 0
                        for _ in range(runs):
                            t0 = time.perf_counter()
                            resp = fn()
                            times.append((time.perf_counter() - t0) * 1000.0)
                            last_status = resp.status_code
                        assert last_status == 200
                        return {"p50_ms": _percentile(times, 50), "p95_ms": _percentile(times, 95)}

                    listing = _measure(lambda: client.get("/api/assets", headers=hdrs, params={"page_size": 36}))
                    keyword = _measure(lambda: client.get("/api/assets", headers=hdrs, params={"q": "Material", "page_size": 36}))
                    exact_name = _measure(lambda: client.get("/api/assets", headers=hdrs, params={"q": "creative_asset_00420.png", "page_size": 36}))
                    context = _measure(lambda: client.post("/api/search/context", headers=hdrs, json={"task": "Material", "limit": 8, "mode": "keyword"}))
                    health = _measure(lambda: client.get("/api/health/catalog", headers=hdrs), runs=3)

                    total_seen = client.get("/api/assets", headers=hdrs, params={"page_size": 1}).json()["total"]
                    assert total_seen == size - restricted

                    results.append({
                        "size": size,
                        "restricted": restricted,
                        "visible_total": total_seen,
                        "listing_ms": listing,
                        "keyword_ms": keyword,
                        "exact_filename_ms": exact_name,
                        "agent_context_ms": context,
                        "health_ms": health,
                    })
            finally:
                for k, v in saved_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
                get_settings.cache_clear()
                shutil.rmtree(base, ignore_errors=True)

    return {
        "environment": {
            "os": platform.platform(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "cpu_count": os.cpu_count(),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
        "benchmarks": results,
        "explain_query_plan": plans,
    }


def main() -> None:
    print(json.dumps(run_scale_benchmark(), indent=2))


if __name__ == "__main__":
    main()
