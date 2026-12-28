"""Whether a session's `github.rerun` may run: the hub's decision (ADR-3800; rule E-76, ADR-820; check H4d of
`agent_hub.operations.register`).

A session re-runs the runs of its own task's pull requests, and, in a repository the hub does not coordinate, a run of
any branch of the repository itself (rule E-102: the platform is never stricter than GitHub), but no release to
production, which the platform leaves to a person. The hub never sees the parameters of an operation and does not read
GitHub here, so it decides on the facts the registering device read at GitHub and names in the registration
(`rerun_target`, `contracts/api/device-operations.request.json`): the repository, whether the run belongs to a pull
request of the task (`own`, as `agent_runner.github.actions.rerun_check` finds it), whether its head is in another
repository (`fork`), the event, the head branch, whether a tag of that name exists (`tag`: true, false when only a
branch has the name, null when the device could not tell) and the workflow's file. The device refuses nothing by them.
`decide`, in this order:

- registered without `rerun_target`: it passes; a runner before ADR-3800 refuses every run but the task's own itself;
- `own`: it passes;
- `fork`: refused `fork`;
- the event `release`, `deployment` or `deployment_status` (`RELEASE_EVENTS`): refused `release_event`;
- a tag of the name of the head branch exists: refused `tag`;
- the event, the branch or `tag` is null, or the workflow file of a run of any event but `push`: refused `unknown`
  (fail closed);
- the branch is `main`, `master` or `staging` in any case (`RELEASE_BRANCHES`), or its name holds a word of the hard
  deny (`workflowruns.catalog.denied`: `production`, `prod`, `release/1.2`): refused `release_branch`;
- a run of any event but `push` whose workflow file the hard deny holds: refused `release_workflow`. The branch of such
  a run does not tell what it releases: of a `workflow_run`, a `schedule` or a `repository_dispatch` run GitHub names
  the default branch or the one of the run that triggered it. A push run is judged by its branch alone;
- a listed, coordinated repository of the task's organization: refused `coordinated`, because the hub gives the one
  heavy slot of each branch and the order of the runs there;
- everything else passes, and GitHub judges the run.

A refusal is `rejected` with `CODE` before anything is forwarded, and answers its reason (`rerun_target: {refused}`,
`refused_field`), whose sentence the session reads (`agent_runner.github.rerun_facts`). A repetition decides again from
the same facts; when they would pass now (the repository left the hub's list in between) it names no reason, and the
stored refusal stands. One probe of `hub.core_repo` (`pullpage.coordinated`), only for a run every other rule lets pass
(ADR-1191).
"""

from __future__ import annotations

from typing import Annotated, Any

import psycopg
from pydantic import Field, StringConstraints

from agent_hub.auth.fields import Strict
from agent_hub.operations import pullpage
from agent_hub.workflowruns import catalog

Connection = psycopg.Connection[Any]
TYPE = "github.rerun"
FIELD = "rerun_target"
"""The field of the registration and of a refusal's answer."""
CODE = "rights_denied"
RELEASE_EVENTS = frozenset({"release", "deployment", "deployment_status"})
RELEASE_BRANCHES = frozenset({"main", "master", "staging"})
PUSH = "push"
"""The one event whose run its branch alone judges, not the name of its workflow file."""
FORK = "fork"
RELEASE_EVENT = "release_event"
TAG = "tag"
UNKNOWN = "unknown"
RELEASE_BRANCH = "release_branch"
RELEASE_WORKFLOW = "release_workflow"
COORDINATED = "coordinated"
REASONS = (FORK, RELEASE_EVENT, TAG, UNKNOWN, RELEASE_BRANCH, RELEASE_WORKFLOW, COORDINATED)
"""Every reason of a refusal, in the order of the checks (`contracts/api/device-operations.response.json`)."""


class RerunFacts(Strict):
    """`rerun_target` of a registration (module docstring)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]
    own: bool
    fork: bool
    event: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,64}$")] | None
    branch: Annotated[str, Field(min_length=1, max_length=255)] | None
    tag: bool | None
    workflow: Annotated[str, Field(min_length=1, max_length=255)] | None


def _by_facts(facts: RerunFacts) -> str | None:
    """The reason the facts alone refuse a run that is not the task's own, None when they refuse nothing."""
    by_file = facts.event != PUSH
    branch = facts.branch or ""
    unnamed = facts.event is None or facts.branch is None or facts.tag is None
    checks = (
        (facts.fork, FORK),
        (facts.event in RELEASE_EVENTS, RELEASE_EVENT),
        (facts.tag is True, TAG),
        (unnamed or (by_file and facts.workflow is None), UNKNOWN),
        (branch.lower() in RELEASE_BRANCHES or catalog.denied(branch), RELEASE_BRANCH),
        (by_file and catalog.denied(facts.workflow or ""), RELEASE_WORKFLOW),
    )
    return next((reason for held, reason in checks if held), None)


def decide(connection: Connection, operation_type: str, facts: RerunFacts | None, *, org: object) -> str | None:
    """The reason of the refusal of check H4d (module docstring), None when the registration passes it."""
    if operation_type != TYPE or facts is None or facts.own:
        return None
    reason = _by_facts(facts)
    if reason is not None:
        return reason
    return None if pullpage.coordinated(connection, org, facts.repo) is None else COORDINATED


def refused_field(reason: str | None) -> dict[str, Any]:
    """The field of a refusal (`{"rerun_target": {"refused": <reason>}}`), empty without a reason."""
    return {} if reason is None else {FIELD: {"refused": reason}}


def replayed_refusal(
    connection: Connection,
    operation_type: str,
    facts: RerunFacts | None,
    decision: tuple[str, str | None],
    *,
    org: object,
) -> str | None:
    """The reason of a repeated registration that H4d refused (`rejected` with `CODE`), None for every other decision
    and when the facts would pass now (module docstring)."""
    return decide(connection, operation_type, facts, org=org) if decision == ("rejected", CODE) else None
