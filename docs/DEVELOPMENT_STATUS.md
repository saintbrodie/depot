# Depot development status

**Resume with M0.3 and the M1 migration foundation.** The development branch is `feature/universal-catalog` from `a3827a1`. The clean baseline build and backend tests passed. Visual acceptance is being checked separately. Read [the implementation plan](IMPLEMENTATION_PLAN.md), [contracts](ARCHITECTURE_CONTRACTS.md), [migration strategy](MIGRATION_STRATEGY.md), [coverage matrix](CAPABILITY_MATRIX.md) and [acceptance tests](MILESTONES.md) for the full scope.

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
| M0 | In verification | Git, isolated build and tests passed. Visual acceptance pending. Development branch created. |
| M1 | Pending | Migration matrix and rights contracts |
| M2 | Pending | Unreal parity, read-only checks and partial scans |
| M3 | Pending | Finished photos, RAW, XMP, reviews and file controls |
| M4 | Pending | Exact folder and archive membership, rights, export and cache behavior |
| M5 | Pending | Representative L1 inventory across all target families |
| M6 | Pending | Operation-specific L2 visual and metadata checks |
| M7 | Pending | Independent host controls, ranking, review and outbound privacy |
| M8 | Pending | Universal UI, scopes, seven tools and LAN client evidence |
| M9 | Pending | Recovery, performance, private real-library verification and final limitations |
| S1 | Deferred | Optional native integration per named format after ordinary delivery and broad coverage |

## Capability and evidence ledger

Use one entry per operation and format. Follow the [state definitions](CAPABILITY_MATRIX.md). A code path can be implemented while real assets remain unverified. Replace or split the starting rows as tests run. Do not mark an entire family verified from one successful extension.

| Handler or service | Level and operation | State | Evidence boundary | Remaining work |
| --- | --- | --- | --- | --- |
| Legacy Unreal | L1 package discovery | Implemented | Static review only at `a3827a1` | M0 and M2 parity |
| Legacy companion image | L2 WebP thumbnail | Implemented | Static review only at `a3827a1` | Verify existing behavior and derivative safeguards |
| Existing directories | Whole-directory ZIP | Implemented | Static review only at `a3827a1` | Verify limits and uninterrupted delivery |
| Photography | L1 original pairing and L2 image details | Planned | No execution evidence | M3, split by format and operation |
| ZIP | Selective archive extraction | Planned | Manifest listing only observed | M4.2–M4.4 |
| Proprietary projects | L3 native extraction | Deferred | Outside initial release | S1 per supported adapter |

## Update after every execution slice

Record a dated entry with the following fields. Keep the latest resume instruction at the top of this file.

- Commit or working revision, milestone and acceptance IDs, responsible area and changed files.
- Exact reproducible commands, sanitized environment class and tool or model versions. Include pass, failure and skip counts and any missing dependencies.
- Visual checks and artifact references using synthetic data. Distinguish simulated, local, LAN, real-client and real-library results. Keep sensitive evidence outside Git.
- Migration or backup evidence, safety checks, capability state changes, regressions and decisions. List unverified, blocked, deferred and unsupported items with reasons.
- Next safe action and prerequisites. Update [the plan](IMPLEMENTATION_PLAN.md) and linked contracts when decisions change. A documentation update does not certify the application.

## Execution log

### Baseline at `a3827a1`

- **M0.1.** Compared local branches, worktrees, stashes, status and both diffs. Only the six handover documents were untracked. No changes were stashed or reset. The local tracking ref matched the baseline. Remote freshness was not checked.
- **M0.2.** Ran from an archive of the baseline with no project environment files. Used an isolated Node 20.20.2 binary, npm 10, `npm ci` and `npm run build` (exit 0). Installed `requirements.txt` in a disposable Python 3.12.13 environment via `uv pip install -r requirements.txt`. Ran `pytest tests -v -ra` with a disposable base directory, guarded HTTP transports and synthetic source fixtures. Result was 13 passed and zero skipped, including the built SPA route. One dependency deprecation warning remains. The first sandboxed run could not list its temp directory. The isolated rerun passed with approval.
- **M0.3.** Started the built baseline on loopback with a separate synthetic Unreal library and app state. Visual evidence is pending.
- **M0.4.** Confirmed the original working state before creating `feature/universal-catalog` with `git switch -c`. The handover files stayed in place.
- **M1 preparation.** Captured 70 SQLite schema objects, excluding generated FTS shadow tables and the Alembic ledger, from a disposable instance running the baseline models. The production database and original libraries were outside this rehearsal.
