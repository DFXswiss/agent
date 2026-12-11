"""Work management in the agent tool (ADR-906; work package WM-01): the switch of the hub and the shared refusal of
a hub that has the function switched off.

The hub is the switch (ADR-906 section 11): the versioned file of the hub names per environment whether work
management is on, and `GET /v1/config` publishes the result as `features {work_management}`. The tool holds no switch
of its own (KONZEPT E-50) and learns it the way the web client does, from the hub's configuration: with its signed
request, whose answer the pinned hub key signs - outside a platform session over the network and inside one through
the session's relay, which forwards every `GET`.

A command of work management asks once per run, before its first request to a route of the feature (`command` wraps
its work, as `Account.reading` wraps a reading command; `require` is the question itself). While the hub says off -
or says nothing, as a hub from before the switch does - the command ends as `hub_refused` with `reason`
`work_management_off`, whose next step says the sentence, and no request reaches a route of the feature. While the hub
says on, the command runs, and every answer of the hub means what it says: a `404 not_found` is an object that does
not exist or that the user cannot read, never the switch.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_platform.account import Account
from agent_platform.errors import PlatformError

REASON = "work_management_off"
FEATURE = "work_management"
CONFIG = "/v1/config"
Work = Callable[[Account, Any, Any], dict[str, Any]]


def switched_off() -> PlatformError:
    """The refusal every command of work management ends with on a hub that does not serve the feature."""
    return PlatformError("hub_refused", reason=REASON)


def enabled(account: Account) -> bool:
    """Whether the hub has work management switched on: `features.work_management` of its signed `GET /v1/config`
    is true. Anything else is off - false, an answer without `features` (a hub from before the switch) or another
    value. A failure of the request stays what it is (an unreachable hub is not a switched-off one)."""
    features = account.call("GET", CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


def require(account: Account) -> None:
    """Ends with `switched_off` unless the hub has work management on."""
    if not enabled(account):
        raise switched_off()


def command(work: Work) -> Work:
    """A command's work (`commands.Work`) of work management: the hub is asked once, before the work runs."""

    def run(account: Account, args: Any, context: Any) -> dict[str, Any]:
        require(account)
        return work(account, args, context)

    return run
