"""The hub's early-stop rule on its way to the guests (pull request #2194; the pattern of `agent_runner.rules.
moved_target`, ADR-1316 D-5).

The hub writes the text rule and decides every case (`agent_hub.earlystop`); the runner only carries:

- the rule to the guests: the device state names the rule's version (`early_stop_rule_version`, only while the hub's
  switch `work_through` is on); when it differs from the one held, the sessions step fetches the rule once
  (`GET /v1/device/early-stop-rule`, `take`) and holds it in memory. A device state without the field - an older hub,
  or the switch off - holds no rule, so no session gets one from then on. A rule that cannot be fetched or that does
  not have the form of the guest's contract is not held - the device logs it (`runner.rules early_stop_unusable`) and
  fetches again with the next device state; there is no rule of the device's own;
- the rule with the start of every main session of a guest that applies it (`amend`, `guest_features.EARLY_STOP_RULE`;
  also a resumed one, whose guest keeps the rule of its newest start); a subagent gets none - it reports to its main
  agent -, an older guest neither (its contract is closed);
- the guest's early stop back as the outbox audit `session.stopped_early` (`agent_runner.sessions.journal.
  stopped_early`) and the hub's continuation to the session as a notice of the kind `early_stop`
  (`agent_runner.notices.delivery`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_guest import early_stop as guest_rule
from agent_runner.orgs.db import session as store_session
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents.guest_features import CONTINUATION_TURN, EARLY_STOP_RULE, current_guest
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/early-stop-rule"
FIELD = "early_stop_rule_version"
"""The field of the device state that names the version of the hub's rule."""
TURNS = "accepted_turns"
"""The field of the start of a main session with the runner's count of its accepted prompts
(`agent_guest.prompts.TURNS`, guest change `WORK-THROUGH-HANDOVER`, #2335)."""
_HELD: list[dict[str, Any] | None] = [None]
"""The rule last fetched, None before the first, after one that could not be used or while the hub names none."""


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
    docstring); a state without the field holds no rule."""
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
        _line(context, f"early_stop_unusable reason={type(failed).__name__}")
        return
    usable = guest_rule.compiled(answer)
    if usable is None or usable.version != wanted or not isinstance(answer, dict):
        _HELD[0] = None
        _line(context, f"early_stop_unusable reason=form version={wanted}")
        return
    _HELD[0] = answer
    _line(context, f"early_stop_rule version={wanted}")


async def amend(context: Any, session: LocalSession, request: dict[str, Any]) -> None:
    """The held rule with the start of a main session whose guest applies it (module docstring), and with it to a guest
    of `CONTINUATION_TURN` the runner's count of the session's accepted prompts (`accepted_turns`, #2335): the count the
    guest's acceptance of a continuation is checked against (`notices.delivery.hand`). Only a session started with the
    rule reports early stops, so only such a start needs the count; the guest keeps counting from it across later
    starts of the same VM (`agent_guest.prompts.started`)."""
    rule = _HELD[0]
    if rule is None or session.depth != 0:
        return
    if not await current_guest(context.pool, session.vm_id, EARLY_STOP_RULE):
        return
    request[guest_rule.FIELD] = rule
    if await current_guest(context.pool, session.vm_id, CONTINUATION_TURN):
        async with store_session(context.pool) as conn:
            request[TURNS] = await records.turn_of(conn, session.id)
