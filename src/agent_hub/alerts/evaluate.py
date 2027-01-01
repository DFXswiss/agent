"""One evaluation of the platform's alert rules: from the measured values to the rows of `hub.alert_state` (ADR-4754).

**Rows.** Every rule has one row of its own (`labels` `{}`). A series that violates its rule has a row as well,
`pending` until the violation has lasted the rule's `for`, then `firing`, in the first evaluation where `for` is zero.
The rule's own row carries the worst of these states. A list shows (`listed`) the series that are not in order and, for
a rule without one, the rule's row; `rank` is its place: firing critical, firing warning, pending, no data, in order. A
series that is in order again keeps its row, unlisted; each period in which a row fired is kept once it is over (rule
E-66, `agent_hub.storage.history`). A rule lists at most `SERIES_MAX` series, those already listed first, then the
worst; with more, the rule's own row is listed too (`more_series`).

**No data is never in order.** A rule the hub does not evaluate, or whose input is missing or old, is `no_data` with its
reason, and its series are listed no more. `stale_at` is `STALE_SECONDS` after the evaluation: a reader shows a row that
was not evaluated again by then as unknown, whatever its state. After such a gap a pending violation starts anew,
because nobody knows whether it lasted; a firing one that is still violated goes on.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal

from agent_hub.alerts import rules
from agent_hub.alerts.figures import Labels, Series, labels_of
from agent_hub.alerts.inputs import labels_key

State = Literal["ok", "pending", "firing", "no_data"]
STALE_SECONDS = 150
"""An evaluation holds for two and a half intervals of the job."""
SERIES_MAX = 20
RULE_ROW = "{}"
Key = tuple[str, str]
"""The rule and the labels of a row."""


@dataclass(frozen=True)
class Row:
    """One row of `hub.alert_state`."""

    rule: str
    labels: str
    state: State
    rank: int
    listed: bool
    since: datetime
    value: float | None
    reason: str | None
    evaluated_at: datetime
    stale_at: datetime

    @property
    def key(self) -> Key:
        return (self.rule, self.labels)

    @property
    def shown(self) -> tuple[object, ...]:
        """What a reader is told anew: a change of it is an event, a new value or time of evaluation is none."""
        return (self.state, self.listed, self.reason, self.since)


def rank(state: State, severity: rules.Severity) -> int:
    """The place of a row in the list (module docstring)."""
    if state == "firing":
        return 0 if severity == "critical" else 1
    return {"pending": 2, "no_data": 3, "ok": 4}[state]


class _Pass:
    """The rows of one evaluation at `now`, from the rows before."""

    def __init__(self, before: Mapping[Key, Row], now: datetime) -> None:
        self.before, self.now = before, now
        self.rows: list[Row] = []

    def add(
        self,
        rule: rules.Rule,
        labels: str,
        state: State,
        *,
        listed: bool,
        since: datetime | None = None,
        value: float | None = None,
        reason: str | None = None,
    ) -> None:
        """One row; it holds its state `since` then, by default as long as the row before had it."""
        if since is None:
            last = self.before.get((rule.id, labels))
            since = last.since if last is not None and last.state == state else self.now
        self.rows.append(
            Row(
                rule.id,
                labels,
                state,
                rank(state, rule.severity),
                listed,
                since,
                value,
                reason,
                self.now,
                self.now + timedelta(seconds=STALE_SECONDS),
            )
        )

    def listed_series(self, rule: rules.Rule) -> dict[str, Row]:
        """The series of `rule` that were not in order in the evaluation before."""
        return {row.labels: row for row in self.before.values() if row.rule == rule.id and _active(row)}

    def no_data(self, rule: rules.Rule, reason: str) -> None:
        self.add(rule, RULE_ROW, "no_data", listed=True, reason=reason)
        for labels in self.listed_series(rule):
            self.add(rule, labels, "no_data", listed=False, reason=reason)

    def measured(self, rule: rules.Rule, series: Series) -> None:
        """The rows of a rule whose series have the values `series`."""
        active = self.listed_series(rule)
        sign = -1 if rule.operator == "gt" else 1
        violated = {labels_key(labels): value for labels, value in series.items() if rule.violated(value)}
        chosen = sorted(violated, key=lambda key: (key not in active, sign * violated[key], key))[:SERIES_MAX]
        states: set[State] = set()
        for key in chosen:
            state, since = self._violated(rule, active.get(key))
            states.add(state)
            self.add(rule, key, state, listed=True, since=since, value=violated[key])
        for key in active.keys() - set(chosen):
            self.add(rule, key, "ok", listed=False)
        worst: State = "firing" if "firing" in states else "pending" if states else "ok"
        more = len(violated) > SERIES_MAX
        self.add(
            rule,
            RULE_ROW,
            worst,
            listed=more or not chosen,
            value=min(series.values(), key=lambda value: sign * value) if series else None,
            reason=rules.MORE_SERIES if more else None,
        )

    def _violated(self, rule: rules.Rule, last: Row | None) -> tuple[State, datetime]:
        """The state of a violated series and since when it has it."""
        if last is not None and last.state == "firing":
            return "firing", last.since
        since = last.since if last is not None and last.stale_at >= self.now else self.now
        if (self.now - since).total_seconds() >= rule.for_seconds:
            return "firing", self.now
        return "pending", since


def _active(row: Row) -> bool:
    return row.labels != RULE_ROW and row.listed


def evaluate(
    catalogue: Iterable[rules.Rule], inputs: rules.Inputs, before: Mapping[Key, Row], now: datetime
) -> list[Row]:
    """The rows of every rule of `catalogue` at `now` (module docstring). A rule that left the catalogue is listed no
    more."""
    found = _Pass(before, now)
    known = set()
    for rule in catalogue:
        known.add(rule.id)
        if rule.measure is None:
            assert rule.missing is not None  # a rule has one of the two
            found.no_data(rule, rule.missing)
            continue
        try:
            series = rule.measure(inputs)
        except rules.NoData as missing:
            found.no_data(rule, missing.reason)
        else:
            found.measured(rule, _named(series))
    end = now + timedelta(seconds=STALE_SECONDS)
    gone = [row for row in before.values() if row.listed and row.rule not in known]
    return [*found.rows, *(replace(row, listed=False, evaluated_at=now, stale_at=end) for row in gone)]


def over(row: Row, now: datetime) -> Row:
    """The row of a series whose violation ended and that no list shows any more."""
    return Row(row.rule, row.labels, "ok", 4, False, now, None, None, now, now + timedelta(seconds=STALE_SECONDS))


def unknown(catalogue: Iterable[rules.Rule], now: datetime) -> list[Row]:
    """A row without data for each rule of `catalogue` that was not evaluated yet. It has ended as soon as it is
    stored, so every reader shows the evaluation as unknown until the first whole one."""
    rows = evaluate(catalogue, rules.Inputs(None, {}, rules.Devices()), {}, now)
    return [replace(row, stale_at=now + timedelta(milliseconds=1)) for row in rows]


def _named(series: Series) -> dict[Labels, float]:
    """A rule of one series names it by its rule: the empty labels are the rule's own row."""
    return {labels or (("scope", "platform"),): value for labels, value in series.items()}


def changed(before: Mapping[Key, Row], rows: Collection[Row]) -> bool:
    """A reader of the list is told something new: a row appeared, left the list or changed its state or reason."""
    for row in rows:
        last = before.get(row.key)
        if (last is None and row.listed) or (last is not None and last.shown != row.shown):
            return True
    return False


# --- store -----------------------------------------------------------------------------------------------------------

DEVICE_ID = (
    "CASE WHEN a.labels ->> 'device' ~ '^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$'"
    " THEN (a.labels ->> 'device')::uuid END"
)
"""The device a row `a` of `hub.alert_state` names, for a join: null for a label that is no ID, which fails nothing."""
LOAD = (
    "SELECT rule, labels, state, rank, listed, since, value, reason, evaluated_at, stale_at"
    " FROM hub.alert_state WHERE listed OR labels = '{}'"
)
STORE = (
    "INSERT INTO hub.alert_state (rule, labels, state, rank, listed, since, value, reason, evaluated_at, stale_at)"
    " SELECT r, l::jsonb, s, k, i, a, v, w, e, t FROM unnest(%s::text[], %s::text[], %s::text[], %s::smallint[],"
    " %s::boolean[], %s::timestamptz[], %s::float8[], %s::text[], %s::timestamptz[], %s::timestamptz[])"
    " AS n (r, l, s, k, i, a, v, w, e, t)"
    " ON CONFLICT (rule, labels) DO UPDATE SET state = excluded.state, rank = excluded.rank,"
    " listed = excluded.listed, since = excluded.since, value = excluded.value, reason = excluded.reason,"
    " evaluated_at = excluded.evaluated_at, stale_at = excluded.stale_at"
)


def load(connection: Any) -> dict[Key, Row]:
    """The rules' own rows and the listed ones."""
    found = (Row(rule, labels_key(labels_of(labels)), *rest) for rule, labels, *rest in connection.execute(LOAD))
    return {row.key: row for row in found}


def store(connection: Any, rows: Collection[Row]) -> None:
    """Write the rows of one evaluation, each key once."""
    if rows:
        columns = [
            (r.rule, r.labels, r.state, r.rank, r.listed, r.since, r.value, r.reason, r.evaluated_at, r.stale_at)
            for r in rows
        ]
        connection.execute(STORE, [list(column) for column in zip(*columns, strict=True)])
