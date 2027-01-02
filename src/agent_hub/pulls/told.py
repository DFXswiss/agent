"""The pull requests an event named, for the job `pulls.ready` (ADR-2939).

A delivery of GitHub or a review record that changed a pull request says so here after its commit (`announce`, from
`handoff.enqueue`), and wakes the job `pulls.ready` (`agent_hub.pulls.ready`), which builds the facts of these pull
requests before every other due one (`agent_hub.automerge.hubfacts.build_told`).
The set lives in the hub process only and decides nothing: what is due is read from the database, a key lost with a
restart or dropped at the bound only loses its place in front, and the job's own interval builds it all the same.

Each key carries the number of its newest announcement, so a build takes back only what it knew of (`served`): a pull
request that changes again while it is built stays announced and is built once more.

An event is not the only sign that facts are missing: a build may fail, or keep facts whose draft hold did not read,
and nothing changes afterwards (DFXswiss/agent#2924 on 2026-12-26: five refused Ready in six minutes).
The job itself then builds such a pull request once more (`again`), after the waits of `AGAIN_S` and no more until an
event names it - but while GitHub still computes its merge state (`hubfacts.MERGEABLE_UNREAD`), for which GitHub sends
no event when it is done, every `STEADY_S` up to `STEADY_TRIES` times more, until the ordinary rebuild
(`hubfacts.REBUILD_S`) takes over: the hub orders the merge within `STEADY_S` of GitHub's answer instead of up to five
minutes later.
No refusal, approval or execution asks for a build (KONZEPT E-93 points 3 and 4): only this synchronization does.

A delivery that took a pull request out of draft and changed nothing else leaves a note here as well (`Told.readied`,
ADR-3487), so the job may keep the facts of the draft instead of building them anew.

Every function takes one lock and is called on any thread.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from datetime import datetime
from uuid import UUID

from agent_hub import signals
from agent_hub.cicontrol import PLAN_JOB
from agent_hub.jobs import wake
from agent_hub.merging import basewait
from agent_hub.openpulls import noted
from agent_hub.pulls import frames
from agent_hub.pulls.review_source import HOLD_JOB

JOB = "pulls.ready"
"""The job `announce` wakes."""
CHANGED = "pulls.changed"
"""The signal of `announce` for each pull request."""
KEYS_MAX = 4096
"""The most pull requests kept (`tests/platform/fixed_limits.json`), the oldest announcement dropped first."""
AGAIN_S = (0.0, 4.0, 15.0, 60.0)
"""The waits before the hub's own next builds of a pull request whose facts stay missing (`again`), one after the
other; after the last one its facts wait for their ordinary rebuild or an event, unless GitHub still computes the merge
state (`STEADY_S`)."""
STEADY_S = 30.0
"""The wait before each further build of a pull request whose merge state GitHub still computes once the waits of
`AGAIN_S` are used (`again` with `steady`)."""
STEADY_TRIES = 10
"""How many such further builds at most, since the last event: ten times `STEADY_S`, the time of the ordinary rebuild
(`hubfacts.REBUILD_S`), so a merge state GitHub never computes costs at most this many reads more."""
_monotonic = time.monotonic
"""The clock of `AGAIN_S` (a test replaces it)."""
Key = tuple[UUID, int]
"""A pull request: `hub.core_repo.id` and its number."""


def _put[T](kept: OrderedDict[Key, T], key: Key, value: T) -> None:
    """Keep `value` as the newest entry of `kept`, at most `KEYS_MAX` of them."""
    kept[key] = value
    kept.move_to_end(key)
    if len(kept) > KEYS_MAX:
        kept.popitem(last=False)


class Told:
    """The announced pull requests (module docstring)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys: OrderedDict[Key, int] = OrderedDict()
        self._asked: OrderedDict[Key, tuple[float, int]] = OrderedDict()
        """The pull requests to build once more: from when on, and the number of the asking."""
        self._agains: OrderedDict[Key, int] = OrderedDict()
        self._readied: OrderedDict[Key, tuple[datetime, datetime]] = OrderedDict()
        """The pull requests a delivery took out of draft and changed nothing else of (`readied`)."""
        self._last = 0

    def readied(self, key: Key, before: datetime, after: datetime) -> None:
        """A delivery took `key` out of draft and changed nothing else: `before` and `after` are the row's `changed_at`
        around that write. Kept facts that knew the state `before` miss the draft alone while the row still says
        `after` (`agent_hub.automerge.readied`)."""
        with self._lock:
            _put(self._readied, key, (before, after))

    def readied_of(self, key: Key) -> tuple[datetime, datetime] | None:
        with self._lock:
            return self._readied.get(key)

    @property
    def last(self) -> int:
        """The number of the newest announcement, 0 before the first."""
        return self._last

    def tell(self, keys: Iterable[Key]) -> None:
        with self._lock:
            for key in keys:
                self._last += 1
                _put(self._keys, key, self._last)
                self._agains.pop(key, None)  # something changed: the tries begin anew

    def again(self, key: Key, *, steady: bool = False) -> bool:
        """`key` is due once more after the next wait of `AGAIN_S`, with `steady` (GitHub still computes its merge
        state) then after `STEADY_S` up to `STEADY_TRIES` times more; False when that is so already or every wait was
        used since its last event."""
        with self._lock:
            used = self._agains.get(key, 0)
            bound = len(AGAIN_S) + (STEADY_TRIES if steady else 0)
            if key in self._asked or used >= bound:
                return False
            _put(self._agains, key, used + 1)
            self._last += 1
            wait = AGAIN_S[used] if used < len(AGAIN_S) else STEADY_S
            _put(self._asked, key, (_monotonic() + wait, self._last))
            return True

    def due_in(self, key: Key) -> float:
        """The seconds until the asked build of `key` is due, 0 when it is or none was asked."""
        with self._lock:
            found = self._asked.get(key)
        return 0.0 if found is None else max(0.0, found[0] - _monotonic())

    def asked(self) -> dict[Key, int]:
        """Every pull request whose asked build is due now, with the number of its asking."""
        now = _monotonic()
        with self._lock:
            return {key: number for key, (due, number) in self._asked.items() if due <= now}

    def known(self) -> dict[Key, int]:
        """Every announced pull request and every one of `asked`, with its newest number."""
        found = self.asked()
        with self._lock:
            return {**found, **{key: max(number, found.get(key, 0)) for key, number in self._keys.items()}}

    def served(self, key: Key, number: int) -> None:
        """Forget what named `key` up to `number`; anything newer stays."""
        with self._lock:
            if self._keys.get(key, number + 1) <= number:
                del self._keys[key]
            if key in self._asked and self._asked[key][1] <= number:
                del self._asked[key]

    def clear(self) -> None:
        with self._lock:
            for kept in (self._keys, self._asked, self._agains, self._readied):
                kept.clear()


TOLD = Told()
"""The set of the hub process."""


_RELAY: list[Callable[[Iterable[Key]], object] | None] = [None]
_RELAY_OUTDATED: list[Callable[[], object] | None] = [None]


def relay(to: Callable[[Iterable[Key]], object] | None, views: Callable[[], object] | None = None) -> None:
    """In a process without the job `JOB` - the mirror process (`agent_hub.mirror.link`, ADR-4716) - `announce` tells
    the hub's instead with `to` and `outdated` with `views`; None: this process's own."""
    _RELAY[0], _RELAY_OUTDATED[0] = to, views


def announce(keys: Iterable[Key]) -> None:
    """The pull requests `keys` changed: keep them and begin the next pass of `JOB` now; without `keys` only the pass
    begins (a push to a base, which changed every open pull request of it). The hub's CI controller looks at the heads
    now as well: a new head, a review or a new definition changes their checks. So does what holds their merge, which
    the pages show (`agent_hub.evaluation.hold`, by `outdated`). While a merge request waits for the place of a base
    merge or for work on its branch, the merge executor looks too: the event may have ended that wait
    (`agent_hub.merging.basewait`). The guard of open pull requests and the status of the tasks follow the change, the
    close and the merge as well (`agent_hub.openpulls.noted`). Each key is also the signal `pulls.changed`: the end of
    a pull request may finish a task (`agent_hub.tasks.signals`). The job of the stored decisions decides each of
    `keys` again at once (`decide.again`, KONZEPT E-105), also one that ended or opened again, and marks every other
    view that now rests on outdated facts (`outdated`). After the commit of the change."""
    to = _RELAY[0]
    if to is not None:
        to(keys)
        return
    named = tuple(keys)
    TOLD.tell(named)
    noted.note_pulls(named)
    wake(JOB)
    wake(PLAN_JOB)
    basewait.moved()
    for repo_id, number in named:
        signals.emit(CHANGED, repo_id=repo_id, number=number)
    from agent_hub.evaluation import decide  # noqa: PLC0415 - the decision imports auto-merge, which imports this area

    for key in named:
        decide.again(*key)
    outdated()


def outdated() -> None:
    """Something changed whether kept facts decide, a change of a pull request, of its base or of whether its repository
    can be read or is one the hub merges in: the job `evaluation.decide` marks the stored views that rest on facts that
    do not any more and decides those again that do once more (`agent_hub.evaluation.decide.outdated`), and the job
    `evaluation.hold` stores what holds the merges now, whatever `evaluation.decide` finds
    (`agent_hub.evaluation.hold`). The job `pulls.counts` counts the pull requests again (`agent_hub.pulls.counts`). No
    build of a pull request begins: a changed one is announced by itself. In the mirror process the hub is told.
    Memory only, after the commit."""
    to = _RELAY_OUTDATED[0]
    if to is not None:
        to()
        return
    from agent_hub.evaluation import decide  # noqa: PLC0415 - the decision imports auto-merge, which imports this area

    decide.outdated()
    wake(HOLD_JOB)
    wake(frames.COUNTS)


def again(key: Key, *, steady: bool = False) -> None:
    """The facts of `key` are still missing after a build: build them once more (`Told.again`; `steady`: GitHub still
    computes the merge state), in a pass that begins when that build is due, not before."""
    if TOLD.again(key, steady=steady):
        wake(JOB, after=TOLD.due_in(key))
