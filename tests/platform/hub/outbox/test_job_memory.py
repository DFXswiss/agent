"""U-HUB-outbox (JOB-TIMELINE): the item `job_memory` stores the memory and CPU timeline of one ended job of a work VM
(agent docs/platform/spec/08-monitoring.md section 4.1, 03-api.md section 6.1)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.outbox import parts
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item
from tests.platform.hub.outbox.test_workvm_metrics import _placed, _placed_work_vm

WVM = "wvm-0a1b2c3d"
JOB = "j-0a1b2c3d4e5f"
SAMPLES = [
    [0, 12582912, 7516192768, 0, 0, 1000],
    [5003, None, None, None, None, None],
    [10000, 3221225472, 268435456, 42.0, 10.0, 19_000_000],
]
"""The memory pressure of a point (positions 3 and 4) is in percent 0..100, like the kernel reports it."""


def job(session: str, **changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "job_id": JOB,
        "run_id": "tr-0a1b2c3d4e5f",
        "workvm_id": WVM,
        "session_id": session,
        "started_at": "2026-12-01T12:00:00.000Z",
        "ended_at": "2026-12-01T12:00:20.000Z",
        "interval_ms": 5000,
        "step_ms": 5000,
        "peak_bytes": 3221225472,
        "oom_kills": 1,
        "samples": SAMPLES,
    }
    body.update(changes)
    return body


def test_job_memory_is_stored_once(outbox: Outbox) -> None:
    _task, session = outbox.session()
    assert outbox.statuses(item(1, "job_memory", job(session))) == [(1, "ok", None)]
    # the same job reported again (a retry) keeps the first row
    assert outbox.statuses(item(2, "job_memory", job(session, peak_bytes=1))) == [(2, "ok", None)]
    rows = outbox.desk.rows(
        "SELECT device_id::text, job_id, run_id, workvm_id, session_id::text, interval_ms, step_ms, peak_bytes,"
        " oom_kills, samples FROM hub.job_memory"
    )
    assert rows == [
        (
            outbox.device.id,
            JOB,
            "tr-0a1b2c3d4e5f",
            WVM,
            session,
            5000,
            5000,
            3221225472,
            1,
            SAMPLES,
        )
    ]
    assert ("job_memory", "ok") in {(kind, status) for _seq, kind, status, _error in outbox.receipts()}


def test_job_memory_rights(outbox: Outbox) -> None:
    """The job's session is the one a work VM sample may name: on the pushing device, or - the job of a CI check - a
    session of an assigned workgroup on another device that registered its pull request (spec 16 section 18.6)."""
    scene = outbox.scene
    _task, foreign = outbox.session(scene.other_device)
    _task, outside = scene.start_session(scene.other_device, wg=scene.draft.default_wg)
    cases = [
        job(foreign),  # another device's session in an assigned workgroup, but it registered no pull request
        job(outside, job_id="j-00000000000a"),  # another device, a workgroup not assigned here
        job(new_id(), job_id="j-00000000000b"),  # an unknown session
    ]
    statuses = outbox.statuses(*[item(seq, "job_memory", body) for seq, body in enumerate(cases, 1)])
    assert statuses == [(1, "rejected", "forbidden"), (2, "rejected", "forbidden"), (3, "rejected", "not_found")]
    assert outbox.desk.rows("SELECT count(*) FROM hub.job_memory") == [(0,)]
    # the CI check's job under the session that registered its pull request is stored
    outbox.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " SELECT wg_id, 1, %s, task_id, id, now() FROM hub.session WHERE id = %s",
        "A" * 43,
        foreign,
    )
    assert outbox.statuses(item(4, "job_memory", job(foreign))) == [(4, "ok", None)]
    assert outbox.desk.rows("SELECT device_id::text, session_id::text FROM hub.job_memory") == [
        (outbox.device.id, foreign)
    ]


def test_a_run_or_check_handed_over_before_gives_no_right_to_a_timeline(outbox: Outbox) -> None:
    """Since the ADR-631 addendum of 2026-12-12 no `test.run` or CI check is handed to another device: a run or check
    the hub booked on the pushing device before (the rows stay, E-66) gives it no right to a session of another device -
    its timeline is refused like any other device's."""
    scene = outbox.scene
    _task, run_session = scene.start_session(scene.other_device, wg=scene.draft.default_wg)
    _task, check_session = scene.start_session(scene.other_device, wg=scene.draft.default_wg)
    _task, elsewhere = scene.start_session(scene.other_device, wg=scene.draft.default_wg)
    bodies = [
        job(run_session),
        job(check_session, job_id="j-00000000000c"),
        job(elsewhere, job_id="j-00000000000d"),
    ]
    statuses = outbox.statuses(*[item(seq, "job_memory", body) for seq, body in enumerate(bodies, 1)])
    assert statuses == [(1, "rejected", "forbidden"), (2, "rejected", "forbidden"), (3, "rejected", "forbidden")]
    for session, target in ((run_session, outbox.device.id), (elsewhere, scene.other_device.id)):
        outbox.desk.execute(  # an ended run: the timeline comes after the end
            "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
            " created_at, finished_at, handed_to) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id,"
            " 'test.run', 'succeeded', now(), now(), %s FROM hub.session WHERE id = %s",
            new_id(),
            target,
            session,
        )
    outbox.desk.execute(
        "INSERT INTO hub.ci_handover (id, org_id, wg_id, task_id, session_id, source_id, target_id, object_id,"
        " memory_mib, state, created_at, updated_at) SELECT %s, org_id, wg_id, task_id, id, device_id, %s, %s, 1024,"
        " 'ended', now(), now() FROM hub.session WHERE id = %s",
        new_id(),
        outbox.device.id,
        new_id(),
        check_session,
    )
    statuses = outbox.statuses(*[item(seq, "job_memory", body) for seq, body in enumerate(bodies, 4)])
    assert statuses == [(4, "rejected", "forbidden"), (5, "rejected", "forbidden"), (6, "rejected", "forbidden")]
    assert outbox.desk.rows("SELECT session_id::text FROM hub.job_memory") == []


@pytest.mark.parametrize("place", [_placed, _placed_work_vm], ids=["test-run", "work-vm"])
def test_the_target_of_a_placed_vm_reports_its_jobs(outbox: Outbox, place: Callable[..., object]) -> None:
    """The hub placed a session's test run (ADR-1776) or work VM (ML-18) on this device: the timeline of a job there
    names that session, which runs on another device in a workgroup not assigned here, and is stored. A placement on
    another device grants this device nothing."""
    other, scene = outbox.scene.other_device, outbox.scene
    _task, source = scene.start_session(other, wg=scene.draft.default_wg)
    place(outbox, source, target=other.id, source=other.id)
    assert outbox.statuses(item(1, "job_memory", job(source))) == [(1, "rejected", "forbidden")]
    place(outbox, source, target=outbox.device.id, source=other.id)
    assert outbox.statuses(item(2, "job_memory", job(source))) == [(2, "ok", None)]
    assert outbox.desk.rows("SELECT device_id::text, session_id::text FROM hub.job_memory") == [
        (outbox.device.id, source)
    ]


def test_job_memory_shape(outbox: Outbox) -> None:
    _task, session = outbox.session()
    cases = [
        job(session, step_ms=4999),
        job(session, ended_at="2026-12-01T11:59:59.000Z"),
        job(session, samples=[[5, 1, 2, 0, 0, 0], [4, 1, 2, 0, 0, 0]]),
        job(session, samples=[[0, -1, 2, 0, 0, 0]]),
        job(session, samples=[[0, 1, 2, 100.5, 0, 0]]),  # a pressure above 100 % is no reading
        job(session, samples=[[0, 1, 2, 0, -1, 0]]),
        job(session, samples=[[0, 1, 2.5, 0, 0, 0]]),
        job(session, samples=[[0.5, 1, 2, 0, 0, 0]]),
        job(session, samples=[[0, 1, 2, 0, 0, 1.5]]),  # the CPU time is a count
        job(session, samples=[[0, 1, 2, 0, 0]]),  # a point without the CPU time
        job(session, run_id="j-0a1b2c3d4e5f"),
        job(session, workvm_id="vm-0a1b2c3d"),
        job(session, command="pytest"),
    ]
    for seq, bad in enumerate(cases, 1):
        response = outbox.push(item(seq, "job_memory", bad), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": "request_invalid"}]


FLUSHES: dict[str, Any] = {"count": 0, "total_ms": 0, "slowest_ms": None, "slowest_at_ms": None}
WRITES: dict[str, Any] = {"count": 410, "total_ms": 2460, "slowest_ms": 187, "slowest_at_ms": 12003}
DISK: dict[str, Any] = {
    "flushes": FLUSHES,
    "writes": WRITES,
    "slow_seconds": 1,
    "stall_ms": 182,
    "stall_at_ms": 11805,
}


def test_the_disk_record_is_stored_and_an_older_runner_sends_none(outbox: Outbox) -> None:
    _task, session = outbox.session()
    older = job(session, job_id="j-00000000000a")
    assert outbox.statuses(item(1, "job_memory", job(session, disk=DISK)), item(2, "job_memory", older)) == [
        (1, "ok", None),
        (2, "ok", None),
    ]
    assert outbox.desk.rows("SELECT disk FROM hub.job_memory ORDER BY job_id = %s DESC", JOB) == [(DISK,), (None,)]


def test_a_disk_record_that_contradicts_itself_or_the_job_is_refused(outbox: Outbox) -> None:
    """The timeline ends at 10,000 ms and its step is 5,000 ms: every moment lies within 15,000 ms."""
    _task, session = outbox.session()
    cases: list[dict[str, Any]] = [
        {},
        {**DISK, "slow_seconds": -1},
        {**DISK, "writes": {"count": 1}},
        {**DISK, "writes": {**WRITES, "slowest_at_ms": None}},
        {**DISK, "writes": {**WRITES, "count": 0}},
        {**DISK, "flushes": {**FLUSHES, "count": 1}},
        {**DISK, "flushes": {**FLUSHES, "total_ms": 1}},
        {**DISK, "writes": {**WRITES, "total_ms": 186}},
        {**DISK, "slow_seconds": 0},
        {**DISK, "writes": {**WRITES, "slowest_ms": 99}},
        {**DISK, "stall_ms": None},
        {**DISK, "stall_at_ms": None},
        {**DISK, "writes": {**WRITES, "slowest_at_ms": 15_001}},
        {**DISK, "slow_seconds": 17},
        {**DISK, "stall_ms": 3_196},
    ]
    for seq, bad in enumerate(cases, 1):
        response = outbox.push(item(seq, "job_memory", job(session, disk=bad)), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": "request_invalid"}]
    assert outbox.desk.rows("SELECT count(*) FROM hub.job_memory") == [(0,)]


def test_a_disk_record_up_to_the_end_of_the_job_is_taken(outbox: Outbox) -> None:
    _task, session = outbox.session()
    late = {**DISK, "writes": {**WRITES, "slowest_at_ms": 15_000}, "slow_seconds": 16, "stall_ms": 3_195}
    early = {**DISK, "writes": {**WRITES, "slowest_at_ms": 5_000}, "stall_ms": None, "stall_at_ms": None}
    items = [
        item(1, "job_memory", job(session, disk=late)),
        item(2, "job_memory", job(session, job_id="j-00000000000a", samples=[], disk=early)),
    ]
    assert outbox.statuses(*items) == [(1, "ok", None), (2, "ok", None)]


def test_job_memory_shares_a_part_with_events(outbox: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    """It adds a row of its own device alone, so it ends no part (`agent_hub.outbox.process`, rule 2)."""
    counts = parts.Pushes()
    monkeypatch.setattr(parts, "PUSHES", counts)
    _task, session = outbox.session()
    items = [
        outbox.output(1, session),
        item(2, "job_memory", job(session)),
        outbox.output(3, session),
        item(4, "job_memory", job(session, job_id="j-00000000000b")),
        outbox.output(5, session),
    ]
    assert outbox.statuses(*items) == [(seq, "ok", None) for seq in range(1, 6)]
    assert {number: count for number, count in counts.snapshot()[0].items() if count} == {1: 1}
    assert outbox.desk.rows("SELECT count(*) FROM hub.job_memory") == [(2,)]
