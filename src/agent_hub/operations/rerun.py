"""Whether a session's `github.rerun` may run: the hub's decision (ADR-3800; rule E-76, ADR-820; check H4d of
`agent_hub.operations.register`).

A session re-runs the runs of its own task's pull requests, and, in a repository the hub does not coordinate, a run of
any branch of the repository itself (rule E-102: the platform is never stricter than GitHub), but no release to
production, which the platform leaves to a person. The hub never sees the parameters of an operation and reads nothing
at GitHub here (KONZEPT E-93), so it decides on the facts of the run the registering device names in the registration
(`rerun_target`, `contracts/api/device-operations.request.json`) and on what it keeps of GitHub's deliveries. The facts
are the repository, the run's ID, whether it belongs to a pull request of the task (`own`, as
`agent_runner.github.actions.rerun_check` finds it), whether its head is in another repository (`fork`), the event, the
head branch and the workflow's file. The device refuses nothing by them. `decide`, in this order:

- registered without `rerun_target`: it passes; a runner before ADR-3800 refuses every run but the task's own itself;
- the workflow file ran heavy work in the CI (`workflowruns.catalog.HEAVY`): refused `heavy_workflow`, on every branch,
  however old the run is, for its failed jobs and for every job, also for a run of the task's own (`own`): heavy work
  never runs in the CI, not on an order either (ADR-4554);
- `own`: it passes;
- `fork`: refused `fork`;
- the event `release`, `deployment` or `deployment_status` (`RELEASE_EVENTS`): refused `release_event`;
- the event or the branch is null, or the workflow file of a run of any event but `push`: refused `unknown` (fail
  closed);
- the branch's name holds a word of the hard deny (`workflowruns.catalog.denied`: `production`, `prod`, `release/1.2`),
  or it is one of the release branches of the task's organization in any case, a setting an admin changes
  (`workflowruns.releasebranches`; every branch is one while the organization has none): refused `release_branch`;
- a run of any event but `push` whose workflow file the hard deny holds: refused `release_workflow`. The branch of such
  a run does not tell what it releases: of a `workflow_run`, a `schedule` or a `repository_dispatch` run GitHub names
  the default branch. A push run is judged by its branch alone;
- a listed, coordinated repository of the task's organization: refused `coordinated`, because the hub gives the one
  heavy slot of each branch and the order of the runs there;
- what the hub keeps says that the run is a tag's (`agent_hub.workflowruns.origin`): refused `tag`; it does not prove
  that the run is a branch's: refused `unknown`;
- everything else passes, and GitHub judges the run.

A refusal is `rejected` with `CODE` before anything is forwarded, and answers its reason (`rerun_target: {refused}`,
`answered`), whose sentence the session reads (`agent_runner.github.rerun_facts`). A repetition decides again; when the
run would pass now (the repository left the hub's list, or a delivery arrived in between) it names no reason, and the
stored refusal stands. The reason `heavy_workflow` is named only to a device that announced `rerun.heavy`
(`device.features.RERUN_HEAVY`): the parser of an older runner takes no reason it does not know, so it gets the same
refusal without a reason. That rule reads the facts alone.

At most six statements, each by an index (ADR-1191): the release branches of the organization, by the primary key, for a
run every rule on the facts alone lets pass; then the probe of `hub.core_repo` (`pullpage.coordinated`) and the four of
`origin`.
"""

from __future__ import annotations

from collections.abc import Container
from typing import Annotated, Any

import psycopg
from pydantic import Field, StringConstraints

from agent_hub.auth.fields import Strict
from agent_hub.device.features import RERUN_HEAVY
from agent_hub.operations import pullpage
from agent_hub.workflowruns import catalog, origin, releasebranches
from agent_hub.workflowruns.models import RUN_ID_MAX

Connection = psycopg.Connection[Any]
TYPE = "github.rerun"
FIELD = "rerun_target"
"""The field of the registration and of a refusal's answer."""
CODE = "rights_denied"
RELEASE_EVENTS = frozenset({"release", "deployment", "deployment_status"})
FORK = "fork"
RELEASE_EVENT = "release_event"
TAG = "tag"
UNKNOWN = "unknown"
RELEASE_BRANCH = "release_branch"
RELEASE_WORKFLOW = "release_workflow"
COORDINATED = "coordinated"
HEAVY_WORKFLOW = "heavy_workflow"
REASONS = (FORK, RELEASE_EVENT, TAG, UNKNOWN, RELEASE_BRANCH, RELEASE_WORKFLOW, COORDINATED, HEAVY_WORKFLOW)
"""Every reason of a refusal (`contracts/api/device-operations.response.json`)."""


class RerunFacts(Strict):
    """`rerun_target` of a registration (module docstring)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]
    run_id: Annotated[int, Field(ge=1, le=RUN_ID_MAX)]
    own: bool
    fork: bool
    event: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,64}$")] | None
    branch: Annotated[str, Field(min_length=1, max_length=255)] | None
    workflow: Annotated[str, Field(min_length=1, max_length=255)] | None


def _by_facts(facts: RerunFacts) -> str | None:
    """The reason the facts alone refuse a run that is not the task's own, None when they refuse nothing."""
    unnamed = facts.event is None or facts.branch is None
    checks = (
        (facts.fork, FORK),
        (facts.event in RELEASE_EVENTS, RELEASE_EVENT),
        (unnamed or (facts.event != origin.PUSH and facts.workflow is None), UNKNOWN),
    )
    return next((reason for held, reason in checks if held), None)


def _by_place(connection: Connection, facts: RerunFacts, branch: str, *, org: object) -> str | None:
    """The reason the branch, the workflow file or the repository refuses the run, None when none does."""
    if catalog.denied(branch) or releasebranches.held(connection, org, branch):
        return RELEASE_BRANCH
    if facts.event != origin.PUSH and catalog.denied(facts.workflow or ""):
        return RELEASE_WORKFLOW
    return None if pullpage.coordinated(connection, org, facts.repo) is None else COORDINATED


def decide(connection: Connection, operation_type: str, facts: RerunFacts | None, *, org: object) -> str | None:
    """The reason of the refusal of check H4d (module docstring), None when the registration passes it."""
    if operation_type != TYPE or facts is None:
        return None
    heavy = catalog.heavy(facts.repo, facts.workflow)
    if heavy or facts.own:
        return HEAVY_WORKFLOW if heavy else None
    reason = _by_facts(facts)
    if reason is not None or facts.event is None or facts.branch is None:
        return reason or UNKNOWN
    reason = _by_place(connection, facts, facts.branch, org=org)
    if reason is not None:
        return reason
    kind = origin.kind(connection, repo=facts.repo, run_id=facts.run_id, event=facts.event, branch=facts.branch)
    if kind == origin.BRANCH:
        return None
    return TAG if kind == origin.TAG else UNKNOWN


def answered(reason: str | None, decision: tuple[str, str | None], *, features: Container[str]) -> dict[str, Any]:
    """The field of the answer of `decision` (its state and error code): `{"rerun_target": {"refused": <reason>}}` of a
    refusal by H4d, empty for every other one, without a reason and for a reason the device, which announced
    `features`, does not read (module docstring)."""
    if reason is None or decision != ("rejected", CODE):
        return {}
    return {} if reason == HEAVY_WORKFLOW and RERUN_HEAVY not in features else {FIELD: {"refused": reason}}


def replayed(
    connection: Connection,
    operation_type: str,
    facts: RerunFacts | None,
    decision: tuple[str, str | None],
    *,
    org: object,
    features: Container[str],
) -> dict[str, Any]:
    """`answered` for a repeated registration, whose reason is decided again (module docstring)."""
    if decision != ("rejected", CODE):
        return {}
    return answered(decide(connection, operation_type, facts, org=org), decision, features=features)
