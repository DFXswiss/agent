"""Device-request handlers of the GitHub area (`<area>/requests.py:HANDLERS`, ADR-027 section 4): `github.connect`
(`github.device_flow`) and `github.release_review` (`release_review`, ADR-1821 section 7), which only the central
executor carries out and every other device refuses. No device reads the state of a pull request: the hub keeps it
(ADR-1137, ADR-1316)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.github.device_flow import connect
from agent_runner.github.release_review import KIND, give

HANDLERS: dict[str, Callable[..., Any]] = {"github.connect": connect, KIND: give}
