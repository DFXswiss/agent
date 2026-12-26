"""U-HUB-events-totals (contracts/changes/LISTS-ACCOUNT.md): one statement answers a page of a list and the list's total
(`agent_hub.events.totals`). The total counts the rows of the same condition as the page, is the same on every page and
reads at most `TOTAL_MAX` + 1 rows; the settings that pin the plan end with the statement."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.events import paging, totals

AT = datetime(2026, 12, 1, tzinfo=UTC)
LISTING = totals.Listing(table="pg_temp.listed", columns="id, owner, created_at", where="owner = %(owner)s")
FIGURED = totals.Listing(
    table="pg_temp.listed", columns="id, created_at", where="owner = %(owner)s", figures=("old", "NOT old")
)


@pytest.fixture
def listed(owner: psycopg.Connection[Any]) -> psycopg.Connection[Any]:
    """Seven rows of the owner 1, two of each time, and two of the owner 2; the odd ones are old."""
    owner.execute(
        "CREATE TEMP TABLE listed (id uuid PRIMARY KEY, owner int NOT NULL, old bool NOT NULL,"
        " created_at timestamptz NOT NULL)"
    )
    owner.execute("CREATE INDEX ON pg_temp.listed (owner, created_at DESC, id DESC)")
    for number in range(1, 10):
        owner.execute(
            "INSERT INTO pg_temp.listed VALUES (%s, %s, %s, %s)",
            (UUID(int=number), 1 if number <= 7 else 2, number % 2 == 1, AT + timedelta(minutes=number // 2)),
        )
    return owner


def _numbers(page: totals.Page) -> list[int]:
    return [row[0].int for row in page.rows]


def test_every_page_names_the_total_of_the_list(listed: psycopg.Connection[Any]) -> None:
    seen: list[int] = []
    before: str | None = None
    pages = 0
    while True:
        page = totals.read(listed, LISTING, {"owner": 1}, paging.page(before, "3", UUID))
        assert (page.total, page.figures) == (7, ())
        assert page.extra() == {"next_before": page.next_before, "total": 7}
        seen += _numbers(page)
        pages += 1
        if page.next_before is None:
            break
        before = page.next_before
    assert (seen, pages) == ([7, 6, 5, 4, 3, 2, 1], 3)


def test_a_page_without_rows_still_names_the_total(listed: psycopg.Connection[Any]) -> None:
    behind = paging.encode_cursor(AT - timedelta(days=1), str(UUID(int=1)))
    page = totals.read(listed, FIGURED, {"owner": 1}, paging.page(behind, None, UUID))
    assert page == totals.Page(total=7, figures=(4, 3), rows=[], next_before=None)
    empty = totals.read(listed, FIGURED, {"owner": 3}, paging.page(None, None, UUID))
    assert empty == totals.Page(total=0, figures=(0, 0), rows=[], next_before=None)


def test_the_total_and_the_figures_stop_at_the_bound(
    listed: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exactly the bound is exact, every count above it is the bound + 1; the figures count the newest rows then."""
    monkeypatch.setattr(totals, "TOTAL_MAX", 7)
    assert totals.read(listed, FIGURED, {"owner": 1}, paging.page(None, "2", UUID)).total == 7
    monkeypatch.setattr(totals, "TOTAL_MAX", 3)
    page = totals.read(listed, FIGURED, {"owner": 1}, paging.page(None, "2", UUID))
    assert (_numbers(page), page.total, page.figures) == ([7, 6], 4, (2, 2))


def test_a_ranked_list_has_the_highest_rank_first(listed: psycopg.Connection[Any]) -> None:
    """Each rank newest first; the cursor names the rank, and the rows are those of `columns` alone."""
    ranked = totals.Listing(
        table="pg_temp.listed",
        columns="id, created_at",
        where="owner = %(owner)s",
        rank="CASE WHEN id = %(top)s THEN 2 WHEN old THEN 1 ELSE 0 END",
    )
    seen: list[int] = []
    before: str | None = None
    for _ in range(4):
        window = paging.page(before, "2", totals.ranked_key)
        page = totals.read(listed, ranked, {"owner": 1, "top": UUID(int=2)}, window)
        assert (page.total, {len(row) for row in page.rows}) == (7, {2})
        seen += _numbers(page)
        before = page.next_before
    assert (seen, before) == ([2, 7, 5, 3, 1, 6, 4], None)


@pytest.mark.parametrize(
    "key",
    ["1", "x:1", f"01:{UUID(int=1)}", str(UUID(int=1)), f"1:{UUID(int=1).hex}", f"{'9' * 400}:{UUID(int=1)}"],
)
def test_another_key_is_no_ranked_one(key: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - only the kind matters, the route answers 400
        totals.ranked_key(key)
    assert totals.ranked_key(f"1:{UUID(int=1)}") == (1, UUID(int=1))


def test_the_settings_of_the_statement_end_with_it(listed: psycopg.Connection[Any]) -> None:
    def settings() -> list[Any]:
        return [listed.execute(f"SHOW {name}").fetchone() for name in ("enable_sort", "jit")]

    with listed.transaction():
        before = settings()
        totals.read(listed, LISTING, {"owner": 1}, paging.page(None, None, UUID))
        assert settings() == before
