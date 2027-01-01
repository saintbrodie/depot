"""Application configuration backed by environment variables and .env files."""

from __future__ import annotations

import shutil
from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DEPOT_",
        env_file=(str(PROJECT_ROOT / ".env"), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Server
    host: str = "127.0.0.1"
    port: int = 8000
    expose_lan: bool = False
    debug: bool = False

    # Application storage (kept strictly separate from source asset libraries)
    data_dir: str = str(PROJECT_ROOT / "data")
    database_url: str = ""

    # Security & authentication
    secret_key: str = "change-this-secret-key-in-production"
    auth_enabled: bool = True
    session_hours: int = 72
    cookie_secure: bool = False
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://127.0.0.1:8000"

    # Initial admin user
    admin_username: str = "admin"
    admin_email: str = "admin@local.depot"
    admin_display_name: str = "Administrator"
    admin_password: str = "depot-admin-change-me"

    # Preconfigured initial Unreal Engine library (optional; configure in UI or .env)
    default_unreal_name: str = "Unreal Engine"
    default_unreal_path: str = ""
    default_unreal_unc: str = ""

    # Performance & cache limits
    archive_cache_max_gb: float = Field(default=20.0, ge=0.5)
    archive_compression_level: int = Field(default=1, ge=0, le=9)
    max_concurrent_compressions: int = Field(default=2, ge=1, le=8)
    scan_concurrency: int = Field(default=2, ge=1, le=16)
    compute_dir_sizes: bool = True
    dir_size_timeout_sec: float = Field(default=2.5, ge=0.2)
    max_manifest_entries: int = Field(default=2500, ge=100, le=20000)
    folder_bundle_max_mib: int = Field(default=128, ge=1, le=1024)
    folder_bundle_timeout_seconds: float = Field(default=30, gt=0, le=120)
    prepared_package_max_mib: int = Field(default=2048, ge=1, le=16384)
    prepared_package_cache_mib: int = Field(default=8192, ge=1, le=65536)
    prepared_package_max_files: int = Field(default=20000, ge=1, le=20000)
    prepared_package_timeout_seconds: float = Field(default=900, gt=0, le=7200)
    prepared_package_ttl_seconds: int = Field(default=86400, ge=1, le=604800)
    prepared_package_user_limit: int = Field(default=2, ge=1, le=16)
    client_mapping_user_ids: str = ""
    zip_manifest_max_mib: int = Field(default=2048, ge=1, le=4096)
    zip_export_max_mib: int = Field(default=128, ge=1, le=1024)
    zip_export_timeout_seconds: float = Field(default=45, gt=0, le=300)
    zip_export_cache_mib: int = Field(default=512, ge=1, le=8192)
    zip_export_ttl_seconds: int = Field(default=86400, ge=1, le=604800)
    zip_export_queue_limit: int = Field(default=24, ge=1, le=256)

    # Metadata enrichment (Phase 1C: external provider requests blocked by default pending Milestone M)
    enrich_enabled: bool = False
    external_providers_enabled: bool = False
    enrich_rate_limit_sec: float = Field(default=1.5, ge=0.2)
    enrich_timeout_sec: float = Field(default=12.0, ge=2.0)

    # Optional external tools and decoders
    sevenzip_path: str = ""
    optional_decoders_enabled: bool = True
    ffmpeg_path: str = ""
    ffprobe_path: str = ""
    blender_path: str = ""
    blender_render_enabled: bool = False
    video_proxy_enabled: bool = False
    derivative_max_concurrency: int = Field(default=1, ge=1, le=8)
    derivative_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    derivative_cache_max_mib: int = Field(default=512, ge=1, le=16384)
    derivative_max_input_mib: int = Field(default=512, ge=1, le=8192)
    max_image_pixels: int = Field(default=200_000_000, ge=1_000_000, le=500_000_000)

    # Local and LAN semantic/vision inference
    semantic_provider: str = "none"
    semantic_endpoint: str = ""
    semantic_model: str = ""
    approved_inference_hosts: str = ""
    inference_max_active_jobs: int = Field(default=4, ge=1, le=32)
    rrf_k: int = Field(default=60, ge=1, le=1000)

    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir)
        if not p.is_absolute():
            p = (PROJECT_ROOT / p).resolve()
        return p

    @property
    def thumbnails_dir(self) -> Path:
        return self.data_path / "thumbnails"

    @property
    def archive_cache_dir(self) -> Path:
        return self.data_path / "archive_cache"

    @property
    def logs_dir(self) -> Path:
        return self.data_path / "logs"

    @property
    def db_file(self) -> Path:
        return self.data_path / "depot.db"

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        db_posix = self.db_file.resolve().as_posix()
        return f"sqlite:///{db_posix}"

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def resolved_sevenzip_path(self) -> str | None:
        if self.sevenzip_path and Path(self.sevenzip_path).is_file():
            return self.sevenzip_path
        found = shutil.which("7z") or shutil.which("7za") or shutil.which("7zz")
        if found:
            return found
        candidates = [
            Path(r"C:\Program Files\7-Zip\7z.exe"),
            Path(r"C:\Program Files (x86)\7-Zip\7z.exe"),
            Path.home() / "scoop" / "shims" / "7z.exe",
            Path("/opt/homebrew/bin/7zz"),
            Path("/opt/homebrew/bin/7z"),
            Path("/usr/local/bin/7zz"),
            Path("/usr/local/bin/7z"),
            Path("/usr/bin/7z"),
            Path("/usr/bin/7za"),
        ]
        for c in candidates:
            if c.is_file():
                return str(c)
        return None

    @property
    def resolved_ffmpeg_path(self) -> str | None:
        if self.ffmpeg_path and Path(self.ffmpeg_path).is_file():
            return self.ffmpeg_path
        found = shutil.which("ffmpeg")
        if found:
            return found
        for c in (
            Path("/opt/homebrew/bin/ffmpeg"),
            Path("/usr/local/bin/ffmpeg"),
            Path("/usr/bin/ffmpeg"),
        ):
            if c.is_file():
                return str(c)
        return None

    @property
    def resolved_ffprobe_path(self) -> str | None:
        if self.ffprobe_path and Path(self.ffprobe_path).is_file():
            return self.ffprobe_path
        found = shutil.which("ffprobe")
        if found:
            return found
        for c in (
            Path("/opt/homebrew/bin/ffprobe"),
            Path("/usr/local/bin/ffprobe"),
            Path("/usr/bin/ffprobe"),
        ):
            if c.is_file():
                return str(c)
        return None

    @property
    def resolved_blender_path(self) -> str | None:
        if self.blender_path and Path(self.blender_path).is_file():
            return self.blender_path
        found = shutil.which("blender")
        if found:
            return found
        for c in (
            Path("/Applications/Blender.app/Contents/MacOS/Blender"),
            Path("/opt/homebrew/bin/blender"),
            Path("/usr/local/bin/blender"),
            Path("/usr/bin/blender"),
        ):
            if c.is_file():
                return str(c)
        return None

    def ensure_directories(self) -> None:
        for d in (self.data_path, self.thumbnails_dir, self.archive_cache_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)


_process_settings: Settings | None = None


def set_process_settings(settings: Settings) -> None:
    """Use the supervising application's settings in a freshly spawned worker."""
    global _process_settings
    _process_settings = settings
    get_settings.cache_clear()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return _process_settings if _process_settings is not None else Settings()
