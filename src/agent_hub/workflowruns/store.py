"""The requests to start or re-run a workflow (`agent_hub.workflowruns`; migrations
`20261226100904_workflow_run_request` and `20261228190500_workflow_run_outside`).

`create` checks a request on the hub's own facts and stores it `queued`, within the request and without GitHub:

- the user is a member of the organization (`404 not_found` otherwise), in person or through an own agent; the agent of
  a session is refused (`403 mode_needs_instruction`), as for the starts of checks and the merge requests: a
  session has its own narrower operations (ADR-1259);
- the workflow is an entry of the reviewed list for the action and the branch, and the target allows it
  (`target.check`);
- a re-run names a run the hub keeps with its branch and the repository of that branch (`run_unknown`), of the
  repository itself and never of a fork (`fork_head`), ended at its newest attempt (`run_active`), not held for an
  approval (`run_held`), with a failed job when only those run again (`nothing_failed`), and on a pull request at its
  current head (`not_the_head`); on develop, staging and main an older commit may be tested again; and with inputs the
  reviewed list permits (`inputs_unknown`): a re-run keeps its run's, so of a workflow that takes some only a run no
  dispatch made, or one the hub started, runs again;
- the slot of the branch is free (`slots.take`).

In a repository the hub does not coordinate, an admin of the organization re-runs any run instead (`outside`). Such a
request stands in a table of its own, and `REPEATED` and `ONE` read both. A key names one request over both: the lock of
`KEY_LOCK` and the triggers `workflow_run_key`, which take the same one, hold it also against the hub code before
ADR-3800, which reads one table alone.

The same user with the same `idempotency_key` and the same fields gets the first request back; with other fields it is
`409 conflict` `idempotency_mismatch`. A refusal after the rights is audited `denied` in a transaction of its own, a
stored request `requested`; the acting agent is named by the request pipeline (`agent_hub.audit.chain.ACTING_AGENT`) and
kept with the request for the rows the job writes.

The hub itself asks as well, for the cause of a red branch (`request_red`, ADR-4983): the same table, judgement and job,
without a user and so without a right to check, and only for the failed jobs of a light run at the head of develop,
staging or main, once per commit and workflow.

`view` answers a request with the run it made as the hub keeps it, never of one outside the list; `overview` the
permitted workflows of a repository and its newest kept runs. Neither writes anything.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import repo_names
from agent_hub.audit.chain import ACTING_AGENT, AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.orchestration.holder import Holder
from agent_hub.orgs import rights

from . import catalog, outside, slots, target
from .models import RunRequest

Connection = psycopg.Connection[Any]
AUDIT = "pr.workflow_run"
OPEN_FOR = timedelta(hours=1)
"""How long a request waits for the hub's writer; an older one ends `expired`, as a start of checks does."""
SHOWN = 30
"""The newest kept runs `overview` answers; `cut` says when older ones were left out."""
COLUMNS = (
    "id, org_id, repo, action, workflow, branch, number, head_sha, heavy, run_id, run_attempt, failed_only, actor_id,"
    " agent_id, idempotency_key, state, reason, created_at, claimed_at, ended_at, made_run_id, lead_agent, lead_name"
)
"""A request as every reader takes it is these columns and whether it is one outside the list (`outside.COLUMNS`)."""
KEY_LOCK = "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1260))"
_PLACES = ((f"{COLUMNS}, false", "hub.workflow_run_request"), (outside.COLUMNS, outside.TABLE))
REPEATED = " UNION ALL ".join(
    f"SELECT {columns} FROM {table} WHERE org_id = %(org)s AND actor_id = %(user)s AND idempotency_key = %(key)s"
    for columns, table in _PLACES
)
INSERT = (
    "INSERT INTO hub.workflow_run_request (id, org_id, repo, action, workflow, branch, number, head_sha, heavy, run_id,"
    " run_attempt, failed_only, actor_id, agent_id, idempotency_key, state, created_at, lead_agent, lead_name)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'queued', %s, %s, %s)"
    f" RETURNING {COLUMNS}, false"
)
INSERT_RED = (
    "INSERT INTO hub.workflow_run_request (id, org_id, repo, action, workflow, branch, head_sha, heavy, run_id,"
    " run_attempt, failed_only, red_cause_id, idempotency_key, state, created_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, false, %s, %s, true, %s, %s, 'queued', %s)"
    " ON CONFLICT (org_id, repo, head_sha, workflow) WHERE red_cause_id IS NOT NULL DO NOTHING RETURNING id"
)
"""The hub's own request (`request_red`); the unique index lets one commit and workflow have one."""
ONE = " UNION ALL ".join(
    f"SELECT {columns} FROM {table} WHERE id = %(id)s AND org_id = %(org)s" for columns, table in _PLACES
)
KEPT = (
    "SELECT w.attempt, w.workflow_file, w.head_branch, w.head_sha, w.status, w.conclusion, w.head_repository_id,"
    " w.event <> 'workflow_dispatch' OR EXISTS (SELECT 1 FROM hub.workflow_run_request r WHERE r.made_run_id = w.id"
    " AND r.repo = %s) FROM hub.gh_workflow_run w WHERE w.id = %s AND w.owner = %s AND w.repository_id = %s"
    " ORDER BY w.attempt DESC LIMIT 1"
)
"""A kept run at its newest attempt (a range of the primary key), and whether the hub knows its inputs: none, as no
dispatch made it, or the reviewed list's, as the hub started it (NULL: the mirror does not know what made it)."""
_NEWEST = (
    "SELECT w.id, w.attempt, w.workflow_file, w.head_branch, w.head_sha, w.status, w.conclusion, w.created_at,"
    " w.head_repository_id FROM hub.gh_workflow_run w WHERE w.repository_id = %(github)s AND w.owner = %(owner)s"
    "{branch} AND w.created_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM hub.gh_workflow_run n WHERE n.id = w.id"
    " AND n.owner = w.owner AND n.attempt > w.attempt) ORDER BY w.created_at DESC, w.id DESC, w.attempt DESC"
    " LIMIT %(limit)s"
)
NEWEST = _NEWEST.format(branch="")
NEWEST_OF_BRANCH = _NEWEST.format(branch=" AND w.head_repository_id = %(github)s AND w.head_branch = %(branch)s")
"""The newest kept runs of a repository, or of one branch of the repository itself, each at its newest attempt."""
PASSED = frozenset({"success", "skipped", "neutral"})
"""The conclusions of a run without a failed job."""


class Refused(HubError):
    """A refusal after the rights (`409 conflict` with its reason), with what its audit row names."""

    def __init__(self, refusal: target.Refused, *, org: UUID, user: UUID, action: str) -> None:
        super().__init__("conflict", detail={"reason": refusal.reason, **refusal.found})
        self.reason = refusal.reason
        self.org = org
        self.user = user
        self.action = action


@dataclass(frozen=True)
class Switches:
    """What the request reads of the hub's configuration: whether review records decide (`records_decide`) and whether
    the mirror of the runs is on (`ghmirror.ci.enabled_in`)."""

    records: bool
    mirror: bool


@dataclass(frozen=True)
class Run:
    """The kept run a re-run names."""

    id: int
    attempt: int
    workflow: str
    branch: str
    settled: bool = True
    """Whether the hub knows its inputs (`KEPT`)."""


def _made(connection: Connection, row: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """The run a request that went to GitHub made, None while the hub sees none or no longer knows its repository, and
    always of a re-run outside the list: nothing the hub keeps says which attempt is its own (`outside`)."""
    if row[23] or row[15] not in ("sent", "unsettled"):
        return None
    found = target.kept(connection, row[1], row[2])
    if found is None:
        return None
    return slots.run_of(
        connection,
        found,
        action=row[3],
        workflow=row[4],
        branch=row[5],
        run_id=row[9],
        run_attempt=row[10],
        claimed_at=row[18],
        made=row[20],
    )


def view(connection: Connection, row: tuple[Any, ...]) -> dict[str, Any]:
    """The answer form of a request (`api/org-workflow-run-request.response.json`), with the run it made."""
    (ident, _org, repo, action, workflow, branch, number, head, _heavy, run_id, _attempt, failed_only) = row[:12]
    actor, _agent, _key, state, reason, created, _claimed, ended = row[12:20]
    run = _made(connection, row)
    return {
        "id": str(ident),
        "repo": repo,
        "action": action,
        "workflow": workflow,
        "branch": branch,
        "number": number,
        "head_sha": head,
        "run_id": run_id,
        "failed_only": failed_only,
        "actor_id": None if actor is None else str(actor),
        "state": state,
        "reason": reason,
        "created_at": format_time(created),
        "ended_at": None if ended is None else format_time(ended),
        "run": None if run is None else dict(zip(("id", "attempt", "status", "conclusion"), run, strict=True)),
        "outside": row[23],
    }


def audit(
    connection: Connection,
    *,
    org: UUID,
    user: UUID | None,
    event: str,
    action: str,
    reason: str | None,
    request: UUID | None,
    now: datetime,
    agent: UUID | None = None,
) -> None:
    """One `pr.workflow_run` row: `requested`, `sent`, `refused` or `unsettled`. No repository, branch or workflow name
    (02-data-model.md section 2.9): the request names them. `agent` is the agent that asked, for a row of the job;
    without a `user` the hub itself asked (`request_red`)."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub" if user is None else "user",
            actor_id=user,
            agent_id=agent,
            action=AUDIT,
            result={"refused": "denied", "unsettled": "failed"}.get(event, "ok"),
            org_id=org,
            target_kind="org" if request is None else "workflow_run_request",
            target_id=str(org if request is None else request),
            detail={"event": event, "action": action, "reason": reason},
        ),
    )


def audit_refusal(connection: Connection, refused: Refused, now: datetime) -> None:
    """The row of a refused request, in the caller's own transaction: the request's is rolled back with the refusal."""
    audit(
        connection,
        org=refused.org,
        user=refused.user,
        event="refused",
        action=refused.action,
        reason=refused.reason,
        request=None,
        now=now,
    )


def kept_run(connection: Connection, found: target.Repository, run_id: int, *, failed_only: bool) -> tuple[Run, str]:
    """The kept run a re-run names and the commit it tested (module docstring); `target.Refused` when it cannot run
    again."""
    row = connection.execute(KEPT, (found.name, run_id, found.owner, found.github_id)).fetchone()
    if row is None or row[1] is None or row[2] is None or row[6] is None:
        raise target.Refused("run_unknown")
    attempt, path, branch, head, status, conclusion, repository, settled = row
    if repository != found.github_id:
        raise target.Refused("fork_head")
    if status != "completed":
        raise target.Refused("run_active", run_id=run_id)
    if conclusion == "action_required":
        raise target.Refused("run_held")
    if failed_only and conclusion in PASSED:
        raise target.Refused("nothing_failed")
    return Run(run_id, int(attempt), str(path).removeprefix(slots.PATH), str(branch), bool(settled)), str(head)


def judge(
    connection: Connection,
    user: UUID | None,
    org: UUID,
    found: target.Repository,
    *,
    action: str,
    workflow: str | None,
    branch: str | None,
    run_id: int | None,
    failed_only: bool,
    switches: Switches,
    now: datetime,
    without: UUID = slots.NOBODY,
) -> tuple[catalog.Workflow, target.Target, Run | None]:
    """The permitted workflow, its target and the run of a re-run, with the slot of the branch taken for the rest of the
    transaction; `target.Refused` otherwise. For a new request, and again for a stored one (`without`) before it is
    sent. Without a `user` the hub itself asks (`request_red`), and the run must be one of the branch's head now."""
    run = head = None
    if run_id is not None:
        run, head = kept_run(connection, found, run_id, failed_only=failed_only)
        workflow, branch = run.workflow, run.branch
    entry = catalog.find(found.name, workflow)
    place = cast(str, branch)
    aim = target.check(
        connection, user, org, found, place, workflow=entry, action=action, records=switches.records, now=now
    )
    if head is not None and (aim.number is not None or user is None) and head != aim.head_sha:
        raise target.Refused("not_the_head")
    if head is not None:
        aim = target.Target(aim.repository, aim.branch, head, aim.number, aim.base)
    permitted = cast(catalog.Workflow, entry)  # `target.check` refused every other one
    if run is not None and not permitted.plain and not run.settled:
        raise target.Refused("inputs_unknown")
    slots.take(connection, org, found, place, permitted, now=now, enabled=switches.mirror, without=without)
    return permitted, aim, run


def _same(row: tuple[Any, ...], body: RunRequest) -> bool:
    asked = (row[2], row[3]) == (repo_names.present(body.repo), body.action)
    if body.action == catalog.START:
        return asked and (row[4], row[5]) == (body.workflow, body.branch)
    return asked and (row[9], row[11]) == (body.run_id, not body.all)


def member(connection: Connection, user: UUID, org: UUID) -> None:
    """`404 not_found` unless the user is a member of the organization."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)


def create(
    connection: Connection,
    user: UUID,
    org: UUID,
    body: RunRequest,
    *,
    now: datetime,
    session: bool,
    switches: Switches,
    holder: Holder | None = None,
) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/workflow-run-requests` (module docstring): the stored request, `queued`. `holder` is the
    orchestrator that asks, kept for the job's judgement of the pull request's lead."""
    member(connection, user, org)
    if session:
        raise HubError("mode_needs_instruction")
    connection.execute(KEY_LOCK, (f"{org}:{user}:{body.idempotency_key}",))
    again = connection.execute(REPEATED, {"org": org, "user": user, "key": body.idempotency_key}).fetchone()
    if again is not None:
        if not _same(again, body):
            raise HubError("conflict", detail={"reason": "idempotency_mismatch"})
        unchanged()
        return view(connection, again)
    name, rerun = repo_names.present(body.repo), body.action == catalog.RERUN
    found = target.kept(connection, org, name)
    if found is None:
        return _outside(connection, user, org, name, body, now=now)
    try:
        entry, aim, run = judge(
            connection,
            user,
            org,
            found,
            action=body.action,
            workflow=body.workflow,
            branch=body.branch,
            run_id=body.run_id,
            failed_only=rerun and not body.all,
            switches=switches,
            now=now,
        )
    except target.Refused as refusal:
        raise Refused(refusal, org=org, user=user, action=body.action) from None
    ident = UUID(uuid7(int(now.timestamp() * 1000)))
    values = (
        ident,
        org,
        found.name,
        body.action,
        entry.file,
        aim.branch,
        aim.number,
        aim.head_sha,
        entry.heavy,
        None if run is None else run.id,
        None if run is None else run.attempt,
        not body.all if rerun else None,
        user,
        ACTING_AGENT.get(),
        body.idempotency_key,
        now,
        None if holder is None else holder.agent,
        None if holder is None else holder.name,
    )
    row = cast(tuple[Any, ...], connection.execute(INSERT, values).fetchone())
    audit(connection, org=org, user=user, event="requested", action=body.action, reason=None, request=ident, now=now)
    return view(connection, row)


def request_red(
    connection: Connection, org: UUID, repo: str, run_id: int, cause: UUID, *, switches: Switches, now: datetime
) -> UUID | str:
    """Store the hub's own request to run the failed jobs of the light run `run_id` again, for the cause of a red branch
    (`agent_hub.redrepair`, ADR-4983): its ID, else why there is none - the reason of `judge`, or `asked_before` when
    the hub asked for this commit and workflow already (`workflow_run_request_red_once`)."""
    found = target.kept(connection, org, repo)
    if found is None:
        return "not_permitted"
    try:
        entry, aim, run = judge(
            connection,
            None,
            org,
            found,
            action=catalog.RERUN,
            workflow=None,
            branch=None,
            run_id=run_id,
            failed_only=True,
            switches=switches,
            now=now,
        )
    except target.Refused as refusal:
        return refusal.reason
    attempt = cast(Run, run).attempt  # `judge` read the run of every re-run
    ident = UUID(uuid7(int(now.timestamp() * 1000)))
    place = (ident, org, found.name, catalog.RERUN, entry.file, aim.branch, aim.head_sha)
    stored = connection.execute(INSERT_RED, (*place, run_id, attempt, cause, f"red-run-{run_id}", now)).fetchone()
    if stored is None:
        return "asked_before"
    audit(connection, org=org, user=None, event="requested", action=catalog.RERUN, reason=None, request=ident, now=now)
    return ident


def _outside(
    connection: Connection, user: UUID, org: UUID, repo: str, body: RunRequest, *, now: datetime
) -> dict[str, Any]:
    """Store the re-run of a run in a repository the hub does not coordinate (`agent_hub.workflowruns.outside`);
    `Refused` for a start there."""
    place = outside.repository(connection, user, org, repo)
    if body.run_id is None:
        raise Refused(target.Refused("start_outside"), org=org, user=user, action=body.action)
    attempt, workflow, branch, head = outside.kept_run(connection, place, body.run_id)
    ident = UUID(uuid7(int(now.timestamp() * 1000)))
    ran = (workflow, branch, head, body.run_id, attempt, not body.all)
    values = (ident, org, repo, *ran, user, ACTING_AGENT.get(), body.idempotency_key, now)
    row = cast(tuple[Any, ...], connection.execute(outside.INSERT, values).fetchone())
    audit(connection, org=org, user=user, event="requested", action=body.action, reason=None, request=ident, now=now)
    return view(connection, row)


def show(connection: Connection, user: UUID, org: UUID, request: UUID) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/workflow-run-requests/{request}`: a request of the organization. One outside the
    coordinated repositories (ADR-3800) only the user who asked and an admin read: it names a repository, a branch and
    a commit no other member learns of (`outside`), so everybody else gets the answer of an unknown request."""
    member(connection, user, org)
    row = connection.execute(ONE, {"id": request, "org": org}).fetchone()
    if row is None:
        raise HubError("not_found")
    actor, beyond = row[12], row[23]
    if beyond and actor != user and not rights.can(connection, user, rights.ORG_ADMIN, org_id=org):
        raise HubError("not_found")
    return view(connection, row)


def _branch(found: target.Mirrored, name: str | None, repository: int | None) -> str | None:
    """The branch the list names: the name for one of the repository itself, `<repository ID>:<branch>` for a fork's (no
    branch name holds a colon), None while the hub does not know it or its repository."""
    if name is None or repository is None:
        return None
    return name if repository == found.github_id else f"{repository}:{name}"


def _listed(row: tuple[Any, ...], found: target.Mirrored, listed: Sequence[catalog.Workflow]) -> dict[str, Any]:
    ident, attempt, path, branch, head, status, conclusion, created, repository = row
    file = None if path is None else str(path).removeprefix(slots.PATH)
    entry = next((entry for entry in listed if entry.file == file), None)
    return {
        "id": int(ident),
        "attempt": int(attempt),
        "workflow": file,
        "kind": None if entry is None else entry.kind,
        "branch": _branch(found, branch, repository),
        "head_sha": head,
        "status": status,
        "conclusion": conclusion,
        "created_at": format_time(created),
    }


def overview(
    connection: Connection,
    user: UUID,
    org: UUID,
    *,
    repo: str,
    branch: str | None,
    now: datetime,
    mirror: bool,
    hooks: Iterable[str],
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/workflow-runs?repo=[&branch=]`: the permitted workflows with the places they may be started
    and re-run at, and the newest `SHOWN` kept runs of the repository or of `branch`; `current` is false while the hub's
    copy of the runs is not whole and current, so a missing run says nothing then. Of a repository the hub does not
    coordinate (`outside` true) an admin of the organization reads the runs the mirror holds; none of its workflows is
    listed, and `current` is false while the mirror does not know the repository, or the ledger did not compare every
    webhook the hub expects (`hooks`) a moment ago or knows of a missing delivery of its runs (`outside.whole`): since
    the oldest shown run when older ones were left out, else ever, because any missing one would be shown then."""
    member(connection, user, org)
    name = repo_names.present(repo)
    kept = target.kept(connection, org, name)
    found: target.Mirrored = outside.repository(connection, user, org, name) if kept is None else kept
    listed = () if kept is None else catalog.of_repo(found.name)
    values = {"github": found.github_id, "owner": found.owner, "branch": branch, "limit": SHOWN + 1}
    rows = connection.execute(NEWEST if branch is None else NEWEST_OF_BRANCH, values).fetchall()
    cut = len(rows) > SHOWN
    current = slots.known(connection, found, now, enabled=mirror, branch=branch)
    if current and kept is None:
        since = rows[SHOWN - 1][7] if cut else outside.EVER
        current = outside.whole(connection, found, hooks=hooks, since=since, now=now)
    return {
        "repo": found.name,
        "workflows": [
            {"workflow": entry.file, "kind": entry.kind, "start": list(entry.start), "rerun": list(entry.rerun)}
            for entry in listed
        ],
        "runs": [_listed(row, found, listed) for row in rows[:SHOWN]],
        "current": current,
        "cut": cut,
        "outside": kept is None,
    }
