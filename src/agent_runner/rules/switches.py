"""The hub's switches of the review records on their way to the session rules (docs/platform/pull-request-records.md,
"The one activation").

The session rules (`images/harness/RULES.md`) state the record of a review, the classes of finding, the to-do list of a
task and the end of the review comments by the hub's switches `pull_records`, `finding_classes`, `task_todos` and
`records_decide`: while a switch is off a session reads exactly the rules before it, while it is on the rules of the
switch (`agent_guest.harness.switched`). Turning them on stays a change of `src/agent_hub/features.json` alone.

- `take(desired)`: the device state names each switch as a boolean of its `limits`
  (`agent_hub.operations.device_state`); the runner keeps those that are exactly true with every device state it fetches
  (`agent_runner.reconcile.state.fetch_state`). Absent (an older hub), false or any other value is off; before the
  first device state, as after a restart, every switch is off.
- `amend`: the start of every session whose guest has the change `RECORDS-RULES` names the switches that are on in
  `harness.rule_switches` (a main session, a subagent and a resumed one alike; a resumed conversation keeps the system
  prompt of its first start, `agent_guest.harness`). With no switch on the field stays absent, so the request is the one
  before this change. An older guest gets no field (its contract is closed) and keeps the rules of its own image, which
  have no blocks: the rules before the records.
- `pull_records_all_repositories` (the records outside the core repositories, docs/platform/pull-request-records.md,
  "Light checks, Ready and the prompts outside the core repositories") goes only to a guest that also has the change
  `RECORDS-ALL-RULES`; a guest with `RECORDS-RULES` alone gets the other switches without it, and none when it was the
  only one on.
- `hub_self_merge` (the hub marks a finished pull request ready and merges it by itself, docs/pull-request-lifecycle.md,
  "The hub merges by itself") goes the same way only to a guest that also has the change `SELF-MERGE-RULES`.
- `pull_records_outside_hub` (the hub's own light checks, Ready and merge outside the core repositories,
  docs/platform/pull-request-records.md, "The hub acts outside the core repositories") goes the same way only to a guest
  that also has the change `OUTSIDE-HUB-RULES`; a guest without it keeps the rules of a person's Ready and merge there.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_guest.harness import RULE_SWITCHES
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents.guest_features import (
    OUTSIDE_HUB_RULES,
    RECORDS_ALL_RULES,
    RECORDS_RULES,
    SELF_MERGE_RULES,
    current_guest,
)

FIELD = "rule_switches"
"""The field of the request's `harness` (`contracts/guest/sessions-create.request.json`)."""
ALL = "pull_records_all_repositories"
"""The switch of the records outside the core repositories, which a guest with `RECORDS_RULES` alone refuses (its enum
is closed): sent only to a guest with `RECORDS_ALL_RULES` (`amend`), left out for any other."""
SELF_MERGE = "hub_self_merge"
"""The switch of the hub's own merge (docs/pull-request-lifecycle.md, "The hub merges by itself"), which a guest
without `SELF_MERGE_RULES` refuses (its enum is closed): sent only to a guest with that change (`amend`)."""
OUTSIDE_HUB = "pull_records_outside_hub"
"""The switch of the hub's own light checks, Ready and merge outside the core repositories, which a guest without
`OUTSIDE_HUB_RULES` refuses (its enum is closed): sent only to a guest with that change (`amend`)."""
_HELD: list[frozenset[str]] = [frozenset()]
"""The switches of the newest device state that are on (`take`)."""


def on(desired: Mapping[str, Any] | None) -> frozenset[str]:
    """The switches of `RULE_SWITCHES` that the device state `desired` names exactly true in its `limits`."""
    found = desired.get("limits") if isinstance(desired, Mapping) else None
    if not isinstance(found, Mapping):
        return frozenset()
    return frozenset(name for name in RULE_SWITCHES if found.get(name) is True)


def take(desired: Mapping[str, Any] | None) -> None:
    """Keep the switches of the device state `desired` (None: no state, nothing changes)."""
    if desired is not None:
        _HELD[0] = on(desired)


def held() -> frozenset[str]:
    """The switches of the newest device state that are on (`take`)."""
    return _HELD[0]


def forget() -> None:
    """Back to every switch off (tests, a restart)."""
    _HELD[0] = frozenset()


async def amend(context: Any, session: LocalSession, request: dict[str, Any]) -> None:
    """The switches that are on, with the start of a session whose guest renders them (module docstring); `ALL` only to
    a guest with the change RECORDS-ALL-RULES."""
    switches = _HELD[0]
    if not switches or not await current_guest(context.pool, session.vm_id, RECORDS_RULES):
        return
    for name, change in ((ALL, RECORDS_ALL_RULES), (SELF_MERGE, SELF_MERGE_RULES), (OUTSIDE_HUB, OUTSIDE_HUB_RULES)):
        if name in switches and not await current_guest(context.pool, session.vm_id, change):
            switches = switches - {name}
    if switches:
        request["harness"][FIELD] = sorted(switches)
