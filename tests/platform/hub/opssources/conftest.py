"""Fixtures of the suites of the operations sources (ADR-4755): the monitoring scene and the network of the probe, in
which no test reaches a real address."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from agent_hub.opssources import probe
from tests.platform.hub.monitoring.conftest import desk, fleet, fresh_state, published, watch, world

__all__ = ["desk", "fleet", "fresh_state", "network", "published", "watch", "world"]

PUBLIC = "1.1.1.1"
"""The one public address the tests may name (`tests/platform/test_hygiene.py`); nothing connects to it."""


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[[httpx.Request], httpx.Response]], None]:
    """Sets what every environment answers; each name has one public address."""

    async def resolve(host: str, port: int) -> list[str]:
        return [PUBLIC]

    monkeypatch.setattr(probe, "resolve", resolve)

    def answer(handler: Callable[[httpx.Request], httpx.Response]) -> None:
        monkeypatch.setattr(probe, "transport", httpx.MockTransport(handler))

    return answer
