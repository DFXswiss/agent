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
from agent_runner.ci.github import GIVEN_UP_S
from agent_runner.ci.link import LinkDown

from .kit import SHA
from .test_check_run_life import ALL, LINT, Scene
from .test_controller import NEW
from .test_start_lifecycle import Counted
from .test_starts_controller import DRAFT, KEY, OTHER, Hub, StartsLink, _end_lint, _started, past_start

MODES = ("statuses", "check_runs", "both")
SCHEDULE: dict[str, Any] = {"attempts": 3, "backoff_s": [0], "reasons": ["vm_lost"]}
BEHIND_S = 60.0
"""How long a delivery of GitHub takes to the hub's record: a creation without an answer is awaited that long."""


class Left:
    """The label `ci` queued the check, an admin's start alone ordered it, and it ended in an error while the runner
    named no retry schedule. GitHub made the check run that says so, its answer was lost, and the hub's record does not
    name it yet (`Place.asked`). Then the label went."""

    def __init__(self, tmp_path: Path, reports: str) -> None:
        self.scene = scene = Scene(tmp_path, reports)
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
