"""Static first-party format capabilities shared by Automatic and the help page."""

from dataclasses import dataclass

from app.config import Settings
from app.services.handler_contracts import Capability, CapabilityState, HandlerCapabilities


@dataclass(frozen=True, slots=True)
class FormatEntry:
    id: str
    revision: str
    name: str
    extensions: tuple[str, ...]
    evidence: str
    fixtures: tuple[str, ...]
    metadata: bool = False
    preview_tool: str | None = None
    limits: str = ""

    def capabilities(self, settings: Settings) -> HandlerCapabilities:
        available = Capability(CapabilityState.AVAILABLE)
        return HandlerCapabilities(
            metadata=available if self.metadata else Capability(CapabilityState.UNSUPPORTED, "Inventory evidence only"),
            preview=(
                available if settings.optional_decoders_enabled
                else Capability(CapabilityState.TOOL_MISSING, "Optional decoders are disabled")
            ) if self.preview_tool else Capability(CapabilityState.UNSUPPORTED, "No preview adapter"),
        )


FORMATS = (
    FormatEntry("illustrator-pdf", "2", "Illustrator", ("ai",), "Illustrator private data inside a PDF container",
                ("F1",), limits="64 KiB sample"),
    FormatEntry("premiere-project", "2", "Premiere Pro", ("prproj",), "Plain or gzip-wrapped Premiere XML project",
                ("F2",), limits="64 KiB sample, 2 MiB inflated XML, 64 levels"),
    FormatEntry("gif", "2", "GIF", ("gif",), "GIF87a or GIF89a with bounded frame inspection",
                ("F3", "F5"), metadata=True, preview_tool="Pillow",
                limits="8 MiB source, 120 frames, 960 px poster"),
    FormatEntry("comfyui", "2", "ComfyUI workflow", ("json",), "Graph or API workflow structure",
                ("F4",), metadata=True, limits="2 MiB JSON, 4,096 nodes"),
    FormatEntry("font", "2", "OpenType and TrueType", ("otf", "ttf", "ttc"), "Recognized font header and local specimen",
                ("F5",), metadata=True, preview_tool="FreeType", limits="32 MiB source"),
    FormatEntry("webfont", "1", "Webfont", ("woff", "woff2"), "Webfont container signature",
                ("F5",)),
    FormatEntry("dxf", "1", "DXF", ("dxf",), "Binary signature or bounded text section signature",
                ("F5",), limits="64 KiB sample"),
    FormatEntry("resolve-grade", "1", "Resolve grade", ("drx",), "Resolve grade structure in XML",
                ("F5",), limits="64 KiB sample, 64 levels"),
    FormatEntry("photoshop-actions", "1", "Photoshop actions", ("atn",), "Action set header",
                ("F5",), limits="64 KiB sample"),
    FormatEntry("cube-lut", "1", "Cube LUT", ("cube",), "LUT size declaration",
                ("F5",), limits="64 KiB sample"),
)
FORMATS_BY_ID = {entry.id: entry for entry in FORMATS}
FORMATS_BY_EXTENSION = {ext: entry for entry in FORMATS for ext in entry.extensions}
if len(FORMATS_BY_ID) != len(FORMATS) or len(FORMATS_BY_EXTENSION) != sum(len(entry.extensions) for entry in FORMATS):
    raise ValueError("Format registry claims must be unique")


def format_capabilities(settings: Settings, *, can_download: bool) -> list[dict]:
    rows = []
    for entry in FORMATS:
        capabilities = entry.capabilities(settings)
        tools = []
        if entry.preview_tool:
            tools.append({"name": entry.preview_tool, "status": "available" if capabilities.preview.available else "unavailable"})
        if entry.id == "gif":
            available = bool(settings.optional_decoders_enabled and settings.resolved_ffmpeg_path and settings.resolved_ffprobe_path)
            tools.append({"name": "FFmpeg and ffprobe (motion proxy)", "status": "available" if available else "unavailable"})
        rows.append({
            "id": entry.id, "revision": entry.revision, "name": entry.name, "extensions": entry.extensions,
            "evidence": entry.evidence, "limits": entry.limits, "fixtures": entry.fixtures, "tools": tools,
            "level": "L2" if entry.metadata or entry.preview_tool else "L1",
            "operations": {
                "cataloging": "verified", "metadata": "verified" if capabilities.metadata.available else "unsupported",
                "preview": ("verified" if capabilities.preview.available else "unavailable") if entry.preview_tool else "unsupported",
                "member_listing": "unsupported", "original_download": "verified" if can_download else "denied",
                "component_export": "unsupported",
            },
        })
    return rows
