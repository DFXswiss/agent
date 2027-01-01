"""Signal subscribers of the records area (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

A change that announces itself through its effects (`agent_hub.sessions.effects.Effects.signal`) lets the holds of the
pull requests outside the core repositories follow it after its commit, as `outside_hold.wake` does for a route."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.records import outside_hold


def on_link_changed(_name: str, _ids: Mapping[str, Any]) -> None:
    """A task of a link worked on a pull request outside the core repositories (module docstring)."""
    outside_hold.wake()


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {outside_hold.FOLLOW_SIGNAL: [on_link_changed]}
