# Depot implementation plan

**Start here.** This is the approved execution handover for extending the existing Depot application. M0 through M3 have recorded synthetic fixture evidence; the current resume point is the foundation review followed by M4. This plan includes the expanded discovery and context-building direction. It is not evidence of implementation or production validation; consult the status ledger.

**Product goal:** Turn disorganized shared storage into an intelligent, searchable creative asset library without moving or modifying a single source file. Artists, production teams and authorized agents such as MisoMaker should find, understand, compare and retrieve assets they already have. A useful catalog must tolerate inconsistent directories, obscure filenames, multiple creative applications, loose files and packages in the same root. Keep Unreal fully functional. Broaden format coverage before native project exporters.

## Reading order and authority

1. [Development status](DEVELOPMENT_STATUS.md) tells the next maintainer what actually ran, where to resume and which checks remain.
2. [Architecture contracts](ARCHITECTURE_CONTRACTS.md) defines shared identities, handler behavior, rights, jobs, search, AI and agent access.
3. [Migration strategy](MIGRATION_STRATEGY.md) covers fresh, versioned and unversioned SQLite installations and recovery.
4. [Milestones and acceptance tests](MILESTONES.md) defines the fixtures, dependencies, checks and release gates. [Format coverage](CAPABILITY_MATRIX.md) separates targets from evidence.

These documents govern the expansion. [Architecture](ARCHITECTURE.md), [API](API.md), [roadmap](ROADMAP.md) and [admin guide](ADMIN_GUIDE.md) describe the starting product or earlier intentions. Check them against the running baseline. Existing roadmap items outside this plan, such as SSO or an editor plugin, are not release dependencies.

## Non-negotiable boundaries

- Treat every library as read-only. Never move, rename, edit or delete originals, including sidecars. Keep SQLite, logs, previews, vectors, proxies, temporary exports and caches in separate application storage. Reject overlapping source and output paths.
- Start with synthetic fixtures. Never recursively scan the network asset root automatically. Use only explicitly selected library subdirectories for real checks. A broad parent or inferred sibling is outside the selection. Missing access is not evidence of deletion.
- Preserve the production database and existing IDs, metadata, user organization and Unreal behavior. Use additive, tested migrations. Do not run development or rehearsal commands against production.
- No embedded scripts or untrusted plugins during indexing, rendering or export. Limit work and resource use. Missing tools reduce available capabilities without hiding the asset.
- Default to private processing. A configured LAN inference host may receive approved inputs. Use low-cost local models to precompute retrieval context; no automatic frontier-model or public inference calls, and no silent external fallback. Keep public marketplace enrichment separate. Never commit credentials, private paths, host settings, artist files, production records or unsanitized logs and screenshots.
- Preserve current branding, logo, visual system, saved searches and compatible API/MCP clients. Broaden the wording and show Unreal fields only where relevant.

## Decisions that drive the work

**Model a source separately from its content.** A file, an archive member, a logical group and a version have different jobs. Shared content can relate projects without sharing permissions. A hash or filename never transfers ownership, licensing, provenance, tags or access. Check source rights on every use.

**Make discovery automatic by default.** A library is an explicitly selected physical root and access boundary, not a mandatory content class. New connections default to automatic mixed discovery once verified in M5. Provide an optional specialized hint and administrator subtree overrides to preserve package behavior; never require staff to split a mixed directory. Preserve existing connections and their IDs and do not silently alter their discovery policies. Unknown regular files remain cataloged with a generic kind when eligible; explicitly excluded files and unsafe paths stay out. Folder names inform classification but never establish format, ownership, rights or group membership.

**Organize the catalog instead of the filesystem.** Independently track format, asset kind, compatible applications, descriptive categories, tags, source and relationships. Provide directory browsing alongside facet and natural-language search. Support reusable saved filter collections, duplicate/similar-item discovery, review suggestions, scoped library-health views and bulk catalog-only corrections. Categories are virtual and can span directories and libraries. No change to originals, no automatic merges or source substitution.

**Group confidently and review uncertainty.** Apply clear relationships automatically. Keep uncertain candidates searchable on their own, outside proposed downloads, pending review. Preserve manual decisions across scans. Make independently usable components searchable and individually retrievable.

**Prove the catalog with photography.** Support finished images and professional photography. A confirmed RAW and camera JPEG pair gets one card with an XMP sidecar in the details. A finished edit has its own linked card. Card favorites, tags and collections apply to the photograph by default. File controls retain their own values. Preserve IDs even when a RAW arrives later.

**Deliver useful coverage early.** Catalog proprietary projects even when parsing or previewing them is unavailable. Deliver complete, authorized downloads of ordinary files, groups, folders and members of supported archives first. Generate derivatives on demand, cache them outside the source and invalidate stale output. Native component extraction from proprietary projects is optional and deferred beyond initial completion.

**Build discovery context locally, asynchronously and incrementally.** Make deterministic inventory and keyword search useful before inference finishes. After provider enablement, use local/LAN embeddings, bounded image/video previews, local vision descriptions and local LLM normalization to build revisioned retrieval evidence. Run vision analysis immediately, on a schedule or manually. Keep suggestions separate from confirmed metadata; human approval is required for changes to shared descriptions, tags and categories. An explicit administrator policy may permit labeled, unreviewed machine observations as retrieval-only evidence, not authoritative metadata. Track language/model/provider, input revision, confidence or unavailable reason, and evidence. Never overwrite human decisions; no repeated processing of unchanged eligible inputs.

**Support cross-platform development and deployment from one codebase.** Develop natively on Windows and deploy stable releases to Linux Docker/Compose, Native Linux, or Native macOS (including Apple Silicon). Keep SQLite and derived caches on local host storage separate from read-only NAS/SMB/NFS/volume mounts. Never infer source filesystem case sensitivity solely from the host OS. Allow a Linux Depot container (no GPU required) to dispatch local intelligence jobs to Ollama or LM Studio on a separate macOS or Windows workstation while keeping keyword search and downloads working when inference hosts are offline.

**Serve humans and agents from the same intelligence.** Extend authenticated REST and MCP over the LAN. MisoMaker needs no database connection or share access. Offer a bounded context search result containing top relevant assets, stable IDs, terse descriptions, match explanations, technical compatibility, rights and available actions, with optional authorized previews and related assets on demand. A frontier model should plan and select from compact evidence instead of rebuilding inventory, scanning shares or describing every thumbnail. Local retrieval is not a guarantee of lower tokens or better quality: measure both in M9. Authorize search, previews, downloads, exports and administration separately. Preserve the existing seven MCP tools and established clients under the compatibility rules in the contracts.

## Execution order

| Stage | Milestones | Outcome before proceeding |
| --- | --- | --- |
| Baseline and architecture | M0 | Reproducible build, tests, visual baseline, safe development branch and audit evidence |
| Universal foundation | M1, M2 | Rehearsed additive schema, shared contracts, unchanged Unreal behavior and outage-safe discovery |
| Photography and broad coverage | M3, M4, M5, M6 | Photographic workflow, reliable component delivery, automatic mixed-library inventory with generic fallback, broad format coverage and bounded previews |
| Local AI | M7 | Independent inference hosts, incremental evidence and embeddings, local context generation, hybrid/visual search, duplicate and variant suggestions |
| Interface and agent integration | M8 | Folder and intelligent search, smart collections, health and review UI, compact authorized agent context and authenticated LAN workflows |
| Readiness | M9 | Recovery, performance, real-library and end-to-end evidence, retrieval quality and context-efficiency benchmarks with explicit limitations |
| Performance & scalability | M10 | Indexed live SQL access predicates, 1k/5k/10k+ warm query benchmarks, configurable dev/runtime folder exclusions and real-library subset re-check |
| Cross-platform deployment | M11 | Native Windows, Linux Docker/Compose, Native Linux, Native macOS (incl. Apple Silicon), cross-OS path/case handling, remote inference and multi-OS CI |
| Optional specialists | S1 per format | Native project export only when feasible, separately verified and explicitly scheduled |

Authorization, safety checks and tests ship with each relevant change. M8 validates the complete client experience. Never wait until M8 to protect a new endpoint. Keep S1 outside the initial release gate.

## Ownership and working practice

The integration owner controls shared models, migrations, API schemas, authorization and merges. Define and test shared contracts before delegating isolated handlers, fixture suites, UI features or verification to independent workers. Assign nonoverlapping files and acceptance IDs. Reconcile changes centrally and use small reviewable commits.

At every handoff update this plan if scope changes and update the status ledger with exact test evidence, changed files, failures, limitations and the next safe action. Keep current feature documentation in sync as work lands. Commit only reviewed, public-safe changes. Do not reset, clean, stash or discard work to achieve a clean status.

## Where to start in the tree

| Concern | Entry points under the repository root |
| --- | --- |
| Runtime and migration | `backend/app/main.py`, `config.py`, `database.py`, `services/seed.py`, `backend/alembic/` |
| Catalog and discovery | `backend/app/models/`, `services/discovery.py`, `indexer.py`, `api/libraries.py` |
| Files and previews | `backend/app/core/path_guard.py`, `services/archives.py`, `enrichment.py`, `api/media.py`, `downloads.py` |
| Search and queue | `backend/app/services/search.py`, `jobs.py`, `models/asset.py`, `models/job.py` |
| Identity and agents | `backend/app/core/security.py`, `api/deps.py`, `auth.py`, `organization.py`, `mcp_server/server.py` |
| UI and verification | `frontend/src/pages/`, `frontend/src/components/`, `backend/tests/`, `.github/workflows/ci.yml` |

Short backend filenames in the table are relative to the preceding directory or `backend/app/`. Start each session by reading the ledger and checking actual Git state. If a safety invariant or acceptance test fails, contain the failure, preserve evidence and fix the cause before marking that capability verified.
