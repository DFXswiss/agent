"""U-HUB-dfx-app (ADR-1759 section 7): the core pull reader on the provider's role `reader` (`ReaderApp`).

The reader's real queries (`agent_hub.pulls.graphql`) run through the adapter against the inert double; covered: the
choice of the client (`reader.app_of`), the read-only token per core repository, the reader's own GraphQL rules, the
repository named by the read, the conditional REST read and its kept answers, the shared rate guard, the mapping of
the provider's refusals to the reader's codes, and that the adapter holds and hands out no token.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_access
from agent_hub.dfx_app import reader_app, shared
from agent_hub.dfx_app.identity import load
from agent_hub.dfx_app.reader_app import ReaderApp
from agent_hub.pulls import graphql, reader
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError
from tests.platform.hub.dfx_app.support import NOW, TENANT, GitHub, provider

QUERY = (
    "query($owner: String!, $name: String!)"
    " { rateLimit { remaining resetAt } repository(owner: $owner, name: $name) { id } }"
)
RATE = {"remaining": 4999, "resetAt": "2027-01-15T09:00:00Z"}


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def github() -> GitHub:
    return GitHub()


@pytest.fixture
def app(github: GitHub, key: rsa.RSAPrivateKey) -> ReaderApp:
    return ReaderApp(provider(github, key), clock=lambda: github.clock[0])


def _run(coroutine: object) -> object:
    return asyncio.run(coroutine)  # type: ignore[arg-type]


class _Listed:
    """What the organization lists, as `hub.core_repo` answers `github_access.AUTHORIZED` (no database here)."""

    def __init__(self, *repos: str) -> None:
        self.rows = [(repo.lower(),) for repo in repos]

    def execute(self, _statement: str, _params: object) -> _Listed:
        return self

    def fetchall(self) -> list[tuple[str]]:
        return self.rows


def _covering(context: SimpleNamespace, *repos: str) -> None:
    """The organization's scope covers `repos` (ADR-1778): its chosen installation reaches them and it lists them;
    taken as read, so no request is sent for it."""
    scope = github_access.scope_of(context)
    assert scope is not None
    scope.set_installed(frozenset(repo.lower() for repo in repos))
    scope.refresh(_Listed(*repos))


def test_the_reader_reads_with_the_one_app_when_the_hub_holds_its_key(github: GitHub, key: rsa.RSAPrivateKey) -> None:
    made = provider(github, key)
    shared.configure(made)
    try:
        found = reader.app_of(SimpleNamespace(dfx_app=object(), github_app=None, core_repos_org=TENANT))
        assert isinstance(found, ReaderApp)
        assert found.guard is made.guard
    finally:
        shared.configure(None)
    assert reader.app_of(SimpleNamespace(dfx_app=None, github_app=None)) is None


def test_until_the_key_arrives_the_reader_has_no_client_and_asks_again_each_pass(
    github: GitHub, key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader never waits for the secrets socket: without the process's provider it is `not_configured`, takes no
    other credential, and gets the one App's client at the first pass after the job `dfx_app.verify` built it - on the
    same reader with the same event loop, so the passes before the key open no loop of their own."""
    monkeypatch.setitem(reader._state, "reader", None)
    shared.configure(None, "delivery_unavailable")
    context = SimpleNamespace(
        config=SimpleNamespace(dfx_app=object(), github_app=SimpleNamespace(app_id=42), core_repos_org=TENANT)
    )
    first = reader.reader_of(context)
    try:
        assert first.app is None
        for _ in range(50):  # many passes before the key: one reader, one loop
            assert reader.reader_of(context) is first
        assert first.app is None
        shared.configure(provider(github, key))
        second = reader.reader_of(context)
        assert second is first
        assert isinstance(second.app, ReaderApp)
        assert reader.reader_of(context) is second
        assert not github.calls
    finally:
        shared.configure(None)
        first.loop.close()


def test_the_glance_and_the_central_builds_read_through_the_one_app_once_the_key_arrives(
    github: GitHub, key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the one App's settings the hub has no reader App (no parallel credentials), so the glance check and the
    central builds' head reads take the pull reader's client (`reader.app_of`): none while the key has not arrived,
    asked again at the next pass, then the provider's role `reader`, without waiting for the socket."""
    from agent_hub.centralbuilds import jobs as central  # noqa: PLC0415
    from agent_hub.glance import check as glance  # noqa: PLC0415

    monkeypatch.setitem(central._state, "heads", None)
    monkeypatch.setattr(glance, "STATE", glance._State())
    context = SimpleNamespace(config=SimpleNamespace(dfx_app=object(), github_app=None, core_repos_org=TENANT))
    shared.configure(None, "delivery_unavailable")
    heads = central.heads_of(context)
    try:
        assert heads.app is None
        assert glance.app_of(context) is None
        made = provider(github, key)
        shared.configure(made)
        again = central.heads_of(context)
        assert again is heads  # the same reads, now with the one App's client
        assert isinstance(again.app, ReaderApp)
        assert again.app.guard is made.guard
        found = glance.app_of(context)
        assert isinstance(found, ReaderApp)
        assert found.guard is made.guard
        assert glance.app_of(context) is found  # kept once there is a client
        assert not github.calls  # no read and no socket while choosing the client
        github.answers[("GET", "/repos/DFXswiss/agent/branches/develop")] = (200, {"commit": {"sha": "b" * 40}}, {})
        rule = SimpleNamespace(id="rule", field={"repo": "DFXswiss/agent", "branch": "develop"}.__getitem__)
        _covering(context, "DFXswiss/agent")
        assert again.read([rule], {"rule": TENANT})["rule"].head == "b" * 40  # type: ignore[list-item]
        mint = github.mints()[-1]
        assert mint.body["repositories"] == ["agent"]
        assert set(mint.body["permissions"].values()) == {"read"}
    finally:
        shared.configure(None)
        heads.loop.close()
        glance.STATE.loop.close()


def test_a_branch_with_a_slash_is_read_through_the_one_app(
    github: GitHub, key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The central builds' head read and the coordinator's compares send a branch name with `/` percent-encoded
    (`quote(branch, safe="")`); the reader turns exactly `%2F` after the repository back into `/`, which GitHub takes,
    so these reads go on through the one App instead of a `path_refused`."""
    from agent_hub.centralbuilds import jobs as central  # noqa: PLC0415

    sha = "c" * 40
    github.answers[("GET", "/repos/DFXswiss/agent/branches/release/1.2")] = (200, {"commit": {"sha": sha}}, {})
    github.answers[("GET", f"/repos/DFXswiss/agent/compare/release/1.2...{sha}")] = (200, {"files": []}, {})
    monkeypatch.setitem(central._state, "heads", None)
    shared.configure(provider(github, key))
    context = SimpleNamespace(config=SimpleNamespace(dfx_app=object(), github_app=None, core_repos_org=TENANT))
    heads = central.heads_of(context)
    try:
        rule = SimpleNamespace(id="rule", field={"repo": "DFXswiss/agent", "branch": "release/1.2"}.__getitem__)
        _covering(context, "DFXswiss/agent")
        assert heads.read([rule], {"rule": TENANT})["rule"].head == sha  # type: ignore[list-item]
        app = heads.app
        assert isinstance(app, ReaderApp)
        found = _run(app.rest(f"/repos/DFXswiss/agent/compare/release%2f1.2...{sha}", keep=False))
        assert found.data == {"files": []}  # type: ignore[attr-defined]
        sent = [call.path for call in github.requests()]
        assert sent == [
            "/repos/DFXswiss/agent/branches/release/1.2",
            f"/repos/DFXswiss/agent/compare/release/1.2...{sha}",
        ]
    finally:
        shared.configure(None)
        heads.loop.close()


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/repos/DFXswiss/agent/branches/release%201.2", id="other-escape"),
        pytest.param("/repos/DFXswiss/agent/branches/a%2F%2Fb", id="empty-segment"),
        pytest.param("/repos/DFXswiss/agent/branches/%2E%2E", id="dot-dot-escaped"),
        pytest.param("/repos/DFXswiss%2Fother/branches/main", id="slash-in-repository"),
    ],
)
def test_no_other_escape_and_no_other_repository_is_read(app: ReaderApp, github: GitHub, path: str) -> None:
    with pytest.raises(GitHubAppError) as raised:
        _run(app.rest(path))
    assert raised.value.code == "forbidden"
    assert not github.requests()


def test_without_the_one_app_the_reader_keeps_its_own_app() -> None:
    credentials = SimpleNamespace(app_id=42, installation_id=77)
    found = reader.app_of(
        SimpleNamespace(
            dfx_app=None, github_app=credentials, core_repos_org=TENANT, github_api_url="https://api.github.invalid"
        )
    )
    assert type(found) is GitHubApp


def test_a_query_reads_with_a_read_only_token_of_exactly_its_repository(app: ReaderApp, github: GitHub) -> None:
    github.answers[("POST", "/graphql")] = (200, {"data": {"rateLimit": RATE, "repository": {"id": "R_1"}}}, {})
    answer = _run(app.graphql(QUERY, {"owner": "DFXswiss", "name": "app"}))
    assert answer.data["repository"] == {"id": "R_1"}  # type: ignore[attr-defined]
    (mint,) = github.mints()
    assert mint.body == {"repositories": ["app"], "permissions": dict(load().operations["pulls.read"].permissions)}
    assert "write" not in mint.body["permissions"].values()
    assert app.guard.reading("graphql", github.clock[0]).remaining == 4999


@pytest.mark.parametrize("enabled", [True, False])
def test_whether_actions_is_on_is_read_with_the_one_operation_for_it(
    app: ReaderApp, github: GitHub, enabled: bool
) -> None:
    path = "/repos/DFXswiss/app/actions/permissions"
    github.answers[("GET", path)] = (200, {"enabled": enabled, "allowed_actions": "all"}, {})
    assert _run(app.actions_enabled("DFXswiss/app")) is enabled
    (mint,) = github.mints()
    assert mint.body == {
        "repositories": ["app"],
        "permissions": dict(load().operations["actions.settings"].permissions),
    }


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ((200, {"enabled": "yes"}, {}), "invalid_answer"),
        ((200, [], {}), "invalid_answer"),
        ((404, {}, {}), "not_found"),
    ],
)
def test_an_answer_that_does_not_say_it_is_an_error(
    app: ReaderApp, github: GitHub, answer: tuple[int, object, dict[str, str]], code: str
) -> None:
    github.answers[("GET", "/repos/DFXswiss/app/actions/permissions")] = answer
    with pytest.raises(GitHubAppError) as raised:
        _run(app.actions_enabled("DFXswiss/app"))
    assert raised.value.code == code


def test_the_head_reads_never_ask_for_the_setting(github: GitHub, key: rsa.RSAPrivateKey) -> None:
    with pytest.raises(GitHubAppError) as raised:
        _run(reader_app.HeadReaderApp(provider(github, key)).actions_enabled("DFXswiss/app"))
    assert raised.value.message == "dfx_app path_refused"
    assert not github.calls


@pytest.fixture
def threads(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The threads of the parallel clients, of this test alone and ended with it."""
    own: dict[str, ThreadPoolExecutor] = {}
    monkeypatch.setattr(reader_app, "_THREADS", own)
    yield
    for pool in own.values():
        pool.shutdown()


@pytest.mark.usefixtures("threads")
def test_a_parallel_client_asks_beside_each_other_and_passes_each_error_on(
    github: GitHub, key: rsa.RSAPrivateKey
) -> None:
    """The client of the job `pulls.ready` (`parallel`): four requests are in flight at once - each is answered only
    once all four arrived, so one after another would never end -, and the refusal of one reaches its own caller with
    the reader's code while the others get their answers."""
    paths = [f"/repos/DFXswiss/agent/pulls/{number}" for number in range(1, 5)]
    for path in paths[:3]:
        github.answers[("GET", path)] = (200, {"path": path}, {})
    github.answers[("GET", paths[3])] = (404, {"message": "Not Found"}, {})
    together = threading.Barrier(len(paths))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path in paths:
            together.wait(timeout=10)
        return github.handler(request)

    app = ReaderApp(
        provider(github, key, transport=httpx.MockTransport(handler)), clock=lambda: github.clock[0], parallel=True
    )

    async def ask() -> list[object]:
        await app.rest("/repos/DFXswiss/agent")  # the token, minted once
        asked = [app.rest(path, keep=False) for path in (*paths, "/orgs/DFXswiss/repos")]
        return list(await asyncio.gather(*asked, return_exceptions=True))

    *found, missing, refused = asyncio.run(ask())
    assert [answer.data for answer in found] == [{"path": path} for path in paths[:3]]  # type: ignore[attr-defined]
    assert isinstance(missing, GitHubAppError)
    assert (missing.code, missing.status) == ("not_found", 404)
    assert isinstance(refused, GitHubAppError)
    assert (refused.code, refused.message) == ("forbidden", "dfx_app path_refused")


def test_the_readers_own_queries_pass_the_provider_unchanged(app: ReaderApp, github: GitHub) -> None:
    github.answers[("POST", "/graphql")] = (200, {"data": {"rateLimit": RATE}}, {})
    for query in (graphql.reconcile_query(3), graphql.PULL_QUERY):
        _run(app.graphql(query, {"owner": "DFXswiss", "name": "agent"}))
    assert len([call for call in github.requests() if call.path == "/graphql"]) == 2


def test_the_readers_rules_hold(app: ReaderApp, github: GitHub) -> None:
    with pytest.raises(ValueError, match="rateLimit"):
        _run(app.graphql("query { viewer { login } }", {"owner": "DFXswiss", "name": "agent"}))
    with pytest.raises(ValueError, match="draft"):
        _run(app.graphql("mutation { markPullRequestReadyForReview(input: {}) { x } } rateLimit", {}))
    with pytest.raises(GitHubAppError) as raised:
        _run(app.graphql(QUERY, {}))
    assert (raised.value.code, raised.value.message) == ("forbidden", "dfx_app repo_outside_scope")
    with pytest.raises(GitHubAppError) as raised:
        _run(app.token())
    assert not github.calls


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (lambda app: app.graphql(QUERY, {"owner": "DFXswiss", "name": "not-selected"}), "dfx_app not_granted"),
        (lambda app: app.rest("/repos/someone/else/pulls"), "dfx_app repo_outside_account"),
        (lambda app: app.rest("/orgs/DFXswiss/repos"), "dfx_app path_refused"),
    ],
)
def test_a_read_outside_the_organizations_installation_is_refused_without_a_repository_request(
    app: ReaderApp, github: GitHub, call: object, message: str
) -> None:
    with pytest.raises(GitHubAppError) as raised:
        _run(call(app))  # type: ignore[operator]
    assert (raised.value.code, raised.value.message) == ("forbidden", message)
    assert not github.requests()


def test_a_rest_read_is_conditional_and_answers_304_from_the_kept_answer(app: ReaderApp, github: GitHub) -> None:
    # a pull request's reviews: its files carry patches and are never kept (`carries_code`, Review 1 of #2101)
    path = "/repos/DFXswiss/docs/pulls/3/reviews"
    github.answers[("GET", path)] = (200, [{"state": "APPROVED"}], {"etag": 'W/"1"', "link": ""})
    first = _run(app.rest(path))
    github.answers[("GET", path)] = (304, None, {})
    second = _run(app.rest(path))
    assert first.data == second.data == [{"state": "APPROVED"}]  # type: ignore[attr-defined]
    assert second.cached  # type: ignore[attr-defined]
    calls = [call for call in github.requests() if call.path == path]
    assert [call.if_none_match for call in calls] == ["", 'W/"1"']


def test_a_read_that_keeps_nothing_sends_no_etag(app: ReaderApp, github: GitHub) -> None:
    path = "/repos/DFXswiss/agent/compare/a...b"
    github.answers[("GET", path)] = (200, {"files": []}, {"etag": 'W/"2"'})
    _run(app.rest(path, keep=False))
    _run(app.rest(path, keep=False))
    assert not app.etags
    assert {call.if_none_match for call in github.requests()} == {""}


def test_a_rate_limit_of_a_read_holds_every_operation_of_the_app(app: ReaderApp, github: GitHub) -> None:
    reset = int(NOW) + 900
    github.answers[("GET", "/repos/DFXswiss/agent/pulls")] = (
        403,
        {"message": "API rate limit exceeded"},
        {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)},
    )
    with pytest.raises(GitHubAppError) as raised:
        _run(app.rest("/repos/DFXswiss/agent/pulls"))
    assert raised.value.code == "rate_limited"
    with pytest.raises(GitHubAppError) as raised:
        _run(app.rest("/repos/DFXswiss/app/pulls"))
    assert raised.value.code == "throttled"
    assert app.status()["reader"] == "throttled"


def test_a_graphql_rate_limit_error_holds_the_shared_guard(app: ReaderApp, github: GitHub) -> None:
    github.answers[("POST", "/graphql")] = (200, {"errors": [{"type": "RATE_LIMITED", "message": "limit"}]}, {})
    with pytest.raises(GitHubAppError) as raised:
        _run(app.graphql(QUERY, {"owner": "DFXswiss", "name": "agent"}))
    assert raised.value.code == "rate_limited"
    assert app.guard.paused_until(github.clock[0]) is not None


def test_an_identity_refusal_becomes_a_recorded_forbidden_read(app: ReaderApp, github: GitHub) -> None:
    github.installation["suspended_at"] = "2026-12-19T00:00:00Z"
    with pytest.raises(GitHubAppError) as raised:
        _run(app.rest("/repos/DFXswiss/agent/pulls"))
    assert (raised.value.code, raised.value.message) == ("forbidden", "dfx_app installation_suspended")


def test_the_adapter_shows_no_token(app: ReaderApp, github: GitHub) -> None:
    github.answers[("GET", "/repos/DFXswiss/agent/pulls")] = (200, [], {})
    _run(app.rest("/repos/DFXswiss/agent/pulls"))
    tokens = {call.authorization.removeprefix("Bearer ") for call in github.requests()}
    shown = repr(app) + repr(vars(app))
    assert not any(token in shown for token in tokens)


def test_the_status_is_ok_with_its_period_while_the_guard_admits(app: ReaderApp) -> None:
    assert app.status() == {"reader": "ok", "reconcile_seconds": 60}


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ((502, {"message": "Bad Gateway"}, {}), "unavailable"),
        ((200, [1, 2], {}), "invalid_answer"),
        ((200, {"errors": [{"type": "NOT_FOUND", "message": "no repository"}]}, {}), "not_found"),
        ((200, {"errors": [{"type": "FORBIDDEN", "message": "no"}]}, {}), "forbidden"),
        ((200, {"something": "else"}, {}), "invalid_answer"),
    ],
)
def test_each_failed_query_is_the_readers_error(
    app: ReaderApp, github: GitHub, answer: tuple[int, object, dict[str, str]], code: str
) -> None:
    github.answers[("POST", "/graphql")] = answer
    with pytest.raises(GitHubAppError) as raised:
        _run(app.graphql(QUERY, {"owner": "DFXswiss", "name": "agent"}))
    assert raised.value.code == code


def test_a_query_answer_without_rate_limit_is_taken_as_it_is(app: ReaderApp, github: GitHub) -> None:
    github.answers[("POST", "/graphql")] = (200, {"data": {"repository": {"id": "R_9"}}}, {})
    answer = _run(app.graphql(QUERY, {"owner": "DFXswiss", "name": "agent"}))
    assert answer.data == {"repository": {"id": "R_9"}}  # type: ignore[attr-defined]
    assert app.guard.reading("graphql", github.clock[0]).remaining is None


def test_each_failed_rest_read_is_the_readers_error(app: ReaderApp, github: GitHub) -> None:
    with pytest.raises(ValueError, match="carries no query"):
        _run(app.rest("/repos/DFXswiss/agent/pulls?state=open"))
    github.answers[("GET", "/repos/DFXswiss/agent/pulls/9")] = (404, {"message": "Not Found"}, {})
    with pytest.raises(GitHubAppError) as raised:
        _run(app.rest("/repos/DFXswiss/agent/pulls/9"))
    assert (raised.value.code, raised.value.message) == ("not_found", "Not Found")
    github.answers[("GET", "/repos/DFXswiss/agent/pulls/10")] = (200, b"<html>not json</html>", {})
    with pytest.raises(GitHubAppError) as raised:
        _run(app.rest("/repos/DFXswiss/agent/pulls/10"))
    assert raised.value.code == "invalid_answer"


def test_the_kept_answers_drop_the_oldest_beyond_their_bound(
    app: ReaderApp, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_hub.dfx_app import reader_app  # noqa: PLC0415

    monkeypatch.setattr(reader_app, "ETAGS_MAX", 1)
    for number in (1, 2):
        github.answers[("GET", f"/repos/DFXswiss/agent/pulls/{number}")] = (
            200,
            {"n": number},
            {"etag": f'W/"{number}"'},
        )
        _run(app.rest(f"/repos/DFXswiss/agent/pulls/{number}"))
    assert [key[0] for key in app.etags] == ["/repos/DFXswiss/agent/pulls/2"]


def test_the_kept_answers_of_new_heads_stay_within_their_bytes(app: ReaderApp, github: GitHub) -> None:
    """Regression of the production hub's memory (task 01a29f27): the production reader reads through this client,
    and the answers of new heads and merge commits were kept up to `ETAGS_MAX` addresses whatever their size, until the
    container's limit ended the hub. 160 answers of 512 KiB (80 MiB) leave at most 32 MiB kept (`ETAGS_MAX_BYTES`), the
    newest among them; the bytes counted are those of the bodies as they arrived."""
    paths = [f"/repos/DFXswiss/agent/commits/{number:040x}/check-runs" for number in range(160)]
    for number, path in enumerate(paths):
        github.answers[("GET", path)] = (200, {"check_runs": [{"o": "x" * (512 * 1024)}]}, {"etag": f'"{number}"'})
        _run(app.rest(path))
    kept = sum(len(json.dumps(entry[1], separators=(",", ":")).encode()) for entry in app.etags.values())
    assert kept <= 32 * 1024 * 1024
    assert paths[-1] in [key[0] for key in app.etags]
    assert paths[0] not in [key[0] for key in app.etags]
    assert app.etags.bytes >= kept


def test_answers_that_carry_code_are_never_kept(app: ReaderApp, github: GitHub) -> None:
    """Review 1 of #2101 (E-67, ADR-1468): the production reader's client keeps no comparison, no pull request's files,
    and no commit with its files, whatever the caller asks, and sends no ETag for them."""
    head = "a" * 40
    paths = (
        "/repos/DFXswiss/agent/compare/develop...abc",
        "/repos/DFXswiss/agent/pulls/7/files",
        f"/repos/DFXswiss/agent/commits/{head}",
    )
    for path in paths:
        github.answers[("GET", path)] = (200, {"files": [{"patch": "+x"}]}, {"etag": '"e"'})
        assert _run(app.rest(path, keep=True)).data == {"files": [{"patch": "+x"}]}  # type: ignore[attr-defined]
    assert not app.etags
    checks = f"/repos/DFXswiss/agent/commits/{head}/check-runs"
    github.answers[("GET", checks)] = (200, {"check_runs": []}, {"etag": '"c"'})
    _run(app.rest(checks))
    assert [key[0] for key in app.etags] == [checks]
