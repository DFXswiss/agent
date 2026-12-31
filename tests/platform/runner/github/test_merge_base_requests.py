"""U-RUN-github: a failed request of the pre-check of `github.merge_base` names the request and GitHub's answer
(`merge_base.request_failed`, HOT-56 rule 6) instead of the general sentence of `access.client`, with one log line;
the refusals with their own handling (`404`, `403`, `401`, SSO, `rate_limited`) stay as they were."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.github import merge_base, precheck, reach
from agent_runner.github.client import GitHubError, GitHubOptions
from agent_runner.operations import pipeline
from agent_runner.operations.extensions import CheckFailed

from .conftest import REPO
from .run10_kit import R10, MockDouble, known_user, refused, run10
from .test_merge_edges import HEAD, PULL, TIP, mock

PATHS = {
    "repo": f"/repos/{REPO}",
    "pull": f"/repos/{REPO}/pulls/1",
    "tip": f"/repos/{REPO}/git/ref/heads/main",
    "compare": f"/repos/{REPO}/compare/{TIP}...{HEAD}",
}
"""The four requests of the pre-check, as the client sends them."""
SHAPES: dict[str, Any] = {
    "repo": [],
    "pull": {**PULL, "head": {**PULL["head"], "sha": "not-a-sha"}},
    "tip": {"object": {}},
    "compare": {"merge_base_commit": None},
}
"""A `200` of each request whose body has an unexpected shape."""
INVALID = "not a valid answer (a body that is not JSON, larger than the limit, or of an unexpected shape)"


def failing(key: str, failure: str) -> Callable[[httpx.Request], httpx.Response]:
    """`mock()` with the request `key` failing: `422`, `500`, a read timeout or a body of an unexpected shape."""
    answers = mock()

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path != PATHS[key]:
            return answers(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if failure == "shape":
            return httpx.Response(200, json=SHAPES[key])
        return httpx.Response(int(failure), json={"message": "refused"})

    return handle


def expected(key: str, failure: str) -> tuple[str, str]:
    """GitHub's answer as the message names it, and the log line's kind, status and cause."""
    if failure == "timeout":
        return "no answer (ReadTimeout; the time limit is 30 s)", "kind=unreachable status=- cause=ReadTimeout"
    if failure == "shape":
        return INVALID, "kind=invalid_response status=- cause=-"
    kind = {"422": "unprocessable", "500": "server_error"}[failure]
    return f"HTTP {failure} ({kind})", f"kind={kind} status={failure} cause=-"


@pytest.mark.parametrize("failure", ["422", "shape", "500", "timeout"])
@pytest.mark.parametrize("key", ["repo", "pull", "tip", "compare"])
def test_a_failed_request_of_the_pre_check_is_named(store_dsn: str, tmp_path: Path, key: str, failure: str) -> None:
    """Observed: `github.merge_base` was refused with "The repository could not be checked at GitHub." on every
    attempt, while reads of the same repository worked; the sentence named neither the request nor GitHub's answer.
    Each of the four requests now names itself and GitHub's answer, with the next step, and logs one line. A `5xx` or
    no answer is held first for GitHub that did not answer (HOT-52), as before, and ends with the pipeline's own
    sentence: there the log line names the request."""
    stream = io.StringIO()

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(failing(key, failure)))
        r.ok.env.context.log = stream
        sid = await r.session()
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        held = failure in ("500", "timeout")
        if held:
            op = await r.ok.gave_up(op)
        assert refused(op) == "upstream_error"
        assert op.answer is not None
        answer, logged = expected(key, failure)
        message = op.answer["error"]["message"]
        assert message == (
            pipeline.UNAVAILABLE_TIMEOUT
            if held
            else f"GitHub did not answer the pre-check of github.merge_base as expected: GET {PATHS[key]} failed:"
            f" {answer}. Next step: request the operation again; if it fails the same way, report this message to the"
            " maintainers of the platform."
        )
        assert message != precheck.ACCESS_FAILED
        lines = [line for line in stream.getvalue().splitlines() if "merge_base_request_failed" in line]
        assert lines
        assert all(line.endswith(f"method=GET path={PATHS[key]} {logged}") for line in lines)
        assert all(f"operation_id={op.id} " in line for line in lines)
        assert "refused" not in stream.getvalue()  # never GitHub's body

    run10(store_dsn, MockDouble(), tmp_path, body)


@pytest.mark.parametrize(("key", "code"), [("repo", "repo_not_accessible"), ("pull", "not_found")])
def test_a_404_keeps_its_own_refusal(store_dsn: str, tmp_path: Path, key: str, code: str) -> None:
    """`404` of the repository is the access refusal with its next step (`reach.refusal`), of the pull request
    `not_found` (the base tip's and the compare's: `test_merge_edges.test_precheck_answers`)."""

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(failing(key, "404")))
        sid = await r.session()
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        if code == "repo_not_accessible":
            assert op.held_reason == "github_access"  # held for the owner's next step, as before
            return
        assert refused(op) == code

    run10(store_dsn, MockDouble(), tmp_path, body)


def test_a_renamed_repository_is_named_as_renamed(store_dsn: str, tmp_path: Path) -> None:
    """GitHub redirects the former name: the refusal of `reach.renamed`, at once, not a request that failed."""

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(failing("repo", "301")))
        sid = await r.session()
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert refused(op) == "repo_not_accessible"
        assert op.answer is not None
        assert op.answer["error"]["message"] == reach.RENAMED.format(repo=REPO)

    run10(store_dsn, MockDouble(), tmp_path, body)


def request(log: io.StringIO | None = None) -> Any:
    context = SimpleNamespace() if log is None else SimpleNamespace(log=log)
    return SimpleNamespace(params={"repo": REPO}, context=context, operation=SimpleNamespace(id="op-1"))


async def through(error: GitHubError, log: io.StringIO | None = None) -> None:
    async with merge_base._named(request(log), None, "GET", "/repos/octo-org/hello"):  # type: ignore[arg-type]
        raise error


@pytest.mark.parametrize(
    "error",
    [
        GitHubError("rate_limited", status=429, retryable=True, retry_after=60.0),
        GitHubError("unauthorized", status=401),
        GitHubError("forbidden", status=403, sso=True),
    ],
)
def test_failures_with_their_own_handling_pass_on(error: GitHubError) -> None:
    """`rate_limited` (held for GitHub's quota, HOT-52), `401` (`github_not_connected`) and an organisation's SSO
    requirement reach `access.client` unchanged; so does a `403` `reach.forbidden` names
    (`test_app_second_org.test_a_permission_the_platform_did_not_ask_for_is_named_in_the_pre_check`)."""
    log = io.StringIO()
    with pytest.raises(GitHubError) as raised:
        asyncio.run(through(error, log))
    assert raised.value is error
    assert log.getvalue() == ""


def test_a_403_without_a_next_step_is_named() -> None:
    """A `403` `reach.forbidden` gives no refusal for (here: no client to judge it with) was the general sentence."""
    with pytest.raises(CheckFailed) as raised:
        asyncio.run(through(GitHubError("forbidden", status=403)))
    assert raised.value.code == "upstream_error"
    assert "GET /repos/octo-org/hello failed: HTTP 403 (forbidden)." in (raised.value.message or "")


def test_without_a_log_stream_the_message_stays() -> None:
    with pytest.raises(CheckFailed) as raised:
        asyncio.run(through(GitHubError("gone", status=410)))
    assert "failed: HTTP 410 (gone)." in (raised.value.message or "")


def test_the_log_line_names_no_cause_it_does_not_have() -> None:
    log = io.StringIO()
    with pytest.raises(CheckFailed) as raised:
        asyncio.run(through(GitHubError("unreachable", retryable=True), log))
    assert "failed: no answer (no cause named; the time limit is 30 s)." in (raised.value.message or "")
    assert log.getvalue() == (
        "runner.github merge_base_request_failed operation_id=op-1 method=GET path=/repos/octo-org/hello"
        " kind=unreachable status=- cause=-\n"
    )


def test_a_redirect_is_named_with_its_status() -> None:
    assert merge_base.answer_of(GitHubError("invalid_response", status=301)) == "HTTP 301 (invalid_response)"


def test_the_message_stays_printable_and_within_its_limit_with_the_next_step() -> None:
    long = "GET /repos/octo-org/hello/git/ref/heads/" + "%C3%A9" * 300 + "é"
    message = merge_base.request_failed(long, GitHubError("conflict", status=409))
    assert len(message) == 1024
    assert message.endswith("failed: HTTP 409 (conflict)." + merge_base.NEXT_STEP)
    assert "...: HTTP" not in message
    assert "... failed: HTTP 409" in message
    assert all(" " <= char <= "~" for char in message)
    short = merge_base.request_failed("GET /xé", GitHubError("conflict", status=409))
    assert "GET /x? failed" in short
