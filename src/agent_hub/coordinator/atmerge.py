"""How a check the platform's CI controller reports (`hubfacts.by_controller`, the aggregate `agent/ci` included) stood
at a merge, by the rows the hub still has of it.

**The live functions decide, not this module.** It rebuilds the check runs and statuses of one name as GitHub answered
them at the merge and gives them to the very functions that judge a head now (`hubfacts.check_lists`,
`hubfacts.judged_lists`, `checks.checks_state`): whose entry counts, which of two forms of one report, what a newer
green status outlived and which report of a heavy check is none.

**What is not provable is tried both ways.** The only judgement here is what an entry can have been at the merge: whose
it was, whether it was there, and how it stood (`_Run.states`, `_orders`). Where the rows leave more than one answer,
each one is judged, and `verdict` answers only what all of them say. So what nothing proves is unknown, and what is
proven whichever way it was is never lost. Three questions have a kinder and a stricter answer for the whole name, so
both are tried for all entries together (`_Merge.kindly`): whether a green entry was of the base's definition, whether
the check was a heavy one, and when a run without a known start began. The ways are counted before the first of them is
built, so more than `MOST` cost nothing.
"""

from __future__ import annotations

from collections.abc import Coroutine, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import product
from typing import Any, NamedTuple

from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import checks, reviews
from agent_hub.crypto.encoding import format_time
from agent_hub.dfx_app import display
from agent_hub.pulls import leftovers
from agent_hub.pulls.derive import apart
from agent_hub.pulls.sync import TICK

from . import light

MOST = 256
"""The ways the entries of one name may have stood that are judged at most: beyond it how the check stood is unknown."""
SUCCESS, FAILURE, NOTHING = "success", "failure", "neutral"
"""The answers of `verdict`: it passed, it failed, was unfinished or missing, or it is no check of the head."""
OWN, ACTIONS, APP, SINGLE, NOBODY = "own", "actions", "app", "single", "nobody"
"""Who posted a check run (`owner_of`): the platform's own App, GitHub Actions, another App, one that contradicts
itself or names no ID and so stands by itself (`display.unproven`), or nobody the hub knows."""
_HEAD = "0" * 40
_CURRENT, _EARLIER = "0" * 12, "f" * 12
"""The digest of the base's definition, and that of another one. Which digest an entry had no row says."""
_OTHER = "another-account"
_EARLY = datetime(2000, 1, 1, tzinfo=UTC)


class Row(NamedTuple):
    """What one source of the hub, the mirror of GitHub or its own row of the check, keeps of a status or check run."""

    kind: str
    name: str
    conclusion: str | None
    """Its result; None while it was unfinished."""
    started: datetime | None
    """When a check run began, where GitHub named it."""
    at: datetime
    """When it ended, of an unfinished run the newest time known of it, which is no start; for a status when it was
    posted."""
    number: int
    received: datetime
    """When the hub wrote what the row says: an entry it knew by then was there."""
    since: datetime | None
    """When the hub first had its own row of the check; None for a row of the mirror."""
    login: str | None
    app: int | None
    slug: str | None
    workflow: str


class _State(NamedTuple):
    """How a check run stood at the merge."""

    conclusion: str | None
    started: datetime | None
    ended: datetime | None


Way = tuple[dict[str, Any], str]
"""A check run as GitHub's REST API gives it, and its source: a newer run of one source replaced the older ones."""


@dataclass(frozen=True)
class _Merge:
    """What the entries of one name are judged by (module docstring)."""

    repo: str
    name: str
    at: datetime
    login: str
    """The account of the CI controller."""
    passed: datetime | None
    """When the facts of the merge that say that everything passed were built; None without such facts."""
    heavy: frozenset[str] | None
    """The heavy checks of the base by the facts of the merge; None without facts."""
    kindly: bool

    @property
    def left_out(self) -> frozenset[str]:
        """The heavy checks, whose reports count for nothing. Without facts each name may be one but the aggregate, the
        hub's own status and the light checks it knows."""
        if self.heavy is not None:
            return self.heavy
        known = {light.STATUS, hubfacts.MIGRATIONS}
        known.update(f"{leftovers.PREFIX}{one}" for one in light.PLATFORM.get(self.repo.lower(), ()))
        return frozenset({self.name} if self.kindly else ()) - known

    def digest(self, state: str | None, at: datetime | None) -> str:
        """The digest of an entry: a green one is of the base's definition only where the facts prove it."""
        proven = self.passed is not None and at is not None and at <= self.passed
        return _CURRENT if state != SUCCESS or self.kindly or proven else _EARLIER


def owner_of(app: tuple[int | None, str | None], workflow: str, number: int) -> str:
    """Who posted the check run `number` whose App has this ID and slug. Where the hub kept no App, its own row names
    the `workflow` of a run of GitHub, or the very run as one that stands by itself (`derive.apart`)."""
    if app == (None, None):
        return SINGLE if workflow == apart(number) else ACTIONS if workflow else NOBODY
    if display.own(*app):
        return OWN
    if app[1] is None or display.unproven(*app):
        return SINGLE
    return ACTIONS if app[1] == checks.ACTIONS_SLUG else APP


def _open_again(row: Row, last: datetime) -> bool:
    """Whether the unfinished `row` proves that the run was opened again after its end at `last`: it began later, or it
    is the hub's own row with the time the hub gives such a run alone (`pulls.sync.TICK`; GitHub names whole seconds).
    Any other later time may be that of the check suite, which stands in for a start GitHub did not name: a suite may
    change, or its clock be ahead, without the run being opened again, whichever of the two the hub read last."""
    if row.started is not None and row.started > last:
        return True
    return row.since is not None and row.at.microsecond == TICK.microseconds


@dataclass(frozen=True)
class _Run:
    """One check run with what both sources of the hub say of it."""

    number: int
    seen: tuple[Row, ...]
    older: bool
    """The hub knows an older run of the name."""

    @property
    def app(self) -> tuple[int | None, str | None]:
        named = ((one.app, one.slug) for one in self.seen)
        return next((app for app in named if app != (None, None)), (None, None))

    @property
    def workflow(self) -> str:
        return next((one.workflow for one in self.seen if one.workflow), "")

    @property
    def owner(self) -> str:
        return owner_of(self.app, self.workflow, self.number)

    @property
    def source(self) -> str | None:
        """Its source (`Way`), None where nobody knows it."""
        sources = {OWN: OWN, SINGLE: f"{SINGLE} {self.number}", APP: f"{APP} {self.app[1]}"}
        return sources.get(self.owner) or (f"{ACTIONS} {self.workflow}" if self.workflow else None)

    def states(self, merged: datetime, *, own: bool) -> list[_State | None]:
        """How it can have stood at the merge, None for not being there. An end before the merge counts, whichever
        source knows it, and of two the later one, unless the run was opened again after it (`_reopened`)."""
        began = min((one.started for one in self.seen if one.started is not None), default=None)
        ended = [one for one in self.seen if one.conclusion is not None and one.at <= merged]
        if not ended:
            return self._unended(merged, began, own=own)
        last = max(one.at for one in ended)
        said = dict.fromkeys(one.conclusion for one in ended if one.at == last)
        stood: list[_State | None] = [_State(conclusion, began, last) for conclusion in said]
        return self._reopened(merged, last, stood, own=own)

    def _reopened(
        self, merged: datetime, last: datetime, stood: list[_State | None], *, own: bool
    ) -> list[_State | None]:
        """`stood`, its end at `last`, where no row says anything newer of the run. A row that does is of a run opened
        again under the same ID (`pulls.store._newest`), or ended once more: the run was unfinished at the merge where
        the hub knew by then that it was open again (`_open_again`), or where it began again until then. A row the hub
        knew by then that does not prove it may be an older state with a later time, so both are possible. One of the
        controller (`own`) may have been opened later than the start it names. It stood as before where it began again
        only after the merge, and without such a start nothing says when it was opened."""
        later = [one for one in self.seen if one.at > last]
        if not later:
            return stood
        begun = [one.started for one in later if one.started is not None and one.started > last]
        pending = _State(None, min(begun, default=None), None)
        known = [one for one in later if one.conclusion is None and one.received <= merged]
        if known:
            return [pending] if any(_open_again(one, last) for one in known) else [*stood, pending]
        if begun and min(begun) > merged:
            return stood
        return [pending] if begun and not own else [*stood, pending]

    def _unended(self, merged: datetime, began: datetime | None, *, own: bool) -> list[_State | None]:
        """How a run without an end before the merge can have stood at it. It was unfinished where the hub knew it by
        then. Otherwise one of the controller (`own`) may have been created later than the start it names
        (`cicontrol.checkruns._create`), unless the hub had its row before the merge and knows no older run that row can
        have been of. A run of GitHub that began before the merge was there; another App may end its run twice, so
        without a known begin everything is possible."""
        pending = _State(None, began, None)
        if any(one.conclusion is None and one.received <= merged for one in self.seen):
            return [pending]
        if began is not None and began > merged:
            return [None]
        if own:
            kept = any(one.since is not None and one.since <= merged for one in self.seen)
            return [pending] if kept and not self.older else [pending, None]
        if began is not None:
            return [pending]
        return [pending, None] if self.owner == ACTIONS else [pending, None, *_either(merged)]


def _either(at: datetime) -> list[_State]:
    return [_State(SUCCESS, None, at), _State(FAILURE, None, at)]


def _text(at: datetime | None) -> str | None:
    return None if at is None else format_time(at)


def _way(merge: _Merge, number: int, state: _State, app: tuple[int, str], source: str) -> Way:
    started = state.started
    if started is None and source == OWN and merge.kindly:
        started = _EARLY
    run = {
        "id": number,
        "name": merge.name,
        "status": "in_progress" if state.conclusion is None else "completed",
        "conclusion": state.conclusion,
        "started_at": _text(started),
        "completed_at": _text(state.ended),
        "external_id": merge.digest(state.conclusion, state.ended),
        "app": {"id": app[0], "slug": app[1]},
    }
    return run, source


class _Ways(NamedTuple):
    """Ways a check run can have been at the merge: each of the `states` from each of the `sources`."""

    number: int
    states: Sequence[_State | None]
    app: tuple[int, str]
    sources: Sequence[str]

    @property
    def size(self) -> int:
        return sum(1 if state is None else len(self.sources) for state in self.states)

    def built(self, merge: _Merge) -> list[Way | None]:
        ways: list[Way | None] = []
        for state in self.states:
            if state is None:
                ways.append(None)
            else:
                ways += [_way(merge, self.number, state, self.app, of) for of in self.sources]
        return ways


def _sources(runs: Sequence[_Run], owners: frozenset[str]) -> list[str]:
    """The sources a run of an unknown one may have whose owner is one of `owners`: each known one, or one of its
    own."""
    known = {one.source for one in runs if one.owner in owners and one.source is not None}
    return [*sorted(known), *(f"unknown {one.number}" for one in runs if one.source is None)]


def _runs(merge: _Merge, rows: Sequence[Row]) -> list[list[_Ways]]:
    """For each check run that may count the ways it can have been at the merge, the oldest first."""
    numbers: dict[int, list[Row]] = {}
    for row in rows:
        if row.kind == "check_run":
            numbers.setdefault(row.number, []).append(row)
    runs = [_Run(number, tuple(seen), place > 0) for place, (number, seen) in enumerate(sorted(numbers.items()))]
    there = [one for one in runs if None not in one.states(merge.at, own=one.owner == OWN)]
    newest = max((one.number for one in there if one.owner == OWN), default=0)
    runs = [one for one in runs if one.owner != OWN or one.number >= newest]  # it replaced the controller's older ones
    others = [state for one in runs if one.owner != OWN for state in one.states(merge.at, own=False)]
    alike = len({None if state is None else state.conclusion for state in others}) < 2  # then no source matters
    lost = _lost(merge, runs, {one.source for one in there})
    own_app = display.app()
    found: list[list[_Ways]] = []
    for place, source in enumerate(lost, start=1):  # of the lowest numbers
        owners = [(OWN, own_app), (f"lost {place}", (0, _OTHER))] if source is None else [(source, (0, _OTHER))]
        found.append([_Ways(place, _either(merge.at), app, [of]) for of, app in owners])
    # one list each for all runs of an unknown source: of a workflow of GitHub, and of nobody the hub knows
    unknown = {ACTIONS: _sources(runs, frozenset({ACTIONS})), NOBODY: _sources(runs, frozenset({ACTIONS, APP}))}
    for run in runs:
        ways: list[_Ways] = []
        number = run.number + len(lost)
        if run.owner in (OWN, NOBODY):
            ways.append(_Ways(number, run.states(merge.at, own=True), own_app, [OWN]))
        if run.owner != OWN:
            app = run.app[0] or 0, run.app[1] or _OTHER
            sources = [run.source or f"unknown {run.number}"]
            if run.source is None and (lost or not alike):
                sources = unknown[run.owner]
            ways.append(_Ways(number, run.states(merge.at, own=False), app, sources))
        found.append(ways)
    return found


def _lost(merge: _Merge, runs: Sequence[_Run], there: set[str | None]) -> list[str | None]:
    """The hub's own rows of a run begun after the merge that it had before it: each held an older run then. Where no
    source knows one of the controller, or of the row's own workflow, nothing is known of it but its source: None where
    the row names no workflow. `there` are the sources of the runs that surely stood."""
    found: list[str | None] = []
    for run in runs:
        for one in run.seen:
            held = one.since is not None and one.since <= merge.at
            if held and run.states(merge.at, own=True) == [None]:
                source = run.source if one.workflow and run.owner == ACTIONS else None
                if (source or OWN) not in there:
                    found.append(source)
    return found


class _Post(NamedTuple):
    """A status that stood at the merge, in one of the `states`. A `login` no account can have names nobody
    (`reviews.LOGIN_RE`): then it may be the controller's or that of another account."""

    states: tuple[str, ...]
    at: datetime
    login: str

    @property
    def named(self) -> bool:
        return reviews.LOGIN_RE.fullmatch(self.login) is not None

    @property
    def size(self) -> int:
        return len(self.states) * (1 if self.named else 2)

    def built(self, merge: _Merge, number: int) -> list[dict[str, Any]]:
        return [
            {
                "id": number,
                "context": merge.name,
                "state": state,
                "description": f"[{merge.digest(state, self.at)}] ",
                "creator": {"login": account},
                "created_at": format_time(self.at),
            }
            for state in self.states
            for account in ([self.login] if self.named else [merge.login, _OTHER])
        ]


def _orders(merge: _Merge, rows: Sequence[Row]) -> list[list[_Post]]:
    """The statuses that stood at the merge in each order they can have been posted in, the oldest first, from the
    controller's newest one on, which replaced the older ones. The mirror keeps each status under GitHub's ID. The hub's
    own row may name another one (`pulls.graphql` derives it from the node ID), so it is the same status where time and
    state are equal, else one more, whose account nobody kept. Of the same second as others it may be older or newer
    than each of them; of more than `MOST` places one more says enough. Where the hub's own row is of a later status but
    was there before the merge, and the mirror knows none of the controller, an unknown one stood."""
    found = [row for row in rows if row.kind == "status"]
    mirrored = sorted((row for row in found if row.since is None and row.at <= merge.at), key=lambda row: row.number)
    stood = [_Post((row.conclusion or "pending",), row.at, row.login or "") for row in mirrored]
    orders = [stood]
    for row in found:
        if row.since is None:
            continue
        own = _Post((row.conclusion or "pending",), row.at, row.login or "")
        if row.at > merge.at:
            if row.since <= merge.at and not any(one.login == merge.login for one in stood):
                orders = [[_Post((SUCCESS, FAILURE), merge.at, ""), *stood]]
        elif not any((one.at, one.states) == (own.at, own.states) for one in stood):
            first = sum(one.at < own.at for one in stood)
            last = sum(one.at <= own.at for one in stood)
            orders = [[*stood[:place], own, *stood[place:]] for place in range(first, last + 1)[: MOST + 1]]
    return [_from_newest(merge, order) for order in orders]


def _from_newest(merge: _Merge, order: list[_Post]) -> list[_Post]:
    """The statuses from the controller's newest one on."""
    return order[max((place for place, one in enumerate(order) if one.login == merge.login), default=0) :]


class _Stored:
    """GitHub's answers about the head of `_HEAD` from rebuilt entries of one name, the oldest first."""

    def __init__(self, runs: Iterable[Way | None], statuses: Sequence[dict[str, Any]]) -> None:
        found = [way for way in runs if way is not None]
        newest = {source: run["id"] for run, source in found}
        self.runs = [run for run, _ in found]
        self.latest = [run for run, source in found if run["id"] == newest[source]]
        self.statuses = list(reversed(statuses))  # the live functions read a list alone, as GitHub's answer has it

    async def items(self, _path: str, **_query: Any) -> list[dict[str, Any]]:
        """GitHub's latest check runs: the newest one of each source."""
        return self.latest

    async def get(self, path: str, query: dict[str, Any]) -> Any:
        if path.endswith("/status"):
            return {"statuses": self.statuses[:1]}  # the newest one of the one context
        size = query["per_page"]
        page = slice((query["page"] - 1) * size, query["page"] * size)
        return self.statuses[page] if path.endswith("/statuses") else {"check_runs": self.runs[page]}


def _at_once(coroutine: Coroutine[Any, Any, str | None]) -> str | None:
    """The answer of a judgement whose reads are all stored, so it waits for nothing."""
    try:
        coroutine.send(None)
    except StopIteration as ended:
        answer: str | None = ended.value
        return answer
    coroutine.close()
    raise RuntimeError("a stored answer never waits")


async def _judge(merge: _Merge, read: _Stored) -> str | None:
    """What the live functions say of the entries; None where they cannot say it."""
    listed = await hubfacts.check_lists(read, merge.repo, _HEAD)
    lists, aggregate = await hubfacts.judged_lists(read, merge.repo, _HEAD, _CURRENT, listed, heavy=merge.left_out)
    if lists is None:
        return None
    if merge.name == light.STATUS and (aggregate is None or aggregate.state != SUCCESS):
        return FAILURE
    if checks.checks_state(*lists) not in (SUCCESS, "none"):
        return FAILURE
    runs, statuses = lists
    passed = any(run["conclusion"] == SUCCESS for run in runs) or any(one["state"] == SUCCESS for one in statuses)
    return SUCCESS if passed else NOTHING


def _product(sizes: Iterable[int]) -> int:
    """The product of numbers of ways, each at least 1, up to the first step beyond `MOST`."""
    ways = 1
    for size in sizes:
        ways *= size
        if ways > MOST:
            break
    return ways


def _green(runs: Sequence[Sequence[_Ways]], orders: Sequence[Sequence[_Post]]) -> bool:
    """Whether any of the ways holds an entry that passed."""
    states = (state for ways in runs for one in ways for state in one.states)
    if any(state is not None and state.conclusion == SUCCESS for state in states):
        return True
    return any(SUCCESS in post.states for order in orders for post in order)


def verdict(
    repo: str,
    name: str,
    rows: Sequence[Row],
    merged: datetime,
    *,
    passed: datetime | None,
    heavy: frozenset[str] | None,
) -> str | None:
    """How the check `name` of the merged head stood: `SUCCESS`, `FAILURE` or `NOTHING` where every way the `rows` can
    have been at the merge says the same, None where that is not known (module docstring)."""
    login = light.controller()
    if login is None:
        return None if rows else FAILURE
    found: set[str | None] = set()
    for kindly in (False, True):
        merge = _Merge(repo, name, merged, login, passed, heavy, kindly)
        runs, orders = _runs(merge, rows), _orders(merge, rows)
        if name == light.STATUS and not _green(runs, orders):
            return FAILURE
        posted = sum(_product(post.size for post in order) for order in orders)
        if posted * _product(sum(one.size for one in ways) for ways in runs) > MOST:
            return None
        stood = [[way for one in ways for way in one.built(merge)] for ways in runs]
        for order in orders:
            posts = [post.built(merge, number) for number, post in enumerate(order, start=1)]
            for chosen, statuses in product(product(*stood), product(*posts)):
                found.add(_at_once(_judge(merge, _Stored(chosen, statuses))))
                if len(found) > 1:
                    return None
    return found.pop()
