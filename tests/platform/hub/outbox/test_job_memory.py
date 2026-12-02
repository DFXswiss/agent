"""U-HUB-outbox (JOB-TIMELINE): the item `job_memory` stores the memory and CPU timeline of one ended job of a work VM
(agent docs/platform/spec/08-monitoring.md section 4.1, 03-api.md section 6.1)."""

from __future__ import annotations

from typing import Any

from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item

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
    _task, foreign = outbox.session(outbox.scene.other_device)
    statuses = outbox.statuses(item(1, "job_memory", job(foreign)), item(2, "job_memory", job(new_id())))
    assert statuses == [(1, "rejected", "forbidden"), (2, "rejected", "not_found")]
    assert outbox.desk.rows("SELECT count(*) FROM hub.job_memory") == [(0,)]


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
