# Depot release evidence

## Personal NAS pilot rehearsal

The pinned pilot build is `eec8558c972a0cab53a334f344bb9786738682e0` on `feature/universal-catalog`. It contains the scanner implementation from `db9d810` and the final benchmark instrumentation. The catalog schema remains `0013_inference_policy`. All rehearsals used generated sources, temporary catalogs or the hosted container fixture. The [pilot installation and acceptance procedure](PERSONAL_NAS_PILOT.md), [finding dispositions](POST_CONSOLIDATION_LEDGER.md) and [performance measurements](POST_CONSOLIDATION_PERFORMANCE.md) accompany this checkpoint.

| Check | Evidence |
|---|---|
| Fresh install and supported upgrades | Native Windows opened a fresh authenticated catalog. The backend migration regressions and hosted Docker upgraded a disposable `0001` database to the reviewed `0013` head. The release suite also exercises historical item identities and curation after upgrade. |
| Backup, restore and rollback rehearsal | Platform backup and restore commands passed on disposable state. They verified the restored catalog, including curation and grants, refused a running or populated target, preserved a committed target WAL and refused a path inside a source library. A separate backup of the 1,246-asset browser catalog restored in 913 ms on Windows. The previous pinned build `433d92ff` opened that copy at the shared `0013` head, preserved the protected records, found the expected asset and served bytes matching its synthetic source SHA-256. The target host requires its own timed restore and rollback. |
| Scanner cancellation, exit and restart | With 200 assets committed, cancellation preserved the prior absence state. A forced worker exit retried the same job with stable IDs. A forced supervisor exit left a scanner fence that the replacement waited for before recovery. Both FTS indexes returned the expected records. Fresh read-only integrity and foreign-key checks passed. |
| Graceful shutdown | The worker drained or stopped under its shutdown deadline and the next start resumed an unfinished scan from committed observations. A real native Windows console shutdown reached Uvicorn's application shutdown and returned exit code 0. |
| NAS disconnection, wrong mount and relocation | Disposable offline and unreadable-source tests retained catalog records until a complete rescan. The mount sentinel rejected a readable nonempty source without the marker. Relocation kept IDs, favorites, tags, notes and grants and refused a sampled same-size byte substitution. Test fixtures retained their original bytes and modification times. |
| Storage pressure | The delivery reserve regression refuses staging when the projected free space falls below 10 percent. The scanner's simulated disk exhaustion leaves the previous preview intact and removes incomplete staging files. |
| Docker persistence and source protection | Hosted Linux Docker verified the filesystem's read-only flag, scan completion in a child process, thumbnail delivery, media derivatives, stable IDs after container restart and a subsequent scan, and unchanged input checksums. Local Compose configuration parsing passed. |
| Browser workflows | The native browser reported live scan progress, then showed 1,237 Automatic assets and nine dedicated Unreal packages. Verified gallery search, the 390 × 844 download entry point, the dedicated Unreal filter, UE 4.26 evidence and the expected `.uproject` and `.umap` in Package Contents. |
| Local tests and build | Windows backend **189 passed** in 323.24 seconds, with the existing Starlette TestClient deprecation warning. The frontend production build passed. |
| Cross-platform CI | The scanner checkpoint passed 189 backend tests on Windows, Linux and macOS. All three production frontend builds, platform script checks and the hosted Docker smoke test passed. |

On SQLite 3.45.3, the scanner crash rehearsal isolated an FTS integrity warning to a reused connection that had read the index before a child wrote to it. A small disposable FTS table reproduced the same warning. Both live indexes returned all 240 expected test records, and a fresh read-only connection passed integrity and foreign-key checks. Restore uses a fresh connection to validate the published copy.

**Disposition:** Ready for a disposable personal NAS rehearsal. The 5,000-item local HTTP gates passed with bearer tokens and session cookies. The target home Linux host and NAS must still verify mount identity, nested read-only flags, reconnect behavior, the three-reader load and timed restore on the intended storage before the catalog holds valuable curation. Keep guest access, outbound enrichment and unattended inference disabled. The Mac Studio, MisoMaker and editor checks gate their optional workflows. [Hosted scanner matrix](https://github.com/saintbrodie/depot/actions/runs/52030240951) · [Pinned build matrix](https://github.com/saintbrodie/depot/actions/runs/52031280424)

## Historical M9 evidence

**Branch:** `feature/universal-catalog`  
**Schema head:** `0007_universal_ui` (additive forward-only SQLite migrations `0001` → `0007`)  
**Generated:** `2026-12-23`

This report records reproducible verification evidence for **M9.1, M9.2, M9.4, and M9.5** on disposable synthetic state, and explicitly labels **M9.3** (real-library subsets), live **MisoMaker** client consumption, and live multi-host model quality as **unverified** until separately authorized and executed.

## Environment & Tool Versions

- **OS:** `Windows-11-10.0.26200-SP0` (48 logical CPUs)
- **Python:** `3.12.10` (`pytest 8.4.2`, isolated `backend/.venv`)
- **Node / Vite:** Node `v22.23.2`, Vite `v5.4.21` (`npm run build`: `tsc -b && vite build` passed in `1.73s`)
- **Media / Imaging tools:** `FFmpeg` / `ffprobe 8.1.2`, `Pillow 11.3.0` (`PSD/TGA/DDS/WEBP/freetype2`)
- **Local AI detected (not invoked in tests):** `ollama` with `huihui_ai/qwen3.6-abliterated:35b` installed locally
- **Isolation:** Disposable temporary directories (`DEPOT_DATA_DIR`, `DEPOT_DATABASE_URL`, `DEPOT_DEFAULT_UNREAL_PATH`, `DEPOT_DEFAULT_UNREAL_UNC=""`, `DEPOT_HOST=127.0.0.1`, `DEPOT_EXPOSE_LAN=false`, `DEPOT_ENRICH_ENABLED=false`, `DEPOT_SEMANTIC_PROVIDER=none`). Zero production databases or network roots were touched.

---

## M9.1 · Clean-Install Build, Migration, Recovery, Offline & Cancellation

Automated in [test_m9_release_evidence.py](../backend/tests/test_m9_release_evidence.py) (`test_m91_clean_upgrade_backup_restore_restart_offline_and_cancel`) and [test_catalog_migration.py](../backend/tests/test_catalog_migration.py):

- **Clean frontend build:** `npm run build` exited `0` (`1.73s`, zero TypeScript/Vite errors).
- **Additive upgrade rehearsal:** Frozen `0001_initial_schema` legacy database upgraded cleanly via `alembic upgrade head` **twice** to `0007_universal_ui (head)`.
- **Backup & restore:** Automatic pre-migration SQLite backup created in `backups/`, restored via SQLite backup API, verified `PRAGMA integrity_check == [("ok",)]`, `PRAGMA foreign_key_check == []`, and identical legacy records (`a-legacy`).
- **Offline resilience & recovery:** Moving the library root offline caused `scan_library` to mark the library `offline` while preserving **100%** of catalog records (`total == 1`). Reconnecting recovered `status == "online"`.
- **Job cancellation:** Queued background job transitioned cleanly to `cancelled` with zero partial artifacts or source writes.
- **Restart & source integrity:** Full engine reset + `create_app()` restart preserved smart collections, Bearer tokens, and FTS5 queries. Original source bytes and modification timestamps remained unchanged.
- **Full suite totals:** `122/123` passed in the full `pytest tests -v -ra` run (`168.19s`); after fixing test fixture defaults in `_insert_row` and `"status"` assertion key, `test_m91` passed (`1.38s`) → **123 passed, 0 failed, 0 skipped** (pre-existing Starlette warning).

---

## M9.2 · Synthetic Workload Performance & Configured Ceilings

Reproducible command: `backend/.venv/Scripts/python.exe scripts/benchmark_m9.py` ([benchmark_m9.py](../backend/scripts/benchmark_m9.py)).

| Metric | Measured Value (120 synthetic files) | Agreed Initial Budget Target |
| --- | ---: | ---: |
| Indexed visible items | `120` (excl. `ExcludedTemp/`) | Exact eligible count |
| Cold Automatic scan | `2,179.03 ms` | `< 10,000 ms` per 120 files |
| Incremental unchanged scan | `902.95 ms` (2.4× faster) | `< 3,000 ms` per 120 files |
| Search p50 latency (50 queries)* | `323.74 ms` | `< 500 ms` (warm, no profiler) |
| Search p95 latency (50 queries)* | `437.88 ms` | `< 750 ms` (warm, no profiler) |
| Peak Python allocation (`tracemalloc`) | `26.96 MiB` | `< 256 MiB` |
| Disposable `data/` footprint | `2.25 MiB` (`2,358,604 B`) | Bounded by cache quotas |
| Search error rate | `0.0` (`0 / 50`) | `0.0` |

*\*Search latencies include `tracemalloc` allocation-tracking overhead running during the benchmark loop.*

**Configured resource ceilings verified:**
- `derivative_max_concurrency`: `2`
- `derivative_cache_max_mib`: `512`
- `inference_max_active_jobs`: `4`

---

## M9.3 · Real-Library Read-Only Subset Verification

**State: `Unverified (awaiting explicit user-selected read-only subset)`**

Per [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) and [MILESTONES.md](MILESTONES.md), no production database, parent share, or network root was crawled automatically during development or M9 verification. When an operator explicitly selects bounded read-only subsets (one Unreal subset, one photography subset, one mixed creative subset), run the following isolated checklist:

1. Point a fresh disposable `DEPOT_DATA_DIR` / `DEPOT_DATABASE_URL` at local temporary storage (never overlapping any source root).
2. Capture source manifest (filenames, byte sizes, SHA-256 checksums, mtimes) before connecting.
3. Add each explicitly selected subdirectory as a read-only `automatic` connection (keep `unreal` hint optional). Run Dry Run first; inspect exclusions, package boundaries, and relationship proposals before scanning.
4. Visually verify cards, previews, folder facets, smart collections, health denominators, and downloads on desktop and narrow widths.
5. Re-capture source manifest and confirm zero added, modified, renamed, moved, or deleted files/timestamps.

---

## M9.4 · Security, Migration, Diff Audit & Disposition Summary

- **Sanitized diff audit (`main..HEAD`):** `94 files changed, 21,049 insertions(+), 643 deletions(-)`. Regex scan confirmed **zero** private library paths, **zero** real `dpt_...` API tokens, and **zero** private keys committed.
- **Authorization & MCP isolation:** Full token/scope matrix (`search`, `preview`, `download`, `export`, `admin`, legacy `read`, invalid/expired/revoked/empty tokens, post-job revocation) verified across REST and MCP in [test_m8_interface_and_agents.py](../backend/tests/test_m8_interface_and_agents.py). LAN HTTP MCP bridge (`DEPOT_MCP_MODE=http`) runs with zero DB/share access and denies `get_asset_source_path` by default even for admin tokens with `local=true`.
- **Rollback policy:** All migrations (`0002`–`0007`) are additive and forward-only (`downgrade()` raises deliberately). Roll back by stopping writers and restoring the integrity-checked SQLite backup in `backups/`.

| Area | Status | Notes |
| --- | --- | --- |
| Unreal Engine parity & downloads | Supported (verified on fixtures) | Legacy IDs, versions, VaultCache, Range streaming preserved |
| Automatic mixed-library discovery (default) | Supported (verified on fixtures) | Generic L1 fallback, exclusions, policy-change confirmation |
| Photography groups, RAW/JPEG/XMP, review queue | Supported (verified on fixtures) | Proprietary RAW native development remains unsupported |
| Folder bundles & classic ZIP member exports | Supported (verified on fixtures) | Split/encrypted/ZIP64, RAR, 7z selective extraction unsupported |
| Safe bounded L2 previews (`video`, `audio`, `glTF/GLB`, `HDR/TGA/DDS`, `TTF`, `PSD/SVG/OOXML/PDF/TXT`) | Supported (verified on fixtures) | Blender render is opt-in isolated (`false` by default); executables inert |
| Local AI adapters (`Ollama`, `LM Studio`), RRF (`k=60`), exact SHA-256 duplicates | Supported (verified with provider doubles) | Live multi-host LAN & semantic model quality unverified |
| Compact agent context (`POST /api/search/context`, `search_asset_context`) & LAN HTTP MCP | Supported (verified on fixtures + generic client) | External **MisoMaker** client trial unverified |
| Native proprietary project extraction (L3 / S1) | Deferred | Outside initial release gate |
| Real-library subsets (M9.3) & production rollout | Unverified / Separate gate | Requires explicit operator selection and deployment window |

---

## M9.5 · Retrieval & Context-Efficiency Benchmark

**Methodology:**
- **Fixture:** `20` open mixed creative assets (including 2 obscure filenames in misleading folders: `random/CLIP_0942.mp4` and `temp/TEX_8812.png`) + `4` admin-restricted secret assets + admin-only private notes.
- **Tasks (`k = 5`):** `graphic brand logo`, `editable motion template`, `atmospheric smoke overlay footage`, `distressed dark metal texture`, `ui click audio sfx`.
- **Provider mode:** `deterministic_provider_double` (`httpx.MockTransport` Ollama-format `/api/embed` + pre-seeded `AiObservation` rows; **does not establish real semantic model quality**).
- **Token counting:** `estimated_chars_div_4` (`ceil(utf8_bytes / 4)` — **not** an exact frontier tokenizer count). No data was sent to any frontier model.

| Strategy | Hit@5 | Recall@5 | MRR | Top-1 Correct | Avg Visible Bytes | Avg Est. Tokens | Avg Depot Calls | Cold Latency | Warm Latency |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `keyword_baseline` | `1.000` | `1.000` | `1.000` | `1.000` | `2,916.4 B` | `730` | `1.00` | `93.78 ms` | `64.04 ms` |
| `hybrid_local_double` | `1.000` | `1.000` | `1.000` | `1.000` | `5,766.0 B` | `1,442` | `1.00` | `71.65 ms` | `68.07 ms` |
| `compact_agent_context` | `1.000` | `1.000` | `1.000` | `1.000` | **`4,102.0 B`** | **`1,026`** | **`1.00`** | `124.61 ms` | `101.92 ms` |
| `detail_by_detail` (list + 5 details) | `1.000` | `1.000` | `1.000` | `1.000` | `24,832.6 B` | `6,209` | `6.00` | `359.64 ms` | `350.74 ms` |
| `full_catalog_dump` (list + 20 details) | `0.000` | `0.000` | `0.000` | `0.000` | `108,786.0 B` | `27,197` | `21.00` | `1,358.18 ms` | `1,366.59 ms` |

- **Local job cache reuse:** `20` embedding jobs queued on cold run; **`0`** queued on unchanged warm rescan (**`100%` cache reuse**).
- **Security leaks:** **`0`** restricted assets and **`0`** private notes surfaced across all strategies.
- **Honest tradeoff notes:**
  - `compact_agent_context` reduces visible payload by **83.5%** (`4,102 B` vs `24,833 B`, **6× fewer calls**) relative to `detail_by_detail`, and by **96.2%** (`4,102 B` vs `108,786 B`, **21× fewer calls**) relative to `full_catalog_dump`.
  - `keyword_baseline` returned slightly fewer bytes (`2,916 B`) than `compact_agent_context` (`4,102 B`) on this small fixture and also hit `1.000` Recall@5 because `allow_unreviewed_retrieval=True` enabled matching the pre-seeded vision observations in keyword mode too; however, `compact_agent_context` adds explicit evidence/verification provenance, match reasons, allowlisted technical specs, effective `allowed_operations`, and deterministic byte-budget truncation.
  - Because this benchmark used a deterministic provider double and small sanitized fixture, real-world semantic ranking gains and exact tokenizer savings must be re-measured against real models and authorized M9.3 subsets before committing to production SLA targets.

## M11 Cross-Platform Verification Snapshot (2026-12-24)

- **Verified locally on Windows 11:** per-library `case_sensitive` isolation independent of host OS (preserving `ix_assets_lib_rel_lower` and indexed `asset_versions` seeks), `empty_mount_guard` and `mount_sentinel` offline preservation, cross-OS relocation preserving stable `Asset.id`/tags/collections/favorites/notes + Unicode paths + POSIX/Windows display formatting, mocked dual-host LAN Ollama (macOS) + LM Studio (Windows) inference with offline fallback, LF script/Dockerfile/Compose/CI integrity, frontend production build, and idempotent install scripts (`scripts/install.ps1`, `scripts/install.sh`, `scripts/install-docker.sh`).
- **Verified in GitHub Actions run [`51521691099`](https://github.com/saintbrodie/depot/actions/runs/51521691099) (`3c999c5`):**
  - `Build & Test (windows-latest)` (with FFmpeg): **132 passed, 0 failed, 0 skipped** (`4m 07s`)
  - `Build & Test (ubuntu-latest)` (with `bash -n`): **132 passed, 0 failed, 0 skipped** (`4m 31s`)

---

## Core Pilot Consolidation Verification (Phases 1–7, 2026-12-25)

**Branch:** `feature/universal-catalog`  
**Schema head** `0013_inference_policy` (forward-only SQLite revisions `0001` → `0013`)

**Environment:** Windows 11, Python `3.12.9` (`pytest 8.4.2`, isolated `backend/.venv`), Node `v22.15.0` / Vite `v6.4.6`.  
**Configuration:** Isolated disposable `tmp_path` fixtures only; `DEPOT_ENRICH_ENABLED=false`, `DEPOT_EXTERNAL_PROVIDERS_ENABLED=false`, absent AI library policies denied by default (`allow_inference=False`), zero outbound network requests, zero live/production library touches.

### Phase Commits & Gate Results

| Phase | Commit | Key Verification | Status |
| --- | --- | --- | --- |
| Specification docs | `6e681ef` | 5 authoritative consolidation contracts committed under `docs/consolidation/` | Passed |
| Phase 1 · Immediate Safety & Correctness | `8b8d523` | Disabled destructive pruning & middle-frame sequence collapse (`7→8→10` stable IDs); fail-closed delivery eligibility (`422` legacy sequences & multipart part-1); verified non-cached directory ZIP staging; blocked all external provider fetches & remote preview redirects; absent AI policy denied; approved category/description overrides survive rescan; UI refresh on scan batch/completion (`150 passed`, `npm run build` OK) | Passed |
| Phase 2 · Catalog Identity & Grouping Consolidation (`0009`–`0010`) | `e7d74cf` | `0009_item_identity` (`catalog_legacy_mappings`, `catalog_groups`, `catalog_decisions`, `catalog_memberships`, `catalog_products`, `catalog_product_children`, `catalog_product_sources`, `catalog_product_fields`) + `0010_item_curation` atomic cutover migrating `asset_tags`, `favorites`, `collection_assets`, `asset_notes` to `item_id` and importing `photo_*` curation deterministically; exact domain suffix matching in `detect_marketplace` (preventing spoofed-host false matches); `ProductRecord` v1 & `ProductDetail` v1 offline projection; cycle rejection across both graphs; `9/11/6` Unreal baseline intact (`156 passed`, `npm run build` OK) | Passed |
| Phase 3 · Unified Discovery & Delivery (`0011`) | `80df6b7` | Inventory-before-grouping preserving useful companions under corroborated packs; common-base PBR material packs; virtual `CatalogGroup(group_kind='sequence')` (`7→8→10` stable frame IDs + exact 8/10-frame ZIP delivery + `409` stale plan + `422` split refusal); offline local product observation (`.url`/`.webloc`/bounded `README`/`LICENSE`/`product.json`); `0011_delivery_snapshots` (`asset_previews` item/occurrence bindings, `delivery_manifests`, `delivery_members`, `download_history.item_id`/`manifest_id`); unified `services/delivery.py` with SHA-256 verification, `Range`+`If-Range`, 10% free-space reserve, same-size preserved-mtime freshness, and cancellation (`160 passed`, `0` SQLAlchemy warnings, `npm run build` OK) | Passed |
| Phase 4 · Search & Usability Consolidation (`0012`) | `4733df7` | `0012_item_search` (`items_fts`, `catalog_search_meta`, `catalog_folder_index`); removed 1,000-hit keyword ceiling (`1,050` hits verified); local intent classification (`exact_filename`, `product_phrase`, `component_query`, `broad_browse`), `result_mode=combined\|packs\|files`, sidecar suppression + explicit override, authorized parent context & member collapse; keyset cursor binding (`409 restart_required` on mismatch) + 240-item `POST /api/search/context` exhaustion + `budget_too_small` terminal wire-budget enforcement; 9-discipline product acceptance matrix (`Unreal`, `Unity`, `Adobe`, `DaVinci Resolve`, `Blender`, `Stock footage`, `Audio`, `Textures & materials`, `3D models`) with REST/MCP parity; frontend URL-preserving Enter search, `AbortController` cancellation, `Combined\|Packs\|Files` selector, `/items/:id` + extended `ProductDetail` Contents/Sources/Why-grouped UI, and retired unimplemented cron schedule controls (**164 passed, 0 failed**, `npm run build` passed in `1.88s`; GitHub Actions run `51857620956`: `ubuntu-latest`, `macos-latest`, `windows-latest` all 164 passed) | Passed |
| Phase 7 · Core Pilot Release Gate | `efa5504` | CI Docker smoke test updated (`30b3831`) to dynamically verify `alembic current` against registered `_SCHEMA_FILES` head (GitHub Actions run `51859239696` `Docker Build & Container Smoke Test` passed in `1m 25s`, paired with `test_m11_cross_platform.py` alignment); WAL-safe online `.backup()` + `PRAGMA integrity_check`/`foreign_key_check` + `.depot-lock` restore refusal + stale `-wal`/`-shm` cleanup verified in `scripts/{backup,restore}.{ps1,sh}` and `test_core_pilot_recovery.py` (timed restore into empty destination, digest equality, offline boot, wrong/empty mount guard, staged relocation, Unreal `9/11/6` parity, zero source mutations); `benchmark_m10_scale.py` on 10,000 items (`0` restricted: listing p50 `119.72 ms`, broad keyword p50 `187.25 ms`, exact filename p50 `151.99 ms`; `50` restricted: listing p50 `417.31 ms`, broad keyword p50 `537.17 ms`, exact filename p50 `481.07 ms`); practical browser validation on disposable isolated server (`127.0.0.1:8765`, `0` console errors, `0` post-login HTTP >= 400 errors, verified auth, `Combined\|Packs\|Files`, Enter URL preservation, `Chair.blend` parent context, `Studio Furniture Collection` Contents + filtering + `Why grouped?` + Favorite persistence, `HarborPack_01` `UE 5.3`/`5.4` downloads + offline `Sources (1)` tab, `390x844` mobile layout + responsive resize sidebar collapse fix, zero source mutations) | Passed (synthetic/disposable; real-world items below still unverified) |
| Phase 5 · Reliable Local Intelligence (`0013`) | `8b878fa` | `0013_inference_policy` (`processing_mode=off\|manual\|automatic`, `policy_revision`, `input_scope_json` excluding `team_notes`/`private_notes`/`originals` by default, `last_refill_asset_path`, `next_retry_at`, `source_revision`, `last_probe_at`, `capabilities_json`, `consecutive_failures`); bounded automatic worker connected in `services/jobs.py` + post-scan/post-derivative hooks; retired unused `NoopSemanticProvider`; real per-operation capability probes, outbound payload preview (`GET /api/ai/libraries/{id}/payload-preview`), coverage & failed-job explicit retry UI; `test_m7_local_ai.py` (`8 passed`) proving depth=3/slot=1 automatic refill across 6 items, 30s/120s retry backoff, time windows, pause/resume, expired lease recovery, stale-source rejection before dispatch & publication, bad output recovery without blocking, zero sends after disable/revoke, and zero lost human approvals; 30-brief synthetic benchmark (`benchmark_m9.py --phase5`, deterministic provider double): keyword Hit@5 `0.500` (known `1.000`, obscure `0.000`) → approved descriptions `0.933` (obscure `0.867`, **+86.7pp**, zero known regression) → hybrid double `1.000` (`real_approved_llm_host_verified=false`, live LLM host quality still pending) | Passed (loopback stub & deterministic double; real LLM host pending) |
| Phase 6 · Agent Integration Verification | `ba58dc3f` | Retired pretty-printed stdio MCP output (`json.dumps(indent=2)`); added compact UTF-8 JSON-RPC wire-budget enforcement (`_fit_context_wire_envelope`) measuring exact serialized response bytes including wrapper, escaping, normalized URLs, and newline; bound `agent_context` cursors to `catalog_generation` + query/filter signature (`409 restart_required` on mismatch); added `result_mode` passthrough and `ProductDetail` enrichment in `get_asset_details`; verified via real stdio subprocess + isolated loopback HTTP service in `backend/tests/test_mcp_wire.py` (200 stock records at 24/page including page 6 with zero duplicates/skips; `512`, `1,400`, `12,000`, `32,768` wire budgets with escaped Unicode & `budget_too_small` terminal refusal; stale cursor `restart_required`; revoked token `-32001`; REST/MCP parity; narrower `search`-only scope omissions; 9-discipline product matrix + `Chair.blend` parent context & exact authorized download bytes; zero marketplace requests); updated `docs/API.md`; 10 live MisoMaker client briefs recorded as unverified external client trial | Passed (real stdio + isolated HTTP; live MisoMaker 10 briefs pending) |

### Post-implementation CI checkpoint for Astra

[CI run 51862664060](https://github.com/saintbrodie/depot/actions/runs/51862664060) on `ba58dc3f` passed Docker. M9.5 queued zero cold jobs on Windows, Ubuntu and macOS. The compact-context p95 exceeded the 1,000 ms M10 limit on Windows (1,124.81 ms) and macOS (1,139.21 ms).

- **M9.5 consent and processing.** The legacy fixture set `allow_inference` on a row whose `0013` processing mode defaulted to `off`. The repaired benchmark proves that enqueue is denied before consent, then uses the regular policy service to authorize manual processing and query embedding for the disposable library. It verifies completion of every cold job and zero unchanged re-enqueues. The host is restricted to that library and served by a deterministic HTTP transport double.
- **Query consent.** Hybrid text search now requires query-embedding consent across the visible library scope before it sends the query to a model host. The regression check revokes query consent while keeping library inference enabled and verifies keyword fallback with zero sends for both a library-filtered and an unfiltered query.
- **M10 context latency.** An eight-result page issued 32 asset-access queries, including a second download check per result. Context now applies the same live SQL predicates once per scoped operation across the requested page. Authorized downloads still pass through the shared fail-closed delivery check, and relationship hints still have their own visibility checks. The local Windows 2,000-item diagnostic with 25 restricted records measured 676.82 ms p95 before the fix and 226.38 ms after it. All four 1,000 ms assertions and the 1,975-visible-item assertion remain in force.

The local 120-file M9 benchmark completed all 20 cold embedding jobs in the separate retrieval fixture, queued zero on the unchanged pass and reported zero unauthorized disclosures. Compact context reached 1.000 Hit@5, took one request and averaged 4,762 bytes per task. The detail-by-detail and catalog-dump strategies averaged six requests and 27,403 bytes, and 21 requests and 117,261 bytes, respectively. The 30-brief Phase 5 run reproduced overall Hit@5 of 0.500 for keyword, 0.933 with approved descriptions, and 1.000 with hybrid retrieval using the provider double. Known-item Hit@5 was 1.000 in each mode.

The local scale benchmark also covered 1,000, 5,000 and 10,000 synthetic records with 0 and 50 restricted records. At 10,000 records and 50 restrictions, the visible total was 9,950. Warm p95 was 543.26 ms for listing, 616.73 ms for broad keyword search, 362.57 ms for compact context and 439.42 ms for catalog health.

The local Windows suite passed all 167 tests with Python 3.12.9. The frontend production build and the syntax checks for every PowerShell and POSIX deployment script passed.

Both regression gates passed on every OS in the full matrix for application commit `04c65fbf`. Each OS also passed the frontend build and its platform script validation. [GitHub Actions run 51877734925](https://github.com/saintbrodie/depot/actions/runs/51877734925)

| Matrix job | Result |
| --- | --- |
| Ubuntu | 167 pytest tests passed in 4m 45s |
| Windows | 167 pytest tests passed in 5m 25s |
| macOS | 167 pytest tests passed in 10m 15s |
| Docker | Image build, Compose validation, fresh startup, read-only scan, previews, restart, unchanged source SHA-256 and seeded `0001` upgrade to `0013_inference_policy` passed |

For Astra, review the code delta from `ba58dc3f` to `04c65fbf` alongside the approved [consolidation contracts](consolidation/CONSOLIDATION_PLAN.md). The focused audit surfaces are manual inference consent and warm reuse, query revocation, per-result action revocation, exact Unreal delivery, and compact REST/MCP pagination and byte limits. The schema head is `0013_inference_policy`. Verification used disposable catalogs and synthetic sources.

### Real-world requirements still open

- **M9.3 real-library NAS subsets**: Not executed against live/production shares during this development run (live catalog untouched by policy).
- **Live approved local LLM host quality**: Real Ollama / LM Studio multi-host LAN quality evaluation remains unverified pending live model hosts.
- **Live external MisoMaker client (10 briefs)**: Real MisoMaker end-to-end trial remains unverified pending live client execution.
- **Live external marketplace provider legal/API admission**: Live external provider calls remain disabled by default (`DEPOT_ENRICH_ENABLED=false`, `DEPOT_EXTERNAL_PROVIDERS_ENABLED=false`) pending dated legal/API admission checks.

  - `Build & Test (macos-latest)` Apple Silicon `arm64` (with `bash -n`): **132 passed, 0 failed, 0 skipped** (`9m 21s`)
  - `Docker Build & Container Smoke Test`: **success** (`1m 23s` — Compose config validation, multi-stage image build, `ffmpeg`/`ffprobe`/`7z`, fresh container init, read-only mount scan, WebP thumbnail + WAV waveform/audio derivatives, restart persistence, unchanged source SHA-256, and `baseline_0001.sql` → `0008_catalog_performance` upgrade)
- **Still unverified separately:** M9.3 full real-library subset review, live external MisoMaker client integration, and live multi-host LAN model quality benchmarks.
