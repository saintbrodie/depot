# Windows Deployment Guide

Depot is engineered for **native Windows Server deployment** so it can reliably access local volumes, mapped drives, and UNC SMB network shares.

## 1. Prerequisites

- Windows 10/11 or Windows Server 2019/2022
- Python 3.11+ (tested with Python 3.12)
- Node.js 20+ (only needed to build the frontend bundle)
- Optional: **7-Zip** (`7z.exe`) for reading `.7z` / `.rar` / split archive manifests

## 2. Initial Setup

```powershell
# Clone Depot to your preferred application directory (e.g. C:\Depot or D:\Depot)
git clone https://github.com/saintbrodie/depot.git depot
cd depot

# Copy example config and customize secrets
Copy-Item .env.example .env

# Create virtualenv and install backend dependencies
python -m venv backend\.venv
backend\.venv\Scripts\pip install -r backend\requirements.txt

# Generate a strong secret key
backend\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
```

Update `.env`:
- Set `DEPOT_SECRET_KEY` to the generated key.
- Set `DEPOT_ADMIN_PASSWORD` to a strong initial password.
- Set `DEPOT_DATA_DIR` to a fast local SSD path (separate from the asset server).
- Optionally set `DEPOT_DEFAULT_UNREAL_PATH` (and `DEPOT_DEFAULT_UNREAL_UNC=\\fileserver\share\Assets\Unreal`), or leave blank and connect libraries through the **Storage** UI.

Initialize database & run production build:

```powershell
.\scripts\init-db.ps1
.\scripts\start.ps1 -RebuildFrontend
```

`scripts\start.ps1` runs Depot through `backend\run_server.py`, a lightweight supervised launcher that supports live `127.0.0.1` ↔ `0.0.0.0` bind and HTTP server port switching from **Admin → Network & LAN**.

## 3. Exposing Depot on a Local Network (LAN)

Either pass `-ExposeLan` on startup:

```powershell
.\scripts\start.ps1 -ExposeLan
```

or toggle **Enable LAN Access** (and optionally change the server port) live in **Admin → Network & LAN**.

If other computers on your LAN cannot connect, create the inbound Windows Defender Firewall rule once from an **Administrator PowerShell** prompt:

```powershell
.\scripts\allow-lan-firewall.ps1 -Port 8000
```

## 4. Mapped Drives vs. UNC Paths (Critical for Windows Services)

Windows mapped drive letters (like `X:`) exist **per interactive user logon session**. A Windows Service running under a service account or `SYSTEM` will usually **not see `X:`**.

**Best practice:**
1. Create a dedicated domain or local service account (e.g., `DOMAIN\svc-depot`).
2. Grant `svc-depot` **Read-Only** NTFS & SMB share permissions to `\\fileserver\share\Assets\Unreal` (explicitly deny Write/Modify/Delete).
3. In Depot's **Storage & Libraries** page, use **More → Relocate Root Path** (or set `DEPOT_DEFAULT_UNREAL_UNC`) to point the library to the UNC path. All existing asset IDs, tags, collections, and previews remain intact.

## 5. Running as a Windows Service (NSSM)

Using [NSSM](https://nssm.cc/):

```powershell
nssm install Depot "C:\Depot\backend\.venv\Scripts\python.exe" "run_server.py --port 8000"
nssm set Depot AppDirectory "C:\Depot\backend"
nssm set Depot ObjectName "DOMAIN\svc-depot" "<password>"
nssm set Depot AppStdout "C:\Depot\data\logs\service-out.log"
nssm set Depot AppStderr "C:\Depot\data\logs\service-err.log"
nssm set Depot Start SERVICE_AUTO_START
nssm start Depot
```

## 6. TLS & Internal Reverse Proxy

Keep Depot bound to `127.0.0.1:8000` when using a reverse proxy and place IIS, Caddy, or Nginx in front with an internal TLS certificate. When serving over HTTPS, set `DEPOT_COOKIE_SECURE=true` in `.env`.

## 7. Backup & Restore

Depot's backup script uses SQLite's online `.backup()` API so backups are WAL-safe even while Depot is running, and runs `PRAGMA integrity_check` and `PRAGMA foreign_key_check` on the resulting snapshot. Both scripts honor `DEPOT_DATA_DIR` and `DEPOT_DATABASE_URL`:

```powershell
.\scripts\backup.ps1                  # Writes verified SQLite backup to .\backups\
.\scripts\restore.ps1 -BackupFile ... -DbFile ... # Use a separate empty local destination
```

Source asset libraries are never included in Depot backups because Depot does not modify or duplicate them. External marketplace providers (`DEPOT_ENRICH_ENABLED=false`, `DEPOT_EXTERNAL_PROVIDERS_ENABLED=false`) are disabled by default so restored instances boot completely offline.

The [personal NAS pilot procedure](PERSONAL_NAS_PILOT.md) covers a disposable Windows rehearsal and the Linux Docker recovery checks.
