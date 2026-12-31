"""The last word of a retry decision on a head nobody follows, as it reaches GitHub (ADR-4463, KONZEPT E-93): the real
controller and the real client of the App against the GitHub double (`Scene`). Only an admin's start asked for the
check, so nothing may be read at GitHub for its end, in no setting of `reports` and also across restarts. Every request
is counted: those of the controller (`Counted`) and those a report makes on its way (the double's `journal`)."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci.controller import LEDGER
from agent_runner.ci.github import GIVEN_UP_S, Pull
from agent_runner.ci.link import LinkDown

from .kit import SHA
from .test_check_run_life import ALL, LINT, UNIT, Scene
from .test_controller import DEFINITION, NEW
from .test_start_lifecycle import Counted
from .test_starts_controller import (
    DRAFT,
    KEY,
    OTHER,
    START,
    Hub,
    StartsLink,
    _end_lint,
    _started,
    past_start,
    start,
)

MODES = ("statuses", "check_runs", "both")
SCHEDULE: dict[str, Any] = {"attempts": 3, "backoff_s": [0], "reasons": ["vm_lost"]}
ALONE = json.dumps(
    {"checks": [check for check in json.loads(DEFINITION)["checks"] if check["name"] == "lint"]}
).encode()
"""`lint` alone: the ledger then holds nothing of the head once its decision is over."""
BEHIND_S = 60.0
"""How long a delivery of GitHub takes to the hub's record: a creation without an answer is awaited that long."""


class Left:
    """The label `ci` queued the check, an admin's start alone ordered it, and it ended in an error while the runner
    named no retry schedule. GitHub made the check run that says so, its answer was lost, and the hub's record does not
    name it yet (`Place.asked`). Then the label went."""

    def __init__(self, tmp_path: Path, reports: str, definition: bytes = DEFINITION) -> None:
        self.scene = scene = Scene(tmp_path, reports)
        scene.github.files["develop"] = definition
        self.link = link = StartsLink(Hub())
        link.first[SHA] = link.first[NEW] = False
        scene.link = scene.control.link = link
        self.reads: Counter[str] = Counter()
        scene.open = [replace(DRAFT, labels=("ci",))]
        self.ticks(2)
        link.hub.starts[OTHER], link.past = past_start(), {OTHER}
        self.ticks(3)
        assert (link.hub.ended[OTHER][0], _started(link)) == ("taken", [(7, SHA, "lint")])
        link.fail["retry"] = [LinkDown("x")] * 500
        self.ticks(1)
        _end_lint(link, "error", reason="vm_lost")
        scene.record.delay = BEHIND_S
        scene.lost = ["POST"] * 50
        self.ticks(1)
        scene.lost = []
        asked = {key[2] for key, place in scene.app.runs.places.items() if place.asked}
        assert (LINT in asked) == (reports != "statuses")
        assert self.waiting() == ["lint"]
        scene.open = [DRAFT]

    def ticks(self, count: int) -> None:
        for _ in range(count):
            self.scene.tick()

    def restart(self, reports: str, **entry: Any) -> None:
        self.scene.start(reports, **entry)
        counted = Counted(self.scene.github)
        counted.reads = self.reads
        self.scene.control.github = counted

    def decide(self) -> None:
        """The runner names the schedule again."""
        self.link.fail.pop("retry", None)
        self.link.schedule = SCHEDULE

    def waiting(self) -> list[str]:
        ledger = json.loads((self.scene.tmp_path / "spool" / LEDGER).read_text(encoding="utf-8"))
        return [entry["name"] for entry in ledger.get("ended", []) if "pending" in entry]

    def read(self) -> list[str]:
        """What was read at GitHub since the double's journal was cleared, but for the list of the pull requests."""
        asked = [path for method, path in self.scene.double.journal if method == "GET"]
        return asked + [name for name in self.reads if name != "open_pulls"]


def _said(left: Left, *modes: str) -> None:
    """The end stands where any of `modes` reported: as the newest check run of each name, and as its status."""
    scene = left.scene
    for name in (LINT, ALL):
        if set(modes) & {"check_runs", "both"}:
            assert scene.runs(name)[-1][0] == "cancelled"
        if set(modes) & {"statuses", "both"}:
            assert scene.statuses(name)[-1] == "error"
    assert left.waiting() == []


@pytest.mark.parametrize("after", MODES)
@pytest.mark.parametrize("before", MODES)
def test_a_left_decision_reads_nothing_at_github(tmp_path: Path, before: str, after: str) -> None:
    """Review 2 of #4658 at `17e738b9`: with check runs, the report of the end looked at GitHub for the check run whose
    creation had no answer, a read for a start of ADR-4463. The hub's record says it, and until it can the end waits in
    the ledger. The setting of `reports` may change with the restart, and another restart comes before the decision,
    while its end waits and after it. No check run of the head stays unfinished."""
    left = Left(tmp_path, before)
    scene = left.scene
    scene.double.journal.clear()
    left.restart(after)
    left.ticks(2)
    assert left.waiting() == ["lint"]
    left.restart(after)
    left.decide()
    left.ticks(1)
    if after == "check_runs" and before != "statuses":
        assert left.waiting() == ["lint"]  # the record does not tell yet
    left.restart(after)
    left.ticks(8)
    _said(left, before, after)
    if after == "check_runs":
        assert "vm_lost" in scene.runs(LINT)[-1][1]
        assert scene.runs(ALL)[-1][1] == "not passed: lint (error)"
    left.restart(after)
    left.ticks(2)
    _said(left, before, after)
    assert [name for _sha, name, _phase in scene.unfinished() if name in (LINT, ALL)] == []
    assert (left.read(), KEY in scene.control.heads) == ([], False)
    scene.open = [replace(DRAFT, labels=("ci",))]
    left.ticks(4)
    assert KEY in scene.control.heads
    assert [name for _sha, name, _phase in scene.unfinished() if name == LINT] == []
    assert _started(left.link) == [(7, SHA, "lint")]


def test_a_left_decision_ends_while_the_hub_cannot_tell(tmp_path: Path) -> None:
    """A hub whose record says nothing of the repository: after `GIVEN_UP_S` the check run before the lost creation says
    the end, and the decision is over. The run GitHub made stays `queued` until the record names it, and ends then."""
    left = Left(tmp_path, "check_runs")
    scene, since = left.scene, left.scene.time
    scene.double.journal.clear()
    scene.record.kept = False
    left.restart("check_runs")
    left.decide()
    while scene.time < since + GIVEN_UP_S - 10:
        left.ticks(1)
        assert left.waiting() == ["lint"]
    left.restart("check_runs")
    left.ticks(2)
    assert (left.waiting(), scene.runs(ALL)[-1][0]) == ([], "cancelled")
    said, lost = scene.runs(LINT)[-2:]
    assert (said[0], "vm_lost" in said[1], lost[0]) == ("cancelled", True, "queued")
    assert [name for _sha, name, _phase in scene.unfinished() if name in (LINT, ALL)] == [LINT]
    scene.record.kept = True
    left.ticks(2)
    assert [name for _sha, name, _phase in scene.unfinished() if name in (LINT, ALL)] == []
    _said(left, "check_runs")
    assert left.read() == []


@pytest.mark.parametrize("mode", ["check_runs", "both"])
def test_an_end_github_did_not_take_reads_nothing_when_it_is_sent_again(tmp_path: Path, mode: str) -> None:
    left = Left(tmp_path, mode)
    scene = left.scene
    scene.double.journal.clear()
    scene.record.delay = 0.0
    left.restart(mode)
    left.decide()
    scene.double.faults |= {call: [(502, {})] * 200 for call in ("check_run", "check_runs")}
    left.ticks(2)
    assert left.waiting() == ["lint"]
    left.restart(mode)
    left.ticks(1)
    scene.double.faults.clear()
    left.ticks(2)
    _said(left, mode)
    assert left.read() == []


@pytest.mark.parametrize("how", ["closed", "superseded"])
@pytest.mark.parametrize("mode", ["check_runs", "both"])
def test_a_left_head_that_goes_reads_nothing(tmp_path: Path, mode: str, how: str) -> None:
    """The pull request closed or got another head while the controller was down, and the decision still waited."""
    left = Left(tmp_path, mode)
    scene = left.scene
    scene.double.journal.clear()
    scene.open = [] if how == "closed" else [replace(DRAFT, head_sha=NEW)]
    left.restart(mode)
    left.ticks(8)
    left.restart(mode)
    left.ticks(2)
    assert {scene.runs(name)[-1][0] for name in (LINT, ALL)} == {"cancelled"}
    assert (scene.unfinished(), left.waiting(), left.read()) == ([], [], [])


def test_a_lost_file_of_the_check_runs_reads_nothing_for_a_left_decision(tmp_path: Path) -> None:
    left = Left(tmp_path, "check_runs")
    scene = left.scene
    scene.double.journal.clear()
    scene.book.unlink()
    left.restart("check_runs")
    left.decide()
    left.ticks(10)
    _said(left, "check_runs")
    assert [name for _sha, name, _phase in scene.unfinished() if name in (LINT, ALL)] == []
    assert left.read() == []


@pytest.mark.parametrize("statuses", ["checks", "aggregate"])
def test_a_status_the_repository_no_longer_names_gets_its_end(tmp_path: Path, statuses: str) -> None:
    """Review 2 of #4658: `statuses` changed from `both` with the restart, and the `pending` aggregate stayed. The
    ledger says which statuses waited with the decision, so both end."""
    left = Left(tmp_path, "statuses")
    assert [left.scene.statuses(name)[-1] for name in (LINT, ALL)] == ["pending", "pending"]
    left.restart("statuses", statuses=statuses)
    left.ticks(1)
    left.restart("statuses", statuses=statuses)
    left.decide()
    left.ticks(3)
    _said(left, "statuses")


@pytest.mark.parametrize("attempts", [3, 1], ids=["runs again", "stays ended"])
@pytest.mark.parametrize("statuses", ["checks", "aggregate"])
def test_a_status_the_repository_no_longer_names_ends_with_the_head_that_took_it_over(
    tmp_path: Path, statuses: str, attempts: int
) -> None:
    """Review 2 of #4658 at `4c9fbbb2`: GitHub refused the end for a moment, the label `ci` came back, and the head that
    took the decision over dropped the status `statuses` no longer names, which stayed `pending`. It goes on with it to
    the end of the check, also over another restart before GitHub takes anything."""
    left = Left(tmp_path, "statuses")
    scene = left.scene
    left.restart("statuses", statuses=statuses)
    left.decide()
    left.link.schedule = {**SCHEDULE, "attempts": attempts}
    scene.double.faults["statuses"] = [(502, {})] * 500
    left.ticks(2)
    assert left.waiting() == ["lint"]
    scene.open = [replace(DRAFT, labels=("ci",))]
    left.link.first[SHA] = True
    left.ticks(1)
    assert (KEY in scene.control.heads, left.waiting()) == (True, [])
    left.restart("statuses", statuses=statuses)
    scene.double.faults.clear()
    for _ in range(3):
        left.ticks(2)
        scene.finish()
    left.ticks(2)
    assert _started(left.link).count((7, SHA, "lint")) == (2 if attempts == 3 else 1)
    ended = "success" if attempts == 3 else "error"
    assert [scene.statuses(name)[-1] for name in (LINT, ALL, UNIT)] == [ended, ended, "success"]


@pytest.mark.parametrize(("before", "after"), [("both", "both"), ("check_runs", "statuses")])
def test_an_end_that_awaits_its_check_run_is_said_once_with_its_own_text(
    tmp_path: Path, before: str, after: str
) -> None:
    """Review 1 of #4658: the status said the end, the check run still awaited the hub's record, and every poll posted
    "no result: this head is no longer checked" over the check's own error until the record told."""
    left = Left(tmp_path, before, ALONE)
    scene = left.scene
    scene.record.kept = False
    left.restart(after)
    left.decide()
    left.ticks(3)
    assert left.waiting() == []
    posted = len(scene.double.statuses)
    left.ticks(10)
    texts = {body["context"]: body["description"] for _repo, _sha, body in scene.double.statuses}
    assert (len(scene.double.statuses), "vm_lost" in texts[LINT]) == (posted, True)
    assert texts[ALL].endswith("not passed: lint (error)")
    assert scene.control.metrics.github["check_run"] == 0
    scene.record.kept, scene.record.delay = True, 0.0
    left.ticks(3)
    _said(left, before, after)
    assert "vm_lost" in scene.runs(LINT)[-1][1]
    assert [name for _sha, name, _phase in scene.unfinished() if name in (LINT, ALL)] == []


EIGHTH = Pull(8, SHA, "develop", draft=True)
"""Another draft on the commit of pull request 7."""


def _shared(tmp_path: Path, mode: str, *, first: bool) -> Left:
    """Pull request 8 has the commit of 7, and a member's start runs the same check for it; 7 is handled `first` or
    last. The controller starts again, and the runner names the schedule, but GitHub does not give the definition, so
    nobody follows 8 yet."""
    left = Left(tmp_path, mode)
    scene, link = left.scene, left.link
    scene.record.delay = 0.0
    left.ticks(1)  # the poll sees that the label `ci` of 7 is gone, so its other check stays paused
    link.first[SHA] = True
    link.hub.starts[START] = start(number=8, checks=("lint",))
    scene.open = [DRAFT, EIGHTH] if first else [EIGHTH, DRAFT]
    left.ticks(4)
    assert (_started(link), left.waiting()) == ([(7, SHA, "lint"), (8, SHA, "lint")], ["lint"])
    scene.double.journal.clear()
    left.restart(mode)
    scene.github.fail["definition"] = ["server_error"] * 3
    left.decide()
    return left


def _shown(left: Left, mode: str) -> tuple[list[str], list[tuple[str, str]]]:
    """What stands on the two shared names: the last status and the newest check run of each, where `mode` has any."""
    scene, names = left.scene, (LINT, ALL)
    statuses = [scene.statuses(name)[-1] for name in names] if mode != "check_runs" else []
    return statuses, [scene.runs(name)[-1] for name in names] if mode != "statuses" else []


@pytest.mark.parametrize("first", [True, False], ids=["handled first", "handled last"])
@pytest.mark.parametrize("mode", MODES)
def test_a_left_decision_never_ends_the_check_of_another_pull_request(tmp_path: Path, mode: str, first: bool) -> None:
    """Review 2 of #4658 at `4c9fbbb2`: the controller posted the end of 7 while 8, whose check ran on, was not followed
    yet, and completed the check run both share. The end waits until 8 is followed, which reports from then on, and 7
    needs no report of its own."""
    left = _shared(tmp_path, mode, first=first)
    scene = left.scene
    before, runs, posted = _shown(left, mode), len(scene.double.check_runs), len(scene.double.statuses)
    for _ in range(3):
        left.ticks(1)
        assert ((KEY[0], 8) in scene.control.heads, left.waiting(), _shown(left, mode)) == (False, ["lint"], before)
    assert len(scene.double.statuses) == posted
    left.ticks(3)
    assert ((KEY[0], 8) in scene.control.heads, KEY in scene.control.heads, left.waiting()) == (True, False, [])
    states, shown = _shown(left, mode)
    assert (set(states) <= {"pending"}, {how for how, _text in shown} & {"cancelled", "failure"}) == (True, set())
    assert "error" not in [body["state"] for _repo, _sha, body in scene.double.statuses[posted:]]
    assert len(scene.double.check_runs) == runs
    assert [path for method, path in scene.double.journal if method == "GET"] == []
    assert left.reads["definition"] == 6  # one per poll, for 8: none of them is for 7
    scene.finish()
    left.ticks(2)
    if mode != "check_runs":
        assert scene.statuses(LINT)[-1] == "success"
    if mode != "statuses":
        assert scene.runs(LINT)[-1][0] == "success"


@pytest.mark.parametrize("first", [True, False], ids=["handled first", "handled last"])
@pytest.mark.parametrize("how", ["closed", "superseded", "refused"])
@pytest.mark.parametrize("mode", MODES)
def test_a_left_decision_ends_once_the_other_pull_request_is_gone(
    tmp_path: Path, mode: str, how: str, first: bool
) -> None:
    """Nobody takes the check of 8 back: its pull request closed, got another head, or is refused. The end of 7 is the
    last word on the commit then."""
    left = _shared(tmp_path, mode, first=first)
    scene = left.scene
    left.ticks(2)
    assert left.waiting() == ["lint"]
    if how == "refused":
        left.link.pulls[8] = None
        scene.github.fail["definition"] = []
    else:
        moved = [replace(EIGHTH, head_sha=NEW)] if how == "superseded" else []
        scene.open = [DRAFT, *moved] if first else [*moved, DRAFT]
    left.ticks(3)
    _said(left, mode)
    if mode != "check_runs":
        texts = {body["context"]: body["description"] for _repo, _sha, body in scene.double.statuses}
        assert "vm_lost" in texts[LINT]
    if mode != "statuses":
        assert "vm_lost" in scene.runs(LINT)[-1][1]
        assert [name for _sha, name, _phase in scene.unfinished() if name in (LINT, ALL)] == []
    assert [path for method, path in scene.double.journal if method == "GET"] == []
