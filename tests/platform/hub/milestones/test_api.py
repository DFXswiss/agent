"""The hub API of milestones (ADR-1049 sections 1, 5, 6 and 7): every route with the rights of section 5, idempotent
links, ending instead of deleting, the bounds, `milestone_ended`, what a reader cannot read, a removed link row as
`missing`, the audit row of every write, no DELETE grant and the kept versions of `hub.row_history`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import MAX_SAFE_INTEGER, b64u_encode, canonical
from agent_hub.errors import HubError
from agent_hub.milestones import service
from agent_hub.milestones import state as rule
from tests.platform.hub.kept import history
from tests.platform.hub.milestones.support import Board, Link, tag
from tests.platform.hub.orgs.support import new_id

Json = dict[str, Any]


def _error(response: Any) -> tuple[int, Any]:
    return response.status_code, response.json().get("error")


# --- create, show, list ----------------------------------------------------------------------------------------------


def test_create_and_show_a_milestone_of_the_organization(board: Board) -> None:
    admin, writer = board.scene.admin, board.scene.writer
    milestone = new_id()
    response = board.create(
        admin, milestone=milestone, responsible=writer, day="2026-12-31", time="17:00", zone="Europe/Zurich"
    )
    assert response.status_code == 200, response.text
    found = response.json()["milestone"]
    assert found["id"] == milestone
    assert (found["org_id"], found["wg_id"], found["responsible_id"]) == (board.org, None, writer.id)
    assert found["target"] == {"day": "2026-12-31", "time": "17:00", "zone": "Europe/Zurich"}
    assert found["due_at"] == "2026-12-31T16:00:00.000Z"
    # nothing in its scope yet: open, empty (a new milestone is not at risk)
    assert (found["state"], found["reasons"]) == ("open", ["empty"])
    assert found["figures"] == {
        "prs": {"total": 0, "merged": 0, "open": 0, "closed": 0, "missing": 0},
        "items": {"total": 0, "done": 0},
        "tasks": {"total": 0},
    }
    shown = board.shown(writer, milestone)
    assert shown["milestone"] == found
    assert (shown["prs"], shown["tasks"], shown["items"]) == ([], [], [])
    assert shown["hidden"] == {"prs": 0, "tasks": 0}
    assert shown["missing"] == {"prs": [], "items": []}
    assert shown["profiles"][milestone]["event"]["header"]["kind"] == "milestone.profile"
    assert shown["item_texts"] == {}
    (row,) = board.audit("milestone.create")
    assert row[:3] == ("user", admin.id, milestone)
    assert row[4] == {
        "wg_id": None,
        "responsible_id": writer.id,
        "target_day": "2026-12-31",
        "target_time": "17:00",
        "target_zone": "Europe/Zurich",
        "due_at": "2026-12-31T16:00:00.000Z",
    }


def test_create_is_idempotent_by_its_id(board: Board) -> None:
    admin = board.scene.admin
    milestone = new_id()
    event = board.event(admin, "milestone.profile", milestone)
    first = board.create(admin, milestone=milestone, event=event)
    again = board.create(admin, milestone=milestone, event=event)
    assert again.status_code == 200, again.text
    assert again.json()["milestone"] == first.json()["milestone"]
    assert len(board.audit("milestone.create")) == 1
    # other content under the same ID
    assert _error(board.create(admin, milestone=milestone, day="2027-01-01", event=event)) == (409, "id_conflict")
    assert _error(board.create(admin, milestone=milestone, zone="Europe/Zurich", event=event)) == (409, "id_conflict")


@pytest.mark.parametrize(
    ("target", "pointer"),
    [
        ({"day": "2026-02-30"}, "/target/day"),
        ({"day": "1899-12-31"}, "/target/day"),
        ({"day": "26-12-31"}, "/target/day"),
        ({"time": "25:00"}, "/target/time"),
        ({"time": "02:30", "day": "2026-03-29", "zone": "Europe/Zurich"}, "/target/time"),
        ({"zone": "Mars/Olympus"}, "/target/zone"),
    ],
)
def test_a_target_out_of_form_is_refused_at_its_pointer(board: Board, target: Json, pointer: str) -> None:
    admin = board.scene.admin
    options = {"day": "2026-12-31", "zone": "UTC", **target}
    response = board.create(admin, extensions={"contract": False}, **options)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == [pointer]


def test_who_may_create(board: Board) -> None:
    scene = board.scene
    # a milestone of the organization: an admin only
    assert _error(board.create(scene.writer)) == (403, "forbidden")
    # a milestone of a workgroup: wg:write
    assert board.create(scene.writer, wg=board.wg).status_code == 200
    assert _error(board.create(scene.reader, wg=board.wg, responsible=scene.writer)) == (403, "forbidden")
    # a stranger is no member of the organization (the route's right)
    assert _error(board.create(scene.stranger)) == (403, "forbidden")
    # a workgroup of another organization
    other = board.scene.world.public_org()
    response = board.create(scene.admin, wg=other.default_wg)
    assert response.status_code == 400
    assert response.json()["detail"]["pointers"] == ["/wg_id"]


def test_the_responsible_person_is_a_member_and_writes_the_workgroup(board: Board) -> None:
    scene = board.scene
    for person in (scene.stranger.id, board.scene.device.id, new_id()):
        response = board.create(scene.admin, responsible=person)
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["pointers"] == ["/responsible_id"]
    # a workgroup milestone: the responsible person writes the workgroup
    response = board.create(scene.writer, wg=board.wg, responsible=scene.reader)
    assert response.json()["detail"]["pointers"] == ["/responsible_id"]
    assert board.create(scene.writer, wg=board.wg, responsible=scene.writer).status_code == 200


def test_the_profile_event_names_the_milestone_and_its_scope(board: Board) -> None:
    admin = board.scene.admin
    milestone = new_id()
    for event in (
        board.event(admin, "milestone.profile", new_id()),  # another ref
        board.event(admin, "milestone.item", milestone),  # another kind
        board.event(admin, "milestone.profile", milestone, board.wg),  # the workgroup's scope for an org milestone
        {"header": "x"},
    ):
        response = board.create(admin, milestone=milestone, event=event, extensions={"contract": False})
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["pointers"] == ["/event"]
    # the sealed kinds are taken only through the milestone routes
    stored = board.scene.post(admin, board.event(admin, "milestone.profile", milestone))
    assert stored.status_code == 400
    assert stored.json()["detail"]["pointers"] == ["/events/0/event/header/kind"]


def test_reading_a_milestone_needs_the_right_of_its_scope(board: Board) -> None:
    scene = board.scene
    org_milestone = board.created()
    wg_milestone = board.created(scene.writer, wg=board.wg)
    only_admin = board.second_wg()
    hidden = board.created(scene.admin, wg=only_admin)
    for actor in (scene.writer, scene.reader, scene.admin):
        assert board.show(actor, org_milestone).status_code == 200
        assert board.show(actor, wg_milestone).status_code == 200
    assert _error(board.show(scene.writer, hidden)) == (404, "not_found")
    assert board.show(scene.admin, hidden).status_code == 200
    assert _error(board.show(scene.stranger, org_milestone)) == (404, "not_found")
    assert _error(board.show(scene.writer, new_id())) == (404, "not_found")
    # the milestone of another organization through this one's path
    other = board.scene.world.public_org(scene.stranger)
    foreign = Board(board.scene)
    response = scene.stranger.browser.get(f"/v1/orgs/{other.id}/milestones/{org_milestone}")
    assert _error(response) == (404, "not_found")
    assert foreign is not None
    listed = board.listed(scene.writer).json()
    assert {item["id"] for item in listed["items"]} == {org_milestone, wg_milestone}
    assert set(board.listed(scene.admin).json()["profiles"]) == {org_milestone, wg_milestone, hidden}


def test_the_list_orders_filters_counts_and_pages(board: Board) -> None:
    scene = board.scene
    late = board.created(day="2027-06-01")
    early = board.created(day="2026-12-01")
    soon = board.created(day="2026-11-22")  # within 72 hours of the hub clock (2026-11-21T12:00)
    board.item(scene.writer, soon)  # something live within 72 hours: at risk (the empty ones are open)
    wg_one = board.created(scene.writer, wg=board.wg, day="2026-12-15")
    first = board.listed(scene.admin, limit="2").json()
    assert [item["id"] for item in first["items"]] == [soon, early]
    assert first["counts"] == {"open": 3, "at_risk": 1, "overdue": 0, "live": 4, "ended": 0, "all": 4}
    second = board.listed(scene.admin, limit="2", cursor=first["next_cursor"]).json()
    assert [item["id"] for item in second["items"]] == [wg_one, late]
    assert second["next_cursor"] is None
    only_wg = board.listed(scene.admin, wg=board.wg).json()
    assert [item["id"] for item in only_wg["items"]] == [wg_one]
    assert only_wg["counts"] == {"open": 1, "at_risk": 0, "overdue": 0, "live": 1, "ended": 0, "all": 1}
    # ended milestones: by their last change, newest first
    assert board.cancel(scene.admin, early).status_code == 200
    board.hub.clock.advance(1)
    assert board.cancel(scene.admin, late).status_code == 200
    ended = board.listed(scene.admin, state="ended", limit="1").json()
    assert [item["id"] for item in ended["items"]] == [late]
    rest = board.listed(scene.admin, state="ended", cursor=ended["next_cursor"]).json()
    assert [item["id"] for item in rest["items"]] == [early]
    # the counts do not depend on state, limit or cursor: the same for both lists
    counts = {"open": 1, "at_risk": 1, "overdue": 0, "live": 2, "ended": 2, "all": 4}
    assert board.listed(scene.admin).json()["counts"] == counts
    assert ended["counts"] == counts
    assert board.listed(scene.admin, wg=board.wg, state="ended").json()["counts"]["all"] == 1
    # a filter the caller cannot read, and malformed parameters
    assert _error(board.listed(scene.writer, wg=board.second_wg())) == (404, "not_found")
    for query, pointer in (
        ({"state": "done"}, "/state"),
        ({"wg": "x"}, "/wg"),
        ({"task": "x"}, "/task"),
        ({"cursor": "nonsense"}, "/cursor"),
    ):
        response = board.scene.admin.browser.get(board.base(), params=query, extensions={"contract": False})
        assert response.status_code == 400, query
        assert response.json()["detail"]["pointers"] == [pointer]


def test_the_list_by_the_state_now(board: Board) -> None:
    scene = board.scene
    late = [board.created(day=day) for day in ("2026-11-01", "2026-11-02", "2026-11-03")]  # past the hub clock
    soon = board.created(day="2026-11-22")
    board.item(scene.writer, soon)
    in_wg = board.created(scene.writer, wg=board.wg, day="2026-12-15")
    later = board.created(day="2027-06-01")
    ended = board.created()
    assert board.cancel(scene.admin, ended).status_code == 200
    counts = {"open": 2, "at_risk": 1, "overdue": 3, "live": 6, "ended": 1, "all": 7}
    for status, expected in (("open", [in_wg, later]), ("at_risk", [soon]), ("overdue", late)):
        found = board.listed(scene.admin, status=status).json()
        assert [item["id"] for item in found["items"]] == expected
        assert {item["state"] for item in found["items"]} == {status}
        assert found["counts"] == counts  # its number is the one of the same name
        assert len(expected) == counts[status]
    # by pages, and together with the workgroup
    first = board.listed(scene.admin, state="open", status="overdue", limit="2").json()
    rest = board.listed(scene.admin, status="overdue", limit="2", cursor=first["next_cursor"]).json()
    assert [item["id"] for item in [*first["items"], *rest["items"]]] == late
    assert rest["next_cursor"] is None
    only_wg = board.listed(scene.admin, status="open", wg=board.wg).json()
    assert ([item["id"] for item in only_wg["items"]], only_wg["counts"]["open"]) == ([in_wg], 1)
    # no state of an open milestone, and none of the ended ones
    for query in ({"status": "reached"}, {"status": "open", "state": "ended"}):
        response = scene.admin.browser.get(board.base(), params=query, extensions={"contract": False})
        assert response.status_code == 400
        assert response.json()["detail"]["pointers"] == ["/status"]


def test_every_ended_milestone_is_counted(board: Board, owner: psycopg.Connection[Any]) -> None:
    """A client shows `ended` and `all` as exact numbers, so neither stops at a bound."""
    board.ended_before(owner, 1_500)
    board.created()
    for state in ("open", "ended"):
        counts = board.listed(board.scene.admin, state=state).json()["counts"]
        assert (counts["live"], counts["ended"], counts["all"]) == (1, 1_500, 1_501)
    in_wg = board.listed(board.scene.admin, wg=board.wg).json()["counts"]
    assert (in_wg["live"], in_wg["ended"], in_wg["all"]) == (0, 750, 750)


def test_the_ended_ones_are_paged_over_every_readable_workgroup(board: Board) -> None:
    """The page is read per workgroup and for the organization itself: together in one order, and none of a workgroup
    the caller does not read."""
    scene, hidden = board.scene, board.second_wg()
    made: list[tuple[str, str | None]] = []
    for wg in (None, board.wg, hidden, hidden, board.wg, None, hidden):
        made.append((board.created(wg=wg), wg))
        assert board.cancel(scene.admin, made[-1][0]).status_code == 200
        board.hub.clock.advance(1)
    for actor, wgs in ((scene.writer, (None, board.wg)), (scene.admin, (None, board.wg, hidden))):
        expected = [milestone for milestone, wg in reversed(made) if wg in wgs]
        found: list[str] = []
        after: dict[str, str] | None = {}
        while after is not None:
            page = board.listed(actor, state="ended", limit="2", **after).json()
            found += [item["id"] for item in page["items"]]
            assert page["counts"]["ended"] == len(expected)
            after = {"cursor": page["next_cursor"]} if page["next_cursor"] else None
        assert found == expected


def test_targets_after_the_year_2255_are_listed_by_pages(board: Board) -> None:
    """Their due time is more microseconds than canonical JSON has integers for."""
    far = [board.created(day=day) for day in ("2255-06-04", "2255-06-06", "2900-01-01", "2999-12-31")]
    found: list[str] = []
    after: dict[str, str] | None = {}
    while after is not None:
        response = board.listed(board.scene.admin, limit="1", **after)
        assert response.status_code == 200, response.text
        page = response.json()
        found += [item["id"] for item in page["items"]]
        after = {"cursor": page["next_cursor"]} if page["next_cursor"] else None
    assert found == far


def test_the_list_by_task(board: Board) -> None:
    scene = board.scene
    task = board.task()
    other_task = board.task()
    by_task = board.created()
    by_link = board.created()
    board.created()
    assert board.add_task(scene.writer, by_task, task).status_code == 200
    link = board.link(task)
    assert board.add_pr(scene.writer, by_link, link).status_code == 200
    found = board.listed(scene.writer, task=task).json()
    assert {item["id"] for item in found["items"]} == {by_task, by_link}
    assert found["counts"] == {"open": 2, "at_risk": 0, "overdue": 0, "live": 2, "ended": 0, "all": 2}
    # the task tab's "Show all {n}": every milestone of the task, open and ended, counted by the hub
    assert board.cancel(scene.admin, by_link).status_code == 200
    counted = board.listed(scene.writer, task=task, limit="1").json()["counts"]
    assert (counted["live"], counted["ended"], counted["all"]) == (1, 1, 2)
    assert board.listed(scene.writer, task=other_task).json()["items"] == []
    assert _error(board.listed(scene.writer, task=new_id())) == (404, "not_found")
    hidden_task = board.task(board.second_wg())
    assert _error(board.listed(scene.writer, task=hidden_task)) == (404, "not_found")


# --- the parts by pages ----------------------------------------------------------------------------------------------


def _filled(board: Board) -> str:
    """A milestone with three pull requests (one merged), tasks and items (the first two done) and, of a workgroup only
    the admin reads, one pull request and one task."""
    scene = board.scene
    milestone, hidden = board.created(), board.second_wg()
    links = [board.link(number=number) for number in (31, 32, 33)]
    for link in links:
        assert board.add_pr(scene.writer, milestone, link).status_code == 200
        assert board.add_task(scene.writer, milestone, board.task()).status_code == 200
        board.hub.clock.advance(1)
    items = [board.item(scene.writer, milestone) for _ in range(3)]
    for item in items[:2]:
        assert board.tick(scene.writer, milestone, item).status_code == 200
    board.watch(links[0], "merged")
    assert board.add_pr(scene.admin, milestone, board.link(wg=hidden, number=34)).status_code == 200
    assert board.add_task(scene.admin, milestone, board.task(hidden)).status_code == 200
    return milestone


def test_the_first_rows_of_each_part_with_their_totals(board: Board) -> None:
    writer, milestone = board.scene.writer, _filled(board)
    whole = board.shown(writer, milestone)
    assert not {"totals", "missing_items"} & set(whole)  # an older client's answer
    response = board.show(writer, milestone, params={"limit": "1"})
    assert response.status_code == 200, response.text
    found = response.json()
    for part in ("prs", "tasks", "items"):
        assert found[part] == whole[part][:1]
        assert found["totals"][part] == len(whole[part]) == 3
    # the first missing pull request is the first of the list; the missing item is not among the first items
    assert found["missing"] == {"prs": [whole["prs"][0]["id"]], "items": [whole["items"][2]["id"]]}
    assert (found["totals"]["missing_prs"], found["totals"]["missing_items"]) == (2, 1)
    assert found["missing_items"] == [whole["items"][2]]
    texts = whole["item_texts"]
    assert found["item_texts"] == {item["id"]: texts[item["id"]] for item in (whole["items"][0], whole["items"][2])}
    assert (found["milestone"], found["hidden"]) == (whole["milestone"], {"prs": 1, "tasks": 1})
    for limit in ("0", "51"):
        refused = board.show(writer, milestone, params={"limit": limit}, extensions={"contract": False})
        assert _error(refused) == (400, "request_invalid")


@pytest.mark.parametrize("part", ["prs", "tasks", "items"])
def test_a_part_is_read_by_pages(board: Board, part: str) -> None:
    scene, milestone = board.scene, _filled(board)
    whole = board.shown(scene.writer, milestone)
    rows: list[Json] = []
    texts: Json = {}
    page: Json = {}
    for size in (2, 1):
        after = {"cursor": page["next_cursor"]} if page else {}
        response = board.part(scene.writer, milestone, part, limit="2", **after)
        assert response.status_code == 200, response.text
        page = response.json()
        assert (len(page[part]), page["total"]) == (size, 3)
        rows += page[part]
        texts |= page.get("item_texts", {})
    assert page["next_cursor"] is None
    assert rows == whole[part]
    assert texts == (whole["item_texts"] if part == "items" else {})
    # without parameters the first page; the admin reads the other workgroup as well
    everything = board.part(scene.admin, milestone, part).json()
    assert (everything["total"], everything["next_cursor"]) == (3 if part == "items" else 4, None)
    # the rights of the milestone, and a limit out of bounds
    only_admin = board.created(scene.admin, wg=board.second_wg())
    assert _error(board.part(scene.writer, only_admin, part)) == (404, "not_found")
    assert _error(board.part(scene.writer, new_id(), part)) == (404, "not_found")
    refused = scene.writer.browser.get(
        f"{board.base()}/{milestone}/{part}", params={"limit": "51"}, extensions={"contract": False}
    )
    assert _error(refused) == (400, "request_invalid")


@pytest.mark.parametrize("part", ["", "?limit", "/prs", "/tasks", "/items"])
def test_a_huge_limit_and_cursor_are_refused_before_they_are_read(board: Board, part: str) -> None:
    """More digits than Python converts and more brackets than its JSON parser nests are a wrong request (400), never an
    error of the hub: the list (``), the milestone (`?limit`) and each part."""
    path = board.base() if not part else f"{board.base()}/{board.created()}{part.removeprefix('?limit')}"
    nested = b64u_encode(b"[" * 48_000)
    queries: list[tuple[dict[str, str], list[str] | None]] = [({"limit": "9" * 4_400}, None), ({"limit": "010"}, None)]
    if part != "?limit":
        longest = b64u_encode(b"[" * 192)
        assert (len(longest), len(nested)) == (service.CURSOR_MAX, 64_000)
        queries += [({"cursor": text}, ["/cursor"]) for text in (nested, longest, longest + "A")]
    for query, pointers in queries:
        response = board.scene.admin.browser.get(path, params=query, extensions={"contract": False})
        assert _error(response) == (400, "request_invalid")
        assert (response.json().get("detail") or {}).get("pointers") == pointers


def test_every_cursor_the_hub_makes_is_far_shorter_than_the_bound() -> None:
    """With the largest time and the longest ID a cursor can hold: the last exact integer (the year 2255), as text the
    times after it to the end of the last target day."""
    last = UUID(int=2**128 - 1)
    latest = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=MAX_SAFE_INTEGER)
    place = (len(rule.PR_RANK), MAX_SAFE_INTEGER, str(last))
    part = service._place_cursor(place)
    assert len(part) * 2 < service.CURSOR_MAX
    assert service.decode_place(part) == place
    for at in (latest, latest + timedelta(microseconds=1), datetime(3000, 1, 1, tzinfo=UTC)):
        listed = service._cursor(at, last)
        assert len(listed) * 2 < service.CURSOR_MAX
        assert service.decode_cursor(listed) == (at, last)
    # one form per time: text only where the integer is not exact
    with pytest.raises(HubError):
        service.decode_cursor(b64u_encode(canonical({"at": "5", "id": str(last)})))


# --- edit and cancel -------------------------------------------------------------------------------------------------


def test_edit_the_target_and_the_responsible_person(board: Board) -> None:
    scene = board.scene
    milestone = board.created(responsible=scene.writer)
    body = {"target": {"day": "2027-01-15", "time": "09:30", "zone": "Asia/Tokyo"}, "responsible_id": scene.admin.id}
    response = board.edit(scene.admin, milestone, body)
    assert response.status_code == 200, response.text
    found = response.json()["milestone"]
    assert found["target"] == {"day": "2027-01-15", "time": "09:30", "zone": "Asia/Tokyo"}
    assert found["due_at"] == "2027-01-15T00:30:00.000Z"
    assert found["responsible_id"] == scene.admin.id
    (row,) = board.audit("milestone.edit")
    assert row[4] == {
        "target_day_from": "2026-12-31",
        "target_day_to": "2027-01-15",
        "target_time_from": None,
        "target_time_to": "09:30",
        "target_zone_from": "UTC",
        "target_zone_to": "Asia/Tokyo",
        "due_at_from": "2027-01-01T00:00:00.000Z",
        "due_at_to": "2027-01-15T00:30:00.000Z",
        "responsible_id_from": scene.writer.id,
        "responsible_id_to": scene.admin.id,
    }
    # the old values are kept (rule E-66)
    kept = [old for op, _key, old, _kind, _sel in history(board.hub.pool, "milestone") if op == "update"]
    assert kept[-1]["responsible_id"] == scene.writer.id
    # the same values again change nothing
    again = board.edit(scene.admin, milestone, body)
    assert again.status_code == 200
    assert len(board.audit("milestone.edit")) == 1
    # a new title alone is a new event, no edit row
    titled = board.edit(scene.admin, milestone, {"event": board.event(scene.admin, "milestone.profile", milestone)})
    assert titled.status_code == 200
    assert len(board.audit("milestone.edit")) == 1
    assert len(board.rows("SELECT 1 FROM hub.event WHERE kind = 'milestone.profile' AND ref = %s", milestone)) == 2
    # `time: null` clears the time: the end of the target day in its zone
    cleared = board.edit(scene.admin, milestone, {"target": {"day": "2027-01-15", "time": None, "zone": "Asia/Tokyo"}})
    assert cleared.status_code == 200, cleared.text
    found = cleared.json()["milestone"]
    assert (found["target"]["time"], found["due_at"]) == (None, "2027-01-15T15:00:00.000Z")
    last = board.audit("milestone.edit")[-1][4]
    assert (last["target_time_from"], last["target_time_to"]) == ("09:30", None)
    assert (last["due_at_from"], last["due_at_to"]) == ("2027-01-15T00:30:00.000Z", "2027-01-15T15:00:00.000Z")


def test_who_may_edit_and_cancel(board: Board) -> None:
    scene = board.scene
    org_milestone = board.created(responsible=scene.writer)
    # the responsible person edits an organization's milestone; another member does not
    assert board.edit(scene.writer, org_milestone, {"target": {"day": "2027-02-01", "zone": "UTC"}}).status_code == 200
    assert _error(board.edit(scene.reader, org_milestone, {"responsible_id": scene.reader.id})) == (403, "forbidden")
    assert _error(board.cancel(scene.reader, org_milestone)) == (403, "forbidden")
    # a workgroup milestone: wg:write
    wg_milestone = board.created(scene.writer, wg=board.wg)
    assert _error(board.edit(scene.reader, wg_milestone, {"responsible_id": scene.writer.id})) == (403, "forbidden")
    assert board.edit(scene.writer, wg_milestone, {"responsible_id": scene.writer.id}).status_code == 200
    # at least one field
    empty = board.edit(scene.admin, org_milestone, {}, extensions={"contract": False})
    assert empty.status_code == 400
    # an unknown milestone
    assert _error(board.edit(scene.admin, new_id(), {"responsible_id": scene.admin.id})) == (404, "not_found")
    assert _error(board.edit(scene.admin, org_milestone, {"responsible_id": scene.stranger.id})) == (
        400,
        "request_invalid",
    )


def test_cancel_and_milestone_ended(board: Board) -> None:
    scene = board.scene
    milestone = board.created()
    item = board.item(scene.writer, milestone)
    response = board.cancel(scene.admin, milestone)
    assert response.status_code == 200
    found = response.json()["milestone"]
    assert (found["state"], found["reasons"], found["cancelled_by"]) == ("cancelled", [], scene.admin.id)
    (row,) = board.audit("milestone.cancel")
    assert row[4] == {"state_before": "open"}
    ended = (409, "conflict")
    assert _error(board.cancel(scene.admin, milestone)) == ended
    assert board.cancel(scene.admin, milestone).json()["detail"] == {"reason": "milestone_ended"}
    assert _error(board.edit(scene.admin, milestone, {"responsible_id": scene.writer.id})) == ended
    assert _error(board.add_task(scene.writer, milestone, board.task())) == ended
    assert _error(board.add_pr(scene.writer, milestone, board.link())) == ended
    assert _error(board.add_item(scene.writer, milestone)) == ended
    assert _error(board.tick(scene.writer, milestone, item)) == ended
    assert _error(board.end_item(scene.writer, milestone, item)) == ended
    # the sealed title may still be corrected
    titled = board.edit(scene.admin, milestone, {"event": board.event(scene.admin, "milestone.profile", milestone)})
    assert titled.status_code == 200


# --- pull requests ---------------------------------------------------------------------------------------------------


def test_link_a_pull_request_idempotently_and_end_it(board: Board) -> None:
    scene = board.scene
    milestone = board.created()
    link = board.link()
    response = board.add_pr(scene.writer, milestone, link)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] is True
    pr = body["pr"]
    assert (pr["wg_id"], pr["epoch"], pr["tag"], pr["task_id"], pr["state"]) == (
        link.wg,
        1,
        link.tag,
        link.task,
        "open",
    )
    assert pr["link"]["linked_by"] == scene.writer.id
    assert body["milestone"]["figures"]["prs"] == {"total": 1, "merged": 0, "open": 1, "closed": 0, "missing": 0}
    again = board.add_pr(scene.writer, milestone, link)
    assert again.json()["created"] is False
    assert again.json()["pr"] == pr
    (row,) = board.audit("milestone.pr_link")
    assert row[3] == link.task
    assert row[4] == {
        "link": pr["id"],
        "wg_id": link.wg,
        "epoch": 1,
        "tag": link.tag,
        "task_id": link.task,
        "session_id": None,
    }
    ended = board.end_pr(scene.writer, milestone, pr["id"])
    assert ended.status_code == 200
    assert ended.json()["milestone"]["figures"]["prs"]["total"] == 0
    assert len(board.audit("milestone.pr_unlink")) == 1
    assert _error(board.end_pr(scene.writer, milestone, pr["id"])) == (404, "not_found")
    # the row stays, a second live link after the end is a new row
    assert board.add_pr(scene.writer, milestone, link).json()["created"] is True
    rows = board.rows(
        "SELECT ended_at IS NULL FROM hub.milestone_pr WHERE milestone_id = %s ORDER BY added_at", milestone
    )
    assert sorted(found for (found,) in rows) == [False, True]


def test_who_may_link_a_pull_request(board: Board) -> None:
    scene = board.scene
    org_milestone = board.created()
    wg_milestone = board.created(scene.writer, wg=board.wg)
    link = board.link()
    # the reader is a member: a contributor of the organization's milestone, not of the workgroup's
    assert board.add_pr(scene.reader, org_milestone, link).status_code == 200
    assert _error(board.add_pr(scene.reader, wg_milestone, link)) == (403, "forbidden")
    # an unknown link row and one of a workgroup the caller cannot read
    unknown = Link(board.wg, 1, tag(99), link.task)
    assert _error(board.add_pr(scene.writer, org_milestone, unknown)) == (404, "not_found")
    other_wg = board.second_wg()
    hidden = board.link(wg=other_wg, number=2)
    assert _error(board.add_pr(scene.writer, org_milestone, hidden)) == (404, "not_found")
    # a workgroup milestone takes only link rows of its workgroup
    response = board.add_pr(scene.admin, wg_milestone, hidden)
    assert response.status_code == 400
    assert response.json()["detail"]["pointers"] == ["/wg_id"]
    # an organization's milestone takes link rows of every workgroup
    assert board.add_pr(scene.admin, org_milestone, hidden).status_code == 200
    # ending needs the workgroup too
    pr = board.shown(scene.admin, org_milestone)["prs"]
    hidden_row = next(found["id"] for found in pr if found["wg_id"] == other_wg)
    assert _error(board.end_pr(scene.writer, org_milestone, hidden_row)) == (404, "not_found")


def test_what_a_reader_cannot_read_is_counted_never_shown(board: Board) -> None:
    scene = board.scene
    milestone = board.created()
    other_wg = board.second_wg()
    hidden_link = board.link(wg=other_wg, number=3)
    hidden_task = board.task(other_wg)
    assert board.add_pr(scene.admin, milestone, hidden_link).status_code == 200
    assert board.add_task(scene.admin, milestone, hidden_task).status_code == 200
    visible = board.link(number=4)
    assert board.add_pr(scene.writer, milestone, visible).status_code == 200
    shown = board.shown(scene.writer, milestone)
    assert [pr["tag"] for pr in shown["prs"]] == [visible.tag]
    assert shown["tasks"] == []
    assert shown["hidden"] == {"prs": 1, "tasks": 1}
    assert shown["milestone"]["figures"]["prs"]["total"] == 2
    assert shown["milestone"]["figures"]["tasks"]["total"] == 1
    assert shown["missing"]["prs"] == [shown["prs"][0]["id"]]
    assert board.shown(scene.admin, milestone)["hidden"] == {"prs": 0, "tasks": 0}


def test_a_removed_link_row_is_missing(board: Board) -> None:
    scene = board.scene
    milestone = board.created()
    link = board.link()
    item = board.item(scene.writer, milestone)
    assert board.add_pr(scene.writer, milestone, link).status_code == 200
    assert board.tick(scene.writer, milestone, item).status_code == 200
    board.remove_link(link)
    shown = board.shown(scene.writer, milestone)
    (pr,) = shown["prs"]
    assert (pr["state"], pr["link"]) == ("missing", None)
    assert (shown["milestone"]["state"], shown["milestone"]["reasons"]) == ("at_risk", ["pr_missing"])


def test_the_pull_requests_are_listed_not_merged_first(board: Board) -> None:
    scene = board.scene
    milestone = board.created()
    links = [board.link(number=number, session=new_id()) for number in range(10, 14)]
    for link in links:
        assert board.add_pr(scene.writer, milestone, link).status_code == 200
        board.hub.clock.advance(1)
    board.outcome(links[0], "merged")
    board.watch(links[1], "closed")
    board.remove_link(links[3])
    shown = board.shown(scene.writer, milestone)
    assert [(pr["tag"], pr["state"]) for pr in shown["prs"]] == [
        (links[1].tag, "closed"),
        (links[3].tag, "missing"),
        (links[2].tag, "open"),
        (links[0].tag, "merged"),
    ]
    assert shown["missing"]["prs"] == [pr["id"] for pr in shown["prs"][:3]]


def test_the_bound_of_pull_requests(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "PRS_MAX", 2)
    scene = board.scene
    milestone = board.created()
    for number in (20, 21):
        assert board.add_pr(scene.writer, milestone, board.link(number=number)).status_code == 200
    response = board.add_pr(scene.writer, milestone, board.link(number=22))
    assert _error(response) == (413, "quota_exceeded")
    assert response.json()["detail"]["quota"] == {"scope": "object", "limit": 2, "used": 2}


# --- tasks -----------------------------------------------------------------------------------------------------------


def test_link_a_task(board: Board) -> None:
    scene = board.scene
    milestone = board.created()
    task = board.task()
    response = board.add_task(scene.reader, milestone, task)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["created"], body["task"]["task_id"]) == (True, task)
    assert body["milestone"]["figures"]["tasks"] == {"total": 1}
    assert board.add_task(scene.reader, milestone, task).json()["created"] is False
    (row,) = board.audit("milestone.task_link")
    assert row[3] == task
    assert row[4] == {"link": body["task"]["id"], "task_id": task, "session_id": None}
    assert board.end_task(scene.reader, milestone, body["task"]["id"]).status_code == 200
    assert len(board.audit("milestone.task_unlink")) == 1
    assert _error(board.end_task(scene.reader, milestone, body["task"]["id"])) == (404, "not_found")
    assert board.shown(scene.reader, milestone)["tasks"] == []


def test_who_may_link_a_task(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = board.scene
    wg_milestone = board.created(scene.writer, wg=board.wg)
    other_wg = board.second_wg(scene.writer)
    foreign_task = board.task(other_wg)
    response = board.add_task(scene.writer, wg_milestone, foreign_task)
    assert response.status_code == 400
    assert response.json()["detail"]["pointers"] == ["/task_id"]
    assert _error(board.add_task(scene.reader, wg_milestone, board.task())) == (403, "forbidden")
    org_milestone = board.created()
    assert _error(board.add_task(scene.reader, org_milestone, foreign_task)) == (404, "not_found")
    assert _error(board.add_task(scene.writer, org_milestone, new_id())) == (404, "not_found")
    linked = board.add_task(scene.writer, org_milestone, foreign_task).json()["task"]["id"]
    assert _error(board.end_task(scene.reader, org_milestone, linked)) == (404, "not_found")
    monkeypatch.setattr(service, "TASKS_MAX", 1)
    assert _error(board.add_task(scene.writer, org_milestone, board.task())) == (413, "quota_exceeded")


# --- checklist items -------------------------------------------------------------------------------------------------


def test_add_tick_untick_and_remove_items(board: Board) -> None:
    scene = board.scene
    milestone = board.created()
    first = board.item(scene.reader, milestone)
    second_id = new_id()
    response = board.add_item(scene.reader, milestone, second_id)
    assert response.status_code == 200
    assert response.json()["item"]["position"] == 2
    # the same ID again answers the item
    again = board.add_item(scene.reader, milestone, second_id)
    assert again.json()["item"] == response.json()["item"]
    assert len(board.audit("milestone.item_add")) == 2
    ticked = board.tick(scene.reader, milestone, first)
    assert ticked.json()["item"]["done"] is True
    assert ticked.json()["item"]["done_by"] == scene.reader.id
    assert board.tick(scene.reader, milestone, first).status_code == 200  # the same state again
    assert len(board.audit("milestone.item_done")) == 1
    unticked = board.tick(scene.reader, milestone, first, done=False)
    assert unticked.json()["item"]["done"] is False
    assert len(board.audit("milestone.item_undone")) == 1
    # the tick taken back is kept (rule E-66)
    kept = [old for op, _key, old, _kind, _sel in history(board.hub.pool, "milestone_item") if op == "update"]
    assert kept[-1]["done_by"] == scene.reader.id
    removed = board.end_item(scene.reader, milestone, first)
    assert removed.status_code == 200
    (row,) = board.audit("milestone.item_remove")
    assert row[4] == {"item": first, "position": 1}
    assert _error(board.end_item(scene.reader, milestone, first)) == (404, "not_found")
    assert _error(board.tick(scene.reader, milestone, first)) == (404, "not_found")
    shown = board.shown(scene.reader, milestone)
    assert [item["id"] for item in shown["items"]] == [second_id]
    assert set(shown["item_texts"]) == {second_id}
    # a new item takes the position after every earlier one, also a removed one
    assert board.add_item(scene.reader, milestone).json()["item"]["position"] == 3


def test_an_item_id_of_another_milestone_and_the_bound(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = board.scene
    first, second = board.created(), board.created()
    item = board.item(scene.writer, first)
    assert _error(board.add_item(scene.writer, second, item)) == (409, "id_conflict")
    assert _error(board.tick(scene.writer, second, item)) == (404, "not_found")
    wg_milestone = board.created(scene.writer, wg=board.wg)
    assert _error(board.add_item(scene.reader, wg_milestone, wg=board.wg)) == (403, "forbidden")
    # the item's event is in the scope of its milestone
    wrong = board.add_item(scene.writer, wg_milestone, extensions={"contract": False})
    assert wrong.status_code == 400
    assert board.add_item(scene.writer, wg_milestone, wg=board.wg).status_code == 200
    monkeypatch.setattr(service, "ITEMS_MAX", 1)
    assert _error(board.add_item(scene.writer, first)) == (413, "quota_exceeded")


def test_the_bound_of_open_milestones(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "OPEN_MAX", 1)
    board.created()
    response = board.create(board.scene.admin)
    assert _error(response) == (413, "quota_exceeded")
    assert response.json()["detail"]["quota"] == {"scope": "org", "limit": 1, "used": 1}


# --- rule E-66 -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "table", ["milestone", "milestone_pr", "milestone_task", "milestone_item", "milestone_transition"]
)
def test_the_writer_cannot_delete(board: Board, table: str) -> None:
    board.created()
    with board.hub.pool.connection() as connection:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(f"DELETE FROM hub.{table}")
        connection.rollback()
