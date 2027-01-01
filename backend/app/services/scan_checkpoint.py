"""Durable progress for one supervised scan. A directory marker alone cannot prove absence."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from app.models.job import BackgroundJob


INVENTORY_REVISION = 4


def scan_binding(library, reader, options, subtree, limits):
    if Path(library.root_path).resolve(strict=True) != reader.configured_root:
        raise ValueError("The configured mount changed while scanning.")
    root = reader.configured_root.stat()
    sentinel = options.get("mount_sentinel")
    mount = None
    if sentinel:
        info = reader.resolve_path(sentinel).stat()
        mount = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]
    identity = [INVENTORY_REVISION, library.id, library.library_type, library.root_path,
                root.st_dev, root.st_ino, mount, options, subtree, asdict(limits)]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


class ScanCheckpoint:
    def __init__(self, db, job_id, library, binding, subtree):
        self.job = db.get(BackgroundJob, job_id)
        self.payload = json.loads(self.job.payload_json)
        previous = self.payload.get("inventory_checkpoint", {})
        matching = previous.get("binding") == binding
        self.resume_pending = frozenset(previous.get("pending", ())) if matching else frozenset()
        self.closed = set()
        needs_fresh = bool(previous and (not matching or previous.get("requires_fresh_scan")))
        self.state = {"run_id": job_id, "library_id": library.id, "binding": binding,
                      "attempt": previous.get("attempt", 0) + 1, "handler_revision": INVENTORY_REVISION,
                      "requires_fresh_scan": needs_fresh,
                      "recovery": "replan" if needs_fresh else "recheck" if matching else "fresh",
                      "phase": "inventory", "observed": 0, "pending": [subtree or ""]}

    def record(self, count, closed, pending):
        self.closed.update(closed)
        self.state.update(observed=self.state["observed"] + count, closed=sorted(self.closed), pending=pending)
        self.save()

    def finish(self, status):
        self.state["phase"] = status
        if status == "complete":
            self.state.update(closed_count=len(self.closed), pending=[])
            self.state.pop("closed", None)
        self.save()

    def save(self):
        self.payload["inventory_checkpoint"] = self.state
        self.job.payload_json = json.dumps(self.payload, separators=(",", ":"))
