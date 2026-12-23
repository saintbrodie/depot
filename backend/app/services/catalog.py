"""Keep legacy physical asset identity and source policy distinct from discovery."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.asset import Asset
from app.models.catalog import CatalogApplication, CatalogItem, CatalogOccurrence
from app.models.library import Library


def sync_physical_item(
    db: Session,
    library: Library,
    asset: Asset,
    *,
    kind: str = "package",
    handler_id: str | None = None,
    handler_revision: str = "1",
    capabilities: dict[str, str] | None = None,
    applications: tuple[str, ...] | None = None,
) -> None:
    handler = handler_id or ("unreal" if library.library_type == "unreal" else "legacy")
    item = db.get(CatalogItem, asset.id)
    if item is None:
        item = CatalogItem(id=asset.id, asset_id=asset.id, library_id=library.id)
        db.add(item)
    item.kind = kind
    item.format = asset.package_format
    item.handler_id = handler
    item.handler_revision = handler_revision
    item.capability_json = json.dumps(capabilities or {"cataloging": "available", "native_export": "unsupported"})

    occurrence = db.get(CatalogOccurrence, asset.id)
    if occurrence is None:
        # A separate flush preserves FK order with mapped tables using the independent catalog registry.
        db.flush()
        occurrence = CatalogOccurrence(id=asset.id, item_id=asset.id, container_asset_id=asset.id)
        db.add(occurrence)
    occurrence.source_revision = asset.content_fingerprint or ""
    if handler == "unreal" and db.get(CatalogApplication, (asset.id, "unreal", "")) is None:
        db.add(CatalogApplication(item_id=asset.id, application="unreal", version="", evidence="Unreal discovery"))
    if applications is not None:
        observed = db.scalars(select(CatalogApplication).where(
            CatalogApplication.item_id == asset.id, CatalogApplication.version == "",
        )).all()
        by_application = {application.application: application for application in observed}
        evidence = "Automatic format classification"
        for name, link in by_application.items():
            if name not in applications and link.evidence == evidence:
                db.delete(link)
        for name in applications:
            if name not in by_application and not (name == "unreal" and handler == "unreal"):
                db.add(CatalogApplication(item_id=asset.id, application=name, version="", evidence=evidence))
