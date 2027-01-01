"""Search-authorized discovery of the installation's format capabilities."""

from fastapi import APIRouter, Depends, Request

from app.api.deps import require_search, token_allows
from app.config import get_settings
from app.models import User
from app.services.catalog_access import Operation
from app.services.format_registry import format_capabilities


router = APIRouter(prefix="/api/capabilities", tags=["capabilities"])


@router.get("/formats")
def list_formats(request: Request, _user: User = Depends(require_search)):
    return {"formats": format_capabilities(get_settings(), can_download=token_allows(request, Operation.DOWNLOAD))}
