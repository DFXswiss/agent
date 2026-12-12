"""The reported GitHub budgets in the hub database (ADR-1051 section 2; migration `20261212160512_github_budgets`).

- `record`: one report of a device - its newest word on each budget (`hub.github_budget_word`, the device's row
  replaced), the counts, holds and longest holds of each lane added to the minute of the receipt together with the
  lowest remaining of the minute (`hub.github_budget_count`, an update only adds), and its sessions added to the
  window's (`hub.github_budget_window`, an update only adds).
- `views`: the merged view of each identity and resource (`view.merge`) from what the database holds now: the newest
  words of every device, the counts of the last `max(view.RATE_S, view.HELD_S)` and the sessions of the window.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.github_budgets import view

LANES = view.LANES


@dataclass(frozen=True)
class Item:
    """One budget of a device's report (`contracts/api/device-github-budgets.request.json`)."""

    identity: str
    resource: str
    limit: int
    remaining: int
    reset: int
    seen: int
    counted: dict[str, int] = field(default_factory=dict)
    held: dict[str, int] = field(default_factory=dict)
    longest: dict[str, int] = field(default_factory=dict)
    sessions: tuple[str, ...] = ()


def _time(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def record(connection: Any, device: UUID, items: Sequence[Item], now: datetime) -> None:
    """Store one report of `device` (module docstring)."""
    minute = now.replace(second=0, microsecond=0)
    for item in items:
        reset, seen = _time(item.reset), _time(min(item.seen, now.timestamp()))
        connection.execute(
            "INSERT INTO hub.github_budget_word"
            " (device_id, identity, resource, rate_limit, remaining, reset_at, seen_at, received_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (identity, resource, device_id) DO UPDATE SET rate_limit = EXCLUDED.rate_limit,"
            " remaining = EXCLUDED.remaining, reset_at = EXCLUDED.reset_at, seen_at = EXCLUDED.seen_at,"
            " received_at = EXCLUDED.received_at",
            (device, item.identity, item.resource, item.limit, item.remaining, reset, seen, now),
        )
        connection.execute(
            "INSERT INTO hub.github_budget_count (identity, resource, minute, rate_limit, remaining_min,"
            " counted_write, counted_read, counted_background, held_write, held_read, held_background,"
            " longest_write, longest_read, longest_background)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (identity, resource, minute) DO UPDATE SET rate_limit = EXCLUDED.rate_limit,"
            " remaining_min = LEAST(hub.github_budget_count.remaining_min, EXCLUDED.remaining_min),"
            " counted_write = hub.github_budget_count.counted_write + EXCLUDED.counted_write,"
            " counted_read = hub.github_budget_count.counted_read + EXCLUDED.counted_read,"
            " counted_background = hub.github_budget_count.counted_background + EXCLUDED.counted_background,"
            " held_write = hub.github_budget_count.held_write + EXCLUDED.held_write,"
            " held_read = hub.github_budget_count.held_read + EXCLUDED.held_read,"
            " held_background = hub.github_budget_count.held_background + EXCLUDED.held_background,"
            " longest_write = GREATEST(hub.github_budget_count.longest_write, EXCLUDED.longest_write),"
            " longest_read = GREATEST(hub.github_budget_count.longest_read, EXCLUDED.longest_read),"
            " longest_background = GREATEST(hub.github_budget_count.longest_background, EXCLUDED.longest_background)",
            (
                item.identity,
                item.resource,
                minute,
                item.limit,
                item.remaining,
                *(item.counted.get(lane, 0) for lane in LANES),
                *(item.held.get(lane, 0) for lane in LANES),
                *(item.longest.get(lane, 0) for lane in LANES),
            ),
        )
        if item.sessions:
            connection.execute(
                "INSERT INTO hub.github_budget_window (identity, resource, reset_at, sessions)"
                " VALUES (%s, %s, %s, %s::uuid[])"
                " ON CONFLICT (identity, resource, reset_at) DO UPDATE SET sessions = ARRAY(SELECT DISTINCT s"
                " FROM unnest(hub.github_budget_window.sessions || EXCLUDED.sessions) AS s ORDER BY s)",
                (item.identity, item.resource, reset, sorted(set(item.sessions))),
            )


def _words(connection: Any, names: Iterable[tuple[str, str]] | None, since: datetime) -> list[tuple[Any, ...]]:
    rows = connection.execute(
        "SELECT identity, resource, device_id, received_at, rate_limit, remaining, reset_at"
        " FROM hub.github_budget_word WHERE received_at >= %s ORDER BY identity, resource, device_id",
        (since,),
    ).fetchall()
    wanted = None if names is None else set(names)
    return [row for row in rows if wanted is None or (row[0], row[1]) in wanted]


def views(connection: Any, now: datetime, names: Iterable[tuple[str, str]] | None = None) -> list[view.View]:
    """The merged views (module docstring) of the identities and resources `names` (every one with a fresh word when
    None), ordered by identity and resource."""
    fresh = now - timedelta(seconds=view.FRESH_S)
    words: dict[tuple[str, str], list[view.Word]] = {}
    for identity, resource, device, received, limit, remaining, reset in _words(connection, names, fresh):
        words.setdefault((identity, resource), []).append(
            view.Word(str(device), received.timestamp(), int(limit), int(remaining), reset.timestamp())
        )
    found: list[view.View] = []
    since = now - timedelta(seconds=max(view.RATE_S, view.HELD_S))
    wall = now.timestamp()
    for (identity, resource), listed in sorted(words.items()):
        rows = connection.execute(
            "SELECT minute, counted_write, counted_read, counted_background, held_write, held_read, held_background,"
            " longest_write, longest_read, longest_background FROM hub.github_budget_count"
            " WHERE identity = %s AND resource = %s AND minute >= %s ORDER BY minute",
            (identity, resource, since),
        ).fetchall()
        counts = [
            view.Count(
                row[0].timestamp(),
                dict(zip(LANES, (int(value) for value in row[1:4]), strict=True)),
                dict(zip(LANES, (int(value) for value in row[4:7]), strict=True)),
                dict(zip(LANES, (float(value) for value in row[7:10]), strict=True)),
            )
            for row in rows
        ]
        reset = min((item.reset for item in listed if item.reset > wall), default=None)
        sessions = 0
        if reset is not None:
            row = connection.execute(
                "SELECT cardinality(sessions) FROM hub.github_budget_window"
                " WHERE identity = %s AND resource = %s AND reset_at = %s",
                (identity, resource, _time(reset)),
            ).fetchone()
            sessions = 0 if row is None else int(row[0])
        merged = view.merge(identity, resource, listed, counts, sessions=sessions, now=wall)
        if merged is not None:
            found.append(merged)
    return found
