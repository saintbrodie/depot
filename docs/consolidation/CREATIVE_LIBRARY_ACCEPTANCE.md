# Creative libraries · Acceptance and build checklist

Use with the [implementation plan](CREATIVE_LIBRARY_IMPLEMENTATION_PLAN.md). All cases below are **planned checks**. File references identify existing places to extend unless explicitly labeled new. Record actual results by revision in [release evidence](../RELEASE_EVIDENCE.md). Retain the [existing product matrix and release gates](IMPLEMENTATION_ROADMAP_AND_RELEASE_GATES.md).

## First session for Sol 6.2

**Build C1 first.** An administrator with an existing Unreal connection can add its parent using All Assets. The review shows Unreal as already managed. Saving and scanning does no inventory work beneath that child and leaves its catalog unchanged. A client posting directly to the API cannot bypass this decision.

1. Inspect the working tree including untracked files, preserve ongoing work and run the baseline below. Confirm `POST /api/libraries`, `GET /api/libraries/browse`, `/dry-run`, `/discovery-policy/preview`, `/discovery-policy/apply`, `/relocate/preview` and `/relocate/apply` behavior in `backend/app/api/libraries.py`.
2. Add new `backend/tests/test_library_scope.py`. Write I1–I3 first. Reuse the existing `app_client` and Unreal sample in `backend/tests/conftest.py`. Add synthetic peers under a dedicated temporary source root. Keep data and test DB outside that root. Capture before/after curation and traversal calls.
3. Implement containment and plan generation. Wire create, enable, policy widening and relocate paths. Explicitly test the legacy direct-create route. Expose reviewed exclusions in `frontend/src/pages/StorageLibrariesPage.tsx`. Keep the existing advanced text fields usable.
4. Exercise the UI with a disposable catalog. Record screenshots or observed outcomes for conflicting parent, disjoint root, stale review and saved scan. Check desktop and phone widths. Run focused suites, full suite and production build. Update the admin guide and API documentation.
5. Record the changed files, revision, commands, results, unresolved failures and next slice. C8a follows C1. Keep v2 includes, multi-root storage, new provider requests and other migrations out of the first change.

### Baseline and verification commands

Run in PowerShell at the checkout root with the project virtual environment and frontend dependencies installed. Verify the isolated test settings in `conftest.py` first. Do not run the production launcher or an upgrade against a personal catalog.

```powershell
git status --short --branch
git diff --stat
git ls-files --others --exclude-standard
Push-Location backend
try {
    & .\.venv\Scripts\python.exe -m alembic heads
    & .\.venv\Scripts\python.exe -m pytest -q tests/test_automatic_catalog.py tests/test_setup_wizard_and_browse.py tests/test_catalog_access.py tests/test_scan_coverage.py
} finally {
    Pop-Location
}
npm.cmd --prefix frontend run build
```

After adding the C1 tests, run the following as separate checks. Investigate every nonzero exit. Report pre-existing failures separately from new ones. The frontend package currently has a build script and no test script. A production build does not exercise the interactions. Use browser checks and add a repeatable interaction harness consistent with the repo before relying on unattended UI coverage.

```powershell
Push-Location backend
try {
    & .\.venv\Scripts\python.exe -m pytest -q tests/test_library_scope.py tests/test_smart_catalog_and_folders.py tests/test_m10_performance_and_exclusions.py
    & .\.venv\Scripts\python.exe -m pytest -q
} finally {
    Pop-Location
}
npm.cmd --prefix frontend run build
git diff --check
```

## Generated reference collection

Create tiny synthetic fixtures in temporary storage. Use original test art, generated tones and mock metadata. Keep real share names, marketplace IDs, proprietary files, secrets and private screenshots out of the repository. Only the folders relevant to a test need to exist.

```text
temporary/
  state/                                    disposable database and derivatives
  sources/
    Creative/
      Unreal/                               dedicated Unreal regression fixture
      Unreal Extras/readme.txt              similar prefix
      Logos/Unreal/mark.svg                 same name at a different depth
      Graphics/Kit A/
        SVG/Beacon.svg
        EPS/Beacon.eps
        PSD/Beacon.psd
        PNG/256x256/Beacon.png
        PNG/512x512/Beacon.png
        Icons.iconjar/icons/Beacon.svg      byte copy of the first SVG
      Graphics/Kit B/SVG/Beacon.svg         unrelated work, same stem
      Graphics/Archive/old.svg
      Motion/Glitch/
        Glitch.prproj
        Glitch 4K.prproj
        (Files)/noise.mp4
        Preview.gif
        Guide.pdf
      Textures/Oak/                         base color, normal, roughness
      SFX/Disc 01/                          two tracks and a list with one ambiguous row
      Fonts/                                one family, two styles and sample-site code
      Workflows/                            graph JSON, API JSON, generic JSON
      Private/                              denied item and a denied cover input
      loose.png
    OtherDrive/SFX/                         unrelated location and duplicate relative names
```

Wrap the dedicated Unreal fixture **inside** the synthetic parent. Use a separate temp sibling for the catalog. For unit tests inject UNC/mapped aliases. Repeat on real platforms before claiming portability. Never simulate a disconnect, power loss or disk exhaustion on a live source.

### Why these cases matter

The motivating inventory contained roughly 548,000 files. About 497,000 were in one managed engine subtree. A nine-folder creative pilot represented 4,586 raw files and approximately 10.2 GiB. Raw counts include ancillary files. They are different from discovered rows, visible products and unique assets. Do not encode these counts as global defaults.

Eight sampled discovery runs exposed a 60-icon kit with 363 entries and zero groups, 68 unknown GIFs across two motion folders, two compressed Premiere projects classified as gzip, and 26 Illustrator files classified as PDF. Of 50 JSON files, 39 were recognized workflows. Ten exceeded the 64 KiB probe. Those observations do not establish that every remaining JSON document is a workflow. A recognized motion group was roughly 138 MiB. Another project directory was about 635 MiB and one texture directory about 1.4 GiB. These are useful test sizes, never a guarantee of package completeness.

## Acceptance matrix

### I · Import and ownership

| ID | Reproduce | Pass condition |
|---|---|---|
| I1 | Import the Unreal fixture, save a favorite, tag, note, cover and collection membership. Register its parent in Automatic. Run preview, scan, rescan and targeted reindex. | The plan shows a managed child and proposes exactly `Unreal` for a clean config. During parent operations no child directory enumeration or payload open occurs under that root. Reading root identity for ownership checks is allowed. Keep all child UUIDs, version IDs, curation, grants, links and schedule. No duplicate engine package. Both similar-name examples are eligible. Dedicated fixture still yields 9 packages, 11 versions and 6 links. |
| I2 | Try exact duplicate, aliased root, nested child, excluded child, sibling, alternate separators, case differences, missing mount, invalid UNC hint and 65 nonredundant exclusions. | Reject duplicates, invalid roots and ambiguous ownership. Permit disjoint scopes. Preserve reservations while offline. Exceeding the supported limit produces an actionable error and zero partial writes. A library cannot overlap application storage. |
| I3 | Submit from two sessions, change an existing path after review, replay stale confirmation, bypass via direct POST, enable, relocation or policy widening. Try an unauthorized caller. | Return a conflict and fresh review for stale decisions. Exactly one connection and initial job for equivalent successful submissions. No mutation on rejected requests, no privileged paths to unauthorized callers. |
| I4 | All-mode with one skipped child, then selected-mode for Graphics and Motion with Graphics/Archive excluded. Add a new root sibling, loose file and child beneath Graphics. | All-mode includes the new sibling and loose file. Selected-mode includes the new child only. Skip archive in both configured cases. No invented ancestor product, cover or delivery. Empty selected-mode is rejected. |
| I5 | Browse 501 immediate children and a denied subtree. Select on several pages, collapse nodes, paste another path, race delayed responses and return. | Each authorized child reachable exactly once for a stable snapshot. Selection persists by normalized path. Keyboard and touch controls agree. Unknown and inaccessible have distinct states. No recursive source walk on initial browse. |
| I6 | Narrow scope around an indexed group, then restore. Query before rescan with old URLs, saved queries, token, MCP, cover and staged job. Repeat with non-ASCII names. | Policy takes effect immediately, including SQL counts and all delivery routes. Scanner and SQL match a shared case corpus. Hidden rows keep identities. Restoring visibility after revalidation preserves decisions. |
| I7 | Cancel a review, interrupt a full preview, change a member, choose a partial package, or run an incompatible reader on the new catalog. | Incomplete or stale coverage never authorizes reconciliation. No partial package promoted to complete. Old build refuses schema with unsupported scope behavior. |
| I8 | Create a set with two roots and reuse an existing third. Repeat a request, remove a member and relocate another. | One physical record per root. No scan of reused roots. Distinct IDs for equal relative paths on different roots. Set remains navigable. Removal leaves physical catalog and curation intact. |
| I9 | Restrict one set member. Fail creation of one new location before commit. Later disconnect one saved member and retry just that scan. | No hidden names or counts, no partially created metadata on validation failure. Other members remain searchable. Retry only the affected job. |

Extend `test_automatic_catalog.py`, `test_setup_wizard_and_browse.py`, `test_catalog_access.py`, `test_catalog_migration.py` and `test_m10_performance_and_exclusions.py`. For I1 instrument actual traversal and file opens in the scanner process where applicable. Counting rows alone can miss an unnecessary network walk.

### S · Scan correctness and throughput

| ID | Test and expected outcome |
|---|---|
| S1 | Kill the disposable worker between discovery and commit, and after a committed batch. Resume without duplicates. Repeat with changed root, scope, mount sentinel and handler revision. Incompatible checkpoints are discarded or replanned. |
| S2 | Deny a branch, cancel, simulate an empty mount and interrupt subtree scanning. Preserve previous unseen records. Only a complete authorized subtree can reconcile absence inside itself. Reindexing a member must not erase peer relationships. |
| S3 | Replace nested bytes with same size and restored mtime. Recheck an old plan. No delivery of stale or mixed revisions. Never infer unchanged content from parent mtime. Verify no model calls, repeated full-file hashing or regenerated previews on trusted unchanged inputs. |
| S4 | Use a 14,000-file folder and a deep, high-fanout engine tree excluded at the root. Measure pending tasks, progress, cancellation and peak memory. No per-file tasks created for excluded trees. Interactive browsing remains within release budgets. |

Extend `test_scan_coverage.py`, `test_scan_process.py`, `test_core_pilot_recovery.py`, `test_audit_performance.py` and `test_audit_catalog_consistency.py`.

### F · Format support

| ID | Test and expected outcome |
|---|---|
| F1 | Pair real synthetic Illustrator marker bytes with plain PDF, ambiguous AI extension and renamed files. Preserve both container and logical evidence. Keep plain PDF discoverable. |
| F2 | Compare compressed and plain Premiere project samples, ordinary gzip, broken structure and oversized inflation. Correct projects expose Premiere. Reject unsafe inspection with bounded memory and time. |
| F3 | Static, animated, malformed and excessive-frame GIFs produce the right type and bounded render or a reason. A named demo may serve as a kit preview without losing its file identity. |
| F4 | Valid small and larger workflow graphs, API form, generic JSON, invalid JSON and an oversized input. Recognize proven workflows only. Never execute nodes or load models. |
| F5 | Disable optional tools. Test one valid and one unsupported input per adapter, deterministic priority, handler revision bump, missing-tool state, stale derivative and capability page parity. No decoder claim based on extension alone. |

Extend `test_handler_contracts.py`, `test_discovery.py`, `test_smart_catalog_and_folders.py`, `test_m6_derivatives.py` and `test_photography_handler.py`.

### G and P · Groups and product experience

| ID | Test and expected outcome |
|---|---|
| G1 | Kit A yields one Beacon identity with five selectable variants and six retained occurrences when the extra SVG copy is confirmed. Kit B remains separate. Distinct dimensions retain distinct selectors. A denied copy cannot be inferred. |
| G2 | Add a new resolution, remove a variant, change an unrelated directory, split, ignore, rescan and undo. Preserve group ID for the same boundary, all physical IDs and explicit decisions. Ambiguous evidence requires review. |
| G3 | Group the two motion leads, their shared media, guide and demo. Show both project options. Keep an unrelated clip separate. Test a missing dependency and incomplete scan. Never claim a complete native package from folder proximity. |
| G4 | Exercise a font family, material maps, sample-site clutter, numbered photos, genuine contiguous render frames, multipart archives and nested products. Existing photo, sequence and dedicated Unreal behavior stays intact. Reject membership cycles. |
| P1 | Search for the kit, Beacon, a precise 512 px raster and an exact filename. Broad and specific results match intended scope in Combined, Packs and Files. All authorized occurrences reachable, no pagination duplicates. Verify REST, UI and agent agreement. |
| P2 | Open the product offline with no metadata service. Select a version, inspect fields, set a cover, change a tag, save a collection and rescan. Old readable URLs still resolve. No hidden media, path or license inference. |
| P3 | Exercise audio audition, motion playback, font samples, material and model previews with tools present and absent. Verify keyboard controls, one playing stream, reduced motion and responsive layout. No unexpected public requests. |
| P4 | Review a disc listing with a duplicate track number. Apply only unambiguous chosen titles. Search by new and original names, then undo. Source names and bytes remain unchanged. |

Extend `test_product_identity.py`, `test_product_search.py`, `test_product_detail.py`, `test_asset_covers.py`, `test_photo_catalog.py` and `test_m8_interface_and_agents.py`.

### D · Authorized delivery

| ID | Test and expected outcome |
|---|---|
| D1 | Request media as owner, preview-only, download-only, denied, revoked, guest and scoped token. Include direct, legacy, derivative, range and conditional requests. Preview alone never returns original bytes. Missing proxy has a documented unavailable state. |
| D2 | Fetch original, selected variants, ZIP members and multipart sets. Verify exact manifest, attribution, validators and hashes. Missing parts, extra files, invalid selectors, path escape, name collisions and unauthorized siblings block unsafe requests. |
| D3 | Simulate 138 MiB, 635 MiB and 1.4 GiB sets with low thresholds in routine tests. Rehearse actual sizes in controlled storage. Include a member over 4 GiB for ZIP64 in a separate capacity test. Small bounded downloads stay usable. Large jobs progress asynchronously or give a precise refusal. |
| D4 | Cancel, exhaust reserved disk, restart, expire a job, change an input and revoke permission before publication or resume. No partial artifact is exposed. Immutable range resume returns correct bytes without staging again. Scratch, locks and reservations are reclaimed. |
| D5 | Enable client mapping only for a permitted test user. No raw server paths for browser guests, unrelated users, tokens or unmapped platforms. No server-side shell launch. |

Extend `test_phase1_safety.py`, `test_delivery_contract.py`, `test_audit_delivery_guards.py`, `test_folder_delivery.py`, `test_zip_exports.py` and `test_api_and_security.py`.

### M · Matching, review and web access

| ID | Test and expected outcome |
|---|---|
| M1 | Trusted manifest ID, ordinary shortcut, arbitrary filename token, same title from different publishers and conflicting editions. Only a unique high-trust local ID may auto-associate. Conflicts abstain. Count false automatic matches separately from missed suggestions. Require zero false automatic links on the labeled fixture set. |
| M2 | Confirm, reject, unlink, replace, lock fields, undo and rescan. A rejected candidate stays suppressed until evidence changes. Search reflects accepted current text. Existing manual URLs, provenance, description override clearing and actor audit survive. |
| M3 | User-reviewed public title, title with path fragments, restricted pack and no external service. Verify browser disclosure and redaction. No automatic requests on import, detail view, gallery, MCP or review. Block restricted sends. An explicit link may exist without retrieval permission. |
| M4 | Intercept every provider request. Test disabled switches, unapproved origins, private destinations, redirect changes, malformed data, timeouts, oversized responses, quota and revoked consent during retry. Denied operations produce zero outbound attempts. |
| M5 | Simulate expiration, provider opt-out, stale responses, account loss, license claims, deleted listing, changed edition and revoked artwork. Remove disallowed derived fields and caches. Preserve local curation, files, rights and fallback. Failed lookup never silently initiates title search. |
| M6 | For each eligible provider operation record admission evidence from the [provider checklist](PRODUCT_SOURCES_AND_MARKETPLACE_GATES.md). Verify a controlled public identifier, exact payload, attribution, expiry and kill switch. Record “disabled” for every unavailable operation. No user library data needed. |

Extend `test_web_sources.py`, `test_enrichment.py` and `test_api_and_security.py`. Add `test_product_matching.py` and `test_provider_policy.py`. Fail unexpected outbound traffic during offline tests. The browser search action and server-side search API are distinct test subjects.

### R · Rollout and release

| ID | Test and expected outcome |
|---|---|
| R1 | Upgrade a fresh, legacy and recent disposable catalog with grants, manual sources, variants and permanent routes. Rehearse restore and rollback to a matched catalog/code pair. Verify fresh-connection integrity, foreign keys, both search indexes, stable identities and unchanged source hashes/mtimes. |
| R2 | Repeat Windows, Linux, Docker read-only mount and macOS checks with long and Unicode paths, case collisions, unavailable tools and relocation. Record which cases used simulated aliases and which used real mounts. |
| R3 | With AI disabled, verify local search and MCP wire behavior. Then use a local stub for opt-in inference, stale suggestions, revocation, backpressure and recovery. Compare fixed broad and precise queries before enabling optional ranking. Never send disallowed data. |
| R4 | Run the performance protocol below and the existing product acceptance matrix. Verify failed jobs are diagnosable, manual correction survives, and a person can import, find, preview, choose, retrieve and undo without database access. |

Extend `test_catalog_migration.py`, `test_m7_local_ai.py`, `test_mcp_wire.py`, `test_m9_release_evidence.py` and `test_m11_cross_platform.py`.

## Performance and deployment checks

Use [pilot instructions](../PERSONAL_NAS_PILOT.md), [benchmark evidence](../POST_CONSOLIDATION_PERFORMANCE.md) and `backend/scripts/benchmark_pilot_scan.py`. Extend the benchmark to exercise active include rules, overlap guards and three access levels. Test with AI and remote providers off. Compare against the same host and workload before changes. Use three cold starts and at least 100 warm queries and folder requests per workload.

| Existing budget | Personal | Team |
|---|---|---|
| Workload during scan | 5,000 mixed items, 3 sessions | 50,000 mixed items, 5 sessions |
| Warm keyword p95 with facets | < 1 s | < 1.5 s |
| Warm folder p95 | < 2 s | < 2.5 s |
| Cold first 24 usable cards | ≤ 60 s | ≤ 60 s on comparable first directory |
| Scan memory above idle | < 512 MiB | < 1 GiB |

Measure decoder peaks separately. Record hardware, storage type, network latency, revision, scope size, source opens, bytes read, SQL count, worker memory, first useful batch, total duration, cache growth, retries and cancellation latency. Warm metadata search and folder navigation must open zero source files. Compare active rule sets of 1, 64 and 1,000 entries. For the excluded engine subtree require zero descendant enumerations and zero payload reads in the parent job. Synthetic timing is not a target-host pass.

For team rollout retain the existing task gate of four out of five users across two disciplines, including a narrow screen and second OS. Keep optional AI, MCP client validation and each external operation independently gated. A blocked optional feature must have a usable offline fallback.

## Evidence entry template

Copy into the release ledger after each slice. Mark each case passed, failed, blocked or unrun. Include a reference to an actual artifact or concise observed outcome.

```text
Slice and case IDs
Revision and relevant local changes
OS, storage, schema before/after and feature flags
Fixture, principal, commands and exit status
Expected versus observed outcome
Source integrity, outbound calls and authorization checks
Browser workflow and performance samples
Migration, rollback and cleanup result
Failures, disabled capabilities and next runnable task
```
