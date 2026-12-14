"""Fixtures of the auto-fix suites (ADR-1088): those of the contexts suites (devices with real keys, the tasks desk,
the watch of linked pull requests), the double of the central pull request state bound for each test (`pulls`), and the
instruction text of `agent_core.fix_instruction`.

`agent_core.fix_instruction` is part B's move of `agent_runner.github.fix_instruction` on this branch (ADR-1088 section
9); until it has landed, `fix_instruction` provides the runner module's text under that name for the hub's tests, so the
hub's order carries the same text it will import.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.platform.hub.autofix.pulls_double import PullsDouble, bound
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

__all__ = [
    "checkpoints",
    "desk",
    "fix_instruction",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "outbox",
    "published",
    "pulls",
    "task_signals",
    "world",
]
RUNNER_TEXT = Path(__file__).resolve().parents[4] / "src/agent_runner/github/fix_instruction.py"


@pytest.fixture(autouse=True)
def fix_instruction(monkeypatch: pytest.MonkeyPatch) -> None:
    """`agent_core.fix_instruction` (module docstring): part B's module once it exists, else the runner's text."""
    import agent_core  # noqa: PLC0415 - only to name its submodule

    spec = importlib.util.find_spec("agent_core.fix_instruction") or importlib.util.spec_from_file_location(
        "agent_core.fix_instruction", RUNNER_TEXT
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, "agent_core.fix_instruction", module)
    monkeypatch.setattr(agent_core, "fix_instruction", module, raising=False)


@pytest.fixture
def pulls() -> Iterator[PullsDouble]:
    """The double of the central pull request state, bound for the test."""
    with bound() as double:
        yield double
