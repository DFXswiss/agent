"""How a check the platform's CI controller reports (`hubfacts.by_controller`, the aggregate `agent/ci` included) stood
at a merge, by the rows the hub still has of it.

**The live functions decide, not this module.** It rebuilds the check runs and statuses of one name as GitHub answered
them at the merge and gives them to the very functions that judge a head now (`hubfacts.check_lists`,
`hubfacts.judged_lists`, `checks.checks_state`): whose entry counts, which of two forms of one report, what a newer
green status outlived and which report of a heavy check is none.

**What is not provable is tried both ways.** The only judgement here is what an entry can have been at the merge: whose
it was, whether it was there, and how it stood (`_Run.states`, `_statuses`). Where the rows leave more than one answer,
each one is judged, and `verdict` answers only what all of them say. So what nothing proves is unknown, and what is
proven whichever way it was is never lost. Three questions have a kinder and a stricter answer for the whole name, so
both are tried for all entries together (`_Merge.kindly`): whether a green entry was of the base's definition, whether
the check was a heavy one, and when a run without a known start began.
"""

from __future__ import annotations

import math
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
    """When it ended, else when it began or was seen; for a status when it was posted."""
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
        source knows it, and of two the later one. An unfinished run is proven where the hub knew it by then. Otherwise
        one of the controller (`own`) may have been created later than the start it names
        (`cicontrol.checkruns._create`), unless the hub had its row before the merge and knows no older run that row can
        have been of. A run of GitHub that began before the merge was there; another App may end its run twice, so
        without a known begin everything is possible."""
        begun = [one.started for one in self.seen if one.started is not None]
        begun += [one.at for one in self.seen if one.conclusion is None and one.at <= merged]
        began = min(begun, default=None)
        ended = [one for one in self.seen if one.conclusion is not None and one.at <= merged]
        if ended:
            last = max(one.at for one in ended)
            said = dict.fromkeys(one.conclusion for one in ended if one.at == last)
            return [_State(conclusion, began, last) for conclusion in said]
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


def _sources(run: _Run, runs: Sequence[_Run]) -> list[str]:
    """The sources a run that is not the controller's may have: its own, else one of those known or one of its own."""
    if run.source is not None:
        return [run.source]
    owners = {ACTIONS} if run.owner == ACTIONS else {ACTIONS, APP}
    known = {one.source for one in runs if one.owner in owners and one.source is not None}
    return [*sorted(known), *(f"unknown {one.number}" for one in runs if one.source is None)]


def _runs(merge: _Merge, rows: Sequence[Row]) -> list[list[Way | None]]:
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
    found: list[list[Way | None]] = []
    for place, source in enumerate(lost, start=1):  # of the lowest numbers
        owners = [(OWN, own_app), (f"lost {place}", (0, _OTHER))] if source is None else [(source, (0, _OTHER))]
        found.append([_way(merge, place, state, app, of) for of, app in owners for state in _either(merge.at)])
    for run in runs:
        ways: list[Way | None] = []
        number = run.number + len(lost)
        if run.owner in (OWN, NOBODY):
            states = run.states(merge.at, own=True)
            ways += [None if state is None else _way(merge, number, state, own_app, OWN) for state in states]
        if run.owner != OWN:
            app = run.app[0] or 0, run.app[1] or _OTHER
            sources = [run.source or f"unknown {run.number}"] if alike and not lost else _sources(run, runs)
            for state in run.states(merge.at, own=False):
                ways += [None] if state is None else [_way(merge, number, state, app, of) for of in sources]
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


def _statuses(merge: _Merge, rows: Sequence[Row]) -> list[list[dict[str, Any]]]:
    """For each status that stood at the merge the ways it can have been, the oldest first, from the controller's newest
    one on, which replaced the older ones. The mirror keeps each status under GitHub's ID. The hub's own row may name
    another one (`pulls.graphql` derives it from the node ID), so it is the same status where time and state are equal,
    else one more, whose account nobody kept. A login no account can have names nobody (`reviews.LOGIN_RE`). Where the
    hub's own row is of a later status but was there before the merge, and the mirror knows none of the controller, an
    unknown one stood."""
    found = [row for row in rows if row.kind == "status"]
    stood = sorted((row for row in found if row.since is None and row.at <= merge.at), key=lambda row: row.number)
    lost = False
    for row in found:
        if row.since is None:
            continue
        if row.at > merge.at:
            lost = row.since <= merge.at and not any(one.login == merge.login for one in stood)
        elif not any((one.at, one.conclusion) == (row.at, row.conclusion) for one in stood):
            stood.insert(sum(one.at <= row.at for one in stood), row)
    stood = stood[max((place for place, one in enumerate(stood) if one.login == merge.login), default=0) :]
    entries: list[tuple[list[str], datetime, str]] = [([SUCCESS, FAILURE], merge.at, "")] if lost else []
    entries += [([row.conclusion or "pending"], row.at, row.login or "") for row in stood]
    ways = []
    for number, (states, at, login) in enumerate(entries, start=1):
        accounts = [merge.login, _OTHER] if reviews.LOGIN_RE.fullmatch(login) is None else [login]
        ways.append(
            [
                {
                    "id": number,
                    "context": merge.name,
                    "state": state,
                    "description": f"[{merge.digest(state, at)}] ",
                    "creator": {"login": account},
                    "created_at": format_time(at),
                }
                for state in states
                for account in accounts
            ]
        )
    return ways


class _Stored:
    """GitHub's answers about the head of `_HEAD` from rebuilt entries of one name, the oldest first."""

    def __init__(self, runs: Iterable[Way | None], statuses: Sequence[dict[str, Any]]) -> None:
        found = [way for way in runs if way is not None]
        newest = {source: run["id"] for run, source in found}
        self.runs = [run for run, _ in found]
        self.latest = [run for run, source in found if run["id"] == newest[source]]
        self.statuses = statuses[::-1]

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
        runs, statuses = _runs(merge, rows), _statuses(merge, rows)
        greens = [way for ways in runs for way in ways if way is not None and way[0]["conclusion"] == SUCCESS]
        posts = [way for ways in statuses for way in ways if way["state"] == SUCCESS]
        if name == light.STATUS and not greens and not posts:
            return FAILURE
        if math.prod(len(ways) for ways in (*runs, *statuses)) > MOST:
            return None
        for chosen, posted in product(product(*runs), product(*statuses)):
            found.add(_at_once(_judge(merge, _Stored(chosen, posted))))
            if len(found) > 1:
                return None
    return found.pop()
