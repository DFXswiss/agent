"""U-HUB-dfx-app (ADR-1759 sections 2 to 6): every refusal and failure path of the provider, the identity file and the
writer's tokens, against the inert double of `support.py`.

Covered: a client made before its binding was refused or went stale (no token after a refusal, a new verification
before a new token); every malformed authorization; a repository name out of form; a timeout, a broken transport and
an oversized answer; each status and form of the identity reads and of the mint; an unknown method; each form error of
`dfx_app.json`; and the writer's `drop` for a refused scope and for a token that is no longer kept.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app import shared, tokens
from agent_hub.dfx_app.identity import IdentityInvalid, parse
from agent_hub.dfx_app.provider import Authorization, DfxAppCredentials, DfxAppError, DfxAppProvider
from agent_hub.dfx_app.tokens import HubTokens, TokenUnavailable
from agent_hub.pulls.github_app import MAX_BODY_BYTES
from tests.platform.hub.dfx_app.support import HEAD, INSTALLATION, PRD, TENANT, Bindings, GitHub, provider

WRITE = {"contents": "write", "metadata": "read", "pull_requests": "write"}


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def github() -> GitHub:
    return GitHub()


@pytest.fixture
def made(github: GitHub, key: rsa.RSAPrivateKey) -> DfxAppProvider:
    return provider(github, key)


def _with(key: rsa.RSAPrivateKey, handler: Any) -> DfxAppProvider:
    return DfxAppProvider(
        DfxAppCredentials(INSTALLATION, key),
        identity_file.load(),
        tenant=TENANT,
        origin=PRD,
        binding=Bindings(),
        transport=httpx.MockTransport(handler),
        clock=lambda: 1_800_000_000.0,
    )


# --- a client made before its binding was refused or went stale ----------------------------------------------------


def test_a_client_made_before_a_refusal_gets_no_token_after_it(made: DfxAppProvider, github: GitHub) -> None:
    client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    github.installation["suspended_at"] = "2026-12-19T00:00:00Z"
    with pytest.raises(DfxAppError):
        made.verify()
    mints = len(github.mints())
    with pytest.raises(DfxAppError) as raised:
        client.request("GET", "/repos/DFXswiss/agent")
    assert raised.value.code == "installation_suspended"
    assert len(github.mints()) == mints
    assert not github.requests()


def test_a_client_whose_binding_went_stale_verifies_again_before_a_new_token(
    made: DfxAppProvider, github: GitHub
) -> None:
    client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    reads = [call.path for call in github.calls].count("/app")
    github.clock[0] += 3600  # the token is due and the binding is stale
    github.app["id"] = 1
    with pytest.raises(DfxAppError) as raised:
        client.request("GET", "/repos/DFXswiss/agent")
    assert raised.value.code == "identity_mismatch"
    assert [call.path for call in github.calls].count("/app") == reads + 1
    assert len(github.mints()) == 1
    assert not github.requests()


def test_the_writers_token_after_a_refusal_is_refused_too(made: DfxAppProvider, github: GitHub) -> None:
    hub_tokens = HubTokens(lambda: made)
    hub_tokens.token("DFXswiss/agent", WRITE, org=TENANT)
    github.app["slug"] = "other"
    with pytest.raises(DfxAppError):
        made.verify()
    with pytest.raises(TokenUnavailable) as raised:
        hub_tokens.token("DFXswiss/agent", WRITE, org=TENANT)
    assert raised.value.code == "identity_mismatch"


# --- malformed input ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "node"),
    [
        (("req", "DFXswiss/agent", 7, "abc"), None),
        (("req", "DFXswiss/agent", 0, HEAD), None),
        (("", "DFXswiss/agent", 7, HEAD), None),
        (("req", "DFXswiss/agent", 7, HEAD), "PR 1; drop"),
        (("req", "DFXswiss/agent", 7, HEAD), ""),
    ],
)
def test_a_malformed_authorization_is_refused(fields: tuple[str, str, int, str], node: str | None) -> None:
    request_id, repo, number, head = fields
    with pytest.raises(DfxAppError) as raised:
        Authorization(request_id, repo, number, head, node_id=node)
    assert raised.value.code == "authorization_mismatch"


@pytest.mark.parametrize("repo", ["no-slash", "DFXswiss/", "/agent", "DFX swiss/agent", "DFXswiss/.", "./agent"])
def test_a_repository_name_out_of_form_never_enters_the_scope(made: DfxAppProvider, github: GitHub, repo: str) -> None:
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("status.hub", repo, tenant=TENANT)
    assert raised.value.code == "repo_outside_scope"
    assert not github.mints()


def test_a_scope_before_any_verification_is_refused(made: DfxAppProvider, github: GitHub) -> None:
    """`drop` reads the scope without verifying; before the first verification there is no account to compare."""
    with pytest.raises(DfxAppError) as raised:
        made._scope("writer", "merge", "DFXswiss/agent", TENANT)
    assert raised.value.code == "unverified"
    assert not github.calls


def test_an_unknown_method_is_refused_before_a_request(made: DfxAppProvider, github: GitHub) -> None:
    client = made.role("reader").client("pulls.read", "DFXswiss/agent", tenant=TENANT)
    with pytest.raises(DfxAppError) as raised:
        client.request("TRACE", "/repos/DFXswiss/agent")
    assert raised.value.code == "path_refused"
    assert not github.requests()


# --- the transport --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "code"),
    [(httpx.ReadTimeout("slow"), "timeout"), (httpx.ConnectError("down"), "unreachable")],
)
def test_a_timeout_or_a_broken_transport_is_named(key: rsa.RSAPrivateKey, error: Exception, code: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(DfxAppError) as raised:
        _with(key, handler).verify()
    assert raised.value.code == code


def test_an_oversized_answer_is_refused(key: rsa.RSAPrivateKey) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b" " * (MAX_BODY_BYTES + 1))

    with pytest.raises(DfxAppError) as raised:
        _with(key, handler).verify()
    assert raised.value.code == "invalid_answer"


def test_an_oversized_answer_is_refused_before_it_is_read_whole(key: rsa.RSAPrivateKey) -> None:
    """The body is read piece by piece and refused as soon as it passes the bound, not after holding it whole."""
    pieces: list[int] = []

    def endless() -> Any:
        while True:
            pieces.append(1)
            yield b" " * 65536

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=endless())

    with pytest.raises(DfxAppError) as raised:
        _with(key, handler).verify()
    assert raised.value.code == "invalid_answer"
    assert len(pieces) <= MAX_BODY_BYTES // 65536 + 2


def test_an_answer_that_trickles_past_the_deadline_is_a_timeout(
    key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One deadline for the whole request, as the reader App's client has (`asyncio.timeout`): a body that keeps
    coming in small pieces ends with `timeout`, not after the httpx timeout of each piece."""
    from agent_hub.pulls.github_app import TIMEOUT_SECONDS  # noqa: PLC0415

    now = [0.0]
    monkeypatch.setattr("agent_hub.dfx_app.provider.time.monotonic", lambda: now[0])

    def trickle() -> Any:
        while True:
            now[0] += 10.0  # every piece comes well within its own timeout
            yield b" "

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=trickle())

    with pytest.raises(DfxAppError) as raised:
        _with(key, handler).verify()
    assert raised.value.code == "timeout"
    assert now[0] <= TIMEOUT_SECONDS + 20.0


def test_a_body_that_does_not_fit_its_encoding_is_an_invalid_answer(key: rsa.RSAPrivateKey) -> None:
    """A decoding error of httpx never leaves the provider: the reader records `invalid_answer` as with the reader
    App's client, instead of its pass ending on an unknown error."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not gzip", headers={"content-encoding": "gzip"})

    with pytest.raises(DfxAppError) as raised:
        _with(key, handler).verify()
    assert raised.value.code == "invalid_answer"


def test_an_absurd_rate_limit_reset_is_bounded(made: DfxAppProvider, github: GitHub) -> None:
    """`x-ratelimit-reset` is taken at most `MAX_WAIT_SECONDS` ahead, as the reader App's client takes it, so no
    reader's state is given a time outside any calendar."""
    from agent_hub.pulls.github_app import MAX_WAIT_SECONDS  # noqa: PLC0415

    github.answers[("GET", "/repos/DFXswiss/agent")] = (
        200,
        {},
        {"x-ratelimit-remaining": "10", "x-ratelimit-limit": "5000", "x-ratelimit-reset": "999999999999999"},
    )
    made.role("reader").client("pulls.read", "DFXswiss/agent", tenant=TENANT).request("GET", "/repos/DFXswiss/agent")
    reset_at = made.guard.reading("core", github.clock[0]).reset_at
    assert reset_at is not None
    assert reset_at <= github.clock[0] + MAX_WAIT_SECONDS


def test_the_apps_own_bucket_never_stands_for_the_installations_quota(made: DfxAppProvider, github: GitHub) -> None:
    """GitHub names the bucket of the App's JWT `core` as well: its answers (every mint) go into a reading of their own,
    and neither they nor the headers of a `401` replace the installation's, however late their window ends."""

    def rated(remaining: int, seconds: int, limit: int) -> httpx.Headers:
        reset = str(int(github.clock[0]) + seconds)
        named = {"x-ratelimit-resource": "core", "x-ratelimit-limit": str(limit), "x-ratelimit-reset": reset}
        return httpx.Headers({**named, "x-ratelimit-remaining": str(remaining)})

    now = github.clock[0]
    made._observe(rated(1541, 600, 7850))
    made._observe(rated(4900, 3000, 5000), app=True)
    made._observe(rated(59, 3600, 60), status=401)
    assert {name: made.guard.reading(name, now).remaining for name in made.guard.windows} == {
        "core": 1541,
        "graphql": None,
        "app": 4900,
    }
    assert made.guard.left_below(0.5, now)
    assert made.guard.admits(now)


# --- the identity reads ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "answer", "code", "refused"),
    [
        ("/app", httpx.Response(401, json={"message": "bad JWT"}), "unauthorized", True),
        ("/app", httpx.Response(502, json={}), "unavailable", False),
        ("/app", httpx.Response(200, json=[1]), "invalid_answer", False),
        (f"/app/installations/{INSTALLATION}", httpx.Response(503, json={}), "unavailable", False),
        (f"/app/installations/{INSTALLATION}", httpx.Response(200, json=[1]), "invalid_answer", False),
        (f"/app/installations/{INSTALLATION}", httpx.Response(418, json={}), "invalid_answer", False),
    ],
)
def test_each_failed_identity_read_is_named(
    key: rsa.RSAPrivateKey, path: str, answer: httpx.Response, code: str, refused: bool
) -> None:
    github = GitHub()

    def handler(request: httpx.Request) -> httpx.Response:
        return answer if request.url.path == path else github.handler(request)

    made = _with(key, handler)
    with pytest.raises(DfxAppError) as raised:
        made.verify()
    assert raised.value.code == code
    assert (made.status()["dfx_app"] == "refused") is refused


# --- the mint --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx.Response(401, json={"message": "bad JWT"}), "unauthorized"),
        (httpx.Response(403, json={"message": "Forbidden"}), "forbidden"),
        (httpx.Response(404, json={"message": "Not Found"}), "forbidden"),
        (httpx.Response(422, json={"message": "not granted to this installation"}), "not_granted"),
        (httpx.Response(500, json={}), "unavailable"),
        (httpx.Response(302, headers={"location": "https://example.test"}), "refused"),
        (httpx.Response(201, json=["token"]), "invalid_answer"),
    ],
)
def test_each_failed_mint_is_named_and_keeps_nothing(key: rsa.RSAPrivateKey, answer: httpx.Response, code: str) -> None:
    github = GitHub()

    def handler(request: httpx.Request) -> httpx.Response:
        return answer if request.url.path.endswith("/access_tokens") else github.handler(request)

    made = _with(key, handler)
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    assert raised.value.code == code
    assert not made.kept_keys()


# --- the identity file -----------------------------------------------------------------------------------------------


def _shipped() -> dict[str, Any]:
    return dict(json.loads(identity_file.PATH.read_text()))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["app"].update(slug="Not A Slug"), "app.slug has the wrong form"),
        # no organization, account, repository list or host is ever part of the file (ADR-1759 section 1)
        (lambda d: d["app"].update(owner="DFXswiss"), "app must be an object"),
        (lambda d: d.update(installation_account="DFXswiss"), "the file must be an object"),
        (lambda d: d.update(repositories=["DFXswiss/agent"]), "the file must be an object"),
        (lambda d: d.update(production_origin="https://agent.dfx.swiss"), "the file must be an object"),
        (lambda d: d.update(schema="dfx-app/v1"), "schema must be dfx-app/v2"),
        (lambda d: d["operations"]["merge"].update(permissions={}), "non-empty object"),
        (lambda d: d["operations"].update({"Bad Name": d["operations"]["merge"]}), "the name has the wrong form"),
    ],
)
def test_each_form_error_of_the_identity_file_is_refused(change: Any, message: str) -> None:
    document = copy.deepcopy(_shipped())
    change(document)
    with pytest.raises(IdentityInvalid, match=message):
        parse(document)


def test_an_identity_file_over_64_kib_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "large.json"
    path.write_text(" " * (identity_file.MAX_FILE_BYTES + 1))
    with pytest.raises(IdentityInvalid, match="64 KiB"):
        identity_file.load(path)


# --- the writer's tokens ---------------------------------------------------------------------------------------------


def test_drop_ignores_a_refused_scope_and_a_token_that_is_no_longer_kept(made: DfxAppProvider, github: GitHub) -> None:
    hub_tokens = HubTokens(lambda: made)
    first = hub_tokens.token("DFXswiss/agent", WRITE, org=TENANT)
    hub_tokens.drop("someone-else/agent", WRITE, first, org=TENANT)
    with pytest.raises(TokenUnavailable):
        hub_tokens.drop("DFXswiss/agent", {"metadata": "read"}, first, org=TENANT)
    hub_tokens.drop("DFXswiss/agent", WRITE, "ghs_" + "q" * 40, org=TENANT)
    assert hub_tokens.token("DFXswiss/agent", WRITE, org=TENANT) == first
    assert len(github.mints()) == 1


def test_drop_leaves_the_tokens_of_other_roles_alone(made: DfxAppProvider, github: GitHub) -> None:
    hub_tokens = HubTokens(lambda: made)
    made.role("reader").client("pulls.read", "DFXswiss/agent", tenant=TENANT)
    first = hub_tokens.token("DFXswiss/agent", WRITE, org=TENANT)
    hub_tokens.drop("DFXswiss/agent", WRITE, first, org=TENANT)
    assert {key.role for key in made.kept_keys()} == {"reader"}


def test_install_reads_nothing_and_builds_no_provider(key: rsa.RSAPrivateKey) -> None:
    """The start's `install` only answers the token source; the provider comes from the job `dfx_app.verify` once the
    socket handed over the key, so until then every token is refused with the reason."""
    shared.configure(None)
    config = SimpleNamespace(
        dfx_app=SimpleNamespace(installation_id=INSTALLATION, socket=Path("/nonexistent/s.sock")),
        core_repos_org=TENANT,
        core_repo_aliases={},
        public=SimpleNamespace(origin=PRD),
    )
    installed = tokens.install(config)
    assert isinstance(installed, HubTokens)
    assert shared.current() is None
    with pytest.raises(TokenUnavailable) as raised:
        installed.token("DFXswiss/agent", WRITE, org=TENANT)
    assert raised.value.code == "not_configured"


class NoNetwork(httpx.BaseTransport):
    """A transport that fails the test on any request."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"no request may be sent: {request.method} {request.url.path}")


@pytest.mark.parametrize(
    "origin",
    [
        "https://dev-agent.dfx.swiss",
        "https://stg-agent.dfx.swiss",
        "http://localhost:8788",
        "https://hub.example.com",
        "",
    ],
)
def test_the_provider_itself_refuses_every_origin_but_production_without_a_request(
    key: rsa.RSAPrivateKey, origin: str
) -> None:
    bindings = Bindings()
    with pytest.raises(DfxAppError) as raised:
        DfxAppProvider(
            DfxAppCredentials(INSTALLATION, key),
            identity_file.load(),
            tenant=TENANT,
            origin=origin,
            binding=bindings,
            transport=NoNetwork(),
        )
    assert raised.value.code == "environment_refused"
    assert not bindings.asked
