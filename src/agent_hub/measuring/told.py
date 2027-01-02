"""What tells the hub that the rows of develop that need a person may have changed, and the open pages that a run or the
setting did (ADR-2852, "The renewal between the nights").

- An event says so in the `Effects` of its transaction (`rows`, `pull`, `heads`, `run`). It reads, writes and locks
  nothing for it, so neither a request nor a write of a pull request waits for the derivation of these rows or can fail
  with it. After the commit the signal `SIGNAL` brings it here (`announce`, by `agent_hub.measuring.signals`).
- The job `JOB` (`agent_hub.measuring.waits`) derives the rows of these organizations at once. The mirror process has no
  such job: there `relay` hands the events to the hub's (`agent_hub.mirror.link`).
- All of it lives in the memory of the process. What is lost with it, the job's own sweep finds.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any, NamedTuple
from uuid import UUID

from agent_hub.jobs import wake
from agent_hub.pulls import frames
from agent_hub.sessions.effects import Effects

JOB = "measuring.waits"
"""The job `announce` wakes."""
SIGNAL = "measuring.rows"


class Event(NamedTuple):
    """An event of an organization, or of every one (`org_id` None). With `repo_id` and `number` it is a pull request,
    which counts only when such a row rests on it; `unread` counts only while such a row waits for the lists of develop,
    `vm` only while one waits for a VM. Every other event always counts."""

    org_id: UUID | None
    repo_id: UUID | None = None
    number: int | None = None
    unread: bool = False
    vm: bool = False


class Told:
    """The events no pass has taken yet; called on any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: set[Event] = set()

    def tell(self, events: Iterable[Event]) -> None:
        with self._lock:
            self._events.update(events)

    def take(self) -> set[Event]:
        with self._lock:
            found, self._events = self._events, set()
            return found


TOLD = Told()
"""The events of the hub process."""
_RELAY: list[Callable[[Collection[Event]], object] | None] = [None]


def relay(to: Callable[[Collection[Event]], object] | None) -> None:
    """In the mirror process `announce` tells the hub's instead; None: this process's own."""
    _RELAY[0] = to


def announce(events: Collection[Event]) -> None:
    """Keep the events and begin the next pass of `JOB`; after their commit."""
    to = _RELAY[0]
    if to is not None:
        to(events)
        return
    TOLD.tell(events)
    wake(JOB)


def on_rows(_name: str, ids: Mapping[str, Any]) -> None:
    """The subscriber of `SIGNAL`."""
    announce([Event(ids["org_id"], ids.get("repo_id"), ids.get("number"), "unread" in ids)])


def rows(effects: Effects, org_id: UUID) -> None:
    """Something these rows rest on changed."""
    effects.signal(SIGNAL, org_id=org_id)


def pull(effects: Effects, org_id: UUID, repo_id: UUID, number: int) -> None:
    """A pull request is new to the hub, or changed its state or its base."""
    effects.signal(SIGNAL, org_id=org_id, repo_id=repo_id, number=number)


def heads(effects: Effects, org_id: UUID, *, changed: bool) -> None:
    """The reader followed the heads of a repository, and the IDs of its lists `changed`, or they are known again."""
    if changed:
        rows(effects, org_id)
    else:
        effects.signal(SIGNAL, org_id=org_id, unread=1)


def shown(effects: Effects, org_id: UUID) -> None:
    """One content-free frame, by which the open pages of the organization read the runs, the setting and these rows
    again."""
    effects.org_frame(org_id, frames.FRAME, {"org_id": str(org_id), "measuring": True})


def run(effects: Effects, org_id: UUID) -> None:
    """A run began or ended, or the setting changed: the open pages show it at once, and the rows follow."""
    shown(effects, org_id)
    rows(effects, org_id)
