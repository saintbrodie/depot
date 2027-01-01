"""D1 playback grants and revision checks on a synthetic silent PCM clip."""

import wave

from sqlalchemy import select

from app.core.security import create_api_token
from app.models import Asset, AssetPreview, User
from app.models.catalog import CatalogOccurrence
from app.services.derivatives import generate_asset_derivatives
from app.services.indexer import scan_library


def test_playback_uses_current_preview_and_download_grants(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Audio"
    root.mkdir()
    clip = root / "clip.wav"
    with wave.open(str(clip), "wb") as wav:
        wav.setparams((1, 1, 8000, 0, "NONE", ""))
        wav.writeframes(bytes([128]) * 8000)
    original = clip.read_bytes()
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).is_success
    lib = client.post("/api/libraries", json={"name": "Synthetic Audio", "root_path": str(root)}).json()
    with factory() as db:
        scan_library(db, lib["id"])
        asset = db.scalar(select(Asset).where(Asset.library_id == lib["id"]))
        asset_id = asset.id
        artist = db.scalar(select(User).where(User.username == "artist"))
        def token(scopes):
            value, _ = create_api_token(db, artist, "synthetic", scopes)
            return {"Authorization": "Bearer " + value}
        preview = token(["search", "preview"])
        download = token(["download"])
        both = token(["search", "preview", "download"])
        # Historical stdlib artifacts could contain every original PCM sample.
        from app.config import get_settings
        cached = get_settings().thumbnails_dir / "synthetic.wav"
        cached.write_bytes(original)
        old = AssetPreview(asset_id=asset_id, media_type="audio", origin="derivative_audio",
                           mime_type="audio/wav", cached_filename=cached.name)
        db.add(old)
        db.commit()
        old_url = f"/api/media/thumbnails/{old.id}"
    stream = f"/api/media/stream/{asset_id}"
    response = client.get(stream, headers=both)
    assert response.status_code == 200 and response.content == original
    partial = client.get(stream, headers={**both, "Range": "bytes=0-3"})
    assert partial.status_code == 206 and partial.content == b"RIFF"
    assert client.get(stream, headers={**both, "If-None-Match": response.headers["etag"]}).status_code == 304
    for headers in (preview, download):
        for extra in ({}, {"Range": "bytes=0-3"}, {"If-None-Match": response.headers["etag"]}):
            denied = client.get(stream, headers={**headers, **extra})
            assert denied.status_code in (403, 404)
            assert "content-range" not in denied.headers and "etag" not in denied.headers
    assert client.get(old_url, headers=preview).status_code == 404
    details = client.get(f"/api/assets/{asset_id}", headers=preview).json()
    assert details["original_stream_url"] is None
    assert old_url not in [p["url"] for p in details["previews"]]
    with factory() as db:
        assert generate_asset_derivatives(db, asset_id)["status"] == "completed"
    details = client.get(f"/api/assets/{asset_id}", headers=preview).json()
    sample_url = details["audio_preview_url"]
    assert sample_url
    sample = client.get(sample_url, headers=preview)
    assert sample.is_success and sample.content != original and sample.headers["content-type"] in {"audio/mpeg", "audio/wav"}
    assert client.get(sample_url, headers={**preview, "Range": "bytes=0-3"}).status_code == 206
    with factory() as db:
        db.get(CatalogOccurrence, asset_id).allowed_operations_json = '["search","preview"]'
        db.commit()
    assert client.get(stream, headers={**both, "Range": "bytes=0-3"}).status_code == 404
    client.patch("/api/auth/access-settings", json={"auth_required": False, "no_login_role": "user"})
    client.post("/api/auth/logout")
    assert client.get(stream).status_code == 404
    assert client.get(sample_url).status_code == 200
    clip.touch()
    assert client.get(sample_url, headers={**preview, "If-None-Match": sample.headers["etag"]}).status_code == 404
    with factory() as db:
        db.get(CatalogOccurrence, asset_id).allowed_operations_json = '["search"]'
        db.commit()
    assert client.get(sample_url, headers={**preview, "Range": "bytes=0-1"}).status_code == 404
    assert clip.read_bytes() == original
