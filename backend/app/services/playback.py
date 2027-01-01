"""Playback artifact profiles shared by the encoder, catalog and media routes."""

import hashlib
from pathlib import PurePosixPath

from app.models.asset import AssetPreview


PLAYBACK_PROFILE = "transcoded-30s-v1"
PLAYBACK_SECONDS = 30
PLAYBACK_VARIANTS = (
    ("derivative_audio", "audio", "audio/mpeg"),
    ("derivative_audio", "audio", "audio/wav"),
    ("derivative_proxy", "video", "video/mp4"),
)
STREAM_TYPES = {
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".m4a": "audio/mp4",
    ".flac": "audio/flac", ".aif": "audio/aiff", ".aiff": "audio/aiff",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
}


def stream_type(relative_path: str) -> str | None:
    return STREAM_TYPES.get(PurePosixPath(relative_path).suffix.lower())


def playback_revision(asset_id: str, file_revision: tuple) -> str:
    return hashlib.sha256(f"{PLAYBACK_PROFILE}:{asset_id}:{file_revision}".encode()).hexdigest()


def is_playback_preview(preview: AssetPreview) -> bool:
    if not (preview.cached_filename and preview.input_occurrence_id and preview.source_revision):
        return False
    return preview.profile == PLAYBACK_PROFILE and (preview.origin, preview.media_type, preview.mime_type) in PLAYBACK_VARIANTS
