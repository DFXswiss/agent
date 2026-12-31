"""Whether an image is being built on this device (05-runner.md section 1.1).

`agent-runner image build` and `agent-runner workvm image build` are processes of their own that use the store of the
daemon until their last step records the image. A daemon that ends stops that store, so the build then fails in its
step `register` (`store_unavailable`) after all its work, as on 2026-12-31. Each build holds a shared lock on
`<home>/image-build.lock` while it runs (`building`); the daemon asks for the lock alone before it restarts itself for
a planned reason (`running`, `selfcheck.tasks`). The system releases the lock with the process, so a build that was
killed holds nothing back. Python opens the file close-on-exec, so no process the build starts keeps the lock.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
from collections.abc import Iterator
from pathlib import Path

LOCK_NAME = "image-build.lock"


@contextlib.contextmanager
def building(home: Path) -> Iterator[None]:
    """Hold the lock of an image build while the block runs."""
    descriptor = os.open(home / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH)
        yield
    finally:
        os.close(descriptor)


def running(home: Path) -> bool:
    """Whether an image build runs now. A lock file that cannot be opened says no: it never keeps the daemon from a
    restart."""
    try:
        descriptor = os.open(home / LOCK_NAME, os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(descriptor)
    return False
