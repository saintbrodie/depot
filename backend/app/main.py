"""Depot FastAPI application entrypoint."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
import warnings

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image

from app.api import admin, ai, assets, auth, capabilities, covers, downloads, exports, libraries, library_sets, media, organization, packages, photos, source_review
from app.config import PROJECT_ROOT, get_settings
from app.core.logging import setup_logging
from app.core.token_activity import token_activity_writer
from app.database import get_engine, get_session_factory
from app.services.library_sets import SetUnavailable
from app.services.jobs import job_worker
from app.services.schema import catalog_lock, catalog_path
from app.services.seed import ensure_schema, seed_defaults


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    Image.MAX_IMAGE_PIXELS = settings.max_image_pixels
    warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)
    engine = get_engine()
    with catalog_lock(catalog_path(engine)):
        ensure_schema(engine, locked=True)
        settings.ensure_directories()
        setup_logging(settings.logs_dir, debug=settings.debug)
        factory = get_session_factory()
        with factory() as db:
            seed_defaults(db)
        with token_activity_writer(engine):
            await job_worker.start()
            try:
                yield
            finally:
                await job_worker.stop()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Depot — Creative Asset Library",
        version="0.1.0",
        description="Self-hosted creative asset library for browsing, organizing, and previewing your folders.",
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+|[a-zA-Z0-9-]+)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health", tags=["system"])
    def health():
        return {"status": "ok", "service": "depot", "version": "0.1.0"}

    app.include_router(auth.router)
    @app.exception_handler(SetUnavailable)
    async def missing_set(request, exc):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    app.include_router(libraries.router)
    app.include_router(library_sets.router)
    app.include_router(assets.router)
    app.include_router(covers.router)
    app.include_router(capabilities.router)
    app.include_router(assets.search_router)
    app.include_router(assets.items_router)
    app.include_router(downloads.router)
    app.include_router(media.router)
    app.include_router(organization.router)
    app.include_router(photos.router)
    app.include_router(admin.router)
    app.include_router(admin.jobs_router)
    app.include_router(admin.health_router)
    app.include_router(exports.router)
    app.include_router(packages.router)
    app.include_router(source_review.router)
    app.include_router(ai.router)

    # Serve built React SPA if present
    frontend_dist = PROJECT_ROOT / "frontend" / "dist"
    if frontend_dist.is_dir():
        static_dir = frontend_dist / "static"
        if static_dir.is_dir():
            app.mount("/static", StaticFiles(directory=str(static_dir)), name="static-assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            candidate = (frontend_dist / full_path).resolve()
            if full_path and candidate.is_file() and str(candidate).startswith(str(frontend_dist.resolve())):
                return FileResponse(candidate)
            return FileResponse(frontend_dist / "index.html")

    return app


app = create_app()
