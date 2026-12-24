"""Pre-checks of this area's operation types (`<area>/op_prechecks.py:PRECHECKS`; ADR-041, ADR-655).

- `test.run`: a full suite (`agent a38 run`, `agent a38 job`) before the defect-free Review 1 comment of its head is
  refused `params_invalid` before any work VM is obtained (`full_suite`); while the review records decide, Review 1
  is the hub's record of the head (`review_records.read`).
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from agent_runner.github import review_records
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.orgs.db import session as store_session
from agent_runner.workvm import full_suite
from agent_runner.workvm.manager import WORKSPACE


async def run_check(request: PrecheckRequest) -> PrecheckResult:
    command = str(request.params["command"])
    cwd = str(request.params.get("cwd", WORKSPACE))
    reviews = functools.partial(review_records.read, request.context)  # pull request records, `records_decide`
    async with store_session(request.context.pool) as conn:
        held = await full_suite.refusal(conn, request.operation.task_id, command, cwd, reviews=reviews)
    if held is not None:
        raise CheckFailed("params_invalid", message=held)
    return PrecheckResult()


PRECHECKS: dict[str, Callable[..., Any]] = {"test.run": run_check}
