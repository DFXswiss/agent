"""U-HUB-delivery-redelivery-sources (ADR-2032 S1c): the redelivery as each source sends it, and the owners' webhooks
of open decision O-3 behind the switch `github_owner_hook_ledger`.

The App's webhook: the provider of "DFX Agent" and the reader App ask `POST /app/hook/deliveries/{id}/attempts` with
the App's JWT, counted by S0's counter (endpoint `POST /app/hook/deliveries/*/attempts`), seen by S1b's echo as no
write of a repository, a rate limit answer held to the ledger. The owners' webhooks: the provider's token of exactly
"Webhooks" of the organization at write, the list of the organization's webhooks once an hour, those posting to this
hub as sources of kind `owner`, their list, redelivery and budget, and every refusal on the way.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from agent_doubles.github import hookdeliveries, hubseed
from agent_doubles.github import webhooks as gh
from agent_doubles.github.hookdeliveries import HookLedger
from agent_doubles.github.server import GitHubDouble
from agent_hub import github_access, github_calls, github_echo
from agent_hub.deliveryledger import listing, sources
from agent_hub.dfx_app import provider as provider_module
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import OWNER_HOOK_PERMISSIONS, DfxAppError, DfxAppProvider
from agent_hub.features import GITHUB_OWNER_HOOK_LEDGER, Switches
from tests.platform.hub import installation
from tests.platform.hub.deliveryledger.test_listing import double  # noqa: F401 - the networked double's fixture
from tests.platform.hub.dfx_app.support import FULL, NOW, GitHub, installation_of, iso, provider

ORIGIN = "https://hub.example.invalid"
HOOK_URL = ORIGIN + "/v1/github/webhooks"
WITH_HOOKS = {**FULL, "organization_hooks": "write"}


def hooks_double(**answers: tuple[int, Any, dict[str, str]]) -> GitHub:
    """The provider's double of an installation that grants "Webhooks" of the organization at write."""
    found = GitHub(installation=installation_of(4242, "DFXswiss", 1001, WITH_HOOKS))
    for key, answer in answers.items():
        method, _, path = key.partition(" ")
        found.answers[(method, path)] = answer
    return found


def verified(github: GitHub) -> DfxAppProvider:
    made = provider(github, installation.key())
    made.verify()
    return made


def config(*names: str) -> SimpleNamespace:
    return SimpleNamespace(features=Switches("prd", frozenset(names)), public=SimpleNamespace(origin=ORIGIN))


def owners() -> tuple[tuple[str, int], ...]:
    """The owners' webhooks `refresh` keeps."""
    return sources._Owners.hooks


@pytest.fixture(autouse=True)
def no_owner_hooks() -> Iterator[None]:
    """Every test starts and ends without owners' webhooks read."""
    sources._Owners.hooks, sources._Owners.next_at = (), None
    yield
    sources._Owners.hooks, sources._Owners.next_at = (), None


def test_the_provider_redelivers_with_the_app_jwt_and_counts_it() -> None:
    github = GitHub()
    github.answers[("POST", "/app/hook/deliveries/12/attempts")] = (202, {}, {})
    hook = sources.ProviderHook(provider(github, installation.key()))
    before = github_calls.CALLS.snapshot()
    assert hook.redeliver(12) == 202
    [call] = [call for call in github.calls if call.path.endswith("/attempts")]
    assert (call.method, call.path) == ("POST", "/app/hook/deliveries/12/attempts")
    assert call.authorization.startswith("Bearer ey")
    after = github_calls.CALLS.snapshot()
    added = {key: count - before.get(key, 0) for key, count in after.items() if count != before.get(key, 0)}
    assert [(key[0], key[3], key[4]) for key in added] == [("dfx_app", "app", "POST /app/hook/deliveries/*/attempts")]


def test_a_rate_limit_answer_to_a_redelivery_is_its_status_and_holds_the_ledger() -> None:
    github = GitHub()
    reset = str(int(NOW) + 600)
    github.answers[("POST", "/app/hook/deliveries/12/attempts")] = (
        429,
        {"message": "API rate limit exceeded"},
        {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset},
    )
    made = provider(github, installation.key())
    hook = sources.ProviderHook(made)
    assert hook.redeliver(12) == 429
    assert hook.budget(NOW) == 0
    assert made.guard.admits(NOW)  # the guard of every other request stays open
    with pytest.raises(listing.Failed) as failed:
        hook.redeliver(12)
    assert failed.value.code == "throttled"


def test_another_failure_of_the_provider_is_a_listing_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    hook = sources.ProviderHook(provider(GitHub(), installation.key()))

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise DfxAppError("rate_limited")  # without a status: nothing GitHub answered

    monkeypatch.setattr(hook._provider, "hook_redeliver", refuse)
    with pytest.raises(listing.Failed) as failed:
        hook.redeliver(12)
    assert failed.value.code == "rate_limited"


def test_the_reader_app_redelivers_on_the_double_and_the_delivery_arrives(double: GitHubDouble) -> None:  # noqa: F811
    posted: list[str] = []

    def sink(url: str, headers: Any, body: bytes) -> int:
        posted.append(headers["X-GitHub-Delivery"])
        return 502 if len(posted) == 1 else 200

    double.hook_sink = sink
    double.hooks.configure(hubseed.APP_ID, "https://hub.invalid/v1/github/webhooks", b"s" * 32)
    double.hooks.send(hubseed.APP_ID, "ping", gh.ping("synthetic-org", 9, 1), sink=sink, now=int(double.clock()))
    reader = github_access.AppHookDeliveries(
        github_access.Installation("org", installation.credentials(app_id=hubseed.APP_ID), double.url)
    )
    before = github_calls.CALLS.snapshot()
    try:
        [first] = listing.parse_page(*reader.page(None)).attempts
        assert reader.redeliver(first.id) == 202
        assert reader.redeliver(99_999) == 404
        page = listing.parse_page(*reader.page(None))
    finally:
        reader.close()
    assert posted == [first.delivery_id, first.delivery_id]
    assert [(a.delivery_id, a.redelivery, a.status_code) for a in page.attempts] == [
        (first.delivery_id, True, 200),
        (first.delivery_id, False, 502),
    ]
    after = github_calls.CALLS.snapshot()
    added: dict[str, int] = {}
    for key, count in after.items():
        added[key[4]] = added.get(key[4], 0) + count - before.get(key, 0)
    assert {endpoint: count for endpoint, count in added.items() if count} == {
        "GET /app/hook/deliveries": 2,
        "POST /app/hook/deliveries/*/attempts": 2,
    }


def test_the_double_refuses_what_github_refuses(double: GitHubDouble) -> None:  # noqa: F811
    double.hooks.configure(hubseed.APP_ID, "https://hub.invalid/v1/github/webhooks", b"s" * 32)
    sent = double.hooks.send(
        hubseed.APP_ID, "ping", gh.ping("synthetic-org", 9, 1), sink=lambda *a: 502, now=int(double.clock())
    )
    assert sent is not None
    reader = github_access.AppHookDeliveries(
        github_access.Installation("org", installation.credentials(app_id=hubseed.APP_ID), double.url)
    )
    try:
        assert reader._request("POST", "/app/hook/deliveries/first/attempts", {})[0] == 404  # no attempt ID
        double.hooks.refuse = 500
        assert reader.redeliver(sent.id) == 500
        double.hooks.refuse = None
        double.hooks.configure(hubseed.APP_ID, "https://hub.invalid/v1/github/webhooks", b"s" * 32, active=False)
        assert reader.redeliver(sent.id) == 422
    finally:
        reader.close()
    assert double.hooks.requests == 2  # the request without an attempt ID never reached the webhook


def test_the_double_redelivers_only_what_its_list_shows() -> None:
    """GitHub redelivers a listed attempt of its three days only: one kept out of the list or older is `404`."""
    hooks = HookLedger()
    hooks.configure(1, "https://hub.invalid/v1/github/webhooks", b"s" * 32)
    posted: list[bytes] = []

    def sink(url: str, headers: Any, body: bytes) -> int:
        posted.append(body)
        return 200

    hidden = hooks.send(1, "ping", gh.ping("synthetic-org", 9, 1), sink=sink, now=1000, drop=True, listed=False)
    old = hooks.send(1, "ping", gh.ping("synthetic-org", 9, 2), sink=sink, now=1000, drop=True)
    assert hidden is not None
    assert old is not None
    assert hooks.redeliver(1, hidden.id, sink=sink, now=1000) == 404
    assert hooks.redeliver(1, old.id, sink=sink, now=1000 + hookdeliveries.WINDOW_SECONDS + 1) == 404
    assert hooks.redeliver(2, old.id, sink=sink, now=1000) == 404  # an App without a webhook
    assert hooks.redeliver(1, old.id, sink=sink, now=1000, drop=True) == 202  # GitHub took it; the post failed
    assert posted == []
    assert hooks.redeliver(1, old.id, sink=sink, now=1000) == 202
    assert len(posted) == 1


def test_the_echo_takes_no_redelivery_for_a_write_of_a_repository() -> None:
    """S1b's echo sees every request of the counted clients; a redelivery changes no repository, and its echo is the
    delivery itself, which the ledger measures (`agent_hub_github_redelivery_seconds`)."""
    assert github_echo.classify("POST", "/app/hook/deliveries/12/attempts", b"") is None
    found = github_echo.classify("POST", "/orgs/dfxswiss/hooks/7/deliveries/12/attempts", b"")
    assert found is not None
    assert found.family in github_echo.SILENT


def test_the_owner_token_holds_exactly_the_webhooks_permission() -> None:
    github = hooks_double(**{"GET /orgs/DFXswiss/hooks": (200, [], {})})
    made = verified(github)
    assert made.owner_hooks() == ("DFXswiss", [])
    assert made.owner_hooks() == ("DFXswiss", [])
    [mint] = github.mints()  # kept for the second read
    assert mint.body == {"permissions": dict(OWNER_HOOK_PERMISSIONS)}
    [call, _] = github.requests()
    assert call.authorization.startswith("token ghs_")


def test_without_the_permission_no_owner_token_is_minted() -> None:
    github = GitHub()
    made = verified(github)
    with pytest.raises(DfxAppError) as refused:
        made.owner_hooks()
    assert (refused.value.code, refused.value.message) == ("permission_missing", "organization_hooks")
    assert github.mints() == []


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ((422, {"message": "no"}), "not_granted"),
        ((500, {}), "refused"),
        ((201, {"token": "ghp_personal"}), "token_refused"),
        ((201, []), "token_refused"),
        ((201, {"token": "ghs_" + "x" * 36, "permissions": {"organization_hooks": "read"}}), "scope_mismatch"),
        ((201, {"token": "ghs_" + "x" * 36, "permissions": dict(OWNER_HOOK_PERMISSIONS)}), "invalid_answer"),
        (
            (201, {"token": "ghs_" + "x" * 36, "permissions": dict(OWNER_HOOK_PERMISSIONS), "expires_at": iso(NOW)}),
            "invalid_answer",
        ),
        (
            (
                201,
                {
                    "token": "ghs_" + "x" * 36,
                    "permissions": dict(OWNER_HOOK_PERMISSIONS),
                    "expires_at": iso(NOW + provider_module.RENEW_MARGIN_SECONDS),
                },
            ),
            "invalid_answer",  # a token that would be renewed at once is no token
        ),
    ],
)
def test_a_mint_github_does_not_answer_as_asked_is_refused(answer: tuple[int, Any], code: str) -> None:
    github = hooks_double(**{"GET /orgs/DFXswiss/hooks": (200, [], {})})  # a good token would read the list
    github.mint = lambda body, token: answer
    made = verified(github)
    with pytest.raises(DfxAppError) as refused:
        made.owner_hooks()
    assert refused.value.code == code


def test_a_refused_provider_mints_no_owner_token() -> None:
    made = verified(hooks_double())
    made._refusal = "org_not_bound"  # a refusal that came after the verification this call read
    with pytest.raises(DfxAppError) as refused:
        made._owner_token()
    assert refused.value.code == "org_not_bound"


def test_an_unverified_account_mints_no_owner_token(monkeypatch: pytest.MonkeyPatch) -> None:
    made = verified(hooks_double())
    made._account = None
    with pytest.raises(DfxAppError) as refused:
        made._owner_token()
    assert refused.value.code == "unverified"


def test_the_owner_s_webhooks_are_read_from_github_s_list() -> None:
    listed = [
        {"id": 7, "active": True, "config": {"url": HOOK_URL}},
        {"id": 8, "active": False, "config": {"url": HOOK_URL}},
        {"id": 9, "active": True, "config": {}},
        {"id": "10", "active": True, "config": {"url": HOOK_URL}},
        {"id": 0, "active": True, "config": {"url": HOOK_URL}},
        {"id": 11, "active": True, "config": []},
        "no hook",
        {"id": 12, "active": True, "config": {"url": "https://elsewhere.invalid/hook"}},
    ]
    made = verified(hooks_double(**{"GET /orgs/DFXswiss/hooks": (200, listed, {})}))
    assert made.owner_hooks() == ("DFXswiss", [(7, HOOK_URL), (12, "https://elsewhere.invalid/hook")])


@pytest.mark.parametrize(
    ("answer", "code"),
    [((500, {}), "unavailable"), ((200, {}), "invalid_answer"), ((404, []), "invalid_answer")],
)
def test_a_list_of_webhooks_github_does_not_give_is_refused(answer: tuple[int, Any], code: str) -> None:
    made = verified(hooks_double(**{"GET /orgs/DFXswiss/hooks": (*answer, {})}))
    with pytest.raises(DfxAppError) as refused:
        made.owner_hooks()
    assert refused.value.code == code


def test_an_owner_hook_lists_redelivers_and_reads_its_own_budget() -> None:
    reset = str(int(NOW) + 600)
    github = hooks_double(
        **{
            "GET /orgs/DFXswiss/hooks/7/deliveries": (
                200,
                [],
                {"link": '<x?cursor=v1_1>; rel="next"', "x-ratelimit-remaining": "4500", "x-ratelimit-reset": reset},
            ),
            "POST /orgs/DFXswiss/hooks/7/deliveries/12/attempts": (202, {}, {}),
        }
    )
    made = verified(github)
    hook = sources.OwnerHook(made, "dfxswiss", 7)
    assert (hook.hook, hook.kind) == ("owner:dfxswiss/7", "owner")
    assert hook.budget(NOW) is None
    assert hook.page(None) == (200, b"[]", '<x?cursor=v1_1>; rel="next"')
    hook.page("v1_1")
    assert hook.budget(NOW) == 4500
    assert sources.ProviderHook(made).budget(NOW) is None  # the App's JWT reading is another one
    assert hook.redeliver(12) == 202
    paths = [(call.method, call.path) for call in github.requests()]
    assert paths == [
        ("GET", "/orgs/DFXswiss/hooks/7/deliveries"),
        ("GET", "/orgs/DFXswiss/hooks/7/deliveries"),
        ("POST", "/orgs/DFXswiss/hooks/7/deliveries/12/attempts"),
    ]


def test_an_owner_hook_s_failure_is_a_listing_failure() -> None:
    made = verified(GitHub())  # no permission
    hook = sources.OwnerHook(made, "dfxswiss", 7)
    for call in (lambda: hook.page(None), lambda: hook.redeliver(12)):
        with pytest.raises(listing.Failed) as failed:
            call()
        assert failed.value.code == "permission_missing"


def test_the_switch_off_reads_and_lists_no_owner_s_webhook(monkeypatch: pytest.MonkeyPatch) -> None:
    github = hooks_double(
        **{"GET /orgs/DFXswiss/hooks": (200, [{"id": 7, "active": True, "config": {"url": HOOK_URL}}], {})}
    )
    made = verified(github)
    monkeypatch.setattr(shared, "current", lambda: made)
    sources._Owners.hooks = (("dfxswiss", 7),)
    sources.refresh(config(), NOW)
    assert owners() == ()
    assert github.requests() == []
    assert [hook.hook for hook in sources.organization_hooks(config())] == []


def test_the_owner_s_webhooks_that_post_here_are_listed_and_read_once_an_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = [
        {"id": 7, "active": True, "config": {"url": HOOK_URL}},
        {"id": 12, "active": True, "config": {"url": "https://elsewhere.invalid/hook"}},
    ]
    github = hooks_double(**{"GET /orgs/DFXswiss/hooks": (200, listed, {})})
    made = verified(github)
    monkeypatch.setattr(shared, "current", lambda: made)
    on = config(GITHUB_OWNER_HOOK_LEDGER)
    sources.refresh(on, NOW)
    sources.refresh(on, NOW + sources.OWNER_REFRESH_SECONDS - 1)
    assert len(github.requests()) == 1
    [hook] = sources.organization_hooks(on)
    assert isinstance(hook, sources.OwnerHook)
    assert hook.hook == "owner:dfxswiss/7"
    assert "owner:dfxswiss/7" in sources.expected(SimpleNamespace(github_app=None))
    sources.refresh(on, NOW + sources.OWNER_REFRESH_SECONDS)
    assert len(github.requests()) == 2
    found = [source.hook for source in sources.of(SimpleNamespace(github_app=None, features=on.features))]
    assert found == ["app:6080269", "owner:dfxswiss/7"]


def test_a_failed_read_of_the_owner_s_webhooks_is_tried_again_soon(monkeypatch: pytest.MonkeyPatch) -> None:
    github = hooks_double(**{"GET /orgs/DFXswiss/hooks": (500, {}, {})})
    made = verified(github)
    monkeypatch.setattr(shared, "current", lambda: made)
    sources._Owners.hooks = (("dfxswiss", 7),)
    on = config(GITHUB_OWNER_HOOK_LEDGER)
    sources.refresh(on, NOW)
    assert owners() == (("dfxswiss", 7),)  # the webhooks read before stay
    sources.refresh(on, NOW + sources.OWNER_RETRY_SECONDS - 1)
    assert len(github.requests()) == 1
    sources.refresh(on, NOW + sources.OWNER_RETRY_SECONDS)
    assert len(github.requests()) == 2


def test_without_a_verified_provider_no_owner_s_webhook_is_read_or_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    github = hooks_double()
    unverified = provider(github, installation.key())
    sources._Owners.hooks = (("dfxswiss", 7),)
    on = config(GITHUB_OWNER_HOOK_LEDGER)
    for current in (None, unverified):
        monkeypatch.setattr(shared, "current", lambda current=current: current)
        sources.refresh(on, NOW)
        assert sources.organization_hooks(on) == []
    assert github.requests() == []
    assert json.dumps(sources._Owners.hooks) == '[["dfxswiss", 7]]'
