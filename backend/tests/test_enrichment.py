"""Unit tests for upgraded Fab JSON parsing, ZIP preview extraction, Vigilante heuristics, and Fab search matching."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from PIL import Image
from sqlalchemy import select

from app.models import Asset, Library
from app.services.enrichment import (
    _parse_fab_json,
    build_vigilante_wiki_query,
    enrich_from_zip_archive,
    enrich_vigilante_and_local_heuristics,
    extract_uasset_thumbnail_bytes,
    is_relevant_military_wiki_summary,
    score_fab_title_match,
)
from app.services.indexer import scan_library


def test_parse_fab_json_selects_resized_image_and_cleans_html():
    sample = {
        "title": "114 Roll and Dodge Mocap Animations",
        "description": "<p>First paragraph.</p><p>Second &amp; third.</p><ul><li>Item A</li></ul>",
        "user": {"sellerName": "Yummy Games", "profileUrl": "https://www.fab.com/sellers/Yummy"},
        "category": {"name": "Locomotion / Gaits"},
        "tags": [{"name": "Mocap"}, {"name": "Parkour"}],
        "averageRating": 4.8,
        "reviewCount": 12,
        "thumbnails": [
            {
                "type": "thumbnail",
                "mediaUrl": "https://media.fab.com/huge.png",
                "images": [
                    {"width": 320, "url": "https://media.fab.com/320.jpg"},
                    {"width": 960, "url": "https://media.fab.com/960.jpg"},
                ],
            }
        ],
        "medias": [
            {
                "type": "image",
                "mediaUrl": "https://media.fab.com/gallery_huge.png",
                "images": [
                    {"width": 640, "url": "https://media.fab.com/g640.jpg"},
                    {"width": 1280, "url": "https://media.fab.com/g1280.jpg"},
                ],
            }
        ],
    }
    parsed = _parse_fab_json(sample)
    assert parsed["title"] == "114 Roll and Dodge Mocap Animations"
    assert parsed["publisher"] == "Yummy Games"
    assert parsed["images"] == ["https://media.fab.com/960.jpg", "https://media.fab.com/g1280.jpg"]
    assert "First paragraph." in parsed["description"]
    assert "Second & third." in parsed["description"]
    assert "• Item A" in parsed["description"]
    assert parsed["tags"] == ["Mocap", "Parkour"]
    assert parsed["average_rating"] == 4.8


def test_fab_title_matcher_accepts_true_and_rejects_false():
    assert score_fab_title_match(
        "Black Eye Cameras v1.1.7",
        "Black Eye Camera - Powerful Procedural Camera System for Gameplay and Cinematics",
    ) >= 0.62
    assert score_fab_title_match("CL East AA PantsirS10", "Tactical Cargo Pants & Boots 01") < 0.62
    assert score_fab_title_match("Infinite Ocean", "Infinite Ocean") == 1.0


def test_zip_preview_and_vigilante_enrichment(app_client, tmp_path: Path):
    _client, factory, sample_dir = app_client

    # Add a realistic Vigilante ZIP containing an embedded PNG & .uproject (>2KB)
    buf = io.BytesIO()
    img = Image.effect_noise((320, 180), 40).convert("RGB")
    img.save(buf, format="PNG")
    vig_zip = sample_dir / "Vigilante" / "West" / "CL_West_AA_Avenger_v2.0.1.zip"
    with zipfile.ZipFile(vig_zip, "w") as zf:
        zf.writestr("CL_West_AA_Avenger/West_AA_Avenger.png", buf.getvalue())
        zf.writestr(
            "CL_West_AA_Avenger/West_AA_Avenger.uproject",
            '{"FileVersion":3,"EngineAssociation":"5.1","Description":"Avenger AA unit"}',
        )

    with factory() as db:
        lib = db.scalar(select(Library))
        scan_library(db, lib.id)
        asset = db.scalar(select(Asset).where(Asset.original_name == "CL_West_AA_Avenger_v2.0.1.zip"))
        assert asset is not None

        zres = enrich_from_zip_archive(db, asset, lib)
        assert zres["preview_added"] is True
        assert zres["descriptor_found"] is True
        assert "5.1" in asset.ue_versions_json

        hres = enrich_vigilante_and_local_heuristics(db, asset)
        db.commit()
        db.refresh(asset)
        assert hres["tags_added"] >= 3
        assert asset.publisher == "Vigilante"
        assert "Anti-Aircraft" in {at.tag.name for at in asset.asset_tags}


def test_extract_uasset_thumbnail_bytes_and_wiki_helpers():
    # Embed a valid 160x160 JPEG inside synthetic .uasset binary bytes
    jbuf = io.BytesIO()
    Image.effect_noise((160, 160), 30).convert("RGB").save(jbuf, format="JPEG", quality=85)
    fake_uasset = b"\xc1\x83\x2a\x9e" + (b"\x00" * 512) + jbuf.getvalue() + (b"\x00" * 64)
    extracted = extract_uasset_thumbnail_bytes(fake_uasset)
    assert extracted is not None
    with Image.open(io.BytesIO(extracted)) as im:
        assert im.size == (160, 160)

    q, toks = build_vigilante_wiki_query("CL_East_Fighter_MiG29_v2.0.0.zip")
    assert q is not None and "MiG-29" in q
    assert is_relevant_military_wiki_summary(toks, "Mikoyan MiG-29", "Fighter aircraft", "The Mikoyan MiG-29 is a twin-engine fighter aircraft.") is True
    assert is_relevant_military_wiki_summary(toks, "MiG Restaurant", "Diner", "A cozy pancake diner in downtown.") is False
