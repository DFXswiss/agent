"""How long a stopped outdated workgroup VM and a retired golden have kept their disk (ADR-093 addendum PR-5895;
05-runner.md section 3.6).

`runner.outdated_since` holds the time the runner first saw each of them so (`seen`), kept across restarts: a VM from
the first pass of the golden switch that found it stopped on an older golden until it runs for its sessions, is current
or is gone; a golden from the first clean-up pass that found it retired until it is gone (`keep` drops the others). The
causes of `runner.golden_switch_hold` cannot tell it, since their `since` starts again whenever the cause changes.

The bound is the hub's `decisions.vm_held_warn_s` (`bound`: one day, the same for every device), by which `agent-runner
doctor` and the platform overview already judge a held VM: a device has no threshold of its own (rule E-76, ADR-820).
Without it - an older hub, no device state yet - nothing counts as overdue.

A VM set aside after a failed restart (HOT-34) counts like any other: the switch never touches it, so only a report
names it. What is older than the bound (`overdue`) is a defect and is reported, nothing more: one alert line per VM or
golden (`alert_due`: `runner.alert vm_outdated_held`, `runner.alert golden_retired_held`) and the metric
`agent_runner_device_outdated_held{kind}` (`counts`), which the alert `agent-runner-outdated-held` watches as long as it
lasts.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from agent_runner import decisions

VM = "vm"
GOLDEN = "golden"
KINDS = (VM, GOLDEN)
BOUND_FIELD = "vm_held_warn_s"


def bound() -> timedelta | None:
    """The hub's bound (module docstring); None while it named none."""
    seconds = (decisions.current() or {}).get(BOUND_FIELD)
    return timedelta(seconds=seconds) if isinstance(seconds, int) else None


async def keep(db: Any, kind: str, names: Sequence[str]) -> None:
    """Forget every time of `kind` but those of `names`."""
    async with db.connection() as conn:
        await conn.execute(
            "DELETE FROM runner.outdated_since WHERE kind = %s AND NOT (name = ANY(%s))", (kind, list(names))
        )


async def seen(db: Any, kind: str, names: Sequence[str], at: datetime) -> None:
    """The runner sees `names` outdated at `at`; the first time counts."""
    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.outdated_since (kind, name, since) SELECT %s, name, %s FROM unnest(%s::text[]) AS name"
            " ON CONFLICT (kind, name) DO NOTHING",
            (kind, at, list(names)),
        )


async def overdue(db: Any, kind: str, name: str, now: datetime) -> datetime | None:
    """Since when `name` is outdated when that is longer than the bound, else None."""
    limit = bound()
    if limit is None:
        return None
    async with db.connection() as conn:
        cursor = await conn.execute(
            "SELECT since FROM runner.outdated_since WHERE kind = %s AND name = %s AND since <= %s",
            (kind, name, now - limit),
        )
        row = await cursor.fetchone()
    since: datetime | None = None if row is None else row[0]
    return since


async def alert_due(db: Any, kind: str, name: str, now: datetime) -> bool:
    """Whether the alert line of `name` is still to be written; it counts as written from now on."""
    async with db.connection() as conn:
        cursor = await conn.execute(
            "UPDATE runner.outdated_since SET alerted_at = %s WHERE kind = %s AND name = %s AND alerted_at IS NULL",
            (now, kind, name),
        )
        return bool(cursor.rowcount == 1)


async def counts(db: Any, now: datetime) -> dict[str, int]:
    """How many of each kind are older than the bound and still there (the metric)."""
    found = dict.fromkeys(KINDS, 0)
    limit = bound()
    if limit is None:
        return found
    async with db.connection() as conn:
        cursor = await conn.execute(
            "SELECT o.kind, count(*) FROM runner.outdated_since o WHERE o.since <= %s AND CASE o.kind"
            " WHEN 'vm' THEN EXISTS (SELECT 1 FROM runner.vm v WHERE v.id = o.name AND v.state = 'stopped')"
            " ELSE EXISTS (SELECT 1 FROM runner.golden g WHERE g.version = o.name AND g.state = 'retired') END"
            " GROUP BY o.kind",
            (now - limit,),
        )
        found.update({str(kind): int(count) for kind, count in await cursor.fetchall()})
    return found
