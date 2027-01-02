"""The hub's text rules at an accepted prompt and at the end of a successful turn, the same for both ways a main
session runs (pull request #2194): the first program's hooks (`control_routes/prompts.py` for an accepted prompt,
`control_routes/control.py` for `Stop`) and the piped programs' worker (`sessions.SessionManager._codex_turn`), which
accepts its prompt and ends its turn itself.

- `prompt_accepted`: an accepted prompt sets the scope of the session's last instruction of a person for the early-stop
  rule (`agent_guest.early_stop.note_prompt`); a prompt of the platform changes nothing.
- `turn_ended`: the final text of a successful turn of a main session, read against the moved-target rule
  (`agent_guest.moved_target`, ADR-1316 D-5) and, when that rule did not match, against the early-stop rule: the
  version of the moved-target rule the text matches, and the early stop it ends with (`{rule, cause}`). A failed or
  interrupted turn is no such turn end, and a subagent reports to its main agent: both get neither.
- `piped_turn_ended`: `turn_ended` on the piped programs' path, only for a session whose start carried the early-stop
  rule; without it (the switch `work_through` off, an older hub or runner) that path reads no final text, as before.
- `checked`: the version of the early-stop rule that was applied to the turn's end and found nothing (#4681), with the
  scope of the last instruction of a person (None while it is unknown), for both ways; none when the rule was not
  applied, whatever the reason.

Either rule that cannot be applied changes nothing about the prompt or the turn's end: the failure is written to the
control process's error output, and the turn ends as any other. Nothing of either text is kept or journaled; of an
instruction only the word of its scope is kept.
"""

from __future__ import annotations

import sys
import traceback
from collections.abc import Mapping
from typing import Any

from agent_guest import early_stop, moved_target


def subagent(meta: Mapping[str, Any]) -> bool:
    """Whether the session's meta names a subagent (`identity.depth` above 0)."""
    identity = meta.get("identity")
    depth = identity.get("depth") if isinstance(identity, Mapping) else None
    return type(depth) is int and depth > 0


def _failed(what: str) -> None:
    sys.stderr.write(f"agent-guest-control: {what} failed\n")
    traceback.print_exc(file=sys.stderr)


def prompt_accepted(
    context: Any, meta: Mapping[str, Any], session_id: str, prompt: str | None, speaker: str | None
) -> None:
    """The scope of an accepted prompt for the early-stop rule (module docstring); `prompt` normalised as the prompt
    registry stores it (`agent_guest.prompts.normalise`), `speaker` its sender line (None: text typed into the pane)."""
    try:
        early_stop.note_prompt(context, early_stop.rule_of(meta), session_id, prompt, speaker)
    except Exception:  # the prompt's decision never fails for the check
        _failed("early-stop scope")


def moved(meta: Mapping[str, Any], final_text: str | None) -> int | None:
    """The version of the hub's moved-target rule the final text of a main session's turn matches; None for a
    subagent, a session started without the rule, a turn without a final text or one that does not match."""
    if final_text is None or subagent(meta):
        return None
    try:
        return moved_target.matches(moved_target.rule_of(meta), final_text)
    except Exception:  # the end of the turn never fails for the check
        _failed("moved-target check")
        return None


def early(context: Any, meta: Mapping[str, Any], session_id: str, final_text: str | None) -> dict[str, Any] | None:
    """The early stop the final text of a main session's turn ends with, `{rule, cause}`; None for a subagent, a
    session started without the rule, a turn without a final text, one whose last instruction of a person asked only
    for an answer, a plan or a stop, or one that ends no early stop."""
    if final_text is None or subagent(meta):
        return None
    try:
        return early_stop.matched(context, early_stop.rule_of(meta), session_id, final_text)
    except Exception:  # the end of the turn never fails for the check
        _failed("early-stop check")
        return None


def turn_ended(
    context: Any, meta: Mapping[str, Any], session_id: str, final_text: str | None
) -> tuple[int | None, dict[str, Any] | None]:
    """`(moved_target, early_stop)` of the end of a successful turn (module docstring): a turn end the moved-target
    rule matched gets that answer alone (ADR-497); only another one can be an early stop."""
    matched = moved(meta, final_text)
    return matched, (early(context, meta, session_id, final_text) if matched is None else None)


def piped_turn_ended(
    context: Any, meta: Mapping[str, Any], session_id: str, final_text: str | None
) -> tuple[int | None, dict[str, Any] | None]:
    """`turn_ended` for the piped programs' worker, only for a session whose start carried the hub's early-stop rule
    (the switch `work_through` on, a hub, runner and guest with #2194): before #2194 the worker read no final text, so
    with the switch off, an older hub or an older runner its turn ends stay exactly as they were - also no answer of
    the moved-target rule, which has no switch of its own. The first program's hooks read the moved-target rule as
    before, whatever the switch."""
    if early_stop.rule_of(meta) is None:
        return None, None
    return turn_ended(context, meta, session_id, final_text)


def checked(
    context: Any,
    meta: Mapping[str, Any],
    session_id: str,
    final_text: str | None,
    found: tuple[int | None, dict[str, Any] | None],
) -> tuple[int, str | None] | None:
    """The version of the early-stop rule that was applied to the end of this successful turn and found nothing, and
    the scope it was read with (module docstring). None when either rule matched (`found`, the answer of
    `turn_ended`), for a subagent, and whenever the rule was not applied (`agent_guest.early_stop.applied`): the hub
    then counts the turn as not checked."""
    if final_text is None or found != (None, None) or subagent(meta):
        return None
    try:
        return early_stop.applied(context, early_stop.rule_of(meta), session_id, final_text)
    except Exception:  # the end of the turn never fails for the check
        _failed("early-stop proof")
        return None
