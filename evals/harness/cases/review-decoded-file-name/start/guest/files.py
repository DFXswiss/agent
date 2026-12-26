"""Result files of a test run: from the archive of the run into the folder of a later one."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from urllib.parse import unquote

LIMIT_BYTES = 1_000_000


class Refused(Exception):
    """A file of the archive that is not taken over."""


def checked(name: str) -> PurePosixPath:
    """The name as a path below the folder; Refused for one that leaves it."""
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise Refused(name)
    return path


def unpack(files: dict[str, bytes], folder: Path) -> list[Path]:
    written = []
    for name, content in files.items():
        target = folder / unquote(str(checked(name)))
        if len(content) > LIMIT_BYTES:
            raise Refused(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        written.append(target)
    return written
