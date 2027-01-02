"""Device-request handlers of the Telegram area (`<area>/requests.py:HANDLERS`, ADR-027 section 4): `telegram.link`
(`telegram.linking`, ADR-706 section 3) and `telegram.message` (`telegram.outbox`, ADR-5556)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.telegram import outbox
from agent_runner.telegram.linking import KIND, handle

HANDLERS: dict[str, Callable[..., Any]] = {KIND: handle, outbox.KIND: outbox.handle}
