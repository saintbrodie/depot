"""Typed boundary between read-only asset handlers and catalog services."""

from __future__ import annotations

import os
import stat
from abc import abstractmethod
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from app.core.path_guard import PathSecurityError, normalize_relative_path, safe_resolve_under_root
from app.services.scope_rules import compiled_scope, scope_visible

if TYPE_CHECKING:
    from app.services.discovery import DiscoveredAsset
    from app.services.source_observations import SourceObservations


class ScanStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    OFFLINE = "offline"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class CoverageGap:
    relative_path: str
    reason: str


@dataclass(frozen=True, slots=True)
class ScanExclusion:
    """An intentional exclusion selected by library policy."""

    relative_path: str
    reason: str


@dataclass(frozen=True, slots=True)
class ScanCoverage:
    status: ScanStatus
    subtree: str = ""
    gaps: tuple[CoverageGap, ...] = ()
    next_cursor: str | None = None
    exclusions: tuple[ScanExclusion, ...] = ()
    selector_json: str | None = None

    @property
    def can_reconcile(self) -> bool:
        """An incomplete traversal cannot establish that an unseen source is absent."""
        return self.status == ScanStatus.COMPLETE and not self.gaps and self.next_cursor is None

    def covers(self, relative_path: str) -> bool:
        if not self.can_reconcile:
            return False
        scope = normalize_relative_path(self.subtree)
        path = normalize_relative_path(relative_path)
        fold = False
        if self.selector_json:
            if not scope_visible(self.selector_json, path):
                return False
            fold = not compiled_scope(self.selector_json).sensitive
            if fold:
                path, scope = path.casefold(), scope.casefold()
        if scope and path != scope and not path.startswith(scope + "/"):
            return False
        for exclusion in self.exclusions:
            excluded = normalize_relative_path(exclusion.relative_path)
            if fold:
                excluded = excluded.casefold()
            if not excluded or path == excluded or path.startswith(excluded + "/"):
                return False
        return True


@dataclass(frozen=True, slots=True)
class ResourceLimits:
    max_entries: int | None = None
    max_input_bytes: int | None = None
    max_output_bytes: int | None = None
    max_pixels: int | None = None
    timeout_seconds: float | None = None

    def __post_init__(self) -> None:
        for value in (self.max_entries, self.max_input_bytes, self.max_output_bytes, self.max_pixels, self.timeout_seconds):
            if value is not None and (not isfinite(value) or value <= 0):
                raise ValueError("Resource limits must be finite and positive")


def _never_cancelled() -> bool:
    return False


@dataclass(frozen=True, slots=True)
class DiscoveryRequest:
    subtree: str = ""
    limits: ResourceLimits = field(default_factory=ResourceLimits)
    cursor: str | None = None
    cancelled: Callable[[], bool] = _never_cancelled
    on_progress: Callable[[dict[str, Any]], None] | None = None
    source_observations: SourceObservations | None = None
    collect_inventory_totals: bool = False
    on_inventory: Callable[[list[DiscoveredAsset], list[str], list[str]], None] | None = None
    resume_pending: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class GroupMemberObservation:
    relative_path: str
    role: str = "component"
    sort_order: int = 0
    state: Literal["active", "suggested"] = "active"
    anchor_relative_path: str | None = None


@dataclass(frozen=True, slots=True)
class GroupChildObservation:
    group_kind: str
    boundary_key: str
    role: str = "variant"


@dataclass(frozen=True, slots=True)
class GroupObservation:
    """Proposed product/pack or virtual sequence group observed from closed directory inventory."""

    group_kind: str
    boundary_key: str
    title: str
    kind: str
    format: str
    rule_name: str
    members: tuple[GroupMemberObservation, ...]
    parent_relative_path: str | None = None
    product_kind: str = "pack"
    evidence_revision: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    children: tuple[GroupChildObservation, ...] = ()


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    assets: tuple[DiscoveredAsset, ...]
    coverage: ScanCoverage
    warnings: tuple[str, ...] = ()
    groups: tuple[GroupObservation, ...] = ()
    raw_files: int | None = None
    raw_bytes: int | None = None
    file_metadata_revision: str | None = None


@dataclass(frozen=True, slots=True)
class ReadOnlyLibrary:
    """Use the configured library root and relative paths selected by the service."""

    library_id: str
    configured_root: Path
    subtree: str = ""
    selector_json: str | None = None

    def __post_init__(self) -> None:
        if not self.configured_root.is_absolute():
            raise PathSecurityError("The configured library root must be absolute.")
        object.__setattr__(self, "subtree", normalize_relative_path(self.subtree))

    def resolve_path(self, relative_path: str) -> Path:
        """Provide a contained path to legacy readers and filesystem tools."""
        relative = normalize_relative_path(relative_path)
        if self.selector_json and not scope_visible(self.selector_json, relative):
            raise PathSecurityError("Source is outside the selected folder policy.")
        if self.subtree and relative != self.subtree and not relative.startswith(self.subtree + "/"):
            raise PathSecurityError("Source is outside the selected library subtree.")
        current = self.configured_root
        for part in relative.split("/") if relative else ():
            if os.name == "nt" and (":" in part or part.rstrip(" .") != part):
                raise PathSecurityError("Unsafe Windows source name.")
            current = current / part
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise PathSecurityError("Linked sources are outside the reader's scope.")
        return safe_resolve_under_root(os.fspath(self.configured_root), relative)

    def children(self, relative_path: str) -> Iterator[str]:
        """Yield immediate names relative to the library root."""
        prefix = normalize_relative_path(relative_path)
        with os.scandir(self.resolve_path(prefix)) as entries:
            for child in entries:
                yield f"{prefix}/{child.name}" if prefix else child.name

    def read_header(self, relative_path: str, max_bytes: int) -> bytes:
        if not 0 < max_bytes <= MAX_HEADER_BYTES:
            raise ValueError(f"Header limit must be between 1 and {MAX_HEADER_BYTES} bytes")
        path = self.resolve_path(relative_path)
        if not path.is_file():
            raise ValueError("Only regular source files may be read")
        with path.open("rb") as stream:
            return stream.read(max_bytes)


MAX_HEADER_BYTES = 64 * 1024


class CapabilityState(StrEnum):
    AVAILABLE = "available"
    UNSUPPORTED = "unsupported"
    TOOL_MISSING = "tool_missing"


@dataclass(frozen=True, slots=True)
class Capability:
    state: CapabilityState
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.state != CapabilityState.AVAILABLE and not self.reason:
            raise ValueError("An unavailable capability needs a reason")

    @property
    def available(self) -> bool:
        return self.state == CapabilityState.AVAILABLE


@dataclass(frozen=True, slots=True)
class HandlerCapabilities:
    """L1 cataloging, independent L2 operations, and L3 native export."""

    catalog: Capability = Capability(CapabilityState.AVAILABLE)
    metadata: Capability = Capability(CapabilityState.UNSUPPORTED, "No metadata adapter")
    preview: Capability = Capability(CapabilityState.UNSUPPORTED, "No preview adapter")
    members: Capability = Capability(CapabilityState.UNSUPPORTED, "No member listing adapter")
    native_export: Capability = Capability(CapabilityState.UNSUPPORTED, "No native export adapter")


@dataclass(frozen=True, slots=True)
class ProbeRequest:
    filename: str
    header: bytes = b""
    library_type: str | None = None
    context: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if len(self.header) > MAX_HEADER_BYTES:
            raise ValueError("Probe header exceeds its byte limit")


@dataclass(frozen=True, slots=True)
class ProbeResult:
    handler_id: str
    revision: str
    kind: str
    format: str
    capabilities: HandlerCapabilities
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SourceRef:
    library_id: str
    relative_path: str
    revision: str
    occurrence_id: str | None = None
    version_id: str | None = None
    member_key: str | None = None


@dataclass(frozen=True, slots=True)
class SourceRights:
    source: SourceRef
    policy_revision: str
    owner: str | None = None
    license_reference: str | None = None
    license_status: Literal["unknown", "known", "restricted"] = "unknown"
    allowed_operations: frozenset[str] | None = None
    provenance: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RelationshipObservation:
    parent_key: str
    child_key: str
    role: str
    method: str
    evidence: str
    revision: str
    confidence: float
    decision: Literal["suggested", "accepted", "rejected"]


@dataclass(frozen=True, slots=True)
class GroupResult:
    items: tuple[DiscoveredAsset, ...]
    relationships: tuple[RelationshipObservation, ...] = ()
    unresolved: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MetadataField:
    value: object
    source: str
    extracted_at: str
    tool_version: str


@dataclass(frozen=True, slots=True)
class ApplicationCompatibility:
    application: str
    versions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class InspectionResult:
    source: SourceRef
    fields: Mapping[str, MetadataField]
    applications: tuple[ApplicationCompatibility, ...] = ()
    warnings: tuple[str, ...] = ()
    required_tools: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MemberObservation:
    key: str
    role: str
    revision: str


@dataclass(frozen=True, slots=True)
class MemberResult:
    members: tuple[MemberObservation, ...]
    coverage: ScanCoverage


@dataclass(frozen=True, slots=True)
class AuthorizedInput:
    """Internal reference issued only after catalog permission checks."""

    source: SourceRef
    principal_id: str
    policy_revision: str


@dataclass(frozen=True, slots=True)
class ArtifactJobRequest:
    operation: Literal["preview", "native_export"]
    inputs: tuple[AuthorizedInput, ...]
    profile: str
    limits: ResourceLimits


@dataclass(frozen=True, slots=True)
class ArtifactJobStatus:
    job_id: str
    status: Literal["pending", "ready", "failed", "cancelled", "expired"]
    input_revision: str
    artifact_ref: str | None = None
    width: int | None = None
    height: int | None = None
    duration_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class OperationUnavailable:
    capability: Capability

    def __post_init__(self) -> None:
        if self.capability.available:
            raise ValueError("An operation marked available needs a handler implementation")


class AssetHandler(Protocol):
    """Handlers report observations and request output from catalog-owned workers."""

    handler_id: str
    revision: str
    capabilities: HandlerCapabilities = HandlerCapabilities()

    def probe(self, request: ProbeRequest) -> ProbeResult | None:
        return None

    @abstractmethod
    def discover(self, reader: ReadOnlyLibrary, request: DiscoveryRequest) -> DiscoveryResult:
        raise NotImplementedError

    def group(
        self, assets: tuple[DiscoveredAsset, ...], prior_links: tuple[RelationshipObservation, ...] = ()
    ) -> GroupResult:
        return GroupResult(assets)

    def inspect(
        self, reader: ReadOnlyLibrary, source: SourceRef, allowed_fields: frozenset[str]
    ) -> InspectionResult | OperationUnavailable:
        return OperationUnavailable(self.capabilities.metadata)

    def preview(
        self, source: AuthorizedInput, profile: str, limits: ResourceLimits
    ) -> ArtifactJobRequest | OperationUnavailable:
        return OperationUnavailable(self.capabilities.preview)

    def members(
        self, reader: ReadOnlyLibrary, container: SourceRef, request: DiscoveryRequest
    ) -> MemberResult | OperationUnavailable:
        return OperationUnavailable(self.capabilities.members)

    def export(
        self, members: tuple[AuthorizedInput, ...], profile: str, limits: ResourceLimits
    ) -> ArtifactJobRequest | OperationUnavailable:
        return OperationUnavailable(self.capabilities.native_export)
