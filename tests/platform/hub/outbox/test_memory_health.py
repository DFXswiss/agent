"""U-HUB-outbox (MEMORY-HEALTH): VM samples carry the memory health measured inside the guest, and the item
`job_memory` stores the memory timeline of one ended job of a work VM (agent docs/platform/spec/08-monitoring.md
sections 1 and 4.1, 03-api.md section 6.1)."""

from __future__ import annotations

from typing import Any

from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item, sample

WVM = "wvm-0a1b2c3d"
JOB = "j-0a1b2c3d4e5f"
HEALTH: dict[str, Any] = {
    "mem_total_bytes": 8000,
    "mem_available_bytes": 600,
    "mem_psi_some_avg10": 0.0312,
    "mem_psi_full_avg10": 0.004,
    "mem_psi_some_total_usec": 81234567,
    "mem_psi_full_total_usec": 1234567,
    "oom_kills_total": 1,
    "mem_probe": "ok",
}
SAMPLES = [
    [0, 12582912, 7516192768, 0, 0],
    [5003, None, None, None, None],
    [10000, 3221225472, 268435456, 0.42, 0.1],
]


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


def test_vm_samples_store_the_memory_health(outbox: Outbox) -> None:
    _task, session = outbox.session()
    measured = sample("workvm", WVM, outbox.now(), session_id=session, mem_used_bytes=7400, **HEALTH)
    unavailable = sample(
        "workvm", WVM, outbox.now(15), session_id=session, mem_used_bytes=None, mem_probe="unavailable"
    )
    older_runner = sample("device", outbox.device.id, outbox.now())
    assert outbox.statuses(item(1, "metrics", {"samples": [measured, unavailable, older_runner]})) == [(1, "ok", None)]
    rows = outbox.desk.rows(
        "SELECT entity_kind, mem_used_bytes, mem_total_bytes, mem_available_bytes, mem_psi_some_avg10::numeric(6,4),"
        " mem_psi_full_avg10::numeric(6,4), mem_psi_some_total_usec, mem_psi_full_total_usec, oom_kills_total,"
        " mem_probe FROM hub.metric_sample ORDER BY entity_kind, ts"
    )
    assert [tuple(float(value) if hasattr(value, "is_nan") else value for value in row) for row in rows] == [
        ("device", 1024, None, None, None, None, None, None, None, None),
        ("workvm", 7400, 8000, 600, 0.0312, 0.004, 81234567, 1234567, 1, "ok"),
        ("workvm", None, None, None, None, None, None, None, None, "unavailable"),
    ]


def test_memory_health_shape(outbox: Outbox) -> None:
    _task, session = outbox.session()
    ts = outbox.now()
    cases = [
        sample("workvm", WVM, ts, session_id=session, mem_psi_some_avg10=1.5),
        sample("workvm", WVM, ts, session_id=session, mem_probe="stale"),
        sample("workvm", WVM, ts, session_id=session, oom_kills_total=-1),
    ]
    for seq, bad in enumerate(cases, 1):
        response = outbox.push(item(seq, "metrics", {"samples": [bad]}), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": "request_invalid"}]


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
        job(session, samples=[[5, 1, 2, 0, 0], [4, 1, 2, 0, 0]]),
        job(session, samples=[[0, -1, 2, 0, 0]]),
        job(session, samples=[[0, 1, 2, 1.5, 0]]),
        job(session, samples=[[0, 1, 2.5, 0, 0]]),
        job(session, samples=[[0.5, 1, 2, 0, 0]]),
        job(session, samples=[[0, 1, 2, 0]]),
        job(session, run_id="j-0a1b2c3d4e5f"),
        job(session, workvm_id="vm-0a1b2c3d"),
        job(session, command="pytest"),
    ]
    for seq, bad in enumerate(cases, 1):
        response = outbox.push(item(seq, "job_memory", bad), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": "request_invalid"}]
