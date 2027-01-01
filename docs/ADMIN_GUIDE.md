# Administrator Guide

## Managing Storage & Libraries

Navigate to **Storage** in the top navigation bar (Administrator role required).

### Adding a New Library

Choose **Add Library**, select a folder and review the connection. When an All Assets root contains an existing library, the review names the managed child and saves its relative path as an exclusion. **Save only** registers the connection. **Save and scan** also queues its first scan.

To connect a folder inside an existing library, first exclude that folder through the parent's discovery policy. Disabling a connection retains its reservation. Moving or removing a child leaves the parent's saved exclusion in place. Review exclusions before intentionally expanding the parent.

### Validating Discovery (Dry-Run)
Run **More → Dry-Run Discovery** before scanning a newly connected library. It performs a fast read-only pass and displays:
- Total discovered assets and detected versions
- Category and package format breakdown
- Marketplace links found (and suspected dead links)
- Local preview images and UE descriptors detected
- Sample asset mappings so you can verify how folders are interpreted

### Scanning & Enrichment

Generate derivatives for audio audition and enable the optional video proxy for motion previews. Existing full-length cached media needs regeneration for preview-only playback. **Play original file** is a separate action for people with preview and download rights.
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

## Asset Covers

On a physical asset page, select **Cover Image** to choose a catalog preview or upload a PNG, JPEG, or WebP. **Find ZIP Artwork** checks a standalone ZIP for named cover images and screenshots. It adds an eligible image to the picker for review. Depot keeps the original previews and stores cover images in its local cache. **Restore Automatic Cover** clears the manual choice.

## Find Sources Online

Open **Find Online** on an asset page. Edit the proposed terms, choose a website, and review the query. The dialog shows exactly what Brave receives when you select **Open Brave**. Source restrictions are checked again before opening Brave. An admin can save a confirmed URL and a short summary under **Sources**. Selecting **Use this summary as the asset description** makes it searchable. Use **Cover Image** to upload artwork your team can reuse.

Open **Enrichment Center** from Administration or **Review sources** from an item. Use the filters to find suggestions, conflicts, stale references, or missing local metadata. Compare proposed fields with current values and select which changes to apply. A batch previews up to 25 item decisions and reports each result with an undo option. Active provider operations require separate admission, so update currency displays as unknown.

## Local AI Servers

Depot can use Ollama or LM Studio on the Depot machine or on a workstation on your local network. The AI server runs the models, and Depot stores the search data and review suggestions in its catalog. You can skip AI setup and still browse, search by keyword, and download assets. Local AI is configured independently of external marketplace enrichment.

### Choose the features you want

An embedding is a set of numbers that represents the meaning of text or the appearance of an image. Depot compares embeddings to rank similar results. A vision model produces descriptions and other words people can read and review.

| Model field | What it does | Where to use the result |
| --- | --- | --- |
| **Text Embedding Model** | Represents catalog text and typed queries. A search for “weathered stone wall” can surface a pack called “aged masonry.” | In **Library**, choose **Semantic** to search by meaning or **Hybrid** to combine meaning and keyword matches. |
| **Image Embedding Model** | Represents the appearance of a cached asset preview. | Use **Search by Image** in the **Library** to find similar previews from a reference image. |
| **Vision Model** | Reads a cached asset preview and proposes descriptions, tags, or categories. | Review proposals under **Admin → Issue Center → Pending AI Suggestions**. |

A server needs one compatible model for each feature you want it to provide. You can assign one or more model roles to the same server or split the work across several servers. If a model works for multiple operations through the provider's API, you can assign it to each matching role. A model that can describe a picture may lack the image embedding operation needed to compare previews.

### Connect a server and process a library

1. Start Ollama or LM Studio with the models you want to use. In setup or **Admin → AI & Models**, enter the server URL as seen from the Depot server. Use the workstation's LAN address if it runs on a different machine. See [remote LAN setup](CROSS_PLATFORM_DEPLOYMENT.md#using-macos-apple-silicon-as-a-remote-ai-inference-host).
2. Select **Test & Find Models**, choose or enter a model name for each feature, and save. Discovery lists the models the server reports. Use **Test Connection & Models** on the saved server to check its assigned operations.
3. In **Library Processing Policy & Coverage**, choose **Manual** to queue analysis yourself or **Automatic** to let Depot process eligible assets as queue capacity becomes available. Libraries start **Off**. Assets inherit the library setting unless source rights or license restrictions exclude them.
4. For manual library processing, choose the library under **Analyze a Library** and click **Queue AI Analysis**. When jobs complete, check text search, visual search, and vision coverage separately. Image embeddings and vision analysis require an eligible cached preview.
5. Enable **Send search terms to model** for the libraries where Hybrid or Semantic text search is appropriate. Select an authorized scope in Library or the agent tool. Keyword is the default, and exact filename searches use the local index. Disabling the checkbox keeps library analysis available.

**Processing Settings** controls when the host takes queued jobs, how many jobs it can run in parallel, and how long a request can run. **Immediate** is the default. A scheduled window follows UTC. For a **Manual only** host, queue the work and use **Run Queued Jobs** on that server.

If a model test fails, its reason appears on the server card. Use **Edit Model Settings** to change an assignment or increase the request timeout, then test again. The first request includes the time it takes the server to load the model from disk. After changing a model, queue manual library analysis again so jobs use the new assignment.

Depot sends permitted catalog metadata or prepared previews according to the operation and library policy. Root paths, private notes, and original library media stay out of AI requests. Use **Preview Payload** to inspect an example of the catalog text sent to the host.

### Search by image

Once **Visual search** coverage in **Admin → AI & Models** shows indexed previews, open **Library → Search by Image**. Choose a JPEG, PNG, or WebP up to 12 MB, select a library or **All libraries**, and click **Find Similar Assets**. Depot resizes the reference image and strips metadata before sending it to the model server. Results are ranked by visual similarity. Click a result to open the asset.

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
Choose an access mode during setup or under **Admin → Users & Roles** and apply it there.

- **Team (Sign-In)** requires an account to browse and use Depot. Administrators manage settings and libraries.
- **Open Team (No Sign-In)** lets visitors browse, download permitted assets, and create or edit shared team and project collections. Visitors can change collection details and add or remove visible items. Admin, personal collections, favorites, Smart Collection settings, and deleting an entire collection require sign-in.
- **Solo Local** lets the host use and manage Depot without signing in through a direct loopback URL such as `http://127.0.0.1:8000`. LAN connections and requests with proxy headers require sign-in. Use a team mode for deployments served through a reverse proxy.
- **Read-Only Visitors** lets visitors browse, download permitted assets, and open shared collections. Editing and administration require sign-in.

Existing deployments configured for legacy Open Admin show a warning in **Users & Roles**. Apply **Open Team** to keep office browsing and shared collection editing open while requiring administrators to sign in.

- **"New User" Sign-Up:** Toggle self-registration on the sign-in screen (new accounts always receive the standard `user` role).
- **API / MCP Tokens:** Signed-in users can generate personal Bearer API tokens via the profile menu for scripts or MCP clients.
- **Export:** Export the entire catalog anytime via **Admin → Export JSON / Export CSV**.

## Choose folders for an Automatic library

In Add Library or Setup, choose **Only selected** to include named branches and their future descendants. **All except unchecked** also includes future root folders and loose root files. Open a folder to browse its immediate children. **Select visible** applies to loaded entries. Managed children retain their own connections.

For an existing library, open **More → Automatic Discovery Policy**. The cached estimate uses the last scan. **Preview inventory** starts a cancellable review. Check hidden items, unmatched items and coverage gaps before applying. A changed inventory requires a fresh confirmation. **Previous policies** loads an earlier Automatic configuration for review. Narrowing preserves IDs, favorites and other curation, and blocks access to excluded source data immediately.

Folder selection requires schema `0015_library_scope`. Stop the service and perform the existing offline backup and migration procedure before deploying this build against an older catalog. Rollback requires a matching pre-upgrade catalog backup and server.

## Scanning a folder

On a connection's **More** menu choose **Scan a folder** and enter the folder relative to the connection root. Depot checks its saved scope before queuing it. Use a full scan to update groups that span folders. After an interruption, the job rechecks the committed inventory against the live source. A changed mount, policy or handler leaves unobserved rows available for review. Restore the intended mount and request a fresh scan to reconcile them.

New connections default to two scan readers. The default derivative worker limit is one. Existing connection settings continue to control their individual reader counts.

## Working with library sets

Under **Storage & Libraries**, choose **Create library set** to combine locations into one browsable view. Choose existing connections or add new server locations. Review the ordered members and proposed exclusions before saving. Existing connections keep their IDs and schedules. New enabled locations queue a scan when saved.

A private set is visible to its owner. Sharing with signed-in team members allows each person to browse the members they can already search. Open a saved set to check each visible member's health, retry an interrupted scan, relocate a connection or remove it from the view. Removing membership preserves the physical connection and its curation.

Library sets require schema `0016_library_sets`. Use the existing offline migration and backup procedure before deploying this build against an earlier catalog.

## Network & LAN
Under **Admin → Network & LAN**:
- **Expose to Network (LAN):** Toggle live binding between `127.0.0.1` and `0.0.0.0` (when running via `backend/run_server.py` or `scripts/start.ps1`).
- **Server Port:** Change the HTTP server port live using quick presets or a custom port, with pre-bind port-availability validation before restarting and automatic browser redirect.
- **Detected LAN URLs & Firewall:** Copy detected LAN access URLs and the Windows Defender Firewall inbound rule command (`scripts/allow-lan-firewall.ps1`).
