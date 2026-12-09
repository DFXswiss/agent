"""Task keys: the per-task key that seals a task's operation results at rest, destroyed by the task's wipe (ADR-776
section 2a, crypto-shredding).

A deleted row stays in PostgreSQL as a dead row version in the data files, in the WAL and in a copy of the store until
the space is reused; nothing deletes those bytes on demand. So what the runner keeps in plaintext of a task's operation
results never reaches PostgreSQL: it is sealed with a key of that task (`seal`), and the wipe destroys the key
(`destroy`), so every copy of the ciphertext - live row, dead row version, WAL record, the store's clone before an
update (`install.update`) - can no longer be opened.

- The key is 32 random bytes in `<home>/keys/tasks/<task_id>.key` (mode 0600, directory 0700), outside the store: no
  row, WAL record or clone of the store holds it. It is made on the first seal of the task (`key(create=True)`),
  written atomically and synced; two writers keep the first one's key (`identity.write_new_file`).
- `seal(task_id, context, plaintext)` = `crypto.storage.seal_local(key, "task", context, plaintext)`: AES-256-GCM with a
  random nonce and the row named in the AAD, as the runner's other local sealing.
- `destroy(task_id)` forgets the key, removes the file's name and syncs the directory, then overwrites the removed
  file's bytes with zeros through its open descriptor and syncs them - under the lock `key` takes to read a file, so
  no reader caches a half-destroyed key, and a file of zeros is refused (`task_key_invalid`). On a copy-on-write file
  system (APFS) the overwrite may land in new blocks, so the old 32 bytes can stay in free space until reused; that is
  32 random bytes among the disk's free blocks, not the results (ADR-776 section 4).
- `open(task_id, context, blob)` raises `KeyGone` when the task has no key (wiped, or never sealed) and `decrypt_failed`
  for a blob of another key (a store restored from before a wipe: the task's next key is another one).

The daemon installs one `TaskKeys` for its home (`install`, `lifecycle`); the operation rows (`operations.records`) and
the wipe use `current()`. Every file access runs in the bulk-file pool, never on the event loop and never while a
writer's transaction is open: the pipeline loads the key before its transaction (`records.task_key`), and a key once
read stays in this process's memory (`cached`) until `destroy` forgets it.
"""

from __future__ import annotations

import os
import re
import secrets
import threading
from pathlib import Path

from agent_runner.crypto import storage
from agent_runner.errors import RunnerError
from agent_runner.identity import KEYS_DIR, ensure_private_dir, write_new_file

TASKS_DIR = "tasks"
"""`<home>/keys/tasks`."""
KEY_BYTES = 32
PURPOSE = "task"
_TASK_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class KeyGone(Exception):
    """The task has no key (any more): what was sealed with it cannot be opened."""


class TaskKeys:
    """The task keys below one directory (module docstring)."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self._known: dict[str, bytes] = {}
        """The keys read or made by this process (`cached`), so a seal or open after the first does no file work."""
        self._lock = threading.Lock()
        """Held while a key is read or made from its file and while one is destroyed (they run in pool threads)."""

    @classmethod
    def for_home(cls, home: Path) -> TaskKeys:
        return cls(Path(home) / KEYS_DIR / TASKS_DIR)

    def path(self, task_id: str) -> Path:
        if not isinstance(task_id, str) or not _TASK_RE.fullmatch(task_id):
            raise ValueError("task ID must be a lower-case UUID")
        return self.directory / f"{task_id}.key"

    def tasks(self) -> list[str]:
        """The tasks this device holds a key of (file work: in the bulk-file pool). Only a missing directory means no
        keys; an unreadable one raises, on every Python version (`os.scandir`, not `Path.is_dir`)."""
        try:
            with os.scandir(self.directory) as entries:
                names = [entry.name.removesuffix(".key") for entry in entries if entry.name.endswith(".key")]
        except FileNotFoundError:
            return []
        return sorted(name for name in names if _TASK_RE.fullmatch(name))

    def warm(self) -> int:
        """Read every key into memory (the daemon's start, off the event loop): a writer in a transaction then finds
        the key of a task it already wrote for (`cached`). Returns the number of keys."""
        for task_id in self.tasks():
            self.key(task_id, create=False)
        return len(self._known)

    def cached(self, task_id: str) -> bytes | None:
        """The task's key when this process already read or made it, without file work; else None."""
        return self._known.get(task_id)

    def key(self, task_id: str, *, create: bool) -> bytes | None:
        """The task's key; with `create` a new one when it has none (module docstring), else None. File work: call it
        in the bulk-file pool (`operations.records.task_key`)."""
        found = self.cached(task_id)
        if found is not None:
            return found
        with self._lock:  # never between `destroy`'s forgetting and removing the file
            found = self.cached(task_id) or self._file_key(task_id, create=create)
            if found is not None:
                self._known[task_id] = found
        return found

    def _file_key(self, task_id: str, *, create: bool) -> bytes | None:
        path = self.path(task_id)
        found = _read(path)
        if found is not None or not create:
            return found
        ensure_private_dir(self.directory.parent)
        ensure_private_dir(self.directory)
        try:
            write_new_file(path, secrets.token_bytes(KEY_BYTES))
        except RunnerError as exc:
            if exc.code != "identity_exists":
                raise
        _sync_dir(self.directory)
        made = _read(path)
        assert made is not None
        return made

    def seal(self, task_id: str, context: str, plaintext: bytes) -> bytes:
        key = self.key(task_id, create=True)
        assert key is not None
        return storage.seal_local(key, PURPOSE, context, plaintext)

    def open(self, task_id: str, context: str, blob: bytes) -> bytes:
        key = self.key(task_id, create=False)
        if key is None:
            raise KeyGone(task_id)
        return storage.open_local(key, PURPOSE, context, blob)

    def destroy(self, task_id: str) -> bool:
        """Forget the task's key, remove its file and then overwrite and sync the removed file's bytes through the
        descriptor still open; False when it had none (module docstring). Under the same lock as `key`, and the name
        goes first: no reader ever finds the file half overwritten, and a crash leaves no file of zeros behind."""
        path = self.path(task_id)
        with self._lock:
            self._known.pop(task_id, None)
            try:
                fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
            except FileNotFoundError:
                return False
            try:
                path.unlink()
                _sync_dir(self.directory)
                size = max(os.fstat(fd).st_size, KEY_BYTES)
                os.pwrite(fd, bytes(size), 0)
                os.fsync(fd)
            finally:
                os.close(fd)
        return True


def _read(path: Path) -> bytes | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        found = handle.read()
    if len(found) != KEY_BYTES or found == bytes(KEY_BYTES):  # all zeros: never a key (an older `destroy`)
        raise RunnerError("task_key_invalid", path.name)
    return found


def _sync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


_current: TaskKeys | None = None


def install(keys: TaskKeys | None) -> None:
    """The task keys of this process (the daemon's home; tests their own directory); None removes them."""
    global _current  # noqa: PLW0603 - one store and one home per process
    _current = keys


def current() -> TaskKeys:
    if _current is None:
        raise RunnerError("task_keys_missing")
    return _current
