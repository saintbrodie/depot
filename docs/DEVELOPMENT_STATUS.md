# Depot development status

**M0–M4 are verified for the recorded synthetic workflows. M5 opt-in Automatic inventory and reviewed policy changes are fixture-verified.** Continue M5 with broader format and decoder-independence checks, mixed-source relationship evidence and nested byte rollups before changing new-connection defaults. The branch incorporates the discovery-first and local context plan at `e0acf94`. Read [the implementation plan](IMPLEMENTATION_PLAN.md), [contracts](ARCHITECTURE_CONTRACTS.md), [migration strategy](MIGRATION_STRATEGY.md), [coverage matrix](CAPABILITY_MATRIX.md) and [acceptance tests](MILESTONES.md) for the full scope.

## Observations at handover

- The checkout was on `main` at `a3827a1`, matching the local tracking reference before the documentation changes. No staged, unstaged, untracked or stashed application work was visible then. No remote fetch established remote freshness. Recheck the current checkout first.
- The earlier commits inspected were `6c240e7` and `24049b8`. The application includes a React frontend, a FastAPI backend, SQLite WAL and FTS5, Unreal discovery, a local thumbnail and ZIP cache, background jobs and seven MCP tools. These observations came from code inspection.
- The handover did not run a build, automated tests, migrations, the app, agent connections, model inference or library scans. No development branch was created. Treat any existing branch or later files as potentially newer work. Preserve uncommitted planning files when branching.
- The first implementation pass must record real commands, outcomes and visual evidence. Keep source library configuration local. No private paths, credentials or production catalog records belong in this file.

## Risk register from static review

| Risk and current evidence | Action and acceptance checks |
| --- | --- |
| [Startup](../backend/app/services/seed.py) and [Alembic 0001](../backend/alembic/versions/0001_initial_schema.py) both use live metadata | Test fresh and both legacy states, prevent schema drift and rehearse restore in M1.1 |
| [Discovery](../backend/app/services/discovery.py) can skip unreadable entries and [indexer](../backend/app/services/indexer.py) later marks unseen rows missing | Require positive coverage before negative reconciliation in M2.2 |
| [Image discovery](../backend/app/services/discovery.py) caps companion previews at 20 and [media](../backend/app/api/media.py) can return a source when a thumbnail is absent | Separate photos from previews, test missing cache and metadata in M3.1 and M3.4 |
| [Archives](../backend/app/services/archives.py) can truncate listings and skip unreadable ZIP inputs | Use complete authorized manifests and fail on missing required files in M4.1–M4.3 |
| [Embedding model](../backend/app/models/asset.py) has one vector per asset and [search](../backend/app/services/search.py) has a disabled provider | Store compatible text and visual generations separately and test ranking in M7.2–M7.3 |
| [Enrichment](../backend/app/services/enrichment.py) can send titles to public marketplace search during enrichment | Separate public lookups, test photo privacy in M7.4 |
| [REST dependencies](../backend/app/api/deps.py) and [MCP](../backend/app/mcp_server/server.py) reduce tokens to users, while MCP opens a local DB session | Centralize scope checks, preserve legacy contracts and test an isolated LAN client in M8.2–M8.4 |

## Milestone ledger

| ID | State | Evidence or next gate |
| --- | --- | --- |
| M0 | Verified | Git, isolated build, backend tests and synthetic desktop and narrow workflows passed. Development branch and handover commit created. |
| M1 | Verified on fixtures | Migration and backup rehearsal, source-context permissions, typed handlers and regression suite passed. |
| M2 | Verified on fixtures | Shared discovery paths, Unreal visual replay, interrupted scans and source integrity passed |
| M3 | Verified on fixtures | Photography, RAW and XMP, group and file organization, reviewed links, desktop and narrow workflows |
| M4 | Verified on fixtures | Exact, authorized folder bundles and standalone ZIP selection. Private ZIP job and cache acceptance. |
| M5 | In progress | Opt-in Automatic inventory, evidence, unknown fallback, kind/application facets, rescan, relocation, and reviewed policy changes verified on fixtures. Complete the remaining relationship, nested totals and representative format/decoder checks. |
| M6 | Pending | Operation-specific L2 visual and metadata checks, safe derivatives for diverse creative files |
| M7 | Pending | Independent host controls, incremental local context, semantic/visual matching, exact duplicate evidence, review and outbound privacy |
| M8 | Pending | Folder/catalog UI, smart collections, health, bulk corrections, compact agent context, scopes, seven legacy tools and LAN client evidence |
| M9 | Pending | Recovery, performance, private real-library verification, relevance and context-efficiency measurements, final limitations |
| S1 | Deferred | Optional native integration per named format after ordinary delivery and broad coverage |

## Capability and evidence ledger

Use one entry per operation and format. Follow the [state definitions](CAPABILITY_MATRIX.md). A code path can be implemented while real assets remain unverified. Replace or split the starting rows as tests run. Do not mark an entire family verified from one successful extension.

| Handler or service | Level and operation | State | Evidence boundary | Remaining work |
| --- | --- | --- | --- | --- |
| Unreal | L1 package discovery and existing downloads | Verified | Synthetic M0 and M2 parity | Later real-library checks |
| Unreal companion images | L2 WebP thumbnail | Verified | Synthetic package cover and browser replay | Later real-library checks |
| Existing directories | Whole-directory ZIP | Verified | Synthetic byte checks and junction exclusion | M4 selected membership and delivery limits |
| Cataloged folder and physical members | Explicit payload and attribution ZIP | Verified | M4.1 and ordinary delivery scope in M4.4. Synthetic bytes, rights, required input failures and desktop/narrow download action. | Member cataloging beyond photography uses the M5 registry. Manifest approval is through REST. |
| JPEG, PNG, WebP, TIFF and BMP | L1 catalog and L2 derivative preview | Verified | Independent format fixtures | Additional codecs and representative real libraries |
| JPEG and DNG | L2 camera metadata and orientation | Verified | Synthetic EXIF JPEG and generated RGGB Bayer DNG | Additional real cameras and RAW containers |
| DNG | L2 embedded JPEG preview | Verified | Embedded 8×6 JPEG produces an oriented 6×8 WebP while preserving 16×12 source dimensions | Additional real cameras and RAW containers |
| CR3 without a compatible preview | L1 catalog fallback | Verified | Synthetic unavailable-decoder path | Representative real CR3 contents |
| Proprietary RAW decoding | L2 native decoder or developed preview | Unsupported in pilot | Catalog and authorized companion preview remain available | Optional, separately verified decoder |
| XMP | L1 sidecar association and L2 allowlisted metadata | Verified | Synthetic sidecar, revision refresh, parser rejection and original bytes | Additional representative XMP producers |
| Standalone ZIP with stored or deflated entries | Selective archive extraction | Verified | M4.2–M4.4 synthetic files and two-width browser replay. Explicit source export grant and known license required. | Representative real archives and M8 LAN/MCP delivery integration |
| Split, encrypted and ZIP64 central directories, RAR and 7z | Selective archive extraction | Unsupported | Current selected-delivery reader accepts bounded, single-volume classic ZIP. Existing whole-source delivery remains available where authorized. | Verify each additional reader before advertising it |
| Proprietary projects | L3 native extraction | Deferred | Outside initial release | S1 per supported adapter |
| Mixed creative roots | Opt-in Automatic discovery and generic L1 fallback | Verified on fixtures | Stable IDs, excluded paths, independently usable items, authorized classification and keyword filters, and Unreal descriptor/archive evidence on the initial messy share | Broader operation evidence and default switch |
| Existing connection policy | Reviewed Automatic conversion and scoped Unreal hints | Verified on fixtures | Explicit confirmation, stale preview rejection, package overlap refusal, identity preservation and no implicit scan | Automatic-to-legacy transitions and representative real-library checks |
| PDF, PSD, PSB, Blender, WAV, DDS and OpenType fixture headers | L1 identification from signatures | Verified on fixtures | Synthetic signatures and evidence. A PDF signature overrode a misleading JPEG extension. | Representative real files and format-specific L2 |
| SVG, POTX, MOGRT, MXF and MSI/DLL fixtures | L1 tentative extension inventory | Verified on fixtures | Synthetic files, explicit software opt-in, and continued catalog visibility with unsupported previews | Decoder and compatibility evidence, application-specific L2 |
| Unity, After Effects, Premiere, Substance, Resolve, DNG, LUT and brush fixture names | L1 tentative extension mapping | Implemented | Parameterized classifier assertions for one representative extension per row in `test_automatic_catalog.py` | Per-format representative scans and operation-level verification |
| JSON and supported workflow structure | L1 local data/workflow distinction | Verified on fixtures | Bounded JSON, matching node/link structure and ordinary JSON in one root | Representative workflow schemas and independently verified L2 |
| Design and documents | Safe bounded L2 previews and metadata | Planned | No format-specific evidence yet | M6.4 |
| Local intelligence | Incremental retrieval evidence, semantic/visual and exact duplicate matching | Planned | Existing photo metadata is not AI evidence | M7.6–M7.7 |
| Human discovery | Folder view, smart collections, scoped health and bulk corrections | Planned | No recorded acceptance run | M8.5 |
| Agent discovery | Compact authorized context API/MCP and progressive detail | Planned | Legacy MCP is not context-pack verification | M8.6, M9.5 |

## Product direction amendment (2026-12-23)

The approved goal is discovery across disorganized, heterogeneous creative storage for humans and agents. Libraries represent storage and authorization roots; automatic mixed discovery becomes the new-connection default after M5 verification. Specialized detection stays optional; never silently reclassify existing sources or trigger broad scans. Use synthetic messy-share fixtures, not real organizational names or private assets. Preserve precise ordinary delivery in M4 before expanding coverage.

M5–M9 now include the acceptance IDs M5.4–M5.5, M6.4, M7.6–M7.7, M8.5–M8.6 and M9.5. The local-model pipeline builds reusable retrieval evidence and bounded context for agents while keyword search works independently. Smart collections, health, duplicates, virtual classification and progressive retrieval are planned features. Actual usage reduction and semantic relevance must be measured. The architecture contracts specify permission, provenance, review, scope/budget, local-only inference and migration safeguards. This is a documentation-only change; no implementation, tests, inference, production migration or real library validation occurred in this amendment. Previous execution evidence stays unchanged.

## Update after every execution slice

Record a dated entry with the following fields. Keep the latest resume instruction at the top of this file.

- Commit or working revision, milestone and acceptance IDs, responsible area and changed files.
- Exact reproducible commands, sanitized environment class and tool or model versions. Include pass, failure and skip counts and any missing dependencies.
- Visual checks and artifact references using synthetic data. Distinguish simulated, local, LAN, real-client and real-library results. Keep sensitive evidence outside Git.
- Migration or backup evidence, safety checks, capability state changes, regressions and decisions. List unverified, blocked, deferred and unsupported items with reasons.
- Next safe action and prerequisites. Update [the plan](IMPLEMENTATION_PLAN.md) and linked contracts when decisions change. A documentation update does not certify the application.

## Execution log

### Reviewed Automatic policy changes (2026-12-23)

- **M5.4.** Administrators can preview an existing connection's proposed Automatic inventory, exclusions, mixed or Unreal hint, and source-relative hint overrides. Confirmation is bound to the current catalog and observed source and expires after 15 minutes. The workflow refuses a changed source, incomplete coverage or an overlapping existing package boundary. Apply updates discovery configuration and records an audit event. A full index scan remains a separate action.
- **Fixture evidence.** Converted a photography connection and kept its original asset UUID and manually edited title. An Unreal payload header corroborated one hinted folder. A more specific Automatic override left the ordinary file independent. Applied an exclusion and immediately denied search, detail and original retrieval while retaining the source and catalog identity. A legacy standalone photo that would be absorbed by a new package caused the overlap preview to withhold confirmation.
- **Verification.** Python 3.12.13 and pytest 8.4.2 ran `python -m pytest tests -v -ra` in the disposable checkout with **97 passed, zero skipped** and the existing Starlette warning. The Node 20.20.2 production build passed. The policy workflow uses existing configuration and audit tables. No migration is required.
- **Visual.** Chromium and Playwright 1.58.2 exercised policy hints, an exclusion, preview, explicit confirmation and continued zero indexed assets at 1440×900 and 390×844. The final dialog footer fit at both widths without page errors or overflow. Private synthetic captures and logs are in `m5-policy-evidence`.
- **Resume.** Complete the remaining M5.1 per-format operation evidence, M5.2 mixed-project variants and correct nested totals, M5.3 decoder comparison, and M5.5 contextual facets and independent component search. Keep Automatic opt-in until its default-switch evidence is complete. M6–M9 are pending.

### Opt-in Automatic inventory (2026-12-23)

- **M5.1, initial M5.4–M5.5.** Automatic inventories eligible loose files alongside corroborated Unreal packages through the shared observation entry points. A bounded format signature outranks the filename. Extension-only classification stays tentative. Unknown files retain source identity and original download. A generic ZIP with Unreal-style wording stayed generic. A ZIP with a matching project and Content layout and a directory with a corroborated project descriptor were both recognized. No software, embedded workflow or project was executed.
- **Catalog and scope.** New Automatic connections can set source-relative exclusions and opt into inert software inventory. The fixture checked dry-run isolation, stable rescans, targeted reindex, relocation, unsafe link exclusion, unchanged source bytes and write times, and a preserved manual category. It also checked distinct IDs for the same basename and bytes, independently authorized kind and application facets, and no results or facet values from a denied library. Ordinary keyword search and retrieval ran with AI and outbound HTTP disabled.
- **Verification.** Python 3.12.13 and pytest 8.4.2 ran `python -m pytest tests -v -ra` with **94 passed, zero skipped** and the existing Starlette dependency warning. The Node 20.20.2 production frontend build passed. The new mode uses existing additive catalog fields and the connection configuration. It requires no schema revision or migration of pre-existing library modes.
- **Visual.** Chromium and Playwright 1.58.2 exercised new Automatic connection setup, exclusions, dry-run counts, the scan and both gallery filters at 1440×900 and 390×844. The initial narrow run exposed a filter drawer close button obscured by the wrapped navigation. The repaired drawer closed successfully and showed the filtered result. Both final widths passed without page errors or horizontal overflow. Private captures and logs are in `m5-automatic-evidence`.
- **Resume.** Keep Automatic opt-in. Implement the explicit policy preview, compatibility and confirmation flow before allowing updates to existing Automatic exclusions or conversion of a legacy connection. Then verify specialized hints and subtree overrides, additional real format coverage, proposed variants, accurate nested totals and M5.3 decoder independence. Proceed to M6 only after the remaining M5 checks pass.

### Selected ZIP components and private jobs (2026-12-23)

- **M4.2.** A bounded classic ZIP central directory provides stable container-specific member IDs. The selected files and recognized license/attribution files from their directory ancestry are packaged with unchanged bytes. The reader refused a foreign member ID, a reserved filename, case collision, link, oversized expansion, truncated archive and an encrypted-entry flag. A CRC failure produced a failed job with no artifact or scratch file. No additional archive tool is required.
- **M4.3.** SQLite serializes equivalent requests. The worker uses a separate export lane and stages files in private scratch before publishing. Tests exercised concurrent request deduplication, completed-cache reuse, orphan recovery through a worker restart, cancellation, eviction, expiry, retry, source revisions, license changes and token revocation. The owner could poll after the dashboard cutoff. Another user or another token on the same account received 404. Global job lists exclude the private jobs. Folder bundles remain bounded synchronous streams from disposable scratch.
- **M4.4.** Search can list visible ZIP members. Requesting and polling extraction requires export scope, explicit source export permission and a known license. Fetching results also requires download scope and a fresh source revision and authorization check. Tests denied restricted members through both the legacy manifest and intact download routes. Existing MCP tool signatures remain unchanged. LAN and real MCP export verification belong to M8.
- **Verification.** Node 20.20.2 `npm run build` passed. Python 3.12.13 and pytest 8.4.2 ran `python -m pytest tests -v -ra` in a disposable copy with generated sources and guarded outbound HTTP. **83 passed, zero skipped**, with the existing Starlette warning. Fresh and legacy rehearsals reached `0005_zip_exports`. Chromium and Playwright 1.58.2 tested selection, filtering, job completion and retrieval at 1440×900 and 390×844 without page errors or horizontal overflow. Private captures are in `m4-zip-evidence`. No production reads, writes, migrations or inference ran.
- **Resume.** Implement broad L1 Automatic inventory in M5 using synthetic mixed roots and preserve the existing library discovery modes. ZIP member IDs are addressable under their container. Global content search, optional archive adapters and native project export remain separate. The current ZIP UI requires a known source license and explicit export grant in the catalog. Source policy administration and LAN API/MCP acceptance remain later work.

### Approved folder bundles (2026-12-23)

- **M4.1.** Administrators can approve an exact manifest by catalog ID. The manifest stores required relationship IDs and keeps a missing or revoked member from becoming an omitted ZIP entry. The route validates source paths and builds into bounded private scratch, verifies source revisions and repeats authorization before streaming. Only approved payload and attribution files enter the ZIP. Source files retain their original bytes and timestamps. The existing Unreal download route remains available.
- **M4.4, ordinary folder delivery.** A download-only token retrieves the bundle. An export-only token cannot retrieve it. The details page offers the action only when its required members pass access checks. The acceptance fixture discovers the two map PNGs through the mixed photo pilot. It seeds the folder anchor and attribution record while broad cataloging remains pending.
- **Migration.** `0004_folder_delivery` adds one manifest table. The isolated upgrade from `0003_photo_groups` ran twice, retained the earlier photo group and left the new table empty. Previous legacy, interrupted upgrade and backup checks ran through the new head. An initial run found that Windows reports different ctime values on a file descriptor and its path. The guarded comparison now uses matching file identity, size and write time on Windows and includes ctime on POSIX.
- **Verification.** Node 20.20.2 `npm run build` passed. Python 3.12.13 `python -m pytest tests -v -ra` passed with **69 passed, zero skipped** and the existing Starlette warning. The suite checked missing inputs, member deletion and rights revoked after staging. Isolated Playwright 1.58.2 Chromium at 1440×900 and 390×844 rendered and downloaded the bundle from the detail page. Private synthetic captures are in `m4-folder-evidence`. Production was outside the run.
- **Resume.** Implement the ZIP manifest and selective extraction path with independent export authorization, durable private status and revision-aware cache tests. Folder output currently streams from per-request scratch. Reusable results, reconnectable jobs and cache invalidation are still open under M4.3.

### Independent foundation review (2026-12-23)

- **M0.1.** Fetched the remote and fast-forwarded from `4e6ca71` to the requested `e0acf94`. This advanced only the six planning documents. Git showed a clean worktree, no stash and a single worktree.
- **M0.2, M1–M3.** From a disposable source copy without project environment files, ran `npm run build` with Node 20.20.2 and `python -m pytest tests -v -ra` with Python 3.12.13, pytest 8.4.2 and outbound HTTP transports blocked. Reused the isolated dependency install. The upstream revision passed 64 tests, zero skipped. The fixes passed 65 tests, zero skipped. One existing Starlette TestClient deprecation warning remains.
- **Foundation fixes.** Original downloads encode attachment names outside safe ASCII and retain exact bytes and Range responses. A Unicode JPEG regression test verifies both forms. Downloads reject special filesystem objects. The primary navigation and asset detail tabs wrap at narrow widths.
- **M0.3, M2.1, M3.2–M3.4.** Replayed Unreal and photography in loopback Chromium with Playwright 1.58.2 at 1440×900 and 390×844. Verified saved Unreal filters, favorite persistence, a 640-pixel preview, scan preview and job, exact Unreal ZIP, RAW delivery via a JPEG thumbnail, group and file organization, and persistent review decisions. Visually checked the previously clipped labels and confirmed no horizontal page overflow. Private synthetic captures and command logs are in `foundation-resume-evidence`. Production and real libraries were outside the review.

### Baseline at `a3827a1`

- **M0.1.** Compared local branches, worktrees, stashes, status and both diffs. Only the six handover documents were untracked. No changes were stashed or reset. The local tracking ref matched the baseline. Remote freshness was not checked.
- **M0.2.** Ran from an archive of the baseline with no project environment files. Used an isolated Node 20.20.2 binary, npm 10, `npm ci` and `npm run build` (exit 0). Installed `requirements.txt` in a disposable Python 3.12.13 environment via `uv pip install -r requirements.txt`. Ran `pytest tests -v -ra` with a disposable base directory, guarded HTTP transports and synthetic source fixtures. Result was 13 passed and zero skipped, including the built SPA route. One dependency deprecation warning remains. The first sandboxed run could not list its temp directory. The isolated rerun passed with approval.
- **M0.3.** Inspected the synthetic loopback app with Node 20.20.2, Playwright 1.58.2 and Chromium headless build 1208 at 1440×900 and 390×844. The Unreal 5.4 filter and favorite survived reload. The details rendered a 640-pixel WebP. The scan preview found one asset, one version and one local preview. The full scan completed and appeared in Admin Background Jobs. The authorized download matched the fixture ZIP byte for byte and the unauthenticated request returned 401. No page errors or horizontal page overflow. The narrow navigation clipped the Admin label and the details tabs clipped Internal Notes. Six screenshots numbered 01–06 in the private baseline evidence folder record these screens.
- **M0.4.** Confirmed the original working state before creating `feature/universal-catalog` with `git switch -c`. Committed the handover as `14651a9`.
- **M1 preparation.** Captured 70 SQLite schema objects, excluding generated FTS shadow tables and the Alembic ledger, from a disposable instance running the baseline models. The production database and original libraries were outside this rehearsal.

### Catalog schema and migration rehearsal

- **M1.1.** Added frozen SQLite schema definitions, the additive `0002_catalog_foundation` revision and shared Alembic validation for startup and offline maintenance. Existing user and asset tables retain their keys and rows. Backfill registers each previous asset and occurrence under its original UUID. The schema is present for source policies, application links, relationships and scan coverage. Application enforcement and discovery integration are still pending.
- **Verification.** The isolated Python 3.12.13 suite ran `pytest tests -v -ra` with the baseline's built frontend and blocked outbound HTTP. It reported 21 passed and zero skipped, including eight migration scenarios. The tests verify exact protected rows, versioned and unversioned recovery, WAL-aware backup and restore, drift and active-process rejection, interruption during DDL and after backfill, retry, FTS visibility, integrity and foreign keys.
- **CLI.** On a separate empty disposable database, ran `python -m alembic upgrade head` twice and `python -m alembic current`. The reported head was `0002_catalog_foundation`. Production has no migration or verification evidence.
### Rights and handler contracts

- **M1.2.** REST and MCP evaluate search, preview and download grants against the owning library and physical occurrence. Search applies the policy before the FTS result limit. Related results, shelves, collection counts, facets, jobs and cached previews respect the same source boundary. A synthetic shared occurrence and identical copy retain separate owners, licenses, provenance and rights. A cached preview was denied after source permission changed. Legacy read maps to search and preview. Token administration requires a browser session, and an invalid bearer never uses guest fallback.
- **M1.3.** Added typed read-only handler inputs, capabilities, observations, coverage, rights and artifact requests. Fixtures verify L1 discovery without an optional adapter, L2 metadata without native export, bounded reads and refusal to reconcile partial or excluded paths.
- **Verification.** The isolated Python 3.12.13 regression suite ran `pytest tests -v -ra` with a built frontend, synthetic sources and guarded outbound HTTP. Result was 36 passed and zero skipped, with the existing Starlette dependency warning. No production scans, access policy changes or migrations ran.
### Shared discovery and Unreal behavior

- **M2.1.** Dry run, scan, targeted reindex and relocation use the same Unreal boundary rules. The nested multipart test checks matching IDs and part membership through reindex. The relocation test confirms that a missing version retains its ID and receives a missing status after a complete observation. A previously standalone archive keeps its identity and availability when its parent qualifies as a wrapper. The legacy classifier can still show the newly detected wrapper alongside that surviving archive.
- **M2.2.** Scan coverage records cancellation, timeout, denied enumeration and other gaps. Incomplete observations do not mark unseen assets or versions missing. Complete scans check that an unseen physical source has actually disappeared. Relocation refuses incomplete observations. Tests cover a late interruption and subsequent healthy recovery.
- **M2.3.** Fixtures checked names, bytes and modification times before and after dry run, preview generation and delivery. A Windows junction was excluded from discovery and from the ZIP, and the sibling it pointed to was untouched. App startup validates output locations before creating cache directories.
- **Verification.** Ran the complete staged M2 snapshot under Python 3.12.13 with a built frontend and blocked outbound HTTP. The result was 46 passed, zero skipped, and one existing dependency warning. Browser replay at 1440×900 and 390×844 verified dry run, scan job, saved Unreal version filter, favorites, WebP preview and byte-identical authorized download. The baseline narrow navigation and detail-tab clipping remains. Six private screenshots record the replay.

### Photography pilot

- **M3.1.** A mixed synthetic scan cataloged more than 20 independent photos, preserved the Unreal cover and grouped one corroborated RAW and camera JPEG pair. The TIFF edit stayed independently searchable and linked to its original. An ambiguous JPEG remained separate, and a reused filename in another folder stayed unrelated. Dry run reported proposed links without creating rows or review tasks.
- **M3.2.** The JPEG retained its file ID, direct favorite and tag after its RAW arrived. Tests exercised a separate photograph favorite, shared tags and a personal collection. RAW and JPEG filters returned the correct physical download, including RAW delivery when its card used a JPEG preview. One-result pages, library facets, totals and edit independence were verified.
- **M3.3.** Approval and rejection each survived repeated reindexing and produced an audit event. A non-admin was denied. Changed evidence required fresh review and left the earlier decisions recorded. Browser approval and rejection of two generated edits survived a rescan, with both edits still individually searchable.
- **M3.4.** Verified original dimensions, camera data, orientation, EXIF exposure, color space, XMP provenance and XMP-only refresh. A revised source generated a different bounded WebP. A preview-only token could read the derivative and received 403 on the original download. A missing derivative returned 404 even with source and remote fallback fields populated. Original fixture file bytes and modification times were preserved.
- **Verification.** Python 3.12.13, isolated SQLite and synthetic files, guarded outbound HTTP, `pytest tests -v -ra` reported **64 passed, zero skipped**. The one Starlette TestClient dependency warning also appeared at baseline. Migration rehearsals included `0002_catalog_foundation` to `0003_photo_groups` with existing source grants retained. The final Node 20.20.2 production build passed.
- **Visual.** Chromium with Playwright 1.58.2 exercised scan preview, paginated gallery, RAW filtering, photograph and file organization, exact original download and review. Final selected-file navigation and exact RAW download passed at 1440×900 and 390×844 with no page errors or horizontal overflow. Private evidence in `depot-m3` includes the photo panel at both widths and the review queue. The prior narrow navigation and detail-tab label clipping remains.
- **Boundary.** These checks used generated sources and disposable databases. Production data and network originals were outside the test. Proprietary RAW development and unsupported decoder previews remain outside the pilot. M4 has no implementation from this slice.
