"""U-HUB-ops (route): `GET /v1/platform/operations` (03-api.md section 4.17, ADR-4753) answers a platform admin from the
stored rows alone; everybody else is refused before anything of an item is read. The contract hook of the test client
validates every body."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.http import timing
from agent_hub.ops import store
from agent_hub.ops.store import GREEN, RED, YELLOW
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.ops.support import item, write

PATH = "/v1/platform/operations"


def fill(watch: Watch) -> None:
    now = watch.now()
    write(watch.hub, [item("a", GREEN, now), item("b", RED, now, kind="second")], owns={"probe", "second"})


def test_an_empty_database_gives_the_empty_answer(watch: Watch) -> None:
    response = admin(watch).browser.get(PATH)
    assert response.status_code == 200, response.text
    expected = {"as_of": format_time(watch.now()), "summary": None, "items": [], "truncated": False}
    assert response.json() == expected


def test_both_platform_admins_read_it_and_the_read_is_audited(watch: Watch) -> None:
    fill(watch)
    readers = [admin(watch, "operator"), admin(watch, "inviter")]
    for reader in readers:
        response = reader.browser.get(PATH)
        assert response.status_code == 200, response.text
        assert [(row["key"], row["name"]) for row in response.json()["items"]] == [("b", "device-b"), ("a", "device-a")]
    watch.hub.flush_read_log()
    rows = watch.desk.rows("SELECT actor_id::text FROM hub.audit WHERE action = 'read.platform.operations'")
    assert {row[0] for row in rows} == {reader.id for reader in readers}


def test_without_the_right_nothing_of_an_item_is_said(watch: Watch) -> None:
    """An org admin, a former operator and a request without a signature; the items are not even read."""
    fill(watch)
    former = admin(watch)
    watch.fleet.platform.post({"type": "role_revoke", "subject": former.id, "role": "operator"})
    for client, status, code in (
        (watch.admin.browser, 403, "forbidden"),
        (former.browser, 403, "forbidden"),
        (watch.hub.anon, 401, None),
    ):
        response = client.get(PATH)
        assert response.status_code == status
        assert code is None or response.json() == {"error": code}
        assert "device-" not in response.text


def test_the_order_and_the_limit(watch: Watch) -> None:
    fill(watch)
    browser = admin(watch).browser
    by_kind = browser.get(PATH, params={"order": "kind"}).json()
    assert ([row["key"] for row in by_kind["items"]], by_kind["truncated"]) == (["a", "b"], False)
    cut = browser.get(PATH, params={"order": "state", "limit": 1}).json()
    assert ([row["key"] for row in cut["items"]], cut["truncated"]) == (["b"], True)
    assert cut["summary"]["total"] == 2  # the number of all items, whatever the page holds
    for wrong in ({"order": "name"}, {"limit": 0}, {"limit": store.LISTED_MAX + 1}):
        response = browser.get(PATH, params=wrong, extensions={"contract": False})
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), wrong


def test_an_expired_item_is_never_green(watch: Watch) -> None:
    now = watch.now()
    write(watch.hub, [item("a", GREEN, now), item("b", YELLOW, now, seconds=600)])
    browser = admin(watch).browser
    watch.hub.clock.advance(60)
    found = browser.get(PATH).json()
    assert {row["key"]: row["colour"] for row in found["items"]} == {"a": "grey", "b": "yellow"}
    assert found["summary"] is None


def test_the_statements_do_not_grow_with_the_items(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """One read of the right, one of the summary and one of the items, whatever is stored."""
    browser = admin(watch).browser
    assert browser.get(PATH).status_code == 200  # what the first request of a key does once
    counted: list[int] = []
    for number in (1, 40):
        write(watch.hub, [item(f"i{index}", GREEN, watch.now()) for index in range(number)])
        fresh = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", fresh)
        assert len(browser.get(PATH).json()["items"]) == number
        statements: list[Any] = [found for found in fresh.snapshot().statements if PATH in found.owner]
        counted.append(sum(found.count for found in statements))
    assert counted[0] == counted[1]
    assert 0 < counted[0] <= 12
