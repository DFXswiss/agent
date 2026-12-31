"""U-HUB-delivery-redelivery-sources (ADR-2032 S1c): the redelivery as each source sends it, and the webhook's address.

The App's webhook: the provider of "DFX Agent" and the reader App ask `POST /app/hook/deliveries/{id}/attempts` and
read `GET /app/hook/config` and `GET /app/hook/deliveries/{id}` with the App's JWT, counted by S0's counter, seen by
S1b's echo as no write of a repository; GitHub's answer is `listing.Answered`, a rate limit answer held to the ledger.
The owners' webhooks have no source: their list and redelivery need the organization permission "Webhooks", which is not
set (`sources.organization_hooks`, tested in `test_listing.py`). Everything is built and tested against the doubles;
GitHub's real hooks are checked after the release (the PR's text names what).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_doubles.github import hookdeliveries, hubseed
from agent_doubles.github import webhooks as gh
from agent_doubles.github.hookdeliveries import HookLedger
from agent_doubles.github.server import GitHubDouble
from agent_hub import github_access, github_calls, github_echo
from agent_hub.deliveryledger import listing, redelivery, sources
from agent_hub.dfx_app.provider import DfxAppError
from tests.platform.hub import installation
from tests.platform.hub.deliveryledger.test_listing import double  # noqa: F401 - the networked double's fixture
from tests.platform.hub.dfx_app.support import NOW, Bindings, GitHub, provider

ORIGIN = "https://hub.example.invalid"
HOOK_URL = ORIGIN + "/v1/github/webhooks"


def limited(now: float) -> dict[str, str]:
    return {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(now) + 600)}


def added_endpoints(before: dict[Any, int]) -> dict[str, int]:
    found: dict[str, int] = {}
    for key, count in github_calls.CALLS.snapshot().items():
        found[key[4]] = found.get(key[4], 0) + count - before.get(key, 0)
    return {endpoint: count for endpoint, count in found.items() if count}


# --- the App's webhook through the provider ---


def test_the_provider_redelivers_with_the_app_jwt_and_counts_it() -> None:
    github = GitHub()
    github.answers[("POST", "/app/hook/deliveries/12/attempts")] = (202, {}, {})
    made = provider(github, installation.key())
    made.verify()
    hook = sources.ProviderHook(made)
    assert hook.identity == f"app:{hook._provider.identity.app_id}" == hook.hook
    before = github_calls.CALLS.snapshot()
    assert hook.redeliver(12) == listing.Answered(202)
    [call] = [call for call in github.calls if call.path.endswith("/attempts")]
    assert (call.method, call.path) == ("POST", "/app/hook/deliveries/12/attempts")
    assert call.authorization.startswith("Bearer ey")
    assert added_endpoints(before) == {"POST /app/hook/deliveries/*/attempts": 1}


def test_the_provider_reads_a_delivery_s_content_with_the_app_jwt_and_counts_it() -> None:
    github = GitHub()
    path = "/app/hook/deliveries/12"
    told = {"guid": "g", "request": {"headers": {"X-GitHub-Event": "push"}, "payload": {"a": 1}}}
    github.answers[("GET", path)] = (200, told, {})
    made = provider(github, installation.key())
    made.verify()
    hook = sources.ProviderHook(made)
    before = github_calls.CALLS.snapshot()
    answer, body = hook.content(12)
    assert answer == listing.Answered(200)
    assert listing.content_of(body) == listing.Content("g", {"x-github-event": "push"}, {"a": 1})
    [call] = [call for call in github.calls if call.path == path]
    assert (call.method, call.authorization.startswith("Bearer ey")) == ("GET", True)
    assert added_endpoints(before) == {"GET /app/hook/deliveries/*": 1}
    github.answers[("GET", path)] = (404, {}, {})
    assert hook.content(12)[0].status == 404
    github.answers[("GET", path)] = (429, {}, limited(NOW))
    assert hook.content(12)[0] == listing.Answered(429, NOW + 600, True)
    with pytest.raises(listing.Failed) as failed:
        hook.content(12)
    assert failed.value.code == "throttled"


def test_a_provider_never_verified_reads_no_content() -> None:
    github = GitHub()
    with pytest.raises(listing.Failed) as refused:
        sources.ProviderHook(provider(github, installation.key())).content(12)
    assert refused.value.code == "unverified"
    assert github.calls == []


def test_a_rate_limit_answer_to_a_redelivery_names_its_time_and_holds_the_ledger_only() -> None:
    github = GitHub()
    github.answers[("POST", "/app/hook/deliveries/12/attempts")] = (
        429,
        {"message": "API rate limit exceeded"},
        limited(NOW),
    )
    made = provider(github, installation.key())
    made.verify()
    hook = sources.ProviderHook(made)
    assert hook.redeliver(12) == listing.Answered(429, NOW + 600, True)
    assert hook.budget(NOW) == 0
    assert made.guard.admits(NOW)  # the guard of every other request stays open
    with pytest.raises(listing.Failed) as failed:
        hook.redeliver(12)
    assert failed.value.code == "throttled"


def test_a_rate_limit_answer_that_names_no_time_names_none_and_the_hook_doubles_its_hold() -> None:
    """The provider's own fallback hold of a `429` without a time holds its ledger requests but is
    no time GitHub named: the answer names none, so the hook's hold doubles from `HOLD_SECONDS`
    in a row (L3 of Review 2)."""
    github = GitHub()
    github.answers[("POST", "/app/hook/deliveries/12/attempts")] = (429, {"message": "slow down"}, {})
    made = provider(github, installation.key())
    made.verify()
    hook = sources.ProviderHook(made)
    first = hook.redeliver(12)
    assert first == listing.Answered(429, None, True)
    with pytest.raises(listing.Failed) as held:
        hook.redeliver(12)
    assert held.value.code == "throttled"
    github.clock[0] = NOW + redelivery.HOLD_SECONDS
    second = hook.redeliver(12)
    assert second == listing.Answered(429, None, True)
    now = datetime.fromtimestamp(github.clock[0], UTC)
    assert redelivery.hold_until(first, 0, now) == now + timedelta(seconds=redelivery.HOLD_SECONDS)
    assert redelivery.hold_until(second, 1, now) == now + timedelta(seconds=2 * redelivery.HOLD_SECONDS)


def test_a_forbidden_redelivery_is_its_answer_and_holds_nothing() -> None:
    """A `403` without a wait and with points left is no rate limit: GitHub's answer, the ledger not held."""
    github = GitHub()
    github.answers[("POST", "/app/hook/deliveries/12/attempts")] = (
        403,
        {"message": "Resource not accessible by integration"},
        {"x-ratelimit-remaining": "4000", "x-ratelimit-reset": str(int(NOW) + 600)},
    )
    made = provider(github, installation.key())
    made.verify()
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
    made.verify()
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


def test_a_source_kept_across_a_refusal_of_the_provider_sends_nothing_until_it_verifies_again() -> None:
    """The job took the provider's source while it was verified; the organization then removed its binding and the
    provider refused: the kept source's redelivery and address read leave nothing and fail with the refusal's code,
    which the redelivery counts `not_sent` and the address read records as a failed read; after a verification passes
    again both are sent (L1 of Review 2 at 7d39d265)."""
    github = GitHub()
    github.answers[("POST", "/app/hook/deliveries/12/attempts")] = (202, {}, {})
    github.answers[("GET", "/app/hook/config")] = (200, {"url": HOOK_URL}, {})
    bindings = Bindings()
    made = provider(github, installation.key(), binding=bindings)
    made.verify()
    hook = sources.ProviderHook(made)
    kept = dict(bindings.bound)
    bindings.bound.clear()  # the organization removed its record with the App
    with pytest.raises(DfxAppError):
        made.verify()
    sent = len(github.calls)
    with pytest.raises(listing.Failed) as redelivery_refused:
        hook.redeliver(12)
    with pytest.raises(listing.Failed) as address_refused:
        hook.address()
    assert (redelivery_refused.value.code, address_refused.value.code) == ("org_not_bound", "org_not_bound")
    assert len(github.calls) == sent  # nothing left
    bindings.bound.update(kept)
    made.verify()
    assert hook.redeliver(12) == listing.Answered(202)
    assert hook.address() == HOOK_URL


@pytest.mark.parametrize("call", ["redeliver", "address"])
def test_a_refusal_after_the_call_started_and_before_its_admission_sends_nothing(
    call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The binding is refused after `hook_redeliver` or `hook_address` started and before `_send` admits its request:
    the refusal comes inside the rate guard's admission, the step of `_send` before the request leaves, so nothing
    leaves and the call fails with the refusal's code (L1 of Review 2 at 3215c439)."""
    github = GitHub()
    github.answers[("POST", "/app/hook/deliveries/12/attempts")] = (202, {}, {})
    github.answers[("GET", "/app/hook/config")] = (200, {"url": HOOK_URL}, {})
    made = provider(github, installation.key())
    made.verify()
    hook = sources.ProviderHook(made)
    guard = made._admitted

    def refused_meanwhile(*args: Any, **kwargs: Any) -> None:
        made._refuse("org_not_bound")  # the background verification found the binding removed
        guard(*args, **kwargs)

    monkeypatch.setattr(made, "_admitted", refused_meanwhile)
    started: Callable[[int], object] = hook.redeliver if call == "redeliver" else lambda _attempt: hook.address()
    sent = len(github.calls)
    with pytest.raises(listing.Failed) as refused:
        started(12)
    assert refused.value.code == "org_not_bound"
    assert len(github.calls) == sent  # nothing left


def test_a_redelivery_is_not_admitted_while_another_holds_the_provider_s_lock() -> None:
    """While another thread holds the provider's lock - a verification or a token mint during its GitHub requests, or
    briefly any other use of the provider - neither the redelivery nor the address read is admitted and nothing
    leaves (`provider_busy`); once the lock is free both are sent."""
    github = GitHub()
    github.answers[("POST", "/app/hook/deliveries/12/attempts")] = (202, {}, {})
    github.answers[("GET", "/app/hook/config")] = (200, {"url": HOOK_URL}, {})
    made = provider(github, installation.key())
    made.verify()
    hook = sources.ProviderHook(made)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with made._lock:
            held.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(10)
    sent = len(github.calls)
    try:
        with pytest.raises(listing.Failed) as busy:
            hook.redeliver(12)
        with pytest.raises(listing.Failed) as busy_address:
            hook.address()
    finally:
        release.set()
        holder.join()
    assert (busy.value.code, busy_address.value.code) == ("provider_busy", "provider_busy")
    assert busy.value.code in redelivery.UNSENT_CODES  # the address read records no read (`redelivery._ours_until`)
    assert len(github.calls) == sent
    assert hook.redeliver(12) == listing.Answered(202)
    assert hook.address() == HOOK_URL


def test_a_provider_never_verified_sends_no_redelivery() -> None:
    github = GitHub()
    hook = sources.ProviderHook(provider(github, installation.key()))
    with pytest.raises(listing.Failed) as refused:
        hook.redeliver(12)
    assert refused.value.code == "unverified"
    assert github.calls == []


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
        answer, body = reader.content(first.id)
        assert answer.status == 200
        assert reader.content(99_999)[0].status == 404
        assert reader.address() == "https://hub.invalid/v1/github/webhooks"
        page = listing.parse_page(*reader.page(None))
    finally:
        reader.close()
    assert posted == [first.delivery_id, first.delivery_id]
    content = listing.content_of(body)
    assert content is not None
    assert (content.delivery_id, content.headers["x-github-event"]) == (first.delivery_id, "ping")
    assert content.payload == gh.ping("synthetic-org", 9, 1)
    assert [(a.delivery_id, a.redelivery, a.status_code) for a in page.attempts] == [
        (first.delivery_id, True, 200),
        (first.delivery_id, False, 502),
    ]
    assert added_endpoints(before) == {
        "GET /app/hook/deliveries": 2,
        "POST /app/hook/deliveries/*/attempts": 2,
        "GET /app/hook/deliveries/*": 2,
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


def test_the_reader_app_s_address_nested_too_deep_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """A configuration nested deeper than the decoder recurses, well inside the answer's size bound, is no
    configuration: `invalid_answer`, which the redelivery records as a failed read (L6 of Review 2 at df355cbd)."""
    reader = github_access.AppHookDeliveries(
        github_access.Installation("org", installation.credentials(app_id=hubseed.APP_ID), "https://api.github.invalid")
    )
    nested = b"[" * 100_000 + b"]" * 100_000
    try:
        monkeypatch.setattr(reader, "_request", lambda method, path, params: (200, nested, {}))
        with pytest.raises(listing.Failed) as failed:
            reader.address()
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


def test_this_hub_s_webhook_address() -> None:
    assert sources.webhook_address(SimpleNamespace(public=SimpleNamespace(origin=ORIGIN))) == HOOK_URL
