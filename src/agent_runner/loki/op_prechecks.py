"""Pre-check of `loki.query` (`<area>/op_prechecks.py:PRECHECKS`; ADR-440 sections 3 and 5).

A query is rejected before it is registered as accepted - nothing reaches the log store - when

- the session does not run on an Anthropic model, its task owner did not release a Loki login to the session's
  workgroup, or someone else than the task owner instructed the turn (`access.login_for`: `rights_denied`,
  `not_found`, `hub_unreachable`); the executor checks again (the release or the model may change in between);
- the owner's earlier queries already reach the bound of queries at once or per minute (`limits.check`:
  `limit_exceeded`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.loki import access, limits
from agent_runner.operations.extensions import PrecheckRequest, PrecheckResult


async def loki_check(request: PrecheckRequest) -> PrecheckResult:
    await access.login_for(request.context, request.operation, request.session)
    await limits.check(request.context, request.operation, request.session)
    return PrecheckResult()


PRECHECKS: dict[str, Callable[..., Any]] = {"loki.query": loki_check}
