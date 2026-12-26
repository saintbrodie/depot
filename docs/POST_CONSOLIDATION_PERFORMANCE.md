# Post-consolidation performance verification

Antigravity profiled `0a2e6757`. The resumed pass froze the later verified correction `0b1d752` before making changes. Both replays used local Windows storage, disposable SQLite WAL databases and synthetic files. This isolates the remaining work in the newer correction tree. The original profile, scripts and raw JSON are in Antigravity’s investigation folder. The local replay copies set `include_unreviewed=False` for direct route calls, which matches the HTTP default. The deletion probe retains the original scan-based SQL as a control and additionally measures the production row-ID lookup and delete.

## Initial optimization replay

The first optimized candidate retained catalog-wide facets. These samples preceded result-scoped facets and the last unchanged ZIP and preview refinements. The Astra protocol used three readers and 102 successful responses per endpoint during repeated unchanged scans.

| Astra workload | Frozen `0b1d752` | First optimized candidate | Ceiling |
|---|---:|---:|---:|
| Concurrent keyword median / p95 | 1,507 / 4,845 ms | 1,184 / 2,275 ms | p95 <1,000 ms |
| Concurrent folders median / p95 | 540 / 4,585 ms | 404 / 1,269 ms | p95 <2,000 ms |
| Cold scan | 14.81 s | 11.22 s | |
| Opens / directory enumerations per unchanged scan | 4,999 / 89 | 4,999 / 89 | |

### Antigravity workload

| 5,000-item instrumented run | Frozen `0b1d752` | First optimized candidate |
|---|---:|---:|
| Cold scan wall time / SQL statements | 18.24 s / 87,334 | 14.85 s / 87,338 |
| Unchanged scan wall time / SQL statements | 6.58 s / 30,496 | 2.22 s / 135 |
| Unchanged scan commits / flushes | 28 / 5,070 | 1 / 44 |
| Unchanged scan UPDATE statements | 5,012 | 1 |
| Unchanged scan opens / directory enumerations | 5,029 / 111 | 5,029 / 111 |
| Unchanged scan transactions holding write lock | 28 | 1 |
| Unchanged scan total writer-lock time | 4,112.44 ms | 0.48 ms |
| Idle keyword with facets p95 / mean SQL statements, with 50 restricted and a pack graph | 1,084 ms / 151 | 328 ms / 48 |

The remaining Windows source opens are fresh inspections. Python's Windows stat fields and weak NAS metadata do not provide the change evidence needed for observation reuse. On recognized Linux local filesystems Depot can reuse settled observations by mount, device, inode, size and nanosecond timestamps. Weak mounts and force scans reread inputs. Delivery still validates its own sources. The trusted and weak paths are exercised by a synthetic regression and require measurement on the installed Linux/NAS combination.

| Three concurrent readers | Bearer auth p95 before → after | Keyword with facets p95 before → after | Folders p95 before → after |
|---|---:|---:|---:|
| Idle, bearer token | 14.6 → 0.9 ms | 4,371.9 → 936.3 ms | 1,890.2 → 352.4 ms |
| In-process scan, bearer token | 5,998.9 → 5.2 ms | 9,028.9 → 2,672.1 ms | 4,925.3 → 1,504.5 ms |
| In-process scan, cookie | 10.3 → 4.0 ms | 5,491.5 → 2,840.2 ms | 2,724.5 → 1,749.4 ms |
| Separate scan process, bearer token | 3,908.8 → 6.2 ms | 7,362.5 → 1,046.5 ms | 4,101.9 → 544.5 ms |
| Separate scan process, cookie | 10.4 → 6.8 ms | 3,829.2 → 1,011.8 ms | 2,039.1 → 484.9 ms |

The second-writer probe still waits behind a held SQLite write lock. Authentication now performs a fresh read and coalesces activity updates away from that request path. The scanner still runs in-process. The separate-process probe indicates remaining CPU contention and does not include Depot's job lifecycle or cancellation. Its keyword p95 also misses the approved ceiling.

| Seeded items, with 50 restricted and a pack edge | Legacy DELETE / mapped DELETE median | Browse with facets, before → after median | Keyword with facets, before → after median | Folders, before → after median |
|---|---:|---:|---:|---:|
| 1,000 | 0.27 / 0.07 ms | 95.58 → 59.57 ms | 70.84 → 58.11 ms | 24.49 → 24.15 ms |
| 5,000 | 1.31 / 0.08 ms | 255.78 → 163.23 ms | 230.85 → 209.41 ms | 52.19 → 53.47 ms |
| 10,000 | 2.50 / 0.08 ms | 445.80 → 347.24 ms | 391.16 → 324.99 ms | 86.85 → 87.17 ms |

The scaling runs are isolated endpoint medians. The three-reader scan comparisons use the independent 5,000-item filesystem workload. The original control attempted a missing ID, while the production measurement removed an existing row and rolled the transaction back after the sample. All timing comparisons are machine-local and subject to scheduling variance.
