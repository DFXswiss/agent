"""U-HUB-usage (the order of the readings against a model of its own): what the hub shows of a subscription after any
reports in any order is what a list of all of them says, whether its reading is kept with its owner or with its record.

`Model` keeps every report and looks at all of them for each answer; it shares nothing with
`agent_hub.subscriptions.order`, which keeps one state and changes it. `Subscription` gives the same reports to the
hub's own functions. The reports are complete, partial, cut at the most windows one may name, refused, late and of equal
times; between them the record moves, and the hub from before the stored times writes its rows (`Former`), before the
migration as after a rollback."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import permutations
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.credentials.records import SUBSCRIPTION
from agent_hub.models import quotas
from agent_hub.models.own_quotas import own_quotas
from agent_hub.subscription_kinds import BY_KIND
from agent_hub.subscriptions import order, store
from agent_hub.subscriptions.reported import by_owner
from tests.platform.hub.seeding import storing
from tests.platform.hub.usage.support import Meter
from tests.platform.kind_cases import each_kind

FIVE, WEEK, FABLE = "five_hour", "seven_day", "weekly:Fable"
COMPLETE, PARTIAL, CUT, REFUSED = "complete", "partial", "cut", "refused"
MOST = 16
"""The windows of a cut report: the most the contract allows in one."""
Used = dict[str, float]
Report = tuple[int, str, Used]
"""The minute of the observation, its sort and the use of the windows it names."""
KEPT = {33.333333333: 33.333332, 99.999999: 100.0}
"""What the hub keeps of a use with more digits than single precision has; any other one stays as it is."""
USES = (10, 50, 100, 33.3, 99.9999, *KEPT)
EITHER = pytest.mark.parametrize("named", [False, True], ids=["own", "named"])

REPORTS: tuple[Report, ...] = (
    (1, COMPLETE, {FIVE: 10, WEEK: 100}),
    (2, PARTIAL, {FIVE: 100}),
    (2, COMPLETE, {FIVE: 99.999999, FABLE: 40}),
    (3, REFUSED, {}),
    (3, COMPLETE, {WEEK: 99.999999}),
    (4, CUT, {FIVE: 33.333333333}),
)
"""Two of them at one time twice: two readings whose uses are kept as one, a refusal and a reading."""


def _of(minute: int) -> int:
    """The device that measured at a minute: one of two, so that reports of one time are of one device."""
    return minute % 2


def _filled(sort: str, used: Used) -> Used:
    """The windows of a report; a cut one names as many as a report may."""
    if sort != CUT:
        return used
    return used | {f"weekly:Model{number:02}": 1 for number in range(MOST - len(used))}


@dataclass
class Row:
    """A window as the hub stores it: its use, and the minute and the device it was observed at."""

    used: float
    minute: int
    device: int


def _rows(minute: int, sort: str, used: Used) -> dict[str, Row]:
    """The windows of a report as the hub shows them once it kept them."""
    return {name: Row(KEPT.get(value, value), minute, _of(minute)) for name, value in _filled(sort, used).items()}


@dataclass
class Model:
    """Every observation that counts, as `(minute, complete, windows)`, a refusal with None."""

    with_owner: bool
    seen: list[tuple[int, bool, dict[str, Row] | None]] = field(default_factory=list)
    hidden: dict[str, Row] = field(default_factory=dict)
    """Rows the former hub left beside the newest device's, which it did not show."""

    def newest(self) -> tuple[int, bool]:
        """The minute of the newest observation and whether it worked; at one time a reading goes before a refusal."""
        return max((minute, windows is not None) for minute, _complete, windows in self.seen)

    def floor(self) -> int | None:
        return max((minute for minute, complete, _windows in self.seen if complete), default=None)

    def standing(self) -> dict[str, Row]:
        """Of each window the newest naming that no later complete reading or refusal followed, else the higher use."""
        if not self.seen or not self.newest()[1]:
            return {}
        floor, best = self.floor() or 0, dict[str, tuple[int, float, Row]]()
        for minute, _complete, windows in self.seen:
            for name, row in (windows or {}).items():
                if minute >= floor and (name not in best or (minute, row.used) > best[name][:2]):
                    best[name] = (minute, row.used, row)
        return {name: row for name, (_minute, _used, row) in best.items()}

    def state(self) -> object:
        """All that the hub stores: a report that changes nothing of it leaves its rows alone, the hidden ones too."""
        return self.seen and self.newest(), self.floor(), self.standing()

    def shown(self) -> tuple[bool, Used] | None:
        """Whether the reading is refused and the windows it shows; None before the first one."""
        if not self.seen:
            return None
        return not self.newest()[1], {name: row.used for name, row in self.standing().items()}

    def usable(self) -> tuple[bool, bool]:
        """Whether the windows leave the subscription usable at all, and for the one model with a week of its own."""
        full = {name for name, row in self.standing().items() if row.used >= 100}
        return not full & {FIVE, WEEK}, not full & {FIVE, WEEK, FABLE}

    def report(self, minute: int, sort: str, used: Used) -> None:
        """A report under the hub of now."""
        before = self.state()
        named = _rows(minute, sort, used)
        self.seen.append((minute, sort in {COMPLETE, REFUSED}, None if sort == REFUSED else named))
        if before != self.state():
            self.hidden = {}

    def moved(self, with_owner: bool) -> None:
        """A record names one device, that of its newest reading, so the windows are all of it afterwards."""
        rows = self.standing()
        if with_owner and rows:
            device = max((row.minute, row.device) for row in rows.values())[1]
            for _minute, _complete, windows in self.seen:
                for row in (windows or {}).values():
                    row.device = device
        self.with_owner, self.hidden = with_owner, {}

    def former(self, minute: int, sort: str, used: Used) -> None:
        """A report under the hub from before the stored times (`Former`). What it changed is one whole reading of its
        newest time from then on; what it left alone stays what it was."""
        named = _rows(minute, sort, used)
        before = self.standing() | self.hidden
        refused = self.newest()[0] if self.seen and not self.newest()[1] else None
        if not self.with_owner:
            if self.seen and minute < self.newest()[0]:
                return
            rows = named
            if self.seen and refused is None and sort != REFUSED:
                same = {name: row.used for name, row in before.items()} == {
                    name: row.used for name, row in rows.items()
                }
                if same and minute == self.newest()[0]:
                    return
            self.seen = [(minute, True, None if sort == REFUSED else rows)]
            return
        if sort == REFUSED:
            rows = {name: row for name, row in before.items() if row.minute > minute}
            refused = None if rows else max(minute, refused or 0)
        elif refused is not None and minute < refused:
            return
        else:
            rows, refused = dict(before), None
            for name, row in named.items():
                if name not in rows or rows[name].minute <= minute:
                    rows[name] = row
        if refused is not None:
            self.seen, self.hidden = [(refused, True, None)], {}
        elif rows != before:
            first = min(rows, key=lambda name: (-rows[name].minute, name))
            shown = {name: row for name, row in rows.items() if row.device == rows[first].device}
            self.seen = [(rows[first].minute, True, shown)]
            self.hidden = {name: row for name, row in rows.items() if name not in shown}


class Former:
    """The statements of the hub from before the stored times: a report not older than the stored one replaces it, with
    the owner window by window; neither the times nor the mark are written."""

    RECORD = (
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (credential_id) DO UPDATE SET windows = EXCLUDED.windows,"
        " unreadable = EXCLUDED.unreadable, fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id"
        " WHERE hub.subscription_quota.fetched_at <= EXCLUDED.fetched_at"
    )
    WINDOW = (
        'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, fetched_at, device_id)'
        ' VALUES (%s, %s, %s, %s, %s) ON CONFLICT (owner_id, "window") DO UPDATE SET'
        " used_percent = EXCLUDED.used_percent, fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id"
        " WHERE hub.quota_snapshot.fetched_at <= EXCLUDED.fetched_at"
    )
    DROP = "DELETE FROM hub.quota_snapshot WHERE owner_id = %s AND fetched_at <= %s"
    REFUSED = (
        "INSERT INTO hub.quota_unreadable AS q (owner_id, since, refused_at, device_id) SELECT %s, %s, %s, %s"
        " WHERE NOT EXISTS (SELECT 1 FROM hub.quota_snapshot s WHERE s.owner_id = %s)"
        " ON CONFLICT (owner_id) DO UPDATE SET refused_at = GREATEST(q.refused_at, EXCLUDED.refused_at)"
    )
    END = "DELETE FROM hub.quota_unreadable WHERE owner_id = %s AND refused_at <= %s"
    STILL = "SELECT 1 FROM hub.quota_unreadable WHERE owner_id = %s"


class Subscription:
    """One subscription of the writer and its reading in the hub's tables, in the test's own transaction."""

    def __init__(self, meter: Meter, kind: str, named: bool) -> None:
        meter.login(meter.scene.writer, kind)
        self.kind, self.named = kind, named
        self.now: datetime = meter.hub.clock()
        self.owner = UUID(meter.scene.writer.id)
        self.devices = UUID(meter.low.id), UUID(meter.high.id)
        self.connection: Any = None
        if named:
            meter.execute("UPDATE hub.credential SET is_primary = false WHERE owner_id = %s", self.owner)
        [(self.record,)] = meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s", self.owner)
        self.primary = not named

    @property
    def with_owner(self) -> bool:
        return by_owner(self.kind, self.primary)

    def at(self, minute: int) -> datetime:
        return self.now - timedelta(minutes=30 - minute)

    def report(self, minute: int, sort: str, used: Used) -> None:
        at, device, named = self.at(minute), self.devices[_of(minute)], _filled(sort, used)
        whole = sort == COMPLETE
        if sort == CUT and self.kind == SUBSCRIPTION:
            whole = order.complete(list(named), family=None, account_ref="a" * 64, platform=lambda: False)
        if self.with_owner:
            if sort == REFUSED:
                order.refused(self.connection, self.owner, at, device)
            else:
                windows = [(name, value, None, None) for name, value in named.items()]
                order.worked(self.connection, self.owner, at, device, windows, whole=whole)
            return
        kept: dict[str, Any] = {"owner": self.owner, "fetched_at": at, "device": device}
        kept["windows"] = None if sort == REFUSED else _listed(named)
        if self.kind == SUBSCRIPTION:
            whole_at = at if whole else None
            store.store_reading(self.connection, subscription=self.record, whole_at=whole_at, **kept)
        else:
            record, family = self.record if self.named else None, BY_KIND[self.kind].family
            store.store_family_reading(self.connection, family=family, record=record, whole=whole, **kept)

    def former(self, minute: int, sort: str, used: Used) -> None:
        at, device, named, run = (
            self.at(minute),
            self.devices[_of(minute)],
            _filled(sort, used),
            self.connection.execute,
        )
        if not self.with_owner:
            windows = None if sort == REFUSED else Jsonb(_listed(named))
            run(Former.RECORD, (self.record, self.owner, windows, sort == REFUSED, at, device))
        elif sort == REFUSED:
            run(Former.DROP, (self.owner, at))
            run(Former.REFUSED, (self.owner, at, at, device, self.owner))
        else:
            run(Former.END, (self.owner, at))
            if run(Former.STILL, (self.owner,)).fetchone() is None:
                for name, value in named.items():
                    run(Former.WINDOW, (self.owner, name, value, at, device))

    def move(self) -> None:
        """The record gets a use of its own, or becomes the primary one again."""
        self.primary = not self.primary
        self.connection.execute("UPDATE hub.credential SET is_primary = %s WHERE id = %s", (self.primary, self.record))
        carried = store.carry_back if self.primary else store.carry
        carried(self.connection, self.record, self.owner, self.kind, self.now)

    def shown(self) -> tuple[tuple[bool, Used] | None, tuple[bool, bool]]:
        """What the list of the subscriptions shows, and whether that leaves the subscription usable. `GET
        /v1/me/quotas` shows the same windows of a primary record."""
        reading = store.reading_of(self.connection, self.record, self.owner, self.with_owner)
        windows = [] if reading is None else reading["windows"]
        found = {item["window"]: item["used_percent"] for item in windows}
        if self.primary:
            [entry] = [
                entry
                for entry in own_quotas(self.connection, self.owner, self.now)[0]
                if entry["provider"] == BY_KIND[self.kind].family
            ]
            assert {item["window"]: item["used_percent"] for item in entry["windows"]} == found
            assert (entry["unreadable"] is not None) is (reading is not None and reading["unreadable"])
        usable = tuple(quotas.subscription_state(windows, self.now, fable=fable) is None for fable in (False, True))
        return None if reading is None else (reading["unreadable"], found), (usable[0], usable[1])


def _listed(used: Used) -> list[dict[str, Any]]:
    return [
        {"window": name, "used_percent": value, "resets_at": None, "severity": None} for name, value in used.items()
    ]


class Undo(Exception):
    """No error: it ends one sequence and takes back what it stored."""


@each_kind()
@EITHER
def test_four_reports_leave_what_the_model_says_in_every_order(
    meter: Meter, subscription_kind: str, named: bool
) -> None:
    """Every four of the reports in all of their orders: the same windows and the same usability."""
    subscription = Subscription(meter, subscription_kind, named)
    left: dict[frozenset[int], object] = {}
    with storing(meter.hub.pool) as subscription.connection:
        for arrived in permutations(range(len(REPORTS)), 4):
            model = Model(subscription.with_owner)
            try:
                with subscription.connection.transaction():
                    for index in arrived:
                        subscription.report(*REPORTS[index])
                        model.report(*REPORTS[index])
                        assert subscription.shown() == (model.shown(), model.usable()), arrived
                    raise Undo
            except Undo:
                pass
            assert left.setdefault(frozenset(arrived), model.shown()) == model.shown(), arrived


Step = tuple[str, Report | None]


def _steps(chosen: random.Random, moves: bool) -> list[Step]:
    """Reports under the hub of now, spells of the former hub (also at the start: the rows of before the migration) and
    moves."""
    steps: list[Step] = []
    former = chosen.random() < 0.4
    for _ in range(chosen.randint(4, 9)):
        former = former if chosen.random() < 0.7 else not former
        if moves and chosen.random() < 0.15:
            steps.append(("move", None))
        sort = chosen.choices([COMPLETE, PARTIAL, CUT, REFUSED], [5, 4, 1, 2])[0]
        names = chosen.sample([FIVE, WEEK, FABLE], chosen.randint(1, 3))
        used = {} if sort == REFUSED else {name: chosen.choice(USES) for name in names}
        steps.append(("former" if former else "report", (chosen.randint(1, 8), sort, used)))
    return steps


@each_kind()
@EITHER
def test_a_rollback_and_a_move_leave_what_the_model_says(meter: Meter, subscription_kind: str, named: bool) -> None:
    """Drawn once and for all by the seed: 150 sequences for each way a reading is kept."""
    chosen = random.Random(f"{subscription_kind} {named}")
    subscription = Subscription(meter, subscription_kind, named)
    moves = by_owner(subscription_kind, True)
    with storing(meter.hub.pool) as subscription.connection:
        for _ in range(150):
            steps, primary = _steps(chosen, moves), subscription.primary
            model = Model(subscription.with_owner)
            try:
                with subscription.connection.transaction():
                    for done, (what, report) in enumerate(steps, 1):
                        if report is None:
                            subscription.move()
                            model.moved(subscription.with_owner)
                        else:
                            getattr(subscription, what)(*report)
                            getattr(model, what)(*report)
                        assert subscription.shown() == (model.shown(), model.usable()), steps[:done]
                    raise Undo
            except Undo:
                subscription.primary = primary
