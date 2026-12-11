"""What a driver of a working mode sees and returns (ADR-098 section 4; the frame is `agent_runner.modes.drivers`).

A driver is a deterministic function of `Current` - the task, the mode, its chooser, the driver's state, the time of
the pass, whether the turn of the task's main session has ended and the records of the operation types it watches -
to a `Step`. The frame (`drivers.run_once`) builds `Current`, takes the `Step` and does everything else: the rate
budget, the operations, the wake-up and the report. Kept apart from the frame so a driver module and the frame's
`DRIVERS` do not import each other.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

START = "start"
TURN_ENDED = frozenset({"idle", "suspended"})
"""The states of a main session whose turn has ended (`sessions.records.STATES`): nothing runs in it until the next
instruction or wake."""


@dataclass(frozen=True)
class Record:
    """An operation of the task as a driver sees it (`Driver.watches`): plaintext parameters and result as the device
    store keeps them (`runner.operation`)."""

    id: str
    type: str
    state: str
    params: Mapping[str, Any]
    result: Mapping[str, Any] | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class Current:
    """What a driver step sees: the task, the mode, its chooser and the driver's state; the time of the pass, whether
    the turn of the task's main session has ended (`TURN_ENDED`), the records of the operation types the driver
    watches, newest first, and - for a driver with `pulls` - the task's pull requests as `(repo in lower case,
    number)`."""

    task_id: str
    mode: str
    chosen_by: str
    step: str
    counters: Mapping[str, int]
    at: datetime | None = None
    turn_ended: bool = False
    records: Sequence[Record] = ()
    pulls: frozenset[tuple[str, int]] = frozenset()


@dataclass(frozen=True)
class Step:
    """The outcome of one step: the new step name and counters, the delay until its next step (None: none until the
    mode changes), the operations to request and whether to wake the session with the last of them."""

    step: str
    counters: Mapping[str, int]
    next_in: float | None
    requests: Sequence[tuple[str, Mapping[str, Any]]] = ()
    wake: bool = False


class Driver(Protocol):
    @property
    def reads_github(self) -> bool: ...

    @property
    def watches(self) -> frozenset[str]: ...

    @property
    def pulls(self) -> bool: ...

    async def step(self, current: Current) -> Step: ...
