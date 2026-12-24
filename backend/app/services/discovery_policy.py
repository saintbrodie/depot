"""Read-only Automatic policy previews and confirmation bound to the reviewed inventory."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import asdict, dataclass
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.asset import Asset
from app.models.job import BackgroundJob
from app.models.library import Library
from app.services.automatic_discovery import AutomaticOptions
from app.services.catalog_access import asset_access, library_access
from app.services.handler_contracts import DiscoveryRequest
from app.services.handlers import observe_library

_CONFIRMATION_TTL = 900


class DiscoveryPolicyError(ValueError):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class PolicyReview:
    state_revision: str
    inventory_revision: str
    config: dict[str, Any]
    report: dict[str, Any]


def normalized_discovery_config(kind: str, config: dict[str, Any]) -> dict[str, Any]:
    from app.core.path_guard import normalize_relative_path

    if "case_sensitive" in config and config["case_sensitive"] is not None and not isinstance(config["case_sensitive"], bool):
        raise ValueError("The case_sensitive option must be true, false, or omitted.")
    extra: dict[str, Any] = {}
    if "case_sensitive" in config and isinstance(config["case_sensitive"], bool):
        extra["case_sensitive"] = config["case_sensitive"]
    if "mount_sentinel" in config and config["mount_sentinel"] is not None:
        raw_sentinel = config["mount_sentinel"]
        if not isinstance(raw_sentinel, str):
            raise ValueError("mount_sentinel must be a relative path string or omitted.")
        trimmed = raw_sentinel.strip()
        if trimmed:
            norm = normalize_relative_path(trimmed)
            if not norm or len(norm) > 256:
                raise ValueError("mount_sentinel must be a non-empty relative path up to 256 characters.")
            extra["mount_sentinel"] = norm
    if kind != "automatic":
        return {**config, **extra} if extra else config
    options = AutomaticOptions.from_config(config)
    return {
        **config, "exclude_paths": list(options.exclude_paths), "allow_software": options.allow_software,
        "exclude_runtime_dirs": options.exclude_runtime_dirs, "exclude_dir_names": list(options.exclude_dir_names),
        "discovery_hint": options.hint, "subtree_hints": dict(options.subtree_hints),
        **extra,
    }


def _json(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=True).encode()


def _library_state(db: Session, library: Library, user_id: str) -> tuple[list, str]:
    if not db.scalar(select(library_access(library.id, user_id))):
        raise DiscoveryPolicyError("Connection not available", 404)
    active_scan = db.scalar(select(BackgroundJob.id).where(
        BackgroundJob.job_type.in_(("scan_library", "reindex_asset")),
        BackgroundJob.status.in_(("queued", "running")),
        or_(
            BackgroundJob.library_id == library.id,
            BackgroundJob.asset_id.in_(select(Asset.id).where(Asset.library_id == library.id)),
        ),
    ).limit(1))
    if active_scan:
        raise DiscoveryPolicyError("Finish the active scan or reindex before reviewing discovery policy.")
    rows = db.execute(select(
        Asset.id, Asset.relative_path, Asset.content_fingerprint, Asset.availability_status,
        asset_access(user_id, apply_discovery_policy=False).label("visible"),
    ).where(Asset.library_id == library.id, Asset.is_demo.is_(False)).order_by(Asset.id)).all()
    if any(not row.visible for row in rows):
        raise DiscoveryPolicyError("Connection not available", 404)
    state = [
        library.id, library.library_type, library.root_path, library.unc_path,
        library.discovery_config_json, str(library.updated_at), [tuple(row) for row in rows],
    ]
    return rows, hashlib.sha256(_json(state)).hexdigest()


def review_policy(db: Session, library: Library, user_id: str, config: dict[str, Any]) -> PolicyReview:
    rows, state_revision = _library_state(db, library, user_id)
    hypothetical = Library(id=library.id, library_type="automatic", root_path=library.root_path)
    observation = observe_library(hypothetical, DiscoveryRequest(), options={**config, "compute_dir_sizes": False})
    observed = {item.relative_path: item for item in observation.assets}
    retained = {row.relative_path for row in rows}
    added = sorted(observed.keys() - retained)
    unmatched = sorted(retained - observed.keys())
    options = AutomaticOptions.from_config(config)
    existing_available = {row.relative_path for row in rows if row.availability_status == "available"}
    conflicts = set()
    for path in added:
        for parent in PurePosixPath(path).parents:
            relative = parent.as_posix()
            if relative in existing_available and relative not in observed and not options.has_excluded_descendant(relative):
                conflicts.add(relative)
    for path in unmatched:
        if path in existing_available and not options.excludes(path) and any(
            parent.as_posix() in observed for parent in PurePosixPath(path).parents
        ):
            conflicts.add(path)
    revision = hashlib.sha256(_json(sorted(
        (path, item.kind, item.package_format, item.content_fingerprint) for path, item in observed.items()
    ))).hexdigest()
    report = {
        "library_id": library.id,
        "current_mode": library.library_type,
        "target_mode": "automatic",
        "observed_count": len(observed),
        "matched_count": len(retained & observed.keys()),
        "new_count": len(added),
        "existing_without_match": len(unmatched),
        "new_samples": added[:25],
        "existing_without_match_samples": unmatched[:25],
        "boundary_conflicts": len(conflicts),
        "boundary_conflict_samples": sorted(conflicts)[:25],
        "coverage": asdict(observation.coverage),
        "can_apply": observation.coverage.can_reconcile and not conflicts,
    }
    for key in ("gaps", "exclusions"):
        report["coverage"][key] = sorted(report["coverage"][key], key=lambda entry: entry["relative_path"])
    return PolicyReview(state_revision, revision, config, report)


def _signature(review: PolicyReview, principal: str, timestamp: int) -> str:
    return hmac.digest(get_settings().secret_key.encode(), _json([
        "automatic-discovery-policy-v1", principal, timestamp, review.state_revision,
        review.inventory_revision, review.config, review.report["coverage"],
    ]), "sha256").hex()


def issue_confirmation(review: PolicyReview, principal: str) -> str | None:
    if not review.report["can_apply"]:
        return None
    timestamp = int(time.time())
    return f"{timestamp}.{_signature(review, principal, timestamp)}"


def apply_policy(
    db: Session, library: Library, user_id: str, principal: str,
    review: PolicyReview, confirmation: str,
) -> None:
    stamp, _, signature = confirmation.partition(".")
    if not stamp.isascii() or not stamp.isdecimal() or len(stamp) > 12 or len(signature) != 64 or any(
        character not in "0123456789abcdef" for character in signature
    ):
        raise DiscoveryPolicyError("The confirmation is invalid. Preview the policy again.")
    timestamp = int(stamp)
    if not review.report["can_apply"] or not 0 <= time.time() - timestamp <= _CONFIRMATION_TTL or not hmac.compare_digest(
        signature.encode("utf-8"), _signature(review, principal, timestamp).encode(),
    ):
        raise DiscoveryPolicyError("The preview expired or changed. Review the current inventory before applying.")
    library_id = library.id
    db.rollback()
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    current = db.get(Library, library_id)
    if current is None or _library_state(db, current, user_id)[1] != review.state_revision:
        raise DiscoveryPolicyError("The connection changed. Preview the policy again.")
    current.library_type = "automatic"
    current.discovery_config_json = _json(review.config).decode()
