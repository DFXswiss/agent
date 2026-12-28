"""U-HUB-monitorops: the device routes of a monitor's operations (ADR-940 P2; `agent_hub.monitorops`)."""

from __future__ import annotations

import base64
import hashlib
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.monitor import store as monitors
from tests.platform.hub.contexts.test_device_reads_statements import CALLS, work_of
from tests.platform.hub.monitor.test_monitor import _digest, _hit, _now, _on, _put, _report, _run
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _operation(ops: Ops, session: str, op_type: str) -> str:
    body = ops.request(session, op_type)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return str(body["operation_id"])


def _check_body(operation: str, sealed: bytes = b"mon1-sealed-check", *, first: bool, **extra: Any) -> dict[str, Any]:
    body = {
        "operation_id": operation,
        "sealed": _b64u(sealed),
        "sha256": hashlib.sha256(sealed).hexdigest(),
        "size": 120,
        "first": first,
    }
    return {**body, **extra}


def _put_check(ops: Ops, task: str, body: dict[str, Any], device: Any = None, *, contract: bool = True) -> Any:
    client = ops.fleet.client(device or ops.device)
    return client.put(f"/v1/device/tasks/{task}/monitor/check", json=body, extensions={"contract": contract})


def _get(ops: Ops, path: str, device: Any = None) -> Any:
    return ops.fleet.client(device or ops.device).get(path)


def test_a_check_is_stored_as_the_next_version(ops: Ops) -> None:
    task, session = _on(ops)
    operation = _operation(ops, session, "monitor.set_check")
    first = _put_check(ops, task, _check_body(operation, first=True))
    assert first.status_code == 200, first.text
    assert first.json() == {"version": 1}
    [row] = ops.desk.rows("SELECT check_version, interval_s FROM hub.monitor WHERE task_id = %s", task)
    assert row == (1, 180)  # the row written with the defaults
    again = _put_check(ops, task, _check_body(operation, first=True))
    assert (again.status_code, again.json()["detail"]) == (409, {"reason": "check_exists"})
    second = _put_check(ops, task, _check_body(operation, b"mon1-second", first=False))
    assert second.json() == {"version": 2}
    [stored] = ops.desk.rows(
        "SELECT sealed, size, set_by_session::text FROM hub.monitor_check WHERE task_id = %s AND version = 2", task
    )
    assert (bytes(stored[0]), stored[1], stored[2]) == (b"mon1-second", 120, session)
    details = [row[3] for row in audit_rows(ops.desk, "monitor.check_set")]
    assert details == [
        {"version": 1, "size": 120, "sha256": hashlib.sha256(b"mon1-sealed-check").hexdigest()},
        {"version": 2, "size": 120, "sha256": hashlib.sha256(b"mon1-second").hexdigest()},
    ]
    read = _get(ops, f"/v1/device/tasks/{task}/monitor/check/2")
    assert read.status_code == 200, read.text
    assert read.json() == {
        "version": 2,
        "sealed": _b64u(b"mon1-second"),
        "sha256": hashlib.sha256(b"mon1-second").hexdigest(),
        "size": 120,
    }
    assert _get(ops, f"/v1/device/tasks/{task}/monitor/check/3").status_code == 404
    assert _get(ops, f"/v1/device/tasks/{task}/monitor/check/0").status_code == 404
    # every device of the workgroup reads it (the task may move to it)
    assert _get(ops, f"/v1/device/tasks/{task}/monitor/check/1", ops.scene.other_device).status_code == 200
    assert _get(ops, f"/v1/device/tasks/{new_id()}/monitor/check/1").status_code == 404


def test_a_check_is_refused_out_of_its_operation_or_form(ops: Ops) -> None:
    task, session = _on(ops)
    operation = _operation(ops, session, "monitor.set_check")
    no_first = _put_check(ops, task, _check_body(operation, first=False))
    assert no_first.status_code == 400  # a later version needs version 1
    wrong_hash = _check_body(operation, first=True, sha256="0" * 64)
    assert _put_check(ops, task, wrong_hash).status_code == 400
    empty = _check_body(operation, b"", first=True)
    assert _put_check(ops, task, empty, contract=False).status_code == 400
    assert _put_check(ops, task, _check_body(operation, first=True), ops.scene.other_device).status_code == 404
    other, _other = _on(ops)
    assert _put_check(ops, other, _check_body(operation, first=True)).status_code == 404  # another task's
    comment = _operation(ops, session, "github.comment")
    assert _put_check(ops, task, _check_body(comment, first=True)).status_code == 404
    ops.finish(operation)
    assert _put_check(ops, task, _check_body(operation, first=True)).status_code == 404  # no longer open
    late = _operation(ops, session, "monitor.set_check")
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/monitor").status_code == 200
    off = _put_check(ops, task, _check_body(late, first=True))
    assert (off.status_code, off.json()["detail"]) == (409, {"reason": "monitor_off"})
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    assert _put_check(ops, task, _check_body(late, first=True)).status_code == 409
    assert audit_rows(ops.desk, "monitor.check_set") == []


def test_a_run_is_read_with_its_sealed_parts(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    operation = _operation(ops, session, "monitor.set_check")
    assert _put_check(ops, task, _check_body(operation, first=True)).status_code == 200
    assert _put(ops, task, {"interval_s": 60}).status_code == 200
    run = _run(ops, task, now)
    ordered = _get(ops, f"/v1/device/tasks/{task}/monitor/runs/{run}/sealed")
    assert ordered.status_code == 200, ordered.text
    assert ordered.json() == {
        "run_id": run,
        "state": "ordered",
        "error_code": None,
        "check_version": 1,
        "result_sealed": None,
        "state_sealed": None,
    }
    assert _report(ops, task, run, result_sealed="AAEC", state_sealed="AQID").status_code == 200
    reported = _get(ops, f"/v1/device/tasks/{task}/monitor/runs/{run}/sealed").json()
    assert (reported["state"], reported["result_sealed"], reported["state_sealed"]) == ("ok", "AAEC", "AQID")
    other, _other = _on(ops)
    assert _get(ops, f"/v1/device/tasks/{other}/monitor/runs/{run}/sealed").status_code == 404
    assert _get(ops, "/v1/device/state").json()["monitor"]["runs"] == []  # reported: nothing ordered
    second = _run(ops, task, now + timedelta(seconds=60))
    [listed] = _get(ops, "/v1/device/state").json()["monitor"]["runs"]
    assert (listed["run_id"], listed["last_ok_run_id"]) == (second, run)
    assert listed["last_ok_at"] is not None


def test_a_sealed_run_is_two_statements(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1191: the device's view and the run with its right, no transaction around them (a check version:
    `contexts/test_device_reads_statements.py`)."""
    now = _now(ops)
    task, session = _on(ops)
    operation = _operation(ops, session, "monitor.set_check")
    assert _put_check(ops, task, _check_body(operation, first=True)).status_code == 200
    assert _put(ops, task, {"interval_s": 60}).status_code == 200
    run = _run(ops, task, now)

    def call() -> None:
        assert _get(ops, f"/v1/device/tasks/{task}/monitor/runs/{run}/sealed").json()["run_id"] == run

    work = work_of("monitor/runs/{run}/sealed", call, monkeypatch)
    assert 0 < len(work) <= 2 * CALLS, work


def _mute(ops: Ops, task: str, digest: str, body: dict[str, Any], device: Any = None) -> Any:
    client = ops.fleet.client(device or ops.device)
    return client.put(f"/v1/device/tasks/{task}/monitor/mutes/{digest}", json=body)


def test_a_hit_is_muted_and_acknowledged(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    check = _operation(ops, session, "monitor.set_check")
    assert _put_check(ops, task, _check_body(check, first=True)).status_code == 200
    assert _put(ops, task, {"interval_s": 60}).status_code == 200
    first = _run(ops, task, now)
    assert _report(ops, task, first, hits=[_hit("buy-1")]).status_code == 200
    operation = _operation(ops, session, "monitor.mute")
    digest = _digest("buy-1")
    assert _mute(ops, task, _digest("none"), {"operation_id": operation, "ack": False}).status_code == 404
    assert _mute(ops, task, "not-a-digest", {"operation_id": operation, "ack": False}).status_code == 404
    until = _mute(ops, task, digest, {"operation_id": operation, "ack": False})
    assert until.status_code == 200, until.text
    assert until.json() == {"acked": False, "muted_until": format_time(monitors.UNTIL_CLEARED)}
    acked = _mute(ops, task, digest, {"operation_id": operation, "ack": True})
    assert acked.json() == {"acked": True, "muted_until": format_time(monitors.UNTIL_CLEARED)}
    hours = _mute(ops, task, digest, {"operation_id": operation, "ack": False, "hours": 2})
    assert hours.json() == {"acked": True, "muted_until": format_time(_now(ops) + timedelta(hours=2))}
    details = [row[3] for row in audit_rows(ops.desk, "monitor.mute")]
    assert details == [
        {"digest": digest, "hours": None, "ack": False},
        {"digest": digest, "hours": None, "ack": True},
        {"digest": digest, "hours": 2, "ack": False},
    ]
    # a mute until the clear ends with the clear: a new opening of the digest does not carry it
    assert _mute(ops, task, digest, {"operation_id": operation, "ack": False}).status_code == 200
    second = _run(ops, task, now + timedelta(seconds=60))
    assert _report(ops, task, second, hits=[]).status_code == 200
    third = _run(ops, task, now + timedelta(seconds=120))
    assert _report(ops, task, third, hits=[_hit("buy-1")]).json()["wake_id"] is not None
    rows = ops.desk.rows(
        "SELECT state, muted_until FROM hub.monitor_hit WHERE task_id = %s ORDER BY opened_at, id", task
    )
    assert rows == [("cleared", None), ("open", None)]
    assert (
        _mute(ops, task, digest, {"operation_id": operation, "ack": False}, ops.scene.other_device).status_code == 404
    )
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/monitor").status_code == 200
    assert _mute(ops, task, digest, {"operation_id": operation, "ack": False}).status_code == 409


def _interval(ops: Ops, task: str, operation: str, interval_s: int) -> Any:
    client = ops.fleet.client(ops.device)
    return client.put(
        f"/v1/device/tasks/{task}/monitor/interval", json={"operation_id": operation, "interval_s": interval_s}
    )


def test_the_session_sets_the_interval(ops: Ops) -> None:
    task, session = _on(ops)
    operation = _operation(ops, session, "monitor.configure")
    changed = _interval(ops, task, operation, 300)
    assert changed.status_code == 200, changed.text
    assert changed.json() == {"interval_s": 300}
    assert _interval(ops, task, operation, 300).json() == {"interval_s": 300}  # unchanged: no audit row
    [row] = audit_rows(ops.desk, "monitor.update")
    assert (row[0], str(row[1]), row[3]) == ("device", ops.device.id, {"interval_s": 300})
    assert ops.desk.rows("SELECT interval_s FROM hub.monitor WHERE task_id = %s", task) == [(300,)]
    mute = _operation(ops, session, "monitor.mute")
    assert _interval(ops, task, mute, 120).status_code == 404
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/monitor").status_code == 200
    assert _interval(ops, task, operation, 120).status_code == 409
