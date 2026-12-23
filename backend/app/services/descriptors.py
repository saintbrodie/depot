"""Parsers for Unreal Engine descriptors (.uproject, .uplugin, VaultCache) and version strings."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Matches UE version ranges like "5.3-5.5" or single versions like "4.27", "5.4", "5.4+"
_UE_RANGE_RE = re.compile(r"(?<!\d)([45])\.(\d{1,2})\s*[-–]\s*(?:([45])\.)?(\d{1,2})(?!\d)")
_UE_SINGLE_RE = re.compile(r"(?<![vV\d.])([45]\.\d{1,2})(?:\+)?(?!\d|\.\d)")
_UE_PREFIX_RE = re.compile(r"(?:UE|ue)[_\s-]?([45]\.\d{1,2})(?:\+)?")
_MACOS_PUA_RE = re.compile(r"[\uf000-\uf8ff]+")
_TRAILING_VERSION_NOISE_RE = re.compile(
    r"(?:\s*(?:[,(\[]?\s*(?:UE|ue)?\s*[45]\.\d{1,2}(?:\s*[-–]\s*[45]?\.\d{1,2}|\+)?\s*[)\]]?)+\s*)+$"
)
_EPIC_MARKETPLACE_PROTO_RE = re.compile(r"^com\.epicgames\.launcher://ue/marketplace/product/([a-zA-Z0-9-]+)")
_ARCHIVE_HASH_SUFFIX_RE = re.compile(r"-[a-z0-9]{6}$")


@dataclass
class DescriptorInfo:
    descriptor_type: str  # uproject | uplugin | vaultcache
    file_name: str
    friendly_name: str | None = None
    description: str | None = None
    author: str | None = None
    author_url: str | None = None
    docs_url: str | None = None
    marketplace_url: str | None = None
    engine_version: str | None = None
    version_name: str | None = None
    category: str | None = None
    modules: list[str] = field(default_factory=list)
    plugins: list[str] = field(default_factory=list)
    raw_summary: dict[str, Any] = field(default_factory=dict)


def _normalize_engine_version(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    m = re.match(r"([45]\.\d{1,2})", raw.strip())
    return m.group(1) if m else None


def _convert_marketplace_url(url: str | None) -> str | None:
    if not url or not isinstance(url, str):
        return None
    url = url.strip()
    if not url:
        return None
    m = _EPIC_MARKETPLACE_PROTO_RE.match(url)
    if m:
        return f"https://www.unrealengine.com/marketplace/en-US/product/{m.group(1)}"
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return None


def parse_ue_descriptor(path: Path) -> DescriptorInfo | None:
    """Safely parse a .uproject or .uplugin JSON file."""
    ext = path.suffix.lower()
    if ext not in (".uproject", ".uplugin"):
        return None
    dtype = "uproject" if ext == ".uproject" else "uplugin"
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
        # UE JSON occasionally has trailing commas; handle cleanly
        cleaned = re.sub(r",\s*([}\]])", r"\1", raw)
        data = json.loads(cleaned)
    except Exception:
        return DescriptorInfo(descriptor_type=dtype, file_name=path.name)

    if not isinstance(data, dict):
        return DescriptorInfo(descriptor_type=dtype, file_name=path.name)

    engine_ver = _normalize_engine_version(data.get("EngineVersion") or data.get("EngineAssociation"))
    modules = [
        m.get("Name")
        for m in (data.get("Modules") or [])
        if isinstance(m, dict) and isinstance(m.get("Name"), str)
    ]
    plugins = [
        p.get("Name")
        for p in (data.get("Plugins") or [])
        if isinstance(p, dict) and isinstance(p.get("Name"), str)
    ]

    info = DescriptorInfo(
        descriptor_type=dtype,
        file_name=path.name,
        friendly_name=(data.get("FriendlyName") or "").strip() or None,
        description=(data.get("Description") or "").strip() or None,
        author=(data.get("CreatedBy") or "").strip() or None,
        author_url=(data.get("CreatedByURL") or "").strip() or None,
        docs_url=(data.get("DocsURL") or "").strip() or None,
        marketplace_url=_convert_marketplace_url(data.get("MarketplaceURL")),
        engine_version=engine_ver,
        version_name=(str(data.get("VersionName")).strip() if data.get("VersionName") is not None else None) or None,
        category=(data.get("Category") or "").strip() or None,
        modules=modules[:30],
        plugins=plugins[:30],
    )
    info.raw_summary = {
        "descriptor_type": dtype,
        "descriptor_file": path.name,
        "friendly_name": info.friendly_name,
        "version_name": info.version_name,
        "engine_version": info.engine_version,
        "category": info.category,
        "can_contain_content": bool(data.get("CanContainContent", False)),
        "is_beta": bool(data.get("IsBetaVersion", False)),
        "modules": info.modules,
        "required_plugins": info.plugins,
        "docs_url": info.docs_url,
    }
    return info


def is_epic_vault_manifest(path: Path) -> bool:
    """Detect Epic Games Launcher binary/JSON manifest header (read-only first 16 bytes)."""
    try:
        with path.open("rb") as f:
            head = f.read(16)
        if len(head) < 4:
            return False
        # Epic binary manifest magic 0x44BEC00C (little-endian: 0c c0 be 44)
        if head[:4] == b"\x0c\xc0\xbe\x44":
            return True
        if head.lstrip().startswith(b"{"):
            return True
    except OSError:
        return False
    return False


def extract_ue_versions(text: str) -> list[str]:
    """Extract sorted unique Unreal Engine version strings from names/paths."""
    if not text:
        return []
    found: set[str] = set()

    # Expand ranges like 5.3-5.5 -> 5.3, 5.4, 5.5
    for m in _UE_RANGE_RE.finditer(text):
        maj1, min1 = int(m.group(1)), int(m.group(2))
        maj2 = int(m.group(3)) if m.group(3) else maj1
        min2 = int(m.group(4))
        if maj1 == maj2 and 0 <= min1 <= min2 <= 27 and (min2 - min1) <= 12:
            for minor in range(min1, min2 + 1):
                found.add(f"{maj1}.{minor}")
        else:
            found.add(f"{maj1}.{min1}")
            found.add(f"{maj2}.{min2}")

    for m in _UE_PREFIX_RE.finditer(text):
        ver = m.group(1)
        maj, minor = map(int, ver.split("."))
        if (maj == 4 and 0 <= minor <= 27) or (maj == 5 and 0 <= minor <= 9):
            found.add(ver)

    for m in _UE_SINGLE_RE.finditer(text):
        ver = m.group(1)
        maj, minor = map(int, ver.split("."))
        if (maj == 4 and 0 <= minor <= 27) or (maj == 5 and 0 <= minor <= 9):
            found.add(ver)

    def _sort_key(v: str) -> tuple[int, int]:
        a, b = v.split(".")
        return int(a), int(b)

    return sorted(found, key=_sort_key)


def clean_asset_title(raw_name: str) -> str:
    """Turn a folder or archive name into a clean, readable asset title."""
    name = _MACOS_PUA_RE.sub(" ", raw_name)
    # Strip multi-part archive suffixes and standard archive extensions
    name = re.sub(r"\.(7z|zip|rar)\.\d{3}$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\.part\d+\.rar$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\.(zip|rar|7z|tar\.gz|tgz|tar|gz)$", "", name, flags=re.IGNORECASE)
    # Strip random 6-char download hash suffix like -zqelqw
    name = _ARCHIVE_HASH_SUFFIX_RE.sub("", name)
    # Strip common trailing markers
    name = re.sub(r"\s+Unreal Engine\s*$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\s*[_|–-]\s*Fab\s*$", "", name, flags=re.IGNORECASE)
    # Replace underscores when no spaces exist
    if " " not in name and "_" in name:
        name = name.replace("_", " ")
    # Clean trailing UE versions
    stripped = _TRAILING_VERSION_NOISE_RE.sub("", name).strip(" -_,.")
    # Collapse repeated whitespace
    result = re.sub(r"\s+", " ", stripped or name).strip(" -_,.")
    return result or raw_name


def slugify(text: str) -> str:
    cleaned = _MACOS_PUA_RE.sub("", text).lower()
    cleaned = re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")
    return cleaned[:200] or "asset"
