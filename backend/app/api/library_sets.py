"""Reviewed, atomic creation of named multi-location library views."""
import hashlib
import json
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_admin, require_operation, require_search, request_token
from app.api.libraries import LibraryCreateRequest, _connection_plan, _validate_folder_rules
from app.database import get_db
from app.models.job import BackgroundJob
from app.models.library import Library
from app.models.library_sets import LibrarySet, LibrarySetMember
from app.models.user import AuditLog, User
from app.services import library_scope
from app.services.catalog_access import Operation, library_access
from app.services.library_sets import visible_set

router = APIRouter(prefix="/api/library-sets", tags=["library sets"])


class NewLocation(LibraryCreateRequest):
    auto_scan: bool = True


class SetMember(BaseModel):
    library_id: str | None = None
    location: NewLocation | None = None

    @model_validator(mode="after")
    def one_location(self):
        if bool(self.library_id) == bool(self.location):
            raise ValueError("Choose an existing connection or specify a new location.")
        return self


class SetRequest(BaseModel):
    request_id: UUID
    name: str = Field(min_length=1, max_length=160)
    shared_with_team: bool = False
    members: list[SetMember] = Field(min_length=1, max_length=64)
    confirmation: str | None = Field(default=None, max_length=80)


def _lookup(db, set_id, user):
    group = db.scalar(select(LibrarySet).where(LibrarySet.id == set_id, visible_set(user)))
    if group is None:
        raise HTTPException(404, "Library set unavailable")
    return group


def _latest_scan(library_id):
    return select(BackgroundJob.id).where(
        BackgroundJob.library_id == library_id, BackgroundJob.job_type == "scan_library",
    ).order_by(BackgroundJob.created_at.desc(), BackgroundJob.id.desc()).limit(1)


def _summary(db, group, user):
    owner = user.id == group.owner_id
    rows = db.execute(select(Library, LibrarySetMember, BackgroundJob).join(
        LibrarySetMember, LibrarySetMember.library_id == Library.id
    ).outerjoin(BackgroundJob, BackgroundJob.id == _latest_scan(Library.id).correlate(Library).scalar_subquery()).where(
        LibrarySetMember.set_id == group.id, library_access(Library.id, user.id),
    ).order_by(LibrarySetMember.position))
    members = []
    for lib, member, job in rows:
        item = {"library_id": lib.id, "name": lib.name, "health_status": lib.health_status}
        if owner:
            outcome = json.loads(job.result_json or "{}").get("status") if job else None
            item.update(scan_job_id=job.id if job else None, scan_status=job.status if job else None,
                        progress_current=job.progress_current if job else None,
                        progress_total=job.progress_total if job else None,
                        can_retry=bool(job and (job.status in {"failed", "cancelled"} or
                                       job.status == "completed" and outcome in {"offline", "partial", "failed"})))
        members.append(item)
    return {"id": group.id, "name": group.name, "members": members, "is_owner": owner,
            **({"revision": group.revision, "shared_with_team": group.shared_with_team} if owner else {})}


def _prepare(body, request, admin, db):
    require_operation(request, Operation.SEARCH)
    if not body.name.strip():
        raise HTTPException(422, "Name the library set.")
    state = library_scope.topology(db, admin.id)
    reports, additions, identities, conflicts = [], {}, [], []
    reused = set()
    peers = []
    for i, member in enumerate(body.members):
        if member.library_id:
            lib = db.scalar(select(Library).where(Library.id == member.library_id, library_access(Library.id, admin.id)))
            if not lib:
                raise HTTPException(404, "Connection unavailable")
            if lib.id in reused:
                conflicts.append("Choose each connection once.")
            reused.add(lib.id)
            reports.append({"library_id": lib.id, "name": lib.name, "reused": True})
            continue
        location = member.location
        inspected, report, binding = _connection_plan(location, request, admin, db)
        if inspected != state:
            raise HTTPException(409, "Connections changed. Review the set again.")
        physical = str(uuid5(NAMESPACE_URL, f"depot-set:{admin.id}:{body.request_id}:{i}"))
        config = report["effective_discovery_config"]
        row = library_scope.Reservation(physical, location.name.strip(), location.root_path.strip(), location.unc_path,
                                        location.library_type.strip(), json.dumps(config), location.enabled, True)
        root = library_scope.identify(row.root, row.unc)
        peers.append((row, root))
        reports.append({"library_id": physical, "name": row.name, "reused": False, **report})
        additions[physical] = location
        identities.append(binding["identities"])
        conflicts.extend(c["message"] for c in report["conflicts"])

    # First establish parent exclusions for every proposed child. A second pass
    # checks each child against the effective parent policy, regardless of order.
    effective_peers = []
    by_id = {r["library_id"]: r for r in reports}
    for row, root in peers:
        report = by_id[row.id]
        local = library_scope.resolve_scope(root, row.mode, json.loads(row.config),
                                            [peer for peer in peers if peer[0].id != row.id])
        config = local["effective_discovery_config"]
        report["effective_discovery_config"] = config
        report["managed_exclusions"].extend(local["managed_exclusions"])
        effective_peers.append((row._replace(config=json.dumps(config)), root))
    for row, root in effective_peers:
        config = json.loads(row.config)
        checked = library_scope.resolve_scope(root, row.mode, config,
                                              [peer for peer in effective_peers if peer[0].id != row.id])
        conflicts.extend(c["message"] for c in checked["conflicts"])
        if not conflicts:
            identities.append(_validate_folder_rules(row.root, config))
    token = request_token(request)
    binding = {"set": body.model_dump(mode="json", exclude={"confirmation"}), "actor": admin.id,
               "token": token.id if token else None, "topology": state, "identities": identities, "reports": reports}
    return state, reports, additions, conflicts, binding


@router.post("/plan")
def plan(body: SetRequest, request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    _, reports, _, conflicts, binding = _prepare(body, request, admin, db)
    return {"members": reports, "conflicts": conflicts,
            "confirmation": library_scope.confirmation(binding) if not conflicts else None}


@router.get("")
def list_sets(user: User = Depends(require_search), db: Session = Depends(get_db)):
    return {"items": [_summary(db, g, user) for g in db.scalars(select(LibrarySet).where(
        visible_set(user)).order_by(LibrarySet.name, LibrarySet.id))]}


@router.get("/{set_id}")
def get_set(set_id: str, user: User = Depends(require_search), db: Session = Depends(get_db)):
    return _summary(db, _lookup(db, set_id, user), user)


def _queue(db, lib_id, actor):
    job = BackgroundJob(id=str(uuid4()), job_type="scan_library", library_id=lib_id, created_by=actor,
                        status="queued", stage="Queued", payload_json='{"force": false}')
    db.add(job)
    db.flush()
    return job.id


@router.post("", status_code=201)
def create(body: SetRequest, request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    require_operation(request, Operation.SEARCH)
    candidate = body.model_dump(mode="json", exclude={"confirmation"})
    digest = hashlib.sha256(json.dumps(candidate, sort_keys=True).encode()).hexdigest()
    lookup = select(LibrarySet).where(LibrarySet.owner_id == admin.id, LibrarySet.request_id == str(body.request_id))

    def previous():
        group = db.scalar(lookup)
        if group and group.request_digest != digest:
            raise HTTPException(409, "This request ID belongs to a different set request.")
        return _summary(db, group, admin) if group else None

    if saved := previous():
        return saved
    try:
        state, reports, additions, conflicts, binding = _prepare(body, request, admin, db)
    except HTTPException:
        db.rollback()
        if saved := previous():
            return saved
        raise
    db.rollback()
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    if saved := previous():
        return saved
    if (conflicts or not body.confirmation or not library_scope.confirmed(body.confirmation, binding)
            or state != library_scope.topology(db, admin.id)):
        raise HTTPException(409, "Locations changed or require review. Review the set again.")
    group = LibrarySet(id=str(uuid4()), owner_id=admin.id, name=body.name.strip(), request_id=str(body.request_id),
                       shared_with_team=body.shared_with_team, request_digest=digest)
    db.add(group)
    db.flush()
    for position, report in enumerate(reports):
        lib_id = report["library_id"]
        job_id = None
        if location := additions.get(lib_id):
            db.add(Library(id=lib_id, name=location.name.strip(), root_path=location.root_path.strip(),
                           unc_path=(location.unc_path or "").strip() or library_scope.detect_windows_unc(location.root_path),
                           library_type=location.library_type.strip(), enabled=location.enabled,
                           access_mode="read_only", scan_schedule_cron=location.scan_schedule_cron,
                           scan_concurrency=location.scan_concurrency, health_status="online",
                           last_health_check_at=datetime.now(timezone.utc),
                           discovery_config_json=json.dumps(report["effective_discovery_config"])))
            db.flush()
            details = {"managed_exclusions": {m["relative_path"]: m["library_id"] for m in report["managed_exclusions"]}}
            db.add(AuditLog(user_id=admin.id, username=admin.username, action="library_create",
                            resource_type="library", resource_id=lib_id, details_json=json.dumps(details)))
            if location.enabled and location.auto_scan:
                job_id = _queue(db, lib_id, admin.id)
        db.add(LibrarySetMember(set_id=group.id, library_id=lib_id, position=position, scan_job_id=job_id))
    db.commit()
    return _summary(db, group, admin)


def _owned_member(db, set_id, lib_id, admin):
    db.rollback()
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    group = db.get(LibrarySet, set_id)
    member = db.get(LibrarySetMember, (set_id, lib_id))
    if (not group or group.owner_id != admin.id or not member
            or not db.scalar(select(library_access(lib_id, admin.id)))):
        raise HTTPException(404, "Member unavailable")
    return group, member


@router.delete("/{set_id}/members/{lib_id}")
def remove_member(set_id: str, lib_id: str, revision: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    group, member = _owned_member(db, set_id, lib_id, admin)
    if revision != group.revision:
        raise HTTPException(409, "Membership changed. Refresh this set.")
    db.delete(member)
    group.revision += 1
    db.commit()
    return _summary(db, group, admin)


@router.post("/{set_id}/members/{lib_id}/retry")
def retry(set_id: str, lib_id: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    group, member = _owned_member(db, set_id, lib_id, admin)
    if not db.scalar(select(library_access(lib_id, admin.id, Operation.ADMIN))):
        raise HTTPException(404, "Member unavailable")
    job = db.scalar(select(BackgroundJob).where(BackgroundJob.id == _latest_scan(lib_id).scalar_subquery()))
    if job and job.status in {"queued", "running"}:
        return {"scan_job_id": job.id}
    if (not job or not db.get(Library, lib_id).enabled or
            (job.status not in {"failed", "cancelled"} and json.loads(job.result_json or "{}").get("status")
             not in {"partial", "offline", "failed"})):
        raise HTTPException(409, "No interrupted scan to retry for this member.")
    member.scan_job_id = _queue(db, lib_id, admin.id)
    db.flush()
    db.commit()
    return {"scan_job_id": member.scan_job_id}
