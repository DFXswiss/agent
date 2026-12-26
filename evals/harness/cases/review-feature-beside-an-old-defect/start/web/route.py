"""The route of the list of the tasks."""

from __future__ import annotations

import time

from .tasks import of_age, one_page, pages

AGES = {"day": 1, "week": 7, "month": 30}


def show(tasks: list[dict], query: dict[str, str], now: float | None = None) -> dict:
    """The page of the list; an unknown age shows every task, like none."""
    number = max(1, int(query.get("page", "1")))
    chosen = of_age(tasks, time.time() if now is None else now, AGES.get(query.get("age", "")))
    return {"pages": pages(chosen), "tasks": one_page(chosen, number)}
