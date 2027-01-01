<p align="center">
  <img src="docs/screenshots/depot-wordmark.png" alt="Depot Logo" height="84" />
</p>

<p align="center">
  Self-hosted, <strong>strictly read-only</strong> digital asset management for Unreal Engine libraries.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-f59e0b.svg" /></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-38bdf8.svg" />
  <img alt="React + TypeScript" src="https://img.shields.io/badge/frontend-React%20%2B%20TypeScript-61dafb.svg" />
  <img alt="FastAPI" src="https://img.shields.io/badge/backend-FastAPI-10b981.svg" />
</p>

---

Depot turns disorganized, read-only creative asset libraries (Unreal Engine packs, photography, video, audio, 3D, design/documents, and mixed archives) into a fast, searchable, LAN-ready internal asset catalog **without moving, renaming, duplicating, or modifying a single source file**.

## Key Features

- **Strictly Read-Only Source Storage:** All filesystem reads go through a canonical path-traversal guard (`backend/app/core/path_guard.py`). Catalog data, SQLite FTS5 indexes, cached WebP thumbnails, on-demand ZIP caches, and logs stay completely separate in `data/`.
- **Portable Multi-Library Connections:** Stable library UUIDs and relative asset paths make Depot portable across machines and drive-letter changes. Includes a **Relocate Library** wizard that preserves asset IDs, tags, collections, previews, notes, favorites, and download history.
- **Offline Resilient:** Network share outages mark affected libraries and assets as `offline` without deleting catalog records.
- **Smart Unreal Engine Discovery:** Supports `.zip`, `.rar`, `.7z`, split `.7z.001` multi-part archives, `.uproject`, `.uplugin`, Epic VaultCache (`data/` + `manifest`), extracted content packs, Windows `.url` shortcuts, macOS XML & binary plist `.webloc` shortcuts, local preview images/videos, and macOS junk filtering (`.DS_Store`, `._*`).
- **3D `.uasset` Thumbnail Extraction & Store Enrichment:** Extracts embedded `.uasset` thumbnail renders from folders and ZIPs, plus respectful rate-limited metadata enrichment from public Fab / OpenGraph listings (with manual override protection).
- **Fast Search & Persistent Preferences:** SQLite FTS5 full-text search with BM25 relevance ranking, collapsible faceted filters, URL-shareable queries, and `localStorage`-persisted grid size, view mode, sort order, page size, and filters.
- **Streaming Downloads & Bounded Cache:** Resumable HTTP `Range` direct downloads for archives, plus bounded LRU-cleaned on-demand ZIP generation for extracted folders.
- **Virtual Organization & Taxonomy Cleanup:** Favorites, personal/team/project collections, custom tags, role-scoped notes, bulk actions, and an Admin **Cleanup & Taxonomy** tab for merging duplicate publishers, tags, and categories.
- **Flexible Access & LAN Sharing:** PBKDF2-SHA256 passwords, `HttpOnly` sessions, Bearer API tokens, `admin`/`user` RBAC, optional self-registration toggle, **No-Login Mode** (defaults to **Read-Only Visitors** with an admin password gate, plus an optional **Open Admin** toggle for solo workstations), and a dedicated **Admin → Network & LAN** tab with live **Expose to Network (LAN)** and HTTP port switching plus a Windows Firewall helper script.
- **MCP Ready (Local Stdio & LAN HTTP Bridge):** Includes an authenticated JSON-RPC 2.0 MCP server (`backend/app/mcp_server/server.py`) preserving all 7 legacy tools plus 4 additive tools (`search_asset_context`, `request_archive_export`, `get_export_status`, `cancel_archive_export`), scoped bearer enforcement, and a zero-DB/zero-share LAN HTTP mode (`DEPOT_MCP_MODE=http`).
- **Universal Catalog & Local AI:** New library connections default to **Automatic** mixed discovery (preserving existing `unreal` connections) with photography RAW/JPEG/XMP grouping, classic ZIP component exports, bounded local L2 previews (FFmpeg/ffprobe, Pillow, glTF/GLB offline viewer), optional Ollama/LM Studio local/LAN AI with RRF hybrid search & exact SHA-256 duplicate hashing, dynamic **Smart Collections**, scoped **Catalog Health**, and reversible bulk preview/apply/undo. See [Development Status](docs/DEVELOPMENT_STATUS.md) and [M9 Release Evidence](docs/RELEASE_EVIDENCE.md).

## Screenshots

### Library Grid View
![Depot Library Grid](docs/screenshots/library-grid.png)

### Library List View
![Depot Library List](docs/screenshots/library-list.png)

## Quick Start

### Windows (Recommended for SMB / UNC Shares)

```powershell
git clone https://github.com/saintbrodie/depot.git depot
cd depot
# Install once (creates venv, builds UI, generates .env & secrets, migrates DB)
.\scripts\install.ps1

# Start production server at http://127.0.0.1:8000 (or add -Dev, -ExposeLan, -Open)
.\scripts\start.ps1
```

Pass `-ExposeLan`, `-Port 8000`, or `-InstallOptionalTools` (installs FFmpeg / 7-Zip via `winget`) to `.\scripts\install.ps1` as needed. It preserves any existing `.env`, generates a strong `DEPOT_SECRET_KEY`, builds the frontend, applies Alembic migrations, and seeds defaults.

Pass `-ExposeLan` to `.\scripts\start.ps1` (or open **Admin → Network & LAN** to toggle **Enable LAN Access** and configure the HTTP port live) to expose Depot on `0.0.0.0`. On Windows, run `.\scripts\allow-lan-firewall.ps1` in an elevated PowerShell prompt if LAN clients cannot reach the configured port (default `8000`).

For local development (FastAPI auto-reload + Vite HMR):

```powershell
.\scripts\start.ps1 -Dev -Open
```

### Docker & Cross-Platform (Linux, macOS Apple Silicon, Windows)

**Linux Docker home server (recommended server target):**

```bash
./scripts/install-docker.sh --asset-dir /path/to/your/assets --bind-ip 0.0.0.0
./scripts/start-docker.sh --logs
```

**Native Linux / macOS (including Apple Silicon):**

```bash
./scripts/install.sh --install-deps
./scripts/start.sh
```

All start scripts display the retro colored ASCII Depot wordmark (disable with `--no-banner` / `-NoBanner`, `DEPOT_NO_BANNER=1`, or `NO_COLOR=1`).

The asset directory is mounted strictly read-only (`:ro`) while `/data` stays on local host SSD storage. See [Cross-Platform Development & Deployment](docs/CROSS_PLATFORM_DEPLOYMENT.md) for install script flags, optional dev hot-reload Compose (`docker/docker-compose.dev.yml`), NAS mount safeguards, remote LAN inference, and verified multi-OS CI results.

### First Login & Connecting Your Library

- **Username:** `admin`
- **Password:** value of `DEPOT_ADMIN_PASSWORD` in `.env` (default in `.env.example`: `depot-admin-change-me`)

Change the default password immediately via your profile menu (**Change Password**), then open **Storage → Add Library Connection** to connect your asset folder, run a **Dry-Run Discovery** preview, and start your first **Rescan** and **Enrich** jobs.

## Repository Structure

```text
depot/
├── backend/
│   ├── app/
│   │   ├── api/            # FastAPI REST routers (auth, libraries, assets, downloads, media, org, admin)
│   │   ├── core/           # path_guard.py, security.py, logging.py
│   │   ├── mcp_server/     # Authenticated MCP stdio server for AI agents
│   │   ├── models/         # SQLAlchemy 2.0 ORM models
│   │   └── services/       # discovery, indexer, shortcuts, descriptors, enrichment, archives, search, jobs
│   ├── alembic/            # Database migrations + FTS5 virtual table
│   ├── run_server.py       # Supervised launcher with live LAN/localhost bind reload
│   └── tests/              # Automated pytest suite
├── frontend/               # React + TypeScript + Vite dark obsidian UI (self-hosted fonts)
├── scripts/                # PowerShell (Windows) + Bash (Linux/macOS) setup, dev, prod, backup, restore & update scripts
├── docker/                 # Production & dev Dockerfile, Compose stacks & entrypoint.sh
├── docs/                   # Architecture, Windows & Cross-Platform Deployment, Admin Guide, API, Roadmap
└── .github/workflows/      # Multi-OS CI (Ubuntu/Windows/macOS + Docker smoke) & GHCR release workflow
```

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Windows Deployment Guide](docs/WINDOWS_DEPLOYMENT.md)
- [Cross-Platform Development & Deployment](docs/CROSS_PLATFORM_DEPLOYMENT.md)
- [Administrator Guide](docs/ADMIN_GUIDE.md)
- [Local AI setup and model roles](docs/ADMIN_GUIDE.md#local-ai-servers)
- [REST API & MCP Reference](docs/API.md)
- [Development Status](docs/DEVELOPMENT_STATUS.md)
- [M9 Release Evidence](docs/RELEASE_EVIDENCE.md)
- [Security Policy](SECURITY.md)
- [Contributing](CONTRIBUTING.md)
- [Roadmap](docs/ROADMAP.md)
- Interactive OpenAPI docs: `http://127.0.0.1:8000/api/docs`

## Running Tests

```bash
cd backend
pytest tests -v
```

## License

Released under the [MIT License](LICENSE).
