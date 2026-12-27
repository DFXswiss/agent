"""Sealed scratch files: what the runner writes of a task below `<home>/tmp` is ciphertext under a key of the file that
the task's key wraps (ADR-776 section 2b).

A removed file's bytes stay on the disk until its blocks are reused, and on a copy-on-write file system (APFS) or an
SSD that wears its cells evenly an overwrite before the removal may land in other blocks: overwriting is no guarantee
that the bytes are gone. So the archives of a checkpoint or restore, the exports, packs and merges of a work VM mirror,
the blobs and archives of a GitHub operation and the other scratch files of a task never reach the disk in plaintext:
each is written sealed, and once the wipe destroyed the task's key (`taskkeys.TaskKeys.destroy`) no copy of it - the
removed file, a block of it in free space, a backup of the disk - can be opened.

- A directory is bound to a task (`bind`, done by `bulkio.scratch_dir` and the other makers of a task's scratch); every
  file below it that is opened through `open_read` / `open_write` is sealed with that task's key (`Seal`). A file below
  no bound directory is opened as a plain file (the image builds, the login relay and the tests of the archive
  formats), so sealing is chosen by where a file lies, never by what it holds. The nearest binding counts: a
  directory bound to no seal inside a task's scratch holds plain files (`github.snapshot.repository`: the GitHub
  archives of the operation, repository content as GitHub serves it).
- Format: `MAGIC`, the length (2 bytes, big endian) and the file key sealed with the task key
  (`storage.seal_local(task_key, "task", "file:<task_id>", file_key)`), then the content in segments of `SEGMENT`
  bytes, each `AES-256-GCM(file_key, nonce = its index, AAD = MAGIC || index || final)`. The file key is 32 random bytes
  of this file alone, so an index never repeats under one key; the flag `final` of the last segment makes a file cut
  after a segment fail to open (`decrypt_failed`) instead of reading short. Only the last segment may be shorter than
  `SEGMENT` (an empty file has one empty segment), so the plain size follows from the file's size (`plain_size`)
  and a reader seeks to any offset by decrypting one segment (the checked archives read their members at offsets).
- The seal of a directory lives in this process's memory only (`_bound`); the daemon empties `<home>/tmp` at its start
  (`lifecycle`), so no file outlives the binding that opens it. A worker process (`contexts.offload`) gets the `Seal`
  of its files with its arguments, never through a file.
"""

from __future__ import annotations

import errno
import io
import os
import secrets
import struct
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from agent_runner import taskkeys
from agent_runner.crypto import storage
from agent_runner.crypto.errors import fail

MAGIC = b"agent-sealed-file:1\n"
SEGMENT = 1024 * 1024
"""Plain bytes of one segment (the last one may hold fewer)."""
TAG = 16
KEY_BYTES = 32
_LENGTH = struct.Struct(">H")
_INDEX = struct.Struct(">Q")


@dataclass(frozen=True)
class Seal:
    """The task whose key seals the files of a directory, with that key (kept out of `repr`)."""

    task_id: str
    key: bytes = field(repr=False)


def task_seal(task_id: str) -> Seal:
    """The seal of the task's files: its key, made on first use (file work: call it in the bulk-file pool)."""
    key = taskkeys.current().key(task_id, create=True)
    assert key is not None
    return Seal(task_id, key)


_bound: dict[str, Seal | None] = {}
_lock = threading.Lock()


def _name(path: Path | str) -> str:
    return os.path.abspath(os.fspath(path))


def bind(directory: Path | str, seal: Seal | None) -> None:
    """Seal every file below `directory` with `seal` from now on; None binds it to plain files (a directory of
    shared repository content inside a task's scratch, `github.snapshot.repository`)."""
    with _lock:
        _bound[_name(directory)] = seal


def unbind(directory: Path | str) -> None:
    """Forget the binding of `directory` and of every directory below it (the directory was removed)."""
    name = _name(directory)
    below = name.rstrip(os.sep) + os.sep
    with _lock:
        for bound in [bound for bound in _bound if bound == name or bound.startswith(below)]:
            del _bound[bound]


def forget(task_id: str) -> None:
    """Drop every binding to the task's seal (the task's wipe, with the destruction of its key): no `Seal` of a wiped
    task stays in this process's memory, also not of a directory removed without `unbind`. A file that is open then
    keeps the key of this one file until its close, which its next segments need, and never the task's; whoever opens a
    file with a `Seal` of its own drops it after the open."""
    with _lock:
        for bound in [bound for bound, seal in _bound.items() if seal is not None and seal.task_id == task_id]:
            del _bound[bound]


def seal_for(path: Path | str) -> Seal | None:
    """The seal of the nearest bound directory above `path`, None when it is bound to plain files or no directory
    above it is bound."""
    name = _name(path)
    with _lock:
        if not _bound:
            return None
        while True:
            if name in _bound:
                return _bound[name]
            parent = os.path.dirname(name)
            if parent == name:
                return None
            name = parent


_FROM_PATH = Seal("", b"")
"""The default of `seal`: look the seal up by the path (`seal_for`)."""


def _private(path: str, flags: int) -> int:
    """The `opener` of the files of this module: never through a symbolic link, a new file 0600."""
    return os.open(path, flags | os.O_NOFOLLOW, 0o600)


def open_write(path: Path | str, seal: Seal | None = _FROM_PATH) -> BinaryIO:
    """A new file at `path` (truncated, mode 0600), sealed when `seal` (by default: the bound directory) names one."""
    chosen = seal_for(path) if seal is _FROM_PATH else seal
    raw = open(path, "wb", opener=_private)  # noqa: SIM115 - returned open; the builtin, so wrappers of `open` see it
    if chosen is None:
        return raw
    try:
        return _Writer(raw, chosen)  # type: ignore[return-value]
    except BaseException:
        raw.close()
        raise


def open_read(path: Path | str, seal: Seal | None = _FROM_PATH) -> BinaryIO:
    """The file at `path` for reading (seekable), opened with `seal` (by default: the bound directory) when it names
    one; `decrypt_failed` for a file that is not sealed with it or was changed or cut."""
    chosen = seal_for(path) if seal is _FROM_PATH else seal
    raw = open(path, "rb", opener=_private)  # noqa: SIM115 - returned open
    if chosen is None:
        return raw
    try:
        return io.BufferedReader(_Reader(raw, chosen), buffer_size=64 * 1024)
    except BaseException:
        raw.close()
        raise


def plain_size(path: Path | str, seal: Seal | None = _FROM_PATH) -> int:
    """The size of the file's content: its size on disk without header and tags for a sealed file."""
    chosen = seal_for(path) if seal is _FROM_PATH else seal
    with open(path, "rb", opener=_private) as source:  # never through a symbolic link, as the other openers
        size = os.fstat(source.fileno()).st_size
        if chosen is None:
            return size
        header = _header_size(source)
    return _layout(size - header)[1]


def read_bytes(path: Path | str, seal: Seal | None = _FROM_PATH) -> bytes:
    with open_read(path, seal) as source:
        return source.read()


def write_bytes(path: Path | str, data: bytes, seal: Seal | None = _FROM_PATH) -> None:
    with open_write(path, seal) as out:
        out.write(data)


def _context(task_id: str) -> str:
    return f"file:{task_id}"


def _aad(index: int, final: bool) -> bytes:
    return MAGIC + _INDEX.pack(index) + (b"\1" if final else b"\0")


def _nonce(index: int) -> bytes:
    return b"\0\0\0\0" + _INDEX.pack(index)


class _Writer(io.RawIOBase):
    """Write-only, sequential: plain bytes in, sealed segments out (module docstring).

    One index is never used twice, whoever writes and closes. A write that runs in a pool thread goes on when the call
    that awaited it is cancelled (`bulkio.run`), so a close from another thread waits for it (`_lock`). An index is
    taken before its segment is written: after a write that failed (a full disk) nothing more is sealed, and the file,
    without its `final` segment, does not open; each later segment and the close raise `OSError`."""

    def __init__(self, raw: BinaryIO, seal: Seal) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._failed: int | None = None
        """The error number of the write that failed."""
        self._raw = raw
        file_key = secrets.token_bytes(KEY_BYTES)
        self._aead = AESGCM(file_key)
        wrapped = storage.seal_local(seal.key, taskkeys.PURPOSE, _context(seal.task_id), file_key)
        raw.write(MAGIC + _LENGTH.pack(len(wrapped)) + wrapped)
        self._buffer = bytearray()
        self._index = 0
        self._written = 0

    def writable(self) -> bool:
        return True

    def write(self, data: bytes | bytearray | memoryview) -> int:  # type: ignore[override]
        view = memoryview(data).cast("B")
        with self._lock:
            if self.closed:
                raise ValueError("write to a closed file")
            self._buffer += view
            self._written += len(view)
            # a full segment goes out only once a byte after it is known: the last segment is never empty but for an
            # empty file
            while len(self._buffer) > SEGMENT:
                self._segment(bytes(self._buffer[:SEGMENT]), final=False)
                del self._buffer[:SEGMENT]
        return len(view)

    def tell(self) -> int:
        return self._written

    def seekable(self) -> bool:
        return False

    def _segment(self, data: bytes, *, final: bool) -> None:
        """Seal and write one segment (under `_lock`)."""
        if self._failed is not None:
            raise OSError(self._failed, "an earlier write of this sealed file failed")
        index, self._index = self._index, self._index + 1  # used, also when the write below fails
        try:
            self._raw.write(self._aead.encrypt(_nonce(index), data, _aad(index, final)))
        except BaseException as error:
            self._failed = (error.errno if isinstance(error, OSError) else None) or errno.EIO
            raise

    def close(self) -> None:
        with self._lock:
            if self.closed:
                return
            try:
                self._segment(bytes(self._buffer), final=True)
            finally:
                self._buffer = bytearray()
                try:
                    self._raw.close()
                finally:
                    super().close()


def _header_size(source: BinaryIO) -> int:
    head = source.read(len(MAGIC) + _LENGTH.size)
    if len(head) != len(MAGIC) + _LENGTH.size or head[: len(MAGIC)] != MAGIC:
        fail("decrypt_failed")
    (length,) = _LENGTH.unpack(head[len(MAGIC) :])
    return len(head) + int(length)


def _layout(body: int) -> tuple[int, int]:
    """The number of segments and the plain size of a sealed body of `body` bytes; `decrypt_failed` when no writer
    makes a body of that size."""
    stored = SEGMENT + TAG
    if body < TAG:
        fail("decrypt_failed")
    count = -(-body // stored)
    last = body - (count - 1) * stored - TAG
    if last < 0 or (count > 1 and last == 0):
        fail("decrypt_failed")
    return count, (count - 1) * SEGMENT + last


class _Reader(io.RawIOBase):
    """Read-only, seekable view of the plain content of a sealed file (module docstring)."""

    def __init__(self, raw: BinaryIO, seal: Seal) -> None:
        super().__init__()
        self._raw = raw
        head = raw.read(len(MAGIC) + _LENGTH.size)
        if len(head) != len(MAGIC) + _LENGTH.size or head[: len(MAGIC)] != MAGIC:
            fail("decrypt_failed")
        (length,) = _LENGTH.unpack(head[len(MAGIC) :])
        wrapped = raw.read(length)
        file_key = storage.open_local(seal.key, taskkeys.PURPOSE, _context(seal.task_id), wrapped)
        self._aead = AESGCM(file_key)
        self._start = len(head) + length
        self._count, self._size = _layout(os.fstat(raw.fileno()).st_size - self._start)
        self._position = 0
        self._cached: tuple[int, bytes] | None = None

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._position, io.SEEK_END: self._size}[whence]
        target = base + offset
        if target < 0:
            raise ValueError("negative seek position")
        self._position = target
        return target

    def _plain(self, index: int) -> bytes:
        if self._cached is not None and self._cached[0] == index:
            return self._cached[1]
        final = index == self._count - 1
        self._raw.seek(self._start + index * (SEGMENT + TAG))
        stored = self._raw.read(SEGMENT + TAG)
        plain: bytes | None
        try:
            plain = self._aead.decrypt(_nonce(index), stored, _aad(index, final))
        except InvalidTag:
            plain = None
        if plain is None:  # refused outside the `except` block: the refusal carries no context (`crypto.errors.fail`)
            fail("decrypt_failed")
        self._cached = (index, plain)
        return plain

    def readinto(self, buffer: bytearray | memoryview) -> int:  # type: ignore[override]
        view = memoryview(buffer).cast("B")
        done = 0
        while done < len(view) and self._position < self._size:
            index, offset = divmod(self._position, SEGMENT)
            piece = self._plain(index)[offset : offset + len(view) - done]
            view[done : done + len(piece)] = piece
            done += len(piece)
            self._position += len(piece)
        return done

    def close(self) -> None:
        self._raw.close()  # closing a closed file does nothing
        self._cached = None
        super().close()
