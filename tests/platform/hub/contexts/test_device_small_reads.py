"""ADR-1191: the small reads of a device run their statements on their own (`contexts.routes._device_read`,
`webhooks.routes._on_its_own`): no `BEGIN`, isolation level and `COMMIT` around them.

Each of these commands is a round trip that waits for the server and then for the hub's interpreter again, so under load
their number decides how long a call of a few milliseconds takes (V-PR2976, V-PR3023). Counted from the hub's own
figures (`agent_hub.http.timing.TIMINGS`) for a repeated read: the first one of a window also writes the read log's row,
in a transaction of its own."""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest

from agent_hub.http import timing
from agent_hub.webhooks.routes import _on_its_own
from tests.platform.hub.contexts import test_pr_links as pr_links
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_core_pull_task import (  # the fixtures by name, as pytest finds them here
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
)
from tests.platform.hub.monitor.test_monitor import _now, _on, _put, _run
from tests.platform.hub.monitorops.test_routes import _check_body, _operation, _put_check
from tests.platform.hub.operations.support import Ops

GATE = 2
"""The statements of the signature gate: the device's key and the nonce."""
COMMANDS = ("BEGIN", "SET TRANSACTION", "COMMIT", "ROLLBACK")


def repeated(client: Any, path: str, route: str, monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """The statements of a second read of `path`, by the start of their text."""
    first = client.get(path)
    assert first.status_code == 200, first.text
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    again = client.get(path)
    monkeypatch.undo()
    assert (again.status_code, again.json()) == (200, first.json())
    counted: Counter[str] = Counter()
    for entry in found.snapshot().statements:
        if route in entry.owner:
            counted[entry.shape.text[:70]] += entry.count
    return counted


def alone(counted: Counter[str], work: int) -> None:
    """The gate and `work` statements of the route, no command of a transaction among them."""
    assert not [text for text in counted if text.upper().startswith(COMMANDS)], counted
    assert sum(counted.values()) == GATE + work, counted


def test_the_reads_of_checkpoints_links_and_lists(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    task, session = checkpoints.outbox.session()
    sealed = checkpoints.saved(task, session)
    assert pr_links.post(checkpoints, session)[0] == 200
    piece = f"/v1/device/contexts/{sealed.object_id}"
    reads = {  # path: the route's name, its own statements with the device's view
        piece: ("/v1/device/contexts/{object}", 2),
        f"{piece}/chunks/0": ("/v1/device/contexts/{object}/chunks/{index}", 3),
        f"/v1/device/pr-links/{checkpoints.scene.wg}/1/{pr_links.TAG}": ("/v1/device/pr-links/{wg}/{epoch}/{tag}", 2),
        "/v1/device/core-repos": ("/v1/device/core-repos", 1),
        "/v1/device/fix-orders": ("/v1/device/fix-orders", 2),
    }
    for path, (route, work) in reads.items():
        alone(repeated(checkpoints.client(), path, route, monkeypatch), work)


def test_the_reads_of_a_monitor(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    now = _now(ops)
    task, session = _on(ops)
    operation = _operation(ops, session, "monitor.set_check")
    assert _put_check(ops, task, _check_body(operation, first=True)).status_code == 200
    assert _put(ops, task, {"interval_s": 60}).status_code == 200
    run = _run(ops, task, now)
    client, monitor = ops.fleet.client(ops.device), f"/v1/device/tasks/{task}/monitor"
    for path, route in ((f"{monitor}/check/1", "/monitor/check/"), (f"{monitor}/runs/{run}/sealed", "/monitor/runs/")):
        alone(repeated(client, path, route, monkeypatch), 3)


def test_the_read_of_the_webhook_feed(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    platform = ops.fleet.client(ops.fleet.platform_device()[0])
    alone(repeated(platform, "/v1/device/github-events?after=0", "/v1/device/github-events", monkeypatch), 1)


def test_a_connection_lost_in_the_statement_shows_its_own_error(ops: Ops) -> None:  # noqa: F811
    """`_on_its_own` sets nothing back on a closed connection, which would hide the statement's error, and the pool
    gives the next read a working one."""
    context = cast(Any, SimpleNamespace(pool=ops.hub.pool))

    def lost(connection: Any) -> None:
        connection.close()
        raise psycopg.OperationalError("the server closed the connection")

    with pytest.raises(psycopg.OperationalError, match="the server closed the connection"):
        _on_its_own(context, lost)
    assert _on_its_own(context, lambda connection: connection.execute("SELECT 1").fetchone()) == (1,)
