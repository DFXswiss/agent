"""U-HUB-contexts (timing, ADR-1191, ADR-608 "Bound"): a report of `POST /v1/device/pr-watch` that comes while the job
`contexts.pr_watch_untold` holds its link waits only for that link's transaction, also beside a pass over `LINKS` links
past the bound.

#1656 measured the report's `SELECT ... FROM hub.pr_link ... FOR KEY SHARE` at 2,994.9 ms: the pass held the rows of all
its links from its re-read to its one commit, so a report of the first link waited for the audits of all the others.
On `develop` 2c4f35f the report beside a pass over 401 links took 118.9 and 127.5 ms at the hub, its `FOR KEY SHARE`
106.9 and 116.8 ms. Each link is now a transaction of its own (`watch.untold_link`).

On `develop` 82805c81 (run 50408601991) the report beside such a pass took 121.9 ms: every pass after the first still
locked each of the 401 links `FOR UPDATE`, found it audited and committed - 403 durable commits per pass that wrote
nothing but row locks. The scan now leaves out the links it finds audited (`watch.untold_scan`), so those passes lock
no link at all.

In the first pass the report starts right after the pass re-read and locked the first link (`watch._reread`), and the
test checks that it waits for that lock (`_waits`); in the passes after it the report starts right after the scan, and
the test checks that the pass re-reads no link and the report waits for nothing. Each report is measured as ADR-1191
section 2 says, by the timer around the hub app's whole ASGI stack (`Timer`); each of the `RUNS` reports stays below
the maximum, and no statement of the hub passes the budget (`hub.statement`)."""

from __future__ import annotations

import logging
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.contexts import jobs
from agent_hub.contexts import watch as hub_watch
from agent_hub.crypto import context as crypto
from agent_hub.http import timing
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.contexts.support import WK, Checkpoints
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_links import sealed
from tests.platform.hub.contexts.test_pr_watch import item, report, scene
from tests.platform.hub.contexts.test_pr_watch_bound import _waits, later, online

pytestmark = [without_auto_fix, pytest.mark.timing]
LINKS = 400
"""Links of the scene's task past the bound besides its own (`scene`), reported in batches of `BATCH`."""
BATCH = 100
RUNS = 5


def test_a_report_beside_a_pass_over_many_links_waits_for_one_link(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)
    hub = checkpoints.outbox.hub
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(device_online_seconds=120))
    online(checkpoints)
    task, session = scene(checkpoints)
    key = crypto.pr_link_key(WK)
    tags = [crypto.pr_link_tag(key, "example-org/example-repo", 1000 + index) for index in range(LINKS)]
    for tag in tags:
        assert device_link(checkpoints, session, tag=tag, sealed=sealed(task, f"device:{session}", tag=tag))[0] == 200
    for start in range(0, LINKS, BATCH):
        assert report(checkpoints, *(item(tag=tag, reason="keeper") for tag in tags[start : start + BATCH]))[0] == 200
    later(checkpoints, hub_watch.BOUND_S)
    first = min(tags)
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    reread, scan = hub_watch._reread, hub_watch.untold_scan
    reports: list[threading.Thread] = []
    waited: list[bool] = []
    reread_links: list[str] = []
    scanned_links: list[int] = []

    def start_report() -> None:  # the device reports the first link, unchanged
        reporting = threading.Thread(target=lambda: report(checkpoints, item(tag=first, reason="keeper")))
        reporting.start()
        reports.append(reporting)
        waited.append(_waits(checkpoints, reporting))

    def reread_then_report(connection: Any, scanned: Any, **options: Any) -> Any:
        found = reread(connection, scanned, **options)
        reread_links.extend(link[2] for link in scanned)
        if [link[2] for link in scanned] == [first]:  # the link the pass holds now
            start_report()
        return found

    def scan_then_report(connection: Any, **options: Any) -> Any:
        links, tasks = scan(connection, **options)
        scanned_links.append(len(links))
        if reports:  # the passes after the first: the report comes right after the scan, beside the rest of the pass
            start_report()
        return links, tasks

    monkeypatch.setattr(hub_watch, "_reread", reread_then_report)
    monkeypatch.setattr(hub_watch, "untold_scan", scan_then_report)
    audited = []
    for _ in range(RUNS):
        audited.append(jobs.pr_watch_untold(context))
        for reporting in reports:
            reporting.join()
    assert audited[0] == LINKS + 1  # every link once, the scene's own one too
    assert audited[1:] == [0] * (RUNS - 1)
    # the passes after the first find every link audited in their scan: no link is re-read or locked (no write
    # transaction per link), so the report beside them has nothing to wait for
    assert scanned_links == [LINKS + 1] + [0] * (RUNS - 1)
    assert len(reread_links) == LINKS + 1
    assert waited == [True] + [False] * (RUNS - 1)  # the first report waited for the row the first pass held
    assert len(timer.seen) == RUNS
    print("ms max/p99/median POST /v1/device/pr-watch beside the pass", [round(v, 1) for v in figures(timer.seen)])
    assert [round(value * 1000, 1) for value in timer.seen if value >= BOUND_SECONDS] == []
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("hub.statement ")] == []
