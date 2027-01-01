# Creative libraries in Depot

**Implementation handoff for Sol 6.2 · Proposed work · 30 December 2026**

Start with **C1, add a parent without rescanning its existing children**. Work through the slices below in order of dependency. Each slice ends with a usable build, tests, and a short evidence entry. [Acceptance fixtures and handoff checklist](CREATIVE_LIBRARY_ACCEPTANCE.md) gives the exact scenarios and commands. No application change, live import or provider approval is implied by this plan.

## The outcome

An owner already manages an Unreal library. They choose its parent in Storage. Depot recognizes the child, shows who manages it, and skips it before any scan. The owner can select all remaining folders, pick a few across several drives, and change their mind later. Artists see one searchable library with meaningful products and individually retrievable files. Every product works offline. An owner can identify a public listing, review new information and undo the association.

Design for arbitrary collections. Treat folder names and vendor layouts as evidence, never installation defaults. A file can be useful even when its application, ownership, product or preview is unknown.

## Start here on the shared checkout

1. Inspect `git status --short --branch`, `git diff --stat`, untracked files and the actual Alembic head. Planning baseline was `feature/universal-catalog` at `cc0ffaa` **plus local changes**. Preserve those files. A clean checkout of that commit omits work described below.
2. Read [consolidation contracts](CONSOLIDATION_PLAN.md), [identity rules](CATALOG_IDENTITIES_AND_MIGRATION.md), [discovery and delivery](DISCOVERY_RETRIEVAL_AND_DELIVERY.md), [release gates](IMPLEMENTATION_ROADMAP_AND_RELEASE_GATES.md) and the [corrective ledger](../POST_CONSOLIDATION_LEDGER.md). C-numbers below describe additional engineering slices. They do not renumber existing phases or supersede release gates. Use [release evidence](../RELEASE_EVIDENCE.md) for dated results on its pinned revision only.
3. Reconcile local `0014_asset_routes` and its frozen SQL with `services/schema.py`. The published pilot used `0013_inference_policy`. Preserve permanent links, custom covers, access modes, manual web sources and AI controls. Run baseline tests on disposable state, recording existing failures separately.
4. Start C1 with a failing containment test. Do not migrate, scan, enrich or reconfigure a live library as part of implementation. Use generated inputs with the same structure. Keep the production database, credentials, filenames and network paths out of fixtures and logs.

Paths beginning with `services/`, `models/`, `api/`, `core/` or `mcp_server/` are under `backend/app/`. UI paths start at `frontend/src/`. File names and routes labeled proposed are design choices.

### What exists and what to extend

| Area | Current implementation | Gap to close |
|---|---|---|
| Connect | `pages/StorageLibrariesPage.tsx`, `components/FolderBrowserModal.tsx`, `api/libraries.py` | One folder, browse results capped at 250, exclusions hidden in Advanced, immediate scan selected by default. No up-front overlap workflow. |
| Scope | `services/automatic_discovery.py`, `discovery_policy.py`, `catalog_access.py` | Automatic supports 64 relative exclusions, runtime filtering, software opt-in and subtree hints. Existing preview/apply is for a saved library. SQL and scanner rules must evolve together. |
| Scanning | `services/handlers.py`, `indexer.py`, `scan_process.py`, `source_observations.py` | Supervised jobs and committed batches exist. Discovery assembles a collection before indexing. Process-local observation reuse targets select Linux filesystems. A durable NAS traversal checkpoint is separate work. |
| Catalog | `models/catalog.py`, `services/catalog.py`, `search.py` | Items, occurrences, products, groups, child products, memberships, decisions and field provenance exist. Several virtual-item paths specialize in sequences. |
| Formats | `services/handler_contracts.py`, `creative_formats.py`, `platform_adapters.py`, `media_inspectors.py` | Reuse bounded probes, grouping and renderers. Several application formats lose to generic container signatures. |
| Online | `components/AssetWebSourceModal.tsx`, `api/assets.py`, `services/enrichment.py`, `catalog.py` | Local Find Online opens an editable Brave query in a browser. An admin can save a link and summary. URL recognition, legacy Fab logic and provider records exist. Automated cross-provider matching needs consent and review. |
| Delivery | `services/delivery.py`, `folder_delivery.py`, `zip_exports.py`, `api/media.py` | Direct ranges, manifests, verified sets and ZIP member jobs exist. Original streams use preview permission. Folder bundles default to 128 MiB with a 1 GiB configuration ceiling. |

### Work order and dependencies

| Slice | Deliverable | Needs | Gate in companion |
|---|---|---|---|
| C1 | Safe parent connection and automatic overlap exclusions | Baseline | I1–I3 |
| C2 | Editable include and exclude tree, review and apply | C1 | I4–I7 |
| C3 | Multiple locations in one logical library | C2 | I8–I9 |
| C4 | Responsive, resumable network scans | C2 | S1–S4 |
| C5 | Extensible format support and first classification fixes | Baseline | F1–F5 |
| C6 | Variant groups, kits and human corrections | C2, C5 | G1–G4 |
| C7 | Product pages, discovery and specialized previews | C6, C8a | P1–P4 |
| C8a / C8b | Protect original bytes first, then large asynchronous packages | Baseline / C6 | D1–D5 |
| C9 | Offline source matching and enrichment review center | C5, C6 | M1–M3 |
| C10 | Optional live provider search, lookup and refresh | C9 and existing marketplace release gate | M4–M6 |
| C11 | Local intelligence, agent parity and deployment | C4, C7, C8b for full rehearsal | R1–R4 |

**Suggested delivery order** is C1 → C8a → C2 → C3 → C4 → C5 → C6 → C7 → C8b → C9 → C11. Ship the offline experience before activating C10. C5 can be developed independently. C8a must land before expanding media exposure. Apply the safety, migration and performance checks to every affected slice.

## C1 · Add the parent safely

**First pull request.** Keep one root per existing Library. Reuse `exclude_paths` and Automatic mode. No new tables or provider calls. The owner should be able to add the rest of a parent without knowing how to write an exclusion.

1. Add a pure overlap resolver in proposed `services/library_scope.py`. Use validated absolute roots, resolved paths, known Windows mapped-drive/UNC equivalents and configured case behavior. Compare path components. Account for separator, volume, trailing slash and case differences. A user-entered alternate UNC path alone is insufficient evidence. For container mounts with unprovable aliases, report uncertainty and allow explicit exclusions. Do not promise cross-host physical deduplication.
2. Add proposed admin-only `POST /api/libraries/plan` before variable routes. Input is candidate root, optional UNC, mode and discovery config. Return normalized exclusions, conflicts, recommended actions, warnings, and a short-lived signed review bound to the caller, candidate, current root identities and policy revisions. This operation reads connection metadata and verifies the selected root. It must not recursively inventory children. Redact unauthorized owner names and paths.
3. Surface the review in Add Library as soon as a path validates. Label the effective choice, e.g. **Unreal · Already managed · Skipped**. Keep manual exclusions, deduplicate redundant descendants and show why each exclusion exists. Preserve `allow_software=false` and runtime exclusions. Make **Review** the default. Offer **Save only** and **Save and scan** after review. Never silently change an existing connection.
4. Extend existing `POST /api/libraries` with optional confirmation. On a conflicting legacy request return a structured 409 with a path to review. Keep non-overlapping requests compatible. Enforce the same ownership check on policy widening, enabling and relocation. Recheck root topology inside the catalog writer guard before committing, after resolving filesystem aliases outside the transaction. Queue scans only after commit and make retries idempotent. Concurrent equivalent requests produce one connection.
5. Keep approved skips as explicit path exclusions even when the child later goes offline, moves or is disabled. Flag obsolete exclusions for review. Never silently start importing a previously protected tree. Audit the actor, connection IDs and decision counts. Do not expose server paths through ordinary user or agent responses.

| Relation of proposed root to managed scope | Decision |
|---|---|
| Same root or alias | Offer View or Edit existing. Block duplicate creation. |
| Parent containing an existing child | Preselect a locked exclusion at each nearest owned child boundary. Show its relative path and reason. Existing child wins. |
| Child inside a managed parent | If the parent provably excludes the entire child, allow registration. Otherwise open the parent's scope editor. Defer transfers of ownership and IDs to a separate reviewed migration. |
| Partly intersecting selections or unrepresentable mode | Show conflicts. Require disjoint effective scopes. Do not silently switch a specialist to Automatic. |
| Disabled or unreachable connection | Retain reservation and warn. Resolve unknown mappings explicitly. No automatic takeover. |
| Disjoint roots | Preserve today's one-root fast path. |

### C1 request and response example

Proposed `POST /api/libraries/plan` for a synthetic parent with a registered child at `D:/Creative/Unreal`. Reuse the create request fields. The endpoint never writes the connection or starts a job, even if the payload requests an initial scan.

```json
{
  "name": "Creative",
  "root_path": "D:/Creative",
  "library_type": "automatic",
  "discovery_config": {"exclude_paths": [], "allow_software": false},
  "auto_scan": false
}
```

Proposed 200 response, abbreviated. The relative path suppresses that branch only. `Unreal Extras` and `Logos/Unreal` remain eligible.

```json
{
  "can_apply": true,
  "managed_exclusions": [
    {"relative_path": "Unreal", "reason": "managed_child", "display_name": "Unreal Engine"}
  ],
  "effective_discovery_config": {
    "exclude_paths": ["Unreal"],
    "exclude_runtime_dirs": true,
    "allow_software": false
  },
  "conflicts": [],
  "warnings": [],
  "confirmation": "<opaque review token>"
}
```

After review, post the original request plus `confirmation` to `POST /api/libraries`. Recompute the plan server-side, verify the token against both requested and effective settings, and persist the effective config. Reuse the review-signing pattern from `services/discovery_policy.py` with a separate purpose and 15-minute lifetime. A blocking plan returns `can_apply=false` and no token. Use stable codes for `duplicate_root`, `owned_by_parent`, `unresolved_alias`, `scope_limit` and `stale_plan`. Return 422 for malformed selections, 409 for changed topology or conflicting ownership at commit, and a sanitized 403/404 for unauthorized requests. A retry can surface the existing connection instead of creating a second job.

Use the current exclusions limit until C2. When it is exceeded, block with a useful message instead of truncating or widening the scope. Prove the scanner never enters the excluded branch, including Unreal delegation, archive lookup, cover discovery and size estimation. Confirm the child's IDs, history and scan schedule are untouched.

## C2 · Pick folders and edit scope

**UI flow.** Share a proposed `components/LibraryScopeEditor.tsx` across Add Library, Setup Wizard and `DiscoveryPolicyDialog.tsx`. Keep the single-folder picker for relocation and other callers.

1. **Locations.** Browse or paste a server location. Show its accessibility and managed overlaps. Keep choices while moving between parents. Ignore stale asynchronous responses.
2. **Folders.** Offer “All except unchecked” and “Only selected”. Use lazy disclosure, tri-state native checkboxes, keyboard navigation, select/clear visible children and an explicit include-all-descendants action. Distinguish loading, denied, empty, excluded, partially checked and managed elsewhere. Show cached estimates with age or “Unknown”. Make recursive estimates a cancellable explicit request.
3. **Rules.** Keep default Automatic, optional Unreal hints, excluded folder names and software/runtime switches. Explain future-folder behavior. Show format preferences separately from traversal. A filter on catalog results must never change what gets indexed.
4. **Review.** Separate raw files, expected catalog items, packs, variants, bytes, exclusions, conflicts and unsupported types. On edits distinguish retained, newly included, hidden by policy, unmatched and uncertain. Show samples and coverage gaps. No removal claims from a sample. Let owners return to any step without losing choices.

**Scope contract.** Extend `Library.discovery_config_json` with a versioned selector. Keep existing exclusions and hints. Missing selector means legacy all-mode. The following example explicitly selects two branches. A new top-level sibling stays out. A new child of Graphics is eligible unless excluded.

```json
{
  "scope_version": 2,
  "selection_mode": "selected",
  "include_paths": ["Graphics", "Video Templates"],
  "exclude_paths": ["Graphics/Archive", "Unreal"],
  "exclude_dir_names": [],
  "exclude_runtime_dirs": true,
  "allow_software": false
}
```

- Use canonical root-relative slash paths and existing path guards. Reject absolute paths, traversal, unsafe links, ambiguous case collisions, unknown scope versions, invalid modes and an empty selected set. All-mode includes loose root files. Selected-mode includes only the named folders and descendants. Excludes win. No re-inclusion inside an exclusion in v2. Selecting a grandchild requires narrowing the include set instead. Normalize redundant entries, preserve managed skips outside the include set and show the normalized result.
- Compile a shared rule specification with three outcomes, **skip**, **traverse only**, **eligible**. An ancestor of a selected folder may lead to it but contributes no loose files, shortcuts, inferred pack, thumbnails or automatic Unreal delegation. Never collapse a package across a boundary. Refuse partial native-package selections that cannot be separated safely. Explicitly selected leaves can be reached directly without enumerating siblings.
- Enforce on discovery, reindex, relocation sampling, dry-run, folder context, SQL visibility before counts/paging, derivatives, recommendations, inference, rights checks, MCP, cached previews and physical delivery. Update `_automatic_path_access` including its no-active-filters fast path. Test SQL against Python on case-sensitive and insensitive libraries including non-ASCII. Avoid relying on SQLite ASCII-only lowercasing for Unicode comparisons. Invalidate policy-bound continuations and queued work on edits.
- Keep v1 limits compatible. For v2 bound request size and normalized rule count, benchmark 1, 64 and 1,000 selections. Start with prefix lookups for traversal. If SQL per-row JSON scans exceed budgets, add an indexed per-library scope projection with a revision, rebuilt atomically and checked for drift. Never let an older binary ignore v2 includes and scan the whole root. Gate v2 writes behind a compatible schema revision and a tested startup version check, or keep selected-mode disabled until compatibility is assured.
- Extend admin browse with stable cursor paging, explicit partial/error flags and guarded directory roots. The existing endpoint slices a full sorted listing. Bound work for huge directories with an expiring listing snapshot or incremental enumeration. Detect invalidated cursors. Never interpret “select visible” as selecting unseen pages.
- Keep existing `/{library_id}/discovery-policy/preview` and `/apply` semantics, including signed confirmation and conflict checks. Add an asynchronous, cancellable full review for expensive roots. Separate a cheap scope estimate from a complete, applicable inventory. Bind the final diff to principal, library, config, ownership and observed inventory. Revalidate at apply without a long writer transaction. A stale review returns 409. Avoid blocking the UI on two synchronous full NAS walks.
- Narrowing scope immediately hides affected items and blocks delivery. Preserve catalog rows, source IDs, manual decisions, tags, notes and favorites. Widening restores the same IDs after revalidation. Never infer a deletion from an exclusion. Expose previous policy revisions and allow undo through the same review process.
- Update `ScanCoverage.covers()` and all missing-item and membership reconciliation callers. A selected-only scan may finish successfully without ever observing excluded siblings. A root-wide “complete” flag plus an empty exclusions list would incorrectly mark those siblings missing. Persist normalized selection and revision with coverage, including selected paths reached directly. Older coverage means legacy all-mode.

## C3 · Multiple locations, one library view

A selection of sibling folders shares one connection and relative-path policy. For unrelated roots, use separate Library rows and a named logical library with ordered memberships. Keep the physical library UUID as the boundary for relocation, rights, health and identity. Never compute a common ancestor that expands access.

- Add proposed `library_sets` and `library_set_members` only after confirming no equivalent exists. Store set ID, name, owner, revision and ordered unique member library IDs. Set visibility follows ownership or explicit sharing. Set membership never grants library access. A set differs from a curated collection of individual items.
- Extend plan to accept existing IDs or new locations. Compare new roots with each other and with existing scopes. Commit approved connection metadata and membership atomically, then enqueue per-root jobs. Retry failed jobs separately. Reusing an existing member must not trigger a rescan. Removing a membership leaves the connection and all curation intact.
- Add an optional `library_set_id` filter to authorized search, facets, folders, saved queries and agent context. Intersect with the principal's live grants before counting. If both set and physical filters are present, use their intersection. Do not expose hidden member names, counts or availability by inference. Show per-member progress, retry, relocation and offline status to authorized managers.
- Preserve existing links and filters. Do not migrate every single library into a set. Moving the same physical root between logical views never duplicates files, applications, catalog rows or history.

## C4 · Scans that tolerate network storage

Implement in `services/{indexer,scan_process,jobs,handlers,handler_contracts,source_observations,automatic_discovery}.py`. Extend the supervised worker and existing SQLite lease. Keep one catalog writer. Avoid a second queue or service.

1. Instrument time to first 24 usable cards, per-phase progress, directories enumerated, source opens/bytes, skipped roots, probe time, DB requests, memory and abandoned work. Establish a baseline with cold and unchanged synthetic runs.
2. Add a guarded subtree scan to the existing scan request. Accept a validated relative path inside the saved scope. Determine the smallest complete pack boundary affected. If the request cuts a group, re-evaluate only its permitted enclosing context or defer grouping. Communicate any expansion before it runs.
3. Stream inventory from handlers in bounded batches. Commit positive observations early. Use a durable run ID, library ID, root identity, scope/config/handler revisions, completed-directory markers, pending work and reconciliation state. Save the checkpoint in the same transaction as each committed batch. Avoid retaining a full library of ORM objects. Make retry upserts idempotent.
4. On restart verify the mount sentinel, root, policy, versions and completed coverage. Replay uncertain work. An unstable directory offset, timestamp or share token cannot establish completeness. Validate changed entries even when a directory's timestamp is unchanged. Rewalk suspect branches with bounded I/O. Reuse on trusted tokens only. Never skip byte verification at delivery.
5. Publish groups when their member inventory closes. Separate “inventory ready” from “previews ready”. Prioritize visible thumbnails and missing covers. Defer heavy proxies, deep archive manifests, full hashes and optional AI to bounded jobs keyed by source revision and operation. Reuse a valid derivative across rescans within its authorized context.
6. Restrict missing reconciliation to fully observed, still-authorized scope after final validation. Preserve old unseen rows on cancellation, unreadable directories, offline shares, empty or wrong mounts and scope changes. No reconciliation for a sampled scan. Show retryable gaps and resume progress. Keep last good previews subject to current permissions.
7. Start with two readers per network library, one heavy derivative and batches of 100. Measure before increasing. Keep queues bounded per folder, including a directory with 14,000 loose media files. Coalesce duplicate scheduled/manual requests and prioritize foreground browsing over background work.

## C5 · Format support that can grow

Build a static registry of first-party handlers behind the existing `AssetHandler` protocol. Keep Automatic as the traversal coordinator. Each entry declares stable ID and revision, extensions, signature/structure probes, application evidence, supported operations, resource budget, optional tools and fixture IDs. Register in code, never load code from a library. Validate duplicate priorities and ambiguous claims on startup.

**Resolution order.** Apply exclusions first. Identify verified projects and containers. Resolve specific application evidence within a container before generic type. Keep original extension, detected container, logical format, confidence and reason independently. A renamed, malformed or truncated file must have a safe generic fallback. Preserve unknown regular files as inert, searchable items. Never invoke installers, scripts, project code, macros or model deserializers. Bump the affected handler revision and queue targeted reclassification with stable IDs.

| First changes | Required behavior |
|---|---|
| PDF-compatible Illustrator | Retain AI and Illustrator evidence alongside PDF container evidence. Use bounded Illustrator markers when present. Label ambiguous extension-only cases as tentative. Genuine PDFs stay documents. |
| Compressed Premiere | Bound inflated bytes, ratio, nesting and time. Recognize project structure in compressed or plain input. Ordinary gzip stays an archive. Ignore external XML resources. |
| GIF and motion graphics | Recognize GIF87a/GIF89a. Generate a capped poster and optional motion proxy. Match clearly named demo media and guides to their kit. Keep the image independently accessible. |
| ComfyUI | A complete JSON document is currently required within a 64 KiB probe. Add a larger bounded structured-inspection job for candidates that exceed it. Detect graph and API shapes, list node and model names as inert references. Separate “limit reached” from “generic JSON”. |
| Fonts, vectors and presets | Read family, style and available axes where supported. Distinguish font site scaffolding from usable specimens. Add inert DXF recognition, Resolve DRX and common action/preset evidence. Protect against confusing project code with reusable content. |

**Supported Formats page.** Add proposed `GET /api/capabilities/formats` and an Admin/Help view backed by the registry. For each format show cataloging, metadata, preview, member listing, original download, component export and runtime tool status separately. Use [the capability matrix](../CAPABILITY_MATRIX.md) levels L1 inventory, L2 enhanced inspection, L3 verified native extraction. Distinguish planned, implemented, verified, unavailable, denied and unsupported. Hide host paths and credentials. Native export requires its own editor fidelity test. Directory membership alone cannot prove a project is self-contained.

### Coverage backlog by application family

Each row is an independent adapter increment. Begin with labeled inventory, then add the indicated high-value evidence. Publish capabilities only for tested formats. Expand with freely distributable fixtures from other collections and platforms. The examples below are priorities, not support claims.

| Wave | Families and examples | Next useful behavior |
|---|---|---|
| A | Illustrator, Photoshop, InDesign, SVG, EPS, IconJar, icon and logo kits | Variant sets, composite or sanitized previews, designer source versus render |
| A | After Effects, Premiere, Resolve, Fusion, Final Cut, MOGRT, presets | Project leads, alternate resolutions, media and guide relationships |
| A | Fonts, brushes, Lightroom presets, actions, LUTs | Family and style grouping, specimens and example artwork |
| A | Photography, stock video, SFX and music | Keep RAW/JPEG/XMP capture identity, technical filters, proxies and searchable track lists |
| A | Blender, general meshes, PBR maps, HDR/EXR | Scene versus external maps, material roles, color space, existing local viewer |
| A | ComfyUI, workflow images, model checkpoints and LoRAs | Read bounded headers and dependency references, inert fallback for unsafe formats |
| B | Unreal, Unity, Godot, DCC exchange formats, Cinema 4D, Houdini, Maya, 3ds Max, ZBrush | Preserve existing specialist paths, identify descriptors, dependency references and local versions |
| B | Substance, Quixel-style collections, texture atlases, scans | Match manifest and map sets, UDIM tiles, channel packing, resolution and LOD |
| B | Affinity, CorelDRAW, Figma exports, Keynote, PowerPoint, Office and publishing kits | Differentiate source documents, templates, exports and documentation |
| C | Ableton, FL Studio, Logic, Kontakt and sample packs | Group sessions, loops and instruments. Index tempo/key only with reliable evidence |
| C | Other editor bundles, add-ons, plugin manifests and new stock providers | Inert inventory by explicit choice, optional application compatibility, no installation |

A format contribution must include valid, near-miss, corrupt and over-budget fixtures, deterministic evidence, a no-tool fallback, a schema compatibility note and an updated capability entry. No application-specific DB tables for a new extension.

## C6 · Group usable assets without losing files

Use `GroupObservation`, `CatalogGroup`, `CatalogMembership`, `CatalogProductChild` and `CatalogDecision`. Add a virtual variant group and product subgroups where appropriate. Audit hard-coded sequence branches in `catalog.py`, `search.py`, `delivery.py` and agent projections. No dummy file paths for virtual items.

1. Identify the containing pack using local evidence. For an icon kit, recognize sibling format directories and optional dimensions. Normalize stems only inside the proven kit boundary. Require complementary roles or declared dimensions and strong agreement. Do not merge a generic “logo” across folders. Give each occurrence a role such as editable source, vector, raster, demo, project lead, documentation or dependency.
2. Use library identity, group type, normalized pack-relative boundary and logical stem as the stable locator. Keep mutable evidence and sorted member revisions separate. Adding a size must not replace the group. Reuse existing split keys, prior locators and decision history. Treat ambiguous renames as review candidates.
3. Keep one icon kit, individual icon groups, format variants and the original physical leaves. IconJar copies are alternate occurrences only after evidence checks. A byte hash indicates identical content, never shared permissions or automatic deletion. Do not label related PNG resolutions duplicates.
4. Apply similar evidence to font families, PBR roles and motion-project directories. A Premiere project beside `(Files)` plus supporting media is a useful case. Two project leads may be release options. Require corroboration before grouping. Preserve loose clips and existing photo/sequence semantics. Do not silently classify every numbered image as an animation.
5. Show “Why grouped?”, confirm, split, keep separate, reassign, choose cover, ignore and undo. Store actor, previous decision, evidence revision and rule version. Preserve explicit edits across scans. When evidence conflicts, retain the correction and offer review.
6. Emit suggestions for low-confidence joins. One denied member must not leak through a parent label, facet, count, mosaic, download size or related results. Whole-pack delivery requires a complete authorized inventory. Permit an explicitly named authorized subset separately.

## C7 · Product pages and browsing

Extend `pages/{LibraryPage,AssetDetailPage,CollectionsPage}.tsx`, `components/{AssetCard,AssetCoverModal,ModelViewer,FolderTree}.tsx`, `services/{catalog,search,retrieval,agent_context}.py` and `api/assets.py`. Preserve `assetLinks.ts` and the readable route migration.

- **Combined / Packs / Files.** Broad searches lead with the kit, a specific icon query with the logical icon, exact filenames with the leaf and permitted context. Files exposes physical results. Packs offers actual products. Avoid duplicate matches across pagination. Match the same principal's REST, UI and MCP projections.
- **Detail.** Lead with gallery and title, creator, publisher, source, editable description, detected application and local release. Follow with format/size selector, contents, dependencies, docs, license references, related items, versions and download actions. Show current availability and explicit missing-tool states. A listing's advertised compatibility and local evidence are separate fields.
- **Organization.** Keep type, application, subject, source, rights, location and relationship as independent facets. Reuse Smart Collections, tags, favorites, notes, custom covers, bulk preview/apply/undo and cleanup tools. Separate reviewed values from suggestions. Display detection source, timestamp and correction history.
- **Preview.** Prefer a user-selected authorized cover, then verified local render/companion, then safe generated derivative. Offer a neutral fallback. Only use remote artwork via the separate provider gate. Cache by input revision, renderer version, settings and authorization context. Never show a stale unauthorized cover.
- **Specialized experiences.** Checkerboard/light/dark backgrounds for graphics, editable text for locally rendered font samples, keyboard sound audition with a single player and waveform, opt-in motion playback with reduced-motion support, PBR sphere and individual maps, local glTF/GLB viewer, workflow dependency list and existing Unreal version selector. No automatic downloads of fonts, textures or scripts.
- **Track-list import.** Parse a selected local track-list document with a bounded reader, propose disc/track joins, preview collisions and missing rows, and save approved human-readable titles as metadata with undo. Never rename audio. Keep generic filenames searchable.
- **Accessibility.** Validate keyboard-only navigation, focus restoration, captions for icon controls, empty/denied states and a 390 px viewport. Load expensive viewers only on demand. Use metadata-only gallery requests with no source opens.

## C8 · Preview safely and deliver large sets

### C8a · Separate preview from original access

In `api/media.py`, `api/downloads.py`, `services/{catalog_access,derivatives,media_inspectors}.py` and the detail player, separate the derivative URL from the original stream. A preview-only user receives a bounded, transcoded preview or an explicit unavailable state. Byte-for-byte copies and remuxes exposing full source content are original delivery. Preserve the existing stream route for users with the requisite preview and download permission, including token scopes, alias checks, current revision validation, range requests and audit. Never fall back to original bytes on a renderer failure.

Check all alternate routes, legacy preview links, cache hits, covers, agent context, conditional and range requests. Reauthorize the specific input occurrence and parent at request time. Avoid returning a filename, path, length, thumbnail or redirect to an unauthorized client. Add regression tests before expanding preview surfaces.

### C8b · Four explicit retrieval actions

| Action | Path |
|---|---|
| Download original | Existing verified single-file range response and validators. Preserve intact archives, versions and multipart rules. |
| Choose files | Show named occurrences, roles and total bytes. Bind the exact selection to a reviewed plan revision. Include required notices. Reject incompatible selectors. |
| Prepare package | Run oversized sets as durable background jobs with progress, cancellation, expiry and resumable output. Keep bounded synchronous delivery for small sets. |
| Copy network location / reveal | Optional, off by default, limited to authorized users with explicit permission to see the mapped share and download the asset. Return an approved client mapping. Never open a shell or Explorer on the server. Hide on unsupported clients. |

Extend `services/{delivery,folder_delivery,zip_exports,jobs}.py`, `api/{assets,exports,downloads}.py`, `components/ZipExportPanel.tsx` and existing job UI. Reuse `DeliveryManifest`, `DeliveryMember` and the ZIP export lifecycle where compatible. Do not relax all synchronous limits to accommodate a single large folder.

1. Plan and estimate before staging. Add an asynchronous tier with separately configured size, file count, per-user concurrency, time, cache and TTL budgets. Return a reason when unavailable. Keep at least 10% projected free space after outstanding reservations. Prefer direct delivery of existing archives.
2. Bind job to principal, token scope, item, exact authorized occurrences, policy, revisions, safe output names, required notices and expiry. Reuse the existing operation rules for downloads versus exports. A new endpoint must not turn a denied export into a download.
3. Use managed local scratch, chunked I/O, known entry sizes or forced ZIP64 for large members, cancellation checks and progress in bytes. Compare source revisions and digests before publication. Reject unsafe archive names, collisions, linked inputs, missing parts, changed inventory, unexpected new files and incomplete required dependencies. No silent member additions or partial success.
4. Recheck rights, scope and selection at dispatch, publication and every retrieval including resume. Publish immutable output atomically with a strong validator. Support Range and If-Range without rebuilding. On cancellation, restart, failure, expiry or revocation revoke access and reclaim temporary files and reservations. Replan an interrupted build if a safe resume is impossible.
5. Distinguish **observed files** from **verified native project dependencies**. A portable folder export is useful even without an application-specific dependency resolver. Clearly flag unresolved references.

## C9 · Identify sources and review enrichment offline

Build on the existing manual flow, `CatalogProductSource`, `CatalogProductField`, `CatalogDecision`, `ProductRecord`, `record_web_source` and `resolve_product_field`. Preserve `POST /api/assets/{id}/web-sources`, its optional summary override and override clearing. Add item-level support for virtual products. Link identity, provider retrieval permission, local curation and ownership rights remain independent.

**Deterministic association rules**

1. Parse local shortcuts, product manifests, trusted vendor IDs, descriptors, bounded README/license references and product-page URLs without network access. Normalize host, product ID and canonical public URL. Strip tracking and reject secret-bearing or private links. Normalize a possible public title and publisher for review. Never send an entire path.
2. A unique exact provider ID from a trusted structured source can establish `verified_local` when provider, edition and application agree. A shortcut is a reference. A token in a filename is a hint. A pack with `digital-glitch-transitions-EXAMPLE` may propose “Digital Glitch Transitions” and a possible code. Never infer the provider or listing from that code alone.
3. Generate at most five candidates per search. Show evidence for and against each match, including title, creator, application, local release and conflicts. Reject incompatible IDs or editions. A title-only match requires review even if it ranks first. Use deterministic ranking with explainable tie breaks and an abstain case. Never associate a whole pack solely because one member matched.
4. Reuse association states `suggested`, `verified_local`, `confirmed`, `rejected`, `unlinked`, `stale`, `conflict`. Keep fetch status separate. Confirm, reject, replace, unlink and undo are audited and revision-checked. Suppress rejected suggestions until evidence changes. Never merge catalog items merely because they share a URL.
5. Show proposed field-level changes side by side. Resolve explicit manual edits and accepted corrections first, then local evidence, permitted current listing data, then labeled inferences. Preserve competing evidence and attribution. Keep marketplace tags separate from curated tags. A store license statement cannot grant ownership, analysis or export rights. New advertised versions are not installed releases.

**Enrichment center.** Add a page reachable from Admin and the asset detail. Filters cover unmatched, suggestions, conflicts, confirmed sources, stale or broken links, missing previews/publishers, unknown rights, available updates and provider/job state. Show “unknown” when currency cannot be verified. Give the owner bulk review with per-row choices, preview count, failure reasons and undo. Lock chosen fields. Scope counts, candidate previews, jobs and exports to current authorization. Preserve the existing human-entered search and link workflow when automated retrieval is disabled.

**Proposed APIs** under `/api`, using existing auth, error and job conventions. Treat action names as a design contract to verify against existing routers before adding routes.

| Operation | Behavior |
|---|---|
| `GET /enrichment/review` | Cursor, library or set, reason and status. Return authorized local evidence only. No network side effects. |
| `POST /items/{id}/source-decisions` | Candidate, expected evidence revision, decision, selected fields and optional prior decision. Return effective provenance and conflicts. |
| `POST /enrichment/preview` | Show exact sanitized public payload, operation, provider, affected records, policy and expiry. No send. |
| `POST /enrichment/jobs` | C10 only. Require reviewed input revision, scope and permitted operation. Return 202 and an idempotent job reference. |
| `GET /enrichment/providers` | Available operations, disabled reasons and approved limits. No keys, secrets or privileged host details. |

## C10 · Optional web search and store connectors

Follow [marketplace gates](PRODUCT_SOURCES_AND_MARKETPLACE_GATES.md). Offline design and intercepted tests can precede the core pilot. Activate each live operation only after its applicable release and provider checks. No external searches were run for this plan. Provider names below are candidates. Verify current primary documentation and intended deployment rights before connecting.

- **Modes.** Local identification is always available. A clearly labeled, user-opened browser search discloses edited terms to that search engine. Gate outbound actions for restricted products. For server-side automation, independently control exact lookup, public title search, artwork and refresh at deployment, library, provider and operation level. Default off. Legacy Enrich settings alone must never enable a new provider.
- **Contract.** Maintain a static map in `services/enrichment.py` with `identify(reference)`, `lookup(reference, client)` and optional `search(public_title, public_publisher, client)`. Use shared normalized records and transport. Separate a search-provider adapter for candidate URLs from authorized store metadata readers. A result URL grants no permission to fetch its destination. Unknown or unsupported providers stay link-only.
- **Order.** First exercise existing Fab and generic parsers with offline responses. Evaluate Poly Haven and Sketchfab next, one at a time. Consider a stock provider such as Adobe Stock or Storyblocks for an entitled deployment. Track Envato Market and Elements separately. Maintain a link-only backlog for other game, DCC, stock, audio, font and workflow providers. Add a general web search API only after its own admission review. No arbitrary crawling, purchasing, scraping logged-in pages or downloading third-party originals.
- **Privacy.** Block restricted products. Permit only a reviewed public identifier or public title and optional publisher. Show the exact payload before sending. Never send local paths, original files, thumbnails, notes, document text, credentials or AI output. No surprise title fallback after a failed ID lookup. Keep gallery/search/scan/MCP reads free of public requests. Audit the legacy Fab search, Wikipedia fallback, image and retry paths against the same controls.
- **Transport.** Keep secrets server-side. Enforce allowed HTTPS routes and origins, safe destination resolution and redirect checks, response type, parse/size/time bounds, provider quotas, backoff, cancellation and kill switches per the linked gate. No cookies or executable markup. Do not log URLs with tokens or raw search payloads.
- **Lifecycle.** Deduplicate by item, association revision, provider, operation and policy. Recheck before each send, retry, publication and display. Ignore late results after edits or revocation. Expire dependent artwork, claims, cached search content and derived rankings. Refresh only under explicit consent. Unlink without deleting local facts or manual edits. Retain attribution and timestamps where permitted.
- **Admission record.** Record dated official sources, tested capability, route, credentials class, fields, usage limits, artwork, attribution, retention/backup behavior, failure behavior, owner and review date. Run a single approved public test ID with no library data, then test disable and purge. Keep any unverified operation disabled. Never block the rest of Depot on a provider decision.

## C11 · Retrieval, deployment and support

Extend existing `services/{retrieval,inference,inference_adapters,agent_context,search}.py`, `api/ai.py`, `mcp_server/server.py` and `components/AiHostsPanel.tsx`. Start with precise filenames, faceted search and local metadata. Add optional approved description/tag suggestions and similarity from authorized derivatives. Benchmark against keyword-only results. Keep exact hashes, format variants and semantic similarity as distinct relationships. Use current model and source consent, input revisions, review and revoke behavior. No model service is required to import or browse.

Keep the HTTP-backed MCP bridge aligned with UI and REST for logical libraries, product and member identity, compact context and authorized retrieval. Avoid exposing raw paths, hidden counts or provider actions to agents. Repeat existing wire and permission tests. Validate network outage, rights changes, offline startup and backup recovery with optional services disabled.

## Shipping and rollback

- Prefer additive APIs and existing storage. For necessary schema changes use the next free linear Alembic revision after checking the working tree, paired frozen SQL, `services/schema.py` verification and migration fixtures. No speculative renumbering. Likely boundaries are v2 scope compatibility, logical sets, scan checkpoints and durable large jobs. Introduce each only with the slice using it.
- Validate on fresh, legacy and copied current catalogs. Back up and verify restore before upgrade. Stop writers and use matched code and catalog snapshots on rollback. An old build must refuse new selection semantics rather than silently scan omitted branches. Preserve managed files needed by the restored snapshot.
- Keep the existing database and supervised worker model. Build flags around incomplete features. A disabled feature must preserve existing restrictions. Separate rollout from data mutation. Update `docs/ADMIN_GUIDE.md`, `docs/API.md`, `docs/CAPABILITY_MATRIX.md`, deployment notes and `docs/RELEASE_EVIDENCE.md` as each slice ships.
- First rehearse using the [test pack](CREATIVE_LIBRARY_ACCEPTANCE.md). Then use a disposable catalog and explicitly chosen read-only folders. Start with design, motion, texture, audio, fonts and workflows. Verify real search results and exact downloads with one authenticated owner. Keep the existing Unreal connection intact. Expand to heavier project trees and additional users only after the applicable gates pass.
