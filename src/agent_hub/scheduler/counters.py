"""One counter of a device's reported capacity as the scheduler reads it (`agent_hub.scheduler.core.Capacity.of`) and
as the disk reservations stamp a measurement with it (`agent_hub.scheduler.diskroom.stamp`): one reading for both, so a
judgement compares the figures it judged by with the same numbers. A leaf: it imports only `agent_hub.crypto.encoding`,
so both callers import it without a cycle (`core` imports `diskroom`)."""

from __future__ import annotations

from agent_hub.crypto.encoding import MAX_SAFE_INTEGER


def count(value: object) -> int:
    """A reported counter as a non-negative integer: anything that is no integer (a boolean, a float, a text, None)
    counts as 0, a negative one as 0, and none is larger than the largest `count` of the contracts
    (`MAX_SAFE_INTEGER`, 2^53 - 1, the value of `agent_hub.scheduler.core.MAX_COUNT`)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return min(max(value, 0), MAX_SAFE_INTEGER)
