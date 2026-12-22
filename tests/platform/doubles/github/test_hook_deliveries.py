"""U-DBL-github-hook-deliveries (ADR-2032 S1): the webhook of a GitHub App in the double - its deliveries, their list
newest first with GitHub's cursor, their redelivery under the same delivery ID, GitHub's three days, a deactivated
hook, a delivery listed late - and the two routes of the App's JWT that serve them."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from agent_doubles.github import hookdeliveries
from agent_doubles.github import webhooks as gh
from agent_doubles.github.hookdeliveries import HookLedger

from .test_apps import APP_ID, app_seed, jwt

NOW = 1_800_000_000
SECRET = b"s" * 32


def recorder(status: int = 200) -> tuple[list[tuple[str, dict[str, str], bytes]], Callable[..., int]]:
    seen: list[tuple[str, dict[str, str], bytes]] = []

    def sink(url: str, headers: Mapping[str, str], body: bytes) -> int:
        seen.append((url, dict(headers), body))
        return status

    return seen, sink


def ping(number: int = 1) -> dict[str, Any]:
    return gh.ping("octo-org", 9, number)


def test_a_delivery_is_posted_signed_and_listed_newest_first() -> None:
    hooks = HookLedger()
    hooks.configure(APP_ID, "https://hub.invalid/hook", SECRET)
    seen, sink = recorder()
    first = hooks.send(APP_ID, "ping", ping(1), sink=sink, now=NOW)
    second = hooks.send(
        APP_ID,
        "pull_request",
        {"action": "opened", "installation": {"id": 41}, "repository": {"id": 5}},
        sink=sink,
        now=NOW + 1,
    )
    assert first is not None
    assert second is not None
    url, headers, body = seen[0]
    assert url == "https://hub.invalid/hook"
    assert headers["X-Hub-Signature-256"] == gh.signature(SECRET, body)
    items, following = hooks.page(APP_ID, None, 100, NOW + 2)
    assert [item["id"] for item in items] == [second.id, first.id]
    assert following is None
    assert items[0] == {
        "id": second.id,
        "guid": second.delivery.delivery_id,
        "delivered_at": "2027-01-15T08:00:01Z",
        "redelivery": False,
        "duration": 0.01,
        "status": "OK",
        "status_code": 200,
        "event": "pull_request",
        "action": "opened",
        "installation_id": 41,
        "repository_id": 5,
        "throttled_at": None,
    }


def test_the_list_pages_with_a_cursor_and_keeps_three_days() -> None:
    hooks = HookLedger()
    hooks.configure(APP_ID, "https://hub.invalid/hook", SECRET)
    _seen, sink = recorder(502)
    old = hooks.send(APP_ID, "ping", ping(), sink=sink, now=NOW)
    made = [hooks.send(APP_ID, "ping", ping(), sink=sink, now=NOW + hookdeliveries.WINDOW_SECONDS) for _ in range(3)]
    assert old is not None
    assert all(made)
    now = NOW + hookdeliveries.WINDOW_SECONDS + 1
    items, following = hooks.page(APP_ID, None, 2, now)
    assert [item["status"] for item in items] == ["Invalid HTTP Response: 502"] * 2
    assert following is not None
    rest, last = hooks.page(APP_ID, following, 2, now)
    assert len(rest) == 1
    assert last is None
    assert hooks.page(999, None, 2, now) == ([], None)


def test_a_redelivery_keeps_the_delivery_id_and_is_signed_with_the_secret_of_now() -> None:
    hooks = HookLedger()
    hooks.configure(APP_ID, "https://hub.invalid/hook", SECRET)
    seen, sink = recorder(401)
    refused = hooks.send(APP_ID, "ping", ping(), sink=sink, now=NOW, secret=b"w" * 32)
    assert refused is not None
    assert refused.status_code == 401
    hooks.configure(APP_ID, "https://hub.invalid/hook", b"n" * 32)
    _later, accepting = recorder(200)
    assert hooks.redeliver(APP_ID, refused.id, sink=accepting, now=NOW + 1) == 202
    items, _ = hooks.page(APP_ID, None, 100, NOW + 1)
    assert [(item["guid"], item["redelivery"], item["status_code"]) for item in items] == [
        (refused.delivery.delivery_id, True, 200),
        (refused.delivery.delivery_id, False, 401),
    ]
    assert len(seen) == 1
    assert hooks.redeliver(APP_ID, 999, sink=accepting, now=NOW) == 404
    assert hooks.redeliver(APP_ID, refused.id, sink=accepting, now=NOW + hookdeliveries.WINDOW_SECONDS + 1) == 422


def test_a_dropped_delivery_a_late_one_and_a_deactivated_hook() -> None:
    hooks = HookLedger()
    seen, sink = recorder()
    assert hooks.send(APP_ID, "ping", ping(), sink=sink, now=NOW) is None  # no hook
    hooks.configure(APP_ID, "https://hub.invalid/hook", SECRET)
    dropped = hooks.send(APP_ID, "ping", ping(), sink=sink, now=NOW, drop=True)
    late = hooks.send(APP_ID, "ping", ping(), sink=sink, now=NOW, listed=False)
    assert dropped is not None
    assert late is not None
    assert dropped.status_code == 0
    assert len(seen) == 1
    assert [item["id"] for item in hooks.page(APP_ID, None, 100, NOW)[0]] == [dropped.id]
    hooks.publish(APP_ID)
    hooks.publish(999)
    assert len(hooks.page(APP_ID, None, 100, NOW)[0]) == 2
    hooks.configure(APP_ID, "https://hub.invalid/hook", SECRET, active=False)
    assert hooks.send(APP_ID, "ping", ping(), sink=sink, now=NOW) is None
    assert hooks.redeliver(APP_ID, dropped.id, sink=sink, now=NOW) == 202
    assert len(seen) == 1
    hooks.reset()
    assert hooks.hook(APP_ID) is None


def test_the_http_sink_answers_the_receiver_s_status_or_zero(start_github: Callable[..., Any]) -> None:
    started = start_github()
    url = started.double.url
    assert hookdeliveries.http_sink(f"{url}/_double/reset", {"Content-Type": "application/json"}, b"{}") == 200
    assert hookdeliveries.http_sink(f"{url}/_double/nothing", {}, b"{}") == 404
    assert hookdeliveries.http_sink("http://127.0.0.1:9/hook", {}, b"{}") == 0


def test_the_routes_of_the_app_jwt_list_and_redeliver(start_github: Callable[..., Any], seed: Any) -> None:
    started = start_github(app_seed(seed()))
    double = started.double
    assert started.api("GET", "/app/hook/deliveries", token=jwt()).status == 404  # the App has no webhook
    seen, sink = recorder()
    double.hook_sink = sink
    double.hooks.configure(APP_ID, "https://hub.invalid/hook", SECRET)
    now = int(double.clock())
    sent = [double.hooks.send(APP_ID, "ping", ping(n), sink=sink, now=now) for n in range(3)]
    first = started.api("GET", "/app/hook/deliveries?per_page=2", token=jwt())
    assert first.status == 200
    assert len(first.json()) == 2
    link = first.headers["link"]
    assert 'rel="next"' in link
    assert "cursor=" in link
    cursor = link.split("cursor=")[1].split(">")[0]
    rest = started.api("GET", f"/app/hook/deliveries?per_page=2&cursor={cursor}", token=jwt())
    assert [item["guid"] for item in rest.json()] == [sent[0].delivery.delivery_id]
    assert "link" not in rest.headers
    asked = started.api("POST", f"/app/hook/deliveries/{sent[0].id}/attempts", token=jwt())
    assert (asked.status, asked.json()) == (202, {})
    assert len(seen) == 4
    assert json.loads(seen[-1][2]) == ping(0)
    assert started.api("POST", "/app/hook/deliveries/999/attempts", token=jwt()).status == 404
    double.advance(hookdeliveries.WINDOW_SECONDS + 1)
    later = int(double.clock())
    fresh = jwt(iat=later - 60, exp=later + 540)
    too_old = started.api("POST", f"/app/hook/deliveries/{sent[0].id}/attempts", token=fresh)
    assert too_old.status == 422
    assert started.api("GET", "/app/hook/deliveries").status == 401  # a user token on an App route
    double.reset()
    assert double.hooks.hook(APP_ID) is None
