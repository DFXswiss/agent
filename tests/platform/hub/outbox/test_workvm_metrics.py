"""U-HUB-outbox (work VM metrics, KOR-29): `workvm` samples name their session, which runs on the pushing device or
lies in a workgroup the device is assigned to (a CI VM, spec 16 section 18.6); a work VM ID stays with the device and
session of its first samples (agent docs/platform/spec/13-work-vm.md section 10)."""

from __future__ import annotations

from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item, sample

WVM = "wvm-0a1b2c3d"


def test_work_vm_samples_are_stored_with_their_session(outbox: Outbox) -> None:
    _task, session = outbox.session()
    first = sample("workvm", WVM, outbox.now(-15), session_id=session, cpu_ratio=2.0)
    later = sample("workvm", WVM, outbox.now(), session_id=session)
    device = sample("device", outbox.device.id, outbox.now())
    assert outbox.statuses(item(1, "metrics", {"samples": [first, later, device]})) == [(1, "ok", None)]
    rows = outbox.desk.rows(
        "SELECT entity_kind, entity_id, device_id::text, session_id::text, cpu_ratio FROM hub.metric_sample"
        " ORDER BY entity_kind, ts"
    )
    assert rows == [
        ("device", outbox.device.id, outbox.device.id, None, 0.5),
        ("workvm", WVM, outbox.device.id, session, 2.0),
        ("workvm", WVM, outbox.device.id, session, 0.5),
    ]
    # the next item of the same work VM and session is accepted
    later_item = item(2, "metrics", {"samples": [sample("workvm", WVM, outbox.now(5), session_id=session)]})
    assert outbox.statuses(later_item) == [(2, "ok", None)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample WHERE entity_kind = 'workvm'") == [(3,)]


LATEST = "SELECT entity_kind, entity_id, ts, device_id::text, session_id::text, state FROM hub.metric_latest"


def latest(outbox: Outbox) -> list[tuple[object, ...]]:
    return list(outbox.desk.rows(LATEST + " ORDER BY entity_kind, entity_id"))


def test_the_newest_sample_of_each_entity_is_kept(outbox: Outbox) -> None:
    """`hub.metric_latest` (`handlers_metrics.LATEST`): the newest sample of each entity of an item, whatever their
    order in it; an older sample, one sent twice and one dropped as foreign change nothing; a newer one replaces it."""
    _task, session = outbox.session()
    samples = [
        sample("workvm", WVM, outbox.now(-15), session_id=session, state="starting"),
        sample("workvm", WVM, outbox.now(), session_id=session, state="running"),
        sample("workvm", WVM, outbox.now(-5), session_id=session, state="starting"),  # older, later in the item
        sample("device", outbox.device.id, outbox.now()),
    ]
    assert outbox.statuses(item(1, "metrics", {"samples": samples})) == [(1, "ok", None)]
    newest = outbox.desk.rows("SELECT max(ts) FROM hub.metric_sample WHERE entity_id = %s", WVM)[0][0]
    kept = latest(outbox)
    assert [row[:2] for row in kept] == [("device", outbox.device.id), ("workvm", WVM)]
    assert kept[1][2:] == (newest, outbox.device.id, session, "running")
    # an older item after the newer one, and the newest sample sent twice with another state
    old = sample("workvm", WVM, outbox.now(-30), session_id=session, state="stopped")
    twice = sample("workvm", WVM, samples[1]["ts"], session_id=session, state="stopping")
    assert outbox.statuses(item(2, "metrics", {"samples": [old]}), item(3, "metrics", {"samples": [twice]})) == [
        (2, "ok", None),
        (3, "ok", None),
    ]
    assert latest(outbox) == kept
    # a foreign device's sample of this work VM is dropped (`check_entity`): the row stays this device's
    other = outbox.scene.other_device
    _task, foreign = outbox.session(other)
    stolen = sample("workvm", WVM, outbox.now(10), session_id=foreign, state="stopped")
    assert outbox.statuses(item(1, "metrics", {"samples": [stolen]}), device=other) == [(1, "ok", None)]
    assert latest(outbox) == kept
    # a newer sample replaces it
    later = sample("workvm", WVM, outbox.now(15), session_id=session, state="stopped")
    assert outbox.statuses(item(4, "metrics", {"samples": [later]})) == [(4, "ok", None)]
    assert latest(outbox)[1][5] == "stopped"
    assert latest(outbox)[1][2] > newest


FIGURES = (
    "SELECT entity_id, mem_used_bytes, guest_mem_available_bytes, mem_reserve_bytes, load1, mem_psi_some_avg60,"
    " mem_psi_full_avg60 FROM hub.metric_latest WHERE entity_kind = 'workvm' ORDER BY entity_id"
)


def test_the_newest_sample_keeps_its_figures(outbox: Outbox) -> None:
    """`hub.metric_latest` keeps the figures of the newest sample with its key (`handlers_metrics.LATEST_VALUES`, read
    by the density order of the device state): the newest of an item whatever its place, an older sample and one sent
    twice change no figure, a newer one replaces every figure, also with none (NULL), and a sample without the memory
    inside keeps NULL."""
    _task, session = outbox.session()
    first = {**MEMORY, "mem_used_bytes": 300 * 2**20, "load1": 1.5}
    newest = {**MEMORY, "mem_used_bytes": 500 * 2**20, "load1": 2.5, "mem_psi_full_avg60": 0.5}
    newest["mem_psi_some_avg60"] = 1.0
    samples = [
        sample("workvm", WVM, outbox.now(-15), session_id=session, **first),
        sample("workvm", WVM, outbox.now(), session_id=session, **{**newest, "guest_mem_available_bytes": 3 * 2**30}),
        sample("workvm", WVM, outbox.now(-5), session_id=session, **first),  # older, later in the item
        sample("workvm", "wvm-0a1b2c3e", outbox.now(), session_id=session),  # without the memory inside
    ]
    assert outbox.statuses(item(1, "metrics", {"samples": samples})) == [(1, "ok", None)]
    kept = [
        (WVM, 500 * 2**20, 3 * 2**30, 820 * 2**20, 2.5, 1.0, 0.5),
        ("wvm-0a1b2c3e", 1024, None, None, None, None, None),
    ]
    assert outbox.desk.rows(FIGURES) == kept
    # the stored newest sample's figures are the kept ones
    assert outbox.desk.rows(
        "SELECT l.mem_used_bytes = m.mem_used_bytes AND l.guest_mem_available_bytes = m.guest_mem_available_bytes"
        " AND l.load1 = m.load1 FROM hub.metric_latest l JOIN hub.metric_sample m USING (entity_kind, entity_id, ts)"
        " WHERE l.entity_id = %s",
        WVM,
    ) == [(True,)]
    # an older item, and the newest sample sent twice with other figures, change nothing
    old = sample("workvm", WVM, outbox.now(-30), session_id=session, **{**first, "load1": 9.0})
    twice = sample("workvm", WVM, samples[1]["ts"], session_id=session, **{**first, "load1": 7.0})
    assert outbox.statuses(item(2, "metrics", {"samples": [old]}), item(3, "metrics", {"samples": [twice]})) == [
        (2, "ok", None),
        (3, "ok", None),
    ]
    assert outbox.desk.rows(FIGURES) == kept
    # a newer sample without the memory inside replaces every figure, its missing ones with NULL
    later = sample("workvm", WVM, outbox.now(15), session_id=session, mem_used_bytes=2048)
    assert outbox.statuses(item(4, "metrics", {"samples": [later]})) == [(4, "ok", None)]
    assert outbox.desk.rows(FIGURES)[0] == (WVM, 2048, None, None, None, None, None)


def test_work_vm_sample_rights(outbox: Outbox) -> None:
    other, scene = outbox.scene.other_device, outbox.scene
    _task, mine = outbox.session()
    _task, second = outbox.session()
    _task, foreign = outbox.session(other)
    _task, outside = scene.start_session(other, wg=scene.draft.default_wg)
    _task, unplaced = scene.start_session(wg=scene.draft.default_wg, placed=False)
    ts = outbox.now()
    assert outbox.statuses(item(1, "metrics", {"samples": [sample("workvm", WVM, ts, session_id=mine)]})) == [
        (1, "ok", None)
    ]
    cases = [
        sample("workvm", "wvm-00000001", ts, session_id=outside),  # another device, a workgroup not assigned here
        sample("workvm", "wvm-00000003", ts, session_id=unplaced),  # no device, a workgroup not assigned here
        sample("workvm", "wvm-00000002", ts, session_id=new_id()),  # an unknown session
        sample("workvm", WVM, outbox.now(1), session_id=second),  # the work VM belongs to another session
        # another device's session in an assigned workgroup, but it registered no pull request
        sample("workvm", "wvm-00000005", ts, session_id=foreign),
    ]
    statuses = outbox.statuses(*[item(seq, "metrics", {"samples": [bad]}) for seq, bad in enumerate(cases, 2)])
    # a work VM of another session is dropped; the rest of the item is stored
    assert statuses == [
        (2, "rejected", "forbidden"),
        (3, "rejected", "forbidden"),
        (4, "rejected", "not_found"),
        (5, "ok", None),
        (6, "rejected", "forbidden"),
    ]
    # a CI VM under the session another device runs in an assigned workgroup and that registered its pull request
    # (spec 16 section 18.6)
    outbox.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " SELECT wg_id, 1, %s, task_id, id, now() FROM hub.session WHERE id = %s",
        "A" * 43,
        foreign,
    )
    ci = item(7, "metrics", {"samples": [sample("workvm", "wvm-00000004", ts, session_id=foreign)]})
    assert outbox.statuses(ci) == [(7, "ok", None)]
    assert outbox.desk.rows(
        "SELECT device_id::text, session_id::text FROM hub.metric_sample WHERE entity_id = 'wvm-00000004'"
    ) == [(outbox.device.id, foreign)]
    outbox.desk.execute("DELETE FROM hub.metric_sample WHERE entity_id = 'wvm-00000004'")
    # another device cannot write into the series of this work VM, even with its own session; an ID two devices
    # happen to draw costs only that work VM's samples, never the device's other samples of the item
    stolen = item(
        1,
        "metrics",
        {
            "samples": [
                sample("workvm", WVM, outbox.now(2), session_id=foreign),
                sample("device", other.id, outbox.now(2)),
            ]
        },
    )
    assert outbox.statuses(stolen, device=other) == [(1, "ok", None)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample WHERE entity_kind = 'workvm'") == [(1,)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample WHERE entity_kind = 'device'") == [(1,)]


def _placed(outbox: Outbox, session: str, target: str, source: str) -> None:
    """An attempt of a placed test run of `session` on `target` that ran and ended (ADR-1776): its ticket and its
    attempt, as the hub writes them."""
    ((task,),) = outbox.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    operation = new_id()
    ((seq,),) = outbox.desk.rows(
        "INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at,"
        " expires_at, retry_at, operation_id, closed_at) VALUES (%s, %s, %s, 'run', 1, 2048, 15360, now(), now(),"
        " now(), %s, now()) RETURNING seq",
        session,
        operation.replace("-", "")[:16],  # a ticket of its own for every attempt
        source,
        operation,
    )
    outbox.desk.execute(
        "INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target, cpus,"
        " memory_mib, disk_mib, state, outcome, created_at, expires_at, accepted_at, started_at, start_nonce,"
        " ended_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 2048, 15360, 'ended', 'passed', now(), now(), now(),"
        " now(), %s, now())",
        new_id(),
        seq,
        operation,
        session,
        task,
        source,
        target,
        "a" * 32,
    )


def test_the_target_of_a_placed_run_reports_the_runs_vm(outbox: Outbox) -> None:
    """The hub placed a session's test run on this device (ADR-1776): the target holds the run's VM under the run's
    session, which runs on another device in a workgroup not assigned here; its samples are accepted, also once the
    attempt ended (the VM is sampled while it stops), and the device's other samples of the item are stored with them.
    An attempt placed on another device grants this device nothing."""
    other, scene = outbox.scene.other_device, outbox.scene
    _task, source = scene.start_session(other, wg=scene.draft.default_wg)
    vm = sample("workvm", "wvm-0000000a", outbox.now(), session_id=source, state="stopping")
    assert outbox.statuses(item(1, "metrics", {"samples": [vm]})) == [(1, "rejected", "forbidden")]
    _placed(outbox, source, target=other.id, source=other.id)
    assert outbox.statuses(item(2, "metrics", {"samples": [vm]})) == [(2, "rejected", "forbidden")]
    _placed(outbox, source, target=outbox.device.id, source=other.id)
    device = sample("device", outbox.device.id, outbox.now())
    assert outbox.statuses(item(3, "metrics", {"samples": [vm, device]})) == [(3, "ok", None)]
    assert outbox.desk.rows(
        "SELECT device_id::text, session_id::text FROM hub.metric_sample WHERE entity_id = 'wvm-0000000a'"
    ) == [(outbox.device.id, source)]


def _placed_work_vm(outbox: Outbox, session: str, target: str, source: str) -> str:
    """A running work VM of `session` the hub placed on `target` (ML-18): its ticket and its placement, as the hub
    writes them; answers the placement."""
    ((task,),) = outbox.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    placement = new_id()
    ((seq,),) = outbox.desk.rows(
        "INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at,"
        " expires_at, retry_at, closed_at) VALUES (%s, %s, %s, 'work', 1, 2048, 15360, now(), now(), now(), now())"
        " RETURNING seq",
        session,
        placement.replace("-", "")[-16:],  # a ticket of its own for every placement
        source,
    )
    outbox.desk.execute(
        "INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib,"
        " disk_mib, state, created_at, expires_at, accepted_at, started_at) VALUES (%s, %s, %s, %s, %s, %s, 1, 2048,"
        " 15360, 'running', now(), now(), now(), now())",
        placement,
        seq,
        session,
        task,
        source,
        target,
    )
    return placement


def test_the_target_of_a_placed_work_vm_reports_it(outbox: Outbox) -> None:
    """The hub placed a session's work VM on this device (ML-18): the target holds the VM under that session, which runs
    on another device in a workgroup not assigned here; its samples are accepted while the placement lives and once it
    ended (the VM is sampled while it goes). A placement on another device grants this device nothing."""
    other, scene = outbox.scene.other_device, outbox.scene
    _task, source = scene.start_session(other, wg=scene.draft.default_wg)
    vm = sample("workvm", "wvm-0000000b", outbox.now(), session_id=source)
    _placed_work_vm(outbox, source, target=other.id, source=other.id)
    assert outbox.statuses(item(1, "metrics", {"samples": [vm]})) == [(1, "rejected", "forbidden")]
    placement = _placed_work_vm(outbox, source, target=outbox.device.id, source=other.id)
    device = sample("device", outbox.device.id, outbox.now())
    assert outbox.statuses(item(2, "metrics", {"samples": [vm, device]})) == [(2, "ok", None)]
    outbox.desk.execute(
        "UPDATE hub.work_placement SET state = 'ended', reason = 'withdrawn', ended_at = now() WHERE id = %s", placement
    )
    going = sample("workvm", "wvm-0000000b", outbox.now(5), session_id=source, state="stopping")
    assert outbox.statuses(item(3, "metrics", {"samples": [going]})) == [(3, "ok", None)]
    assert (
        outbox.desk.rows(
            "SELECT device_id::text, session_id::text FROM hub.metric_sample WHERE entity_id = 'wvm-0000000b'"
        )
        == [(outbox.device.id, source)] * 2
    )


def test_vm_and_work_vm_samples_carry_their_vcpus(outbox: Outbox) -> None:
    """The optional `cpus` of a work VM (or VM) sample is stored for the platform overview; no other sample has it."""
    _task, session = outbox.session()
    ts = outbox.now()
    with_cpus = sample("workvm", WVM, ts, session_id=session, cpus=4)
    without = sample("workvm", "wvm-0a1b2c3e", ts, session_id=session)
    assert outbox.statuses(item(1, "metrics", {"samples": [with_cpus, without]})) == [(1, "ok", None)]
    assert outbox.desk.rows("SELECT entity_id, cpus FROM hub.metric_sample ORDER BY entity_id") == [
        (WVM, 4),
        ("wvm-0a1b2c3e", None),
    ]
    for seq, bad in enumerate(
        [
            sample("device", outbox.device.id, ts, cpus=4),  # only a VM or work VM names its vCPUs
            sample("workvm", WVM, outbox.now(1), session_id=session, cpus=0),
            sample("workvm", WVM, outbox.now(1), session_id=session, cpus=True),
        ],
        2,
    ):
        response = outbox.push(item(seq, "metrics", {"samples": [bad]}), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": "request_invalid"}]


MEMORY = {
    "guest_mem_total_bytes": 8 * 2**30,
    "guest_mem_available_bytes": 2**30,
    "mem_reserve_bytes": 820 * 2**20,
    "swap_total_bytes": 0,
    "mem_psi_some_avg10": 0.5,  # exact in `real`
    "mem_psi_some_avg60": 0.25,
    "mem_psi_full_avg10": 0.0,
    "mem_psi_full_avg60": 0.0,
    "oom_kills": 3,
    "mem_state": "tight",
    "mem_alarms": ["pressure"],
}


def test_vm_and_work_vm_samples_carry_the_memory_inside(outbox: Outbox) -> None:
    """08-monitoring.md section 1.1: the memory inside a VM or work VM and its light are stored as they came; the
    optional parts may be missing (a kernel without PSI, an older guest); a sample without them stores none."""
    _task, session = outbox.session()
    ts = outbox.now()
    full = sample("workvm", WVM, ts, session_id=session, **MEMORY)
    core = {key: MEMORY[key] for key in ("guest_mem_total_bytes", "guest_mem_available_bytes", "mem_reserve_bytes")}
    bare = sample("workvm", "wvm-0a1b2c3f", ts, session_id=session, **core, mem_state="ok", mem_alarms=[])
    plain = sample("workvm", "wvm-0a1b2c3e", ts, session_id=session)
    assert outbox.statuses(item(1, "metrics", {"samples": [full, bare, plain]})) == [(1, "ok", None)]
    columns = ", ".join(MEMORY)
    rows = outbox.desk.rows(f"SELECT entity_id, {columns} FROM hub.metric_sample ORDER BY entity_id")
    assert rows == [
        ("wvm-0a1b2c3d", *MEMORY.values()),
        ("wvm-0a1b2c3e", *([None] * len(MEMORY))),
        ("wvm-0a1b2c3f", 8 * 2**30, 2**30, 820 * 2**20, None, None, None, None, None, None, "ok", []),
    ]


def test_memory_inside_sample_shape(outbox: Outbox) -> None:
    """The memory inside comes complete (total, available, reserve, light, alarms), only on a VM or work VM, its parts
    only with the light, and every value inside the contract."""
    _task, session = outbox.session()
    ts = outbox.now()

    def without(*names: str) -> dict[str, object]:
        return {key: value for key, value in MEMORY.items() if key not in names}

    cases = [
        sample("device", outbox.device.id, ts, **MEMORY),  # not a VM
        sample("session", session, ts, **MEMORY),  # not a VM
        sample("workvm", WVM, ts, session_id=session, **without("mem_state")),  # parts without the light
        sample("workvm", WVM, ts, session_id=session, **without("mem_alarms")),  # light without alarms
        sample("workvm", WVM, ts, session_id=session, **without("mem_reserve_bytes")),  # light without reserve
        sample("workvm", WVM, ts, session_id=session, mem_alarms=[]),  # alarms alone
        sample("workvm", WVM, ts, session_id=session, oom_kills=1),  # a part alone
        sample("workvm", WVM, ts, session_id=session, **{**MEMORY, "mem_state": "red"}),
        sample("workvm", WVM, ts, session_id=session, **{**MEMORY, "mem_alarms": ["swap"]}),
        sample("workvm", WVM, ts, session_id=session, **{**MEMORY, "mem_alarms": ["oom"] * 4}),
        sample("workvm", WVM, ts, session_id=session, **{**MEMORY, "mem_alarms": ["oom", "oom"]}),  # repeated
        sample("workvm", WVM, ts, session_id=session, **{**MEMORY, "guest_mem_available_bytes": 9 * 2**30}),
        sample("workvm", WVM, ts, session_id=session, **{**MEMORY, "mem_psi_some_avg60": 100.5}),
        sample("workvm", WVM, ts, session_id=session, **{**MEMORY, "guest_mem_total_bytes": -1}),
    ]
    for seq, bad in enumerate(cases, 1):
        response = outbox.push(item(seq, "metrics", {"samples": [bad]}), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": "request_invalid"}]


def test_a_test_vm_is_recorded_once_by_its_purpose(outbox: Outbox) -> None:
    """ADR-1836: a work VM sample of the purpose `test_run` or `ci` records the VM once in `hub.test_vm` with its
    device, session, vCPUs and first sample; a repeated, replayed or ended sample adds nothing, `work` and no purpose
    (an older runner) record nothing."""
    _task, session = outbox.session()
    samples = [
        sample("workvm", WVM, outbox.now(-30), session_id=session, cpus=8, purpose="test_run"),
        sample("workvm", WVM, outbox.now(-15), session_id=session, cpus=8, purpose="test_run"),
        sample("workvm", "wvm-0a1b2c3e", outbox.now(-15), session_id=session, cpus=4, purpose="ci"),
        sample("workvm", "wvm-0a1b2c3f", outbox.now(-15), session_id=session, cpus=1, purpose="work"),
        sample("workvm", "wvm-0a1b2c40", outbox.now(-15), session_id=session, cpus=2),
    ]
    assert outbox.statuses(item(1, "metrics", {"samples": samples})) == [(1, "ok", None)]
    ended = sample("workvm", WVM, outbox.now(), session_id=session, cpus=8, purpose="test_run", state="deleted")
    replayed = item(2, "metrics", {"samples": [samples[0], ended]})
    assert outbox.statuses(replayed) == [(2, "ok", None)]
    rows = outbox.desk.rows(
        "SELECT vm_id, session_id::text, purpose, device_id::text, cpus, first_seen_at FROM hub.test_vm ORDER BY vm_id"
    )
    assert [row[:5] for row in rows] == [
        (WVM, session, "test_run", outbox.device.id, 8),
        ("wvm-0a1b2c3e", session, "ci", outbox.device.id, 4),
    ]
    assert rows[0][5] < rows[1][5]  # the first sample's time


def test_a_short_test_run_is_recorded_from_its_one_ended_sample(outbox: Outbox) -> None:
    _task, session = outbox.session()
    ended = sample("workvm", WVM, outbox.now(), session_id=session, cpus=4, purpose="test_run", state="deleted")
    assert outbox.statuses(item(1, "metrics", {"samples": [ended]})) == [(1, "ok", None)]
    assert outbox.desk.rows("SELECT vm_id, purpose FROM hub.test_vm") == [(WVM, "test_run")]


def test_the_ended_sample_of_an_ordinary_work_vm_is_its_newest_in_any_order(outbox: Outbox) -> None:
    """Task 01a297b9: the one `deleted` sample of an ordinary work VM (purpose `work`) is taken, records no test VM and
    stays its newest in `hub.metric_latest` - a `running` sample delivered after it (an outbox replayed after a
    reconnection) and the same `deleted` sample twice (a runner restart) change nothing."""
    _task, session = outbox.session()
    running = sample("workvm", WVM, outbox.now(-30), session_id=session, cpus=1, purpose="work")
    ended = sample("workvm", WVM, outbox.now(-15), session_id=session, cpus=1, purpose="work", state="deleted")
    assert outbox.statuses(item(1, "metrics", {"samples": [ended]})) == [(1, "ok", None)]
    assert outbox.statuses(item(2, "metrics", {"samples": [running]})) == [(2, "ok", None)]
    again = sample("workvm", WVM, outbox.now(), session_id=session, cpus=1, purpose="work", state="deleted")
    assert outbox.statuses(item(3, "metrics", {"samples": [ended, again]})) == [(3, "ok", None)]
    assert outbox.desk.rows(
        "SELECT state FROM hub.metric_latest WHERE entity_kind = 'workvm' AND entity_id = %s", WVM
    ) == [("deleted",)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.test_vm") == [(0,)]


def test_a_purpose_of_a_foreign_vm_records_nothing(outbox: Outbox) -> None:
    """The purpose counts only after the checks of the sample: a work VM of another session or device is no test VM of
    the pushing device (no fabricated VM)."""
    _task, mine = outbox.session()
    _task, second = outbox.session()
    assert outbox.statuses(item(1, "metrics", {"samples": [sample("workvm", WVM, outbox.now(), session_id=mine)]})) == [
        (1, "ok", None)
    ]
    taken = sample("workvm", WVM, outbox.now(1), session_id=second, purpose="ci")
    assert outbox.statuses(item(2, "metrics", {"samples": [taken]})) == [(2, "ok", None)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.test_vm") == [(0,)]
    unknown = sample("workvm", "wvm-00000002", outbox.now(), session_id=new_id(), purpose="test_run")
    assert outbox.statuses(item(3, "metrics", {"samples": [unknown]})) == [(3, "rejected", "not_found")]
    assert outbox.desk.rows("SELECT count(*) FROM hub.test_vm") == [(0,)]


def test_only_a_work_vm_sample_names_a_known_purpose(outbox: Outbox) -> None:
    _task, session = outbox.session()
    ts = outbox.now()
    cases = [
        sample("device", outbox.device.id, ts, purpose="ci"),
        sample("session", session, ts, purpose="work"),
        sample("workvm", WVM, ts, session_id=session, purpose="test"),
        sample("workvm", WVM, ts, session_id=session, purpose="CI"),
    ]
    for seq, bad in enumerate(cases, 1):
        response = outbox.push(item(seq, "metrics", {"samples": [bad]}), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": "request_invalid"}]


def test_work_vm_sample_shape(outbox: Outbox) -> None:
    _task, session = outbox.session()
    ts = outbox.now()
    cases = [
        sample("workvm", WVM, ts),  # no session
        sample("session", session, ts, session_id=session),  # a session only on a work VM sample
        sample("workvm", "vm-0a1b2c3d", ts, session_id=session),  # a VM ID as a work VM
        sample("vm", WVM, ts),  # a work VM ID as a VM
        sample("device", WVM, ts),  # a work VM ID as another kind
        sample("workvm", session, ts, session_id=session),  # a UUID as a work VM
    ]
    for seq, bad in enumerate(cases, 1):
        response = outbox.push(item(seq, "metrics", {"samples": [bad]}), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": "request_invalid"}]
