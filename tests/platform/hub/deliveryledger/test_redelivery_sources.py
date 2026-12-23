"""U-HUB-delivery-redelivery-sources (ADR-2032 S1c): the redelivery as each source sends it, the webhook's address,
and the owners' webhooks of decision O-3 behind the switch `github_owner_hook_ledger`.

The App's webhook: the provider of "DFX Agent" and the reader App ask `POST /app/hook/deliveries/{id}/attempts` and
read `GET /app/hook/config` with the App's JWT, counted by S0's counter, seen by S1b's echo as no write of a
repository; GitHub's answer is `listing.Answered`, a rate limit answer held to the ledger. The owners' webhooks: the
provider's token of exactly "Webhooks" of the organization at write, minted as a request of the ledger (never below
its budget floor, a rate limit answer holding only the ledger), kept until its renewal; the list of the organization's
webhooks once an hour, by pages up to the cap, as a request of the ledger as well; those posting to this hub as sources
of kind `owner`, at most `MAX_OWNER_HOOKS_PER_ORG`, with their list, redelivery, address, identity and budget, and
every refusal on the way. Everything is built and tested against the doubles; GitHub's real hooks are checked after
the release (the PR's text names what).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_doubles.github import hookdeliveries, hubseed
from agent_doubles.github import webhooks as gh
from agent_doubles.github.hookdeliveries import HookLedger
from agent_doubles.github.server import GitHubDouble
from agent_hub import github_access, github_calls, github_echo
from agent_hub.deliveryledger import askstore, listing, redelivery, sources
from agent_hub.dfx_app import provider as provider_module
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import OWNER_HOOK_PERMISSIONS, DfxAppError, DfxAppProvider, OwnerHookList
from agent_hub.features import GITHUB_OWNER_HOOK_LEDGER, Switches
from tests.platform.hub import installation
from tests.platform.hub.deliveryledger.test_listing import double  # noqa: F401 - the networked double's fixture
from tests.platform.hub.dfx_app.support import FULL, INSTALLATION, NOW, GitHub, installation_of, iso, provider

ORIGIN = "https://hub.example.invalid"
HOOK_URL = ORIGIN + "/v1/github/webhooks"
ELSEWHERE = "https://elsewhere.invalid/hook"
WITH_HOOKS = {**FULL, "organization_hooks": "write"}
HOOKS_PATH = "/orgs/DFXswiss/hooks"


def hooks_double(**answers: tuple[int, Any, dict[str, str]]) -> GitHub:
    """The provider's double of an installation that grants "Webhooks" of the organization at write."""
    found = GitHub(installation=installation_of(INSTALLATION, "DFXswiss", 1001, WITH_HOOKS))
    for key, answer in answers.items():
        method, _, path = key.partition(" ")
        found.answers[(method, path)] = answer
    return found


def verified(github: GitHub, transport: httpx.BaseTransport | None = None) -> DfxAppProvider:
    made = provider(github, installation.key(), transport=transport)
    made.verify()
    return made


def wrapped(github: GitHub, answer: Callable[[httpx.Request], httpx.Response | None]) -> httpx.MockTransport:
    """The double's transport with `answer` first (None: the double answers)."""

    def handler(request: httpx.Request) -> httpx.Response:
        found = answer(request)
        if found is not None:
            github.calls.append(github_call(request.method, request.url.path, request.headers.get("authorization", "")))
            return found
        return github.handler(request)

    return httpx.MockTransport(handler)


def github_call(method: str, path: str, authorization: str) -> Any:
    from tests.platform.hub.dfx_app.support import Call  # noqa: PLC0415

    return Call(method, path, None, authorization)


def config(*names: str) -> SimpleNamespace:
    return SimpleNamespace(features=Switches("prd", frozenset(names)), public=SimpleNamespace(origin=ORIGIN))


def owners() -> tuple[tuple[str, int, str], ...]:
    """The owners' webhooks `refresh` keeps."""
    return sources._Owners.hooks


def listed(*hooks: tuple[int, str]) -> list[dict[str, Any]]:
    return [{"id": hook_id, "active": True, "config": {"url": url}} for hook_id, url in hooks]


def limited(now: float) -> dict[str, str]:
    return {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(now) + 600)}


def added_endpoints(before: dict[Any, int]) -> dict[str, int]:
    found: dict[str, int] = {}
    for key, count in github_calls.CALLS.snapshot().items():
        found[key[4]] = found.get(key[4], 0) + count - before.get(key, 0)
    return {endpoint: count for endpoint, count in found.items() if count}


@pytest.fixture(autouse=True)
def no_owner_hooks() -> Iterator[None]:
    """Every test starts and ends without owners' webhooks read."""
    sources._Owners.hooks, sources._Owners.next_at = (), None
    yield
    sources._Owners.hooks, sources._Owners.next_at = (), None


# --- the App's webhook through the provider ---


def test_the_provider_redelivers_with_the_app_jwt_and_counts_it() -> None:
    github = GitHub()
    github.answers[("POST", "/app/hook/deliveries/12/attempts")] = (202, {}, {})
    hook = sources.ProviderHook(provider(github, installation.key()))
    assert hook.identity == f"app:{hook._provider.identity.app_id}" == hook.hook
    before = github_calls.CALLS.snapshot()
    assert hook.redeliver(12) == listing.Answered(202)
    [call] = [call for call in github.calls if call.path.endswith("/attempts")]
    assert (call.method, call.path) == ("POST", "/app/hook/deliveries/12/attempts")
    assert call.authorization.startswith("Bearer ey")
    assert added_endpoints(before) == {"POST /app/hook/deliveries/*/attempts": 1}


def test_a_rate_limit_answer_to_a_redelivery_names_its_time_and_holds_the_ledger_only() -> None:
    github = GitHub()
    github.answers[("POST", "/app/hook/deliveries/12/attempts")] = (
        429,
        {"message": "API rate limit exceeded"},
        limited(NOW),
    )
    made = provider(github, installation.key())
    hook = sources.ProviderHook(made)
    assert hook.redeliver(12) == listing.Answered(429, NOW + 600, True)
    assert hook.budget(NOW) == 0
    assert made.guard.admits(NOW)  # the guard of every other request stays open
    with pytest.raises(listing.Failed) as failed:
        hook.redeliver(12)
    assert failed.value.code == "throttled"


def test_a_forbidden_redelivery_is_its_answer_and_holds_nothing() -> None:
    """A `403` without a wait and with points left is no rate limit: GitHub's answer, the ledger not held."""
    github = GitHub()
    github.answers[("POST", "/app/hook/deliveries/12/attempts")] = (
        403,
        {"message": "Resource not accessible by integration"},
        {"x-ratelimit-remaining": "4000", "x-ratelimit-reset": str(int(NOW) + 600)},
    )
    made = provider(github, installation.key())
    hook = sources.ProviderHook(made)
    answer = hook.redeliver(12)
    assert answer == listing.Answered(403, None, False)
    assert listing.asked(answer) == "forbidden"
    assert hook.budget(NOW) == 4000
    assert hook.redeliver(12).status == 403  # sent again: nothing held


def test_another_failure_of_the_provider_is_a_listing_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    hook = sources.ProviderHook(provider(GitHub(), installation.key()))

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise DfxAppError("rate_limited")  # without a status: nothing GitHub answered

    monkeypatch.setattr(hook._provider, "hook_redeliver", refuse)
    with pytest.raises(listing.Failed) as failed:
        hook.redeliver(12)
    assert failed.value.code == "rate_limited"


def test_the_provider_reads_the_webhook_s_address_with_the_app_jwt() -> None:
    github = GitHub()
    github.answers[("GET", "/app/hook/config")] = (200, {"url": HOOK_URL, "content_type": "json"}, {})
    made = provider(github, installation.key())
    hook = sources.ProviderHook(made)
    before = github_calls.CALLS.snapshot()
    assert hook.address() == HOOK_URL
    assert added_endpoints(before) == {"GET /app/hook/config": 1}
    [call] = [call for call in github.calls if call.path == "/app/hook/config"]
    assert call.authorization.startswith("Bearer ey")
    github.answers[("GET", "/app/hook/config")] = (200, {"url": None}, {})
    assert hook.address() is None
    for answer, code in (((500, {}, {}), "unavailable"), ((200, [], {}), "invalid_answer")):
        github.answers[("GET", "/app/hook/config")] = answer
        with pytest.raises(listing.Failed) as failed:
            hook.address()
        assert failed.value.code == code


# --- the App's webhook through the reader App, on the networked double ---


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
    assert reader.identity == f"app:{hubseed.APP_ID}"
    before = github_calls.CALLS.snapshot()
    try:
        [first] = listing.parse_page(*reader.page(None)).attempts
        assert reader.redeliver(first.id).status == 202
        assert reader.redeliver(99_999).status == 404
        assert reader.address() == "https://hub.invalid/v1/github/webhooks"
        page = listing.parse_page(*reader.page(None))
    finally:
        reader.close()
    assert posted == [first.delivery_id, first.delivery_id]
    assert [(a.delivery_id, a.redelivery, a.status_code) for a in page.attempts] == [
        (first.delivery_id, True, 200),
        (first.delivery_id, False, 502),
    ]
    assert added_endpoints(before) == {
        "GET /app/hook/deliveries": 2,
        "POST /app/hook/deliveries/*/attempts": 2,
        "GET /app/hook/config": 1,
    }


def test_the_reader_app_s_address_of_an_app_without_a_webhook_is_a_failure(double: GitHubDouble) -> None:  # noqa: F811
    reader = github_access.AppHookDeliveries(
        github_access.Installation("org", installation.credentials(app_id=hubseed.APP_ID), double.url)
    )
    try:
        with pytest.raises(listing.Failed) as failed:
            reader.address()
    finally:
        reader.close()
    assert failed.value.code == "invalid_answer"


def test_the_reader_app_s_address_of_an_answer_that_is_no_json_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    reader = github_access.AppHookDeliveries(
        github_access.Installation("org", installation.credentials(app_id=hubseed.APP_ID), "https://api.github.invalid")
    )
    try:
        monkeypatch.setattr(reader, "_request", lambda method, path, params: (200, b"{no json", {}))
        with pytest.raises(listing.Failed) as failed:
            reader.address()
        monkeypatch.setattr(reader, "_request", lambda method, path, params: (200, b'{"url": 7}', {}))
        assert reader.address() is None
    finally:
        reader.close()
    assert failed.value.code == "invalid_answer"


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
        assert reader.redeliver(sent.id) == listing.Answered(500)
        double.hooks.refuse = None
        double.hooks.configure(hubseed.APP_ID, "https://hub.invalid/v1/github/webhooks", b"s" * 32, active=False)
        assert reader.redeliver(sent.id).status == 422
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


# --- the owner's token ---


def test_the_owner_token_holds_exactly_the_webhooks_permission_and_is_kept_until_its_renewal() -> None:
    github = hooks_double(**{f"GET {HOOKS_PATH}": (200, [], {})})
    made = verified(github)
    assert made.owner_hooks() == OwnerHookList("DFXswiss", (), False)
    renew_at = NOW + 3600 - provider_module.RENEW_MARGIN_SECONDS
    github.clock[0] = renew_at - 1
    assert made.owner_hooks() == OwnerHookList("DFXswiss", (), False)
    [mint] = github.mints()  # kept for the second read
    assert mint.body == {"permissions": dict(OWNER_HOOK_PERMISSIONS)}
    [call, _] = github.requests()
    assert call.authorization.startswith("token ghs_")
    github.clock[0] = renew_at
    made.owner_hooks()
    assert len(github.mints()) == 2  # renewed at its renewal time, not after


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
    """The mint's own code; through a request of the owner's webhooks a mint failure of `MINT_FAILURES` is
    `token_unavailable` with the mint's code as its message, every other code stays."""
    github = hooks_double(**{f"GET {HOOKS_PATH}": (200, [], {})})  # a good token would read the list
    github.mint = lambda body, token: answer
    made = verified(github)
    with pytest.raises(DfxAppError) as minted:
        made._owner_token()
    assert minted.value.code == code
    with pytest.raises(DfxAppError) as refused:
        made.owner_hooks()
    if code in provider_module.MINT_FAILURES:
        assert (refused.value.code, refused.value.message) == (provider_module.OWNER_TOKEN_UNAVAILABLE, code)
    else:
        assert refused.value.code == code


@pytest.mark.parametrize(("error", "mint"), [(httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "unreachable")])
def test_a_mint_that_fails_before_an_owner_hook_s_request_sends_nothing_and_is_no_answer_of_it(
    error: type[httpx.TransportError], mint: str
) -> None:
    """A mint of the owner's token that times out or reaches nobody fails before the redelivery's POST and before the
    list requests: each raises `token_unavailable` (the mint's code as its message), which the ledger counts as a
    request not sent (`redelivery.SENT_CODES` does not hold it), and no request of the call itself leaves."""
    github = hooks_double(
        **{
            f"GET {HOOKS_PATH}": (200, [], {}),
            f"GET {HOOKS_PATH}/7/deliveries": (200, [], {}),
            f"POST {HOOKS_PATH}/7/deliveries/12/attempts": (202, {}, {}),
        }
    )

    def failing(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/access_tokens") and b"organization_hooks" in request.content:
            raise error("the mint failed", request=request)
        return None

    made = verified(github, wrapped(github, failing))
    hook = sources.OwnerHook(made, "dfxswiss", 7, HOOK_URL)
    for call in (lambda: hook.redeliver(12), lambda: hook.page(None)):
        with pytest.raises(listing.Failed) as failed:
            call()
        assert failed.value.code == provider_module.OWNER_TOKEN_UNAVAILABLE
    with pytest.raises(DfxAppError) as listed:
        made.owner_hooks()
    assert (listed.value.code, listed.value.message) == (provider_module.OWNER_TOKEN_UNAVAILABLE, mint)
    assert provider_module.OWNER_TOKEN_UNAVAILABLE not in redelivery.SENT_CODES
    assert github.requests() == []  # neither the redelivery nor a list request left


def test_a_refused_provider_mints_no_owner_token() -> None:
    made = verified(hooks_double())
    made._refusal = "org_not_bound"  # a refusal that came after the verification this call read
    with pytest.raises(DfxAppError) as refused:
        made._owner_token()
    assert refused.value.code == "org_not_bound"


def test_an_unverified_account_mints_no_owner_token() -> None:
    made = verified(hooks_double())
    made._account = None
    with pytest.raises(DfxAppError) as refused:
        made._owner_token()
    assert refused.value.code == "unverified"
    assert made.account_login() is None


def test_no_owner_token_is_minted_below_the_ledger_s_budget_floor() -> None:
    """The mint is a request of the ledger: below `listing.BUDGET_FLOOR` of the App's JWT reading nothing is sent."""
    github = hooks_double()
    made = verified(github)
    made._ledger_reading = (listing.BUDGET_FLOOR - 1, NOW + 600)
    with pytest.raises(DfxAppError) as refused:
        made._owner_token()
    assert refused.value.code == "throttled"
    assert github.mints() == []
    made._ledger_reading = (listing.BUDGET_FLOOR, NOW + 600)
    made._owner_token()
    assert len(github.mints()) == 1


def test_a_rate_limit_answer_to_the_owner_token_s_mint_holds_only_the_ledger() -> None:
    github = hooks_double()

    def mint(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/access_tokens") and b"organization_hooks" in request.content:
            return httpx.Response(429, json={"message": "API rate limit exceeded"}, headers=limited(NOW))
        return None

    made = verified(github, wrapped(github, mint))
    with pytest.raises(DfxAppError) as refused:
        made.owner_hooks()
    assert refused.value.code == "rate_limited"
    assert made.guard.admits(NOW)  # every other request of the provider goes on
    assert made.hook_budget(NOW) == 0  # the ledger is held
    assert made.hook_budget(NOW + 601) is None


# --- the owner's webhooks ---


def test_the_owner_s_webhooks_are_read_from_github_s_list() -> None:
    answer = [
        {"id": 7, "active": True, "config": {"url": HOOK_URL}},
        {"id": 8, "active": False, "config": {"url": HOOK_URL}},
        {"id": 9, "active": True, "config": {}},
        {"id": "10", "active": True, "config": {"url": HOOK_URL}},
        {"id": 0, "active": True, "config": {"url": HOOK_URL}},
        {"id": 11, "active": True, "config": []},
        "no hook",
        {"id": 12, "active": True, "config": {"url": ELSEWHERE}},
    ]
    github = hooks_double(**{f"GET {HOOKS_PATH}": (200, answer, {})})
    made = verified(github)
    assert made.owner_hooks() == OwnerHookList("DFXswiss", ((7, HOOK_URL), (12, ELSEWHERE)), False)


@pytest.mark.parametrize(("pages", "read", "cut"), [(1, 1, False), (3, 3, False), (4, 4, False), (6, 4, True)])
def test_the_owner_s_webhooks_are_read_by_pages_up_to_the_cap(pages: int, read: int, cut: bool) -> None:
    """`Link` names the next page; at most `OWNER_HOOK_PAGES` are read, and a further page GitHub names is `cut`."""
    github = hooks_double()
    asked: list[str] = []

    def page(request: httpx.Request) -> httpx.Response | None:
        if request.url.path != HOOKS_PATH:
            return None
        number = int(request.url.params["page"])
        asked.append(request.url.params["per_page"])
        headers = {"link": f'<{HOOKS_PATH}?page={number + 1}>; rel="next"'} if number < pages else {}
        return httpx.Response(200, json=listed((number, f"{ORIGIN}/{number}")), headers=headers)

    made = verified(github, wrapped(github, page))
    found = made.owner_hooks()
    assert provider_module.OWNER_HOOK_PAGES == 4
    assert [hook_id for hook_id, _url in found.hooks] == list(range(1, read + 1))
    assert found.cut is cut
    assert asked == ["100"] * read


@pytest.mark.parametrize(
    ("answer", "code"),
    [((500, {}), "unavailable"), ((200, {}), "invalid_answer"), ((404, []), "invalid_answer")],
)
def test_a_list_of_webhooks_github_does_not_give_is_refused(answer: tuple[int, Any], code: str) -> None:
    made = verified(hooks_double(**{f"GET {HOOKS_PATH}": (*answer, {})}))
    with pytest.raises(DfxAppError) as refused:
        made.owner_hooks()
    assert refused.value.code == code


def test_a_rate_limit_answer_to_the_list_of_webhooks_holds_only_the_ledger() -> None:
    github = hooks_double(**{f"GET {HOOKS_PATH}": (403, {"message": "API rate limit exceeded"}, limited(NOW))})
    made = verified(github)
    with pytest.raises(DfxAppError) as refused:
        made.owner_hooks()
    assert refused.value.code == "rate_limited"
    assert made.guard.admits(NOW)
    assert made.hook_budget(NOW, owner=True) == 0
    assert made.hook_budget(NOW) == 0


def test_an_owner_hook_lists_redelivers_and_reads_its_own_budget() -> None:
    reset = str(int(NOW) + 600)
    github = hooks_double(
        **{
            f"GET {HOOKS_PATH}/7/deliveries": (
                200,
                [],
                {"link": '<x?cursor=v1_1>; rel="next"', "x-ratelimit-remaining": "4500", "x-ratelimit-reset": reset},
            ),
            f"POST {HOOKS_PATH}/7/deliveries/12/attempts": (202, {}, {}),
            f"POST {HOOKS_PATH}/7/deliveries/13/attempts": (429, {}, {"retry-after": "60"}),
        }
    )
    made = verified(github)
    hook = sources.OwnerHook(made, "dfxswiss", 7, HOOK_URL)
    assert (hook.hook, hook.kind, hook.identity) == ("owner:dfxswiss/7", "owner", f"installation:{INSTALLATION}")
    assert hook.address() == HOOK_URL
    assert hook.budget(NOW) is None
    assert hook.page(None) == (200, b"[]", '<x?cursor=v1_1>; rel="next"')
    hook.page("v1_1")
    assert hook.budget(NOW) == 4500
    assert sources.ProviderHook(made).budget(NOW) is None  # the App's JWT reading is another one
    assert hook.redeliver(12) == listing.Answered(202)
    assert hook.redeliver(13) == listing.Answered(429, NOW + 60, True)
    paths = [(call.method, call.path) for call in github.requests()]
    assert paths == [
        ("GET", f"{HOOKS_PATH}/7/deliveries"),
        ("GET", f"{HOOKS_PATH}/7/deliveries"),
        ("POST", f"{HOOKS_PATH}/7/deliveries/12/attempts"),
        ("POST", f"{HOOKS_PATH}/7/deliveries/13/attempts"),
    ]


def test_an_owner_hook_s_failure_is_a_listing_failure() -> None:
    made = verified(GitHub())  # no permission
    hook = sources.OwnerHook(made, "dfxswiss", 7, HOOK_URL)
    for call in (lambda: hook.page(None), lambda: hook.redeliver(12)):
        with pytest.raises(listing.Failed) as failed:
            call()
        assert failed.value.code == "permission_missing"


# --- `refresh`: the owners' webhooks the ledger follows ---


def test_this_hub_s_webhook_address() -> None:
    assert sources.webhook_address(config()) == HOOK_URL


def test_the_switch_off_reads_and_lists_no_owner_s_webhook(monkeypatch: pytest.MonkeyPatch) -> None:
    github = hooks_double(**{f"GET {HOOKS_PATH}": (200, listed((7, HOOK_URL)), {})})
    made = verified(github)
    monkeypatch.setattr(shared, "current", lambda: made)
    sources._Owners.hooks = (("dfxswiss", 7, HOOK_URL),)
    assert sources.refresh(config(), NOW) == []
    assert owners() == ()
    assert github.requests() == []
    assert [hook.hook for hook in sources.organization_hooks(config())] == []


def test_the_owner_s_webhooks_that_post_here_are_listed_and_read_once_an_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    github = hooks_double(**{f"GET {HOOKS_PATH}": (200, listed((7, HOOK_URL), (12, ELSEWHERE)), {})})
    made = verified(github)
    monkeypatch.setattr(shared, "current", lambda: made)
    on = config(GITHUB_OWNER_HOOK_LEDGER)
    assert sources.refresh(on, NOW) == [askstore.OwnerHooks("dfxswiss", 2, 1, 1, False)]
    assert sources.refresh(on, NOW + sources.OWNER_REFRESH_SECONDS - 1) == []
    assert len(github.requests()) == 1
    [hook] = sources.organization_hooks(on)
    assert isinstance(hook, sources.OwnerHook)
    assert (hook.hook, hook.address()) == ("owner:dfxswiss/7", HOOK_URL)
    assert "owner:dfxswiss/7" in sources.expected(SimpleNamespace(github_app=None))
    sources.refresh(on, NOW + sources.OWNER_REFRESH_SECONDS)
    assert len(github.requests()) == 2
    found = [source.hook for source in sources.of(SimpleNamespace(github_app=None, features=on.features))]
    assert found == ["app:6080269", "owner:dfxswiss/7"]


def test_at_most_two_owner_s_webhooks_are_followed_the_rest_logged_and_counted(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert sources.MAX_OWNER_HOOKS_PER_ORG == 2
    answer = listed((31, HOOK_URL), (7, HOOK_URL), (12, ELSEWHERE), (19, HOOK_URL))
    github = hooks_double(**{f"GET {HOOKS_PATH}": (200, answer, {"link": '<x?page=5>; rel="next"'})})
    made = verified(github)
    monkeypatch.setattr(shared, "current", lambda: made)
    on = config(GITHUB_OWNER_HOOK_LEDGER)
    with caplog.at_level(logging.WARNING, logger="agent_hub.deliveryledger"):
        found = sources.refresh(on, NOW)
    assert found == [askstore.OwnerHooks("dfxswiss", 16, 3, 2, True)]  # four pages of the same four hooks
    assert owners() == (("dfxswiss", 7, HOOK_URL), ("dfxswiss", 19, HOOK_URL))
    assert [hook.hook for hook in sources.organization_hooks(on)] == ["owner:dfxswiss/7", "owner:dfxswiss/19"]
    assert "3 hooks post here, 2 followed" in caplog.text
    assert "cut at 16" in caplog.text


def test_a_failed_read_of_the_owner_s_webhooks_is_recorded_and_tried_again_soon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github = hooks_double(**{f"GET {HOOKS_PATH}": (500, {}, {})})
    made = verified(github)
    monkeypatch.setattr(shared, "current", lambda: made)
    sources._Owners.hooks = (("dfxswiss", 7, HOOK_URL),)
    on = config(GITHUB_OWNER_HOOK_LEDGER)
    assert sources.refresh(on, NOW) == [askstore.OwnerHooks("dfxswiss", 0, 0, 0, False, "unavailable")]
    assert owners() == (("dfxswiss", 7, HOOK_URL),)  # the webhooks read before stay
    sources.refresh(on, NOW + sources.OWNER_RETRY_SECONDS - 1)
    assert len(github.requests()) == 1
    sources.refresh(on, NOW + sources.OWNER_RETRY_SECONDS)
    assert len(github.requests()) == 2


def test_a_failed_read_without_a_known_login_records_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    made = verified(hooks_double())
    monkeypatch.setattr(shared, "current", lambda: made)
    monkeypatch.setattr(made, "account_login", lambda: None)

    def refuse() -> OwnerHookList:
        raise DfxAppError("unverified")

    monkeypatch.setattr(made, "owner_hooks", refuse)
    assert sources.refresh(config(GITHUB_OWNER_HOOK_LEDGER), NOW) == []


def test_the_owner_s_webhooks_are_not_read_below_the_budget_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hourly list is a request of the ledger: below `listing.BUDGET_FLOOR` of the installation's reading it waits
    `OWNER_RETRY_SECONDS`, and the webhooks read before stay."""
    github = hooks_double(**{f"GET {HOOKS_PATH}": (200, listed((7, HOOK_URL)), {})})
    made = verified(github)
    monkeypatch.setattr(shared, "current", lambda: made)
    sources._Owners.hooks = (("dfxswiss", 7, HOOK_URL),)
    made._owner_reading = (listing.BUDGET_FLOOR - 1, NOW + 3600)
    on = config(GITHUB_OWNER_HOOK_LEDGER)
    assert sources.refresh(on, NOW) == []
    assert github.requests() == []
    assert owners() == (("dfxswiss", 7, HOOK_URL),)
    made._owner_reading = (listing.BUDGET_FLOOR, NOW + 3600)
    assert sources.refresh(on, NOW + sources.OWNER_RETRY_SECONDS - 1) == []
    assert sources.refresh(on, NOW + sources.OWNER_RETRY_SECONDS) == [askstore.OwnerHooks("dfxswiss", 1, 1, 1, False)]


def test_without_a_verified_provider_no_owner_s_webhook_is_read_or_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    github = hooks_double()
    unverified = provider(github, installation.key())
    sources._Owners.hooks = (("dfxswiss", 7, HOOK_URL),)
    on = config(GITHUB_OWNER_HOOK_LEDGER)
    for current in (None, unverified):
        monkeypatch.setattr(shared, "current", lambda current=current: current)
        assert sources.refresh(on, NOW) == []
        assert sources.organization_hooks(on) == []
    assert github.requests() == []
    assert owners() == (("dfxswiss", 7, HOOK_URL),)
