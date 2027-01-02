"""U-HUB-usage (the order of the readings, `agent_hub.subscriptions.order`): the reports of a subscription leave the
state its rule names in every order they arrive in, whether its reading is kept with its owner or with its record:
whether it is readable, since when not, and which windows stand after complete and partial readings."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from itertools import permutations
from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials.records import SUBSCRIPTION
from agent_hub.crypto.encoding import format_time
from agent_hub.subscription_kinds import BY_KIND
from agent_hub.subscriptions import order, outcomes, store
from agent_hub.subscriptions.reported import by_owner
from agent_runner.relay.wires import WINDOW_HEADERS
from tests.platform.hub.events.support import Json
from tests.platform.hub.kept import history
from tests.platform.hub.seeding import storing
from tests.platform.hub.usage.support import Meter, window
from tests.platform.hub.usage.test_central_measurement import joined
from tests.platform.kind_cases import KINDS, each_kind

Report = tuple[int, bool]
"""The minute a device observed the subscription at and whether the reading worked."""
WORKED, REFUSED = True, False
EITHER = pytest.mark.parametrize("named", [False, True], ids=["own", "named"])
"""The owner's own login without its ID, and a record its ID names."""


def _always(minute: int | None) -> Callable[[Sequence[Report]], int | None]:
    return lambda _arrived: minute


CASES: dict[str, tuple[tuple[Report, ...], Callable[[Sequence[Report]], int | None]]] = {
    # the case of the review: a reading that worked interrupts the refusal, whenever it arrives
    "worked between": (((1, REFUSED), (2, WORKED), (3, REFUSED)), _always(3)),
    "worked last": (((1, REFUSED), (2, REFUSED), (3, WORKED)), _always(None)),
    "refused between": (((1, WORKED), (2, REFUSED), (3, WORKED)), _always(None)),
    "worked twice, then refused": (((1, WORKED), (2, WORKED), (3, REFUSED)), _always(3)),
    # a late refusal never moves the start back: what lay between the two is not known
    "worked first": (
        ((1, WORKED), (2, REFUSED), (3, REFUSED)),
        lambda arrived: next(minute for minute, worked in arrived if not worked),
    ),
    "refused only": (((1, REFUSED), (2, REFUSED), (3, REFUSED)), lambda arrived: arrived[0][0]),
    # at one time the reading that worked goes first
    "both at once": (((1, REFUSED), (1, WORKED)), _always(None)),
    "both at the start": (((1, REFUSED), (1, WORKED), (2, REFUSED)), _always(2)),
    "both at the end": (((1, REFUSED), (2, REFUSED), (2, WORKED)), _always(None)),
}
"""The reports and the minute the refusal starts at for the order they arrived in, None while it is readable."""


FIVE, WEEK, FABLE = "five_hour", "seven_day", "weekly:Fable"
WHOLE, PART = True, False
"""A reading of the usage document, and one of the windows an answer of the provider named."""
Windows = dict[str, float]
Usable = tuple[bool, bool | None]
CUT = [f"weekly:Model{number:02}" for number in range(order.NAMED_AT_MOST)]

SETS: dict[str, tuple[tuple[tuple[int, bool, Windows], ...], Windows, tuple[bool, bool]]] = {
    # the case of the review: the provider no longer names the used-up week
    "a complete one leaves a window out": (
        ((1, WHOLE, {FIVE: 10, WEEK: 100}), (2, WHOLE, {FIVE: 20})),
        {FIVE: 20},
        (True, True),
    ),
    "a partial one leaves a window out": (
        ((1, WHOLE, {FIVE: 10, WEEK: 100}), (2, PART, {FIVE: 20})),
        {FIVE: 20, WEEK: 100},
        (False, False),
    ),
    "a partial one never names the week of a model": (
        ((1, WHOLE, {FIVE: 10, WEEK: 40, FABLE: 100}), (2, PART, {FIVE: 20, WEEK: 50})),
        {FIVE: 20, WEEK: 50, FABLE: 100},
        (True, False),
    ),
    "a partial one between two complete ones": (
        ((1, WHOLE, {FIVE: 10}), (2, PART, {WEEK: 100}), (3, WHOLE, {FIVE: 20})),
        {FIVE: 20},
        (True, True),
    ),
    "a partial one after a window went": (
        ((1, WHOLE, {FIVE: 10, WEEK: 100}), (2, WHOLE, {FIVE: 20}), (3, PART, {FIVE: 30})),
        {FIVE: 30},
        (True, True),
    ),
    "a partial one brings a window": (
        ((1, WHOLE, {FIVE: 10, WEEK: 10}), (2, WHOLE, {FIVE: 20}), (3, PART, {WEEK: 100})),
        {FIVE: 20, WEEK: 100},
        (False, False),
    ),
    "a complete one between two partial ones": (
        ((1, PART, {FIVE: 100, WEEK: 90}), (2, WHOLE, {FIVE: 30, FABLE: 60}), (3, PART, {FIVE: 40})),
        {FIVE: 40, FABLE: 60},
        (True, True),
    ),
    "partial ones alone": (
        ((1, PART, {FIVE: 10, WEEK: 100}), (2, PART, {FIVE: 20})),
        {FIVE: 20, WEEK: 100},
        (False, False),
    ),
    # at one time the higher use stands, whichever arrives first and whichever is the complete one
    "two complete ones at one time": (
        ((1, WHOLE, {FIVE: 100, WEEK: 40}), (1, WHOLE, {FIVE: 30, WEEK: 60})),
        {FIVE: 100, WEEK: 60},
        (False, False),
    ),
    "a complete and a partial one at one time": (
        ((1, WHOLE, {FIVE: 30, FABLE: 10}), (1, PART, {FIVE: 20, WEEK: 100})),
        {FIVE: 30, WEEK: 100, FABLE: 10},
        (False, False),
    ),
    # 99.999999 is kept as 100 whichever of the two arrives first
    "two uses that are kept as one": (
        ((1, WHOLE, {FIVE: 99.999999, WEEK: 33.333333333}), (1, WHOLE, {FIVE: 100, WEEK: 33.333332})),
        {FIVE: 100, WEEK: 33.333332},
        (False, False),
    ),
    "a use of more digits than are kept": (
        ((1, WHOLE, {FIVE: 5}), (2, WHOLE, {FIVE: 33.3, WEEK: 99.999999})),
        {FIVE: 33.3, WEEK: 100},
        (False, False),
    ),
    "a use below 100 that is kept as it is": (
        ((1, WHOLE, {FIVE: 99.9999}), (1, WHOLE, {FIVE: 33.333333333})),
        {FIVE: 99.9999},
        (True, True),
    ),
}
"""The readings with the use of their windows, the windows that stand after them, and whether the subscription is then
usable at all and for the one model with a week of its own."""
PARTIAL = [name for name, (readings, _windows, _usable) in SETS.items() if any(not whole for _, whole, _ in readings)]
RELAYING = [kind for kind in KINDS if by_owner(kind, True)]
"""The kinds whose provider names windows in its answers; of any other one every reading is complete."""


class Reports:
    """The reports of the writer's one subscription and what the hub keeps after them."""

    def __init__(self, meter: Meter, kind: str, named: bool) -> None:
        self.meter, self.writer = meter, meter.scene.writer
        self.now = meter.hub.clock()
        self.kind, self.device = kind, meter.low
        self.with_owner = by_owner(kind, not named)
        meter.login(self.writer, kind)
        self.names: Json = {} if by_owner(kind, True) else {"family": BY_KIND[kind].family}
        if named:
            meter.execute("UPDATE hub.credential SET is_primary = false WHERE owner_id = %s", self.writer.id)
            [(record,)] = meter.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s", self.writer.id)
            self.names["subscription_id"] = record

    def at(self, minute: int) -> Any:
        return self.now - timedelta(minutes=10 - minute)

    def report(self, minute: int, worked: bool) -> None:
        body: Json = {"owner_id": self.writer.id, "fetched_at": format_time(self.at(minute)), **self.names}
        body |= {"windows": [window("five_hour", minute)]} if worked else {"unavailable": True}
        self.meter.desk.online(self.meter.low)
        assert self.meter.status("quota", body, self.meter.low) == ("ok", None)

    def relayed(self) -> None:
        """A platform device measures from now on, whose reports may be parts (`order.complete`)."""
        for device in (self.meter.low, self.meter.high):
            self.meter.desk.offline(device)
        self.device = joined(self.meter)

    def read(self, minute: int, whole: bool, used: Windows) -> None:
        """The windows the platform device read: of the usage document, which names the account, or of an answer."""
        resets = format_time(self.now + timedelta(hours=2))
        body: Json = {"owner_id": self.writer.id, "fetched_at": format_time(self.at(minute)), **self.names}
        body["windows"] = [window(name, value, resets) for name, value in used.items()]
        if whole and "family" not in body:
            body["account_ref"] = "a" * 64
        self.meter.desk.online(self.device)
        assert self.meter.status("quota", body, self.device) == ("ok", None)

    def of_before(self) -> None:
        """The stored rows as the hub before the times of the windows left them."""
        self.meter.execute("UPDATE hub.quota_snapshot SET whole_at = NULL, mark = NULL")
        self.meter.execute("UPDATE hub.subscription_quota SET whole_at = NULL, windows_at = NULL, mark = NULL")

    def written_before(self, minute: int, used: int) -> None:
        """That hub stores a reading of the 5 hours alone, as it does after a rollback: no time and no mark changes."""
        at = self.at(minute)
        if self.with_owner:
            self.meter.execute("UPDATE hub.quota_snapshot SET used_percent = %s, fetched_at = %s", used, at)
        else:
            stored = json.dumps([{"window": FIVE, "used_percent": used, "resets_at": None, "severity": None}])
            self.meter.execute("UPDATE hub.subscription_quota SET windows = %s::jsonb, fetched_at = %s", stored, at)

    def written_again_before(self, minute: int) -> None:
        """That hub stores the very windows that stand once more, as a newer reading: only its time changes."""
        table = "quota_snapshot" if self.with_owner else "subscription_quota"
        self.meter.execute(f"UPDATE hub.{table} SET fetched_at = %s", self.at(minute))

    def refuse(self, minute: int) -> None:
        """The provider refused the reading of the platform device."""
        body: Json = {"owner_id": self.writer.id, "fetched_at": format_time(self.at(minute)), **self.names}
        self.meter.desk.online(self.device)
        assert self.meter.status("quota", {**body, "unavailable": True}, self.device) == ("ok", None)

    def shown(self) -> tuple[Windows, Usable]:
        """The windows of the listed reading, and whether the subscription is usable at all and for the one model."""
        row = self.listed()
        used = {item["window"]: item["used_percent"] for item in row["reading"]["windows"]}
        fable = row["fable_state"]
        return used, (row["state"]["usable"], None if fable is None else fable["usable"])

    def usable(self, whole: bool, fable: bool) -> Usable:
        """What `shown` says of it: only a program whose reading its owner keeps has a week of its own per model, any
        other one has null there (`agent_hub.subscriptions.onelist`)."""
        return whole, fable if by_owner(self.kind, True) else None

    def quotas(self) -> Windows:
        """The windows of the own subscription in `GET /v1/me/quotas`."""
        family = BY_KIND[self.kind].family
        providers = self.writer.browser.get("/v1/me/quotas").json()["providers"]
        [found] = [entry["windows"] for entry in providers if entry["provider"] == family]
        return {item["window"]: item["used_percent"] for item in found}

    def forget(self) -> None:
        for table in ("subscription_quota", "quota_snapshot", "quota_unreadable", "subscription_need"):
            self.meter.execute(f"DELETE FROM hub.{table}")

    def listed(self) -> Json:
        """The subscription as its owner's list shows it."""
        [row] = self.writer.browser.get("/v1/me/subscriptions?list=one").json()["subscriptions"]
        found: Json = row
        return found

    def asked_since(self) -> str | None:
        """Since when the list names a need of the refused reading, None without one."""
        need = self.listed()["need"]
        if need is None:
            return None
        assert need["cause"] == "unreadable"
        return str(need["since"])

    def kept(self) -> tuple[Any, list[int]]:
        """The start of the refusal, None without one, and the use of the windows that are shown."""
        if not self.with_owner:
            [(refused, since, windows)] = self.meter.rows(
                "SELECT unreadable, unreadable_since, windows FROM hub.subscription_quota"
            )
            assert refused is (since is not None)
            return since, [int(item["used_percent"]) for item in windows or []]
        since = self.meter.rows("SELECT since FROM hub.quota_unreadable")
        used = self.meter.rows("SELECT used_percent FROM hub.quota_snapshot")
        return (since[0][0] if since else None), [int(row[0]) for row in used]


@each_kind()
@EITHER
@pytest.mark.parametrize("case", CASES)
def test_the_reports_count_by_their_time_in_every_order(
    meter: Meter, subscription_kind: str, named: bool, case: str
) -> None:
    reports, expected = CASES[case]
    subscription = Reports(meter, subscription_kind, named)
    found = {}
    asked = {}
    for arrived in permutations(reports):
        for minute, worked in arrived:
            subscription.report(minute, worked)
        found[arrived] = subscription.kept()
        asked[arrived] = subscription.asked_since()
        subscription.forget()
    newest = max(minute for minute, worked in reports if worked) if any(worked for _, worked in reports) else 0
    wanted = {}
    for arrived in permutations(reports):
        start = expected(arrived)
        wanted[arrived] = (None, [newest]) if start is None else (subscription.at(start), [])
    assert found == wanted
    # the need its owner is shown starts with the kept refusal
    assert asked == {key: None if since is None else format_time(since) for key, (since, _used) in wanted.items()}


@each_kind()
@EITHER
def test_what_a_reading_proves_is_never_later_than_its_arrival(
    meter: Meter, subscription_kind: str, named: bool
) -> None:
    """A device whose clock runs fast dates its reading ahead of the hub: the reading keeps that time in the order of
    the reports, but what it proves of the login counts from its arrival (`order.Kept.shown`). A reading of a right
    clock after it moves that on though it is the older one by its date, and a refusal ends it."""
    subscription = Reports(meter, subscription_kind, named)
    table = "quota_snapshot" if subscription.with_owner else "subscription_quota"

    def shown() -> list[Any]:
        return [at for at, _fetched in meter.rows(f"SELECT shown_at, fetched_at FROM hub.{table}")]

    subscription.report(15, WORKED)  # five minutes ahead
    [arrived] = shown()
    assert subscription.now <= arrived <= meter.hub.clock() < subscription.at(15)
    meter.hub.clock.advance(120)
    subscription.report(11, WORKED)
    assert shown() == [subscription.at(11)]
    assert meter.rows(f"SELECT fetched_at FROM hub.{table}") == [(subscription.at(15),)]
    subscription.report(16, REFUSED)
    assert shown() == ([] if subscription.with_owner else [None])


@each_kind()
@EITHER
def test_a_further_refusal_between_leaves_the_newest_as_the_start(
    meter: Meter, subscription_kind: str, named: bool
) -> None:
    """Refused at 1, 3 and 4, then the reading that worked at 2: the true start is 3, whose time is not kept. The hub
    names 4, never one before a reading that worked."""
    subscription = Reports(meter, subscription_kind, named)
    for minute in (1, 3, 4):
        subscription.report(minute, REFUSED)
    subscription.report(2, WORKED)
    assert subscription.kept() == (subscription.at(4), [])
    subscription.report(5, REFUSED)
    assert subscription.kept() == (subscription.at(4), [])
    assert subscription.asked_since() == format_time(subscription.at(4))


@each_kind()
@EITHER
def test_the_list_names_the_newest_refused_reading(meter: Meter, subscription_kind: str, named: bool) -> None:
    """And the need since the start of the refusal, also for a reading from before the hub stored its need."""
    subscription = Reports(meter, subscription_kind, named)
    subscription.report(1, REFUSED)
    subscription.report(3, REFUSED)
    reading = subscription.listed()["reading"]
    assert (reading["unreadable"], reading["fetched_at"]) == (True, format_time(subscription.at(3)))
    assert subscription.asked_since() == format_time(subscription.at(1))
    meter.execute("DELETE FROM hub.subscription_need")
    assert subscription.asked_since() == format_time(subscription.at(1))


def test_a_refusal_of_the_hub_before_the_column_stays_usable(meter: Meter) -> None:
    """A row without `refused_at` (`20261229080600_quota_unreadable_refused_at`), from before it or after a rollback:
    its start is its newest refusal, and the next refusal writes the time. A refusal that moves this time alone keeps no
    version of the row; the moved start keeps one."""
    [kind] = [kind for kind in BY_KIND if by_owner(kind, True)]
    subscription = Reports(meter, kind, named=False)
    row = "SELECT since, refused_at FROM hub.quota_unreadable"
    meter.execute(
        "INSERT INTO hub.quota_unreadable (owner_id, since, device_id) VALUES (%s, %s, %s)",
        subscription.writer.id,
        subscription.at(1),
        meter.low.id,
    )
    subscription.report(3, REFUSED)
    subscription.report(4, REFUSED)
    assert meter.rows(row) == [(subscription.at(1), subscription.at(4))]
    assert history(meter.hub.pool, "quota_unreadable") == []
    subscription.report(2, WORKED)
    assert meter.rows(row) == [(subscription.at(4), subscription.at(4))]
    [(op, _key, old, _kind, _sel)] = history(meter.hub.pool, "quota_unreadable")
    assert (op, set(old)) == ("update", {"since"})
    # such a row alone ends with the first reading that worked after it
    meter.execute("UPDATE hub.quota_unreadable SET since = %s, refused_at = NULL", subscription.at(1))
    subscription.report(2, WORKED)
    assert (meter.rows(row), subscription.kept()) == ([], (None, [2]))


def _stand_in_every_order(meter: Meter, kind: str, named: bool, case: str) -> None:
    readings, windows, usable = SETS[case]
    subscription = Reports(meter, kind, named)
    subscription.relayed()
    found = {}
    for arrived in permutations(range(len(readings))):
        for index in arrived:
            subscription.read(*readings[index])
        found[arrived] = subscription.shown()
        if not named:
            assert subscription.quotas() == windows, arrived
        subscription.forget()
    assert found == dict.fromkeys(found, (windows, subscription.usable(*usable)))


@each_kind()
@EITHER
@pytest.mark.parametrize("case", [name for name in SETS if name not in PARTIAL])
def test_changing_windows_stand_the_same_in_every_order(
    meter: Meter, subscription_kind: str, named: bool, case: str
) -> None:
    """A complete reading ends the windows it leaves out, whichever arrives first."""
    _stand_in_every_order(meter, subscription_kind, named, case)


@each_kind(kinds=RELAYING)
@EITHER
@pytest.mark.parametrize("case", PARTIAL)
def test_a_partial_reading_ends_no_window_in_any_order(
    meter: Meter, subscription_kind: str, named: bool, case: str
) -> None:
    """A partial reading ends none of the windows it leaves out, whichever arrives first."""
    _stand_in_every_order(meter, subscription_kind, named, case)


@each_kind()
@EITHER
def test_a_refusal_ends_the_windows_before_it_in_every_order(meter: Meter, subscription_kind: str, named: bool) -> None:
    """As a complete reading without windows does; one the provider refused last leaves none."""
    subscription = Reports(meter, subscription_kind, named)
    subscription.relayed()
    worked: dict[int, tuple[bool, Windows]] = {1: (WHOLE, {FIVE: 10, WEEK: 100}), 3: (PART, {FIVE: 20})}
    found = {}
    for arrived in permutations((1, 2, 3)):
        for minute in arrived:
            if minute == 2:
                subscription.refuse(minute)
            else:
                subscription.read(minute, *worked[minute])
        found[arrived] = subscription.shown()
        subscription.refuse(4)
        assert subscription.shown()[0] == {}
        subscription.read(3, PART, {FIVE: 20})
        assert subscription.shown()[0] == {}
        subscription.forget()
    assert found == dict.fromkeys(found, ({FIVE: 20}, subscription.usable(whole=True, fable=True)))


@each_kind()
@EITHER
def test_every_reading_of_an_organizations_device_is_complete(
    meter: Meter, subscription_kind: str, named: bool
) -> None:
    """No relay runs there, so the item needs to name nothing: the week that is gone holds nobody."""
    subscription = Reports(meter, subscription_kind, named)
    resets = format_time(subscription.now + timedelta(hours=2))
    first = [window(FIVE, 10, resets), window(WEEK, 100, resets)]
    for minute, windows in ((1, first), (2, [window(FIVE, 20, resets)])):
        body = {"owner_id": subscription.writer.id, "windows": windows, **subscription.names}
        body["fetched_at"] = format_time(subscription.at(minute))
        assert meter.status("quota", body, meter.low) == ("ok", None)
    assert subscription.shown() == ({FIVE: 20}, subscription.usable(whole=True, fable=True))


@each_kind()
@EITHER
def test_a_reading_of_the_hub_before_the_times_is_a_whole_one(
    meter: Meter, subscription_kind: str, named: bool
) -> None:
    """Rows without `whole_at`, `windows_at` and `mark`: a late report brings no window back that they left out, a
    newer partial one leaves their other windows, a newer complete one ends them."""
    subscription = Reports(meter, subscription_kind, named)
    subscription.relayed()
    subscription.read(2, WHOLE, {FIVE: 20, FABLE: 30})
    subscription.of_before()
    subscription.read(1, WHOLE, {FIVE: 10, WEEK: 100})
    assert subscription.shown() == ({FIVE: 20, FABLE: 30}, subscription.usable(whole=True, fable=True))
    if by_owner(subscription_kind, True):  # no answer of the other provider names a window
        subscription.read(3, PART, {FIVE: 25})
        assert subscription.shown()[0] == {FIVE: 25, FABLE: 30}
    subscription.read(4, WHOLE, {WEEK: 100})
    assert subscription.shown() == ({WEEK: 100}, subscription.usable(whole=False, fable=False))


@each_kind()
@EITHER
def test_the_times_of_other_windows_count_for_nothing_after_a_rollback(
    meter: Meter, subscription_kind: str, named: bool
) -> None:
    """The hub before the times stores a newer reading and leaves the times as they are; a report between the two
    changes nothing after the way forward."""
    subscription = Reports(meter, subscription_kind, named)
    subscription.relayed()
    subscription.read(1, WHOLE, {FIVE: 10})
    subscription.written_before(3, 30)
    subscription.read(2, WHOLE, {FIVE: 100, WEEK: 100})
    assert subscription.shown() == ({FIVE: 30}, subscription.usable(whole=True, fable=True))
    subscription.read(4, WHOLE, {WEEK: 40})
    assert subscription.shown() == ({WEEK: 40}, subscription.usable(whole=True, fable=True))


@each_kind()
@EITHER
@pytest.mark.parametrize("late", [WORKED, REFUSED], ids=["worked", "refused"])
def test_the_same_windows_stored_again_after_a_rollback_are_a_newer_reading(
    meter: Meter, subscription_kind: str, named: bool, late: bool
) -> None:
    """The hub before the times stores the same windows at a newer time, so the mark still fits them; a report between
    the two, a complete reading or a refusal, changes nothing after the way forward."""
    subscription = Reports(meter, subscription_kind, named)
    subscription.relayed()
    subscription.read(1, WHOLE, {FIVE: 10})
    subscription.written_again_before(3)
    if late is WORKED:
        subscription.read(2, WHOLE, {FIVE: 100, WEEK: 100})
    else:
        subscription.refuse(2)
    assert subscription.shown() == ({FIVE: 10}, subscription.usable(whole=True, fable=True))
    subscription.read(4, WHOLE, {WEEK: 40})
    assert subscription.shown() == ({WEEK: 40}, subscription.usable(whole=True, fable=True))


@each_kind()
@EITHER
@pytest.mark.parametrize(("used", "kept_as"), [(-0.0, 0), (33.333333333, 33.333332), (99.999999, 100)])
def test_a_use_of_any_form_keeps_the_times_of_its_window(
    meter: Meter, subscription_kind: str, named: bool, used: float, kept_as: float
) -> None:
    """`jsonb` keeps -0.0 as 0, and the hub before kept the number with every digit the device sent, under the same
    mark: the mark is that of the stored windows all the same, and every reader shows the use as it is kept now."""
    subscription = Reports(meter, subscription_kind, named)
    owner, device = UUID(subscription.writer.id), UUID(meter.low.id)
    with storing(meter.hub.pool) as connection:
        [(record,)] = connection.execute("SELECT id FROM hub.credential WHERE owner_id = %s", (owner,)).fetchall()
        at = subscription.at(1)
        if subscription.with_owner:
            order.worked(connection, owner, at, device, [(FIVE, used, None, None)], whole=False)
            kept = order.of_owner(connection, owner)
        else:
            listed = [{"window": FIVE, "used_percent": used, "resets_at": None, "severity": None}]
            told: dict[str, Any] = {"owner": owner, "windows": listed, "fetched_at": at, "device": device}
            if subscription_kind == SUBSCRIPTION:
                store.store_reading(connection, subscription=record, whole_at=None, **told)
            else:
                family = BY_KIND[subscription_kind].family
                store.store_family_reading(connection, family=family, record=record, whole=False, **told)
            [(written,)] = connection.execute("SELECT windows FROM hub.subscription_quota").fetchall()
            assert written == [{**listed[0], "used_percent": kept_as}]
            connection.execute("UPDATE hub.subscription_quota SET windows = %s::jsonb", (json.dumps(listed),))
            kept = store._kept(connection, store._KEPT_RECORD, {"id": record})
    assert kept is not None
    assert (kept.at, kept.whole) == (at, None)  # without its mark it would be a whole reading
    assert [window.used for window in kept.windows] == [kept_as]
    usable = kept_as < 100
    assert subscription.shown() == ({FIVE: kept_as}, subscription.usable(whole=usable, fable=usable))
    if not named:
        assert subscription.quotas() == {FIVE: kept_as}


@pytest.mark.parametrize("known", [True, False], ids=["parts", "before"])
def test_every_reader_shows_the_same_windows_of_two_devices(meter: Meter, known: bool) -> None:
    """After partial readings alone every window stands, whichever device named it; of the rows of the hub before the
    times only those of the newest device do, as that hub counted them."""
    [kind] = [kind for kind in BY_KIND if by_owner(kind, True)]
    subscription = Reports(meter, kind, named=False)
    owner, first, second = UUID(subscription.writer.id), UUID(meter.low.id), UUID(meter.high.id)
    with storing(meter.hub.pool) as connection:
        order.worked(connection, owner, subscription.at(1), first, [(WEEK, 100, None, None)], whole=False)
        order.worked(connection, owner, subscription.at(2), second, [(FIVE, 20, None, None)], whole=False)
    if not known:
        subscription.of_before()
    windows = {FIVE: 20, WEEK: 100} if known else {FIVE: 20}
    assert subscription.shown() == (windows, (not known, not known))
    assert subscription.quotas() == windows
    with storing(meter.hub.pool) as connection:  # what a move takes along
        [(record,)] = connection.execute("SELECT id FROM hub.credential WHERE owner_id = %s", (owner,)).fetchall()
        connection.execute("UPDATE hub.credential SET is_primary = false WHERE id = %s", (record,))
        store.carry(connection, record, owner, kind, subscription.now)
        reading = store.reading_of(connection, record, owner, primary=False)
    assert reading is not None
    assert {item["window"]: item["used_percent"] for item in reading["windows"]} == windows


@EITHER
def test_a_report_of_the_most_windows_ends_none(meter: Meter, named: bool) -> None:
    """The runner cuts a usage document at that many, so a used-up week the report does not name may still be there."""
    [kind] = [kind for kind in BY_KIND if by_owner(kind, True)]
    subscription = Reports(meter, kind, named)
    subscription.relayed()
    models: Windows = {f"weekly:Model{number:02}": 1 for number in range(order.NAMED_AT_MOST)}
    first = dict(list(models.items())[: order.NAMED_AT_MOST - 1])
    subscription.read(1, WHOLE, {**first, FABLE: 100})  # cut as well, and the first one: every window it names stands
    subscription.read(2, WHOLE, models)
    assert subscription.shown() == ({**models, FABLE: 100}, (True, False))
    if not named:
        assert subscription.quotas() == {**models, FABLE: 100}
    subscription.read(3, WHOLE, {FIVE: 5})
    assert subscription.shown() == ({FIVE: 5}, (True, True))


@EITHER
def test_the_answers_name_every_window_of_many_cut_reports(meter: Meter, named: bool) -> None:
    """Eight cut reports with other models leave 114 windows; the client checks each answer against its contract."""
    [kind] = [kind for kind in BY_KIND if by_owner(kind, True)]
    subscription = Reports(meter, kind, named)
    subscription.relayed()
    windows: Windows = {}
    for minute in range(1, 9):
        models = {f"weekly:Model{minute}-{number:02}": minute for number in range(order.NAMED_AT_MOST - 2)}
        subscription.read(minute, WHOLE, {FIVE: minute, WEEK: 100, **models})
        windows |= {FIVE: minute, WEEK: 100, **models}
    assert len(windows) == 114
    assert subscription.shown() == (windows, (False, False))
    summary = subscription.writer.browser.get("/v1/me/subscriptions/summary?list=one").json()
    [row] = summary["general"]["subscriptions"]
    assert {item["window"] for item in [*row["factors"], *row["uncounted"]]} == set(windows)
    if not named:
        assert subscription.quotas() == windows
        assert len(subscription.writer.browser.get("/v1/me/quotas").json()["quotas"]) == 114


def _read_or_waits(meter: Meter, read: threading.Event) -> None:
    """Wait until the other report has read what is kept, or waits for a lock before that."""
    waiting = "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    deadline = time.monotonic() + 10
    while not read.is_set():
        with meter.hub.pool.connection() as watch:
            if watch.execute(waiting).fetchone() is not None:
                return
        assert time.monotonic() < deadline, "the other report neither read nor waited"
        time.sleep(0.01)


@each_kind()
@EITHER
@pytest.mark.parametrize("stored", [True, False], ids=["stored", "first"])
def test_two_reports_at_once_count_one_after_the_other(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, subscription_kind: str, named: bool, stored: bool
) -> None:
    """The measuring goes over to another device while a report of the former one is still under way: each on its own
    connection. The newer one has read what is kept and writes only when the older one has read it too or waits for a
    lock; the older one writes after the newer one is committed. Without the lock of the first statement
    (`outcomes.STORED`) both have read the state from before, and the older report brings its ended week back. Only a
    stored row of `hub.subscription_quota` is a lock of its own (`store._KEPT_RECORD`)."""
    subscription = Reports(meter, subscription_kind, named)
    owner, old, new = UUID(subscription.writer.id), UUID(meter.low.id), UUID(meter.high.id)
    [(record,)] = meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s", owner)

    def keep(connection: Any, minute: int, device: UUID, used: Windows) -> None:
        """What the handler of a `quota` item does with the reading, in its order (`usage.outbox.handle_quota`)."""
        at, about = subscription.at(minute), record if named else None
        assert not outcomes.of_former(connection, owner=owner, kind=subscription_kind, record=about, at=at)
        if subscription.with_owner:
            windows = [(name, value, None, None) for name, value in used.items()]
            order.worked(connection, owner, at, device, windows, whole=True)
            return
        listed = [
            {"window": name, "used_percent": value, "resets_at": None, "severity": None} for name, value in used.items()
        ]
        kept: dict[str, Any] = {"owner": owner, "windows": listed, "fetched_at": at, "device": device}
        if subscription_kind == SUBSCRIPTION:
            store.store_reading(connection, subscription=record, whole_at=at, **kept)
        else:
            family = BY_KIND[subscription_kind].family
            store.store_family_reading(connection, family=family, record=about, whole=True, **kept)

    if stored:
        with storing(meter.hub.pool) as connection:
            keep(connection, 0, old, {FIVE: 5, FABLE: 100})
    read, written, after = threading.Event(), threading.Event(), order.after
    older: list[Future[None]] = []

    def later() -> None:
        with meter.hub.pool.connection() as connection, connection.transaction():
            keep(connection, 1, old, {FIVE: 10, WEEK: 100})

    def overlapping(kept: order.Kept | None, report: order.Report) -> order.Kept:
        """`order.after`, called when a report has read what is kept and before it writes."""
        if report.at == subscription.at(1):
            read.set()
            assert written.wait(30)
        else:
            older.append(pool.submit(later))
            _read_or_waits(meter, read)
        return after(kept, report)

    monkeypatch.setattr(order, "after", overlapping)
    with ThreadPoolExecutor(max_workers=1) as pool, meter.hub.pool.connection() as connection:
        try:
            with connection.transaction():
                keep(connection, 2, new, {FIVE: 20})
        finally:
            written.set()
        [waiting] = older
        waiting.result(timeout=30)
    assert subscription.shown() == ({FIVE: 20}, subscription.usable(whole=True, fable=True))


@pytest.mark.parametrize(
    ("windows", "family", "account_ref", "platform", "complete"),
    [
        ([FIVE, WEEK], None, None, True, False),  # an answer the relay passed on, or a poll that shows no sign
        ([FIVE], None, "a" * 64, True, True),
        ([FIVE, FABLE], None, None, True, True),
        ([FIVE], "openai", None, True, True),
        ([FIVE], None, None, False, True),
        (CUT, None, "a" * 64, True, False),  # the most windows a report names: the runner may have cut the rest
        (CUT, None, None, False, False),
        (CUT[1:], None, None, False, True),
    ],
)
def test_what_a_released_runner_sends_tells_a_complete_reading(
    windows: list[str], family: str | None, account_ref: str | None, platform: bool, complete: bool
) -> None:
    assert order.complete(windows, family=family, account_ref=account_ref, platform=lambda: platform) is complete
    assert set(WINDOW_HEADERS) == order.RELAYED
