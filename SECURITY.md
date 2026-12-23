# Security Policy

## Storage Safety Guarantee

Depot is designed to be **strictly read-only** against configured source asset libraries:

- Every filesystem operation on source libraries passes through `backend/app/core/path_guard.py`, which resolves canonical paths and blocks traversal attempts, null bytes, and out-of-root access.
- Depot never moves, renames, extracts into, modifies, or deletes files inside source libraries.
- All application state (SQLite DB, FTS5 index, cached WebP thumbnails, on-demand ZIP caches, and logs) lives inside `DEPOT_DATA_DIR`, separate from source storage.
- For defense in depth, always mount network shares or Docker volumes **read-only** (`:ro` or NTFS Read-Only permissions for the Windows service account).

## Deployment Hardening Checklist

1. **Set a strong `DEPOT_SECRET_KEY`** in `.env` before starting Depot in production.
2. **Change the default admin password immediately** (`depot-admin-change-me`) via the profile menu or `DEPOT_ADMIN_PASSWORD` in `.env`.
3. **Keep login required (`auth_required: true`)** on untrusted networks.
4. **If enabling No-Login Mode on a trusted LAN**, leave **No-Login Visitor Access** set to **Read-Only Visitors** (the default). Visitors can browse and download assets, while editing, collections, storage, and backend settings stay hidden behind the admin password. Only use **Open Admin** for a solo, single-user workstation.
5. **Use HTTPS** behind a reverse proxy (Caddy, Nginx, IIS) and set `DEPOT_COOKIE_SECURE=true` when serving over TLS.
6. **Do not expose Depot directly to the public internet** without authentication, TLS, and proper network controls.

## Reporting a Vulnerability

If you discover a security vulnerability, please do **not** open a public issue with exploit details. Instead, use GitHub's private Security Advisory reporting feature on this repository (or contact the maintainer privately) with reproduction steps, impact, and any suggested fix.
