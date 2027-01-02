"""What the writes of the hub name for the stored model lists (KONZEPT E-105, ADR-5092): the hand-over from a
committed write to the jobs of `agent_hub.models.lists`, in memory and never in a request's transaction.

A write that changes what `GET /v1/orgs/{org}/models` shows calls `named` after its commit with what it concerns:

- `orgs`, `users`: the rows of these organizations and of these people;
- `keys`: the rows whose computation read these access keys (`agent_hub.models.limits.ACCESS_KEY`: a reading, a limit
  or the end of one names the key it is kept under; each row keeps the keys it read, `org_model_list.access_keys`);
- `devices`: the rows of the organizations these devices are or were a member of (their presence, what their runner
  announced, their DFX key), and every row for a platform device;
- `everyone`: every row (a record or its use, a key of an owner, the platform log, a central certificate).

An organization, named by itself or by its device, also stands for the organizations that show a record of it or of
its members, and for the rows the members of all of them have in a private organization
(`agent_hub.models.lists.NAMED`); one named by itself stands for every row of its members as well. A key that is the
ID of a record stands for every key of that record, and the key of an own subscription for every row of its owner
(`agent_hub.models.lists.Named`). ADR-5092
lists every input of a stored list with the write that changes it, its event and the rows it names.

`named` keeps the names (`ASKED`) and begins the pass of the job that computes them at once (`agent_hub.jobs.wake`):
`NAMED` for named rows, `SWEEP` for every row. It runs no statement and never waits. In a hub process that runs no
such job (one started without its periodic jobs) it hands the names to the other hub processes as well, over the
PostgreSQL bus (`agent_hub.stream.bus`) as the internal frame `LISTS_NAMED`, given to the live services of the process
(`LIVE`) and sent by the bus's own thread; every process that receives it calls `received`, which keeps the names and
wakes its job. What nobody takes here stays bounded: beyond `MOST_KEPT` names every row is asked for instead. A
process that runs the job keeps what it was told to itself: its own job computes the rows, and the frame `org_models`
of each stored row reaches the streams of every process anyway.

The names live in the memory of the process. A process that stops between a commit and the pass loses them; its
next start computes every row, and the sweep of `agent_hub.models.lists` in another process finds such a row after its
60 s and logs it (`models.lists_event_missed`)."""

from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from agent_hub.jobs import wake
from agent_hub.stream.publish import ALL, LISTS_NAMED, LIVE, TAKERS, Audience, Published, check

NAMED = "models.lists_named"
"""The job that computes the rows a write named, at once."""
SWEEP = "models.lists"
"""The job that computes every row, a missing one and an old one."""
SIGNAL = "models.lists_changed"
"""The internal signal of a write that names its rows through its `Effects` (`agent_hub.sessions.effects`), sent after
its commit: `user` a person, `org` an organization, neither every row (`agent_hub.models.lists.on_changed`). A write
without `Effects` calls `named` itself after its commit."""
MOST = 40
"""The most names of one kind in one bus message: it stays far below the limit of a notification."""
MOST_KEPT = 10_000
"""The most names kept until a job takes them; beyond it every row is asked for instead."""


@dataclass
class Names:
    """What was named (module docstring)."""

    orgs: set[UUID] = field(default_factory=set)
    users: set[UUID] = field(default_factory=set)
    keys: set[str] = field(default_factory=set)
    devices: set[UUID] = field(default_factory=set)

    def __bool__(self) -> bool:
        return bool(self.orgs or self.users or self.keys or self.devices)

    def count(self) -> int:
        return len(self.orgs) + len(self.users) + len(self.keys) + len(self.devices)

    def add(self, other: Names) -> None:
        self.orgs |= other.orgs
        self.users |= other.users
        self.keys |= other.keys
        self.devices |= other.devices


class Asked:
    """What the writes of this process, and the other processes over the bus, named since a job took it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._names = Names()
        self._everyone = False
        self._since = 0
        self._personal = False

    def add(self, names: Names | None = None, *, everyone: bool = False, personal: bool = False) -> None:
        """Keep names, that every row is asked for, or that a change of a person was kept (`personal`)."""
        with self._lock:
            if (personal or names) and not (self._personal or self._names):
                self._since += 1  # the first work for the job `NAMED` since it took some
            self._personal = self._personal or personal
            if names is not None:
                self._names.add(names)
            self._everyone = self._everyone or everyone
            if self._names.count() > MOST_KEPT:
                # nobody took them (no job runs here, or it is far behind): every row stands for them
                self._names, self._everyone = Names(), True

    def take(self) -> Names:
        """The named rows, which are forgotten with it (the job `NAMED`)."""
        with self._lock:
            found, self._names = self._names, Names()
        return found

    def take_personal(self) -> bool:
        """Whether a change of a person was kept since the job `NAMED` last asked, which is forgotten with it."""
        with self._lock:
            found, self._personal = self._personal, False
        return found

    def waiting(self) -> int:
        """0 while neither a named row nor a kept change of a person waits to be taken, else a number that stays the
        same until the job `NAMED` has taken all of it; nothing is taken."""
        with self._lock:
            return self._since if self._names or self._personal else 0

    def take_everyone(self) -> bool:
        """Whether every row was named, which is forgotten with it (the job `SWEEP`)."""
        with self._lock:
            found, self._everyone = self._everyone, False
        return found


ASKED = Asked()


def _keep(names: Names, everyone: bool) -> bool:
    """Keep the names and wake the jobs they are for; False when a job they need does not run in this process."""
    ASKED.add(names, everyone=everyone)
    here = True
    if names:
        here = wake(NAMED) and here
    if everyone:
        here = wake(SWEEP) and here
    return here


def _pieces(values: Iterable[str]) -> list[list[str]]:
    ordered = sorted(values)
    return [ordered[start : start + MOST] for start in range(0, len(ordered), MOST)]


def named(
    *,
    orgs: Iterable[UUID] = (),
    users: Iterable[UUID] = (),
    keys: Iterable[str] = (),
    devices: Iterable[UUID] = (),
    everyone: bool = False,
) -> None:
    """After the commit of a write: the rows it concerns are computed again now (module docstring)."""
    names = Names(set(orgs), set(users), {key for key in keys if key}, set(devices))
    if not names and not everyone:
        return
    if _keep(names, everyone):
        return
    # no job here: the other hub processes are told, each kind of name in pieces that fit a notification
    if everyone:
        _tell({"everyone": True})
    kinds = (("orgs", names.orgs), ("users", names.users), ("keys", names.keys), ("devices", names.devices))
    for kind, values in kinds:
        for piece in _pieces(str(value) for value in values):
            _tell({kind: piece})


def _tell(data: Mapping[str, Any]) -> None:
    """Hand one message to the live services of this process, which send it to the other hub processes over the bus.
    It goes to them directly (`LIVE`) and not through the publisher of the frames for browsers and devices: it is for
    no stream, and a process without a live service (a command, a test) has nobody to tell."""
    item = Published(Audience("all", ALL), LISTS_NAMED, dict(data))
    check(item)
    LIVE.publish(item)


def personal() -> None:
    """After the commit of rows of `hub.access_pending`: the job finds those that change a person's lists in the
    database, so nothing is named; its pass begins now, here or in the processes that run it, and a pass that runs
    does not pause past it (`ASKED`)."""
    ASKED.add(personal=True)
    if not wake(NAMED):
        _tell({"personal": True})


def received(data: Mapping[str, Any]) -> None:
    """A message `LISTS_NAMED` of another hub process: keep its names and wake the jobs here. Never handed on."""
    if data.get("personal") is True:
        ASKED.add(personal=True)
        wake(NAMED)
    names = Names(
        {UUID(str(value)) for value in data.get("orgs", ())},
        {UUID(str(value)) for value in data.get("users", ())},
        {str(value) for value in data.get("keys", ())},
        {UUID(str(value)) for value in data.get("devices", ())},
    )
    _keep(names, data.get("everyone") is True)


TAKERS[LISTS_NAMED] = received
