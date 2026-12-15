"""Device-request handlers of the GitHub area (`<area>/requests.py:HANDLERS`, ADR-027 section 4): `github.connect`
(`github.device_flow`). No device reads the state of a pull request: the hub keeps it (ADR-1137, ADR-1316)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.github.device_flow import connect

HANDLERS: dict[str, Callable[..., Any]] = {"github.connect": connect}
