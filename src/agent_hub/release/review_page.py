"""The two review buttons of a release pull request `staging` -> `main` (docs/platform/pull-request-records.md, "How a
release is recorded"): `view` answers `GET /v1/orgs/{org}/release-reviews`, `start` makes the new task of a
`POST /v1/tasks` with `release_review` one review, in the task's transaction.

**The state of a review** is the one of exactly the pull request's present head. The newest review of the type at that
head decides. Without one, the newest finished review of an older head is `outdated`, and without that it is
`not_started`. Only a release record makes a review `passed` or `failed`.

**Unfinished** is read, never stored (`_why`): a running review whose task is closed, whose newest main session failed
or was stopped, or which rests - the main session is idle, no subagent works, no operation is open and nothing happened
for `IDLE`. A question to a person holds nothing open, because nobody can answer it (`review_runs`). A review a person
replaced (`ended`) is unfinished as well. A session that goes on by itself is `running` again until it is replaced.

**The range.** A release review reads from the tip of `main`; a security review reads from the head of the newest
finished security review of this pull request at another head (`builds_on`), else from the tip of `main`. That tip is
what the hub keeps of the branch, else the base GitHub's current merge answer was computed for. Nothing asks GitHub
(rule E-93).

**No fork.** `hub.core_pull.release` says only that the head branch is named like one of the release branches. A pull
request whose kept facts of any head call it a fork's is no release: GitHub fixes the head repository when a pull
request is opened. The hub builds these facts only once a task, a merge request or a review record names the pull
request, so a new release has none; until then a review starts only while the head is the kept tip of the repository's
own `staging` (`_Pull.own`).

**The start** (`start`): the person has a live grant to merge the repository into `main` in the task's workgroup (`403
forbidden`, `no_grant`), the pull request is open and known to be the repository's own (`409 conflict`, `not_open`), the
request names the present head (`stale_head`) and the base, the range and the earlier review `view` answers now
(`stale_base`), no review of the type runs or passed at the head (`exists`), and the hub takes release records
(`records_off`: without them the session could only post its text). An unfinished review is ended and its task closed.
Who may ask at all - a person, never an agent - is the caller's check (`agent_hub.tasks.service`).

**Lock order** as everywhere: the global audit lock, the replaced review's task, the pull request's row, the reviews.
All starts hold the audit lock, so of two at once the second finds the first; the index `release_review_running` says
the same.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.merging import grants
from agent_hub.orgs import rights
from agent_hub.pulls import frames
from agent_hub.records import kinds
from agent_hub.release import review_runs
from agent_hub.release.review_runs import ENDED, FAILED, PASSED, RUNNING, Run
from agent_hub.sessions.derive import CLOSED, SUSPENDED
from agent_hub.sessions.derive import FAILED as SESSION_FAILED
from agent_hub.sessions.derive import IDLE as SESSION_IDLE
from agent_hub.sessions.derive import STOPPED as SESSION_STOPPED
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, audit, close_task, lock_task

Connection = psycopg.Connection[Any]
BASE = "main"
RELEASE_REVIEW, SECURITY_REVIEW = "release_review", "security_review"
TYPES = (RELEASE_REVIEW, SECURITY_REVIEW)
"""The reviews of a release, in the order of the answer."""
NOT_STARTED, UNFINISHED, OUTDATED = "not_started", "unfinished", "outdated"
STARTABLE = frozenset({NOT_STARTED, FAILED, UNFINISHED, OUTDATED})
IDLE = timedelta(minutes=15)
"""How long nothing happens in a resting review before it counts as unfinished."""
START_IN_MAX = 10
"""The most workgroups the answer names where the person may start one."""

_PULL = (
    "SELECT p.repo_id, r.full_name, p.number, p.state = 'open', p.head_sha,"
    " coalesce(b.head_sha, CASE WHEN p.mergeable_current THEN p.mergeable_base_sha END),"
    " coalesce(f.facts ->> 'fork' = 'false', false) OR coalesce(o.head_sha = p.head_sha, false)"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s AND p.org_id = r.org_id"
    " LEFT JOIN hub.core_branch b ON b.repo_id = r.id AND b.name = p.base AND b.unlisted_at IS NULL"
    " LEFT JOIN hub.core_branch o ON o.repo_id = r.id AND o.name = p.head AND o.unlisted_at IS NULL"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE r.org_id = %(org)s AND r.full_name = lower(%(repo)s) AND r.unlisted_at IS NULL AND r.coordinated"
    " AND p.release AND p.head = 'staging' AND p.base = 'main' AND f.facts ->> 'fork' IS DISTINCT FROM 'true'"
)
"""The release pull request by the repository's name and its number (`core_repo_listed_name`,
`core_pull_repo_id_number_key`) with the tip of its base and whether its head is known to be the repository's own; none
for a fork's (module docstring)."""
_PULL_HELD = _PULL + " FOR NO KEY UPDATE OF p"
_COLUMNS = "v.task_id, v.wg_id, v.state, v.findings, v.record_id, v.head_sha, v.created_at, v.updated_at"
_NEWEST = (
    f"SELECT {_COLUMNS} FROM hub.release_review_run v WHERE v.repo_id = %(repo)s AND v.number = %(number)s"
    " AND v.type = k.type AND {which} ORDER BY v.created_at DESC, v.task_id DESC LIMIT 1"
)
_RUNS = (
    "SELECT h.*, e.* FROM unnest(%(types)s::text[]) WITH ORDINALITY AS k(type, place)"
    f" LEFT JOIN LATERAL ({_NEWEST.format(which='v.head_sha = %(head)s')}) h ON true"
    " LEFT JOIN LATERAL ("
    + _NEWEST.format(which="v.head_sha <> %(head)s AND v.state IN ('passed', 'failed')")
    + ") e ON true ORDER BY k.place"
)
"""Per type the newest review at the head and the newest finished one of another head (`release_review_run_newest`)."""
_ALIVE = (
    "SELECT t.state, m.state,"
    " EXISTS (SELECT 1 FROM hub.session c WHERE c.task_id = t.id AND c.state NOT IN ('stopped', 'failed')"
    " AND c.depth > 0 AND c.state NOT IN ('idle', 'suspended')),"
    " EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = t.id AND o.state IN ('accepted', 'executing')"
    " AND o.type NOT IN ('human.question', 'human.approval', 'person.request')),"
    " (SELECT max(x.received_at) FROM hub.session s CROSS JOIN LATERAL (SELECT n.received_at"
    " FROM hub.session_transition n WHERE n.session_id = s.id ORDER BY n.seq DESC LIMIT 1) x WHERE s.task_id = t.id),"
    " (SELECT max(o.finished_at) FROM hub.operation o WHERE o.task_id = t.id)"
    " FROM hub.task t LEFT JOIN LATERAL (SELECT s.state FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1) m ON true WHERE t.id = %s"
)
"""What a review's task does now: its state, its newest main session's, whether a subagent works, whether an operation
is open, and when a session changed and an operation finished last."""
_START_IN = (
    "SELECT w.id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id AND w.org_id = %(org)s"
    " WHERE a.user_id = %(person)s AND a.access = 'write' AND a.revoked_seq IS NULL AND w.archived_seq IS NULL"
    " AND EXISTS (SELECT 1 FROM hub.merge_grant g WHERE g.wg_id = w.id AND g.person_id = %(person)s"
    " AND g.repo = %(repo)s AND g.base = 'main' AND g.revoked_at IS NULL AND (g.until IS NULL OR g.until > %(now)s))"
    " ORDER BY w.id LIMIT %(limit)s"
)
"""The first workgroups the person may write and has a live grant in (`wg_access_user`, `merge_grant_open`): the write
access before the limit, so a grant in a workgroup the person only reads takes no place. `rights.can` stays the rule
of who writes (`_start_in`)."""
_ASKED = (
    "SELECT r.full_name, v.number, v.type, v.head_sha, v.base_sha, v.from_sha, v.builds_on"
    " FROM hub.release_review_run v JOIN hub.core_repo r ON r.id = v.repo_id WHERE v.task_id = %s"
)
_INSERT = (
    "INSERT INTO hub.release_review_run (task_id, org_id, wg_id, repo_id, number, type, base, base_sha, head_sha,"
    " from_sha, builds_on, person_id, state, created_at, updated_at) VALUES (%(task)s, %(org)s, %(wg)s, %(repo)s,"
    " %(number)s, %(type)s, %(base)s, %(base_sha)s, %(head_sha)s, %(from_sha)s, %(builds_on)s, %(person)s, 'running',"
    " %(now)s, %(now)s) ON CONFLICT (repo_id, number, head_sha, type) WHERE state = 'running' DO NOTHING"
    " RETURNING task_id"
)
_END = (
    "UPDATE hub.release_review_run SET state = 'ended', reason = %s, updated_at = %s"
    " WHERE task_id = %s AND state = 'running'"
)


@dataclass(frozen=True)
class Asked:
    """`release_review` of `POST /v1/tasks`: the review a person starts, as the page showed it."""

    repo: str
    """The repository's name in lower case."""
    number: int
    type: str
    head_sha: str
    base_sha: str
    from_sha: str
    builds_on: UUID | None


@dataclass(frozen=True)
class _Pull:
    repo: UUID
    full_name: str
    number: int
    open: bool
    head: str
    base_sha: str | None
    own: bool
    """The head is known to be the repository's own, no fork's (module docstring)."""


@dataclass(frozen=True)
class _Row:
    """One review (`_COLUMNS`)."""

    task: UUID
    wg: UUID
    state: str
    findings: int | None
    record: UUID | None
    head: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class _Review:
    """What the page shows of one type (module docstring)."""

    type: str
    state: str
    shown: _Row | None
    from_sha: str | None
    builds_on: _Row | None
    why: str | None
    """Why a running review at the head is unfinished; None for every other."""


def _pull(connection: Connection, org: UUID, repo: str, number: int, *, held: bool = False) -> _Pull | None:
    params = {"org": org, "repo": repo, "number": number}
    row = connection.execute(_PULL_HELD if held else _PULL, params).fetchone()
    return None if row is None else _Pull(*row)


def _why(connection: Connection, task: UUID, now: datetime) -> str | None:
    """Why the running review of `task` is unfinished (module docstring); None while it is at work."""
    row = connection.execute(_ALIVE, (task,)).fetchone()
    if row is None or row[0] == CLOSED:
        return "task_closed"
    main, working, open_operation = row[1:4]
    if main in (SESSION_FAILED, SESSION_STOPPED):
        return f"session_{main}"
    last = max((at for at in row[4:] if at is not None), default=None)
    rests = main in (SESSION_IDLE, SUSPENDED) and not working and not open_operation
    return "session_idle" if rests and last is not None and last <= now - IDLE else None


def _reviews(connection: Connection, pull: _Pull, now: datetime) -> list[_Review]:
    """The two reviews of the pull request at its present head, in the order of `TYPES`."""
    params = {"types": list(TYPES), "repo": pull.repo, "number": pull.number, "head": pull.head}
    found = []
    width = len(_COLUMNS.split(", "))
    for kind, row in zip(TYPES, connection.execute(_RUNS, params).fetchall(), strict=True):
        present = None if row[0] is None else _Row(*row[:width])
        earlier = None if row[width] is None else _Row(*row[width:])
        why = _why(connection, present.task, now) if present is not None and present.state == RUNNING else None
        if present is None:
            state = NOT_STARTED if earlier is None else OUTDATED
        else:
            state = UNFINISHED if why is not None or present.state == ENDED else present.state
        built = earlier if kind == SECURITY_REVIEW else None
        start = pull.base_sha if built is None else built.head
        found.append(_Review(kind, state, earlier if present is None else present, start, built, why))
    return found


def view(
    connection: Connection, org: UUID, user: UUID, *, repo: str, number: int, now: datetime, switches: Switches
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/release-reviews` (module docstring); `404 not_found` when the hub keeps no such
    release pull request `staging` -> `main` of a listed, coordinated core repository. Every member reads the states;
    the task and the record of a review only who may read its workgroup. The task of the review the next one builds on
    also who may start one, because the start names it."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    pull = _pull(connection, org, repo, number)
    if pull is None:
        raise HubError("not_found")
    found = _reviews(connection, pull, now)
    named = list({row.wg for item in found for row in (item.shown, item.builds_on) if row is not None})
    readable = rights.readable_wgs(connection, user, named) if named else {}
    start_in = _start_in(connection, org, user, pull.full_name, now)
    startable = pull.open and pull.own and pull.base_sha is not None and kinds.stored(switches, "release")
    return {
        "repo": pull.full_name,
        "number": pull.number,
        "open": pull.open,
        "head_sha": pull.head,
        "base_sha": pull.base_sha,
        "start_in": start_in,
        "reviews": [_json(item, readable=readable, startable=startable, starts=bool(start_in)) for item in found],
    }


def _start_in(connection: Connection, org: UUID, user: UUID, repo: str, now: datetime) -> list[str]:
    params = {"org": org, "person": user, "repo": repo, "now": now, "limit": START_IN_MAX}
    rows = connection.execute(_START_IN, params).fetchall()
    return [str(wg) for (wg,) in rows if rights.can(connection, user, rights.WG_WRITE, wg_id=wg)]


def _json(review: _Review, *, readable: dict[UUID, UUID], startable: bool, starts: bool) -> dict[str, Any]:
    """One review of the answer; `at` is when a finished review got its result, else when it was started. `starts`: the
    caller may start one somewhere."""
    row, built = review.shown, review.builds_on
    earlier = None if built is None or not (starts or built.wg in readable) else str(built.task)
    found: dict[str, Any] = {
        "type": review.type,
        "state": review.state,
        "can_start": startable and review.state in STARTABLE,
        "findings": None,
        "at": None,
        "head_sha": None,
        "task": None,
        "record_id": None,
        "from_sha": review.from_sha,
        "builds_on": None if built is None else {"task_id": earlier, "head_sha": built.head},
    }
    if row is None:
        return found
    done = row.state in (PASSED, FAILED)
    found |= {
        "findings": row.findings,
        "at": format_time(row.updated_at if done else row.created_at),
        "head_sha": row.head,
    }
    if row.wg in readable:
        found["task"] = {"id": str(row.task), "wg_id": str(row.wg)}
        found["record_id"] = None if row.record is None else str(row.record)
    return found


def asked_of(connection: Connection, task: UUID) -> Asked | None:
    """What a stored task was started to review, as its request named it; None for every other task."""
    row = connection.execute(_ASKED, (task,)).fetchone()
    return None if row is None else Asked(*row)


def _refuse(reason: str) -> HubError:
    return HubError("conflict", detail={"reason": reason})


def _of(review: _Review | None) -> _Row | None:
    """The unfinished review at the head a new one replaces; None when none runs any more."""
    return None if review is None or review.why is None else review.shown


def start(
    connection: Connection,
    asked: Asked | None,
    *,
    user: UUID,
    org: UUID,
    wg: UUID,
    task: UUID,
    now: datetime,
    switches: Switches,
    effects: Effects,
) -> None:
    """Make the new task `task` the review the person asked for (module docstring); nothing for every other task
    (None)."""
    if asked is None:
        return
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    if grants.covering(connection, wg, person=user, repo=asked.repo, base=BASE, now=now) is None:
        raise HubError("forbidden", detail={"reason": "no_grant"})
    place = TYPES.index(asked.type)
    before = _pull(connection, org, asked.repo, asked.number)
    replaced = None if before is None else _of(_reviews(connection, before, now)[place])
    if replaced is not None:
        lock_task(connection, replaced.task)  # before the pull request's row (module docstring, lock order)
    pull = _pull(connection, org, asked.repo, asked.number, held=True)
    if pull is None or not pull.open or not pull.own:
        raise _refuse("not_open")
    review = _reviews(connection, pull, now)[place]
    built = None if review.builds_on is None else review.builds_on.task
    facts = Asked(pull.full_name, pull.number, asked.type, pull.head, pull.base_sha or "", review.from_sha or "", built)
    if asked.head_sha != pull.head:
        raise _refuse("stale_head")
    if facts != asked:
        raise _refuse("stale_base")
    if review.state not in STARTABLE:
        raise _refuse("exists")
    if not kinds.stored(switches, "release"):
        raise _refuse("records_off")
    old = _of(review)
    if old is not None:
        if replaced is None or old.task != replaced.task:  # it came to rest between the two reads: the next click
            raise _refuse("exists")
        _end(connection, asked, pull, old, reason=cast(str, review.why), org=org, user=user, now=now, effects=effects)
    params = {
        "task": task,
        "org": org,
        "wg": wg,
        "repo": pull.repo,
        "number": pull.number,
        "type": asked.type,
        "base": BASE,
        "base_sha": asked.base_sha,
        "head_sha": asked.head_sha,
        "from_sha": asked.from_sha,
        "builds_on": built,
        "person": user,
        "now": now,
    }
    if connection.execute(_INSERT, params).fetchone() is None:
        raise _refuse("exists")
    run = Run(task, org, wg, pull.repo, pull.full_name, pull.number, asked.type, BASE, pull.head, RUNNING)
    review_runs.audit(connection, run, "started", now, user=user)
    effects.org_frame(org, frames.FRAME, {"org_id": str(org)})


def _end(
    connection: Connection,
    asked: Asked,
    pull: _Pull,
    old: _Row,
    *,
    reason: str,
    org: UUID,
    user: UUID,
    now: datetime,
    effects: Effects,
) -> None:
    """The person replaced the unfinished review `old`: it ends and its task closes, as `canary._end` closes one."""
    from agent_hub.sessions import rows  # noqa: PLC0415
    from agent_hub.tasks.service import stop_sessions  # noqa: PLC0415 - the service imports this module

    connection.execute(_END, (reason, now, old.task))
    run = Run(old.task, org, old.wg, pull.repo, pull.full_name, pull.number, asked.type, BASE, old.head, ENDED)
    review_runs.audit(connection, run, ENDED, now, user=user, reason=reason)
    task = lock_task(connection, old.task)
    if task is not None and task.state != CLOSED:
        closed = close_task(connection, task, now, HUB, effects)
        stop_sessions(connection, closed, now, HUB, effects)
        audit(connection, HUB, "task.close", closed, now, detail={"by": "hub"})
        effects.org_frame(closed.org_id, "task", rows.task_json(connection, closed.id) or {})
