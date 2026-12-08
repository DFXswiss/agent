"""U-HUB-storage (cleanup and reclaim): the one-time cleanup of the stored checkpoints beside the running hub, one
object per transaction and measured, and giving the space back (HOT-37, ADR-111 section 1)."""

from __future__ import annotations

import io
import json
import os
import threading
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.cli import main
from agent_hub.clock import system_clock
from agent_hub.storage import cleanup, cli, reclaim
from agent_hub.storage.counts import Pruned
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.storage.support import DEVICE, Store


def backlog(store: Store) -> dict[str, Any]:
    """Stored backlog: checkpoints of a task beyond `keep`, checkpoints and logs of a task closed long ago and of one
    closed recently."""
    task = store.task()
    session = store.session(task)
    old = [store.checkpoint(session, size=100) for _ in range(3)]
    newest = store.checkpoint(session, size=100)
    long_ago, lately = store.session(store.task(closed_days=40)), store.session(store.task(closed_days=10))
    closed = store.checkpoint(long_ago, size=50)
    closed_log = store.checkpoint(long_ago, kind="log", size=60)
    recent = store.checkpoint(lately, size=20)
    recent_log = store.checkpoint(lately, kind="log", size=15)
    store.event(session, "session.output", size=30)
    ended = store.session()
    for _ in range(3):
        store.event(ended)
    store.execute(
        "UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE id = %s", store.now() - timedelta(days=1), ended
    )
    # receipts below the device's position (3) and older than an hour go; raw samples older than 7 h go
    store.execute("INSERT INTO hub.device_stream (device_id, last_origin_seq) VALUES (%s, 3)", DEVICE)
    for seq in (1, 2, 3):
        store.receipt(seq, timedelta(hours=2))
    for age in (timedelta(hours=8), timedelta(hours=9), timedelta(hours=1)):
        store.sample(age)
    # the rollup pass folded up to the raw retention's edge (ADR-477: the samples of a bucket not folded yet stay)
    store.execute("UPDATE hub.metric_rollup_cursor SET folded_through = %s", store.now() - timedelta(hours=7))
    return {
        "old": old,
        "newest": newest,
        "closed": closed,
        "closed_log": closed_log,
        "recent": recent,
        "recent_log": recent_log,
        "session": session,
        "ended": ended,
    }


PAUSES: list[float] = []


def run_of(store: Store, out: io.StringIO, **settings: Any) -> cleanup.Run:
    """A run on the test hub; its pauses are noted in `PAUSES` instead of slept."""
    PAUSES.clear()
    chosen = {"keep": 1, "closed_days": 30, "batch": 2, **settings}
    return cleanup.Run(store.hub.pool, store.now(), cleanup.Settings(**chosen), out, sleep=PAUSES.append)


def records(out: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_the_cleanup_applies_the_rules_once_and_reports_it(store: Store) -> None:
    found = backlog(store)
    out = io.StringIO()
    done = cleanup.cleanup(run_of(store, out), kinds=True)
    # superseded 3 x 100, the checkpoint (50) and the log (60) of the task closed 40 days ago
    assert done == {
        "contexts": Pruned(5, 410),
        "terminal": Pruned(3, 300),
        "receipts": Pruned(2, 0),
        "samples": Pruned(2, 0),
    }
    assert store.objects() == {found["newest"], found["recent"], found["recent_log"]}
    assert store.count("context_chunk") == 3
    assert store.seqs(found["ended"]) == []
    assert (store.count("outbox_receipt"), store.count("metric_sample")) == (1, 1)
    lines = records(out)
    assert (list(lines[0]), list(lines[-1])) == (["before"], ["after"])
    assert [line["phase"] for line in lines[1:-1]] == list(cleanup.DEFAULT_PHASES)
    assert (lines[1]["removed"], lines[1]["bytes"]) == (5, 410)
    assert lines[1]["seconds"] >= 0
    before, after = lines[0]["before"], lines[-1]["after"]
    assert before["kinds"]["session.output"] == [1, 30]
    assert before["kinds"]["session.terminal"] == [3, 300]
    assert "session.terminal" not in after["kinds"]
    assert set(before["tables"]) == set(after["tables"]) >= {"event", "context_chunk"}
    assert before["database"] > 0
    # gently: a pause after every batch - superseded 2 + 1, closed checkpoints 1, closed logs 1, and one after each
    # full batch of terminal events (3 at batch 2), receipts and samples
    assert PAUSES == [0.05] * 7
    # a second run finds nothing
    again = io.StringIO()
    assert cleanup.cleanup(run_of(store, again)) == dict.fromkeys(cleanup.DEFAULT_PHASES, Pruned())
    assert "kinds" not in records(again)[0]["before"]
    # an operator who must free space sooner gives a shorter retention for the run; it holds for checkpoints only
    shorter = run_of(store, io.StringIO(), closed_days=5, pause_ms=0)
    assert cleanup.cleanup(shorter, ("contexts",)) == {"contexts": Pruned(1, 20)}
    assert store.objects() == {found["newest"], found["recent_log"]}
    assert PAUSES == []
    # the logs follow their own days
    logs = run_of(store, io.StringIO(), log_closed_days=5, pause_ms=0)
    assert cleanup.cleanup(logs, ("contexts",)) == {"contexts": Pruned(1, 15)}
    assert store.objects() == {found["newest"]}
    assert cleanup.cleanup(run_of(store, io.StringIO()), ()) == {}


def environ(migrated_db: HubDatabase, **extra: str) -> dict[str, str]:
    return {**hub_environ(migrated_db), **extra}


def test_the_cleanup_command(store: Store, migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]) -> None:
    found = backlog(store)
    later = store.checkpoint(store.session(store.task(closed_days=3)), size=10)
    cli.CLOCK[0] = store.hub.clock
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(os, "environ", environ(migrated_db, AGENT_HUB_CONTEXT_KEEP="1"))
            argv = ["storage-cleanup", "--batch", "3", "--pause-ms", "0", "--phase", "contexts", "--closed-days", "5"]
            assert main(argv) == 0
            lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
            assert [line.get("phase") for line in lines] == [None, "contexts", None]
            # superseded 3, the checkpoints closed 40 and 10 days ago, the log closed 40 days ago (logs: 30 days)
            assert lines[1]["removed"] == 6
            assert store.objects() == {found["newest"], found["recent_log"], later}
            # without `--closed-days`: AGENT_HUB_CONTEXT_CLOSED_DAYS (0) and AGENT_HUB_LOG_CLOSED_DAYS
            patch.setattr(os, "environ", environ(migrated_db, AGENT_HUB_LOG_CLOSED_DAYS="5"))
            assert main(["storage-cleanup", "--pause-ms", "0", "--phase", "contexts"]) == 0
            assert json.loads(capsys.readouterr().out.splitlines()[1])["removed"] == 2
            assert store.objects() == {found["newest"]}
    finally:
        cli.CLOCK[0] = system_clock


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["storage-cleanup", "--batch", "0"], "from 1 to 100000"),
        (["storage-cleanup", "--pause-ms", "x"], "from 0 to 60000"),
        (["storage-cleanup", "--phase", "audit"], "invalid choice"),
        (["storage-cleanup", "--closed-days", "3651"], "from 0 to 3650"),
        (["storage-reclaim", "--lock-timeout-ms", "600001"], "from 1 to 600000"),
        (["storage-reclaim", "--table", "audit"], "invalid choice"),
    ],
)
def test_arguments_are_checked(argv: list[str], message: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    assert stopped.value.code == 2
    assert message in capsys.readouterr().err


def test_the_cleanup_command_refusals(migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "environ", environ(migrated_db, AGENT_HUB_CONTEXT_CLOSED_DAYS="3651"))
        assert main(["storage-cleanup"]) == cli.EXIT_CONFIG
        assert "AGENT_HUB_CONTEXT_CLOSED_DAYS" in capsys.readouterr().err
        patch.setattr(os, "environ", environ(migrated_db, AGENT_HUB_LOG_CLOSED_DAYS="0"))
        assert main(["storage-cleanup"]) == cli.EXIT_CONFIG
        assert "AGENT_HUB_LOG_CLOSED_DAYS" in capsys.readouterr().err
        unreachable = migrated_db.writer_url.replace(f":{migrated_db.port}/", ":1/")
        patch.setattr(os, "environ", {**environ(migrated_db), "AGENT_HUB_DATABASE": unreachable})
        patch.setattr(cli, "CONNECT_TIMEOUT_SECONDS", 0.5)
        assert main(["storage-cleanup"]) == cli.EXIT_UNAVAILABLE
        assert capsys.readouterr().err == "agent-hub: the hub database is not reachable\n"


def test_reclaim_gives_the_space_back(store: Store, migrated_db: HubDatabase) -> None:
    session = store.session()
    kept = store.checkpoint(session, size=4000)
    for _ in range(30):
        store.checkpoint(store.session(store.task(closed_days=40)), size=40_000)
    cleanup.cleanup(run_of(store, io.StringIO(), pause_ms=0))
    out = io.StringIO()
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as connection:
        assert reclaim.reclaim(connection, out) == 0
        assert reclaim.reclaim(connection, out, tables=("context_object",), full=False) == 0
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [line["table"] for line in lines] == [*reclaim.TABLES, "context_object"]
    chunks = lines[reclaim.TABLES.index("context_chunk")]
    assert chunks["after"] <= chunks["before"]
    assert lines[-1]["seconds"] >= 0
    assert store.objects() == {kept}  # the live rows stay


def test_reclaim_skips_a_busy_table(migrated_db: HubDatabase) -> None:
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with migrated_db.connect(migrated_db.owner_role) as connection, connection.transaction():
            connection.execute("LOCK TABLE hub.context_object IN ACCESS SHARE MODE")
            holding.set()
            release.wait(20)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert holding.wait(20)
        out = io.StringIO()
        with migrated_db.connect(migrated_db.owner_role, autocommit=True) as connection:
            skipped = reclaim.reclaim(connection, out, tables=("context_object", "context_chunk"), lock_timeout_ms=100)
        assert skipped == 1
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        assert lines[0] == {"table": "context_object", "skipped": "lock_timeout"}
        assert lines[1]["table"] == "context_chunk"
    finally:
        release.set()
        thread.join(20)


def test_the_reclaim_command(migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "environ", {})
        assert main(["storage-reclaim"]) == cli.EXIT_CONFIG
        assert "AGENT_HUB_OWNER_DATABASE" in capsys.readouterr().err
        unreachable = migrated_db.owner_url.replace(f":{migrated_db.port}/", ":1/")
        patch.setattr(os, "environ", {"AGENT_HUB_OWNER_DATABASE": unreachable})
        assert main(["storage-reclaim"]) == cli.EXIT_UNAVAILABLE
        assert capsys.readouterr().err == "agent-hub: the hub database is not reachable\n"
        patch.setattr(os, "environ", {"AGENT_HUB_OWNER_DATABASE": migrated_db.owner_url})
        assert main(["storage-reclaim", "--plain", "--table", "context_object"]) == 0
        assert json.loads(capsys.readouterr().out)["table"] == "context_object"
        holding, release = threading.Event(), threading.Event()

        def hold() -> None:
            with migrated_db.connect(migrated_db.owner_role) as connection, connection.transaction():
                connection.execute("LOCK TABLE hub.context_chunk IN ACCESS SHARE MODE")
                holding.set()
                release.wait(20)

        thread = threading.Thread(target=hold)
        thread.start()
        try:
            assert holding.wait(20)
            assert main(["storage-reclaim", "--table", "context_chunk", "--lock-timeout-ms", "100"]) == 1
        finally:
            release.set()
            thread.join(20)
