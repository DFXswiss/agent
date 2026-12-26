"""The coordinator: the next step of a pull request, decided anew in every pass."""

from __future__ import annotations

from dataclasses import dataclass

from .state import Task, work_running

QUIET_S = 120


@dataclass(frozen=True)
class Pull:
    number: int
    draft: bool
    conflict: bool
    pushed_at: float
    review1_head: str = ""
    checks: str = "none"


def next_step(pull: Pull, task: Task, now: float) -> tuple[str, str]:
    """`(step, reason)`; the step `wait` starts nothing in this pass."""
    if pull.conflict:
        return "resolve_conflict", "conflict"
    if work_running(task):
        return "wait", "work_running"
    if now - pull.pushed_at < QUIET_S:
        return "wait", "just_pushed"
    if pull.review1_head != task.head:
        return "review_1", "no_review_of_the_head"
    if pull.checks == "pending":
        return "wait", "checks_running"
    if pull.checks == "failure":
        return "fix_checks", "checks_red"
    return "review_2", "review_1_clean"
