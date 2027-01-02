"""The life of the controller's check runs from their creation to their end (ADR-4550): the real controller and the real
client of the App (`AppGitHub`) against the GitHub double, so what stands on a head at GitHub is asserted, not what the
controller meant to write. The one rule of every test: no check run of the App stays `queued` or `in_progress` once
nobody works on it - whoever ended it, also across a restart of the controller, a lost answer or a refusal."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_doubles.ci.github import CiGitHub, Installation
from agent_hub.ghmirror import cireports
from agent_runner.ci import aggregate, github
from agent_runner.ci.check_runs import FILE, OLDER_END, Book, Creation, Place, Word, place_of
from agent_runner.ci.controller import RUN_ENDED, Controller
from agent_runner.ci.definition import STAMP, stamped
from agent_runner.ci.github import (
    AWAITED,
    REMOVED,
    REPLACED,
    AppGitHub,
    Commands,
    GitHubUnavailable,
    Order,
    Pull,
)
from agent_runner.ci.repos import Repository
from agent_runner.github import migration_numbers

from .kit import REPO, SHA, config, config_data
from .record import Record
from .test_again import DRAFT, SCHEDULE, ScheduleLink
from .test_controller import DEFINITION, NEW, FakeGitHub, FakeLink, _controller, _tick
from .test_starts_controller import OTHER, Hub, StartsLink, rerun

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
NOW = 1_800_000_000.0
RIGHTS = {"pull_requests": "write", "contents": "read", "statuses": "write", "checks": "write"}
UNIT, LINT, ALL = "agent/unit", "agent/lint", aggregate.CONTEXT
SETTLED_S, GIVEN_UP_S, LATE_S = (
    bound.total_seconds() for bound in (cireports.SETTLED, cireports.GIVEN_UP, cireports.LATE)
)
"""The hub's bounds: the controller holds none."""
IDENT = "01a2c799-91c2-7f6d-a505-a03c691cf5f3"


class RealReports(FakeGitHub):
    """`FakeGitHub` whose reports are the App's real calls."""

    def __init__(self, spool: Path, app: AppGitHub) -> None:
        super().__init__(spool)
        self.app = app

    async def status(self, repository: Repository, sha: str, **report: Any) -> None:
        await self.app.status(repository, sha, **report)


class Scene:
    """One controller after the other over one spool, one runner and one GitHub."""

    def __init__(self, tmp_path: Path, reports: str = "check_runs", **rights: str) -> None:
        self.tmp_path = tmp_path
        self.double = CiGitHub("Iv23-test", expires_at="2027-01-15T09:00:00Z")
        self.double.installations[11] = Installation({REPO}, rights or dict(RIGHTS))
        self.link: FakeLink = ScheduleLink(SCHEDULE)
        self.open = [Pull(7, SHA, "develop")]
        self.lost: list[str] = []
        """Methods of check runs, or `status`, whose next answer never arrives although GitHub did what was asked."""
        self.time = 100.0
        self.record = Record(self.double, lambda: NOW + self.time)
        self.start(reports)

    @property
    def book(self) -> Path:
        return self.tmp_path / "spool" / FILE

    def _answer(self, request: httpx.Request) -> httpx.Response:
        status, headers, body = self.double.handle(
            request.method, request.url.path, dict(request.headers), request.url.query.decode(), request.content
        )
        self.record.saw(request.method, request.url.path, request.content, status)
        if "/check-runs" in request.url.path and request.method in self.lost:
            self.lost.remove(request.method)
            raise httpx.ReadError("the connection broke")
        if "/statuses/" in request.url.path and "status" in self.lost:
            self.lost.remove("status")
            raise httpx.ReadError("the connection broke")
        return httpx.Response(status, headers=headers, content=body)

    def start(self, reports: str = "check_runs", **changes: Any) -> None:
        """A new process of the controller; `changes` of the repository's entry in its configuration."""
        entry = {**config_data()["repositories"][0], "reports": reports, **changes}
        control, _link, _github, clock, logs = _controller(self.tmp_path, repositories=[entry])

        async def sleep(_seconds: float) -> None:
            return None

        self.app = AppGitHub(
            config(),
            lambda: PEM,
            transport=httpx.MockTransport(self._answer),
            wall=lambda: NOW + self.time,
            sleep=sleep,
            runs=Book.at(self.book, logs.append),
            log=logs.append,
            failed=lambda call: control.metrics.github.update([call]),
            reports=self.record.read,
        )
        self.github = RealReports(self.tmp_path / "spool", self.app)
        self.github.open = self.open
        control.link, control.github, control.runs = self.link, self.github, self.app
        self.control: Controller = control
        self.clock, self.logs = clock, logs

    def tick(self, *, poll: bool = True, after: float = 10.0) -> None:
        self.time += after
        self.clock[0] = self.time
        self.github.open = self.open
        _tick(self.control, poll=poll)

    def poll(self) -> None:
        self.clock[0] = self.time
        asyncio.run(self.control.poll())

    def runs(self, name: str, sha: str = SHA) -> list[tuple[str, str]]:
        """Every check run of a name on a commit, oldest first: its phase or conclusion, and its text."""
        return [
            (run.get("conclusion") or run["status"], STAMP.sub("", run["output"]["summary"]))
            for _number, run in sorted(self.double.check_runs.items())
            if (run["name"], run["head_sha"]) == (name, sha)
        ]

    def unfinished(self) -> list[tuple[str, str, str]]:
        return [
            (run["head_sha"], run["name"], run["status"])
            for _number, run in sorted(self.double.check_runs.items())
            if run["status"] != "completed"
        ]

    def statuses(self, name: str, sha: str = SHA) -> list[str]:
        return [body["state"] for _repo, at, body in self.double.statuses if (at, body["context"]) == (sha, name)]

    def reads(self) -> list[str]:
        """What was read at GitHub of the check runs and statuses of a commit: nothing, ever (KONZEPT E-93)."""
        return [path for method, path in self.double.journal if method == "GET" and "/commits/" in path]

    def created(self) -> int:
        """How often the controller asked GitHub for a check run, whatever became of it."""
        return len([path for method, path in self.double.journal if method == "POST" and path.endswith("/check-runs")])

    def ends(self) -> int:
        """How often the controller asked GitHub to change a check run, whatever became of it."""
        return len([path for method, path in self.double.journal if method == "PATCH" and "/check-runs/" in path])

    def ticks(self, seconds: float) -> None:
        until = self.time + seconds
        while self.time < until:
            self.tick()

    def until_created(self) -> float:
        """Tick until the controller asks GitHub for another check run; the seconds that took."""
        since, before = self.time, self.created()
        while self.created() == before:
            assert self.time < since + 2 * GIVEN_UP_S
            self.tick()
        return self.time - since

    def unsure(self) -> set[bool]:
        """Whether the run of an earlier creation is looked for, over all names."""
        return {place.unsure is not None for place in self.app.runs.places.values()}

    def finish(self) -> None:
        """Both checks that run pass."""
        for check_id, result in list(self.link.results.items()):
            if result["state"] == "running":
                self.link.finish(check_id)


def test_a_head_shows_waiting_running_and_ended_with_the_texts_of_its_statuses(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.poll()
    assert scene.runs(UNIT) == [("queued", "queued")]
    assert scene.runs(ALL) == [("queued", aggregate.HELD)]
    scene.tick(poll=False)
    assert scene.runs(UNIT) == [("cancelled", REPLACED), ("in_progress", "running")]
    assert scene.runs(ALL) == [("cancelled", REPLACED), ("in_progress", "2 of 2 running")]
    scene.link.finish("ck-000000000001")
    scene.tick(poll=False)
    assert scene.runs(UNIT)[-1] == ("success", "passed in 2m05s: 3 passed, 0 failed")
    assert scene.runs(ALL)[-1] == ("in_progress", "1 of 2 running, 1 passed")
    scene.link.finish("ck-000000000002", "failed")
    scene.tick(poll=False)
    assert scene.runs(LINT)[-1] == ("failure", "failed in 2m05s: 3 passed, 0 failed")
    assert scene.runs(ALL)[-1] == ("failure", "1 of 2 not passed: lint (failed)")
    assert scene.unfinished() == []
    assert scene.double.statuses == []
    # the writes of a head with N checks, each ending on its own tick: 5 N + 3 (ADR-4550; as statuses 4 N + 2)
    assert len(scene.double.run_writes) == 5 * 2 + 3
    scene.tick()
    scene.tick()
    assert len(scene.double.run_writes) == 13  # nothing is written twice
    for _ in range(14):
        scene.tick()
    asked = len(scene.record.asked)
    scene.tick()
    assert len(scene.record.asked) == asked  # the head is known: the hub is asked no more
    assert scene.reads() == []


def test_a_check_run_again_after_runner_restarted_waits_and_runs_in_runs_of_its_own(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.tick()
    scene.link.finish("ck-000000000001", "error", reason="runner_restarted", duration_ms=0, summary=None)
    scene.link.finish("ck-000000000002")
    scene.tick(poll=False)
    assert scene.runs(UNIT)[-2:] == [("cancelled", REPLACED), ("queued", "retry 2/3 after runner_restarted")]
    # the aggregate has begun: between two checks it does not go back to waiting, which the hub reads as "not begun"
    assert scene.runs(ALL)[-1] == ("in_progress", "0 of 2 running, 1 queued, 1 passed")
    scene.tick(poll=False, after=400.0)
    assert scene.runs(UNIT)[-1] == ("in_progress", "running")
    scene.finish()
    scene.tick(poll=False)
    assert scene.runs(UNIT)[-1][0] == "success"
    assert scene.runs(ALL)[-1] == ("success", "2 of 2 passed")
    assert scene.unfinished() == []


def test_a_restart_during_the_wait_for_a_retry_keeps_the_run_that_waits(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.tick()
    scene.link.finish("ck-000000000001", "error", reason="runner_restarted", duration_ms=0, summary=None)
    scene.tick(poll=False)
    waiting = scene.runs(UNIT)
    assert waiting[-1] == ("queued", "retry 2/3 after runner_restarted")
    scene.start()
    scene.poll()
    assert scene.runs(UNIT) == waiting
    scene.tick(after=400.0)
    assert scene.runs(UNIT)[-1] == ("in_progress", "running")
    scene.finish()
    scene.tick()
    assert scene.unfinished() == []
    assert {scene.runs(name)[-1][0] for name in (UNIT, LINT, ALL)} == {"success"}


def _commands(scene: Scene, *orders: Order) -> None:
    """The commands of persons the controller reads from now on."""

    async def commands(_repository: Repository) -> Commands:
        return Commands(orders)

    scene.control.commands = commands


def _unit(scene: Scene, number: int = 7) -> str:
    """The ID of the check of `unit` that pull request `number` runs."""
    [run] = [run for run in scene.control.heads[(REPO, number)].runs if run.check.name == "unit"]
    return str(run.check_id)


@pytest.mark.parametrize(
    ("state", "reason", "shown"), [("failed", None, "failure"), ("error", "archive_missing", "cancelled")]
)
def test_a_new_start_of_an_ended_check_gets_a_run_of_its_own(
    tmp_path: Path, state: str, reason: str | None, shown: str
) -> None:
    """GitHub never moves a completed run back: the ended one keeps its result, and the new start is a newer run. A
    member's rerun starts a failed check again, a person's command one that ended in an error off the schedule."""
    scene = Scene(tmp_path)
    link = StartsLink(Hub())
    link.schedule = SCHEDULE
    scene.link = scene.control.link = link
    scene.tick()
    unit = _unit(scene)
    scene.finish()
    link.finish(unit, state, reason=reason)
    scene.tick()
    ended, before = scene.runs(UNIT), scene.runs(ALL)
    assert (ended[-1][0], before[-1][0], scene.unfinished()) == (shown, shown, [])
    if state == "failed":
        link.hub.starts[OTHER] = rerun(OTHER, checks=("unit",))
    else:
        _commands(scene, Order(2, 7, SHA, ("unit",), 2_000_100.0))
    for _ in range(4):
        scene.tick()
    assert scene.runs(UNIT)[: len(ended)] == ended
    assert scene.runs(ALL)[: len(before)] == before
    assert scene.runs(UNIT)[-1] == ("in_progress", "running")
    assert scene.runs(ALL)[-1][0] == "in_progress"
    scene.finish()
    scene.tick()
    assert scene.unfinished() == []
    assert {scene.runs(name)[-1][0] for name in (UNIT, ALL)} == {"success"}


def test_a_failure_github_did_not_take_ends_its_run_after_the_definition_changed(tmp_path: Path) -> None:
    """The `failure` of a draft's check waits (`Leftover`) once nothing follows the draft any more: no poll ends its run
    without that result meanwhile."""
    scene = Scene(tmp_path)
    scene.open = [DRAFT]
    _commands(scene, Order(1, 7, SHA, ("unit", "lint"), 2_000_000.0))
    scene.tick()
    scene.tick(poll=False)
    assert scene.runs(UNIT)[-1] == ("in_progress", "running")
    unit = _unit(scene)
    scene.finish()
    scene.link.finish(unit, "failed")
    scene.double.faults["check_run"] = [(500, {})] * 100
    scene.tick(poll=False)
    scene.github.files["develop"] = DEFINITION + b"\n"
    scene.poll()
    assert (REPO, 7) not in scene.control.heads
    assert (SHA, UNIT, "in_progress") in scene.unfinished()
    assert [item.state for item in scene.control.leftovers if item.context == UNIT] == ["failure"]
    scene.double.faults.clear()
    scene.tick()
    scene.tick()
    assert scene.runs(UNIT)[-1][0] == "failure"
    assert scene.control.leftovers == []
    assert scene.unfinished() == []


def test_a_waiting_failure_gives_way_to_the_success_of_another_pull_request(tmp_path: Path) -> None:
    """`unit` passed for pull request 8 and then failed for 7, a draft on the same commit; GitHub took no write, and the
    definition of 7 changes. The newest run says what 8 reports, and nothing of 7 stays unfinished."""
    scene = Scene(tmp_path)
    scene.github.files |= {"develop": DEFINITION, "main": DEFINITION}
    scene.open = [DRAFT, Pull(8, SHA, "main")]
    _commands(scene, Order(1, 7, SHA, ("unit",), 2_000_000.0))
    scene.tick()
    scene.tick(poll=False)
    for run in scene.control.heads[(REPO, 8)].runs:
        scene.link.finish(str(run.check_id))
    scene.tick(poll=False)
    assert scene.runs(UNIT)[-1][0] == "success"
    scene.link.finish(_unit(scene), "failed")
    scene.double.faults |= {key: [(500, {})] * 100 for key in ("check_run", "check_runs")}
    scene.tick(poll=False)
    scene.github.files["develop"] = DEFINITION + b"\n"
    scene.poll()
    assert [item for item in scene.control.leftovers if item.context == UNIT] == []
    scene.double.faults.clear()
    scene.open = [Pull(8, SHA, "main")]
    scene.tick()
    scene.tick()
    assert scene.control.leftovers == []
    assert scene.runs(UNIT)[-1][0] == "success"
    assert scene.unfinished() == []


@pytest.mark.parametrize("phase", ["queued", "running"])
def test_a_pull_request_that_closes_or_merges_leaves_no_unfinished_run(tmp_path: Path, phase: str) -> None:
    scene = Scene(tmp_path)
    if phase == "queued":
        scene.poll()
    else:
        scene.tick()
    assert len(scene.unfinished()) == 3
    scene.open = []
    scene.tick()
    assert scene.unfinished() == []
    assert {scene.runs(name)[-1] for name in (UNIT, LINT, ALL)} == {("cancelled", RUN_ENDED)}
    assert scene.app.runs.places == {}  # nothing left to do there: forgotten


def test_a_run_whose_end_github_did_not_take_is_ended_on_a_later_poll(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.tick()
    scene.open = []
    scene.double.faults["check_run"] = [(500, {})] * 100  # GitHub takes no end during the whole tick
    scene.tick()
    assert len(scene.unfinished()) == 3
    assert scene.control.metrics.github["check_run"]
    scene.double.faults.clear()
    scene.tick()
    assert scene.unfinished() == []


def test_the_runs_of_a_commit_github_no_longer_has_are_given_up(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.tick()
    scene.open = []
    scene.double.faults["check_run"] = [(404, {})] * 3
    scene.double.faults["check_runs"] = [(422, {})] * 3
    scene.tick()
    assert scene.app.open_runs(scene.control.config.repositories[0]) == []


def test_a_new_head_ends_the_runs_of_the_old_one(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.tick()
    scene.open = [Pull(7, NEW, "develop")]
    scene.tick()
    assert {scene.runs(name)[-1] for name in (UNIT, LINT, ALL)} == {("cancelled", aggregate.SUPERSEDED)}
    assert {sha for sha, _name, _phase in scene.unfinished()} == {NEW}
    scene.finish()
    scene.tick()
    assert scene.unfinished() == []


@pytest.mark.parametrize("phase", ["queued", "running", "ended"])
def test_a_restarted_controller_goes_on_with_its_own_runs(tmp_path: Path, phase: str) -> None:
    scene = Scene(tmp_path)
    if phase == "queued":
        scene.poll()
    else:
        scene.tick()
    if phase == "ended":
        scene.finish()
        scene.tick()
    known = len(scene.double.check_runs)
    scene.start()
    scene.poll()
    if phase != "ended":
        assert len(scene.double.check_runs) == known  # the same runs, no second one beside them
        assert len(scene.unfinished()) == 3
    for _ in range(3):
        scene.tick()
        scene.finish()
    scene.tick()
    assert scene.unfinished() == []
    assert {scene.runs(name)[-1][0] for name in (UNIT, LINT, ALL)} == {"success"}


def test_a_pull_request_that_closed_while_the_controller_was_down_is_tidied(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.tick()
    scene.open = []
    scene.start()
    scene.tick()
    assert scene.unfinished() == []


def test_a_last_word_a_restart_loses_still_ends_its_run(tmp_path: Path) -> None:
    """The last words of a superseded head are in memory only (`Controller.leftovers`); the book is not."""
    scene = Scene(tmp_path)
    scene.tick()
    scene.open = [Pull(7, NEW, "develop")]
    scene.double.faults["check_run"] = [(500, {})] * 6
    scene.poll()
    assert SHA in {sha for sha, _name, _phase in scene.unfinished()}
    scene.double.faults.clear()
    scene.start()
    scene.tick()
    assert {sha for sha, _name, _phase in scene.unfinished()} == {NEW}


def test_a_lost_book_ends_the_runs_it_knew(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.tick()
    scene.book.unlink()
    scene.start()
    scene.tick()
    assert len(scene.unfinished()) == 3  # the runs of this start alone
    assert scene.runs(UNIT)[-2:] == [("cancelled", REPLACED), ("in_progress", "running")]
    assert scene.reads() == []


def test_a_lost_book_ends_the_runs_the_record_names_later(tmp_path: Path) -> None:
    """The hub is a minute behind: it is asked again until nothing an earlier start wrote can be under way, also over
    another restart, and what this start ended itself meanwhile is not ended twice."""
    scene = Scene(tmp_path)
    scene.record.delay = 60.0
    scene.tick()
    scene.book.unlink()
    scene.start()
    scene.tick()
    assert len(scene.unfinished()) == 6  # nobody knows the runs of the start before yet
    scene.start()
    for _ in range(8):
        scene.tick()
    assert len(scene.unfinished()) == 3
    writes = len(scene.double.run_writes)
    for _ in range(12):
        scene.tick()
    assert len(scene.double.run_writes) == writes
    scene.finish()
    scene.tick()
    assert (scene.unfinished(), scene.reads()) == ([], [])
    assert {scene.runs(name)[-1][0] for name in (UNIT, LINT, ALL)} == {"success"}


def test_a_lost_book_ends_the_run_of_a_check_the_definition_no_longer_has(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.tick()
    scene.book.unlink()
    scene.github.files["develop"] = json.dumps(
        {"checks": [{"name": "unit", "kind": "light", "command": "true", "cpus": 4}]}
    ).encode()
    files = scene.github.files
    scene.start()
    scene.github.files = files
    scene.tick()
    scene.tick()
    assert scene.runs(LINT)[-1][0] in ("neutral", "cancelled")
    assert {name for _sha, name, _phase in scene.unfinished()} == {UNIT, ALL}


@pytest.mark.parametrize("restart", [False, True])
def test_a_creation_without_an_answer_is_looked_for_and_not_repeated(tmp_path: Path, restart: bool) -> None:
    scene = Scene(tmp_path)
    scene.lost = ["POST"] * 3  # GitHub made all three runs, and no answer arrived
    scene.poll()
    assert len(scene.double.check_runs) == 3
    if restart:
        scene.start()
    scene.poll()
    asyncio.run(scene.control._post(scene.control.heads[(REPO, 7)]))
    assert len(scene.double.check_runs) == 3
    scene.tick()
    scene.finish()
    scene.tick()
    assert (scene.unfinished(), scene.reads()) == ([], [])


@pytest.mark.parametrize("restart", [False, True])
def test_a_creation_is_awaited_while_the_hub_is_behind(tmp_path: Path, restart: bool) -> None:
    """GitHub made the runs, no answer came, and the hub learns of them a minute later: until then the controller asks
    again and creates nothing, so GitHub shows the runs as they were made."""
    scene = Scene(tmp_path)
    scene.record.delay = 60.0
    scene.lost = ["POST"] * 3
    scene.poll()
    if restart:
        scene.start()
    for _ in range(5):
        scene.tick()
        assert scene.runs(UNIT) == [("queued", "queued")]
        assert len(scene.double.check_runs) == 3
    for _ in range(3):
        scene.tick()
    assert scene.runs(UNIT) == [("cancelled", REPLACED), ("in_progress", "running")]
    scene.finish()
    scene.tick()
    assert (scene.unfinished(), scene.reads()) == ([], [])


def test_a_creation_that_never_arrived_is_sent_again_once_that_is_proven(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.double.faults["check_runs"] = [(502, {})] * 3
    scene.poll()
    assert SETTLED_S <= scene.until_created() <= SETTLED_S + 20
    scene.ticks(20)
    assert {name for _sha, name, _phase in scene.unfinished()} == {UNIT, LINT, ALL}
    assert (len(scene.double.check_runs), scene.unsure(), scene.reads()) == (3, {False}, [])
    assert "ci.check_run_given_up" not in scene.logs


@pytest.mark.parametrize("why", ["down", "old"])
def test_without_a_decision_of_the_hub_nothing_is_created_again(tmp_path: Path, why: str) -> None:
    """The hub does not answer, or is one from before it decided: the controller has no rule of its own to fall back to
    (KONZEPT E-76), however long that takes, and goes on as soon as the hub decides."""
    scene = Scene(tmp_path)
    setattr(scene.record, why, True)
    scene.lost = ["POST"] * 3
    scene.poll()
    scene.ticks(2 * GIVEN_UP_S)
    assert (scene.created(), len(scene.double.check_runs)) == (3, 3)
    setattr(scene.record, why, False)
    scene.ticks(20)
    assert scene.runs(UNIT) == [("cancelled", REPLACED), ("in_progress", "running")]
    scene.finish()
    scene.tick()
    assert (scene.unfinished(), scene.reads()) == ([], [])


@pytest.mark.parametrize("why", ["kept", "current"])
def test_while_the_record_proves_nothing_the_hub_grants_one_creation_after_the_bound(tmp_path: Path, why: str) -> None:
    """A repository the hub does not mirror, or a mirror that is not current. The first runs did arrive, so once the
    hub can tell again they are ended, and none of the App's runs stays unfinished."""
    scene = Scene(tmp_path)
    setattr(scene.record, why, False)
    scene.lost = ["POST"] * 3
    scene.record.lose = True
    scene.poll()
    since, scene.record.lose = scene.time, False
    assert GIVEN_UP_S <= scene.until_created() <= GIVEN_UP_S + 20
    scene.ticks(20)
    assert len(scene.double.check_runs) == 6
    assert scene.logs.count("ci.check_run_given_up") == 3
    scene.finish()
    scene.tick()
    assert scene.unfinished() == [(SHA, name, "queued") for name in (UNIT, LINT, ALL)]
    # the hub can tell again, and it learnt of the first runs late
    setattr(scene.record, why, True)
    late = [
        {"sha": SHA, "id": number, "name": scene.double.check_runs[number]["name"], "status": "queued"}
        for number in (1, 2, 3)
    ]
    scene.record.told = [*((NOW + since, {**fact, "conclusion": None}) for fact in late), *scene.record.told]
    scene.tick()
    assert scene.unfinished() == []
    scene.ticks(SETTLED_S + 20)
    assert scene.unsure() == {False}
    assert {scene.runs(name)[-1][0] for name in (UNIT, LINT, ALL)} == {"success"}
    assert (len(scene.double.check_runs), scene.reads()) == (6, [])


def test_a_given_up_run_is_looked_for_for_a_day_at_most(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.record.kept = False
    scene.double.faults["check_runs"] = [(502, {})] * 3
    scene.poll()
    scene.tick()
    scene.tick(after=GIVEN_UP_S)
    assert scene.unsure() == {True}
    scene.tick()
    scene.tick(after=LATE_S)
    assert scene.unsure() == {False}


def test_answers_lost_in_a_row_get_one_creation_without_a_proof(tmp_path: Path) -> None:
    """Every answer of GitHub is lost and nothing proves what became of the creations, over restarts of the controller:
    each report is granted once, for days. Red on the old states: every lost answer began the ten minutes anew, so
    another creation followed for as long as it went on; and after a day the controller forgot the creation and sent the
    same report again without a grant."""
    scene = Scene(tmp_path)
    scene.record.current = False
    scene.double.faults["check_runs"] = [(502, {})] * 100
    scene.poll()
    assert scene.created() == 3
    for _ in range(12):
        scene.ticks(GIVEN_UP_S / 3)
        scene.start()
    assert scene.created() == 6
    assert [reason for decision, reason in scene.record.decided if decision == "create"] == ["unproven"] * 3
    assert scene.record.decided[-1] == ("stop", None)
    scene.finish()
    scene.ticks(30)
    assert scene.created() == 9
    for _ in range(5):
        scene.tick(after=LATE_S / 2)
        scene.start()
        scene.ticks(30)
        # both checks wait again after the first of these restarts: "queued" is a report not granted before
        assert scene.created() == 12
    assert scene.record.decided[-1] == ("done", None)
    assert [reason for decision, reason in scene.record.decided if decision == "create"] == ["unproven"] * 9
    # one creation for each name, whatever it said, and each report granted once
    said = ("in_progress", "success", "queued")
    assert [tuple(row.unproven) for row in scene.record.rows.values()] == [said] * 3
    scene.double.faults.clear()
    scene.record.current = True
    scene.ticks(2 * SETTLED_S)
    scene.finish()
    scene.tick()
    assert [scene.runs(name) for name in (UNIT, LINT)] == [[("success", "passed in 2m05s: 3 passed, 0 failed")]] * 2
    assert (scene.runs(ALL), scene.unsure()) == ([("success", "2 of 2 passed")], {False})


def _reports(scene: Scene, state: str, text: str, error: str | None = None, *, name: str = UNIT) -> None:
    """The report of `unit`, with the kind of the error it ends with."""
    report = scene.app.status(scene.control.config.repositories[0], SHA, state=state, context=name, description=text)
    if error is None:
        asyncio.run(report)
        return
    with pytest.raises(GitHubUnavailable) as refused:
        asyncio.run(report)
    assert refused.value.kind == error


def _arrives(scene: Scene, number: int) -> None:
    """GitHub's delivery of the creation of a run reaches the hub only now."""
    run = scene.double.check_runs[number]
    fact = {"sha": SHA, "id": number, "name": run["name"], "status": run["status"], "conclusion": run.get("conclusion")}
    scene.record.told.append((NOW + scene.time, fact))


def _tidied(scene: Scene) -> None:
    scene.time += 10
    asyncio.run(scene.app.tidy_runs(scene.control.config.repositories[0], {SHA}))


def _twice_lost(scene: Scene, state: str, text: str, *, made: bool = True) -> None:
    """The answer to `queued` is lost, and the one to what the hub granted after it as well; no delivery came yet.
    `made`: GitHub carried out the second creation too."""
    scene.record.current, scene.record.lose = False, True
    scene.lost = ["POST"]
    _reports(scene, "pending", "queued", "unreachable")
    _reports(scene, "pending", "queued", AWAITED)
    scene.time += GIVEN_UP_S
    if made:
        scene.lost = ["POST"]
    else:
        scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, state, text, "unreachable" if made else "server_error")
    scene.record.lose = False
    scene.time += 10


@pytest.mark.parametrize(
    ("state", "text", "shown"), [("pending", "running", "in_progress"), ("success", "ok", "success")]
)
@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
def test_staggered_deliveries_of_two_lost_answers_make_no_third_run(
    tmp_path: Path, state: str, text: str, shown: str, order: tuple[int, int]
) -> None:
    """Red on the old state: when `queued` came alone, its run was taken up for the newest attempt, and the controller
    made the one that runs a second time."""
    scene = Scene(tmp_path)
    _twice_lost(scene, state, text)
    _arrives(scene, order[0])
    if order[0] == 1:
        _reports(scene, state, text, AWAITED)
        assert scene.record.decided[-1] == ("wait", None)
        assert scene.runs(UNIT) == [("queued", "queued"), (shown, text)]
    else:
        _reports(scene, state, text)
    _arrives(scene, order[1])
    scene.time += 10
    _reports(scene, state, text)
    _tidied(scene)
    assert (scene.created(), scene.runs(UNIT)) == (2, [("cancelled", REPLACED), (shown, text)])


def test_the_run_of_the_earlier_attempt_ends_once_the_newest_one_is_proven_missing(tmp_path: Path) -> None:
    """`queued` arrived alone, and the one that runs never reached GitHub: it is sent again, and nothing stays."""
    scene = Scene(tmp_path)
    _twice_lost(scene, "pending", "running", made=False)
    _arrives(scene, 1)
    scene.record.current = True
    _reports(scene, "pending", "running", AWAITED)
    scene.time += SETTLED_S
    _reports(scene, "pending", "running")
    assert scene.record.decided[-1] == ("create", "absent")
    assert (scene.created(), scene.runs(UNIT)) == (3, [("cancelled", REPLACED), ("in_progress", "running")])


def test_a_late_run_that_is_the_newest_of_its_name_says_the_result(tmp_path: Path) -> None:
    """The run that waited took the result while the one that runs was lost; that one is newer and turns up after all.
    Red on the old state: it was ended as `cancelled`, which then stood over the result for good."""
    scene = Scene(tmp_path)
    _reports(scene, "pending", "queued")
    scene.record.current, scene.record.lose = False, True
    scene.lost = ["POST"]
    _reports(scene, "pending", "running", "unreachable")
    _reports(scene, "pending", "running", AWAITED)
    scene.time += GIVEN_UP_S
    _reports(scene, "success", "passed")
    assert scene.runs(UNIT) == [("success", "passed"), ("in_progress", "running")]
    scene.record.lose = False
    _arrives(scene, 2)
    _tidied(scene)
    assert (scene.created(), scene.runs(UNIT)) == (2, [("success", "passed")] * 2)


def test_the_hub_hears_what_was_sent_and_not_what_it_would_be_now(tmp_path: Path) -> None:
    """Between two checks the aggregate runs on. GitHub lost its run, and the answer to the next one is lost: asked now,
    without a run, the same words would say `queued`, and the run would never be found."""
    scene = Scene(tmp_path)
    between = "0 of 2 running, 1 queued, 1 passed"
    _reports(scene, "pending", "1 of 2 running, 1 queued", name=ALL)
    scene.double.faults["check_run"] = [(404, {})]
    scene.lost = ["POST"]
    _reports(scene, "pending", between, "unreachable", name=ALL)
    scene.start()
    scene.time += 10
    _reports(scene, "pending", between, name=ALL)
    assert scene.record.decided[-1] == ("adopt", None)
    assert (scene.created(), scene.runs(ALL)[-1]) == (2, ("in_progress", between))


def test_nothing_is_created_beside_an_open_creation_without_the_word_of_the_hub(tmp_path: Path) -> None:
    """The unchanged report and a later phase, right after the day and beyond: the controller asks, and only `create`
    sends. Red on the old state: `done` cleared the creation, and a later phase after `stop` got one of its own by a
    rule of the controller."""
    scene = Scene(tmp_path)
    scene.record.current = False
    scene.double.faults["check_runs"] = [(502, {})] * 100
    _reports(scene, "pending", "queued", "server_error")
    _reports(scene, "pending", "queued", AWAITED)
    scene.time += GIVEN_UP_S
    _reports(scene, "pending", "queued", "server_error")
    for wait, decided in ((10, "wait"), (GIVEN_UP_S, "stop"), (LATE_S, "done"), (3 * LATE_S, "done")):
        scene.time += wait
        _reports(scene, "pending", "queued", AWAITED)
        assert (scene.created(), scene.record.decided[-1][0]) == (2, decided)
    scene.start()
    _reports(scene, "pending", "queued", AWAITED)
    assert scene.created() == 2
    scene.record.down = True
    scene.time += 20
    _reports(scene, "pending", "running", AWAITED)
    assert scene.created() == 2  # the hub did not say what the later phase does to the open creation
    scene.record.down = False
    scene.time += 20
    _reports(scene, "pending", "running", "server_error")
    assert (scene.created(), scene.record.decided[-1]) == (3, ("create", "unproven"))
    scene.time += 2 * LATE_S
    _reports(scene, "pending", "running", AWAITED)
    assert scene.created() == 3
    [row] = scene.record.rows.values()
    assert (row.attempts, row.unproven) == (3, ("queued", "in_progress"))


@pytest.mark.parametrize(("waits", "decided"), [(True, "wait"), (False, "stop")])
def test_a_creation_nothing_settles_is_forgotten_with_its_commit(tmp_path: Path, waits: bool, decided: str) -> None:
    """The commit has no pull request any more. With a run that waits (`waits`) that one is ended, and only the run of
    the lost creation is looked for; without one the creation keeps its place until the hub's day is over."""
    scene = Scene(tmp_path)
    scene.record.current = False
    if waits:
        scene.poll()
    scene.double.faults["check_runs"] = [(502, {})] * 100
    if not waits:
        scene.poll()
    scene.tick(poll=False)  # "running" is asked for and gets no answer
    scene.open = []
    for _ in range(4):
        scene.ticks(GIVEN_UP_S)
    created = scene.created()
    assert set(scene.record.decided[-3:]) == {(decided, None)}
    assert scene.app.runs.places != {}
    scene.tick(after=LATE_S)
    for _ in range(3):
        scene.tick()
    assert (scene.created(), scene.app.runs.places, scene.unfinished()) == (created, {}, [])


def test_an_older_file_goes_on_with_the_number_of_the_hub(tmp_path: Path) -> None:
    """The spool of before the second attempt is put back. Red on the old state: the hub answered the spent grant again,
    so the report was sent a third time."""
    scene = Scene(tmp_path)
    scene.record.current = False
    scene.double.faults["check_runs"] = [(502, {})] * 100
    _reports(scene, "pending", "queued", "server_error")
    before = scene.book.read_text(encoding="utf-8")
    _reports(scene, "pending", "queued", AWAITED)
    scene.time += GIVEN_UP_S
    _reports(scene, "pending", "queued", "server_error")
    scene.time += 10
    _reports(scene, "pending", "queued", AWAITED)
    scene.book.write_text(before, encoding="utf-8")
    scene.start()
    _reports(scene, "pending", "queued", AWAITED)
    scene.time += GIVEN_UP_S
    _reports(scene, "pending", "queued", AWAITED)
    assert scene.created() == 2
    [place] = scene.app.runs.places.values()
    assert place.asked is not None
    assert (place.asked.attempts, place.asked.sent) == (2, None)
    scene.record.current = True
    scene.double.faults.clear()
    scene.time += 10
    _reports(scene, "pending", "queued")  # the proof goes on from there
    assert (scene.created(), scene.runs(UNIT)) == (3, [("queued", "queued")])


@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.parametrize("why", ["served", "foreign"])
def test_the_hub_lets_the_report_go_out_as_a_status(tmp_path: Path, why: str, closed: bool) -> None:
    """The device does not serve the repository for the hub, or the file names another creation: waiting changes
    nothing, and the hub says so. Red on the first state: the controller waited on that commit for good."""
    scene = Scene(tmp_path)
    scene.double.faults["check_runs"] = [(502, {})] * 3
    scene.poll()
    setattr(scene.record, why, why == "foreign")
    scene.tick()
    scene.finish()
    scene.tick()
    assert (scene.created(), scene.double.check_runs) == (3, {})
    assert [scene.statuses(name)[-1] for name in (UNIT, LINT, ALL)] == ["success"] * 3
    assert f"ci.check_run_as_status context={UNIT} state=success" in scene.logs
    posted = len(scene.double.statuses)
    if closed:
        scene.open = []
    for _ in range(5):
        scene.tick()
    assert (scene.created(), len(scene.double.statuses)) == (3, posted)
    if closed:
        assert scene.app.runs.places == {}
        return
    setattr(scene.record, why, why == "served")  # the hub decides again
    scene.ticks(2 * SETTLED_S)
    assert [scene.runs(name)[-1][0] for name in (UNIT, LINT, ALL)] == ["success"] * 3


@pytest.mark.parametrize("why", ["served", "foreign"])
def test_the_run_that_waits_ends_with_the_result_beside_the_status(tmp_path: Path, why: str) -> None:
    """The check run `queued` stands at GitHub, the creation of the one that runs is lost, and the hub answers `status`:
    the waiting one says every phase and ends with the result. Red on the old state: it stayed `queued` for as long as
    the hub did not decide."""
    scene = Scene(tmp_path)
    scene.poll()
    scene.double.faults["check_runs"] = [(502, {})] * 3
    scene.tick(poll=False)
    setattr(scene.record, why, why == "foreign")
    scene.tick()
    assert scene.runs(UNIT) == [("in_progress", "running")]
    scene.finish()
    scene.tick()
    assert scene.unfinished() == []
    assert (scene.created(), len(scene.double.check_runs)) == (6, 3)
    for name in (UNIT, LINT, ALL):
        assert (scene.runs(name)[-1][0], scene.statuses(name)[-1]) == ("success", "success")
    writes = len(scene.double.run_writes)
    scene.ticks(30)
    assert len(scene.double.run_writes) == writes


def test_an_end_github_does_not_take_beside_the_status_is_sent_again(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.poll()
    scene.double.faults["check_runs"] = [(502, {})] * 3
    scene.tick(poll=False)
    scene.record.served = False
    scene.finish()
    scene.double.faults["check_run"] = [(500, {})] * 100
    scene.tick()
    assert [scene.statuses(name)[-1] for name in (UNIT, LINT, ALL)] == ["success"] * 3
    assert len(scene.unfinished()) == 3
    scene.double.faults.clear()
    scene.ticks(20)
    assert scene.unfinished() == []


def test_a_run_whose_answer_was_lost_ends_once_the_hub_decides_again(tmp_path: Path) -> None:
    """GitHub made the runs while the hub did not decide for the device: the result is a status meanwhile, and the runs
    end with it as soon as the hub names them."""
    scene = Scene(tmp_path)
    scene.lost = ["POST"] * 3
    scene.record.served = False
    scene.poll()
    scene.tick()
    scene.finish()
    scene.tick()
    assert [scene.statuses(name)[-1] for name in (UNIT, LINT, ALL)] == ["success"] * 3
    assert len(scene.unfinished()) == 3
    scene.record.served = True
    scene.ticks(20)
    assert (scene.unfinished(), len(scene.double.check_runs)) == ([], 3)
    assert {scene.runs(name)[-1][0] for name in (UNIT, LINT, ALL)} == {"success"}


@pytest.mark.parametrize("why", ["down", "old"])
def test_a_refusal_without_a_decision_turns_no_report_into_a_status(tmp_path: Path, why: str) -> None:
    """KONZEPT E-76: neither what the hub refuses nor what GitHub refuses is a rule for the device. It asks again."""
    scene = Scene(tmp_path, pull_requests="write", contents="read", statuses="write")
    setattr(scene.record, why, True)
    scene.tick()
    scene.ticks(60)
    assert (scene.double.statuses, scene.double.check_runs) == ([], {})
    setattr(scene.record, why, False)
    scene.ticks(20)
    assert scene.statuses(UNIT)[-1] == "pending"
    assert {"name": UNIT, "report": "in_progress"} in scene.record.without


def _asks(scene: Scene, state: str, text: str) -> None:
    """The report of `unit` while the hub's answer gets lost."""
    scene.record.unheard = 1
    _reports(scene, state, text, AWAITED)


def test_a_grant_for_one_report_is_never_used_for_another(tmp_path: Path) -> None:
    """The grant for `queued` is kept and its answer lost; by then the check passed. The grant goes over to `success`,
    and once that is sent there is none left. Red on the old state: `success` went out with the grant for `queued`, and
    a second time with one of its own."""
    scene = Scene(tmp_path)
    scene.record.current = False
    scene.double.faults["check_runs"] = [(502, {})] * 100
    _reports(scene, "pending", "queued", "server_error")
    _reports(scene, "pending", "queued", AWAITED)
    scene.time += GIVEN_UP_S
    _asks(scene, "pending", "queued")
    [row] = scene.record.rows.values()
    assert (row.granted, row.unproven) == (2, ("queued",))
    _reports(scene, "success", "passed", "server_error")  # at once: the answer lost was one for `queued`
    [row] = scene.record.rows.values()
    assert (scene.created(), row.unproven) == (2, ("success",))
    for _ in range(4):
        scene.time += GIVEN_UP_S
        _reports(scene, "success", "passed", AWAITED)
    [row] = scene.record.rows.values()
    assert (scene.created(), row.attempts, row.unproven) == (2, 2, ("success",))


def test_a_kept_answer_decides_nothing_for_another_report(tmp_path: Path) -> None:
    """The answer for `queued` is a few seconds old when the check passes: the hub is asked again before anything goes
    out."""
    scene = Scene(tmp_path)
    scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, "pending", "queued", "server_error")
    _reports(scene, "pending", "queued", AWAITED)
    asked = len(scene.record.asked)
    _reports(scene, "pending", "queued", AWAITED)
    assert len(scene.record.asked) == asked  # the same question within `ASK_S`
    scene.time += 1
    _reports(scene, "success", "passed", AWAITED)
    assert len(scene.record.asked) == asked + 1


@pytest.mark.parametrize("state", ["success", "failure"])
def test_an_older_file_takes_up_the_ended_run_of_the_newest_attempt(tmp_path: Path, state: str) -> None:
    """The spool of before the second attempt is put back, and that one did make the run with the result. The hub's
    number comes first, then its run, and nothing is created beside it. Red on the old state: the older file got the
    run at once, did not know what was sent, and sent the same result a second time."""
    scene = Scene(tmp_path)
    scene.record.current = False
    scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, state, "ended", "server_error")
    before = scene.book.read_text(encoding="utf-8")
    _reports(scene, state, "ended", AWAITED)
    scene.time += GIVEN_UP_S
    scene.lost = ["POST"]
    scene.record.delay = 30.0
    _reports(scene, state, "ended", "unreachable")
    scene.time += 10
    _reports(scene, state, "ended", AWAITED)
    scene.book.write_text(before, encoding="utf-8")
    scene.start()
    scene.time += 30
    _reports(scene, state, "ended", AWAITED)
    assert scene.record.decided[-1] == ("wait", None)
    _reports(scene, state, "ended")
    assert scene.record.decided[-1] == ("adopt", None)
    assert (scene.created(), scene.runs(UNIT)) == (2, [(state, "ended")])


def test_a_grant_whose_answer_is_lost_is_the_same_grant(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.record.current = False
    scene.double.faults["check_runs"] = [(502, {})] * 3
    scene.poll()
    scene.ticks(GIVEN_UP_S - 20)
    assert scene.created() == 3
    scene.record.unheard = 4  # the hub kept the grant, and its answer did not arrive
    scene.ticks(40)
    scene.start()
    scene.ticks(40)
    assert scene.created() == 6
    assert set(scene.record.decided) >= {("create", "unproven")}
    assert {row.granted for row in scene.record.rows.values()} == {2}


def test_a_creation_is_repeated_only_once_the_book_says_so(tmp_path: Path) -> None:
    """The hub counts by the attempts the controller names: one the book does not know would be sent twice after a
    restart."""
    scene = Scene(tmp_path)
    scene.double.faults["check_runs"] = [(502, {})] * 3
    scene.poll()
    folder = scene.app.runs.path
    scene.app.runs.path = tmp_path / "gone" / FILE
    scene.ticks(2 * SETTLED_S)
    assert (scene.created(), scene.double.check_runs) == (3, {})
    scene.app.runs.path = folder
    scene.ticks(20)
    assert (scene.created(), len(scene.double.check_runs)) == (6, 3)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("reports", ["check_runs", "both"])
def test_the_first_creation_waits_for_its_note_as_well(tmp_path: Path, reports: str, restart: bool) -> None:
    """The file cannot be written, and GitHub's answer would be lost. Red on the old state: the run was asked for all
    the same, and after the restart nobody knew of it, so it was made a second time."""
    scene = Scene(tmp_path, reports)
    folder = scene.app.runs.path
    scene.app.runs.path = tmp_path / "gone" / FILE
    scene.lost = ["POST"]
    _reports(scene, "pending", "queued", AWAITED if reports == "check_runs" else None)
    assert (scene.created(), scene.logs[-1]) == (0, "ci.check_runs_unwritable error=FileNotFoundError")
    scene.lost = []
    if restart:
        scene.start(reports)
    else:
        scene.app.runs.path = folder
    scene.time += 10
    _reports(scene, "pending", "queued")
    assert (scene.created(), scene.runs(UNIT)) == (1, [("queued", "queued")])


def test_a_run_that_stands_ends_also_while_the_book_cannot_be_written(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    _reports(scene, "pending", "running")
    scene.app.runs.path = tmp_path / "gone" / FILE
    _reports(scene, "success", "passed")
    assert scene.runs(UNIT) == [("success", "passed")]


def test_an_older_result_never_stands_for_the_one_that_was_sent(tmp_path: Path) -> None:
    """The book is lost, an earlier start had `unit` pass, and the creation of its failure gets no answer: the green run
    in the hub's record is not the one that was sent, so it settles nothing before the proof does. Red on the old
    state: the green run was taken up, and the failure was sent again at once although the first may have arrived."""
    scene = Scene(tmp_path)
    repository = scene.control.config.repositories[0]

    def report(state: str) -> None:
        asyncio.run(scene.app.status(repository, SHA, state=state, context=UNIT, description=state))

    report("success")
    scene.book.unlink()
    scene.start()
    scene.time += 30
    scene.double.faults["check_runs"] = [(502, {})]
    with pytest.raises(GitHubUnavailable):
        report("failure")
    scene.time += 20
    with pytest.raises(GitHubUnavailable):
        report("failure")  # the hub names the green one, younger than its `SKEW`: it is no failure
    assert scene.created() == 2
    scene.time += SETTLED_S
    report("failure")
    assert scene.runs(UNIT) == [("success", "success"), ("failure", "failure")]


def _stands(scene: Scene, conclusion: str | None, *, name: str = UNIT) -> None:
    """Another controller of the App made the newest check run of the name, and the hub's record names it."""
    number = max(scene.double.check_runs, default=0) + 1
    ended = {"status": "queued"} if conclusion is None else {"status": "completed", "conclusion": conclusion}
    output = {"title": name, "summary": "of another start"}
    scene.double.check_runs[number] = {"name": name, "head_sha": SHA, "repo": REPO, "output": output, **ended}
    _arrives(scene, number)


@pytest.mark.parametrize("name", [UNIT, ALL])
def test_an_unfinished_run_newer_than_the_adopted_one_takes_the_result(tmp_path: Path, name: str) -> None:
    """The run with the result is found again below a newer one that waits. Red on the old state: the newer one was
    ended as `cancelled`, which then stood over the result for good."""
    scene = Scene(tmp_path)
    scene.lost = ["POST"]
    _reports(scene, "success", "passed", "unreachable", name=name)
    _stands(scene, None, name=name)
    scene.time += 10
    _reports(scene, "success", "passed", name=name)
    _tidied(scene)
    assert scene.record.decided[-1] == ("adopt", None)
    assert (scene.created(), scene.runs(name)) == (1, [("success", "passed")] * 2)


def test_a_check_that_runs_stays_the_newest_over_a_run_that_waits(tmp_path: Path) -> None:
    """As before, and the check still runs: the newest run of the name says so. Red on the old state likewise."""
    scene = Scene(tmp_path)
    scene.lost = ["POST"]
    _reports(scene, "pending", "running", "unreachable")
    _stands(scene, None)
    scene.time += 10
    _reports(scene, "pending", "running")
    assert scene.record.decided[-1] == ("adopt", None)
    assert scene.runs(UNIT) == [("cancelled", REPLACED)] * 2 + [("in_progress", "running")]


def test_a_failure_never_stays_under_a_newer_success(tmp_path: Path) -> None:
    """Both results ended, and the one that was lost is the older one. Red on the old state: it was taken up, and the
    newest run of a check that failed stayed green."""
    scene = Scene(tmp_path)
    scene.lost = ["POST"]
    _reports(scene, "failure", "failed", "unreachable")
    _stands(scene, "success")
    scene.time += 10
    _reports(scene, "failure", "failed", AWAITED)
    scene.time += SETTLED_S
    _reports(scene, "failure", "failed")
    assert scene.record.decided[-1] == ("create", "absent")
    assert scene.created() == 2
    assert scene.runs(UNIT) == [("failure", "failed"), ("success", "of another start"), ("failure", "failed")]


@pytest.mark.parametrize("made", [True, False])
def test_a_failure_is_not_written_to_a_run_under_a_newer_success(tmp_path: Path, *, made: bool) -> None:
    """The check waits in one run, and the creation of the one that runs is lost, `made` at GitHub or not, before it
    fails: an unfinished run is there, but the newest one is somebody's success. Red on the old state: the failure went
    to the unfinished run, and the newest one stayed green."""
    scene = Scene(tmp_path)
    _reports(scene, "pending", "queued")
    if made:
        scene.lost = ["POST"]
    else:
        scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, "pending", "running", "unreachable" if made else "server_error")
    _stands(scene, "success")
    scene.time += 10
    _reports(scene, "failure", "failed", AWAITED)
    scene.time += SETTLED_S
    _reports(scene, "failure", "failed")
    _tidied(scene)
    ended = [("cancelled", REPLACED)] * (2 if made else 1)
    assert scene.runs(UNIT) == [*ended, ("success", "of another start"), ("failure", "failed")]


def test_a_last_report_without_room_in_the_book_becomes_a_check_run_later(tmp_path: Path) -> None:
    """In both forms and with a full book each report is a commit status once, and the last one becomes a check run
    when there is room. Red on the old state: the status counted as the whole report, so no check run ever came."""
    scene = Scene(tmp_path, "both")
    scene.app.runs.kept = 0
    scene.tick()
    scene.finish()
    scene.ticks(30)
    assert scene.double.check_runs == {}
    assert [scene.statuses(name)[-1] for name in (UNIT, LINT, ALL)] == ["success"] * 3
    posted = len(scene.double.statuses)
    scene.ticks(60)
    assert len(scene.double.statuses) == posted
    scene.app.runs.kept = 10
    scene.ticks(30)
    assert [[shown for shown, _text in scene.runs(name)] for name in (UNIT, LINT, ALL)] == [["success"]] * 3
    assert (len(scene.double.statuses), scene.app.roomless) == (posted, {})


def test_after_a_restart_a_report_without_room_still_becomes_a_check_run(tmp_path: Path) -> None:
    """The new process knows of no such report: it reports the head again, and with room that makes the check runs."""
    scene = Scene(tmp_path, "both")
    scene.app.runs.kept = 0
    scene.tick()
    scene.finish()
    scene.ticks(30)
    assert scene.double.check_runs == {}
    scene.start("both")
    scene.ticks(30)
    scene.finish()
    scene.ticks(30)
    assert [scene.runs(name)[-1][0] for name in (UNIT, LINT, ALL)] == ["success"] * 3
    assert scene.unfinished() == []


def _two_pulls(path: Path, results: list[tuple[int, str]], *, kept: int | None = None) -> Scene:
    """Two pull requests on one commit, reported in both forms: the check `unit` of each ends with its result, one after
    the other. `kept`: for how many names the book has room."""
    path.mkdir()
    scene = Scene(path, "both")
    if kept is not None:
        scene.app.runs.kept = kept
    scene.open = [Pull(7, SHA, "develop"), Pull(8, SHA, "develop")]
    scene.tick()
    units = {number: _unit(scene, number) for number, _result in results}
    for check_id in list(scene.link.results):
        if check_id not in units.values():
            scene.link.finish(check_id)
    for number, result in results:
        scene.link.finish(units[number], result)
        scene.tick()
    return scene


@pytest.mark.parametrize("numbers", [(7, 8), (8, 7)])
@pytest.mark.parametrize("states", [("passed", "failed"), ("failed", "passed")])
def test_without_room_the_last_result_of_two_pull_requests_on_a_commit_stays_the_last(
    tmp_path: Path, numbers: tuple[int, int], states: tuple[str, str]
) -> None:
    """Each report is one commit status, as with room, and the newest result stays the newest. Red on the old state: a
    status GitHub had taken counted as not posted, so both pull requests posted theirs again with every tick, and the
    older result could end over the newer one."""
    results = list(zip(numbers, states, strict=True))
    last = {"passed": "success", "failed": "failure"}[states[-1]]
    scene, roomy = _two_pulls(tmp_path / "full", results, kept=0), _two_pulls(tmp_path / "room", results)
    for _ in range(6):
        scene.tick()
        roomy.tick()
        for name in (UNIT, LINT, ALL):
            assert scene.statuses(name) == roomy.statuses(name)
    assert (scene.statuses(UNIT)[-2:], scene.double.check_runs) == ([roomy.statuses(UNIT)[-2], last], {})
    posted = len(scene.double.statuses)
    scene.app.runs.kept = 10
    scene.ticks(30)
    assert scene.runs(UNIT)[-1][0] == roomy.runs(UNIT)[-1][0] == last
    assert (len(scene.double.statuses), scene.app.roomless, scene.unfinished()) == (posted, {}, [])


@pytest.mark.parametrize("name", [UNIT, ALL])
def test_an_unfinished_run_the_record_names_over_the_result_takes_it(tmp_path: Path, name: str) -> None:
    """The commit's record is read once the result is written, and it names a newer run that waits. Red on the old
    state: that one was ended as `cancelled`, which then stood over the result for good."""
    scene = Scene(tmp_path)
    for reported in (UNIT, ALL):
        _reports(scene, "success", "passed", name=reported)
    _stands(scene, None, name=name)
    _tidied(scene)
    assert scene.runs(name) == [("success", "passed")] * 2
    writes = len(scene.double.run_writes)
    _tidied(scene)
    assert (len(scene.double.run_writes), scene.unfinished()) == (writes, [])


def test_a_check_that_runs_stays_the_newest_over_a_run_the_record_names(tmp_path: Path) -> None:
    """As before, and the check still runs. Red on the old state likewise."""
    scene = Scene(tmp_path)
    _reports(scene, "pending", "running")
    _stands(scene, None)
    _tidied(scene)
    assert scene.runs(UNIT) == [("cancelled", REPLACED)] * 2 + [("in_progress", "running")]


@pytest.mark.parametrize("old", [False, True])
def test_a_failure_goes_to_no_waiting_run_under_a_newer_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, old: bool
) -> None:
    """The creation of a success is lost and the check fails then. The record names a success that ended just now, a
    run that waits, and above both a success from long before. `old`: a hub from before its rule on newer runs still
    names the first one. Red on the old state: the failure went to the run that waits, and the newest one stayed
    green."""
    scene = Scene(tmp_path)
    for conclusion in ("success", None, "success"):
        _stands(scene, conclusion)
    scene.time += 600
    _arrives(scene, 1)
    scene.time += 1
    scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, "success", "passed", "server_error")
    scene.time += 10
    if old:
        monkeypatch.setattr(cireports, "decide", lambda *_asked: ("adopt", 1, None))
    else:
        _reports(scene, "failure", "failed", AWAITED)
        scene.time += SETTLED_S
    _reports(scene, "failure", "failed")
    _tidied(scene)
    other = ("success", "of another start")
    assert scene.runs(UNIT) == [other, ("cancelled", REPLACED), other, ("failure", "failed")]
    assert (scene.created(), scene.unfinished()) == (2, [])


def test_a_success_an_older_hub_names_under_a_newer_failure_is_reported_anew(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hub from before its rule on newer runs names the success that was lost, and the newest run failed: the report
    did not change, and the newest run has to say it all the same."""
    scene = Scene(tmp_path)
    for conclusion in ("success", "failure"):
        _stands(scene, conclusion)
    scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, "success", "passed", "server_error")
    scene.time += 10
    monkeypatch.setattr(cireports, "decide", lambda *_asked: ("adopt", 1, None))
    _reports(scene, "success", "passed")
    assert [shown for shown, _text in scene.runs(UNIT)] == ["success", "failure", "success"]


def test_a_waiting_run_under_a_newer_ended_one_gets_no_report_beside_a_status(tmp_path: Path) -> None:
    """The hub lets the report go out as a commit status. The run that waits is not the newest of its name, so it ends
    without a result instead of saying one nobody sees."""
    scene = Scene(tmp_path)
    for conclusion in (None, "success"):
        _stands(scene, conclusion)
    scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, "failure", "failed", "server_error")
    scene.time += 10
    scene.record.foreign = True
    _reports(scene, "failure", "failed")
    _tidied(scene)
    assert scene.runs(UNIT) == [("cancelled", REPLACED), ("success", "of another start")]
    assert (scene.statuses(UNIT), scene.created()) == (["failure"], 1)


RESULTS = {"success": "passed", "failure": "failed"}


@pytest.mark.parametrize(("saved", "newer"), [("success", "failure"), ("failure", "success")])
@pytest.mark.parametrize("made", ["made", "missing", "older hub"])
@pytest.mark.parametrize("reports", ["check_runs", "both"])
def test_a_resumed_book_repeats_no_result_over_the_one_of_another_controller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, saved: str, newer: str, *, made: str, reports: str
) -> None:
    """The answer to a result is lost, the controller stops, another one reports a different result, and the first one
    comes back with its old book. Without a report of its own it changes nothing; its next report counts. Red on the
    old states: the polls sent the saved result again, so it stood over the newer one, at last only beside statuses,
    where the book says that the check run is owed."""
    scene = Scene(tmp_path, reports)
    if made == "missing":
        scene.double.faults["check_runs"] = [(502, {})]
    else:
        scene.lost = ["POST"]
    _reports(scene, saved, RESULTS[saved], "server_error" if made == "missing" else "unreachable")
    scene.time += 90  # within a minute the clocks leave it open which one came first (`SKEW_S`)
    _stands(scene, newer)
    if made == "older hub":
        monkeypatch.setattr(cireports, "decide", lambda *_asked: ("adopt", 1, None))
    scene.start(reports)
    for _ in range(4):
        scene.time += SETTLED_S
        _tidied(scene)
    other, own = (newer, "of another start"), (saved, RESULTS[saved])
    first = [] if made == "missing" else [own]
    assert (scene.runs(UNIT), scene.created()) == ([*first, other], 1)
    assert [place.asked for place in scene.app.runs.places.values()] == [None]
    _reports(scene, saved, RESULTS[saved])
    _tidied(scene)
    assert (scene.runs(UNIT), scene.created()) == ([*first, other, own], 2)


def test_a_resumed_book_leaves_the_newer_result_the_record_names(tmp_path: Path) -> None:
    """As before, and the book knows the run of its own result: reading the commit's record writes nothing over the
    newer one either."""
    scene = Scene(tmp_path)
    _reports(scene, "success", "passed")
    scene.time += 30
    _stands(scene, "failure")
    scene.start()
    for _ in range(3):
        scene.time += SETTLED_S
        _tidied(scene)
    assert scene.runs(UNIT) == [("success", "passed"), ("failure", "of another start")]
    _reports(scene, "success", "passed")
    assert scene.runs(UNIT)[-1] == ("success", "passed")


@pytest.mark.parametrize("newer", ["failure", None, "nobody"])
def test_a_result_owed_before_a_stop_is_written_only_over_what_the_book_knew(tmp_path: Path, newer: str | None) -> None:
    """The record names a failure over the controller's success, so that one is owed a new run, and the controller stops
    before it writes it. Another one reports a `newer` result or begins anew meanwhile, or `nobody` does. Red on the
    old state: the first poll wrote the success over whatever stood there, without a look at the hub's record."""
    scene = Scene(tmp_path)
    _reports(scene, "success", "passed")
    _stands(scene, "failure")
    scene.time += 30
    asyncio.run(scene.app._read_commit(scene.control.config.repositories[0], SHA))
    assert scene.app.runs.save()
    assert [(place.owed, place.asked) for place in scene.app.runs.places.values()] == [(True, None)]
    if newer != "nobody":
        _stands(scene, newer)
    scene.start()
    before = scene.runs(UNIT)
    _tidied(scene)  # the record is not whole yet for what was written before the restart
    assert scene.created() == 1
    for _ in range(3):
        scene.time += SETTLED_S
        _tidied(scene)
    own, waited = ("success", "passed"), [*before[:-1], ("cancelled", REPLACED)]
    assert scene.runs(UNIT) == {"failure": before, None: waited, "nobody": [*before, own]}[newer]
    _reports(scene, "success", "passed")
    _tidied(scene)
    assert (scene.runs(UNIT)[-1], scene.created(), scene.unfinished()) == (own, 2, [])


@pytest.mark.parametrize("failed", [True, False])
@pytest.mark.parametrize(
    ("reports", "made"),
    [("check_runs", "known"), *((reports, made) for reports in ("check_runs", "both") for made in ("made", "missing"))],
)
def test_a_resumed_book_writes_no_result_into_the_waiting_run_of_another_controller(
    tmp_path: Path, reports: str, made: str, *, failed: bool
) -> None:
    """The book holds a success whose run is known, or whose creation got no answer. Another controller `failed` the
    check meanwhile or not, and its newest run waits. That one ends without a result, and the next report counts. Red
    on the old state: the saved success went into the run that waited, so the check was green."""
    scene = Scene(tmp_path, reports)
    if made == "missing":
        scene.double.faults["check_runs"] = [(502, {})]
    elif made == "made":
        scene.lost = ["POST"]
    error = {"known": None, "made": "unreachable", "missing": "server_error"}[made]
    _reports(scene, "success", "passed", error)
    scene.time += 30
    for conclusion in ("failure", None) if failed else (None,):
        _stands(scene, conclusion)
    scene.start(reports)
    for _ in range(4):
        scene.time += SETTLED_S
        _tidied(scene)
    own = ("success", "passed")
    stood = [own] * (made != "missing") + [("failure", "of another start")] * failed + [("cancelled", REPLACED)]
    assert (scene.runs(UNIT), scene.created()) == (stood, 1)
    _reports(scene, "success", "passed")
    _tidied(scene)
    assert (scene.runs(UNIT), scene.created(), scene.unfinished()) == ([*stood, own], 2, [])


def test_a_resumed_book_still_sends_a_result_nobody_reported_after(tmp_path: Path) -> None:
    """The creation was lost and made nothing, and what the record names is from before it: a restart sends it again
    once it is proven missing, also without a new report."""
    scene = Scene(tmp_path)
    _stands(scene, "success")
    scene.time += 30
    scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, "failure", "failed", "server_error")
    scene.start()
    for _ in range(2):
        scene.time += SETTLED_S
        _tidied(scene)
    assert scene.runs(UNIT) == [("success", "of another start"), ("failure", "failed")]


@pytest.mark.parametrize(("first", "second"), [("success", "failure"), ("failure", "success")])
def test_a_status_without_an_answer_drops_the_older_report_without_room(
    tmp_path: Path, first: str, second: str
) -> None:
    """The book is full and a result waits for room. GitHub takes the status of a newer one, whose answer is lost, and
    then there is room. Red on the old state: the older result became the newest check run."""
    scene = Scene(tmp_path, "both")
    scene.app.runs.kept = 0
    _reports(scene, first, RESULTS[first])
    scene.lost = ["status"]
    _reports(scene, second, RESULTS[second], "unreachable")
    assert scene.statuses(UNIT) == [first, second]
    scene.app.runs.kept = 10
    _tidied(scene)
    assert (scene.runs(UNIT), scene.app.roomless) == ([], {})
    _reports(scene, second, RESULTS[second])  # not posted as far as the controller knows, so it makes it again
    _tidied(scene)
    assert scene.runs(UNIT) == [(second, RESULTS[second])]
    assert scene.statuses(UNIT) == [first, second, second]


@pytest.mark.parametrize("state", ["failure", "pending"])
@pytest.mark.parametrize("waits", [True, False])
def test_a_newer_ended_run_the_record_names_gives_way_to_the_last_report(
    tmp_path: Path, state: str, *, waits: bool
) -> None:
    """The commit's record is read once the last report is written, and it names a newer success of another start, with
    a run that waits between the two or without one. Red on the old state: the run that waits got the report, or
    nothing did, and the newest one stayed green."""
    scene = Scene(tmp_path)
    _reports(scene, state, "running" if state == "pending" else "failed")
    if waits:
        _stands(scene, None)
    _stands(scene, "success")
    scene.time += SETTLED_S
    _tidied(scene)
    said = ("in_progress", "running") if state == "pending" else ("failure", "failed")
    first = ("cancelled", REPLACED) if state == "pending" else said
    between = [("cancelled", REPLACED)] if waits else []
    assert scene.runs(UNIT) == [first, *between, ("success", "of another start"), said]
    assert len(scene.app.runs.standing) == 1
    writes = len(scene.double.run_writes)
    for _ in range(3):
        _tidied(scene)
    assert len(scene.double.run_writes) == writes


def test_a_late_success_of_a_given_up_creation_never_stays_over_the_failure(tmp_path: Path) -> None:
    """The commit's record was read long ago. The creation of a success gets no answer, the check fails again, and the
    run of that success turns up after the hub had let the search go. Red on the old state: only an unfinished one was
    taken up then, so the newest run of a check that failed stayed green."""
    scene = Scene(tmp_path)
    _reports(scene, "failure", "failed")
    scene.time += SETTLED_S
    _tidied(scene)
    assert len(scene.app.runs.standing) == 1
    scene.record.current = False
    scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, "success", "passed", "server_error")
    scene.time += 10
    _reports(scene, "failure", "failed", AWAITED)
    scene.time += GIVEN_UP_S
    _reports(scene, "failure", "failed")
    assert (scene.runs(UNIT), scene.unsure()) == ([("failure", "failed")], {True})
    _stands(scene, "success")
    for _ in range(3):
        _tidied(scene)
    assert scene.runs(UNIT) == [("failure", "failed"), ("success", "of another start"), ("failure", "failed")]


def test_a_newer_ended_run_with_the_same_result_stands(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    _reports(scene, "success", "passed")
    _stands(scene, "success")
    for _ in range(3):
        _tidied(scene)
    assert scene.created() == 1


def test_a_result_over_a_newer_ended_run_outlives_an_unanswered_creation(tmp_path: Path) -> None:
    """Its creation gets no answer: the hub decides on it as on every other one, also after a restart, and there is no
    second one without its word (E-76)."""
    scene = Scene(tmp_path)
    _reports(scene, "failure", "failed")
    _stands(scene, "success")
    scene.double.faults["check_runs"] = [(502, {})]
    _tidied(scene)
    assert scene.created() == 2
    scene.start()
    _tidied(scene)
    assert (scene.created(), scene.record.decided[-1]) == (2, ("wait", None))
    scene.time += SETTLED_S
    _tidied(scene)
    assert (scene.created(), scene.record.decided[-1]) == (3, ("create", "absent"))
    assert scene.runs(UNIT)[-1] == ("failure", "failed")


@pytest.mark.parametrize("lost", ["made", "missing", "refused"])
def test_a_creation_that_fails_once_there_is_room_is_made_up_for(tmp_path: Path, lost: str) -> None:
    """The book has room again, and the first creation gets no answer, `made` at GitHub or not, or is `refused` as
    faulty: the place the name has now goes on with it, without a second check run or commit status."""
    scene = Scene(tmp_path, "both")
    scene.app.runs.kept = 0
    for name in (UNIT, LINT):
        _reports(scene, "success", "passed", name=name)
    scene.app.runs.kept = 10
    if lost == "made":
        scene.lost = ["POST"]
    else:
        scene.double.faults["check_runs"] = [(502 if lost == "missing" else 422, {})]
    _tidied(scene)
    assert [name for _repo, _sha, name in scene.app.roomless] == [LINT]
    assert (scene.created(), list(scene.app.runs.places)) == (1, [(REPO, SHA, UNIT)])
    _tidied(scene)
    assert (scene.app.roomless, scene.runs(LINT)) == ({}, [("success", "passed")])
    scene.time += SETTLED_S
    for _ in range(3):
        _tidied(scene)
    assert [scene.runs(name) for name in (UNIT, LINT)] == [[("success", "passed")]] * 2
    assert scene.created() == (2 if lost == "made" else 3)
    assert [scene.statuses(name) for name in (UNIT, LINT)] == [["success"]] * 2


def test_the_reports_without_room_are_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The oldest one is forgotten first, its commit status stands, and all go with their commit."""
    monkeypatch.setattr(github, "ROOMLESS_MAX", 2)
    scene = Scene(tmp_path, "both")
    scene.app.runs.kept = 0
    for name in (UNIT, LINT, ALL, LINT, ALL, UNIT):
        _reports(scene, "success", "passed", name=name)
    assert [len(scene.statuses(name)) for name in (UNIT, LINT, ALL)] == [2, 2, 2]
    assert [name for _repo, _sha, name in scene.app.roomless] == [ALL, UNIT]
    _reports(scene, "failure", "failed")
    assert scene.statuses(UNIT) == ["success", "success", "failure"]
    _tidied(scene)
    assert [(name, word.state) for (*_commit, name), word in scene.app.roomless.items()] == [
        (ALL, "success"),
        (UNIT, "failure"),
    ]
    asyncio.run(scene.app.tidy_runs(scene.control.config.repositories[0], set()))
    assert scene.app.roomless == {}


def test_no_creation_goes_out_before_the_name_of_its_note_is_on_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The directory of the file cannot be synced, so a power cut could bring the file of before back. Red on the old
    state: nobody synced it, and the creation went out."""
    scene = Scene(tmp_path)
    fsync = os.fsync

    def fails(descriptor: int) -> None:
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError
        fsync(descriptor)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fails)
        _reports(scene, "pending", "queued", AWAITED)
    assert (scene.created(), scene.logs[-1]) == (0, "ci.check_runs_unwritable error=OSError")
    assert [path.name for path in scene.book.parent.glob(f".{FILE}.*")] == []
    scene.time += 10
    _reports(scene, "pending", "queued")
    assert (scene.created(), scene.runs(UNIT)) == (1, [("queued", "queued")])


def test_a_report_in_both_forms_is_not_repeated_while_the_hub_is_awaited(tmp_path: Path) -> None:
    scene = Scene(tmp_path, reports="both")
    scene.record.delay = 60.0
    scene.lost = ["POST"] * 3
    scene.poll()
    for _ in range(8):
        scene.tick()
    assert scene.statuses(UNIT) == ["pending"] * 2  # queued and running
    assert scene.runs(UNIT)[-1] == ("in_progress", "running")
    assert len(scene.unfinished()) == 3


def test_a_book_from_before_the_hub_decided_waits_from_now_on(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.double.faults["check_runs"] = [(502, {})] * 3
    scene.poll()
    data = json.loads(scene.book.read_text(encoding="utf-8"))
    for entry in data["places"]:
        entry["asked"] = True
    scene.book.write_text(json.dumps(data), encoding="utf-8")
    scene.time += SETTLED_S
    scene.start()
    scene.tick()
    assert scene.double.check_runs == {}
    scene.tick(after=SETTLED_S)
    assert [name for _sha, name, _phase in scene.unfinished()] == [UNIT, LINT, ALL]


def test_a_start_without_an_answer_ends_the_run_that_waited(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.poll()
    scene.lost = ["POST"] * 3
    scene.tick(poll=False)  # the three runs that say "running" were made
    scene.tick(poll=False)
    assert scene.runs(UNIT) == [("cancelled", REPLACED), ("in_progress", "running")]
    assert scene.runs(ALL) == [("cancelled", REPLACED), ("in_progress", "2 of 2 running")]


def test_another_pull_request_on_the_commit_keeps_the_run_it_reports(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.open = [Pull(7, SHA, "develop"), Pull(8, SHA, "develop")]
    scene.tick()
    assert len(scene.link.results) == 4
    first = next(
        body["key"] for body in scene.link.ops("check") if "#7@" in body["key"] and body["key"].endswith("/unit")
    )
    number = [body["key"] for body in scene.link.ops("check")].index(first) + 1
    scene.link.finish(f"ck-{number:012x}", "error", reason="vm_lost", duration_ms=0, summary=None)
    scene.tick(poll=False)
    assert scene.runs(UNIT)[-1] == ("queued", "retry 2/3 after vm_lost")  # of pull request 7
    scene.open = [Pull(8, SHA, "develop")]
    scene.tick()
    assert scene.runs(UNIT)[-1] == ("in_progress", "running")  # what pull request 8 reports there
    assert len(scene.unfinished()) == 3
    scene.finish()
    scene.tick()
    assert scene.unfinished() == []
    assert scene.runs(UNIT)[-1][0] == "success"


def test_an_invalid_definition_is_an_ended_run(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.github.files["develop"] = b'{"checks": 1}'
    scene.tick()
    ((conclusion, text),) = scene.runs(ALL)
    assert conclusion == "cancelled"
    assert ".agent/ci.json" in text
    assert scene.unfinished() == []


def test_a_changed_definition_ends_the_runs_of_the_earlier_one(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.tick()
    scene.github.files["develop"] = json.dumps(
        {"checks": [{"name": "unit", "kind": "light", "command": "true", "cpus": 4}]}
    ).encode()
    scene.tick()
    assert scene.runs(LINT)[-1] == ("neutral", REMOVED)  # the new definition has no such check
    scene.finish()
    scene.tick()
    assert scene.unfinished() == []
    assert scene.runs(ALL)[-1] == ("success", "1 of 1 passed")


def test_where_the_app_may_not_write_check_runs_the_result_goes_out_as_a_status(tmp_path: Path) -> None:
    scene = Scene(tmp_path, pull_requests="write", contents="read", statuses="write")
    scene.tick()
    assert scene.double.check_runs == {}
    assert scene.statuses(UNIT) == ["pending", "pending"]  # "queued" and "running", told apart by the text alone
    assert f"ci.check_run_forbidden context={UNIT} state=pending" in scene.logs
    assert scene.control.metrics.github["check_run"]
    scene.double.installations[11].permissions["checks"] = "write"
    scene.finish()
    scene.tick()
    # the right came back: the result is a check run, and the `pending` status does not stay behind it
    assert scene.runs(UNIT)[-1][0] == "success"
    assert scene.statuses(UNIT)[-1] == "success"
    assert scene.unfinished() == []


def test_a_right_taken_away_while_a_check_runs_loses_no_result_and_leaves_no_run(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.tick()
    del scene.double.installations[11].permissions["checks"]
    scene.finish()
    scene.tick()
    assert [scene.statuses(name) for name in (UNIT, LINT, ALL)] == [["success"]] * 3
    assert len(scene.unfinished()) == 3
    scene.double.installations[11].permissions["checks"] = "write"
    scene.tick()
    assert scene.unfinished() == []
    assert {scene.runs(name)[-1][0] for name in (UNIT, LINT, ALL)} == {"success"}


@pytest.mark.parametrize("why", ["down", "old"])
@pytest.mark.parametrize("reports", ["check_runs", "both"])
def test_a_refused_creation_is_not_repeated_before_the_hub_answers(tmp_path: Path, reports: str, why: str) -> None:
    """GitHub answered `403` once for each name and the hub says nothing: over new phases and a restart the hub is asked
    and GitHub is not. Red on the old state: every tick sent the refused creation again."""
    scene = Scene(tmp_path, reports, pull_requests="write", contents="read", statuses="write")
    setattr(scene.record, why, True)
    scene.tick()
    asked = len(scene.record.asked)
    scene.ticks(60)
    assert scene.created() == 3
    if reports == "check_runs":
        assert len(scene.record.asked) >= asked + 6
    scene.start(reports)
    scene.ticks(60)
    scene.finish()
    scene.ticks(60)
    assert (scene.created(), scene.double.check_runs) == (3, {})
    setattr(scene.record, why, False)
    scene.double.installations[11].permissions["checks"] = "write"
    scene.ticks(20)
    for name in (UNIT, LINT, ALL):  # the right is back as well: a check run again, and in both forms a status already
        assert scene.runs(name)[-1][0] == "success"
        assert reports == "check_runs" or scene.statuses(name)[-1] == "success"
    assert scene.unfinished() == []


@pytest.mark.parametrize("reports", ["both", "statuses"])
def test_a_last_report_the_hub_held_back_becomes_a_check_run_beside_its_status(tmp_path: Path, reports: str) -> None:
    """GitHub refused one creation, the right is back, and the hub is silent for the last report alone. Red on the old
    state: the red run of the start before stayed the newest one beside the green status."""
    scene = Scene(tmp_path)
    _reports(scene, "failure", "failed")
    scene.start(reports)
    repository = scene.control.config.repositories[0]
    scene.double.faults["check_runs"] = [(403, {})]
    _reports(scene, "pending", "queued")
    scene.record.down = True
    _reports(scene, "success", "passed")
    for _ in range(3):
        scene.time += 10
        asyncio.run(scene.app.tidy_runs(repository, {SHA}))
    assert (scene.runs(UNIT), scene.statuses(UNIT)[-1]) == ([("failure", "failed")], "success")
    scene.start(reports)
    scene.record.down = False
    for _ in range(3):  # the new process made no report itself, so the hub's record has to be whole first
        scene.time += SETTLED_S
        asyncio.run(scene.app.tidy_runs(repository, {SHA}))
    assert scene.runs(UNIT) == [("failure", "failed"), ("success", "passed")]
    assert scene.created() == 3
    assert scene.record.without == [{"name": UNIT, "report": "queued"}]


def test_the_same_conclusion_with_a_new_text_becomes_a_check_run_beside_its_status(tmp_path: Path) -> None:
    """Red on the old state: the hub's answer about the refused `success` was taken for the next one, which then never
    became a check run."""
    scene = Scene(tmp_path, "both")
    scene.double.faults["check_runs"] = [(403, {})]
    _reports(scene, "success", "passed")
    scene.time += 10
    _reports(scene, "success", "passed again")
    assert scene.runs(UNIT) == [("success", "passed again")]
    assert scene.statuses(UNIT) == ["success", "success"]


def test_an_owed_check_run_github_refuses_is_not_sent_with_every_poll(tmp_path: Path) -> None:
    scene = Scene(tmp_path, "both", pull_requests="write", contents="read", statuses="write")
    _reports(scene, "pending", "queued")
    scene.record.down = True
    _reports(scene, "success", "passed")
    scene.record.down = False
    for _ in range(6):
        scene.time += 10
        asyncio.run(scene.app.tidy_runs(scene.control.config.repositories[0], {SHA}))
    assert scene.created() == 2


def test_an_owed_check_run_of_a_commit_nobody_follows_is_forgotten(tmp_path: Path) -> None:
    """The hub answers again before the poll, so only that nobody follows the commit keeps the check run from it."""
    scene = Scene(tmp_path, "both")
    scene.double.faults["check_runs"] = [(403, {})]
    _reports(scene, "pending", "queued")
    scene.record.down = True
    _reports(scene, "success", "passed")
    scene.record.down = False
    scene.time += 10
    asyncio.run(scene.app.tidy_runs(scene.control.config.repositories[0], set()))
    assert (scene.app.runs.places, scene.created()) == ({}, 1)


def test_a_full_book_keeps_a_place_that_owes_a_check_run() -> None:
    book = Book(kept=2, places={(REPO, SHA, UNIT): Place(owed=True)})
    book.place((REPO, SHA, LINT))
    book.place((REPO, SHA, ALL))
    assert list(book.places) == [(REPO, SHA, UNIT), (REPO, SHA, ALL)]


@pytest.mark.parametrize("reports", ["check_runs", "both"])
def test_a_full_book_forgets_no_refusal_the_hub_has_not_answered(tmp_path: Path, reports: str) -> None:
    """Three names take turns in a book of two, GitHub refused the first two, and the hub is silent, also over a
    restart: GitHub gets one creation for each of the two and none for the third, which has no room. Red on the old
    state: each name drove the refusal of another one out, whose next report was then sent again unasked."""
    scene = Scene(tmp_path, reports, pull_requests="write", contents="read", statuses="write")
    scene.record.down = True
    held = AWAITED if reports == "check_runs" else None  # in both forms the status is the report
    for restart in (False, True):
        if restart:
            scene.start(reports)
        scene.app.runs.kept = 2
        for _ in range(3):
            scene.time += 10
            for name in (UNIT, LINT, ALL):
                _reports(scene, "success", "passed", held, name=name)
        assert scene.created() == 2
        assert {name for _repo, _sha, name in scene.app.runs.places} == {UNIT, LINT}
        assert scene.logs.count("ci.check_runs_full places=2") == 1
    scene.record.down = False
    scene.double.installations[11].permissions["checks"] = "write"
    scene.time += 10
    for name in (UNIT, LINT, ALL):
        _reports(scene, "success", "passed", name=name)
    assert scene.runs(ALL) == [("success", "passed")]  # an answered name made room
    assert scene.created() == (3 if reports == "check_runs" else 5)
    assert len(scene.app.runs.places) == 2


def test_a_full_book_takes_up_the_runs_of_the_record_one_after_the_other(tmp_path: Path) -> None:
    """The file is lost and the book has room for one of the two runs the hub names: the commit is done only once both
    are ended. Red on the old state: the book grew beyond its bound."""
    scene = Scene(tmp_path)
    for name in (UNIT, LINT):
        _reports(scene, "pending", "queued", name=name)
    scene.book.unlink()
    scene.start()
    scene.app.runs.kept = 2
    _reports(scene, "pending", "queued", name=ALL)
    scene.time += SETTLED_S
    _tidied(scene)
    assert (len(scene.app.runs.places), scene.app.runs.standing) == (2, {})
    for _ in range(4):
        _tidied(scene)
        assert len(scene.app.runs.places) == 2
    assert scene.unfinished() == [(SHA, ALL, "queued")]
    assert len(scene.app.runs.standing) == 1


@pytest.mark.parametrize("restart", [False, True])
def test_a_full_book_reads_a_commit_on_after_its_last_place_is_gone(tmp_path: Path, *, restart: bool) -> None:
    """The file is lost, the book has room for one name, and the head's result is its only place: the first run the
    record names takes that room. Red on the old state: once it was ended no place asked for the commit's record any
    more, and the other run stayed unfinished for good."""
    scene = Scene(tmp_path)
    for name in (UNIT, LINT):
        _reports(scene, "pending", "queued", name=name)
    scene.book.unlink()
    scene.start()
    scene.app.runs.kept = 1
    _reports(scene, "success", "2 of 2 passed", name=ALL)
    scene.time += SETTLED_S
    _tidied(scene)
    assert (len(scene.app.runs.places), (REPO, SHA, ALL) in scene.app.runs.places) == (1, False)
    if restart:
        scene.start()
        scene.app.runs.kept = 1
        scene.time += SETTLED_S
    for _ in range(4):
        _tidied(scene)
        assert len(scene.app.runs.places) <= 1
    assert scene.unfinished() == []
    assert [scene.runs(name) for name in (UNIT, LINT)] == [[("cancelled", REPLACED)]] * 2
    assert scene.runs(ALL) == [("success", "2 of 2 passed")]
    assert (set(scene.app.runs.standing), scene.app.runs.unread) == ({(REPO, SHA)}, set())


def test_a_file_from_before_the_list_reads_its_commits_on(tmp_path: Path) -> None:
    """A runner without the list `unread` stopped while the run it took up was the commit's only place. Red on the old
    state: the next one noted nothing, and the other run stayed unfinished for good."""
    scene = Scene(tmp_path)
    for name in (UNIT, LINT):
        _reports(scene, "pending", "queued", name=name)
    scene.book.unlink()
    scene.start()
    scene.app.runs.kept = 1
    _reports(scene, "success", "2 of 2 passed", name=ALL)
    scene.time += SETTLED_S
    _tidied(scene)
    data = json.loads(scene.book.read_text(encoding="utf-8"))
    assert (len(data["places"]), data["standing"], data.pop("unread")) == (1, [], [[REPO, SHA]])
    scene.book.write_text(json.dumps(data), encoding="utf-8")
    scene.start()
    scene.app.runs.kept = 1
    scene.time += SETTLED_S
    for _ in range(4):
        _tidied(scene)
    assert scene.unfinished() == []
    assert (set(scene.app.runs.standing), scene.app.runs.unread) == ({(REPO, SHA)}, set())


def test_a_commit_is_read_although_its_place_was_gone_before_the_first_poll(tmp_path: Path) -> None:
    """A report on another head took the only room at once. Red on the old state: no poll ever read the first commit."""
    scene = Scene(tmp_path)
    repository = scene.control.config.repositories[0]
    _reports(scene, "pending", "queued")
    scene.book.unlink()
    scene.start()
    scene.app.runs.kept = 1
    _reports(scene, "success", "1 of 1 passed", name=ALL)
    asyncio.run(scene.app.status(repository, NEW, state="success", context=ALL, description="1 of 1 passed"))
    assert {sha for _repo, sha, _name in scene.app.runs.places} == {NEW}
    scene.time += SETTLED_S
    for _ in range(3):
        scene.time += 10
        asyncio.run(scene.app.tidy_runs(repository, {SHA, NEW}))
    assert scene.unfinished() == []
    assert (set(scene.app.runs.standing), scene.app.runs.unread) == ({(REPO, SHA), (REPO, NEW)}, set())
    asked = len(scene.record.asked)
    scene.time += 10  # no answer is kept that long, so a question for either commit would show
    asyncio.run(scene.app.tidy_runs(repository, {SHA, NEW}))
    assert len(scene.record.asked) == asked  # both are done


def test_the_commits_to_be_read_are_those_that_are_followed(tmp_path: Path) -> None:
    other = ("another/repository", SHA)
    book = Book(unread={(REPO, SHA), (REPO, NEW), other})
    book.forget(REPO, {NEW})
    assert book.unread == {(REPO, NEW), other}
    scene = Scene(tmp_path)
    _reports(scene, "pending", "queued")
    assert scene.app.runs.unread == {(REPO, SHA)}
    scene.start("both")  # every report is a status now, and none is read
    assert scene.app.runs.unread == {(REPO, SHA)}
    _tidied(scene)
    assert (scene.app.runs.unread, scene.record.asked) == (set(), [])


@pytest.mark.parametrize("written", [False, True])
def test_a_stop_right_after_a_refusal_leaves_the_question_for_the_hub(tmp_path: Path, *, written: bool) -> None:
    """The controller stops before or after its first write of the file that follows GitHub's `403`: the next start
    finds the creation or the refusal, and sends nothing before the hub answers. Red on the old state where it was
    written: the file named neither, so the creation was sent again unasked."""
    scene = Scene(tmp_path)
    book = scene.app.runs
    save = book.save

    def stops() -> bool:
        if scene.created() == 0:
            return save()
        if written:
            save()
        raise SystemExit

    book.save = stops  # type: ignore[method-assign]
    scene.double.faults["check_runs"] = [(403, {})]
    with pytest.raises(SystemExit):
        _reports(scene, "pending", "queued")
    scene.start()
    [place] = scene.app.runs.places.values()
    assert (place.asked is None, place.refused) == ((True, "queued") if written else (False, None))
    scene.record.down = True
    for _ in range(3):
        scene.time += 10
        _reports(scene, "pending", "queued", AWAITED)
    assert scene.created() == 1
    scene.record.down = False
    scene.time += 10
    if written:
        _reports(scene, "pending", "queued")
        assert (scene.created(), scene.statuses(UNIT)) == (1, ["pending"])
        return
    _reports(scene, "pending", "queued", AWAITED)
    scene.time += SETTLED_S
    _reports(scene, "pending", "queued")
    assert (scene.created(), scene.runs(UNIT)) == (2, [("queued", "queued")])


def test_a_refused_end_is_not_repeated_before_the_hub_answers(tmp_path: Path) -> None:
    """The right is taken away while the checks run, and the hub is away as well: one refused end for each name, and the
    result arrives in both forms once the hub answers."""
    scene = Scene(tmp_path)
    scene.tick()
    del scene.double.installations[11].permissions["checks"]
    scene.record.down = True
    before = scene.ends()
    scene.finish()
    scene.ticks(60)
    scene.start()
    scene.ticks(60)
    scene.finish()  # a result nobody heard of is gone with the restart: the checks ran again
    scene.ticks(60)
    assert scene.ends() == before + 3
    assert [scene.statuses(name) for name in (UNIT, LINT, ALL)] == [[]] * 3
    scene.double.installations[11].permissions["checks"] = "write"
    scene.record.down = False
    scene.ticks(20)
    assert scene.unfinished() == []
    assert {scene.runs(name)[-1][0] for name in (UNIT, LINT, ALL)} == {"success"}


def test_the_refused_end_of_an_earlier_run_waits_for_the_hub_as_well(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    repository = scene.control.config.repositories[0]
    _reports(scene, "pending", "queued")
    scene.double.faults["check_run"] = [(403, {})]
    _reports(scene, "pending", "running")
    scene.record.down = True
    for _ in range(4):
        scene.time += 10
        asyncio.run(scene.app.tidy_runs(repository, {SHA}))
    assert scene.runs(UNIT) == [("queued", "queued"), ("in_progress", "running")]
    scene.record.down = False
    scene.time += 10
    asyncio.run(scene.app.tidy_runs(repository, {SHA}))
    assert scene.runs(UNIT) == [("cancelled", REPLACED), ("in_progress", "running")]
    assert scene.record.without == [{"name": UNIT, "report": "cancelled"}]


def test_the_answer_about_a_refused_end_is_none_about_the_next_report(tmp_path: Path) -> None:
    """The end of the first run was refused, and the check ends in an error, `cancelled` as well. Red on the old state:
    a red status was posted and the run stayed unfinished for a poll."""
    scene = Scene(tmp_path)
    _reports(scene, "pending", "queued")
    scene.double.faults["check_run"] = [(403, {})]
    _reports(scene, "pending", "running")
    scene.time += 10
    _reports(scene, "error", "the machine is gone")
    assert scene.runs(UNIT) == [("queued", "queued"), ("cancelled", "the machine is gone")]
    asyncio.run(scene.app.tidy_runs(scene.control.config.repositories[0], {SHA}))
    assert scene.runs(UNIT) == [("cancelled", REPLACED), ("cancelled", "the machine is gone")]
    assert scene.statuses(UNIT) == []
    assert scene.record.without == [{"name": UNIT, "report": "cancelled"}]


def test_a_refused_run_beside_a_status_waits_for_the_hub_as_well(tmp_path: Path) -> None:
    """The hub answers `status` about the lost creation, and GitHub refuses the unfinished run its result: the hub hears
    of each refusal before the next write. Red on the old state: every poll wrote again and named none."""
    scene = Scene(tmp_path)
    repository = scene.control.config.repositories[0]
    _reports(scene, "pending", "queued")
    scene.record.foreign = True
    scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, "pending", "running", "server_error")
    scene.double.faults["check_run"] = [(403, {})] * 2
    scene.time += 10
    _reports(scene, "success", "passed")
    assert (scene.ends(), scene.statuses(UNIT), scene.record.without) == (1, ["success"], [])
    scene.time += 10
    asyncio.run(scene.app.tidy_runs(repository, {SHA}))
    assert (scene.ends(), scene.record.without) == (2, [{"name": UNIT, "report": "success"}])
    scene.record.down = True
    for _ in range(4):
        scene.time += 10
        asyncio.run(scene.app.tidy_runs(repository, {SHA}))
    assert scene.ends() == 2
    scene.record.down = False
    scene.time += 10
    asyncio.run(scene.app.tidy_runs(repository, {SHA}))
    assert scene.record.without == [{"name": UNIT, "report": "success"}] * 2
    assert scene.runs(UNIT) == [("success", "passed")]


def test_after_an_adopted_run_a_refused_end_holds_the_report_for_the_hub(tmp_path: Path) -> None:
    """Red on the old state: the result was written right after the refused end of the earlier run."""
    scene = Scene(tmp_path)
    _reports(scene, "pending", "queued")
    scene.lost = ["POST"]
    _reports(scene, "pending", "running", "unreachable")
    scene.double.faults["check_run"] = [(403, {})]
    scene.time += 10
    _reports(scene, "success", "passed", AWAITED)
    assert scene.record.decided[-1][0] == "adopt"
    scene.record.down = True
    scene.time += 10
    _reports(scene, "success", "passed", AWAITED)
    assert (scene.ends(), scene.runs(UNIT)) == (1, [("queued", "queued"), ("in_progress", "running")])
    scene.record.down = False
    scene.time += 10
    _reports(scene, "success", "passed")
    asyncio.run(scene.app.tidy_runs(scene.control.config.repositories[0], {SHA}))
    assert scene.record.without == [{"name": UNIT, "report": "cancelled"}]
    assert scene.runs(UNIT) == [("cancelled", REPLACED), ("success", "passed")]


def test_ends_github_keeps_refusing_hold_no_granted_creation_back(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    _reports(scene, "pending", "queued")
    scene.double.faults["check_run"] = [(403, {})] * 100
    _reports(scene, "pending", "running")  # the end of the first run is refused from now on
    scene.double.faults["check_runs"] = [(502, {})]
    scene.time += 10
    _reports(scene, "pending", "queued", "server_error")
    scene.time += 20
    _reports(scene, "pending", "queued", AWAITED)
    scene.time += SETTLED_S
    _reports(scene, "pending", "queued")
    assert scene.created() == 4
    assert scene.runs(UNIT)[-1] == ("queued", "queued")


def test_every_refused_write_is_followed_by_a_question_of_its_own(tmp_path: Path) -> None:
    """A report every 2 s where the right is missing: an answer from before a refusal never clears it. Red on the old
    state: five creations went out on one answer."""
    scene = Scene(tmp_path, pull_requests="write", contents="read", statuses="write")
    for count in range(1, 7):
        scene.time += 2
        _reports(scene, "pending", "queued")
        assert (scene.created(), len(scene.record.without)) == (count, count)


@pytest.mark.parametrize("reports", ["check_runs", "both"])
def test_a_silent_hub_is_asked_once_in_ten_seconds_for_each_refused_name(tmp_path: Path, reports: str) -> None:
    """Three refused ends, a tick every 5 s. Red on the old state: one answer was kept for the whole commit, so the
    names drove each other's out and each was asked about several times a tick."""
    scene = Scene(tmp_path, reports)
    scene.tick()
    del scene.double.installations[11].permissions["checks"]
    scene.record.down = True
    scene.finish()
    scene.tick()
    scene.tick()
    asked = len(scene.record.asked)
    for _ in range(6):
        scene.tick(after=5.0)
    assert len(scene.record.asked) == asked + 3 * 3


def test_the_refused_report_outlives_a_restart_and_an_unknown_one_does_not() -> None:
    key = (REPO, SHA, UNIT)
    for refused in (OLDER_END, "success"):
        place = Place(word=Word("success", "passed"), refused=refused, owed=True)
        entry = json.loads(json.dumps(place.entry(key)))
        assert place_of(entry) == (key, place)
    others: tuple[object, ...] = ("passed", 1, [], None)
    for other in others:
        found = place_of({**entry, "refused": other})
        assert found is not None
        assert found[1].refused is None


def test_the_newest_run_of_the_name_takes_the_report_beside_a_status(tmp_path: Path) -> None:
    """The file is lost, so the hub's record names a run older than the one this start made. Red on the old state: the
    older one took the report, and the newest run of the name was ended without it."""
    scene = Scene(tmp_path)
    repository = scene.control.config.repositories[0]
    _reports(scene, "pending", "queued")
    scene.book.unlink()
    scene.start()
    _reports(scene, "pending", "running")
    scene.record.foreign = True
    scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, "pending", "queued", "server_error")
    _reports(scene, "pending", "queued")
    assert scene.runs(UNIT) == [("queued", "queued"), ("queued", "queued")]
    scene.time += 10
    _reports(scene, "success", "passed")
    asyncio.run(scene.app.tidy_runs(repository, {SHA}))
    assert scene.runs(UNIT) == [("cancelled", REPLACED), ("success", "passed")]


def test_a_newer_run_of_a_lost_creation_takes_the_report_beside_a_status(tmp_path: Path) -> None:
    """GitHub made the run whose answer was lost, and the hub answers `status`: that one, newer than the run the
    controller knows, gets the result, and the known one is ended."""
    scene = Scene(tmp_path)
    _reports(scene, "pending", "queued")
    scene.lost = ["POST"]
    _reports(scene, "pending", "running", "unreachable")
    scene.record.foreign = True
    scene.time += 10
    _reports(scene, "success", "passed")
    assert scene.runs(UNIT) == [("queued", "queued"), ("success", "passed")]
    asyncio.run(scene.app.tidy_runs(scene.control.config.repositories[0], {SHA}))
    assert scene.runs(UNIT) == [("cancelled", REPLACED), ("success", "passed")]
    assert (scene.created(), scene.statuses(UNIT)) == (2, ["success"])


def test_a_run_github_lost_is_not_taken_up_again_from_the_record(tmp_path: Path) -> None:
    """GitHub does not know the run any more, and the hub's record still names it unfinished. Red on the old state: each
    report took it up again and sent GitHub another write."""
    scene = Scene(tmp_path)
    _reports(scene, "pending", "queued")
    scene.record.foreign = True
    scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, "pending", "running", "server_error")
    scene.double.faults["check_run"] = [(404, {})] * 10
    for state, text in (("pending", "running"), ("success", "passed")):
        scene.time += 10
        _reports(scene, state, text)
    assert len(scene.double.faults["check_run"]) == 9
    asyncio.run(scene.app.tidy_runs(scene.control.config.repositories[0], {SHA}))
    scene.time += 10
    asyncio.run(scene.app.tidy_runs(scene.control.config.repositories[0], {SHA}))
    assert len(scene.double.faults["check_run"]) == 8  # its end, once
    [place] = scene.app.runs.places.values()
    assert (place.run, place.older) == (None, [])


def test_the_change_to_check_runs_leaves_no_pending_status_on_a_living_head(tmp_path: Path) -> None:
    scene = Scene(tmp_path, reports="statuses")
    scene.tick()
    assert scene.statuses(UNIT)[-1] == "pending"
    assert scene.double.check_runs == {}
    scene.start("check_runs")
    scene.tick()
    assert scene.runs(UNIT)[-1] == ("in_progress", "running")
    assert scene.statuses(UNIT)[-1] == "pending"  # it can not be deleted, and any end now would be a wrong one
    scene.finish()
    scene.tick()
    for name in (UNIT, LINT, ALL):
        assert scene.runs(name)[-1][0] == "success"
        assert scene.statuses(name)[-1] == "success"  # the same result, so neither contradicts the other
    scene.open = [Pull(7, NEW, "develop")]
    scene.tick()
    assert scene.statuses(UNIT, NEW) == []  # a new head has no status: check runs only
    assert scene.runs(UNIT, NEW)[-1] == ("in_progress", "running")


def test_the_change_to_check_runs_ends_the_pending_status_of_a_closed_head(tmp_path: Path) -> None:
    scene = Scene(tmp_path, reports="statuses")
    scene.tick()
    scene.start("check_runs")
    scene.tick()
    scene.open = []
    scene.tick()
    assert scene.unfinished() == []
    assert {scene.statuses(name)[-1] for name in (UNIT, LINT, ALL)} == {"error"}


def test_the_change_back_to_statuses_leaves_no_check_run_that_contradicts_them(tmp_path: Path) -> None:
    """A cancelled check run could never be taken back, and it held the head beside the green status for good. So a name
    that has a check run on the commit gets its word there as well, up to its end and when it runs again."""
    scene = Scene(tmp_path)
    scene.tick()
    scene.link.finish("ck-000000000002", "failed")
    scene.tick()
    assert scene.runs(LINT)[-1][0] == "failure"
    scene.start("statuses")
    scene.tick()
    assert scene.statuses(UNIT)[-1] == "pending"
    assert scene.runs(UNIT)[-1] == ("in_progress", "running")
    scene.finish()
    scene.tick()
    repository = scene.control.config.repositories[0]
    asyncio.run(scene.app.status(repository, SHA, state="success", context=LINT, description="passed"))  # run again
    for name in (UNIT, LINT):
        assert (scene.statuses(name)[-1], scene.runs(name)[-1][0]) == ("success", "success")
    assert scene.unfinished() == []
    scene.open = [Pull(7, NEW, "develop")]
    scene.tick()
    assert scene.statuses(UNIT, NEW)[-1] == "pending"
    assert scene.runs(UNIT, NEW) == []  # a new head has no check run: statuses only


def test_after_the_change_back_to_statuses_a_closed_head_leaves_no_run_unfinished(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.tick()
    scene.start("statuses")
    scene.open = []
    scene.tick()
    scene.tick()
    assert scene.unfinished() == []


@pytest.mark.parametrize("ended", [None, "failed"])
@pytest.mark.parametrize("reports", ["check_runs", "statuses"])
def test_a_check_the_definition_no_longer_names_holds_no_head(tmp_path: Path, ended: str | None, reports: str) -> None:
    """Its newest check run would stay `cancelled`, or red, and nothing would ever replace it: it becomes `neutral`."""
    scene = Scene(tmp_path)
    scene.tick()
    if ended is not None:
        scene.link.finish("ck-000000000002", ended)
        scene.tick()
    files = scene.github.files
    files["develop"] = json.dumps(
        {"checks": [{"name": "unit", "kind": "light", "command": "true", "cpus": 4}]}
    ).encode()
    scene.start(reports)
    scene.github.files = files
    scene.tick()
    scene.tick()
    assert scene.runs(LINT)[-1] == ("neutral", REMOVED)
    writes = len(scene.double.run_writes)
    scene.tick()
    assert len(scene.double.run_writes) == writes  # said once
    assert "neutral" not in {found for name in (UNIT, ALL) for found, _text in scene.runs(name)}
    repository = scene.control.config.repositories[0]
    asyncio.run(scene.app.status(repository, SHA, state="success", context=LINT, description="passed"))
    assert scene.runs(LINT)[-1][0] == "success"  # it came back: the newer run counts
    with pytest.raises(ValueError, match=ALL):
        asyncio.run(scene.app.retire_run(repository, SHA, ALL))


def test_the_migration_check_is_no_removed_one(tmp_path: Path) -> None:
    """No definition names it; its own gate reports it."""
    scene = Scene(tmp_path)
    scene.tick()
    repository = scene.control.config.repositories[0]
    asyncio.run(
        scene.app.status(repository, SHA, state="failure", context=migration_numbers.CONTEXT, description="taken")
    )
    scene.tick()
    assert scene.runs(migration_numbers.CONTEXT) == [("failure", "taken")]


def test_both_reports_every_phase_twice_and_reads_no_status(tmp_path: Path) -> None:
    scene = Scene(tmp_path, reports="both")
    scene.tick()
    scene.finish()
    scene.tick()
    assert scene.statuses(ALL) == ["pending", "pending", "success"]  # waiting, running, ended
    assert scene.runs(ALL)[-1] == ("success", "2 of 2 passed")
    assert scene.unfinished() == []
    assert (scene.record.asked, scene.reads()) == ([], [])


# -- the book ------------------------------------------------------------------------------------------------------


def _book(tmp_path: Path, log: Callable[[str], None]) -> Book:
    book = Book.at(tmp_path / FILE, log)
    word = Word("pending", stamped("0123456789ab", "running"), "https://agent.test/t/1")
    asked = Creation(IDENT, NOW, 2, 3, word, unproven=True, report="in_progress")
    book.places[(REPO, SHA, UNIT)] = Place(word, 4, "in_progress", word, [3], asked, Creation(IDENT, NOW - 5))
    book.standing[(REPO, SHA)] = {UNIT: word}
    book.unread = {(REPO, NEW)}
    book.save()
    return book


def test_the_book_reads_back_what_it_wrote(tmp_path: Path) -> None:
    logs: list[str] = []
    written = _book(tmp_path, logs.append)
    read = Book.at(tmp_path / FILE, logs.append)
    assert (read.places, read.standing, read.unread) == (written.places, written.standing, {(REPO, NEW)})
    assert (tmp_path / FILE).stat().st_mode & 0o777 == 0o600
    assert Book.at(tmp_path / "none.json", logs.append).places == {}
    assert logs == []


@pytest.mark.parametrize(
    "written",
    [
        {"asked": True, "asked_at": NOW, "sent": ["pending", "queued", None], "unsure": NOW - 5},
        {"asked": {"id": "x", "at": NOW, "attempts": 1, "known": 0, "sent": ["pending", "queued", None]}},
        {"asked": {"id": IDENT, "at": NOW, "attempts": 0, "known": 0, "sent": ["pending", "queued", None]}},
    ],
)
def test_a_creation_the_hub_cannot_know_gets_an_id_of_its_own(written: dict[str, Any]) -> None:
    """From before the hub decided, or one that does not read: the creation stays known, and the hub waits anew."""
    found = place_of({"at": [REPO, SHA, UNIT], "run": None, "phase": None, **written})
    assert found is not None
    asked, unsure = found[1].asked, found[1].unsure
    assert asked is not None
    assert (asked.at, asked.attempts, asked.sent) == (NOW, 1, Word("pending", "queued"))
    assert asked.id not in ("x", IDENT)
    assert (None if unsure is None else unsure.at) == (NOW - 5 if "unsure" in written else None)


@pytest.mark.parametrize("report", [None, "running", 1, []])
def test_a_creation_of_an_older_file_names_no_report(report: object) -> None:
    asked = {**Creation(IDENT, NOW, 2, 3).entry(), "report": report}
    found = place_of({"at": [REPO, SHA, UNIT], "run": None, "phase": None, "asked": asked})
    assert found is not None
    assert found[1].asked == Creation(IDENT, NOW, 2, 3)


@pytest.mark.parametrize("text", ["", "[]", '{"places": '])
def test_a_book_that_does_not_read_is_empty_and_said_so(tmp_path: Path, text: str) -> None:
    (tmp_path / FILE).write_text(text, encoding="utf-8")
    logs: list[str] = []
    book = Book.at(tmp_path / FILE, logs.append)
    assert book.places == {}
    assert logs[0].startswith("ci.check_runs_unreadable error=")


@pytest.mark.parametrize(
    "change",
    [
        {"at": [REPO, SHA]},
        {"at": [REPO, SHA, 1]},
        {"run": True},
        {"run": None},
        {"phase": "waiting"},
        {"older": ["3"]},
        {"older": 3},
    ],
)
def test_an_entry_that_does_not_fit_is_left_out(tmp_path: Path, change: dict[str, Any]) -> None:
    _book(tmp_path, print)
    data = json.loads((tmp_path / FILE).read_text(encoding="utf-8"))
    data["places"] += [{**data["places"][0], "at": [REPO, NEW, UNIT], **change}, 5]
    data["standing"] += [5, [REPO, 1, {}], [REPO, NEW, {UNIT: ["pending"]}]]
    data["unread"] += [5, [REPO], [REPO, 1]]
    (tmp_path / FILE).write_text(json.dumps(data), encoding="utf-8")
    book = Book.at(tmp_path / FILE, print)
    assert list(book.places) == [(REPO, SHA, UNIT)]
    assert book.standing[(REPO, NEW)] == {}
    assert book.unread == {(REPO, NEW)}


@pytest.mark.parametrize("read", [False, True])
def test_a_file_without_the_list_names_the_commits_that_were_not_read(tmp_path: Path, *, read: bool) -> None:
    _book(tmp_path, print)
    data = json.loads((tmp_path / FILE).read_text(encoding="utf-8"))
    del data["unread"]
    if not read:
        data["standing"] = []
    (tmp_path / FILE).write_text(json.dumps(data), encoding="utf-8")
    assert Book.at(tmp_path / FILE, print).unread == (set() if read else {(REPO, SHA)})


def test_a_book_that_cannot_be_written_says_so(tmp_path: Path) -> None:
    logs: list[str] = []
    book = Book(tmp_path / "gone" / FILE, logs.append)
    book.place((REPO, SHA, UNIT))
    assert book.save() is False
    assert logs == ["ci.check_runs_unwritable error=FileNotFoundError"]
    assert Book().path is None


def test_a_refused_report_is_raised_so_the_controller_sends_it_again(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    scene.double.faults["check_runs"] = [(422, {"message": "Validation Failed"})]
    repository = scene.control.config.repositories[0]
    with pytest.raises(GitHubUnavailable):
        asyncio.run(scene.app.status(repository, SHA, state="pending", context=UNIT, description="queued"))
    assert scene.app.open_runs(repository) == []  # GitHub said no: there is no run to look for
