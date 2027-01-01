# Cross-Platform Development & Deployment Guide

Depot maintains **one shared codebase** across four supported targets:

1. **Native Windows** (recommended local development workflow and native SMB/UNC host)
2. **Linux Docker & Docker Compose** (recommended production server deployment target)
3. **Native Linux** (direct Python/Node service without containers)
4. **Native macOS (including Apple Silicon)** (native Depot host and/or remote LAN Ollama/LM Studio inference host)

---

## Platform Support Matrix (Honest Verification Status)

Storage reviews compare resolved roots and host-detected mapped-drive aliases. A typed UNC value alone cannot establish that two paths refer to the same folder. For container mounts with separate paths to shared contents, check the mount configuration and supply explicit relative exclusions. Saved exclusions survive a disconnected child.

For Creative Library rehearsals, start with generated sources and local disposable application state. Verify a backup restore before upgrading. Use the pinned code with its matching pre-upgrade catalog if you roll back. Both the current code and mounted source configuration matter for the final target-host check. [Creative Library release evidence](RELEASE_EVIDENCE.md#c11--local-retrieval-agent-parity-and-deployment)

| Target | Status | Notes |
| --- | --- | --- |
| **Native Windows** (x64, Python 3.12, Node 20/22) | **Verified locally & in CI** | Verified locally on Windows 11 and in GitHub Actions run [`51857620956`](https://github.com/saintbrodie/depot/actions/runs/51857620956) (`windows-latest`: **164 passed, 0 failed, 0 skipped** in `9m 11s`). |
| **Linux Docker & Compose** (`linux/amd64`, `linux/arm64`) | **CI-verified** | Multi-stage `docker/Dockerfile` (FFmpeg/ffprobe, p7zip, Pillow libs, non-root `depot`, `HEALTHCHECK`, graceful `SIGTERM`), `docker/docker-compose.yml` (offline-by-default: `DEPOT_ENRICH_ENABLED=false`, `DEPOT_EXTERNAL_PROVIDERS_ENABLED=false`), `docker/docker-compose.dev.yml`, and `docker/entrypoint.sh`. Passed `Docker Build & Container Smoke Test` in run [`51859239696`](https://github.com/saintbrodie/depot/actions/runs/51859239696) (`1m 25s`): Compose config validation, fresh container init, `ffmpeg`/`ffprobe`/`7z` present, read-only mount scan, WebP thumbnail + WAV waveform/audio derivatives, restart persistence, unchanged source SHA-256, and `baseline_0001.sql` → registered schema head (`0012_item_search`) upgrade. |
| **Native Linux** | **CI-verified** | POSIX shell scripts (`scripts/*.sh`, LF-enforced via `.gitattributes`) passed `bash -n` and `ubuntu-latest` pytest in run [`51857620956`](https://github.com/saintbrodie/depot/actions/runs/51857620956) (**164 passed, 0 failed, 0 skipped** in `7m 48s`). |
| **Native macOS (Apple Silicon)** | **CI-verified** | Homebrew `/opt/homebrew/bin` auto-detection, Blender app bundle detection, POSIX scripts (`bash -n`), and `macos-latest` (`arm64`) pytest passed in run [`51857620956`](https://github.com/saintbrodie/depot/actions/runs/51857620956) (**164 passed, 0 failed, 0 skipped** in `13m 25s`). |
| **Remote LAN inference (macOS/Windows → Linux Depot)** | **Verified with provider doubles; live multi-host pending** | Automated tests verify independent Ollama & LM Studio LAN hosts, schedules, concurrency limits, and offline fallback. Live multi-host LAN inference quality remains a separate release check. |
| **Live external MisoMaker client** | **Unverified** | Generic stdio/HTTP MCP clients are verified; real external MisoMaker integration testing remains pending. |

---

## One-Command Install Scripts

All three installers are **idempotent**, **never overwrite an existing `.env`** (Docker supports explicit `--reconfigure` with timestamped backup), generate a strong random `DEPOT_SECRET_KEY`, and leave source asset libraries strictly read-only:

| Script | Target | Key Flags |
| --- | --- | --- |
| [`scripts/install.ps1`](../scripts/install.ps1) | Native Windows (PowerShell 5.1+ / 7+) | `-BindHost`, `-Port`, `-ExposeLan`, `-DataDir`, `-AdminUsername`, `-AdminPassword`, `-SkipBuild`, `-InstallOptionalTools` (`winget`), `-NonInteractive` |
| [`scripts/install-docker.sh`](../scripts/install-docker.sh) | Linux Docker home server | `--asset-dir`, `--data-volume`, `--bind-ip`, `--port`, `--admin-username`, `--admin-password`, `--approved-inference-hosts`, `--image`, `--pull`, `--no-start`, `--reconfigure`, `--non-interactive` |
| [`scripts/install.sh`](../scripts/install.sh) | Native Linux & macOS (Apple Silicon) | `--host`, `--port`, `--expose-lan`, `--data-dir`, `--admin-username`, `--admin-password`, `--skip-build`, `--install-deps` (Homebrew / `apt` / `dnf` / `pacman`), `--non-interactive` |

`scripts/install-docker.sh` also refuses to place a bind-mounted `/data` directory inside `--asset-dir`, ensuring SQLite always stays on local host SSD storage.

## Unified Start Scripts (with Colored ASCII Wordmark)

Every launcher displays the shaded orange-and-white retro ASCII Depot wordmark (`scripts/banner.ps1` and `scripts/banner.sh`). Pass `-NoBanner` / `--no-banner`, set `DEPOT_NO_BANNER=1` to hide the banner, or set `NO_COLOR=1` to disable ANSI color codes:

| Script | Target | Key Options |
| --- | --- | --- |
| [`scripts/start.ps1`](../scripts/start.ps1) | Native Windows | `-Dev`, `-BindHost`, `-Port`, `-ExposeLan`, `-RebuildFrontend`, `-Open`, `-NoBanner` |
| [`scripts/start-docker.sh`](../scripts/start-docker.sh) | Linux Docker home server | `--dev`, `--build`, `--pull`, `--logs`, `--restart`, `--stop`, `--status`, `--no-banner` |
| [`scripts/start.sh`](../scripts/start.sh) | Native Linux & macOS (Apple Silicon) | `--dev`, `--host`, `--port`, `--expose-lan`, `--rebuild-frontend`, `--no-banner` |

Existing dev helper scripts (`dev.ps1`, `dev.sh`) also display the same banner automatically.

---

## Recommended Workflow: Windows Dev → Linux Docker Server

1. Develop and test locally on **Native Windows** using `.\scripts\dev.ps1` and `pytest tests -v -ra` against disposable test data.
2. Push feature branches to GitHub so CI runs the **Ubuntu / Windows / macOS** matrix plus the **Docker build & smoke test** (including fresh container init, read-only mount scan, preview generation, restart recovery, and upgrading an existing `0001_initial_schema` database to head).
3. Tag a release (`vX.Y.Z`) to build/publish multi-arch (`linux/amd64`, `linux/arm64`) images via [`.github/workflows/release-container.yml`](../.github/workflows/release-container.yml) (or build on the server directly with `docker compose`).
4. On the Linux Docker server, take a backup first, pull/build the release, and bring the stack up with `docker compose -f docker/docker-compose.yml up -d`.

---

## Target 1: Native Windows

See [WINDOWS_DEPLOYMENT.md](WINDOWS_DEPLOYMENT.md) for full Windows setup, LAN firewall (`scripts/allow-lan-firewall.ps1`), and SMB/UNC guidance.

---

## Target 2: Linux Docker & Docker Compose

### Storage Architecture (CRITICAL)

- **Local host SSD/NVMe for `/data`:** SQLite WAL (`depot.db`), WebP thumbnails, derivative proxies, ZIP export caches, and logs MUST live on the Docker host's local filesystem or a local named volume (`depot-data`). **Never place SQLite databases on SMB/NFS shares.**
- **Read-only asset mounts (`:ro`):** Mount every source asset library strictly read-only. Multiple independent libraries can be mounted under separate paths (e.g. `/assets/primary:ro`, `/assets/secondary:ro`).
- The Depot container can run on a CPU. Connect to a remote Ollama or LM Studio workstation under **Admin → AI & Models**. Use `DEPOT_APPROVED_INFERENCE_HOSTS` for approved hostnames.

### Production Quick Start

Recommended (interactive/scripted):

```bash
./scripts/install-docker.sh --asset-dir /mnt/assets/primary --bind-ip 0.0.0.0
```

Manual equivalent:

```bash
cp .env.example .env
# Edit .env: set strong DEPOT_SECRET_KEY, DEPOT_ADMIN_PASSWORD,
# DEPOT_ASSET_PRIMARY_PATH, and optionally DEPOT_BIND_IP=0.0.0.0 for LAN.

docker compose -f docker/docker-compose.yml up -d --build
docker compose -f docker/docker-compose.yml ps
```

Key environment variables (see [`.env.example`](../.env.example)):

| Variable | Default | Purpose |
| --- | --- | --- |
| `DEPOT_BIND_IP` | `127.0.0.1` | Host interface binding (`0.0.0.0` for LAN access). |
| `DEPOT_PORT` | `8000` | HTTP port inside and outside the container. |
| `DEPOT_ASSET_PRIMARY_PATH` | `/mnt/assets/primary` | Host path mounted at `/assets/primary:ro`. |
| `DEPOT_DATA_VOLUME` | `depot-data` | Named volume or host SSD directory for `/data`. |
| `DEPOT_DERIVATIVE_CACHE_MAX_MIB` | `512` | Max derivative preview/proxy cache size (MiB). |
| `DEPOT_ARCHIVE_CACHE_MAX_GB` | `20` | Max on-demand ZIP archive cache size (GiB). |
| `DEPOT_ZIP_EXPORT_CACHE_MIB` | `512` | Max private selective ZIP export cache size (MiB). |
| `DEPOT_VIDEO_PROXY_ENABLED` | `false` | Enable opt-in H.264 MP4 preview proxies via FFmpeg. |
| `DEPOT_PROXY_HEADERS` | `false` | Set `true` behind a trusted Caddy/Nginx/Traefik proxy. |
| `DEPOT_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Trusted reverse proxy IP(s). |
| `DEPOT_APPROVED_INFERENCE_HOSTS` | *(empty)* | Extra approved LAN hostnames/IPs for Ollama/LM Studio. |

### Optional Development Compose Stack

`docker/docker-compose.dev.yml` provides a separate hot-reload stack (`uvicorn --reload` + Vite HMR on port `5173`) with an isolated `depot-dev-data` volume so the production container is never compromised:

```bash
docker compose -f docker/docker-compose.dev.yml up
```

### Mounting NAS Shares (SMB / NFS) on Linux

Mount shares on the **Linux host** first (e.g. via `/etc/fstab` with `ro,nofail,_netdev`) and bind-mount the mountpoint into Docker as `:ro`.

- **SMB/CIFS example (`/etc/fstab`):**
  ```text
  //nas.local/CreativeAssets /mnt/assets/primary cifs ro,credentials=/etc/samba/depot.creds,uid=1000,gid=1000,iocharset=utf8,_netdev,nofail 0 0
  ```
- **NFS example (`/etc/fstab`):**
  ```text
  nas.local:/volume1/CreativeAssets /mnt/assets/primary nfs ro,hard,intr,_netdev,nofail 0 0
  ```

### Disconnected / Empty Mountpoint Protection

If a NAS share unmounts cleanly on Linux, the mountpoint directory (`/mnt/assets/primary`) still exists locally — as an **empty directory**. Depot defends against marking assets missing in two layers:

1. **Automatic `empty_mount_guard`:** If a library already has active (non-demo, non-missing) catalog records and a scan or relocation sees `entry_count == 0`, Depot refuses to reconcile missing assets, sets `health_status = "offline"`, preserves all records with `availability_status = "offline"`, and logs `empty_mount_guard`. (Only explicit `allow_empty_root: true` overrides this guard for an intentionally wiped library.)
2. **Optional `mount_sentinel`:** In a library's `discovery_config`, set `"mount_sentinel": ".depot-mount-ok"` (a read-only file existing only inside the mounted share). If that file disappears, `test` and `scan` immediately report `offline`.

### Reverse Proxy Examples

Set `DEPOT_BIND_IP=127.0.0.1`, `DEPOT_PROXY_HEADERS=true`, `DEPOT_FORWARDED_ALLOW_IPS=127.0.0.1`, and `DEPOT_COOKIE_SECURE=true` when terminating TLS at a reverse proxy.

**Caddy:**
```caddy
depot.internal {
    reverse_proxy 127.0.0.1:8000
}
```

**Nginx:**
```nginx
server {
    listen 443 ssl;
    server_name depot.internal;
    client_max_body_size 0;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
    }
}
```

---

## Target 3: Native Linux

```bash
# Optional system dependencies (Debian/Ubuntu)
sudo apt-get update && sudo apt-get install -y python3.12 python3.12-venv nodejs npm ffmpeg p7zip-full

# Setup, initialize DB, and run
./scripts/setup.sh
cp .env.example .env
./scripts/init-db.sh

# Development (FastAPI --reload + Vite HMR)
./scripts/dev.sh

# Production (builds frontend if missing, runs Alembic upgrade head, starts run_server.py)
./scripts/start.sh --rebuild-frontend
```

Pass `--expose-lan` or `--port <port>` to `./scripts/start.sh` as needed.

### Backup, Restore & Update

```bash
./scripts/backup.sh                  # Consistent SQLite .backup() (WAL-safe)
DEPOT_DATABASE_URL=sqlite:////var/lib/depot-restore/depot.db ./scripts/restore.sh backups/depot_YYYYMMDD_HHMMSS.db
./scripts/update.sh                  # Backup-first deps + frontend rebuild + Alembic upgrade
```

---

## Target 4: Native macOS (including Apple Silicon)

```bash
# Install prerequisites via Homebrew (Apple Silicon uses /opt/homebrew/bin)
brew install python@3.12 node ffmpeg sevenzip

./scripts/setup.sh
cp .env.example .env
./scripts/init-db.sh
./scripts/dev.sh        # or ./scripts/start.sh --rebuild-frontend
```

Depot automatically detects Homebrew tools in `/opt/homebrew/bin` (`ffmpeg`, `ffprobe`, `7zz`, `7z`) and `/Applications/Blender.app/Contents/MacOS/Blender` without requiring PowerShell or hardcoded Windows paths.

### Using macOS (Apple Silicon) as a Remote AI Inference Host

1. Run **Ollama** (`brew install ollama && ollama serve`) or **LM Studio** on your Mac Studio / MacBook Pro, bound to the LAN interface (e.g. `OLLAMA_HOST=0.0.0.0:11434`). Restrict access to your LAN via the macOS firewall or VPN.
2. On the Linux Docker (or Windows) Depot server, add the Mac's LAN IP or hostname to `DEPOT_APPROVED_INFERENCE_HOSTS` if using a hostname (RFC1918 LAN IPs like `192.168.x.x` and `10.x.x.x` are permitted by default).
3. In **Admin → AI & Models**, add the server and assign the models you want it to run. **Processing Settings** contains the schedule and parallel job limit. See [Local AI setup and model roles](ADMIN_GUIDE.md#local-ai-servers).
4. You can run a **macOS Ollama** host for embeddings and a **Windows LM Studio** host for vision simultaneously. If either workstation sleeps or goes offline, Depot keyword browsing, search, hybrid fallback, and ordinary downloads continue normally.

---

## Cross-OS Filesystem & Library Relocation

- **Per-library case sensitivity:** Depot does **not** infer source case sensitivity solely from the host OS. When testing or relocating a library, Depot probes the actual mount read-only (`probe_filesystem_case_sensitivity`). You can also pin `"case_sensitive": true` or `false` inside a library's `discovery_config`.
- **SQLite performance preserved:** Restricted-alias checks always probe lowercase B-Tree indexes (`ix_assets_lib_rel_lower`, `ix_asset_versions_asset_rel_lower`) and apply exact-case refinement per library.
- **Unicode & symlinks:** Unicode filenames are preserved verbatim across discovery, FTS5, and display paths. Symlinks and Windows reparse points/junctions are excluded and cannot escape a library root.
- **Display paths:** POSIX roots (`/mnt/assets`, `/assets/primary`, `/Volumes/Studio`) render with `/`; Windows drive and UNC roots render with `\`.
- **Migrating a library across Windows ↔ Linux ↔ macOS:**
  1. Take a consistent backup (`backup.ps1` / `scripts/backup.sh`).
  2. Copy `depot.db` (and optionally `thumbnails/`) into the new host's local `DEPOT_DATA_DIR`.
  3. Start Depot so Alembic verifies/upgrades the schema to head (`0008_catalog_performance`).
  4. Use **Storage → Relocate Library** to preview and apply the new root path (e.g. `X:\Studio\Mix` → `/assets/primary`). Stale Windows `unc_path` values are cleared automatically when relocating to a POSIX root unless you supply a new UNC path.
  5. All stable `Asset.id` values, tags, collections, favorites, notes, relationships, and manual overrides are preserved.

---

## Versioned Releases, Upgrades, Rollbacks & GHCR Publishing

- **Version tags:** Push a semver tag (`git tag v0.2.0 && git push origin v0.2.0`) to trigger [`.github/workflows/release-container.yml`](../.github/workflows/release-container.yml), which builds multi-arch `linux/amd64` and `linux/arm64` images and publishes them to `ghcr.io/<owner>/<repo>:<version>`.
- **Docker upgrade:**
  ```bash
  docker exec depot python -c "import sqlite3; s=sqlite3.connect('/data/depot.db'); d=sqlite3.connect('/data/pre_upgrade.db'); s.backup(d); d.close(); s.close()"
  docker compose -f docker/docker-compose.yml pull   # or --build
  docker compose -f docker/docker-compose.yml up -d
  ```
- **Rollback** — stop the container and restore `pre_upgrade.db` into a new empty local data directory. Keep the current database and its sidecars together. Set Compose to the restored data directory and the matching pinned image, then start the container and verify the restored catalog.

Folder selection introduced schema `0015_library_scope`. Multi-location views advance the catalog to `0016_library_sets`. A stopped-service offline upgrade is required for older catalogs. The startup fence rejects unsupported revisions, including on a downgrade. Keep every physical source mount read-only. Real SMB, container and second-OS validation are independent deployment checks.
