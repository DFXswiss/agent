"""E-93 guard: enforce that only the central synchronizer reads GitHub (KONZEPT E-93 points 1 and 3).

This shared module is importable by both hub and runner.
When the guard is active, any direct GitHub API access from a non-sync module
is blocked before any network request.

Usage in the runner's GitHub client:
    from agent_platform.e93_guard import check_github_access, E93Violation
    check_github_access("agent_runner.github.client")  # raises if E-93 active

Usage in the hub:
    from agent_platform.e93_guard import check_caller, E93Violation
    check_caller("agent_hub.my.module")  # raises if not allowed caller
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

LOG = logging.getLogger("agent_platform.e93_guard")

# Allowed hub caller modules (the central sync and central writer paths):
_ALLOWED_HUB_CALLERS = frozenset({
    "agent_hub.pulls.github_app",
    "agent_hub.pulls.reader",
    "agent_hub.pulls.graphql",
    "agent_hub.pulls.store",
    "agent_hub.pulls.handoff",
    "agent_hub.pulls.handoff_routing",
    "agent_hub.pulls",
    "agent_hub.pulls.derive",
    "agent_hub.pulls.frames",
    "agent_hub.pulls.metrics",
    "agent_hub.pulls.rules",
    "agent_hub.pulls.core_repos",
    "agent_hub.pulls.sync",
    "agent_hub.pulls.jobs",
    "agent_hub.prflow.live",
    "agent_hub.prflow.plan",
    "agent_hub.prflow.assessors",
    "agent_hub.prflow.facts",
    "agent_hub.prflow.store",
    "agent_hub.prflow.jobs",
    "agent_hub.prflow",
    "agent_hub.merging.github_writer",
    "agent_hub.merging",
    "agent_hub.merging.jobs",
    "agent_hub.merging.policy",
    "agent_hub.merging.e93_writer",
    "agent_hub.merging.e93_wire",
    "agent_hub.dfx_app.reader_app",
    "agent_hub.dfx_app.tokens",
    "agent_hub.dfx_app",
    "agent_hub.automerge.hubfacts",
    "agent_hub.coordinator.basemerge",
    "agent_hub.coordinator.checks",
    "agent_hub.coordinator.carry",
    "agent_hub.coordinator.scope",
    "agent_hub.coordinator",
    "agent_hub.coordinator.jobs",
    "agent_hub.evaluation",
    "agent_hub.evaluation.jobs",
    "agent_hub.evaluation.routes",
    "agent_hub.evaluation.hooks",
    "agent_hub.e93_db_read",
    "agent_hub.e93_merge_confirm",
    "agent_hub.automerge",
    "agent_hub.automerge.rules.read",
    "agent_hub.automerge.rules.gate",
    "agent_hub.automerge.rules.guard",
    "agent_hub.automerge.rules.checks",
    "agent_hub.automerge.rules.methods",
    "agent_hub.automerge.rules.paths",
    "agent_hub.automerge.rules.reviews",
    "agent_hub.automerge.rules.migrations",
    "agent_hub.automerge.rules.policy",
    "agent_hub.automerge.rules.text_read",
    "agent_hub.automerge.conditions",
    "agent_hub.automerge.declared",
    "agent_hub.automerge.models",
    "agent_hub.automerge.store",
    "agent_hub.mergepolicy.inputs",
    "agent_hub.mergepolicy.constraints",
    "agent_hub.mergepolicy.engine",
    "agent_hub.mergepolicy",
    "agent_hub.mergepolicy.models",
    "agent_hub.glance.github",
    "agent_hub.glance.check",
    "agent_hub.glance",
    "agent_hub.glance.jobs",
    "agent_platform.e93_guard",
    "agent_hub.features",
    "agent_hub.config",
    "agent_hub.app",
    "agent_hub.http.pipeline",
    "agent_hub.db.pool",
    "agent_hub.jobs",
    "agent_hub.github.identities",
    "agent_hub.github.routes",
})

_guard_active: bool = False

# Re-export for clause-by-clause tests
_ALLOWED_CALLERS = _ALLOWED_HUB_CALLERS


class E93Violation(Exception):
    """Raised when a non-sync code path attempts to access GitHub directly."""

    def __init__(self, caller: str, target: str = "GitHub API"):
        super().__init__(
            f"E-93 violation: {caller} attempted to call {target} directly. "
            f"Only the central synchronizer may read GitHub. "
            f"Read from the Agent DB instead."
        )
        self.caller = caller
        self.target = target


def activate_guard() -> None:
    global _guard_active
    _guard_active = True
    LOG.info("E-93 guard activated: only central sync may read GitHub")


def deactivate_guard() -> None:
    global _guard_active
    _guard_active = False
    LOG.info("E-93 guard deactivated")


def guard_active() -> bool:
    return _guard_active


def check_caller(caller_module: str) -> None:
    """Check hub caller against allowed list. Raises E93Violation for non-allowed."""
    if not _guard_active:
        return
    if caller_module not in _ALLOWED_HUB_CALLERS:
        raise E93Violation(caller_module)


def check_github_access(caller_module: str) -> None:
    """Check any GitHub access from any process.

    For the runner: when E-93 is active, NO GitHub access is allowed from the runner.
    Only the hub's central sync may access GitHub.
    """
    if not _guard_active:
        return
    raise E93Violation(
        caller_module,
        "GitHub API (E-93: only the central synchronizer reads GitHub; "
        "the runner must read from the Agent DB via the Agent API)",
    )


def wrap_github_call(caller_module: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a GitHub API call to check E-93 compliance."""
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        check_caller(caller_module)
        return fn(*args, **kwargs)
    wrapper.__name__ = fn.__name__
    wrapper.__qualname__ = fn.__qualname__
    return wrapper


def is_allowed_caller(caller_module: str) -> bool:
    return caller_module in _ALLOWED_HUB_CALLERS
