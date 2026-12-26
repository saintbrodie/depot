# Administrator Guide

## Managing Storage & Libraries

Navigate to **Storage** in the top navigation bar (Administrator role required).

### Adding a New Library
Click **Add Library Connection** to register local folders, mapped drives, or UNC network shares (for example, Unreal Engine packs, Textures, Fonts, B-Roll, SFX, or 3D libraries). All library connections enforce `read_only` access mode.

### Validating Discovery (Dry-Run)
Run **More → Dry-Run Discovery** before scanning a newly connected library. It performs a fast read-only pass and displays:
- Total discovered assets and detected versions
- Category and package format breakdown
- Marketplace links found (and suspected dead links)
- Local preview images and UE descriptors detected
- Sample asset mappings so you can verify how folders are interpreted

### Scanning & Enrichment
- **Rescan** runs an incremental scan that only indexes new or modified files without destructive pruning of unseen items.
- **Offline-by-default external providers:** External marketplace enrichment (`DEPOT_ENRICH_ENABLED=false`, `DEPOT_EXTERNAL_PROVIDERS_ENABLED=false`) and local AI inference are disabled by default. Depot runs cleanly offline using local files, manifests (`product.json`, `README`, `LICENSE`, `.uplugin`/`.uproject`), and local shortcut URLs (`.url`/`.webloc`) without outbound requests.
- **Enrich** (when explicitly enabled) fetches publicly available previews, descriptions, publishers, and tags for un-enriched assets.
- Use **More → Full Reindex (Force)** when you want to re-inspect the entire library.
- Active job progress is shown inline on the Storage page and in the global job banner elsewhere.

### Backup & Restore
Use `scripts/backup.ps1` / `scripts/restore.ps1` (Windows) or `scripts/backup.sh` / `scripts/restore.sh` (Linux/macOS). Backups use SQLite's WAL-safe online `.backup()` API and verify `PRAGMA integrity_check` and `PRAGMA foreign_key_check`. Restore to a new stopped destination on local storage. The command holds the catalog lock through publication and refuses existing databases or sidecars. Keep the previous catalog and its WAL together until the replacement is verified.

Set `DEPOT_DATABASE_URL` to the reviewed absolute SQLite path for the backup or restore. Store the deployment configuration and credentials separately in restricted storage. Keep the application version and its matching catalog backup together for rollback.

### Relocating a Library (Drive Letter or Server Change)
When moving shares or switching from a mapped drive letter to a UNC path:
1. Open **Storage → More → Relocate Root Path** on the library.
2. Enter the new root path (and optional UNC path).
3. Click **Verify & Preview Reconciliation** to inspect matched, missing, and new asset paths.
4. Click **Apply Relocation**.

All asset UUIDs, tags, collections, cached previews, favorites, internal notes, and download history are preserved in full.

## Offline Handling

Discovery evaluates availability only within the selected library. An interrupted scan, unreadable folder, timeout, or cancelled job leaves unseen assets and versions in their existing state. The scan result records coverage, and relocation requires complete verification before the root changes.

If the library cannot be reached before scanning, Depot can show it and its existing assets as offline. Run a scan when the source is reachable to verify availability again.

## Photography pilot

1. In **Storage & Libraries**, add a selected directory as **Photography & Images**. Choose **Mixed Assets** when the selected directory also contains Unreal packages.
2. Preview discovery before running a full scan. The report lists proposed photo relationships and the evidence behind them. Previewing the scan leaves the catalog and review queue unchanged.
3. In **Library**, filter by **Photography** or **RAW**. Confirmed camera JPEG and RAW originals share a card, with XMP sidecars listed in the photograph details. Finished edits keep separate cards and can link back to the original.
4. Use the **Photograph** panel to favorite, tag, or add the original group to a collection. The file controls apply to the selected original, sidecar, or edit. Each download names the selected file.
5. In **Admin → Photo Review**, inspect the suggested file and original, then approve or reject the relationship. Unchanged scans retain the decision. Material changes in the evidence require another review.

Photo metadata is read locally. Depot serves size-limited WebP derivatives and omits EXIF and GPS data from those derivatives. A supported embedded RAW preview or an authorized camera JPEG can provide the display image. A missing decoder still allows cataloging and authorized original downloads. RAW sensor development is outside the pilot.

## Metadata Enrichment & Overrides
- Depot fetches publicly available metadata from Fab, Legacy UE Marketplace, and general store OpenGraph/JSON-LD tags with per-domain rate limiting.
- Depot can also extract embedded `.uasset` 3D thumbnail renders locally (read-only) when no store listing exists.
- Depot never attempts to bypass login walls, CAPTCHAs, or anti-bot protections. Restricted listings are marked `blocked` cleanly.
- Fields manually edited by an administrator are added to `manual_override_fields` and protected from being overwritten by future rescans or enrichment runs.

## Cleanup & Taxonomy
Under **Admin → Cleanup & Taxonomy**:
- **Publishers:** Automatically surfaces near-duplicate publisher variants (e.g., `Studio` and `Studio, LLC`) for one-click merging, or manually select/rename publishers across the catalog.
- **Tags:** Filter, rename, merge, or delete tags while syncing the FTS5 search index automatically.
- **Categories:** Add custom categories or remove non-system categories.

## Issue Center
Under **Admin → Issue Center**, broken or blocked marketplace links include **Re-check** and **Edit URL** actions so administrators can repair links without touching source files.

## Archive Cache & Concurrency
When users download extracted asset folders, Depot generates a ZIP inside `<DEPOT_DATA_DIR>/archive_cache/` (never inside the source directory). Configure maximum cache size (`archive_cache_max_gb`), compression level (`archive_compression_level`), and simultaneous compression limit (`max_concurrent_compressions`) under **Admin → Cache & Settings**. LRU cleanup runs automatically after cache writes, or clear immediately with **Clear Cache** on the Overview tab.

## Users & Access Policies
Under **Admin → Users & Roles**:
- **Require Login:** Require account sign-in or enable **No-Login Mode** for frictionless internal LAN browsing.
- **No-Login Visitor Access:**
  - **Read-Only Visitors (default):** Visitors can browse, search, copy paths, and download assets without signing in, while editing, collections, storage, and backend settings remain hidden behind the admin password (`Admin Sign-In` in the topbar).
  - **Open Admin (Solo):** Optional single-user convenience mode where visitors open straight into full Admin. Switching from Open Admin back to Read-Only Visitors keeps your current browser unlocked automatically via a session cookie.
- **"New User" Sign-Up:** Toggle self-registration on the sign-in screen (new accounts always receive the standard `user` role).
- **API / MCP Tokens:** Signed-in users can generate personal Bearer API tokens via the profile menu for scripts or MCP clients.
- **Export:** Export the entire catalog anytime via **Admin → Export JSON / Export CSV**.

## Network & LAN
Under **Admin → Network & LAN**:
- **Expose to Network (LAN):** Toggle live binding between `127.0.0.1` and `0.0.0.0` (when running via `backend/run_server.py` or `scripts/start.ps1`).
- **Server Port:** Change the HTTP server port live using quick presets or a custom port, with pre-bind port-availability validation before restarting and automatic browser redirect.
- **Detected LAN URLs & Firewall:** Copy detected LAN access URLs and the Windows Defender Firewall inbound rule command (`scripts/allow-lan-firewall.ps1`).
