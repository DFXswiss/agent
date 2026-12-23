"""U-RUN-github (ADR-681 section 3: every `github.*` path acts for a company account's GitHub App): a retried
`github.rebase` of an App that takes the commits an earlier attempt wrote, `github.list_repositories` over every
installation of the App, and the installation tokens' locks per token key (a mint for one repository never waits for
another).

Stand-ins answer GitHub where a whole round would only repeat `test_rebase.py`; the listing runs through the pipeline
against the GitHub double. The App's key pair is generated per test session (test-only)."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.github import app, ops, rebase, stand_in
from agent_runner.github.client import GitHubClient, GitHubError, RateGate
from agent_runner.subagents import guest_features

from ..credentials.identity_kit import ORG_A, identity_body, operation_of
from ..credentials.kit import ALICE
from .conftest import OTHER_TOKEN, PUBLIC, REPO
from .run10_kit import R10, run10
from .test_app_pipeline import BOT, HIDDEN, Kit, app_body, app_world

A, B, C, D, E = "a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 40


def mock_client(answer: Callable[[httpx.Request], Any]) -> GitHubClient:
    return GitHubClient(
        api_url="https://api.mock",
        web_url=PUBLIC,
        token="ghs_x",
        wall=lambda: 1_800_000_000.0,
        sleep=asyncio.sleep,
        gate=RateGate(),
        transport=httpx.MockTransport(answer),
    )


# --- (2) a retried rebase -----------------------------------------------------------------------------------


def commit_answer(parents: list[str], tree: str, message: Any) -> dict[str, Any]:
    return {"parents": [{"sha": sha} for sha in parents], "tree": {"sha": tree}, "message": message}


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        # the branch is still at the head the pre-check saw, or gone: nothing was written before
        ({"ref": (200, {"object": {"sha": A}})}, {}),
        ({"ref": (404, {})}, {}),
        # two commits an earlier attempt wrote onto the tip B
        (
            {
                "ref": (200, {"object": {"sha": D}}),
                D: (200, commit_answer([C], "1" * 40, "Second.")),
                C: (200, commit_answer([B], "2" * 40, "First.")),
            },
            {(C, "1" * 40, "Second."): D, (B, "2" * 40, "First."): C},
        ),
        # a merge commit, an odd message or a commit GitHub cannot read ends the line
        ({"ref": (200, {"object": {"sha": D}}), D: (200, commit_answer([B, C], "1" * 40, "Merge."))}, {}),
        ({"ref": (200, {"object": {"sha": D}}), D: (200, commit_answer([C], "1" * 40, None))}, {}),
        (
            {"ref": (200, {"object": {"sha": D}}), D: (200, commit_answer([C], "1" * 40, "Second.")), C: (404, {})},
            {(C, "1" * 40, "Second."): D},
        ),
    ],
)
def test_the_commits_an_earlier_attempt_wrote(answers: dict[str, Any], expected: dict[Any, str]) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        key = "ref" if "/git/ref/" in request.url.path else request.url.path.rsplit("/", 1)[1]
        status, data = answers[key]
        return httpx.Response(status, json=data)

    async def main() -> dict[tuple[str, str, str], str]:
        async with mock_client(answer) as client:
            return await rebase.written_before(client, REPO, "work", A, B)

    assert asyncio.run(main()) == expected


def test_a_line_longer_than_a_rebase_and_a_failing_read() -> None:
    def endless(request: httpx.Request) -> httpx.Response:
        if "/git/ref/" in request.url.path:
            return httpx.Response(200, json={"object": {"sha": D}})
        return httpx.Response(200, json=commit_answer([D], "1" * 40, "Again."))  # never reaches the tip

    def failing(request: httpx.Request) -> httpx.Response:
        if "/git/ref/" in request.url.path:
            return httpx.Response(200, json={"object": {"sha": D}})
        return httpx.Response(502, json={})

    async def main() -> None:
        async with mock_client(endless) as client:
            assert await rebase.written_before(client, REPO, "work", A, B) == {(D, "1" * 40, "Again."): D}
        async with mock_client(failing) as client:
            with pytest.raises(GitHubError):
                await rebase.written_before(client, REPO, "work", A, B)

    asyncio.run(main())


def test_a_replayed_commit_of_an_app_takes_the_one_an_earlier_attempt_wrote() -> None:
    posted: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        posted.append(request.url.path)
        return httpx.Response(201, json={"sha": E})

    ctx: Any = SimpleNamespace(params={"repo": REPO}, data={"commit": {"signing": "github"}})
    item = {"commit": {"message": "Second."}}

    async def main() -> None:
        async with mock_client(answer) as client:
            before = {(C, B, "Second."): D}
            assert await rebase._replay(ctx, client, item, parent=C, tree=B, before=before) == D
            assert posted == []  # no new commit (the tree is written before, `commit.upload_tree`)
            assert await rebase._replay(ctx, client, item, parent=A, tree=B, before=before) == E
            assert posted[-1] == f"/repos/{REPO}/git/commits"  # another parent: a new commit

    asyncio.run(main())


# --- (3) every installation ------------------------------------------------------------------------------


def test_the_repositories_of_every_installation_of_the_app_once(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    data = copy.deepcopy(app_world())
    data["installations"].append(
        {"id": 42, "account": "other-org", "app_id": 77, "repositories": [HIDDEN, REPO]}  # `hello` twice
    )
    github = start_github(world=data)

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company(installations=[{"id": 42, "account": "other-org"}])
        plain = identity_body(login="other-user", user_id=102, token=OTHER_TOKEN)
        token_record = kit.hub.add(plain, owner=ORG_A, kind="org")
        sid = await kit.started()
        listed = await r.run(sid, "github.list_repositories", {"github_identity": company})
        assert listed.state == "succeeded", listed.answer
        assert listed.result is not None
        assert [(item["repo"], item["allowed"]) for item in listed.result["repositories"]] == [
            (REPO, True),
            (HIDDEN, False),
            ("octo-org/second", False),
        ]
        data_of = {"github_identity": token_record, "identity_owner": ORG_A, "identity_kind": "org"}
        operation = operation_of(ALICE, "github.list_repositories")
        with pytest.raises(ops.NotConnected):  # a token record is no App
            await ops.app_installation_lists(
                kit.env.context, operation, {**data_of, "identity_primary": False}, "/installation/repositories", "x"
            )

    run10(store_dsn, github, tmp_path, body)
    paths = github.paths()
    assert "POST /app/installations/41/access_tokens" in paths
    assert "POST /app/installations/42/access_tokens" in paths
    assert paths.count("GET /app/installations") == 1


def test_every_installation_is_named_once_and_an_odd_list_is_refused() -> None:
    found = app.app_of(app_body(installations=[{"id": 42, "account": "other-org"}]))
    assert found is not None
    answers = [[{"id": 41}, {"id": 42}], [5]]

    def answer(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answers.pop(0))

    async def main() -> None:
        async with mock_client(answer) as client:
            assert await app.AppTokens().every(client, found) == [42, 41]
            with pytest.raises(GitHubError, match="invalid_response"):
                await app.AppTokens().every(client, found)

    asyncio.run(main())


# --- (4) a lock per token key -----------------------------------------------------------------------------


def test_a_mint_never_waits_for_another_repository_and_one_key_mints_once() -> None:
    """The mint for `hello` is held until the mint for `second` has answered: with one lock for every token this would
    never end. Two uses of the same key at once mint one token."""
    found = app.app_of(app_body(installations=[{"id": 41, "account": "octo-org"}]))
    assert found is not None
    second_done = asyncio.Event()
    minted: list[str] = []

    async def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":  # the installation's permissions
            return httpx.Response(200, json={"id": 41, "permissions": {"contents": "write", "metadata": "read"}})
        name = json.loads(request.content).get("repositories", ["*"])[0]  # "*": a token of the whole installation
        minted.append(name)
        if name == "hello":
            await second_done.wait()
        else:
            second_done.set()
        return httpx.Response(201, json={"token": f"ghs_{name}_{len(minted)}", "expires_at": "2027-01-15T09:00:00Z"})

    async def main() -> None:
        tokens = app.AppTokens()
        async with mock_client(answer) as client:
            now = 1_800_000_000.0
            hello = app.Scope("github.commit", REPO)
            first, again, second = await asyncio.wait_for(
                asyncio.gather(
                    tokens.grant(client, found, hello, now),
                    tokens.grant(client, found, hello, now),
                    tokens.grant(client, found, app.Scope("github.commit", "octo-org/second"), now),
                ),
                timeout=10,
            )
            assert first.token == again.token  # one mint for the key
            assert second.token != first.token
            explicit = await tokens.grant(client, found, app.Scope(None, None), now, installation=41)
            assert explicit.installation_id == 41

    asyncio.run(main())
    assert sorted(minted) == ["*", "hello", "second"]  # `hello` once for its two uses


# --- (5) the moved-target check reads ---------------------------------------------------------------------


def test_the_moved_target_check_of_an_app_mints_a_token_without_contents_write() -> None:
    """The moved-target check opens its client of a repository for the task's stand-in scoped to a reading type
    (`ops.on_repo(operation, repo, ops.READ_PULLS)`, `moved_target._github`): the App's installation grants `contents:
    write`, yet the token minted for the check holds only `pull_requests: read` of that one repository."""
    found = app.app_of(app_body(installations=[{"id": 41, "account": "octo-org"}]))
    assert found is not None
    granted = {"contents": "write", "pull_requests": "write", "issues": "write", "metadata": "read"}
    bodies: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":  # the installation's permissions
            return httpx.Response(200, json={"id": 41, "permissions": granted})
        bodies.append(json.loads(request.content))
        return httpx.Response(201, json={"token": "ghs_read", "expires_at": "2027-01-15T09:00:00Z"})

    standing = SimpleNamespace(type=stand_in.STAND_IN_TYPE, params={})

    async def main() -> None:
        async with mock_client(answer) as client:
            scope = app.scope_of(ops.on_repo(standing, REPO, ops.READ_PULLS))
            await app.AppTokens().grant(client, found, scope, 1_800_000_000.0)

    asyncio.run(main())
    assert bodies == [{"repositories": ["hello"], "permissions": dict(app.PULLS)}]
    assert "contents" not in bodies[0]["permissions"]


# --- GitHub's refusals of a mint (ADR-681 section 2) ---------------------------------------------------------

NOT_ACCESSIBLE = "There is at least one repository that does not exist or is not accessible to the parent installation."
NOT_GRANTED = "The permissions requested are not granted to this installation."


def test_githubs_refusals_of_a_mint_are_told_apart() -> None:
    assert app.refusal(GitHubError("not_found")) == app.REFUSED_REPOSITORY
    assert app.refusal(GitHubError("unprocessable", message=NOT_ACCESSIBLE)) == app.REFUSED_REPOSITORY
    assert app.refusal(GitHubError("unprocessable", message=NOT_GRANTED)) == app.REFUSED_PERMISSIONS
    assert app.refusal(GitHubError("unprocessable", message="Validation Failed")) is None
    assert app.refusal(GitHubError("server_error")) is None


def installation_answers(mints: list[tuple[int, str]], permissions: list[dict[str, str]]) -> Callable[..., Any]:
    """Answers of a listed installation 41 (its permissions, in turn) and of the mints (status and message)."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"id": 41, "permissions": permissions.pop(0)})
        status, message = mints.pop(0)
        if status == 201:
            return httpx.Response(201, json={"token": "ghs_new", "expires_at": "2027-01-15T09:00:00Z"})
        return httpx.Response(status, json={"message": message})

    return answer


@pytest.mark.parametrize(
    ("mints", "outcome"),
    [
        # the installation granted less since it was read: fresh permissions, and the second mint passes
        ([(422, NOT_GRANTED), (201, "")], "ghs_new"),
        # it no longer reaches the repository, twice: not installed
        ([(422, NOT_ACCESSIBLE), (422, NOT_ACCESSIBLE)], "not_installed"),
        # the installation is gone, then the repository is refused: not installed
        ([(404, "Not Found"), (422, NOT_ACCESSIBLE)], "not_installed"),
        # the permissions are refused twice: GitHub's refusal is passed on
        ([(422, NOT_GRANTED), (422, NOT_GRANTED)], "unprocessable"),
        # any other 422 is no refusal of the installation: passed on at once
        ([(422, "Validation Failed")], "unprocessable"),
    ],
)
def test_a_refused_mint_drops_the_kept_installation_and_tries_once_more(
    mints: list[tuple[int, str]], outcome: str
) -> None:
    found = app.app_of(app_body(installations=[{"id": 41, "account": "octo-org"}]))
    assert found is not None
    asked = [dict(item) for item in [{"contents": "write", "metadata": "read"}, {"contents": "read"}]]
    queue = list(mints)

    async def main() -> str:
        tokens = app.AppTokens()
        async with mock_client(installation_answers(queue, asked)) as client:
            try:
                grant = await tokens.grant(client, found, app.Scope("github.commit", REPO), 1_800_000_000.0)
            except app.NotInstalled:
                assert tokens.granted == {}  # dropped, so the next use reads the installation again
                return "not_installed"
            except GitHubError as error:
                return error.kind
            return grant.token

    assert asyncio.run(main()) == outcome
    assert queue == []


def test_a_listed_installation_that_is_gone_is_not_installed() -> None:
    found = app.app_of(app_body(installations=[{"id": 41, "account": "octo-org"}]))
    assert found is not None
    answers = [(404, {"message": "Not Found"}), (502, {})]

    def answer(_request: httpx.Request) -> httpx.Response:
        status, data = answers.pop(0)
        return httpx.Response(status, json=data)

    async def main() -> None:
        async with mock_client(answer) as client:
            with pytest.raises(app.NotInstalled) as missing:
                await app.AppTokens().installation(client, found, REPO, 1_800_000_000.0)
            assert (missing.value.repo, missing.value.slug) == (REPO, found.slug)
            with pytest.raises(GitHubError) as failed:  # any other failure stays what it is
                await app.AppTokens().installation(client, found, REPO, 1_800_000_000.0)
            assert failed.value.kind == "server_error"

    asyncio.run(main())


# --- an older guest (ADR-681 contract change) ------------------------------------------------------------


def test_a_guest_without_the_change_never_receives_a_bot_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """`guest_features.without_app_logins` and `answer_for`: a guest without `ADR-681.json` refuses the bot login of a
    company account's App in `github.list_identities`, so the App is left out of its list; a guest with the change gets
    it. Every other answer stays as it is."""
    app_entry = {"id": "x", "login": BOT, "owner_kind": "org"}
    person = {"id": "y", "login": "octo-user", "owner_kind": "user"}
    found = {"acting_user": ALICE, "current": "x", "identities": [app_entry, person]}
    listed = {"status": "succeeded", "result": found}
    older = guest_features.without_app_logins(listed)
    assert older["result"] == {"acting_user": ALICE, "current": "x", "identities": [person]}
    other = {"status": "succeeded", "result": {"commit_sha": A}}
    failed = {"status": "failed", "error": {"code": "not_found"}}
    assert guest_features.without_app_logins(other) == other
    assert guest_features.without_app_logins(failed) == failed
    assert guest_features.APP_LOGINS.name == "ADR-681"
    changes: dict[str, list[str]] = {"vm-old": [], "vm-new": ["ADR-681", "FIX-03", "HOT-52-waiting", "SHA256-REPOS"]}

    async def current_guest(_db: Any, vm_id: str | None, version: Any = guest_features.CURRENT) -> bool:
        return vm_id is None or guest_features.supports(("0.32.0", changes[vm_id]), version)

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    nothing: Any = None
    assert asyncio.run(guest_features.answer_for(nothing, "vm-old", listed))["result"]["identities"] == [person]
    assert asyncio.run(guest_features.answer_for(nothing, "vm-new", listed)) == listed
