"""Keeping in step with the upstream: the hub's signal, the reconciliation, and the maintenance."""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agent_gitmirror import schedule, store, ticket
from agent_gitmirror.git import Done, Git
from agent_gitmirror.metrics import Metrics
from agent_gitmirror.schedule import SIGNAL, Scheduler, due
from agent_gitmirror.store import Store
from tests.platform.gitmirror.conftest import Start
from tests.platform.gitmirror.kit import REPO, SIGNING_KEY, Upstream, git, objects, payload, settings, until

DAY = 86_400.0


def test_a_forced_update(upstream: Upstream, start: Start) -> None:
    first = upstream.create()
    old = upstream.branch("main", {"README.md": "old\n"}, first)
    bench = start()
    assert old in objects(bench.fetch([old]))
    new = upstream.branch("main", {"README.md": "new\n"}, first)
    bench.signal()
    assert bench.refs() == {"refs/heads/main": new}
    assert new in objects(bench.fetch([new]))
    # what the forced update left behind is still here, without another fetch
    git("gc", "-q", "--prune=now", cwd=upstream.path())
    assert old in objects(bench.fetch([old]))
    assert bench.synced("miss") == 0


def test_a_deleted_branch_and_the_head_of_a_pull_request_from_a_fork(upstream: Upstream, start: Start) -> None:
    first = upstream.create()
    upstream.branch("feature", {"a": "1"}, first)
    upstream.ref("refs/tags/v1", first)
    bench = start()
    assert set(bench.refs()) == {"refs/heads/main", "refs/heads/feature", "refs/tags/v1"}
    upstream.ref("refs/heads/feature", None)
    upstream.branch("feature/deeper", {"a": "2"}, first)  # only possible once `feature` is gone
    foreign = upstream.commit({"b": "from a fork"}, first)
    upstream.ref("refs/pull/7/head", foreign)
    upstream.ref("refs/pull/7/merge", foreign)
    bench.signal()
    assert set(bench.refs()) == {"refs/heads/main", "refs/heads/feature/deeper", "refs/tags/v1", "refs/pull/7/head"}
    assert foreign in objects(bench.fetch([foreign]))
    assert bench.synced("miss") == 0


def test_a_refused_signal(upstream: Upstream, start: Start) -> None:
    upstream.create()
    bench = start()
    valid = ticket.sign(SIGNING_KEY, payload(ticket.SYNC))
    foreign = ticket.sign(SIGNING_KEY, payload(ticket.SYNC, "acme/no"))
    named = json.dumps({"repo": REPO}).encode()
    cases: list[tuple[str | None, bytes, int, str]] = [
        (None, named, 401, "ticket_missing"),
        ("x.y", named, 401, "ticket_invalid"),
        (ticket.sign(SIGNING_KEY, payload()), named, 403, "ticket_repo"),
        (foreign, named, 403, "ticket_repo"),
        (foreign, b'{"repo":"acme/no"}', 404, "not_covered"),
        (valid, b"{", 400, "request_invalid"),
        (valid, b"[]", 400, "request_invalid"),
        (valid, b'{"repo":1}', 400, "request_invalid"),
        (valid, b'{"repo":"acme/widgets","more":1}', 400, "request_invalid"),
        (valid, b" " * 2000, 413, "too_large"),
    ]
    for signed, body, status, code in cases:
        answer = bench.post("/v1/sync", body, signed)
        assert (answer.status, answer.error) == (status, code)
    assert bench.synced("signal") == 0


def test_the_reconciliation_finds_a_change_without_a_signal(
    upstream: Upstream, start: Start, caplog: pytest.LogCaptureFixture
) -> None:
    """It is the safety net only: a change it finds is logged as a signal that was lost."""
    first = upstream.create()
    bench = start(fields={"reconcile_seconds": 1})
    until(lambda: bench.synced("reconcile"), "a reconciliation without a change")
    assert "no signal announced" not in caplog.text
    new = upstream.branch("main", {"README.md": "unannounced\n"}, first)
    until(lambda: bench.refs()["refs/heads/main"] == new, "the reconciliation")
    until(lambda: f"reconcile repo={REPO} found 1 changed refs no signal announced" in caplog.text, "the log line")
    assert bench.service.metrics.value("gitmirror_repo_disk_bytes", repo=REPO) > 0


def test_a_lost_directory_is_rebuilt(upstream: Upstream, start: Start) -> None:
    first = upstream.create()
    bench = start()
    shutil.rmtree(bench.service.store.path(REPO))
    assert bench.fetch([first]).error == "not_ready"
    bench.signal()
    assert first in objects(bench.fetch([first]))


@pytest.fixture
def made(tmp_path: Path, upstream: Upstream) -> Store:
    """A store without the threads of a service."""
    chosen = settings(tmp_path / "root", f"file://{upstream.root}")
    return Store(chosen, Git(chosen.root / ".run", chosen.transport), Metrics())


def test_the_locks_of_a_killed_child_are_removed(upstream: Upstream, made: Store) -> None:
    upstream.create()
    path = made.path(REPO)
    path.mkdir(parents=True)
    for name in ("packed-refs.lock", "refs/heads/main.lock", "objects/info/commit-graph.lock"):
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).touch()
    assert made.sync(REPO, "start")
    assert not list(path.rglob("*.lock"))


def test_a_failure_is_counted_and_never_raised(
    upstream: Upstream, made: Store, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert not made.sync(REPO, "start")  # the upstream has no such repository
    assert not made.maintain(REPO) or made.last_maintenance(REPO)
    monkeypatch.setattr(made.git, "run", lambda *_args, **_more: Done(None, b"", b""))
    assert not made.maintain(REPO)
    assert "step=pack-refs failed: time limit" in caplog.text
    (made.path(REPO) / "HEAD").unlink()
    assert not made.sync(REPO, "reconcile")
    assert "the repository cannot be created: time limit" in caplog.text
    made.git.stop()
    monkeypatch.undo()
    assert not made.maintain(REPO)
    assert made.metrics.value("gitmirror_sync_total", repo=REPO, trigger="start", result="failed") == 1
    with pytest.raises(ValueError, match="covered"):
        made.path("acme/../x")


def test_a_file_that_vanishes_while_the_size_is_taken(made: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    path = made.path(REPO)
    path.mkdir(parents=True)
    (path / "HEAD").write_text("x", "utf-8")
    monkeypatch.setattr(os, "walk", lambda _path: [(str(path), [], ["HEAD", "gone"])])
    made.measure(REPO)
    assert made.metrics.value("gitmirror_repo_disk_bytes", repo=REPO) > 0


def test_the_maintenance_beside_reads(upstream: Upstream, start: Start) -> None:
    """A repack with a bitmap while reads go on; a commit on no ref stays until `KEEP_DAYS` are over."""
    first = upstream.create()
    head = first
    for number in range(20):
        head = upstream.branch("main", {"README.md": f"{number}\n" * 500}, head)
    bench = start()
    loose = upstream.commit({"x": "loose"}, first)
    assert loose in objects(bench.fetch([loose]))
    ended = threading.Event()
    failures: list[object] = []

    def read() -> None:
        while not ended.is_set():
            if head not in objects(bench.fetch([head], depth=None)):
                failures.append("the head is missing")

    reader = threading.Thread(target=read)
    reader.start()
    try:
        assert all(bench.service.store.maintain(REPO) for _ in range(3))
    finally:
        ended.set()
        reader.join()
    assert failures == []
    path = bench.service.store.path(REPO)
    assert list(path.glob("objects/pack/*.bitmap"))
    assert (path / "objects/info/commit-graph").is_file()
    assert bench.service.store.last_maintenance(REPO)
    assert loose in objects(bench.fetch([loose]))
    # older than `KEEP_DAYS`: gone after the next maintenance
    past = datetime.now(UTC).timestamp() - 15 * DAY
    for file in path.glob("objects/pack/*"):
        os.utime(file, (past, past))
    for file in path.glob("objects/pack/*.mtimes"):
        file.unlink()
    assert bench.service.store.maintain(REPO)
    found = bench.service.store._kinds(REPO, [loose, head], time.monotonic() + store.READ_SECONDS)
    assert found == {loose: None, head: "commit"}


def test_when_the_maintenance_is_due() -> None:
    now = datetime(2027, 1, 10, 12, tzinfo=UTC).timestamp()
    three = datetime(2027, 1, 10, 3, tzinfo=UTC).timestamp()
    assert due(None, now, 3)
    assert due(three - 1, now, 3)
    assert not due(three, now, 3)
    assert not due(three, now, 13)  # yesterday's 13:00 is the newest one
    assert due(three - DAY, now, 13)


def test_the_maintenance_runs_by_itself(upstream: Upstream, made: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    """Once after the first fetch, not again the same day, and not at once after a failure."""
    upstream.create()
    calls: list[str] = []
    maintain = made.maintain

    def counted(repo: str) -> bool:
        calls.append(repo)
        return maintain(repo)

    monkeypatch.setattr(made, "maintain", counted)
    scheduler = Scheduler(made, look=0.02)
    scheduler.start()
    try:
        until(lambda: made.last_maintenance(REPO), "the maintenance")
        until(lambda: not scheduler._busy, "its end")
        time.sleep(0.2)  # some more looks, at which it is not due
        assert calls == [REPO]
        (made.path(REPO) / store.MAINTAINED).unlink()
        assert not scheduler._due(REPO)
        monkeypatch.setattr(schedule, "RETRY_SECONDS", 0.0)
        until(lambda: made.last_maintenance(REPO), "the next try")
    finally:
        scheduler.stop()
    assert calls == [REPO, REPO]


def test_signals_come_first_and_coalesce(tmp_path: Path) -> None:
    names = ("acme/a", "acme/b", "acme/c")
    chosen = settings(tmp_path / "root", f"file://{tmp_path}", REPOS=",".join(names))
    scheduler = Scheduler(Store(chosen, Git(tmp_path / "run", "file"), Metrics()))
    for name in names:
        scheduler.request(name, "reconcile")
    for _ in range(2):
        scheduler.request("acme/b", SIGNAL)
    scheduler.request("acme/b", "reconcile")
    assert scheduler._take() == ("acme/b", SIGNAL)
    for _ in range(5):
        scheduler.request("acme/b", SIGNAL)  # during its fetch: fetched again, but only afterwards, and once
    assert scheduler._take() == ("acme/a", "reconcile")
    assert scheduler._take() == ("acme/c", "reconcile")
    claimed: list[Any] = []
    waiting = [
        threading.Thread(target=lambda: claimed.append(scheduler._claim("acme/a"))),
        threading.Thread(target=lambda: claimed.append(scheduler._take())),
    ]
    for thread in waiting:
        thread.start()
    scheduler._release("acme/b")
    scheduler._release("acme/a")
    for thread in waiting:
        thread.join()
    assert sorted(claimed, key=str) == [("acme/b", SIGNAL), True]
    assert not scheduler._waiting  # nothing is left of the five
    scheduler._stop.set()
    assert scheduler._take() is None
    assert not scheduler._claim("acme/z")


def test_the_looks_at_the_objects_share_the_bound_of_a_missing_commit(
    upstream: Upstream, made: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 6 of Review 2 of #4717: a slow look at the objects takes its time from the one bound of the request. The
    look after the fetch gets what is left, and a look that used the bound up starts no fetch."""
    first = upstream.create()
    assert made.sync(REPO, "start")
    late = upstream.branch("main", {"README.md": "late\n"}, first)
    run, slow = made.git.run, 0.5
    given: list[float] = []

    def looked(args: Any, *, timeout: float, **more: Any) -> Done:
        if "cat-file" in args:
            given.append(timeout)
            time.sleep(slow)
        return run(args, timeout=timeout, **more)

    monkeypatch.setattr(made.git, "run", looked)
    assert made.settings.miss_fetch_seconds == 10
    assert made.ensure(REPO, [late]) == "fetched"
    before, after = given
    assert before <= 10  # not the 30 s of a look for itself
    assert after <= before - slow
    assert made.metrics.value("gitmirror_sync_total", repo=REPO, trigger="miss", result="ok") == 1

    latest = upstream.branch("main", {"README.md": "latest\n"}, late)
    made.settings = replace(made.settings, miss_fetch_seconds=1)
    given.clear()
    slow = 1.2
    assert made.ensure(REPO, [latest]) == "miss"
    assert len(given) == 1  # no look after a fetch, for there was none
    assert made.metrics.value("gitmirror_sync_total", repo=REPO, trigger="miss", result="failed") == 0


def test_a_look_after_the_fetch_that_runs_out_of_the_bound_is_a_miss_and_the_next_request_a_hit(
    upstream: Upstream, made: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reviews of #5173 and #5232: the fetch brought the commit but used the bound up, so the look after it starts no
    call at all. The request is a miss and the miss is remembered; the commit is here all the same, so the next request
    finds it without a fetch. No real timing decides: the fetch runs to its end, however long, and ends after the
    bound."""
    first = upstream.create()
    assert made.sync(REPO, "start")
    late = upstream.branch("main", {"README.md": "late\n"}, first)
    made.settings = replace(made.settings, miss_fetch_seconds=5)
    run = made.git.run
    looks: list[float] = []
    fetches: list[float] = []

    def ran(args: Any, *, timeout: float, **more: Any) -> Done:
        if "cat-file" in args:
            looks.append(timeout)
        if "fetch" not in args:
            return run(args, timeout=timeout, **more)
        fetches.append(timeout)
        begun = time.monotonic()
        done = run(args, timeout=store.FETCH_SECONDS, **more)  # it succeeds, and ends after the bound of the request
        time.sleep(max(timeout - (time.monotonic() - begun), 0) + 0.1)
        return done

    monkeypatch.setattr(made.git, "run", ran)
    assert made.ensure(REPO, [late]) == "miss"
    assert (len(looks), len(fetches)) == (1, 1)  # no look after the fetch: nothing was left of the bound
    assert made.metrics.value("gitmirror_sync_total", repo=REPO, trigger="miss", result="failed") == 1
    assert (REPO, late) in made._absent
    assert made.ensure(REPO, [late]) == "hit"  # the look finds it: the remembered miss only spares a fetch
    assert (len(looks), len(fetches)) == (2, 1)
    assert made.metrics.value("gitmirror_sync_total", repo=REPO, trigger="miss", result="failed") == 1
    assert made.metrics.value("gitmirror_sync_total", repo=REPO, trigger="miss", result="ok") == 0


def test_the_log_names_the_failure(upstream: Upstream, made: Store, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, "agent_gitmirror")
    assert not made.sync(REPO, "start")
    assert f"sync repo={REPO} trigger=start failed: exit 128: " in caplog.text
