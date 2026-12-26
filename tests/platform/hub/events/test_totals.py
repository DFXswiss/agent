"""The total beside the rows of a list (`agent_hub.events.totals`): one statement, one bound, only on a paged answer."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.events import paging, totals
from tests.platform.hub.conftest import HubHarness

COUNT = "SELECT 1 FROM generate_series(1, %(size)s) AS n"
ROWS = (
    "SELECT n, 'x' AS text FROM generate_series(1, %(size)s) AS n WHERE n > %(after)s ORDER BY n DESC LIMIT %(limit)s"
)


class Recording:
    """A connection that keeps the statements it runs."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.statements: list[str] = []

    def execute(self, statement: str, params: Any = None) -> Any:
        self.statements.append(statement)
        return self.connection.execute(statement, params)


def read(hub: HubHarness, window: paging.Window, *, size: int, after: int = 0) -> tuple[totals.Page, list[str]]:
    with hub.pool.connection() as connection:
        recording: Any = Recording(connection)
        params = {"size": size, "after": after}
        page = totals.read(recording, window, params, count=COUNT, rows=ROWS, columns="n, text", order="r.n DESC")
        return page, recording.statements


def test_a_page_and_its_total_come_from_one_statement_in_order(hub: HubHarness) -> None:
    page, statements = read(hub, paging.window(None, "2", 100), size=5)
    assert page == totals.Page([(5, "x"), (4, "x")], True, {"total": 5})
    assert len(statements) == 1


def test_the_last_page_and_an_empty_one_name_the_same_total(hub: HubHarness) -> None:
    assert read(hub, paging.window(None, "2", 100), size=5, after=4)[0] == totals.Page([(5, "x")], False, {"total": 5})
    assert read(hub, paging.window(None, "2", 100), size=5, after=5)[0] == totals.Page([], False, {"total": 5})
    assert read(hub, paging.window(None, "2", 100), size=0)[0] == totals.Page([], False, {"total": 0})


def test_an_answer_without_a_page_runs_the_rows_alone(hub: HubHarness) -> None:
    page, statements = read(hub, paging.window(None, None, 3), size=5)
    assert page == totals.Page([(5, "x"), (4, "x"), (3, "x")], True, {})
    assert statements == [ROWS]


def test_the_count_stops_one_above_its_bound(hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(totals, "TOTAL_MAX", 3)
    assert [read(hub, paging.window(None, "1", 100), size=size)[0].fields["total"] for size in (2, 3, 4, 9)] == [
        2,
        3,
        4,
        4,
    ]
