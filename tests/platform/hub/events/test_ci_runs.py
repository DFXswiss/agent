"""U-HUB-events (LISTS-CI-RUNS): `GET /v1/tasks/{task}/ci-runs` through the real event store and PostgreSQL - the runs
of a task newest first with their number, each with its newest events and the exact number of them, and who may read
it."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.contexts import ci_runs
from agent_hub.events.store import CI_CHECK
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orders import both_orders
from tests.platform.hub.orgs.support import Actor, new_id


def path(task: str) -> str:
    return f"/v1/tasks/{task}/ci-runs"


def follow(scene: Scene, task: str, session: str, states: int) -> str:
    """A run of the device with `states` events."""
    run = new_id()
    for _ in range(states):
        event = scene.wg_event(scene.device, CI_CHECK, task=task, session=session, ref=run)
        assert len(scene.append(scene.device, event)) == 1
    return run


def get(actor: Actor, task: str, **query: str) -> dict[str, Any]:
    response = actor.browser.get(path(task), params=query)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_the_runs_of_a_task_come_newest_first_with_their_number(scene: Scene) -> None:
    task, session = scene.start_session()
    other, elsewhere = scene.start_session()
    runs = sorted(follow(scene, task, session, 2) for _ in range(5))
    follow(scene, other, elsewhere, 1)
    seen: list[str] = []
    before: dict[str, str] = {}
    for size in (2, 2, 1):
        page = get(scene.reader, task, limit="2", **before)
        assert (page["total"], len(page["runs"])) == (5, size)
        seen += [item["run"] for item in page["runs"]]
        before = {"before": page["next_before"]} if page["next_before"] else {}
    assert (seen, before) == (runs[::-1], {})
    assert get(scene.reader, other)["total"] == 1


def test_the_runs_of_a_task_come_in_both_orders(scene: Scene) -> None:
    """LISTS-VIEWS-TIMES: the first run first with `sort=oldest`; the checks within a run stay newest first."""
    task, session = scene.start_session()
    runs = sorted((follow(scene, task, session, 2) for _ in range(4)), reverse=True)
    listed = both_orders(scene.reader.browser, path(task), "runs")
    assert [item["run"] for item in listed] == runs
    for item in listed:
        seqs = [event["scope_seq"] for event in item["events"]]
        assert (len(seqs), seqs) == (2, sorted(seqs, reverse=True))
    oldest = get(scene.reader, task, sort="oldest", limit="1")
    assert (oldest["total"], oldest["runs"][0]["run"]) == (4, runs[-1])


def test_a_run_says_what_it_holds_and_where_the_older_events_begin(scene: Scene) -> None:
    task, session = scene.start_session()
    run = follow(scene, task, session, 7)
    stored = scene.rows("SELECT scope_seq FROM hub.event WHERE kind = %s AND ref = %s ORDER BY 1 DESC", CI_CHECK, run)
    seqs = [row[0] for row in stored]
    [item] = get(scene.reader, task, events="3")["runs"]
    assert (item["run"], item["device_id"], item["events_total"]) == (run, str(scene.device.id), 7)
    assert [event["scope_seq"] for event in item["events"]] == seqs[:3]
    assert item["events_next_before"] == seqs[2]
    assert item["first_at"] <= item["last_at"]
    # the events read goes on exactly where the run's own events end
    older = scene.reader.browser.get(
        f"/v1/scopes/{scene.wg}/events", params={"ref": run, "before": str(item["events_next_before"])}
    ).json()
    assert [event["scope_seq"] for event in older["events"]] == seqs[3:]
    [item] = get(scene.reader, task)["runs"]
    assert (len(item["events"]), item["events_next_before"]) == (7, None)


def test_the_bounds_of_the_numbers_say_more_than(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    task, session = scene.start_session()
    for _ in range(4):
        follow(scene, task, session, 3)
    monkeypatch.setattr(ci_runs, "RUNS_COUNTED", 2)
    monkeypatch.setattr(ci_runs, "EVENTS_COUNTED", 1)
    page = get(scene.reader, task, events="1")
    # one more than the bound, and the pages go on behind it
    assert (page["total"], len(page["runs"])) == (3, 4)
    assert {item["events_total"] for item in page["runs"]} == {2}
    assert all(item["events_next_before"] is not None for item in page["runs"])


def test_the_bytes_of_a_page_are_bounded_and_nothing_is_lost(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    task, session = scene.start_session()
    runs = sorted((follow(scene, task, session, 2) for _ in range(2)), reverse=True)
    monkeypatch.setattr(ci_runs, "PAGE_BYTES", 1)
    page = get(scene.reader, task)
    assert [(item["run"], len(item["events"])) for item in page["runs"]] == [(runs[0], 1), (runs[1], 0)]
    rest = page["runs"][1]
    older = scene.reader.browser.get(
        f"/v1/scopes/{scene.wg}/events", params={"ref": runs[1], "before": str(rest["events_next_before"])}
    ).json()
    assert len(older["events"]) == rest["events_total"] == 2


def test_the_event_that_passes_the_bytes_of_a_page_is_left_out(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """A page holds at most `PAGE_BYTES` beyond its first event, the event that would pass them included (Review 2 of
    #3272)."""
    task, session = scene.start_session()
    run = follow(scene, task, session, 4)
    sizes = [
        row[0]
        for row in scene.rows(
            "SELECT size + octet_length(header_text) + 64 FROM hub.event WHERE kind = %s AND ref = %s"
            " ORDER BY scope_seq DESC",
            CI_CHECK,
            run,
        )
    ]
    for bound, held in ((sizes[1] - 1, 1), (sizes[1], 2), (sizes[1] + sizes[2] - 1, 2), (sizes[1] + sizes[2], 3)):
        monkeypatch.setattr(ci_runs, "PAGE_BYTES", bound)
        [item] = get(scene.reader, task)["runs"]
        assert len(item["events"]) == held


def test_only_a_reader_of_the_workgroup_reads_the_runs(scene: Scene) -> None:
    task, session = scene.start_session()
    follow(scene, task, session, 1)
    assert scene.stranger.browser.get(path(task)).status_code == 404
    assert scene.reader.browser.get(path(new_id())).status_code == 404
    assert get(scene.writer, task)["total"] == 1
    bare, _session = scene.start_session()
    found = get(scene.reader, bare)
    assert found == {"runs": [], "next_before": None, "total": 0, "waiting": [], "waiting_next_before": None}


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        ({"limit": "0"}, "/limit"),
        ({"limit": "21"}, "/limit"),
        ({"events": "21"}, "/events"),
        ({"events": "-1"}, "/events"),
        ({"before": "17"}, "/before"),
        ({"waiting_run": "17"}, "/waiting_run"),
        ({"waiting_before": "17"}, "/waiting_before"),
        ({"waiting_before": new_id()}, "/waiting_before"),  # no check of the task
    ],
)
def test_a_malformed_page_is_refused(scene: Scene, query: dict[str, str], pointer: str) -> None:
    task, _session = scene.start_session()
    answer = scene.reader.browser.get(path(task), params=query, extensions=NOT_CONTRACT)
    assert (answer.status_code, answer.json()["detail"]) == (400, {"pointers": [pointer]})
