"""What the registration of a created pull request outside the core repositories leaves for the hub without a head
(docs/platform/pull-request-records.md, "The hub acts outside the core repositories").

Such a registration makes no row of `hub.pull_record_pull`, and the background makes it from GitHub's answer
(`agent_hub.records.outside_missing`). Two things come from the registration itself:

- **The identity** (`keep`): GitHub's ID of the pull request the device's operation created, in the transaction of the
  registration. A repository's name and a number are no identity, since GitHub gives the name of a deleted, renamed or
  transferred repository to another one, which counts its pull requests from 1 again. GitHub gives an ID once.
- **The event** (`tell`): after the commit the registration makes the next pass of the reader look for it, so nothing
  waits for an interval (KONZEPT E-105). It is kept in this process alone: a process that starts looks anyway.

This module imports nothing of the records or of auto-merge, so the request path may import it."""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

KEEP: LiteralString = (
    "INSERT INTO hub.pull_record_created (operation_id, org_id, pull_id, kept_at) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (operation_id) DO NOTHING"
)
"""GitHub's ID of the pull request an operation created, once per operation, by its primary key."""


def keep(connection: Any, operation: UUID, org: UUID, pull_id: int, now: datetime) -> None:
    """Keep GitHub's ID `pull_id` of the pull request the `operation` of a device of `org` created."""
    connection.execute(KEEP, (operation, org, pull_id, now))


class Due:
    """Whether a registration was committed since the last look for pull requests without a row."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._told = False

    def tell(self) -> None:
        with self._lock:
            self._told = True

    def take(self) -> bool:
        """Whether one was told since the last call."""
        with self._lock:
            told, self._told = self._told, False
        return told


DUE = Due()
"""The registrations of the hub process (`agent_hub.records.outside_missing.Missing.look`)."""


def tell() -> None:
    """Let the next pass of the reader look for the pull request a registration named without its head, after the
    commit of the registration."""
    DUE.tell()
