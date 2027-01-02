"""U-RUN-github (ADR-681 section 2): `agent_runner.github.app` - the App JWT, the App form of a record, the permissions
per operation type, the operation's scope, and the installation tokens (`AppTokens`) against the GitHub double (every
answer GitHub gives: an installation found, listed, missing, refused; a token minted, cached, renewed, refused) and a
mock transport for the answers the double never gives (odd bodies).

The App's key pair is generated per test session (a test-only key, never a real one)."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from agent_runner.github import app, ops
from agent_runner.github.client import GitHubClient, GitHubError, GitHubResponse, RateGate
from agent_runner.github.executors import EXECUTORS
from tests.platform.contracts import app_form

from .conftest import PUBLIC, REPO, GitHub, seed

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
PUBLIC_PEM = (
    KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
)
NOW = 1_800_000_000.0
APP_ID = 77
CLIENT = "Iv23.octo"
SLUG = "octo-agent"
BOT_ID = 4242


def pem_block(content: str) -> str:
    """A PEM block of the private-key label around `content` (built, so no key block stands in the source)."""
    label = "PRIVATE" + " KEY"
    return f"-----BEGIN {label}-----\n{content}\n-----END {label}-----\n"


def app_world(installation: dict[str, Any] | None = None) -> dict[str, Any]:
    """The RUN-09 world with the App `octo-agent` (77) installed on `octo-org` for `hello` and `second` (41)."""
    data = seed()
    spec = {"id": APP_ID, "slug": SLUG, "client_id": CLIENT, "owner": "octo-org", "bot_id": BOT_ID}
    data["apps"] = [{**spec, "public_key": PUBLIC_PEM}]
    data["installations"].append(
        installation or {"id": 41, "account": "octo-org", "app_id": APP_ID, "repositories": [REPO, "octo-org/second"]}
    )
    return data


def body(**app_fields: Any) -> dict[str, Any]:
    """A record body in the App form."""
    return {
        "source": "app",
        "login": f"{SLUG}[bot]",
        "user_id": BOT_ID,
        "scopes": [],
        "created_at": "2026-12-05T10:00:00.000Z",
        "app": {"app_id": APP_ID, "client_id": CLIENT, "slug": SLUG, "private_key": PEM.decode(), "installations": []}
        | app_fields,
    }


def the_app(**app_fields: Any) -> app.App:
    found = app.app_of(body(**app_fields))
    assert found is not None
    return found


def jwt_client(github: GitHub, found: app.App) -> GitHubClient:
    return GitHubClient(
        api_url=github.url,
        web_url=PUBLIC,
        token=app.jwt_of(found, github.clock()),
        wall=github.clock,
        sleep=asyncio.sleep,
        gate=RateGate(),
    )


def mocked(answer: Callable[[httpx.Request], httpx.Response]) -> GitHubClient:
    return GitHubClient(
        api_url="https://api.mock",
        web_url="https://github.mock",
        token="jwt",
        wall=lambda: NOW,
        sleep=asyncio.sleep,
        gate=RateGate(),
        transport=httpx.MockTransport(answer),
    )


def claims(token: str) -> dict[str, Any]:
    part = token.split(".")[1]
    found: dict[str, Any] = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    return found


# --- JWT and token answers ----------------------------------------------------------------------------


def test_a_jwt_is_signed_once_per_key_and_period(monkeypatch: pytest.MonkeyPatch) -> None:
    signed: list[tuple[str, float]] = []
    real = app.app_jwt

    def counted(issuer: str, key: bytes, now: float) -> str:
        signed.append((issuer, now))
        return real(issuer, key, now)

    monkeypatch.setattr(app, "app_jwt", counted)
    app._kept_jwt.cache_clear()
    start = float(int(NOW) // app.JWT_KEEP_S * app.JWT_KEEP_S)
    last = start + app.JWT_KEEP_S - 0.001
    first = app.jwt_of(the_app(), start)
    assert app.jwt_of(the_app(), last) == first
    assert signed == [(CLIENT, start)]
    # issued in the past and valid for at least five minutes more at the end of its period
    assert claims(first)["iat"] < start
    assert claims(first)["exp"] - last >= 300
    assert app.jwt_of(the_app(), start + app.JWT_KEEP_S) != first  # the next period signs again
    app.jwt_of(the_app(client_id="Iv23.other"), start)  # and so does another App
    assert [issuer for issuer, _ in signed] == [CLIENT, CLIENT, "Iv23.other"]
    broken = app.App(APP_ID, SLUG, pem_block("AAAA"), (), "b", 1)
    for _ in range(2):  # a key that cannot sign is refused every time
        with pytest.raises(app.AppKeyInvalid):
            app.jwt_of(broken, start)


def test_the_jwt_names_the_client_id_or_the_app_id_and_lives_ten_minutes() -> None:
    token = app.app_jwt("Iv23.octo", PEM, NOW)
    assert claims(token) == {"iat": int(NOW) - 60, "exp": int(NOW) + 540, "iss": "Iv23.octo"}
    assert claims(app.jwt_of(the_app(), NOW))["iss"] == CLIENT
    without = app.app_of({**body(), "app": {k: v for k, v in body()["app"].items() if k != "client_id"}})
    assert without is not None
    assert (without.client_id, without.issuer, claims(app.jwt_of(without, NOW))["iss"]) == (None, "77", "77")
    other = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    with pytest.raises(ValueError, match="not an RSA key"):
        app.app_jwt("x", other, NOW)
    broken = app.App(APP_ID, SLUG, pem_block("AAAA"), (), "b", 1)
    with pytest.raises(app.AppKeyInvalid):
        app.jwt_of(broken, NOW)
    with pytest.raises(app.AppKeyInvalid):
        app.jwt_of(app.App(APP_ID, SLUG, "ä", (), "b", 1), NOW)


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"expires_at": "2027-01-15T09:00:00Z"},
        {"token": "", "expires_at": "2027-01-15T09:00:00Z"},
        {"token": "ghs_x"},
        {"token": "ghs_x", "expires_at": "soon"},
    ],
)
def test_an_odd_access_token_answer_is_invalid(data: Any) -> None:
    with pytest.raises(GitHubError, match="invalid_response"):
        app.expiry(GitHubResponse(201, data, httpx.Headers()))
    good = GitHubResponse(201, {"token": "ghs_x", "expires_at": "2027-01-15T09:00:00Z"}, httpx.Headers())
    assert app.expiry(good) == ("ghs_x", 1_800_003_600.0)


# --- the App form ---------------------------------------------------------------------------------------


def test_the_app_form_is_read_with_its_installations() -> None:
    found = the_app(installations=[{"id": 41, "account": "Octo-Org"}, {"id": 42, "account": "other"}])
    assert (found.app_id, found.slug, found.login, found.user_id) == (APP_ID, SLUG, f"{SLUG}[bot]", BOT_ID)
    assert (found.installation_of("octo-org"), found.installation_of("OTHER"), found.installation_of("x")) == (
        41,
        42,
        None,
    )
    assert app.is_app(body())
    assert not app.is_app({"token": "t"})
    largest = the_app(app_id=2**53 - 1, installations=[{"id": 2**53 - 1, "account": "a"}])  # the contract's largest
    assert (largest.app_id, largest.installations) == (2**53 - 1, ((2**53 - 1, "a"),))
    assert app.app_of({**body(), "user_id": 2**53 - 1}) is not None


@pytest.mark.parametrize(
    "changed",
    [
        {"source": "token"},
        {"token": "ghp_x"},
        {"signing_key": {}},
        {"app": "x"},
        {"login": 5},
        {"user_id": True},
        {"user_id": 0},
        {"user_id": 2**53},  # beyond the contract's largest ID
        {"login": "other[bot]"},
    ],
)
def test_a_body_that_is_not_the_app_form_is_none(changed: dict[str, Any]) -> None:
    assert app.app_of({**body(), **changed}) is None


@pytest.mark.parametrize(
    "fields",
    [
        {"app_id": 0},
        {"app_id": True},
        {"app_id": 2**53},  # beyond the contract's largest ID (2^53 - 1)
        {"installations": [{"id": 2**53, "account": "a"}]},
        {"owner": "octo-org"},  # a field the contract's `app` object does not have
        {"token": "ghs_x"},
        {"slug": "Bad"},
        {"slug": 5},
        {"private_key": 5},
        {"private_key": pem_block("AA")},  # shorter than 64
        {"private_key": "x" * 100},
        {"installations": "41"},
        {"installations": [{"id": 1, "account": "a"}] * 101},
        {"installations": ["41"]},
        {"installations": [{"id": 41}]},
        {"installations": [{"id": 0, "account": "a"}]},
        {"installations": [{"id": 41, "account": 5}]},
        {"installations": [{"id": 41, "account": "bad account"}]},
        {"client_id": 5},
        {"client_id": "bad id!"},
    ],
)
def test_an_app_form_that_does_not_fit_is_none(fields: dict[str, Any]) -> None:
    assert app.app_of(body(**fields)) is None


def test_the_app_form_is_read_as_the_contract_states_it() -> None:
    """Every valid case of the App form of `contracts/credentials/github.json` is an App and every invalid one - the
    built cases and the generated mutations, each of which the schema refuses (`tests/platform/contracts/
    test_github_app_form.py`) - is none (`tests/platform/contracts/app_form.py`)."""
    for name, case in app_form.VALID.items():
        assert app.app_of(case) is not None, name
    for name, case in app_form.every_invalid().items():
        assert app.app_of(case) is None, name


# --- permissions and scope ----------------------------------------------------------------------------


META = {"metadata": "read"}
SCOPES = {
    # exactly the endpoints each type's path calls, pre-check included (ADR-681 section 2): `GET /repos/{r}` needs
    # `metadata`; git refs, commits, trees, blobs, compare, contents, tarball and upload-pack `contents`; a pull, its
    # files, commits and reviews `pull_requests`; issues and their comments `issues` (a pull request's number
    # `pull_requests`); check runs `checks`; the combined status `statuses`; `PUT /pulls/{n}/merge` `contents: write`;
    # labels of a pull request `pull_requests: write`
    "github.create_branch": {**META, "contents": "write"},
    "github.commit": {**META, "contents": "write"},
    "github.push": {**META, "contents": "write"},
    "github.rebase": {**META, "contents": "write"},
    # the pull request first (`GET /pulls/{n}`), then git objects
    "github.merge_base": {**META, "contents": "write", "pull_requests": "read"},
    # the branch's tip, the open pull requests of the branch (`GET /pulls`), then the ref
    "github.delete_branch": {**META, "contents": "write", "pull_requests": "read"},
    "github.merge": {**META, "contents": "read", "pull_requests": "read"},  # ADR-1905: the device writes no merge
    "github.create_pull_request": {**META, "pull_requests": "write"},
    "github.update_pull_request": {**META, "pull_requests": "write"},
    # a comment on a number GitHub decides by `issues` (an issue) or `pull_requests` (a pull request), and so the state
    # of a pull request's number an issue update changes
    "github.comment": {**META, "issues": "write", "pull_requests": "write"},
    "github.create_issue": {**META, "issues": "write"},
    "github.update_issue": {**META, "issues": "write", "pull_requests": "write"},
    "github.list_issues": {**META, "issues": "read"},
    "github.get_issue": {**META, "issues": "read", "pull_requests": "read"},
    "github.get_pull_request": {**META, "pull_requests": "read"},
    "github.list_pull_requests": {**META, "pull_requests": "read"},
    "github.list_reviews": {**META, "pull_requests": "read"},
    "github.list_commits": {**META, "pull_requests": "read"},
    "github.get_checks": {**META, "checks": "read", "statuses": "read"},
    # runs, jobs and job logs `actions`; the re-run `actions: write` and the task's pull requests (`GET /pulls/{n}`)
    "github.get_job_logs": {**META, "actions": "read"},
    "github.rerun": {**META, "actions": "write", "pull_requests": "read"},
    # ADR-1259: the task's pull requests, the workflow file on the head and the dispatch
    "github.workflow_dispatch": {**META, "actions": "write", "contents": "read", "pull_requests": "read"},
    "github.checkout": {**META, "contents": "read"},
    "github.bundle": {**META, "contents": "read"},
    "github.list_repositories": META,
    "github.request_connection": META,
    "github.list_identities": META,
}


READERS = {
    ops.READ_PULLS: {**META, "pull_requests": "read"},  # `GET /pulls/{n}`: outcomes, the moved-target check
    # `GET /pulls/{n}` and a git ref: the fork watch, the conflict watch
    ops.READ_CONTENTS: {**META, "contents": "read", "pull_requests": "read"},
    ops.READ_REFS: {**META, "contents": "read"},  # a git ref alone: an upstream's tip
}
REVIEW = "EN:\nA review.\n\n<!-- A38-REVIEW:v1 -->\n```json\n{}\n```\n<!-- /A38-REVIEW:v1 -->\n"
VARIANTS: list[tuple[str, dict[str, Any], frozenset[str]]] = [
    ("github.get_pull_request", {"brief": True}, app.BRIEF),
    ("github.get_pull_request", {}, app.BRIEF),  # brief is the default
    ("github.get_pull_request", {"brief": False}, frozenset()),
    ("github.list_issues", {"brief": True}, frozenset()),
    ("github.create_pull_request", {"body": "EN:\nA change."}, app.TEXT),
    ("github.update_pull_request", {"body": "EN:\nA change."}, app.TEXT),
    ("github.update_pull_request", {"title": "A change"}, frozenset()),
    ("github.get_job_logs", {"run_id": 9001}, frozenset()),
    ("github.get_job_logs", {"number": 1}, frozenset({"pull_requests"})),
    ("github.get_job_logs", {"ref": "main"}, frozenset({"contents"})),
    ("github.comment", {"body": "Done."}, frozenset()),
    ("github.comment", {"body": "Done.", "a38_review": True}, app.REVIEW),
    ("github.comment", {"body": REVIEW}, app.REVIEW),  # the review marker alone makes it a review
]


def test_the_permissions_of_each_type_narrowed_to_the_installation() -> None:
    assert set(SCOPES) == set(EXECUTORS)  # every type of the executors has its row
    for name in EXECUTORS:
        assert app.wanted(name) == SCOPES[name], name
    for reader, wants in READERS.items():  # each background reader: exactly its path's reads
        assert app.wanted(reader) == wants, reader
    assert app.wanted("github.keeper_merge") == META  # the branch keeper's merge left with ADR-1316 P9a
    assert app.wanted(None) == META
    assert app.wanted("github.push", frozenset({"workflows"}))["workflows"] == "write"
    # an A38 review comment is always on a pull request: `pull_requests: write` and its reads, no `issues`
    assert app.wanted("github.comment", reads=app.REVIEW) == {**META, "pull_requests": "write", "contents": "read"}
    review_reads = {"contents": "read", "pull_requests": "read"}  # only a comment drops `issues` for a review
    assert app.wanted("github.create_issue", reads=app.REVIEW) == {**SCOPES["github.create_issue"], **review_reads}
    for op_type, params, reads in VARIANTS:  # what the parameters add to read
        found = app.scope_of(SimpleNamespace(type=op_type, params={"repo": REPO, **params}))
        assert found.reads == reads, (op_type, params)
    for params in ({"draft": False}, {"draft": True}, {"title": "A change"}):  # what the parameters add to write
        found = app.scope_of(SimpleNamespace(type="github.update_pull_request", params={"repo": REPO, **params}))
        # only `draft` true writes on the device; `draft` false is the hub's Ready (WP-29b, ADR-1939)
        assert found.extra == (app.DRAFT if params.get("draft") is True else frozenset()), params
    assert app.writes_of("github.comment", {"draft": False}) == frozenset()  # only a pull request's draft change
    with app.reading("checks"):  # what the running block adds (the gates of `github.merge`)
        assert app.scope_of(SimpleNamespace(type="github.merge", params={"repo": REPO})).reads == {"checks"}
    granted = {"contents": "read", "pull_requests": "write", "metadata": "read", "issues": 5}
    assert app.narrowed(app.wanted("github.merge", reads=frozenset({"pull_requests"})), granted) == {
        "contents": "read",
        "metadata": "read",
        "pull_requests": "read",
    }
    assert app.narrowed({"contents": "read"}, {"contents": "admin"}) == {"contents": "read"}
    assert app.may_write({"contents": "write"})
    assert app.may_write({"contents": "admin"})
    assert not app.may_write({"contents": "read"})
    assert not app.may_write({})


def test_the_scope_of_an_operation_and_its_widening() -> None:
    op = SimpleNamespace(type="github.push", params={"repo": REPO})
    assert app.scope_of(op) == app.Scope("github.push", REPO)
    assert app.scope_of(SimpleNamespace(type="github.push", params={"repo": "not a repo"})).repo is None
    assert app.scope_of(SimpleNamespace(type=5, params=[])) == app.Scope(None, None)
    assert app.scope_of(None) == app.Scope(None, None)
    with app.widened("workflows"):
        assert app.scope_of(op).extra == frozenset({"workflows"})
        with app.widened("statuses"):
            assert app.scope_of(op).extra == frozenset({"workflows", "statuses"})
        assert app.scope_of(op).extra == frozenset({"workflows"})
    assert app.scope_of(op).extra == frozenset()


def test_the_tokens_live_on_the_settings_once() -> None:
    settings = SimpleNamespace()
    first = app.tokens_for(settings)
    assert app.tokens_for(settings) is first


# --- installation tokens against the double -------------------------------------------------------------


def test_an_installation_is_looked_up_once_and_a_missing_one_is_not_installed(
    start_github: Callable[..., GitHub],
) -> None:
    github = start_github(world=app_world())
    found = the_app()

    async def main() -> None:
        tokens = app.AppTokens()
        async with jwt_client(github, found) as client:
            number, granted = await tokens.installation(client, found, REPO, NOW)
            assert (number, granted["contents"]) == (41, "write")
            assert await tokens.installation(client, found, REPO, NOW) == (41, granted)  # kept
            assert await tokens.installation(client, found, REPO, NOW + app.INSTALLATION_TTL_S) == (41, granted)
            with pytest.raises(app.NotInstalled) as missing:
                await tokens.installation(client, found, "octo-org/hidden", NOW)
            assert (missing.value.repo, missing.value.slug) == ("octo-org/hidden", SLUG)

    asyncio.run(main())
    lookups = [path for path in github.paths() if path.endswith("/installation")]
    assert lookups == [f"GET /repos/{REPO}/installation"] * 2 + ["GET /repos/octo-org/hidden/installation"]


def test_a_listed_installation_reads_its_permissions_once(start_github: Callable[..., GitHub]) -> None:
    github = start_github(world=app_world())
    found = the_app(installations=[{"id": 41, "account": "octo-org"}])

    async def main() -> None:
        tokens = app.AppTokens()
        async with jwt_client(github, found) as client:
            assert (await tokens.installation(client, found, REPO, NOW))[0] == 41
            assert (await tokens.installation(client, found, "octo-org/second", NOW))[0] == 41

    asyncio.run(main())
    assert github.paths().count("GET /app/installations/41") == 1
    assert not any(path.endswith("/installation") for path in github.paths())


def test_a_lookup_that_fails_otherwise_is_passed_on(start_github: Callable[..., GitHub]) -> None:
    github = start_github(world=app_world())
    github.faults({"route": "GET /repos/{owner}/{repo}/installation", "kind": "error", "status": 502})
    found = the_app()

    async def main() -> None:
        async with jwt_client(github, found) as client:
            with pytest.raises(GitHubError) as failed:
                await app.AppTokens().installation(client, found, REPO, NOW)
            assert failed.value.kind == "server_error"

    asyncio.run(main())


@pytest.mark.parametrize(
    "answer",
    [
        {"id": 41},
        {"id": 0, "permissions": {}},
        {"permissions": {}},
        [],
    ],
)
def test_an_odd_installation_answer_is_invalid(answer: Any) -> None:
    async def main() -> None:
        async with mocked(lambda _request: httpx.Response(200, json=answer)) as client:
            with pytest.raises(GitHubError, match="invalid_response"):
                await app.AppTokens().installation(client, the_app(), REPO, NOW)

    asyncio.run(main())


def test_a_listed_installation_answered_with_another_id_is_invalid() -> None:
    found = the_app(installations=[{"id": 41, "account": "octo-org"}])

    async def main() -> None:
        async with mocked(lambda _request: httpx.Response(200, json={"id": 42, "permissions": {}})) as client:
            with pytest.raises(GitHubError, match="invalid_response"):
                await app.AppTokens().installation(client, found, REPO, NOW)

    asyncio.run(main())


def test_the_first_installation_of_a_use_without_repository(start_github: Callable[..., GitHub]) -> None:
    github = start_github(world=app_world())

    async def main() -> None:
        listed = the_app(installations=[{"id": 99, "account": "elsewhere"}])
        async with mocked(lambda _r: httpx.Response(500)) as unused:
            assert await app.AppTokens().first(unused, listed) == 99  # the record names one: no request
        found = the_app()
        async with jwt_client(github, found) as client:
            assert await app.AppTokens().first(client, found) == 41

    asyncio.run(main())


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        ([], "not_found"),
        ({"installations": []}, "invalid_response"),
        ([{"id": 0}], "invalid_response"),
        ([5], "invalid_response"),
    ],
)
def test_an_app_installed_nowhere_or_answered_oddly(answer: Any, kind: str) -> None:
    async def main() -> None:
        async with mocked(lambda _request: httpx.Response(200, json=answer)) as client:
            with pytest.raises(GitHubError) as failed:
                await app.AppTokens().first(client, the_app())
            assert failed.value.kind == kind

    asyncio.run(main())


def test_a_token_is_minted_narrowed_kept_renewed_and_dropped(start_github: Callable[..., GitHub]) -> None:
    github = start_github(world=app_world())
    found = the_app()
    commit = app.Scope("github.commit", REPO)

    async def main() -> None:
        tokens = app.AppTokens()
        async with jwt_client(github, found) as client:
            grant = await tokens.grant(client, found, commit, github.clock())
            assert (grant.installation_id, grant.expires) == (41, github.clock() + 3600)
            assert grant.token.startswith("ghs_")
            assert (await tokens.grant(client, found, commit, github.clock())).token == grant.token  # kept
            other = await tokens.grant(client, found, app.Scope("github.get_issue", REPO), github.clock())
            assert other.token != grant.token  # another permission set
            renewed = await tokens.grant(client, found, commit, grant.expires - app.TOKEN_MARGIN_S)
            assert renewed.token != grant.token  # renewed 5 minutes before it expires
            tokens.drop(renewed.token)
            tokens.drop("ghs_unknown")
            assert (await tokens.grant(client, found, commit, github.clock())).token not in (grant.token, renewed.token)
            whole = await tokens.grant(client, found, app.Scope(None, None), github.clock())
            assert whole.installation_id == 41

    asyncio.run(main())
    minted = [r["body"] for r in github.double.journal.records() if r["path"] == "/app/installations/41/access_tokens"]
    assert minted[:2] == [
        {"repositories": ["hello"], "permissions": {"contents": "write", "metadata": "read"}},
        {"repositories": ["hello"], "permissions": {"issues": "read", "metadata": "read", "pull_requests": "read"}},
    ]
    # no repository (`GET /installation/repositories`): `metadata` alone, not narrowed to a repository
    assert minted[-1] == {"permissions": {"metadata": "read"}}


def test_a_token_the_installation_cannot_mint_is_not_installed_and_other_failures_pass(
    start_github: Callable[..., GitHub],
) -> None:
    github = start_github(
        world=app_world({"id": 41, "account": "octo-org", "app_id": APP_ID, "repository_selection": "selected"})
    )
    found = the_app(installations=[{"id": 41, "account": "octo-org"}])

    async def main() -> None:
        async with jwt_client(github, found) as client:
            with pytest.raises(app.NotInstalled):  # listed for the owner, but the repository is not selected
                await app.AppTokens().grant(client, found, app.Scope("github.commit", REPO), github.clock())
            github.faults({"route": "POST /app/installations/{installation_id}/access_tokens", "kind": "error"})
            with pytest.raises(GitHubError):
                await app.AppTokens().grant(client, found, app.Scope("github.commit", REPO), github.clock())
            github.faults({"route": "POST /app/installations/{installation_id}/access_tokens", "kind": "error"})
            with pytest.raises(GitHubError):
                await app.AppTokens().grant(client, found, app.Scope(None, None), github.clock())

    asyncio.run(main())


def test_mint_without_narrowing_sends_no_body() -> None:
    seen: list[bytes] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.content)
        return httpx.Response(201, json={"token": "ghs_x", "expires_at": "2027-01-15T09:00:00Z"})

    async def main() -> None:
        async with mocked(answer) as client:
            assert await app.mint(client, 41) == ("ghs_x", 1_800_003_600.0)
            await app.mint(client, 41, repositories=["hello"])
            await app.mint(client, 41, permissions={"contents": "read"})

    asyncio.run(main())
    assert seen == [b"", b'{"repositories":["hello"]}', b'{"permissions":{"contents":"read"}}']
