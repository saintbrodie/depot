"""Versioned offline source candidates, review and field provenance."""

import hashlib
import json
from collections import defaultdict
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import aliased

from app.models.asset import Asset
from app.models.catalog import (
    CatalogApplication, CatalogDecision, CatalogGroup, CatalogItem, CatalogMembership, CatalogOccurrence, CatalogProduct,
    CatalogProductChild, CatalogProductField, CatalogProductSource,
)
from app.services.catalog import (
    CREATIVE_GROUP_KINDS, LEGACY_SEQUENCE_FRAME_PREFIX, _iso_now, eligible_product_fields, get_current_decision,
    record_catalog_decision, record_product_field,
)
from app.services.catalog_access import Operation, asset_access, occurrence_access, ready_preview_access
from app.services.source_evidence import public_reference, public_title


REVIEW_FIELDS = ("title", "publisher", "description")
LOCAL_CANDIDATE_TYPES = ("structured_manifest", "local_document")
REVIEW_STATES = ("verified_local", "confirmed", "conflict", "suggested", "unlinked", "stale")
CONFIRMED_STATES = ("verified_local", "confirmed")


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
    return item.id not in _restricted_review_titles(db, [item.id], [asset.id] if asset else [])


def _source_order(statuses):
    row = CatalogProductSource
    priority = {state: index for index, state in enumerate(statuses)}
    return (case(priority, value=row.association_state), row.provider_key,
            func.coalesce(row.external_id, ""), row.source_id)


def _review_sources(statuses=REVIEW_STATES):
    row = CatalogProductSource
    return select(row).where(
        row.association_state.in_(statuses), func.depot_public_reference(row.canonical_url),
    )


def review_item_access(user_id):
    """Apply the detail route's physical, creative group and sequence visibility to the queue."""
    group_states = ("active", "suggested", "split", "ignored")
    visible_memberships = (
        select(CatalogMembership.parent_item_id.label("item_id"))
        .join(CatalogOccurrence, CatalogOccurrence.id == CatalogMembership.occurrence_id)
        .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
        .where(CatalogMembership.state.in_(group_states), CatalogOccurrence.state == "available",
               Asset.availability_status == "available", occurrence_access(CatalogOccurrence, Operation.SEARCH),
               asset_access(user_id))
        .cte("visible_review_groups", recursive=True)
    )
    visible_groups = visible_memberships.union(select(CatalogProductChild.parent_item_id).where(
        CatalogProductChild.child_item_id == visible_memberships.c.item_id,
        CatalogProductChild.state.in_(group_states),
    ))
    creative_group = select(1).where(
        CatalogGroup.item_id == CatalogItem.id, CatalogGroup.group_kind.in_(CREATIVE_GROUP_KINDS),
    ).correlate(CatalogItem).exists()
    first_occurrence = aliased(CatalogOccurrence)
    root = select(first_occurrence.id).where(first_occurrence.item_id == CatalogItem.id).limit(1).correlate(
        CatalogItem,
    ).scalar_subquery()
    denied_frame = (
        select(1).select_from(CatalogOccurrence).join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
        .where(CatalogOccurrence.id == root,
               CatalogOccurrence.member_key.startswith(LEGACY_SEQUENCE_FRAME_PREFIX),
               ~and_(asset_access(user_id), occurrence_access(CatalogOccurrence, Operation.SEARCH)))
        .correlate(CatalogItem).exists()
    )
    return case(
        (CatalogItem.asset_id.is_not(None), asset_access(user_id)),
        else_=and_(or_(~creative_group, CatalogItem.id.in_(select(visible_groups.c.item_id))), ~denied_frame),
    )


def _missing_publisher(now):
    publisher = eligible_product_fields(now).with_only_columns(CatalogProductField.value_json).where(
        CatalogProductField.item_id == CatalogItem.id, CatalogProductField.field_name == "publisher",
    ).correlate(CatalogItem).limit(1).scalar_subquery()
    fallback = case((Asset.id.is_not(None), Asset.publisher), else_=CatalogProduct.original_publisher)
    overrides = func.json_each(Asset.manual_override_fields_json).table_valued("value")
    manual = select(1).select_from(overrides).where(overrides.c.value == "publisher").correlate(Asset).exists()
    value = case((and_(~manual, func.json_valid(publisher) == 1), publisher), else_=func.json_quote(fallback))
    return case(
        (func.json_type(value).in_(("array", "object")), ~select(1).select_from(func.json_each(value)).correlate(
            Asset, CatalogItem, CatalogProduct,
        ).exists()),
        else_=func.coalesce(func.json_extract(value, "$").in_([0, ""]), True),
    )


def review_reason_flags(user_id, now):
    """SQL predicates use the same candidate order and five-candidate cap as review cards."""
    row = CatalogProductSource
    top = _review_sources().with_only_columns(row.association_state).where(
        row.item_id == CatalogItem.id,
    ).order_by(*_source_order(REVIEW_STATES)).correlate(CatalogItem).limit(5).subquery()

    def candidate_state(*states):
        return select(1).select_from(top).where(top.c.association_state.in_(states)).exists()

    confirmed = candidate_state(*CONFIRMED_STATES)
    return {
        "unmatched": ~confirmed,
        "suggested": candidate_state("suggested"),
        "conflict": candidate_state("conflict"),
        "confirmed": confirmed,
        "stale": candidate_state("stale"),
        "missing_preview": ~ready_preview_access(user_id),
        "missing_publisher": _missing_publisher(now),
        "unknown_rights": ~select(1).where(
            CatalogOccurrence.container_asset_id == Asset.id, CatalogOccurrence.member_key == "",
            CatalogOccurrence.license_status == "known",
        ).correlate(Asset).exists(),
    }


def _restricted_review_titles(db, item_ids, asset_ids):
    # Unknown rights remain reviewable. A restricted occurrence or one that
    # withholds analysis must stay out of an outbound query.
    descendants = select(CatalogItem.id.label("root_id"), CatalogItem.id.label("item_id")).where(
        CatalogItem.id.in_(item_ids),
    ).cte("review_descendants", recursive=True)
    descendants = descendants.union(select(descendants.c.root_id, CatalogProductChild.child_item_id).where(
        CatalogProductChild.parent_item_id == descendants.c.item_id,
        CatalogProductChild.state.in_(("active", "suggested")),
    ))
    restricted_items = set(db.scalars(
        select(descendants.c.root_id).join(CatalogMembership, CatalogMembership.parent_item_id == descendants.c.item_id)
        .join(CatalogOccurrence, CatalogOccurrence.id == CatalogMembership.occurrence_id)
        .where(CatalogMembership.state.in_(("active", "suggested")),
               ~occurrence_access(CatalogOccurrence, Operation.ANALYZE)).distinct(),
    ))
    if asset_ids:
        child = aliased(Asset)
        restricted_items.update(db.scalars(select(CatalogItem.id).join(Asset, Asset.id == CatalogItem.asset_id).where(
            Asset.id.in_(asset_ids),
            select(1).select_from(child).join(CatalogOccurrence, CatalogOccurrence.container_asset_id == child.id).where(
                child.library_id == Asset.library_id,
                or_(child.id == Asset.id, and_(
                    child.relative_path >= Asset.relative_path + "/", child.relative_path < Asset.relative_path + "0",
                )),
                ~occurrence_access(CatalogOccurrence, Operation.ANALYZE),
            ).correlate(Asset).exists(),
        )))
    return restricted_items


def review_items_sources(db, rows, *, include_rejected=False, now=None):
    """Fetch only page data, with a fixed number of queries for the entire page."""
    if not rows:
        return []
    item_ids = [item.id for item, _ in rows]
    asset_ids = [asset.id for _, asset in rows if asset]
    virtual_ids = [item.id for item, asset in rows if asset is None]
    groups = {group.item_id: group for group in db.scalars(
        select(CatalogGroup).where(CatalogGroup.item_id.in_(virtual_ids)),
    )} if virtual_ids else {}
    products = {product.item_id: product for product in db.scalars(
        select(CatalogProduct).where(CatalogProduct.item_id.in_(virtual_ids)),
    )} if virtual_ids else {}
    apps = defaultdict(list)
    for item_id, app in db.execute(select(CatalogApplication.item_id, CatalogApplication.application).where(
        CatalogApplication.item_id.in_(item_ids), CatalogApplication.version == "",
    ).order_by(CatalogApplication.application)):
        apps[item_id].append(app)
    field = CatalogProductField
    resolved = {}
    for best in db.scalars(eligible_product_fields(now or _iso_now()).where(
        field.item_id.in_(item_ids), field.field_name.in_(REVIEW_FIELDS),
    )):
        resolved.setdefault((best.item_id, best.field_name), best)
    statuses = REVIEW_STATES + ("rejected",) if include_rejected else REVIEW_STATES
    ordered = _review_sources(statuses).add_columns(func.row_number().over(
        partition_by=CatalogProductSource.item_id, order_by=_source_order(statuses),
    ).label("position")).where(CatalogProductSource.item_id.in_(item_ids)).subquery()
    sources = defaultdict(list)
    source_ids = []
    for candidate in db.scalars(select(aliased(CatalogProductSource, ordered)).where(ordered.c.position <= 5).order_by(
        ordered.c.item_id, ordered.c.position,
    )):
        sources[candidate.item_id].append(candidate)
        source_ids.append(candidate.source_id)
    proposed = defaultdict(list)
    decisions = {}
    if source_ids:
        for row in db.scalars(select(field).where(
            field.item_id.in_(item_ids), field.source_id.in_(source_ids),
            field.revision == "candidate", field.field_name.in_(REVIEW_FIELDS),
        ).order_by(field.field_name)):
            proposed[row.item_id, row.source_id].append(row)
        decisions = {target: decision for target, decision in db.execute(select(
            CatalogDecision.target_key, CatalogDecision.id,
        ).where(CatalogDecision.scope == "source_review", CatalogDecision.is_current == 1,
                CatalogDecision.target_key.in_([f"source:{source_id}" for source_id in source_ids]),
                CatalogDecision.action != "undo"))}
    restricted = _restricted_review_titles(db, item_ids, asset_ids)
    reviews = []
    for item, asset in rows:
        product, group = products.get(item.id), groups.get(item.id)
        title = asset.title if asset else (
            (product.title_override if product else None) or (group.boundary_key.rsplit("/", 1)[-1] if group else "")
        )
        defaults = {
            "title": title, "publisher": asset.publisher if asset else (product.original_publisher if product else ""),
            "description": asset.description if asset else (product.description_override if product else ""),
        }
        overrides = set(json.loads(asset.manual_override_fields_json or "[]")) if asset else set()
        current = {}
        for name, default in defaults.items():
            best = resolved.get((item.id, name))
            if name in overrides or best is None:
                current[name] = (default, "manual" if name in overrides else "local")
            else:
                try:
                    value = json.loads(best.value_json)
                except (TypeError, ValueError):
                    value = default
                current[name] = (value, best.provenance)
        local = json.loads(asset.technical_metadata_json or "{}").get("local_product_evidence") or {} if asset else {}
        structured = {row["url"]: row for row in local.get("source_candidates", ())
                      if row["evidence"] == "structured_manifest"}
        candidates = []
        for candidate in sources[item.id]:
            fields = [{
                "name": row.field_name, "current": current[row.field_name][0], "proposed": json.loads(row.value_json),
                "current_provenance": current[row.field_name][1],
            } for row in proposed[item.id, candidate.source_id]]
            evidence = structured.get(candidate.canonical_url, {})
            candidates.append({
                "id": candidate.source_id, "provider": candidate.provider_key, "external_id": candidate.external_id,
                "url": public_reference(candidate.canonical_url).canonical_url, "state": candidate.association_state,
                "fetch_status": candidate.fetch_status, "evidence": candidate.evidence_type, "fields": fields,
                "edition": evidence.get("edition"), "application": evidence.get("application"),
                "conflict": "Local identities, editions or applications disagree" if candidate.association_state == "conflict" else None,
                "revision": _revision([candidate.evidence_revision, candidate.association_state, candidate.review_decision_id, fields]),
                "decision_id": decisions.get(f"source:{candidate.source_id}"),
            })
        reviews.append({
            "item_id": item.id, "asset_id": item.asset_id, "title": current["title"][0] or "Untitled item",
            "publisher": current["publisher"][0], "description": current["description"][0] or "",
            "public_title": public_title(title or ""), "applications": apps[item.id], "candidates": candidates,
            "currency": "unknown", "allow_browser_search": item.id not in restricted,
        })
    return reviews


def review_item_sources(db, item, asset, *, include_rejected=False):
    return review_items_sources(db, [(item, asset)], include_rejected=include_rejected)[0]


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
