"""Repeatable M9.2 synthetic workload and M9.5 retrieval/context-efficiency benchmark.

Runs strictly inside a disposable temporary directory with zero external network access
and zero reads from production databases or user-configured library roots.

Usage:
    python scripts/benchmark_m9.py
"""

from __future__ import annotations

import json
import math
import os
import platform
import shutil
import statistics
import sys
import tempfile
import time
import tracemalloc
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from PIL import Image

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _utf8_bytes(obj: Any) -> int:
    return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


def _write_png(path: Path, color: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 48), color=color)
    img.save(path, format="PNG")


def _write_wav(path: Path, frames: int = 800) -> None:
    import struct
    import wave

    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(struct.pack("<" + "h" * frames, *([0] * frames)))


def _write_zip(path: Path, member: str, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(member, payload)


def _populate_workload_root(root: Path, total_files: int) -> None:
    """Create a synthetic disorganized creative root for M9.2 scan/search benchmarking."""
    folders = ["Graphics", "Branding", "Video", "Audio", "Textures", "Templates", "Random", "Docs"]
    for i in range(total_files):
        folder = root / folders[i % len(folders)]
        kind = i % 5
        if kind == 0:
            _write_png(folder / f"item_{i:03d}.png", (40 + (i % 180), 80, 140))
        elif kind == 1:
            p = folder / f"note_{i:03d}.md"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"# Creative Spec {i}\nSynthetic benchmark document for keyword facet query {folders[i % len(folders)]}.\n", encoding="utf-8")
        elif kind == 2:
            _write_wav(folder / f"sfx_{i:03d}.wav")
        elif kind == 3:
            p = folder / f"vector_{i:03d}.svg"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><rect width="32" height="32" fill="#336699"/></svg>', encoding="utf-8")
        else:
            _write_zip(folder / f"pack_{i:03d}.zip", f"pack_{i:03d}/readme.txt", f"Synthetic pack {i}".encode())

    excl = root / "ExcludedTemp"
    excl.mkdir(parents=True, exist_ok=True)
    (excl / "ignore_me.txt").write_text("excluded", encoding="utf-8")


# Deterministic vector basis for M9.5 provider double (never claims real semantic model quality)
_CONCEPT_AXES = [
    ("logo", "brand", "graphic", "geometric", "mark", "vector"),
    ("motion", "editable", "template", "intro", "title", "lower"),
    ("smoke", "vapor", "atmospheric", "overlay", "footage", "clip_0942"),
    ("metal", "distressed", "dark", "steel", "rust", "tex_8812"),
    ("audio", "click", "ui", "sfx", "button", "sound"),
    ("noise", "random", "filler", "misc", "other", "archive"),
]


def _double_embed(text: str) -> list[float]:
    low = text.casefold()
    vec = [0.05] * len(_CONCEPT_AXES)
    for idx, words in enumerate(_CONCEPT_AXES):
        hits = sum(1 for w in words if w in low)
        vec[idx] += float(hits)
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


def run_m9_benchmark(*, workload_files: int = 120) -> dict[str, Any]:
    """Execute M9.2 + M9.5 inside an isolated disposable directory and return structured metrics."""
    base = Path(tempfile.mkdtemp(prefix="depot_m9_bench_"))
    data_dir = base / "data"
    workload_root = base / "workload"
    bench_open_root = base / "m95_open"
    bench_secret_root = base / "m95_secret"
    empty_unreal = base / "unreal_empty"
    for d in (data_dir, workload_root, bench_open_root, bench_secret_root, empty_unreal):
        d.mkdir(parents=True, exist_ok=True)

    saved_env = {k: os.environ.get(k) for k in (
        "DEPOT_DATA_DIR", "DEPOT_DATABASE_URL", "DEPOT_DEFAULT_UNREAL_PATH",
        "DEPOT_DEFAULT_UNREAL_UNC", "DEPOT_HOST", "DEPOT_EXPOSE_LAN",
        "DEPOT_ENRICH_ENABLED", "DEPOT_SEMANTIC_PROVIDER", "DEPOT_ADMIN_PASSWORD",
    )}
    os.environ.update({
        "DEPOT_DATA_DIR": str(data_dir),
        "DEPOT_DATABASE_URL": f"sqlite:///{(data_dir / 'bench.db').as_posix()}",
        "DEPOT_DEFAULT_UNREAL_PATH": str(empty_unreal),
        "DEPOT_DEFAULT_UNREAL_UNC": "",
        "DEPOT_HOST": "127.0.0.1",
        "DEPOT_EXPOSE_LAN": "false",
        "DEPOT_ENRICH_ENABLED": "false",
        "DEPOT_SEMANTIC_PROVIDER": "none",
        "DEPOT_ADMIN_PASSWORD": "m9-bench-admin-pass",
    })

    from sqlalchemy import select
    from app.config import get_settings
    from app.core.security import create_api_token, hash_password
    from app.database import get_engine, get_session_factory, reset_engine_for_tests
    from app.main import create_app
    from app.models.ai import AiObservation, InferenceHost
    from app.models.asset import Asset, AssetPreview
    from app.models.catalog import CatalogLibraryGrant, CatalogLibraryPolicy, CatalogOccurrence
    from app.models.library import Library
    from app.models.taxonomy import AssetNote, Category
    from app.models.user import User
    from app.services.catalog import sync_physical_item
    from app.services.indexer import scan_library
    from app.services.inference import dispatch_host_jobs, enqueue_inference_for_library, set_library_ai_policy
    from app.services.inference_adapters import set_inference_transport_for_tests
    from app.services.search import search_assets, sync_asset_fts
    from app.services.seed import ensure_schema, seed_defaults

    try:
        get_settings.cache_clear()
        reset_engine_for_tests(os.environ["DEPOT_DATABASE_URL"])
        engine = get_engine()
        ensure_schema(engine)
        settings = get_settings()
        settings.ensure_directories()
        factory = get_session_factory()

        with factory() as db:
            seed_defaults(db)
            admin = db.query(User).filter_by(username="admin").one()
            artist = User(
                username="bench_artist",
                email="bench_artist@local.depot",
                display_name="Bench Artist",
                password_hash=hash_password("bench-artist-pass"),
                role="user",
                is_active=True,
            )
            db.add(artist)
            db.commit()
            admin_id = admin.id
            artist_id = artist.id

        # ------------------------------------------------------------------
        # M9.2 Synthetic Workload Benchmark
        # ------------------------------------------------------------------
        _populate_workload_root(workload_root, workload_files)
        with factory() as db:
            wlib = Library(
                name="Workload Mix",
                library_type="automatic",
                root_path=str(workload_root),
                health_status="online",
                discovery_config_json=json.dumps({"exclude_paths": ["ExcludedTemp"]}),
            )
            db.add(wlib)
            db.commit()
            wlib_id = wlib.id

        tracemalloc.start()
        t0 = time.perf_counter()
        with factory() as db:
            scan_library(db, wlib_id)
        cold_scan_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        t1 = time.perf_counter()
        with factory() as db:
            scan_library(db, wlib_id)
        incremental_scan_ms = round((time.perf_counter() - t1) * 1000.0, 2)

        queries = [
            ("item", None, None),
            ("note", "document", None),
            ("sfx", "audio", None),
            ("vector", None, "svg"),
            ("pack", None, "zip"),
            ("Graphics", None, None),
            ("Branding", None, None),
            ("Templates", None, None),
            (None, "image", None),
            (None, None, "md"),
        ] * 5

        search_latencies: list[float] = []
        search_errors = 0
        with factory() as db:
            item_count = db.query(Asset).filter(Asset.library_id == wlib_id).count()
            for q_text, kind_flt, fmt_flt in queries:
                qs = time.perf_counter()
                try:
                    search_assets(
                        db, q=q_text, library_id=wlib_id, kind=kind_flt,
                        package_format=fmt_flt, page=1, page_size=24, viewer_id=artist_id,
                    )
                except Exception:
                    search_errors += 1
                search_latencies.append((time.perf_counter() - qs) * 1000.0)

        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        cache_bytes = sum(
            p.stat().st_size for p in data_dir.rglob("*") if p.is_file()
        )

        m92_summary = {
            "workload_files": workload_files,
            "item_count": item_count,
            "cold_scan_ms": cold_scan_ms,
            "incremental_scan_ms": incremental_scan_ms,
            "search_queries": len(queries),
            "search_p50_ms": _percentile(search_latencies, 50),
            "search_p95_ms": _percentile(search_latencies, 95),
            "peak_tracemalloc_mib": round(peak_bytes / (1024 * 1024), 2),
            "data_dir_bytes": cache_bytes,
            "error_rate": round(search_errors / max(1, len(queries)), 4),
            "configured_ceilings": {
                "derivative_max_concurrency": settings.derivative_max_concurrency,
                "derivative_cache_max_mib": settings.derivative_cache_max_mib,
                "inference_max_active_jobs": settings.inference_max_active_jobs,
            },
        }

        # ------------------------------------------------------------------
        # M9.5 Retrieval & Context-Efficiency Benchmark (Provider Double)
        # ------------------------------------------------------------------
        now_iso = datetime.now(timezone.utc).isoformat()
        with factory() as db:
            cat_mat = db.query(Category).filter_by(slug="materials").first()
            cat_vfx = db.query(Category).filter_by(slug="vfx").first()
            cat_audio = db.query(Category).filter_by(slug="audio").first()

            lib_open = Library(
                name="M95 Studio Mix", library_type="automatic",
                root_path=str(bench_open_root), health_status="online",
            )
            lib_secret = Library(
                name="M95 Secret Vault", library_type="automatic",
                root_path=str(bench_secret_root), health_status="online",
            )
            db.add_all([lib_open, lib_secret])
            db.flush()

            db.add(CatalogLibraryPolicy(library_id=lib_secret.id, revision="m95-secret"))
            for op in ("search", "preview", "download", "export"):
                db.add(CatalogLibraryGrant(library_id=lib_secret.id, user_id=admin_id, operation=op))

            open_specs = [
                ("brand/alpha_logo.png", "Alpha Graphic Logo", "Minimal geometric brand mark logo", "image", "png", cat_mat),
                ("motion/intro_pack.zip", "Editable Motion Intro Template", "Editable motion title template for lower thirds", "template", "zip", cat_vfx),
                ("random/CLIP_0942.mp4", "CLIP_0942", "Unlabeled media file in random archive folder", "video", "mp4", cat_vfx),
                ("temp/TEX_8812.png", "TEX_8812", "Unlabeled image texture in temp folder", "image", "png", cat_mat),
                ("audio/ui_click_sfx.wav", "UI Click Button SFX", "Crisp audio click sound effect for menus", "audio", "wav", cat_audio),
            ]
            for idx in range(15):
                open_specs.append((
                    f"misc/filler_{idx:02d}.txt",
                    f"Archive Filler Document {idx:02d}",
                    f"Unrelated random misc archive reference note {idx:02d}",
                    "document",
                    "txt",
                    None,
                ))

            asset_ids: dict[str, str] = {}
            thumbs_dir = settings.thumbnails_dir
            for rel, title, desc, kind, fmt, cat in open_specs:
                fp = bench_open_root / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(f"synthetic-{title}", encoding="utf-8")
                a = Asset(
                    library_id=lib_open.id, relative_path=rel, title=title,
                    original_name=fp.name, slug=title.lower().replace(" ", "-"),
                    description=desc, category_id=cat.id if cat else None,
                    package_format=fmt, total_size_bytes=fp.stat().st_size,
                    content_fingerprint=f"rev-{rel}", availability_status="available",
                )
                db.add(a)
                db.flush()
                sync_physical_item(db, lib_open, a, kind=kind, handler_id="automatic")
                db.flush()
                occ = db.get(CatalogOccurrence, a.id)
                occ.license_status = "known"
                occ.allowed_operations_json = json.dumps(["search", "preview", "download", "analyze"])
                if idx_note := (rel.startswith("brand/") or rel.startswith("random/")):
                    db.add(AssetNote(asset_id=a.id, user_id=admin_id, content="PRIVATE_ADMIN_NOTE_M95", visibility="admin"))
                if fmt == "png":
                    prev_name = f"m95_{a.id}.webp"
                    _write_png(thumbs_dir / prev_name, (60, 70, 90))
                    db.add(AssetPreview(
                        asset_id=a.id, origin="local", media_type="image",
                        source_relative_path=rel, cached_filename=prev_name,
                        mime_type="image/webp", is_primary=True,
                    ))
                sync_asset_fts(db, a.id)
                asset_ids[rel] = a.id

            # Add 4 restricted secret assets (must NEVER appear to bench_artist)
            secret_ids: set[str] = set()
            for s_idx in range(4):
                fp = bench_secret_root / f"secret_{s_idx}.png"
                fp.write_text("secret", encoding="utf-8")
                sa = Asset(
                    library_id=lib_secret.id, relative_path=fp.name,
                    title=f"Secret Logo {s_idx}", original_name=fp.name,
                    slug=f"secret-logo-{s_idx}", description="Secret restricted graphic brand logo",
                    category_id=cat_mat.id if cat_mat else None,
                    package_format="png", total_size_bytes=6,
                    content_fingerprint=f"srev-{s_idx}", availability_status="available",
                )
                db.add(sa)
                db.flush()
                sync_physical_item(db, lib_secret, sa, kind="image", handler_id="automatic")
                sync_asset_fts(db, sa.id)
                secret_ids.add(sa.id)

            # Attach synthetic local model observations for the 2 obscure-filename items
            db.add_all([
                AiObservation(
                    id=str(uuid4()), asset_id=asset_ids["random/CLIP_0942.mp4"],
                    source_revision="rev-random/CLIP_0942.mp4", modality="vision",
                    host_id=None, provider="ollama", model="double-vision", prompt_revision="v1",
                    short_description="Atmospheric dark drifting smoke vapor overlay stock footage",
                    structured_json=json.dumps({"concepts": ["smoke", "vapor", "overlay", "atmospheric"]}),
                    confidence=0.88, status="active", created_at=now_iso,
                ),
                AiObservation(
                    id=str(uuid4()), asset_id=asset_ids["temp/TEX_8812.png"],
                    source_revision="rev-temp/TEX_8812.png", modality="vision",
                    host_id=None, provider="ollama", model="double-vision", prompt_revision="v1",
                    short_description="Distressed dark weathered steel metal surface texture",
                    structured_json=json.dumps({"concepts": ["dark", "distressed", "metal", "steel"]}),
                    confidence=0.91, status="active", created_at=now_iso,
                ),
            ])

            host = InferenceHost(
                id=str(uuid4()),
                name="Double Embed Host",
                provider="ollama",
                endpoint_url="http://127.0.0.1:11434",
                enabled=True,
                paused=False,
                enabled_operations_json=json.dumps(["text_embed"]),
                models_json=json.dumps({"text_embed": "double-embed"}),
                allowed_libraries_json=json.dumps([lib_open.id]),
                schedule_mode="immediate",
                window_timezone="UTC",
                window_start_hour=0,
                window_end_hour=24,
                max_active_jobs=8,
                per_op_limits_json=json.dumps({"text_embed": 8}),
                timeout_seconds=10.0,
                created_at=now_iso,
                updated_at=now_iso,
            )
            db.add(host)
            db.commit()
            host_id = host.id
            lib_open_id = lib_open.id

        # Deterministic HTTP transport double (zero real network calls)
        embed_call_count = 0

        def _handler(request: httpx.Request) -> httpx.Response:
            nonlocal embed_call_count
            if request.url.path == "/api/embed":
                embed_call_count += 1
                body = json.loads(request.content.decode("utf-8"))
                return httpx.Response(200, json={"embeddings": [_double_embed(str(body.get("input", "")))]})
            return httpx.Response(404, json={"error": "not found"})

        set_inference_transport_for_tests(lambda: httpx.MockTransport(_handler))

        with factory() as db:
            def enqueue_embeddings():
                return enqueue_inference_for_library(
                    db, lib_open_id, host_id=host_id, operations=["text_embed"], trigger_mode="manual",
                )

            # The isolated synthetic library starts Off, even with an enabled host.
            assert enqueue_embeddings() == {"enqueued": 0, "skipped_reason": "inference_disabled_for_library"}
            assert embed_call_count == 0
            set_library_ai_policy(
                db, lib_open_id, processing_mode="manual", allow_unreviewed_retrieval=True,
                allow_query_embedding=True,
            )
            enq_cold = enqueue_embeddings()
            local_model_jobs_cold = enq_cold["enqueued"]
            completed_cold = 0
            for _ in range(local_model_jobs_cold):
                result = dispatch_host_jobs(db, host_id, manual=True)
                completed_cold += result["completed"]
                if not result["dispatched"] or completed_cold == local_model_jobs_cold:
                    break
            enq_warm = enqueue_embeddings()
            local_model_jobs_warm_rescan = enq_warm["enqueued"]

        tasks = [
            ("graphic brand logo", {asset_ids["brand/alpha_logo.png"]}),
            ("editable motion template", {asset_ids["motion/intro_pack.zip"]}),
            ("atmospheric smoke overlay footage", {asset_ids["random/CLIP_0942.mp4"]}),
            ("distressed dark metal texture", {asset_ids["temp/TEX_8812.png"]}),
            ("ui click audio sfx", {asset_ids["audio/ui_click_sfx.wav"]}),
        ]

        with factory() as db:
            artist_user = db.get(User, artist_id)
            search_tok, _ = create_api_token(db, artist_user, name="bench-search", scopes=["search", "preview", "download"])

        headers = {"Authorization": f"Bearer {search_tok}"}
        app = create_app()
        leaks = 0

        def _check_leaks(payload: Any) -> int:
            raw = json.dumps(payload)
            bad = 0
            if "PRIVATE_ADMIN_NOTE_M95" in raw:
                bad += 1
            for sid in secret_ids:
                if sid in raw:
                    bad += 1
            return bad

        def _score(ranked_ids: list[str], relevant: set[str]) -> tuple[float, float, float, float]:
            top5 = ranked_ids[:5]
            hit = 1.0 if any(i in relevant for i in top5) else 0.0
            recall = len(set(top5) & relevant) / max(1, len(relevant))
            mrr = 0.0
            for rank, aid in enumerate(top5, start=1):
                if aid in relevant:
                    mrr = 1.0 / rank
                    break
            top1 = 1.0 if (top5 and top5[0] in relevant) else 0.0
            return hit, recall, mrr, top1

        strategies: dict[str, dict[str, Any]] = {}
        with TestClient(app) as client:
            for strat in ("keyword_baseline", "hybrid_local_double", "compact_agent_context", "detail_by_detail", "full_catalog_dump"):
                hits, recalls, mrrs, top1s = [], [], [], []
                bytes_list, calls_list, cold_ms, warm_ms = [], [], [], []

                for pass_idx in (0, 1):
                    for q_text, rel_set in tasks:
                        ts = time.perf_counter()
                        calls = 0
                        if strat == "keyword_baseline":
                            r = client.get("/api/assets", headers=headers, params={"q": q_text, "mode": "keyword", "page_size": 5, "library_id": lib_open_id})
                            data = r.json()
                            calls = 1
                            ranked = [item["id"] for item in data.get("items", [])]
                            b_len = _utf8_bytes(data)
                        elif strat == "hybrid_local_double":
                            r = client.get("/api/assets", headers=headers, params={"q": q_text, "mode": "hybrid", "page_size": 5, "library_id": lib_open_id})
                            data = r.json()
                            calls = 1
                            ranked = [item["id"] for item in data.get("items", [])]
                            b_len = _utf8_bytes(data)
                        elif strat == "compact_agent_context":
                            r = client.post("/api/search/context", headers=headers, json={"task": q_text, "mode": "hybrid", "limit": 5, "max_bytes": 12000, "library_id": lib_open_id})
                            data = r.json()
                            calls = 1
                            ranked = [c["id"] for c in data.get("candidates", [])]
                            b_len = _utf8_bytes(data)
                        elif strat == "detail_by_detail":
                            r = client.get("/api/assets", headers=headers, params={"q": q_text, "mode": "hybrid", "page_size": 5, "library_id": lib_open_id})
                            list_data = r.json()
                            calls = 1
                            ranked = [item["id"] for item in list_data.get("items", [])]
                            details = []
                            for aid in ranked:
                                details.append(client.get(f"/api/assets/{aid}", headers=headers).json())
                                calls += 1
                            data = {"list": list_data, "details": details}
                            b_len = _utf8_bytes(data)
                        else:  # full_catalog_dump
                            r = client.get("/api/assets", headers=headers, params={"page_size": 120, "library_id": lib_open_id})
                            list_data = r.json()
                            calls = 1
                            all_ids = [item["id"] for item in list_data.get("items", [])]
                            details = []
                            for aid in all_ids:
                                details.append(client.get(f"/api/assets/{aid}", headers=headers).json())
                                calls += 1
                            data = {"list": list_data, "details": details}
                            ranked = all_ids
                            b_len = _utf8_bytes(data)

                        elapsed_ms = (time.perf_counter() - ts) * 1000.0
                        if pass_idx == 0:
                            cold_ms.append(elapsed_ms)
                            leaks += _check_leaks(data)
                            h, rec, m, t1 = _score(ranked, rel_set)
                            hits.append(h)
                            recalls.append(rec)
                            mrrs.append(m)
                            top1s.append(t1)
                            bytes_list.append(b_len)
                            calls_list.append(calls)
                        else:
                            warm_ms.append(elapsed_ms)

                avg_bytes = round(statistics.mean(bytes_list), 1)
                strategies[strat] = {
                    "hit_at_5": round(statistics.mean(hits), 3),
                    "recall_at_5": round(statistics.mean(recalls), 3),
                    "mrr": round(statistics.mean(mrrs), 3),
                    "selected_correct_rate": round(statistics.mean(top1s), 3),
                    "avg_visible_bytes": avg_bytes,
                    "avg_estimated_tokens": math.ceil(avg_bytes / 4.0),
                    "avg_depot_calls": round(statistics.mean(calls_list), 2),
                    "cold_latency_ms": round(statistics.mean(cold_ms), 2),
                    "warm_latency_ms": round(statistics.mean(warm_ms), 2),
                }

        cache_reuse_rate = 1.0 if (completed_cold == local_model_jobs_cold > 0 and local_model_jobs_warm_rescan == 0) else 0.0
        m95_summary = {
            "provider_mode": "deterministic_provider_double",
            "token_count_method": "estimated_chars_div_4",
            "task_count": len(tasks),
            "open_assets": len(open_specs),
            "restricted_assets": len(secret_ids),
            "local_model_jobs_cold": local_model_jobs_cold,
            "local_model_jobs_completed_cold": completed_cold,
            "local_model_jobs_warm_rescan": local_model_jobs_warm_rescan,
            "cache_reuse_rate": cache_reuse_rate,
            "embed_http_calls": embed_call_count,
            "unauthorized_leaks": leaks,
            "strategies": strategies,
        }

        return {
            "environment": {
                "os": platform.platform(),
                "python": platform.python_version(),
                "cpu_count": os.cpu_count(),
                "timestamp": now_iso,
            },
            "m92_workload": m92_summary,
            "m95_retrieval": m95_summary,
        }
    finally:
        set_inference_transport_for_tests(None)
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        get_settings.cache_clear()
        shutil.rmtree(base, ignore_errors=True)


def run_phase5_brief_benchmark() -> dict[str, Any]:
    """Phase 5 Gate benchmark: 30 labeled creative briefs (15 known-item + 15 obscure filenames)
    comparing keyword, human-approved descriptions, hybrid vectors (provider double), and opt-in unreviewed evidence.
    """
    from sqlalchemy import select
    from app.config import get_settings
    from app.core.security import create_api_token, hash_password
    from app.database import get_engine, get_session_factory, reset_engine_for_tests
    from app.main import create_app
    from app.models.ai import AiObservation, InferenceHost
    from app.models.asset import Asset
    from app.models.catalog import CatalogOccurrence
    from app.models.library import Library
    from app.models.user import User
    from app.services.indexer import scan_library
    from app.services.inference import (
        dispatch_host_jobs,
        enqueue_inference_for_library,
        set_library_ai_policy,
    )
    from app.services.inference_adapters import set_inference_transport_for_tests
    from app.services.search import sync_asset_fts
    from app.services.seed import ensure_schema, seed_defaults

    base = Path(tempfile.mkdtemp(prefix="depot_phase5_30briefs_"))
    data_dir = base / "data"
    root = base / "media"
    data_dir.mkdir(parents=True)
    root.mkdir(parents=True)
    db_path = data_dir / "p5.db"
    db_url = f"sqlite:///{db_path.as_posix()}"

    saved_env = {k: os.environ.get(k) for k in (
        "DEPOT_DATA_DIR", "DEPOT_DATABASE_URL", "DEPOT_DEFAULT_UNREAL_PATH",
        "DEPOT_DEFAULT_UNREAL_UNC", "DEPOT_ENRICH_ENABLED",
        "DEPOT_EXTERNAL_PROVIDERS_ENABLED", "DEPOT_ADMIN_PASSWORD",
    )}
    os.environ.update({
        "DEPOT_DATA_DIR": str(data_dir),
        "DEPOT_DATABASE_URL": db_url,
        "DEPOT_DEFAULT_UNREAL_PATH": "",
        "DEPOT_DEFAULT_UNREAL_UNC": "",
        "DEPOT_ENRICH_ENABLED": "false",
        "DEPOT_EXTERNAL_PROVIDERS_ENABLED": "false",
        "DEPOT_ADMIN_PASSWORD": "p5-bench-password",
    })

    known_specs = [
        ("brand/alpha_studio_logo.png", "alpha studio logo", "brand"),
        ("brand/monogram_emblem.png", "monogram emblem", "brand"),
        ("motion/lower_third_broadcast.zip", "lower third broadcast", "motion"),
        ("motion/kinetic_title_intro.zip", "kinetic title intro", "motion"),
        ("textures/oak_plank_albedo.png", "oak plank albedo", "texture"),
        ("textures/brushed_brass_roughness.png", "brushed brass roughness", "texture"),
        ("textures/wet_cobblestone_normal.png", "wet cobblestone normal", "texture"),
        ("audio/thunder_clap_heavy.wav", "thunder clap heavy", "audio"),
        ("audio/forest_rain_loop.wav", "forest rain loop", "audio"),
        ("audio/ui_hover_chime.wav", "ui hover chime", "audio"),
        ("docs/lighting_pipeline_guide.md", "lighting pipeline guide", "doc"),
        ("docs/color_grading_checklist.md", "color grading checklist", "doc"),
        ("models/harbor_lantern_prop.zip", "harbor lantern prop", "model"),
        ("models/industrial_crate_kit.zip", "industrial crate kit", "model"),
        ("footage/alpine_ridge_aerial.png", "alpine ridge aerial", "footage"),
    ]
    obscure_specs = [
        ("raw/CLIP_0942.png", "atmospheric smoke overlay footage", "Atmospheric white smoke vapor overlay footage on dark studio backdrop"),
        ("raw/TEX_8812.png", "distressed dark metal texture", "Distressed dark steel metal surface with oxidized rust texture"),
        ("raw/IMG_4410.png", "neon alley puddle reflection", "Rainy cyberpunk neon alley puddle reflection at dusk"),
        ("raw/IMG_4411.png", "terracotta roof tiles mediterranean", "Sunlit mediterranean terracotta clay roof tiles closeup"),
        ("raw/IMG_4412.png", "frosted glass condensation droplets", "Macro frosted window glass with morning condensation droplets"),
        ("raw/IMG_4413.png", "vintage typewriter mechanical keys", "Close up vintage brass typewriter mechanical keys"),
        ("raw/IMG_4414.png", "aurora borealis snowy pine silhouette", "Green aurora borealis over snowy pine forest silhouette"),
        ("raw/IMG_4415.png", "ceramic pottery kiln glaze cracked", "Handcrafted stoneware ceramic pottery with cracked celadon glaze"),
        ("raw/IMG_4416.png", "mossy forest boulder fern floor", "Damp mossy granite boulder surrounded by woodland ferns"),
        ("raw/IMG_4417.png", "brutalist concrete stairwell shadows", "Geometric brutalist raw concrete stairwell with sharp sunlight shadows"),
        ("raw/IMG_4418.png", "desert sand dunes wind ripples", "Golden hour desert sand dunes with fine wind ripples"),
        ("raw/IMG_4419.png", "submarine sonar radar console glow", "Dim amber submarine sonar radar control console glow"),
        ("raw/IMG_4420.png", "bioluminescent jellyfish deep ocean", "Glowing cobalt bioluminescent jellyfish floating in deep ocean"),
        ("raw/IMG_4421.png", "rusted shipping container harbor crane", "Weathered rusted red shipping container under harbor gantry crane"),
        ("raw/IMG_4422.png", "stained glass cathedral rose window", "Backlit gothic cathedral stained glass rose window mosaic"),
    ]

    for rel, _, _ in known_specs:
        p = root / rel
        if rel.endswith(".png"):
            _write_png(p, (80, 120, 160))
        elif rel.endswith(".wav"):
            _write_wav(p)
        elif rel.endswith(".zip"):
            _write_zip(p, "manifest.txt", rel.encode())
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"# {rel}\nReference guide.\n", encoding="utf-8")
    for idx, (rel, _, _) in enumerate(obscure_specs):
        _write_png(root / rel, (40 + idx * 10, 70 + idx * 5, 110))

    # Build deterministic vocabulary basis for the provider double across all 30 briefs
    vocab = sorted({
        tok
        for _, q, desc in (known_specs + obscure_specs)
        for tok in (q + " " + desc).lower().split()
        if len(tok) >= 3
    })
    vocab_idx = {w: i for i, w in enumerate(vocab)}

    def _vocab_embed(text: str) -> list[float]:
        vec = [0.01] * len(vocab)
        for tok in text.lower().replace("_", " ").replace("/", " ").split():
            if tok in vocab_idx:
                vec[vocab_idx[tok]] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [round(v / norm, 6) for v in vec]

    try:
        get_settings.cache_clear()
        reset_engine_for_tests(db_url)
        ensure_schema(get_engine())
        get_settings().ensure_directories()
        factory = get_session_factory()

        with factory() as db:
            seed_defaults(db)
            lib = Library(name="Phase5 Bench", library_type="automatic", root_path=str(root), health_status="online")
            user = User(
                username="p5_bench", email="p5@local.depot", display_name="P5 Bench",
                password_hash=hash_password("p5-pass"), role="user", is_active=True,
            )
            db.add_all([lib, user])
            db.flush()
            lib_id = lib.id
            user_id = user.id
            scan_library(db, lib_id, compute_dir_sizes=False)
            for occurrence in db.scalars(
                select(CatalogOccurrence).join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
                .where(Asset.library_id == lib_id, CatalogOccurrence.member_key == "")
            ):
                occurrence.allowed_operations_json = '["search","preview","download","analyze"]'
            asset_by_rel = {
                a.relative_path: a.id
                for a in db.scalars(select(Asset).where(Asset.library_id == lib_id)).all()
            }
            tok, _ = create_api_token(db, user, name="p5-tok", scopes=["search"])

        headers = {"Authorization": f"Bearer {tok}"}

        def _eval_mode(client: TestClient, mode: str) -> dict[str, float]:
            known_hits, obscure_hits = [], []
            for rel, q_text, _ in known_specs:
                r = client.get("/api/assets", headers=headers, params={"q": q_text, "mode": mode, "page_size": 5, "library_id": lib_id})
                top5 = [it["id"] for it in r.json().get("items", [])[:5]]
                known_hits.append(1.0 if asset_by_rel[rel] in top5 else 0.0)
            for rel, q_text, _ in obscure_specs:
                r = client.get("/api/assets", headers=headers, params={"q": q_text, "mode": mode, "page_size": 5, "library_id": lib_id})
                top5 = [it["id"] for it in r.json().get("items", [])[:5]]
                obscure_hits.append(1.0 if asset_by_rel[rel] in top5 else 0.0)
            all_hits = known_hits + obscure_hits
            return {
                "overall_hit_at_5": round(statistics.mean(all_hits), 3),
                "known_item_hit_at_5": round(statistics.mean(known_hits), 3),
                "obscure_item_hit_at_5": round(statistics.mean(obscure_hits), 3),
            }

        results: dict[str, Any] = {}
        app = create_app()
        with TestClient(app) as client:
            # 1. Pure keyword baseline (no AI observations, no reviewed descriptions)
            results["keyword_baseline"] = _eval_mode(client, "keyword")

            # 2. Seed unreviewed observations for the 15 obscure items -> test opt-in unreviewed evidence
            now_iso = datetime.now(timezone.utc).isoformat()
            with factory() as db:
                set_library_ai_policy(db, lib_id, processing_mode="manual", allow_unreviewed_retrieval=True)
                for rel, _, desc in obscure_specs:
                    aid = asset_by_rel[rel]
                    a = db.get(Asset, aid)
                    db.add(AiObservation(
                        id=str(uuid4()), asset_id=aid, source_revision=a.content_fingerprint or "",
                        modality="vision", provider="ollama", model="double-vl", prompt_revision="v1",
                        short_description=desc, structured_json=json.dumps({"short_description": desc, "confidence": 0.9}),
                        confidence=0.9, status="active", created_at=now_iso,
                    ))
                db.commit()
            results["opt_in_unreviewed"] = _eval_mode(client, "keyword")

            # 3. Disable unreviewed retrieval, approve descriptions into canonical Asset.description + FTS
            with factory() as db:
                set_library_ai_policy(db, lib_id, allow_unreviewed_retrieval=False)
                for rel, _, desc in obscure_specs:
                    a = db.get(Asset, asset_by_rel[rel])
                    a.description = desc
                    sync_asset_fts(db, a.id)
                db.commit()
            results["approved_descriptions"] = _eval_mode(client, "keyword")

            # 4. Hybrid mode with deterministic provider double vectors
            with factory() as db:
                host = InferenceHost(
                    id=str(uuid4()), name="P5 Double", provider="ollama",
                    endpoint_url="http://127.0.0.1:11434", enabled=True, paused=False,
                    enabled_operations_json='["text_embed"]', models_json='{"text_embed":"double-emb"}',
                    schedule_mode="immediate", window_timezone="UTC", window_start_hour=0, window_end_hour=24,
                    max_active_jobs=8, max_queue_depth=256, max_input_bytes=4194304, max_pixels=2073600,
                    batch_size=1, timeout_seconds=10.0, max_retries=1, rate_limit_rpm=60,
                    created_at=now_iso, updated_at=now_iso,
                )
                db.add(host)
                db.commit()
                host_id = host.id

            def _handler(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content)
                return httpx.Response(200, json={"embeddings": [_vocab_embed(str(body.get("input", "")))]})

            set_inference_transport_for_tests(lambda: httpx.MockTransport(_handler))
            with factory() as db:
                enqueue_inference_for_library(db, lib_id, host_id=host_id, operations=["text_embed"])
                for _ in range(10):
                    if dispatch_host_jobs(db, host_id, manual=True)["dispatched"] == 0:
                        break
            results["hybrid_provider_double"] = _eval_mode(client, "hybrid")

        obscure_gain_pp = round(
            (results["approved_descriptions"]["obscure_item_hit_at_5"] - results["keyword_baseline"]["obscure_item_hit_at_5"]) * 100.0,
            1,
        )
        known_regression = results["approved_descriptions"]["known_item_hit_at_5"] < results["keyword_baseline"]["known_item_hit_at_5"]
        return {
            "brief_count": len(known_specs) + len(obscure_specs),
            "known_item_briefs": len(known_specs),
            "obscure_item_briefs": len(obscure_specs),
            "provider_mode": "deterministic_provider_double",
            "real_approved_llm_host_verified": False,
            "obscure_hit_at_5_gain_pp": obscure_gain_pp,
            "known_item_regression": known_regression,
            "modes": results,
        }
    finally:
        set_inference_transport_for_tests(None)
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        get_settings.cache_clear()
        shutil.rmtree(base, ignore_errors=True)


def main() -> None:
    if "--phase5" in sys.argv:
        print(json.dumps(run_phase5_brief_benchmark(), indent=2))
        return
    report = run_m9_benchmark(workload_files=120)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
