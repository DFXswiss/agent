"""The light checks run on the merge result before the hub merges (ADR-1660 section 4, "The merge result is checked").

**The rule** (`judge`, asked by the executor right before its merge write). The light checks of a head saw the base as
the head contains it, judged only what the head itself brings and may be hours old. So a request of the hub's own paths
merges only as a member of a group whose merge result was green while nothing but this group was merged since
(`stands`), also where its head contains the newest base. Every other one waits with `WAIT`, and here a base merge into
the head (`basetake`) is never needed.

**Where it holds** (`covers`, `BASES`) is a setting: the field `merge_result` of the organization's merge rule of the
repository and base (`automerge.mergerules`), read with every decision, so a change counts at once. Elsewhere
`basetake` alone holds. A repository without a light workflow the hub knows (`light.workflows_of`) has nothing that
could turn green: there the setting counts as off, and no save turns it on. Once it is off, the group of the base ends
and whoever waits is due at once (`_release`).

**As the base judges** (`AHEAD_MINUTES`). On the branch of a group the workflow judges the two lists of the release gate
in the mode of the base, where every reason counts, at the time of the run and that much later. So a row that gets too
old before the base's own run ends shows before the merge.

**A group** (`choose`) is up to `MOST` waiting requests, the oldest first. The hub merges them one after the other into
a branch of its own that begins at the newest base it knows (`check_writer`), starts the light workflows there once and
reads their result from the mirror of GitHub's deliveries (`RUNS`); it asks GitHub nothing (KONZEPT E-93). So several
pull requests cost one run. A fresh group begins at most every `SPACING_SECONDS`; the search below waits for nothing.

**Only the hub's merges in between** (`between`). The base's heads are followed back from the newest one to the commit
the group began at (`hub.core_branch_head`); each has to be the merge of a member. Any other one, a head the hub cannot
follow back, or a member that ended without its merge voids the result: what was proven is the content of all of them.

**Red** (`_red`). The next group is the first half of the red one; a green half merges. The cause is a head that was red
alone in two runs, on a base whose own checks are green: its request ends `refused` with `RED`, and the audit row names
the run. So a test that is red only sometimes, or only together with another head, blames nobody for one red run. A base
that is exactly a group the check found green counts as green before its own run ended (`proven`). Where the base has no
result, such a head rests until the base has one or moves (`unsure`), and the others go on.

**A red base** (`_repairs`). No head is blamed. The waiting heads are tried together, so several renewals that are green
only with each other merge, and then each alone, the newest first, so one repair merges beside heads that are red by
themselves. A head that comes later begins a new group of all, and after `PAUSE_SECONDS` everything is tried again. Two
repairs that are green only together are not found while a third waiting head is red by itself.
A base with a row that is too old counts as red although its last run was green (`AGED`): time alone did that.

**A merge GitHub refuses** (`refused`) leaves that member out and the others go on; its request ends with `REFUSED`
after `REFUSED_MOST` builds.

**Begun by events** (KONZEPT E-105): a request that begins to wait, the end of a run on the group or the base, and a
base that moved wake the job at once (`merging.signals`); its interval is the safety net and the clock of the times
below.

**Kept** in `hub.core_branch.merge_check`, one value per base, changed only from the value it was read as (`_keep`), so
two processes never build the same group. A build that never ended, a run that never began or never ended, and a green
group that does not merge end after `BUILD_SECONDS`, `RESULT_SECONDS`, `RUN_SECONDS` and `GREEN_SECONDS`.

**What it does not see**: a merge by hand the hub was not told of yet when the write is sent, and the states between the
merges of one group, of which only the last one was checked. A person's own request and a release base are never held
here (`basetake.applies`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.coordinator import light
from agent_hub.crypto.ids import uuid7
from agent_hub.jobs import wake
from agent_hub.merging import basetake, basewait, requests
from agent_hub.pulls import owner

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[Connection]
LOG = logging.getLogger("agent_hub.merging")
CHECK_JOB = "merging.check"
"""The job that builds and judges the groups (`merging.jobs`), woken when a request begins to wait."""
WAIT = requests.CHECK_WAIT
RED = requests.CHECK_RED
REFUSED = "github_refused"
"""The end of a request whose merge into the group GitHub refused `REFUSED_MOST` times, as of one into the base."""
REFUSED_MOST = 3
MOST = 30
"""The members of one group at most."""
SPACING_SECONDS = 360
"""The time between two fresh groups of a base at least."""
PAUSE_SECONDS = 1800
"""How long after the last group of all, on a red base on which every head was tried alone as well, all begins again."""
RETRY_SECONDS = 60
"""The time after a build that failed."""
BUILD_SECONDS = 300
RESULT_SECONDS = 900
"""How long a group waits for the first sign of its runs."""
RUN_SECONDS = 3600
"""How long a group waits for the end of runs the hub knows, which may wait for a runner first."""
GREEN_SECONDS = 900
AHEAD_MINUTES = 45
"""How far ahead the merge result is judged (`scripts/list_checks.py --ahead`, platform-pr-check.yml): the rest of its
run, `GREEN_SECONDS`, and the wait for a runner and the run of the base after the merge."""
SEEN_SECONDS = 120
"""How long a new group waits for the push event of the hub's own last merge."""
KEPT_BLAMED = 20
KEPT_REFUSED = 2 * MOST
WAITING_READ = 200
RUNS_READ = 50
IDLE, BUILDING, RUNNING, GREEN = "idle", "building", "running", "green"
PHASES = frozenset({IDLE, BUILDING, RUNNING, GREEN})
OPEN, PASSED, FAILED, LOST = "open", "passed", "failed", "lost"
"""What the runs of a commit say: no result yet, all green, one red, or one that ended without a result."""


@dataclass(frozen=True)
class Member:
    """One request of a group with the pinned head."""

    request: UUID
    number: int
    head: str


@dataclass(frozen=True)
class State:
    """What the hub keeps of a base (module docstring). No group is fresh before `hold`, none begins before `rest`.
    `suspects` are the heads of the last red group and `alone` the one that was red alone once. `broken` is the newest
    base that was red itself, `tried` the heads of the last group of all on it and `passed` those tried alone. `blamed`
    are the causes with their runs, `unsure` heads that were red alone twice, each with its base and run, `refused`
    heads with how often GitHub refused them, and `proven` is the newest base that is exactly a green group."""

    phase: str = IDLE
    group: str = ""
    tip: str | None = None
    members: tuple[Member, ...] = ()
    commit: str | None = None
    at: datetime | None = None
    hold: datetime | None = None
    suspects: tuple[str, ...] = ()
    broken: str | None = None
    passed: tuple[str, ...] = ()
    blamed: tuple[tuple[str, int], ...] = ()
    rest: datetime | None = None
    alone: str | None = None
    tried: tuple[str, ...] = ()
    unsure: tuple[tuple[str, str, int], ...] = ()
    refused: tuple[tuple[str, int], ...] = ()
    proven: str | None = None


@dataclass(frozen=True)
class Verdict:
    """What the runs of a commit say; `begun`: no result yet, and the hub knows a run."""

    word: str = OPEN
    run: int = 0
    begun: bool = False


@dataclass(frozen=True)
class Seen:
    """What the database says now: the newest base `tip` (None while it is not certain), whether it is the hub's `own`
    newest merge, whether the group still `stands`, a member merges right now (`busy`), which members' requests are
    `open`, who waits, and the results."""

    now: datetime
    tip: str | None = None
    own: bool = False
    stands: bool = True
    busy: bool = False
    open: frozenset[UUID] = frozenset()
    waiting: tuple[Member, ...] = ()
    group: Verdict = Verdict()
    base: Verdict = Verdict()


@dataclass(frozen=True)
class Order:
    """One group to build: `check_writer` merges the members into the branch of `base` and starts the workflows."""

    org: str
    repo: str
    base: str
    tip: str
    members: tuple[Member, ...]


@dataclass(frozen=True)
class Built:
    """The commit of the group with its members; `left` are those GitHub could not merge into it, `conflicts` the ones
    of them that did not merge into the base itself either, and `refused` those whose merge GitHub refused."""

    commit: str | None
    members: tuple[Member, ...]
    left: tuple[Member, ...] = ()
    conflicts: tuple[Member, ...] = ()
    refused: tuple[Member, ...] = ()


class BuildFailed(Exception):
    """The group was not built or its workflows did not start; the message is a code."""


Builder = Callable[[Order], Built]
BUILDER: list[Builder | None] = [None]
"""The hub's builder (`merging.jobs.wire`); None: this hub cannot check a merge result, and `basetake` alone holds."""


def dump(state: State) -> dict[str, Any]:
    """The state as the column keeps it."""
    return {
        "phase": state.phase,
        "group": state.group,
        "tip": state.tip,
        "members": [[str(each.request), each.number, each.head] for each in state.members],
        "commit": state.commit,
        "at": None if state.at is None else state.at.isoformat(),
        "hold": None if state.hold is None else state.hold.isoformat(),
        "suspects": list(state.suspects),
        "broken": state.broken,
        "passed": list(state.passed),
        "blamed": [list(each) for each in state.blamed],
        "rest": None if state.rest is None else state.rest.isoformat(),
        "alone": state.alone,
        "tried": list(state.tried),
        "unsure": [list(each) for each in state.unsure],
        "refused": [list(each) for each in state.refused],
        "proven": state.proven,
    }


def load(kept: object) -> State:
    """The kept state; one out of form, as of another version of the hub, counts as none and merges nobody."""
    if not isinstance(kept, Mapping):
        return State()
    try:
        state = State(
            phase=str(kept["phase"]),
            group=str(kept["group"]),
            tip=kept["tip"],
            members=tuple(Member(UUID(each[0]), int(each[1]), str(each[2])) for each in kept["members"]),
            commit=kept["commit"],
            at=None if kept["at"] is None else datetime.fromisoformat(kept["at"]),
            hold=None if kept["hold"] is None else datetime.fromisoformat(kept["hold"]),
            suspects=tuple(map(str, kept["suspects"])),
            broken=kept["broken"],
            passed=tuple(map(str, kept["passed"])),
            blamed=tuple((str(each[0]), int(each[1])) for each in kept["blamed"]),
            rest=None if kept["rest"] is None else datetime.fromisoformat(kept["rest"]),
            alone=kept["alone"],
            tried=tuple(map(str, kept["tried"])),
            unsure=tuple((str(each[0]), str(each[1]), int(each[2])) for each in kept["unsure"]),
            refused=tuple((str(each[0]), int(each[1])) for each in kept["refused"]),
            proven=kept["proven"],
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return State()
    return state if state.phase in PHASES and (state.phase == IDLE or state.at is not None) else State()


def _idle(state: State, **changed: Any) -> State:
    """The state without its group."""
    return replace(state, **{"phase": IDLE, "group": "", "tip": None, "members": (), "commit": None, **changed})


def _heads(members: Iterable[Member]) -> tuple[str, ...]:
    return tuple(each.head for each in members)


def settle(state: State, seen: Seen) -> State:
    """What became of the group of `state` (module docstring)."""
    state = _sure(state, seen)
    if state.phase == IDLE or state.at is None:
        return state
    age = (seen.now - state.at).total_seconds()
    if state.phase == BUILDING:
        return state if age < BUILD_SECONDS else _idle(state, suspects=())
    if seen.busy:  # a member merges right now: its commit may be the newest head already, without its record
        return state
    if not seen.stands:
        return _idle(state)
    return _green(state, seen, age) if state.phase == GREEN else _ran(state, seen, age)


def _sure(state: State, seen: Seen) -> State:
    """The heads that were red alone twice on a base without a result (`unsure`): a green base makes them the cause, a
    red one or another base begins anew with them."""
    if not state.unsure or seen.tip is None:
        return state
    here = tuple(each for each in state.unsure if each[1] == seen.tip)
    if seen.base.word == PASSED:
        causes = tuple((head, run) for head, _tip, run in here)
        return replace(state, blamed=(*state.blamed, *causes)[-KEPT_BLAMED:], unsure=())
    return replace(state, unsure=() if seen.base.word == FAILED else here)


def _green(state: State, seen: Seen, age: float) -> State:
    """The group may merge; it ended once all of it did, and then the base is what the check found green."""
    if age < GREEN_SECONDS and (seen.open or seen.tip is None):
        return state
    return _idle(state, proven=seen.tip if seen.own and not seen.open else None)


def _ran(state: State, seen: Seen, age: float) -> State:
    """What the light checks of the group say."""
    heads = _heads(state.members)
    if seen.group.word == PASSED:
        left = tuple(each for each in state.suspects if each not in heads)
        return replace(state, phase=GREEN, at=seen.now, suspects=left, alone=_other(state.alone, heads))
    if seen.group.word == FAILED:
        return _red(state, seen)
    if seen.group.word == OPEN and age < (RUN_SECONDS if seen.group.begun else RESULT_SECONDS):
        return state
    if state.broken == state.tip and len(heads) == 1:  # on a red base the next head goes on
        return _idle(state, suspects=(), passed=(*state.passed, *heads))
    return _idle(state, suspects=(), tried=())


def _other(alone: str | None, heads: Sequence[str]) -> str | None:
    return None if alone in heads else alone


def _red(state: State, seen: Seen) -> State:
    """The group was red (module docstring, "Red" and "A red base")."""
    heads = _heads(state.members)
    single = heads if len(heads) == 1 else ()
    if seen.base.word == FAILED:
        if state.broken == state.tip:
            return _idle(state, passed=(*state.passed, *single), suspects=())
        return _idle(state, broken=state.tip, tried=heads, passed=single, suspects=(), alone=None)
    if not single:
        return _idle(state, suspects=heads)
    head, run = heads[0], seen.group.run
    if state.alone != head:
        return _idle(state, suspects=heads, alone=head)
    if seen.base.word == PASSED:
        return _idle(state, blamed=(*state.blamed, (head, run))[-KEPT_BLAMED:], suspects=(), alone=None)
    unsure = (*state.unsure, (head, cast(str, state.tip), run))[-KEPT_BLAMED:]
    return _idle(state, unsure=unsure, suspects=(), alone=None)


def ended(state: State) -> dict[str, int | None]:
    """The heads that leave the check with the end of their request: the causes with their run, and those GitHub refused
    too often (None)."""
    refused: dict[str, int | None] = {head: None for head, count in state.refused if count >= REFUSED_MOST}
    return refused | dict(state.blamed)


def _repairs(state: State, waiting: Sequence[Member], now: datetime) -> tuple[Sequence[Member], dict[str, Any]]:
    """The next members on a red base (module docstring, "A red base"), and what else of the state changes."""
    newest = waiting[-MOST:]
    fresh: dict[str, Any] = {"tried": _heads(newest), "hold": now + timedelta(seconds=SPACING_SECONDS)}
    came = len(newest) > 1 and not set(_heads(newest)) <= set(state.tried)
    if came and (state.hold is None or now >= state.hold):
        return newest, fresh
    left = [each for each in reversed(waiting) if each.head not in state.passed]
    if left:
        return left[:1], {}
    if state.hold is None or now >= state.hold + timedelta(seconds=PAUSE_SECONDS - SPACING_SECONDS):
        return newest, {**fresh, "passed": ()}
    return (), {}


def choose(state: State, seen: Seen, group: str) -> State:
    """The state with the next group to build under the name `group`, unchanged where none begins now."""
    out = ended(state).keys() | {each[0] for each in state.unsure}
    waiting = [each for each in seen.waiting if each.head not in out]
    resting = state.rest is not None and seen.now < state.rest
    if state.phase != IDLE or seen.tip is None or not waiting or resting:
        return state
    suspects = [each for each in waiting if each.head in state.suspects]
    members: Sequence[Member] = ()
    more: dict[str, Any] = {}
    if seen.base.word == FAILED and state.broken == seen.tip:
        members, more = _repairs(state, waiting, seen.now)
    elif suspects:
        members = suspects[: (len(suspects) + 1) // 2]
    elif state.hold is None or seen.now >= state.hold:
        members, more = waiting[:MOST], {"hold": seen.now + timedelta(seconds=SPACING_SECONDS)}
    if not members:
        return state
    group_ = {"phase": BUILDING, "group": group, "tip": seen.tip, "members": tuple(members), "commit": None}
    return replace(state, **{**group_, "at": seen.now, "suspects": _heads(suspects), **more})


def _counted(state: State, found: Built) -> tuple[tuple[str, int], ...]:
    """How often GitHub refused each head, after this build."""
    counts = dict(state.refused)
    for each in found.members:
        counts.pop(each.head, None)
    for each in found.refused:
        counts[each.head] = counts.pop(each.head, 0) + 1
    return tuple(counts.items())[-KEPT_REFUSED:]


def built(state: State, found: Built | None, now: datetime) -> State:
    """The state after the build of its group, None for one that failed: that one is built again after its time."""
    if found is None:
        later = now + timedelta(seconds=RETRY_SECONDS)
        return _idle(state, rest=later, hold=later, tried=())
    refused = _counted(state, found)
    if found.commit is None or not found.members:
        passed = (*state.passed, *_heads(state.members)) if state.broken == state.tip else state.passed
        return _idle(state, refused=refused, passed=passed, suspects=())
    return replace(state, phase=RUNNING, commit=found.commit, members=found.members, at=now, refused=refused)


def between(way: Sequence[Sequence[Any]], base: str) -> list[str] | None:
    """The heads of the base after `base`, from the rows of `WAY` (each head with the one a plain push named before it,
    the newest first); None where the way does not lead there."""
    heads: list[str] = []
    for head, before in way:
        if head == base:
            return heads
        heads.append(str(head))
        if before == base:
            return heads
    return None


_BASE: LiteralString = (
    "SELECT b.id, r.org_id, r.full_name, b.name, b.head_sha, r.github_id, r.id, b.merge_check, mr.merge_result"
    " FROM hub.core_repo r JOIN hub.core_branch b ON b.repo_id = r.id AND b.unlisted_at IS NULL"
    " JOIN hub.core_merge_rule mr ON mr.org_id = r.org_id AND mr.repo = lower(r.full_name) AND mr.base = b.name"
    " WHERE r.unlisted_at IS NULL AND r.coordinated"
)
"""The listed bases that have a merge rule, each with what the rule says now, by the primary key of the rule."""
ONE = _BASE + " AND r.org_id = %(org)s AND r.full_name = %(repo)s AND b.name = %(base)s AND mr.merge_result"
"""The base of one request where the setting is on, by the unique names of the repository and the branch."""
BASES = (
    _BASE + " AND (COALESCE(b.merge_check ->> 'phase', '" + IDLE + "') <> '" + IDLE + "'"
    " OR EXISTS (SELECT 1 FROM hub.merge_request q WHERE q.org_id = r.org_id AND q.repo = r.full_name"
    " AND q.base = b.name AND q.state = 'queued' AND q.reason = '" + WAIT + "'))"
)
"""The bases with a group or a waiting request: the one statement of a pass without work. Also those whose setting is
off now: no rule is ever deleted, so a base that was checked before still has its row (`_release`)."""
WAITING: LiteralString = (
    "SELECT q.id, q.number, q.head_sha, EXISTS (SELECT 1 FROM hub.core_pull p WHERE p.repo_id = %(repo_id)s"
    " AND p.number = q.number AND p.state = 'open' AND NOT p.draft AND p.head_sha = q.head_sha AND p.base = q.base)"
    " FROM hub.merge_request q WHERE q.org_id = %(org)s AND q.repo = %(repo)s AND q.base = %(base)s"
    " AND q.state = 'queued' AND q.reason = '" + WAIT + "' AND q.looked_at IS NOT NULL"
    " ORDER BY q.created_at, q.id LIMIT %(limit)s"
)
"""The requests that wait for the check, the oldest first, each with whether its pull request still has the pinned head
and base; `merge_request_queued` and the unique key of the pull request."""
FROZEN = "SELECT EXISTS (SELECT 1 FROM hub.merge_freeze WHERE org_id = %s AND frozen)"
MEMBERS = "SELECT id, state, merge_sha FROM hub.merge_request WHERE id = ANY(%s)"
WAY: LiteralString = (
    "WITH RECURSIVE way AS (SELECT h.head_sha, h.before_sha, 0 AS step FROM hub.core_branch_head h"
    " WHERE h.branch_id = %(branch)s AND h.head_sha = %(head)s"
    " UNION ALL SELECT h.head_sha, h.before_sha, w.step + 1 FROM way w"
    " JOIN hub.core_branch_head h ON h.branch_id = %(branch)s AND h.head_sha = w.before_sha"
    " WHERE w.step < %(steps)s AND w.head_sha <> %(base)s) SELECT head_sha, before_sha FROM way ORDER BY step"
)
"""The newest head of the base and those before it back to `base`, at most one per member, by the key of the table."""
LAST = (
    "SELECT m.merge_sha, m.ended_at, EXISTS (SELECT 1 FROM hub.core_branch_head h WHERE h.branch_id = %(branch)s"
    " AND h.head_sha = m.merge_sha) FROM hub.merge_request m WHERE m.org_id = %(org)s AND m.repo = %(repo)s"
    " AND m.base = %(base)s AND m.state = 'merged' ORDER BY m.ended_at DESC LIMIT 1"
)
"""The hub's newest merge into the base (`merge_request_merged_base`) and whether its push event came."""
RUNS = (
    "SELECT head_sha, workflow_file, id, status, conclusion FROM hub.gh_workflow_run WHERE repository_id = %s"
    " AND head_sha = ANY(%s) AND owner = %s AND workflow_file = ANY(%s) AND conclusion IS DISTINCT FROM 'skipped'"
    " ORDER BY id DESC, attempt DESC LIMIT %s"
)
"""The runs of the light workflows, named by their whole path as GitHub does, on the group and on the base, the newest
first (`gh_workflow_run_head`)."""
AGED: LiteralString = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_list_row l WHERE l.repo_id = %(repo_id)s AND l.branch = %(base)s"
    " AND l.gone_at IS NULL AND l.state = 'run' AND greatest(l.at + %(age)s, CASE WHEN NOT l.ignored_unreadable"
    " AND l.ignored_until <= %(now)s + %(ignore)s THEN l.ignored_until END) <= %(now)s + %(ahead)s)"
)
"""Whether a row of the base's two lists is too old, or will be while a merge result counts (`AHEAD_MINUTES`); an ignore
that is valid keeps it until it ends, as `measuring.renewal` counts."""
KEEP = (
    "UPDATE hub.core_branch SET merge_check = %s WHERE id = %s AND merge_check IS NOT DISTINCT FROM %s::jsonb"
    " RETURNING id"
)
DUE = (
    "UPDATE hub.merge_request SET looked_at = NULL WHERE id = ANY(%s) AND state = 'queued' AND reason = '" + WAIT + "'"
    " RETURNING id"
)
"""Let the executor take these requests now (`left_out`)."""
REREAD = "UPDATE hub.core_pull SET changed_at = %s WHERE repo_id = %s AND number = %s"
"""Have the facts of a pull request built again (as `basetake.reread`), by its unique key."""


def left_out(now: LiteralString) -> LiteralString:
    """Whether the queued request `q` waits for the check, so no pass of the executor takes it: until the job makes it
    due (`DUE`), and for half an hour at most, so a hub whose job stands still looks again."""
    return (
        "COALESCE(q.reason, '') = '" + WAIT + "' AND q.looked_at IS NOT NULL AND NOT q.cancel_requested"
        " AND q.looked_at > " + now + " - interval '30 minutes'"
    )


def covers(connection: Connection, row: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """The base (`ONE`) of a request the base rules reach (`basetake.applies`) while its merge result is checked, else
    None (module docstring, "Where it holds"). One statement, and none without a builder or a known light workflow."""
    if BUILDER[0] is None or not light.workflows_of(str(row[3])):
        return None
    return connection.execute(ONE, {"org": row[1], "repo": row[3], "base": row[5]}).fetchone()


def merged(pool: Pool, row: tuple[Any, ...]) -> None:
    """A claimed request merged: where its merge result is checked, the next member of its group follows at once."""
    with pool.connection() as connection:
        base = covers(connection, row)
    if base is not None:
        wake(basewait.EXECUTE_JOB)


def _stands(
    connection: Connection, branch: UUID, tip: str | None, state: State, found: Sequence[Sequence[Any]]
) -> bool:
    """Nothing but members of the group was merged since it began, and none of them ended without its merge (`found`,
    the rows of `MEMBERS`)."""
    if tip is None or state.tip is None or len(found) != len(state.members):
        return False
    if any(each[1] not in ("queued", "running", "merged") for each in found):
        return False
    if tip == state.tip:
        return True
    keys = {"branch": branch, "head": tip, "base": state.tip, "steps": len(state.members)}
    since = between(connection.execute(WAY, keys).fetchall(), state.tip)
    return since is not None and set(since) <= {each[2] for each in found if each[1] == "merged"}


def _members(connection: Connection, state: State) -> list[tuple[Any, ...]]:
    return connection.execute(MEMBERS, ([each.request for each in state.members],)).fetchall() if state.members else []


def judge(connection: Connection, row: tuple[Any, ...]) -> tuple[bool, basetake.Found | None]:
    """Whether the rule holds for the claimed request (`covers`), and what holds it back before its merge write; None
    when the merge follows."""
    found = covers(connection, row)
    if found is None:
        return False, None
    branch, tip, state, head = found[0], found[4], load(found[7]), str(row[6])
    out = ended(state)
    if head in out:
        return True, basetake.Found(REFUSED if out[head] is None else RED, run=out[head])
    mine = any(each.request == row[0] and each.head == head for each in state.members)
    if state.phase == GREEN and mine and _stands(connection, branch, tip, state, _members(connection, state)):
        return True, None
    return True, basetake.Found(WAIT)


def holds(connection: Connection, row: tuple[Any, ...], now: datetime) -> basetake.Found | None:
    """What the base holds back of a claimed request before its merge write: this rule where the merge result is
    checked, else the merge of the base into the head (`basetake.judge`)."""
    checked, found = judge(connection, row)
    return found if checked else basetake.judge(connection, row, now)


def verdict(rows: Sequence[Sequence[Any]], head: str | None, files: Sequence[str]) -> Verdict:
    """What the newest run of each light workflow says about a commit (`RUNS`)."""
    newest: dict[str, Sequence[Any]] = {}
    for row in rows:
        if row[0] == head:
            newest.setdefault(str(row[1]), row)
    done = [(str(row[4]), int(row[2])) for row in newest.values() if row[3] == "completed"]
    for conclusion, run in done:
        if conclusion == "failure":
            return Verdict(FAILED, run)
    if any(conclusion not in ("success", "neutral") for conclusion, _run in done):
        return Verdict(LOST)
    return Verdict(PASSED) if files and len(done) == len(files) else Verdict(begun=bool(newest))


def _tip(connection: Connection, base: Sequence[Any], now: datetime) -> tuple[str | None, bool]:
    """Where a new group begins: the newest head of the base, None while the push event of the hub's own last merge is
    still on its way; and whether that head is this merge."""
    keys = {"branch": base[0], "org": base[1], "repo": base[2], "base": base[3]}
    last = connection.execute(LAST, keys).fetchone()
    if last is not None and not last[2] and now - last[1] < timedelta(seconds=SEEN_SECONDS):
        return None, False
    return cast(str | None, base[4]), last is not None and last[0] == base[4]


def _aged(connection: Connection, base: Sequence[Any], now: datetime) -> bool:
    """Whether time alone turns the base red (`AGED`)."""
    ahead = timedelta(minutes=AHEAD_MINUTES)
    keys = {"repo_id": base[6], "base": base[3], "now": now, "ahead": ahead}
    keys |= {"age": owner.MAX_AGE, "ignore": owner.IGNORE_AHEAD}
    return cast(tuple[bool], connection.execute(AGED, keys).fetchone())[0]


def look(connection: Connection, base: Sequence[Any], state: State, now: datetime) -> tuple[Seen, tuple[UUID, ...]]:
    """What the database says about a base now, and the waiting requests whose pull request moved on."""
    rows = []
    if not cast(tuple[bool], connection.execute(FROZEN, (base[1],)).fetchone())[0]:
        keys = {"repo_id": base[6], "org": base[1], "repo": base[2], "base": base[3], "limit": WAITING_READ}
        rows = connection.execute(WAITING, keys).fetchall()
    found = _members(connection, state)
    files = tuple(f".github/workflows/{name}" for name in light.workflows_of(str(base[2])))
    account = str(base[2]).partition("/")[0]
    asked = [each for each in (state.commit, base[4]) if each is not None]
    runs = connection.execute(RUNS, (base[5], asked, account, list(files), RUNS_READ)).fetchall() if asked else []
    group, of_base = verdict(runs, state.commit, files), verdict(runs, base[4], files)
    if of_base.word in (OPEN, LOST) and state.proven is not None and state.proven == base[4]:
        of_base = Verdict(PASSED)
    red = group.word == FAILED or bool(state.unsure) or (state.broken is not None and state.broken == base[4])
    if red and of_base.word != FAILED and _aged(connection, base, now):  # only a red group asks who is the cause
        of_base = Verdict(FAILED)
    tip, own = _tip(connection, base, now)
    seen = Seen(
        now,
        tip=tip,
        own=own,
        stands=_stands(connection, base[0], base[4], state, found) if state.members else True,
        busy=any(each[1] == "running" for each in found),
        open=frozenset(each[0] for each in found if each[1] in ("queued", "running")),
        waiting=tuple(Member(row[0], int(row[1]), str(row[2])) for row in rows if row[3]),
        group=group,
        base=of_base,
    )
    return seen, tuple(row[0] for row in rows if not row[3])


def _keep(pool: Pool, branch: UUID, before: object, after: State) -> bool:
    """Write the state over the value it was decided on, as the column held it; False where another process changed it
    meanwhile."""
    old = None if before is None else Jsonb(before)
    with pool.connection() as connection, connection.transaction():
        return connection.execute(KEEP, (Jsonb(dump(after)), branch, old)).fetchone() is not None


def _due(pool: Pool, found: Iterable[UUID]) -> None:
    """The executor takes these requests in a pass that begins now."""
    idents = list(found)
    if not idents:
        return
    with pool.connection() as connection, connection.transaction():
        due = connection.execute(DUE, (idents,)).fetchall()
    if due:
        wake(basewait.EXECUTE_JOB)


def _build(pool: Pool, clock: Callable[[], datetime], base: Sequence[Any], state: State, builder: Builder) -> None:
    """Build the ordered group outside every transaction and keep what came of it."""
    order = Order(str(base[1]), str(base[2]), str(base[3]), cast(str, state.tip), state.members)
    found: Built | None = None
    try:
        found = builder(order)
    except BuildFailed as failed:
        LOG.warning("merging.check repo=%s base=%s not_built=%s", order.repo, order.base, failed)
    except Exception:
        LOG.exception("merging.check repo=%s base=%s: the build failed", order.repo, order.base)
    after = built(state, found, clock())
    if not _keep(pool, base[0], dump(state), after):
        return
    if after.phase == RUNNING:
        numbers = ",".join(str(each.number) for each in after.members)
        LOG.info("merging.check repo=%s commit=%s pulls=%s", order.repo, after.commit, numbers)
    # GitHub knows a conflict or another head the kept facts may not show yet
    stale = () if found is None else (*found.conflicts, *found.refused)
    if stale:
        with pool.connection() as connection, connection.transaction():
            for each in stale:
                connection.execute(REREAD, (clock(), base[6], each.number))
        _due(pool, (each.request for each in stale))


def _release(pool: Pool, base: Sequence[Any]) -> bool:
    """The setting of the base is off now: its group ends, and whoever waits is due, so the merge of the base into the
    head decides alone (`holds`). Whether the state changed."""
    after = _idle(load(base[7]))
    changed = base[7] is not None and dump(after) != base[7]
    if changed and not _keep(pool, base[0], base[7], after):
        return False
    keys = {"repo_id": base[6], "org": base[1], "repo": base[2], "base": base[3], "limit": WAITING_READ}
    with pool.connection() as connection:
        rows = connection.execute(WAITING, keys).fetchall()
    _due(pool, (row[0] for row in rows))
    return changed


def _step(pool: Pool, clock: Callable[[], datetime], base: Sequence[Any], builder: Builder) -> bool:
    """One look at a base: settle its group, make due whoever may go on, build the next one. Whether it changed."""
    if not (base[8] and light.workflows_of(str(base[2]))):
        return _release(pool, base)
    kept = load(base[7])
    now = clock()
    with pool.connection() as connection, connection.transaction():
        seen, moved = look(connection, base, kept, now)
    settled = settle(kept, seen)
    after = choose(settled, seen, uuid7(int(now.timestamp() * 1000)))
    changed = after != kept
    if changed and not _keep(pool, base[0], base[7], after):
        return False
    if kept.phase != settled.phase or kept.blamed != settled.blamed:
        LOG.info("merging.check repo=%s base=%s %s -> %s", base[2], base[3], kept.phase, settled.phase)
    out = ended(after)
    due = [*moved, *(each.request for each in seen.waiting if each.head in out)]
    if after.phase == GREEN:
        due.extend(each.request for each in after.members)
    _due(pool, due)
    if changed and after.phase == BUILDING:
        _build(pool, clock, base, after, builder)
    return changed


def run_pass(pool: Pool, clock: Callable[[], datetime]) -> int:
    """One pass of the job `merging.check`; the number of bases whose state changed. Without a builder it reads
    nothing."""
    builder = BUILDER[0]
    if builder is None:
        return 0
    with pool.connection() as connection:
        bases = connection.execute(BASES).fetchall()
    changed = 0
    for base in bases:
        try:
            changed += _step(pool, clock, base, builder)
        except Exception:  # one base's failure never stops the pass
            LOG.exception("merging.check repo=%s base=%s failed", base[2], base[3])
    return changed
