"""Publish generated cache files only after the complete output has been written."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO


@contextmanager
def stage_preview(destination: Path) -> Iterator[BinaryIO]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = None
    try:
        with NamedTemporaryFile(mode="wb", dir=destination.parent, prefix=".preview-", suffix=".tmp", delete=False) as output:
            staging = Path(output.name)
            yield output
        staging.replace(destination)
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)
