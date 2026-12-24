"""U-RUN-github: a GitHub refusal that no other rule names carries the call, GitHub's HTTP status and its message.

The production incident of 2026-12-22: `github.comment` with `a38_review` failed for one account with the bare
`upstream_error` "GitHub refused the request." - without the request that failed, the status or GitHub's message, so
nobody could tell the refused label `ci` (`comments.add_label`) from a refused comment. Here: the client names the
request in its failure (`GitHubError.call`), `ops.failure` builds the message from it (`ops.refused_text`, secrets
masked, within the contract's 1024 printable characters) and the executor writes the log line `github_refused`."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_runner.github import ops
from agent_runner.github.client import GitHubClient, GitHubError, RateGate
from agent_runner.operations.extensions import OperationFailed
from agent_runner.operations.failures import message_text

REPO = "octo-org/octo-repo"
COMMENTS = f"/repos/{REPO}/issues/7/comments"


def client_of(handle: Any) -> GitHubClient:
    async def sleep(_seconds: float) -> None:
        return None

    return GitHubClient(
        api_url="https://api.mock",
        web_url="https://web.mock",
        token="t",
        wall=lambda: 0.0,
        sleep=sleep,
        gate=RateGate(),
        transport=httpx.MockTransport(handle),
    )


def refusing(status: int, message: str) -> Any:
    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"message": message})

    return handle


def failed_request(handle: Any, method: str = "POST", path: str = COMMENTS) -> GitHubError:
    async def main() -> GitHubError:
        async with client_of(handle) as client:
            try:
                await client.request(method, path, body={"body": "x"} if method == "POST" else None)
            except GitHubError as error:
                return error
        raise AssertionError("no refusal")

    return asyncio.run(main())


def test_the_client_names_the_request_that_failed() -> None:
    error = failed_request(refusing(403, "Must have admin rights to Repository."))
    assert (error.kind, error.status, error.call) == ("forbidden", 403, "POST /repos/{r}/issues/*/comments")


def test_the_label_of_a_review_1_is_named_as_such() -> None:
    error = failed_request(
        refusing(403, "Must have admin rights to Repository."), path=f"/repos/{REPO}/issues/7/labels"
    )
    assert ops.refused_text(error).startswith(
        "GitHub refused the request: POST /repos/{r}/issues/*/labels answered HTTP 403 (forbidden)"
    )


def test_the_failure_names_the_call_the_status_and_github_s_message() -> None:
    error = failed_request(refusing(403, "Must have admin rights to Repository."))
    failed = ops.failure(error)
    assert failed.code == "upstream_error"
    assert failed.message == (
        "GitHub refused the request: POST /repos/{r}/issues/*/comments answered HTTP 403 (forbidden): Must have admin"
        " rights to Repository."
    )


def test_a_422_names_github_s_errors() -> None:
    def handle(_request: httpx.Request) -> httpx.Response:
        body = {"message": "Validation Failed", "errors": [{"message": "body is too long", "field": "body"}]}
        return httpx.Response(422, json=body)

    failed = ops.failure(failed_request(handle))
    assert failed.message == (
        "GitHub refused the request: POST /repos/{r}/issues/*/comments answered HTTP 422 (unprocessable): Validation"
        " Failed; body is too long; field:body."
    )


def test_a_refusal_without_a_status_or_a_message_still_names_what_is_known() -> None:
    assert ops.refused_text(GitHubError("invalid_response")) == (
        "GitHub refused the request: a request answered no HTTP status (invalid_response)."
    )


def test_a_page_limit_of_a_list_names_its_call() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=[], headers={"link": f'<https://api.mock{request.url.path}?page=2>; rel="next"'}
        )

    async def main() -> GitHubError:
        async with client_of(handle) as client:
            with pytest.raises(GitHubError) as raised:
                await client.items(COMMENTS, max_pages=2)
        return raised.value

    error = asyncio.run(main())
    assert (error.kind, error.call) == ("invalid_response", "GET /repos/{r}/issues/*/comments")


def test_secrets_and_controls_in_github_s_message_never_pass() -> None:
    token = "ghp_" + "A" * 36
    error = GitHubError("forbidden", status=403, message=f"bad\ncredential {token} é", call="POST /repos/{r}/x")
    text = ops.refused_text(error)
    assert token not in text
    assert "[masked]" in text
    assert message_text(text) == text  # printable ASCII within the contract


def test_a_long_message_is_cut_to_the_contract() -> None:
    text = ops.refused_text(GitHubError("conflict", status=409, message="x " * 2000, call="PUT /repos/{r}/y"))
    assert len(text) == ops.REFUSED_MAX
    assert text.endswith("...")
    assert message_text(text) == text


def test_retryable_sso_and_access_refusals_keep_their_own_answers() -> None:
    assert ops.failure(GitHubError("server_error", status=502, retryable=True, call="GET /x")).retryable
    assert ops.failure(GitHubError("forbidden", status=403, sso=True, call="GET /x")).message == ops.SSO_REQUIRED
    assert ops.failure(GitHubError("not_found", status=404, call="GET /x")).code == "not_found"


def test_the_log_line_names_what_is_unknown_as_none() -> None:
    ctx: Any = SimpleNamespace(operation=SimpleNamespace(id="op"))
    assert ops.refused_line(ctx, GitHubError("invalid_response")) == (
        "runner.github github_refused operation_id=op type=none call=none status=none kind=invalid_response at=none\n"
    )


def test_the_executor_fails_with_the_refusal_and_logs_it(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = refusing(403, "Must have admin rights to Repository.")

    @asynccontextmanager
    async def data_client(*_args: Any) -> AsyncIterator[GitHubClient]:
        async with client_of(handle) as client:
            yield client

    monkeypatch.setattr(ops, "data_client", data_client)

    async def body(_ctx: Any, client: GitHubClient) -> dict[str, Any]:
        await client.request("POST", COMMENTS, body={"body": "x"})
        return {}

    log: list[str] = []
    ctx = SimpleNamespace(
        params={"repo": REPO, "number": 7},
        data={},
        operation=SimpleNamespace(id="op", type="github.comment"),
        context=SimpleNamespace(log=SimpleNamespace(write=log.append)),
    )
    run = ops.executor(body)

    async def main() -> dict[str, Any]:
        return await run(cast(Any, ctx))

    with pytest.raises(OperationFailed) as raised:
        asyncio.run(main())
    assert raised.value.code == "upstream_error"
    assert raised.value.message is not None
    assert raised.value.message.startswith("GitHub refused the request: POST /repos/{r}/issues/*/comments answered")
    assert len(log) == 1
    assert log[0].startswith(
        "runner.github github_refused operation_id=op type=github.comment call=POST_/repos/{r}/issues/*/comments"
        " status=403 kind=forbidden at=client."
    )
