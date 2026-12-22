"""The working mode `coordinator` as the chosen default of `task create` (ADR-1417, addendum "The chosen default",
contracts/changes/COORDINATOR-DEFAULT.md).

While the hub has `coordinator_default` on (`features` of its signed `GET /v1/config`), `task create` names the mode
`coordinator` with the task unless the person gives `--no-coordinator`: the person's own command chooses it, and the
answer names it among the task's modes (`tasks.task_create`), as the web client's field "Working modes" shows it ticked.
The hub switches it on as that person's choice (way `tool`, ADR-098 sections 2 and 3); nothing is chosen for a person
by the hub. While the switch is off, or the hub is older than it, only the modes given are named. A failure of the
request stays what it is (an unreachable hub is not a switched-off one).

The default never makes a `task create` fail that succeeds without it (`create`): an agent that acts as a platform
session - a main orchestrator made from a session, ADR-082 section 6 - may not choose a mode, and the hub refuses the
whole creation with `mode_needs_instruction` (`agent_hub.modes.choice.person_choice`); only the hub knows whether an
agent's pairing belongs to a session (the user's hosted orchestrator, which runs in a session too, may choose). On that
refusal of a creation whose `coordinator` only the default named, the task is created once more with the modes given;
the refused request created nothing. A `coordinator` the person named is the person's own and stays refused.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_platform import work
from agent_platform.account import Account
from agent_platform.errors import PlatformError

FEATURE = "coordinator_default"
MODE = "coordinator"
REFUSED = "mode_needs_instruction"
"""The hub's refusal of a mode chosen by an agent that acts as a platform session (ADR-098 section 3)."""


def enabled(account: Account) -> bool:
    """Whether the hub has the coordinator as the chosen default switched on (module docstring)."""
    features = account.call("GET", work.CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


def with_coordinator(account: Account, modes: list[str] | None, declined: bool) -> list[str] | None:
    """The modes of `task create` with `coordinator` added once while the switch is on and the person did not decline
    it (`--no-coordinator`, which asks the hub nothing)."""
    if declined or not enabled(account):
        return modes
    chosen = list(modes or [])
    return chosen if MODE in chosen else [*chosen, MODE]


def create(
    account: Account,
    modes: list[str] | None,
    declined: bool,
    attempt: Callable[[list[str] | None], dict[str, Any]],
) -> dict[str, Any]:
    """`attempt` (the creation with the modes it is given) with the default's modes; on the hub's refusal of a mode
    for an agent that acts as a session, once more with `modes` alone when only the default named `coordinator`
    (module docstring)."""
    named = with_coordinator(account, modes, declined)
    try:
        return attempt(named)
    except PlatformError as error:
        if named == modes or error.fields.get("hub_error") != REFUSED:
            raise
    return attempt(modes)
