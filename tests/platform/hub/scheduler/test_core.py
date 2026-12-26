"""U-HUB-scheduler (core): the order of ADR-819 - the eligible device with the lowest stored load score, the smallest
device ID among equal scores - with the eligibility as a yes or no before it, the waiting reasons, the estimates, the
placement log and the capacity warning of 03-api.md section 4.6.2 as tables; several VMs per workgroup, pending
sessions, keys and a chosen device (ADR-075)."""

from __future__ import annotations

import itertools
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_hub.capacity import disk
from agent_hub.scheduler import counters, diskroom
from agent_hub.scheduler.core import (
    CAPACITY_FIELDS,
    CAPACITY_REASONS,
    CATEGORIES,
    DEVICE_OUTDATED,
    DISK_SIZE,
    LOAD_FRESH_SECONDS,
    LOAD_FULL_PCT,
    LOAD_KEYS,
    LOAD_UNKNOWN,
    MAX_COUNT,
    OPTIONAL_KEYS,
    Candidate,
    Capacity,
    Decision,
    Load,
    NoPlacement,
    Placement,
    Vm,
    choose,
    free_share,
    judge,
    measurement,
    score,
)

A = "01900000-0000-7000-8000-00000000000a"
B = "01900000-0000-7000-8000-00000000000b"
C = "01900000-0000-7000-8000-00000000000c"
D = "01900000-0000-7000-8000-00000000000d"
E = "01900000-0000-7000-8000-00000000000e"
F = "01900000-0000-7000-8000-00000000000f"
ROOT = Path(__file__).resolve().parents[4]
NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)
"""The hub's clock of every decision of this file."""


def measured(score_pct: int, age: float = 0) -> Load:
    """A stored score measured `age` seconds before `NOW`."""
    return Load(score=score_pct, measured_at=NOW - timedelta(seconds=age))


def cap(
    *,
    free: int = 4,
    total: int = 8,
    budget: int = 65536,
    used: int = 0,
    pool: int = 0,
    per_vm: int = 0,
    disk: int | None = None,
    host_free: int | None = None,
) -> Capacity:
    return Capacity(
        vm_memory_budget_mib=budget,
        vm_memory_used_mib=used,
        vm_slots_total=total,
        vm_slots_free=free,
        pool_ready=pool,
        sessions_per_vm=per_vm,
        disk_free_mib=disk,
        optional={} if host_free is None else {"memory_free_mib": host_free},
    )


def dev(
    device_id: str,
    *,
    load: int | None = 50,
    age: float = 0,
    online: bool = True,
    vm: str | None = None,
    vms: tuple[Vm, ...] = (),
    pending: int = 0,
    refused: bool = False,
    keys: bool = True,
    unpaid: bool = False,
    pinned_vm: str | None = None,
    start_failures: int = 0,
    **capacity: Any,
) -> Candidate:
    """A candidate with the stored score `load` (None: it never reported one), measured `age` seconds ago."""
    found = (Vm("vm-0000000a", vm),) if vm is not None else vms
    return Candidate(
        device_id=device_id,
        online=online,
        capacity=cap(**capacity),
        vms=found,
        pending=pending,
        refused=refused,
        keys=keys,
        unpaid=unpaid,
        pinned_vm=pinned_vm,
        load=None if load is None else measured(load, age),
        start_failures=start_failures,
    )


def pick(candidates: list[Candidate], *, preferred: str | None = None) -> Decision:
    return choose(candidates, now=NOW, preferred=preferred)


# --- the score ---


@pytest.mark.parametrize(
    ("cpu", "memory", "expected"),
    [
        (100, 50, 100),  # the owner's first example: the CPU at 100 % makes the device 100 %
        (50, 50, 50),  # the owner's second example: both at 50 % make it 50 %
        (12, 72, 72),  # the scarcer resource decides, whichever it is
        (72, 12, 72),
        (0, 0, 0),
        (100, 100, 100),
        (250, 3, 100),  # never more than 100
    ],
)
def test_the_score_is_the_larger_of_cpu_use_and_ram_use(cpu: int, memory: int, expected: int) -> None:
    assert score(cpu, memory) == expected
    assert score(cpu, memory) <= LOAD_FULL_PCT


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (7, 7),
        (0, 0),
        (-3, 0),  # never negative
        (2**53 - 1, 2**53 - 1),
        (2**53, 2**53 - 1),  # never beyond the largest count of the contracts
        (True, 0),  # a boolean is no counter, though Python counts it as an integer
        (2.5, 0),
        ("12", 0),
        (None, 0),
    ],
)
def test_a_reported_counter_is_read_once_for_the_scheduler_and_the_disk_stamp(value: object, expected: int) -> None:
    """`counters.count`, the one reading of a reported counter (`Capacity.of`, `diskroom.stamp`): a non-negative
    integer up to `MAX_COUNT`, anything else 0; both callers read it alike."""
    assert counters.count(value) == expected
    assert MAX_COUNT == 2**53 - 1
    assert Capacity.of({"vm_slots_free": value}).vm_slots_free == expected
    assert diskroom.stamp({diskroom.BASE: value}) == ((diskroom.BASE, expected),)


def holds(item: Candidate) -> bool:
    """The device's disk holds one new session VM."""
    return not item.disk_short(item.new_disk_mib(1))


def test_a_reservation_judged_against_other_figures_gives_no_room() -> None:
    """`Reserved.measured`: the disk of the live image builds in a reservation counts only beside the figures it was
    judged against (`Reserved.image_figures`, a `diskroom.stamp`); beside other ones - a heartbeat between the two
    reads - neither a session VM's room (`diskroom.session_room_mib`: `REFUSED`, never read as room; the free figure's
    disk share 0) nor a work VM's disk (`capacity.disk.judge`: `LATER`) is judged. Without an image build counted
    (None, the switch off) the figures are judged as before; the stamp is no part of the comparison of two
    reservations."""
    figures = {
        diskroom.CONTAINER_FREE: 40 * 1024,
        diskroom.CONTAINER_GROWTH: 0,
        diskroom.MEASURED_AT: 100,
        DISK_SIZE: 120 * 1024,
    }
    same = diskroom.Reserved(work_mib=10 * 1024, image_figures=diskroom.stamp(figures))
    other = replace(same, image_figures=diskroom.stamp({**figures, diskroom.MEASURED_AT: 99}))
    unstamped = replace(same, image_figures=None)
    assert same == other == unstamped
    assert (same.measured(figures), other.measured(figures), unstamped.measured(figures)) == (True, False, True)
    rooms = [diskroom.session_room_mib(figures, found) for found in (same, other, unstamped)]
    assert rooms == [30 * 1024, diskroom.REFUSED, 30 * 1024]
    capacity = Capacity.of(figures)
    judged = [disk.judge(capacity, 20 * 1024, reserved=found) for found in (same, other, unstamped)]
    assert judged == [disk.FITS, disk.LATER, disk.FITS]
    shares = [free_share(0, 0, figures, found).disk_milli for found in (same, other, unstamped)]
    assert shares == [250, 0, 250]


POOL_TWO = {"pool_ready": 2, "vm_pool_cpus": 1}
"""Two ready one-core pool VMs: with another workgroup's pending one-core VM, a one-core placement's need is negative
(`Candidate.new_disk_mib`: the pool serves both, and the other workgroup's reserved clone comes back)."""


@pytest.mark.parametrize(
    ("figures", "judged_against", "admitted"),
    [
        (  # a heartbeat between the two reads: the stamps differ
            {**POOL_TWO, diskroom.CONTAINER_FREE: 10 * 1024, diskroom.CONTAINER_GROWTH: 0, diskroom.MEASURED_AT: 100},
            {diskroom.CONTAINER_FREE: 10 * 1024, diskroom.CONTAINER_GROWTH: 0, diskroom.MEASURED_AT: 99},
            False,
        ),
        ({**POOL_TWO, "disk_free_mib": 1024 * 1024}, None, False),  # the promise beside no measured figure
        (  # the control: the figures the reservation was judged against, measured - a negative room, compared
            {**POOL_TWO, diskroom.CONTAINER_FREE: 10 * 1024, diskroom.CONTAINER_GROWTH: 0, diskroom.MEASURED_AT: 100},
            None,
            True,
        ),
    ],
    ids=["other_stamp", "no_measured_figure", "measured"],
)
def test_a_refused_room_admits_no_negative_need(
    figures: dict[str, int], judged_against: dict[str, int] | None, *, admitted: bool
) -> None:
    """Review 2 of #2231 at 0c4c085: a refusal was the room -1, and a placement's need may be negative - here -15 GiB,
    where two ready pool VMs serve this session and another workgroup's pending one-core VM, whose reserved clone
    comes back -, so `need <= room` admitted beside figures that may not be judged at all. The refusal is no number
    now (`diskroom.REFUSED`) and `Candidate.disk_short` answers it first; a genuinely measured negative room (the
    control: 10 GiB free less the image build's 10 GiB and the other workgroup's 15 GiB) is still compared as before."""
    promise = diskroom.Reserved(
        work_mib=10 * 1024,
        pending=(("other-wg", 15 * 1024),),
        claims=(("other-wg", 1, 1),),
        image_figures=diskroom.stamp(figures if judged_against is None else judged_against),
        image_mib=10 * 1024,
    )
    room = diskroom.session_room_mib(figures, promise)
    assert (room == -15 * 1024) is admitted
    assert (room is diskroom.REFUSED) is not admitted
    candidate = replace(dev(A), capacity=Capacity.of(figures), reserved=promise, session_cpus=1)
    assert holds(replace(candidate, session_disk_mib=15 * 1024)) is admitted


@pytest.mark.parametrize(
    "unmeasured",
    [{"disk_free_mib": 1024 * 1024}, {"disk_free_mib": 1024 * 1024, diskroom.ROOM: 500 * 1024}],
    ids=["no_measured_figure", "legacy_room"],
)
def test_an_image_builds_promise_beside_no_measured_figures_admits_nothing(unmeasured: dict[str, int]) -> None:
    """`Reserved.measured` with an outstanding promise to an image build (`Reserved.image_mib`): a heartbeat after the
    measured placement that carries no measured disk figure - none, or only the legacy room - cannot account for the
    promise, so neither a work VM's disk (`capacity.disk.judge`: `LATER`, never the legacy `FITS`) nor a session VM's
    room (`diskroom.session_room_mib`: `REFUSED`) nor the session's fallback to the free disk (`Candidate.disk_short`)
    admits, although both reads saw the same figures; a measured heartbeat admits again. Without a promise
    (`image_mib` 0) the same figures are judged as before, and with the switch off (`image_figures` None) nothing is
    compared."""
    promise = diskroom.Reserved(work_mib=10 * 1024, image_figures=diskroom.stamp(unmeasured), image_mib=10 * 1024)
    without = replace(promise, image_mib=0)
    off = replace(promise, image_figures=None)
    found = (promise, without, off)
    assert [item.measured(unmeasured) for item in found] == [False, True, True]
    capacity = Capacity.of(unmeasured)
    assert [disk.judge(capacity, 20 * 1024, reserved=item) for item in found] == [disk.LATER, disk.FITS, disk.FITS]
    assert [diskroom.session_room_mib(unmeasured, item) for item in found] == [diskroom.REFUSED, None, None]
    held = [holds(replace(dev(A), capacity=capacity, reserved=item)) for item in found]
    assert held == [False, True, True]
    measured_again = {**unmeasured, diskroom.CONTAINER_FREE: 100 * 1024, diskroom.CONTAINER_GROWTH: 0}
    recovered = replace(promise, image_figures=diskroom.stamp(measured_again))
    assert recovered.measured(measured_again)
    assert disk.judge(Capacity.of(measured_again), 20 * 1024, reserved=recovered) == disk.FITS
    assert diskroom.session_room_mib(measured_again, recovered) == 90 * 1024
    assert holds(replace(dev(A), capacity=Capacity.of(measured_again), reserved=recovered))
    incomplete = {**unmeasured, diskroom.CONTAINER_FREE: 100 * 1024}
    assert not replace(promise, image_figures=diskroom.stamp(incomplete)).measured(incomplete)


def test_a_measurement_is_both_figures_or_none() -> None:
    assert LOAD_KEYS == ("cpu_use_pct", "memory_use_pct")
    assert measurement({"cpu_use_pct": 63, "memory_use_pct": 47}) == (63, 47)
    assert measurement({"cpu_use_pct": 0, "memory_use_pct": 0}) == (0, 0)
    assert measurement({}) is None
    assert measurement({"cpu_use_pct": 63}) is None
    assert measurement({"memory_use_pct": 47}) is None
    # the counters of ADR-626 are no measurement
    assert measurement({"cpu_load_pct": 167, "cpu_load_max_pct": 94}) is None


def test_a_score_is_fresh_for_thirty_seconds() -> None:
    """ADR-819 section 6: two heartbeat intervals, both times from the hub's clock."""
    assert LOAD_FRESH_SECONDS == 30
    assert measured(10, 0).fresh(NOW) is True
    assert measured(10, 30).fresh(NOW) is True
    assert measured(10, 30.001).fresh(NOW) is False
    assert measured(10, 31).fresh(NOW) is False
    assert (measured(10, 30).age_seconds(NOW), measured(10, 31).age_seconds(NOW)) == (30, 31)
    assert measured(10, 3600).age_seconds(NOW) == 3600
    # the age is rounded up: a score a moment past the bound is named with 31 seconds, never with 30
    assert (measured(10, 30.001).age_seconds(NOW), measured(10, 0.2).age_seconds(NOW)) == (31, 1)
    # a time ahead of the clock (two hub processes) is fresh and counts as age 0
    ahead = measured(10, -5)
    assert (ahead.fresh(NOW), ahead.age_seconds(NOW)) == (True, 0)


# --- the order ---

# (name, candidates, expected device, expected estimate)
ORDER_TABLE: list[tuple[str, list[Candidate], str, int]] = [
    # the cases of ADR-626: its table of 2026-12-04 ...
    (
        "ADR-626 table: A 97 %, B 72 %, C 12 %",
        [dev(A, load=97, vm="running"), dev(B, load=72), dev(C, load=12)],
        C,
        8000,
    ),
    # ... and of its addendum of 2026-12-07: a small device at 95 % without free memory, the large ones at 36-38 %
    (
        "ADR-626 addendum: 95 % and no free memory against 38 %",
        [dev(A, load=95, vm="running", free=0, host_free=0), dev(B, load=38, free=30, host_free=300000)],
        B,
        8000,
    ),
    (
        "ADR-626 addendum: 95 % against 38 % and 36 %",
        [dev(A, load=95, vm="running", free=0, host_free=0), dev(B, load=38, free=30), dev(C, load=36, free=30)],
        C,
        8000,
    ),
    ("one point decides: no steps", [dev(A, load=21), dev(B, load=20)], B, 8000),
    ("a running VM of the workgroup attracts nothing", [dev(A, load=51, vm="running"), dev(B, load=50)], B, 8000),
    ("a stopped VM of the workgroup attracts nothing", [dev(A, load=51, vm="stopped"), dev(B, load=50)], B, 8000),
    (
        "free slots, a warm pool and free memory order nothing",
        [dev(A, load=30, free=1, used=60000), dev(B, load=31, free=8, pool=3, host_free=60000)],
        A,
        8000,
    ),
    ("tie: the smallest device ID", [dev(C, load=40), dev(A, load=40), dev(B, load=40)], A, 8000),
    ("tie at 100: the smallest device ID", [dev(B, load=100), dev(A, load=100)], A, 8000),
    ("tie: a running VM does not break it", [dev(A, load=40), dev(B, load=40, vm="running")], A, 8000),
    ("tie: more free slots do not break it", [dev(A, load=40, free=1), dev(B, load=40, free=8, pool=2)], A, 8000),
    ("an idle device", [dev(A, load=1), dev(B, load=0)], B, 8000),
    # which case of the room applies gives the countdown estimate and nothing else
    ("the lowest score with a running VM", [dev(A, load=10, vm="running"), dev(B, load=20)], A, 2500),
    ("the lowest score with a stopped VM", [dev(A, load=10, vm="stopped"), dev(B, load=20)], A, 6500),
    ("the lowest score with a VM in another state", [dev(A, load=10, vm="other"), dev(B, load=20)], A, 8000),
    ("the lowest score with a warm pool", [dev(A, load=10, pool=1), dev(B, load=20, vm="running")], A, 3000),
]


@pytest.mark.parametrize(("name", "candidates", "expected", "estimate"), ORDER_TABLE, ids=[r[0] for r in ORDER_TABLE])
def test_the_lowest_score_wins(name: str, candidates: list[Candidate], expected: str, estimate: int) -> None:
    decision = pick(candidates)
    assert decision == Placement(device_id=expected, estimate_ms=estimate), name
    # the same inputs give the same device, whatever their order
    assert {pick(list(permutation)) for permutation in itertools.permutations(candidates)} == {decision}
    lowest = min(item.load.score for item in candidates if item.load is not None)
    assert next(item for item in candidates if item.device_id == expected).load == measured(lowest)


def test_the_order_is_the_score_then_the_device_id() -> None:
    candidates = [dev(C, load=40), dev(D, load=7), dev(B, load=40), dev(A, load=41), dev(E, load=None)]
    judged = judge(candidates, NOW)
    assert [(value, item.device_id) for value, item, _fit in judged.eligible] == [(7, D), (40, B), (40, C), (41, A)]
    # the same order whatever the order of the candidates
    assert judge(reversed(candidates), NOW).eligible == judged.eligible
    assert [(item.device_id, reason) for item, reason in judged.not_eligible] == [(E, "none")]


# --- eligibility: a yes or a no before the order ---

# (name, the device that fails one point - with the lowest score of all -, the word of the placement log)
NOT_ELIGIBLE: list[tuple[str, Candidate, str]] = [
    ("offline", dev(A, load=0, online=False, vm="running"), "offline"),
    ("without the keys", dev(A, load=0, keys=False, vm="running"), "keys"),
    ("unpaid", dev(A, load=0, unpaid=True), "unpaid"),
    ("never reported a score", dev(A, load=None, vm="running"), "none"),
    ("its score is 31 seconds old", dev(A, load=0, age=31, vm="running"), "stale(31)"),
    ("its score is an hour old", dev(A, load=0, age=3600), "stale(3600)"),
    ("no free slot and no VM", dev(A, load=0, free=0), "full(slots)"),
    ("the disk too full for a new VM", dev(A, load=0, disk=1000), "full(disk need_mib=20480 free_mib=1000)"),
    (
        "its VM is full and no slot is free",
        dev(A, load=0, per_vm=2, free=0, vms=(Vm("vm-1", "running", 2),)),
        "full(slots)",
    ),
    ("refused the workgroup since its last report", dev(A, load=0, refused=True, vm="running"), "refused"),
]


@pytest.mark.parametrize(("name", "failing", "word"), NOT_ELIGIBLE, ids=[row[0] for row in NOT_ELIGIBLE])
def test_a_device_that_fails_one_point_is_no_candidate_whatever_its_score(
    name: str, failing: Candidate, word: str
) -> None:
    other = dev(B, load=99)
    decision = pick([failing, other])
    assert isinstance(decision, Placement), name
    assert decision.device_id == B
    assert (
        decision.detail == f"score=99 new_vm=yes pinned=no candidates={B}:99 occupied={B}:0/1 not_eligible={A}:{word}"
    )
    # alone it takes no session: there is no last resort
    assert isinstance(pick([failing]), NoPlacement)


def test_a_score_of_exactly_thirty_seconds_is_still_eligible() -> None:
    assert pick([dev(A, load=0, age=30), dev(B, load=99)]) == Placement(A, 8000)
    assert pick([dev(A, load=0, age=31), dev(B, load=99)]) == Placement(B, 8000)


def test_the_first_failed_point_is_named_in_the_order_of_the_points() -> None:
    """offline, keys, unpaid, none or stale, full, refused (ADR-819 sections 5 and 11)."""
    everything = dev(A, online=False, keys=False, unpaid=True, load=None, free=0, refused=True)
    steps = [
        (everything, "offline"),
        (replace(everything, online=True), "keys"),
        (replace(everything, online=True, keys=True), "unpaid"),
        (replace(everything, online=True, keys=True, unpaid=False), "none"),
        (replace(everything, online=True, keys=True, unpaid=False, load=measured(5, 40)), "stale(40)"),
        (replace(everything, online=True, keys=True, unpaid=False, load=measured(5)), "full(slots)"),
        (replace(dev(A, refused=True), load=measured(5)), "refused"),
    ]
    for item, word in steps:
        ((_found, reason),) = judge([item], NOW).not_eligible
        assert reason == word


# (name, candidates, the chosen device, expected waiting reason)
WAITING: list[tuple[str, list[Candidate], str | None, str]] = [
    ("no devices at all", [], None, "device_offline"),
    ("only offline devices", [dev(A, online=False), dev(B, online=False, vm="running")], None, "device_offline"),
    ("an online device without room", [dev(A, free=0), dev(B, online=False, free=8)], None, "capacity_exhausted"),
    ("the only device refused the workgroup", [dev(A, refused=True, vm="running")], None, "capacity_exhausted"),
    ("the credit is used up", [dev(A, unpaid=True), dev(B, online=False)], None, "credit_exhausted"),
    ("the credit is used up and nothing is measured", [dev(A, unpaid=True, load=None)], None, "credit_exhausted"),
    # ADR-819 section 6: online, with the keys and paid, and none of them has a fresh score
    ("no device ever reported a score", [dev(A, load=None), dev(B, load=None)], None, "load_unknown"),
    ("every score is stale", [dev(A, age=31), dev(B, age=600, vm="running")], None, "load_unknown"),
    (
        "a stale score, an unmeasured and an offline device",
        [dev(A, age=31), dev(B, load=None), dev(C, online=False)],
        None,
        "load_unknown",
    ),
    (
        "an unmeasured device beside one without the keys",
        [dev(A, load=None), dev(B, keys=False)],
        None,
        "load_unknown",
    ),
    # one fresh score is enough to know the load: the reason is then the room
    ("a stale device beside a fresh full one", [dev(A, age=31), dev(B, free=0)], None, "capacity_exhausted"),
    ("keys missing on the only device with room", [dev(A, keys=False, free=4), dev(B, free=0)], None, "keys_pending"),
    ("keys missing on the only device", [dev(A, keys=False, load=None)], None, "keys_pending"),
    ("keys missing and no room anywhere", [dev(A, keys=False, free=0)], None, "capacity_exhausted"),
    (
        "pending sessions use the room first",
        [dev(A, per_vm=3, free=0, vms=(Vm("vm-1", "running", 1),), pending=2)],
        None,
        "capacity_exhausted",
    ),
    (
        "a stopped VM without room",
        [dev(A, per_vm=1, free=0, vms=(Vm("vm-1", "stopped", 1),))],
        None,
        "capacity_exhausted",
    ),
    (
        "the booting VM of a pending session",
        [dev(A, per_vm=2, free=0, vms=(Vm("vm-1", "running", 2),))],
        None,
        "capacity_exhausted",
    ),
    # a chosen device is a preference (rule E-78): when it is no candidate or cannot take the session, the reason is
    # the one of all candidates, never `placement_offline` or `placement_full`
    ("chosen: gone", [], A, "device_offline"),
    ("chosen: offline", [dev(A, online=False, vm="running")], A, "device_offline"),
    ("chosen: unpaid", [dev(A, unpaid=True)], A, "credit_exhausted"),
    ("chosen: without the keys", [dev(A, keys=False, vm="running")], A, "keys_pending"),
    ("chosen: never reported a score", [dev(A, load=None, vm="running")], A, "load_unknown"),
    ("chosen: a stale score", [dev(A, age=31, vm="running")], A, "load_unknown"),
    ("chosen: no room", [dev(A, free=0)], A, "capacity_exhausted"),
    ("chosen: refused the workgroup since its last report", [dev(A, refused=True)], A, "capacity_exhausted"),
    ("chosen: offline beside a full device", [dev(A, online=False), dev(B, free=0)], A, "capacity_exhausted"),
]


@pytest.mark.parametrize(("name", "candidates", "preferred", "reason"), WAITING, ids=[row[0] for row in WAITING])
def test_no_eligible_device_the_session_waits(
    name: str, candidates: list[Candidate], preferred: str | None, reason: str
) -> None:
    decision = pick(candidates, preferred=preferred)
    assert decision == NoPlacement(reason), name
    assert isinstance(decision, NoPlacement)
    # a chosen candidate that was left is named first with the point it failed on, then every candidate
    chosen = [item for item in candidates if item.device_id == preferred]
    left = f"preferred={preferred}:{judge(chosen, NOW, strain=True).not_eligible[0][1]} " if chosen else ""
    assert decision.detail.startswith(f"{left}not_eligible=")
    assert decision.detail.removeprefix(left).count(":") == len(candidates)
    assert {pick(list(permutation), preferred=preferred) for permutation in itertools.permutations(candidates)} == {
        decision
    }


def test_the_waiting_log_names_the_devices_without_a_measurement() -> None:
    decision = pick([dev(A, load=None), dev(B, age=44), dev(C, online=False)])
    assert decision == NoPlacement(LOAD_UNKNOWN)
    assert decision.detail == f"not_eligible={A}:none,{B}:stale(44),{C}:offline"
    assert pick([]).detail == "not_eligible=-"


def test_a_chosen_device_is_taken_while_eligible_and_its_score_decides_nothing() -> None:
    """ADR-819 section 5: a full score does not keep a session off the device an operator chose, also beside a device
    with a lower score."""
    decision = pick([dev(A, load=100), dev(B, load=1)], preferred=A)
    assert decision == Placement(A, 8000)
    assert isinstance(decision, Placement)
    assert (
        decision.detail
        == f"score=100 new_vm=yes pinned=yes candidates={A}:100,{B}:1 occupied={A}:0/1,{B}:0/1 not_eligible=-"
    )


def test_a_chosen_device_that_cannot_take_the_session_is_left_for_another() -> None:
    """Rule E-78 point 6: the hub gives the work to another device when the chosen one cannot take it."""
    decision = pick([dev(A, online=False), dev(B, load=40), dev(C, load=60)], preferred=A)
    assert decision == Placement(B, 8000)
    assert isinstance(decision, Placement)
    assert decision.detail == (
        f"score=40 new_vm=yes pinned=no preferred={A}:offline candidates={B}:40,{C}:60"
        f" occupied={B}:0/1,{C}:0/1 not_eligible={A}:offline"
    )
    # a chosen device that is no candidate at all: the choice as without one, nothing named
    assert pick([dev(B, load=40)], preferred=A) == pick([dev(B, load=40)])
    assert "preferred=" not in pick([dev(B, load=40)], preferred=A).detail


V1, V2, V3 = "vm-0000000a", "vm-0000000b", "vm-0000000c"


def test_a_chosen_vm_counts_alone_and_a_full_one_is_left() -> None:
    vms = (Vm(V1, "running", 2), Vm(V2, "running", 0))
    assert pick([dev(A, per_vm=2, vms=vms, pinned_vm=V2)], preferred=A) == Placement(A, 2500)
    # the chosen VM is full: the device is judged without it and takes a new VM (no free slot: another device)
    full = pick([dev(A, per_vm=2, vms=vms, pinned_vm=V1, pending=3)], preferred=A)
    assert isinstance(full, Placement)
    assert full.device_id == A
    assert f"preferred={A}:full(vm)" in full.detail
    assert pick([dev(A, per_vm=2, free=0, vms=(Vm(V1, "running", 2),), pinned_vm=V1)], preferred=A) == NoPlacement(
        "capacity_exhausted"
    )
    assert pick([dev(A, online=False, vm="running", pinned_vm=V1)], preferred=A) == NoPlacement("device_offline")
    assert pick([dev(A, vm="running", keys=False, pinned_vm=V1)], preferred=A) == NoPlacement("keys_pending")
    assert pick([dev(A, vm="running", load=None, pinned_vm=V1)], preferred=A) == NoPlacement("load_unknown")


# --- the room of a device (ADR-075 section 3): a yes or a no, and the countdown estimate ---

# (name, candidate, level of the fit, needs a new VM, estimate)
ROOM: list[tuple[str, Candidate, int, bool, int | None]] = [
    ("a running VM", dev(A, vm="running"), 1, False, 2500),
    ("a running VM without a free slot", dev(A, free=0, vm="running"), 1, False, 2500),
    (
        "a current runner reports no number: a running VM has room",
        dev(A, free=0, vms=(Vm(V1, "running", 40),)),
        1,
        False,
        2500,
    ),
    ("room left after pending", dev(A, per_vm=3, free=0, vms=(Vm(V1, "running", 1),), pending=1), 1, False, 2500),
    # ADR-2928: beside a running VM of the workgroup no disk of a further session VM is asked for, also not of a runner
    # that measures its VM's room (#1855 asked for one); a further VM it needs all the same is its own last check
    (
        "the disk too full beside a running VM whose room the runner measures",
        dev(A, disk=0, vm="running"),
        1,
        False,
        2500,
    ),
    ("the disk too full but a running VM with room by count", dev(A, per_vm=4, disk=0, vm="running"), 1, False, 2500),
    ("a stopped VM", dev(A, free=0, vm="stopped"), 2, False, 6500),
    (
        "a stopped VM with room beside a full running one",
        dev(A, per_vm=2, free=0, vms=(Vm(V1, "running", 2), Vm(V2, "stopped", 0))),
        2,
        False,
        6500,
    ),
    ("a VM in another state", dev(A, free=0, vm="other"), 3, False, 8000),
    ("a VM in another state with a warm pool", dev(A, pool=1, vm="other"), 3, False, 3000),
    ("a free slot", dev(A, free=1), 3, True, 8000),
    ("a free slot and enough disk", dev(A, free=1, disk=20480), 3, True, 8000),
    ("no free slot but a ready pool VM", dev(A, free=0, pool=1), 3, True, 3000),
    ("a full running VM: a new VM on the same device", dev(A, per_vm=2, vms=(Vm(V1, "running", 2),)), 3, True, 8000),
    (
        "a full running VM and a ready pool VM",
        dev(A, per_vm=1, free=0, pool=1, vms=(Vm(V1, "running", 1),)),
        3,
        True,
        3000,
    ),
    (
        "any number of VMs of the workgroup",
        dev(A, per_vm=1, vms=tuple(Vm(f"vm-{n:08x}", "running", 1) for n in range(50))),
        3,
        True,
        8000,
    ),
    (
        "the new VM of a pending session has room for one more",
        dev(A, per_vm=2, free=1, vms=(Vm(V1, "running", 2),), pending=1),
        3,
        False,
        8000,
    ),
    ("a pending session on a fresh device", dev(A, per_vm=2, free=1, pending=1), 3, False, 8000),
    ("a pending session without a number: its new VM has room", dev(A, free=1, pending=1), 3, False, 8000),
    (
        "pending sessions beyond the room take the last slot",
        dev(A, per_vm=2, free=1, vms=(Vm(V1, "running", 2),), pending=2),
        0,
        False,
        None,
    ),
    ("no free slot and no VM", dev(A, free=0), 0, False, None),
    ("the disk too full for a new VM", dev(A, disk=20479), 0, False, None),
    ("a full VM and no slot", dev(A, per_vm=2, free=0, vms=(Vm(V1, "running", 2),)), 0, False, None),
]


@pytest.mark.parametrize(("name", "candidate", "level", "new_vm", "estimate"), ROOM, ids=[row[0] for row in ROOM])
def test_the_room_of_a_device(name: str, candidate: Candidate, level: int, new_vm: bool, estimate: int | None) -> None:
    fit = candidate.fit()
    assert (fit.level, fit.new_vm) == (level, new_vm), name
    decision = pick([candidate])
    if estimate is None:
        assert decision == NoPlacement("capacity_exhausted"), name
    else:
        assert decision == Placement(A, estimate), name
        assert isinstance(decision, Placement)
        assert f" new_vm={'yes' if new_vm else 'no'} " in decision.detail


def test_the_pending_sessions_count_against_the_slots() -> None:
    fit = dev(A, per_vm=2, free=3, pending=3).fit()
    assert (fit.pending_new_vms, fit.slots_free) == (2, 1)  # three pending sessions need two new VMs of two
    assert dev(A, free=3, pending=7).fit().pending_new_vms == 1  # no number per VM: one new VM takes them all
    assert dev(A, free=3).fit().pending_new_vms == 0


def test_the_room_of_a_vm_orders_nothing() -> None:
    """Two devices with the same score: the ID decides, not the fuller or emptier running VM."""
    candidates = [
        dev(B, load=30, per_vm=4, vms=(Vm(V1, "running", 0),)),
        dev(A, load=30, per_vm=4, vms=(Vm(V2, "running", 3),)),
        dev(C, load=30, per_vm=2, free=1),
    ]
    decisions = {pick(list(permutation)) for permutation in itertools.permutations(candidates)}
    assert decisions == {Placement(device_id=A, estimate_ms=2500)}
    assert [item.device_id for _score, item, _fit in judge(candidates, NOW).eligible] == [A, B, C]


# --- many sessions within one interval (ADR-819 section 7) ---


def test_every_session_between_two_measurements_goes_to_the_same_device() -> None:
    """The rule taken literally: the stored scores do not move between two measurements, the hub adds nothing for the
    sessions it just placed, so all of them go to the device with the lowest score while it stays eligible."""
    devices = {A: dev(A, load=38, free=30), B: dev(B, load=36, free=30), C: dev(C, load=12, total=3, free=3)}
    placed = []
    for _ in range(25):
        decision = pick(list(devices.values()))
        assert isinstance(decision, Placement)
        placed.append(decision.device_id)
        # the placement books the pending session (room), never a figure of the order
        devices[decision.device_id] = replace(devices[decision.device_id], pending=len(placed))
        assert devices[decision.device_id].load == measured(12)
    assert placed == [C] * 25


def test_what_bounds_a_burst_is_the_room_not_the_order() -> None:
    """A device without room for one more VM is no candidate: the burst goes on at the next lowest score."""
    devices = {A: dev(A, load=38, per_vm=1, free=30), C: dev(C, load=12, per_vm=1, total=3, free=3)}
    placed = []
    for _ in range(5):
        decision = pick(list(devices.values()))
        assert isinstance(decision, Placement)
        placed.append(decision.device_id)
        there = devices[decision.device_id]
        devices[decision.device_id] = replace(there, pending=there.pending + 1)
    assert placed == [C, C, C, A, A]


# --- the placement log ---


def test_the_placement_names_the_scores_of_all_candidates() -> None:
    """ADR-819 section 11: every eligible device with the score the decision used, in the order of the decision, and
    every other device with the first point it failed on."""
    decision = pick(
        [
            dev(A, load=97, vm="running"),
            dev(B, load=72),
            dev(C, load=12),
            dev(D, load=None),
            dev(E, load=3, age=45),
            dev(F, load=0, online=False),
        ]
    )
    assert isinstance(decision, Placement)
    assert decision.device_id == C
    assert decision.detail == (
        f"score=12 new_vm=yes pinned=no candidates={C}:12,{B}:72,{A}:97"
        f" occupied={C}:0/1,{B}:0/1,{A}:0/1 not_eligible={D}:none,{E}:stale(45),{F}:offline"
    )
    alone = pick([dev(A, load=64, vm="running")])
    assert isinstance(alone, Placement)
    assert alone.detail == f"score=64 new_vm=no pinned=no candidates={A}:64 occupied={A}:0/1 not_eligible=-"
    # the text is no part of the decision
    assert alone == Placement(A, 2500)
    assert NoPlacement("load_unknown", detail="x") == NoPlacement("load_unknown")


# --- waiting reasons ---


def test_categories_cover_every_waiting_reason() -> None:
    assert set(CATEGORIES.values()) == {
        "waiting_for_capacity",
        "waiting_for_device",
        "waiting_for_credit",
        "interrupted",  # ADR-087: the main session's device failed
    }
    assert {"capacity_exhausted", "wg_vm_limit", "no_device", "platform_access_required"} <= set(CATEGORIES)
    assert CATEGORIES[LOAD_UNKNOWN] == "waiting_for_device"


def test_every_reason_this_file_expects_is_a_known_waiting_reason() -> None:
    assert {reason for _name, _candidates, _pinned, reason in WAITING} <= set(CATEGORIES)


# --- the capacity warning: room, not load ---


@pytest.mark.parametrize(
    ("capacity", "low"),
    [
        ({"vm_slots_total": 10, "vm_slots_free": 1}, False),
        ({"vm_slots_total": 10, "vm_slots_free": 0}, True),
        ({"vm_slots_total": 56, "vm_slots_free": 5}, True),
        ({"vm_slots_total": 56, "vm_slots_free": 6}, False),
        ({"vm_slots_total": 0, "vm_slots_free": 0}, True),
    ],
)
def test_capacity_low_below_ten_percent(capacity: dict[str, int], low: bool) -> None:
    """A runner that reports no free memory: its VM slots, named as `slots`."""
    found = Capacity.of(capacity)
    assert found.low is low
    assert found.warning() == {"capacity_low": low, "capacity_reasons": ["slots"] if low else []}


GIB = 1024
BUSY_HOST = {"vm_memory_budget_mib": 488 * GIB, "vm_slots_total": 59, "vm_slots_free": 0, "cpus": 36}
"""A host of the finding of 2026-12-02 (placeholder numbers): 488 GiB above the reserve, 36 cores, no VM slot free."""


@pytest.mark.parametrize(
    ("reported", "reasons"),
    [
        ({"memory_free_mib": 259 * GIB}, []),
        # under a tenth of the RAM above the reserve free (exact integer form: 49971 MiB is the tenth)
        ({"memory_free_mib": 49971}, ["memory"]),
        ({"memory_free_mib": 49972}, []),
        ({"memory_free_mib": 0}, ["memory"]),
        # the load of the device is no reason of the warning, however high
        ({"memory_free_mib": 259 * GIB, "cpu_use_pct": 100, "memory_use_pct": 100}, []),
        # an older runner without `memory_free_mib`: short by its VM slots (none of 59 free)
        ({}, ["slots"]),
        ({"vm_slots_free": 6}, []),
    ],
)
def test_the_reasons_of_the_capacity_warning(reported: dict[str, int], reasons: list[str]) -> None:
    """`reasons` names what makes `low` true, in the order memory, promised, queued, slots; empty exactly when not
    low, and the served `memory_use` is short exactly by the really free memory or the slots."""
    capacity = Capacity.of({**BUSY_HOST, **reported})
    assert capacity.reasons == tuple(reasons)
    assert capacity.memory_use()["short"] is bool({"memory", "slots"} & set(reasons))
    assert capacity.low is bool(reasons)
    # the capacity as it is stored and served: without the load measurement, which the history and the device's two
    # load columns hold
    counters = {"vm_memory_used_mib": 0, "pool_ready": 0, **BUSY_HOST, **reported}
    assert capacity.json() == {key: value for key, value in counters.items() if key not in LOAD_KEYS}


def test_a_stored_capacity_with_the_counters_of_adr_626_gives_no_score_and_no_cpu_figure() -> None:
    """REVIEW.md, "A new formula, old data" (ADR-819 section 3): the stored `device.capacity` of a device may still
    hold `cpu_load_pct` and `cpu_load_max_pct` of its last heartbeat before the change. The hub reads neither: no
    reason `cpu`, no figure in the served capacity, no measurement."""
    stored = {**BUSY_HOST, "memory_free_mib": 259 * GIB, "cpu_load_pct": 167, "cpu_load_max_pct": 94}
    capacity = Capacity.of(stored)
    assert not {"cpu_load_pct", "cpu_load_max_pct"} & set(OPTIONAL_KEYS)
    assert capacity.reasons == ()
    assert capacity.low is False
    served = capacity.json()
    assert served == {"vm_memory_used_mib": 0, "pool_ready": 0, **BUSY_HOST, "memory_free_mib": 259 * GIB}
    assert measurement(served) is None
    fields = capacity.fields(None)
    assert "cpu_use" not in fields
    assert fields["load"] is None
    assert "cpu" not in CAPACITY_REASONS


def test_the_fields_of_a_device_row() -> None:
    capacity = Capacity.of({"memory_free_mib": 0})
    measured_free = Capacity.of({"memory_free_mib": 0, "memory_measured_free_mib": 0, "memory_queued_mib": 0})
    assert measured_free.reasons == ("memory",)
    # no RAM: no share of it in use; the reasons name the memory; a device that never reported a measurement
    assert capacity.fields(None) == {
        "capacity": capacity.json(),
        "capacity_low": True,
        "capacity_reasons": ["memory"],
        "memory_use": {"used_mib": 0, "budget_mib": 0, "share": 0, "short": True, "low_below_mib": 0},
        "load": None,
        "session_limit": None,
    }
    load = {"score_pct": 63, "cpu_pct": 63, "memory_pct": 47, "measured_at": "2026-12-08T12:00:00.000Z", "fresh": True}
    fields = capacity.fields(load)
    assert (
        tuple(fields)
        == CAPACITY_FIELDS
        == (
            "capacity",
            "capacity_low",
            "capacity_reasons",
            "memory_use",
            "load",
            "session_limit",
        )
    )
    assert fields["load"] == load
    assert fields["load"] is not load  # a copy: the row never shares the caller's object


def test_the_memory_figures_and_the_session_limit() -> None:
    """The memory in use is at most the budget; an older runner's session limit per VM is served, 0 is none."""
    capacity = Capacity.of({**BUSY_HOST, "vm_memory_used_mib": 600 * GIB, "sessions_per_vm": 4})
    assert capacity.memory_use()["used_mib"] == capacity.memory_use()["budget_mib"] == 488 * GIB
    assert capacity.memory_use()["share"] == 1
    assert capacity.memory_use()["low_below_mib"] == 488 * GIB / 10
    assert capacity.session_limit == 4
    assert Capacity.of({**BUSY_HOST, "sessions_per_vm": 0}).session_limit is None


M6 = {
    "vm_memory_budget_mib": 28672,
    "vm_memory_used_mib": 16853,
    "vm_slots_total": 3,
    "vm_slots_free": 1,
    "pool_ready": 0,
    "cpus": 12,
    "cpu_use_pct": 17,
    "memory_use_pct": 59,
}
"""The Mac mini of the owner's report (2026-12-04): 28 GiB above the reserve, 16.5 GiB in use, 11.5 GiB really free,
one VM slot free, the CPU at 17 % (the tenth of the RAM above the reserve is 2867.2 MiB)."""


@pytest.mark.parametrize(
    ("memory", "reasons", "host_free"),
    [
        # what the M6 really had: 11.5 GiB free, two work VMs of 8 GiB waiting in its queue - not "memory", the queue
        (
            {"memory_free_mib": 11818, "memory_measured_free_mib": 11818, "memory_queued_mib": 16384, "vms_queued": 2},
            ["queued"],
            0,
        ),
        # the queue leaves more than a tenth: nothing is short
        (
            {"memory_free_mib": 11818, "memory_measured_free_mib": 11818, "memory_queued_mib": 8192, "vms_queued": 1},
            [],
            3626,
        ),
        # on the tenth: 2868 MiB left is not short, 2867 MiB is (exact integer form)
        ({"memory_free_mib": 11818, "memory_measured_free_mib": 11818, "memory_queued_mib": 8950}, [], 2868),
        ({"memory_free_mib": 11818, "memory_measured_free_mib": 11818, "memory_queued_mib": 8951}, ["queued"], 2867),
        # really short of memory (measured) with VMs waiting: both are named (the queue's verdict is never a guess)
        (
            {"memory_free_mib": 1000, "memory_measured_free_mib": 1000, "memory_queued_mib": 8192, "vms_queued": 1},
            ["memory", "queued"],
            0,
        ),
        # really short of memory, nothing waits: `memory` alone
        ({"memory_free_mib": 1000, "memory_measured_free_mib": 1000, "memory_queued_mib": 0}, ["memory"], 1000),
        # the RAM is free, but every place is promised: the promise room is the smaller one
        ({"memory_free_mib": 0, "memory_measured_free_mib": 11818, "memory_queued_mib": 0}, ["promised"], 0),
        # every place promised and VMs waiting: both
        (
            {"memory_free_mib": 0, "memory_measured_free_mib": 11818, "memory_queued_mib": 8192, "vms_queued": 1},
            ["promised", "queued"],
            0,
        ),
        # both the measured RAM and, below it, the promise
        (
            {"memory_free_mib": 500, "memory_measured_free_mib": 2000, "memory_queued_mib": 0},
            ["memory", "promised"],
            500,
        ),
        # the promise binds, but leaves more than a tenth: not short
        ({"memory_free_mib": 5000, "memory_measured_free_mib": 11818, "memory_queued_mib": 0}, [], 5000),
        # a runner that does not report its queue: none is subtracted
        ({"memory_free_mib": 11818, "memory_measured_free_mib": 11818}, [], 11818),
    ],
)
def test_the_reasons_name_what_is_short(memory: dict[str, int], reasons: list[str], host_free: int) -> None:
    """CAPACITY-STATE: the hub names what is really short - the measured RAM, the promise or the queue - instead of
    calling a queue "memory" (the RAM less the queue is `host_free_mib`, a figure of the warning and no key of the
    order)."""
    capacity = Capacity.of({**M6, **memory})
    assert capacity.warning() == {"capacity_low": bool(reasons), "capacity_reasons": reasons}
    assert capacity.host_free_mib == host_free
    # the same warning as the one figure of a runner before CAPACITY-STATE (its `memory_free_mib` less its queue)
    old = Capacity.of({**M6, "memory_free_mib": max(memory["memory_free_mib"] - memory.get("memory_queued_mib", 0), 0)})
    assert old.low is capacity.low
    assert old.host_free_mib == capacity.host_free_mib
    # the load measurement of the report is no part of the warning and none of the capacity the hub keeps and serves
    assert measurement(M6) == (17, 59)
    assert measurement(capacity.json()) is None


def test_the_contract_names_the_reasons_and_the_load_figures() -> None:
    """The reasons the hub names are the contract's enum, in its order, and the two figures of a measurement are
    counters of the contract's capacity with the hub's bound (contracts/common.json, contracts/changes/E-71.md)."""
    defs = json.loads((ROOT / "contracts" / "common.json").read_text())["$defs"]
    schema = defs["capacity_reasons"]
    assert tuple(schema["items"]["enum"]) == CAPACITY_REASONS == ("memory", "promised", "queued", "slots")
    assert schema["maxItems"] == len(CAPACITY_REASONS)
    for key in LOAD_KEYS:
        assert defs["capacity"]["properties"][key]["$ref"] == "#/$defs/load_pct"
    assert (defs["load_pct"]["minimum"], defs["load_pct"]["maximum"]) == (0, LOAD_FULL_PCT)
    row = defs["device_load"]["anyOf"][1]
    assert row["required"] == [
        "score_pct",
        "cpu_pct",
        "memory_pct",
        "measured_at",
        "fresh",
        "free",
        "free_binding",
        "free_shares",
    ]
    both = Capacity.of({**M6, "memory_free_mib": 0, "memory_measured_free_mib": 0})
    assert both.reasons == ("memory",)


def test_the_memory_bar_is_short_only_when_the_host_itself_is() -> None:
    """M6 with CAPACITY-STATE: RAM promised or queued for leaves the served memory bar not short (its badge is amber);
    the really free memory short makes it short."""
    queued = Capacity.of(
        {**M6, "memory_free_mib": 11818, "memory_measured_free_mib": 11818, "memory_queued_mib": 16384}
    )
    assert (queued.reasons, queued.memory_use()["short"]) == (("queued",), False)
    promised = Capacity.of({**M6, "memory_free_mib": 0, "memory_measured_free_mib": 11818})
    assert (promised.reasons, promised.memory_use()["short"]) == (("promised",), False)
    short = Capacity.of({**M6, "memory_free_mib": 1000, "memory_measured_free_mib": 1000, "memory_queued_mib": 0})
    assert (short.reasons, short.memory_use()["short"]) == (("memory",), True)


@pytest.mark.parametrize(
    "stored",
    [None, [], {"vm_slots_free": True}, {"vm_slots_free": "3"}, {"vm_slots_free": -4}, {"vm_slots_free": 1.5}],
)
def test_malformed_capacity_counts_as_zero(stored: Any) -> None:
    capacity = Capacity.of(stored)
    assert capacity.vm_slots_free == 0
    assert capacity.json() == {
        "vm_memory_budget_mib": 0,
        "vm_memory_used_mib": 0,
        "vm_slots_total": 0,
        "vm_slots_free": 0,
        "pool_ready": 0,
    }


def test_optional_counters_and_settings_are_kept() -> None:
    stored = {
        "vm_memory_budget_mib": 8,
        "vm_memory_used_mib": 0,
        "vm_slots_total": 1,
        "vm_slots_free": 1,
        "pool_ready": 0,
        "sessions_per_vm": 16,
        "disk_free_mib": 30000,
        "cpus": 18,
    }
    capacity = Capacity.of(stored)
    assert (capacity.sessions_per_vm, capacity.disk_free_mib) == (16, 30000)
    assert capacity.json() == stored
    # the load measurement is no counter of a stored capacity: the history and the device's two columns hold it
    assert Capacity.of({**stored, "cpu_use_pct": 63, "memory_use_pct": 47}).json() == stored
    assert capacity.room(15) == 1
    assert capacity.room(20) == 0
    assert capacity.disk_ok is True
    assert replace(capacity, disk_free_mib=20479).disk_ok is False
    assert replace(capacity, disk_free_mib=None).disk_ok is True


def test_capacity_counters_are_capped_and_memory_never_negative() -> None:
    capacity = Capacity.of({"vm_memory_budget_mib": 2**60, "vm_memory_used_mib": 2**61})
    assert capacity.vm_memory_budget_mib == 2**53 - 1
    assert capacity.free_memory_mib == 0


# --- the task's model (ADR-641 section 2 as amended 2026-12-12) ---


def outdated(device_id: str, **options: Any) -> Candidate:
    """A candidate that does not run the task's chosen model (it has not announced `task.model`)."""
    return replace(dev(device_id, **options), runs_model=False)


def test_a_device_that_does_not_run_the_tasks_model_is_no_candidate() -> None:
    """Point 3: an outdated device is not eligible for a task whose model is chosen, however low its score, and the
    placement log names it `outdated`; its offline, keys and credit points come first."""
    decision = choose([outdated(A, load=1), dev(B, load=90)], now=NOW)
    assert decision == Placement(B, 8000)
    assert isinstance(decision, Placement)
    assert (
        decision.detail == f"score=90 new_vm=yes pinned=no candidates={B}:90 occupied={B}:0/1 not_eligible={A}:outdated"
    )
    found = judge([outdated(A), outdated(B, online=False), outdated(C, keys=False), outdated(D, unpaid=True)], NOW)
    assert found.eligible == ()
    assert [(item.device_id, reason) for item, reason in found.not_eligible] == [
        (A, "outdated"),
        (B, "offline"),
        (C, "keys"),
        (D, "unpaid"),
    ]


OUTDATED_WAITING: list[tuple[str, list[Candidate], str]] = [
    ("the only device is outdated", [outdated(A)], "device_outdated"),
    ("every device is outdated, one offline", [outdated(A), outdated(B, online=False)], "device_outdated"),
    ("every device is outdated, one unpaid", [outdated(A, unpaid=True), outdated(B)], "device_outdated"),
    # a device that runs the model decides the reason; an outdated one counts for no other reason
    ("the device that runs it is offline", [outdated(A), dev(B, online=False)], "device_offline"),
    ("the device that runs it is full", [outdated(A), dev(B, free=0)], "capacity_exhausted"),
    ("the device that runs it has no fresh score", [outdated(A), dev(B, load=None)], "load_unknown"),
    ("the device that runs it has no keys", [outdated(A), dev(B, keys=False)], "keys_pending"),
    ("an outdated device is unpaid", [outdated(A, unpaid=True), dev(B, free=0)], "capacity_exhausted"),
]


@pytest.mark.parametrize(("name", "candidates", "reason"), OUTDATED_WAITING, ids=[row[0] for row in OUTDATED_WAITING])
def test_without_a_device_that_runs_the_model_the_task_waits_device_outdated(
    name: str, candidates: list[Candidate], reason: str
) -> None:
    decision = choose(candidates, now=NOW)
    assert decision == NoPlacement(reason), name
    assert {choose(list(order), now=NOW) for order in itertools.permutations(candidates)} == {decision}
    assert CATEGORIES[reason] in ("waiting_for_device", "waiting_for_capacity")
    # no candidate at all stays `device_offline`, not `device_outdated`
    assert choose([], now=NOW) == NoPlacement("device_offline")


def test_a_chosen_device_that_does_not_run_the_model_is_left_for_one_that_does() -> None:
    """A chosen device is a preference (rule E-78 point 6): one that does not run the task's model is left like any
    device that is not eligible, and the log names it; with no device that runs it the task waits `device_outdated`."""
    decision = choose([outdated(A, load=1), dev(B, load=90)], now=NOW, preferred=A)
    assert decision == Placement(B, 8000)
    assert isinstance(decision, Placement)
    assert decision.detail == (
        f"score=90 new_vm=yes pinned=no preferred={A}:outdated candidates={B}:90"
        f" occupied={B}:0/1 not_eligible={A}:outdated"
    )
    assert choose([outdated(A)], now=NOW, preferred=A) == NoPlacement(DEVICE_OUTDATED)
    assert choose([outdated(A, online=False), outdated(B)], now=NOW, preferred=A) == NoPlacement(DEVICE_OUTDATED)


def test_device_outdated_is_a_reason_of_the_contract() -> None:
    enum = json.loads((ROOT / "contracts" / "enums" / "task-states.json").read_text())
    assert DEVICE_OUTDATED in enum["scheduling_reasons"]
    assert enum["scheduling_categories"][DEVICE_OUTDATED] == CATEGORIES[DEVICE_OUTDATED] == "waiting_for_device"
    waiting = json.loads((ROOT / "contracts" / "common.json").read_text())["$defs"]["task_waiting_reason"]
    assert DEVICE_OUTDATED in waiting["enum"]
