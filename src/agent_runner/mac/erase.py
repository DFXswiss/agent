"""Erasing a box before the next task (ADR-325 section 6; 17-dedicated-mac.md section 6).

An `Eraser` starts the erase of one box and reports how far it is: `running`, `done` (erased and set up again; the
manager then verifies the box itself, `Macs.verify`), `setup` (a person must finish the set-up; `detail` names what)
or `failed` (with the reason for the operator). Two erasers exist:

- method `mdm`: `mdm.MdmEraser` over the platform's MDM interface (`mdm.Mdm`, any MDM product through its adapter);
- method `restore`: `restore.DfuRestore`, the DFU restore from the controller - also the emergency path when an MDM
  erase fails on a box cabled for it.

`detail` is a short text for the operator (at most `DETAIL_LIMIT` characters). `confirmed` says that the erase's
source confirmed the erase (ADR-325 section 7): the MDM acknowledged `EraseDevice` and saw the box enroll again after
it, or the DFU restore ended with exit status 0. It can come with any state (an erase confirmed whose set-up then
fails is still an erase); the box's own answers never set it.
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
    confirmed: bool = False


class Eraser(Protocol):
    async def start(self, box: Box) -> Status: ...

    async def status(self, box: Box) -> Status: ...
