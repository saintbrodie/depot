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

## Creative library implementation ledger · 30 December 2026

Working checkout `feature/universal-catalog` at `cc0ffaa` with the existing local edits. Windows, local temporary SQLite catalogs, generated source trees and default offline provider settings. Alembic and the frozen schema registry agree on `0014_asset_routes`. C1 uses the existing schema.

| Slice | Check | Evidence |
| --- | --- | --- |
| Baseline | Passed | The four baseline suites from the creative acceptance checklist passed 39 tests. The frontend production build passed. The initial sandbox invocation lacked access to pytest temporary storage and Vite's esbuild child process. Both commands succeeded with the required process access. |
| C1 | Initial reproduction | All three initial ownership tests failed before implementation. Direct creation accepted the overlapping parent with HTTP 201 and the review endpoint returned 405. |
| C1 | Browser passed | `pytest -q tests/browser_library_scope.py` with Playwright Chromium passed at 1280 × 800 and 390 × 844. Both runs exercised duplicate, disjoint, save only, stale review, refreshed exclusions and save and scan against the actual API. Each returned one scan job ID. Browser page errors and unexpected external page requests were zero. |
| C1 I1 | Passed | The generated child retained 9 packages, 11 versions, 6 links, its schedule and curated detail through parent dry-run, scan, rescan and targeted reindex. File hashes and mtimes matched. Read guards covered the in-process operations and the supervised worker. Both similar-name peers appeared in the parent. |
| C1 I2–I3 | Passed in focused run | 20 passed in 30.28 s across library scope, smart catalog and performance/exclusions. Tests exercised a disabled/offline reservation, injected mapped-drive equivalence, an excluded child, stale review, policy widening, enable, relocation, redaction and concurrent save with one completed job. Real SMB mappings and other host operating systems remain unrun for this change. |
| C1 regression investigation | Reproduced and corrected | A 39-case run loaded an intermediate topology query with an outer join to the policy table. SQLAlchemy auto-correlated the nested access query and could not compile its FROM clause. Library creation failed before discovery, including in the contextual facets and default-mode tests. The correction selects the policy revision in a scalar subquery explicitly correlated to Library. The earlier full-suite run passed 212 tests in 539.08 s. The corrected checkout is being reverified separately. |
| C1 regression replay | Passed | The exact four-suite command that previously failed 18 cases passed all 39 in 122.73 s after the query correction. Both named Automatic regressions ran. The post-correction browser harness passed both viewport cases in 20.31 s. The current production build and whitespace check passed. |
| C1 exit gate | Passed | Final full backend suite on the corrected checkout passed all 216 tests in 494.00 s. The sole warning was the installed Starlette TestClient deprecation. No C1 migration or rollback was required. Next slice is C8a. |
| C8a D1 | Passed | The initial synthetic playback test received HTTP 200 for a preview-only original request. After the change, the 49-test playback, delivery, safety, download and package run passed in 82.21 s. A separate 13-test run covered catalog ACLs, covers, photography and media. The final WAV fallback and D1 checks both passed. The fixture verified exact original and range bytes, a distinct transcoded preview, principal and token scopes, guest access, revocation, stale conditional requests and unchanged source bytes. |
| C8a frontend | Passed | Production build succeeded. Chromium checked explicit original playback, a preview-only unavailable state and absence of automatic original requests at both desktop and phone widths (2 passed in 9.68 s). The combined ownership/playback browser run also passed all 4 cases. Existing PCM remuxes and old unbounded proxies require derivative regeneration. No catalog migration or live regeneration was run. Next slice is C2. |
| C2 I4–I7 | In progress | First focused scope, ownership, migration and setup run passed 32 tests. After wiring selected readers, 20 folder and migration cases passed in 8.72 s, including a pre-selector registry rejecting schema 0015 at startup. The intermediate production bundle built successfully. The synthetic catalog tests cover immediate hiding, favorite restoration, new-folder inheritance, Unicode decisions and paged access to 501 children. Final UI, review, cancellation and performance checks are pending. |
| C2 review and visibility | Functional checks passed | The intermediate full suite passed 222 in 578.67 s. Separate runs passed 41 scope and scan cases, 34 scope/agent/inference/export cases and 19 scope/cover/delivery cases. Desktop and phone Chromium passed all 6 workflows in 42.55 s. Folder choices survived pagination and root changes. Reviewed restoration preserved the selected branches. |
| C2 performance | Initial keyword gate failed | The synthetic Astra 5,000-item run with 64 rules, three readers and 102 requests per endpoint returned 24 cards in 7.17 s. During scanning, keyword p95 was 3.054 s and folder p95 was 1.482 s. The benchmark checked zero API source reads. Added a per-asset visibility projection to schema 0015, with transactional invalidation and live-rule evaluation on a cache miss. Indexed repeat pending. |
| C2 indexed repeats · 31 December | Keyword gate open | At the same size and rule count, concurrent keyword/folder p95 were 1.593/0.586 s with indexed lookups and 1.631/0.562 s with the complete-projection query. Both returned the first 24 cards within 8 s. These trials overlapped other isolated test processes. The 1 s personal keyword budget remains open. Schema/ownership/exclusion checks passed 35 cases, and the 30-case Automatic/access suite passed after the query change. |
| C2 browser replay | Passed | One intermediate run had a fixture startup error while the frozen 0015 definition changed during testing. A six-case replay with that definition in place passed in 41.11 s on Windows Chromium. |
| C2 personal performance | Passed at all three widths | Reused immutable SQL predicates while evaluating rights against live data, and reduced per-row work in facet aggregation. Each fresh 5,000-item Astra catalog served three readers, 102 keyword and 102 folder requests per condition. Every concurrent request overlapped a scan. All three runs reported zero API source reads and passed the projection-drift and three-access-level checks. |
| C2 functional replay | Passed | The 224-pass full run had one setup error in `test_f7_f15_saved_sequence_cover_and_current_decision_survive_rescan`. The startup guard detected two differing schema objects in a synthetic database created while the frozen 0015 definition was being edited. The test body never ran. Pytest has since removed that database. Replaying the named case and all seven folder-selection cases on the fixed definition passed 8/8 in 22.38 s. Final Chromium interaction replay passed 6/6 in 40.24 s. |

### C2 benchmark records

| Scope rules | First 24 cards | Concurrent keyword p95 | Concurrent folder p95 | Peak above API idle | Original report |
| ---: | ---: | ---: | ---: | ---: | --- |
| 1 | 7.37 s | 828.3 ms | 350.9 ms | 264.4 MiB | [Astra, one rule](consolidation/evidence/c2/astra-5000-rules-1.json) |
| 64 | 7.03 s | 816.5 ms | 303.9 ms | 249.3 MiB | [Astra, 64 rules](consolidation/evidence/c2/astra-5000-rules-64.json) |
| 1,000 | 7.45 s | 754.1 ms | 315.5 ms | 263.3 MiB | [Astra, 1,000 rules](consolidation/evidence/c2/astra-5000-rules-1000.json) |

The combined PowerShell run exited 0. The archived files matched the SHA-256 hashes of the three temporary reports. The 1,000-rule concurrent medians were 623.0 ms for keyword and 240.6 ms for folders, with 32 and 3 SQL statements respectively. The personal pilot measurements use generated files on local Windows storage. Team-scale and real-mount results are separate release checks.

**C2 exit · verified on the working tree based on `cc0ffaa`.** With the 0015 schema fixed for the entire run, `.venv\Scripts\python.exe -m pytest -q --tb=short` passed all 225 tests in 425.92 s. The sole warning was the installed Starlette TestClient deprecation. The production frontend build and six desktop/phone Chromium cases passed. I4–I7 and the three personal pilot widths are verified on synthetic Windows storage. No existing installation was upgraded. C3 follows. A separate 50,000-item local team rehearsal is running.

**C2 team rehearsal · completed, performance gate failed.** The separate Antigravity run used 50,000 synthetic items, 1,000 scope rules, five readers and 20 rounds per reader on local Windows storage. The process exited 0. All 100 concurrent requests for each endpoint overlapped scanning, with zero API source reads. The first 24 cards took 71.88 s (budget 60 s). Concurrent keyword median/p95 were 15,200.4/17,573.1 ms with 32 SQL statements (p95 budget 1,500 ms). Folder median/p95 were 5,632.5/7,592.9 ms with 3 statements (p95 budget 2,500 ms). Combined peak above API idle was 1,767.1 MiB (budget 1,024 MiB). Even idle p95 was 17,889.0 ms for keyword and 7,780.3 ms for folders. The [complete original JSON](consolidation/evidence/c2/antigravity-50000-rules-1000.json) matches the temporary file byte for byte, SHA-256 `2a3f214163487751a84a8027aa236546cad559adf3543f6678ae971ba6a72b55`. This measurement precedes C4 scanner changes. Team rollout remains open.

### C3 · Multi-location library views

The first two I8–I9 tests reproduced the missing set-plan route (HTTP 405). Implementation and verification continue on disposable catalogs.

**C3 exit · I8–I9 verified on the working tree based on `cc0ffaa`.** The set API, schema 0016, repository search, agent context, saved filters and storage/gallery UI now use ordered physical memberships. The job and membership writes commit together. Two simultaneous submissions returned the same set and one job. Reusing and removing a connection preserved its physical records. An offline member's later scan could be retried independently. Relocation kept the same physical ID. Filtered REST, folder, saved-query and MCP results excluded inaccessible and unrelated physical members.

- The four set cases and 16 catalog migration cases passed in 18.92 s. The first migration rehearsal caught duplicate table creation on fresh installs. Moving the new models to the additive catalog metadata registry corrected it. The normal migration and backup/restore checks and the old selector-reader refusal passed.
- The set, scope, agent and release-evidence regression command passed 18 tests in 87.69 s. A separate local-inference regression encountered a race between the fixture's explicit scheduler and the server's wall-clock scheduler. The fixture now owns its test clock. Its five-suite replay passed all 20 tests in 63.74 s with mock inference transport.
- The production frontend built successfully. Chromium passed the six existing workflows. The two new set workflows initially failed to locate the set picker by its accessible name. After labeling the control, the desktop and phone set workflows both passed in 10.76 s. They exercised creation, review, scoped browsing, removal and source integrity.
- All tests used synthetic files, local temporary databases and loopback browser traffic. File references include `backend/app/api/library_sets.py`, `backend/app/services/library_sets.py`, `backend/tests/test_library_sets.py` and `frontend/src/components/LibrarySetsPanel.tsx`. Physical share rehearsal remains open. Next slice is C4.

### C4 · Scan recovery and responsiveness

The first subtree request returned 200 for an excluded folder because the old scan endpoint ignored the new field. The 14,000-file reproduction submitted all 14,000 probes before honoring cancellation. The worker now validates the folder against the reviewed root, scope and mount. A complete subtree can reconcile its own missing rows and defers cross-folder grouping. With two readers, the scanner schedules at most four probes at once. The initial subtree/worker/scope regression run passed 27 tests in 87.05 s. All ten Chromium cases passed in 61.42 s, including accepting an eligible folder and correcting a rejected one on desktop and phone. The production build passed. Checkpoint and memory work is in progress.

The supervised worker now commits newly observed stand-alone files with its job checkpoint in batches of up to 100, publishing the first 24 during Automatic discovery. The checkpoint records the run, root/mount/policy/handler binding, pending and completed directories, observation count and reconciliation state. Matching retries prioritize pending children while revalidating current ancestry. A changed binding forces partial coverage until a fresh scan. Bulk indexing and reconciliation read ORM records in bounded batches. The folder tree groups authorized directory counts in SQLite. Bulk search computes denied aliases and wrapper ancestors from live occurrences.

The recovery, source-integrity, audit and ownership run passed 35 tests in 75.34 s. The subsequent 10-case scan run (40.59 s) includes injected crashes before commit, a real worker kill after commit, and four changed-binding cases. The scoped search, access, product and folder regression run passed 30 in 49.93 s. The 236-test full regression passed in 427.27 s before the access-query correction. The post-change benchmark is recorded below. The C2 baseline's API and scanner peaks were 1,220.4 and 658.9 MiB, respectively, against an API idle baseline of 112.3 MiB.

The first C4 benchmark was stopped after more than eight hours without a final timing report. Its synthetic catalog showed 97 completed scans. On a read-only snapshot, SQLite scanned assets and versions to resolve live alias denials. The corrected query uses the existing path indexes for aliases, versions and wrapper ancestors. A single-reader snapshot check took 0.271 s for folders and 1.158 s for keyword search. These were diagnostic timings.

The corrected code passed 18 focus tests in 39.76 s across catalog access, wide-folder cancellation, guarded delivery and smart folders. The access fixture confirmed that a denied occurrence hides its case-insensitive alias, ancestor wrapper and version alias, leaves an unrelated path visible, and restores results when search rights return. The 14,000-file run observed four submitted probes, 19.6 MiB peak traced Python heap and 59 ms from the first submission to cancellation. The full regression and focused run each reported one Starlette TestClient deprecation warning.

**C4 team rehearsal completed with two performance gates open.** The Windows run used the same Antigravity fixture as C2 with 50,000 items, 1,000 scope rules, five readers and 20 rounds per reader. From `backend`, run `.venv\Scripts\python.exe scripts/benchmark_pilot_scan.py --workload antigravity --sizes 50000 --rounds 20 --scope-rules 1000 --output <report.json>`. The run exited 0 and removed its disposable catalog and generated source. One cold scan and four unchanged scans completed during the run. Both endpoints served 100 timed requests while scanning. The projection matched live scope for all 50,000 items. Owner and search-only counts matched, and the denied principal received zero items. [Original C4 report](consolidation/evidence/c4/antigravity-50000-rules-1000.json)

| Measurement | C2 | C4 | Team budget | C4 result |
| --- | ---: | ---: | ---: | --- |
| First 24 cards | 71.88 s | 3.73 s | <= 60 s | Passed |
| Concurrent keyword p95 | 17,573.1 ms | 8,017.3 ms | < 1,500 ms | Open |
| Concurrent folders p95 | 7,592.9 ms | 1,706.7 ms | < 2,500 ms | Passed |
| Combined peak above API idle | 1,767.1 MiB | 1,225.5 MiB | < 1,024 MiB | Open |

The C4 cold scan took 337.05 s. Unchanged scans took 40.45 to 51.24 s. Keyword and folder calls used a median of 30 and 4 SQL statements respectively. Idle p95 was 11,232.3 ms for keyword and 1,620.5 ms for folders. The API and scanner peaked at 996.2 and 340.9 MiB, against 111.6 MiB at API idle. The original C4 JSON SHA-256 is `9cb3b57996196e9b66e5ef3fb348613d1ca36eaf6b32ca2468bc6aed8baf12d7`.

**Source-counter calibration.** The 50,000-item report's filesystem counts are inconclusive. Its Windows short TEMP path did not match resolved scanner paths, and even the cold directory counter was empty. The harness now recognizes both forms and requires a positive cold enumeration count. A separate 100-item replay observed 58 source directory enumerations in both cold and unchanged scans, 188 and 129 file opens respectively, and zero API source events in its idle and concurrent conditions. C4 source integrity and excluded-branch behavior are also covered by the disposable regression fixtures. [Calibrated source-counter report](consolidation/evidence/c4/antigravity-100-source-calibration.json)

**C4 verification recorded.** S1 through S3 and S4's queue and cancellation checks passed on synthetic Windows fixtures at Alembic head `0016_library_sets`. No live migration or source operation was performed. Team keyword latency, team memory and target NAS verification remain open. C5 is the next implementation slice.

### C5 · Format support

- **F1 passed.** The application probe retains PDF container evidence for Illustrator files. Private-data references identify Illustrator artwork under a renamed extension. A PDF carrying Illustrator private data stays a document when named `.pdf`. Unmarked `.ai` files with a PDF container remain tentative, and invalid or truncated PDF evidence falls back to a tentative document classification.
- **F2 passed.** Plain and gzip-compressed Premiere projects require a complete XML sample with project structure. Ordinary gzip remains an archive. The generated fixtures exercised broken gzip, incomplete samples, false matches, excessive inflation and depth, and document type declarations. The probe records bounded fallback reasons and uses no external decoder.
- **Identity and regression passed.** A current scan checkpoint replans after the inventory revision bump. Targeted reindexing of two previously generic records retained their asset, item and occurrence identities. The source snapshot also retained exact bytes and mtimes. Alembic stays at `0016_library_sets`. No live library was scanned or reclassified.

The F1 and F2 Windows verification command used `.venv\Scripts\python.exe -m pytest -q --tb=short` with `test_automatic_catalog.py`, `test_handler_contracts.py`, `test_discovery.py`, `test_creative_scan.py`, and `test_m6_derivatives.py`. It exited 0 with 66 passed in 55.51 s and one Starlette TestClient deprecation warning. [Verified application probe coverage](CAPABILITY_MATRIX.md#c5-application-format-probes)

**C5 F3 through F5 acceptance.** The 16 generated cases in `tests/test_creative_formats.py` passed in 6.84 s. The GIF cases checked both signatures, still and animated sources, corrupt and excessive-frame inputs, the authorized kit cover and independent original, stale direct and kit preview refusal, and poster availability without FFmpeg. The workflow cases checked small graphs, larger graphs through the existing persistent queue, API workflows, generic and invalid JSON, oversized input, and identity and evidence across an unchanged scan. Model references stayed inert. The inventory tests covered DXF, DRX, actions, LUTs, font signatures, synthetic font family and style, supported axis fields, and webfont scaffolding. The capability test compared API and handler results with optional decoders disabled and original delivery denied by token scope.

`npm.cmd --prefix frontend run build` passed. The 12 desktop and phone Chromium cases in `tests/browser_library_scope.py` passed in 58.43 s against the built app. Supported Formats matched live API operation states at both widths. The loopback browser fixture also checked page errors and outbound requests. The inventory revision moved to 3 with Alembic head still at `0016_library_sets`. Automatic queues the GIF and larger JSON work with the observed asset revision. Existing targeted reindex applies to older records during an explicit refresh. All data was disposable. [Current format coverage](CAPABILITY_MATRIX.md#c5-application-format-probes)

**C5 exit.** The isolated Windows backend run passed 270 cases in 370.97 s. The final dedicated replay added webfont scaffolding and an explicitly missing FFmpeg/ffprobe. A preceding fallback test had found FFmpeg on PATH and successfully produced the opt-in motion proxy. Replacing the test's missing-path assumption with explicit tool stubs verified the independent no-tool poster path. C6 follows.

### C6 · Creative groups and review

- **G1 passed.** The initial fixtures reproduced missing variant and kit groups. The finished detector yielded five selectable Beacon files in Kit A and kept Kit B's Beacon independent. The alternate SVG stayed a suggestion until confirmation. The allowed view showed six members after confirmation and returned to five after the copy's search right was withdrawn. Physical occurrences and distinct 256 and 512 px selections remained addressable.
- **G2 passed.** A split survived refresh and rescan as a 256 px variant disappeared and a 1,024 px variant appeared. Undo restored the eligible current members. Explicit cover selection, reassignment and move undo were checked. The selected-file ZIP contained the two requested byte streams. A previous selection failed after a member moved. An intermediate delivery regression identified the existing approved-folder plan as a separate entry point. Its fixture passed after preserving that plan when no explicit file IDs are supplied.
- **G3 passed.** The motion kit kept both project leads, the guide, the demo and the shared-media dependency. An unrelated clip remained separate. Partial coverage retained a previous dependency and a complete scan reported the dependency gap. The product kept its native compatibility unverified.
- **G4 passed.** Font styles, map roles, a nested icon kit, ordinary numbered images and contiguous render frames exercised separate grouping rules. Cycle prevention also passed. Existing identity, sequence, photography, multipart delivery and agent suites ran against generated sources.

The final Windows command passed 46 tests in 78.93 s across creative groups, product identity/search/detail, delivery, catalog access, audit consistency, M8 interfaces and agents, and photography. The frontend production build and both desktop and phone Chromium review cases passed. Chromium exercised opening a variant, split, reload and undo. Inventory revision is 4, and Alembic remains at `0016_library_sets`. No live catalog or source was used. C7 follows.

### C7 · Product experience

- **P1 passed.** Combined search resolved a generated 512 px raster to its physical file, Packs retained its variant product, and Files returned physical leaves. The product selector kept format and dimensions distinct. The M8 agent and catalog tests exercised shared search and product context.
- **P2 passed.** A manually edited virtual product description survived a rescan and remained searchable with manual provenance. The cover, curation and physical route regressions passed on disposable catalogs.
- **P3 passed.** The font sample route checked preview token scope and the no-decoder response. Desktop and phone Chromium opened a material preview and rendered a typed font sample with reduced motion enabled. The page keeps workflow references as text, and the audition controller pauses a previously playing audio or video element. The local media and photography regressions passed.
- **P4 passed.** Duplicate tracks and missing tracks stayed in review. An exact selected title remained searchable by both names and undid cleanly. Source hashes and mtimes matched. The first browser run caught loss of the Undo control after refreshing the detail. The replay verified apply and undo, modal keyboard focus and restoration at both widths.

The Windows backend run passed 26 tests in 53.04 s. The frontend production build and all 16 Chromium cases passed, with the browser run completing in 75.81 s. The fixture blocked outbound browser requests. Alembic is still at `0016_library_sets`. C8b follows.

### C8b · Prepared packages and client mapping

- **D1 and D2 passed.** The existing direct, multipart, folder and ZIP member tests ran with the new worker. The prepared test proved the ordinary synchronous size limit still refused an oversized folder, then retrieved the approved asynchronous archive by exact byte ranges under one strong ETag. Package history records emitted bytes. Original source bytes and mtimes matched.
- **D3 passed.** The explicit `tests/verify_prepared_capacity.py` Windows run exercised actual generated sets of 144,703,488 bytes, 665,845,760 bytes, and 1,503,238,553 bytes in 1.99 s, 5.81 s, and 11.39 s. A single member of 4,295,032,832 bytes took 31.55 s with an increased package limit for the test. That archive reported ZIP64, and each case resumed with a suffix range. The four-case run passed in 65.22 s and removed the generated inputs and packages.
- **D4 passed.** Synthetic cases exercised the disk reserve, cancellation, restart of a queued approval with abandoned partial output, expiry, same-size edits with restored mtime, token changes, and revocation before publication and on resume. The revoked or failed cases published no readable package. The initial mapping test expected a missing-resource response for a token. The existing interactive-session guard refused it with 403, which the final fixture verifies.
- **D5 passed.** Only an allowlisted browser account with current source rights received the configured Windows UNC mapping. Unmapped platforms, unrelated users and tokens received a refusal. Ordinary detail and gallery paths are source-relative. The browser uses the clipboard and has no server-side launch action.

The final backend run passed 43 tests in 66.31 s across prepared, folder, archive, playback and security regressions. The C8b production build and two desktop and phone Chromium cases passed. Both browser cases prepared a selected variant, resumed after reload, and cancelled. No new schema was required. All checks used disposable local storage. C9 follows.

### C9 · Offline source review

- **M1 passed.** Two independent synthetic products had unique corroborated manifest IDs and identical proposed titles from different publishers. The conflicting-edition product abstained. A shortcut and README reference stayed suggestions. A filename token produced no listing identity. The six labeled products yielded two true automatic associations, zero false automatic associations and both expected reference suggestions. Local candidates are capped at five per review.
- **M2 passed.** The review fixtures exercised confirmation, rejection across rescan, changed local evidence, replacement, selected field locking, unlink, undo, actor history, mixed batch results and physical and virtual manual source entry. Removing the final shortcut retired its local association while retaining the separately entered manual source. Accepted text entered search and disappeared when its source was unlinked. The older manual description override and clearing tests passed.
- **M3 passed.** HTTP transport was intercepted during the generated scan, review and gallery checks. Path and credential fragments were refused. The generated Brave URL matched the displayed query and used a no-referrer redirect. Changed rights blocked use of an already reviewed query, and manual reference entry still worked. Chromium exercised the local redirect with redirects disabled.

The regression passed 31 selected tests in 69.49 s. The production build and final focused replay passed, including five backend cases and the desktop and phone Chromium review cases in 15.64 s. The replay exercised queue preview, batch apply, undo, exact query disclosure and narrow layout. Alembic remains at `0016_library_sets`. Live provider operations and update currency remain gated under C10. C11 follows.

A closing regression serialized source decisions and undo before reading their evidence revisions. Two simultaneous reviews of the same candidate produced one committed decision and one stale-review response. The six affected backend cases and two Chromium cases passed in 21.95 s.

### C11 · Local retrieval, agent parity and deployment

- **R1 Windows passed.** A pristine archive of `cc0ffaa` opened a generated catalog at `0013_inference_policy`. The working-tree build upgraded a restored copy offline to `0016_library_sets` and retained one stable item ID, its searchable filename, its exact downloadable bytes and the new permanent route. Pinned code refused the upgraded snapshot and reopened the separate restored `0013` copy. Fresh SQLite connections passed integrity and foreign-key checks. Source SHA-256 and mtime matched across upgrade and rollback. The current-catalog fixture independently restored a library grant, a virtual group, a manual URL, the permanent route, and both FTS indexes with their pre-backup text. The restore guard refused a destination overlapping fixture sources, and the replay passed with a sibling state directory.
- **R2 Windows and deployment syntax passed.** The Windows suite uses generated roots for long and Unicode paths, case-sensitive aliases, disconnect and relocation. PowerShell and Bash syntax and Compose configuration passed. The Linux Docker daemon was unavailable, WSL listed only Docker Desktop, and native macOS was unavailable. Linux, Docker read-only mount, macOS and target NAS execution remain deployment gates.
- **R3 local acceptance passed.** Keyword is the default in REST search and compact MCP context. A fixture compared keyword and hybrid for a broad query and retained the same first result for the precise filename across keyword, hybrid and semantic requests. Precise filenames, paths and credential fragments generated no model query. The mock provider tests covered independent query consent, outages, stale inputs, backpressure and revocation. The HTTP stdio fixture verified logical-library selection, wire budgets, a reviewed exact delivery, and refusal with a search-only token. Desktop and phone Chromium exercised processing consent separately from permission to send search terms.
- **R4 personal synthetic budgets passed.** Each 5,000-item replay used three readers, 102 requests per endpoint per condition, a new catalog, and no AI or external providers. Concurrent keyword p95 was 477.1, 437.9 and 434.3 ms for 1, 64 and 1,000 selection rules. Folder p95 was 84.4, 84.9 and 128.2 ms. First cards took 3.61–3.70 s. Estimated combined peak growth was 231.1–243.6 MiB. Warm API source opens and directory enumerations were zero. [One rule](consolidation/evidence/c11/astra-5000-rules-1.json) · [64 rules](consolidation/evidence/c11/astra-5000-rules-64.json) · [1,000 rules](consolidation/evidence/c11/astra-5000-rules-1000.json)

The Windows backend suite passed all 290 tests in 383.59 s with one Starlette TestClient deprecation warning. The subsequent focused test confirmed that agent context sends no query when the caller omits the mode even with a model configured. The frontend production build and all 22 desktop and phone Chromium cases passed. The browser matrix used loopback only and completed in 113.78 s. The excluded-branch counter calibration observed zero opens and zero enumerations, and separately returned authorized totals of 25, 25 and 0 for search with preview, search only and denied access. [Counter calibration](consolidation/evidence/c11/antigravity-100-source-calibration.json)

**R4 team outcome.** The 50,000-item run used five readers, 100 requests per endpoint per condition, and 1,000 selection rules. It exited 0 and captured all 100 concurrent samples per endpoint during scanning. The Windows 11 host used local temporary storage, with 48 logical processors. The initial scan took 308.09 s. The C4 comparison used the same workload, reader count and selection size.

| Team measure | C4 | C11 | Budget | C11 outcome |
|---|---:|---:|---:|---|
| First 24 usable cards | 3.73 s | 3.65 s | ≤ 60 s | Passed |
| Concurrent keyword p95 with facets | 8.02 s | 10.42 s | < 1.50 s | Failed |
| Concurrent folder p95 | 1.71 s | 1.44 s | < 2.50 s | Passed |
| Estimated combined peak growth | 1,225.5 MiB | 1,180.2 MiB | < 1,024 MiB | Failed |

The idle keyword and folder p95 values were 7.10 s and 1.41 s. The warm API opened zero source files and enumerated zero source directories. The scanner opened zero files and enumerated zero directories inside the excluded synthetic branch. The separate access check returned 49,925 visible results for search with preview, 49,925 for search only and zero for the denied principal. Team rollout remains gated by keyword latency, memory, target deployment and the multi-user task rehearsal. [C11 team report](consolidation/evidence/c11/antigravity-50000-rules-1000.json) · [C4 comparison](consolidation/evidence/c4/antigravity-50000-rules-1000.json)

### C11 post-audit hardening

The Windows working tree based on `a3de142` ranks, collapses and pages physical and virtual cards in SQLite. Overlapping identical keyword relevance requests can share a single in-flight page projection when their catalog generation and live search permissions match. The 32-entry catalog facet cache uses a committed SQLite snapshot for both revision keys and aggregation. Scanner inventory commits and checkpoints stay incremental. The scanner skips catalog batch lookups for files already published during discovery and streams rows used to update library totals.

Source Review applies reason predicates before the cursor limit and batches candidates, fields, decisions and outbound eligibility for the page. The sparse-page regression places more than 250 earlier items before the conflict, stale and suggested results, verifies both pages, and caps each request at 14 SQL statements. Library Scope, Source Review and Supported Formats use Depot's panel, field, badge and button styles. Alembic head remains `0016_library_sets` and the frozen DDL was preserved. C10 live providers remain gated.

The 50,000-item Antigravity replay used five readers, 20 rounds per reader and 1,000 selection rules. All 100 concurrent samples per endpoint overlapped scanning. From `backend`, the run used `.venv\Scripts\python.exe scripts/benchmark_pilot_scan.py --workload antigravity --sizes 50000 --rounds 20 --scope-rules 1000 --output <report.json>`. The Windows host also ran verification workloads during parts of the replay. [C11 baseline](consolidation/evidence/c11/antigravity-50000-rules-1000.json) · [Post-audit report](consolidation/evidence/c11/post-audit-antigravity-50000-rules-1000.json)

| Team measure | C11 baseline | Post-audit | Budget |
|---|---:|---:|---:|
| Idle keyword p95 | 7,097.40 ms | 812.44 ms | |
| Idle folder p95 | 1,411.39 ms | 1,561.52 ms | |
| Concurrent keyword p95 | 10,417.75 ms | 961.13 ms | < 1,500 ms |
| Concurrent folder p95 | 1,440.62 ms | 1,749.03 ms | < 2,500 ms |
| First 24 usable cards | 3,651.60 ms | 3,827.56 ms | ≤ 60,000 ms |
| Full cold scan | 308.09 s | 357.15 s | |
| API peak working set | 918.95 MiB | 629.61 MiB | |
| Scanner peak working set | 373.45 MiB | 318.11 MiB | |
| Estimated combined peak growth | 1,180.20 MiB | 834.72 MiB | < 1,024 MiB |
| Warm API source opens and enumerations | 0 / 0 | 0 / 0 | 0 / 0 |
| Scanner opens and enumerations in the excluded branch | 0 / 0 | 0 / 0 | 0 / 0 |
| Search with preview / search only / denied | 49,925 / 49,925 / 0 | 49,925 / 49,925 / 0 | 49,925 / 49,925 / 0 |

The local team replay met all budgets. Target deployment and the multi-user task rehearsal are separate rollout gates.

The 5,000-item Astra replays each ran 34 rounds with three readers and stayed within the personal budgets. All 102 concurrent samples per endpoint overlapped scanning in each run. The warm API source counters and scanner counters under the excluded branch were zero.

| Selection rules | Keyword p95 during scan, C11 → audit | Folder p95 during scan, C11 → audit | First 24 cards, C11 → audit | Combined peak growth, C11 → audit | Report |
|---:|---:|---:|---:|---:|---|
| 1 | 477.06 → 250.26 ms | 84.37 → 107.21 ms | 3,630.95 → 3,908.79 ms | 241.05 → 226.35 MiB | [JSON](consolidation/evidence/c11/post-audit-astra-5000-rules-1.json) |
| 64 | 437.90 → 223.84 ms | 84.87 → 116.35 ms | 3,610.20 → 3,827.96 ms | 243.52 → 218.44 MiB | [JSON](consolidation/evidence/c11/post-audit-astra-5000-rules-64.json) |
| 1,000 | 434.27 → 239.00 ms | 128.17 → 111.23 ms | 3,692.95 → 3,883.30 ms | 231.08 → 211.38 MiB | [JSON](consolidation/evidence/c11/post-audit-astra-5000-rules-1000.json) |

The full Windows backend suite passed 292 tests in 467.94 s. A 37-case replay after the final cache invalidation edits passed in 42.23 s. Both pytest runs reported the installed Starlette TestClient deprecation warning. The production frontend build and all 22 loopback Chromium cases at 1280 × 800 and 390 × 844 passed. The Chromium matrix took 121.77 s.
