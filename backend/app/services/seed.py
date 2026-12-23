"""Idempotent database bootstrap seeding: categories, default library, admin, settings."""

from __future__ import annotations

import json
import logging

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.security import hash_password
from app.database import Base
from app.models import AppSetting, Category, Library, User

logger = logging.getLogger(__name__)

DEFAULT_CATEGORIES = [
    ("environments", "Environments", "Levels, biomes, architecture, and world scenes", "mountain", "#10b981", 10),
    ("props", "Props", "Individual meshes, furniture, foliage, and environment dressing", "box", "#38bdf8", 20),
    ("characters", "Characters", "Playable heroes, NPCs, creatures, and modular rigs", "user", "#a78bfa", 30),
    ("vehicles", "Vehicles", "Cars, aircraft, ships, drones, and military vehicles", "truck", "#f59e0b", 40),
    ("weapons", "Weapons", "Firearms, melee gear, attachments, and military equipment", "crosshair", "#ef4444", 50),
    ("materials", "Materials", "Shaders, master materials, decals, and surface systems", "layers", "#ec4899", 60),
    ("textures", "Textures", "PBR texture sets, trim sheets, HDRIs, and atlases", "grid", "#14b8a6", 70),
    ("animations", "Animations", "Mocap packs, locomotion, combat, and IK systems", "activity", "#6366f1", 80),
    ("vfx", "VFX", "Niagara effects, smoke, explosions, shaders, and post-process", "sparkles", "#fb923c", 90),
    ("audio", "Audio", "SFX, ambience, foley, and music packs", "volume-2", "#22d3ee", 100),
    ("blueprints", "Blueprints", "Systems, cameras, AI, UI kits, VR, and gameplay templates", "cpu", "#84cc16", 110),
    ("plugins", "Plugins", "C++ and editor plugins, tools, and pipeline utilities", "plug", "#eab308", 120),
    ("complete-projects", "Complete Projects", "Full UE projects, bundles, and studio packs", "folder-archive", "#f43f5e", 130),
    ("miscellaneous", "Miscellaneous", "Uncategorized assets and supporting resources", "archive", "#94a3b8", 140),
]

DEFAULT_APP_SETTINGS = {
    "archive_cache_max_gb": (20.0, "Maximum disk space (GB) reserved for cached on-demand ZIP archives"),
    "archive_compression_level": (1, "ZIP compression level for extracted folders (0=store, 1=fast, 6=balanced)"),
    "max_concurrent_compressions": (2, "Maximum simultaneous on-demand ZIP compression jobs"),
    "scan_concurrency": (4, "Default parallel directory inspection concurrency"),
    "enrich_enabled": (True, "Enable automatic public store metadata enrichment when internet is available"),
    "enrich_rate_limit_sec": (1.5, "Minimum delay (seconds) between requests to the same marketplace host"),
    "compute_dir_sizes": (True, "Calculate extracted directory sizes during indexing (bounded by timeout)"),
    "dir_size_timeout_sec": (2.5, "Per-asset directory size walk timeout in seconds"),
    "max_manifest_entries": (2500, "Maximum files recorded in an asset package manifest"),
    "auth_required": (True, "Require login to access Depot (disable for open internal LAN access)"),
    "no_login_role": ("user", "Visitor access level in No-Login Mode: 'user' (read-only visitors, admin locked behind password) or 'admin' (open admin for solo use)"),
    "allow_self_registration": (False, "Show 'New User' self-registration tab on the sign-in screen"),
    "expose_to_lan": (False, "Bind server to 0.0.0.0 so other devices on your LAN can access Depot"),
    "server_port": (8000, "TCP port Depot listens on (1-65535; recommended 1024-65535)"),
}

FTS5_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS assets_fts USING fts5(
    asset_id UNINDEXED,
    title,
    original_name,
    description,
    publisher,
    category_name,
    subcategory,
    tags_text,
    filenames_text,
    technical_text,
    notes_text,
    tokenize='unicode61 remove_diacritics 2'
);
"""


def ensure_schema(engine) -> None:
    """Create missing tables and FTS5 table safely (in addition to Alembic)."""
    Base.metadata.create_all(bind=engine)
    if engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            conn.execute(text(FTS5_SQL))


def seed_defaults(db: Session) -> None:
    """Idempotently populate default categories, settings, admin user, and Unreal library."""
    settings = get_settings()

    # 1. Categories
    existing_slugs = {c.slug for c in db.scalars(select(Category)).all()}
    for slug, name, description, icon, color, sort_order in DEFAULT_CATEGORIES:
        if slug not in existing_slugs:
            db.add(
                Category(
                    slug=slug,
                    name=name,
                    description=description,
                    icon=icon,
                    color=color,
                    sort_order=sort_order,
                    is_system=True,
                )
            )

    # 2. Default App Settings
    existing_keys = {s.key for s in db.scalars(select(AppSetting)).all()}
    for key, (val, desc) in DEFAULT_APP_SETTINGS.items():
        if key not in existing_keys:
            if key == "server_port":
                val = settings.port
            elif key == "expose_to_lan":
                val = settings.expose_lan
            db.add(AppSetting(key=key, value_json=json.dumps(val), description=desc))

    # 3. Initial Admin User
    has_admin = db.scalar(select(User).where(User.role == "admin"))
    if has_admin is None:
        is_default_pw = settings.admin_password == "depot-admin-change-me"
        db.add(
            User(
                username=settings.admin_username,
                email=settings.admin_email,
                display_name=settings.admin_display_name,
                password_hash=hash_password(settings.admin_password),
                role="admin",
                is_active=True,
                auth_provider="local",
                must_change_password=is_default_pw,
            )
        )
        logger.info("Seeded initial admin user '%s'", settings.admin_username)

    # 4. Preconfigured Initial Unreal Engine Library (only when configured)
    existing_lib = db.scalar(select(Library))
    if existing_lib is None and settings.default_unreal_path.strip():
        db.add(
            Library(
                name=settings.default_unreal_name,
                library_type="unreal",
                root_path=settings.default_unreal_path.strip(),
                unc_path=settings.default_unreal_unc.strip() or None,
                access_mode="read_only",
                enabled=True,
                health_status="unknown",
                scan_concurrency=settings.scan_concurrency,
                discovery_config_json="{}",
            )
        )
        logger.info("Seeded initial library '%s' -> %s", settings.default_unreal_name, settings.default_unreal_path)

    db.commit()
