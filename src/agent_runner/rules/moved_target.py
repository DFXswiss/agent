"""The hub's moved-target rule on its way to the guests (ADR-497; ADR-1316 P9, decision D-5; ADR-820 D-820-5).

The runner checks no session's turn end itself any more (it did until P9b, `agent_runner.github.moved_target`). The
hub writes the text rule and decides every case; the runner only carries:

- the rule to the guests: the device state names the rule's version (`moved_target_rule_version`); when it differs from
  the one held, the sessions step fetches the rule once (`GET /v1/device/moved-target-rule`, `take`) and holds it in
  memory. A rule that cannot be fetched or that does not have the form of the guest's contract is not held - the
  device logs it (`runner.rules moved_target_unusable`) and fetches again with the next device state; there is no rule
  of the device's own;
- the rule with the start of every main session of a guest that applies it (`amend`, `guest_features.MOVED_TARGET_RULE`;
  also a resumed one, whose guest keeps the rule of its newest start); a subagent gets none, an older guest neither (its
  contract is closed);
- the guest's match back as the outbox audit `session.target_moved` (`agent_runner.sessions.journal.target_moved`) and
  the hub's answer to the session as a notice of the kind `moved_target` (`agent_runner.notices.delivery`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_guest import moved_target as guest_rule
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents.guest_features import MOVED_TARGET_RULE, current_guest
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/moved-target-rule"
FIELD = "moved_target_rule_version"
"""The field of the device state that names the version of the hub's rule."""
_HELD: list[dict[str, Any] | None] = [None]
"""The rule last fetched, None before the first or after one that could not be used."""


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.rules {text}\n")
    context.log.flush()


def held() -> dict[str, Any] | None:
    """The rule this device holds (module docstring)."""
    return _HELD[0]


def forget() -> None:
    """Back to no rule (tests, a restart)."""
    _HELD[0] = None


async def take(context: Any, desired: Mapping[str, Any] | None) -> None:
    """Fetch the hub's rule when the device state `desired` names another version than the one held (module
    docstring); a state without the field (a hub before P9b) holds no rule."""
    if desired is None:
        return
    wanted = desired.get(FIELD)
    if type(wanted) is not int:
        _HELD[0] = None
        return
    current = _HELD[0]
    if current is not None and current.get("version") == wanted:
        return
    sync = runtime(context)
    if sync is None:
        return
    try:
        answer = await sync.client.request("GET", TARGET)
    except (HubRefusal, HubTransportError) as failed:
        _HELD[0] = None
        _line(context, f"moved_target_unusable reason={type(failed).__name__}")
        return
    usable = guest_rule.compiled(answer)
    if usable is None or usable.version != wanted or not isinstance(answer, dict):
        _HELD[0] = None
        _line(context, f"moved_target_unusable reason=form version={wanted}")
        return
    _HELD[0] = answer
    _line(context, f"moved_target_rule version={wanted}")


async def amend(context: Any, session: LocalSession, request: dict[str, Any]) -> None:
    """The held rule with the start of a main session whose guest applies it (module docstring)."""
    rule = _HELD[0]
    if rule is None or session.depth != 0:
        return
    if await current_guest(context.pool, session.vm_id, MOVED_TARGET_RULE):
        request[guest_rule.FIELD] = rule
