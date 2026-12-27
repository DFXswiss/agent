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
    START_FAILURES,
)

COMBINATIONS = list(itertools.product((False, True), repeat=len(REASONS)))
"""Every combination of the seven reasons: 128."""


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
    """A device row of the fleet's answer for which exactly the reasons `codes` apply."""
    return {
        "online": OFFLINE not in codes,
        "last_seen_at": "2026-12-26T10:00:00.000Z",
        "pause": {"at": "2026-12-26T09:00:00.000Z", "by": None, "reason": None} if PAUSED in codes else None,
        "capacity_low": CAPACITY_LOW in codes,
        "runner_version": {"state": BELOW_MINIMUM_VERSION if BELOW_MINIMUM_VERSION in codes else "current"},
        "start_failures": {"failing": START_FAILURES in codes, "count": 3 if START_FAILURES in codes else 0},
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
    assert len(COMBINATIONS) == 2 ** len(REASONS) == 128
    assert states == set(fleet_state.STATES)


def test_since_is_named_where_the_hub_knows_it() -> None:
    found = fleet_state.status_of(row(set(REASONS)))
    since = {item["code"]: item.get("since") for item in found["reasons"]}
    assert since == {
        OFFLINE: "2026-12-26T10:00:00.000Z",
        PAUSED: "2026-12-26T09:00:00.000Z",
        CAPACITY_LOW: None,
        BELOW_MINIMUM_VERSION: None,
        START_FAILURES: None,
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
    assert sum(found.values()) == len(devices) == 128
    # offline: every combination with offline (64); paused: with paused, not offline (32); online: none (1)
    assert found == {ONLINE: 1, PAUSED: 32, RESTRICTED: 31, OFFLINE: 64}
    assert fleet_state.counts_of([]) == {ONLINE: 0, PAUSED: 0, RESTRICTED: 0, OFFLINE: 0}
