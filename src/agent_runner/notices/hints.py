"""WebSocket hint `notice_now {}` (03-api.md section 6.2, ADR-1316 P4): the hub ordered a notice for a session of this
device; the notices are fetched at once (`delivery.hint`). The hint carries nothing and is never trusted."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.notices import delivery

HANDLERS: dict[str, Callable[..., Any]] = {"notice_now": delivery.hint}
