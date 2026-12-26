# Post-consolidation performance verification

Antigravity profiled `0a2e6757` and recorded 55,464 SQL statements and 5,029 source opens per unchanged 5,000-item scan. The resumed pass froze the later verified correction `0b1d752` before making changes, and replayed both workloads on the implementation checkpoint `e62dee2`. Both replays used local Windows storage, disposable SQLite WAL databases and synthetic files. The original profile, scripts and raw JSON are in Antigravity’s investigation folder. The local replay copies set `include_unreviewed=False` for direct route calls, which matches the HTTP default. The deletion probe retains the original scan-based SQL as a control and additionally measures the production row-ID lookup and delete.

## Committed optimization replay

Both runs use the default catalog-wide Combined facets. The Astra protocol used three readers and 102 successful responses per endpoint during repeated unchanged scans. The frozen baseline completed 12 unchanged passes and the committed replay completed 11.

| Astra workload | Frozen `0b1d752` | Correction `e62dee2` | Ceiling |
|---|---:|---:|---:|
| Concurrent keyword median / p95 | 1,507 / 4,845 ms | 1,220 / 2,338 ms | p95 <1,000 ms |
| Concurrent folders median / p95 | 540 / 4,585 ms | 392 / 823 ms | p95 <2,000 ms |
| Cold scan | 14.81 s | 11.35 s | |
| Opens / directory enumerations per unchanged scan | 4,999 / 89 | 4,999 / 89 | |

### Antigravity workload

| 5,000-item instrumented run | Frozen `0b1d752` | Correction `e62dee2` |
|---|---:|---:|
| Cold scan wall time / SQL statements | 18.24 s / 87,334 | 15.01 s / 87,337 |
| Unchanged scan wall time / SQL statements | 6.58 s / 30,496 | 2.19 s / 125 |
| Unchanged scan commits / flushes | 28 / 5,070 | 1 / 14 |
| Unchanged scan UPDATE statements | 5,012 | 1 |
| Unchanged scan opens / directory enumerations | 5,029 / 111 | 5,029 / 111 |
| Unchanged scan transactions holding write lock | 28 | 1 |
| Unchanged scan total writer-lock time | 4,112.44 ms | 0.46 ms |
| Idle keyword with facets p95 / mean SQL statements, with 50 restricted and a pack graph | 1,084 ms / 151 | 351 ms / 48 |

The remaining Windows source opens are fresh inspections. Python's Windows stat fields and weak NAS metadata do not provide the change evidence needed for observation reuse. On recognized Linux local filesystems Depot can reuse settled observations by mount, device, inode, size and nanosecond timestamps. Weak mounts and force scans reread inputs. Delivery still validates its own sources. The trusted and weak paths are exercised by a synthetic regression and require measurement on the installed Linux/NAS combination.

| Three concurrent readers | Bearer auth p95 before → after | Keyword with facets p95 before → after | Folders p95 before → after |
|---|---:|---:|---:|
| Idle, bearer token | 14.6 → 0.8 ms | 4,371.9 → 904.2 ms | 1,890.2 → 396.8 ms |
| In-process scan, bearer token | 5,998.9 → 2.3 ms | 9,028.9 → 2,589.4 ms | 4,925.3 → 1,024.0 ms |
| In-process scan, cookie | 10.3 → 8.9 ms | 5,491.5 → 2,476.2 ms | 2,724.5 → 1,462.9 ms |
| Separate scan process, bearer token | 3,908.8 → 1.1 ms | 7,362.5 → 999.5 ms | 4,101.9 → 473.6 ms |
| Separate scan process, cookie | 10.4 → 1.9 ms | 3,829.2 → 1,042.8 ms | 2,039.1 → 450.2 ms |

The second-writer probe still waits behind a held SQLite write lock. Authentication now performs a fresh read and coalesces activity updates away from that request path. Writer-lock time measures the interval from the first modifying SQL call to the transaction commit hook. The separate-process probe isolates remaining shared-process contention from SQLite write delays. Its bearer-token p95 had 0.5 ms of headroom and its cookie p95 exceeded the ceiling. The experiment omits Depot’s job lifecycle and cancellation protocol.

An additional Astra trial ran the same HTTP readers against the committed application while a disposable child process used the same SQLite catalog for repeated scans. Across 16 scan passes and 102 successful responses per endpoint, keyword p95 was **775.6 ms** and folder p95 was **334.2 ms**. This demonstrates the potential benefit of process isolation. The running Depot worker retains its existing job lifecycle, and the child process trial does not establish production readiness or behavior on the target NAS.

| Seeded items, with 50 restricted and a pack edge | Legacy DELETE / mapped DELETE median | Browse with facets, before → after median | Keyword with facets, before → after median | Folders, before → after median |
|---|---:|---:|---:|---:|
| 1,000 | 0.27 / 0.07 ms | 95.58 → 55.09 ms | 70.84 → 56.50 ms | 24.49 → 23.70 ms |
| 5,000 | 1.30 / 0.08 ms | 255.78 → 167.93 ms | 230.85 → 201.74 ms | 52.19 → 49.46 ms |
| 10,000 | 2.49 / 0.08 ms | 445.80 → 344.25 ms | 391.16 → 330.75 ms | 86.85 → 78.99 ms |

The scaling runs are isolated endpoint medians. The three-reader scan comparisons use the independent 5,000-item filesystem workload. The original control attempted a missing ID, while the production measurement removed an existing row and rolled the transaction back after the sample. All timing comparisons are machine-local and subject to scheduling variance.

## Concurrent scaling sample

The supplemental replay used the same mixed file generator at all three sizes. Three bearer-token readers each made three requests per endpoint in each condition. With nine timings per endpoint, the reported p95 is the maximum of the sample. Longer 5,000-item runs above supply the primary budget evidence.

| Catalog size | Keyword p95 idle, before → correction | Keyword p95 scanning, before → correction | Folders p95 idle, before → correction | Folders p95 scanning, before → correction |
|---|---:|---:|---:|---:|
| 1,000 | 4,411 → 615 ms | 5,769 → 736 ms | 921 → 229 ms | 3,309 → 444 ms |
| 5,000 | 3,998 → 923 ms | 6,982 → 2,462 ms | 2,088 → 468 ms | 9,978 → 509 ms |
| 10,000 | 3,756 → 1,180 ms | 17,851 → 4,417 ms | 2,186 → 453 ms | 10,019 → 2,750 ms |

The following measurements use the first unchanged scan with concurrent readers. Write windows may include time waiting behind another writer in this probe. Source opens are audit-hook events. Each size recorded 106 subdirectory enumeration events per scan in both revisions.

| Catalog size | Scan wall time, before → correction | Scanner SQL statements, before → correction | Source opens, before → correction | Total writer window, before → correction |
|---|---:|---:|---:|---:|
| 1,000 | 2.62 → 1.25 s | 6,480 → 109 | 1,029 → 1,029 | 2,209.28 → 0.89 ms |
| 5,000 | 14.84 → 5.30 s | 30,496 → 125 | 5,029 → 5,029 | 6,964.29 → 0.59 ms |
| 10,000 | 27.11 → 8.35 s | 60,516 → 145 | 10,029 → 10,029 | 17,350.61 → 0.49 ms |
