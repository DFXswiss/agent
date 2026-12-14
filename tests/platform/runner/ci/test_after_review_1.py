"""No CI before Review 1 in the CI controller (ADR-902): no check of `.agent/ci.json` - light
ones included - starts on a pull request before the defect-free Review 1 comment of its current head exists; the label
`ci` does not lift that hold, a draft additionally needs `ci`, a new head needs its own Review 1 comment, and only the
head of a release rule's pull request is not held (its commits were each reviewed in their own pull request). The
Review 1 comment is the one the controller already detects for the heavy checks (ADR-655): the runner's record of this
device (`review`), else the A38 guard's own count at GitHub (`AppGitHub.first_review`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci.controller import HELD, Controller, Head, Metrics, Run
from agent_runner.ci.definition import HEAVY, LIGHT, Check
from agent_runner.ci.github import Commands, Order, Pull

from .kit import SHA, config, config_data
from .test_controller import NEW, _controller, _statuses, _tick


def config_data_repository() -> Any:
    return config().repositories[0]


LIGHT_ONLY = json.dumps({"checks": [{"name": "lint", "kind": "light", "command": "make lint", "cpus": 4}]}).encode()
WALL = 1_000_000.0


def _light(tmp_path: Path, **changes: Any) -> tuple[Controller, Any, Any, list[str]]:
    """A controller whose base defines one light check, and whose runner and GitHub know no Review 1 comment yet."""
    control, link, github, _clock, logs = _controller(tmp_path, **changes)
    github.files["develop"] = LIGHT_ONLY
    github.files["main"] = LIGHT_ONLY
    link.first = {SHA: False, NEW: False}
    return control, link, github, logs


def _started(link: Any) -> list[tuple[int, str, str]]:
    return [(body["head"]["number"], body["head"]["sha"], body["check"]["name"]) for body in link.ops("check")]


def test_a_light_check_waits_for_the_review_1_comment_of_its_head(tmp_path: Path) -> None:
    control, link, github, _logs = _light(tmp_path)
    github.open = [Pull(7, SHA, "develop")]
    for _ in range(3):
        _tick(control)
    assert _started(link) == []
    assert link.ops("capacity") == []  # no VM is even asked for
    assert _statuses(github, "agent/lint")[-1] == ("pending", HELD)
    assert _statuses(github, "agent/ci")[-1] == ("pending", HELD)
    assert control.metrics.held >= 1
    link.first = {SHA: True}  # the Review 1 comment of this head was posted on this device
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]


def test_a_review_1_comment_posted_on_another_device_releases_the_light_check(tmp_path: Path) -> None:
    control, link, github, logs = _light(tmp_path)
    github.open = [Pull(7, SHA, "develop")]
    github.reviewed.add(SHA)  # the A38 guard counts a comment at GitHub as the first run on this head
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    assert "ci.review_found number=7 source=github" in logs


def test_the_controller_reads_a_compact_and_a_spaced_review_block_alike() -> None:
    """The controller uses the guard's parser (`github._block_ok`): unlike the gate's job condition, which looks for the
    compact `"defects":0`, it accepts the spaced form as well (ADR-902)."""
    from agent_runner.ci.github import _block_ok  # noqa: PLC0415

    block = json.dumps({"schema": "a38-review/v2", "head": SHA, "passes": 2, "defects": 0}, separators=(",", ":"))
    body = (
        f"EN:\nFirst review with Local Reviewer 7\n\n<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n"
        "<!-- /A38-REVIEW:v1 -->"
    )
    assert _block_ok(body, SHA)
    assert _block_ok(body.replace('"defects":0', '"defects": 0'), SHA)
    assert not _block_ok(body.replace('"defects":0', '"defects":1'), SHA)
    assert not _block_ok(body, NEW)


@pytest.mark.parametrize("kind", [LIGHT, HEAVY])
def test_the_room_wait_of_every_check_starts_at_the_review_1_finding(kind: str) -> None:
    """`agent_ci_oldest_room_wait_seconds` (ADR-817) counts from the later of the queueing and the Review 1 finding for
    a light check as for a heavy one: before the finding a check waits for the review, not for room."""
    check = Check("lint", "make lint", 4, 600, kind=kind)
    repository = config_data_repository()
    head = Head(repository, 7, SHA, None, [Run(check, 0.0)], reviewed=True, reviewed_at=3600.0)
    assert "agent_ci_oldest_room_wait_seconds 60" in Metrics().render([head], 3660.0)
    held = Head(repository, 8, SHA, None, [Run(check, 0.0)])
    assert "agent_ci_oldest_room_wait_seconds 0" in Metrics().render([held], 3660.0)


def test_the_label_ci_does_not_lift_the_hold(tmp_path: Path) -> None:
    control, link, github, _logs = _light(tmp_path)
    for labels in [("ci",), ("CI",), ("ci", "unblocks-develop")]:
        github.open = [Pull(7, SHA, "develop", labels=labels)]
        _tick(control)
        github.open = [Pull(7, SHA, "develop", draft=True, labels=labels)]
        _tick(control)
    assert _started(link) == []


def test_a_draft_needs_both_the_label_ci_and_the_review_1_comment(tmp_path: Path) -> None:
    control, link, github, _logs = _light(tmp_path)
    link.first = {SHA: True}
    github.reviewed.add(SHA)
    github.open = [Pull(7, SHA, "develop", draft=True)]  # reviewed, but a draft without `ci`
    for _ in range(2):
        _tick(control)
    assert _started(link) == []
    assert github.statuses == []
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]


def test_a_new_head_voids_the_review_1_comment_of_the_older_one(tmp_path: Path) -> None:
    control, link, github, _logs = _light(tmp_path)
    link.first = {SHA: True, NEW: False}
    github.open = [Pull(7, SHA, "develop")]
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    github.open = [Pull(7, NEW, "develop")]
    for _ in range(3):
        _tick(control)
    assert [body["reason"] for body in link.ops("cancel")] == ["superseded"]
    assert _started(link) == [(7, SHA, "lint")]  # nothing for the new head
    assert _statuses(github, "agent/lint")[-1] == ("pending", HELD)
    link.first = {SHA: True, NEW: True}
    _tick(control)
    assert _started(link) == [(7, SHA, "lint"), (7, NEW, "lint")]


def test_a_light_check_a_command_names_waits_for_review_1_as_well(tmp_path: Path) -> None:
    control, link, github, _logs = _light(tmp_path)
    orders = [Order(1, 7, SHA, ("lint",), WALL + 1)]

    async def commands(repository: Any) -> Commands:
        return Commands(tuple(orders))

    control.commands = commands
    github.open = [Pull(7, SHA, "develop", draft=True)]
    for _ in range(2):
        _tick(control)
    assert _started(link) == []
    assert _statuses(github, "agent/lint")[-1] == ("pending", HELD)


def test_only_the_head_of_a_release_rule_is_not_held(tmp_path: Path) -> None:
    """A release pull request gets no review comments by the repository's rule: its light checks start at once. A pull
    request into the same base from another branch, or from a fork's branch of the same name, is held."""
    repository = {**config_data()["repositories"][0], "releases": [{"head": "develop", "base": "main"}]}
    control, link, github, _logs = _light(tmp_path, repositories=[repository])
    github.open = [
        Pull(9, SHA, "main", head_ref="develop", same_repository=True),  # as the controller opens it: no draft
        Pull(7, NEW, "develop"),
        Pull(8, NEW, "main", head_ref="develop", same_repository=False),  # a fork's branch of the same name
    ]
    for _ in range(2):
        _tick(control)
    assert _started(link) == [(9, SHA, "lint")]
