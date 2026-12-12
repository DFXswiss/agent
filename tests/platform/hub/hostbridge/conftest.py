"""Fixtures of the laptop-bridge suite (ADR-904 stage S4a): those of the credentials suite, and the hub's holds of a
request shortened so that one request looks at the stored state once."""

from __future__ import annotations

import pytest

from agent_hub.hostbridge import routes
from tests.platform.hub.credentials.conftest import desk, fresh_state, published

__all__ = ["desk", "fresh_state", "published", "short_holds"]


@pytest.fixture(autouse=True)
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """A held request of the device or the bridge looks once and answers (`routes.HOLD`, `routes.STEP`)."""
    monkeypatch.setattr(routes, "HOLD", 0.0)
    monkeypatch.setattr(routes, "STEP", 0.0)
