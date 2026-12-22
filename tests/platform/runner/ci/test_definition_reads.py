"""The CI controller keeps a base's missing `.agent/ci.json` for the rest of a poll (`Controller._definition`,
`Controller.missing_definitions`; row B-058 of docs/platform/github-request-inventory/runner-background.md): a `404`
is counted by GitHub and never kept by the client, so a base without the file costs one counted read per poll instead
of one per pull request; a base with the file is read for every pull request as before."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from agent_runner.ci.controller import Controller
from agent_runner.ci.github import Pull
from agent_runner.ci.repos import Repository

from .kit import PR_OWNER, REPO
from .test_controller import DEFINITION, FakeGitHub, FakeLink, _controller

DEVELOP = ("c" * 40, "d" * 40, "e" * 40, "f" * 40)
"""Four heads on `develop`, which defines checks."""
MAIN = ("1" * 40, "2" * 40, "3" * 40)
"""Three heads on `main`, which has no `.agent/ci.json` (GitHub answers `404` to each read, and counts each)."""
CHANGED = DEFINITION.replace(b"pytest", b"pytest -x")


class EveryRead(set[tuple[str, str]]):
    """`Controller.missing_definitions` that keeps nothing: the controller reads the definition for every pull request,
    as before this change - the baseline the decisions are compared with."""

    def __contains__(self, key: object) -> bool:
        return False


class ChangingGitHub(FakeGitHub):
    """GitHub whose file on `base` becomes `raw` right after the first read of `base` (a merge during the poll)."""

    def __init__(self, spool: Path, base: str, raw: bytes) -> None:
        super().__init__(spool)
        self.base, self.raw = base, raw

    async def definition(self, repository: Repository, ref: str) -> bytes | None:
        found = await super().definition(repository, ref)
        if ref == self.base:
            self.files[ref] = self.raw
        return found


def _scene(
    tmp_path: Path, *, every_read: bool = False, develop: tuple[str, ...] = DEVELOP, main: tuple[str, ...] = MAIN
) -> tuple[Controller, FakeLink, FakeGitHub, list[str]]:
    control, link, github, _clock, logs = _controller(tmp_path)
    if every_read:
        control.missing_definitions = EveryRead()
    numbers = range(3, 3 + len(develop) + len(main))
    link.pulls = dict.fromkeys(numbers, PR_OWNER)
    bases = ["develop"] * len(develop) + ["main"] * len(main)
    github.open = [Pull(number, sha, base) for number, sha, base in zip(numbers, develop + main, bases, strict=True)]
    github.files = {"develop": DEFINITION}  # `main` has no definition
    return control, link, github, logs


def _changing(control: Controller, base: str, raw: bytes) -> ChangingGitHub:
    plain = control.github
    assert isinstance(plain, FakeGitHub)
    github = ChangingGitHub(plain.spool, base, raw)
    github.open, github.files = plain.open, dict(plain.files)
    control.github = github
    return github


def _decisions(control: Controller, github: FakeGitHub, logs: list[str]) -> dict[str, Any]:
    """What a poll decided: the heads it follows with their definition and checks, the statuses and the log."""
    heads = {
        number: (head.sha, head.definition, head.version, [run.check.name for run in head.runs])
        for (_repo, number), head in sorted(control.heads.items())
    }
    statuses = sorted((sha, context, state, description) for sha, context, state, description, _url in github.statuses)
    return {"heads": heads, "statuses": statuses, "logs": sorted(logs), "errors": dict(control.metrics.github)}


def test_a_base_without_the_file_costs_one_counted_read_per_poll_and_the_decisions_stay(tmp_path: Path) -> None:
    """Seven pull requests, four on a base with the file and three on one without: the old behaviour reads seven times
    per poll, three of them counted `404`s; the new one reads five times, one `404`. The base with the file is read for
    every pull request as before (`304` at GitHub, not counted). Every decision is the same."""
    old, _old_link, old_github, old_logs = _scene(tmp_path / "before", every_read=True)
    new, _new_link, new_github, new_logs = _scene(tmp_path / "after")
    new.audit_key = old.audit_key  # the audit targets in the log lines are then the same
    for poll in (1, 2):
        asyncio.run(old.poll())
        asyncio.run(new.poll())
        assert old_github.asked.count("develop") == new_github.asked.count("develop") == len(DEVELOP) * poll
        assert old_github.asked.count("main") == len(MAIN) * poll  # one counted `404` per pull request
        assert new_github.asked.count("main") == poll  # one counted `404` per poll
        assert _decisions(new, new_github, new_logs) == _decisions(old, old_github, old_logs)
    assert [new.heads[(REPO, number)].definition for number in (3, 7, 8, 9)] == [DEFINITION, None, None, None]
    assert new.missing_definitions == {(REPO, "main")}


def test_a_file_added_to_a_base_during_a_poll_is_seen_by_the_next_poll(tmp_path: Path) -> None:
    """The one window the kept miss opens: the file comes to `main` right after the poll's first read of it. The other
    heads of `main` in that poll are still followed without checks (a read per pull request would have seen the file
    for them already); the next poll reads `main` again, ends them and checks them with the new definition."""
    control, _link, _plain, logs = _scene(tmp_path, develop=(), main=MAIN)
    github = _changing(control, "main", DEFINITION)
    asyncio.run(control.poll())
    assert github.asked == ["main"]
    assert [control.heads[(REPO, number)].definition for number in (3, 4, 5)] == [None, None, None]
    asyncio.run(control.poll())
    # read for every followed head, which ends as superseded, and again when it is accepted anew: it is found now
    assert github.asked == ["main"] * (1 + 2 * len(MAIN))
    assert control.missing_definitions == set()
    assert [control.heads[(REPO, number)].definition for number in (3, 4, 5)] == [DEFINITION] * 3
    assert sum("reason=superseded" in line for line in logs) == len(MAIN)


def test_a_found_definition_is_read_for_every_pull_request(tmp_path: Path) -> None:
    """A found file is not kept: when the base's file changes during the poll, every later pull request of that base is
    decided on the changed file in the same poll, as before."""
    control, _link, _plain, _logs = _scene(tmp_path, main=())
    github = _changing(control, "develop", CHANGED)
    asyncio.run(control.poll())
    assert github.asked == ["develop"] * len(DEVELOP)
    definitions = [control.heads[(REPO, number)].definition for number in (3, 4, 5, 6)]
    assert definitions == [DEFINITION, CHANGED, CHANGED, CHANGED]


def test_a_failed_read_is_not_kept_and_the_next_pull_request_asks_again(tmp_path: Path) -> None:
    """A read GitHub did not answer is `(False, None)` for that pull request only: the next pull request of the base
    asks again, and only its `404` is kept for the rest of the poll."""
    control, _link, github, logs = _scene(tmp_path, develop=())
    github.fail["definition"] = ["server_error"]
    asyncio.run(control.poll())
    assert github.asked == ["main"]  # the failed read raises before the double records it; the third is not sent
    assert control.metrics.github == {"definition": 1}
    assert "ci.github_failed call=definition error=server_error" in logs
    assert sorted(number for _repo, number in control.heads) == [4, 5]  # 3 is accepted again on the next poll
    asyncio.run(control.poll())
    assert sorted(number for _repo, number in control.heads) == [3, 4, 5]
    assert github.asked == ["main", "main"]
