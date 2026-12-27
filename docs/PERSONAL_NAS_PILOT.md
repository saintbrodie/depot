# Depot personal NAS pilot

Use a disposable catalog and a representative, read-only source subset for the rehearsal. The verified code revision and the remaining release gates are in the [release evidence](RELEASE_EVIDENCE.md) and [corrective ledger](POST_CONSOLIDATION_LEDGER.md). Keep the database and managed cache on local SSD storage. Use one Depot instance and one authenticated owner. Leave guest access, LAN agents, marketplace enrichment and inference off for the core trial.

## Windows development rehearsal

Use PowerShell with Python 3.12 and Node 20 or later. Install FFmpeg and 7-Zip when rehearsing local video previews or archive workflows. Use a new checkout and a new local workspace.

```powershell
$env:DEPOT_PILOT_REVISION = 'eec8558c972a0cab53a334f344bb9786738682e0'
git clone --branch feature/universal-catalog https://github.com/saintbrodie/depot.git depot-pilot
Set-Location depot-pilot
git checkout --detach $env:DEPOT_PILOT_REVISION
py -3.12 -m venv backend\.venv
& .\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt pytest pytest-asyncio
npm.cmd ci --prefix frontend
npm.cmd run build --prefix frontend
```

Use a new `.env` in that checkout with a unique secret and admin password. Generate the secret with `backend\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"`. Substitute a local path outside the source directories.

```dotenv
DEPOT_HOST=127.0.0.1
DEPOT_PORT=18000
DEPOT_EXPOSE_LAN=false
DEPOT_AUTH_ENABLED=true
DEPOT_DATA_DIR=D:/DepotPilot/state
DEPOT_DATABASE_URL=sqlite:///D:/DepotPilot/state/depot.db
DEPOT_SECRET_KEY=REPLACE_WITH_GENERATED_SECRET
DEPOT_ADMIN_PASSWORD=REPLACE_WITH_UNIQUE_PASSWORD
DEPOT_ENRICH_ENABLED=false
DEPOT_EXTERNAL_PROVIDERS_ENABLED=false
DEPOT_SEMANTIC_PROVIDER=none
```

```powershell
.\scripts\start.ps1 -Port 18000 -BindHost 127.0.0.1
```

Open `http://127.0.0.1:18000`, sign in as `admin`, and use **Storage → Add Library**. Choose **Unreal** for an existing dedicated pack root or **Automatic** for a mixed creative root. Clear **Start scanning immediately after adding** to run **More → Dry-Run Discovery** before selecting **Scan**. Confirm the job banner reports progress and the first committed batch becomes searchable. Use Ctrl+C in the launcher console to rehearse shutdown.

For local regressions, run the backend suite from `backend` and the disposable scanner benchmark from the checkout root. Use a dedicated benchmark machine or finish other tests before timing.

```powershell
Push-Location backend
& .\.venv\Scripts\python.exe -m pytest -q
Pop-Location
& .\backend\.venv\Scripts\python.exe backend\scripts\benchmark_pilot_scan.py --workload astra --sizes 1000 5000 10000 --rounds 34 --output pilot-astra.json
& .\backend\.venv\Scripts\python.exe backend\scripts\benchmark_pilot_scan.py --workload antigravity --sizes 1000 5000 10000 --rounds 34 --output pilot-antigravity.json
& .\backend\.venv\Scripts\python.exe backend\scripts\benchmark_pilot_scan.py --workload astra --sizes 5000 --rounds 34 --output pilot-astra-repeat.json
```

## Linux Docker and NAS

Use the verified revision in a separate checkout. Select a dedicated NAS identity with read permissions only. The example mounts one SMB share with the Linux CIFS client. Create `/etc/depot-pilot.smb` owned by root with mode `0600` and put the dedicated SMB credentials there. Substitute the actual share and local paths. For an existing managed mount, verify its source and options with the same checks.

```bash
sudo mkdir -p /mnt/depot-pilot
sudo mount -t cifs //NAS/PILOT_ASSETS /mnt/depot-pilot \
  -o "ro,credentials=/etc/depot-pilot.smb,uid=$(id -u),gid=$(id -g)"
findmnt -n -o SOURCE,FSTYPE,OPTIONS --target /mnt/depot-pilot
findmnt --submounts /mnt/depot-pilot
```

Check the reported share and `ro` on the host and on every nested mount. Choose a distinctive **existing file** in the approved subset as its mount sentinel. Check for that file and verify selected fixture hashes before starting the container. A Docker read-only bind provides a separate layer of source protection. Verify nested mounts inside the container too. [Docker bind mount documentation](https://docs.docker.com/engine/storage/bind-mounts/)

Build the pinned image as a non-root operator using a local SSD directory owned by that account. This example binds managed state and a read-only source separately and exposes only a loopback port.

```bash
DEPOT_RELEASE=eec8558c972a0cab53a334f344bb9786738682e0
git clone --branch feature/universal-catalog https://github.com/saintbrodie/depot.git depot-pilot
cd depot-pilot
git checkout --detach "$DEPOT_RELEASE"
umask 077
mkdir -p "$HOME/depot-pilot-state" "$HOME/depot-pilot-backups"
cat > "$HOME/depot-pilot.env" <<EOF
DEPOT_IMAGE=depot:pilot-$DEPOT_RELEASE
DEPOT_CONTAINER_NAME=depot-pilot
DEPOT_PORT=18000
DEPOT_BIND_IP=127.0.0.1
DEPOT_UID=$(id -u)
DEPOT_GID=$(id -g)
DEPOT_AUTH_ENABLED=true
DEPOT_DATA_VOLUME=$HOME/depot-pilot-state
DEPOT_ASSET_PRIMARY_PATH=/mnt/depot-pilot
DEPOT_ENRICH_ENABLED=false
DEPOT_EXTERNAL_PROVIDERS_ENABLED=false
DEPOT_SEMANTIC_PROVIDER=none
EOF
```

Add `DEPOT_SECRET_KEY` and `DEPOT_ADMIN_PASSWORD` to that private configuration file. Use a new generated secret and a unique password. Start the project and verify its health and source mount.

```bash
pilot() { docker compose --env-file "$HOME/depot-pilot.env" -p depot-pilot -f docker/docker-compose.yml "$@"; }
pilot config -q
pilot up --build --wait --wait-timeout 90
curl --fail http://127.0.0.1:18000/api/health
pilot exec -T depot python -c 'import os; assert os.statvfs("/assets/primary").f_flag & os.ST_RDONLY'
pilot exec -T depot cat /proc/self/mountinfo |
  awk '$5 == "/assets/primary" || $5 ~ "^/assets/primary/" {print; if ($6 !~ /(^|,)ro(,|$)/) bad=1; seen=1} END {exit (bad || !seen)}'
pilot logs --tail 40 depot
```

For a remote Linux host, open an SSH tunnel from the workstation with `ssh -N -L 18001:127.0.0.1:18000 owner@linux-host`, then sign in at `http://127.0.0.1:18001`. Keep the container bound to loopback.

Register `/assets/primary` in Storage. To configure a sentinel on creation, sign in as the owner and use `POST /api/libraries` through `/api/docs` with the following body. Replace the fixture-relative marker with the existing file you selected. Choose the mode that matches the source. Leave `allow_empty_root` at its default for scans.

```json
{
  "name": "Pilot subset",
  "root_path": "/assets/primary",
  "library_type": "automatic",
  "access_mode": "read_only",
  "discovery_config": { "mount_sentinel": "example/known-marker.txt" },
  "auto_scan": false
}
```

## Verification and recovery procedure

1. **Fresh catalog and upgrade.** Rehearse the empty install, then restore a verified backup from a supported revision into a second empty local state directory. Launch the pinned image against that second directory and confirm the schema reaches the checkpoint head. Compare asset, occurrence and version IDs, favorites, notes, tags and rights with the pre-upgrade snapshot. Keep the old application and its verified backup as a pair.
2. **Browse and retrieve.** In separate browser sessions, browse the gallery and folders, search an exact filename and a product pack, inspect the correct version, save an item, and verify selected file or ZIP bytes against the source. Repeat an authorized request and a denied request. Exercise the dedicated Unreal view with a known fixture, including its versions and links. Repeat at a narrow viewport.
3. **Load and cancellation.** Use a roughly 5,000-item subset and three authenticated readers. In each browser profile, open Developer Tools → Network, preserve the log and warm both search and Folders. Capture at least 100 successful `/api/assets?q=…` timings and 100 `/api/assets/folders` timings across the profiles, first idle and then while Storage shows an active rescan. Repeat unchanged rescans if needed. Export the timings locally and select the value at rank `ceil(0.95 × n)` after sorting each endpoint's times. Require concurrent keyword p95 below 1,000 ms and folders below 2,000 ms. Record the first gallery page under 60 seconds across three new catalog starts. Also record cold and unchanged scan duration, source opens, peak memory increase under 512 MiB and available disk. Cancel one active scan and confirm previously indexed absent candidates keep their prior state. A later complete rescan can establish absence.
4. **Shutdown and recovery.** With a disposable scan active, run `pilot stop -t 20 depot`, then `pilot start depot`. The same unfinished job resumes from committed observations. Repeat after an unclean stop on the disposable instance and check it recovers with stable IDs and intact rights. Inspect the job stage and logs. Use the scanner log PID only to diagnose the disposable instance.
5. **Mount failure.** Rehearse with a disposable empty mount and then a readable wrong mount without the configured sentinel. Expect offline or partial coverage and preserved catalog rows. On the real NAS, perform the disconnection and reconnection with the approved pilot mount. Verify the original mount identity and marker before rescanning. If the container retains an old bind, run `pilot up --force-recreate --wait --wait-timeout 90` against the verified mount while preserving the state directory.
6. **Relocation.** Copy a test root, run **Storage → Relocate Root Path → Verify & Preview Reconciliation**, review the matched paths and sampled bytes, then apply while its scans are idle. Recheck IDs, curation, grants and sampled downloads. A sampled comparison cannot certify every file. An offline previous root requires an independent manifest comparison.
7. **Backup and restore.** Preserve a verified backup before every upgrade and daily when curation changes. Store deployment settings and credentials separately. Time the recovery on the intended storage and verify the 24-hour loss and four-hour restoration targets before opening the pilot to ordinary use.

For the Linux bind directory above, use Depot's online SQLite backup script from the checkout. Restore into a separate empty state directory using the matching image. Substitute the verified backup filename.

```bash
DEPOT_DATABASE_URL="sqlite:///$HOME/depot-pilot-state/depot.db" \
  bash scripts/backup.sh "$HOME/depot-pilot-backups"
mkdir -m 700 "$HOME/depot-pilot-restore"
docker run --rm --network none --user "$(id -u):$(id -g)" --entrypoint python \
  -v "$HOME/depot-pilot-backups/depot_YYYYMMDD_HHMMSS.db:/checkpoint.db:ro" \
  -v "$HOME/depot-pilot-restore:/restore" \
  "depot:pilot-$DEPOT_RELEASE" scripts/restore_catalog.py /checkpoint.db /restore/depot.db
```

Start the restored copy using a different container name, project, port and data directory. Keep the source read-only and use the matching image. Compare the identity and rights records, test deliveries and record elapsed time. On Windows use `scripts\backup.ps1 -DbFile <absolute-catalog-path>` and `scripts\restore.ps1 -BackupFile <verified-backup> -DbFile <empty-local-destination>`. Keep any prior SQLite sidecars with that prior catalog. After accepting new curation, take a new snapshot and reconcile the changes before switching back to older state.

## Optional Mac Studio verification

After the core gates pass, run a separately authorized manual trial on a disposable library. Bind the Mac model server to a trusted LAN interface and restrict model access to the Depot host. In **Admin → AI & Models**, register its private endpoint and add the exact hostname to `DEPOT_APPROVED_INFERENCE_HOSTS` if you use a hostname. Probe one capability, such as text embeddings, with a named model and one worker slot. Enable **Manual** for the test library and approve analysis for the specific synthetic occurrence. Check successful processing, revoke that occurrence and verify subsequent requests cease. Disconnect the Mac and confirm ordinary local search and delivery still work. Restore **Off** before the core pilot. Live relevance, model quality and unattended scheduling require their own approval.

## Checks on the actual installation

The home Linux host and NAS are needed to verify share identity, nested read-only mounts, permissions, disconnection behavior, target-load timing and a timed restore and rollback. The Mac Studio is needed only for the optional inference trial. Synthetic Windows runs and hosted CI verify the software paths under disposable conditions. Record the pinned image ID, host and share configuration, workload timings, recovery duration and protected-record comparison before approving the pilot.
