"""Process-local reuse of observations on filesystems with reliable change times."""

from __future__ import annotations

import os
import re
import stat
import sys
import time
from collections import OrderedDict
from pathlib import Path
from threading import Lock

_LOCAL_CHANGE_TIME_FILESYSTEMS = {"ext4", "xfs", "btrfs", "f2fs", "zfs"}
_MAX_OBSERVATIONS = 20000
_CHANGE_TIME_SETTLE_NS = 1_000_000_000
_mount_escape = re.compile(r"\\([0-7]{3})")
_observations: OrderedDict[tuple, tuple[tuple, object]] = OrderedDict()
_lock = Lock()


class SourceObservations:
    """Identify supported local mounts once per scan. Unknown and network mounts are read anew."""

    def __init__(self, root: Path, *, reuse: bool) -> None:
        self.reuse = reuse
        self.mounts: list[tuple[Path, str, str]] = []
        if sys.platform != "linux":
            return
        try:
            lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="surrogateescape").splitlines()
            for line in lines:
                mount, filesystem = line.split(" - ", 1)
                mount_id, _, _, _, escaped = mount.split()[:5]
                path = Path(_mount_escape.sub(lambda match: chr(int(match[1], 8)), escaped))
                if path == root or path in root.parents or root in path.parents:
                    self.mounts.append((path, mount_id, filesystem.split()[0]))
        except (OSError, ValueError, IndexError):
            self.mounts.clear()
        mount_counts: dict[Path, int] = {}
        for path, _, _ in self.mounts:
            mount_counts[path] = mount_counts.get(path, 0) + 1
        self.mounts = sorted(
            ((path, mount_id, filesystem if mount_counts[path] == 1 else "")
             for path, mount_id, filesystem in self.mounts),
            key=lambda row: len(row[0].parts), reverse=True,
        )

    def revision(self, path: Path, info: os.stat_result) -> tuple | None:
        if not stat.S_ISREG(info.st_mode) or not info.st_ino or not info.st_ctime_ns:
            return None
        # Avoid observations in the same timestamp interval as a write, even on local disks.
        if time.time_ns() - info.st_ctime_ns < _CHANGE_TIME_SETTLE_NS:
            return None
        for mount, mount_id, filesystem in self.mounts:
            if path == mount or path.is_relative_to(mount):
                if filesystem not in _LOCAL_CHANGE_TIME_FILESYSTEMS:
                    return None
                return (mount_id, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode)
        return None

    def lookup(self, key: tuple, revision: tuple | None):
        if not self.reuse or revision is None:
            return None
        with _lock:
            cached = _observations.get(key)
            if cached is not None and cached[0] == revision:
                _observations.move_to_end(key)
                return cached[1]
        return None

    def remember(self, key: tuple, revision: tuple | None, value: object) -> None:
        if revision is None:
            return
        with _lock:
            _observations[key] = (revision, value)
            _observations.move_to_end(key)
            if len(_observations) > _MAX_OBSERVATIONS:
                _observations.popitem(last=False)
