"""U-HUB-usage (the order of the readings, `agent_hub.subscriptions.order`): the reports of a subscription leave the
state its rule names in every order they arrive in, whether its reading is kept with its owner or with its record:
whether it is readable, since when not, and which windows stand after complete and partial readings."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import timedelta
from itertools import permutations
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.subscription_kinds import BY_KIND
from agent_hub.subscriptions import order
from agent_hub.subscriptions.reported import by_owner
from agent_runner.relay.wires import WINDOW_HEADERS
from tests.platform.hub.events.support import Json
from tests.platform.hub.kept import history
from tests.platform.hub.usage.support import Meter, window
from tests.platform.hub.usage.test_central_measurement import joined
from tests.platform.kind_cases import each_kind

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
Windows = dict[str, int]
Usable = tuple[bool, bool | None]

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
}
"""The readings with the use of their windows, the windows that stand after them, and whether the subscription is then
usable at all and for the one model with a week of its own."""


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


@each_kind()
@EITHER
@pytest.mark.parametrize("case", SETS)
def test_changing_windows_stand_the_same_in_every_order(
    meter: Meter, subscription_kind: str, named: bool, case: str
) -> None:
    """A complete reading ends the windows it leaves out, a partial one none, whichever arrives first."""
    readings, windows, usable = SETS[case]
    family = None if by_owner(subscription_kind, True) else BY_KIND[subscription_kind].family
    if family is not None and any(whole is PART for _minute, whole, _used in readings):
        pytest.skip("no answer of this provider names a window, so each of its readings is complete")
    subscription = Reports(meter, subscription_kind, named)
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
def test_a_refusal_ends_the_windows_before_it_in_every_order(meter: Meter, subscription_kind: str, named: bool) -> None:
    """As a complete reading without windows does; one the provider refused last leaves none."""
    subscription = Reports(meter, subscription_kind, named)
    subscription.relayed()
    found = {}
    for arrived in permutations((1, 2, 3)):
        for minute in arrived:
            if minute == 2:
                subscription.refuse(minute)
            else:
                subscription.read(minute, *((WHOLE, {FIVE: 10, WEEK: 100}) if minute == 1 else (PART, {FIVE: 20})))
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


@EITHER
def test_the_windows_of_the_hub_before_the_time_of_a_complete_reading(meter: Meter, named: bool) -> None:
    """A row without `whole_at` and `windows_at` (`20261229114500_quota_whole_at`), from before them or after a
    rollback: a partial reading leaves its other windows, the first complete one ends them."""
    [kind] = [kind for kind in BY_KIND if by_owner(kind, True)]
    subscription = Reports(meter, kind, named)
    subscription.relayed()
    subscription.read(1, WHOLE, {FIVE: 10, WEEK: 100})
    if named:
        meter.execute("UPDATE hub.subscription_quota SET whole_at = NULL, windows_at = NULL")
    else:
        meter.execute("UPDATE hub.quota_snapshot SET whole_at = NULL")
    subscription.read(2, PART, {FIVE: 20})
    assert subscription.shown() == ({FIVE: 20, WEEK: 100}, (False, False))
    subscription.read(3, WHOLE, {FIVE: 30})
    assert subscription.shown() == ({FIVE: 30}, (True, True))


@pytest.mark.parametrize(
    ("windows", "family", "account_ref", "platform", "complete"),
    [
        ([FIVE, WEEK], None, None, True, False),  # an answer the relay passed on, or a poll that shows no sign
        ([FIVE], None, "a" * 64, True, True),
        ([FIVE, FABLE], None, None, True, True),
        ([FIVE], "openai", None, True, True),
        ([FIVE], None, None, False, True),
    ],
)
def test_what_a_released_runner_sends_tells_a_complete_reading(
    windows: list[str], family: str | None, account_ref: str | None, platform: bool, complete: bool
) -> None:
    assert order.complete(windows, family=family, account_ref=account_ref, platform=lambda: platform) is complete
    assert set(WINDOW_HEADERS) == order.RELAYED
