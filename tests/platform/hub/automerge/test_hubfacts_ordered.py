"""The facts a Ready the hub ordered waits for (`hubfacts._ORDERED`, ADR-2939): built by the job `pulls.ready`.

Red on the old state: a failed check took the draft out of what the job builds. DFXswiss/app#2723 was ordered out of
draft on 2027-01-02 with two clean reviews and a failed check; the next check event made its facts old, the rebuild was
left to the reader, and the Ready waited without a word until a person merged the pull request five minutes later."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.automerge import hubdecide, hubfacts
from agent_hub.crypto.ids import uuid7
from agent_hub.jobs import runner
from agent_hub.prflow import store
from agent_hub.pulls.told import TOLD
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge.test_hubfacts_lifecycle import HEAD, Scene, built
from tests.platform.hub.automerge.test_hubfacts_told import changed, fresh_memory, lane, told_scene
from tests.platform.hub.automerge.test_merge_inputs_lifecycle import FINISHED, _row
from tests.platform.hub.contexts.support import Checkpoints

__all__ = ["fresh_memory"]

KEY = "a" * 64
RED_DRAFT = {**FINISHED, "draft": True, "ci": "failure"}


def red_built() -> hubfacts.Built:
    return built({**built().facts, "draft": True, "checks": "failure"})


def order(scene: Scene, *, head: str = HEAD, mode: str = "hub", age: timedelta = timedelta(0)) -> None:
    """A Ready recorded for a head, `age` ago, that did not run yet."""
    scene.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, %s, %s, 'ready', %s, %s, '{\"origin\": \"auto_merge\"}', %s)",
        uuid7(),
        str(scene.repo.org_id),
        str(scene.repo.id),
        support.NUMBER,
        head,
        KEY,
        mode,
        scene.desk.hub.clock() - age,
    )


def ran(scene: Scene, outcome: str = "done") -> None:
    scene.desk.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
        uuid7(),
        str(scene.repo.org_id),
        KEY,
        outcome,
        scene.desk.hub.clock(),
    )


@pytest.fixture
def red(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> Scene:
    """A reviewed draft with a failed check whose kept facts say so, and a change after them."""
    scene = told_scene(checkpoints, monkeypatch)
    _row(scene, support.NUMBER, **RED_DRAFT)
    assert lane(scene, red_built()) == 1  # a head without facts
    changed(scene, title="Another title")
    return scene


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    found: list[str] = []

    def wake(job: str, *_args: Any) -> bool:
        found.append(job)
        return True

    monkeypatch.setattr(hubfacts, "wake", wake)
    return found


@pytest.mark.parametrize("told", [False, True], ids=["unnamed", "named-by-an-event"])
@pytest.mark.parametrize("scarce", [False, True], ids=["budget", "scarce"])
def test_the_facts_of_an_ordered_ready_are_built_at_once_also_with_a_failed_check(
    red: Scene, woken: list[str], *, told: bool, scarce: bool
) -> None:
    """The job builds them, also below its reserve, and the job that writes the Ready begins right after the build."""
    order(red)
    if told:
        TOLD.tell([(red.repo.id, support.NUMBER)])
    assert lane(red, red_built(), scarce=scarce) == 1
    assert woken.count(hubdecide.READY_JOB) == 1
    assert lane(red, scarce=scarce) == 0  # nothing changed since: the order alone asks for no build (E-93)


def read_pass(scene: Scene, *builds: Any) -> int:
    """One call of the reader's builder (`build_due`), the changes first."""
    scene.builds = list(builds)
    app: Any = scene.reader.app
    repos = {scene.repo.id: scene.repo.org_id}
    return asyncio.run(hubfacts.build_due(scene.context, app, repos, urgent=True))


def test_the_ready_begins_as_well_where_the_reader_kept_the_facts_first(red: Scene, woken: list[str]) -> None:
    """Review 2 of #5550: the job `pulls.ready` then finds nothing due, and the order waited for the timer."""
    order(red)
    assert read_pass(red, red_built()) == 1
    assert woken.count(hubdecide.READY_JOB) == 1
    assert lane(red) == 0


@pytest.mark.parametrize("builder", [lane, read_pass], ids=["pulls.ready", "reader"])
def test_an_order_recorded_while_the_facts_are_built_begins_after_them(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, woken: list[str], builder: Any
) -> None:
    """The build was taken before the order, whose own pass found the old facts: the kept ones begin the next pass."""
    scene = told_scene(checkpoints, monkeypatch)
    _row(scene, support.NUMBER, **RED_DRAFT)
    plain = hubfacts.build

    async def build(*args: Any, **named: Any) -> hubfacts.Built:
        order(scene)
        assert hubdecide.READY_JOB not in woken
        return await plain(*args, **named)

    monkeypatch.setattr(hubfacts, "build", build)
    assert builder(scene, red_built()) == 1
    assert woken.count(hubdecide.READY_JOB) == 1


@pytest.mark.parametrize("builder", [lane, read_pass], ids=["pulls.ready", "reader"])
@pytest.mark.parametrize("loop", ["none", "closed", "open"])
def test_a_ready_whose_event_no_loop_takes_is_logged_as_lost_with_its_pull_request(
    red: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, builder: Any, loop: str
) -> None:
    """KONZEPT E-105 point 6: the order then waits for the timer, which is never silent. The facts stay kept."""
    monkeypatch.delitem(runner._LOOPS, hubdecide.READY_JOB, raising=False)
    order(red)
    running = asyncio.new_event_loop()
    try:
        if loop != "none":
            monkeypatch.setitem(runner._LOOPS, hubdecide.READY_JOB, (running, asyncio.Event()))
        if loop == "closed":
            running.close()
        with caplog.at_level(logging.WARNING, logger="agent_hub.automerge"):
            assert builder(red, red_built()) == 1
    finally:
        running.close()
    lost = [record.getMessage() for record in caplog.records if record.getMessage().startswith("event lost: ")]
    name = f"{red.repo.full_name}#{support.NUMBER}"
    said = f"event lost: the kept facts of {name} began no pass of prflow.ready, an ordered Ready would wait for its"
    assert lost == ([] if loop == "open" else [f"{said} timer"])


@pytest.mark.parametrize("builder", [lane, read_pass], ids=["pulls.ready", "reader"])
def test_facts_that_were_not_kept_or_are_of_no_draft_begin_no_ready(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, woken: list[str], builder: Any
) -> None:
    monkeypatch.setattr("agent_hub.pulls.told.AGAIN_S", (60.0,))
    scene = told_scene(checkpoints, monkeypatch)
    _row(scene, support.NUMBER, **RED_DRAFT)
    order(scene)
    assert builder(scene, hubfacts.Moved()) == 1
    assert hubdecide.READY_JOB not in woken
    TOLD.clear()
    _row(scene, support.NUMBER, **FINISHED)
    changed(scene, title="Another title")
    assert builder(scene, built()) == 1
    assert hubdecide.READY_JOB not in woken


def test_a_failed_build_for_an_ordered_ready_is_tried_once_more(
    red: Scene, woken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also where the reviews of the row are no reason: a Review 1 that a new record took back."""
    monkeypatch.setattr("agent_hub.pulls.told.AGAIN_S", (0.0, 0.0))
    _row(red, support.NUMBER, review1_result="defects")
    order(red)
    assert lane(red, hubfacts.Moved(), red_built()) == 2
    assert hubdecide.READY_JOB in woken


@pytest.mark.parametrize(
    "case",
    ["no order", "another head", "another mode", "it ran", "it is stale", "too old"],
)
def test_without_a_ready_that_waits_a_red_draft_is_left_to_the_reader(red: Scene, woken: list[str], case: str) -> None:
    if case != "no order":
        order(
            red,
            head="e" * 40 if case == "another head" else HEAD,
            mode="shadow" if case == "another mode" else "hub",
            age=store.LIVE_WINDOW if case == "too old" else timedelta(0),
        )
    if case in {"it ran", "it is stale"}:
        ran(red, "done" if case == "it ran" else "stale")
    TOLD.tell([(red.repo.id, support.NUMBER)])
    assert lane(red) == 0
    assert hubdecide.READY_JOB not in woken


def test_an_order_lives_as_long_as_the_job_that_writes_it_says() -> None:
    assert timedelta(seconds=hubfacts.ORDERED_S) == store.LIVE_WINDOW


def test_the_probe_reads_the_indexes_of_the_order_and_of_its_run(red: Scene, owner: psycopg.Connection[Any]) -> None:
    """ADR-1191: never a scan of all orders, however many there are."""
    order(red)
    ran(red)
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, n, %s, 'ready', md5(n::text) || md5(n::text), 'hub', '{}', %s"
        " FROM generate_series(1001, 3000) n",
        (str(red.repo.org_id), str(red.repo.id), HEAD, red.desk.hub.clock()),
    )
    owner.execute("ANALYZE hub.core_pull_intent")
    with red.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        asked = {**hubfacts._params(red.desk.hub.clock()), "limit": hubfacts.PER_PASS}
        lines = [str(row[0]) for row in connection.execute(f"EXPLAIN {hubfacts._DUE}", asked).fetchall()]
    for table, index in ((" on core_pull_intent o", "core_pull_intent_pull"), (" on core_pull_intent_run x", "_run_")):
        probes = [at for at, line in enumerate(lines) if table in line]
        assert probes, lines
        for at in probes:
            assert index in lines[at], lines
            assert "Index Cond" in lines[at + 1], lines
