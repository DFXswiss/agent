"""U-HUB-fleet (one state per device, ADR-3035, `agent_hub.platform.fleet_state`): the state follows the precedence
offline > paused > restricted > online for every combination of the reasons, the reasons name everything that applies
in their order, a device row is judged from its own fields, and the counts of the states add up to the devices."""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from agent_hub.platform import fleet_state
from agent_hub.platform.fleet import Latest
from agent_hub.platform.fleet_state import (
    BELOW_MINIMUM_VERSION,
    CAPACITY_LOW,
    NOT_ACTIVE,
    NOT_REACHABLE,
    OFFLINE,
    ONLINE,
    PAUSED,
    REASONS,
    RESTRICTED,
    RESTRICTIONS,
)

COMBINATIONS = list(itertools.product((False, True), repeat=len(REASONS)))
"""Every combination of the six reasons: 64."""
FAILING = {"count": 5, "failing": True, "threshold": 3, "window_seconds": 1800}
"""Start failures that take a device out of the placement: a detail of the scheduling, never a reason of its state."""


def expected(codes: set[str]) -> str:
    """The table of the precedence, written out: the first row whose condition holds."""
    table = (
        (OFFLINE in codes, OFFLINE),
        (PAUSED in codes, PAUSED),
        (bool(codes & set(RESTRICTIONS)), RESTRICTED),
        (True, ONLINE),
    )
    return next(state for holds, state in table if holds)


def row(codes: set[str]) -> dict[str, Any]:
    """A device row of the fleet's answer for which exactly the reasons `codes` apply; each one also fails to start,
    which is no reason (`FAILING`)."""
    return {
        "online": OFFLINE not in codes,
        "last_seen_at": "2026-12-26T10:00:00.000Z",
        "pause": {"at": "2026-12-26T09:00:00.000Z", "by": None, "reason": None} if PAUSED in codes else None,
        "capacity_low": CAPACITY_LOW in codes,
        "runner_version": {"state": BELOW_MINIMUM_VERSION if BELOW_MINIMUM_VERSION in codes else "current"},
        "start_failures": FAILING,
        "state": "draining" if NOT_ACTIVE in codes else "active",
        "latest": {"ts": "2026-12-26T10:00:05.000Z", "reachable": NOT_REACHABLE not in codes},
    }


@pytest.mark.parametrize("flags", COMBINATIONS, ids=lambda flags: "".join("1" if f else "0" for f in flags))
def test_every_combination_has_exactly_the_state_of_the_table(flags: tuple[bool, ...]) -> None:
    codes = {code for code, on in zip(REASONS, flags, strict=True) if on}
    assert fleet_state.state_of(codes) == expected(codes)
    found = fleet_state.status_of(row(codes))
    assert found["state"] == expected(codes)
    # every reason that applies, once, in the order of `REASONS`, also those a state of higher precedence hides
    assert [item["code"] for item in found["reasons"]] == [code for code in REASONS if code in codes]
    assert found["state"] in fleet_state.STATES


def test_the_table_covers_every_state_and_every_combination() -> None:
    states = {expected({code for code, on in zip(REASONS, flags, strict=True) if on}) for flags in COMBINATIONS}
    assert len(COMBINATIONS) == 2 ** len(REASONS) == 64
    assert states == set(fleet_state.STATES)


def test_failed_starts_change_no_state_and_no_count() -> None:
    """08-monitoring.md section 1.2: failed starts are no host health. A device whose starts fail is online while
    nothing else applies, names no reason, and counts as online."""
    assert "start_failures" not in REASONS
    calm = {"online": True, "state": "active"}
    failing = {**calm, "start_failures": FAILING}
    assert fleet_state.status_of(failing) == fleet_state.status_of(calm) == {"state": ONLINE, "reasons": []}
    assert fleet_state.counts_of([failing]) == {ONLINE: 1, PAUSED: 0, RESTRICTED: 0, OFFLINE: 0}
    with pytest.raises(ValueError, match="unknown reasons"):
        fleet_state.state_of({"start_failures"})


def test_since_is_named_where_the_hub_knows_it() -> None:
    found = fleet_state.status_of(row(set(REASONS)))
    since = {item["code"]: item.get("since") for item in found["reasons"]}
    assert since == {
        OFFLINE: "2026-12-26T10:00:00.000Z",
        PAUSED: "2026-12-26T09:00:00.000Z",
        CAPACITY_LOW: None,
        BELOW_MINIMUM_VERSION: None,
        NOT_ACTIVE: None,
        NOT_REACHABLE: "2026-12-26T10:00:05.000Z",
    }
    # a reason without a time carries no `since` at all (the contract's optional field)
    assert all("since" not in item for item in found["reasons"] if item["code"] == CAPACITY_LOW)


def test_an_offline_device_never_seen_has_no_since() -> None:
    device = {**row({OFFLINE}), "last_seen_at": None}
    assert fleet_state.status_of(device) == {"state": OFFLINE, "reasons": [{"code": OFFLINE}]}


def test_the_fields_a_row_may_lack_count_for_nothing() -> None:
    """A row without a sample, a runner version, a start failure count or a pause is online when it is online and
    active; a sample that says nothing of its reachability is no reason either."""
    bare = {"online": True, "state": "active"}
    assert fleet_state.status_of(bare) == {"state": ONLINE, "reasons": []}
    assert fleet_state.status_of({**bare, "latest": {"ts": "2026-12-26T10:00:05.000Z"}})["state"] == ONLINE
    assert fleet_state.status_of({**bare, "latest": {"reachable": None}})["state"] == ONLINE


def test_a_stored_sample_of_the_answer_is_read_by_its_values() -> None:
    """The newest sample of a device row is a `Latest` in a built answer: its values decide, not its JSON text."""
    latest = Latest('{"x":1}', {"ts": "2026-12-26T10:00:05.000Z", "reachable": False})
    found = fleet_state.status_of({"online": True, "state": "active", "latest": latest})
    assert found == {
        "state": RESTRICTED,
        "reasons": [{"code": NOT_REACHABLE, "since": "2026-12-26T10:00:05.000Z"}],
    }


def test_an_unknown_reason_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown reasons"):
        fleet_state.state_of({"tired"})


def test_status_orders_the_reasons_by_their_precedence() -> None:
    found = fleet_state.status(
        [fleet_state.reason(NOT_REACHABLE), fleet_state.reason(PAUSED, "t"), fleet_state.reason(CAPACITY_LOW)]
    )
    assert found == {
        "state": PAUSED,
        "reasons": [{"code": PAUSED, "since": "t"}, {"code": CAPACITY_LOW}, {"code": NOT_REACHABLE}],
    }


def test_the_counts_of_the_states_add_up_to_the_devices() -> None:
    devices = [row({code for code, on in zip(REASONS, flags, strict=True) if on}) for flags in COMBINATIONS]
    # half of them carry their stored status, half are judged from their fields: the same counts
    for device in devices[::2]:
        device["status"] = fleet_state.status_of(device)
    found = fleet_state.counts_of(devices)
    assert list(found) == [ONLINE, PAUSED, RESTRICTED, OFFLINE]
    assert sum(found.values()) == len(devices) == 64
    # offline: every combination with offline (32); paused: with paused, not offline (16); online: none (1)
    assert found == {ONLINE: 1, PAUSED: 16, RESTRICTED: 15, OFFLINE: 32}
    assert fleet_state.counts_of([]) == {ONLINE: 0, PAUSED: 0, RESTRICTED: 0, OFFLINE: 0}


def test_the_usable_devices_are_the_online_ones_and_those_only_short_of_room() -> None:
    """FLEET-FREE-CAPACITY: `summary.usable` counts the devices usable by their state alone: online without a reason, or
    with `capacity_low` as the only one. Any other reason, alone or beside it, takes a device out of the count."""
    devices = []
    for flags in COMBINATIONS:
        codes = {code for code, on in zip(REASONS, flags, strict=True) if on}
        devices.append(row(codes))
        assert fleet_state.usable(fleet_state.status_of(row(codes))) is (codes <= {CAPACITY_LOW}), codes
    # a row with its stored status and one judged from its fields: the same count
    for device in devices[::2]:
        device["status"] = fleet_state.status_of(device)
    assert fleet_state.usable_of(devices) == 2
    assert fleet_state.usable_of([]) == 0


def test_a_device_whose_starts_keep_failing_stays_usable() -> None:
    """Review 1 of #3811, point 1: usable follows from the state alone, and failed starts are no reason of a state. So a
    device the scheduler passes over for its failed starts counts, online or low on capacity, and one that is paused
    does not count for that reason, whatever its starts."""
    calm = {"online": True, "state": "active", "start_failures": {**FAILING, "count": 0, "failing": False}}
    failing = {**calm, "start_failures": FAILING}
    for device in (calm, failing, {**failing, "capacity_low": True}):
        assert fleet_state.usable(fleet_state.status_of(device)) is True
        assert fleet_state.usable_of([device]) == 1
    assert fleet_state.usable_of([{**failing, "pause": {"at": "2026-12-26T09:00:00.000Z"}}]) == 0


def test_the_devices_low_on_capacity_are_counted_whatever_their_state() -> None:
    """FLEET-SUMMARY-TOTALS: `summary.capacity_low` is no count of `restricted`: a paused or offline device low on
    capacity counts, a device restricted for another reason does not."""
    devices = [row({CAPACITY_LOW}), row({CAPACITY_LOW, PAUSED}), row({CAPACITY_LOW, OFFLINE}), row({NOT_ACTIVE})]
    assert fleet_state.capacity_low_of(devices) == 3
    assert fleet_state.counts_of(devices)[RESTRICTED] == 2
    assert fleet_state.capacity_low_of([]) == 0
