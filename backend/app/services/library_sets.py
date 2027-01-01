"""Library set membership narrows the caller's existing physical-library access."""
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.models.library_sets import LibrarySet, LibrarySetMember
from app.models.user import User
from app.services.catalog_access import library_access


class SetUnavailable(LookupError):
    pass


def visible_set(user: User):
    return or_(LibrarySet.owner_id == user.id,
               and_(LibrarySet.shared_with_team.is_(True), user.auth_provider != "guest"))


def member_scope(db: Session, set_id: str | None, actor: str | None, library_id: str | None = None):
    if set_id is None:
        return None
    user = db.get(User, actor) if actor else None
    if user is None or not db.scalar(select(LibrarySet.id).where(LibrarySet.id == set_id, visible_set(user))):
        raise SetUnavailable("Library set unavailable")
    members = select(LibrarySetMember.library_id).where(
        LibrarySetMember.set_id == set_id, library_access(LibrarySetMember.library_id, actor),
    ).order_by(LibrarySetMember.position)
    if library_id:
        members = members.where(LibrarySetMember.library_id == library_id)
    return tuple(db.scalars(members))
