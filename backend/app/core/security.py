"""Password hashing, session & API token management, and audit logging."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.token_activity import record_token_activity
from app.models.user import ApiToken, AuditLog, User, UserSession

PBKDF2_ITERATIONS = 600_000
SESSION_COOKIE_NAME = "depot_session"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, iter_str, salt_hex, dk_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(dk_hex)
        candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(candidate, expected)
    except (ValueError, TypeError):
        return False


def hash_token(raw_token: str) -> str:
    settings = get_settings()
    return hashlib.sha256(f"{settings.secret_key}:{raw_token}".encode("utf-8")).hexdigest()


def create_user_session(
    db: Session,
    user: User,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> tuple[str, UserSession]:
    settings = get_settings()
    raw_token = secrets.token_urlsafe(32)
    expires = _utcnow() + timedelta(hours=settings.session_hours)
    session = UserSession(
        token_hash=hash_token(raw_token),
        user_id=user.id,
        expires_at=expires,
        ip_address=ip_address,
        user_agent=(user_agent or "")[:500] or None,
    )
    user.last_login_at = _utcnow()
    db.add(session)
    db.commit()
    db.refresh(session)
    return raw_token, session


def resolve_session_token(db: Session, raw_token: str) -> User | None:
    if not raw_token:
        return None
    th = hash_token(raw_token)
    sess = db.scalar(select(UserSession).where(UserSession.token_hash == th))
    if sess is None:
        return None
    expires_at = sess.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at < _utcnow():
        db.delete(sess)
        db.commit()
        return None
    user = db.get(User, sess.user_id)
    if user is None or not user.is_active:
        return None
    return user


def revoke_session_token(db: Session, raw_token: str) -> None:
    if not raw_token:
        return
    th = hash_token(raw_token)
    sess = db.scalar(select(UserSession).where(UserSession.token_hash == th))
    if sess is not None:
        db.delete(sess)
        db.commit()


def create_api_token(
    db: Session,
    user: User,
    name: str,
    scopes: list[str] | None = None,
    expires_days: int | None = None,
) -> tuple[str, ApiToken]:
    raw_token = f"dpt_{secrets.token_urlsafe(32)}"
    prefix = raw_token[:12]
    expires_at = _utcnow() + timedelta(days=expires_days) if expires_days else None
    token_obj = ApiToken(
        name=name.strip(),
        token_prefix=prefix,
        token_hash=hash_token(raw_token),
        user_id=user.id,
        scopes_json=json.dumps(scopes or ["read", "download"]),
        is_active=True,
        expires_at=expires_at,
    )
    db.add(token_obj)
    db.commit()
    db.refresh(token_obj)
    return raw_token, token_obj


def resolve_api_token(db: Session, raw_token: str) -> tuple[User, ApiToken] | None:
    if not raw_token:
        return None
    th = hash_token(raw_token)
    match = db.execute(
        select(ApiToken, User)
        .join(User, User.id == ApiToken.user_id)
        .where(ApiToken.token_hash == th, ApiToken.is_active.is_(True), User.is_active.is_(True))
        .execution_options(populate_existing=True)
    ).one_or_none()
    if match is None:
        return None
    token_obj, user = match
    now = _utcnow()
    if token_obj.expires_at is not None:
        exp = token_obj.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < now:
            return None
    bind = db.get_bind()
    record_token_activity(bind if isinstance(bind, Engine) else bind.engine, token_obj, now)
    return user, token_obj


def log_audit(
    db: Session,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    user: User | None = None,
    details: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> None:
    entry = AuditLog(
        user_id=user.id if user else None,
        username=user.username if user else None,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        details_json=json.dumps(details or {}, default=str),
        ip_address=ip_address,
    )
    db.add(entry)
    db.commit()
