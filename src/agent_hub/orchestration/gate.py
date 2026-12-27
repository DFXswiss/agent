"""An orchestrator leaves what another one leads alone.

The request pipeline calls `check` before a write runs (`agent_hub.http.pipeline`), so no handler can forget it. It
concerns an orchestrator only (`holder.holder_of`: the hosted one, or a local agent whose session declares its name); a
person, an agent without a name and an ordinary session are never held back. `GUARDED` names every write that acts on a
task or a pull request the hub sees in the clear, `EXEMPT` every other write that names one, with its reason;
`tests/platform/hub/orchestration/test_gate.py` requires each route in one of them.

A pull request's own lead decides; without one the lead of its task does. A write on a target another orchestrator leads
is refused `409 conflict` with the reason `led_by_other`, the holder and the end.

The hosted orchestrator also loses these writes, with the reason `claim_held`, while it works in the turn of a pass and
another orchestrator holds the claim on the passes: a session the model quota suspended in a pass goes on by itself
after the claim expired. While nobody else holds the claim it goes on with the pass. The turn of a pass is one the
pass's prompt began, or a later platform prompt with no turn of a person in between, as after such a pause
(`delivery.began`), whether the hub cancelled the pass meanwhile or not; it lasts while the device reports the session
`working` (`_ON_PASS`). A resting session is held back by no claim: its first writes come from a turn the hub has not
heard of yet, which may be a person's. Two limits follow from what the hub knows. A person's turn that begins before the
end of the pass has reached the hub is still taken for the pass until the device reports it, and so is the turn of a
platform prompt after a pass, also one that wakes the session for something a person had ordered before.

A Telegram text of the user is a prompt to the orchestrator's own task, which its agent signs (`_telegram`): no claim
holds it back, also in the turn of a pass, whose other writes stay refused. The mark `running_only` tells it from a
prompt the pass writes itself, whose turn would count as a person's.

The check runs twice: before the route, and once more inside each transaction of the route right after its audit row
took the global audit lock (`agent_hub.audit.chain.rechecked`), which every guarded write appends before its commit.
Every change of a lead or of the claim commits under the same lock, so one that changed hands since the first check
refuses the write and rolls it back, and one that changes hands later comes after the write's commit. The targets are
those the first check found: the write itself may remove the link they were found by.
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

from agent_hub.agents.hosted_rows import ROWS
from agent_hub.audit.chain import Check
from agent_hub.http.context import HubContext
from agent_hub.orchestration.holder import HOSTED, Holder
from agent_hub.orchestration.store import Lead, Target, claim, held, leads_of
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


PROMPTS = ("POST", "/v1/tasks/{task}/prompts")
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
    PROMPTS: _path_task,
    ("POST", "/v1/tasks/{task}/prompts/{event}/withdraw"): _path_task,
    ("POST", "/v1/tasks/{task}/todos"): _path_task,
    ("POST", "/v1/tasks/{task}/todos/{todo}/done"): _path_task,
    ("POST", "/v1/tasks/{task}/todos/{todo}/drop"): _path_task,
    ("POST", "/v1/tasks/{task}/todos/{todo}/reopen"): _path_task,
    ("POST", "/v1/tasks/{task}/watchers"): _path_task,
    ("POST", "/v1/tasks/{task}/worklogs"): _path_task,
    ("POST", "/v1/tasks/{task}/worklogs/{worklog}/void"): _path_task,
    ("PUT", "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix"): _path_pull,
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
    ("POST", "/v1/workgroups/{wg}/pr-involvement"): "a record of what was done already, not an act",
}
"""The writes whose path or body names a task, a session or a pull request and that no lead holds back, each with its
reason."""


_ON_PASS = (
    "SELECT 1 FROM hub.orchestrator_passes p WHERE p.user_id = %s AND p.turn_pass IS NOT NULL AND EXISTS (SELECT 1"
    f" FROM {ROWS} o JOIN hub.session s ON s.task_id = o.task_id WHERE o.user_id = p.user_id AND s.depth = 0"
    " AND s.state = 'working')"
)
"""Whether the user's hosted orchestrator is in the turn of a pass (`agent_hub.orchestration.delivery.began`)."""


def _telegram(connection: Connection, user: UUID, route: tuple[str, str], request: Request) -> bool:
    """Whether the write hands a Telegram text to the user's hosted orchestrator: a prompt to its own task with
    `running_only`, which the agent tool sends with such a text alone (`agent_platform.tasks.send_prompt`) and no
    command of a session's agent can."""
    if route != PROMPTS or not isinstance(request[1], dict) or request[1].get("running_only") is not True:
        return False
    row = connection.execute(
        f"SELECT 1 FROM {ROWS} o WHERE o.user_id = %s AND o.task_id = ANY(%s)",
        (user, [target.task for target in _path_task(connection, request)]),
    ).fetchone()
    return row is not None


def _pass_lost(connection: Connection, user: UUID, now: datetime) -> None:
    """Refuse the hosted orchestrator's write for a pass whose claim another orchestrator holds (module docstring)."""
    current = claim(connection, user, now)
    if current is None or current.holder == HOSTED:
        return
    if connection.execute(_ON_PASS, (user,)).fetchone() is not None:
        raise held("claim_held", current.holder, current.expires_at)


def check(  # noqa: PLR0917 - one write, as the pipeline holds it
    context: HubContext, user: UUID, holder: Holder, route: tuple[str, str], path: Mapping[str, Any], body: bytes
) -> Check | None:
    """Refuse an orchestrator's write on a task or a pull request another orchestrator of the user leads, and the hosted
    one's for a pass it lost; the same check for the write's own transaction (module docstring), None when the write
    names no target."""
    try:
        parsed = json.loads(body) if body else None
    except (ValueError, RecursionError):
        parsed = None  # it names no target; the path still does, and a route without a body would not refuse this one
    request: Request = (path, parsed)
    deciding: list[list[Target]] = []
    claimed = holder == HOSTED

    def again(connection: Connection) -> None:
        now = context.clock()
        for lead in _leads(connection, user, deciding, now):
            if lead.holder != holder:
                raise held("led_by_other", lead.holder, lead.until)
        if claimed:
            _pass_lost(connection, user, now)

    with context.pool.connection() as connection:
        deciding += [_deciding(connection, user, target) for target in GUARDED[route](connection, request)]
        if not deciding:
            return None
        claimed = claimed and not _telegram(connection, user, route, request)
        again(connection)
    return again
