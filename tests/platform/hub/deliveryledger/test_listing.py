"""U-HUB-delivery-ledger-listing (ADR-2032 S1): GitHub's list of a webhook's deliveries as the hub reads it, the gap
reason of each answer, the sources of the hooks it may list (only the webhooks of the Apps it holds the key of: the
owners' webhooks need the permission "Webhooks", which is not set), and the reader App's list on the networked GitHub
double, counted by S0's counter as every request of its client (the redelivery: `test_redelivery_sources`)."""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization

from agent_doubles.github import hubseed
from agent_doubles.github import webhooks as gh
from agent_doubles.github.server import GitHubDouble
from agent_hub import github_access, github_calls
from agent_hub.deliveryledger import ledger, listing, sources, store
from agent_hub.dfx_app import provider as provider_module
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.pulls.github_app import MAX_WAIT_SECONDS
from tests.platform.hub import installation
from tests.platform.hub.dfx_app.support import GitHub, provider
from tests.platform.runner.credentials.kit import github_port

_PORTS = itertools.count(40)


def item(**fields: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": 7,
        "guid": "0b989ba4-242f-11e5-81e1-c7b6966d2516",
        "delivered_at": "2026-12-22T10:00:00Z",
        "redelivery": False,
        "status_code": 502,
        "event": "pull_request",
        "action": "opened",
        "installation_id": 11,
        "repository_id": 22,
    }
    found.update(fields)
    return found


def test_an_attempt_keeps_github_s_fields() -> None:
    found = listing.attempt_of(item())
    assert found == listing.Attempt(
        7,
        "0b989ba4-242f-11e5-81e1-c7b6966d2516",
        datetime(2026, 12, 22, 10, tzinfo=UTC),
        False,
        502,
        "pull_request",
        "opened",
        11,
        22,
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"id": 0},
        {"id": True},
        {"id": "7"},
        {"guid": "a b"},
        {"guid": 5},
        {"delivered_at": "2026-12-22T10:00:00"},
        {"delivered_at": "yesterday"},
        {"delivered_at": None},
        {"status_code": 1000},
        {"status_code": -1},
        {"status_code": True},
        {"status_code": "200"},
    ],
)
def test_an_attempt_not_in_github_s_form_is_left_out(fields: dict[str, Any]) -> None:
    assert listing.attempt_of(item(**fields)) is None
    assert listing.attempt_of("not an object") is None


def test_an_attempt_id_beyond_bigint_is_left_out_and_its_page_keeps_the_rest() -> None:
    """The hub keeps an attempt ID as `bigint`: the largest is kept, the next one is left out like every attempt not
    in GitHub's form, and the page keeps its other attempts, so one such ID never fails a whole page's comparison
    (L5 of Review 2 at df355cbd)."""
    largest = listing.attempt_of(item(id=2**63 - 1))
    assert largest is not None
    assert largest.id == 2**63 - 1
    assert listing.attempt_of(item(id=2**63)) is None
    page = listing.parse_page(200, json.dumps([item(id=2**63), item(id=6)]).encode(), None)
    assert [a.id for a in page.attempts] == [6]


def test_a_field_that_is_no_name_or_id_is_none() -> None:
    found = listing.attempt_of(item(event="Pull Request", action=None, installation_id=-1, repository_id="22"))
    assert found is not None
    assert (found.event, found.action, found.installation_id, found.repository_id) == (None, None, None, None)
    assert listing.attempt_of(item(redelivery="yes")).redelivery is False  # type: ignore[union-attr]


def test_a_page_and_its_next_cursor() -> None:
    link = (
        '<https://api.github.com/app/hook/deliveries?per_page=100&cursor=v1_12>; rel="next", '
        '<https://api.github.com/app/hook/deliveries?per_page=100>; rel="first"'
    )
    page = listing.parse_page(200, json.dumps([item(), item(id=6), "x"]).encode(), link)
    assert [a.id for a in page.attempts] == [7, 6]
    assert page.next_cursor == "v1_12"
    assert listing.parse_page(200, b"[]", None) == listing.Page((), None)


@pytest.mark.parametrize(
    "link",
    [
        None,
        '<https://api.github.com/app/hook/deliveries?per_page=100>; rel="next"',
        '<https://api.github.com/app/hook/deliveries?cursor=a&cursor=b>; rel="next"',
        '<https://api.github.com/app/hook/deliveries?cursor=a%20b>; rel="next"',
        '<https://api.github.com/app/hook/deliveries?cursor=v1_1>; rel="last"',
    ],
)
def test_no_next_cursor(link: str | None) -> None:
    assert listing.next_cursor(link) is None


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (404, b"{}", "hook_missing"),
        (401, b"{}", "unauthorized"),
        (403, b"{}", "rate_limited"),
        (429, b"{}", "rate_limited"),
        (400, b"{}", "cursor_refused"),
        (422, b"{}", "cursor_refused"),
        (500, b"[]", "invalid_answer"),
        (200, b"{}", "invalid_answer"),
        (200, b"not json", "invalid_answer"),
    ],
)
def test_an_answer_that_is_no_list_fails_with_its_code(status: int, body: bytes, code: str) -> None:
    with pytest.raises(listing.Failed) as failed:
        listing.parse_page(status, body, None)
    assert failed.value.code == code


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (200, None),
        (204, None),
        (409, None),
        (400, "request"),
        (403, "owner"),
        (413, "size"),
        (401, "signature"),
        (0, "failed"),
        (404, "failed"),
        (429, "failed"),
        (502, "failed"),
    ],
)
def test_the_reason_a_listed_attempt_keeps(status: int, reason: str | None) -> None:
    assert store.reason_of(status) == reason


@pytest.fixture
def no_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shared, "current", lambda: None)


def test_without_an_app_key_no_hook_is_listed(no_provider: None) -> None:
    assert sources.of(installation.config(org=None)) == []
    assert sources.organization_hooks(installation.config()) == []
    assert sources.expected(SimpleNamespace(github_app=None)) == frozenset()


def test_the_reader_app_s_webhook_is_one_kept_source(no_provider: None) -> None:
    config = installation.config()
    [found] = sources.of(config)
    assert isinstance(found, github_access.AppHookDeliveries)
    assert (found.hook, found.kind) == ("app:4242", "app")
    assert sources.of(config)[0] is found
    assert sources.expected(config) == frozenset({"app:4242"})
    incomplete = SimpleNamespace(github_app=installation.credentials(), core_repos_org=None)
    assert sources.of(incomplete) == []  # not compared without its organization
    assert sources.expected(incomplete) == frozenset({"app:4242"})  # but expected


def test_the_one_app_of_dfx_agent_is_listed_while_its_provider_is_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    double = GitHub()
    made = provider(double, installation.key())
    monkeypatch.setattr(shared, "current", lambda: made)
    assert sources.of(installation.config(org=None)) == []  # not verified yet
    assert "app:6080269" in sources.expected(installation.config(org=None))  # but expected
    made.verify()
    [found] = sources.of(installation.config(org=None))
    assert isinstance(found, sources.ProviderHook)
    assert found.hook == "app:6080269"
    both = sources.of(installation.config())
    assert [hook.hook for hook in both] == ["app:4242", "app:6080269"]


def test_an_owner_hook_joins_the_app_hooks_by_its_own_key(no_provider: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The seam of O-3: what `organization_hooks` names is listed beside the App hooks, and never replaces one."""
    org = sources.ProviderHook.__new__(sources.ProviderHook)
    clash = sources.ProviderHook.__new__(sources.ProviderHook)
    monkeypatch.setattr(
        sources.ProviderHook, "hook", property(lambda self: "app:4242" if self is clash else "owner:x/1")
    )
    monkeypatch.setattr(sources, "organization_hooks", lambda config: [org, clash])
    found = sources.of(installation.config())
    assert [hook.hook for hook in found] == ["app:4242", "owner:x/1"]
    assert isinstance(found[0], github_access.AppHookDeliveries)
    assert found[1] is org


def test_the_provider_lists_with_the_app_jwt() -> None:
    double = GitHub()
    double.answers[("GET", listing.DELIVERIES_PATH)] = (200, [item()], {"link": '<x?cursor=v1_1>; rel="next"'})
    made = provider(double, installation.key())
    hook = sources.ProviderHook(made)
    status, body, link = hook.page(None)
    assert (status, json.loads(body), link) == (200, [item()], '<x?cursor=v1_1>; rel="next"')
    hook.page("v1_1")
    listed = [call for call in double.calls if call.path.startswith("/app/hook")]
    assert [(call.method, call.path) for call in listed] == [
        ("GET", "/app/hook/deliveries"),
        ("GET", "/app/hook/deliveries"),
    ]
    assert all(call.authorization.startswith("Bearer ey") for call in listed)


def test_the_provider_keeps_the_ledger_s_own_reading_apart_from_the_guard() -> None:
    """Defect 3 of Review 1's second pass: the ledger's budget is its own reading of the App's JWT limit, never the
    guard's (which every other answer of the provider feeds), and the ledger's answers never feed the guard."""
    double = GitHub()
    now = double.clock[0]
    reset = str(int(now) + 600)
    made = provider(double, installation.key())
    hook = sources.ProviderHook(made)
    made._observe(httpx.Headers({"x-ratelimit-remaining": "500", "x-ratelimit-reset": str(int(now) + 900)}))
    assert made.guard.reading("core", now).remaining == 500  # an installation answer's reading
    assert hook.budget(now) is None  # is not the ledger's
    double.answers[("GET", listing.DELIVERIES_PATH)] = (
        200,
        [],
        {"x-ratelimit-remaining": "4000", "x-ratelimit-reset": reset},
    )
    hook.page(None)
    assert hook.budget(now) == 4000
    assert made.guard.reading("core", now).remaining == 500  # the ledger's answer did not move the guard
    made._observe(httpx.Headers({"x-ratelimit-remaining": "400", "x-ratelimit-reset": str(int(now) + 900)}))
    assert hook.budget(now) == 4000  # nor does another answer move the ledger's reading
    double.answers[("GET", listing.DELIVERIES_PATH)] = (200, [], {})
    hook.page(None)
    assert hook.budget(now) == 4000  # an answer without the headers keeps the reading
    assert hook.budget(now + 600) is None  # the window of the reading has passed
    double.answers[("GET", listing.DELIVERIES_PATH)] = (
        200,
        [],
        {"x-ratelimit-remaining": "12a", "x-ratelimit-reset": reset},
    )
    hook.page(None)
    assert hook.budget(now) == 4000  # no number: no reading
    latin = httpx.Headers([(b"x-ratelimit-remaining", "1\u00b2".encode("latin-1")), (b"x-ratelimit-reset", b"9")])
    assert provider_module._reading(latin, now) is None  # a digit that is no ASCII digit is no number either


def test_the_provider_keeps_a_rate_limit_of_the_ledger_to_the_ledger() -> None:
    """A rate limit answer to the ledger's own request holds only the ledger - the guard the token mints use stays
    open and keeps its reading."""
    double = GitHub()
    now = double.clock[0]
    reset = str(int(now) + 600)
    made = provider(double, installation.key())
    hook = sources.ProviderHook(made)
    made._observe(httpx.Headers({"x-ratelimit-remaining": "3000", "x-ratelimit-reset": reset}))
    double.answers[("GET", listing.DELIVERIES_PATH)] = (
        403,
        {"message": "API rate limit exceeded"},
        {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset},
    )
    with pytest.raises(listing.Failed) as failed:
        hook.page(None)
    assert failed.value.code == "rate_limited"
    assert made.guard.admits(now)  # never held for the ledger
    assert (
        made.guard.reading("core", now).remaining == 3000
    )  # the ledger's rate limit answer is not the guard's reading
    assert hook.budget(now) == 0
    sent = len(double.calls)
    with pytest.raises(listing.Failed) as failed:
        hook.page(None)
    assert failed.value.code == "throttled"
    assert len(double.calls) == sent  # nothing sent while the ledger is held
    double.clock[0] = now + 601
    assert hook.budget(double.clock[0]) is None
    made.guard.hold(double.clock[0] + 60)
    assert hook.budget(double.clock[0]) == 0  # the guard's own hold holds the ledger too


def test_the_reader_app_keeps_its_own_reading_and_hold() -> None:
    answers: list[httpx.Response] = []

    def answer(request: httpx.Request) -> httpx.Response:
        return answers.pop(0)

    clock = [1_800_000_000.0]
    reader = github_access.AppHookDeliveries(
        github_access.Installation("org", installation.credentials(), "http://127.0.0.1:9"),
        transport=httpx.MockTransport(answer),
        clock=lambda: clock[0],
    )
    assert reader.budget(clock[0]) is None
    answers.append(httpx.Response(200, json=[], headers={"x-ratelimit-remaining": "x", "x-ratelimit-reset": "1"}))
    reader.page(None)
    assert reader.budget(clock[0]) is None  # no number: no reading
    reset = str(int(clock[0]) + 600)
    answers.append(httpx.Response(200, json=[], headers={"x-ratelimit-remaining": "2700", "x-ratelimit-reset": reset}))
    reader.page("v1_1")
    assert reader.budget(clock[0]) == 2700
    assert reader.budget(clock[0] + 600) is None
    # finding 10 of the third pass: a reset GitHub names far ahead is bounded as the provider bounds it
    far = str(int(clock[0]) + 10 * MAX_WAIT_SECONDS)
    answers.append(httpx.Response(200, json=[], headers={"x-ratelimit-remaining": "2600", "x-ratelimit-reset": far}))
    reader.page("v1_2")
    assert reader.budget(clock[0] + MAX_WAIT_SECONDS - 1) == 2600
    assert reader.budget(clock[0] + MAX_WAIT_SECONDS) is None
    answers.append(httpx.Response(429, json={}, headers={"retry-after": "60"}))
    assert reader.page(None)[0] == 429
    assert reader.budget(clock[0]) == 0
    with pytest.raises(listing.Failed) as failed:
        reader.page(None)
    assert failed.value.code == "throttled"
    assert answers == []
    clock[0] += 61
    answers.append(httpx.Response(200, json=[]))
    assert reader.page(None)[0] == 200
    reader.close()


def test_a_reader_app_request_is_bounded_in_size_and_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect 9 of Review 1's second pass: the reader App's list request lasts at most `HOOK_PAGE_SECONDS`; a body
    that trickles past `HOOK_BODY_SECONDS` from its headers ends `timeout`, one too large `invalid_answer`, a request
    that times out `timeout` - counted as `no_answer` by S0's counter."""

    now = [1_800_000_000.0]

    class Trickle(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            now[0] += github_access.HOOK_BODY_SECONDS + 1  # the body's first piece comes after the deadline
            yield b"[]"

    reader = github_access.AppHookDeliveries(
        github_access.Installation("org", installation.credentials(), "http://127.0.0.1:9"),
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Trickle())),
        clock=lambda: now[0],
    )
    with pytest.raises(listing.Failed) as failed:
        reader.page(None)
    assert failed.value.code == "timeout"
    monkeypatch.setattr("agent_hub.pulls.github_app.MAX_BODY_BYTES", 1)
    with pytest.raises(listing.Failed) as failed:
        reader.page(None)
    assert failed.value.code == "invalid_answer"
    # the deadline is checked after each piece, so one read of the client's timeout may pass it (finding 10)
    assert github_access.HOOK_PAGE_SECONDS == 5 * github_access.HOOK_TIMEOUT_SECONDS + github_access.HOOK_BODY_SECONDS
    assert github_access.HOOK_PAGE_SECONDS <= ledger.REQUEST_SECONDS

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer", request=request)

    waiting = github_access.AppHookDeliveries(
        github_access.Installation("org", installation.credentials(), "http://127.0.0.1:9"),
        transport=httpx.MockTransport(slow),
    )
    before = github_calls.CALLS.snapshot()
    with pytest.raises(listing.Failed) as failed:
        waiting.page(None)
    assert failed.value.code == "timeout"
    after = github_calls.CALLS.snapshot()
    added = {key: count - before.get(key, 0) for key, count in after.items() if count != before.get(key, 0)}
    assert [key[5] for key in added] == ["no_answer"]


def test_a_failure_of_the_provider_is_a_listing_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    hook = sources.ProviderHook(provider(GitHub(), installation.key()))

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise DfxAppError("throttled")

    monkeypatch.setattr(hook._provider, "hook_page", refuse)
    with pytest.raises(listing.Failed) as failed:
        hook.page(None)
    assert failed.value.code == "throttled"


@pytest.fixture
def double() -> Iterator[GitHubDouble]:
    public = (
        installation.key()
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    started = GitHubDouble(port=github_port(next(_PORTS))).start()
    started.seed(hubseed.world(public.decode("ascii"), account="synthetic-org", repos=["synthetic-org/alpha"]))
    try:
        yield started
    finally:
        started.stop()


def test_the_reader_app_lists_on_the_double_and_each_request_is_counted(double: GitHubDouble) -> None:
    def failing(url: str, headers: Mapping[str, str], body: bytes) -> int:
        return 502  # the hub never answers 2XX here: every attempt stays a failure

    double.hook_sink = failing
    double.hooks.configure(hubseed.APP_ID, "https://hub.invalid/v1/github/webhooks", b"s" * 32)
    for number in range(3):
        double.hooks.send(
            hubseed.APP_ID, "ping", gh.ping("synthetic-org", 9, number), sink=double.hook_sink, now=int(double.clock())
        )
    reader = github_access.AppHookDeliveries(
        github_access.Installation("org", installation.credentials(app_id=hubseed.APP_ID), double.url)
    )
    before = github_calls.CALLS.snapshot()
    try:
        status, body, link = reader.page(None)
        page = listing.parse_page(status, body, link)
        assert [a.status_code for a in page.attempts] == [502, 502, 502]
        assert page.next_cursor is None
    finally:
        reader.close()
    after = github_calls.CALLS.snapshot()
    added = {key: count - before.get(key, 0) for key, count in after.items() if count != before.get(key, 0)}
    assert added == {("installation", "none", "none", "app", "GET /app/hook/deliveries", "counted", "ok"): 1}


def test_a_reader_app_request_that_gets_no_answer_is_a_listing_failure() -> None:
    reader = github_access.AppHookDeliveries(
        github_access.Installation("org", installation.credentials(), "http://127.0.0.1:9"),
        transport=httpx.MockTransport(lambda request: (_ for _ in ()).throw(httpx.ConnectError("down"))),
    )
    with pytest.raises(listing.Failed) as failed:
        reader.page("v1_1")
    assert failed.value.code == "unreachable"
