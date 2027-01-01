"""Review track titles against authorized, locally cataloged disc and track numbers."""

import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath

from sqlalchemy import select

from app.models.asset import Asset
from app.models.catalog import CatalogItem
from app.services.catalog_access import asset_access
from app.services.search import _folder_prefix_filter


MAX_TRACK_LIST_BYTES = 64 * 1024
MAX_TRACK_ROWS = 500
_DISC = re.compile(r"^(?:disc|disk|cd)[ _.-]*([0-9]{1,3})$", re.IGNORECASE)
_TRACK = re.compile(r"^([0-9]{1,3})(?=$|[ ._-])")
_TITLE_ROW = re.compile(r"^([0-9]{1,3})[ ._\t-]+(.+)$")


def _track_rows(text: str) -> list[tuple[int, int, str]]:
    if len(text.encode("utf-8")) > MAX_TRACK_LIST_BYTES:
        raise ValueError("Track list exceeds the 64 KiB limit.")
    lines = [line.strip() for line in text.lstrip("\ufeff").splitlines() if line.strip()]
    if not lines or len(lines) > MAX_TRACK_ROWS * 2:
        raise ValueError("Provide a track list with up to 500 rows.")
    rows = []
    if lines[0].casefold().replace(" ", "") == "disc,track,title":
        for row in csv.reader(io.StringIO("\n".join(lines[1:])), strict=True):
            if len(row) != 3 or not all(re.fullmatch(r"[0-9]{1,3}", part.strip()) for part in row[:2]):
                raise ValueError("CSV rows require disc, track and title.")
            rows.append((int(row[0]), int(row[1]), row[2].strip()))
    else:
        disc = 1
        for line in lines:
            if header := _DISC.fullmatch(line.strip("[]")):
                disc = int(header[1])
            elif track := _TITLE_ROW.fullmatch(line):
                rows.append((disc, int(track[1]), track[2].strip()))
            else:
                raise ValueError("Use disc headings followed by numbered titles, or disc,track,title CSV.")
    if not rows or len(rows) > MAX_TRACK_ROWS or any(
        not disc or not track or not title or len(title) > 240 or not title.isprintable() for disc, track, title in rows
    ):
        raise ValueError("Track rows require positive numbers and printable titles up to 240 characters.")
    return rows


def _source_track(relative_path: str) -> tuple[int, int] | None:
    path = PurePosixPath(relative_path)
    if not (track := _TRACK.match(path.stem)):
        return None
    disc = next((int(match[1]) for part in reversed(path.parts[:-1]) if (match := _DISC.fullmatch(part))), 1)
    return disc, int(track[1])


def review_track_list(db, user_id: str, library_id: str, folder: str, text: str) -> dict:
    try:
        rows = _track_rows(text)
    except csv.Error as exc:
        raise ValueError("The CSV track list is incomplete or malformed.") from exc
    candidates = select(Asset).join(CatalogItem, CatalogItem.asset_id == Asset.id).where(
        Asset.library_id == library_id, Asset.availability_status == "available", CatalogItem.kind == "audio",
        asset_access(user_id),
    )
    if folder:
        candidates = candidates.where(_folder_prefix_filter(folder))
    by_key = defaultdict(list)
    for index, asset in enumerate(db.scalars(candidates.order_by(Asset.id).limit(10_001)), 1):
        if index > 10_000:
            raise ValueError("Choose a narrower folder for the track list.")
        if key := _source_track(asset.relative_path):
            by_key[key].append(asset)
    counts = Counter((disc, track) for disc, track, _ in rows)
    matches = []
    unresolved = []
    for disc, track, title in rows:
        sources = by_key[disc, track]
        if counts[disc, track] != 1 or len(sources) > 1:
            unresolved.append({"disc": disc, "track": track, "status": "ambiguous"})
        elif not sources:
            unresolved.append({"disc": disc, "track": track, "status": "missing"})
        else:
            asset = sources[0]
            matches.append({
                "asset_id": asset.id, "disc": disc, "track": track, "title": title,
                "current_title": asset.title, "original_name": asset.original_name,
                "source_revision": asset.content_fingerprint,
            })
    revision = hashlib.sha256(json.dumps([user_id, library_id, folder, matches, unresolved],
                                        ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return {"revision": revision, "matches": matches, "unresolved": unresolved}
