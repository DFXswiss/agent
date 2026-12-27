"""U-RUN-github (KOR-51, ADR-094 sections 4-6): review verdicts and security reports, the reviews and checks of a pull
request, and `github.merge` with the workgroup's formal criteria and separation of duties, through the operation
pipeline against the GitHub double. Without criteria only GitHub's own rules decide (E-11)."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_doubles.github.repos import CheckRun, CommitStatus, Review
from agent_runner.ci.definition import stamped, version_of
from agent_runner.github.executors import EXECUTORS as GITHUB_EXECUTORS
from agent_runner.github.merge import checks_state
from agent_runner.github.op_prechecks import PRECHECKS as GITHUB_PRECHECKS
from agent_runner.operations import records, results
from agent_runner.orgs.db import session as store_session
from agent_runner.reviews import gate_facts, store
from agent_runner.reviews.criteria import SEPARATE
from agent_runner.reviews.executors import EXECUTORS as REVIEW_EXECUTORS
from agent_runner.reviews.op_prechecks import PRECHECKS as REVIEW_PRECHECKS

from ..sessions.kit import WG
from . import run10_kit
from .conftest import REPO, seed
from .run10_kit import R10, hub_requested, refused, run10

REVIEW = {"name": "review", "operations": ["review.verdict", "github.list_reviews"], "reads": "all"}
SUMMARY = "The change is correct."
READER_OPS = ["github.list_reviews", "github.get_checks", "security.report"]


def repo(github: Any) -> Any:
    return github.double.world.repo("octo-org", "hello")


def feature(github: Any) -> str:
    return str(repo(github).refs["refs/heads/feature"])


def with_reviews(monkeypatch: Any) -> None:
    monkeypatch.setattr(run10_kit, "EXECUTORS", {**GITHUB_EXECUTORS, **REVIEW_EXECUTORS})
    monkeypatch.setattr(run10_kit, "PRECHECKS", {**GITHUB_PRECHECKS, **REVIEW_PRECHECKS})


async def profiles(r: R10, sessions: dict[str, Any]) -> None:
    async with store_session(r.ok.env.pool) as conn:
        await conn.execute(
            "INSERT INTO runner.profile_state (id, section, received_at) VALUES (1, %s, now())"
            " ON CONFLICT (id) DO UPDATE SET section = EXCLUDED.section",
            (Jsonb({"api": 1, "sessions": sessions, "workgroups": {WG: {}}}),),
        )


async def pushed(r: R10, op: records.Operation, sha: str) -> None:
    """Turn a succeeded operation of a session into its `github.push` of `sha` (what the session wrote)."""
    async with store_session(r.ok.env.pool) as conn:
        await conn.execute(
            "UPDATE runner.operation SET type = 'github.push', params = %s WHERE id = %s",
            (Jsonb({"repo": REPO, "branch": "feature", "commit_sha": sha}), op.id),
        )


def verdict(head: str, outcome: str = "passed") -> dict[str, Any]:
    return {"repo": REPO, "number": 1, "head_sha": head, "outcome": outcome, "summary": SUMMARY}


def merge(head: str) -> dict[str, Any]:
    return {"repo": REPO, "number": 1, "head_sha": head}


def test_list_reviews_names_the_task_s_verdicts_of_another_device(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    """Second live test of the coordinator mode (2026-12-21): two verdicts of head `bf04fbf` were recorded by review
    subagents on another device and `github.list_reviews` listed none. The task's verdicts of every device of its
    workgroup (`results.task_verdicts`) are listed beside this device's, each once, oldest first, with their session,
    profile and time; one of another pull request is not. A verdict that could not be read - one without a time, or
    the hub's answer incomplete - makes the answer `truncated` (Review 1 of #1947 on 429f29c: never a silent gap)."""
    with_reviews(monkeypatch)
    github = start_github()
    head = feature(github)
    reviewed = "0193f000-0000-7000-8000-00000000a001"
    plain = "0193f000-0000-7000-8000-00000000a004"
    other = "0193f000-0000-7000-8000-00000000a002"
    timeless = "0193f000-0000-7000-8000-00000000a003"
    base = {"repo": REPO.upper(), "number": 1, "head_sha": head.upper(), "outcome": "passed"}

    def attested(op: str, at: str, **changes: Any) -> results.AttestedResult:
        result = {"verdict_id": op, **base, "profile": "review", **changes}
        return results.AttestedResult(op, "review.verdict", result, "0193f000-0000-7000-8000-0000000000b1", at)

    remote = [
        attested(reviewed, "2026-01-01T00:00:00.000Z"),
        attested(plain, "2026-01-01T00:00:02.000Z", profile=None),
        attested(other, "2026-01-01T00:00:01.000Z", number=2),
    ]
    answer = [results.TaskVerdicts(remote, complete=True)]

    async def elsewhere(*_args: Any, **_kwargs: Any) -> results.TaskVerdicts:
        return answer[0]

    monkeypatch.setattr(results, "task_verdicts", elsewhere)

    async def body(r: R10) -> None:
        reviewer, reader = await r.session(1), await r.session(2)
        await profiles(r, {reviewer: REVIEW})
        op = await r.run(reviewer, "review.verdict", verdict(head, "rejected"))
        assert op.state == "succeeded", op.answer
        listed = await r.run(reader, "github.list_reviews", {"repo": REPO, "number": 1})
        assert listed.result is not None, listed.answer
        session = remote[0].session_id
        assert listed.result["verdicts"][:2] == [
            {
                "verdict_id": reviewed,
                "session_id": session,
                "profile": "review",
                "outcome": "passed",
                "head_sha": head,
                "created_at": "2026-01-01T00:00:00.000Z",
            },
            {
                "verdict_id": plain,
                "session_id": session,
                "profile": None,
                "outcome": "passed",
                "head_sha": head,
                "created_at": "2026-01-01T00:00:02.000Z",
            },
        ]
        assert [item["verdict_id"] for item in listed.result["verdicts"]] == [reviewed, plain, op.id]  # oldest first
        assert listed.result["truncated"] is False

        # the hub names this device's verdict too: listed once; a verdict without a time is not listed: truncated
        answer[0] = results.TaskVerdicts(
            [attested(op.id, "2026-01-01T00:00:00.000Z"), attested(timeless, "")], complete=True
        )
        listed = await r.run(reader, "github.list_reviews", {"repo": REPO, "number": 1}, key="again")
        assert listed.result is not None, listed.answer
        assert [item["verdict_id"] for item in listed.result["verdicts"]] == [op.id]
        assert listed.result["truncated"] is True

        answer[0] = results.TaskVerdicts([], complete=False)  # the hub could not be read: this device's, truncated
        listed = await r.run(reader, "github.list_reviews", {"repo": REPO, "number": 1}, key="unread")
        assert listed.result is not None, listed.answer
        assert [item["verdict_id"] for item in listed.result["verdicts"]] == [op.id]
        assert listed.result["truncated"] is True

    run10(store_dsn, github, tmp_path, body)


def test_verdicts_reviews_and_checks(store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: Any) -> None:
    with_reviews(monkeypatch)
    github = start_github()
    head = feature(github)
    hello = repo(github)
    hello.reviews.append(Review(901, 1, "other-user", "APPROVED", head, "Fine.", 1_800_000_000))
    hello.check_runs.append(CheckRun(902, "ci", head, "completed", "success"))
    hello.statuses.append(CommitStatus(903, head, "lint", "pending"))

    async def body(r: R10) -> None:
        reviewer, reader = await r.session(1), await r.session(2)
        await profiles(r, {reviewer: REVIEW})
        evidence = [{"kind": "note", "ref": "read the diff"}, {"kind": "test_run", "ref": "tr-0123456789ab"}]
        op = await r.run(reviewer, "review.verdict", {**verdict(head), "evidence": evidence})
        assert op.state == "succeeded", op.answer
        assert op.result == {
            "verdict_id": op.id,
            "repo": REPO,
            "number": 1,
            "head_sha": head,
            "outcome": "passed",
            "profile": "review",
        }
        listed = await r.run(reader, "github.list_reviews", {"repo": REPO, "number": 1})
        assert listed.result is not None, listed.answer
        assert listed.result["head_sha"] == head
        assert [(item["author"], item["state"]) for item in listed.result["reviews"]] == [("other-user", "APPROVED")]
        assert [(item["verdict_id"], item["profile"]) for item in listed.result["verdicts"]] == [(op.id, "review")]
        await profiles(
            r, {reviewer: REVIEW, reader: {**REVIEW, "name": "own", "reads": "task", "operations": READER_OPS}}
        )
        listed = await r.run(reader, "github.list_reviews", {"repo": REPO, "number": 1})
        assert listed.result is not None, listed.answer
        assert len(listed.result["verdicts"]) == 1  # the same task
        checks = await r.run(reader, "github.get_checks", {"repo": REPO, "ref": "feature"})
        assert checks.result is not None
        assert (checks.result["sha"], checks.result["state"]) == (head, "pending")
        report = await r.run(reader, "security.report", {**REPORT, "run_id": "tr-0123456789ab"})
        assert refused(report) == "not_found"
        report = await r.run(reader, "security.report", REPORT)
        assert report.result is not None
        assert report.result["report_id"] == report.id
        async with store_session(r.ok.env.pool) as conn:
            await conn.execute(
                "UPDATE runner.operation SET type = 'test.run', result = %s WHERE id = %s",
                (Jsonb({"run_id": "tr-0123456789ab"}), checks.id),
            )
        scanned = await r.run(reader, "security.report", {**REPORT, "run_id": "tr-0123456789ab"}, key="scan")
        assert scanned.state == "succeeded", scanned.answer

    run10(store_dsn, github, tmp_path, body)


REPORT = {
    "repo": REPO,
    "ref": "feature",
    "tool": "semgrep",
    "passed": True,
    "findings": {"critical": 0, "high": 0, "medium": 1, "low": 0, "info": 0},
}


def test_without_criteria_github_decides(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github()
    head = feature(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        outdated = await r.run(sid, "github.merge", merge("0" * 40))
        assert refused(outdated) == "merge_outdated"
        op = await r.run(sid, "github.merge", {**merge(head), "method": "squash"})
        # ADR-1905: the hub's merge request of exactly the head; the device merges nothing itself
        hub_requested(r, op, head)
        assert repo(github).pulls[1].state == "open"
        assert not [path for path in github.paths() if path.startswith("PUT ") and path.endswith("/merge")]
        repo(github).pulls[1].state = "closed"  # the hub's executor merged it meanwhile
        again = await r.run(sid, "github.merge", merge(head), key="again")
        assert refused(again) == "merge_unsupported"

    run10(store_dsn, github, tmp_path, body)


BASE_CHECKS = json.dumps(
    {
        "checks": [
            {"name": "unit", "kind": "light", "command": "pytest", "cpus": 4},
            {"name": "lint", "kind": "light", "command": "ruff", "cpus": 4},
        ]
    }
)
"""Two light checks: the gate requires both on every head (ADR-889)."""
MIXED_CHECKS = json.dumps(
    {
        "checks": [
            {"name": "lint", "kind": "light", "command": "ruff", "cpus": 4},
            {"name": "suite", "kind": "heavy", "command": "pytest", "cpus": 4},
        ]
    }
)
"""A light and a heavy check: the gate requires the heavy one only when it ran for the head (ADR-889)."""


def with_base_checks(definition: str | None) -> dict[str, Any]:
    """The seeded world with `.agent/ci.json` on `main`, the base of pull request #1 (None: without the file); the
    branch `feature` holds a file of its own that names no check, which the gate must not read."""
    world = seed()
    branches = world["repositories"][0]["branches"]
    if definition is not None:
        branches[0]["commits"].append({"message": "Checks.", "files": {".agent/ci.json": definition}})
    noop = {"name": "noop", "command": "true", "cpus": 4}
    branches[1]["commits"][0]["files"][".agent/ci.json"] = json.dumps({"checks": [noop]})
    return world


APP = "agent-ci-test"
BOT = f"{APP}[bot]"
VERSION = version_of(BASE_CHECKS.encode())


async def gated_on(r: R10, tmp_path: Path, app: str | None = APP, criteria: dict[str, Any] | None = None) -> str:
    if criteria is None:
        await r.ok.settings([REPO], protected=[])
    else:
        await r.ok.settings([REPO], protected=[], merge_criteria=criteria)
    home = tmp_path / "home"
    r.ok.env.context.config.home = home  # the harness's daemon configuration has no home of its own
    (home / "ci").mkdir(parents=True, exist_ok=True)
    area: dict[str, Any] = {"socket": "/run/agent-ci/ci.sock", "gid": 0, "merge_gate": [REPO.upper()]}
    (home / "ci" / "area.json").write_text(json.dumps(area), encoding="utf-8")
    # the running CI area with the app its controller named (`ci.tasks.AREA_ATTRIBUTE`), or one it named none to
    r.ok.env.context.ci_area = SimpleNamespace(app_login=None if app is None else f"{app}[bot]")
    return await r.session()


def message(op: records.Operation) -> str:
    return str(op.answer["error"]["message"])  # type: ignore[index]


def test_the_merge_gate_of_agent_ci_needs_the_checks_of_the_base_green_per_repository(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Spec 16 section 18.1 step 7: off by default (one review is enough, green checks are not required); switched on
    per repository in `<HOME>/ci/area.json`, `github.merge` then needs the checks of the head `success` and, for every
    check `.agent/ci.json` on the base branch defines, the newest status of the app "DFX Agent" on `agent/<name>`
    `success` under the digest of that file. Other contexts, statuses another account posts on a required context and a
    `success` of an earlier definition do not count."""
    github = start_github(world=with_base_checks(BASE_CHECKS))
    head = feature(github)
    statuses = repo(github).statuses

    def post(context: str, state: str, creator: str = BOT, version: str = VERSION) -> None:
        statuses.append(CommitStatus(900 + len(statuses), head, context, state, creator, stamped(version, "x")))

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        gated = await r.run(sid, "github.merge", merge(head))
        assert refused(gated) == "rights_denied"
        assert "green checks of agent CI" in message(gated)
        assert "they are none" in message(gated)
        post("agent/migrations", "success")
        post("agent/noop", "success")  # a check only the head defines
        other = await r.run(sid, "github.merge", merge(head), key="other")
        assert refused(other) == "rights_denied"
        assert "they are missing agent/lint, agent/unit" in message(other)
        post("agent/unit", "success")
        post("agent/lint", "pending")
        waiting = await r.run(sid, "github.merge", merge(head), key="waiting")
        assert refused(waiting) == "rights_denied"
        assert "they are pending" in message(waiting)
        post("agent/lint", "failure")
        post("agent/lint", "success", creator="octo-user")  # newer, of another account
        foreign = await r.run(sid, "github.merge", merge(head), key="foreign")
        assert refused(foreign) == "rights_denied"
        assert "they are failure" in message(foreign)  # the app's own red status decides (Review 2 of #895)
        post("agent/lint", "success", version=version_of(b"{}"))  # of an earlier definition of the base
        earlier = await r.run(sid, "github.merge", merge(head), key="earlier")
        assert refused(earlier) == "rights_denied"
        assert "they are missing agent/lint" in message(earlier)
        post("agent/lint", "success")
        op = await r.run(sid, "github.merge", merge(head), key="green")
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


def test_the_merge_gate_leaves_out_what_an_earlier_definition_of_the_base_left_on_the_head(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Spec 16 section 18.1 steps 3 and 7: a check the base no longer defines and an `agent/ci` error of a file the base
    has fixed stay on the head until its next head; the gate does not count them. A status without a digest, or of
    another account, still counts; a required check whose newest status belongs to an earlier definition, or is a
    `success` of the app without a digest, is missing."""
    github = start_github(world=with_base_checks(BASE_CHECKS))
    head = feature(github)
    statuses = repo(github).statuses
    earlier = version_of(b'{"checks": []}')

    def post(context: str, state: str, creator: str | None = BOT, version: str | None = VERSION) -> None:
        text = "x" if version is None else stamped(version, "x")
        statuses.append(CommitStatus(900 + len(statuses), head, context, state, creator, text))

    post("agent/unit", "success")
    post("agent/lint", "success")
    post("agent/dropped", "error", version=earlier)
    post("agent/ci", "error", version=earlier)
    post("agent/migrations", "failure", version=None)

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        unstamped = await r.run(sid, "github.merge", merge(head))
        assert refused(unstamped) == "rights_denied"
        assert "they are failure" in message(unstamped)
        post("agent/migrations", "success", version=None)
        post("agent/extra", "failure", creator="octo-user", version=earlier)
        foreign = await r.run(sid, "github.merge", merge(head), key="foreign")
        assert "they are failure" in message(foreign)
        post("agent/extra", "error", creator=None, version=earlier)  # a deleted account
        deleted = await r.run(sid, "github.merge", merge(head), key="deleted")
        assert "they are failure" in message(deleted)
        post("agent/extra", "error", version=earlier)
        post("agent/lint", "failure", version=earlier)
        required = await r.run(sid, "github.merge", merge(head), key="required")
        assert refused(required) == "rights_denied"
        assert "they are missing agent/lint" in message(required)
        post("agent/lint", "success", version=None)  # a status of the app written without a digest
        plain = await r.run(sid, "github.merge", merge(head), key="plain")
        assert refused(plain) == "rights_denied"
        assert "they are missing agent/lint" in message(plain)
        post("agent/lint", "success")
        op = await r.run(sid, "github.merge", merge(head), key="green")
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


def test_the_merge_gate_takes_the_aggregate_of_the_current_definition_for_every_check(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Spec 16 section 18.1 steps 6 and 7: a repository whose setting `statuses` is `aggregate` gets no `agent/<name>`;
    the app's `agent/ci` `success` under the digest of the base's file stands for every check of that file. One of an
    earlier definition, of another account or without a digest does not."""
    github = start_github(world=with_base_checks(BASE_CHECKS))
    head = feature(github)
    statuses = repo(github).statuses

    def post(state: str, creator: str = BOT, version: str | None = VERSION) -> None:
        text = "x" if version is None else stamped(version, "x")
        statuses.append(CommitStatus(900 + len(statuses), head, "agent/ci", state, creator, text))

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        post("success", version=version_of(b'{"checks": []}'))  # of an earlier definition of the base
        earlier = await r.run(sid, "github.merge", merge(head))
        assert refused(earlier) == "rights_denied"
        assert "they are none" in message(earlier)  # left out of the state, and it counts for no check
        post("success", version=None)  # of the app, without a digest
        plain = await r.run(sid, "github.merge", merge(head), key="plain")
        assert "they are missing agent/lint, agent/unit" in message(plain)
        post("success", creator="octo-user")  # newer, of another account
        foreign = await r.run(sid, "github.merge", merge(head), key="foreign")
        assert "they are missing agent/lint, agent/unit" in message(foreign)
        post("pending")
        post("success", creator="octo-user")
        waiting = await r.run(sid, "github.merge", merge(head), key="waiting")
        assert "they are pending" in message(waiting)  # the app's own `pending`; another account's success counts not
        post("success")
        op = await r.run(sid, "github.merge", merge(head), key="green")
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


def test_the_criterion_of_green_checks_reads_the_state_of_the_merge_gate(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-094 section 5 with spec 16 section 18.1 step 7: in a gated repository the workgroup's criterion
    `checks_green` counts the checks as the gate does - what an earlier definition of the base left on the head blocks
    no merge, a failure of the current definition or of another account still does."""
    github = start_github(world=with_base_checks(BASE_CHECKS))
    head = feature(github)
    statuses = repo(github).statuses

    def post(context: str, state: str, creator: str = BOT, version: str = VERSION) -> None:
        statuses.append(CommitStatus(900 + len(statuses), head, context, state, creator, stamped(version, "x")))

    post("agent/unit", "success")
    post("agent/lint", "success")
    post("agent/ci", "error", version=version_of(b'{"checks": []}'))
    post("agent/extra", "failure", creator="octo-user")

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path, criteria={"checks_green": True})
        foreign = await r.run(sid, "github.merge", merge(head))
        assert refused(foreign) == "rights_denied"
        assert "Every check of this head must have succeeded; the checks are failure" in message(foreign)
        post("agent/extra", "success", creator="octo-user")
        op = await r.run(sid, "github.merge", merge(head), key="green")
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


def test_the_merge_gate_refuses_while_the_controller_named_no_app(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """While the CI controller has named no app to the running area (or no area runs), no status can be told apart from
    one any account posted: nothing merges."""
    github = start_github(world=with_base_checks(BASE_CHECKS))
    head = feature(github)
    for number, context in enumerate(("agent/unit", "agent/lint")):
        repo(github).statuses.append(CommitStatus(904 + number, head, context, "success", BOT, stamped(VERSION, "x")))

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path, app=None)
        gated = await r.run(sid, "github.merge", merge(head))
        assert refused(gated) == "rights_denied"
        assert "has not named the app" in message(gated)
        r.ok.env.context.ci_area = None  # the area does not run
        stopped = await r.run(sid, "github.merge", merge(head), key="stopped")
        assert "has not named the app" in message(stopped)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize(
    "case",
    [
        ((), True, ""),  # the heavy suite did not run: no missing check
        ((("failure", BOT),), False, "they are failure"),  # it ran and failed: it counts
        ((("pending", BOT),), False, "they are pending"),  # it runs: wait for it
        ((("success", BOT),), True, ""),
        # it ran and failed; a newer success of another account does not make it green
        # (Review 2 of #895: the app's own red status decides the state of its context)
        ((("failure", BOT), ("success", "octo-user")), False, "they are failure"),
    ],
    ids=["not-run", "failed", "running", "passed", "foreign-success"],
)
def test_the_merge_gate_requires_a_heavy_check_only_when_it_ran(
    store_dsn: str, start_github: Any, tmp_path: Path, case: tuple[tuple[tuple[str, str], ...], bool, str]
) -> None:
    """ADR-889: the gate requires every light check of the base's definition; a heavy check that did not run for the
    head (no status of the app under the base's digest) is no missing check, one that ran counts - also when it
    failed."""
    heavy, merged, said = case
    github = start_github(world=with_base_checks(MIXED_CHECKS))
    head = feature(github)
    version = version_of(MIXED_CHECKS.encode())
    statuses = repo(github).statuses
    statuses.append(CommitStatus(900, head, "agent/lint", "success", BOT, stamped(version, "x")))
    for number, (state, creator) in enumerate(heavy):
        statuses.append(CommitStatus(901 + number, head, "agent/suite", state, creator, stamped(version, "x")))

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        op = await r.run(sid, "github.merge", merge(head))
        if merged:
            assert op.state == "succeeded", op.answer
        else:
            assert refused(op) == "rights_denied"
            assert said in message(op)

    run10(store_dsn, github, tmp_path, body)


def test_a_green_aggregate_does_not_hide_a_failed_heavy_check(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-889: a restarted CI controller that lost the manual command posts `agent/ci` `success` for the light checks
    alone under the same digest; the heavy check's own red `agent/suite` from before the restart still blocks."""
    github = start_github(world=with_base_checks(MIXED_CHECKS))
    head = feature(github)
    version = version_of(MIXED_CHECKS.encode())
    statuses = repo(github).statuses
    statuses.append(CommitStatus(900, head, "agent/suite", "failure", BOT, stamped(version, "failed")))
    statuses.append(CommitStatus(901, head, "agent/lint", "success", BOT, stamped(version, "passed")))
    statuses.append(CommitStatus(902, head, "agent/ci", "success", BOT, stamped(version, "1 of 1 passed")))

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        op = await r.run(sid, "github.merge", merge(head))
        assert refused(op) == "rights_denied"
        assert "they are failure" in message(op)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


def test_a_changed_definition_does_not_hide_a_failed_heavy_check(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Review 2 of #889, finding 2.1: a heavy check that failed on the head keeps blocking after the base changed its
    `.agent/ci.json` - the red status of the earlier digest counts until the check passes under the current one, also
    behind a later cancel (`error`) of that definition."""
    github = start_github(world=with_base_checks(MIXED_CHECKS))
    head = feature(github)
    version = version_of(MIXED_CHECKS.encode())
    before = version_of(b'{"checks": [{"name": "suite", "command": "pytest -x", "cpus": 4}]}')
    statuses = repo(github).statuses

    def post(context: str, state: str, digest: str) -> None:
        statuses.append(CommitStatus(900 + len(statuses), head, context, state, BOT, stamped(digest, "x")))

    post("agent/suite", "failure", before)
    post("agent/lint", "success", version)
    post("agent/ci", "success", version)

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        red = await r.run(sid, "github.merge", merge(head))
        assert refused(red) == "rights_denied"
        assert "they are failure" in message(red)
        # a later cancel of the earlier definition is no result and does not hide the failure (Review 2 of #895,
        # finding 3); a cancel alone blocks nothing (see the test of cancelled check runs below)
        post("agent/suite", "error", before)
        cancelled = await r.run(sid, "github.merge", merge(head), key="cancelled")
        assert refused(cancelled) == "rights_denied"
        assert "they are failure" in message(cancelled)
        post("agent/suite", "success", version)  # run again and passed under the current definition
        green = await r.run(sid, "github.merge", merge(head), key="green")
        assert green.state == "succeeded", green.answer

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("foreign", [False, True], ids=["app-only", "with-foreign-success"])
def test_a_cancel_of_an_earlier_definition_blocks_nothing_also_behind_a_foreign_status(
    store_dsn: str, start_github: Any, tmp_path: Path, foreign: bool
) -> None:
    """Review 1 of #900: the app's `agent/suite` is an `error` (a cancel) of an earlier definition and the head's light
    checks are green under the current one; a later status of another account on `agent/suite` does not make the app's
    cancel count as a failure (`earlier_of` takes the app's own newest status): the merge goes through either way."""
    github = start_github(world=with_base_checks(MIXED_CHECKS))
    head = feature(github)
    version = version_of(MIXED_CHECKS.encode())
    before = version_of(b'{"checks": [{"name": "suite", "command": "pytest -x", "cpus": 4}]}')
    statuses = repo(github).statuses
    statuses.append(CommitStatus(900, head, "agent/suite", "error", BOT, stamped(before, "cancelled (superseded)")))
    statuses.append(CommitStatus(901, head, "agent/lint", "success", BOT, stamped(version, "passed")))
    statuses.append(CommitStatus(902, head, "agent/ci", "success", BOT, stamped(version, "1 of 1 passed")))
    if foreign:
        statuses.append(CommitStatus(903, head, "agent/suite", "success", "octo-user", stamped(version, "passed")))

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        op = await r.run(sid, "github.merge", merge(head))
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("mode", ["statuses", "check-runs"])
@pytest.mark.parametrize(
    "text",
    [
        "cancelled (closed)",
        "cancelled (stopped)",
        "error (runner_restarted)",
        "superseded by a changed .agent/ci.json on the base",
    ],
)
def test_a_failure_of_an_earlier_definition_keeps_blocking_behind_a_later_cancel_in_both_modes(
    store_dsn: str, start_github: Any, tmp_path: Path, mode: str, text: str
) -> None:
    """Review 2 of #900, D1: `agent/suite` failed under an earlier definition, was judged again and ended without a
    result (`error`, completed `cancelled` as a check run). In statuses mode and in check-run mode alike the failure
    keeps blocking: the gate reads every check run (`filter=all`), not only GitHub's newest per name, and the newest
    result decides. Passing again under the current definition clears it."""
    from agent_runner.ci.github import run_phase  # noqa: PLC0415

    github = start_github(world=with_base_checks(MIXED_CHECKS))
    head = feature(github)
    version = version_of(MIXED_CHECKS.encode())
    before = version_of(b'{"checks": [{"name": "suite", "command": "pytest -x", "cpus": 4}]}')
    statuses, runs = repo(github).statuses, repo(github).check_runs

    def post(context: str, state: str, digest: str, description: str = "x") -> None:
        if mode == "statuses":
            statuses.append(CommitStatus(900 + len(statuses), head, context, state, BOT, stamped(digest, description)))
            return
        phase, conclusion = run_phase(state, stamped(digest, description))
        runs.append(CheckRun(900 + len(runs), context, head, phase, conclusion, app=APP, external_id=digest))

    post("agent/suite", "failure", before, "failed in 2m05s")
    post("agent/suite", "error", before, text)
    post("agent/lint", "success", version)
    post("agent/ci", "success", version)

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        red = await r.run(sid, "github.merge", merge(head))
        assert refused(red) == "rights_denied", red.answer
        # green again: the state of the head's checks reads GitHub's default list (`filter=latest`, the newest run per
        # name, as the double reproduces it), the history of the app's runs every run (`filter=all`)
        post("agent/suite", "success", version)
        green = await r.run(sid, "github.merge", merge(head), key="green")
        assert green.state == "succeeded", green.answer

    run10(store_dsn, github, tmp_path, body)
    listed = [line for line in github.journal() if f"/commits/{head}/check-runs" in line]
    assert any("filter=all" in line for line in listed)
    assert any("filter=" not in line for line in listed)


def test_another_accounts_status_neither_greens_nor_reds_agent_ci(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Review 2 of #900: on agent CI's contexts only the app's own statuses count (`own_states`) - another account's
    newer `failure` on `agent/suite` or `agent/ci` does not turn the app's green checks red, as its `success` does not
    turn a red one green (`test_a_foreign_success_does_not_hide_a_failed_heavy_check_behind_a_green_aggregate`)."""
    github = start_github(world=with_base_checks(MIXED_CHECKS))
    head = feature(github)
    version = version_of(MIXED_CHECKS.encode())
    statuses = repo(github).statuses
    for number, context in enumerate(("agent/suite", "agent/lint", "agent/ci")):
        statuses.append(CommitStatus(900 + number, head, context, "success", BOT, stamped(version, "passed")))
    statuses.append(CommitStatus(910, head, "agent/suite", "failure", "octo-user", stamped(version, "failed")))
    statuses.append(CommitStatus(911, head, "agent/ci", "error", "octo-user", stamped(version, "broken")))

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        op = await r.run(sid, "github.merge", merge(head))
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


def test_a_foreign_success_does_not_hide_a_failed_heavy_check_behind_a_green_aggregate(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Review 2 of #895, observation 1: the app's `agent/ci` is green for the light checks after a restart, its own
    `agent/suite` failed, and another account posts a newer `success` on `agent/suite`: the gate counts only the app's
    statuses on agent CI's contexts and refuses."""
    github = start_github(world=with_base_checks(MIXED_CHECKS))
    head = feature(github)
    version = version_of(MIXED_CHECKS.encode())
    statuses = repo(github).statuses
    statuses.append(CommitStatus(900, head, "agent/suite", "failure", BOT, stamped(version, "failed")))
    statuses.append(CommitStatus(901, head, "agent/lint", "success", BOT, stamped(version, "passed")))
    statuses.append(CommitStatus(902, head, "agent/ci", "success", BOT, stamped(version, "1 of 1 passed")))
    statuses.append(CommitStatus(903, head, "agent/suite", "success", "octo-user", stamped(version, "passed")))

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        op = await r.run(sid, "github.merge", merge(head))
        assert refused(op) == "rights_denied"
        assert "they are failure" in message(op)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


class _Runs:
    """`GitHubClient.items` of a commit's check runs."""

    def __init__(self, runs: list[dict[str, Any]]) -> None:
        self.runs = runs

    async def items(self, path: str, **_options: Any) -> list[dict[str, Any]]:
        return self.runs


@pytest.mark.parametrize(
    ("conclusion", "state", "blocks"),
    [
        ("cancelled", "error", False),
        ("failure", "failure", True),
        ("timed_out", "failure", True),
        ("success", "success", False),
    ],
)
def test_a_cancelled_check_run_of_an_earlier_definition_is_no_failure(
    conclusion: str, state: str, blocks: bool
) -> None:
    """Review 2 of #895, finding 2: with check-run reporting a cancelled heavy check of an earlier definition is `error`
    (no result) and does not block; one that failed or timed out does."""
    from agent_runner.github.merge import app_runs_of, failed_earlier  # noqa: PLC0415

    before = version_of(b'{"checks": [{"name": "suite", "command": "pytest -x", "cpus": 4}]}')
    run = {"name": "agent/suite", "status": "completed", "conclusion": conclusion, "app": {"slug": APP}}
    found = asyncio.run(app_runs_of(_Runs([{**run, "external_id": before}]), REPO, "a" * 40))  # type: ignore[arg-type]
    assert [status.state for status in found] == [state]
    assert (failed_earlier(found, BOT, VERSION) == {"agent/suite"}) is blocks
    pending = asyncio.run(app_runs_of(_Runs([{**run, "status": "in_progress"}]), REPO, "a" * 40))  # type: ignore[arg-type]
    assert [status.state for status in pending] == ["pending"]


@pytest.mark.parametrize(
    ("state", "text", "failed"),
    [
        ("error", "cancelled (closed)", False),
        ("error", "cancelled (stopped)", False),
        ("error", "stopped: the head is no longer checked", False),
        ("error", "error (runner_restarted)", False),
        ("error", "superseded by a newer head", False),
        ("failure", "failed in 2m05s", True),
        ("failure", "timed out after 30m00s", True),
    ],
)
def test_statuses_and_check_runs_count_an_earlier_result_alike(state: str, text: str, failed: bool) -> None:
    """Review 1 pass 2 of #900: the same final status of an earlier definition counts the same in statuses mode and in
    check-run mode (`run_phase` -> `app_runs_of`): every `error` is no result (`cancelled`), only a check that failed
    or timed out blocks (`failed_earlier`)."""
    from agent_runner.ci.github import run_phase  # noqa: PLC0415
    from agent_runner.github.merge import Status, app_runs_of, failed_earlier  # noqa: PLC0415

    before = version_of(b'{"checks": [{"name": "suite", "command": "pytest -x", "cpus": 4}]}')
    description = stamped(before, text)
    status = Status("agent/suite", state, description, BOT)
    phase, conclusion = run_phase(state, description)
    run = {
        "name": "agent/suite",
        "status": phase,
        "conclusion": conclusion,
        "app": {"slug": APP},
        "external_id": before,
    }
    found = asyncio.run(app_runs_of(_Runs([run]), REPO, "a" * 40))  # type: ignore[arg-type]
    assert conclusion == ("failure" if failed else "cancelled")
    expected = {"agent/suite"} if failed else set()
    assert failed_earlier((status,), BOT, VERSION) == expected
    assert failed_earlier(found, BOT, VERSION) == expected


def test_the_apps_check_runs_count_newest_first_whatever_githubs_order() -> None:
    """Review 2 of #900: with `filter=all` GitHub lists every run of a name; the gate orders them by ID, newest first,
    so a failure of an earlier definition that passed again under the current one is cleared, in any listed order."""
    from agent_runner.github.merge import app_runs_of, failed_earlier, green_of  # noqa: PLC0415

    before = version_of(b'{"checks": [{"name": "suite", "command": "pytest -x", "cpus": 4}]}')
    base = {"name": "agent/suite", "status": "completed", "app": {"slug": APP}}
    failed = {**base, "id": 1, "conclusion": "failure", "external_id": before}
    passed = {**base, "id": 2, "conclusion": "success", "external_id": VERSION}
    for listed in ([failed, passed], [passed, failed]):
        found = asyncio.run(app_runs_of(_Runs(listed), REPO, "a" * 40))  # type: ignore[arg-type]
        assert [status.state for status in found] == ["success", "failure"]
        assert failed_earlier(found, BOT, VERSION) == frozenset()
        assert green_of(found, BOT, VERSION) == {"agent/suite"}


def test_a_later_pending_or_error_of_an_earlier_definition_does_not_hide_its_failure() -> None:
    """Review 2 of #895, finding 3: the newest result (`success` or `failure`) decides; a later `pending` or `error` of
    the same earlier digest is no result. A later success under the current digest clears it."""
    from agent_runner.github.merge import Status, failed_earlier  # noqa: PLC0415

    before = version_of(b'{"checks": [{"name": "suite", "command": "pytest -x", "cpus": 4}]}')
    failed = Status("agent/suite", "failure", stamped(before, "failed"), BOT)
    for later in ("pending", "error"):
        newer = Status("agent/suite", later, stamped(before, later), BOT)
        assert failed_earlier((newer, failed), BOT, VERSION) == {"agent/suite"}  # newest first
    passed = Status("agent/suite", "success", stamped(VERSION, "passed"), BOT)
    assert failed_earlier((passed, failed), BOT, VERSION) == frozenset()
    foreign = Status("agent/suite", "success", stamped(before, "passed"), "octo-user")
    assert failed_earlier((foreign, failed), BOT, VERSION) == {"agent/suite"}


def test_a_failed_heavy_check_of_an_earlier_definition_passes_once_it_runs_again(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=with_base_checks(MIXED_CHECKS))
    head = feature(github)
    version = version_of(MIXED_CHECKS.encode())
    before = version_of(b'{"checks": [{"name": "suite", "command": "pytest -x", "cpus": 4}]}')
    statuses = repo(github).statuses
    for state, digest in (("failure", before), ("success", version)):
        statuses.append(CommitStatus(900 + len(statuses), head, "agent/suite", state, BOT, stamped(digest, "x")))
    statuses.append(CommitStatus(990, head, "agent/lint", "success", BOT, stamped(version, "x")))

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        op = await r.run(sid, "github.merge", merge(head))
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


def test_the_merge_gate_without_a_light_check_and_without_a_run_merges(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-889: a base whose checks are all heavy (a definition without `kind`) requires nothing while none ran - the
    head carries no check at all; one that ran is required."""
    definition = json.dumps({"checks": [{"name": "suite", "command": "pytest", "cpus": 4}]})
    github = start_github(world=with_base_checks(definition))
    head = feature(github)

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        op = await r.run(sid, "github.merge", merge(head))
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("definition", [None, json.dumps({"checks": []})], ids=["missing", "invalid"])
def test_the_merge_gate_refuses_a_base_that_defines_no_checks(
    store_dsn: str, start_github: Any, tmp_path: Path, definition: str | None
) -> None:
    """A gated repository whose base branch has no valid `.agent/ci.json` merges nothing, whatever statuses the head
    carries."""
    github = start_github(world=with_base_checks(definition))
    head = feature(github)
    repo(github).statuses.append(CommitStatus(904, head, "agent/migrations", "success", BOT))
    repo(github).statuses.append(CommitStatus(905, head, "agent/noop", "success", BOT))

    async def body(r: R10) -> None:
        sid = await gated_on(r, tmp_path)
        gated = await r.run(sid, "github.merge", merge(head))
        assert refused(gated) == "rights_denied"
        assert "its base branch defines none" in message(gated)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


def test_criteria_and_separate_duties(store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: Any) -> None:
    with_reviews(monkeypatch)
    github = start_github()
    head = feature(github)
    criteria = {"passed_verdicts": 1, "verdict_profile": "review", "checks_green": True, "github_approvals": 1}

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[], separate_duties=True, merge_criteria=criteria)
        writer, reviewer, merger = await r.session(1), await r.session(2), await r.session(3)
        await profiles(r, {reviewer: REVIEW})
        wrote = await r.run(writer, "github.get_checks", {"repo": REPO, "ref": "feature"})
        await pushed(r, wrote, head)
        own = await r.run(writer, "review.verdict", verdict(head))
        assert refused(own) == "rights_denied"
        assert "separate duties" in own.answer["error"]["message"]  # type: ignore[index]
        mine = await r.run(writer, "github.merge", merge(head))
        assert refused(mine) == "rights_denied"
        missing = await r.run(merger, "github.merge", merge(head))
        assert refused(missing) == "rights_denied"
        assert "1 passed verdict(s)" in missing.answer["error"]["message"]  # type: ignore[index]
        assert (await r.run(reviewer, "review.verdict", verdict(head))).state == "succeeded"
        waiting = await r.run(merger, "github.merge", merge(head), key="checks")
        assert "checks are none" in waiting.answer["error"]["message"]  # type: ignore[index]
        repo(github).check_runs.append(CheckRun(902, "ci", head, "completed", "success"))
        approvals = await r.run(merger, "github.merge", merge(head), key="approvals")
        assert "approving GitHub review" in approvals.answer["error"]["message"]  # type: ignore[index]
        repo(github).reviews.append(Review(901, 1, "other-user", "APPROVED", head, "", 1_800_000_000))
        op = await r.run(merger, "github.merge", merge(head), key="ok")
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


FORK = "octo-user/hello-mine"
FORK_TOKEN = "ghp_double-fork"  # not a secret: the double only compares it


def fork_world() -> dict[str, Any]:
    """The RUN-10 world plus the fork `octo-user/hello-mine`; `octo-user` writes both repositories with a classic
    token (a test value)."""
    data = copy.deepcopy(run10_kit.world())
    data["users"][0]["tokens"].append({"token": FORK_TOKEN, "kind": "classic", "scopes": ["repo"]})
    data["repositories"].append({"full_name": FORK, "fork_of": REPO})
    return data


async def fork_pull(r: R10, github: Any, writer: str) -> tuple[Any, str]:
    """Two commits and pushes of `writer` on the branch `work` of the fork, the pull request of that branch to the
    upstream's `main`, and one more upstream commit on `main`; the pull request and the last pushed commit."""
    made = await r.run(writer, "github.create_branch", {"repo": FORK, "branch": "work", "from": "main"})
    assert made.state == "succeeded", made.answer
    checkout = await r.run(writer, "github.checkout", {"repo": FORK, "ref": "work"})
    assert checkout.state == "succeeded", checkout.answer
    root = r.guest.work(writer) / "repos" / "octo-user" / "hello-mine"
    sha = ""
    for step in ("one", "two"):
        (root / f"{step}.txt").write_text(f"{step}\n")
        commit = await r.run(writer, "github.commit", {"repo": FORK, "branch": "work", "message": f"{step}."})
        assert commit.result is not None, commit.answer
        sha = commit.result["commit_sha"]
        push = await r.run(writer, "github.push", {"repo": FORK, "branch": "work", "commit_sha": sha})
        assert push.state == "succeeded", push.answer
    world = github.double.world
    upstream = repo(github)
    pull = world.add_pull(upstream, title="Work", body=None, head="work", base="main", draft=False, user="octo-user")
    pull.source = world.repo("octo-user", "hello-mine")
    world.add_commit({"repo": REPO, "branch": "main", "commit": {"message": "Upstream.", "files": {"up.txt": "1\n"}}})
    return pull, sha


def test_the_commits_a_rebase_wrote_belong_to_its_session(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    """ADR-094 section 6: with separate duties the commits a session's `github.rebase` wrote are its own commits, like
    those of `github.commit` and `github.push`: it may neither give a verdict on the rebased head nor merge it."""
    with_reviews(monkeypatch)
    github = start_github(world=fork_world())
    upstream = repo(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO, FORK], protected=[], separate_duties=True)
        writer, other = await r.session(1), await r.session(2)
        pull, sha = await fork_pull(r, github, writer)
        rebased = await r.run(writer, "github.rebase", {"repo": FORK, "branch": "work", "onto": "main"})
        assert rebased.result is not None, rebased.answer
        head = rebased.result["new_sha"]
        written = {item["sha"] for item in rebased.result["written"]}
        assert rebased.result["commits"] == len(written) == 2
        assert head in written
        assert sha not in written
        assert upstream.head_of(pull) == head
        async with store_session(r.ok.env.pool) as conn:
            assert written <= await store.session_commits(conn, writer)
            assert not written & await store.session_commits(conn, other)
            for each in written:
                assert await store.committers(conn, WG, {each}) == {writer}

        # a rebase that wrote nothing names the head it found: that head stays the writer's alone
        nothing = await r.run(other, "github.rebase", {"repo": FORK, "branch": "work", "onto": "main"})
        assert nothing.result is not None, nothing.answer
        assert (nothing.result["new_sha"], nothing.result["commits"]) == (head, 0)
        async with store_session(r.ok.env.pool) as conn:
            assert head not in await store.session_commits(conn, other)
            assert await store.committers(conn, WG, {head}) == {writer}

        own = await r.run(writer, "review.verdict", {**verdict(head), "number": pull.number})
        assert refused(own) == "rights_denied"
        assert SEPARATE in own.answer["error"]["message"]  # type: ignore[index]
        mine = await r.run(writer, "github.merge", {**merge(head), "number": pull.number})
        assert refused(mine) == "rights_denied"
        assert SEPARATE in mine.answer["error"]["message"]  # type: ignore[index]
        assert (pull.state, pull.merged_sha) == ("open", None)

        # a result stored before `written` was recorded names only its new head, which still counts
        (earlier,) = written - {head}
        async with store_session(r.ok.env.pool) as conn:
            await conn.execute("UPDATE runner.operation SET result = result - 'written' WHERE id = %s", (rebased.id,))
            assert head in await store.session_commits(conn, writer)
            assert earlier not in await store.session_commits(conn, writer)
            assert await store.committers(conn, WG, {head}) == {writer}
        again = await r.run(writer, "review.verdict", {**verdict(head), "number": pull.number}, key="stored")
        assert refused(again) == "rights_denied"

        # an entry of `written` without a sha names no commit
        async with store_session(r.ok.env.pool) as conn:
            await conn.execute(
                "UPDATE runner.operation SET result = result || %s WHERE id = %s",
                (Jsonb({"written": [{"verification": {"verified": True}}]}), rebased.id),
            )
            assert "none" not in await store.session_commits(conn, writer)
            assert await store.committers(conn, WG, {head}) == {writer}

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, FORK), token=FORK_TOKEN)


def test_every_head_changing_type_names_its_commits() -> None:
    """The committer query reads every head-changing type of `contracts/ops/classes.json` (ADR-094 section 6)."""
    classes = json.loads((Path(__file__).parents[4] / "contracts" / "ops" / "classes.json").read_text())
    assert classes["head_changing"]
    for op_type in classes["head_changing"]:
        assert f"type = '{op_type}'" in store._COMMITS


def test_a_rejection_blocks_and_github_refuses_a_conflict(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    with_reviews(monkeypatch)
    github = start_github()
    head = feature(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[], merge_criteria={"passed_verdicts": 1})
        reviewer, other, merger = await r.session(1), await r.session(2), await r.session(3)
        await profiles(r, {reviewer: REVIEW, other: REVIEW})
        await r.run(reviewer, "review.verdict", verdict(head))
        await r.run(other, "review.verdict", verdict(head, "rejected"))
        blocked = await r.run(merger, "github.merge", merge(head))
        assert "rejected this head" in blocked.answer["error"]["message"]  # type: ignore[index]
        await r.ok.settings([REPO], protected=[])
        # a conflict is no fact of the pre-check: the hub's executor refuses it before its write (ADR-1660 section 4)
        github.double.world.add_commit({"repo": REPO, "branch": "main", "commit": {"files": {"src/app.py": "x = 9\n"}}})
        conflict = await r.run(merger, "github.merge", merge(head), key="conflict")
        hub_requested(r, conflict, head)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


def test_a_verdict_kept_of_a_wiped_task_blocks_the_merge_but_is_not_listed(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    """ADR-776 section 4: what the wipe kept of a closed reviewing task (`runner.merge_gate_fact`) counts for the merge
    gate - its rejection still blocks the head - while `github.list_reviews`, whose verdicts name operations, lists only
    the verdicts of operations the device still holds."""
    with_reviews(monkeypatch)
    github = start_github()
    head = feature(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[], merge_criteria={"passed_verdicts": 1})
        reviewer, merger = await r.session(1), await r.session(2)
        await profiles(r, {reviewer: REVIEW})
        passed = await r.run(reviewer, "review.verdict", verdict(head))
        assert passed.state == "succeeded", passed.answer
        async with store_session(r.ok.env.pool) as conn:
            await conn.execute(
                "INSERT INTO runner.merge_gate_fact (wg_id, kind, session_tag, repo, number, head_sha, outcome,"
                " profile, created_at) VALUES (%s, 'verdict', %s, %s, 1, %s, 'rejected', 'review', now())",
                (WG, gate_facts.session_tag("gone-session"), REPO.lower(), head.lower()),
            )
        listed = await r.run(merger, "github.list_reviews", {"repo": REPO, "number": 1})
        assert listed.result is not None, listed.answer
        assert [item["verdict_id"] for item in listed.result["verdicts"]] == [passed.id]
        blocked = await r.run(merger, "github.merge", merge(head))
        assert "rejected this head" in blocked.answer["error"]["message"]  # type: ignore[index]

    run10(store_dsn, github, tmp_path, body)


def test_the_state_of_checks() -> None:
    run = {"name": "ci", "status": "completed", "conclusion": "success"}
    assert checks_state([], []) == "none"
    assert checks_state([run], []) == "success"
    assert checks_state([{**run, "conclusion": "skipped"}], [{"context": "x", "state": "success"}]) == "success"
    assert checks_state([{**run, "status": "in_progress", "conclusion": None}], []) == "pending"
    assert checks_state([], [{"context": "x", "state": "pending"}]) == "pending"
    assert checks_state([{**run, "conclusion": "failure"}], []) == "failure"
    assert checks_state([], [{"context": "x", "state": "error"}]) == "failure"


@pytest.mark.parametrize("context", ["agent/hub", "agent/light-checks"])
@pytest.mark.parametrize("state", ["pending", "failure", "error"])
def test_the_hub_s_explaining_status_is_no_check(state: str, context: str) -> None:
    """ADR-1661 step 5, ADR-2915: the hub's statuses explain the head; the state of its checks never counts them."""
    run = {"name": "ci", "status": "completed", "conclusion": "success"}
    hub = {"context": context, "state": state}
    assert checks_state([run], [hub]) == "success"
    assert checks_state([], [hub]) == "none"
    assert checks_state([], [hub, {"context": "x", "state": "pending"}]) == "pending"


def test_the_merge_gate_requires_a_check_of_16_cores(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of 856ae74 (ADR-1085 D10): the merge gate reads `.agent/ci.json` for no particular device, so a check
    of 16 cores (a size of M5 only) is required like every other; only a size of no class makes the
    definition unreadable."""
    from agent_runner.ci import github as ci_github  # noqa: PLC0415
    from agent_runner.github.merge import required_checks  # noqa: PLC0415

    document = {"checks": [{"name": "platform", "kind": "light", "command": "make test", "cpus": 16}]}

    async def read(_github: Any, _repo: str, _ref: str) -> bytes:
        return json.dumps(document).encode()

    monkeypatch.setattr(ci_github, "read_definition", read)
    no_client: Any = None  # the definition is read by `read` above
    defined, heavy, _version = asyncio.run(required_checks(no_client, REPO, "develop"))
    assert (defined, heavy) == (frozenset({"agent/platform"}), frozenset())
    document["checks"][0]["cpus"] = 13
    assert asyncio.run(required_checks(no_client, REPO, "develop"))[:2] == (frozenset(), frozenset())


# -- the pull request text (owner decision of 2026-12-14, ADR-702 amendment) ------------------------------------------

RULES = (Path(__file__).resolve().parents[4] / "CONTRIBUTING.md").read_text("utf-8")
KEPT_BODY = (
    "EN:\nThe feature.\n\n## Production impact\n\n- Running processes: the feature runs.\n"
    "- Customers and partners: none - nobody sees a change.\n- Data changes: none - no row changes.\n"
    "- Deploy concerns: none - any order works.\n- Who has to act after the merge: nobody - no manual step.\n\n"
    "## Depends on\n\n- Companion PRs: none - it ships alone.\n"
    "- PRs touching the same files or functions: none - no other open change.\n- Merge order: any.\n"
)
PROSE_BODY = "EN:\nThe feature.\n\n## Production impact\n\nNone.\n\n## Depends on\n\nNothing.\n"
"""#1184's form: both headings, prose instead of the lines of the template (ADR-702 second amendment)."""


def with_rules() -> dict[str, Any]:
    """The seeded world with this repository's `CONTRIBUTING.md` on `main`, the base of pull request #1, whose title
    and text (`Feature`, no text) break its rule."""
    world = seed()
    world["repositories"][0]["branches"][0]["commits"].append(
        {"message": "Rules.", "files": {"CONTRIBUTING.md": RULES}}
    )
    return world


def test_a_pull_request_text_that_breaks_the_rule_blocks_the_merge(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=with_rules())
    head = feature(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        op = await r.run(sid, "github.merge", merge(head))
        assert refused(op) == "rights_denied"
        assert message(op).startswith("comment_rules=summary_missing,title_prefix: The title or text of the pull")
        assert "github.update_pull_request" in message(op)
        # edited on GitHub outside the platform: the text that changes code now shows only one section
        pull = repo(github).pulls[1]
        pull.title, pull.body = "01a27446 - Feature", KEPT_BODY.split("## Depends on", maxsplit=1)[0]
        again = await r.run(sid, "github.merge", merge(head), key="again")
        assert refused(again) == "rights_denied"
        assert message(again).startswith("comment_rules=section_missing: ")
        # both headings with prose: every line of the template is missing (#1184)
        pull.body = PROSE_BODY
        prose = await r.run(sid, "github.merge", merge(head), key="prose")
        assert refused(prose) == "rights_denied"
        assert message(prose).startswith("comment_rules=section_line_missing: The title or text of the pull request")
        assert "Depends on / Merge order" in message(prose)
        pull.body = KEPT_BODY  # without a German block, which holds no merge (ADR-702, amendment of 2026-12-26)
        done = await r.run(sid, "github.merge", merge(head), key="kept")
        hub_requested(r, done, head)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


def test_a_pull_request_with_more_files_than_the_ceiling_merges_on_its_text(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Review 2 of #1142: a pull request with 500 or more changed files is judged as a code change from GitHub's count
    alone - no list read that ends in a read failure - so its merge is decided by its text, never `upstream_error`."""
    world = with_rules()
    world["repositories"][0]["branches"][1]["commits"][0]["files"].update(
        {f"src/many/f{n}.md": "x\n" for n in range(501)}
    )
    github = start_github(world=world)
    head = feature(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        pull = repo(github).pulls[1]
        pull.title, pull.body = "01a27446 - Feature", "EN:\nThe feature.\n\nProduction impact: none - docs only\n"
        claimed = await r.run(sid, "github.merge", merge(head))
        assert refused(claimed) == "rights_denied"  # not proved Markdown-only: the docs-only claim is refused
        assert message(claimed).startswith("comment_rules=section_missing,docs_only_impact:")
        pull.body = KEPT_BODY
        done = await r.run(sid, "github.merge", merge(head), key="kept")
        assert done.state == "succeeded", done.answer

    run10(store_dsn, github, tmp_path, body)
