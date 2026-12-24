"""How the statement budget (`tests/platform/hub/statement_budget.py`) would class each statement of a test: a test of
a seed fixture runs under `classify` and reads, for every statement the hub's timing saw, whether the guard would report
it as the setup of a fixture (`Seen.fixture`) or count it against the test (None), had it taken longer than the budget.

It makes no statement slow, takes no record and changes nothing of the guard: it wraps `agent_hub.http.timing.
statement_done`, lets it do its work first, and then asks the guard's own `statement_budget.setup_of` in the thread
and context of the statement, with the origin the guard would read (`statement_budget.origin`)."""

from __future__ import annotations

import contextlib
import json
import logging
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from agent_hub.http import timing
from tests.platform.hub import statement_budget

MESSAGE = "hub.statement owner=%s ms=%.1f statement=%s sql=%s"
"""The message `timing.statement_done` writes for a statement over the budget."""


@dataclass(frozen=True)
class Seen:
    """One statement the hub's timing saw: its shape, its owner, where it ran, whether the test's call ran it, and the
    fixture whose setup the guard would report it as (None: the guard counts it)."""

    sql: str
    owner: str
    origin: statement_budget.Origin
    in_call: bool
    fixture: str | None

    @property
    def hub(self) -> bool:
        """The hub's own statement: it has an owner (a request, job, signal, thread or task of the hub) or code of the
        hub ran it."""
        return self.owner != timing.UNATTRIBUTED or self.origin.hub is not None


def _seen(query: Any, command: bool, fixed: timing.Shape | None) -> Seen:
    owner = timing.CURRENT.get()
    name = owner.name if owner is not None else timing.UNATTRIBUTED
    shape = fixed if fixed is not None else timing.command_shape(query) if command else timing.shape_of(query)
    found = statement_budget.origin(sys._getframe(2))  # the caller of `statement_done`, as the guard reads it
    record = logging.LogRecord(
        timing.LOGGER,
        logging.WARNING,
        timing.__file__,
        0,
        MESSAGE,
        (json.dumps(name), 0.0, shape.digest, json.dumps(shape.text)),
        None,
        func="statement_done",
    )
    setattr(record, statement_budget.ORIGIN, found)
    in_call = statement_budget.IN_CALL.is_set()
    return Seen(shape.text, name, found, in_call, statement_budget.setup_of(record))


@contextlib.contextmanager
def classify() -> Iterator[list[Seen]]:
    """Every statement the hub's timing sees while the block is open, classed as the guard would class it."""
    seen: list[Seen] = []
    real = timing.statement_done

    def spy(query: Any, seconds: float, *, command: bool = False, fixed: timing.Shape | None = None) -> None:
        real(query, seconds, command=command, fixed=fixed)
        seen.append(_seen(query, command, fixed))

    timing.statement_done = spy
    try:
        yield seen
    finally:
        timing.statement_done = real


def check(seen: list[Seen], fixture: str, seeds: tuple[str, ...]) -> None:
    """The seed of `fixture` is its setup and nothing of the hub is: each statement whose shape starts with one of
    `seeds` was seen outside the call and is reported as `fixture`'s setup; each statement of the hub, in the setup and
    in the call, and each statement of the call is counted; at least one statement of the hub was seen in the call."""
    for start in seeds:
        found = [entry for entry in seen if entry.sql.startswith(start)]
        assert found, (start, [entry.sql for entry in seen])
        assert all(not entry.in_call and entry.fixture == fixture for entry in found), found
    hub = [entry for entry in seen if entry.hub]
    assert any(entry.in_call for entry in hub), hub
    assert all(entry.fixture is None for entry in hub), [entry for entry in hub if entry.fixture is not None]
    assert all(entry.fixture is None for entry in seen if entry.in_call)
