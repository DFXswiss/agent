"""The job's pass of the course of "net free" in a test (`agent_hub.subscriptions.prepared`, ADR-1191 section 4): the
summary's request only reads the prepared course, so a test that asks for a course runs the pass for its caller first,
at the hub's clock, as the job `subscriptions.prepare_courses` does on the running hub."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.subscriptions import prepared as job


def prepared(hub: Any, *users: str) -> None:
    """The course of each of `users` prepared at the hub's now (`hub`: the test's running hub, its pool, configuration
    and clock)."""
    for user in users:
        job.prepare_user(hub, UUID(user), hub.clock())
