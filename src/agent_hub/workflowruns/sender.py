"""The one write of a request to GitHub (`agent_hub.workflowruns`): the dispatch of a workflow or the re-run of a run,
with DFX Agent's App through the shared provider's role `coordinator` and its existing operations `actions.dispatch` and
`actions.runs` (`dfx_app.json`, ADR-1759), as the hub's other process writes (`agent_hub.coordinator.writes`,
`agent_hub.prflow.dispatch`). It reads nothing at GitHub (KONZEPT E-93).

`held` answers from memory why the hub cannot write in a repository of an organization now, also while GitHub's answer
does not decide on that repository yet (`Coordination.decides`, ADR-2842); the request then waits. `send` writes once
and answers the end of the request: `sent` for GitHub's `2xx`; `refused` when nothing was sent or GitHub refused, with
the provider's code or `http_<status>`; `unsettled` when the sent request got no usable answer (`writes.SENT`, a `5xx`),
which is never sent again. The one answer that is no end is `waiting`: the scope decided before the claim and no longer
does, nothing was sent, and the job queues the request again. A start asks GitHub for the run it made
(`return_run_details`, as the device does, ADR-1259 section 4), so the request is bound to that run (`Outcome.run_id`).
The hard deny (`catalog.denied`) is asked here once more, and `still` (the job's whole judgement of the claimed request,
`jobs._gone`) after the scoped client was made: nothing but GitHub's own call follows it.

A re-run in a repository the hub does not coordinate (`outside.Rerun`, ADR-3800) goes the same way with the same
operation. The hard deny does not hold it, and the scope's question is whether the installation reaches the repository
(`Coordination.reachable`), not whether the organization lists it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NamedTuple
from uuid import UUID

from agent_hub.coordinator.writes import RATE_LIMITED, SENT, Coordination
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider
from agent_hub.prflow.dispatch import SCOPE_UNKNOWN, Dispatcher, _code

from . import catalog
from .outside import Rerun
from .target import Target

ROLE = "coordinator"
DISPATCH, RUNS = "actions.dispatch", "actions.runs"
SENT_STATE, REFUSED, UNSETTLED = "sent", "refused", "unsettled"
WAITING = "waiting"
"""No state of a request but the answer that nothing was sent and the request goes back to `queued` (`Sender.send`)."""


@dataclass(frozen=True)
class Order:
    """A claimed request: the permitted workflow, its target and, for a re-run, the run and which jobs of it."""

    org: UUID
    workflow: catalog.Workflow
    target: Target
    run_id: int | None = None
    failed_only: bool = True


class Outcome(NamedTuple):
    """How a write ended: the state of its request, the reason and, of a start, the run GitHub named."""

    state: str
    reason: str | None = None
    run_id: int | None = None


def made_of(data: Any) -> int | None:
    """The ID of the run in GitHub's answer to a dispatch, None when it names none in its form."""
    found = data.get("workflow_run_id") if isinstance(data, dict) else None
    return found if isinstance(found, int) and not isinstance(found, bool) and 0 < found < 2**63 else None


def _again(repo: str, run_id: int, failed_only: bool) -> tuple[str, str, None]:
    """The operation and the path of a re-run; it has no body."""
    return RUNS, f"/repos/{repo}/actions/runs/{run_id}/{'rerun-failed-jobs' if failed_only else 'rerun'}", None


def request_of(order: Order | Rerun) -> tuple[str, str, dict[str, Any] | None]:
    """The provider's operation, the path and the body of the write. A start names the branch in full
    (`refs/heads/...`), so no tag of the same name is taken, and the inputs of the reviewed list."""
    if isinstance(order, Rerun):
        return _again(order.repo, order.run_id, order.failed_only)
    if order.run_id is not None:
        return _again(order.target.repository.name, order.run_id, order.failed_only)
    actions = f"/repos/{order.target.repository.name}/actions"
    aim = order.target
    values = {"branch": aim.branch, "head": aim.head_sha, "number": aim.number, "base": aim.base}
    inputs = {name: text.format(**values) for name, text in order.workflow.inputs.items()}
    body = {"ref": f"refs/heads/{aim.branch}", "inputs": inputs, "return_run_details": True}
    return DISPATCH, f"{actions}/workflows/{order.workflow.file}/dispatches", body


class Sender:
    """The job's writer (module docstring); `coordination` answers whether and for whom the hub writes, `source` the
    process's provider."""

    def __init__(self, coordination: Any = None, source: Callable[[], DfxAppProvider | None] = shared.current) -> None:
        self._coordination = Coordination() if coordination is None else coordination
        self._source = source

    def held(self, org: UUID, repo: str) -> str | None:
        """Why the hub cannot write in `repo` for `org` now, from memory only (`prflow.dispatch.Dispatcher.held`, and
        `decides` of the repository)."""
        dispatcher = Dispatcher(self._coordination, self._source)
        return dispatcher.held(org) or (None if dispatcher.decides(repo) else SCOPE_UNKNOWN)

    def _client(self, order: Order | Rerun, operation: str) -> Any:
        """The scoped client of the write, or the outcome when nothing is sent."""
        tenant = str(order.org).lower()
        if isinstance(order, Rerun):
            repo = order.repo
            permitted = self._coordination.reachable(tenant, repo)
        elif catalog.denied(order.workflow.file):
            return Outcome(REFUSED, "not_permitted")
        else:
            repo = order.target.repository.name
            permitted = self._coordination.permission(tenant, repo)
        if permitted is None:
            return Outcome(WAITING, SCOPE_UNKNOWN)
        if not permitted:
            return Outcome(REFUSED, "not_installed")
        provider = self._source()
        if provider is None:
            return Outcome(REFUSED, _code(shared.refusal()))
        try:
            # the token is minted here, before the write: a failure of it sent nothing
            return provider.role(ROLE).client(operation, repo, tenant=tenant)
        except DfxAppError as error:
            return Outcome(REFUSED, _code(error.code))

    def send(self, order: Order | Rerun, still: Callable[[], str | None] = lambda: None) -> Outcome:
        """The write of `order` (module docstring): the state the request ends in and its reason, or `WAITING`;
        `still` answers why the order no longer applies, None while it does."""
        operation, path, body = request_of(order)
        client = self._client(order, operation)
        if isinstance(client, Outcome):
            return client
        gone = still()
        if gone is not None:
            return Outcome(REFUSED, gone)
        try:
            answer = client.request("POST", path, json=body)
        except DfxAppError as error:
            if error.code == RATE_LIMITED and error.status is not None:
                return Outcome(REFUSED, f"http_{error.status}")  # GitHub's own answer that it did nothing
            return Outcome(UNSETTLED if error.code in SENT else REFUSED, _code(error.code))
        status = int(answer.status)
        if 200 <= status < 300:
            return Outcome(SENT_STATE, None, made_of(answer.data) if order.run_id is None else None)
        return Outcome(UNSETTLED if status >= 500 else REFUSED, f"http_{status}")
