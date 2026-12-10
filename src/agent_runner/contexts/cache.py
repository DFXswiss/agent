"""The local encrypted checkpoint cache `<home>/contexts/` (ADR-072 section 4).

`<home>/contexts/<object_id>/<index>` holds the sealed chunks exactly as they are uploaded (nonce and ciphertext; the
manifest and signature are in `runner.context_object`). Directories are 0700, files 0600 and written atomically
(temporary name, then `rename`), so a crash never leaves a short chunk under its final name. Plaintext is never written
here.

A chunk is sealed with the workgroup's epoch key, which the device keeps after a task's wipe; a removed chunk's bytes
stay on the disk until its blocks are reused. So each chunk is stored sealed once more with the key of its task
(`taskkeys`, purpose `task`, context `context_chunk:<object>:<index>`): once the wipe destroyed that key, no copy of a
cached chunk - the removed file, its blocks in free space - opens with any key the device holds (ADR-776 section 2b).
The stored form is `MAGIC` and the sealed chunk; a chunk that does not open (the key is gone) reads as missing. A chunk
cached before this change has no `MAGIC` and is read as it is, so an upload pending across the update still completes;
it goes with its object (eviction, or the wipe of its task).
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from agent_runner import taskkeys
from agent_runner.crypto.errors import CryptoError
from agent_runner.identity import ensure_private_dir

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MAGIC = b"agent-task-sealed-chunk:1\n"
"""The start of a chunk stored under its task's key; a chunk cached before has none (it starts with a random nonce)."""


def _context(object_id: str, index: int) -> str:
    """The AAD context of a cached chunk under its task's key: the object and the index, so a chunk moved to another
    name does not open."""
    return f"context_chunk:{object_id}:{index}"


class Cache:
    def __init__(self, root: Path) -> None:
        self.root = root

    def directory(self, object_id: str) -> Path:
        if not _UUID_RE.fullmatch(object_id):
            raise ValueError("object id")
        return self.root / object_id

    def write_chunk(self, task_id: str, object_id: str, index: int, data: bytes) -> None:
        """Store the chunk sealed once more with the key of its task (`_context`, module docstring)."""
        stored = MAGIC + taskkeys.current().seal(task_id, _context(object_id, index), data)
        directory = self.directory(object_id)
        ensure_private_dir(directory)
        final = directory / str(index)
        partial = directory / f".{index}.part"
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            view = memoryview(stored)
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(partial, final)

    def read_chunk(self, task_id: str, object_id: str, index: int) -> bytes | None:
        """The stored chunk, None when it is missing (removed, never written) or no longer opens (its task's key is
        gone: wiped) - the caller fetches it from the hub or refuses the upload as for a missing chunk. A chunk
        without `MAGIC` was cached before this change and is returned as it is (module docstring)."""
        try:
            fd = os.open(self.directory(object_id) / str(index), os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            return None
        with os.fdopen(fd, "rb") as handle:
            stored = handle.read()
        if not stored.startswith(MAGIC):
            return stored
        try:
            return taskkeys.current().open(task_id, _context(object_id, index), stored[len(MAGIC) :])
        except (taskkeys.KeyGone, CryptoError):
            return None

    def remove(self, object_id: str) -> None:
        shutil.rmtree(self.directory(object_id), ignore_errors=True)
