"""Signal subscribers of the central area (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `operation.finished` (`agent_hub.operations.steps.FINISHED_SIGNAL`, after the commit of the step that ended the
  operation: its outbox report or the expiry job): the transfer relay drops the operation's pre-check items and
  pre-check answer, and keeps its result and git metadata answer for their delivery and re-delivery
  (`agent_hub.central.transfers.ended`, ADR-538 section 4b, 03-api.md section 4.16a). It touches only the memory of
  this process; an operation that never passed the relay holds nothing to drop.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.central import transfers
from agent_hub.operations.steps import FINISHED_SIGNAL


def on_operation_finished(_name: str, ids: Mapping[str, Any]) -> None:
    """The relay forgets the values of the ended operation it no longer needs (module docstring)."""
    transfers.ended(UUID(str(ids["operation_id"])))


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {FINISHED_SIGNAL: [on_operation_finished]}
