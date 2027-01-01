"""Read-only Automatic policy previews and confirmation bound to the reviewed inventory."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import asdict, dataclass, replace
from datetime import timezone
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.asset import Asset
from app.models.job import BackgroundJob
from app.models.library import Library
from app.models.user import ApiToken, User
from app.services.automatic_discovery import AutomaticOptions
from app.services.catalog_access import Operation, asset_access, library_access, permission_revision, refresh_scope_projection, token_operations
from app.services.handler_contracts import DiscoveryRequest
from app.services.handlers import observe_library
from app.services.library_scope import topology

_CONFIRMATION_TTL = 900
POLICY_REVIEW_JOB = "review_discovery_policy"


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
    ownership: tuple


def normalized_discovery_config(kind: str, config: dict[str, Any]) -> dict[str, Any]:
    from app.core.path_guard import normalize_relative_path

    if "scope_version" in config and len(json.dumps(config, ensure_ascii=False).encode()) > 256 * 1024:
        raise ValueError("Folder rules exceed the 256 KiB limit.")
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
        if any(k in config for k in ("scope_version", "selection_mode", "include_paths")):
            raise ValueError("Folder selection requires All Assets discovery.")
        return {**config, **extra} if extra else config
    options = AutomaticOptions.from_config(config)
    return {
        **config, "exclude_paths": list(options.exclude_paths), "allow_software": options.allow_software,
        "exclude_runtime_dirs": options.exclude_runtime_dirs, "exclude_dir_names": list(options.exclude_dir_names),
        "discovery_hint": options.hint, "subtree_hints": dict(options.subtree_hints),
        **extra, **(options.scope.config() if options.scope else {}),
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


def review_policy(db: Session, library: Library, user_id: str, config: dict[str, Any], *,
                  ownership: tuple = (), request: DiscoveryRequest | None = None) -> PolicyReview:
    rows, state_revision = _library_state(db, library, user_id)
    hypothetical = Library(id=library.id, library_type="automatic", root_path=library.root_path)
    inspection = replace(request or DiscoveryRequest(), collect_inventory_totals=config.get("scope_version") == 2)
    observation = observe_library(hypothetical, inspection, options={**config, "compute_dir_sizes": False})
    observed = {item.relative_path: item for item in observation.assets}
    retained = {row.relative_path for row in rows}
    added = sorted(observed.keys() - retained)
    unmatched = sorted(retained - observed.keys())
    options = AutomaticOptions.from_config(config)
    hidden = {p for p in retained if options.scope and (
        options.scope.decision(p) != "eligible" or options.scope.contains_exclusion(p)
    )}
    unmatched = sorted(set(unmatched) - hidden)
    uncertain = [p for p in unmatched if not observation.coverage.covers(p)]
    if options.scope:
        unmatched = sorted(set(unmatched) - set(uncertain))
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
    revision = hashlib.sha256(_json([observation.file_metadata_revision, sorted(
        (path, item.kind, item.package_format, item.content_fingerprint) for path, item in observed.items()
    )])).hexdigest()
    old_options = AutomaticOptions.from_config(json.loads(library.discovery_config_json or "{}")) if library.library_type == "automatic" else None
    restored = {p for p in retained & observed.keys() if old_options and (
        old_options.excludes(p) or old_options.has_excluded_descendant(p)
    )}
    report = {
        "library_id": library.id,
        "current_mode": library.library_type,
        "target_mode": "automatic",
        "observed_count": len(observed),
        "matched_count": len(retained & observed.keys()),
        "new_count": len(added),
        "existing_without_match": len(unmatched),
        "hidden_count": len(hidden), "hidden_samples": sorted(hidden)[:25],
        "restored_count": len(restored), "retained_count": len(retained & observed.keys()) - len(restored),
        "uncertain_count": len(uncertain),
        "raw_files": observation.raw_files, "observed_bytes": observation.raw_bytes,
        "packs": sum(g.group_kind == "product_pack" for g in observation.groups),
        "observed_versions": sum(len(a.versions) for a in observed.values()),
        "unknown_formats": sum(a.kind == "unknown" for a in observed.values()),
        "new_samples": added[:25],
        "existing_without_match_samples": unmatched[:25],
        "boundary_conflicts": len(conflicts),
        "boundary_conflict_samples": sorted(conflicts)[:25],
        "coverage": asdict(observation.coverage),
        "can_apply": observation.coverage.can_reconcile and not conflicts,
    }
    for key in ("gaps", "exclusions"):
        report["coverage"][key] = sorted(report["coverage"][key], key=lambda entry: entry["relative_path"])
    return PolicyReview(state_revision, revision, config, report, ownership)


def review_job_revision(db: Session, library_id: str, actor: str, ownership: tuple) -> str:
    rights = permission_revision(db, actor, library_id, frozenset({Operation.SEARCH, Operation.ADMIN}))
    return hashlib.sha256(_json([ownership, rights])).hexdigest()


def run_policy_review(db: Session, job: BackgroundJob, payload: dict, cancelled, progress) -> dict:
    actor, library_id = job.created_by, job.library_id
    token_id = payload["token_id"]

    def authorize():
        user = db.get(User, actor)
        if not user or not user.is_active or user.role != "admin":
            raise DiscoveryPolicyError("Review no longer available.")
        if token_id:
            token = db.get(ApiToken, token_id)
            if (not token or token.user_id != actor or not token.is_active
                    or not {Operation.SEARCH, Operation.ADMIN} <= token_operations(token.scopes_json)
                    or (token.expires_at and token.expires_at.replace(tzinfo=timezone.utc).timestamp() <= time.time())):
                raise DiscoveryPolicyError("Review no longer available.")
        state = topology(db, actor)
        if review_job_revision(db, library_id, actor, state) != payload["revision"]:
            raise DiscoveryPolicyError("Connections or permissions changed. Review the policy again.")
        return state

    state = authorize()
    library = db.get(Library, library_id)
    def report_status(stats):
        progress(stats["entries_scanned"], 0, f"Reviewed {stats['dirs_scanned']} folders")

    review = review_policy(db, library, actor, payload["config"], ownership=state,
                           request=DiscoveryRequest(cancelled=cancelled, on_progress=report_status))
    db.rollback()
    if cancelled():
        return {"status": "cancelled"}
    authorize()
    return {**review.report, "obsolete_managed_exclusions": payload["obsolete"],
            "confirmation": issue_confirmation(review, f"{actor}:{token_id or 'session'}")}


def _signature(review: PolicyReview, principal: str, timestamp: int) -> str:
    return hmac.digest(get_settings().secret_key.encode(), _json([
        "automatic-discovery-policy-v1", principal, timestamp, review.state_revision,
        review.inventory_revision, review.config, review.report["coverage"], review.ownership,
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
    if review.ownership and topology(db, user_id) != review.ownership:
        raise DiscoveryPolicyError("Connections changed. Preview the policy again.")
    current = db.get(Library, library_id)
    if current is None or _library_state(db, current, user_id)[1] != review.state_revision:
        raise DiscoveryPolicyError("The connection changed. Preview the policy again.")
    db.connection().exec_driver_sql(
        "INSERT INTO library_scope_history (library_id, actor_id, library_type, config_json) VALUES (?, ?, ?, ?)",
        (current.id, user_id, current.library_type, current.discovery_config_json),
    )
    current.library_type = "automatic"
    current.discovery_config_json = _json(review.config).decode()
    refresh_scope_projection(db, current)
