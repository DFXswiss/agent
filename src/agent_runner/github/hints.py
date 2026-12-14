"""WebSocket hint `github_events {}` (03-api.md section 6.2, ADR-798 A1): GitHub's webhooks delivered something new to
the hub; the feed task reads it at once (`github.events.pull`). The hint `repo_overview {}` (ADR-1035): the watched
list of the repository overview changed; its task reads the assignment again (`github.overview.hint`). The hint
`fix_order_now {}` (ADR-1088 section 6): the hub made or re-opened an order "fix merge conflicts" for a session of this
device; the fix orders are fetched at once (`github.autofix.hint`). The hints carry nothing and are never trusted."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.github import autofix, events, overview

HANDLERS: dict[str, Callable[..., Any]] = {
    "github_events": events.hint,
    "repo_overview": overview.hint,
    "fix_order_now": autofix.hint,
}
