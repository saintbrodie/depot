# Depot REST API & MCP Reference

Interactive OpenAPI documentation is served live at **`/api/docs`** (ReDoc at `/api/redoc`).

## Authentication

See [connection ownership review](#connection-ownership-review) for the Storage workflow.

Depot supports two authentication mechanisms:
1. **Session Cookie (`depot_session`)** — issued by `POST /api/auth/login` (`HttpOnly`, `SameSite=Lax`).
2. **Bearer API Token** — `Authorization: Bearer dpt_...` generated via `POST /api/auth/tokens`.

All endpoints except `/api/health`, `/api/auth/config`, `/api/auth/login`, and `/api/auth/register` (when enabled) require authentication. When **No-Login Mode** is active (`auth_required: false`):
- If `no_login_role` is `"user"` (default), unauthenticated callers receive a `guest` principal (`role: "user"`, `is_guest: true`) permitted to browse and download. The optional `allow_guest_collection_editing` setting also permits creating or editing shared team and project collections and adding or removing visible items, including photo groups. It defaults to `false`. Other mutations and admin endpoints return `403`.
- If `no_login_role` is `"local"`, anonymous administrative access is available through direct loopback requests to a loopback host. Remote requests and requests with forwarding headers require authentication.
- If `no_login_role` is `"admin"`, the legacy configuration still grants anonymous callers the active admin account. The access mode picker offers `"local"` for solo use.

Admin endpoints enforce `role == "admin"`. Bearer calls also require the `admin` scope. Data calls require the applicable `search`, `preview` or `download` scope and source rights. Legacy `read` tokens retain search and preview access. Invalid bearer credentials return 401, including in No-Login Mode. Token management runs through the browser workflow.

## Key REST Endpoints

| Group | Method & Path | Description |
| --- | --- | --- |
| System | `GET /api/health` | Service health check |
| Auth | `GET /api/auth/config` | Auth requirement, visitor mode, self-registration and visitor collection flags |
| Auth | `PATCH /api/auth/access-settings` | Admin toggle for `auth_required`, `no_login_role`, `allow_self_registration`, `allow_guest_collection_editing` |
| Auth | `POST /api/auth/login`, `POST /api/auth/register`, `POST /api/auth/logout`, `GET /api/auth/me` | Session lifecycle |
| Auth | `POST /api/auth/change-password` | Update current user password |
| Tokens | `GET/POST/DELETE /api/auth/tokens` | Manage API / MCP Bearer tokens |
| Users | `GET/POST/PATCH /api/users` | Admin user management (with self/last-admin lockout guard) |
| Libraries | `GET/POST /api/libraries`, `GET/PATCH/DELETE /api/libraries/{id}` | Library connection CRUD |
| Libraries | `POST /api/libraries/{id}/test` | Read-only connection health check |
| Libraries | `POST /api/libraries/{id}/dry-run` | Fast discovery preview report |
| Libraries | `POST /api/libraries/{id}/scan` | Queue incremental background scan |
| Libraries | `POST /api/libraries/{id}/enrich` | Queue public metadata enrichment |
| Libraries | `POST /api/libraries/{id}/relocate/preview`, `/apply` | Portable root relocation |
| Assets | `GET /api/assets` | FTS5/hybrid/semantic search (`mode`, `result_mode=combined\|packs\|files`, bound `cursor`) + facets + pagination |
| Search Context | `POST /api/search/context` | Compact, authorized, budget-bounded agent retrieval context (`result_mode`, bound cursors returning `409 restart_required` on mismatch, terminal `budget_too_small`) |
| Items & Products | `GET /api/items/{item_id}`, `GET /api/items/{item_id}/members` | Unified `ProductDetail` v1 resolver (works for physical assets and virtual groups) + paged member listing |
| Unified Delivery | `POST /api/items/{item_id}/delivery-plan`, `POST /api/items/{item_id}/deliver` | Side-effect-free delivery plan and revision-bound verified download/ZIP staging |
| Local AI | `GET/PATCH /api/ai/libraries/{id}/policy`, `GET /api/ai/libraries/{id}/payload-preview`, `GET /api/ai/coverage`, `GET /api/ai/jobs`, `POST /api/ai/jobs/{id}/retry` | Per-library AI consent (`off\|manual\|automatic`), outbound payload preview, coverage, and explicit retry |
| Assets | `GET /api/assets/shelves` | Recently added, viewed, most downloaded |
| Assets | `GET /api/assets/{id_or_url_slug}` | Scope-checked detail by stable ID or readable URL slug. Summary and detail responses include `url_slug`. |
| Assets | `PATCH /api/assets/{id}` | Admin manual edit |
| Assets | `POST /api/assets/{id}/web-sources` | Admin confirms a public source URL and can save a reviewed summary as the asset description. This operation stores the reference locally. |
| Items | `POST /api/items/{id}/web-sources` | The same local source workflow for physical and virtual items. |
| Enrichment | `GET /api/enrichment/review[/{item_id}]` | Admin-only local candidates and field provenance. The list supports cursor, library and set scope and a reason filter. |
| Enrichment | `POST /api/items/{id}/source-decisions` | Admin confirms, rejects, unlinks, replaces or locks selected fields against the reviewed candidate revision. |
| Enrichment | `POST /api/items/{id}/source-decisions/{decision_id}/undo` | Undo a current decision while its evidence and affected sources still match. |
| Enrichment | `POST /api/enrichment/review/batch` | Apply up to 25 reviewed decisions with an individual result and undo ID per successful row. |
| Enrichment | `POST /api/enrichment/preview` | Preview the exact public Brave query. The returned local browser URL rechecks the user, expiry and current source policy before redirecting. |
| Enrichment | `GET /api/enrichment/providers` | Report the disabled state and admission requirements for live provider operations. |
| Assets | `GET /api/assets/{id}/previews` | Scope-checked (`preview`) preview URL list |
| Assets | `PUT/POST /api/assets/{id}/cover`, `POST /api/assets/{id}/cover/discover` | Admin-only cover selection, image upload, and read-only ZIP artwork discovery |
| Assets | `GET /api/assets/{id}/download-info` | Scope-checked (`download`) download URL metadata |
| Assets | `GET /api/assets/{id}/manifest` | Cached read-only package file list |
| Assets | `POST /api/assets/{id}/reindex`, `/enrich` | Single-asset background jobs |
| Assets | `POST /api/assets/bulk/preview` | Preview bulk tag/collection/category/publisher change without modifying data |
| Assets | `POST /api/assets/bulk` | Bulk tag, collection, category (artist+admin), publisher, reindex, enrich (returns `batch_id`) |
| Assets | `POST /api/assets/bulk/{batch_id}/undo` | Reverse a recorded reversible bulk change batch |
| Collections | `GET/POST /api/collections`, `GET/PATCH/DELETE /api/collections/{id}` | List, create, open, edit collection details, or delete |
| Collections | `POST /api/collections/{id}/assets`, `DELETE /api/collections/{id}/assets/{asset_id}` | Add or remove a visible catalog item |
| Smart Collections | `GET/POST/PATCH/DELETE /api/smart-collections`, `GET /api/smart-collections/{id}` | Dynamic saved queries re-evaluated per viewer |
| Health | `GET /api/health/catalog` | Viewer-scoped catalog health, denominators, uncategorized/unknown, missing previews, exact duplicates, failed jobs |
| Downloads | `GET /api/downloads/assets/{asset_id}?version_id=...` | ID-based Range stream or cached ZIP |
| Downloads | `PUT /api/downloads/assets/{asset_id}/bundle-manifest` | Administrator approves exact folder membership by catalog ID |
| Downloads | `GET /api/downloads/assets/{asset_id}/bundle` | Download the approved payload and attribution ZIP |
| Exports | `GET /api/assets/{asset_id}/zip-members` | Bounded authorized member inventory for a standalone ZIP |
| Exports | `POST /api/assets/{asset_id}/exports` | Queue selected ZIP members and return a private job ID |
| Exports | `GET /api/jobs/{job_id}` | Poll a private export job |
| Exports | `POST /api/jobs/{job_id}/cancel` | Cancel a queued or running export |
| Exports | `GET /api/exports/{job_id}/download` | Download the ready result after reauthorization |
| Downloads | `GET /api/downloads/history` | Download history log |
| Media | `GET /api/media/thumbnails/{preview_id}` | Authorized preview image/video |
| Org | `/api/categories`, `/api/tags`, `/api/collections`, `/api/favorites`, `/api/assets/{id}/notes` | Virtual organization |
| Jobs | `GET /api/jobs/active` | Live progress polling for active & recently finished jobs |
| Admin | `GET /api/admin/dashboard`, `/issues`, `/jobs`, `/settings`, `/audit-logs`, `/export` | Admin dashboard & catalog export |
| Admin | `GET /api/admin/publishers`, `POST /api/admin/publishers/merge`, `POST /api/admin/tags/merge` | Cleanup & taxonomy merging |
| Admin | `PATCH /api/admin/links/{link_id}`, `POST /api/admin/links/{link_id}/recheck` | Repair and re-check broken links |
| Admin | `GET/PATCH /api/admin/network` | Detect LAN URLs and toggle `0.0.0.0` binding |

## Local AI hosts and visual search

The [Administrator Guide](ADMIN_GUIDE.md#local-ai-servers) explains the model roles, setup and library processing. The host configuration uses `text_embed` for text embeddings, `image_embed` for image embeddings, and `vision` for preview descriptions and suggestions.

| Method and path | Behavior |
| --- | --- |
| `POST /api/ai/probe` | Discover model IDs at a local or LAN endpoint. |
| `GET/POST /api/ai/hosts` | List or create server configurations. A model assignment maps an operation in `enabled_operations` to its model ID in `models`. |
| `PATCH /api/ai/hosts/{id}` | Update an existing server. When adding a role, include the existing assignments and operations you want to keep, since the supplied maps and lists replace their previous values. |
| `POST /api/ai/hosts/{id}/probe` | Test the saved connection and its configured model operations. |
| `POST /api/ai/libraries/{id}/enqueue` | Queue analysis for eligible sources in an enabled library. |
| `POST /api/search/image` | Upload a reference image up to 12 MB as multipart `file`, with optional `library_id` and `limit`. Depot prepares the image for the active image embedding host and searches compatible indexed previews. Send `include_assets=true` to include a permission-filtered asset summary with each match. |
| `GET /api/assets/{id}/similar?modality=image` | Find visually similar assets using the indexed preview of an existing asset. Use `modality=text` for similarity based on indexed catalog text. |

Visual results require image embeddings built with a compatible model and current previews. The result applies the caller's asset search permissions.

## Delivery and local analysis permissions

Set delivery through `POST /api/items/{item_id}/deliver` requires the selection revision from `delivery-plan`. Send the same scope, version, occurrence and selected ZIP members. A changed directory inventory or selection revision requires a fresh plan. The legacy directory download also validates the current inventory before serving bytes.

Text queries in Files mode include authorized ZIP member matches in `components`. Use `component_total` and `component_total_pages` for that result list. To retrieve a member, use its container's selected export operation with the member ID.

An administrator can restore catalog metadata with `PATCH /api/assets/{id}` and a `clear_overrides` list of field names. The names are `title`, `description`, `publisher`, `category_slug`, `subcategory` and `ue_versions`. A scan can recover a missing baseline for an older override. An individual request may edit and restore different fields.

Sources without an explicit operation list follow their library's AI processing policy. An administrator can use `PUT /api/ai/assets/{asset_id}/analysis-permission` to exclude a source with `{"allow": false}` or permit analysis on its operation list with `{"allow": true}`. Source license restrictions and library or host settings still apply. This endpoint changes analysis permission only.

## Photography

`GET /api/assets?group_photos=true` returns original groups as single cards and finished edits as independent results. Matching members are filtered before counting and pagination. Use `package_format=raw` or `package_format=jpeg` to select a format family. The optional `photo_group` field includes the displayed member, matching member IDs, the selected downloadable member when authorized, and the shared organization.

Folder manifest approval accepts `payload_ids` and optional `attribution_ids`. Supply distinct catalog IDs for regular files within the cataloged folder, with at least one payload file and at most 64 total inputs. Approval replaces the current manifest and records an audit event. The detail response includes `component_bundle_url` when the caller can download the full manifest. ZIP delivery requires `download` and all applicable source and relationship grants. Missing required inputs fail the request. Approval changes catalog records only.

ZIP exports accept `member_ids` from the same standalone archive and the optional `zip-members` profile. The ZIP must pass bounded directory and member validation. Recognized license and attribution files in the selected members' directory ancestry are included. Request and job endpoints require `export`, a known source license and explicit source permission. Downloads require both `export` and `download`. A bearer job belongs to the exact token that requested it. Signed-in browser jobs belong to the requesting user. Poll results include `ready`, `failed`, `cancelled` or `expired`. The download revalidates the source, grants and cache lifetime.

To create an opt-in Automatic connection, send `library_type: "automatic"` with optional `discovery_config.exclude_paths` and `discovery_config.allow_software`. Exclusions are source-relative. Software inventory is disabled by default. Dry run shows recognized formats, classified kinds, exclusions and coverage before a full index scan. Existing connection defaults are preserved. Asset search accepts additional `kind`, `application` and source-relative `folder` constraints. The search response includes authorized kind and application facets, with grouped-card counts when photo grouping is enabled.

For an existing connection, call `POST /api/libraries/{id}/discovery-policy/preview` with the proposed `discovery_config`. Set `discovery_hint` to `automatic` or `unreal` and use `subtree_hints` to map source-relative paths to either value. The report shows added and unmatched inventory, coverage, and conflicting package boundaries. A complete, compatible report provides a confirmation valid for 15 minutes. Send it with the same configuration to `POST /api/libraries/{id}/discovery-policy/apply` from the same principal. Apply rechecks the source and catalog, saves the Automatic policy and records an audit event. Indexing is an independent user action.

| Method and path | Behavior |
| --- | --- |
| `GET /api/photos/{id}` | Read a visible photograph group, its authorized files and shared organization |
| `POST /api/photos/{id}/favorite` | Toggle the user's favorite on the photograph |
| `POST /api/photos/{id}/tags` and `DELETE /api/photos/{id}/tags/{tag_id}` | Modify shared tags |
| `PUT/DELETE /api/photos/{id}/collections/{collection_id}` | Modify the photograph's collection membership |
| `GET /api/photos/review` and `POST /api/photos/review/{relationship_id}` | List and decide current relationship suggestions as an administrator |

Use the existing asset endpoints for file-specific metadata, favorites, tags and collections. Ordinary requests to `GET /api/assets` retain flat results.

## MCP Server (Optional Agent Integration)

Depot's MCP stdio server supports two modes:

1. **Local mode (`DEPOT_MCP_MODE=local`, default)** — direct in-process SQLAlchemy session (preserves legacy trusted local administrator `get_asset_source_path` lookup):
```powershell
$env:DEPOT_MCP_MODE  = "local"
$env:DEPOT_API_TOKEN = "<depot-api-token>"
$env:DEPOT_BASE_URL  = "http://127.0.0.1:8000"
python -m app.mcp_server.server
```

2. **Remote / LAN HTTP bridge mode (`DEPOT_MCP_MODE=http`)** — communicates strictly with Depot's authenticated REST API over HTTP using `Authorization: Bearer <depot-api-token>`. Requires **no database access** and **no mapped network share**. `get_asset_source_path` is **denied by default** over LAN, even for administrator-owned tokens:
```powershell
$env:DEPOT_MCP_MODE  = "http"
$env:DEPOT_BASE_URL  = "http://<depot-host>:8000"
$env:DEPOT_API_TOKEN = "<depot-api-token>"
python -m app.mcp_server.server
```

Example agent workflow (search context -> preview -> authorized download):
1. Call `list_library_sets` to obtain visible logical library IDs. Call `search_asset_context` with `{"task": "Studio furniture collection", "result_mode": "combined", "limit": 8, "max_bytes": 12000}` and an optional `library_set_id`. Keyword is the default. Request Hybrid or Semantic explicitly for a scope that permits query embedding.
2. Call `get_asset_details` (returns `ProductDetail` with detected vs. advertised compatibility and source provenance) / `get_asset_preview` (requires `preview` scope) for the selected ID.
3. Call `get_asset_download_url` (requires `download` scope) and fetch the returned URL with `Authorization: Bearer <depot-api-token>`.
4. For selective ZIP members, call `request_archive_export`, poll `get_export_status` (works after dashboard history expires), and fetch the result with both `export` and `download` scopes.
5. For a product, release or exact set of creative members, call `preview_item_delivery` with the item ID and optional member or release selection. An eligible response contains the reviewed REST method, URL and body. Send the request with the same token. Live authorization and the selection revision are checked again before byte delivery.

Wire-budget guarantees (`DEPOT_MCP_MODE=http` and `local`):
- Stdio responses use compact JSON-RPC 2.0 framing (no pretty-printing) and enforce `max_bytes` (`512`–`32,768`) against the **complete serialized UTF-8 JSON-RPC response line including envelope, escaping, normalized absolute URLs, and trailing newline**.
- When even one stripped candidate exceeds `max_bytes`, Depot returns a terminal `truncation_reason: "budget_too_small"` envelope with `minimum_bytes` and `next_cursor: null`.
- Pagination cursors bind the catalog generation and query/filter signature; stale or mismatched cursors fail closed with `409` / `restart_required`.

### Exposed Tools
Legacy 7 tools (preserved signatures and return fields):
- `search_assets` — keyword + category/UE version/format search
- `get_asset_details` — full item/product record (`ProductDetail` v1), versions, tags, links, detected vs. advertised compatibility
- `list_categories` — all categories and counts
- `list_collections` — accessible team/project/personal collections
- `get_asset_preview` — authorized thumbnail/video URLs
- `get_asset_download_url` — authorized ID-based download URL
- `get_asset_source_path` — read-only network/UNC path (trusted local admin + legacy `read` + `download` only; denied in HTTP/LAN mode)

Additive M8 / Phase 6 tools:
- `search_asset_context` — compact, wire-budget-bounded, authorized candidate context supporting `result_mode` (`combined|packs|files`), bound cursors, and explicit truncation/refusal labels
- `request_archive_export` — queue a private selective ZIP member export job
- `get_export_status` — poll a caller-owned export job by opaque job ID
- `cancel_archive_export` — cancel a queued or running caller-owned export job

Creative Library tools:

- `list_library_sets` returns visible logical libraries with authorized physical connection IDs.
- `preview_item_delivery` returns a compact delivery review. Eligible results include the exact REST request for the reviewed product, release or selected occurrences. This call leaves delivery to the caller.

## Connection ownership review

Administrators can post the library creation fields to `POST /api/libraries/plan`. The response includes `can_apply`, `managed_exclusions`, `effective_discovery_config`, `conflicts` and `warnings`. A successful review returns a principal-bound `confirmation` valid for 15 minutes. Submit the original fields and confirmation to `POST /api/libraries`. For the reviewed Save and scan action, submit `auto_scan: true` and use `scan_confirmation` as the confirmation.

Disjoint roots support direct creation. Overlapping parents require review. Duplicate roots, unverified alternate UNC mappings and children inside an included parent are blocked. On HTTP 409, read `detail.code`, `detail.message` and `detail.review` and request a fresh review. Exclusions take effect before the initial scan. Connection metadata and the initial job have separate commits.

## Folder selection and reviews

Automatic connections accept `scope_version: 2`, `selection_mode` (`all` or `selected`), `include_paths` and `exclude_paths`. Paths are slash-separated and relative to the physical connection. Each list supports up to 1,000 nonredundant rules. Exclusions take priority. Use the returned effective configuration to display managed skips.

Page through `GET /api/libraries/browse` with `within`, `path`, `page_size` and the returned `next_cursor`. A changed directory or expired cursor returns 409. A partial page can contain zero directories and a continuation cursor.

For an existing connection use `/api/libraries/{id}/discovery-policy` with these operations.

| Method and suffix | Result |
| --- | --- |
| POST `/estimate` | Currently visible cached items inside the proposed selector and the time of the last scan. Unknown values are null. |
| POST `/reviews` | Queue a private inventory review and return its ID with HTTP 202. |
| GET or DELETE `/reviews/{job_id}` | Read progress and the final report, or cancel a pending review. |
| GET `/history` | Up to 50 prior revisions, newest first. To restore an Automatic revision, review its configuration and apply its new confirmation. |
| POST `/preview` or `/apply` | Synchronous review or signed application with a fresh inventory check. Incomplete coverage cannot authorize application. |

Review and estimate bodies accept `discovery_config`. Applying also requires `confirmation`. A review separates newly observed rows, policy-hidden rows and unmatched rows. Original data, identity and curation stay with their physical connection.

## Scanning one folder

Send `{"subtree":"Camera A/Daily"}` to `POST /api/libraries/{id}/scan` to queue a source-relative folder. An omitted subtree requests the complete connection. An empty, excluded, linked or unavailable subtree, a file, or a path cutting into a native package receives 422. A conflicting active scan receives 409. Equivalent requests reuse the active job.

The worker checks the physical folder, root, saved policy and mount sentinel again before scanning and reconciling. The job result reports its covered subtree and `grouping_deferred`. Only a complete subtree can mark missing files inside it. A full scan updates cross-folder memberships. Progress includes committed observations and pending directories. An interrupted job that resumes under a different mount, policy or handler reports partial coverage and needs a fresh scan for missing-file reconciliation.

## Library sets

Administrators can review a named set with `POST /api/library-sets/plan`. Send a UUID `request_id`, a `name`, optional `shared_with_team`, and ordered `members`. Each member supplies either an existing `library_id` or a `location` using the normal library creation fields. New locations scan by default. Submit the same body with the returned `confirmation` to `POST /api/library-sets`. A replay with the same request ID returns the original set. A changed request under that ID returns 409.

Use `GET /api/library-sets` or `GET /api/library-sets/{id}` to read the caller's visible sets and members. Owners can remove membership with `DELETE /api/library-sets/{id}/members/{library_id}?revision=N`. Authorized managers can retry an interrupted member scan with `POST /api/library-sets/{id}/members/{library_id}/retry`. Relocate through the physical connection's reviewed relocation endpoints.

Pass `library_set_id` to asset, folder, component, shelf, image and agent searches or save it in a smart collection definition. Supplying `library_id` also restricts results to that physical member. Scopes, permissions and availability remain attached to the physical connection.

## Media playback

Use an authorized cached preview URL from the detail gallery or the card's `audio_preview_url` for audition. Audio and video playback previews use a 30-second maximum. Missing, superseded and revoked playback artifacts return 404, including on range and conditional requests.

Details can also provide `original_stream_url`. This action requires both preview and download access for the current principal and token. The legacy `GET /api/media/stream/{asset_id}` route serves the verified original file inline with range support and transfer auditing. Regenerate playback derivatives to replace historical unbounded or copied media.
