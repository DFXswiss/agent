"""The hub's store for large bytes, outside the database (ADR-5846).

The database keeps the reference, the hash and the state of what is stored; the bytes lie here. Everything the store
holds is ciphertext or another value the hub received as it is, so the store holds and needs no key. Any package of
the hub may use it; it imports none of them.

**Kinds** (`KINDS`): every stored value belongs to a kind, a namespace of its own with its own rows, sweep, check and
figures. `context` - the pieces of context objects (`hub.context_chunk`, `agent_hub.contexts.store`) - is the only kind
in use. A further kind is one entry of `KINDS` with the two statements that read its rows.

**Two forms, one key.** A stored value is named by `(kind, name, index)`:

- a *piece of a chunked object*: `name` is the ID of the object (a UUID in lower case) and `index` its position;
- *one whole value addressed by its hash*: `name` is the SHA-256 of the bytes in lower-case hex and `index` is 0
  (`put_whole`, `get_whole`). Two rows that hold the same value name the same file, and the file stays while one of
  them names it.

Both are the same calls, the same files and the same passes; only the name differs.

**Interface** (`Store`): `put` writes one value, `get` reads one, `has` says whether its bytes are there and how many,
`forget` sets one aside whose row is gone, `recall` takes one back whose row is there again, `drop` removes one set
aside. No call decides anything: the callers decide by the rows (`agent_hub.storage.blob_check`).

**Backing** (`DirectoryStore`): a directory of the hub's data volume, `AGENT_HUB_BLOB_STORE_DIR`. The hub has no
object store, and the decision adds no service and no vendor.

    <root>/v1/<kind>/<xx>/<name>/<index, 8 digits>          the bytes of one value
    <root>/v1/<kind>/<xx>/<name>/<index, 8 digits>.orphan   a value set aside (`forget`), kept `ORPHAN_KEEP_SECONDS`
    <root>/v1/<kind>/<xx>/<name>/.tmp-<random>              a write that has not been renamed yet

`<xx>` are the last two hex digits of the name: the random part of a UUIDv7, whose first digits are a time, and two
digits of a hash. So the 256 directories of a kind fill evenly, and one of them is listed in one call.

**Write** (`put`): the name's directory is made where it is missing (mode 0700, the root never), and its parents are
synced before the first value this process writes into it. The bytes go to a temporary name in that directory (mode
0600), are synced (`fsync`), and are renamed onto the value's name in one step; then the directory is synced. A reader
never sees half a value, and after `put` returns the value survives a crash of the host. The caller writes the row
only then, so a row never names bytes that are not there; a crash in between leaves a file without a row, which the
sweep finds. A value is at most `LARGEST_BYTES`, so one call reads or writes a bounded number of bytes.

**Set aside, not deleted**: the sweep renames a file without a row to `.orphan` and sets its time to that moment; it
removes it `ORPHAN_KEEP_SECONDS` later. Until then `get` still finds it, and `recall` takes it back. That window is
what a backup needs: a copy of this directory taken within it after a snapshot of the database holds the bytes of
every row of that snapshot (ADR-5846 section 6).

**Start** (`unusable`): the hub does not start without a directory it can write and sync; there is no fallback to the
database for new bytes.

**Figures** (`FIGURES`): what the passes found per kind, kept in the process for `agent_hub.prom`
(`agent_hub.storage.textfile`); cumulative since its start or of the last complete round, never a fact of the database.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol

from agent_hub.crypto import context

VARIABLE = "AGENT_HUB_BLOB_STORE_DIR"
"""The setting that names the directory (`agent_hub.config.BLOB_STORE_DIR` is the same name)."""
LAYOUT = "v1"
SHARDS = 256
ORPHAN_SUFFIX = ".orphan"
TMP_PREFIX = ".tmp-"
ORPHAN_KEEP_SECONDS = 24 * 3600.0
"""How long a value set aside is kept before the sweep removes it: the window of a backup and of a wrong removal."""
TMP_KEEP_SECONDS = 3600.0
"""A temporary file older than this belongs to a write that ended without its rename (a crash)."""
LARGEST_BYTES = context.CHUNK_CT_BYTES
"""The largest value the store takes or returns: the largest sealed chunk (2 MiB and 28 bytes)."""
COLUMN = "column"
"""The `place` of a row whose bytes lie in a column of the database (stored before ADR-5846)."""
STORE = "store"
"""The `place` of a row whose bytes lie here."""
LOCK_KEY = 742180236
"""First key of the two-key advisory lock of one name of one kind (`hold`)."""
ENTERED_MAX = 4096
"""The most directories `_ENTERED` remembers; forgetting one costs its next write four syncs of directories."""
_ENTERED: set[Path] = set()
"""The directories of names whose entries, up to the root, this process has synced (`DirectoryStore.put`)."""
_INDEX_RE = re.compile(r"[0-9]{8}")
_NAME_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{64}")


@dataclass(frozen=True)
class Kind:
    """One namespace of the store and the two statements that read its rows (module docstring)."""

    name: str
    referenced: str
    """`(name, index)` of every row that names bytes of the store for one of the names `%(names)s` (a text array):
    live rows, and archived rows for as long as the archive keeps them."""
    page: str
    """`(name, index, place, size)` of at most `%s` live rows after the row `(%s name, %s index)`, in that order."""
    first: tuple[str, int]
    """A position before every row of `page`."""


CONTEXT = Kind(
    name="context",
    referenced=(
        "SELECT c.object_id::text, c.chunk_index FROM hub.context_chunk c"
        " WHERE c.object_id = ANY(%(names)s::uuid[]) AND c.place = 'store'"
        " UNION ALL SELECT r.object_id::text, r.chunk_index FROM hub.context_chunk_removed r"
        " WHERE r.object_id = ANY(%(names)s::uuid[]) AND r.place = 'store'"
    ),
    page=(  # ordered by the column of the table, not by the text of the answer, which no index holds
        "SELECT c.object_id::text, c.chunk_index, c.place, COALESCE(c.size, octet_length(c.ct))"
        " FROM hub.context_chunk c WHERE (c.object_id, c.chunk_index) > (%s::uuid, %s)"
        " ORDER BY c.object_id, c.chunk_index LIMIT %s"
    ),
    first=("00000000-0000-0000-0000-000000000000", -1),
)
"""The pieces of context objects (`agent_hub.contexts.store`)."""
KINDS = MappingProxyType({CONTEXT.name: CONTEXT})
"""Every kind of the store by its name; the passes and the figures work through them one by one."""


class StoreError(Exception):
    """A failure of the store; the message never holds stored bytes."""


class NotConfigured(StoreError):
    """The hub process has no store (`AGENT_HUB_BLOB_STORE_DIR` is not set): nothing is written or read."""


class Missing(StoreError):
    """A row names bytes that are not in the store."""


class Damaged(StoreError):
    """Stored bytes do not have the size or the SHA-256 their row names."""


def _named(kind: str, name: str, index: int) -> None:
    """Refuse a key that is none of the store's: nothing of a caller ever becomes another path."""
    if kind not in KINDS or _NAME_RE.fullmatch(name) is None or not 0 <= index < 10**8:
        raise StoreError("the key of a stored value is a known kind, a UUID or SHA-256 name and an index")


class Store(Protocol):
    """Where the bytes lie (module docstring)."""

    def put(self, kind: str, name: str, index: int, data: bytes) -> None:
        """Write the bytes of one value durably; an earlier file of that key is replaced in one step."""

    def get(self, kind: str, name: str, index: int) -> bytes:
        """The bytes of one value, also of one set aside; `Missing` when there are none."""

    def has(self, kind: str, name: str, index: int) -> int | None:
        """The number of bytes of one value that is not set aside, None when it is not there."""

    def forget(self, kind: str, name: str, index: int, now: float) -> bool:
        """Set a value aside at Unix time `now`; False when it was not there."""

    def recall(self, kind: str, name: str, index: int) -> bool:
        """Take a value back that was set aside; False when none was set aside."""

    def drop(self, kind: str, name: str, index: int) -> int:
        """Remove a value that was set aside; its bytes, 0 when none was set aside."""


def _sync_dir(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_synced(directory: Path, target: Path, data: bytes) -> None:
    """`data` under `target` in `directory`: temporary name, `fsync`, rename, `fsync` of the directory."""
    descriptor, temporary = tempfile.mkstemp(prefix=TMP_PREFIX, dir=directory)
    try:
        try:
            view = memoryview(data)
            written = 0
            while written < len(view):
                written += os.write(descriptor, view[written:])
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.replace(temporary, target)
    except BaseException:
        with suppress(OSError):
            os.unlink(temporary)
        raise
    _sync_dir(directory)


@dataclass(frozen=True)
class Entry:
    """One file of a name's directory, as the sweep reads it."""

    name: str
    size: int
    mtime: float

    @property
    def index(self) -> int | None:
        """The index of the value the file holds, None for a temporary file and any other name."""
        stem = self.name.removesuffix(ORPHAN_SUFFIX)
        return int(stem) if _INDEX_RE.fullmatch(stem) is not None else None

    @property
    def orphan(self) -> bool:
        return self.name.endswith(ORPHAN_SUFFIX)

    @property
    def temporary(self) -> bool:
        return self.name.startswith(TMP_PREFIX)


@dataclass(frozen=True)
class DirectoryStore:
    """The store in a directory (module docstring); `root` is `AGENT_HUB_BLOB_STORE_DIR`."""

    root: Path

    @property
    def base(self) -> Path:
        return self.root / LAYOUT

    def shard(self, kind: str, number: int) -> Path:
        return self.base / kind / f"{number:02x}"

    def directory(self, kind: str, name: str) -> Path:
        return self.base / kind / name[-2:] / name

    def path(self, kind: str, name: str, index: int) -> Path:
        return self.directory(kind, name) / f"{index:08d}"

    def _orphan(self, kind: str, name: str, index: int) -> Path:
        return self.directory(kind, name) / f"{index:08d}{ORPHAN_SUFFIX}"

    def put(self, kind: str, name: str, index: int, data: bytes) -> None:
        _named(kind, name, index)
        if not 0 < len(data) <= LARGEST_BYTES:
            raise StoreError("a stored value is from 1 byte to the largest sealed chunk")
        _write_synced(self._entered(kind, name), self.path(kind, name, index), data)

    def _entered(self, kind: str, name: str) -> Path:
        """The directory of a name, there and with its entry on the disk. A directory that is already there may be one
        whose maker ended before it synced the parents, so this process syncs them once for each name it writes
        (`_ENTERED`) and not only for a directory it made. The root itself is never made: a volume that is not mounted
        fails the write."""
        directory = self.directory(kind, name)
        parents = (directory.parent, directory.parent.parent, self.base, self.root)
        made = False
        for path in (self.base, directory.parent.parent, directory.parent, directory):
            with suppress(FileExistsError):
                os.mkdir(path, 0o700)
                made = True
        if made or directory not in _ENTERED:
            for parent in parents:
                _sync_dir(parent)
            if len(_ENTERED) >= ENTERED_MAX:
                _ENTERED.clear()
            _ENTERED.add(directory)
        return directory

    def get(self, kind: str, name: str, index: int) -> bytes:
        _named(kind, name, index)
        path, orphan = self.path(kind, name, index), self._orphan(kind, name, index)
        for place in (path, orphan, path):  # the last one: a value taken back (`recall`) between the two looks
            try:
                with open(place, "rb") as file:
                    data = file.read(LARGEST_BYTES + 1)
            except FileNotFoundError:
                continue
            if len(data) > LARGEST_BYTES:
                raise Damaged("a file of the store is larger than the largest stored value")
            return data
        raise Missing("the bytes of a stored value are not in the store")

    def has(self, kind: str, name: str, index: int) -> int | None:
        _named(kind, name, index)
        try:
            return os.stat(self.path(kind, name, index)).st_size
        except FileNotFoundError:
            return None

    def forget(self, kind: str, name: str, index: int, now: float) -> bool:
        _named(kind, name, index)
        path = self.path(kind, name, index)
        try:
            os.utime(path, (now, now))
            os.replace(path, self._orphan(kind, name, index))
        except FileNotFoundError:
            return False
        return True

    def recall(self, kind: str, name: str, index: int) -> bool:
        _named(kind, name, index)
        try:
            os.replace(self._orphan(kind, name, index), self.path(kind, name, index))
        except FileNotFoundError:
            return False
        _sync_dir(self.directory(kind, name))
        return True

    def drop(self, kind: str, name: str, index: int) -> int:
        _named(kind, name, index)
        path = self._orphan(kind, name, index)
        try:
            size = os.stat(path).st_size
            os.unlink(path)
        except FileNotFoundError:
            return 0
        return size

    def names(self, kind: str, number: int, after: str, count: int) -> list[str]:
        """At most `count` names of the shard `number` of a kind that sort after `after`, in their order. A name that
        is neither a UUID nor a SHA-256 is left out; it is none of the store's."""
        try:
            with os.scandir(self.shard(kind, number)) as found:
                names = sorted(item.name for item in found if item.name > after and _NAME_RE.fullmatch(item.name))
        except FileNotFoundError:
            return []
        return names[:count]

    def entries(self, kind: str, name: str) -> list[Entry]:
        """The files of one name's directory, by file name; none when the directory is gone."""
        listed: list[Entry] = []
        try:
            with os.scandir(self.directory(kind, name)) as found:
                for item in found:
                    with suppress(FileNotFoundError):  # renamed or removed while the directory is read
                        state = item.stat(follow_symlinks=False)
                        listed.append(Entry(item.name, state.st_size, state.st_mtime))
        except FileNotFoundError:
            return []
        return sorted(listed, key=lambda entry: entry.name)

    def remove_temporary(self, kind: str, name: str, file_name: str) -> None:
        """Remove a temporary file of a name's directory (a write that ended without its rename)."""
        if file_name.startswith(TMP_PREFIX) and "/" not in file_name:
            with suppress(FileNotFoundError):
                os.unlink(self.directory(kind, name) / file_name)

    def remove_empty(self, kind: str, name: str) -> bool:
        """Remove the directory of a name when it holds nothing; False when it holds something or is gone."""
        try:
            os.rmdir(self.directory(kind, name))
        except OSError:
            return False
        return True


def put_whole(store: Store, kind: str, data: bytes) -> str:
    """Store one whole value under the SHA-256 of its bytes (module docstring); that name, for the row to keep. The
    caller holds the name (`hold`) from before this call until its row is committed, as for a piece."""
    name = whole_name(data)
    store.put(kind, name, 0, data)
    return name


def get_whole(store: Store, kind: str, name: str) -> bytes:
    """The whole value stored under its SHA-256 `name`; `Damaged` when the bytes do not have that hash."""
    return checked(store.get(kind, name, 0), bytes.fromhex(name), None)


def whole_name(data: bytes) -> str:
    """The name `put_whole` stores `data` under, for a caller that holds the name before it writes."""
    return hashlib.sha256(data).hexdigest()


def hold(connection: Any, kind: str, name: str) -> None:
    """Hold one name of a kind until the caller's transaction ends. A write takes it before it writes the bytes and
    keeps it until its row is committed; the sweep takes it before it judges the name's files by the rows. So the sweep
    never sets a file aside whose row is about to be committed, and a write never meets a directory the sweep
    removes."""
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s, hashtext(%s))", (LOCK_KEY, f"{kind}/{name}"))


def unusable(root: Path | None) -> str | None:
    """Why the hub cannot start with the store in `root`, None when it can: the setting is there, the directory
    exists, and a file can be written, synced, renamed and removed in it. The message names the setting and the kind
    of the failure, never a path."""
    if root is None:
        return f"{VARIABLE} is not set: the hub stores large bytes outside the database (ADR-5846)"
    store = DirectoryStore(root)
    probe = store.base / f"{TMP_PREFIX}start-{os.getpid()}"
    try:
        store.base.mkdir(0o700, exist_ok=True)
        _write_synced(store.base, probe, b"agent-hub")
        os.unlink(probe)
    except OSError as error:
        return f"{VARIABLE} is not a directory the hub can write and sync ({type(error).__name__})"
    return None


def of(root: Path | None) -> Store:
    """The store of a hub process whose configuration names `root`; `NotConfigured` without one, so nothing falls
    back to the database."""
    if root is None:
        raise NotConfigured(f"{VARIABLE} is not set")
    return DirectoryStore(root)


def checked(data: bytes, sha256: bytes, size: int | None) -> bytes:
    """`data` when it has the size and the SHA-256 its row names, else `Damaged`. `size` None: a row that names no
    size (one of before ADR-5846, or a whole value, whose name is its hash)."""
    if size is not None and len(data) != size:
        raise Damaged("stored bytes do not have the size their row names")
    if hashlib.sha256(data).digest() != sha256:
        raise Damaged("stored bytes do not have the SHA-256 their row names")
    return data


_COUNTERS = MappingProxyType(
    {
        "read_failures": "Reads of a stored value whose bytes were missing or damaged.",
        "orphans_set_aside": "Files without a row that the sweep set aside.",
        "orphans_removed": "Files set aside that the sweep removed after their keep time.",
        "orphan_bytes_removed": "Bytes of the files the sweep removed.",
        "recalled": "Values set aside that were taken back because their row is there.",
        "temporary_removed": "Temporary files of ended writes that the sweep removed.",
    }
)
_GAUGES = MappingProxyType(
    {
        "missing": "Rows whose bytes are not in the store, of the last complete round of the check.",
        "wrong_size": "Rows whose file has another size than the row names, of that round.",
        "rows_in_store": "Rows whose bytes lie in the store, of that round.",
        "bytes_in_store": "Bytes of those rows by their sizes, of that round.",
        "rows_in_column": "Rows whose bytes still lie in a column of the database, of that round.",
        "bytes_in_column": "Bytes of those rows, of that round.",
        "files": "Files of values in the store directory, of the last complete round of the sweep.",
        "file_bytes": "Bytes of those files, of that round.",
        "orphan_files": "Files set aside in the store directory, of that round.",
    }
)


@dataclass
class Figures:
    """What the passes of `agent_hub.storage.blob_check` found per kind (module docstring); thread-safe."""

    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    counters: dict[tuple[str, str], int] = field(default_factory=dict)
    gauges: dict[tuple[str, str], int] = field(default_factory=dict)

    def add(self, kind: str, name: str, count: int = 1) -> None:
        with self._lock:
            self.counters[kind, name] = self.counters.get((kind, name), 0) + count

    def set(self, kind: str, values: dict[str, int]) -> None:
        with self._lock:
            self.gauges.update({(kind, name): value for name, value in values.items()})

    def read(self) -> tuple[dict[tuple[str, str], int], dict[tuple[str, str], int]]:
        with self._lock:
            return dict(self.counters), dict(self.gauges)

    def reset(self) -> None:
        with self._lock:
            self.counters.clear()
            self.gauges.clear()

    def lines(self) -> list[str]:
        """The lines of `agent_hub.prom`: every counter of every kind from zero on, a gauge only once its round was
        complete."""
        counters, gauges = self.read()
        lines: list[str] = []
        for name, text in _COUNTERS.items():
            metric = f"agent_hub_blob_store_{name}_total"
            lines += [f"# HELP {metric} {text}", f"# TYPE {metric} counter"]
            lines += [f'{metric}{{kind="{kind}"}} {counters.get((kind, name), 0)}' for kind in KINDS]
        for name, text in _GAUGES.items():
            metric = f"agent_hub_blob_store_{name}"
            lines += [f"# HELP {metric} {text}", f"# TYPE {metric} gauge"]
            lines += [f'{metric}{{kind="{kind}"}} {gauges[kind, name]}' for kind in KINDS if (kind, name) in gauges]
        return lines


FIGURES = Figures()
"""The figures of this hub process."""
