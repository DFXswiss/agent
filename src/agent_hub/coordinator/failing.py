"""One failing pull request stops no other of its task (ADR-1417, addendum "One failing pull request stops no other").

`store.step` decides every pull request of a task in one transaction, which holds the mode's row. `Failures.each` runs
the parts of that decision that belong to one pull request each: all of them in one savepoint, and only where one of
them raises each again in a savepoint of its own. So a pass without a failure costs two statements however many pull
requests the task has, and one that raises - an unreadable kept state, a statement that timed out - keeps its old state
while the others go on.

What failed is counted in the driver state under `FAILED`, by the pull request's key (`store.key_of`, `store.hand_key`),
with the class of its error, never its text, which may hold data. A pass writes only the failures it met, so the first
success clears an entry by itself, and so does the end of the pull request. From `LIMIT` failures in a row on an entry
is shown as the pull request's next step (`nextstep`) and is audited once. The count stops there, so a failure that
stays writes nothing more.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time

from .machine import State

LOG = logging.getLogger("agent_hub.coordinator")
FAILED = "failed"
"""The key of the driver state that keeps the failures, beside the state of the task's newest pull request."""
SHARED = "*"
"""The key of a failure of what all pull requests of the task share: it stops the whole decision (`store.failed`)."""
NEWEST = "newest"
"""The key of the task's newest pull request while the hub keeps none, so its state has no other name."""
LIMIT = 3
"""The failures in a row from which on one is shown and audited: one or two may be a moment of the database."""
STEP_FAILED = "step_failed"
"""The reason in the audit and the next step of a pull request whose decision fails."""
NAME_MAX = 64
"""The longest name of an error's class (`audit/task.mode_driver.json`, `error`)."""


def readable(value: Mapping[str, Any] | None) -> State | None:
    """The kept state `value`, None for one the machine cannot read: whoever reads the states of several pull requests
    or tasks leaves such a one out and goes on; `store.step` counts it."""
    try:
        return State.of(value)
    except Exception:  # whatever is wrong with it, it is one state of many
        return None


@dataclass(frozen=True)
class Shown:
    """A failure that is shown: the class of the error, and since when it lasts."""

    error: str
    since: str | None


def shown(kept: object, keys: Iterable[str]) -> Shown | None:
    """The first failure under one of `keys` in what the driver state keeps under `FAILED` that reached `LIMIT`."""
    entries = kept if isinstance(kept, Mapping) else {}
    for key in keys:
        entry = entries.get(key)
        if isinstance(entry, Mapping) and _count(entry) >= LIMIT:
            since = entry.get("since")
            return Shown(str(entry.get("error"))[:NAME_MAX], since if isinstance(since, str) else None)
    return None


def _count(entry: Mapping[str, Any]) -> int:
    found = entry.get("count")
    return found if isinstance(found, int) else 0


@dataclass
class Failures:
    """The failures of one pass (module docstring): `kept` is what the driver state holds under `FAILED` before it,
    `found` what it holds after it."""

    connection: psycopg.Connection[Any]
    task_id: UUID
    kept: Mapping[str, Any]
    now: datetime
    found: dict[str, dict[str, Any]] = field(default_factory=dict)

    @staticmethod
    def of(connection: psycopg.Connection[Any], task_id: UUID, kept: object, now: datetime) -> Failures:
        entries = kept if isinstance(kept, Mapping) else {}
        return Failures(
            connection, task_id, {key: entry for key, entry in entries.items() if isinstance(entry, dict)}, now
        )

    @property
    def reached(self) -> list[str]:
        """The keys whose failure reached `LIMIT` with this pass, which audits them."""
        return [key for key, entry in self.found.items() if _count(entry) >= LIMIT > _count(self.kept.get(key, {}))]

    def count(self, key: str, error: Exception) -> None:
        """Count the failure `error` of `key`, once a pass."""
        before = self.kept.get(key, {})
        self.found[key] = {
            "count": min(_count(before) + 1, LIMIT),
            "error": type(error).__name__[:NAME_MAX],
            "since": before.get("since") or format_time(self.now),
        }

    def _met(self, key: str, error: Exception) -> None:
        LOG.error("coordinator task=%s pull=%s failed", self.task_id, key, exc_info=error)
        self.count(key, error)

    def read(self, values: Mapping[str, dict[str, Any]]) -> dict[str, State]:
        """The kept states `values` by key; one the machine cannot read is counted and left out."""
        found: dict[str, State] = {}
        for key, value in values.items():
            try:
                found[key] = State.of(value)
            except Exception as error:
                self._met(key, error)
        return found

    def each[T](self, actions: Mapping[str, Callable[[], T]]) -> dict[str, T]:
        """What the `actions` answer, by key; one that raises is undone, counted and left out. An action may run twice,
        the first time undone, so it changes nothing but rows. A lost connection ends the pass."""
        if not actions:
            return {}
        if len(actions) > 1 and not actions.keys() & self.kept.keys():
            try:
                with self.connection.transaction():
                    return {key: action() for key, action in actions.items()}
            except Exception:
                if self.connection.broken or self.connection.closed:
                    raise
        found: dict[str, T] = {}
        for key, action in actions.items():
            try:
                with self.connection.transaction():
                    found[key] = action()
            except Exception as error:
                if self.connection.broken or self.connection.closed:
                    raise
                self._met(key, error)
        return found
