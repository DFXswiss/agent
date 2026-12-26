"""The one check of paths (CONTRIBUTING.md)."""

from __future__ import annotations

from pathlib import Path, PurePosixPath


class Refused(Exception):
    """The request is refused with a code of docs/run-result.md."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def named(path: str) -> str:
    """A path as the caller wrote it, in its plain form; `path_invalid` for one that leaves the work folder."""
    found = PurePosixPath(path)
    if not path or found.is_absolute() or ".." in found.parts or str(found) == ".":
        raise Refused("path_invalid")
    return str(found)


def inside(work: Path, path: Path) -> bool:
    """Whether `path` lies in `work` once every link on the way is followed."""
    return path.resolve().is_relative_to(work.resolve())
