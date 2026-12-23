# Depot — System Architecture

Depot is a non-destructive, read-only digital asset management platform built for Unreal Engine collections and designed to expand into a general-purpose creative asset vault (Blender, stock footage, fonts, textures, audio).

## Core Principles

1. **Strictly read-only source storage:** Every filesystem access to configured asset roots is guarded by `app/core/path_guard.py`. Depot never writes, moves, renames, extracts, or deletes files inside any source library.
2. **Separate application state:** All SQLite catalog data, FTS5 search indexes, cached WebP thumbnails, on-demand ZIP caches, and rotating logs live exclusively inside `DEPOT_DATA_DIR` (`./data/` by default).
3. **Portable identifiers:** Assets are keyed by immutable UUIDs and `(library_id, relative_path)` tuples — never permanent absolute drive letters. Relocating a library updates `root_path` / `unc_path` in place while preserving tags, collections, previews, notes, favorites, and download history.
4. **Offline resilience:** If a mapped drive or UNC share becomes unreachable, health checks mark the library `offline` and existing assets `offline` without deleting catalog records.

## Component Overview

```
Browser / API Clients / MCP Agents
                │
                ▼
     FastAPI Server (backend/app/main.py)
  ┌──────────────┼───────────────┬──────────────┐
  │              │               │              │
Auth & RBAC   REST API      Downloads      Media Proxy
(Cookies +    (Assets,     (Range stream  (Cached WebP
 API Tokens +  Libraries,   + cached ZIP)  + read-only)
 Guest Mode)   Admin, Org)
  │              │               │              │
  └──────────────┴───────┬───────┴──────────────┘
                         ▼
       Services Layer (backend/app/services/)
  • discovery.py   — configurable read-only asset boundary heuristics
  • indexer.py     — incremental, offline-safe upsert & library relocation
  • shortcuts.py   — .url & XML/binary plist .webloc parser
  • descriptors.py — .uproject, .uplugin, Epic VaultCache & UE version parser
  • enrichment.py  — rate-limited public store metadata, .uasset renders & thumbnail cache
  • archives.py    — read-only ZIP/7z/dir manifests + bounded on-demand ZIP cache
  • search.py      — SQLite FTS5 (BM25) + facets + SemanticSearchProvider hook
  • jobs.py        — persistent SQLite background job queue with restart recovery
                         │
            ┌────────────┴────────────┐
            ▼                         ▼
   <DEPOT_DATA_DIR>/            <Asset Library Root>
  (SQLite WAL + FTS5,          (Strictly READ-ONLY
   thumbnails/,                 local folder / SMB / UNC)
   archive_cache/, logs/)
```

## Asset Discovery Heuristics

Observed real-world Unreal Engine library patterns drive the configurable heuristic engine:

- **macOS artifacts ignored:** `.DS_Store`, `Thumbs.db`, `desktop.ini`, `__MACOSX`, `._*` AppleDouble files, and macOS PUA Unicode characters (`\uf027`).
- **Category alias mapping:** Handles common typos and pack folder names (`Enviroments` → `environments`, `Plug-ins` → `plugins`, `Drones`/`Vigilante` → `vehicles`, `GUI`/`VR`/`GameDev` → `blueprints`, `Post Process` → `vfx`, `POLYGON` → `environments`, `unsorted` → `miscellaneous`).
- **Asset boundary classification:**
  - Direct `.uproject` or `.uplugin` descriptor → single asset.
  - Epic Launcher VaultCache (`data/` + `manifest` magic `0x44BEC00C`) → single asset.
  - Direct `Content/` or ≥2 UE content subdirectories → single asset.
  - Folder with `.url`/`.webloc` shortcut + payload → single asset.
  - Multi-version archive folder sharing the same normalized base stem → single asset with multiple `AssetVersion` records.
  - Container folder with distinct archive names → recurses so each standalone archive is its own asset.
  - Multi-part archives (`.7z.001`/`.002`, `.part1.rar`) → grouped into one asset.
- **No deep crawling of `Content/`:** Discovery inspects asset boundaries and up to `max_preview_depth` (2) for local previews/videos/descriptors without traversing massive binary asset trees.

## Frontend SPA Routing & Static Assets

Vite builds assets into `frontend/dist/static/` (`assetsDir: 'static'`), mounted at `/static` in FastAPI so React Router's `/assets/:id` detail routes always serve `index.html` cleanly on direct navigation and hard refreshes.

## Search Architecture & Future Semantic Extension

SQLite FTS5 (`assets_fts`) indexes title, original filename, description, publisher, category, subcategory, tags, relative paths, technical metadata, and team notes with BM25 column weighting and `unicode61 remove_diacritics 2`.

`SemanticSearchProvider` in `backend/app/services/search.py` and the `asset_embeddings` table provide a clean extension point for Phase 4 local embeddings (e.g., Ollama) or external embedding APIs merged via Reciprocal Rank Fusion.

## MCP Integration

`backend/app/mcp_server/server.py` implements an authenticated JSON-RPC 2.0 MCP stdio server exposing:
`search_assets`, `get_asset_details`, `list_categories`, `list_collections`, `get_asset_preview`, `get_asset_download_url`, and `get_asset_source_path`.

Every tool call validates `DEPOT_API_TOKEN` against Depot's SHA-256-hashed `api_tokens` table and enforces the same role and read-only storage boundaries as the REST API.
