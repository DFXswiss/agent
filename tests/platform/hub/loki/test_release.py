"""U-HUB-loki (ADR-775 section 3): `GET`/`PUT /v1/workgroups/{wg}/logs` - an admin of the organization releases a
workgroup for production logs; the workgroup's readers see the release and the record of its log queries."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.events import paging, tally, views
from agent_hub.loki import release
from tests.platform.hub.events.explained import Explained, searches
from tests.platform.hub.loki.support import QUERY, Logs
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id


def view(logs: Logs, actor: Any = None, **query: str) -> tuple[int, Any]:
    who = actor or logs.scene.reader
    response = who.browser.get(f"/v1/workgroups/{logs.scene.wg}/logs", params=query)
    return response.status_code, response.json()


def test_nothing_is_released_by_default(logs: Logs) -> None:
    assert view(logs) == (
        200,
        {"released": False, "set_by": None, "set_at": None, "configured": True, "queries": []},
    )


def test_an_admin_switches_the_release_on_and_off(logs: Logs) -> None:
    admin = logs.scene.admin
    response = logs.release()
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["released"], body["set_by"]) == (True, admin.id)
    assert view(logs)[1]["released"] is True
    # the same state again changes nothing and writes no second row
    assert logs.release().json() == body
    assert logs.release(False).json() == {"released": False, "set_by": None, "set_at": None}
    assert logs.release(False).json() == {"released": False, "set_by": None, "set_at": None}
    assert view(logs)[1]["released"] is False
    # switching it off keeps the row (the hub deletes nothing it received, rule E-66) with who changed it last
    assert logs.desk.rows("SELECT enabled, set_by::text FROM hub.logs_release") == [(False, admin.id)]
    again = logs.release().json()
    assert (again["released"], again["set_by"]) == (True, admin.id)
    assert [(row[0], row[2], row[4]) for row in logs.audits("logs.release")] == [
        ("ok", admin.id, {"enabled": True}),
        ("ok", admin.id, {"enabled": False}),
        ("ok", admin.id, {"enabled": True}),
    ]
    assert logs.desk.rows("SELECT count(*), bool_and(enabled) FROM hub.logs_release") == [(1, True)]


def test_a_switch_keeps_the_release_it_replaces(logs: Logs) -> None:
    """KONZEPT E-66 (20261210092540_row_history): switching the release off overwrites `enabled`, `set_by` and `set_at`;
    `hub.row_history` keeps the values it replaced, selected by the workgroup, while the readers see only the new
    state."""
    on = logs.release().json()
    logs.ops.hub.clock.advance(5)
    assert logs.release(False).status_code == 200
    assert view(logs)[1]["released"] is False
    kept = logs.desk.rows(
        "SELECT op, row_key ->> 'wg_id', old_values ->> 'enabled', old_values ->> 'set_at', sel_kind, sel_id::text"
        " FROM hub.row_history WHERE table_name = 'logs_release' ORDER BY changed_at, id"
    )
    wg = str(logs.scene.wg)
    # only what the switch changed: the same admin leaves set_by as it was
    assert [(*row[:3], row[3] is not None, *row[4:]) for row in kept] == [("update", wg, "true", True, "wg", wg)]
    assert on["set_at"] is not None


def test_only_an_admin_of_the_organization_releases(logs: Logs) -> None:
    scene = logs.scene
    assert logs.release(actor=scene.writer).status_code == 403
    assert logs.release(actor=scene.reader).status_code == 403
    assert logs.release(actor=scene.stranger).status_code == 403
    unknown = scene.admin.browser.put(f"/v1/workgroups/{new_id()}/logs", json={"enabled": True})
    assert unknown.status_code == 404
    logs.desk.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", scene.wg)
    assert logs.release().status_code == 403
    assert logs.desk.rows("SELECT count(*) FROM hub.logs_release") == [(0,)]


def test_strangers_do_not_see_the_record(logs: Logs) -> None:
    assert view(logs, logs.scene.stranger)[0] == 404


def test_the_record_of_the_log_queries_newest_first_and_paged(logs: Logs) -> None:
    logs.released()
    task, session = logs.session()
    first, second = logs.accepted(session), logs.accepted(session)
    assert logs.answer(first, session)["outcome"] == "ok"
    logs.store.status = 503
    assert logs.answer(second, session)["outcome"] == "failed"
    status, body = view(logs)
    assert status == 200
    assert (body["released"], body["configured"], "next_before" in body, "truncated" in body) == (
        True,
        True,
        False,
        False,
    )
    newest, oldest = body["queries"]
    assert (newest["operation_id"], newest["outcome"], newest["entries"]) == (second, "upstream_error", 0)
    assert oldest == {
        "operation_id": first,
        "attempt": 1,
        "task_id": task,
        "session_id": session,
        "owner_id": logs.scene.writer.id,
        "triggered_by": None,
        "query": QUERY,
        "start": oldest["start"],
        "end": oldest["end"],
        "limit": 50,
        "direction": "backward",
        "outcome": "ok",
        "entries": 3,
        "started_at": oldest["started_at"],
        "finished_at": oldest["finished_at"],
    }
    status, page = view(logs, limit="1")
    assert [row["operation_id"] for row in page["queries"]] == [second]
    status, rest = view(logs, limit="1", before=page["next_before"])
    assert ([row["operation_id"] for row in rest["queries"]], rest["next_before"]) == ([first], None)
    # every page names the hub's total of the workgroup's queries, the answer without a page none
    assert (page["total"], rest["total"], "total" in body) == (2, 2, False)
    assert view(logs, before="not-a-cursor")[0] == 400


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("before", ""),
        pytest.param("before", b64u_encode(b"[" * 12000), id="nested deeper than the JSON reader goes"),
        ("limit", ""),
        ("limit", "0"),
        ("limit", "201"),
        pytest.param("limit", "1" * 4301, id="more digits than Python converts"),
    ],
)
def test_a_malformed_page_of_the_record_is_refused(logs: Logs, name: str, value: str) -> None:
    url = f"/v1/workgroups/{logs.scene.wg}/logs"
    response = logs.scene.reader.browser.get(url, params={name: value}, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_the_capped_answer_says_when_it_was_cut(logs: Logs, monkeypatch: pytest.MonkeyPatch) -> None:
    logs.released()
    _task, session = logs.session()
    for _ in range(2):
        assert logs.answer(logs.accepted(session), session)["outcome"] == "ok"
    monkeypatch.setattr(release, "QUERIES_CAP", 1)
    status, body = view(logs)
    assert (status, len(body["queries"]), body["truncated"]) == (200, 1, True)


def test_the_total_counts_the_queries_of_the_workgroup_alone(logs: Logs, monkeypatch: pytest.MonkeyPatch) -> None:
    assert view(logs, limit="1")[1]["total"] == 0
    logs.earlier(owner=logs.scene.writer.id, task=new_id(), count=4, finished=True)
    logs.desk.execute(
        "UPDATE hub.log_query SET wg_id = %s WHERE operation_id = (SELECT operation_id FROM hub.log_query LIMIT 1)",
        new_id(),
    )
    assert view(logs, limit="1")[1]["total"] == 3
    monkeypatch.setattr(tally, "TOTAL_MAX", 1)
    assert view(logs, limit="1")[1]["total"] == 2  # more than the bound


def test_the_record_is_ordered_searched_and_filtered_by_the_hub(logs: Logs, monkeypatch: pytest.MonkeyPatch) -> None:
    """LISTS-VIEWS: the order by the start, a search in the LogQL text and the stored outcome, for the rows of the
    workgroup alone."""
    task = new_id()
    texts = ['{app="api"} |= "Timeout"', '{app="web"}', '{app="api"} |= "timeout"', "of another workgroup: timeout"]
    outcomes = ["ok", None, "timeout", "ok"]
    for age, (text, outcome) in enumerate(zip(texts, outcomes, strict=True)):
        logs.earlier(
            owner=logs.scene.writer.id,
            task=task,
            count=1,
            age=60 * (len(texts) - age),
            finished=outcome is not None,
        )
        logs.desk.execute("UPDATE hub.log_query SET logql = %s, outcome = %s WHERE logql = 'x'", text, outcome)
    logs.desk.execute("UPDATE hub.log_query SET wg_id = %s WHERE logql = %s", new_id(), texts[3])

    def found(**query: str) -> tuple[list[str], int | None]:
        status, body = view(logs, **query)
        assert status == 200, body
        return [row["query"] for row in body["queries"]], body.get("total")

    def searched(**body: Any) -> list[str]:
        response = logs.scene.reader.browser.post(f"/v1/workgroups/{logs.scene.wg}/logs/search", json=body)
        assert response.status_code == 200, response.text
        page = response.json()
        assert (page["released"], page["next_before"], "total" in page) == (False, None, False)
        return [row["query"] for row in page["queries"]]

    url = f"/v1/workgroups/{logs.scene.wg}/logs"
    assert found(sort="oldest") == (texts[:3], 3)
    assert found(sort="newest") == (texts[2::-1], 3)
    # neither a search nor a filter names a total (E-101)
    assert searched(q="TIMEOUT") == [texts[2], texts[0]]
    assert searched(q="TIMEOUT", sort="oldest", outcome="ok") == [texts[0]]
    assert found(outcome="running") == ([texts[1]], None)
    assert found(outcome="params_invalid") == ([], None)
    first = view(logs, sort="oldest", limit="2")[1]
    rest = view(logs, sort="oldest", limit="2", before=first["next_before"])[1]
    assert ([row["query"] for row in rest["queries"]], rest["next_before"]) == ([texts[2]], None)
    wrong, free = {"sort": "outcome", "outcome": "failed", "before": first["next_before"]}, {"contract": False}
    for name, value in wrong.items():
        response = logs.scene.reader.browser.get(url, params={name: value}, extensions=free)
        assert (response.status_code, response.json()["detail"]) == (400, {"pointers": [f"/{name}"]})
    # null is neither a cursor nor an outcome: it would begin the list again or take the filter away. It is refused
    # before any search statement
    made = searches(monkeypatch)
    for name, value in (*wrong.items(), ("q", " "), ("before", None), ("outcome", None)):
        response = logs.scene.reader.browser.post(f"{url}/search", json={"q": "x", name: value}, extensions=free)
        assert (response.status_code, response.json()["detail"], made) == (400, {"pointers": [f"/{name}"]}, [])
    assert (searched(q="no such text"), len(made)) == ([], 1)
    # the address takes no search text
    response = logs.scene.reader.browser.get(url, params={"q": "timeout"}, extensions=free)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    # a stranger learns nothing by a search either
    assert logs.scene.stranger.browser.post(f"{url}/search", json={"q": "timeout"}).status_code == 404


@pytest.mark.parametrize("sort", views.SORTS)
def test_a_search_of_the_record_never_sorts_all_of_it(logs: Logs, owner: psycopg.Connection[Any], sort: str) -> None:
    """The index `log_query_order` holds the whole order, the attempt included: a page reads the rows of its window and
    no other of the 20,000 queries of the workgroup, also where the ones at the window's edge began at one moment."""
    owner.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, started_at)"
        " SELECT md5((i / 4)::text)::uuid, 1 + i %% 4, %(wg)s, %(wg)s, %(wg)s, %(wg)s, %(wg)s, %(wg)s, 'x',"
        # 4 attempts of each operation and 1,000 operations a moment: every edge of a window lies in a tie
        " %(now)s - interval '1 hour', %(now)s, 1, 'backward', %(now)s - (i / 4000) * interval '1 second'"
        " FROM generate_series(4, 20003) AS i",
        {"wg": UUID(str(logs.scene.wg)), "now": logs.ops.hub.clock()},
    )
    owner.execute("ANALYZE hub.log_query")
    asked = views.view(sort, "no such text")
    before: str | None = None
    for _ in range(2):  # the first page, and the one behind its cursor
        window = release.window(before, "200", asked)
        with logs.ops.hub.pool.connection() as connection:
            explained: Any = Explained(connection)
            page = views.read(explained, release._SOURCE, {"wg": logs.scene.wg}, window, asked)
        assert page.rows == []
        assert page.last is not None
        [plan] = explained.plans
        [read] = re.findall(r"using log_query_order on log_query [^\n]*actual rows=(\d+)", plan)
        assert int(read) == views.SCAN, plan
        assert plan.count("Seq Scan") + plan.count("Bitmap") == 0, plan
        before = paging.encode_cursor(*page.last)


def test_a_query_still_running_has_no_outcome_yet(logs: Logs) -> None:
    logs.earlier(owner=logs.scene.writer.id, task=new_id(), count=1)
    [running] = view(logs)[1]["queries"]
    assert (running["outcome"], running["entries"], running["finished_at"]) == (None, None, None)


def test_a_hub_without_a_login_says_so(ops: Ops) -> None:
    response = ops.scene.reader.browser.get(f"/v1/workgroups/{ops.scene.wg}/logs")
    assert (response.status_code, response.json()["configured"]) == (200, False)


def test_a_cursor_key_names_an_attempt() -> None:
    operation = new_id()
    assert release._key(f"{operation}/2") == (UUID(operation), 2)
    for text in (operation, f"{operation}/x"):
        with pytest.raises(ValueError, match="key"):
            release._key(text)
