"""Authentication, session, API token, and admin user management endpoints."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import (
    get_client_ip,
    get_current_user,
    get_no_login_role,
    get_optional_user,
    is_auth_required,
    is_self_registration_allowed,
    require_admin,
    require_non_guest,
    serialize_user,
)
from app.config import get_settings
from app.core.security import (
    SESSION_COOKIE_NAME,
    create_api_token,
    create_user_session,
    hash_password,
    log_audit,
    revoke_session_token,
    verify_password,
)
from app.database import get_db
from app.models.job import AppSetting, BackgroundJob
from app.models.library import Library
from app.models.user import ApiToken, User
from app.services.catalog_access import Operation
from app.services.jobs import enqueue_job

router = APIRouter(prefix="/api", tags=["auth"])


class LoginRequest(BaseModel):
    username: str
    password: str


class RegisterRequest(BaseModel):
    username: str = Field(min_length=2, max_length=60)
    email: str = Field(min_length=3, max_length=200)
    display_name: str = Field(min_length=1, max_length=160)
    password: str = Field(min_length=8)


class AccessSettingsRequest(BaseModel):
    auth_required: bool | None = None
    allow_self_registration: bool | None = None
    no_login_role: str | None = Field(default=None, pattern="^(user|admin)$")


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8)


class CreateTokenRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    scopes: list[str] = Field(default_factory=lambda: ["read", "download"], min_length=1, max_length=6)
    expires_days: int | None = Field(default=90, ge=1, le=3650)


class CreateUserRequest(BaseModel):
    username: str = Field(min_length=2, max_length=60)
    email: str
    display_name: str
    password: str = Field(min_length=8)
    role: str = Field(default="user", pattern="^(admin|user)$")


class UpdateUserRequest(BaseModel):
    display_name: str | None = None
    email: str | None = None
    role: str | None = Field(default=None, pattern="^(admin|user)$")
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8)


class SetupCompleteRequest(BaseModel):
    auth_required: bool | None = None
    no_login_role: str | None = Field(default=None, pattern="^(user|admin)$")
    enrich_enabled: bool | None = None
    current_password: str | None = None
    new_password: str | None = Field(default=None, min_length=8)
    scan_library_ids: list[str] = Field(default_factory=list)


def _upsert_setting(db: Session, key: str, value: object, description: str = "") -> None:
    row = db.get(AppSetting, key)
    if row:
        row.value_json = json.dumps(value)
    else:
        db.add(AppSetting(key=key, value_json=json.dumps(value), description=description))


def is_setup_needed(db: Session) -> bool:
    """Return True only for fresh installs with no libraries and no setup_completed marker."""
    marker = db.get(AppSetting, "setup_completed")
    if marker and marker.value_json:
        try:
            if json.loads(marker.value_json) is True:
                return False
        except (TypeError, ValueError):
            pass
    lib_count = db.scalar(select(func.count(Library.id))) or 0
    return lib_count == 0


@router.get("/auth/config")
def get_auth_config(db: Session = Depends(get_db)):
    return {
        "auth_required": is_auth_required(db),
        "allow_self_registration": is_self_registration_allowed(db),
        "no_login_role": get_no_login_role(db),
        "needs_setup": is_setup_needed(db),
    }


@router.get("/setup/status")
def get_setup_status(db: Session = Depends(get_db)):
    lib_count = db.scalar(select(func.count(Library.id))) or 0
    return {
        "needs_setup": is_setup_needed(db),
        "has_libraries": lib_count > 0,
        "auth_required": is_auth_required(db),
        "no_login_role": get_no_login_role(db),
    }


@router.post("/setup/complete")
def complete_setup(
    body: SetupCompleteRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if body.new_password:
        if not body.current_password or not verify_password(body.current_password, admin.password_hash):
            raise HTTPException(status_code=400, detail="Current password is incorrect")
        admin.password_hash = hash_password(body.new_password)
        admin.must_change_password = False

    if body.auth_required is not None:
        _upsert_setting(db, "auth_required", bool(body.auth_required), "Require login to access Depot")
    if body.no_login_role is not None:
        _upsert_setting(db, "no_login_role", body.no_login_role, "Visitor access level in No-Login Mode: 'user' or 'admin'")
    if body.enrich_enabled is not None:
        _upsert_setting(db, "enrich_enabled", bool(body.enrich_enabled), "Auto-fetch public store metadata for Unreal packs")

    _upsert_setting(db, "setup_completed", True, "First-time setup wizard completed")
    db.commit()

    queued_scans: list[str] = []
    for lib_id in dict.fromkeys(body.scan_library_ids):
        lib = db.get(Library, lib_id)
        if lib is None:
            continue
        existing = db.scalar(
            select(BackgroundJob)
            .where(
                BackgroundJob.library_id == lib.id,
                BackgroundJob.job_type == "scan_library",
                BackgroundJob.status.in_(["queued", "running"]),
            )
            .limit(1)
        )
        if existing is None:
            job = enqueue_job(
                db,
                "scan_library",
                library_id=lib.id,
                payload={"force": False, "compute_dir_sizes": False},
                created_by=admin.id,
            )
            queued_scans.append(job.id)

    log_audit(
        db,
        "setup_completed",
        "settings",
        "setup",
        user=admin,
        details={"queued_scans": len(queued_scans), "auth_required": body.auth_required},
        ip_address=get_client_ip(request),
    )
    return {"status": "completed", "needs_setup": False, "queued_scans": queued_scans}


@router.patch("/auth/access-settings")
def update_access_settings(
    body: AccessSettingsRequest,
    request: Request,
    response: Response,
    admin: User = Depends(require_admin),
    opt_user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    if body.auth_required is not None:
        row = db.get(AppSetting, "auth_required")
        if row:
            row.value_json = json.dumps(bool(body.auth_required))
        else:
            db.add(AppSetting(key="auth_required", value_json=json.dumps(bool(body.auth_required)), description="Require login to access Depot"))
    if body.allow_self_registration is not None:
        row = db.get(AppSetting, "allow_self_registration")
        if row:
            row.value_json = json.dumps(bool(body.allow_self_registration))
        else:
            db.add(AppSetting(key="allow_self_registration", value_json=json.dumps(bool(body.allow_self_registration)), description="Allow self-registration"))
    if body.no_login_role is not None:
        row = db.get(AppSetting, "no_login_role")
        if row:
            row.value_json = json.dumps(body.no_login_role)
        else:
            db.add(
                AppSetting(
                    key="no_login_role",
                    value_json=json.dumps(body.no_login_role),
                    description="Visitor access level in No-Login Mode: 'user' or 'admin'",
                )
            )
    db.commit()
    new_cfg = {
        "auth_required": is_auth_required(db),
        "allow_self_registration": is_self_registration_allowed(db),
        "no_login_role": get_no_login_role(db),
    }

    # Keep the current admin unlocked when switching Open Admin -> Read-Only Visitors
    if not new_cfg["auth_required"] and new_cfg["no_login_role"] == "user" and opt_user is None:
        settings = get_settings()
        raw_token, _sess = create_user_session(
            db,
            admin,
            ip_address=get_client_ip(request),
            user_agent=request.headers.get("User-Agent"),
        )
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=raw_token,
            httponly=True,
            samesite="lax",
            secure=settings.cookie_secure,
            max_age=settings.session_hours * 3600,
            path="/",
        )

    log_audit(db, "auth_settings_update", "settings", "auth", user=admin, details=new_cfg, ip_address=get_client_ip(request))
    return new_cfg


@router.post("/auth/register", status_code=201)
def register(body: RegisterRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    if not is_self_registration_allowed(db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="New user self-registration is currently disabled by an administrator.",
        )
    uname = body.username.strip()
    email = body.email.strip()
    if db.scalar(select(User).where(User.username == uname)):
        raise HTTPException(status_code=409, detail="Username is already taken")
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="Email is already registered")

    settings = get_settings()
    new_user = User(
        username=uname,
        email=email,
        display_name=body.display_name.strip() or uname,
        password_hash=hash_password(body.password),
        role="user",  # Self-registration never grants admin
        is_active=True,
        auth_provider="local",
        must_change_password=False,
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    raw_token, sess = create_user_session(
        db,
        new_user,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=settings.session_hours * 3600,
        path="/",
    )
    log_audit(db, "user_self_register", "user", new_user.id, user=new_user, ip_address=get_client_ip(request))
    return {"user": serialize_user(new_user), "expires_at": sess.expires_at.isoformat()}


@router.post("/auth/login")
def login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    settings = get_settings()
    user = db.scalar(select(User).where(User.username == body.username.strip()))
    if user is None or user.auth_provider == "guest" or not user.is_active or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")

    raw_token, sess = create_user_session(
        db,
        user,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=settings.session_hours * 3600,
        path="/",
    )
    log_audit(db, "login", "user", user.id, user=user, ip_address=get_client_ip(request))
    return {"user": serialize_user(user), "expires_at": sess.expires_at.isoformat()}


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    raw = request.cookies.get(SESSION_COOKIE_NAME)
    if raw:
        revoke_session_token(db, raw)
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return {"status": "signed_out"}


@router.get("/auth/me")
def me(
    user: User = Depends(get_current_user),
    opt_user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    return {
        "user": serialize_user(user),
        "auth_required": is_auth_required(db),
        "allow_self_registration": is_self_registration_allowed(db),
        "no_login_role": get_no_login_role(db),
        "is_authenticated_session": opt_user is not None,
        "needs_setup": is_setup_needed(db),
    }


@router.post("/auth/change-password")
def change_password(
    body: ChangePasswordRequest,
    request: Request,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    db.commit()
    log_audit(db, "password_change", "user", user.id, user=user, ip_address=get_client_ip(request))
    return {"status": "updated"}


@router.get("/auth/tokens")
def list_tokens(user: User = Depends(require_non_guest), db: Session = Depends(get_db)):
    tokens = db.scalars(
        select(ApiToken).where(ApiToken.user_id == user.id).order_by(ApiToken.created_at.desc())
    ).all()
    return {
        "items": [
            {
                "id": t.id,
                "name": t.name,
                "token_prefix": t.token_prefix,
                "scopes": json.loads(t.scopes_json or "[]"),
                "is_active": t.is_active,
                "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None,
                "expires_at": t.expires_at.isoformat() if t.expires_at else None,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in tokens
        ]
    }


@router.post("/auth/tokens")
def generate_token(
    body: CreateTokenRequest,
    request: Request,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    if not set(body.scopes) <= {"read", *Operation}:
        raise HTTPException(status_code=422, detail="Unknown API token scope")
    if Operation.ADMIN in body.scopes and user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator role required for this scope")
    raw, token_obj = create_api_token(
        db,
        user,
        name=body.name,
        scopes=body.scopes,
        expires_days=body.expires_days,
    )
    log_audit(
        db,
        "token_create",
        "api_token",
        token_obj.id,
        user=user,
        details={"name": body.name},
        ip_address=get_client_ip(request),
    )
    return {
        "id": token_obj.id,
        "name": token_obj.name,
        "token": raw,  # Shown once on creation
        "token_prefix": token_obj.token_prefix,
        "scopes": body.scopes,
        "expires_at": token_obj.expires_at.isoformat() if token_obj.expires_at else None,
    }


@router.delete("/auth/tokens/{token_id}")
def revoke_token(
    token_id: str,
    user: User = Depends(require_non_guest),
    db: Session = Depends(get_db),
):
    token_obj = db.get(ApiToken, token_id)
    if token_obj is None or (token_obj.user_id != user.id and user.role != "admin"):
        raise HTTPException(status_code=404, detail="API token not found")
    db.delete(token_obj)
    db.commit()
    return {"status": "revoked"}


# ---- Admin User Management ----

@router.get("/users")
def list_users(_admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.scalars(
        select(User).where(User.auth_provider != "guest").order_by(User.created_at.asc())
    ).all()
    return {"items": [serialize_user(u) for u in users]}


@router.post("/users", status_code=201)
def create_user(
    body: CreateUserRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if db.scalar(select(User).where(User.username == body.username.strip())):
        raise HTTPException(status_code=409, detail="Username already exists")
    if db.scalar(select(User).where(User.email == body.email.strip())):
        raise HTTPException(status_code=409, detail="Email already exists")
    new_user = User(
        username=body.username.strip(),
        email=body.email.strip(),
        display_name=body.display_name.strip(),
        password_hash=hash_password(body.password),
        role=body.role,
        is_active=True,
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    log_audit(
        db,
        "user_create",
        "user",
        new_user.id,
        user=admin,
        details={"username": new_user.username, "role": new_user.role},
        ip_address=get_client_ip(request),
    )
    return serialize_user(new_user)


@router.patch("/users/{user_id}")
def update_user(
    user_id: str,
    body: UpdateUserRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    demoting_or_disabling = (body.role == "user") or (body.is_active is False)
    if target.id == admin.id and demoting_or_disabling:
        raise HTTPException(
            status_code=400,
            detail="You cannot demote or disable your own administrator account.",
        )
    if target.role == "admin" and target.is_active and demoting_or_disabling:
        active_admin_count = db.scalar(
            select(func.count(User.id)).where(User.role == "admin", User.is_active == True)  # noqa: E712
        ) or 0
        if active_admin_count <= 1:
            raise HTTPException(
                status_code=400,
                detail="Cannot remove or disable the last active administrator.",
            )
    if body.display_name is not None:
        target.display_name = body.display_name.strip()
    if body.email is not None:
        target.email = body.email.strip()
    if body.role is not None:
        target.role = body.role
    if body.is_active is not None:
        target.is_active = body.is_active
    if body.password is not None:
        target.password_hash = hash_password(body.password)
        target.must_change_password = False
    db.commit()
    db.refresh(target)
    log_audit(db, "user_update", "user", target.id, user=admin, ip_address=get_client_ip(request))
    return serialize_user(target)
