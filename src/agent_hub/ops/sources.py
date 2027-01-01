"""The registered operations sources on the operations page (ADR-4753 decision 9, 08-monitoring.md section 8.2): one
item per live source of `hub.ops_source`, for the job `ops.sources`.

The results and their colours are those `agent_hub.opssources` stored (ADR-4755); here nothing is measured and no colour
is found. One result decides the line of a source: the worst one, in the order of the page (red, yellow, grey, green),
and of equal ones the first in the order of the sources page. So a missing or old result keeps a source from being
green. The line has the state, the measurement and the end of the deciding result and names it (`value.result`) where
the source has several. A source is green only while every result is, so its line is as old as the oldest of them and
ends with the first. A retired source has no item, so its row goes with the next pass."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

import psycopg

from agent_hub.crypto.encoding import parse_time
from agent_hub.ops.store import GREEN, GREY, RED, YELLOW, Item
from agent_hub.opssources import store as registered

Connection = psycopg.Connection[Any]

KINDS = frozenset(registered.KINDS)
"""The kinds the job `ops.sources` owns: those of the sources."""
WORST_FIRST = (RED, YELLOW, GREY, GREEN)


def _times(result: Mapping[str, Any], interval: int | None) -> tuple[datetime | None, datetime | None]:
    """When a result was measured and until when it counts. The clock of a reporter may be ahead of the hub's, and the
    result counts from its arrival then (`registered.put`): so does its measurement here, never after its own end."""
    if result["measured_at"] is None:
        return None, None
    end = parse_time(result["stale_at"])
    return min(parse_time(result["measured_at"]), end - registered.stale_after(result["kind"], interval)), end


def source_item(source: Mapping[str, Any]) -> Item:
    """The item of one source as `registered.listed` answers it (module docstring)."""
    results, interval = source["items"], source["interval_seconds"]
    deciding = min(results, key=lambda result: WORST_FIRST.index(result["colour"]))
    measured_at, stale_at = _times(deciding, interval)
    if deciding["colour"] == GREEN:
        times = [_times(result, interval) for result in results]
        measured_at = min(measured for measured, _end in times if measured is not None)
        stale_at = min(end for _measured, end in times if end is not None)
    named = deciding["colour"] != GREEN and len(results) > 1
    return Item(
        key=f"{source['kind']}:{source['id']}",
        kind=source["kind"],
        ref=source["id"],
        name=source["name"],
        state=deciding["state"],
        colour=deciding["colour"],
        value={"result": deciding["kind"]} if named else {},
        measured_at=measured_at,
        stale_at=stale_at,
        ended=frozenset(parse_time(result["stale_at"]) for result in results if result["state"] == registered.OUTDATED),
    )


def items(connection: Connection, clock: Callable[[], datetime]) -> list[Item]:
    """One item per live source; at most `registered.MAX_LIVE` are live, and the list has them first."""
    found = registered.listed(connection, clock)["sources"]
    return [source_item(source) for source in found if source["retired_at"] is None]
