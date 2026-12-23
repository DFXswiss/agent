"""U-RUN-github (HOT-30): `github.update_pull_request` - a task changes the title, the text, the draft state and the
labels of its pull request - against the GitHub double (the exact REST and GraphQL requests in its journal) and against
mocked answers that break the contract; through the RUN-07 pipeline (formal checks with the workgroup's repository
list, pre-check, registration at the contract-checking hub); and the limits of the type: another repository is refused,
and nothing of it merges, closes or approves a pull request."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from agent_runner.github import labeller, pull_update, ready_target, text_gate
from agent_runner.github.client import graphql_url
from agent_runner.github.executors import EXECUTORS
from agent_runner.github.op_prechecks import PRECHECKS

from ..credentials.kit import Env
from ..operations.kit import OKit
from .conftest import REPO, GitHub
from .test_executors import execute, fails, own, precheck_request, refused, with_env
from .test_issues import mocked_env
from .test_pipeline import pipeline_run

PULL = f"/repos/{REPO}/pulls/1"
NEVER = ("PUT", "/merge", "/reviews", "/git/refs")
"""Requests `github.update_pull_request` must never send: a merge, a review (approve) or a moved branch."""
MAY_LABEL = {labeller.MAY_LABEL: True}
"""The pre-check's fact that the identity may label (`precheck.repo_access`): it writes its labels itself."""


def pull_of(github: GitHub, number: int = 1) -> dict[str, Any]:
    found: dict[str, Any] = next(p for p in github.repo()["pulls"] if p["number"] == number)
    return found


def never_merges(github: GitHub) -> None:
    """No write merged, reviewed or moved a branch (the Ready rule reads reviews and refs, ADR-1298)."""
    for line in github.paths():
        assert not line.startswith("PUT "), line
        if not line.startswith("GET "):
            assert not any(part in line for part in NEVER[1:]), line


# --- the executor against the double ------------------------------------------------------------------------------


def test_a_task_changes_the_title_and_the_text_of_its_pull_request(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "title": "Fix the login", "body": "Closes #17.\n\nTested on Safari."}
        result = await execute(env, "github.update_pull_request", params)
        assert result == {
            "number": 1,
            "url": f"https://github.example/{REPO}/pull/1",
            "title": "Fix the login",
            "state": "open",
            "draft": False,
            "labels": [],
        }
        stored = pull_of(github)
        assert (stored["title"], stored["body"], stored["state"]) == (
            "Fix the login",
            "Closes #17.\n\nTested on Safari.",
            "open",
        )
        assert github.journal() == [f"GET {PULL}", f"PATCH {PULL}"]  # the PATCH answers the result (ADR-2032 B)
        sent = [r for r in github.double.journal.records() if r["method"] == "PATCH"]
        assert [r["body"] for r in sent] == [{"title": "Fix the login", "body": "Closes #17.\n\nTested on Safari."}]
        # only the text: the title stays
        texted = await execute(env, "github.update_pull_request", {"repo": REPO, "number": 1, "body": ""})
        assert texted["title"] == "Fix the login"
        assert pull_of(github)["body"] == ""
        never_merges(github)

    with_env(store_dsn, github, body)


PAGE_PREFIX = f"https://agent.example.org/github/{REPO}/pull/"
LINE = f"{PAGE_PREFIX}1"


def test_with_the_hubs_page_address_the_text_sent_has_it_first_and_nothing_more_is_read_or_written(
    store_dsn: str, github: GitHub
) -> None:
    """PR-2279 with ADR-2032 pull request B: the line is put first in the text the session sent - no read of the current
    text, no request more than without it, the PATCH answers the result; an update that sends no text leaves it as it
    is (a job of the hub that restores a missing line follows as its own pull request)."""
    checked = {"pull_page": PAGE_PREFIX}

    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "title": "Fix the login", "body": "Closes #17."}
        result = await execute(env, "github.update_pull_request", params, checked=checked)
        assert result["title"] == "Fix the login"
        assert github.journal() == [f"GET {PULL}", f"PATCH {PULL}"]  # as without the line (ADR-2032 B)
        sent = [r["body"] for r in github.double.journal.records() if r["method"] == "PATCH"]
        assert sent == [{"title": "Fix the login", "body": f"{LINE}\n\nCloses #17."}]
        assert pull_of(github)["body"] == f"{LINE}\n\nCloses #17."
        # the session sent the line itself, or twice: it stays first, once
        await execute(
            env, "github.update_pull_request", {**params, "body": f"{LINE}\n{LINE}\nCloses #17."}, checked=checked
        )
        assert pull_of(github)["body"] == f"{LINE}\n\nCloses #17."
        # no text sent: the text is not touched, and nothing more is read or written
        before = len(github.journal())
        await execute(env, "github.update_pull_request", {"repo": REPO, "number": 1, "title": "T2"}, checked=checked)
        assert github.journal()[before:] == [f"GET {PULL}", f"PATCH {PULL}"]
        assert [r["body"] for r in github.double.journal.records() if r["method"] == "PATCH"][-1] == {"title": "T2"}
        assert pull_of(github)["body"] == f"{LINE}\n\nCloses #17."
        never_merges(github)

    with_env(store_dsn, github, body)


def test_draft_and_ready_go_through_graphql_and_labels_through_the_issue(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        drafted = await execute(env, "github.update_pull_request", {"repo": REPO, "number": 1, "draft": True})
        assert drafted["draft"] is True
        assert pull_of(github)["draft"] is True
        assert github.journal() == [f"GET {PULL}", "POST /graphql", f"GET {PULL}"]  # `isDraft` alone is no result
        sent = [r["body"] for r in github.double.journal.records() if r["path"] == "/graphql"]
        assert "convertPullRequestToDraft" in sent[0]["query"]
        assert set(sent[0]["variables"]) == {"id"}
        # the same state again sends no mutation
        start = len(github.journal())
        again = await execute(env, "github.update_pull_request", {"repo": REPO, "number": 1, "draft": True})
        assert (again["draft"], github.journal()[start:]) == (True, [f"GET {PULL}", f"GET {PULL}"])
        # `draft` false writes nothing (WP-29b of ADR-1932): without the hub's acceptance it is refused before any
        # write, with it the labels are written and the hub marks the draft ready itself - no mutation either way
        start = len(github.journal())
        asked = {"repo": REPO, "number": 1, "draft": False, "labels": ["bug", "ui"]}
        failed = await fails(env, "github.update_pull_request", asked)
        assert (failed.code, str(failed.message).split(":", 1)[0]) == ("rights_denied", "ready_rule=hub_outdated")
        assert github.journal()[start:] == [f"GET {PULL}"]
        accepted = {ready_target.DATA: True}
        ready = await execute(env, "github.update_pull_request", asked, checked=accepted, data=MAY_LABEL)
        assert (ready["draft"], ready["labels"]) == (True, ["bug", "ui"])
        sent = github.journal()[start + 1 :]
        assert sent == [f"GET {PULL}", f"PATCH /repos/{REPO}/issues/1"]
        stored = pull_of(github)
        assert (stored["draft"], stored["labels"], stored["state"]) == (True, ["bug", "ui"], "open")
        cleared = await execute(
            env, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": []}, data=MAY_LABEL
        )
        assert cleared["labels"] == []
        never_merges(github)

    with_env(store_dsn, github, body)


def test_unknown_and_closed_pull_requests_fail_without_a_change(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        missing = await fails(env, "github.update_pull_request", {"repo": REPO, "number": 99, "title": "x"})
        assert (missing.code, missing.retryable) == ("not_found", False)
        assert github.journal() == [f"GET /repos/{REPO}/pulls/99"]
        with github.double.world.lock:
            github.double.world.repo("octo-org", "hello").pulls[1].state = "closed"  # type: ignore[union-attr]
        closed = await fails(env, "github.update_pull_request", {"repo": REPO, "number": 1, "draft": True})
        assert (closed.code, closed.retryable) == ("upstream_error", False)
        assert pull_of(github)["draft"] is False
        never_merges(github)

    with_env(store_dsn, github, body)


def test_prechecks_check_the_connection_and_the_repository(store_dsn: str, github: GitHub) -> None:
    op_type = "github.update_pull_request"

    async def body(env: Env) -> None:
        assert PRECHECKS[op_type].__wrapped__ is text_gate.checked  # type: ignore[attr-defined]
        found = await PRECHECKS[op_type](precheck_request(env, op_type, {"repo": REPO}))
        # the facts of the label `ci` for the hub (ADR-983): no labels, so nothing read
        no_ci = {
            "label_ci": {"requested": False, "present": None, "review1": None},
            # the reason of a refusal, kept on this device (`label_ci.Facts.detail`, with `unwritable`)
            "label_ci_detail": {"head": None, "reviewed": None, "unwritable": False},
        }
        no_ready = {"ready_target": {"wanted": False}}  # no `draft` false: nothing for the hub to decide (WP-29b)
        # the identity holds push in the double: it may label, so the executor writes the labels itself
        may_label = {labeller.MAY_LABEL: True}
        assert (found.dedupe, found.data) == ({}, {**may_label, **await own(env), **no_ci, **no_ready})
        # a repository the identity cannot reach and an owner without a connection
        assert await refused(env, op_type, {"repo": "octo-org/hidden"}) == "repo_not_accessible"
        assert await refused(env, op_type, {"repo": REPO}, owner=None) == "identity_forbidden"
        assert EXECUTORS[op_type] is pull_update.execute

    with_env(store_dsn, github, body)


# --- answers outside the contract (mocked GitHub) -----------------------------------------------------------------


def pull_answer(**changes: Any) -> dict[str, Any]:
    answer = {
        "number": 8,
        "node_id": "PR_kwDOAbc123",
        "title": "T",
        "state": "open",
        "draft": True,
        "labels": [{"name": "bug"}, {"name": "x" * 101}],
        "html_url": "https://github.com/o/r/pull/8",
    }
    answer.update(changes)
    return answer


def test_answers_outside_the_contract_and_graphql_refusals(store_dsn: str) -> None:
    """GitHub's answers to the draft mutation, mocked; `draft` false sends nothing (WP-29b of ADR-1932)."""
    answers: dict[str, Any] = {"pull": pull_answer(), "graphql": {"data": {"x": {}}}, "graphql_status": 200}
    sent: list[tuple[str, str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append((request.method, request.url.path, json.loads(request.content) if request.content else None))
        if request.url.path == "/graphql":
            return httpx.Response(answers["graphql_status"], json=answers["graphql"])
        return httpx.Response(200, json=answers["pull"])

    async def main() -> None:
        async with mocked_env(store_dsn, handle) as env:
            accepted = {ready_target.DATA: True}
            result = await execute(
                env, "github.update_pull_request", {"repo": "o/r", "number": 8, "draft": False}, checked=accepted
            )
            assert result == {
                "number": 8,
                "url": "https://github.com/o/r/pull/8",
                "title": "T",
                "state": "open",
                "draft": True,
                "labels": ["bug"],
            }
            assert [path for _method, path, _body in sent] == ["/repos/o/r/pulls/8", "/repos/o/r/pulls/8"]
            params = {"repo": "o/r", "number": 8, "draft": True}
            answers["pull"] = pull_answer(draft=False)
            await execute(env, "github.update_pull_request", params)
            mutation = {"query": pull_update.TO_DRAFT, "variables": {"id": "PR_kwDOAbc123"}}
            assert sent[3] == ("POST", "/graphql", mutation)
            answers["pull"] = pull_answer(title="t" * 2000)
            assert len((await execute(env, "github.update_pull_request", params))["title"]) == 1024
            answers["pull"] = pull_answer(draft=False)
            refusals = [
                ({"errors": [{"type": "NOT_FOUND", "message": "Could not resolve"}]}, "not_found"),
                ({"errors": [{"type": "FORBIDDEN", "message": "Resource not accessible"}]}, "upstream_error"),
                ({"errors": [{"message": "Pull request is closed"}, "x"]}, "upstream_error"),
                ({"errors": "broken"}, "upstream_error"),
                ({"data": None}, "upstream_error"),
                (["not", "an", "object"], "upstream_error"),
            ]
            for answer, code in refusals:
                answers["graphql"] = answer
                assert (await fails(env, "github.update_pull_request", params)).code == code, answer
            answers["graphql"] = {"data": {"x": {}}}
            for broken in (
                {"node_id": "not a node id"},
                {"state": "merged"},
                {"draft": None},
                {"labels": "bug"},
                {"html_url": "http://github.com/o/r/pull/8"},
            ):
                answers["pull"] = pull_answer(**{"draft": False, **broken})
                assert (await fails(env, "github.update_pull_request", params)).code == "upstream_error", broken
            answers["pull"] = pull_answer(draft=False)
            answers["graphql_status"] = 502
            server = await fails(env, "github.update_pull_request", params)
            assert (server.code, server.retryable) == ("upstream_error", True)

    asyncio.run(main())


@pytest.mark.parametrize(
    ("api_url", "endpoint"),
    [
        ("https://api.github.com", "https://api.github.com/graphql"),
        ("https://api.github.com/", "https://api.github.com/graphql"),
        ("https://ghe.example/api/v3", "https://ghe.example/api/graphql"),
        ("http://127.0.0.1:9000", "http://127.0.0.1:9000/graphql"),
    ],
)
def test_the_graphql_endpoint_of_an_api_url(api_url: str, endpoint: str) -> None:
    assert graphql_url(api_url) == endpoint


# --- through the pipeline: the task's repositories only, never a merge --------------------------------------------


def test_through_the_pipeline_a_task_changes_title_and_text(store_dsn: str, github: GitHub) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session()
        params = {"repo": REPO, "number": 1, "title": "Fix the login", "body": "Closes #17."}
        op = await kit.run(sid, "github.update_pull_request", params)
        assert (op.state, op.attempt) == ("succeeded", 1)
        assert op.answer is not None
        assert op.answer["status"] == "succeeded"
        assert op.result is not None
        assert (op.result["title"], op.result["draft"]) == ("Fix the login", False)
        # the comment gate reads the base branch and the repository's rule of the text first (ADR-382)
        # the listing of `.github` names no `CONTRIBUTING.md`, so that path is not asked (`pull_text._named`)
        rule = (".github", *text_gate.CONTRIBUTING[1:])
        gate = [f"GET {PULL}", *(f"GET /repos/{REPO}/contents/{path}" for path in rule)]
        assert github.paths() == [
            "GET /user",
            f"GET /repos/{REPO}",
            *gate,
            f"GET {PULL}",
            f"PATCH {PULL}",
        ]
        assert (pull_of(github)["title"], pull_of(github)["body"]) == ("Fix the login", "Closes #17.")
        # registered at the hub like every operation (audited there); no dedupe fields: setting values is idempotent
        assert kit.hub.requests[0]["dedupe"] is None

    pipeline_run(store_dsn, github, body)


def test_a_repository_outside_the_workgroups_list_is_refused(store_dsn: str, github: GitHub) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "repo_not_allowed"})
        # `octo-org/second` is reachable with the connection but not in the workgroup's repository list
        op = await kit.run(sid, "github.update_pull_request", {"repo": "octo-org/second", "number": 1, "title": "x"})
        assert (op.state, op.error_code) == ("rejected", "repo_not_allowed")
        (registration,) = kit.hub.requests
        assert (registration["local_check"], registration["error_code"]) == ("rejected", "repo_not_allowed")
        assert github.paths() == []

    pipeline_run(store_dsn, github, body)


@pytest.mark.parametrize(
    "extra",
    [
        {"merge": True},
        {"state": "closed"},
        {"merge_method": "squash"},
        {"event": "APPROVE"},
        {"head_sha": "a" * 40},
    ],
)
def test_the_type_cannot_merge_close_or_approve(store_dsn: str, github: GitHub, extra: dict[str, Any]) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit.run(sid, "github.update_pull_request", {"repo": REPO, "number": 1, "title": "x", **extra})
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        assert op.answer is not None
        assert op.answer["error"]["pointers"] == [f"/params/{next(iter(extra))}"]
        assert github.paths() == []
        assert pull_of(github)["state"] == "open"

    pipeline_run(store_dsn, github, body)


def test_an_update_that_changes_nothing_is_refused(store_dsn: str, github: GitHub) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit.run(sid, "github.update_pull_request", {"repo": REPO, "number": 1})
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        assert github.paths() == []

    pipeline_run(store_dsn, github, body)
