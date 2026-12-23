# Depot REST API & MCP Reference

Interactive OpenAPI documentation is served live at **`/api/docs`** (ReDoc at `/api/redoc`).

## Authentication

Depot supports two authentication mechanisms:
1. **Session Cookie (`depot_session`)** — issued by `POST /api/auth/login` (`HttpOnly`, `SameSite=Lax`).
2. **Bearer API Token** — `Authorization: Bearer dpt_...` generated via `POST /api/auth/tokens`.

All endpoints except `/api/health`, `/api/auth/config`, `/api/auth/login`, and `/api/auth/register` (when enabled) require authentication. When **No-Login Mode** is active (`auth_required: false`):
- If `no_login_role` is `"user"` (default), unauthenticated callers receive a read-only `guest` principal (`role: "user"`, `is_guest: true`) permitted to browse and download, while mutations and admin endpoints return `403`.
- If `no_login_role` is `"admin"`, unauthenticated callers receive the active admin account (solo single-user mode).

Admin endpoints enforce `role == "admin"`. Bearer calls also require the `admin` scope. Data calls require the applicable `search`, `preview` or `download` scope and source rights. Legacy `read` tokens retain search and preview access. Invalid bearer credentials return 401, including in No-Login Mode. Token management runs through the browser workflow.

## Key REST Endpoints

| Group | Method & Path | Description |
| --- | --- | --- |
| System | `GET /api/health` | Service health check |
| Auth | `GET /api/auth/config` | Auth requirement, visitor mode, and self-registration flags |
| Auth | `PATCH /api/auth/access-settings` | Admin toggle for `auth_required`, `no_login_role`, `allow_self_registration` |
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
| Assets | `GET /api/assets` | FTS5 search + facets + pagination |
| Assets | `GET /api/assets/shelves` | Recently added, viewed, most downloaded |
| Assets | `GET/PATCH /api/assets/{id}` | Detail view / admin manual edit |
| Assets | `GET /api/assets/{id}/manifest` | Cached read-only package file list |
| Assets | `POST /api/assets/{id}/reindex`, `/enrich` | Single-asset background jobs |
| Assets | `POST /api/assets/bulk` | Bulk tag, collection, publisher, category, reindex, enrich |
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

Run the authenticated stdio MCP server:

```powershell
$env:DEPOT_API_TOKEN = "dpt_your_token_here"
$env:DEPOT_BASE_URL  = "http://127.0.0.1:8000"
python -m app.mcp_server.server
```

### Exposed Tools
- `search_assets` — keyword + category/UE version/format search
- `get_asset_details` — full asset record, versions, tags, links
- `list_categories` — all categories and counts
- `list_collections` — accessible team/project/personal collections
- `get_asset_preview` — authorized thumbnail/video URLs
- `get_asset_download_url` — authorized ID-based download URL
- `get_asset_source_path` — read-only network/UNC path
