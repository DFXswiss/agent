"""Pre-check of `loki.query` (`<area>/op_prechecks.py:PRECHECKS`; ADR-775 section 3).

A query is rejected before it is registered as accepted - nothing reaches the hub's log store path - when the session
or another running session of its task does not run on an own access of a permitted provider family (`access.check`:
`rights_denied`). The
executor checks again (the model may change in between), and the hub checks the release of the workgroup, the same
model rule over its own records and the bounds before it queries.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.loki import access
from agent_runner.operations.extensions import PrecheckRequest, PrecheckResult


async def loki_check(request: PrecheckRequest) -> PrecheckResult:
    await access.check(request.context, request.session)
    return PrecheckResult()


PRECHECKS: dict[str, Callable[..., Any]] = {"loki.query": loki_check}
