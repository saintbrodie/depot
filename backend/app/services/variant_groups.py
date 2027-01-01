"""Recognize complementary local variants within observed folder boundaries."""

import hashlib
import re
from collections import defaultdict
from dataclasses import replace
from pathlib import PurePosixPath

from app.services.handler_contracts import GroupChildObservation, GroupMemberObservation, GroupObservation
from app.services.media_inspectors import detect_texture_map_role


_FORMATS = {
    "ai": "editable_source", "psd": "editable_source", "eps": "vector", "svg": "vector",
    "png": "raster", "webp": "raster", "jpg": "raster", "jpeg": "raster",
}
_DIMENSION = re.compile(r"([1-9]\d{0,4})x([1-9]\d{0,4})", re.IGNORECASE)
_SIZE_SUFFIX = re.compile(r"[ _.-]+[1-9]\d{0,4}x[1-9]\d{0,4}$", re.IGNORECASE)
_FONT_STYLE = re.compile(
    r"[ _.-]+(regular|normal|bold|medium|light|semibold|extrabold|black|italic|oblique|bold italic)$",
    re.IGNORECASE,
)


def variant_layout(relative: str) -> tuple[str, str, bool, str] | None:
    """Return a real containing folder and stock layout evidence for a variant leaf."""
    path = PurePosixPath(relative)
    parts = path.parts
    extension = path.suffix.casefold().removeprefix(".")
    if extension not in _FORMATS:
        return None
    if extension == "svg" and len(parts) >= 4 and parts[-2].casefold() == "icons" and parts[-3].casefold().endswith(".iconjar"):
        return "/".join(parts[:-3]), path.stem, True, ""
    folder = parts[-2].casefold() if len(parts) >= 2 else ""
    size = folder if _DIMENSION.fullmatch(folder) else ""
    format_pos = -3 if size else -2
    if len(parts) <= -format_pos or parts[format_pos].casefold() != extension:
        return None
    return "/".join(parts[:format_pos]), _SIZE_SUFFIX.sub("", path.stem), False, size


def _observation(kind: str, folder: str, title: str, members: list, rule: str) -> GroupObservation:
    selected = sorted(members, key=lambda row: (row[1].state != "active", row[0].relative_path))
    positions = tuple(replace(member, sort_order=index) for index, (_, member) in enumerate(selected))
    digest = hashlib.sha256("\0".join(
        f"{asset.relative_path}:{asset.content_fingerprint}:{member.role}:{member.anchor_relative_path or ''}"
        for asset, member in selected
    ).encode()).hexdigest()[:24]
    return GroupObservation(
        group_kind=kind, boundary_key=f"{folder}/{title.casefold()}" if folder else title.casefold(), title=title,
        kind=kind, format="mixed", rule_name=rule, members=positions,
        evidence_revision=digest, metadata={"boundary_path": folder, "grouping_rule": rule},
    )


def observe_variant_groups(assets) -> list[GroupObservation]:
    art = defaultdict(list)
    fonts = defaultdict(list)
    materials = defaultdict(list)
    for asset in assets:
        path = PurePosixPath(asset.relative_path)
        folder = "" if path.parent == PurePosixPath(".") else path.parent.as_posix()
        layout = variant_layout(asset.relative_path)
        if layout and asset.package_format in _FORMATS:
            boundary, title, copied, size = layout
            art[(boundary, title.casefold())].append((asset, title, copied, size))
        if asset.kind == "font":
            style = _FONT_STYLE.search(path.stem)
            if style:
                title = path.stem[:style.start()]
                fonts[(folder, title.casefold())].append((asset, title, style[1].casefold()))
        if asset.kind in {"texture", "image", "photo"} and (role := detect_texture_map_role(path.name)):
            stem = re.sub(r"[ _.-]+(?:base[_ -]?color|albedo|diffuse|color|normal|nrm|roughness|rough|rgh|"
                          r"metallic|metalness|ao|height|opacity|emissive)$", "", path.stem, flags=re.IGNORECASE)
            if stem != path.stem:
                materials[(folder, stem.casefold())].append((asset, stem, role))

    output = []
    kits = defaultdict(list)
    for (folder, _), records in sorted(art.items()):
        originals = sorted((record for record in records if not record[2]), key=lambda row: row[0].relative_path)
        by_variant = defaultdict(list)
        for asset, _, _, dimension in originals:
            ext = PurePosixPath(asset.relative_path).suffix.casefold().removeprefix(".")
            by_variant[(ext, dimension)].append(asset)
        if len(by_variant) < 2:
            continue
        members = []
        anchors = {}
        for (ext, _), siblings in sorted(by_variant.items()):
            for asset in siblings:
                state = "active" if len(siblings) == 1 else "suggested"
                members.append((asset, GroupMemberObservation(asset.relative_path, _FORMATS[ext], state=state)))
                if ext == "svg" and state == "active":
                    value = asset.technical_metadata.get("creative", {}).get("variant_digest")
                    if value:
                        anchors[value] = asset
        for asset, _, copied, _ in records:
            if copied:
                value = asset.technical_metadata.get("creative", {}).get("variant_digest")
                if anchor := anchors.get(value):
                    members.append((asset, GroupMemberObservation(
                        asset.relative_path, "alternate", state="suggested", anchor_relative_path=anchor.relative_path,
                    )))
        observation = _observation("variant", folder, originals[0][1], members, "matching_format_folders")
        output.append(observation)
        kits[folder].append(observation)

    for folder, children in sorted(kits.items()):
        output.append(GroupObservation(
            group_kind="variant_kit", boundary_key=folder, title=PurePosixPath(folder).name,
            kind="variant_kit", format="mixed", rule_name="variant_kit", members=(),
            children=tuple(GroupChildObservation(child.group_kind, child.boundary_key) for child in children),
            evidence_revision=hashlib.sha256("\0".join(group.evidence_revision for group in children).encode()).hexdigest()[:24],
            metadata={"boundary_path": folder, "grouping_rule": "variant_kit"},
        ))
    for kind, groups in (("font_family", fonts), ("material_set", materials)):
        for (folder, _), records in sorted(groups.items()):
            if len({role for _, _, role in records}) < 2:
                continue
            members = [(asset, GroupMemberObservation(asset.relative_path, role)) for asset, _, role in records]
            output.append(_observation(kind, folder, records[0][1], members, f"matching_{kind}"))
    return output
