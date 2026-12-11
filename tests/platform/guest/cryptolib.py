"""The cryptography library of a control process in a test (``AGENT_GUEST_CRYPTO_LIB``, ``agent_guest.bootkey``).

The golden unpacks the pinned wheels into ``/opt/agent-guest/crypto``; a control process loads pyca ``cryptography``
from the configured directory and from nowhere else. A test has no such directory, so ``library(directory)`` makes one:
links to the test interpreter's own ``cryptography`` with what it needs (``cffi``, its backend module and
``pycparser``), as the golden's directory holds them. A control process that runs in the test process, and one that a
unit starts with the system interpreter without any site directory, both find the library there.
"""

from __future__ import annotations

import atexit
import functools
import importlib
import shutil
import tempfile
from pathlib import Path

MODULES = ("cryptography", "cffi", "pycparser", "_cffi_backend")
"""What ``GUEST_WHEELS`` of ``images/provision/install.sh`` unpacks, by import name."""


def library(directory: Path) -> str:
    """``directory`` with a link per module of ``MODULES`` (made once; an existing link stays)."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in MODULES:
        found = importlib.import_module(name).__file__
        assert found is not None, name
        source = Path(found)
        if source.name == "__init__.py":
            source = source.parent
        link = directory / source.name
        if not link.is_symlink():
            link.symlink_to(source)
    return str(directory)


@functools.cache
def shared() -> str:
    """One library directory for every control process a test process hosts outside the guest suite's fixtures (the
    runner suites start real guests as stand-ins of VMs): made once per process and removed when it ends, so the
    import path of the test process gets one entry, not one per guest."""
    directory = Path(tempfile.mkdtemp(prefix="agent-guest-crypto-"))
    atexit.register(shutil.rmtree, directory, ignore_errors=True)
    return library(directory)
