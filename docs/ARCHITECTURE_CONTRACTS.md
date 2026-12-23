# Architecture contracts for the universal catalog

[Plan](IMPLEMENTATION_PLAN.md) · [Capability levels](CAPABILITY_MATRIX.md) · [Schema evolution](MIGRATION_STRATEGY.md) · [Tests](MILESTONES.md)

This is the target design. Paths and field names for new interfaces are implementation defaults. Freeze typed schemas and contract tests in M1 before parallel work. Retain the FastAPI service, SQLAlchemy and SQLite catalog, FTS5, React UI, queue, download service and MCP entry point. Add adapters around the existing Unreal code.

## Source, group and content identity

| Record | Stable key and meaning |
| --- | --- |
| Library | Existing UUID and explicit root selection. Store type hints and handler policy separately from category and application. Roots stay server-side. |
| Source asset | Existing `Asset.id` and unique library plus relative path for physical assets. Preserve IDs across rescans and library relocation. Never use a content fingerprint as the sole identity. |
| Version | Keep `AssetVersion` for alternate releases of a parent, including existing Unreal releases. A component that can be used alone needs a separately addressable ID. |
| Catalog item | Stable UUID for a source, logical group or embedded component. Reuse existing asset UUIDs for legacy items. Add an item mapping for virtual records. Never invent physical paths for groups or archive members. |
| Component occurrence | Source or container ID, applicable version, local member key and source revision. Keep the logical member ID stable on an unambiguous update. Revalidate changed contents and rights. |
| Relationship | Parent ID, child occurrence, role, evidence, method, confidence, decision, reviewer and revision. Allow many projects to reference the same occurrence. Reject cycles and duplicate edges. |
| Rights and provenance | Source library, owning party, license reference and status, permissions, origin, import or acquisition reference where available, parent context, evidence and revision. Keep unknowns explicit. |
| Content match | Optional equality evidence between occurrences. A matching name, size, timestamp or current discovery fingerprint is insufficient. Verified equal bytes still have separate source identities. |

Keep asset type, file or container format, application compatibility including applicable versions, category and originating library independent. One object can have multiple compatible applications. Put specialized fields in namespaced technical metadata with value, source, extraction time and tool version. Show only relevant fields.

**Example.** Projects A and B each contain identical oak textures. A permits download, B permits preview only. The match can help an authorized user find related items. A B-only user sees no A card, count, license, path or cached download. A request in B cannot borrow A's permissions. If both projects point to the exact same file, record two contextual links and enforce each link's restrictions.

Resolve permissions at use time as the intersection of principal, token, library, source, applicable relationship and license restrictions. A link conveys no new rights. Retain attribution for every delivered member and derived result. Never silently substitute another occurrence. Unknown or conflicting rights must not grant a new export, reuse or AI permission. Flag for review. Preserve existing lawful source access under its original policy.

Apply these rules before ranking, facets, counts, suggestions, previewing, caching, AI dispatch and delivery. Invalidate dependent grants and outputs on rights changes. Keep private notes and personal collections out of shared search documents and vectors. Do not double-count bytes for a physical file referenced by multiple groups.

## Handler boundary

Handlers inspect through a read-only, library-scoped reader. They return typed observations and output requests. Only the catalog service writes relationships and state. Only managed workers write generated files. No handler accepts arbitrary client filesystem paths.

| Operation | Input | Required result |
| --- | --- | --- |
| `probe` | Bounded header, filename, context and library hints | Handler ID and revision, candidate kind, format, supported operations by level, evidence and unavailable reasons |
| `discover` | Explicit subtree, limits, cursor and cancellation | Candidate sources, exclusions, observed revisions, coverage, errors and final completeness |
| `group` | Candidates, prior links, overrides and evidence | Independent items, proposed or accepted edges, roles and unresolved dependencies |
| `inspect` | Source revision and allowed fields | Technical specifications, compatible apps, provenance, warnings and tool requirements |
| `preview` | Authorized input, profile and limits | Artifact reference, dimensions or duration, input revision and status |
| `members` | Supported container or folder and cursor | Stable member keys, roles, revisions, coverage and completeness |
| `export` | Authorized member IDs, output profile and budget | Delivery plan or typed refusal. Use M4 for ordinary files and an optional L3 adapter for native content. |

Use the same registry for dry runs, scans, reindex and relocation. Precedence is explicit administrator rules, trusted structure or descriptor, supported format signatures, then generic fallback. An Unreal library keeps its current package boundaries, heuristics and version handling. A mixed root can contain independent files next to packages. A companion image is not necessarily a separate photograph. A group must never absorb all siblings by proximity.

A dry run returns samples, reasons, warnings and coverage with no catalog, review or file changes. Apply strong matches on real scans. Present uncertain members independently and queue one suggestion per relationship and evidence revision. Administrators can approve, reject or override membership. Persist the decision and audit it. An unchanged rescan respects it. Materially different evidence warrants explicit re-evaluation without erasing history or silently granting access.

Distinguish complete, partial, offline, failed and cancelled scans. Staged additions and updates can be checkpointed. Only a completed, healthy traversal may mark unseen entries missing within its verified scope. Protect versions, members, relationships and relocation checks as well as assets. Enumeration errors, skipped subtrees, timeouts and truncated listings cannot prove absence. Never delete originals or auto-purge catalog records.

## Photography and user organization

- Preserve the JPEG's identity if a RAW arrives later. Confirm a pair using folder context and supporting capture or file evidence. Similar names across directories do not establish identity. Unrelated or ambiguous edits remain independent until a relationship is confirmed.
- Display one card for matching camera originals. Show associated XMP as a sidecar and a finished edit as a separate linked result. Record source dimensions, orientation, capture time and timezone when present, camera, lens, exposure, format, color and other available fields. Preserve metadata provenance. Read XMP safely and never write it back.
- Prefer an appropriate display derivative. Respect orientation and bound both dimensions and decoded size. Record whether a RAW preview came from the camera, a companion or a decoder. Missing support yields a catalog entry and clear preview status. Do not silently deliver a full original on a preview cache miss.
- Store group organization independently from existing file rows. Scope each favorite to its user and each collection to its existing visibility. A card action targets the group. File controls target only that file. Distinguish inherited and direct values. Removing a group value leaves file values intact. File-specific removal cannot remove a group value for other members. Edits remain independent.
- Filter authorized files before grouping, then rank by best matching member, count and paginate with stable tie breaks. Return group ID, matched member IDs, displayed member, selected download ID and format labels. Selecting RAW must deliver RAW even when the JPEG supplies the thumbnail. Keep legacy flat queries compatible.

## Delivery, isolation and cache

Use `core/path_guard.py` and revalidate root containment, source rights, version and membership before opening and before publishing. Serve original files through existing ID-based streaming and Range support. Use an authoritative manifest for group delivery. Existing truncated preview listings and recursive directory ZIPs cannot define selective membership.

1. Resolve requested IDs to exact eligible members. Distinguish required payload, optional support file, preview-only and unrelated files. Include necessary source license and attribution files under their original terms. Fail explicitly on missing or forbidden required inputs. Never silently publish a partial group.
2. For folders and archives validate normalized names, collisions, containment, links, member count, nesting, expanded bytes, ratio, time and output budget. Reject unsafe entries, device or absolute paths, ambiguous duplicates and missing parts. Resolve archive entries against their own container revision. Do not unpack whole collections during indexing.
3. For an authorized on-demand result, key work by requester or policy context, source and membership revisions, selected members, profile, tool version and applicable rights revision. Deduplicate active requests atomically. Publish atomically from bounded private scratch space only after a final validity check. Protect active downloads from eviction.
4. Use independent limits for scans, previews, archives, exports and AI. Keep restart-safe checkpoints, cancellation, retries with bounds, disk quotas and expiry. Expired artifacts require regeneration. Recheck authorization on every retrieval including cache hits and range requests. Deny malformed outputs and remove incomplete scratch results.
5. Limit optional tools to configured local executables in isolated workers. No shell interpolation, arbitrary user flags, project scripts, untrusted plugins or unapproved external references. Do not expose raw HTML or active project content as a preview. Missing isolation means the affected operation stays unavailable.

## Agent authorization and compatibility

Keep authenticated REST as the policy boundary. A LAN MCP bridge uses Depot over HTTP with a configured base URL and bearer credentials. Keep the stdio entry point and local invocation compatibility. Remote clients need neither SQLAlchemy access nor a mapped share. Use protected transport for credentials and private content. Do not enable LAN exposure or alter firewall settings as a side effect.

| Scope | Allowed operations after source and role checks |
| --- | --- |
| `search` | Search, visible facets, permitted detail and technical fields, categories and visible collections |
| `preview` | Request and stream bounded authorized previews. No original fallback or unguarded redirect. |
| `download` | Retrieve eligible originals, intact archives, versions and ordinary groups. Packaging unchanged authorized files into a ZIP, including existing Unreal folders, needs download only. |
| `export` | Request selective archive extraction or conversion, read own job status and cancel own job. Retrieving those results requires both `export` and `download`, including on cache hits. |
| `admin` | Explicitly authorized administrative operations only, with an administrator role. No implicit data scopes or token delegation. |

Resolve an identity containing the user, auth mode, token ID, normalized scopes, expiry and source grants. Apply it at route and service boundaries including media, job lists, status, redirects and MCP tools. Reject invalid bearer credentials with 401 even in guest or open-admin mode. Deny insufficient authority with 403 or non-disclosing 404. Never fall through to a session or guest principal for a supplied invalid token. Preserve existing intentional browser guest and session policies separately.

Legacy `read` maps to `search` and `preview`. Preserve `download` for tokens carrying it. Never grant export or administration through this translation. Historical issuance stored the same defaults for omitted and empty lists. Translate the actual stored grants without guessing intent. On new issuance preserve documented defaults for omission and reject empty, invalid or unknown requests. Prevent agents from minting broader tokens or changing their own permissions. Audit denials and sensitive actions without logging credentials.

Preserve signatures and return fields for `search_assets`, `get_asset_details`, `list_categories`, `list_collections`, `get_asset_preview`, `get_asset_download_url` and `get_asset_source_path`. Protect URL generation and byte retrieval. Keep credentials out of URLs. Document any previously unscoped operation that now requires reissuance. Never silently elevate an existing token to maintain an unintended bypass.

**Source-path exception.** Preserve the tested local in-process or trusted stdio administrator lookup with a valid legacy read and download token and permissible source. The current schema has no path grant. Add an explicit trusted-client policy for any other path lookup, bound to client and library and requiring search and download rights. Deny by default for LAN clients, including administrator-owned tokens. Never trust a caller-supplied local flag. Check every payload for unintended path disclosure.

**Proposed additive API.** Keep legacy results flat by default. Add optional filters for kind, format, application, library, grouping, page and search mode. Add capability, provenance, technical specification and relationship fields only when visible. New operations can use these shapes.

| Operation | Response and checks |
| --- | --- |
| `POST /api/assets/{id}/exports` with selected component IDs and profile | 202 with opaque job ID or existing authorized job, 409 for stale membership, 422 for unsupported profile |
| `GET /api/jobs/{id}` | Requester-authorized progress, pending, ready, failed, cancelled or expired. No private payload in the global dashboard. |
| `GET /api/exports/{id}/download` | Reauthorize, validate revision and stream completed result. No server path. Report expiry or offline source explicitly. |

Expose matching request and status tools through MCP. Existing `get_asset_download_url` remains for ordinary downloads. Document configuration using placeholders for `DEPOT_BASE_URL` and `DEPOT_API_TOKEN` plus a search, preview, detail and authorized retrieval example. Validate actual transport, including a delayed poll after dashboard history expires.

## Local and LAN intelligence

Extend `SemanticSearchProvider` with capability discovery and provider adapters. Support Ollama and LM Studio endpoints on this machine or approved LAN hosts. Probe the actual model and operation. Do not assume every model supports image embeddings, cross-modal search or vision. Retain a working keyword path without a provider.

- **Host profile.** Store host ID, endpoint reference, transport policy, secret reference, enabled operations, provider, model revision, vector dimensions and allowed libraries. Keep endpoint values and secrets in private configuration. Restrict outbound destinations and redirects. Inference hosts receive only necessary inputs and never need catalog or filesystem access.
- **Independent controls.** Each host has its own maximum active jobs, per-operation slots, queue depth, byte and pixel budgets, batch size, timeout, retry ceiling, rate limit, timezone and allowed processing windows. Enforce aggregate application ceilings too. Enforce provider-specific memory or GPU limits only where supported. Show unsupported controls explicitly. Pausing one host must not stop another.
- **Scheduling.** Queue automatic text and image embeddings on enablement and eligible changes. Honor host windows and resource budgets. Vision supports immediate, scheduled and manual modes. Respect pause, cancel, retry and restart. No silent fallback to an external host. Retain work while offline and prevent a slow host from blocking downloads or other hosts.
- **Input policy.** Recheck source and license permission at dispatch. Use bounded previews stripped of private metadata. Exclude private notes, personal collections, precise location and secrets from shared inputs. Separate marketplace lookups from AI and disable public enrichment for photographs by default, including bulk or resumed jobs.
- **Incremental storage.** Key vectors by item or occurrence, modality, input revision, preprocessing revision, provider, model and dimensions. Reuse only compatible authorized results. Text-only changes need no image inference. Publish a new vector generation before retiring an old one. Never mix incompatible spaces.
- **Ranking.** Support keyword, semantic, hybrid, image-query and visual similarity modes. Limit candidates to authorized, matching sources before truncation. Combine ranked lists by Reciprocal Rank Fusion, summing `1 / (k + rank)` per item with one-based ranks and a configurable positive constant. Use deterministic ties. Group and paginate on the server. Report unavailable modalities and label keyword fallback.
- **Review.** Store proposed tags, descriptions and categories apart from approved fields. Record input revision, model, host identifier, time, decision and reviewer. Preserve rejected proposals and protect human edits. Recheck stale inputs before approval. Index approved shared content only. Surface processing progress, unavailable capabilities and per-host failures without leaking secrets.
