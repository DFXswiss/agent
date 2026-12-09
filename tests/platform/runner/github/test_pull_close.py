"""U-RUN-github (ADR-841): `github.close_pull_request` - a session closes the pull request it replaced, with a
one-line comment that names the successor - against the GitHub double (the exact requests in its journal) and against
mocked answers that break the contract; the pre-check's bounds (open, not merged, the acting account's or quoted by the
person's instruction, the comment rules); through the RUN-07 pipeline; and the limits of the type: it never reopens,
merges, approves or deletes a branch."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_runner.github import pull_close
from agent_runner.github.client import GitHubClient
from agent_runner.github.executors import EXECUTORS
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.modes import quote
from agent_runner.operations.extensions import CheckFailed

from ..credentials.kit import Env
from ..operations.kit import OKit
from .conftest import REPO, GitHub
from .test_executors import execute, fails, own, precheck_request, refused, with_env
from .test_issues import mocked_env
from .test_pipeline import pipeline_run
from .test_text_gate import with_github

OP = "github.close_pull_request"
PULL = f"/repos/{REPO}/pulls/1"
COMMENTS = f"/repos/{REPO}/issues/1/comments"
SUCCESSOR = "Superseded by #2."
NEVER = ("PUT ", "DELETE ", "/merge", "/reviews", "/git/refs", "/graphql")
"""Requests the type must never send: a merge, a review, a moved or deleted branch, a draft change."""


def pull_of(github: GitHub, number: int = 1) -> dict[str, Any]:
    return next(p for p in github.repo()["pulls"] if p["number"] == number)


def comments_of(github: GitHub, number: int = 1) -> list[dict[str, Any]]:
    return [c for c in github.repo()["comments"] if c["number"] == number]


def never_more(github: GitHub) -> None:
    for line in github.paths():
        assert not any(part in line for part in NEVER), line


def world_repo(github: GitHub) -> Any:
    found = github.double.world.repo("octo-org", "hello")
    assert found is not None
    return found


def world_pull(github: GitHub, number: int = 1) -> Any:
    return world_repo(github).pulls[number]


# --- the executor against the double ------------------------------------------------------------------------------


def test_a_session_closes_its_pull_request_with_the_comment_that_names_the_successor(
    store_dsn: str, github: GitHub
) -> None:
    async def body(env: Env) -> None:
        result = await execute(env, OP, {"repo": REPO, "number": 1, "comment": SUCCESSOR})
        (posted,) = [c for c in comments_of(github) if c["body"] == SUCCESSOR]
        assert result == {
            "number": 1,
            "url": f"https://github.example/{REPO}/pull/1",
            "state": "closed",
            "comment_url": f"https://github.example/{REPO}/pull/1#issuecomment-{posted['id']}",
        }
        assert pull_of(github)["state"] == "closed"
        assert github.journal() == [
            f"GET {PULL}",
            "GET /user",
            f"GET {COMMENTS}?per_page=100",
            f"POST {COMMENTS}",
            f"PATCH {PULL}",
        ]
        sent = [r["body"] for r in github.double.journal.records() if r["method"] in ("POST", "PATCH")]
        assert sent == [{"body": SUCCESSOR}, {"state": "closed"}]  # nothing but the comment and the state
        never_more(github)

    with_env(store_dsn, github, body)


def test_a_close_without_a_comment_sends_only_the_state(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        result = await execute(env, OP, {"repo": REPO, "number": 1})
        assert result == {"number": 1, "url": f"https://github.example/{REPO}/pull/1", "state": "closed"}
        assert github.journal() == [f"GET {PULL}", f"PATCH {PULL}"]
        assert [c["body"] for c in comments_of(github)] == ["Looks good."]
        never_more(github)

    with_env(store_dsn, github, body)


def test_a_retry_posts_no_second_comment_and_a_closed_pull_request_stays_as_it_is(
    store_dsn: str, github: GitHub
) -> None:
    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "comment": SUCCESSOR}
        # an earlier attempt posted the comment and lost its answer before the close
        with github.double.world.lock:
            github.double.world.add_comment(world_repo(github), 1, SUCCESSOR, "octo-user")
        first = await execute(env, OP, params)
        assert first["state"] == "closed"
        assert [c["body"] for c in comments_of(github)].count(SUCCESSOR) == 1
        assert "POST" not in " ".join(github.journal())
        # a pull request closed after the pre-check: no comment, no write, the state as GitHub holds it
        start = len(github.journal())
        again = await execute(env, OP, params)
        assert again == {"number": 1, "url": f"https://github.example/{REPO}/pull/1", "state": "closed"}
        assert github.journal()[start:] == [f"GET {PULL}"]
        never_more(github)

    with_env(store_dsn, github, body)


def test_another_accounts_comment_with_the_same_text_does_not_count(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        with github.double.world.lock:
            github.double.world.add_comment(world_repo(github), 1, SUCCESSOR, "other-user")
        await execute(env, OP, {"repo": REPO, "number": 1, "comment": SUCCESSOR})
        assert [c["user"] for c in comments_of(github) if c["body"] == SUCCESSOR] == ["other-user", "octo-user"]

    with_env(store_dsn, github, body)


def test_unknown_and_merged_pull_requests_fail_without_a_change(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        missing = await fails(env, OP, {"repo": REPO, "number": 99})
        assert (missing.code, missing.retryable) == ("not_found", False)
        with github.double.world.lock:
            pull = world_pull(github)
            pull.state, pull.merged_sha = "closed", "a" * 40
        merged = await fails(env, OP, {"repo": REPO, "number": 1, "comment": SUCCESSOR})
        assert (merged.code, merged.message) == ("rights_denied", pull_close.MERGED)
        assert [c["body"] for c in comments_of(github)] == ["Looks good."]
        assert github.journal() == [f"GET /repos/{REPO}/pulls/99", f"GET {PULL}"]

    with_env(store_dsn, github, body)


# --- the pre-check: the bounds ------------------------------------------------------------------------------------


def test_the_precheck_passes_an_open_pull_request_of_the_acting_account(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        assert PRECHECKS[OP].__wrapped__ is pull_close.close_check  # type: ignore[attr-defined]
        assert EXECUTORS[OP] is pull_close.execute
        found = await PRECHECKS[OP](precheck_request(env, OP, {"repo": REPO, "number": 1, "comment": SUCCESSOR}))
        assert (found.dedupe, found.data) == ({}, await own(env))
        assert github.paths() == ["GET /user", f"GET /repos/{REPO}", f"GET {PULL}", "GET /user"]
        assert await refused(env, OP, {"repo": "octo-org/hidden", "number": 1}) == "repo_not_accessible"
        assert await refused(env, OP, {"repo": REPO, "number": 1}, owner=None) == "github_not_connected"
        assert await refused(env, OP, {"repo": REPO, "number": 99}) == "not_found"

    with_env(store_dsn, github, body)


async def refusal(env: Env, params: dict[str, Any]) -> CheckFailed:
    with pytest.raises(CheckFailed) as failed:
        await PRECHECKS[OP](precheck_request(env, OP, {"repo": REPO, "number": 1, **params}))
    return failed.value


def test_a_closed_or_merged_pull_request_is_refused_and_never_reopened(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        with github.double.world.lock:
            world_pull(github).state = "closed"
        closed = await refusal(env, {})
        assert (closed.code, closed.message) == ("rights_denied", pull_close.NOT_OPEN)
        with github.double.world.lock:
            world_pull(github).merged_sha = "b" * 40
        merged = await refusal(env, {})
        assert (merged.code, merged.message) == ("rights_denied", pull_close.MERGED)
        assert pull_of(github)["state"] == "closed"
        never_more(github)

    with_env(store_dsn, github, body)


def test_another_accounts_pull_request_needs_the_persons_quote(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env) -> None:
        with github.double.world.lock:
            world_pull(github).user = "other-user"
        without = await refusal(env, {})
        assert (without.code, without.message) == ("rights_denied", pull_close.NOT_OWN)
        # a quote that does not name the pull request never reaches the instruction
        for vague in ("close the old ones", "close #11", "close /pull/1", "close other-org/other-repo#1"):
            unnamed = await refusal(env, {"quote": vague})
            assert (unnamed.code, unnamed.message) == ("rights_denied", pull_close.NOT_NAMED), vague
        # the real check: no instruction of the person in this turn quotes it
        unquoted = await refusal(env, {"quote": "close #1"})
        assert (unquoted.code, unquoted.message) == ("rights_denied", pull_close.NOT_INSTRUCTED)
        asked: list[tuple[Any, str | None, str]] = []

        async def instructed(conn: Any, key: bytes, session: Any, actor: str | None, quote: str) -> bool:
            asked.append((session, actor, quote))
            return True

        monkeypatch.setattr(quote, "instructed", instructed)
        wanted = f"close https://github.example/{REPO}/pull/1, it is superseded"
        request = precheck_request(env, OP, {"repo": REPO, "number": 1, "quote": wanted})
        found = await PRECHECKS[OP](request)
        assert found.data == await own(env)
        assert asked == [(request.session, request.operation.actor_id, wanted)]

    with_env(store_dsn, github, body)


@pytest.mark.parametrize(
    ("comment", "code"),
    [
        ("Superseded by #2. The old branch stays.", "comment_rules=summary_too_long"),
        ("Generated with Claude Code", "vendor_names="),
        (" ", "comment_rules=summary_missing"),
    ],
)
def test_the_comment_keeps_the_comment_rules(store_dsn: str, github: GitHub, comment: str, code: str) -> None:
    async def body(env: Env) -> None:
        failed = await refusal(env, {"comment": comment})
        assert failed.code == "params_invalid"
        assert str(failed.message).startswith(code), failed.message
        assert failed.pointers == ["/params/comment"]
        assert pull_of(github)["state"] == "open"
        assert [line for line in github.paths() if line != "GET /user"] == []  # refused before any read

    with_env(store_dsn, github, body)


@pytest.mark.parametrize(
    ("role", "params", "message"),
    [
        ({"pull": True}, {"quote": "close #1", "comment": SUCCESSOR}, pull_close.NOT_PERMITTED),
        ({"pull": True, "triage": True}, {"comment": SUCCESSOR}, pull_close.NOT_OWN),
    ],
)
def test_a_read_only_account_is_refused_before_the_quote_and_before_any_write(
    store_dsn: str, role: dict[str, bool], params: dict[str, Any], message: str
) -> None:
    """Review 2: an account that may only read (or comment on) the repository would post the comment and then fail
    the close; the pre-check refuses it first, only for another account's pull request."""
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        if request.url.path == "/user":
            return httpx.Response(200, json={"id": 101, "login": "octo-user"})
        if request.url.path == f"/repos/{REPO}":
            return httpx.Response(200, json={"full_name": REPO, "permissions": role})
        return httpx.Response(200, json={"number": 1, "state": "open", "merged": False, "user": {"id": 102}})

    async def body(env: Env) -> None:
        failed = await refusal(env, params)
        assert (failed.code, failed.message) == ("rights_denied", message)
        assert all(line.startswith("GET ") for line in seen)

    with_github(store_dsn, cast(Any, handle), body)


def test_a_failed_read_of_the_pull_request_is_an_upstream_error(store_dsn: str) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/user":
            return httpx.Response(200, json={"id": 101, "login": "octo-user"})
        if request.url.path == f"/repos/{REPO}":
            return httpx.Response(200, json={"full_name": REPO, "permissions": {"push": True}})
        return httpx.Response(500, json={"message": "Server Error"})

    async def body(env: Env) -> None:
        failed = await refusal(env, {})
        assert failed.code == "upstream_error"

    with_github(store_dsn, cast(Any, handle), body)


# --- answers outside the contract (mocked GitHub) -----------------------------------------------------------------


def pull_answer(**changes: Any) -> dict[str, Any]:
    answer: dict[str, Any] = {
        "number": 8,
        "state": "open",
        "merged": False,
        "user": {"id": 101, "login": "octo-user"},
        "html_url": "https://github.com/o/r/pull/8",
    }
    answer.update(changes)
    return answer


def test_answers_outside_the_contract(store_dsn: str) -> None:
    answers: dict[str, Any] = {"pull": pull_answer(), "closed": pull_answer(state="closed"), "comments": []}
    answers["comment"] = {"html_url": "https://github.com/o/r/pull/8#issuecomment-5"}
    sent: list[tuple[str, str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append((request.method, request.url.path, json.loads(request.content) if request.content else None))
        path = request.url.path
        if path == "/user":
            return httpx.Response(200, json={"id": 101, "login": "octo-user"})
        if path.endswith("/comments"):
            if request.method == "POST":
                return httpx.Response(201, json=answers["comment"])
            return httpx.Response(200, json=answers["comments"])
        if request.method == "PATCH":
            return httpx.Response(200, json=answers["closed"])
        return httpx.Response(200, json=answers["pull"])

    async def main() -> None:
        async with mocked_env(store_dsn, handle) as env:
            params = {"repo": "o/r", "number": 8, "comment": SUCCESSOR}
            result = await execute(env, OP, params)
            assert result["comment_url"] == "https://github.com/o/r/pull/8#issuecomment-5"
            # GitHub ignored the close: the result says what GitHub holds
            answers["closed"] = pull_answer()
            assert (await execute(env, OP, {"repo": "o/r", "number": 8}))["state"] == "open"
            # a comment of the account with the text, found by its user's ID
            answers["comments"] = [
                {"body": SUCCESSOR, "user": {"id": "101"}, "html_url": "https://github.com/o/r/pull/8#x-1"},
                {"body": SUCCESSOR, "user": None, "html_url": "https://github.com/o/r/pull/8#x-2"},
                {"body": SUCCESSOR, "user": {"id": 101}, "html_url": "https://github.com/o/r/pull/8#x-3"},
            ]
            found = await execute(env, OP, params)
            assert found["comment_url"] == "https://github.com/o/r/pull/8#x-3"
            answers["comments"] = []
            for broken in (
                {"pull": pull_answer(state="merged")},
                {"closed": pull_answer(number=0)},
                {"closed": pull_answer(html_url="http://github.com/o/r/pull/8")},
                {"comment": {"html_url": None}},
                {"comments": ["not an object"]},
            ):
                kept = dict(answers)
                answers.update(broken)
                assert (await fails(env, OP, params)).code == "upstream_error", broken
                answers.update(kept)

    asyncio.run(main())


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("close #41", True),
        ("close (#41)", True),
        ("close example-org/example-repo#41 now", True),
        ("close Example-Org/Example-Repo#41", True),
        ("close https://github.com/example-org/example-repo/pull/41", True),
        ("close #41.", True),
        ("close other-org/other-repo#41 and #41", True),  # the bare one names this repository's
        ("close #410", False),
        ("close #4", False),
        ("close 41", False),
        ("close /pulls/41", False),
        ("close abc#41", False),
        ("close other-org/other-repo#41", False),
        ("close https://github.com/other-org/other-repo/pull/41", False),
        ("close /pull/41", False),
    ],
)
def test_a_quote_names_the_pull_request_of_this_repository(text: str, named: bool) -> None:
    assert pull_close.names(text, 41, "example-org/example-repo") is named


@pytest.mark.parametrize(
    ("answer", "may"),
    [
        ({"permissions": {"admin": False, "maintain": False, "push": False, "triage": True, "pull": True}}, True),
        ({"permissions": {"push": True}}, True),
        ({"permissions": {"admin": False, "maintain": False, "push": False, "triage": False, "pull": True}}, False),
        ({"permissions": {"triage": "yes"}}, False),
        ({"permissions": None}, False),
        ({}, False),
    ],
)
def test_only_triage_or_higher_closes_another_accounts_pull_request(answer: dict[str, Any], may: bool) -> None:
    assert pull_close.may_close(answer) is may


def test_the_account_of_a_company_app_is_its_bot_user() -> None:
    # an installation token has no `GET /user`: the account is the bot ID of the record, without a request
    app = cast(GitHubClient, SimpleNamespace(bot_id=4242))
    assert asyncio.run(pull_close.account_id(app)) == 4242
    assert pull_close.opener({"user": {"id": 7}}) == 7
    assert pull_close.opener({"user": {"id": True}}) is None
    assert pull_close.opener({"user": "ghost"}) is None


# --- through the pipeline: the task's repositories only, never a reopen -------------------------------------------


def test_through_the_pipeline_a_session_closes_its_replaced_pull_request(store_dsn: str, github: GitHub) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session()
        op = await kit.run(sid, OP, {"repo": REPO, "number": 1, "comment": SUCCESSOR})
        assert (op.state, op.attempt) == ("succeeded", 1)
        assert op.result is not None
        assert op.result["state"] == "closed"
        assert pull_of(github)["state"] == "closed"
        # registered at the hub like every operation (audited there); no dedupe fields
        assert kit.hub.requests[0]["dedupe"] is None
        # a second close of the same pull request is refused by the pre-check: never reopened, never commented twice
        kit.hub.decisions.append({"state": "rejected", "error_code": "rights_denied"})
        again = await kit.run(sid, OP, {"repo": REPO, "number": 1, "comment": SUCCESSOR})
        assert (again.state, again.error_code) == ("rejected", "rights_denied")
        assert [c["body"] for c in comments_of(github)].count(SUCCESSOR) == 1
        never_more(github)

    pipeline_run(store_dsn, github, body)


@pytest.mark.parametrize("extra", [{"state": "open"}, {"merge": True}, {"delete_branch": True}, {"event": "APPROVE"}])
def test_the_type_cannot_reopen_merge_approve_or_delete(store_dsn: str, github: GitHub, extra: dict[str, Any]) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit.run(sid, OP, {"repo": REPO, "number": 1, **extra})
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        assert op.answer is not None
        assert op.answer["error"]["pointers"] == [f"/params/{next(iter(extra))}"]
        assert github.paths() == []
        assert pull_of(github)["state"] == "open"

    pipeline_run(store_dsn, github, body)


def test_a_repository_outside_the_workgroups_list_is_refused(store_dsn: str, github: GitHub) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "repo_not_allowed"})
        op = await kit.run(sid, OP, {"repo": "octo-org/second", "number": 1})
        assert (op.state, op.error_code) == ("rejected", "repo_not_allowed")
        assert github.paths() == []

    pipeline_run(store_dsn, github, body)
