"""Erasing a box before the next task (ADR-325 section 6; 17-dedicated-mac.md section 6).

An `Eraser` starts the erase of one box and reports how far it is: `running`, `done` (erased and set up again; the
manager then verifies the box itself, `Macs.verify`), `setup` (a person must finish the set-up; `detail` names what)
or `failed` (with the reason for the operator). Two erasers exist:

- method `mdm`: `mdm.MdmEraser` over the platform's MDM interface (`mdm.Mdm`, any MDM product through its adapter);
- method `restore`: `restore.DfuRestore`, the DFU restore from the controller - also the emergency path when an MDM
  erase fails on a box cabled for it.

`detail` is a short text for the operator (at most `DETAIL_LIMIT` characters).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from agent_runner.mac.records import Box

STATES = frozenset({"running", "done", "setup", "failed"})
DETAIL_LIMIT = 200


@dataclass(frozen=True)
class Status:
    state: str
    detail: str


class Eraser(Protocol):
    async def start(self, box: Box) -> Status: ...

    async def status(self, box: Box) -> Status: ...
