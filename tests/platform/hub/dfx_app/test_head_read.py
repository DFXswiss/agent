"""U-HUB-dfx-app (ADR-1778 section 9): the head read installation - one more installation of the same App, on a second
GitHub account, that an organization authorizes for the central builds' branch head read alone.

Synthetic data only: the inert double of `support.py` for the provider's own installation on its account, and a second
double for the second account's installation of the same App, behind one mock transport that routes every request as
GitHub would (by the installation of the path, and by the token for every read with a token). Covered: the confirmed
read of a recipe of the second account, the provider's own installation and reader unchanged, and every refusal -
unbound, ambiguous, the provider's own installation or account again, another App, another account, suspended,
missing permission, another organization, a repository the second installation does not reach or of a third account,
any other path or GraphQL, the revocation of the authorization and of the provider's own binding (also for a client
made before), a stale verification and the switch off; then the central builds' choice of the client, decided at use
from the current setting and authorization, not from the projected list alone.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import MappingProxyType, SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_access
from agent_hub.centralbuilds import jobs as builds
from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app import jobs as verify_jobs
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.binding import HEAD_READ_BOUND, Binding
from agent_hub.dfx_app.provider import VERIFY_SECONDS, DfxAppCredentials, DfxAppError, DfxAppProvider
from agent_hub.dfx_app.reader_app import HeadReaderApp, ReaderApp
from agent_hub.features import HEAD_READ_INSTALLATION, Switches
from agent_hub.github_access import MAX_INSTALLED
from agent_hub.github_budgets import hub_meter
from agent_hub.pulls.github_app import GitHubAppError, RateGuard
from tests.platform.hub.dfx_app.support import (
    ACCOUNT_ID,
    APP_ID,
    INSTALLATION,
    PRD,
    TENANT,
    Bindings,
    GitHub,
    installation_of,
)

SECOND_INSTALLATION = 7373
SECOND_ACCOUNT = "recipe-org"
SECOND_ACCOUNT_ID = 3003
THIRD_INSTALLATION = 9191
"""A further installation of the App on the second account, to which the organization may move its authorization."""
RECIPE = f"{SECOND_ACCOUNT}/image-recipe"
RECIPE_HEAD = "b" * 40
OTHER_TENANT = "01a20964-2442-7c23-b94c-000000000002"
HEADS = {"metadata": "read", "contents": "read"}
"""The exact permissions of `heads.read`."""


@dataclass
class Second(GitHub):
    """The second account's installation of the same App: its tokens carry a mark of their own, so the transport routes
    every read with such a token to this double, as GitHub decides a token's reach by its installation."""

    mark: str = "ghs_second"

    def _token(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        status, answer = super()._token(body)
        if status == 201:
            answer["token"] = self.mark + answer["token"][4:]
        return status, answer


@dataclass
class Accounts:
    """The installations of the one App behind one transport (module docstring): the provider's own, the second
    account's, and a third installation on the second account the organization may move its authorization to."""

    primary: GitHub = field(default_factory=GitHub)
    second: Second = field(default_factory=lambda: _second())  # noqa: PLW0108 - `_second` is defined below
    third: Second = field(default_factory=lambda: _second(THIRD_INSTALLATION, "ghs_third"))

    meanwhile: list[Any] = field(default_factory=list)
    """Called once when the second installation is first asked for (`GET /app/installations/{id}`): what another job
    thread does meanwhile."""

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        authorization = request.headers.get("authorization", "")
        if self.meanwhile and request.method == "GET" and path == f"/app/installations/{SECOND_INSTALLATION}":
            self.meanwhile.pop()()
        for double in (self.second, self.third):
            if path.startswith(f"/app/installations/{double.installation_id}") or double.mark in authorization:
                return double.handler(request)
        return self.primary.handler(request)


def _second(installation_id: int = SECOND_INSTALLATION, mark: str = "ghs_second") -> Second:
    found = Second(
        installation=installation_of(
            installation_id, SECOND_ACCOUNT, SECOND_ACCOUNT_ID, {"metadata": "read", "contents": "read"}
        ),
        selected=frozenset({"image-recipe"}),
        mark=mark,
    )
    found.installation_id = installation_id
    found.answers[("GET", f"/repos/{RECIPE}/branches/main")] = (200, {"commit": {"sha": RECIPE_HEAD}}, {})
    return found


@dataclass
class Authorized:
    """The organization's authorization of the head read installation (`binding.HEAD_READ_BOUND`), as a test sets it."""

    bound: Binding | None = field(default_factory=lambda: Binding(SECOND_INSTALLATION, SECOND_ACCOUNT_ID))
    failing: bool = False

    def __call__(self, org_id: str, app_id: int) -> Binding | None:
        if self.failing:
            raise RuntimeError("database gone")
        return self.bound if (org_id, app_id) == (TENANT, APP_ID) else None


@pytest.fixture
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _provider(accounts: Accounts, key: rsa.RSAPrivateKey, authorized: Authorized, **kwargs: Any) -> DfxAppProvider:
    return DfxAppProvider(
        DfxAppCredentials(INSTALLATION, key),
        identity_file.load(),
        tenant=TENANT,
        origin=PRD,
        binding=kwargs.pop("binding", Bindings()),
        head_read=authorized,
        transport=httpx.MockTransport(accounts.handler),
        clock=lambda: accounts.primary.clock[0],
    )


def _verified(accounts: Accounts, key: rsa.RSAPrivateKey, authorized: Authorized | None = None) -> DfxAppProvider:
    made = _provider(accounts, key, authorized or Authorized())
    made.verify()
    made.verify_head_read()
    return made


def _branch(app: Any, repo: str = RECIPE, branch: str = "main") -> Any:
    return asyncio.run(app.rest(f"/repos/{repo}/branches/{branch}"))


def _refused(app: Any, path: str) -> GitHubAppError:
    with pytest.raises(GitHubAppError) as raised:
        asyncio.run(app.rest(path))
    return raised.value


def _second_mints(accounts: Accounts) -> list[Any]:
    return [call for call in accounts.second.calls if call.path.endswith("/access_tokens")]


# --- the confirmed read and the unchanged primary ---------------------------------------------------------------------


def test_the_recipe_of_the_second_account_is_read_through_its_installation(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    made = _verified(accounts, key)
    head = made.head_read_installation()
    assert head == (SECOND_INSTALLATION, SECOND_ACCOUNT_ID)
    reader = HeadReaderApp(made)
    assert reader.covers(RECIPE)
    assert reader.covers(RECIPE.upper())
    assert _branch(reader).data == {"commit": {"sha": RECIPE_HEAD}}
    # the one token of the read: the second installation, exactly `heads.read`, exactly the recipe's repository
    token_mints = [call for call in _second_mints(accounts) if call.body.get("repositories")]
    assert [(call.path, call.body) for call in token_mints] == [
        (
            f"/app/installations/{SECOND_INSTALLATION}/access_tokens",
            {"repositories": ["image-recipe"], "permissions": HEADS},
        )
    ]
    # its scope read had a token of metadata at read only, used for that read alone
    scope_mints = [call for call in _second_mints(accounts) if not call.body.get("repositories")]
    assert [call.body for call in scope_mints] == [{"permissions": {"metadata": "read"}}]
    [read] = [call for call in accounts.second.calls if call.path.startswith("/repos/")]
    assert read.authorization.startswith("Bearer ghs_second")
    # the provider's own installation never minted for the recipe, and no token reached the primary for it
    assert all("image-recipe" not in str(call.body) for call in accounts.primary.calls)


def test_the_head_read_installation_s_requests_count_for_it_in_the_hub_s_meter(
    key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1914 section 2a: the requests with a token of the head read installation - its scope read and the branch
    read - count for that installation (`installation:<id>`) with the limit its own answers name, never for the
    provider's own installation, whose word must not flip to another installation's limit; the mints with the App's
    JWT count in the App's own bucket."""
    meter = hub_meter.Meter()
    monkeypatch.setattr(hub_meter, "METER", meter)
    accounts = Accounts()
    rate = {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "4990", "x-ratelimit-reset": "1800000600"}
    listed = accounts.second._default("GET", "/installation/repositories")
    accounts.second.answers[("GET", "/installation/repositories")] = (listed[0], listed[1], rate)
    accounts.second.answers[("GET", f"/repos/{RECIPE}/branches/main")] = (200, {"commit": {"sha": RECIPE_HEAD}}, rate)
    made = _verified(accounts, key)
    meter.drain()  # the verification's reads so far
    assert _branch(HeadReaderApp(made)).data == {"commit": {"sha": RECIPE_HEAD}}
    made.verify_head_read()
    found = {item.identity: item for item in meter.drain()}
    second_identity, own_identity = hub_meter.identity_of(SECOND_INSTALLATION), made.meter_identity
    assert second_identity is not None
    assert own_identity is not None
    second = found[second_identity]
    assert (second.limit, second.remaining, dict(second.counted)) == (5000, 4990, {"read": 2})
    own = found.get(own_identity)
    assert own is None or own.limit != 5000  # the provider's own installation never takes the other one's word
    assert made.app_meter_identity in found  # the mints of both reads, with the App's JWT


def _rated(remaining: int, reset: float, limit: int = 5000) -> dict[str, str]:
    return {
        "x-ratelimit-limit": str(limit),
        "x-ratelimit-remaining": str(remaining),
        "x-ratelimit-reset": str(int(reset)),
    }


def test_the_head_read_installation_has_a_guard_of_its_own_before_its_verification(key: rsa.RSAPrivateKey) -> None:
    """Review of #3241: the answers to its verification and to the branch read fed the guard of the provider's own
    installation, so the other installation's budget braked or released the pull reader and `pulls.ready`."""
    accounts = Accounts()
    now = accounts.primary.clock[0]
    listed = accounts.second._default("GET", "/installation/repositories")
    accounts.second.answers[("GET", "/installation/repositories")] = (listed[0], listed[1], _rated(900, now + 1200))
    path = f"/repos/{RECIPE}/branches/main"
    accounts.second.answers[("GET", path)] = (200, {"commit": {"sha": RECIPE_HEAD}}, _rated(150, now + 1200))
    made = _provider(accounts, key, Authorized())
    made.verify()
    before = dict(made.guard.windows)
    made.verify_head_read()
    own = made.guard_of(SECOND_INSTALLATION)
    assert own is not made.guard
    assert own.reading("core", now).remaining == 900  # already the verification's own answer
    reader = HeadReaderApp(made)
    _branch(reader)
    assert reader.guard_on(RECIPE) is own
    assert own.paused_until(now) == now + 1200
    assert _refused(reader, path).code == "throttled"
    assert made.guard.windows == before
    assert (made.guard.state(now), made.guard.left_below(0.5, now), made.guard.hold_until) == ("ok", False, None)
    assert made.guard_of(INSTALLATION) is made.guard_of(None) is made.guard


def test_a_hold_of_either_installation_never_holds_the_other(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    now = accounts.primary.clock[0]
    made = _provider(accounts, key, Authorized())
    made.verify()
    accounts.second.answers[("GET", "/installation/repositories")] = (
        403,
        {"message": "API rate limit exceeded"},
        _rated(0, now + 300),
    )
    with pytest.raises(DfxAppError):
        made.verify_head_read()  # refused by a rate limit of the other installation, before any verification of it
    assert made.guard_of(SECOND_INSTALLATION).paused_until(now) == now + 300
    assert made.guard.paused_until(now) is None
    # no verified head read installation: a guard without a reading, never the provider's
    assert HeadReaderApp(made).guard_on(RECIPE) == RateGuard()
    accounts.primary.clock[0] = now + 301
    del accounts.second.answers[("GET", "/installation/repositories")]
    made.verify_head_read()
    made.guard.hold(now + 900)
    assert _branch(HeadReaderApp(made)).data == {"commit": {"sha": RECIPE_HEAD}}


def test_the_providers_own_installation_and_reader_are_unchanged(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    made = _verified(accounts, key)
    status = made.status()
    assert (status["dfx_app"], status["installation_id"], status["account_id"]) == (
        "verified",
        INSTALLATION,
        ACCOUNT_ID,
    )
    accounts.primary.answers[("GET", "/repos/DFXswiss/agent/branches/develop")] = (
        200,
        {"commit": {"sha": "c" * 40}},
        {},
    )
    reader = ReaderApp(made)
    assert asyncio.run(reader.rest("/repos/DFXswiss/agent/branches/develop")).data["commit"]["sha"] == "c" * 40
    [mint] = [call for call in accounts.primary.mints() if call.body.get("repositories")]
    assert mint.path == f"/app/installations/{INSTALLATION}/access_tokens"
    assert mint.body["permissions"] == dict(identity_file.load().operations["pulls.read"].permissions)
    # the primary reader never reaches the second account: refused before any token
    error = _refused(reader, f"/repos/{RECIPE}/branches/main")
    assert (error.code, error.message) == ("forbidden", "dfx_app repo_outside_account")
    # the head read client never reaches the primary account
    error = _refused(HeadReaderApp(made), "/repos/DFXswiss/agent/branches/develop")
    assert (error.code, error.message) == ("forbidden", "dfx_app repo_outside_account")
    # the head read installation's tokens are kept under their own installation, never under the primary's
    keys = made.kept_keys()
    assert {key.installation_id for key in keys} == {INSTALLATION}
    _branch(HeadReaderApp(made))
    assert {key.installation_id for key in made.kept_keys()} == {INSTALLATION, SECOND_INSTALLATION}


def test_without_an_authorization_nothing_of_it_is_read_and_the_provider_is_as_before(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    made = _verified(accounts, key, Authorized(bound=None))
    assert made.head_read_installation() is None
    assert made.ready()
    assert accounts.second.calls == []
    error = _refused(HeadReaderApp(made), f"/repos/{RECIPE}/branches/main")
    assert (error.code, error.message) == ("forbidden", "dfx_app head_read_unbound")
    # a provider built without the authorization's reader refuses it as not configured
    plain = DfxAppProvider(
        DfxAppCredentials(INSTALLATION, key),
        identity_file.load(),
        tenant=TENANT,
        origin=PRD,
        binding=Bindings(),
        transport=httpx.MockTransport(accounts.handler),
        clock=lambda: accounts.primary.clock[0],
    )
    plain.verify()
    with pytest.raises(DfxAppError) as raised:
        plain.verify_head_read()
    assert raised.value.code == "head_read_not_configured"


# --- refusals of the verification -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("authorized", "change", "code"),
    [
        (Authorized(bound=Binding(ambiguous=True)), None, "head_read_ambiguous"),
        (Authorized(failing=True), None, "binding_unavailable"),
        (Authorized(bound=Binding(INSTALLATION, SECOND_ACCOUNT_ID)), None, "head_read_same_as_primary"),
        (Authorized(bound=Binding(SECOND_INSTALLATION, ACCOUNT_ID)), None, "head_read_same_as_primary"),
        (Authorized(bound=Binding(SECOND_INSTALLATION, 9999)), None, "head_read_mismatch"),
        (Authorized(), {"app_id": APP_ID + 1}, "head_read_mismatch"),
        (Authorized(), {"id": SECOND_INSTALLATION + 1}, "head_read_mismatch"),
        (Authorized(), {"target_type": "User"}, "head_read_mismatch"),
        (Authorized(), {"suspended_at": "2026-12-21T00:00:00Z"}, "head_read_suspended"),
        (Authorized(), {"permissions": {"metadata": "read"}}, "permission_missing"),
    ],
)
def test_every_mismatch_refuses_the_head_read_installation_alone(
    key: rsa.RSAPrivateKey, authorized: Authorized, change: dict[str, Any] | None, code: str
) -> None:
    accounts = Accounts()
    if change is not None:
        accounts.second.installation.update(change)
    made = _provider(accounts, key, authorized)
    made.verify()
    with pytest.raises(DfxAppError) as raised:
        made.verify_head_read()
    assert raised.value.code == code
    assert made.head_read_installation() is None
    assert made.ready()  # the provider's own installation is untouched
    assert not any(call.body and call.body.get("repositories") for call in _second_mints(accounts))
    error = _refused(HeadReaderApp(made), f"/repos/{RECIPE}/branches/main")
    assert error.message == f"dfx_app {code}"


def test_a_missing_installation_and_a_failed_scope_read_refuse(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    accounts.second.installation_status = 404
    made = _provider(accounts, key, Authorized())
    made.verify()
    with pytest.raises(DfxAppError) as raised:
        made.verify_head_read()
    assert raised.value.code == "head_read_installation_missing"
    accounts = Accounts()
    accounts.second.answers[("GET", "/installation/repositories")] = (500, {"message": "boom"}, {})
    made = _provider(accounts, key, Authorized())
    made.verify()
    with pytest.raises(DfxAppError) as raised:
        made.verify_head_read()
    assert raised.value.code == "invalid_answer"
    assert made.head_read_installation() is None


# --- refusals of the read -----------------------------------------------------------------------------------------


def test_only_the_branch_read_of_a_reached_repository_of_the_second_account(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    made = _verified(accounts, key)
    reader = HeadReaderApp(made)
    before = len(_second_mints(accounts))
    for path, message in (
        (f"/repos/{SECOND_ACCOUNT}/other/branches/main", "dfx_app repo_outside_scope"),  # not selected for it
        ("/repos/third-org/image-recipe/branches/main", "dfx_app repo_outside_account"),
        (f"/repos/{RECIPE}/contents/Dockerfile", "dfx_app path_refused"),
        (f"/repos/{RECIPE}/pulls", "dfx_app path_refused"),
        (f"/repos/{RECIPE}", "dfx_app path_refused"),
    ):
        error = _refused(reader, path)
        assert (error.code, error.message) == ("forbidden", message), path
    with pytest.raises(GitHubAppError) as raised:
        asyncio.run(reader.rest(f"/repos/{RECIPE}/branches/main", {"per_page": 1}))
    assert raised.value.message == "dfx_app path_refused"
    with pytest.raises(GitHubAppError) as raised:
        asyncio.run(reader.graphql("query { rateLimit { remaining resetAt } }", {"owner": SECOND_ACCOUNT, "name": "x"}))
    assert raised.value.message == "dfx_app graphql_refused"
    assert len(_second_mints(accounts)) == before  # nothing minted for any of them
    # another organization is refused before any request
    with pytest.raises(DfxAppError) as refused:
        made.head_client(RECIPE, tenant=OTHER_TENANT)
    assert refused.value.code == "cross_tenant"


def test_a_withdrawn_authorization_ends_the_read_and_drops_its_tokens(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    authorized = Authorized()
    made = _verified(accounts, key, authorized)
    client = made.head_client(RECIPE, tenant=TENANT)  # a client made before the withdrawal
    assert client.request("GET", f"/repos/{RECIPE}/branches/main").status == 200
    authorized.bound = None
    assert made.verify_head_read() is None
    assert {key.installation_id for key in made.kept_keys()} <= {INSTALLATION}
    with pytest.raises(DfxAppError) as raised:
        client.request("GET", f"/repos/{RECIPE}/branches/main")
    assert raised.value.code == "head_read_unbound"
    assert made.ready()


def test_the_providers_own_refusal_ends_the_head_read_installation(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    bindings = Bindings()
    made = _provider(accounts, key, Authorized(), binding=bindings)
    made.verify()
    made.verify_head_read()
    client = made.head_client(RECIPE, tenant=TENANT)
    bindings.bound.clear()  # the organization removed its record with the App
    with pytest.raises(DfxAppError):
        made.verify()
    assert made.head_read_installation() is None
    with pytest.raises(DfxAppError) as raised:
        client.request("GET", f"/repos/{RECIPE}/branches/main")
    assert raised.value.code == "org_not_bound"
    with pytest.raises(DfxAppError) as raised:
        made.verify_head_read()
    assert raised.value.code == "org_not_bound"


def test_a_refusal_of_the_own_binding_during_the_check_drops_its_result(key: rsa.RSAPrivateKey) -> None:
    """The provider's own binding is refused (`_refuse`, another job thread) while the head read installation is asked
    for at GitHub: the result of that check is dropped, also once the own binding verifies again, until the head read
    installation is verified again itself."""
    accounts = Accounts()
    bindings = Bindings()
    made = _provider(accounts, key, Authorized(), binding=bindings)
    made.verify()
    accounts.meanwhile.append(lambda: made._refuse("org_not_bound"))
    with pytest.raises(DfxAppError) as raised:
        made.verify_head_read()
    assert raised.value.code == "org_not_bound"
    assert made.head_read_installation() is None
    made.verify()  # the own binding holds again
    assert made.ready()
    assert made.head_read_installation() is None
    with pytest.raises(DfxAppError):
        made.head_client(RECIPE, tenant=TENANT)
    assert made.verify_head_read() is not None  # its own next verification
    assert made.head_read_installation() == (SECOND_INSTALLATION, SECOND_ACCOUNT_ID)


def test_a_refusal_and_new_verification_of_the_own_binding_during_the_check_drop_its_result(
    key: rsa.RSAPrivateKey,
) -> None:
    """The own binding is refused and verified again while the head read installation is asked for at GitHub: the
    provider is verified when the check ends, so only the count of refusals tells, and the result is dropped
    (`unverified`) until the head read installation is verified again itself."""
    accounts = Accounts()
    made = _provider(accounts, key, Authorized())
    made.verify()

    def refused_and_verified_again() -> None:
        made._refuse("org_not_bound")
        made.verify()

    accounts.meanwhile.append(refused_and_verified_again)
    with pytest.raises(DfxAppError) as raised:
        made.verify_head_read()
    assert raised.value.code == "unverified"
    assert made.ready()
    assert made.head_read_installation() is None
    made.verify()
    assert made.head_read_installation() is None
    assert made.verify_head_read() is not None


class _ReleaseHook:
    """The provider's lock, which runs `hook` once right after the first release that follows `armed()`: a refusal of
    another job thread that takes the lock exactly then."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.hook: Any = None
        self.armed = False

    def __enter__(self) -> Any:
        return self.inner.__enter__()

    def __exit__(self, *exc: object) -> Any:
        found = self.inner.__exit__(*exc)
        if self.armed and self.hook is not None:
            hook, self.hook = self.hook, None
            hook()
        return found


def test_a_refusal_right_after_the_check_is_never_undone_by_the_store(key: rsa.RSAPrivateKey) -> None:
    """The own binding is refused by another job thread at the first moment the lock is free after the head read
    installation was checked: whatever `verify_head_read` stored before that refusal is dropped by it, and nothing
    is stored after it - the check and the store are one hold of the lock."""
    accounts = Accounts()
    made = _provider(accounts, key, Authorized())
    made.verify()
    hooked = _ReleaseHook(made._lock)
    made._lock = hooked  # type: ignore[assignment]
    checked = made._head_checked

    def check_then_arm(installation_id: int, account_id: int) -> Any:
        found = checked(installation_id, account_id)
        hooked.hook, hooked.armed = (lambda: made._refuse("org_not_bound")), True
        return found

    made._head_checked = check_then_arm  # type: ignore[method-assign]
    made.verify_head_read()
    assert made.head_read_installation() is None
    made.verify()
    assert made.ready()
    assert made.head_read_installation() is None


def test_a_stale_verification_reads_nothing_until_the_next_one(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    made = _verified(accounts, key)
    client = made.head_client(RECIPE, tenant=TENANT)
    accounts.primary.clock[0] += VERIFY_SECONDS + 1
    assert made.head_read_installation() is None
    assert not made.head_read_covers(RECIPE)
    with pytest.raises(DfxAppError) as raised:
        client.request("GET", f"/repos/{RECIPE}/branches/main")
    assert raised.value.code == "head_read_stale"
    made.verify()
    made.verify_head_read()
    assert client.request("GET", f"/repos/{RECIPE}/branches/main").status == 200


# --- the job and the switch -------------------------------------------------------------------------------------------


def test_the_job_verifies_it_only_while_the_switch_is_on(
    key: rsa.RSAPrivateKey, caplog: pytest.LogCaptureFixture
) -> None:
    accounts = Accounts()
    made = _provider(accounts, key, Authorized())
    shared.configure(made)
    try:
        off = SimpleNamespace(
            config=SimpleNamespace(features=Switches("prd")), pool=None, clock=lambda: datetime.now(UTC)
        )
        assert verify_jobs.verify(off) == 1
        assert made.head_read_installation() is None
        assert accounts.second.calls == []
        switches = Switches("prd", frozenset({HEAD_READ_INSTALLATION}))
        on = SimpleNamespace(config=SimpleNamespace(features=switches), clock=lambda: datetime.now(UTC))
        with caplog.at_level(logging.INFO, logger="agent_hub.dfx_app"):
            assert verify_jobs.verify(on) == 1
        assert made.head_read_installation() == (SECOND_INSTALLATION, SECOND_ACCOUNT_ID)
        assert f"dfx_app.head_read ok installation_id={SECOND_INSTALLATION}" in caplog.text
        assert "ghs_" not in caplog.text
    finally:
        shared.configure(None)


def test_the_client_exists_only_with_the_switch_and_the_one_app(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    made = _verified(accounts, key)
    on = Switches("prd", frozenset({HEAD_READ_INSTALLATION}))
    config = SimpleNamespace(features=on, dfx_app=object(), core_repos_org=TENANT)
    shared.configure(made)
    try:
        assert github_access.head_reader_for(SimpleNamespace(**{**vars(config), "features": Switches("prd")})) is None
        assert github_access.head_reader_for(SimpleNamespace(**{**vars(config), "dfx_app": None})) is None
        found = github_access.head_reader_for(config)
        assert isinstance(found, HeadReaderApp)
        assert github_access.head_reader_for(config, found) is found
    finally:
        shared.configure(None)
    assert github_access.head_reader_for(config) is None  # no provider: no client


# --- the central builds: the client of a rule, decided at use -------------------------------------------------------


class Connection:
    """The two statements of `centralbuilds.jobs.head_allowed`, answered from the organization's current rows."""

    def __init__(self, authorization: list[tuple[int, int]], setting: list[str] | None) -> None:
        self.authorization = authorization
        self.setting = setting
        self.statements: list[str] = []

    def execute(self, query: str, params: Any = None) -> Any:
        self.statements.append(query)
        if query == HEAD_READ_BOUND:
            assert params == (TENANT, APP_ID)
            return SimpleNamespace(fetchall=lambda: list(self.authorization))
        assert "hub.core_pull_overview" in query
        assert params == (TENANT,)
        return SimpleNamespace(fetchone=lambda: None if self.setting is None else (self.setting,))


def _heads(made: DfxAppProvider, listed: set[str], allowed: frozenset[str]) -> builds.Heads:
    scope = github_access.Scope(TENANT)
    scope.set_installed(frozenset({"dfxswiss/agent"}))
    scope._listed = frozenset(listed)  # what the projected list `hub.core_repo` holds now
    heads = builds.Heads(ReaderApp(made), scope, HeadReaderApp(made))
    heads.head_allowed = allowed
    return heads


def test_the_head_read_is_allowed_only_by_the_current_setting_and_authorization(key: rsa.RSAPrivateKey) -> None:
    made = _verified(Accounts(), key)
    verified = made.head_read_installation()
    current = Connection([(SECOND_INSTALLATION, SECOND_ACCOUNT_ID)], ["DFXswiss/agent", RECIPE.upper()])
    assert builds.head_allowed(current, TENANT, APP_ID, verified) == {"dfxswiss/agent", RECIPE}
    assert len(current.statements) == 2
    # the authorization withdrawn, ambiguous or naming another installation than the verified one: nothing
    for rows in ([], [(SECOND_INSTALLATION, SECOND_ACCOUNT_ID), (9, 9)], [(8888, SECOND_ACCOUNT_ID)]):
        assert builds.head_allowed(Connection(rows, [RECIPE]), TENANT, APP_ID, verified) == frozenset()
    # no setting row, or the repository taken off the setting: nothing of it
    authorized = [(SECOND_INSTALLATION, SECOND_ACCOUNT_ID)]
    assert builds.head_allowed(Connection(authorized, None), TENANT, APP_ID, verified) == frozenset()
    assert builds.head_allowed(Connection(authorized, ["DFXswiss/agent"]), TENANT, APP_ID, verified) == {
        "dfxswiss/agent"
    }
    # nothing verified: not even a statement
    idle = Connection(authorized, [RECIPE])
    assert builds.head_allowed(idle, TENANT, APP_ID, None) == frozenset()
    assert idle.statements == []


def test_the_rule_reads_through_the_head_read_installation_only_where_every_side_holds(
    key: rsa.RSAPrivateKey,
) -> None:
    made = _verified(Accounts(), key)
    listed = {"dfxswiss/agent", RECIPE}
    heads = _heads(made, listed, frozenset(listed))
    assert heads._reader("DFXswiss/agent", TENANT) is heads.app  # the primary scope first, as before
    assert heads._reader(RECIPE, TENANT) is heads.head_app
    # another organization's rule: neither
    assert heads._reader(RECIPE, OTHER_TENANT) is None
    # removed from the setting while the projection still lists it (the sync lags): fail closed
    assert _heads(made, listed, frozenset({"dfxswiss/agent"}))._reader(RECIPE, TENANT) is None
    # in the setting but not yet in the projection (the sync lags the other way): fail closed as well
    assert _heads(made, {"dfxswiss/agent"}, frozenset(listed))._reader(RECIPE, TENANT) is None
    # the switch off: no head read client, the rule reads `not_found` as before
    off = _heads(made, listed, frozenset(listed))
    off.head_app = None
    assert off._reader(RECIPE, TENANT) is None


def test_a_pass_reads_the_recipe_head_and_refuses_it_after_the_setting_dropped_it(key: rsa.RSAPrivateKey) -> None:
    made = _verified(Accounts(), key)
    listed = {"dfxswiss/agent", RECIPE}
    rule = SimpleNamespace(id="rule-1", field=lambda name: {"repo": RECIPE, "branch": "main"}[name])
    heads = _heads(made, listed, frozenset(listed))
    try:
        found = heads.read([rule], {"rule-1": TENANT})  # type: ignore[list-item]
        assert (found["rule-1"].head, found["rule-1"].code) == (RECIPE_HEAD, None)
    finally:
        heads.loop.close()
    heads = _heads(made, listed, frozenset({"dfxswiss/agent"}))
    try:
        found = heads.read([rule], {"rule-1": TENANT})  # type: ignore[list-item]
        assert (found["rule-1"].head, found["rule-1"].code, found["rule-1"].status) == (None, "not_found", 404)
    finally:
        heads.loop.close()


def test_a_failed_head_read_records_the_quota_of_the_installation_that_read(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    now, soon = time.time(), int(time.time()) + 1800
    made = _verified(accounts, key)
    made.guard.observe(7000, soon, now=now, limit=7850)
    path = ("GET", f"/repos/{RECIPE}/branches/main")
    accounts.second.answers[path] = (404, {"message": "Branch not found"}, _rated(4321, soon))
    rule = SimpleNamespace(id="rule-1", field=lambda name: {"repo": RECIPE, "branch": "main"}[name])
    # outside every scope nothing is sent, and the record shows the hub's own quota; else that of the one that read
    for allowed, quota in ((frozenset(), (7000, 7850)), (frozenset({RECIPE}), (4321, 5000))):
        heads = _heads(made, {RECIPE}, allowed)
        try:
            found = heads.read([rule], {"rule-1": TENANT})["rule-1"]  # type: ignore[list-item]
        finally:
            heads.loop.close()
        assert (found.code, found.status, (found.remaining, found.limit)) == ("not_found", 404, quota)


# --- every further branch of the changed code -------------------------------------------------------------------------


def test_a_moved_authorization_drops_the_old_installations_tokens_and_refuses_its_clients(
    key: rsa.RSAPrivateKey,
) -> None:
    accounts = Accounts()
    authorized = Authorized()
    made = _verified(accounts, key, authorized)
    client = made.head_client(RECIPE, tenant=TENANT)  # a client of the first installation
    assert SECOND_INSTALLATION in {key.installation_id for key in made.kept_keys()}
    authorized.bound = Binding(THIRD_INSTALLATION, SECOND_ACCOUNT_ID)
    assert made.head_read_installation() == (SECOND_INSTALLATION, SECOND_ACCOUNT_ID)
    made.verify_head_read()
    assert made.head_read_installation() == (THIRD_INSTALLATION, SECOND_ACCOUNT_ID)
    assert SECOND_INSTALLATION not in {key.installation_id for key in made.kept_keys()}
    with pytest.raises(DfxAppError) as raised:
        client.request("GET", f"/repos/{RECIPE}/branches/main")
    assert raised.value.code == "head_read_mismatch"
    assert _branch(HeadReaderApp(made)).data == {"commit": {"sha": RECIPE_HEAD}}
    [read] = [call for call in accounts.third.calls if call.path.startswith("/repos/")]
    assert read.authorization.startswith("Bearer ghs_third")


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [(503, None, "unavailable"), (403, None, "invalid_answer"), (200, [], "invalid_answer")],
)
def test_an_unusable_answer_for_the_installation_refuses(
    key: rsa.RSAPrivateKey, status: int, body: Any, code: str
) -> None:
    accounts = Accounts()
    accounts.second.installation_status = status
    if body is not None:
        accounts.second.installation = body
    made = _provider(accounts, key, Authorized())
    made.verify()
    with pytest.raises(DfxAppError) as raised:
        made.verify_head_read()
    assert raised.value.code == code
    assert made.head_read_installation() is None


def test_a_failed_scope_mint_refuses_and_a_missing_account_is_unverified(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    accounts.second.mint = lambda _body, _token: (500, {"message": "boom"})
    made = _provider(accounts, key, Authorized())
    made.verify()
    with pytest.raises(DfxAppError) as raised:
        made.verify_head_read()
    assert raised.value.code == "invalid_answer"
    made = _provider(Accounts(), key, Authorized())
    made.verify()
    made._account = None  # a verification that named no account (the provider never keeps one, defensively refused)
    with pytest.raises(DfxAppError) as raised:
        made.verify_head_read()
    assert raised.value.code == "unverified"
    assert made.installed_repositories() is None


def test_without_the_operation_in_the_identity_file_nothing_is_read(key: rsa.RSAPrivateKey) -> None:
    loaded = identity_file.load()
    without = replace(
        loaded,
        operations=MappingProxyType({name: found for name, found in loaded.operations.items() if name != "heads.read"}),
    )
    made = _provider(Accounts(), key, Authorized())
    made.identity = without
    made.verify()
    with pytest.raises(DfxAppError) as raised:
        made.verify_head_read()
    assert raised.value.code == "unknown_operation"
    made = _verified(Accounts(), key)
    made.identity = without
    with pytest.raises(DfxAppError) as raised:
        made.head_client(RECIPE, tenant=TENANT)
    assert raised.value.code == "unknown_operation"


def test_a_permission_the_verified_installation_lacks_is_refused_before_a_token(key: rsa.RSAPrivateKey) -> None:
    accounts = Accounts()
    made = _verified(accounts, key)
    before = len(_second_mints(accounts))
    head = made._head
    assert head is not None
    made._head = replace(head, permissions={"metadata": "read"})  # as if the installation granted no contents
    with pytest.raises(DfxAppError) as raised:
        made.head_client(RECIPE, tenant=TENANT)
    assert (raised.value.code, raised.value.message) == ("permission_missing", "contents")
    assert len(_second_mints(accounts)) == before


def test_the_read_of_the_reached_repositories_follows_every_page_up_to_its_bound(key: rsa.RSAPrivateKey) -> None:
    """A full page asks for the next one, and a reach of `MAX_INSTALLED` ends after its last page (the double answers
    every page full)."""
    accounts = Accounts()
    accounts.primary.selected = frozenset(f"repo-{index:03d}" for index in range(100))
    made = _provider(accounts, key, Authorized())
    made.verify()
    found = made.installed_repositories()
    assert found is not None
    assert len(found) == 100
    pages = [call for call in accounts.primary.calls if call.path == "/installation/repositories"]
    assert len(pages) == MAX_INSTALLED // 100


def test_the_job_logs_a_refusal_and_a_withdrawal_and_keeps_its_own_verification(
    key: rsa.RSAPrivateKey, caplog: pytest.LogCaptureFixture
) -> None:
    authorized = Authorized(bound=Binding(ambiguous=True))
    made = _provider(Accounts(), key, authorized)
    shared.configure(made)
    switches = Switches("prd", frozenset({HEAD_READ_INSTALLATION}))
    on = SimpleNamespace(config=SimpleNamespace(features=switches), clock=lambda: datetime.now(UTC))
    try:
        with caplog.at_level(logging.INFO, logger="agent_hub.dfx_app"):
            assert verify_jobs.verify(on) == 1
            assert "dfx_app.head_read refused code=head_read_ambiguous" in caplog.text
            authorized.bound = None
            caplog.clear()
            assert verify_jobs.verify(on) == 1
            assert "dfx_app.head_read" not in caplog.text
        assert made.head_read_installation() is None
        assert made.ready()
    finally:
        shared.configure(None)
