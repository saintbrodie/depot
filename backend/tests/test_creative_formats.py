"""Creative Library F3–F5 fixtures generated locally without editor assets."""

import json
import struct
import time
from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import select

from app.config import Settings, get_settings
from app.core.security import create_api_token
from app.models import Asset, User
from app.models.catalog import CatalogItem
from app.models.job import BackgroundJob
from app.services.automatic_discovery import AutomaticDiscoveryHandler
from app.services.creative_formats import classify_file
from app.services.format_inspection import WORKFLOW_JOB
from app.services.handler_contracts import DiscoveryRequest, ProbeRequest, ReadOnlyLibrary
from app.services.indexer import scan_library
from app.services.media_inspectors import MAX_GIF_FRAMES, inspect_and_render_media
from app.services.workflow_formats import MAX_WORKFLOW_BYTES
from creative_fixtures import blank_font
from test_automatic_catalog import _create, _login, _snapshot


def _gif(frames: int = 1, *, version: bytes = b"GIF89a") -> bytes:
    images = [Image.new("RGB", (5, 4), (frame % 256, frame // 256, 80)) for frame in range(frames)]
    with BytesIO() as stream:
        images[0].save(stream, format="GIF", save_all=True, append_images=images[1:], duration=50)
        return version + stream.getvalue()[6:]


@pytest.mark.parametrize(("name", "data", "state"), [
    ("static.gif", _gif(version=b"GIF87a"), "available"),
    ("animated.gif", _gif(3), "available"),
    ("corrupt.gif", b"GIF89a\x01", "invalid_gif"),
    ("too-many.gif", _gif(MAX_GIF_FRAMES + 1), "frame_limit"),
])
def test_gif_poster_has_bounded_decode(tmp_path, name, data, state):
    path = tmp_path / name
    path.write_bytes(data)
    result = inspect_and_render_media(path, "gif", tmp_path)
    assert classify_file(name, data).format == "gif"
    assert result.capabilities["preview"] == state
    if state == "available":
        assert result.metadata["animated"] is (name == "animated.gif")
        with Image.open(BytesIO(result.outputs[0].content_bytes)) as poster:
            assert poster.format == "WEBP" and poster.n_frames == 1
    else:
        assert result.outputs == []
    assert path.read_bytes() == data


def _wait_for_jobs(factory, library_id, job_type):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        with factory() as db:
            jobs = db.scalars(select(BackgroundJob).where(
                BackgroundJob.library_id == library_id, BackgroundJob.job_type == job_type,
            )).all()
            if jobs and all(job.status not in {"queued", "running"} for job in jobs):
                assert all(job.status == "completed" for job in jobs), [job.error_message for job in jobs]
                return [json.loads(job.result_json) for job in jobs]
        time.sleep(0.05)
    pytest.fail(f"{job_type} did not finish")


def test_named_demo_supplies_kit_cover_and_retains_independent_gif(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Creative"
    kit = root / "Glitch"
    (kit / "Footage").mkdir(parents=True)
    (kit / "Glitch.prproj").write_text('<PremiereData Version="3"><Project Version="1" ObjectID="1"/></PremiereData>')
    (kit / "Guide.pdf").write_bytes(b"%PDF-1.7\n%%EOF")
    demo = kit / "Demo.gif"
    demo.write_bytes(_gif(3))
    original = _snapshot(root)
    _login(client)
    library_id = _create(client, root)
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
        ids = dict(db.execute(select(Asset.relative_path, Asset.id).where(Asset.library_id == library_id)).all())
    assert _wait_for_jobs(factory, library_id, "generate_derivatives")[0]["outputs"] == 1
    pack = client.get(f"/api/assets/{ids['Glitch']}").json()
    gif = client.get(f"/api/assets/{ids['Glitch/Demo.gif']}").json()
    assert pack["primary_preview_url"] and gif["primary_preview_url"]
    assert gif["technical_metadata"]["media"]["frame_count"] == 3
    poster = client.get(gif["primary_preview_url"])
    assert poster.headers["content-type"] == "image/webp"
    assert client.get(gif["download_url"]).content == demo.read_bytes()
    assert _snapshot(root) == original
    demo.write_bytes(_gif())
    assert client.get(gif["primary_preview_url"], headers={"If-None-Match": poster.headers["etag"]}).status_code == 404
    assert client.get(pack["primary_preview_url"]).status_code == 404


def test_workflow_worker_and_unchanged_scan_preserve_evidence(app_client, tmp_path):
    client, factory, _ = app_client
    source = tmp_path / "Workflows"
    source.mkdir()
    graph = {"nodes": [{"id": 1, "type": "CheckpointLoader", "widgets_values": ["models/fixture.safetensors"]}], "links": []}
    api = {"42": {"class_type": "LoadSynthetic", "inputs": {"checkpoint": "subdir\\example.ckpt"}}}
    for name, value in (("Small", graph), ("Large", {**graph, "padding": " " * 70_000}),
                        ("API", api), ("Generic", {"nodes": []}), ("Oversized", {"pad": "x" * MAX_WORKFLOW_BYTES})):
        (source / f"{name}.json").write_text(json.dumps(value))
    (source / "Invalid.json").write_text('{"nodes":')
    original = _snapshot(source)
    _login(client)
    library_id = _create(client, source)
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
    assert _wait_for_jobs(factory, library_id, WORKFLOW_JOB)[0]["inspection"] == "recognized"
    with factory() as db:
        rows = list(db.scalars(select(Asset).where(Asset.library_id == library_id)))
        ids = {asset.relative_path: asset.id for asset in rows}
        scan_library(db, library_id, compute_dir_sizes=False)
        for name, status in (("Small", "recognized"), ("Large", "recognized"), ("API", "recognized"),
                             ("Generic", "generic_json"), ("Invalid", "invalid_json"), ("Oversized", "input_limit")):
            asset = db.get(Asset, ids[f"{name}.json"])
            item = db.get(CatalogItem, asset.id)
            workflow = json.loads(asset.technical_metadata_json)["workflow"]
            assert workflow["status"] == status
            assert item.kind == ("workflow" if status == "recognized" else "data")
            if name in {"Small", "Large"}:
                assert workflow["model_names"] == ["fixture.safetensors"]
            elif name == "API":
                assert workflow["model_names"] == ["example.ckpt"]
    assert _snapshot(source) == original


@pytest.mark.parametrize(("name", "header", "expected"), [
    ("line.dxf", b"  0\nSECTION\n  2\nHEADER\n", "dxf_section_structure"),
    ("grade.drx", b'<resolve_davinci_resolve version="1"><grade><node/></grade></resolve_davinci_resolve>', "resolve_grade_structure"),
    ("example.atn", struct.pack(">II", 16, 4) + "Test".encode("utf-16-be") + struct.pack(">I", 1), "action_set_header"),
    ("example.cube", b'LUT_3D_SIZE 17\n', "lut_size_declaration"),
    ("specimen.ttf", blank_font(), "sfnt_header"),
    ("web.woff", b'wOFF' + bytes(40), "signature"),
])
def test_catalog_adapters_require_positive_evidence(name, header, expected):
    handler = AutomaticDiscoveryHandler({}, None)
    valid = handler.probe(ProbeRequest(name, header, context=("complete",)))
    unsupported = handler.probe(ProbeRequest(name, b"placeholder", context=("complete",)))
    assert valid.evidence == (expected,)
    assert unsupported.evidence == ("extension_only",) and not unsupported.capabilities.preview.available


def test_synthetic_font_reports_family_style_and_supported_axes(tmp_path, monkeypatch):
    from PIL import ImageFont

    path = tmp_path / "Fixture.ttf"
    path.write_bytes(blank_font())
    monkeypatch.setattr(ImageFont.FreeTypeFont, "get_variation_axes",
                        lambda _: [{"name": b"Weight", "minimum": 100, "default": 400, "maximum": 900}])
    result = inspect_and_render_media(path, "ttf", tmp_path)
    assert result.capabilities["preview"] == "available", result.warnings
    assert result.metadata == {
        "font_family": "Depot Fixture", "font_style": "Regular",
        "font_axes": [{"name": "Weight", "minimum": 100, "default": 400, "maximum": 900}],
    }


def test_webfont_inventory_labels_scaffolding_without_preview(tmp_path):
    kit = tmp_path / "Webfont Kit"
    kit.mkdir()
    (kit / "Fixture.ttf").write_bytes(blank_font())
    (kit / "Fixture.woff").write_bytes(b"wOFF" + bytes(40))
    (kit / "specimen.html").write_bytes(b"<title>Generated fixture</title>")
    (kit / "specimen.css").write_bytes(b"body { color: black; }")
    result = AutomaticDiscoveryHandler({}, None).discover(ReadOnlyLibrary("fixtures", tmp_path), DiscoveryRequest())
    group = next(group for group in result.groups if group.boundary_key == kit.name)
    roles = {member.relative_path.rsplit("/", 1)[-1]: member.role for member in group.members}
    assert roles["specimen.html"] == roles["specimen.css"] == "scaffolding"
    assert roles["Fixture.ttf"] != "scaffolding"


def test_gif_poster_and_proxy_tool_fallback(tmp_path, monkeypatch):
    path = tmp_path / "Animated.gif"
    path.write_bytes(_gif(3))
    before = path.read_bytes()
    monkeypatch.setattr(Settings, "resolved_ffmpeg_path", property(lambda _: None))
    monkeypatch.setattr(Settings, "resolved_ffprobe_path", property(lambda _: None))
    result = inspect_and_render_media(path, "gif", tmp_path, include_video_proxy=True)
    assert result.capabilities["preview"] == "available"
    assert result.capabilities["video_proxy"] == "tool_missing"
    assert len(result.outputs) == 1 and result.outputs[0].mime_type == "image/webp"
    assert path.read_bytes() == before


def test_capability_api_matches_runtime_probe_without_tool_paths(app_client, monkeypatch):
    client, factory, _ = app_client
    monkeypatch.setenv("DEPOT_OPTIONAL_DECODERS_ENABLED", "false")
    get_settings.cache_clear()
    _login(client)
    with factory() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        token, _ = create_api_token(db, admin, "format-list", ["search"])
    response = client.get("/api/capabilities/formats", headers={"Authorization": f"Bearer {token}"})
    assert response.is_success
    registered = {entry["id"]: entry for entry in response.json()["formats"]}
    assert registered["gif"]["operations"]["preview"] == "unavailable"
    assert registered["gif"]["operations"]["original_download"] == "denied"
    assert registered["gif"]["tools"][1]["status"] == "unavailable"
    probe = AutomaticDiscoveryHandler({}, None).probe(ProbeRequest("renamed.bin", _gif()))
    assert probe.handler_id == "gif" and probe.revision == registered["gif"]["revision"]
    assert not probe.capabilities.preview.available
    assert all(set(tool) == {"name", "status"} for entry in registered.values() for tool in entry["tools"])
