"""Review local source evidence. Browser search is an explicit user action."""

import base64
import hashlib
import hmac
import json
import time
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.assets import AssetWebSourceRequest, _require_visible_item, _validate_public_reference
from app.api.deps import get_client_ip, require_admin, require_search
from app.config import get_settings
from app.core.security import log_audit
from app.database import get_db
from app.models.asset import Asset, AssetPreview
from app.models.catalog import CatalogItem, CatalogOccurrence
from app.models.user import User
from app.services.catalog import record_product_field, record_web_source
from app.services.catalog_access import asset_access, library_access, preview_allowed
from app.services.library_sets import member_scope
from app.services.search import sync_item_fts
from app.services.source_evidence import normalize_reviewed_terms
from app.services.source_matching import (
    SourceReviewError, apply_source_review, outbound_title_allowed, review_item_sources, undo_source_review,
)


router = APIRouter(prefix="/api", tags=["source-review"])

_SITES = {
    "any": (), "fab": ("fab.com",), "turbosquid": ("turbosquid.com",), "unity": ("assetstore.unity.com",),
    "envato": ("envato.com", "themeforest.net", "codecanyon.net", "videohive.net", "graphicriver.net", "3docean.net"),
}
_SEARCH_TTL = 600


class SourceDecisionRequest(BaseModel):
    source_id: str = Field(min_length=1, max_length=36)
    expected_revision: str = Field(min_length=64, max_length=64)
    action: Literal["confirm", "reject", "unlink", "replace", "lock_fields"]
    selected_fields: list[Literal["title", "publisher", "description"]] = Field(default_factory=list, max_length=3)
    replace_source_id: str | None = Field(default=None, max_length=36)


class BatchSourceDecision(SourceDecisionRequest):
    item_id: str = Field(min_length=1, max_length=36)


class SourceReviewBatch(BaseModel):
    reviews: list[BatchSourceDecision] = Field(min_length=1, max_length=25)


class BrowserSearchRequest(BaseModel):
    item_id: str = Field(min_length=1, max_length=36)
    terms: str = Field(min_length=1, max_length=280)
    site: Literal["any", "fab", "turbosquid", "unity", "envato"] = "any"
    kind: Literal["search", "images"] = "search"


@router.get("/enrichment/review")
def list_source_reviews(
    library_id: str | None = None, library_set_id: str | None = None,
    after: str | None = Query(default=None, max_length=36), limit: int = Query(default=20, ge=1, le=50),
    reason: Literal["all", "unmatched", "suggested", "conflict", "confirmed", "stale",
                    "missing_preview", "missing_publisher", "unknown_rights", "available_updates"] = "all",
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    scope = member_scope(db, library_set_id, admin.id, library_id)
    statement = (
        select(CatalogItem, Asset)
        .outerjoin(Asset, Asset.id == CatalogItem.asset_id)
        .where(library_access(CatalogItem.library_id, admin.id),
               or_(CatalogItem.asset_id.is_(None), asset_access(admin.id)))
    )
    if scope is not None:
        statement = statement.where(CatalogItem.library_id.in_(scope))
    if library_id:
        statement = statement.where(CatalogItem.library_id == library_id)
    if after:
        statement = statement.where(CatalogItem.id > after)
    if reason == "available_updates":
        return {"items": [], "next": None, "currency": "unknown"}
    output, visited = [], None
    rows = db.execute(statement.order_by(CatalogItem.id).limit(201)).all()
    for item, asset in rows[:200]:
        visited = item.id
        if asset is None:
            try:
                _require_visible_item(db, item.id, admin)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                continue
        review = review_item_sources(db, item, asset)
        states = {candidate["state"] for candidate in review["candidates"]}
        flags = set(states)
        if not states.intersection({"verified_local", "confirmed"}):
            flags.add("unmatched")
        if "verified_local" in states:
            flags.add("confirmed")
        if not review["publisher"]:
            flags.add("missing_publisher")
        previews = db.scalars(select(AssetPreview).where(
            AssetPreview.asset_id == asset.id, AssetPreview.state == "ready", AssetPreview.cached_filename.is_not(None),
        )) if asset else ()
        if not any(preview_allowed(db, preview, asset, admin.id) for preview in previews):
            flags.add("missing_preview")
        if asset is None or not db.scalar(select(CatalogOccurrence.id).where(
            CatalogOccurrence.container_asset_id == asset.id, CatalogOccurrence.member_key == "",
            CatalogOccurrence.license_status == "known",
        ).limit(1)):
            flags.add("unknown_rights")
        if reason == "all" or reason in flags:
            output.append({**review, "reasons": sorted(flags)})
        if len(output) == limit:
            break
    more = bool(visited and rows[-1][0].id != visited)
    return {"items": output, "next": visited if more else None, "currency": "unknown"}


@router.get("/enrichment/review/{item_id}")
def get_source_review(item_id: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    item, asset, _ = _require_visible_item(db, item_id, admin)
    return review_item_sources(db, item, asset, include_rejected=True)


def _apply(db, item_id, admin, body):
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    item, asset, _ = _require_visible_item(db, item_id, admin)
    try:
        return apply_source_review(db, item, asset, admin.id, body.source_id, body.expected_revision,
                                   body.action, body.selected_fields, body.replace_source_id)
    except SourceReviewError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.post("/items/{item_id}/source-decisions")
def save_source_decision(
    item_id: str, body: SourceDecisionRequest, request: Request,
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    decision = _apply(db, item_id, admin, body)
    log_audit(db, "review_source", "catalog_item", item_id, user=admin,
              details={"action": decision.action, "decision_id": decision.id}, ip_address=get_client_ip(request))
    return {"decision_id": decision.id, "review": get_source_review(item_id, admin, db)}


@router.post("/enrichment/review/batch")
def review_sources_in_batch(
    body: SourceReviewBatch, request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    results = []
    for row in body.reviews:
        try:
            decision = _apply(db, row.item_id, admin, row)
        except HTTPException as exc:
            db.rollback()
            results.append({"item_id": row.item_id, "status": exc.status_code, "reason": exc.detail})
            continue
        log_audit(db, "review_source", "catalog_item", row.item_id, user=admin,
                  details={"action": decision.action, "decision_id": decision.id}, ip_address=get_client_ip(request))
        results.append({"item_id": row.item_id, "status": 200, "decision_id": decision.id})
    return {"results": results}


@router.post("/items/{item_id}/source-decisions/{decision_id}/undo")
def undo_source_decision(
    item_id: str, decision_id: str, request: Request,
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    item, _, _ = _require_visible_item(db, item_id, admin)
    try:
        decision = undo_source_review(db, item, admin.id, decision_id)
    except SourceReviewError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    log_audit(db, "undo_source_review", "catalog_item", item.id, user=admin,
              details={"decision_id": decision.id}, ip_address=get_client_ip(request))
    return {"decision_id": decision.id}


@router.post("/items/{item_id}/web-sources", status_code=201)
def save_virtual_web_source(
    item_id: str, body: AssetWebSourceRequest, request: Request,
    admin: User = Depends(require_admin), db: Session = Depends(get_db),
):
    item, asset, _ = _require_visible_item(db, item_id, admin)
    if asset:
        from app.api.assets import add_asset_web_source

        return add_asset_web_source(asset.id, body, request, admin, db)
    url, summary = str(body.url), body.summary.strip()
    _validate_public_reference(url)
    if body.use_as_description and not summary:
        raise HTTPException(status_code=422, detail="Enter a summary to use as the product description.")
    source = record_web_source(db, item.id, url, summary)
    if body.use_as_description:
        record_product_field(db, item.id, source_id="manual:description", field_name="description",
                             value=summary, provenance="manual", evidence="Manually entered source summary")
    db.flush()
    sync_item_fts(db, item.id)
    log_audit(db, "confirm_web_source", "catalog_item", item.id, user=admin,
              details={"source_id": source.source_id}, ip_address=get_client_ip(request))
    return {"source_id": source.source_id, "description_applied": body.use_as_description}


@router.get("/enrichment/providers")
def list_offline_providers(_user: User = Depends(require_search)):
    return {"providers": [{"id": label, "status": "disabled", "operations": [],
                           "reason": "Live provider admission is required"}
                          for label in ("fab", "polyhaven", "sketchfab", "generic")]}


def _sign_search(payload: str) -> str:
    return hmac.new(get_settings().secret_key.encode(), f"depot-browser-search:{payload}".encode(), hashlib.sha256).hexdigest()


@router.post("/enrichment/preview")
def preview_public_search(body: BrowserSearchRequest, user: User = Depends(require_search), db: Session = Depends(get_db)):
    item, asset, _ = _require_visible_item(db, body.item_id, user)
    if not outbound_title_allowed(db, item, asset):
        raise HTTPException(status_code=403, detail="Source policy restricts public search for this item.")
    try:
        terms = normalize_reviewed_terms(body.terms)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    domains = " OR ".join(f"site:{domain}" for domain in _SITES[body.site])
    query = " ".join(filter(None, [terms, f"({domains})" if len(_SITES[body.site]) > 1 else domains]))
    expires = int(time.time()) + _SEARCH_TTL
    payload = base64.urlsafe_b64encode(json.dumps([user.id, item.id, query, body.kind, expires]).encode()).decode()
    return {"provider": "brave", "operation": body.kind, "payload": query, "expires_at": expires,
            "item_ids": [item.id], "policy": "user_opened_browser",
            "browser_url": f"/api/enrichment/browser-search?{urlencode({'review': payload + '.' + _sign_search(payload)})}"}


@router.get("/enrichment/browser-search")
def open_reviewed_search(
    review: str = Query(max_length=2500), user: User = Depends(require_search), db: Session = Depends(get_db),
):
    try:
        payload, signature = review.split(".", 1)
        if not signature.isascii() or not hmac.compare_digest(signature, _sign_search(payload)):
            raise ValueError()
        actor, item_id, query, kind, expires = json.loads(base64.urlsafe_b64decode(payload))
        if actor != user.id or time.time() >= expires or kind not in {"search", "images"}:
            raise ValueError()
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(status_code=409, detail="Review the public search terms again.") from exc
    item, asset, _ = _require_visible_item(db, item_id, user)
    if not outbound_title_allowed(db, item, asset):
        raise HTTPException(status_code=403, detail="Source policy now restricts public search.")
    return RedirectResponse(f"https://search.brave.com/{kind}?{urlencode({'q': query})}",
                            headers={"Referrer-Policy": "no-referrer", "Cache-Control": "private, no-store"})
