"""E-19 (ADR-113 section 3): the hub's writes of the hosted orchestrator's agent and the runner's relay rule name the
same routes, and every one of them is a route the hub registers."""

from __future__ import annotations

from agent_hub.agents.scope import ORCHESTRATION_WRITES
from agent_hub.app import discovered_routers
from agent_runner.orchestrator import scope


def test_hub_and_runner_name_the_same_orchestration_writes() -> None:
    assert set(scope.ORCHESTRATION_WRITES) == set(ORCHESTRATION_WRITES)
    registered = {
        (method, str(getattr(route, "path", "")))
        for _area, router in discovered_routers()
        for route in router.routes
        for method in getattr(route, "methods", None) or ()
    }
    assert set(ORCHESTRATION_WRITES) <= registered
