"""An orchestrator leaves what another one leads alone.

The request pipeline calls `check` before a write runs (`agent_hub.http.pipeline`), so no handler can forget it. It
concerns an orchestrator only (`holder.holder_of`: the hosted one, or a local agent whose session declares its name); a
person, an agent without a name and an ordinary session are never held back. `GUARDED` names every write that acts on a
task or a pull request the hub sees in the clear, `EXEMPT` every other write that names one, with its reason;
`tests/platform/hub/orchestration/test_gate.py` requires each route in one of them.

A pull request's own lead decides; without one the lead of its task does. A write on a target another orchestrator leads
is refused `409 conflict` with the reason `led_by_other`, the holder and the end - unless the agent that signed it has
full access (`agents.fullaccess.has_full`): the person is held back by no lead, so neither is the person's agent with
full access (ADR-4749 D13, ADR-5431). Such a write goes through, its audit row names the agent and the person as every
write does, and the person is told at once with the notice `agent_act` `led_write:<task or pull-number>`, written in
the write's own transaction and published after its commit. The lead stays what the orchestrators coordinate by: the
tool still shows who leads, and an agent that only has the rights of a session is refused as before.

The check runs twice: before the route, and once more inside each transaction of the route right after its audit row
took the global audit lock (`agent_hub.audit.chain.rechecked`), which every guarded write appends before its commit.
Every change of a lead commits under the same lock, so one that changed hands since the first check refuses the write
and rolls it back, and one that changes hands later comes after the write's commit. The targets are those the first
check found: the write itself may remove the link they were found by. The row of a refusal is appended without it
(`chain.REFUSED`): what a route refuses for a reason of its own keeps that reason, whoever leads the target by then.

The claim on the passes holds back no write here: the hub cannot tell reliably whether a turn of the hosted orchestrator
belongs to a pass or to a person (ADR-2807 section 6).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from pydantic import ValidationError

from agent_hub.agents.fullaccess import has_full
from agent_hub.agents.notify import agent_act
from agent_hub.http.context import HubContext
from agent_hub.notifications.rules import Notification
from agent_hub.orchestration.holder import Holder
from agent_hub.orchestration.store import Lead, Target, held, leads_of
from agent_hub.workflowruns.models import RunRequest
from agent_hub.workflowruns.target import pulls_of

Connection = psycopg.Connection[Any]
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_NUMBER = re.compile(r"[1-9][0-9]{0,9}")
NUMBER_MAX = 2**31 - 1
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
_TAG = re.compile(r"[A-Za-z0-9_-]{43}")

_TASK_OF_PULL = (
    "SELECT COALESCE("
    "(SELECT p.responsible_task FROM hub.org_member m JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name ="
    " %(repo)s JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " WHERE m.principal_id = %(user)s AND m.removed_seq IS NULL AND p.responsible_task IS NOT NULL LIMIT 1),"
    "(SELECT l.task_id FROM hub.pr_link_pull n JOIN hub.pr_link l ON l.wg_id = n.wg_id AND l.epoch = n.epoch"
    " AND l.tag = n.tag JOIN hub.org_member m ON m.org_id = n.org_id AND m.principal_id = %(user)s"
    " AND m.removed_seq IS NULL WHERE n.repo = %(repo)s AND n.number = %(number)s"
    " ORDER BY l.created_at DESC LIMIT 1))"
)
"""The task of a pull request in an organization of the user: the responsible task the hub keeps for a pull request of a
core repository, else the task of the newest link that names the pull request."""


def _deciding(connection: Connection, user: UUID, target: Target) -> list[Target]:
    """The targets whose lead decides for `target`, the first led one alone: a pull request, then its task."""
    if target.task is not None:
        return [target]
    row = connection.execute(_TASK_OF_PULL, {"user": user, "repo": target.repo, "number": target.number}).fetchone()
    return [target] if row is None or row[0] is None else [target, Target(task=row[0])]


def _leads(connection: Connection, user: UUID, deciding: Sequence[Sequence[Target]], now: datetime) -> list[Lead]:
    """The lead that decides for each of the targets, without those nobody leads."""
    found = leads_of(connection, user, [target for order in deciding for target in order], now)
    first = (next((found[target.key] for target in order if target.key in found), None) for order in deciding)
    return [lead for lead in first if lead is not None]


def lead_of_pull(connection: Connection, user: UUID, target: Target, now: datetime) -> Lead | None:
    """The lead that decides for a pull request: its own, else that of its task."""
    return next(iter(_leads(connection, user, [_deciding(connection, user, target)], now)), None)


def _task(value: object) -> list[Target]:
    return [Target(task=UUID(value))] if isinstance(value, str) and _UUID.fullmatch(value) else []


def _pull(repo: object, number: object) -> list[Target]:
    if not isinstance(repo, str) or REPO_RE.fullmatch(repo) is None:
        return []
    if isinstance(number, bool) or not isinstance(number, int):
        return []
    return [Target.pull(repo, number)] if 0 < number <= NUMBER_MAX else []


Request = tuple[Mapping[str, Any], Any]
"""The path parameters and the parsed JSON body of a request; a value of another form names nothing here and is refused
by the route itself."""
Named = Callable[[Connection, Request], list[Target]]


def _path_task(_connection: Connection, request: Request) -> list[Target]:
    return _task(request[0].get("task"))


def _path_session(connection: Connection, request: Request) -> list[Target]:
    found = _task(request[0].get("session"))
    if not found:
        return []
    row = connection.execute("SELECT task_id FROM hub.session WHERE id = %s", (found[0].task,)).fetchone()
    return [] if row is None else [Target(task=row[0])]


def _path_pull(_connection: Connection, request: Request) -> list[Target]:
    path, number = request[0], str(request[0].get("number"))
    return _pull(f"{path.get('owner')}/{path.get('name')}", int(number) if _NUMBER.fullmatch(number) else None)


def _path_link(connection: Connection, request: Request) -> list[Target]:
    path = request[0]
    wg, epoch, tag = _task(path.get("wg")), str(path.get("epoch")), str(path.get("tag"))
    if not wg or not _NUMBER.fullmatch(epoch) or int(epoch) > NUMBER_MAX or not _TAG.fullmatch(tag):
        return []
    row = connection.execute(
        "SELECT l.task_id, n.repo, n.number FROM hub.pr_link l LEFT JOIN hub.pr_link_pull n ON n.wg_id = l.wg_id"
        " AND n.epoch = l.epoch AND n.tag = l.tag WHERE l.wg_id = %s AND l.epoch = %s AND l.tag = %s",
        (wg[0].task, int(epoch), tag),
    ).fetchone()
    if row is None:
        return []
    return [Target(task=row[0])] if row[1] is None else [Target.pull(row[1], row[2])]


def _path_request(connection: Connection, request: Request) -> list[Target]:
    found = _task(request[0].get("request"))
    if not found:
        return []
    row = connection.execute("SELECT repo, number FROM hub.merge_request WHERE id = %s", (found[0].task,)).fetchone()
    return [] if row is None else [Target.pull(row[0], row[1])]


def _body_pull(_connection: Connection, request: Request) -> list[Target]:
    body = request[1]
    return _pull(body.get("repo"), body.get("number")) if isinstance(body, dict) else []


def _body_run(connection: Connection, request: Request) -> list[Target]:
    """The open pull request whose branch a start names or the run of a re-run tested."""
    org = _task(request[0].get("org"))
    try:
        body = RunRequest.model_validate(request[1])
    except ValidationError:
        return []
    if not org or org[0].task is None:
        return []
    repo = body.repo.lower()
    numbers = pulls_of(connection, org[0].task, repo, branch=body.branch, run_id=body.run_id)
    return [target for number in numbers for target in _pull(repo, number)]


def _body_task(_connection: Connection, request: Request) -> list[Target]:
    return _task(request[1].get("task_id")) if isinstance(request[1], dict) else []


def _body_tasks(_connection: Connection, request: Request) -> list[Target]:
    named = request[1].get("task_ids") if isinstance(request[1], dict) else None
    return [target for value in named for target in _task(value)] if isinstance(named, list) else []


def _body_events(_connection: Connection, request: Request) -> list[Target]:
    """The tasks of the clear headers of appended events, for example a changed title or description."""
    items = request[1].get("events") if isinstance(request[1], dict) else None
    found: dict[str, Target] = {}
    for item in items if isinstance(items, list) else []:
        event = item.get("event") if isinstance(item, dict) else None
        header = event.get("header") if isinstance(event, dict) else None
        for target in _task(header.get("task")) if isinstance(header, dict) else []:
            found[target.key] = target
    return list(found.values())


GUARDED: Mapping[tuple[str, str], Named] = {
    ("POST", "/v1/events"): _body_events,
    ("POST", "/v1/sessions/{session}/control"): _path_session,
    ("POST", "/v1/tasks/rank"): _body_tasks,
    ("PUT", "/v1/tasks/{task}/agent-profile"): _path_task,
    ("POST", "/v1/tasks/{task}/close"): _path_task,
    ("PUT", "/v1/tasks/{task}/fields"): _path_task,
    ("POST", "/v1/tasks/{task}/follow/retry"): _path_task,
    ("PUT", "/v1/tasks/{task}/github-identity"): _path_task,
    ("PUT", "/v1/tasks/{task}/handling"): _path_task,
    ("POST", "/v1/tasks/{task}/links"): _path_task,
    ("DELETE", "/v1/tasks/{task}/links/{link}"): _path_task,
    ("POST", "/v1/tasks/{task}/mentions"): _path_task,
    ("PUT", "/v1/tasks/{task}/model"): _path_task,
    ("POST", "/v1/tasks/{task}/model-consent"): _path_task,
    ("PUT", "/v1/tasks/{task}/modes/{mode}"): _path_task,
    ("DELETE", "/v1/tasks/{task}/modes/{mode}"): _path_task,
    ("PUT", "/v1/tasks/{task}/monitor"): _path_task,
    ("POST", "/v1/tasks/{task}/offers/{offer}/answer"): _path_task,
    ("PUT", "/v1/tasks/{task}/placement"): _path_task,
    ("POST", "/v1/tasks/{task}/prompts"): _path_task,
    ("POST", "/v1/tasks/{task}/prompts/{event}/withdraw"): _path_task,
    ("POST", "/v1/tasks/{task}/todos"): _path_task,
    ("POST", "/v1/tasks/{task}/todos/{todo}/done"): _path_task,
    ("POST", "/v1/tasks/{task}/todos/{todo}/drop"): _path_task,
    ("POST", "/v1/tasks/{task}/todos/{todo}/reopen"): _path_task,
    ("POST", "/v1/tasks/{task}/watchers"): _path_task,
    ("POST", "/v1/tasks/{task}/worklogs"): _path_task,
    ("POST", "/v1/tasks/{task}/worklogs/{worklog}/void"): _path_task,
    ("PUT", "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix"): _path_pull,
    ("POST", "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/rules-release"): _path_pull,
    ("POST", "/v1/orgs/{org}/workflow-run-requests"): _body_run,
    ("POST", "/v1/workgroups/{wg}/ci-starts"): _body_pull,
    ("POST", "/v1/workgroups/{wg}/merge-requests"): _body_pull,
    ("POST", "/v1/workgroups/{wg}/merge-requests/{request}/cancel"): _path_request,
    ("POST", "/v1/workgroups/{wg}/pr-links"): _body_task,
    ("DELETE", "/v1/workgroups/{wg}/pr-links/{epoch}/{tag}"): _path_link,
    ("PUT", "/v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee"): _path_link,
    ("PUT", "/v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge"): _path_link,
}
"""The writes on a task or a pull request, each with what finds its targets."""

EXEMPT: Mapping[tuple[str, str], str] = {
    ("PUT", "/v1/tasks/{task}/pin"): "the user's own list, not the task",
    ("DELETE", "/v1/tasks/{task}/pin"): "the user's own list, not the task",
    ("PUT", "/v1/tasks/{task}/watch"): "the user's own notifications, not the task",
    ("DELETE", "/v1/tasks/{task}/watch"): "the user's own notifications, not the task",
    ("POST", "/v1/sessions/{session}/orchestrator"): "a step of the person (agents.scope.ORCHESTRATOR_EXCEPTIONS)",
    ("PUT", "/v1/vault/items/{id}/vm/sessions/{session}"): "a step of the person "
    "(agents.scope.ORCHESTRATOR_EXCEPTIONS)",
    ("POST", "/v1/orgs/{org}/person-acts"): "a step of the person (agents.scope.ORCHESTRATOR_EXCEPTIONS)",
    ("PUT", "/v1/tasks/{task}/merge-release"): "an admin's setting of when the hub merges, not work on the task",
    (
        "PUT",
        "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release",
    ): "an admin's setting of when the hub merges, not work on the pull request",
    ("POST", "/v1/orgs/{org}/person-pulls"): "asks the hub to read a pull request, not an act on it",
    ("PUT", "/v1/vault/items/{id}/vm"): "the release of the user's vault item, not the task",
    ("POST", "/v1/me/orchestration/leads"): "the lead itself, which `store` decides",
    ("POST", "/v1/me/orchestration/watched"): "the list of the user's orchestrators, not the task",
    ("POST", "/v1/orgs/{org}/milestones/{milestone}/tasks"): "the milestone's list, not the task",
    (
        "POST",
        "/v1/orgs/{org}/pulls/ignores",
    ): "the organization's list of what its pages leave out, not the pull request",
    ("PUT", "/v1/orgs/{org}/measuring-setting"): "the organization's setting for its measuring runs, not the task",
    ("POST", "/v1/vnc/{request}/passes"): "a pass to a screen, which only the person gets, never an orchestrator",
    ("POST", "/v1/orgs/{org}/topics/{topic}/keys/start"): "the numbering of a topic, not the task",
    ("POST", "/v1/workgroups/{wg}/pr-links/pulls"): "which pull request a link means, not an act on it",
    ("POST", "/v1/workgroups/{wg}/mac-booking"): "the workgroup's Mac, not the task",
    ("PUT", "/v1/workgroups/{wg}/mac-booking/holder"): "the workgroup's Mac, not the task",
    ("POST", "/v1/workgroups/{wg}/coordinator-figures"): "asks the hub for figures of the tasks, not an act on them",
    ("POST", "/v1/workgroups/{wg}/pr-involvement"): "a record of what was done already, not an act",
}
"""The writes whose path or body names a task, a session or a pull request and that no lead holds back, each with its
reason."""


ACT = "led_write"
"""The act of the notice to the person: its agent with full access wrote on what another orchestrator leads."""


class Recheck:
    """The check of one write (`check`): called once before the route, then by every transaction of the route that
    appends an audit row (`chain.rechecked`). `told` collects the notices those transactions wrote for the person."""

    def __init__(
        self, context: HubContext, user: UUID, holder: Holder, agent: UUID | None, deciding: list[list[Target]]
    ) -> None:
        self.context, self.user, self.holder, self.agent, self.deciding = context, user, holder, agent, deciding
        self.told: list[Notification] = []

    def passed(self, connection: Connection) -> list[Lead]:
        """The leads of other orchestrators this write passes, because the agent that signed it has full access
        (ADR-4749 D13, ADR-5431); `409 conflict` `led_by_other` for every other orchestrator."""
        found = []
        for lead in _leads(connection, self.user, self.deciding, self.context.clock()):
            if lead.holder == self.holder:
                continue
            if self.agent is None or not has_full(connection, self.agent, self.user):
                raise held("led_by_other", lead.holder, lead.until)
            found.append(lead)
        return found

    def __call__(self, connection: Connection) -> None:
        """Inside the write's transaction: the decision again, and the notice to the person, which commits with the
        write or not at all."""
        for lead in self.passed(connection):
            if self.agent is not None:
                led = lead.target
                named = str(led.task) if led.task is not None else f"pull-{led.number}"
                self.told += agent_act(connection, self.user, self.agent, ACT, named, self.context.clock())


def check(  # noqa: PLR0917 - one write, as the pipeline holds it
    context: HubContext,
    user: UUID,
    holder: Holder,
    route: tuple[str, str],
    path: Mapping[str, Any],
    body: bytes,
    agent: UUID | None = None,
) -> Recheck | None:
    """Refuse an orchestrator's write on a task or a pull request another orchestrator of the user leads, unless the
    agent `agent` that signed it has full access: an agent with full access is held back nowhere its person is not
    (ADR-4749 D13), and the person is told of each such write (`ACT`). The same check for the write's own transaction
    (module docstring), None when the write names no target."""
    try:
        parsed = json.loads(body) if body else None
    except (ValueError, RecursionError):
        parsed = None  # it names no target; the path still does, and a route without a body would not refuse this one
    request: Request = (path, parsed)
    deciding: list[list[Target]] = []
    again = Recheck(context, user, holder, agent, deciding)
    with context.pool.connection() as connection:
        deciding += [_deciding(connection, user, target) for target in GUARDED[route](connection, request)]
        if not deciding:
            return None
        again.passed(connection)
    return again


def committed(context: HubContext, told: Sequence[Notification]) -> list[Notification]:
    """The notices of `told` whose transaction committed: a write that was rolled back took its notice with it, and
    nothing is published for it. It reads the database: call it off the event loop."""
    if not told:
        return []
    with context.pool.connection() as connection:
        kept = connection.execute("SELECT id FROM hub.notification WHERE id = ANY(%s)", ([row.id for row in told],))
        there = {row[0] for row in kept.fetchall()}
    return [row for row in told if row.id in there]
