"""Database model exports for Alembic and application imports."""

from app.models import ai as _ai  # noqa: F401 - register local AI tables on CatalogBase
from app.models import universal as _universal  # noqa: F401 - register M8 universal UI tables on CatalogBase
from app.models.asset import (
    Asset,
    AssetEmbedding,
    AssetFileManifest,
    AssetLink,
    AssetPreview,
    AssetVersion,
)
from app.models.job import AppSetting, BackgroundJob, DownloadHistory
from app.models.library import Library, LibraryRelocationLog
from app.models.taxonomy import (
    AssetNote,
    AssetTag,
    Category,
    Collection,
    CollectionAsset,
    Favorite,
    Tag,
)
from app.models.user import ApiToken, AuditLog, User, UserSession

__all__ = [
    "Library",
    "LibraryRelocationLog",
    "Asset",
    "AssetVersion",
    "AssetLink",
    "AssetPreview",
    "AssetFileManifest",
    "AssetEmbedding",
    "Category",
    "Tag",
    "AssetTag",
    "Collection",
    "CollectionAsset",
    "Favorite",
    "AssetNote",
    "User",
    "UserSession",
    "ApiToken",
    "AuditLog",
    "BackgroundJob",
    "DownloadHistory",
    "AppSetting",
]
