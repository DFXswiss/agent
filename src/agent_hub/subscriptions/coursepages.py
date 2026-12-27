"""The course of the summary, read in pages (ADR-2469 as amended by ADR-2721 point 10).

A cold server needs a random read per subscription (the key of the step rows before, their packed row since ADR-3046),
and one statement for 200 shared subscriptions took 120 to 189 ms cold (docs/platform/hub-call-inventory/F-PR2469.md).
So the prepared rows (`stepcourse`) are read `PAGE` subscriptions at a time, each page in statements of its own
(`read`), and the figures of the pages are summed in the order of the rows (`charts`, `stepcourse.Sums`): the same mean
as one answer computes.

One answer holds the course of every subscription: it is made outside the request (`agent_hub.subscriptions.orders`), so
the course no longer comes in one request per page. `history_page` of the answer still says so in the form an earlier
hub sent its pages in - `next` null, `counted` equal to `total`, `restarted` false - and with `prepared` whether the
backfill of the samples kept before the prepared rows is done: while it is false a step may still miss its value, and
the clients never show such a course as complete."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.subscriptions import stepcourse

PAGE = 10
"""The subscriptions of one page, set by the cold measurement at the hub (docs/platform/hub-call-inventory/F-PR2469.md,
ADR-2469): of 10, 20 and 40 a page, the reads of 10 stayed at or below 47 ms cold, against up to 66 ms for 20 and 91 ms
for 40."""


@dataclass(frozen=True)
class Course:
    """What was read of the course: per page the prepared rows and the subscriptions they are of."""

    pages: list[tuple[stepcourse.Read, list[Any]]]
    lines: list[tuple[str, str]]


def read(
    connection: psycopg.Connection[Any],
    user: UUID,
    rows: Sequence[Any],
    orgs: Sequence[UUID],
    *,
    lines: list[tuple[str, str]],
    span: Any,
    now: datetime,
) -> Course:
    """The prepared rows of `rows` (rows that verify) over the span the tables hold for the one asked for
    (`stepcourse.held`), page by page; one empty page without a row."""
    held = stepcourse.held(span, now)
    pages = [list(rows[start : start + PAGE]) for start in range(0, len(rows), PAGE)] or [[]]
    return Course([(stepcourse.read(connection, user, page, orgs, span=held, now=now), page) for page in pages], lines)


def charts(course: Course, variants: tuple[bool, ...]) -> dict[bool, dict[str, Any]]:
    """The course of all pages (module docstring)."""
    first = course.pages[0][0]
    sums = stepcourse.Sums.of(first.grid, course.lines, variants)
    for found, rows in course.pages:
        sums.add(found, rows)
    return sums.charts(first.grid, first.span)


def answer(course: Course) -> dict[str, Any]:
    """`history_page` of the answer (module docstring)."""
    total = sum(len(rows) for _found, rows in course.pages)
    prepared = all(found.prepared for found, _rows in course.pages)
    return {"next": None, "counted": total, "total": total, "restarted": False, "prepared": prepared}
