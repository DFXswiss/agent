"""U-RUN-goldens: the report of the device's golden images (`agent_runner.vm.golden_report`, outbox item `goldens`,
contracts/changes/VM-STAND.md): what it names, when it is sent, to which hub, and that every writer of `runner.golden`
wakes it."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner.store.pool import open_pool
from agent_runner.vm import capacity, golden_report, tasks

NOW = datetime(2027, 1, 2, 16, tzinfo=UTC)
BUILT = datetime(2027, 1, 2, 4, tzinfo=UTC)
TAKES = {"report_goldens": True}


def put(dsn: str, version: str, state: str = "ready") -> None:
    """A golden as `agent-runner image build` writes it: on a connection of its own, as another process does."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state,"
            " built_at) VALUES (%s, %s, '1', '1', 'sha256:0', %s, %s)"
            " ON CONFLICT (version) DO UPDATE SET state = excluded.state",
            (version, f"arp-golden-{version}", state, None if state == "building" else BUILT),
        )


class Sync:
    """The outbox of the daemon: what was enqueued and how often the pusher was woken."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.woken = 0
        self.pusher = SimpleNamespace(notify=self.notify)

    def notify(self) -> None:
        self.woken += 1

    async def enqueue(self, _conn: Any, kind: str, body: dict[str, Any]) -> None:
        assert kind == "goldens"
        self.sent.append(body)


def run(
    dsn: str, lima: Path, work: Callable[[golden_report.Report, Sync, dict[str, Any]], Awaitable[None]], **desired: Any
) -> None:
    async def body() -> None:
        sync = Sync()
        pool = await open_pool(dsn)
        try:
            await work(golden_report.Report(pool, str(lima), sync, lambda: desired, now=lambda: NOW), sync, desired)
        finally:
            await pool.close()

    asyncio.run(body())


def test_the_whole_set_is_reported_once_and_again_when_it_changed(
    store_dsn: str, lima_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sizes = {"arp-golden-g2": 3 * capacity.GIB + 5}
    monkeypatch.setattr(golden_report, "allocated_bytes", lambda path: sizes.get(path.name))
    put(store_dsn, "g1", "retired")
    put(store_dsn, "g2")
    put(store_dsn, "g3", "building")

    async def work(report: golden_report.Report, sync: Sync, _desired: dict[str, Any]) -> None:
        assert await report.step() == golden_report.PERIOD_S
        built = "2027-01-02T04:00:00.000Z"
        assert sync.sent == [
            {
                "at": "2027-01-02T16:00:00.000Z",
                "goldens": [
                    {"version": "g3", "state": "building", "built_at": None, "allocated_bytes": None},
                    {"version": "g1", "state": "retired", "built_at": built, "allocated_bytes": None},
                    {"version": "g2", "state": "ready", "built_at": built, "allocated_bytes": 3 * capacity.GIB + 5},
                ],
            }
        ]
        sizes["arp-golden-g2"] += 1000  # the same size in whole GiB: no new report
        await report.step()
        assert (len(sync.sent), sync.woken) == (1, 1)
        sizes["arp-golden-g2"] += capacity.GIB
        await report.step()
        assert len(sync.sent) == 2
        put(store_dsn, "g2", "retired")
        await report.step()
        assert [row["state"] for row in sync.sent[2]["goldens"]] == ["building", "retired", "retired"]
        assert sync.woken == 3

    run(store_dsn, lima_dir, work, **TAKES)


def test_an_older_hub_gets_no_report(store_dsn: str, lima_dir: Path) -> None:
    """It would refuse the whole push for a kind it does not know; the first state that takes it gets the whole set."""
    put(store_dsn, "g1")

    async def work(report: golden_report.Report, sync: Sync, desired: dict[str, Any]) -> None:
        assert await report.step() == golden_report.WAIT_S
        assert sync.sent == []
        desired.update(TAKES)
        await report.step()
        assert len(sync.sent) == 1
        desired.clear()  # the hub went back to an older release and came again: it may hold none
        await report.step()
        desired.update(TAKES)
        await report.step()
        assert len(sync.sent) == 2

    run(store_dsn, lima_dir, work)
    assert [golden_report.wanted(found) for found in (None, {}, {"report_goldens": 1}, TAKES)] == [
        False,
        False,
        False,
        True,
    ]


def test_a_write_of_another_process_wakes_the_report(store_dsn: str, lima_dir: Path) -> None:
    """Rule E-105: the trigger of `runner.golden` wakes the task, no period does (it is a minute)."""

    async def work(report: golden_report.Report, sync: Sync, _desired: dict[str, Any]) -> None:
        context = SimpleNamespace(
            dsn=store_dsn, stopping=asyncio.Event(), log=io.StringIO(), host=SimpleNamespace(sleep=asyncio.sleep)
        )
        task = asyncio.create_task(golden_report.run(context, report))

        async def reports(count: int) -> None:
            while len(sync.sent) < count:
                await asyncio.sleep(0.01)

        try:
            await asyncio.wait_for(reports(1), 10)
            assert sync.sent[0]["goldens"] == []
            for count, state in enumerate(("building", "ready", "retired"), start=2):
                await asyncio.to_thread(put, store_dsn, "g1", state)
                await asyncio.wait_for(reports(count), golden_report.PERIOD_S / 3)
                assert [row["state"] for row in sync.sent[-1]["goldens"]] == [state]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    run(store_dsn, lima_dir, work, **TAKES)


@pytest.mark.parametrize("container_host", [True, False])
def test_a_host_without_vms_or_enrolment_only_waits_for_the_stop(container_host: bool) -> None:
    async def body() -> None:
        context = SimpleNamespace(
            stopping=asyncio.Event(), config=SimpleNamespace(container_host=container_host), identity=None
        )
        context.stopping.set()
        await asyncio.wait_for(tasks.run_goldens(context), 1)

    asyncio.run(body())
