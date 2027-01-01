"""One failing pull request stops no other of its task (ADR-1417, addendum "One failing pull request stops no other").

`store.step` decides every pull request of a task in one transaction, which holds the mode's row. `Failures.each` runs
one part of that decision for every pull request it concerns: all of them in one savepoint, and only where one of them
raises each again in a savepoint of its own. So one that raises - an unreadable kept state, a statement that timed out -
keeps its old state while the others go on. A pass without a failure costs two statements for each of these parts that
has something to do, however many pull requests the task has: the decisions, what the hand-backs of the task share, the
reads of each hand-back, the kept pull requests that are no longer open (one part for those whose delivered job may
still run, one for their end), the turns of the delivered jobs, the closing records and, while the hub leads, the
reviews that gave their verdict (`given`: one part to find them, one to end them). The start of a session is tried for
one job after the other, so it costs two statements for each job that waits for its delivery.

What failed is counted in the driver state under `FAILED`, by the pull request's key (`store.key_of`, `store.hand_key`;
the end of the reviews by `given.KEY`), with the class of its error, never its text, which may hold data. A pass writes
only the failures it met, so the first success clears an entry by itself. From `LIMIT` failures in a row on an entry is
shown as the pull request's next step (`nextstep`) and is audited once. The count stops there, so a failure that stays
writes nothing more, but for the turn of the starts (`TRIED`) while several jobs of the task wait for a session.

A kept state the machine cannot read does not recover by itself. It stays as it is stored for `UNREAD_WAIT` after the
first pass that could not read it (`UNREAD_SINCE`; failures of another kind before it use up nothing of that wait), so
a hub that can read it again finds it whole, and until then it counts as one with a job (`store._holding`). Then the
next pass goes on without it (`Failures.over`): an open pull request from the state `machine.rebuilt`, which waits for
the review that may be running instead of ordering one, and a closed one from the same state straight to `closed`. One
the task no longer has is dropped, and a hand-back is given once more. A state under a malformed key, one that names no
pull request (`store.pull_of`), is kept, counted and given up in the same way, and is dropped then.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.supervision.rules import DELIVERY_BOUND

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
UNREAD_WAIT = DELIVERY_BOUND
"""How long a kept state the machine cannot read stays before the hub goes on without it: as long as the turn of a job
it may hold can still be about to begin (`store._running`)."""
UNREAD_SINCE = "unreadable_since"
"""The key of an entry that keeps since when the kept state cannot be read, pass after pass; none in an entry of another
failure and in one of a hub before this key, whose wait begins with the next pass that cannot read the state."""
TRIED = "tried_at"
"""The key of an entry that keeps when the start of a session for its job was tried last and failed, only while another
job of the task waits for one too (`store._one_wake`)."""
STEP_FAILED = "step_failed"
"""The reason in the audit and the next step of a pull request whose decision fails."""
NAME_MAX = 64
"""The longest name of an error's class (`audit/task.mode_driver.json`, `error`)."""


class Unread(Exception):
    """A kept state the machine cannot read, or one under a key that names no pull request (`store.pull_of`); its cause
    is the error, whose class is counted (`Failures.count`)."""


def state_of(value: Mapping[str, Any] | None) -> State:
    """The kept state `value` as `store.step` reads it: one the machine cannot read raises `Unread`."""
    try:
        return State.of(value)
    except Exception as error:
        raise Unread from error


def outage(error: Exception) -> bool:
    """The database was not there (no connection, or the server ended it), so nothing about the task failed."""
    state = getattr(error, "sqlstate", None)
    return isinstance(error, psycopg.OperationalError) and (state is None or state.startswith(("08", "57P")))


@contextmanager
def apart(part: str, task_id: UUID) -> Iterator[None]:
    """One task's `part` of a pass over several tasks: an error in it is logged with the task's ID, and the pass goes on
    with the next task. An outage of the database (`outage`) would meet each of them, so it ends the pass."""
    try:
        yield
    except Exception as error:
        if outage(error):
            raise
        LOG.exception("%s task=%s failed", part, task_id)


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
        return [key for key, entry in self.found.items() if _count(entry) >= LIMIT > self.times(key)]

    def times(self, key: str) -> int:
        """How often in a row `key` failed before this pass, at most `LIMIT`."""
        return _count(self.kept.get(key, {}))

    def turn(self, key: str) -> tuple[int, str]:
        """The place of `key` among the jobs a session is to be started for: the one that failed least often first, of
        those that failed equally often the one tried longest ago. The count alone names no order any more once it
        reached `LIMIT` for several."""
        return self.times(key), str(self.kept.get(key, {}).get(TRIED) or "")

    def tried(self, key: str) -> None:
        """The start for `key` failed in this pass: another job of the task comes before it in the next one (`turn`)."""
        self.found[key] = {**self.found[key], TRIED: format_time(self.now)}

    def over(self, key: str) -> bool:
        """The kept state of `key` cannot be read for longer than `UNREAD_WAIT`: it is given up."""
        entry = self.kept.get(key)
        if entry is None or UNREAD_SINCE not in entry:
            return False
        try:
            since = parse_time(entry[UNREAD_SINCE])
        except Exception:  # an entry nobody can read tells no time to wait for
            return True
        return self.now - since > UNREAD_WAIT

    def keep(self, key: str) -> None:
        """What failed for `key` before stays counted: this pass did not try it again. Not the entry of a kept
        state that could not be read: this pass has read it or gone on without it."""
        if key in self.kept and UNREAD_SINCE not in self.kept[key]:
            self.found.setdefault(key, self.kept[key])

    def still(self, key: str) -> None:
        """The state of `key` that was given up is kept as it is stored after this pass too: what failed for it before
        stays counted, and it stays given up, whatever else failed for it in this pass."""
        if self.over(key):
            self.found[key] = {**self.found.get(key, self.kept[key]), UNREAD_SINCE: self.kept[key][UNREAD_SINCE]}

    def count(self, key: str, error: Exception) -> None:
        """Count the failure `error` of `key`, once a pass."""
        before = self.kept.get(key, {})
        unread = isinstance(error, Unread)
        self.found[key] = {
            "count": min(_count(before) + 1, LIMIT),
            "error": type(error.__cause__ if unread else error).__name__[:NAME_MAX],
            "since": before.get("since") or format_time(self.now),
            **({UNREAD_SINCE: before.get(UNREAD_SINCE) or format_time(self.now)} if unread else {}),
        }

    def _met(self, key: str, error: Exception) -> None:
        LOG.error("coordinator task=%s pull=%s failed", self.task_id, key, exc_info=error)
        self.count(key, error)

    def read(self, values: Mapping[str, dict[str, Any]]) -> dict[str, State]:
        """The kept states `values` by key; one the machine cannot read is left out, and counted until it is given up
        (`over`)."""
        found: dict[str, State] = {}
        for key, value in values.items():
            try:
                found[key] = state_of(value)
            except Unread as error:
                self.unread(key, error)
        return found

    def unread(self, key: str, error: Unread) -> None:
        """What is kept under `key` cannot be used: counted until it is given up (`over`)."""
        if not self.over(key):
            self._met(key, error)

    def each[T](self, actions: Mapping[str, Callable[[], T]]) -> dict[str, T]:
        """What the `actions` answer, by key; one that raises is undone, counted and left out. An action may run twice,
        the first time undone, so it changes nothing but rows. The log names the error of the first time too: a
        deadlock or a statement that ran into its limit there may not come again. A lost connection ends the pass."""
        if not actions:
            return {}
        if len(actions) > 1 and not actions.keys() & self.kept.keys():
            try:
                with self.connection.transaction():
                    return {key: action() for key, action in actions.items()}
            except Exception as error:
                if self.connection.broken or self.connection.closed:
                    raise
                LOG.warning("coordinator task=%s each pull request again by itself", self.task_id, exc_info=error)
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
