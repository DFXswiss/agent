"""U-HUB-ops (store): the stored items of the operations page (`agent_hub.ops.store`, 08-monitoring.md section 8,
ADR-4753). Missing or old data is never green - refused by the writer and by the table, turned grey by the next pass of
any writer and served and ordered as grey before it, and so is a measurement dated in the future. A figure found
before the turn of its writer replaces no newer one. The kept numbers per colour follow every write, a search selects
among all items, and the frame goes once to each platform admin when a pass wrote a change or a renewed measurement, and
never else."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.ops import store
from agent_hub.ops.store import COLOURS, GREEN, GREY, RED, YELLOW, Item
from agent_hub.ops.store import clock as postgres_clock
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import FIXED_NOW, HubHarness
from tests.platform.hub.ops.support import PROBE, colours, item, person, read, stored, told, write, writers_held

ONE_SECOND = timedelta(seconds=1)


@pytest.mark.parametrize("colour", [GREEN, YELLOW, RED])
@pytest.mark.parametrize(
    ("measured", "stale"),
    [(None, None), (FIXED_NOW, None), (None, FIXED_NOW), (FIXED_NOW, FIXED_NOW), (FIXED_NOW, FIXED_NOW - ONE_SECOND)],
    ids=["never", "no-end", "no-time", "ended-at-once", "ended-before"],
)
def test_no_colour_without_a_measurement_and_its_end(hub: HubHarness, colour: str, measured: Any, stale: Any) -> None:
    """The writer's value and the table refuse the same rows, so no writer can store missing data as green."""
    with pytest.raises(ValueError, match="without a measurement"):
        Item("a", PROBE, "ok", colour, measured_at=measured, stale_at=stale)
    with (
        pytest.raises(psycopg.errors.CheckViolation, match="ops_item_measured"),
        hub.pool.connection() as connection,
        connection.transaction(),
    ):
        connection.execute(
            "INSERT INTO hub.ops_item (key, kind, state, colour, value, measured_at, stale_at, changed_at)"
            " VALUES ('a', 'probe', 'ok', %s, '{}', %s, %s, now())",
            (colour, measured, stale),
        )


def test_an_unknown_colour_and_foreign_kinds_are_refused(hub: HubHarness) -> None:
    with pytest.raises(ValueError, match="unknown colour"):
        Item("a", PROBE, "ok", "blue")
    with pytest.raises(ValueError, match="kinds it owns"):
        write(hub, [Item("a", "other", "ok", GREY)])
    with pytest.raises(ValueError, match="kinds it owns"):
        write(hub, [], owns={store.SUMMARY})
    assert read(hub)["items"] == []


def test_without_a_row_there_is_nothing(hub: HubHarness, published: MemoryPublisher) -> None:
    """An empty database: no item, no summary; a pass that finds nothing stores nothing and tells nobody."""
    person(hub)
    empty: dict[str, Any] = {"as_of": format_time(hub.clock()), "summary": None, "items": [], "truncated": False}
    assert read(hub) == empty
    written = write(hub, [])
    assert (written.changed, written.people, written.expires_at) == (False, (), None)
    assert read(hub) == empty
    assert told(published) == []


def test_every_colour_is_stored_counted_and_ordered(hub: HubHarness) -> None:
    now = hub.clock()
    items = [item(key, colour, now) for key, colour in zip("dcba", COLOURS, strict=True)]
    items.append(Item("e", "second", "not_measured", GREY))
    write(hub, items, owns={PROBE, "second"})
    found = read(hub)
    assert [(row["key"], row["colour"]) for row in found["items"]] == [
        ("b", RED),
        ("c", YELLOW),
        ("a", GREY),
        ("e", GREY),
        ("d", GREEN),
    ]
    end = format_time(now + timedelta(seconds=60))
    assert found["summary"] == {
        "total": 5,
        "green": 1,
        "yellow": 1,
        "red": 1,
        "grey": 2,
        "measured_at": format_time(now),
        "stale_at": end,
    }
    assert found["items"][0] == {
        "key": "b",
        "kind": PROBE,
        "ref": "b",
        "name": "device-b",
        "state": "ok",
        "colour": RED,
        "value": {},
        "measured_at": format_time(now),
        "stale_at": end,
        "changed_at": format_time(now),
    }
    missing = found["items"][3]
    assert (missing["ref"], missing["name"], missing["measured_at"], missing["stale_at"]) == (None, None, None, None)
    assert [row["key"] for row in read(hub, order="kind")["items"]] == ["b", "c", "a", "d", "e"]
    cut = read(hub, limit=2)
    assert ([row["key"] for row in cut["items"]], cut["truncated"]) == (["b", "c"], True)
    assert read(hub, limit=5)["truncated"] is False


def test_an_expired_row_is_served_grey_and_the_summary_not_at_all(hub: HubHarness) -> None:
    """No writer runs any more: at `stale_at`, to the moment, the stored green is served grey with its last state."""
    write(hub, [item("a", GREEN, hub.clock()), item("b", RED, hub.clock(), seconds=120)])
    hub.clock.advance(59.999)
    assert colours(hub) == {"a": GREEN, "b": RED}
    assert read(hub)["summary"]["green"] == 1
    hub.clock.advance(0.001)
    found = read(hub)
    assert colours(hub) == {"a": GREY, "b": RED}
    assert found["summary"] is None
    assert {row["key"]: row["state"] for row in found["items"]} == {"a": "ok", "b": "ok"}
    assert stored(hub)["a"][0] == GREEN  # the row itself is as its writer left it


def test_an_expired_row_stands_among_the_grey_ones(hub: HubHarness) -> None:
    """The order "worst first" is that of the colours shown, also before a pass turned the expired rows grey: neither
    an old red one before a yellow one nor an old green one behind a good one."""
    now = hub.clock()
    items = [item("a", GREEN, now), item("b", RED, now), item("c", YELLOW, now, seconds=600)]
    items += [item("d", GREEN, now, seconds=600), item("e", RED, now, seconds=600), item("f", GREY, now)]
    write(hub, items)
    assert [row["key"] for row in read(hub)["items"]] == ["b", "e", "c", "f", "a", "d"]
    hub.clock.advance(60)
    for order in store.ORDERS:
        shown = [(row["key"], row["colour"]) for row in read(hub, order=order)["items"]]
        assert shown == [("e", RED), ("c", YELLOW), ("a", GREY), ("b", GREY), ("f", GREY), ("d", GREEN)]


def test_the_next_pass_of_any_writer_turns_expired_rows_grey(hub: HubHarness, published: MemoryPublisher) -> None:
    operator = person(hub)
    write(hub, [item("a", GREEN, hub.clock()), item("b", GREEN, hub.clock(), seconds=600)])
    began = hub.clock()
    told(published)
    hub.clock.advance(60)
    other = item("x", GREEN, hub.clock(), kind="second")
    assert write(hub, [other], owns={"second"}).changed
    assert stored(hub) == {"a": (GREY, hub.clock()), "b": (GREEN, began), "x": (GREEN, hub.clock())}
    assert told(published) == [operator]
    assert {name: read(hub)["summary"][name] for name in ("total", *COLOURS)} == {
        "total": 3,
        "green": 2,
        "yellow": 0,
        "red": 0,
        "grey": 1,
    }
    # grey already: nothing changes, nobody is told
    assert not write(hub, [other], owns={"second"}).changed
    assert told(published) == []


def test_a_renewed_measurement_is_told_once_a_pass(hub: HubHarness, published: MemoryPublisher) -> None:
    """An open page learns the new end by the event (KONZEPT E-105): a pass that renews two items sends one frame. A
    pass that would move an end by less than `RENEW_SECONDS` leaves the rows and tells nobody; one after the end tells
    at once, however short the new validity is."""
    operator = person(hub)
    began = hub.clock()

    def renew(seconds: float = 60) -> bool:
        return write(hub, [item(key, GREEN, hub.clock(), seconds=seconds) for key in "ab"]).changed

    def end() -> str:
        (found,) = {row["stale_at"] for row in read(hub)["items"]}
        assert read(hub)["summary"]["stale_at"] == found
        return str(found)

    assert renew()
    told(published)
    first = end()
    hub.clock.advance(store.RENEW_SECONDS - 0.001)
    assert not renew()
    assert (told(published), end()) == ([], first)
    hub.clock.advance(0.001)
    assert renew()
    assert (told(published), end()) == ([operator], format_time(hub.clock() + timedelta(seconds=60)))
    assert renew(30)  # an earlier end counts as well
    assert (told(published), end()) == ([operator], format_time(hub.clock() + timedelta(seconds=30)))
    hub.clock.advance(31)
    assert renew(5)
    assert told(published) == [operator]
    # nobody knows what was in the second between the end and this measurement: the state begins anew
    assert stored(hub) == {"a": (GREEN, hub.clock()), "b": (GREEN, hub.clock())}
    assert hub.clock() > began


def test_items_without_an_end_still_renew_the_summary(hub: HubHarness, published: MemoryPublisher) -> None:
    """Nothing is measured: the grey rows stay, and the numbers of the page do not grow old."""
    operator = person(hub)
    items = [Item("a", PROBE, "not_measured", GREY)]
    write(hub, items)
    told(published)
    hub.clock.advance(15)
    assert write(hub, items).changed
    assert told(published) == [operator]
    assert read(hub)["summary"]["measured_at"] == format_time(hub.clock())


def test_the_stored_state_of_an_item(hub: HubHarness) -> None:
    write(hub, [item("a", RED, hub.clock(), state="failed")])
    with hub.pool.connection() as connection:
        assert [store.state_of(connection, key) for key in ("a", "b")] == ["failed", None]


@pytest.mark.parametrize(
    "fields",
    [{"state": "failed"}, {"name": "device-new"}, {"name": None}, {"ref": "z"}, {"value": {"waiting": 2}}],
    ids="-".join,
)
def test_a_changed_item_is_told_once(hub: HubHarness, published: MemoryPublisher, fields: dict[str, Any]) -> None:
    operator, inviter = person(hub), person(hub, "inviter")
    person(hub, revoked=2)  # a former operator is told nothing
    person(hub, "support")  # nor is somebody who may not read the page
    write(hub, [item("a", GREEN, hub.clock())])
    assert sorted(told(published)) == sorted([operator, inviter])
    for changed in (True, False):
        assert write(hub, [item("a", GREEN, hub.clock(), **fields)]).changed is changed
        assert sorted(told(published)) == (sorted([operator, inviter]) if changed else [])


def test_changed_at_is_the_time_of_the_state_and_its_colour(hub: HubHarness) -> None:
    began = hub.clock()
    write(hub, [item("a", GREEN, began)])
    hub.clock.advance(10)
    write(hub, [item("a", GREEN, hub.clock(), value={"used_percent": 51})])
    assert stored(hub)["a"] == (GREEN, began)
    write(hub, [item("a", YELLOW, hub.clock())])
    assert stored(hub)["a"] == (YELLOW, hub.clock())
    hub.clock.advance(10)
    write(hub, [item("a", YELLOW, hub.clock(), state="warning")])
    assert stored(hub)["a"] == (YELLOW, hub.clock())


def test_the_time_without_a_measurement_ends_a_state(hub: HubHarness) -> None:
    """The writer stopped and came back with the same state: it is not said to last since before the gap."""
    began = hub.clock()
    write(hub, [item("a", GREEN, began)])
    hub.clock.advance(59)
    write(hub, [item("a", GREEN, hub.clock())])
    assert stored(hub)["a"] == (GREEN, began)
    hub.clock.advance(60)
    write(hub, [item("a", GREEN, hub.clock())])
    assert stored(hub)["a"] == (GREEN, hub.clock())


def test_an_item_is_grey_since_its_measurement_ended(hub: HubHarness) -> None:
    """Every writer stopped, and a pass comes back late: reader and writer name the end as the begin of the grey time,
    whoever wrote and whatever grey state follows, and a new measurement begins anew."""
    began = hub.clock()
    ended = began + timedelta(seconds=60)
    write(hub, [item(key, GREEN, began) for key in "ab"])
    hub.clock.advance(300)

    def since() -> dict[str, str]:
        return {row["key"]: row["changed_at"] for row in read(hub)["items"] if row["kind"] == PROBE}

    assert since() == dict.fromkeys("ab", format_time(ended))  # before any pass
    write(hub, [item("x", GREEN, hub.clock(), kind="second")], owns={"second"})
    assert {key: stored(hub)[key] for key in "ab"} == dict.fromkeys("ab", (GREY, ended))
    hub.clock.advance(5)
    unknown = Item("a", PROBE, "unknown", GREY)
    for _ in range(2):
        write(hub, [unknown, item("b", GREEN, hub.clock())])
        assert stored(hub)["a"] == (GREY, ended)
        assert stored(hub)["b"] == (GREEN, hub.clock())  # the same colour and state as before the gap
    hub.clock.advance(5)
    write(hub, [item("a", GREEN, hub.clock()), item("b", GREEN, hub.clock())])
    assert stored(hub)["a"] == (GREEN, hub.clock())


def test_the_writers_own_late_pass_names_the_end_as_well(hub: HubHarness) -> None:
    """The row was still green when its writer came back and knew nothing; a state found unknown in time begins then."""
    began = hub.clock()
    write(hub, [item("a", GREEN, began), item("b", GREEN, began, seconds=600)])
    hub.clock.advance(300)
    write(hub, [Item(key, PROBE, "unknown", GREY) for key in "ab"])
    assert stored(hub) == {"a": (GREY, began + timedelta(seconds=60)), "b": (GREY, hub.clock())}


def test_a_grey_state_that_was_measured_begins_anew_after_a_gap(hub: HubHarness) -> None:
    write(hub, [item("a", GREY, hub.clock(), state="not_judged")])
    hub.clock.advance(300)
    write(hub, [item("a", GREY, hub.clock(), state="not_judged")])
    assert stored(hub)["a"] == (GREY, hub.clock())


def test_a_measurement_from_before_the_clock_was_set_back_is_grey(hub: HubHarness, published: MemoryPublisher) -> None:
    """The hub starts again with its clock an hour behind: the stored green and the kept numbers are dated in the
    future, so nobody knows how old they are. No colour, no number and no place in the order comes from them, and the
    first pass stores what it finds now."""
    operator = person(hub)
    before = hub.clock()
    items = [item("a", GREEN, before), item("b", RED, before)]
    write(hub, items)
    now = hub.clock.advance(-3600)
    write(hub, [item("c", YELLOW, now, kind="second")], owns={"second"})
    with hub.pool.connection() as connection:  # as the rows were before that pass
        for key, colour in (("a", "green"), ("b", "red")):
            connection.execute(
                "UPDATE hub.ops_item SET colour = %s, changed_at = measured_at, stale_at = %s WHERE key = %s",
                (colour, before + timedelta(seconds=60), key),
            )
        connection.execute(
            "UPDATE hub.ops_item SET measured_at = %s, stale_at = %s WHERE key = %s",
            (before, before + timedelta(seconds=60), store.SUMMARY),
        )
    for order in store.ORDERS:
        found = read(hub, order)
        rows = [(row["key"], row["colour"]) for row in found["items"]]
        greys = [("a", GREY), ("b", GREY)]
        assert rows == ([("c", YELLOW), *greys] if order == "state" else [*greys, ("c", YELLOW)])
        assert found["summary"] is None
    last = next(row for row in found["items"] if row["key"] == "a")
    assert last["measured_at"] == format_time(before)  # the time it was given stays
    assert (last["stale_at"], last["changed_at"]) == (format_time(now), format_time(now))
    told(published)
    assert write(hub, [], owns={"third"}).changed  # a pass of any writer
    assert told(published) == [operator]
    assert {key: stored(hub)[key] for key in "ab"} == dict.fromkeys("ab", (GREY, now))
    assert {name: read(hub)["summary"][name] for name in COLOURS} == {"green": 0, "yellow": 1, "red": 0, "grey": 2}
    write(hub, [item("a", GREEN, now), item("b", GREY, now, state="unknown")])
    assert colours(hub) == {"a": GREEN, "b": GREY, "c": YELLOW}
    assert read(hub)["summary"]["measured_at"] == format_time(now)


def test_after_a_clock_set_back_the_same_grey_row_gets_its_present_time(hub: HubHarness) -> None:
    """The row says the same and ends at the same moment, and still does not keep the future time."""
    end = hub.clock() + timedelta(seconds=60)
    write(hub, [item("a", GREY, hub.clock())])
    now = hub.clock.advance(-3600)
    write(hub, [Item("a", PROBE, "ok", GREY, "a", "device-a", measured_at=now, stale_at=end)])
    assert read(hub)["items"][0]["measured_at"] == format_time(now)


def test_a_summary_never_outlives_what_it_counts_when_the_clock_is_set_back(hub: HubHarness) -> None:
    """An item was measured again later than the numbers were counted; the clock falls back to between the two."""
    write(hub, [item("a", GREEN, hub.clock(), outside=True)])
    hub.clock.advance(8)
    assert not write(hub, [item("a", GREEN, hub.clock(), outside=True)]).changed
    hub.clock.advance(-4)
    found = read(hub)
    assert (found["items"][0]["colour"], found["summary"]) == (GREY, None)


@pytest.mark.parametrize("state", ["ok", "not_judged"])
def test_every_time_behind_an_item_counts_after_the_clock_was_set_back(
    hub: HubHarness, published: MemoryPublisher, state: str
) -> None:
    """An item was found from two times, half a minute apart, and is as old as the older one. The clock falls back to
    between them: a part of it lies in the future now, so it holds no more - for the colour, the order, the numbers and
    since when -, before its own writer runs and after a pass of another one, and its own pass has nothing to add."""
    operator = person(hub)
    colour = GREEN if state == "ok" else GREY
    first = hub.clock()
    latest = hub.clock.advance(30)
    of_two = item("a", colour, first, seconds=90, state=state, latest_at=latest)
    other = item("x", YELLOW, latest, kind="second")
    write(hub, [of_two])
    write(hub, [other], owns={"second"})
    assert colours(hub) == {"x": YELLOW, "a": colour}
    now = hub.clock.advance(-20)

    def line() -> tuple[str, str, str]:
        (found,) = [row for row in read(hub)["items"] if row["key"] == "a"]
        assert found["measured_at"] == format_time(first)  # the age it was given stays
        return found["colour"], found["stale_at"], found["changed_at"]

    grey = (GREY, format_time(now), format_time(now))
    assert line() == grey  # before any pass
    assert read(hub)["summary"] is None
    for order in store.ORDERS:
        assert [row["colour"] for row in read(hub, order)["items"]] == [GREY, GREY]
    told(published)
    again = item("x", YELLOW, now, kind="second")
    assert write(hub, [again], owns={"second"}).changed
    assert told(published) == [operator]
    assert line() == grey
    assert {name: read(hub)["summary"][name] for name in COLOURS} == {"green": 0, "yellow": 1, "red": 0, "grey": 1}
    hub.clock.advance(5)
    assert line() == grey  # the end that pass stored, not the time of each look
    assert not write(hub, [of_two]).changed
    assert told(published) == []
    assert line() == grey


def test_a_part_of_an_item_less_than_a_second_ahead_changes_nothing(hub: HubHarness) -> None:
    now = hub.clock()
    write(hub, [item("a", GREEN, now - ONE_SECOND, latest_at=now + ONE_SECOND)])
    assert colours(hub) == {"a": GREEN}
    assert read(hub)["summary"]["green"] == 1


def test_an_item_dated_in_the_future_is_stored_and_told_once(hub: HubHarness, published: MemoryPublisher) -> None:
    """Its writer finds the same measurement in every pass until the clock has caught up: the first pass says that it
    counts no more, and the others nothing."""
    operator = person(hub)
    future = item("a", RED, hub.clock())
    write(hub, [future])
    now = hub.clock.advance(-3600)
    told(published)
    assert write(hub, [future]).changed
    assert told(published) == [operator]
    for _ in range(3):
        hub.clock.advance(store.RENEW_SECONDS / 4)  # too early to renew the numbers
        assert not write(hub, [future]).changed
        assert stored(hub) == {"a": (GREY, now)}
        (found,) = read(hub)["items"]
        assert (found["colour"], found["stale_at"], found["changed_at"]) == (GREY, format_time(now), format_time(now))
    assert told(published) == []


def test_a_measured_grey_row_is_what_it_is_since_its_end(hub: HubHarness) -> None:
    """Grey already, and measured: once it has ended nothing is known since then, and the row says the same time before
    and after its writer stores that nothing is known."""
    began = hub.clock()
    write(hub, [item("a", GREY, began, state="not_judged")])

    def since() -> str:
        (found,) = read(hub)["items"]
        return str(found["changed_at"])

    hub.clock.advance(59.999)
    assert since() == format_time(began)
    hub.clock.advance(120)
    ended = format_time(began + timedelta(seconds=60))
    assert since() == ended
    write(hub, [item("x", GREEN, hub.clock(), kind="second")], owns={"second"})
    assert {row["changed_at"] for row in read(hub)["items"] if row["key"] == "a"} == {ended}
    write(hub, [], owns={"second"})
    for _ in range(2):
        write(hub, [Item("a", PROBE, "unknown", GREY, "a", "device-a", measured_at=began)])
        assert since() == ended
        hub.clock.advance(5)


def test_two_clocks_less_than_a_second_apart_change_nothing(hub: HubHarness) -> None:
    """The writer's clock is ahead of the reader's: the colour and the numbers hold."""
    write(hub, [item("a", GREEN, hub.clock())])
    hub.clock.advance(-store.AHEAD_SECONDS)
    assert colours(hub) == {"a": GREEN}
    assert read(hub)["summary"]["green"] == 1
    hub.clock.advance(-0.001)
    assert colours(hub) == {"a": GREY}
    assert read(hub)["summary"] is None


def test_a_figure_from_outside_the_turn_after_the_clock_was_set_back(hub: HubHarness) -> None:
    """A stored time in the future holds no present figure back, a figure dated in the future replaces none that holds,
    and one that says nothing takes no future time over."""
    future = hub.clock()
    write(hub, [item("a", RED, future, outside=True)])
    now = hub.clock.advance(-3600)
    write(hub, [Item("a", PROBE, "unknown", GREY, outside=True)])
    assert read(hub)["items"][0]["measured_at"] is None
    write(hub, [item("a", RED, future, outside=True)])
    assert colours(hub) == {"a": GREY}
    assert write(hub, [item("a", GREEN, now, outside=True)]).kept == frozenset()
    assert colours(hub) == {"a": GREEN}
    assert write(hub, [item("a", RED, future, outside=True)]).kept == frozenset({"a"})
    assert colours(hub) == {"a": GREEN}


def test_a_figure_from_outside_the_turn_never_replaces_a_newer_one(hub: HubHarness) -> None:
    """Its writer found it before it had its turn: it waits out what was measured later, also where it knows nothing."""
    old = item("a", GREEN, hub.clock(), outside=True)
    nothing = Item("a", PROBE, "unknown", GREY, outside=True)
    hub.clock.advance(5)
    write(hub, [item("a", RED, hub.clock(), outside=True)])
    for found in (old, nothing):
        written = write(hub, [found])
        assert (written.changed, written.kept) == (False, frozenset({"a"}))
        assert colours(hub) == {"a": RED}
    write(hub, [item("a", YELLOW, hub.clock(), outside=True)])  # measured at the same time: the last one counts
    assert colours(hub) == {"a": YELLOW}
    hub.clock.advance(60)
    assert write(hub, [nothing]).kept == frozenset()
    assert read(hub)["items"][0]["state"] == "unknown"


def test_an_older_figure_that_holds_longer_counts_no_more_when_the_newer_one_ended(hub: HubHarness) -> None:
    """A slow read is older and ends later: once the newer one has ended nobody knows the state."""
    slow = item("a", GREEN, hub.clock(), seconds=90, outside=True)
    hub.clock.advance(5)
    write(hub, [item("a", RED, hub.clock(), outside=True)])
    hub.clock.advance(60)
    assert write(hub, [slow]).kept == frozenset({"a"})
    assert colours(hub) == {"a": GREY}


def test_an_older_figure_counts_no_more_also_after_nothing_was_known(hub: HubHarness) -> None:
    """A failure ends, a pass without any figure says unknown, and then a good read arrives that began before the
    failure and ended late: nobody knows the state, and the row still says since when."""
    slow = item("a", GREEN, hub.clock(), seconds=130, outside=True)
    failed_at = hub.clock.advance(5)
    write(hub, [item("a", RED, failed_at, outside=True)])
    hub.clock.advance(61)
    nothing = Item("a", PROBE, "unknown", GREY, outside=True)
    for _ in range(2):
        write(hub, [nothing])
        assert read(hub)["items"][0]["measured_at"] == format_time(failed_at)
    assert write(hub, [slow]).kept == frozenset({"a"})
    assert [(row["state"], row["colour"]) for row in read(hub)["items"]] == [("unknown", GREY)]
    write(hub, [item("a", GREEN, hub.clock(), outside=True)])
    assert colours(hub) == {"a": GREEN}


def test_a_confirmed_state_is_not_replaced_by_what_was_measured_before_it_was_confirmed(
    hub: HubHarness, published: MemoryPublisher
) -> None:
    """A failure is found again eight seconds later, too early to renew the row; a good state measured in between
    arrives last. The page stays red: the row knows when the failure was seen last, which is no news for anybody."""
    began = hub.clock()
    person(hub)
    write(hub, [item("a", RED, began, outside=True)])
    told(published)
    hub.clock.advance(store.RENEW_SECONDS - 2)
    assert not write(hub, [item("a", RED, hub.clock(), outside=True)]).changed
    between = began + timedelta(seconds=store.RENEW_SECONDS / 2)
    assert write(hub, [item("a", GREEN, between, outside=True)]).kept == frozenset({"a"})
    assert colours(hub) == {"a": RED}
    assert told(published) == []


def test_frequent_figures_from_outside_the_turn_renew_the_page_six_times_a_minute(
    hub: HubHarness, published: MemoryPublisher
) -> None:
    """Every later measurement is stored, and the open pages hear of a new end every `RENEW_SECONDS`, in time."""
    person(hub)
    write(hub, [item("a", GREEN, hub.clock(), seconds=12, outside=True)])
    told(published)
    sent = 0
    for _ in range(24):
        hub.clock.advance(2.5)
        assert colours(hub) == {"a": GREEN}
        write(hub, [item("a", GREEN, hub.clock(), seconds=12, outside=True)])
        assert read(hub)["items"][0]["measured_at"] == format_time(hub.clock())
        sent += len(told(published))
    assert sent == 60 / store.RENEW_SECONDS


def test_the_time_of_a_turn_is_that_of_postgresql_once_it_holds_the_lock(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One clock for every hub process; a pass that waited is as late as its turn."""
    monkeypatch.setattr(store, "clock", postgres_clock)

    def one_turn() -> datetime:
        with store.turn(hub.app.state.hub) as (_connection, now):
            return now

    with ThreadPoolExecutor(max_workers=1) as worker, hub.pool.connection() as connection:
        with writers_held(hub) as until:
            waited = worker.submit(one_turn)
            until(1)
            released = postgres_clock(connection)
        now = waited.result(timeout=20)
        assert released < now < postgres_clock(connection)


def test_the_result_names_what_moved(hub: HubHarness) -> None:
    """What `agent_hub.ops.watch` judges: new, changed and gone items, no renewed one and none that only came back."""

    def moved(*items: Item) -> set[str]:
        return {found.key for found in write(hub, items).moved}

    assert moved(item("a", GREEN, hub.clock()), item("b", GREEN, hub.clock())) == {"a", "b"}
    hub.clock.advance(15)
    assert moved(item("a", GREEN, hub.clock()), item("b", RED, hub.clock())) == {"b"}
    hub.clock.advance(61)
    assert moved(item("a", GREEN, hub.clock()), item("b", YELLOW, hub.clock(), state="warning")) == {"b"}
    assert moved(item("a", GREEN, hub.clock())) == {"b"}


def test_every_item_of_one_name_is_found_by_its_number(hub: HubHarness) -> None:
    """More devices of one name in one state than an answer lists: the page shows their numbers, and each finds its
    item alone."""
    now, count = hub.clock(), store.LISTED_MAX + 1
    items = [item(f"d{n}", GREEN, now, name="device-a", value={"number": n}) for n in range(1, count + 1)]
    items.append(item("z", GREEN, now, name=None, value={"number": 7}))
    write(hub, items)

    def keys(text: str) -> list[str]:
        return [row["key"] for row in read(hub, search=store.Search(text))["items"]]

    assert read(hub, search=store.Search("device-a"))["truncated"] is True
    for n in (1, 50, count):
        assert keys(f"Device-A {n}") == [f"d{n}"]
    assert keys(str(count)) == [f"d{count}"]
    assert keys("7") == ["d7", "z"]
    assert keys("device-b 7") == []


@pytest.mark.parametrize("mark", ["no.", "Nr."])
def test_an_item_named_like_a_label_is_found_beside_the_numbered_one(hub: HubHarness, mark: str) -> None:
    """The client's label of the seventh "Rack" is also the whole name of another device: both are found, and that one
    by its own number as well."""
    now, label = hub.clock(), f"Rack · {mark} 7"
    rows = {"own": (label, {"number": 3}), "seventh": ("Rack", {"number": 7}), "eighth": ("Rack", {"number": 8})}
    write(hub, [item(key, GREEN, now, name=name, value=value) for key, (name, value) in rows.items()])

    def keys(text: str, numbered: str = "") -> list[str]:
        return sorted(row["key"] for row in read(hub, search=store.Search(text, numbered=numbered))["items"])

    assert keys(label, "Rack 7") == ["own", "seventh"]
    assert keys(label) == ["own"]
    assert keys(f"{label} · {mark} 3", f"{label} 3") == ["own"]


def test_the_word_for_a_quiet_evaluation_finds_no_other_state_of_it(hub: HubHarness) -> None:
    now, search = hub.clock(), store.Search("nothing", states=[store.QUIET])
    for state, found in (("ok", ["alerts"]), ("unknown", []), ("not_judged", [])):
        items = [item("alerts", GREEN, now, kind="alerts", state=state), item("a", GREEN, now)]
        write(hub, items, owns={PROBE, "alerts"})
        assert [row["key"] for row in read(hub, search=search)["items"]] == found, state
        assert [row["key"] for row in read(hub, search=store.Search("nothing", states=["ok"]))["items"]] == ["a"]
        tool = read(hub, search=store.Search("ok", ["ok"], ["ok", store.QUIET], ["ok"]))  # what the agent's tool sends
        assert sorted(row["key"] for row in tool["items"]) == ["a", *found], state


def test_a_search_selects_among_all_items_before_the_limit(hub: HubHarness) -> None:
    now = hub.clock()
    items = [item(f"bad-{n}", RED, now) for n in range(5)] + [item("needle", GREEN, now, name="Device-Needle")]
    items += [
        item("x", YELLOW, now, kind="alert", ref="rule-a", state="firing", name="A rule", value=value)
        for value in [
            {
                "labels": {"route": "/v1/Needle", "device": "id-9", "scope": "platform", "statement": "text-4"},
                "device_name": "host-7",
            }
        ]
    ]
    write(hub, items, owns={PROBE, "alert"})

    def keys(text: str, limit: int = 2, **codes: Any) -> list[str]:
        return [row["key"] for row in read(hub, limit=limit, search=store.Search(text, **codes))["items"]]

    assert "needle" not in [row["key"] for row in read(hub, limit=2)["items"]]
    assert keys("NEEDLE") == ["x", "needle"]  # the name and the label of an alert, whatever the case
    assert keys("host-7") == ["x"]
    for hidden in ("id-9", "platform", "text-4"):  # the labels the page does not show
        assert keys(hidden) == [], hidden
    assert keys("no%thing_") == []  # no pattern
    assert keys("nothing", kinds=["alert"]) == ["x"]
    assert keys("nothing", states=["firing"]) == ["x"]
    assert keys("nothing", rules=["rule-a"]) == ["x"]
    assert keys("nothing", limit=9, kinds=[PROBE], rules=["rule-a"])[-1] == "needle"
    found = read(hub, limit=2, search=store.Search("device-bad"))
    assert (len(found["items"]), found["truncated"], found["summary"]["total"]) == (2, True, 7)


@pytest.mark.parametrize("order", list(store.ORDERS))
def test_what_a_search_names_exactly_is_never_cut(hub: HubHarness, order: str) -> None:
    """More items hold the text than the answer lists, and all of them are worse than the one it names whole: that one
    is listed, at its place in the order."""
    now = hub.clock()
    worse = {"d": "device-a", "r": "Rack 7", "l": "Rack · no. 7"}
    items = [item(f"{key}{n}", RED, now, name=f"{name}{n}") for key, name in worse.items() for n in range(3)]
    items += [
        item("whole", GREEN, now, name="Device-A"),
        item("seventh", GREEN, now, name="Rack", value={"number": 7}),
        item("nameless", GREEN, now, name=None),
    ]
    write(hub, items)

    def keys(text: str, numbered: str = "", **codes: Any) -> list[str]:
        found = read(hub, order, 2, store.Search(text, numbered=numbered, **codes))
        assert found["truncated"] is True
        return [row["key"] for row in found["items"]]

    assert keys("device-a") == ["d0", "whole"]  # its name
    assert keys("rack 7") == ["r0", "seventh"]  # its name and its number
    assert keys("Rack · no. 7", "Rack 7") == ["l0", "seventh"]  # both as the page shows them
    assert keys("no. 7", "7") == ["l0", "seventh"]
    assert keys("7") == ["r0", "seventh"]  # its number
    assert keys("other", kinds=[PROBE]) == ["d0", "d1"]  # nothing is named: the first ones
    write(hub, [*items, item("blank", GREEN, now, name=None, value={"number": 7})])
    for label in ("Device 7", "Gerät 7"):  # the page's word for a device without a name, and its number
        found = read(hub, order, 1, store.Search(label, numbered="7"))
        assert ([row["key"] for row in found["items"]], found["truncated"]) == (["blank"], True)


def test_an_item_that_left_is_removed_by_its_writer_alone(hub: HubHarness, published: MemoryPublisher) -> None:
    operator = person(hub)
    write(hub, [item("a", GREEN, hub.clock()), item("b", GREEN, hub.clock())])
    write(hub, [item("x", GREEN, hub.clock(), kind="second")], owns={"second"})
    told(published)
    assert write(hub, [item("b", GREEN, hub.clock())]).changed
    assert told(published) == [operator]
    assert set(stored(hub)) == {"b", "x"}
    assert read(hub)["summary"]["total"] == 2
    write(hub, [])
    write(hub, [], owns={"second"})
    assert (read(hub)["items"], read(hub)["summary"]) == ([], None)


def test_the_result_names_the_next_end(hub: HubHarness) -> None:
    """What wakes the collection in time: the first end of a coloured row of any writer; a grey row has none, and the
    summary holds no longer than it."""
    now = hub.clock()
    end = now + timedelta(seconds=20)
    assert write(hub, [item("a", GREEN, now, seconds=20)]).expires_at == end
    assert read(hub)["summary"]["stale_at"] == format_time(end)
    later = write(hub, [item("x", RED, now, seconds=300, kind="second")], owns={"second"})
    assert later.expires_at == end
    grey = write(hub, [item("a", GREY, now, seconds=5)])
    assert grey.expires_at == now + timedelta(seconds=300)
    assert read(hub)["summary"]["stale_at"] == format_time(now + timedelta(seconds=60))
