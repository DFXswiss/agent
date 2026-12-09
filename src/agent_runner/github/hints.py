"""WebSocket hint `github_events {}` (03-api.md section 6.2, ADR-798 A1): GitHub's webhooks delivered something new to
the hub; the feed task reads it at once (`github.events.pull`). The hint carries nothing and is never trusted."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.github import events

HANDLERS: dict[str, Callable[..., Any]] = {"github_events": events.hint}
