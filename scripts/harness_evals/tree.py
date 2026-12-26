"""Files the runner, as root, reads or writes in a directory another user can change at the same moment.

The session owns its workspace and its commands own the work VM, so either can put a link in the place of any name while
the runner works there. Every path is therefore walked one component at a time from the directory of the tree, each
opened relative to the one before and never through a link (`openat` with `O_NOFOLLOW`), and what is read or written is
the file that was opened, not its name. A regular file counts only when the owner of the tree owns it, so a hard link to
somebody else's file is none of the tree's. No check of a path before its use is needed, because none is trusted.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import shutil
import stat
from collections.abc import Iterator, Set
from pathlib import Path
from typing import BinaryIO, NamedTuple

DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
"""`O_NONBLOCK`: a pipe in the place of a file does not hold the runner."""
CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
DEEPEST = 64
"""Directories below this level are left out: every level holds a descriptor open."""
ATTEMPTS = 5
"""How often a name is made again that the other user puts something else in the place of."""
BLOCK = 1 << 20
BYTECODE = "__pycache__"
EXECUTE = 0o100


class Written(NamedTuple):
    size: int
    state: str
    """What `Tree.state` says about the file."""


def split(path: str) -> tuple[str, ...]:
    """The components of a relative path; `OSError` for one that is absolute or leads out."""
    parts = tuple(part for part in path.split("/") if part not in ("", "."))
    if path.startswith("/") or ".." in parts or "\0" in path:
        raise OSError(errno.EINVAL, "no path below the tree")
    return parts


class Tree:
    """The directory `root`, whose parents only root can change, and the user everything in it belongs to; without an
    `owner` (the tests of the runner, a private copy) files of every user count and nothing is given away."""

    def __init__(self, root: Path, owner: int | None = None) -> None:
        self.root = root
        self.owner = owner

    # -- walking ------------------------------------------------------------------------------------------------------

    @contextlib.contextmanager
    def _at(self, parts: tuple[str, ...], *, make: bool = False) -> Iterator[int]:
        """The directory `parts`, opened; `make`: made where it is missing, also in the place of a link or a file."""
        here = os.open(self.root, DIRECTORY)
        try:
            for part in parts:
                below = self._entered(here, part) if make else os.open(part, DIRECTORY, dir_fd=here)
                os.close(here)
                here = below
            yield here
        finally:
            os.close(here)

    def _entered(self, here: int, name: str) -> int:
        made = False
        for _ in range(ATTEMPTS):
            try:
                found = os.open(name, DIRECTORY, dir_fd=here)
            except FileNotFoundError:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, 0o755, dir_fd=here)
                    made = True
            except OSError as error:
                if error.errno not in (errno.ENOTDIR, errno.ELOOP):
                    raise
                with contextlib.suppress(FileNotFoundError, IsADirectoryError):
                    os.unlink(name, dir_fd=here)
            else:
                if made:
                    self._own(found)
                return found
        raise OSError(errno.EBUSY, "the directory is replaced again and again", name)

    def _own(self, descriptor: int) -> None:
        if self.owner is not None:
            os.fchown(descriptor, self.owner, self.owner)

    def _listed(self, here: int) -> list[tuple[str, int]]:
        """`(name, mode)` of every entry, sorted; what is gone in the meantime is left out."""
        found = []
        for name in sorted(os.listdir(here)):
            with contextlib.suppress(OSError):
                found.append((name, os.stat(name, dir_fd=here, follow_symlinks=False).st_mode))
        return found

    def _file(self, here: int, name: str) -> BinaryIO:
        """The regular file `name`, opened; `OSError` for anything else and for a file of another user."""
        source = os.fdopen(os.open(name, READ, dir_fd=here), "rb")
        found = os.fstat(source.fileno())
        if stat.S_ISREG(found.st_mode) and self.owner in (None, found.st_uid):
            return source
        source.close()
        raise OSError(errno.EPERM, "no file of this tree", name)

    @contextlib.contextmanager
    def _reading(self, path: str) -> Iterator[BinaryIO]:
        *above, name = split(path) or ("",)
        with self._at(tuple(above)) as here, self._file(here, name) as source:
            yield source

    # -- reading ------------------------------------------------------------------------------------------------------

    def kind(self, path: str) -> str | None:
        """`file`, `directory` or `other` (a link, a pipe), None when no directory of the tree holds the name."""
        try:
            parts = split(path)
            if not parts:
                return "directory" if stat.S_ISDIR(os.lstat(self.root).st_mode) else None
            with self._at(parts[:-1]) as here:
                mode = os.stat(parts[-1], dir_fd=here, follow_symlinks=False).st_mode
        except OSError:
            return None
        return "file" if stat.S_ISREG(mode) else "directory" if stat.S_ISDIR(mode) else "other"

    def files(self, below: str = "") -> list[str]:
        """The path of every regular file at or below `below`, sorted; without bytecode."""
        found: list[str] = []
        kind, parts = self.kind(below), split(below)
        if kind == "file":
            return ["/".join(parts)]
        if kind == "directory":
            with contextlib.suppress(OSError), self._at(parts) as here:
                self._walk(here, parts, found)
        return sorted(found)

    def _walk(self, here: int, parts: tuple[str, ...], found: list[str]) -> None:
        for name, mode in self._listed(here):
            if stat.S_ISREG(mode):
                found.append("/".join((*parts, name)))
            elif stat.S_ISDIR(mode) and name != BYTECODE and len(parts) < DEEPEST:
                with contextlib.suppress(OSError):
                    below = os.open(name, DIRECTORY, dir_fd=here)
                    try:
                        self._walk(below, (*parts, name), found)
                    finally:
                        os.close(below)

    def state(self, path: str) -> str | None:
        """Content and execute bit of a file, None for none."""
        digest = hashlib.sha256()
        try:
            with self._reading(path) as source:
                mode = os.fstat(source.fileno()).st_mode
                for block in _blocks(source):
                    digest.update(block)
        except OSError:
            return None
        return _state(digest.hexdigest(), bool(mode & EXECUTE))

    def read(self, path: str, limit: int | None = None) -> bytes:
        """The content of a file, at most `limit` bytes; `OSError` without one."""
        with self._reading(path) as source:
            return source.read(limit if limit is not None else -1)

    # -- writing ------------------------------------------------------------------------------------------------------

    def _written(self, here: int, name: str, source: BinaryIO) -> Written:
        """Put the content of `source` in the place of `name`, whatever is there; a link is replaced."""
        executable = bool(os.fstat(source.fileno()).st_mode & EXECUTE)
        digest, size = hashlib.sha256(), 0
        with os.fdopen(self._made(here, name), "wb") as sink:
            for block in _blocks(source):
                sink.write(block)
                digest.update(block)
                size += len(block)
            sink.flush()
            os.fchmod(sink.fileno(), 0o755 if executable else 0o644)
            self._own(sink.fileno())
        return Written(size, _state(digest.hexdigest(), executable))

    def _made(self, here: int, name: str) -> int:
        for _ in range(ATTEMPTS):
            _removed(here, name)
            with contextlib.suppress(FileExistsError):
                return os.open(name, CREATE, 0o600, dir_fd=here)
        raise OSError(errno.EBUSY, "the file is replaced again and again", name)

    def copy(self, path: str, target: Tree) -> Written | None:
        """Copy one file to the same path of `target`; None when it is no file of this tree any more."""
        try:
            *above, name = split(path)
            with self._at(tuple(above)) as here:
                source = self._file(here, name)
        except (OSError, ValueError):
            return None
        with source, target._at(tuple(above), make=True) as there:
            return target._written(there, name, source)

    def unlink(self, path: str) -> None:
        """Take a file or a link away; anything else, and what is not there, stays as it is."""
        *above, name = split(path)
        with contextlib.suppress(OSError), self._at(tuple(above)) as here:
            os.unlink(name, dir_fd=here)

    def empty(self, path: str) -> None:
        """Make `path` an empty directory, whatever was there."""
        *above, name = split(path)
        with self._at(tuple(above), make=True) as here:
            _removed(here, name)
            os.close(self._entered(here, name))

    def copy_below(self, path: str, target: Tree, to: str = "", *, without: Set[str] = frozenset()) -> None:
        """Copy everything below the directory `path` to the directory `to` of `target`. A link is copied as the link it
        is; `without`: names left out at every level, in lower case."""
        with self._at(split(path)) as here, target._at(split(to), make=True) as there:
            self._copied(here, there, target, without, 0)

    def _copied(self, here: int, there: int, target: Tree, without: Set[str], depth: int) -> None:
        for name, mode in self._listed(here):
            if name.casefold() in without:
                continue
            if stat.S_ISLNK(mode):
                try:
                    leads = os.readlink(name, dir_fd=here)
                except OSError:
                    continue
                _removed(there, name)
                os.symlink(leads, name, dir_fd=there)
            elif stat.S_ISREG(mode):
                try:
                    source = self._file(here, name)
                except OSError:
                    continue
                with source:
                    target._written(there, name, source)
            elif stat.S_ISDIR(mode) and depth < DEEPEST:
                try:
                    below = os.open(name, DIRECTORY, dir_fd=here)
                except OSError:
                    continue
                try:
                    into = target._entered(there, name)
                    try:
                        self._copied(below, into, target, without, depth + 1)
                    finally:
                        os.close(into)
                finally:
                    os.close(below)


def _blocks(source: BinaryIO) -> Iterator[bytes]:
    """The content a file had when it was opened: one that grows without end is read up to there."""
    left = os.fstat(source.fileno()).st_size
    while left > 0 and (block := source.read(min(left, BLOCK))):
        left -= len(block)
        yield block


def _state(digest: str, executable: bool) -> str:
    return digest + ("+x" if executable else "")


def _removed(here: int, name: str) -> None:
    """Take `name` away, a directory with everything in it and without following a link."""
    try:
        os.unlink(name, dir_fd=here)
    except FileNotFoundError:
        pass
    except IsADirectoryError:
        shutil.rmtree(name, dir_fd=here, ignore_errors=True)
