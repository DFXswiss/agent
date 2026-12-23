"""The CI controller takes the hub's starts of heavy checks (step 2b of `agent_runner.ci.controller`,
docs/platform/pull-request-records.md "The comments end"): a start of the current head becomes the same pending
command as a person's comment `/agent-ci run`, is ended `taken` at the hub exactly once and starts its checks once; a
refusal of the hub takes it back; a name that is no heavy check is ended `unknown_check`, a start for another head
`not_the_head` after `START_WAIT_S`; an older runner without the operation switches the reading off."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_runner.ci.controller import START_WAIT_S, Controller
from agent_runner.ci.link import LinkRefused

from .kit import REPO, SHA
from .test_controller import HEAVY_DEFINITION, NEW, FakeLink, _controller, _tick

START = "01930000-0000-7000-8000-000000000001"


class StartsLink(FakeLink):
    """The runner's CI area with the hub's open starts (`starts`, `start_end`) in memory."""

    def __init__(self) -> None:
        super().__init__()
        self.starts: list[dict[str, Any]] = []
        self.refuse_end: str | None = None
        self.unknown = False

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op == "starts":
            self.calls.append((op, body))
            if self.unknown:
                raise LinkRefused("unknown_op")
            return {"starts": [dict(start) for start in self.starts]}
        if op == "start_end":
            self.calls.append((op, body))
            if self.refuse_end is not None:
                raise LinkRefused(self.refuse_end)
            self.starts = [start for start in self.starts if start["id"] != body["start_id"]]
            return {"state": body["outcome"]}
        return await super().call(op, **body)


def start(number: int = 7, sha: str = SHA, checks: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "id": START,
        "repo": REPO.lower(),
        "number": number,
        "head_sha": sha,
        "checks": list(checks),
        "created_at": "2026-12-23T18:00:00.000Z",
    }


def _setup(tmp_path: Path) -> tuple[Controller, StartsLink, Any, list[float], list[str]]:
    control, _link, github, clock, logs = _controller(tmp_path)
    link = StartsLink()
    control.link = link
    github.files["develop"] = HEAVY_DEFINITION
    return control, link, github, clock, logs


def _started(link: FakeLink) -> list[tuple[int, str, str]]:
    return [(body["head"]["number"], body["head"]["sha"], body["check"]["name"]) for body in link.ops("check")]


def test_a_start_of_the_current_head_starts_every_heavy_check_once(tmp_path: Path) -> None:
    control, link, _github, clock, logs = _setup(tmp_path)
    link.starts = [start()]
    _tick(control)
    assert _started(link) == [(7, SHA, "unit"), (7, SHA, "lint")]
    assert link.ops("start_end") == [{"start_id": START, "outcome": "taken", "reason": None}]
    assert "ci.start number=7 checks=heavy" in logs
    for _ in range(3):
        clock[0] += 10.0
        _tick(control)
    assert len(link.ops("check")) == 2  # taken once, started once
    assert len(link.ops("start_end")) == 1


def test_a_start_names_its_checks(tmp_path: Path) -> None:
    control, link, _github, _clock, _logs = _setup(tmp_path)
    link.starts = [start(checks=("lint",))]
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]


def test_a_start_the_hub_refuses_to_end_is_taken_back(tmp_path: Path) -> None:
    """Another controller took it, or it expired: nothing starts here."""
    control, link, _github, _clock, logs = _setup(tmp_path)
    link.starts = [start()]
    link.refuse_end = "ended"
    _tick(control)
    assert _started(link) == []
    assert (REPO.lower(), 7) not in control.pending
    assert "ci.start_refused number=7 outcome=taken code=ended" in logs


def test_a_name_that_is_no_heavy_check_is_refused(tmp_path: Path) -> None:
    control, link, _github, _clock, _logs = _setup(tmp_path)
    link.starts = [start(checks=("nonexistent",))]
    _tick(control)
    assert _started(link) == []
    assert link.ops("start_end") == [{"start_id": START, "outcome": "refused", "reason": "unknown_check"}]


def test_a_start_of_another_head_waits_and_is_then_refused(tmp_path: Path) -> None:
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.starts = [start(sha=NEW)]
    _tick(control)
    assert link.ops("start_end") == []  # the head may be newer than this poll's list
    clock[0] += START_WAIT_S
    _tick(control)
    assert link.ops("start_end") == [{"start_id": START, "outcome": "refused", "reason": "not_the_head"}]
    assert _started(link) == []


def test_a_start_of_a_pull_request_that_is_not_open_is_refused(tmp_path: Path) -> None:
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.starts = [start(number=99)]
    _tick(control)
    clock[0] += START_WAIT_S
    _tick(control)
    assert link.ops("start_end") == [{"start_id": START, "outcome": "refused", "reason": "not_open"}]


def test_an_older_runner_switches_the_reading_off(tmp_path: Path) -> None:
    control, link, _github, clock, logs = _setup(tmp_path)
    link.unknown = True
    _tick(control)
    clock[0] += 10.0
    _tick(control)
    assert len(link.ops("starts")) == 1
    assert logs.count("ci.starts_off reason=unknown_op") == 1
    assert control.starts_on is False


def test_without_starts_the_controller_works_as_before(tmp_path: Path) -> None:
    """The hub's switch off: the runner answers no starts, and a heavy check starts on nothing but a comment."""
    control, link, _github, _clock, _logs = _setup(tmp_path)
    _tick(control)
    assert _started(link) == []
    assert link.ops("start_end") == []
