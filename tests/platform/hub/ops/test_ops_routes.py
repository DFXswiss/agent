"""U-HUB-ops (routes): `GET /v1/platform/operations` and its search (03-api.md section 4.17, ADR-4753) answer a platform
admin from the stored rows alone and from one snapshot; everybody else is refused before anything of an item is read.
The contract hook of the test client validates every body."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db import snapshot
from agent_hub.http import timing
from agent_hub.ops import store
from agent_hub.ops.store import GREEN, RED, YELLOW
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.ops.support import item, write

PATH = "/v1/platform/operations"
SEARCH = "/v1/platform/operations/search"


def fill(watch: Watch) -> None:
    now = watch.now()
    write(watch.hub, [item("a", GREEN, now), item("b", RED, now, kind="second")], owns={"probe", "second"})


def test_an_empty_database_gives_the_empty_answer(watch: Watch) -> None:
    response = admin(watch).browser.get(PATH)
    assert response.status_code == 200, response.text
    as_of = format_time(watch.now())
    assert response.json() == {"as_of": as_of, "summary": None, "items": [], "truncated": False}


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
        for response in (client.get(PATH), client.post(SEARCH, json={"q": "device"})):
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


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_the_numbers_and_the_items_are_of_one_pass(watch: Watch, monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    """Another pass commits between the two statements of an answer: it shows the state before it, both in the numbers
    and in the items, and never one green item beside the number of a red one."""
    write(watch.hub, [item("a", GREEN, watch.now())])
    browser = admin(watch).browser

    class Between(dict[str, str]):
        """The orders, whose look-up stands between the two statements."""

        def __getitem__(self, name: str) -> str:
            write(watch.hub, [item("a", RED, watch.now()), item("b", RED, watch.now())])
            return super().__getitem__(name)

    monkeypatch.setattr(store, "ORDERS", Between(store.ORDERS))
    body = (browser.get(PATH) if method == "GET" else browser.post(SEARCH, json={"q": "device"})).json()
    assert [(row["key"], row["colour"]) for row in body["items"]] == [("a", GREEN)]
    assert (body["summary"]["total"], body["summary"]["green"]) == (1, 1)
    monkeypatch.undo()
    assert browser.get(PATH).json()["summary"]["red"] == 2


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_an_answer_that_waited_has_the_time_of_its_rows(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    """The request waits for a connection while an item ends: the answer is of the time it read the rows, not of the
    time it arrived."""
    write(watch.hub, [item("a", GREEN, watch.now(), seconds=3)])
    browser, original = admin(watch).browser, snapshot.read

    def waited(pool: Any, work: Any) -> Any:
        def late(connection: Any) -> Any:
            watch.hub.clock.advance(5)
            return work(connection)

        return original(pool, late)

    monkeypatch.setattr(snapshot, "read", waited)
    body = (browser.get(PATH) if method == "GET" else browser.post(SEARCH, json={"q": "device"})).json()
    assert body["as_of"] == format_time(watch.now())
    assert ([row["colour"] for row in body["items"]], body["summary"]) == (["grey"], None)


def test_the_search_finds_what_the_list_cuts(watch: Watch) -> None:
    now = watch.now()
    items = [item(f"bad-{n}", RED, now) for n in range(3)] + [item("needle", GREEN, now)]
    write(watch.hub, items)
    for role in ("operator", "inviter"):
        browser = admin(watch, role).browser
        assert "needle" not in browser.get(PATH, params={"limit": 2}).text
        response = browser.post(SEARCH, json={"q": "Needle", "limit": 2})
        assert response.status_code == 200, response.text
        found = response.json()
        assert ([row["key"] for row in found["items"]], found["truncated"]) == (["needle"], False)
        assert found["summary"]["total"] == 4  # of all items: no request counts the hits
    both = browser.post(SEARCH, json={"q": "nothing", "order": "kind", "kinds": ["probe"], "states": [], "rules": []})
    assert len(both.json()["items"]) == 4
    write(watch.hub, [item("seventh", GREEN, now, name="Rack", value={"reasons": [], "number": 7})])
    label = browser.post(SEARCH, json={"q": "Rack · no. 7", "numbered": "Rack 7"})
    assert [row["key"] for row in label.json()["items"]] == ["seventh"]


@pytest.mark.parametrize(
    ("body", "pointer"),
    [
        ({}, "/q"),
        ({"q": ""}, "/q"),
        ({"q": "  "}, "/q"),
        ({"q": "a\n"}, "/q"),
        ({"q": "a" * 129}, "/q"),
        ({"q": "a", "numbered": None}, "/numbered"),
        ({"q": "a", "numbered": ""}, "/numbered"),
        ({"q": "a", "numbered": "a 7\n"}, "/numbered"),
        ({"q": "a", "numbered": "a" * 128 + "7"}, "/numbered"),
        ({"q": "a", "order": "name"}, "/order"),
        ({"q": "a", "limit": 0}, "/limit"),
        ({"q": "a", "limit": store.LISTED_MAX + 1}, "/limit"),
        ({"q": "a", "kinds": ["No Code"]}, "/kinds/0"),
        ({"q": "a", "rules": ["a"] * 201}, "/rules"),
        ({"q": "a", "colour": "red"}, ""),  # an unknown member: the body itself
    ],
)
def test_a_malformed_search_is_refused(watch: Watch, body: dict[str, Any], pointer: str) -> None:
    response = admin(watch).browser.post(SEARCH, json=body, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert response.json()["detail"]["pointers"] == [pointer]


def test_the_text_of_a_search_stands_in_no_record(watch: Watch) -> None:
    fill(watch)
    reader = admin(watch)
    assert reader.browser.post(SEARCH, json={"q": "a-private-text"}).status_code == 200
    watch.hub.flush_read_log()
    rows = watch.desk.rows("SELECT action, detail::text FROM hub.audit WHERE actor_id = %s", reader.id)
    assert any(action == "request.write" and SEARCH in detail for action, detail in rows)
    assert not any("a-private-text" in detail for _action, detail in rows)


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
