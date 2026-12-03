"""Workspace scanner of the control process (05-runner.md sections 5.5 and 6.4; 03-api.md section 7.2 ``session.file``).

The control process (root) reads the session's workspace ``/srv/sessions/<id>/work``. The session owns that tree, so
every access goes through directory file descriptors opened with ``O_NOFOLLOW`` from the root-owned session base
(``open_dir``, ``open_file``): a symlink or a swapped directory never leads root code outside the workspace, and
only regular files owned by the session user are read. Symlinks, devices, FIFOs and ``.git`` segments (not allowed in
a ``rel_path``) are skipped.

``WorkspaceScanner``:

* ``start()`` - loads the index file ``<base>/capture-index.json`` (root 0600, written after every change, so a
  restart of the control process reports what changed meanwhile) or, without one, takes the current tree as the
  baseline without reporting it (files the runner imported before the agent started are not session changes);
  ``True`` when it loaded the index
* ``scan()`` - one full walk: compares mtime and size with the index; a changed file of at most
  ``HASH_LIMIT`` bytes is hashed (SHA-256) and reported when its content differs; larger files are neither hashed
  nor reported (05 section 6.4). New files are ``write``, changed ones ``edit``, vanished ones ``delete``.
  Deletions are only reported after a complete walk (at most ``MAX_ENTRIES`` entries, ``MAX_DEPTH`` levels). The
  capture walks after a start from an index, every ``RECONCILE_SECONDS`` (a reconciliation: the control process's
  own check of what the session did not report) and at the end of the session (``control_routes/capture.py``).
* ``check(path, op=None)`` - one workspace-relative path now (PostToolUse of ``Write``/``Edit`` with its op, or a file
  hint); always hashes (up to ``HASH_LIMIT``), so a change that kept mtime and size is still found.
  ``check_hints(paths)`` checks file hints the same way, but never waits for a walk or an import that holds the
  scanner (``False``: nothing checked).

The known state changes only together with the journal records: a failed journal write restores it, so nothing is
lost for good. Names that are no UTF-8 are skipped (they could not be journaled).

A record is ``session.file {path, op, sha256, size, patch?}`` and only written for a change not reported before. The
patch is a unified diff against the last known content when both versions are UTF-8 text of at most
``TEXT_CACHE_FILE`` bytes (a new file is diffed against nothing) and the diff has at most ``PATCH_LIMIT`` bytes; the
known contents of one session are kept in memory up to ``TEXT_CACHE_TOTAL`` bytes, those of all sessions of the process
up to ``TEXT_CACHE_BUDGET`` (``TextBudget``, HOT-55), each session at most an equal share of it; ``release()`` gives a
session's share back when its capture ends.

Floods (HOT-06, ADR-057):

* ``materializing(directory, survey)`` - a platform operation that puts a tree into the workspace (``files/import``:
  ``github.checkout`` and every other import) hands the scanner the ``survey`` of its private staging tree and moves
  the tree into place inside this context: under the scanner lock, pending changes of the session are reported
  first, then the tree is installed, then its files become the known state of ``directory`` without any record (the
  old known entries below it are dropped without ``delete`` records) and the index is written. A change of the
  session after the rename changes mtime or size (or the content ``check`` hashes) and is reported as usual.
* directories named in ``EXCLUDED_DIRS`` (dependencies, virtual environments, build output, caches) are neither
  walked nor checked, except as the owner or name level of ``repos/<owner>/<name>``; ``.gitignore`` is not
  evaluated (the session writes it).
* ``Limits``: a scan pass with more than ``bulk_files`` records reports one summary instead
  ``{path, op: "summary", files, deleted, bytes, paths, reason: "bulk"}`` (``path`` the common directory, ``paths``
  at most ``summary_paths`` of them, no patches); per session and ``window_seconds`` at most ``window_files``
  records and ``window_bytes`` patch bytes are written singly, the rest of a pass becomes a summary with
  ``reason: "limit"``. ``check`` (one file the agent wrote) is always reported singly at once; beyond the window
  without its patch.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import stat
import sys
import tempfile
import threading
import time
import weakref
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from typing import Any

from agent_guest.journal import Journal
from agent_guest.limits import FILES, FileLimits

SCAN_SECONDS = 5.0
"""The tick of the capture's hint job: the file hints of PostToolUse are checked at least this often."""
RECONCILE_SECONDS = 300.0
"""The default interval of the reconciliation walk of a running session (``AGENT_GUEST_RECONCILE_SECONDS``)."""
HASH_LIMIT = 10 * 1024 * 1024
PATCH_LIMIT = 64 * 1024
TEXT_CACHE_FILE = 256 * 1024
TEXT_CACHE_TOTAL = 4 * 1024 * 1024
"""Known contents one session's scanner keeps for patches (HOT-55: was 16 MiB per session without a total, which held
up to 224 MiB of file contents in the control process with 14 sessions)."""
TEXT_CACHE_BUDGET = 32 * 1024 * 1024
"""Known contents all scanners of the control process keep together (``TextBudget``); a file beyond it is reported
without a patch on its next change, as one beyond ``TEXT_CACHE_FILE`` always was."""
MAX_ENTRIES = 100_000
MAX_DEPTH = 64
MAX_REL_PATH = 4096
CHUNK = 1024 * 1024
INDEX_FILE = "capture-index.json"
WORK = "work"
SKIP_SEGMENTS = frozenset({".git"})
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
OPS = frozenset({"write", "edit"})
# Directory names whose content is never reported: installed dependencies, virtual environments, build output and
# caches. They are regenerated, not authored, and one install can hold tens of thousands of files.
EXCLUDED_DIRS = frozenset(
    {
        "node_modules",
        "bower_components",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".gradle",
        ".next",
        ".nuxt",
        ".svelte-kit",
        ".turbo",
        ".parcel-cache",
        ".cache",
        ".terraform",
        "dist",
        "target",
    }
)


Limits = FileLimits
DEFAULT_LIMITS = FILES


def open_dir(base: str, parts: Sequence[str]) -> int:
    """Descriptor of ``base/parts...``; no component may be a symlink (``OSError`` otherwise)."""
    fd = os.open(base, DIR_FLAGS)
    try:
        for part in parts:
            if part in ("", ".", "..") or "/" in part:
                raise OSError(f"invalid path segment {part!r}")
            following = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = following
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_dir_fd(dir_fd: int, parts: Sequence[str]) -> int:
    """``open_dir`` below an open directory (a new descriptor)."""
    fd = os.dup(dir_fd)
    try:
        for part in parts:
            if part in ("", ".", "..") or "/" in part:
                raise OSError(f"invalid path segment {part!r}")
            following = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = following
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_file(dir_fd: int, name: str, uid: int) -> tuple[int, os.stat_result]:
    """Descriptor and status of the regular file ``name`` in ``dir_fd`` owned by ``uid`` (``OSError`` otherwise)."""
    fd = os.open(name, FILE_FLAGS, dir_fd=dir_fd)
    status = os.fstat(fd)
    if not stat.S_ISREG(status.st_mode) or status.st_uid != uid:
        os.close(fd)
        raise OSError(f"not a regular file of the session: {name!r}")
    return fd, status


def read_file(fd: int, keep: int) -> tuple[str, int, bytes | None]:
    """SHA-256, size and - for files of at most ``keep`` bytes - the content of the open file."""
    digest = hashlib.sha256()
    size = 0
    content: list[bytes] = []
    while chunk := os.read(fd, CHUNK):
        digest.update(chunk)
        size += len(chunk)
        if size <= keep:
            content.append(chunk)
    return digest.hexdigest(), size, b"".join(content) if size <= keep else None


def excluded_dir(rel: str) -> bool:
    """Whether the directory ``rel`` is excluded: its name is in ``EXCLUDED_DIRS`` and it is not the owner or name
    level of a checkout directory ``repos/<owner>/<name>`` (a repository may be called ``dist``)."""
    segments = rel.split("/")
    return segments[-1] in EXCLUDED_DIRS and not (segments[0] == "repos" and len(segments) in (2, 3))


def excluded(rel: str) -> bool:
    """Whether ``rel`` lies below an excluded directory."""
    segments = rel.split("/")
    return any(excluded_dir("/".join(segments[:end])) for end in range(1, len(segments)))


def valid_rel(rel: str) -> bool:
    """A path the ``rel_path`` contract accepts: no control characters, no ``.git``/``..`` segment, bounded."""
    if not rel or len(rel) > MAX_REL_PATH or any(ord(char) < 0x20 or ord(char) == 0x7F for char in rel):
        return False
    try:
        # A name that is no UTF-8 (listdir gives lone surrogates) could not be journaled.
        rel.encode("utf-8")
    except UnicodeEncodeError:
        return False
    segments = rel.split("/")
    return all(segment not in ("", ".", "..") and segment not in SKIP_SEGMENTS for segment in segments)


def make_patch(rel: str, old: bytes | None, new: bytes | None, created: bool = False) -> str | None:
    """Unified diff of two UTF-8 texts (``created``: a new file, ``old`` ``b""``); ``None`` if unknown, binary or
    too long."""
    if old is None or new is None:
        return None
    try:
        before, after = old.decode("utf-8").splitlines(keepends=True), new.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return None
    source = "/dev/null" if created else f"a/{rel}"
    patch = "".join(
        line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n"
        for line in difflib.unified_diff(before, after, source, f"b/{rel}")
    )
    return patch if len(patch.encode("utf-8")) <= PATCH_LIMIT else None


class TextBudget:
    """The bytes of known contents all scanners of a process may keep together (thread-safe).

    Every scanner of a session ``join``s and ``leave``s; one scanner may hold at most an equal share of the limit
    (``limit // members``), so the sessions that started first cannot take everything and leave the later ones
    without patches. A scanner that holds more than its share after others joined keeps it until its texts change;
    it takes nothing more beyond its share."""

    def __init__(self, limit: int = TEXT_CACHE_BUDGET) -> None:
        self.limit = limit
        self.used = 0
        self.members = 0
        self._lock = threading.Lock()

    def join(self) -> None:
        with self._lock:
            self.members += 1

    def leave(self) -> None:
        with self._lock:
            self.members = max(0, self.members - 1)

    def _share(self) -> int:
        """The most one member may hold (the caller holds the lock)."""
        return self.limit // max(1, self.members)

    def share(self) -> int:
        """The most one member may hold."""
        with self._lock:
            return self._share()

    def take(self, size: int, held: int = 0) -> bool:
        """Reserve ``size`` bytes for a member that holds ``held`` already; False (nothing reserved) when they do not
        fit into the limit or the member's share."""
        with self._lock:
            if self.used + size > self.limit or held + size > self._share():
                return False
            self.used += size
            return True

    def give(self, size: int) -> None:
        """Return ``size`` bytes (a negative size takes them back unconditionally: a restored state)."""
        with self._lock:
            self.used = max(0, self.used - size)


TEXT_BUDGET = TextBudget()


def _give_back(budget: TextBudget, held: list[int]) -> None:
    """``held``: the bytes a scanner holds and whether it is still a member (1) of the budget."""
    budget.give(held[0])
    held[0] = 0
    if held[1]:
        held[1] = 0
        budget.leave()


@dataclass(frozen=True)
class Known:
    mtime_ns: int
    size: int
    sha256: str


@dataclass(frozen=True)
class Survey:
    """The files of a staged tree (relative to the tree), with their known state and cached text."""

    files: dict[str, tuple[Known, bytes | None]]


def summary(records: Sequence[dict[str, Any]], reason: str, limits: Limits) -> dict[str, Any]:
    """One record that stands for ``records`` (at least one): counts, bytes and a bounded path list."""
    paths = sorted(record["path"] for record in records)
    common = os.path.commonpath(paths)
    if common in paths:
        common = common.rpartition("/")[0]
    return {
        "path": common or paths[0],
        "op": "summary",
        "files": len(records),
        "deleted": sum(1 for record in records if record["op"] == "delete"),
        "bytes": sum(record["size"] or 0 for record in records),
        "paths": paths[: limits.summary_paths],
        "reason": reason,
    }


class WorkspaceScanner:
    """Reports the file changes of one session's workspace; thread-safe."""

    def __init__(
        self,
        journal: Journal,
        session_id: str,
        base: str,
        uid: int,
        *,
        limits: Limits = DEFAULT_LIMITS,
        monotonic: Callable[[], float] = time.monotonic,
        budget: TextBudget | None = None,
    ) -> None:
        self.journal = journal
        self.session_id = session_id
        self.base = base
        self.uid = uid
        self.limits = limits
        self.monotonic = monotonic
        self.budget = TEXT_BUDGET if budget is None else budget
        self.known: dict[str, Known] = {}
        self.walked_bytes: int | None = None
        """The summed size of the files the last pass or the baseline walked (``workspace_bytes`` of the metrics,
        HOT-55); None before the first walk (a start from the index file walks nothing)."""
        self._texts: dict[str, bytes] = {}
        self._text_bytes = 0
        # The bytes this scanner holds of the budget; a scanner dropped without ``release`` gives them back.
        self._held = [0, 1]
        self.budget.join()
        weakref.finalize(self, _give_back, self.budget, self._held)
        self._window_start: float | None = None
        self._window_files = 0
        self._window_bytes = 0
        self._lock = threading.Lock()

    @property
    def index_file(self) -> str:
        return f"{self.base}/{INDEX_FILE}"

    # -- index ------------------------------------------------------------------------------------------------

    def _load_index(self) -> bool:
        try:
            with open(self.index_file, encoding="utf-8") as handle:
                value: Any = json.load(handle)
            known = {rel: Known(int(item[0]), int(item[1]), str(item[2])) for rel, item in value.items()}
        except (OSError, ValueError, TypeError, AttributeError, IndexError):
            return False
        # An index of an earlier version may hold files below excluded directories: they are dropped silently.
        self.known = {rel: item for rel, item in known.items() if not excluded(rel)}
        return True

    def _save_index(self) -> None:
        value = {rel: [item.mtime_ns, item.size, item.sha256] for rel, item in sorted(self.known.items())}
        descriptor, temporary = tempfile.mkstemp(dir=self.base, prefix=".capture-index-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(value, handle, separators=(",", ":"))
            os.replace(temporary, self.index_file)
        except BaseException:
            os.unlink(temporary)
            raise

    # -- walking ------------------------------------------------------------------------------------------------

    def _walk(self, visit: Callable[[int, str, os.stat_result], None]) -> bool:
        """Calls ``visit(dir_fd, rel, status)`` for every regular file; ``False`` if the walk was cut short."""
        try:
            root = open_dir(self.base, [WORK])
        except OSError:
            return False
        count = [0]
        try:
            return self._walk_dir(root, "", 0, visit, count)
        finally:
            os.close(root)

    def _walk_dir(
        self, fd: int, prefix: str, depth: int, visit: Callable[[int, str, os.stat_result], None], count: list[int]
    ) -> bool:
        complete = True
        for name in sorted(os.listdir(fd)):
            count[0] += 1
            if count[0] > MAX_ENTRIES:
                return False
            rel = f"{prefix}{name}"
            if name in SKIP_SEGMENTS or not valid_rel(rel):
                continue
            try:
                status = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except OSError:
                complete = False
                continue
            if stat.S_ISREG(status.st_mode) and status.st_uid == self.uid:
                visit(fd, rel, status)
            elif stat.S_ISDIR(status.st_mode) and not excluded_dir(rel):
                if depth + 1 >= MAX_DEPTH:
                    complete = False
                    continue
                try:
                    child = os.open(name, DIR_FLAGS, dir_fd=fd)
                except OSError:
                    complete = False
                    continue
                try:
                    complete = self._walk_dir(child, f"{rel}/", depth + 1, visit, count) and complete
                finally:
                    os.close(child)
                if count[0] > MAX_ENTRIES:
                    return False
        return complete

    # -- public -------------------------------------------------------------------------------------------------

    def start(self, walking: Callable[[], AbstractContextManager[object]] = nullcontext) -> bool:
        """Index file or baseline (nothing reported); ``True`` when the index file was loaded (a restart of the control
        process or a resumed session: the tree may have changed since it was written). A baseline walks inside
        ``walking()`` (the capture's turn among the walks of the process); loading the index walks nothing."""
        with self._lock:
            if self._load_index():
                return True
            found: dict[str, Known] = {}
            walked = [0]

            def visit(fd: int, rel: str, status: os.stat_result) -> None:
                walked[0] += status.st_size
                hashed = self._hash(fd, rel)
                if hashed is not None:
                    found[rel] = Known(hashed[1].st_mtime_ns, hashed[1].st_size, hashed[0])
                    self._remember(rel, hashed[2])

            with walking():
                self._walk(visit)
            # the size of the baseline is the workspace's until the first reconciliation (``walked_bytes``)
            self.walked_bytes = walked[0]
            self.known = found
            self._save_index()
            return False

    def scan(self) -> int:
        """One pass; returns the number of records written."""
        with self._lock:
            return self._scan()

    def busy(self) -> bool:
        """Whether a pass, a check or an import (``materializing``) holds the scanner now (HOT-55: the one scanners'
        thread of the capture skips a busy scanner instead of waiting for it)."""
        return self._lock.locked()

    def _scan(self) -> int:
        seen: set[str] = set()
        records: list[dict[str, Any]] = []
        walked = [0]

        def visit(fd: int, rel: str, status: os.stat_result) -> None:
            seen.add(rel)
            walked[0] += status.st_size
            known = self.known.get(rel)
            if known is not None and (known.mtime_ns, known.size) == (status.st_mtime_ns, status.st_size):
                return
            record = self._update(fd, rel, None)
            if record is not None:
                records.append(record)

        with self._staged():
            complete = self._walk(visit)
            self.walked_bytes = walked[0]
            if complete:
                for rel in sorted(set(self.known) - seen):
                    records.append(self._forget(rel))
            written = self._bounded(records)
            self._report(written)
        return len(written)

    def survey(self, tree: int, directory: str) -> Survey:
        """The files of the staged tree ``tree`` that would be known below ``directory`` (no lock: the staging
        directory is the control process's own)."""
        found: dict[str, tuple[Known, bytes | None]] = {}
        prefix = f"{directory}/"
        kept = [0]
        if excluded(f"{prefix}-"):
            return Survey(found)  # the scan never looks there either

        def visit(fd: int, rel: str, status: os.stat_result) -> None:
            hashed = self._hash(fd, rel)
            if hashed is not None:
                digest, after, content = hashed
                # Texts beyond what the cache could hold are not kept (a checkout can be 512 MiB).
                if content is not None and kept[0] + len(content) > TEXT_CACHE_TOTAL:
                    content = None
                kept[0] += 0 if content is None else len(content)
                found[rel.removeprefix(prefix)] = (Known(after.st_mtime_ns, after.st_size, digest), content)

        self._walk_dir(tree, prefix, directory.count("/") + 1, visit, [0])
        return Survey(found)

    @contextmanager
    def materializing(self, directory: str, survey: Survey) -> Iterator[None]:
        """Install a surveyed tree at ``directory`` inside this context (module docstring); the known state only
        changes when the body succeeds."""
        with self._lock:
            self._scan()
            yield
            # The tree is in place: the known state follows it even if the index cannot be written now (the next
            # record writes it), so the import is never reported file by file.
            prefix = f"{directory}/"
            for rel in [rel for rel in self.known if rel == directory or rel.startswith(prefix)]:
                del self.known[rel]
                self._remember(rel, None)
            for rel, (known, content) in sorted(survey.files.items()):
                self.known[f"{prefix}{rel}"] = known
                self._remember(f"{prefix}{rel}", content)
            try:
                self._save_index()
            except OSError:
                sys.stderr.write("agent-guest-control: capture index not written after an import\n")

    def _take_over(
        self, directory: str, survey: Survey, deleted: Sequence[str], written: Sequence[str], *, in_place_only: bool
    ) -> None:
        """The known state of the paths an import of changes wrote or deleted (``changing``); with ``in_place_only``
        only those the import already put in place."""
        prefix = f"{directory}/"
        for rel in deleted:
            if in_place_only and self._entry(f"{prefix}{rel}") is not False:
                continue
            if self.known.pop(f"{prefix}{rel}", None) is not None:
                self._remember(f"{prefix}{rel}", None)
        for rel in sorted({*written, *survey.files}):
            entry = survey.files.get(rel)
            if entry is None:
                if not in_place_only and self.known.pop(f"{prefix}{rel}", None) is not None:
                    self._remember(f"{prefix}{rel}", None)
                continue
            known, content = entry
            if in_place_only and not self._in_place(f"{prefix}{rel}", known):
                continue
            self.known[f"{prefix}{rel}"] = known
            self._remember(f"{prefix}{rel}", content)

    def _entry(self, rel: str) -> os.stat_result | bool | None:
        """The entry at ``rel`` below the work directory, its parents opened without following a link: its stat,
        False when it is not there, None when that cannot be said (a parent is a link or missing)."""
        parent, _, name = rel.rpartition("/")
        try:
            fd = open_dir(self.base, [WORK, *parent.split("/")] if parent else [WORK])
        except OSError:
            return None
        try:
            return os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        except OSError:
            return None
        finally:
            os.close(fd)

    def _in_place(self, rel: str, known: Known) -> bool:
        """The staged file of ``known`` is at ``rel`` (a rename keeps its inode: the same mtime and size)."""
        info = self._entry(rel)
        if not isinstance(info, os.stat_result):
            return False
        return stat.S_ISREG(info.st_mode) and (info.st_mtime_ns, info.st_size) == (known.mtime_ns, known.size)

    def survey_paths(self, tree: int, directory: str, paths: Sequence[str]) -> Survey:
        """``survey`` of the staged files ``paths`` only (an import of changes, ``files.import_changes``)."""
        found: dict[str, tuple[Known, bytes | None]] = {}
        kept = 0
        for rel in paths:
            if excluded(f"{directory}/{rel}"):
                continue
            parent, _, _name = rel.rpartition("/")
            try:
                fd = open_dir_fd(tree, parent.split("/") if parent else [])
            except OSError:
                continue
            try:
                hashed = self._hash(fd, rel)
            finally:
                os.close(fd)
            if hashed is not None:
                digest, after, content = hashed
                if content is not None and kept + len(content) > TEXT_CACHE_TOTAL:
                    content = None
                kept += 0 if content is None else len(content)
                found[rel] = (Known(after.st_mtime_ns, after.st_size, digest), content)
        return Survey(found)

    @contextmanager
    def changing(
        self, directory: str, survey: Survey, deleted: Sequence[str], written: Sequence[str] = ()
    ) -> Iterator[None]:
        """``materializing`` for an import of changes: only the written and the deleted paths change the known state
        (the rename keeps the staged inode, so the surveyed mtime and size stay true); a written path the survey left
        out (over ``HASH_LIMIT``) is forgotten, as ``materializing`` forgets it. When the body fails after some moves
        (the session changed a file meanwhile), the files already in place - the staged inode, recognised by the
        surveyed mtime and size - and the deleted files already gone are taken over too, so the whole-tree import that
        follows does not report them as changes of the session."""
        with self._lock:
            self._scan()
            try:
                yield
            except BaseException:
                self._take_over(directory, survey, deleted, written, in_place_only=True)
                raise
            self._take_over(directory, survey, deleted, written, in_place_only=False)
            try:
                self._save_index()
            except OSError:
                sys.stderr.write("agent-guest-control: capture index not written after an import\n")

    def check(self, rel: str, op: str | None = None) -> bool:
        """Report ``rel`` now if its content changed; ``op`` (``write``/``edit``) as given by the hook."""
        if not _checkable(rel, op):
            return False
        with self._lock:
            return self._check(rel, op)

    def check_hints(self, rels: Sequence[str]) -> bool:
        """``check`` every path of ``rels`` (file hints) unless a pass, a check or an import holds the scanner now: then
        ``False`` and nothing is checked, so the capture's hint job never waits behind a walk."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            for rel in rels:
                if _checkable(rel, None):
                    self._check(rel, None)
        finally:
            self._lock.release()
        return True

    def _check(self, rel: str, op: str | None) -> bool:
        """``check`` of a checkable path under the scanner lock."""
        parent, _, name = rel.rpartition("/")
        with self._staged():
            record, exists = None, False
            try:
                fd = open_dir(self.base, [WORK, *parent.split("/")] if parent else [WORK])
            except OSError:
                fd = -1
            if fd >= 0:
                try:
                    record = self._update(fd, rel, op)
                    exists = record is not None or _exists(fd, name)
                finally:
                    os.close(fd)
            if record is None and rel in self.known and not exists:
                record = self._forget(rel)
            if record is None:
                return False
            if not self._spend([record]):
                # Beyond the window the agent's own edit is still reported at once, but without its patch.
                record.pop("patch", None)
            self._report([record])
            return True

    # -- helpers ------------------------------------------------------------------------------------------------

    def _hash(self, dir_fd: int, rel: str) -> tuple[str, os.stat_result, bytes | None] | None:
        try:
            fd, status = open_file(dir_fd, rel.rpartition("/")[2], self.uid)
        except OSError:
            return None
        if status.st_size > HASH_LIMIT:
            # 05 section 6.4: only files of at most 10 MiB are hashed (and reported).
            os.close(fd)
            return None
        try:
            digest, _, content = read_file(fd, TEXT_CACHE_FILE)
            # The size actually read can differ from the earlier status while the file is written: keep the status
            # after the read, so the next pass sees a later change.
            status = os.fstat(fd)
        finally:
            os.close(fd)
        return digest, status, content

    def _update(self, dir_fd: int, rel: str, op: str | None) -> dict[str, Any] | None:
        hashed = self._hash(dir_fd, rel)
        if hashed is None:
            return None
        digest, status, content = hashed
        known = self.known.get(rel)
        self.known[rel] = Known(status.st_mtime_ns, status.st_size, digest)
        if known is not None and known.sha256 == digest:
            return None
        old = b"" if known is None else self._texts.get(rel)
        record: dict[str, Any] = {
            "path": rel,
            "op": op or ("write" if known is None else "edit"),
            "sha256": digest,
            "size": status.st_size,
        }
        patch = make_patch(rel, old, content, created=known is None)
        if patch is not None:
            record["patch"] = patch
        self._remember(rel, content)
        return record

    def _forget(self, rel: str) -> dict[str, Any]:
        del self.known[rel]
        self._remember(rel, None)
        return {"path": rel, "op": "delete", "sha256": None, "size": None}

    def _remember(self, rel: str, content: bytes | None) -> None:
        previous = self._texts.pop(rel, None)
        if previous is not None:
            self._set_text_bytes(self._text_bytes - len(previous))
        if (
            content is not None
            and self._text_bytes + len(content) <= TEXT_CACHE_TOTAL
            and self.budget.take(len(content), self._text_bytes)
        ):
            self._texts[rel] = content
            self._text_bytes += len(content)
            self._held[0] = self._text_bytes

    def _set_text_bytes(self, value: int) -> None:
        """Set the cached bytes of this scanner and give the difference back to (or take it from) the budget."""
        self.budget.give(self._text_bytes - value)
        self._text_bytes = value
        self._held[0] = value

    def release(self) -> None:
        """Drop the cached texts (the session's capture ended); their bytes go back to the process budget."""
        with self._lock:
            self._texts = {}
            self._set_text_bytes(0)
            _give_back(self.budget, self._held)

    @contextmanager
    def _staged(self) -> Iterator[None]:
        """Changes of the known state count only if their records were journaled: a failed write restores them, so
        the next pass reports the changes again."""
        known, texts, text_bytes = dict(self.known), dict(self._texts), self._text_bytes
        window = (self._window_start, self._window_files, self._window_bytes)
        try:
            yield
        except BaseException:
            self.known, self._texts = known, texts
            # The restored texts were held before: their bytes are taken back even beyond the budget (briefly).
            self._set_text_bytes(text_bytes)
            self._window_start, self._window_files, self._window_bytes = window
            raise

    def _spend(self, records: Sequence[dict[str, Any]]) -> bool:
        """Count ``records`` against the window; ``False`` (nothing counted) if they do not fit."""
        now = self.monotonic()
        if self._window_start is None or now - self._window_start >= self.limits.window_seconds:
            self._window_start, self._window_files, self._window_bytes = now, 0, 0
        size = sum(len(record.get("patch", "").encode("utf-8")) for record in records)
        files = self._window_files + len(records)
        if files > self.limits.window_files or self._window_bytes + size > self.limits.window_bytes:
            return False
        self._window_files, self._window_bytes = files, self._window_bytes + size
        return True

    def _bounded(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The records of one pass as written: singly, or one summary for a bulk pass or the part over the window."""
        if len(records) > self.limits.bulk_files:
            return [summary(records, "bulk", self.limits)]
        single: list[dict[str, Any]] = []
        for index, record in enumerate(records):
            if not self._spend([record]):
                return [*single, summary(records[index:], "limit", self.limits)]
            single.append(record)
        return single

    def _report(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        with self.journal.transaction() as db:
            for record in records:
                self.journal.insert(db, "session.file", record, self.session_id)
        self._save_index()


def _checkable(rel: str, op: str | None) -> bool:
    """A path ``check`` looks at: a valid ``rel_path`` outside excluded directories, with a known op (or none)."""
    return valid_rel(rel) and not excluded(rel) and (op is None or op in OPS)


def _exists(dir_fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return False
    return True
