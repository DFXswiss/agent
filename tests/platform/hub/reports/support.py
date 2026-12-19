"""Test support of the reports suite (U-HUB-reports; ADR-906 section 7, work package WM-12): the job's passes as the
hub runs them, and the five reports as a member reads them, each answer checked against its contract by the test
client."""

from __future__ import annotations

from typing import Any

from agent_hub.reports import projection
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.sprints.support import get, ok
from tests.platform.hub.tasks.support import Desk

Json = dict[str, Any]


def later(desk: Desk, days: int = 1) -> None:
    """The hub's clock `days` later; the browser sessions of the scene stay valid (they last 12 hours)."""
    desk.execute("UPDATE hub.browser_session SET expires_at = expires_at + make_interval(days => %s)", days)
    desk.hub.clock.advance(days * 86400)


def project(desk: Desk) -> int:
    """The job's passes until the projection stands at the head of the chain; the steps that moved."""
    moved = 0
    while True:
        found = projection.run(desk.hub.app.state.hub)
        moved += found
        if found == 0:
            return moved


def report(desk: Desk, path: str, actor: Actor | None = None, **params: Any) -> Json:
    """`GET /v1/orgs/{org}<path>` after a pass of the job, `report` of the answer."""
    project(desk)
    return dict(ok(get(desk, path, actor, **params))["report"])


def burndown(desk: Desk, sprint: str, actor: Actor | None = None, **params: Any) -> Json:
    return report(desk, f"/sprints/{sprint}/reports/burndown", actor, **params)


def burnup(desk: Desk, sprint: str, actor: Actor | None = None, **params: Any) -> Json:
    return report(desk, f"/sprints/{sprint}/reports/burnup", actor, **params)


def velocity(desk: Desk, board: str, actor: Actor | None = None, **params: Any) -> Json:
    return report(desk, f"/boards/{board}/reports/velocity", actor, **params)


def flow(desk: Desk, topic: str, actor: Actor | None = None, **params: Any) -> Json:
    return report(desk, f"/topics/{topic}/reports/cumulative-flow", actor, **params)


def created(desk: Desk, topic: str, actor: Actor | None = None, **params: Any) -> Json:
    return report(desk, f"/topics/{topic}/reports/created-resolved", actor, **params)


def series(found: Json, *names: str) -> list[tuple[Any, ...]]:
    """`(day, <names>...)` of every day of a report."""
    return [(day["day"], *(day[name] for name in names)) for day in found["days"]]
