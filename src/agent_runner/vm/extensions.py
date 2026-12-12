"""Extension point of the VM area (ADR-027 section 4 style, like `sessions.extensions`; KOR-33 review no. 2).

Discovered with `registry.discover` (areas in sorted order), so other areas add files and never edit this area:

- `<area>/vm_retire.py:RETIRE_HOOKS`: sequence of `RetireHook(name, flush, pending, checkpoints=None, fallbacks=None,
  pause=None, release=None, rests=None)`.
  `flush(context, row)` runs before a running workgroup VM is stopped (idle stop, LRU stop, unhealthy restart or
  stop) or deleted (its workgroup was removed); `Retire.flush` waits at most `FLUSH_WAIT_S` for all hooks together -
  a hook that takes longer is cancelled, a failing one is logged, and the VM goes away in either case (a hook never
  blocks the VM area). `pending(context, row) -> bool` is asked before a stopped VM is replaced by a clone of a newer
  golden: when any hook answers True the VM is restarted instead and replaced at a later start; a failing hook counts
  as False.
  `checkpoints(context, row, session_ids) -> {session_id: reason | None}` (optional, ADR-093 section 1) judges the
  paused main sessions of an outdated VM: None when the session's newest checkpoint is complete, else the hold reason
  (`checkpoint_due`, `checkpoint_missing`, `workspace_incomplete`). `Retire.checkpoints` answers for every session: a
  session no hook vouches for is held (the first reason a hook named, else `checkpoint_missing`); a failing hook is
  logged and vouches for nobody. Without such a hook no paused session ever moves (`vm.golden_switch`); the reason
  `checkpoint_impossible` (HOT-24) names a session that can never be checkpointed on this VM. A hook with `binds`
  True names reasons that bind: such a reason holds its session whatever another hook answers (the orchestrator's
  state that a move would lose, ADR-320 section 4).
  `fallbacks(context, row, session_ids) -> {session_id: time | None}` (optional, HOT-24) says for such sessions when
  the checkpoint was taken that they would continue from after a switch by hand (None: they start fresh);
  `Retire.fallbacks` takes the first answer per session, a failing hook is logged and answers nothing.
  `pause(context, row, session_ids) -> {session_id: bool}` (optional, HOT-38) pauses the `idle` main sessions of an
  outdated VM before it moves to the newest golden: True for a session that is `suspended` afterwards.
  `Retire.pause` asks the hooks in turn for the sessions no hook paused yet; a failing hook is logged and pauses
  nothing; without such a hook no idle session is paused (it holds the VM as before).
  `rests(context, row, session_ids) -> {session_id: bool}` and `release(context, row, session_ids) -> {session_id:
  bool}` (optional, ADR-093 addendum PR-540): `rests` says for suspended children of a resting parent whether nothing
  of the hook's area keeps them on the VM (True: they may be ended when it moves); `release` ends such children the
  way their parent's end does (True: `stopped` afterwards). `Retire.rests` and `Retire.release` ask the hooks like
  `Retire.pause`; without such hooks every child holds the VM as before.

KOR-33 registers `contexts.checkpoint` (`contexts/vm_retire.py`): the due context checkpoints of the VM's sessions
are taken before it goes away, and a stopped VM with due checkpoints is not replaced; KOR-70 adds its `checkpoints`.
HOT-38 registers `prompts.pause` (`prompts/vm_retire.py`), addendum PR-540 `subagents.release`
(`subagents/vm_retire.py`).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_runner import registry
from agent_runner.errors import RunnerError
from agent_runner.vm.records import VmRow

FLUSH_WAIT_S = 120.0
_NAME_RE = re.compile(r"[a-z][a-z0-9._-]{0,63}")

Flush = Callable[[Any, VmRow], Awaitable[None]]
Pending = Callable[[Any, VmRow], Awaitable[bool]]
Checkpoints = Callable[[Any, VmRow, list[str]], Awaitable[Mapping[str, str | None]]]
Fallbacks = Callable[[Any, VmRow, list[str]], Awaitable[Mapping[str, datetime | None]]]
Pause = Callable[[Any, VmRow, list[str]], Awaitable[Mapping[str, bool]]]
Release = Pause
MISSING = "checkpoint_missing"
Log = Callable[[str, dict[str, Any]], None]


@dataclass(frozen=True)
class RetireHook:
    name: str
    flush: Flush
    pending: Pending
    checkpoints: Checkpoints | None = None
    fallbacks: Fallbacks | None = None
    pause: Pause | None = None
    release: Release | None = None
    rests: Release | None = None
    binds: bool = False
    """The hold reasons of `checkpoints` bind: no other hook's vouch moves such a session (module docstring)."""


def retire_hooks(package: str = registry.ROOT_PACKAGE) -> list[RetireHook]:
    found: list[RetireHook] = []
    seen: set[str] = set()
    for area, value in registry.discover("vm_retire", "RETIRE_HOOKS", package):
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise RunnerError("registry_invalid", f"{area}.vm_retire")
        for item in value:
            if (
                not isinstance(item, RetireHook)
                or not _NAME_RE.fullmatch(item.name)
                or not callable(item.flush)
                or not callable(item.pending)
                or (item.checkpoints is not None and not callable(item.checkpoints))
                or (item.fallbacks is not None and not callable(item.fallbacks))
                or (item.pause is not None and not callable(item.pause))
                or (item.release is not None and not callable(item.release))
                or (item.rests is not None and not callable(item.rests))
                or not isinstance(item.binds, bool)
            ):
                raise RunnerError("registry_invalid", f"{area}.vm_retire")
            if item.name in seen:
                raise RunnerError("registry_duplicate", item.name)
            seen.add(item.name)
            found.append(item)
    return found


def _no_log(_name: str, _fields: dict[str, Any]) -> None:
    return None


@dataclass
class Retire:
    """The hooks bound to a daemon context (see the module docstring); `Retire()` has none."""

    context: Any = None
    hooks: Sequence[RetireHook] = ()
    log: Log = _no_log
    wait_s: float = FLUSH_WAIT_S

    async def flush(self, row: VmRow) -> None:
        if not self.hooks:
            return
        calls = [asyncio.ensure_future(self._flush_one(hook, row)) for hook in self.hooks]
        _, late = await asyncio.wait(calls, timeout=self.wait_s)
        for call in late:
            call.cancel()
        await asyncio.gather(*late, return_exceptions=True)
        if late:
            self.log("vm.retire_timeout", {"vm_id": row.id, "hooks": len(late)})

    async def _flush_one(self, hook: RetireHook, row: VmRow) -> None:
        try:
            await hook.flush(self.context, row)
        except Exception as exc:
            self.log("vm.retire_failed", {"vm_id": row.id, "hook": hook.name, "error": type(exc).__name__})

    async def pending(self, row: VmRow) -> bool:
        for hook in self.hooks:
            try:
                if await hook.pending(self.context, row):
                    return True
            except Exception as exc:
                self.log("vm.retire_failed", {"vm_id": row.id, "hook": hook.name, "error": type(exc).__name__})
        return False

    async def checkpoints(self, row: VmRow, session_ids: list[str]) -> dict[str, str | None]:
        """Per paused session: None when a hook vouches for its checkpoint, else the hold reason (module docstring)."""
        found: dict[str, str | None] = {}
        bound: set[str] = set()
        for hook in self.hooks:
            if hook.checkpoints is None:
                continue
            try:
                answer = await hook.checkpoints(self.context, row, list(session_ids))
            except Exception as exc:
                self.log("vm.retire_failed", {"vm_id": row.id, "hook": hook.name, "error": type(exc).__name__})
                continue
            for session_id in session_ids:
                if session_id not in answer or session_id in bound:
                    continue
                reason = answer[session_id]
                if hook.binds and reason is not None:
                    found[session_id] = reason  # a binding reason holds whatever any other hook answers
                    bound.add(session_id)
                elif reason is None or session_id not in found:
                    found[session_id] = reason  # a vouching hook wins, else the first reason named
        return {session_id: found.get(session_id, MISSING) for session_id in session_ids}

    async def fallbacks(self, row: VmRow, session_ids: list[str]) -> dict[str, datetime | None]:
        """Per session: the time of the checkpoint it would continue from after a move without its newest state
        (None: fresh), the first answer of a hook (module docstring)."""
        found: dict[str, datetime | None] = {}
        for hook in self.hooks:
            if hook.fallbacks is None:
                continue
            try:
                answer = await hook.fallbacks(self.context, row, list(session_ids))
            except Exception as exc:
                self.log("vm.retire_failed", {"vm_id": row.id, "hook": hook.name, "error": type(exc).__name__})
                continue
            for session_id in session_ids:
                if session_id not in found and session_id in answer:
                    found[session_id] = answer[session_id]
        return {session_id: found.get(session_id) for session_id in session_ids}

    async def pause(self, row: VmRow, session_ids: list[str]) -> dict[str, bool]:
        """Per idle session: True when a hook paused it (module docstring)."""
        return await self._each(row, session_ids, lambda hook: hook.pause)

    async def release(self, row: VmRow, session_ids: list[str]) -> dict[str, bool]:
        """Per resting child: True when a hook ended it (module docstring)."""
        return await self._each(row, session_ids, lambda hook: hook.release)

    async def rests(self, row: VmRow, session_ids: list[str]) -> dict[str, bool]:
        """Per suspended child of a resting parent: True when a hook says nothing keeps it (module docstring)."""
        return await self._each(row, session_ids, lambda hook: hook.rests)

    async def _each(
        self, row: VmRow, session_ids: list[str], pick: Callable[[RetireHook], Pause | None]
    ) -> dict[str, bool]:
        """Ask the hooks in turn (`pick`: the hook's function, None: the hook has none) for the sessions no hook
        handled yet; a failing hook is logged and handles nothing."""
        found = dict.fromkeys(session_ids, False)
        for hook in self.hooks:
            call = pick(hook)
            if call is None:
                continue
            waiting = [session_id for session_id in session_ids if not found[session_id]]
            try:
                answer = await call(self.context, row, waiting)
            except Exception as exc:
                self.log("vm.retire_failed", {"vm_id": row.id, "hook": hook.name, "error": type(exc).__name__})
                continue
            for session_id in waiting:
                found[session_id] = answer.get(session_id) is True
        return found
