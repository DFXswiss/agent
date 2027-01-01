"""U-HUB-ops (cases): every writer of the operations page whose job an event wakes, against the one table of
08-monitoring.md section 8.5: what was stored, whether it ended, whether a report came, whether its wake was lost and
where the clock went. Each case says what the page shows and whether a lost event is logged, for a device, the backup,
the subscriptions, a registered source and the alerts, each with its own reads and its own job. The remaining writers
have no event: the hub and the database say what the pass itself is, the volume and the log store are only asked."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.health import backup, subscriptions
from agent_hub.health.backup import BackupState
from agent_hub.health.subscriptions import SubscriptionState, Waiting
from agent_hub.ops import ALERTS_JOB, COLLECT_JOB, SOURCES_JOB, jobs
from agent_hub.ops.store import GREEN, GREY, RED, YELLOW
from agent_hub.ops.told import tell
from agent_hub.ops.watch import SETTLES
from agent_hub.opssources import store as registered
from tests.platform.hub.alerts.test_alerts import VOLUME
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.ops.support import read
from tests.platform.hub.ops.test_ops_jobs import context_of, judged, lost, state
from tests.platform.hub.opssources.test_ops_sources import add

BACK = 20.0
ORG = "00000000-0000-0000-0000-000000000001"


@dataclass(frozen=True)
class Writer:
    """One writer: how a good or a bad report is stored without its event, what its event names, and how long a report
    counts. `silent` and `behind` are the colours without a new report after that time and with a clock set back."""

    report: Callable[[bool], None]
    run: Callable[[Any], int]
    told: tuple[str, ...]
    lines: Callable[[str], bool]
    seconds: float
    bad: str = RED
    silent: str = GREY
    behind: str = GREY
    good: str = GREEN


def _device(watch: Watch, _path: Path) -> Writer:
    own = watch.own.id

    def report(good: bool) -> None:
        if good:
            watch.desk.execute("UPDATE hub.device_presence SET last_heartbeat_at = %s", watch.now())
        else:
            watch.desk.offline(watch.own)

    seconds = watch.hub.config.device_online_seconds + 1
    # it reads the rows of now in every pass, so a clock that goes back changes nothing; its capacity is always low
    return Writer(
        report,
        jobs.collect_items,
        (COLLECT_JOB, own),
        lambda key: key == f"device:{own}",
        seconds,
        silent=RED,
        behind=YELLOW,
        good=YELLOW,
    )


def _backup(watch: Watch, path: Path) -> Writer:
    last = watch.now()

    def report(good: bool) -> None:
        now = watch.now()
        found = BackupState("ok" if good else "failed", (), last, None, None, read_from=now)
        backup.STATES.put(path, (now, found))

    return Writer(report, jobs.collect_items, (COLLECT_JOB, "backup"), lambda key: key == "backup", 60)


def _subscriptions(watch: Watch, _path: Path) -> Writer:
    def report(good: bool) -> None:
        waiting = () if good else (Waiting("login", "login", None),)
        subscriptions.STATES.put(ORG, SubscriptionState("ok" if good else "waiting", watch.now(), waiting))

    return Writer(
        report,
        jobs.collect_items,
        (COLLECT_JOB, "subscriptions"),
        lambda key: key == "subscriptions",
        subscriptions.CACHE_SECONDS,
        YELLOW,
    )


def _source(watch: Watch, _path: Path) -> Writer:
    source = add(admin(watch), "live-a", "live_tests")["id"]
    seen: list[datetime] = []

    def report(good: bool) -> None:
        seen.append(watch.now())
        word, colour = ("passed", GREEN) if good else ("failed", RED)
        result = registered.Result("live_tests", word, colour, {}, max(seen))  # the reporter's clock is its own
        with watch.hub.pool.connection() as connection, connection.transaction():
            assert registered.put(connection, UUID(source), result, watch.now())

    seconds = registered.STALE_AFTER["live_tests"].total_seconds()
    return Writer(report, jobs.store_sources, (SOURCES_JOB, source), lambda key: key == f"live_tests:{source}", seconds)


def _alerts(watch: Watch, _path: Path) -> Writer:
    def report(good: bool) -> None:
        judged(watch)
        if not good:
            state(watch, VOLUME, {}, "firing", 0)

    return Writer(report, jobs.store_alerts, (ALERTS_JOB,), lambda key: key.startswith("alert"), 150)


WRITERS = {
    "device": _device,
    "backup": _backup,
    "subscriptions": _subscriptions,
    "source": _source,
    "alerts": _alerts,
}
CASES: dict[str, tuple[tuple[str, ...], str, bool]] = {
    "1-nothing-new": (("run",), "good", False),
    "2-report": (("bad", "told", "run"), "bad", False),
    "3-report-lost": (("bad", "run"), "bad", True),
    "4-end": (("end", "run"), "silent", False),
    "5-end-and-the-same-again-lost": (("end", "good", "run"), "good", False),
    "6-end-and-report": (("end", "bad", "told", "run"), "bad", False),
    "7-end-and-report-lost": (("end", "bad", "run"), "bad", True),
    "8-back": (("back", "run"), "behind", False),
    "9-back-and-report": (("back", "bad", "told", "run"), "bad", False),
    "10-back-and-report-lost": (("back", "bad", "run"), "bad", True),
    "11-back-and-there-again": (("back", "run", "forth", "run"), "good", False),
    "12-report-lost-then-back-and-there-again": (("bad", "back", "run", "forth", "run"), "bad", True),
}
"""The rows of the table of section 8.5: the steps after a good report that is stored and settled, what the page shows
then and whether a lost event is logged."""


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("writer", WRITERS)
def test_every_writer_keeps_the_table(
    watch: Watch,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    writer: str,
    case: str,
) -> None:
    monkeypatch.setattr(backup, "STATES", backup.StateStore())
    monkeypatch.setattr(subscriptions, "STATES", subscriptions.StateStore())
    found = WRITERS[writer](watch, tmp_path)
    context = context_of(watch.hub, backup_status_dir=tmp_path, health_subscription_org=ORG)
    clock = watch.hub.clock

    def shown() -> str:
        """The worst colour of the lines of this writer."""
        colours = [line["colour"] for line in read(watch.hub)["items"] if found.lines(line["key"])]
        return next(colour for colour in (RED, YELLOW, GREY, GREEN) if colour in colours)

    for _ in range(2):
        found.report(True)
        found.run(context)
        clock.advance(SETTLES)
    found.report(True)
    found.run(context)
    clock.advance(1)
    assert (shown(), [key for key in lost(caplog) if found.lines(key)]) == (found.good, [])
    steps: dict[str, Callable[[], object]] = {
        "run": lambda: found.run(context),
        "good": lambda: found.report(True),
        "bad": lambda: found.report(False),
        "told": lambda: tell(*found.told),
        "end": lambda: clock.advance(found.seconds),
        "back": lambda: clock.advance(-BACK),
        "forth": lambda: clock.advance(BACK),
    }
    names, colour, is_lost = CASES[case]
    for name in names:
        steps[name]()
    assert shown() == {"good": found.good, "bad": found.bad, "silent": found.silent, "behind": found.behind}[colour]
    clock.advance(SETTLES)
    found.run(context)
    assert bool([key for key in lost(caplog) if found.lines(key)]) is is_lost


@pytest.mark.parametrize(
    ("event", "ends", "is_lost"),
    [("lost", False, True), ("came", False, False), ("lost", True, True), ("none", True, False)],
    ids=["13-unreadable-lost", "14-unreadable", "13-after-an-end", "4-the-end-alone"],
)
@pytest.mark.parametrize("writer", ["backup", "source"])
def test_a_fresh_report_that_nothing_is_known_is_no_passing_of_time(
    watch: Watch,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    writer: str,
    event: str,
    ends: bool,
    is_lost: bool,
) -> None:
    """The status file of a good backup becomes unreadable, or a source reports that it does not know: that is read
    now, so its event exists and a lost one is logged, as is the lost one of the good state after it. Only an unknown
    that no read stands behind, for the last one has ended, is the clock's doing."""
    monkeypatch.setattr(backup, "STATES", backup.StateStore())
    found = WRITERS[writer](watch, tmp_path)
    context = context_of(watch.hub, backup_status_dir=tmp_path)

    def unreadable() -> None:
        if writer == "backup":  # no status file is there: what `health.backup_state` stores of it
            backup.STATES.put(tmp_path, backup.compute(tmp_path, watch.hub.clock))
            return
        result = registered.Result("live_tests", "unknown", GREY, {}, watch.now())
        with watch.hub.pool.connection() as connection, connection.transaction():
            assert registered.put(connection, UUID(found.told[1]), result, watch.now())

    def logged() -> bool:
        """Whether a lost event of this writer is logged by the two passes of now and of after the grace period."""
        found.run(context)
        watch.hub.clock.advance(SETTLES)
        found.run(context)
        return bool([key for key in lost(caplog) if found.lines(key)])

    found.report(True)
    assert not logged()
    if ends:
        watch.hub.clock.advance(found.seconds)
    if event != "none":
        unreadable()
    if event == "came":
        tell(*found.told)
    assert logged() is is_lost
    [line] = [line for line in read(watch.hub)["items"] if found.lines(line["key"])]
    word = "outdated" if writer == "source" and event == "none" else "unknown"
    assert (line["state"], line["colour"]) == (word, GREY)
    if event == "came":
        found.report(True)
        assert logged()
