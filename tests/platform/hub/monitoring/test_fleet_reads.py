"""U-HUB-fleet: what a read of the fleet runs and shows, on the small scene of `test_fleet.py`: each read runs the same
statements, several clients at once get the whole answer, and the read after a new sample shows it. The response time at
a large fleet is measured by `test_fleet_timing.py`, whose helpers this file uses."""

from __future__ import annotations

import queue
import threading
from dataclasses import replace
from typing import Any

import pytest

from agent_hub.platform import fleet_store
from tests.platform.hub.fleet_beat import built
from tests.platform.hub.monitoring import fleet_clients, test_fleet
from tests.platform.hub.monitoring import test_fleet_timing as fleet_timing
from tests.platform.hub.monitoring.support import Watch


def _counted(browser: Any) -> tuple[dict[str, Any], int]:
    """One read: its answer and the statements the route ran for it."""
    before = fleet_timing._statement_count()
    answer = fleet_timing._get(browser)
    return answer, fleet_timing._statement_count() - before


def test_every_read_runs_the_same_statements_and_shows_the_newest_samples(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    # as the served hub: the builder's task stays on the test client's event loop while the clients below read
    monkeypatch.setattr(fleet_store, "KEEP_SECONDS", fleet_timing.SERVED_KEEP)
    reader = test_fleet.admin(watch)
    browser, ids = reader.browser, test_fleet.scene(watch)
    built(browser)
    fleet_timing._get(browser)  # the first read also stores itself in the read log
    warm = [_counted(browser)[1] for _ in range(3)]
    assert warm[0] > 0
    assert warm == warm[:1] * 3
    # clients at once over a socket, each checking its requests and answers (`fleet_clients.run`), here on threads
    ready = [threading.Event() for _ in range(3)]
    start, results = threading.Event(), queue.Queue[fleet_clients.Report]()
    with fleet_timing.served(watch.hub.app) as url:
        spec = replace(fleet_timing._spec(watch.hub, reader, url), rounds=2)
        clients = [threading.Thread(target=fleet_clients.run, args=(spec, event, start, results)) for event in ready]
        for client in clients:
            client.start()
        for event in ready:
            assert event.wait(60), "a client did not get ready"
        start.set()  # every client waits for it, so all of them read at once
        reports = [results.get(timeout=60) for _ in clients]
        for client in clients:
            client.join(60)
    assert [(report.failure, len(report.seconds)) for report in reports] == [(None, 2)] * 3
    session = ids["session"]
    written = {
        ("device", watch.own.id): watch.sample("device", watch.own.id, watch.own, age=1),
        ("vm", ids["agent"]): watch.sample("vm", ids["agent"], watch.own, age=1),
        ("workvm", test_fleet.WVM): watch.sample("workvm", test_fleet.WVM, watch.own, age=1, session=session, cpus=4),
    }
    built(browser)
    answer, statements = _counted(browser)
    # the scene writes no sample of the desk's own two devices and of these two VMs
    desk = watch.desk.scene
    unsampled = {("device", desk.device.id), ("device", desk.other_device.id)}
    fleet_timing._shown(answer, written, unsampled | {("vm", ids["pool"]), ("vm", ids["foreign"])})
    assert statements == warm[0]  # the newest samples come with no statement more
