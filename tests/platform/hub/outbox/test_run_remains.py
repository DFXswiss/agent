"""U-HUB-outbox (rule E-112, contracts/changes/PR-5940.md): a device sample names the remains of ended test runs, their
number and their bytes (agent docs/platform/spec/08-monitoring.md section 1, 03-api.md section 6.1)."""

from __future__ import annotations

from typing import Any

from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item, new_vm, sample

WVM = "wvm-0a1b2c3d"


def test_device_samples_store_the_remains_of_ended_test_runs(outbox: Outbox) -> None:
    """Zero is stored as zero; null and an older runner's sample without the fields are both not measured."""
    device = outbox.device.id
    samples = [
        sample("device", device, outbox.now(), run_remains=2, run_remains_bytes=3 * 2**30),
        sample("device", device, outbox.now(15), run_remains=0, run_remains_bytes=0),
        sample("device", device, outbox.now(30), run_remains=None, run_remains_bytes=None),
        sample("device", device, outbox.now(45)),
    ]
    assert outbox.statuses(item(1, "metrics", {"samples": samples})) == [(1, "ok", None)]
    rows = outbox.desk.rows("SELECT run_remains, run_remains_bytes FROM hub.metric_sample ORDER BY ts")
    assert rows == [(2, 3 * 2**30), (0, 0), (None, None), (None, None)]


def test_the_remains_come_as_a_pair_and_from_a_device_alone(outbox: Outbox) -> None:
    _task, session = outbox.session()
    vm = new_vm()
    assert outbox.statuses(outbox.vm(1, vm)) == [(1, "ok", None)]
    device, ts = outbox.device.id, outbox.now()
    pair: dict[str, Any] = {"run_remains": 0, "run_remains_bytes": 0}
    cases = [
        sample("vm", vm, ts, **pair),
        sample("session", session, ts, **pair),
        sample("workvm", WVM, ts, session_id=session, **pair),
        sample("device", device, ts, run_remains=1),
        sample("device", device, ts, run_remains_bytes=1),
        sample("device", device, ts, run_remains=1, run_remains_bytes=None),
        sample("device", device, ts, run_remains=-1, run_remains_bytes=0),
        sample("device", device, ts, run_remains=1.5, run_remains_bytes=0),
    ]
    for seq, bad in enumerate(cases, 2):
        response = outbox.push(item(seq, "metrics", {"samples": [bad]}), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": "request_invalid"}]
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample") == [(0,)]
