"""Pre-checks of `cloudflare.pages_deploy` and `cloudflare.pages_rollback` (`<area>/op_prechecks.py:PRECHECKS`;
ADR-524 section 3).

A deployment or rollback is rejected before it is registered as accepted - nothing reaches Cloudflare and no file
leaves the work VM - when the task owner did not release a Cloudflare Pages token to the session's workgroup, the
project is not on the owner's list, or the task owner is not known (`access.token_for`; who started the turn plays
no part, ADR-636:
`rights_denied`, `not_found`, `hub_unreachable`). The executor checks again: the release may end in between.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.cfpages import access
from agent_runner.operations.extensions import PrecheckRequest, PrecheckResult


async def pages_check(request: PrecheckRequest) -> PrecheckResult:
    await access.token_for(request.context, request.operation, request.session, str(request.params["project"]))
    return PrecheckResult()


PRECHECKS: dict[str, Callable[..., Any]] = {
    "cloudflare.pages_deploy": pages_check,
    "cloudflare.pages_rollback": pages_check,
}
