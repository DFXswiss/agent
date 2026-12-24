"""U-HUB-reports (ADR-906 section 7; section 12, invariant 2; work package WM-12): while the projection is being built
a report reads none of its six tables and answers the rebuild state, the same bytes for every reader.

The projection is being built before the job's first step, from the first transaction of `agent-hub reports-reset`
(the marker `reset_at`) through its delete steps, and after its end until the job stood at the head again. In each
of these states every one of the five routes, asked by a reader of every workgroup of the scope (the admin), of some
(the writer) and of none (the reader), answers `rebuilding` true, `projected_at` null, `current` false and no figures,
byte for byte the same for the three; a hook on every statement the hub runs finds none that names a table of the
projection. Once the job stood at the head the routes read the tables again and the three answers differ.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest

from agent_hub.reports import projection
from tests.platform.hub.reports.support import project
from tests.platform.hub.sprints.support import act, fields, get, in_topic, planned, scrum, second_wg, sprint_of
from tests.platform.hub.tasks.support import Desk

TABLES = re.compile(r"\breport_(task|topic|sprint_series|sprint|scope_wg|worklog)\b")
"""A statement that names one of the six tables of the projection (`hub.report_cursor` is its cursor)."""
WINDOW: dict[str, Any] = {"from": "2026-11-20", "to": "2026-11-23"}
FIGURES = ("figures", "average", "from", "to", "next_from", "next_before")
"""The fields of an answer that carry a figure or a page; null in the rebuild state."""


@contextmanager
def statements(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every statement any connection of this process runs inside the block."""
    seen: list[str] = []
    running = psycopg.Cursor.execute

    def execute(self: Any, query: Any, *args: Any, **options: Any) -> Any:
        seen.append(query.as_string(self) if hasattr(query, "as_string") else str(query))
        return running(self, query, *args, **options)

    with monkeypatch.context() as patched:
        patched.setattr(psycopg.Cursor, "execute", execute)
        yield seen


def _scene(desk: Desk) -> tuple[str, str, str]:
    """`(board, topic, sprint)`: a started sprint whose tasks are in two workgroups besides the scene's own - one only
    the admin reads, one the admin and the writer read - so the admin reads every workgroup of the scope, the writer
    some and the reader none."""
    admin, writer = desk.scene.admin, desk.scene.writer
    board, topic_id = scrum(desk, unit="points")
    sprint = sprint_of(desk, board)
    hidden, shared = second_wg(desk), second_wg(desk, writer)
    for task in in_topic(desk, topic_id, 2, wg=hidden, actor=admin):
        planned(desk, task, sprint, admin, points=3)
    for task in in_topic(desk, topic_id, 2, wg=shared, actor=writer):
        planned(desk, task, sprint, writer, points=2)
    assert act(desk, sprint, "start", start_date="2026-11-21", end_date="2026-11-27").status_code == 200
    closed = in_topic(desk, topic_id, 1, wg=shared, actor=writer)[0]
    assert fields(desk, closed, {"status": "completed"}, actor=writer).status_code == 200
    return board, topic_id, sprint


def _paths(board: str, topic_id: str, sprint: str) -> list[tuple[str, dict[str, Any]]]:
    return [
        (f"/sprints/{sprint}/reports/burndown", {}),
        (f"/sprints/{sprint}/reports/burnup", {"tz": "Asia/Kathmandu"}),
        (f"/boards/{board}/reports/velocity", {}),
        (f"/topics/{topic_id}/reports/cumulative-flow", WINDOW),
        (f"/topics/{topic_id}/reports/created-resolved", {}),
    ]


def _answers(desk: Desk, paths: list[tuple[str, dict[str, Any]]]) -> list[list[bytes]]:
    """Per route the bytes of the answers of the admin, the writer and the reader, each checked to be `200`."""
    found = []
    for path, params in paths:
        per_reader = []
        for actor in (desk.scene.admin, desk.scene.writer, desk.scene.reader):
            response = get(desk, path, actor, **params)
            assert response.status_code == 200, response.text
            per_reader.append(response.content)
        found.append(per_reader)
    return found


def _rebuilding(desk: Desk, paths: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch) -> None:
    """The five routes answer the rebuild state, byte-identical for the three readers, and read no projection table."""
    with statements(monkeypatch) as seen:
        found = _answers(desk, paths)
    assert seen  # the hook saw the requests' statements
    assert [text for text in seen if TABLES.search(text)] == []
    for (path, _), per_reader in zip(paths, found, strict=True):
        assert per_reader[0] == per_reader[1] == per_reader[2], path
        report = json.loads(per_reader[0])["report"]
        assert (report["rebuilding"], report["projected_at"], report["current"]) == (True, None, False), path
        # no figure at all: every list empty, every figure and page field null
        lists = {key: report[key] for key in ("days", "sprints") if key in report}
        nulls = {key: report[key] for key in FIGURES if key in report}
        assert lists, path
        assert nulls, path
        assert set(map(str, lists.values())) == {"[]"}, path
        assert set(nulls.values()) == {None}, path


def test_a_report_while_the_projection_is_built_reads_none_of_its_tables(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    board, topic_id, sprint = _scene(desk)
    paths = _paths(board, topic_id, sprint)
    # before the job's first step
    _rebuilding(desk, paths, monkeypatch)
    project(desk)
    # at the head: the routes read the tables, and the readers' answers differ (the positive control of the hook)
    with statements(monkeypatch) as seen:
        found = _answers(desk, paths)
    assert [text for text in seen if TABLES.search(text)]
    assert all(b'"rebuilding":false' in answer.replace(b" ", b"") for answers in found for answer in answers)
    assert found[0][0] != found[0][1] != found[0][2]
    # during the reset's delete steps: after every one of them the five routes, the marker set and rows left
    deleting = projection._delete_step
    asked: list[int] = []

    def beside(*args: Any) -> Any:
        keys = deleting(*args)
        _rebuilding(desk, paths, monkeypatch)
        asked.append(len(keys))
        return keys

    with monkeypatch.context() as patched:
        patched.setattr(projection, "_delete_step", beside)
        with desk.hub.pool.connection() as connection:
            assert projection.reset(connection, desk.hub.clock()) > 0
    assert asked
    # after the reset's end, while the job is behind the head: a page of days it re-projected shows no partial figure
    with monkeypatch.context() as patched:
        patched.setattr(projection, "SCAN_ROWS", 5)
        with desk.hub.pool.connection() as connection:
            assert projection.step(connection, desk.hub.clock()) is True
    assert desk.rows("SELECT reached_at IS NULL, reset_at IS NULL, seq > 0 FROM hub.report_cursor") == [
        (True, True, True)
    ]
    _rebuilding(desk, paths, monkeypatch)
    # a reset stopped before its end: the marker stays, so does the rebuild state
    with monkeypatch.context() as patched:
        patched.setattr(projection, "_finish", lambda _connection: None)
        with desk.hub.pool.connection() as connection:
            projection.reset(connection, desk.hub.clock())
    _rebuilding(desk, paths, monkeypatch)
    with desk.hub.pool.connection() as connection:
        projection.reset(connection, desk.hub.clock())
    project(desk)
    assert _answers(desk, paths) == found
