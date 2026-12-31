"""Whether an image is being built on this device (05-runner.md section 1.1).

`agent-runner image build` and `agent-runner workvm image build` are processes of their own that use the store of the
daemon until their last step records the image. A daemon that ends stops that store, so the build then fails in its
step `register` (`store_unavailable`) after all its work, as on 2026-12-31. Each build holds a shared lock on
`<home>/image-build.lock` while it runs (`building`); the daemon takes the lock alone before it restarts itself for a
planned reason (`claim`, `selfcheck.tasks.ask`) and keeps it until its process ends, after it stopped the store. So no
build begins between the daemon's look and the end of its store: such a build waits for the lock and then for the next
daemon to take the store (`_next_daemon`), which it then uses. If the build took the store first, the next daemon would
wait for it until the build ends (`store.cluster.store_owner`). The system releases the lock with the process, so a
build that was killed holds nothing back. Python opens the file close-on-exec, so no process the build or the daemon
starts keeps the lock.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

from agent_runner.store import cluster

LOCK_NAME = "image-build.lock"
NEXT_DAEMON_S = 60.0
"""How long a build that waited for a daemon's end waits for the next daemon to take the store: launchd starts it within
seconds. Later the build goes on without one, on a store it starts itself, as on a device whose daemon is stopped."""
NEXT_DAEMON_POLL_S = 0.25


def _open(home: Path) -> int:
    return os.open(home / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)


def _next_daemon(home: Path) -> None:
    """Wait until the next daemon has the store, at most `NEXT_DAEMON_S`."""
    until = time.monotonic() + NEXT_DAEMON_S
    while not cluster.store_used(home / "pg") and time.monotonic() < until:
        time.sleep(NEXT_DAEMON_POLL_S)


@contextlib.contextmanager
def building(home: Path) -> Iterator[None]:
    """Hold the lock of an image build while the block runs. A daemon that is about to end is waited for, and then the
    next one; one line on stderr says so."""
    descriptor = _open(home)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            print("image build waits: the daemon restarts itself", file=sys.stderr, flush=True)
            fcntl.flock(descriptor, fcntl.LOCK_SH)
            _next_daemon(home)
        yield
    finally:
        os.close(descriptor)


def claim(home: Path) -> tuple[bool, int | None]:
    """Whether an image build runs now, and else the descriptor that holds the lock alone until it is closed: no build
    begins meanwhile. A lock file that cannot be opened or locked says that none runs and holds nothing: it never keeps
    the daemon from a restart."""
    try:
        descriptor = _open(home)
    except OSError:
        return False, None
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        os.close(descriptor)
        return isinstance(error, BlockingIOError), None
    return False, descriptor


def running(home: Path) -> bool:
    """Whether an image build runs now, or a daemon that is about to end holds the lock."""
    found, descriptor = claim(home)
    if descriptor is not None:
        os.close(descriptor)
    return found
