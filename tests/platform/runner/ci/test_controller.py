"""The CI controller (`agent_runner.ci.controller`): which pull request heads it checks, the checks it starts through
the runner, the commit statuses, the chain to the task and its workgroup for billing and audit, metrics and the
service loop (spec 16 section 18.1). The runner's socket and GitHub are in-memory doubles here; `test_area.py`,
`test_link.py` and `test_github.py` cover the real ones."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import signal
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_runner.ci.controller import (
    ARCHIVE_KEEP_S,
    Controller,
    Head,
    Metrics,
    Run,
    describe,
    main,
    serve,
    target_of,
    write_metrics,
)
from agent_runner.ci.definition import Check
from agent_runner.ci.github import GitHubUnavailable, Pull
from agent_runner.ci.link import LinkDown, LinkRefused
from agent_runner.ci.repos import Repository

from .kit import FIXED_TASK, OTHER_OWNER, PR_OWNER, PR_TASK, REPO, SHA, config, write_config

NEW = "b" * 40
DEFINITION = json.dumps(
    {"checks": [{"name": "unit", "command": "pytest"}, {"name": "lint", "command": "make lint", "size": "large"}]}
).encode()
VERSION = hashlib.sha256(DEFINITION).hexdigest()[:12]
TASK_URL = "https://agent.test/tasks/{task_id}"


class FakeLink:
    """The runner's CI area in memory."""

    def __init__(self) -> None:
        self.pulls: dict[int, Any] = {7: PR_OWNER, 8: OTHER_OWNER}
        self.fits: dict[str, bool] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.audits: list[dict[str, Any]] = []
        self.fail: dict[str, list[Exception]] = {}
        self.results: dict[str, dict[str, Any]] = {}
        self.next_check = 0

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        self.calls.append((op, body))
        failing = self.fail.get(op)
        if failing:
            raise failing.pop(0)
        if op == "pull":
            owner = self.pulls.get(body["number"])
            return {"owner": None if owner is None else owner.body()}
        if op == "capacity":
            return {"fits": self.fits.get(body["size"], True)}
        if op == "check":
            self.next_check += 1
            check_id = f"ck-{self.next_check:012x}"
            self.results[check_id] = {"state": "running"}
            return {"check_id": check_id}
        if op == "result":
            return dict(self.results[body["check_id"]])
        if op == "audit":
            self.audits.append(body)
        return {}

    def ops(self, name: str) -> list[dict[str, Any]]:
        return [body for op, body in self.calls if op == name]

    def finish(self, check_id: str, state: str = "passed", **changes: Any) -> None:
        self.results[check_id] = {
            "state": state,
            "exit_code": 0 if state == "passed" else 1,
            "duration_ms": 125_000,
            "summary": {"passed": 3, "failed": 0, "skipped": None, "errors": None},
            "reason": None,
            "workvm_id": "wvm-0000000a",
            **changes,
        }


class FakeGitHub:
    """The app's calls at GitHub in memory."""

    def __init__(self, spool: Path) -> None:
        self.spool = spool
        self.open: list[Pull] = [Pull(7, SHA, "develop")]
        self.files: dict[str, bytes | None] = {"develop": DEFINITION}
        """`.agent/ci.json` by ref (a branch or a head SHA)."""
        self.asked: list[str] = []
        self.statuses: list[tuple[str, str, str, str, str | None]] = []
        self.fail: dict[str, list[str]] = {}
        self.archives: list[Path] = []

    def _fail(self, call: str) -> None:
        failing = self.fail.get(call)
        if failing:
            raise GitHubUnavailable(failing.pop(0))

    async def open_pulls(self, repository: Repository) -> list[Pull]:
        self._fail("open_pulls")
        return list(self.open)

    async def definition(self, repository: Repository, ref: str) -> bytes | None:
        self._fail("definition")
        self.asked.append(ref)
        return self.files.get(ref)

    async def archive(self, repository: Repository, sha: str, target: Path) -> int:
        self._fail("archive")
        target.write_bytes(b"tar.gz of " + sha.encode())
        self.archives.append(target)
        return 10

    async def status(
        self,
        repository: Repository,
        sha: str,
        *,
        state: str,
        context: str,
        description: str,
        target_url: str | None = None,
    ) -> None:
        self._fail("status")
        self.statuses.append((sha, context, state, description, target_url))


def _controller(tmp_path: Path, **changes: Any) -> tuple[Controller, FakeLink, FakeGitHub, list[float], list[str]]:
    spool = tmp_path / "spool"
    spool.mkdir(parents=True, exist_ok=True)
    clock = [100.0]
    logs: list[str] = []
    link, github = FakeLink(), FakeGitHub(spool)
    settings = config(**{"spool": str(spool), "task_url": TASK_URL, **changes})
    control = Controller(settings, link, github, logs.append, clock=lambda: clock[0], wall=lambda: 1_000_000.0)
    return control, link, github, clock, logs


def _tick(control: Controller, *, poll: bool = True) -> None:
    async def main_() -> None:
        if poll:
            await control.poll()
        await control.advance()

    asyncio.run(main_())


def _statuses(github: FakeGitHub, context: str) -> list[tuple[str, str]]:
    """`(state, description)` of a context, the description without the digest of the definition in front."""
    return [
        (state, re.sub(r"^\[[0-9a-f]{12}\] ", "", description))
        for _sha, found, state, description, _url in github.statuses
        if found == context
    ]


def test_an_agent_pull_request_is_checked_and_its_statuses_follow_the_checks(tmp_path: Path) -> None:
    control, link, github, clock, logs = _controller(tmp_path)
    asyncio.run(control.poll())
    assert link.ops("pull") == [{"repo": REPO, "number": 7}]
    assert _statuses(github, "agent/unit") == [("pending", "queued")]
    assert github.statuses[0][3] == f"[{VERSION}] queued"  # under the digest of the base's definition
    assert github.statuses[0][4] == f"https://agent.test/tasks/{PR_TASK}"
    archive = github.archives[0]
    assert archive.parent == control.config.spool
    assert archive.exists()
    clock[0] = 103.0
    _tick(control, poll=False)
    started = link.ops("check")
    assert [body["check"]["name"] for body in started] == ["unit", "lint"]
    assert started[0] == {
        "owner": PR_OWNER.body(),
        "archive": archive.name,
        "key": f"{REPO}#7@{SHA}/{VERSION}/unit",
        "check": {"name": "unit", "command": "pytest", "cwd": ".", "size": "standard", "timeout_seconds": 3600},
    }
    assert [body["size"] for body in link.ops("capacity")] == ["standard", "large"]
    assert _statuses(github, "agent/unit") == [("pending", "queued"), ("pending", "running")]
    _tick(control)  # the same head: nothing new
    assert len(link.ops("pull")) == 1
    link.finish("ck-000000000001")
    link.finish("ck-000000000002", "failed", summary={"passed": 1, "failed": 2, "skipped": None, "errors": None})
    clock[0] = 200.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("success", "passed in 2m05s: 3 passed, 0 failed")
    assert _statuses(github, "agent/lint")[-1] == ("failure", "failed in 2m05s: 1 passed, 2 failed")
    assert not archive.exists()  # every check ended
    _tick(control, poll=False)
    assert len(github.statuses) == 6  # nothing posted twice
    stages = [(audit["task_id"], audit["detail"]["stage"], audit["result"]) for audit in link.audits]
    assert stages == [(PR_TASK, "accepted", "ok"), (PR_TASK, "ended", "ok"), (PR_TASK, "ended", "failed")]
    ended = link.audits[1]
    assert ended["target_id"] == f"pull:7:{SHA[:12]}:unit"
    assert ended["detail"] == {
        "stage": "ended",
        "event": "pull_request",
        "basis": "pull_request",
        "reason": None,
        "result": "passed",
        "size": "standard",
        "duration_ms": 125_000,
        "workvm_id": "wvm-0000000a",
    }
    assert control.metrics.accepted == 1
    assert control.metrics.ended == {"passed": 1, "failed": 1}
    assert control.metrics.pickup == [6.0, 2]
    assert "ci.head_accepted number=7 checks=2" in "\n".join(logs)
    assert not any(REPO in line or "pytest" in line for line in logs)


def test_the_controller_names_its_app_to_the_runner_on_every_tick(tmp_path: Path) -> None:
    """Spec 16 section 18.1 step 7: the slug is read at GitHub once (again after a failure) and named to the runner on
    every tick, which keeps it in memory only; a runner that is away or refuses is asked again on the next tick."""
    control, link, _github, _clock, logs = _controller(tmp_path)
    _tick(control, poll=False)
    assert link.ops("app") == []  # without the read of the slug nothing is named
    answers: list[str | GitHubUnavailable] = [GitHubUnavailable("unreachable"), "example-agent-ci"]

    async def app_slug() -> str:
        answer = answers.pop(0)
        if isinstance(answer, GitHubUnavailable):
            raise answer
        return answer

    control.app = app_slug
    _tick(control, poll=False)
    assert link.ops("app") == []
    assert "ci.github_failed call=app error=unreachable" in logs
    assert control.metrics.github["app"] == 1
    _tick(control, poll=False)
    _tick(control, poll=False)
    assert link.ops("app") == [{"slug": "example-agent-ci"}] * 2
    assert answers == []  # read at GitHub once
    link.fail["app"] = [LinkDown("x"), LinkRefused("unknown_op")]
    for _ in range(3):
        _tick(control, poll=False)
    assert len(link.ops("app")) == 5


def test_a_pull_request_a_person_opened_is_refused_once_under_the_fixed_task(tmp_path: Path) -> None:
    control, link, github, _clock, logs = _controller(tmp_path)
    github.open = [Pull(9, SHA, "develop")]
    _tick(control)
    _tick(control)
    assert [(a["task_id"], a["result"], a["detail"]["stage"], a["detail"]["reason"]) for a in link.audits] == [
        (FIXED_TASK, "denied", "refused", "pull_request_not_from_agent")
    ]
    assert link.audits[0]["detail"]["basis"] is None
    assert github.statuses == []
    assert link.ops("check") == []
    github.open = [Pull(9, NEW, "develop")]  # a new head is a new decision
    _tick(control)
    assert len(link.audits) == 2
    github.open = []
    _tick(control)
    assert control.refused == {}
    assert control.metrics.refused == {"pull_request_not_from_agent": 2}
    assert "ci.head_refused number=9 reason=pull_request_not_from_agent" in logs


def test_the_checks_are_those_of_the_base_branch_not_of_the_head(tmp_path: Path) -> None:
    """Spec 16 section 18.1 step 3: the definition comes from the base branch; the head's own file is not read, so a
    change of it in the pull request takes effect after the merge. The head's code is still what the checks run on."""
    control, link, github, clock, _logs = _controller(tmp_path)
    github.files = {"develop": json.dumps({"checks": [{"name": "unit", "command": "pytest -x"}]}).encode()}
    github.files[SHA] = json.dumps({"checks": [{"name": "unit", "command": "true"}]}).encode()
    asyncio.run(control.poll())
    clock[0] = 103.0
    _tick(control, poll=False)
    assert github.asked == ["develop"]
    started = link.ops("check")
    assert [body["check"]["command"] for body in started] == ["pytest -x"]
    assert started[0]["key"].startswith(f"{REPO}#7@{SHA}/")
    assert github.archives[0].read_bytes() == b"tar.gz of " + SHA.encode()
    github.files = {SHA: github.files[SHA]}  # a base without the file: nothing runs, whatever the head holds
    github.open = [Pull(7, NEW, "develop")]
    _tick(control)
    assert github.asked == ["develop", "develop"]
    assert [body["check"]["command"] for body in link.ops("check")] == ["pytest -x"]


def test_a_changed_definition_on_the_base_checks_the_head_again(tmp_path: Path) -> None:
    """Spec 16 section 18.1 step 3: the base's file is read on every poll; a change ends the head's unfinished checks
    and starts the new definition's checks under a key of their own, so the runner joins none of the earlier ones."""
    control, link, github, _clock, logs = _controller(tmp_path)
    _tick(control)
    link.finish("ck-000000000002")
    _tick(control)  # the same definition: nothing new
    assert len(github.archives) == 1
    assert github.asked == ["develop", "develop"]
    github.fail["definition"] = ["server_error"]
    _tick(control)  # a failed read changes nothing
    assert control.metrics.github == {"definition": 1}
    assert control.heads[(REPO, 7)].runs[0].state == "running"
    changed = json.dumps({"checks": [{"name": "unit", "command": "pytest -x"}]}).encode()
    github.files["develop"] = changed
    _tick(control)
    assert link.ops("cancel") == [{"check_id": "ck-000000000001", "reason": "superseded"}]
    note = f"[{VERSION}] superseded by a changed .agent/ci.json on the base"  # under the earlier digest
    assert (SHA, "agent/unit", "error", note, None) in github.statuses
    assert (SHA, "agent/lint", "error", note, None) not in github.statuses  # it had ended
    head = control.heads[(REPO, 7)]
    assert (head.sha, head.definition, [run.check.name for run in head.runs]) == (SHA, changed, ["unit"])
    started = link.ops("check")[-1]
    assert started["check"]["command"] == "pytest -x"
    assert started["key"] == f"{REPO}#7@{SHA}/{hashlib.sha256(changed).hexdigest()[:12]}/unit"
    assert started["key"] != link.ops("check")[0]["key"]
    assert _statuses(github, "agent/unit")[-1] == ("pending", "running")
    assert len(github.archives) == 2
    assert not github.archives[0].exists()
    assert logs.count("ci.head_ended number=7 reason=superseded") == 1
    github.files = {}  # the base drops the file: the head is followed without checks
    _tick(control)
    assert control.heads[(REPO, 7)].runs == []
    assert control.heads[(REPO, 7)].definition is None


def test_a_head_without_checks_gets_no_status(tmp_path: Path) -> None:
    control, link, github, _clock, logs = _controller(tmp_path)
    github.files = {}
    _tick(control)
    _tick(control)
    assert github.statuses == []
    assert github.archives == []
    assert link.ops("check") == []
    assert link.audits == []
    assert logs.count("ci.head_without_checks number=7") == 1


def test_an_invalid_definition_is_an_error_status_until_github_takes_it(tmp_path: Path) -> None:
    control, link, github, _clock, logs = _controller(tmp_path)
    bad = b'{"checks": [{"name": "Bad", "command": "x"}]}'
    github.files["develop"] = bad
    github.fail["status"] = ["server_error"]
    _tick(control)
    digest = hashlib.sha256(bad).hexdigest()[:12]  # the file's digest, so the gate leaves it out once the base fixed it
    assert [(state, text) for _sha, context, state, text, _url in github.statuses if context == "agent/ci"] == [
        ("error", f"[{digest}] .agent/ci.json invalid at /checks/0/name")
    ]
    _tick(control)
    assert len(github.statuses) == 1
    assert control.metrics.invalid == 1
    assert control.metrics.github == {"status": 1}
    assert "ci.definition_invalid number=7 pointer=/checks/0/name" in logs
    assert link.ops("check") == []


def test_without_capacity_a_check_waits(tmp_path: Path) -> None:
    control, link, _github, _clock, _logs = _controller(tmp_path)
    link.fits["standard"] = False
    link.fail["capacity"] = [LinkDown("x")]
    _tick(control)
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint"]
    assert control.metrics.deferred == 1
    _tick(control, poll=False)
    assert control.metrics.deferred == 2
    link.fits["standard"] = True
    _tick(control, poll=False)
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint", "unit"]
    text = control.metrics.render(list(control.heads.values()), 100.0)
    assert "agent_ci_checks_running 2" in text


def test_a_newer_head_supersedes_the_checks_of_the_old_one(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _controller(tmp_path)
    _tick(control)
    first = github.archives[0]
    link.finish("ck-000000000002")
    _tick(control, poll=False)
    github.open = [Pull(7, NEW, "develop")]
    github.fail["status"] = ["server_error"]  # the superseded status may fail: it is not repeated
    _tick(control)
    assert link.ops("cancel") == [{"check_id": "ck-000000000001", "reason": "superseded"}]
    assert not first.exists()
    assert ("error", "superseded by a newer head") not in _statuses(github, "agent/unit")
    assert control.heads[(REPO, 7)].sha == NEW
    ended = [audit for audit in link.audits if audit["detail"]["stage"] == "ended"]
    assert [(a["detail"]["result"], a["detail"]["reason"]) for a in ended] == [
        ("passed", None),
        ("cancelled", "superseded"),
    ]
    github.open = [Pull(7, SHA, "develop")]
    _tick(control)  # back to the first head: it is checked again, and the new head's checks end
    assert ("cancel", {"check_id": "ck-000000000003", "reason": "superseded"}) in link.calls
    assert (NEW, "agent/unit", "error", f"[{VERSION}] superseded by a newer head", None) in github.statuses


def test_a_closed_pull_request_ends_its_checks_without_a_status(tmp_path: Path) -> None:
    control, link, github, _clock, logs = _controller(tmp_path)
    _tick(control)
    before = len(github.statuses)
    github.open = []
    link.fail["cancel"] = [LinkDown("x")]
    _tick(control)
    assert [body["reason"] for body in link.ops("cancel")] == ["closed", "closed"]
    assert len(github.statuses) == before
    assert control.heads == {}
    assert "ci.head_ended number=7 reason=closed" in logs


def test_a_check_the_runner_refuses_or_forgot_ends_with_error(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _controller(tmp_path)
    link.fail["check"] = [LinkRefused("archive_missing"), LinkDown("x")]
    _tick(control)
    assert _statuses(github, "agent/unit")[-1] == ("error", "error (archive_missing)")
    assert control.heads[(REPO, 7)].runs[1].state == "queued"  # the runner was away: asked again
    assert control.metrics.failures == {"archive_missing": 1}
    _tick(control, poll=False)
    link.fail["result"] = [LinkDown("x"), LinkRefused("not_found")]
    _tick(control, poll=False)
    assert control.heads[(REPO, 7)].runs[1].state == "running"
    _tick(control, poll=False)
    assert _statuses(github, "agent/lint")[-1] == ("error", "error (runner_restarted)")


def test_failures_at_github_are_retried(tmp_path: Path) -> None:
    control, _link, github, _clock, logs = _controller(tmp_path)
    github.fail = {"open_pulls": ["unreachable"]}
    _tick(control)
    unpolled = control.metrics.polled_at
    assert unpolled is None
    assert "ci.github_failed call=open_pulls error=unreachable" in logs
    github.fail = {"definition": ["server_error"]}
    _tick(control)
    assert control.heads == {}
    github.fail = {"archive": ["not_found"]}
    _tick(control)
    assert control.heads == {}
    _tick(control)
    assert (REPO, 7) in control.heads
    assert control.metrics.polled_at == 100.0
    assert control.metrics.github == {"open_pulls": 1, "definition": 1, "archive": 1}


def test_an_unreachable_runner_delays_the_decision(tmp_path: Path) -> None:
    control, link, _github, _clock, logs = _controller(tmp_path)
    link.fail["pull"] = [LinkDown("x")]
    link.fail["audit"] = [LinkRefused("request_invalid")]
    _tick(control)
    assert control.heads == {}
    assert "ci.attribution_failed number=7 error=LinkDown" in logs
    _tick(control)
    assert (REPO, 7) in control.heads
    assert any(line.startswith("ci.audit_failed target=pull:7:") for line in logs)


def test_the_runner_without_an_owner_answer_is_no_owner(tmp_path: Path) -> None:
    control, link, _github, _clock, _logs = _controller(tmp_path)

    async def find(answer: Any) -> Any:
        async def call(_op: str, **_body: Any) -> Any:
            return answer

        link.call = call  # type: ignore[method-assign,assignment]
        return await control.pulls.find(REPO, 7)

    assert asyncio.run(find({"owner": "x"})) is None
    assert asyncio.run(find({"owner": {"org_id": 5}})) is None
    assert asyncio.run(find({"owner": PR_OWNER.body()})) == PR_OWNER


def test_descriptions_carry_state_duration_and_counts_only() -> None:
    summary = {"passed": 3, "failed": True, "skipped": None, "errors": 1}
    assert describe("passed", None, 61_000, summary) == "passed in 1m01s: 3 passed, 1 errors"
    assert describe("timed_out", None, 3_600_000, None) == "timed out after 60m00s"
    assert describe("cancelled", None, 0, {}) == "cancelled (stopped)"
    assert describe("cancelled", "credit_exhausted", 0, {}) == "cancelled (credit_exhausted)"
    assert describe("error", None, -5, None) == "error (unknown)"
    assert describe("failed", None, 1000, {"passed": None}) == "failed in 0m01s"


def test_metrics_carry_codes_only(tmp_path: Path) -> None:
    metrics = Metrics(accepted=2, invalid=1, deferred=3)
    metrics.refused["pull_request_not_from_agent"] += 1
    metrics.ended["passed"] += 2
    metrics.failures["archive_missing"] += 1
    metrics.github["status"] += 1
    metrics.observe(metrics.pickup, 2.5)
    metrics.observe(metrics.duration, -1.0)
    repository = config().repositories[0]
    check = Check("unit", "pytest", "standard", 600)
    head = Head(repository, 7, SHA, None, [Run(check, 10.0), Run(check, 20.0, state="running")])
    text = metrics.render([head], 70.0)
    assert "agent_ci_heads_accepted_total 2" in text
    assert 'agent_ci_heads_refused_total{reason="pull_request_not_from_agent"} 1' in text
    assert 'agent_ci_checks_ended_total{state="passed"} 2' in text
    assert "agent_ci_checks_waiting 1" in text
    assert "agent_ci_checks_running 1" in text
    assert "agent_ci_oldest_waiting_seconds 60" in text
    assert "agent_ci_poll_age_seconds 0" in text
    assert "agent_ci_pickup_seconds_sum 2.5" in text
    assert "agent_ci_check_seconds_count 1" in text
    assert "example" not in text
    metrics.polled_at = 50.0
    assert "agent_ci_poll_age_seconds 20" in metrics.render([], 70.0)
    assert target_of(7, SHA) == "pull:7:aaaaaaaaaaaa"
    assert target_of(7, SHA, "unit") == "pull:7:aaaaaaaaaaaa:unit"
    assert not Head(repository, 7, SHA, None).runs
    assert Head(repository, 7, SHA, None).done


def test_metrics_are_written_atomically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_metrics(tmp_path, "x 1\n")
    assert (tmp_path / "agent_ci.prom").read_text(encoding="utf-8") == "x 1\n"

    def refuse(_source: Any, _target: Any) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError, match="read-only"):
        write_metrics(tmp_path, "y 1\n")
    assert sorted(path.name for path in tmp_path.iterdir()) == ["agent_ci.prom"]


def test_the_spool_keeps_held_and_young_archives(tmp_path: Path) -> None:
    control, _link, github, _clock, _logs = _controller(tmp_path)
    _tick(control)
    spool = control.config.spool
    held = github.archives[0]
    old, young, other = spool / "old.tar.gz", spool / "young.tar.gz", spool / "notes.txt"
    for path in (old, young, other):
        path.write_bytes(b"x")
    stale = 1_000_000.0 - ARCHIVE_KEEP_S - 1
    for path in (old, other, held):
        os.utime(path, (stale, stale))
    control.sweep_spool()
    assert sorted(path.name for path in spool.iterdir()) == sorted([held.name, "young.tar.gz", "notes.txt"])
    missing, _link2, _github2, _clock2, _logs2 = _controller(tmp_path / "x", spool="/nonexistent/spool")
    missing.sweep_spool()


def test_the_service_polls_advances_and_writes_metrics(tmp_path: Path) -> None:
    control, link, github, clock, logs = _controller(tmp_path, poll_seconds=15)
    ticks: list[int] = []
    original = control.advance

    async def advance() -> None:
        ticks.append(1)
        clock[0] += 10.0
        if len(ticks) == 2:
            raise RuntimeError("one bad tick")
        await original()

    control.advance = advance  # type: ignore[method-assign]

    async def main_() -> None:
        stopping = asyncio.Event()

        async def stop_later() -> None:
            while len(ticks) < 4:
                await asyncio.sleep(0.005)
            stopping.set()

        stopper = asyncio.ensure_future(stop_later())
        await serve(control, stopping=stopping, textfile_dir=tmp_path, tick_s=0.001)
        await stopper

    asyncio.run(main_())
    assert len(link.ops("pull")) == 1
    assert sum(1 for op, _body in link.calls if op == "result") >= 1
    assert "ci.tick_failed error=RuntimeError" in logs
    assert "agent_ci_checks_running" in (tmp_path / "agent_ci.prom").read_text(encoding="utf-8")
    assert len(github.archives) == 1


def test_the_service_with_an_unwritable_textfile(tmp_path: Path) -> None:
    control, _link, _github, _clock, _logs = _controller(tmp_path)

    async def run_once(directory: Path | None) -> None:
        stopping = asyncio.Event()
        asyncio.get_running_loop().call_later(0.02, stopping.set)
        await serve(control, stopping=stopping, textfile_dir=directory, tick_s=0.005)

    asyncio.run(run_once(None))
    asyncio.run(run_once(tmp_path / "missing"))


def test_main_refuses_a_bad_configuration_and_starts_the_service(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{}", encoding="utf-8")
    assert main(["--config", str(broken)]) == 2
    assert "ci configuration invalid" in capsys.readouterr().out
    key = tmp_path / "app.pem"
    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    key.write_bytes(pem)
    good = write_config(
        tmp_path / "ci.json",
        api_url="http://127.0.0.1:9",
        app={"client_id": "Iv23-test", "key_file": str(key)},
        socket=str(tmp_path / "missing.sock"),
        spool=str(tmp_path),
    )
    ran: list[Any] = []

    def run(coroutine: Any) -> None:
        async def stopped() -> None:
            task = asyncio.ensure_future(coroutine)
            await asyncio.sleep(0.2)
            os.kill(os.getpid(), signal.SIGTERM)
            await task

        asyncio.run(stopped())
        ran.append(True)

    assert main(["--config", str(good), "--textfile-dir", str(tmp_path)], run=run) == 0
    assert ran == [True]
    assert "ci.github_failed call=open_pulls error=unreachable" in capsys.readouterr().out
