"""The contents of a workspace that a placed work VM's device already holds do not travel again (ML-18 of
docs/platform/runner-host-inventory.md, "Stream"; `agent_runner.workvm.remote`).

A fresh work VM needs every file of the workspace. On another device than the session's, the whole push tar
(`sync.write_push_tar`) crossed the hub for it, also when that device had held the same files for an earlier VM of the
task, uncompressed, and again from its start when the stream broke. Instead the source names the contents and sends what
the target lacks, in three kinds of calls the target answers itself (`KINDS`; no command of the VM):

- `have`: the input is the SHA-256 of each content, 32 bytes each; the answer has one byte each, 1 for a held one.
- `put`: the input is one batch of contents, compressed (`pack`). Each batch is a call of its own, so after a broken
  stream only that batch is repeated, and what arrived stays: the next push asks again and goes on from there.
- `apply ROOT`: the input is the recipe of the push tar (`Plan.recipe`). The target builds the tar from it, checks the
  SHA-256 of the whole and runs the job helper's `apply ROOT` with it. The VM gets the same bytes as before.

**Contents, not the tar.** The headers of a push tar carry the time of the push, so two tars of one workspace never have
the same bytes. The recipe holds everything between the contents as it is (headers, padding, files below `INLINE`) and
names each content by its SHA-256, a large file in pieces of `PIECE` bytes. It need not understand the tar for that:
what it cannot name it carries.

**What the target keeps** (`Store`): per task, the batches as they came, in a directory below the runner's scratch bound
to the task's key (`bulkio.make_scratch`), so they are ciphertext on the disk, only calls of this task's placements read
them, and the task's wipe removes them with the key; the directory's name holds the task's ID for it. It is made with
the first batch, so a placement without a large push leaves nothing. The batches outlive a placement, not the daemon,
which empties its scratch at its start. A task keeps at most `TASK_BYTES`, the oldest batch goes first; all tasks
without a placement here go after `KEEP_SECONDS` without a use, or the longest unused first beyond `DEVICE_BYTES`, when
the next placement starts.

**Zero trust.** Every content is checked against its SHA-256 before it is kept, and every size is bounded before it is
decompressed. Another task's contents are never named as held: that would tell one task what another one holds.

**Fallback.** A target that does not know these calls refuses them (`call_refused`), and one that lost a content
meanwhile fails the `apply` before the VM saw anything (`PieceMissing`): the source sends the whole tar as before.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import struct
import tarfile
import time
import zlib
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from agent_runner import bulkio, sealfile

NAME = "workvm-pieces"
"""The first word of these calls' argv; it is no program (module docstring)."""
KINDS = ("pieces.have", "pieces.put", "pieces.apply")
DIGEST = 32
PIECE = 1024 * 1024
"""The most bytes of one content; a larger file is several."""
INLINE = 256
"""A file below this many bytes stays in the recipe: naming it saves nothing."""
BATCH = 8 * 1024 * 1024
"""The bytes of contents of one `put` before compression, at most one `PIECE` more."""
MIN_BYTES = 1024 * 1024
"""A push tar below this size is sent as it is: asking first would take longer."""
MAX_TAR = 1024 * 1024 * 1024
"""The largest tar a recipe may build (`sync.MAX_BYTES` of content, with the headers of `sync.MAX_ENTRIES` members)."""
TASK_BYTES = 1024 * 1024 * 1024
DEVICE_BYTES = 8 * 1024 * 1024 * 1024
KEEP_SECONDS = 24 * 3600.0
STEP_SECONDS = 120.0
"""How long the target may take for a `have` or a `put` once its input arrived."""
LEVEL = 3
_READ = 256 * 1024
_ENTRY = struct.Struct("!32sI")
_SIZE = struct.Struct("!I")
_END = struct.Struct("!32sQ")
_LITERAL, _CONTENT, _LAST = b"L", b"P", b"E"


class PieceMissing(Exception):
    """The target cannot build the tar of a recipe: a content is gone or the recipe is not whole. The VM saw nothing."""


class PiecesInvalid(Exception):
    """The input of a `have` or a `put` is not of its form."""


# -- the source -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Content:
    digest: bytes
    size: int
    offset: int
    """Where it lies in the push tar."""


@dataclass(frozen=True)
class Plan:
    contents: list[Content]
    """Each content of the tar once, in its order."""
    recipe: bytes

    def digests(self) -> bytes:
        return b"".join(content.digest for content in self.contents)

    def batches(self, held: bytes) -> Iterator[list[Content]]:
        """The contents `held` (the answer of `have`) lacks, in batches of about `BATCH` bytes."""
        batch: list[Content] = []
        size = 0
        for content, there in zip(self.contents, held, strict=True):
            if there == 1:
                continue
            batch.append(content)
            size += content.size
            if size >= BATCH:
                yield batch
                batch, size = [], 0
        if batch:
            yield batch


def plan(tar: Path) -> Plan | None:
    """The contents and the recipe of the push tar `tar`; None when it is sent as it is (too small, or no tar). File
    work: in the pool."""
    with tar.open("rb") as source:
        size = source.seek(0, 2)
        if not MIN_BYTES <= size <= MAX_TAR:
            return None
        source.seek(0)
        try:
            with tarfile.open(fileobj=source, mode="r:") as archive:
                files = [(item.offset_data, item.size) for item in archive if item.isreg() and item.size >= INLINE]
        except tarfile.TarError:
            return None
        return _planned(source, size, files)


def _planned(source: BinaryIO, size: int, files: Sequence[tuple[int, int]]) -> Plan:
    whole, packer = hashlib.sha256(), zlib.compressobj(LEVEL)
    recipe = bytearray()
    contents: dict[bytes, Content] = {}
    source.seek(0)

    def literal(until: int) -> None:
        while (left := until - source.tell()) > 0:
            data = _exactly(source, min(left, PIECE))
            whole.update(data)
            recipe.extend(packer.compress(_LITERAL + _SIZE.pack(len(data)) + data))

    for start, length in files:
        literal(start)
        while (left := start + length - source.tell()) > 0:
            offset = source.tell()
            data = _exactly(source, min(left, PIECE))
            whole.update(data)
            digest = hashlib.sha256(data).digest()
            contents.setdefault(digest, Content(digest, len(data), offset))
            recipe.extend(packer.compress(_CONTENT + _ENTRY.pack(digest, len(data))))
    literal(size)
    recipe.extend(packer.compress(_LAST + _END.pack(whole.digest(), size)))
    recipe.extend(packer.flush())
    return Plan(list(contents.values()), bytes(recipe))


def _exactly(source: Any, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        piece = source.read(size - len(data))
        if not piece:
            raise EOFError("the file is shorter than its archive says")
        data += piece
    return bytes(data)


def pack(tar: Path, batch: Sequence[Content]) -> bytes:
    """The input of the `put` of `batch`: each content after its SHA-256 and size, compressed. In the pool."""
    packer, out = zlib.compressobj(LEVEL), bytearray()
    with tar.open("rb") as source:
        for content in batch:
            source.seek(content.offset)
            out += packer.compress(_ENTRY.pack(content.digest, content.size))
            out += packer.compress(_exactly(source, content.size))
    return bytes(out + packer.flush())


# -- the target -------------------------------------------------------------------------------------------------------


class _Inflated:
    """The plain bytes of a compressed file, read with a bound: never more than `limit` in all."""

    def __init__(self, source: BinaryIO, limit: int) -> None:
        self.source = source
        self.left = limit
        self.packer = zlib.decompressobj()

    def read(self, size: int) -> bytes:
        while not self.packer.eof:
            data = self.packer.unconsumed_tail or self.source.read(_READ)
            if not data:
                break
            found = self.packer.decompress(data, size)
            if found:
                self.left -= len(found)
                if self.left < 0:
                    raise PiecesInvalid("size")
                return found
        return b""


@dataclass(frozen=True)
class _Held:
    file: Path
    offset: int
    size: int


@dataclass
class Task:
    """What the device keeps of one task's contents (module docstring). Its tables change in the event loop only; the
    file work runs in the pool on what it was handed."""

    task_id: str
    scratch: Path
    clock: Callable[[], float]
    used: float
    directory: Path | None = None
    """Where the batches lie, from the first one on."""
    held: dict[bytes, _Held] = field(default_factory=dict)
    files: OrderedDict[Path, tuple[int, list[bytes]]] = field(default_factory=OrderedDict)
    """Per batch file its bytes and contents, the oldest first."""
    made: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    """One batch is taken at a time, also when several placements of the task run here."""

    @property
    def size(self) -> int:
        return sum(size for size, _digests in self.files.values())

    def seal(self) -> sealfile.Seal | None:
        """The seal of the kept batches, read anew at each use; None: there are none, or the task's wipe took them, and
        then they are forgotten here as well."""
        found = None if self.directory is None else sealfile.seal_for(self.directory)
        if found is None:
            self.directory = None
            self.held.clear()
            self.files.clear()
        return found

    async def have(self, stdin: Path) -> bytes:
        self.used = self.clock()
        asked = await bulkio.run(sealfile.read_bytes, stdin)
        if len(asked) % DIGEST:
            raise PiecesInvalid("digests")
        self.seal()
        return bytes(asked[start : start + DIGEST] in self.held for start in range(0, len(asked), DIGEST))

    async def put(self, stdin: Path) -> None:
        async with self.lock:
            self.used = self.clock()
            seal = self.seal()
            if self.directory is None or seal is None:
                name = f"pieces-{self.task_id}-"
                self.directory = await bulkio.run(bulkio.make_scratch, self.scratch, self.task_id, name)
                seal = sealfile.seal_for(self.directory)
                if seal is None:
                    raise PieceMissing("wiped")
            self.made += 1
            path = self.directory / f"{self.made}"
            found = await bulkio.run(_unpacked, stdin, path, seal)
            fresh = {digest: held for digest, held in found.items() if digest not in self.held}
            self.held.update(fresh)
            self.files[path] = (sum(held.size for held in found.values()), list(fresh))
            while self.size > TASK_BYTES and len(self.files) > 1:
                oldest, (_size, digests) = self.files.popitem(last=False)
                for digest in digests:
                    del self.held[digest]
                await bulkio.run(functools.partial(oldest.unlink, missing_ok=True))

    async def build(self, stdin: Path, out: Path, seal: sealfile.Seal) -> None:
        """The tar of the recipe `stdin` as the new file `out`, sealed with the task's `seal`; `PieceMissing` when it
        cannot be built."""
        self.used = self.clock()
        await bulkio.run(_built, stdin, out, seal, dict(self.held))
        self.used = self.clock()


def _unpacked(stdin: Path, path: Path, seal: sealfile.Seal) -> dict[bytes, _Held]:
    """Write the contents of a `put` one after the other to the new file `path`; where each lies. Nothing of a batch
    that is not whole and right stays."""
    found: dict[bytes, _Held] = {}
    try:
        with sealfile.open_read(stdin) as source, sealfile.open_write(path, seal) as out:
            plain = _Inflated(source, 2 * (BATCH + PIECE))
            offset = 0
            while head := plain.read(1):
                digest, size = _ENTRY.unpack(head + _exactly(plain, _ENTRY.size - 1))
                if not 0 < size <= PIECE:
                    raise PiecesInvalid("size")
                data = _exactly(plain, size)
                if hashlib.sha256(data).digest() != digest:
                    raise PiecesInvalid("digest")
                out.write(data)
                found[digest] = _Held(path, offset, size)
                offset += size
            if not plain.packer.eof:
                raise PiecesInvalid("cut")
    except BaseException as error:
        path.unlink(missing_ok=True)
        if isinstance(error, (EOFError, zlib.error)):
            raise PiecesInvalid("batch") from None
        raise
    return found


class _Readers:
    """The batch files a recipe reads from, the last few kept open: its contents mostly lie one after the other."""

    OPEN = 8

    def __init__(self, seal: sealfile.Seal | None) -> None:
        self.seal = seal
        self.files: OrderedDict[Path, BinaryIO] = OrderedDict()

    def read(self, held: _Held) -> bytes:
        file = self.files.get(held.file)
        if file is None:
            file = self.files[held.file] = sealfile.open_read(held.file, self.seal)
            if len(self.files) > self.OPEN:
                self.files.popitem(last=False)[1].close()
        self.files.move_to_end(held.file)
        file.seek(held.offset)
        return _exactly(file, held.size)

    def close(self) -> None:
        for file in self.files.values():
            file.close()


def _built(stdin: Path, path: Path, seal: sealfile.Seal, held: dict[bytes, _Held]) -> None:
    whole, size = hashlib.sha256(), 0
    readers = _Readers(seal)
    try:
        with sealfile.open_read(stdin) as source, sealfile.open_write(path, seal) as out:
            plain = _Inflated(source, MAX_TAR)
            while (kind := _exactly(plain, 1)) != _LAST:
                if kind == _CONTENT:
                    digest, length = _ENTRY.unpack(_exactly(plain, _ENTRY.size))
                    found = held.get(digest)
                    if found is None or found.size != length:
                        raise PieceMissing("content")
                    data = readers.read(found)
                elif kind == _LITERAL:
                    (length,) = _SIZE.unpack(_exactly(plain, _SIZE.size))
                    if length > PIECE:
                        raise PieceMissing("recipe")
                    data = _exactly(plain, length)
                else:
                    raise PieceMissing("recipe")
                size += len(data)
                if size > MAX_TAR:
                    raise PieceMissing("size")
                whole.update(data)
                out.write(data)
            if _END.unpack(_exactly(plain, _END.size)) != (whole.digest(), size):
                raise PieceMissing("digest")
    except (EOFError, zlib.error, FileNotFoundError, PiecesInvalid):
        raise PieceMissing("recipe") from None  # a batch file dropped meanwhile counts as a missing content
    finally:
        readers.close()


class Store:
    """The contents this device keeps, per task (module docstring)."""

    def __init__(self, scratch: Path, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.scratch = scratch
        self.clock = clock
        self.tasks: dict[str, Task] = {}
        self.serving: dict[str, int] = {}
        """The placements of each task that run here now: its contents stay."""

    async def open(self, task_id: str) -> Task:
        """The task's contents for a placement that starts here; `close` when it ended."""
        self.serving[task_id] = self.serving.get(task_id, 0) + 1
        found = self.tasks.setdefault(task_id, Task(task_id, self.scratch, self.clock, self.clock()))
        await self.sweep()
        return found

    def close(self, task_id: str) -> None:
        left = self.serving.pop(task_id) - 1
        if left > 0:
            self.serving[task_id] = left

    async def sweep(self) -> None:
        """Drop the contents of tasks without a placement here: those unused for `KEEP_SECONDS`, then the longest unused
        ones beyond `DEVICE_BYTES`."""
        now, total = self.clock(), sum(task.size for task in self.tasks.values())
        for task_id, task in sorted(self.tasks.items(), key=lambda item: item[1].used):
            kept = task.seal() is not None and now - task.used <= KEEP_SECONDS and total <= DEVICE_BYTES
            if kept or task_id in self.serving or task_id not in self.tasks:
                continue
            total -= task.size
            del self.tasks[task_id]
            if task.directory is not None:
                await bulkio.run(bulkio.remove_scratch, task.directory)
