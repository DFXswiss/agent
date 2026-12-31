"""Develop's rule of the pull request of a branch: a true copy of `agent_runner.contexts.store` at c592324a, the base of
#4598, its statements and functions from `BRANCH_OF` to `_reduced` and `proof_of_branch` as `develop_proof`, unchanged
(Review 1 of #4598 at 1ab81b29: compare with develop's own `_pulls` and `_judged`, not with a reduced rule). The
generated comparison (`test_pull_of_branch_table.py`) asks it and the rule of this branch the same questions."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection

BRANCH_OF = (
    "CASE type WHEN 'github.create_pull_request' THEN params->>'head'"
    " WHEN 'github.get_pull_request' THEN result->'head'->>'ref' ELSE result->>'branch' END"
)
"""The branch a row names with its pull request (`pull_of_branch`): the head of a creation, of a read, of a merge
preparation - the expression of the indexes `operation_pull_branch` (runner migration
`20261230062000_operation_pull_branch`) and `operation_pull_named` (`20261230131500_operation_pull_seen`)."""
_NAMING = ("github.create_pull_request", "github.get_pull_request", "github.merge_base")
NUMBER_OF = "CASE type WHEN 'github.create_pull_request' THEN result->>'number' ELSE params->>'number' END"
"""The number a row of `_NAMING` names: the expression of the index `operation_pull_named` (runner migration
`20261230131500_operation_pull_seen`)."""
_NAMED = (
    "FROM runner.operation WHERE state = 'succeeded'"
    " AND type IN ('github.create_pull_request', 'github.get_pull_request', 'github.merge_base')"
    " AND jsonb_typeof(CASE type WHEN 'github.create_pull_request' THEN result->'number' ELSE params->'number' END)"
    f" = 'number' AND lower(params->>'repo') = lower(%(repo)s) AND ({BRANCH_OF}) = %(branch)s"
)
_NEXT_NUMBER = f"SELECT ({NUMBER_OF}) {_NAMED} AND ({NUMBER_OF}) > numbers.number ORDER BY ({NUMBER_OF}) LIMIT 1"
_CANDIDATES = (
    f"WITH RECURSIVE numbers(number) AS ((SELECT ({NUMBER_OF}) {_NAMED} ORDER BY ({NUMBER_OF}) LIMIT 1)"
    f" UNION ALL SELECT ({_NEXT_NUMBER}) FROM numbers WHERE numbers.number IS NOT NULL)"
    " SELECT number FROM numbers WHERE number IS NOT NULL AND ({scope})"
)
"""The numbers of the pull requests rows of the scope name with the branch, by the index `operation_pull_named`: one
step of the index for each number the branch names and one for each test of the scope, however many rows name it
(Review 2 of #4461). The test of the scope is a subquery of one row, which the planner never turns into a join that
reads every row of the branch."""
_IN_SCOPE = (
    f"(SELECT 1 {_NAMED} AND ({NUMBER_OF}) = numbers.number AND task_id {{test}} %(task)s::uuid LIMIT 1) IS NOT NULL"
)
_OWN_SCOPE = _IN_SCOPE.format(test="=")
_OTHER_SCOPE = f"{_IN_SCOPE.format(test='<')} OR {_IN_SCOPE.format(test='>')}"
_SEEN_TYPES = ("github.update_issue", "github.get_pull_request", "github.get_issue", "github.merge_base")
_SEEN_BRANCH = (
    "COALESCE(CASE type WHEN 'github.get_pull_request' THEN result->'head'->>'ref'"
    " WHEN 'github.merge_base' THEN result->>'branch' END, '')"
)
_SEEN_STATE = (
    "COALESCE(CASE type WHEN 'github.update_issue' THEN params->>'state'"
    " WHEN 'github.get_pull_request' THEN result->>'state'"
    " WHEN 'github.get_issue' THEN CASE WHEN result->>'pull_request' = 'true' THEN result->>'state' END END, '')"
)
_SEEN_HEAD = (
    "COALESCE(CASE WHEN type IN ('github.get_pull_request', 'github.merge_base') THEN result->>'head_repo_id' END, '')"
)
_SEEN = (
    "FROM runner.operation WHERE state = 'succeeded'"
    " AND type IN ('github.update_issue', 'github.get_pull_request', 'github.get_issue', 'github.merge_base')"
    " AND jsonb_typeof(params->'number') = 'number' AND lower(params->>'repo') = lower(%(repo)s)"
)
"""The rows that observe a pull request of a number (`github.update_issue`, `github.get_pull_request`,
`github.get_issue`, `github.merge_base`), by the index `operation_pull_seen`: repository, number, then the class of a
row - type, branch, state, ID of the head's repository ('' for none) and task -, then its time."""
_SEEN_COLUMNS = (
    "type, task_id::text, created_at, params->>'number', NULLIF(" + _SEEN_BRANCH + ", ''),"
    " CASE WHEN type = 'github.merge_base' THEN 'open' ELSE NULLIF(" + _SEEN_STATE + ", '') END,"
    " NULLIF(" + _SEEN_HEAD + ", ''), NULL::text, NULL::text, false, NULL::text, NULL::timestamptz, id::text"
)
_CLASS = f"type, {_SEEN_BRANCH}, {_SEEN_STATE}, {_SEEN_HEAD}, task_id"
ENOUGH = 32
"""Rows of `_SEEN` read of one number at most as they are; a number with more is read as its classes
(`_CLASSES`, `_PICKED`), which keep every row the rule decides by (`_reduced`)."""
_CLASSES = (
    "WITH RECURSIVE classes(number, type, branch, state, head, task) AS ("
    " SELECT lowest.* FROM unnest(%(numbers)s::text[]) AS asked(number) CROSS JOIN LATERAL"
    f" (SELECT params->>'number', {_CLASS} {_SEEN} AND params->>'number' = asked.number ORDER BY {_CLASS} LIMIT 1)"
    " lowest UNION ALL SELECT step.number, step.type, step.branch, step.state, step.head, step.task"
    " FROM classes CROSS JOIN LATERAL"
    f" (SELECT params->>'number', {_CLASS} {_SEEN} AND params->>'number' = classes.number AND ({_CLASS})"
    " > (classes.type, classes.branch, classes.state, classes.head, classes.task) ORDER BY "
    f"{_CLASS} LIMIT 1) step(number, type, branch, state, head, task))"
    " SELECT number, type, branch, state, head, task::text FROM classes"
)
"""The classes of the rows of `_SEEN` of each number: one step of the index `operation_pull_seen` each."""
_PICK = (
    f"SELECT {_SEEN_COLUMNS} {_SEEN} AND params->>'number' = asked.number AND type = asked.type"
    f" AND {_SEEN_BRANCH} = asked.branch AND {_SEEN_STATE} = asked.state AND {_SEEN_HEAD} = asked.head"
    " AND task_id = asked.task AND created_at BETWEEN asked.low AND asked.high ORDER BY created_at {way} LIMIT 1"
)
_PICKED = (
    "SELECT picked.* FROM unnest(%(numbers)s::text[], %(types)s::text[], %(branches)s::text[], %(states)s::text[],"
    " %(heads)s::text[], %(tasks)s::uuid[], %(lows)s::timestamptz[], %(highs)s::timestamptz[])"
    " AS asked(number, type, branch, state, head, task, low, high) CROSS JOIN LATERAL"
    f" (({_PICK.format(way='ASC')}) UNION ALL ({_PICK.format(way='DESC')})) picked"
)
"""The first and the last row of each class in each stretch of time asked: two steps of the index each."""
_KNOWN = (
    "SELECT o.type, o.task_id::text, o.created_at, o.result->>'number', o.params->>'head', NULL,"
    " o.result->>'head_repo_id', o.result->>'id', lower(COALESCE(o.result->>'fork', o.params->>'repo')),"
    " o.result->>'existing' = 'true', p.outcome, p.outcome_at, o.id::text"
    " FROM runner.operation o LEFT JOIN runner.pr_outcome p ON p.operation_id = o.id"
    " AND p.outcome IN ('merged', 'closed')"
    " WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded'"
    " AND lower(o.params->>'repo') = lower(%(repo)s) AND o.result->>'number' = ANY(%(numbers)s)"
    " AND jsonb_typeof(o.result->'number') = 'number'"
    " UNION ALL SELECT seen.* FROM unnest(%(numbers)s::text[]) AS asked(number) CROSS JOIN LATERAL"
    f" (SELECT {_SEEN_COLUMNS} {_SEEN} AND params->>'number' = asked.number LIMIT %(enough)s) seen"
)
"""The rows of this device that name one of the candidate numbers, of any task: its creations (with the outcome
`merged` or `closed` of `runner.pr_outcome`, by the index `operation_pull_created`) and, up to one more than `ENOUGH`
of each number, the closings and reopenings it made (`github.update_issue`), its reads (`github.get_pull_request`,
`github.get_issue` of a pull request) and merge preparations (`_SEEN`) - one statement for every candidate."""


@dataclass(frozen=True, slots=True)
class _Known:
    """A row of `_KNOWN`: what one operation tells of a candidate pull request."""

    kind: str
    task_id: str
    at: datetime
    number: str
    branch: str | None
    state: str | None
    head_id: str | None
    pull_id: str | None
    name: str | None
    existing: bool
    outcome: str | None
    outcome_at: datetime | None
    id: str


def _facts(row: _Known) -> tuple[str | None, str | None, str | None]:
    """What a row names that never changes for one pull request: GitHub's ID of the pull request (`result.id` of a
    creation), its head branch (without the owner of a fork's `<owner>:<branch>`) and the ID of its head's
    repository."""
    pull_id = row.pull_id if row.kind == "github.create_pull_request" else None
    branch = None if row.branch is None or row.kind not in _NAMING else row.branch.split(":", 1)[-1]
    return pull_id, branch, row.head_id


_NOTHING = (None, None, None)


_Span = tuple[datetime, bool, datetime, list[_Known] | None]
"""A pull request of one number (`_spans`): when it began, whether a creation opened it then, its last proof, and its
rows (None where its facts contradict each other)."""


def _spans(rows: list[_Known]) -> tuple[list[_Span], list[_Known]]:
    """The pull requests of the rows of one number by their facts, in the order they began, and the rows `_pulls`
    places by time (`_joined`): the parts between the creations that did not find their pull request open, each split
    by its facts."""
    opening = [row for row in rows if row.kind == "github.create_pull_request" and not row.existing]
    parts: dict[int, list[_Known]] = {}
    for row in rows:
        parts.setdefault(sum(1 for made in opening if made.at <= row.at), []).append(row)
    spans: list[_Span] = []
    bare: list[_Known] = []
    for part in parts.values():
        joined, loose = _joined(part)
        bare += loose
        for members, sound in joined:
            proving = [row for row in members if _facts(row) != _NOTHING] or members
            begun = min(row.at for row in proving)
            opened = any(row.at == begun and row in opening for row in proving)
            spans.append((begun, opened, max(row.at for row in proving), members if sound else None))
    spans.sort(key=lambda span: span[0])
    return spans, bare


def _moments(rows: list[_Known]) -> list[datetime]:
    """The moments `_pulls` compares the time of a row placed by time with: when each pull request of the rows began
    (which is also when the one before it ended) and its last proof (`_spans`)."""
    spans, _bare = _spans(rows)
    return [moment for begun, _opened, last, _rows in spans for moment in (begun, last)]


def _pulls(rows: list[_Known]) -> list[tuple[list[_Known], datetime | None, datetime | None]]:
    """The rows of one number, split by pull request, each with the moment it was over (None: not known over) and,
    for a newer one not known opened, the last proof of the one before it, after which it began (else None). A
    repository made anew numbers its pull requests from 1 again, so the pull requests of one number follow each other in
    time. A creation that did not find its pull request open opened a new one then: rows before it and rows from it on
    are never one pull request. Within that, rows that name two IDs of a pull request, two head branches or two IDs of
    the head's repository (`_facts`) are of two pull requests, joined only by these facts (`_joined`). From the first
    row that proves the newer one, the older one is over, where no row proves the older one after it (else they do not
    follow each other and neither ends the other); a row that names no ID and no branch, or a branch both name, belongs
    to the one whose time it lies in (if that one names its branch). A row of that kind that states a state - a closing,
    a reopening, a read - counts for every one that may be open then: each begun by then that no newer one ended before
    it (rows that interleave tell no order, Review 2 of #4461), and a newer one not known opened after the older one's
    last proof; a reopening thus reaches exactly the pull requests a closing then would (Review 1 of #4532)."""
    spans, bare = _spans(rows)
    follows = [place > 0 and spans[place - 1][2] < spans[place][0] for place in range(len(spans))]
    ends = [
        spans[place + 1][0] if place + 1 < len(spans) and follows[place + 1] else None for place in range(len(spans))
    ]
    for row in bare:
        index = max((place for place, span in enumerate(spans) if span[0] <= row.at), default=0)
        holders = [index]
        if row.state in ("open", "closed"):
            # every one that may be open then: begun by then and not ended by a newer one before it; rows that
            # interleave tell no order, and no link is better than a wrong one (Review 2 of #4461); a reopening or a
            # read that says open reaches the same ones as a closing then (Review 1 of #4532)
            holders = [
                place for place, span in enumerate(spans) if span[0] <= row.at < (ends[place] or _LATEST)
            ] or holders
            if index + 1 < len(spans) and not spans[index + 1][1] and row.at > spans[index][2]:
                holders.append(index + 1)  # the newer one may have begun before it
        branch = _facts(row)[1]
        for held in holders:
            pull = spans[held][3]
            if pull is not None and (branch is None or any(_facts(other)[1] == branch for other in pull)):
                pull.append(row)
    return [
        (kept, ends[place], spans[place - 1][2] if follows[place] and not opened else None)
        for place, (_begun, opened, _last, kept) in enumerate(spans)
        if kept
    ]


def _joined(rows: list[_Known]) -> tuple[list[tuple[list[_Known], bool]], list[_Known]]:
    """The rows between two openings (`_pulls`), split by their facts: rows of an equal pull request ID or an equal
    branch and head ID are one pull request, a row that names only the branch joins the one of that branch (with none
    it is one of its own). Each with whether its facts agree (False: they contradict each other, left out), and the rows
    that name no branch, or one that two of them name, which `_pulls` places by time."""
    facts = [_facts(row) for row in rows]
    if all(len({fact[place] for fact in facts} - {None}) < 2 for place in range(3)):
        return [(rows, True)], []
    groups: list[tuple[set[tuple[str, ...]], list[_Known]]] = []
    loose: list[tuple[_Known, str | None]] = []
    for row, (pull_id, branch, head_id) in zip(rows, facts, strict=True):
        keys: set[tuple[str, ...]] = {("pull", pull_id)} if pull_id is not None else set()
        if branch is not None and head_id is not None:
            keys.add(("head", branch, head_id))
        if not keys:
            loose.append((row, branch))
            continue
        joined = [group for group in groups if group[0] & keys]
        groups = [group for group in groups if not group[0] & keys]
        members = [row, *(other for group in joined for other in group[1])]
        groups.append((keys.union(*(group[0] for group in joined)), members))
    pulls: list[tuple[list[_Known], bool]] = []
    branches: list[set[str]] = []
    for _keys, members in groups:
        named = [_facts(row) for row in members]
        pulls.append((members, all(len({fact[place] for fact in named} - {None}) < 2 for place in range(3))))
        branches.append({fact[1] for fact in named if fact[1] is not None})
    for row, branch in loose:
        if branch is None:
            continue
        holders = [index for index, names in enumerate(branches) if branch in names]
        if not holders:
            pulls.append(([], True))
            branches.append({branch})
            holders = [len(pulls) - 1]
        if len(holders) == 1:
            pulls[holders[0]][0].append(row)
    shared = [row for row, branch in loose if branch is None or sum(branch in names for names in branches) > 1]
    return [pull for pull in pulls if pull[0]], shared


def _observed(rows: list[_Known]) -> list[tuple[datetime, bool, bool]]:
    """`(time, open, own)` of every state the rows observed: a creation opened it or found it open, a merge preparation
    found it open (`github.merge_base` refuses a closed one), a read or a closing or reopening states it, the outcome
    `merged` or `closed` of a creation shut it at its time. `own`: the device itself opened it again then
    (`github.update_issue` with `open`); a creation that found it open, a merge preparation or a read proves it open,
    never since when."""
    seen: list[tuple[datetime, bool, bool]] = []
    for row in rows:
        if row.kind == "github.create_pull_request":
            seen.append((row.at, True, False))
            if row.outcome_at is not None:
                seen.append((row.outcome_at, False, False))
        elif row.kind == "github.merge_base":
            seen.append((row.at, True, False))
        elif row.state in ("open", "closed"):
            seen.append((row.at, row.state == "open", row.kind == "github.update_issue" and row.state == "open"))
    return seen


def _fits(rows: list[_Known], head: str | None, head_id: str | None, kept: bool, own: bool) -> bool | None:
    """Whether the head of the pull request may lie in the repository the write moved, by everything the rows name of
    it (`pull_of_branch`, its table): True where an ID or a name of it is the moved one's, False where one excludes it,
    None where nothing is known of it."""
    if head is None:
        return True
    ids = {row.head_id for row in rows if row.head_id is not None}
    names = {row.name for row in rows if row.kind == "github.create_pull_request" and row.name is not None}
    if head_id is not None and head_id in ids:
        return True
    if head_id is not None and ids and not kept:
        return False
    if names:
        return head.lower() in names
    if head_id is not None and ids:
        return False
    return None if own else False


def _judged(
    rows: list[_Known],
    span: tuple[datetime | None, datetime | None],
    branch: str,
    at: datetime,
    scope: Callable[[str], bool],
) -> tuple[bool, bool, float, float] | None:
    """The place of one pull request among the candidates (`pull_of_branch`, its table), None where it is none: never
    a pull request no row of the scope names with the branch, over at or before the write (a newer one of its number
    began, `_pulls`), a newer one not known opened whose older one was still proven at or after the write (it did not
    exist then, and when it was opened is not known), merged then, or known closed then and not opened again by the
    device itself after it. One opened (or opened again) after the write is placed by that moment alone, after every
    one that could be open at the write."""
    over, begun_after = span
    named = [row for row in rows if row.kind in _NAMING and row.branch == branch]
    mine = [row for row in named if scope(row.task_id)]
    if not mine or (over is not None and over <= at) or (begun_after is not None and begun_after >= at):
        return None
    if any(row.outcome == "merged" and row.outcome_at is not None and row.outcome_at <= at for row in rows):
        return None  # a merged pull request never opens again, whatever a later read from the cache says
    seen = _observed(rows)
    before = [item for item in seen if item[0] <= at]
    newest = max(before) if before else None  # the newest; at the same moment open over closed
    if newest is not None and not newest[1]:
        reopened = [moment for moment, is_open, made in seen if moment > at and is_open and made]
        if not reopened:
            return None
        return True, False, 0.0, min(reopened).timestamp()  # opened again after the write: by that time alone
    opened = [row.at for row in rows if row.kind == "github.create_pull_request" and not row.existing]
    if opened and min(opened) > at:
        return True, False, 0.0, min(opened).timestamp()  # opened after the write: by its opening alone
    after = [row.at for row in named if row.at > at]
    last = max((row.at for row in mine if row.at <= at), default=None)
    return (
        False,
        last is None,
        0.0 if last is None else -last.timestamp(),
        min(after).timestamp() if after else float("inf"),
    )


_EARLIEST = datetime(1, 1, 2, tzinfo=UTC)
_LATEST = datetime(9999, 12, 30, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)


def _stretches(cuts: list[datetime]) -> list[tuple[datetime, datetime]]:
    """The stretches of time between the moments `cuts`, each moment a stretch of its own (times are kept to the
    microsecond): within one, every row compares alike with every moment (`_reduced`)."""
    bounds: list[tuple[datetime, datetime]] = []
    low = _EARLIEST
    for moment in sorted(set(cuts)):
        if low <= moment - _MICROSECOND:
            bounds.append((low, moment - _MICROSECOND))
        bounds.append((moment, moment))
        low = moment + _MICROSECOND
    bounds.append((low, _LATEST))
    return bounds


async def _picked(
    conn: AsyncConnection[Any],
    values: dict[str, Any],
    asked: list[tuple[tuple[str, ...], tuple[datetime, datetime]]],
) -> list[_Known]:
    """The first and the last row of each class in each of its stretches (`_PICKED`)."""
    if not asked:
        return []
    columns = list(zip(*(found + stretch for found, stretch in asked), strict=True))
    names = ("numbers", "types", "branches", "states", "heads", "tasks", "lows", "highs")
    params = {**values, **{name: list(column) for name, column in zip(names, columns, strict=True)}}
    cur = await conn.execute(_PICKED, params)
    return [_Known(*row) for row in await cur.fetchall()]


async def _reduced(
    conn: AsyncConnection[Any], values: dict[str, Any], heavy: list[str], rows: list[_Known], at: datetime
) -> list[_Known]:
    """The rows of `_SEEN` of the numbers `heavy` (more than `ENOUGH` each) the rule decides by, however many there are
    (Review 2 of #4461). Of each class (type, branch, state, ID of the head's repository, task, `_CLASSES`) the first
    and the last row in each stretch between the openings of its number (creations that did not find it open) and
    `at`: its first and last of each part of `_pulls`, its newest at or before `at` and its first after it. These tell
    every pull request of the number, when it began and its last proof (`_spans`: by the first and the last row of each
    class in each part), so `_moments` of them are those of all rows. Then, of each class that names no branch or no ID
    of the head's repository (the rows `_pulls` may place by time), the first and the last in each stretch between the
    openings, `at` and these moments (Review 1 of #4532: not the time of every row found, whose count grows with the
    classes, so the steps grew with their square). An adoption (a creation that found it open) is no cut: no row is
    compared with its time alone, only through the first and the last proof of its pull request and the newest state at
    `at`, which these rows keep (Review 1 of #4532 at `ee9eb262`: the steps grew with classes times creations). A row
    in the middle of a stretch is placed like the first and the last of its class there and tells nothing they do
    not."""
    cur = await conn.execute(_CLASSES, {**values, "numbers": heavy})
    classes = [tuple(str(part) for part in row) for row in await cur.fetchall()]
    opening = [row for row in rows if row.kind == "github.create_pull_request" and not row.existing]
    cuts = {number: [at, *(row.at for row in opening if row.number == number)] for number in heavy}
    found = await _picked(conn, values, [(one, stretch) for one in classes for stretch in _stretches(cuts[one[0]])])
    loose = [one for one in classes if one[2] == "" or one[4] == ""]
    if loose:
        for number in heavy:
            cuts[number] += _moments([row for row in (*rows, *found) if row.number == number])
    placed = await _picked(conn, values, [(one, stretch) for one in loose for stretch in _stretches(cuts[one[0]])])
    kept = {row.id: row for row in found if row.branch is not None and row.head_id is not None}
    return list((kept | {row.id: row for row in placed}).values())


async def develop_proof(
    conn: AsyncConnection[Any],
    task_id: str,
    repo: str,
    branch: str,
    *,
    at: datetime,
    others: bool,
    head_repo: str | None = None,
    head_repo_id: int | None = None,
    head_repo_kept: bool = False,
) -> tuple[int, tuple[str, ...]] | None:
    """`pull_of_branch` with its proof: the number and the operations whose rows judged the pull request it names, so a
    test tells which pull request of a number used twice the rule meant."""
    values: dict[str, Any] = {"branch": branch, "repo": repo, "task": task_id}
    cur = await conn.execute(_CANDIDATES.format(scope=_OTHER_SCOPE if others else _OWN_SCOPE), values)
    numbers = sorted({str(row[0]) for row in await cur.fetchall() if row[0] is not None})
    if not numbers:
        return None
    cur = await conn.execute(_KNOWN, {**values, "numbers": numbers, "enough": ENOUGH + 1})
    rows = [_Known(*row) for row in await cur.fetchall()]
    counted = Counter(row.number for row in rows if row.kind in _SEEN_TYPES)
    heavy = [number for number in numbers if counted[number] > ENOUGH]
    if heavy:
        rows = [row for row in rows if row.kind not in _SEEN_TYPES or row.number not in heavy]
        rows += await _reduced(conn, values, heavy, rows, at)
    by_number: dict[str, list[_Known]] = {}
    for known in rows:
        by_number.setdefault(known.number, []).append(known)
    task = str(task_id)

    def in_scope(row_task: str) -> bool:
        return (row_task != task) if others else (row_task == task)

    head_id = None if head_repo_id is None else str(head_repo_id)
    own = head_repo is not None and head_repo.lower() == repo.lower()
    fitting: list[tuple[tuple[bool, bool, float, float], int, tuple[str, ...]]] = []
    unknown: list[tuple[tuple[bool, bool, float, float], int, tuple[str, ...]]] = []
    for number, rows in by_number.items():
        try:
            value = int(number)
        except ValueError:
            continue
        if value < 1:
            continue
        for pull, over, after in _pulls(rows):
            place = _judged(pull, (over, after), branch, at, in_scope)
            if place is None:
                continue
            fits = _fits(pull, head_repo, head_id, head_repo_kept, own)
            proof = tuple(sorted(row.id for row in pull))
            if fits is True:
                fitting.append((place, value, proof))
            elif fits is None:
                unknown.append((place, value, proof))
    chosen = fitting or unknown
    if not chosen:
        return None
    _place, value, proof = min(chosen)
    return value, proof
