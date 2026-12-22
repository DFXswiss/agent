"""The working mode `coordinator` as the chosen default of `task create` (ADR-1417, addendum "The chosen default",
contracts/changes/COORDINATOR-DEFAULT.md).

While the hub has `coordinator_default` on (`features` of its signed `GET /v1/config`), `task create` names the mode
`coordinator` with the task unless the person gives `--no-coordinator`: the person's own command chooses it, and the
answer names it among the task's modes (`tasks.task_create`), as the web client's field "Working modes" shows it ticked.
The hub switches it on as that person's choice (way `tool`, ADR-098 sections 2 and 3); nothing is chosen for a person
by the hub. While the switch is off, or the hub is older than it, only the modes given are named. A failure of the
request stays what it is (an unreachable hub is not a switched-off one).
"""

from __future__ import annotations

from agent_platform import work
from agent_platform.account import Account

FEATURE = "coordinator_default"
MODE = "coordinator"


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
