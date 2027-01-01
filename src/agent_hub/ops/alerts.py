"""The firing alerts on the operations page (ADR-4753 decision 10, 08-monitoring.md section 8.2), for the job `ops.alerts`.

The states are those the job `alerts.evaluate` stored in `hub.alert_state` (ADR-4754); no rule is judged here.

- `alert`: one item per firing series, `critical` red and `warning` yellow. `value` has since when it fires, its labels
  and the name of the device they name. Where more series fire than the hub lists one by one, the rule's own row says so
  (`more_series`): that is a note at the first item of the rule (`value.more`), no further alert.
- `alerts`: the evaluation itself, so "nothing fires" is never confused with "nobody looked". It is green `ok` only while
  the last evaluation holds, had the hub's figures and found nothing that fires. It is grey `unknown` when no evaluation
  holds or the figures were too old for a rule. While an alert fires and nothing is missing, the alerts speak for
  themselves and the line is absent.

An alert whose evaluation has ended stays as the last known one, in grey."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

import psycopg

from agent_hub.alerts import rules
from agent_hub.alerts.figures import labels_of
from agent_hub.alerts.inputs import labels_key
from agent_hub.crypto.encoding import format_time
from agent_hub.ops.store import GREEN, GREY, RED, YELLOW, Item

Connection = psycopg.Connection[Any]

ALERT, EVALUATION = "alert", "alerts"
KINDS = frozenset({ALERT, EVALUATION})
"""The kinds the job `ops.alerts` owns."""
FIRING, OK, UNKNOWN = "firing", "ok", "unknown"
COLOURS = {"critical": RED, "warning": YELLOW}
FIRING_SQL = (
    "SELECT a.rule, a.labels, a.reason, a.since, a.evaluated_at, a.stale_at, coalesce(d.host_name, d.name_hint)"
    " FROM hub.alert_state a LEFT JOIN hub.device d ON d.id = (a.labels ->> 'device')::uuid"
    " WHERE a.listed AND a.state = 'firing' ORDER BY a.rank, a.rule, a.labels"
)
EVALUATED_SQL = (
    "SELECT max(evaluated_at), max(stale_at), coalesce(bool_or(listed AND state = 'no_data' AND reason = %s), false)"
    " FROM hub.alert_state"
)
_BY_ID = {rule.id: rule for rule in rules.RULES}


def _key(rule: str, labels: dict[str, str]) -> str:
    """The key of a series: its labels may be longer than a key, so their digest stands for them."""
    digest = hashlib.sha256(labels_key(labels_of(labels)).encode()).hexdigest()[:16]
    return f"{ALERT}:{rule}:{digest}"


def evaluation_item(
    evaluated_at: datetime | None, stale_at: datetime | None, missing: bool, firing: bool, now: datetime
) -> Item | None:
    """The line of the evaluation (module docstring); None while the alerts speak for themselves."""
    if evaluated_at is None or stale_at is None or stale_at <= now:
        return Item(EVALUATION, EVALUATION, UNKNOWN, GREY, measured_at=evaluated_at)
    if missing:
        return Item(EVALUATION, EVALUATION, UNKNOWN, GREY, measured_at=evaluated_at, stale_at=stale_at)
    if firing:
        return None
    return Item(EVALUATION, EVALUATION, OK, GREEN, measured_at=evaluated_at, stale_at=stale_at)


def items(connection: Connection, now: datetime) -> list[Item]:
    """The firing alerts and the line of the evaluation. A rule that left the catalogue is left out, as on the page of
    the rules."""
    rows = [row for row in connection.execute(FIRING_SQL).fetchall() if row[0] in _BY_ID]
    series = [(_key(row[0], row[1]), row) for row in rows if row[2] != rules.MORE_SERIES]
    first: dict[str, str] = {}
    for key, row in series:
        first[row[0]] = min(key, first.get(row[0], key))
    more = {first.get(row[0]) for row in rows if row[2] == rules.MORE_SERIES}
    found = []
    for key, (name, labels, _reason, since, evaluated_at, stale_at, device) in series:
        rule = _BY_ID[name]
        value: dict[str, Any] = {"since": format_time(since), "labels": labels, "device_name": device}
        if key in more:
            value["more"] = True
        colour = COLOURS[rule.severity] if stale_at > now else GREY
        found.append(
            Item(key, ALERT, FIRING, colour, name, rule.title, value, measured_at=evaluated_at, stale_at=stale_at)
        )
    evaluated = connection.execute(EVALUATED_SQL, (rules.FIGURES_OLD,)).fetchone()
    assert evaluated is not None  # an aggregate has one row, always
    last, end, missing = evaluated
    line = evaluation_item(last, end, missing, bool(found), now)
    return found if line is None else [*found, line]
