"""The last word of a retry decision on a head nobody follows, as it reaches GitHub (ADR-4463, KONZEPT E-93): the real
controller and the real client of the App against the GitHub double (`Scene`). Only an admin's start asked for the
check, so nothing may be read at GitHub for its end, in no setting of `reports` and also across restarts. Every request
is counted: those of the controller (`Counted`) and those a report makes on its way (the double's `journal`)."""

from __future__ import annotations

import json
import os
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_hub.ghmirror import cireports
from agent_runner.ci.controller import LEDGER, LEFTOVER_MAX, NEW_DEFINITION, NEWER_HEAD, NOT_CHECKED, Leftover
from agent_runner.ci.github import Pull
from agent_runner.ci.link import LinkDown

from .kit import SHA
from .test_check_run_life import ALL, LINT, SETTLED_S, UNIT, Scene
from .test_controller import DEFINITION, NEW
from .test_start_lifecycle import Counted
from .test_starts_controller import (
    DRAFT,
    KEY,
    OTHER,
    START,
    THIRD,
    Hub,
    StartsLink,
    _end_lint,
    _started,
    outside_start,
    past_start,
    start,
)

MODES = ("statuses", "check_runs", "both")
SCHEDULE: dict[str, Any] = {"attempts": 3, "backoff_s": [0], "reasons": ["vm_lost"]}
ALONE = json.dumps(
    {"checks": [check for check in json.loads(DEFINITION)["checks"] if check["name"] == "lint"]}
).encode()
"""`lint` alone: the ledger then holds nothing of the head once its decision is over."""
GIVEN_UP_S = cireports.GIVEN_UP.total_seconds()
"""The hub's bound after which a creation nothing proves may be sent once more: the controller holds none."""
BEHIND_S = 60.0
"""How long a delivery of GitHub takes to the hub's record: a creation without an answer is awaited that long."""


class Left:
    """The label `ci` queued the check, an admin's start alone ordered it, and it ended in an error while the runner
    named no retry schedule. GitHub made the check run that says so, its answer was lost, and the hub's record does not
    name it yet (`Place.asked`). Then the label went."""

    def __init__(self, tmp_path: Path, reports: str, definition: bytes = DEFINITION, *, statuses: str = "both") -> None:
        self.definition = definition
        self.scene = scene = Scene(tmp_path, reports)
        scene.start(reports, statuses=statuses)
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
        assert (LINT in asked) == (reports != "statuses" and statuses != "aggregate")
        assert self.waiting() == ["lint"]
        scene.open = [DRAFT]

    def ticks(self, count: int) -> None:
        for _ in range(count):
            self.scene.tick()

    def restart(self, reports: str, **entry: Any) -> None:
        self.scene.start(reports, **entry)
        self.scene.github.files["develop"] = self.definition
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


@pytest.mark.parametrize("statuses", ["checks", "aggregate"])
def test_a_left_decision_ends_on_the_statuses_the_repository_names_and_on_no_other(
    tmp_path: Path, statuses: str
) -> None:
    """Review 2 of #4562: `statuses` names one kind of status and stays so across the restarts. The decision waited
    with that one alone, so its end goes there and nothing is ever posted on the other context."""
    left = Left(tmp_path, "statuses", statuses=statuses)
    scene = left.scene
    named, other = (LINT, ALL) if statuses == "checks" else (ALL, LINT)
    assert (scene.statuses(named)[-1], scene.statuses(other)) == ("pending", [])
    left.restart("statuses", statuses=statuses)
    left.ticks(1)
    left.restart("statuses", statuses=statuses)
    left.decide()
    left.ticks(3)
    assert (scene.statuses(named)[-1], scene.statuses(other), left.waiting()) == ("error", [], [])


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
    scene.time += SETTLED_S  # an end from before the restart waits for the hub's record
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


def _shared(tmp_path: Path, mode: str, *, first: bool, definition: bytes = DEFINITION) -> Left:
    """Pull request 8 has the commit of 7, and a member's start runs the same check for it; 7 is handled `first` or
    last. The controller starts again, and the runner names the schedule, but GitHub does not give the definition, so
    nobody follows 8 yet."""
    left = Left(tmp_path, mode, definition)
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
    yet, and completed the check run both share. The decision ends without a report, and 8 reports once it is
    followed."""
    left = _shared(tmp_path, mode, first=first)
    scene = left.scene
    before, runs, posted = _shown(left, mode), len(scene.double.check_runs), len(scene.double.statuses)
    for waits in (["lint"], [], []):  # the schedule is read after the first poll
        left.ticks(1)
        assert ((KEY[0], 8) in scene.control.heads, left.waiting(), _shown(left, mode)) == (False, waits, before)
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
def test_a_left_decision_says_nothing_once_the_other_pull_request_is_gone(
    tmp_path: Path, mode: str, how: str, first: bool
) -> None:
    """Nobody takes the check of 8 back: its pull request closed, got another head, or is refused. Its own end is the
    last word on the commit then; a closed one has none, and what it reported last stays."""
    left = _shared(tmp_path, mode, first=first)
    scene = left.scene
    before = _shown(left, mode)
    left.ticks(2)
    assert left.waiting() == []
    if how == "refused":
        left.link.pulls[8] = None
        scene.github.fail["definition"] = []
    else:
        moved = [replace(EIGHTH, head_sha=NEW)] if how == "superseded" else []
        scene.open = [DRAFT, *moved] if first else [*moved, DRAFT]
    left.ticks(3)
    if how == "closed":
        assert _shown(left, mode) == before
    else:
        _said(left, mode)
    assert (_ends(left), left.waiting()) == ([], [])
    assert [path for method, path in scene.double.journal if method == "GET"] == []


def _ends(left: Left) -> list[str]:
    """The names on which the end of a left decision was posted, by the texts only such an end has."""
    scene = left.scene
    said = [(body["context"], body["state"], body["description"]) for _repo, _sha, body in scene.double.statuses]
    said += [(name, how, text) for name in (LINT, ALL) for how, text in scene.runs(name)]
    words = {LINT: "vm_lost", ALL: "not passed: lint (error)"}
    return [name for name, how, text in said if how in ("error", "cancelled") and words.get(name, "\n") in text]


def _all(left: Left) -> list[Any]:
    """Everything GitHub was told on the two names."""
    return [(left.scene.statuses(name), left.scene.runs(name)) for name in (LINT, ALL)]


@pytest.mark.parametrize("first", [True, False], ids=["handled first", "handled last"])
@pytest.mark.parametrize("mode", MODES)
def test_a_left_decision_leaves_the_later_success_of_another_pull_request(
    tmp_path: Path, mode: str, first: bool
) -> None:
    """Review 2 of #4658 at `dc804b8c`: the check a member ordered for 8 passed before the restart, the hub does not
    answer for the review records afterwards, so nobody follows 8, and the end of 7 stood over the success."""
    left = _shared(tmp_path, mode, first=first)
    scene = left.scene
    left.link.fail["retry"] = [LinkDown("x")] * 5
    scene.github.fail["definition"] = []
    left.ticks(1)
    scene.finish()
    left.ticks(1)
    stood = _all(left)
    assert (_ends(left), left.waiting()) == ([], ["lint"])
    left.restart(mode)
    left.link.fail["review"] = [LinkDown("x")] * 500
    left.decide()
    left.ticks(3)
    assert (scene.control.heads, left.waiting(), _all(left)) == ({}, [], stood)
    if mode != "check_runs":
        assert scene.statuses(LINT)[-1] == "success"
    if mode != "statuses":
        assert scene.runs(LINT)[-1][0] == "success"


@pytest.mark.parametrize("first", [True, False], ids=["handled first", "handled last"])
@pytest.mark.parametrize("mode", MODES)
def test_an_aggregate_no_longer_named_goes_on_with_the_pull_request_that_runs(
    tmp_path: Path, mode: str, first: bool
) -> None:
    """Review 2 of #4658 at `dc804b8c`: `statuses` changed from `both` to `checks` while the check of 8 ran. 8 went on
    without `agent/ci`, so the end of 7 stood there and cancelled the check run, also after 8 had passed."""
    left = _shared(tmp_path, mode, first=first, definition=ALONE)
    scene = left.scene
    left.restart(mode, statuses="checks")
    left.ticks(3)
    assert (list(scene.control.heads), left.waiting(), _ends(left)) == ([(KEY[0], 8)], [], [])
    left.restart(mode, statuses="checks")
    left.ticks(1)
    scene.finish()
    left.ticks(2)
    assert _ends(left) == []
    states, shown = _shown(left, mode)
    assert {*states, *(how for how, _text in shown)} == {"success"}


@pytest.mark.parametrize("how", ["failed", "new head", "label"])
@pytest.mark.parametrize("mode", MODES)
def test_an_aggregate_no_longer_named_never_replaces_the_result_of_another_pull_request(
    tmp_path: Path, mode: str, how: str
) -> None:
    """`statuses` changed from `both` to `checks` after pull request 9 passed on the commit, while the check of 8 ran on
    and the decision of 7 waited. Neither the end of 8, nor its new head, nor 7 once followed again goes over the
    success on `agent/ci`, which 9 would never post again."""
    left = _shared(tmp_path, mode, first=True, definition=ALONE)
    scene, link = left.scene, left.link
    link.fail["retry"] = [LinkDown("x")] * 500  # until `decide`
    scene.github.fail["definition"] = []
    link.pulls[9] = link.pulls[8]
    link.hub.starts[THIRD] = start(THIRD, number=9, checks=("lint",))
    ninth = replace(EIGHTH, number=9)
    scene.open = [DRAFT, EIGHTH, ninth]
    left.ticks(4)
    assert _started(link) == [(number, SHA, "lint") for number in (7, 8, 9)]
    link.finish(f"ck-{3:012x}")
    left.ticks(1)
    states, shown = _shown(left, mode)
    assert {*states[1:], *(end for end, _text in shown[1:])} == {"success"}
    assert left.waiting() == ["lint"]
    stood = _all(left)[1]
    left.restart(mode, statuses="checks")
    left.decide()
    left.ticks(3)
    assert (list(scene.control.heads), left.waiting(), _all(left)[1]) == ([(KEY[0], 8)], [], stood)
    if how == "failed":
        link.finish(f"ck-{2:012x}", "failed")
    elif how == "new head":
        scene.open = [DRAFT, replace(EIGHTH, head_sha=NEW), ninth]
    else:
        scene.open = [replace(DRAFT, labels=("ci",)), EIGHTH, ninth]
    left.ticks(3)
    assert (KEY in scene.control.heads, _all(left)[1]) == (how == "label", stood)
    if how == "failed":
        states, shown = _shown(left, mode)
        assert {*states[:1], *(end for end, _text in shown[:1])} == {"failure"}


@pytest.mark.parametrize("mode", ["check_runs", "both"])
def test_a_check_run_a_left_decision_did_not_end_is_ended_once_the_commit_is_left(tmp_path: Path, mode: str) -> None:
    """The check of 8 ran when its pull request closed, and nothing else of the commit is in the ledger. The check run
    may be another's as long as 7 has the commit, so nobody ends it, also after a restart; then it is ended."""
    left = _shared(tmp_path, mode, first=True, definition=ALONE)
    scene, stood = left.scene, _all(left)
    scene.open = [DRAFT]
    left.ticks(4)
    assert (left.waiting(), _all(left)) == ([], stood)
    left.restart(mode)
    left.ticks(3)
    assert _all(left) == stood
    assert sorted(name for sha, name, _phase in scene.unfinished() if sha == SHA) == [ALL, LINT]
    scene.open = [replace(DRAFT, head_sha=NEW)]
    left.ticks(4)
    assert ([sha for sha, _name, _phase in scene.unfinished() if sha == SHA], _ends(left)) == ([], [])


KINDS = ("none", "running", "success", "failure", "live", "dead", "waiting", "closed", "new head")
"""What pull request 8 is on the commit: not there; its check runs and it is followed again; its check ended; its check
runs and the definition does not come, so nobody follows it; it has checks that never started; a left decision of its
own; its check ran when it closed, or when it got another head."""
CHANGES = (
    ("both", "both"),
    ("both", "checks"),
    ("both", "aggregate"),
    ("checks", "both"),
    ("checks", "aggregate"),
    ("aggregate", "both"),
    ("aggregate", "checks"),
)
LABELLED = replace(EIGHTH, labels=("ci",))


def _join(left: Left, kind: str) -> None:
    """Pull request 8 comes to the commit and gets to what `kind` says, before the restart."""
    scene, link = left.scene, left.link
    left.ticks(1)  # as in `_shared`
    if kind == "none":
        return
    if kind in ("dead", "waiting"):
        scene.open = [DRAFT, LABELLED]
        left.ticks(2)
        if kind == "waiting":
            link.hub.starts[THIRD] = {**past_start(THIRD), "number": 8}
            link.past = {OTHER, THIRD}
            left.ticks(3)
    else:
        link.first[SHA] = True
        link.hub.starts[START] = start(number=8, checks=("lint",))
        scene.open = [DRAFT, EIGHTH]
        left.ticks(4)
    assert _started(link) == [(7, SHA, "lint")] + [(8, SHA, "lint")] * (kind != "dead")
    ends = {"success": ("passed", None), "failure": ("failed", None), "waiting": ("error", "vm_lost")}
    if kind in ends:
        [check_id] = [ident for ident, result in link.results.items() if result["state"] == "running"]
        link.finish(check_id, ends[kind][0], reason=ends[kind][1])
        left.ticks(1)


@pytest.mark.parametrize("first", [True, False], ids=["handled first", "handled last"])
@pytest.mark.parametrize(("before", "after"), CHANGES, ids=[f"{before} to {after}" for before, after in CHANGES])
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", KINDS)
def test_a_left_decision_ends_a_name_only_where_nobody_else_has_anything_for_it(
    tmp_path: Path, *, kind: str, mode: str, before: str, after: str, first: bool
) -> None:
    """The one rule of `Controller._sole`, over what else is on the commit, the settings and the order of the poll, also
    across one more restart after the decision."""
    left = Left(tmp_path, mode, statuses=before)
    scene, link = left.scene, left.link
    scene.record.delay = 0.0
    _join(left, kind)
    assert left.waiting() == ["lint"] * (2 if kind == "waiting" else 1)
    others = {"none": [], "closed": [], "new head": [replace(EIGHTH, head_sha=NEW)]}.get(kind, [EIGHTH])
    scene.open = [DRAFT, *others] if first else [*others, DRAFT]
    stood, asked = _all(left), len(link.ops("cancel"))
    scene.double.journal.clear()
    for _ in range(2):
        left.restart(mode, statuses=after)
        scene.github.fail["definition"] = ["server_error"] * 500 if kind == "live" else []
        left.decide()
        left.ticks(3)
        assert left.waiting() == []
        if kind in ("none", "waiting"):
            assert Counter(_ends(left)) == dict.fromkeys((LINT, ALL), 2 if mode == "both" else 1)
            _said(left, mode)
            assert [name for _sha, name, _phase in scene.unfinished() if name in (LINT, ALL)] == []
            continue
        assert _ends(left) == []
        if kind == "running":
            assert list(scene.control.heads) == [(KEY[0], 8)]
            for name in (LINT, ALL):
                assert scene.statuses(name)[-1:] in ([], ["pending"])
                assert [how for how, _text in scene.runs(name)[-1:]] in ([], ["queued"], ["in_progress"])
        elif kind != "new head":
            assert _all(left) == stood
    assert [path for method, path in scene.double.journal if method == "GET"] == []
    if kind not in ("running", "live"):
        assert left.read() == []
    assert len(link.ops("cancel")) - asked == (1 if kind in ("closed", "new head") else 0)
    if kind == "running":
        scene.finish()
        left.ticks(2)
        assert {*scene.statuses(LINT)[-1:], *(how for how, _text in scene.runs(LINT)[-1:])} == {"success"}


@pytest.mark.parametrize("mode", MODES)
def test_a_left_decision_of_a_replaced_head_says_nothing_beside_another_pull_request(tmp_path: Path, mode: str) -> None:
    """7 got another head while the check of 8 runs on and nobody follows 8 yet: "superseded" is not for its names."""
    left = _shared(tmp_path, mode, first=True, definition=ALONE)
    scene, stood = left.scene, _all(left)
    scene.github.fail["definition"] = ["server_error"] * 500
    scene.open = [replace(DRAFT, head_sha=NEW), EIGHTH]
    left.ticks(4)
    assert (scene.control.heads, left.waiting(), _all(left)) == ({}, [], stood)


UNIT_ONLY = json.dumps(
    {"checks": [check for check in json.loads(DEFINITION)["checks"] if check["name"] == "unit"]}
).encode()


@pytest.mark.parametrize(
    ("how", "note"), [("definition", NEW_DEFINITION), ("new head", NEWER_HEAD), ("refused", NOT_CHECKED)]
)
@pytest.mark.parametrize("mode", ["statuses", "both"])
def test_an_ordinary_waiting_decision_ends_as_before_beside_another_pull_request(
    tmp_path: Path, mode: str, how: str, note: str
) -> None:
    """Review 1 of #4658 at `ca20539a`: no start of ADR-4463 is in this course. The decision of `lint` waits, 8 closed,
    and the definition drops the check while the controller is down. 7 goes on without it, so nobody else ever reports
    the name; its end was left out because 8 had reported on the commit. The rule of a left decision is not its rule.
    A followed head tells a check its definition no longer names that the definition changed (`NEW_DEFINITION`), not
    that heavy checks never run."""
    scene, link = Scene(tmp_path, mode), StartsLink(Hub())
    scene.link = scene.control.link = link
    scene.open = [Pull(7, SHA, "develop"), Pull(8, SHA, "develop")]
    for _ in range(3):
        scene.tick()
    begun = {(number, name): f"ck-{at:012x}" for at, (number, _sha, name) in enumerate(_started(link), 1)}
    assert set(begun) == {(number, name) for number in (7, 8) for name in ("unit", "lint")}
    for key in ((8, "unit"), (8, "lint"), (7, "unit")):
        link.finish(begun[key])
    link.fail["retry"] = [LinkDown("x")] * 500
    scene.tick()
    link.finish(begun[(7, "lint")], "error", reason="vm_lost")
    scene.tick()
    ledger = json.loads((tmp_path / "spool" / LEDGER).read_text(encoding="utf-8"))
    assert [(entry["number"], entry["name"]) for entry in ledger["ended"] if "pending" in entry] == [(7, "lint")]
    [[_repo, _sha, parties]] = ledger["parties"]
    assert [number for number, _names in parties] == [7, 8]
    scene.open = [Pull(7, NEW if how == "new head" else SHA, "develop")]
    scene.start(mode)
    if how == "definition":
        scene.github.files["develop"] = UNIT_ONLY
    elif how == "refused":
        link.pulls[7] = None
    for _ in range(3):
        scene.tick()
    assert (KEY in scene.control.heads) == (how != "refused")
    said = [body for _repo, sha, body in scene.double.statuses if (sha, body["context"]) == (SHA, LINT)]
    assert (said[-1]["state"], said[-1]["description"].endswith(note)) == ("error", True)


@pytest.mark.parametrize("mode", MODES)
def test_a_result_from_before_the_upgrade_is_not_replaced_by_a_later_left_decision(tmp_path: Path, mode: str) -> None:
    """Review 1 of #4658 at `ca20539a`: 8 passed under a controller whose ledger has no `parties`, and nothing in it
    names the commit. After the upgrade 8 is a draft nobody follows, and an admin's start checks 7 on that commit."""
    scene, link = Scene(tmp_path, mode), StartsLink(Hub())
    scene.record.delay = 0.0

    def begin() -> None:
        scene.start(mode)
        scene.github.files["develop"] = ALONE
        scene.control.link = link

    def ticks(count: int) -> None:
        for _ in range(count):
            scene.tick()

    scene.link, scene.open = link, [LABELLED]
    begin()
    ticks(3)
    scene.finish()
    ticks(2)
    scene.open = [EIGHTH]
    ticks(1)
    path = tmp_path / "spool" / LEDGER
    ledger = json.loads(path.read_text(encoding="utf-8"))
    assert (len(ledger.pop("parties")), ledger["heads"], ledger.get("ended")) == (1, [], None)
    path.write_text(json.dumps(ledger), encoding="utf-8")
    link.first[SHA] = False
    begin()
    ticks(1)
    link.hub.starts[OTHER], link.past = past_start(), {OTHER}
    scene.open = [replace(DRAFT, labels=("ci",)), EIGHTH]
    ticks(4)
    assert _started(link) == [(8, SHA, "lint"), (7, SHA, "lint")]
    link.fail["retry"] = [LinkDown("x")] * 500
    ticks(1)
    link.finish(f"ck-{2:012x}", "error", reason="vm_lost")
    ticks(1)
    scene.open = [DRAFT, EIGHTH]
    ticks(1)
    stood = [(scene.statuses(name), scene.runs(name)) for name in (LINT, ALL)]
    begin()
    link.fail.pop("retry")
    link.schedule = SCHEDULE
    ticks(3)
    ended = json.loads(path.read_text(encoding="utf-8"))["ended"]
    assert [(entry["number"], "pending" in entry) for entry in ended] == [(7, False)]
    assert [(scene.statuses(name), scene.runs(name)) for name in (LINT, ALL)] == stood


def test_a_head_after_an_upgrade_says_nothing_on_a_status_no_longer_named(tmp_path: Path) -> None:
    """The ledger cannot tell who else reported there, so the head that takes the decision over leaves it as it is."""
    left = Left(tmp_path, "statuses", ALONE)
    scene, path = left.scene, tmp_path / "spool" / LEDGER
    left.ticks(1)
    ledger = json.loads(path.read_text(encoding="utf-8"))
    del ledger["parties"]
    path.write_text(json.dumps(ledger), encoding="utf-8")
    stood = scene.statuses(LINT)
    scene.open = [replace(DRAFT, labels=("ci",))]
    left.link.first[SHA] = True
    left.restart("statuses", statuses="aggregate")
    left.decide()
    left.ticks(3)
    scene.finish()
    left.ticks(2)
    assert (KEY in scene.control.heads, scene.statuses(LINT), scene.statuses(ALL)[-1]) == (True, stood, "success")


@pytest.mark.parametrize("mode", MODES)
def test_a_report_beside_a_left_decision_waits_until_the_ledger_names_it(
    tmp_path: Path, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ledger takes no write when 8 comes to the commit: a restart would read one that names 7 alone, so 8 says
    nothing until the ledger names it."""
    left = Left(tmp_path, mode, ALONE)
    scene, link = left.scene, left.link
    scene.record.delay = 0.0
    left.ticks(2)
    stood = _all(left)

    def refused() -> bool:
        scene.control.ledger_text = None
        return False

    link.first[SHA] = True
    scene.open = [DRAFT, LABELLED]
    with monkeypatch.context() as patched:
        patched.setattr(scene.control, "_save_ledger", refused)
        left.ticks(3)
        assert ((KEY[0], 8) in scene.control.heads, _all(left)) == (True, stood)
    left.ticks(1)
    assert _all(left) != stood
    [[_repo, _sha, parties]] = json.loads((tmp_path / "spool" / LEDGER).read_text(encoding="utf-8"))["parties"]
    assert [number for number, _names in parties] == [7, 8]


NINTH = replace(EIGHTH, number=9)


@pytest.mark.parametrize("mode", MODES)
def test_a_left_decision_asks_no_other_head_to_report_once_more(tmp_path: Path, mode: str) -> None:
    """Review 2 of #4658 at `b9fc020a`: 7 waits for the schedule after a restart, the check of 8 runs, and 9 passed on
    the commit and closed. The decision of 7 said nothing itself, but let 8 post its `pending` once more, over the two
    successes nobody would post again."""
    left = Left(tmp_path, mode, ALONE)
    scene, link = left.scene, left.link
    scene.record.delay = 0.0
    left.ticks(1)
    left.restart(mode)
    link.first[SHA], link.pulls[9] = True, link.pulls[8]
    link.hub.starts[START] = start(number=8, checks=("lint",))
    link.hub.starts[THIRD] = start(THIRD, number=9, checks=("lint",))
    scene.open = [DRAFT, EIGHTH, NINTH]
    left.ticks(4)
    assert _started(link) == [(number, SHA, "lint") for number in (7, 8, 9)]
    link.finish(f"ck-{3:012x}")
    left.ticks(1)
    scene.open = [DRAFT, EIGHTH]
    left.ticks(2)
    stood, (states, shown) = _all(left), _shown(left, mode)
    assert {*states, *(how for how, _text in shown)} == {"success"}
    assert (list(scene.control.heads), left.waiting()) == ([(KEY[0], 8)], ["lint"])
    left.decide()
    left.ticks(4)
    assert (left.waiting(), _all(left)) == ([], stood)
    link.finish(f"ck-{2:012x}", "failed")
    left.ticks(1)
    states, shown = _shown(left, mode)
    assert {*states, *(how for how, _text in shown)} == {"failure"}


def _unwritable(patched: pytest.MonkeyPatch) -> None:
    """The ledger takes no write; every other file does."""
    real = os.replace

    def refuse(source: Any, target: Any) -> None:
        if Path(target).name == LEDGER:
            raise OSError("no space left on device")
        real(source, target)

    patched.setattr(os, "replace", refuse)


@pytest.mark.parametrize("then", ["restart", "written again"])
@pytest.mark.parametrize("mode", MODES)
def test_a_last_word_beside_a_left_decision_waits_until_the_ledger_names_it(
    tmp_path: Path, mode: str, then: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4658 at `b9fc020a`: 8 passed on the commit of 7 while the ledger took no write, and its reports
    waited for it. Then 8 got a newer head: its successes went out as last words all the same, and a restart, whose
    ledger named 7 alone, ended the decision of 7 over them. They wait as well, however long; after a restart 8 has said
    nothing there, and once the ledger names it the decision is the one that says nothing."""
    left = Left(tmp_path, mode, ALONE)
    scene, link = left.scene, left.link
    scene.record.delay = 0.0
    left.ticks(1)
    left.restart(mode)
    left.ticks(1)
    stood = _all(left)
    with monkeypatch.context() as patched:
        _unwritable(patched)
        link.first[SHA], scene.open = True, [DRAFT, LABELLED]
        left.ticks(3)
        assert _started(link) == [(7, SHA, "lint"), (8, SHA, "lint")]
        scene.finish()
        left.ticks(1)
        assert ((KEY[0], 8) in scene.control.heads, _all(left)) == (True, stood)
        scene.open = [DRAFT, replace(LABELLED, head_sha=NEW)]
        left.ticks(2)
        assert _all(left) == stood
        if then == "written again":
            scene.tick(after=4000.0)
            assert _all(left) == stood
    if then == "written again":
        left.ticks(2)
        stood, (states, shown) = _all(left), _shown(left, mode)
        assert {*states, *(how for how, _text in shown)} == {"success"}
    left.restart(mode)
    left.decide()
    left.ticks(4)
    assert left.waiting() == []
    if then == "restart":
        _said(left, mode)
    else:
        assert (_all(left), _ends(left)) == (stood, [])


@pytest.mark.parametrize("mode", MODES)
def test_a_report_waits_also_for_a_left_decision_only_the_old_ledger_names(
    tmp_path: Path, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """7 got another head and its decision ended, but the ledger took no write, so the one on the disk still has the
    decision. A restart would end it over what 8 reports on the commit now."""
    left = Left(tmp_path, mode, ALONE)
    scene, link = left.scene, left.link
    scene.record.delay = 0.0
    left.ticks(1)
    left.restart(mode)
    left.ticks(1)
    with monkeypatch.context() as patched:
        _unwritable(patched)
        moved = replace(DRAFT, head_sha=NEW)
        scene.open = [moved]
        left.ticks(2)
        stood = _all(left)
        link.first[SHA], scene.open = True, [moved, LABELLED]
        left.ticks(3)
        scene.finish()
        left.ticks(1)
        assert ((KEY[0], 8) in scene.control.heads, _all(left)) == (True, stood)
    left.ticks(1)
    states, shown = _shown(left, mode)
    assert {*states, *(how for how, _text in shown)} == {"success"}
    stood = _all(left)
    left.restart(mode)
    scene.open = [moved]
    left.ticks(3)
    assert _all(left) == stood


@pytest.mark.parametrize("mode", MODES)
def test_a_left_decision_whose_mark_went_first_says_nothing_beside_another_pull_request(
    tmp_path: Path, mode: str
) -> None:
    """The controller stopped between the poll that saw the newer head of 7, which drops the mark (`poll_only`), and the
    end of the decision. The ledger still says that it is a left one."""
    left = _shared(tmp_path, mode, first=True, definition=ALONE)
    scene, stood, path = left.scene, _all(left), tmp_path / "spool" / LEDGER
    left.link.fail["retry"] = [LinkDown("x")] * 5
    left.ticks(1)
    ledger = json.loads(path.read_text(encoding="utf-8"))
    assert ([key[1:3] for key in ledger["left_ends"]], left.waiting()) == ([[7, SHA]], ["lint"])
    del ledger["poll_only"]
    path.write_text(json.dumps(ledger), encoding="utf-8")
    left.restart(mode)
    scene.github.fail["definition"] = ["server_error"] * 500
    scene.open = [replace(DRAFT, head_sha=NEW), EIGHTH]
    left.ticks(4)
    assert (scene.control.heads, left.waiting(), _all(left)) == ({}, [], stood)


def test_a_left_decision_drops_no_last_word_of_another_head(tmp_path: Path) -> None:
    """The list of the last words that wait is full, and GitHub takes nothing: the end of 7 waits in the ledger."""
    left = Left(tmp_path, "statuses", ALONE)
    scene = left.scene
    left.restart("statuses")
    left.ticks(1)
    control = scene.control
    [repository] = control.config.repositories
    words = [
        Leftover(repository, NEW, f"agent/check-{at}", "error", NEWER_HEAD, None, scene.time, party=8)
        for at in range(LEFTOVER_MAX)
    ]
    control.leftovers = list(words)
    scene.double.faults["statuses"] = [(502, {})] * 20_000
    left.decide()
    left.ticks(3)
    assert (control.leftovers, left.waiting()) == (words, ["lint"])


def test_the_end_of_a_replaced_head_is_forgotten_once_somebody_else_reports_there(tmp_path: Path) -> None:
    """GitHub refused "superseded" of the old head of 7; it is asked again with each repeat whether 7 is alone."""
    left = Left(tmp_path, "statuses", ALONE)
    scene = left.scene
    scene.open = [replace(DRAFT, head_sha=NEW)]
    left.restart("statuses")
    stood = _all(left)
    scene.double.faults["statuses"] = [(502, {})] * 500
    left.ticks(2)
    control = scene.control
    assert {(item.context, item.party, item.alone) for item in control.leftovers} == {(LINT, 7, True), (ALL, 7, True)}
    assert control._vouched(control.config.repositories[0], 8, SHA, {"lint"})
    scene.double.faults.clear()
    left.ticks(1)
    assert (control.leftovers, _all(left)) == ([], stood)


def test_a_ledger_written_while_a_head_is_taken_up_names_its_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ledger names 8 on the commit before its first report, in the middle of taking the head up. A controller that
    stops right then still finds the check that runs."""
    left = _shared(tmp_path, "statuses", first=True, definition=ALONE)
    scene, path = left.scene, tmp_path / "spool" / LEDGER
    ledger = json.loads(path.read_text(encoding="utf-8"))
    ledger["parties"] = [[KEY[0], SHA, [[7, ["lint"]]]]]
    path.write_text(json.dumps(ledger), encoding="utf-8")
    scene.github.fail["definition"] = []

    async def stops(_head: Any) -> bool:
        raise RuntimeError("stopped")

    monkeypatch.setattr(scene.control, "_report", stops)
    with pytest.raises(RuntimeError, match="stopped"):
        left.ticks(1)
    ledger = json.loads(path.read_text(encoding="utf-8"))
    assert [number for number, _names in ledger["parties"][0][2]] == [7, 8]
    assert [(head["number"], head["checks"]) for head in ledger["heads"]] == [(8, {"lint": f"ck-{2:012x}"})]


@pytest.mark.parametrize(
    "parties", [None, "x", [["x"]], [[KEY[0], SHA, [[7, ["Lint!"]]]]], [[KEY[0], SHA, [[True, []]]]]]
)
def test_a_ledger_that_does_not_say_who_reported_lets_the_statuses_stand(tmp_path: Path, parties: Any) -> None:
    """The ledger of an older controller, or one that does not fit: nobody can tell whether 7 was alone, also after
    another restart, so the status stays `pending`, as before the rule. The next head is told apart again."""
    left = Left(tmp_path, "both")
    scene = left.scene
    scene.record.delay = 0.0
    left.ticks(1)
    path = tmp_path / "spool" / LEDGER
    ledger = json.loads(path.read_text(encoding="utf-8"))
    assert ledger.pop("parties") == [[KEY[0], SHA, [[7, ["lint", "unit"]]]]]
    path.write_text(json.dumps(ledger if parties is None else {**ledger, "parties": parties}), encoding="utf-8")
    stood = _all(left)
    left.restart("both")
    left.ticks(1)
    left.restart("both")
    left.decide()
    left.ticks(3)
    assert (left.waiting(), _all(left)) == ([], stood)
    scene.open = [replace(DRAFT, head_sha=NEW)]
    left.ticks(2)
    assert json.loads(path.read_text(encoding="utf-8"))["parties"] == []


@pytest.mark.parametrize("resumed", [True, False], ids=["after it went on", "with the same restart"])
@pytest.mark.parametrize("beside", [True, False], ids=["beside another pull request", "alone"])
@pytest.mark.parametrize("mode", MODES)
def test_a_status_a_head_only_went_on_with_ends_nowhere_over_another_pull_request(
    tmp_path: Path, mode: str, beside: bool, resumed: bool
) -> None:
    """Review 2 of #4658 at `0028e7a9`: the check of 7 ran while 8 passed on the commit and closed, and `statuses`
    changed from `both` to `aggregate` with a restart. 7 went on with its own status and rightly said nothing there
    beside 8. After one more restart 7 had another head, and "superseded" stood over the success of 8, which nobody
    would post again. Alone on the commit, 7 gets that last word as before. The same holds where 7 has its other head
    already when `statuses` changes: its entry of the ledger then names no status it only went on with."""
    scene, link = Scene(tmp_path, mode), StartsLink(Hub())
    scene.link, scene.record.delay = link, 0.0

    def begin(statuses: str) -> None:
        scene.start(mode, statuses=statuses)
        scene.github.files["develop"] = ALONE

    def ticks(count: int) -> None:
        for _ in range(count):
            scene.tick()

    def shown() -> tuple[list[str], list[tuple[str, str]]]:
        return scene.statuses(LINT), scene.runs(LINT)

    begin("both")
    scene.open = [Pull(7, SHA, "develop")] + [Pull(8, SHA, "develop")] * beside
    ticks(3)
    begun = {number: f"ck-{at:012x}" for at, (number, _sha, _name) in enumerate(_started(link), 1)}
    assert sorted(begun) == [7, 8][: 1 + beside]
    if beside:
        link.finish(begun[8])
        ticks(1)
        scene.open = [Pull(7, SHA, "develop")]
        ticks(1)
        assert {*shown()[0][-1:], *(how for how, _text in shown()[1][-1:])} == {"success"}
    if resumed:
        begin("aggregate")
        ticks(2)
        [entry] = json.loads((tmp_path / "spool" / LEDGER).read_text(encoding="utf-8"))["heads"]
        assert (KEY in scene.control.heads, entry["own"], entry["carried"]) == (True, ["lint"], ["lint"])
    stood = shown()
    scene.open = [Pull(7, NEW, "develop")]
    begin("aggregate")
    ticks(3)
    assert link.ops("cancel") == [{"check_id": begun[7], "reason": "superseded"}]
    if beside:
        assert shown() == stood
    else:
        states, runs = shown()
        assert {*states[-1:], *(how for how, _text in runs[-1:])} <= {"error", "cancelled"}
        assert shown() != stood


@pytest.mark.parametrize("mode", MODES)
def test_a_mark_that_names_no_check_any_more_holds_no_report(
    tmp_path: Path, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4658 at `0028e7a9`: the label `ci` queued the check of 7, a start of ADR-4463 ordered it, and then
    a member's start did, which takes the check out of the mark (`PollOnly`). The mark stayed, empty, and counted as a
    check of such starts alone: while the ledger took no write, the ordinary reports of 8 on the commit waited for
    nothing."""
    scene, link = Scene(tmp_path, mode), StartsLink(Hub())
    scene.link = scene.control.link = link
    scene.github.files["develop"] = ALONE
    scene.record.delay = 0.0
    link.first[SHA], link.beyond = False, {OTHER}
    scene.open = [replace(DRAFT, labels=("ci",))]
    scene.tick()
    for one in (outside_start(OTHER), start(checks=("lint",))):
        link.hub.starts[one["id"]] = one
        scene.tick()
        scene.tick()
        assert link.hub.ended[one["id"]][0] == "taken"
    link.first[SHA] = True
    scene.tick()
    scene.tick()
    assert _started(link) == [(7, SHA, "lint")]
    scene.finish()
    scene.tick()
    scene.open = [DRAFT]
    scene.tick()
    kept = scene.control.poll_only[KEY]
    ledger = json.loads((tmp_path / "spool" / LEDGER).read_text(encoding="utf-8"))
    assert (kept.orders | kept.runs | kept.ordered, [entry["number"] for entry in ledger["poll_only"]]) == (set(), [7])
    stood = [(scene.statuses(name), scene.runs(name)) for name in (LINT, ALL)]
    with monkeypatch.context() as patched:
        _unwritable(patched)
        scene.open = [DRAFT, LABELLED]
        for _ in range(3):
            scene.tick()
        assert _started(link) == [(7, SHA, "lint"), (8, SHA, "lint")]
        assert [(scene.statuses(name), scene.runs(name)) for name in (LINT, ALL)] != stood
        assert scene.control._vouched(scene.control.config.repositories[0], 8, SHA, {"lint"})
