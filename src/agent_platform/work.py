"""Work management in the agent tool (ADR-906; work package WM-01): the shared refusal of a hub that has the function
switched off.

The hub is the switch (ADR-906 section 11): the versioned file of the hub names per environment whether work
management is on, and the tool holds no switch of its own (KONZEPT E-50). While it is off the hub has no route of work
management: every path of the feature is `404 not_found`, whatever its method and its query parameters - exactly the
answer of an older hub that does not have the route yet - and the tool reports it the way it reports such a hub
(ADR-455 section 9): the command ends as `hub_refused` with `reason` `work_management_off`, whose next step says the
sentence.

The hub's answer is the tool's source, not `features` of `GET /v1/config`: that route is anonymous, and a tool that
runs inside a platform session has no anonymous request at all (`agent_platform.hub`, `not_in_session`); outside a
session the tool can read it (as the pairing does), but the hub does not sign an answer to an unsigned request, so the
tool would act on a value it cannot verify, while the `404` of a signed request is signed by the pinned hub key.

Every command of work management reaches the routes of the feature through `call`. A `404` there also is the hub's
answer for an object the user cannot read, so a command that names an object reads it first through a route that
exists whatever the switch says (a task with `sessions.task_row`, as the link commands do, `agent_platform.tasklinks`),
and then a `404` of the feature's route can only mean that the hub does not serve the feature.
"""

from __future__ import annotations

from typing import Any

from agent_platform.account import Account
from agent_platform.errors import PlatformError

REASON = "work_management_off"
NOT_FOUND = "not_found"


def switched_off() -> PlatformError:
    """The refusal every command of work management ends with on a hub that does not serve the feature."""
    return PlatformError("hub_refused", reason=REASON)


def missing_route(error: PlatformError) -> bool:
    """Whether a refusal is the hub's `404 not_found`: the answer of a route of a feature that is switched off."""
    return error.code == "hub_refused" and error.fields.get("hub_error") == NOT_FOUND


def call(account: Account, method: str, path: str, body: object | None = None) -> dict[str, Any]:
    """`Account.call` on a route of work management (`path` with its query, if any): the hub's `404` becomes the
    refusal `switched_off`; every other failure stays what it is."""
    try:
        return account.call(method, path, body)
    except PlatformError as error:
        if missing_route(error):
            raise switched_off() from None
        raise
