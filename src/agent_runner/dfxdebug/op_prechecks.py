"""Pre-check of `dfx.debug` (`<area>/op_prechecks.py:PRECHECKS`; ADR-110 sections 3 and 6).

A query is rejected before it is registered as accepted - nothing reaches the DFX API - when

- its task owner is not known or did not release a debug sign-in to the session's workgroup (`access.signin_for`:
  `rights_denied`, `not_found`, `hub_unreachable`; who started the turn plays no part, KONZEPT E-71 point 3A); the
  executor checks again (the release may end in between);
- the owner's earlier queries already reach the bound of queries at once or per minute (`limits.check`:
  `limit_exceeded`). The pre-check runs for every request of the type, so the bound holds for the tool `dfx_debug`
  and for `request_operation` alike.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.dfxdebug import access, limits
from agent_runner.operations.extensions import PrecheckRequest, PrecheckResult


async def debug_check(request: PrecheckRequest) -> PrecheckResult:
    await access.signin_for(request.context, request.operation, request.session)
    await limits.check(request.context, request.operation, request.session)
    return PrecheckResult()


PRECHECKS: dict[str, Callable[..., Any]] = {"dfx.debug": debug_check}
