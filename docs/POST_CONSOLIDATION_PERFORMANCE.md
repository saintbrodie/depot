# Post-consolidation performance verification

## Integrated scanner checkpoint

The `db9d810` application runs scan and reindex jobs in a single supervised child. The API keeps the existing persisted job lifecycle, progress and cancellation. A cross-process writer lease covers SQLite writes and synchronous automatic checkpoints, while readers continue using WAL snapshots. The lease protects older SQLite runtimes from the documented concurrent WAL write and checkpoint race. [SQLite WAL documentation](https://www.sqlite.org/wal.html#the_wal_reset_bug)

The [pilot benchmark](../backend/scripts/benchmark_pilot_scan.py) measures both established fixture mixes through the production queue. Three readers with separate owner bearer tokens call the HTTP routes through the ASGI test client, with the normal keyword facets, 34 queries and 34 folder requests per reader in each condition. The Antigravity mix adds 50 restricted occurrences, sidecar and model formats, 50 PNG inputs and ten ZIP archives. Each size uses a fresh catalog. The first-batch timer ends when the API returns 24 authorized gallery cards after queueing the initial scan. Source file opens and directory enumerations are audit-hook events. SQL counts cover executed ORM or driver statements, with each SQLAlchemy executemany call counted once. Writer times measure acquired lease through release, including commit. Lease wait is recorded separately. The reported memory increase is a conservative bound using the API and scanner peaks, excluding decoder subprocesses. Use the [pilot guide](PERSONAL_NAS_PILOT.md) to reproduce the protocol and repeat it on the intended host.

### Endpoint and memory results

Windows 11 build 26300, Python 3.12.9, SQLite 3.45.3, 24 logical CPUs and local storage. Each run used a disposable SQLite WAL catalog. Latency cells show median / p95 in milliseconds. Each row had 102 successful responses per endpoint and condition. Every concurrent response overlapped an actual scan.

| Fixture | Items | Idle keyword | Concurrent keyword | Idle folders | Concurrent folders | First 24 cards | Peak MiB above API idle |
|---|---:|---:|---:|---:|---:|---:|---:|
| Astra | 1,000 | 434 / 519 | 413 / 525 | 74 / 214 | 88 / 224 | 3.58 s | 201 |
| Astra | 5,000 | 671 / 830 | 747 / 855 | 180 / 315 | 184 / 327 | 4.70 s | 227 |
| Astra repeat | 5,000 | 664 / 776 | 677 / 813 | 173 / 301 | 220 / 324 | 4.59 s | 284 |
| Astra | 10,000 | 988 / 1,107 | 1,065 / 1,307 | 277 / 428 | 315 / 459 | 6.10 s | 314 |
| Antigravity | 1,000 | 397 / 518 | 400 / 543 | 101 / 222 | 112 / 239 | 4.22 s | 204 |
| Antigravity | 5,000 | 606 / 772 | 685 / 809 | 208 / 320 | 182 / 361 | 6.90 s | 244 |
| Antigravity | 10,000 | 901 / 1,020 | 955 / 1,081 | 360 / 468 | 358 / 456 | 10.83 s | 356 |
| Antigravity, session cookies | 5,000 | 626 / 740 | 690 / 814 | 230 / 319 | 209 / 353 | 6.86 s | 303 |

The API recorded zero source opens or directory enumerations. Median SQL counts were 29 per keyword request and three per folder request, idle and during scans. Median 5,000-item responses were about 43–44 KB for keyword and 4–6 KB for folders. The first integrated 5,000-item Astra run reduced concurrent keyword p95 by 63% from the optimized in-process result of 2,338 ms. It includes production job supervision, writer coordination and instrumentation. The earlier unsupervised process experiment measured 775.6 ms.

All three primary 5,000-item runs passed the personal pilot budgets on this workstation. The additional session-cookie replay matched the gallery's `group_photos=true` and `facet_scope=catalog` parameters and also passed. It used a median of 34 statements per keyword request and four per folder request, with zero API source reads. At 10,000 items concurrent keyword p95 was 1.08–1.31 seconds. This scaling sample and the local disk measurements leave the target NAS and larger team workload as separate gates.

### Scan resource results

Each cell with a pair shows initial scan / median unchanged scan with concurrent readers. Watch the media and ZIP mix when comparing source events between workloads. Directory enumeration counts differ from the historical standalone harness because the integrated timing uses the application's scan-job settings.

| Fixture | Items | Wall time (s) | SQL statements | Source opens | Directory enumerations | Total writer lease held (ms) |
|---|---:|---:|---:|---:|---:|---:|
| Astra | 1,000 | 2.88 / 0.75 | 17,429 / 79 | 1,008 / 999 | 73 / 73 | 2,324 / 5.54 |
| Astra | 5,000 | 12.41 / 2.15 | 85,471 / 120 | 5,008 / 4,999 | 73 / 73 | 10,037 / 32.09 |
| Astra repeat | 5,000 | 12.27 / 2.14 | 85,470 / 120 | 5,008 / 4,999 | 73 / 73 | 9,901 / 30.98 |
| Astra | 10,000 | 24.51 / 4.02 | 170,522 / 171 | 10,008 / 9,999 | 73 / 73 | 19,988 / 99.08 |
| Antigravity | 1,000 | 3.53 / 0.82 | 18,160 / 125 | 1,088 / 1,029 | 95 / 95 | 2,598 / 5.75 |
| Antigravity | 5,000 | 14.41 / 2.26 | 87,407 / 166 | 5,088 / 5,029 | 95 / 95 | 10,282 / 30.94 |
| Antigravity | 10,000 | 29.72 / 4.18 | 173,969 / 217 | 10,088 / 10,029 | 95 / 95 | 20,759 / 97.21 |
| Antigravity, session cookies | 5,000 | 14.40 / 2.25 | 87,407 / 166 | 5,088 / 5,029 | 95 / 95 | 10,268 / 30.83 |

On the 5,000-item unchanged runs, the median longest scanner lease was 2.47 ms for Astra and 2.35 ms for Antigravity. The median total lease acquisition time was 10.75 ms and 10.68 ms, respectively. These totals include persisting normal job progress. The historical single-process profiler timed the narrower index transaction and reported 0.46 ms with no queue progress overhead.

The scanner rereads weak Windows and NAS observations. Recognized Linux local mounts can reuse an unchanged observation after matching its settled change time, inode, device, size and modification time. Force scans and explicit delivery verification perform their own input checks. The 4,999 and 5,029 unchanged source opens in the 5,000-item Windows runs are consistent with the conservative path.

### Independent profiler replay

The original Antigravity probes also ran separately on the same revision, using their existing direct-route and scanner instrumentation. The first probe measured a 15.51-second cold scan with 87,337 SQL statements and 5,088 source opens. Two unchanged passes took 2.20 and 2.16 seconds. Each used 125 SQL statements, one commit, 14 flushes, 5,029 opens and 111 directory enumerations. The restricted pack graph used 48 statements per keyword call with facets and measured 329 ms p95 in the single-reader sample. The exact-name case returned one result at 247 ms p95. The probe's direct calls and sample size differ from the sustained HTTP workload above.

The second probe also includes requests without facets and periodic agent-context calls. Its 150 ms held-write control recorded a 1.03 ms read p95 and a 186.42 ms second-writer p95. The independent scanner reproduces the benefit of process separation across both authentication modes. Keyword p95 in this heavier, short direct-call workload remained above one second in both separate-process cases.

| Three-reader direct-call profiler | Idle keyword p95 | In-process scan keyword p95 | Separate-process keyword p95 | Separate-process folders p95 |
|---|---:|---:|---:|---:|
| Bearer token | 996 ms | 2,508 ms | 1,054 ms | 526 ms |
| Session cookie | 1,075 ms | 2,625 ms | 1,078 ms | 443 ms |

The third probe measured one unchanged index transaction at 0.57 ms before the DBAPI commit, using its original timing hook. The mapped FTS deletion held at 0.10 ms median across 1,000, 5,000 and 10,000 indexed items. The legacy unindexed-ID DELETE control measured 0.28, 1.32 and 2.44 ms. The control searched for missing IDs and the mapped probe removed an existing row inside a transaction it later rolled back.

## Historical optimization replays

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
