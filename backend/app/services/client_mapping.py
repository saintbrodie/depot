"""Resolve approved Windows client mappings without exposing server storage paths."""

import re
from pathlib import PureWindowsPath

from app.config import get_settings
from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.models.asset import Asset
from app.models.user import User


_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")


def mapped_client_path(asset: Asset, user: User, platform: str, *, token: bool) -> str | None:
    allowed = {value.strip() for value in get_settings().client_mapping_user_ids.split(",") if value.strip()}
    if token or platform != "windows" or user.auth_provider == "guest" or user.id not in allowed:
        return None
    if asset.availability_status != "available" or asset.library is None:
        return None
    unc = (asset.library.unc_path or "").replace("/", "\\")
    if not unc.startswith("\\\\"):
        return None
    parts = unc[2:].rstrip("\\").split("\\")
    if len(parts) < 2 or not _HOST.fullmatch(parts[0]) or any(
        part in {"", ".", ".."} or any(ord(char) < 32 or char in '<>:"|?*@' for char in part)
        for part in parts[1:]
    ):
        return None
    try:
        return str(PureWindowsPath(unc).joinpath(*normalize_relative_path(asset.relative_path).split("/")))
    except PathSecurityError:
        return None
