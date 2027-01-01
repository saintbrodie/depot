"""Folder-level context, collapsible Explorer/Bridge tree, mosaic previews, and agent folder rollups."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.core.path_guard import normalize_relative_path
from app.models.asset import Asset, AssetPreview
from app.models.taxonomy import Category
from app.services.library_sets import member_scope
from app.services.catalog_access import Operation, asset_access, bulk_search_access, preview_allowed


def _format_summary(asset_count: int, top_formats: list[dict[str, Any]], cat_name: str | None) -> str:
    unit = "asset" if asset_count == 1 else "assets"
    parts = [f"{asset_count:,} {unit}"]
    if top_formats:
        fmt_labels = ", ".join(entry["format"].upper() for entry in top_formats[:2])
        parts.append(fmt_labels)
    if cat_name and cat_name != "Miscellaneous":
        parts.append(cat_name)
    return " · ".join(parts)


def _split_segments(rel_path: str) -> list[str]:
    return [seg for seg in rel_path.split("/") if seg]


def build_folder_browser(
    db: Session,
    *,
    viewer_id: str | None,
    library_id: str | None = None,
    library_set_id: str | None = None,
    folder: str | None = None,
    include_tree: bool = True,
    previews_allowed: bool = True,
    max_tree_depth: int = 5,
) -> dict[str, Any]:
    """Return Bridge/Explorer folder hierarchy, breadcrumbs, subfolder context cards, and 2x2 mosaic previews."""
    current = normalize_relative_path(folder) if folder and folder.strip() else ""
    current_parts = _split_segments(current)
    current_depth = len(current_parts)

    conds = []
    members = member_scope(db, library_set_id, viewer_id, library_id)
    if members is not None:
        conds.append(Asset.library_id.in_(members))
    if viewer_id is not None:
        conds.append(bulk_search_access(viewer_id))
    if library_id:
        conds.append(Asset.library_id == library_id)
    leaf_counts: Counter[str] = Counter()
    if current and include_tree:
        # Aggregate the authorized tree in SQLite. Fetch detailed rows only
        # for the open folder. The trim character set contains no slash.
        directory = func.rtrim(func.rtrim(Asset.relative_path, func.replace(Asset.relative_path, "/", "")), "/")
        leaf_counts.update(dict(db.execute(select(directory, func.count()).where(*conds).group_by(directory)).all()))
        leaf_counts.pop("", None)
    if current:
        from app.services.search import _folder_prefix_filter

        conds.append(_folder_prefix_filter(current))

    rows = db.execute(
        select(
            Asset.id,
            Asset.relative_path,
            Asset.category_id,
            Asset.package_format,
            Asset.total_size_bytes,
        ).where(*conds)
    ).all()

    cat_map = {
        cid: {"slug": slug, "name": name, "color": color}
        for cid, slug, name, color in db.execute(
            select(Category.id, Category.slug, Category.name, Category.color)
        ).all()
    }

    # Expand tree prefixes once per distinct directory.
    tree_nodes: dict[str, dict[str, Any]] = {}
    tree_children: dict[str, set[str]] = defaultdict(set)
    directory_segments: dict[str, list[str]] = {}

    # Stats for immediate child subfolders of `current`
    sub_stats: dict[str, dict[str, Any]] = {}
    direct_asset_count = 0
    total_asset_count = 0
    current_total_size_bytes = 0
    current_formats: Counter[str] = Counter()
    current_categories: Counter[str] = Counter()

    current_prefix_ci = (current.casefold() + "/") if current else ""

    for aid, rel_path, cat_id, fmt, size_bytes in rows:
        if not rel_path:
            continue
        directory = rel_path.rpartition("/")[0]
        if include_tree and not current and directory:
            leaf_counts[directory] += 1

        # Check whether this asset belongs under `current`
        if current:
            if not rel_path.casefold().startswith(current_prefix_ci):
                continue
        dir_segs = directory_segments.get(directory)
        if dir_segs is None:
            dir_segs = directory_segments[directory] = _split_segments(directory)
        total_asset_count += 1
        current_total_size_bytes += int(size_bytes or 0)
        if fmt:
            current_formats[fmt] += 1
        if cat_id:
            current_categories[cat_id] += 1

        if len(dir_segs) == current_depth:
            direct_asset_count += 1
            continue
        if len(dir_segs) < current_depth:
            continue

        # Immediate child folder under `current`
        child_name = dir_segs[current_depth]
        child_path = f"{current}/{child_name}" if current else child_name
        entry = sub_stats.get(child_path)
        if entry is None:
            entry = {
                "name": child_name,
                "path": child_path,
                "asset_count": 0,
                "direct_count": 0,
                "sub_names": set(),
                "total_size_bytes": 0,
                "formats": Counter(),
                "categories": Counter(),
                "sample_asset_ids": [],
            }
            sub_stats[child_path] = entry

        entry["asset_count"] += 1
        entry["total_size_bytes"] += int(size_bytes or 0)
        if fmt:
            entry["formats"][fmt] += 1
        if cat_id:
            entry["categories"][cat_id] += 1
        if len(dir_segs) == current_depth + 1:
            entry["direct_count"] += 1
        else:
            entry["sub_names"].add(dir_segs[current_depth + 1].casefold())
        # Keep a bounded sample of candidate asset IDs for 2x2 mosaic preview lookup
        if previews_allowed and len(entry["sample_asset_ids"]) < 24:
            entry["sample_asset_ids"].append(aid)

    for directory, count in leaf_counts.items():
        parent_key = ""
        parts = directory_segments.get(directory)
        if parts is None:
            parts = _split_segments(directory)
        for name in parts[:max_tree_depth]:
            node_path = f"{parent_key}/{name}" if parent_key else name
            if node_path not in tree_nodes:
                tree_nodes[node_path] = {"name": name, "path": node_path, "asset_count": 0}
                tree_children[parent_key].add(node_path)
            tree_nodes[node_path]["asset_count"] += count
            parent_key = node_path

    # Fetch authorized primary thumbnails for subfolder 2x2 mosaics in one batched query
    preview_by_asset: dict[str, str] = {}
    if previews_allowed and sub_stats:
        candidate_ids = [
            aid
            for entry in sub_stats.values()
            for aid in entry["sample_asset_ids"]
        ]
        if candidate_ids:
            # Verify preview permission in chunks to stay well under SQLite bind limits
            permitted_ids: set[str] = set()
            for start in range(0, len(candidate_ids), 500):
                chunk = candidate_ids[start : start + 500]
                if viewer_id is not None:
                    permitted_ids.update(
                        db.scalars(
                            select(Asset.id).where(
                                Asset.id.in_(chunk),
                                asset_access(viewer_id, Operation.PREVIEW),
                            )
                        ).all()
                    )
                else:
                    permitted_ids.update(chunk)

            if permitted_ids:
                perm_list = list(permitted_ids)
                for start in range(0, len(perm_list), 500):
                    chunk = perm_list[start : start + 500]
                    for preview, asset in db.execute(
                        select(AssetPreview, Asset).join(Asset, Asset.id == AssetPreview.asset_id)
                        .where(AssetPreview.asset_id.in_(chunk), AssetPreview.media_type == "image")
                        .order_by(AssetPreview.is_primary.desc(), AssetPreview.sort_order.asc())
                    ).all():
                        if asset.id not in preview_by_asset and (
                            viewer_id is None or preview_allowed(db, preview, asset, viewer_id)
                        ):
                            preview_by_asset[asset.id] = f"/api/media/thumbnails/{preview.id}"

    subfolders: list[dict[str, Any]] = []
    for entry in sorted(sub_stats.values(), key=lambda e: e["name"].casefold()):
        top_formats = [
            {"format": fmt, "count": cnt}
            for fmt, cnt in entry["formats"].most_common(4)
        ]
        dom_cat = None
        if entry["categories"]:
            dom_cid, _ = entry["categories"].most_common(1)[0]
            dom_cat = cat_map.get(dom_cid)
        preview_urls: list[str] = []
        for aid in entry["sample_asset_ids"]:
            url = preview_by_asset.get(aid)
            if url and url not in preview_urls:
                preview_urls.append(url)
                if len(preview_urls) >= 4:
                    break
        subfolders.append({
            "name": entry["name"],
            "path": entry["path"],
            "asset_count": entry["asset_count"],
            "direct_asset_count": entry["direct_count"],
            "subfolder_count": len(entry["sub_names"]),
            "total_size_bytes": entry["total_size_bytes"],
            "dominant_category": dom_cat,
            "top_formats": top_formats,
            "summary": _format_summary(
                entry["asset_count"],
                top_formats,
                dom_cat["name"] if dom_cat else None,
            ),
            "preview_urls": preview_urls,
        })

    def _serialize_tree(parent_key: str) -> list[dict[str, Any]]:
        out = []
        for path in sorted(tree_children.get(parent_key, ()), key=lambda p: tree_nodes[p]["name"].casefold()):
            node = tree_nodes[path]
            children = _serialize_tree(path)
            item: dict[str, Any] = {
                "name": node["name"],
                "path": node["path"],
                "asset_count": node["asset_count"],
            }
            if children:
                item["children"] = children
            out.append(item)
        return out

    breadcrumbs: list[dict[str, str]] = []
    acc: list[str] = []
    for seg in current_parts:
        acc.append(seg)
        breadcrumbs.append({"name": seg, "path": "/".join(acc)})

    current_top_formats = [
        {"format": fmt, "count": cnt}
        for fmt, cnt in current_formats.most_common(10)
    ]
    current_dom_cat = None
    if current_categories:
        dom_cid, _ = current_categories.most_common(1)[0]
        current_dom_cat = cat_map.get(dom_cid)

    return {
        "current_folder": current,
        "breadcrumbs": breadcrumbs,
        "direct_asset_count": direct_asset_count,
        "total_asset_count": total_asset_count,
        "current_total_size_bytes": current_total_size_bytes,
        "current_dominant_category": current_dom_cat,
        "current_formats": current_top_formats,
        "current_summary": _format_summary(
            total_asset_count,
            current_top_formats,
            current_dom_cat["name"] if current_dom_cat else None,
        ),
        "subfolders": subfolders,
        "tree": _serialize_tree("") if include_tree else [],
    }


def summarize_asset_folders(assets: list[Asset], *, max_folders: int = 6) -> list[dict[str, Any]]:
    """Build compact, token-efficient folder/pack context rollups from already-authorized assets."""
    groups: dict[str, dict[str, Any]] = {}
    for asset in assets:
        rel = asset.relative_path or ""
        pos = rel.rfind("/")
        folder = rel[:pos] if pos > 0 else ""
        if not folder:
            continue
        entry = groups.get(folder)
        if entry is None:
            entry = {
                "folder": folder,
                "asset_count": 0,
                "total_size_bytes": 0,
                "formats": Counter(),
                "categories": Counter(),
                "sample_titles": [],
            }
            groups[folder] = entry
        entry["asset_count"] += 1
        entry["total_size_bytes"] += int(asset.total_size_bytes or 0)
        if asset.package_format:
            entry["formats"][asset.package_format] += 1
        if asset.category and asset.category.slug:
            entry["categories"][asset.category.slug] += 1
        if len(entry["sample_titles"]) < 3 and asset.title:
            short = asset.title[:60]
            if short not in entry["sample_titles"]:
                entry["sample_titles"].append(short)

    ranked = sorted(groups.values(), key=lambda g: (-g["asset_count"], g["folder"].casefold()))[:max_folders]
    summaries: list[dict[str, Any]] = []
    for g in ranked:
        top_fmts = [f"{fmt}:{cnt}" for fmt, cnt in g["formats"].most_common(3)]
        dom_cat = g["categories"].most_common(1)[0][0] if g["categories"] else "miscellaneous"
        summaries.append({
            "folder": g["folder"][:160],
            "asset_count": g["asset_count"],
            "total_size_bytes": g["total_size_bytes"],
            "category": dom_cat,
            "formats": top_fmts,
            "sample_titles": g["sample_titles"],
        })
    return summaries
