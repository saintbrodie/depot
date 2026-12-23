"""Synthetic tests for handler capability and discovery boundaries."""

from pathlib import Path

import pytest

from app.core.path_guard import PathSecurityError
from app.services.discovery import DiscoveredAsset
from app.services.handler_contracts import (
    MAX_HEADER_BYTES,
    AssetHandler,
    AuthorizedInput,
    Capability,
    CapabilityState,
    CoverageGap,
    DiscoveryRequest,
    DiscoveryResult,
    HandlerCapabilities,
    InspectionResult,
    MetadataField,
    OperationUnavailable,
    ProbeRequest,
    ProbeResult,
    ReadOnlyLibrary,
    ResourceLimits,
    ScanCoverage,
    ScanExclusion,
    ScanStatus,
    SourceRef,
)


class CatalogOnly(AssetHandler):
    handler_id = "catalog-only"
    revision = "1"

    def probe(self, request: ProbeRequest) -> ProbeResult:
        return ProbeResult(
            self.handler_id, self.revision, "source", "txt", self.capabilities, ("test header",)
        )

    def discover(self, reader: ReadOnlyLibrary, request: DiscoveryRequest) -> DiscoveryResult:
        if request.cancelled():
            return DiscoveryResult((), ScanCoverage(ScanStatus.CANCELLED, request.subtree))
        sources = tuple(
            DiscoveredAsset(
                relative_path=relative,
                title=Path(relative).stem,
                original_name=Path(relative).name,
                slug=Path(relative).stem,
                category_slug="misc",
                subcategory=None,
                package_format="txt",
                total_size_bytes=reader.resolve_path(relative).stat().st_size,
                file_count=1,
                source_mtime=None,
                content_fingerprint="fixture-revision",
            )
            for relative in reader.children(request.subtree)
        )
        return DiscoveryResult(sources, ScanCoverage(ScanStatus.COMPLETE, request.subtree))


class WithMetadata(CatalogOnly):
    handler_id = "with-metadata"
    capabilities = HandlerCapabilities(
        metadata=Capability(CapabilityState.AVAILABLE),
        preview=Capability(CapabilityState.TOOL_MISSING, "Fixture decoder unavailable"),
    )

    def inspect(
        self, reader: ReadOnlyLibrary, source: SourceRef, allowed_fields: frozenset[str]
    ) -> InspectionResult:
        fields = {}
        if "text.size" in allowed_fields:
            fields["text.size"] = MetadataField(
                reader.resolve_path(source.relative_path).stat().st_size,
                source.relative_path,
                "2026-12-23T00:00:00Z",
                self.revision,
            )
        return InspectionResult(source, fields)


@pytest.mark.parametrize("handler", [CatalogOnly(), WithMetadata()])
def test_optional_adapter_does_not_remove_catalog_items(tmp_path, handler):
    (tmp_path / "oak.txt").write_bytes(b"oak")
    reader = ReadOnlyLibrary("library", tmp_path)
    result = handler.discover(reader, DiscoveryRequest())
    assert result.coverage.can_reconcile
    assert [row.title for row in handler.group(result.assets).items] == ["oak"]
    probe = handler.probe(ProbeRequest("oak.txt", reader.read_header("oak.txt", 3)))
    assert probe.capabilities.catalog.available
    assert not probe.capabilities.native_export.available
    source = SourceRef("library", "oak.txt", "fixture-revision", occurrence_id="occurrence")
    authorized = AuthorizedInput(source, principal_id="artist", policy_revision="rights-2")
    export = handler.export((authorized,), "native", ResourceLimits(max_output_bytes=64))
    assert isinstance(export, OperationUnavailable)
    assert export.capability.reason == "No native export adapter"
    preview = handler.preview(authorized, "thumbnail", ResourceLimits(max_pixels=1024))
    assert isinstance(preview, OperationUnavailable)
    assert preview.capability.reason
    inspected = handler.inspect(reader, source, frozenset({"text.size"}))
    if isinstance(handler, WithMetadata):
        assert inspected.fields["text.size"].value == 3
        assert preview.capability.state == CapabilityState.TOOL_MISSING
        assert handler.inspect(reader, source, frozenset()).fields == {}
    else:
        assert inspected.capability.state == CapabilityState.UNSUPPORTED


@pytest.mark.parametrize("status", [status for status in ScanStatus if status != ScanStatus.COMPLETE])
def test_incomplete_coverage_never_authorizes_missing(status):
    coverage = ScanCoverage(status, "photos")
    assert not coverage.can_reconcile
    assert not coverage.covers("photos/not-seen.dng")


def test_complete_coverage_is_limited_to_selected_subtree():
    coverage = ScanCoverage(
        ScanStatus.COMPLETE, "photos/portrait",
        exclusions=(ScanExclusion("photos/portrait/private", "library exclusion"),),
    )
    assert coverage.covers("photos/portrait/oak.jpg")
    assert not coverage.covers("photos/portraits/oak.jpg")
    assert not coverage.covers("photos/oak.jpg")
    assert not coverage.covers("photos/portrait/private/oak.jpg")
    assert not ScanCoverage(ScanStatus.COMPLETE, next_cursor="more").can_reconcile
    assert not ScanCoverage(ScanStatus.COMPLETE, gaps=(CoverageGap("photos/closed", "Denied"),)).can_reconcile


def test_reader_enforces_subtree_and_bounded_headers(tmp_path):
    (tmp_path / "collection").mkdir()
    (tmp_path / "collection" / "source.txt").write_bytes(b"abcdef")
    (tmp_path / "sibling.txt").write_bytes(b"other")
    reader = ReadOnlyLibrary("library", tmp_path, subtree="collection")
    assert tuple(reader.children("collection")) == ("collection/source.txt",)
    assert reader.read_header("collection/source.txt", 3) == b"abc"
    assert (tmp_path / "collection" / "source.txt").read_bytes() == b"abcdef"
    with pytest.raises(PathSecurityError):
        reader.read_header("sibling.txt", 8)
    with pytest.raises(PathSecurityError):
        reader.read_header("collection/../sibling.txt", 8)
    with pytest.raises(PathSecurityError):
        reader.read_header(str(tmp_path / "sibling.txt"), 8)
    with pytest.raises(ValueError):
        reader.read_header("collection/source.txt", MAX_HEADER_BYTES + 1)
    with pytest.raises(ValueError):
        ProbeRequest("source.txt", header=b"x" * (MAX_HEADER_BYTES + 1))


def test_catalog_handler_can_cancel_before_observing_sources(tmp_path):
    (tmp_path / "asset.txt").write_bytes(b"asset")
    result = CatalogOnly().discover(ReadOnlyLibrary("library", tmp_path), DiscoveryRequest(cancelled=lambda: True))
    assert result.assets == ()
    assert result.coverage.status == ScanStatus.CANCELLED


@pytest.mark.parametrize("value", [0, -1, float("inf"), float("nan")])
def test_work_budget_requires_finite_positive_limits(value):
    with pytest.raises(ValueError, match="finite and positive"):
        ResourceLimits(timeout_seconds=value)
