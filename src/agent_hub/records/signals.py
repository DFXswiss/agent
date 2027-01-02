"""Signal subscribers of the records area (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

A change that announces itself through its effects (`agent_hub.sessions.effects.Effects.signal`) lets the holds of the
pull requests outside the core repositories follow it after its commit, as `outside_hold.wake` does for a route. One
that makes such a pull request due for the hub's read wakes that read the same way (`outside.wake_read`): a review
record (`outside_hold.FOLLOW_SIGNAL`) does both."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.records import outside, outside_hold


def on_link_changed(_name: str, _ids: Mapping[str, Any]) -> None:
    """A task of a link worked on a pull request outside the core repositories (module docstring)."""
    outside_hold.wake()


def on_row_due(_name: str, _ids: Mapping[str, Any]) -> None:
    """A row of a pull request outside the core repositories is due for the hub's read (module docstring)."""
    outside.wake_read()


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    outside_hold.FOLLOW_SIGNAL: [on_link_changed, on_row_due],
    outside.DUE_SIGNAL: [on_row_due],
}
