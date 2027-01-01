# Depot Consolidation Plan

For the next creative library changes, start with the [implementation handoff](CREATIVE_LIBRARY_IMPLEMENTATION_PLAN.md) and [acceptance checklist](CREATIVE_LIBRARY_ACCEPTANCE.md). They extend the existing release gates with folder selection, format support, product matching and delivery work.

Bring the rich Unreal pack browser to the rest of the creative library. Artists should recognize a product by its cover, understand what it contains, choose a local release and retrieve either that pack or a useful member. The entire workflow must work offline. Preserve the dedicated Unreal experience.

## In scope

- Extend the strongest parts of Unreal browsing to commercial packs, creative projects, published collections and standalone works across Unreal, Unity, Blender, Adobe, Resolve, stock footage, audio, textures, materials and 3D. A personal collection remains a saved selection.

- Separate source files, creative assets, groups, previews, revisions and delivery manifests. Preserve existing identities, curation and permissions through migration and every rescan.

- Make useful files easy to find inside groups. Explain automatic choices and remember corrections. Check the contents and permissions of every download at delivery time.

- Simplify the browser and give it the same search and retrieval rules as REST and MCP. Keep local AI optional and set measurable performance targets for large NAS libraries.

- Keep the seven core phases and add a separately gated marketplace milestone. Define the common product contract in phase 2 and deliver the local product experience by phase 4. Public integrations wait for the core pilot gate.

## How packs and files should appear

**Combined is the default.** Broad creative searches should favor useful products. Exact filenames and specific component requests should surface individual assets with their permitted parent context. A search for a file should never require knowing its pack name.

| Example | Combined results | Other modes |
| - | - | - |
| Studio furniture collection | Lead with the collection, its cover and a short list of matching contents. | Packs keeps the product. Files searches individual items. |
| Chair.blend | Lead with the exact file and show its parent if permitted. | Packs can show the owning product with the match explained. |
| Oak roughness texture | Show independently useful maps. Suppress incidental sidecars. | Files exposes every permitted useful match. |
| A folder with 200 unrelated clips | Keep the clips individually accessible. | Packs never invents a product from proximity. |

Use authorized membership before counting and paging. Explain the match, make collapsed contents expandable and preserve the mode in saved searches, shared links and agent cursors. The same filters and permissions should yield the same ordered results across clients.

## Proposed architecture

**Keep one catalog.** Reuse SQLite on local storage, FTS5, current workers and read-only library readers. The approved baseline is `docs/PRODUCT_ARCHITECTURE_REVIEW.md` on `feature/universal-catalog` at `170ef0b`. This revision preserves the approved safety and migration direction and amends product modeling, search and marketplace scope.

| Question | Owner | Consequence |
| - | - | - |
| Where are the bytes? | Library, Asset and CatalogOccurrence | An exact locator, source context and permissions survive regrouping. |
| What did I save? | CatalogItem | A file, member, pack or virtual sequence has a durable public ID. Notes, favorites and collections stay on that ID. |
| What is the creative product? | Product profile on CatalogItem | A pack, project, published collection or standalone work keeps its local identity when the cover, listing or release changes. |
| What does a marketplace claim? | Reviewed source association and dated observations | Advertised versions and license claims remain separate from local facts and granted rights. |
| Why are these together? | Relationship evidence, current membership and reviewed decision | Grouping changes presentation. It cannot grant access or move curation. |
| Which release or revision? | AssetVersion and observed source or group revision | The user selects a release. Changes invalidate dependent work while preserving history. |
| What am I looking at? | AssetPreview with input revision and a cover pointer | A new representative changes the image without changing the item. |
| What will I receive? | Verified delivery manifest | One named scope, ordered inputs, current rights and exact bytes, or a clear refusal. |

**The migration cost is concentrated in curation.** Keep existing IDs, dedicated Unreal roots and version links. Introduce the mapping first, then move all item-level curation in one verified offline cutover. Keep ambiguous history attached to the original ID until reviewed. Only an earlier backup can recover records already pruned. The audit established loss in a disposable fixture and made no finding of loss in the live catalog.

[Catalog identities and migration](./CATALOG_IDENTITIES_AND_MIGRATION.md) specifies entity ownership, schemas 0009–0013 for core and AI preparation, comparison checks and rollback before and after new writes.

## What an artist sees

**Library and Collections are the everyday destinations.** Keep the familiar Unreal gallery, favorites, shelves, category colors and compact version actions. Storage and Admin remain available to managers. Keep one search bar with a visible scope, one Filters control, a Gallery or Folders switch remembered per library and one View menu for grid size and appearance. Show the source on combined folder results. Move the permanent tree into Folders. Remove duplicate category strips and competing sidebars.

**One product detail page.** Reuse the Unreal gallery and release actions. Show cover artwork and preview gallery, title, description, creator, original publisher, marketplace, product IDs and source URLs. Present advertised compatibility with its evidence alongside detected local facts. Show the available local releases, technical metadata, searchable contents and separate actions for a member or a verified complete local pack. Keep specialized controls where they add value, such as scrubbing footage, comparing RAW and JPEG or selecting an Unreal version. A missing listing or preview simply leaves a field unknown or shows a local fallback.

**Connect a library.** Name a folder, select Automatic or a specialist experience, preview a bounded sample of proposed packs, loose files, exclusions and uncertainties, then confirm. Keep existing library modes unchanged. Offer Automatic by default for new mixed libraries only after discovery parity passes. Show the first cards during indexing. A terminal state refreshes counts without reloading. Move host setup, path rules, sentinel, concurrency and technical logs to Advanced. Hide schedule choices until a worker honors them.

**Find, save and correct.** Use one Combined, Packs or Files selector across the browser, REST and MCP. Save targets the visible item. Save search retains scope and mode. Why grouped? explains the rule, roles and effect of Keep together, Show separately or Ignore. Use one review list for grouping, product matches, photos and AI. Keep raw details behind a disclosure.

**Retrieve the right bytes.** Offer Download file, Download version, Download set with count, or Export selected only when the chosen scope is supported. A single frame cannot satisfy a sequence request. Recheck current inputs and permissions before serving cached or new bytes. Extra verification can slow large deliveries on weak NAS metadata. Show progress and cancel privately staged work instead of returning a partial result.

**Keep processing optional.** Generate local previews without network access. Control public product lookup, marketplace search, artwork and LAN AI independently per library. Human edits survive refresh. An unavailable model falls back to keyword search. Neither a search nor opening an item should send information to a marketplace. Agents use the same visibility and delivery rules as the browser.

[Discovery, retrieval and delivery contracts](./DISCOVERY_RETRIEVAL_AND_DELIVERY.md) walks through the Blender example and specifies all existing format families, correction rules, query and cursor semantics, delivery execution and optional AI.

## Optional marketplace enrichment

**Local identification first.** Read .url and .webloc shortcuts, product identifiers, manifests, descriptors and bounded local documentation. Use folder context as a hint. Keep suggested matches distinct from verified associations. A manager can inspect, confirm, replace, unlink or reject a match. No automatic binding based on title similarity.

**Only consented public data leaves Depot.** For a permitted source, allow a specifically authorized product lookup. If no explicit source resolves, offer a separate marketplace search using only a reviewed public product name and optional publisher. Block restricted products. Never send paths, private notes, source documents or original assets. Recheck access and rate limits on every attempt. Permission to look up facts does not grant permission to keep or display artwork.

**Release providers individually.** Reuse Fab mapping and the existing job and preview infrastructure. Start with synthetic Fab and generic structured metadata fixtures. Live Fab access remains blocked pending verification. A generic reader is limited to sites that permit it. Validate at most two additional candidates first, Poly Haven and Sketchfab, subject to their individual gates. This is a proposed order, with no dependency on a paid provider for the pilot.

[Product sources and marketplace release gates](./PRODUCT_SOURCES_AND_MARKETPLACE_GATES.md) covers all 12 requested providers plus Poly Haven, with official references, unresolved restrictions, a small provider contract, privacy controls and provider acceptance tests.

## Proposed implementation order

| Phase | Dependency and release boundary | Proof before proceeding |
| - | - | - |
| 1. Immediate safety and correctness | Ship first without a schema change. Pause risky grouping and delivery. | Frame IDs survive growth, unsafe sets fail clearly and disabled processing sends nothing. |
| 2. Catalog identity and grouping | Define ProductRecord and ProductDetail with the ID mapping. Switch curation writers and foreign keys together. | Every original tuple maps once with unchanged scope. Group and file saves survive split and undo. |
| 3. Unified discovery and delivery | Build local products and contents. Enable one verified delivery scope at a time. | Mixed inventory is accounted for. All supported selections yield exact authorized bytes or a refusal. |
| 4. Search and usability | Deliver the shared product page and group-aware index together. | Nine broad and exact search pairs, offline detail, visible counts, REST parity and NAS budgets pass. |
| 5. Reliable local intelligence | Optional after 4. Require explicit consent. | Automatic work drains and recovers. Corrections survive. Demonstrate relevance before widening use. |
| 6. Agent integration verification | After 4. Repeat hybrid checks if 5 is enabled. | All 200 clips are reachable once. Wire totals, scope checks and actual retrieval pass. |
| 7. Deployment and release validation | Prepare recovery before 2. Gate the pilot after 4 and each optional release separately. | Rehearsed upgrade, wrong mount, recovery and rollback on the intended host. |
| M. Marketplace and product enrichment | Optional after the core pilot passes phase 7. Start with Fab and permitted product URLs. | Provider clearance, payload inspection, review, revocation, expiry, artwork and offline fallback pass independently. |

[Implementation roadmap and release gates](./IMPLEMENTATION_ROADMAP_AND_RELEASE_GATES.md) is the coding handoff. It lists the exact files, order, rationale, migrations, rollback, test suites, acceptance criteria and retired paths for every phase.

## NAS performance budgets

These are proposed limits to measure on the actual class of NAS with a local SSD catalog. The review saw 5,219 assets in the imported catalog. That count sets the starting scale. Performance at these thresholds remains unverified.

| Measure | Personal pilot target | Growth and team target |
| - | - | - |
| Workload with AI off | 5,000 mixed items, 3 browser sessions during a scan | 50,000 mixed items, 5 sessions during a scan |
| Warm p95 keyword results including facets | Under 1 second | Under 1.5 seconds |
| Warm p95 folder navigation | Under 2 seconds | Under 2.5 seconds |
| Cold first usable batch of up to 24 cards | Within 60 seconds | Within 60 seconds on a comparable first directory |
| Scan working memory above idle, excluding decoder subprocesses | Under 512 MiB | Under 1 GiB, measure decoder peaks separately |
| Unchanged second pass | Zero model calls, full-file rehashes or preview regenerations for valid unchanged inputs | Same, plus zero unchanged ZIP listings reopened when a trusted change token is available |
| Read concurrency and queue bounds | Start with 2 source readers per library, 1 heavy derivative and batches of 100 observations | Increase to 4 readers only if measured throughput improves and interactive targets hold |

Run three cold starts and at least 100 warm queries and folder opens per workload. Report median and p95, host specs, network latency, open counts, payload and metadata reads, errors, full scan time, peak memory and cache growth. Keep discovery stat checks separate from explicit delivery validation. Warm keyword and folder metadata requests must open zero source files. Bound cache growth by configured quotas. Stop new staging before projected output would cross a 10 percent free-space reserve. Tune SQL and worker budgets before considering more infrastructure.

## Release decisions

**Safe personal pilot.** Require phases 1–4 and the applicable phase 7 checks. Use one authenticated owner, one locked catalog on local SSD, an existing read-only source mount and managed cache outside the source. Start with a disposable catalog and representative fixtures. Rehearse backup and restore into a separate location. Keep AI, public lookup, guest access and agent service off. Verify 9 Unreal packages, 11 versions and 6 links on the reference fixture, plus correct downloads. The owner must be able to connect, find, save, correct, rescan and retrieve without manual database work. Keep a verified backup before every upgrade and daily when curation changes. Require the nine product fixtures and pack/member searches to pass with outbound access blocked. The owner can distinguish a marketplace claim from a local version and retrieve the expected local scope.

**Team production.** Add one pinned Linux Docker deployment with a read-only NAS identity and verified nested mounts, explicit access policies, unique secrets, authenticated clients and a tested admin, ordinary, restricted, guest, revoked and token matrix. Keep SQLite local with a single writer. Rehearse Windows-to-Linux relocation and rollback on a copy. Require zero unexplained identity, permission or byte differences. Proposed recovery targets are at most 24 hours of lost changes after a disaster and restoration within four hours. Confirm with a timed restore. Require at least four out of five intended users across two disciplines to complete each core task unaided, including narrow-screen and second-OS checks.

**Conditional releases.** Real approved host tests and relevance gains gate wider AI rollout. Ten real MisoMaker briefs gate a supported client claim. A separate approval record gates each marketplace operation. All three can stay off for personal or team use. Native dependency completeness requires independent editor verification. Keep the current architecture without a new database, plugin framework, service topology or major dependency.

## Out of scope

- Application changes before approval, source-file modification, destructive live-catalog tests, unrelated formats, marketplace purchasing, downloading third-party originals, unrestricted crawling and unapproved data extraction.
