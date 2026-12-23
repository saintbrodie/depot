# Depot Roadmap

## Completed (Phases 1–3 Core)
- [x] Non-destructive, read-only architecture with strict path traversal protection
- [x] Configurable Storage & Libraries UI with health check, dry-run report, edit/delete, and ID-preserving relocation
- [x] Discovery heuristics for real-world Unreal Engine structures (multi-version folders, `.uproject`/`.uplugin`, Epic VaultCache, multi-part `.7z.001`, `.url`, XML/binary `.webloc`, macOS junk filtering)
- [x] Incremental SQLite WAL + FTS5 catalog with BM25 relevance ranking, live faceted filtering, and `localStorage`-remembered preferences
- [x] Separate local WebP thumbnail caching, embedded `.uasset` 3D thumbnail extraction, and rate-limited public store enrichment
- [x] Streaming HTTP Range direct downloads + bounded LRU on-demand ZIP cache for extracted folders
- [x] Personal/team/project collections, favorites, custom tags, role-scoped notes, bulk actions, and Admin Cleanup & Taxonomy merging
- [x] Auth (PBKDF2-SHA256, HttpOnly sessions, Bearer API tokens), RBAC, self-registration toggle, No-Login Read-Only Visitor Mode (with admin unlock & solo Open Admin option), and audit logging
- [x] Live **Expose to Network (LAN)** toggle with supervised launcher (`run_server.py`) and Windows Firewall helper script
- [x] Persistent SQLite background job queue with global & inline progress bars and restart recovery
- [x] Authenticated MCP stdio server ready for AI agents
- [x] Native Windows scripts, optional Docker Compose, GitHub Actions CI, and documentation

## Phase 4 — Intelligent & Studio Integrations
- [ ] **Local Semantic Search:** Wire `SemanticSearchProvider` to Ollama (e.g., `nomic-embed-text`) or configurable embedding API, storing vectors in `asset_embeddings` with Reciprocal Rank Fusion
- [ ] **Visual Similarity Search:** CLIP/SigLIP thumbnail embeddings for finding visually similar environments or props
- [ ] **AI-Assisted Tagging:** Opt-in local vision/LLM auto-tagging with admin approval queue (zero external data leakage by default)
- [ ] **Expanded Libraries:** Dedicated indexers for Blender/FBX/GLB, stock footage (FFmpeg frame thumbs & duration), textures (PBR map grouping), fonts (glyph previews), and audio/SFX (waveform previews)
- [ ] **Interactive 3D Previews:** In-browser glTF/GLB/OBJ viewer for compatible assets
- [ ] **Unreal Engine Editor Plugin:** Dockable Slate/Python panel to browse Depot and import packs straight into a UE project
- [ ] **SSO / Active Directory / LDAP:** Pluggable auth provider implementation on top of existing `users.auth_provider` / `external_id` columns
- [ ] **Automated Scheduled Scans:** Background cron scheduler executing per-library `scan_schedule_cron` jobs
- [ ] **Content-Hash Duplicate Detection:** Optional opt-in fast partial hash comparison for suspected duplicates
- [ ] **Asset Usage Tracking & Acquisition Requests:** Track which productions use each asset and let artists request missing marketplace packs
