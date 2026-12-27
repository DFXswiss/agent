"""U-HUB-starts (the sessions of a task): `GET /v1/tasks/{task}/sessions` - every session of a task newest first, page
by page, with its usage and the number of sessions it started itself, the sessions one session started (`parent`), the
total and its cap, the refusals and the read log (03-api.md section 4.6). Every answer is checked against its contract
by the test client."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest

from agent_hub.sessions import of_task
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.mainagents.support import NOT_CONTRACT, hidden_workgroup
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.starts.support import REFUSED_LIMITS, refused_cursors, session, task
from tests.platform.hub.tasks.support import audit_rows


def _get(actor: Actor, task_id: str, *, extensions: dict[str, Any] | None = None, **params: str) -> httpx.Response:
    return actor.browser.get(f"/v1/tasks/{task_id}/sessions", params=params, extensions=extensions or {})


def _page(actor: Actor, task_id: str, **params: str) -> dict[str, Any]:
    response = _get(actor, task_id, extensions=None, **params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _ids(body: dict[str, Any]) -> list[str]:
    return [item["session"]["session_id"] for item in body["sessions"]]


@pytest.fixture
def scene(situation: Situation) -> tuple[str, list[str]]:
    """A task with a main session, four sessions it started and two the first of them started, oldest first; the last
    two started at the same moment, so the ID decides their order."""
    now = situation.hub.clock()
    created = task(situation)
    main = session(situation, created, at=now - timedelta(minutes=9))
    children = [session(situation, created, parent=main, at=now - timedelta(minutes=8 - n)) for n in range(4)]
    tied = sorted(session(situation, created, parent=children[0], at=now - timedelta(minutes=1)) for _ in range(2))
    other = task(situation)
    session(situation, other)  # another task's session is never listed
    return created, [main, *children, *tied]


def test_every_session_newest_first_page_by_page(situation: Situation, scene: tuple[str, list[str]]) -> None:
    created, oldest_first = scene
    newest_first = oldest_first[::-1]
    reader = situation.scene.reader
    whole = _page(reader, created)
    assert _ids(whole) == newest_first
    assert (whole["total"], whole["next_before"]) == (7, None)
    seen: list[str] = []
    params: dict[str, str] = {"limit": "3"}
    for size in (3, 3, 1):
        page = _page(reader, created, **params)
        assert (len(page["sessions"]), page["total"]) == (size, 7)
        seen += _ids(page)
        if page["next_before"] is not None:
            params["before"] = page["next_before"]
    assert page["next_before"] is None
    assert seen == newest_first
    # a full last page names no further one
    assert _page(reader, created, limit="7")["next_before"] is None


def test_a_session_names_its_place_its_usage_and_its_children(
    situation: Situation, scene: tuple[str, list[str]]
) -> None:
    created, (main, first, *_rest) = scene
    situation.desk.execute(
        "INSERT INTO hub.usage_counter (session_id, input_tokens, cost_basis, updated_at)"
        " VALUES (%s, 40, 'provider', %s)",
        first,
        situation.hub.clock(),
    )
    items = {item["session"]["session_id"]: item for item in _page(situation.scene.reader, created)["sessions"]}
    assert (items[main]["children"], items[first]["children"]) == (4, 2)
    assert {item["children"] for key, item in items.items() if key not in {main, first}} == {0}
    assert items[main]["session"]["agent_path"] is None
    assert (items[first]["session"]["agent_path"], items[first]["session"]["depth"]) == ("1", 1)
    assert {item["session"]["agent_path"] for item in items.values()} == {None, "1", "2", "3", "4", "1.1", "1.2"}
    assert items[main]["usage"] is None
    assert items[first]["usage"]["input_tokens"] == 40
    # the row is the one of the task's own answer
    listed = situation.scene.reader.browser.get(f"/v1/tasks/{created}").json()["sessions"]
    of_the_task = {item["session"]["session_id"]: item["session"] for item in listed}
    assert {key: item["session"] for key, item in items.items()} == of_the_task


def test_the_sessions_one_session_started(situation: Situation, scene: tuple[str, list[str]]) -> None:
    created, (main, first, second, third, fourth, *tied) = scene
    reader = situation.scene.reader
    page = _page(reader, created, parent=main, limit="3")
    assert _ids(page) == [fourth, third, second]
    assert page["total"] == 4
    rest = _page(reader, created, parent=main, limit="3", before=page["next_before"])
    assert (_ids(rest), rest["total"], rest["next_before"]) == ([first], 4, None)
    assert _ids(_page(reader, created, parent=first)) == tied[::-1]
    # a session that started none, an unknown one and one of another task
    elsewhere = task(situation)
    foreign = session(situation, elsewhere)
    session(situation, elsewhere, parent=foreign)
    for parent in (fourth, new_id(), foreign):
        empty = _page(reader, created, parent=parent)
        assert (empty["sessions"], empty["total"], empty["next_before"]) == ([], 0, None)


def test_the_total_ends_at_its_cap(
    situation: Situation, scene: tuple[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(of_task, "TOTAL_MAX", 5)
    body = _page(situation.scene.reader, scene[0], limit="6")
    assert (len(body["sessions"]), body["total"]) == (6, 5)
    assert body["next_before"] is not None  # the pages go on beyond the cap of the figure


def test_the_children_end_at_their_cap(
    situation: Situation, scene: tuple[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The count of each session ends at `CHILDREN_MAX` for itself: four children count as three, two stay two."""
    created, (main, first, second, *_rest) = scene
    monkeypatch.setattr(of_task, "CHILDREN_MAX", 3)
    reader = situation.scene.reader
    children = {item["session"]["session_id"]: item["children"] for item in _page(reader, created)["sessions"]}
    assert (children[main], children[first], children[second]) == (3, 2, 0)
    assert _page(reader, created, parent=main)["total"] == 4  # their own list goes on beyond the cap of the figure


def test_a_task_without_sessions_answers_an_empty_list(situation: Situation) -> None:
    body = _page(situation.scene.reader, task(situation))
    assert body == {"sessions": [], "next_before": None, "total": 0}


def test_what_is_refused(situation: Situation, scene: tuple[str, list[str]]) -> None:
    created, _sessions = scene
    reader = situation.scene.reader
    secret = task(situation, wg=hidden_workgroup(situation))
    assert _get(reader, secret).status_code == 404
    assert _get(reader, new_id()).status_code == 404
    assert _get(situation.scene.stranger, created).status_code == 404
    bad = _get(reader, created, before="AAAA")
    assert (bad.status_code, bad.json()["detail"]) == (400, {"pointers": ["/before"]})
    wrong = [("parent", "no-session"), *(("limit", text) for text in REFUSED_LIMITS)]
    wrong += [("before", text) for text in refused_cursors({"at": 0, "id": created})]
    for name, value in wrong:
        refused = _get(reader, created, extensions=NOT_CONTRACT, **{name: value})
        assert refused.status_code == 400, (name, value[:20], len(value))
        assert refused.json()["detail"] == {"pointers": [f"/{name}"]}, (name, value[:20], len(value))


def test_the_read_is_in_the_read_log(situation: Situation, scene: tuple[str, list[str]]) -> None:
    _page(situation.scene.reader, scene[0])
    situation.hub.flush_read_log()
    assert audit_rows(situation.desk, "read.task.sessions")
