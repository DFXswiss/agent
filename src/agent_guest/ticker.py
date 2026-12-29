"""One thread for the periodic jobs of many sessions, woken by time, by a call or by a change in a directory (HOT-55).

Before, every session had threads of its own that looked every 50 to 250 ms whether something had changed (the
watcher of its agent, its transcript follower, its workspace scanner): with 16 sessions some 50 threads woke hundreds
of times a second, took the interpreter lock from each other and from the hook decisions, and every wake-up on
another vCPU cost an interrupt between vCPUs. A ``Ticker`` runs such jobs of all sessions on one thread. A job runs,
returns the seconds until it wants to run again (``None``: it is done), and the thread sleeps until the earliest job
is due, a job is woken (``wake``) or a directory a job watches changed (``watch``).

* ``Ticker(name)`` - ``schedule(key, job, delay=0.0, gap=0.0)`` (replaces a job of the same key; ``gap``: a wake
  runs the job at most every ``gap`` seconds, so a file written line by line wakes it once per ``gap``),
  ``wake(key)``, ``cancel(key, timeout=5.0) -> bool`` (waits for a running pass of that job - and of the one it
  replaced - unless called from the ticker thread itself; ``False`` when the pass did not end in time),
  ``watch(key, path) -> bool``,
  ``watching(key) -> bool``, ``close()``. The thread starts with the first job.
* a job that raises is logged (``agent-guest-control: <name> job failed``) and runs again after ``RETRY_SECONDS``
* ``watch(key, path)``: a file of directory ``path`` created, written, closed, moved or deleted wakes the job
  (inotify). A directory the caller opened safely (``scanner.open_dir``: no symlinks) is named as
  ``/proc/self/fd/<fd>``; the watch stays on that directory after the descriptor is closed. ``False`` where inotify
  is missing (another kernel, the watch limit reached) or the job is unknown: the job then relies on its own delay.
  A watch ends with its job, or when the directory is deleted or moved away (``watching`` turns ``False``; the job
  is woken and may watch the path again).
"""

from __future__ import annotations

import contextlib
import ctypes
import heapq
import os
import selectors
import struct
import sys
import threading
import time
import traceback
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field

RETRY_SECONDS = 1.0
# inotify(7)
IN_MODIFY = 0x00000002
IN_CLOSE_WRITE = 0x00000008
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
IN_ONLYDIR = 0x01000000
IN_NONBLOCK = 0o4000
IN_CLOEXEC = 0o2000000
WATCH_MASK = (
    IN_MODIFY | IN_CLOSE_WRITE | IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE | IN_DELETE_SELF | IN_MOVE_SELF
)
_EVENT = struct.Struct("iIII")

Job = Callable[[], "float | None"]
PR_SET_NAME = 15


def native_name(name: str) -> None:
    """Name the calling thread in ``/proc/<pid>/task/<tid>/comm`` (Linux: 15 bytes, ``agent-guest-`` shortened to
    ``guest-``), so a reading of ``/proc`` tells the shared threads apart; nothing where ``prctl`` is missing."""
    try:
        prctl = ctypes.CDLL(None, use_errno=True).prctl
    except AttributeError:
        return
    prctl(PR_SET_NAME, ("guest-" + name.removeprefix("agent-guest-")).encode()[:15], 0, 0, 0)


class Inotify:
    """A non-blocking inotify instance (``libc`` with ``inotify_init1``; ``open()`` returns None without one)."""

    def __init__(self, libc: ctypes.CDLL, fd: int) -> None:
        self.libc = libc
        self.fd = fd

    @classmethod
    def open(cls, library: str | None = None) -> Inotify | None:
        """``library``: the C library to load (default: the symbols of the running process, no lookup of a file)."""
        try:
            libc = ctypes.CDLL(library, use_errno=True)
            init = libc.inotify_init1
        except (OSError, AttributeError):
            return None
        fd = int(init(IN_NONBLOCK | IN_CLOEXEC))
        if fd < 0:
            return None
        return cls(libc, fd)

    def add(self, path: str) -> int | None:
        """The watch descriptor of directory ``path`` (the same one for a directory watched before), or None."""
        wd = int(self.libc.inotify_add_watch(self.fd, os.fsencode(path), WATCH_MASK | IN_ONLYDIR))
        return None if wd < 0 else wd

    def remove(self, wd: int) -> None:
        self.libc.inotify_rm_watch(self.fd, wd)

    def read(self) -> list[tuple[int, int]]:
        """``(wd, mask)`` of every event waiting (``wd`` -1: the queue overflowed)."""
        events: list[tuple[int, int]] = []
        while True:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return events
            offset = 0
            while offset + _EVENT.size <= len(data):
                wd, mask, _cookie, length = _EVENT.unpack_from(data, offset)
                events.append((wd, mask))
                offset += _EVENT.size + length

    def close(self) -> None:
        os.close(self.fd)


@dataclass(eq=False)
class _Entry:
    job: Job
    gap: float
    due: float
    seq: int = 0
    started: float = float("-inf")
    running: bool = False
    woken: bool = False
    cancelled: bool = False
    wds: set[int] = field(default_factory=set)
    previous: _Entry | None = None
    """The entry this one replaced while it ran (``cancel`` waits for its pass too)."""

    def busy(self) -> bool:
        return self.running or (self.previous is not None and self.previous.running)


class Ticker:
    def __init__(
        self,
        name: str,
        *,
        inotify: Inotify | bool | None = True,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """``inotify``: True opens one (``Inotify.open``), False or None runs without watches."""
        self.name = name
        self.monotonic = monotonic
        self.inotify = Inotify.open() if inotify is True else (inotify or None)
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._jobs: dict[Hashable, _Entry] = {}
        self._heap: list[tuple[float, int, Hashable]] = []
        self._watches: dict[int, set[Hashable]] = {}
        self._seq = 0
        self._closed = False
        self._thread: threading.Thread | None = None
        self._read, self._write = os.pipe()
        os.set_blocking(self._read, False)
        os.set_blocking(self._write, False)

    # -- public ------------------------------------------------------------------------------------------------------

    def schedule(self, key: Hashable, job: Job, delay: float = 0.0, gap: float = 0.0) -> None:
        with self._lock:
            if self._closed:
                return
            old = self._jobs.get(key)
            entry = _Entry(job, gap, self.monotonic() + delay)
            if old is not None:
                old.cancelled = True
                entry.wds = old.wds
                entry.previous = old if old.running else old.previous
            self._jobs[key] = entry
            self._push(key, entry)
            if self._thread is None:
                thread = threading.Thread(target=self._run, name=self.name, daemon=True)
                try:
                    thread.start()
                except BaseException:
                    del self._jobs[key]  # the caller gets the error; the next job tries a thread again
                    raise
                self._thread = thread
            self._poke()

    def wake(self, key: Hashable) -> None:
        with self._lock:
            entry = self._jobs.get(key)
            if entry is None:
                return
            self._wake(key, entry)
            self._poke()

    def cancel(self, key: Hashable, timeout: float = 5.0) -> bool:
        with self._lock:
            entry = self._jobs.pop(key, None)
            if entry is None:
                return True
            entry.cancelled = True
            self._unwatch(key, entry)
            if threading.current_thread() is self._thread:
                return True
            return self._idle.wait_for(lambda: not entry.busy(), timeout)

    def watch(self, key: Hashable, path: str) -> bool:
        with self._lock:
            entry = self._jobs.get(key)
            if entry is None or self.inotify is None or self._closed:
                return False
            wd = self.inotify.add(path)
            if wd is None:
                return False
            entry.wds.add(wd)
            self._watches.setdefault(wd, set()).add(key)
            return True

    def watching(self, key: Hashable) -> bool:
        with self._lock:
            entry = self._jobs.get(key)
            return entry is not None and bool(entry.wds)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for key, entry in list(self._jobs.items()):
                entry.cancelled = True
                self._unwatch(key, entry)
            self._jobs.clear()
            thread = self._thread
            with contextlib.suppress(OSError):
                os.write(self._write, b"x")  # the last write to the pipe: every other one checks _closed first
        if thread is not None:
            thread.join(5)
        with self._lock:
            os.close(self._read)
            os.close(self._write)
            if self.inotify is not None:
                self.inotify.close()

    # -- internals (under self._lock unless named otherwise) ---------------------------------------------------------

    def _push(self, key: Hashable, entry: _Entry) -> None:
        self._seq += 1
        entry.seq = self._seq
        heapq.heappush(self._heap, (entry.due, entry.seq, key))

    def _wake(self, key: Hashable, entry: _Entry) -> None:
        if entry.running:
            entry.woken = True
            return
        due = max(self.monotonic(), entry.started + entry.gap)
        if due < entry.due:
            entry.due = due
            self._push(key, entry)

    def _unwatch(self, key: Hashable, entry: _Entry) -> None:
        for wd in entry.wds:
            keys = self._watches[wd]  # a watch of a live job is always known (an ended one left both)
            keys.discard(key)
            if not keys:
                del self._watches[wd]
                assert self.inotify is not None
                self.inotify.remove(wd)
        entry.wds = set()

    def _poke(self) -> None:
        """Wake the thread (under the lock of an open ticker, so the pipe is never closed meanwhile); a full pipe wakes
        it anyway."""
        with contextlib.suppress(BlockingIOError):
            os.write(self._write, b"x")

    def _next(self) -> tuple[Hashable, _Entry] | float | None:
        """The due job, else the seconds until the next one (None: no job)."""
        while self._heap:
            due, seq, key = self._heap[0]
            entry = self._jobs.get(key)
            if entry is None or entry.seq != seq:
                heapq.heappop(self._heap)  # replaced, cancelled or moved
                continue
            now = self.monotonic()
            if due > now:
                return due - now
            heapq.heappop(self._heap)
            return key, entry
        return None

    def _run(self) -> None:
        native_name(self.name)
        selector = selectors.DefaultSelector()
        selector.register(self._read, selectors.EVENT_READ)
        if self.inotify is not None:
            selector.register(self.inotify.fd, selectors.EVENT_READ)
        try:
            while True:
                with self._lock:
                    if self._closed:
                        return
                    found = self._next()
                    if isinstance(found, tuple):
                        key, entry = found
                        entry.running, entry.started = True, self.monotonic()
                if isinstance(found, tuple):
                    self._pass(key, entry)
                    continue
                for ready, _ in selector.select(found):
                    if ready.fd == self._read:
                        self._drain()
                    else:
                        self._events()
        finally:
            selector.close()

    def _pass(self, key: Hashable, entry: _Entry) -> None:
        """Run one job (outside the lock) and schedule its next run."""
        try:
            delay = entry.job()
        except Exception:
            sys.stderr.write(f"agent-guest-control: {self.name} job failed\n")
            traceback.print_exc(file=sys.stderr)
            delay = RETRY_SECONDS
        with self._lock:
            entry.running = False
            self._idle.notify_all()
            if entry.cancelled:
                return  # cancelled, replaced or closed while it ran
            if delay is None:
                del self._jobs[key]
                self._unwatch(key, entry)
                return
            entry.due = self.monotonic() + delay
            if entry.woken:
                entry.woken = False
                entry.due = min(entry.due, entry.started + entry.gap)
            self._push(key, entry)

    def _drain(self) -> None:
        with contextlib.suppress(OSError):
            os.read(self._read, 65536)  # a byte left over wakes the next select once more

    def _events(self) -> None:
        assert self.inotify is not None
        events = self.inotify.read()
        with self._lock:
            # every key of a watch has a job: a job that ends leaves its watches (``_unwatch``)
            for wd, mask in events:
                keys = set().union(*self._watches.values()) if wd == -1 else self._watches.get(wd, set())
                for key in keys:
                    self._wake(key, self._jobs[key])
                if mask & (IN_IGNORED | IN_MOVE_SELF) and wd in self._watches:
                    # the directory is gone (deleted, its file system unmounted) or moved away (the watch would follow
                    # it to its new place): the jobs watch the path again on their next pass
                    for key in self._watches.pop(wd):
                        self._jobs[key].wds.discard(wd)
                    if not mask & IN_IGNORED:
                        self.inotify.remove(wd)
