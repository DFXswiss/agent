"""The working mode `coordinator` as the chosen default of `task create` (ADR-1417, addendum "The chosen default",
contracts/changes/COORDINATOR-DEFAULT.md).

While the hub has `coordinator_default` on (`features` of its signed `GET /v1/config`), `task create` names the mode
`coordinator` with the task unless the person gives `--no-coordinator`: the person's own command chooses it, and the
answer names it among the task's modes (`tasks.task_create`), as the web client's field "Working modes" shows it ticked.
The hub switches it on as that person's choice (way `tool`, ADR-098 sections 2 and 3); nothing is chosen for a person
by the hub. While the switch is off, or the hub is older than it, only the modes given are named.

Every `task create` without `--no-coordinator` reads the switch first, also while it is off: one more request to the
hub. A failed read never fails the creation: the task is created with the modes given, without the default, and the
answer says so (`warning` `coordinator_default_unread` with the read's error code, and one line on stderr, `UNREAD`).

The default never makes a `task create` fail that succeeds without it (`optional`): an agent that acts as a platform
session - a main orchestrator made from a session, ADR-082 section 6 - may not choose a mode, and the hub refuses the
whole creation with `mode_needs_instruction` (`agent_hub.modes.choice.person_choice`); only the hub knows whether an
agent's pairing belongs to a session (the user's hosted orchestrator, which runs in a session too, may choose). A
`coordinator` only the default named is passed to `tasks.task_create` as its `optional_mode`: on that refusal the same
request - its task ID, its sealed events and its files, sealed, uploaded and committed once before it - is sent once
more without it; the refused request created no task. A `coordinator` the person named is the person's own and stays
refused.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any

from agent_platform import work
from agent_platform.account import Account
from agent_platform.errors import PlatformError

FEATURE = "coordinator_default"
MODE = "coordinator"
WARNING = "coordinator_default_unread"
UNREAD = (
    "agent-platform: the hub's switch coordinator_default could not be read ({code});"
    " the task is created without the default coordinator"
)
"""The line on stderr when the switch could not be read (module docstring)."""


@dataclass(frozen=True)
class Named:
    """The modes `task create` names, and the error code of a failed read of the switch (None: it was read, or not
    asked because the person declined the default)."""

    modes: list[str] | None
    unread: str | None = None


def enabled(account: Account) -> bool:
    """Whether the hub has the coordinator as the chosen default switched on (module docstring); a failed read raises
    its `PlatformError`."""
    features = account.call("GET", work.CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


def with_coordinator(account: Account, modes: list[str] | None, declined: bool) -> Named:
    """The modes of `task create` with `coordinator` added once while the switch is on and the person did not decline
    it (`--no-coordinator`, which asks the hub nothing); a failed read of the switch names only the modes given, with
    its error code (module docstring)."""
    if declined:
        return Named(modes)
    try:
        on = enabled(account)
    except PlatformError as error:
        refused = error.fields.get("hub_error")  # the hub's code where it answered, else the tool's own
        return Named(modes, str(refused) if isinstance(refused, str) else error.code)
    if not on:
        return Named(modes)
    chosen = list(modes or [])
    return Named(chosen if MODE in chosen else [*chosen, MODE])


def warned(created: dict[str, Any], named: Named) -> dict[str, Any]:
    """The answer of `task create` with the warning of a switch that could not be read, and its line on stderr (module
    docstring); unchanged otherwise."""
    if named.unread is None:
        return created
    print(UNREAD.format(code=named.unread), file=sys.stderr)
    return {**created, "warning": {"code": WARNING, "read_error": named.unread}}


def optional(given: list[str] | None, named: list[str] | None) -> str | None:
    """The mode only the default named (`coordinator` in `named`, not among the modes the person `given`), which the
    creation may drop on the hub's refusal for an agent that acts as a session (module docstring); else None."""
    return MODE if MODE in (named or []) and MODE not in (given or []) else None
