"""U-HUB-timeline (ADR-906 section 5; work package WM-09): `GET /v1/orgs/{org}/topics/{topic}/timeline` - the epics of a
topic by rank or the children of one, spans from the own dates or the children's, the late `blocks` links between the
rows of a page, the summary, the window, the pages and their cursors, the refusals; and (invariant 2) that nothing a
reader is answered tells of a task the reader cannot read: built for k = 0, 1 and 50 unseen tasks, the answers are
equal byte for byte."""

from __future__ import annotations

import difflib
import json
from typing import Any

import pytest

from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_hub.dates import timeline
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.dates.support import (
    capture,
    epic_in,
    fields,
    link,
    new_id,
    ok,
    refusal,
    second_wg,
    set_clock,
    topic,
    typed_task,
)
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import own_type

Json = dict[str, Any]
OFF: dict[str, Any] = {"extensions": {"contract": False}}


def _get(desk: Desk, topic_id: str, actor: Actor | None = None, **params: Any) -> Any:
    """The timeline as `actor` (default: the reader); `extensions` among `params` go to the test client."""
    options = {"extensions": params.pop("extensions")} if "extensions" in params else {}
    return (actor or desk.scene.reader).browser.get(
        f"/v1/orgs/{desk.org}/topics/{topic_id}/timeline", params=params or None, **options
    )


def _ids(body: Json) -> list[str]:
    return [row["task"]["task_id"] for row in body["rows"]]


def test_the_epics_by_rank_with_their_spans_readers_and_links(desk: Desk) -> None:
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    topic_id = topic(desk)
    own = epic_in(desk, topic_id, start_date="2026-11-01", due_date="2026-11-30")
    single = epic_in(desk, topic_id, due_date="2026-12-10")
    from_children = epic_in(desk, topic_id)
    typed_task(desk, "story", parent=from_children, start_date="2026-12-05", due_date="2026-12-20")
    typed_task(desk, "story", parent=from_children, due_date="2027-01-15")
    typed_task(desk, "story", parent=from_children)
    bare = epic_in(desk, topic_id)
    # no epic: a plain task of the topic, an epic of another topic, an epic without topic
    typed_task(desk, topic_id=topic_id, due_date="2026-11-25")
    epic_in(desk, topic(desk))
    typed_task(desk, "epic")
    late = link(desk, own, single)  # own ends 11-30, single starts 12-10: in time
    blocked = link(desk, from_children, single)  # 2027-01-15 after 2026-12-10: late
    link(desk, own, bare, kind="relates")  # not a dependency
    body = ok(_get(desk, topic_id))
    assert _ids(body) == [own, single, from_children, bare]
    spans = [row["span"] for row in body["rows"]]
    assert spans == [
        {"start": "2026-11-01", "due": "2026-11-30", "from_children": False},
        {"start": "2026-12-10", "due": "2026-12-10", "from_children": False},
        {"start": "2026-12-05", "due": "2027-01-15", "from_children": True},
        None,
    ]
    assert [item["task_id"] for item in body["readers"]] == _ids(body)
    assert [item["overdue"] for item in body["readers"]] == [False, False, False, False]
    assert body["readers"][2]["children"] == {"total": 3, "todo": 3, "inProgress": 0, "completed": 0}
    assert sorted(body["links"], key=lambda item: str(item["link_id"])) == sorted(
        [
            {"link_id": late, "from_task_id": own, "to_task_id": single, "late": False},
            {"link_id": blocked, "from_task_id": from_children, "to_task_id": single, "late": True},
        ],
        key=lambda item: str(item["link_id"]),
    )
    assert body["links"] == sorted(body["links"], key=lambda item: str(item["link_id"]))
    # the window: the 91 days from the reader's day; due in it: the two epics with a due date (11-30, 12-10) and two
    # children of the third (12-20, 2027-01-15); the plain task of the topic is neither an epic nor an epic's child
    assert body["window"] == {"from": "2026-11-21", "to": "2027-02-19"}
    assert body["summary"] == {"epics_open": 4, "due_in_window": 4, "late_links": 1}
    assert (body["total"], body["next_cursor"]) == (4, None)


def test_an_own_type_of_level_epic_is_a_row_and_one_of_another_level_is_not(desk: Desk) -> None:
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    topic_id = topic(desk)
    theme, chore = own_type(desk, "epic"), own_type(desk, "standard")
    plain = epic_in(desk, topic_id)
    themed = typed_task(desk, "custom", topic_id=topic_id, type_id=theme)
    typed_task(desk, "custom", topic_id=topic_id, type_id=chore)
    child = typed_task(desk, "story", parent=themed, due_date="2026-12-01")
    body = ok(_get(desk, topic_id))
    assert _ids(body) == [plain, themed]
    assert body["summary"] == {"epics_open": 2, "due_in_window": 1, "late_links": 0}
    assert _ids(ok(_get(desk, topic_id, parent=themed))) == [child]


def test_a_blocking_task_due_on_the_day_the_blocked_one_starts_is_in_time(desk: Desk) -> None:
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    topic_id = topic(desk)
    first = epic_in(desk, topic_id, start_date="2026-12-01", due_date="2026-12-10")
    second = epic_in(desk, topic_id, start_date="2026-12-10", due_date="2026-12-20")
    third = epic_in(desk, topic_id, start_date="2026-12-09", due_date="2026-12-30")
    in_time = link(desk, first, second)  # due 12-10, starts 12-10: the same day is in time
    one_day = link(desk, first, third)  # due 12-10, starts 12-09: late by one day
    body = ok(_get(desk, topic_id))
    assert {item["link_id"]: item["late"] for item in body["links"]} == {in_time: False, one_day: True}
    assert body["summary"]["late_links"] == 1


def test_the_children_of_an_epic_and_the_parents_that_are_not_found(desk: Desk) -> None:
    topic_id = topic(desk)
    epic = epic_in(desk, topic_id)
    other_topic = topic(desk)
    first = typed_task(desk, "story", parent=epic, due_date="2026-12-01")
    second = typed_task(desk, "story", parent=epic)
    typed_task(desk, "subtask", parent=second, start_date="2026-12-02", due_date="2026-12-03")
    # a child of the epic stands in the list whatever its topic (a story takes its own topic)
    ok(fields(desk, second, {"topic_id": other_topic}))
    body = ok(_get(desk, topic_id, parent=epic))
    assert _ids(body) == [first, second]
    assert body["rows"][1]["span"] == {"start": "2026-12-02", "due": "2026-12-03", "from_children": True}
    assert all(row["task"]["epic_id"] == epic for row in body["rows"])
    story = typed_task(desk, "story", topic_id=topic_id)
    hidden_wg = second_wg(desk)
    hidden = epic_in(desk, topic_id, actor=desk.scene.admin, wg=hidden_wg)
    for parent in (story, hidden, new_id(), "not-an-id", epic_in(desk, other_topic), epic.upper()):
        assert refusal(_get(desk, topic_id, parent=parent, **OFF))[:2] == (404, "not_found"), parent
    assert refusal(_get(desk, new_id(), **OFF))[:2] == (404, "not_found")


def test_pages_follow_the_rank_with_cursors_that_name_a_row(desk: Desk) -> None:
    topic_id = topic(desk)
    epics = [epic_in(desk, topic_id) for _ in range(5)]
    seen: list[str] = []
    cursor = None
    for _ in range(5):
        body = ok(_get(desk, topic_id, limit="2", **({"cursor": cursor} if cursor else {})))
        assert body["total"] == 5
        seen += _ids(body)
        cursor = body["next_cursor"]
        if cursor is None:
            break
        assert json.loads(b64u_decode(cursor)) == {"id": _ids(body)[-1]}
    assert seen == epics
    hidden = epic_in(desk, topic_id, actor=desk.scene.admin, wg=second_wg(desk))
    for bad in (
        "%%",
        "x" * 300,
        b64u_encode(canonical({"id": new_id()})),
        b64u_encode(canonical({"id": hidden})),
        b64u_encode(canonical({"id": epics[0], "rank": "1"})),
        b64u_encode(canonical({"id": 5})),
        b64u_encode(canonical(["x"])),
        b64u_encode(b'{"id": "' + epics[0].encode() + b'"}'),
    ):
        assert refusal(_get(desk, topic_id, cursor=bad, **OFF)) == (400, "request_invalid", {"pointers": ["/cursor"]})
    assert ok(_get(desk, topic_id, limit="100"))["next_cursor"] is None
    for limit in ("0", "101", "x"):
        assert refusal(_get(desk, topic_id, limit=limit, **OFF))[:2] == (400, "request_invalid")


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"from": "2026-12-01"}, "/to"),
        ({"to": "2026-12-01"}, "/from"),
        ({"from": "2026-12-1", "to": "2026-12-31"}, "/from"),
        ({"from": "2026-12-01", "to": "2026-02-31"}, "/to"),
        ({"from": "2026-12-02", "to": "2026-12-01"}, "/to"),
        ({"from": "2026-01-01", "to": "2028-01-02"}, "/to"),
        ({"from": "1899-12-31", "to": "1900-01-02"}, "/from"),
        ({"tz": "Mars/Base"}, "/tz"),
    ],
)
def test_a_window_out_of_form_is_refused(desk: Desk, params: dict[str, Any], pointer: str) -> None:
    topic_id = topic(desk)
    assert refusal(_get(desk, topic_id, **params, **OFF)) == (400, "request_invalid", {"pointers": [pointer]})


def test_the_window_is_counted_with_its_last_day_and_at_most_731_days(desk: Desk) -> None:
    topic_id = topic(desk)
    epic_in(desk, topic_id, due_date="2026-12-31")
    epic_in(desk, topic_id, due_date="2027-01-01")
    december: dict[str, Any] = {"from": "2026-12-01", "to": "2026-12-31"}
    body = ok(_get(desk, topic_id, **december))
    assert (body["window"], body["summary"]["due_in_window"]) == (december, 1)
    longest: dict[str, Any] = {"from": "2026-01-01", "to": "2027-12-31"}
    assert ok(_get(desk, topic_id, **longest))["summary"]["due_in_window"] == 2
    # the default window follows the reader's zone: on Kiritimati it is already the next day
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    assert ok(_get(desk, topic_id, tz="Pacific/Kiritimati"))["window"]["from"] == "2026-11-22"
    assert timeline.WINDOW_MAX == 731


def test_who_may_read_the_timeline(desk: Desk, world: World) -> None:
    topic_id = topic(desk)
    stranger = world.user()
    assert _get(desk, topic_id, actor=stranger, **OFF).status_code in (403, 404)
    # every member of the organization reads it, over the workgroups they read
    outsider = world.user()
    world.join(desk.scene.draft, outsider)
    epic_in(desk, topic_id)
    assert ok(_get(desk, topic_id, actor=outsider))["rows"] == []


@switched_off
def test_switched_off_the_timeline_is_a_path_the_hub_never_had(desk: Desk) -> None:
    path = f"/v1/orgs/{desk.org}/topics/{new_id()}/timeline"
    found = desk.scene.reader.browser.get(path, **OFF)
    never = desk.scene.reader.browser.get(path.replace("/v1/", "/v1/nope-", 1), **OFF)
    assert (found.status_code, found.content) == (never.status_code, never.content)
    assert found.status_code == 404


# --- invariant 2: nothing tells of a task the reader cannot read ---

COUNTS = (0, 1, 50)


def _text(value: str, ids: dict[str, str]) -> Any:
    """An ID by its first appearance, a time as `<time>`, any other text as it is."""
    if len(value) == 36 and value.count("-") == 4:
        return ids.setdefault(value, f"id{len(ids)}")
    return "<time>" if value.endswith("Z") and "T" in value else value


def _normal(value: Any, ids: dict[str, str], key: str | None = None) -> Any:
    if isinstance(value, dict):
        return {name: _normal(value[name], ids, name) for name in sorted(value)}
    if isinstance(value, list):
        return [_normal(item, ids, key) for item in value]
    if key == "number":  # the decided exception: `#<number>` counts the creates of the organization
        return "<number>"
    if key == "next_cursor" and isinstance(value, str):
        return {"cursor": _normal(json.loads(b64u_decode(value)), ids)}
    return _text(value, ids) if isinstance(value, str) else value


def _unseen(world: World, k: int) -> dict[str, Any]:
    """A topic with three readable epics (one with children, one blocking another, one blocking an unseen task) and
    k unseen tasks: epics of the topic in a workgroup the reader cannot read, each with a child, links from them to the
    readable ones and back, all with dates; everything the reader fetches of the timeline."""
    desk = Desk.build(world)
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    topic_id = topic(desk)
    hidden_wg = second_wg(desk)
    first = epic_in(desk, topic_id, start_date="2026-11-01", due_date="2026-11-30")
    second = epic_in(desk, topic_id)
    typed_task(desk, "story", parent=second, start_date="2026-12-01", due_date="2026-12-15")
    third = epic_in(desk, topic_id, due_date="2026-11-10")
    link(desk, first, third)
    admin = desk.scene.admin
    for index in range(k):
        hidden = epic_in(desk, topic_id, actor=admin, wg=hidden_wg, start_date="2026-11-01", due_date="2027-03-01")
        typed_task(desk, "story", parent=hidden, actor=admin, wg=hidden_wg, due_date="2026-12-01")
        link(desk, hidden, first, actor=admin)
        link(desk, second if index % 2 else third, hidden, actor=admin)
    found: dict[str, Any] = {}
    reads: tuple[tuple[str, dict[str, Any]], ...] = (
        ("default", {}),
        ("window", {"from": "2026-11-01", "to": "2027-04-30", "tz": "Europe/Zurich"}),
        ("children", {"parent": second}),
    )
    for name, params in reads:
        pages = []
        cursor = None
        for _ in range(10):
            body = ok(_get(desk, topic_id, limit="1", **params, **({"cursor": cursor} if cursor else {})))
            pages.append(body)
            cursor = body["next_cursor"]
            if cursor is None:
                break
        found[name] = pages
    return found


def test_unseen_tasks_change_nothing_the_timeline_answers(world: World) -> None:
    texts = {}
    for k in COUNTS:
        texts[k] = json.dumps(_normal(_unseen(world, k), {}), sort_keys=True, indent=1)
    for k in COUNTS[1:]:
        if texts[k] != texts[0]:
            lines = difflib.unified_diff(texts[0].splitlines(), texts[k].splitlines(), lineterm="", n=6)
            raise AssertionError(f"k = {k} differs:\n" + "\n".join(list(lines)[:80]))
    seen = json.loads(texts[0])
    # the summary counts what the reader reads: 3 open epics; due in the 91 days from 11-21: the first epic (11-30)
    # and the story (12-15) - the epic due 11-10 lies before the window -; one late link (11-30 after 11-10)
    assert seen["default"][0]["summary"] == {"epics_open": 3, "due_in_window": 2, "late_links": 1}
    assert seen["window"][0]["summary"] == {"epics_open": 3, "due_in_window": 3, "late_links": 1}


def test_a_link_to_a_task_outside_the_page_is_not_answered(desk: Desk) -> None:
    topic_id = topic(desk)
    first = epic_in(desk, topic_id, due_date="2026-12-31")
    second = epic_in(desk, topic_id, start_date="2026-12-01", due_date="2026-12-02")
    link(desk, first, second)
    pages = [ok(_get(desk, topic_id, limit="1"))]
    pages.append(ok(_get(desk, topic_id, limit="1", cursor=pages[0]["next_cursor"])))
    assert [page["links"] for page in pages] == [[], []]
    assert ok(_get(desk, topic_id))["links"][0]["late"] is True
    # a task of the page that blocks itself is no other task, and a link to a completed or plain task outside is none
    plain = capture(desk)
    link(desk, first, plain)
    assert len(ok(_get(desk, topic_id))["links"]) == 1
