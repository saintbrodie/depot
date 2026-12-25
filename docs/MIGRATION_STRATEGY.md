# Additive migration and recovery strategy

[Approved Consolidation Roadmap (Authoritative)](consolidation/IMPLEMENTATION_ROADMAP_AND_RELEASE_GATES.md) · [Catalog Identities & Migration](consolidation/CATALOG_IDENTITIES_AND_MIGRATION.md) · [Contracts](ARCHITECTURE_CONTRACTS.md)

> [!NOTE]
> The consolidation roadmap under `docs/consolidation/` is the authoritative specification for revisions `0009` through `0014`. Legacy planning links (`IMPLEMENTATION_PLAN.md`, `MILESTONES.md`) are retained for historical reference.

Use disposable databases and generated fixtures throughout development. Production cutover is a separate deployment decision after evidence exists.

## Consolidation Revisions (`0009`–`0012` shipped)

- `0009_item_identity`: Adds `catalog_groups`, `catalog_memberships`, `catalog_product_fields`, `catalog_product_sources`, and `catalog_product_releases` with item-keyed identity and offline provenance.
- `0010_item_curation`: Atomically rebuilds `asset_tags`, `favorites`, `collection_assets`, and `asset_notes` to carry canonical `item_id` foreign keys and deterministically migrates legacy `photo_*` curation rows without losing user state.
- `0011_delivery_snapshots`: Binds `asset_previews` to items/occurrences and adds `delivery_manifests`, `delivery_members`, and `download_history` delivery snapshot bindings.
- `0012_item_search`: Adds item-keyed `items_fts` FTS5 index, `catalog_search_meta` generation counters for keyset cursor binding, and `catalog_folder_index` for maintained folder navigation.

All backup and restore operations (`scripts/backup.ps1`, `scripts/restore.ps1`, `scripts/backup.sh`, `scripts/restore.sh`) use SQLite's online `.backup()` API (WAL-safe), verify `PRAGMA integrity_check` and `PRAGMA foreign_key_check`, refuse to restore while Depot holds `.depot-lock`, and remove stale `-wal`/`-shm` sidecars before restoring.

## Why the first migration needs care

- [Revision 0001](../backend/alembic/versions/0001_initial_schema.py) calls `Base.metadata.create_all` with live models. A fresh upgrade can therefore already contain newer tables before later revisions execute. Its downgrade drops the schema and is unsafe for recovery.
- [Startup schema creation](../backend/app/services/seed.py) also uses `create_all` and FTS5. Some working databases may have no Alembic version table. `create_all` does not upgrade columns on existing tables.
- [Alembic](../backend/alembic/env.py) gets its URL from application settings. [Settings](../backend/app/config.py) can load more than one environment file and create directories. The database uses SQLite WAL and foreign keys. Do not assume a command points to a test store from the working directory alone.
- `Asset` has a unique library and relative path pair. `AssetEmbedding.asset_id` is unique. Reusing a path for a virtual group or putting a second modality in the old embedding row would break data or identity.

## Before changing models

1. Capture the baseline schema from the reviewed commit on isolated storage. Include tables, columns, types, defaults, indexes, foreign keys, uniqueness, FTS definition and revision. Keep sanitized schema expectations and a synthetic fixture generator in tests. A baseline fixture must not import future ORM definitions to generate its old schema.
2. Generate a representative legacy catalog. Include multiple libraries, an Unreal package with versions and a preview, tags, notes of different visibility, favorites from two users, collections, user edits, links, download history, a job and an old vector. Record reference IDs and expected associations.
3. Capture deterministic comparisons of protected records keyed by stable ID, excluding only documented volatile fields. Counts alone cannot detect reassigned tags. Save FTS queries and expected visible results. Check both `PRAGMA integrity_check` and `PRAGMA foreign_key_check` on each test database.
4. Rehearse backup and recovery before migration. Stop all writers, workers and schedulers. Take a consistent SQLite backup with the SQLite backup API or an equivalent tested snapshot aware of WAL. Never copy only a live main file. Validate a restored copy in a new isolated directory. Protect backups like the original catalog.

## One controlled upgrade path

Preflight schema state before seeding, importing a mutating startup path or starting workers. Take an exclusive application maintenance lock. Validate resolved DB and data paths, storage capacity, backup, schema version and integrity. Fail closed if another writer is active, there is unexpected schema drift, a revision is newer than supported or a destination overlaps a source.

| Starting condition | Handling on an isolated copy |
| --- | --- |
| Empty database | Run the revision chain to head. Ensure each new revision compares any structures already created by live metadata against the expected definition. |
| Exact versioned baseline | Run forward additive revisions from `0001_initial_schema`. Preserve the ledger. |
| Known unversioned startup schema | Verify the complete frozen baseline signature including FTS and constraints. Only then record the matching baseline revision and run forward. Never blindly stamp head. |
| Previously migrated, at head | Verify schema and data. A second run changes no records or associations. |
| Partial, unknown, inconsistent or newer | Stop and report a redacted difference. Rehearse repair on a separate copy before resuming. Do not guess a version. |

Keep published revision history intact. For later revisions, create missing objects explicitly and accept an existing object only after exact compatibility checks. A simple existence guard can hide drift. Route fresh installs and legacy upgrades through one tested bootstrap path. Keep runtime startup from creating a mixed schema or writing to an unupgraded store. Preserve test fixture initialization with equivalent validation.

## Foundation implementation

The new catalog tables use separate ORM metadata. This keeps the frozen initial revision's live `create_all` call from creating newer catalog tables prematurely. `baseline_0001.sql` describes the existing SQLite schema and `catalog_0002.sql` defines the additive foundation. The upgrade path validates these snapshots and checks data integrity before modifying an existing catalog. The service can initialize an empty store. It requires an explicit offline `alembic upgrade head` for an existing store at an earlier revision.

The server holds an advisory lock for the lifetime of the catalog. The offline upgrade uses the same lock and a SQLite write transaction. Stop other SQLite writers independently if they do not use Depot's lock. The upgrade puts a verified backup beside the catalog in `backups/` before stamping or changing an existing store. Use a backup as the rollback source. Keep backup and lock locations within private application storage.

The photography revision `0003_photo_groups` adds separate group organization and current relationship pointers. It leaves existing file favorites, tags, collections and source grants in place. Rehearsal covered fresh databases, both legacy startup forms and a database already at `0002_catalog_foundation`.

Revisions `0004_folder_delivery` and `0005_zip_exports` add authoritative folder manifests and private export request records. Existing physical asset IDs and Unreal downloads retain their original schema. Artifact bytes and scratch files remain outside SQLite in the configured application cache. A cache result can be discarded and rebuilt after current source and license checks.

## Staged additions

The names below identify responsibilities. The integration owner freezes concrete table names and revision IDs with each implementation slice. Use explicit SQLAlchemy or Alembic definitions, indexed foreign keys and uniqueness checks. Prefer side tables over rebuilding populated SQLite tables.

| Change set | Additions and compatibility rules |
| --- | --- |
| M1 core | Add the item registry, source occurrence mappings, handler and revision, format and application links, rights and provenance, capabilities, scan coverage and relationship evidence. Register each legacy asset with its existing UUID. Leave existing path and version keys intact. |
| M2–M3 grouping | Add stable group IDs, membership roles, reviewer decisions and group-scoped tag, favorite and collection links. Retain file rows. Store original field provenance and sidecar revisions. Never promote a file tag to a group merely because a pair is discovered. |
| M4 delivery | Add explicit member manifests, per-source policy references, job owner and grant context, revision-aware result records and active request uniqueness. Keep credentials out of jobs. Preserve authorized legacy direct and package download records. |
| M5–M6 formats and classification | Extend handler registrations, technical fields, discovery-mode/hint policy, optional subtree exclusions/overrides, taxonomy/provenance and derivative profiles. Keep unsupported attributes nullable and unconfirmed fields separate. Preserve namespaced Unreal metadata and current previews during transition. |
| M7 AI | Add inference host policy references, per-modality vectors, model/prompt/preprocessing generation, bounded observation evidence, job leases, exact hash evidence, suggestions and review history. Keep retrieval-only evidence distinct from confirmed metadata, and its opt-in source policy off by default. Keep legacy single-vector table readable; copy a compatible vector only when its provenance and dimensions are known. Otherwise retain it and schedule a new eligible embedding only when explicitly enabled. |
| M8 clients | Normalize legacy grants at read time. Add scope policy and auditing without duplicating raw tokens. Add versioned saved dynamic-query definitions, owner/visibility, context retrieval budgets and private audit/telemetry where needed. Preserve old session, tool and saved search representations. New indexes, context caches, health counts and saved filters must respect source and user visibility. |

For each change set, add schema before switching readers. Use bounded, checkpointed and restartable backfills keyed by immutable IDs. Keep incomplete rows out of active reads. Write consistently to any retained legacy representation needed by old clients. Compare old and new reads, then enable the feature behind a reversible switch. Rebuild derived FTS and vector indexes in isolation and validate coverage before switching. Do not drop legacy data, hard-delete unmatched rows or repurpose existing IDs.

### Existing library policy and context transition

Preserve the existing typed and mixed library values and their observed discovery behavior until the new registry and migration adapters are verified. Store a new discovery-mode/hint policy additively or use an explicit, tested compatibility mapping: legacy Unreal and other typed libraries retain their prior handler policy; existing mixed pilot behavior remains available. New connections can default to Automatic only after M5.4 passes. Changing an existing library to automatic mode is an explicit administrator action with a dry-run inventory/diff, overlap/coverage validation and confirmation. Do not rewrite source identity, shift package boundaries, infer deletion, change access, enable local inference, trigger a root scan or make outbound requests during a database upgrade. Keep legacy library identifiers, user organization and metadata intact. New or previously unknown independently usable items receive stable IDs under existing identity rules on a subsequent authorized scan.

Rebuild derived classification, FTS, observation and vector generations using checkpointed jobs only after explicit opt-in and within authorized source selection. Never promote historical metadata or machine evidence into confirmed shared labels without provenance/review. A newly installed model, changed prompt or rights policy invalidates affected context/derivative caches, not user corrections or source identity. Disable opt-in retrieval-only evidence or roll back to the prior authorized index without exposing stale summaries or requiring a source rewrite.

## Verification and recovery

- Test all starting conditions and both startup and migration entry points. Run each upgrade twice. Interrupt a backfill and a schema step separately. Resume only after verifying the actual schema and checkpoint. Prove that retry creates no duplicate items or grants.
- Require integrity output `ok`, zero foreign key violations, matching protected ID sets and associations, readable pre-existing downloads, identical legacy permissions and expected search visibility. Test a legacy user edit, moved root and unavailable share. Migration itself must require no library traversal or external provider.
- Compare preflight and postflight sizes, durations and disk headroom. Keep the rehearsal report private where it contains deployment data. Commit only sanitized fixture evidence and acceptance IDs.
- For a failed feature rollout, disable new work and use compatible legacy readers only after verifying their safety. For a failed migration, stop writes, retain the failed database and logs separately and restore the verified backup to an isolated target. Validate integrity, protected records, schema and application version before routing traffic. Never invoke the initial downgrade. If writes occurred after the snapshot, preserve and reconcile them before any cutover.
- Keep production unchanged until recovery has been rehearsed, a deployment window and operator exist, and the deployment is specifically authorized. Record actual production verification separately. A successful rehearsal is not a live migration.
