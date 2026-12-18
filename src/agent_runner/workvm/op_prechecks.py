"""Pre-checks of this area's operation types (`<area>/op_prechecks.py:PRECHECKS`; ADR-041, ADR-552, ADR-655, ADR-1695).

- `test.run`: a command that reaches GitHub directly as the hub's rule names it is refused `params_invalid` before any
  work VM is obtained: only the hub talks to GitHub (`github_rule`, ADR-1695). A run for a public repository is refused
  `repo_not_allowed`: its tests run on GitHub Actions (`public_ci`). A full suite (`agent a38 run`, `agent a38 job`)
  before the defect-free Review 1 comment of its head is refused `params_invalid` (`full_suite`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.orgs.db import session as store_session
from agent_runner.workvm import full_suite, github_rule, public_ci
from agent_runner.workvm.manager import WORKSPACE


def _desired(context: Any) -> Mapping[str, object] | None:
    """The desired state of the last reconcile (`SessionEnv.desired`); None before the first one."""
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the session service imports this area

    service = running_service(context)
    return None if service is None else service.env.desired


def _hub_only(context: Any, command: str) -> None:
    """The refusal of a direct GitHub access of the command (`github_rule.refusal`); a rule in a form the runner cannot
    apply refuses the run `unavailable` (`github_rule.MISSING`), never without the check."""
    try:
        rule = github_rule.of(_desired(context))
    except github_rule.RuleMissing:
        raise CheckFailed("unavailable", message=github_rule.MISSING) from None
    refused = github_rule.refusal(command, rule)
    if refused is not None:
        raise CheckFailed("params_invalid", message=refused)


async def run_check(request: PrecheckRequest) -> PrecheckResult:
    command = str(request.params["command"])
    cwd = str(request.params.get("cwd", WORKSPACE))
    _hub_only(request.context, command)
    async with store_session(request.context.pool) as conn:
        refused = await public_ci.refusal(conn, request.operation.task_id, command, cwd)
        if refused is not None:
            raise CheckFailed("repo_not_allowed", message=refused)
        held = await full_suite.refusal(conn, request.operation.task_id, command, cwd)
    if held is not None:
        raise CheckFailed("params_invalid", message=held)
    return PrecheckResult()


PRECHECKS: dict[str, Callable[..., Any]] = {"test.run": run_check}
