"""The firing alerts on the operations page (ADR-4753 decision 10, 08-monitoring.md section 8.2), for the job
`ops.alerts`.

The states are those the jobs `alerts.evaluate` and `alerts.connections` stored in `hub.alert_state` (ADR-4754); no rule
is judged here.

- `alert`: one item per firing series, `critical` red and `warning` yellow. `value` has since when it fires, its labels
  and the name of the device they name. Where more series fire than the hub lists one by one, the rule's own row says so
  (`more_series`): that is a note at the first item of the rule (`value.more`), no further alert.
- `alerts`: the evaluation itself, so "nothing fires" is never confused with "nobody looked". Only the rules the hub
  measures (`Rule.measure`) decide it, each by its own row, and it is as old as the oldest of these rows: one rule
  evaluated again never makes the others look current. The newest of them goes with it (`Item.latest_at`), so the line
  no longer holds once the clock is set back to before one of them. It is green `ok` only while the row of every measured rule
  holds, each was judged and nothing fires. It is grey `unknown` when one of these rows does not hold - it has ended or
  is dated in the future -, and while there is none. It is grey `not_judged` while they hold and a measured rule has no
  row yet or a listed one that is `no_data`, for whatever reason - its figures were too old, it has no series or no
  history yet: such a rule was not judged, so nobody knows that it does not fire. `value` then says how many of how many
  measured rules that are (`not_judged`, `rules`). A rule whose missing series means that all is well is stored as in
  order by the evaluation itself (`agent_hub.alerts.rules`) and is none of them. While an alert fires and every
  measured rule was judged, the alerts speak for themselves and the line is absent.
- A rule without a measure in the hub is measured elsewhere, by the device or by the monitoring of the CI, and is
  `no_data` here for good. It decides nothing about the line, and the line does not hide it: `value.elsewhere` is the
  number of these rules in every state of the line. It is a note, no state.

An alert whose evaluation does not hold stays as the last known one, in grey.

An evaluation has PostgreSQL's time, and this job runs right after it: one dated less than
`agent_hub.ops.store.AHEAD_SECONDS` after the time of this pass is fresh and counts as made now. One dated later is from
before the clock was set back, so nobody knows how old it is, and it keeps its time."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import datetime
from typing import Any

import psycopg

from agent_hub.alerts import rules
from agent_hub.alerts.evaluate import DEVICE_ID
from agent_hub.alerts.figures import labels_of
from agent_hub.alerts.inputs import labels_key
from agent_hub.crypto.encoding import format_time
from agent_hub.ops.store import GREEN, GREY, RED, YELLOW, Item, holds

Connection = psycopg.Connection[Any]

ALERT, EVALUATION = "alert", "alerts"
KINDS = frozenset({ALERT, EVALUATION})
"""The kinds the job `ops.alerts` owns."""
FIRING, OK, UNKNOWN, NOT_JUDGED, NO_DATA = "firing", "ok", "unknown", "not_judged", "no_data"
COLOURS = {"critical": RED, "warning": YELLOW}
STATES_SQL = (
    "SELECT a.rule, a.labels, a.listed, a.state, a.reason, a.since, a.evaluated_at, a.stale_at,"
    " coalesce(d.host_name, d.name_hint)"
    f" FROM hub.alert_state a LEFT JOIN hub.device d ON a.state = 'firing' AND d.id = {DEVICE_ID}"
    " WHERE a.listed OR a.labels = '{}' ORDER BY a.rank, a.rule, a.labels"
)
"""Every listed row and every rule's own one. One statement, for an evaluation may commit between two: the firing alerts
and the line of the evaluation are of the same pass of it, so never both missing."""
_BY_ID = {rule.id: rule for rule in rules.RULES}
MEASURED = frozenset(rule.id for rule in rules.RULES if rule.measure is not None)
"""The rules the hub measures itself; only they can keep the line of the evaluation from being green."""
ELSEWHERE = len(rules.RULES) - len(MEASURED)
"""How many rules of the catalogue the hub does not measure."""


def _key(rule: str, labels: dict[str, str]) -> str:
    """The key of a series: its labels may be longer than a key, so their digest stands for them."""
    digest = hashlib.sha256(labels_key(labels_of(labels)).encode()).hexdigest()[:16]
    return f"{ALERT}:{rule}:{digest}"


def evaluation_item(
    own: Sequence[tuple[datetime, datetime]], not_judged: int, firing: bool, now: datetime
) -> Item | None:
    """The line of the evaluation (module docstring); None while the alerts speak for themselves. `own` is when each
    measured rule was evaluated and until when that holds, `not_judged` is the number of measured rules the evaluation
    could not judge."""
    note = {"elsewhere": ELSEWHERE}
    oldest = min((made for made, _end in own), default=None)
    if oldest is None or not all(holds(made, end, now) for made, end in own):
        return Item(EVALUATION, EVALUATION, UNKNOWN, GREY, value=note, measured_at=oldest)
    if firing and not not_judged:
        return None
    state, colour = (NOT_JUDGED, GREY) if not_judged else (OK, GREEN)
    return Item(
        EVALUATION,
        EVALUATION,
        state,
        colour,
        value={"not_judged": not_judged, "rules": len(MEASURED), **note} if not_judged else note,
        measured_at=min(oldest, now),
        stale_at=min(end for _made, end in own),
        latest_at=max(made for made, _end in own),
    )


def items(connection: Connection, now: datetime) -> list[Item]:
    """The firing alerts and the line of the evaluation. A rule that left the catalogue is left out, as on the page of
    the rules."""
    states = [row for row in connection.execute(STATES_SQL).fetchall() if row[0] in _BY_ID]
    rows = [(row[0], row[1], *row[4:]) for row in states if row[2] and row[3] == FIRING]
    series = [(_key(row[0], row[1]), row) for row in rows if row[2] != rules.MORE_SERIES]
    first: dict[str, str] = {}
    for key, row in series:
        first[row[0]] = min(key, first.get(row[0], key))
    more = {first.get(row[0]) for row in rows if row[2] == rules.MORE_SERIES}
    found = []
    for key, (name, labels, _reason, since, evaluated_at, stale_at, device) in series:
        rule, current = _BY_ID[name], holds(evaluated_at, stale_at, now)
        value: dict[str, Any] = {"since": format_time(since), "labels": labels, "device_name": device}
        if key in more:
            value["more"] = True
        colour, made_at = (COLOURS[rule.severity], min(evaluated_at, now)) if current else (GREY, evaluated_at)
        found.append(Item(key, ALERT, FIRING, colour, name, rule.title, value, measured_at=made_at, stale_at=stale_at))
    own = [row for row in states if row[0] in MEASURED and not row[1]]  # the rules' own rows, which have no label
    judged = {row[0] for row in own} - {row[0] for row in states if row[2] and row[3] == NO_DATA}
    line = evaluation_item([(row[6], row[7]) for row in own], len(MEASURED - judged), bool(rows), now)
    return found if line is None else [*found, line]
