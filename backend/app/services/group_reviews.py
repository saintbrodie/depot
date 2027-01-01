"""Explicit, reversible changes to creative group membership and cover selection."""

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.asset import Asset
from app.models.catalog import CatalogDecision, CatalogGroup, CatalogItem, CatalogMembership, CatalogOccurrence
from app.services.catalog import (
    CREATIVE_GROUP_KINDS,
    get_current_decision,
    record_catalog_decision,
    record_product_field,
    would_create_item_cycle,
)
from app.services.catalog_access import Operation, asset_access, occurrence_access


class GroupReviewError(ValueError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def move_member(
    db: Session, source: CatalogItem, target: CatalogItem, occurrence_id: str, actor_id: str,
) -> CatalogDecision:
    if source.id == target.id or source.library_id != target.library_id:
        raise GroupReviewError("Choose a different group from the same library.")
    groups = [db.get(CatalogGroup, item.id) for item in (source, target)]
    if any(group is None or group.group_kind not in CREATIVE_GROUP_KINDS - {"variant_kit"} for group in groups):
        raise GroupReviewError("This change requires two creative groups with physical members.")
    row = db.execute(
        select(CatalogMembership, CatalogOccurrence).join(CatalogOccurrence,
            CatalogOccurrence.id == CatalogMembership.occurrence_id)
        .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
        .where(CatalogMembership.parent_item_id == source.id, CatalogMembership.occurrence_id == occurrence_id,
               CatalogMembership.state == "active", Asset.library_id == source.library_id,
               CatalogOccurrence.member_key == "", CatalogOccurrence.state == "available",
               occurrence_access(CatalogOccurrence, Operation.SEARCH), asset_access(actor_id))
        .order_by(CatalogMembership.role).limit(1)
    ).first()
    if row is None:
        raise GroupReviewError("Member not found.", 404)
    member, occurrence = row
    if member.anchor_occurrence_id or member.role == "alternate":
        raise GroupReviewError("Review alternate copies in the group that holds their source.")
    if would_create_item_cycle(db, target.id, occurrence.item_id):
        raise GroupReviewError("The move would create a group cycle.", 409)
    key = f"move:{occurrence_id}"
    preceding = get_current_decision(db, "membership", key)
    if preceding and preceding.action == "move":
        raise GroupReviewError("Undo the previous move before assigning this member again.", 409)
    destination = db.get(CatalogMembership, (target.id, occurrence.id, member.role))
    decision = record_catalog_decision(
        db, scope="membership", target_key=key, item_id=source.id, actor_id=actor_id,
        action="move", rule_name="manual_reassignment", evidence_revision=occurrence.source_revision,
        payload={
            "occurrence_id": occurrence.id, "role": member.role, "target_item_id": target.id,
            "source_decision": member.decision_id,
            "target_state": destination.state if destination else "missing",
            "target_decision": destination.decision_id if destination else None,
        },
    )
    if destination is None:
        destination = CatalogMembership(parent_item_id=target.id, occurrence_id=occurrence.id,
                                        role=member.role, source_revision=occurrence.source_revision)
        db.add(destination)
    destination.state, destination.decision_id = "active", decision.id
    member.state, member.decision_id = "split", decision.id
    _publish_review(db)
    return decision


def undo_member_move(db: Session, source_id: str, decision_id: str, actor_id: str) -> CatalogDecision:
    decision = db.get(CatalogDecision, decision_id)
    if not decision or (decision.scope, decision.action, decision.item_id) != ("membership", "move", source_id) or not decision.is_current:
        raise GroupReviewError("Current move not found.", 404)
    state = json.loads(decision.payload_json)
    occurrence_id, role = state["occurrence_id"], state["role"]
    source = db.get(CatalogMembership, (source_id, occurrence_id, role))
    target = db.get(CatalogMembership, (state["target_item_id"], occurrence_id, role))
    occurrence = db.get(CatalogOccurrence, occurrence_id)
    available = occurrence is not None and occurrence.state == "available"
    if source:
        source.state = "active" if available else "missing"
        source.decision_id = state.get("source_decision")
    if target:
        target.state = state["target_state"] if available else "missing"
        target.decision_id = state.get("target_decision")
    undone = record_catalog_decision(
        db, scope="membership", target_key=decision.target_key, item_id=source_id, actor_id=actor_id,
        action="undo", rule_name="manual_reassignment", evidence_revision=decision.evidence_revision,
        payload={"reverted_decision_id": decision.id},
    )
    _publish_review(db)
    return undone


def set_group_cover(db: Session, item_id: str, user_id: str, occurrence_id: str | None) -> None:
    if occurrence_id is not None and not db.scalar(
        select(CatalogOccurrence.id).select_from(CatalogMembership)
        .join(CatalogOccurrence, CatalogOccurrence.id == CatalogMembership.occurrence_id)
        .join(Asset, Asset.id == CatalogOccurrence.container_asset_id)
        .where(CatalogMembership.parent_item_id == item_id, CatalogMembership.occurrence_id == occurrence_id,
               CatalogMembership.state == "active", CatalogOccurrence.state == "available",
               occurrence_access(CatalogOccurrence, Operation.PREVIEW), asset_access(user_id, Operation.PREVIEW))
    ):
        raise GroupReviewError("Preview source not found.", 404)
    record_product_field(db, item_id, source_id="manual:group-cover", field_name="cover_occurrence",
                         value=occurrence_id, provenance="manual", evidence="Selected group member")
    _publish_review(db)


def _publish_review(db: Session) -> None:
    from app.services.search import bump_catalog_generation

    bump_catalog_generation(db)
    db.flush()
