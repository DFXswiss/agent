"""The CI controller (`agent_runner.ci.controller`): which pull request heads it checks, the checks it starts through
the runner, the commit statuses, the chain to the task and its workgroup for billing and audit, metrics and the
service loop (spec 16 section 18.1). The runner's socket and GitHub are in-memory doubles here; `test_area.py`,
`test_link.py` and `test_github.py` cover the real ones."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib.metadata
import json
import os
import re
import resource
import signal
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_runner import rlimits, vm_size
from agent_runner.ci import aggregate
from agent_runner.ci import controller as controller_module
from agent_runner.ci.area import NOT_READY, TARGET, TIME
from agent_runner.ci.bounds import LINK_WAIT_S
from agent_runner.ci.controller import (
    ARCHIVE_KEEP_S,
    ENDING_KEEP_S,
    HELD,
    LEDGER,
    LEFTOVER_KEEP_S,
    LEFTOVER_MAX,
    NOT_CHECKED,
    PRIORITY_OTHER,
    PRIORITY_RELEASE,
    PRIORITY_UNBLOCKS,
    TICK_S,
    UNKNOWN_COMMIT,
    Controller,
    Head,
    Leftover,
    Metrics,
    Orphan,
    Run,
    describe,
    fitted,
    github_text,
    main,
    priority_of,
    room_text,
    runner_text,
    running_commit,
    serve,
    target_of,
    write_metrics,
)
from agent_runner.ci.definition import Check, stamped
from agent_runner.ci.github import Commands, GitHubUnavailable, Order, Pull
from agent_runner.ci.link import LinkDown, LinkRefused, LinkTimeout
from agent_runner.ci.repos import Repository
from tests.platform.runner.rlimits_kit import Limits, launchd_start

from .kit import (
    FIXED,
    FIXED_TASK,
    ORG,
    OTHER_OWNER,
    PR_OWNER,
    PR_TASK,
    REPO,
    SHA,
    config,
    config_data,
    write_config,
)

NEW = "b" * 40
DEFINITION = json.dumps(
    {
        "checks": [
            {"name": "unit", "kind": "light", "command": "pytest", "cpus": 4},
            {"name": "lint", "kind": "light", "command": "make lint", "cpus": 8},
        ]
    }
).encode()
"""Two light checks: they start by themselves on a pull request that is no draft (ADR-889)."""
HEAVY_DEFINITION = DEFINITION.replace(b'"light"', b'"heavy"')
"""The same two checks, heavy: nothing starts them in the CI (ADR-4552)."""
VERSION = hashlib.sha256(DEFINITION).hexdigest()[:12]
STAMP = f"[{VERSION}] "
"""The digest of `DEFINITION` in front of every status description of its checks (`definition.stamped`)."""
SUPERSEDED = f"{STAMP}{aggregate.SUPERSEDED}"
TASK_URL = "https://agent.test/tasks/{task_id}"
SINCE = "13:46 UTC"
"""The "since" of a waiting check's status at the controller's wall clock of `_controller` (1,000,000 s)."""
ROOM_4 = "no room for a 4-core CI VM on this device"
"""Why a check of 4 cores waits when the runner (an older one, as `FakeLink`) answers only `fits` false."""


class FakeLink:
    """The runner's CI area in memory."""

    def __init__(self) -> None:
        self.pulls: dict[int, Any] = {7: PR_OWNER, 8: OTHER_OWNER}
        self.fits: dict[int, bool] = {}
        self.first: dict[str, bool] = {}
        """The answer of `review` per head (default: the Review 1 comment was posted)."""
        self.records = False
        """Whether `review` answers that the review records decide (docs/platform/pull-request-records.md)."""
        self.unread: str | None = None
        """The reason `review` names for a hub answer the runner could not read (with `records`)."""
        self.record = "missing"
        """What `review` names of a head's record that does not count (with `records`; `area.record_of`)."""
        self.action: bool | None = None
        """What `starts` relays as `action` (the hub offers the start of checks); None: an answer without it."""
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.audits: list[dict[str, Any]] = []
        self.fail: dict[str, list[Exception]] = {}
        self.results: dict[str, dict[str, Any]] = {}
        self.next_check = 0
        self.vm_class = vm_size.M6
        """The class of the runner's device: a former size name is read by it (`ci.area.cpus_in`)."""

    def cores(self, body: Mapping[str, Any]) -> int:
        """The cores the runner gives a body that names `cpus` or a former `size`."""
        return int(body["cpus"]) if "cpus" in body else vm_size.from_old_name(str(body["size"]), self.vm_class)

    def review(self, sha: str) -> dict[str, Any]:
        """The answer of `review`: the comments decide (`first` per head), or the records with their count or the
        reason a hub answer could not be read."""
        first = self.first.get(sha, True)
        if not self.records:
            return {"first": first}
        if self.unread is not None:
            return {"first": False, "records": True, "record": "unread", "unread": self.unread}
        return {"first": first, "records": True, "record": "clean" if first else self.record}

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        self.calls.append((op, body))
        failing = self.fail.get(op)
        if failing:
            raise failing.pop(0)
        if op == "pull":
            owner = self.pulls.get(body["number"])
            return {"owner": None if owner is None else owner.body()}
        if op == "capacity":
            return {"fits": self.fits.get(self.cores(body), True)}
        if op == "review":
            return self.review(body["sha"])
        if op == "check":
            self.next_check += 1
            check_id = f"ck-{self.next_check:012x}"
            self.results[check_id] = {"state": "running"}
            return {"check_id": check_id, "cpus": self.cores(body["check"])}
        if op == "result":
            return dict(self.results[body["check_id"]])
        if op == "audit":
            self.audits.append(body)
        if op == "report" and TIME.fullmatch(str(body.get("queued_at"))) is None:
            raise LinkRefused("request_invalid")  # as the runner's area refuses it (`area.TIME`)
        # `starts` relays `action` only where a test names it; otherwise an answer without it, as an older runner's
        return {"starts": [], "action": self.action} if op == "starts" and self.action is not None else {}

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
            "job_id": "j-00000000000a",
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
        self.reviewed: set[str] = set()
        """Heads whose Review 1 comment GitHub's comments show (posted on another device)."""
        self.reviews: list[tuple[int, str]] = []
        self.dispatch_runs: set[str] = set()
        """Heads with a run of a dispatch (the gate dispatched their light checks, ADR-1145)."""
        self.gates: list[tuple[int, str]] = []
        """Every start of the gate of GitHub Actions: `(number, ref)`."""
        self.gate_outcome = "dispatched"
        self.due = True
        """Whether the comment's gate cannot have started the light checks (`AppGitHub.gate_due`)."""
        self.due_asked: list[tuple[int, str, bool]] = []
        self.light: tuple[str, ...] | None = None
        """`lifecycle.light_workflows` of the trusted `.github/pr-guard.json` (None: the repository keeps the gate)."""
        self.light_reads = 0
        self.light_runs: dict[tuple[str, str], float] = {}
        """`(workflow, commit)` -> when GitHub created a run of the workflow on that commit (`now`)."""
        self.now = 1000.0
        """GitHub's clock: a dispatched run is created now, and each creation moves it on by a second."""
        self.review_times: dict[str, float] = {}
        """When the Review 1 comment of a head of `reviewed` was posted (absent: 0)."""
        self.tips: dict[int, str] = {}
        """Pull request number -> its head as GitHub answers it now (`head_of`; absent: the head of `open`)."""
        self.branch_tips: dict[str, str] = {}
        """Branch -> its tip, where a dispatch on the branch lands (absent: the dispatched `inputs['head']`)."""
        self.inputs: dict[str, frozenset[str] | None] = {}
        """The inputs a light workflow's file at the head declares (absent: `pr`, `head` and `base`)."""
        self.light_dispatches: list[tuple[str, str, dict[str, str]]] = []
        """Every dispatch of a light workflow: `(workflow, ref, inputs)`."""
        self.light_answer = "dispatched"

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

    async def first_review(self, repository: Repository, number: int, sha: str) -> bool:
        self._fail("first_review")
        self.reviews.append((number, sha))
        return sha in self.reviewed

    async def gate_started(self, repository: Repository, sha: str) -> bool:
        self._fail("gate_started")
        return sha in self.dispatch_runs

    async def gate_due(self, repository: Repository, number: int, sha: str, draft: bool) -> bool:
        self._fail("gate_due")
        self.due_asked.append((number, sha, draft))
        return self.due

    async def dispatch_gate(self, repository: Repository, number: int, ref: str) -> str:
        self._fail("dispatch_gate")
        self.gates.append((number, ref))
        return self.gate_outcome

    async def light_workflows(self, repository: Repository) -> tuple[str, ...] | None:
        self._fail("light_workflows")
        self.light_reads += 1
        return self.light

    async def first_review_at(self, repository: Repository, number: int, sha: str) -> float | None:
        self._fail("first_review")
        self.reviews.append((number, sha))
        return self.review_times.get(sha, 0.0) if sha in self.reviewed else None

    async def light_started(self, repository: Repository, workflow: str, sha: str, since: float) -> bool:
        self._fail("light_started")
        created = self.light_runs.get((workflow, sha))
        return created is not None and created >= since

    async def head_of(self, repository: Repository, number: int) -> str | None:
        self._fail("head_of")
        if number in self.tips:
            return self.tips[number]
        return next((pull.head_sha for pull in self.open if pull.number == number), None)

    async def workflow_inputs(self, repository: Repository, workflow: str, sha: str) -> frozenset[str] | None:
        self._fail("workflow_inputs")
        return self.inputs.get(workflow, frozenset({"pr", "head", "base"}))

    async def dispatch_light(self, repository: Repository, workflow: str, ref: str, inputs: dict[str, str]) -> str:
        self._fail("dispatch_light")
        self.light_dispatches.append((workflow, ref, dict(inputs)))
        if self.light_answer == "dispatched":
            # GitHub runs a dispatch on the branch's tip at that moment, whatever `inputs['head']` names; a run on a
            # newer tip fails its first step (the head check) but is a run of that commit all the same
            landed = self.branch_tips.get(ref, inputs.get("head", ""))
            self.light_runs[(workflow, landed)] = self.now
            self.now += 1.0
        return self.light_answer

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
        basis: str = "new",
    ) -> None:
        self._fail("status")
        self.statuses.append((sha, context, state, description, target_url))

    async def ahead(self, repository: Repository, base: str, head: str) -> int | None:
        """No branch is ahead here: the release pull requests themselves are tested in `test_release_pulls.py`."""
        return 0

    async def open_release(self, repository: Repository, head: str, base: str, *, title: str, body: str) -> int:
        raise AssertionError("nothing is ahead: `ahead` answers 0")


def _controller(tmp_path: Path, **changes: Any) -> tuple[Controller, FakeLink, FakeGitHub, list[float], list[str]]:
    spool = tmp_path / "spool"
    spool.mkdir(parents=True, exist_ok=True)
    clock = [100.0]
    logs: list[str] = []
    link, github = FakeLink(), FakeGitHub(spool)
    settings = config(**{"spool": str(spool), "task_url": TASK_URL, **changes})
    control = Controller(settings, link, github, logs.append, clock=lambda: clock[0], wall=lambda: 1_000_000.0)
    return control, link, github, clock, logs


TICK_ORDER = {"production": False}
"""`_tick` in the order of the service (`serve`): the last tick is `TICK_S` old when a poll begins, so a tick runs right
after the first pull request of the poll (`_between`) - before the poll settles the orphans. Switched on per test by
the fixture `tick_order` (Review 1 pass 2 of #900)."""


@pytest.fixture(params=["test-order", "production-order"])
def tick_order(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setitem(TICK_ORDER, "production", request.param == "production-order")
    return str(request.param)


def _tick(control: Controller, *, poll: bool = True) -> None:
    async def main_() -> None:
        if poll:
            if TICK_ORDER["production"] and control.advanced_at is not None:
                control.advanced_at = control.clock() - TICK_S - 1.0  # the next tick is due: it runs inside the poll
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


def test_the_runner_is_asked_with_githubs_id_of_the_pull_request(tmp_path: Path) -> None:
    """Follow-up of #4598: the controller names GitHub's ID of the pull request as `pull_id` (never `id`, the link's own
    request ID), so the runner counts no creation of another pull request of the same number (`area.Area.pull`)."""
    control, link, github, _clock, _logs = _controller(tmp_path)
    github.open = [Pull(7, SHA, "develop", pull_id=6169217407)]
    asyncio.run(control.poll())
    assert link.ops("pull") == [{"repo": REPO, "number": 7, "org_id": ORG, "pull_id": 6169217407}]


def test_an_agent_pull_request_is_checked_and_its_statuses_follow_the_checks(tmp_path: Path) -> None:
    control, link, github, clock, logs = _controller(tmp_path)
    asyncio.run(control.poll())
    assert link.ops("pull") == [{"repo": REPO, "number": 7, "org_id": ORG}]  # the hub is asked in this org only
    assert _statuses(github, "agent/unit") == [("pending", "queued")]
    assert github.statuses[0][3] == f"[{VERSION}] queued"  # under the digest of the base's definition
    assert {status[3][:15] for status in github.statuses} == {f"[{VERSION}] "}  # per check and aggregate
    page = f"https://agent.test/tasks/{PR_TASK}?tab=ci&run={control.heads[(REPO, 7)].run}"
    assert {status[4] for status in github.statuses} == {page}  # per check and aggregate: the head's page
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
        # the head the check's command gets as AGENT_CI_* (ADR-817)
        "head": {"repo": REPO, "number": 7, "sha": SHA, "base_ref": "develop"},
        "check": {"name": "unit", "command": "pytest", "cwd": ".", "cpus": 4, "timeout_seconds": 3600},
    }
    assert link.ops("capacity") == [{"cpus": 4}, {"cpus": 8}]  # keyed by cores, no size name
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
    assert _statuses(github, "agent/ci") == [  # the aggregate of the transition default `both`
        ("pending", HELD),  # no check starts before the head's Review 1 comment, light ones included (ADR-902)
        ("pending", "2 of 2 running"),
        ("failure", "1 of 2 not passed: lint (failed)"),
    ]
    _tick(control, poll=False)
    assert len(github.statuses) == 9  # nothing posted twice
    stages = [(audit["task_id"], audit["detail"]["stage"], audit["result"]) for audit in link.audits]
    assert stages == [(PR_TASK, "accepted", "ok"), (PR_TASK, "ended", "ok"), (PR_TASK, "ended", "failed")]
    ended = link.audits[1]
    assert ended["target_id"] == target_of(control.audit_key, REPO, 7, SHA, "unit")
    assert link.audits[0]["target_id"] == target_of(control.audit_key, REPO, 7, SHA)
    assert ended["detail"] == {
        "stage": "ended",
        "event": "pull_request",
        "basis": "pull_request",
        "reason": None,
        "result": "passed",
        "cpus": 4,
        "duration_ms": 125_000,
        "workvm_id": "wvm-0000000a",
        "job_id": "j-00000000000a",  # JOB-TIMELINE: names the check's memory and CPU timeline
    }
    assert link.audits[2]["detail"]["job_id"] == "j-00000000000a"
    # accepted: no job yet, and no key either - an area or hub before JOB-TIMELINE refuses a detail with the key
    assert "job_id" not in link.audits[0]["detail"]
    assert control.metrics.accepted == 1
    assert control.metrics.ended == {"passed": 1, "failed": 1}
    assert control.metrics.pickup == [6.0, 2]
    assert "ci.head_accepted number=7 checks=2" in "\n".join(logs)
    assert not any(REPO in line or "pytest" in line for line in logs)


def test_an_ended_check_of_an_older_area_is_audited_without_the_job_key(tmp_path: Path) -> None:
    """JOB-TIMELINE rollout: an area before this change names no job in its report and refuses a `ci.job` detail with
    the key `job_id`, so the controller sends the key only with a job; its row is not lost in any update order."""
    control, link, _github, _clock, _logs = _controller(tmp_path)
    _tick(control)
    link.finish("ck-000000000001")
    del link.results["ck-000000000001"]["job_id"]  # the report of an older area
    _tick(control, poll=False)
    (ended,) = [audit for audit in link.audits if audit["detail"]["stage"] == "ended"]
    assert set(ended["detail"]) == {
        "stage",
        "event",
        "basis",
        "reason",
        "result",
        "cpus",
        "duration_ms",
        "workvm_id",
    }


def test_an_ended_check_names_its_check_as_the_log_reference_when_the_area_does(tmp_path: Path) -> None:
    """CI-LOGS (ADR-080 clarification of 2026-12-16): an area that names the check in its answer gets its `check_id` in
    the `ended` row, the reference of the check's `ci.check` event with the failure tail; an area before it names none
    (the test above), so it never gets the key it would refuse."""
    control, link, _github, _clock, _logs = _controller(tmp_path)
    _tick(control)
    link.finish("ck-000000000001", "failed")
    link.results["ck-000000000001"]["check_id"] = "ck-000000000001"
    _tick(control, poll=False)
    (ended,) = [audit for audit in link.audits if audit["detail"]["stage"] == "ended"]
    assert (ended["result"], ended["detail"]["check_id"]) == ("failed", "ck-000000000001")
    link.finish("ck-000000000002")
    link.results["ck-000000000002"]["check_id"] = 5  # not a text: no key
    _tick(control, poll=False)
    assert all("check_id" not in audit["detail"] for audit in link.audits if audit is not ended)


def test_an_ended_check_is_audited_once_and_only_under_a_task(tmp_path: Path) -> None:
    """`_audit_end`: a run already audited is not audited again (its job named once), and a head without attribution
    has no task to audit under."""
    control, link, _github, _clock, _logs = _controller(tmp_path)
    _tick(control)
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    head = control.heads[(REPO, 7)]
    ended = next(run for run in head.runs if run.state == "passed")
    assert ended.audited
    before = len(link.audits)
    asyncio.run(control._audit_end(head, ended, duration_ms=1, workvm_id=None, job_id="j-00000000000b"))
    assert len(link.audits) == before  # audited once
    other = next(run for run in head.runs if not run.audited)
    head.attribution = None
    asyncio.run(control._audit_end(head, other, duration_ms=1, workvm_id=None, job_id="j-00000000000c"))
    assert len(link.audits) == before  # no task to audit under
    assert not other.audited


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
    github.files = {
        "develop": json.dumps(
            {"checks": [{"name": "unit", "kind": "light", "command": "pytest -x", "cpus": 4}]}
        ).encode()
    }
    github.files[SHA] = json.dumps(
        {"checks": [{"name": "unit", "kind": "light", "command": "true", "cpus": 4}]}
    ).encode()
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
    changed = json.dumps({"checks": [{"name": "unit", "kind": "light", "command": "pytest -x", "cpus": 4}]}).encode()
    github.files["develop"] = changed
    _tick(control)
    assert link.ops("cancel") == [{"check_id": "ck-000000000001", "reason": "superseded"}]
    note = f"[{VERSION}] superseded by a changed .agent/ci.json on the base"  # under the earlier digest
    found = [(context, state) for sha, context, state, text, _url in github.statuses if (sha, text) == (SHA, note)]
    assert found == [("agent/unit", "error"), ("agent/ci", "error")]  # lint had ended; the aggregate was open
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


def _release_controller(tmp_path: Path) -> tuple[Controller, FakeLink, FakeGitHub, list[float], list[str]]:
    """A controller whose repository has the release rule `develop` -> `main` (spec 16 section 18.2); `main` defines
    the same checks as `develop`."""
    repository = {**config_data()["repositories"][0], "releases": [{"head": "develop", "base": "main"}]}
    found = _controller(tmp_path, repositories=[repository])
    found[2].files["main"] = DEFINITION
    return found


def test_the_release_pull_request_runs_under_the_fixed_task_without_review_hold(tmp_path: Path) -> None:
    """Extension of D-12 (2026-12-06): the release pull request `develop` -> `main` from the repository itself is served
    whoever opened it, attributed to the fixed task, never held for a Review 1 comment; a new head supersedes it."""
    control, link, github, _clock, logs = _release_controller(tmp_path)
    link.first = {SHA: False, NEW: False}  # no Review 1 comment anywhere: a release pull request does not need one
    github.open = [Pull(9, SHA, "main", head_ref="develop", same_repository=True)]  # opened by a person
    _tick(control)
    assert link.ops("pull") == []  # no session created it, and none is looked for
    assert [body["owner"] for body in link.ops("check")] == [FIXED.body(), FIXED.body()]
    assert link.ops("review") == []
    assert github.reviews == []
    assert not any(HELD in description for _sha, _context, _state, description, _url in github.statuses)
    assert _statuses(github, "agent/unit") == [("pending", "queued"), ("pending", "running")]
    page = f"https://agent.test/tasks/{FIXED_TASK}?tab=ci&run={control.heads[(REPO, 9)].run}"
    assert github.statuses[0][4] == page
    accepted = link.audits[0]
    assert (accepted["task_id"], accepted["target_id"]) == (FIXED_TASK, target_of(control.audit_key, REPO, 9, SHA))
    assert accepted["detail"]["stage"] == "accepted"
    assert (accepted["detail"]["basis"], accepted["detail"]["reason"]) == ("repository_task", "release_rule")
    assert f"ci.head_accepted number=9 checks=2 task_id={FIXED_TASK} rule=release_rule" in logs
    assert control.metrics.held == 0
    # a new head supersedes the old one and is served by the rule again
    github.open = [Pull(9, NEW, "main", head_ref="develop", same_repository=True)]
    _tick(control)
    assert (SHA, "agent/unit", "error", SUPERSEDED, page) in github.statuses
    assert control.heads[(REPO, 9)].sha == NEW
    assert control.heads[(REPO, 9)].reviewed
    ended = [audit for audit in link.audits if audit["detail"]["stage"] == "ended"]
    assert [audit["detail"]["reason"] for audit in ended] == ["superseded", "superseded"]
    assert {audit["detail"]["basis"] for audit in ended} == {"repository_task"}
    assert {audit["task_id"] for audit in link.audits} == {FIXED_TASK}
    assert [body["owner"] for body in link.ops("check")][2:] == [FIXED.body(), FIXED.body()]
    assert link.ops("review") == []


def test_two_release_pairs_on_one_repository_are_each_matched_exactly(tmp_path: Path) -> None:
    """A repository that moved to `develop` -> `staging` -> `main` names two rules: both release pull requests are
    served under the fixed task without the Review 1 hold; `develop` -> `main` is no configured pair and is refused, and
    a fork with matching branch names is refused as well."""
    rules = [{"head": "develop", "base": "staging"}, {"head": "staging", "base": "main"}]
    repository = {**config_data()["repositories"][0], "releases": rules}
    control, link, github, _clock, logs = _controller(tmp_path, repositories=[repository])
    github.files.update({"staging": DEFINITION, "main": DEFINITION})
    link.first = {SHA: False}
    github.open = [
        Pull(20, SHA, "staging", head_ref="develop", same_repository=True),
        Pull(21, SHA, "main", head_ref="staging", same_repository=True),
        Pull(22, SHA, "main", head_ref="develop", same_repository=True),  # not a configured pair
        Pull(23, SHA, "main", head_ref="staging", same_repository=False),  # a fork's `staging`
    ]
    _tick(control)
    served = {number: head for (_repo, number), head in control.heads.items()}
    assert sorted(served) == [20, 21]
    assert all(head.reviewed and head.attribution is not None for head in served.values())
    assert {head.attribution.owner for head in served.values() if head.attribution is not None} == {FIXED}
    assert sorted(number for (_repo, number) in control.refused) == [22, 23]
    assert sorted(body["number"] for body in link.ops("pull")) == [22, 23]  # the rule asks nobody
    assert [body["owner"] for body in link.ops("check")] == [FIXED.body()] * 4
    accepted = [audit for audit in link.audits if audit["detail"]["stage"] == "accepted"]
    assert [audit["detail"]["reason"] for audit in accepted] == ["release_rule", "release_rule"]
    refused = [audit for audit in link.audits if audit["detail"]["stage"] == "refused"]
    assert [audit["detail"]["reason"] for audit in refused] == ["pull_request_not_from_agent"] * 2
    # the gate reads the Review 1 of a pull request outside the rule; a release pull request asks nothing
    assert sorted(body["number"] for body in link.ops("review")) == [22, 23]
    assert sum("rule=release_rule" in line for line in logs) == 2


def test_a_fork_or_other_branches_follow_the_rules_without_the_release_rule(tmp_path: Path) -> None:
    """The release rule names one pair of branches of the repository itself: a fork with the same branch names, another
    pair of branches and an unreadable head branch follow D-12 (refused unless a session created them) and ADR-655
    (its checks held for Review 1)."""
    control, link, github, _clock, logs = _release_controller(tmp_path)
    link.first = {SHA: False}
    github.open = [
        Pull(10, SHA, "main", head_ref="develop", same_repository=False),  # a fork's `develop`
        Pull(11, SHA, "main", head_ref="feature", same_repository=True),  # another branch, opened by a person
        Pull(12, SHA, "develop", head_ref="main", same_repository=True),  # the pair the other way round
        Pull(13, SHA, "main", head_ref=None, same_repository=True),  # no readable head branch
        Pull(7, SHA, "main", head_ref="hotfix", same_repository=True),  # a session created it: held for Review 1
    ]
    _tick(control)
    refused = sorted(number for (_repo, number) in control.refused)
    assert refused == [10, 11, 12, 13]
    assert {audit["detail"]["reason"] for audit in link.audits if audit["detail"]["stage"] == "refused"} == {
        "pull_request_not_from_agent"
    }
    assert sorted(body["number"] for body in link.ops("pull")) == [7, 10, 11, 12, 13]
    head = control.heads[(REPO, 7)]
    assert head.attribution is not None
    assert head.attribution.owner == PR_OWNER
    assert not head.reviewed
    assert ("pending", HELD) in _statuses(github, "agent/unit")
    assert link.ops("check") == []
    accepted = next(audit for audit in link.audits if audit["detail"]["stage"] == "accepted")
    assert (accepted["detail"]["basis"], accepted["detail"]["reason"]) == ("pull_request", None)
    assert not any("rule=" in line for line in logs)


def test_a_young_pull_request_waits_for_the_link_of_its_creating_device(tmp_path: Path) -> None:
    """Spec 16 section 18.6: the creating device registers its hub link asynchronously, so a pull request without an
    owner is asked again on every poll for `LINK_WAIT_S` after it was opened, and refused and audited only then."""
    control, link, github, _clock, logs = _controller(tmp_path)
    opened = 1_000_000.0 - 60.0  # the controller's wall clock is 1_000_000
    github.open = [Pull(9, SHA, "develop", created_at=opened)]
    _tick(control)
    _tick(control)
    assert link.audits == []
    assert control.refused == {}
    assert logs.count(f"ci.head_unattributed number=9 wait_s={int(LINK_WAIT_S)}") == 1
    assert len(link.ops("pull")) == 2  # asked on every poll
    link.pulls[9] = OTHER_OWNER  # the other device's link arrived
    _tick(control)
    assert (REPO, 9) in control.heads
    assert control.unattributed == set()
    assert [audit["detail"]["stage"] for audit in link.audits] == ["accepted"]
    # past the bound the head is refused once, under the fixed task
    stale = 1_000_000.0 - LINK_WAIT_S - 1
    github.open = [Pull(10, SHA, "develop", created_at=stale)]
    _tick(control)
    assert control.refused == {(REPO, 10): SHA}
    assert link.audits[-1]["detail"]["reason"] == "pull_request_not_from_agent"
    # a pull request that closes while it waits is forgotten
    github.open = [Pull(11, SHA, "develop", created_at=opened)]
    _tick(control)
    assert control.unattributed == {(REPO, 11)}
    github.open = []
    _tick(control)
    assert control.unattributed == set()


def test_an_undecided_creator_of_an_old_pull_request_is_asked_again_for_the_same_head(tmp_path: Path) -> None:
    """A lookup that decides nothing (`hub_unavailable`: the hub does not answer, or two versions of it disagree on the
    creation, `ci.links`) refuses no head, also not of a pull request older than `LINK_WAIT_S`: the same head is
    attributed once the hub decides."""
    control, link, github, _clock, _logs = _controller(tmp_path)
    github.open = [Pull(9, SHA, "develop", created_at=1_000_000.0 - LINK_WAIT_S - 1)]
    link.fail["pull"] = [LinkRefused("hub_unavailable") for _ask in range(2)]  # the poll's and the same tick's
    _tick(control)
    assert (control.refused, link.audits) == ({}, [])
    assert (REPO, 9) not in control.heads
    link.pulls[9] = OTHER_OWNER
    _tick(control)
    assert (REPO, 9) in control.heads
    assert [audit["detail"]["stage"] for audit in link.audits] == ["accepted"]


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
    bad = b'{"checks": [{"name": "Bad", "command": "x", "cpus": 4}]}'
    github.files["develop"] = bad
    github.fail["status"] = ["server_error"]
    _tick(control)
    digest = hashlib.sha256(bad).hexdigest()[:12]  # the file's digest, so the gate leaves it out once the base fixed it
    assert [(state, text) for _sha, context, state, text, _url in github.statuses if context == "agent/ci"] == [
        ("error", f"[{digest}] .agent/ci.json invalid at /checks/0/name")
    ]
    assert github.statuses[0][4] == f"https://agent.test/tasks/{PR_TASK}"  # no checks, no page: the task
    _tick(control)
    assert len(github.statuses) == 1
    assert control.metrics.invalid == 1
    assert control.metrics.github == {"status": 1}
    assert "ci.definition_invalid number=7 pointer=/checks/0/name" in logs
    assert link.ops("check") == []


@pytest.mark.parametrize(
    ("check", "pointer", "reason"),
    [
        ({"name": "unit", "command": "pytest"}, "/checks/0/cpus", "cores missing"),
        # the controller reads the definition for no particular device: a size of any class passes (ADR-1085 D10)
        ({"name": "unit", "command": "pytest", "cpus": 0}, "/checks/0/cpus", "cores not offered: 0"),
        ({"name": "unit", "command": "pytest", "cpus": 13}, "/checks/0/cpus", "cores not offered: 13"),
        ({"name": "unit", "command": "pytest", "size": "huge"}, "/checks/0/size", "size names are gone: huge"),
        (
            {"name": "unit", "command": "pytest", "cpus": 4, "size": "standard"},
            "/checks/0/size",
            "size names are gone: standard",
        ),
    ],
)
def test_a_check_without_its_cores_fails_the_head_with_vm_size_invalid(
    tmp_path: Path, check: dict[str, Any], pointer: str, reason: str
) -> None:
    """D10: a check of `.agent/ci.json` without `cpus`, with an unknown former name or with a former `size` next to
    `cpus` takes no default from the controller's configuration: the head reports `vm_size_invalid` with the reason
    and runs nothing."""
    control, link, github, _clock, logs = _controller(tmp_path)
    raw = json.dumps({"checks": [check]}).encode()
    github.files["develop"] = raw
    _tick(control)
    digest = hashlib.sha256(raw).hexdigest()[:12]
    texts = [(state, text) for _sha, context, state, text, _url in github.statuses if context == "agent/ci"]
    assert texts == [("error", f"[{digest}] .agent/ci.json invalid at {pointer}: vm_size_invalid, {reason}")]
    assert f"ci.definition_invalid number=7 pointer={pointer} code=vm_size_invalid" in logs
    assert link.ops("capacity") == []
    assert link.ops("check") == []


def test_a_former_size_name_is_handed_to_the_runner_with_a_deprecation_notice(tmp_path: Path) -> None:
    """ADR-1085 D10: during the transition a check may name a former size alone; the controller logs a deprecation
    notice and hands the name to the runner, which reads it by its device's class (`ci.area.cpus_in`)."""
    control, link, github, _clock, logs = _controller(tmp_path)
    github.files["develop"] = json.dumps(
        {"checks": [{"name": "lint", "kind": "light", "command": "make lint", "size": "standard"}]}
    ).encode()
    _tick(control)
    assert (
        "ci.definition_deprecated number=7 notice=.agent/ci.json: check lint names the former size standard;"
        " size names are deprecated, name cpus"
    ) in logs
    assert [body.get("size") for body in link.ops("capacity")] == ["standard"]
    assert [(body["check"].get("size"), "cpus" in body["check"]) for body in link.ops("check")] == [("standard", False)]


def test_a_check_of_16_cores_is_handed_to_the_runner(tmp_path: Path) -> None:
    """Review 2 of 856ae74 (ADR-1085 D10): the controller reads `.agent/ci.json` for no particular device, so a check of
    16 cores (a size of M5 only) is no invalid definition; the runner, which knows its device's class,
    decides whether its table offers it (`ci.area.cpus_in`)."""
    control, link, github, _clock, logs = _controller(tmp_path)
    github.files["develop"] = json.dumps(
        {"checks": [{"name": "platform", "kind": "light", "command": "make test", "cpus": 16}]}
    ).encode()
    link.fits[16] = True
    _tick(control)
    assert not [line for line in logs if line.startswith("ci.definition_invalid")]
    assert [body.get("cpus") for body in link.ops("capacity")] == [16]
    assert [body["check"].get("cpus") for body in link.ops("check")] == [16]


def test_the_ended_audit_row_records_the_cores_the_runner_started(tmp_path: Path) -> None:
    """Review 1 of #1085 (ADR-1085 D4, D10): a check that still names the former size `xlarge` is read by the class
    sold as 12 cores, but the runner of an M5 device starts it with 16; the `ended` audit row records the cores the
    runner reported, and so does an answer of a runner that names none: the definition's reading."""
    control, link, github, _clock, _logs = _controller(tmp_path)
    link.vm_class = vm_size.M5
    github.files["develop"] = json.dumps(
        {"checks": [{"name": "platform", "kind": "light", "command": "make test", "size": "xlarge"}]}
    ).encode()
    _tick(control)
    [check_id] = [f"ck-{n:012x}" for n in range(1, link.next_check + 1)]
    link.finish(check_id)
    _tick(control, poll=False)
    (ended,) = [audit for audit in link.audits if audit["detail"]["stage"] == "ended"]
    assert ended["detail"]["cpus"] == 16
    assert controller_module._reported_cpus({"check_id": check_id}) is None  # an older runner: the definition's
    assert controller_module._reported_cpus({"cpus": True}) is None


def test_without_capacity_a_check_waits(tmp_path: Path) -> None:
    control, link, _github, _clock, _logs = _controller(tmp_path)
    link.fits[4] = False
    link.fail["capacity"] = [LinkDown("x")]
    _tick(control)
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint"]
    assert control.metrics.deferred == 1
    _tick(control, poll=False)
    assert control.metrics.deferred == 2
    link.fits[4] = True
    _tick(control, poll=False)
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint", "unit"]
    text = control.metrics.render(list(control.heads.values()), 100.0)
    assert "agent_ci_checks_running 2" in text


@pytest.mark.parametrize(
    ("pull", "release", "rank"),
    [
        (Pull(7, SHA, "develop"), True, PRIORITY_RELEASE),
        (Pull(7, SHA, "develop", title="Unblocks develop: repair the runner tests"), True, PRIORITY_RELEASE),
        (Pull(7, SHA, "develop", title="Unblocks develop: repair the runner tests"), False, PRIORITY_UNBLOCKS),
        (Pull(7, SHA, "develop", title="01a25600 - Unblocks develop: platform-runner green"), False, PRIORITY_UNBLOCKS),
        (Pull(7, SHA, "develop", title="unblocks DEVELOP"), False, PRIORITY_UNBLOCKS),
        (Pull(7, SHA, "develop", title="x", labels=("bug", "unblocks-develop")), False, PRIORITY_UNBLOCKS),
        (Pull(7, SHA, "develop", title="Fix: this unblocks develop"), False, PRIORITY_OTHER),
        (Pull(7, SHA, "develop", title="01a25600 - Unblocks developers"), False, PRIORITY_OTHER),
        (Pull(7, SHA, "develop", labels=("unblocks",)), False, PRIORITY_OTHER),
        (Pull(7, SHA, "develop"), False, PRIORITY_OTHER),
    ],
)
def test_the_rank_of_a_head(pull: Pull, release: bool, rank: int) -> None:
    assert priority_of(pull, release) == rank


class ScarceLink(FakeLink):
    """Room for `room` checks in all (each started check takes one; nothing ends)."""

    def __init__(self, room: int) -> None:
        super().__init__()
        self.room = room

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op == "capacity":
            self.calls.append((op, body))
            return {"fits": len(self.ops("check")) < self.room}
        return await super().call(op, **body)


def _scarce(tmp_path: Path, room: int, pulls: list[Pull]) -> tuple[Controller, ScarceLink, FakeGitHub, list[float]]:
    control, _link, github, clock, _logs = _controller(tmp_path)
    link = ScarceLink(room)
    link.pulls = {pull.number: PR_OWNER for pull in pulls}
    control.link = link
    github.files["develop"] = json.dumps(
        {"checks": [{"name": "unit", "kind": "light", "command": "pytest", "cpus": 4}]}
    ).encode()
    github.open = pulls
    return control, link, github, clock


def _started(link: FakeLink) -> list[int]:
    return [body["head"]["number"] for body in link.ops("check")]


def test_when_room_is_short_a_repair_of_develop_takes_it_first(tmp_path: Path) -> None:
    """ADR-817: the heads go by rank (`priority_of`), whatever order GitHub lists them in."""
    pulls = [
        Pull(3, "3" * 40, "develop", title="Feature three"),
        Pull(4, "4" * 40, "develop", title="01a25600 - Unblocks develop: green again"),
        Pull(5, "5" * 40, "develop", title="Feature five", labels=("unblocks-develop",)),
    ]
    control, link, _github, _clock = _scarce(tmp_path, 1, pulls)
    _tick(control)
    assert _started(link) == [4]
    link.room = 2
    _tick(control, poll=False)
    assert _started(link) == [4, 5]
    link.room = 3
    _tick(control, poll=False)
    assert _started(link) == [4, 5, 3]


def test_a_smaller_check_of_a_later_head_never_takes_the_room_a_larger_one_ahead_waits_for(tmp_path: Path) -> None:
    """ADR-817: the repair's xlarge check finds no room; the standard checks of the later head wait too, while the
    repair's own standard check may start. Once the xlarge room is there, the order goes on."""
    control, link, github, _clock, _logs = _controller(tmp_path)
    link.pulls = {3: PR_OWNER, 4: PR_OWNER}
    github.files["develop"] = json.dumps(
        {
            "checks": [
                {"name": "platform", "kind": "light", "command": "pytest", "cpus": 12},
                {"name": "static", "kind": "light", "command": "make lint", "cpus": 4},
            ]
        }
    ).encode()
    github.open = [
        Pull(3, "3" * 40, "develop", title="Feature three"),
        Pull(4, "4" * 40, "develop", title="Unblocks develop: repair"),
    ]
    link.fits[12] = False
    _tick(control)
    assert [(body["head"]["number"], body["check"]["name"]) for body in link.ops("check")] == [(4, "static")]
    assert control.metrics.deferred == 3  # the repair's platform check, and both checks of head 3
    link.fits[12] = True
    _tick(control, poll=False)
    started = [(body["head"]["number"], body["check"]["name"]) for body in link.ops("check")]
    assert started == [(4, "static"), (4, "platform"), (3, "platform"), (3, "static")]


def test_a_head_without_its_archive_holds_no_room_for_the_heads_after_it(tmp_path: Path) -> None:
    """A head that could start nothing (its archive was dropped) counts as waiting but never blocks the later heads."""
    control, link, github, _clock, _logs = _controller(tmp_path)
    link.pulls = {3: PR_OWNER, 4: PR_OWNER}
    github.files["develop"] = json.dumps(
        {"checks": [{"name": "unit", "kind": "light", "command": "pytest", "cpus": 4}]}
    ).encode()
    github.open = [Pull(3, "3" * 40, "develop"), Pull(4, "4" * 40, "develop")]
    asyncio.run(control.poll())
    control.heads[(REPO, 3)].archive = None
    _tick(control, poll=False)
    assert [body["head"]["number"] for body in link.ops("check")] == [4]
    assert control.metrics.deferred == 1


def test_within_a_rank_the_head_accepted_first_takes_the_room_first(tmp_path: Path) -> None:
    """ADR-889: within a rank the head the controller accepted first goes first (before: the head whose Review 1
    comment came first); since ADR-902 every check waits for its head's Review 1 comment before it competes for room."""
    pulls = [Pull(3, "3" * 40, "develop"), Pull(4, "4" * 40, "develop")]
    control, link, github, clock = _scarce(tmp_path, 0, pulls)
    github.open = [pulls[1]]
    _tick(control)
    assert control.heads[(REPO, 4)].accepted_at == clock[0]
    clock[0] += 5.0
    github.open = pulls
    _tick(control)
    assert control.heads[(REPO, 3)].accepted_at == clock[0]
    link.room = 1
    _tick(control, poll=False)
    assert _started(link) == [4]  # listed second by GitHub, accepted first


def test_ten_pull_requests_pushed_at_once_start_their_checks_in_the_first_tick(tmp_path: Path) -> None:
    """The acceptance case of ADR-817 against the controller: ten reviewed heads with the checks of this repository's
    `.agent/ci.json`, each of them light (ADR-4552), beside a heavy one that nothing starts. In the tick after the poll
    that found them each head starts all its light checks, as long as the device admits them; nothing waits for
    another pull request."""
    pulls = [Pull(number, f"{number:040x}", "develop") for number in range(1, 11)]
    control, link, github, _clock = _scarce(tmp_path, 1000, pulls)
    own = json.loads((Path(__file__).resolve().parents[4] / ".agent/ci.json").read_bytes())["checks"]
    assert {check["kind"] for check in own} == {"light"}
    more = [
        {"name": "format", "kind": "light", "command": "make format", "cpus": 4},
        {"name": "suite", "kind": "heavy", "command": "make test", "cpus": 4},
    ]
    github.files["develop"] = json.dumps({"checks": [*own, *more]}).encode()
    _tick(control)
    expected = {*(check["name"] for check in own), "format"}
    started = sorted((body["head"]["number"], body["check"]["name"]) for body in link.ops("check"))
    assert started == sorted((number, name) for number in range(1, 11) for name in expected)
    assert control.metrics.pickup == [0.0, 10 * len(expected)]
    text = control.metrics.render(list(control.heads.values()), 100.0)
    assert "agent_ci_checks_waiting 0\n" in text
    assert 'reason="heavy"' not in text
    assert f"agent_ci_checks_running {10 * len(expected)}\n" in text


def test_checks_of_one_size_ask_for_capacity_once_and_a_failed_status_is_posted_again(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _controller(tmp_path)
    github.files["develop"] = json.dumps(
        {
            "checks": [
                {"name": "unit", "kind": "light", "command": "pytest", "cpus": 4},
                {"name": "lint", "kind": "light", "command": "make lint", "cpus": 4},
            ]
        }
    ).encode()
    link.fits[4] = False
    _tick(control)
    assert [body["cpus"] for body in link.ops("capacity")] == [4]  # the second check took the answer
    assert control.metrics.deferred == 2
    link.fits[4] = True
    github.fail["status"] = ["server_error"]
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit") == [  # the running status of unit failed
        ("pending", "queued"),
        ("pending", f"queued: {ROOM_4} since {SINCE}"),  # no silent "queued" while there is no room
    ]
    assert _statuses(github, "agent/lint")[-1] == ("pending", "running")
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", "running")
    # a head without an owner (none the controller keeps) ends without an audit row
    head = Head(control.config.repositories[0], 9, SHA, None, [Run(Check("unit", "pytest", 4, 600), 1.0)])
    audits = len(link.audits)
    asyncio.run(control._end_head(head, "closed"))
    assert head.runs[0].state == "cancelled"
    assert len(link.audits) == audits


def test_checks_wait_for_the_review_1_comment_of_their_head(tmp_path: Path) -> None:
    """ADR-655, ADR-902: no check of a head starts before its defect-free Review 1 comment; a new head asks again."""
    control, link, github, _clock, logs = _controller(tmp_path)
    link.first[SHA] = False
    _tick(control)
    assert link.ops("check") == []
    assert link.ops("capacity") == []
    assert link.ops("review") == [{"repo": REPO, "sha": SHA, "number": 7}]  # once per tick for the head, not per check
    assert _statuses(github, "agent/unit") == [("pending", "queued"), ("pending", HELD)]
    assert control.metrics.held == 2
    link.fail["review"] = [LinkDown("x")]
    _tick(control, poll=False)  # a runner that does not answer holds the checks as well
    assert link.ops("check") == []
    assert "ci.review_unknown number=7 error=LinkDown" in logs
    assert control.metrics.held == 4
    link.first[SHA] = True
    link.fits[4] = False
    _tick(control, poll=False)
    assert "ci.review_found number=7 source=runner" in logs
    assert github.reviews == [(7, SHA)]  # GitHub was read once in the poll interval while the runner said no
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint"]
    # no longer held: waits for capacity, and says so
    assert _statuses(github, "agent/unit")[-1] == ("pending", f"queued: {ROOM_4} since {SINCE}")
    reviews = len(link.ops("review"))
    _tick(control, poll=False)
    assert len(link.ops("review")) == reviews + 1  # every start asks the runner afresh (#2345); GitHub is not read
    assert github.reviews == [(7, SHA)]
    text = control.metrics.render(list(control.heads.values()), 100.0)
    assert "agent_ci_checks_held_total 4" in text
    github.open = [Pull(7, NEW, "develop")]
    link.first[NEW] = False
    _tick(control)
    assert link.ops("review")[-1] == {"repo": REPO, "sha": NEW, "number": 7}
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint"]


def test_a_review_1_comment_posted_on_another_device_is_read_from_github(tmp_path: Path) -> None:
    """Spec 16 section 18.6: the runner of this device does not know the comment; GitHub's comments, read at most once
    per poll interval and judged by the A38 guard's own check, release the checks."""
    control, link, github, clock, logs = _controller(tmp_path)
    link.first[SHA] = False
    github.fail["first_review"] = ["rate_limited"]
    _tick(control)
    assert "ci.github_failed call=review error=rate_limited" in logs
    assert control.metrics.github == {"review": 1}
    clock[0] += 10.0
    _tick(control, poll=False)
    assert github.reviews == []  # within the poll interval GitHub is not read again
    clock[0] += control.config.poll_seconds
    _tick(control, poll=False)
    assert github.reviews == [(7, SHA)]
    assert link.ops("check") == []
    github.reviewed.add(SHA)
    clock[0] += control.config.poll_seconds
    _tick(control, poll=False)
    assert "ci.review_found number=7 source=github" in logs
    assert [body["check"]["name"] for body in link.ops("check")] == ["unit", "lint"]  # the comment releases both


def test_a_newer_head_supersedes_the_checks_of_the_old_one(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _controller(tmp_path)
    _tick(control)
    first = github.archives[0]
    link.finish("ck-000000000002")
    _tick(control, poll=False)
    github.open = [Pull(7, NEW, "develop")]
    page = control.page_of(control.heads[(REPO, 7)])
    github.fail["status"] = ["server_error"]  # the superseded status is refused once: the same tick posts it again
    _tick(control)
    assert link.ops("cancel") == [{"check_id": "ck-000000000001", "reason": "superseded"}]
    assert not first.exists()
    assert (SHA, "agent/unit", "error", SUPERSEDED, page) in github.statuses
    new = control.heads[(REPO, 7)]
    assert new.sha == NEW
    ended = [audit for audit in link.audits if audit["detail"]["stage"] == "ended"]
    assert [(a["detail"]["result"], a["detail"]["reason"]) for a in ended] == [
        ("passed", None),
        ("cancelled", "superseded"),
    ]
    github.open = [Pull(7, SHA, "develop")]
    _tick(control)  # back to the first head: it is checked again, and the new head's checks end
    assert ("cancel", {"check_id": "ck-000000000003", "reason": "superseded"}) in link.calls
    assert (NEW, "agent/unit", "error", SUPERSEDED, control.page_of(new)) in github.statuses


def _mode_controller(tmp_path: Path, statuses: str) -> tuple[Controller, FakeLink, FakeGitHub, list[float], list[str]]:
    """A controller whose repository has the setting `statuses` (`repos.STATUS_MODES`)."""
    repository = {**config_data()["repositories"][0], "statuses": statuses}
    return _controller(tmp_path, repositories=[repository])


def _contexts(github: FakeGitHub) -> set[str]:
    return {context for _sha, context, _state, _description, _url in github.statuses}


def test_the_setting_checks_reports_one_status_per_check_only(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _mode_controller(tmp_path, "checks")
    _tick(control)
    link.finish("ck-000000000001")
    link.finish("ck-000000000002")
    _tick(control, poll=False)
    assert _contexts(github) == {"agent/unit", "agent/lint"}
    github.open = [Pull(7, NEW, "develop")]
    _tick(control)
    assert _contexts(github) == {"agent/unit", "agent/lint"}


def test_the_setting_aggregate_reports_one_status_per_head_until_every_check_passed(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _mode_controller(tmp_path, "aggregate")
    link.first[SHA] = False
    _tick(control)
    assert _contexts(github) == {"agent/ci"}
    head = control.heads[(REPO, 7)]
    assert {status[4] for status in github.statuses} == {f"https://agent.test/tasks/{PR_TASK}?tab=ci&run={head.run}"}
    assert _statuses(github, "agent/ci") == [("pending", HELD)]
    link.first[SHA] = True
    _tick(control, poll=False)
    assert _statuses(github, "agent/ci")[-1] == ("pending", "2 of 2 running")
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    assert _statuses(github, "agent/ci")[-1] == ("pending", "1 of 2 running, 1 passed")
    link.finish("ck-000000000002")
    _tick(control, poll=False)
    _tick(control, poll=False)
    assert _statuses(github, "agent/ci") == [
        ("pending", HELD),
        ("pending", "2 of 2 running"),
        ("pending", "1 of 2 running, 1 passed"),
        ("success", "2 of 2 passed"),
    ]
    assert _contexts(github) == {"agent/ci"}


def test_one_red_check_turns_the_aggregate_red_at_once_and_it_stays_red(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _mode_controller(tmp_path, "aggregate")
    _tick(control)
    link.finish("ck-000000000002", "timed_out")
    _tick(control, poll=False)
    assert _statuses(github, "agent/ci")[-1] == ("failure", "1 of 2 not passed: lint (timed out)")
    assert control.heads[(REPO, 7)].runs[0].state == "running"  # the other check still runs
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    assert _statuses(github, "agent/ci")[-1] == ("failure", "1 of 2 not passed: lint (timed out)")
    assert len(_statuses(github, "agent/ci")) == 3  # held, running, failure: the passed check changes nothing


def test_a_superseded_head_ends_its_open_aggregate_and_a_decided_one_stays(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _mode_controller(tmp_path, "aggregate")
    _tick(control)
    page = control.page_of(control.heads[(REPO, 7)])
    github.open = [Pull(7, NEW, "develop")]
    _tick(control)
    assert (SHA, "agent/ci", "error", SUPERSEDED, page) in github.statuses
    assert _contexts(github) == {"agent/ci"}
    link.finish("ck-000000000003")
    link.finish("ck-000000000004")
    _tick(control, poll=False)
    assert github.statuses[-1][:4] == (NEW, "agent/ci", "success", f"{STAMP}2 of 2 passed")
    github.open = [Pull(7, SHA, "develop")]
    _tick(control)  # the new head had ended: its aggregate stays as it was
    assert not [status for status in github.statuses if status[0] == NEW and status[3] == SUPERSEDED]


def test_a_superseded_head_whose_final_aggregate_github_refused_gets_it_later(tmp_path: Path) -> None:
    """The last aggregate GitHub took was pending and the head is superseded before the retry: its final aggregate is
    posted again on later ticks until GitHub takes it, so the old head never stays pending."""
    control, link, github, _clock, logs = _mode_controller(tmp_path, "aggregate")
    _tick(control)
    link.finish("ck-000000000001")
    link.finish("ck-000000000002")
    github.fail["status"] = ["server_error"]
    _tick(control, poll=False)  # both passed, but GitHub refused the success
    assert _statuses(github, "agent/ci")[-1] == ("pending", "2 of 2 running")
    page = control.page_of(control.heads[(REPO, 7)])
    github.open = [Pull(7, NEW, "develop")]
    github.fail["status"] = ["server_error"]
    _tick(control)  # superseded now: the success is refused once more and kept
    assert [item.sha for item in control.leftovers] == []  # the advance of the same tick posted it
    assert (SHA, "agent/ci", "success", f"{STAMP}2 of 2 passed", page) in github.statuses
    assert control.metrics.github == {"status": 2}
    assert "ci.github_failed call=status error=server_error" in logs


def test_a_refused_superseded_aggregate_is_posted_again_until_github_takes_it(tmp_path: Path) -> None:
    control, _link, github, _clock, _logs = _mode_controller(tmp_path, "aggregate")
    _tick(control)
    page = control.page_of(control.heads[(REPO, 7)])
    github.open = [Pull(7, NEW, "develop")]
    github.fail["status"] = ["server_error", "server_error", "server_error"]
    asyncio.run(control.poll())  # the superseded aggregate and the new head's first one are refused
    assert [(item.sha, item.state, item.description, item.link) for item in control.leftovers] == [
        (SHA, "error", SUPERSEDED, page)
    ]
    _tick(control, poll=False)  # refused once more, then taken on the next tick
    assert len(control.leftovers) == 1
    _tick(control, poll=False)
    assert control.leftovers == []
    assert (SHA, "agent/ci", "error", SUPERSEDED, page) in github.statuses


def test_a_refused_last_status_of_a_check_is_posted_again_until_github_takes_it(tmp_path: Path) -> None:
    """The own status of a check of a superseded head stays `pending` for good when GitHub refuses its last word once
    and nothing repeats it: the open check's `error` and the ended one's final status are both kept."""
    control, link, github, _clock, _logs = _mode_controller(tmp_path, "checks")
    _tick(control)
    page = control.page_of(control.heads[(REPO, 7)])
    link.finish("ck-000000000002")
    github.fail["status"] = ["server_error"]
    _tick(control, poll=False)  # `lint` passed, but GitHub refused the success
    assert _statuses(github, "agent/lint")[-1] == ("pending", "running")
    github.open = [Pull(7, NEW, "develop")]
    github.fail["status"] = ["server_error", "server_error"]
    asyncio.run(control.poll())  # superseded: both last words are refused
    assert [(item.sha, item.context, item.state) for item in control.leftovers] == [
        (SHA, "agent/unit", "error"),
        (SHA, "agent/lint", "success"),
    ]
    _tick(control, poll=False)
    assert control.leftovers == []
    assert (SHA, "agent/unit", "error", SUPERSEDED, page) in github.statuses
    old = [(context, state) for sha, context, state, _text, _url in github.statuses if sha == SHA]
    assert ("agent/lint", "success") in old
    assert ("agent/lint", "error") not in old


def test_a_head_that_comes_back_drops_the_last_word_of_its_earlier_turn(tmp_path: Path) -> None:
    control, _link, github, _clock, _logs = _mode_controller(tmp_path, "aggregate")
    _tick(control)
    github.open = [Pull(7, NEW, "develop")]
    github.fail["status"] = ["server_error"]
    asyncio.run(control.poll())
    assert [item.sha for item in control.leftovers] == [SHA]
    github.open = [Pull(7, SHA, "develop")]  # back to the first head before GitHub took its superseded status
    github.fail["status"] = ["server_error"] * 2  # the new leftover and the first head's new aggregate are refused
    asyncio.run(control.poll())
    assert [item.sha for item in control.leftovers] == [NEW]
    _tick(control, poll=False)
    assert control.leftovers == []
    assert not [status for status in github.statuses if status[0] == SHA and status[3] == SUPERSEDED]


@pytest.mark.parametrize("call", ["definition", "archive"])
def test_a_head_that_comes_back_keeps_its_last_word_while_its_acceptance_fails(tmp_path: Path, call: str) -> None:
    """The leftover of a head that comes back goes only once the head is followed again: a failed read of its
    definition or archive keeps it, so it is posted and the head does not stay pending if the pull request moves on."""
    control, _link, github, _clock, _logs = _mode_controller(tmp_path, "aggregate")
    _tick(control)
    page = control.page_of(control.heads[(REPO, 7)])
    github.open = [Pull(7, NEW, "develop")]
    github.fail["status"] = ["server_error"]
    asyncio.run(control.poll())
    github.open = [Pull(7, SHA, "develop")]
    github.fail["status"] = ["server_error"]  # the new head's superseded status is refused as well
    github.fail[call] = ["server_error"]
    asyncio.run(control.poll())
    assert (REPO, 7) not in control.heads
    assert sorted(item.sha for item in control.leftovers) == sorted([SHA, NEW])
    asyncio.run(control.advance())
    assert control.leftovers == []
    assert (SHA, "agent/ci", "error", SUPERSEDED, page) in github.statuses


@pytest.mark.parametrize(
    ("definition", "left"),
    [(None, [SHA, NEW]), (b'{"checks": [{"name": "Bad", "command": "x", "cpus": 4}]}', [NEW])],
)
def test_a_head_that_comes_back_without_checks_drops_its_last_word_only_for_a_status_of_its_own(
    tmp_path: Path, definition: bytes | None, left: list[str]
) -> None:
    """An invalid definition posts its own `error` on `agent/ci`; without a definition nothing is posted there, so the
    last word stays, else the status would stay `pending`."""
    control, _link, github, _clock, _logs = _mode_controller(tmp_path, "aggregate")
    _tick(control)
    github.open = [Pull(7, NEW, "develop")]
    github.fail["status"] = ["server_error"]
    asyncio.run(control.poll())
    github.files["develop"] = definition  # the base's file now: none, or one that does not fit
    github.open = [Pull(7, SHA, "develop")]
    github.fail["status"] = ["server_error"]
    asyncio.run(control.poll())
    assert control.heads[(REPO, 7)].sha == SHA
    assert [item.sha for item in control.leftovers] == left


@pytest.mark.parametrize("passed", [False, True])
@pytest.mark.parametrize("other", ["open", "passed", "failed"])
@pytest.mark.parametrize(
    ("statuses", "contexts"), [("checks", ["agent/unit", "agent/lint"]), ("aggregate", ["agent/ci"])]
)
def test_a_pull_request_that_moves_on_leaves_the_commit_the_status_of_the_other_one(
    tmp_path: Path, statuses: str, contexts: list[str], other: str, passed: bool
) -> None:
    """Reviews 2 of #4105, #4120 and #4148: pull requests 7 and 8 share a commit and 7 moves on, with its checks open or
    `passed` while GitHub refused that `success`. Its last word never replaces the status of 8, whatever it is: 8 posts
    it again until GitHub takes it (here it refuses once), since the newest one GitHub has may be of 7."""
    control, link, github, _clock, _logs = _mode_controller(tmp_path, statuses)
    github.open = [Pull(7, SHA, "develop"), Pull(8, SHA, "develop")]
    _tick(control)
    if passed:
        for run in control.heads[(REPO, 7)].runs:
            link.finish(str(run.check_id))
        github.fail["status"] = ["server_error"] * len(contexts)
        _tick(control, poll=False)
    if other != "open":
        for run in control.heads[(REPO, 8)].runs:
            link.finish(str(run.check_id), other)
        github.fail["status"] = ["server_error"] * (len(contexts) if passed else 0)  # those of 7 once more
        _tick(control, poll=False)
        assert control.heads[(REPO, 8)].done
    github.open = [Pull(7, NEW, "develop"), Pull(8, SHA, "develop")]
    before = len(github.statuses)
    asyncio.run(control.poll())
    asyncio.run(control.poll())
    assert control.leftovers == []
    github.fail["status"] = ["server_error"] * len(contexts)
    for _ in range(3):
        _tick(control, poll=False)
    again = [(context, found) for sha, context, found, _text, _url in github.statuses[before:] if sha == SHA]
    state = {"open": "pending", "passed": "success", "failed": "failure"}[other]
    assert again == [(context, state) for context in contexts]


def test_two_pull_requests_that_leave_a_commit_together_end_its_statuses(tmp_path: Path) -> None:
    """Pull requests 7 and 8 leave their shared commit in one poll: the last word of the one that ends first gives way
    to the other, which still ends the statuses of the commit, so none stays `pending`."""
    control, _link, github, _clock, _logs = _controller(tmp_path)
    github.open = [Pull(7, SHA, "develop"), Pull(8, SHA, "develop")]
    _tick(control)
    github.open = [Pull(7, NEW, "develop"), Pull(8, "c" * 40, "develop")]
    _tick(control)
    ends = {context: state for sha, context, state, _text, _url in github.statuses if sha == SHA}
    assert ends == dict.fromkeys(["agent/unit", "agent/lint", "agent/ci"], "error")


def test_the_leftovers_are_bounded(tmp_path: Path) -> None:
    """A leftover GitHub refuses for good, one older than `LEFTOVER_KEEP_S` and the oldest beyond `LEFTOVER_MAX` are
    dropped; a passing refusal keeps it; a newly superseded head posts only its own leftover at once."""
    control, _link, github, _clock, logs = _mode_controller(tmp_path, "aggregate")
    repository = control.config.repositories[0]
    gone = Leftover(repository, SHA, "agent/ci", "error", "superseded by a newer head", None, 100.0)
    old = Leftover(repository, NEW, "agent/ci", "error", "superseded by a newer head", None, 100.0 - LEFTOVER_KEEP_S)
    control.leftovers = [gone, old]
    github.fail["status"] = ["not_found"]
    asyncio.run(control._flush())
    assert control.leftovers == []
    assert github.statuses == []
    assert "ci.leftover_dropped reason=not_found" in logs
    assert "ci.leftover_dropped reason=expired" in logs
    control.leftovers = [gone]
    github.fail["status"] = ["server_error"]
    asyncio.run(control._flush())
    assert control.leftovers == [gone]  # a passing refusal: posted again on the next tick
    other = "c" * 40
    waiting = [
        Leftover(repository, other, "agent/ci", "error", f"waiting {index}", None, 100.0)
        for index in range(LEFTOVER_MAX)
    ]
    control.leftovers = []
    _tick(control)
    page = control.page_of(control.heads[(REPO, 7)])
    control.leftovers = list(waiting)
    github.open = [Pull(7, NEW, "develop")]
    asyncio.run(control.poll())
    assert "ci.leftover_dropped reason=full" in logs
    assert control.leftovers == waiting[1:]  # the oldest went; the new one was taken at once
    assert (SHA, "agent/ci", "error", SUPERSEDED, page) in github.statuses
    assert not [status for status in github.statuses if status[0] == other]  # the others wait for the next tick


def test_a_leftover_whose_text_the_client_refuses_is_dropped(tmp_path: Path) -> None:
    """A status text the client refuses (ADR-657) never changes: its leftover is dropped at once, not posted again
    until `LEFTOVER_KEEP_S`."""
    control, _link, github, _clock, logs = _mode_controller(tmp_path, "aggregate")
    repository = control.config.repositories[0]
    refused = Leftover(repository, SHA, "agent/ci", "error", "superseded by a newer head", None, 100.0)
    control.leftovers = [refused]
    github.fail["status"] = ["vendor_names"]
    asyncio.run(control._flush())
    assert control.leftovers == []
    assert github.statuses == []
    assert "ci.github_failed call=status error=vendor_names" in logs
    assert "ci.leftover_dropped reason=vendor_names" in logs


def test_an_aggregate_github_did_not_take_is_posted_again(tmp_path: Path) -> None:
    control, _link, github, _clock, logs = _mode_controller(tmp_path, "aggregate")
    github.fail["status"] = ["server_error", "server_error"]  # the queued and the running aggregate
    _tick(control)
    assert github.statuses == []
    assert control.metrics.github == {"status": 2}
    assert "ci.github_failed call=status error=server_error" in logs
    _tick(control, poll=False)
    assert _statuses(github, "agent/ci") == [("pending", "2 of 2 running")]


def test_a_closed_pull_request_ends_its_checks_without_a_status(tmp_path: Path) -> None:
    control, link, github, _clock, logs = _controller(tmp_path)
    _tick(control)
    before = len(github.statuses)
    github.open = []
    link.fail["cancel"] = [LinkDown("x")]
    asyncio.run(control.poll())
    assert [body["reason"] for body in link.ops("cancel")] == ["closed", "closed"]
    assert control.cancels == {"ck-000000000001": "closed"}  # the runner was away: not taken yet
    assert len(github.statuses) == before
    assert control.heads == {}
    assert "ci.head_ended number=7 reason=closed" in logs
    asyncio.run(control.advance())  # the next tick sends it again: the check must not keep its VM
    resent = ["ck-000000000001", "ck-000000000002", "ck-000000000001"]
    assert [body["check_id"] for body in link.ops("cancel")] == resent
    assert control.cancels == {}
    asyncio.run(control.advance())
    assert len(link.ops("cancel")) == 3  # taken: not sent again


def test_a_cancel_ends_when_the_runner_forgot_the_check_or_refuses_it_for_good(tmp_path: Path) -> None:
    control, link, _github, _clock, logs = _controller(tmp_path)
    control.cancels = {"ck-000000000001": "closed", "ck-000000000002": "superseded"}
    link.fail["cancel"] = [LinkRefused("not_found"), LinkRefused("request_invalid")]
    asyncio.run(control._send_cancels())
    assert control.cancels == {}
    assert "ci.cancel_refused check_id=ck-000000000002 code=request_invalid" in logs
    assert not any("ck-000000000001" in line for line in logs)  # forgotten by the runner: nothing of it runs


def _restarted(
    tmp_path: Path, before: Controller, **changes: Any
) -> tuple[Controller, FakeLink, FakeGitHub, list[float], list[str]]:
    """A new start of the controller on the same spool (`before` wrote its ledger there)."""
    assert before.ledger.exists()
    return _controller(tmp_path, **changes)


def _ledger(control: Controller) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(control.ledger.read_text(encoding="utf-8"))
    return data


@pytest.mark.usefixtures("tick_order")
def test_a_restart_supersedes_the_running_checks_of_a_head_that_is_no_longer_the_head(tmp_path: Path) -> None:
    """Owner rule of 2026-12-10: an outdated head keeps no CI capacity, also when the controller that started its checks
    restarted in between - its running checks are cancelled in the runner and its statuses end superseded."""
    before, _link, _github, _clock, _logs = _controller(tmp_path)
    _tick(before)
    page = before.page_of(before.heads[(REPO, 7)])
    assert _ledger(before)["heads"] == [
        {
            "repo": REPO,
            "number": 7,
            "sha": SHA,
            "version": VERSION,
            "checks": {"unit": "ck-000000000001", "lint": "ck-000000000002"},
            "link": page,
            "own": ["unit", "lint"],
            "ordered": [],
            "attempts": {},
            "queued_at": "1970-01-12T13:46:40.000Z",
            "whole": True,
        }
    ]
    assert os.stat(before.ledger).st_mode & 0o777 == 0o600
    control, link, github, _clock, logs = _restarted(tmp_path, before)
    github.open = [Pull(7, NEW, "develop")]
    _tick(control)
    cancelled = sorted((body["check_id"], body["reason"]) for body in link.ops("cancel"))
    assert cancelled == [("ck-000000000001", "superseded"), ("ck-000000000002", "superseded")]
    old = {
        (context, state, description, url) for sha, context, state, description, url in github.statuses if sha == SHA
    }
    assert old == {(context, "error", SUPERSEDED, page) for context in ("agent/unit", "agent/lint", "agent/ci")}
    assert "ci.ledger_loaded heads=1 cancels=0 dropped=0" in logs
    assert "ci.orphan_ended number=7 reason=superseded" in logs
    assert control.orphans == []
    assert [entry["sha"] for entry in _ledger(control)["heads"]] == [NEW]  # only the current head


@pytest.mark.usefixtures("tick_order")
def test_a_restart_supersedes_a_queued_head_it_forgot_without_a_cancel(tmp_path: Path) -> None:
    """A head whose checks were only queued (no room) holds no slot in the runner; after a restart its statuses still
    end superseded instead of staying `pending` for ever."""
    before, link_before, _github, _clock, _logs = _controller(tmp_path)
    link_before.fits = {4: False, 8: False}
    _tick(before)
    assert link_before.ops("check") == []
    control, link, github, _clock, _logs = _restarted(tmp_path, before, repositories=[_statuses_entry("aggregate")])
    github.open = [Pull(7, NEW, "develop")]
    _tick(control)
    assert link.ops("cancel") == []
    old = [(context, state, description) for sha, context, state, description, _url in github.statuses if sha == SHA]
    # the earlier start (setting `both`) posted `agent/unit` and `agent/lint` (`Orphan.own`): they end as well, also
    # under the setting `aggregate` of this start, instead of staying `pending`
    assert sorted(old) == [(context, "error", SUPERSEDED) for context in ("agent/ci", "agent/lint", "agent/unit")]


@pytest.mark.usefixtures("tick_order")
def test_a_restart_cancels_the_checks_of_a_closed_pull_request_without_a_status(tmp_path: Path) -> None:
    before, _link, _github, _clock, _logs = _controller(tmp_path)
    _tick(before)
    control, link, github, _clock, logs = _restarted(tmp_path, before, repositories=[_statuses_entry("checks")])
    github.open = []
    _tick(control)
    assert sorted((body["check_id"], body["reason"]) for body in link.ops("cancel")) == [
        ("ck-000000000001", "closed"),
        ("ck-000000000002", "closed"),
    ]
    assert github.statuses == []
    assert "ci.orphan_ended number=7 reason=closed" in logs


@pytest.mark.usefixtures("tick_order")
def test_a_restart_takes_back_the_running_checks_of_the_same_head(tmp_path: Path) -> None:
    """The head is still the head: its checks keep their VMs and are not run twice."""
    before, _link, _github, _clock, _logs = _controller(tmp_path)
    _tick(before)
    control, link, github, _clock, logs = _restarted(tmp_path, before)
    link.results = {"ck-000000000001": {"state": "running"}, "ck-000000000002": {"state": "running"}}
    github.fail["archive"] = ["server_error"]
    _tick(control)
    # the head takes its running checks over when it is accepted (`_adopt`): they need no archive, so a failing one
    # holds nothing up, and nothing runs twice
    assert control.orphans == []
    assert github.archives == []
    assert [entry["checks"] for entry in _ledger(control)["heads"]] == [
        {"unit": "ck-000000000001", "lint": "ck-000000000002"}
    ]
    _tick(control)
    assert control.orphans == []
    assert link.ops("check") == []
    assert link.ops("cancel") == []
    head = control.heads[(REPO, 7)]
    assert [(run.state, run.check_id) for run in head.runs] == [
        ("running", "ck-000000000001"),
        ("running", "ck-000000000002"),
    ]
    # followed from the first poll on: both checks are read every tick, none is started again
    assert sorted({body["check_id"] for body in link.ops("result")}) == ["ck-000000000001", "ck-000000000002"]
    assert "ci.orphan_resumed number=7 checks=2" in logs
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("success", "passed in 2m05s: 3 passed, 0 failed")


@pytest.mark.usefixtures("tick_order")
def test_a_restart_resumes_only_the_checks_that_had_started(tmp_path: Path) -> None:
    before, link_before, _github, _clock, _logs = _controller(tmp_path)
    link_before.fits = {8: False}
    _tick(before)
    control, link, _github, _clock, _logs = _restarted(tmp_path, before)
    link.fits = {8: False}
    link.results = {"ck-000000000001": {"state": "running"}}
    asyncio.run(control.poll())
    assert [(run.state, run.check_id) for run in control.heads[(REPO, 7)].runs] == [
        ("running", "ck-000000000001"),
        ("queued", None),
    ]


@pytest.mark.usefixtures("tick_order")
def test_a_restart_stops_the_checks_of_a_head_refused_now(tmp_path: Path) -> None:
    before, _link, _github, _clock, _logs = _controller(tmp_path)
    _tick(before)
    control, link, github, _clock, logs = _restarted(tmp_path, before)
    link.pulls = {}  # no session created the pull request (any more): refused
    _tick(control)
    assert [body["reason"] for body in link.ops("cancel")] == ["stopped", "stopped"]
    assert "ci.orphan_ended number=7 reason=stopped" in logs
    stopped = f"{STAMP}{NOT_CHECKED}"  # its checks are gone: no status of the head stays pending
    assert {status[1:4] for status in github.statuses if status[0] == SHA} == {
        (context, "error", stopped) for context in ("agent/unit", "agent/lint", "agent/ci")
    }


@pytest.mark.usefixtures("tick_order")
def test_a_restart_keeps_the_final_status_of_a_check_that_had_ended(tmp_path: Path) -> None:
    before, link_before, _github, _clock, _logs = _controller(tmp_path)
    _tick(before)
    link_before.finish("ck-000000000001")
    _tick(before, poll=False)
    assert [entry["checks"] for entry in _ledger(before)["heads"]] == [{"lint": "ck-000000000002"}]  # open only
    control, link, github, _clock, _logs = _restarted(tmp_path, before)
    github.open = [Pull(7, NEW, "develop")]
    _tick(control)
    assert link.ops("cancel") == [{"check_id": "ck-000000000002", "reason": "superseded"}]
    old = {status[1] for status in github.statuses if status[0] == SHA}
    assert old == {"agent/lint", "agent/ci"}  # agent/unit keeps its success


@pytest.mark.usefixtures("tick_order")
def test_a_restart_supersedes_the_checks_of_an_earlier_definition(tmp_path: Path) -> None:
    before, _link, _github, _clock, _logs = _controller(tmp_path)
    _tick(before)
    control, link, github, _clock, _logs = _restarted(tmp_path, before)
    unit = {"name": "unit", "kind": "light", "command": "pytest -q", "cpus": 4}
    github.files["develop"] = json.dumps({"checks": [unit]}).encode()
    _tick(control)
    assert [body["reason"] for body in link.ops("cancel")] == ["superseded", "superseded"]
    changed = f"{STAMP}superseded by a changed .agent/ci.json on the base"
    assert (SHA, "agent/lint", "error", changed) in [status[:4] for status in github.statuses]
    # Review 2 of #4120: the new turn reports `unit` and the aggregate itself, and no old `error` replaces them
    [run] = control.heads[(REPO, 7)].runs
    link.finish(str(run.check_id))
    _tick(control)
    for context in ("agent/unit", "agent/ci"):
        assert "error" not in [state for state, _text in _statuses(github, context)]
        assert _statuses(github, context)[-1][0] == "success"


@pytest.mark.parametrize("refused", [False, True])
@pytest.mark.usefixtures("tick_order")
def test_a_restart_keeps_the_reason_of_an_invalid_definition(tmp_path: Path, refused: bool) -> None:
    """Review 1 of #4134: the base's definition became invalid while the controller was stopped. The followed head names
    the reason on `agent/ci`, and the last word of the earlier definition never replaces it (`refused`: GitHub refuses
    the reason the first time)."""
    before, _link, _github, _clock, _logs = _controller(tmp_path)
    _tick(before)
    control, _link, github, _clock, _logs = _restarted(tmp_path, before)
    github.files["develop"] = b'{"checks": [{"name": "Bad", "command": "x", "cpus": 4}]}'
    github.fail["status"] = ["server_error"] if refused else []
    for _ in range(3):
        _tick(control)
    assert control.orphans == []
    assert control.leftovers == []
    [(state, text)] = _statuses(github, "agent/ci")  # once
    assert state == "error"
    assert not text.startswith("superseded")
    for context in ("agent/unit", "agent/lint"):  # no followed head reports these
        assert _statuses(github, context)[-1] == ("error", "superseded by a changed .agent/ci.json on the base")


@pytest.mark.usefixtures("tick_order")
def test_orphans_of_another_repository_wait_for_its_poll(tmp_path: Path) -> None:
    first = config_data()["repositories"][0]
    second = {**first, "repo": "example-org/second", "installation_id": 12}
    before, _link, _github, _clock, _logs = _controller(tmp_path, repositories=[first, second])
    _tick(before)
    assert len(_ledger(before)["heads"]) == 2
    control, _link, github, _clock, logs = _restarted(tmp_path, before, repositories=[second, first])
    listed = github.open_pulls

    async def open_pulls(repository: Repository) -> list[Pull]:
        if repository.repo == REPO:
            raise GitHubUnavailable("server_error")  # the first repository's list is missing in this poll
        return await listed(repository)

    github.open_pulls = open_pulls  # type: ignore[method-assign]
    asyncio.run(control.poll())
    assert [orphan.repo for orphan in control.orphans] == [REPO]  # it waits for a complete list of its repository
    assert "ci.orphan_resumed number=7 checks=2" in logs  # the second repository's head is followed again


def test_a_poll_releases_outdated_heads_before_it_accepts_new_ones(tmp_path: Path) -> None:
    """The acceptance of many heads is slow (a tarball each; after a restart every head is new): a superseded head
    releases its checks before the first new head of the poll is accepted, wherever its pull request is listed."""
    control, link, github, _clock, _logs = _controller(tmp_path)
    _tick(control)
    fetch = github.archive

    async def archive(repository: Repository, sha: str, target: Path) -> int:
        link.calls.append(("github.archive", {"sha": sha}))
        return await fetch(repository, sha, target)

    github.archive = archive  # type: ignore[method-assign]
    newer = "c" * 40
    github.open = [Pull(8, newer, "develop"), Pull(7, NEW, "develop")]  # the new pull request is listed first
    asyncio.run(control.poll())
    order = [op if op != "github.archive" else f"archive {body['sha'][:1]}" for op, body in link.calls]
    assert order.index("cancel") < order.index("archive c") < order.index("archive b")


def test_a_long_poll_ticks_between_its_heads(tmp_path: Path) -> None:
    """While a poll accepts heads for longer than a tick, the ticks go on between them: a check of a head accepted early
    starts before the poll ends."""
    control, link, github, clock, _logs = _controller(tmp_path)
    fetch = github.archive

    async def slow(repository: Repository, sha: str, target: Path) -> int:
        clock[0] += 6.0  # every tarball takes six seconds
        return await fetch(repository, sha, target)

    github.archive = slow  # type: ignore[method-assign]
    github.open = [Pull(7, SHA, "develop"), Pull(8, NEW, "develop"), Pull(9, "f" * 40, "develop")]
    link.pulls[9] = PR_OWNER
    asyncio.run(control.poll())  # the first poll of a start (the longest): it ticks too
    first = [body["key"] for body in link.ops("check")]
    assert any("@" + SHA in key for key in first)
    assert not any("@" + "f" * 40 in key for key in first)  # accepted after the last tick of the poll
    asyncio.run(control.advance())
    started = len(link.ops("check"))
    github.open = [Pull(7, "c" * 40, "develop"), Pull(8, "d" * 40, "develop"), Pull(9, "e" * 40, "develop")]
    link.pulls[9] = PR_OWNER
    asyncio.run(control.poll())
    keys = [body["key"] for body in link.ops("check")[started:]]
    assert any("@" + "c" * 40 in key for key in keys)  # pull request 7's new head started within the poll
    assert not any("@" + "e" * 40 in key for key in keys)  # the last head was accepted after the last tick


def _statuses_entry(statuses: str) -> dict[str, Any]:
    return {**config_data()["repositories"][0], "statuses": statuses}


@pytest.mark.usefixtures("tick_order")
def test_the_ledger_leaves_out_what_does_not_fit_and_sends_its_cancels_again(tmp_path: Path) -> None:
    control, link, _github, _clock, logs = _controller(tmp_path)
    good = {"repo": REPO, "number": 9, "sha": NEW, "version": VERSION, "checks": {"unit": None}, "link": None}
    entries = [
        good,
        {**good, "repo": "example-org/unknown"},
        "not an object",
        {**good, "number": True},
        {**good, "number": 0},
        {**good, "sha": "x"},
        {**good, "version": "zz"},
        {**good, "checks": {}},
        {**good, "checks": []},
        {**good, "link": 5},
        {**good, "checks": {"Bad Name": None}},
        {**good, "checks": {"unit": "ck-1"}},
        {**good, "checks": {"unit": 3}},
        {**good, "own": "unit"},
        {**good, "own": ["Bad Name"]},
        {**good, "ordered": [3]},
        {**good, "attempts": []},
        {**good, "attempts": {"unit": 0}},
        {**good, "attempts": {"unit": True}},
        {**good, "attempts": {"unit": "1"}},
        {**good, "attempts": {"Bad Name": 1}},
        {**good, "queued_at": 5},
        {**good, "queued_at": "yesterday"},
        {**good, "whole": 1},
        {**good, "carried": "unit"},
    ]
    cancels = {
        "ck-00000000000a": "superseded",
        "ck-1": "closed",
        "ck-00000000000b": "other",
        "ck-00000000000c": ["closed"],  # written by hand: a reason that is no text is left out, not a failed tick
    }
    control.ledger.write_text(json.dumps({"heads": entries, "cancels": cancels}), encoding="utf-8")
    asyncio.run(control.advance())
    assert link.ops("cancel") == [{"check_id": "ck-00000000000a", "reason": "superseded"}]
    assert [orphan.number for orphan in control.orphans] == [9]
    assert f"ci.ledger_loaded heads=1 cancels=1 dropped={len(entries) - 1}" in logs
    asyncio.run(control.advance())
    assert len(link.ops("cancel")) == 1  # the ledger is read once per start


@pytest.mark.parametrize(
    "text",
    [
        "{",
        json.dumps([]),
        json.dumps({"heads": {}, "cancels": {}}),
        json.dumps({"heads": [], "cancels": {}, "orders": {}}),
        json.dumps({"heads": [], "cancels": {}, "pending": {}}),
    ],
)
@pytest.mark.usefixtures("tick_order")
def test_a_ledger_that_does_not_fit_is_logged_and_overwritten(tmp_path: Path, text: str) -> None:
    control, _link, _github, _clock, logs = _controller(tmp_path)
    control.ledger.write_text(text, encoding="utf-8")
    _tick(control)
    assert "ci.ledger_invalid" in logs
    assert control.orphans == []
    assert [entry["sha"] for entry in _ledger(control)["heads"]] == [SHA]


@pytest.mark.usefixtures("tick_order")
def test_an_unwritable_ledger_is_logged_and_written_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    control, _link, _github, _clock, logs = _controller(tmp_path)
    real = os.replace

    def refuse(_source: Any, _target: Any) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(os, "replace", refuse)
    _tick(control)
    assert "ci.ledger_unwritable error=OSError" in logs
    assert not control.ledger.exists()
    assert [path.name for path in control.config.spool.iterdir() if path.name.startswith(".")] == []
    monkeypatch.setattr(os, "replace", real)
    _tick(control)
    assert control.ledger.exists()
    written = control.ledger.stat().st_mtime_ns
    _tick(control)
    assert control.ledger.stat().st_mtime_ns == written  # unchanged: not written again


@pytest.mark.usefixtures("tick_order")
def test_an_orphan_superseded_beside_a_full_list_of_leftovers_drops_the_oldest(tmp_path: Path) -> None:
    control, _link, github, _clock, logs = _mode_controller(tmp_path, "aggregate")
    repository = control.config.repositories[0]
    other = "c" * 40
    waiting = [
        Leftover(repository, other, "agent/ci", "error", f"waiting {index}", None, 100.0)
        for index in range(LEFTOVER_MAX)
    ]
    control.leftovers = list(waiting)
    control.ledger_loaded = True
    control.orphans = [Orphan(REPO, 7, SHA, VERSION, (("unit", None),))]
    github.open = [Pull(7, NEW, "develop")]
    asyncio.run(control.poll())
    assert "ci.leftover_dropped reason=full" in logs
    assert (SHA, "agent/ci", "error", SUPERSEDED, None) in github.statuses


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
    link.fail["pull"] = [LinkDown("x"), LinkDown("x")]  # the poll's question and the one the same tick asks again
    link.fail["audit"] = [LinkRefused("request_invalid")]
    _tick(control)
    assert control.heads == {}
    assert "ci.attribution_failed number=7 error=LinkDown" in logs
    _tick(control)
    assert (REPO, 7) in control.heads
    target = target_of(control.audit_key, REPO, 7, SHA)
    assert f"ci.audit_failed number=7 target={target} stage=accepted error=LinkRefused" in logs


def test_the_runner_without_an_owner_answer_is_no_owner(tmp_path: Path) -> None:
    control, link, _github, _clock, _logs = _controller(tmp_path)

    async def find(answer: Any) -> Any:
        async def call(_op: str, **_body: Any) -> Any:
            return answer

        link.call = call  # type: ignore[method-assign,assignment]
        return await control.pulls.find(REPO, 7)

    seen: list[dict[str, Any]] = []

    async def unconfigured() -> Any:
        async def call(_op: str, **body: Any) -> Any:
            seen.append(body)
            return {"owner": None}

        link.call = call  # type: ignore[method-assign,assignment]
        return await control.pulls.find("other-org/other", 7)

    assert asyncio.run(unconfigured()) is None
    assert seen == [{"repo": "other-org/other", "number": 7}]  # no organization to name
    assert asyncio.run(find({"owner": "x"})) is None
    assert asyncio.run(find({"owner": {"org_id": 5}})) is None
    assert asyncio.run(find({"owner": PR_OWNER.body()})) == PR_OWNER


def test_audit_targets_are_opaque_ids_the_area_takes(tmp_path: Path) -> None:
    control, link, github, _clock, logs = _controller(tmp_path)
    github.open = [Pull(7, SHA, "develop"), Pull(9, NEW, "develop")]
    _tick(control)
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    stages = sorted(audit["detail"]["stage"] for audit in link.audits)
    assert stages == ["accepted", "ended", "refused"]
    for audit in link.audits:
        target = audit["target_id"]
        assert TARGET.fullmatch(target), target
        assert not any(part in target for part in ("pull", "unit", SHA[:7], NEW[:7]))
    refused = target_of(control.audit_key, REPO, 9, NEW)
    assert f"ci.audit number=9 target={refused} stage=refused" in logs
    assert f"ci.audit number=7 target={target_of(control.audit_key, REPO, 7, SHA, 'unit')} stage=ended" in logs


def test_a_target_is_a_keyed_digest_of_repository_head_and_check() -> None:
    key, other = b"k" * 32, b"o" * 32
    head = target_of(key, REPO, 7, SHA)
    check = target_of(key, REPO, 7, SHA, "unit")
    assert TARGET.fullmatch(head)
    assert len(head) == 27
    assert TARGET.fullmatch(check)
    assert check.startswith(head + ":")
    # HMAC-SHA-256 of `<repository>#<number>@<sha>` and of that text with `/<check>`, cut to 24 and 8 hex digits
    text = f"{REPO}#7@{SHA}"
    assert head == "ci:" + hmac.new(key, text.encode(), hashlib.sha256).hexdigest()[:24]
    assert check == head + ":" + hmac.new(key, f"{text}/unit".encode(), hashlib.sha256).hexdigest()[:8]
    assert target_of(key, REPO, 7, SHA) == head
    assert len({head, target_of(other, REPO, 7, SHA), target_of(key, REPO, 8, SHA), target_of(key, REPO, 7, NEW)}) == 4
    assert target_of(key, "example-org/other", 7, SHA) != head
    assert target_of(key, REPO, 7, SHA, "lint") != check
    keys = {Controller(config(), FakeLink(), FakeGitHub(Path(".")), print).audit_key for _ in range(2)}
    assert len(keys) == 2
    assert all(len(found) == 32 for found in keys)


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
    metrics.releases["opened"] += 1
    metrics.observe(metrics.pickup, 2.5)
    metrics.observe(metrics.duration, -1.0)
    repository = config().repositories[0]
    check = Check("unit", "pytest", 4, 600)
    head = Head(repository, 7, SHA, None, [Run(check, 10.0), Run(check, 20.0, state="running")])
    text = metrics.render([head], 70.0)
    assert "agent_ci_heads_accepted_total 2" in text
    assert 'agent_ci_heads_refused_total{reason="pull_request_not_from_agent"} 1' in text
    assert 'agent_ci_checks_ended_total{state="passed"} 2' in text
    assert 'agent_ci_release_pulls_total{outcome="opened"} 1' in text
    assert "agent_ci_checks_waiting 1" in text
    assert "agent_ci_checks_running 1" in text
    assert "agent_ci_oldest_waiting_seconds 60" in text
    # ADR-817: a check held for Review 1 waits for the review, not for room
    assert "agent_ci_oldest_room_wait_seconds 0" in text
    reviewed = Head(repository, 8, SHA, None, [Run(check, 10.0), Run(check, 40.0)], reviewed=True, reviewed_at=30.0)
    released = Head(repository, 9, SHA, None, [Run(check, 5.0)], reviewed=True)  # a release rule's head: no finding
    text = metrics.render([head, reviewed, released], 70.0)
    assert "agent_ci_oldest_waiting_seconds 65" in text
    assert "agent_ci_oldest_room_wait_seconds 65" in text  # the release head's, waiting since it was queued
    text = metrics.render([head, reviewed], 70.0)
    assert "agent_ci_oldest_room_wait_seconds 40" in text  # from the finding at 30, not from its queueing at 10
    assert "agent_ci_poll_age_seconds 0" in text
    assert "agent_ci_pickup_seconds_sum 2.5" in text
    assert "agent_ci_check_seconds_count 1" in text
    assert "example" not in text
    metrics.polled_at = 50.0
    assert "agent_ci_poll_age_seconds 20" in metrics.render([], 70.0)
    # ADR-817: before its first complete poll the age counts from the start, so a controller that never completes one
    # is seen (ci-controller-polls-failing)
    assert "agent_ci_poll_age_seconds 60" in Metrics(started_at=10.0).render([], 70.0)
    assert "agent_ci_poll_age_seconds 5" in Metrics(started_at=10.0, polled_at=65.0).render([], 70.0)
    control, _link, _github, clock, _logs = _controller(tmp_path)
    assert control.metrics.started_at == clock[0]
    kept = Metrics(started_at=1.0)
    assert Controller(control.config, control.link, control.github, print, metrics=kept).metrics.started_at == 1.0
    assert not Head(repository, 7, SHA, None).runs
    assert Head(repository, 7, SHA, None).done


def test_the_metrics_name_the_commit_the_controller_runs() -> None:
    # a stale controller on a device is seen: the gauge names the commit of its program environment
    assert f'agent_ci_build_info{{commit="{SHA}"}} 1' in Metrics(commit=SHA).render([], 0.0)
    assert 'agent_ci_build_info{commit="unknown"} 1' in Metrics().render([], 0.0)
    assert UNKNOWN_COMMIT == "unknown"


def test_the_running_commit_comes_from_the_install_of_its_program_environment() -> None:
    def direct_url(data: object) -> Any:
        return lambda: json.dumps(data)

    built = {"url": "https://github.com/DFXswiss/agent", "vcs_info": {"vcs": "git", "commit_id": SHA}}
    assert running_commit(direct_url(built)) == SHA  # `install --source <commit>`: pip's direct_url.json (PEP 610)
    assert running_commit(direct_url({**built, "vcs_info": {"vcs": "git", "commit_id": SHA.upper()}})) == SHA
    for other in (
        {"url": "file:///srv/agent", "dir_info": {}},  # `install --source <checkout>`
        {"url": "file:///srv/agent", "dir_info": {"editable": True}},  # an editable install
        {"url": "x", "vcs_info": {"vcs": "hg", "commit_id": SHA}},
        {"url": "x", "vcs_info": {"vcs": "git", "commit_id": "abc"}},
        {"url": "x", "vcs_info": "git"},
        [SHA],
    ):
        assert running_commit(direct_url(other)) == UNKNOWN_COMMIT
    assert running_commit(lambda: None) == UNKNOWN_COMMIT  # no direct_url.json, or no distribution at all
    assert running_commit(lambda: "{not json") == UNKNOWN_COMMIT
    actual = running_commit()  # this test environment's own install: an editable one, or a built one
    assert actual == UNKNOWN_COMMIT or re.fullmatch(r"[0-9a-f]{40}", actual)


def test_a_program_without_the_distribution_runs_an_unknown_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> Any:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "distribution", missing)
    assert controller_module._direct_url() is None
    assert running_commit() == UNKNOWN_COMMIT


def test_the_service_logs_the_commit_it_runs_at_its_start(tmp_path: Path) -> None:
    control, _link, _github, _clock, logs = _controller(tmp_path)
    control.metrics.commit = SHA

    async def run_once() -> None:
        stopping = asyncio.Event()
        asyncio.get_running_loop().call_later(0.02, stopping.set)
        await serve(control, stopping=stopping, textfile_dir=tmp_path, tick_s=0.005)

    asyncio.run(run_once())
    assert logs[0] == f"ci.started commit={SHA}"
    assert sum(line.startswith("ci.started") for line in logs) == 1  # once per start, not per tick
    assert f'agent_ci_build_info{{commit="{SHA}"}} 1' in (tmp_path / "agent_ci.prom").read_text(encoding="utf-8")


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
    # the sweep takes archives only: the ledger stays
    assert sorted(path.name for path in spool.iterdir()) == sorted([held.name, "young.tar.gz", "notes.txt", LEDGER])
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
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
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

    monkeypatch.setattr(controller_module, "running_commit", lambda: SHA)
    assert main(["--config", str(good), "--textfile-dir", str(tmp_path)], run=run) == 0
    assert ran == [True]
    out = capsys.readouterr().out
    assert "ci.github_failed call=open_pulls error=unreachable" in out
    assert out.splitlines()[0] == f"ci.started commit={SHA}"
    assert f'agent_ci_build_info{{commit="{SHA}"}} 1' in (tmp_path / "agent_ci.prom").read_text(encoding="utf-8")


def test_main_bounds_the_service_before_it_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-2020 L2 and L3 through the real `main`: the service lowers its account's processes to
    `rlimits.CI_PROCESSES`, its open files to `rlimits.DAEMON_FILES` and writes no core file, soft and hard alike, and
    logs `ci.limits` before it runs. The system calls are a double: this test process keeps its own limits."""
    limits = Limits(launchd_start()).install(monkeypatch)
    monkeypatch.setattr(rlimits, "active", lambda: True)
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
    served: list[bool] = []

    def run(coroutine: Any) -> None:  # the service itself is `test_main_refuses_a_bad_configuration_and_starts_...`
        coroutine.close()
        served.append(True)

    assert main(["--config", str(good)], run=run) == 0
    assert served == [True]
    assert capsys.readouterr().out.splitlines()[0] == "ci.limits processes=128 files=10240 core=0"
    assert limits.limits == {
        resource.RLIMIT_NPROC: (rlimits.CI_PROCESSES, rlimits.CI_PROCESSES),
        resource.RLIMIT_NOFILE: (rlimits.DAEMON_FILES, rlimits.DAEMON_FILES),
        resource.RLIMIT_CORE: (0, 0),
    }


# -- the page of a head (ADR-691) ----------------------------------------------------------------------------------


def _reports(link: FakeLink) -> list[tuple[str, str, str | None, str | None]]:
    return [(body["check"], body["state"], body["reason"], body["check_id"]) for body in link.ops("report")]


def _head(control: Controller) -> Head:
    return control.heads[(REPO.lower(), 7)]


def test_every_state_of_a_check_is_reported_once_for_the_page_of_its_head(tmp_path: Path) -> None:
    control, link, _github, _clock, _logs = _controller(tmp_path)
    link.first[SHA] = False
    _tick(control)
    head = _head(control)
    assert _reports(link) == [("unit", "held", None, None), ("lint", "held", None, None)]
    first = link.ops("report")[0]
    assert first["owner"] == PR_OWNER.body()
    assert first["run"] == head.run
    assert first["head"] == {"repo": REPO, "number": 7, "sha": SHA}
    assert first["queued_at"] == "1970-01-12T13:46:40.000Z"  # the controller's wall clock at acceptance
    link.first[SHA] = True
    _tick(control, poll=False)
    assert _reports(link)[2:] == [
        ("unit", "running", None, "ck-000000000001"),
        ("lint", "running", None, "ck-000000000002"),
    ]
    link.finish("ck-000000000001")
    link.finish("ck-000000000002", "timed_out", reason=None)
    _tick(control, poll=False)
    assert _reports(link)[4:] == [
        ("unit", "passed", None, "ck-000000000001"),
        ("lint", "timed_out", None, "ck-000000000002"),
    ]
    _tick(control, poll=False)
    assert len(link.ops("report")) == 6  # nothing is reported twice
    assert {body["run"] for body in link.ops("report")} == {head.run}
    assert control.page_of(head) == f"https://agent.test/tasks/{PR_TASK}?tab=ci&run={head.run}"


def test_a_queued_check_with_its_review_waits_for_capacity_as_queued(tmp_path: Path) -> None:
    control, link, _github, _clock, _logs = _controller(tmp_path)
    link.fits[4] = False
    link.fits[8] = False
    _tick(control)
    _tick(control, poll=False)
    assert _reports(link) == [
        ("unit", "held", None, None),
        ("lint", "held", None, None),
        ("unit", "queued", None, None),
        ("lint", "queued", None, None),
    ]


def test_a_superseded_head_reports_its_open_checks_superseded_and_a_new_run_begins(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _controller(tmp_path)
    _tick(control)
    old = _head(control).run
    github.open = [Pull(7, NEW, "develop")]
    _tick(control)
    ended = [(body["check"], body["state"], body["reason"]) for body in link.ops("report") if body["run"] == old][-2:]
    assert ended == [("unit", "superseded", "superseded"), ("lint", "superseded", "superseded")]
    new = _head(control)
    assert new.run != old
    assert [body["head"]["sha"] for body in link.ops("report") if body["run"] == new.run] == [NEW] * 4
    github.open = []
    _tick(control)
    closed = [(body["state"], body["reason"]) for body in link.ops("report") if body["run"] == new.run][-2:]
    assert closed == [("cancelled", "closed"), ("cancelled", "closed")]


def test_an_older_runner_without_reports_changes_nothing_else(tmp_path: Path) -> None:
    control, link, github, _clock, logs = _controller(tmp_path)
    link.fail["report"] = [LinkRefused("unknown_op")]
    _tick(control)
    assert control.reports is False
    assert logs.count("ci.report_unsupported") == 1
    assert len(link.ops("report")) == 1  # asked once, then never again until a restart
    link.finish("ck-000000000001")
    link.finish("ck-000000000002")
    _tick(control, poll=False)
    assert len(link.ops("report")) == 1
    assert _statuses(github, "agent/unit")[-1][0] == "success"  # the checks and their statuses go on
    task = f"https://agent.test/tasks/{PR_TASK}"
    assert {status[4] for status in github.statuses} == {task}  # its page would stay empty: they link to the task
    assert control.target(_head(control)) == task


def test_the_target_of_a_head_without_an_owner_or_a_task_link_is_none(tmp_path: Path) -> None:
    control, _link, _github, _clock, _logs = _controller(tmp_path, task_url=None)
    _tick(control)
    assert control.target(_head(control)) is None
    control.reports = False
    assert control.target(_head(control)) is None
    assert control.target(Head(control.config.repositories[0], 7, SHA, None)) is None


@pytest.mark.parametrize("statuses", ["checks", "both"])
def test_the_superseded_status_of_a_check_links_to_the_page_of_its_head(tmp_path: Path, statuses: str) -> None:
    control, _link, github, _clock, _logs = _mode_controller(tmp_path, statuses)
    _tick(control)
    page = control.page_of(_head(control))
    github.open = [Pull(7, NEW, "develop")]
    _tick(control)
    superseded = [status for status in github.statuses if status[0] == SHA and status[3] == SUPERSEDED]
    contexts = {"agent/unit", "agent/lint"} | ({"agent/ci"} if statuses == "both" else set())
    assert {status[1] for status in superseded} == contexts
    assert {status[4] for status in superseded} == {page}


def test_a_runner_that_is_away_is_asked_again_and_a_refused_report_is_not_repeated(tmp_path: Path) -> None:
    control, link, _github, _clock, logs = _controller(tmp_path)
    link.fail["report"] = [LinkDown("x")]
    _tick(control, poll=True)
    assert _reports(link)[:2] == [("unit", "held", None, None), ("unit", "running", None, "ck-000000000001")]
    # unit, then both
    assert [(check, state) for check, state, *_ in _reports(link)] == [
        ("unit", "held"),
        ("unit", "running"),
        ("lint", "running"),
    ]
    link.fail["report"] = [LinkRefused("request_invalid")]
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    assert "ci.report_refused number=7 check=unit code=request_invalid" in logs
    _tick(control, poll=False)
    assert [state for check, state, *_ in _reports(link) if check == "unit"].count("passed") == 1


def test_a_running_check_is_reported_again_once_its_vm_is_ready(tmp_path: Path) -> None:
    control, link, _github, _clock, _logs = _controller(tmp_path)
    _tick(control)  # held for Review 1 at the poll (ADR-902), then started: running as far as the controller knows
    assert [state for _check, state, *_ in _reports(link)] == ["held", "held", "running", "running"]
    _tick(control, poll=False)  # the runner answers `running`: the VM is ready, the page gets the start
    assert [state for _check, state, *_ in _reports(link)][4:] == ["running", "running"]
    _tick(control, poll=False)
    assert len(link.ops("report")) == 6


def test_a_final_report_the_runner_is_not_ready_for_is_asked_again(tmp_path: Path) -> None:
    """The runner answers `not_ready` while it still keeps a check's log: the report is repeated on the next tick, the
    other checks are reported meanwhile."""
    control, link, _github, _clock, logs = _controller(tmp_path)
    _tick(control)
    link.finish("ck-000000000001")
    link.finish("ck-000000000002")
    link.fail["report"] = [LinkRefused(NOT_READY)]
    _tick(control, poll=False)
    assert [(check, state) for check, state, *_ in _reports(link)][-2:] == [("unit", "passed"), ("lint", "passed")]
    _tick(control, poll=False)
    assert [(check, state) for check, state, *_ in _reports(link)][-1:] == [("unit", "passed")]
    _tick(control, poll=False)
    assert [state for check, state, *_ in _reports(link) if check == "unit"].count("passed") == 2
    assert not any("ci.report_refused" in line for line in logs)


def test_the_last_reports_of_an_ended_head_are_asked_again_for_a_while(tmp_path: Path) -> None:
    control, link, github, clock, logs = _controller(tmp_path)
    _tick(control)
    old = _head(control).run
    link.fail["report"] = [LinkRefused(NOT_READY), LinkDown("x")]
    github.open = [Pull(7, NEW, "develop")]  # superseded: the runner is not ready for unit, then away
    asyncio.run(control.poll())
    assert [head.run for head, _since in control.ending] == [old]
    _tick(control, poll=False)
    superseded = {
        (b["check"], b["state"]) for b in link.ops("report") if b["run"] == old and b["state"] == "superseded"
    }
    assert superseded == {("lint", "superseded"), ("unit", "superseded")}
    assert control.ending == []
    # a runner that stays away: the reports are dropped after ENDING_KEEP_S
    github.open = [Pull(7, SHA, "develop")]
    link.fail["report"] = [LinkDown("x")] * 100
    _tick(control)
    assert len(control.ending) == 1
    clock[0] += ENDING_KEEP_S
    _tick(control, poll=False)
    assert control.ending == []
    assert any(line.startswith("ci.report_dropped number=7") for line in logs)


@pytest.mark.usefixtures("tick_order")
def test_a_restarted_controller_reports_the_head_under_a_new_run(tmp_path: Path) -> None:
    """A restart forgets the old run; the web shows the newest run of a head (`core/ci/checks.ts` `replaced_by`)."""
    control, link, github, clock, logs = _controller(tmp_path)
    _tick(control)
    old = _head(control).run
    restarted = Controller(control.config, link, github, logs.append, clock=lambda: clock[0], wall=lambda: 1_000_000.0)
    _tick(restarted)
    new = _head(restarted)
    assert new.run != old
    assert [(body["run"], body["head"]["sha"]) for body in link.ops("report")][-2:] == [(new.run, SHA)] * 2
    assert restarted.page_of(new) == f"https://agent.test/tasks/{PR_TASK}?tab=ci&run={new.run}"
    # the restart draws a new key: the same head is accepted again under another opaque target
    accepted = [audit["target_id"] for audit in link.audits if audit["detail"]["stage"] == "accepted"]
    assert accepted == [target_of(control.audit_key, REPO, 7, SHA), target_of(restarted.audit_key, REPO, 7, SHA)]
    assert accepted[0] != accepted[1]


@pytest.mark.usefixtures("tick_order")
def test_a_restarted_controller_refuses_an_open_pull_request_again_under_a_new_target(tmp_path: Path) -> None:
    """A restart forgets what the controller refused: the pull request is refused and audited again, and the new key
    gives that row another opaque target (spec 16 section 18.1)."""
    control, link, github, clock, logs = _controller(tmp_path)
    github.open = [Pull(9, NEW, "develop")]
    _tick(control)
    restarted = Controller(control.config, link, github, logs.append, clock=lambda: clock[0], wall=lambda: 1_000_000.0)
    _tick(restarted)
    refused = [audit["target_id"] for audit in link.audits if audit["detail"]["stage"] == "refused"]
    assert refused == [target_of(control.audit_key, REPO, 9, NEW), target_of(restarted.audit_key, REPO, 9, NEW)]
    assert refused[0] != refused[1]


def test_the_page_of_a_head_needs_an_owner_and_a_task_link(tmp_path: Path) -> None:
    control, _link, _github, _clock, _logs = _controller(tmp_path, task_url=None)
    _tick(control)
    assert control.page_of(_head(control)) is None
    repository = config().repositories[0]
    assert control.page_of(Head(repository, 7, SHA, None)) is None
    queried = config(task_url="https://agent.test/o/x/t/{task_id}?view=1")
    assert queried.page(PR_TASK, "r") == f"https://agent.test/o/x/t/{PR_TASK}?view=1&tab=ci&run=r"
    assert Head(repository, 7, SHA, None).run != Head(repository, 7, SHA, None).run


def test_the_shown_state_of_a_check(tmp_path: Path) -> None:
    repository = config().repositories[0]
    head = Head(repository, 7, SHA, None)
    run = Run(Check("unit", "pytest", 4, 600), 0.0)
    assert Controller.shown(head, run) == "held"
    head.reviewed = True
    assert Controller.shown(head, run) == "queued"
    run.state, run.reason = "cancelled", "superseded"
    assert Controller.shown(head, run) == "superseded"
    run.reason = "closed"
    assert Controller.shown(head, run) == "cancelled"


class HangingLink(FakeLink):
    """A runner that takes some calls and never answers them: `hang` names the op and the heads (`sha` of the body,
    None: every call of the op); `room` is what `capacity` names against the VM (None: an older runner, only `fits`)."""

    def __init__(self) -> None:
        super().__init__()
        self.hang: dict[str, set[str] | None] = {}
        self.room: str | None = None

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op in self.hang:
            shas = self.hang[op]
            if shas is None or body.get("sha") in shas:
                self.calls.append((op, body))
                await asyncio.Event().wait()  # taken, never answered
        if op == "capacity" and self.room is not None:
            self.calls.append((op, body))
            return {"fits": False, "reason": self.room}
        return await super().call(op, **body)


def _hanging(tmp_path: Path) -> tuple[Controller, HangingLink, FakeGitHub, list[float], list[str]]:
    control, _link, github, clock, logs = _controller(tmp_path)
    link = HangingLink()
    control.link = link
    control.answer_s = control.slow_answer_s = 0.01  # the bounds of `_call`, without seconds of real waiting
    return control, link, github, clock, logs


def _advance_within(control: Controller, seconds: float = 2.0) -> None:
    """One tick that must end within `seconds`: a controller that waits for a runner operation that hangs fails here
    instead of hanging the test."""
    asyncio.run(asyncio.wait_for(control.advance(), seconds))


def test_a_check_without_room_or_runner_names_why_and_starts_on_the_first_tick_with_room(tmp_path: Path) -> None:
    """Regression of 2026-12-22 (the checks of a repository stayed a silent "queued" for hours): a queued check that may
    start but finds no answer of the runner, a `capacity` that hangs or no room says why and since when - in its own
    status and in the aggregate - instead of a plain "queued", and it starts on the first tick on which `capacity`
    answers `fits`. On the code before the fix the first status stays "queued" and the hung `capacity` hangs the
    tick."""
    control, link, github, clock, logs = _hanging(tmp_path)
    asyncio.run(control.poll())
    link.fail["capacity"] = [LinkDown("x"), LinkDown("x")]  # the runner is away: both sizes of the head
    _advance_within(control)
    assert link.ops("check") == []
    assert _statuses(github, "agent/unit")[-1] == ("pending", f"queued: runner not reachable since {SINCE}")
    assert _statuses(github, "agent/ci")[-1] == (
        "pending",
        f"0 of 2 running, 2 queued: runner not reachable since {SINCE}",
    )
    text = control.metrics.render(list(control.heads.values()), clock[0])
    assert 'agent_ci_checks_waiting_by_reason{reason="runner"} 2' in text
    assert 'agent_ci_checks_waiting_by_reason{reason="room"} 0' in text
    assert 'agent_ci_link_failures_total{op="capacity"} 2' in text
    posted = len(github.statuses)
    link.fail["capacity"] = [LinkDown("x"), LinkDown("x")]
    _advance_within(control)  # the same reason: nothing posted again (GitHub's budget)
    assert len(github.statuses) == posted
    assert link.ops("check") == []
    link.hang["capacity"] = None  # the runner takes the look and never answers it
    _advance_within(control)
    assert len(github.statuses) == posted  # another reason within `poll_seconds` keeps the shown one
    clock[0] += control.config.poll_seconds
    _advance_within(control)
    assert "ci.link_timeout op=capacity wait_s=0.01" in logs
    assert _statuses(github, "agent/unit")[-1] == (
        "pending",
        f"queued: runner did not answer capacity in time since {SINCE}",
    )
    del link.hang["capacity"]
    link.room = "memory"  # the runner answers: no room, and why
    clock[0] += control.config.poll_seconds
    _advance_within(control)
    assert _statuses(github, "agent/unit")[-1] == ("pending", f"queued: {ROOM_4} (memory) since {SINCE}")
    assert _statuses(github, "agent/lint")[-1] == (
        "pending",
        f"queued: no room for a 8-core CI VM on this device (memory) since {SINCE}",
    )
    assert _statuses(github, "agent/ci")[-1] == (
        "pending",
        f"0 of 2 running, 2 queued: {ROOM_4} (memory) since {SINCE}",
    )
    link.room = None  # room is free
    _advance_within(control)
    assert [body["check"]["name"] for body in link.ops("check")] == ["unit", "lint"]
    assert _statuses(github, "agent/unit")[-1] == ("pending", "running")
    assert _statuses(github, "agent/ci")[-1] == ("pending", "2 of 2 running")
    assert all(run.waiting is None and run.wait_since is None for run in control.heads[(REPO, 7)].runs)


def test_an_unchanged_reason_does_not_delay_the_next_one(tmp_path: Path) -> None:
    """`Run.wait_at` is the time the shown text last changed: the same reason seen again after `poll_seconds` keeps it,
    so a new reason on the next tick is shown at once. Without the early return for an unchanged text in
    `Controller._wait` the same reason resets `wait_at` and the new one waits up to another `poll_seconds`."""
    control, link, github, clock, _logs = _hanging(tmp_path)
    asyncio.run(control.poll())
    link.fail["capacity"] = [LinkDown("x"), LinkDown("x")]
    _advance_within(control)
    assert _statuses(github, "agent/unit")[-1] == ("pending", f"queued: runner not reachable since {SINCE}")
    clock[0] += control.config.poll_seconds + 1
    link.fail["capacity"] = [LinkDown("x"), LinkDown("x")]
    _advance_within(control)  # the same reason, after poll_seconds: wait_at stays
    link.room = "memory"
    _advance_within(control)  # another reason: shown at once
    assert _statuses(github, "agent/unit")[-1] == ("pending", f"queued: {ROOM_4} (memory) since {SINCE}")


def test_a_hung_runner_operation_of_one_head_does_not_hold_the_start_of_another(tmp_path: Path) -> None:
    """Regression of 2026-12-22: every call of the runner is bounded (`Controller._call`), so a `review` the runner
    never answers for one head costs that head one bound and the other head's check starts in the same tick. On the
    code before the fix the tick waits for the hung call (900 s in production) and starts nothing."""
    control, link, github, _clock, logs = _hanging(tmp_path)
    first, second = "3" * 40, "4" * 40
    link.pulls = {3: PR_OWNER, 4: PR_OWNER}
    github.files["develop"] = json.dumps(
        {"checks": [{"name": "unit", "kind": "light", "command": "pytest", "cpus": 4}]}
    ).encode()
    github.open = [Pull(3, first, "develop"), Pull(4, second, "develop")]  # head 3 is accepted first and goes first
    link.hang["review"] = {first}
    asyncio.run(control.poll())
    _advance_within(control)
    assert [body["head"]["number"] for body in link.ops("check")] == [4]
    assert "ci.link_timeout op=review wait_s=0.01" in logs
    assert "ci.review_unknown number=3 error=LinkTimeout" in logs
    assert control.metrics.link == {"review": 1}
    assert control.heads[(REPO, 3)].runs[0].state == "queued"  # held: its Review 1 comment is not known


def test_an_audit_row_the_runner_did_not_take_is_sent_again_on_a_later_tick(tmp_path: Path) -> None:
    """Regression of 2026-12-22 (a head had no `accepted` row at the hub at all): an `accepted` row the runner does not
    take - away, or no answer in time - is sent again on every tick until it takes it. On the code before the fix it
    was logged `ci.audit_failed` and never sent again."""
    control, link, _github, _clock, logs = _hanging(tmp_path)
    link.fail["audit"] = [LinkDown("x")]
    asyncio.run(control.poll())
    target = target_of(control.audit_key, REPO, 7, SHA)
    assert f"ci.audit_failed number=7 target={target} stage=accepted error=LinkDown" in logs
    assert link.audits == []
    link.fail["audit"] = [LinkDown("x")]  # still away on the next tick: kept
    _advance_within(control)
    assert link.audits == []
    _advance_within(control)
    assert [(audit["task_id"], audit["target_id"], audit["detail"]["stage"]) for audit in link.audits] == [
        (PR_TASK, target, "accepted")
    ]
    assert f"ci.audit number=7 target={target} stage=accepted again=1" in logs
    _advance_within(control)
    assert len(link.audits) == 1  # taken: not sent again


def test_the_unsent_audit_rows_are_bounded_and_a_refusal_ends_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`unsent` keeps at most `AUDIT_UNSENT_MAX` rows (the oldest goes, logged), a row the runner refuses is refused
    for good (never kept, or dropped when it is refused on a later tick), and a call that hangs keeps the row."""
    monkeypatch.setattr(controller_module, "AUDIT_UNSENT_MAX", 1)
    control, link, _github, _clock, logs = _hanging(tmp_path)
    detail = {"stage": "ended"}

    async def row(place: str) -> bool:
        return await control._audit_row(PR_TASK, "ci:" + "a" * 24, place, "ok", detail)

    link.hang["audit"] = None
    assert asyncio.run(row("number=1")) is False  # no answer in time: kept
    del link.hang["audit"]
    link.fail["audit"] = [LinkDown("x"), LinkRefused("request_invalid")]
    assert asyncio.run(row("number=2")) is False  # kept, and the older one goes
    assert asyncio.run(row("number=3")) is False  # refused: not kept
    assert [item[2] for item in control.unsent] == ["number=2"]
    assert f"ci.audit_dropped number=1 target=ci:{'a' * 24} stage=ended" in logs
    link.fail["audit"] = [LinkRefused("request_invalid")]
    _advance_within(control)
    assert control.unsent == []
    assert f"ci.audit_failed number=2 target=ci:{'a' * 24} stage=ended error=request_invalid" in logs
    assert link.audits == []


def test_a_check_waits_visibly_for_its_archive_or_its_owner(tmp_path: Path) -> None:
    """A followed head without its archive names GitHub (its quota, another failure of the fetch, or no fetch yet), a
    head without an owner names that; neither holds room for the heads after it."""
    control, link, github, _clock, _logs = _hanging(tmp_path)
    asyncio.run(control.poll())
    head = control.heads[(REPO, 7)]
    head.archive, head.archive_error = None, "rate_limited"
    _advance_within(control)
    assert _statuses(github, "agent/unit")[-1] == ("pending", f"queued: waiting for GitHub (quota) since {SINCE}")
    run = head.runs[0]
    Controller._unwait(run)
    head.archive_error = "spool_unwritable"  # Review 2 of #5085: the device's own disk, said as what it is
    assert control._not_ready(head, run)
    assert run.waiting == ("github", f"waiting for the device's disk to take the code since {SINCE}")
    head.archive_error = "rate_limited"
    Controller._unwait(run)
    head.attribution = None
    assert asyncio.run(control._start(head, run, {})) is None  # holds no room: no later head waits behind it
    assert run.waiting == ("owner", f"owner of the pull request not known yet since {SINCE}")
    assert link.ops("check") == []


def test_the_texts_of_a_waiting_check() -> None:
    assert github_text("rate_limited") == "waiting for GitHub (quota)"
    assert github_text("server_error") == "waiting for GitHub (server_error)"
    assert github_text("spool_unwritable") == "waiting for the device's disk to take the code"  # no failure of GitHub's
    assert github_text(None) == "waiting for GitHub (archive)"
    assert room_text(4, "slot") == "no room for a 4-core CI VM on this device (slot)"
    assert room_text(4, "made up") == "no room for a 4-core CI VM on this device"  # off the closed list: not shown
    assert runner_text("capacity", LinkRefused("vm_size_invalid")) == "runner refused capacity (vm_size_invalid)"
    assert runner_text("check", LinkTimeout("check")) == "runner did not answer check in time"
    assert runner_text("check", LinkDown("x")) == "runner not reachable"
    long = fitted("x" * 200)
    assert len(stamped(VERSION, long)) == aggregate.DESCRIPTION_MAX
    assert long.endswith("…")
    assert fitted("short") == "short"


def test_the_calls_that_do_real_work_get_the_longer_bound(tmp_path: Path) -> None:
    """`Controller._call`: `capacity`, `check` and `pull` (`SLOW_OPS`) wait up to `slow_answer_s`, every other call of
    the runner up to `answer_s`. With the bounds apart, the bound each hung call waited is the one its log names."""
    control, link, _github, _clock, logs = _hanging(tmp_path)
    control.answer_s, control.slow_answer_s = 0.01, 0.03
    slow = ("capacity", "check", "pull")
    fast = ("review", "result", "retry", "audit", "report", "cancel", "app")

    async def hung(op: str) -> None:
        link.hang[op] = None
        with pytest.raises(LinkTimeout):
            await control._call(op)

    for op in slow + fast:
        asyncio.run(asyncio.wait_for(hung(op), 2.0))
    waited = [line for line in logs if line.startswith("ci.link_timeout ")]
    assert waited == [f"ci.link_timeout op={op} wait_s=0.03" for op in slow] + [
        f"ci.link_timeout op={op} wait_s=0.01" for op in fast
    ]
    assert control.metrics.link == dict.fromkeys(slow + fast, 1)


def test_a_pull_the_runner_never_answers_ends_the_poll_and_is_counted(tmp_path: Path) -> None:
    """The owner of a pull request is asked through the bounded link (`Controller.pulls`, `BoundedLink`): a `pull` the
    runner takes and never answers costs the poll one bound, is logged and counted, and the head is asked again on
    the next tick. On a link that is not bounded the poll waits for ever."""
    control, link, github, clock, logs = _hanging(tmp_path)
    link.hang["pull"] = None
    asyncio.run(asyncio.wait_for(control.poll(), 2.0))
    _advance_within(control)
    assert "ci.link_timeout op=pull wait_s=0.01" in logs
    assert "ci.attribution_failed number=7 error=LinkTimeout" in logs
    assert control.heads == {}
    assert link.ops("check") == []
    text = control.metrics.render(list(control.heads.values()), clock[0])
    assert 'agent_ci_link_failures_total{op="pull"} 2' in text  # the poll's question and the tick's
    del link.hang["pull"]
    _tick(control, poll=False)  # without a poll: on the code before #4746 the head waits for the next one
    assert (REPO, 7) in control.heads
    assert github.statuses != []
    assert control.missed == {}


@pytest.mark.parametrize("failure", ["no_answer", "refused", "unread"])
def test_a_missed_answer_about_review_1_is_asked_again_on_the_next_tick(tmp_path: Path, failure: str) -> None:
    """Regression of 2026-12-31: on a busy device no poll met an answer of `review` in time, and drafts whose Review 1
    had passed stayed without checks. The next tick asks again, so its checks start without another poll."""
    control, link, github, _clock, _logs = _hanging(tmp_path)
    link.records = True
    github.open = [Pull(7, SHA, "develop", draft=True)]
    if failure == "no_answer":
        link.hang["review"] = None
    elif failure == "refused":
        link.fail["review"] = [LinkRefused("not_ready")]
    else:
        link.unread = "unreachable"
    asyncio.run(asyncio.wait_for(control.poll(), 2.0))
    assert control.heads == {}
    assert list(control.missed) == [(REPO, 7)]
    link.hang.clear()
    link.unread = None
    _advance_within(control)
    assert (REPO, 7) in control.heads
    assert control.missed == {}
    _advance_within(control)
    assert [body["check"]["name"] for body in link.ops("check")] == ["unit", "lint"]


def test_a_tick_waits_for_one_missed_answer_and_every_pull_request_has_its_turn(tmp_path: Path) -> None:
    """An owner the runner does not name again ends the tick's round and goes behind the others."""
    control, link = _missing(tmp_path, [3, 4])
    link.hang = {"pull": None}
    asked = len(link.ops("pull"))
    _advance_within(control)
    assert len(link.ops("pull")) == asked + 1
    assert list(control.missed) == [(REPO, 4), (REPO, 3)]
    link.hang.clear()
    _advance_within(control)
    assert list(control.heads) == [(REPO, 4), (REPO, 3)]
    assert control.missed == {}


def _missing(tmp_path: Path, numbers: Sequence[int]) -> tuple[Controller, HangingLink]:
    """A controller whose poll got no answer about the Review 1 of the drafts `numbers`, and its link."""
    control, link, github, _clock, _logs = _hanging(tmp_path)
    link.records, link.hang["review"] = True, None
    link.pulls = dict.fromkeys(numbers, PR_OWNER)
    github.open = [Pull(number, f"{number:x}" * 40, "develop", draft=True) for number in numbers]
    asyncio.run(asyncio.wait_for(control.poll(), 2.0))
    assert list(control.missed) == [(REPO, number) for number in numbers]
    return control, link


def test_drafts_without_an_answer_keep_no_reviewed_head_waiting(tmp_path: Path) -> None:
    """Red before: each draft that got no answer again ended the tick's round, so a reviewed head behind several of
    them waited one tick for each."""
    control, link = _missing(tmp_path, [1, 2, 3, 4, 5])
    link.hang["review"] = {f"{number}" * 40 for number in (1, 2, 3, 4)}
    _advance_within(control)
    assert list(control.heads) == [(REPO, 5)]
    assert list(control.missed) == [(REPO, number) for number in (1, 2, 3, 4)]


def test_a_round_of_missed_pull_requests_ends_after_a_tick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: once the runner answered again, one tick took every missed pull request in a row, however long that
    took, while no check was started or followed."""
    control, link = _missing(tmp_path, [1, 2, 3, 4])
    link.hang.clear()
    now, real = [control.clock()], control._pull
    control.clock = lambda: now[0]

    async def slow(*args: Any) -> None:
        await real(*args)
        now[0] += TICK_S * 0.6

    monkeypatch.setattr(control, "_pull", slow)
    asyncio.run(control._ask_missed())
    assert list(control.heads) == [(REPO, 1), (REPO, 2)]
    assert list(control.missed) == [(REPO, 3), (REPO, 4)]
    asyncio.run(control._ask_missed())
    assert list(control.heads) == [(REPO, number) for number in (1, 2, 3, 4)]
    assert (control.missed, control.foreseen, control.asking_missed) == ({}, {}, False)


def test_an_answer_that_no_review_counts_or_an_older_runner_is_not_asked_again_by_the_tick(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _controller(tmp_path)
    link.records, link.first[SHA] = True, False
    github.open = [Pull(7, SHA, "develop", draft=True)]
    asyncio.run(control.poll())
    assert control.missed == {}
    link.fail["review"] = [LinkRefused("unknown_op")]
    asyncio.run(control.poll())
    assert control.missed == {}


def test_a_head_that_moved_on_is_never_taken_again_from_a_missed_answer(tmp_path: Path) -> None:
    """The poll that lists the newer head, or no longer lists the pull request, drops the missed one."""
    control, link, github, _clock, _logs = _hanging(tmp_path)
    link.records, link.hang["review"] = True, None
    github.open = [Pull(7, SHA, "develop", draft=True)]
    asyncio.run(asyncio.wait_for(control.poll(), 2.0))
    newer = Pull(7, "9" * 40, "develop", draft=True)
    github.open = [newer]
    asyncio.run(asyncio.wait_for(control.poll(), 2.0))
    assert [pull for _repository, pull in control.missed.values()] == [newer]
    github.open = []
    asyncio.run(asyncio.wait_for(control.poll(), 2.0))
    assert control.missed == {}
    link.hang.clear()
    _advance_within(control)
    assert control.heads == {}


def test_a_check_ordered_again_names_githubs_quota_until_its_archive_is_fetched(tmp_path: Path) -> None:
    """A queued check whose head's archive could not be fetched names GitHub's kind of failure (`Head.archive_error`,
    set by the failed fetch itself), and a later fetch that succeeds clears it and the check starts. Here: both checks
    ended `error`, so the head dropped its archive; a person's new command queues `unit` again, and the fetch of the
    archive for it meets GitHub's quota."""
    control, link, github, clock, logs = _controller(tmp_path)
    orders: list[Order] = []

    async def commands(repository: Repository) -> Commands:
        return Commands(tuple(orders))

    control.commands = commands
    _tick(control)
    assert [body["check"]["name"] for body in link.ops("check")] == ["unit", "lint"]
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002", "error", reason="vm_lost", duration_ms=0, summary=None)
    clock[0] += 10.0
    _tick(control, poll=False)
    head = control.heads[(REPO, 7)]
    assert head.done
    assert head.archive is None  # every check ended: the archive is dropped
    orders.append(Order(2, 7, SHA, ("unit",), 2_000_100.0))
    github.fail["archive"] = ["rate_limited"]
    clock[0] += 10.0
    _tick(control)
    assert "ci.check_ordered_again number=7 check=unit" in logs
    assert "ci.github_failed call=archive error=rate_limited" in logs
    assert head.archive is None
    assert head.archive_error == "rate_limited"
    assert len(link.ops("check")) == 2
    assert _statuses(github, "agent/unit")[-1] == ("pending", f"queued: waiting for GitHub (quota) since {SINCE}")
    clock[0] += 10.0
    _tick(control)  # the next poll fetches the archive
    fetched = control.heads[(REPO, 7)]  # the same head (a new name: the asserts above narrowed `head` for mypy)
    assert fetched is head
    assert fetched.archive is not None
    assert fetched.archive_error is None
    assert [body["key"] for body in link.ops("check")][2:] == [f"{REPO}#7@{SHA}/{head.version}/unit#1"]
    assert _statuses(github, "agent/unit")[-1] == ("pending", "running")


def test_the_checks_of_a_later_head_name_the_earlier_one_that_waits_for_room(tmp_path: Path) -> None:
    """ADR-817 strict order: once a check of a head found no room, the checks of a later head wait behind it - their
    status says so (`WAIT_BEHIND`) and `agent_ci_checks_waiting_by_reason{reason="behind"}` counts them."""
    control, link, github, clock, _logs = _controller(tmp_path)
    link.pulls = {3: PR_OWNER, 4: PR_OWNER}
    github.files["develop"] = json.dumps(
        {"checks": [{"name": "platform", "kind": "light", "command": "pytest", "cpus": 12}]}
    ).encode()
    later, earlier = "3" * 40, "4" * 40
    github.open = [
        Pull(3, later, "develop", title="Feature three"),
        Pull(4, earlier, "develop", title="Unblocks develop: repair"),
    ]
    link.fits[12] = False
    _tick(control)
    assert link.ops("check") == []

    def last(sha: str, context: str) -> tuple[str, str]:
        found = [(state, text) for at, name, state, text, _url in github.statuses if at == sha and name == context]
        return found[-1][0], re.sub(r"^\[[0-9a-f]{12}\] ", "", found[-1][1])

    behind = f"an earlier pull request waits for room first since {SINCE}"
    assert last(later, "agent/platform") == ("pending", f"queued: {behind}")
    assert last(later, "agent/ci") == ("pending", f"0 of 1 running, 1 queued: {behind}")
    room = f"no room for a 12-core CI VM on this device since {SINCE}"
    assert last(earlier, "agent/platform") == ("pending", f"queued: {room}")
    text = control.metrics.render(list(control.heads.values()), clock[0])
    assert 'agent_ci_checks_waiting_by_reason{reason="behind"} 1' in text
    assert 'agent_ci_checks_waiting_by_reason{reason="room"} 1' in text


def _sha_status(github: FakeGitHub, sha: str, context: str) -> tuple[str, str]:
    """The newest `(state, description)` of `context` on the commit `sha`, without the digest in front."""
    found = [(state, text) for at, name, state, text, _url in github.statuses if at == sha and name == context]
    return found[-1][0], re.sub(r"^\[[0-9a-f]{12}\] ", "", found[-1][1])


def test_the_checks_of_a_later_head_name_the_runner_an_earlier_one_waits_for(tmp_path: Path) -> None:
    """Review 1 of #2009: when the earlier head's `capacity` gets no answer of the runner, the later heads' checks wait
    as well (no check starts behind it in the tick), but their status names the runner, as the earlier head's does,
    and `agent_ci_checks_waiting_by_reason{reason="runner"}` counts them - not "an earlier pull request waits for room
    first" under `behind`, which would be wrong for exactly the incident the runner's wait reports. With no room
    instead, the later head waits `behind` again. On the code before the fix the later head says `behind` at once."""
    control, link, github, clock, _logs = _controller(tmp_path)
    link.pulls = {3: PR_OWNER, 4: PR_OWNER}
    github.files["develop"] = json.dumps(
        {"checks": [{"name": "platform", "kind": "light", "command": "pytest", "cpus": 12}]}
    ).encode()
    later, earlier = "3" * 40, "4" * 40
    github.open = [
        Pull(3, later, "develop", title="Feature three"),
        Pull(4, earlier, "develop", title="Unblocks develop: repair"),
    ]
    link.fail["capacity"] = [LinkDown("x")]  # the runner is away for the earlier head's look
    _tick(control)
    assert link.ops("check") == []
    assert len(link.ops("capacity")) == 1  # the earlier head's look only: the later head asked nothing more
    away = f"runner not reachable since {SINCE}"
    assert _sha_status(github, earlier, "agent/platform") == ("pending", f"queued: {away}")
    assert _sha_status(github, later, "agent/platform") == ("pending", f"queued: {away}")
    assert _sha_status(github, later, "agent/ci") == ("pending", f"0 of 1 running, 1 queued: {away}")
    text = control.metrics.render(list(control.heads.values()), clock[0])
    assert 'agent_ci_checks_waiting_by_reason{reason="runner"} 2' in text
    assert 'agent_ci_checks_waiting_by_reason{reason="behind"} 0' in text
    link.fits[12] = False  # the runner answers again: no room
    clock[0] += control.config.poll_seconds
    _tick(control, poll=False)
    assert _sha_status(github, earlier, "agent/platform") == (
        "pending",
        f"queued: no room for a 12-core CI VM on this device since {SINCE}",
    )
    behind = f"an earlier pull request waits for room first since {SINCE}"
    assert _sha_status(github, later, "agent/platform") == ("pending", f"queued: {behind}")
    text = control.metrics.render(list(control.heads.values()), clock[0])
    assert 'agent_ci_checks_waiting_by_reason{reason="runner"} 0' in text
    assert 'agent_ci_checks_waiting_by_reason{reason="behind"} 1' in text
    assert 'agent_ci_checks_waiting_by_reason{reason="room"} 1' in text


def test_a_failed_aggregate_names_no_wait_of_a_check_still_queued(tmp_path: Path) -> None:
    """Review 1 of #2009: the aggregate names the wait of a queued check only while it is `pending`; once another
    check failed it is `failure` and says which check did not pass, without the reason a queued check waits for.
    Without `state == "pending"` in `Head.summary` the failure's description carries "no room ... since"."""
    control, link, github, clock, _logs = _controller(tmp_path)
    link.fits[8] = False  # `unit` (4 cores) starts, `lint` (8 cores) waits for room
    _tick(control)
    assert [body["check"]["name"] for body in link.ops("check")] == ["unit"]
    assert _statuses(github, "agent/lint")[-1] == (
        "pending",
        f"queued: no room for a 8-core CI VM on this device since {SINCE}",
    )
    link.finish("ck-000000000001", "failed", duration_ms=1000, summary=None)
    clock[0] += 10.0
    _tick(control, poll=False)
    head = control.heads[(REPO, 7)]
    assert [run.state for run in head.runs] == ["failed", "queued"]
    assert head.runs[1].waiting is not None  # `lint` still waits for room
    state, description = _statuses(github, "agent/ci")[-1]
    assert state == "failure"
    assert description.startswith("1 of 2 not passed: unit")
    assert "since" not in description
    assert "no room" not in description


def test_a_check_waiting_for_room_keeps_its_first_since(tmp_path: Path) -> None:
    """Review 1 of #2009: a check that keeps waiting names the time it began to wait, also when the reason is shown
    again after `poll_seconds` an hour later. Without the `wait_since is None` guard of `Controller._wait` every tick
    takes the wall clock anew and the status turns to "since 14:46 UTC"."""
    control, link, github, clock, _logs = _controller(tmp_path)
    link.fits[4] = link.fits[8] = False
    _tick(control)
    room = f"queued: {ROOM_4} since {SINCE}"
    assert _statuses(github, "agent/unit")[-1] == ("pending", room)
    control.wall = lambda: 1_000_000.0 + 3600.0  # an hour later
    clock[0] += control.config.poll_seconds + 1
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", room)
    assert control.heads[(REPO, 7)].runs[0].wait_since == 1_000_000.0


def test_a_check_the_runner_does_not_take_names_why(tmp_path: Path) -> None:
    """A `check` call that fails (`LinkDown`) or that the runner takes and never answers (`LinkTimeout`) leaves the
    check queued; its status names the runner, not a plain "queued", and it is started again under the same key."""
    control, link, github, _clock, logs = _hanging(tmp_path)
    asyncio.run(control.poll())
    link.fail["check"] = [LinkDown("x"), LinkDown("x")]
    _advance_within(control)
    assert [run.state for run in control.heads[(REPO, 7)].runs] == ["queued", "queued"]
    away = f"runner not reachable since {SINCE}"
    assert _statuses(github, "agent/unit")[-1] == ("pending", f"queued: {away}")
    assert _statuses(github, "agent/ci")[-1] == ("pending", f"0 of 2 running, 2 queued: {away}")

    control, link, github, _clock, logs = _hanging(tmp_path / "hung")
    asyncio.run(control.poll())
    link.hang["check"] = None
    _advance_within(control)
    assert "ci.link_timeout op=check wait_s=0.01" in logs
    assert [run.state for run in control.heads[(REPO, 7)].runs] == ["queued", "queued"]
    assert _statuses(github, "agent/unit")[-1] == (
        "pending",
        f"queued: runner did not answer check in time since {SINCE}",
    )
    assert control.metrics.link == {"check": 2}
    del link.hang["check"]
    _advance_within(control)
    keys = [body["key"] for body in link.ops("check")]
    assert keys[2:] == keys[:2]  # the same keys: a check the runner took meanwhile is joined
    assert _statuses(github, "agent/unit")[-1] == ("pending", "running")
