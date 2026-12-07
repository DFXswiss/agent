"""Pre-checks of this area's operation types (`<area>/op_prechecks.py:PRECHECKS`; ADR-041, ADR-552, ADR-655).

- `test.run`: a run for a public repository is refused `repo_not_allowed` before any work VM is obtained: its tests
  run on GitHub Actions (`public_ci`). A full suite (`agent a38 run`, `agent a38 job`) before the defect-free Review 1
  comment of its head is refused `params_invalid` (`full_suite`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.orgs.db import session as store_session
from agent_runner.workvm import full_suite, public_ci
from agent_runner.workvm.manager import WORKSPACE


async def run_check(request: PrecheckRequest) -> PrecheckResult:
    command = str(request.params["command"])
    cwd = str(request.params.get("cwd", WORKSPACE))
    async with store_session(request.context.pool) as conn:
        refused = await public_ci.refusal(conn, request.operation.task_id, command, cwd)
        if refused is not None:
            raise CheckFailed("repo_not_allowed", message=refused)
        held = await full_suite.refusal(conn, request.operation.task_id, command, cwd)
    if held is not None:
        raise CheckFailed("params_invalid", message=held)
    return PrecheckResult()


PRECHECKS: dict[str, Callable[..., Any]] = {"test.run": run_check}
