"""U-RUN-github: `GitHubClient.upload_pack` (HOT-58): one Git fetch to the configured web host with the token as HTTP
Basic credential, never redirected, refusals classified as API answers; and the double's `git-upload-pack` route with
its access rules for a private repository."""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import httpx
import pytest

from agent_doubles.github import gitpack
from agent_runner.github import gitwire
from agent_runner.github.client import GitHubClient, GitHubError, RateGate

from .conftest import OTHER_TOKEN, REPO, TOKEN, GitHub

WEB = "https://github.example"
SHA = "0123456789abcdef0123456789abcdef01234567"


async def no_sleep(_seconds: float) -> None:
    return None


def client(handle: Any, token: str | None = TOKEN, web: str = WEB) -> GitHubClient:
    return GitHubClient(
        api_url="https://api.github.example",
        web_url=web,
        token=token,
        wall=lambda: 0.0,
        sleep=no_sleep,
        gate=RateGate(),
        transport=httpx.MockTransport(handle),
    )


def fetch(made: GitHubClient) -> tuple[int, bytes]:
    got = bytearray()

    async def write(data: bytes) -> None:
        got.extend(data)

    async def main() -> int:
        async with made:
            return await made.upload_pack(REPO, gitwire.fetch_request([SHA]), write)

    return asyncio.run(main()), bytes(got)


def test_the_fetch_carries_the_git_headers_and_the_token_as_basic_credential() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=b"answer")

    assert fetch(client(handle)) == (6, b"answer")
    (request,) = seen
    assert str(request.url) == f"{WEB}/{REPO}.git/git-upload-pack"
    assert request.headers["git-protocol"] == "version=2"
    assert request.headers["content-type"] == "application/x-git-upload-pack-request"
    assert request.headers["user-agent"].startswith("git/")
    assert request.headers["authorization"] == "Basic " + base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    assert request.content == gitwire.fetch_request([SHA])
    # without a token no credential is sent (a public repository); a plain callable may write
    seen.clear()
    plain = bytearray()

    async def main() -> None:
        async with client(handle, token=None) as made:
            await made.upload_pack(REPO, b"x", plain.extend)

    asyncio.run(main())
    assert "authorization" not in seen[0].headers
    assert bytes(plain) == b"answer"


@pytest.mark.parametrize(
    ("status", "kind"),
    [(301, "invalid_response"), (401, "unauthorized"), (404, "not_found"), (502, "server_error")],
)
def test_a_redirect_or_a_refusal_is_a_github_error(status: int, kind: str) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"location": "https://elsewhere.example/x"}, json={"message": "no"})

    with pytest.raises(GitHubError) as caught:
        fetch(client(handle))
    assert caught.value.kind == kind


def test_a_large_refusal_body_is_read_only_up_to_its_bound() -> None:
    sent: list[int] = []

    async def chunks() -> Any:
        for _ in range(64):
            sent.append(1)
            yield b"x" * 4096

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, content=chunks())

    with pytest.raises(GitHubError) as caught:
        fetch(client(handle))
    assert caught.value.kind == "not_found"
    assert len(sent) < 64  # stopped after the bound, not read to the end


def test_a_broken_connection_is_unreachable() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("gone")

    with pytest.raises(GitHubError) as caught:
        fetch(client(handle))
    assert (caught.value.kind, caught.value.retryable, caught.value.cause) == ("unreachable", True, "ReadError")


def _post(github: GitHub, repo: str, auth: str | None, body: bytes, protocol: str = "version=2") -> httpx.Response:
    headers = {"git-protocol": protocol, "content-type": "application/x-git-upload-pack-request"}
    if auth is not None:
        headers["authorization"] = auth
    return httpx.post(f"{github.url}/{repo}.git/git-upload-pack", content=body, headers=headers)


def _basic(token: str) -> str:
    return "Basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()


def test_the_double_serves_a_private_repository_only_to_a_token_that_reaches_it(start_github: Any) -> None:
    github: GitHub = start_github()
    main = github.double.world.repo("octo-org", "hello")
    assert main is not None
    assert main.private
    head = main.branch("main")
    assert head is not None
    body = gitwire.fetch_request([head])
    for auth in (None, "Bearer x", "Basic %%%", _basic("unknown"), "Basic " + base64.b64encode(b"\xff").decode()):
        answer = _post(github, REPO, auth, body)
        assert answer.status_code == 401, auth
        assert answer.headers["www-authenticate"] == 'Basic realm="GitHub"'
    assert _post(github, REPO, _basic(OTHER_TOKEN), body).status_code == 404  # no installation of other-user
    assert _post(github, "octo-org/nothing", _basic(TOKEN), body).status_code == 404
    served = _post(github, REPO, _basic(TOKEN), body)
    assert served.status_code == 200
    assert served.headers["content-type"] == "application/x-git-upload-pack-result"
    reader = gitwire.Answer(lambda _data: None)
    reader.feed(served.content)
    reader.close()
    assert github.failures() == []
    refused = _post(github, REPO, _basic(TOKEN), b"0000")
    assert refused.status_code == 400
    assert _post(github, REPO, _basic(TOKEN), body, protocol="version=1").status_code == 200
    assert len(github.failures()) == 2
    github.double.failures.clear()


def test_the_double_serves_a_public_repository_without_a_token_and_a_personal_token_by_its_reach(
    start_github: Any,
) -> None:
    data: dict[str, Any] = {
        "users": [
            {
                "login": "octo-user",
                "id": 101,
                "name": None,
                "email": None,
                "tokens": [{"token": "pat-hello", "kind": "classic", "scopes": ["repo"], "repositories": [REPO]}],
            }
        ],
        "repositories": [
            {"full_name": REPO, "branches": [{"name": "main", "commits": [{"files": {"a": "1\n"}}]}]},
            {"full_name": "octo-org/open", "private": False, "branches": [{"name": "main", "commits": [{}]}]},
        ],
    }
    github: GitHub = start_github(world=data)
    hello = github.double.world.repo("octo-org", "hello")
    public = github.double.world.repo("octo-org", "open")
    assert hello is not None
    assert public is not None
    open_head, hello_head = public.branch("main"), hello.branch("main")
    assert open_head is not None
    assert hello_head is not None
    assert _post(github, "octo-org/open", None, gitwire.fetch_request([open_head])).status_code == 200
    assert _post(github, REPO, _basic("pat-hello"), gitwire.fetch_request([hello_head])).status_code == 200
    unknown = _post(github, REPO, _basic("pat-hello"), gitwire.fetch_request([SHA]))
    assert unknown.content == gitpack.error(f"upload-pack: not our ref {SHA}")
    assert github.failures() == []
