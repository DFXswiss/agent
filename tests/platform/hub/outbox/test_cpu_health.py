"""U-HUB-outbox (CPU-HEALTH): VM and work VM samples carry the CPU health measured inside the guest (agent
docs/platform/spec/08-monitoring.md section 1, 03-api.md section 6.1)."""

from __future__ import annotations

from typing import Any

from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item, sample

WVM = "wvm-0a1b2c3d"
CPU: dict[str, Any] = {
    "cpu_busy_ratio": 0.875,
    "cpu_job_busy_ratio": 1.0,
    "cpu_psi_some_avg10": 25.31,
    "cpu_psi_some_total_usec": 98765,
    "load1": 3.5,
    "cpu_probe": "ok",
}


def test_samples_store_the_cpu_health(outbox: Outbox) -> None:
    _task, session = outbox.session()
    measured = sample("workvm", WVM, outbox.now(), session_id=session, **CPU)
    unavailable = sample("workvm", WVM, outbox.now(15), session_id=session, cpu_probe="unavailable")
    older_runner = sample("device", outbox.device.id, outbox.now())
    assert outbox.statuses(item(1, "metrics", {"samples": [measured, unavailable, older_runner]})) == [(1, "ok", None)]
    rows = outbox.desk.rows(
        "SELECT entity_kind, cpu_busy_ratio, cpu_job_busy_ratio, cpu_psi_some_avg10::numeric(6,2),"
        " cpu_psi_some_total_usec, load1, cpu_probe FROM hub.metric_sample ORDER BY entity_kind, ts"
    )
    assert [tuple(float(value) if hasattr(value, "is_nan") else value for value in row) for row in rows] == [
        ("device", None, None, None, None, None, None),
        ("workvm", 0.875, 1.0, 25.31, 98765, 3.5, "ok"),
        ("workvm", None, None, None, None, None, "unavailable"),
    ]


def test_tiny_floats_are_stored_as_zero(outbox: Outbox) -> None:
    """Root in a work VM can forge `/proc`: 1e-50 would make the `real` insert refuse the whole item, 1.5e-45 would be
    stored as a subnormal whose average aborts the rollup; both are rounded to 0.0 first."""
    _task, session = outbox.session()
    tiny = {"cpu_busy_ratio": 1e-50, "cpu_job_busy_ratio": 1.5e-45, "cpu_psi_some_avg10": 1.5e-45, "load1": 1e-50}
    forged = sample("workvm", WVM, outbox.now(), session_id=session, cpu_ratio=1e-50, **{**CPU, **tiny})
    assert outbox.statuses(item(1, "metrics", {"samples": [forged]})) == [(1, "ok", None)]
    rows = outbox.desk.rows(
        "SELECT cpu_ratio, cpu_busy_ratio, cpu_job_busy_ratio, cpu_psi_some_avg10, load1 FROM hub.metric_sample"
    )
    assert rows == [(0.0, 0.0, 0.0, 0.0, 0.0)]


def test_cpu_health_shape(outbox: Outbox) -> None:
    _task, session = outbox.session()
    ts = outbox.now()
    cases = [
        sample("workvm", WVM, ts, session_id=session, cpu_busy_ratio=1.5),
        sample("workvm", WVM, ts, session_id=session, cpu_job_busy_ratio=-0.1),
        sample("workvm", WVM, ts, session_id=session, cpu_psi_some_avg10=100.5),
        sample("workvm", WVM, ts, session_id=session, cpu_probe="stale"),
        sample("workvm", WVM, ts, session_id=session, load1=-1),
        sample("workvm", WVM, ts, session_id=session, vcpus=4),  # no field of the contract
    ]
    for seq, bad in enumerate(cases, 1):
        response = outbox.push(item(seq, "metrics", {"samples": [bad]}), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": "request_invalid"}]
