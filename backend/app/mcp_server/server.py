"""Depot MCP server exposing authenticated catalog tools for AI agents and MCP clients.

Supports two transports/modes:
- Local mode (`DEPOT_MCP_MODE=local`, default): direct in-process SQLAlchemy session (preserves
  legacy local administrator `get_asset_source_path` lookup).
- Remote/LAN HTTP bridge mode (`DEPOT_MCP_MODE=http`): communicates strictly with Depot REST API
  using `DEPOT_BASE_URL` and `Authorization: Bearer <DEPOT_API_TOKEN>`, with zero database or
  filesystem share access and default denial of `get_asset_source_path`.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from typing import Any

import httpx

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
        "description": "Return the read-only network/UNC source path for an asset (local trusted admin only; denied over LAN).",
        "inputSchema": {
            "type": "object",
            "required": ["asset_id"],
            "properties": {"asset_id": {"type": "string"}},
        },
    },
    {
        "name": "search_asset_context",
        "description": "Return compact, authorized, budget-bounded candidate context for agent task planning.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "task": {"type": "string"},
                "library_id": {"type": "string"},
                "category": {"type": "string"},
                "kind": {"type": "string"},
                "application": {"type": "string"},
                "package_format": {"type": "string"},
                "folder": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "availability": {"type": "string"},
                "mode": {"type": "string", "enum": ["keyword", "semantic", "hybrid"], "default": "hybrid"},
                "limit": {"type": "integer", "default": 8},
                "max_bytes": {"type": "integer", "default": 12000},
                "cursor": {"type": "string"},
            },
        },
    },
    {
        "name": "request_archive_export",
        "description": "Queue a private export job for selected ZIP member IDs (requires export scope and known license).",
        "inputSchema": {
            "type": "object",
            "required": ["asset_id", "member_ids"],
            "properties": {
                "asset_id": {"type": "string"},
                "member_ids": {"type": "array", "items": {"type": "string"}},
                "profile": {"type": "string", "default": "zip-members"},
            },
        },
    },
    {
        "name": "get_export_status",
        "description": "Poll the status of a caller-owned archive export job by opaque job ID.",
        "inputSchema": {
            "type": "object",
            "required": ["job_id"],
            "properties": {"job_id": {"type": "string"}},
        },
    },
    {
        "name": "cancel_archive_export",
        "description": "Cancel a queued or running caller-owned archive export job.",
        "inputSchema": {
            "type": "object",
            "required": ["job_id"],
            "properties": {"job_id": {"type": "string"}},
        },
    },
]


class McpAuthError(PermissionError):
    """Raised when an MCP tool call lacks a valid Depot API token or required scope."""


def _prefix_url(base_url: str, url: str | None) -> str | None:
    if not url:
        return None
    if url.startswith(("http://", "https://")):
        return url
    return f"{base_url.rstrip('/')}{url if url.startswith('/') else '/' + url}"


def _extract_error_detail(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict) and data.get("detail"):
            return str(data["detail"])
    except Exception:
        pass
    return resp.text.strip() or f"HTTP {resp.status_code}"


def invoke_remote_tool(
    tool_name: str,
    arguments: dict[str, Any] | None,
    *,
    api_token: str | None,
    base_url: str,
    client: httpx.Client | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Execute an MCP tool strictly over authenticated Depot REST (zero DB or share access)."""
    if not api_token:
        raise McpAuthError("Missing DEPOT_API_TOKEN; MCP access requires a valid Depot API token.")
    if tool_name == "get_asset_source_path":
        raise McpAuthError("Source paths are denied for remote/LAN MCP clients by default.")

    known_tools = {t["name"] for t in TOOL_DEFINITIONS}
    if tool_name not in known_tools:
        raise ValueError(f"Unknown MCP tool: {tool_name}")

    args = arguments or {}
    root = base_url.rstrip("/")
    headers = {"Authorization": f"Bearer {api_token}"}

    def _call(http: httpx.Client, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        req_headers = {**headers, **kwargs.pop("headers", {})}
        resp = http.request(method, path, headers=req_headers, **kwargs)
        if resp.status_code in (401, 403):
            raise McpAuthError(_extract_error_detail(resp))
        if resp.status_code in (400, 404, 409, 422):
            raise ValueError(_extract_error_detail(resp))
        if resp.status_code >= 400:
            raise RuntimeError(f"Depot API error ({resp.status_code}): {_extract_error_detail(resp)}")
        return resp.json()

    owned = client is None
    http = client or httpx.Client(base_url=root, follow_redirects=False, timeout=timeout)
    try:
        if tool_name == "search_assets":
            params: dict[str, Any] = {
                "page": 1,
                "page_size": min(50, max(1, int(args.get("limit", 12)))),
            }
            if args.get("query"):
                params["q"] = args["query"]
            if args.get("category"):
                params["category"] = args["category"]
            if args.get("ue_version"):
                params["ue_version"] = args["ue_version"]
            if args.get("package_format"):
                params["package_format"] = args["package_format"]
            data = _call(http, "GET", "/api/assets", params=params)
            return {
                "total": data["total"],
                "assets": [
                    {
                        "id": a["id"],
                        "title": a["title"],
                        "category": a["category"]["slug"] if a.get("category") else None,
                        "package_format": a["package_format"],
                        "ue_versions": a.get("ue_versions") or [],
                        "total_size_bytes": a["total_size_bytes"],
                        "availability_status": a["availability_status"],
                    }
                    for a in data.get("items", [])
                ],
            }

        if tool_name == "get_asset_details":
            asset_id = str(args.get("asset_id", ""))
            d = _call(http, "GET", f"/api/assets/{asset_id}")
            return {
                "id": d["id"],
                "title": d["title"],
                "description": d.get("description", ""),
                "publisher": d.get("publisher"),
                "category": d["category"]["name"] if isinstance(d.get("category"), dict) else d.get("category"),
                "subcategory": d.get("subcategory"),
                "package_format": d["package_format"],
                "ue_versions": d.get("ue_versions") or [],
                "total_size_bytes": d.get("total_size_bytes"),
                "availability_status": d.get("availability_status"),
                "tags": [t["name"] if isinstance(t, dict) else t for t in (d.get("tags") or [])],
                "links": [l["url"] if isinstance(l, dict) else l for l in (d.get("links") or [])],
                "versions": [
                    {
                        "id": v["id"],
                        "label": v["label"],
                        "ue_version": v.get("ue_version"),
                        "size_bytes": v.get("size_bytes"),
                        "package_format": v.get("package_format"),
                    }
                    for v in (d.get("versions") or [])
                ],
            }

        if tool_name == "list_categories":
            data = _call(http, "GET", "/api/categories")
            return {
                "categories": [
                    {"slug": c["slug"], "name": c["name"], "asset_count": c.get("asset_count", 0)}
                    for c in data.get("items", [])
                ]
            }

        if tool_name == "list_collections":
            data = _call(http, "GET", "/api/collections")
            return {
                "collections": [
                    {
                        "id": c["id"],
                        "name": c["name"],
                        "scope": c["scope"],
                        "project_code": c.get("project_code"),
                        "asset_count": c.get("asset_count", 0),
                    }
                    for c in data.get("items", [])
                ]
            }

        if tool_name == "get_asset_preview":
            asset_id = str(args.get("asset_id", ""))
            data = _call(http, "GET", f"/api/assets/{asset_id}/previews")
            return {
                "asset_id": data["asset_id"],
                "previews": [
                    {
                        "id": p["id"],
                        "media_type": p["media_type"],
                        "url": _prefix_url(root, p["url"]),
                        "is_primary": p.get("is_primary", False),
                    }
                    for p in data.get("previews", [])
                ],
            }

        if tool_name == "get_asset_download_url":
            asset_id = str(args.get("asset_id", ""))
            params = {}
            if args.get("version_id"):
                params["version_id"] = str(args["version_id"])
            data = _call(http, "GET", f"/api/assets/{asset_id}/download-info", params=params)
            return {
                "asset_id": data["asset_id"],
                "download_url": _prefix_url(root, data["download_url"]),
                "auth_header_required": "Authorization: Bearer <token>",
                "read_only": True,
            }

        if tool_name == "search_asset_context":
            body = {
                k: args[k]
                for k in (
                    "query",
                    "task",
                    "library_id",
                    "category",
                    "kind",
                    "application",
                    "package_format",
                    "folder",
                    "tags",
                    "availability",
                    "mode",
                    "result_mode",
                    "limit",
                    "max_bytes",
                    "cursor",
                )
                if k in args and args[k] is not None
            }
            data = _call(http, "POST", "/api/search/context", json=body)
            for cand in data.get("candidates", []):
                actions = cand.get("actions") or {}
                for ak in ("detail_url", "preview_url", "download_url"):
                    if actions.get(ak):
                        actions[ak] = _prefix_url(root, actions[ak])
            return data

        if tool_name == "request_archive_export":
            asset_id = str(args.get("asset_id", ""))
            body = {
                "member_ids": args.get("member_ids") or [],
                "profile": args.get("profile") or "zip-members",
            }
            return _call(http, "POST", f"/api/assets/{asset_id}/exports", json=body)

        if tool_name == "get_export_status":
            job_id = str(args.get("job_id", ""))
            data = _call(http, "GET", f"/api/jobs/{job_id}")
            if data.get("download_url"):
                data["download_url"] = _prefix_url(root, data["download_url"])
            return data

        if tool_name == "cancel_archive_export":
            job_id = str(args.get("job_id", ""))
            return _call(http, "POST", f"/api/jobs/{job_id}/cancel")

        raise ValueError(f"Unknown MCP tool: {tool_name}")
    finally:
        if owned:
            http.close()


def _authenticate(db: Any, api_token: str | None):
    from app.core.security import resolve_api_token

    if not api_token:
        raise McpAuthError("Missing DEPOT_API_TOKEN; MCP access requires a valid Depot API token.")
    resolved = resolve_api_token(db, api_token)
    if resolved is None:
        raise McpAuthError("Invalid, expired, or revoked Depot API token.")
    return resolved


def invoke_tool(
    db: Any,
    tool_name: str,
    arguments: dict[str, Any] | None,
    *,
    api_token: str | None,
    base_url: str = "http://127.0.0.1:8000",
    remote: bool = False,
) -> dict[str, Any]:
    """Execute an MCP tool enforcing the same token authentication and read-only boundaries as the API."""
    from sqlalchemy import func, or_, select

    from app.core.path_guard import resolve_display_path
    from app.models.asset import Asset
    from app.models.library import Library
    from app.models.taxonomy import Category, Collection, CollectionAsset
    from app.services.agent_context import build_agent_context
    from app.services.catalog_access import (
        Operation,
        asset_access,
        intact_container_allowed,
        token_operations,
        visible_asset,
    )
    from app.services.folder_delivery import BundleError
    from app.services.search import search_assets
    from app.services.zip_exports import export_status, owned_zip_job, queue_zip_export

    user, token = _authenticate(db, api_token)
    args = arguments or {}
    ops = token_operations(token.scopes_json)
    operation = {
        "search_assets": Operation.SEARCH,
        "get_asset_details": Operation.SEARCH,
        "list_categories": Operation.SEARCH,
        "list_collections": Operation.SEARCH,
        "get_asset_preview": Operation.PREVIEW,
        "get_asset_download_url": Operation.DOWNLOAD,
        "get_asset_source_path": Operation.DOWNLOAD,
        "search_asset_context": Operation.SEARCH,
        "request_archive_export": Operation.EXPORT,
        "get_export_status": Operation.EXPORT,
        "cancel_archive_export": Operation.EXPORT,
    }.get(tool_name)
    if operation is None:
        raise ValueError(f"Unknown MCP tool: {tool_name}")
    if operation not in ops:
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
        if remote:
            raise McpAuthError("Source paths are denied for remote/LAN MCP clients by default.")
        raw_scopes = json.loads(token.scopes_json or "[]")
        if user.role != "admin" or "read" not in raw_scopes or Operation.DOWNLOAD not in ops:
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

    if tool_name == "search_asset_context":
        return build_agent_context(
            db,
            user,
            allowed_ops=ops,
            query=args.get("query"),
            task=args.get("task"),
            library_id=args.get("library_id"),
            category=args.get("category"),
            kind=args.get("kind"),
            application=args.get("application"),
            package_format=args.get("package_format"),
            folder=args.get("folder"),
            tags=args.get("tags"),
            availability=args.get("availability"),
            mode=args.get("mode", "hybrid"),
            result_mode=args.get("result_mode", "combined"),
            limit=args.get("limit", 8),
            max_bytes=args.get("max_bytes", 12000),
            cursor=args.get("cursor"),
            base_url=base_url,
        )

    if tool_name == "request_archive_export":
        asset_id = str(args.get("asset_id", ""))
        member_ids = [str(m) for m in (args.get("member_ids") or [])]
        selected_ids = frozenset(member_ids)
        if not selected_ids or len(selected_ids) != len(member_ids):
            raise ValueError("Select distinct component IDs")
        try:
            job = queue_zip_export(db, asset_id, user.id, token.id, selected_ids)
            return {"job_id": job.id, "status": export_status(job)}
        except BundleError as exc:
            if exc.status == 403:
                raise McpAuthError(str(exc)) from exc
            raise ValueError(str(exc)) from exc

    if tool_name == "get_export_status":
        job_id = str(args.get("job_id", ""))
        try:
            job, export = owned_zip_job(db, job_id, user.id, token.id)
            state = export_status(job)
        except BundleError as exc:
            if exc.status == 403:
                raise McpAuthError(str(exc)) from exc
            raise ValueError(str(exc)) from exc
        can_fetch = Operation.DOWNLOAD in ops and visible_asset(db, export.asset_id, user.id, Operation.DOWNLOAD) is not None
        return {
            "job_id": job.id,
            "status": state,
            "stage": job.stage,
            "download_url": f"{base_url.rstrip('/')}/api/exports/{job.id}/download" if state == "ready" and can_fetch else None,
        }

    if tool_name == "cancel_archive_export":
        job_id = str(args.get("job_id", ""))
        try:
            db.rollback()
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            job, _ = owned_zip_job(db, job_id, user.id, token.id)
            if job.status in ("queued", "running"):
                job.status = "cancelled"
                job.stage = "Cancelled"
                job.finished_at = datetime.now(timezone.utc)
            db.commit()
            return {"job_id": job.id, "status": export_status(job)}
        except BundleError as exc:
            if exc.status == 403:
                raise McpAuthError(str(exc)) from exc
            raise ValueError(str(exc)) from exc

    raise ValueError(f"Unknown MCP tool: {tool_name}")


def run_stdio_server() -> None:
    """Minimal JSON-RPC 2.0 MCP stdio server (supports local DB or remote HTTP bridge mode)."""
    token = os.environ.get("DEPOT_API_TOKEN")
    base_url = os.environ.get("DEPOT_BASE_URL", "http://127.0.0.1:8000")
    mode = os.environ.get("DEPOT_MCP_MODE", "local").strip().lower()
    use_remote = mode in ("http", "remote")

    factory = None
    if not use_remote:
        from app.database import get_session_factory

        factory = get_session_factory()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req_id = None
        has_id = False
        try:
            msg = json.loads(line)
            has_id = "id" in msg
            req_id = msg.get("id")
            method = msg.get("method")
            params = msg.get("params") or {}

            # Ignore JSON-RPC notifications (no id, e.g. notifications/initialized)
            if not has_id:
                continue

            if method == "initialize":
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "depot-mcp", "version": "0.2.0"},
                    },
                }
            elif method == "tools/list":
                resp = {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFINITIONS}}
            elif method == "tools/call":
                tool_name = params.get("name", "")
                tool_args = params.get("arguments")
                if use_remote:
                    out = invoke_remote_tool(
                        tool_name,
                        tool_args,
                        api_token=token,
                        base_url=base_url,
                    )
                else:
                    assert factory is not None
                    with factory() as db:
                        out = invoke_tool(
                            db,
                            tool_name,
                            tool_args,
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
        if has_id:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    run_stdio_server()
