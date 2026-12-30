"""The controller's side of a CI check on another device with room (ML-20, `Controller._elsewhere`): it names the head's
short-lived download link with the check only when the runner's `capacity` with the owner answers `elsewhere` and
GitHub gave the link; every other case waits for room on this device as before. The runner's socket and GitHub are the
in-memory doubles of `test_controller.py`."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from agent_runner.ci.controller import Controller, Head
from agent_runner.ci.github import GitHubUnavailable
from agent_runner.ci.link import LinkDown, LinkRefused
from agent_runner.ci.repos import Repository

from .kit import PR_OWNER, REPO, SHA
from .test_controller import FakeGitHub, FakeLink, _controller, _tick

URL = "https://codeload.github.com/example-org/example-repo/legacy.tar.gz/" + SHA + "?token=short-lived"
SIZE = {"cpus": 4}


class RoomElsewhere(FakeLink):
    """A runner without room on its own device: `capacity` without the owner answers no room (`slot`); with the owner
    it answers `elsewhere` when `elsewhere` holds (another device of the workgroup has room)."""

    def __init__(self) -> None:
        super().__init__()
        self.elsewhere = True

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op == "capacity":
            self.calls.append((op, body))
            failing = self.fail.get(op)
            if failing:
                raise failing.pop(0)
            if "owner" in body:
                return {"fits": True, "reason": None, "elsewhere": True} if self.elsewhere else {"fits": False}
            return {"fits": False, "reason": "slot"}
        return await super().call(op, **body)


class LinkingGitHub(FakeGitHub):
    """GitHub with the tarball's redirect (`AppGitHub.archive_url`): `link` is its answer (an exception: raised)."""

    def __init__(self, spool: Path) -> None:
        super().__init__(spool)
        self.link: object = URL
        self.linked: list[tuple[str, str]] = []

    async def archive_url(self, repository: Repository, sha: str) -> object:
        self.linked.append((repository.repo, sha))
        if isinstance(self.link, Exception):
            raise self.link
        return self.link


def _setup(tmp_path: Path) -> tuple[Controller, RoomElsewhere, LinkingGitHub, list[str]]:
    control, _link, github, clock, logs = _controller(tmp_path)
    link, linking = RoomElsewhere(), LinkingGitHub(github.spool)
    control.link, control.github = link, linking
    CLOCKS[id(control)] = clock
    return control, link, linking, logs


CLOCKS: dict[int, list[float]] = {}
"""The controller's monotonic clock of each `_setup`, so a test moves it on as `test_controller.py` does."""


def _head(control: Controller) -> Head:
    asyncio.run(control.poll())  # the head with its owner (`pull`) and its archive in the spool
    head = control.heads[(REPO, 7)]
    assert head.attribution is not None
    assert head.archive is not None
    return head


def test_the_link_goes_with_the_check_when_another_device_has_room(tmp_path: Path) -> None:
    control, link, github, _logs = _setup(tmp_path)
    head = _head(control)
    assert asyncio.run(control._elsewhere(head, SIZE)) is True
    assert github.linked == []  # asked only for a check that goes there now (`_start`)
    assert asyncio.run(control._link_away(head)) == URL
    assert link.ops("capacity")[-1] == {"cpus": 4, "owner": PR_OWNER.body()}
    assert github.linked == [(REPO, SHA)]


def test_the_checks_of_a_head_start_with_the_link_through_a_tick(tmp_path: Path) -> None:
    control, link, _github, _logs = _setup(tmp_path)
    asyncio.run(control.poll())
    CLOCKS[id(control)][0] = 103.0
    _tick(control, poll=False)
    started = link.ops("check")
    assert [body["check"]["name"] for body in started] == ["unit", "lint"]
    assert all(body["fetch"] == {"url": URL} for body in started)


def test_no_link_without_room_elsewhere_or_without_an_answer_of_the_runner(tmp_path: Path) -> None:
    control, link, github, _logs = _setup(tmp_path)
    head = _head(control)
    link.elsewhere = False
    assert asyncio.run(control._elsewhere(head, SIZE)) is False
    link.fail["capacity"] = [LinkDown("x"), LinkRefused("vm_size_invalid")]
    assert asyncio.run(control._elsewhere(head, SIZE)) is False
    assert asyncio.run(control._elsewhere(head, SIZE)) is False
    assert github.linked == []  # GitHub is asked only once another device has room


def test_no_link_when_github_does_not_give_one(tmp_path: Path) -> None:
    control, _link, github, logs = _setup(tmp_path)
    head = _head(control)
    github.link = GitHubUnavailable("unreachable")
    before = control.metrics.github["archive"]
    assert asyncio.run(control._link_away(head)) is None
    assert control.metrics.github["archive"] == before + 1
    assert any(line.startswith("ci.github_failed call=archive_url") for line in logs)
    github.link = None  # an answer that is no link
    assert asyncio.run(control._link_away(head)) is None


def test_no_link_for_a_client_without_it_or_a_head_without_owner_or_archive(tmp_path: Path) -> None:
    control, link, github, _logs = _setup(tmp_path)
    head = _head(control)
    for changed in (Head(head.repository, 7, SHA, None, archive=head.archive), Head(head.repository, 7, SHA, None)):
        assert asyncio.run(control._elsewhere(changed, SIZE)) is False
    without = Head(head.repository, 7, SHA, head.attribution)  # no archive yet
    assert asyncio.run(control._elsewhere(without, SIZE)) is False
    control.github = FakeGitHub(github.spool)  # a GitHub client without `archive_url`
    assert asyncio.run(control._elsewhere(head, SIZE)) is False
    assert not [body for body in link.ops("capacity") if "owner" in body]
