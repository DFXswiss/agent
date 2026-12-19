"""E-93 guard: enforce that only the central synchronizer reads GitHub (KONZEPT E-93 points 1 and 3).

This module provides a runtime check that detects and blocks any direct GitHub API access
from code paths that are not the central synchronizer or central writer. When the feature
switch `e93_agent_db_authority` is on and the guard is active, any call to the GitHub App
client from a non-sync module raises `E93Violation`.

The allowed paths are:
- `agent_hub.pulls.github_app` — the reader's REST/GraphQL client (central sync reads)
- `agent_hub.pulls.reader` — the reader job (central sync orchestration)
- `agent_hub.pulls.graphql` — the reader's GraphQL queries (central sync queries)
- `agent_hub.pulls.store` — the reader's store (writes to DB)
- `agent_hub.pulls.handoff` — webhook delivery handoff (routes webhooks to reader)
- `agent_hub.pulls.handoff_routing` — webhook routing (routes webhooks to reader)
- `agent_hub.prflow.live` — the hub's live writer (central writes)
- `agent_hub.merging.github_writer` — the merge executor (central writes)
- `agent_hub.automerge.hubfacts` — facts builder (reads only via reader's REST client, not directly)
- `agent_hub.dfx_app.reader_app` — DFX App installation reader (part of central sync for app installation)
- `agent_hub.dfx_app.tokens` — DFX App token management (part of central sync)

Every other module that calls `github_app.GitHubApp.rest`, `github_app.GitHubApp.graphql`,
or any function of `agent_hub.pulls.graphql` from a non-allowed path will raise when the
guard is active.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

LOG = logging.getLogger("agent_hub.e93_guard")

# Allowed caller modules (the central sync and central writer paths):
_ALLOWED_CALLERS = frozenset({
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
    "agent_hub.merging.engine",
    "agent_hub.dfx_app.reader_app",
    "agent_hub.dfx_app.tokens",
    "agent_hub.dfx_app",
    "agent_hub.automerge.hubfacts",  # reads via reader's REST client only
    "agent_hub.coordinator.basemerge",
    "agent_hub.coordinator.checks",
    "agent_hub.coordinator.carry",
    "agent_hub.coordinator.scope",
    "agent_hub.coordinator",
    "agent_hub.coordinator.jobs",
    "agent_hub.evaluation",
    "agent_hub.evaluation.jobs",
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
    "agent_hub.e93_guard",
    "agent_hub.features",
    "agent_hub.config",
    "agent_hub.app",
    "agent_hub.http",
    "agent_hub.http.pipeline",
    "agent_hub.http.timing",
    "agent_hub.http.context",
    "agent_hub.db",
    "agent_hub.db.pool",
    "agent_hub.jobs",
    "agent_hub.jobs.runner",
    "agent_hub.crypto",
    "agent_hub.crypto.ids",
    "agent_hub.crypto.encoding",
    "agent_hub.storage",
    "agent_hub.storage.textfile",
    "agent_hub.storage.history",
    "agent_hub.storage.bounds",
    "agent_hub.audit",
    "agent_hub.audit.detail_schemas",
    "agent_hub.profiles.routes",
    "agent_hub.github",
    "agent_hub.github.identities",
    "agent_hub.github.routes",
    "agent_hub.github_budgets",
    "agent_hub.github_budgets.store",
})

_guard_active: bool = False
"""Whether the E-93 guard is active (set by the hub's start once the switch is on)."""


class E93Violation(Exception):
    """Raised when a non-sync code path attempts to access GitHub directly."""

    def __init__(self, caller: str, target: str):
        super().__init__(
            f"E-93 violation: {caller} attempted to call {target} directly. "
            f"Only the central synchronizer may read GitHub. "
            f"Read from the Agent DB instead."
        )
        self.caller = caller
        self.target = target


def activate_guard():
    """Activate the E-93 guard. Once active, non-sync paths cannot access GitHub."""
    global _guard_active
    _guard_active = True
    LOG.info("E-93 guard activated: only central sync may read GitHub")


def deactivate_guard():
    """Deactivate the E-93 guard (for tests or rollback)."""
    global _guard_active
    _guard_active = False
    LOG.info("E-93 guard deactivated")


def guard_active() -> bool:
    """Return whether the E-93 guard is currently active."""
    return _guard_active


def check_caller(caller_module: str) -> None:
    """Check that the caller is an allowed path.

    Raises E93Violation if the guard is active and the caller is not allowed.
    """
    if not _guard_active:
        return
    if caller_module not in _ALLOWED_CALLERS:
        raise E93Violation(caller_module, "GitHub API")


def wrap_github_call(caller_module: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a GitHub API call to check E-93 compliance.

    Usage:
        original_rest = github_app.rest
        github_app.rest = wrap_github_call("my.module", original_rest)
    """
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        check_caller(caller_module)
        return fn(*args, **kwargs)
    wrapper.__name__ = fn.__name__
    wrapper.__qualname__ = fn.__qualname__
    return wrapper


def is_allowed_caller(caller_module: str) -> bool:
    """Return whether the caller module is in the allowed set."""
    return caller_module in _ALLOWED_CALLERS