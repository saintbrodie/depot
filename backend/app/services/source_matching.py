"""Versioned offline source candidates, review and field provenance."""

import hashlib
import json
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import literal, or_, select

from app.models.asset import Asset
from app.models.catalog import (
    CatalogApplication, CatalogDecision, CatalogGroup, CatalogItem, CatalogMembership, CatalogOccurrence, CatalogProductChild,
    CatalogProductField, CatalogProductSource,
)
from app.services.catalog import _iso_now, get_current_decision, record_catalog_decision, record_product_field, resolve_product_field
from app.services.catalog_access import Operation, occurrence_access
from app.services.source_evidence import public_reference


REVIEW_FIELDS = ("title", "publisher", "description")
LOCAL_CANDIDATE_TYPES = ("structured_manifest", "local_document")


class SourceReviewError(ValueError):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def _revision(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def synchronize_structured_sources(db, item: CatalogItem, asset: Asset, candidates: list[dict]) -> None:
    observed_apps = set(json.loads(asset.technical_metadata_json or "{}").get("creative", {}).get("applications", ()))
    structured = [row for row in candidates if row["evidence"] == "structured_manifest"]
    unique = {(row["provider"], row["product_id"], row["edition"], row["application"]) for row in structured}
    seen = set()
    for row in candidates:
        if row["url"] in seen:
            continue
        seen.add(row["url"])
        source_id = str(uuid5(NAMESPACE_URL, f"depot:local-source:{item.id}:{row['url']}"))
        trusted = row["evidence"] == "structured_manifest"
        state = "suggested"
        if trusted:
            state = "verified_local" if len(unique) == 1 and row["application"] in observed_apps else "conflict"
        revision = _revision([row, sorted(unique), sorted(observed_apps)] if trusted else row)
        source = db.get(CatalogProductSource, source_id)
        if source is None:
            source = CatalogProductSource(source_id=source_id, item_id=item.id, provider_key=row["provider"],
                                          external_id=row["product_id"], canonical_url=row["url"], fetch_status="disabled")
            db.add(source)
        if source.evidence_revision != revision or source.review_decision_id is None:
            if source.evidence_revision and source.evidence_revision != revision:
                _retire_review_fields(db, source)
            if source.evidence_revision != revision:
                source.review_decision_id = None
            source.association_state = state
        source.evidence_type = row["evidence"]
        source.evidence_revision = revision
        source.last_observed_at = _iso_now()
        for field in db.scalars(select(CatalogProductField).where(
            CatalogProductField.item_id == item.id, CatalogProductField.source_id == source_id,
            CatalogProductField.revision == "candidate",
        )):
            if not row.get(field.field_name):
                db.delete(field)
        for key in REVIEW_FIELDS:
            if row.get(key):
                record_product_field(db, item.id, source_id=source_id, field_name=key, value=row[key],
                                     provenance="inferred", revision="candidate", status="superseded", evidence=row["evidence"])
    for previous in db.scalars(select(CatalogProductSource).where(
        CatalogProductSource.item_id == item.id, CatalogProductSource.evidence_type.in_(LOCAL_CANDIDATE_TYPES),
    )):
        if previous.canonical_url not in seen and previous.association_state in ("suggested", "confirmed", "verified_local", "conflict"):
            previous.association_state = "stale"
            _retire_review_fields(db, previous)


def _retire_review_fields(db, source: CatalogProductSource) -> None:
    for field in db.scalars(select(CatalogProductField).where(
        CatalogProductField.item_id == source.item_id, CatalogProductField.source_id == source.source_id,
        CatalogProductField.provenance == "approved_suggestion", CatalogProductField.status == "active",
    )):
        field.status = "superseded"


def outbound_title_allowed(db, item: CatalogItem, asset: Asset | None) -> bool:
    parents = select(literal(item.id).label("id")).cte(recursive=True)
    parents = parents.union(select(CatalogProductChild.child_item_id).where(
        CatalogProductChild.parent_item_id == parents.c.id, CatalogProductChild.state.in_(("active", "suggested")),
    ))
    relevant = select(CatalogMembership.occurrence_id).where(
        CatalogMembership.parent_item_id.in_(select(parents.c.id)), CatalogMembership.state.in_(("active", "suggested")),
    )
    bound = CatalogOccurrence.id.in_(relevant)
    if asset:
        descendants = select(Asset.id).where(
            Asset.library_id == asset.library_id,
            Asset.relative_path >= asset.relative_path + "/", Asset.relative_path < asset.relative_path + "0",
        )
        bound = or_(bound, CatalogOccurrence.container_asset_id == asset.id, CatalogOccurrence.container_asset_id.in_(descendants))
    # Unknown rights may still be reviewed. Explicitly restricted content and
    # occurrences that withhold local analysis must stay out of a public query.
    return not db.scalar(select(CatalogOccurrence.id).where(
        bound, ~occurrence_access(CatalogOccurrence, Operation.ANALYZE),
    ).limit(1))


def review_item_sources(db, item: CatalogItem, asset: Asset | None, *, include_rejected: bool = False) -> dict:
    from app.models.catalog import CatalogProduct
    from app.services.source_evidence import public_title

    product = db.get(CatalogProduct, item.id)
    group = db.get(CatalogGroup, item.id) if not asset else None
    title = asset.title if asset else ((product.title_override if product else None) or (
        group.boundary_key.rsplit("/", 1)[-1] if group else ""
    ))
    publisher = asset.publisher if asset else (product.original_publisher if product else "")
    defaults = {"title": title, "publisher": publisher,
                "description": asset.description if asset else (product.description_override if product else "")}
    overrides = set(json.loads(asset.manual_override_fields_json or "[]")) if asset else set()
    current_fields = {
        key: (defaults[key], {"provenance": "manual"}) if key in overrides
        else resolve_product_field(db, item.id, key, fallback=defaults[key])
        for key in REVIEW_FIELDS
    }
    local = json.loads(asset.technical_metadata_json or "{}").get("local_product_evidence") or {} if asset else {}
    structured = {row["url"]: row for row in local.get("source_candidates", ())
                  if row["evidence"] == "structured_manifest"}
    apps = sorted(db.scalars(select(CatalogApplication.application).where(
        CatalogApplication.item_id == item.id, CatalogApplication.version == "",
    )))
    statuses = ("verified_local", "confirmed", "conflict", "suggested", "unlinked", "stale")
    if include_rejected:
        statuses += ("rejected",)
    sources = db.scalars(select(CatalogProductSource).where(
        CatalogProductSource.item_id == item.id, CatalogProductSource.association_state.in_(statuses),
    ).order_by(CatalogProductSource.source_id)).all()
    priority = {state: index for index, state in enumerate(statuses)}
    candidates = []
    for source in sorted(sources, key=lambda row: (
        priority[row.association_state], row.provider_key, row.external_id or "", row.source_id,
    )):
        try:
            public = public_reference(source.canonical_url)
        except ValueError:
            continue
        if len(candidates) == 5:
            break
        fields = []
        for field in db.scalars(select(CatalogProductField).where(
            CatalogProductField.item_id == item.id, CatalogProductField.source_id == source.source_id,
            CatalogProductField.revision == "candidate", CatalogProductField.field_name.in_(REVIEW_FIELDS),
        ).order_by(CatalogProductField.field_name)):
            current, provenance = current_fields[field.field_name]
            fields.append({"name": field.field_name, "current": current, "proposed": json.loads(field.value_json),
                           "current_provenance": provenance["provenance"] if provenance else "local"})
        current_decision = get_current_decision(db, "source_review", f"source:{source.source_id}")
        candidates.append({
            "id": source.source_id, "provider": source.provider_key, "external_id": source.external_id,
            "url": public.canonical_url, "state": source.association_state, "fetch_status": source.fetch_status,
            "evidence": source.evidence_type, "fields": fields,
            "edition": structured.get(source.canonical_url, {}).get("edition"),
            "application": structured.get(source.canonical_url, {}).get("application"),
            "conflict": "Local identities, editions or applications disagree" if source.association_state == "conflict" else None,
            "revision": _revision([source.evidence_revision, source.association_state, source.review_decision_id, fields]),
            "decision_id": current_decision.id if current_decision and current_decision.action != "undo" else None,
        })
    return {"item_id": item.id, "asset_id": item.asset_id, "title": current_fields["title"][0] or "Untitled item",
            "publisher": current_fields["publisher"][0], "description": current_fields["description"][0] or "",
            "public_title": public_title(title or ""), "applications": apps, "candidates": candidates,
            "currency": "unknown", "allow_browser_search": outbound_title_allowed(db, item, asset)}


def apply_source_review(db, item, asset, actor_id, source_id, revision, action, selected_fields, replace_id=None):
    review = review_item_sources(db, item, asset, include_rejected=True)
    candidate = next((row for row in review["candidates"] if row["id"] == source_id), None)
    source = db.get(CatalogProductSource, source_id)
    if not candidate or not source or candidate["revision"] != revision:
        raise SourceReviewError("Source evidence changed. Review the current candidates again.")
    if action in {"confirm", "replace"} and source.association_state == "conflict":
        raise SourceReviewError("Resolve conflicting evidence before confirming this source.")
    fields = {field["name"]: field["proposed"] for field in candidate["fields"]}
    selected_fields = sorted(set(selected_fields))
    if not set(selected_fields) <= fields.keys() or (selected_fields and action not in {"confirm", "replace", "lock_fields"}):
        raise SourceReviewError("Choose only fields from the reviewed candidate.", 422)
    if action == "lock_fields" and source.association_state not in {"confirmed", "verified_local"}:
        raise SourceReviewError("Confirm the source before locking fields.", 422)
    prior = db.get(CatalogProductSource, replace_id) if replace_id and action == "replace" else None
    if action == "replace" and (prior is None or prior.source_id == source_id or prior.item_id != item.id
                                or prior.association_state not in {"confirmed", "verified_local"}):
        raise SourceReviewError("Choose a current source to replace.", 422)
    states = [[row.source_id, row.association_state, row.review_decision_id, row.evidence_revision]
              for row in [source, *([prior] if prior else [])]]
    overridden_fields = db.scalars(select(CatalogProductField).where(
        CatalogProductField.item_id == item.id, CatalogProductField.field_name.in_(selected_fields),
        CatalogProductField.provenance == "approved_suggestion", CatalogProductField.status == "active",
    )).all() if selected_fields else []
    decision = record_catalog_decision(
        db, scope="source_review", target_key=f"source:{source_id}", item_id=item.id, actor_id=actor_id,
        action=action, rule_name="offline_source_review", evidence_revision=source.evidence_revision,
        payload={"previous_sources": states, "selected_fields": sorted(selected_fields),
                 "overridden_fields": [[field.source_id, field.field_name, field.ordinal, field.revision] for field in overridden_fields]},
    )
    if prior:
        prior.association_state, prior.review_decision_id = "unlinked", decision.id
    if action != "lock_fields":
        source.association_state = {"confirm": "confirmed", "replace": "confirmed", "reject": "rejected", "unlink": "unlinked"}[action]
    source.review_decision_id = decision.id
    for field in overridden_fields:
        field.status = "superseded"
    for key in sorted(selected_fields):
        record_product_field(db, item.id, source_id=source_id, field_name=key, value=fields[key],
                             revision=decision.id, provenance="approved_suggestion", evidence=source.evidence_type)
    _refresh_text(db, item)
    return decision


def undo_source_review(db, item, actor_id, decision_id):
    decision = db.get(CatalogDecision, decision_id)
    if not decision or decision.item_id != item.id or decision.scope != "source_review" or not decision.is_current or decision.action == "undo":
        raise SourceReviewError("Current source review not found.", 404)
    payload = json.loads(decision.payload_json)
    states = payload["previous_sources"]
    for source_id, state, previous_decision, revision in states:
        source = db.get(CatalogProductSource, source_id)
        if (source is None or source.association_state == "stale"
                or source.review_decision_id != decision.id or source.evidence_revision != revision):
            raise SourceReviewError("Source evidence changed after this review.")
        source.association_state, source.review_decision_id = state, previous_decision
    for field in db.scalars(select(CatalogProductField).where(
        CatalogProductField.item_id == item.id, CatalogProductField.revision == decision.id,
    )):
        field.status = "superseded"
    for key in payload.get("overridden_fields", ()):
        field = db.get(CatalogProductField, (item.id, *key))
        if field and field.status == "superseded":
            field.status = "active"
    undone = record_catalog_decision(
        db, scope="source_review", target_key=decision.target_key, item_id=item.id, actor_id=actor_id,
        action="undo", rule_name="offline_source_review", evidence_revision=decision.evidence_revision,
        payload={"reverted_decision_id": decision.id},
    )
    _refresh_text(db, item)
    return undone


def _refresh_text(db, item):
    from app.services.search import bump_catalog_generation, sync_item_fts

    if item.asset_id:
        asset = db.get(Asset, item.asset_id)
        metadata = json.loads(asset.technical_metadata_json or "{}")
        metadata["source_review_revision"] = True
        asset.technical_metadata_json = json.dumps(metadata)
    db.flush()
    sync_item_fts(db, item.id)
    bump_catalog_generation(db)
