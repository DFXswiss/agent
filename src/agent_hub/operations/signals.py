"""Signal subscribers of the operations area (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `operations.left` (`agent_hub.operations.waiting.LEFT_SIGNAL`, after the commit of a step in which the hub itself ended
  operations no device had begun, for example those of a failed device): the backlog of their devices is counted again
  soon (`agent_hub.operations.waiting.left`), so the open pages learn it (KONZEPT E-105)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from agent_hub import signals
from agent_hub.operations import waiting


def on_left(_name: str, _ids: signals.Ids) -> None:
    """Count the waiting operations again soon."""
    waiting.left()


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {waiting.LEFT_SIGNAL: [on_left]}
