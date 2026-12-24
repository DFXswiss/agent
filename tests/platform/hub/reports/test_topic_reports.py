"""U-HUB-reports (ADR-906 section 7; work package WM-12): the cumulative flow and created against resolved of a topic,
computed from the audit rows by the job, each figure exact.

The scene, every change at 12:00 UTC of its day: on 2026-11-21 three captured tasks enter the topic (`todo`), the first
is moved to `inProgress` and the second completed; on the 22nd two more enter, the third is completed and the first
moves to another topic.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.reports import view
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.reports.support import created, flow, later, series
from tests.platform.hub.sprints.support import fields, get, in_topic, planned, scrum, second_wg, sprint_of, topic
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import Flow, assign, move, status

WINDOW: dict[str, Any] = {"from": "2026-11-20", "to": "2026-11-23"}


def _scene(desk: Desk) -> dict[str, Any]:
    main, other = topic(desk), topic(desk)
    first = in_topic(desk, main, 3)
    assert fields(desk, first[0], {"status": "inProgress"}).status_code == 200
    assert fields(desk, first[1], {"status": "completed"}).status_code == 200
    later(desk)
    in_topic(desk, main, 2)
    assert fields(desk, first[2], {"status": "completed"}).status_code == 200
    assert fields(desk, first[0], {"topic_id": other}).status_code == 200
    return {"topic": main, "other": other}


def _bands(found: dict[str, Any]) -> list[tuple[str, Any]]:
    return [
        (
            day["day"],
            None if day["bands"] is None else [(b["category"], b["status_id"], b["count"]) for b in day["bands"]],
        )
        for day in found["days"]
    ]


def test_created_against_resolved(desk: Desk) -> None:
    scene = _scene(desk)
    found = created(desk, scene["topic"], **WINDOW)
    assert series(found, "created", "resolved", "created_sum", "resolved_sum") == [
        ("2026-11-20", 0, 0, 0, 0),
        ("2026-11-21", 3, 1, 3, 1),
        ("2026-11-22", 2, 1, 5, 2),
        ("2026-11-23", None, None, None, None),
    ]
    assert found["figures"] == {"created": 5, "resolved": 2, "net": 3}
    assert (found["from"], found["to"]) == ("2026-11-20", "2026-11-23")
    moved = created(desk, scene["other"], **WINDOW)
    assert series(moved, "created", "resolved")[1:3] == [("2026-11-21", 0, 0), ("2026-11-22", 1, 0)]


def test_the_cumulative_flow(desk: Desk) -> None:
    scene = _scene(desk)
    found = flow(desk, scene["topic"], **WINDOW)
    assert _bands(found) == [
        ("2026-11-20", [("todo", None, 0), ("inProgress", None, 0), ("completed", None, 0)]),
        ("2026-11-21", [("todo", None, 1), ("inProgress", None, 1), ("completed", None, 1)]),
        ("2026-11-22", [("todo", None, 2), ("inProgress", None, 0), ("completed", None, 2)]),
        ("2026-11-23", None),
    ]
    assert found["figures"] == {"open": 2}
    assert _bands(flow(desk, scene["other"], **WINDOW))[2] == ("2026-11-22", [("inProgress", None, 1)])


def test_the_default_window_is_the_readers_last_thirty_days(desk: Desk) -> None:
    scene = _scene(desk)
    found = created(desk, scene["topic"])
    assert (found["from"], found["to"], len(found["days"])) == ("2026-10-24", "2026-11-22", 30)
    east = created(desk, scene["topic"], tz="Pacific/Kiritimati")
    assert (east["from"], east["to"]) == ("2026-10-25", "2026-11-23")
    assert series(east, "created")[-2:] == [("2026-11-22", 3), ("2026-11-23", 2)]


def test_a_reader_of_many_workgroups_gets_shorter_pages(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The page holds `PROBES_MAX` probes at most: with 4 probes and one workgroup of the topic, 3 days and the next
    page's first day; the next page holds the rest, with the counts of its own days."""
    scene = _scene(desk)
    monkeypatch.setattr(view, "PROBES_MAX", 4)
    assert [view.page_days(count) for count in (0, 1, 2, 4, 1000)] == [3, 3, 1, 1, 1]
    found = created(desk, scene["topic"], **WINDOW)
    assert (found["from"], found["to"], found["next_from"]) == ("2026-11-20", "2026-11-22", "2026-11-23")
    assert series(found, "created", "created_sum") == [
        ("2026-11-20", 0, 0),
        ("2026-11-21", 3, 3),
        ("2026-11-22", 2, 5),
    ]
    window: dict[str, Any] = {"from": "2026-11-23", "to": "2026-11-23"}
    rest = created(desk, scene["topic"], **window)
    assert (rest["from"], rest["to"], rest["next_from"]) == ("2026-11-23", "2026-11-23", None)
    monkeypatch.setattr(view, "PROBES_MAX", 4000)
    assert [view.page_days(count) for count in (1, 43, 44, 100, 400, 1000, 2000)] == [92, 92, 89, 39, 9, 3, 1]
    assert view.WORKGROUPS_MAX == 2000
    # every page within the bound: its days and one more instant, times the workgroups
    assert all((view.page_days(count) + 1) * count <= 4000 for count in range(1, view.WORKGROUPS_MAX + 1))


def test_a_reader_of_too_many_workgroups_is_refused(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Over `WORKGROUPS_MAX` workgroups of the scope the reader reads, even a page of one day would probe more than
    `PROBES_MAX` rows: `413 quota_exceeded`, counting the reader's workgroups of the scope alone."""
    scene = _scene(desk)
    board, sprint_topic = scrum(desk)
    sprint = sprint_of(desk, board)
    (task,) = in_topic(desk, sprint_topic, 1)
    planned(desk, task, sprint)
    created(desk, scene["topic"], **WINDOW)  # projected
    monkeypatch.setattr(view, "WORKGROUPS_MAX", 0)
    for path, scope in (
        (f"/topics/{scene['topic']}/reports/created-resolved", "topic"),
        (f"/topics/{scene['topic']}/reports/cumulative-flow", "topic"),
        (f"/sprints/{sprint}/reports/burndown", "sprint"),
        (f"/sprints/{sprint}/reports/burnup", "sprint"),
    ):
        refused = get(desk, path)
        body = refused.json()
        assert (refused.status_code, body["error"], body["detail"]) == (
            413,
            "quota_exceeded",
            {"quota": {"scope": scope, "limit": 0, "used": 1}},
        )


ROUNDS, PER_ROUND = 4, 24
FOLD_WINDOW: dict[str, Any] = {"from": "2026-11-21", "to": "2026-11-24"}


def _rounds(desk: Desk, main: str, hidden: list[str]) -> list[list[str]]:
    """Day by day from 2026-11-21, `ROUNDS` times: `PER_ROUND` new own `todo` statuses of the topic's workflow take the
    reader's `PER_ROUND` tasks, one each, and the statuses of the day before are archived (their tasks go to the default
    status first); on the last day the admin puts two of the `hidden` tasks into each status of that day. The
    statuses of every round, in order."""
    workflow = Flow(desk)
    rounds: list[list[str]] = []
    tasks: list[str] = []
    for index in range(ROUNDS):
        if index:
            later(desk)
        gone = set(rounds[-1]) if rounds else set()
        for each in workflow.statuses:
            if each["status_id"] in gone:
                each["archived"] = True
        for each in workflow.transitions:
            if each["to_status_id"] in gone:
                each["archived"] = True
        fresh = [new_id() for _ in range(PER_ROUND)]
        workflow.statuses += [status(each, "todo") for each in fresh]
        workflow.transitions += [move(new_id(), None, each) for each in fresh]
        workflow.saved()
        if not index:
            assert assign(desk, main, workflow.id).status_code == 200
            tasks = in_topic(desk, main, PER_ROUND)
        for task, target in zip(tasks, fresh, strict=True):
            assert fields(desk, task, {"status_id": target}).status_code == 200
        rounds.append(fresh)
    for offset, task in enumerate(hidden):
        target = rounds[-1][offset // 2]
        assert fields(desk, task, {"status_id": target}, actor=desk.scene.admin).status_code == 200
    return rounds


def test_a_page_of_more_statuses_than_one_workflow_holds_folds_the_rest_into_other(desk: Desk) -> None:
    """The case of the second-to-last review: the statuses of a topic change within the page (archived and replaced by
    new ones, four rounds of 24), so 96 own statuses have tasks on some day of the page - before the bound each of its
    days held 96 bands. A page keeps `BANDS_KEPT` statuses, those with the most of the reader's tasks summed over its
    days (ties in the order of the bands), and one band `other` sums the rest, so a day holds `BANDS_MAX` bands and
    loses no task. The tasks of a workgroup the reader cannot read change what the admin's page keeps, never the
    reader's (invariant 2)."""
    assert (view.BANDS_KEPT, view.BANDS_MAX) == (33, 34)
    main = topic(desk)
    hidden = in_topic(desk, main, 2 * PER_ROUND, wg=second_wg(desk), actor=desk.scene.admin)
    rounds = _rounds(desk, main, hidden)
    statuses = [each for group in rounds for each in group]
    found = flow(desk, main, **FOLD_WINDOW)
    # the review's case: 96 own statuses that hold one of the reader's tasks at the end of some day of the page
    held = desk.rows(
        "SELECT count(DISTINCT e.key) FROM hub.report_topic t CROSS JOIN LATERAL jsonb_each_text(t.flow) e"
        " WHERE t.topic_id = %s AND t.wg_id = %s AND e.key LIKE 'todo/%%' AND e.value::bigint > 0",
        main,
        desk.wg,
    )
    assert held == [(ROUNDS * PER_ROUND,)]
    # every status holds one of the reader's tasks on one day: the 33 first in the order of the bands are kept
    kept = sorted(statuses)[: view.BANDS_KEPT]
    for offset, day in enumerate(found["days"]):
        bands = day["bands"]
        assert len(bands) == view.BANDS_MAX
        assert [(band["category"], band["status_id"]) for band in bands] == [
            *(("todo", each) for each in kept),
            ("other", None),
        ]
        shown = {band["status_id"]: band["count"] for band in bands[:-1]}
        assert shown == {each: int(each in rounds[offset]) for each in kept}
        assert bands[-1]["count"] == PER_ROUND - sum(shown.values())
        assert sum(band["count"] for band in bands) == PER_ROUND
    assert found["figures"] == {"open": PER_ROUND}
    # the admin reads the hidden workgroup too: the last round's statuses (three tasks each) and the default status
    # (the hidden tasks on the first three days) come first, then the order of the bands
    everything = flow(desk, main, desk.scene.admin, **FOLD_WINDOW)
    first = {(band["category"], band["status_id"]) for band in everything["days"][0]["bands"]}
    rest = sorted(set(statuses) - set(rounds[-1]))[: view.BANDS_KEPT - PER_ROUND - 1]
    assert first == {("todo", None), *(("todo", each) for each in rounds[-1] + rest), ("other", None)}
    assert [sum(band["count"] for band in day["bands"]) for day in everything["days"]] == [3 * PER_ROUND] * ROUNDS
    assert first != {(band["category"], band["status_id"]) for band in found["days"][0]["bands"]}


def test_a_topic_without_rows_answers_zeros(desk: Desk) -> None:
    empty = topic(desk)
    found = flow(desk, empty, **WINDOW)
    assert _bands(found) == [
        ("2026-11-20", []),
        ("2026-11-21", []),
        ("2026-11-22", None),
        ("2026-11-23", None),
    ]
