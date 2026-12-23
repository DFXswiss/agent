"""Retire hook of the prompts area (`vm.extensions`, HOT-38): before an outdated workgroup VM moves to the newest
golden (`vm.golden_switch`), its `idle` main sessions are paused at once (`Deliverer.pause`: the guest's `suspend`, as
after `decisions.idle.session_s`; never a session with an open prompt, the main orchestrator's session - except the
hosted orchestrator's one the hub marks `orchestrator_kept` whose state is kept, 05-runner.md section 17.7 - or a
session a person's terminal is attached to, ADR-544). An idle session
works no more than a suspended one; without this it kept its VM on the old golden for as long as it stayed idle. The
switch then stops the VM, which takes the final checkpoints of its main sessions (`Checkpointer.flush_vm`), and the
next prompt resumes the session on the new VM from that checkpoint. Without an enrolled device nothing is paused."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.prompts.deliver import deliverer_for
from agent_runner.vm.extensions import RetireHook
from agent_runner.vm.records import VmRow


async def flush(_context: Any, _row: VmRow) -> None:
    return None


async def pending(_context: Any, _row: VmRow) -> bool:
    return False


async def pause(context: Any, _row: VmRow, session_ids: list[str]) -> Mapping[str, bool]:
    deliverer = deliverer_for(context)
    return {} if deliverer is None else await deliverer.pause(session_ids)


RETIRE_HOOKS = [RetireHook("prompts.pause", flush, pending, pause=pause)]
