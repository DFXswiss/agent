"""When a record was read and which copy of it, for every outbox item `quota` (05-runner.md section 10.6, ADR-1892
section 6d). The rounds of the pollers run one at a time (`tasks.Round`), so one time per daemon is enough.

- `begin_round(context, now)`: a poller's round begins at `now`, which every schedule goes on counting with.
- `begin(context)`: the read of the next record begins. A round reads many records one after the other, so its start is
  no time of a reading: a login stored after that start and read in the same round would look older than its record.
- `at(context, now)`: the time an item of the round of `now` names, the begin of its own read; `now` itself where none
  began. The device's wall clock measures it, never less than `now`.
- `current(context, now)`: the time at this moment, for the renewer's items, which no poll of their own precedes.
- `copy_of(desired, record)`: `read_copy {id, sig}`, the ID and the signature of the very record that was read, only
  towards a hub that takes it (`subscriptions.read_copies`). Every stored version has a signature of its own, also the
  first one of a record that was removed and stored again under the same ID, so the hub knows without any clock whether
  the item is about the login it holds (`agent_hub.subscriptions.outcomes.of_former`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.sync.runtime import runtime

READ_TIME = "quota_read_time"


@dataclass
class ReadTime:
    now: float
    """The `now` of the round."""
    began: float | None
    """The wall clock when the round began, None without a sync runtime."""
    at: float


def _wall(context: Any) -> float | None:
    clock = getattr(runtime(context), "wall", None)
    return None if clock is None else float(clock())


def begin_round(context: Any, now: float) -> None:
    setattr(context, READ_TIME, ReadTime(now, _wall(context), now))


def current(context: Any, now: float) -> float:
    """The time at this moment in the round of `now`, for an item judged and enqueued without a poll of its own."""
    found, wall = getattr(context, READ_TIME, None), _wall(context)
    if not isinstance(found, ReadTime) or found.now != now or found.began is None or wall is None:
        return now
    return now + max(0.0, wall - found.began)


def begin(context: Any) -> None:
    found = getattr(context, READ_TIME, None)
    if isinstance(found, ReadTime):
        found.at = current(context, found.now)


def at(context: Any, now: float) -> float:
    found = getattr(context, READ_TIME, None)
    return found.at if isinstance(found, ReadTime) and found.now == now else now


def copy_of(desired: Mapping[str, Any] | None, record: Mapping[str, Any] | None) -> dict[str, Any]:
    """The field of an item about `record` (module docstring), nothing towards a hub that does not take it."""
    found = None if desired is None else desired.get("subscriptions")
    if record is None or not isinstance(found, Mapping) or found.get("read_copies") is not True:
        return {}
    return {"read_copy": {"id": record["header"]["id"], "sig": record["sig"]}}
