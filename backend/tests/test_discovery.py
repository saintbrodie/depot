"""Tests for discovery heuristics, shortcut parsers, and UE descriptors."""

from __future__ import annotations

import plistlib
from pathlib import Path

from app.services.descriptors import clean_asset_title, extract_ue_versions, parse_ue_descriptor
from app.services.discovery import run_dry_run_discovery
from app.services.shortcuts import parse_shortcut_file


def test_ue_version_extraction():
    assert extract_ue_versions("Dragon IK Plugin 4.27, 5.3-5.5") == ["4.27", "5.3", "5.4", "5.5"]
    assert extract_ue_versions("SpecialOps_UPDATE_UE_5.4+_V2.7z.001") == ["5.4"]
    assert extract_ue_versions("POLYGON - Battle Royale 4.26") == ["4.26"]


def test_clean_title():
    assert clean_asset_title("CL_West_APC_ACV_v2.0.1-zqelqw.zip") == "CL West APC ACV v2.0.1"
    assert clean_asset_title("SpecialOps_UPDATE_UE_5.4+_V2.7z.001") == "SpecialOps UPDATE UE 5.4+ V2"


def test_shortcut_parsing(tmp_path: Path):
    url_file = tmp_path / "My Pack _ Fab.url"
    url_file.write_text("[InternetShortcut]\nURL=https://www.fab.com/listings/950a94a9-b25d-4bad-a108-ba190ac91387?utm_source=x\n")
    parsed_url = parse_shortcut_file(url_file)
    assert parsed_url is not None
    assert parsed_url.marketplace == "fab"
    assert "utm_source" not in parsed_url.normalized_url
    assert parsed_url.suspected_dead is False

    dead_file = tmp_path / "Page not found - Fab.url"
    dead_file.write_text("[InternetShortcut]\nURL=https://www.fab.com/listings/5c621d03-5d1e-4001-b26f-11bf2b8e2691\n")
    parsed_dead = parse_shortcut_file(dead_file)
    assert parsed_dead is not None and parsed_dead.suspected_dead is True

    xml_wb = tmp_path / "World.webloc"
    xml_wb.write_bytes(plistlib.dumps({"URL": "https://www.worldbld.com/"}, fmt=plistlib.FMT_XML))
    assert parse_shortcut_file(xml_wb).marketplace == "worldbld"

    bin_wb = tmp_path / "Synty.webloc"
    bin_wb.write_bytes(plistlib.dumps({"URL": "https://syntystore.com/pack"}, fmt=plistlib.FMT_BINARY))
    assert parse_shortcut_file(bin_wb).marketplace == "synty"


def test_discovery_heuristics_on_fixture(sample_library_dir: Path):
    report = run_dry_run_discovery(str(sample_library_dir))
    rel_paths = {a.relative_path for a in report.assets}

    # Multipart 7z grouped into one asset
    assert "SpecialOps_UPDATE_UE_5.4+_V2.7z.001" in rel_paths
    assert "SpecialOps_UPDATE_UE_5.4+_V2.7z.002" not in rel_paths

    # Junk ignored
    assert not any("._" in p or ".DS_Store" in p for p in rel_paths)
    assert not any(p == "unsorted" for p in rel_paths)

    # Multi-version Dragon IK folder grouped as single asset with 3 versions
    dik = next(a for a in report.assets if "Dragon IK" in a.relative_path)
    assert len(dik.versions) == 3
    assert len(dik.links) == 1
    assert "5.5" in dik.ue_versions

    # Typo Enviroments mapped to environments with subcategory Desert
    desert = next(a for a in report.assets if "Arid Landscape" in a.relative_path)
    assert desert.category_slug == "environments"
    assert desert.subcategory == "Desert"
    assert any(p.media_type == "image" for p in desert.previews)

    # uplugin descriptor parsed + Resources/Icon128.png found
    gs = next(a for a in report.assets if "3D Gaussians" in a.relative_path)
    assert gs.package_format == "uplugin"
    assert gs.title == "3D Gaussians"
    assert gs.publisher == "Akiya Research"
    assert gs.category_slug == "plugins"
    assert len(gs.previews) == 1
    assert len(gs.links) == 2  # webloc + converted marketplace protocol link

    # VaultCache detected
    fight = next(a for a in report.assets if "Fighting Animset Pro" in a.relative_path)
    assert fight.package_format == "vaultcache"

    # Vigilante standalone zips emitted individually
    assert "Vigilante/West/CL_West_AA_Avenger_v2.0.1.zip" in rel_paths
    assert "Vigilante/West/CL_West_APC_Coyote_V2.0.2.zip" in rel_paths

    # Dead link detected
    assert report.suspected_dead_links >= 1
