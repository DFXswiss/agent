"""U-HUB-merging (contracts/changes/LISTS-MERGES.md): the lists of merge grants, merge requests and merge managers
answer pages with a total; a request without a parameter keeps the whole list of before.

Red on the old state: the hub refused every parameter, and no list named how many rows it has."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.ids import uuid7
from agent_hub.events import paging
from agent_hub.merging import pages, requests
from agent_hub.support import store as support
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.merging.support import (
    ask,
    grant,
    grants_path,
    manage,
    managers_path,
    pull,
    requests_path,
)
from tests.platform.hub.orgs.support import World
from tests.platform.hub.seeding import seeding

GRANT = (
    "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at, revoked_by,"
    " revoked_at) VALUES (%s, %s, %s, %s, 'dfxswiss/agent', %s, false, %s, %s, %s, %s)"
)
REQUEST = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
    " grant_id, policy_version, idempotency_key, state, reason, blockers, created_at, updated_at, ended_at) VALUES"
    " (%s, %s, %s, %s, %s, 'develop', repeat('a', 40), 'user', %s, 'api', %s, 'v1', %s, %s, %s, %s, %s, %s, %s)"
)
MANAGER = (
    "INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at, ended_by, ended_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s)"
)


def _seed(checkpoints: Checkpoints, live: int, ended: int, first: int = 0) -> None:
    """`live` live and `ended` ended rows of each list, the live ones oldest, two rows at every moment, so the order
    needs the ID as well; the requests of `dfxswiss/agent`, the ended ones refused with two blockers. `first` is the
    number of rows an earlier call made."""
    desk, admin, clock = checkpoints.outbox.desk, checkpoints.scene.admin.id, checkpoints.outbox.hub.clock
    for index in range(first, first + live + ended):
        over = index >= first + live
        if (index - first) % 2 == 0:
            clock.advance(1)
        at = clock()
        by, until = (admin, at) if over else (None, None)
        desk.execute(GRANT, uuid7(), desk.org, desk.wg, uuid7(), f"b-{index}", admin, at, by, until)
        desk.execute(MANAGER, uuid7(), desk.org, uuid7(), admin, at, by, until)
        state, reason = ("refused", "assessment_failed") if over else ("queued", None)
        blockers = ["draft", "rule_new_kind"] if over else None
        values = (admin, uuid7(), f"seeded-{index:04d}", state, reason, blockers, at, at, until)
        desk.execute(REQUEST, uuid7(), desk.org, desk.wg, "dfxswiss/agent", index + 1, *values)
    clock.advance(1)


def _passed(plan: dict[str, Any]) -> int:
    """The rows every scan of the merge requests below `plan` read, also those a filter removed."""
    own = 0
    if plan.get("Relation Name") == "merge_request":
        own = round((plan["Actual Rows"] + plan.get("Rows Removed by Filter", 0)) * plan["Actual Loops"])
    return own + sum(_passed(part) for part in plan.get("Plans", ()))


Case = tuple[Callable[[Checkpoints], str], str, str, str]
LISTS: dict[str, Case] = {
    "grants": (grants_path, "grants", "open", "revoked"),
    "requests": (requests_path, "requests", "live", "ended"),
    "managers": (managers_path, "managers", "live", "ended"),
}
"""Per list its path, the name of its rows in the answer and the two values of `state`."""
FAR = b64u_encode(f'{{"at":{"9" * 130},"id":"{uuid7()}"}}'.encode())
"""A cursor of the right form and of at most `paging.CURSOR_MAX` characters, so the decoder reads it, whose moment is a
number of 130 digits, beyond every date."""
NESTED = b64u_encode(b"[" * 40_000)
"""A cursor nested deeper than the decoder reads: its length alone refuses it."""


def _read(checkpoints: Checkpoints, path: str, **params: str) -> dict[str, Any]:
    status, body = error(checkpoints.scene.reader.browser.get(path, params=params))
    assert status == 200, body
    return dict(body)


def _walk(checkpoints: Checkpoints, path: str, rows: str, **params: str) -> tuple[list[dict[str, Any]], int]:
    """Every row of the filter over all its pages, and its total; only the first page names it, no page says `cut`."""
    body = _read(checkpoints, path, **params)
    found, total = list(body[rows]), int(body["total"])
    while body["next_before"] is not None:
        body = _read(checkpoints, path, **params, before=str(body["next_before"]))
        assert ("total" in body, body["cut"]) == (False, False)
        assert body[rows], "a cursor leads to a page with a row"
        found.extend(body[rows])
    return found, total


@pytest.mark.parametrize("name", LISTS)
def test_the_pages_of_a_list_hold_every_row_once_in_the_order_of_the_whole_list(
    checkpoints: Checkpoints, name: str
) -> None:
    path_of, rows, live, ended = LISTS[name]
    _seed(checkpoints, 5, 8)
    path = path_of(checkpoints)
    whole = _read(checkpoints, path)
    assert ("total" in whole, "next_before" in whole, whole["cut"]) == (False, False, False)
    found, total = _walk(checkpoints, path, rows, limit="3")
    assert (found, total) == (whole[rows], 13)
    over = "ended_at" if name != "grants" else "revoked_at"
    for state, count in ((live, 5), (ended, 8)):
        found, total = _walk(checkpoints, path, rows, limit="3", state=state)
        assert (found, total) == ([row for row in whole[rows] if (row[over] is None) is (state == live)], count)
        # a page that holds every row names the same total without a count
        body = _read(checkpoints, path, limit="50", state=state)
        assert (len(body[rows]), body["total"], body["next_before"]) == (count, count, None)


@pytest.mark.parametrize("name", LISTS)
def test_a_total_beyond_the_bound_says_more(
    checkpoints: Checkpoints, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path_of, rows, live, ended = LISTS[name]
    _seed(checkpoints, 3, 7)
    monkeypatch.setattr(pages, "TOTAL_MAX", 5)
    path = path_of(checkpoints)
    assert _read(checkpoints, path, limit="1")["total"] == 6
    assert _read(checkpoints, path, limit="1", state=live)["total"] == 3
    assert _read(checkpoints, path, limit="1", state=ended)["total"] == 6
    _seed(checkpoints, 6, 0, first=10)  # more live rows than the bound, newer than every ended one
    assert _read(checkpoints, path, limit="1")["total"] == 6
    assert _read(checkpoints, path, limit="1", state=live)["total"] == 6
    assert _read(checkpoints, path, limit="1", state=ended)["total"] == 6
    monkeypatch.setattr(pages, "TOTAL_MAX", 8)
    found, total = _walk(checkpoints, path, rows, limit="3", state=ended)
    assert (len(found), total) == (7, 7), "the live rows do not count against the bound of the ended ones"


@pytest.mark.parametrize("name", LISTS)
def test_a_first_page_and_its_total_are_one_snapshot(
    checkpoints: Checkpoints, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row another call commits between the page and its count is in neither; the next read has it in both."""
    path_of, rows, live, _ended = LISTS[name]
    _seed(checkpoints, 3, 0)
    path, original = path_of(checkpoints), pages._count
    before = _read(checkpoints, path, limit="3", state=live)[rows]
    late: list[str] = []

    def counted(kind: pages.Kind, ask: pages.Asked) -> str:
        if not late:
            late.append(kind.table)
            _seed(checkpoints, 1, 0, first=3)
        return original(kind, ask)

    monkeypatch.setattr(pages, "_count", counted)
    body = _read(checkpoints, path, limit="2", state=live)
    assert (len(late), body[rows], body["total"]) == (1, before[:2], 3)
    body = _read(checkpoints, path, limit="2", state=live)
    assert (body[rows][1]["id"], body["total"]) == (before[0]["id"], 4)


@pytest.mark.parametrize("name", LISTS)
def test_every_page_is_read_with_the_settings_of_its_index(
    checkpoints: Checkpoints, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first page and every later one, never the whole list: without the settings the planner may leave the order of
    the index on a table without statistics (`pages.ORDERED`). Red on the old state: only the first page had them."""
    path_of, rows, _live, _ended = LISTS[name]
    _seed(checkpoints, 2, 3)
    path, original = path_of(checkpoints), pages.read
    seen: list[tuple[str, str]] = []

    def noted(connection: pages.Connection, *args: Any) -> Any:
        row = connection.execute("SELECT current_setting('enable_sort'), current_setting('jit')").fetchone()
        assert row is not None
        seen.append((str(row[0]), str(row[1])))
        return original(connection, *args)

    monkeypatch.setattr(pages, "read", noted)
    _read(checkpoints, path)
    assert seen == []
    found, _total = _walk(checkpoints, path, rows, limit="2")
    assert (len(found), seen) == (5, [("off", "off")] * 3)


def test_the_live_request_of_one_pull_request_passes_no_other_one(checkpoints: Checkpoints) -> None:
    """3,000 newer live requests of other pull requests on a table without statistics: the first and a later page of the
    one pull request read only its own row. Red on the old state: they passed every live request of the workgroup."""
    _seed(checkpoints, 1, 0)
    desk, admin, at = checkpoints.outbox.desk, checkpoints.scene.admin.id, checkpoints.outbox.hub.clock()
    with seeding(checkpoints.outbox.hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool
        connection.execute(
            "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id,"
            " origin, grant_id, policy_version, idempotency_key, state, created_at, updated_at)"
            " SELECT gen_random_uuid(), %s, %s, 'dfxswiss/api', n, 'develop', repeat('a', 40), 'user', %s, 'api', %s,"
            " 'v1', 'many-key-' || n, 'queued', %s::timestamptz - n * interval '1 millisecond', %s"
            " FROM generate_series(1, 3000) n",
            (desk.org, desk.wg, admin, uuid7(), at, at),
        )
    only = requests.only_pull("DFXswiss/agent", 1)
    first = pages.asked(None, "10", "live", requests.STATES, only=only)
    assert first is not None
    later = replace(first, window=replace(first.window, before=(at + timedelta(days=1), uuid7())))
    for page, settings in ((first, pages.SNAPSHOT), (later, pages.ORDERED)):
        values: dict[str, Any] = {"scope": desk.wg, "rows": 11, "at": at + timedelta(days=1), "id": uuid7()}
        with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
            connection.execute(settings)
            statement = f"EXPLAIN (ANALYZE, FORMAT JSON) {pages._page(requests.ONE_PULL, page)}"
            row = connection.execute(statement, {**values, **page.params}).fetchone()
        assert row is not None
        assert _passed(row[0][0]["Plan"]) == 1, (settings, row)


@pytest.mark.parametrize("name", ["grants", "requests"])
def test_a_first_access_recorded_by_another_call_meanwhile_is_read_anew(
    checkpoints: Checkpoints, world: World, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first read of a support person records the access; when another call of the same person did so after the
    snapshot began, the database refuses the row, and the page is read once more in a new snapshot."""
    desk, scene, person = checkpoints.outbox.desk, checkpoints.scene, world.user()
    desk.execute("INSERT INTO hub.support_person (user_id, active, changed_at) VALUES (%s, true, now())", person.id)
    desk.execute(
        "INSERT INTO hub.support_release (wg_id, org_id, access, granted_seq, granted_at)"
        " VALUES (%s, %s, 'read', 0, now())",
        scene.wg,
        scene.org,
    )
    original = support.note_access
    calls: list[tuple[Any, ...]] = []

    def raced(connection: Any, *args: Any) -> None:
        calls.append(args)
        with checkpoints.outbox.hub.pool.connection() as other, other.transaction():
            original(other, *args)
        original(connection, *args)

    monkeypatch.setattr(support, "note_access", raced)
    path_of, rows, _live, _ended = LISTS[name]
    status, body = error(person.browser.get(path_of(checkpoints), params={"limit": "2"}))
    assert (status, body[rows], body["total"]) == (200, [], 0), body
    assert len(calls) == 2, "refused once, then read anew"
    [(count,)] = desk.rows("SELECT count(*) FROM hub.support_access WHERE user_id = %s", person.id)
    assert count == 1


@pytest.mark.parametrize("name", LISTS)
def test_an_empty_list_has_a_total_of_none(checkpoints: Checkpoints, name: str) -> None:
    path_of, rows, _live, ended = LISTS[name]
    body = _read(checkpoints, path_of(checkpoints), state=ended)
    assert (body[rows], body["total"], body["next_before"], body["cut"]) == ([], 0, None, False)


def test_the_requests_of_one_pull_request_are_found_among_all(checkpoints: Checkpoints) -> None:
    _seed(checkpoints, 2, 4)
    desk, admin, path = checkpoints.outbox.desk, checkpoints.scene.admin.id, requests_path(checkpoints)
    at = checkpoints.outbox.hub.clock()
    # the same number of another repository, and the same pull request asked in another workgroup
    values = (admin, uuid7(), "other-repo-key", "refused", "not_open", None, at, at, at)
    desk.execute(REQUEST, uuid7(), desk.org, desk.wg, "dfxswiss/api", 5, *values)
    values = (admin, uuid7(), "other-group-key", "refused", "not_open", None, at, at, at)
    desk.execute(REQUEST, uuid7(), desk.org, uuid7(), "dfxswiss/agent", 5, *values)
    body = _read(checkpoints, path, repo="DFXswiss/agent", number="5")
    [row] = body["requests"]
    assert (row["repo"], row["number"], body["total"]) == ("dfxswiss/agent", 5, 1)
    known, unknown = row["blockers"]
    assert (known["code"], unknown["code"]) == ("draft", "rule_new_kind")
    assert "new_kind" in unknown["text"]
    live = _read(checkpoints, path, repo="dfxswiss/agent", number="5", state="live")
    assert (live["requests"], live["total"]) == ([], 0)
    live = _read(checkpoints, path, repo="dfxswiss/agent", number="1", state="live")
    assert ([item["number"] for item in live["requests"]], live["total"]) == ([1], 1)


def test_the_pages_of_one_pull_request_hold_its_requests_once(checkpoints: Checkpoints) -> None:
    """Nine requests of one pull request among others, the live one the oldest, then two at every moment: every page of
    them, alone, with `state=live` and with `state=ended`, in the order of the whole list."""
    desk, admin, clock = checkpoints.outbox.desk, checkpoints.scene.admin.id, checkpoints.outbox.hub.clock
    path = requests_path(checkpoints)
    for index in range(9):
        if index % 2 == 1:
            clock.advance(1)
        at, live = clock(), index == 0
        values = ("queued", None, None, at, at, None) if live else ("refused", "not_open", None, at, at, at)
        for repo, number in (("dfxswiss/agent", 7), ("dfxswiss/agent", 8), ("dfxswiss/api", 7)):
            key = f"{repo[9:]}-{number}-{index:04d}"
            desk.execute(REQUEST, uuid7(), desk.org, desk.wg, repo, number, admin, uuid7(), key, *values)
    clock.advance(1)
    one = {"repo": "DFXswiss/agent", "number": "7"}
    rows = _read(checkpoints, path)["requests"]
    whole = [row for row in rows if (row["repo"], row["number"]) == ("dfxswiss/agent", 7)]
    assert len(whole) == 9
    assert _walk(checkpoints, path, "requests", limit="3", **one) == (whole, 9)
    assert _walk(checkpoints, path, "requests", limit="3", state="ended", **one) == (whole[:8], 8)
    assert _walk(checkpoints, path, "requests", limit="3", state="live", **one) == (whole[8:], 1)


def test_the_open_grants_of_one_person_are_found_among_all(checkpoints: Checkpoints) -> None:
    """Five open grants of one person among others and one revoked, asked by the person and by another reader: every
    page of them in the order of the whole list, and none of another workgroup."""
    desk, admin, clock = checkpoints.outbox.desk, checkpoints.scene.admin.id, checkpoints.outbox.hub.clock
    path, person = grants_path(checkpoints), checkpoints.scene.reader.id
    for index in range(6):
        if index % 2 == 0:
            clock.advance(1)
        at = clock()
        ended = (admin, at) if index == 5 else (None, None)
        for who in (person, uuid7()):
            desk.execute(GRANT, uuid7(), desk.org, desk.wg, who, f"p-{index}", admin, at, *ended)
    desk.execute(GRANT, uuid7(), desk.org, uuid7(), person, "elsewhere", admin, clock(), None, None)
    clock.advance(1)
    rows = _read(checkpoints, path)["grants"]
    mine = [row for row in rows if row["person_id"] == person and row["revoked_at"] is None]
    assert len(mine) == 5
    one = {"state": "open", "person": person}
    assert _walk(checkpoints, path, "grants", limit="2", **one) == (mine, 5)
    status, other = error(checkpoints.scene.writer.browser.get(path, params=one))
    assert (status, other["grants"], other["total"]) == (200, mine, 5)
    none = _read(checkpoints, path, state="open", person=str(uuid7()))
    assert (none["grants"], none["total"], none["next_before"]) == ([], 0, None)


def test_a_person_needs_an_id_and_the_open_grants(checkpoints: Checkpoints) -> None:
    path, reader = grants_path(checkpoints), checkpoints.scene.reader
    for params, pointer in (
        ({"state": "open", "person": "alice"}, "/person"),
        ({"state": "open", "person": ""}, "/person"),
        ({"state": "open", "person": "6f1c2d3e-4b5a-4c6d-8e7f-0123456789ab"}, "/person"),  # version 4
        ({"state": "open", "person": str(reader.id).upper()}, "/person"),
        ({"person": reader.id}, "/state"),
        ({"state": "revoked", "person": reader.id}, "/state"),
    ):
        answer = error(reader.browser.get(path, params=params, extensions=NOT_CONTRACT))
        assert answer == (400, {"error": "request_invalid", "detail": {"pointers": [pointer]}}), params


def test_a_new_request_and_a_new_grant_lead_their_pages(checkpoints: Checkpoints) -> None:
    writer = checkpoints.scene.writer
    _seed(checkpoints, 1, 3)
    pull(checkpoints, 900)
    made = grant(checkpoints, writer.id)[1]
    asked = ask(checkpoints, writer, 900)[1]
    assert _read(checkpoints, grants_path(checkpoints), limit="1")["grants"] == [made]
    assert _read(checkpoints, requests_path(checkpoints), limit="1", state="live")["requests"] == [asked]


def test_can_manage_stands_on_every_page(checkpoints: Checkpoints) -> None:
    _seed(checkpoints, 1, 3)
    manage(checkpoints, checkpoints.scene.reader.id)
    for path in (grants_path(checkpoints), managers_path(checkpoints)):
        first = _read(checkpoints, path, limit="2")
        second = _read(checkpoints, path, limit="2", before=str(first["next_before"]))
        assert (first["can_manage"], second["can_manage"]) == (True, True)
        status, other = error(checkpoints.scene.writer.browser.get(path, params={"limit": "2"}))
        assert (status, other["can_manage"]) == (200, False)


@pytest.mark.parametrize("name", LISTS)
def test_a_malformed_page_is_refused(checkpoints: Checkpoints, name: str) -> None:
    path = LISTS[name][0](checkpoints)
    reader = checkpoints.scene.reader.browser
    assert len(FAR) <= paging.CURSOR_MAX < len(NESTED)
    for params, pointers in (
        ({"state": "all"}, ["/state"]),
        ({"before": "bm90LWEtY3Vyc29y"}, ["/before"]),
        ({"before": ""}, ["/before"]),
        ({"before": FAR}, ["/before"]),
        ({"before": NESTED}, ["/before"]),
        ({"limit": ""}, None),
        ({"limit": "0"}, None),
        ({"limit": "201"}, None),
        ({"limit": "1" * 4301}, None),
    ):
        status, body = error(reader.get(path, params=params, extensions=NOT_CONTRACT))
        assert (status, body["error"]) == (400, "request_invalid"), (str(params)[:60], body)
        if pointers is not None:
            assert body["detail"] == {"pointers": pointers}


def test_a_pull_request_needs_its_repository_and_its_number(checkpoints: Checkpoints) -> None:
    path, reader = requests_path(checkpoints), checkpoints.scene.reader.browser
    for params, pointer in (
        ({"repo": "DFXswiss/agent"}, "/number"),
        ({"number": "5"}, "/repo"),
        ({"repo": "agent", "number": "5"}, "/repo"),
        ({"repo": "DFXswiss/agent", "number": "0"}, "/number"),
        ({"repo": "DFXswiss/agent", "number": "2147483648"}, "/number"),
    ):
        answer = error(reader.get(path, params=params, extensions=NOT_CONTRACT))
        assert answer == (400, {"error": "request_invalid", "detail": {"pointers": [pointer]}}), params
