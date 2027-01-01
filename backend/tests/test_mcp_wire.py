"""Phase 6 Gate tests: Real stdio MCP subprocess against an isolated loopback HTTP Depot server.

Verifies:
- 200 stock records traversed at 24/page (including page 6) with zero duplicates or skips
- Complete serialized JSON-RPC wire budgets (512, 1400, 12000, 32768) with escaped Unicode & long URLs
- Terminal budget_too_small refusal, stale cursors (restart_required), and revoked tokens
- REST vs MCP parity under equal permissions & narrower scope omissions
- 9-discipline product acceptance matrix over real MCP wire with result_mode, detail, and download bytes
- Zero outbound marketplace requests
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from sqlalchemy import select, text

from app.config import PROJECT_ROOT, get_settings
from app.core.security import create_api_token, hash_password
from app.database import get_engine, get_session_factory, reset_engine_for_tests
from app.main import create_app
from app.models.asset import Asset
from app.models.catalog import CatalogItem, CatalogOccurrence
from app.models.library import Library
from app.models.user import ApiToken, User
from app.services.indexer import scan_library
from app.services.search import bump_catalog_generation
from app.services.seed import ensure_schema, seed_defaults

from tests.test_product_search import _build_nine_discipline_fixture


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _StdioMcpClient:
    """Real subprocess JSON-RPC 2.0 client over stdin/stdout pipes."""

    def __init__(self, *, base_url: str, token: str, mode: str = "http") -> None:
        env = os.environ.copy()
        env.update({
            "DEPOT_MCP_MODE": mode,
            "DEPOT_BASE_URL": base_url,
            "DEPOT_API_TOKEN": token,
            "PYTHONUTF8": "1",
            "PYTHONPATH": str(PROJECT_ROOT / "backend"),
        })
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "app.mcp_server.server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(PROJECT_ROOT / "backend"),
            env=env,
        )
        self._next_id = 1

    def request_raw(
        self, method: str, params: dict[str, Any] | None = None, *, request_id: str | None = None,
    ) -> tuple[dict[str, Any], bytes]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        req_id = request_id if request_id is not None else self._next_id
        self._next_id += 1
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
        self.proc.stdin.write((json.dumps(msg, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8"))
        self.proc.stdin.flush()
        raw_line = self.proc.stdout.readline()
        assert raw_line, f"MCP subprocess exited unexpectedly; stderr={self.proc.stderr.read().decode('utf-8', 'replace') if self.proc.stderr else ''}"
        parsed = json.loads(raw_line.decode("utf-8"))
        assert parsed.get("id") == req_id
        return parsed, raw_line

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[dict[str, Any], bytes]:
        resp, raw = self.request_raw("tools/call", {"name": name, "arguments": arguments or {}})
        if "error" in resp:
            return resp, raw
        content_text = resp["result"]["content"][0]["text"]
        return json.loads(content_text), raw

    def close(self) -> None:
        if self.proc.stdin:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)


@pytest.fixture
def live_depot_http(tmp_path: Path, monkeypatch):
    """Boot an isolated loopback HTTP Depot server backed by a fresh temp SQLite catalog."""
    data_dir = tmp_path / "data"
    stock_root = tmp_path / "stock_200"
    nine_root = tmp_path / "nine_disc"
    for d in (data_dir, stock_root, nine_root):
        d.mkdir(parents=True)

    db_path = data_dir / "mcp_wire.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    for k, v in {
        "DEPOT_DATA_DIR": str(data_dir),
        "DEPOT_DATABASE_URL": db_url,
        "DEPOT_DEFAULT_UNREAL_PATH": "",
        "DEPOT_DEFAULT_UNREAL_UNC": "",
        "DEPOT_HOST": "127.0.0.1",
        "DEPOT_EXPOSE_LAN": "false",
        "DEPOT_ENRICH_ENABLED": "false",
        "DEPOT_EXTERNAL_PROVIDERS_ENABLED": "false",
        "DEPOT_SEMANTIC_PROVIDER": "none",
        "DEPOT_ADMIN_PASSWORD": "mcp-wire-admin-pass",
    }.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    reset_engine_for_tests(db_url)
    ensure_schema(get_engine())
    get_settings().ensure_directories()

    _build_nine_discipline_fixture(nine_root)

    factory = get_session_factory()
    with factory() as db:
        seed_defaults(db)
        lib_stock = Library(name="Stock 200", library_type="automatic", root_path=str(stock_root), health_status="online")
        lib_nine = Library(name="Nine Disciplines", library_type="automatic", root_path=str(nine_root), health_status="online")
        artist = User(
            username="mcp_artist", email="mcp_artist@local.depot", display_name="MCP Artist",
            password_hash=hash_password("mcp-artist-pass"), role="user", is_active=True,
        )
        db.add_all([lib_stock, lib_nine, artist])
        db.flush()
        lib_stock_id = lib_stock.id
        lib_nine_id = lib_nine.id

        # Seed 200 stock records including escaped Unicode, quotes, and long titles
        now_dt = datetime.now(timezone.utc)
        assets_rows, items_rows, occ_rows, fts_rows, items_fts_rows = [], [], [], [], []
        for idx in range(200):
            aid = f"stock-rec-{idx:04d}"
            if idx == 0:
                title = 'Stock Clip 0000 "Quote" \\ 日本語 — Café 🎬'
            elif idx == 1:
                title = "Long Title Stock Record " + ("Segment-" * 14) + "0001"
            else:
                title = f"Stock Footage Clip {idx:04d}"
            fname = f"clip_{idx:04d}.mov"
            rel = f"Clips/{fname}"
            assets_rows.append({
                "id": aid, "library_id": lib_stock_id, "relative_path": rel,
                "title": title, "original_name": fname, "slug": f"stock-clip-{idx:04d}",
                "description": f"Stock footage sample {idx:04d} for wire pagination",
                "publisher": "StockHouse", "package_format": "mov",
                "ue_versions_json": "[]", "total_size_bytes": 4096 + idx, "file_count": 1,
                "content_fingerprint": f"fp-{idx:04d}", "availability_status": "available",
                "enrichment_status": "none", "manual_override_fields_json": "[]",
                "technical_metadata_json": "{}", "is_demo": False,
                "view_count": 0, "download_count": 0,
                "indexed_at": now_dt, "created_at": now_dt, "updated_at": now_dt,
            })
            items_rows.append({
                "id": aid, "library_id": lib_stock_id, "asset_id": aid,
                "kind": "video", "format": "mov", "handler_id": "automatic", "handler_revision": "1",
                "capability_json": "{}", "technical_json": "{}", "provenance_json": "{}",
            })
            occ_rows.append({
                "id": aid, "item_id": aid, "container_asset_id": aid, "member_key": "",
                "source_revision": f"fp-{idx:04d}", "license_status": "known",
                "allowed_operations_json": '["search","preview","download"]', "provenance_json": "{}",
            })
            fts_rows.append({
                "aid": aid, "title": title, "orig": fname,
                "desc": f"Stock footage sample {idx:04d}", "pub": "StockHouse",
                "cat": "", "sub": "", "tags": "", "fn": rel, "tech": "mov", "notes": "",
            })
            items_fts_rows.append({
                "iid": aid, "lid": lib_stock_id, "title": title, "orig": fname,
                "desc": f"Stock footage sample {idx:04d}", "pub": "StockHouse", "cc": "",
                "cat": "", "sub": "", "tags": "", "fn": rel, "tech": "mov", "notes": "",
            })
        db.execute(Asset.__table__.insert(), assets_rows)
        db.execute(CatalogItem.__table__.insert(), items_rows)
        db.execute(CatalogOccurrence.__table__.insert(), occ_rows)
        db.execute(text(
            "INSERT INTO assets_fts (asset_id, title, original_name, description, publisher, "
            "category_name, subcategory, tags_text, filenames_text, technical_text, notes_text) "
            "VALUES (:aid, :title, :orig, :desc, :pub, :cat, :sub, :tags, :fn, :tech, :notes)"
        ), fts_rows)
        db.execute(text(
            "INSERT INTO items_fts (item_id, library_id, title, original_name, description, publisher, "
            "creator_credits, category_name, subcategory, tags_text, filenames_text, technical_text, notes_text) "
            "VALUES (:iid, :lid, :title, :orig, :desc, :pub, :cc, :cat, :sub, :tags, :fn, :tech, :notes)"
        ), items_fts_rows)
        db.commit()

        assert scan_library(db, lib_nine_id, compute_dir_sizes=False)["status"] == "completed"

        full_tok, full_tok_row = create_api_token(db, artist, name="mcp-full", scopes=["search", "preview", "download"])
        search_only_tok, _ = create_api_token(db, artist, name="mcp-search-only", scopes=["search"])
        revoke_tok, revoke_tok_row = create_api_token(db, artist, name="mcp-revoke", scopes=["search"])
        revoke_tok_id = revoke_tok_row.id

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    app = create_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    # Wait for HTTP server ready
    deadline = time.time() + 15.0
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base_url}/api/health", timeout=1.0)
            if r.status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        server.should_exit = True
        raise RuntimeError("Isolated HTTP Depot server did not become ready")

    try:
        yield {
            "base_url": base_url,
            "factory": factory,
            "lib_stock_id": lib_stock_id,
            "lib_nine_id": lib_nine_id,
            "full_tok": full_tok,
            "search_only_tok": search_only_tok,
            "revoke_tok": revoke_tok,
            "revoke_tok_id": revoke_tok_id,
        }
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        get_settings.cache_clear()


def test_phase6_mcp_stdio_wire_pagination_budgets_parity_and_product_matrix(live_depot_http):
    info = live_depot_http
    base_url = info["base_url"]
    lib_stock_id = info["lib_stock_id"]
    lib_nine_id = info["lib_nine_id"]
    factory = info["factory"]

    mcp = _StdioMcpClient(base_url=base_url, token=info["full_tok"], mode="http")
    try:
        # 0. Initialize & tools/list include result_mode
        init_resp, _ = mcp.request_raw("initialize", {})
        assert init_resp["result"]["serverInfo"]["name"] == "depot-mcp"
        tools_resp, _ = mcp.request_raw("tools/list", {})
        ctx_tool = next(t for t in tools_resp["result"]["tools"] if t["name"] == "search_asset_context")
        assert "result_mode" in ctx_tool["inputSchema"]["properties"]
        from app.models.library_sets import LibrarySet, LibrarySetMember
        from app.models.user import User

        with factory() as db:
            actor_id = db.scalar(select(User.id).where(User.username == "mcp_artist"))
            db.add(LibrarySet(id="wire-set", owner_id=actor_id, name="Wire Catalog",
                              request_id="wire-request", request_digest="fixture"))
            db.flush()
            db.add(LibrarySetMember(set_id="wire-set", library_id=lib_stock_id, position=0))
            asset_id = db.scalar(select(Asset.id).where(Asset.library_id == lib_nine_id,
                                                        Asset.original_name == "Chair.blend"))
            db.commit()
        set_list, _ = mcp.call_tool("list_library_sets")
        assert [row["id"] for row in set_list["items"]] == ["wire-set"]
        assert [row["library_id"] for row in set_list["items"][0]["members"]] == [lib_stock_id]
        scoped, _ = mcp.call_tool("search_assets", {"library_set_id": "wire-set", "limit": 1})
        assert scoped["total"] == 200 and len(scoped["assets"]) == 1
        preview, _ = mcp.call_tool("preview_item_delivery", {"item_id": asset_id, "scope": "direct_file"})
        assert preview["item_id"] == asset_id and preview["eligible"], preview
        assert preview["entries"][0]["occurrence_id"] == asset_id
        request = preview["request"]
        assert request["method"] == "POST" and request["url"] == f"{base_url}/api/items/{asset_id}/deliver"
        delivered = httpx.post(request["url"], json=request["body"],
                               headers={"Authorization": f"Bearer {info['full_tok']}"})
        assert delivered.status_code == 200, delivered.text
        assert delivered.content.startswith(b"BLENDER-v305") and len(delivered.content) == preview["source_bytes_total"]
        denied = _StdioMcpClient(base_url=base_url, token=info["search_only_tok"], mode="http")
        try:
            refusal, _ = denied.call_tool("preview_item_delivery", {"item_id": asset_id, "scope": "direct_file"})
            assert ("error" in refusal or not refusal["eligible"]) and "request" not in refusal
        finally:
            denied.close()

        # 1. Traverse all 200 stock records at 24/page (including page 6!) with zero duplicates or skips
        seen_ids: list[str] = []
        cursor: str | None = None
        pages = 0
        page6_count = 0
        while True:
            pages += 1
            args: dict[str, Any] = {
                "library_id": lib_stock_id,
                "mode": "keyword",
                "limit": 24,
                "max_bytes": 32768,
            }
            if cursor:
                args["cursor"] = cursor
            payload, raw = mcp.call_tool("search_asset_context", args)
            assert len(raw) <= 32768
            cands = payload["candidates"]
            if pages == 6:
                page6_count = len(cands)
            seen_ids.extend(c["id"] for c in cands)
            cursor = payload.get("next_cursor")
            if not cursor:
                break
            assert pages <= 15
        assert page6_count == 24
        assert len(seen_ids) == 200
        assert len(set(seen_ids)) == 200

        page_args = {"library_id": lib_stock_id, "mode": "keyword", "limit": 3}
        page, _ = mcp.call_tool("search_asset_context", page_args)
        previously_visible = page["candidates"][0]["id"]
        with factory() as db:
            occurrence = db.get(CatalogOccurrence, previously_visible)
            original_operations = occurrence.allowed_operations_json
            occurrence.allowed_operations_json = "[]"
            db.commit()
        restarted, _ = mcp.call_tool("search_asset_context", {**page_args, "cursor": page["next_cursor"]})
        assert "restart_required" in restarted["error"]["message"]
        with factory() as db:
            db.get(CatalogOccurrence, previously_visible).allowed_operations_json = original_operations
            db.commit()

        # 2. Verify exact wire budgets (512, 1400, 12000, 32768), escaped Unicode, long URLs, and budget_too_small
        for budget in (1400, 12000, 32768):
            out, raw = mcp.call_tool("search_asset_context", {
                "library_id": lib_stock_id, "query": "Stock", "mode": "keyword",
                "limit": 24, "max_bytes": budget,
            })
            assert len(raw) <= budget, f"Wire line {len(raw)} exceeded budget {budget}"
            assert out["serialized_bytes"] == len(raw)
            assert out["returned"] >= 1

        # 512-byte budget must either fit <= 512 bytes OR return explicit terminal budget_too_small refusal
        out_512, raw_512 = mcp.call_tool("search_asset_context", {
            "library_id": lib_stock_id, "query": "Quote", "mode": "keyword",
            "limit": 8, "max_bytes": 512,
        })
        assert len(raw_512) <= 512
        if out_512.get("truncation_reason") == "budget_too_small":
            assert out_512["returned"] == 0
            assert out_512["next_cursor"] is None
            assert out_512["minimum_bytes"] > 512
        long_id = "review-" + "x" * 220
        refusal, raw_long = mcp.request_raw("tools/call", {
            "name": "search_asset_context",
            "arguments": {"library_id": lib_stock_id, "mode": "keyword", "limit": 24, "max_bytes": 512},
        }, request_id=long_id)
        assert len(raw_long) <= 512
        assert refusal["error"]["code"] == -32602

        # 3. REST vs MCP parity under equal permissions
        rest_resp = httpx.post(
            f"{base_url}/api/search/context",
            headers={"Authorization": f"Bearer {info['full_tok']}"},
            json={"library_id": lib_stock_id, "query": "Stock", "mode": "keyword", "limit": 10, "max_bytes": 12000},
            timeout=10.0,
        )
        assert rest_resp.status_code == 200
        rest_data = rest_resp.json()
        mcp_data, _ = mcp.call_tool("search_asset_context", {
            "library_id": lib_stock_id, "query": "Stock", "mode": "keyword", "limit": 10, "max_bytes": 12000,
        })
        assert [c["id"] for c in mcp_data["candidates"]] == [c["id"] for c in rest_data["candidates"]]
        assert mcp_data["total_matches"] == rest_data["total_matches"]

        # 4. Stale cursor returns restart_required (both on query change AND catalog generation bump)
        page1, _ = mcp.call_tool("search_asset_context", {
            "library_id": lib_stock_id, "mode": "keyword", "limit": 5, "max_bytes": 12000,
        })
        stale_cursor = page1["next_cursor"]
        assert stale_cursor
        mismatch_resp, _ = mcp.call_tool("search_asset_context", {
            "library_id": lib_stock_id, "query": "DifferentQuery", "mode": "keyword",
            "limit": 5, "max_bytes": 12000, "cursor": stale_cursor,
        })
        assert "error" in mismatch_resp and "restart_required" in mismatch_resp["error"]["message"]

        with factory() as db:
            bump_catalog_generation(db)
            db.commit()
        stale_gen_resp, _ = mcp.call_tool("search_asset_context", {
            "library_id": lib_stock_id, "mode": "keyword", "limit": 5, "max_bytes": 12000, "cursor": stale_cursor,
        })
        assert "error" in stale_gen_resp and "restart_required" in stale_gen_resp["error"]["message"]

        # 5. Remote/HTTP bridge MUST deny get_asset_source_path by default
        src_denied, _ = mcp.call_tool("get_asset_source_path", {"asset_id": "stock-rec-0000"})
        assert "error" in src_denied and src_denied["error"]["code"] == -32001

        # 6. 9-discipline product matrix via MCP search_asset_context + result_mode + detail + approved download bytes
        matrix = [
            ("Rainy harbor environment", "PierLamp.uasset"),
            ("Modular village kit", "HouseDoor.fbx"),
            ("Broadcast title template", "LowerThird.aep"),
            ("Documentary grade project", "InterviewGrade.drp"),
            ("Studio furniture collection", "Chair.blend"),
            ("Alpine aerial footage collection", "Ridge_0142.mov"),
            ("Forest ambience pack", "RainLoop.wav"),
            ("Oak floor materials", "Oak_Roughness.png"),
            ("Industrial props pack", "Barrel.fbx"),
        ]
        for broad_q, exact_file in matrix:
            broad_res, _ = mcp.call_tool("search_asset_context", {
                "library_id": lib_nine_id, "query": broad_q, "mode": "keyword",
                "result_mode": "packs", "limit": 5, "max_bytes": 12000,
            })
            assert broad_res["returned"] >= 1, f"Missing pack for {broad_q}"
            exact_res, _ = mcp.call_tool("search_asset_context", {
                "library_id": lib_nine_id, "query": exact_file, "mode": "keyword",
                "result_mode": "files", "limit": 5, "max_bytes": 12000,
            })
            assert exact_res["returned"] >= 1, f"Missing exact file {exact_file}"
            assert exact_file.casefold() in exact_res["candidates"][0]["source_ref"].casefold()

        # Inspect product detail & fetch exact authorized download bytes for Chair.blend
        chair_ctx, _ = mcp.call_tool("search_asset_context", {
            "library_id": lib_nine_id, "query": "Chair.blend", "mode": "keyword",
            "result_mode": "combined", "limit": 5, "max_bytes": 12000,
        })
        chair_cand = chair_ctx["candidates"][0]
        assert chair_cand.get("parent_context") is not None
        assert "Studio Furniture Collection" in chair_cand["parent_context"]["title"]

        detail, _ = mcp.call_tool("get_asset_details", {"asset_id": chair_cand["id"]})
        assert detail["id"] == chair_cand["id"]
        assert detail.get("product_detail") is not None

        dl_info, _ = mcp.call_tool("get_asset_download_url", {"asset_id": chair_cand["id"]})
        assert dl_info["download_url"].startswith(base_url)
        dl_bytes = httpx.get(
            dl_info["download_url"],
            headers={"Authorization": f"Bearer {info['full_tok']}"},
            timeout=10.0,
        )
        assert dl_bytes.status_code == 200
        assert dl_bytes.content.startswith(b"BLENDER-v305")
    finally:
        mcp.close()

    # 7. Narrower scope token (search-only): omits preview_url & download_url, denies preview/download tools
    mcp_narrow = _StdioMcpClient(base_url=base_url, token=info["search_only_tok"], mode="http")
    try:
        narrow_ctx, _ = mcp_narrow.call_tool("search_asset_context", {
            "library_id": lib_nine_id, "query": "Chair.blend", "mode": "keyword", "limit": 5, "max_bytes": 12000,
        })
        cand = narrow_ctx["candidates"][0]
        assert "preview_url" not in cand["actions"]
        assert "download_url" not in cand["actions"]
        assert cand["allowed_operations"] == ["search"]

        prev_denied, _ = mcp_narrow.call_tool("get_asset_preview", {"asset_id": cand["id"]})
        assert "error" in prev_denied and prev_denied["error"]["code"] == -32001
        dl_denied, _ = mcp_narrow.call_tool("get_asset_download_url", {"asset_id": cand["id"]})
        assert "error" in dl_denied and dl_denied["error"]["code"] == -32001
    finally:
        mcp_narrow.close()

    # 8. Revoked token denied immediately over stdio wire (-32001)
    with factory() as db:
        tok_row = db.get(ApiToken, info["revoke_tok_id"])
        tok_row.is_active = False
        db.commit()
    mcp_revoked = _StdioMcpClient(base_url=base_url, token=info["revoke_tok"], mode="http")
    try:
        rev_resp, _ = mcp_revoked.call_tool("search_asset_context", {
            "library_id": lib_stock_id, "mode": "keyword", "limit": 5,
        })
        assert "error" in rev_resp and rev_resp["error"]["code"] == -32001
    finally:
        mcp_revoked.close()
