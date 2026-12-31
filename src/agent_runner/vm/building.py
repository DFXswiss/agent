"""Whether an image is being built on this device (05-runner.md section 1.1).

`agent-runner image build` and `agent-runner workvm image build` are processes of their own that use the store of the
daemon until their last step records the image. A daemon that ends stops that store, so the build then fails in its
step `register` (`store_unavailable`) after all its work, as on 2026-12-31. Each build holds a shared lock on
`<home>/image-build.lock` while it runs (`building`); the daemon takes the lock alone before it restarts itself for a
planned reason (`claim`, `selfcheck.tasks.ask`) and keeps it until its process ends, after it stopped the store. So no
build begins between the daemon's look and the end of its store: such a build waits for the lock and then uses the store
of the next daemon. The system releases the lock with the process, so a build that was killed holds nothing back.
Python opens the file close-on-exec, so no process the build or the daemon starts keeps the lock.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
from collections.abc import Iterator
from pathlib import Path

LOCK_NAME = "image-build.lock"


def _open(home: Path) -> int:
    return os.open(home / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)


@contextlib.contextmanager
def building(home: Path) -> Iterator[None]:
    """Hold the lock of an image build while the block runs; a daemon that is about to end is waited for."""
    descriptor = _open(home)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH)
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
