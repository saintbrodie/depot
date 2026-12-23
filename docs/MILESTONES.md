# Milestones and acceptance tests

[Plan](IMPLEMENTATION_PLAN.md) · [Architecture contracts](ARCHITECTURE_CONTRACTS.md) · [Migration](MIGRATION_STRATEGY.md) · [Coverage](CAPABILITY_MATRIX.md) · [Evidence ledger](DEVELOPMENT_STATUS.md)

Each ID is an acceptance scenario to execute or automate. These are specifications, not claims that a named test already exists. Keep a mapping from ID to actual test or visual evidence in the ledger. A milestone needs its required checks and relevant regression tests. Carry failures and skipped checks forward explicitly. Optional capability failures limit the advertised matrix.

## M0 · Baseline and safe branch

**Entry** — Read the handover before opening the app. Do not start a production launcher, point the service at an existing database or crawl a library to discover its contents.

- **M0.1** Inspect `git --no-optional-locks status --short --branch`, `git log -5 --oneline`, `git branch -avv`, `git worktree list`, `git stash list`, staged and unstaged diffs and untracked files. Identify the planned handover files separately from unrelated work. Preserve everything. Check actual state again before branching. No forced checkout, reset, clean, automated stash or branch reuse.
- **M0.2** In a disposable development copy or isolated test environment, match [CI](../.github/workflows/ci.yml). Use Node 20 and Python 3.12. Install dependencies into isolated locations. From `frontend/` run `npm ci` and `npm run build`. From `backend/` use the isolated interpreter for `python -m pip install -r requirements.txt` and `python -m pytest tests -v -ra`. Build first so the SPA check has a bundle. Record versions, exit codes, failures and skips. The reviewed tree contains 13 test functions and no frontend test script. Recount instead of hardcoding a pass total.
- **M0.3** Inspect the built app on loopback using only generated fixtures. Capture sanitized evidence of the Unreal library, saved filters, details, preview, favorite, authorized download, admin jobs and dry run. Exercise desktop and narrow widths. Record pre-existing failures separately. Repeat after each affected change.
- **M0.4** Once safe, create a dedicated branch such as `feature/universal-catalog` from the verified base with `git switch -c` and an unused name. Preserve the planning documents. If the checkout is busy, use an isolated worktree and explicitly carry forward only the approved documents. Do not abandon unrelated changes. Record base, branch, initial evidence and the first small commit in the ledger.

**Isolation before Python imports** — Use a clean process with no production environment or project/working-directory `.env` files in the test copy. Do not move or edit the user's originals. Set `DEPOT_DATA_DIR` to a new temporary directory, `DEPOT_DATABASE_URL` to a SQLite URL inside it, `DEPOT_DEFAULT_UNREAL_PATH` to a separate synthetic fixture root and `DEPOT_DEFAULT_UNREAL_UNC` to empty. Set loopback host, LAN exposure off, temporary test credentials, semantic provider disabled and enrichment off. Verify the resolved paths before app startup. Guard against outbound requests with mocks or an isolated network during tests. The enrichment flag alone is insufficient. The app loads settings before pytest fixtures can rebind the database. Keep the frontend build adjacent to the backend in the test copy.

## M1 · Identity, rights and upgrade path

**Depends on M0.** Freeze contracts before parallel implementation. Start with a legacy database and two synthetic projects using the same texture bytes under different rights.

- **M1.1** Exercise all rows in the migration starting-state table. Run upgrades twice and simulate interruption. Verify backup restore, ID sets, user associations, FTS results, integrity, zero foreign key violations and no source access during upgrade.
- **M1.2** Use an actual shared occurrence plus a separate byte-identical copy in another library. Assign different owners, license references, provenance and download permissions. Confirm links preserve both sources. A user limited to B cannot discover A through details, counts, suggestions, matches, search, cache or downloads. A grant on A never increases B access.
- **M1.3** Define typed handler, item, rights, job and capability records. Contract-test one fake handler with L1 only and another with L2 but no L3. A missing adapter must preserve search and give an accurate capability reason. Confirm server authorization checks exist before exposing new operations.

## M2 · Unreal parity and resilient discovery

**Depends on M1.** Wrap current behavior before extending it.

- **M2.1** Compare the same Unreal fixtures before and after routing discovery through the registry. Match titles, categories, versions, packages, plugins, VaultCache, shortcuts, multipart associations, companion previews, search results, file bytes, Range responses and existing IDs. Confirm dry run, scan, single reindex and relocation agree on boundaries.
- **M2.2** Simulate an offline root, interrupted enumeration halfway through, denied subtree, scan cancellation, timeout and incomplete relocation. No unseen records or versions become missing from incomplete coverage. Reconnect and repeat. Only a complete healthy scan may flag confirmed absence. No automatic deletion.
- **M2.3** Compare original file names, bytes, timestamps and directory membership before and after indexing, preview and delivery. Include a read-only root, unsafe link, overlapping output path and an unselected sibling library. No source writes, external traversals or generated files in originals. The scan preview leaves no persistent records.

## M3 · Photography and review pilot

**Depends on M2.** Use synthetic originals with known metadata and orientation. Use a redistributable or privately authorized representative RAW for decoder checks. A renamed placeholder only verifies catalog fallback.

- **M3.1** Index more than 20 standalone images, an Unreal cover, one JPEG with a confirmed RAW and XMP pair, a finished TIFF edit, an ambiguous edit and another folder with a reused filename. Expect no 20-file cap, one card per confirmed original pair, a linked independent edit, an independent uncertain image and unchanged Unreal cover behavior.
- **M3.2** Star a JPEG, rescan after adding its RAW, then use a shared favorite and collection plus a JPEG-only tag. Filter by RAW, then JPEG. Verify correct member delivery, persistent IDs, direct and inherited labels, independent edit organization and no accidental changes to hidden files. Test one result per page and matching totals across library filters.
- **M3.3** Approve and reject ambiguous links in separate runs. Require administrator privileges and an audit event. Reindex unchanged sources twice. Confirm decisions persist and no duplicate suggestion appears. Changed evidence must not silently grant new membership. Previewing a scan creates no reviews.
- **M3.4** Verify orientation, original dimensions, available camera and color fields, bounded cached previews, removal of location metadata from derivatives and XMP-only refresh. Replace an image at the same path. Verify a new preview. Simulate unavailable decoder and missing thumbnail. Preview-only callers never receive original bytes or external redirects. Inspect gallery, detail panel, file controls and review queue visually.

## M4 · Ordinary component delivery

**Depends on M2 and the pilot file model in M3.** Use a folder and ZIP containing a known pair of material maps, an unrelated clip, a preview and a required attribution file. Add an unapproved candidate.

- **M4.1** Search and retrieve one eligible component independently. Verify exact bytes. Request the group and compare its member names and contents to the expected payload and attribution. Confirm no preview, unrelated sibling or pending candidate enters the bundle. Preserve authorized whole-package Unreal delivery.
- **M4.2** Select a ZIP member through a stable ID. Test another container's member ID, unsafe names, duplicate normalized paths, links, oversized expansion, truncated listing, unreadable required input, encrypted or incomplete archive and an unavailable optional tool. Fail safely with no partial publication or writes to the source. Exercise each additional advertised archive format separately.
- **M4.3** Submit concurrent requests, repeat a cache hit and retry after a worker restart. Expect one active equivalent job and a complete result. Change a source, membership or license, then retry. Reauthorize and invalidate stale results. Test cancellation, eviction, revoked permissions and expiry. Verify denial does not leak a second source's existence.
- **M4.4** Check download-only packaging of unchanged folder files versus extraction and conversion with export scope. A caller with export alone cannot fetch generated bytes. No specialist project tool is required for these cases.

## M5 · Breadth of catalog coverage

**Depends on M3 and M4.** Use the format matrix as a parameterized coverage inventory. Complete broad L1 coverage before specialist native integrations.

- **M5.1** For every target family, record actual extensions and representative fixtures. Verify discovery, stable rescan, format, asset type, application filters, source and authorized access in both typed and mixed contexts. Include unknown, corrupt, unsupported proprietary and misleadingly named files. Preserve the generic fallback.
- **M5.2** Test mixed projects with reused textures, screenshots, proxies, unrelated media and multiple compatible applications. Verify relationship reasons in scan preview and review decisions on real scans. File organization and source rights remain independent. Report total bytes without double counting nested components.
- **M5.3** Compare an installation with optional decoders disabled to one with them available. Catalog entries remain present. Record L1 evidence per format and separate unverified L2 and deferred L3 entries. Do not infer deep support from extension recognition.

## M6 · Enhanced previews and technical metadata

**Depends on M5.** Use local tools such as FFmpeg and ffprobe where appropriate. Keep processing budgets configurable.

- **M6.1** Check image thumbnails, a video poster and contact sheet against known frames, duration and dimensions. Exercise proxy opt-in. Verify playable audio and waveform alignment with known duration and channel count.
- **M6.2** Inspect an interactive glTF/GLB model, texture map set, HDRI preview, font glyph sheet and available marketplace or companion media. Verify missing dependencies and safe local resource handling. If Blender rendering is enabled, verify isolation, no embedded script execution and enforced timeout.
- **M6.3** Run representative media through bounded workers. Verify concurrency ceilings, scratch cleanup, disk limit, cancellation, stale input replacement and recovery from missing tools. Visually inspect every advertised preview on desktop and narrow layouts. Report unsupported operations individually.

## M7 · Local AI and independent LAN inference

**Depends on M6.** Begin with two controllable provider doubles. Repeat supported calls with real authorized providers and record what actually ran.

- **M7.1** Configure host A for two embedding jobs at once and host B for one vision job in a separate time window. Set different input budgets and timeouts. Test immediate, scheduled and manual modes using a controlled clock. Confirm no dispatch outside windows, capacity or approved destinations. Pause A and verify B remains operable. Check schedules after restart and time changes.
- **M7.2** Enable embeddings, ingest a small photo set, rescan twice, change one image, edit only its title and change one model revision. Count requests per modality. Unchanged inputs get no repeat work. A title edit triggers no vision job. Incompatible vectors are never compared. Simulate outage, cancellation, bounded retries and recovery. Basic browsing and keyword search continue.
- **M7.3** Verify keyword, semantic, hybrid, image-query and similarity retrieval with deterministic rankings. For two ranked lists [A,B] and [B,C], B should win Reciprocal Rank Fusion with k = 60. Confirm allowed hits survive filtering, pagination and a dominant unrelated library. Verify no inaccessible items appear in results or totals.
- **M7.4** Inspect mocked outbound payloads for private fields, GPS, source paths, original files and credentials. No public requests for photographs, even on bulk enrichment and resumed jobs. Check separate authorized Unreal lookups. Verify review approval, rejection, provenance, changed inputs and protected human edits.
- **M7.5** Record adapter, operation, model and transport evidence separately for Ollama and LM Studio. Exercise an actual second LAN machine when available. A local mock cannot establish real LAN or model support. Report unavailable services explicitly.

## M8 · Universal interface and authorized agents

**Depends on M7.** Run against a disposable server with an administrator, an artist, a visitor and independently scoped tokens.

- **M8.1** Inspect cross-library search, category, format and application filters, saved Unreal preferences, contextual details, group and file actions, processing progress and review queues. Preserve the logo and existing design system. Verify empty, offline, denied, loading and failed states with keyboard and pointer.
- **M8.2** For every scope in the contracts, test allowed and denied requests through REST and MCP. Include expired, invalid, revoked, empty and legacy tokens, session and visitor fallback, denied source rights, read-only tokens, role checks, token issuance and permission changes after a job starts. Search alone cannot fetch previews. Preview cannot retrieve originals. Admin scope alone grants no file access.
- **M8.3** Run all seven existing tools through real stdio transport as well as existing direct tests. Verify compatible fields, legacy local admin source lookup and default LAN path denial. From a separate client without database or share access, search by natural language, inspect permitted metadata and bounded preview, get an authorized download and verify bytes. Document placeholder-only setup.
- **M8.4** Request an export, wait beyond the current 15-second dashboard window, poll by private job ID and retrieve the result after reauthorization. Deny another caller's job access and ensure global job lists do not leak private payloads. Record actual MisoMaker verification separately from a generic client.

## M9 · Release evidence

**Depends on M0–M8.** Preserve the current production service throughout rehearsals.

- **M9.1** Repeat the complete build, tests, migration rehearsal and recovery on a new disposable installation. Verify source integrity, policy restrictions, service restart, offline recovery and cancellation under load. Record failure recovery and unresolved regressions.
- **M9.2** Compare the same synthetic workload and hardware class to the baseline. Record item counts, cold and incremental scan times, search p50/p95, peak memory, queue latency, cache use, error rate and host concurrency. Verify configured ceilings and document regressions. Agree deployment budgets from measurements before a readiness claim.
- **M9.3** With explicitly selected read-only subsets only, verify representative Unreal and photo assets using isolated app state. Inspect results visually and compare source contents before and after. Record evidence per family. If access, model, tool or client verification is missing, label that boundary unverified.
- **M9.4** Review migration and rollback evidence, rights and scope tests, end-user documentation, LAN setup, known limitations, matrix and sanitized Git diff. Record supported operations and unresolved risks. Production rollout and any live migration remain separate from this implementation gate.

## S1 · Optional specialist integration per format

**Deferred beyond initial completion.** Start only after broad coverage and reliable ordinary extraction, for a named format with a safe tool, usage rights and representative examples. Require a known native component, dependencies and attribution, isolated tool execution, verified fidelity, exact selected content, unchanged originals, failure recovery, provenance and authorized delivery. If the required guarantees cannot be met, retain L1 or L2 and mark that native operation unsupported.
