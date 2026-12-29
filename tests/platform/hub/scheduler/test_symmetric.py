"""U-HUB-scheduler (symmetric, ADR-1452): all work is distributed symmetrically across the eligible devices.

The tests run the real `choose` and `judge` (and the real balancing rule `capacity.balance.improves`) over scenes of
equal and unequal devices. After every placement the chosen device's occupancy grows by one, as the next placement
reads it from the database after the placement lock (`load.refreshed`); that is the serialization of ADR-1452
section 3, so a burst between two heartbeats is a sequence of placements over the same stored load scores.

`former` writes out the order of ADR-819 section 4 as it was before this decision (the lowest stored score, then the
smallest device ID) so that every scene measures the distribution before and after (`DISTRIBUTIONS`, the figures of the
pull request).
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import cast

import pytest

from agent_hub.capacity import balance
from agent_hub.operations import placement
from agent_hub.scheduler import diskroom, load, occupancy
from agent_hub.scheduler.core import (
    Candidate,
    Capacity,
    Load,
    NoPlacement,
    Placement,
    choose,
    judge,
    room_key,
)
from agent_hub.scheduler.health import FAILING_THRESHOLD
from tests.platform.hub.tasks.support import Desk

A, B, C, D = (f"01900000-0000-7000-8000-00000000000{name}" for name in "abcd")
NOW = datetime(2026, 12, 16, 21, 0, 0, tzinfo=UTC)


def dev(
    device_id: str,
    *,
    units: int = 0,
    score: int | None = 40,
    cores: int = 0,
    ram_mib: int = 60000,
    online: bool = True,
    failures: int = 0,
    age: float = 0,
    queued: int = 0,
) -> Candidate:
    """A candidate with `units` of work, the stored `score` measured `age` s ago, `ram_mib` of RAM really
    free and `queued` MiB of RAM its waiting VMs still need."""
    optional = {"memory_measured_free_mib": ram_mib, "memory_free_mib": ram_mib, "memory_queued_mib": queued}
    return Candidate(
        device_id=device_id,
        online=online,
        capacity=Capacity(vm_memory_budget_mib=65536, optional=optional),
        load=None if score is None else Load(score=score, measured_at=NOW - timedelta(seconds=age)),
        start_failures=failures,
        occupancy=units,
        cores=cores,
        session_memory_mib=8192,
    )


def former(candidates: list[Candidate]) -> str:
    """The order of ADR-819 section 4 before ADR-1452, written out: the lowest stored score, the smallest device ID."""
    eligible = [row[1] for row in judge(candidates, NOW, strain=True).eligible]
    return min(eligible, key=lambda item: (item.load.score if item.load else 101, item.device_id)).device_id


def burst(candidates: list[Candidate], count: int, *, before: bool = False) -> tuple[list[str], dict[str, int]]:
    """`count` placements one after another within one heartbeat interval (the scores stay); each placement counts the
    previous ones (`occupancy`). The trace and the final units per device."""
    found = list(candidates)
    trace: list[str] = []
    for _ in range(count):
        if before:
            chosen = former(found)
        else:
            decision = choose(found, now=NOW)
            assert isinstance(decision, Placement)
            chosen = decision.device_id
        trace.append(chosen)
        found = [replace(item, occupancy=item.occupancy + 1) if item.device_id == chosen else item for item in found]
    return trace, {item.device_id: item.occupancy for item in found}


def spread(units: dict[str, int]) -> int:
    return max(units.values()) - min(units.values())


# --- measured distributions, before and after (the figures of the pull request) ---

DISTRIBUTIONS: list[tuple[str, list[Candidate], int, dict[str, int], dict[str, int]]] = [
    (
        "burst of 30 on three equal idle devices",
        [dev(A), dev(B), dev(C)],
        30,
        {A: 30, B: 0, C: 0},
        {A: 10, B: 10, C: 10},
    ),
    (
        "burst of 30, the scores differ by one point",
        [dev(A, score=41), dev(B, score=40), dev(C, score=42)],
        30,
        {A: 0, B: 30, C: 0},
        {A: 10, B: 10, C: 10},
    ),
    (
        "uneven start 12/3/0, 15 new sessions",
        [dev(A, units=12), dev(B, units=3), dev(C, units=0)],
        15,
        {A: 27, B: 3, C: 0},
        {A: 12, B: 9, C: 9},
    ),
    (
        "a device rejoins empty beside 5/5, 7 new sessions",
        [dev(A, units=5), dev(B, units=5), dev(C, units=0, score=0)],
        7,
        {A: 5, B: 5, C: 7},
        {A: 6, B: 5, C: 6},
    ),
    (
        "mixed capacity 36/36/12 cores, 84 new sessions",
        [dev(A, cores=36), dev(B, cores=36), dev(C, cores=12)],
        84,
        {A: 84, B: 0, C: 0},
        {A: 36, B: 36, C: 12},
    ),
    (
        "four equal devices at 100 %, 9 new sessions",
        [dev(A, score=100), dev(B, score=100), dev(C, score=100), dev(D, score=100)],
        9,
        {A: 9, B: 0, C: 0, D: 0},
        {A: 2, B: 2, C: 3, D: 2},
    ),
]


@pytest.mark.parametrize(
    ("name", "candidates", "count", "before", "after"), DISTRIBUTIONS, ids=[row[0] for row in DISTRIBUTIONS]
)
def test_the_distribution_before_and_after(
    name: str, candidates: list[Candidate], count: int, before: dict[str, int], after: dict[str, int]
) -> None:
    assert burst(candidates, count, before=True)[1] == before, name
    assert burst(candidates, count)[1] == after, name


def test_equal_devices_and_equal_work_differ_by_at_most_one() -> None:
    """For every length of a burst on 2 to 4 equal devices: never more than one unit apart, after every placement."""
    for devices in ([A, B], [A, B, C], [A, B, C, D]):
        found = [dev(device) for device in devices]
        for _ in range(40):
            decision = choose(found, now=NOW)
            assert isinstance(decision, Placement)
            found = [
                replace(item, occupancy=item.occupancy + 1) if item.device_id == decision.device_id else item
                for item in found
            ]
            assert spread({item.device_id: item.occupancy for item in found}) <= 1


def test_ties_take_turns_without_a_fixed_device_id() -> None:
    """Equal devices take the first place in turn (`occupancy.turn`), and each cycle starts one device further, so no
    device ID wins every tie and the unit left over moves on: A, B, C, then B, C, A, then C, A, B."""
    trace, _units = burst([dev(C), dev(A), dev(B)], 9)
    assert trace == [A, B, C, B, C, A, C, A, B]
    # over many cycles every device starts a cycle equally often
    trace, _units = burst([dev(A), dev(B), dev(C)], 90)
    assert Counter(trace[::3]) == {A: 10, B: 10, C: 10}
    # the same scene at another round: the first place moves on
    trace, _units = burst([dev(A, units=1), dev(B, units=1), dev(C, units=1)], 3)
    assert trace == [B, C, A]
    trace, _units = burst([dev(A, units=2), dev(B, units=2), dev(C, units=2)], 3)
    assert trace == [C, A, B]
    # the order does not depend on the order of the candidates
    assert {choose(list(order), now=NOW) for order in ([dev(A), dev(B)], [dev(B), dev(A)])} == {Placement(A, 8000)}


def test_an_equal_state_that_comes_back_takes_the_next_turn() -> None:
    """Review 2 of #1452: two idle equal devices, the work placed and ended, the same idle state again - the decision's
    round is a counter that only grows (`Candidate.turn`, `occupancy.next_turn`), so the next decision goes to the other
    device, not to the smallest ID again."""
    first = choose([replace(dev(A), turn=7), replace(dev(B), turn=7)], now=NOW)
    second = choose([replace(dev(A), turn=8), replace(dev(B), turn=8)], now=NOW)
    assert isinstance(first, Placement)
    assert isinstance(second, Placement)
    assert {first.device_id, second.device_id} == {A, B}
    # over many such returns each device takes the same share of them
    taken = Counter(
        cast(Placement, choose([replace(dev(A), turn=n), replace(dev(B), turn=n)], now=NOW)).device_id
        for n in range(1, 101)
    )
    assert taken == {A: 50, B: 50}
    assert occupancy.round_of([3, 4], [-1, -1]) == 7 + 3  # the sum and its cycle (7 // 2)
    assert occupancy.round_of([3, 4], [0, 0]) == 0
    assert occupancy.round_of([3, 4], [9, 9]) == 9
    assert occupancy.round_of([], []) == 0
    # with the counter the equal devices strictly alternate
    assert [
        cast(Placement, choose([replace(dev(A), turn=n), replace(dev(B), turn=n)], now=NOW)).device_id for n in range(4)
    ] == [A, B, A, B]


def test_the_placement_log_names_the_round_of_a_database_decision() -> None:
    """Review 2 of #1452: a tie decided by the hub's counter can be replayed from the log - `round=` names it; a
    decision of no database (no counter) names none."""
    decision = choose([replace(dev(A), turn=5), replace(dev(B), turn=5)], now=NOW)
    assert isinstance(decision, Placement)
    assert decision.detail.endswith(" not_eligible=- round=5")
    assert decision.device_id == (A if occupancy.turn(occupancy.turns([A, B]), 5, A) == 0 else B)
    plain = choose([dev(A), dev(B)], now=NOW)
    assert isinstance(plain, Placement)
    assert "round=" not in plain.detail


def test_new_tasks_alternate_over_equal_idle_devices_after_their_work_ended(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    """The same on the database (`POST /v1/tasks` through `load.decide`): both devices idle and alike; each task's
    session is placed and then ends, so every decision sees the same equal idle state - and still the devices take
    turns."""
    one, two = desk.scene.device, desk.scene.other_device
    desk.online(one)
    desk.online(two)
    placed = []
    caplog.set_level(logging.INFO, logger="agent_hub.scheduler")
    for _ in range(4):
        _task, session = desk.started()
        placed.append(desk.session(session)["device_id"])
        desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE id = %s", desk.hub.clock(), session)
    assert Counter(placed) == {one.id: 2, two.id: 2}
    assert placed[0] != placed[1]
    # every placement names its round, and the rounds grow by one per decision
    rounds = [
        int(record.getMessage().rsplit(" round=", 1)[1].split()[0])
        for record in caplog.records
        if "scheduler.placed" in record.getMessage()
    ]
    assert len(rounds) == 4
    assert rounds == list(range(rounds[0], rounds[0] + 4))


def test_the_states_that_count_are_one_list_and_the_index_predicates_name_them() -> None:
    """The states of `COUNTS` and the predicates of the partial indexes that serve it are the same (a drift would drop
    the index silently, rule E-87); `load.OCCUPYING` is the same tuple."""
    assert load.OCCUPYING is occupancy.OCCUPYING
    text = (
        Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261216220500_central_build_device.sql"
    ).read_text()
    for index, states in (
        ("session_device_occupying", occupancy.OCCUPYING),
        ("central_build_device", occupancy.BUILD_STATES),
    ):
        predicate = text.split(f"CREATE INDEX CONCURRENTLY {index}", 1)[1].split(";", 1)[0]
        named = predicate.split("IN (", 1)[1].rsplit(")", 1)[0]
        assert [part.strip().strip("'") for part in named.split(",")] == list(states), index
        assert f"IN ({', '.join(repr(state) for state in states)})" in occupancy.COUNTS
    # while the switch `central_builds` is off: the same statement without the branch of the central builds
    assert occupancy.COUNTS.replace(occupancy._BUILDS, "") == occupancy.COUNTS_WITHOUT_BUILDS
    assert "central_build" not in occupancy.COUNTS_WITHOUT_BUILDS
    assert occupancy.COUNTS.count(" UNION ALL ") == occupancy.COUNTS_WITHOUT_BUILDS.count(" UNION ALL ") + 1


def test_the_pending_count_of_the_candidates_names_the_states_of_its_index() -> None:
    """The pending count of the scheduler's candidates (`load._rows`) reads the states of `OCCUPYING` as literals, and
    the predicate of the partial index that serves it (`session_device_pending`, migration
    `20261218125813_admission_pending_and_release_marks`) names the same states and `vm_id IS NULL`: a drift would
    drop the index silently and bring back the walk of every occupying session of every candidate (rule E-87)."""
    assert ", ".join(repr(state) for state in occupancy.OCCUPYING) == load._PENDING_STATES
    text = (
        Path(__file__).resolve().parents[4]
        / "src/agent_hub/db/migrations/20261218125813_admission_pending_and_release_marks.sql"
    ).read_text()
    predicate = text.split("CREATE INDEX CONCURRENTLY session_device_pending", 1)[1].split(";", 1)[0]
    assert "vm_id IS NULL" in predicate
    named = predicate.split("IN (", 1)[1].rsplit(")", 1)[0]
    assert [part.strip().strip("'") for part in named.split(",")] == list(occupancy.OCCUPYING)


def test_the_awaited_sessions_of_the_reservations_name_the_states_of_their_index() -> None:
    """The reservations of every placement (`diskroom.RESERVED_SQL`) read a device's sessions without a VM by the states
    and the time of the partial index `session_vm_awaited`: a drift would drop the index silently and bring back the
    walk of every pending session of every candidate (ADR-2928). It holds what the program and the joined VM are read by
    (ADR-3028), so no page of the table is read for them."""
    migrations = Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations"
    (path,) = migrations.glob("*_session_vm_indexes.sql")
    index = path.read_text().split("CREATE INDEX CONCURRENTLY session_vm_awaited", 1)[1].split(";", 1)[0]
    assert "(device_id, (coalesce(placed_at, created_at)))" in index
    assert "INCLUDE (wg_id, parent_session_id, state, placed_at, created_at, id, task_id, join_vm_id)" in index
    assert "vm_id IS NULL" in index
    named = index.split("state IN (", 1)[1].rsplit(")", 1)[0]
    assert [part.strip().strip("'") for part in named.split(",")] == list(occupancy.OCCUPYING)
    states = ", ".join(repr(state) for state in occupancy.OCCUPYING)
    asked = "s.device_id = i.id AND s.vm_id IS NULL"
    recent = "coalesce(s.placed_at, s.created_at) > %(pending)s AND s.join_vm_id IS NULL"
    assert f"WHERE {asked} AND s.state IN ({states}) AND {recent}" in diskroom.RESERVED_SQL


def test_the_turn_rotates_by_the_round() -> None:
    ranks = occupancy.turns([C, A, B, A])
    assert ranks == {A: 0, B: 1, C: 2}
    assert [occupancy.turn(ranks, 0, device) for device in (A, B, C)] == [0, 1, 2]
    assert [occupancy.turn(ranks, 1, device) for device in (A, B, C)] == [2, 0, 1]
    assert [occupancy.turn(ranks, 4, device) for device in (A, B, C)] == [2, 0, 1]
    assert [occupancy.turn(ranks, 8, device) for device in (A, B, C)] == [1, 2, 0]
    # the fallback round of a burst moves by its cycle: 3 units on 3 devices is round 3 + 1
    assert occupancy.round_of([1, 1, 1], [-1, -1, -1]) == 4


def test_the_load_score_orders_only_equal_occupancies() -> None:
    """ADR-819 stays below the occupancy: an idle device with a high score takes the work before a busier one with a
    lower score, and between equal occupancies the lower score wins."""
    assert choose([dev(A, units=4, score=5), dev(B, units=0, score=90)], now=NOW) == Placement(B, 8000)
    assert choose([dev(A, units=2, score=50), dev(B, units=2, score=10)], now=NOW) == Placement(B, 8000)


def test_the_weight_counts_only_when_every_device_reports_its_cores() -> None:
    assert occupancy.weights({A: 36, B: 12}) == {A: 36, B: 12}
    assert occupancy.weights({A: 36, B: 0}) == {A: 1, B: 1}
    assert occupancy.weights({}) == {}
    _trace, units = burst([dev(A, cores=36), dev(B, cores=0)], 10)
    assert units == {A: 5, B: 5}
    assert occupancy.cores({"cpus": 12}) == 12
    malformed: list[object] = [None, [], {}, {"cpus": 0}, {"cpus": True}, {"cpus": "8"}]
    assert [occupancy.cores(value) for value in malformed] == [0] * 6
    assert occupancy.after(3, 0) == Fraction(4, 1)


# --- what stays: eligibility, strain, health, a chosen device ---


@pytest.mark.parametrize(
    ("name", "blocked", "reason"),
    [
        ("paused or offline", dev(A, online=False), "offline"),
        ("broken: repeated start failures", dev(A, failures=FAILING_THRESHOLD), f"failing({FAILING_THRESHOLD})"),
        ("full: no free RAM", dev(A, ram_mib=0), "full(memory need_mib=8192 free_mib=0)"),
        ("stale data: a score 31 s old", dev(A, age=31), "stale(31)"),
        ("no score at all", dev(A, score=None), "none"),
        ("strained: VMs wait in its queue", dev(A, queued=2048), "strained(queue)"),
    ],
)
def test_an_empty_device_that_is_not_eligible_takes_nothing(name: str, blocked: Candidate, reason: str) -> None:
    """However empty a device is, a device that is not eligible never takes the work; the busier eligible one does."""
    decision = choose([blocked, dev(B, units=20)], now=NOW)
    assert isinstance(decision, Placement), name
    assert decision.device_id == B
    assert f"{A}:{reason}" in decision.detail


def test_a_chosen_device_stays_a_preference_whatever_its_occupancy() -> None:
    decision = choose([dev(A, units=50), dev(B)], now=NOW, preferred=A)
    assert decision == Placement(A, 8000)
    # not eligible: the occupancy order decides among the others
    decision = choose([dev(A, units=0, online=False), dev(B, units=3), dev(C, units=1)], now=NOW, preferred=A)
    assert decision == Placement(C, 8000)
    assert f"preferred={A}:offline" in decision.detail


def test_the_avoided_device_stays_avoided() -> None:
    decision = choose([dev(A), dev(B, units=5)], now=NOW, avoid=A)
    assert decision == Placement(B, 8000)
    assert decision.detail.endswith(f"avoided={A}")


def test_when_every_device_is_strained_the_least_strained_comes_before_the_occupancy() -> None:
    decision = choose([dev(A, queued=5120), dev(B, units=30, queued=1024)], now=NOW)
    assert decision == Placement(B, 8000)


def test_nothing_eligible_waits_as_before() -> None:
    assert choose([dev(A, online=False)], now=NOW) == NoPlacement("device_offline", detail=f"not_eligible={A}:offline")


def test_the_placement_log_names_the_occupancy_in_the_order_of_the_decision() -> None:
    decision = choose([dev(A, units=3, cores=8), dev(B, units=1, cores=8)], now=NOW)
    assert isinstance(decision, Placement)
    assert f"candidates={B}:40,{A}:40 occupied={B}:1/8,{A}:3/8 not_eligible=-" in decision.detail
    assert occupancy.text([]) == "occupied=-"


def test_the_work_of_other_organizations_counts() -> None:
    """A device's units count the work of every organization (ADR-471: a device serves several): a device whose units
    come from another tenant is as occupied as one with the workgroup's own work. Which devices are candidates at all
    stays the workgroup's assignment (`load.candidates`), so a device of another tenant is never offered."""
    shared = dev(A, units=6)  # six sessions of another organization
    assert choose([shared, dev(B, units=2)], now=NOW) == Placement(B, 8000)
    assert choose([dev(B, units=2)], now=NOW) == Placement(B, 8000)


# --- children ---


def test_a_child_stays_with_its_parent_only_while_the_parent_is_as_little_occupied() -> None:
    """The decision while the hub switch `child_anywhere` is off (`placement._beside_parent`, `balance_key`)."""
    parent, other = dev(A, units=3), dev(B, units=3)
    weights = {A: 1, B: 1}
    pair = (parent, parent.fit())
    assert placement.balance_key(pair, weights) <= placement.balance_key((other, other.fit()), weights)
    busier = dev(A, units=5)
    assert placement.balance_key((busier, busier.fit()), weights) > placement.balance_key((other, other.fit()), weights)
    strained = dev(B, units=0, queued=1024)
    first = (False, strained.fit().reuse, room_key(strained, strained.fit()))
    assert placement.balance_key((strained, strained.fit()), weights)[0] == first
    assert placement.balance_key(pair, weights) < placement.balance_key((strained, strained.fit()), weights)


def test_a_child_follows_the_order_of_every_candidate() -> None:
    """Rule E-92 (ADR-1774 gap V5): the order of a child's candidates (`placement.order`) is the scheduler's, after
    the strain (`room_key`); it takes no parent, so no device keeps a child by a tie."""
    equal = [dev(A, units=3, score=50), dev(B, units=3, score=40)]
    assert [item.device_id for item in placement.order(equal, NOW)] == [B, A]
    busier = [dev(A, units=5, score=10), dev(B, units=3, score=90)]
    assert [item.device_id for item in placement.order(busier, NOW)] == [B, A]
    strained = dev(B, units=0, queued=1024)
    assert room_key(strained, strained.fit()) > room_key(dev(A, units=3), dev(A, units=3).fit())
    assert [item.device_id for item in placement.order([dev(A, units=3), strained], NOW)] == [A, B]


# --- existing imbalance: balancing moves of idle work (`capacity.balance`) ---


def test_a_move_must_improve_the_distribution_strictly() -> None:
    assert balance.improves(Fraction(5), 3, 1) is True  # 5 against 3: after the move 4 and 4
    assert balance.improves(Fraction(4), 3, 1) is False  # 4 against 3: after the move 3 and 4 - only swapped
    assert balance.improves(Fraction(4), 4, 1) is False
    assert balance.improves(Fraction(36, 36), 0, 12) is True  # 1 per core against an empty device of 12 cores
    assert balance.improves(Fraction(12, 36), 4, 12) is False


def simulate(
    start: dict[str, list[str]], *, idle: set[str], rounds: int = 50
) -> tuple[list[tuple[str, str, str]], int]:
    """The balancing rule over equal devices: each round every source device gives at most one idle session to the
    device with the smallest share when that improves the distribution (`balance.improves`), the most occupied source
    first, counting the moves of the round (in flight). The moves `(session, from, to)` and the rounds until none."""
    placed = {device: list(sessions) for device, sessions in start.items()}
    moves: list[tuple[str, str, str]] = []
    for number in range(rounds):
        moved = False
        for source in sorted(placed, key=lambda device: (-len(placed[device]), device)):
            target = min(placed, key=lambda device: (len(placed[device]), device))
            candidates = [session for session in placed[source] if session in idle]
            if not candidates or not balance.improves(Fraction(len(placed[source])), len(placed[target]), 1):
                continue
            session = candidates[0]
            placed[source].remove(session)
            placed[target].append(session)
            moves.append((session, source, target))
            moved = True
        if not moved:
            return moves, number
    raise AssertionError("no convergence")


def test_balancing_converges_from_an_imbalanced_start_and_never_oscillates() -> None:
    start = {A: [f"a{n}" for n in range(20)], B: ["b0", "b1"], C: []}
    moves, rounds = simulate(start, idle={*start[A], *start[B]})
    sizes = Counter({A: 20, B: 2, C: 0})
    for _session, source, target in moves:
        sizes[source] -= 1
        sizes[target] += 1
    assert max(sizes.values()) - min(sizes.values()) <= 1
    assert sorted(sizes.values()) == [7, 7, 8]
    # no session moves twice, and none moves back
    assert len({session for session, _source, _target in moves}) == len(moves)
    assert rounds <= 20


def test_only_idle_sessions_move_and_busy_ones_stay() -> None:
    """With only 3 of A's 12 sessions idle, the three move and the rest stays: the distribution improves as far as the
    idle work allows, and the busy sessions are never touched."""
    start = {A: [f"a{n}" for n in range(12)], B: []}
    idle = {"a0", "a1", "a2"}
    moves, _rounds = simulate(start, idle=idle)
    assert {session for session, _source, _target in moves} == idle
    assert all(target == B for _session, _source, target in moves)


def test_a_balanced_fleet_moves_nothing() -> None:
    starts: list[dict[str, list[str]]] = [
        {A: ["a0"], B: []},
        {A: ["a0", "a1"], B: ["b0"], C: ["c0", "c1"]},
        {A: [], B: []},
    ]
    for start in starts:
        moves, rounds = simulate(start, idle={session for sessions in start.values() for session in sessions})
        assert (moves, rounds) == ([], 0)
