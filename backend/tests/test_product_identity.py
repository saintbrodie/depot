"""Phase 2 Gate tests: product identity, nested products, cycles, dual curation, decisions, and offline resilience."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from app.database import get_session_factory
from app.models.asset import Asset, AssetLink, AssetPreview, AssetVersion
from app.models.catalog import (
    CatalogDecision,
    CatalogGroup,
    CatalogItem,
    CatalogLibraryGrant,
    CatalogLibraryPolicy,
    CatalogMembership,
    CatalogOccurrence,
    CatalogProduct,
    CatalogProductChild,
    CatalogProductSource,
)
from app.models.library import Library
from app.models.taxonomy import AssetNote, AssetTag, Collection, CollectionAsset, Favorite, Tag
from app.models.user import User
from app.services.catalog import (
    add_product_child,
    add_product_member,
    apply_group_decision,
    build_product_detail,
    ensure_product_profile,
    record_product_field,
    resolve_catalog_item,
    resolve_product_field,
    sync_physical_item,
    sync_product_sources_from_links,
    undo_catalog_decision,
)
from app.services.enrichment import identify
from app.services.indexer import scan_library


def _make_unreal_fixture(root: Path) -> None:
    """Create the canonical 9-package, 11-version, 6-link Unreal library fixture."""
    root.mkdir(parents=True, exist_ok=True)
    # 7 single-version packages, 2 multi-version packages (2 versions each -> 11 versions total)
    # 6 packages with marketplace URL shortcuts (6 links total)
    for idx in range(1, 10):
        pkg_dir = root / f"UE_Pack_{idx:02d}"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        z1 = pkg_dir / f"UE_Pack_{idx:02d}_5.3.zip"
        with zipfile.ZipFile(z1, "w") as zf:
            zf.writestr(f"Content/Pack{idx}/Mesh.uasset", b"uasset-v53")
        if idx in (1, 2):
            z2 = pkg_dir / f"UE_Pack_{idx:02d}_5.4.zip"
            with zipfile.ZipFile(z2, "w") as zf:
                zf.writestr(f"Content/Pack{idx}/Mesh.uasset", b"uasset-v54")
        if idx <= 6:
            (pkg_dir / "FabListing.url").write_text(
                f"[InternetShortcut]\nURL=https://www.fab.com/listings/00000000-0000-4000-8000-00000000000{idx}\n",
                encoding="utf-8",
            )


def test_assetless_and_nested_products_with_cycle_rejection(app_client, tmp_path):
    """Assetless virtual products, nested product children, and cycle rejection across both graphs."""
    lib_root = tmp_path / "studio_lib"
    lib_root.mkdir()
    (lib_root / "chair.blend").write_bytes(b"BLENDER-chair")
    (lib_root / "wood.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    factory = get_session_factory()
    with factory() as db:
        admin = db.scalar(select(User).where(User.role == "admin"))
        lib = Library(name="Studio Lib", library_type="automatic", root_path=str(lib_root))
        db.add(lib)
        db.commit()
        scan_library(db, lib.id)

        assets = db.scalars(select(Asset).where(Asset.library_id == lib.id).order_by(Asset.relative_path)).all()
        assert len(assets) == 2
        chair_item, _, chair_occ = resolve_catalog_item(db, assets[0].id)
        wood_item, _, wood_occ = resolve_catalog_item(db, assets[1].id)
        assert chair_item is not None and chair_occ is not None
        assert wood_item is not None and wood_occ is not None

        # Create an assetless (virtual) parent bundle and nested virtual child kit
        bundle = CatalogItem(
            id="virtual-bundle-1",
            library_id=lib.id,
            asset_id=None,
            kind="product",
            format="virtual",
            handler_id="product",
            handler_revision="1",
        )
        kit = CatalogItem(
            id="virtual-kit-1",
            library_id=lib.id,
            asset_id=None,
            kind="product",
            format="virtual",
            handler_id="product",
            handler_revision="1",
        )
        db.add_all([bundle, kit])
        db.flush()

        ensure_product_profile(db, bundle, product_kind="published_collection", title_override="Studio Master Bundle")
        ensure_product_profile(db, kit, product_kind="pack", title_override="Furniture Kit")

        add_product_child(db, bundle.id, kit.id, role="sub_product")
        add_product_member(db, kit.id, chair_occ.id, role="member")
        add_product_member(db, kit.id, wood_occ.id, role="companion")
        db.commit()

        # Self-cycle and indirect cycle rejected across catalog_product_children
        with pytest.raises(ValueError, match="cycle"):
            add_product_child(db, bundle.id, bundle.id)
        with pytest.raises(ValueError, match="cycle"):
            add_product_child(db, kit.id, bundle.id)
        # Cross-graph cycle: trying to make bundle a child of chair_item (already a member of kit <- bundle)
        with pytest.raises(ValueError, match="cycle"):
            add_product_child(db, chair_item.id, bundle.id)

        # Verify ProductDetail v1 projection works offline for assetless bundle & kit
        bundle_detail = build_product_detail(db, bundle.id, admin)
        assert bundle_detail is not None
        assert bundle_detail["asset_id"] is None
        assert bundle_detail["product_kind"] == "published_collection"
        assert bundle_detail["title"] == "Studio Master Bundle"
        assert len(bundle_detail["contents"]["nested_children"]) == 1
        assert bundle_detail["contents"]["nested_children"][0]["item_id"] == kit.id

        kit_detail = build_product_detail(db, kit.id, admin)
        assert kit_detail is not None
        assert kit_detail["contents"]["total_authorized_members"] == 2
        assert {m["item_id"] for m in kit_detail["contents"]["members"]} == {chair_item.id, wood_item.id}


def test_two_local_copies_of_one_listing_and_multiple_listings_for_one_product(app_client, tmp_path):
    """Two local copies of one marketplace listing stay separate items/grants; one product can hold multiple sources."""
    lib_a_root = tmp_path / "lib_a"
    lib_b_root = tmp_path / "lib_b"
    (lib_a_root / "Harbor").mkdir(parents=True)
    (lib_b_root / "HarborCopy").mkdir(parents=True)
    shared_url = "https://www.fab.com/listings/11111111-2222-4333-8444-555555555555"
    (lib_a_root / "Harbor" / "Harbor.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    (lib_a_root / "Harbor" / "Store.url").write_text(f"[InternetShortcut]\nURL={shared_url}\n", encoding="utf-8")
    (lib_b_root / "HarborCopy" / "Harbor.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    (lib_b_root / "HarborCopy" / "Store.url").write_text(f"[InternetShortcut]\nURL={shared_url}\n", encoding="utf-8")

    factory = get_session_factory()
    with factory() as db:
        admin = db.scalar(select(User).where(User.role == "admin"))
        artist = User(
            username="artist_copy", email="artist_copy@example.invalid",
            display_name="Artist Copy", password_hash="x", role="artist",
        )
        db.add(artist)
        lib_a = Library(name="Lib A", library_type="unreal", root_path=str(lib_a_root))
        lib_b = Library(name="Lib B", library_type="unreal", root_path=str(lib_b_root))
        db.add_all([lib_a, lib_b])
        db.commit()

        scan_library(db, lib_a.id)
        scan_library(db, lib_b.id)

        a1 = db.scalar(select(Asset).where(Asset.library_id == lib_a.id))
        a2 = db.scalar(select(Asset).where(Asset.library_id == lib_b.id))
        assert a1 is not None and a2 is not None and a1.id != a2.id

        # Restrict Lib B so artist can only see Lib A even though both point to the same Fab listing
        db.add(CatalogLibraryPolicy(library_id=lib_a.id, revision="r1"))
        db.add(CatalogLibraryPolicy(library_id=lib_b.id, revision="r1"))
        db.add(CatalogLibraryGrant(library_id=lib_a.id, user_id=artist.id, operation="search"))
        db.add(CatalogLibraryGrant(library_id=lib_a.id, user_id=admin.id, operation="search"))
        db.commit()

        assert build_product_detail(db, a1.id, artist) is not None
        assert build_product_detail(db, a2.id, artist) is None

        # Attach a second marketplace listing (e.g. Unity Asset Store + Sketchfab) to a1
        extra_link = AssetLink(
            asset_id=a1.id,
            marketplace="sketchfab",
            url="https://sketchfab.com/3d-models/harbor-pack-abcdef1234567890abcdef1234567890",
            normalized_url="https://sketchfab.com/models/abcdef1234567890abcdef1234567890",
            source_file="credits.url",
        )
        db.add(extra_link)
        db.flush()
        sync_product_sources_from_links(db, a1.id, list(db.scalars(select(AssetLink).where(AssetLink.asset_id == a1.id)).all()))
        db.commit()

        detail_admin = build_product_detail(db, a1.id, admin)
        assert detail_admin is not None
        assert len(detail_admin["sources"]) == 2
        assert {s["provider_key"] for s in detail_admin["sources"]} == {"fab", "sketchfab"}

        # Changing a public URL / stale 404 never deletes local product identity and resets verified association
        fab_src = db.scalar(
            select(CatalogProductSource).where(
                CatalogProductSource.item_id == a1.id, CatalogProductSource.provider_key == "fab"
            )
        )
        assert fab_src is not None
        fab_src.association_state = "confirmed"
        fab_src.fetch_status = "unavailable"
        db.commit()

        fab_link = db.get(AssetLink, fab_src.asset_link_id)
        fab_link.normalized_url = "https://www.fab.com/listings/99999999-2222-4333-8444-555555555555"
        sync_product_sources_from_links(db, a1.id, [fab_link])
        db.commit()

        assert db.get(CatalogItem, a1.id) is not None
        assert db.get(CatalogProductSource, fab_src.source_id).association_state == "suggested"


def test_removed_gallery_files_shared_member_and_group_decisions_survive_rescan(app_client, tmp_path):
    """Removed gallery cover never deletes product; two products share one member independently; decisions & curation survive rescan."""
    lib_root = tmp_path / "shared_lib"
    lib_root.mkdir()
    cover = lib_root / "cover.png"
    cover.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x01" * 40)
    shared_tex = lib_root / "Oak_BaseColor.png"
    shared_tex.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x02" * 40)
    model_a = lib_root / "Chair.fbx"
    model_a.write_bytes(b"FBX-chair")

    factory = get_session_factory()
    with factory() as db:
        admin = db.scalar(select(User).where(User.role == "admin"))
        lib = Library(name="Shared Lib", library_type="automatic", root_path=str(lib_root))
        db.add(lib)
        db.commit()
        scan_library(db, lib.id)

        tex_asset = db.scalar(select(Asset).where(Asset.relative_path == "Oak_BaseColor.png"))
        chair_asset = db.scalar(select(Asset).where(Asset.relative_path == "Chair.fbx"))
        _, _, tex_occ = resolve_catalog_item(db, tex_asset.id)
        _, _, chair_occ = resolve_catalog_item(db, chair_asset.id)

        # Create two virtual products sharing Oak_BaseColor.png
        for pid, title in (("prod-floor", "Oak Floor Pack"), ("prod-chair", "Oak Chair Pack")):
            ci = CatalogItem(
                id=pid, library_id=lib.id, asset_id=None,
                kind="product", format="virtual", handler_id="product", handler_revision="1",
            )
            db.add(ci)
            db.flush()
            db.add(CatalogGroup(
                item_id=pid, library_id=lib.id, group_kind="product_pack",
                boundary_key=f"packs/{pid}", group_revision="ev-1",
            ))
            ensure_product_profile(db, ci, product_kind="pack", title_override=title)
        db.flush()
        add_product_member(db, "prod-floor", tex_occ.id, role="texture")
        add_product_member(db, "prod-chair", tex_occ.id, role="texture")
        add_product_member(db, "prod-chair", chair_occ.id, role="mesh")

        # Independently curate both products AND the shared file itself
        t_floor = Tag(name="Flooring", slug="flooring")
        t_chair = Tag(name="Seating", slug="seating")
        t_oak = Tag(name="OakRaw", slug="oakraw")
        db.add_all([t_floor, t_chair, t_oak])
        db.flush()
        db.add(AssetTag(item_id="prod-floor", asset_id=None, tag_id=t_floor.id, provenance="item"))
        db.add(AssetTag(item_id="prod-chair", asset_id=None, tag_id=t_chair.id, provenance="item"))
        db.add(AssetTag(item_id=tex_asset.id, asset_id=tex_asset.id, tag_id=t_oak.id, provenance="legacy"))
        db.add(Favorite(user_id=admin.id, item_id="prod-floor", asset_id=None, provenance="item"))
        db.add(Favorite(user_id=admin.id, item_id=tex_asset.id, asset_id=tex_asset.id, provenance="legacy"))
        db.commit()

        # Verify independent curation on prod-floor vs prod-chair vs shared file
        floor_d = build_product_detail(db, "prod-floor", admin)
        chair_d = build_product_detail(db, "prod-chair", admin)
        tex_d = build_product_detail(db, tex_asset.id, admin)
        assert floor_d["is_favorite"] is True and [t["slug"] for t in floor_d["tags"]] == ["flooring"]
        assert chair_d["is_favorite"] is False and [t["slug"] for t in chair_d["tags"]] == ["seating"]
        assert tex_d["is_favorite"] is True and [t["slug"] for t in tex_d["tags"]] == ["oakraw"]

        # Remove cover file from disk and rescan: local products & curation survive intact
        cover.unlink()
        scan_library(db, lib.id)
        assert db.get(CatalogItem, "prod-floor") is not None
        assert db.get(CatalogItem, "prod-chair") is not None

        # Split (show_separately), verify memberships suppressed, then undo and verify restored
        dec = apply_group_decision(db, "prod-chair", actor_id=admin.id, action="show_separately", reason="Keep chair solo")
        db.commit()
        assert len(build_product_detail(db, "prod-chair", admin)["contents"]["members"]) == 0
        # prod-floor's membership and file-level favorite untouched!
        assert len(build_product_detail(db, "prod-floor", admin)["contents"]["members"]) == 1
        assert build_product_detail(db, tex_asset.id, admin)["is_favorite"] is True

        undo_catalog_decision(db, dec.id, actor_id=admin.id, reason="Restore chair pack")
        db.commit()
        assert len(build_product_detail(db, "prod-chair", admin)["contents"]["members"]) == 2

        # Rescan does not clobber curation or product identity
        scan_library(db, lib.id)
        assert build_product_detail(db, "prod-floor", admin)["is_favorite"] is True
        assert build_product_detail(db, tex_asset.id, admin)["is_favorite"] is True


def test_dedicated_unreal_9_11_6_baseline_and_product_sources(app_client, tmp_path):
    """Dedicated Unreal fixture preserves exact 9 packages, 11 versions, 6 links, and 6 synced product sources."""
    ue_root = tmp_path / "unreal_9_11_6"
    _make_unreal_fixture(ue_root)

    factory = get_session_factory()
    with factory() as db:
        lib = Library(name="UE Baseline", library_type="unreal", root_path=str(ue_root))
        db.add(lib)
        db.commit()
        scan_library(db, lib.id)

        assets = db.scalars(select(Asset).where(Asset.library_id == lib.id)).all()
        versions = db.scalars(select(AssetVersion).join(Asset).where(Asset.library_id == lib.id)).all()
        links = db.scalars(select(AssetLink).join(Asset).where(Asset.library_id == lib.id)).all()
        sources = db.scalars(
            select(CatalogProductSource).join(CatalogItem, CatalogItem.id == CatalogProductSource.item_id)
            .where(CatalogItem.library_id == lib.id)
        ).all()
        assert len(assets) == 9
        assert len(versions) == 11
        assert len(links) == 6
        assert len(sources) == 6
        assert all(s.provider_key == "fab" and s.fetch_status == "disabled" for s in sources)


def test_product_field_precedence_and_identify_normalization(app_client, tmp_path):
    """Manual > approved_suggestion > local_fact > unexpired listing > inferred; expired observations skipped."""
    # Pure local identify checks
    fab_id = identify("https://www.fab.com/listings/01234567-89ab-4cde-8012-3456789abcde?utm_source=test")
    assert fab_id.provider_key == "fab"
    assert fab_id.product_id == "01234567-89ab-4cde-8012-3456789abcde"
    assert "utm_source" not in (fab_id.canonical_url or "")

    ph_id = identify("https://polyhaven.com/a/oak_veneer_01")
    assert ph_id.provider_key == "polyhaven"
    assert ph_id.product_id == "oak_veneer_01"

    lib_root = tmp_path / "field_lib"
    lib_root.mkdir()
    (lib_root / "prop.glb").write_bytes(b"glTF" + b"\x00" * 20)

    factory = get_session_factory()
    with factory() as db:
        lib = Library(name="Field Lib", library_type="automatic", root_path=str(lib_root))
        db.add(lib)
        db.commit()
        scan_library(db, lib.id)
        asset = db.scalar(select(Asset).where(Asset.library_id == lib.id))

        record_product_field(db, asset.id, source_id="s-inf", field_name="title", value="Inferred Prop", provenance="inferred")
        record_product_field(
            db, asset.id, source_id="s-exp", field_name="title", value="Expired Listing",
            provenance="listing", expires_at="2020-01-01T00:00:00+00:00",
        )
        record_product_field(db, asset.id, source_id="s-loc", field_name="title", value="Local Fact Prop", provenance="local_fact")
        db.commit()
        val, meta = resolve_product_field(db, asset.id, "title")
        assert val == "Local Fact Prop"
        assert meta["provenance"] == "local_fact"

        record_product_field(db, asset.id, source_id="s-man", field_name="title", value="Manual Override Prop", provenance="manual")
        db.commit()
        val2, meta2 = resolve_product_field(db, asset.id, "title")
        assert val2 == "Manual Override Prop"
        assert meta2["provenance"] == "manual"
