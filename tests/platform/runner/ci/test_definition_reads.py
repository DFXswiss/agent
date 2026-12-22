"""The CI controller reads a base's `.agent/ci.json` once per poll (`Controller._definition`, `Controller.definitions`;
row B-058 of docs/platform/github-request-inventory/runner-background.md): every pull request of that base in the poll
is decided on the same file, and the decisions are those of a read per pull request."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from agent_runner.ci.controller import Controller
from agent_runner.ci.github import Pull

from .kit import PR_OWNER, REPO
from .test_controller import DEFINITION, FakeGitHub, FakeLink, _controller

DEVELOP = ("c" * 40, "d" * 40, "e" * 40, "f" * 40)
"""Four heads on `develop`, which defines checks."""
MAIN = ("1" * 40, "2" * 40)
"""Two heads on `main`, which has no `.agent/ci.json` (GitHub answers `404` to each read, and each is counted)."""


class EveryRead(dict[tuple[str, str], bytes | None]):
    """`Controller.definitions` that keeps nothing: the controller reads the definition for every pull request, as
    before this change - the baseline the decisions are compared with."""

    def __contains__(self, key: object) -> bool:
        return False


def _scene(tmp_path: Path, *, every_read: bool) -> tuple[Controller, FakeLink, FakeGitHub, list[str]]:
    control, link, github, _clock, logs = _controller(tmp_path)
    if every_read:
        control.definitions = EveryRead()
    numbers = range(3, 3 + len(DEVELOP) + len(MAIN))
    link.pulls = dict.fromkeys(numbers, PR_OWNER)
    bases = ["develop"] * len(DEVELOP) + ["main"] * len(MAIN)
    github.open = [Pull(number, sha, base) for number, sha, base in zip(numbers, DEVELOP + MAIN, bases, strict=True)]
    github.files = {"develop": DEFINITION}  # `main` has no definition
    return control, link, github, logs


def _decisions(control: Controller, github: FakeGitHub, logs: list[str]) -> dict[str, Any]:
    """What a poll decided: the heads it follows with their definition and checks, the statuses and the log."""
    heads = {
        number: (head.sha, head.definition, head.version, [run.check.name for run in head.runs])
        for (_repo, number), head in sorted(control.heads.items())
    }
    statuses = sorted((sha, context, state, description) for sha, context, state, description, _url in github.statuses)
    return {"heads": heads, "statuses": statuses, "logs": sorted(logs), "errors": dict(control.metrics.github)}


def test_a_poll_reads_each_bases_definition_once_and_decides_as_with_a_read_per_pull_request(tmp_path: Path) -> None:
    """Six pull requests on two bases: a poll sends two reads of the definition instead of six, the first poll (which
    accepts every head) and the next one (which follows them) alike, and every decision is the same as with a read per
    pull request. Without `definitions` the poll sends one read per pull request (`asked` holds six per poll)."""
    before = tmp_path / "before"
    after = tmp_path / "after"
    old, _old_link, old_github, old_logs = _scene(before, every_read=True)
    new, _new_link, new_github, new_logs = _scene(after, every_read=False)
    new.audit_key = old.audit_key  # the audit targets in the log lines are then the same
    for poll in (1, 2):
        asyncio.run(old.poll())
        asyncio.run(new.poll())
        assert len(old_github.asked) == 6 * poll  # one read per pull request, as before the change
        assert len(new_github.asked) == 2 * poll  # one read per base
        assert new_github.asked[-2:] == ["develop", "main"]
        assert _decisions(new, new_github, new_logs) == _decisions(old, old_github, old_logs)
    assert [new.heads[(REPO, number)].definition for number in (3, 7)] == [DEFINITION, None]
    assert "ci.head_without_checks number=7" in new_logs  # `main` has none, read once for both of its heads
    assert new.definitions == {(REPO, "develop"): DEFINITION, (REPO, "main"): None}


def test_the_next_poll_reads_the_definition_again(tmp_path: Path) -> None:
    """The file is kept for one poll only: a change of the base's definition between two polls is read by the next
    poll and ends the heads of that base (`superseded`), as before."""
    control, _link, github, logs = _scene(tmp_path, every_read=False)
    asyncio.run(control.poll())
    github.files["develop"] = DEFINITION.replace(b"pytest", b"pytest -x")
    asyncio.run(control.poll())
    assert github.asked == ["develop", "main"] * 2
    assert sum(line.startswith("ci.head_ended ") and "reason=superseded" in line for line in logs) == len(DEVELOP)
    assert control.definitions[(REPO, "develop")] == github.files["develop"]


def test_a_failed_read_is_not_kept_and_the_next_pull_request_asks_again(tmp_path: Path) -> None:
    """A read GitHub did not answer is `(False, None)` for that pull request only: the next pull request of the base
    in the same poll asks again, and a successful read is then kept for the rest of the poll."""
    control, _link, github, logs = _scene(tmp_path, every_read=False)
    github.fail["definition"] = ["server_error"]
    asyncio.run(control.poll())
    assert github.asked == ["develop", "main"]  # the failed read raises before the double records it
    assert control.metrics.github == {"definition": 1}
    assert "ci.github_failed call=definition error=server_error" in logs
    assert (REPO, 3) not in control.heads  # its acceptance is asked again on the next poll
    assert sorted(number for _repo, number in control.heads) == [4, 5, 6, 7, 8]
    asyncio.run(control.poll())
    assert sorted(number for _repo, number in control.heads) == [3, 4, 5, 6, 7, 8]
    assert github.asked == ["develop", "main", "develop", "main"]
