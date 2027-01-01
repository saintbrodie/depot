"""Bounded, read-only media metadata extraction and derivative rendering for M6."""

from __future__ import annotations

import base64
import io
import json
import math
import os
import posixpath
import re
import struct
import subprocess
import tempfile
import threading
import time
import wave
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import BadZipFile, ZipFile

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from app.services.playback import PLAYBACK_SECONDS
from app.config import get_settings
from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.services.handler_contracts import ReadOnlyLibrary
from app.services.creative_formats import classify_file

MAX_PHOTO_PIXELS = 48_000_000
MAX_GLTF_BYTES = 16 * 1024 * 1024
MAX_GLTF_VERTS = 8_000
MAX_GLTF_TRIS = 12_000
MAX_FONT_BYTES = 32 * 1024 * 1024
MAX_GIF_BYTES = 8 * 1024 * 1024
MAX_GIF_FRAMES = 120
MAX_GIF_PIXELS = 16_000_000
GIF_RENDERER_REVISION = "pillow-gif-1"
MAX_SVG_BYTES = 2 * 1024 * 1024
MAX_PDF_BYTES = 16 * 1024 * 1024
MAX_TEXT_BYTES = 1 * 1024 * 1024
MAX_OOXML_ENTRY_BYTES = 4 * 1024 * 1024
MAX_HDR_PIXELS = 4_000_000
MAX_EXCERPT_CHARS = 4000

VIDEO_FORMATS = frozenset({"mp4", "mov", "mkv", "avi", "webm", "mxf"})
AUDIO_FORMATS = frozenset({"wav", "mp3", "flac", "ogg", "m4a", "aif", "aiff"})
TEXTURE_FORMATS = frozenset({"hdr", "exr", "tga", "dds"})
FONT_FORMATS = frozenset({"ttf", "otf", "ttc"})
UNSUPPORTED_FONT_FORMATS = frozenset({"woff", "woff2"})
MODEL_GLTF_FORMATS = frozenset({"gltf", "glb"})
OOXML_FORMATS = frozenset({"pptx", "potx", "docx"})
TEXT_FORMATS = frozenset({"txt", "md"})
SOFTWARE_FORMATS = frozenset({"exe", "dll", "msi", "app"})
UNSUPPORTED_FORMATS = frozenset({
    "aep", "aepx", "aet", "prproj", "prfpset", "spp", "sbs", "sbsar",
    "drp", "dra", "drt", "drfx", "comp", "setting", "unity", "unitypackage",
    "prefab", "mogrt", "ai", "indd", "idml", "eps", "psb", "cr2", "cr3",
    "nef", "arw", "raf", "orf", "rw2", "cube", "3dl", "look", "ffx",
    "atn", "abr", "asl", "fbx", "obj", "mtl", "usd", "usda", "usdc",
    "usdz", "abc", "stl",
})

_MAP_ROLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("albedo", re.compile(r"(?:^|[._\- ])(albedo|base[_ -]?color|diffuse|col|color)(?:[._\- ]|$)", re.IGNORECASE)),
    ("normal", re.compile(r"(?:^|[._\- ])(normal|norm|nrm|nor)(?:[._\- ]|$)", re.IGNORECASE)),
    ("roughness", re.compile(r"(?:^|[._\- ])(roughness|rough|rgh)(?:[._\- ]|$)", re.IGNORECASE)),
    ("metallic", re.compile(r"(?:^|[._\- ])(metallic|metalness|metal|met)(?:[._\- ]|$)", re.IGNORECASE)),
    ("ao", re.compile(r"(?:^|[._\- ])(ao|ambient[_ -]?occlusion|occlusion)(?:[._\- ]|$)", re.IGNORECASE)),
    ("height", re.compile(r"(?:^|[._\- ])(height|displacement|disp|bump)(?:[._\- ]|$)", re.IGNORECASE)),
    ("emissive", re.compile(r"(?:^|[._\- ])(emissive|emission|emit|glow)(?:[._\- ]|$)", re.IGNORECASE)),
    ("opacity", re.compile(r"(?:^|[._\- ])(opacity|alpha|mask|cutout)(?:[._\- ]|$)", re.IGNORECASE)),
)

_IMAGE_ERRORS = (OSError, SyntaxError, ValueError, EOFError, UnidentifiedImageError, Image.DecompressionBombError)


class DerivativeCancelled(Exception):
    pass


class DerivativeTimeout(Exception):
    pass


@dataclass(slots=True)
class DerivativeOutput:
    media_type: str  # image | video | audio | model
    origin: str
    mime_type: str
    file_suffix: str
    temp_path: Path | None = None
    content_bytes: bytes | None = None
    width: int | None = None
    height: int | None = None
    is_primary: bool = False
    sort_order: int = 0


@dataclass(slots=True)
class MediaInspectionResult:
    metadata: dict[str, Any] = field(default_factory=dict)
    capabilities: dict[str, str] = field(default_factory=dict)
    outputs: list[DerivativeOutput] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tool_version: str | None = None


def detect_texture_map_role(filename: str) -> str | None:
    stem = PurePosixPath(filename).stem
    for role, pattern in _MAP_ROLE_PATTERNS:
        if pattern.search(stem):
            return role
    return None


def _run_bounded_tool(
    args: list[str],
    *,
    timeout: float,
    cancelled: Callable[[], bool] = lambda: False,
    env: dict[str, str] | None = None,
) -> tuple[int, bytes, bytes]:
    """Execute an external CLI tool with shell=False, timeout, and live cancellation."""
    if cancelled():
        raise DerivativeCancelled("Derivative cancelled before tool start")
    proc = subprocess.Popen(
        args,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []

    def _drain(stream, bucket: list[bytes]) -> None:
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                bucket.append(chunk)
        except OSError:
            pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, stdout_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks), daemon=True)
    t_out.start()
    t_err.start()

    deadline = time.monotonic() + max(0.2, timeout)
    try:
        while proc.poll() is None:
            if cancelled():
                proc.kill()
                proc.wait(timeout=5)
                raise DerivativeCancelled("Derivative cancelled")
            if time.monotonic() > deadline:
                proc.kill()
                proc.wait(timeout=5)
                raise DerivativeTimeout(f"Tool timed out after {timeout:.1f}s")
            time.sleep(0.05)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        t_out.join(timeout=2)
        t_err.join(timeout=2)
    return proc.returncode, b"".join(stdout_chunks), b"".join(stderr_chunks)


def _encode_clean_webp(image: Image.Image, max_side: int = 1200) -> tuple[bytes, int, int]:
    """Resize and serialize a metadata-stripped WebP derivative."""
    max_pixels = get_settings().max_image_pixels
    if Image.MAX_IMAGE_PIXELS is None or Image.MAX_IMAGE_PIXELS != max_pixels:
        Image.MAX_IMAGE_PIXELS = max_pixels
    if image.width <= 0 or image.height <= 0 or image.width * image.height > max_pixels:
        raise ValueError("Image exceeds pixel bounds")
    work = image.copy()
    work.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    rendered = work.convert("RGBA" if "A" in work.getbands() else "RGB")
    rendered.info.clear()
    buf = io.BytesIO()
    rendered.save(buf, format="WEBP", quality=82, method=2)
    return buf.getvalue(), rendered.width, rendered.height


def _parse_frame_rate(raw: str | None) -> float | None:
    if not raw or raw in {"0/0", "0"}:
        return None
    try:
        if "/" in raw:
            num_s, den_s = raw.split("/", 1)
            den = float(den_s)
            if den == 0:
                return None
            val = float(num_s) / den
        else:
            val = float(raw)
        return round(val, 3) if math.isfinite(val) and val > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def _probe_with_ffprobe(
    ffprobe_exe: str, source: Path, *, timeout: float, cancelled: Callable[[], bool],
) -> tuple[dict[str, Any], str]:
    code, out, err = _run_bounded_tool(
        [
            ffprobe_exe,
            "-v", "error",
            "-protocol_whitelist", "file",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            str(source),
        ],
        timeout=timeout,
        cancelled=cancelled,
    )
    if code != 0:
        raise ValueError(err.decode("utf-8", errors="replace").strip()[:240] or "ffprobe failed")
    payload = json.loads(out.decode("utf-8", errors="replace"))
    fmt = payload.get("format") or {}
    streams = payload.get("streams") or []
    meta: dict[str, Any] = {}
    if fmt.get("duration"):
        try:
            dur = float(fmt["duration"])
            if math.isfinite(dur) and dur >= 0:
                meta["duration_seconds"] = round(dur, 3)
        except (ValueError, TypeError):
            pass
    if fmt.get("bit_rate"):
        try:
            br = int(fmt["bit_rate"])
            if br > 0:
                meta["bit_rate"] = br
        except (ValueError, TypeError):
            pass
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if vstream:
        if isinstance(vstream.get("width"), int) and vstream["width"] > 0:
            meta["width"] = vstream["width"]
        if isinstance(vstream.get("height"), int) and vstream["height"] > 0:
            meta["height"] = vstream["height"]
        if vstream.get("codec_name"):
            meta["video_codec"] = str(vstream["codec_name"])[:64]
        fps = _parse_frame_rate(vstream.get("avg_frame_rate")) or _parse_frame_rate(vstream.get("r_frame_rate"))
        if fps is not None:
            meta["frame_rate"] = fps
        if "duration_seconds" not in meta and vstream.get("duration"):
            try:
                dur = float(vstream["duration"])
                if math.isfinite(dur) and dur >= 0:
                    meta["duration_seconds"] = round(dur, 3)
            except (ValueError, TypeError):
                pass
    if astream:
        if astream.get("codec_name"):
            meta["audio_codec"] = str(astream["codec_name"])[:64]
        if isinstance(astream.get("channels"), int) and astream["channels"] > 0:
            meta["channels"] = astream["channels"]
        if astream.get("sample_rate"):
            try:
                sr = int(astream["sample_rate"])
                if sr > 0:
                    meta["sample_rate"] = sr
            except (ValueError, TypeError):
                pass
    return meta, "ffprobe"


def _extract_video_frame(
    ffmpeg_exe: str, source: Path, timestamp: float, *, timeout: float, cancelled: Callable[[], bool],
) -> Image.Image:
    code, out, err = _run_bounded_tool(
        [
            ffmpeg_exe,
            "-nostdin",
            "-v", "error",
            "-protocol_whitelist", "file",
            "-ss", f"{max(0.0, timestamp):.3f}",
            "-i", str(source),
            "-frames:v", "1",
            "-f", "image2pipe",
            "-vcodec", "png",
            "-",
        ],
        timeout=timeout,
        cancelled=cancelled,
    )
    if code != 0 or not out:
        raise ValueError(err.decode("utf-8", errors="replace").strip()[:200] or "ffmpeg frame extraction failed")
    with Image.open(io.BytesIO(out), formats=["PNG"]) as img:
        return img.convert("RGB")


def _inspect_video(
    source: Path,
    scratch_dir: Path,
    *,
    include_video_proxy: bool,
    timeout: float,
    cancelled: Callable[[], bool],
) -> MediaInspectionResult:
    settings = get_settings()
    ffprobe_exe = settings.resolved_ffprobe_path
    ffmpeg_exe = settings.resolved_ffmpeg_path
    if not ffprobe_exe or not ffmpeg_exe:
        return MediaInspectionResult(
            metadata={"media_status": "tool_missing"},
            capabilities={
                "cataloging": "available", "metadata": "tool_missing",
                "preview": "tool_missing", "video_proxy": "tool_missing",
                "native_export": "unsupported",
            },
            warnings=["FFmpeg/ffprobe not available for video inspection."],
        )

    result = MediaInspectionResult(tool_version="ffmpeg")
    deadline = time.monotonic() + timeout

    def _remaining() -> float:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise DerivativeTimeout("Video derivative budget exhausted")
        return rem

    meta, _ = _probe_with_ffprobe(ffprobe_exe, source, timeout=_remaining(), cancelled=cancelled)
    result.metadata = meta
    duration = float(meta.get("duration_seconds") or 0.0)
    poster_ts = min(duration * 0.2, max(0.0, duration - 0.1)) if duration > 0.2 else 0.0

    try:
        poster_img = _extract_video_frame(ffmpeg_exe, source, poster_ts, timeout=_remaining(), cancelled=cancelled)
        poster_bytes, pw, ph = _encode_clean_webp(poster_img, max_side=960)
        result.outputs.append(DerivativeOutput(
            media_type="image", origin="derivative_poster", mime_type="image/webp",
            file_suffix=".webp", content_bytes=poster_bytes, width=pw, height=ph,
            is_primary=True, sort_order=0,
        ))
    except (DerivativeCancelled, DerivativeTimeout):
        raise
    except Exception as exc:
        result.warnings.append(f"poster_failed: {exc}")

    # 2x2 contact sheet across four evenly spaced points
    try:
        fractions = (0.1, 0.35, 0.65, 0.9)
        frames: list[Image.Image] = []
        for frac in fractions:
            ts = max(0.0, min(duration - 0.05, duration * frac)) if duration > 0.2 else 0.0
            frames.append(_extract_video_frame(ffmpeg_exe, source, ts, timeout=_remaining(), cancelled=cancelled))
        cell_w, cell_h = 480, 270
        sheet = Image.new("RGB", (cell_w * 2, cell_h * 2), (14, 18, 26))
        for idx, frame in enumerate(frames):
            fitted = ImageOps.contain(frame, (cell_w, cell_h), Image.Resampling.LANCZOS)
            ox = (idx % 2) * cell_w + (cell_w - fitted.width) // 2
            oy = (idx // 2) * cell_h + (cell_h - fitted.height) // 2
            sheet.paste(fitted, (ox, oy))
        sheet_bytes, sw, sh = _encode_clean_webp(sheet, max_side=960)
        result.outputs.append(DerivativeOutput(
            media_type="image", origin="derivative_contact_sheet", mime_type="image/webp",
            file_suffix=".webp", content_bytes=sheet_bytes, width=sw, height=sh,
            is_primary=False, sort_order=1,
        ))
    except (DerivativeCancelled, DerivativeTimeout):
        raise
    except Exception as exc:
        result.warnings.append(f"contact_sheet_failed: {exc}")

    proxy_state = "opt_in_disabled"
    if include_video_proxy:
        fd, raw_path = tempfile.mkstemp(dir=scratch_dir, prefix="depot-proxy-", suffix=".mp4")
        os.close(fd)
        proxy_path = Path(raw_path)
        try:
            code, _, err = _run_bounded_tool(
                [
                    ffmpeg_exe,
                    "-nostdin",
                    "-v", "error",
                    "-y",
                    "-protocol_whitelist", "file",
                    "-i", str(source),
                    "-t", str(PLAYBACK_SECONDS),
                    "-map", "0:v:0",
                    "-map", "0:a:0?",
                    "-vf", "scale='max(2,trunc(min(960,iw)/2)*2)':-2",
                    "-c:a", "aac",
                    "-c:v", "libx264",
                    "-preset", "veryfast",
                    "-crf", "28",
                    "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart",
                    "-map_metadata", "-1",
                    str(proxy_path),
                ],
                timeout=_remaining(),
                cancelled=cancelled,
            )
            if code != 0 or not proxy_path.is_file() or proxy_path.stat().st_size == 0:
                proxy_path.unlink(missing_ok=True)
                result.warnings.append(err.decode("utf-8", errors="replace").strip()[:200] or "proxy_failed")
                proxy_state = "failed"
            else:
                result.outputs.append(DerivativeOutput(
                    media_type="video", origin="derivative_proxy", mime_type="video/mp4",
                    file_suffix=".mp4", temp_path=proxy_path,
                    width=min(960, int(meta["width"])) if meta.get("width") else None,
                    height=None, is_primary=False, sort_order=2,
                ))
                proxy_state = "available"
        except BaseException:
            proxy_path.unlink(missing_ok=True)
            raise

    result.capabilities = {
        "cataloging": "available",
        "metadata": "available" if meta else "unsupported",
        "preview": "available" if result.outputs else "failed",
        "video_proxy": proxy_state,
        "native_export": "unsupported",
    }
    return result


def _wav_metadata_and_waveform(source: Path) -> tuple[dict[str, Any], bytes, bytes]:
    """Render the waveform and a reduced-rate mono audition clip from bounded PCM."""
    with wave.open(str(source), "rb") as wf:
        channels = wf.getnchannels()
        sample_width = wf.getsampwidth()
        sample_rate = wf.getframerate()
        n_frames = wf.getnframes()
        if not 1 <= channels <= 8 or not 2 <= sample_rate <= 384000 or sample_width not in (1, 2):
            raise ValueError("Unsupported WAV PCM encoding")
        duration = round(n_frames / float(sample_rate), 3)
        raw_frames = wf.readframes(min(n_frames, sample_rate * 120, 4 * 1024**2 // (channels * sample_width)))
    meta = {
        "duration_seconds": duration,
        "channels": channels,
        "sample_rate": sample_rate,
        "audio_codec": f"pcm_{sample_width * 8}",
    }
    # Render clean RMS waveform image via Pillow
    width, height = 960, 240
    img = Image.new("RGB", (width, height), (14, 18, 26))
    draw = ImageDraw.Draw(img)
    mid = height // 2
    draw.line([(0, mid), (width, mid)], fill=(51, 65, 85), width=1)
    bar_count = 160
    frame_size = channels * sample_width
    total_samples = len(raw_frames) // frame_size
    if total_samples > 0:
        bucket = max(1, total_samples // bar_count)
        max_amp = 128.0 if sample_width == 1 else 32768.0
        for idx in range(bar_count):
            start = idx * bucket * frame_size
            end = min(len(raw_frames), (idx + 1) * bucket * frame_size)
            if start >= end:
                break
            step = max(frame_size, ((end - start) // (frame_size * 64) + 1) * frame_size)
            peak = 0.0
            for pos in range(start, end - sample_width + 1, step):
                if sample_width == 1:
                    amp = abs(raw_frames[pos] - 128) / max_amp
                else:
                    amp = abs(struct.unpack_from("<h", raw_frames, pos)[0]) / max_amp
                if amp > peak:
                    peak = amp
            bar_h = max(2, int(peak * (height * 0.44)))
            x = int(idx * (width / bar_count))
            draw.rectangle([x + 1, mid - bar_h, x + 4, mid + bar_h], fill=(56, 189, 248))
    waveform_bytes, _, _ = _encode_clean_webp(img, max_side=960)

    # Average source frames and channels into unsigned 8-bit mono samples.
    # Halving even low sample rates prevents the fallback from becoming a remux.
    preview_rate = min(8000, sample_rate // 2)
    samples = raw_frames if sample_width == 1 else raw_frames[1::2].translate(bytes((i + 128) % 256 for i in range(256)))
    count = min(total_samples * preview_rate // sample_rate, PLAYBACK_SECONDS * preview_rate)
    mono = bytearray(count)
    for i in range(count):
        start = (i * sample_rate // preview_rate) * channels
        end = ((i + 1) * sample_rate // preview_rate) * channels
        mono[i] = sum(samples[start:end]) // (end - start)
    preview = io.BytesIO()
    with wave.open(preview, "wb") as output:
        output.setparams((1, 1, preview_rate, 0, "NONE", ""))
        output.writeframes(mono)
    return meta, waveform_bytes, preview.getvalue()


def _inspect_audio(
    source: Path,
    extension: str,
    scratch_dir: Path,
    *,
    timeout: float,
    cancelled: Callable[[], bool],
) -> MediaInspectionResult:
    settings = get_settings()
    ffprobe_exe = settings.resolved_ffprobe_path
    ffmpeg_exe = settings.resolved_ffmpeg_path
    if not ffprobe_exe or not ffmpeg_exe:
        if extension == "wav":
            try:
                meta, wave_bytes, clip = _wav_metadata_and_waveform(source)
                return MediaInspectionResult(
                    metadata=meta,
                    capabilities={
                        "cataloging": "available", "metadata": "available",
                        "preview": "available", "native_export": "unsupported",
                    },
                    outputs=[
                        DerivativeOutput(
                            media_type="image", origin="derivative_waveform", mime_type="image/webp",
                            file_suffix=".webp", content_bytes=wave_bytes, width=960, height=240,
                            is_primary=True, sort_order=0,
                        ),
                        DerivativeOutput(
                            media_type="audio", origin="derivative_audio", mime_type="audio/wav",
                            file_suffix=".wav", content_bytes=clip, is_primary=False, sort_order=1,
                        ),
                    ],
                    tool_version="stdlib-wave",
                )
            except Exception as exc:
                return MediaInspectionResult(
                    metadata={"media_status": "invalid_or_unsupported"},
                    capabilities={
                        "cataloging": "available", "metadata": "invalid_or_unsupported",
                        "preview": "invalid_or_unsupported", "native_export": "unsupported",
                    },
                    warnings=[f"wav_fallback_failed: {exc}"],
                )
        return MediaInspectionResult(
            metadata={"media_status": "tool_missing"},
            capabilities={
                "cataloging": "available", "metadata": "tool_missing",
                "preview": "tool_missing", "native_export": "unsupported",
            },
            warnings=["FFmpeg/ffprobe not available for audio inspection."],
        )

    result = MediaInspectionResult(tool_version="ffmpeg")
    deadline = time.monotonic() + timeout

    def _remaining() -> float:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise DerivativeTimeout("Audio derivative budget exhausted")
        return rem

    meta, _ = _probe_with_ffprobe(ffprobe_exe, source, timeout=_remaining(), cancelled=cancelled)
    result.metadata = meta

    try:
        code, png_bytes, err = _run_bounded_tool(
            [
                ffmpeg_exe,
                "-nostdin",
                "-v", "error",
                "-protocol_whitelist", "file",
                "-i", str(source),
                "-filter_complex", "showwavespic=s=960x240:colors=#38bdf8",
                "-frames:v", "1",
                "-f", "image2pipe",
                "-vcodec", "png",
                "-",
            ],
            timeout=_remaining(),
            cancelled=cancelled,
        )
        if code == 0 and png_bytes:
            with Image.open(io.BytesIO(png_bytes), formats=["PNG"]) as img:
                bg = Image.new("RGB", img.size, (14, 18, 26))
                if img.mode == "RGBA":
                    bg.paste(img, mask=img.split()[3])
                else:
                    bg.paste(img.convert("RGB"))
                wave_bytes, ww, wh = _encode_clean_webp(bg, max_side=960)
            result.outputs.append(DerivativeOutput(
                media_type="image", origin="derivative_waveform", mime_type="image/webp",
                file_suffix=".webp", content_bytes=wave_bytes, width=ww, height=wh,
                is_primary=True, sort_order=0,
            ))
        else:
            result.warnings.append(err.decode("utf-8", errors="replace").strip()[:200] or "waveform_failed")
    except (DerivativeCancelled, DerivativeTimeout):
        raise
    except Exception as exc:
        result.warnings.append(f"waveform_failed: {exc}")

    fd, mp3_raw = tempfile.mkstemp(dir=scratch_dir, prefix="depot-audio-", suffix=".mp3")
    os.close(fd)
    mp3_path = Path(mp3_raw)
    try:
        code, _, err = _run_bounded_tool(
            [
                ffmpeg_exe,
                "-nostdin",
                "-v", "error",
                "-y",
                "-protocol_whitelist", "file",
                "-i", str(source),
                "-vn",
                "-map_metadata", "-1",
                "-t", str(PLAYBACK_SECONDS),
                "-c:a", "libmp3lame",
                "-b:a", "128k",
                str(mp3_path),
            ],
            timeout=_remaining(),
            cancelled=cancelled,
        )
        if code == 0 and mp3_path.is_file() and mp3_path.stat().st_size > 0:
            result.outputs.append(DerivativeOutput(
                media_type="audio", origin="derivative_audio", mime_type="audio/mpeg",
                file_suffix=".mp3", temp_path=mp3_path, is_primary=False, sort_order=1,
            ))
        else:
            mp3_path.unlink(missing_ok=True)
            result.warnings.append(err.decode("utf-8", errors="replace").strip()[:200] or "audio_transcode_failed")
    except BaseException:
        mp3_path.unlink(missing_ok=True)
        raise

    result.capabilities = {
        "cataloging": "available",
        "metadata": "available" if meta else "unsupported",
        "preview": "available" if result.outputs else "failed",
        "native_export": "unsupported",
    }
    return result


def _read_gltf_container(source: Path, extension: str) -> tuple[dict[str, Any], bytes | None]:
    size = source.stat().st_size
    if size > MAX_GLTF_BYTES:
        raise ValueError("glTF/GLB exceeds inspection byte limit")
    raw = source.read_bytes()
    if extension == "gltf":
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("glTF root must be a JSON object")
        return data, None
    if len(raw) < 12 or raw[:4] != b"glTF":
        raise ValueError("Invalid GLB magic header")
    version, declared_len = struct.unpack_from("<II", raw, 4)
    if version != 2 or declared_len > len(raw):
        raise ValueError("Unsupported or truncated GLB container")
    offset = 12
    doc: dict[str, Any] | None = None
    bin_chunk: bytes | None = None
    while offset + 8 <= declared_len:
        chunk_len, chunk_type = struct.unpack_from("<II", raw, offset)
        offset += 8
        if offset + chunk_len > declared_len:
            raise ValueError("Truncated GLB chunk")
        chunk_data = raw[offset : offset + chunk_len]
        offset += chunk_len
        if chunk_type == 0x4E4F534A:  # JSON
            doc = json.loads(chunk_data.decode("utf-8"))
        elif chunk_type == 0x004E4942 and bin_chunk is None:  # BIN
            bin_chunk = chunk_data
    if not isinstance(doc, dict):
        raise ValueError("GLB missing JSON chunk")
    return doc, bin_chunk


def _resolve_gltf_buffer(
    buffer_def: dict[str, Any],
    bin_chunk: bytes | None,
    relative_path: str,
    reader: ReadOnlyLibrary | None,
    external_flags: list[str],
    safe_locals: list[str],
) -> bytes | None:
    uri = buffer_def.get("uri")
    if uri is None:
        return bin_chunk
    if not isinstance(uri, str):
        return None
    if uri.startswith("data:"):
        comma = uri.find(";base64,")
        if comma < 0:
            return None
        try:
            return base64.b64decode(uri[comma + 8 :], validate=True)
        except ValueError:
            return None
    if "://" in uri or uri.startswith("/") or "\\" in uri or ":" in uri:
        external_flags.append(uri[:200])
        return None
    base_dir = PurePosixPath(relative_path).parent.as_posix()
    joined = posixpath.normpath(f"{base_dir}/{uri}" if base_dir and base_dir != "." else uri)
    if joined.startswith("/") or joined == ".." or joined.startswith("../"):
        external_flags.append(uri[:200])
        return None
    try:
        clean_rel = normalize_relative_path(joined)
    except PathSecurityError:
        external_flags.append(uri[:200])
        return None
    safe_locals.append(clean_rel)
    if reader is None:
        return None
    try:
        buf_path = reader.resolve_path(clean_rel)
        if buf_path.is_file() and buf_path.stat().st_size <= MAX_GLTF_BYTES:
            return buf_path.read_bytes()
    except (OSError, PathSecurityError):
        return None
    return None


def _extract_gltf_mesh(
    doc: dict[str, Any], buffers_data: list[bytes | None],
) -> tuple[list[list[float]], list[int]]:
    accessors = doc.get("accessors") or []
    buffer_views = doc.get("bufferViews") or []
    meshes = doc.get("meshes") or []
    vertices: list[list[float]] = []
    indices: list[int] = []

    def _read_accessor(idx: int) -> tuple[bytes, int, int, int, int, int] | None:
        if not (0 <= idx < len(accessors)):
            return None
        acc = accessors[idx]
        bv_idx = acc.get("bufferView")
        if bv_idx is None or not (0 <= bv_idx < len(buffer_views)):
            return None
        bv = buffer_views[bv_idx]
        buf_idx = bv.get("buffer", 0)
        if not (0 <= buf_idx < len(buffers_data)) or buffers_data[buf_idx] is None:
            return None
        blob = buffers_data[buf_idx]
        base = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
        count = int(acc.get("count", 0))
        stride = int(bv.get("byteStride") or 0)
        comp = int(acc.get("componentType", 0))
        return blob, base, count, stride, comp, len(blob)

    for mesh in meshes:
        for prim in mesh.get("primitives") or []:
            if len(vertices) >= MAX_GLTF_VERTS or len(indices) >= MAX_GLTF_TRIS * 3:
                break
            pos_idx = (prim.get("attributes") or {}).get("POSITION")
            if pos_idx is None:
                continue
            info = _read_accessor(int(pos_idx))
            if info is None:
                continue
            blob, base, count, stride, comp, blen = info
            if comp != 5126:  # FLOAT
                continue
            step = stride or 12
            vert_offset = len(vertices)
            prim_verts = min(count, MAX_GLTF_VERTS - len(vertices))
            for i in range(prim_verts):
                pos = base + i * step
                if pos + 12 > blen:
                    break
                x, y, z = struct.unpack_from("<fff", blob, pos)
                if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                    x = y = z = 0.0
                vertices.append([x, y, z])
            added = len(vertices) - vert_offset
            idx_acc = prim.get("indices")
            if idx_acc is not None:
                i_info = _read_accessor(int(idx_acc))
                if i_info is not None:
                    iblob, ibase, icount, istride, icomp, iblen = i_info
                    fmt_map = {5121: ("<B", 1), 5123: ("<H", 2), 5125: ("<I", 4)}
                    if icomp in fmt_map:
                        fmt, width = fmt_map[icomp]
                        istep = istride or width
                        raw_idx: list[int] = []
                        limit = min(icount, (MAX_GLTF_TRIS * 3) - len(indices))
                        for i in range(limit):
                            ipos = ibase + i * istep
                            if ipos + width > iblen:
                                break
                            val = struct.unpack_from(fmt, iblob, ipos)[0]
                            if val < added:
                                raw_idx.append(vert_offset + val)
                        for i in range(0, len(raw_idx) - 2, 3):
                            indices.extend(raw_idx[i : i + 3])
            else:
                for i in range(0, added - 2, 3):
                    if len(indices) >= MAX_GLTF_TRIS * 3:
                        break
                    indices.extend((vert_offset + i, vert_offset + i + 1, vert_offset + i + 2))

    # Center and normalize vertices to unit sphere for predictable viewer framing
    if vertices:
        mins = [min(v[a] for v in vertices) for a in range(3)]
        maxs = [max(v[a] for v in vertices) for a in range(3)]
        center = [(mins[a] + maxs[a]) * 0.5 for a in range(3)]
        radius = max(
            math.sqrt(sum((v[a] - center[a]) ** 2 for a in range(3))) for v in vertices
        ) or 1.0
        vertices = [
            [round((v[a] - center[a]) / radius, 5) for a in range(3)]
            for v in vertices
        ]
    return vertices, indices


def _render_mesh_thumbnail(vertices: list[list[float]], indices: list[int]) -> bytes:
    width, height = 768, 576
    img = Image.new("RGB", (width, height), (14, 18, 26))
    draw = ImageDraw.Draw(img)
    yaw, pitch = 0.65, 0.42
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    scale = min(width, height) * 0.36
    projected: list[tuple[float, float, float]] = []
    rotated: list[tuple[float, float, float]] = []
    for x, y, z in vertices:
        rx = x * cy - z * sy
        rz = x * sy + z * cy
        ry = y * cp - rz * sp
        rz2 = y * sp + rz * cp
        rotated.append((rx, ry, rz2))
        persp = 3.0 / max(1.0, 3.0 - rz2)
        projected.append((width * 0.5 + rx * scale * persp, height * 0.5 - ry * scale * persp, rz2))

    light = (0.45, 0.72, 0.53)
    tris: list[tuple[float, int, int, int]] = []
    for i in range(0, len(indices) - 2, 3):
        a, b, c = indices[i], indices[i + 1], indices[i + 2]
        depth = (projected[a][2] + projected[b][2] + projected[c][2]) / 3.0
        tris.append((depth, a, b, c))
    tris.sort(key=lambda t: t[0])

    for _, a, b, c in tris:
        va, vb, vc = rotated[a], rotated[b], rotated[c]
        ux, uy, uz = vb[0] - va[0], vb[1] - va[1], vb[2] - va[2]
        vx, vy, vz = vc[0] - va[0], vc[1] - va[1], vc[2] - va[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        nlen = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        ndotl = max(0.15, abs((nx * light[0] + ny * light[1] + nz * light[2]) / nlen))
        fill = (int(42 + 120 * ndotl), int(92 + 115 * ndotl), int(128 + 110 * ndotl))
        pts = [(projected[a][0], projected[a][1]), (projected[b][0], projected[b][1]), (projected[c][0], projected[c][1])]
        draw.polygon(pts, fill=fill, outline=(200, 232, 250))

    raw, _, _ = _encode_clean_webp(img, max_side=768)
    return raw


def _inspect_gltf(
    source: Path, extension: str, relative_path: str, reader: ReadOnlyLibrary | None,
) -> MediaInspectionResult:
    try:
        doc, bin_chunk = _read_gltf_container(source, extension)
    except Exception as exc:
        return MediaInspectionResult(
            metadata={"media_status": "invalid_or_unsupported"},
            capabilities={
                "cataloging": "available", "metadata": "invalid_or_unsupported",
                "preview": "invalid_or_unsupported", "native_export": "unsupported",
            },
            warnings=[f"gltf_parse_failed: {exc}"],
        )

    asset_info = doc.get("asset") or {}
    external_flags: list[str] = []
    safe_locals: list[str] = []

    for img_def in (doc.get("images") or []):
        if isinstance(img_def, dict) and isinstance(img_def.get("uri"), str):
            uri = img_def["uri"]
            if not uri.startswith("data:"):
                if "://" in uri or uri.startswith("/") or "\\" in uri or ":" in uri or ".." in uri.split("/"):
                    external_flags.append(uri[:200])
                else:
                    safe_locals.append(uri[:200])

    buffers_data = [
        _resolve_gltf_buffer(b, bin_chunk, relative_path, reader, external_flags, safe_locals)
        if isinstance(b, dict) else None
        for b in (doc.get("buffers") or [])
    ]
    vertices, indices = _extract_gltf_mesh(doc, buffers_data)
    meta: dict[str, Any] = {
        "gltf_version": str(asset_info.get("version") or "2.0")[:32],
        "generator": str(asset_info.get("generator"))[:120] if asset_info.get("generator") else None,
        "mesh_count": len(doc.get("meshes") or []),
        "node_count": len(doc.get("nodes") or []),
        "material_count": len(doc.get("materials") or []),
        "animation_count": len(doc.get("animations") or []),
        "texture_count": len(doc.get("textures") or []),
        "vertex_count": len(vertices),
        "triangle_count": len(indices) // 3,
        "has_external_resources": bool(external_flags),
        "external_or_unsafe_resources": sorted(set(external_flags))[:20],
        "safe_local_resources": sorted(set(safe_locals))[:20],
    }
    outputs: list[DerivativeOutput] = []
    warnings: list[str] = []
    if external_flags:
        warnings.append("External or unsafe glTF/GLB URIs were flagged and not fetched.")
    if vertices and indices:
        outputs.append(DerivativeOutput(
            media_type="image", origin="derivative_model_thumb", mime_type="image/webp",
            file_suffix=".webp", content_bytes=_render_mesh_thumbnail(vertices, indices),
            width=768, height=576, is_primary=True, sort_order=0,
        ))
        mesh_payload = json.dumps({
            "vertices": vertices,
            "indices": indices,
            "mesh_count": meta["mesh_count"],
            "material_count": meta["material_count"],
        }, separators=(",", ":")).encode("utf-8")
        outputs.append(DerivativeOutput(
            media_type="model", origin="derivative_model_mesh", mime_type="application/json",
            file_suffix=".json", content_bytes=mesh_payload, is_primary=False, sort_order=1,
        ))
    return MediaInspectionResult(
        metadata=meta,
        capabilities={
            "cataloging": "available",
            "metadata": "available",
            "preview": "available" if outputs else "unsupported",
            "native_export": "unsupported",
        },
        outputs=outputs,
        warnings=warnings,
        tool_version="python-gltf",
    )


def _inspect_blender(
    source: Path, scratch_dir: Path, *, timeout: float, cancelled: Callable[[], bool],
) -> MediaInspectionResult:
    settings = get_settings()
    if not settings.blender_render_enabled:
        return MediaInspectionResult(
            metadata={"media_status": "opt_in_disabled"},
            capabilities={
                "cataloging": "available", "metadata": "unsupported",
                "preview": "unsupported", "native_export": "unsupported",
            },
        )
    blender_exe = settings.resolved_blender_path
    if not blender_exe:
        return MediaInspectionResult(
            metadata={"media_status": "tool_missing"},
            capabilities={
                "cataloging": "available", "metadata": "tool_missing",
                "preview": "tool_missing", "native_export": "unsupported",
            },
            warnings=["Blender executable not found."],
        )
    script_fd, script_raw = tempfile.mkstemp(dir=scratch_dir, prefix="depot-blender-", suffix=".py")
    os.close(script_fd)
    script_path = Path(script_raw)
    out_fd, out_raw = tempfile.mkstemp(dir=scratch_dir, prefix="depot-blender-", suffix=".png")
    os.close(out_fd)
    out_png = Path(out_raw)
    script_path.write_text(
        "import sys, bpy\n"
        "argv = sys.argv[sys.argv.index('--') + 1:]\n"
        "src, dst = argv[0], argv[1]\n"
        "bpy.ops.wm.open_mainfile(filepath=src, load_ui=False, use_scripts=False)\n"
        "scene = bpy.context.scene\n"
        "if scene.camera is None:\n"
        "    bpy.ops.object.camera_add(location=(5.0, -5.0, 4.0))\n"
        "    scene.camera = bpy.context.active_object\n"
        "    scene.camera.rotation_euler = (1.0, 0.0, 0.785)\n"
        "scene.render.resolution_x = 320\n"
        "scene.render.resolution_y = 240\n"
        "scene.render.resolution_percentage = 100\n"
        "scene.render.image_settings.file_format = 'PNG'\n"
        "scene.render.filepath = dst\n"
        "bpy.ops.render.render(write_still=True)\n",
        encoding="utf-8",
    )
    safe_env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "BLENDER_USER_SCRIPTS", "PYTHONSTARTUP"}}
    try:
        code, _, err = _run_bounded_tool(
            [
                blender_exe,
                "--background",
                "--factory-startup",
                "--disable-autoexec",
                "--python-exit-code", "1",
                "--python", str(script_path),
                "--", str(source), str(out_png),
            ],
            timeout=timeout,
            cancelled=cancelled,
            env=safe_env,
        )
        if code != 0 or not out_png.is_file() or out_png.stat().st_size == 0:
            return MediaInspectionResult(
                metadata={"media_status": "failed"},
                capabilities={
                    "cataloging": "available", "metadata": "unsupported",
                    "preview": "failed", "native_export": "unsupported",
                },
                warnings=[err.decode("utf-8", errors="replace").strip()[:200] or "blender_render_failed"],
                tool_version="blender",
            )
        with Image.open(out_png, formats=["PNG"]) as img:
            webp_bytes, w, h = _encode_clean_webp(img, max_side=640)
        return MediaInspectionResult(
            metadata={"width": w, "height": h, "blender_isolated": True},
            capabilities={
                "cataloging": "available", "metadata": "available",
                "preview": "available", "native_export": "unsupported",
            },
            outputs=[DerivativeOutput(
                media_type="image", origin="derivative_blender", mime_type="image/webp",
                file_suffix=".webp", content_bytes=webp_bytes, width=w, height=h,
                is_primary=True, sort_order=0,
            )],
            tool_version="blender",
        )
    finally:
        script_path.unlink(missing_ok=True)
        out_png.unlink(missing_ok=True)


def _decode_rgbe_hdr(source: Path) -> tuple[Image.Image, int, int]:
    """Bounded pure-Python Radiance RGBE (.hdr) decoder with Reinhard tone-mapping."""
    raw = source.read_bytes()
    if not raw.startswith(b"#?RADIANCE") and not raw.startswith(b"#?RGBE"):
        raise ValueError("Invalid Radiance HDR header")
    sep = raw.find(b"\n\n")
    if sep < 0:
        raise ValueError("HDR missing resolution line")
    pos = sep + 2
    res_end = raw.find(b"\n", pos)
    if res_end < 0:
        raise ValueError("HDR truncated resolution line")
    res_line = raw[pos:res_end].decode("ascii", errors="replace").strip()
    pos = res_end + 1
    match = re.match(r"^-Y\s+(\d+)\s+\+X\s+(\d+)$", res_line)
    if not match:
        raise ValueError("Unsupported HDR orientation")
    height, width = int(match.group(1)), int(match.group(2))
    if width <= 0 or height <= 0 or width * height > MAX_HDR_PIXELS:
        raise ValueError("HDR exceeds pixel bounds")

    rgb_bytes = bytearray(width * height * 3)
    inv_gamma = 1.0 / 2.2
    for y in range(height):
        if width < 8 or width > 0x7FFF or pos + 4 > len(raw) or raw[pos] != 2 or raw[pos + 1] != 2 or (raw[pos + 2] & 0x80):
            # Uncompressed flat RGBE scanline
            need = width * 4
            if pos + need > len(raw):
                raise ValueError("Truncated HDR scanline")
            scan = raw[pos : pos + need]
            pos += need
            rgbe = [scan[i * 4 : i * 4 + 4] for i in range(width)]
        else:
            decl_w = (raw[pos + 2] << 8) | raw[pos + 3]
            if decl_w != width:
                raise ValueError("HDR scanline width mismatch")
            pos += 4
            channels = [bytearray(), bytearray(), bytearray(), bytearray()]
            for ch in range(4):
                col = channels[ch]
                while len(col) < width:
                    if pos >= len(raw):
                        raise ValueError("Truncated HDR RLE data")
                    cnt = raw[pos]
                    pos += 1
                    if cnt > 128:
                        run = cnt - 128
                        if pos >= len(raw) or len(col) + run > width:
                            raise ValueError("Invalid HDR RLE run")
                        col.extend([raw[pos]] * run)
                        pos += 1
                    else:
                        if cnt == 0 or pos + cnt > len(raw) or len(col) + cnt > width:
                            raise ValueError("Invalid HDR RLE literal")
                        col.extend(raw[pos : pos + cnt])
                        pos += cnt
            rgbe = [bytes((channels[0][x], channels[1][x], channels[2][x], channels[3][x])) for x in range(width)]
        row_base = y * width * 3
        for x, pixel in enumerate(rgbe):
            e = pixel[3]
            if e == 0:
                continue
            scale = math.ldexp(1.0, e - (128 + 8))
            for c_idx in range(3):
                lin = pixel[c_idx] * scale
                mapped = lin / (1.0 + lin)
                rgb_bytes[row_base + x * 3 + c_idx] = min(255, max(0, int((mapped ** inv_gamma) * 255.0 + 0.5)))
    return Image.frombytes("RGB", (width, height), bytes(rgb_bytes)), width, height


def _inspect_texture(
    source: Path, extension: str, *, timeout: float, cancelled: Callable[[], bool],
) -> MediaInspectionResult:
    map_role = detect_texture_map_role(source.name)
    meta: dict[str, Any] = {}
    if map_role:
        meta["map_role"] = map_role
    if extension == "hdr":
        try:
            img, w, h = _decode_rgbe_hdr(source)
            meta.update(width=w, height=h, dynamic_range="hdr")
            webp_bytes, pw, ph = _encode_clean_webp(img, max_side=960)
            return MediaInspectionResult(
                metadata=meta,
                capabilities={
                    "cataloging": "available", "metadata": "available",
                    "preview": "available", "native_export": "unsupported",
                },
                outputs=[DerivativeOutput(
                    media_type="image", origin="derivative_hdri", mime_type="image/webp",
                    file_suffix=".webp", content_bytes=webp_bytes, width=pw, height=ph,
                    is_primary=True, sort_order=0,
                )],
                tool_version="python-rgbe",
            )
        except Exception as exc:
            return MediaInspectionResult(
                metadata={**meta, "media_status": "invalid_or_unsupported"},
                capabilities={
                    "cataloging": "available", "metadata": "invalid_or_unsupported",
                    "preview": "invalid_or_unsupported", "native_export": "unsupported",
                },
                warnings=[f"hdr_decode_failed: {exc}"],
            )
    if extension == "exr":
        ffmpeg_exe = get_settings().resolved_ffmpeg_path
        if not ffmpeg_exe:
            return MediaInspectionResult(
                metadata={**meta, "media_status": "tool_missing"},
                capabilities={
                    "cataloging": "available", "metadata": "tool_missing",
                    "preview": "tool_missing", "native_export": "unsupported",
                },
            )
        try:
            img = _extract_video_frame(ffmpeg_exe, source, 0.0, timeout=timeout, cancelled=cancelled)
            meta.update(width=img.width, height=img.height, dynamic_range="hdr")
            webp_bytes, pw, ph = _encode_clean_webp(img, max_side=960)
            return MediaInspectionResult(
                metadata=meta,
                capabilities={
                    "cataloging": "available", "metadata": "available",
                    "preview": "available", "native_export": "unsupported",
                },
                outputs=[DerivativeOutput(
                    media_type="image", origin="derivative_hdri", mime_type="image/webp",
                    file_suffix=".webp", content_bytes=webp_bytes, width=pw, height=ph,
                    is_primary=True, sort_order=0,
                )],
                tool_version="ffmpeg",
            )
        except (DerivativeCancelled, DerivativeTimeout):
            raise
        except Exception as exc:
            return MediaInspectionResult(
                metadata={**meta, "media_status": "failed"},
                capabilities={
                    "cataloging": "available", "metadata": "failed",
                    "preview": "failed", "native_export": "unsupported",
                },
                warnings=[f"exr_failed: {exc}"],
            )
    # TGA / DDS via Pillow
    if not get_settings().optional_decoders_enabled:
        return MediaInspectionResult(
            metadata={**meta, "media_status": "decoder_unavailable"},
            capabilities={
                "cataloging": "available", "metadata": "decoder_unavailable",
                "preview": "decoder_unavailable", "native_export": "unsupported",
            },
        )
    try:
        Image.MAX_IMAGE_PIXELS = get_settings().max_image_pixels
        with Image.open(source, formats=[extension.upper()]) as img:
            meta.update(width=img.width, height=img.height, color_mode=img.mode)
            webp_bytes, pw, ph = _encode_clean_webp(img, max_side=960)
        return MediaInspectionResult(
            metadata=meta,
            capabilities={
                "cataloging": "available", "metadata": "available",
                "preview": "available", "native_export": "unsupported",
            },
            outputs=[DerivativeOutput(
                media_type="image", origin="derivative_texture", mime_type="image/webp",
                file_suffix=".webp", content_bytes=webp_bytes, width=pw, height=ph,
                is_primary=True, sort_order=0,
            )],
            tool_version="pillow",
        )
    except Image.DecompressionBombError:
        return MediaInspectionResult(
            metadata={**meta, "media_status": "input_limit"},
            capabilities={
                "cataloging": "available", "metadata": "input_limit",
                "preview": "input_limit", "native_export": "unsupported",
            },
        )
    except _IMAGE_ERRORS as exc:
        return MediaInspectionResult(
            metadata={**meta, "media_status": "invalid_or_unsupported"},
            capabilities={
                "cataloging": "available", "metadata": "invalid_or_unsupported",
                "preview": "invalid_or_unsupported", "native_export": "unsupported",
            },
            warnings=[f"texture_decode_failed: {exc}"],
        )


def _inspect_font(source: Path) -> MediaInspectionResult:
    if not get_settings().optional_decoders_enabled:
        return MediaInspectionResult(
            metadata={"media_status": "decoder_unavailable"},
            capabilities={
                "cataloging": "available", "metadata": "decoder_unavailable",
                "preview": "decoder_unavailable", "native_export": "unsupported",
            },
        )
    if source.stat().st_size > MAX_FONT_BYTES:
        return MediaInspectionResult(
            metadata={"media_status": "input_limit"},
            capabilities={
                "cataloging": "available", "metadata": "input_limit",
                "preview": "input_limit", "native_export": "unsupported",
            },
        )
    try:
        title_font = _load_verified_font(source, 44)
        body_font = ImageFont.truetype(str(source), size=30)
        small_font = ImageFont.truetype(str(source), size=20)
        family, style = title_font.getname()
    except OSError as exc:
        return MediaInspectionResult(
            metadata={"media_status": "invalid_or_unsupported"},
            capabilities={
                "cataloging": "available", "metadata": "invalid_or_unsupported",
                "preview": "invalid_or_unsupported", "native_export": "unsupported",
            },
            warnings=[f"font_decode_failed: {exc}"],
        )
    metadata: dict[str, Any] = {"font_family": str(family)[:120], "font_style": str(style)[:64]}
    try:
        axes = title_font.get_variation_axes()
    except (AttributeError, OSError):
        axes = []
    if axes:
        metadata["font_axes"] = [
            {"name": axis["name"].decode("utf-8", errors="replace")[:80],
             "minimum": axis["minimum"], "default": axis["default"], "maximum": axis["maximum"]}
            for axis in axes[:32]
        ]
    img = Image.new("RGB", (960, 540), (14, 18, 26))
    draw = ImageDraw.Draw(img)
    label_font = ImageFont.load_default()
    draw.text((40, 28), f"{family} — {style}" if style else str(family), font=label_font, fill=(148, 163, 184))
    draw.text((40, 74), "Aa Bb Cc Dd Ee Ff Gg", font=title_font, fill=(241, 245, 249))
    draw.text((40, 152), "The quick brown fox jumps", font=body_font, fill=(226, 232, 240))
    draw.text((40, 210), "ABCDEFGHIJKLMNOPQRSTUVWXYZ", font=body_font, fill=(56, 189, 248))
    draw.text((40, 268), "abcdefghijklmnopqrstuvwxyz", font=body_font, fill=(203, 213, 225))
    draw.text((40, 330), "0123456789  !@#$%^&*()-_=+", font=body_font, fill=(167, 139, 250))
    draw.text((40, 410), "Sample specimen rendered locally — read-only source", font=small_font, fill=(148, 163, 184))
    webp_bytes, pw, ph = _encode_clean_webp(img, max_side=960)
    return MediaInspectionResult(
        metadata=metadata,
        capabilities={
            "cataloging": "available", "metadata": "available",
            "preview": "available", "native_export": "unsupported",
        },
        outputs=[DerivativeOutput(
            media_type="image", origin="derivative_font", mime_type="image/webp",
            file_suffix=".webp", content_bytes=webp_bytes, width=pw, height=ph,
            is_primary=True, sort_order=0,
        )],
        tool_version="pillow-freetype",
    )


def _load_verified_font(source: Path, size: int):
    with source.open("rb") as stream:
        classification = classify_file(source.name, stream.read(32))
    if classification.format not in FONT_FORMATS or classification.confidence != "high":
        raise OSError("Unverified font header")
    return ImageFont.truetype(str(source), size=size)


def render_font_sample(source: Path, sample: str) -> bytes:
    if not get_settings().optional_decoders_enabled:
        raise ValueError("The optional font decoder is unavailable.")
    if source.stat().st_size > MAX_FONT_BYTES:
        raise ValueError("Font exceeds the preview size limit.")
    content = sample.splitlines()
    if not content or len(content) > 4 or any(not line.isprintable() for line in content):
        raise ValueError("Use up to four lines of printable sample text.")
    font = _load_verified_font(source, 42)
    image = Image.new("RGB", (960, 312), (14, 18, 26))
    draw = ImageDraw.Draw(image)
    for index, line in enumerate(content):
        while line and draw.textlength(line, font=font) > 880:
            line = line[:-1]
        draw.text((40, 20 + 70 * index), line, font=font, fill=(241, 245, 249))
    return _encode_clean_webp(image, max_side=960)[0]


def _inspect_psd(source: Path) -> MediaInspectionResult:
    if not get_settings().optional_decoders_enabled:
        return MediaInspectionResult(
            metadata={"media_status": "decoder_unavailable"},
            capabilities={
                "cataloging": "available", "metadata": "decoder_unavailable",
                "preview": "decoder_unavailable", "native_export": "unsupported",
            },
        )
    try:
        Image.MAX_IMAGE_PIXELS = get_settings().max_image_pixels
        with Image.open(source, formats=["PSD"]) as img:
            layers = getattr(img, "layers", None)
            layer_count = len(layers) if isinstance(layers, (list, tuple)) else None
            meta: dict[str, Any] = {"width": img.width, "height": img.height, "color_mode": img.mode}
            if layer_count is not None:
                meta["layer_count"] = layer_count
            webp_bytes, pw, ph = _encode_clean_webp(img, max_side=960)
        return MediaInspectionResult(
            metadata=meta,
            capabilities={
                "cataloging": "available", "metadata": "available",
                "preview": "available", "native_export": "unsupported",
            },
            outputs=[DerivativeOutput(
                media_type="image", origin="derivative_design", mime_type="image/webp",
                file_suffix=".webp", content_bytes=webp_bytes, width=pw, height=ph,
                is_primary=True, sort_order=0,
            )],
            tool_version="pillow-psd",
        )
    except Image.DecompressionBombError:
        return MediaInspectionResult(
            metadata={"media_status": "input_limit"},
            capabilities={
                "cataloging": "available", "metadata": "input_limit",
                "preview": "input_limit", "native_export": "unsupported",
            },
        )
    except _IMAGE_ERRORS as exc:
        return MediaInspectionResult(
            metadata={"media_status": "invalid_or_unsupported"},
            capabilities={
                "cataloging": "available", "metadata": "invalid_or_unsupported",
                "preview": "invalid_or_unsupported", "native_export": "unsupported",
            },
            warnings=[f"psd_decode_failed: {exc}"],
        )


def _parse_svg_color(raw: str | None, default: tuple[int, int, int] = (56, 189, 248)) -> tuple[int, int, int] | None:
    if not raw or raw.strip().lower() == "none":
        return None
    val = raw.strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", val):
        return (int(val[1:3], 16), int(val[3:5], 16), int(val[5:7], 16))
    if re.fullmatch(r"#[0-9a-fA-F]{3}", val):
        return (int(val[1] * 2, 16), int(val[2] * 2, 16), int(val[3] * 2, 16))
    named = {
        "red": (239, 68, 68), "green": (16, 185, 129), "blue": (59, 130, 246),
        "white": (248, 250, 252), "black": (15, 23, 42), "yellow": (234, 179, 8),
        "orange": (249, 115, 22), "teal": (20, 184, 166), "gray": (148, 163, 184),
        "grey": (148, 163, 184), "purple": (168, 85, 247), "cyan": (6, 182, 212),
    }
    return named.get(val.lower(), default)


_SVG_BLOCKED_TAGS = frozenset({
    "script", "foreignobject", "iframe", "embed", "object", "applet",
    "audio", "video", "animate", "set", "animatetransform", "animatemotion",
})
_SVG_SHAPE_TAGS = frozenset({
    "rect", "circle", "ellipse", "line", "polygon", "polyline", "path", "text",
})
_SVG_EXTERNAL_URL_RE = re.compile(r"(?:javascript:|vbscript:|data:text/html|https?://|//)", re.IGNORECASE)
_SVG_CSS_URL_RE = re.compile(r"url\(\s*['\"]?\s*(?!#)[^)]+\)", re.IGNORECASE)


def sanitize_svg_bytes(source: Path) -> tuple[bytes, int, int, dict[str, Any], bool]:
    """Parse and strictly sanitize an SVG file for safe native vector preview rendering.

    Preserves full vector fidelity (<path>, <g>, <text>, gradients, internal #id refs)
    while stripping all active/scripting elements, event handlers, and external URLs.
    """
    if source.stat().st_size > MAX_SVG_BYTES:
        raise ValueError("SVG exceeds size limit")
    raw = source.read_bytes()
    text = raw.decode("utf-8-sig")
    if "\x00" in text or "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise ValueError("SVG declarations are not supported")
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    root = ET.fromstring(text)

    def _local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].lower()

    if _local(root.tag) != "svg":
        raise ValueError("Root element is not <svg>")

    stripped: set[str] = set()
    active_found = False

    def _clean_attrs(elem: ET.Element) -> None:
        nonlocal active_found
        for attr, val in list(elem.attrib.items()):
            aname = _local(attr)
            if aname.startswith("on"):
                stripped.add(aname)
                active_found = True
                del elem.attrib[attr]
                continue
            if not isinstance(val, str):
                continue
            if _SVG_EXTERNAL_URL_RE.search(val):
                if aname in {"href", "src", "style", "fill", "stroke", "filter", "clip-path", "mask"} or attr.endswith("}href"):
                    stripped.add(f"external_{aname}")
                    active_found = True
                    del elem.attrib[attr]
                    continue
            if aname == "style" and _SVG_CSS_URL_RE.search(val):
                stripped.add("external_style")
                active_found = True
                elem.attrib[attr] = _SVG_CSS_URL_RE.sub("none", val)

    def _sanitize(elem: ET.Element) -> None:
        nonlocal active_found
        for child in list(elem):
            tag = _local(child.tag)
            if tag in _SVG_BLOCKED_TAGS:
                stripped.add(tag)
                active_found = True
                elem.remove(child)
                continue
            if tag == "style" and child.text and (_SVG_EXTERNAL_URL_RE.search(child.text) or "@import" in child.text.lower()):
                stripped.add("external_style")
                active_found = True
                elem.remove(child)
                continue
            _clean_attrs(child)
            _sanitize(child)

    _clean_attrs(root)
    _sanitize(root)

    view_box = root.attrib.get("viewBox") or root.attrib.get("viewbox")
    vw, vh = 512.0, 512.0
    if view_box:
        parts = re.split(r"[\s,]+", view_box.strip())
        if len(parts) == 4:
            try:
                vw, vh = max(1.0, float(parts[2])), max(1.0, float(parts[3]))
            except ValueError:
                pass
    else:
        parsed_w, parsed_h = None, None
        for key in ("width", "height"):
            raw_dim = re.match(r"^\s*(\d+(?:\.\d+)?)", root.attrib.get(key, ""))
            if raw_dim:
                val = max(1.0, float(raw_dim.group(1)))
                if key == "width":
                    parsed_w = val
                else:
                    parsed_h = val
        if parsed_w is not None:
            vw = parsed_w
        if parsed_h is not None:
            vh = parsed_h
        if "viewBox" not in root.attrib and "viewbox" not in root.attrib:
            root.attrib["viewBox"] = f"0 0 {vw:g} {vh:g}"

    shape_count = sum(1 for elem in root.iter() if _local(elem.tag) in _SVG_SHAPE_TAGS)
    sanitized_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=False)
    meta = {
        "width": round(vw, 2),
        "height": round(vh, 2),
        "view_box": root.attrib.get("viewBox") or root.attrib.get("viewbox"),
        "shape_count": shape_count,
        "has_active_content": active_found,
        "stripped_active_elements": sorted(stripped),
    }
    return sanitized_bytes, max(1, int(round(vw))), max(1, int(round(vh))), meta, active_found


def extract_video_poster_webp(source: Path, *, timeout: float = 3.5) -> tuple[bytes, int, int] | None:
    """Fast single-frame WebP poster extraction for scan-time video thumbnails using ffmpeg."""
    ffmpeg_exe = get_settings().resolved_ffmpeg_path
    if not ffmpeg_exe:
        return None
    for ts in ("0.5", "0"):
        try:
            code, out, _ = _run_bounded_tool(
                [
                    ffmpeg_exe,
                    "-nostdin",
                    "-v", "error",
                    "-protocol_whitelist", "file",
                    "-ss", ts,
                    "-i", str(source),
                    "-frames:v", "1",
                    "-vf", "scale='min(640,iw)':-2",
                    "-f", "image2pipe",
                    "-vcodec", "png",
                    "-",
                ],
                timeout=timeout,
            )
            if code == 0 and out:
                with Image.open(io.BytesIO(out), formats=["PNG"]) as img:
                    return _encode_clean_webp(img, max_side=640)
        except Exception:
            continue
    return None


def _inspect_svg(source: Path) -> MediaInspectionResult:
    if source.stat().st_size > MAX_SVG_BYTES:
        return MediaInspectionResult(
            metadata={"media_status": "input_limit"},
            capabilities={
                "cataloging": "available", "metadata": "input_limit",
                "preview": "input_limit", "native_export": "unsupported",
            },
        )
    try:
        sanitized_bytes, pw, ph, meta, active_found = sanitize_svg_bytes(source)
    except (UnicodeError, ET.ParseError, ValueError, OSError) as exc:
        return MediaInspectionResult(
            metadata={"media_status": "invalid_or_unsupported"},
            capabilities={
                "cataloging": "available", "metadata": "invalid_or_unsupported",
                "preview": "invalid_or_unsupported", "native_export": "unsupported",
            },
            warnings=[f"svg_parse_failed: {exc}"],
        )

    return MediaInspectionResult(
        metadata=meta,
        capabilities={
            "cataloging": "available", "metadata": "available",
            "preview": "available", "native_export": "unsupported",
        },
        outputs=[DerivativeOutput(
            media_type="image", origin="derivative_vector", mime_type="image/svg+xml",
            file_suffix=".svg", content_bytes=sanitized_bytes, width=pw, height=ph,
            is_primary=True, sort_order=0,
        )],
        warnings=["Active or external SVG content was stripped during safe preview."] if active_found else [],
        tool_version="python-svg-safe",
    )


def _render_document_card(title: str, subtitle: str, excerpt: str, *, badge: str = "DOC") -> bytes:
    img = Image.new("RGB", (800, 560), (20, 26, 38))
    draw = ImageDraw.Draw(img)
    draw.rectangle([28, 28, 772, 532], fill=(28, 35, 50), outline=(56, 72, 98), width=2)
    draw.rectangle([52, 52, 132, 82], fill=(56, 189, 248))
    font = ImageFont.load_default()
    draw.text((64, 61), badge[:8], font=font, fill=(14, 18, 26))
    draw.text((148, 61), subtitle[:72], font=font, fill=(148, 163, 184))
    draw.text((52, 108), title[:80], font=font, fill=(241, 245, 249))
    draw.line([(52, 134), (748, 134)], fill=(56, 72, 98), width=1)
    y = 156
    for raw_line in excerpt.splitlines():
        line = raw_line.strip()
        while line and y < 508:
            draw.text((52, y), line[:96], font=font, fill=(203, 213, 225))
            line = line[96:]
            y += 20
        if not raw_line.strip():
            y += 10
        if y >= 508:
            break
    data, _, _ = _encode_clean_webp(img, max_side=800)
    return data


def _safe_xml_text(raw: bytes) -> ET.Element:
    text = raw.decode("utf-8-sig", errors="replace")
    if "\x00" in text or "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise ValueError("XML declarations are not supported")
    return ET.fromstring(text)


def _inspect_ooxml(source: Path, extension: str) -> MediaInspectionResult:
    meta: dict[str, Any] = {}
    outputs: list[DerivativeOutput] = []
    warnings: list[str] = []
    try:
        with ZipFile(source, "r") as zf:
            names = zf.namelist()[:2048]
            has_macros = any("vbaproject.bin" in n.lower() for n in names)
            meta["has_macros"] = has_macros
            if has_macros:
                warnings.append("Document contains VBA macros; macros were not executed.")

            def _read_entry(entry_name: str) -> bytes:
                info = zf.getinfo(entry_name)
                if info.file_size > MAX_OOXML_ENTRY_BYTES:
                    raise ValueError("OOXML member exceeds limit")
                return zf.read(info)

            if "docProps/core.xml" in names:
                core = _safe_xml_text(_read_entry("docProps/core.xml"))
                for elem in core.iter():
                    if elem.tag.endswith("}title") and elem.text and elem.text.strip():
                        meta["title"] = elem.text.strip()[:200]
                        break

            excerpt_parts: list[str] = []
            if extension in {"pptx", "potx"}:
                slides = sorted(n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
                meta["slide_count"] = len(slides)
                for sname in slides[:12]:
                    try:
                        root = _safe_xml_text(_read_entry(sname))
                        texts = [el.text.strip() for el in root.iter() if el.tag.endswith("}t") and el.text and el.text.strip()]
                        if texts:
                            excerpt_parts.append(" ".join(texts))
                    except Exception:
                        continue
            elif extension == "docx" and "word/document.xml" in names:
                root = _safe_xml_text(_read_entry("word/document.xml"))
                paragraphs = [el for el in root.iter() if el.tag.endswith("}p")]
                meta["paragraph_count"] = len(paragraphs)
                for p in paragraphs[:120]:
                    texts = [el.text.strip() for el in p.iter() if el.tag.endswith("}t") and el.text and el.text.strip()]
                    if texts:
                        excerpt_parts.append(" ".join(texts))

            excerpt = "\n".join(excerpt_parts)[:MAX_EXCERPT_CHARS]
            if excerpt:
                meta["text_excerpt"] = excerpt

            thumb_name = next((n for n in names if n.lower().startswith("docprops/thumbnail.")), None)
            if thumb_name and get_settings().optional_decoders_enabled:
                try:
                    with Image.open(io.BytesIO(_read_entry(thumb_name))) as timg:
                        wb, tw, th = _encode_clean_webp(timg, max_side=800)
                        outputs.append(DerivativeOutput(
                            media_type="image", origin="derivative_document", mime_type="image/webp",
                            file_suffix=".webp", content_bytes=wb, width=tw, height=th,
                            is_primary=True, sort_order=0,
                        ))
                except _IMAGE_ERRORS:
                    pass
            if not outputs:
                subtitle = (
                    f"{meta.get('slide_count', 0)} slide(s)" if extension in {"pptx", "potx"}
                    else f"{meta.get('paragraph_count', 0)} paragraph(s)"
                )
                if has_macros:
                    subtitle += " · macros flagged"
                card = _render_document_card(
                    str(meta.get("title") or source.stem), subtitle, excerpt or "(No extractable text)",
                    badge=extension.upper(),
                )
                outputs.append(DerivativeOutput(
                    media_type="image", origin="derivative_document", mime_type="image/webp",
                    file_suffix=".webp", content_bytes=card, width=800, height=560,
                    is_primary=True, sort_order=0,
                ))
    except (BadZipFile, OSError, ValueError) as exc:
        return MediaInspectionResult(
            metadata={"media_status": "invalid_or_unsupported"},
            capabilities={
                "cataloging": "available", "metadata": "invalid_or_unsupported",
                "preview": "invalid_or_unsupported", "native_export": "unsupported",
            },
            warnings=[f"ooxml_failed: {exc}"],
        )
    return MediaInspectionResult(
        metadata=meta,
        capabilities={
            "cataloging": "available", "metadata": "available",
            "preview": "available" if outputs else "unsupported", "native_export": "unsupported",
        },
        outputs=outputs,
        warnings=warnings,
        tool_version="python-ooxml",
    )


def _inspect_pdf(source: Path) -> MediaInspectionResult:
    if source.stat().st_size > MAX_PDF_BYTES:
        return MediaInspectionResult(
            metadata={"media_status": "input_limit"},
            capabilities={
                "cataloging": "available", "metadata": "input_limit",
                "preview": "input_limit", "native_export": "unsupported",
            },
        )
    raw = source.read_bytes()
    header = re.match(rb"%PDF-(\d+\.\d+)", raw)
    if not header:
        return MediaInspectionResult(
            metadata={"media_status": "invalid_or_unsupported"},
            capabilities={
                "cataloging": "available", "metadata": "invalid_or_unsupported",
                "preview": "invalid_or_unsupported", "native_export": "unsupported",
            },
        )
    meta: dict[str, Any] = {"pdf_version": header.group(1).decode("ascii")}
    if re.search(rb"/Encrypt\b", raw):
        meta["encrypted"] = True
        return MediaInspectionResult(
            metadata=meta,
            capabilities={
                "cataloging": "available", "metadata": "available",
                "preview": "unsupported", "native_export": "unsupported",
            },
            warnings=["Encrypted PDF cannot be previewed."],
            tool_version="python-pdf",
        )
    active_tokens = [
        tok.decode("ascii") for tok in (b"/JavaScript", b"/JS", b"/OpenAction", b"/Launch", b"/RichMedia")
        if re.search(tok + rb"\b", raw)
    ]
    meta["has_active_content"] = bool(active_tokens)
    if active_tokens:
        meta["active_content_flags"] = active_tokens
    pages = len(re.findall(rb"/Type\s*/Page(?!s)\b", raw))
    meta["page_count"] = pages
    title_match = re.search(rb"/Title\s*\(([^)]{1,240})\)", raw)
    if title_match:
        meta["title"] = title_match.group(1).decode("latin-1", errors="replace").strip()
    strings = [
        m.group(1).decode("latin-1", errors="replace")
        for m in re.finditer(rb"\(([\x20-\x7e]{2,200})\)\s*Tj", raw)
    ]
    excerpt = "\n".join(strings)[:MAX_EXCERPT_CHARS]
    if excerpt:
        meta["text_excerpt"] = excerpt
    subtitle = f"PDF {meta['pdf_version']} · {pages} page(s)"
    if active_tokens:
        subtitle += " · active content flagged"
    card = _render_document_card(
        str(meta.get("title") or source.stem), subtitle, excerpt or "(No extractable text strings)", badge="PDF",
    )
    return MediaInspectionResult(
        metadata=meta,
        capabilities={
            "cataloging": "available", "metadata": "available",
            "preview": "available", "native_export": "unsupported",
        },
        outputs=[DerivativeOutput(
            media_type="image", origin="derivative_document", mime_type="image/webp",
            file_suffix=".webp", content_bytes=card, width=800, height=560,
            is_primary=True, sort_order=0,
        )],
        warnings=["PDF active content markers were flagged and never executed."] if active_tokens else [],
        tool_version="python-pdf",
    )


def _inspect_text(source: Path, extension: str) -> MediaInspectionResult:
    raw = source.read_bytes()[:MAX_TEXT_BYTES]
    text = raw.decode("utf-8-sig", errors="replace")
    excerpt = text[:MAX_EXCERPT_CHARS]
    meta = {
        "line_count": len(text.splitlines()),
        "char_count": len(text),
        "text_excerpt": excerpt,
    }
    card = _render_document_card(
        source.stem, f"{extension.upper()} · {meta['line_count']} line(s)", excerpt or "(Empty file)",
        badge=extension.upper(),
    )
    return MediaInspectionResult(
        metadata=meta,
        capabilities={
            "cataloging": "available", "metadata": "available",
            "preview": "available", "native_export": "unsupported",
        },
        outputs=[DerivativeOutput(
            media_type="image", origin="derivative_document", mime_type="image/webp",
            file_suffix=".webp", content_bytes=card, width=800, height=560,
            is_primary=True, sort_order=0,
        )],
        tool_version="python-text",
    )


def _gif_frame_count(data: bytes, *, pixels: int, deadline: float, cancelled: Callable[[], bool]) -> int:
    """Walk GIF framing only. Never decode animation frames for a still poster."""
    if len(data) < 14 or data[:6] not in (b"GIF87a", b"GIF89a"):
        raise ValueError("invalid_gif")
    width, height = struct.unpack_from("<HH", data, 6)
    if not width or not height or width * height > pixels:
        raise ValueError("pixel_limit")
    pos = 13 + (3 << ((data[10] & 7) + 1) if data[10] & 128 else 0)
    frames = 0
    blocks = 0
    try:
        while pos < len(data):
            block = data[pos]
            pos += 1
            if block == 0x3B and frames:
                return frames
            if block == 0x2C:
                x, y, w, h, flags = struct.unpack_from("<HHHHB", data, pos)
                if not w or not h or x + w > width or y + h > height:
                    raise ValueError("invalid_gif")
                frames += 1
                if frames > MAX_GIF_FRAMES or frames * width * height > 64_000_000:
                    raise ValueError("frame_limit")
                pos += 10 + (3 << ((flags & 7) + 1) if flags & 128 else 0)
            elif block == 0x21:
                pos += 1
            else:
                break
            while data[pos]:
                if blocks % 256 == 0:
                    if cancelled():
                        raise DerivativeCancelled()
                    if time.monotonic() >= deadline:
                        raise ValueError("time_limit")
                pos += data[pos] + 1
                blocks += 1
            pos += 1
    except (IndexError, struct.error):
        pass
    raise ValueError("invalid_gif")


def inspect_gif(
    source: Path, scratch_dir: Path | None = None, *, include_video_proxy: bool = False,
    timeout: float = 3.0, cancelled: Callable[[], bool] = lambda: False,
) -> MediaInspectionResult:
    result = MediaInspectionResult(tool_version=GIF_RENDERER_REVISION, capabilities={
        "cataloging": "available", "metadata": "unsupported", "preview": "unsupported",
        "video_proxy": "opt_in_disabled", "native_export": "unsupported",
    })
    settings = get_settings()
    deadline = time.monotonic() + min(timeout, 3.0)
    try:
        with source.open("rb") as stream:
            data = stream.read(MAX_GIF_BYTES + 1)
        if len(data) > MAX_GIF_BYTES:
            raise ValueError("input_limit")
        frames = _gif_frame_count(data, pixels=min(settings.max_image_pixels, MAX_GIF_PIXELS),
                                  deadline=deadline, cancelled=cancelled)
        if cancelled():
            raise DerivativeCancelled()
    except (ValueError, OSError) as exc:
        status = str(exc) if isinstance(exc, ValueError) else "source_unavailable"
        result.metadata = {"media_status": status}
        result.capabilities.update(metadata=status, preview=status)
        return result
    result.metadata = {"frame_count": frames, "animated": frames > 1}
    result.capabilities["metadata"] = "available"
    if not settings.optional_decoders_enabled:
        result.capabilities.update(preview="decoder_unavailable", video_proxy="decoder_unavailable")
        return result
    try:
        with Image.open(io.BytesIO(data), formats=["GIF"]) as image:
            result.metadata.update(width=image.width, height=image.height)
            payload, width, height = _encode_clean_webp(image, max_side=960)
    except _IMAGE_ERRORS:
        result.capabilities["preview"] = "invalid_gif"
        return result
    result.outputs = [DerivativeOutput(
        "image", "derivative_gif", "image/webp", ".webp", content_bytes=payload,
        width=width, height=height, is_primary=True,
    )]
    result.capabilities["preview"] = "available"
    if include_video_proxy and frames > 1 and scratch_dir is not None:
        try:
            motion = _inspect_video(source, scratch_dir, include_video_proxy=True, timeout=timeout, cancelled=cancelled)
        except (DerivativeTimeout, ValueError, OSError):
            result.capabilities["video_proxy"] = "failed"
        else:
            result.outputs.extend(output for output in motion.outputs if output.media_type == "video")
            result.capabilities["video_proxy"] = motion.capabilities["video_proxy"]
    return result


def inspect_and_render_media(
    source: Path,
    extension: str,
    scratch_dir: Path,
    *,
    relative_path: str = "",
    reader: ReadOnlyLibrary | None = None,
    include_video_proxy: bool = False,
    timeout: float = 30.0,
    cancelled: Callable[[], bool] = lambda: False,
) -> MediaInspectionResult:
    """Dispatch read-only bounded inspection and derivative generation by format."""
    ext = extension.casefold().removeprefix(".")
    if ext == "gif":
        return inspect_gif(source, scratch_dir, include_video_proxy=include_video_proxy,
                           timeout=timeout, cancelled=cancelled)
    if ext in SOFTWARE_FORMATS:
        return MediaInspectionResult(
            metadata={"media_status": "unsupported_executable"},
            capabilities={
                "cataloging": "available", "metadata": "unsupported",
                "preview": "unsupported", "native_export": "unsupported",
            },
        )
    if ext in UNSUPPORTED_FONT_FORMATS or ext in UNSUPPORTED_FORMATS:
        return MediaInspectionResult(
            metadata={"media_status": "unsupported"},
            capabilities={
                "cataloging": "available", "metadata": "unsupported",
                "preview": "unsupported", "native_export": "unsupported",
            },
        )
    if ext in VIDEO_FORMATS:
        return _inspect_video(
            source, scratch_dir, include_video_proxy=include_video_proxy, timeout=timeout, cancelled=cancelled,
        )
    if ext in AUDIO_FORMATS:
        return _inspect_audio(source, ext, scratch_dir, timeout=timeout, cancelled=cancelled)
    if ext in MODEL_GLTF_FORMATS:
        return _inspect_gltf(source, ext, relative_path or source.name, reader)
    if ext == "blend":
        return _inspect_blender(source, scratch_dir, timeout=timeout, cancelled=cancelled)
    if ext in TEXTURE_FORMATS:
        return _inspect_texture(source, ext, timeout=timeout, cancelled=cancelled)
    if ext in FONT_FORMATS:
        return _inspect_font(source)
    if ext == "psd":
        return _inspect_psd(source)
    if ext == "svg":
        return _inspect_svg(source)
    if ext in OOXML_FORMATS:
        return _inspect_ooxml(source, ext)
    if ext == "pdf":
        return _inspect_pdf(source)
    if ext in TEXT_FORMATS:
        return _inspect_text(source, ext)
    return MediaInspectionResult(
        metadata={"media_status": "unsupported"},
        capabilities={
            "cataloging": "available", "metadata": "unsupported",
            "preview": "unsupported", "native_export": "unsupported",
        },
    )
