"""U-HUB-scheduler (strain, ADR-910): a device whose work would wait takes no new session while another device has room.

The finding of 2026-12-10: a small device (12 CPUs, 32 GiB, 3 VM slots, none free) held 52 sessions and 26 work VMs in
its queue (208 GiB queued) while two large devices of the same organization had 10 and 43 free slots and nothing
queued. Work VMs start only on their session's device (ADR-059 decision 11), so test runs there waited 45 minutes and
timed out. Point 7 of `agent_hub.scheduler.core` keeps a strained device out while another device has room; when none
is strained the order of ADR-819 stays exactly as it was, and when every device is strained the least strained one
comes first (ADR-1284, the finding of 2026-12-15: a full Mac mini with 10 queued VMs kept taking sessions while a Mac
Studio with 36 free slots had one VM queued). Since ADR-2928 no slot and no number of VMs makes a device strained: the
really free RAM, the RAM its queue waits for and its disk do.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.capacity.room import eligible, has_room
from agent_hub.scheduler.core import (
    NOT_STRAINED,
    RUNNING,
    STRAIN_DISK,
    STRAIN_MEMORY,
    STRAIN_QUEUE,
    STRAINS,
    Candidate,
    Capacity,
    Load,
    NoPlacement,
    Placement,
    Vm,
    choose,
    judge,
    strain_key,
)

MINI = "01900000-0000-7000-8000-00000000000a"
"""The small device: its ID is the smallest, so a tie would choose it."""
STUDIO = "01900000-0000-7000-8000-00000000000b"
ULTRA = "01900000-0000-7000-8000-00000000000c"
FULL = "01900000-0000-7000-8000-00000000000d"
REFUSED = "01900000-0000-7000-8000-00000000000e"
NOW = datetime(2026, 12, 10, 16, 30, 0, tzinfo=UTC)


def mini(**changes: Any) -> Capacity:
    """The small device as monitoring showed it on 2026-12-10 (its counters as the runner reports them)."""
    return Capacity.of(
        {
            "vm_memory_budget_mib": 28672,
            "vm_memory_used_mib": 20000,
            "vm_slots_total": 3,
            "vm_slots_free": 0,
            "pool_ready": 0,
            "memory_free_mib": 8672,
            "memory_measured_free_mib": 8672,
            "memory_promised_mib": 33600,
            "memory_promise_max_mib": 57344,
            "memory_queued_mib": 212992,
            "vms_queued": 26,
            "sessions_active": 29,
        }
        | changes
    )


def studio(free: int = 10, **changes: Any) -> Capacity:
    """A large device with free slots, free RAM and an empty queue."""
    return Capacity.of(
        {
            "vm_memory_budget_mib": 229376,
            "vm_memory_used_mib": 120000,
            "vm_slots_total": 28,
            "vm_slots_free": free,
            "pool_ready": 0,
            "memory_free_mib": 100000,
            "memory_measured_free_mib": 100000,
            "memory_queued_mib": 0,
            "vms_queued": 0,
        }
        | changes
    )


def device(device_id: str, capacity: Capacity, score: int, *, vm: bool = False, **fields: Any) -> Candidate:
    """An online, paid candidate with the keys, a fresh score and, with `vm`, a running, full VM of the workgroup."""
    vms = (Vm(f"vm-{device_id[-8:]}", RUNNING, 3),) if vm else ()
    load = Load(score=score, measured_at=NOW - timedelta(seconds=5))
    return Candidate(device_id=device_id, online=True, capacity=capacity, vms=vms, load=load, **fields)


def placed(*candidates: Candidate) -> Placement:
    decision = choose(candidates, now=NOW)
    assert isinstance(decision, Placement)
    return decision


# --- the strains of a device ---


def test_the_small_device_of_the_finding_is_strained_by_its_queue_and_its_ram() -> None:
    assert STRAINS == (STRAIN_QUEUE, STRAIN_MEMORY, STRAIN_DISK)
    assert mini().strain() == (STRAIN_QUEUE, STRAIN_MEMORY)
    assert studio().strain() == ()


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, ()),
        ({"memory_queued_mib": 2048}, (STRAIN_QUEUE,)),  # RAM is waited for: the next start waits behind it
        ({"memory_queued_mib": 95000}, (STRAIN_QUEUE, STRAIN_MEMORY)),  # the queue leaves less than a tenth
        ({"memory_measured_free_mib": 1000, "memory_free_mib": 1000}, (STRAIN_MEMORY,)),  # the RAM itself
        # no count and no promise strains (ADR-2928)
        ({"vms_queued": 5}, ()),
        ({"vm_slots_free": 0}, ()),
        ({"memory_free_mib": 1000}, ()),
        (
            {"memory_queued_mib": 4096, "vm_slots_free": 0, "memory_measured_free_mib": 0, "memory_free_mib": 0},
            (STRAIN_QUEUE, STRAIN_MEMORY),
        ),
    ],
)
def test_each_strain_from_the_reported_counters(changes: dict[str, int], expected: tuple[str, ...]) -> None:
    assert studio(**changes).strain() == expected


def test_an_older_runner_that_reports_no_ram_is_never_strained_by_its_slots() -> None:
    """A runner before DEVICE-CPU reports no free memory: its warning `slots` is shown and decides nothing."""
    older = Capacity.of({"vm_memory_budget_mib": 65536, "vm_slots_total": 20, "vm_slots_free": 1})
    assert older.reasons == ("slots",)
    assert older.strain() == ()


def test_a_runner_before_capacity_state_is_strained_by_its_memory_figure() -> None:
    """Before CAPACITY-STATE the runner reports one figure, the room less its queue: short means `memory`."""
    before = Capacity.of(
        {"vm_memory_budget_mib": 65536, "vm_slots_total": 8, "vm_slots_free": 4, "memory_free_mib": 10}
    )
    assert before.reasons == ("memory",)
    assert before.strain() == (STRAIN_MEMORY,)


# --- the placement ---


def test_the_overloaded_small_device_takes_no_new_session_while_the_large_ones_have_room() -> None:
    """The finding: the small device has the lowest score and the workgroup's running VM, which is full;
    the large ones have room. The session goes to the least loaded large device, and the log names why the small one was
    passed over."""
    small = device(MINI, mini(), 20, vm=True)
    assert small.fit().level > 0  # without the strain it would take the session: lowest score
    decision = placed(small, device(STUDIO, studio(free=10), 45), device(ULTRA, studio(free=43), 30))
    assert decision.device_id == ULTRA
    assert decision.detail == (
        f"score=30 new_vm=yes pinned=no candidates={ULTRA}:30,{STUDIO}:45"
        f" occupied={ULTRA}:0/1,{STUDIO}:0/1 not_eligible={MINI}:strained(queue+memory)"
    )


def test_a_queued_work_vm_alone_keeps_a_device_out() -> None:
    """A device with free RAM but VMs waiting for theirs is passed over for a device with an empty queue."""
    queued = device(MINI, studio(memory_queued_mib=12288), 10)
    assert placed(queued, device(STUDIO, studio(), 80)).device_id == STUDIO


def test_every_device_strained_the_least_strained_takes_the_session() -> None:
    """Every device is strained: all stay eligible, so a workgroup with strained devices only never waits for the
    strain, and the least strained one takes the session (ADR-1284): the full device with 208 GiB queued comes after the
    device with free RAM and 4 GiB queued, although its score is lower."""
    decision = placed(device(MINI, mini(), 20, vm=True), device(STUDIO, studio(memory_queued_mib=4096), 45))
    assert decision.device_id == STUDIO
    assert (
        decision.detail == f"score=45 new_vm=yes pinned=no candidates={STUDIO}:45,{MINI}:20"
        f" occupied={STUDIO}:0/1,{MINI}:0/1 not_eligible=-"
    )


def m6_mini(**changes: Any) -> Capacity:
    """The Mac mini M6 of 2026-12-15: capacity warning on, 0 of 3 VM slots free, 10 VMs queued."""
    return mini(
        **{
            "vm_slots_total": 3,
            "vm_slots_free": 0,
            "memory_free_mib": 1024,
            "memory_measured_free_mib": 1024,
            "memory_queued_mib": 81920,
            "vms_queued": 10,
        }
        | changes
    )


def m5_ultra(**changes: Any) -> Capacity:
    """The Mac Studio M5 Ultra of 2026-12-15: 36 of 59 slots and about 300 GiB free, one VM in its queue."""
    return Capacity.of(
        {
            "vm_memory_budget_mib": 487424,
            "vm_memory_used_mib": 180000,
            "vm_slots_total": 59,
            "vm_slots_free": 36,
            "pool_ready": 0,
            "memory_free_mib": 307200,
            "memory_measured_free_mib": 307200,
            "memory_queued_mib": 8192,
            "vms_queued": 1,
        }
        | changes
    )


def test_the_finding_of_2026_12_15_a_full_m6_takes_no_session_while_the_m5_has_room() -> None:
    """The finding: the Mac mini M6 (capacity warning on, no free slot, 10 queued VMs) kept receiving new sessions while
    the Mac Studio M5 Ultra had 36 of 59 slots and about 300 GiB free. One VM in the Studio's queue made it strained as
    well, and with every device strained the lower score of the mini decided. The least strained device comes first now,
    whatever the scores; with the Studio's queue empty the mini is not even eligible."""
    mac_mini = device(MINI, m6_mini(), 15, vm=True)
    assert mac_mini.capacity.low
    assert mac_mini.capacity.strain() == (STRAIN_QUEUE, STRAIN_MEMORY)
    studio_m5 = device(ULTRA, m5_ultra(), 60)
    assert studio_m5.capacity.strain() == (STRAIN_QUEUE,)
    decision = placed(mac_mini, studio_m5)
    assert decision.device_id == ULTRA
    assert (
        decision.detail == f"score=60 new_vm=yes pinned=no candidates={ULTRA}:60,{MINI}:15"
        f" occupied={ULTRA}:0/1,{MINI}:0/1 not_eligible=-"
    )
    idle = placed(mac_mini, device(ULTRA, m5_ultra(vms_queued=0, memory_queued_mib=0), 60))
    assert idle.device_id == ULTRA
    assert idle.detail.endswith(f"not_eligible={MINI}:strained(queue+memory)")


@pytest.mark.parametrize(
    ("better", "worse"),
    [
        (studio(free=0, memory_queued_mib=9000), mini()),  # RAM that is not short before short RAM, slots or not
        (studio(memory_queued_mib=2048), studio(memory_queued_mib=2048, disk_container_free_mib=0)),  # then the disk
        (studio(memory_queued_mib=2048, vms_queued=9), studio(memory_queued_mib=8192, vms_queued=1)),  # then the queue
    ],
)
def test_the_order_of_strained_devices(better: Capacity, worse: Capacity) -> None:
    """Among devices that are all strained: RAM that is not short, then a disk that holds a work VM, then the less RAM
    queued - never the number of VMs - decide before the score, which is lower on the worse device in every case."""
    decision = placed(device(ULTRA, better, 90), device(MINI, worse, 5, vm=True))
    assert decision.device_id == ULTRA


def test_the_key_of_a_strained_device_is_never_the_unstrained_one() -> None:
    """Review 2 of #1284: a device strained by its queue alone has the RAM it waits for in its key, so a child's parent
    on such a device is not kept as if it were not strained (`agent_hub.operations.placement.device_for`)."""
    assert strain_key(studio(memory_queued_mib=1)) == (0, 0, 1)
    assert strain_key(studio(memory_queued_mib=95000)) == (1, 0, 95000)
    assert strain_key(studio(memory_measured_free_mib=0)) == (1, 0, 0)
    assert strain_key(studio(disk_container_free_mib=0)) == (0, 1, 0)
    assert strain_key(studio()) == strain_key(studio(vms_queued=3, vm_slots_free=0)) == NOT_STRAINED


def test_the_targets_of_a_move_or_a_child_keep_the_order_of_the_scores() -> None:
    """`judge` without `strain` (the targets of ADR-631) orders by the score alone, as before."""
    judged = judge([device(ULTRA, m5_ultra(), 60), device(MINI, m6_mini(), 15, vm=True)], NOW)
    assert [item.device_id for _score, item, _fit in judged.eligible] == [MINI, ULTRA]


def test_a_single_strained_device_still_takes_the_session() -> None:
    """An organization with one device: its strain never makes the session wait."""
    assert placed(device(MINI, mini(), 99, vm=True)).device_id == MINI


def test_a_chosen_strained_device_is_left_while_another_one_is_not() -> None:
    """A device an operator chose is judged among all candidates: alone, or beside devices strained as well, it takes
    the session; beside one that is not strained it is left (rule E-78 point 6), so a task placed by hand does not come
    back to a device the moves of ADR-631 take it off."""
    decision = choose([device(MINI, mini(), 99, vm=True)], now=NOW, preferred=MINI)
    assert isinstance(decision, Placement)
    assert decision.device_id == MINI
    strained = [device(MINI, mini(), 10, vm=True), device(STUDIO, studio(memory_queued_mib=4096), 45)]
    both = choose(strained, now=NOW, preferred=STUDIO)
    assert isinstance(both, Placement)
    assert both.device_id == STUDIO
    assert (
        both.detail == f"score=45 new_vm=yes pinned=yes candidates={STUDIO}:45,{MINI}:10"
        f" occupied={STUDIO}:0/1,{MINI}:0/1 not_eligible=-"
    )
    left = choose([device(MINI, mini(), 99, vm=True), device(STUDIO, studio(), 45)], now=NOW, preferred=MINI)
    assert isinstance(left, Placement)
    assert left.device_id == STUDIO
    assert f"preferred={MINI}:strained(" in left.detail


def test_equal_devices_keep_the_order_of_adr_819() -> None:
    """No regression when all devices are alike: without strain, and with the same strain, the lowest score wins and
    the smallest ID among equal scores."""
    alike = [device(ULTRA, studio(), 40), device(STUDIO, studio(), 40), device(MINI, studio(), 40)]
    assert placed(*alike).device_id == MINI
    assert placed(device(ULTRA, studio(), 39), device(MINI, studio(), 40)).device_id == ULTRA
    strained = [device(ULTRA, mini(), 40, vm=True), device(STUDIO, mini(), 40, vm=True)]
    assert placed(*strained).device_id == STUDIO


def test_a_strained_device_is_judged_only_after_the_points_before() -> None:
    """Only a device that passed every point before frees the others' strain: a roomy device that is offline, stale,
    full or refused does not keep the strained one out, and the strained one is then named with nothing."""
    small = device(MINI, mini(), 20, vm=True)
    offline = Candidate(device_id=STUDIO, online=False, capacity=studio(), load=Load(10, NOW))
    stale = Candidate(device_id=ULTRA, online=True, capacity=studio(), load=Load(10, NOW - timedelta(seconds=31)))
    full = device(FULL, studio(free=0, disk_free_mib=0), 10)
    assert full.fit().level == 0  # no room for a session: the free disk is gone
    assert full.capacity.strain() == ()  # and no strain: this figure names no work storage
    refused = device(REFUSED, studio(), 10, refused=True)
    judged = judge([small, offline, stale, full, refused], NOW, strain=True)
    assert [item.device_id for _score, item, _fit in judged.eligible] == [MINI]
    assert [(item.device_id, reason) for item, reason in judged.not_eligible] == [
        (STUDIO, "offline"),
        (ULTRA, "stale(31)"),
        (FULL, "full(disk need_mib=16384 free_mib=-20480)"),
        (REFUSED, "refused"),
    ]


def test_the_targets_of_a_move_or_a_child_keep_a_strained_device_with_room() -> None:
    """The targets of ADR-631 (a moved task, a child placed elsewhere) are judged
    without the strain (`agent_hub.capacity.room.eligible`): their own room test decides, so a device that is not
    strained but lacks the RAM a start needs never takes away a strained device that has it (Review 1 of #910)."""
    tight = device(
        STUDIO, studio(memory_free_mib=12288, memory_measured_free_mib=12288, vm_memory_budget_mib=65536), 10
    )
    queued = device(ULTRA, studio(memory_queued_mib=8192, memory_measured_free_mib=81920), 50)
    assert (tight.capacity.strain(), queued.capacity.strain()) == ((), (STRAIN_QUEUE,))
    found = eligible([tight, queued], NOW)
    assert [item.device_id for item, _fit in found] == [STUDIO, ULTRA]
    assert [item.device_id for item, _fit in found if has_room(item, 16384, 0)] == [ULTRA]
    # a new session, by contrast, goes to the device whose work would not wait
    assert placed(tight, queued).device_id == STUDIO


def test_without_any_eligible_device_the_waiting_reason_is_unchanged() -> None:
    """The strain never turns a placement into a wait: with nothing eligible the reasons are those of the points
    before it."""
    refused = device(MINI, mini(), 20, vm=True, refused=True)
    assert choose([refused], now=NOW) == NoPlacement("capacity_exhausted")
