"""ADR-1191: the statements of the device's reads of a checkpoint, its chunks, a link, the core repositories, its fix
orders and a monitor's check and run.

In production the slowest of these calls spent most of their time outside the database (V-PR2976, V-PR3023), in the one
process all requests share. Every statement waits for the server and then for that process's interpreter, so the number
of statements is what a route itself decides of that time: the device's view in one, its facts in the others, and no
`BEGIN`, isolation level and `COMMIT` around them (`contexts.routes._device_read`). The tests count them from the hub's
own figures; the time of the routes is judged by the measurement of the response times alone (ADR-3753)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.ids import uuid7
from agent_hub.http import timing
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_core_pull_task import (  # the fixtures by name, as pytest finds them here
    CoreOrg,
    core_org,  # noqa: F401
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
    repo,
)
from tests.platform.hub.contexts.test_device_record_reads_load import GATE
from tests.platform.hub.contexts.test_pr_links import TAG, post, sealed
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

CALLS = 5
SEALED = b"\x00\x01\xff" * 1000
"""A sealed part of a monitor's check or run, no text in any form."""
Read = tuple[str, Callable[[Any], bool]]
"""The path of a read and whether its answer is the right one."""


def checkpoint(checkpoints: Checkpoints, _ops: Ops, _core: CoreOrg) -> Read:
    task, session = checkpoints.outbox.session()
    saved = checkpoints.saved(task, session)
    return f"/v1/device/contexts/{saved.object_id}", lambda found: found["manifest"] == saved.manifest


def chunk(checkpoints: Checkpoints, _ops: Ops, _core: CoreOrg) -> Read:
    task, session = checkpoints.outbox.session()
    saved = checkpoints.saved(task, session, [b"one", bytes(range(256)) * 100])
    sent = {"ct": b64u_encode(saved.chunks[1])}
    return f"/v1/device/contexts/{saved.object_id}/chunks/1", lambda found: found == sent


def pr_link(checkpoints: Checkpoints, _ops: Ops, _core: CoreOrg) -> Read:
    task, session = checkpoints.outbox.session()
    assert post(checkpoints, session, sealed=sealed(task, f"device:{session}"))[0] == 200
    return f"/v1/device/pr-links/{checkpoints.scene.wg}/1/{TAG}", lambda found: found["task_id"] == task


def core_repos(_checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg) -> Read:  # noqa: F811
    for number in range(20):
        repo(ops, f"example-org/repo-{number:02}")
    core_org(ops.scene.org)
    return "/v1/device/core-repos", lambda found: len(found["repositories"]) == 20


def fix_orders(_checkpoints: Checkpoints, _ops: Ops, _core: CoreOrg) -> Read:
    return "/v1/device/fix-orders", lambda found: found == {"orders": []}


def _check(ops: Ops, task: str, session: str) -> str:  # noqa: F811
    """The path of the stored check version 1 of the task."""
    ops.desk.execute(
        "INSERT INTO hub.monitor_check (task_id, version, sealed, sha256, size, set_by_session, set_at)"
        " VALUES (%s, 1, %s, %s, 120, %s, %s)",
        task,
        SEALED,
        hashlib.sha256(SEALED).hexdigest(),
        session,
        ops.hub.clock(),
    )
    return f"/v1/device/tasks/{task}/monitor/check/1"


def monitor_check(checkpoints: Checkpoints, ops: Ops, _core: CoreOrg) -> Read:  # noqa: F811
    return _check(ops, *checkpoints.outbox.session()), lambda found: found["sealed"] == b64u_encode(SEALED)


READS = {
    "contexts/{object}": (checkpoint, 2),
    "contexts/{object}/chunks/{index}": (chunk, 2),
    "pr-links/{wg}/{epoch}/{tag}": (pr_link, 2),
    "core-repos": (core_repos, 2),
    "fix-orders": (fix_orders, 3),
    "monitor/check/{version}": (monitor_check, 2),
}
"""Per route its scene and the most statements of its own work per call: the device's view, then the facts; the fix
orders read the pull requests of their orders in one more. A monitor's run: `monitorops/test_routes.py`."""


def work_of(route: str, call: Callable[[], None], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The shapes of the statements of the route's own work (`GATE` left out) in `CALLS` calls, one entry each."""
    call()  # what the hub reads once and keeps, such as the verified logs, is no statement of a call
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    for _ in range(CALLS):
        call()
    mine = [item for item in figures.snapshot().statements if item.owner.endswith(route)]
    work = [item for item in mine if not any(word in item.shape.text for word in GATE)]
    return [item.shape.text for item in work for _ in range(item.count)]


@pytest.mark.parametrize("route", READS)
def test_a_read_of_a_device_is_its_view_and_its_facts(
    checkpoints: Checkpoints,
    ops: Ops,  # noqa: F811
    core_org: CoreOrg,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    prepare, most = READS[route]
    path, right = prepare(checkpoints, ops, core_org)
    client = checkpoints.client()

    def call() -> None:
        response = client.get(path)
        assert response.status_code == 200, response.text
        assert right(response.json())

    work = work_of(route, call, monkeypatch)
    assert 0 < len(work) <= most * CALLS, work


def test_a_read_outside_the_devices_workgroups_names_nothing(checkpoints: Checkpoints, ops: Ops) -> None:  # noqa: F811
    """The right is a condition of the one statement: a checkpoint, its chunk and a check of a workgroup the device is
    not assigned to answer as ones that do not exist, and so does an index the checkpoint does not have."""
    client, scene = checkpoints.client(), checkpoints.scene
    task, session = checkpoints.outbox.session()
    saved = checkpoints.saved(task, session)
    paths = [f"/v1/device/contexts/{saved.object_id}", f"/v1/device/contexts/{saved.object_id}/chunks/0"]
    assert [client.get(path).status_code for path in (*paths, _check(ops, task, session))] == [200, 200, 200]
    assert client.get(f"/v1/device/contexts/{saved.object_id}/chunks/2").status_code == 404
    assert client.get(f"/v1/device/contexts/{new_id()}/chunks/0").status_code == 404
    ops.desk.execute(
        "UPDATE hub.context_object SET wg_id = %s WHERE id = %s", scene.draft.default_wg, saved.object_id
    )
    outside = _check(ops, *scene.start_session(wg=scene.draft.default_wg))
    for path in (*paths, outside):
        found = client.get(path)
        assert (found.status_code, found.json()["error"]) == (404, "not_found"), path


def test_a_chunk_of_an_object_still_uploading_names_nothing(checkpoints: Checkpoints) -> None:
    """Only a complete checkpoint is read, never one whose commit is missing nor a stored log."""
    task, session = checkpoints.outbox.session()
    open_one = checkpoints.stored(checkpoints.seal(task, session), complete=False)
    log = checkpoints.logged(task, session)
    for object_id in (open_one.object_id, log.object_id, uuid7()):
        assert checkpoints.client().get(f"/v1/device/contexts/{object_id}/chunks/0").status_code == 404
