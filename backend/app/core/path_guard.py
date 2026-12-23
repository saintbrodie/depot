"""Strict read-only filesystem safety, path traversal protection, and UNC resolution."""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from app.models.library import Library


class PathSecurityError(ValueError):
    """Raised when a relative path attempts to escape a configured library root."""


_DRIVE_PREFIX_RE = re.compile(r"^[a-zA-Z]:")


def normalize_relative_path(rel_path: str) -> str:
    """Normalize a relative asset path to POSIX forward slashes and forbid traversal."""
    if rel_path is None:
        raise PathSecurityError("Relative path cannot be null.")
    if "\x00" in rel_path:
        raise PathSecurityError("Relative path contains null byte.")

    raw = rel_path.replace("\\", "/").strip()
    if raw == "" or raw == ".":
        return ""
    if raw.startswith("/") or raw.startswith("//") or _DRIVE_PREFIX_RE.match(raw):
        raise PathSecurityError(f"Absolute path is not allowed as relative path: {rel_path!r}")

    parts = [p for p in raw.split("/") if p not in ("", ".")]
    for p in parts:
        if p == "..":
            raise PathSecurityError(f"Path traversal segment '..' rejected: {rel_path!r}")
    return "/".join(parts)


def safe_resolve_under_root(root_path: str, relative_path: str) -> Path:
    """Resolve `relative_path` under `root_path` and verify strict containment."""
    norm_rel = normalize_relative_path(relative_path)
    root = Path(os.path.abspath(root_path))
    root_real = Path(os.path.realpath(str(root)))

    target = root.joinpath(*norm_rel.split("/")) if norm_rel else root
    target_abs = Path(os.path.abspath(str(target)))
    target_real = Path(os.path.realpath(str(target)))

    for base_p, cand_p in ((root, target_abs), (root_real, target_real)):
        try:
            common = os.path.commonpath([str(base_p), str(cand_p)])
        except ValueError as exc:
            raise PathSecurityError(
                f"Resolved path crosses drive/share boundary: {relative_path!r}"
            ) from exc
        if os.path.normcase(common) != os.path.normcase(str(base_p)):
            raise PathSecurityError(
                f"Resolved path escapes library root boundary: {relative_path!r}"
            )

    return target_real


@dataclass
class AccessibilityResult:
    accessible: bool
    status: str  # online | offline | degraded
    latency_ms: int
    entry_count: int | None = None
    error: str | None = None
    resolved_unc: str | None = None


def detect_windows_unc(drive_or_path: str) -> str | None:
    """Best-effort resolution of a Windows mapped drive letter to its UNC path."""
    if not drive_or_path:
        return None
    if drive_or_path.startswith("\\\\"):
        return drive_or_path
    if os.name != "nt":
        return None

    m = re.match(r"^([a-zA-Z]:)(?:\\(.*))?$", drive_or_path.replace("/", "\\"))
    if not m:
        return None
    drive_letter, remainder = m.group(1), m.group(2) or ""

    try:
        import ctypes
        from ctypes import wintypes

        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        res = ctypes.windll.mpr.WNetGetConnectionW(drive_letter, buf, ctypes.byref(buf_len))
        if res == 0 and buf.value:
            unc_base = buf.value.rstrip("\\")
            return f"{unc_base}\\{remainder}" if remainder else unc_base
    except Exception:
        return None
    return None


def resolve_display_path(library: Library, relative_path: str, prefer_unc: bool = True) -> str:
    """Return a user-copyable Windows path (preferring UNC when configured/detected)."""
    norm_rel = normalize_relative_path(relative_path)
    win_rel = norm_rel.replace("/", "\\")

    if prefer_unc:
        unc_root = (library.unc_path or "").strip()
        if not unc_root:
            detected = detect_windows_unc(library.root_path)
            if detected:
                unc_root = detected
        if unc_root:
            unc_root = unc_root.rstrip("\\/")
            return f"{unc_root}\\{win_rel}" if win_rel else unc_root

    root = library.root_path.rstrip("\\/")
    return f"{root}\\{win_rel}" if win_rel else root


def check_library_accessibility(root_path: str) -> AccessibilityResult:
    """Strictly read-only health check: verifies path exists, is a dir, and is listable."""
    t0 = time.perf_counter()
    unc = detect_windows_unc(root_path)
    try:
        if not root_path or not root_path.strip():
            return AccessibilityResult(
                accessible=False,
                status="offline",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                error="Library root path is empty.",
                resolved_unc=unc,
            )

        p = Path(root_path)
        if not p.exists():
            return AccessibilityResult(
                accessible=False,
                status="offline",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                error=f"Path does not exist or network share is unreachable: {root_path}",
                resolved_unc=unc,
            )
        if not p.is_dir():
            return AccessibilityResult(
                accessible=False,
                status="offline",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                error=f"Configured path is not a directory: {root_path}",
                resolved_unc=unc,
            )

        count = 0
        with os.scandir(str(p)) as it:
            for _ in it:
                count += 1
        latency_ms = int((time.perf_counter() - t0) * 1000)
        status = "degraded" if latency_ms > 5000 else "online"
        return AccessibilityResult(
            accessible=True,
            status=status,
            latency_ms=latency_ms,
            entry_count=count,
            resolved_unc=unc,
        )
    except PermissionError as exc:
        return AccessibilityResult(
            accessible=False,
            status="offline",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            error=f"Permission denied (verify read-only share access): {exc}",
            resolved_unc=unc,
        )
    except OSError as exc:
        return AccessibilityResult(
            accessible=False,
            status="offline",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            error=f"Filesystem/network error: {exc}",
            resolved_unc=unc,
        )
