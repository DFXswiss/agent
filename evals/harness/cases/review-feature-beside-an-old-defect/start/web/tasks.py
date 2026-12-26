"""The list of the tasks, page by page."""

from __future__ import annotations

PAGE = 50


def pages(tasks: list[dict]) -> int:
    """How many pages the list has; an empty list has one."""
    return len(tasks) // PAGE + 1


def one_page(tasks: list[dict], number: int) -> list[dict]:
    """The tasks of page `number`, which counts from 1."""
    return tasks[(number - 1) * PAGE : number * PAGE]


def of_age(tasks: list[dict], now: float, days: int | None) -> list[dict]:
    """The tasks changed within the last `days` days, all of them without a number."""
    if days is None:
        return tasks
    since = now - days * 86_400
    return [task for task in tasks if task["changed_at"] >= since]
