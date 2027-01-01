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
import re
import sys
from datetime import datetime, timezone
from typing import Any

import httpx

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "search_assets",
        "description": "Search Depot's creative catalog with keyword, library and facet filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "category": {"type": "string"},
                "ue_version": {"type": "string"},
                "package_format": {"type": "string"},
                "library_id": {"type": "string"},
                "library_set_id": {"type": "string"},
                "limit": {"type": "integer", "default": 12},
            },
        },
    },
    {
        "name": "list_library_sets",
        "description": "List accessible logical libraries and visible physical connections by ID.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "preview_item_delivery",
        "description": "Review a product or selected member delivery. Returns an exact REST request when eligible.",
        "inputSchema": {
            "type": "object",
            "required": ["item_id"],
            "properties": {
                "item_id": {"type": "string"},
                "scope": {"type": "string"},
                "version_id": {"type": "string"},
                "occurrence_id": {"type": "string"},
                "selected_member_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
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
                "library_set_id": {"type": "string"},
                "category": {"type": "string"},
                "kind": {"type": "string"},
                "application": {"type": "string"},
                "package_format": {"type": "string"},
                "folder": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "availability": {"type": "string"},
                "mode": {"type": "string", "enum": ["keyword", "semantic", "hybrid"], "default": "keyword"},
                "include_unreviewed": {"type": "boolean", "default": False},
                "result_mode": {"type": "string", "enum": ["combined", "packs", "files"], "default": "combined"},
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


def _route_id(args: dict[str, Any], field: str) -> str:
    value = args.get(field)
    if not isinstance(value, str) or not re.fullmatch(r"[\w~-]{1,255}", value):
        raise ValueError(f"Invalid {field}.")
    return value


def _compact_library_sets(response: dict[str, Any]) -> dict[str, Any]:
    return {"items": [
        {"id": group["id"], "name": group["name"], "members": [
            {key: member[key] for key in ("library_id", "name", "health_status")}
            for member in group["members"]
        ]}
        for group in response["items"]
    ]}


def _delivery_selection(args: dict[str, Any]) -> dict[str, Any]:
    selected = args.get("selected_member_ids")
    if isinstance(selected, list) and len(selected) > 32:
        raise ValueError("Review up to 32 selected members per tool call.")
    return {key: args[key] for key in ("scope", "version_id", "occurrence_id", "selected_member_ids")
            if args.get(key) is not None}


def _compact_delivery_preview(plan: dict[str, Any], selection: dict[str, Any], base_url: str) -> dict[str, Any]:
    keys = ("item_id", "scope", "output_type", "output_filename", "member_count", "source_bytes_total",
            "eligible", "blocker_reason", "warnings")
    result = {key: plan[key] for key in keys}
    entries = plan["entries"][:12]
    result["entries"] = [{key: entry[key] for key in ("occurrence_id", "output_name", "role", "size_bytes")}
                         for entry in entries]
    result["entries_truncated"] = len(entries) < plan["member_count"]
    if plan["eligible"]:
        result["request"] = {
            "method": "POST",
            "url": _prefix_url(base_url, f"/api/items/{plan['item_id']}/deliver"),
            "body": {**selection, "selection_revision": plan["selection_revision"]},
        }
    return result


def _virtual_details(detail: dict[str, Any], item_id: str) -> dict[str, Any]:
    return {
        "id": detail.get("item_id", item_id),
        "item_id": detail.get("item_id", item_id),
        "title": detail.get("title", ""),
        "description": detail.get("description") or "",
        "publisher": detail.get("original_publisher"),
        "category": None,
        "subcategory": None,
        "package_format": detail.get("format") or "group",
        "ue_versions": [],
        "total_size_bytes": detail.get("total_size_bytes", 0),
        "availability_status": detail.get("availability_status", "available"),
        "tags": [tag["name"] if isinstance(tag, dict) else str(tag) for tag in (detail.get("tags") or [])],
        "links": [source["canonical_url"] for source in (detail.get("sources") or []) if source.get("canonical_url")],
        "versions": detail.get("releases") or [],
        "product_detail": detail,
    }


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
            for key in ("library_id", "library_set_id"):
                if args.get(key):
                    params[key] = args[key]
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
            asset_id = _route_id(args, "asset_id")
            try:
                d = _call(http, "GET", f"/api/assets/{asset_id}")
                try:
                    prod_detail = _call(http, "GET", f"/api/items/{d['id']}")
                except ValueError:
                    prod_detail = None
                return {
                    "id": d["id"],
                    "item_id": d.get("item_id", d["id"]),
                    "title": prod_detail["title"] if prod_detail else d["title"],
                    "description": prod_detail["description"] if prod_detail else d.get("description", ""),
                    "publisher": prod_detail["original_publisher"] if prod_detail else d.get("publisher"),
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
                    "product_detail": prod_detail,
                }
            except ValueError:
                d = _call(http, "GET", f"/api/items/{asset_id}")
                return _virtual_details(d, asset_id)

        if tool_name == "list_library_sets":
            return _compact_library_sets(_call(http, "GET", "/api/library-sets"))

        if tool_name == "preview_item_delivery":
            item_id = _route_id(args, "item_id")
            selection = _delivery_selection(args)
            plan = _call(http, "POST", f"/api/items/{item_id}/delivery-plan", json=selection)
            return _compact_delivery_preview(plan, selection, root)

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
            asset_id = _route_id(args, "asset_id")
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
            asset_id = _route_id(args, "asset_id")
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
                    "library_set_id",
                    "category",
                    "kind",
                    "application",
                    "package_format",
                    "folder",
                    "tags",
                    "availability",
                    "mode",
                    "include_unreviewed",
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
            asset_id = _route_id(args, "asset_id")
            body = {
                "member_ids": args.get("member_ids") or [],
                "profile": args.get("profile") or "zip-members",
            }
            return _call(http, "POST", f"/api/assets/{asset_id}/exports", json=body)

        if tool_name == "get_export_status":
            job_id = _route_id(args, "job_id")
            data = _call(http, "GET", f"/api/jobs/{job_id}")
            if data.get("download_url"):
                data["download_url"] = _prefix_url(root, data["download_url"])
            return data

        if tool_name == "cancel_archive_export":
            job_id = _route_id(args, "job_id")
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
        "list_library_sets": Operation.SEARCH,
        "preview_item_delivery": Operation.SEARCH,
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
            library_id=args.get("library_id"),
            library_set_id=args.get("library_set_id"),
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

    if tool_name == "list_library_sets":
        from app.api.library_sets import list_sets

        return _compact_library_sets(list_sets(user, db))

    if tool_name == "preview_item_delivery":
        from app.api.assets import DeliveryPlanRequest
        from app.services.delivery import plan_item_delivery

        selection = DeliveryPlanRequest.model_validate(_delivery_selection(args)).model_dump(exclude_none=True)
        plan = plan_item_delivery(db, _route_id(args, "item_id"), user,
                                  token_scopes=ops, token_id=token.id, **selection)
        return _compact_delivery_preview(plan.to_dict(max_entries=12), selection, base_url)

    if tool_name == "get_asset_details":
        from app.services.catalog import build_product_detail
        from app.models.catalog import AssetRoute

        item_id = _route_id(args, "asset_id")
        asset = visible_asset(db, item_id, user.id)
        if asset is None:
            route = db.get(AssetRoute, item_id.lower())
            if route:
                asset = visible_asset(db, route.asset_id, user.id)
        prod_detail = build_product_detail(
            db,
            asset.id if asset else item_id,
            user,
            show_previews=(Operation.PREVIEW in ops),
            show_download=(Operation.DOWNLOAD in ops),
            show_path=False,
        )
        if asset is None:
            if prod_detail is None:
                raise ValueError("Asset not found")
            return _virtual_details(prod_detail, item_id)
        return {
            "id": asset.id,
            "item_id": prod_detail["item_id"] if prod_detail else asset.id,
            "title": prod_detail["title"] if prod_detail else asset.title,
            "description": prod_detail["description"] if prod_detail else asset.description,
            "publisher": prod_detail["original_publisher"] if prod_detail else asset.publisher,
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
            "product_detail": prod_detail,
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
            library_set_id=args.get("library_set_id"),
            category=args.get("category"),
            kind=args.get("kind"),
            application=args.get("application"),
            package_format=args.get("package_format"),
            folder=args.get("folder"),
            tags=args.get("tags"),
            availability=args.get("availability"),
            mode=args.get("mode", "keyword"),
            include_unreviewed=args.get("include_unreviewed") is True,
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


def _encode_wire_line(req_id: Any, out: dict[str, Any]) -> str:
    text_blob = json.dumps(out, separators=(",", ":"), ensure_ascii=False)
    resp = {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {"content": [{"type": "text", "text": text_blob}]},
    }
    return json.dumps(resp, separators=(",", ":"), ensure_ascii=False) + "\n"


def _slim_wire_candidate(c: dict[str, Any]) -> dict[str, Any]:
    slim = {
        "id": c.get("id"),
        "title": str(c.get("title") or "")[:64],
        "library_id": c.get("library_id"),
        "kind": c.get("kind"),
        "format": c.get("format"),
        "availability_status": c.get("availability_status"),
        "allowed_operations": c.get("allowed_operations") or [],
        "actions": c.get("actions") or {},
    }
    if c.get("parent_context"):
        slim["parent_context"] = c["parent_context"]
    return slim


def _fit_context_wire_envelope(
    req_id: Any,
    out: dict[str, Any],
    *,
    max_bytes: int,
    cursor_in: str | None,
) -> str:
    """Enforce exact serialized JSON-RPC wire budget (including wrapper, escaping, long URLs, and newline)."""
    from app.services.agent_context import MAX_MAX_BYTES, MIN_MAX_BYTES, encode_cursor, read_context_cursor

    budget = max(MIN_MAX_BYTES, min(MAX_MAX_BYTES, int(max_bytes)))

    # Parse cursor metadata (offset, gen, sig) if present so re-computed next_cursor stays bound
    base_offset = 0
    gen = out.get("catalog_generation")
    sig: str | None = out.get("cursor_binding")
    for probe_cur in (cursor_in, out.get("next_cursor")):
        if probe_cur and isinstance(probe_cur, str):
            try:
                offset, _anchor, generation, binding = read_context_cursor(probe_cur)
                if probe_cur == cursor_in:
                    base_offset = offset
                if gen is None:
                    gen = generation
                if sig is None:
                    sig = binding or None
            except ValueError:
                pass

    def _measure(payload: dict[str, Any]) -> tuple[str, int]:
        report = {**payload, "serialized_bytes": 0}
        report.pop("cursor_binding", None)
        for _ in range(4):
            line = _encode_wire_line(req_id, report)
            length = len(line.encode("utf-8"))
            if report["serialized_bytes"] == length:
                return line, length
            report["serialized_bytes"] = length
        line = _encode_wire_line(req_id, report)
        return line, len(line.encode("utf-8"))

    line, size = _measure(out)
    if size <= budget:
        return line

    # 1. Drop optional folder_contexts first
    work = dict(out)
    if "folder_contexts" in work:
        work.pop("folder_contexts", None)
        line, size = _measure(work)
        if size <= budget:
            return line

    # 2. Progressively slim candidates, then trim trailing candidates while advancing bound cursor cleanly
    cands = list(work.get("candidates") or [])
    if cands:
        slimmed = [_slim_wire_candidate(c) for c in cands]
        work["candidates"] = slimmed
        line, size = _measure(work)
        if size <= budget:
            return line

        while len(slimmed) > 1 and sig is not None:
            slimmed.pop()
            work["candidates"] = slimmed
            work["returned"] = len(slimmed)
            work["truncated"] = True
            work["truncation_reason"] = "byte_budget"
            work["next_cursor"] = encode_cursor(base_offset + len(slimmed), slimmed[-1]["id"], gen=gen, sig=sig)
            line, size = _measure(work)
            if size <= budget:
                return line

    refusal = {
        "schema_version": work.get("schema_version", "1"),
        "candidates": [],
        "total_matches": work.get("total_matches", 0),
        "returned": 0,
        "truncated": True,
        "truncation_reason": "budget_too_small",
        "minimum_bytes": max(int(work.get("minimum_bytes") or budget + 1), size),
        "next_cursor": None,
        "result_mode": work.get("result_mode", "combined"),
        "catalog_generation": work.get("catalog_generation", 1),
    }
    line, size = _measure(refusal)
    if size <= budget:
        return line
    error = {
        "jsonrpc": "2.0", "id": req_id,
        "error": {"code": -32602, "message": "Response exceeds max_bytes"},
    }
    line = json.dumps(error, separators=(",", ":"), ensure_ascii=False) + "\n"
    if len(line.encode("utf-8")) <= budget:
        return line
    # The request ID itself cannot fit inside a compliant error response.
    error["id"] = None
    return json.dumps(error, separators=(",", ":"), ensure_ascii=False) + "\n"


def run_stdio_server() -> None:
    """Minimal JSON-RPC 2.0 MCP stdio server (supports local DB or remote HTTP bridge mode)."""
    mode = os.environ.get("DEPOT_MCP_MODE", "local").strip().lower()
    if mode in ("http", "remote"):
        _run_stdio_requests(use_remote=True)
    else:
        from app.core.token_activity import token_activity_writer
        from app.database import get_engine

        with token_activity_writer(get_engine()):
            _run_stdio_requests(use_remote=False)


def _run_stdio_requests(*, use_remote: bool) -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    token = os.environ.get("DEPOT_API_TOKEN")
    base_url = os.environ.get("DEPOT_BASE_URL", "http://127.0.0.1:8000")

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
        wire_line: str | None = None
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
                wire_line = json.dumps(resp, separators=(",", ":"), ensure_ascii=False) + "\n"
            elif method == "tools/list":
                resp = {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFINITIONS}}
                wire_line = json.dumps(resp, separators=(",", ":"), ensure_ascii=False) + "\n"
            elif method == "tools/call":
                tool_name = params.get("name", "")
                tool_args = params.get("arguments") or {}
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
                if tool_name == "search_asset_context":
                    wire_line = _fit_context_wire_envelope(
                        req_id,
                        out,
                        max_bytes=int(tool_args.get("max_bytes", 12000)),
                        cursor_in=tool_args.get("cursor"),
                    )
                else:
                    wire_line = _encode_wire_line(req_id, out)
            else:
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
                wire_line = json.dumps(resp, separators=(",", ":"), ensure_ascii=False) + "\n"
        except McpAuthError as exc:
            resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32001, "message": str(exc)}}
            wire_line = json.dumps(resp, separators=(",", ":"), ensure_ascii=False) + "\n"
        except Exception as exc:
            resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": str(exc)}}
            wire_line = json.dumps(resp, separators=(",", ":"), ensure_ascii=False) + "\n"
        if has_id and wire_line is not None:
            sys.stdout.write(wire_line)
            sys.stdout.flush()


if __name__ == "__main__":
    run_stdio_server()
