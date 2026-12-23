"""Depot MCP server exposing authenticated catalog tools for AI agents and MCP clients."""

from __future__ import annotations

import json
import os
import sys
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.path_guard import resolve_display_path
from app.core.security import resolve_api_token
from app.database import get_session_factory
from app.models.asset import Asset
from app.models.library import Library
from app.models.taxonomy import Category, Collection, CollectionAsset
from app.models.user import ApiToken, User
from app.services.catalog_access import Operation, asset_access, intact_container_allowed, token_operations, visible_asset
from app.services.search import search_assets

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "search_assets",
        "description": "Search the internal Depot Unreal Engine asset catalog with keyword and facet filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "category": {"type": "string"},
                "ue_version": {"type": "string"},
                "package_format": {"type": "string"},
                "limit": {"type": "integer", "default": 12},
            },
        },
    },
    {
        "name": "get_asset_details",
        "description": "Get full metadata, versions, links, tags, and specs for a Depot asset ID.",
        "inputSchema": {
            "type": "object",
            "required": ["asset_id"],
            "properties": {"asset_id": {"type": "string"}},
        },
    },
    {
        "name": "list_categories",
        "description": "List all asset categories and counts.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_collections",
        "description": "List accessible team, project, and personal collections.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_asset_preview",
        "description": "Return authorized preview image/video URLs for an asset.",
        "inputSchema": {
            "type": "object",
            "required": ["asset_id"],
            "properties": {"asset_id": {"type": "string"}},
        },
    },
    {
        "name": "get_asset_download_url",
        "description": "Return authorized ID-based download URLs for an asset and its versions.",
        "inputSchema": {
            "type": "object",
            "required": ["asset_id"],
            "properties": {
                "asset_id": {"type": "string"},
                "version_id": {"type": "string"},
            },
        },
    },
    {
        "name": "get_asset_source_path",
        "description": "Return the read-only network/UNC source path for an asset (never exposes arbitrary paths).",
        "inputSchema": {
            "type": "object",
            "required": ["asset_id"],
            "properties": {"asset_id": {"type": "string"}},
        },
    },
]


class McpAuthError(PermissionError):
    """Raised when an MCP tool call lacks a valid Depot API token."""


def _authenticate(db: Session, api_token: str | None) -> tuple[User, ApiToken]:
    if not api_token:
        raise McpAuthError("Missing DEPOT_API_TOKEN; MCP access requires a valid Depot API token.")
    resolved = resolve_api_token(db, api_token)
    if resolved is None:
        raise McpAuthError("Invalid, expired, or revoked Depot API token.")
    return resolved


def invoke_tool(
    db: Session,
    tool_name: str,
    arguments: dict[str, Any] | None,
    *,
    api_token: str | None,
    base_url: str = "http://127.0.0.1:8000",
) -> dict[str, Any]:
    """Execute an MCP tool enforcing the same token authentication and read-only boundaries as the API."""
    user, token = _authenticate(db, api_token)
    args = arguments or {}
    operation = {
        "search_assets": Operation.SEARCH,
        "get_asset_details": Operation.SEARCH,
        "list_categories": Operation.SEARCH,
        "list_collections": Operation.SEARCH,
        "get_asset_preview": Operation.PREVIEW,
        "get_asset_download_url": Operation.DOWNLOAD,
        "get_asset_source_path": Operation.DOWNLOAD,
    }.get(tool_name)
    if operation is None:
        raise ValueError(f"Unknown MCP tool: {tool_name}")
    if operation not in token_operations(token.scopes_json):
        raise McpAuthError("API token scope does not allow this operation.")

    if tool_name == "search_assets":
        res = search_assets(
            db,
            q=args.get("query"),
            category_slug=args.get("category"),
            ue_version=args.get("ue_version"),
            package_format=args.get("package_format"),
            page=1,
            page_size=min(50, max(1, int(args.get("limit", 12)))),
            include_facets=False,
            viewer_id=user.id,
        )
        return {
            "total": res["total"],
            "assets": [
                {
                    "id": a.id,
                    "title": a.title,
                    "category": a.category.slug if a.category else None,
                    "package_format": a.package_format,
                    "ue_versions": json.loads(a.ue_versions_json or "[]"),
                    "total_size_bytes": a.total_size_bytes,
                    "availability_status": a.availability_status,
                }
                for a in res["items"]
            ],
        }

    if tool_name == "get_asset_details":
        asset = visible_asset(db, str(args.get("asset_id", "")), user.id)
        if asset is None:
            raise ValueError("Asset not found")
        return {
            "id": asset.id,
            "title": asset.title,
            "description": asset.description,
            "publisher": asset.publisher,
            "category": asset.category.name if asset.category else None,
            "subcategory": asset.subcategory,
            "package_format": asset.package_format,
            "ue_versions": json.loads(asset.ue_versions_json or "[]"),
            "total_size_bytes": asset.total_size_bytes,
            "availability_status": asset.availability_status,
            "tags": [at.tag.name for at in asset.asset_tags if at.tag],
            "links": [l.url for l in asset.links],
            "versions": [
                {
                    "id": v.id,
                    "label": v.label,
                    "ue_version": v.ue_version,
                    "size_bytes": v.size_bytes,
                    "package_format": v.package_format,
                }
                for v in asset.versions
            ],
        }

    if tool_name == "list_categories":
        rows = db.execute(
            select(Category.slug, Category.name, func.count(Asset.id))
            .outerjoin(Asset, (Asset.category_id == Category.id) & asset_access(user.id))
            .group_by(Category.id)
            .order_by(Category.sort_order)
        ).all()
        return {"categories": [{"slug": s, "name": n, "asset_count": c} for s, n, c in rows]}

    if tool_name == "list_collections":
        stmt = select(Collection).order_by(Collection.scope, Collection.name)
        if user.role != "admin":
            stmt = stmt.where(or_(Collection.scope.in_(["team", "project"]), Collection.owner_id == user.id))
        cols = db.scalars(stmt).all()
        return {
            "collections": [
                {
                    "id": c.id,
                    "name": c.name,
                    "scope": c.scope,
                    "project_code": c.project_code,
                    "asset_count": db.scalar(
                        select(func.count(CollectionAsset.id))
                        .join(Asset, Asset.id == CollectionAsset.asset_id)
                        .where(CollectionAsset.collection_id == c.id, asset_access(user.id))
                    ) or 0,
                }
                for c in cols
            ]
        }

    if tool_name == "get_asset_preview":
        asset = visible_asset(db, str(args.get("asset_id", "")), user.id, operation)
        if asset is None:
            raise ValueError("Asset not found")
        return {
            "asset_id": asset.id,
            "previews": [
                {
                    "id": p.id,
                    "media_type": p.media_type,
                    "url": f"{base_url.rstrip('/')}/api/media/thumbnails/{p.id}",
                    "is_primary": p.is_primary,
                }
                for p in asset.previews
            ],
        }

    if tool_name == "get_asset_download_url":
        asset = visible_asset(db, str(args.get("asset_id", "")), user.id, operation)
        if asset is None or not intact_container_allowed(db, asset.id, operation):
            raise ValueError("Asset not found")
        version_id = args.get("version_id")
        if version_id:
            if not any(v.id == version_id for v in asset.versions):
                raise ValueError("Asset version not found")
            url = f"{base_url.rstrip('/')}/api/downloads/assets/{asset.id}?version_id={version_id}"
        else:
            url = f"{base_url.rstrip('/')}/api/downloads/assets/{asset.id}"
        return {
            "asset_id": asset.id,
            "download_url": url,
            "auth_header_required": "Authorization: Bearer <token>",
            "read_only": True,
        }

    if tool_name == "get_asset_source_path":
        if user.role != "admin" or "read" not in json.loads(token.scopes_json):
            raise McpAuthError("Source paths require trusted legacy local administrator access.")
        asset_id = str(args.get("asset_id", ""))
        asset = visible_asset(db, asset_id, user.id, Operation.DOWNLOAD)
        if asset is None or visible_asset(db, asset_id, user.id) is None or not intact_container_allowed(
            db, asset.id, Operation.DOWNLOAD,
        ):
            raise ValueError("Asset not found")
        lib = db.get(Library, asset.library_id)
        if lib is None:
            raise ValueError("Library not found")
        return {
            "asset_id": asset.id,
            "library_name": lib.name,
            "access_mode": "read_only",
            "relative_path": asset.relative_path,
            "network_path": resolve_display_path(lib, asset.relative_path, prefer_unc=True),
        }

    raise ValueError(f"Unknown MCP tool: {tool_name}")


def run_stdio_server() -> None:
    """Minimal JSON-RPC 2.0 MCP stdio server (configured with DEPOT_API_TOKEN & DEPOT_BASE_URL)."""
    token = os.environ.get("DEPOT_API_TOKEN")
    base_url = os.environ.get("DEPOT_BASE_URL", "http://127.0.0.1:8000")
    factory = get_session_factory()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req_id = None
        try:
            msg = json.loads(line)
            req_id = msg.get("id")
            method = msg.get("method")
            params = msg.get("params") or {}

            if method == "initialize":
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "depot-mcp", "version": "0.1.0"},
                    },
                }
            elif method == "tools/list":
                resp = {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFINITIONS}}
            elif method == "tools/call":
                with factory() as db:
                    out = invoke_tool(
                        db,
                        params.get("name", ""),
                        params.get("arguments"),
                        api_token=token,
                        base_url=base_url,
                    )
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(out, indent=2)}]},
                }
            else:
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
        except McpAuthError as exc:
            resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32001, "message": str(exc)}}
        except Exception as exc:
            resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": str(exc)}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    run_stdio_server()
