"""The registered operations sources on the operations page (ADR-4753 decision 9, 08-monitoring.md section 8.2): one
item per live source of `hub.ops_source`, for the job `ops.sources`.

The results and their colours are those `agent_hub.opssources` stored (ADR-4755); here nothing is measured and no colour
is found. One result decides the line of a source: the worst one, in the order of the page (red, yellow, grey, green),
and of equal ones the first in the order of the sources page. So a missing or old result keeps a source from being
green, and so does one dated in the future (`agent_hub.ops.store.ahead`), which is grey here. The line has the state, the measurement and the end of the deciding result and names it (`value.result`) where
the source has several. A source is green only while every result is, so its line is as old as the oldest of them and
ends with the first. A retired source has no item, so its row goes with the next pass."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

import psycopg

from agent_hub.crypto.encoding import parse_time
from agent_hub.ops.store import GREEN, GREY, RED, YELLOW, Item, ahead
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


def source_item(source: Mapping[str, Any], now: datetime) -> Item:
    """The item of one source as `registered.listed` answers it at `now` (module docstring)."""
    results, interval = source["items"], source["interval_seconds"]

    def colour_of(result: Mapping[str, Any]) -> str:
        return GREY if ahead(_times(result, interval)[0], now) else str(result["colour"])

    deciding = min(results, key=lambda result: WORST_FIRST.index(colour_of(result)))
    colour = colour_of(deciding)
    measured_at, stale_at = _times(deciding, interval)
    if colour == GREEN:
        times = [_times(result, interval) for result in results]
        measured_at = min(measured for measured, _end in times if measured is not None)
        stale_at = min(end for _measured, end in times if end is not None)
    named = colour != GREEN and len(results) > 1
    return Item(
        key=f"{source['kind']}:{source['id']}",
        kind=source["kind"],
        ref=source["id"],
        name=source["name"],
        state=deciding["state"],
        colour=colour,
        value={"result": deciding["kind"]} if named else {},
        measured_at=measured_at,
        stale_at=stale_at,
    )


def live(connection: Connection, now: datetime) -> list[dict[str, Any]]:
    """The live sources with their results, for `source_item`; at most `registered.MAX_LIVE` are live, and the list has
    them first."""
    return [source for source in registered.listed(connection, now)["sources"] if source["retired_at"] is None]
