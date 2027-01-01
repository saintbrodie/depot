"""Respectful public store metadata enrichment, in-memory ZIP preview extraction, and local tagging.

Never bypasses authentication, paywalls, CAPTCHAs, or anti-bot protections.
Never writes to or extracts into read-only source asset libraries.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import io
import json
import logging
import os
import re
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.path_guard import safe_resolve_under_root
from app.models.asset import Asset, AssetLink, AssetPreview
from app.models.catalog import CatalogItem
from app.models.job import AppSetting
from app.models.library import Library
from app.models.taxonomy import AssetTag, Tag
from app.services.descriptors import extract_ue_versions, slugify
from app.services.search import bump_catalog_generation, sync_asset_fts
from app.services.shortcuts import detect_marketplace, extract_fab_listing_id, normalize_url

logger = logging.getLogger(__name__)

# ---- Provider-neutral ProductRecord v1 contract (Phase 2A / Milestone M) ----

PRODUCT_RECORD_SCHEMA_VERSION = "1"


@dataclass(frozen=True, slots=True)
class FieldObservation:
    source: str
    observed_at: str
    evidence: str
    status: str = "active"  # active | stale | revoked | superseded


@dataclass(frozen=True, slots=True)
class ArtworkDescriptor:
    media_type: str  # image | video
    sort_order: int
    public_reference: str
    attribution: str | None = None
    permitted_operations: tuple[str, ...] = ()
    expires_at: str | None = None


@dataclass(frozen=True, slots=True)
class CompatibilityClaim:
    application: str
    version_range: str | None = None
    evidence: str = ""


@dataclass(frozen=True, slots=True)
class ReleaseDescriptor:
    release_id: str | None = None
    label: str = ""
    released_at: str | None = None


@dataclass(frozen=True, slots=True)
class CreatorCredit:
    name: str
    role: str = "creator"


@dataclass(frozen=True, slots=True)
class ProductRecord:
    schema_version: str = PRODUCT_RECORD_SCHEMA_VERSION
    provider: str = ""
    provider_product_id: str | None = None
    canonical_url: str = ""
    title: str | None = None
    description: str | None = None
    creator_credits: tuple[CreatorCredit, ...] = ()
    original_publisher: str | None = None
    marketplace: str | None = None
    categories: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    listed_compatibility: tuple[CompatibilityClaim, ...] = ()
    releases: tuple[ReleaseDescriptor, ...] = ()
    listing_license_text: str | None = None
    listing_license_reference: str | None = None
    permitted_artwork: tuple[ArtworkDescriptor, ...] = ()
    source_url: str = ""
    access_method: str = "local_only"
    fetched_at: str | None = None
    expires_at: str | None = None
    policy_revision: str = "disabled"
    partial_coverage: bool = True
    field_observations: dict[str, FieldObservation] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProviderIdentification:
    provider_key: str
    canonical_url: str
    product_id: str | None
    recognition_evidence: str


_PROVIDER_APPROVED_OPERATIONS: dict[str, frozenset[str]] = {
    "fab": frozenset(),
    "polyhaven": frozenset(),
    "sketchfab": frozenset(),
    "generic": frozenset(),
}


def identify(reference: str) -> ProviderIdentification:
    """Pure local normalization of a URL or identifier reference. Makes zero network calls."""
    cleaned = (reference or "").strip()
    if not cleaned:
        return ProviderIdentification("unknown", "", None, "empty_reference")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https"):
        return ProviderIdentification("unknown", cleaned, None, "non_http_reference")
    canonical = normalize_url(cleaned)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    if host in ("fab.com", "www.fab.com"):
        pid = extract_fab_listing_id(canonical)
        if pid:
            return ProviderIdentification("fab", f"https://www.fab.com/listings/{pid}", pid, "fab_listing_uuid")
        return ProviderIdentification("fab", canonical, None, "fab_host_reference")
    if host in ("polyhaven.com", "www.polyhaven.com") and path.startswith("/a/"):
        slug = path.split("/a/", 1)[1].strip("/").split("/", 1)[0]
        if slug:
            return ProviderIdentification("polyhaven", f"https://polyhaven.com/a/{slug}", slug, "polyhaven_asset_slug")
    if host in ("sketchfab.com", "www.sketchfab.com") and ("/3d-models/" in path or "/models/" in path):
        seg = "/3d-models/" if "/3d-models/" in path else "/models/"
        tail = path.split(seg, 1)[1].strip("/").split("/", 1)[0]
        m = re.search(r"([0-9a-f]{32})$", tail.lower())
        pid = m.group(1) if m else None
        return ProviderIdentification("sketchfab", canonical, pid, "sketchfab_model_url")
    provider = detect_marketplace(canonical)
    return ProviderIdentification(provider if provider != "other" else "unknown", canonical, None, "host_reference")

USER_AGENT = "DepotAssetLibrary/0.1 (Internal read-only asset catalog metadata fetcher)"
_OG_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?P<key>og:[^"\']+|twitter:[^"\']+|description)["\'][^>]+content=["\'](?P<val>[^"\']*)["\']',
    re.IGNORECASE,
)
_OG_REV_RE = re.compile(
    r'<meta[^>]+content=["\'](?P<val>[^"\']*)["\'][^>]+(?:property|name)=["\'](?P<key>og:[^"\']+|twitter:[^"\']+|description)["\']',
    re.IGNORECASE,
)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_JSONLD_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_CHALLENGE_HINTS = (
    "cf-browser-verification",
    "challenge-platform",
    "captcha",
    "verify you are human",
    "attention required! | cloudflare",
    "just a moment...",
)
_STOP_WORDS = {
    "the", "and", "for", "with", "pack", "asset", "assets", "bundle", "vol",
    "volume", "ue", "ue4", "ue5", "unreal", "engine", "pro", "v1", "v2", "v3",
    "v4", "v5", "free", "complete", "ultimate", "edition", "collection", "set",
}
_VIGILANTE_CLASS_MAP = {
    "aa": ("Anti-Aircraft", "Air defense / anti-aircraft system"),
    "airtanker": ("Air Tanker", "Aerial refueling tanker aircraft"),
    "apc": ("APC", "Armored personnel carrier"),
    "arty": ("Artillery", "Field artillery weapon system"),
    "bomb": ("Munition", "Aerial bomb / munition"),
    "bomber": ("Bomber", "Military bomber aircraft"),
    "cargo": ("Cargo Aircraft", "Military transport aircraft"),
    "command": ("Command Vehicle", "Mobile command and control vehicle"),
    "fighter": ("Fighter Jet", "Tactical fighter aircraft"),
    "heli": ("Helicopter", "Military rotorcraft / helicopter"),
    "ifv": ("IFV", "Infantry fighting vehicle"),
    "luv": ("Light Utility Vehicle", "Light armored utility vehicle"),
    "mbt": ("Main Battle Tank", "Main battle tank"),
    "missile": ("Missile System", "Surface/air missile platform"),
    "mlrs": ("MLRS", "Multiple launch rocket system"),
    "radar": ("Radar System", "Military radar / sensor unit"),
    "recon": ("Recon Vehicle", "Reconnaissance vehicle"),
    "ship": ("Naval Vessel", "Military naval vessel"),
    "spg": ("Self-Propelled Gun", "Self-propelled artillery gun"),
    "srbm": ("SRBM", "Short-range ballistic missile system"),
    "sub": ("Submarine", "Naval submarine"),
    "tank": ("Tank", "Armored tank"),
    "truck": ("Military Truck", "Tactical logistics truck"),
    "uav": ("UAV", "Unmanned aerial vehicle / drone"),
}

_PLACEHOLDER_IMAGE_SHA256 = {
    # Generic 192x192 Unreal Engine project icon bundled inside Vigilante ZIPs
    "ce295daadca6ef7ccf3a2b96fa5ec37b479936cfacc2664fd0e2ed46af689696",
}

_MILITARY_WIKI_KEYWORDS = {
    "military", "aircraft", "helicopter", "rotorcraft", "tank", "missile",
    "ship", "naval", "vessel", "destroyer", "frigate", "cruiser", "carrier",
    "submarine", "artillery", "howitzer", "radar", "drone", "uav", "unmanned",
    "armoured", "armored", "fighter", "bomber", "ifv", "apc", "amphibious",
    "surface-to-air", "anti-aircraft", "air defense", "air defence", "munition",
    "bomb", "rocket", "ballistic", "refueling", "tanker", "cargo", "transport",
    "reconnaissance", "infantry", "combat", "weapon", "cannon", "gun", "corvette",
    "patrol", "humvee", "hmmwv", "truck", "self-propelled", "soviet", "nato",
}

_domain_locks: dict[str, float] = {}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def external_enrichment_allowed(db: Session | None = None) -> bool:
    """Phase 1C gate: block all external provider requests unless explicitly authorized (Milestone M)."""
    settings = get_settings()
    if not settings.external_providers_enabled or not settings.enrich_enabled:
        return False
    if db is not None:
        row = db.get(AppSetting, "enrich_enabled")
        if row is None:
            return False
        try:
            val = json.loads(row.value_json)
            if isinstance(val, bool):
                return val
            if isinstance(val, str):
                return val.lower() in ("true", "1", "yes")
            return bool(val)
        except Exception:
            return False
    return True


def _rate_limit_sync(host: str, min_interval: float) -> None:
    now = time.monotonic()
    last = _domain_locks.get(host, 0.0)
    wait = min_interval - (now - last)
    if wait > 0:
        time.sleep(min(wait, 5.0))
    _domain_locks[host] = time.monotonic()


def _html_to_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    txt = re.sub(r"(?i)<br\s*/?>", "\n", raw_html)
    txt = re.sub(r"(?i)</p\s*>", "\n\n", txt)
    txt = re.sub(r"(?i)</li\s*>", "\n", txt)
    txt = re.sub(r"(?i)<li[^>]*>", "• ", txt)
    txt = re.sub(r"(?i)</h[1-6]\s*>", "\n\n", txt)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out


def _pick_best_fab_image(media_item: dict[str, Any]) -> str | None:
    """Prefer pre-sized 960px or 1280px JPG variant to keep caching fast and crisp."""
    variants = media_item.get("images") or []
    best_url: str | None = None
    best_score = -1
    for img in variants:
        if not isinstance(img, dict):
            continue
        url = img.get("url")
        w = int(img.get("width") or 0)
        if not isinstance(url, str) or not url.startswith("http"):
            continue
        if w == 1280:
            score = 100
        elif w == 960:
            score = 95
        elif 640 <= w < 1280:
            score = 80
        elif w > 1280:
            score = 70
        elif w >= 320:
            score = 40
        else:
            score = 10
        if score > best_score:
            best_score = score
            best_url = url
    if best_url:
        return best_url
    fallback = media_item.get("mediaUrl") or media_item.get("url")
    if isinstance(fallback, str) and fallback.startswith("http"):
        return fallback
    return None


def _parse_html_metadata(raw_html: str) -> dict[str, Any]:
    meta: dict[str, str] = {}
    for pat in (_OG_RE, _OG_REV_RE):
        for m in pat.finditer(raw_html):
            k = m.group("key").lower()
            v = html.unescape(m.group("val")).strip()
            if k not in meta and v:
                meta[k] = v

    title = meta.get("og:title") or meta.get("twitter:title")
    if not title:
        tm = _TITLE_RE.search(raw_html)
        if tm:
            title = html.unescape(re.sub(r"\s+", " ", tm.group(1))).strip()

    description = meta.get("og:description") or meta.get("description") or meta.get("twitter:description")
    image_url = meta.get("og:image") or meta.get("twitter:image")
    publisher = meta.get("og:site_name")
    images = [image_url] if image_url and image_url.startswith("http") else []

    for jm in _JSONLD_RE.finditer(raw_html):
        try:
            obj = json.loads(jm.group(1).strip())
            candidates = obj if isinstance(obj, list) else [obj]
            for item in candidates:
                if not isinstance(item, dict):
                    continue
                if item.get("@type") in ("Product", "SoftwareApplication", "CreativeWork"):
                    title = title or item.get("name")
                    description = description or item.get("description")
                    brand = item.get("brand") or item.get("author")
                    if isinstance(brand, dict) and brand.get("name"):
                        publisher = brand["name"]
                    elif isinstance(brand, str):
                        publisher = brand
                    img = item.get("image")
                    if isinstance(img, str) and img.startswith("http"):
                        images.append(img)
                    elif isinstance(img, list):
                        images.extend([u for u in img if isinstance(u, str) and u.startswith("http")])
        except Exception:
            continue

    return {
        "title": (title or "").strip() or None,
        "description": _html_to_text(description) if description else None,
        "publisher": (publisher or "").strip() or None,
        "images": list(dict.fromkeys(images))[:5],
        "videos": [],
        "tags": [],
        "ue_versions": extract_ue_versions(f"{title or ''} {description or ''}"),
    }


def _parse_fab_json(data: dict[str, Any]) -> dict[str, Any]:
    title = (data.get("title") or data.get("name") or "").strip() or None
    desc = _html_to_text(data.get("description") or data.get("summary") or "") or None

    user = data.get("user") or {}
    publisher = (user.get("sellerName") or user.get("displayName") or user.get("username") or "").strip() or None

    images: list[str] = []
    videos: list[str] = []
    for t in data.get("thumbnails") or []:
        if not isinstance(t, dict):
            continue
        if t.get("type") == "video":
            vu = t.get("mediaUrl") or t.get("url")
            if isinstance(vu, str) and vu.startswith("http"):
                videos.append(vu)
        else:
            best = _pick_best_fab_image(t)
            if best:
                images.append(best)

    for m in data.get("medias") or []:
        if not isinstance(m, dict):
            continue
        if m.get("type") == "video":
            vu = m.get("mediaUrl") or m.get("url")
            if isinstance(vu, str) and vu.startswith("http"):
                videos.append(vu)
        else:
            best = _pick_best_fab_image(m)
            if best:
                images.append(best)

    tags: list[str] = []
    for t in data.get("tags") or []:
        if isinstance(t, dict) and t.get("name"):
            tags.append(str(t["name"]).strip())
        elif isinstance(t, str):
            tags.append(t.strip())

    cat = data.get("category")
    category_name = cat.get("name") if isinstance(cat, dict) else None

    ue_vers: set[str] = set(extract_ue_versions(f"{title or ''} {desc or ''}"))
    for fmt in data.get("assetFormats") or []:
        if isinstance(fmt, dict):
            specs = fmt.get("technicalSpecs") or {}
            for ev in specs.get("unrealEngineEngineVersions") or []:
                ue_vers.update(extract_ue_versions(str(ev)))

    return {
        "title": title,
        "description": desc,
        "publisher": publisher,
        "category_name": category_name,
        "seller_url": user.get("profileUrl"),
        "average_rating": data.get("averageRating"),
        "review_count": data.get("reviewCount"),
        "published_at": data.get("publishedAt"),
        "images": list(dict.fromkeys(images))[:5],
        "videos": list(dict.fromkeys(videos))[:3],
        "tags": list(dict.fromkeys(t for t in tags if t))[:15],
        "ue_versions": sorted(ue_vers),
    }


def _save_image_bytes_as_webp(
    raw_bytes: bytes,
    asset_id: str,
    preview_id: str,
    max_width: int = 1024,
) -> tuple[str | None, int | None, int | None]:
    settings = get_settings()
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            w, h = img.size
            if w < 64 or h < 64:
                return None, None, None
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            if w > max_width:
                ratio = max_width / float(w)
                img = img.resize((max_width, max(1, int(h * ratio))), Image.Resampling.LANCZOS)
            out_dir = settings.thumbnails_dir / asset_id
            out_dir.mkdir(parents=True, exist_ok=True)
            out_file = out_dir / f"{preview_id}.webp"
            img.save(out_file, format="WEBP", quality=84, method=4)
            tw, th = img.size
        return f"{asset_id}/{preview_id}.webp", tw, th
    except Exception:
        return None, None, None


def _download_and_cache_image(
    client: httpx.Client,
    image_url: str,
    asset_id: str,
    preview_id: str,
    max_width: int = 1024,
) -> tuple[str | None, int | None, int | None]:
    try:
        resp = client.get(image_url, timeout=12.0)
        if resp.status_code != 200 or not resp.content:
            return None, None, None
        return _save_image_bytes_as_webp(resp.content, asset_id, preview_id, max_width=max_width)
    except Exception:
        return None, None, None


def _is_challenge_page(status_code: int, body: str) -> bool:
    if status_code in (401, 403):
        return True
    sample = body[:4000].lower()
    return any(h in sample for h in _CHALLENGE_HINTS)


def _attach_tags(db: Session, asset: Asset, tag_names: list[str], cap: int = 18) -> int:
    """Create missing Tag rows and attach them to `asset` as real searchable AssetTag rows."""
    from app.services.catalog import resolve_item_id_for_asset

    # Flush any pending tag/link inserts first so autoflush=False never creates duplicate AssetTag rows.
    db.flush()
    item_id = resolve_item_id_for_asset(db, asset.id) or asset.id
    existing_tag_ids: set[str] = set(
        db.scalars(select(AssetTag.tag_id).where(AssetTag.item_id == item_id)).all()
    )
    existing_slugs: set[str] = {
        at.tag.slug for at in asset.asset_tags if at.tag is not None
    }
    added = 0
    seen_slugs: set[str] = set()
    for raw in tag_names:
        if len(existing_tag_ids) >= cap:
            break
        cleaned = re.sub(r"\s+", " ", (raw or "").strip())
        if len(cleaned) < 2 or len(cleaned) > 60:
            continue
        tslug = slugify(cleaned)
        if not tslug or tslug in existing_slugs or tslug in seen_slugs:
            continue
        seen_slugs.add(tslug)
        tag = db.scalar(select(Tag).where((Tag.slug == tslug) | (Tag.name == cleaned)))
        if tag is None:
            tag = Tag(name=cleaned, slug=tslug)
            db.add(tag)
            db.flush()
        if tag.id not in existing_tag_ids:
            db.add(AssetTag(item_id=item_id, asset_id=asset.id, tag_id=tag.id))
            existing_tag_ids.add(tag.id)
            existing_slugs.add(tag.slug)
            added += 1
    if added:
        db.flush()
    return added


def _request_with_429_backoff(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    min_interval: float = 0.4,
) -> httpx.Response:
    host = (urlparse(url).netloc or "").lower()
    for attempt in range(3):
        _rate_limit_sync(host, min_interval)
        resp = client.get(url, headers=headers, params=params)
        if resp.status_code != 429 or attempt == 2:
            return resp
        retry_after = resp.headers.get("Retry-After")
        try:
            wait = min(15.0, float(retry_after)) if retry_after else (2.0 * (attempt + 1))
        except ValueError:
            wait = 2.0 * (attempt + 1)
        time.sleep(wait)
    return resp  # pragma: no cover


def _normalize_match_tokens(text: str) -> list[str]:
    clean = re.sub(r"[\uf000-\uf8ff]+", " ", text.lower())
    clean = re.sub(r"\b[45]\.\d{1,2}\+?\b", " ", clean)
    clean = re.sub(r"\bv?\d+\.\d+(?:\.\d+)?\b", " ", clean)
    clean = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", clean)
    raw = re.findall(r"[a-z0-9]+", clean)
    return [t for t in raw if len(t) >= 2 and t not in _STOP_WORDS]


def score_fab_title_match(query_title: str, candidate_title: str) -> float:
    """Strict token overlap score so unrelated Fab search results are rejected."""
    qt = set(_normalize_match_tokens(query_title))
    ct = set(_normalize_match_tokens(candidate_title))
    if not qt or not ct:
        return 0.0
    inter = qt & ct
    if not inter:
        return 0.0
    jaccard = len(inter) / float(len(qt | ct))
    if jaccard >= 0.62:
        return jaccard
    # Allow descriptive subtitles on Fab (e.g. "Black Eye Camera - Powerful Procedural Camera System...")
    if len(qt) >= 2:
        # Handle simple singular/plural matches ("cameras" <-> "camera")
        matched = 0
        for q in qt:
            if q in ct or (q.endswith("s") and q[:-1] in ct) or (f"{q}s" in ct):
                matched += 1
        coverage = matched / float(len(qt))
        if coverage >= 1.0 and len(ct) <= max(10, int(len(qt) * 3.5)):
            return 0.72 + (0.2 * jaccard)
    return jaccard


def _search_fab_for_asset(
    client: httpx.Client,
    asset: Asset,
    min_interval: float,
) -> str | None:
    """Find a high-confidence Fab listing UID via Fab's public search endpoint."""
    query = re.sub(r"\s*[-–|]\s*(UE|Unreal).*$", "", asset.title, flags=re.IGNORECASE).strip()
    query = re.sub(r"\s+", " ", query)[:80]
    if len(query) < 3:
        return None
    try:
        r = _request_with_429_backoff(
            client,
            "https://www.fab.com/i/listings/search",
            headers={"Accept": "application/json"},
            params={"q": query, "channels": "unreal-engine"},
            min_interval=min_interval,
        )
        if r.status_code != 200:
            return None
        results = (r.json().get("results") or [])[:8]
    except Exception:
        return None

    best_uid: str | None = None
    best_score = 0.0
    for item in results:
        if not isinstance(item, dict):
            continue
        uid = item.get("uid")
        ctitle = item.get("title") or ""
        if not uid or not ctitle:
            continue
        sc = score_fab_title_match(query, ctitle)
        if sc > best_score:
            best_score = sc
            best_uid = uid

    if best_uid and best_score >= 0.62:
        return best_uid
    return None


def enrich_from_zip_archive(db: Session, asset: Asset, library: Library) -> dict[str, Any]:
    """Strictly read-only inspection of embedded previews & .uproject/.uplugin inside a .zip."""
    result = {"preview_added": False, "descriptor_found": False, "ue_versions_added": 0}
    target_rel = None
    if asset.package_format == "zip":
        target_rel = asset.relative_path
    else:
        zv = next((v for v in asset.versions if v.package_format == "zip"), None)
        if zv:
            target_rel = zv.relative_path
    if not target_rel:
        return result

    try:
        zip_path = safe_resolve_under_root(library.root_path, target_rel)
    except Exception:
        return result
    if not zip_path.is_file() or zip_path.suffix.lower() != ".zip":
        return result

    overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
    has_image = any(p.media_type == "image" and p.cached_filename for p in asset.previews)

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()

            # 1. Embedded .uproject / .uplugin descriptor
            desc_info = next(
                (
                    i for i in infos
                    if not i.is_dir()
                    and i.filename.lower().endswith((".uproject", ".uplugin"))
                    and i.file_size < 256_000
                ),
                None,
            )
            if desc_info:
                try:
                    raw_txt = zf.read(desc_info).decode("utf-8-sig", errors="replace")
                    cleaned = re.sub(r",\s*([}\]])", r"\1", raw_txt)
                    data = json.loads(cleaned)
                    if isinstance(data, dict):
                        result["descriptor_found"] = True
                        ev = data.get("EngineVersion") or data.get("EngineAssociation")
                        if ev and isinstance(ev, str):
                            found_vs = extract_ue_versions(ev)
                            if found_vs:
                                cur_vs = set(json.loads(asset.ue_versions_json or "[]"))
                                before = len(cur_vs)
                                cur_vs.update(found_vs)
                                asset.ue_versions_json = json.dumps(sorted(cur_vs))
                                result["ue_versions_added"] = len(cur_vs) - before
                        if data.get("CreatedBy") and "publisher" not in overrides and not asset.publisher:
                            asset.publisher = str(data["CreatedBy"]).strip()
                        if data.get("Description") and "description" not in overrides and not asset.description:
                            asset.description = str(data["Description"]).strip()
                        tech = json.loads(asset.technical_metadata_json or "{}")
                        tech.setdefault("descriptor_file", Path(desc_info.filename).name)
                        if data.get("VersionName"):
                            tech["version_name"] = str(data["VersionName"])
                        asset.technical_metadata_json = json.dumps(tech)
                except Exception:
                    pass

            # 2. Embedded preview image (only if asset lacks a cached image)
            if not has_image:
                candidates: list[tuple[int, zipfile.ZipInfo]] = []
                for i in infos:
                    if i.is_dir() or i.file_size < 2048 or i.file_size > 15_000_000:
                        continue
                    low = i.filename.replace("\\", "/").lower()
                    if not low.endswith((".png", ".jpg", ".jpeg", ".webp")):
                        continue
                    parts = low.split("/")
                    if "content" in parts[:-1]:
                        continue
                    if len(parts) > 4:
                        continue
                    stem = Path(parts[-1]).stem
                    if any(k in stem for k in ("cover", "preview", "thumb", "banner", "screenshot")):
                        score = 0
                    elif "icon" in stem:
                        score = 2
                    elif len(parts) <= 2:
                        score = 1
                    else:
                        score = 3
                    candidates.append((score, i))
                candidates.sort(key=lambda x: (x[0], x[1].filename.lower()))
                if candidates:
                    for _sc, chosen in candidates[:4]:
                        raw_img = zf.read(chosen)
                        if hashlib.sha256(raw_img).hexdigest() in _PLACEHOLDER_IMAGE_SHA256:
                            continue
                        prev = AssetPreview(
                            asset_id=asset.id,
                            media_type="image",
                            origin="local",
                            source_relative_path=None,
                            mime_type="image/webp",
                            is_primary=True,
                            sort_order=0,
                        )
                        db.add(prev)
                        db.flush()
                        cached, w, h = _save_image_bytes_as_webp(raw_img, asset.id, prev.id)
                        if cached:
                            prev.cached_filename = cached
                            prev.width = w
                            prev.height = h
                            result["preview_added"] = True
                            break
                        else:
                            db.delete(prev)
    except Exception as exc:
        logger.debug("ZIP enrichment skipped for %s: %s", zip_path, exc)
    return result


def extract_uasset_thumbnail_bytes(raw_bytes: bytes) -> bytes | None:
    """Extract an embedded JPEG or PNG FObjectThumbnail from Unreal Engine .uasset bytes."""
    if not raw_bytes or len(raw_bytes) < 512:
        return None
    # Unreal typically writes thumbnails in the trailing ThumbnailTable section, so search from the back first
    pos = len(raw_bytes)
    for _ in range(4):
        j = raw_bytes.rfind(b"\xff\xd8\xff", 0, pos)
        if j == -1:
            break
        end = raw_bytes.find(b"\xff\xd9", j + 3)
        if end != -1 and 1024 <= (end + 2 - j) <= 2_000_000:
            candidate = raw_bytes[j : end + 2]
            try:
                with Image.open(io.BytesIO(candidate)) as im:
                    if im.width >= 96 and im.height >= 96:
                        return candidate
            except Exception:
                pass
        pos = j

    # Fallback: check for embedded PNG thumbnail
    pos = len(raw_bytes)
    for _ in range(3):
        p = raw_bytes.rfind(b"\x89PNG\r\n\x1a\n", 0, pos)
        if p == -1:
            break
        end = raw_bytes.find(b"IEND\xaeB`\x82", p + 8)
        if end != -1 and 1024 <= (end + 8 - p) <= 2_000_000:
            candidate = raw_bytes[p : end + 8]
            try:
                with Image.open(io.BytesIO(candidate)) as im:
                    if im.width >= 96 and im.height >= 96:
                        return candidate
            except Exception:
                pass
        pos = p

    return None


def _rank_uasset_candidate(rel_name: str, file_size: int) -> tuple[int, int, int] | None:
    """Classify a .uasset as ('intact' priority, 'damaged' priority) or None if irrelevant."""
    low = rel_name.replace("\\", "/").lower()
    if not low.endswith(".uasset"):
        return None
    if file_size < 8192 or file_size > 25_000_000:
        return None
    if any(skip in low for skip in ("/shared/", "/hud/", "/textures/", "/fx/", "/niagara/", "wheel", "skel_", "phys_", "/materials/", "/sounds/", "/audio/")):
        return None
    base = Path(low).stem
    is_dmg = any(k in base for k in ("damaged", "wrecked", "destroyed"))
    if is_dmg:
        if base.startswith("sm_"):
            return (1, 0, file_size)
        if base.startswith("bp_"):
            return (1, 1, file_size)
        return (1, 2, file_size)
    if base.startswith("bp_") and "showcase" not in base and "jsbsim" not in base and not base.endswith("_c"):
        return (0, 0, file_size)
    if base.startswith("bp_") and "showcase" in base:
        return (0, 1, file_size)
    if base.startswith("sm_"):
        return (0, 2, file_size)
    if base.startswith("sk_"):
        return (0, 3, file_size)
    return None


def extract_uasset_previews_from_zip(
    db: Session,
    asset: Asset,
    library: Library,
    *,
    max_previews: int = 2,
) -> int:
    """Extract real 3D Unreal Editor renders (intact + damaged) from .uasset entries inside a .zip."""
    target_rel = asset.relative_path if asset.package_format == "zip" else None
    if not target_rel:
        zv = next((v for v in asset.versions if v.package_format == "zip"), None)
        target_rel = zv.relative_path if zv else None
    if not target_rel:
        return 0
    try:
        zip_path = safe_resolve_under_root(library.root_path, target_rel)
    except Exception:
        return 0
    if not zip_path.is_file() or zip_path.suffix.lower() != ".zip":
        return 0

    added = 0
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            intact: list[tuple[tuple[int, int, int], zipfile.ZipInfo]] = []
            damaged: list[tuple[tuple[int, int, int], zipfile.ZipInfo]] = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rk = _rank_uasset_candidate(info.filename, info.file_size)
                if rk is None:
                    continue
                if rk[0] == 0:
                    intact.append((rk, info))
                else:
                    damaged.append((rk, info))

            intact.sort(key=lambda x: x[0])
            damaged.sort(key=lambda x: x[0])

            existing_hashes: set[str] = set()
            has_primary = any(p.is_primary and p.media_type == "image" and p.cached_filename for p in asset.previews)

            def _try_group(group: list[tuple[tuple[int, int, int], zipfile.ZipInfo]]) -> bool:
                nonlocal added, has_primary
                for _rk, info in group[:4]:
                    try:
                        thumb = extract_uasset_thumbnail_bytes(zf.read(info))
                    except Exception:
                        continue
                    if not thumb:
                        continue
                    h = hashlib.sha256(thumb).hexdigest()
                    if h in _PLACEHOLDER_IMAGE_SHA256 or h in existing_hashes:
                        continue
                    existing_hashes.add(h)
                    prev = AssetPreview(
                        asset_id=asset.id,
                        media_type="image",
                        origin="uasset_render",
                        source_relative_path=None,
                        mime_type="image/webp",
                        is_primary=not has_primary,
                        sort_order=len(asset.previews),
                    )
                    db.add(prev)
                    db.flush()
                    cached, w, h_px = _save_image_bytes_as_webp(thumb, asset.id, prev.id, max_width=512)
                    if cached:
                        prev.cached_filename = cached
                        prev.width = w
                        prev.height = h_px
                        if prev.is_primary:
                            has_primary = True
                        added += 1
                        return True
                    db.delete(prev)
                return False

            if intact:
                _try_group(intact)
            if added < max_previews and damaged:
                _try_group(damaged)
    except Exception as exc:
        logger.debug("uasset ZIP thumbnail extraction failed for %s: %s", zip_path, exc)
    return added


def extract_uasset_previews_from_folder(
    db: Session,
    asset: Asset,
    library: Library,
    *,
    max_previews: int = 1,
    max_files_scanned: int = 220,
) -> int:
    """Strictly read-only bounded .uasset thumbnail extraction for extracted folders lacking previews."""
    try:
        folder_path = safe_resolve_under_root(library.root_path, asset.relative_path)
    except Exception:
        return 0
    if not folder_path.is_dir():
        return 0

    candidates: list[tuple[tuple[int, int, int], Path]] = []
    scanned = 0
    for dirpath, _dirnames, filenames in os.walk(str(folder_path)):
        for fn in filenames:
            if not fn.lower().endswith(".uasset"):
                continue
            scanned += 1
            if scanned > max_files_scanned:
                break
            fp = Path(dirpath) / fn
            try:
                sz = fp.stat().st_size
            except OSError:
                continue
            rel = os.path.relpath(str(fp), str(folder_path))
            rk = _rank_uasset_candidate(rel, sz)
            if rk is not None and rk[0] == 0:
                candidates.append((rk, fp))
        if scanned > max_files_scanned:
            break

    candidates.sort(key=lambda x: x[0])
    added = 0
    has_primary = any(p.is_primary and p.media_type == "image" and p.cached_filename for p in asset.previews)
    for _rk, fp in candidates[:5]:
        if added >= max_previews:
            break
        try:
            thumb = extract_uasset_thumbnail_bytes(fp.read_bytes())
        except Exception:
            continue
        if not thumb or hashlib.sha256(thumb).hexdigest() in _PLACEHOLDER_IMAGE_SHA256:
            continue
        prev = AssetPreview(
            asset_id=asset.id,
            media_type="image",
            origin="uasset_render",
            source_relative_path=None,
            mime_type="image/webp",
            is_primary=not has_primary,
            sort_order=len(asset.previews),
        )
        db.add(prev)
        db.flush()
        cached, w, h_px = _save_image_bytes_as_webp(thumb, asset.id, prev.id, max_width=512)
        if cached:
            prev.cached_filename = cached
            prev.width = w
            prev.height = h_px
            if prev.is_primary:
                has_primary = True
            added += 1
        else:
            db.delete(prev)
    return added


def build_vigilante_wiki_query(original_name: str) -> tuple[str | None, list[str]]:
    """Build a clean Wikipedia search query & designation tokens from a Vigilante ZIP name."""
    name = re.sub(r"\.zip$", "", original_name, flags=re.IGNORECASE)
    name = re.sub(r"-[a-z0-9]{6}$", "", name)
    name = re.sub(r"_[vV]\d.*$", "", name)
    name = re.sub(r"_UE\d.*$", "", name, flags=re.IGNORECASE)
    m = re.match(r"^CL_(?:West|East)_([A-Za-z]+)_(.+)$", name)
    if not m:
        return None, []
    cls_code, raw_model = m.group(1), m.group(2)
    cls_label, _ = _VIGILANTE_CLASS_MAP.get(cls_code.lower(), (cls_code, "military vehicle"))

    # Handle known compact designations cleanly (e.g. MiG29 -> MiG-29, IL78 -> Il-78, KA27 -> Ka-27)
    parts = [p for p in re.split(r"[_-]+", raw_model) if p]
    spaced_parts: list[str] = []
    for p in parts:
        # Split alpha+digits like "KC135" -> "KC-135", "BRDM2" -> "BRDM-2", "PantsirS10" -> "Pantsir S1"
        p_clean = re.sub(r"([A-Za-z]{2,})(\d+[A-Za-z]?)$", r"\1-\2", p)
        p_clean = re.sub(r"([a-z])([A-Z][a-z])", r"\1 \2", p_clean)
        # Normalize trailing 0 on PantsirS10 -> Pantsir-S1
        if p_clean.lower() == "pantsir s10":
            p_clean = "Pantsir"
        elif p_clean.lower() in ("ah64", "ah-64"):
            p_clean = "AH-64 Apache"
        spaced_parts.append(p_clean)
    model_str = " ".join(spaced_parts).strip()
    if not model_str or len(model_str) < 2:
        return None, []

    tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9]+", model_str) if len(t) >= 2]
    # Add short designation token without hyphen (e.g. "mig29", "ka27")
    compact = re.sub(r"[^a-z0-9]+", "", model_str.lower())
    if len(compact) >= 3 and compact not in tokens:
        tokens.append(compact)
    return f"{model_str} {cls_label}", tokens


def is_relevant_military_wiki_summary(
    query_tokens: list[str],
    title: str,
    description: str,
    extract: str,
) -> bool:
    blob = f"{title} {description} {extract}".lower()
    if not any(kw in blob for kw in _MILITARY_WIKI_KEYWORDS):
        return False
    # Avoid matching WWII bomber / fighter aircraft articles for ground AA/SAM vehicles
    if any(t in ("aa", "sam", "airdefense") for t in query_tokens):
        if any(w in blob for w in ("torpedo bomber", "attack aircraft", "fighter aircraft")) and not any(
            w in blob for w in ("surface-to-air", "anti-aircraft", "air defense", "air defence", "missile system")
        ):
            return False
    compact_blob = re.sub(r"[^a-z0-9]+", "", f"{title} {extract[:250]}".lower())
    for tok in query_tokens:
        if len(tok) >= 3 and (tok in blob or tok in compact_blob):
            return True
    return False


def enrich_vigilante_from_wikipedia(
    db: Session,
    asset: Asset,
    client: httpx.Client,
    *,
    min_interval: float = 0.25,
) -> dict[str, Any]:
    """Fetch authoritative real-world military info + reference photo from Wikipedia REST API."""
    if not external_enrichment_allowed(db):
        return {"matched": False, "external_blocked": True, "reason": "external_providers_disabled"}
    query, tokens = build_vigilante_wiki_query(asset.original_name)
    if not query:
        return {"matched": False}
    if any(l.marketplace == "wikipedia" for l in asset.links):
        return {"matched": False, "skipped": True}

    try:
        r = _request_with_429_backoff(
            client,
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": query,
                "format": "json",
                "srlimit": 3,
            },
            min_interval=min_interval,
        )
        if r.status_code != 200:
            return {"matched": False, "http_status": r.status_code}
        hits = r.json().get("query", {}).get("search", [])
    except Exception:
        return {"matched": False}

    for hit in hits:
        wtitle = hit.get("title") or ""
        if not wtitle:
            continue
        try:
            sr = _request_with_429_backoff(
                client,
                f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote(wtitle.replace(' ', '_'), safe='()_-')}",
                min_interval=min_interval,
            )
            if sr.status_code != 200:
                continue
            sd = sr.json()
        except Exception:
            continue

        extract = (sd.get("extract") or "").strip()
        short_desc = (sd.get("description") or "").strip()
        if not extract or sd.get("type") == "disambiguation":
            continue
        if not is_relevant_military_wiki_summary(tokens, wtitle, short_desc, extract):
            continue

        overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
        if "description" not in overrides:
            base_desc = asset.description or ""
            wiki_block = f"Real-world reference ({wtitle}): {extract}"
            if wiki_block not in base_desc:
                asset.description = f"{base_desc}\n\n{wiki_block}".strip()

        page_url = ((sd.get("content_urls") or {}).get("desktop") or {}).get("page") or (
            f"https://en.wikipedia.org/wiki/{quote(wtitle.replace(' ', '_'))}"
        )
        db.add(
            AssetLink(
                asset_id=asset.id,
                url=page_url,
                normalized_url=page_url,
                marketplace="wikipedia",
                source_file="wikipedia_reference",
                title_hint=wtitle,
                status="valid",
                http_status=200,
                last_checked_at=_utcnow(),
            )
        )

        # Cache reference photo (secondary when a real 3D .uasset render exists)
        photo_added = False
        thumb_url = (sd.get("thumbnail") or {}).get("source")
        if thumb_url and thumb_url.startswith("http"):
            has_primary = any(
                p.is_primary and p.media_type == "image" and p.cached_filename for p in asset.previews
            )
            prev = AssetPreview(
                asset_id=asset.id,
                media_type="image",
                origin="wikipedia",
                remote_url=thumb_url,
                mime_type="image/webp",
                is_primary=not has_primary,
                sort_order=len(asset.previews),
            )
            db.add(prev)
            db.flush()
            _rate_limit_sync((urlparse(thumb_url).netloc or "").lower(), min_interval)
            cached, w, h_px = _download_and_cache_image(client, thumb_url, asset.id, prev.id, max_width=800)
            if cached:
                prev.cached_filename = cached
                prev.width = w
                prev.height = h_px
                photo_added = True
            else:
                db.delete(prev)

        sync_asset_fts(db, asset.id)
        return {"matched": True, "title": wtitle, "photo_added": photo_added}

    return {"matched": False}


def _has_leading_segment(relative_path: str, segment: str) -> bool:
    """Match a top-level or delegated-subtree category segment (e.g. 'Vigilante/...' or 'Unreal/Vigilante/...')."""
    parts = [p for p in relative_path.replace("\\", "/").casefold().split("/") if p]
    return segment.casefold() in parts[:2]


def enrich_vigilante_and_local_heuristics(db: Session, asset: Asset) -> dict[str, Any]:
    """Attach structured publisher, description, and tags from known studio naming patterns."""
    overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
    tags: list[str] = []
    rel = asset.relative_path.replace("\\", "/")
    low_rel = rel.lower()
    low_title = asset.title.lower()

    if asset.subcategory:
        tags.append(asset.subcategory)

    # Vigilante military vehicle pack pattern: CL_West_AA_Avenger_v2.0.1.zip
    if _has_leading_segment(rel, "vigilante"):
        if "publisher" not in overrides and not asset.publisher:
            asset.publisher = "Vigilante"
        tags.extend(["Vigilante", "Military"])
        m = re.match(r"^CL_(West|East)_([A-Za-z]+)_([^_]+?)(?:_[vV]\d.*|\.zip|$)", asset.original_name)
        if m:
            faction, cls_code, model = m.group(1), m.group(2), m.group(3).replace("-", " ")
            cls_label, cls_desc = _VIGILANTE_CLASS_MAP.get(cls_code.lower(), (cls_code, "military asset"))
            tags.extend([faction, cls_label])
            if "description" not in overrides and not asset.description:
                asset.description = (
                    f"Vigilante {faction} faction {cls_desc} ({model}). "
                    f"Rigged Unreal Engine military vehicle package ({asset.original_name})."
                )
        else:
            if "West" in rel:
                tags.append("West")
            elif "East" in rel:
                tags.append("East")

    elif _has_leading_segment(rel, "polygon"):
        if "publisher" not in overrides and not asset.publisher:
            asset.publisher = "Synty Studios"
        tags.extend(["POLYGON", "Synty", "Low Poly"])

    # Helpful deterministic keyword tags from title / category
    keyword_tags = [
        ("nanite", "Nanite"),
        ("niagara", "Niagara"),
        ("mocap", "Mocap"),
        ("modular", "Modular"),
        ("procedural", "Procedural"),
        ("shader", "Shader"),
        ("decal", "Decal"),
        ("cinematic", "Cinematic"),
        ("vr", "VR"),
        ("hud", "HUD"),
        ("gui", "UI"),
        ("ui kit", "UI"),
        ("plugin", "Plugin"),
        ("vdb", "VDB"),
        ("foliage", "Foliage"),
        ("drone", "Drone"),
        ("sci-fi", "Sci-Fi"),
        ("scifi", "Sci-Fi"),
        ("medieval", "Medieval"),
        ("military", "Military"),
        ("post process", "Post Process"),
        ("camera", "Camera"),
        ("animation", "Animation"),
        ("rig", "Rigged"),
        ("realistic", "Realistic"),
        ("stylized", "Stylized"),
    ]
    leading_folders = " ".join(low_rel.split("/")[:2])
    for kw, label in keyword_tags:
        if re.search(rf"\b{re.escape(kw)}\b", low_title) or (kw in leading_folders):
            tags.append(label)

    if asset.category and asset.category.name not in ("Miscellaneous",):
        tags.append(asset.category.name)

    added = _attach_tags(db, asset, tags)
    return {"tags_added": added}


def _apply_enriched_metadata(
    db: Session,
    client: httpx.Client,
    asset: Asset,
    metadata: dict[str, Any],
    *,
    max_images: int = 5,
    min_interval: float = 0.25,
) -> bool:
    overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
    changed = False

    if metadata.get("title") and "title" not in overrides:
        t = metadata["title"].strip()
        if t and "page not found" not in t.lower() and len(t) >= 3:
            asset.title = t
            changed = True
    if metadata.get("description") and "description" not in overrides:
        asset.description = metadata["description"]
        changed = True
    if metadata.get("publisher") and "publisher" not in overrides:
        if metadata["publisher"].lower() not in ("fab", "unreal engine", "github", "youtube"):
            asset.publisher = metadata["publisher"]
            changed = True

    if metadata.get("ue_versions"):
        cur_vers = set(json.loads(asset.ue_versions_json or "[]"))
        cur_vers.update(metadata["ue_versions"])
        asset.ue_versions_json = json.dumps(sorted(cur_vers))

    tech = json.loads(asset.technical_metadata_json or "{}")
    if metadata.get("category_name"):
        tech["marketplace_category"] = metadata["category_name"]
    if metadata.get("tags"):
        tech["marketplace_tags"] = metadata["tags"]
        _attach_tags(db, asset, metadata["tags"])
    if metadata.get("average_rating") is not None:
        tech["average_rating"] = metadata["average_rating"]
    if metadata.get("review_count") is not None:
        tech["review_count"] = metadata["review_count"]
    if metadata.get("published_at"):
        tech["published_at"] = metadata["published_at"]
    if metadata.get("seller_url"):
        tech["seller_url"] = metadata["seller_url"]
    asset.technical_metadata_json = json.dumps(tech)

    # Cache marketplace preview images locally (capped cleanly at max_images)
    existing_urls = {p.remote_url for p in asset.previews if p.remote_url}
    existing_cached_imgs = sum(1 for p in asset.previews if p.media_type == "image" and p.cached_filename)
    has_primary = any(p.is_primary and p.media_type == "image" and p.cached_filename for p in asset.previews)

    for idx, img_url in enumerate(metadata.get("images") or []):
        if existing_cached_imgs >= max_images:
            break
        if img_url in existing_urls:
            continue
        prev = AssetPreview(
            asset_id=asset.id,
            media_type="image",
            origin="marketplace",
            remote_url=img_url,
            mime_type="image/webp",
            is_primary=(not has_primary and idx == 0),
            sort_order=len(asset.previews) + idx,
        )
        db.add(prev)
        db.flush()
        host = (urlparse(img_url).netloc or "").lower()
        _rate_limit_sync(host, min_interval)
        cached, w, h = _download_and_cache_image(client, img_url, asset.id, prev.id)
        if cached:
            prev.cached_filename = cached
            prev.width = w
            prev.height = h
            existing_cached_imgs += 1
            if prev.is_primary:
                has_primary = True
            changed = True
        else:
            db.delete(prev)
        existing_urls.add(img_url)

    for v_url in metadata.get("videos") or []:
        if v_url in existing_urls:
            continue
        db.add(
            AssetPreview(
                asset_id=asset.id,
                media_type="video",
                origin="marketplace",
                remote_url=v_url,
                mime_type="video/mp4",
                is_primary=False,
                sort_order=len(asset.previews) + 10,
            )
        )
        existing_urls.add(v_url)

    return changed


def enrich_asset_sync(
    db: Session,
    asset_id: str,
    *,
    client: httpx.Client | None = None,
    allow_fab_search_fallback: bool = True,
    rate_limit_sec: float | None = None,
    max_images: int = 5,
    skip_if_already_enriched: bool = False,
) -> dict[str, Any]:
    """Enrich an asset using local ZIP previews, heuristics, direct links, and optional Fab search."""
    settings = get_settings()
    asset = db.get(Asset, asset_id)
    if asset is None:
        return {"status": "not_found"}

    item = db.get(CatalogItem, asset.id)
    lib = db.get(Library, asset.library_id)
    is_unreal_item = item is not None and item.handler_id == "unreal"
    if (
        (item is not None and (
            item.handler_id in {"photography", "automatic"}
            or item.kind in {"photo", "photo_sidecar", "camera_original"}
        ))
        or (lib is not None and lib.library_type == "photography")
        or (lib is not None and lib.library_type == "automatic" and not is_unreal_item)
    ):
        return {"status": "local_only", "skipped_remote": True}
    if lib:
        enrich_from_zip_archive(db, asset, lib)
    enrich_vigilante_and_local_heuristics(db, asset)

    if skip_if_already_enriched and asset.enrichment_status == "enriched":
        sync_asset_fts(db, asset.id)
        bump_catalog_generation(db)
        db.commit()
        return {"status": "enriched", "skipped_remote": True}

    # Phase 1C: Gate all external provider fetches (Fab listing, Fab search, HTML fallback,
    # remote artwork downloads) at execution and retry pending Milestone M clearance.
    if not external_enrichment_allowed(db):
        has_cached_img = any(p.media_type == "image" and p.cached_filename for p in asset.previews)
        asset.enrichment_status = "local_enriched" if (has_cached_img and asset.description) else "local_only"
        sync_asset_fts(db, asset.id)
        bump_catalog_generation(db)
        db.commit()
        return {
            "status": asset.enrichment_status,
            "enriched": False,
            "blocked": False,
            "broken": False,
            "skipped_remote": True,
            "external_blocked": True,
            "reason": "external_providers_disabled",
        }

    interval = rate_limit_sec if rate_limit_sec is not None else settings.enrich_rate_limit_sec
    owns_client = client is None
    if owns_client:
        client = httpx.Client(
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.8",
            },
            follow_redirects=True,
            timeout=settings.enrich_timeout_sec,
        )

    enriched_any = False
    had_blocked = False
    had_broken = False

    try:
        links = [link for link in asset.links if link.status != "stale"]
        for link in links:
            url = link.normalized_url or link.url
            metadata: dict[str, Any] | None = None
            link.last_checked_at = _utcnow()

            try:
                # 1. Direct Fab public listing JSON API
                if link.marketplace == "fab":
                    fab_id = extract_fab_listing_id(url)
                    if fab_id:
                        api_url = f"https://www.fab.com/i/listings/{fab_id}"
                        r = _request_with_429_backoff(
                            client, api_url, headers={"Accept": "application/json"}, min_interval=interval
                        )
                        link.http_status = r.status_code
                        if r.status_code == 200:
                            try:
                                metadata = _parse_fab_json(r.json())
                                link.status = "valid"
                                link.last_error = None
                            except Exception:
                                metadata = None
                        elif r.status_code == 404:
                            link.status = "broken"
                            link.last_error = "Listing returned HTTP 404 (not found)"
                            had_broken = True
                            continue
                        elif _is_challenge_page(r.status_code, r.text):
                            link.status = "blocked"
                            link.last_error = f"Access restricted (HTTP {r.status_code})"
                            had_blocked = True
                            continue

                # 2. Fallback to standard public HTML OpenGraph / JSON-LD metadata
                if metadata is None:
                    r = _request_with_429_backoff(client, url, min_interval=interval)
                    link.http_status = r.status_code
                    if r.status_code in (404, 410):
                        link.status = "broken"
                        link.last_error = f"Listing returned HTTP {r.status_code}"
                        had_broken = True
                        continue
                    if _is_challenge_page(r.status_code, r.text):
                        link.status = "blocked"
                        link.last_error = f"Site returned HTTP {r.status_code} or anti-bot challenge; skipped respectfully."
                        had_blocked = True
                        continue
                    if 200 <= r.status_code < 300:
                        metadata = _parse_html_metadata(r.text)
                        link.status = "valid"
                        link.last_error = None
                    else:
                        link.status = "error"
                        link.last_error = f"Unexpected HTTP {r.status_code}"
                        continue

                if metadata:
                    _apply_enriched_metadata(db, client, asset, metadata, max_images=max_images, min_interval=0.1)
                    enriched_any = True

            except httpx.TimeoutException:
                link.status = "error"
                link.last_error = "Request timed out"
            except Exception as exc:
                logger.warning("Enrichment error for asset %s link %s: %s", asset.id, link.id, exc)
                if not db.is_active:
                    db.rollback()
                    refreshed_link = db.get(AssetLink, link.id)
                    if refreshed_link is not None:
                        refreshed_link.status = "error"
                        refreshed_link.last_error = str(exc)[:400]
                else:
                    link.status = "error"
                    link.last_error = str(exc)[:400]

        # 3. High-confidence Fab search fallback for unlinked non-Vigilante assets
        #    or blocked legacy UE Marketplace listings (never bypasses Cloudflare!)
        is_vigilante = _has_leading_segment(asset.relative_path, "vigilante")
        if not enriched_any and allow_fab_search_fallback and not is_vigilante:
            matched_uid = _search_fab_for_asset(client, asset, min_interval=max(interval, 0.4))
            if matched_uid:
                api_url = f"https://www.fab.com/i/listings/{matched_uid}"
                r = _request_with_429_backoff(
                    client, api_url, headers={"Accept": "application/json"}, min_interval=interval
                )
                if r.status_code == 200:
                    try:
                        metadata = _parse_fab_json(r.json())
                        fab_url = f"https://www.fab.com/listings/{matched_uid}"
                        if not any(l.normalized_url == fab_url for l in asset.links):
                            db.add(
                                AssetLink(
                                    asset_id=asset.id,
                                    url=fab_url,
                                    normalized_url=fab_url,
                                    marketplace="fab",
                                    source_file="fab_search_match",
                                    title_hint=metadata.get("title"),
                                    status="valid",
                                    http_status=200,
                                    last_checked_at=_utcnow(),
                                )
                            )
                        _apply_enriched_metadata(db, client, asset, metadata, max_images=max_images, min_interval=0.1)
                        enriched_any = True
                    except Exception:
                        pass
    finally:
        if owns_client and client is not None:
            client.close()

    has_cached_img = any(p.media_type == "image" and p.cached_filename for p in asset.previews)
    if enriched_any:
        asset.enrichment_status = "enriched"
    elif has_cached_img and asset.description:
        asset.enrichment_status = "local_enriched"
    elif had_blocked:
        asset.enrichment_status = "blocked"
    elif had_broken:
        asset.enrichment_status = "broken"
    elif not any(link.status != "stale" for link in asset.links):
        asset.enrichment_status = "local_only"
    else:
        asset.enrichment_status = "failed"

    sync_asset_fts(db, asset.id)
    bump_catalog_generation(db)
    db.commit()
    return {
        "status": asset.enrichment_status,
        "enriched": enriched_any,
        "blocked": had_blocked,
        "broken": had_broken,
    }


async def enrich_asset_async(db: Session, asset_id: str) -> dict[str, Any]:
    return await asyncio.to_thread(enrich_asset_sync, db, asset_id)
