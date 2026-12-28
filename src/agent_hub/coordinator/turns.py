"""The turn rules of a working mode whose next turn the hub gives (ADR-1417 addendum of 2026-12-21; E-76: the hub
decides, the device carries it out).

The coordinator's driver gives a pull request its next job when the session's turn on it has ended (`machine.decide`;
ADR-3486: other work holds only a hand-back), so every turn that starts only to wait can hold a job back. In the second
live test (task 01a2977e) the turn-end guard of ADR-497 answered a turn end at 07:36Z and the end of `subagent.stop`
woke the session at 07:43Z, each a turn that held a job back. The hub therefore sends, with the mode's entry of the
section `task_modes` (`modes.device_state`), the rules of the device for such a task (`of`):

- `answer_turn_end` false: the turn-end guard answers no turn end of the task - since ADR-1316 P9b the hub's own
  decision (`agent_hub.movedtarget.store.UNANSWERED_MODES`, final `unanswered`), before it the runner's
  `agent_runner.github.moved_target`; a session that stops early after a job of the hub is continued by its next job (a
  review of its head finds the unfinished work, the job `fix_review` follows), and one that stops early before the
  first job since a person's instruction is continued by the early-stop check (`agent_hub.earlystop.store.handed_job`);
- `quiet_operations`: the end of these operations wakes no session of the task (`agent_runner.pings.wake`), and their
  pending answer names no wake (`agent_runner.pings.note`): they give the session nothing to do;
- `wake_on_stopped_child` false: the end of a child the session stopped itself wakes no session of the task.

The end of a child the session waits for (its reviewer) and of every other operation wakes the session as before. Every
other mode gets null: the device does as before.

Amended by the ADR-1417 addenda "The hand-back", "A draft without a change stands still for nobody" and "An early stop
no job continues": while the machine drives no open pull request with a change for a task in the mode
(`store.normal_turns`) - it has none yet, handed them back, has only closed ones, or its draft adds nothing to its
base -, no job of the hub continues the task, so it gets null as well - the turn rules of a task without the mode;
while the machine drives one, its next job continues the task and the rules above stay.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

MODE = "coordinator"
TURNS: Mapping[str, Any] = MappingProxyType(
    {
        "answer_turn_end": False,
        "quiet_operations": ("browser.close", "mac.release", "subagent.stop", "workvm.release"),
        "wake_on_stopped_child": False,
    }
)


def of(mode: str, *, normal: bool = False) -> dict[str, Any] | None:
    """The turn rules the device carries out for a task with `mode` on (module docstring); None: none. `normal`: the
    machine has no open pull request of the task in the mode to give a job of (`store.normal_turns`), so it gets the
    turn rules of a task without the mode."""
    if mode != MODE or normal:
        return None
    return {**TURNS, "quiet_operations": list(TURNS["quiet_operations"])}
