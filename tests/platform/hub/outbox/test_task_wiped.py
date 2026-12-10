"""The audit `runner.task_wiped` of a device (ADR-776): with the task's ID it is the task's row while the device reads
the task's workgroup; for a task the device no longer reads (learned `gone`: unassigned, or the task does not exist)
the runner sends it without `task_id` - target `task:<id>` - and the hub stores it as a row of the device."""

from __future__ import annotations

from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox

DETAIL = {"rows": 3, "entries": 2, "bytes": 10, "guest": 0, "guest_left": 0, "attempts": 1, "reason": None}


def results(outbox: Outbox, *items: dict[str, object]) -> list[tuple[int, str, object]]:
    response = outbox.push(*items)
    assert response.status_code == 200, response.text
    return [(r["origin_seq"], r["status"], r.get("error")) for r in response.json()["results"]]


def test_a_wipe_of_a_task_the_device_no_longer_reads_is_a_row_of_the_device(outbox: Outbox) -> None:
    task, _session = outbox.session()
    gone = new_id()  # a task the hub does not let the device read
    assert results(
        outbox,
        outbox.audit(1, "runner.task_wiped", DETAIL, task_id=task, target_kind="task", target_id=task),
        outbox.audit(2, "runner.task_wiped", DETAIL, target_kind="task", target_id=gone),
        outbox.audit(3, "runner.task_wiped", DETAIL, task_id=gone, target_kind="task", target_id=gone),
    ) == [(1, "ok", None), (2, "ok", None), (3, "rejected", "not_found")]
    rows = outbox.desk.rows(
        "SELECT task_id::text, device_id::text, target_kind, target_id FROM hub.audit"
        " WHERE action = 'runner.task_wiped' ORDER BY seq"
    )
    assert rows == [(task, str(outbox.device.id), "task", task), (None, str(outbox.device.id), "task", gone)]
