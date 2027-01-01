# Handler capabilities and coverage

[Approved Consolidation Roadmap (Authoritative)](consolidation/IMPLEMENTATION_ROADMAP_AND_RELEASE_GATES.md) · [Product Sources & Marketplace Gates](consolidation/PRODUCT_SOURCES_AND_MARKETPLACE_GATES.md) · [Release Evidence](RELEASE_EVIDENCE.md)

> [!NOTE]
> This matrix complements the authoritative consolidation roadmap (`docs/consolidation/IMPLEMENTATION_ROADMAP_AND_RELEASE_GATES.md`). External marketplace providers and local AI inference are disabled by default until explicitly enabled and verified against their respective release gates.

## Three independent capability levels

Audio audition and optional video proxies are capped at 30 seconds. A host without FFmpeg can render a waveform and a reduced-rate mono audition for supported PCM WAV inputs. The detail page shows when playback is unavailable.

All Assets connections can reserve existing managed children through a signed Storage review. See the [administrator workflow](ADMIN_GUIDE.md#adding-a-new-library) and [Windows fixture results](RELEASE_EVIDENCE.md#creative-library-implementation-ledger--30-december-2026).

| Level | Contract | Proof needed for each advertised operation |
| --- | --- | --- |
| L1 · Cataloging | Recognize sources and formats, assign stable identity, record type, compatibility, origin, availability and rights, expose authorized search and ordinary file access | Representative files index and rescan consistently, unsupported internals remain discoverable, access rules hold |
| L2 · Enhanced preview and metadata | Inspect supported content safely, extract technical fields and produce bounded previews | Check each field and preview against known input, missing tools, corrupt files and resource limits |
| L3 · Native component extraction or export | Read native project structures and deliver a selected embedded component or converted output through a specialized adapter | Check dependencies, fidelity, licensing, isolation, cancellation, invalidation and exact delivered contents per tool and format |

L1 never promises a decoder. Track metadata and each preview separately within L2. L3 requires a tested format-specific implementation. A thumbnail, a listing of members or a full project download does not establish L3 support.

**Ordinary delivery is cross-cutting.** Files, explicit folder members and supported archive entries use the M4 delivery service. They do not require a native project integration. ZIP member delivery is the initial required archive case. Preserve existing whole-archive, multipart and Unreal handling. Listing through 7-Zip alone proves no extraction capability.

### C5 application format probes

| Format | L1 evidence | Limits |
| --- | --- | --- |
| PDF-compatible Illustrator | Illustrator private-data references identify Illustrator artwork inside a PDF container. A PDF named as a PDF remains a document. An unmarked PDF named `.ai` carries a tentative Illustrator hint. | The probe reads up to 64 KiB and keeps container evidence alongside the logical format. [Illustrator PDF private tags](https://exiftool.org/TagNames/PDF.html#Illustrator) |
| Premiere Pro | A complete plain or gzip-compressed XML sample must contain a Premiere project structure. Ordinary gzip remains an archive. | The probe caps input at 64 KiB, inflated XML at 2 MiB and 128 times the compressed size, and XML depth at 64 levels. It rejects document type declarations and records the reason when a named project exceeds a probe limit. [Premiere XML structure example](https://community.adobe.com/questions-729/which-premiere-pro-version-is-the-29-version-as-it-appears-in-notepad-1350242) |
| GIF | Recognizes GIF87a and GIF89a. Reports animation and produces a still WebP poster. An opt-in motion proxy requires FFmpeg and ffprobe. | The input cap is 8 MiB and 120 frames. Posters use a 960 px longest side. A named kit demo can supply a cover and remains retrievable as its own file. |
| ComfyUI | Recognizes graph and API workflow structure and lists inert node types and model names. | The local worker inspects inputs up to 2 MiB and 4,096 nodes. Valid generic JSON, invalid JSON and limits have separate states. |
| OpenType and TrueType | Reads family, style and supported variation axes. Webfont kit pages and scripts carry a scaffolding role. | The 32 MiB specimen adapter requires the optional FreeType decoder. WOFF and WOFF2 have inventory evidence. |
| DXF, Resolve grade, Photoshop action and Cube LUT | Reads bounded format signatures or header structure and retains tentative extension evidence for unproven inputs. | Inventory only. [Resolve grade documentation](https://documents.blackmagicdesign.com/UserManuals/DaVinci-Resolve-20-Colorist-Guide.pdf#page=275) · [Photoshop action format](https://www.adobe.com/devnet-apps/photoshop/fileformatashtml/) |

The probes catalog local evidence and require no editor or decoder installation. Ordinary original retrieval follows the existing source permissions.

Open **Supported formats** from the account menu or visit `/help/formats`. It uses `GET /api/capabilities/formats` to display the registry's inventory, metadata, preview, member listing, original retrieval, component export and tool availability. Item permissions and source evidence still apply.

## Target matrix

This table defines planned coverage, not a certification of the current build. Examples guide the fixture set. Add an evidence row for every actual format and operation in the [ledger](DEVELOPMENT_STATUS.md). Verify detection by content or structure where feasible. Do not infer guaranteed compatibility from an extension.

| Family and representative files | L1 catalog target | L2 target where supported | L3 initial disposition |
| --- | --- | --- | --- |
| Unreal Engine | Existing packs, versions, VaultCache, .uproject, .uplugin, .uasset and multipart sources | Retain descriptor, store, local and embedded previews and UE version filters | Native object export deferred |
| Photos and finished images | .jpg, .jpeg, .png, .webp, .bmp, .tif, .tiff, .heic, .avif | Bounded orientation-aware thumbnails, original dimensions and available EXIF, IPTC and color information | No native project operation required |
| Camera originals and sidecars | .cr2, .cr3, .nef, .arw, .dng, .raf, .orf, .rw2 and .xmp | Available camera, lens, capture and exposure fields, embedded preview or verified companion or optional decoder | Native RAW development deferred |
| Generic files, mixed folders and archives | Automatic per-item discovery, loose files, folders, .zip, .7z, .rar, known split sets and unknown regular files | Size, bounded manifest, companion images, availability and explicit truncation; no implicit Unreal assignment | Ordinary delivery via M4 |
| Unity | .unitypackage, .unity, .prefab and project structure | Readable manifest and companion art | Native extraction deferred |
| Blender and general 3D | .blend, .fbx, .obj, .mtl, .gltf, .glb, .usd, .usda, .usdc, .usdz, .abc, .stl | Local glTF/GLB interaction, available mesh details, optional isolated Blender rendering | Scene object export deferred |
| Stock footage and video | .mov, .mp4, .mxf, .mkv, .avi, .webm and image sequences | Codec, duration, frame rate, dimensions, posters, contact sheets and optional proxies | Timeline export deferred |
| Music, audio and sound effects | .wav, .aif, .aiff, .flac, .mp3, .ogg, .m4a | Channels, sample rate, duration, waveform and playback | No stem separation required |
| Textures, materials and HDRIs | Map sets, .exr, .hdr, .tga, .dds and ordinary images in material context | Map roles, set previews, dimensions and tone-mapped previews | Native shader export deferred |
| After Effects, Premiere Pro and motion graphics | .aep, .aepx, .aet, .prproj, .mogrt and .prfpset | Safe readable metadata and companion media | Composition or sequence export deferred |
| Photoshop, Illustrator and design | .psd, .psb, .ai, .eps, .svg, .indd and .idml, plus raster logo/graphic variants | Safe composite, rasterized or companion previews, dimensions where available, no active content | Layer or vector export deferred |
| Substance 3D | .sbs, .sbsar and .spp | Companion renders and available material information | Graph export deferred |
| DaVinci Resolve and Fusion | .drp, .dra, .drt, .comp, .setting and .drfx | Companion stills, clips and safely readable project details | Timeline or node export deferred |
| Fonts | .otf, .ttf, .ttc, .woff and .woff2 | Family, style and locally rendered glyph samples where licensing allows | No native export required |
| LUTs, presets and templates | .cube, .3dl, .look, .ffx, .abr and application-specific presets | Safe text headers, sample transforms and companion media | Native conversion deferred |

Additional target families for disorganized creative drives (M5 inventory, M6 independently verified previews where safe):

| Family and representative files | L1 catalog target | L2 target where supported | L3 initial disposition |
| --- | --- | --- | --- |
| Office/reference documents and templates | .ppt, .pptx, .potx, .pdf, .docx, .txt and other explicitly supported document formats | Safely extracted titles, page or slide counts, bounded text/thumbnail when supported; no macros or active content | Editing/export deferred |
| Creative actions and brushes | .atn, .abr, .asl and other identified preset formats | Safe headers, names and companion artwork | Native install/export deferred |
| AI workflows | .json with positively identified ComfyUI workflow structure or generic JSON otherwise | Safe bounded node/type metadata, companion image; never execute workflow or custom nodes | Execution out of scope |
| Creative plugins, tools and installers | Explicitly permitted .dll, .exe, .msi, .app bundles and plugin archives; unknown binaries catalog as inert if permitted | Metadata only, safe manifest where supported; no loading, invoking or installing | Execution out of scope |

## Cross-cutting discovery targets

These are planned capabilities, distinct from claiming a decoder or a supported proprietary operation. Each requires its own fixture and evidence entry.

| Capability | Required milestone and evidence |
| --- | --- |
| Automatic mixed discovery and generic fallback | M5.4: one heterogeneous, disorganized root; format evidence, explicit exclusions, safe package boundaries, full visible inventory without inference |
| Virtual classification and folder context | M5.5: independent facets, weak directory hints, stable IDs, manual corrections, no source changes |
| Rich previews and context-safe derivatives | M6.4: safe representative visual/document/audio previews and explicit unavailable status |
| Local retrieval evidence and visual/semantic matching | M7.6–M7.7: local model and modality verification, refresh, provenance, rights, no hidden repeated processing; distinguish exact duplicates from similarities |
| Smart collections, folder browsing, health, bulk catalog actions | M8.5: authorization, owner visibility, current counts, no source writes |
| Compact human/agent shared retrieval, progressive detail | M8.6: bounded context API and MCP, compatibility, budget and scope checks |
| Offline source review | C9: versioned source evidence and candidate review, manual URL and field provenance, and explicit public browser-query disclosure |
| Local retrieval and logical libraries | C11: keyword default, independent model-query consent, exact selected delivery review, and authorization-matched REST and HTTP MCP |
| Retrieval quality and context-efficiency | M9.5: measured relevance, bytes/tokens, latency and model/cache work on a representative fixture; no fixed savings assumption |
| Catalog scalability & runtime folder exclusions | M10.1–M10.4: indexed live SQL authorization (`0008_catalog_performance`), 1k/5k/10k+ warm benchmarks, configurable dev/runtime exclusions |
| Cross-platform deployment (Windows, Linux Docker/Compose, Linux, macOS Apple Silicon) | M11.1–M11.6: multi-OS scripts, container stack, per-library case sensitivity, cross-OS relocation, remote LAN inference, multi-OS CI (Windows verified locally; live Docker daemon & physical Apple Silicon verified via CI/static checks) |

## Evidence model

Track **delivery state** and **runtime availability** separately. Use a row per handler, format, level and operation. Keep unlisted combinations unclaimed.

- **Planned** means the agreed operation has no recorded implementation yet. **Implemented** means a code path exists and identifies a revision. Its tests may still be pending.
- **Verified** requires passing acceptance IDs, tool and version details, revision, environment class and evidence. Mark synthetic, representative sample, real library and LAN runs separately. Test failure or material code changes reopen verification.
- **Deferred** means deliberately left for later. Record why and the trigger for reconsideration. All specialist native exports start here.
- **Unsupported** means the current handler cannot perform the operation. Provide the reason and fallback without scheduling futile retries. A missing optional tool on one host means unavailable there, not universal lack of support.

Report runtime states such as ready, tool missing, source offline, denied, unsupported, pending or failed independently of delivery evidence. Never present an unauthorized operation as selectable. A container can be cataloged while its internals remain inaccessible. Use explicit unavailable labels rather than fabricated attributes.

Folder selection (I4–I7) and multi-location library views (I8–I9) have synthetic Windows coverage. Library sets preserve the physical connection's identity and intersect its live search permissions on every read. The [release evidence](RELEASE_EVIDENCE.md) records the scope widths, client viewports, migration rehearsal and remaining host checks.
