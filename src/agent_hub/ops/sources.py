"""The registered operations sources on the operations page (ADR-4753 decision 9, 08-monitoring.md section 8.2): one
item per live source of `hub.ops_source`, for the job `ops.sources`.

The results and their colours are those `agent_hub.opssources` stored (ADR-4755); here nothing is measured and no colour
is found. One result decides the line of a source: the worst one, in the order of the page (red, yellow, grey, green),
and of equal ones the first in the order of the sources page. So a missing or old result keeps a source from being
green, and so does one that arrived in what is now the future, which that list answers grey. The line has the state, the
measurement and the end of the deciding result and names it (`value.result`) where the source has several. A source is
green only while every result is, so its line is as old as the oldest of them and ends with the first. When the result
arrived goes with the line (`Item.latest_at`), for a green one the newest arrival: a report may be much older than that,
and a clock set back to between the two makes the line grey like the result. A retired source has no item, so its row
goes with the next pass."""

from __future__ import annotations

from collections.abc import Mapping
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
RECEIVED_SQL = (
    "SELECT r.source_id, r.kind, r.received_at FROM hub.ops_source s JOIN hub.ops_report r ON r.source_id = s.id"
    " WHERE s.retired_at IS NULL"
)


def _times(result: Mapping[str, Any]) -> tuple[datetime, datetime] | None:
    """When a result was measured and until when it counts, None while there is none. The clock of a reporter may be
    ahead of the hub's, and the result counts from its arrival then (`registered.put`): so does its measurement here."""
    if result["measured_at"] is None:
        return None
    return min(parse_time(result["measured_at"]), result["received_at"]), parse_time(result["stale_at"])


def source_item(source: Mapping[str, Any]) -> Item:
    """The item of one source of `live` (module docstring)."""
    results = source["items"]
    deciding = min(results, key=lambda result: WORST_FIRST.index(result["colour"]))
    good = deciding["colour"] == GREEN
    of_line = results if good else [deciding]
    times = [found for found in map(_times, of_line) if found is not None]
    return Item(
        key=f"{source['kind']}:{source['id']}",
        kind=source["kind"],
        ref=source["id"],
        name=source["name"],
        state=deciding["state"],
        colour=deciding["colour"],
        value={"result": deciding["kind"]} if not good and len(results) > 1 else {},
        measured_at=min((measured for measured, _end in times), default=None),
        stale_at=min((end for _measured, end in times), default=None),
        latest_at=max((result["received_at"] for result in of_line if result["received_at"] is not None), default=None),
    )


def live(connection: Connection, now: datetime) -> list[dict[str, Any]]:
    """The live sources with their results, for `source_item`; at most `registered.MAX_LIVE` are live, and the list has
    them first. Each result has when it arrived as well (`received_at`), which the list does not answer. That is read
    after the list, so a report that comes in between makes a result look newer, never older."""
    sources = [source for source in registered.listed(connection, now)["sources"] if source["retired_at"] is None]
    received = {(str(row[0]), row[1]): row[2] for row in connection.execute(RECEIVED_SQL).fetchall()}
    for source in sources:
        for result in source["items"]:
            result["received_at"] = received.get((source["id"], result["kind"]))
    return sources
