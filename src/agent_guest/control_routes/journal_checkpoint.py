"""Ticker of the guest journal's checkpoints (HOT-51 stage 2, ADR-022 addendum).

The journal runs in WAL mode with ``synchronous = NORMAL`` and without automatic checkpoints (``Journal.open``): an
automatic checkpoint would run inside a commit and flush to the disk under the journal's one lock, so a hook decision
would wait for the disk again. ``STARTUP`` starts the thread ``agent-guest-journal-checkpoint``: every
``CHECKPOINT_SECONDS`` it copies the WAL into the database on a connection of its own (``Journal.checkpoint``, a passive
checkpoint that waits for no writer). It ends when the journal is closed; a failing round is logged and the next one
runs. The module has no routes (``ROUTES`` empty).
"""

from __future__ import annotations

import sqlite3
import sys
import threading
import time
from collections.abc import Callable

from agent_guest.control import ControlContext
from agent_guest.journal import Journal
from agent_guest.routing import Route

CHECKPOINT_SECONDS = 5.0
"""The time between two checkpoints: the WAL stays small, and a crash of the VM's kernel can take at most the commits
of this time with it (`journal.BOOT_GAP` keeps the runner from skipping the records that follow)."""


SLEEP: Callable[[float], None] = time.sleep


def tick(journal: Journal, seconds: float = CHECKPOINT_SECONDS) -> None:
    """A checkpoint every `seconds` until the journal is closed. It sleeps instead of waiting on the journal's
    condition, so it neither wakes with every commit nor takes the journal's lock."""
    while True:
        SLEEP(seconds)
        if journal.closed:
            return
        try:
            journal.checkpoint()
        except sqlite3.Error as error:
            sys.stderr.write(f"agent-guest-control: journal checkpoint failed: {type(error).__name__}\n")


def startup(context: ControlContext) -> None:
    thread = threading.Thread(target=tick, args=(context.journal,), name="agent-guest-journal-checkpoint", daemon=True)
    thread.start()


STARTUP = startup
ROUTES: list[Route] = []
