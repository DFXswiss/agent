"""The light checks a Review 1 record starts for a pull request outside the core repositories (docs/platform/
pull-request-records.md, "Light checks, Ready and the prompts outside the core repositories"; the hub's side:
`agent_hub.cistart.records`, switch `pull_records_all_repositories`).

While the switch is on, the transaction of the hub that stores a Review 1 record without merge blocker of such a pull
request also stores a start of its head for the device that registered the record. This device takes it:

- `HubLightStarts.open`: `GET /v1/device/light-starts`, the open starts this device is to take whose head is still the
  head the hub keeps, oldest first, at most `STARTS_MAX`. While the hub answers `404 not_found` (the switch is off) the
  read rests for `OFF_S`, as `agent_runner.ci.starts.HubStarts` does.
- `take`: the decision and the dispatch at GitHub, with a client of the account of the start's `review.verdict`
  operation (`client_for`), under the rules of the CI controller's own light checks (`agent_runner.ci.light`): the
  pull request is read once (`GET /repos/{r}/pulls/{n}`) - closed or moved on, nothing is started and the start stays
  open for the hub to derive `not_the_head`; a fork's head, another base than `develop` or a long-lived head branch is
  `not_dispatchable` (`light.refusal`); the trusted `.github/pr-guard.json` of the default branch names no light
  workflow: `no_light_workflows` (`light.workflows_of`, read as the controller reads it, `ci.github.read_file`); a
  listed workflow the branch changed or added since the default branch is `workflow_changed` (`dispatch._own_change`,
  the fact of `github.workflow_dispatch`: such a file would run the branch's own YAML with the repository's secrets);
  a workflow whose file at the head declares no input `head` is skipped (`light.REQUIRED_INPUT`); every other is
  dispatched on the head branch with exactly the inputs it declares among `pr`, `head` and `base`
  (`light.inputs_for`), the head read again right before each dispatch.
- `HubLightStarts.end`: `POST /v1/device/light-starts/{start}` with `taken` or `refused` and the reason.
- `run`: the daemon task `github_light_starts`, one pass every `events.TICK_S`; nothing while the device is not
  enrolled or has no session service.

A failed read at GitHub ends nothing: the start stays open and is asked again on the next pass, until the hub derives
`expired` after an hour. Log lines carry IDs and codes only, never the repository.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from agent_cli.pr_guard_config import CONFIG_PATH as GUARD_CONFIG
from agent_cli.pr_guard_config import PrGuardConfigError, load_pr_guard_config
from agent_runner.ci import light
from agent_runner.ci.github import read_file
from agent_runner.ci.starts import SHA, START_ID
from agent_runner.github import dispatch, dispatch_facts, events, ops
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations import records
from agent_runner.operations.failures import CheckFailed
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/light-starts"
OFF_S = 300.0
"""How long the read rests after the hub answered that the starts do not exist (the switch is off)."""
STARTS_MAX = 20
"""The most starts one read takes (the hub's `agent_hub.cistart.records.DEVICE_SHOWN`)."""
TYPE = "github.workflow_dispatch"
"""The operation type a client for the dispatch is scoped to (`ops.on_repo`)."""
REASONS = frozenset({"no_light_workflows", "not_dispatchable", "workflow_changed"})
REPO_MAX = 140


@dataclass(frozen=True)
class Start:
    """One open start of the hub's answer."""

    id: str
    task_id: str
    operation_id: str
    repo: str
    number: int
    head: str


def _start(item: object) -> Start | None:
    """A start of the answer, None for one outside the contract (it is dropped and read again later)."""
    if not isinstance(item, Mapping):
        return None
    ids = [item.get(key) for key in ("id", "task_id", "operation_id")]
    repo, number, head = item.get("repo"), item.get("number"), item.get("head_sha")
    if not all(isinstance(value, str) and START_ID.fullmatch(value) for value in ids):
        return None
    if not isinstance(repo, str) or not 3 <= len(repo) <= REPO_MAX or repo.count("/") != 1:
        return None
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        return None
    if not isinstance(head, str) or SHA.fullmatch(head) is None:
        return None
    return Start(str(ids[0]), str(ids[1]), str(ids[2]), repo, number, head)


@dataclass
class HubLightStarts:
    """The device's two calls of the hub (module docstring) over its hub client `hub` (`request(method, target)`)."""

    hub: Any
    clock: Callable[[], float] = time.monotonic
    resting_until: float = 0.0

    async def open(self) -> list[Start]:
        """The open starts this device is to take; none while the hub says the route does not exist or fails."""
        if self.clock() < self.resting_until:
            return []
        try:
            answer = await self.hub.request("GET", TARGET)
        except HubRefusal as refused:
            if refused.code == "not_found":
                self.resting_until = self.clock() + OFF_S
            return []
        except HubTransportError:
            return []
        items = answer.get("starts") if isinstance(answer, Mapping) else None
        found = [_start(item) for item in items[:STARTS_MAX]] if isinstance(items, list) else []
        return [start for start in found if start is not None]

    async def end(self, start: Start, outcome: str, reason: str | None) -> str | None:
        """The end of `start` (`taken`, or `refused` with one of `REASONS`); the hub's state, None when the hub did not
        take it (a lost answer is asked again on the next pass; `409` and `404` end the device's work on it)."""
        body = {"outcome": outcome, "reason": reason}
        try:
            answer = await self.hub.request("POST", f"/v1/device/light-starts/{start.id}", body=body)
        except (HubRefusal, HubTransportError):
            return None
        state = answer.get("state") if isinstance(answer, Mapping) else None
        return state if isinstance(state, str) else None


@asynccontextmanager
async def client_for(context: Any, operation: Any, repo: str) -> AsyncIterator[GitHubClient]:
    """A client of the account of the start's `review.verdict` operation (`operation`, this device's record of it),
    scoped to `repo` for the dispatch (`ops.on_repo`): the identity its pre-check resolved, else the task owner's
    record, as every GitHub operation of the task (`ops.data_client`)."""
    data = operation.checked if isinstance(operation.checked, Mapping) else {}
    async with ops.data_client(context, ops.on_repo(operation, repo, TYPE), data) as client:
        yield client


async def _inputs(client: GitHubClient, repo: str, workflow: str, head: str) -> frozenset[str] | None:
    """The inputs the workflow's file at the head declares (`light.dispatch_inputs`), None without the file or a
    `workflow_dispatch`."""
    raw = await read_file(client, repo, f"{light.WORKFLOW_PREFIX}{workflow}", head)
    if raw is None:
        return None
    try:
        return light.dispatch_inputs(raw.decode("utf-8"))
    except UnicodeDecodeError:
        return None


async def _head_of(client: GitHubClient, repo: str, number: int) -> dict[str, Any] | None:
    """The pull request as GitHub has it now, None while it is not open."""
    found = (await client.request("GET", f"/repos/{repo}/pulls/{number}")).data
    return found if isinstance(found, dict) and found.get("state") == "open" else None


async def take(client: GitHubClient, start: Start) -> tuple[str, str | None] | None:
    """The outcome of `start` (module docstring): `("taken", None)` once its workflows were dispatched (or skipped),
    `("refused", reason)`, or None when nothing is to be ended now (the pull request is closed or its head moved: the
    hub derives that itself). A failed read raises `GitHubError` and ends nothing."""
    pull = await _head_of(client, start.repo, start.number)
    head = pull.get("head") if pull is not None else None
    base = pull.get("base") if pull is not None else None
    if not isinstance(head, dict) or not isinstance(base, dict) or head.get("sha") != start.head:
        return None
    head_repo, base_repo = head.get("repo"), base.get("repo")
    same = isinstance(head_repo, dict) and isinstance(base_repo, dict) and head_repo.get("id") == base_repo.get("id")
    branch = head.get("ref") if isinstance(head.get("ref"), str) else None
    base_ref = str(base.get("ref") or "")
    if light.refusal(same_repository=same, base_ref=base_ref, head_ref=branch) is not None or branch is None:
        return "refused", "not_dispatchable"
    raw = await read_file(client, start.repo, GUARD_CONFIG, None)
    try:
        workflows = None if raw is None else light.workflows_of(load_pr_guard_config(raw.decode("utf-8")))
    except (PrGuardConfigError, UnicodeDecodeError):
        workflows = None
    if workflows is None:
        return "refused", "no_light_workflows"
    default = str(base_repo.get("default_branch") or "") if isinstance(base_repo, dict) else ""
    for workflow in workflows:
        if await dispatch._own_change(client, start.repo, default, start.head, workflow) != dispatch_facts.SAME:
            return "refused", "workflow_changed"
    for workflow in workflows:
        declared = await _inputs(client, start.repo, workflow, start.head)
        if declared is None or light.REQUIRED_INPUT not in declared:
            continue
        again = await _head_of(client, start.repo, start.number)
        moved = again is None or not isinstance(again.get("head"), dict) or again["head"].get("sha") != start.head
        if moved:
            return None
        inputs = light.inputs_for(declared, number=start.number, head=start.head, base=base_ref)
        ref = f"{dispatch.HEADS}{branch}"
        try:
            await client.request(
                "POST",
                f"/repos/{start.repo}/actions/workflows/{quote(workflow, safe='')}/dispatches",
                body={"ref": ref, "inputs": inputs},
            )
        except GitHubError as error:
            if error.kind not in ("not_found", "unprocessable"):
                raise  # asked again on the next pass; a workflow GitHub knows not or refuses at the branch is skipped
    return "taken", None


async def pass_once(
    context: Any, starts: HubLightStarts, operation_of: Callable[[str], Awaitable[Any | None]]
) -> list[tuple[str, str]]:
    """One pass over the open starts of this device (module docstring): each taken with a client of its operation
    (`operation_of`, this device's record of the `review.verdict` operation, None when the device keeps none: the start
    is left to expire) and ended at the hub; `(start ID, outcome code)` per start for the log. A failed read at GitHub
    or a comparison that cannot tell ends nothing (`failed`), asked again on the next pass."""
    done: list[tuple[str, str]] = []
    for start in await starts.open():
        operation = await operation_of(start.operation_id)
        if operation is None:
            done.append((start.id, "no_operation"))
            continue
        try:
            async with client_for(context, operation, start.repo) as client:
                found = await take(client, start)
        except (GitHubError, CheckFailed, ops.NotConnected):
            done.append((start.id, "failed"))
            continue
        if found is None:
            done.append((start.id, "moved"))
            continue
        state = await starts.end(start, found[0], found[1])
        done.append((start.id, found[1] or found[0] if state is not None else "unanswered"))
    return done


def _line(context: Any, text: str) -> None:
    context.log.write(text + "\n")
    context.log.flush()


def starts_for(context: Any) -> HubLightStarts | None:
    """The device's calls of the hub, None while the device is not enrolled."""
    from agent_runner.contexts.env import contexts_for  # noqa: PLC0415 - the context area imports the session service

    contexts = contexts_for(context)
    return None if contexts is None else HubLightStarts(contexts.hub)


async def run(context: Any) -> None:
    """The daemon task `github_light_starts` (module docstring): one pass every `events.TICK_S`, the operation of a
    start read from this device's records (`records.get`); a failing pass is logged and the loop goes on."""
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extension points

    starts: HubLightStarts | None = None
    while not context.stopping.is_set():
        await context.host.sleep(events.TICK_S)
        try:
            starts = starts or starts_for(context)
            service = service_for(context)
            if starts is None or service is None:
                continue
            env = service.env

            async def operation_of(operation_id: str, env: Any = env) -> Any | None:
                async with env.read_transaction() as conn:
                    return await records.get(conn, operation_id)

            for start_id, code in await pass_once(context, starts, operation_of):
                _line(context, f"runner.github light_start start={start_id} outcome={code}")
        except Exception as exc:
            _line(context, f"runner.github light_starts_failed error={type(exc).__name__}")
