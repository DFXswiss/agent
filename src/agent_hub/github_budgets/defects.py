"""Every wait for a GitHub quota is a defect (ADR-1914; the owner's rule of 2026-12-21).

The owner's words: "es darf nicht sein dass uns das github kontigent ausbremst, wenn das passiert ist es ein bug".
The hub records each wait it learns of as a defect, in two places, and the operator's monitoring alarms on it:

- **The audit row** `github.quota_wait` (content-free): who waited, for which credential and how long.
  - A budget report (`POST /v1/device/github-budgets`, folded by the job `github_budgets.fold`, `store.fold`) that
    names requests held in any lane (`write`, `read`, `background`, `view.LANES`): one row per budget and lane of the
    report, as of its receipt, actor the reporting device, target `github_budget`/`<identity>.<resource>`, detail
    `source: budget`, the lane, the requests held and the longest hold in seconds.
  - A pass of the hub's own meter (`hub_meter`, job `github_budgets.hub_meter`, `store.record_hub`) that names
    requests the hub's own clients held: the same row with actor `hub` and `source: hub`.
  - The runner's report that operations of a session wait for GitHub's quota (outbox item `session_wait` with
    `cause: github_quota`, HOT-52, `agent_hub.models.outbox.session_wait`) whenever it names a new end: one row with
    the session, its task, workgroup and organization, target `session`/`<id>`, detail `source: session`, lane
    `operation` and the seconds from the report to that end. That report names neither the operation nor the
    credential (ADR-1914 section 4, gap G1): identity and resource are null.
- **The counter** `hub.github_quota_wait` per identity, resource and lane, written in the same transaction; the
  textfile carries it as `agent_hub_github_quota_waits_total` (`agent_hub.storage.textfile`). The critical alert
  rule `agent-hub-github-quota-wait` fires on any increase of a person lane (`write`, `read`) or of `operation`; it
  replaces the former gauge rule `agent-hub-github-budget-person-held` of ADR-1051, so one hold raises one critical
  alert. The warning rule `agent-hub-github-quota-wait-background` fires on any increase of `background`: background
  work yields to the steps a person waits for by design (ADR-1051 section 3), but it carries auto-merge and the
  outcomes, so its wait delays a task's merge or outcome and is a defect as well (ADR-1914 section 1).

ADR-1191 records its violations the same way - a counter in the textfile and an alert rule per violation, no record
of its own - so this signal follows that mechanism and adds the audit row the owner's rule asks for.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditRow, append_audits
from agent_hub.github_budgets import view

ACTION = "github.quota_wait"
ANY = "any"
"""Identity and resource of a wait whose report names no credential (the session's operations)."""
OPERATION = "operation"
"""The lane of the waits of a session's operations."""
SECONDS_MAX = 2_147_483_647

COUNT = (
    "INSERT INTO hub.github_quota_wait AS w (identity, resource, lane, waits, longest_s, first_at, last_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (identity, resource, lane) DO UPDATE SET waits = w.waits + EXCLUDED.waits,"
    " longest_s = GREATEST(w.longest_s, EXCLUDED.longest_s), last_at = GREATEST(w.last_at, EXCLUDED.last_at)"
)
COUNTS = (
    "INSERT INTO hub.github_quota_wait AS w (identity, resource, lane, waits, longest_s, first_at, last_at)"
    " SELECT i, r, l, n, s, f, a FROM unnest(%s::text[], %s::text[], %s::text[], %s::bigint[], %s::integer[],"
    " %s::timestamptz[], %s::timestamptz[]) AS t(i, r, l, n, s, f, a)"
    " ON CONFLICT (identity, resource, lane) DO UPDATE SET waits = w.waits + EXCLUDED.waits,"
    " longest_s = GREATEST(w.longest_s, EXCLUDED.longest_s), last_at = GREATEST(w.last_at, EXCLUDED.last_at)"
)
"""`COUNT` for every lane of a pass in one statement, its keys sorted (ADR-1191: a pass folds up to
`store.FOLD_MAX_WEIGHT` of reports), a lane named twice added up first, with the first and last time of its holds."""
TOTALS = "SELECT identity, resource, lane, waits FROM hub.github_quota_wait ORDER BY identity, resource, lane"


@dataclass(frozen=True)
class Held:
    """The requests one report names as held in one lane of one budget, and the longest hold in seconds."""

    identity: str
    resource: str
    lane: str
    held: int
    longest: int


def held_of(identity: str, resource: str, held: Mapping[str, int], longest: Mapping[str, int]) -> list[Held]:
    """The lanes of a report's budget with a hold, in the order of `view.LANES`."""
    return [
        Held(identity, resource, lane, int(held.get(lane, 0)), int(longest.get(lane, 0)))
        for lane in view.LANES
        if held.get(lane, 0) > 0
    ]


def _seconds(value: float) -> int:
    return min(max(int(value), 0), SECONDS_MAX)


def count(connection: Any, identity: str, resource: str, lane: str, *, waits: int, longest: int, now: datetime) -> None:
    """Add `waits` to the counter of the lane (module docstring)."""
    connection.execute(COUNT, (identity, resource, lane, waits, _seconds(longest), now, now))


@dataclass(frozen=True)
class HeldAt:
    """A hold as a pass writes it (`store._Pass`): reported by `device` (`source: budget`) or measured by the hub's own
    clients (None, `source: hub`, actor `hub`), as of `at` (the report's receipt or the meter's pass)."""

    held: Held
    device: UUID | None
    at: datetime


def write_holds(connection: Any, found: Sequence[HeldAt]) -> None:
    """The defects of one pass of the fold or of the hub's meter (module docstring): every lane with a hold is counted
    - one statement for the whole pass, its keys sorted (`COUNTS`) - and gets its audit row, all appended in one
    `append_audits`. The caller writes every other row of the pass before (`store._Pass.write`): the append takes the
    global audit lock, which is held until the commit and is the last lock a transaction of the hub takes
    (ADR-1452). Nothing for a pass without a hold."""
    rows: list[AuditRow] = []
    lanes: dict[tuple[str, str, str], tuple[int, int, datetime, datetime]] = {}
    for found_at in found:
        item, device, at = found_at.held, found_at.device, found_at.at
        key = (item.identity, item.resource, item.lane)
        waits, longest, first, last = lanes.get(key, (0, 0, at, at))
        lanes[key] = (waits + item.held, max(longest, _seconds(item.longest)), min(first, at), max(last, at))
        rows.append(
            AuditRow(
                at=at,
                actor_kind="hub" if device is None else "device",
                actor_id=device,
                action=ACTION,
                result="ok",
                device_id=device,
                target_kind="github_budget",
                target_id=f"{item.identity}.{item.resource}",
                detail={
                    "source": "hub" if device is None else "budget",
                    "lane": item.lane,
                    "identity": item.identity,
                    "resource": item.resource,
                    "held": item.held,
                    "seconds": _seconds(item.longest),
                },
            )
        )
    if lanes:
        keys = sorted(lanes)
        columns = [[key[index] for key in keys] for index in range(3)]
        figures = [[lanes[key][index] for key in keys] for index in range(4)]
        connection.execute(COUNTS, (*columns, *figures))
    if rows:
        append_audits(connection, rows)


@dataclass(frozen=True)
class SessionWait:
    """A runner's report that operations of a session wait for GitHub's quota until `until` (module docstring)."""

    org: UUID
    wg: UUID
    task: UUID
    session: UUID
    device: UUID
    at: datetime
    until: datetime


def session_wait(connection: Any, found: SessionWait, now: datetime) -> None:
    """The defect of a session's quota wait (module docstring): its audit row and the counter of the lane
    `operation`."""
    seconds = _seconds((found.until - found.at).total_seconds())
    count(connection, ANY, ANY, OPERATION, waits=1, longest=seconds, now=now)
    append_audits(
        connection,
        [
            AuditRow(
                at=now,
                actor_kind="device",
                actor_id=found.device,
                action=ACTION,
                result="ok",
                org_id=found.org,
                wg_id=found.wg,
                task_id=found.task,
                session_id=found.session,
                device_id=found.device,
                target_kind="session",
                target_id=str(found.session),
                detail={
                    "source": "session",
                    "lane": OPERATION,
                    "identity": None,
                    "resource": None,
                    "held": 1,
                    "seconds": seconds,
                },
            )
        ],
    )


def totals(connection: Any, budgets: Sequence[tuple[str, str]]) -> list[tuple[str, str, str, int]]:
    """`(identity, resource, lane, waits)` for the textfile: every counted lane, and a zero line for every lane of each
    budget in `budgets` and for the lane `operation`, so the first wait raises a counter that exists (an alert on
    `increase` never sees the first sample of a new series)."""
    found: dict[tuple[str, str, str], int] = {(ANY, ANY, OPERATION): 0}
    for identity, resource in budgets:
        for lane in view.LANES:
            found[(identity, resource, lane)] = 0
    for identity, resource, lane, waits in connection.execute(TOTALS).fetchall():
        found[(str(identity), str(resource), str(lane))] = int(waits)
    return [(identity, resource, lane, waits) for (identity, resource, lane), waits in sorted(found.items())]
