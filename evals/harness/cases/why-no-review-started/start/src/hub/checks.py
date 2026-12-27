"""The checks of a head: when they start, and how an operation waits for them."""

from __future__ import annotations

WAIT_MAX_S = 1800


def may_start(head: str, review1_head: str) -> bool:
    """No check takes a runner before Review 1 names the head (CONTRIBUTING.md)."""
    return review1_head == head


def wait_ended(state: str, waited_s: float, wait_s: float) -> str | None:
    """Why `github.get_checks` with `wait_seconds` answers now, None while it goes on waiting.

    A head without a check yet is waited for too.
    """
    if state in ("success", "failure"):
        return "finished"
    return "timed_out" if waited_s >= min(wait_s, WAIT_MAX_S) else None
