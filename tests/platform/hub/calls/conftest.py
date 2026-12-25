"""Fixtures of the calls: those of the contexts suites on a hub that also serves a build of the web client."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from agent_hub.config import HubConfig, load_config
from tests.platform.hub.calls.stage import Stage
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.contexts.conftest import (
    checkpoints,
    desk,
    fleet,
    fresh_chains,
    fresh_state,
    outbox,
    published,
    task_signals,
    world,
)
from tests.platform.hub.contexts.support import Checkpoints

__all__ = [
    "checkpoints",
    "desk",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "outbox",
    "published",
    "task_signals",
    "world",
]
WEB = Path(__file__).parents[4] / "web" / "index.html"


@pytest.fixture
def hub_config(migrated_db: HubDatabase, tmp_path: Path) -> HubConfig:
    (tmp_path / "index.html").write_bytes(WEB.read_bytes())
    return replace(load_config(hub_environ(migrated_db)), static_dir=tmp_path)


@pytest.fixture
def stage(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> Stage:
    return Stage(checkpoints, monkeypatch)
