"""The CI controller keeps a base's missing `.agent/ci.json` for the rest of a poll (`Controller._definition`,
`Controller.missing_definitions`; row B-058 of docs/platform/github-request-inventory/runner-background.md): a `404`
is counted by GitHub and never kept by the client, so a base without the file costs one counted read per poll instead
of one per pull request; a base with the file is read for every pull request as before. The kept miss stands only for
pull requests the controller holds no evidence of a definition for (`Controller._undefined`)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci.controller import Controller
from agent_runner.ci.definition import version_of
from agent_runner.ci.github import Pull
from agent_runner.ci.repos import Repository

from .kit import PR_OWNER, REPO
from .test_controller import DEFINITION, FakeGitHub, FakeLink, _controller, _tick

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


class FlickeringGitHub(FakeGitHub):
    """GitHub that answers the next read of each base in `gone` with `404` once (a transient answer, or a file removed
    and restored within the poll), and the file after it."""

    def __init__(self, spool: Path) -> None:
        super().__init__(spool)
        self.gone: list[str] = []

    async def definition(self, repository: Repository, ref: str) -> bytes | None:
        if ref in self.gone:
            self.gone.remove(ref)
            self.asked.append(ref)
            return None
        return await super().definition(repository, ref)


MODES = ("every_read", "kept_for_all", "evidence")
"""`every_read`: a read per pull request (the baseline before #2067); `kept_for_all`: the kept miss stands for every
pull request (head 0f37b076 of #2067, the regression Review 2 found); `evidence`: this head."""


def _mode(control: Controller, mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if mode == "every_read":
        control.missing_definitions = EveryRead()
    elif mode == "kept_for_all":
        original = Controller._definition

        async def kept_for_all(
            self: Controller, repository: Repository, ref: str, *, kept: bool = True
        ) -> tuple[bool, bytes | None]:
            return await original(self, repository, ref, kept=True)

        monkeypatch.setattr(Controller, "_definition", kept_for_all)


def _flickering(tmp_path: Path, pulls: list[Pull]) -> tuple[Controller, FlickeringGitHub, list[str]]:
    control, link, plain, _clock, logs = _controller(tmp_path)
    github = FlickeringGitHub(plain.spool)
    github.open, github.files = pulls, {"develop": DEFINITION}
    link.pulls = dict.fromkeys((pull.number for pull in pulls), PR_OWNER)
    control.github = github
    return control, github, logs


def _ledger(control: Controller, numbers: tuple[int, ...]) -> list[dict[str, Any]]:
    """The ledger's entries of the heads `numbers`, without the link of their page (its run ID is drawn per start)."""
    entries = json.loads(control.ledger_text or "{}").get("heads", [])
    return [
        {key: value for key, value in entry.items() if key != "link"} for entry in entries if entry["number"] in numbers
    ]


def _errors(github: FakeGitHub) -> int:
    return sum(state == "error" for _sha, _context, state, _description, _url in github.statuses)


def _superseded(logs: list[str]) -> int:
    return sum(line.startswith("ci.head_ended ") and line.endswith("reason=superseded") for line in logs)


def test_one_404_of_a_base_with_the_file_ends_only_the_head_that_read_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2067: four heads followed with the base's definition and running checks; in the next poll the
    first read of the base answers `404` once. With a read per pull request that supersedes the one head that read it
    (3 `error` statuses: unit, lint and the aggregate); with the miss kept for every pull request (head 0f37b076) it
    superseded all four (12 `error` statuses). Now the heads with a definition read for themselves: the same one head as
    the baseline, and the other three - their decisions, statuses and ledger entries - are untouched. The one
    difference to the baseline is the window the kept miss leaves: the superseded head is accepted again in the same
    poll without evidence of a definition, so it takes the miss and is followed without checks until the next poll."""
    pulls = [Pull(number, sha, "develop") for number, sha in zip(range(3, 7), DEVELOP, strict=True)]
    found: dict[str, tuple[int, int, Any, list[Any]]] = {}
    for mode in MODES:
        with monkeypatch.context() as patch:
            control, github, logs = _flickering(tmp_path / mode, list(pulls))
            _mode(control, mode, patch)
            control.audit_key = b"k" * 32  # the same audit targets in every mode
            _tick(control)  # accepted, and their checks run
            github.gone = ["develop"]
            asyncio.run(control.poll())
            others = {
                number: (head.sha, head.definition, [(run.check.name, run.state) for run in head.runs])
                for (_repo, number), head in sorted(control.heads.items())
                if number != 3
            }
            found[mode] = (_superseded(logs), _errors(github), others, _ledger(control, (4, 5, 6)))
            first = control.heads[(REPO, 3)].definition
            asyncio.run(control.poll())  # the next poll reads the base again
            assert control.heads[(REPO, 3)].definition == DEFINITION
            assert (mode, first) in {("every_read", DEFINITION), ("kept_for_all", None), ("evidence", None)}
    table = {mode: found[mode][:2] for mode in MODES}
    assert table == {"every_read": (1, 3), "kept_for_all": (4, 12), "evidence": (1, 3)}
    assert found["evidence"][2:] == found["every_read"][2:]
    assert len(found["evidence"][3]) == 3  # the three heads keep their open checks in the ledger


def test_a_head_with_a_waiting_ended_run_reads_its_definition_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2067: a draft whose head has an ended run of an earlier start with a waiting retry decision
    (`ended_runs`, `_waits`) is decided by `_waiting_version`. After another pull request of the base took a `404` in
    the same poll, the miss kept for every pull request (head 0f37b076) gave it `version_of(None)`, and `_end_waiting`
    gave the waiting run its last word `error`. Now such a head reads for itself: its run keeps waiting, as with a read
    per pull request, and the head is followed to restore it."""
    sha = "9" * 40
    pulls = [Pull(3, DEVELOP[0], "develop"), Pull(4, sha, "develop", draft=True)]
    found: dict[str, tuple[bool, int, bool]] = {}
    for mode in MODES:
        with monkeypatch.context() as patch:
            control, github, _logs = _flickering(tmp_path / mode, list(pulls))
            _mode(control, mode, patch)
            repository = control.config.repositories[0]
            key = (repository.key, 4, sha, version_of(DEFINITION), "unit")
            control.ended_runs[key] = (0, "error", 1, False, "vm_lost", None, 999_000.0)
            control.ledger_loaded = True  # the ended run stands for what the ledger of the earlier start held
            github.gone = ["develop"]  # the first read of the poll, that of pull request 3, answers `404`
            asyncio.run(control.poll())
            waits = key in control.ended_runs or any(run.check.name == "unit" for run in _runs(control, 4))
            errors = sum(item.sha == sha and item.state == "error" for item in control.leftovers)
            found[mode] = (waits, errors, (REPO, 4) in control.heads)
    assert found == {
        "every_read": (True, 0, True),
        "kept_for_all": (False, 2, False),
        "evidence": (True, 0, True),
    }


def _runs(control: Controller, number: int) -> list[Any]:
    head = control.heads.get((REPO, number))
    return [] if head is None else list(head.runs)
