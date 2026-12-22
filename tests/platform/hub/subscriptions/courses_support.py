"""The job's pass of the course of "net free" in a test (`agent_hub.subscriptions.prepared`, ADR-1191 section 4): the
summary's request reads only the prepared series, so a test that asks for a course runs a pass first, at the hub's
clock, as the job `subscriptions.prepare_courses` does on the running hub."""

from __future__ import annotations

from typing import Any

from agent_hub.subscriptions import prepared as job


def prepared(hub: Any, *_users: str) -> job.Pass:
    """One pass of the job at the hub's now (`hub`: the test's running hub, its pool, configuration and clock); it
    prepares every series, whoever asks next."""
    return job.prepare_courses(hub)
