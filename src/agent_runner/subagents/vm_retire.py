"""Retire hook of the subagents area (`vm.extensions`, ADR-093 addendum PR-540): before a workgroup VM moves to the
newest golden or is replaced by hand (`vm.golden_switch`), the switch asks which `suspended` children of a resting
parent nothing of this area keeps (`rests`, `turns.Turns.rests`: no instruction waits or is being handed over, and the
parent waits neither for a prompt nor for the continuation of a turn the platform interrupted), and as its last step,
on the stopped VM, ends them the way their parent's end does (`release`, `turns.Turns.release`, which checks the same
again: `stopped` at once, the VM is not started for it). Such a child has no context checkpoint and never moves; it
could only run again once its parent resumed and instructed it, so without this a resting task kept its VM on the
old golden for an unbounded time. Its last turn ended, was handled and pinged before it was suspended: the parent gets
a `subagent.finished` notice of its own for the end and reads that result with `get_subagent_result` (`stopped`, the
last `final_text`). For a parent on another device, or one whose row is gone, the hub decides whether it rests
(`parent_rests` of the device state, addendum PR-4761). Without an enrolled device nothing rests and nothing is
ended."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.subagents.controller import controller_for
from agent_runner.vm.extensions import RetireHook
from agent_runner.vm.records import VmRow


async def flush(_context: Any, _row: VmRow) -> None:
    return None


async def pending(_context: Any, _row: VmRow) -> bool:
    return False


async def rests(context: Any, row: VmRow, session_ids: list[str]) -> Mapping[str, bool]:
    controller = controller_for(context)
    return {} if controller is None else await controller.turns.rests(row.id, session_ids)


async def release(context: Any, row: VmRow, session_ids: list[str]) -> Mapping[str, bool]:
    controller = controller_for(context)
    return {} if controller is None else await controller.turns.release(row.id, session_ids)


RETIRE_HOOKS = [RetireHook("subagents.release", flush, pending, release=release, rests=rests)]
