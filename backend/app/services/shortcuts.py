"""Parsers for Windows .url and macOS XML/binary plist .webloc internet shortcuts."""

from __future__ import annotations

import plistlib
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

_URL_LINE_RE = re.compile(r"^\s*URL\s*=\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
_FAB_UUID_RE = re.compile(r"/listings/([0-9a-fA-F-]{36})")
_DEAD_TITLE_HINTS = ("page not found", "404", "not found - fab", "error - fab")


@dataclass
class ParsedLink:
    url: str
    normalized_url: str
    marketplace: str  # fab | ue_marketplace | synty | worldbld | gumroad | artstation | other
    source_file: str
    title_hint: str | None = None
    suspected_dead: bool = False


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def detect_marketplace(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    if _host_matches(host, "fab.com"):
        return "fab"
    if _host_matches(host, "sketchfab.com"):
        return "sketchfab"
    if _host_matches(host, "polyhaven.com"):
        return "polyhaven"
    if _host_matches(host, "assetstore.unity.com"):
        return "unity_asset_store"
    if _host_matches(host, "turbosquid.com"):
        return "turbosquid"
    if any(_host_matches(host, domain) for domain in (
        "envato.com", "themeforest.net", "codecanyon.net", "videohive.net", "audiojungle.net",
        "graphicriver.net", "photodune.net", "3docean.net",
    )):
        return "envato"
    if _host_matches(host, "unrealengine.com") and "marketplace" in path:
        return "ue_marketplace"
    if _host_matches(host, "syntystore.com") or _host_matches(host, "syntystudios.com"):
        return "synty"
    if _host_matches(host, "worldbld.com"):
        return "worldbld"
    if _host_matches(host, "gumroad.com"):
        return "gumroad"
    if _host_matches(host, "artstation.com"):
        return "artstation"
    if _host_matches(host, "itch.io"):
        return "itch"
    if _host_matches(host, "github.com"):
        return "github"
    if _host_matches(host, "youtube.com") or _host_matches(host, "youtu.be"):
        return "youtube"
    return "other"


def normalize_url(raw_url: str) -> str:
    url = raw_url.strip()
    if not url:
        return ""
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        return url
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    # Strip common tracking parameters
    kept_q = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid", "ref")
    ]
    path = parsed.path.rstrip("/") if parsed.path != "/" else "/"
    return urlunparse((scheme, netloc, path, "", urlencode(kept_q), ""))


def extract_fab_listing_id(url: str) -> str | None:
    m = _FAB_UUID_RE.search(url)
    return m.group(1).lower() if m else None


def _clean_title_hint(stem: str) -> tuple[str | None, bool]:
    cleaned = stem.replace("\uf027", "|").replace("\uf028", ":").replace("｜", "|").strip()
    lower = cleaned.lower()
    suspected_dead = any(hint in lower for hint in _DEAD_TITLE_HINTS)
    # Strip trailing marketplace labels
    for suffix in (
        " _ Fab",
        " | Fab",
        " - Fab",
        " in Environments - UE Marketplace",
        " in Props - UE Marketplace",
        " in Characters - UE Marketplace",
        " in Materials - UE Marketplace",
        " in Blueprints - UE Marketplace",
        " in Code Plugins - UE Marketplace",
        " in Animations - UE Marketplace",
        " in Visual Effects - UE Marketplace",
        " in Weapons - UE Marketplace",
        " in Vehicles - UE Marketplace",
        " - UE Marketplace",
        " – Synty Store",
    ):
        if cleaned.lower().endswith(suffix.lower()):
            cleaned = cleaned[: -len(suffix)].strip()
    return (cleaned or None), suspected_dead


def _read_text_with_fallbacks(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def parse_url_shortcut(path: Path) -> ParsedLink | None:
    try:
        content = _read_text_with_fallbacks(path)
    except OSError:
        return None
    m = _URL_LINE_RE.search(content)
    if not m:
        return None
    raw_url = m.group(1).strip()
    if not raw_url:
        return None
    norm = normalize_url(raw_url)
    title_hint, suspected_dead = _clean_title_hint(path.stem)
    return ParsedLink(
        url=raw_url,
        normalized_url=norm,
        marketplace=detect_marketplace(norm),
        source_file=path.name,
        title_hint=None if suspected_dead else title_hint,
        suspected_dead=suspected_dead,
    )


def parse_webloc_shortcut(path: Path) -> ParsedLink | None:
    try:
        data = path.read_bytes()
        plist = plistlib.loads(data)
    except Exception:
        return None
    if not isinstance(plist, dict):
        return None
    raw_url = plist.get("URL")
    if not isinstance(raw_url, str) or not raw_url.strip():
        return None
    raw_url = raw_url.strip()
    norm = normalize_url(raw_url)
    title_hint, suspected_dead = _clean_title_hint(path.stem)
    return ParsedLink(
        url=raw_url,
        normalized_url=norm,
        marketplace=detect_marketplace(norm),
        source_file=path.name,
        title_hint=None if suspected_dead else title_hint,
        suspected_dead=suspected_dead,
    )


def parse_shortcut_file(path: Path) -> ParsedLink | None:
    ext = path.suffix.lower()
    if ext == ".url":
        return parse_url_shortcut(path)
    if ext == ".webloc":
        return parse_webloc_shortcut(path)
    return None
